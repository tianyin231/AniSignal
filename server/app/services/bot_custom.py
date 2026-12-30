"""将站点维护的定制信息源接入现有通知，不再次采集或进入公共事件库。"""

from sqlalchemy import and_, func, select

from app.custom_presets import CUSTOM_PRESETS
from app.models import CustomFeed, CustomFeedItem, CustomSourceItem
from app.services.bot_preferences import accessible_feeds, client_user


def public_feed_query():
    return select(CustomFeed).where(CustomFeed.user_id.is_(None), CustomFeed.is_public.is_(True),
        CustomFeed.enabled.is_(True), CustomFeed.status == "active")


async def candidates(session, target, keywords, start_at, end_at, *, collected_after=None, all_matches=False, alerts_only=False):
    result = []
    selected = []
    for key in target.config.get("custom_feeds", []):
        preset = CUSTOM_PRESETS[key]
        feeds = public_feed_query().where(CustomFeed.platform == preset["platform"],
            CustomFeed.kind == preset["kind"], CustomFeed.target_value == preset["target_value"])
        for feed in await session.scalars(feeds):
            selected.append((feed, {"preset": key, "feed_id": feed.id}, preset["name"], "official", False))
    if ids := target.config.get("custom_feed_ids", []):
        user = await client_user(session, target.client_id)
        for feed in await session.scalars(accessible_feeds(user.id if user else None).where(CustomFeed.id.in_(ids))):
            is_other_user = user is not None and feed.user_id is not None and feed.user_id != user.id
            selected.append((feed, {"feed_id": feed.id}, feed.name, "community", is_other_user))
    for feed, info, name, identity, is_other_user in selected:
        published = func.coalesce(CustomFeedItem.published_at, CustomFeedItem.collected_at) if all_matches else CustomFeedItem.published_at
        query = select(CustomFeedItem, CustomSourceItem.normalized).outerjoin(CustomSourceItem, and_(
            CustomSourceItem.source_id == feed.source_id,
            CustomSourceItem.external_id == CustomFeedItem.external_id)).where(
            CustomFeedItem.feed_id == feed.id, published >= start_at,
            published < end_at if all_matches else published <= end_at)
        if alerts_only:
            if feed.kind == "page_watch" and is_other_user:
                # 不向其他登录用户暴露创建者的私有关键词提醒规则，仅跳过初始基线快照。
                query = query.where(~CustomFeedItem.external_id.like("pw:%:init:%"))
            else:
                query = query.where(CustomFeedItem.notify_eligible.is_(True))
        if collected_after:
            query = query.where(CustomFeedItem.collected_at > collected_after)
        query = query.order_by(published.desc(), CustomFeedItem.id.desc())
        if not all_matches:
            query = query.limit(100)
        for item, normalized in (await session.execute(query)).all():
            text = (normalized or {}).get("text") or ""
            if keywords and not any(term.casefold() in f"{item.title} {text}".casefold() for term in keywords):
                continue
            result.append({"id": f"custom:{feed.source_id}:{item.external_id}",
                "custom_feed": info,
                "title": item.title or name, "text": text,
                "source": name, "identity": identity, "community": "",
                "platform": item.platform, "content_type": item.content_type,
                "url": item.url, "image": item.cover, "published_at": item.published_at,
                "collected_at": item.collected_at, "strength": "strong", "importance": False})
    return result


def matches_scope(target, item):
    info = item["custom_feed"]
    return (info.get("preset") in target.config.get("custom_feeds", []) if info.get("preset")
            else info["feed_id"] in target.config.get("custom_feed_ids", []))


async def valid_item(session, item, target=None):
    info = item["custom_feed"]
    if not info.get("preset"):
        if target is None or not matches_scope(target, item):
            return False
        user = await client_user(session, target.client_id)
        return await session.scalar(accessible_feeds(user.id if user else None).where(CustomFeed.id == info["feed_id"])) is not None
    preset = CUSTOM_PRESETS.get(info["preset"])
    if not preset:
        return False
    return await session.scalar(public_feed_query().where(CustomFeed.id == info["feed_id"],
        CustomFeed.platform == preset["platform"], CustomFeed.kind == preset["kind"],
        CustomFeed.target_value == preset["target_value"])) is not None
