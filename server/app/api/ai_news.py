"""资讯快讯公开接口（支持 /api/ai-news 与通用 /api/news/{community}）：按来源发布时间排序，筛选通过也仍是待核实的转述。"""

from datetime import date, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import utcnow
from app.communities import COMMUNITIES, ensure_communities_synced, get_community
from app.db import get_session
from app.models import ContentReview, ContentVersion, RawContent, Source
from app.services.ai_news import (
    NewsSource,
    approved_news_query,
    raw_news_stats,
    reference_links,
    source_status,
)
from app.services.hidden_communities import request_blocks
from app.services.news_profiles import get_news_profile
from app.services.publication import publication_at, publication_column

router = APIRouter(prefix="/api/ai-news")
news_router = APIRouter(prefix="/api/news/{community}")


class NewsItem(BaseModel):
    id: int | str
    path: str | None = None
    headline: str
    summary: str
    original_title: str
    kind: Literal["report", "rumor"]
    topics: list[str]
    platform: str
    source_name: str
    source_role: str
    verification: Literal["pending", "unreviewed"] = "pending"
    published_at: datetime | None
    url: str | None
    references: list[dict]


class NewsList(BaseModel):
    items: list[NewsItem]
    total: int
    topics: list[str]
    sources: list[NewsSource]


async def _require_news_community(
    community: str, session: AsyncSession = Depends(get_session)
) -> str:
    await ensure_communities_synced(session, force=(community not in COMMUNITIES))
    meta = COMMUNITIES.get(community)
    if meta is None or meta.domain != "news":
        raise HTTPException(404, f"资讯分区不存在：{community}")
    return meta.key


def _blocked_platforms(request: Request, community: str = "ai") -> tuple[str, ...]:
    # 账号在资讯分区里屏蔽的来源平台；日报、周报等已发布的编辑产物不受影响。
    return request_blocks(request).raw_platforms(community)


async def _monitoring_sources(session: AsyncSession, engine_sources: list[dict], community: str = "ai"):
    # bridge 条目是文章作者；健康点阵应显示本系统的采集目标和原引擎的 RSS 入口。
    sources = await source_status(session, community=community)
    known = {(source.name, source.platform) for source in sources}
    return sources + [
        NewsSource.model_validate(source)
        for source in engine_sources
        if source["platform"] == "rss" and (source["name"], source["platform"]) not in known
    ]


async def _list_news(
    request: Request,
    *,
    community: str,
    q: str,
    topic: str,
    kind: Literal["all", "report", "rumor"],
    hours: int,
    include_raw: bool,
    limit: int,
    offset: int,
    session: AsyncSession,
):
    from app.services import aihot

    blocked = _blocked_platforms(request, community)
    profile = get_news_profile(community)
    if include_raw:
        from app.services.ai_news import raw_news_feed

        raw_items, total = await raw_news_feed(
            session, q=q, topic=topic, kind=kind, hours=hours,
            limit=limit, offset=offset, exclude_platforms=blocked, community=community,
        )
        return NewsList(
            items=[NewsItem.model_validate(item) for item in raw_items],
            total=total,
            topics=list(profile.topics),
            sources=await source_status(session, community=community),
        )
    if aihot.enabled():
        result = await aihot.feed(
            q=q, topic=topic, kind=kind, hours=hours, limit=limit, offset=offset,
            exclude_platforms=blocked, community=community,
        )
        result["sources"] = await _monitoring_sources(session, result["sources"], community=community)
        return result
    news = ContentReview.news
    id_query = (await approved_news_query(session, only_ids=True, community=community)).where(
        publication_column() >= utcnow() - timedelta(hours=hours)
    )
    if blocked:
        id_query = id_query.where(RawContent.platform.notin_(blocked))
    if kind != "all":
        id_query = id_query.where(news["kind"].as_string() == kind)
    if topic:
        # JSON 文本查询同时兼容 SQLite 开发库和 MySQL；词表限定可避免用户通配符。
        id_query = id_query.where(news["topics"].as_string().contains(f'"{topic}"', autoescape=True))
    if q.strip():
        id_query = id_query.where(or_(
            ContentVersion.title.icontains(q.strip(), autoescape=True),
            ContentVersion.text.icontains(q.strip(), autoescape=True),
            news["headline"].as_string().icontains(q.strip(), autoescape=True),
            Source.name.icontains(q.strip(), autoescape=True),
        ))
    total = await session.scalar(select(func.count()).select_from(id_query.subquery())) or 0
    page_ids = list(
        await session.scalars(
            id_query.order_by(publication_column().desc(), RawContent.id.desc())
            .limit(limit)
            .offset(offset)
        )
    )
    fetched = {
        row[0].id: row
        for row in (
            await session.execute(
                (await approved_news_query(session, community=community)).where(RawContent.id.in_(page_ids))
            )
        ).all()
    } if page_ids else {}
    rows = [fetched[cid] for cid in page_ids if cid in fetched]
    items = []
    for raw, version, source, review in rows:
        value = review.news
        items.append(NewsItem(
            id=raw.id, headline=value["headline"], summary=value["summary"],
            original_title=version.title or "", kind=value["kind"], topics=value["topics"],
            platform=raw.platform, source_name=source.name if source and source.name else "来源未署名",
            source_role="original" if raw.platform in {"x", "vndb"} else "secondary",
            published_at=publication_at(raw), url=raw.url,
            references=reference_links(version.text or ""),
        ))
    return NewsList(
        items=items, total=total, topics=list(profile.topics),
        sources=await source_status(session, community=community),
    )


