"""全站早报与关键词通知：候选筛选、AI 精炼、投递记录与每日批处理。"""

import json
import logging
import re
import time
from datetime import date, datetime, time as day_time, timedelta, timezone
from html import escape, unescape
from urllib.parse import urlparse, urlunparse

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.clock import BJ_TZ as SHANGHAI, utcnow
from app.communities import feed_community_keys
from app.services.feed_preferences import preference_conditions
from app.models import (
    ContentTranslation,
    ContentVersion,
    Event,
    EventRevision,
    Evidence,
    NotificationDelivery,
    RawContent,
    Source,
    User,
    UserKeyword,
)
from app.services.classify import HIDDEN_CATEGORIES
from app.services.email_templates import document, notice_email
from app.services.mailer import send_email
from app.services.account_limits import reserve_email
from app.services.publication import publication_at, publication_column

logger = logging.getLogger(__name__)

MAX_ITEMS = 5

_LOW_SIGNAL_NOTIFICATION_PATTERNS = (
    re.compile(r"(?:reaction|反应|锐评|破防|泪崩)", re.IGNORECASE),
    re.compile(r"看.{0,16}(?:pv|动画|短片|剧情)", re.IGNORECASE),
    re.compile(r"(?:配队|伤害|矩阵|轮椅轴|手法|深塔|满星|速通)"),
    re.compile(r"(?:绘画过程|同人|手书|cosplay|cos|only|电台)", re.IGNORECASE),
)


def _is_low_signal_notification(item: dict) -> bool:
    """通知宁缺毋滥：过滤个人开箱、反应视频、攻略与二创。"""
    if item.get("identity") == "official":
        return False
    if item.get("category") in {"unboxing", "review", "arrived"}:
        return True
    title = _plain(str(item.get("title") or ""))
    return any(pattern.search(title) for pattern in _LOW_SIGNAL_NOTIFICATION_PATTERNS)


def _summary_respects_identity(item: dict, summary: str) -> bool:
    if item.get("identity") == "official":
        return True
    return re.search(r"(?:官方发布|官方宣布|正式官宣|官宣)", summary) is None


def beijing_today(now: datetime | None = None) -> date:
    value = now or utcnow()
    return value.replace(tzinfo=timezone.utc).astimezone(SHANGHAI).date()


_IMPORTANT_OFFICIAL = {"version_update", "presale", "balance", "shipping", "delay"}
_SUMMARY_NOTES = ("AI 摘要更新", "安全回退摘要更新")


def _important(event: Event) -> bool:
    return event.is_active and (
        event.importance or (event.identity == "official" and event.category in _IMPORTANT_OFFICIAL)
    )


def _business_revision(revision: EventRevision) -> bool:
    if revision.actor == "repair":
        return False
    if revision.note.startswith((*_SUMMARY_NOTES, "人工锁定，", "解除锁定，")):
        return False
    if revision.note.startswith("人工编辑字段："):
        fields = {field.strip() for field in revision.note.split("：", 1)[1].split(",")}
        return bool(fields - {"summary", "manual_locked"})
    return True


async def _matching_items(session: AsyncSession, user: User, event: Event) -> list[dict]:
    keywords = await enabled_keywords(session, user.id)
    if not keywords:
        return []
    ids = list(await session.scalars(select(Evidence.raw_content_id).where(
        Evidence.event_id == event.id, Evidence.role != "excluded",
    )))
    items = await load_candidates(
        session, keywords, datetime(1970, 1, 1), utcnow() + timedelta(seconds=1),
        content_ids=ids, preferences=user.feed_preferences,
        extra_conditions=(RawContent.community == event.community,),
    )
    # 正文弱匹配须经过 AI 复核；即时通道只采纳标题和明确采集关注词。
    return [item for item in items if item["strength"] == "strong"][:5]


def morning_window(day: date) -> tuple[datetime, datetime]:
    """当天早报覆盖前一日 07:50 至当天 07:50（北京时间）。"""
    end_local = datetime.combine(day, day_time(7, 50), tzinfo=SHANGHAI)
    start_local = end_local - timedelta(days=1)
    return (
        start_local.astimezone(timezone.utc).replace(tzinfo=None),
        end_local.astimezone(timezone.utc).replace(tzinfo=None),
    )


def _plain(text: str) -> str:
    import bleach

    value = unescape(bleach.clean(text or "", tags=[], strip=True))
    return re.sub(r"\s+", " ", value).strip()


def _safe_url(value: str | None) -> str | None:
    if not value:
        return None
    try:
        parsed = urlparse(value.strip())
    except ValueError:
        return None
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    if parsed.scheme == "http" and parsed.hostname and parsed.hostname.endswith("hdslb.com"):
        parsed = parsed._replace(scheme="https")
    return urlunparse(parsed)


