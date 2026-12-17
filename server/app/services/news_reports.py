"""资讯日报读取及历史刊物兼容；只读取已生成结果，不在网页请求中调用模型。"""

from copy import deepcopy
from datetime import date
from xml.etree.ElementTree import Element, SubElement, tostring

from fastapi import HTTPException
from sqlalchemy import select

from app.communities import get_community
from app.config import get_settings
from app.models import NewsArchive, NewsEdition
from app.services import native_news
from app.services.news_publication import resolve_article


async def _catalog(session, kind, *, counts=False, community: str = "ai"):
    if kind not in {"daily", "weekly", "monthly"}:
        raise HTTPException(404)
    result = {}
    if community == "ai":
        # 详情只需期号和相邻日期。目录计数沿用历史刊物优先的规则，无需解析文章别名。
        columns = [NewsArchive.key]
        if counts:
            columns.append(NewsArchive.payload)
        rows = await session.execute(select(*columns).where(
            NewsArchive.kind == "report", NewsArchive.key.startswith(kind + "/")))
        for row in rows:
            content = row.payload["content"] if counts else {}
            result[row.key.split("/", 1)[1]] = (
                sum(len(v.get("items", [])) for v in content.get("sections", []))
                + len(content.get("highlights", [])) + len(content.get("flashes", []))
            )
    if kind == "daily":
        columns = [NewsEdition.day]
        if counts:
            columns.append(NewsEdition.content)
        for row in await session.execute(select(*columns).where(NewsEdition.community == community)):
            result.setdefault(str(row.day), len(row.content.get("items", [])) if counts else 0)
    return result


async def _issue(session, kind, key, *, community: str = "ai"):
    if community == "ai":
        archived = await session.scalar(select(NewsArchive.payload).where(
            NewsArchive.kind == "report", NewsArchive.key == f"{kind}/{key}"))
        if archived is not None:
            return archived
    if kind != "daily":
        raise HTTPException(404, "本期尚未发布")
    row = await session.scalar(select(NewsEdition).where(
        NewsEdition.community == community, NewsEdition.day == date.fromisoformat(key)))
    if row is None:
        raise HTTPException(404, "本期尚未发布")
    items = row.content.get("items", [])
    aliases = await native_news.article_aliases(session, [item["id"] for item in items])
    citations = [{"itemId": aliases[item["id"]].key if item["id"] in aliases else f"content-{item['id']}",
                  "title": item["headline"], "summary": item["summary"], "sourceName": item["source_name"],
                  "sourceUrl": item.get("url"), "sourceVersions": item.get("source_versions")} for item in items]
    return {"generated_at": row.created_at.isoformat(),
            "content": {"lead": None, "highlights": [], "sections": [{"label": "本期精选", "items": citations}], "flashes": []}}


async def citation(session, value):
    item = deepcopy(value) if isinstance(value, dict) else {"itemId": value}
    key = item.get("itemId") or item.get("id")
    item["itemId"] = key
    item.setdefault("title", "已撤下的报道")
    item.setdefault("summary", None)
    item.setdefault("sourceName", "")
    item.setdefault("sourceUrl", "")
    try:
        row, alias = await resolve_article(session, key)
        versions = item.get("sourceVersions")
        expected = versions.get(str(row.raw.id)) if versions else None
        if expected and (row.raw.content_hash, row.version.version) != tuple(expected[:2]):
            raise HTTPException(404)
        if not versions and alias and alias.payload.get("content_hash") != row.raw.content_hash:
            raise HTTPException(404)
        item["available"] = True
        fact = (row.news.get("imported_publication") or {}).get("fact_id")
        item["factId"] = (f"imported:{fact}" if fact is not None else
                          f"event:{row.grouping.event_id}" if row.current and row.grouping.event_id else None)
        if not isinstance(value, dict):
            item.update(title=row.news["headline"], summary=row.news["summary"],
                sourceName=row.source.name if row.source else "来源未署名", sourceUrl=row.raw.url)
    except HTTPException:
        item["available"] = False
        item["summary"], item["sourceUrl"] = None, ""
    item.pop("sourceVersions", None)
    return item


def _distinct_citations(items):
    seen, selected = set(), []
    for item in items:
        key = item.get("factId") or item["itemId"]
        if key in seen:
            continue
        seen.add(key)
        selected.append(item)
    return selected


async def report(session, kind, key, *, community: str = "ai"):
    keys = sorted(await _catalog(session, kind, community=community))
    if key == "latest-page":
        if not keys:
            return None
        key = keys[-1]
    if key not in keys:
        raise HTTPException(404, "本期尚未发布")
    row = await _issue(session, kind, key, community=community)
    content = deepcopy(row["content"])
    sections = [{**section, "items": _distinct_citations([await citation(session, item) for item in section.get("items", [])])}
        for section in content.get("sections", [])]
    for section in sections:
        if any(not item["available"] for item in section["items"]):
            section["summary"] = None
    lead = content.get("lead")
    if content.get("leadItemId") and not (await citation(session, content["leadItemId"]))["available"]:
        lead = None
    index = keys.index(key)
    label = {"daily": "日报", "weekly": "周报", "monthly": "月报"}[kind]
    prefix = get_community(community).label
    return {"kind": kind, "key": key, "title": f"{prefix} {label} · {key}", "issueNumber": index + 1,
        "generatedAt": row.get("generated_at") or row.get("created_at"), "lead": lead,
        "overview": content.get("overview"), "highlights": _distinct_citations([await citation(session, v) for v in content.get("highlights", [])]),
        "sections": sections, "flashes": _distinct_citations([await citation(session, v) for v in content.get("flashes", [])]),
        "prev": keys[index - 1] if index else None, "next": keys[index + 1] if index + 1 < len(keys) else None}


async def request(session, path, *, community: str = "ai"):
    kind, _, key = path.partition("/")
    if key == "latest-page":
        return {"report": await report(session, kind, key, community=community)}
    if key:
        return await report(session, kind, key, community=community)
    counts = await _catalog(session, kind, counts=True, community=community)
    label = {"daily": "日报", "weekly": "周报", "monthly": "月报"}[kind]
    prefix = get_community(community).label
    return {"items": [{"key": key, "title": f"{prefix} {label} · {key}",
                       "issueNumber": index + 1, "count": counts[key]}
                      for index, key in reversed(list(enumerate(sorted(counts))))]}


async def rss(*, community: str = "ai"):
    data = await native_news.feed(selected=True, limit=30, community=community)
    base = get_settings().public_base_url.rstrip("/")
    prefix = get_community(community).label
    root = Element("rss", version="2.0")
    channel = SubElement(root, "channel")
    SubElement(channel, "title").text = f"AniSignal · {prefix} 精选"
    SubElement(channel, "link").text = f"{base}/{community}"
    SubElement(channel, "description").text = f"{prefix} 资讯与来源"
    for item in data["items"]:
        entry = SubElement(channel, "item")
        SubElement(entry, "title").text = item["headline"]
        SubElement(entry, "link").text = base + item["path"]
        SubElement(entry, "guid", isPermaLink="false").text = str(item["id"])
        SubElement(entry, "description").text = item["summary"]
    return tostring(root, encoding="utf-8", xml_declaration=True)
