"""Bot 目标范围匹配、投递幂等入库与分区紧急播报推送（供 bot / extract / redeem_codes 共用）。"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.bot import BotDelivery, BotTarget
from app.services import bot_channels, bot_custom
from app.services.bot_access import matches_keywords, target_error
from app.services.bot_channels import annotate_candidates, subscribed_communities
from app.services.bot_preferences import resolve_target


def matches_target_scope(target: BotTarget, item: dict) -> bool:
    if not matches_keywords(target.config, item):
        return False
    if item.get("custom_feed"):
        return bot_custom.matches_scope(target, item)
    if not subscribed_communities(target):
        return False
    if target.config.get("channels"):
        sources = item.get("sources") or [item]
        selected = set(target.config["channels"])
        return all(selected.intersection(bot_channels.item_channels(source)) for source in sources)
    community = item.get("community")
    if not community:
        return not target.config.get("communities") and target.config.get("community", "all") == "all"
    return community in subscribed_communities(target)


async def create_delivery(session, target, kind, text, key, media=None, brief=None):
    row = await session.scalar(select(BotDelivery).where(BotDelivery.dedupe_key == key))
    if row:
        return row
    row = BotDelivery(
        target_id=target.id,
        kind=kind,
        body=text,
        media=list(media) if media else None,
        brief=brief,
        dedupe_key=key,
    )
    session.add(row)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        row = await session.scalar(select(BotDelivery).where(BotDelivery.dedupe_key == key))
    return row


async def _targets_for_community(session: AsyncSession, community: str) -> list[BotTarget]:
    rows = await session.scalars(select(BotTarget).where(BotTarget.enabled.is_(True)))
    targets = []
    for target in rows:
        if not target.config.get("updates_enabled"):
            continue
        if community in subscribed_communities(target):
            targets.append(target)
    return targets


async def push_community_notice(
    session: AsyncSession,
    community: str,
    kind: str,
    text: str,
    dedupe_key: str,
    *,
    brief: dict | None = None,
) -> int:
    delivered = 0
    if brief:
        sources = [source for item in brief.get("items", []) for source in (item.get("sources") or [item])]
        await annotate_candidates(session, sources)
    for target in await _targets_for_community(session, community):
        if await target_error(session, target):
            continue
        target = await resolve_target(session, target, "updates")
        if brief and not all(matches_target_scope(target, item) for item in brief.get("items", [])):
            continue
        if not brief and any(target.config.get(key) for key in ("channels", "keywords", "exclude_keywords")):
            continue
        await create_delivery(session, target, kind, text, f"{dedupe_key}:target:{target.id}", brief=brief)
        delivered += 1
    return delivered
