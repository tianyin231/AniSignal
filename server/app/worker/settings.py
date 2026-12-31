"""arq 任务定义：常驻 worker 消费 Redis 队列。

arq CLI 入口：`arq app.worker.settings.WorkerSettings`
"""

import logging

from arq.connections import RedisSettings
from arq.worker import Retry, func

from app.config import get_settings
from app.services.collect import run_collection
from app.services.memory import trim_process_memory
from app.services.scheduler_support import arq_json_deserializer, arq_json_serializer

logger = logging.getLogger(__name__)


async def collect_target(ctx, target_id: int) -> dict:
    """采集一个目标并入库。ctx["redis"] 是 arq 注入的 Redis 池。"""
    result = await run_collection(ctx["redis"], target_id)
    logger.info("collect_target %s -> %s", target_id, result)
    if (
        result.get("items_new")
        or result.get("items_updated")
        or (result.get("items_found") or 0) >= 20
    ):
        trim_process_memory()
    return result


async def check_bilibili_session(ctx) -> dict:
    from app.db import SessionLocal
    from app.services.bilibili_session import check_status

    async with SessionLocal() as session:
        return await check_status(session)


async def _run_retryable_session_job(runner, ref_id: int, *, defer: int = 65) -> dict:
    from app.db import SessionLocal

    async with SessionLocal() as session:
        result = await runner(session, ref_id)
    if result.get("status") == "deferred":
        raise Retry(defer=defer)
    return result


async def summarize_event(ctx, event_id: int) -> dict:
    """AI 事件摘要（未配置 LLM 时安全跳过）。"""
    from app.services.ai import summarize_event as run

    return await _run_retryable_session_job(run, event_id)


async def translate_content(ctx, content_id: int) -> dict:
    """AI 内容机翻（外语平台 → 简体中文）。"""
    from app.services.ai import translate_content as run

    return await _run_retryable_session_job(run, content_id)


async def brief_content(ctx, content_id: int) -> dict:
    """AI 主题流 / 开源项目中文结构化解读。"""
    from app.services.content_brief import brief_content as run

    return await _run_retryable_session_job(run, content_id)


async def brief_pending_contents(ctx) -> dict:
    """补偿尚未生成或版本过期的主题流 / 开源项目 AI 中文解读。"""
    from app.services.content_brief import brief_pending_contents as run

    async def _run(session) -> dict:
        result = await run(session, limit=12)
        if result.get("ok") or result.get("failed"):
            logger.info("brief_pending_contents -> %s", result)
        return result

    return await _run_locked_scheduled_job(ctx, "anisignal:brief-pending-lock", 1900, _run)


async def repair_ai_item(ctx, task: str, ref_id: int, only_missing: bool = True) -> dict:
    from app.db import SessionLocal
    from app.services.ai_maintenance import repair_ai_item as run

    async with SessionLocal() as session:
        return await run(session, task, ref_id, only_missing)


async def send_instant_notifications(ctx) -> dict:
    from app.services.instant_notifications import run_instant_notifications
    from app.services.webhooks import run_webhook_notifications

    async def _run(session) -> dict:
        result = await run_instant_notifications(session)
        result["webhooks"] = await run_webhook_notifications(session)
        return result

    return await _run_locked_scheduled_job(ctx, "anisignal:instant-notifications-lock", 1900, _run)


async def review_contents(ctx, content_ids: list[int], *, force: bool = False) -> dict:
    """AI 批量筛选与精选评分（失败不影响内容入库）。"""
    from app.db import SessionLocal
    from app.services.curation import review_contents as run

    try:
        async with SessionLocal() as session:
            stats = await run(session, content_ids, force=force)
            if stats.failed_batches:
                # 交还 worker 槽位，游戏审核和快讯都允许有限的延迟重试。
                raise Retry(defer=600)
            return stats.__dict__
    finally:
        trim_process_memory()


