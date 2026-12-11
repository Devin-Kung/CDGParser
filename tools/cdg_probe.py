#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""亿赛通（CDG）透明加密探测工具（单文件，可打包为 exe）

用途
----
在装有亿赛通透明加密客户端的 Windows 电脑上运行，判断：
  1) 把程序改成受信进程名（wps.exe / Code.exe / devenv.exe ...）后，能否读到明文；
  2) 每种扩展名应该用哪个宿主进程名；
  3) 受信进程写文件时是否会被重新加密（决定临时文件 / 报告策略）。

安全说明
--------
* 只读取样本文件，绝不修改原文件；
* 会在临时目录复制自身并改名做对比测试，结束自动清理（--keep 可保留）；
* 报告写到 exe 所在目录或 --out 指定目录。

用法
----
  cdg_probe.exe                                 自动在桌面/文档/下载里找样本并测试
  cdg_probe.exe --samples "C:\\a.docx;D:\\b.txt"
  cdg_probe.exe --samples "D:\\project" --max-samples 30
  cdg_probe.exe --hosts "wps.exe,Code.exe" --no-python --no-write
  cdg_probe.exe --keep                          保留临时目录便于排查

内部角色（主流程自动调用，无需手动使用）：
  --role read  --file a --file b
  --role write --file a --text "..."
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

VERSION = "1.1"

DEFAULT_HOSTS = [
    "wps.exe",        # WPS 文字
    "wpp.exe",        # WPS 演示
    "et.exe",         # WPS 表格
    "Code.exe",       # VS Code
    "idea64.exe",     # IntelliJ IDEA
    "studio64.exe",   # Android Studio
    "devenv.exe",     # Visual Studio
    "notepad++.exe",  # Notepad++
    "winword.exe",    # Word
    "excel.exe",      # Excel
    "java.exe",       # Java
]

SAMPLE_EXTS = {
    ".doc", ".docx", ".docm", ".xls", ".xlsx", ".xlsm", ".ppt", ".pptx", ".pptm",
    ".pdf", ".rtf", ".wps", ".et", ".dps",
    ".txt", ".csv", ".md", ".log", ".ini", ".cfg", ".conf", ".yml", ".yaml", ".toml",
    ".py", ".json", ".xml", ".html", ".htm", ".vue", ".php", ".go", ".rs", ".lua", ".sh",
    ".c", ".cpp", ".h", ".hpp", ".cs", ".java", ".kt", ".kts", ".gradle", ".properties",
    ".iml", ".pro", ".proto", ".sql", ".js", ".ts", ".bat", ".ps1",
    ".class", ".jar", ".aar", ".apk", ".aab", ".dex", ".so", ".dll",
    ".zip", ".rar", ".7z", ".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp",
    ".psd", ".ttf", ".otf", ".dwg", ".vsdx", ".xmind", ".fbx",
    ".db", ".sqlite",
}

TEXT_EXTS = {
    ".txt", ".csv", ".md", ".log", ".ini", ".cfg", ".conf", ".yml", ".yaml", ".toml",
    ".py", ".json", ".xml", ".html", ".htm", ".vue", ".php", ".go", ".rs", ".lua", ".sh",
    ".c", ".cpp", ".h", ".hpp", ".cs", ".java", ".kt", ".kts", ".gradle", ".properties",
    ".iml", ".pro", ".proto", ".sql", ".js", ".ts", ".bat", ".ps1", ".rtf",
}

MAGIC = {
    ".docx": b"PK\x03\x04", ".xlsx": b"PK\x03\x04", ".pptx": b"PK\x03\x04",
    ".docm": b"PK\x03\x04", ".xlsm": b"PK\x03\x04", ".pptm": b"PK\x03\x04",
    ".zip": b"PK\x03\x04", ".vsdx": b"PK\x03\x04", ".xmind": b"PK\x03\x04",
    ".jar": b"PK\x03\x04", ".aar": b"PK\x03\x04", ".apk": b"PK\x03\x04", ".aab": b"PK\x03\x04",
    ".doc": b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",
    ".xls": b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",
    ".ppt": b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",
    ".wps": b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",
    ".et": b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",
    ".dps": b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",
    ".pdf": b"%PDF",
    ".png": b"\x89PNG\r\n\x1a\n",
    ".jpg": b"\xff\xd8\xff", ".jpeg": b"\xff\xd8\xff",
    ".gif": b"GIF8", ".bmp": b"BM", ".webp": b"RIFF",
    ".rar": b"Rar!", ".7z": b"7z\xbc\xaf\x27\x1c",
    ".psd": b"8BPS", ".dwg": b"AC10", ".fbx": b"Kaydara",
    ".class": b"\xca\xfe\xba\xbe", ".dex": b"dex\n", ".so": b"\x7fELF",
    ".sqlite": b"SQLite format 3\x00", ".ttf": b"\x00\x01\x00\x00", ".otf": b"OTTO",
    ".rtf": b"{\\rtf",
}

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


