"""VNDB 发售条目解析器：转为主系统统一内容，严格执行 R18 仅保留文字情报、自动剥离敏感图片策略。"""

from __future__ import annotations

from datetime import datetime, timezone
import re

from app.clock import feed_time
from app.models.enums import Identity, Platform
from app.schemas.content import ContentType, NormalizedAuthor, NormalizedContent

PARSER_VERSION = "1"

_PLATFORM_LABELS: dict[str, str] = {
    "win": "PC (Windows)",
    "lin": "Linux",
    "mac": "macOS",
    "swi": "Nintendo Switch",
    "ps4": "PS4",
    "ps5": "PS5",
    "psv": "PS Vita",
    "and": "Android",
    "ios": "iOS",
    "web": "Web",
    "xbo": "Xbox",
    "dvd": "DVD",
    "bdp": "Blu-ray",
}

_LANG_LABELS: dict[str, str] = {
    "zh-Hans": "简体中文",
    "zh-Hant": "繁体中文",
    "ja": "日语",
    "en": "英语",
    "ko": "韩语",
}

_DATE_FULL_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_DATE_YM_RE = re.compile(r"^(\d{4})-(\d{2})$")
_DATE_Y_RE = re.compile(r"^(\d{4})$")


def parse_vndb_released_at(released: str | None, *, fetched_at: str | None = None) -> datetime | None:
    """将 VNDB released 字符串转为 UTC 时间；未来日期交由 publication_at 自动钳制至采集时刻。

    - YYYY-MM-DD → 当日 00:00 UTC；
    - YYYY-MM → 该月 28 日 00:00 UTC（当月不早衰、往月不越界、未来月自动钳制）；
    - YYYY → 该年 12 月 31 日 00:00 UTC；
    - TBA / 空 → 使用首次采集时刻 fetched_at，确保新作发表能进入近期情报流。
    """
    value = str(released or "").strip()
    if match := _DATE_FULL_RE.fullmatch(value):
        try:
            return datetime(int(match[1]), int(match[2]), int(match[3]), tzinfo=timezone.utc)
        except ValueError:
            pass
    if match := _DATE_YM_RE.fullmatch(value):
        try:
            return datetime(int(match[1]), int(match[2]), 28, tzinfo=timezone.utc)
        except ValueError:
            pass
    if match := _DATE_Y_RE.fullmatch(value):
        try:
            return datetime(int(match[1]), 12, 31, tzinfo=timezone.utc)
        except ValueError:
            pass
    return feed_time(str(fetched_at or ""))


def _is_r18_release(raw: dict) -> bool:
    minage = raw.get("minage")
    return isinstance(minage, int) and minage >= 18


def _safe_vn_cover(raw: dict, *, is_r18: bool) -> tuple[list[str], bool]:
    """仅对全年龄且无性暗示/暴力标记的封面保留图片；R18 或敏感图一律剥离，返回 (media, stripped)。"""
    vns = [vn for vn in (raw.get("vns") or []) if isinstance(vn, dict)]
    has_any_image = any(isinstance(vn.get("image"), dict) and vn["image"].get("url") for vn in vns)
    if is_r18:
        return [], has_any_image
    for vn in vns:
        image = vn.get("image")
        if not isinstance(image, dict):
            continue
        url = str(image.get("url") or "").strip()
        if not url.startswith(("https://", "http://")):
            continue
        sexual = float(image.get("sexual") or 0)
        violence = float(image.get("violence") or 0)
        if sexual < 1 and violence < 1:
            return [url], False
    return [], has_any_image


def _format_languages(raw: dict) -> tuple[list[str], bool]:
    labels: list[str] = []
    has_mtl = False
    for entry in raw.get("languages") or []:
        if not isinstance(entry, dict):
            continue
        code = str(entry.get("lang") or "").strip()
        if not code:
            continue
        label = _LANG_LABELS.get(code, code)
        if entry.get("mtl"):
            label += "（机翻）"
            has_mtl = True
        if label not in labels:
            labels.append(label)
    return labels, has_mtl