def is_empty_dynamic_item(item: dict) -> bool:
    """动态的占位标题、事件摘要不算采集正文；纯图片动态仍可推送。"""
    sources = item.get("sources")
    if sources:
        return all(is_empty_dynamic_item(source) for source in sources)
    url = urlparse(_safe_url(item.get("url")) or "")
    is_dynamic = (
        item.get("platform") == "bilibili" and item.get("content_type") == "dynamic"
    ) or url.hostname == "t.bilibili.com" or (
        url.hostname in {"www.bilibili.com", "bilibili.com"}
        and url.path.startswith("/opus/")
    )
    if not is_dynamic or _plain(item.get("text") or ""):
        return False
    media = [item.get("image"), *(item.get("media") or [])]
    return not any(isinstance(value, str) and _safe_url(value) for value in media)


def _email_image_url(value: str | None) -> str | None:
    """邮件只引用远程图片；B 站原图过大时使用同源缩放地址。"""
    safe = _safe_url(value)
    if not safe:
        return None
    parsed = urlparse(safe)
    if parsed.hostname and parsed.hostname.endswith("hdslb.com") and "@" not in parsed.path:
        parsed = parsed._replace(path=f"{parsed.path}@672w_1e_1c.jpg")
        return urlunparse(parsed)
    return safe


def _bot_image_url(value: str | None) -> str | None:
    """机器人/QQ 推送用原图：去掉 B 站 CDN 的 @宽x 缩略图后缀。"""
    safe = _safe_url(value)
    if not safe:
        return None
    parsed = urlparse(safe)
    path = parsed.path
    if parsed.hostname and parsed.hostname.endswith("hdslb.com") and "@" in path:
        path = path.split("@", 1)[0]
        parsed = parsed._replace(path=path)
        return urlunparse(parsed)
    return safe


async def enabled_keywords(session: AsyncSession, user_id: int) -> list[str]:
    return [
        row
        for row in await session.scalars(
            select(UserKeyword.keyword)
            .where(UserKeyword.user_id == user_id, UserKeyword.enabled.is_(True))
            .order_by(UserKeyword.id)
        )
    ]