# ---------------------------------------------------------------- 基础工具

def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def is_admin() -> bool:
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def say(text: str = "") -> None:
    try:
        print(text)
    except UnicodeEncodeError:
        enc = sys.stdout.encoding or "utf-8"
        print(text.encode(enc, errors="replace").decode(enc, errors="replace"))
    sys.stdout.flush()


def head_bytes(path: Path, limit: int):
    """读取文件头部，返回 (size, head, error)。"""
    try:
        size = path.stat().st_size
        with open(path, "rb") as f:
            head = f.read(limit)
        return size, head, None
    except Exception as exc:  # noqa: BLE001
        return None, b"", "%s: %s" % (type(exc).__name__, exc)


def text_like(data: bytes) -> bool:
    if not data:
        return False
    n = len(data)
    ctrl = sum(1 for x in data if x < 32 and x not in (9, 10, 13))
    if ctrl / n > 0.02:
        return False
    printable = sum(1 for x in data if 32 <= x <= 126 or x in (9, 10, 13)) / n
    if printable >= 0.85:
        return True
    # GBK 等非 UTF-8 文本：无 NUL 且控制字符极少，也按文本处理
    if b"\x00" not in data and ctrl / n < 0.02:
        return True
    try:
        data.decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False


def looks_plain(ext: str, data: bytes):
    """返回 (是否像明文, 判定依据)。"""
    if not data:
        return False, "empty"
    if ext in MAGIC:
        return data.startswith(MAGIC[ext]), "magic"
    if ext in TEXT_EXTS:
        return text_like(data), "text"
    return (True, "text") if text_like(data) else (False, "unknown")


def runner_info():
    return {
        "exe": str(Path(sys.executable).resolve()),
        "image": Path(sys.executable).name,
        "frozen": is_frozen(),
        "pid": os.getpid(),
        "admin": is_admin(),
        "computer": os.environ.get("COMPUTERNAME", ""),
        "user": os.environ.get("USERNAME", ""),
    }


# ---------------------------------------------------------------- 子进程角色

def role_read(args) -> int:
    files = args.file or []
    limit = max(16, int(args.limit or 512))
    payload = {"role": "read", "runner": runner_info(), "limit": limit, "files": []}
    for raw in files:
        p = Path(raw)
        size, head, err = head_bytes(p, limit)
        payload["files"].append({
            "file": str(p),
            "size": size,
            "head_hex": head.hex(),
            "head_sha": hashlib.sha256(head).hexdigest(),
            "ok": err is None,
            "error": err,
        })
    sys.stdout.write(json.dumps(payload, ensure_ascii=False))
    sys.stdout.flush()
    return 0


def role_write(args) -> int:
    text = args.text or ""
    data = text.encode("utf-8")
    payload = {"role": "write", "runner": runner_info(), "files": []}
    for raw in (args.file or []):
        p = Path(raw)
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
            payload["files"].append({"file": str(p), "ok": True, "bytes": len(data)})
        except Exception as exc:  # noqa: BLE001
            payload["files"].append({
                "file": str(p), "ok": False,
                "error": "%s: %s" % (type(exc).__name__, exc),
            })
    sys.stdout.write(json.dumps(payload, ensure_ascii=False))
    sys.stdout.flush()
    return 0


# ---------------------------------------------------------------- 运行子进程

def _run(cmd, timeout, env=None):
    try:
        cp = subprocess.run(
            cmd,
            capture_output=True,
            timeout=timeout,
            creationflags=_NO_WINDOW,
            env=env,
        )
        out = cp.stdout.decode("utf-8", errors="replace")
        err = cp.stderr.decode("utf-8", errors="replace")
        start, end = out.find("{"), out.rfind("}")
        if start < 0 or end < start:
            return {"error": "子进程没有返回 JSON (rc=%s)" % cp.returncode,
                    "stderr": err[-500:]}
        return json.loads(out[start:end + 1])
    except subprocess.TimeoutExpired:
        return {"error": "超时(%ss)" % timeout}
    except Exception as exc:  # noqa: BLE001
        return {"error": "%s: %s" % (type(exc).__name__, exc)}


def invoke_read_exe(exe: Path, samples, timeout, limit):
    cmd = [str(exe), "--role", "read", "--limit", str(limit)]
    for item in samples:
        cmd.extend(["--file", str(item)])
    return _run(cmd, timeout)