def _format_producers(raw: dict) -> tuple[list[str], list[str]]:
    developers: list[str] = []
    publishers: list[str] = []
    for prod in raw.get("producers") or []:
        if not isinstance(prod, dict):
            continue
        original = str(prod.get("original") or "").strip()
        name = str(prod.get("name") or "").strip()
        label = f"{original}（{name}）" if original and name and original != name else (original or name)
        if not label:
            continue
        if prod.get("developer") and label not in developers:
            developers.append(label)
        if prod.get("publisher") and label not in publishers:
            publishers.append(label)
        if not prod.get("developer") and not prod.get("publisher") and label not in publishers:
            publishers.append(label)
    return developers, publishers


def _preferred_title(raw: dict) -> tuple[str, str | None]:
    """优先取条目中文/原语标题，附带另一版本作副标题便于跨语种检索。"""
    langs = [entry for entry in (raw.get("languages") or []) if isinstance(entry, dict)]
    zh_title = next(
        (str(entry.get("title") or "").strip() for entry in langs if entry.get("lang") in ("zh-Hans", "zh-Hant") and entry.get("title")),
        "",
    )
    alttitle = str(raw.get("alttitle") or "").strip()
    title = str(raw.get("title") or "").strip()
    primary = zh_title or alttitle or title or str(raw.get("id") or "")
    secondary_candidates = [t for t in (alttitle, title) if t and t != primary]
    secondary = secondary_candidates[0] if secondary_candidates else None
    return primary, secondary


def _release_kind_tag(raw: dict, *, has_mtl: bool, olangs: list[str]) -> str:
    official = bool(raw.get("official"))
    patch = bool(raw.get("patch"))
    langs = {str(e.get("lang") or "") for e in (raw.get("languages") or []) if isinstance(e, dict)}
    has_zh = bool(langs & {"zh-Hans", "zh-Hant"})
    is_cn_orig = bool(set(olangs) & {"zh-Hans", "zh-Hant"})
    if not official and has_zh:
        return "民间汉化补丁（含机翻）" if has_mtl else "民间汉化补丁"
    if not official:
        return "非官方补丁" if patch else "非官方发布"
    if is_cn_orig:
        return "国产视觉小说"
    if has_zh:
        return "官方中文补丁" if patch else "官方中文发售"
    if "ja" in langs:
        return "日厂官方补丁" if patch else "日厂官方发售"
    return "官方补丁" if patch else "官方发售"


def _canonical_source(raw: dict, *, olangs: list[str]) -> tuple[str, str]:
    """按条目自身属性派生稳定的规范来源，避免多预设目标重叠抓取同一条目时 author 与内容指纹来回翻转。"""
    official = bool(raw.get("official"))
    langs = {str(e.get("lang") or "") for e in (raw.get("languages") or []) if isinstance(e, dict)}
    has_zh = bool(langs & {"zh-Hans", "zh-Hant"})
    is_cn_orig = bool(set(olangs) & {"zh-Hans", "zh-Hant"})
    if not official and has_zh:
        return "vndb:zh_patch", "VNDB 民间汉化补丁"
    if not official:
        return "vndb:unofficial", "VNDB 非官方发布"
    if is_cn_orig:
        return "vndb:cn_original", "VNDB 国产视觉小说"
    if has_zh:
        return "vndb:zh_official", "VNDB 官方中文发售"
    if "ja" in langs:
        return "vndb:ja_official", "VNDB 日厂官方发售"
    return "vndb:official", "VNDB 官方发售"


def _format_extlinks(raw: dict) -> list[tuple[str, str]]:
    links: list[tuple[str, str]] = []
    seen: set[str] = set()
    for link in raw.get("extlinks") or []:
        if not isinstance(link, dict):
            continue
        url = str(link.get("url") or "").strip()
        if not url.startswith(("https://", "http://")) or url in seen:
            continue
        seen.add(url)
        label = str(link.get("label") or link.get("name") or "外部链接").strip()
        links.append((label, url))
        if len(links) >= 5:
            break
    return links


