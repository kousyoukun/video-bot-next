from __future__ import annotations

import asyncio
import os
from typing import Any, Optional

from telethon import TelegramClient, events
from telethon.tl.functions.bots import SetBotCommandsRequest
from telethon.tl.types import BotCommand, BotCommandScopeDefault

from vdl.config import Settings
from vdl.core.logging import get_logger
from vdl.leader.handlers import CommandHandlers

BOT_COMMANDS = [
    ("start", "查看帮助"),
    ("dl", "提交下载链接"),
    ("status", "查看任务/批次进度"),
    ("cancel", "取消任务或批次"),
    ("history", "查看最近 30 天历史"),
    ("queue", "查看队列"),
    ("quality", "查看/设置清晰度"),
    ("cookies", "查看/配置 Cookies"),
    ("nodes", "查看节点"),
    ("stats", "查看统计"),
    ("leader", "查看 Leader 信息"),
]


class TelegramBot:
    """Leader-only Telethon client receiving updates (design doc 7.5)."""

    def __init__(self, config: Settings, handlers: CommandHandlers) -> None:
        self.config = config
        self.handlers = handlers
        self.client: Optional[TelegramClient] = None
        self.log = get_logger("vdl.bot")

    async def start(self) -> None:
        tg = self.config.telegram
        if not tg.api_id or not tg.api_hash or not tg.bot_token:
            raise RuntimeError("Telegram api_id/api_hash/bot_token 未配置")
        if not tg.owner_id:
            raise RuntimeError("telegram.owner_id 未配置，Bot 拒绝启动")
        os.makedirs(tg.session_dir, exist_ok=True)
        session_path = os.path.join(
            tg.session_dir, "bot_%s" % self.config.node.id
        )
        client = TelegramClient(
            session_path,
            tg.api_id,
            tg.api_hash,
            receive_updates=True,
            proxy=tg.proxy or None,
        )
        try:
            await asyncio.wait_for(client.start(bot_token=tg.bot_token), timeout=30)
        except Exception:
            try:
                await asyncio.wait_for(client.disconnect(), timeout=5)
            except Exception:
                pass
            raise
        self.client = client
        try:
            await asyncio.wait_for(
                client(
                    SetBotCommandsRequest(
                        scope=BotCommandScopeDefault(),
                        lang_code="",
                        commands=[
                            BotCommand(name, desc)
                            for name, desc in BOT_COMMANDS
                        ],
                    )
                ),
                timeout=15,
            )
        except Exception as exc:
            self.log.warning("bot_set_commands_failed", error=str(exc))
        self.handlers.send = self.send

        async def on_message(event: Any) -> None:
            try:
                await self.handlers.handle_message(event)
            except Exception as exc:  # pragma: no cover - handler safety
                self.log.exception("bot_handler_error", error=str(exc))

        async def on_callback(event: Any) -> None:
            try:
                await self.handlers.handle_callback(event)
            except Exception as exc:  # pragma: no cover
                self.log.warning("bot_callback_error", error=str(exc))

        client.add_event_handler(on_message, events.NewMessage())
        client.add_event_handler(on_callback, events.CallbackQuery())

        # Validate archive channel access early and warn if missing.
        try:
            target: Any = tg.channel_id.strip()
            if target.lstrip("-").isdigit():
                target = int(target)
            await asyncio.wait_for(client.get_entity(target), timeout=10)
        except Exception as exc:
            self.log.warning(
                "channel_entity_check_failed",
                channel_id=tg.channel_id,
                error=str(exc),
            )
        self.log.info("bot_started", node_id=self.config.node.id)

    async def send(self, chat_id: int, text: str) -> Any:
        if self.client is None:
            return None
        return await self.client.send_message(chat_id, text)

    async def stop(self) -> None:
        client = self.client
        self.client = None
        if client is not None:
            try:
                await asyncio.wait_for(client.disconnect(), timeout=10)
            except Exception:  # pragma: no cover
                pass
            self.log.info("bot_stopped")

    async def wait_until_disconnected(self) -> None:
        if self.client is not None:
            await self.client.run_until_disconnected()
