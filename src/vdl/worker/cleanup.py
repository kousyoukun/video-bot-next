from __future__ import annotations

import os
import shutil
import time
from typing import Any

from vdl.core.logging import get_logger

log = get_logger("vdl.cleanup")


def delete_file(path: str, reason: str = "cleanup") -> bool:
    """Delete a downloaded file immediately; log warnings on failure."""
    if not path:
        return True
    try:
        if os.path.isdir(path):
            shutil.rmtree(path)
            log.info("download_dir_deleted", path=path, reason=reason)
            return True
        if os.path.exists(path):
            os.remove(path)
            log.info("download_file_deleted", path=path, reason=reason)
        return True
    except OSError as exc:
        log.warning(
            "download_file_delete_failed", path=path, reason=reason, error=str(exc)
        )
        return False


def remove_task_dir(download_dir: str, task_id: str, reason: str = "task_end") -> bool:
    path = os.path.join(download_dir, task_id)
    if not os.path.isdir(path):
        return True
    try:
        shutil.rmtree(path)
        log.info("task_dir_removed", task_id=task_id, reason=reason)
        return True
    except OSError as exc:
        log.warning(
            "task_dir_remove_failed", task_id=task_id, reason=reason, error=str(exc)
        )
        return False


def sweep_orphans(
    download_dir: str, active_ids: Any, max_age_seconds: int = 86400
) -> int:
    """Fallback cleanup for leftover task directories (design doc 6.3/8)."""
    if not os.path.isdir(download_dir):
        return 0
    active = set(active_ids)
    now = time.time()
    removed = 0
    for name in os.listdir(download_dir):
        path = os.path.join(download_dir, name)
        if not os.path.isdir(path) or name in active:
            continue
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            continue
        if now - mtime < max_age_seconds:
            continue
        try:
            shutil.rmtree(path)
            removed += 1
            log.info("orphan_dir_removed", path=path)
        except OSError as exc:
            log.warning("orphan_dir_remove_failed", path=path, error=str(exc))
    return removed
