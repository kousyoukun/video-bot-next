from __future__ import annotations

import asyncio
import json
import threading
import time
from typing import Any, Dict, Optional

from vdl.config import Settings
from vdl.core.logging import get_logger
from vdl.leader.feishu.handlers import FeishuHandlers


class FeishuBot:
    """Leader-only Feishu bot over a WebSocket long connection."""

    def __init__(self, config: Settings, handlers: FeishuHandlers) -> None:
        self.config = config
        self.handlers = handlers
        self.log = get_logger("vdl.feishu")
        self._thread: Optional[threading.Thread] = None
        self._ws_client: Any = None
        self._ws_loop: Optional[asyncio.AbstractEventLoop] = None
        self._leader_loop: Optional[asyncio.AbstractEventLoop] = None
        self._stop = threading.Event()
        self._seen_messages: Dict[str, float] = {}

    @property
    def is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, loop: asyncio.AbstractEventLoop) -> None:
        cfg = self.config.feishu
        if not cfg.app_id or not cfg.app_secret:
            raise RuntimeError("Feishu app_id/app_secret 未配置")
        if not cfg.admin_open_id:
            raise RuntimeError("feishu.admin_open_id 未配置，飞书 Bot 拒绝启动")
        if self.is_alive:
            return
        self._leader_loop = loop
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run_ws, name="feishu-ws", daemon=True
        )
        self._thread.start()
        self.log.info("feishu_bot_started", node_id=self.config.node.id)

    def _run_ws(self) -> None:
        loop: Optional[asyncio.AbstractEventLoop] = None
        try:
            import lark_oapi as lark
            import lark_oapi.ws.client as ws_module

            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            ws_module.loop = loop
            self._ws_loop = loop
            if self._stop.is_set():
                return
            event_handler = (
                lark.EventDispatcherHandler.builder("", "")
                .register_p2_im_message_receive_v1(self._on_message)
                .register_p2_card_action_trigger(self._on_card_action)
                .build()
            )
            ws_client = lark.ws.Client(
                self.config.feishu.app_id,
                self.config.feishu.app_secret,
                event_handler=event_handler,
                log_level=lark.LogLevel.WARNING,
                auto_reconnect=True,
            )
            self._ws_client = ws_client
            ws_client.start()
        except Exception as exc:
            if not self._stop.is_set():
                self.log.error("feishu_ws_exited", error=str(exc))
        finally:
            self._ws_client = None
            self._ws_loop = None
            if loop is not None:
                try:
                    loop.close()
                except Exception:
                    pass

    def stop(self) -> None:
        self._stop.set()
        loop = self._ws_loop
        client = self._ws_client
        if loop is not None and client is not None:
            try:
                disconnect = getattr(client, "_disconnect", None)
                if disconnect is not None:
                    future = asyncio.run_coroutine_threadsafe(disconnect(), loop)
                    future.result(timeout=3)
            except Exception:
                pass
        if loop is not None:
            try:
                loop.call_soon_threadsafe(loop.stop)
            except Exception:
                pass
        thread = self._thread
        self._thread = None
        if thread is not None:
            thread.join(timeout=5)
        self.log.info("feishu_bot_stopped")

    def _dedup(self, message_id: str) -> bool:
        if not message_id:
            return False
        now = time.monotonic()
        if len(self._seen_messages) > 1000:
            cutoff = now - 3600
            self._seen_messages = {
                key: ts for key, ts in self._seen_messages.items() if ts >= cutoff
            }
        if message_id in self._seen_messages:
            return True
        self._seen_messages[message_id] = now
        return False

    def _submit_coro(self, coro: Any) -> None:
        loop = self._leader_loop
        if loop is None or loop.is_closed():
            coro.close()
            self.log.warning("feishu_dispatch_skipped", reason="leader loop missing")
            return
        try:
            asyncio.run_coroutine_threadsafe(coro, loop)
        except Exception as exc:
            coro.close()
            self.log.warning("feishu_dispatch_failed", error=str(exc))

    def _on_message(self, data: Any) -> None:
        try:
            event = getattr(data, "event", None)
            message = getattr(event, "message", None) if event else None
            if message is None:
                return
            message_id = str(getattr(message, "message_id", "") or "")
            if self._dedup(message_id):
                return
            if getattr(message, "message_type", "") != "text":
                return
            sender = getattr(event, "sender", None)
            sender_id = getattr(sender, "sender_id", None) if sender else None
            open_id = str(getattr(sender_id, "open_id", "") or "")
            chat_id = str(getattr(message, "chat_id", "") or "")
            chat_type = str(getattr(message, "chat_type", "") or "")
            text = self._extract_text(getattr(message, "content", "") or "")
            self._submit_coro(
                self.handlers.handle_message(
                    open_id=open_id,
                    chat_id=chat_id,
                    chat_type=chat_type,
                    text=text,
                    message_id=message_id,
                )
            )
        except Exception as exc:
            self.log.exception("feishu_message_event_error", error=str(exc))

    @staticmethod
    def _extract_text(content: Any) -> str:
        try:
            payload = json.loads(content) if isinstance(content, str) else content
        except (TypeError, ValueError):
            return ""
        if isinstance(payload, dict):
            return str(payload.get("text") or "")
        return ""

    def _on_card_action(self, data: Any) -> Any:
        from lark_oapi.event.callback.model.p2_card_action_trigger import (
            P2CardActionTriggerResponse,
        )

        try:
            event = getattr(data, "event", None)
            operator = getattr(event, "operator", None) if event else None
            action = getattr(event, "action", None) if event else None
            open_id = str(getattr(operator, "open_id", "") or "")
            raw_value = getattr(action, "value", None)
            value = raw_value if isinstance(raw_value, dict) else {}
            loop = self._leader_loop
            if loop is None or loop.is_closed():
                return P2CardActionTriggerResponse(
                    {"toast": {"type": "error", "content": "服务暂不可用"}}
                )
            future = asyncio.run_coroutine_threadsafe(
                self.handlers.handle_card_action(open_id, value), loop
            )
            try:
                result = future.result(timeout=2.0)
            except Exception:
                result = {"toast": {"type": "error", "content": "处理失败"}}
            return P2CardActionTriggerResponse(result or {})
        except Exception as exc:
            self.log.exception("feishu_card_action_error", error=str(exc))
            return P2CardActionTriggerResponse(
                {"toast": {"type": "error", "content": "处理失败"}}
            )
