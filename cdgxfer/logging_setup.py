"""日志初始化。"""

from __future__ import annotations

import logging
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOG_NAME = "cdgxfer"


def _log_file(cfg) -> Path:
    candidate = cfg.path.parent / "cdgxfer.log"
    try:
        candidate.parent.mkdir(parents=True, exist_ok=True)
        with open(candidate, "a", encoding="utf-8"):
            pass
        return candidate
    except OSError:
        fallback = Path.home() / "CDGFileTransfer" / "cdgxfer.log"
        fallback.parent.mkdir(parents=True, exist_ok=True)
        return fallback


def setup_logging(cfg) -> logging.Logger:
    logger = logging.getLogger(LOG_NAME)
    if logger.handlers:
        return logger

    level_name = getattr(logging, (cfg.log_level or "INFO").upper(), logging.INFO)
    logger.setLevel(level_name)

    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    handler = RotatingFileHandler(
        _log_file(cfg), maxBytes=2 * 1024 * 1024, backupCount=2, encoding="utf-8",
    )
    handler.setFormatter(formatter)
    logger.addHandler(handler)

    if not getattr(sys, "frozen", False) and sys.stderr is not None:
        console = logging.StreamHandler()
        console.setFormatter(formatter)
        logger.addHandler(console)

    def _hook(exc_type, exc, tb):
        logger.error("未捕获异常", exc_info=(exc_type, exc, tb))

    sys.excepthook = _hook
    threading.excepthook = lambda args: logger.error(
        "线程未捕获异常 %s", args.thread.name if args.thread else "?",
        exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
    )
    logger.info("日志已启动: %s", _log_file(cfg))
    return logger
