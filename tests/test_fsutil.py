import os
import tempfile
import unittest
from pathlib import Path

from cdgxfer import fsutil


class FsUtilTests(unittest.TestCase):
    def test_enum_and_conflict(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a").mkdir()
            (root / "a" / "b.txt").write_text("hello", encoding="utf-8")
            (root / "empty").mkdir()
            (root / "中文.txt").write_text("内容", encoding="utf-8")

            files, dirs = fsutil.enumerate_items([str(root)])
            top = root.name
            rels = sorted(item["rel"] for item in files)
            self.assertIn(top + "\\a\\b.txt", rels)
            self.assertIn(top + "\\中文.txt", rels)
            self.assertIn(top + "\\a", dirs)
            self.assertIn(top + "\\empty", dirs)

            target = root / "out" / "b.txt"
            target.parent.mkdir()
            target.write_text("old", encoding="utf-8")
            self.assertEqual(Path(fsutil.unique_path(str(target))).name, "b (1).txt")

    def test_safe_join(self):
        root = tempfile.mkdtemp()
        self.assertTrue(fsutil.safe_join(root, "a\\b.txt").endswith("b.txt"))
        for bad in ("..\\x", "C:\\x", "\\x", "a\\..\\..\\x"):
            with self.assertRaises(ValueError):
                fsutil.safe_join(root, bad)

    def test_list_dir_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "z.txt").write_text("x", encoding="utf-8")
            (root / "a").mkdir()
            entries = fsutil.list_dir(str(root))
            self.assertTrue(entries[0]["dir"])
            self.assertEqual(entries[0]["name"], "a")

    def test_format(self):
        self.assertEqual(fsutil.format_size(0), "0 B")
        self.assertIn("KB", fsutil.format_size(2048))

    def test_enumerate_paths_tops(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "x" / "src").mkdir(parents=True)
            (root / "y" / "src").mkdir(parents=True)
            (root / "x" / "src" / "a.java").write_text("a", encoding="utf-8")
            (root / "y" / "src" / "b.java").write_text("b", encoding="utf-8")
            (root / "one.txt").write_text("1", encoding="utf-8")
            (root / "two").mkdir()
            (root / "two" / "one.txt").write_text("2", encoding="utf-8")

            paths = [str(root / "x" / "src"), str(root / "y" / "src"),
                     str(root / "one.txt"), str(root / "two" / "one.txt")]
            files, dirs, tops = fsutil.enumerate_paths(paths, unique_tops=True)

            names = [item["top"] for item in tops]
            self.assertEqual(names[:2], ["src", "src (2)"])
            rels = sorted(item["rel"] for item in files)
            self.assertIn("src\\a.java", rels)
            self.assertIn("src (2)\\b.java", rels)
            # 两个同名单文件被去重
            self.assertIn("one.txt", rels)
            self.assertIn("one (2).txt", rels)
            self.assertEqual(tops[0]["kind"], "dir")
            self.assertEqual(tops[2]["kind"], "file")


if __name__ == "__main__":
    unittest.main()
