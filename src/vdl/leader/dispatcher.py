from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

from vdl.config import Settings
from vdl.core.cookies import (
    COOKIE_PLATFORM_NAMES,
    CookieStore,
    cookie_missing_message,
)
from vdl.core.keys import Keys
from vdl.core.logging import get_logger
from vdl.core.settings import SettingsStore
from vdl.core.task_store import TaskStore
from vdl.core.validation import validate_download_url


@dataclass
class SubmitResult:
    ok: bool
    message: str
    task_id: str = ""
    created: bool = False


class Dispatcher:
    """Leader-side task submission: validate URL/platform and enqueue batch."""

    def __init__(
        self,
        redis: Any,
        keys: Keys,
        store: TaskStore,
        settings_store: SettingsStore,
        cookie_store: CookieStore,
        config: Settings,
    ) -> None:
        self.redis = redis
        self.keys = keys
        self.store = store
        self.settings_store = settings_store
        self.cookie_store = cookie_store
        self.config = config
        self.log = get_logger("vdl.dispatcher")

    async def submit(
        self,
        url: str,
        chat_id: str,
        message_id: str,
        user_id: str,
        term: str = "",
        source: str = "telegram",
    ) -> SubmitResult:
        platform, error = validate_download_url(
            url, tuple(self.config.platforms.supported)
        )
        if error or not platform:
            return SubmitResult(ok=False, message=error or "不支持的链接")

        existing = await self.store.find_active_by_url(url.strip())
        if existing is not None:
            return SubmitResult(
                ok=True,
                message="该链接已有进行中的任务 %s" % existing.id,
                task_id=existing.id,
            )

        quality = await self.settings_store.get_quality()
        task_id = await self.store.create_batch(
            url=url.strip(),
            platform=platform,
            chat_id=chat_id,
            message_id=message_id,
            channel_id=self.config.telegram.channel_id,
            user_id=user_id,
            quality_requested=quality,
            term=term,
            source=source,
        )
        await self.store.bump_stats("tasks_total")
        self.log.info(
            "task_submitted",
            task_id=task_id,
            platform=platform,
            quality=quality,
        )
        message = "已受理任务 %s（解析中）" % task_id
        if platform in COOKIE_PLATFORM_NAMES:
            cookie_status = await self.cookie_store.status(platform)
            if not cookie_status.get("configured"):
                message += "\n提示：" + cookie_missing_message(platform)
        return SubmitResult(
            ok=True,
            message=message,
            task_id=task_id,
            created=True,
        )
