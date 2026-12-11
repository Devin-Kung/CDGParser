"""配置加载与解释器探测。"""

from __future__ import annotations

import configparser
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

DEFAULT_INI = """; CDG 加密文件传输工具配置（UTF-8）
; 只需要维护 [hosts]：扩展名 = 宿主进程名
; 程序会把自身复制成该宿主名来读取，不需要配置任何 exe 路径

[general]
port = 51234
chunk_kb = 1024
log_level = INFO
; 连接码：6 位数字，留空时发送端启动会自动生成
code =

[hosts]
; 扩展名 = 宿主进程名
; 程序会把自身复制成该宿主名来读取，不需要配置任何 exe 路径
; 目前只有以下四类需要解密；后续需要时自行添加
.java = Code.exe
.c = Code.exe
.h = Code.exe
.cpp = Code.exe

[unknown]
; passthrough = 原样直传（可能是密文）
; fallback    = 用 fallback 指定宿主尝试
; skip        = 拒绝传输并提示
action = passthrough
fallback = Code.exe
"""


class NotConfiguredError(Exception):
    """扩展名未配置且未知扩展名策略为 skip。"""


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def app_dir() -> Path:
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def _local_appdata() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(base) / "CDGFileTransfer"


def _write_default(path: Path) -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(DEFAULT_INI, encoding="utf-8-sig", newline="")
        return True
    except OSError:
        return False


def ensure_config_file(preferred: Path | None = None) -> Path:
    """返回可用的配置文件路径，必要时生成默认配置。"""
    if preferred is not None:
        if not preferred.exists():
            _write_default(preferred)
        return preferred
    first = app_dir() / "config.ini"
    if first.exists():
        return first
    if _write_default(first):
        return first
    fallback = _local_appdata() / "config.ini"
    if not fallback.exists():
        _write_default(fallback)
    return fallback


def _base_of(python: Path) -> Path:
    """如果给的是 venv 解释器，返回其基础解释器。"""
    try:
        if (python.parent / "pyvenv.cfg").exists():
            base = getattr(sys, "_base_executable", None)
            if base and Path(base).exists():
                return Path(base)
    except OSError:
        pass
    return python


@dataclass
class Config:
    path: Path
    port: int = 51234
    python_path: str = ""
    helper: str = "auto"
    chunk_kb: int = 1024
    log_level: str = "INFO"
    code: str = ""
    hosts: dict[str, str] = field(default_factory=dict)
    unknown_action: str = "passthrough"
    unknown_fallback: str = "Code.exe"
    warning: str = ""
    _python: Path | None = None

    # ------------------------------------------------------------ 映射

    def host_for(self, ext: str) -> str | None:
        """返回 helper 宿主名；None 表示主进程直读（passthrough）。"""
        ext = (ext or "").lower()
        if ext and not ext.startswith("."):
            ext = "." + ext
        if ext in self.hosts:
            value = (self.hosts.get(ext) or "").strip()
            if not value or value.lower() in ("python", "direct"):
                return "python"
            return value
        if self.unknown_action == "passthrough":
            return None
        if self.unknown_action == "fallback":
            return (self.unknown_fallback or "Code.exe").strip()
        raise NotConfiguredError("扩展名未配置: %s" % (ext or "(无)"))

    def is_unconfigured(self, ext: str) -> bool:
        ext = (ext or "").lower()
        if ext and not ext.startswith("."):
            ext = "." + ext
        if ext in self.hosts:
            return False
        return self.unknown_action != "fallback"

    # ------------------------------------------------------------ Python

    def resolve_python(self) -> Path | None:
        if self._python is not None:
            return self._python
        candidates: list[Path] = []

        if self.python_path:
            configured = Path(self.python_path).expanduser()
            if not configured.is_absolute():
                configured = self.path.parent / configured
            candidates.append(_base_of(configured))

        if not is_frozen():
            base = getattr(sys, "_base_executable", None) or sys.executable
            candidates.append(Path(base))

        for name in ("python", "python3"):
            found = shutil.which(name)
            if found:
                candidates.append(_base_of(Path(found)))

        try:
            result = subprocess.run(
                ["py", "-3", "-c", "import sys;print(sys.executable)"],
                capture_output=True, timeout=8, creationflags=CREATE_NO_WINDOW,
            )
            lines = result.stdout.decode("utf-8", errors="replace").strip().splitlines()
            if lines:
                candidates.append(_base_of(Path(lines[-1])))
        except Exception:  # noqa: BLE001
            pass

        roots = [
            Path("D:/python"),
            Path("C:/python"),
            Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Python",
            Path(os.environ.get("ProgramFiles", "C:/Program Files")),
            Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)")),
            Path.home() / "scoop" / "apps" / "python" / "current",
        ]
        for root in roots:
            try:
                exe = root / "python.exe"
                if exe.exists():
                    candidates.append(exe)
                for child in root.glob("Python3*"):
                    exe = child / "python.exe"
                    if exe.exists():
                        candidates.append(exe)
            except OSError:
                pass

        seen: set[str] = set()
        for candidate in candidates:
            try:
                if not candidate.exists():
                    continue
                key = str(candidate.resolve()).lower()
            except OSError:
                continue
            if key in seen:
                continue
            seen.add(key)
            self._python = candidate.resolve()
            return self._python
        return None

    def chunk_size(self) -> int:
        return max(64, min(8192, int(self.chunk_kb))) * 1024


