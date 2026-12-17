"""统一资讯读取：仅访问主数据库，页面和机器人共享发布判断。"""

from collections.abc import Sequence
from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import select

from app.clock import utcnow
from app.db import SessionLocal
from app.models import ContentVersion, NewsArchive
from app.services.ai_news import NEWS_STATS_HOURS, news_window_counts
from app.services.news_editorial import load_news_records
from app.services.news_import import date
from app.services.news_profiles import get_news_profile, should_strip_news_media
from app.services.news_publication import available, list_stories, matches_news, resolve_article, selected_score, source_item
from app.services.editorial_calls import get_policy


def publication_time(row):
    return row.raw.published_at or row.raw.collected_at


async def article_aliases(session, ids):
    if not ids:
        return {}
    values = await session.scalars(select(NewsArchive).where(NewsArchive.kind == "article",
        NewsArchive.raw_content_id.in_(ids)).order_by(NewsArchive.key))
    result = {}
    for value in values:
        result.setdefault(value.raw_content_id, value)
    return result


def article_id(row, aliases):
    alias = aliases.get(row.raw.id)
    return alias.key if alias else f"content-{row.raw.id}"


def revision(row, aliases):
    alias = aliases.get(row.raw.id)
    if alias:
        original = alias.payload.get("publication") or alias.payload.get("article") or {}
        return int(original.get("revision") or 1) + max(0, row.version.version - alias.payload.get("content_version", 1))
    return row.version.version


async def _visible_feed_records(session, now, hours, exclude_platforms, *, load_body=False, community: str = "ai"):
    records = await load_news_records(session, since=now - timedelta(hours=hours),
        until=now + timedelta(microseconds=1), load_body=load_body, community=community)
    return [row for row in records if row.raw.platform not in exclude_platforms and available(row, now)]


async def feed_stats(*, exclude_platforms=(), community: str = "ai"):
    async with SessionLocal() as session:
        now = utcnow()
        records = await _visible_feed_records(session, now, NEWS_STATS_HOURS, exclude_platforms, community=community)
        return news_window_counts((row.published_at for row in records), now)


def _feed_image(row) -> str | None:
    normalized = row.version.normalized_json or {}
    if should_strip_news_media(
        row.raw.community,
        extra=normalized.get("extra") or {},
        news=row.news,
        title=row.version.title or "",
        text=row.version.text or "",
        url=row.raw.url or "",
    ):
        return None
    media = normalized.get("media") or []
    return next((item if isinstance(item, str) else item.get("url") for item in media
        if isinstance(item, str) or isinstance(item, dict) and item.get("kind") == "image"), None)


async def feed(*, q="", topic="", kind="all", hours=168, sort="time", selected=False, limit=20, offset=0,
               exclude_platforms=(), include_stats=False, community: str = "ai"):
    async with SessionLocal() as session:
        if sort == "hot":
            entries = await list_stories(session, q=q, topic=topic, kind=kind, hours=hours, sort=sort, selected=selected,
                                         exclude_platforms=exclude_platforms, community=community)
            aliases = await article_aliases(session, [entry["id"] for entry in entries[offset:offset + limit]])
            items = []
            for entry in entries[offset:offset + limit]:
                alias = aliases.get(entry["id"])
                key = alias.key if alias else f"content-{entry['id']}"
                items.append({**entry, "id": "aihot:" + key, "path": f"/{community}/items/" + key, "engine": "anisignal"})
            return {"items": items, "total": len(entries), "topics": await topics(session, community=community),
                    "sources": [], "engine": "anisignal"}
        now = utcnow()
        records = await _visible_feed_records(
            session, now, hours, exclude_platforms, load_body=bool(q), community=community
        )
        policy = await get_policy(session)
        q_folded = q.casefold()
        rows = [row for row in reversed(records)
                if matches_news(row, kind=kind, topic=topic, q_folded=q_folded)
                and (not selected or selected_score(row, policy)[1])]
        page = rows[offset:offset + limit]
        if page:
            # 发布判断与分页先使用候选资料，只有当页需要完整正文和媒体。
            await session.execute(select(ContentVersion).where(ContentVersion.id.in_([row.version.id for row in page]))
                                  .execution_options(populate_existing=True))
        aliases = await article_aliases(session, [row.raw.id for row in page])
        items = []
        for row in page:
            score, chosen = selected_score(row, policy)
            key = article_id(row, aliases)
            items.append({**source_item(row), "id": "aihot:" + key, "path": f"/{community}/items/" + key,
                "engine": "anisignal", "score": score, "selected": chosen, "image": _feed_image(row),
                "sources": [], "developments": [], "report_count": 1, "source_count": 1, "participant_count": 1,
                "latest_at": row.published_at, "updated_at": row.review.updated_at})
        result = {"items": items, "total": len(rows), "topics": await topics(session, community=community),
                  "sources": [], "engine": "anisignal"}
        if include_stats and hours >= NEWS_STATS_HOURS:
            result["stats"] = news_window_counts((row.published_at for row in records), now)
        return result


