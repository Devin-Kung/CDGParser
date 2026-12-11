"""程序入口逻辑。"""

from __future__ import annotations

import argparse
import sys

from . import __version__ as APP_VERSION
from . import config as config_mod
from . import helper, logging_setup


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="CDGFileTransfer")
    parser.add_argument("--helper", action="store_true", help="内部 helper 模式")
    parser.add_argument("--port", type=int, help="helper 回环端口")
    parser.add_argument("--token", help="helper 校验令牌")
    parser.add_argument("--check", action="store_true", help="自检后退出")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)

    if args.helper:
        if args.port is None or not args.token:
            return 2
        helper.run_helper(args.port, args.token)
        return 0

    cfg, warning = config_mod.load_config()
    log = logging_setup.setup_logging(cfg)
    helper.cleanup_old_workdirs()
    if cfg.warning:
        log.warning(cfg.warning)

    if args.check:
        log.info("自检完成：version=%s hosts=%d unknown=%s",
                 APP_VERSION, len(cfg.hosts), cfg.unknown_action)
        return 0

    from . import webui  # 延迟导入，避免 helper 模式加载界面依赖

    return webui.run_webui(cfg, warning, log)


if __name__ == "__main__":
    sys.exit(main())
