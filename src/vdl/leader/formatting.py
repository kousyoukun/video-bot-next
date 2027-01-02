from __future__ import annotations

from typing import List

from vdl.core.models import TaskRecord, TaskStatus


def format_batch_status(batch: TaskRecord, children: List[TaskRecord]) -> str:
    done = sum(1 for c in children if c.status == TaskStatus.COMPLETED.value)
    failed = sum(1 for c in children if c.status == TaskStatus.FAILED.value)
    lines = [
        "[%s] 批次状态: %s" % (batch.id, batch.status),
        "完成 %d / %d，失败 %d" % (done, len(children), failed),
    ]
    for child in sorted(children, key=lambda c: c.index):
        lines.append(
            "%d. %s %s %s"
            % (
                child.index,
                child.id,
                child.status,
                (child.meta or {}).get("title", ""),
            )
        )
    return "\n".join(lines)


def format_history_page(
    tasks: List[TaskRecord], total: int, page: int = 0
) -> str:
    if not tasks:
        return "暂无历史记录"
    lines = ["历史记录（第 %d 页，共 %d 条）" % (page + 1, total)]
    for task in tasks:
        title = (task.meta or {}).get("title", "")
        lines.append("%s | %s | %s %s" % (task.id, task.status, title, task.url))
    return "\n".join(lines)


def format_queue_list(tasks: List[TaskRecord]) -> str:
    if not tasks:
        return "当前没有进行中的任务"
    lines = ["当前任务 %d 个" % len(tasks)]
    for task in tasks:
        lines.append("%s | %s | %s" % (task.id, task.status, task.url))
    return "\n".join(lines)
