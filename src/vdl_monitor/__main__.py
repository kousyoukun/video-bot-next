from __future__ import annotations

import argparse
import logging

import uvicorn

from vdl_monitor.app import create_app
from vdl_monitor.config import load_monitor_settings


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="vdl-monitor", description="VDL 独立只读 Web 监控服务"
    )
    parser.add_argument("--config", default=None, help="Path to config.toml")
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()

    logging.basicConfig(
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        level=getattr(logging, str(args.log_level).upper(), logging.INFO),
    )
    settings = load_monitor_settings(args.config)
    app = create_app(settings)
    logging.getLogger("vdl_monitor").info(
        "monitor_starting host=%s port=%s key_prefix=%s token=%s",
        settings.monitor.host,
        settings.monitor.port,
        settings.redis.key_prefix,
        "configured" if settings.monitor.token else "not_configured",
    )
    uvicorn.run(
        app,
        host=settings.monitor.host,
        port=settings.monitor.port,
        log_level=str(args.log_level).lower(),
    )


if __name__ == "__main__":
    main()
