from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class LeaderInfo(BaseModel):
    node_id: str = ""
    term: int = 0
    lease_ttl_ms: int = -2
    alive: bool = False


class Overview(BaseModel):
    generated_at: float
    redis_ok: bool = True
    refresh_interval: int = 2
    leader: LeaderInfo
    nodes_total: int = 0
    nodes_online: int = 0
    nodes_offline: int = 0
    active_tasks: int = 0
    status_counts: Dict[str, int] = Field(default_factory=dict)
    dlq_length: int = 0
    history_total: int = 0
    stats: Dict[str, int] = Field(default_factory=dict)


class NodeView(BaseModel):
    node_id: str
    role: str = "follower"
    alive: bool = False
    is_leader: bool = False
    registered_role: str = "worker"
    hostname: str = ""
    version: str = ""
    concurrency: int = 0
    heartbeat_ttl_ms: int = -2
    started_at: str = ""
    current_tasks: int = 0
    utilization: float = 0.0


class NodesResponse(BaseModel):
    generated_at: float
    leader_node_id: str = ""
    term: int = 0
    nodes: List[NodeView] = Field(default_factory=list)


class TaskView(BaseModel):
    id: str
    kind: str = "item"
    parent_id: str = ""
    index: int = 0
    total_items: int = 0
    url: str = ""
    platform: str = ""
    status: str = ""
    phase: str = ""
    title: str = ""
    quality: str = ""
    attempts: int = 0
    max_attempts: int = 3
    worker_id: str = ""
    progress: Dict[str, Any] = Field(default_factory=dict)
    percent: float = 0.0
    speed: Optional[float] = None
    eta: Optional[int] = None
    downloaded: Optional[int] = None
    total: Optional[int] = None
    lease_ttl_ms: int = -2
    created_at: str = ""
    started_at: str = ""
    updated_at: str = ""
    error: str = ""


class NodeTasksResponse(BaseModel):
    generated_at: float
    node: NodeView
    tasks: List[TaskView] = Field(default_factory=list)


class StreamGroupInfo(BaseModel):
    name: str
    consumers: int = 0
    pending: int = 0
    last_delivered_id: str = ""
    entries_read: Optional[int] = None
    lag: Optional[int] = None


class StreamConsumerInfo(BaseModel):
    name: str
    pending: int = 0
    idle_ms: int = 0
    inactive_ms: Optional[int] = None


class StreamInfo(BaseModel):
    length: int = 0
    group: Optional[StreamGroupInfo] = None
    consumers: List[StreamConsumerInfo] = Field(default_factory=list)
    pending_detail: Optional[Dict[str, Any]] = None


class DlqEntry(BaseModel):
    message_id: str = ""
    task_id: str = ""
    error: str = ""
    finished_at: str = ""


class DlqInfo(BaseModel):
    length: int = 0
    recent: List[DlqEntry] = Field(default_factory=list)


class QueueResponse(BaseModel):
    generated_at: float
    status_counts: Dict[str, int] = Field(default_factory=dict)
    total_active: int = 0
    waiting: List[TaskView] = Field(default_factory=list)
    stream: StreamInfo = Field(default_factory=StreamInfo)
    dlq: DlqInfo = Field(default_factory=DlqInfo)


class HistoryItem(BaseModel):
    id: str
    kind: str = "item"
    parent_id: str = ""
    status: str = ""
    url: str = ""
    platform: str = ""
    title: str = ""
    quality: str = ""
    error: str = ""
    channel_id: str = ""
    result_message_id: str = ""
    created_at: str = ""
    finished_at: str = ""


class HistoryResponse(BaseModel):
    generated_at: float
    page: int = 0
    page_size: int = 20
    total: int = 0
    total_pages: int = 0
    items: List[HistoryItem] = Field(default_factory=list)


class StatsResponse(BaseModel):
    generated_at: float
    stats: Dict[str, int] = Field(default_factory=dict)
    active_tasks: int = 0
    history_total: int = 0
    dlq_length: int = 0