async def _news_sources(session: AsyncSession, *, community: str):
    from app.services import aihot

    if aihot.enabled():
        upstream = await aihot.sources() if community == "ai" else await aihot.sources(community=community)
        return {
            "sources": await _monitoring_sources(session, upstream, community=community),
            "engine": "anisignal" if aihot.unified() else "aihot",
        }
    return {"sources": await source_status(session, community=community), "engine": "legacy"}


async def _news_events(
    request: Request,
    *,
    community: str,
    q: str,
    topic: str,
    kind: Literal["all", "report", "rumor"],
    hours: int,
    sort: Literal["time", "hot"],
    selected: bool,
    include_raw: bool,
    include_stats: bool,
    limit: int,
    offset: int,
    session: AsyncSession,
):
    from app.services import aihot

    blocked = _blocked_platforms(request, community)
    profile = get_news_profile(community)
    if include_raw and not selected and sort != "hot":
        from app.services.ai_news import raw_news_feed

        raw_items, total = await raw_news_feed(
            session, q=q, topic=topic, kind=kind, hours=hours,
            limit=limit, offset=offset, exclude_platforms=blocked, community=community,
        )
        result = {
            "items": raw_items,
            "total": total,
            "topics": list(profile.topics),
            "sources": await source_status(session, community=community),
            "engine": "anisignal",
        }
        if include_stats:
            result["stats"] = await raw_news_stats(session, exclude_platforms=blocked, community=community)
        return result
    if aihot.enabled():
        result = await aihot.feed(
            q=q, topic=topic, kind=kind, hours=hours, sort=sort, selected=selected, limit=limit,
            offset=offset, exclude_platforms=blocked, include_stats=include_stats and not include_raw,
            community=community,
        )
        result["sources"] = await _monitoring_sources(session, result["sources"], community=community)
        return result
    from app.services.news_publication import list_stories

    items = await list_stories(
        session, q=q, topic=topic, kind=kind, hours=hours, sort=sort, selected=selected,
        exclude_platforms=blocked, community=community,
    )
    return {
        "items": items[offset:offset + limit],
        "total": len(items),
        "topics": list(profile.topics),
        "sources": await source_status(session, community=community),
    }


async def _news_stats(
    request: Request, *, community: str, include_raw: bool, session: AsyncSession
):
    from app.services import aihot
    from app.services.news_publication import story_news_stats

    blocked = _blocked_platforms(request, community)
    if include_raw:
        return await raw_news_stats(session, exclude_platforms=blocked, community=community)
    if aihot.enabled():
        return await aihot.feed_stats(exclude_platforms=blocked, community=community)
    return await story_news_stats(session, exclude_platforms=blocked, community=community)


async def _news_edition(day: date | None, *, community: str, session: AsyncSession):
    from app.services import aihot

    if aihot.enabled():
        return await aihot.edition(day, community=community)
    from app.services.news_publication import read_news_edition

    return await read_news_edition(session, day=day, community=community)


