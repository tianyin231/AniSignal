"""用户通用 Webhook 推送服务（Bark / 飞书 / 钉钉 / 企业微信 / Discord / ntfy / 通用 JSON）。

安全与配额边界：
- 写入侧校验公网 http(s) URL；每次实际出站前重新解析 DNS 并校验目标 IP 不属于回环/内网/云元数据段；
- 关闭 HTTP 重定向（follow_redirects=False），防止 302 跳转到内网地址；
- 与邮件/Bot 共用北京时间每日通知配额（claim_notification），并用 NotificationDelivery.dedupe_key 防重复投递。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import socket
import time
from email.header import Header
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import utcnow
from app.communities import get_community
from app.config import get_settings
from app.models import ContentVersion, Event, EventRevision, Evidence, NotificationDelivery, RawContent, Source, User, UserWebhook
from app.services.account_limits import QUOTA_EXHAUSTED, claim_notification
from app.services.hidden_communities import account_blocks
from app.services.notifications import _business_revision, _important, _matching_items, _plain, _safe_url, beijing_today
from app.services.revision_notifications import load_official_revision_events, revision_webhook_payload
from app.services.urls import is_permitted_egress_ip as _is_permitted_egress_ip, is_public_http_url, pin_http_client

logger = logging.getLogger(__name__)

MAX_WEBHOOKS = 3
WEBHOOK_TIMEOUT_SECONDS = 10.0
WEBHOOK_PROVIDERS = ("generic", "bark", "feishu", "dingtalk", "wecom", "discord", "ntfy")
WEBHOOK_MODES = ("keywords", "all", "revisions", "reports", "intents")
_TEST_COOLDOWN_SECONDS = 10.0
_TEST_LAST_AT: dict[int, float] = {}


class WebhookError(ValueError):
    """Webhook 配置或出站校验失败。"""


def validate_webhook_url_static(url: str) -> str:
    cleaned = (url or "").strip()
    if not is_public_http_url(cleaned):
        raise WebhookError("Webhook 地址必须是公开的 http(s) 地址，不能指向本机或内网")
    parsed = urlsplit(cleaned)
    if parsed.username or parsed.password:
        raise WebhookError("Webhook 地址不能包含内嵌账号密码，请改用密钥字段")
    return cleaned


async def ensure_public_webhook_target(url: str) -> str:
    """出站前实时 DNS 解析检查，拦截 DNS 重绑定与私网/云元数据 IP。"""
    cleaned = validate_webhook_url_static(url)
    parsed = urlsplit(cleaned)
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        addresses = await asyncio.to_thread(
            socket.getaddrinfo, parsed.hostname, port, type=socket.SOCK_STREAM
        )
    except OSError as exc:
        raise WebhookError("Webhook 域名无法解析") from exc
    if not addresses:
        raise WebhookError("Webhook 域名无可用解析记录")
    allow_networks = get_settings().egress_allow_networks
    for row in addresses:
        addr = row[4][0]
        if not _is_permitted_egress_ip(addr, allow_networks):
            raise WebhookError(f"Webhook 目标解析到不可访问的私网地址（{addr}）")
    return cleaned


def _append_query(url: str, extra: dict[str, str]) -> str:
    parts = urlsplit(url)
    pairs = list(parse_qsl(parts.query, keep_blank_values=True))
    pairs.extend(extra.items())
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(pairs), parts.fragment))


def _feishu_sign(timestamp: str, secret: str) -> str:
    string_to_sign = f"{timestamp}\n{secret}".encode("utf-8")
    digest = hmac.new(string_to_sign, digestmod=hashlib.sha256).digest()
    return base64.b64encode(digest).decode("ascii")


def _dingtalk_sign(timestamp_ms: str, secret: str) -> str:
    string_to_sign = f"{timestamp_ms}\n{secret}".encode("utf-8")
    digest = hmac.new(secret.encode("utf-8"), string_to_sign, digestmod=hashlib.sha256).digest()
    return base64.b64encode(digest).decode("ascii")


def _apply_webhook_signature(
    headers: dict[str, str],
    raw_bytes: bytes,
    secret: str | None,
    ts: int,
) -> None:
    if not secret:
        return
    ts_str = str(ts)
    sig = hmac.new(
        secret.encode("utf-8"),
        f"{ts_str}.".encode("utf-8") + raw_bytes,
        hashlib.sha256,
    ).hexdigest()
    headers["X-AniSignal-Timestamp"] = ts_str
    headers["X-AniSignal-Signature"] = f"sha256={sig}"


def _json_response(
    target_url: str,
    headers: dict[str, str],
    body_obj: dict,
    *,
    compact: bool = False,
) -> tuple[str, dict[str, str], bytes]:
    headers["Content-Type"] = "application/json; charset=utf-8"
    if compact:
        raw = json.dumps(body_obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    else:
        raw = json.dumps(body_obj, ensure_ascii=False).encode("utf-8")
    return target_url, headers, raw


def _build_bark_request(
    target_url: str,
    headers: dict[str, str],
    *,
    title: str,
    body: str,
    detail_url: str,
    group: str,
    secret: str | None,
) -> tuple[str, dict[str, str], bytes]:
    if secret:
        headers["Authorization"] = f"Bearer {secret}"
    return _json_response(
        target_url,
        headers,
        {"title": title, "body": body[:1500], "url": detail_url, "group": group},
    )


def _build_feishu_request(
    target_url: str,
    headers: dict[str, str],
    *,
    title: str,
    content: str,
    template: str,
    secret: str | None,
    ts: int,
) -> tuple[str, dict[str, str], bytes]:
    body_obj: dict = {
        "msg_type": "interactive",
        "card": {
            "header": {
                "title": {"tag": "plain_text", "content": title[:100]},
                "template": template,
            },
            "elements": [{"tag": "markdown", "content": content}],
        },
    }
    if secret:
        ts_str = str(ts)
        body_obj["timestamp"] = ts_str
        body_obj["sign"] = _feishu_sign(ts_str, secret)
    return _json_response(target_url, headers, body_obj)


def _build_dingtalk_request(
    target_url: str,
    headers: dict[str, str],
    *,
    title: str,
    md_text: str,
    secret: str | None,
    ts: int,
) -> tuple[str, dict[str, str], bytes]:
    if secret:
        ts_ms = str(ts * 1000)
        target_url = _append_query(
            target_url, {"timestamp": ts_ms, "sign": _dingtalk_sign(ts_ms, secret)}
        )
    return _json_response(
        target_url,
        headers,
        {"msgtype": "markdown", "markdown": {"title": title[:100], "text": md_text}},
    )


def _build_ntfy_request(
    target_url: str,
    headers: dict[str, str],
    *,
    title: str,
    body: str,
    detail_url: str,
    tag: str,
    secret: str | None,
) -> tuple[str, dict[str, str], bytes]:
    # HTTP 头必须是 ASCII/latin-1，非 ASCII 标题用 RFC 2047 编码，ntfy 服务端原生支持解码。
    headers["Title"] = Header(title[:160], "utf-8").encode(maxlinelen=998)
    headers["Click"] = detail_url
    headers["Tags"] = tag
    headers["Content-Type"] = "text/plain; charset=utf-8"
    if secret:
        headers["Authorization"] = f"Bearer {secret}"
    return target_url, headers, body[:2000].encode("utf-8")


def _format_periodic_report_texts(
    sections: list[dict],
    overview: str,
    title: str,
    detail_url: str,
) -> tuple[str, str]:
    short_bullets: list[str] = []
    for sec in sections:
        for item in (sec.get("items") or [])[:2]:
            short_bullets.append(f"· {_plain(item.get('title') or '')[:60]}")
            if len(short_bullets) >= 4:
                break
        if len(short_bullets) >= 4:
            break
    digest_plain = "\n".join([p for p in (overview, *short_bullets) if p]) or title

    md_compact_lines: list[str] = []
    if overview:
        md_compact_lines.extend([overview, ""])
    for sec in sections[:4]:
        sec_label = _plain(sec.get("label") or "动态")
        md_compact_lines.append(f"**{sec_label}**")
        for item in (sec.get("items") or [])[:5]:
            it_title = _plain(item.get("title") or "")[:90]
            it_url = _safe_url(item.get("url"))
            meta = _plain(item.get("metrics_text") or item.get("source") or "")
            suffix = f"（{meta}）" if meta else ""
            md_compact_lines.append(f"- [{it_title}]({it_url}){suffix}" if it_url else f"- {it_title}{suffix}")
        md_compact_lines.append("")
    md_compact_lines.append(f"[阅读完整报告]({detail_url})")
    return digest_plain, "\n".join(md_compact_lines).strip()


def _build_periodic_report_discord(
    target_url: str,
    headers: dict[str, str],
    *,
    title: str,
    overview: str,
    digest_plain: str,
    detail_url: str,
    sections: list[dict],
    period_key: str,
) -> tuple[str, dict[str, str], bytes]:
    embed_fields = []
    for sec in sections[:5]:
        sec_lines = []
        for item in (sec.get("items") or [])[:4]:
            it_title = _plain(item.get("title") or "")[:80]
            it_url = _safe_url(item.get("url"))
            sec_lines.append(f"• [{it_title}]({it_url})" if it_url else f"• {it_title}")
        if sec_lines:
            embed_fields.append({
                "name": _plain(sec.get("label") or "动态")[:128],
                "value": "\n".join(sec_lines)[:1000],
                "inline": False,
            })
    embed = {
        "title": title[:256],
        "url": detail_url,
        "description": (overview or digest_plain)[:2000],
        "color": 5793266,
        "fields": embed_fields,
        "footer": {"text": f"AniSignal · {period_key}"},
    }
    return _json_response(target_url, headers, {"username": "AniSignal", "embeds": [embed]})


def _build_periodic_report_request(
    provider: str,
    target_url: str,
    headers: dict[str, str],
    *,
    title: str,
    community_label: str,
    detail_url: str,
    secret: str | None,
    ts: int,
    payload: dict,
) -> tuple[str, dict[str, str], bytes]:
    report_md = str(payload.get("markdown") or "").strip()
    sections = payload.get("sections") or []
    overview = _plain(payload.get("summary") or "")[:500]
    digest_plain, card_md = _format_periodic_report_texts(sections, overview, title, detail_url)

    if provider == "bark":
        return _build_bark_request(
            target_url, headers, title=title, body=digest_plain, detail_url=detail_url, group="AniSignal 报告", secret=secret
        )
    if provider == "feishu":
        return _build_feishu_request(
            target_url, headers, title=title, content=card_md[:3600], template="indigo", secret=secret, ts=ts
        )
    if provider == "dingtalk":
        return _build_dingtalk_request(
            target_url, headers, title=title, md_text=(f"### {title}\n\n" + card_md)[:3600], secret=secret, ts=ts
        )
    if provider == "wecom":
        return _json_response(
            target_url, headers, {"msgtype": "markdown", "markdown": {"content": f"## {title}\n{card_md}"[:3800]}}
        )
    if provider == "discord":
        return _build_periodic_report_discord(
            target_url, headers, title=title, overview=overview, digest_plain=digest_plain,
            detail_url=detail_url, sections=sections, period_key=str(payload.get("period_key") or ""),
        )
    if provider == "ntfy":
        return _build_ntfy_request(
            target_url, headers, title=title, body=digest_plain, detail_url=detail_url, tag="newspaper", secret=secret
        )

    body_obj = {
        "source": "anisignal",
        "type": "periodic_report",
        "timestamp": ts,
        "report": {
            "id": payload.get("report_id"),
            "title": title,
            "period": payload.get("period"),
            "period_key": payload.get("period_key"),
            "scope_type": payload.get("scope_type"),
            "scope_key": payload.get("scope_key"),
            "community_label": community_label,
            "overview": overview,
            "item_count": payload.get("item_count", 0),
            "ai_generated": bool(payload.get("ai_generated")),
            "url": detail_url,
            "markdown": report_md[:12000],
            "sections": sections,
        },
    }
    target_url, headers, raw_bytes = _json_response(target_url, headers, body_obj, compact=True)
    _apply_webhook_signature(headers, raw_bytes, secret, ts)
    return target_url, headers, raw_bytes


def _build_standard_event_request(
    provider: str,
    target_url: str,
    headers: dict[str, str],
    *,
    title: str,
    summary: str,
    community_label: str,
    keywords: list[str],
    detail_url: str,
    sources: list[dict],
    lines: list[str],
    plain_body: str,
    secret: str | None,
    ts: int,
    payload: dict,
) -> tuple[str, dict[str, str], bytes]:
    if provider == "bark":
        return _build_bark_request(
            target_url, headers, title=title, body=plain_body, detail_url=detail_url, group="AniSignal", secret=secret
        )
    if provider == "feishu":
        md_lines = [*lines, f"[查看详情]({detail_url})"]
        payload_type = payload.get("type")
        template = "orange" if payload_type == "content_revision" else ("turquoise" if payload_type == "intent_match" else "blue")
        return _build_feishu_request(
            target_url, headers, title=title, content="\n".join(md_lines)[:3000], template=template, secret=secret, ts=ts
        )
    if provider == "dingtalk":
        md_text = (f"### {title}\n\n" + "\n\n".join(lines) + f"\n\n[查看详情]({detail_url})")[:3000]
        return _build_dingtalk_request(target_url, headers, title=title, md_text=md_text, secret=secret, ts=ts)
    if provider == "wecom":
        md_text = (f"**{title}**\n" + "\n".join(lines) + f"\n[查看详情]({detail_url})")[:3500]
        return _json_response(target_url, headers, {"msgtype": "markdown", "markdown": {"content": md_text}})
    if provider == "discord":
        fields = []
        if community_label:
            fields.append({"name": "分区", "value": community_label, "inline": True})
        if payload.get("intent_name"):
            fields.append({"name": "语义意图", "value": _plain(str(payload.get("intent_name")))[:128], "inline": True})
        if keywords:
            fields.append({"name": "命中关注词", "value": "、".join(keywords)[:256], "inline": True})
        payload_type = payload.get("type")
        embed_color = 15105570 if payload_type == "content_revision" else (1752220 if payload_type == "intent_match" else 3447003)
        embed: dict = {
            "title": title[:256],
            "url": detail_url,
            "description": (summary or plain_body)[:2000],
            "color": embed_color,
            "footer": {"text": "AniSignal"},
        }
        if fields:
            embed["fields"] = fields
        return _json_response(target_url, headers, {"username": "AniSignal", "embeds": [embed]})
    if provider == "ntfy":
        return _build_ntfy_request(
            target_url, headers, title=title, body=plain_body, detail_url=detail_url, tag="bell", secret=secret
        )

    body_obj: dict = {
        "source": "anisignal",
        "type": payload.get("type") or "event_update",
        "timestamp": ts,
        "event": {
            "id": payload.get("event_id"),
            "title": title,
            "summary": summary,
            "community": payload.get("community"),
            "community_label": community_label,
            "category": payload.get("category"),
            "keywords": keywords,
            "url": detail_url,
            "sources": sources[:5],
        },
    }
    if payload.get("type") == "content_revision":
        body_obj["revision"] = {
            "content_id": payload.get("content_id"),
            "from_version": payload.get("from_version"),
            "to_version": payload.get("to_version"),
            "change_label": payload.get("change_label"),
            "change_lines": payload.get("change_lines") or [],
        }
    elif payload.get("type") == "intent_match":
        body_obj["intent"] = {
            "id": payload.get("intent_id"),
            "name": payload.get("intent_name"),
            "reason": payload.get("intent_reason"),
            "confidence": payload.get("confidence"),
            "content_id": payload.get("content_id"),
        }
    target_url, headers, raw_bytes = _json_response(target_url, headers, body_obj, compact=True)
    _apply_webhook_signature(headers, raw_bytes, secret, ts)
    return target_url, headers, raw_bytes


def build_webhook_request(
    provider: str,
    url: str,
    secret: str | None,
    payload: dict,
    *,
    now_ts: int | None = None,
) -> tuple[str, dict[str, str], bytes]:
    """按不同推送渠道构造 (target_url, headers, body_bytes)。"""
    ts = int(time.time()) if now_ts is None else int(now_ts)
    title = _plain(payload.get("title") or "AniSignal 通知")[:160]
    summary = _plain(payload.get("summary") or payload.get("note") or "")[:600]
    community_label = _plain(payload.get("community_label") or payload.get("community") or "")
    keywords = [str(k) for k in (payload.get("keywords") or []) if k]
    detail_url = _safe_url(payload.get("url")) or get_settings().public_base_url.rstrip("/")
    sources = payload.get("sources") or []
    headers: dict[str, str] = {"User-Agent": "AniSignal-Webhook/1.0"}

    # 周期报告（日报 / 周报）：各渠道启用完整结构化 Markdown 卡片 / Embed 呈现
    if payload.get("type") == "periodic_report":
        return _build_periodic_report_request(
            provider, url, headers,
            title=title, community_label=community_label, detail_url=detail_url,
            secret=secret, ts=ts, payload=payload,
        )

    lines: list[str] = []
    if community_label:
        lines.append(f"分区：{community_label}")
    if payload.get("intent_name"):
        lines.append(f"语义意图：{_plain(str(payload.get('intent_name')))[:80]}")
    if keywords:
        lines.append(f"命中词：{'、'.join(keywords)}")
    if payload.get("intent_reason"):
        lines.append(f"命中理由：{_plain(str(payload.get('intent_reason')))[:160]}")
    if summary:
        lines.append(summary)
    if sources:
        top = sources[0]
        src_title = _plain(top.get("title") or "")[:120]
        src_name = _plain(top.get("source") or "")
        if src_title:
            lines.append(f"来源：{src_title}" + (f"（{src_name}）" if src_name else ""))
    plain_body = "\n".join(lines) or title

    return _build_standard_event_request(
        provider, url, headers,
        title=title, summary=summary, community_label=community_label, keywords=keywords,
        detail_url=detail_url, sources=sources, lines=lines, plain_body=plain_body,
        secret=secret, ts=ts, payload=payload,
    )


async def send_webhook_http(
    provider: str,
    url: str,
    secret: str | None,
    payload: dict,
) -> tuple[bool, int | None, str | None]:
    """执行一次 SSRF 受检的 Webhook POST；返回 (ok, status_code, error_message)。"""
    try:
        checked_url = await ensure_public_webhook_target(url)
    except WebhookError as exc:
        return False, None, str(exc)[:255]

    target_url, headers, body = build_webhook_request(provider, checked_url, secret, payload)
    try:
        async with pin_http_client(
            httpx.AsyncClient(
                timeout=WEBHOOK_TIMEOUT_SECONDS,
                follow_redirects=False,
            )
        ) as client:
            resp = await client.post(target_url, content=body, headers=headers)
        if 200 <= resp.status_code < 300:
            # 飞书/钉钉/企业微信部分错误返回 HTTP 200 + 非零 errcode/code，做轻量语义检查。
            if provider in {"feishu", "dingtalk", "wecom"}:
                try:
                    data = resp.json()
                    code = data.get("errcode", data.get("code", 0))
                    if isinstance(code, int) and code != 0:
                        msg = str(data.get("errmsg") or data.get("msg") or f"code={code}")
                        return False, resp.status_code, f"接口返回错误：{msg}"[:255]
                except ValueError:
                    pass
            return True, resp.status_code, None
        if 300 <= resp.status_code < 400:
            return False, resp.status_code, f"目标返回重定向 HTTP {resp.status_code}（已拦截）"
        return False, resp.status_code, f"HTTP {resp.status_code}"
    except httpx.TimeoutException:
        return False, None, "请求超时（10 秒）"
    except httpx.HTTPError as exc:
        return False, None, f"网络请求失败（{type(exc).__name__}）"[:255]


async def test_webhook(session: AsyncSession, webhook: UserWebhook) -> dict:
    """触发一次用户主动测试推送（单通道 10 秒冷却）。"""
    now_mono = time.monotonic()
    last = _TEST_LAST_AT.get(webhook.id)
    if last is not None and now_mono - last < _TEST_COOLDOWN_SECONDS:
        wait = max(1, int(_TEST_COOLDOWN_SECONDS - (now_mono - last)))
        raise WebhookError(f"测试过于频繁，请 {wait} 秒后再试")
    _TEST_LAST_AT[webhook.id] = now_mono

    base = get_settings().public_base_url.rstrip("/")
    payload = {
        "type": "test",
        "event_id": None,
        "title": f"AniSignal Webhook 测试 · {webhook.name}",
        "summary": "如果你看到这条消息，说明当前 Webhook 通道已连通，后续命中关注条件的重要事件会自动送达。",
        "community": "all",
        "community_label": "测试推送",
        "category": "test",
        "keywords": ["连接测试"],
        "url": f"{base}/account?tab=notify",
        "sources": [],
    }
    ok, status_code, error = await send_webhook_http(
        webhook.provider, webhook.url, webhook.secret, payload
    )
    webhook.last_status = "ok" if ok else "failed"
    webhook.last_error = error
    webhook.last_sent_at = utcnow()
    await session.commit()
    return {"ok": ok, "status_code": status_code, "error": error}


def _event_matches_preferences(user: User, event: Event) -> bool:
    prefs = user.feed_preferences or {}
    communities = prefs.get("communities") or []
    if communities:
        if event.community not in communities:
            return False
    else:
        blocks = account_blocks(user)
        if event.community in blocks.communities:
            return False
    title_lower = (event.title or "").lower()
    for excluded in prefs.get("exclude_keywords") or []:
        if excluded and str(excluded).lower() in title_lower:
            return False
    return True


async def _event_sources(session: AsyncSession, event_id: int) -> list[dict]:
    rows = await session.execute(
        select(
            RawContent.id,
            RawContent.external_id,
            RawContent.platform,
            RawContent.url,
            ContentVersion.title,
            Source.name,
        )
        .join(Evidence, Evidence.raw_content_id == RawContent.id)
        .join(Event, Event.id == Evidence.event_id)
        .join(ContentVersion, ContentVersion.id == RawContent.latest_version_id)
        .outerjoin(Source, Source.id == RawContent.source_id)
        .where(
            Evidence.event_id == event_id,
            Evidence.role != "excluded",
            RawContent.community == Event.community,
            RawContent.visible,
        )
        .order_by(RawContent.published_at.desc(), RawContent.id.desc())
        .limit(3)
    )
    return [
        {
            "id": raw_id,
            "title": title or external_id,
            "source": source_name or platform,
            "url": _safe_url(url),
        }
        for raw_id, external_id, platform, url, title, source_name in rows
    ]


def _event_payload(
    event: Event,
    revision: EventRevision,
    *,
    keywords: list[str],
    sources: list[dict],
) -> dict:
    meta = get_community(event.community)
    base = get_settings().public_base_url.rstrip("/")
    return {
        "type": "event_update",
        "event_id": event.id,
        "title": event.title,
        "summary": event.summary or revision.note,
        "note": revision.note,
        "community": event.community,
        "community_label": meta.label,
        "category": event.category,
        "keywords": keywords,
        "url": f"{base}/events/{event.id}",
        "sources": sources,
    }


async def _enqueue_webhook_delivery(
    session: AsyncSession,
    *,
    user_id: int,
    wh: UserWebhook,
    dedupe_key: str,
    subject: str,
    payload: dict,
    matched_keywords: list[str],
    content_ids: list[int],
    pending_sends: list[tuple[int, int, str, str, str | None, dict]],
    stats: dict[str, int],
) -> None:
    if await session.scalar(
        select(NotificationDelivery.id).where(NotificationDelivery.dedupe_key == dedupe_key)
    ):
        return
    allowed = await claim_notification(session, user_id)
    delivery = NotificationDelivery(
        user_id=user_id,
        kind="webhook",
        source="schedule",
        period_date=beijing_today(),
        dedupe_key=dedupe_key,
        status="sending" if allowed else "skipped",
        subject=subject[:255],
        body=payload["summary"][:2000],
        matched_keywords=matched_keywords,
        content_ids=content_ids,
        error=None if allowed else QUOTA_EXHAUSTED,
    )
    session.add(delivery)
    await session.flush()
    if allowed:
        pending_sends.append((delivery.id, wh.id, wh.provider, wh.url, wh.secret, payload))
    else:
        stats["skipped"] += 1


async def _collect_event_webhook_deliveries(
    session: AsyncSession,
    user: User,
    event_webhooks: list[UserWebhook],
    pending_sends: list[tuple[int, int, str, str, str | None, dict]],
    stats: dict[str, int],
) -> None:
    if user.webhook_notification_cursor is None:
        user.webhook_notification_cursor = (
            await session.scalar(select(EventRevision.id).order_by(EventRevision.id.desc()).limit(1))
            or 0
        )
        return
    revisions = list(
        await session.scalars(
            select(EventRevision)
            .where(EventRevision.id > user.webhook_notification_cursor)
            .order_by(EventRevision.id)
            .limit(200)
        )
    )
    if not revisions:
        return
    by_event = {row.event_id: row for row in revisions if _business_revision(row)}
    for event_id, revision in by_event.items():
        event = await session.get(Event, event_id)
        if not event or not _important(event):
            continue
        kw_items: list[dict] | None = None
        all_sources: list[dict] | None = None
        for wh in event_webhooks:
            if wh.events_mode == "keywords":
                if kw_items is None:
                    kw_items = await _matching_items(session, user, event)
                if not kw_items:
                    continue
                matched_kws = sorted({k for item in kw_items for k in item["keywords"]})
                sources = [
                    {
                        "id": item["id"],
                        "title": item["title"],
                        "source": item.get("source") or item["platform"],
                        "url": _safe_url(item.get("url")),
                    }
                    for item in kw_items[:3]
                ]
                content_ids = [item["id"] for item in kw_items]
            else:
                if not _event_matches_preferences(user, event):
                    continue
                if all_sources is None:
                    all_sources = await _event_sources(session, event.id)
                if not all_sources:
                    continue
                matched_kws = []
                sources = all_sources
                content_ids = [s["id"] for s in sources]
            payload = _event_payload(event, revision, keywords=matched_kws, sources=sources)
            await _enqueue_webhook_delivery(
                session,
                user_id=user.id,
                wh=wh,
                dedupe_key=f"webhook:{wh.id}:{event.id}:{revision.id}",
                subject=f"{wh.name} · {event.title}",
                payload=payload,
                matched_keywords=matched_kws,
                content_ids=content_ids,
                pending_sends=pending_sends,
                stats=stats,
            )
    user.webhook_notification_cursor = revisions[-1].id


async def _collect_revision_webhook_deliveries(
    session: AsyncSession,
    user: User,
    revision_webhooks: list[UserWebhook],
    pending_sends: list[tuple[int, int, str, str, str | None, dict]],
    stats: dict[str, int],
) -> None:
    if user.webhook_revision_cursor is None:
        user.webhook_revision_cursor = (
            await session.scalar(select(ContentVersion.id).order_by(ContentVersion.id.desc()).limit(1))
            or 0
        )
        return
    prefs = user.feed_preferences or {}
    blocks = account_blocks(user)
    rev_events, max_ver_id = await load_official_revision_events(
        session,
        after_version_id=user.webhook_revision_cursor,
        communities=prefs.get("communities") or None,
        exclude_keywords=prefs.get("exclude_keywords") or None,
        limit=100,
    )
    for item in rev_events:
        if not prefs.get("communities") and item["community"] in blocks.communities:
            continue
        payload = revision_webhook_payload(item)
        for wh in revision_webhooks:
            await _enqueue_webhook_delivery(
                session,
                user_id=user.id,
                wh=wh,
                dedupe_key=f"webhook-rev:{wh.id}:{item['content_id']}:{item['version_id']}",
                subject=f"{wh.name} · 官方修订 · {item['title']}",
                payload=payload,
                matched_keywords=[],
                content_ids=[item["content_id"]],
                pending_sends=pending_sends,
                stats=stats,
            )
    if max_ver_id > user.webhook_revision_cursor:
        user.webhook_revision_cursor = max_ver_id


async def _dispatch_pending_webhooks(
    session: AsyncSession,
    pending_sends: list[tuple[int, int, str, str, str | None, dict]],
    stats: dict[str, int],
) -> None:
    # 行锁释放后受控并发外发 HTTP 请求（最多 5 并发），单条超时不再拖死整批；最后统一顺序回写库状态。
    sem = asyncio.Semaphore(5)

    async def _dispatch(item):
        delivery_id, wh_id, provider, url, secret, payload = item
        async with sem:
            ok, _status_code, error = await send_webhook_http(provider, url, secret, payload)
        return delivery_id, wh_id, ok, error

    outcomes = await asyncio.gather(*(_dispatch(item) for item in pending_sends))
    for delivery_id, wh_id, ok, error in outcomes:
        delivery = await session.get(NotificationDelivery, delivery_id, populate_existing=True)
        wh = await session.get(UserWebhook, wh_id, populate_existing=True)
        now_dt = utcnow()
        if delivery is not None:
            delivery.status = "sent" if ok else "failed"
            delivery.error = error
            delivery.sent_at = now_dt if ok else None
        if wh is not None:
            wh.last_status = "ok" if ok else "failed"
            wh.last_error = error
            wh.last_sent_at = now_dt
        stats["sent" if ok else "failed"] += 1
    await session.commit()


async def run_webhook_notifications(session: AsyncSession) -> dict:
    """扫描已启用 Webhook 的活跃验证用户，按游标推送新发生的重要事件变化。"""
    user_ids = list(
        await session.scalars(
            select(User.id)
            .join(UserWebhook, UserWebhook.user_id == User.id)
            .where(
                User.status == "active",
                User.is_verified.is_(True),
                UserWebhook.enabled.is_(True),
            )
            .distinct()
        )
    )
    stats = {"sent": 0, "failed": 0, "skipped": 0}
    for user_id in user_ids:
        user = await session.get(User, user_id, populate_existing=True, with_for_update=True)
        if not user or user.status != "active" or not user.is_verified:
            await session.commit()
            continue
        webhooks = list(
            await session.scalars(
                select(UserWebhook)
                .where(UserWebhook.user_id == user.id, UserWebhook.enabled.is_(True))
                .order_by(UserWebhook.id)
            )
        )
        if not webhooks:
            await session.commit()
            continue

        event_webhooks = [wh for wh in webhooks if wh.events_mode in {"keywords", "all"}]
        revision_webhooks = [wh for wh in webhooks if wh.events_mode == "revisions" or wh.include_revisions]

        # 先准备要发送的批次并推进游标，避免外部 HTTP 超时拖住 User 行锁。
        pending_sends: list[tuple[int, int, str, str, str | None, dict]] = []
        if event_webhooks:
            await _collect_event_webhook_deliveries(session, user, event_webhooks, pending_sends, stats)
        if revision_webhooks:
            await _collect_revision_webhook_deliveries(session, user, revision_webhooks, pending_sends, stats)
        await session.commit()

        if pending_sends:
            await _dispatch_pending_webhooks(session, pending_sends, stats)

    return stats