def invoke_write_exe(exe: Path, target: Path, text: str, timeout):
    return _run([str(exe), "--role", "write", "--file", str(target), "--text", text], timeout)


INLINE_READ = r"""
import sys, json, hashlib, os
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
limit = int(sys.argv[1])
out = {"role": "read", "files": []}
for path in sys.argv[2:]:
    item = {"file": path, "size": None, "head_hex": "", "head_sha": "",
            "ok": False, "error": None}
    try:
        with open(path, "rb") as f:
            head = f.read(limit)
        item["size"] = os.path.getsize(path)
        item["head_hex"] = head.hex()
        item["head_sha"] = hashlib.sha256(head).hexdigest()
        item["ok"] = True
    except Exception as exc:
        item["error"] = "%s: %s" % (type(exc).__name__, exc)
    out["files"].append(item)
print(json.dumps(out, ensure_ascii=False))
"""

INLINE_WRITE = r"""
import sys, json
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
path, text = sys.argv[1], sys.argv[2]
out = {"role": "write", "files": []}
try:
    open(path, "wb").write(text.encode("utf-8"))
    out["files"].append({"file": path, "ok": True})
except Exception as exc:
    out["files"].append({"file": path, "ok": False,
                         "error": "%s: %s" % (type(exc).__name__, exc)})
print(json.dumps(out, ensure_ascii=False))
"""

_LAUNCH_READ = "exec(__import__('base64').b64decode('%s').decode('utf-8'))" % (
    base64.b64encode(INLINE_READ.encode("utf-8")).decode("ascii"))
_LAUNCH_WRITE = "exec(__import__('base64').b64decode('%s').decode('utf-8'))" % (
    base64.b64encode(INLINE_WRITE.encode("utf-8")).decode("ascii"))


def invoke_read_python(python: Path, samples, timeout, limit, env=None):
    cmd = [str(python), "-c", _LAUNCH_READ, str(limit)]
    cmd.extend(str(item) for item in samples)
    return _run(cmd, timeout, env=env)


def invoke_write_python(python: Path, target: Path, text: str, timeout, env=None):
    return _run([str(python), "-c", _LAUNCH_WRITE, str(target), text], timeout, env=env)


def python_env(python: Path):
    """给改名副本准备环境：PYTHONHOME + PATH，保证 DLL 与标准库仍可加载。"""
    env = os.environ.copy()
    folder = str(python.parent)
    env["PYTHONHOME"] = folder
    env["PATH"] = folder + os.pathsep + env.get("PATH", "")
    env["PYTHONNOUSERSITE"] = "1"
    return env


# ---------------------------------------------------------------- 样本收集

def walk_files(root: Path, max_depth: int, max_size: int, out, limit=600):
    if len(out) >= limit or not root.exists():
        return
    try:
        base_depth = len(root.parts)
        for dirpath, dirnames, filenames in os.walk(root):
            cur = Path(dirpath)
            if len(cur.parts) - base_depth >= max_depth:
                dirnames[:] = []
            dirnames[:] = [d for d in dirnames if not d.startswith((".", "$"))][:20]
            for name in filenames:
                if name.startswith("~$"):
                    continue
                p = cur / name
                if p.suffix.lower() not in SAMPLE_EXTS:
                    continue
                try:
                    size = p.stat().st_size
                except OSError:
                    continue
                if size <= 0 or size > max_size:
                    continue
                out.append(p.resolve())
                if len(out) >= limit:
                    return
    except Exception:  # noqa: BLE001
        return


def collect_samples(args):
    max_size = int(args.max_size_mb) * 1024 * 1024
    found = []
    if args.samples:
        for raw in re.split(r"[;|]", args.samples):
            raw = raw.strip().strip('"').strip("'")
            if not raw:
                continue
            p = Path(raw).expanduser()
            if p.is_dir():
                walk_files(p, max_depth=4, max_size=max_size, out=found)
            elif p.is_file():
                found.append(p.resolve())
    if not found:
        home = Path.home()
        roots = [home / "Desktop", home / "Documents", home / "Downloads", Path.cwd()]
        for root in roots:
            walk_files(root, max_depth=3, max_size=max_size, out=found)

    picked, seen = [], set()
    for p in found:
        try:
            key = str(p.resolve()).lower()
        except OSError:
            key = str(p).lower()
        if key in seen or "cdg_probe_report" in p.name.lower():
            continue
        seen.add(key)
        picked.append(p)

    priority = [".docx", ".doc", ".xlsx", ".xls", ".pptx", ".ppt", ".pdf",
                ".txt", ".py", ".json", ".c", ".cpp", ".h", ".java", ".cs",
                ".csv", ".md", ".png", ".jpg", ".zip"]
    first_by_ext, rest = {}, []
    for p in picked:
        ext = p.suffix.lower()
        if ext not in first_by_ext:
            first_by_ext[ext] = p
        else:
            rest.append(p)
    ordered = sorted(
        first_by_ext.values(),
        key=lambda p: (priority.index(p.suffix.lower())
                       if p.suffix.lower() in priority else len(priority),
                       str(p).lower()),
    )
    ordered.extend(rest)
    return ordered[: int(args.max_samples)]


