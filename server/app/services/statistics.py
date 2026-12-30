"""统计预聚合写入与公开统计页查询。"""

from collections import defaultdict
from datetime import date, datetime, timedelta

from sqlalchemy import case, func, select, text, union_all
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import BJ_OFFSET, beijing_date, utcnow
from app.communities import COMMUNITIES
from app.models import (
    AiUsage,
    AiDailyStat,
    ContentReview,
    RawContent,
    CollectRun,
    CollectTarget,
    CollectionDailyStat,
    ContentDailyStat,
)
from app.models.enums import RunStatus
from app.services.urls import public_target_name
from app.schemas.api import (
    AiDay,
    AiStatistics,
    StatisticsCollectionPoint,
    StatisticsIdentity,
    StatisticsKeyword,
    StatisticsOverview,
    StatisticsPlatform,
    StatisticsRecentRun,
    StatisticsTarget,
    StatisticsTotals,
    StatisticsTrendPoint,
)


async def record_content_stat(
    session: AsyncSession,
    *,
    collected_at: datetime,
    platform: str,
    identity: str,
    keywords: list[str],
    include_base: bool,
) -> None:
    """记录新内容或新增关键词；与内容入库共享同一事务。"""
    day = beijing_date(collected_at)
    keys = {str(keyword).strip()[:255] for keyword in keywords if str(keyword).strip()}
    if include_base:
        keys.add("")
    if not keys:
        return
    now = utcnow()
    values = [dict(stat_date=day, platform=platform, identity=identity, keyword=keyword,
                   contents_new=1, updated_at=now) for keyword in sorted(keys)]
    # 多个账号同时首次入库时也必须能累加，不能先 SELECT 再 INSERT 或覆盖旧计数。
    if session.get_bind().dialect.name == "sqlite":
        statement = sqlite_insert(ContentDailyStat).values(values).on_conflict_do_update(
            index_elements=["stat_date", "platform", "identity", "keyword"],
            set_={"contents_new": ContentDailyStat.contents_new + 1, "updated_at": now})
    else:
        statement = mysql_insert(ContentDailyStat).values(values).on_duplicate_key_update(
            contents_new=ContentDailyStat.contents_new + 1, updated_at=now)
    await session.execute(statement)
    # 本事务曾读过的统计对象也要与数据库保持一致，下一次查询重新加载。
    for row in list(session.identity_map.values()):
        if isinstance(row, ContentDailyStat):
            session.expire(row)


async def record_collection_stat(session: AsyncSession, run: CollectRun) -> None:
    """采集完成后累计一行日级统计；历史明细为空时不伪造。"""
    finished = run.finished_at or run.started_at
    day = beijing_date(finished)
    status = str(run.status)
    increments = {
        "runs": 1,
        "items_found": run.items_found or 0,
        "items_new": run.items_new or 0,
    }
    if run.items_fetched is not None:
        increments["detailed_runs"] = 1
        for field in (
            "items_fetched", "items_filtered", "items_updated", "parse_failed",
            "official_items", "community_items", "duration_ms",
        ):
            increments[field] = getattr(run, field) or 0
    now = utcnow()
    values = dict(stat_date=day, target_id=run.target_id, status=status, updated_at=now, **increments)
    # 多个任务同时完成时以数据库当前计数为准，不能覆盖另一任务刚写入的增量。
    updates = {key: getattr(CollectionDailyStat, key) + count for key, count in increments.items()}
    updates["updated_at"] = now
    if session.get_bind().dialect.name == "sqlite":
        statement = sqlite_insert(CollectionDailyStat).values(values).on_conflict_do_update(
            index_elements=["stat_date", "target_id", "status"], set_=updates,
        )
    else:
        statement = mysql_insert(CollectionDailyStat).values(values).on_duplicate_key_update(**updates)
    await session.execute(statement)
    key = session.identity_key(CollectionDailyStat, (day, run.target_id, status))
    if (loaded := session.identity_map.get(key)) is not None:
        session.expire(loaded)


def _rate(part: int, total: int) -> float:
    return round(part / total * 100, 1) if total else 0.0


# 仅公开任务类别，未知任务归入其他，不透传模型、配置或单次请求。
_AI_GROUPS = {
    "review_content": "内容审核", "extract_entities": "日程与兑换码",
    "discover_products": "商品追踪", "product_images": "商品追踪",
    "match_official_content": "官方内容匹配", "translate_content": "翻译",
    "news_group": "AI 快讯", "news_score": "AI 快讯", "bot_brief": "推送摘要",
    "summarize_event": "事件摘要", "brief_content": "内容解读", "periodic_report": "周期报告",
}


