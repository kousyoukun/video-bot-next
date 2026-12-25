from __future__ import annotations

import asyncio
import os
import threading
from dataclasses import dataclass
from typing import Any, Optional

from telethon import TelegramClient
from telethon.tl.types import DocumentAttributeVideo

from vdl.core.logging import get_logger


def build_video_attributes(
    width: Any, height: Any, duration: Any = None
) -> Optional[list]:
    """Build explicit video attributes so Telegram does not fall back to 1x1.

    Telethon auto-detection relies on optional hachoir; when it is missing it
    sends DocumentAttributeVideo(duration=0, w=1, h=1), which renders as a
    square preview with 00:00 duration.
    """
    try:
        w = int(width or 0)
        h = int(height or 0)
    except (TypeError, ValueError):
        return None
    if w <= 0 or h <= 0:
        return None
    try:
        dur = int(round(float(duration or 0)))
    except (TypeError, ValueError):
        dur = 0
    if dur < 0:
        dur = 0
    return [
        DocumentAttributeVideo(
            duration=dur,
            w=w,
            h=h,
            supports_streaming=True,
        )
    ]


@dataclass
class UploadResult:
    message_id: int
    document_id: str = ""


class UploadCancelled(Exception):
    pass


class TelethonUploader:
    """Per-node upload client (receive_updates=False), design doc 7.3/7.5."""

    def __init__(
        self,
        session_dir: str,
        node_id: str,
        api_id: int,
        api_hash: str,
        bot_token: str,
        channel_id: str,
        proxy: str = "",
    ) -> None:
        self.session_dir = session_dir
        self.node_id = node_id
        self.api_id = api_id
        self.api_hash = api_hash
        self.bot_token = bot_token
        self.channel_id = channel_id
        self.proxy = proxy or None
        self._client: Optional[TelegramClient] = None
        self._entity: Any = None
        self._lock = asyncio.Lock()
        self.log = get_logger("vdl.uploader")

    async def _get_client(self) -> TelegramClient:
        async with self._lock:
            if self._client is None or not self._client.is_connected():
                os.makedirs(self.session_dir, exist_ok=True)
                session_path = os.path.join(
                    self.session_dir, "upload_%s" % self.node_id
                )
                client = TelegramClient(
                    session_path,
                    self.api_id,
                    self.api_hash,
                    receive_updates=False,
                    proxy=self.proxy,
                )
                await client.start(bot_token=self.bot_token)
                self._client = client
                self._entity = None
                self.log.info("upload_client_connected", node_id=self.node_id)
            return self._client

    async def _get_entity(self) -> Any:
        if self._entity is not None:
            return self._entity
        client = await self._get_client()
        raw = (self.channel_id or "").strip()
        target: Any = raw
        if raw.lstrip("-").isdigit():
            target = int(raw)
        self._entity = await client.get_entity(target)
        return self._entity

    async def upload(
        self,
        path: str,
        caption: str = "",
        progress_cb: Optional[Any] = None,
        cancel_event: Optional[threading.Event] = None,
        width: Any = None,
        height: Any = None,
        duration: Any = None,
    ) -> UploadResult:
        client = await self._get_client()
        entity = await self._get_entity()

        async def _progress(sent: int, total: int) -> None:
            if cancel_event is not None and cancel_event.is_set():
                raise UploadCancelled("cancel requested")
            if progress_cb:
                await progress_cb(sent, total)

        attributes = build_video_attributes(width, height, duration)
        message = await client.send_file(
            entity,
            path,
            caption=caption[:1024] if caption else None,
            supports_streaming=True,
            attributes=attributes,
            progress_callback=_progress,
        )
        document_id = ""
        try:
            media = getattr(message, "media", None)
            document = getattr(media, "document", None)
            if document is not None:
                document_id = str(getattr(document, "id", ""))
        except Exception:  # pragma: no cover - defensive
            document_id = ""
        return UploadResult(message_id=int(message.id), document_id=document_id)

    async def close(self) -> None:
        async with self._lock:
            if self._client is not None:
                try:
                    await self._client.disconnect()
                except Exception:  # pragma: no cover
                    pass
                self._client = None
                self._entity = None
