"""pywebview 界面桥接。

HTML 负责视觉与交互，Python 负责传输、helper 和配置。
所有网络/传输事件通过 ``window.onPyEvent`` 推送给页面。
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import json
import os
import queue
import secrets
import socket
import sys
import threading
import time
from pathlib import Path

from . import __version__ as APP_VERSION
from . import config as config_mod
from . import fsutil
from .session import PeerNode


def resource_path() -> Path:
    if getattr(sys, "frozen", False):
        base = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    else:
        base = Path(__file__).resolve().parent.parent
    return base / "design" / "transfer-ui.html"


def _random_code() -> str:
    return "%06d" % secrets.randbelow(1000000)


def _error_box(title: str, text: str) -> None:
    try:
        ctypes.windll.user32.MessageBoxW(0, text, title, 0x10)
    except Exception:  # noqa: BLE001
        pass


class WebBridge:
    def __init__(self, config, warning: str, log):
        self._config = config
        self._warning = warning
        self._log = log
        self._window = None
        self._node: PeerNode | None = None
        self._role: str | None = None
        self._running = True
        self._loaded = threading.Event()
        self._items: queue.Queue = queue.Queue()
        self._approvals: dict[str, dict] = {}
        self._approval_abort_pending = threading.Event()
        self._transfer_approvals: dict[str, dict] = {}
        self._maximized = False
        self._drag_active = False
        self._drag_thread: threading.Thread | None = None
        self._drag_hwnd = 0
        self._drag_start = (0, 0)
        self._drag_window = (0, 0)
        self._dispatcher = threading.Thread(target=self._dispatch, name="web-dispatch", daemon=True)
        self._dispatcher.start()

    # ------------------------------------------------------------ 生命周期

    def attach(self, window) -> None:
        self._window = window

    def on_loaded(self, *args) -> None:
        self._log.info("页面加载完成，进入应用模式")
        self._enable_native_resize()
        self._loaded.set()
        self._eval("window.enterAppMode && window.enterAppMode();")

    def _hwnd(self) -> int:
        try:
            native = getattr(self._window, "native", None)
            handle = getattr(native, "Handle", None) if native is not None else None
            if handle:
                return handle.ToInt64() if hasattr(handle, "ToInt64") else int(handle)
        except Exception:  # noqa: BLE001
            pass
        try:
            return int(ctypes.windll.user32.FindWindowW(None, "加密文件传输") or 0)
        except Exception:  # noqa: BLE001
            return 0

    def _enable_native_resize(self) -> None:
        """无边框窗口补上原生缩放边框，保留任意拖动缩放。"""
        try:
            hwnd = self._hwnd()
            if not hwnd:
                self._log.warning("未找到窗口句柄，无法启用边框缩放")
                return
            user32 = ctypes.windll.user32
            gwl_style = -16
            ws_thickframe = 0x00040000
            style = user32.GetWindowLongW(hwnd, gwl_style)
            user32.SetWindowLongW(hwnd, gwl_style, style | ws_thickframe)
            swp_nosize = 0x0001
            swp_nomove = 0x0002
            swp_nozorder = 0x0004
            swp_framechanged = 0x0020
            user32.SetWindowPos(
                hwnd, 0, 0, 0, 0, 0,
                swp_nosize | swp_nomove | swp_nozorder | swp_framechanged,
            )
            self._log.info("已启用无边框窗口缩放")
        except Exception as exc:  # noqa: BLE001
            self._log.warning("启用窗口缩放失败: %s", exc)

    def set_window_theme(self, theme: str) -> dict:
        """让 Windows 的窗口边框/阴影颜色跟随页面主题。"""
        try:
            hwnd = self._hwnd()
            if not hwnd:
                return {"ok": False}
            dark = theme == "dark"
            value = ctypes.c_int(1 if dark else 0)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, 20, ctypes.byref(value), ctypes.sizeof(value),
            )
            # COLORREF: 0x00BBGGRR，对应标题栏的 --surface-2
            color = ctypes.c_int(0x001A1E1A if dark else 0x00EEF3F1)
            for attr in (34, 35):
                ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    hwnd, attr, ctypes.byref(color), ctypes.sizeof(color),
                )
            return {"ok": True}
        except Exception as exc:  # noqa: BLE001
            self._log.warning("设置窗口主题颜色失败: %s", exc)
            return {"ok": False, "error": str(exc)}

    def _drag_loop(self) -> None:
        user32 = ctypes.windll.user32
        point = ctypes.wintypes.POINT()
        start_x, start_y = self._drag_start
        window_x, window_y = self._drag_window
        swp_nosize = 0x0001
        swp_nozorder = 0x0004
        swp_noactivate = 0x0010
        vk_lbutton = 0x01
        while self._drag_active:
            if not (user32.GetAsyncKeyState(vk_lbutton) & 0x8000):
                break
            user32.GetCursorPos(ctypes.byref(point))
            user32.SetWindowPos(
                self._drag_hwnd, 0,
                window_x + point.x - start_x,
                window_y + point.y - start_y,
                0, 0,
                swp_nosize | swp_nozorder | swp_noactivate,
            )
            time.sleep(0.016)
        self._drag_active = False

    def start_window_drag(self) -> dict:
        if self._drag_active:
            return {"ok": True}
        hwnd = self._hwnd()
        if not hwnd:
            return {"ok": False}
        user32 = ctypes.windll.user32
        point = ctypes.wintypes.POINT()
        rect = ctypes.wintypes.RECT()
        user32.GetCursorPos(ctypes.byref(point))
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        self._drag_hwnd = hwnd
        self._drag_start = (point.x, point.y)
        self._drag_window = (rect.left, rect.top)
        self._drag_active = True
        self._drag_thread = threading.Thread(target=self._drag_loop, name="window-drag", daemon=True)
        self._drag_thread.start()
        return {"ok": True}

    def stop_window_drag(self) -> dict:
        self._drag_active = False
        return {"ok": True}

    def _eval(self, js: str) -> None:
        window = self._window
        if window is None:
            return
        try:
            window.evaluate_js(js)
        except Exception as exc:  # noqa: BLE001
            self._log.warning("evaluate_js 失败: %s", exc)

    def post(self, event: dict) -> None:
        self._items.put(event)

    def _dispatch(self) -> None:
        while self._running:
            event = self._items.get()
            if event is None:
                break
            self._loaded.wait()
            try:
                payload = json.dumps(self._serialize(event), ensure_ascii=False)
                self._eval("window.onPyEvent && window.onPyEvent(%s);" % payload)
            except Exception:  # noqa: BLE001
                self._log.exception("推送界面事件失败")

    def _serialize(self, event: dict) -> dict:
        event = dict(event)
        kind = event.get("type")
        if kind in ("task_add", "task_update"):
            task = event.get("task")
            if task is not None and not isinstance(task, dict):
                event["task"] = {
                    "xid": task.xid,
                    "direction": task.direction,
                    "title": task.title,
                    "src": task.src,
                    "dst": task.dst,
                    "total": task.total,
                    "done": task.done,
                    "state": task.state,
                    "error": task.error,
                    "phase": getattr(task, "phase", ""),
                    "skipped": list(getattr(task, "skipped", []) or []),
                    "failed": list(getattr(task, "failed", []) or []),
                    "copied": int(getattr(task, "copied", 0) or 0),
                }
        if kind == "connected":
            event.setdefault("role", self._role)
            event.setdefault("home", self._node.peer_home if self._node else "")
        return event

    def shutdown(self) -> None:
        self._running = False
        self._drag_active = False
        self._loaded.set()
        self._items.put(None)
        for item in list(self._approvals.values()):
            item["event"].set()
        for item in list(self._transfer_approvals.values()):
            item["event"].set()
        if self._node is not None:
            try:
                self._node.shutdown()
            except Exception:  # noqa: BLE001
                pass
            self._node = None

    # ------------------------------------------------------------ 模式 / 连接

    def start_mode(self, mode: str, code: str = "") -> dict:
        if mode not in ("sender", "receiver"):
            return {"ok": False, "error": "未知运行模式"}
        if self._node is not None:
            return {"ok": False, "error": "已经启动"}
        code = (code or "").strip()
        if mode == "sender":
            if code and (len(code) != 6 or not code.isdigit()):
                return {"ok": False, "error": "连接码需为 6 位数字"}
            if not code:
                code = (self._config.code or "").strip()
            if not code:
                code = _random_code()
            if code != self._config.code:
                try:
                    config_mod.write_code(self._config, code)
                    self._log.info("连接码已写入配置：%s", self._config.path)
                except Exception as exc:  # noqa: BLE001
                    self._log.warning("写入连接码失败：%s", exc)
        else:
            code = ""
        self._role = mode
        node = PeerNode(self._config, self.post, self._log, mode)
        node.approve = self._approve
        if mode == "sender":
            node.transfers.incoming_approval = self._approve_transfer
            node.approval_aborted = self._abort_approvals
        self._node = node
        result = {
            "ok": True,
            "role": mode,
            "hostname": socket.gethostname(),
            "home": str(Path.home()),
            "port": self._config.port,
            "ips": self._ips(),
            "code": code,
        }
        if mode == "sender":
            try:
                result["port"] = node.start_server(self._config.port, code)
            except Exception as exc:  # noqa: BLE001
                self._node = None
                try:
                    node.shutdown()
                except Exception:  # noqa: BLE001
                    pass
                return {"ok": False, "error": "监听端口失败：%s" % exc}
        self._log.info("界面启动：%s", mode)
        return result

    def connect(self, ip: str, port: int, code: str = "") -> dict:
        if not ip:
            return {"ok": False, "error": "请输入发送端 IP"}
        code = (code or "").strip()
        if code and (len(code) != 6 or not code.isdigit()):
            return {"ok": False, "error": "连接码需为 6 位数字"}
        if self._node is None:
            started = self.start_mode("receiver")
            if not started.get("ok"):
                return started
        if self._node.role != "receiver":
            return {"ok": False, "error": "发送端不需要连接"}
        if self._node.connected.is_set():
            return {"ok": False, "error": "已经连接"}

        def work():
            try:
                self._node.connect(ip, int(port), code)
            except Exception as exc:  # noqa: BLE001
                self._log.warning("连接失败：%s", exc)
                self.post({"type": "connect_error", "error": str(exc)})

        threading.Thread(target=work, name="web-connect", daemon=True).start()
        return {"ok": True}

    def disconnect(self) -> dict:
        if self._node is not None:
            self._node.disconnect()
        return {"ok": True}

    def cancel_connect(self) -> dict:
        if self._node is not None:
            self._node.cancel_connect()
        return {"ok": True}

    def get_code(self) -> dict:
        return {"ok": True, "code": self._config.code or ""}

    def set_code(self, code: str) -> dict:
        code = (code or "").strip()
        if code and (len(code) != 6 or not code.isdigit()):
            return {"ok": False, "error": "连接码需为 6 位数字"}
        try:
            config_mod.write_code(self._config, code)
        except Exception as exc:  # noqa: BLE001
            self._log.warning("保存连接码失败：%s", exc)
            return {"ok": False, "error": "写入配置失败：%s" % exc}
        if self._node is not None and self._node.role == "sender":
            self._node.expected_code = code
        self._log.info("连接码已更新")
        return {"ok": True, "code": code}

    def _approve(self, ip: str, name: str) -> bool:
        aid = secrets.token_hex(4)
        item = {"event": threading.Event(), "allow": False}
        if self._take_abort_pending():
            self._log.info("对端已断开，跳过连接审批 %s", ip)
            return False
        self._approvals[aid] = item
        self.post({"type": "approval", "id": aid, "ip": ip, "device": name})
        if self._take_abort_pending():
            self._approvals.pop(aid, None)
            self.post({"type": "approval_cancelled", "id": aid, "reason": "peer"})
            self._log.info("对端已断开，关闭审批弹窗 %s", ip)
            return False
        answered = item["event"].wait(60)
        self._approvals.pop(aid, None)
        if not answered:
            # 超时未处理，同步关闭界面上的审批弹窗
            self.post({"type": "approval_cancelled", "id": aid, "reason": "timeout"})
            self._log.info("连接审批超时，已关闭审批弹窗")
        return bool(item["allow"])

    def _abort_approvals(self) -> None:
        """对端在审批期间断开时，关闭发送端所有待处理审批弹窗。"""
        items = list(self._approvals.items())
        if not items:
            # 弹窗尚未创建：记下标记，弹窗创建时立即关闭
            self._approval_abort_pending.set()
            return
        for aid, item in items:
            self._approvals.pop(aid, None)
            self.post({"type": "approval_cancelled", "id": aid, "reason": "peer"})
            item["event"].set()

    def _take_abort_pending(self) -> bool:
        if self._approval_abort_pending.is_set():
            self._approval_abort_pending.clear()
            return True
        return False

    def answer_approval(self, aid: str, allow: bool) -> dict:
        item = self._approvals.get(aid)
        if item is None:
            return {"ok": False, "error": "审批已失效"}
        item["allow"] = bool(allow)
        item["event"].set()
        return {"ok": True}

    def _approve_transfer(self, info: dict) -> bool:
        aid = secrets.token_hex(4)
        item = {"event": threading.Event(), "allow": False}
        self._transfer_approvals[aid] = item
        event = dict(info)
        event.update({
            "type": "transfer_approval",
            "id": aid,
            "peer": self._node.peer_name if self._node else "",
        })
        self.post(event)
        item["event"].wait(120)
        self._transfer_approvals.pop(aid, None)
        return bool(item["allow"])

    def answer_transfer_approval(self, aid: str, allow: bool) -> dict:
        item = self._transfer_approvals.get(aid)
        if item is None:
            return {"ok": False, "error": "审批已失效"}
        item["allow"] = bool(allow)
        item["event"].set()
        return {"ok": True}

    # ------------------------------------------------------------ 浏览

    def list_local(self, path: str) -> dict:
        try:
            target = str(path or Path.home())
            entries = fsutil.list_dir(target)
            for entry in entries:
                entry["path"] = os.path.join(target, entry["name"])
                if not entry.get("dir"):
                    entry["configured"] = not self._config.is_unconfigured(entry.get("ext") or "")
            return {"ok": True, "path": target, "entries": entries}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "path": str(path or ""), "entries": [], "error": str(exc)}

    def roots_local(self) -> dict:
        try:
            return {
                "ok": True,
                "roots": [{"path": d, "label": d} for d in fsutil.list_drives()],
            }
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "roots": [], "error": str(exc)}

    def list_remote(self, req_id: str, path: str) -> dict:
        node = self._node
        if node is None or not node.connected.is_set():
            return {"ok": False, "error": "未连接"}

        def callback(msg, error):
            message = msg or {}
            self.post({
                "type": "remote_list",
                "reqId": req_id,
                "path": message.get("path", path),
                "entries": message.get("entries", []),
                "error": error or message.get("error") or "",
            })

        node.request_list(path, callback)
        return {"ok": True}

    def roots_remote(self, req_id: str, *_args) -> dict:
        node = self._node
        if node is None or not node.connected.is_set():
            return {"ok": False, "error": "未连接"}

        def callback(msg, error):
            message = msg or {}
            self.post({
                "type": "remote_roots",
                "reqId": req_id,
                "roots": message.get("roots", []),
                "error": error or message.get("error") or "",
            })

        node.request_roots(callback)
        return {"ok": True}

    # ------------------------------------------------------------ 传输

    def push(self, paths, dst: str) -> dict:
        node = self._node
        if node is None or not node.connected.is_set():
            return {"ok": False, "error": "未连接"}
        paths = [str(p) for p in (paths or [])]
        if not paths or not dst:
            return {"ok": False, "error": "缺少文件或目标目录"}
        xid = node.transfers.push(paths, str(dst))
        return {"ok": True, "xid": xid}

    def fetch(self, paths, dst: str) -> dict:
        node = self._node
        if node is None or not node.connected.is_set():
            return {"ok": False, "error": "未连接"}
        paths = [str(p) for p in (paths or [])]
        if not paths or not dst:
            return {"ok": False, "error": "缺少文件或目标目录"}
        xid = node.transfers.fetch(paths, str(dst))
        return {"ok": True, "xid": xid}

    def decrypt_local(self, paths) -> dict:
        node = self._node
        if node is None or not node.connected.is_set():
            return {"ok": False, "error": "未连接"}
        if node.role != "receiver":
            return {"ok": False, "error": "仅接收端可以发起解密"}
        if getattr(node, "peer_proto", 1) < 2:
            return {"ok": False, "error": "发送端版本过旧，请升级后再试"}
        paths = [str(p) for p in (paths or [])]
        if not paths:
            return {"ok": False, "error": "请先勾选本机文件或文件夹"}
        try:
            xid = node.transfers.begin_decrypt(paths)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "xid": xid}

    def pause(self, xid: str) -> dict:
        if self._node:
            self._node.transfers.pause(xid)
        return {"ok": True}

    def resume(self, xid: str) -> dict:
        if self._node:
            self._node.transfers.resume(xid)
        return {"ok": True}

    def cancel(self, xid: str) -> dict:
        if self._node:
            self._node.transfers.cancel(xid)
        return {"ok": True}

    def clear_finished(self) -> dict:
        if self._node:
            self._node.transfers.clear_finished()
        return {"ok": True}

    # ------------------------------------------------------------ 配置

    def get_config(self) -> dict:
        cfg = self._config
        return {
            "ok": True,
            "port": cfg.port,
            "hosts": dict(cfg.hosts),
            "unknown_action": cfg.unknown_action,
            "unknown_fallback": cfg.unknown_fallback,
            "config_path": str(cfg.path),
            "warning": self._warning,
            "ips": self._ips(),
            "hostname": socket.gethostname(),
            "role": self._role or "",
            "version": APP_VERSION,
            "peer_hosts": dict(self._node.peer_hosts) if self._node else {},
            "peer_name": self._node.peer_name if self._node else "",
        }

    def save_config(self, payload: dict) -> dict:
        try:
            payload = payload or {}
            cfg = self._config
            port = int(payload.get("port") or cfg.port)
            if not (1 <= port <= 65535):
                raise ValueError("端口必须在 1-65535 之间")
            cfg.port = port
            hosts: dict[str, str] = {}
            for ext, host in (payload.get("hosts") or {}).items():
                ext = str(ext).strip().lower()
                if not ext:
                    continue
                if not ext.startswith("."):
                    ext = "." + ext
                hosts[ext] = str(host or "").strip()
            cfg.hosts = hosts
            action = str(payload.get("unknown_action") or "passthrough")
            cfg.unknown_action = action if action in ("passthrough", "fallback", "skip") else "passthrough"
            cfg.unknown_fallback = str(payload.get("unknown_fallback") or "Code.exe").strip()
            config_mod.write_config(cfg)
            self._log.info("配置已保存：%s", cfg.path)
            return {"ok": True, "message": "配置已保存（端口 / helper 重启后生效）"}
        except Exception as exc:  # noqa: BLE001
            self._log.warning("保存配置失败：%s", exc)
            return {"ok": False, "error": str(exc)}

    # ------------------------------------------------------------ 窗口

    def window_minimize(self) -> dict:
        try:
            self._window.minimize()
        except Exception:  # noqa: BLE001
            pass
        return {"ok": True}

    def window_toggle_max(self) -> dict:
        try:
            if self._maximized:
                self._window.restore()
                self._maximized = False
            else:
                self._window.maximize()
                self._maximized = True
        except Exception:  # noqa: BLE001
            pass
        return {"ok": True}

    def window_close(self) -> dict:
        try:
            self._window.destroy()
        except Exception:  # noqa: BLE001
            pass
        return {"ok": True}

    # ------------------------------------------------------------ 工具

    def _ips(self) -> list[str]:
        ips: set[str] = set()
        try:
            for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
                if not ip.startswith("127."):
                    ips.add(ip)
        except OSError:
            pass
        try:
            probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            probe.connect(("8.8.8.8", 80))
            ips.add(probe.getsockname()[0])
            probe.close()
        except OSError:
            pass
        return sorted(ips) or ["127.0.0.1"]


def run_webui(config, warning: str, log) -> int:
    html = resource_path()
    if not html.exists():
        _error_box("启动失败", "找不到界面文件：\n%s" % html)
        return 1
    try:
        import webview
    except Exception as exc:  # noqa: BLE001
        log.exception("pywebview 导入失败")
        _error_box("启动失败", "缺少 pywebview：%s" % exc)
        return 1

    api = WebBridge(config, warning, log)
    try:
        window = webview.create_window(
            "加密文件传输",
            str(html),
            js_api=api,
            width=1280,
            height=820,
            min_size=(1024, 680),
            frameless=True,
            easy_drag=False,
            resizable=True,
            background_color="#E8EBE6",
        )
        if window is None:
            _error_box("启动失败", "无法创建窗口")
            return 1
        api.attach(window)
        window.events.loaded += api.on_loaded
        webview.start(debug=False, gui="edgechromium")
    except Exception as exc:  # noqa: BLE001
        log.exception("界面启动失败")
        _error_box("启动失败", "WebView2 / pywebview 启动失败：\n%s" % exc)
        return 1
    finally:
        api.shutdown()
    return 0
