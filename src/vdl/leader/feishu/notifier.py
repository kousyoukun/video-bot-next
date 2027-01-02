from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional

from vdl.leader.feishu.api import FeishuApi
from vdl.leader.feishu.cards import build_card


class FeishuNotifier:
    """Feishu notifier backed by interactive cards."""

    def __init__(self, api: FeishuApi) -> None:
        self.api = api

    async def send(
        self,
        chat_id: str,
        text: str,
        actions: Optional[List[Dict[str, Any]]] = None,
    ) -> Optional[str]:
        card = build_card(text, actions)
        return await asyncio.to_thread(self.api.send_card, chat_id, card)

    async def edit(
        self,
        chat_id: str,
        message_id: str,
        text: str,
        actions: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        card = build_card(text, actions)
        await asyncio.to_thread(self.api.patch_card, message_id, card)
