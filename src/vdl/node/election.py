from __future__ import annotations

import asyncio
import random
from typing import Any, Awaitable, Callable, Optional

from vdl.core import scripts
from vdl.core.keys import Keys
from vdl.core.logging import get_logger

OnRoleChange = Callable[[int], Awaitable[None]]


class LeaderElector:
    """Redis lease based leader election with fencing term (design doc 4)."""

    def __init__(
        self,
        redis: Any,
        keys: Keys,
        node_id: str,
        lease_ttl: int = 15,
        renew_interval: int = 5,
        on_become_leader: Optional[OnRoleChange] = None,
        on_lose_leader: Optional[Callable[[], Awaitable[None]]] = None,
    ) -> None:
        self.redis = redis
        self.keys = keys
        self.node_id = node_id
        self.lease_ttl = lease_ttl
        self.renew_interval = renew_interval
        self.on_become_leader = on_become_leader
        self.on_lose_leader = on_lose_leader
        self.is_leader = False
        self.term = 0
        self._stop = asyncio.Event()
        self.log = get_logger("vdl.election")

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
        self.log.info(
            "leader_acquired", node_id=self.node_id, term=self.term
        )
        if self.on_become_leader:
            await self.on_become_leader(self.term)
        return True

    async def renew(self) -> bool:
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
        if result <= 0 or result != self.term:
            await self._lose("renew_failed")
            return False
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
        self.log.info("leader_lost", node_id=self.node_id, reason=reason)
        if self.on_lose_leader:
            await self.on_lose_leader()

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
            await self._lose("fencing_check_failed")
            return False
        return True

    async def run(self) -> None:
        while not self._stop.is_set():
            if self.is_leader:
                try:
                    await self.renew()
                except Exception as exc:  # pragma: no cover - transient redis error
                    self.log.warning("leader_renew_error", error=str(exc))
                    await self._lose("renew_error")
                await self._sleep(self.renew_interval)
            else:
                try:
                    await self.try_acquire()
                except Exception as exc:  # pragma: no cover
                    self.log.warning("leader_acquire_error", error=str(exc))
                if self.is_leader:
                    # First renewal happens after renew_interval.
                    await self._sleep(self.renew_interval)
                else:
                    # Includes the case where leader startup failed and released.
                    await self._sleep(random.uniform(2, 5))

    async def _sleep(self, seconds: float) -> None:
        try:
            await asyncio.wait_for(self._stop.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass

    def stop(self) -> None:
        self._stop.set()
