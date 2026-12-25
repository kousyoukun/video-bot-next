from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Dict, List

from vdl import __version__
from vdl.core.keys import Keys
from vdl.core.logging import get_logger
from vdl.core.models import NodeInfo


class NodeRegistry:
    """Node registration and heartbeat (design doc 5 / 3.2)."""

    def __init__(
        self,
        redis: Any,
        keys: Keys,
        node_id: str,
        concurrency: int,
        interval: int = 5,
        ttl: int = 15,
    ) -> None:
        self.redis = redis
        self.keys = keys
        self.node_id = node_id
        self.concurrency = concurrency
        self.interval = interval
        self.ttl = ttl
        self.role = "worker"
        self.started_at = str(int(time.time()))
        self._stop = asyncio.Event()
        self.log = get_logger("vdl.heartbeat")

    async def register(self, role: str = "worker") -> None:
        self.role = role
        info = {
            "node_id": self.node_id,
            "version": __version__,
            "concurrency": self.concurrency,
            "started_at": self.started_at,
            "role": role,
        }
        pipe = self.redis.pipeline()
        pipe.hset(self.keys.nodes, self.node_id, json.dumps(info, ensure_ascii=False))
        pipe.set(self.keys.node_hb(self.node_id), "1", px=self.ttl * 1000)
        await pipe.execute()

    async def set_role(self, role: str) -> None:
        if role == self.role:
            return
        self.role = role
        await self.register(role)

    async def run(self) -> None:
        while not self._stop.is_set():
            try:
                await self.register(self.role)
            except Exception as exc:  # pragma: no cover
                self.log.warning("heartbeat_error", error=str(exc))
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.interval)
            except asyncio.TimeoutError:
                pass

    async def unregister(self) -> None:
        try:
            pipe = self.redis.pipeline()
            pipe.hdel(self.keys.nodes, self.node_id)
            pipe.delete(self.keys.node_hb(self.node_id))
            await pipe.execute()
        except Exception:  # pragma: no cover
            pass

    async def list_nodes(self) -> List[NodeInfo]:
        raw = await self.redis.hgetall(self.keys.nodes)
        nodes: List[NodeInfo] = []
        for node_id, value in (raw or {}).items():
            nid = node_id.decode() if isinstance(node_id, bytes) else str(node_id)
            text = value.decode() if isinstance(value, bytes) else str(value)
            try:
                data: Dict[str, Any] = json.loads(text)
            except (TypeError, ValueError):
                data = {}
            alive = bool(await self.redis.exists(self.keys.node_hb(nid)))
            nodes.append(
                NodeInfo(
                    node_id=nid,
                    version=str(data.get("version", "")),
                    concurrency=int(data.get("concurrency", 0) or 0),
                    started_at=str(data.get("started_at", "")),
                    role=str(data.get("role", "worker")),
                    alive=alive,
                )
            )
        nodes.sort(key=lambda n: n.node_id)
        return nodes

    def stop(self) -> None:
        self._stop.set()