# ---------------------------------------------------------------- 分组测试

def run_exe_group(workdir: Path, samples, hosts, args):
    if not is_frozen():
        return None
    self_exe = Path(sys.executable).resolve()
    group = {"kind": "exe_copy", "self_exe": str(self_exe),
             "host_names": ["_baseline"], "runs": {}}

    baseline = workdir / "_cdg_probe_baseline.exe"
    shutil.copy2(self_exe, baseline)
    say("  [基线] %s" % baseline.name)
    group["runs"]["_baseline"] = invoke_read_exe(baseline, samples, args.timeout, args.limit)

    for name in hosts:
        dst = workdir / name
        if dst.exists():
            group["runs"][name] = {"error": "目标已存在，跳过"}
            continue
        try:
            shutil.copy2(self_exe, dst)
        except Exception as exc:  # noqa: BLE001
            group["runs"][name] = {"error": "复制失败: %s" % exc}
            continue
        say("  [测试] %s" % name)
        group["host_names"].append(name)
        group["runs"][name] = invoke_read_exe(dst, samples, args.timeout, args.limit)
    return group


def find_pythons():
    candidates = []
    if not is_frozen():
        candidates.append(Path(sys.executable))
    for name in ("python", "python3"):
        p = shutil.which(name)
        if p:
            candidates.append(Path(p))
    try:
        cp = subprocess.run(
            ["py", "-3", "-c", "import sys;print(sys.executable)"],
            capture_output=True, timeout=10, creationflags=_NO_WINDOW,
        )
        lines = cp.stdout.decode("utf-8", errors="replace").strip().splitlines()
        if lines:
            candidates.append(Path(lines[-1]))
    except Exception:  # noqa: BLE001
        pass
    roots = [
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Python",
        Path.home() / "scoop" / "apps" / "python" / "current",
        Path("C:/"),
        Path(os.environ.get("ProgramFiles", "C:/Program Files")),
        Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)")),
    ]
    for root in roots:
        try:
            if (root / "python.exe").exists():
                candidates.append(root / "python.exe")
            for d in root.glob("Python3*"):
                exe = d / "python.exe"
                if exe.exists():
                    candidates.append(exe)
        except Exception:  # noqa: BLE001
            pass

    resolved, seen = [], set()
    for cand in candidates:
        try:
            if not cand.exists():
                continue
            cp = subprocess.run(
                [str(cand), "-c", "import sys;print(sys.executable)"],
                capture_output=True, timeout=10, creationflags=_NO_WINDOW,
            )
            lines = cp.stdout.decode("utf-8", errors="replace").strip().splitlines()
            path = Path(lines[-1]) if lines else cand
        except Exception:  # noqa: BLE001
            path = cand
        try:
            key = str(path.resolve()).lower()
        except OSError:
            key = str(path).lower()
        if key in seen or not path.exists():
            continue
        seen.add(key)
        resolved.append(path.resolve())
    return resolved[:2]


def run_python_group(workdir: Path, samples, hosts, args):
    pythons = find_pythons()
    if not pythons:
        say("  [跳过] 没找到可用的 Python 解释器")
        return None
    python = pythons[0]
    host_dir = workdir / "pyhosts"
    host_dir.mkdir(parents=True, exist_ok=True)
    group = {
        "kind": "python_copy",
        "python": str(python),
        "host_dir": str(host_dir),
        "host_names": ["_baseline"],
        "runs": {},
        "note": "",
    }
    say("  [基线] %s（原始文件名）" % python)
    group["runs"]["_baseline"] = invoke_read_python(python, samples, args.timeout, args.limit)

    env = python_env(python)
    for name in hosts:
        dst = host_dir / name
        if dst.exists():
            continue
        try:
            shutil.copy2(python, dst)  # 只复制解释器，DLL/Lib 由 PYTHONHOME+PATH 指向原目录
        except Exception as exc:  # noqa: BLE001
            say("  [跳过] 无法创建 %s: %s" % (name, exc))
            continue
        say("  [测试] %s" % name)
        group["host_names"].append(name)
        group["runs"][name] = invoke_read_python(dst, samples, args.timeout, args.limit, env=env)
    if len(group["host_names"]) == 1:
        group["note"] = "未能创建 Python 改名副本"
    return group


