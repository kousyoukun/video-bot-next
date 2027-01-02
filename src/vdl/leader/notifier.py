from __future__ import annotations

from typing import Any, Dict, List, Optional, Protocol

from vdl.core.logging import get_logger

Actions = Optional[List[Dict[str, Any]]]


class Notifier(Protocol):
    async def send(
        self, chat_id: str, text: str, actions: Actions = None
    ) -> Optional[str]: ...

    async def edit(
        self,
        chat_id: str,
        message_id: str,
        text: str,
        actions: Actions = None,
    ) -> None: ...


def _telegram_chat_id(chat_id: str) -> Any:
    return int(chat_id) if str(chat_id).lstrip("-").isdigit() else chat_id


class TelegramNotifier:
    """Telegram notifier backed by a Telethon client."""

    def __init__(self, client: Any) -> None:
        self.client = client

    async def send(
        self, chat_id: str, text: str, actions: Actions = None
    ) -> Optional[str]:
        sent = await self.client.send_message(_telegram_chat_id(chat_id), text)
        sent_id = getattr(sent, "id", None)
        return str(sent_id) if sent_id is not None else None

    async def edit(
        self,
        chat_id: str,
        message_id: str,
        text: str,
        actions: Actions = None,
    ) -> None:
        await self.client.edit_message(
            _telegram_chat_id(chat_id), int(message_id), text
        )


class NotifierRouter:
    """Route task notifications to the notifier matching task.source."""

    def __init__(self) -> None:
        self._notifiers: Dict[str, Notifier] = {}
        self.log = get_logger("vdl.notifier")

    def register(self, source: str, notifier: Notifier) -> None:
        self._notifiers[source] = notifier

    def get(self, source: str) -> Optional[Notifier]:
        return self._notifiers.get(source or "telegram")

    async def send(
        self,
        source: str,
        chat_id: str,
        text: str,
        actions: Actions = None,
    ) -> Optional[str]:
        notifier = self.get(source)
        if notifier is None:
            self.log.warning("notifier_missing", source=source)
            return None
        return await notifier.send(chat_id, text, actions)

    async def edit(
        self,
        source: str,
        chat_id: str,
        message_id: str,
        text: str,
        actions: Actions = None,
    ) -> None:
        notifier = self.get(source)
        if notifier is None:
            self.log.warning("notifier_missing", source=source)
            return
        await notifier.edit(chat_id, message_id, text, actions)
