"""传输任务与队列。"""

from __future__ import annotations

import os
import queue
import secrets
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass, field

from . import fsutil, protocol


class Cancelled(Exception):
    pass


# 发送端接收解密作业时预留的磁盘余量
_DECRYPT_RESERVE = 200 * 1024 * 1024


@dataclass
class Task:
    xid: str
    direction: str          # send / recv
    title: str
    src: str = ""
    dst: str = ""
    total: int = 0
    done: int = 0
    state: str = "等待"
    error: str = ""
    paused: bool = False
    pause_event: threading.Event = field(default_factory=threading.Event)
    cancel_event: threading.Event = field(default_factory=threading.Event)
    hidden: bool = False
    phase: str = ""
    job: str = ""
    skipped: list = field(default_factory=list)
    failed: list = field(default_factory=list)
    copied: int = 0
    last_emit: float = 0.0

    def __post_init__(self):
        self.pause_event.set()

    def percent(self) -> int:
        if self.total <= 0:
            return 0
        return max(0, min(100, int(self.done * 100 / self.total)))

    @property
    def finished(self) -> bool:
        return self.state in ("已完成", "已取消", "失败", "部分失败")


class IncomingTransfer:
    def __init__(self, dst: str):
        self.dst = dst
        self.handle = None
        self.part = ""
        self.dest = ""
        self.mtime = 0

    def begin_file(self, msg: dict) -> None:
        self.abort()
        rel = msg.get("rel") or ""
        dest = fsutil.unique_path(fsutil.safe_join(self.dst, rel))
        parent = os.path.dirname(dest)
        if parent:
            fsutil.ensure_dir(parent)
        self.dest = dest
        self.part = dest + ".part"
        self.mtime = int(msg.get("mtime") or 0)
        self.handle = open(fsutil.long_path(self.part), "wb")

    def write(self, data: bytes) -> None:
        if self.handle is not None:
            self.handle.write(data)

    def finish(self, ok: bool) -> None:
        handle, part, dest, mtime = self.handle, self.part, self.dest, self.mtime
        self.handle = None
        self.part = ""
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass
        if not part:
            return
        if ok:
            os.replace(fsutil.long_path(part), fsutil.long_path(dest))
            if mtime:
                try:
                    os.utime(fsutil.long_path(dest), (mtime, mtime))
                except OSError:
                    pass
        else:
            try:
                os.remove(fsutil.long_path(part))
            except OSError:
                pass

    def abort(self) -> None:
        if self.handle is not None:
            try:
                self.handle.close()
            except OSError:
                pass
            self.handle = None
        if self.part:
            try:
                os.remove(fsutil.long_path(self.part))
            except OSError:
                pass
            self.part = ""