async def _news_rss(request: Request, *, community: str, session: AsyncSession):
    from app.services import aihot

    if aihot.enabled():
        result = await aihot.request("/feed.xml", raw=True, community=community)
        from urllib.parse import urlsplit
        from xml.etree.ElementTree import fromstring

        parts = urlsplit(fromstring(result.content).findtext("channel/link") or "")
        origin = f"{parts.scheme}://{parts.netloc}"
        text = result.text.replace(origin + "/items/", origin + f"/{community}/items/").replace(
            origin + "/stories/", origin + f"/{community}/stories/"
        )
        return Response(text, media_type="application/rss+xml", headers={"Cache-Control": "no-store"})
    from datetime import timezone
    from email.utils import format_datetime
    from xml.etree.ElementTree import Element, SubElement, tostring
    from app.api.public import public_site_base
    from app.services.news_publication import list_stories

    base = public_site_base(request)
    prefix = get_community(community).label
    root = Element("rss", version="2.0")
    channel = SubElement(root, "channel")
    SubElement(channel, "title").text = f"AniSignal · {prefix} 精选"
    SubElement(channel, "link").text = f"{base}/{community}?mode=selected"
    SubElement(channel, "description").text = f"{prefix} 事件精选与后续进展，保留来源，报道仍待核实。"
    for entry in (await list_stories(session, selected=True, community=community))[:30]:
        item = SubElement(channel, "item")
        SubElement(item, "title").text = entry["headline"]
        SubElement(item, "link").text = base + f"/contents/{entry['id']}?community={community}"
        SubElement(item, "guid", isPermaLink="false").text = f"news-event:{entry['event_id']}"
        SubElement(item, "pubDate").text = format_datetime(entry["latest_at"].replace(tzinfo=timezone.utc))
        SubElement(item, "description").text = entry["summary"] + "\n" + "\n".join(
            f"{source['source_name']}：{source['url'] or ''}" for source in entry["sources"]
        )
    return Response(
        tostring(root, encoding="utf-8", xml_declaration=True),
        media_type="application/rss+xml",
        headers={"Cache-Control": "no-store"},
    )


async def _engine_public(
    path: str,
    request: Request,
    *,
    community: str,
    session: AsyncSession,
):
    """只代理公开读接口；内部接口和上游管理端永不对外开放。"""
    import re
    from app.services import aihot

    raw_match = re.fullmatch(r"items/raw-(\d+)(?:/original)?", path)
    if raw_match:
        from app.services.news_details import raw_article

        return await raw_article(session, int(raw_match[1]), community=community)
    if not aihot.enabled():
        raise HTTPException(404)
    if not re.fullmatch(
        r"(?:items/[A-Za-z0-9_-]+(?:/original)?|stories/[A-Za-z0-9_-]+(?:/followups)?|groups/[A-Za-z0-9_-]+/reports|reports/(?:daily|weekly|monthly)(?:/[A-Za-z0-9_-]+)?|topics(?:/[A-Za-z0-9_-]+)?|hot)",
        path,
    ):
        raise HTTPException(404)
    return await aihot.request("/api/site/" + path, params=dict(request.query_params), community=community)


async def _engine_media(request: Request, *, community: str):
    from app.services import aihot

    if not aihot.enabled():
        raise HTTPException(404)
    result = await aihot.request(
        "/api/img-proxy", params=dict(request.query_params), raw=True, community=community
    )
    return Response(
        result.content,
        media_type=result.headers.get("content-type", "image/webp"),
        headers={
            "Cache-Control": result.headers.get("cache-control", "private, max-age=60"),
            "X-Content-Type-Options": "nosniff",
        },
    )


# ---------- /api/ai-news（保留兼容地址，默认 community="ai"） ----------

@router.get("", response_model=NewsList)
async def list_news(
    request: Request,
    q: str = Query(default="", max_length=100),
    topic: str = Query(default="", max_length=30),
    kind: Literal["all", "report", "rumor"] = "all",
    hours: int = Query(default=168, ge=1, le=720),
    include_raw: bool = Query(default=False),
    limit: int = Query(default=20, ge=1, le=50),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
):
    return await _list_news(
        request, community="ai", q=q, topic=topic, kind=kind, hours=hours,
        include_raw=include_raw, limit=limit, offset=offset, session=session,
    )


@router.get("/sources")
async def news_sources(session: AsyncSession = Depends(get_session)):
    return await _news_sources(session, community="ai")


