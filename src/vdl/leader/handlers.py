from __future__ import annotations

import asyncio
import os
import re
import tempfile
import time
from typing import Any, Dict, Optional, Tuple

from vdl.config import Settings
from vdl.core.cookies import (
    CookieStore,
    CookieValidationError,
    cookie_invalid_message,
    cookie_missing_message,
)
from vdl.core.history import HistoryStore
from vdl.core.logging import get_logger
from vdl.core.models import TaskKind, TaskRecord, TaskStatus
from vdl.core.settings import SettingsStore
from vdl.core.task_store import TaskStore
from vdl.core.validation import (
    QUALITY_PRESETS,
    normalize_cookie_content,
    normalize_platform_name,
    parse_quality,
)
from vdl.leader.dispatcher import Dispatcher
from vdl.leader.progress import format_task_text
from vdl.node.election import LeaderElector
from vdl.node.heartbeat import NodeRegistry
from vdl.worker import downloader

URL_RE = re.compile(r"https?://[^\s<>\"']+")

HELP_TEXT = (
    "可用命令:\n"
    "/dl <url> 提交下载（也可直接发送链接）\n"
    "/status <task_id> 查看任务/批次进度\n"
    "/cancel <task_id> 取消任务或批次\n"
    "/history [页码] 查看最近 30 天历史\n"
    "/queue 查看队列\n"
    "/quality 查看清晰度设置\n"
    "/quality set <max|2160p|1440p|1080p|720p|480p|360p> 设置清晰度上限\n"
    "/cookies 查看 Cookies 状态\n"
    "/cookies set <平台> 配置 Cookies（如 youtube / x / bilibili.com，其他平台用域名）\n"
    "/cookies del <平台> 删除 Cookies\n"
    "/cookies test <平台> [url] 探测 Cookies 是否可用（非 youtube/x 需提供 url）\n"
    "/nodes 查看节点\n"
    "/stats 查看统计\n"
    "/leader 查看 Leader 信息"
)


