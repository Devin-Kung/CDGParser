"""连接、审批、RPC 与传输调度。"""

from __future__ import annotations

import os
import socket
import threading
from pathlib import Path

from . import fsutil, protocol
from .helper import HelperPool
from .transfer import TransferManager

RPC_TIMEOUT = 15


class PeerNode:
    def __init__(self, config, post, log, role: str):
        self.config = config
        self.post = post
        self.log = log
        self.role = role

        self.sock: socket.socket | None = None
        self.send_lock = threading.Lock()
        self.rid = 0
        self.pending: dict[str, list] = {}
        self.pending_lock = threading.Lock()

        self.connected = threading.Event()
        self.running = True
        self.peer_name = ""
        self.peer_ip = ""
        self.peer_home = ""
        self.approve = None  # callable(ip, name) -> bool
        self.approval_aborted = None  # callable()，审批期间对端断开时通知界面关闭弹窗
        self.expected_code = ""  # 发送端连接码，空表示不使用
        self.peer_proto = 1
        self.peer_hosts: dict[str, str] = {}

        self.server_sock: socket.socket | None = None
        self.server_port: int | None = None
        self.accept_thread: threading.Thread | None = None
        self.reader_thread: threading.Thread | None = None
        self._connect_lock = threading.Lock()
        self._connecting_sock: socket.socket | None = None
        self._connect_cancel = threading.Event()

        self.helpers = HelperPool(config, log)
        self.transfers = TransferManager(
            config, self.helpers, self.send_msg, post, log,
            allow_incoming=True,
            role=role,
        )

    # ------------------------------------------------------------ 收发

    def send_msg(self, obj: dict, blob: bytes = b"") -> None:
        sock = self.sock
        if sock is None:
            raise ConnectionError("未连接")
        protocol.send_frame(sock, obj, blob, self.send_lock)

    def rpc(self, obj: dict, callback) -> None:
        self.rid += 1
        rid = str(self.rid)
        timer = threading.Timer(RPC_TIMEOUT, self._rpc_timeout, args=(rid,))
        timer.daemon = True
        with self.pending_lock:
            self.pending[rid] = [callback, timer]
        timer.start()
        obj["rid"] = rid
        try:
            self.send_msg(obj)
        except Exception as exc:  # noqa: BLE001
            item = self._pop_pending(rid)
            if item:
                callback(None, str(exc))

    def _rpc_timeout(self, rid: str) -> None:
        item = self._pop_pending(rid)
        if item:
            item[0](None, "请求超时")

    def _pop_pending(self, rid):
        with self.pending_lock:
            return self.pending.pop(rid, None)

    def _fail_pending(self, reason: str) -> None:
        with self.pending_lock:
            items = list(self.pending.values())
            self.pending.clear()
        for callback, timer in items:
            timer.cancel()
            try:
                callback(None, reason)
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------ 服务端

    def start_server(self, port: int, code: str = "") -> int:
        self.expected_code = (code or "").strip()
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(("0.0.0.0", port))
        server.listen(5)
        server.settimeout(0.5)
        self.server_sock = server
        self.server_port = server.getsockname()[1]
        self.accept_thread = threading.Thread(
            target=self._accept_loop, name="accept", daemon=True,
        )
        self.accept_thread.start()
        self.log.info("服务端监听 0.0.0.0:%s", self.server_port)
        return self.server_port

    def _accept_loop(self) -> None:
        while self.running and self.server_sock is not None:
            try:
                conn, addr = self.server_sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            if self.connected.is_set():
                try:
                    conn.close()
                except OSError:
                    pass
                continue
            try:
                self._handshake(conn, addr)
            except Exception as exc:  # noqa: BLE001
                self.log.warning("连接握手失败 %s: %s", addr, exc)
                try:
                    conn.close()
                except OSError:
                    pass

    def _handshake(self, conn: socket.socket, addr) -> None:
        conn.settimeout(10)
        msg, _ = protocol.recv_frame(conn)
        if msg.get("t") != protocol.HELLO:
            raise RuntimeError("非 hello 消息")
        ip = addr[0]
        peer_name = msg.get("name") or ip
        supplied_code = str(msg.get("code") or "").strip()
        if self.expected_code:
            if supplied_code:
                if supplied_code != self.expected_code:
                    try:
                        protocol.send_frame(conn, {"t": protocol.HELLO_DENIED, "reason": "连接码错误"})
                    finally:
                        conn.close()
                    self.log.info("连接码错误，拒绝 %s", ip)
                    return
                allowed = True
                self.log.info("连接码验证通过 %s", ip)
            else:
                allowed = self._request_approval(conn, ip, peer_name)
        else:
            allowed = self._request_approval(conn, ip, peer_name)
        if not allowed:
            try:
                protocol.send_frame(conn, {"t": protocol.HELLO_DENIED, "reason": "已拒绝"})
            finally:
                conn.close()
            self.log.info("拒绝连接 %s", ip)
            return
        protocol.send_frame(conn, {
            "t": protocol.HELLO_OK,
            "name": socket.gethostname(),
            "host": "windows",
            "home": str(Path.home()),
            "proto": protocol.PROTO_VERSION,
            "decrypt_hosts": dict(self.config.hosts),
        })
        conn.settimeout(None)
        self.sock = conn
        self.peer_ip = ip
        self.peer_name = peer_name
        self.peer_home = msg.get("home") or ""
        self.peer_proto = int(msg.get("proto") or 1)
        self.connected.set()
        self._start_reader(conn)
        self.log.info("接受连接 %s (%s)", self.peer_name, ip)
        self.transfers.peer_label = "%s (%s)" % (self.peer_name, ip)
        self.post({"type": "connected", "name": self.peer_name, "ip": ip,
                   "home": self.peer_home, "role": self.role,
                   "proto": self.peer_proto})

    def _request_approval(self, conn: socket.socket, ip: str, name: str) -> bool:
        """等待发送端用户审批；审批期间若对端断开（接收端取消连接）则立即结束。"""
        if self.approve is None:
            return False
        abort = threading.Event()

        def watch() -> None:
            try:
                conn.settimeout(0.25)
                while not abort.is_set():
                    try:
                        data = conn.recv(1, socket.MSG_PEEK)
                    except socket.timeout:
                        continue
                    except OSError:
                        data = b""
                    if not data:
                        if not abort.is_set():
                            self.log.info("审批期间对端已断开，取消审批 %s", ip)
                            self._notify_approval_aborted()
                        abort.set()
                        return
            finally:
                try:
                    conn.settimeout(10)
                except OSError:
                    pass

        watcher = threading.Thread(target=watch, name="approval-watch", daemon=True)
        watcher.start()
        try:
            return bool(self.approve(ip, name))
        finally:
            abort.set()
            watcher.join(1.0)

    def _notify_approval_aborted(self) -> None:
        hook = self.approval_aborted
        if hook is None:
            return
        try:
            hook()
        except Exception:  # noqa: BLE001
            self.log.exception("通知审批取消失败")

    # ------------------------------------------------------------ 客户端

    def connect(self, host: str, port: int, code: str = "") -> None:
        # 每次连接使用独立的取消事件，避免上一次取消影响新的连接
        with self._connect_lock:
            cancel = threading.Event()
            self._connect_cancel = cancel
        conn = socket.create_connection((host, port), timeout=10)
        if cancel.is_set():
            conn.close()
            raise RuntimeError("已取消")
        with self._connect_lock:
            self._connecting_sock = conn
        conn.settimeout(65)
        try:
            protocol.send_frame(conn, {
                "t": protocol.HELLO,
                "name": socket.gethostname(),
                "host": "windows",
                "home": str(Path.home()),
                "proto": protocol.PROTO_VERSION,
                "code": (code or "").strip(),
            })
            msg, _ = protocol.recv_frame(conn)
            if cancel.is_set():
                raise RuntimeError("已取消")
            if msg.get("t") != protocol.HELLO_OK:
                raise RuntimeError(msg.get("reason") or "连接被拒绝")
            conn.settimeout(None)
        except Exception:
            conn.close()
            raise
        finally:
            with self._connect_lock:
                self._connecting_sock = None
        if cancel.is_set():
            conn.close()
            raise RuntimeError("已取消")
        self.sock = conn
        self.peer_ip = host
        self.peer_name = msg.get("name") or host
        self.peer_home = msg.get("home") or ""
        self.peer_proto = int(msg.get("proto") or 1)
        self.peer_hosts = {str(k).lower(): str(v) for k, v in
                           (msg.get("decrypt_hosts") or {}).items()}
        self.transfers.peer_hosts = self.peer_hosts
        self.connected.set()
        self._start_reader(conn)
        self.log.info("已连接 %s:%s (%s) 对端可解密=%d 类",
                      host, port, self.peer_name, len(self.peer_hosts))
        self.transfers.peer_label = "%s (%s)" % (self.peer_name, host)
        self.post({"type": "connected", "name": self.peer_name, "ip": host,
                   "home": self.peer_home, "role": self.role,
                   "proto": self.peer_proto,
                   "decrypt_hosts": dict(self.peer_hosts)})

    def cancel_connect(self) -> None:
        """取消正在进行的连接（等待握手/审批阶段）。"""
        self._connect_cancel.set()
        with self._connect_lock:
            conn = self._connecting_sock
        if conn is not None:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                conn.close()
            except OSError:
                pass

    # ------------------------------------------------------------ 读线程

    def _start_reader(self, sock: socket.socket) -> None:
        self.reader_thread = threading.Thread(
            target=self._read_loop, args=(sock,), name="reader", daemon=True,
        )
        self.reader_thread.start()

    def _read_loop(self, sock: socket.socket) -> None:
        try:
            while self.running:
                msg, blob = protocol.recv_frame(sock)
                self._dispatch(msg, blob)
        except Exception as exc:  # noqa: BLE001
            if self.running:
                self.log.warning("读线程结束: %s", exc)
        finally:
            self._teardown("连接已断开", sock)

    def _dispatch(self, msg: dict, blob: bytes) -> None:
        kind = msg.get("t")
        if kind in (protocol.ROOTS_RES, protocol.LIST_RES):
            item = self._pop_pending(str(msg.get("rid")))
            if item:
                item[1].cancel()
                item[0](msg, None)
            return
        if kind == protocol.ROOTS_REQ:
            self._reply_roots(msg)
            return
        if kind == protocol.LIST_REQ:
            self._reply_list(msg)
            return
        if kind == protocol.ERROR:
            self.log.warning("对端错误: %s", msg.get("message"))
            self.post({"type": "notice", "text": "对端错误: %s" % msg.get("message")})
            return
        if self.transfers.handle_message(msg, blob):
            return
        self.log.warning("未知消息类型: %s", kind)

    # ------------------------------------------------------------ 对端请求

    def request_roots(self, callback) -> None:
        self.rpc({"t": protocol.ROOTS_REQ}, callback)

    def request_list(self, path: str, callback) -> None:
        self.rpc({"t": protocol.LIST_REQ, "path": path}, callback)

    def _reply_roots(self, msg: dict) -> None:
        try:
            roots = [{"path": d, "label": d} for d in fsutil.list_drives()]
            self.send_msg({
                "t": protocol.ROOTS_RES, "rid": msg.get("rid"),
                "roots": roots, "error": "",
            })
        except Exception as exc:  # noqa: BLE001
            self.send_msg({
                "t": protocol.ROOTS_RES, "rid": msg.get("rid"),
                "roots": [], "error": str(exc),
            })

    def _reply_list(self, msg: dict) -> None:
        path = msg.get("path") or ""
        try:
            entries = fsutil.list_dir(path)
            for entry in entries:
                entry["path"] = os.path.join(path, entry["name"]) if path else entry["name"]
                if not entry.get("dir"):
                    entry["configured"] = not self.config.is_unconfigured(entry.get("ext") or "")
            error = ""
        except Exception as exc:  # noqa: BLE001
            entries = []
            error = str(exc)
        try:
            self.send_msg({
                "t": protocol.LIST_RES, "rid": msg.get("rid"),
                "path": path, "entries": entries, "error": error,
            })
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------ 断开

    def _teardown(self, reason: str, sock: socket.socket | None = None) -> None:
        if sock is not None and self.sock is not sock:
            return
        current, self.sock = self.sock, None
        was_connected = self.connected.is_set()
        self.connected.clear()
        self.peer_hosts = {}
        self.transfers.peer_hosts = {}
        if current is not None:
            try:
                current.close()
            except OSError:
                pass
        self.transfers.on_disconnect(reason)
        self._fail_pending(reason)
        if was_connected:
            self.log.info("断开连接: %s", reason)
            self.post({"type": "disconnected", "reason": reason})

    def disconnect(self) -> None:
        """关闭当前会话，但保留监听（发送端可以继续接受新连接）。"""
        self._teardown("已断开")

    def shutdown(self) -> None:
        self.running = False
        if self.server_sock is not None:
            try:
                self.server_sock.close()
            except OSError:
                pass
            self.server_sock = None
        self._teardown("程序退出")
        self.transfers.shutdown()
        self.helpers.close_all()
