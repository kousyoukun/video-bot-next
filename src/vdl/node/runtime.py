from __future__ import annotations

import asyncio
import signal
import time
from typing import Any, List, Optional

import redis.asyncio as aioredis
from redis.asyncio.retry import Retry
from redis.backoff import ExponentialBackoff

from vdl.config import Settings
from vdl.core.cookies import CookieStore
from vdl.core.history import HistoryStore
from vdl.core.keys import Keys
from vdl.core.logging import get_logger
from vdl.core.settings import SettingsStore
from vdl.core.task_store import TaskStore
from vdl.leader.bot import TelegramBot
from vdl.leader.dispatcher import Dispatcher
from vdl.leader.feishu.api import FeishuApi
from vdl.leader.feishu.bot import FeishuBot
from vdl.leader.feishu.handlers import FeishuHandlers
from vdl.leader.feishu.notifier import FeishuNotifier
from vdl.leader.handlers import CommandHandlers
from vdl.leader.notifier import NotifierRouter, TelegramNotifier
from vdl.leader.progress import ProgressReporter
from vdl.leader.reaper import Reaper
from vdl.node.election import LeaderElector
from vdl.node.heartbeat import NodeRegistry
from vdl.worker.consumer import WorkerConsumer
from vdl.worker.uploader import TelethonUploader


