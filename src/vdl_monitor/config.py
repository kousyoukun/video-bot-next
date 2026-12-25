from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Dict, Optional

try:  # Python 3.11+
    import tomllib
except ImportError:  # pragma: no cover - Python 3.10
    import tomli as tomllib  # type: ignore


@dataclass
class MonitorRedisConfig:
    url: str = "redis://localhost:6379/0"
    key_prefix: str = "vdl:"
    password: str = ""


@dataclass
class MonitorConfig:
    host: str = "0.0.0.0"
    port: int = 8080
    refresh_interval: int = 2
    token: str = ""


@dataclass
class MonitorSettings:
    redis: MonitorRedisConfig
    monitor: MonitorConfig


def _load_toml(path: Optional[str]) -> Dict[str, Any]:
    if not path or not os.path.exists(path):
        return {}
    with open(path, "rb") as fh:
        data = tomllib.load(fh)
    return data if isinstance(data, dict) else {}


def load_monitor_settings(path: Optional[str] = None) -> MonitorSettings:
    """加载监控子应用配置，复用主配置中的 [redis] 与 [monitor]。"""
    config_path = path or os.environ.get("VDL_CONFIG")
    raw = _load_toml(config_path)
    redis_raw = raw.get("redis") or {}
    monitor_raw = raw.get("monitor") or {}
    if not isinstance(redis_raw, dict):
        redis_raw = {}
    if not isinstance(monitor_raw, dict):
        monitor_raw = {}

    redis_cfg = MonitorRedisConfig(
        url=str(redis_raw.get("url") or "redis://localhost:6379/0"),
        key_prefix=str(redis_raw.get("key_prefix") or "vdl:"),
        password=str(redis_raw.get("password") or ""),
    )
    monitor_cfg = MonitorConfig(
        host=str(monitor_raw.get("host") or "0.0.0.0"),
        port=int(monitor_raw.get("port") or 8080),
        refresh_interval=int(monitor_raw.get("refresh_interval") or 2),
        token=str(monitor_raw.get("token") or ""),
    )

    if os.environ.get("VDL_REDIS_URL"):
        redis_cfg.url = os.environ["VDL_REDIS_URL"]
    if os.environ.get("VDL_REDIS_PASSWORD"):
        redis_cfg.password = os.environ["VDL_REDIS_PASSWORD"]
    if os.environ.get("VDL_MONITOR_HOST"):
        monitor_cfg.host = os.environ["VDL_MONITOR_HOST"]
    if os.environ.get("VDL_MONITOR_PORT"):
        monitor_cfg.port = int(os.environ["VDL_MONITOR_PORT"])
    if "VDL_MONITOR_TOKEN" in os.environ:
        monitor_cfg.token = os.environ["VDL_MONITOR_TOKEN"]

    if monitor_cfg.port <= 0 or monitor_cfg.port > 65535:
        raise ValueError("monitor.port must be between 1 and 65535")
    if monitor_cfg.refresh_interval <= 0:
        monitor_cfg.refresh_interval = 2
    monitor_cfg.token = monitor_cfg.token.strip()
    return MonitorSettings(redis=redis_cfg, monitor=monitor_cfg)
