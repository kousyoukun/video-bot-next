from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from vdl.config import Settings
from vdl.core.history import HistoryStore
from vdl.core.logging import get_logger
from vdl.core.models import TaskKind
from vdl.core.task_store import TaskStore
from vdl.leader.dispatcher import Dispatcher
from vdl.leader.formatting import (
    format_batch_status,
    format_history_page,
    format_queue_list,
)
from vdl.leader.notifier import NotifierRouter
from vdl.leader.progress import format_task_text

URL_RE = re.compile(r"https?://[^\s<>\"']+")
MENTION_RE = re.compile(r"@_user_\d+")

FEISHU_HELP_TEXT = (
    "可用命令:\n"
    "/dl <url> 提交下载（也可直接发送链接）\n"
    "/status <task_id> 查看任务/批次进度\n"
    "/cancel <task_id> 取消任务或批次\n"
    "/history [页码] 查看最近 30 天历史\n"
    "/queue 查看队列"
)


class FeishuHandlers:
    """Admin-only command handlers for the Feishu bot."""

    def __init__(
        self,
        store: TaskStore,
        history: HistoryStore,
        dispatcher: Dispatcher,
        router: NotifierRouter,
        config: Settings,
        elector: Any = None,
    ) -> None:
        self.store = store
        self.history = history
        self.dispatcher = dispatcher
        self.router = router
        self.config = config
        self.elector = elector
        self.admin_open_id = config.feishu.admin_open_id
        self.log = get_logger("vdl.feishu.handlers")

    def _is_admin(self, open_id: str) -> bool:
        return bool(self.admin_open_id) and open_id == self.admin_open_id

    async def _reply(
        self,
        open_id: str,
        text: str,
        actions: Optional[List[Dict[str, Any]]] = None,
    ) -> Optional[str]:
        return await self.router.send("feishu", open_id, text, actions)

    async def handle_message(
        self,
        open_id: str,
        chat_id: str,
        chat_type: str,
        text: str,
        message_id: str = "",
    ) -> None:
        if chat_type != "p2p" or not self._is_admin(open_id):
            return
        try:
            await self._dispatch_message(open_id, text)
        except Exception as exc:
            self.log.exception("feishu_message_handler_error", error=str(exc))
            detail = " ".join(str(exc).split())[:200] or exc.__class__.__name__
            try:
                await self._reply(open_id, "处理失败: %s，请稍后重试" % detail)
            except Exception:
                pass

    async def handle_card_action(
        self, open_id: str, value: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        if not self._is_admin(open_id):
            return {"toast": {"type": "warning", "content": "无权限"}}
        action = str((value or {}).get("action") or "")
        if action != "cancel":
            return None
        task_id = str((value or {}).get("task_id") or "").strip()
        if not task_id:
            return {"toast": {"type": "error", "content": "缺少任务 ID"}}
        try:
            task = await self.store.request_cancel(task_id)
        except Exception as exc:
            self.log.warning("feishu_cancel_failed", task_id=task_id, error=str(exc))
            return {"toast": {"type": "error", "content": "取消失败，请稍后重试"}}
        if task is None:
            return {"toast": {"type": "warning", "content": "任务不存在或已过期"}}
        return {"toast": {"type": "info", "content": "已请求取消 %s" % task.id}}

    async def _dispatch_message(self, open_id: str, text: str) -> None:
        clean = MENTION_RE.sub("", text or "").strip()
        if clean.startswith("/"):
            await self._handle_command(open_id, clean)
            return
        match = URL_RE.search(clean)
        if match:
            await self._submit(open_id, match.group(0))
        else:
            await self._reply(open_id, FEISHU_HELP_TEXT)

    async def _handle_command(self, open_id: str, text: str) -> None:
        parts = text.split()
        cmd = parts[0].split("@")[0].lower()
        args = parts[1:]

        if cmd in ("/start", "/help"):
            await self._reply(open_id, FEISHU_HELP_TEXT)
        elif cmd == "/dl":
            if not args:
                await self._reply(open_id, "用法: /dl <url>")
                return
            await self._submit(open_id, args[0])
        elif cmd == "/status":
            await self._cmd_status(open_id, args)
        elif cmd == "/cancel":
            await self._cmd_cancel(open_id, args)
        elif cmd == "/history":
            await self._cmd_history(open_id, args)
        elif cmd == "/queue":
            await self._cmd_queue(open_id)
        else:
            await self._reply(open_id, "未知命令。\n" + FEISHU_HELP_TEXT)

    async def _submit(self, open_id: str, url: str) -> None:
        result = await self.dispatcher.submit(
            url=url,
            chat_id=open_id,
            message_id="",
            user_id=open_id,
            term=str(self.elector.term) if self.elector is not None else "",
            source="feishu",
        )
        actions = (
            [{"action": "cancel", "task_id": result.task_id}]
            if result.created and result.task_id
            else None
        )
        sent_id = await self._reply(open_id, result.message, actions=actions)
        if result.created and result.task_id and sent_id:
            await self.store.set_fields(result.task_id, message_id=sent_id)

    async def _cmd_status(self, open_id: str, args: List[str]) -> None:
        if not args:
            await self._reply(open_id, "用法: /status <task_id>")
            return
        task = await self.store.get_task(args[0].strip())
        if task is None:
            await self._reply(open_id, "任务不存在或已过期")
            return
        if task.kind == TaskKind.BATCH.value:
            children = await self.store.get_tasks(
                await self.store.batch_children(task.id)
            )
            await self._reply(open_id, format_batch_status(task, children))
        else:
            await self._reply(open_id, format_task_text(task, task.progress or {}))

    async def _cmd_cancel(self, open_id: str, args: List[str]) -> None:
        if not args:
            await self._reply(open_id, "用法: /cancel <task_id>")
            return
        task = await self.store.request_cancel(args[0].strip())
        if task is None:
            await self._reply(open_id, "任务不存在或已过期")
        else:
            await self._reply(open_id, "已请求取消 %s" % task.id)

    async def _cmd_history(self, open_id: str, args: List[str]) -> None:
        page = 0
        if args:
            try:
                page = max(0, int(args[0]))
            except ValueError:
                page = 0
        tasks, total = await self.history.list_page(page)
        await self._reply(open_id, format_history_page(tasks, total, page))

    async def _cmd_queue(self, open_id: str) -> None:
        tasks = await self.store.list_queue()
        await self._reply(open_id, format_queue_list(tasks))
