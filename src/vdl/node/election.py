from __future__ import annotations

import asyncio
import random
import time
from typing import Any, Awaitable, Callable, Optional, Set

from vdl.core import scripts
from vdl.core.keys import Keys
from vdl.core.logging import get_logger

OnRoleChange = Callable[[int], Awaitable[None]]


class LeaderElector:
    """Redis lease based leader election with fencing term (design doc 4).

    Redis 短时超时不会立即放弃 Leader：在租约安全宽限期内快速重试续约，
    只有明确的 fencing 失败或宽限期耗尽才降级，避免频繁切主与永久无主。
    """

    def __init__(
        self,
        redis: Any,
        keys: Keys,
        node_id: str,
        lease_ttl: int = 30,
        renew_interval: int = 5,
        renew_retry_interval: float = 1.0,
        grace_margin: int = 5,
        on_become_leader: Optional[OnRoleChange] = None,
        on_lose_leader: Optional[Callable[[], Awaitable[None]]] = None,
        acquire_backoff_base: float = 0.5,
        acquire_backoff_max: float = 10.0,
    ) -> None:
        self.redis = redis
        self.keys = keys
        self.node_id = node_id
        self.lease_ttl = lease_ttl
        self.renew_interval = renew_interval
        self.renew_retry_interval = renew_retry_interval
        self.grace_margin = grace_margin
        self.on_become_leader = on_become_leader
        self.on_lose_leader = on_lose_leader
        self.acquire_backoff_base = acquire_backoff_base
        self.acquire_backoff_max = acquire_backoff_max
        self.is_leader = False
        self.term = 0
        self.last_lost_reason = ""
        self.last_loop_at = time.monotonic()
        self._last_renew_ok = 0.0
        self._renew_failures = 0
        self._acquire_failures = 0
        self._callback_tasks: Set[asyncio.Task] = set()
        self._stop = asyncio.Event()
        self.log = get_logger("vdl.election")

    def _spawn_callback(self, name: str, coro: Awaitable[Any]) -> None:
        async def runner() -> None:
            try:
                await coro
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # pragma: no cover - callback safety
                self.log.warning(
                    "leader_callback_error",
                    node_id=self.node_id,
                    callback=name,
                    error=str(exc),
                )

        task = asyncio.create_task(runner(), name="leader_%s" % name)
        self._callback_tasks.add(task)
        task.add_done_callback(self._callback_tasks.discard)

    def grace_remaining(self) -> float:
        if not self.is_leader:
            return 0.0
        elapsed = time.monotonic() - self._last_renew_ok
        return max(0.0, self.lease_ttl - self.grace_margin - elapsed)

    async def try_acquire(self) -> bool:
        result = await self.redis.eval(
            scripts.LEADER_ACQUIRE,
            2,
            self.keys.leader,
            self.keys.leader_term,
            self.node_id,
            str(self.lease_ttl * 1000),
        )
        term = int(result)
        if term <= 0:
            return False
        self.is_leader = True
        self.term = term
        self._last_renew_ok = time.monotonic()
        self._renew_failures = 0
        self._acquire_failures = 0
        self.last_lost_reason = ""
        self.log.info("leader_acquired", node_id=self.node_id, term=self.term)
        if self.on_become_leader:
            self._spawn_callback("become", self.on_become_leader(self.term))
        return True

    async def renew(self) -> bool:
        try:
            result = int(
                await self.redis.eval(
                    scripts.LEADER_RENEW,
                    2,
                    self.keys.leader,
                    self.keys.leader_term,
                    self.node_id,
                    str(self.lease_ttl * 1000),
                )
            )
        except Exception as exc:
            self._renew_failures += 1
            remaining = self.grace_remaining()
            self.log.warning(
                "leader_renew_error",
                node_id=self.node_id,
                term=self.term,
                error=str(exc),
                failures=self._renew_failures,
                grace_remaining=round(remaining, 1),
            )
            return False
        if result <= 0 or result != self.term:
            await self._lose("fencing_failed")
            return False
        self._last_renew_ok = time.monotonic()
        self._renew_failures = 0
        return True

    async def release(self) -> None:
        try:
            await self.redis.eval(
                scripts.LEADER_RELEASE, 1, self.keys.leader, self.node_id
            )
        except Exception:  # pragma: no cover - best effort on shutdown
            self.log.warning("leader_release_failed", node_id=self.node_id)
        if self.is_leader:
            await self._lose("released")

    async def _lose(self, reason: str) -> None:
        if not self.is_leader:
            return
        self.is_leader = False
        self.last_lost_reason = reason
        self._renew_failures = 0
        self.log.info("leader_lost", node_id=self.node_id, reason=reason)
        if self.on_lose_leader:
            self._spawn_callback("lose", self.on_lose_leader())

    async def check_fencing(self) -> bool:
        if not self.is_leader:
            return False
        result = await self.redis.eval(
            scripts.LEADER_CHECK,
            2,
            self.keys.leader,
            self.keys.leader_term,
            self.node_id,
            str(self.term),
        )
        if not int(result):
            await self._lose("fencing_failed")
            return False
        return True

    async def run(self) -> None:
        while not self._stop.is_set():
            self.last_loop_at = time.monotonic()
            if self.is_leader:
                ok = await self.renew()
                if ok:
                    await self._sleep(self.renew_interval)
                    continue
                if self.is_leader:
                    remaining = self.grace_remaining()
                    if remaining <= 0:
                        self.log.warning(
                            "leader_grace_exhausted",
                            node_id=self.node_id,
                            term=self.term,
                            failures=self._renew_failures,
                        )
                        await self._lose("grace_exhausted")
                        await self._sleep(min(self.renew_retry_interval, 0.5))
                    else:
                        retry_in = min(self.renew_retry_interval, remaining)
                        self.log.warning(
                            "leader_renew_retry",
                            node_id=self.node_id,
                            term=self.term,
                            failures=self._renew_failures,
                            grace_remaining=round(remaining, 1),
                            retry_in=round(retry_in, 2),
                        )
                        await self._sleep(retry_in)
                continue

            try:
                acquired = await self.try_acquire()
            except Exception as exc:  # pragma: no cover - transient redis error
                self._acquire_failures += 1
                delay = min(
                    self.acquire_backoff_max,
                    self.acquire_backoff_base * (2 ** (self._acquire_failures - 1)),
                )
                delay += random.uniform(0, min(0.5, delay))
                self.log.warning(
                    "leader_acquire_error",
                    node_id=self.node_id,
                    error=str(exc),
                    failures=self._acquire_failures,
                    retry_in=round(delay, 2),
                )
                await self._sleep(delay)
                continue
            if acquired:
                await self._sleep(self.renew_interval)
            else:
                self._acquire_failures = 0
                await self._sleep(random.uniform(2, 5))

    async def _sleep(self, seconds: float) -> None:
        try:
            await asyncio.wait_for(self._stop.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass

    def stop(self) -> None:
        self._stop.set()