def _read_map(run):
    if not isinstance(run, dict) or run.get("error"):
        return {}
    return {str(item.get("file")): item for item in run.get("files", [])}


def run_write_tests(workdir: Path, args):
    """验证受信进程写入的文件，未改名进程是否还能读到明文。"""
    token = "CDG_PROBE_WRITE_%s" % int(time.time())
    token_bytes = (token + "\n").encode("utf-8")
    results = {"token": token, "token_hex": token_bytes.hex(), "cases": []}

    if is_frozen():
        mode = "exe"
        runners = {"_baseline": workdir / "_cdg_probe_baseline.exe"}
        for name in ("wps.exe", "Code.exe"):
            p = workdir / name
            if p.exists():
                runners[name] = p

        def do_write(exe, target):
            return invoke_write_exe(exe, target, token + "\n", args.timeout)

        def do_read(exe, files):
            return invoke_read_exe(exe, files, args.timeout, args.limit)
    else:
        pythons = find_pythons()
        if not pythons:
            return None
        mode = "python"
        python = pythons[0]
        env = python_env(python)
        host_dir = workdir / "pyhosts"
        host_dir.mkdir(parents=True, exist_ok=True)
        runners = {"_baseline": python}
        for name in ("wps.exe", "Code.exe"):
            dst = host_dir / name
            try:
                if not dst.exists():
                    shutil.copy2(python, dst)
                runners[name] = dst
            except Exception:  # noqa: BLE001
                pass

        def do_write(exe, target):
            return invoke_write_python(exe, target, token + "\n", args.timeout,
                                       env=env if exe != python else None)

        def do_read(exe, files):
            return invoke_read_python(exe, files, args.timeout, args.limit,
                                      env=env if exe != python else None)

    for writer, exe in runners.items():
        key = writer.replace(".exe", "").lstrip("_")
        files = []
        for ext in (".txt", ".ini"):
            target = workdir / ("write_%s%s" % (key, ext))
            do_write(exe, target)
            files.append(target)
        rmap = _read_map(do_read(runners["_baseline"], files))
        case = {"writer": writer, "mode": mode, "files": []}
        for target in files:
            item = rmap.get(str(target)) or {}
            head_hex = item.get("head_hex") or ""
            case["files"].append({
                "file": str(target),
                "read_ok": bool(item.get("ok")),
                "plaintext_visible_to_untrusted": head_hex.startswith(token_bytes.hex()),
                "error": item.get("error"),
            })
        results["cases"].append(case)
    return results


# ---------------------------------------------------------------- 分析