def load_config(path: Path | None = None) -> tuple[Config, str]:
    """加载配置，返回 (Config, 警告文本)。"""
    config_path = ensure_config_file(path)
    cfg = Config(path=config_path)
    parser = configparser.ConfigParser(interpolation=None)
    try:
        read_ok = parser.read(config_path, encoding="utf-8-sig")
        if not read_ok:
            cfg.warning = "配置文件读取为空，已使用默认配置"
            return cfg, cfg.warning
    except Exception as exc:  # noqa: BLE001
        cfg.warning = "配置读取失败，已使用默认配置: %s" % exc
        return cfg, cfg.warning

    try:
        if parser.has_section("general"):
            cfg.port = int(parser.get("general", "port", fallback="51234"))
            cfg.python_path = parser.get("general", "python_path", fallback="").strip().strip('"')
            cfg.helper = parser.get("general", "helper", fallback="auto").strip().lower()
            cfg.chunk_kb = int(parser.get("general", "chunk_kb", fallback="1024"))
            cfg.log_level = parser.get("general", "log_level", fallback="INFO").strip().upper()
            cfg.code = parser.get("general", "code", fallback="").strip()
        if parser.has_section("hosts"):
            for key, value in parser.items("hosts"):
                ext = key.strip().lower()
                if ext and not ext.startswith("."):
                    ext = "." + ext
                cfg.hosts[ext] = (value or "").strip()
        if parser.has_section("unknown"):
            action = parser.get("unknown", "action", fallback="passthrough").strip().lower()
            if action not in ("passthrough", "fallback", "skip"):
                action = "passthrough"
            cfg.unknown_action = action
            cfg.unknown_fallback = parser.get("unknown", "fallback", fallback="Code.exe").strip()
    except Exception as exc:  # noqa: BLE001
        cfg.warning = "配置内容有误，已使用默认值: %s" % exc

    if cfg.helper not in ("auto", "python", "exe"):
        cfg.helper = "auto"
    if not (1 <= cfg.port <= 65535):
        cfg.port = 51234
    if cfg.code and (len(cfg.code) != 6 or not cfg.code.isdigit()):
        cfg.code = ""
    return cfg, cfg.warning


def dump_config(cfg: Config) -> str:
    lines = [
        "; CDG 加密文件传输工具配置（由界面保存，UTF-8）",
        "; 只需要维护 [hosts]：扩展名 = 宿主进程名",
        "; 宿主名会自动使用本程序副本，不需要配置 exe 路径",
        "",
        "[general]",
        "port = %d" % cfg.port,
        "chunk_kb = %d" % cfg.chunk_kb,
        "log_level = %s" % cfg.log_level,
        "code = %s" % cfg.code,
        "",
        "[hosts]",
    ]
    for ext in sorted(cfg.hosts):
        lines.append("%s = %s" % (ext, cfg.hosts[ext]))
    lines.extend([
        "",
        "[unknown]",
        "action = %s" % cfg.unknown_action,
        "fallback = %s" % cfg.unknown_fallback,
        "",
    ])
    return "\n".join(lines)


def write_config(cfg: Config, path: Path | None = None) -> Path:
    target = Path(path) if path else cfg.path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(dump_config(cfg), encoding="utf-8-sig", newline="")
    cfg.path = target
    return target


def write_code(cfg: Config, code: str) -> None:
    """只更新 [general] 中的 code，保留配置文件其余内容。"""
    cfg.code = code
    path = cfg.path
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        text = DEFAULT_INI

    lines = text.splitlines()
    out: list[str] = []
    in_general = False
    written = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if in_general and not written:
                out.append("code = %s" % code)
                written = True
            in_general = stripped.lower() == "[general]"
            out.append(line)
            continue
        if in_general and not written:
            key = stripped.split("=", 1)[0].strip().lower() if "=" in stripped else ""
            if key == "code":
                out.append("code = %s" % code)
                written = True
                continue
        out.append(line)

    if not written:
        if in_general:
            out.append("code = %s" % code)
        else:
            out.extend(["", "[general]", "code = %s" % code])

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(out) + "\n", encoding="utf-8-sig", newline="")
