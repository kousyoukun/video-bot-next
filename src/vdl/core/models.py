from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Optional


class TaskKind(str, Enum):
    BATCH = "batch"
    ITEM = "item"


class TaskStatus(str, Enum):
    QUEUED = "queued"
    EXPANDING = "expanding"
    RUNNING = "running"
    UPLOADING = "uploading"
    COMPLETED = "completed"
    PARTIAL = "partial"
    FAILED = "failed"
    CANCELED = "canceled"


TERMINAL_STATUSES = {
    TaskStatus.COMPLETED.value,
    TaskStatus.PARTIAL.value,
    TaskStatus.FAILED.value,
    TaskStatus.CANCELED.value,
}


class ErrorCode(str, Enum):
    TOO_LARGE = "too_large"
    COOKIE_MISSING = "cookie_missing"
    COOKIE_INVALID = "cookie_invalid"
    NETWORK = "network"
    UNSUPPORTED = "unsupported"
    CANCELED = "canceled"
    UNKNOWN = "unknown"


NON_RETRYABLE_ERRORS = {
    ErrorCode.TOO_LARGE.value,
    ErrorCode.COOKIE_MISSING.value,
    ErrorCode.COOKIE_INVALID.value,
    ErrorCode.UNSUPPORTED.value,
    ErrorCode.CANCELED.value,
}


class Platform(str, Enum):
    YOUTUBE = "youtube"
    X = "x"


@dataclass
class TaskRecord:
    id: str
    kind: str = TaskKind.ITEM.value
    parent_id: str = ""
    index: int = 0
    total_items: int = 0
    url: str = ""
    platform: str = ""
    chat_id: str = ""
    message_id: str = ""
    channel_id: str = ""
    user_id: str = ""
    source: str = "telegram"
    status: str = TaskStatus.QUEUED.value
    attempts: int = 0
    max_attempts: int = 3
    worker_id: str = ""
    term: str = ""
    cookie_version: str = ""
    quality_requested: str = ""
    progress: Dict[str, Any] = field(default_factory=dict)
    meta: Dict[str, Any] = field(default_factory=dict)
    file_path: str = ""
    result_message_id: str = ""
    result_document_id: str = ""
    error: str = ""
    created_at: str = ""
    started_at: str = ""
    updated_at: str = ""
    finished_at: str = ""

    @classmethod
    def from_hash(cls, task_id: str, data: Dict[str, str]) -> "TaskRecord":
        def _int(name: str, default: int = 0) -> int:
            try:
                return int(data.get(name, default) or default)
            except (TypeError, ValueError):
                return default

        def _json(name: str) -> Dict[str, Any]:
            raw = data.get(name) or "{}"
            try:
                value = json.loads(raw)
                return value if isinstance(value, dict) else {}
            except (TypeError, ValueError):
                return {}

        return cls(
            id=task_id,
            kind=data.get("kind", TaskKind.ITEM.value),
            parent_id=data.get("parent_id", ""),
            index=_int("index"),
            total_items=_int("total_items"),
            url=data.get("url", ""),
            platform=data.get("platform", ""),
            chat_id=data.get("chat_id", ""),
            message_id=data.get("message_id", ""),
            channel_id=data.get("channel_id", ""),
            user_id=data.get("user_id", ""),
            source=data.get("source", "telegram") or "telegram",
            status=data.get("status", TaskStatus.QUEUED.value),
            attempts=_int("attempts"),
            max_attempts=_int("max_attempts", 3),
            worker_id=data.get("worker_id", ""),
            term=data.get("term", ""),
            cookie_version=data.get("cookie_version", ""),
            quality_requested=data.get("quality_requested", ""),
            progress=_json("progress"),
            meta=_json("meta"),
            file_path=data.get("file_path", ""),
            result_message_id=data.get("result_message_id", ""),
            result_document_id=data.get("result_document_id", ""),
            error=data.get("error", ""),
            created_at=data.get("created_at", ""),
            started_at=data.get("started_at", ""),
            updated_at=data.get("updated_at", ""),
            finished_at=data.get("finished_at", ""),
        )

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL_STATUSES


@dataclass
class NodeInfo:
    node_id: str
    hostname: str = ""
    version: str = ""
    concurrency: int = 0
    started_at: str = ""
    role: str = "worker"
    alive: bool = True
    last_seen: Optional[str] = None
