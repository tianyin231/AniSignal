"""MaiBot 插件配置存储、归一化校验、账号目录构建与服务端目标结构转换。"""

from __future__ import annotations

import copy
import hmac
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any
from urllib.parse import urlsplit


VERSION = "1.19.0"
PLUGIN_ID = "tianyin231.anisignal"
UMO_PATTERN = re.compile(r"^[^:\s]+:(FriendMessage|GroupMessage):[^:\s]+$")
TIME_PATTERN = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

DEFAULT_COMMUNITIES = ["wuwa", "blhx", "hsr", "arknights", "genshin", "endfield", "ai"]

KNOWN_COMMUNITIES: list[dict[str, str]] = [
    {"id": "wuwa", "label": "鸣潮"},
    {"id": "blhx", "label": "碧蓝航线"},
    {"id": "hsr", "label": "崩坏星穹铁道"},
    {"id": "arknights", "label": "明日方舟"},
    {"id": "genshin", "label": "原神"},
    {"id": "endfield", "label": "终末地"},
    {"id": "zzz", "label": "绝区零"},
    {"id": "petitplanet", "label": "星布谷地"},
    {"id": "hna", "label": "崩坏：因缘精灵"},
    {"id": "roco", "label": "洛克王国：世界"},
    {"id": "promilia", "label": "蓝色星原：旅谣"},
    {"id": "nte", "label": "异环"},
    {"id": "nikke", "label": "NIKKE"},
    {"id": "infinitynikki", "label": "无限暖暖"},
    {"id": "xiaoheihe", "label": "小黑盒"},
    {"id": "ai", "label": "AI"},
    {"id": "galgame", "label": "Galgame"},
]

KNOWN_COMMUNITY_LABELS: dict[str, str] = {item["id"]: item["label"] for item in KNOWN_COMMUNITIES}

QUERY_TOOLS: list[dict[str, str]] = [
    {"id": "digest", "label": "今日速报"},
    {"id": "news", "label": "资讯查询"},
    {"id": "products", "label": "商品进展"},
    {"id": "trending", "label": "热度飙升"},
    {"id": "calendar", "label": "活动日历"},
    {"id": "codes", "label": "兑换码"},
    {"id": "revisions", "label": "官方修订"},
]

CALENDAR_KINDS: list[dict[str, str]] = [
    {"id": "activity", "label": "活动结束"},
    {"id": "pool", "label": "卡池结束"},
    {"id": "maintenance", "label": "维护开始"},
    {"id": "deadline", "label": "报名 / 兑换截止"},
]

FEED_KIND_LABELS: dict[str, str] = {
    "xhh_account": "小黑盒账号",
    "xhh_keyword": "小黑盒关键词",
    "page_watch": "单页变更",
    "list_watch": "列表更新",
    "gh_releases": "GitHub 版本",
}

TOOL_IDS = {item["id"] for item in QUERY_TOOLS}
CALENDAR_KIND_IDS = {item["id"] for item in CALENDAR_KINDS}
DEFAULT_CALENDAR_KINDS = [item["id"] for item in CALENDAR_KINDS]
SCOPE_MODES = {"channels", "legacy", "custom"}
DAILY_STYLES = {"compact", "split"}
REPLY_MODES = {"bot", "text", "card"}
NOTIFY_STYLES = {"persona", "original"}
NOTIFY_FORMATS = {"card", "text"}
LINK_MODES = {"default", "no_links"}

DEFAULT_NOTIFICATION_TEMPLATE = "{intro}\n\n{body}"
DEFAULT_ITEM_TEMPLATE = "{index}. {title}\n{summary}\n发布时间：{time}\n来源：{source}\n{url}\n{images}"


def build_umo(platform: str, *, group_id: str = "", user_id: str = "") -> str:
    """将 MaiBot 平台与群号/用户 ID 编码为 AniSignal 标准 UMO。"""
    clean_platform = str(platform or "qq").strip().lower() or "qq"
    if not clean_platform.startswith("maibot_"):
        prefix = f"maibot_{clean_platform}"
    else:
        prefix = clean_platform
    gid = str(group_id or "").strip()
    if gid:
        return f"{prefix}:GroupMessage:{gid}"
    uid = str(user_id or "").strip()
    if uid:
        return f"{prefix}:FriendMessage:{uid}"
    return ""