class TransferManager:
    def __init__(self, config, helpers, send, post, log, allow_incoming: bool = True,
                 role: str = ""):
        self.config = config
        self.helpers = helpers
        self.send = send
        self.post = post
        self.log = log
        self.allow_incoming = allow_incoming
        self.role = role
        self.peer_label = ""
        self.pending_decrypt: str | None = None
        self.cancelled_pending: set[str] = set()
        self.jobs: dict[str, "DecryptJob"] = {}
        self.incoming_approval = None  # callable(info) -> bool，用于发送端确认写入
        self.decrypt_active: str | None = None
        self.decrypt_approval = None  # callable(info) -> bool
        self.peer_hosts: dict[str, str] = {}
        self._decrypt_lock = threading.Lock()
        self.temp_base = os.path.join(tempfile.gettempdir(), "cdgxfer_decrypt")
        self.chunk = config.chunk_size()

        self.tasks: dict[str, Task] = {}
        self.incoming: dict[str, IncomingTransfer] = {}
        self.lock = threading.Lock()
        self.queue: queue.Queue = queue.Queue()
        self.running = True
        self.worker = threading.Thread(target=self._worker, name="transfer-send", daemon=True)
        self.worker.start()

    # ------------------------------------------------------------ 对外

    def get(self, xid: str) -> Task | None:
        return self.tasks.get(xid)

    def push(self, paths: list[str], dst: str, raw: bool = False,
             hidden: bool = False, xid: str | None = None) -> str:
        xid = xid or secrets.token_hex(6)
        task = Task(xid, "send", _title(paths), src=";".join(paths), dst=dst,
                    hidden=hidden)
        task.job = ""
        self._add(task)
        self.log.info("排队发送 xid=%s dst=%s items=%d raw=%s", xid, dst, len(paths), raw)
        self.queue.put({"xid": xid, "paths": list(paths), "dst": dst, "raw": raw})
        return xid

    def fetch(self, paths: list[str], dst: str) -> str:
        xid = secrets.token_hex(6)
        task = Task(xid, "recv", _title(paths), src=";".join(paths), dst=dst, state="等待对端")
        self._add(task)
        try:
            self.send({"t": protocol.FETCH_REQ, "xid": xid, "items": list(paths), "dst": dst})
        except Exception as exc:  # noqa: BLE001
            self._state(task, "失败", str(exc))
        return xid

    def serve_fetch(self, msg: dict) -> None:
        xid = msg.get("xid") or secrets.token_hex(6)
        if xid in self.tasks:
            return
        paths = list(msg.get("items") or [])
        dst = msg.get("dst") or ""
        task = Task(xid, "send", _title(paths), src=";".join(paths), dst=dst)
        self._add(task)
        self.log.info("对端请求拉取 xid=%s items=%d", xid, len(paths))
        self.queue.put({"xid": xid, "paths": paths, "dst": dst})

    def pause(self, xid: str) -> None:
        task = self.tasks.get(xid)
        if not task:
            return
        if task.direction == "decrypt":
            self._job_control(xid, "pause")
            return
        if task.direction == "send":
            task.paused = True
            task.pause_event.clear()
            self._state(task, "已暂停")
        else:
            task.paused = True
            try:
                self.send({"t": protocol.PAUSE, "xid": xid})
            except Exception as exc:  # noqa: BLE001
                self.log.warning("发送 pause 失败: %s", exc)
            self._state(task, "已暂停")

    def resume(self, xid: str) -> None:
        task = self.tasks.get(xid)
        if not task:
            return
        if task.direction == "decrypt":
            self._job_control(xid, "resume")
            return
        task.paused = False
        if task.direction == "send":
            task.pause_event.set()
            self._state(task, "传输中")
        else:
            try:
                self.send({"t": protocol.RESUME, "xid": xid})
            except Exception as exc:  # noqa: BLE001
                self.log.warning("发送 resume 失败: %s", exc)
            self._state(task, "传输中")

    def cancel(self, xid: str) -> None:
        task = self.tasks.get(xid)
        if not task:
            return
        if task.direction == "decrypt":
            self._job_control(xid, "cancel")
            return
        if task.direction == "send":
            task.cancel_event.set()
            task.pause_event.set()
            try:
                self.send({"t": protocol.CANCEL, "xid": xid})
            except Exception:  # noqa: BLE001
                pass
            self._state(task, "取消中")
        else:
            try:
                self.send({"t": protocol.CANCEL, "xid": xid})
            except Exception:  # noqa: BLE001
                pass
            self._clean_incoming(xid)
            self._state(task, "已取消")

    def clear_finished(self) -> None:
        with self.lock:
            xids = [xid for xid, task in self.tasks.items() if task.finished]
            for xid in xids:
                del self.tasks[xid]
        for xid in xids:
            self.post({"type": "task_remove", "xid": xid})

    def shutdown(self) -> None:
        self.running = False
        for task in list(self.tasks.values()):
            if task.direction == "send" and not task.finished:
                task.cancel_event.set()
                task.pause_event.set()
        for xid in list(self.incoming):
            self._clean_incoming(xid)
        self.queue.put(None)
        for job in list(self.jobs.values()):
            if job.watchdog:
                job.watchdog.cancel()
            if job.role == "worker" and job.temp_root:
                shutil.rmtree(job.temp_root, ignore_errors=True)
        self.jobs.clear()
        self.decrypt_active = None

    # ------------------------------------------------------------ 消息

    def handle_message(self, msg: dict, blob: bytes) -> bool:
        kind = msg.get("t")
        if kind == protocol.SEND_BEGIN:
            self._on_send_begin(msg)
            return True
        if kind == protocol.FILE_BEGIN:
            self._on_file_begin(msg)
            return True
        if kind == protocol.CHUNK:
            self._on_chunk(msg, blob)
            return True
        if kind == protocol.FILE_END:
            self._on_file_end(msg)
            return True
        if kind == protocol.SEND_DONE:
            self._on_done(msg)
            return True
        if kind == protocol.DECRYPT_REQ:
            self._on_decrypt_req(msg)
            return True
        if kind == protocol.DECRYPT_READY:
            self._on_decrypt_ready(msg)
            return True
        if kind == protocol.DECRYPT_DENIED:
            self._on_decrypt_denied(msg)
            return True
        if kind == protocol.DECRYPT_RESULT:
            self._on_decrypt_result(msg)
            return True
        if kind == protocol.FETCH_REQ:
            self.serve_fetch(msg)
            return True
        if kind in (protocol.PAUSE, protocol.RESUME, protocol.CANCEL, protocol.ABORT):
            self._on_control(msg)
            return True
        return False

    # ------------------------------------------------------------ 发送

    def _worker(self) -> None:
        while self.running:
            job = self.queue.get()
            if job is None:
                break
            try:
                if job.get("kind") == "decrypt_return":
                    target = self.jobs.get(job["xid"])
                    if target is not None:
                        self._run_return_phase(target)
                elif job.get("kind") == "decrypt_copy":
                    self._run_local_copy(job["xid"])
                else:
                    self._run_send(job)
            except Exception:  # noqa: BLE001
                self.log.exception("发送任务异常")

    def _run_return_phase(self, job: "DecryptJob") -> None:
        if job.xid not in self.jobs:
            return
        job.phase = "return"
        job.parent.phase = "解密回传"
        self._state(job.parent, "传输中")
        for index, target in enumerate(job.targets):
            if self.jobs.get(job.xid) is not job:
                return
            top = target.get("top") or ""
            kind = target.get("kind") or "dir"
            dst = target.get("dst") or ""
            source = _safe_top_path(job.temp_root, top)
            if source is None:
                job.failed.append({"rel": top or "", "error": "非法目标路径"})
                continue
            if not os.path.exists(fsutil.long_path(source)):
                continue
            files, dirs = fsutil.enumerate_items([source])
            kept_files, kept_dirs = [], []
            for item in files:
                if not self._decryptable(item["rel"]):
                    stripped = _strip_top(item["rel"], top) if kind == "dir" else item["rel"]
                    job.skipped.append({"rel": stripped, "reason": "扩展名不可解密"})
                    continue
                rel = _strip_top(item["rel"], top) if kind == "dir" else item["rel"]
                kept_files.append(dict(item, rel=rel))
            for rel in dirs:
                stripped = _strip_top(rel, top) if kind == "dir" else rel
                if stripped:
                    kept_dirs.append(stripped)
            if not kept_files and not kept_dirs:
                continue
            child = Task("%sr%d" % (job.xid, index), "send", job.parent.title,
                         dst=dst, total=sum(int(i["size"]) for i in kept_files),
                         hidden=True, job=job.xid)
            self._add(child)
            job.children.append(child.xid)
            self._run_send({
                "xid": child.xid,
                "plan": {"files": kept_files, "dirs": kept_dirs},
                "dst": dst,
                "raw": False,
            })
        if self.jobs.get(job.xid) is not job:
            return
        job.phase = "done"
        ok = not job.failed
        try:
            self.send({"t": protocol.DECRYPT_RESULT, "xid": job.xid, "ok": ok,
                       "skipped": job.skipped, "failed": job.failed})
        except Exception as exc:  # noqa: BLE001
            self.log.warning("发送解密结果失败 xid=%s: %s", job.xid, exc)
        job.parent.done = job.parent.total
        job.parent.phase = ""
        job.parent.skipped = list(job.skipped)
        job.parent.failed = list(job.failed)
        state = "已完成" if ok else "部分失败"
        self._state(job.parent, state, "" if ok else "部分文件未能解密")
        shutil.rmtree(job.temp_root, ignore_errors=True)
        self.log.info("解密作业结束 xid=%s state=%s skipped=%d failed=%d",
                      job.xid, state, len(job.skipped), len(job.failed))
        self._clear_job(job)

    def _run_send(self, job: dict) -> None:
        xid = job["xid"]
        task = self.tasks.get(xid)
        if task is None:
            return
        raw = bool(job.get("raw"))
        ok = False
        try:
            plan = job.get("plan")
            if plan is None:
                files, dirs = fsutil.enumerate_items(job["paths"])
            else:
                files, dirs = plan["files"], plan["dirs"]
            if not files and not dirs:
                self._fail(task, RuntimeError("没有可发送的文件"))
                return
            task.total = sum(int(item["size"]) for item in files)
            self._state(task, "已暂停" if task.paused else "传输中")
            self.send({
                "t": protocol.SEND_BEGIN,
                "xid": xid,
                "dst": job["dst"],
                "dirs": dirs,
                "files": [
                    {"rel": item["rel"], "size": item["size"], "mtime": item["mtime"]}
                    for item in files
                ],
            })
            all_ok = True
            for item in files:
                if task.cancel_event.is_set():
                    raise Cancelled()
                self.send({
                    "t": protocol.FILE_BEGIN,
                    "xid": xid,
                    "rel": item["rel"],
                    "size": item["size"],
                    "mtime": item["mtime"],
                })
                try:
                    sent = 0
                    for chunk in self._read_file(item["abs"], task, raw=raw):
                        self._wait(task)
                        if task.cancel_event.is_set():
                            raise Cancelled()
                        self.send({"t": protocol.CHUNK, "xid": xid, "n": len(chunk)}, chunk)
                        task.done += len(chunk)
                        sent += len(chunk)
                        self._progress(task)
                    expected = int(item["size"])
                    if sent == 0 and expected > 0:
                        # 宿主进程被策略拦截时可能读到 0 字节，不能当成成功
                        raise RuntimeError("读取为空（0/%d 字节）" % expected)
                    if raw and sent != expected:
                        raise RuntimeError("读取不完整：%d/%d 字节" % (sent, expected))
                    self.send({"t": protocol.FILE_END, "xid": xid, "rel": item["rel"],
                               "ok": True, "error": ""})
                except Cancelled:
                    raise
                except Exception as exc:  # noqa: BLE001
                    all_ok = False
                    task.error = "%s: %s" % (item["rel"], exc)
                    self._note_file_failure(task, item["rel"], str(exc))
                    self.log.warning("文件失败 xid=%s rel=%s: %s", xid, item["rel"], exc)
                    try:
                        self.send({"t": protocol.FILE_END, "xid": xid, "rel": item["rel"],
                                   "ok": False, "error": str(exc)})
                    except Exception:  # noqa: BLE001
                        pass
            if task.cancel_event.is_set():
                raise Cancelled()
            self.send({"t": protocol.SEND_DONE, "xid": xid, "ok": all_ok,
                       "error": task.error})
            ok = all_ok
            self._state(task, "已完成" if all_ok else "部分失败", task.error if not all_ok else "")
            self.log.info("发送结束 xid=%s ok=%s", xid, all_ok)
        except Cancelled:
            try:
                self.send({"t": protocol.ABORT, "xid": xid, "reason": "cancelled"})
            except Exception:  # noqa: BLE001
                pass
            self._state(task, "已取消")
            self.log.info("发送取消 xid=%s", xid)
        except Exception as exc:  # noqa: BLE001
            self._fail(task, exc)
        finally:
            self._on_leg_finished(task, ok)

    def _note_file_failure(self, task: Task, rel: str, error: str) -> None:
        job = self.jobs.get(task.job)
        if job is not None and job.role == "worker":
            job.failed.append({"rel": rel, "error": error})

    def _on_leg_finished(self, task: Task, ok: bool) -> None:
        job = self.jobs.get(task.job)
        if job is None:
            return
        if job.role != "requester" or job.phase != "upload":
            return
        if task.state == "已取消":
            job.parent.phase = ""
            self._state(job.parent, "已取消")
            self._clear_job(job)
            return
        if not ok:
            self._fail_job(job, task.error or "上传失败")
            return
        job.phase = "return"
        job.parent.phase = "解密回传"
        self._state(job.parent, "传输中")
        # 本地补齐放到独立线程，避免拖住回传进度；收尾时会等它结束
        threading.Thread(target=self._copy_plain_async, args=(job,),
                         name="decrypt-copy", daemon=True).start()

    def _copy_plain_async(self, job: DecryptJob) -> None:
        try:
            self._copy_plain_files(job)
        except Exception:  # noqa: BLE001
            self.log.exception("本地补齐异常 xid=%s", job.xid)
        finally:
            job.copy_done.set()

    def _copy_plain_files(self, job: DecryptJob) -> None:
        """把不可解密的扩展名文件原样复制到各自目标根，保证目录结构完整。"""
        targets: dict[str, dict] = {}
        for target in job.targets:
            try:
                fsutil.ensure_dir(target["dst"])
            except Exception as exc:  # noqa: BLE001
                job.failed.append({"rel": target.get("top") or "",
                                   "error": "目标目录不可用：%s" % exc})
                continue
            targets[str(target.get("top") or "").lower()] = target
        if not job.plain_files:
            return
        for item in job.plain_files:
            if self.jobs.get(job.xid) is not job:
                return
            rel = str(item["rel"])
            head, _, rest = rel.partition("\\")
            target = targets.get(head.lower())
            if target is None:
                job.failed.append({"rel": rel, "error": "没有对应的目标目录"})
                continue
            out_rel = rest if target.get("kind") == "dir" else rel
            if not out_rel:
                continue
            try:
                dest = fsutil.unique_path(fsutil.safe_join(target["dst"], out_rel))
                parent = os.path.dirname(dest)
                if parent:
                    fsutil.ensure_dir(parent)
                shutil.copy2(fsutil.long_path(item["abs"]), fsutil.long_path(dest))
                if _looks_ciphertext(item["abs"]):
                    job.skipped.append({"rel": rel, "reason": "疑似密文，已原样复制"})
                job.copied += 1
            except Exception as exc:  # noqa: BLE001
                job.failed.append({"rel": rel, "error": "复制失败：%s" % exc})
        job.parent.copied = job.copied
        self.log.info("原样复制 xid=%s copied=%d failed=%d",
                      job.xid, job.copied, len(job.failed))

    def _run_local_copy(self, xid: str) -> None:
        """纯本地补齐作业：没有可解密文件时只做目录镜像。"""
        job = self.jobs.get(xid)
        if job is None:
            return
        self._state(job.parent, "传输中")
        self._copy_plain_files(job)
        if self.jobs.get(xid) is not job:
            return
        ok = not job.failed
        job.parent.done = job.parent.total
        job.parent.phase = ""
        job.parent.skipped = list(job.skipped)
        job.parent.failed = list(job.failed)
        job.parent.copied = job.copied
        self._state(job.parent, "已完成" if ok else "部分失败",
                    "" if ok else "部分文件未能处理")
        self.log.info("本地补齐结束 xid=%s copied=%d failed=%d",
                      xid, job.copied, len(job.failed))
        self._clear_job(job)

    def _fail(self, task: Task, exc: Exception) -> None:
        try:
            self.send({"t": protocol.ABORT, "xid": task.xid, "reason": str(exc)})
        except Exception:  # noqa: BLE001
            pass
        self._state(task, "失败", str(exc))
        self.log.error("发送失败 xid=%s: %s", task.xid, exc)

    def _read_file(self, path: str, task: Task, raw: bool = False):
        if raw:
            with open(fsutil.long_path(path), "rb") as handle:
                while True:
                    data = handle.read(self.chunk)
                    if not data:
                        break
                    yield data
            return
        ext = os.path.splitext(path)[1].lower()
        host = self.config.host_for(ext)
        if host is None:
            with open(fsutil.long_path(path), "rb") as handle:
                while True:
                    data = handle.read(self.chunk)
                    if not data:
                        break
                    yield data
        else:
            first = True
            for data in self.helpers.read_chunks(host, path, self.chunk):
                if first:
                    first = False
                    if b"E-SafeNet" in data[:64] and b"LOCK" in data[:64]:
                        raise RuntimeError(
                            "读到密文，请检查 config.ini 的 [hosts] 映射（%s -> %s）"
                            % (ext, host)
                        )
                yield data

    def _wait(self, task: Task) -> None:
        while not task.pause_event.is_set():
            if task.cancel_event.wait(0.2):
                raise Cancelled()

    # ------------------------------------------------------------ 接收

    def _on_send_begin(self, msg: dict) -> None:
        xid = msg.get("xid") or ""
        if not xid:
            return
        if not self.allow_incoming:
            self.log.warning("发送端拒绝写入请求 xid=%s", xid)
            try:
                self.send({"t": protocol.ABORT, "xid": xid, "reason": "发送端不允许写入"})
            except Exception:  # noqa: BLE001
                pass
            return
        files = msg.get("files") or []
        dst = msg.get("dst") or ""
        existing = self.tasks.get(xid)
        if self.incoming_approval is not None and not (existing is not None and existing.direction == "recv"):
            total = sum(int(item.get("size") or 0) for item in files)
            approved = bool(self.incoming_approval({
                "xid": xid,
                "dst": dst,
                "count": len(files),
                "dirs": len(msg.get("dirs") or []),
                "total": total,
                "title": _title_from_files(files),
            }))
            if not approved:
                self.log.info("拒绝写入 xid=%s", xid)
                try:
                    self.send({"t": protocol.ABORT, "xid": xid, "reason": "发送端已拒绝写入"})
                except Exception:  # noqa: BLE001
                    pass
                return
        task = self.tasks.get(xid)
        if task is None or task.direction != "recv":
            task = Task(xid, "recv", _title_from_files(files), state="传输中")
            self._add(task)
        dst = task.dst if task.dst else dst
        task.dst = dst
        task.total = sum(int(item.get("size") or 0) for item in files)
        if not dst or not os.path.isdir(fsutil.long_path(dst)):
            self._state(task, "失败", "接收目录不存在: %s" % dst)
            try:
                self.send({"t": protocol.ABORT, "xid": xid, "reason": "接收目录不存在"})
            except Exception:  # noqa: BLE001
                pass
            return
        incoming = IncomingTransfer(dst)
        self.incoming[xid] = incoming
        for rel in msg.get("dirs") or []:
            try:
                fsutil.ensure_dir(fsutil.safe_join(dst, rel))
            except Exception as exc:  # noqa: BLE001
                self.log.warning("创建目录失败 %s: %s", rel, exc)
        self._state(task, "已暂停" if task.paused else "传输中")
        self.log.info("开始接收 xid=%s files=%d dst=%s", xid, len(files), dst)

    def _on_file_begin(self, msg: dict) -> None:
        xid = msg.get("xid") or ""
        incoming = self.incoming.get(xid)
        if incoming is None:
            return
        try:
            incoming.begin_file(msg)
        except Exception as exc:  # noqa: BLE001
            task = self.tasks.get(xid)
            if task:
                task.error = str(exc)
            try:
                self.send({"t": protocol.ABORT, "xid": xid, "reason": str(exc)})
            except Exception:  # noqa: BLE001
                pass

    def _on_chunk(self, msg: dict, blob: bytes) -> None:
        xid = msg.get("xid") or ""
        incoming = self.incoming.get(xid)
        if incoming is None:
            return
        try:
            incoming.write(blob)
        except Exception as exc:  # noqa: BLE001
            task = self.tasks.get(xid)
            if task:
                task.error = str(exc)
            try:
                self.send({"t": protocol.CANCEL, "xid": xid})
            except Exception:  # noqa: BLE001
                pass
            return
        task = self.tasks.get(xid)
        if task:
            task.done += len(blob)
            self._progress(task)
        if task and task.job:
            job = self.jobs.get(task.job)
            if job is not None and job.role == "worker" and job.phase == "upload":
                job.last_progress = time.time()

    def _on_file_end(self, msg: dict) -> None:
        xid = msg.get("xid") or ""
        incoming = self.incoming.get(xid)
        if incoming is None:
            return
        incoming.finish(bool(msg.get("ok")))
        task = self.tasks.get(xid)
        if task and not msg.get("ok") and msg.get("error"):
            task.error = "%s: %s" % (msg.get("rel") or "", msg.get("error"))
        if task and not msg.get("ok"):
            self._note_file_failure(task, msg.get("rel") or "", msg.get("error") or "")

    def _on_done(self, msg: dict) -> None:
        xid = msg.get("xid") or ""
        incoming = self.incoming.pop(xid, None)
        if incoming:
            incoming.abort()
        task = self.tasks.get(xid)
        if task is None:
            return
        if task.state == "已取消":
            return
        ok = bool(msg.get("ok"))
        self._state(task, "已完成" if ok else "部分失败", msg.get("error") or task.error)
        self.log.info("接收结束 xid=%s ok=%s", xid, ok)
        if task.hidden and task.job:
            job = self.jobs.get(task.job)
            if job is not None and job.role == "worker" and job.phase == "upload":
                self.queue.put({"xid": job.xid, "kind": "decrypt_return"})

    def _on_control(self, msg: dict) -> None:
        xid = msg.get("xid") or ""
        task = self.tasks.get(xid)
        kind = msg.get("t")
        if task is None:
            if kind == protocol.ABORT:
                self._clean_incoming(xid)
            if kind in (protocol.CANCEL, protocol.ABORT) and xid == self.pending_decrypt:
                self.cancelled_pending.add(xid)
            return
        if task.direction == "decrypt":
            if kind in (protocol.CANCEL, protocol.ABORT):
                job = self.jobs.get(xid)
                if job is not None:
                    self._fail_job(job, msg.get("reason") or "对端已中止")
            return
        if task.finished:
            if kind == protocol.ABORT:
                self._clean_incoming(xid)
                if task.direction == "send" and task.state == "已完成":
                    self._state(task, "失败", msg.get("reason") or "对端中止")
            return
        if kind == protocol.PAUSE:
            task.paused = True
            task.pause_event.clear()
            self._state(task, "已暂停")
        elif kind == protocol.RESUME:
            task.paused = False
            task.pause_event.set()
            if not task.finished:
                self._state(task, "传输中")
        elif kind == protocol.CANCEL:
            if task.direction == "recv":
                self._clean_incoming(xid)
                self._state(task, "已取消")
            else:
                task.cancel_event.set()
                task.pause_event.set()
        elif kind == protocol.ABORT:
            if task.direction == "recv":
                self._clean_incoming(xid)
                self._state(task, "失败", msg.get("reason") or "对端中止")
            else:
                task.cancel_event.set()
                task.pause_event.set()
                self._state(task, "失败", msg.get("reason") or "对端中止")
        if task.hidden and task.job:
            job = self.jobs.get(task.job)
            if (job is not None and job.role == "worker" and job.phase == "upload"
                    and kind in (protocol.CANCEL, protocol.ABORT)):
                self._fail_job(job, "接收端已取消")

    def _clean_incoming(self, xid: str) -> None:
        incoming = self.incoming.pop(xid, None)
        if incoming:
            incoming.abort()

    # ------------------------------------------------------------ 一键解密

    def _targets_from_tops(self, tops: list[dict]) -> list[dict]:
        targets = []
        for item in tops:
            path = item["path"]
            top = item["top"]
            if item["kind"] == "dir":
                dst = os.path.join(os.path.dirname(path), top + "_明文")
            else:
                dst = os.path.dirname(path)
            targets.append({"top": top, "kind": item["kind"], "dst": dst})
        return targets

    def _decryptable(self, rel: str) -> bool:
        ext = os.path.splitext(rel)[1].lower()
        return ext in self.config.hosts

    def _requester_exts(self) -> set:
        """接收端该上传哪些扩展名：以发送端下发的清单为准，没拿到才退回本机配置。"""
        if self.peer_hosts:
            return {str(ext).lower() for ext in self.peer_hosts}
        return set(self.config.hosts)

    def begin_decrypt(self, paths: list[str]) -> str:
        """接收端发起一键解密，返回父任务 xid。"""
        if self.role != "receiver":
            raise RuntimeError("仅接收端可以发起解密")
        files, dirs, tops = fsutil.enumerate_paths(paths, unique_tops=True)
        if not files and not dirs:
            raise RuntimeError("没有可解密的项目")
        targets = self._targets_from_tops(tops)
        allowed = self._requester_exts()
        sendable, plain = [], []
        for item in files:
            if os.path.splitext(item["rel"])[1].lower() in allowed:
                sendable.append(item)
            else:
                plain.append(item)
        if not sendable and not plain:
            raise RuntimeError("没有可解密的项目")
        total = sum(int(item["size"]) for item in sendable)
        xid = secrets.token_hex(6)
        with self._decrypt_lock:
            if self.decrypt_active:
                raise RuntimeError("已有解密作业进行中")
            self.decrypt_active = xid
        state = "准备上传" if sendable else "传输中"
        phase = "准备上传" if sendable else "补齐未加密文件"
        task = Task(xid, "decrypt", _title(paths), src=";".join(paths), dst="",
                    total=total * 2, state=state, phase=phase)
        self._add(task)
        job = DecryptJob(xid=xid, role="requester", targets=targets, total=total,
                         parent=task, files=sendable, plain_files=plain, dirs=dirs)
        self.jobs[xid] = job
        if not sendable:
            # 选中项里没有可解密扩展名：只做本地镜像补齐，不打扰发送端
            self.queue.put({"xid": xid, "kind": "decrypt_copy"})
            self.log.info("本地补齐开始 xid=%s plain=%d targets=%d",
                          xid, len(plain), len(targets))
            return xid
        job.watchdog = threading.Timer(180, self._decrypt_timeout, args=(xid,))
        job.watchdog.daemon = True
        job.watchdog.start()
        try:
            self.send({
                "t": protocol.DECRYPT_REQ,
                "xid": xid,
                "targets": targets,
                "dirs": dirs,
                "files": [
                    {"rel": item["rel"], "size": item["size"], "mtime": item["mtime"]}
                    for item in sendable
                ],
                "total": total,
            })
        except Exception as exc:  # noqa: BLE001
            self._fail_job(job, str(exc))
            raise
        self.log.info("发起解密 xid=%s files=%d plain=%d targets=%d",
                      xid, len(sendable), len(plain), len(targets))
        return xid

    def _decrypt_timeout(self, xid: str) -> None:
        job = self.jobs.get(xid)
        if job is None or job.phase != "awaiting":
            return
        self._fail_job(job, "发送端未响应")

    def _upload_watchdog(self, xid: str) -> None:
        job = self.jobs.get(xid)
        if job is None or job.role != "worker" or job.phase != "upload":
            return
        idle = time.time() - job.last_progress
        if idle >= 120:
            self._fail_job(job, "接收端上传超时")
            return
        timer = threading.Timer(max(10.0, 150.0 - idle), self._upload_watchdog, args=(xid,))
        timer.daemon = True
        job.watchdog = timer
        timer.start()

    def _on_decrypt_ready(self, msg: dict) -> None:
        job = self.jobs.get(msg.get("xid") or "")
        if job is None or job.role != "requester" or job.phase != "awaiting":
            return
        if job.watchdog:
            job.watchdog.cancel()
        temp = msg.get("dst") or ""
        if not temp:
            self._fail_job(job, "发送端未返回临时目录")
            return
        job.phase = "upload"
        job.parent.phase = "上传"
        # 回传腿先登记好，避免发送端先到帧时被当成普通接收任务冒出一行界面
        for index, target in enumerate(job.targets):
            dst = target["dst"]
            try:
                fsutil.ensure_dir(dst)
            except Exception as exc:  # noqa: BLE001
                self._fail_job(job, "目标目录不可用：%s" % exc)
                return
            back = Task("%sr%d" % (job.xid, index), "recv", job.parent.title,
                        dst=dst, hidden=True, job=job.xid, state="等待")
            self._add(back)
            job.children.append(back.xid)
        child = Task(job.xid + "u", "send", job.parent.title, dst=temp,
                     total=job.total, hidden=True, job=job.xid)
        self._add(child)
        job.children.append(child.xid)
        self._state(job.parent, "传输中")
        self.queue.put({
            "xid": child.xid,
            "plan": {"files": job.files, "dirs": job.dirs},
            "dst": temp,
            "raw": True,
        })

    def _on_decrypt_denied(self, msg: dict) -> None:
        job = self.jobs.get(msg.get("xid") or "")
        if job is None or job.role != "requester":
            return
        self._fail_job(job, msg.get("reason") or "发送端已拒绝")

    def _on_decrypt_result(self, msg: dict) -> None:
        job = self.jobs.get(msg.get("xid") or "")
        if job is None or job.role != "requester":
            return
        # 本地补齐可能还在跑，等它结束再收尾，避免「显示已完成但文件没拷完」
        threading.Thread(target=self._finalize_decrypt, args=(job, dict(msg)),
                         name="decrypt-final", daemon=True).start()

    def _finalize_decrypt(self, job: DecryptJob, msg: dict) -> None:
        if not job.copy_done.wait(600):
            self.log.warning("等待本地补齐超时 xid=%s", job.xid)
        if self.jobs.get(job.xid) is not job:
            return
        job.skipped.extend(msg.get("skipped") or [])
        job.failed.extend(msg.get("failed") or [])
        ok = bool(msg.get("ok")) and not job.failed
        if job.failed:
            state, error = "部分失败", "部分文件未能解密"
        elif ok:
            state, error = "已完成", ""
        else:
            state, error = "失败", "发送端未完成解密"
        job.parent.done = job.parent.total
        job.parent.phase = ""
        job.parent.skipped = list(job.skipped)
        job.parent.failed = list(job.failed)
        job.parent.copied = job.copied
        self._state(job.parent, state, error)
        self.log.info("解密完成 xid=%s state=%s skipped=%d copied=%d failed=%d",
                      job.xid, state, len(job.skipped), job.copied, len(job.failed))
        self._clear_job(job)

    def _clear_job(self, job: DecryptJob) -> None:
        if job.watchdog:
            job.watchdog.cancel()
            job.watchdog = None
        job.copy_done.set()
        with self.lock:
            for child_xid in job.children:
                self.tasks.pop(child_xid, None)
        self.jobs.pop(job.xid, None)
        if self.decrypt_active == job.xid:
            self.decrypt_active = None

    def _fail_job(self, job: DecryptJob, reason: str) -> None:
        if job.watchdog:
            job.watchdog.cancel()
            job.watchdog = None
        job.copy_done.set()
        for child_xid in list(job.children):
            child = self.tasks.get(child_xid)
            if child is not None and not child.finished:
                if child.direction == "recv":
                    try:
                        self.send({"t": protocol.CANCEL, "xid": child.xid})
                    except Exception:  # noqa: BLE001
                        pass
                child.cancel_event.set()
                child.pause_event.set()
        if job.role == "requester":
            try:
                self.send({"t": protocol.CANCEL, "xid": job.xid})
            except Exception:  # noqa: BLE001
                pass
        else:
            try:
                self.send({"t": protocol.ABORT, "xid": job.xid, "reason": reason})
            except Exception:  # noqa: BLE001
                pass
        job.parent.phase = ""
        job.parent.error = reason
        self._state(job.parent, "失败")
        if job.role == "worker" and job.temp_root:
            shutil.rmtree(job.temp_root, ignore_errors=True)
            self.log.info("清理解密临时目录 %s", job.temp_root)
        self.jobs.pop(job.xid, None)
        if self.decrypt_active == job.xid:
            self.decrypt_active = None
        self.log.warning("解密作业失败 xid=%s: %s", job.xid, reason)

    def _on_decrypt_req(self, msg: dict) -> None:
        # 连接建立即视为授权读取（拉取同样能拿到明文），解密默认不再逐次审批；
        # 若调用方显式设置了 decrypt_approval，仍会走人工确认。
        if self.role != "sender":
            return
        threading.Thread(target=self._accept_decrypt, args=(dict(msg),),
                         name="decrypt-accept", daemon=True).start()

    def _deny_decrypt(self, xid: str, reason: str) -> None:
        if not xid:
            return
        self.cancelled_pending.discard(xid)
        with self._decrypt_lock:
            if self.pending_decrypt == xid:
                self.pending_decrypt = None
        try:
            self.send({"t": protocol.DECRYPT_DENIED, "xid": xid, "reason": reason})
        except Exception:  # noqa: BLE001
            pass
        self.log.info("拒绝解密 xid=%s: %s", xid, reason)

    def _accept_decrypt(self, msg: dict) -> None:
        """在工作线程中等待审批，避免阻塞读线程。"""
        xid = msg.get("xid") or ""
        if not xid:
            return
        with self._decrypt_lock:
            busy = self.decrypt_active is not None or self.pending_decrypt is not None
            if not busy:
                self.pending_decrypt = xid
        if busy:
            self._deny_decrypt(xid, "发送端已有解密作业进行中")
            return
        if not self.config.hosts:
            self._deny_decrypt(xid, "发送端未配置可解密的扩展名")
            return
        files = msg.get("files") or []
        usable, skipped = [], []
        for item in files:
            if self._decryptable(str(item.get("rel") or "")):
                usable.append(item)
            else:
                skipped.append({"rel": item.get("rel") or "",
                                "reason": "扩展名不可解密"})
        if not usable:
            self._deny_decrypt(xid, "没有可解密的文件")
            return
        self.decrypt_active = xid
        try:
            total = sum(int(item.get("size") or 0) for item in usable)
            free_bytes = _free_bytes(self.temp_base)
            if 0 < free_bytes < total + _DECRYPT_RESERVE:
                self._deny_decrypt(xid, "发送端临时空间不足（需要 %s）"
                                   % fsutil.format_size(total))
                return
            free = fsutil.format_size(free_bytes) if free_bytes else ""
            info = {
                "xid": xid,
                "peer": self.peer_label,
                "targets": len(msg.get("targets") or []),
                "count": len(usable),
                "skipped": len(files) - len(usable),
                "total": total,
                "free": free,
                "dirs": len(msg.get("dirs") or []),
            }
            if self.decrypt_approval is not None and not self.decrypt_approval(info):
                self._deny_decrypt(xid, "已拒绝")
                return
            if xid in self.cancelled_pending:
                self.cancelled_pending.discard(xid)
                self.log.info("解密请求已被对端取消 xid=%s", xid)
                return
            temp = os.path.join(self.temp_base, xid)
            try:
                fsutil.ensure_dir(temp)
            except Exception as exc:  # noqa: BLE001
                self._deny_decrypt(xid, "临时目录创建失败：%s" % exc)
                return
            parent = Task(xid, "decrypt", _title_from_files(usable), dst="",
                          total=total * 2, state="传输中", phase="接收密文")
            self._add(parent)
            job = DecryptJob(xid=xid, role="worker",
                             targets=list(msg.get("targets") or []), phase="upload",
                             total=total, parent=parent, files=usable,
                             dirs=list(msg.get("dirs") or []), temp_root=temp,
                             skipped=skipped)
            self.jobs[xid] = job
            child = Task(xid + "u", "recv", parent.title, dst=temp,
                         hidden=True, job=xid, state="等待")
            self._add(child)
            job.children.append(child.xid)
            self.send({"t": protocol.DECRYPT_READY, "xid": xid, "dst": temp})
            job.last_progress = time.time()
            job.watchdog = threading.Timer(180, self._upload_watchdog, args=(xid,))
            job.watchdog.daemon = True
            job.watchdog.start()
            self.log.info("接受解密 xid=%s files=%d temp=%s", xid, len(usable), temp)
        except Exception:  # noqa: BLE001
            self.log.exception("解密请求处理失败 xid=%s", xid)
            if self.decrypt_active == xid:
                self.decrypt_active = None
            self._deny_decrypt(xid, "发送端内部错误")
        finally:
            if self.pending_decrypt == xid:
                self.pending_decrypt = None
            if self.decrypt_active == xid and xid not in self.jobs:
                self.decrypt_active = None

    def _job_control(self, xid: str, action: str) -> None:
        job = self.jobs.get(xid)
        if job is None:
            return
        if action == "pause":
            job.parent.paused = True
            job.parent.phase = "已暂停"
            for child_xid in job.children:
                child = self.tasks.get(child_xid)
                if child is not None and not child.finished:
                    child.paused = True
                    if child.direction == "recv":
                        try:
                            self.send({"t": protocol.PAUSE, "xid": child.xid})
                        except Exception:  # noqa: BLE001
                            pass
                    else:
                        child.pause_event.clear()
            self._state(job.parent, "已暂停")
            return
        if action == "resume":
            job.parent.paused = False
            for child_xid in job.children:
                child = self.tasks.get(child_xid)
                if child is not None and not child.finished:
                    child.paused = False
                    if child.direction == "recv":
                        try:
                            self.send({"t": protocol.RESUME, "xid": child.xid})
                        except Exception:  # noqa: BLE001
                            pass
                    else:
                        child.pause_event.set()
            self._state(job.parent, "传输中")
            return
        # cancel
        for child_xid in job.children:
            child = self.tasks.get(child_xid)
            if child is not None and not child.finished:
                if child.direction == "recv":
                    try:
                        self.send({"t": protocol.CANCEL, "xid": child.xid})
                    except Exception:  # noqa: BLE001
                        pass
                else:
                    child.cancel_event.set()
                    child.pause_event.set()
        try:
            self.send({"t": protocol.CANCEL, "xid": job.xid})
        except Exception:  # noqa: BLE001
            pass
        job.parent.phase = ""
        self._state(job.parent, "已取消")
        self.log.info("解密已取消 xid=%s", xid)
        if job.role == "worker" and job.temp_root:
            shutil.rmtree(job.temp_root, ignore_errors=True)
        self._clear_job(job)

    def on_disconnect(self, reason: str) -> None:
        """连接断开时把所有进行中的解密作业收敛掉。"""
        for job in list(self.jobs.values()):
            self._fail_job(job, reason)

    # ------------------------------------------------------------ 任务事件

    def _add(self, task: Task) -> None:
        with self.lock:
            self.tasks[task.xid] = task
        if task.hidden:
            if task.job:
                self._sync_parent(task)
            return
        self.post({"type": "task_add", "task": task})

    def _state(self, task: Task, state: str, error: str = "") -> None:
        task.state = state
        if error:
            task.error = error
        task.last_emit = time.time()
        if task.hidden:
            self._sync_parent(task)
            return
        self.post({"type": "task_update", "task": task})

    def _progress(self, task: Task) -> None:
        now = time.time()
        if task.done >= task.total or now - task.last_emit >= 0.1:
            task.last_emit = now
            if task.hidden:
                self._sync_parent(task)
                return
            self.post({"type": "task_update", "task": task})

    def _sync_parent(self, task: Task) -> None:
        """隐藏子任务的进度汇总到父任务。"""
        job = self.jobs.get(task.job)
        if job is None or job.parent is None:
            return
        done = 0
        for child_xid in job.children:
            child = self.tasks.get(child_xid)
            if child is not None:
                done += child.done
        job.parent.done = min(done, job.parent.total)
        self.post({"type": "task_update", "task": job.parent})