async def load_candidates(
    session: AsyncSession,
    keywords: list[str] | None,
    start_at: datetime,
    end_at: datetime,
    *,
    community: str = "all",
    collected_after: datetime | None = None,
    preferences: dict | None = None,
    text_limit: int | None = 800,
    content_ids: list[int] | None = None,
    extra_conditions: tuple = (),
    all_matches: bool = False,
) -> list[dict]:
    """None 表示全站早报；关键词通知只取明确命中内容，正文命中交给 AI 复核。"""
    if keywords == [] or content_ids == []:
        return []
    published = publication_column(fallback=True)
    # 独立主题流默认不混入全站早报，管理端显式勾选「纳入早报与汇总」后才放行。
    from app.communities import get_community
    excluded_feeds = tuple(k for k in feed_community_keys() if not get_community(k).include_in_digest)
    id_query = (
        select(RawContent.id)
        .join(ContentVersion, ContentVersion.id == RawContent.latest_version_id)
        .where(RawContent.visible, *extra_conditions)
        .join(Source, RawContent.source_id == Source.id, isouter=True)
        .join(ContentTranslation, ContentTranslation.raw_content_id == RawContent.id, isouter=True)
        .where(
            published >= start_at,
            published < end_at,
            RawContent.platform != "xiaoheihe",
            *([RawContent.community.notin_(excluded_feeds)] if excluded_feeds else []),
            *preference_conditions(preferences),
            *([RawContent.community == community] if community != "all" else []),
            *([RawContent.collected_at > collected_after] if collected_after else []),
            *([RawContent.id.in_(content_ids)] if content_ids is not None else []),
            or_(
                ContentVersion.category.notin_(HIDDEN_CATEGORIES),
                ContentVersion.category.is_(None),
            ),
        )
        .order_by(published.desc(), RawContent.id.desc())
    )
    if keywords is None and not all_matches:
        id_query = id_query.limit(200)

    # 两阶段先取排序后的 ID 再分批水合，避免大正文/JSON 撑爆 MySQL sort_buffer（1038），
    # 同时保留“最多 200 条命中、不全量载入正文”的内存边界。
    ordered_ids = list(await session.scalars(id_query))
    candidates: list[dict] = []
    chunk_size = 200
    for start in range(0, len(ordered_ids), chunk_size):
        chunk = ordered_ids[start : start + chunk_size]
        hydrated = {
            row[0].id: row
            for row in (
                await session.execute(
                    select(RawContent, ContentVersion, Source, ContentTranslation)
                    .options(defer(Source.raw_json))
                    .join(ContentVersion, ContentVersion.id == RawContent.latest_version_id)
                    .join(Source, RawContent.source_id == Source.id, isouter=True)
                    .join(ContentTranslation, ContentTranslation.raw_content_id == RawContent.id, isouter=True)
                    .where(RawContent.id.in_(chunk))
                )
            ).all()
        }
        for cid in chunk:
            pair = hydrated.get(cid)
            if pair is None:
                continue
            raw, version, source, translation = pair
            title = _plain(version.title or raw.external_id)
            text = _plain(version.text or "")
            translated = _plain(translation.text if translation else "")
            title_folded = title.casefold()
            body_folded = f"{text}\n{translated}".casefold()
            provenance = [str(item).casefold() for item in (raw.matched_keywords or [])]
            strong: list[str] = []
            weak: list[str] = []
            for keyword in keywords or []:
                folded = keyword.casefold()
                if folded in title_folded or folded in provenance:
                    strong.append(keyword)
                elif folded in body_folded:
                    weak.append(keyword)
            if keywords is not None and not strong and not weak:
                continue
            normalized = version.normalized_json or {}
            media = normalized.get("media") if isinstance(normalized, dict) else []
            images = [
                safe for value in (media if isinstance(media, list) else [])
                if isinstance(value, str) and (safe := _bot_image_url(value))
            ]
            candidate = {
                "id": raw.id,
                "community": raw.community,
                "title": title,
                "text": (translated or text)[:text_limit],
                "url": _safe_url(raw.url),
                "image": images[0] if images else None,
                "media": images,
                "platform": raw.platform,
                "content_type": raw.content_type,
                "source": source.name if source else None,
                "identity": source.identity if source else "unknown",
                # 采集时间只供窗口筛选和排序，不能冒充原始发布时间。
                "published_at": publication_at(raw),
                "collected_at": raw.collected_at,
                "keywords": strong or weak,
                "strength": "strong" if keywords is None or strong else "weak",
                "category": version.category,
            }
            if all_matches and translated:
                candidate["original_text"] = text
            if not is_empty_dynamic_item(candidate):
                candidates.append(candidate)
                if not all_matches and len(candidates) == 200:
                    return candidates
    return candidates


async def _event_map(session: AsyncSession, content_ids: list[int]) -> dict[int, Event]:
    if not content_ids:
        return {}
    rows = await session.execute(
        select(Evidence.raw_content_id, Event)
        .join(Event, Event.id == Evidence.event_id)
        .join(RawContent, RawContent.id == Evidence.raw_content_id)
        .where(
            Evidence.raw_content_id.in_(content_ids),
            RawContent.community == Event.community,
            RawContent.visible,
            Evidence.role != "excluded",
            Event.is_active.is_(True),
        )
        .order_by(Event.importance.desc(), Event.last_updated_at.desc())
    )
    result: dict[int, Event] = {}
    for content_id, event in rows:
        result.setdefault(content_id, event)
    return result


async def group_candidates(session: AsyncSession, candidates: list[dict], *, use_event_summary: bool = True) -> list[dict]:
    """同一事件的跨平台内容只保留一条，关键词和证据 ID 合并。"""
    events = await _event_map(session, [item["id"] for item in candidates])
    grouped: dict[str, dict] = {}
    for item in candidates:
        event = events.get(item["id"])
        key = f"event:{event.id}" if event else f"content:{item['id']}"
        existing = grouped.get(key)
        if existing:
            existing["content_ids"].append(item["id"])
            existing["keywords"] = sorted({*existing["keywords"], *item["keywords"]})
            if item.get("ai_summary") and not existing.get("ai_summary"):
                existing["ai_summary"] = item["ai_summary"]
            if item.get("image") and not existing.get("image"):
                existing["image"] = item["image"]
                existing["media"] = item.get("media") or []
            continue
        grouped[key] = {
            **item,
            "source_title": item["title"],
            "title": event.title if event and use_event_summary else item["title"],
            "summary": (event.summary or event.conclusion) if event and use_event_summary else item["text"],
            "event_id": event.id if event else None,
            "importance": bool(event.importance) if event else False,
            "content_ids": [item["id"]],
        }
    return sorted(
        grouped.values(),
        key=lambda item: (
            item["identity"] == "official",
            item["importance"],
            item.get("published_at") or item.get("collected_at") or datetime.min,
        ),
        reverse=True,
    )


