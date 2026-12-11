import json
import os
import socket
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

EXE = Path(__file__).resolve().parent.parent / "dist" / "CDGFileTransfer.exe"


@unittest.skipUnless(os.name == "nt" and EXE.exists(), "需要先构建 dist/CDGFileTransfer.exe")
class ExeHelperTests(unittest.TestCase):
    def test_exe_helper_mode(self):
        data = os.urandom(120_000)
        fd, path = tempfile.mkstemp(suffix=".bin")
        try:
            os.write(fd, data)
            os.close(fd)

            listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            listener.settimeout(40)
            port = listener.getsockname()[1]
            token = os.urandom(16).hex()

            proc = subprocess.Popen([str(EXE), "--helper", "--port", str(port), "--token", token])
            conn, _ = listener.accept()
            listener.close()
            try:
                line = b""
                while not line.endswith(b"\n"):
                    line += conn.recv(1)
                self.assertEqual(line.strip().decode("utf-8"), token)

                def send(obj):
                    raw = json.dumps(obj).encode("utf-8")
                    conn.sendall(struct.pack(">I", len(raw)) + raw)

                def recv_json():
                    head = _recv_exact(conn, 4)
                    size = struct.unpack(">I", head)[0]
                    return json.loads(_recv_exact(conn, size).decode("utf-8"))

                send({"cmd": "open", "path": path})
                self.assertTrue(recv_json()["ok"])
                send({"cmd": "read", "n": 65536})
                size = struct.unpack(">I", _recv_exact(conn, 4))[0]
                blob = _recv_exact(conn, size)
                self.assertEqual(blob, data[:size])
                send({"cmd": "quit"})
            finally:
                conn.close()
            proc.wait(15)
        finally:
            os.remove(path)


def _recv_exact(sock, size):
    buf = b""
    while len(buf) < size:
        part = sock.recv(size - len(buf))
        if not part:
            raise ConnectionError("closed")
        buf += part
    return buf


if __name__ == "__main__":
    unittest.main()