class CommandHandlers:
    """Owner-only command handlers for the Leader bot (design doc 7)."""

    def __init__(
        self,
        store: TaskStore,
        cookie_store: CookieStore,
        settings_store: SettingsStore,
        history: HistoryStore,
        registry: NodeRegistry,
        dispatcher: Dispatcher,
        elector: LeaderElector,
        config: Settings,
    ) -> None:
        self.store = store
        self.cookie_store = cookie_store
        self.settings_store = settings_store
        self.history = history
        self.registry = registry
        self.dispatcher = dispatcher
        self.elector = elector
        self.config = config
        self.owner_id = config.telegram.owner_id
        self.log = get_logger("vdl.handlers")
        self.send: Any = None
        self._pending_cookie: Dict[int, Tuple[str, float]] = {}

    # ---------- entry points ----------
    async def handle_message(self, event: Any) -> None:
        sender_id = int(getattr(event, "sender_id", 0) or 0)
        if not self._is_owner_private(event, sender_id):
            return
        chat_id = int(getattr(event, "chat_id", 0) or 0) or sender_id
        try:
            await self._dispatch_message(event, sender_id, chat_id)
        except Exception as exc:  # pragma: no cover - handler safety
            self.log.exception("message_handler_error", error=str(exc))
            await self._notify_error(chat_id, exc)

    async def _dispatch_message(
        self, event: Any, sender_id: int, chat_id: int
    ) -> None:
        text = (getattr(event, "raw_text", None) or "").strip()

        pending = self._pending_cookie.get(sender_id)
        if pending and not text.startswith("/"):
            platform, expires = pending
            if time.time() > expires:
                self._pending_cookie.pop(sender_id, None)
                await self._reply(chat_id, "Cookies 配置会话已超时，请重新发送 /cookies set")
                return
            await self._save_cookie(event, chat_id, platform)
            return

        if text.startswith("/"):
            await self._handle_command(event, chat_id, sender_id, text)
            return

        match = URL_RE.search(text)
        if match:
            await self._submit(chat_id, sender_id, match.group(0))
        else:
            await self._reply(chat_id, HELP_TEXT)

    async def handle_callback(self, event: Any) -> None:
        sender_id = int(getattr(event, "sender_id", 0) or 0)
        if sender_id != self.owner_id:
            return
        chat_id = int(getattr(event, "chat_id", 0) or 0) or sender_id
        try:
            try:
                data = event.data.decode() if isinstance(event.data, bytes) else str(event.data)
            except Exception:
                data = ""
            if data.startswith("cancel:"):
                task_id = data.split(":", 1)[1]
                await self.store.request_cancel(task_id)
                await self._answer(event, "已请求取消 %s" % task_id)
        except Exception as exc:  # pragma: no cover - handler safety
            self.log.exception("callback_handler_error", error=str(exc))
            await self._answer(event, "处理失败")
            await self._notify_error(chat_id, exc)

    async def _notify_error(self, chat_id: int, exc: Exception) -> None:
        if not chat_id:
            return
        detail = " ".join(str(exc).split())[:200] or exc.__class__.__name__
        try:
            await self._reply(chat_id, "处理失败: %s，请稍后重试" % detail)
        except Exception:  # pragma: no cover - avoid cascading failure
            self.log.warning("error_notify_failed", chat_id=chat_id)

    def _is_owner_private(self, event: Any, sender_id: int) -> bool:
        if not self.owner_id or sender_id != self.owner_id:
            return False
        is_private = getattr(event, "is_private", None)
        if is_private is not None:
            return bool(is_private)
        return int(getattr(event, "chat_id", 0) or 0) == sender_id

    async def _reply(self, chat_id: int, text: str) -> Any:
        if self.send is None:
            self.log.warning("bot_sender_missing")
            return None
        return await self.send(chat_id, text[:4000])

    async def _answer(self, event: Any, text: str) -> None:
        try:
            await event.answer(text)
        except Exception:
            pass

    # ---------- commands ----------
    async def _handle_command(
        self, event: Any, chat_id: int, sender_id: int, text: str
    ) -> None:
        parts = text.split()
        cmd = parts[0].split("@")[0].lower()
        args = parts[1:]

        if cmd in ("/start", "/help"):
            await self._reply(chat_id, HELP_TEXT)
        elif cmd == "/dl":
            if not args:
                await self._reply(chat_id, "用法: /dl <url>")
                return
            await self._submit(chat_id, sender_id, args[0])
        elif cmd == "/status":
            await self._cmd_status(chat_id, args)
        elif cmd == "/cancel":
            await self._cmd_cancel(chat_id, args)
        elif cmd == "/history":
            await self._cmd_history(chat_id, args)
        elif cmd == "/queue":
            await self._cmd_queue(chat_id)
        elif cmd == "/quality":
            await self._cmd_quality(chat_id, sender_id, args)
        elif cmd == "/cookies":
            await self._cmd_cookies(event, chat_id, sender_id, args)
        elif cmd == "/nodes":
            await self._cmd_nodes(chat_id)
        elif cmd == "/stats":
            await self._cmd_stats(chat_id)
        elif cmd == "/leader":
            await self._cmd_leader(chat_id)
        else:
            await self._reply(chat_id, "未知命令。\n" + HELP_TEXT)

    async def _submit(
        self, chat_id: int, sender_id: int, url: str
    ) -> None:
        result = await self.dispatcher.submit(
            url=url,
            chat_id=str(chat_id),
            message_id="",
            user_id=str(sender_id),
            term=str(self.elector.term),
        )
        sent = await self._reply(chat_id, result.message)
        # Progress updates must edit a bot-owned message, never the user's message.
        if result.created and result.task_id and sent is not None:
            sent_id = getattr(sent, "id", None)
            if sent_id is not None:
                await self.store.set_fields(result.task_id, message_id=str(sent_id))

    async def _cmd_status(self, chat_id: int, args) -> None:
        if not args:
            await self._reply(chat_id, "用法: /status <task_id>")
            return
        task = await self.store.get_task(args[0].strip())
        if task is None:
            await self._reply(chat_id, "任务不存在或已过期")
            return
        if task.kind == TaskKind.BATCH.value:
            children = await self.store.get_tasks(await self.store.batch_children(task.id))
            done = sum(1 for c in children if c.status == TaskStatus.COMPLETED.value)
            failed = sum(1 for c in children if c.status == TaskStatus.FAILED.value)
            lines = [
                "[%s] 批次状态: %s" % (task.id, task.status),
                "完成 %d / %d，失败 %d" % (done, len(children), failed),
            ]
            for child in sorted(children, key=lambda c: c.index):
                lines.append(
                    "%d. %s %s %s"
                    % (
                        child.index,
                        child.id,
                        child.status,
                        (child.meta or {}).get("title", ""),
                    )
                )
            await self._reply(chat_id, "\n".join(lines))
        else:
            await self._reply(chat_id, format_task_text(task, task.progress or {}))

    async def _cmd_cancel(self, chat_id: int, args) -> None:
        if not args:
            await self._reply(chat_id, "用法: /cancel <task_id>")
            return
        task = await self.store.request_cancel(args[0].strip())
        if task is None:
            await self._reply(chat_id, "任务不存在或已过期")
        else:
            await self._reply(chat_id, "已请求取消 %s" % task.id)

    async def _cmd_history(self, chat_id: int, args) -> None:
        page = 0
        if args:
            try:
                page = max(0, int(args[0]))
            except ValueError:
                page = 0
        tasks, total = await self.history.list_page(page)
        if not tasks:
            await self._reply(chat_id, "暂无历史记录")
            return
        lines = ["历史记录（第 %d 页，共 %d 条）" % (page + 1, total)]
        for task in tasks:
            title = (task.meta or {}).get("title", "")
            lines.append(
                "%s | %s | %s %s"
                % (task.id, task.status, title, task.url)
            )
        await self._reply(chat_id, "\n".join(lines))

    async def _cmd_queue(self, chat_id: int) -> None:
        tasks = await self.store.list_queue()
        if not tasks:
            await self._reply(chat_id, "当前没有进行中的任务")
            return
        lines = ["当前任务 %d 个" % len(tasks)]
        for task in tasks:
            lines.append("%s | %s | %s" % (task.id, task.status, task.url))
        await self._reply(chat_id, "\n".join(lines))

    async def _cmd_quality(self, chat_id: int, sender_id: int, args) -> None:
        if not args:
            data = await self.settings_store.get_all()
            updated_at = data.get("updated_at", "")
            extra = "（更新时间 %s）" % updated_at if updated_at else ""
            await self._reply(
                chat_id, "当前清晰度上限: %s %s" % (data.get("quality", "max"), extra)
            )
            return
        if args[0].lower() != "set" or len(args) < 2:
            await self._reply(
                chat_id,
                "用法: /quality set <max|%s>" % "|".join(QUALITY_PRESETS[1:]),
            )
            return
        value = args[1].strip().lower()
        try:
            parse_quality(value)
        except ValueError:
            await self._reply(
                chat_id,
                "无效档位，可选: %s" % "/".join(QUALITY_PRESETS),
            )
            return
        version = await self.settings_store.set_quality(value, str(sender_id))
        await self._reply(
            chat_id,
            "清晰度上限已设置为 %s（版本 %d），新任务生效；超过 2GB 仍会自动降级"
            % (value, version),
        )

    async def _cmd_cookies(
        self, event: Any, chat_id: int, sender_id: int, args
    ) -> None:
        if not args:
            statuses = await self.cookie_store.status_all()
            lines = ["Cookies 状态:"]
            for platform, st in statuses.items():
                if st.get("configured"):
                    lines.append(
                        "%s: 已配置 | 版本 %s | 大小 %sB | 更新于 %s"
                        % (
                            platform,
                            st.get("version"),
                            st.get("size"),
                            st.get("updated_at"),
                        )
                    )
                else:
                    lines.append(
                        "%s: 未配置（发送 /cookies set %s 配置）" % (platform, platform)
                    )
            await self._reply(chat_id, "\n".join(lines))
            return
        action = args[0].lower()
        platform = normalize_platform_name(args[1]) if len(args) > 1 else None
        if action not in ("set", "del", "test"):
            await self._reply(chat_id, "用法: /cookies [set|del|test] <平台> [url]")
            return
        if not platform:
            await self._reply(
                chat_id, "平台参数非法，示例: /cookies set youtube 或 /cookies set bilibili.com"
            )
            return
        if action == "set":
            self._pending_cookie[sender_id] = (platform, time.time() + 300)
            await self._reply(
                chat_id,
                "请在 5 分钟内发送 %s 的 Cookies 文件（Netscape 格式，推荐）或直接粘贴文本"
                % platform,
            )
        elif action == "del":
            deleted = await self.cookie_store.delete(platform)
            await self._reply(
                chat_id,
                "已删除 %s 的 Cookies" % platform if deleted else "该平台未配置 Cookies",
            )
        else:
            probe_url = args[2] if len(args) > 2 else ""
            await self._test_cookie(chat_id, platform, probe_url)

    async def _save_cookie(self, event: Any, chat_id: int, platform: str) -> None:
        sender_id = int(getattr(event, "sender_id", 0) or 0)
        document = getattr(event, "document", None)
        try:
            if document is not None:
                size = int(getattr(document, "size", 0) or 0)
                if size > self.config.cookies_max_size_bytes:
                    await self._reply(chat_id, "Cookies 文件超过大小上限")
                    return
                raw = await event.download_media(file=bytes)
                if isinstance(raw, bytes):
                    content = raw.decode("utf-8", errors="replace")
                else:
                    content = str(raw)
            else:
                content = getattr(event, "raw_text", "") or ""
            normalized = normalize_cookie_content(content)
            version = await self.cookie_store.set(platform, normalized, str(sender_id))
        except CookieValidationError as exc:
            await self._reply(chat_id, "校验失败: %s，请重新发送" % exc)
            return
        except Exception as exc:
            self.log.warning("cookie_save_failed", platform=platform, error=str(exc))
            await self._reply(chat_id, "保存失败: %s" % str(exc)[:200])
            return
        self._pending_cookie.pop(sender_id, None)
        note = "（已自动转换为制表符分隔格式）" if normalized != content else ""
        await self._reply(
            chat_id,
            "已保存 %s Cookies（版本 %d）%s，新任务生效" % (platform, version, note),
        )

    async def _test_cookie(self, chat_id: int, platform: str, probe_url: str = "") -> None:
        content = await self.cookie_store.get(platform)
        if not content:
            await self._reply(chat_id, cookie_missing_message(platform))
            return
        tmp_path = None
        try:
            fd, tmp_path = tempfile.mkstemp(prefix="vdl_cookie_", suffix=".txt")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(content)
            loop = asyncio.get_running_loop()
            ok, message = await loop.run_in_executor(
                None,
                lambda: downloader.test_cookies(
                    platform,
                    cookies_path=tmp_path,
                    proxy=self.config.download.proxy,
                    pot_provider_url=self.config.download.pot_provider_url,
                    probe_url=probe_url,
                ),
            )
            if ok:
                await self._reply(chat_id, "Cookies 探测成功: %s" % message)
            elif "cookies 无效" in message or "cookies 已过期" in message:
                await self._reply(
                    chat_id,
                    "%s（探测结果: %s）" % (cookie_invalid_message(platform), message),
                )
            else:
                await self._reply(chat_id, "Cookies 探测失败: %s" % message)
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

    async def _cmd_nodes(self, chat_id: int) -> None:
        nodes = await self.registry.list_nodes()
        if not nodes:
            await self._reply(chat_id, "暂无节点")
            return
        lines = ["节点列表:"]
        for node in nodes:
            lines.append(
                "%s | role=%s | alive=%s | concurrency=%s | v%s"
                % (
                    node.node_id,
                    node.role,
                    node.alive,
                    node.concurrency,
                    node.version,
                )
            )
        await self._reply(chat_id, "\n".join(lines))

    async def _cmd_stats(self, chat_id: int) -> None:
        stats = await self.store.get_stats()
        active = len(await self.store.active_ids())
        history_count = await self.history.count()
        lines = [
            "统计:",
            "进行中: %d" % active,
            "历史记录: %d" % history_count,
        ]
        for key in sorted(stats):
            lines.append("%s: %d" % (key, stats[key]))
        await self._reply(chat_id, "\n".join(lines))

    async def _cmd_leader(self, chat_id: int) -> None:
        await self._reply(
            chat_id,
            "当前节点: %s\n是否 Leader: %s\n任期: %s"
            % (
                self.config.node.id,
                "是" if self.elector.is_leader else "否",
                self.elector.term,
            ),
        )
