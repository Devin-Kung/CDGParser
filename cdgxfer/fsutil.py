"""本地文件系统工具。"""

from __future__ import annotations

import os
import re
import string
import time
from pathlib import Path

_DRIVE_RE = re.compile(r"^[A-Za-z]:")


def long_path(path: str) -> str:
    """为超长路径加 Windows 扩展前缀。"""
    p = os.path.abspath(path)
    if os.name == "nt" and len(p) >= 240 and not p.startswith("\\\\?\\"):
        return "\\\\?\\" + p
    return p


def list_drives() -> list[str]:
    if os.name != "nt":
        return ["/"]
    return ["%s:\\" % d for d in string.ascii_uppercase if os.path.exists("%s:\\" % d)]


def list_dir(path: str) -> list[dict]:
    """列出目录内容，目录排在前面。"""
    entries: list[dict] = []
    with os.scandir(long_path(path)) as it:
        for entry in it:
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
                stat = entry.stat(follow_symlinks=False)
                entries.append({
                    "name": entry.name,
                    "dir": is_dir,
                    "size": 0 if is_dir else stat.st_size,
                    "mtime": int(stat.st_mtime),
                    "ext": "" if is_dir else os.path.splitext(entry.name)[1].lower(),
                })
            except OSError:
                continue
    entries.sort(key=lambda item: (not item["dir"], item["name"].lower()))
    return entries


def _base_name(path: str) -> str:
    name = os.path.basename(path.rstrip("\\/"))
    if not name:
        name = path.replace(":", "").replace("\\", "").replace("/", "") or "root"
    return name


def _walk_dir(root: str, top_rel: str, files: list[dict], dirs: list[str]) -> None:
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [
            d for d in dirnames
            if not os.path.islink(os.path.join(dirpath, d))
        ]
        rel_dir = os.path.relpath(dirpath, root)
        for d in dirnames:
            rel = os.path.join(top_rel, d) if rel_dir == "." else os.path.join(top_rel, rel_dir, d)
            dirs.append(rel.replace("/", "\\"))
        for name in filenames:
            abs_path = os.path.join(dirpath, name)
            try:
                stat = os.stat(long_path(abs_path))
            except OSError:
                continue
            rel = os.path.join(top_rel, name) if rel_dir == "." else os.path.join(top_rel, rel_dir, name)
            files.append({
                "rel": rel.replace("/", "\\"),
                "abs": abs_path,
                "size": stat.st_size,
                "mtime": int(stat.st_mtime),
            })


def _dedupe_name(name: str, used: set) -> str:
    """同批选择里出现重名时，在扩展名前追加 (2)、(3)……"""
    key = name.lower()
    if key not in used:
        used.add(key)
        return name
    stem, ext = os.path.splitext(name)
    index = 2
    while True:
        candidate = "%s (%d)%s" % (stem, index, ext)
        if candidate.lower() not in used:
            used.add(candidate.lower())
            return candidate
        index += 1


def enumerate_paths(paths: list[str], unique_tops: bool = False):
    """把文件/文件夹选择展开为 (文件列表, 目录列表, 顶层项列表)。

    files 的 rel 以顶层项名开头；tops 每项含 top / kind / path。
    unique_tops=True 时对重名顶层项去重，保证 rel 前缀唯一。
    """
    files: list[dict] = []
    dirs: list[str] = []
    tops: list[dict] = []
    used: set = set()
    for raw in paths:
        path = os.path.abspath(raw)
        if os.path.isdir(path):
            top = _base_name(path)
            if unique_tops:
                top = _dedupe_name(top, used)
            dirs.append(top)
            tops.append({"top": top, "kind": "dir", "path": path})
            _walk_dir(path, top, files, dirs)
        elif os.path.isfile(path):
            try:
                stat = os.stat(long_path(path))
            except OSError:
                continue
            name = os.path.basename(path)
            if unique_tops:
                name = _dedupe_name(name, used)
            files.append({
                "rel": name,
                "abs": path,
                "size": stat.st_size,
                "mtime": int(stat.st_mtime),
            })
            tops.append({"top": name, "kind": "file", "path": path})
    return files, dirs, tops


def enumerate_items(paths: list[str], unique_tops: bool = False):
    """把文件/文件夹选择展开为 (文件列表, 目录列表)。"""
    files, dirs, _ = enumerate_paths(paths, unique_tops)
    return files, dirs


def safe_join(root: str, rel: str) -> str:
    """把对端给的相对路径安全地拼到本地目标目录下。"""
    raw = rel or ""
    if raw.startswith(("\\", "/")):
        raise ValueError("非法相对路径: %s" % raw)
    rel = raw.replace("/", "\\").strip("\\")
    if not rel:
        raise ValueError("空路径")
    if os.path.isabs(rel) or _DRIVE_RE.match(rel) or ".." in rel.split("\\"):
        raise ValueError("非法相对路径: %s" % rel)
    root_abs = os.path.abspath(root)
    full = os.path.abspath(os.path.join(root_abs, rel))
    try:
        if os.path.commonpath([root_abs, full]) != root_abs:
            raise ValueError("路径越界: %s" % rel)
    except ValueError:
        raise ValueError("路径越界: %s" % rel) from None
    return full


def unique_path(path: str) -> str:
    """目标已存在时追加 (1)、(2)……"""
    if not os.path.exists(long_path(path)):
        return path
    folder, name = os.path.split(path)
    stem, ext = os.path.splitext(name)
    index = 1
    while True:
        candidate = os.path.join(folder, "%s (%d)%s" % (stem, index, ext))
        if not os.path.exists(long_path(candidate)):
            return candidate
        index += 1


def ensure_dir(path: str) -> None:
    os.makedirs(long_path(path), exist_ok=True)


def format_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return ("%.0f %s" % (value, unit)) if unit == "B" else ("%.1f %s" % (value, unit))
        value /= 1024
    return "%.1f TB" % value


def format_time(timestamp: int) -> str:
    if not timestamp:
        return "--"
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(timestamp))


def home_dir() -> str:
    return str(Path.home())