def analyze(samples, groups):
    rows = []
    for sample in samples:
        ext = sample.suffix.lower()
        row = {"file": str(sample), "ext": ext, "name": sample.name, "groups": {}}
        for gname, group in groups.items():
            if not group:
                continue
            baseline = _read_map(group["runs"].get("_baseline"))
            base_item = baseline.get(str(sample))
            if not base_item or not base_item.get("ok"):
                # 基线（未改名）读不到时，只要改名进程能读到，也说明白名单生效
                hosts = {}
                any_ok = False
                for name in group.get("host_names", []):
                    if name == "_baseline":
                        continue
                    item = _read_map(group["runs"].get(name)).get(str(sample))
                    if not item or not item.get("ok"):
                        hosts[name] = {"verdict": "error",
                                       "error": (item or {}).get("error") or "读取失败"}
                        continue
                    head = bytes.fromhex(item.get("head_hex") or "")
                    plain, reason = looks_plain(ext, head)
                    hosts[name] = {
                        "verdict": "decrypted_no_baseline",
                        "diff": None,
                        "plain": plain,
                        "reason": reason,
                        "head_sha": item.get("head_sha"),
                        "size": item.get("size"),
                    }
                    any_ok = True
                row["groups"][gname] = {
                    "baseline_error": (base_item or {}).get("error") or "基线读取失败",
                    "any_diff": any_ok,
                    "any_decrypted": any_ok,
                    "hosts": hosts,
                }
                continue
            base_head = bytes.fromhex(base_item.get("head_hex") or "")
            base_plain, base_reason = looks_plain(ext, base_head)
            hosts = {}
            any_diff = False
            any_decrypted = False
            for name in group.get("host_names", []):
                if name == "_baseline":
                    continue
                item = _read_map(group["runs"].get(name)).get(str(sample))
                if not item or not item.get("ok"):
                    hosts[name] = {"verdict": "error",
                                   "error": (item or {}).get("error") or "读取失败"}
                    continue
                head = bytes.fromhex(item.get("head_hex") or "")
                host_plain, host_reason = looks_plain(ext, head)
                diff = (item.get("head_sha") != base_item.get("head_sha")
                        or item.get("size") != base_item.get("size"))
                if diff and base_plain:
                    verdict = "diff_on_plain"
                elif diff:
                    verdict = "decrypted"
                else:
                    verdict = "same"
                any_diff = any_diff or diff
                any_decrypted = any_decrypted or verdict == "decrypted"
                hosts[name] = {
                    "verdict": verdict,
                    "diff": diff,
                    "plain": host_plain,
                    "reason": host_reason,
                    "head_sha": item.get("head_sha"),
                    "size": item.get("size"),
                }
            row["groups"][gname] = {
                "baseline_plain": base_plain,
                "baseline_reason": base_reason,
                "baseline_sha": base_item.get("head_sha"),
                "baseline_size": base_item.get("size"),
                "any_diff": any_diff,
                "any_decrypted": any_decrypted,
                "hosts": hosts,
            }
        rows.append(row)

    mapping = {}
    encrypted_samples = 0
    decrypted_samples = 0
    diff_samples = 0
    trusted_baselines = {}
    for row in rows:
        ext = row["ext"]
        row_encrypted = False
        row_decrypted = False
        row_diff = False
        has_cipher_baseline = any(
            "baseline_plain" in data and not data["baseline_plain"]
            for data in row["groups"].values()
        )
        for gname, data in row["groups"].items():
            if "hosts" not in data:
                continue
            if data.get("any_diff") or not data.get("baseline_plain", True):
                row_encrypted = True
            if has_cipher_baseline and data.get("baseline_plain"):
                trusted_baselines.setdefault(gname, {}).setdefault(ext, 0)
                trusted_baselines[gname][ext] += 1
            row_diff = row_diff or bool(data.get("any_diff"))
            for host, info in data["hosts"].items():
                if info.get("verdict") in ("decrypted", "decrypted_no_baseline"):
                    row_decrypted = True
                    mapping.setdefault(ext, {}).setdefault(host, []).append(
                        "%s:%s" % (gname, row["name"]))
        encrypted_samples += 1 if row_encrypted else 0
        decrypted_samples += 1 if row_decrypted else 0
        diff_samples += 1 if row_diff else 0

    if mapping or diff_samples:
        conclusion = "name_only_confirmed"
        conclusion_text = "仅按进程名匹配：成立（改名后能读到明文）"
    elif encrypted_samples == 0:
        conclusion = "no_encrypted_sample"
        conclusion_text = "没有找到确认为加密的样本，无法判断（请用 --samples 指定带锁文件）"
    else:
        conclusion = "rename_no_effect"
        conclusion_text = "改名后仍读到密文：可能校验路径/数字签名，需要注入方案"

    return {
        "rows": rows,
        "mapping": mapping,
        "trusted_baselines": trusted_baselines,
        "encrypted_samples": encrypted_samples,
        "decrypted_samples": decrypted_samples,
        "diff_samples": diff_samples,
        "conclusion": conclusion,
        "conclusion_text": conclusion_text,
    }


# ---------------------------------------------------------------- 报告

def resolve_outdir(args) -> Path:
    if args.out:
        out = Path(args.out).expanduser().resolve()
        out.mkdir(parents=True, exist_ok=True)
        return out
    base = Path(sys.executable).resolve().parent if is_frozen() else Path(__file__).resolve().parent
    try:
        probe = base / (".cdg_write_test_%s" % os.getpid())
        probe.write_text("x", encoding="utf-8")
        probe.unlink()
        return base
    except Exception:  # noqa: BLE001
        desktop = Path.home() / "Desktop"
        return desktop if desktop.exists() else Path.cwd()


def _mapping_lines(mapping):
    lines = []
    for ext in sorted(mapping):
        ordered = sorted(mapping[ext], key=lambda h: -len(mapping[ext][h]))
        parts = ["%s(%d)" % (h, len(mapping[ext][h])) for h in ordered]
        lines.append("  %-8s -> %s" % (ext, ", ".join(parts)))
    return lines