async def send_user_notification(ctx, delivery_id: int) -> dict:
    """生成并发送一封用户主动请求的关键词邮件。"""
    from app.db import SessionLocal
    from app.services.notifications import process_delivery

    async with SessionLocal() as session:
        return await process_delivery(session, delivery_id)


MISSING_REVIEW_COOLDOWN_MS = 6 * 60 * 60 * 1000


async def review_pending_news(ctx) -> dict:
    """补偿未完成的近期快讯和漏审的游戏内容，候选查询负责冷却和次数上限。"""
    from app.db import SessionLocal
    from app.services.ai_news import pending_news_ids
    from app.services.curation import missing_review_ids
    from app.services.queue import enqueue_review_jobs

    async with SessionLocal() as session:
        ids = await pending_news_ids(session)
        missing = await missing_review_ids(session)
    redis = ctx["redis"]
    # 审核端按规则跳过的内容不留失败记录，靠这把冷却锁限制重复投递，不会每 5 分钟排一次。
    claimed = [content_id for content_id in missing if await redis.set(
        f"anisignal:missing-review:{content_id}", "1", nx=True, px=MISSING_REVIEW_COOLDOWN_MS)]
    await enqueue_review_jobs(redis, ids + claimed)
    return {"candidates": len(ids), "missing_reviews": len(claimed)}


async def news_editorial_sweep(ctx) -> dict:
    from app.services.news_editorial import group_pending_news, score_pending_news
    from app.services.news_publication import compose_all_news_editions

    async def _run(session) -> dict:
        grouped = await group_pending_news(session, limit=4)
        scored = await score_pending_news(session, limit=4)
        editions = await compose_all_news_editions(session)
        return {"grouping": grouped, "scoring": scored, "edition": editions.get("ai"), "editions": editions}

    result = await _run_locked_scheduled_job(ctx, "anisignal:news-editorial-lock", 1900, _run)
    if result.get("status") != "busy":
        trim_process_memory()
    return result


async def review_pending_fulfillment(ctx) -> dict:
    """补偿旧版、漏审和失败的履约判断；完整结果不重复计费。"""
    from app.db import SessionLocal
    from app.services.fulfillment_review_sweep import enqueue_pending_fulfillment_reviews
    from app.services.queue import enqueue_review_jobs

    async def enqueue(ids):
        return await enqueue_review_jobs(ctx["redis"], ids)

    async with SessionLocal() as session:
        result = await enqueue_pending_fulfillment_reviews(session, ctx["redis"], enqueue)
    logger.info("review_pending_fulfillment -> %s", result)
    return result


async def collect_custom_feeds(ctx) -> dict:
    """定制监控轮询：抓取到期用户监控源（每轮限量，内部自行限速）。"""
    from app.db import SessionLocal
    from app.services.custom_feeds import sweep_custom_feeds

    async with SessionLocal() as session:
        return await sweep_custom_feeds(session, ctx["redis"])


async def product_monitor_sweep(ctx) -> dict:
    """官方内容里发现周边候选，并把安静期满的商品归档。"""
    from app.services.product_discovery import run_product_monitor_loop

    async def _run(session) -> dict:
        result = await run_product_monitor_loop(session)
        if result["discover"]["created"] or result["archive"]["archived"]:
            logger.info("product_monitor_sweep -> %s", result)
        return result

    result = await _run_locked_scheduled_job(ctx, "anisignal:product-monitor-lock", 1900, _run)
    if result.get("status") != "busy":
        trim_process_memory()
    return result


async def retention_sweep(ctx) -> dict:
    """每天折叠重复版本、抽稀旧指标快照。"""
    from app.db import SessionLocal
    from app.services.retention import run_retention

    try:
        async with SessionLocal() as session:
            result = await run_retention(session)
        logger.info("retention_sweep -> %s", result)
        return result
    finally:
        trim_process_memory()