async def _ai_statistics(session: AsyncSession, start: date, today: date) -> AiStatistics:
    since = datetime.combine(start, datetime.min.time()) - BJ_OFFSET
    until = datetime.combine(today + timedelta(days=1), datetime.min.time()) - BJ_OFFSET
    archived_task = AiDailyStat.task
    if session.get_bind().dialect.name == "sqlite":
        day = func.date(AiUsage.created_at, "+8 hours")
    else:
        day = func.date(func.date_add(AiUsage.created_at, text("INTERVAL 8 HOUR")))
        # 旧表与新建数据库可能分别使用 unicode_ci 和 0900_ai_ci。
        archived_task = archived_task.collate("utf8mb4_unicode_ci")
    rows = await session.execute(union_all(
        select(day, AiUsage.task, func.count(), func.sum(AiUsage.prompt_tokens),
               func.sum(AiUsage.completion_tokens), func.sum(AiUsage.total_tokens),
               func.sum(case((AiUsage.status == "ok", 1), else_=0)))
        .where(AiUsage.created_at >= since, AiUsage.created_at < until, AiUsage.status != "deferred")
        .group_by(day, AiUsage.task),
        select(AiDailyStat.stat_date, archived_task, AiDailyStat.calls, AiDailyStat.prompt_tokens,
               AiDailyStat.completion_tokens, AiDailyStat.total_tokens, AiDailyStat.succeeded)
        .where(AiDailyStat.stat_date.between(start, today)),
    ))
    series = {start + timedelta(days=i): AiDay(date=start + timedelta(days=i))
              for i in range((today - start).days + 1)}
    tasks = defaultdict(int)
    successes = 0
    for key, task, calls, inputs, outputs, total, ok in rows:
        point = series[date.fromisoformat(key) if isinstance(key, str) else key]
        point.calls += calls
        point.input_tokens += int(inputs)
        point.output_tokens += int(outputs)
        point.total_tokens += int(total)
        tasks[_AI_GROUPS.get(task, "其他")] += calls
        successes += int(ok)
    domains = [key for key, meta in COMMUNITIES.items() if meta.domain in {"game", "news"}]
    eligible, reviewed = (await session.execute(
        select(func.count(RawContent.id), func.count(ContentReview.raw_content_id))
        .outerjoin(ContentReview, ContentReview.raw_content_id == RawContent.id)
        .where(RawContent.collected_at >= since, RawContent.collected_at < until,
               RawContent.visible, RawContent.community.in_(domains))
    )).one()
    lifetime = await session.scalar(select(
        select(func.count(AiUsage.id)).where(AiUsage.status != "deferred").scalar_subquery()
        + select(func.coalesce(func.sum(AiDailyStat.calls), 0)).scalar_subquery()
    ))
    calls = sum(tasks.values())
    return AiStatistics(days=list(series.values()), lifetime_calls=lifetime,
                        success_rate=_rate(successes, calls) if calls else None,
                        review_total=eligible, reviewed=reviewed,
                        by_task=dict(sorted(tasks.items(), key=lambda pair: -pair[1])))


