from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Dict, List, Optional, Tuple

from vdl.core.cookies import is_cookie_error
from vdl.core.keys import Keys
from vdl.core.logging import get_logger
from vdl.core.models import TaskKind, TaskRecord, TaskStatus, TERMINAL_STATUSES
from vdl.core.task_store import TaskStore


def _fmt_bytes(value: Optional[float]) -> str:
    if not value:
        return "0B"
    units = ["B", "KB", "MB", "GB"]
    size = float(value)
    idx = 0
    while size >= 1024 and idx < len(units) - 1:
        size /= 1024.0
        idx += 1
    return "%.1f%s" % (size, units[idx])


def _fmt_eta(seconds: Any) -> str:
    try:
        sec = int(seconds)
    except (TypeError, ValueError):
        return "-"
    if sec < 0:
        return "-"
    return "%02d:%02d" % (sec // 60, sec % 60)


def channel_message_link(channel_id: str, message_id: str) -> str:
    raw = (channel_id or "").strip()
    if raw.startswith("-100") and message_id:
        return "https://t.me/c/%s/%s" % (raw[4:], message_id)
    return ""


def _node_label(task: TaskRecord, progress: Dict[str, Any]) -> str:
    raw = (
        task.worker_id
        or (progress or {}).get("node_id")
        or (progress or {}).get("node")
        or ""
    )
    raw = str(raw).strip()
    return raw or "未知节点"


def _phase_label(task: TaskRecord, progress: Dict[str, Any]) -> str:
    if task.status == TaskStatus.UPLOADING.value:
        return "上传中"
    if (progress or {}).get("stage") == "uploading":
        return "上传中"
    return "下载中"


def _running_summary(running: List[TaskRecord]) -> str:
    parts: List[str] = []
    for child in running[:3]:
        progress = child.progress or {}
        phase = _phase_label(child, progress)
        node = _node_label(child, progress)
        percent = progress.get("percent")
        percent_text = ""
        if percent is not None:
            try:
                percent_text = " %.0f%%" % float(percent)
            except (TypeError, ValueError):
                percent_text = ""
        parts.append("%s(%s%s)" % (node, phase, percent_text))
    if len(running) > 3:
        parts.append("等%d个任务" % len(running))
    return ", ".join(parts) if parts else "等待调度"


def format_task_text(task: TaskRecord, progress: Dict[str, Any]) -> str:
    status = task.status
    if status == TaskStatus.EXPANDING.value:
        return "[%s] 解析中..." % task.id
    if status == TaskStatus.QUEUED.value:
        return "[%s] 排队中" % task.id
    if status in (TaskStatus.RUNNING.value, TaskStatus.UPLOADING.value):
        progress = progress or {}
        node = _node_label(task, progress)
        phase = _phase_label(task, progress)
        percent = progress.get("percent", 0)
        speed = progress.get("speed")
        eta = progress.get("eta")
        extra = ""
        if phase == "下载中":
            extra = " | %s/s | ETA %s" % (
                _fmt_bytes(speed) if speed else "-",
                _fmt_eta(eta),
            )
        return "[%s] 节点: %s | %s %s%%%s" % (task.id, node, phase, percent, extra)
    if status == TaskStatus.COMPLETED.value:
        meta = task.meta or {}
        title = meta.get("title") or ""
        quality = meta.get("quality_selected") or ""
        lines = ["[%s] 已完成" % task.id]
        if title:
            lines.append("标题: %s" % title)
        if quality and quality != "unknown":
            lines.append("清晰度: %s" % quality)
        if meta.get("downgraded"):
            lines.append("提示: 原清晰度超过 2GB，已降级为 %s" % quality)
        link = channel_message_link(task.channel_id, task.result_message_id)
        if link:
            lines.append("频道消息: %s" % link)
        return "\n".join(lines)
    if status == TaskStatus.FAILED.value:
        return "[%s] 失败\n原因: %s" % (task.id, task.error or "未知错误")
    if status == TaskStatus.CANCELED.value:
        return "[%s] 已取消" % task.id
    return "[%s] %s" % (task.id, status)


class ProgressReporter:
    """Leader loop: aggregate batch progress and edit Telegram messages."""

    def __init__(
        self,
        redis: Any,
        keys: Keys,
        store: TaskStore,
        bot_client: Any,
        interval: float = 1.0,
        edit_interval: float = 3.0,
    ) -> None:
        self.redis = redis
        self.keys = keys
        self.store = store
        self.bot_client = bot_client
        self.interval = interval
        self.edit_interval = edit_interval
        self._last_edit: Dict[Tuple[str, str], float] = {}
        self._last_text: Dict[Tuple[str, str], str] = {}
        self._notified_cookie: set[str] = set()
        self._stop = asyncio.Event()
        self.log = get_logger("vdl.progress")

    async def run(self) -> None:
        while not self._stop.is_set():
            try:
                await self._tick()
            except Exception as exc:  # pragma: no cover
                self.log.warning("progress_tick_error", error=str(exc))
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.interval)
            except asyncio.TimeoutError:
                pass

    def stop(self) -> None:
        self._stop.set()

    async def _tick(self) -> None:
        active_ids = await self.store.active_ids()
        tasks = await self.store.get_tasks(active_ids)
        by_id = {t.id: t for t in tasks}
        batch_ids = {t.id for t in tasks if t.kind == TaskKind.BATCH.value}
        for task in tasks:
            if task.kind == TaskKind.BATCH.value:
                text = await self._handle_batch(task, by_id)
            else:
                # Items share the parent batch message.
                if task.parent_id and task.parent_id in batch_ids:
                    continue
                text = format_task_text(task, task.progress or {})
            await self._maybe_edit(task, text)
        await self._notify_cookie_failures(active_ids)

    async def _notify_cookie_failures(self, active_ids: List[str]) -> None:
        """确保 Cookies 相关失败通知送达用户（即使任务已离开 active 集合）。"""
        try:
            recent = await self.redis.zrevrange(self.keys.history, 0, 19)
        except Exception:
            return
        active = set(active_ids)
        now = time.time()
        for raw_id in recent or []:
            task_id = raw_id.decode() if isinstance(raw_id, bytes) else str(raw_id)
            if task_id in self._notified_cookie or task_id in active:
                continue
            task = await self.store.get_task(task_id)
            if task is None:
                continue
            self._notified_cookie.add(task_id)
            if task.status != TaskStatus.FAILED.value or task.parent_id:
                continue
            if not is_cookie_error(task.error):
                continue
            try:
                finished_at = float(task.finished_at or 0)
            except (TypeError, ValueError):
                finished_at = 0.0
            if finished_at and now - finished_at > 600:
                continue
            text = format_task_text(task, task.progress or {})
            if task.chat_id and task.message_id:
                await self._maybe_edit(task, text)
            elif task.chat_id:
                try:
                    chat: Any = (
                        int(task.chat_id)
                        if str(task.chat_id).lstrip("-").isdigit()
                        else task.chat_id
                    )
                    await self.bot_client.send_message(chat, text)
                except Exception as exc:
                    self.log.warning(
                        "cookie_failure_notify_failed",
                        task_id=task_id,
                        error=str(exc),
                    )

    async def _handle_batch(
        self, batch: TaskRecord, by_id: Dict[str, TaskRecord]
    ) -> str:
        child_ids = await self.store.batch_children(batch.id)
        # Children leave the active set once terminal, so fetch them directly.
        children = await self.store.get_tasks(child_ids)
        if not children:
            if batch.status == TaskStatus.EXPANDING.value:
                return format_task_text(batch, {})
            return format_task_text(batch, batch.progress or {})

        total = len(children)
        done = sum(1 for c in children if c.status == TaskStatus.COMPLETED.value)
        failed = sum(1 for c in children if c.status == TaskStatus.FAILED.value)
        canceled = sum(1 for c in children if c.status == TaskStatus.CANCELED.value)
        finished = sum(1 for c in children if c.status in TERMINAL_STATUSES)
        running = [c for c in children if c.status in (TaskStatus.RUNNING.value, TaskStatus.UPLOADING.value)]
        avg_percent = 0.0
        if running:
            avg_percent = sum(
                float((c.progress or {}).get("percent", 0) or 0) for c in running
            ) / len(running)

        aggregate_status = TaskStatus.RUNNING.value
        if finished == total:
            if done == total:
                aggregate_status = TaskStatus.COMPLETED.value
            elif done > 0:
                aggregate_status = TaskStatus.PARTIAL.value
            elif failed == total:
                aggregate_status = TaskStatus.FAILED.value
            elif canceled == total:
                aggregate_status = TaskStatus.CANCELED.value
            else:
                aggregate_status = TaskStatus.FAILED.value

        progress = {
            "done": done,
            "total": total,
            "failed": failed,
            "canceled": canceled,
            "percent": round((finished / total) * 100.0 if total else 0.0, 1),
            "current_percent": round(avg_percent, 1),
        }

        if aggregate_status != batch.status:
            if aggregate_status == TaskStatus.RUNNING.value:
                await self.store.set_fields(batch.id, status=TaskStatus.RUNNING.value)
                batch.status = TaskStatus.RUNNING.value
            else:
                await self.store.finalize_batch(batch.id, aggregate_status, progress)
                batch.status = aggregate_status
                batch.progress = progress
                await self.store.bump_stats("batches_finished")
                self._last_edit.pop((batch.chat_id, batch.message_id), None)
        else:
            await self.store.set_fields(
                batch.id, progress=json.dumps(progress, ensure_ascii=False)
            )

        if batch.status in TERMINAL_STATUSES:
            lines = [
                "[%s] 批次结束: %s" % (batch.id, batch.status),
                "完成 %d / %d，失败 %d，取消 %d" % (done, total, failed, canceled),
            ]
            meta = batch.meta or {}
            if meta.get("title"):
                lines.append("标题: %s" % meta["title"])
            if meta.get("truncated"):
                lines.append("提示: 条目超过上限，已截断")
            for child in sorted(children, key=lambda c: c.index)[:20]:
                cm = child.meta or {}
                if child.status == TaskStatus.COMPLETED.value:
                    link = channel_message_link(
                        child.channel_id, child.result_message_id
                    )
                    line = "%d. %s [%s]" % (
                        child.index,
                        cm.get("title") or child.url,
                        cm.get("quality_selected") or "",
                    )
                    if link:
                        line += " %s" % link
                    lines.append(line)
                else:
                    lines.append(
                        "%d. 失败/取消 (%s): %s"
                        % (child.index, child.status, child.error or "")
                    )
            return "\n".join(lines)

        running_percent = "%.0f%%" % avg_percent if running else "-"
        return "[%s] 批次处理中 %d/%d | 失败 %d | 当前 %s | 节点: %s" % (
            batch.id,
            done,
            total,
            failed,
            running_percent,
            _running_summary(running),
        )

    async def _maybe_edit(self, task: TaskRecord, text: str) -> None:
        if not task.chat_id or not task.message_id:
            return
        key = (str(task.chat_id), str(task.message_id))
        now = time.monotonic()
        terminal = task.status in TERMINAL_STATUSES
        last_ts = self._last_edit.get(key, 0.0)
        if self._last_text.get(key) == text:
            return
        if not terminal and now - last_ts < self.edit_interval:
            return
        try:
            chat: Any = int(task.chat_id) if str(task.chat_id).lstrip("-").isdigit() else task.chat_id
            await self.bot_client.edit_message(chat, int(task.message_id), text)
            self._last_edit[key] = now
            self._last_text[key] = text
            if terminal:
                self._last_edit.pop(key, None)
        except Exception as exc:
            self.log.warning(
                "progress_edit_failed",
                task_id=task.id,
                chat_id=task.chat_id,
                error=str(exc),
            )
            self._last_edit[key] = now
            if terminal:
                # Do not spam retries for terminal messages; log is the fallback.
                self._last_text[key] = text
