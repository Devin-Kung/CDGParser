import logging
import os
import tempfile
import unittest
from pathlib import Path

from cdgxfer.config import Config
from cdgxfer import fsutil
from cdgxfer.transfer import Task, TransferManager


def make_manager(tmp):
    cfg = Config(path=Path(tmp) / "config.ini", chunk_kb=64)
    cfg.hosts[".java"] = "python"
    log = logging.getLogger("test.decrypt")
    log.addHandler(logging.NullHandler())
    events = []
    manager = TransferManager(cfg, None, lambda msg, blob=b"": None,
                              events.append, log, role="receiver")
    manager._test_events = events
    return manager


class TaskFieldTests(unittest.TestCase):
    def test_hidden_task_not_posted(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = make_manager(tmp)
            try:
                hidden = Task("x1", "recv", "t", hidden=True, job="job1")
                manager._add(hidden)
                self.assertNotIn("x1", [e["task"].xid for e in manager._test_events if "task" in e])
                visible = Task("x2", "recv", "t")
                manager._add(visible)
                self.assertIn("x2", [e["task"].xid for e in manager._test_events if "task" in e])
            finally:
                manager.shutdown()


class RawReadTests(unittest.TestCase):
    def test_raw_read_skips_cipher_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = make_manager(tmp)
            try:
                target = Path(tmp) / "cipher.java"
                payload = b"E-SafeNet LOCK" + b"\x00" * 32
                target.write_bytes(payload)
                chunks = list(manager._read_file(str(target), Task("t", "send", "t"), raw=True))
                self.assertEqual(b"".join(chunks), payload)
            finally:
                manager.shutdown()


class TargetBuildTests(unittest.TestCase):
    def test_targets_follow_kind(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "src"
            folder.mkdir()
            single = root / "a.java"
            single.write_text("x", encoding="utf-8")
            manager = make_manager(tmp)
            try:
                files, dirs, tops = fsutil.enumerate_paths(
                    [str(folder), str(single)], unique_tops=True)
                targets = manager._targets_from_tops(tops)
                self.assertEqual(targets[0]["kind"], "dir")
                self.assertEqual(Path(targets[0]["dst"]).name, "src_明文")
                self.assertEqual(targets[1]["kind"], "file")
                self.assertEqual(Path(targets[1]["dst"]), root)
            finally:
                manager.shutdown()


class RequesterExtsTests(unittest.TestCase):
    def test_prefers_peer_hosts(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = make_manager(tmp)
            try:
                manager.config.hosts = {".java": "python"}
                manager.peer_hosts = {}
                self.assertEqual(manager._requester_exts(), {".java"})
                manager.peer_hosts = {".C": "Code.exe"}
                self.assertEqual(manager._requester_exts(), {".c"})
            finally:
                manager.shutdown()


class ReturnStripTests(unittest.TestCase):
    def test_strip_top(self):
        from cdgxfer.transfer import _strip_top
        self.assertEqual(_strip_top("src\\sub\\a.java", "src"), "sub\\a.java")
        self.assertEqual(_strip_top("src", "src"), "")
        self.assertEqual(_strip_top("a.java", "a.java"), "")
        self.assertEqual(_strip_top("other\\a.java", "src"), "other\\a.java")


class TopGuardTests(unittest.TestCase):
    def test_rejects_escape(self):
        from cdgxfer.transfer import _safe_top_path
        root = tempfile.mkdtemp()
        self.assertIsNone(_safe_top_path(root, "..\\..\\x"))
        self.assertIsNone(_safe_top_path(root, "C:\\x"))
        self.assertIsNone(_safe_top_path(root, ""))
        self.assertIsNone(_safe_top_path(root, "a\\b"))
        self.assertEqual(_safe_top_path(root, "src"), os.path.join(root, "src"))