def write_reports(outdir: Path, report):
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    json_path = outdir / "cdg_probe_report.json"
    txt_path = outdir / "cdg_probe_report.txt"
    ini_path = outdir / "cdg_probe_report.ini"
    report["generated_at"] = stamp
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    a = report["analysis"]
    lines = [
        "亿赛通（CDG）透明加密探测报告",
        "=" * 48,
        "生成时间: %s" % stamp,
        "工具版本: %s" % report["version"],
        "计算机: %s   用户: %s   管理员: %s" % (
            report["env"]["computer"], report["env"]["user"], report["env"]["admin"]),
        "运行方式: %s" % ("打包 exe" if report["env"]["frozen"] else "Python 脚本"),
        "样本数量: %d（疑似加密: %d，改名后成功解密: %d）" % (
            len(a["rows"]), a["encrypted_samples"], a["decrypted_samples"]),
        "",
        "[结论] %s" % a["conclusion_text"],
        "",
    ]
    if a["mapping"]:
        lines.append("[扩展名 -> 可用宿主进程]")
        lines.extend(_mapping_lines(a["mapping"]))
        lines.append("")
    if a.get("trusted_baselines"):
        lines.append("[基线进程受信情况]（这些进程不改名也能直接读明文）")
        for gname, exts in sorted(a["trusted_baselines"].items()):
            lines.append("  %s -> %s" % (gname, ", ".join(sorted(exts))))
        lines.append("")
    lines.append("[逐文件结果]")
    labels = {
        "decrypted": "已解密（字节不同）",
        "decrypted_no_baseline": "已解密（基线无法读取）",
        "diff_on_plain": "与基线不同（该宿主可能不受信）",
        "same": "无差异",
        "error": "读取失败",
    }
    for row in a["rows"]:
        lines.append("- %s" % row["file"])
        for gname, data in row["groups"].items():
            if "baseline_error" in data:
                lines.append("    %s: 基线读取失败: %s（改名进程可直接读取）" % (
                    gname, data["baseline_error"]))
            else:
                lines.append("    %s: 基线%s" % (
                    gname,
                    "进程可直接读明文（该进程本身受信，或样本未加密）"
                    if data["baseline_plain"] else "读到密文"))
            for host, info in data.get("hosts", {}).items():
                extra = ""
                if info.get("verdict") in ("decrypted", "decrypted_no_baseline", "diff_on_plain"):
                    extra = "，明文特征%s" % ("符合" if info.get("plain") else "不符合")
                lines.append("        %-14s %s%s" % (
                    host, labels.get(info.get("verdict"), info.get("verdict")), extra))
    lines.append("")
    if report.get("write_tests"):
        lines.append("[写入行为] 受信进程写出的文件能否被未改名进程读成明文，见 JSON -> write_tests")
        lines.append("注意：写入测试在临时工作目录进行，若该目录不在加密范围，结果仅供参考。")
        lines.append("")
    lines.append("提示：若本报告在干净电脑上打不开，说明报告被加密；")
    lines.append("      优先查看 .ini 文件，或直接对控制台结果截图。")
    txt_path.write_text("\r\n".join(lines), encoding="utf-8-sig", newline="")

    ini = [
        "[summary]",
        "version=%s" % report["version"],
        "generated_at=%s" % stamp,
        "computer=%s" % report["env"]["computer"],
        "user=%s" % report["env"]["user"],
        "admin=%s" % report["env"]["admin"],
        "conclusion=%s" % a["conclusion"],
        "conclusion_text=%s" % a["conclusion_text"],
        "sample_total=%d" % len(a["rows"]),
        "sample_encrypted=%d" % a["encrypted_samples"],
        "sample_decrypted=%d" % a["decrypted_samples"],
        "",
        "[mapping]",
    ]
    for ext in sorted(a["mapping"]):
        hosts = sorted(a["mapping"][ext], key=lambda h: -len(a["mapping"][ext][h]))
        ini.append("%s=%s" % (ext, ",".join(hosts)))
    ini.append("")
    ini.append("[trusted_baseline]")
    for gname, exts in sorted(a.get("trusted_baselines", {}).items()):
        ini.append("%s=%s" % (gname, ",".join(sorted(exts))))
    ini.append("")
    ini.append("[samples]")
    for row in a["rows"]:
        states = []
        for gname, data in row["groups"].items():
            if "baseline_plain" not in data:
                continue
            states.append("%s:%s" % (gname, "plain" if data["baseline_plain"] else "encrypted"))
        ini.append("%s=%s" % (row["file"], ";".join(states)))
    ini_path.write_text("\r\n".join(ini), encoding="utf-8-sig", newline="")
    return json_path, txt_path, ini_path


# ---------------------------------------------------------------- 主流程

def banner():
    say("=" * 60)
    say(" 亿赛通（CDG）透明加密探测工具  v%s" % VERSION)
    say("=" * 60)
    info = runner_info()
    say("计算机: %s   用户: %s   管理员: %s" % (info["computer"], info["user"], info["admin"]))
    say("运行方式: %s" % ("打包 exe" if info["frozen"] else "Python 脚本"))
    say("进程名: %s" % info["image"])
    say("")