@router.get("/events")
async def news_events(
    request: Request,
    q: str = Query(default="", max_length=100),
    topic: str = Query(default="", max_length=30),
    kind: Literal["all", "report", "rumor"] = "all",
    hours: int = Query(default=168, ge=1, le=720),
    sort: Literal["time", "hot"] = "time",
    selected: bool = False,
    include_raw: bool = Query(default=False),
    include_stats: bool = False,
    limit: int = Query(default=20, ge=1, le=50),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
):
    return await _news_events(
        request, community="ai", q=q, topic=topic, kind=kind, hours=hours,
        sort=sort, selected=selected, include_raw=include_raw, include_stats=include_stats,
        limit=limit, offset=offset, session=session,
    )


@router.get("/stats")
async def news_stats(request: Request, include_raw: bool = False, session: AsyncSession = Depends(get_session)):
    return await _news_stats(request, community="ai", include_raw=include_raw, session=session)


@router.get("/edition")
async def news_edition(day: date | None = None, session: AsyncSession = Depends(get_session)):
    return await _news_edition(day, community="ai", session=session)


@router.get("/rss.xml")
async def news_rss(request: Request, session: AsyncSession = Depends(get_session)):
    return await _news_rss(request, community="ai", session=session)


@router.get("/engine/{path:path}")
async def engine_public(path: str, request: Request, session: AsyncSession = Depends(get_session)):
    return await _engine_public(path, request, community="ai", session=session)


@router.get("/media")
async def engine_media(request: Request):
    return await _engine_media(request, community="ai")


# ---------- /api/news/{community}（所有 domain="news" 资讯分区通用入口） ----------

@news_router.get("", response_model=NewsList)
async def list_community_news(
    request: Request,
    community: str = Depends(_require_news_community),
    q: str = Query(default="", max_length=100),
    topic: str = Query(default="", max_length=30),
    kind: Literal["all", "report", "rumor"] = "all",
    hours: int = Query(default=168, ge=1, le=720),
    include_raw: bool = Query(default=False),
    limit: int = Query(default=20, ge=1, le=50),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
):
    return await _list_news(
        request, community=community, q=q, topic=topic, kind=kind, hours=hours,
        include_raw=include_raw, limit=limit, offset=offset, session=session,
    )


@news_router.get("/sources")
async def community_news_sources(
    community: str = Depends(_require_news_community),
    session: AsyncSession = Depends(get_session),
):
    return await _news_sources(session, community=community)


@news_router.get("/events")
async def community_news_events(
    request: Request,
    community: str = Depends(_require_news_community),
    q: str = Query(default="", max_length=100),
    topic: str = Query(default="", max_length=30),
    kind: Literal["all", "report", "rumor"] = "all",
    hours: int = Query(default=168, ge=1, le=720),
    sort: Literal["time", "hot"] = "time",
    selected: bool = False,
    include_raw: bool = Query(default=False),
    include_stats: bool = False,
    limit: int = Query(default=20, ge=1, le=50),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
):
    return await _news_events(
        request, community=community, q=q, topic=topic, kind=kind, hours=hours,
        sort=sort, selected=selected, include_raw=include_raw, include_stats=include_stats,
        limit=limit, offset=offset, session=session,
    )


@news_router.get("/stats")
async def community_news_stats(
    request: Request,
    community: str = Depends(_require_news_community),
    include_raw: bool = False,
    session: AsyncSession = Depends(get_session),
):
    return await _news_stats(request, community=community, include_raw=include_raw, session=session)


@news_router.get("/edition")
async def community_news_edition(
    community: str = Depends(_require_news_community),
    day: date | None = None,
    session: AsyncSession = Depends(get_session),
):
    return await _news_edition(day, community=community, session=session)


@news_router.get("/rss.xml")
async def community_news_rss(
    request: Request,
    community: str = Depends(_require_news_community),
    session: AsyncSession = Depends(get_session),
):
    return await _news_rss(request, community=community, session=session)


@news_router.get("/engine/{path:path}")
async def community_engine_public(
    path: str,
    request: Request,
    community: str = Depends(_require_news_community),
    session: AsyncSession = Depends(get_session),
):
    return await _engine_public(path, request, community=community, session=session)


@news_router.get("/media")
async def community_engine_media(
    request: Request,
    community: str = Depends(_require_news_community),
):
    return await _engine_media(request, community=community)