async def extract_entities_sweep(ctx) -> dict:
    """官方内容实体抽取轮询：日程与兑换码（每轮限量）。"""
    from app.services.extract import sweep_extractions
    from app.services.redeem_codes import sweep_community_codes

    async def _run(session) -> dict:
        result = await sweep_extractions(session)
        community_codes = await sweep_community_codes(session)
        result["community_codes"] = community_codes
        if result["candidates"] or community_codes["candidates"]:
            logger.info("extract_entities_sweep -> %s", result)
        return result

    return await _run_locked_scheduled_job(ctx, "anisignal:extract-sweep-lock", 1900, _run)


async def send_admin_emails(ctx, delivery_ids: list[int]) -> dict:
    """管理端单发/广播邮件批次：逐条 SMTP，失败不阻断批次。"""
    from app.db import SessionLocal
    from app.services.notifications import send_admin_email

    stats = {"sent": 0, "failed": 0, "skipped": 0}
    async with SessionLocal() as session:
        for delivery_id in delivery_ids:
            result = await send_admin_email(session, delivery_id)
            status = result.get("status", "failed")
            stats[status if status in stats else "failed"] += 1
    return stats


_LOCK_RELEASE_LUA = (
    "if redis.call('get',KEYS[1]) == ARGV[1] then return redis.call('del',KEYS[1]) end return 0"
)


async def _run_locked_scheduled_job(ctx, key: str, ttl: int, runner) -> dict:
    """带 Redis 分布式锁执行定时批次任务，避免多副本并发重入。"""
    import secrets
    from app.db import SessionLocal

    redis = ctx.get("redis") if isinstance(ctx, dict) else None
    token = secrets.token_hex(16)
    if redis is not None and not await redis.set(key, token, nx=True, ex=ttl):
        return {"status": "busy"}
    try:
        async with SessionLocal() as session:
            return await runner(session)
    finally:
        if redis is not None:
            if hasattr(redis, "eval"):
                await redis.eval(_LOCK_RELEASE_LUA, 1, key, token)
            elif hasattr(redis, "release_if_match"):
                await redis.release_if_match(key, token)


async def send_morning_notifications(ctx) -> dict:
    """北京时间 08:00 的全站早报批次。"""
    from app.services.notifications import run_scheduled_morning

    async def _run(session) -> dict:
        result = await run_scheduled_morning(session)
        logger.info("morning notifications -> %s", result)
        return result

    result = await _run_locked_scheduled_job(ctx, "anisignal:morning-notifications-lock", 1900, _run)
    if result.get("status") != "busy":
        trim_process_memory()
    return result


async def send_periodic_reports(ctx) -> dict:
    """北京时间 08:30 通用周期报告批次（日报每日触发，周报每周一触发）。"""
    from app.services.periodic_reports import run_scheduled_reports

    async def _run(session) -> dict:
        result = await run_scheduled_reports(session)
        if result.get("due"):
            logger.info("periodic reports -> %s", result)
        return result

    result = await _run_locked_scheduled_job(ctx, "anisignal:periodic-reports-lock", 1900, _run)
    if result.get("status") != "busy":
        trim_process_memory()
    return result


async def evaluate_user_intents_sweep(ctx) -> dict:
    """用户自然语言语义意图增量评估与推送轮询（走慢 AI 队列）。"""
    from app.services.intent_filter import run_intent_evaluation_sweep

    async def _run(session) -> dict:
        result = await run_intent_evaluation_sweep(session)
        if result.get("strong") or result.get("emails") or result.get("webhooks") or result.get("bot"):
            logger.info("evaluate_user_intents_sweep -> %s", result)
        return result

    result = await _run_locked_scheduled_job(ctx, "anisignal:intent-sweep-lock", 1900, _run)
    if result.get("status") != "busy":
        trim_process_memory()
    return result