def _title(paths: list[str]) -> str:
    if not paths:
        return "空任务"
    first = os.path.basename(paths[0].rstrip("\\/")) or paths[0]
    if len(paths) == 1:
        return first
    return "%s 等 %d 项" % (first, len(paths))


def _title_from_files(files: list[dict]) -> str:
    if not files:
        return "接收任务"
    first = os.path.basename(str(files[0].get("rel") or "").replace("\\", "/")) or "接收任务"
    if len(files) == 1:
        return first
    return "%s 等 %d 个文件" % (first, len(files))


def _strip_top(rel: str, top: str) -> str:
    """把以 top 开头的相对路径剥掉顶层段。"""
    if rel == top:
        return ""
    prefix = top + "\\"
    if rel.startswith(prefix):
        return rel[len(prefix):]
    return rel


def _looks_ciphertext(path: str) -> bool:
    """按亿赛通密文文件头判断，用于提示"原样复制但可能仍是密文"。"""
    try:
        with open(fsutil.long_path(path), "rb") as handle:
            head = handle.read(64)
    except OSError:
        return False
    return b"E-SafeNet" in head and b"LOCK" in head


def _safe_top_path(root: str, top: str):
    """把顶层项名安全拼到临时根下；非法（空、含分隔符、盘符、..、越界）返回 None。"""
    if not top or top in (".", ".."):
        return None
    if os.path.isabs(top) or os.path.dirname(top) or ":" in top:
        return None
    root_abs = os.path.abspath(root)
    source = os.path.abspath(os.path.join(root_abs, top))
    try:
        if os.path.commonpath([root_abs, source]) != root_abs:
            return None
    except ValueError:
        return None
    return source


def _free_bytes(base: str) -> int:
    """临时目录所在盘的剩余字节；取不到返回 0（按未知处理，不做空间预检）。"""
    for path in (base, tempfile.gettempdir()):
        try:
            return shutil.disk_usage(path).free
        except OSError:
            continue
    return 0


@dataclass
class DecryptJob:
    xid: str
    role: str                       # requester / worker
    targets: list
    phase: str = "awaiting"         # awaiting / upload / return / done
    total: int = 0
    parent: Task | None = None
    children: list = field(default_factory=list)
    files: list = field(default_factory=list)
    plain_files: list = field(default_factory=list)
    dirs: list = field(default_factory=list)
    temp_root: str = ""
    skipped: list = field(default_factory=list)
    failed: list = field(default_factory=list)
    copied: int = 0
    copy_done: threading.Event = field(default_factory=threading.Event)
    watchdog: threading.Timer | None = None
    last_progress: float = 0.0
