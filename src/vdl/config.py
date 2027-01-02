from __future__ import annotations

import os
import socket
from typing import List, Optional

from pydantic import BaseModel, Field

try:  # Python 3.11+
    import tomllib
except ImportError:  # pragma: no cover - Python 3.10
    import tomli as tomllib  # type: ignore


def parse_size(value: str) -> int:
    """Parse sizes like '512K', '2G', '1048576' into bytes (binary units)."""
    text = str(value).strip().upper()
    if not text:
        raise ValueError("empty size value")
    units = {"K": 1024, "M": 1024 ** 2, "G": 1024 ** 3, "B": 1}
    if text[-1] in units:
        number, unit = text[:-1], units[text[-1]]
    else:
        number, unit = text, 1
    try:
        result = int(float(number) * unit)
    except ValueError as exc:
        raise ValueError("invalid size value: %s" % value) from exc
    if result <= 0:
        raise ValueError("size must be positive: %s" % value)
    return result


class NodeConfig(BaseModel):
    id: str = ""
    concurrency: int = 2
    download_dir: str = "/data/downloads"
    heartbeat_interval: int = 5
    lease_ttl: int = 60


class RedisConfig(BaseModel):
    url: str = "redis://localhost:6379/0"
    key_prefix: str = "vdl:"
    password: str = ""
    socket_connect_timeout: float = 2.0
    socket_timeout: float = 5.0
    health_check_interval: int = 15
    max_connections: int = 64
    retry_attempts: int = 2


class LeaderConfig(BaseModel):
    lease_ttl: int = 30
    renew_interval: int = 5
    renew_retry_interval: float = 1.0
    grace_margin: int = 5
    reap_interval: int = 10


class TelegramConfig(BaseModel):
    session_dir: str = "/data/sessions"
    owner_id: int = 0
    channel_id: str = ""
    proxy: str = ""
    api_id: int = 0
    api_hash: str = ""
    bot_token: str = ""


class FeishuConfig(BaseModel):
    enabled: bool = False
    admin_open_id: str = ""
    app_id: str = ""
    app_secret: str = ""


class PlatformsConfig(BaseModel):
    # 可选白名单；留空表示允许 yt-dlp 支持的所有平台
    supported: List[str] = Field(default_factory=list)
    max_playlist_items: int = 50


class DownloadConfig(BaseModel):
    quality: str = "max"
    max_filesize: str = "2G"
    max_downgrade_attempts: int = 3
    proxy: str = ""
    pot_provider_url: str = ""


class CookiesConfig(BaseModel):
    max_size: str = "512K"


class HistoryConfig(BaseModel):
    retention_days: int = 30


class UploadConfig(BaseModel):
    max_size: str = "2G"


class Settings(BaseModel):
    node: NodeConfig = Field(default_factory=NodeConfig)
    redis: RedisConfig = Field(default_factory=RedisConfig)
    leader: LeaderConfig = Field(default_factory=LeaderConfig)
    telegram: TelegramConfig = Field(default_factory=TelegramConfig)
    feishu: FeishuConfig = Field(default_factory=FeishuConfig)
    platforms: PlatformsConfig = Field(default_factory=PlatformsConfig)
    download: DownloadConfig = Field(default_factory=DownloadConfig)
    cookies: CookiesConfig = Field(default_factory=CookiesConfig)
    history: HistoryConfig = Field(default_factory=HistoryConfig)
    upload: UploadConfig = Field(default_factory=UploadConfig)

    @property
    def max_filesize_bytes(self) -> int:
        return parse_size(self.download.max_filesize)

    @property
    def cookies_max_size_bytes(self) -> int:
        return parse_size(self.cookies.max_size)

    @property
    def upload_max_size_bytes(self) -> int:
        return parse_size(self.upload.max_size)


def load_settings(path: Optional[str] = None) -> Settings:
    """Load TOML config and apply environment variable overrides."""
    config_path = path or os.environ.get("VDL_CONFIG")
    raw = {}
    if config_path and os.path.exists(config_path):
        with open(config_path, "rb") as fh:
            raw = tomllib.load(fh)
    settings = Settings(**raw)

    if not settings.node.id:
        settings.node.id = socket.gethostname()

    if os.environ.get("VDL_REDIS_URL"):
        settings.redis.url = os.environ["VDL_REDIS_URL"]
    if os.environ.get("VDL_REDIS_PASSWORD"):
        settings.redis.password = os.environ["VDL_REDIS_PASSWORD"]
    if os.environ.get("VDL_TELEGRAM_API_ID"):
        settings.telegram.api_id = int(os.environ["VDL_TELEGRAM_API_ID"])
    if os.environ.get("VDL_TELEGRAM_API_HASH"):
        settings.telegram.api_hash = os.environ["VDL_TELEGRAM_API_HASH"]
    if os.environ.get("VDL_TELEGRAM_BOT_TOKEN"):
        settings.telegram.bot_token = os.environ["VDL_TELEGRAM_BOT_TOKEN"]
    if os.environ.get("VDL_TELEGRAM_OWNER_ID"):
        settings.telegram.owner_id = int(os.environ["VDL_TELEGRAM_OWNER_ID"])
    if os.environ.get("VDL_FEISHU_ENABLED"):
        settings.feishu.enabled = os.environ["VDL_FEISHU_ENABLED"].strip().lower() in (
            "1",
            "true",
            "yes",
            "on",
        )
    if os.environ.get("VDL_FEISHU_APP_ID"):
        settings.feishu.app_id = os.environ["VDL_FEISHU_APP_ID"]
    if os.environ.get("VDL_FEISHU_APP_SECRET"):
        settings.feishu.app_secret = os.environ["VDL_FEISHU_APP_SECRET"]
    if os.environ.get("VDL_FEISHU_ADMIN_OPEN_ID"):
        settings.feishu.admin_open_id = os.environ["VDL_FEISHU_ADMIN_OPEN_ID"]
    return settings