async def ai_curate(
    session: AsyncSession,
    user_id: int,
    keywords: list[str],
    candidates: list[dict],
) -> tuple[list[dict] | None, str | None]:
    """让 AI 只从既有候选中筛选并精炼；返回 None 表示 AI 不可用或失败。"""
    from app.services.ai import (
        _summary_supported,
        ai_available,
        chat,
        get_ai_config,
        record_usage,
    )

    eligible = [item for item in candidates if not _is_low_signal_notification(item)]
    if not eligible:
        return [], None
    config = await get_ai_config(session)
    if not ai_available(config):
        return None, "AI 尚未配置"
    payload = [
        {
            "id": item["id"],
            "title": item["title"][:240],
            "text": item["text"][:800],
            "identity": item["identity"],
            "source": item["source"],
            "category": item["category"],
            "published_at": item["published_at"].isoformat() if item.get("published_at") else None,
            "literal_keywords": item["keywords"],
        }
        for item in eligible[:30]
    ]
    system = (
        "你是游戏资讯早报编辑，只能根据输入候选生成 JSON："
        '{"items":[{"id":1,"summary":"80字以内事实摘要"}]}。'
        "根据指定范围筛选：早报在传入候选的游戏范围内筛选，不要求命中个人关键词；关键词通知须以用户关键词为主题。"
        "只保留提供可核实新事实的内容，最多5条；没有合格内容就返回空数组，宁缺毋滥；"
        "抽奖、签到、泛闲聊、标题党、传闻预测、纯观看反应、攻略配队、伤害展示、开箱晒单、二创、情绪表达、无证据指控和仅顺带提及关键词的内容一律不要选；"
        "普通用户内容只有明确提供发售、预售、发货、延期或质量售后等新事实时才可入选；"
        "摘要要用一句自然中文说明发生了什么和新增了什么，不得照抄标题或视频简介，也不要写空泛评价；"
        "官方预告应明确说明官方发布了什么角色、版本、活动或商品信息；"
        "只有 identity=official 的候选可以写成官方发布或官宣；"
        "严格区分官方信息、社区观察和普通用户反馈，不得补充输入中没有的事实、数字或结论。"
    )
    prompt = (
        f"筛选范围：{'个人关键词' if keywords else '全站所有游戏分区'}\n"
        f"用户关键词：{json.dumps(keywords, ensure_ascii=False)}\n"
        f"候选内容：{json.dumps(payload, ensure_ascii=False)}"
    )
    started = time.monotonic()
    usage = None
    try:
        raw_out, usage = await chat(config, system, prompt, json_mode=True)
        parsed = json.loads(raw_out)
        selected_rows = parsed.get("items") or []
        by_id = {item["id"]: item for item in eligible}
        selected: list[dict] = []
        seen: set[int] = set()
        for row in selected_rows:
            content_id = int(row.get("id"))
            if content_id in seen or content_id not in by_id:
                continue
            candidate = by_id[content_id]
            summary = _plain(str(row.get("summary") or ""))[:160]
            evidence = f"{candidate['title']} {candidate['text']}"
            if (
                not summary
                or not _summary_supported(summary, evidence)
                or not _summary_respects_identity(candidate, summary)
            ):
                continue
            selected.append({**candidate, "ai_summary": summary})
            seen.add(content_id)
            if len(selected) >= MAX_ITEMS:
                break
    except Exception as exc:  # noqa: BLE001
        await record_usage(
            session,
            task="notification_review",
            config=config,
            usage=usage,
            duration_ms=int((time.monotonic() - started) * 1000),
            ref_id=user_id,
            status="failed",
        )
        logger.warning("notification AI review for user %s failed: %r", user_id, exc)
        return None, "AI 生成失败，请稍后重试"
    await record_usage(
        session,
        task="notification_review",
        config=config,
        usage=usage,
        duration_ms=int((time.monotonic() - started) * 1000),
        ref_id=user_id,
    )
    return selected, None


def _format_time(value: datetime | None) -> str:
    if value is None:
        return ""
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).astimezone(SHANGHAI).strftime("%Y/%m/%d %H:%M")


def _item_summary(item: dict) -> str:
    summary = _plain(str(item.get("ai_summary") or item.get("summary") or ""))[:180]
    if summary:
        return summary
    title = _plain(str(item.get("title") or "这条更新"))[:100]
    source = _plain(str(item.get("source") or "官方渠道"))[:40]
    if item.get("identity") == "official":
        return f"{source}发布了「{title}」相关更新，详情以官方原文为准。"
    return f"发现一条与关注关键词相关的新内容：{title}。"