def run_runner(args) -> int:
    banner()
    samples = collect_samples(args)
    if not samples:
        say("[!] 没有找到样本文件。请用 --samples 指定一个或多个带黄色锁的文件/目录。")
        return 2
    say("样本文件（%d 个）：" % len(samples))
    for p in samples:
        try:
            size = p.stat().st_size
        except OSError:
            size = -1
        say("  - %s  (%s bytes)" % (p, size))
    say("")

    workdir = Path(args.workdir).expanduser().resolve() if args.workdir else Path(
        tempfile.mkdtemp(prefix="cdg_probe_"))
    workdir.mkdir(parents=True, exist_ok=True)
    outdir = resolve_outdir(args)
    say("临时目录: %s" % workdir)
    say("输出目录: %s" % outdir)
    say("")

    if args.hosts:
        hosts = [h.strip() for h in args.hosts.split(",") if h.strip()]
    else:
        hosts = list(DEFAULT_HOSTS)

    say("[1/3] 打包 exe 改名测试")
    exe_group = None
    if is_frozen():
        exe_group = run_exe_group(workdir, samples, hosts, args)
    else:
        say("  [跳过] 当前以 Python 脚本运行，改用 Python 解释器改名测试")
    say("")

    say("[2/3] Python 解释器改名测试")
    py_group = None if args.no_python else run_python_group(workdir, samples, hosts, args)
    say("")

    say("[3/3] 写入行为测试")
    write_tests = None if args.no_write else run_write_tests(workdir, args)
    say("")

    groups = {"exe": exe_group, "python": py_group}
    analysis = analyze(samples, groups)
    report = {
        "version": VERSION,
        "env": runner_info(),
        "samples": [str(p) for p in samples],
        "exe_group": exe_group,
        "python_group": py_group,
        "write_tests": write_tests,
        "analysis": analysis,
    }
    json_path, txt_path, ini_path = write_reports(outdir, report)

    say("=" * 60)
    say("[结论] %s" % analysis["conclusion_text"])
    say("样本: %d 个，疑似加密 %d 个，改名后成功解密 %d 个" % (
        len(analysis["rows"]), analysis["encrypted_samples"], analysis["decrypted_samples"]))
    if analysis["mapping"]:
        say("")
        say("[扩展名 -> 宿主进程]")
        for line in _mapping_lines(analysis["mapping"]):
            say(line)
    if analysis.get("trusted_baselines"):
        say("")
        say("[基线进程本身受信]（不改名也能读明文）")
        for gname, exts in sorted(analysis["trusted_baselines"].items()):
            say("  %s -> %s" % (gname, ", ".join(sorted(exts))))
    say("")
    say("[报告文件]")
    say("  %s" % txt_path)
    say("  %s" % ini_path)
    say("  %s" % json_path)
    say("")
    say("如果 .txt 在干净电脑上打不开，优先看 .ini，或直接对控制台截图。")

    if not args.keep:
        shutil.rmtree(workdir, ignore_errors=True)
    else:
        say("临时目录已保留: %s" % workdir)
    return 0


def build_parser():
    parser = argparse.ArgumentParser(
        description="亿赛通透明加密探测工具：判断改名成受信进程名是否可读到明文。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("--role", choices=["read", "write"], help="内部角色，正常使用无需指定")
    parser.add_argument("--file", action="append", default=[], help="内部角色使用的文件，可重复")
    parser.add_argument("--text", default="", help="write 角色写入的文本")
    parser.add_argument("--limit", type=int, default=4096, help="读取头部字节数（默认 4096）")
    parser.add_argument("--samples", help="样本文件或目录，多个用分号分隔")
    parser.add_argument("--hosts", help="自定义宿主进程名，逗号分隔")
    parser.add_argument("--max-samples", type=int, default=20, help="最多测试多少个样本（默认 20）")
    parser.add_argument("--max-size-mb", type=int, default=20, help="样本最大体积 MB（默认 20）")
    parser.add_argument("--out", help="报告输出目录（默认 exe 所在目录）")
    parser.add_argument("--workdir", help="临时工作目录")
    parser.add_argument("--timeout", type=int, default=60, help="单个子进程超时秒数（默认 60）")
    parser.add_argument("--no-python", action="store_true", help="跳过 Python 解释器改名测试")
    parser.add_argument("--no-write", action="store_true", help="跳过写入行为测试")
    parser.add_argument("--keep", action="store_true", help="保留临时目录")
    parser.add_argument("--no-pause", action="store_true", help="结束后不等待回车")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    if args.role:
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
        return role_read(args) if args.role == "read" else role_write(args)

    try:
        code = run_runner(args)
    except KeyboardInterrupt:
        say("\n[!] 用户中断")
        code = 130
    if not args.no_pause:
        try:
            if sys.stdin and sys.stdin.isatty():
                input("\n按回车退出...")
        except Exception:  # noqa: BLE001
            pass
    return code


if __name__ == "__main__":
    sys.exit(main())
