from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from vdl.config import Settings
from vdl.core.keys import Keys
from vdl.core.logging import get_logger
from vdl.core.models import (
    ErrorCode,
    NON_RETRYABLE_ERRORS,
    TaskKind,
    TaskRecord,
    TaskStatus,
)
from vdl.core.quality import (
    Candidate,
    next_candidate,
    pick_initial_candidate,
    rank_candidates,
)
from vdl.core.settings import SettingsStore
from vdl.core.cookies import (
    CookieStore,
    cookie_invalid_message,
    cookie_missing_message,
)
from vdl.core.task_store import TaskStore
from vdl.worker import cleanup, downloader
from vdl.worker.uploader import TelethonUploader, UploadCancelled

TOO_LARGE_MESSAGE = "文件超过 2GB 上限，降级后仍无法满足，已拒绝下载"


class WorkerConsumer:
    """Consumes tasks from the Redis stream on every node (including Leader)."""

    def __init__(
        self,
        redis: Any,
        keys: Keys,
        store: TaskStore,
        settings_store: SettingsStore,
        cookie_store: CookieStore,
        uploader: TelethonUploader,
        config: Settings,
    ) -> None:
        self.redis = redis
        self.keys = keys
        self.store = store
        self.settings_store = settings_store
        self.cookie_store = cookie_store
        self.uploader = uploader
        self.config = config
        self.node_id = config.node.id
        self.concurrency = max(1, config.node.concurrency)
        self.download_dir = config.node.download_dir
        self.max_items = config.platforms.max_playlist_items
        self.max_filesize = config.max_filesize_bytes
        self.max_downgrade = config.download.max_downgrade_attempts
        self.proxy = config.download.proxy
        self.pot_provider_url = config.download.pot_provider_url
        self.lease_ttl = config.node.lease_ttl
        self.log = get_logger("vdl.worker")
        self._stop = asyncio.Event()
        self._in_flight: Dict[str, asyncio.Task] = {}
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    # ---------- lifecycle ----------
    async def _ensure_group(self) -> None:
        try:
            await self.redis.xgroup_create(
                self.keys.tasks_stream, Keys.GROUP, id="0", mkstream=True
            )
        except Exception as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    async def run(self) -> None:
        self._loop = asyncio.get_running_loop()
        await self._ensure_group()
        self.log.info(
            "worker_started", node_id=self.node_id, concurrency=self.concurrency
        )
        while not self._stop.is_set():
            if len(self._in_flight) >= self.concurrency:
                await asyncio.sleep(0.1)
                continue
            try:
                response = await self.redis.xreadgroup(
                    Keys.GROUP,
                    self.node_id,
                    {self.keys.tasks_stream: ">"},
                    count=1,
                    block=3000,
                )
            except asyncio.CancelledError:
                break
            except Exception as exc:  # pragma: no cover - redis hiccup
                self.log.warning("stream_read_error", error=str(exc))
                await asyncio.sleep(1)
                continue
            if not response:
                continue
            for _stream, messages in response:
                for msg_id, fields in messages:
                    await self.redis.xack(
                        self.keys.tasks_stream, Keys.GROUP, msg_id
                    )
                    task_id = self._extract_task_id(fields)
                    if not task_id:
                        continue
                    task = asyncio.create_task(self._handle_task(task_id))
                    self._in_flight[task_id] = task
                    task.add_done_callback(
                        lambda _t, tid=task_id: self._in_flight.pop(tid, None)
                    )
        if self._in_flight:
            await asyncio.gather(*self._in_flight.values(), return_exceptions=True)

    @staticmethod
    def _extract_task_id(fields: Any) -> Optional[str]:
        if not isinstance(fields, dict):
            return None
        for key, value in fields.items():
            k = key.decode() if isinstance(key, bytes) else str(key)
            if k == "task_id":
                return value.decode() if isinstance(value, bytes) else str(value)
        return None

    async def stop(self) -> None:
        self._stop.set()

    # ---------- task execution ----------
    async def _handle_task(self, task_id: str) -> None:
        claimed = await self.store.claim(task_id, self.node_id)
        if not claimed:
            # Task may have been canceled while queued; finalize if no owner exists.
            if await self.redis.exists(self.keys.task_cancel(task_id)) and not await self.redis.exists(
                self.keys.task_lease(task_id)
            ):
                task = await self.store.get_task(task_id)
                if task and task.status in (
                    TaskStatus.QUEUED.value,
                    TaskStatus.EXPANDING.value,
                ):
                    await self.store.cancel_finalize(task_id)
                    await self.store.bump_stats("canceled")
            return

        abort_event = threading.Event()
        lease_task = asyncio.create_task(self._renew_loop(task_id, abort_event))
        watcher = asyncio.create_task(self._watch_cancel(task_id, abort_event))
        try:
            task = await self.store.get_task(task_id)
            if task is None:
                return
            if task.kind == TaskKind.BATCH.value:
                await self._handle_batch(task, abort_event)
            else:
                await self._handle_item(task, abort_event)
        except Exception as exc:  # pragma: no cover - defensive
            self.log.exception("task_unhandled_error", task_id=task_id, error=str(exc))
            try:
                await self.store.fail(
                    task_id, "internal error: %s" % str(exc)[:200], worker_id=self.node_id
                )
            except Exception:
                pass
        finally:
            watcher.cancel()
            lease_task.cancel()
            await asyncio.gather(watcher, lease_task, return_exceptions=True)
            try:
                await self.store.release_lease(task_id, self.node_id)
            except Exception:
                pass

    async def _renew_loop(self, task_id: str, abort_event: threading.Event) -> None:
        interval = max(self.lease_ttl // 3, 5)
        while not self._stop.is_set():
            await asyncio.sleep(interval)
            try:
                ok = await self.store.renew_lease(task_id, self.node_id)
            except Exception as exc:  # pragma: no cover
                self.log.warning("lease_renew_error", task_id=task_id, error=str(exc))
                continue
            if not ok:
                self.log.info("lease_lost", task_id=task_id)
                abort_event.set()
                return

    async def _watch_cancel(self, task_id: str, abort_event: threading.Event) -> None:
        while not self._stop.is_set():
            try:
                if await self.redis.exists(self.keys.task_cancel(task_id)):
                    abort_event.set()
                    return
            except Exception:  # pragma: no cover
                pass
            await asyncio.sleep(1)

    async def _is_cancel_requested(self, task_id: str) -> bool:
        try:
            return bool(await self.redis.exists(self.keys.task_cancel(task_id)))
        except Exception:
            return False

    def _task_dir(self, task_id: str) -> str:
        return os.path.join(self.download_dir, task_id)

    async def _prepare_cookies(self, task: TaskRecord) -> Tuple[Optional[str], str]:
        content = await self.cookie_store.get(task.platform)
        if not content:
            return None, ""
        task_dir = self._task_dir(task.id)
        os.makedirs(task_dir, exist_ok=True)
        path = os.path.join(task_dir, "cookies.txt")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(content)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        status = await self.cookie_store.status(task.platform)
        version = str(status.get("version", ""))
        await self.store.set_fields(task.id, cookie_version=version)
        return path, version

    async def _handle_batch(self, task: TaskRecord, abort_event: threading.Event) -> None:
        task_id = task.id
        cookies_path, _ = await self._prepare_cookies(task)
        if abort_event.is_set() or await self._is_cancel_requested(task_id):
            await self.store.cancel_finalize(task_id, worker_id=self.node_id)
            await self.store.bump_stats("canceled")
            return
        loop = asyncio.get_running_loop()
        try:
            meta, entries, truncated = await loop.run_in_executor(
                None,
                lambda: downloader.expand_entries(
                    task.url,
                    cookies_path=cookies_path,
                    proxy=self.proxy,
                    max_items=self.max_items,
                    pot_provider_url=self.pot_provider_url,
                ),
            )
        except Exception as exc:
            code = downloader.classify_download_error(exc)
            await self._handle_failure(task, str(exc), code)
            return
        finally:
            cleanup.remove_task_dir(self.download_dir, task_id, reason="batch_expanded")

        if not entries:
            await self.store.fail(
                task_id, "未找到可下载的条目", worker_id=self.node_id
            )
            await self.store.bump_stats("failed")
            return
        if truncated:
            meta["truncated"] = True
        await self.store.set_meta(task_id, meta)
        await self.store.create_items(task, entries, term=task.term)
        self.log.info(
            "batch_expanded",
            task_id=task_id,
            total=len(entries),
            truncated=truncated,
        )

    async def _handle_item(self, task: TaskRecord, abort_event: threading.Event) -> None:
        task_id = task.id
        cookies_path, _ = await self._prepare_cookies(task)
        quality = await self.settings_store.get_quality()
        await self.store.set_fields(task_id, quality_requested=quality)
        if abort_event.is_set() or await self._is_cancel_requested(task_id):
            await self.store.cancel_finalize(task_id, worker_id=self.node_id)
            await self.store.bump_stats("canceled")
            return

        loop = asyncio.get_running_loop()
        try:
            info = await loop.run_in_executor(
                None,
                lambda: downloader.probe(
                    task.url,
                    cookies_path=cookies_path,
                    proxy=self.proxy,
                    pot_provider_url=self.pot_provider_url,
                ),
            )
        except Exception as exc:
            code = downloader.classify_download_error(exc)
            await self._handle_failure(task, str(exc), code)
            cleanup.remove_task_dir(self.download_dir, task_id, reason="probe_failed")
            return

        formats = info.get("formats") or []
        candidates = rank_candidates(formats, quality)
        initial, downgraded = pick_initial_candidate(candidates, self.max_filesize)
        if initial is None:
            await self.store.fail(
                task_id,
                "%s: %s" % (ErrorCode.TOO_LARGE.value, TOO_LARGE_MESSAGE),
                worker_id=self.node_id,
            )
            await self.store.bump_stats("failed")
            cleanup.remove_task_dir(self.download_dir, task_id, reason="too_large")
            return

        candidate: Candidate = initial
        downgrade_attempts = 0
        result: Optional[Dict[str, Any]] = None
        task_dir = self._task_dir(task_id)

        while True:
            if abort_event.is_set() or await self._is_cancel_requested(task_id):
                await self._abort_task(task)
                cleanup.remove_task_dir(self.download_dir, task_id, reason="canceled")
                return
            progress_cb = self._make_progress_cb(task_id)
            try:
                result = await loop.run_in_executor(
                    None,
                    lambda c=candidate: downloader.download_candidate(
                        task.url,
                        c,
                        task_dir,
                        max_filesize=self.max_filesize,
                        cookies_path=cookies_path,
                        proxy=self.proxy,
                        progress_cb=progress_cb,
                        cancel_event=abort_event,
                        pot_provider_url=self.pot_provider_url,
                    ),
                )
                break
            except downloader.TooLargeError as exc:
                self.log.info(
                    "candidate_too_large",
                    task_id=task_id,
                    format_id=candidate.format_id,
                    error=str(exc),
                )
                self._delete_downloads(task_dir)
                nxt = next_candidate(candidates, candidate)
                if nxt is not None and downgrade_attempts < self.max_downgrade:
                    candidate = nxt
                    downgrade_attempts += 1
                    downgraded = True
                    continue
                await self.store.fail(
                    task_id,
                    "%s: %s" % (ErrorCode.TOO_LARGE.value, TOO_LARGE_MESSAGE),
                    worker_id=self.node_id,
                )
                await self.store.bump_stats("failed")
                cleanup.remove_task_dir(self.download_dir, task_id, reason="too_large")
                return
            except downloader.CookieInvalidError as exc:
                await self._handle_failure(
                    task, str(exc), ErrorCode.COOKIE_INVALID.value
                )
                cleanup.remove_task_dir(self.download_dir, task_id, reason="cookie_invalid")
                return
            except downloader.DownloadCancelled:
                await self._abort_task(task)
                cleanup.remove_task_dir(self.download_dir, task_id, reason="canceled")
                return
            except Exception as exc:
                code = downloader.classify_download_error(exc)
                if code == ErrorCode.TOO_LARGE.value:
                    # Should be wrapped as TooLargeError, but guard anyway.
                    self._delete_downloads(task_dir)
                    nxt = next_candidate(candidates, candidate)
                    if nxt is not None and downgrade_attempts < self.max_downgrade:
                        candidate = nxt
                        downgrade_attempts += 1
                        downgraded = True
                        continue
                    await self.store.fail(
                        task_id,
                        "%s: %s" % (ErrorCode.TOO_LARGE.value, TOO_LARGE_MESSAGE),
                        worker_id=self.node_id,
                    )
                    await self.store.bump_stats("failed")
                else:
                    await self._handle_failure(task, str(exc), code)
                cleanup.remove_task_dir(self.download_dir, task_id, reason="download_failed")
                return

        if result is None:
            await self.store.fail(task_id, "unknown download failure", worker_id=self.node_id)
            await self.store.bump_stats("failed")
            cleanup.remove_task_dir(self.download_dir, task_id, reason="unknown")
            return

        selected_height = result.get("height")
        meta = {
            "title": result.get("title") or info.get("title") or "",
            "duration": result.get("duration"),
            "thumbnail": result.get("thumbnail") or "",
            "extractor": result.get("extractor") or info.get("extractor_key") or "",
            "filesize": result.get("filesize"),
            "filesize_approx": candidate.estimated_size,
            "quality_requested": quality,
            "quality_selected": "%sp" % selected_height if selected_height else "unknown",
            "width": result.get("width"),
            "height": selected_height,
            "format_id": result.get("format_id") or candidate.format_id,
            "downgraded": bool(downgraded),
        }
        await self.store.set_meta(task_id, meta)
        await self.store.set_fields(
            task_id, status=TaskStatus.UPLOADING.value, file_path=result["path"]
        )

        caption = meta["title"] or "video"
        if downgraded:
            caption = "%s\n(原清晰度超过 2GB，已降级为 %s)" % (
                caption,
                meta["quality_selected"],
            )

        async def upload_progress(sent: int, total: int) -> None:
            percent = (sent / total * 100.0) if total else 0.0
            try:
                await self.store.update_progress(
                    task_id,
                    self.node_id,
                    {
                        "stage": "uploading",
                        "node_id": self.node_id,
                        "percent": round(percent, 1),
                        "downloaded": int(sent),
                        "total": int(total),
                    },
                )
            except Exception:
                pass

        try:
            upload_result = await self.uploader.upload(
                result["path"],
                caption=caption,
                progress_cb=upload_progress,
                cancel_event=abort_event,
                width=result.get("width"),
                height=result.get("height") or selected_height,
                duration=result.get("duration") or meta.get("duration"),
            )
        except UploadCancelled:
            await self._abort_task(task)
            cleanup.remove_task_dir(self.download_dir, task_id, reason="upload_canceled")
            return
        except Exception as exc:
            self.log.warning(
                "upload_failed", task_id=task_id, error=str(exc)
            )
            cleanup.remove_task_dir(self.download_dir, task_id, reason="upload_failed")
            if await self._is_cancel_requested(task_id):
                await self.store.cancel_finalize(task_id, worker_id=self.node_id)
                await self.store.bump_stats("canceled")
            elif task.attempts < task.max_attempts:
                await self.store.requeue(
                    task_id, self.node_id, "upload failed: %s" % str(exc)[:200]
                )
            else:
                await self.store.fail(
                    task_id, "upload failed: %s" % str(exc)[:200], worker_id=self.node_id
                )
                await self.store.bump_stats("failed")
            return

        # Upload succeeded: delete the local file immediately (design doc v0.7).
        cleanup.delete_file(result["path"], reason="upload_success")
        completed = await self.store.complete(
            task_id,
            self.node_id,
            str(upload_result.message_id),
            upload_result.document_id,
        )
        if completed:
            await self.store.bump_stats("completed")
        cleanup.remove_task_dir(self.download_dir, task_id, reason="completed")
        self.log.info(
            "task_completed",
            task_id=task_id,
            message_id=upload_result.message_id,
            downgraded=downgraded,
            quality=meta["quality_selected"],
        )

    def _make_progress_cb(self, task_id: str):
        last = {"ts": 0.0}

        def cb(progress: Dict[str, Any]) -> None:
            now = time.monotonic()
            if now - last["ts"] < 1.0:
                return
            last["ts"] = now
            loop = self._loop
            if loop is None or loop.is_closed():
                return
            payload = dict(progress or {})
            payload.setdefault("node_id", self.node_id)
            try:
                asyncio.run_coroutine_threadsafe(
                    self.store.update_progress(task_id, self.node_id, payload), loop
                )
            except RuntimeError:
                pass

        return cb

    def _delete_downloads(self, task_dir: str) -> None:
        """Delete downloaded media but keep cookies.txt for retries/downgrades."""
        if not os.path.isdir(task_dir):
            return
        for name in os.listdir(task_dir):
            if name == "cookies.txt":
                continue
            cleanup.delete_file(os.path.join(task_dir, name), reason="too_large")

    async def _abort_task(self, task: TaskRecord) -> None:
        if await self._is_cancel_requested(task.id):
            await self.store.cancel_finalize(task.id, worker_id=self.node_id)
            await self.store.bump_stats("canceled")
        else:
            # Lease lost or external abort: put the task back for another worker.
            await self.store.requeue(
                task.id,
                self.node_id,
                "worker aborted",
                status=(
                    TaskStatus.EXPANDING.value
                    if task.kind == TaskKind.BATCH.value
                    else TaskStatus.QUEUED.value
                ),
            )

    async def _handle_failure(self, task: TaskRecord, message: str, code: str) -> None:
        detail = (message or "").strip()
        if code == ErrorCode.COOKIE_INVALID.value:
            status = await self.cookie_store.status(task.platform)
            if not status.get("configured"):
                code = ErrorCode.COOKIE_MISSING.value
                guidance = cookie_missing_message(task.platform)
            else:
                guidance = cookie_invalid_message(task.platform)
            error = "%s: %s" % (code, guidance)
            if detail:
                error += "（详情: %s）" % detail[:160]
        else:
            error = "%s: %s" % (code, detail[:400])
        if code in NON_RETRYABLE_ERRORS:
            await self.store.fail(task.id, error, worker_id=self.node_id)
            await self.store.bump_stats("failed")
            return
        if task.attempts < task.max_attempts:
            status = (
                TaskStatus.EXPANDING.value
                if task.kind == TaskKind.BATCH.value
                else TaskStatus.QUEUED.value
            )
            await self.store.requeue(
                task.id, self.node_id, error, status=status
            )
        else:
            await self.store.fail(task.id, error, worker_id=self.node_id)
            await self.store.bump_stats("failed")