def _digest_intro(keywords: list[str], items: list[dict]) -> str:
    keyword_text = "、".join(keywords)
    scope = f"与「{keyword_text}」明确相关的" if keywords else "全站可收录的"
    if not items:
        return f"过去 24 小时，暂未发现{scope}新信息。"
    official_count = sum(item.get("identity") == "official" for item in items)
    source_note = f"，其中官方信息 {official_count} 条" if official_count else ""
    scope = f"围绕「{keyword_text}」" if keywords else "关注范围内"
    return (
        f"过去 24 小时，{scope}确认了 {len(items)} 条有效更新{source_note}。"
        f"最值得关注的是：{_item_summary(items[0])}"
    )


def _render_digest_html(
    title: str,
    day: date,
    keywords: list[str],
    items: list[dict],
) -> str:
    intro = _digest_intro(keywords, items)
    keyword_chips = "".join(
        f'<span style="display:inline-block;margin:0 6px 6px 0;padding:4px 9px;border-radius:999px;background:#dbeafe;color:#1d4ed8;font-size:12px;font-weight:650;">{escape(keyword)}</span>'
        for keyword in (keywords or ["每日早报"])
    )
    parts = [
        f'<p class="email-muted" style="margin:0 0 8px;color:#64748b;font-size:13px;">{day:%Y/%m/%d} · 过去 24 小时</p>',
        f'<p class="email-text" style="margin:0 0 18px;color:#0f172a;font-size:17px;line-height:28px;font-weight:650;">{escape(intro)}</p>',
        f'<div style="margin:0 0 22px;">{keyword_chips}</div>',
    ]
    if not items:
        parts.append(
            '<div class="email-panel" style="padding:20px;background:#f8fafc;border:1px solid #e2e8f0;border-radius:12px;color:#475569;">'
            "系统只发送能够由原始内容支持的结果。本期没有为了凑数加入不确定内容。"
            "</div>"
        )

    identity_meta = {
        "official": ("官方信息", "#dbeafe", "#1d4ed8"),
        "media": ("媒体/商家", "#fef3c7", "#92400e"),
        "seeded": ("送测内容", "#ccfbf1", "#0f766e"),
        "user": ("普通用户", "#e2e8f0", "#475569"),
        "unknown": ("社区观察", "#e2e8f0", "#475569"),
    }
    for item in items[:MAX_ITEMS]:
        label, label_bg, label_color = identity_meta.get(
            item.get("identity"), identity_meta["unknown"]
        )
        item_title = _plain(str(item.get("title") or "未命名更新"))[:180]
        summary = _item_summary(item)
        source = _plain(str(item.get("source") or item.get("platform") or "未知来源"))[:80]
        when = _format_time(item.get("published_at"))
        source_line = source + (f" · 发布：{when}" if when else "")
        url = _safe_url(item.get("url"))
        image = _email_image_url(item.get("image"))
        show_image = bool(image and (item.get("identity") == "official" or item.get("importance")))
        border = "#bfdbfe" if item.get("identity") == "official" else "#e2e8f0"
        card = [
            f'<div class="email-card" style="margin:0 0 16px;border:1px solid {border};border-radius:14px;overflow:hidden;background:#ffffff;">'
        ]
        if show_image:
            image_html = (
                f'<img src="{escape(image, quote=True)}" width="576" alt="{escape(item_title, quote=True)} 配图；若未显示请查看原文" '
                'style="display:block;width:100%;max-width:100%;height:auto;max-height:340px;object-fit:cover;border:0;">'
            )
            card.append(
                f'<a href="{escape(url or image, quote=True)}" style="display:block;text-decoration:none;">{image_html}</a>'
            )
        card.extend(
            [
                '<div style="padding:18px 20px;">',
                f'<div style="margin:0 0 10px;"><span style="display:inline-block;padding:3px 8px;border-radius:999px;background:{label_bg};color:{label_color};font-size:11px;font-weight:700;">{escape(label)}</span></div>',
                f'<h2 class="email-text" style="margin:0 0 9px;color:#0f172a;font-size:18px;line-height:27px;font-weight:750;">{escape(item_title)}</h2>',
                f'<p class="email-text" style="margin:0 0 13px;color:#334155;font-size:15px;line-height:25px;">{escape(summary)}</p>',
                f'<p class="email-muted" style="margin:0;color:#64748b;font-size:12px;line-height:20px;">{escape(source_line)}</p>',
            ]
        )
        if url:
            card.append(
                f'<a class="email-button" href="{escape(url, quote=True)}" style="display:inline-block;margin-top:15px;padding:10px 15px;border-radius:9px;background:#2563eb;color:#ffffff;text-decoration:none;font-size:13px;font-weight:700;">查看原文</a>'
            )
            if show_image:
                card.append(
                    '<p class="email-muted" style="margin:9px 0 0;color:#94a3b8;font-size:11px;">图片未显示时，可通过上方按钮查看原始内容。</p>'
                )
        card.extend(["</div>", "</div>"])
        parts.extend(card)
    reason = ("你在 AniSignal 账号中心启用了邮件通知及以上关键词。" if keywords
              else "你在 AniSignal 账号中心启用了每日早报，内容已按个人偏好筛选。")
    parts.append(
        '<p class="email-muted" style="margin:22px 0 0;color:#64748b;font-size:12px;line-height:20px;">'
        f"收到原因：{reason}"
        "</p>"
    )
    return document(title, "".join(parts), eyebrow="ANISIGNAL DAILY", preheader=intro[:120])


