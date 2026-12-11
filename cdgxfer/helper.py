"""受信进程 helper：以指定进程名读取明文。

父进程在 127.0.0.1 上监听，子进程（改名后的 python.exe 或本 exe）连接回来，
通过长度前缀消息读取文件。这样在 ``--noconsole`` 打包下也不依赖 stdio。
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

HELPER_CODE = r'''
import sys, os, json, socket, struct
port = int(sys.argv[1])
token = sys.argv[2]
sock = socket.create_connection(("127.0.0.1", port), timeout=10)
sock.sendall(token.encode("utf-8") + b"\n")
sock.settimeout(None)
inp = sock.makefile("rb")
out = sock.makefile("wb")
def read_exact(n):
    data = b""
    while len(data) < n:
        part = inp.read(n - len(data))
        if not part:
            return None
        data += part
    return data
def recv_json():
    head = read_exact(4)
    if not head:
        return None
    length = struct.unpack(">I", head)[0]
    body = read_exact(length)
    if body is None:
        return None
    return json.loads(body.decode("utf-8"))
def send_json(obj):
    data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    out.write(struct.pack(">I", len(data)) + data)
    out.flush()
handle = None
while True:
    msg = recv_json()
    if msg is None:
        break
    cmd = msg.get("cmd")
    if cmd == "open":
        try:
            if handle:
                try:
                    handle.close()
                except Exception:
                    pass
            path = msg.get("path") or ""
            if os.name == "nt" and len(path) >= 240 and not path.startswith("\\\\?\\"):
                path = "\\\\?\\" + os.path.abspath(path)
            handle = open(path, "rb")
            send_json({"ok": True, "size": os.fstat(handle.fileno()).st_size})
        except Exception as exc:
            handle = None
            send_json({"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)})
    elif cmd == "read":
        try:
            size = int(msg.get("n", 1 << 20))
            data = handle.read(size) if handle else b""
            out.write(struct.pack(">I", len(data)))
            if data:
                out.write(data)
            out.flush()
        except Exception:
            out.write(struct.pack(">I", 0))
            out.flush()
    elif cmd == "close":
        try:
            if handle:
                handle.close()
        except Exception:
            pass
        handle = None
        send_json({"ok": True})
    elif cmd == "quit":
        try:
            if handle:
                handle.close()
        except Exception:
            pass
        break
'''

_LAUNCH_HELPER = "exec(__import__('base64').b64decode('%s').decode('utf-8'))" % (
    base64.b64encode(HELPER_CODE.encode("utf-8")).decode("ascii")
)


def run_helper(port: int, token: str) -> None:
    """在当前进程内运行 helper 循环（供 exe 的 --helper 模式使用）。"""
    argv = list(sys.argv)
    sys.argv = [argv[0] if argv else "helper", str(port), token]
    try:
        exec(HELPER_CODE, {"__name__": "__cdg_helper__"})
    finally:
        sys.argv = argv


def python_env(python: Path) -> dict:
    env = os.environ.copy()
    folder = str(python.parent)
    env["PYTHONHOME"] = folder
    env["PATH"] = folder + os.pathsep + env.get("PATH", "")
    env["PYTHONNOUSERSITE"] = "1"
    return env


class Helper:
    def __init__(self, host: str, proc: subprocess.Popen, sock: socket.socket):
        self.host = host
        self.proc = proc
        self.sock = sock

    def _send(self, obj: dict) -> None:
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.sock.sendall(struct.pack(">I", len(data)) + data)

    def _recv(self) -> dict:
        head = _recv_exact(self.sock, 4)
        length = struct.unpack(">I", head)[0]
        body = _recv_exact(self.sock, length)
        return json.loads(body.decode("utf-8"))

    def open(self, path: str) -> None:
        self._send({"cmd": "open", "path": path})
        result = self._recv()
        if not result.get("ok"):
            raise RuntimeError(result.get("error") or "helper 打开文件失败")

    def read(self, size: int) -> bytes:
        self._send({"cmd": "read", "n": size})
        length = struct.unpack(">I", _recv_exact(self.sock, 4))[0]
        return _recv_exact(self.sock, length) if length else b""

    def close(self) -> None:
        try:
            self._send({"cmd": "close"})
            self._recv()
        except Exception:  # noqa: BLE001
            pass

    def quit(self) -> None:
        try:
            self._send({"cmd": "quit"})
        except Exception:  # noqa: BLE001
            pass
        try:
            self.sock.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.proc.wait(timeout=3)
        except Exception:  # noqa: BLE001
            try:
                self.proc.kill()
            except Exception:  # noqa: BLE001
                pass


def _recv_exact(sock: socket.socket, size: int) -> bytes:
    buf = bytearray()
    while len(buf) < size:
        part = sock.recv(size - len(buf))
        if not part:
            raise ConnectionError("helper 连接已断开")
        buf.extend(part)
    return bytes(buf)


class HelperPool:
    def __init__(self, config, log):
        self.config = config
        self.log = log
        self.root = Path(tempfile.gettempdir()) / "cdgxfer_helpers" / str(os.getpid())
        self.root.mkdir(parents=True, exist_ok=True)
        self.hosts = self.root / "hosts"
        self.exe_hosts = self.root / "exe_hosts"
        self.helpers: dict[str, Helper] = {}
        self.lock = threading.Lock()
        # 打包运行时完全不需要 Python；源码调试才用解释器副本
        self.python = None if getattr(sys, "frozen", False) else config.resolve_python()

    # ------------------------------------------------------------ 启动

    def _copy_python(self, filename: str) -> Path:
        assert self.python is not None
        self.hosts.mkdir(parents=True, exist_ok=True)
        target = self.hosts / filename
        if not target.exists():
            shutil.copy2(self.python, target)
        return target

    def _copy_exe(self, filename: str) -> Path:
        if not getattr(sys, "frozen", False):
            raise RuntimeError("当前以源码运行，无法使用 exe helper")
        self.exe_hosts.mkdir(parents=True, exist_ok=True)
        target = self.exe_hosts / filename
        if not target.exists():
            try:
                os.link(sys.executable, target)
            except OSError:
                shutil.copy2(sys.executable, target)
        return target

    def _command(self, host: str, port: int, token: str):
        filename = host if host.lower().endswith(".exe") else host + ".exe"
        if getattr(sys, "frozen", False):
            target = self._copy_exe(filename)
            return [str(target), "--helper", "--port", str(port), "--token", token], None

        python = self.python or self.config.resolve_python()
        if python is None:
            raise RuntimeError("源码运行需要 Python；打包 exe 不需要")
        target = self._copy_python(filename)
        return [str(target), "-c", _LAUNCH_HELPER, str(port), token], python_env(python)

    def _spawn(self, host: str) -> Helper:
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(10)
        port = listener.getsockname()[1]
        token = os.urandom(16).hex()
        try:
            command, env = self._command(host, port, token)
        except Exception:
            listener.close()
            raise
        self.log.info("启动 helper: host=%s cmd=%s", host, command[0])
        proc = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
            creationflags=CREATE_NO_WINDOW,
        )
        conn = None
        try:
            conn, _ = listener.accept()
        except socket.timeout:
            proc.kill()
            raise RuntimeError("helper 启动超时（host=%s）" % host) from None
        finally:
            listener.close()
        conn.settimeout(10)
        line = bytearray()
        try:
            while not line.endswith(b"\n"):
                part = conn.recv(1)
                if not part:
                    raise ConnectionError("helper 握手失败")
                line.extend(part)
        except Exception:
            conn.close()
            proc.kill()
            raise
        if line.strip().decode("utf-8", errors="replace") != token:
            conn.close()
            proc.kill()
            raise RuntimeError("helper 握手校验失败")
        conn.settimeout(None)
        self.log.info("helper 已连接: host=%s pid=%s", host, proc.pid)
        return Helper(host, proc, conn)

    def get(self, host: str) -> Helper:
        with self.lock:
            helper = self.helpers.get(host)
            if helper is not None:
                return helper
            helper = self._spawn(host)
            self.helpers[host] = helper
            return helper

    def _drop(self, host: str) -> None:
        with self.lock:
            helper = self.helpers.pop(host, None)
        if helper is not None:
            helper.quit()

    # ------------------------------------------------------------ 读取

    def read_chunks(self, host: str, path: str, chunk_size: int):
        helper = self.get(host)
        helper.open(path)
        try:
            while True:
                data = helper.read(chunk_size)
                if not data:
                    break
                yield data
        except Exception:
            self._drop(host)
            raise
        finally:
            helper.close()

    # ------------------------------------------------------------ 清理

    def close_all(self) -> None:
        with self.lock:
            helpers = list(self.helpers.values())
            self.helpers.clear()
        for helper in helpers:
            helper.quit()
        shutil.rmtree(self.root, ignore_errors=True)


def _cleanup_base(base: Path) -> None:
    if not base.exists():
        return
    cutoff = time.time() - 24 * 3600
    for child in base.iterdir():
        try:
            if child.name == str(os.getpid()):
                continue
            if child.is_dir() and child.stat().st_mtime < cutoff:
                shutil.rmtree(child, ignore_errors=True)
        except OSError:
            continue


def cleanup_old_workdirs() -> None:
    for name in ("cdgxfer_helpers", "cdgxfer_decrypt"):
        _cleanup_base(Path(tempfile.gettempdir()) / name)
