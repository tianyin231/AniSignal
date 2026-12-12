"""定向修正游戏官号搜索归属与已有多证据事件。默认回滚，备份并核对后传 --apply。"""

import argparse
import asyncio
import json
from collections import defaultdict
from dataclasses import asdict

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.clock import utcnow
from app.communities import COMMUNITIES, sync_communities
from app.db import SessionLocal, engine
from app.models import (
    ANNOUNCE_CATEGORIES, CollectTarget, ContentSchedule, ContentVersion, Event, EventRevision,
    Evidence, ProductCandidate, ProductSignalEvidence, RawContent, RedeemCode, Source,
)
from app.services.events import AggStats, _aggregate_official, acquire_aggregation_lock, load_classified_contents
from app.services.ingest import unique_bilibili_owners


async def _move_videos(session: AsyncSession, games: set[str]) -> dict[int, str]:
    owners = await unique_bilibili_owners(session)
    keywords = defaultdict(set)
    for key, term in await session.execute(select(CollectTarget.community, CollectTarget.target_value).where(
        CollectTarget.platform == "bilibili", CollectTarget.target_type == "keyword_search",
    )):
        keywords[key].add(term)
    protected = select(Evidence.raw_content_id).join(Event).where(or_(
        Event.manual_locked.is_(True), Event.summary_status == "manual",
        Event.product_id.is_not(None), Evidence.role != "support",
    ))
    rows = await session.execute(
        select(RawContent, Source.external_id, ContentVersion)
        .join(Source, Source.id == RawContent.source_id)
        .join(ContentVersion, ContentVersion.id == RawContent.latest_version_id)
        .options(defer(RawContent.raw_json))
        .where(
            RawContent.platform == "bilibili", RawContent.content_type == "video",
            RawContent.hidden.is_(False), RawContent.community.in_(games),
            Source.identity == "official", Source.external_id.in_(owners),
            ~ContentVersion.parser_version.contains("+admin"), RawContent.id.notin_(protected),
            RawContent.id.notin_(select(ProductSignalEvidence.raw_content_id)),
            RawContent.id.notin_(select(ProductCandidate.raw_content_id).where(ProductCandidate.raw_content_id.is_not(None))),
        )
    )
    moved = {}
    for raw, mid, version in rows:
        old, new = raw.community, owners[mid]
        if new == old or not keywords[old].intersection(raw.matched_keywords or []):
            continue
        # 只更正归属，保留原始响应、内容指纹和当时的解析结果，杜绝伪造源站改动。
        session.add(ContentVersion(
            raw_content_id=raw.id, version=version.version + 1, title=version.title, text=version.text,
            normalized_json={**(version.normalized_json or {}), "community_change": {"from": old, "to": new}},
            parser_version=version.parser_version[:10] + "+admin", category=version.category,
        ))
        for model in (ContentSchedule, RedeemCode):
            await session.execute(update(model).where(
                model.raw_content_id == raw.id, model.community == old,
            ).values(community=new))
        await session.execute(update(RawContent).where(RawContent.id == raw.id).values(
            community=new, last_seen_at=raw.last_seen_at,
        ))
        moved[raw.id] = new
    await session.flush()
    return moved


async def repair(session: AsyncSession) -> dict:
    games = {key for key, meta in COMMUNITIES.items() if meta.active and meta.domain == "game"}
    await acquire_aggregation_lock(session, communities=games)
    moved = await _move_videos(session, games)
    stats = AggStats()
    evidence = defaultdict(set)
    protected = set()
    rows = await session.execute(
        select(Event, Evidence.raw_content_id, Evidence.role, RawContent.hidden, Source.identity)
        .join(Evidence, Event.id == Evidence.event_id)
        .join(RawContent, RawContent.id == Evidence.raw_content_id)
        .outerjoin(Source, Source.id == RawContent.source_id)
        .where(Event.is_active.is_(True), Event.community.in_(games), Event.product_id.is_(None),
               Event.identity == "official", Event.category.in_(ANNOUNCE_CATEGORIES))
    )
    for event, raw_id, role, hidden, identity in rows:
        evidence[event].add(raw_id)
        if event.manual_locked or event.summary_status == "manual" or role != "support" or hidden or identity != "official":
            protected.add(event.id)

    # 整组随官号迁移时保留原事件链接。其他单条事件不参与历史重算。
    event_ids, raw_ids = set(), set()
    for event, ids in evidence.items():
        if event.id in protected:
            continue
        targets = {moved.get(i, event.community) for i in ids}
        if len(targets) == 1 and event.community not in targets:
            event.community = targets.pop()
            event.last_updated_at = utcnow()
            event.summary = event.summary_status = event.summary_updated_at = None
            session.add(EventRevision(event_id=event.id, actor="engine", note="根据官方账号修正所属分区"))
            stats.touched_event_ids.append(event.id)
            stats.revisions_written += 1
        if len(ids) > 1:
            event_ids.add(event.id)
            raw_ids.update(ids)
    await session.flush()
    contents = await load_classified_contents(session, only_raw_ids=raw_ids)
    if {row.raw_id for row in contents} != raw_ids:
        raise ValueError("证据不完整，停止修复")
    await _aggregate_official(session, contents, stats, communities=games, event_ids=event_ids)
    await session.flush()
    return {"moved": moved, "checked": len(event_ids), "protected": len(protected), **asdict(stats)}


async def main(apply: bool) -> None:
    try:
        async with SessionLocal() as session:
            await sync_communities(session)
            result = await repair(session)
            if apply:
                await session.commit()
            else:
                await session.rollback()
            print(json.dumps({"applied": apply, **result}))
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="提交修正，默认仅预演")
    asyncio.run(main(parser.parse_args().apply))