async def on_startup(ctx) -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    arq_logger = logging.getLogger("arq")
    if arq_logger.handlers:
        # arq CLI 启动时已挂独立 StreamHandler，阻止向上传播避免每条任务日志重复输出两遍。
        arq_logger.propagate = False
    logging.getLogger("httpx").setLevel(logging.WARNING)
    from app.communities import sync_communities
    from app.db import SessionLocal
    from app.services.ai import register_ai_redis
    from app.services.collect import recover_stale_runs
    from app.services.public_cache import register_cache_redis

    redis_pool = ctx.get("redis") if isinstance(ctx, dict) else None
    register_ai_redis(redis_pool)
    register_cache_redis(redis_pool)
    async with SessionLocal() as session:
        await sync_communities(session)
        recovered = await recover_stale_runs(session)
    if recovered:
        logger.warning("recovered %s interrupted collection runs", recovered)


async def on_shutdown(ctx) -> None:
    from app.services.ai import close_ai_http_client, register_ai_redis
    from app.services.public_cache import register_cache_redis

    register_ai_redis(None)
    register_cache_redis(None)
    await close_ai_http_client()


async def send_bot_notifications(ctx):
    from app.services.bot import run_bot_notifications

    # 固定 job ID 不足以阻止不同分钟的任务重叠，批次另持 Redis 锁。
    return await _run_locked_scheduled_job(ctx, "anisignal:bot-sweep-lock", 1900, run_bot_notifications)


from app.services.queue import AI_QUEUE_NAME, FAST_QUEUE_NAME

_FAST_FUNCTIONS = [
    send_bot_notifications,
    collect_target,
    check_bilibili_session,
    func(send_instant_notifications, keep_result=0),
    send_user_notification,
    send_morning_notifications,
    send_admin_emails,
    collect_custom_feeds,
    func(retention_sweep, keep_result=0),
]

_AI_FUNCTIONS = [
    summarize_event,
    translate_content,
    brief_content,
    func(brief_pending_contents, keep_result=0),
    func(repair_ai_item, keep_result=0),
    func(review_contents, keep_result=0, max_tries=3),
    review_pending_news,
    func(news_editorial_sweep, keep_result=0),
    review_pending_fulfillment,
    extract_entities_sweep,
    product_monitor_sweep,
    send_periodic_reports,
    func(evaluate_user_intents_sweep, keep_result=0),
]


class FastWorkerSettings:
    """快 IO 队列 Worker：采集、Bot/邮件/Webhook 即时送达与例行清理，永不被慢 LLM 堵死。"""

    functions = _FAST_FUNCTIONS
    queue_name = FAST_QUEUE_NAME
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)
    job_serializer = arq_json_serializer
    job_deserializer = arq_json_deserializer
    max_jobs = 6
    job_timeout = 1800
    keep_result = 3600
    health_check_interval = 60
    health_check_key = f"anisignal:worker-health:{__import__('socket').gethostname()}"
    on_startup = on_startup
    on_shutdown = on_shutdown


class AiWorkerSettings:
    """慢 AI 队列 Worker：多模态审核、摘要、翻译、编辑流、日程/兑换码抽取与周边发现。"""

    functions = _AI_FUNCTIONS
    queue_name = AI_QUEUE_NAME
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)
    job_serializer = arq_json_serializer
    job_deserializer = arq_json_deserializer
    max_jobs = 3
    job_timeout = 1800
    keep_result = 3600
    health_check_interval = 60
    health_check_key = f"anisignal:worker-health-ai:{__import__('socket').gethostname()}"
    on_startup = on_startup
    on_shutdown = on_shutdown


class WorkerSettings:
    """单进程全功能兼容配置（保留兼容旧命令/单测）。"""

    functions = [*_FAST_FUNCTIONS, *_AI_FUNCTIONS]
    queue_name = FAST_QUEUE_NAME
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)
    job_serializer = arq_json_serializer
    job_deserializer = arq_json_deserializer
    max_jobs = 4
    job_timeout = 1800
    keep_result = 3600
    health_check_interval = 60
    health_check_key = f"anisignal:worker-health:{__import__('socket').gethostname()}"
    on_startup = on_startup
    on_shutdown = on_shutdown