def parse_umo(umo: str) -> tuple[str, str, str] | None:
    """将 UMO 解析为 (platform, chat_type, target_id)；兼容 maibot_<platform> 与裸 <platform>。"""
    text = str(umo or "").strip()
    if not UMO_PATTERN.match(text):
        return None
    raw_platform, kind, target_id = text.split(":", 2)
    platform = raw_platform.removeprefix("maibot_").strip().lower() or "qq"
    chat_type = "group" if kind == "GroupMessage" else "private"
    return platform, chat_type, target_id.strip()


def format_channel_label(raw: str) -> str:
    return (
        str(raw or "")
        .replace("_", " · ")
        .replace(" · YB", " · YouTube")
        .replace(" · B", " · B站")
    )


def default_channels_catalog() -> dict[str, str]:
    """未连接服务端时用于页面初始化的默认频道目录。"""
    out: dict[str, str] = {}
    platforms = [
        ("bilibili", "B站"),
        ("youtube", "YouTube"),
        ("x", "X"),
        ("web", "官网"),
        ("miyoushe", "米游社"),
    ]
    for item in KNOWN_COMMUNITIES:
        cid, label = item["id"], item["label"]
        if cid in ("ai", "galgame"):
            out[f"{cid}:news"] = f"{label} · 快讯"
            continue
        if cid == "xiaoheihe":
            out["xiaoheihe:official:xiaoheihe"] = "小黑盒 · 官方 · 小黑盒"
            out["xiaoheihe:community:xiaoheihe"] = "小黑盒 · 社区 · 小黑盒"
            continue
        for role, role_label in (("official", "官方"), ("community", "社区")):
            for pf, pf_label in platforms:
                out[f"{cid}:{role}:{pf}"] = f"{label} · {role_label} · {pf_label}"
        out[f"{cid}:product"] = f"{label} · 商品"
    return out


