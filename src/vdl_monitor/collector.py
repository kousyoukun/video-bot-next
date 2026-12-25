from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Optional, Tuple

from vdl.core.keys import Keys
from vdl.core.models import TaskRecord, TaskStatus
from vdl_monitor.models import (
    DlqEntry,
    DlqInfo,
    HistoryItem,
    HistoryResponse,
    LeaderInfo,
    NodeTasksResponse,
    NodesResponse,
    NodeView,
    Overview,
    QueueResponse,
    StatsResponse,
    StreamConsumerInfo,
    StreamGroupInfo,
    StreamInfo,
    TaskView,
)

EXECUTING_STATUSES = {
    TaskStatus.EXPANDING.value,
    TaskStatus.RUNNING.value,
    TaskStatus.UPLOADING.value,
}
WAITING_STATUSES = {
    TaskStatus.QUEUED.value,
    TaskStatus.EXPANDING.value,
}
STATUS_ORDER = ["queued", "expanding", "running", "uploading"]


class NodeNotFoundError(LookupError):
    def __init__(self, node_id: str) -> None:
        super().__init__(node_id)
        self.node_id = node_id


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def _int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _optional_int(value: Any) -> Optional[int]:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _optional_float(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _decode_hash(data: Any) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for key, value in (data or {}).items():
        out[_text(key)] = _text(value)
    return out


def _is_alive(ttl_ms: int) -> bool:
    # PTTL: -2 表示 key 不存在，-1 表示存在但未设置过期时间。
    return ttl_ms > 0 or ttl_ms == -1


def _phase(task: TaskRecord) -> str:
    progress = task.progress or {}
    if task.status == TaskStatus.UPLOADING.value or progress.get("stage") == "uploading":
        return "uploading"
    if task.status == TaskStatus.EXPANDING.value:
        return "expanding"
    stage = _text(progress.get("stage"))
    if stage in ("downloading", "merging"):
        return stage
    if task.status == TaskStatus.RUNNING.value:
        return "running"
    return task.status or "unknown"


def _task_view(task: TaskRecord, lease_ttl_ms: int = -2) -> TaskView:
    progress = task.progress or {}
    meta = task.meta or {}
    percent = _optional_float(progress.get("percent"))
    if percent is None and task.status in (
        TaskStatus.EXPANDING.value,
        TaskStatus.QUEUED.value,
    ):
        percent = 0.0
    return TaskView(
        id=task.id,
        kind=task.kind,
        parent_id=task.parent_id,
        index=task.index,
        total_items=task.total_items,
        url=task.url,
        platform=task.platform,
        status=task.status,
        phase=_phase(task),
        title=_text(meta.get("title")),
        quality=_text(meta.get("quality_selected")),
        attempts=task.attempts,
        max_attempts=task.max_attempts,
        worker_id=task.worker_id,
        progress=progress,
        percent=percent if percent is not None else 0.0,
        speed=_optional_float(progress.get("speed")),
        eta=_optional_int(progress.get("eta")),
        downloaded=_optional_int(progress.get("downloaded")),
        total=_optional_int(progress.get("total")),
        lease_ttl_ms=lease_ttl_ms,
        created_at=task.created_at,
        started_at=task.started_at,
        updated_at=task.updated_at,
        error=task.error,
    )


class MonitorCollector:
    """只读聚合 Redis 中的集群状态、节点、任务与队列信息。"""

    def __init__(self, redis: Any, keys: Keys) -> None:
        self.redis = redis
        self.keys = keys

    # ---------- 基础读取 ----------
    async def ping(self) -> bool:
        return bool(await self.redis.ping())

    async def _load_active_tasks(self) -> Tuple[List[TaskRecord], Dict[str, int]]:
        raw_ids = await self.redis.smembers(self.keys.tasks_active)
        ids = sorted({_text(item) for item in (raw_ids or []) if _text(item)})
        if not ids:
            return [], {}
        pipe = self.redis.pipeline()
        for task_id in ids:
            pipe.hgetall(self.keys.task(task_id))
            pipe.pttl(self.keys.task_lease(task_id))
        rows = await pipe.execute()
        tasks: List[TaskRecord] = []
        leases: Dict[str, int] = {}
        for idx, task_id in enumerate(ids):
            row = rows[idx * 2]
            lease_ttl = _int(rows[idx * 2 + 1], -2)
            leases[task_id] = lease_ttl
            if row:
                tasks.append(TaskRecord.from_hash(task_id, _decode_hash(row)))
        return tasks, leases

    async def _load_leader(self) -> Dict[str, Any]:
        raw_node = await self.redis.get(self.keys.leader)
        pipe = self.redis.pipeline()
        pipe.pttl(self.keys.leader)
        pipe.get(self.keys.leader_term)
        ttl_raw, term_raw = await pipe.execute()
        return {
            "node_id": _text(raw_node),
            "term": _int(_text(term_raw), 0),
            "lease_ttl_ms": _int(ttl_raw, -2),
        }

    async def _load_nodes(self) -> List[Dict[str, Any]]:
        raw = await self.redis.hgetall(self.keys.nodes)
        entries: List[Tuple[str, Dict[str, Any]]] = []
        for key, value in (raw or {}).items():
            node_id = _text(key)
            try:
                data = json.loads(_text(value) or "{}")
                if not isinstance(data, dict):
                    data = {}
            except (TypeError, ValueError):
                data = {}
            entries.append((node_id, data))
        if not entries:
            return []
        pipe = self.redis.pipeline()
        for node_id, _ in entries:
            pipe.pttl(self.keys.node_hb(node_id))
        ttls = await pipe.execute()
        nodes: List[Dict[str, Any]] = []
        for (node_id, data), ttl_raw in zip(entries, ttls):
            nodes.append(
                {
                    "node_id": node_id,
                    "data": data,
                    "heartbeat_ttl_ms": _int(ttl_raw, -2),
                }
            )
        nodes.sort(key=lambda item: item["node_id"])
        return nodes

    async def _get_stats(self) -> Dict[str, int]:
        raw = await self.redis.hgetall(self.keys.stats)
        stats: Dict[str, int] = {}
        for key, value in (raw or {}).items():
            stats[_text(key)] = _int(_text(value), 0)
        return stats

    def _node_view(
        self,
        node: Dict[str, Any],
        leader_node_id: str,
        tasks: List[TaskRecord],
        leases: Dict[str, int],
    ) -> NodeView:
        node_id = node["node_id"]
        data = node.get("data") or {}
        hb_ttl = node.get("heartbeat_ttl_ms", -2)
        alive = _is_alive(hb_ttl)
        is_leader = bool(leader_node_id and node_id == leader_node_id)
        if not alive:
            role = "offline"
        elif is_leader:
            role = "leader"
        else:
            role = "follower"
        concurrency = _int(data.get("concurrency"), 0)
        current = [
            task
            for task in tasks
            if task.worker_id == node_id
            and task.status in EXECUTING_STATUSES
            and leases.get(task.id, -2) > 0
        ]
        utilization = 0.0
        if concurrency > 0:
            utilization = round(min(len(current) / concurrency, 1.0), 3)
        return NodeView(
            node_id=node_id,
            role=role,
            alive=alive,
            is_leader=is_leader,
            registered_role=_text(data.get("role")) or "worker",
            hostname=_text(data.get("hostname")),
            version=_text(data.get("version")),
            concurrency=concurrency,
            heartbeat_ttl_ms=hb_ttl,
            started_at=_text(data.get("started_at")),
            current_tasks=len(current),
            utilization=utilization,
        )

    @staticmethod
    def _status_counts(tasks: List[TaskRecord]) -> Dict[str, int]:
        counts: Dict[str, int] = {status: 0 for status in STATUS_ORDER}
        for task in tasks:
            counts[task.status] = counts.get(task.status, 0) + 1
        return counts

    # ---------- 对外聚合接口 ----------
    async def collect_overview(self, refresh_interval: int = 2) -> Overview:
        leader = await self._load_leader()
        nodes = await self._load_nodes()
        tasks, _ = await self._load_active_tasks()
        dlq_length = _int(await self.redis.xlen(self.keys.tasks_dlq), 0)
        stats = await self._get_stats()
        history_total = _int(await self.redis.zcard(self.keys.history), 0)

        alive_ids = {
            node["node_id"]
            for node in nodes
            if _is_alive(node.get("heartbeat_ttl_ms", -2))
        }
        online = len(alive_ids)
        leader_node = leader["node_id"]
        return Overview(
            generated_at=time.time(),
            redis_ok=True,
            refresh_interval=max(1, int(refresh_interval or 2)),
            leader=LeaderInfo(
                node_id=leader_node,
                term=leader["term"],
                lease_ttl_ms=leader["lease_ttl_ms"],
                alive=bool(leader_node and leader_node in alive_ids),
            ),
            nodes_total=len(nodes),
            nodes_online=online,
            nodes_offline=len(nodes) - online,
            active_tasks=len(tasks),
            status_counts=self._status_counts(tasks),
            dlq_length=dlq_length,
            history_total=history_total,
            stats=stats,
        )

    async def collect_nodes(self) -> NodesResponse:
        leader = await self._load_leader()
        nodes = await self._load_nodes()
        tasks, leases = await self._load_active_tasks()
        leader_node = leader["node_id"]
        views = [
            self._node_view(node, leader_node, tasks, leases) for node in nodes
        ]
        return NodesResponse(
            generated_at=time.time(),
            leader_node_id=leader_node,
            term=leader["term"],
            nodes=views,
        )

    async def collect_node_tasks(self, node_id: str) -> NodeTasksResponse:
        leader = await self._load_leader()
        nodes = await self._load_nodes()
        tasks, leases = await self._load_active_tasks()
        leader_node = leader["node_id"]
        node = next((item for item in nodes if item["node_id"] == node_id), None)
        if node is None:
            raise NodeNotFoundError(node_id)
        view = self._node_view(node, leader_node, tasks, leases)
        assigned = [
            task
            for task in tasks
            if task.worker_id == node_id
            and task.status in EXECUTING_STATUSES
            and leases.get(task.id, -2) > 0
        ]
        assigned.sort(key=lambda t: (t.started_at or t.created_at, t.id))
        return NodeTasksResponse(
            generated_at=time.time(),
            node=view,
            tasks=[_task_view(task, leases.get(task.id, -2)) for task in assigned],
        )

    async def _stream_info(self) -> StreamInfo:
        stream_key = self.keys.tasks_stream
        length = _int(await self.redis.xlen(stream_key), 0)
        groups_raw: Any = []
        try:
            groups_raw = await self.redis.xinfo_groups(stream_key)
        except Exception:
            groups_raw = []
        group: Optional[StreamGroupInfo] = None
        for raw_group in groups_raw or []:
            item = {_text(k): v for k, v in (raw_group or {}).items()}
            if _text(item.get("name")) != Keys.GROUP:
                continue
            group = StreamGroupInfo(
                name=Keys.GROUP,
                consumers=_int(item.get("consumers"), 0),
                pending=_int(item.get("pending"), 0),
                last_delivered_id=_text(item.get("last-delivered-id")),
                entries_read=_optional_int(item.get("entries-read")),
                lag=_optional_int(item.get("lag")),
            )
            break

        consumers: List[StreamConsumerInfo] = []
        if group is not None:
            consumers_raw: Any = []
            try:
                consumers_raw = await self.redis.xinfo_consumers(
                    stream_key, Keys.GROUP
                )
            except Exception:
                consumers_raw = []
            for raw_consumer in consumers_raw or []:
                item = {_text(k): v for k, v in (raw_consumer or {}).items()}
                consumers.append(
                    StreamConsumerInfo(
                        name=_text(item.get("name")),
                        pending=_int(item.get("pending"), 0),
                        idle_ms=_int(item.get("idle"), 0),
                        inactive_ms=_optional_int(item.get("inactive")),
                    )
                )

        pending_detail: Optional[Dict[str, Any]] = None
        if group is not None:
            try:
                raw_pending = await self.redis.xpending(stream_key, Keys.GROUP)
                if isinstance(raw_pending, dict):
                    pending_detail = {}
                    for key, value in raw_pending.items():
                        name = _text(key)
                        if value is None:
                            pending_detail[name] = None
                        elif isinstance(value, (int, float)):
                            pending_detail[name] = value
                        elif isinstance(value, (list, tuple)):
                            pending_detail[name] = [
                                _text(v) if not isinstance(v, (list, tuple)) else [_text(x) for x in v]
                                for v in value
                            ]
                        else:
                            pending_detail[name] = _text(value)
            except Exception:
                pending_detail = None
        return StreamInfo(
            length=length,
            group=group,
            consumers=consumers,
            pending_detail=pending_detail,
        )

    async def _dlq_info(self) -> DlqInfo:
        length = _int(await self.redis.xlen(self.keys.tasks_dlq), 0)
        recent: List[DlqEntry] = []
        try:
            raw_entries = await self.redis.xrevrange(self.keys.tasks_dlq, count=20)
        except Exception:
            raw_entries = []
        for msg_id, fields in raw_entries or []:
            data = _decode_hash(fields)
            recent.append(
                DlqEntry(
                    message_id=_text(msg_id),
                    task_id=data.get("task_id", ""),
                    error=data.get("error", ""),
                    finished_at=data.get("finished_at", ""),
                )
            )
        return DlqInfo(length=length, recent=recent)

    async def collect_queue(self) -> QueueResponse:
        tasks, leases = await self._load_active_tasks()
        waiting = [task for task in tasks if task.status in WAITING_STATUSES]
        waiting.sort(key=lambda t: (t.created_at, t.id))
        return QueueResponse(
            generated_at=time.time(),
            status_counts=self._status_counts(tasks),
            total_active=len(tasks),
            waiting=[_task_view(task, leases.get(task.id, -2)) for task in waiting],
            stream=await self._stream_info(),
            dlq=await self._dlq_info(),
        )

    async def collect_history(self, page: int = 0, page_size: int = 20) -> HistoryResponse:
        page = max(0, int(page))
        page_size = max(1, min(100, int(page_size)))
        total = _int(await self.redis.zcard(self.keys.history), 0)
        start = page * page_size
        end = start + page_size - 1
        ids: List[str] = []
        if total > 0:
            raw_ids = await self.redis.zrevrange(self.keys.history, start, end)
            ids = [_text(item) for item in (raw_ids or []) if _text(item)]
        items: List[HistoryItem] = []
        if ids:
            pipe = self.redis.pipeline()
            for task_id in ids:
                pipe.hgetall(self.keys.task(task_id))
            rows = await pipe.execute()
            for task_id, row in zip(ids, rows):
                if not row:
                    continue
                task = TaskRecord.from_hash(task_id, _decode_hash(row))
                meta = task.meta or {}
                items.append(
                    HistoryItem(
                        id=task.id,
                        kind=task.kind,
                        parent_id=task.parent_id,
                        status=task.status,
                        url=task.url,
                        platform=task.platform,
                        title=_text(meta.get("title")),
                        quality=_text(meta.get("quality_selected")),
                        error=task.error,
                        channel_id=task.channel_id,
                        result_message_id=task.result_message_id,
                        created_at=task.created_at,
                        finished_at=task.finished_at,
                    )
                )
        total_pages = (total + page_size - 1) // page_size if total else 0
        return HistoryResponse(
            generated_at=time.time(),
            page=page,
            page_size=page_size,
            total=total,
            total_pages=total_pages,
            items=items,
        )

    async def collect_stats(self) -> StatsResponse:
        stats = await self._get_stats()
        active = _int(await self.redis.scard(self.keys.tasks_active), 0)
        history_total = _int(await self.redis.zcard(self.keys.history), 0)
        dlq_length = _int(await self.redis.xlen(self.keys.tasks_dlq), 0)
        return StatsResponse(
            generated_at=time.time(),
            stats=stats,
            active_tasks=active,
            history_total=history_total,
            dlq_length=dlq_length,
        )
