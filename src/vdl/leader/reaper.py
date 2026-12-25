from __future__ import annotations

import asyncio
from typing import Any

from vdl.core.history import HistoryStore
from vdl.core.keys import Keys
from vdl.core.logging import get_logger
from vdl.core.models import TaskKind, TaskStatus
from vdl.core.task_store import TaskStore
from vdl.node.election import LeaderElector
from vdl.node.heartbeat import NodeRegistry
from vdl.worker import cleanup


class Reaper:
    """Leader reaper: recover expired leases and clean expired history."""

    def __init__(
        self,
        redis: Any,
        keys: Keys,
        store: TaskStore,
        history: HistoryStore,
        registry: NodeRegistry,
        elector: LeaderElector,
        download_dir: str,
        interval: int = 10,
    ) -> None:
        self.redis = redis
        self.keys = keys
        self.store = store
        self.history = history
        self.registry = registry
        self.elector = elector
        self.download_dir = download_dir
        self.interval = interval
        self._stop = asyncio.Event()
        self.log = get_logger("vdl.reaper")
        self._ticks = 0

    async def run(self) -> None:
        while not self._stop.is_set():
            try:
                if self.elector.is_leader and await self.elector.check_fencing():
                    await self._tick()
            except Exception as exc:  # pragma: no cover
                self.log.warning("reaper_tick_error", error=str(exc))
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.interval)
            except asyncio.TimeoutError:
                pass

    def stop(self) -> None:
        self._stop.set()

    async def _tick(self) -> None:
        self._ticks += 1
        active_ids = await self.store.active_ids()
        tasks = await self.store.get_tasks(active_ids)

        # Release leases of offline nodes so their tasks are recovered sooner.
        offline_nodes = await self._offline_nodes()
        if offline_nodes:
            for task in tasks:
                if task.worker_id in offline_nodes:
                    try:
                        await self.redis.delete(self.keys.task_lease(task.id))
                    except Exception:
                        pass

        for task in tasks:
            if task.status not in (
                TaskStatus.EXPANDING.value,
                TaskStatus.RUNNING.value,
                TaskStatus.UPLOADING.value,
            ):
                continue
            # Batch parents in running state are aggregating children and hold no lease.
            if (
                task.kind == TaskKind.BATCH.value
                and task.status == TaskStatus.RUNNING.value
            ):
                continue
            lease_exists = bool(await self.redis.exists(self.keys.task_lease(task.id)))
            if lease_exists:
                continue
            if task.result_message_id:
                await self.store.complete_from_result(task.id, task.result_message_id)
                await self.store.bump_stats("completed")
                cleanup.remove_task_dir(self.download_dir, task.id, reason="reaper_complete")
                continue
            if task.attempts >= task.max_attempts:
                await self.store.fail(
                    task.id,
                    "lease expired and max attempts reached",
                    worker_id="",
                    to_dlq=True,
                )
                await self.store.bump_stats("failed")
                cleanup.remove_task_dir(self.download_dir, task.id, reason="reaper_fail")
                continue
            status = (
                TaskStatus.EXPANDING.value
                if task.kind == TaskKind.BATCH.value
                else TaskStatus.QUEUED.value
            )
            ok = await self.store.reap_requeue(task.id, status, "lease expired")
            if ok:
                self.log.info("task_reaped", task_id=task.id, status=status)

        if self._ticks % 6 == 0:
            removed = await self.history.cleanup()
            if removed:
                self.log.info("history_cleaned", removed=removed)
            try:
                await asyncio.get_running_loop().run_in_executor(
                    None, cleanup.sweep_orphans, self.download_dir, active_ids
                )
            except Exception:
                pass

    async def _offline_nodes(self):
        offline = set()
        try:
            nodes = await self.registry.list_nodes()
        except Exception:
            return offline
        for node in nodes:
            if not node.alive:
                offline.add(node.node_id)
        return offline
