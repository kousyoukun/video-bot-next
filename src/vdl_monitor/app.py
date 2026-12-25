from __future__ import annotations

import logging
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional, TypeVar

import redis.asyncio as aioredis
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from vdl.core.keys import Keys
from vdl_monitor.collector import MonitorCollector, NodeNotFoundError
from vdl_monitor.config import MonitorSettings
from vdl_monitor.models import (
    HistoryResponse,
    NodeTasksResponse,
    NodesResponse,
    Overview,
    QueueResponse,
    StatsResponse,
)

logger = logging.getLogger("vdl_monitor")
T = TypeVar("T")
STATIC_DIR = Path(__file__).resolve().parent / "static"


def _extract_token(authorization: Optional[str], x_monitor_token: Optional[str]) -> str:
    if x_monitor_token:
        return x_monitor_token.strip()
    if authorization:
        parts = authorization.split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            return parts[1].strip()
        return authorization.strip()
    return ""


async def require_token(
    request: Request,
    authorization: Optional[str] = Header(default=None),
    x_monitor_token: Optional[str] = Header(default=None, alias="X-Monitor-Token"),
) -> None:
    expected = request.app.state.settings.monitor.token
    if not expected:
        return
    provided = _extract_token(authorization, x_monitor_token)
    if not provided or not secrets.compare_digest(provided, expected):
        raise HTTPException(
            status_code=401,
            detail="未授权或 Token 无效",
            headers={"WWW-Authenticate": "Bearer"},
        )


async def _redis_call(factory: Callable[[], Awaitable[T]]) -> T:
    try:
        return await factory()
    except NodeNotFoundError:
        raise
    except Exception as exc:
        logger.warning("monitor_redis_error: %s", exc)
        raise HTTPException(status_code=503, detail="Redis 不可用") from exc


def create_app(
    settings: MonitorSettings,
    collector: Optional[MonitorCollector] = None,
    redis_client: Any = None,
) -> FastAPI:
    redis_owned = {"value": False}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if app.state.collector is None:
            client = redis_client or aioredis.from_url(
                settings.redis.url,
                password=settings.redis.password or None,
                decode_responses=True,
                socket_timeout=2.0,
                socket_connect_timeout=2.0,
            )
            app.state.redis = client
            app.state.collector = MonitorCollector(
                client, Keys(settings.redis.key_prefix)
            )
            redis_owned["value"] = redis_client is None
        if not settings.monitor.token:
            logger.warning("monitor_token_not_configured: 监控 API 未配置访问令牌")
        try:
            yield
        finally:
            if redis_owned["value"] and app.state.redis is not None:
                close = getattr(app.state.redis, "aclose", None)
                if close is not None:
                    await close()

    app = FastAPI(
        title="VDL Web Monitor",
        version="0.1.0",
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.collector = collector
    app.state.redis = redis_client

    api = APIRouter(prefix="/api", dependencies=[Depends(require_token)])

    @api.get("/overview", response_model=Overview)
    async def overview(request: Request) -> Overview:
        current = request.app.state.collector
        return await _redis_call(
            lambda: current.collect_overview(
                refresh_interval=request.app.state.settings.monitor.refresh_interval
            )
        )

    @api.get("/nodes", response_model=NodesResponse)
    async def nodes(request: Request) -> NodesResponse:
        current = request.app.state.collector
        return await _redis_call(current.collect_nodes)

    @api.get("/nodes/{node_id}/tasks", response_model=NodeTasksResponse)
    async def node_tasks(node_id: str, request: Request) -> NodeTasksResponse:
        current = request.app.state.collector
        try:
            return await _redis_call(lambda: current.collect_node_tasks(node_id))
        except NodeNotFoundError as exc:
            raise HTTPException(status_code=404, detail="节点不存在") from exc

    @api.get("/queue", response_model=QueueResponse)
    async def queue(request: Request) -> QueueResponse:
        current = request.app.state.collector
        return await _redis_call(current.collect_queue)

    @api.get("/history", response_model=HistoryResponse)
    async def history(
        request: Request,
        page: int = Query(default=0, ge=0),
        page_size: int = Query(default=20, ge=1, le=100),
    ) -> HistoryResponse:
        current = request.app.state.collector
        return await _redis_call(lambda: current.collect_history(page, page_size))

    @api.get("/stats", response_model=StatsResponse)
    async def stats(request: Request) -> StatsResponse:
        current = request.app.state.collector
        return await _redis_call(current.collect_stats)

    app.include_router(api)

    @app.get("/healthz")
    async def healthz(request: Request) -> JSONResponse:
        current = request.app.state.collector
        if current is None:
            return JSONResponse(
                status_code=503, content={"status": "starting", "redis": False}
            )
        try:
            ok = bool(await current.ping())
        except Exception:
            ok = False
        if not ok:
            return JSONResponse(
                status_code=503, content={"status": "degraded", "redis": False}
            )
        return JSONResponse(content={"status": "ok", "redis": True})

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    return app
