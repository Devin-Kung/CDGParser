import tempfile
import unittest
from pathlib import Path

from cdgxfer.config import Config, NotConfiguredError, load_config, write_code

SAMPLE = """
[general]
port = 61000
python_path = C:/Python312/python.exe
helper = python
chunk_kb = 512
log_level = DEBUG

[hosts]
.java = python
.docx = wps.exe
.xml =
.json = direct

[unknown]
action = fallback
fallback = Code.exe
"""


class ConfigTests(unittest.TestCase):
    def test_parse(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.ini"
            path.write_text(SAMPLE, encoding="utf-8")
            cfg, warning = load_config(path)
            self.assertEqual(warning, "")
            self.assertEqual(cfg.port, 61000)
            self.assertEqual(cfg.helper, "python")
            self.assertEqual(cfg.chunk_size(), 512 * 1024)
            self.assertEqual(cfg.host_for(".java"), "python")
            self.assertEqual(cfg.host_for("JAVA"), "python")
            self.assertEqual(cfg.host_for(".docx"), "wps.exe")
            self.assertEqual(cfg.host_for(".xml"), "python")
            self.assertEqual(cfg.host_for(".json"), "python")
            self.assertEqual(cfg.host_for(".png"), "Code.exe")
            self.assertFalse(cfg.is_unconfigured(".java"))
            self.assertFalse(cfg.is_unconfigured(".png"))

    def test_passthrough_and_skip(self):
        cfg = Config(path=Path("x"))
        self.assertIsNone(cfg.host_for(".unknown"))
        self.assertTrue(cfg.is_unconfigured(".unknown"))
        cfg.unknown_action = "skip"
        with self.assertRaises(NotConfiguredError):
            cfg.host_for(".unknown")

    def test_generate_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.ini"
            cfg, _ = load_config(path)
            self.assertTrue(path.exists())
            self.assertEqual(cfg.port, 51234)
            self.assertEqual(cfg.host_for(".java"), "Code.exe")
            self.assertEqual(cfg.code, "")

    def test_write_code_preserves_other_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.ini"
            path.write_text(
                "; note\n[general]\nport = 61000\npython_path = C:/py/python.exe\n"
                "helper = python\n\n[hosts]\n.java = Code.exe\n",
                encoding="utf-8",
            )
            cfg, _ = load_config(path)
            write_code(cfg, "123456")
            saved, _ = load_config(path)
            self.assertEqual(saved.code, "123456")
            self.assertEqual(saved.port, 61000)
            self.assertEqual(saved.helper, "python")
            self.assertEqual(saved.host_for(".java"), "Code.exe")
            text = path.read_text(encoding="utf-8-sig")
            self.assertIn("; note", text)
            self.assertIn("code = 123456", text)

            write_code(saved, "")
            saved2, _ = load_config(path)
            self.assertEqual(saved2.code, "")


if __name__ == "__main__":
    unittest.main()
