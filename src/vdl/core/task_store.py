from __future__ import annotations

import json
import secrets
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence

from vdl.core import scripts
from vdl.core.keys import Keys
from vdl.core.models import TaskKind, TaskRecord, TaskStatus, TERMINAL_STATUSES

_ID_ALPHABET = "abcdefghijklmnopqrstuvwxyz234567"


def _new_task_id() -> str:
    return "".join(secrets.choice(_ID_ALPHABET) for _ in range(8))


def _decode_hash(data: Dict[Any, Any]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for key, value in (data or {}).items():
        k = key.decode() if isinstance(key, bytes) else str(key)
        v = value.decode() if isinstance(value, bytes) else str(value)
        out[k] = v
    return out


class TaskStore:
    """Task record persistence and atomic state transitions."""

    def __init__(
        self,
        redis: Any,
        keys: Keys,
        retention_days: int = 30,
        max_attempts: int = 3,
        lease_ttl: int = 60,
    ) -> None:
        self.redis = redis
        self.keys = keys
        self.retention_seconds = int(retention_days * 86400)
        self.max_attempts = max_attempts
        self.lease_ttl = lease_ttl

    # ---------- creation ----------
    async def create_batch(
        self,
        url: str,
        platform: str,
        chat_id: str,
        message_id: str,
        channel_id: str,
        user_id: str,
        quality_requested: str = "",
        term: str = "",
        source: str = "telegram",
    ) -> str:
        task_id = _new_task_id()
        now = str(int(time.time()))
        mapping = {
            "id": task_id,
            "kind": TaskKind.BATCH.value,
            "url": url,
            "platform": platform,
            "chat_id": str(chat_id),
            "message_id": str(message_id),
            "channel_id": str(channel_id),
            "user_id": str(user_id),
            "source": str(source or "telegram"),
            "status": TaskStatus.EXPANDING.value,
            "attempts": "0",
            "max_attempts": str(self.max_attempts),
            "term": str(term),
            "quality_requested": quality_requested,
            "progress": "{}",
            "meta": "{}",
            "created_at": now,
            "updated_at": now,
        }
        pipe = self.redis.pipeline()
        pipe.hset(self.keys.task(task_id), mapping=mapping)
        pipe.sadd(self.keys.tasks_active, task_id)
        pipe.xadd(self.keys.tasks_stream, {"task_id": task_id})
        await pipe.execute()
        return task_id

    async def create_items(
        self,
        parent: TaskRecord,
        entries: Sequence[Dict[str, Any]],
        term: str = "",
    ) -> List[str]:
        total = len(entries)
        now = str(int(time.time()))
        child_ids: List[str] = []
        pipe = self.redis.pipeline()
        for idx, entry in enumerate(entries, start=1):
            child_id = _new_task_id()
            child_ids.append(child_id)
            url = str(entry.get("url") or entry.get("webpage_url") or "")
            mapping = {
                "id": child_id,
                "kind": TaskKind.ITEM.value,
                "parent_id": parent.id,
                "index": str(idx),
                "total_items": str(total),
                "url": url,
                "platform": parent.platform,
                "chat_id": parent.chat_id,
                "message_id": parent.message_id,
                "channel_id": parent.channel_id,
                "user_id": parent.user_id,
                "source": parent.source or "telegram",
                "status": TaskStatus.QUEUED.value,
                "attempts": "0",
                "max_attempts": str(parent.max_attempts or self.max_attempts),
                "term": str(term),
                "quality_requested": parent.quality_requested,
                "progress": "{}",
                "meta": json.dumps(
                    {"title": entry.get("title") or ""}, ensure_ascii=False
                ),
                "created_at": now,
                "updated_at": now,
            }
            pipe.hset(self.keys.task(child_id), mapping=mapping)
            pipe.sadd(self.keys.batch_children(parent.id), child_id)
            pipe.sadd(self.keys.tasks_active, child_id)
            pipe.xadd(self.keys.tasks_stream, {"task_id": child_id})
        pipe.hset(
            self.keys.task(parent.id),
            mapping={
                "total_items": str(total),
                "status": TaskStatus.RUNNING.value,
                "updated_at": now,
            },
        )
        await pipe.execute()
        return child_ids

    # ---------- claim / lease ----------
    async def claim(self, task_id: str, worker_id: str) -> bool:
        now = str(int(time.time()))
        result = await self.redis.eval(
            scripts.CLAIM_TASK,
            2,
            self.keys.task(task_id),
            self.keys.task_lease(task_id),
            worker_id,
            now,
            str(self.lease_ttl * 1000),
        )
        return bool(result)

    async def renew_lease(self, task_id: str, worker_id: str) -> bool:
        result = await self.redis.eval(
            scripts.RENEW_LEASE,
            1,
            self.keys.task_lease(task_id),
            worker_id,
            str(self.lease_ttl * 1000),
        )
        return bool(result)

    async def release_lease(self, task_id: str, worker_id: str) -> bool:
        result = await self.redis.eval(
            scripts.RELEASE_LEASE,
            1,
            self.keys.task_lease(task_id),
            worker_id,
        )
        return bool(result)

    async def update_progress(
        self, task_id: str, worker_id: str, progress: Dict[str, Any]
    ) -> bool:
        result = await self.redis.eval(
            scripts.UPDATE_PROGRESS,
            2,
            self.keys.task(task_id),
            self.keys.task_lease(task_id),
            worker_id,
            json.dumps(progress, ensure_ascii=False),
            str(int(time.time())),
        )
        return bool(result)

    # ---------- field updates ----------
    async def set_fields(self, task_id: str, **fields: Any) -> None:
        mapping = {k: str(v) for k, v in fields.items() if v is not None}
        mapping.setdefault("updated_at", str(int(time.time())))
        await self.redis.hset(self.keys.task(task_id), mapping=mapping)

    async def set_meta(self, task_id: str, meta: Dict[str, Any]) -> None:
        await self.set_fields(task_id, meta=json.dumps(meta, ensure_ascii=False))

    # ---------- terminal transitions ----------
    async def _finalize(
        self,
        task_id: str,
        status: str,
        worker_id: str = "",
        result_message_id: str = "",
        result_document_id: str = "",
        error: str = "",
        to_dlq: bool = False,
    ) -> bool:
        now = str(int(time.time()))
        result = await self.redis.eval(
            scripts.FINALIZE_TASK,
            6,
            self.keys.task(task_id),
            self.keys.task_lease(task_id),
            self.keys.tasks_active,
            self.keys.history,
            self.keys.task_cancel(task_id),
            self.keys.tasks_dlq,
            status,
            now,
            result_message_id,
            result_document_id,
            str(self.retention_seconds),
            error,
            worker_id,
            "1" if to_dlq else "0",
            task_id,
        )
        return bool(result)

    async def complete(
        self,
        task_id: str,
        worker_id: str,
        result_message_id: str,
        result_document_id: str = "",
    ) -> bool:
        return await self._finalize(
            task_id,
            TaskStatus.COMPLETED.value,
            worker_id=worker_id,
            result_message_id=str(result_message_id),
            result_document_id=str(result_document_id),
        )

    async def complete_from_result(self, task_id: str, result_message_id: str) -> bool:
        return await self._finalize(
            task_id,
            TaskStatus.COMPLETED.value,
            result_message_id=str(result_message_id),
        )

    async def fail(
        self, task_id: str, error: str, worker_id: str = "", to_dlq: bool = True
    ) -> bool:
        return await self._finalize(
            task_id,
            TaskStatus.FAILED.value,
            worker_id=worker_id,
            error=error[:500],
            to_dlq=to_dlq,
        )

    async def cancel_finalize(self, task_id: str, worker_id: str = "") -> bool:
        return await self._finalize(
            task_id,
            TaskStatus.CANCELED.value,
            worker_id=worker_id,
            error="canceled",
        )

    async def finalize_batch(
        self, task_id: str, status: str, progress: Optional[Dict[str, Any]] = None
    ) -> bool:
        if progress is not None:
            await self.set_fields(
                task_id, progress=json.dumps(progress, ensure_ascii=False)
            )
        return await self._finalize(task_id, status)

    # ---------- retry / reaper ----------
    async def requeue(
        self, task_id: str, worker_id: str, error: str, status: str = "queued"
    ) -> bool:
        now = str(int(time.time()))
        result = await self.redis.eval(
            scripts.REQUEUE_BY_WORKER,
            3,
            self.keys.task(task_id),
            self.keys.task_lease(task_id),
            self.keys.tasks_stream,
            worker_id,
            status,
            now,
            task_id,
            error[:500],
        )
        return bool(result)

    async def reap_requeue(self, task_id: str, status: str, error: str) -> bool:
        now = str(int(time.time()))
        result = await self.redis.eval(
            scripts.REAP_REQUEUE,
            3,
            self.keys.task(task_id),
            self.keys.task_lease(task_id),
            self.keys.tasks_stream,
            status,
            now,
            task_id,
            error[:500],
        )
        return bool(result)

    # ---------- cancel ----------
    async def request_cancel(self, task_id: str) -> Optional[TaskRecord]:
        task = await self.get_task(task_id)
        if task is None:
            return None
        now = str(int(time.time()))
        pipe = self.redis.pipeline()
        pipe.set(self.keys.task_cancel(task_id), "1", ex=max(self.retention_seconds, 3600))
        if task.kind == TaskKind.BATCH.value:
            child_ids = await self.batch_children(task_id)
            for child_id in child_ids:
                pipe.set(
                    self.keys.task_cancel(child_id),
                    "1",
                    ex=max(self.retention_seconds, 3600),
                )
        await pipe.execute()

        # Tasks that are not executing yet can be canceled immediately.
        if task.status in (
            TaskStatus.QUEUED.value,
            TaskStatus.EXPANDING.value,
        ) and not await self.redis.exists(self.keys.task_lease(task_id)):
            await self.cancel_finalize(task_id)
            if task.kind == TaskKind.BATCH.value:
                for child in await self.get_tasks(await self.batch_children(task_id)):
                    if child.status == TaskStatus.QUEUED.value and not await self.redis.exists(
                        self.keys.task_lease(child.id)
                    ):
                        await self.cancel_finalize(child.id)
        return task

    # ---------- reads ----------
    async def get_task(self, task_id: str) -> Optional[TaskRecord]:
        data = await self.redis.hgetall(self.keys.task(task_id))
        if not data:
            return None
        return TaskRecord.from_hash(task_id, _decode_hash(data))

    async def get_tasks(self, task_ids: Iterable[str]) -> List[TaskRecord]:
        ids = list(task_ids)
        if not ids:
            return []
        pipe = self.redis.pipeline()
        for tid in ids:
            pipe.hgetall(self.keys.task(tid))
        rows = await pipe.execute()
        tasks: List[TaskRecord] = []
        for tid, row in zip(ids, rows):
            if row:
                tasks.append(TaskRecord.from_hash(tid, _decode_hash(row)))
        return tasks

    async def active_ids(self) -> List[str]:
        raw = await self.redis.smembers(self.keys.tasks_active)
        return sorted(x.decode() if isinstance(x, bytes) else str(x) for x in raw)

    async def batch_children(self, batch_id: str) -> List[str]:
        raw = await self.redis.smembers(self.keys.batch_children(batch_id))
        return sorted(x.decode() if isinstance(x, bytes) else str(x) for x in raw)

    async def find_active_by_url(self, url: str) -> Optional[TaskRecord]:
        ids = await self.active_ids()
        tasks = await self.get_tasks(ids)
        for task in tasks:
            if task.url == url and task.status not in TERMINAL_STATUSES:
                return task
        return None

    async def list_queue(self, limit: int = 20) -> List[TaskRecord]:
        ids = await self.active_ids()
        tasks = await self.get_tasks(ids)
        order = {"expanding": 0, "running": 1, "uploading": 2, "queued": 3}
        tasks.sort(key=lambda t: (order.get(t.status, 9), t.created_at))
        return tasks[:limit]

    async def get_stats(self) -> Dict[str, int]:
        raw = await self.redis.hgetall(self.keys.stats)
        out: Dict[str, int] = {}
        for key, value in (raw or {}).items():
            k = key.decode() if isinstance(key, bytes) else str(key)
            try:
                out[k] = int(value)
            except (TypeError, ValueError):
                out[k] = 0
        return out

    async def bump_stats(self, field: str, amount: int = 1) -> None:
        await self.redis.hincrby(self.keys.stats, field, amount)