class NodeRuntime:
    """Node lifecycle: heartbeat, election, worker runtime and leader components."""

    def __init__(self, config: Settings) -> None:
        self.config = config
        self.node_id = config.node.id
        self.log = get_logger("vdl.runtime")
        self.redis: Any = None
        self.stream_redis: Any = None
        self.keys = Keys(config.redis.key_prefix)
        self._stop = asyncio.Event()
        self._bg_tasks: List[asyncio.Task] = []
        self._leader_tasks: List[asyncio.Task] = []
        self._election_task: Optional[asyncio.Task] = None
        self._progress: Optional[ProgressReporter] = None
        self._reaper: Optional[Reaper] = None
        self._bot: Optional[TelegramBot] = None
        self._feishu: Optional[FeishuBot] = None
        self._notifier: Optional[NotifierRouter] = None
        self._consumer: Optional[WorkerConsumer] = None
        self._elector: Optional[LeaderElector] = None
        self._registry: Optional[NodeRegistry] = None
        self._uploader: Optional[TelethonUploader] = None
        self._become_lock = asyncio.Lock()

    def _build_redis(self, *, socket_timeout: float) -> Any:
        cfg = self.config.redis
        return aioredis.from_url(
            cfg.url,
            password=cfg.password or None,
            decode_responses=True,
            socket_connect_timeout=cfg.socket_connect_timeout,
            socket_timeout=socket_timeout,
            health_check_interval=cfg.health_check_interval,
            max_connections=cfg.max_connections,
            retry_on_timeout=True,
            retry=Retry(
                ExponentialBackoff(cap=1.0, base=0.2),
                retries=max(cfg.retry_attempts, 0),
            ),
        )

    def _build(self) -> None:
        cfg = self.config
        self.redis = self._build_redis(socket_timeout=cfg.redis.socket_timeout)
        # 阻塞式 XREADGROUP 使用独立连接池与更宽松的读超时，避免影响选主/心跳。
        self.stream_redis = self._build_redis(
            socket_timeout=max(cfg.redis.socket_timeout + 5.0, 10.0)
        )
        store = TaskStore(
            self.redis,
            self.keys,
            retention_days=cfg.history.retention_days,
            max_attempts=3,
            lease_ttl=cfg.node.lease_ttl,
        )
        settings_store = SettingsStore(
            self.redis, self.keys, default_quality=cfg.download.quality
        )
        cookie_store = CookieStore(
            self.redis, self.keys, max_bytes=cfg.cookies_max_size_bytes
        )
        history = HistoryStore(
            self.redis,
            self.keys,
            store,
            retention_days=cfg.history.retention_days,
            page_size=10,
        )
        self._registry = NodeRegistry(
            self.redis,
            self.keys,
            node_id=self.node_id,
            concurrency=cfg.node.concurrency,
            interval=cfg.node.heartbeat_interval,
            ttl=max(cfg.node.heartbeat_interval * 3, 15),
        )
        self._elector = LeaderElector(
            self.redis,
            self.keys,
            node_id=self.node_id,
            lease_ttl=cfg.leader.lease_ttl,
            renew_interval=cfg.leader.renew_interval,
            renew_retry_interval=cfg.leader.renew_retry_interval,
            grace_margin=cfg.leader.grace_margin,
            on_become_leader=self._on_become_leader,
            on_lose_leader=self._on_lose_leader,
        )
        dispatcher = Dispatcher(
            self.redis, self.keys, store, settings_store, cookie_store, cfg
        )
        handlers = CommandHandlers(
            store=store,
            cookie_store=cookie_store,
            settings_store=settings_store,
            history=history,
            registry=self._registry,
            dispatcher=dispatcher,
            elector=self._elector,
            config=cfg,
        )
        self._bot = TelegramBot(cfg, handlers)
        self._notifier = NotifierRouter()
        feishu_api = FeishuApi(cfg.feishu.app_id, cfg.feishu.app_secret)
        feishu_handlers = FeishuHandlers(
            store=store,
            history=history,
            dispatcher=dispatcher,
            router=self._notifier,
            config=cfg,
            elector=self._elector,
        )
        self._feishu = FeishuBot(cfg, feishu_handlers)
        if cfg.feishu.enabled:
            self._notifier.register("feishu", FeishuNotifier(feishu_api))
        self._uploader = TelethonUploader(
            session_dir=cfg.telegram.session_dir,
            node_id=self.node_id,
            api_id=cfg.telegram.api_id,
            api_hash=cfg.telegram.api_hash,
            bot_token=cfg.telegram.bot_token,
            channel_id=cfg.telegram.channel_id,
            proxy=cfg.telegram.proxy,
        )
        self._consumer = WorkerConsumer(
            redis=self.stream_redis,
            keys=self.keys,
            store=store,
            settings_store=settings_store,
            cookie_store=cookie_store,
            uploader=self._uploader,
            config=cfg,
        )
        self._reaper_factory = lambda: Reaper(
            redis=self.redis,
            keys=self.keys,
            store=store,
            history=history,
            registry=self._registry,  # type: ignore[arg-type]
            elector=self._elector,  # type: ignore[arg-type]
            download_dir=cfg.node.download_dir,
            interval=cfg.leader.reap_interval,
        )
        self._progress_factory = lambda: ProgressReporter(
            redis=self.redis,
            keys=self.keys,
            store=store,
            notifier=self._notifier,  # type: ignore[arg-type]
        )

    async def _on_become_leader(self, term: int) -> None:
        failed = False
        async with self._become_lock:
            self.log.info("becoming_leader", node_id=self.node_id, term=term)
            if self._registry is not None:
                await self._registry.set_role("leader")
            try:
                if self._bot is None:
                    raise RuntimeError("bot not initialised")
                await self._bot.start()
                if self._elector is not None and (
                    not self._elector.is_leader or self._elector.term != term
                ):
                    self.log.info(
                        "leader_start_aborted", node_id=self.node_id, term=term
                    )
                    await self._bot.stop()
                    return
                if self._bot.client is None:
                    raise RuntimeError("bot client missing")
                if self._notifier is not None:
                    self._notifier.register(
                        "telegram", TelegramNotifier(self._bot.client)
                    )
                self._progress = self._progress_factory()
                self._reaper = self._reaper_factory()
                self._leader_tasks = [
                    asyncio.create_task(self._progress.run(), name="progress"),
                    asyncio.create_task(self._reaper.run(), name="reaper"),
                ]
                if self.config.feishu.enabled and self._feishu is not None:
                    try:
                        self._feishu.start(asyncio.get_running_loop())
                    except Exception as exc:
                        self.log.error("feishu_start_failed", error=str(exc))
                    self._leader_tasks.append(
                        asyncio.create_task(
                            self._feishu_watchdog(), name="feishu-watchdog"
                        )
                    )
            except Exception as exc:
                self.log.error("leader_start_failed", error=str(exc))
                await self._stop_leader_components()
                failed = True
        if failed and self._elector is not None:
            # Release outside the lock: release triggers on_lose_leader.
            await self._elector.release()

    async def _on_lose_leader(self) -> None:
        async with self._become_lock:
            self.log.info("losing_leader", node_id=self.node_id)
            await self._stop_leader_components()
            if self._registry is not None:
                await self._registry.set_role("worker")

    async def _feishu_watchdog(self) -> None:
        loop = asyncio.get_running_loop()
        retry_interval = 30.0
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=5.0)
                break
            except asyncio.TimeoutError:
                pass
            if self._feishu is None or self._feishu.is_alive:
                continue
            try:
                self._feishu.start(loop)
            except Exception as exc:
                self.log.warning("feishu_restart_failed", error=str(exc))
                try:
                    await asyncio.wait_for(
                        self._stop.wait(), timeout=retry_interval
                    )
                except asyncio.TimeoutError:
                    pass

    async def _stop_leader_components(self) -> None:
        if self._progress is not None:
            self._progress.stop()
        if self._reaper is not None:
            self._reaper.stop()
        for task in self._leader_tasks:
            task.cancel()
        if self._leader_tasks:
            await asyncio.gather(*self._leader_tasks, return_exceptions=True)
        self._leader_tasks = []
        self._progress = None
        self._reaper = None
        if self._feishu is not None:
            try:
                await asyncio.to_thread(self._feishu.stop)
            except Exception:
                pass
        if self._bot is not None:
            await self._bot.stop()

    async def _wait_redis(self) -> None:
        for attempt in range(1, 11):
            try:
                await self.redis.ping()
                return
            except Exception as exc:
                self.log.warning(
                    "redis_connect_failed", attempt=attempt, error=str(exc)
                )
                await asyncio.sleep(min(attempt * 2, 10))
        raise RuntimeError("cannot connect to redis")

    async def _election_watchdog(self) -> None:
        threshold = max(float(self.config.leader.lease_ttl) * 3.0, 60.0)
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=5)
                break
            except asyncio.TimeoutError:
                pass
            if self._elector is None:
                continue
            task = self._election_task
            stalled = time.monotonic() - self._elector.last_loop_at > threshold
            if task is not None and not task.done() and not stalled:
                continue
            reason = (
                "stalled"
                if stalled
                else ("missing" if task is None else "done")
            )
            self.log.warning(
                "election_watchdog_restart",
                node_id=self.node_id,
                reason=reason,
                stalled_seconds=round(
                    time.monotonic() - self._elector.last_loop_at, 1
                ),
            )
            if task is not None and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            self._elector.last_loop_at = time.monotonic()
            self._election_task = asyncio.create_task(
                self._elector.run(), name="election"
            )

    async def run(self) -> None:
        self._build()
        await self._wait_redis()
        assert self._registry is not None
        assert self._elector is not None
        assert self._consumer is not None

        await self._registry.register("worker")
        self._election_task = asyncio.create_task(
            self._elector.run(), name="election"
        )
        self._bg_tasks = [
            asyncio.create_task(self._registry.run(), name="heartbeat"),
            self._election_task,
            asyncio.create_task(self._consumer.run(), name="worker"),
            asyncio.create_task(self._election_watchdog(), name="election-watchdog"),
        ]
        self._install_signals()
        self.log.info("node_started", node_id=self.node_id)
        try:
            await self._stop.wait()
        finally:
            await self.shutdown()

    def _install_signals(self) -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, self._stop.set)
            except NotImplementedError:  # pragma: no cover - non-unix
                pass

    async def shutdown(self) -> None:
        self.log.info("node_stopping", node_id=self.node_id)
        if self._elector is not None:
            self._elector.stop()
            await self._elector.release()
        await self._stop_leader_components()
        if self._consumer is not None:
            await self._consumer.stop()
        tasks = list(self._bg_tasks)
        if (
            self._election_task is not None
            and self._election_task not in tasks
        ):
            tasks.append(self._election_task)
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if self._registry is not None:
            await self._registry.unregister()
        if self._uploader is not None:
            await self._uploader.close()
        for client in (self.stream_redis, self.redis):
            if client is not None:
                try:
                    await client.aclose()
                except AttributeError:  # pragma: no cover - older redis-py
                    client.close()
        self.log.info("node_stopped", node_id=self.node_id)

    def request_stop(self) -> None:
        self._stop.set()