async def topics(session, community: str = "ai"):
    return list(get_news_profile(community).topics)


async def sources(community: str = "ai"):
    async with SessionLocal() as session:
        from app.services.ai_news import source_status
        return [row.model_dump() for row in await source_status(session, community=community)]


async def bot_items(
    keywords,
    start_at,
    end_at,
    *,
    collected_after=None,
    all_matches=False,
    communities: Sequence[str] | None = None,
):
    async with SessionLocal() as session:
        records = await load_news_records(
            session, since=start_at, until=end_at, community=tuple(communities) if communities is not None else ("ai",)
        )
        policy = {} if all_matches else await get_policy(session)
        visible_at = utcnow() if all_matches else end_at
        selected = []
        for row in reversed(records):
            imported = row.news.get("imported_publication") or {}
            ready = max(row.review.updated_at, date((row.news.get("selection") or {}).get("scored_at")) or row.review.updated_at)
            if not available(row, visible_at):
                continue
            if not all_matches and (not selected_score(row, policy)[1] or imported.get("seat") is False or ready >= end_at):
                continue
            if collected_after and (ready <= collected_after or imported.get("backfill")):
                continue
            text = " ".join((row.version.title or "", row.version.text or "", row.news["headline"], row.news["summary"]))
            if keywords and not any(k.casefold() in text.casefold() for k in keywords):
                continue
            selected.append(row)
        if not all_matches:
            selected = selected[:200]
        aliases = await article_aliases(session, [row.raw.id for row in selected])
        output, seen = [], set()
        for row in selected:
            key = article_id(row, aliases)
            imported = row.news.get("imported_publication") or {}
            fact_id = imported.get("fact_id") or (f"event-{row.grouping.event_id}" if row.current and row.grouping.event_id else None)
            identity = key if all_matches else fact_id or key
            if identity in seen:
                continue
            seen.add(identity)
            news = {**row.news, "engine": "aihot", "engine_id": key, "revision": revision(row, aliases),
                "fact_id": fact_id, "allow_backfill": collected_after is None}
            output.append({"id": "aihot:" + key, "community": row.raw.community, "title": row.news["headline"],
                "source_title": row.version.title or "", "text": row.version.text or "", "summary": row.news["summary"],
                "key_points": [row.news["summary"]], "news": news, "url": row.raw.url, "image": None,
                "platform": row.raw.platform, "content_type": row.raw.content_type,
                "source": row.source.name if row.source else "来源未署名", "identity": row.source.identity if row.source else "unknown",
                "published_at": row.raw.published_at, "collected_at": row.raw.collected_at,
                "keywords": keywords or [], "strength": "strong", "category": "ai_news", "event_id": None,
                "importance": False, "content_ids": [row.raw.id] if all_matches else ["aihot:" + key]})
        return output


async def validate_bot_items(items):
    async with SessionLocal() as session:
        result = set()
        policy = await get_policy(session)
        for item in items:
            key = item["news"]["engine_id"]
            try:
                row, alias = await resolve_article(session, key, require_news=True, community=None)
            except HTTPException:
                continue
            if not available(row) or not selected_score(row, policy)[1]:
                continue
            aliases = {row.raw.id: alias} if alias else {}
            imported = row.news.get("imported_publication") or {}
            if imported.get("seat") is False or imported.get("backfill") and not item["news"].get("allow_backfill"):
                continue
            if revision(row, aliases) == item["news"]["revision"]:
                if all(not item["news"].get(field) or item["news"][field] == row.news.get(field)
                        for field in ["headline", "summary", "kind"]):
                    result.add("aihot:" + key)
        return result


async def request(path, *, method="GET", params=None, body=None, raw=False, missing_ok=False, community: str = "ai"):
    from app.services import news_details
    async with SessionLocal() as session:
        try:
            return await news_details.request(
                session, path, method=method, params=params or {}, body=body or {}, raw=raw, community=community
            )
        except HTTPException as exc:
            if exc.status_code == 404 and missing_ok:
                return None
            raise
