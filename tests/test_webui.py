import logging
import sys
import tempfile
import unittest
from pathlib import Path

from cdgxfer.config import Config, load_config
from cdgxfer.webui import WebBridge

BASE_PYTHON = getattr(sys, "_base_executable", None) or sys.executable


class WebBridgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg = Config(
            path=self.root / "config.ini",
            python_path=BASE_PYTHON,
            helper="python",
        )
        self.log = logging.getLogger("test.webui")
        self.log.addHandler(logging.NullHandler())
        self.bridge = WebBridge(self.cfg, "", self.log)

    def tearDown(self):
        self.bridge.shutdown()
        self.tmp.cleanup()

    def test_list_and_save_config(self):
        (self.root / "a.txt").write_text("x", encoding="utf-8")
        listing = self.bridge.list_local(str(self.root))
        self.assertTrue(listing["ok"])
        names = {entry["name"] for entry in listing["entries"]}
        self.assertIn("a.txt", names)
        entry = next(item for item in listing["entries"] if item["name"] == "a.txt")
        self.assertIn("path", entry)
        self.assertIn("configured", entry)

        result = self.bridge.save_config({
            "port": 51235,
            "python_path": BASE_PYTHON,
            "helper": "auto",
            "hosts": {".java": "python", ".docx": "wps.exe"},
            "unknown_action": "fallback",
            "unknown_fallback": "Code.exe",
        })
        self.assertTrue(result["ok"], result)
        saved, _ = load_config(self.root / "config.ini")
        self.assertEqual(saved.port, 51235)
        self.assertEqual(saved.hosts.get(".docx"), "wps.exe")
        self.assertEqual(saved.unknown_action, "fallback")

        started = self.bridge.start_mode("receiver")
        self.assertTrue(started["ok"], started)
        self.assertEqual(started["role"], "receiver")

    def test_sender_code_generated_and_saved(self):
        self.cfg.port = 0
        started = self.bridge.start_mode("sender")
        self.assertTrue(started["ok"], started)
        code = started["code"]
        self.assertRegex(code, r"^\d{6}$")
        self.assertEqual(self.bridge.get_code()["code"], code)

        saved, _ = load_config(self.root / "config.ini")
        self.assertEqual(saved.code, code)

        result = self.bridge.set_code("654321")
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.bridge._node.expected_code, "654321")
        saved, _ = load_config(self.root / "config.ini")
        self.assertEqual(saved.code, "654321")

        self.assertFalse(self.bridge.set_code("12ab")["ok"])

    def test_decrypt_local_requires_connection(self):
        result = self.bridge.decrypt_local(["C:\\x\\a.java"])
        self.assertFalse(result["ok"])
        self.assertIn("未连接", result["error"])


if __name__ == "__main__":
    unittest.main()
