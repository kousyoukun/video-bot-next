from __future__ import annotations

import argparse
import asyncio

from vdl.config import load_settings
from vdl.core.logging import configure_logging
from vdl.node.runtime import NodeRuntime


def main() -> None:
    parser = argparse.ArgumentParser(prog="vdl", description="Distributed video downloader")
    parser.add_argument("--config", default=None, help="Path to config.toml")
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()

    configure_logging(args.log_level)
    settings = load_settings(args.config)
    runtime = NodeRuntime(settings)
    try:
        asyncio.run(runtime.run())
    except KeyboardInterrupt:  # pragma: no cover
        pass


if __name__ == "__main__":
    main()