def render_email(
    kind: str,
    day: date,
    keywords: list[str],
    items: list[dict],
) -> tuple[str, str, str]:
    label = "AI 精炼通知" if kind == "ai" else "每日早报"
    subject = f"[AniSignal] {day:%Y/%m/%d} {label}"
    intro = _digest_intro(keywords, items)
    lines = [
        f"{day:%Y/%m/%d} {label}",
        f"关注关键词：{'、'.join(keywords)}" if keywords else "内容范围：按账号中心的个人偏好筛选，默认全部游戏",
        "",
        f"今日结论：{intro}",
        "",
    ]
    if not items:
        lines.extend(["本期没有发现明确匹配的新信息。", "系统只发送能够由原始内容支持的结果。"])
        body = "\n".join(lines)
        return subject, body, _render_digest_html(label, day, keywords, items)

    identity_labels = {
        "official": "官方信息",
        "media": "媒体/商家",
        "seeded": "送测内容",
        "user": "普通用户",
        "unknown": "社区观察",
    }
    for index, item in enumerate(items[:MAX_ITEMS], 1):
        summary = _item_summary(item)
        when = _format_time(item.get("published_at"))
        lines.extend(
            [
                f"{index}. [{identity_labels.get(item['identity'], '社区观察')}] {item['title']}",
                *([f"匹配关键词：{'、'.join(item['keywords'])}"] if item['keywords'] else []),
                f"摘要：{summary}",
                f"来源：{item.get('source') or item['platform']}" + (f" · 发布：{when}" if when else ""),
                f"原文：{item.get('url') or '暂无可访问链接'}",
                "",
            ]
        )
    lines.append("收到原因：你在 AniSignal 账号中心启用了邮件通知及以上关键词。" if keywords
                 else "收到原因：你在 AniSignal 账号中心启用了每日早报。")
    body = "\n".join(lines)
    return subject, body, _render_digest_html(label, day, keywords, items)


