"""把已保存的通知快照渲染成文字和图片组件，不执行模板中的代码。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import re
from typing import Any


TOKEN = re.compile(r"\{([a-z_]+)\}")
LINK_MODES = frozenset({"default", "no_links"})
_MD_LINK_RE = re.compile(r"\[([^\]]*)\]\(\s*(?:https?|ftp)://[^)\s]+\s*\)", re.I)
_MD_WWW_LINK_RE = re.compile(r"\[([^\]]*)\]\(\s*www\.[^)\s]+\s*\)", re.I)
_SCHEME_URL_RE = re.compile(
    r"(?:https?|ftp)://[^\s<>()（）\[\]「」『』\"'“”‘’，。！？；、]+",
    re.I,
)
_WWW_URL_RE = re.compile(
    r"(?<![A-Za-z0-9@._/-])www\.[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+(?::\d{2,5})?(?:/[^\s<>()（）\[\]「」『』\"'“”‘’，。！？；、]*)?",
    re.I,
)
_BARE_DOMAIN_RE = re.compile(
    r"(?<![A-Za-z0-9@._/-])"
    r"(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+"
    r"(?:com|cn|net|org|xyz|io|ai|me|tv|gg|cc|co|app|dev|top|vip|site|shop|link|live|info|wiki|jp|hk|tw|uk|de|be|ly|gl|im|to|pro|fun|club|icu|work|online|store|tech|cloud|moe|edu|gov)"
    r"(?:\.[a-z]{2})?(?::\d{2,5})?"
    r"(?:/[^\s<>()（）\[\]「」『』\"'“”‘’，。！？；、]*)?"
    r"(?![A-Za-z0-9_-])",
    re.I,
)
_WRAPPED_LINK_EMPTY_RE = re.compile(r"(?:\(\s*\)|（\s*）|<\s*>|【\s*】)")
_DANGLING_LINK_LABEL_RE = re.compile(
    r"^\s*(?:[·•\-—]\s*)?(?:原文链接|原文地址|原文|来源链接|相关链接|参考链接|查看详情|查看完整对比|查看源站原文|了解更多|详情见|详情链接|链接地址|原帖链接|原帖地址|源站链接|官网链接|专题链接|直达链接|传送门|链接|网址|地址)\s*[：:]?\s*$"
)
_EXPLICIT_LINK_LABEL_LINE_RE = re.compile(
    r"^\s*(?:[·•\-—]\s*)?(?:(?:原文链接|原文地址|来源链接|相关链接|参考链接|查看详情|查看完整对比|查看源站原文|了解更多|详情链接|链接地址|原帖链接|原帖地址|源站链接|官网链接|专题链接|直达链接)\s*[：:]?|(?:原文|详情见|传送门|链接|网址|地址)\s*[：:])\s*$"
)
_INLINE_LINK_LABEL_RE = re.compile(
    r"\s*(?:原文链接|原文地址|来源链接|相关链接|参考链接|查看详情|查看完整对比|查看源站原文|了解更多|详情见|详情链接|链接地址|原帖链接|原帖地址|源站链接|官网链接|专题链接|直达链接|传送门)\s*[：:]\s*$"
)
_LINK_DATA_KEYS = frozenset(
    {
        "url",
        "detail_url",
        "source_url",
        "origin_url",
        "link",
        "image",
        "image_url",
        "images",
        "image_urls",
        "media",
        "cover",
    }
)
FIELDS = {
    "title",
    "summary",
    "content",
    "original",
    "time",
    "source",
    "url",
    "images",
    "image_urls",
    "items",
    "index",
    "schedule",
    "details_hint",
}
ITEM_TEMPLATE = "{index}. {title}\n{summary}\n发布时间：{time}\n来源：{source}\n{url}\n{images}"
KINDS = {
    "daily": "每日早报",
    "updates": "重要动态",
    "critical": "关键动态",
    "revisions": "官方修订",
    "calendar": "活动提醒",
    "reminder": "定时提醒",
    "manual": "情报通知",
}


@dataclass(frozen=True)
class NotificationImage:
    url: str


@dataclass(frozen=True)
class NotificationMessage:
    parts: tuple[str | NotificationImage, ...]
    customized: bool = False
    no_links: bool = False

    @property
    def text(self) -> str:
        """回执与会话历史保留图片引用；不发链接模式不拼接图片 URL，实际发送使用图片组件。"""
        rendered = "".join(
            part if isinstance(part, str) else ("[图片]" if self.no_links else f"[图片] {part.url}")
            for part in self.parts
        ).strip()
        return strip_links(rendered) if self.no_links else rendered


def links_disabled(options: dict[str, Any] | None) -> bool:
    return isinstance(options, dict) and str(options.get("link_mode") or "default").strip() == "no_links"


def _contains_link(text: str) -> bool:
    return bool(_SCHEME_URL_RE.search(text) or _WWW_URL_RE.search(text) or _BARE_DOMAIN_RE.search(text))


def _md_link_replacement(match: re.Match[str]) -> str:
    label = (match.group(1) or "").strip()
    if not label or _contains_link(label):
        return ""
    return label


def strip_links(text: str) -> str:
    """移除完整 URL、Markdown 链接、www 网址与 QQ 可点击裸域名，并清理孤立链接标签与空行。"""
    cleaned_lines: list[str] = []
    for raw_line in str(text or "").splitlines():
        had_text = bool(raw_line.strip())
        line = _MD_LINK_RE.sub(_md_link_replacement, raw_line)
        line = _MD_WWW_LINK_RE.sub(_md_link_replacement, line)
        changed = line != raw_line
        for pattern in (_SCHEME_URL_RE, _WWW_URL_RE, _BARE_DOMAIN_RE):
            next_line = pattern.sub("", line)
            if next_line != line:
                changed = True
                line = next_line
        if changed:
            line = _WRAPPED_LINK_EMPTY_RE.sub("", line)
            line = _INLINE_LINK_LABEL_RE.sub("", line)
            line = re.sub(r"[ \t]{2,}", " ", line).rstrip(" ·|｜:：\t")
            if _DANGLING_LINK_LABEL_RE.match(line):
                continue
            if had_text and not line.strip():
                continue
        elif had_text and _EXPLICIT_LINK_LABEL_LINE_RE.match(line):
            continue
        cleaned_lines.append(line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(cleaned_lines)).strip()


def sanitize_data_links(value: Any, *, drop_keys: frozenset[str] = _LINK_DATA_KEYS) -> Any:
    """递归剥离供 LLM 消费的结构化工具结果与上下文索引中的链接字段和内嵌网址。"""
    if isinstance(value, str):
        return strip_links(value)
    if isinstance(value, list):
        return [sanitize_data_links(item, drop_keys=drop_keys) for item in value]
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            if key in drop_keys:
                continue
            cleaned[key] = sanitize_data_links(item, drop_keys=drop_keys)
        return cleaned
    return value


def _published(value: Any) -> str:
    if not value:
        return ""
    try:
        date = datetime.fromisoformat(value) if isinstance(value, str) else value
    except ValueError:
        return ""
    if not isinstance(date, datetime):
        return ""
    if date.tzinfo is None:
        date = date.replace(tzinfo=timezone.utc)
    return date.astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")


def _unique(values: Any) -> list[str]:
    return list(dict.fromkeys(value for value in values if value))


def is_compact_news_brief(brief: dict[str, Any] | None) -> bool:
    if not isinstance(brief, dict) or brief.get("mode") != "updates" or not brief.get("compact_news"):
        return False
    items = brief.get("items") or []
    return len(items) >= 2 and all(isinstance(item, dict) and bool(item.get("news")) for item in items)


def is_card_brief(brief: dict[str, Any] | None) -> bool:
    if not isinstance(brief, dict) or not (brief.get("items") or []):
        return False
    return brief.get("mode") == "daily" or is_compact_news_brief(brief)


def details_hint(brief: dict[str, Any] | None, enabled: bool = False) -> str:
    """交互提示属于插件呈现；默认关闭，完整短清单不提示展开。"""
    items = (brief or {}).get("items") or []
    if not enabled or not items:
        return ""
    if (brief or {}).get("mode") == "calendar":
        omitted = bool((brief or {}).get("truncated", False))
    else:
        omitted = any(
            len(item.get("sources", [])) > 1
            or any(
                source.get("text", "").strip()
                and source["text"].strip()
                not in (item.get("title", ""), item.get("summary", ""), item.get("share_text", ""))
                for source in item.get("sources", [])
            )
            for item in items
        )
    if not omitted:
        return ""
    number = min(2, len(items))
    return f"查看详情：/展开 {number}" + ("（数字可换）" if len(items) > 1 else "")


def _schedule(entries: list[dict[str, Any]], *, no_links: bool = False) -> str:
    lines = []
    for entry in entries:
        action = "维护开始" if entry.get("kind") == "maintenance" else "截止"
        title = strip_links(str(entry.get("title", ""))) if no_links else str(entry.get("title", ""))
        url_line = "" if no_links or not entry.get("url") else "\n" + str(entry["url"])
        lines.append(f"{title}\n{action}：{_published(entry.get('stage_at'))}{url_line}")
    return "\n\n".join(lines)


def _item_fields(item: dict[str, Any], index: int, images: list[str], *, no_links: bool = False) -> dict[str, Any]:
    sources = item.get("sources") or [item]
    content = "\n\n".join(_unique(source.get("text", "") for source in sources))
    own_images = _unique(source.get("image") for source in [item, *sources])
    title = str(item.get("title", ""))
    summary = str(item.get("summary") or item.get("share_text") or "")
    if no_links:
        title = strip_links(title)
        summary = strip_links(summary)
        content = strip_links(content)
    return {
        "index": str(index),
        "title": title,
        "summary": summary,
        "content": content,
        "original": content,
        "time": " / ".join(_unique(_published(source.get("published_at")) for source in sources)),
        "source": " / ".join(_unique(source.get("source") or source.get("platform", "") for source in sources)),
        "url": "" if no_links else "\n".join(_unique(source.get("url", "") for source in sources)),
        "images": [image for image in own_images if image in images],
        "image_urls": "" if no_links else "\n".join(image for image in own_images if image in images),
        "schedule": _schedule(item.get("calendar_entries", []), no_links=no_links),
    }


def render_notification(row: dict[str, Any], options: dict[str, Any], intro: str = "") -> NotificationMessage:
    no_links = links_disabled(options)
    template = options.get("notification_template", "{intro}\n\n{body}")
    customized = "{body}" not in template or any(match[1] in FIELDS for match in TOKEN.finditer(template))
    images = _unique(row.get("images") or [])[: max(1, min(9, int(row.get("max_images", 1))))]
    brief = row.get("brief") or {}
    hint = details_hint(brief, bool(options.get("show_details_hint", False)))
    # 卡片的提示直接绘在卡内；文字模式只在显式开启后追加。
    if not customized and hint and not (
        is_card_brief(brief) and options.get("notification_format", "card") == "card"
    ):
        template += "\n\n{details_hint}"
    is_calendar = row.get("kind") == "calendar" or brief.get("mode") == "calendar"
    raw_body = strip_links(str(row.get("body") or "")) if no_links else str(row.get("body") or "")
    safe_intro = strip_links(intro) if no_links else intro
    items = brief.get("items") or [
        {"title": brief.get("title") or KINDS.get(str(row.get("kind") or ""), "情报通知"), "text": raw_body}
    ]
    fields = [_item_fields(item, index, images, no_links=no_links) for index, item in enumerate(items, 1)]
    if len(fields) == 1 and not fields[0]["images"]:
        fields[0]["images"] = images
        fields[0]["image_urls"] = "" if no_links else "\n".join(images)
    values: dict[str, Any] = {
        "intro": safe_intro,
        "body": raw_body,
        "images": images,
        "image_urls": "" if no_links else "\n".join(images),
        "details_hint": hint,
    }
    for name in FIELDS - {"items", "images", "image_urls", "details_hint"}:
        values[name] = "\n\n".join(
            (f"{index}. " if len(fields) > 1 and name != "index" else "") + item[name]
            for index, item in enumerate(fields, 1)
            if item[name]
        )
    parts: list[str | NotificationImage] = []
    emitted_images: set[str] = set()

    def append(value: Any) -> None:
        if not value:
            return
        if isinstance(value, str) and parts and isinstance(parts[-1], str):
            parts[-1] += value
        else:
            parts.append(value)

    def _trim_item_tail(start_len: int, start_chars: int) -> None:
        if not parts or not isinstance(parts[-1], str):
            return
        if len(parts) > start_len:
            parts[-1] = parts[-1].rstrip("\n")
        elif len(parts[-1]) > start_chars:
            parts[-1] = parts[-1][:start_chars] + parts[-1][start_chars:].rstrip("\n")

    def render(text: str, data: dict[str, Any], allow_items: bool = False) -> None:
        position = 0
        for match in TOKEN.finditer(text):
            append(text[position : match.start()])
            name = match[1]
            if name == "images":
                for url in data.get("images", []):
                    if url not in emitted_images:
                        append(NotificationImage(url))
                        emitted_images.add(url)
            elif name == "items" and allow_items:
                item_tpl = options.get("notification_item_template", ITEM_TEMPLATE)
                if is_calendar and "{schedule}" not in item_tpl and raw_body.strip():
                    append(raw_body)
                else:
                    for index, item in enumerate(fields):
                        if index:
                            append("\n\n")
                        start_len = len(parts)
                        start_chars = len(parts[-1]) if parts and isinstance(parts[-1], str) else 0
                        render(item_tpl, item)
                        _trim_item_tail(start_len, start_chars)
            else:
                # 只扫描模板一次，原文中的 {images} 等字样不会被当成指令。
                append(data.get(name, match[0]))
            position = match.end()
        append(text[position:])

    render(template, values, allow_items=True)
    if no_links:
        cleaned_parts: list[str | NotificationImage] = []
        for part in parts:
            if isinstance(part, NotificationImage):
                cleaned_parts.append(part)
            else:
                cleaned = strip_links(part)
                if cleaned:
                    cleaned_parts.append(cleaned)
        parts = cleaned_parts
    if not any(isinstance(part, NotificationImage) or (isinstance(part, str) and part.strip()) for part in parts):
        parts = [raw_body]
    return NotificationMessage(tuple(parts), customized, no_links=no_links)
