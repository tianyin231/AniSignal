"""调度器轻量支持原语：独立于各平台采集器与解析器，避免常驻调度进程加载重型抓取依赖。"""

from __future__ import annotations

import json
import random
from datetime import datetime, timedelta

from arq import create_pool
from arq.connections import RedisSettings
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import utcnow
from app.communities import COMMUNITIES, ensure_communities_synced
from app.config import get_settings
from app.models import CollectTarget
from app.services.collect_errors import YOUTUBE_RSS_RETRY_MAX_MINUTES, is_youtube_rss_transient


def next_run_with_jitter(target: CollectTarget, now: datetime | None = None) -> datetime:
    """每轮重新抽取间隔；动态风控定期探测恢复，其他失败按 2^n 退避。"""
    settings = get_settings()
    now = now or utcnow()
    backoff = 1.0
    if target.consecutive_failures > 0:
        backoff = float(
            2 ** min(target.consecutive_failures, settings.scheduler_failure_backoff_max)
        )
        if (target.platform == "bilibili" and target.target_type == "account_dynamics"
                and (target.last_error or "").startswith("BiliRiskControlError:")):
            # 匿名动态可能自行恢复；端点已有 30 分钟熔断，不再叠加 8–16 小时等待。
            # 保留管理员设置的长采集间隔。
            backoff = min(backoff, max(1.0, 60 / target.interval_minutes))
        elif is_youtube_rss_transient(target.platform, target.last_error):
            # YouTube RSS 间歇性 404/5xx 是上游故障，退避封顶约 2 小时，不再拖到 32 小时；
            # 管理员本就设置了更长间隔时保留原间隔。
            cap = max(1.0, YOUTUBE_RSS_RETRY_MAX_MINUTES / target.interval_minutes)
            backoff = min(backoff, cap)
    base = target.interval_minutes * 60 * backoff
    if target.platform == "x":
        return now + timedelta(seconds=random.uniform(max(1800, base * 0.75), base * 1.25))
    jitter = random.uniform(
        1 - settings.scheduler_jitter_ratio, 1 + settings.scheduler_jitter_ratio
    )
    return now + timedelta(seconds=base * jitter)


def arq_json_serializer(data: dict) -> bytes:
    """用 JSON 替代 ARQ 默认 pickle，消除同网 Redis 投毒触发的反序列化 RCE。"""
    return json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")


def arq_json_deserializer(raw: bytes) -> dict:
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("invalid arq payload")
    return data


async def get_redis_pool():
    """arq 任务投递用的 Redis 池（Admin API 手动触发、调度器共用）。"""
    return await create_pool(
        RedisSettings.from_dsn(get_settings().redis_url),
        job_serializer=arq_json_serializer,
        job_deserializer=arq_json_deserializer,
    )


async def load_due_targets(session: AsyncSession, now, limit: int = 50) -> list[CollectTarget]:
    await ensure_communities_synced(session)
    active_keys = [k for k, m in COMMUNITIES.items() if m.active]
    if not active_keys:
        return []
    result = await session.execute(
        select(CollectTarget)
        .where(
            CollectTarget.enabled.is_(True),
            CollectTarget.community.in_(active_keys),
            (CollectTarget.next_run_at.is_(None)) | (CollectTarget.next_run_at <= now),
        )
        .order_by(CollectTarget.next_run_at.asc())
        .limit(limit)
    )
    return list(result.scalars())