def default_target(overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    ov = overrides if isinstance(overrides, dict) else {}
    return {
        "name": str(ov.get("name", "") or ""),
        "umo": str(ov.get("umo", "") or ""),
        "enabled": bool(ov.get("enabled", False)),
        "subscription": {
            "scope_mode": "channels",
            "inherit_preferences": True,
            "inherit_keywords": False,
            "communities": list(DEFAULT_COMMUNITIES),
            "channels": [],
            "custom_feeds": [],
            "custom_feed_ids": [],
            "keywords": [],
            "exclude_keywords": [],
            **(ov.get("subscription") if isinstance(ov.get("subscription"), dict) else {}),
        },
        "notifications": {
            "daily_enabled": True,
            "daily_sources": [],
            "daily_time": "08:00",
            "updates_enabled": False,
            "updates_sources": [],
            "revisions_enabled": False,
            "calendar_enabled": True,
            "calendar_kinds": list(DEFAULT_CALENDAR_KINDS),
            "calendar_time": "20:00",
            "quiet_start": 23,
            "quiet_end": 8,
            "quiet_critical": False,
            "merge_minutes": 0,
            "min_push_interval_minutes": 0,
            "daily_style": "compact",
            "max_images": 1,
            **(ov.get("notifications") if isinstance(ov.get("notifications"), dict) else {}),
        },
        "presentation": {
            "reply_mode": "bot",
            "notification_style": "persona",
            "notification_format": "card",
            "link_mode": "default",
            "instructions": "",
            "notification_provider_id": "",
            "notification_template": DEFAULT_NOTIFICATION_TEMPLATE,
            "notification_item_template": DEFAULT_ITEM_TEMPLATE,
            "show_details_hint": False,
            **(ov.get("presentation") if isinstance(ov.get("presentation"), dict) else {}),
        },
        "interaction": {
            "tools": [item["id"] for item in QUERY_TOOLS],
            "prefer_anisignal": False,
            "chat_controls": False,
            "chat_push_enabled": False,
            "manager_ids": [],
            "reminders_enabled": False,
            "activities_enabled": False,
            **(ov.get("interaction") if isinstance(ov.get("interaction"), dict) else {}),
        },
    }


def default_config() -> dict[str, Any]:
    return {
        "base_url": "https://anisignal.xyz",
        "tools_key": "",
        "tools_key_cleared": False,
        "card_font_path": "",
        "platforms": ["qq"],
        "configuration_imported": False,
        "targets": [],
    }


def _unique_strings(values: Any) -> list[str]:
    if not isinstance(values, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in values:
        if not isinstance(item, str):
            continue
        cleaned = item.strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    return out


def _unique_positive_ints(values: Any) -> list[int]:
    if not isinstance(values, list):
        return []
    out: list[int] = []
    seen: set[int] = set()
    for item in values:
        if isinstance(item, bool):
            continue
        try:
            num = int(item)
        except (TypeError, ValueError):
            continue
        if num > 0 and num not in seen:
            seen.add(num)
            out.append(num)
    return out


def configuration_revision(config: dict[str, Any], signing_key: bytes) -> str:
    """设置页使用带进程私钥的修订号，Token 更新也会使已打开的页面失效。"""
    snapshot = {
        key: config.get(key)
        for key in ("base_url", "tools_key", "card_font_path", "platforms", "targets")
    }
    raw = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    return hmac.digest(signing_key, raw, "sha256").hex()[:32]


def quota_summary(identity: dict[str, Any] | None) -> str:
    quota = (identity or {}).get("quota")
    if not isinstance(quota, dict):
        return ""
    return (
        f"自建监控 {quota.get('custom_feeds_used', 0)}/{quota.get('max_feeds', 0)}，"
        f"采集间隔至少 {quota.get('min_interval_minutes', 0)} 分钟；"
        f"Bot 接入 {quota.get('bot_clients_used', 0)}/{quota.get('max_bot_clients', 0)}，"
        f"启用会话 {quota.get('bot_targets_used', 0)}/{quota.get('max_bot_targets', 0)}；"
        f"今日通知 {quota.get('notifications_used', 0)}/{quota.get('daily_notifications', 0)} 次。"
        "通知额度由邮件与 Bot 共用，失败的发送尝试也计入，北京时间零点重置。"
    )


def build_catalog_view(catalog: dict[str, Any] | None) -> dict[str, Any]:
    """把服务端下发的 /api/bot/catalog 规整为设置页面直接消费的分组结构。"""
    raw_catalog = catalog if isinstance(catalog, dict) else {}
    raw_channels = raw_catalog.get("channels")
    channels = (
        {str(k): format_channel_label(str(v)) for k, v in raw_channels.items()}
        if isinstance(raw_channels, dict) and raw_channels
        else default_channels_catalog()
    )

    community_order: list[str] = [item["id"] for item in KNOWN_COMMUNITIES]
    community_labels: dict[str, str] = dict(KNOWN_COMMUNITY_LABELS)
    for key, label in channels.items():
        cid = key.split(":", 1)[0]
        if cid and cid not in community_labels:
            community_order.append(cid)
            community_labels[cid] = label.split(" · ", 1)[0] or cid

    groups: list[dict[str, Any]] = []
    present_communities: list[dict[str, str]] = []
    for cid in community_order:
        options = [
            {"value": key, "label": label.split(" · ", 1)[-1] if " · " in label else label, "full_label": label}
            for key, label in channels.items()
            if key.startswith(cid + ":")
        ]
        if options or cid in KNOWN_COMMUNITY_LABELS:
            present_communities.append({"id": cid, "label": community_labels[cid]})
        if options:
            groups.append({"id": cid, "label": community_labels[cid], "options": options})

    custom_feeds: list[dict[str, Any]] = []
    for row in raw_catalog.get("custom_feeds") or []:
        if not isinstance(row, dict) or not row.get("id"):
            continue
        name = str(row.get("name") or f"监控 #{row['id']}")
        kind_label = FEED_KIND_LABELS.get(str(row.get("kind") or ""))
        if kind_label and kind_label not in name:
            name = f"{name} · {kind_label}"
        owner_tag = "我的监控" if row.get("owned") else "公共监控"
        custom_feeds.append(
            {
                "id": int(row["id"]),
                "label": f"{name} · {owner_tag}",
                "owned": bool(row.get("owned")),
            }
        )

    raw_presets = raw_catalog.get("custom_presets")
    custom_presets = (
        [{"id": str(k), "label": str(v)} for k, v in raw_presets.items()]
        if isinstance(raw_presets, dict)
        else []
    )

    sources: list[dict[str, str]] = [{"value": key, "label": label} for key, label in channels.items()]
    for preset in custom_presets:
        sources.append({"value": f"preset:{preset['id']}", "label": preset["label"]})
    for feed in custom_feeds:
        sources.append({"value": f"feed:{feed['id']}", "label": feed["label"]})

    return {
        "chat_push_available": supports_feature(raw_catalog, "chat_push"),
        "communities": present_communities,
        "channel_groups": groups,
        "custom_feeds": custom_feeds,
        "custom_presets": custom_presets,
        "sources": sources,
        "tools": QUERY_TOOLS,
        "calendar_kinds": CALENDAR_KINDS,
    }


def supports_feature(catalog: dict[str, Any], feature: str) -> bool:
    features = catalog.get("features")
    return isinstance(features, dict) and features.get(feature) is True


def _coerce_int(value: Any, default: int, low: int, high: int | None, label: str, errors: list[str]) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
        errors.append(f"{label}应为整数")
        return default
    try:
        num = int(value)
    except (TypeError, ValueError):
        errors.append(f"{label}应为整数")
        return default
    if num < low or (high is not None and num > high):
        bounds = f" {low}～{high}" if high is not None else f"，不能小于 {low}"
        errors.append(f"{label}超出范围{bounds}")
        return default
    return num


def _coerce_bool(value: Any, default: bool, label: str, errors: list[str]) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    errors.append(f"{label}应为开关")
    return default


def _coerce_choice(value: Any, allowed: set[str], default: str, label: str, errors: list[str]) -> str:
    if value is None:
        return default
    if not isinstance(value, str) or value.strip() not in allowed:
        errors.append(f"{label}不是有效选项")
        return default
    return value.strip()


def normalize_view_target(raw: Any, index: int) -> tuple[dict[str, Any], list[str]]:
    """校验并归一化设置页提交的单个会话配置。"""
    errors: list[str] = []
    source = raw if isinstance(raw, dict) else {}
    base = default_target()
    name = str(source.get("name") or "").strip()
    label = f"「{name}」" if name else f"第 {index + 1} 个会话"
    umo = str(source.get("umo") or "").strip()
    if not name:
        errors.append(f"{label}缺少名称")
    elif len(name) > 100:
        errors.append(f"{label}的名称超过 100 字")
    if len(umo) > 255 or not UMO_PATTERN.fullmatch(umo):
        errors.append(f"{label}的会话标识应形如 maibot_qq:GroupMessage:群号 或 maibot_qq:FriendMessage:用户ID")
    enabled = _coerce_bool(source.get("enabled"), False, f"{label}·启用开关", errors)

    raw_sub = source.get("subscription") if isinstance(source.get("subscription"), dict) else {}
    sub = base["subscription"]
    sub["scope_mode"] = _coerce_choice(raw_sub.get("scope_mode"), SCOPE_MODES, "channels", f"{label}·订阅模式", errors)
    sub["inherit_preferences"] = _coerce_bool(
        raw_sub.get("inherit_preferences"), True, f"{label}·继承账号分区偏好", errors
    )
    sub["inherit_keywords"] = _coerce_bool(raw_sub.get("inherit_keywords"), False, f"{label}·继承账号关键词", errors)
    communities = _unique_strings(raw_sub.get("communities"))
    sub["communities"] = communities if "communities" in raw_sub else list(DEFAULT_COMMUNITIES)
    sub["channels"] = _unique_strings(raw_sub.get("channels"))
    sub["custom_feeds"] = _unique_strings(raw_sub.get("custom_feeds"))
    sub["custom_feed_ids"] = _unique_positive_ints(raw_sub.get("custom_feed_ids"))
    sub["keywords"] = _unique_strings(raw_sub.get("keywords"))
    sub["exclude_keywords"] = _unique_strings(raw_sub.get("exclude_keywords"))
    for key, title in (("keywords", "关注关键词"), ("exclude_keywords", "排除关键词")):
        words = sub[key]
        if len(words) > 20:
            errors.append(f"{label}的{title}最多 20 个")
        if any(len(word) > 64 for word in words):
            errors.append(f"{label}的{title}每个不超过 64 字")

    raw_noti = source.get("notifications") if isinstance(source.get("notifications"), dict) else {}
    noti = base["notifications"]
    noti["daily_enabled"] = _coerce_bool(raw_noti.get("daily_enabled"), True, f"{label}·每日早报", errors)
    noti["daily_sources"] = _unique_strings(raw_noti.get("daily_sources"))
    daily_time = str(raw_noti.get("daily_time") or "08:00").strip()
    if not TIME_PATTERN.match(daily_time):
        errors.append(f"{label}的早报时间应为 HH:mm")
    noti["daily_time"] = daily_time
    noti["updates_enabled"] = _coerce_bool(raw_noti.get("updates_enabled"), False, f"{label}·重要动态", errors)
    noti["updates_sources"] = _unique_strings(raw_noti.get("updates_sources"))
    noti["revisions_enabled"] = _coerce_bool(raw_noti.get("revisions_enabled"), False, f"{label}·官方修订", errors)
    noti["calendar_enabled"] = _coerce_bool(raw_noti.get("calendar_enabled"), True, f"{label}·活动收尾提醒", errors)
    if isinstance(raw_noti.get("calendar_kinds"), list):
        noti["calendar_kinds"] = [k for k in _unique_strings(raw_noti["calendar_kinds"]) if k in CALENDAR_KIND_IDS]
    calendar_time = str(raw_noti.get("calendar_time") or "20:00").strip()
    if not TIME_PATTERN.match(calendar_time):
        errors.append(f"{label}的收尾提醒时间应为 HH:mm")
    noti["calendar_time"] = calendar_time
    noti["quiet_start"] = _coerce_int(raw_noti.get("quiet_start"), 23, 0, 23, f"{label}·免打扰开始", errors)
    noti["quiet_end"] = _coerce_int(raw_noti.get("quiet_end"), 8, 0, 23, f"{label}·免打扰结束", errors)
    noti["quiet_critical"] = _coerce_bool(raw_noti.get("quiet_critical"), False, f"{label}·关键动态穿透免打扰", errors)
    noti["merge_minutes"] = _coerce_int(raw_noti.get("merge_minutes"), 0, 0, 60, f"{label}·动态合并窗口", errors)
    noti["min_push_interval_minutes"] = _coerce_int(
        raw_noti.get("min_push_interval_minutes"), 0, 0, None, f"{label}·最小推送间隔", errors
    )
    noti["daily_style"] = _coerce_choice(raw_noti.get("daily_style"), DAILY_STYLES, "compact", f"{label}·早报方式", errors)
    noti["max_images"] = _coerce_int(raw_noti.get("max_images"), 1, 1, 9, f"{label}·单次最多附图", errors)

    raw_pres = source.get("presentation") if isinstance(source.get("presentation"), dict) else {}
    pres = base["presentation"]
    pres["reply_mode"] = _coerce_choice(raw_pres.get("reply_mode"), REPLY_MODES, "bot", f"{label}·主动查询回复方式", errors)
    pres["notification_style"] = _coerce_choice(
        raw_pres.get("notification_style"), NOTIFY_STYLES, "persona", f"{label}·通知引导语", errors
    )
    pres["notification_format"] = _coerce_choice(
        raw_pres.get("notification_format"), NOTIFY_FORMATS, "card", f"{label}·通知展示格式", errors
    )
    pres["link_mode"] = _coerce_choice(
        raw_pres.get("link_mode"), LINK_MODES, "default", f"{label}·链接发送模式", errors
    )
    pres["instructions"] = str(raw_pres.get("instructions") or "")[:1000]
    pres["notification_provider_id"] = str(raw_pres.get("notification_provider_id") or "").strip()[:200]
    pres["notification_template"] = str(
        raw_pres.get("notification_template")
        if isinstance(raw_pres.get("notification_template"), str)
        else DEFAULT_NOTIFICATION_TEMPLATE
    )[:2000]
    pres["notification_item_template"] = str(
        raw_pres.get("notification_item_template")
        if isinstance(raw_pres.get("notification_item_template"), str)
        else DEFAULT_ITEM_TEMPLATE
    )[:2000]
    pres["show_details_hint"] = _coerce_bool(raw_pres.get("show_details_hint"), False, f"{label}·显示展开提示", errors)

    raw_inter = source.get("interaction") if isinstance(source.get("interaction"), dict) else {}
    inter = base["interaction"]
    tools_raw = raw_inter.get("tools")
    if tools_raw is None:
        inter["tools"] = [item["id"] for item in QUERY_TOOLS]
    elif isinstance(tools_raw, list):
        inter["tools"] = [t for t in _unique_strings(tools_raw) if t in TOOL_IDS]
    else:
        errors.append(f"{label}·允许工具应为列表")
    inter["prefer_anisignal"] = _coerce_bool(
        raw_inter.get("prefer_anisignal"), False, f"{label}·优先查询 AniSignal", errors
    )
    inter["chat_controls"] = _coerce_bool(raw_inter.get("chat_controls"), False, f"{label}·允许聊天修改订阅", errors)
    inter["chat_push_enabled"] = ":GroupMessage:" in umo and _coerce_bool(
        raw_inter.get("chat_push_enabled"), False, f"{label}·允许聊天主动推送", errors,
    )
    managers = _unique_strings(raw_inter.get("manager_ids"))
    if len(managers) > 20:
        errors.append(f"{label}的管理用户最多 20 个")
    if any(len(mid) > 255 for mid in managers):
        errors.append(f"{label}的管理用户标识过长")
    inter["manager_ids"] = managers
    inter["reminders_enabled"] = _coerce_bool(raw_inter.get("reminders_enabled"), False, f"{label}·定时提醒", errors)
    inter["activities_enabled"] = _coerce_bool(raw_inter.get("activities_enabled"), False, f"{label}·资讯互动", errors)

    base["name"] = name
    base["umo"] = umo
    base["enabled"] = enabled
    return base, errors


def normalize_view_configuration(
    payload: Any,
    current_config: dict[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    """校验设置页提交的整份配置；tools_key 留空表示不修改。"""
    if not isinstance(payload, dict):
        return {}, ["设置格式无效"]
    source = payload
    errors: list[str] = []
    updates: dict[str, Any] = {}

    base_url = source.get("base_url", current_config.get("base_url", "https://anisignal.xyz"))
    try:
        updates["base_url"] = normalize_base_url(base_url)
    except ValueError as exc:
        errors.append(str(exc))

    tools_key = source.get("tools_key")
    clear_key = source.get("clear_tools_key", False)
    if type(clear_key) is not bool:
        errors.append("清除 Token 的选项应为开关")
    elif clear_key:
        updates["tools_key"] = ""
        updates["tools_key_cleared"] = True
    elif tools_key is not None:
        if not isinstance(tools_key, str):
            errors.append("用户 Token 应为文字")
        elif tools_key.strip():
            updates["tools_key"] = tools_key.strip()
            updates["tools_key_cleared"] = False
    if ("base_url" in updates and updates["base_url"] != current_config.get("base_url")
            and current_config.get("tools_key") and "tools_key" not in updates):
        errors.append("修改服务地址时，请填写新地址对应的 Token 或清除原 Token")

    font = source.get("card_font_path", current_config.get("card_font_path", ""))
    if not isinstance(font, str):
        errors.append("字体路径应为文字")
    else:
        updates["card_font_path"] = font.strip()

    platforms = source.get("platforms", current_config.get("platforms", ["qq"]))
    if isinstance(platforms, str):
        platforms = [p.strip().lower() for p in re.split(r"[,，\s]+", platforms) if p.strip()]
    if isinstance(platforms, list):
        cleaned_platforms = _unique_strings([str(p).lower() for p in platforms if isinstance(p, str)])
        updates["platforms"] = cleaned_platforms or ["qq"]
    else:
        errors.append("平台列表格式无效")

    raw_targets = source.get("targets", current_config.get("targets", []))
    if not isinstance(raw_targets, list):
        errors.append("会话列表格式无效")
        raw_targets = []
    if len(raw_targets) > 200:
        return {}, ["最多可配置 200 个会话"]
    normalized: list[dict[str, Any]] = []
    seen_sessions: set[tuple[str, str, str]] = set()
    for index, raw_target in enumerate(raw_targets):
        target, target_errors = normalize_view_target(raw_target, index)
        errors.extend(target_errors)
        umo = target["umo"]
        if session := parse_umo(umo):
            if session in seen_sessions:
                errors.append(f"会话标识重复：{umo}")
            seen_sessions.add(session)
        normalized.append(target)
    updates["targets"] = normalized
    return updates, errors


def normalize_base_url(value: Any) -> str:
    url = value.strip().rstrip("/") if isinstance(value, str) else ""
    try:
        parsed = urlsplit(url)
        parsed.port  # 访问属性会校验端口格式与范围。
    except ValueError:
        parsed = None
    if (parsed is None or parsed.scheme not in {"http", "https"} or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or "?" in url or "#" in url or "\\" in url
            or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in url)):
        raise ValueError("请输入有效的 HTTP(S) 服务地址，Token 请填写在单独字段中")
    if url in {"http://anisignal.xyz", "http://www.anisignal.xyz"}:
        return "https://anisignal.xyz"
    return url


def to_plugin_target(server_target: dict[str, Any]) -> dict[str, Any]:
    """把服务端 /api/bot/configuration 返回的扁平 target 转换为插件分组结构。"""
    raw = server_target if isinstance(server_target, dict) else {}
    target = default_target(
        {
            "name": raw.get("name", ""),
            "umo": raw.get("umo", ""),
            "enabled": bool(raw.get("enabled", False)),
        }
    )
    sub = target["subscription"]
    sub["scope_mode"] = str(raw.get("scope_mode") or ("channels" if raw.get("channels") else "legacy"))
    sub["inherit_preferences"] = bool(raw.get("inherit_preferences", False))
    sub["inherit_keywords"] = bool(raw.get("inherit_keywords", False))
    communities = raw.get("communities")
    if isinstance(communities, list) and communities:
        sub["communities"] = _unique_strings(communities)
    else:
        community = str(raw.get("community") or "all")
        sub["communities"] = [] if community == "all" else [community]
    sub["channels"] = _unique_strings(raw.get("channels") or [])
    sub["custom_feeds"] = _unique_strings(raw.get("custom_feeds") or [])
    sub["custom_feed_ids"] = _unique_positive_ints(raw.get("custom_feed_ids") or [])
    sub["keywords"] = _unique_strings(raw.get("keywords") or [])
    sub["exclude_keywords"] = _unique_strings(raw.get("exclude_keywords") or [])

    noti = target["notifications"]
    for key in (
        "daily_enabled",
        "daily_time",
        "updates_enabled",
        "revisions_enabled",
        "calendar_enabled",
        "calendar_time",
        "quiet_start",
        "quiet_end",
        "quiet_critical",
        "merge_minutes",
        "min_push_interval_minutes",
        "daily_style",
        "max_images",
    ):
        if key in raw and raw[key] is not None:
            noti[key] = copy.deepcopy(raw[key])
    noti["daily_sources"] = _unique_strings(raw.get("daily_sources") or [])
    noti["updates_sources"] = _unique_strings(raw.get("updates_sources") or [])
    if isinstance(raw.get("calendar_kinds"), list):
        noti["calendar_kinds"] = [k for k in _unique_strings(raw["calendar_kinds"]) if k in CALENDAR_KIND_IDS]

    inter = target["interaction"]
    if isinstance(raw.get("tools"), list):
        inter["tools"] = [t for t in _unique_strings(raw["tools"]) if t in TOOL_IDS]
    for key in ("chat_controls", "reminders_enabled", "activities_enabled"):
        if key in raw:
            inter[key] = bool(raw[key])
    inter["chat_push_enabled"] = ":GroupMessage:" in target["umo"] and raw.get("chat_push_enabled") is True
    inter["manager_ids"] = _unique_strings(raw.get("manager_ids") or [])
    return target


def to_server_target(target: dict[str, Any]) -> dict[str, Any]:
    """把插件分组结构展开为服务端 /api/bot/configuration 所需的 TargetBody 载荷。"""
    sub = target.get("subscription") or {}
    noti = target.get("notifications") or {}
    inter = target.get("interaction") or {}
    scope_mode = str(sub.get("scope_mode") or "channels")
    channels = [] if scope_mode in {"legacy", "custom"} else _unique_strings(sub.get("channels") or [])
    communities = _unique_strings(sub.get("communities") or [])
    community = communities[0] if len(communities) == 1 else "all"

    return {
        "name": str(target.get("name") or ""),
        "umo": str(target.get("umo") or ""),
        "enabled": bool(target.get("enabled", False)),
        "delivery_mode": "astrbot",
        "scope_mode": scope_mode,
        "inherit_preferences": bool(sub.get("inherit_preferences", False)),
        "inherit_keywords": bool(sub.get("inherit_keywords", False)),
        "community": community,
        "communities": communities or None,
        "channels": channels,
        "custom_feeds": _unique_strings(sub.get("custom_feeds") or []),
        "custom_feed_ids": _unique_positive_ints(sub.get("custom_feed_ids") or []),
        "keywords": _unique_strings(sub.get("keywords") or []),
        "exclude_keywords": _unique_strings(sub.get("exclude_keywords") or []),
        "daily_enabled": bool(noti.get("daily_enabled", True)),
        "daily_sources": _unique_strings(noti.get("daily_sources") or []),
        "daily_time": str(noti.get("daily_time") or "08:00"),
        "updates_enabled": bool(noti.get("updates_enabled", False)),
        "updates_sources": _unique_strings(noti.get("updates_sources") or []),
        "revisions_enabled": bool(noti.get("revisions_enabled", False)),
        "calendar_enabled": bool(noti.get("calendar_enabled", True)),
        "calendar_kinds": _unique_strings(noti.get("calendar_kinds", DEFAULT_CALENDAR_KINDS)),
        "calendar_time": str(noti.get("calendar_time") or "20:00"),
        "quiet_start": int(noti.get("quiet_start", 23)),
        "quiet_end": int(noti.get("quiet_end", 8)),
        "quiet_critical": bool(noti.get("quiet_critical", False)),
        "merge_minutes": int(noti.get("merge_minutes", 0)),
        "min_push_interval_minutes": int(noti.get("min_push_interval_minutes", 0)),
        "daily_style": str(noti.get("daily_style") or "compact"),
        "max_images": max(1, min(9, int(noti.get("max_images", 1)))),
        "tools": _unique_strings(inter.get("tools") if inter.get("tools") is not None else [item["id"] for item in QUERY_TOOLS]),
        "chat_controls": bool(inter.get("chat_controls", False)),
        "chat_push_enabled": ":GroupMessage:" in str(target.get("umo") or "") and inter.get("chat_push_enabled") is True,
        "manager_ids": _unique_strings(inter.get("manager_ids") or []),
        "reminders_enabled": bool(inter.get("reminders_enabled", False)),
        "activities_enabled": bool(inter.get("activities_enabled", False)),
    }


def apply_subscription(targets: list[dict[str, Any]], umo: str, response: dict[str, Any]) -> bool:
    """聊天中修改订阅成功后写回本地配置，防止下次同步或重启被旧值覆盖。"""
    for target in targets:
        if target.get("umo") != umo:
            continue
        sub = target.setdefault("subscription", {})
        for field in ("communities", "keywords", "exclude_keywords", "channels", "scope_mode"):
            if field in response and response[field] is not None:
                sub[field] = copy.deepcopy(response[field])
        noti = target.setdefault("notifications", {})
        for field in ("daily_enabled", "daily_time", "updates_enabled", "revisions_enabled"):
            if field in response and response[field] is not None:
                noti[field] = response[field]
        return True
    return False


def load_settings_file(path: Path) -> dict[str, Any]:
    """从插件 data_dir/settings.json 读取持久化设置；不存在或损坏时退回默认结构。"""
    base = default_config()
    if not path.is_file():
        return base
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return base
    if not isinstance(raw, dict):
        return base
    for key in ("base_url", "tools_key", "tools_key_cleared", "card_font_path", "configuration_imported"):
        if key in raw and raw[key] is not None:
            base[key] = raw[key]
    if str(base.get("base_url") or "").rstrip("/") in {"http://anisignal.xyz", "http://www.anisignal.xyz"}:
        base["base_url"] = "https://anisignal.xyz"
    if isinstance(raw.get("platforms"), list):
        base["platforms"] = _unique_strings([str(p).lower() for p in raw["platforms"]]) or ["qq"]
    if isinstance(raw.get("targets"), list):
        rebuilt: list[dict[str, Any]] = []
        for item in raw["targets"]:
            if isinstance(item, dict):
                rebuilt.append(default_target(item))
        base["targets"] = rebuilt
    return base


def save_settings_file(path: Path, config: dict[str, Any]) -> None:
    """原子写入 settings.json，在 POSIX 下限制文件权限为 0600 保护 Token。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(config, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".settings-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(data)
        if os.name == "posix":
            os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