async def build_statistics(session: AsyncSession, days: int) -> StatisticsOverview:
    today = beijing_date(utcnow())
    start = today - timedelta(days=days - 1)

    lifetime = await session.execute(
        select(
            func.coalesce(func.sum(ContentDailyStat.contents_new), 0),
            func.coalesce(
                func.sum(
                    case(
                        (ContentDailyStat.identity == "official", ContentDailyStat.contents_new),
                        else_=0,
                    )
                ),
                0,
            ),
        ).where(ContentDailyStat.keyword == "")
    )
    total_contents, official_contents = (int(value or 0) for value in lifetime.one())

    content_rows = list(
        await session.scalars(
            select(ContentDailyStat).where(
                ContentDailyStat.keyword == "",
                ContentDailyStat.stat_date >= start,
                ContentDailyStat.stat_date <= today,
            )
        )
    )
    trend_map: dict[date, dict[str, int]] = defaultdict(
        lambda: {"total": 0, "official": 0, "community": 0}
    )
    platform_map: dict[str, dict[str, int]] = defaultdict(
        lambda: {"total": 0, "official": 0, "community": 0}
    )
    identity_map: dict[str, int] = defaultdict(int)
    for row in content_rows:
        community = row.identity != "official"
        trend_map[row.stat_date]["total"] += row.contents_new
        trend_map[row.stat_date]["community" if community else "official"] += row.contents_new
        platform_map[row.platform]["total"] += row.contents_new
        platform_map[row.platform]["community" if community else "official"] += row.contents_new
        identity_map[row.identity] += row.contents_new

    trend = []
    for offset in range(days):
        day = start + timedelta(days=offset)
        values = trend_map[day]
        trend.append(StatisticsTrendPoint(date=day, **values))
    period_new = sum(point.total for point in trend)

    platforms = [
        StatisticsPlatform(
            platform=platform,
            total=values["total"],
            official=values["official"],
            community=values["community"],
            share=_rate(values["total"], period_new),
        )
        for platform, values in sorted(
            platform_map.items(), key=lambda item: item[1]["total"], reverse=True
        )
    ]
    identities = [
        StatisticsIdentity(identity=identity, total=count, share=_rate(count, period_new))
        for identity, count in sorted(identity_map.items(), key=lambda item: item[1], reverse=True)
    ]

    keyword_rows = await session.execute(
        select(ContentDailyStat.keyword, func.sum(ContentDailyStat.contents_new))
        .where(
            ContentDailyStat.keyword != "",
            ContentDailyStat.stat_date >= start,
            ContentDailyStat.stat_date <= today,
        )
        .group_by(ContentDailyStat.keyword)
        .order_by(func.sum(ContentDailyStat.contents_new).desc())
        .limit(12)
    )
    keywords = [
        StatisticsKeyword(keyword=keyword, contents=int(count or 0))
        for keyword, count in keyword_rows
    ]

    collection_rows = list(
        await session.execute(
            select(
                CollectionDailyStat,
                CollectTarget.display_name,
                CollectTarget.target_value,
                CollectTarget.platform,
                CollectTarget.target_type,
            )
            .join(CollectTarget, CollectTarget.id == CollectionDailyStat.target_id)
            .where(
                CollectionDailyStat.stat_date >= start,
                CollectionDailyStat.stat_date <= today,
            )
        )
    )
    collection_map: dict[date, dict[str, int]] = defaultdict(
        lambda: {
            "runs": 0,
            "failed": 0,
            "items_found": 0,
            "items_new": 0,
            "detailed_runs": 0,
            "items_fetched": 0,
            "items_filtered": 0,
            "items_updated": 0,
        }
    )
    target_map: dict[int, dict] = {}
    successful_runs = 0
    for row, display_name, target_value, platform, target_type in collection_rows:
        # 冷却跳过没有访问平台；进行中也还没有最终结果，均不进入成功率分母。
        if row.status not in (RunStatus.SUCCESS, RunStatus.PARTIAL, RunStatus.FAILED):
            continue
        successful_runs += row.runs if row.status == RunStatus.SUCCESS else 0
        daily = collection_map[row.stat_date]
        daily["runs"] += row.runs
        daily["failed"] += row.runs if row.status == RunStatus.FAILED else 0
        daily["items_found"] += row.items_found
        daily["items_new"] += row.items_new
        daily["detailed_runs"] += row.detailed_runs
        daily["items_fetched"] += row.items_fetched
        daily["items_filtered"] += row.items_filtered
        daily["items_updated"] += row.items_updated

        target = target_map.setdefault(
            row.target_id,
            {
                "target_id": row.target_id,
                "label": public_target_name(display_name, target_value),
                "platform": platform,
                "target_type": target_type,
                "runs": 0,
                "items_found": 0,
                "items_new": 0,
            },
        )
        target["runs"] += row.runs
        target["items_found"] += row.items_found
        target["items_new"] += row.items_new

    collection = []
    for offset in range(days):
        day = start + timedelta(days=offset)
        collection.append(StatisticsCollectionPoint(date=day, **collection_map[day]))
    targets = [
        StatisticsTarget(
            **values,
            yield_rate=_rate(values["items_new"], values["items_found"]),
        )
        for values in sorted(
            target_map.values(), key=lambda value: value["items_found"], reverse=True
        )
    ]

    run_count = sum(point.runs for point in collection)
    failed_runs = sum(point.failed for point in collection)
    period_found = sum(point.items_found for point in collection)
    period_run_new = sum(point.items_new for point in collection)
    latest_collection_at = await session.scalar(
        select(func.max(CollectRun.finished_at)).where(
            CollectRun.status.in_([RunStatus.SUCCESS, RunStatus.PARTIAL])
        )
    )
    details_since = await session.scalar(
        select(func.min(CollectRun.finished_at)).where(CollectRun.items_fetched.is_not(None))
    )

    recent_rows = await session.execute(
        select(CollectRun, CollectTarget.display_name, CollectTarget.target_value, CollectTarget.platform)
        .join(CollectTarget, CollectTarget.id == CollectRun.target_id)
        .order_by(CollectRun.started_at.desc())
        .limit(20)
    )
    recent_runs = [
        StatisticsRecentRun(
            id=run.id,
            target=public_target_name(display_name, target_value),
            platform=platform,
            status=str(run.status),
            started_at=run.started_at,
            finished_at=run.finished_at,
            duration_ms=run.duration_ms,
            items_fetched=run.items_fetched,
            items_filtered=run.items_filtered,
            items_found=run.items_found,
            items_new=run.items_new,
            items_updated=run.items_updated,
        )
        for run, display_name, target_value, platform in recent_rows
    ]

    return StatisticsOverview(
        ai=await _ai_statistics(session, start, today),
        range_days=days,
        generated_at=utcnow(),
        details_since=details_since,
        totals=StatisticsTotals(
            total_contents=total_contents,
            official_contents=official_contents,
            community_contents=max(0, total_contents - official_contents),
            period_new=period_new,
            collection_runs=run_count,
            failed_runs=failed_runs,
            success_rate=_rate(successful_runs, run_count),
            items_found=period_found,
            items_new=period_run_new,
            yield_rate=_rate(period_run_new, period_found),
            latest_collection_at=latest_collection_at,
        ),
        trend=trend,
        platforms=platforms,
        identities=identities,
        keywords=keywords,
        collection=collection,
        targets=targets,
        recent_runs=recent_runs,
    )