def parse_release(raw: dict) -> NormalizedContent:
    rid = str(raw.get("id") or "").strip()
    if not rid:
        raise ValueError("vndb release missing id")

    vns = [vn for vn in (raw.get("vns") or []) if isinstance(vn, dict)]
    olangs = [str(vn.get("olang") or "").strip() for vn in vns if vn.get("olang")]
    is_r18 = _is_r18_release(raw)
    media, media_stripped = _safe_vn_cover(raw, is_r18=is_r18)

    primary_title, secondary_title = _preferred_title(raw)
    languages, has_mtl = _format_languages(raw)
    developers, publishers = _format_producers(raw)
    platforms = [
        _PLATFORM_LABELS.get(str(p), str(p))
        for p in (raw.get("platforms") or [])
        if str(p).strip()
    ]
    kind_tag = _release_kind_tag(raw, has_mtl=has_mtl, olangs=olangs)
    released_raw = str(raw.get("released") or "TBA").strip() or "TBA"
    released_label = "未定（TBA）" if released_raw.upper() == "TBA" else released_raw
    minage = raw.get("minage")
    age_label = f"{minage}+（成人向，已自动隐藏敏感配图）" if is_r18 else (f"{minage}+" if isinstance(minage, int) else "未标注")

    title_prefix = f"[{kind_tag}] "
    title = f"{title_prefix}{primary_title}"
    if released_raw.upper() != "TBA":
        title = f"{title}（{released_raw}）"
    title = title[:240]

    lines: list[str] = [
        f"发行类型：{kind_tag}",
        f"发售日期：{released_label}",
    ]
    if secondary_title:
        lines.append(f"原名/别名：{secondary_title}")
    if vns:
        vn_labels = [
            f"{vn.get('alttitle') or vn.get('title') or vn.get('id')} ({vn.get('id')})"
            for vn in vns[:3]
        ]
        lines.append("关联作品：" + " / ".join(vn_labels))
    if developers:
        lines.append("开发商：" + "、".join(developers[:4]))
    if publishers:
        lines.append("发行商/汉化组：" + "、".join(publishers[:4]))
    if languages:
        lines.append("支持语言：" + "、".join(languages))
    if platforms:
        lines.append("平台：" + "、".join(platforms[:6]))
    lines.append(f"分级：{age_label}")
    if raw.get("freeware"):
        lines.append("定价属性：免费发布")

    extlinks = _format_extlinks(raw)
    if extlinks:
        lines.append("相关链接：")
        for label, url in extlinks:
            lines.append(f"- {label}: {url}")

    source_ext_id, source_name = _canonical_source(raw, olangs=olangs)
    identity = Identity.OFFICIAL if raw.get("_target_official") else Identity.MEDIA

    return NormalizedContent(
        platform=Platform.VNDB,
        content_type=ContentType.RELEASE,
        external_id=str(raw.get("external_id") or f"vndb:{rid}"),
        title=title,
        text="\n".join(lines),
        url=f"https://vndb.org/{rid}",
        published_at=parse_vndb_released_at(released_raw, fetched_at=raw.get("_fetched_at")),
        author=NormalizedAuthor(
            external_id=source_ext_id,
            name=source_name,
            identity=identity,
        ),
        media=media,
        metrics={},
        extra={
            "release_id": rid,
            "vn_ids": [str(vn.get("id")) for vn in vns if vn.get("id")],
            "released": released_raw,
            "official": bool(raw.get("official")),
            "patch": bool(raw.get("patch")),
            "freeware": bool(raw.get("freeware")),
            "minage": minage if isinstance(minage, int) else None,
            "r18": is_r18,
            "media_stripped": media_stripped,
            "platforms": [str(p) for p in (raw.get("platforms") or [])],
            "languages": [str(e.get("lang")) for e in (raw.get("languages") or []) if isinstance(e, dict) and e.get("lang")],
            "olangs": olangs,
            "kind_tag": kind_tag,
            "target_mode": raw.get("_target_mode"),
        },
    )
