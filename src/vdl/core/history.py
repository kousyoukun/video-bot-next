from __future__ import annotations

import time
from typing import Any, List, Tuple

from vdl.core.keys import Keys
from vdl.core.models import TaskRecord
from vdl.core.task_store import TaskStore


class HistoryStore:
    """History index with 30-day retention (design doc 5 / 6.6)."""

    def __init__(
        self,
        redis: Any,
        keys: Keys,
        task_store: TaskStore,
        retention_days: int = 30,
        page_size: int = 10,
    ) -> None:
        self.redis = redis
        self.keys = keys
        self.task_store = task_store
        self.retention_days = retention_days
        self.page_size = page_size

    async def list_page(self, page: int = 0) -> Tuple[List[TaskRecord], int]:
        page = max(0, page)
        start = page * self.page_size
        end = start + self.page_size - 1
        total = int(await self.redis.zcard(self.keys.history))
        ids = await self.redis.zrevrange(self.keys.history, start, end)
        task_ids = [x.decode() if isinstance(x, bytes) else str(x) for x in ids]
        tasks = await self.task_store.get_tasks(task_ids)
        # Preserve zrevrange order.
        by_id = {t.id: t for t in tasks}
        ordered = [by_id[tid] for tid in task_ids if tid in by_id]
        return ordered, total

    async def cleanup(self) -> int:
        cutoff = int(time.time()) - int(self.retention_days * 86400)
        removed = int(await self.redis.zremrangebyscore(self.keys.history, "-inf", cutoff))
        # Remove dangling members whose task hash already expired.
        ids = await self.redis.zrange(self.keys.history, 0, -1)
        task_ids = [x.decode() if isinstance(x, bytes) else str(x) for x in ids]
        if task_ids:
            pipe = self.redis.pipeline()
            for tid in task_ids:
                pipe.exists(self.keys.task(tid))
            exists_flags = await pipe.execute()
            dangling = [
                tid for tid, exists in zip(task_ids, exists_flags) if not exists
            ]
            if dangling:
                await self.redis.zrem(self.keys.history, *dangling)
                removed += len(dangling)
        return removed

    async def count(self) -> int:
        return int(await self.redis.zcard(self.keys.history))
