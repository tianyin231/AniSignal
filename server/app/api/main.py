"""FastAPI 入口。"""

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.account import router as account_router
from app.api.account_bot import router as account_bot_router
from app.api.account_custom_feeds import router as account_custom_feeds_router
from app.api.account_intents import router as account_intents_router
from app.api.account_webhooks import router as account_webhooks_router
from app.api.admin import router as admin_router
from app.api.admin_targets import router as admin_targets_router
from app.api.admin_events import router as admin_events_router
from app.api.admin_products import router as admin_products_router
from app.api.admin_ai import router as admin_ai_router
from app.api.admin_aihot import router as admin_aihot_router
from app.api.admin_bilibili import router as admin_bilibili_router
from app.api.admin_custom import router as admin_custom_router
from app.api.admin_proxies import router as admin_proxies_router
from app.api.admin_settings import router as admin_settings_router
from app.api.admin_users import router as admin_users_router
from app.api.ai_news import news_router, router as ai_news_router
from app.api.auth import admin_session_router, router as auth_router
from app.api.bot import router as bot_router, tools_router
from app.api.bot_companion import admin_router as companion_admin_router, router as companion_router
from app.api.custom import router as custom_router
from app.api.mcp import router as mcp_router
from app.api.project import router as project_router
from app.api.public import router as public_router
from app.api.public_wallpaper import router as public_wallpaper_router
from app.api.public_calendar import router as public_calendar_router
from app.api.public_entities import router as public_entities_router
from app.api.public_feeds import router as public_feeds_router
from app.api.public_syndication import router as public_syndication_router
from app.api.reports import (
    account_router as account_reports_router,
    admin_router as admin_reports_router,
    public_router as public_reports_router,
)
from app.config import get_settings
from app.db import get_session
from app.models import RawContent

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)  # 完整请求 URL 可能含 API 密钥。
    settings = get_settings()
    try:
        from app.communities import seed_fresh_install_communities, sync_communities
        from app.db import SessionLocal

        async with SessionLocal() as session:
            await seed_fresh_install_communities(session)
            await sync_communities(session)
    except Exception:  # noqa: BLE001 - 空库或测试未建表时静默回退内置分区
        logger.debug("initial community sync skipped", exc_info=True)
    # 本地队列自带进程内锁。没有 Redis 服务时直接读库，避免每个缓存键等待多次连接超时。
    app.state.redis = None if settings.local_mode else Redis.from_url(settings.redis_url, decode_responses=True)
    from app.services.ai import close_ai_http_client, register_ai_redis
    from app.services.public_cache import register_cache_redis

    register_cache_redis(app.state.redis)
    register_ai_redis(app.state.redis)
    scheduler_task: asyncio.Task | None = None
    if settings.local_mode:
        # 本地测试模式：进程内队列 + 进程内调度循环（见 app/local.py 入口）
        from app.scheduler.loop import local_loop
        from app.services.queue import LocalQueue

        if getattr(app.state, "queue", None) is None:
            app.state.queue = LocalQueue()
        scheduler_task = asyncio.create_task(local_loop(app.state.queue))
        logger.info("local mode: in-process scheduler started")
    yield
    if scheduler_task is not None:
        scheduler_task.cancel()
    register_ai_redis(None)
    await close_ai_http_client()
    register_cache_redis(None)
    if app.state.redis is not None:
        await app.state.redis.aclose()
    queue = getattr(app.state, "queue", None)
    if queue is not None:
        await queue.aclose()


app = FastAPI(title="AniSignal API", version="1.4.0", lifespan=lifespan)


@app.exception_handler(RequestValidationError)
async def _validation_error_without_input(request: Request, exc: RequestValidationError) -> JSONResponse:
    # 默认 422 会在每条错误的 input 里回显请求体（含密码、验证码），统一去掉，只保留定位信息。
    detail = [{k: v for k, v in err.items() if k not in ("input", "ctx")} for err in exc.errors()]
    return JSONResponse(status_code=422, content={"detail": jsonable_encoder(detail)})

# 跨域来源由 ANISIGNAL_CORS_ORIGINS 配置（本地 dev + 部署的 web 源）
app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings().cors_origin_list,
    allow_methods=["*"],
    allow_headers=["*"],
)

for _router in (
    admin_router,
    admin_targets_router,
    admin_events_router,
    admin_products_router,
    admin_settings_router,
    admin_proxies_router,
    admin_bilibili_router,
    admin_ai_router,
    admin_aihot_router,
    admin_users_router,
    admin_custom_router,
    admin_reports_router,
    companion_admin_router,
    public_router,
    public_wallpaper_router,
    public_calendar_router,
    public_entities_router,
    public_feeds_router,
    public_syndication_router,
    public_reports_router,
    project_router,
    ai_news_router,
    news_router,
    custom_router,
    auth_router,
    admin_session_router,
    account_router,
    account_custom_feeds_router,
    account_intents_router,
    account_webhooks_router,
    account_bot_router,
    account_reports_router,
    bot_router,
    tools_router,
    companion_router,
    mcp_router,
):
    app.include_router(_router)


@app.get("/api/healthz")
async def healthz():
    return {"status": "ok"}


@app.get("/api/readyz")
async def readyz(request: Request, session: AsyncSession = Depends(get_session)):
    """就绪检查只检查可读性和必要队列连接，不触发采集，不返回内部错误或连接信息。"""
    headers = {"Cache-Control": "no-store"}
    try:
        async with asyncio.timeout(1.5):
            await session.scalar(select(RawContent.id).limit(1))
            if not get_settings().local_mode and not await request.app.state.redis.ping():
                return JSONResponse({"status": "unavailable"}, status_code=503, headers=headers)
    except Exception:
        return JSONResponse({"status": "unavailable"}, status_code=503, headers=headers)
    return JSONResponse({"status": "ok"}, headers=headers)