async def create_delivery(
    session: AsyncSession,
    user_id: int,
    kind: str,
    source: str,
    *,
    day: date | None = None,
    dedupe_key: str | None = None,
) -> NotificationDelivery:
    row = NotificationDelivery(
        user_id=user_id,
        kind=kind,
        source=source,
        period_date=day or beijing_today(),
        dedupe_key=dedupe_key,
        status="pending",
        matched_keywords=[],
        content_ids=[],
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row


async def _deliver_email_and_finalize(
    session: AsyncSession,
    delivery: NotificationDelivery,
    user: User,
    *,
    subject: str,
    body: str,
    html_body: str,
    matched_keywords: list[str],
    content_ids: list[int],
    item_count: int,
) -> dict:
    if not await reserve_email(session, delivery):
        return {"status": "skipped", "reason": "daily_quota_or_already_claimed"}
    sent = await send_email(
        user.email,
        subject,
        body,
        smtp=await _smtp(session),
        html_body=html_body,
    )
    delivery.subject = subject
    delivery.body = body
    delivery.html_body = html_body
    delivery.matched_keywords = matched_keywords
    delivery.content_ids = content_ids
    delivery.status = "sent" if sent else "failed"
    delivery.error = None if sent else "SMTP 发送失败，请查看服务端日志"
    delivery.sent_at = utcnow() if sent else None
    await session.commit()
    return {"status": delivery.status, "items": item_count}


async def _try_resend_morning_snapshot(
    session: AsyncSession,
    delivery: NotificationDelivery,
    user: User,
    keywords: list[str],
) -> dict | None:
    if delivery.kind != "morning" or delivery.source != "manual":
        return None
    extra_conds = (
        [NotificationDelivery.created_at >= datetime.fromisoformat(user.feed_preferences["updated_at"])]
        if user.feed_preferences and user.feed_preferences.get("updated_at")
        else []
    )
    snapshot = await session.scalar(
        select(NotificationDelivery)
        .where(
            NotificationDelivery.user_id == user.id,
            NotificationDelivery.kind == "morning",
            NotificationDelivery.source == "schedule",
            NotificationDelivery.period_date == delivery.period_date,
            NotificationDelivery.status == "sent",
            NotificationDelivery.id != delivery.id,
            *extra_conds,
        )
        .order_by(NotificationDelivery.sent_at.desc())
    )
    if snapshot is None or not snapshot.subject or not snapshot.body:
        return None
    # 同日原样补发只适用于全部来源仍公开的快照；缺失或下架时走正常重建流程。
    content_ids = snapshot.content_ids or []
    if not content_ids or not all(isinstance(cid, int) and cid > 0 for cid in content_ids):
        return None
    visible = set(await session.scalars(select(RawContent.id).where(
        RawContent.id.in_(content_ids), RawContent.visible,
    )))
    if visible != set(content_ids):
        return None
    html_body = snapshot.html_body or notice_email(
        snapshot.subject,
        snapshot.body,
        preheader="今日早报重发",
    )
    return await _deliver_email_and_finalize(
        session,
        delivery,
        user,
        subject=snapshot.subject,
        body=snapshot.body,
        html_body=html_body,
        matched_keywords=snapshot.matched_keywords or keywords,
        content_ids=content_ids,
        item_count=len(content_ids),
    )


async def _load_delivery_edition_news(
    session: AsyncSession,
    delivery: NotificationDelivery,
    preferences: dict,
    keywords: list[str],
    start_at: datetime,
    end_at: datetime,
) -> list[dict]:
    from app.communities import news_community_keys

    wanted = set(preferences.get("communities") or ())
    news_keys = [key for key in news_community_keys() if not wanted or key in wanted]
    if not news_keys:
        return []
    from app.services.ai_news import load_bot_news
    from app.services.news_publication import edition_bot_items

    news: list[dict] = []
    for news_key in news_keys:
        edition = (
            await edition_bot_items(session, now=end_at + timedelta(minutes=10), community=news_key)
            if delivery.kind == "morning"
            else None
        )
        if edition is not None:
            news.extend(edition)
        else:
            news.extend(
                await load_bot_news(
                    session,
                    None if delivery.kind == "morning" else keywords,
                    start_at,
                    end_at,
                    communities=(news_key,),
                )
            )
    excluded = [word.casefold() for word in preferences.get("exclude_keywords", [])]
    return [
        item
        for item in news
        if not any(word in (item["title"] + " " + item["text"]).casefold() for word in excluded)
    ]


async def _curate_delivery_items(
    session: AsyncSession,
    delivery: NotificationDelivery,
    user: User,
    keywords: list[str],
    candidates: list[dict],
) -> tuple[list[dict] | None, str | None]:
    if delivery.kind == "ai":
        selected, ai_error = await ai_curate(session, user.id, keywords, candidates)
        if selected is None:
            return None, ai_error
        return await group_candidates(session, selected), None
    trusted = [
        item
        for item in candidates
        if item["strength"] == "strong" and item["identity"] == "official"
    ]
    uncertain = [item for item in candidates if item not in trusted]
    if uncertain:
        reviewed, _ = await ai_curate(session, user.id, keywords, uncertain)
        if reviewed:
            trusted.extend(reviewed)
    return await group_candidates(session, trusted), None


async def process_delivery(session: AsyncSession, delivery_id: int) -> dict:
    delivery = await session.get(NotificationDelivery, delivery_id)
    if delivery is None or delivery.status != "pending":
        return {"status": "skipped", "reason": "delivery_not_pending"}
    user = await session.get(User, delivery.user_id)
    if user is None or user.status != "active" or not user.is_verified or not user.notification_enabled:
        delivery.status = "skipped"
        delivery.error = "用户未启用通知或邮箱不可用"
        await session.commit()
        return {"status": "skipped", "reason": "user_not_eligible"}

    keywords = [] if delivery.kind == "morning" else await enabled_keywords(session, user.id)
    if delivery.kind == "ai" and not keywords:
        delivery.status = "skipped"
        delivery.error = "没有启用中的关键词"
        await session.commit()
        return {"status": "skipped", "reason": "no_keywords"}

    resent = await _try_resend_morning_snapshot(session, delivery, user, keywords)
    if resent is not None:
        return resent

    if delivery.kind == "morning":
        start_at, end_at = morning_window(delivery.period_date)
    else:
        end_at = utcnow()
        start_at = end_at - timedelta(hours=24)

    candidates = await load_candidates(
        session, None if delivery.kind == "morning" else keywords, start_at, end_at,
        preferences=user.feed_preferences,
    )
    candidates = [item for item in candidates if item.get("community") != "ai"]
    edition_news = await _load_delivery_edition_news(
        session, delivery, user.feed_preferences or {}, keywords, start_at, end_at
    )
    items, ai_error = await _curate_delivery_items(session, delivery, user, keywords, candidates)
    if items is None:
        delivery.status = "failed"
        delivery.error = ai_error
        await session.commit()
        return {"status": "failed", "reason": ai_error}

    items.extend(edition_news)
    items = items[:MAX_ITEMS]
    if not items and delivery.source == "schedule" and delivery.kind != "morning":
        delivery.status = "skipped"
        delivery.error = "本期没有明确匹配的新信息"
        delivery.matched_keywords = keywords
        await session.commit()
        return {"status": "skipped", "reason": "no_matches"}

    subject, body, html_body = render_email(delivery.kind, delivery.period_date, keywords, items)
    return await _deliver_email_and_finalize(
        session,
        delivery,
        user,
        subject=subject,
        body=body,
        html_body=html_body,
        matched_keywords=sorted({keyword for item in items for keyword in item["keywords"]}) or keywords,
        content_ids=[content_id for item in items for content_id in item["content_ids"]],
        item_count=len(items),
    )


async def _smtp(session: AsyncSession) -> dict:
    from app.services.settings import get_effective_smtp

    return await get_effective_smtp(session)


async def run_scheduled_morning(session: AsyncSession) -> dict:
    """给主动启用通知的已验证用户发送当天早报，并向 OnePush 汇报批次结果。"""
    day = beijing_today()
    users = list(
        (
            await session.execute(
                select(User)
                .where(
                    User.notification_enabled.is_(True),
                    User.is_verified.is_(True),
                    User.status == "active",
                )
                .order_by(User.id)
            )
        ).scalars()
    )
    stats = {"sent": 0, "skipped": 0, "failed": 0}
    for user in users:
        dedupe_key = f"morning:{day.isoformat()}:{user.id}"
        existing = await session.scalar(
            select(NotificationDelivery).where(NotificationDelivery.dedupe_key == dedupe_key)
        )
        if existing is not None:
            continue
        delivery = await create_delivery(
            session,
            user.id,
            "morning",
            "schedule",
            day=day,
            dedupe_key=dedupe_key,
        )
        result = await process_delivery(session, delivery.id)
        status = result.get("status")
        stats[status if status in stats else "failed"] += 1

    if users:
        from app.services.notifier import send_onepush
        from app.services.settings import get_onepush

        await send_onepush(
            f"AniSignal {day:%m/%d} 早报任务",
            f"成功 {stats['sent']}，无匹配或跳过 {stats['skipped']}，失败 {stats['failed']}。",
            await get_onepush(session),
        )
    return {"users": len(users), **stats}


async def send_admin_email(session: AsyncSession, delivery_id: int) -> dict:
    """发送已写好正文的管理邮件或定制摘要（kind=admin/broadcast/custom）。

    封禁用户跳过（广播批量入队后用户可能恰好被封）；失败不重试，错误落库可见。
    """
    delivery = await session.get(NotificationDelivery, delivery_id)
    if delivery is None or delivery.status != "pending":
        return {"status": "skipped", "reason": "delivery_not_pending"}
    # 用户可能在投递入队后关闭邮件；刷新本次会话中缓存的用户状态再发送。
    user = await session.get(User, delivery.user_id, populate_existing=True)
    if user is None or user.status != "active" or not user.is_verified:
        delivery.status = "skipped"
        delivery.error = "用户未验证或已封禁"
        await session.commit()
        return {"status": "skipped", "reason": "user_not_eligible"}
    if delivery.kind == "custom" and not user.notification_enabled:
        delivery.status = "skipped"
        delivery.error = "用户已关闭邮件通知"
        await session.commit()
        return {"status": "skipped", "reason": "notifications_disabled"}

    subject = (delivery.subject or "AniSignal 通知").strip()
    body = delivery.body or ""
    html_body = delivery.html_body or notice_email(subject, body)
    if not await reserve_email(session, delivery, charge=delivery.kind == "custom"):
        return {"status": "skipped", "reason": "daily_quota_or_already_claimed"}
    sent = await send_email(
        user.email,
        subject,
        body,
        smtp=await _smtp(session),
        html_body=html_body,
    )
    delivery.html_body = html_body
    delivery.status = "sent" if sent else "failed"
    delivery.error = None if sent else "SMTP 发送失败，请查看服务端日志"
    delivery.sent_at = utcnow() if sent else None
    await session.commit()
    return {"status": delivery.status}
