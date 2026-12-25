from __future__ import annotations


class Keys:
    """Centralised Redis key layout (design doc section 5)."""

    GROUP = "workers"

    def __init__(self, prefix: str = "vdl:") -> None:
        self.prefix = prefix if prefix.endswith(":") else prefix + ":"

    def _k(self, *parts: str) -> str:
        return self.prefix + ":".join(parts)

    @property
    def leader(self) -> str:
        return self._k("leader")

    @property
    def leader_term(self) -> str:
        return self._k("leader", "term")

    @property
    def nodes(self) -> str:
        return self._k("nodes")

    def node_hb(self, node_id: str) -> str:
        return self._k("node", node_id, "hb")

    @property
    def tasks_stream(self) -> str:
        return self._k("tasks", "stream")

    def task(self, task_id: str) -> str:
        return self._k("task", task_id)

    def task_lease(self, task_id: str) -> str:
        return self._k("task", task_id, "lease")

    def task_cancel(self, task_id: str) -> str:
        return self._k("task", task_id, "cancel")

    @property
    def tasks_active(self) -> str:
        return self._k("tasks", "active")

    @property
    def tasks_dlq(self) -> str:
        return self._k("tasks", "dlq")

    def batch_children(self, batch_id: str) -> str:
        return self._k("batch", batch_id, "children")

    def cookies(self, platform: str) -> str:
        return self._k("cookies", platform)

    @property
    def settings(self) -> str:
        return self._k("settings")

    @property
    def history(self) -> str:
        return self._k("history")

    @property
    def stats(self) -> str:
        return self._k("stats")

    @property
    def events(self) -> str:
        return self._k("events")
