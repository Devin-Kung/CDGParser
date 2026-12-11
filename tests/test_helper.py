import hashlib
import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path

from cdgxfer.config import Config
from cdgxfer.helper import HelperPool

BASE_PYTHON = getattr(sys, "_base_executable", None) or sys.executable


@unittest.skipUnless(os.name == "nt", "仅在 Windows 下测试改名 helper")
class HelperTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Config(
            path=Path(self.tmp.name) / "config.ini",
            python_path=BASE_PYTHON,
            helper="python",
        )
        self.log = logging.getLogger("test.helper")
        self.log.addHandler(logging.NullHandler())
        self.pool = HelperPool(self.cfg, self.log)

    def tearDown(self):
        self.pool.close_all()
        self.tmp.cleanup()

    def _check(self, host: str):
        data = os.urandom(300_000)
        path = Path(self.tmp.name) / "data.bin"
        path.write_bytes(data)
        got = b"".join(self.pool.read_chunks(host, str(path), 65536))
        self.assertEqual(hashlib.sha256(got).hexdigest(), hashlib.sha256(data).hexdigest())

    def test_python_host(self):
        self._check("python")

    def test_named_host(self):
        self._check("Code.exe")

    def test_frozen_command_uses_exe(self):
        exe = Path(__file__).resolve().parent.parent / "dist" / "CDGFileTransfer.exe"
        if not exe.exists():
            self.skipTest("未找到打包 exe")
        old_frozen = getattr(sys, "frozen", False)
        old_exe = sys.executable
        try:
            sys.frozen = True
            sys.executable = str(exe)
            cmd, env = self.pool._command("python", 12345, "tok")
        finally:
            sys.frozen = old_frozen
            sys.executable = old_exe
        self.assertTrue(cmd[0].endswith("python.exe"))
        self.assertIn("--helper", cmd)
        self.assertIsNone(env)
        self.assertTrue(Path(cmd[0]).exists())


if __name__ == "__main__":
    unittest.main()
