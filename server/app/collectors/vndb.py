"""VNDB Kana API v2 采集器：跨会社追踪 Galgame / 视觉小说发售、官中、汉化补丁与国产新作。

只访问官方公开 JSON REST API（POST https://api.vndb.org/kana/release），纯匿名免无头浏览器：
- 支持预设模式：zh_official（官中/Steam 中文）、zh_patch（民间汉化补丁，默认过滤纯机翻）、
  ja_official（日厂官方新作/定档/跳票）、cn_original（国产 Galgame）、all_releases（全语言官方发售）；
- 支持按会社精准订阅：producer:p<id>（或粘贴 https://vndb.org/p<id> 自动归一化）；
- 同时拉取「最新登记条目（sort=id DESC）」与「近期/即将发售窗口（有界 released 范围，避开 TBA 霸榜）」，
  既能第一时间捕捉新作发表与汉化发布，也能在发售日跳票/调整时触发内容指纹变更并追加新版本。
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging
import re
from typing import Any

import httpx

from app.collectors.base import CollectorDeferred, CollectorError, USER_AGENT
from app.models.enums import Platform
from app.schemas.content import FetchResult
from app.services.collector_proxy import http_proxy_kwargs

logger = logging.getLogger(__name__)

VNDB_RELEASE_ENDPOINT = "https://api.vndb.org/kana/release"
VNDB_RELEASE_FIELDS = (
    "id, title, alttitle, released, official, patch, freeware, minage, platforms, "
    "languages{lang, title, mtl, main}, "
    "producers{id, name, original, developer, publisher}, "
    "extlinks{url, label, name}, "
    "vns{id, title, alttitle, olang, released, image{url, sexual, violence}}"
)
VNDB_PRESET_MODES = ("zh_official", "zh_patch", "ja_official", "cn_original", "all_releases")
_PRODUCER_URL_RE = re.compile(r"vndb\.org/(p\d{1,10})(?:[/?#]|$)", re.I)
_PRODUCER_ID_RE = re.compile(r"^(?:producer:)?(p\d{1,10})$", re.I)

PRESET_LABELS: dict[str, str] = {
    "zh_official": "VNDB 官方中文发售",
    "zh_patch": "VNDB 民间汉化补丁",
    "ja_official": "VNDB 日厂新作发售",
    "cn_original": "VNDB 国产视觉小说",
    "all_releases": "VNDB 全部官方发售",
}


def normalize_vndb_target(value: str) -> str:
    """将预设名、producer:p13、p13 或 https://vndb.org/p13 规整为标准 target_value。"""
    text = (value or "").strip()
    if not text:
        return ""
    if match := _PRODUCER_URL_RE.search(text):
        return f"producer:{match.group(1).lower()}"
    lowered = text.lower()
    if lowered in VNDB_PRESET_MODES:
        return lowered
    if match := _PRODUCER_ID_RE.fullmatch(lowered):
        return f"producer:{match.group(1).lower()}"
    return lowered


def build_vndb_filter(target_value: str) -> list[Any]:
    """根据预设模式或会社 ID 构造 VNDB Kana API v2 过滤表达式。"""
    mode = normalize_vndb_target(target_value)
    if mode == "zh_official":
        return [
            "and",
            ["or", ["lang", "=", "zh-Hans"], ["lang", "=", "zh-Hant"]],
            ["official", "=", 1],
        ]
    if mode == "zh_patch":
        return [
            "and",
            ["or", ["lang", "=", "zh-Hans"], ["lang", "=", "zh-Hant"]],
            ["official", "!=", 1],
        ]
    if mode == "ja_official":
        return ["and", ["lang", "=", "ja"], ["official", "=", 1]]
    if mode == "cn_original":
        return [
            "and",
            ["vn", "=", ["or", ["olang", "=", "zh-Hans"], ["olang", "=", "zh-Hant"]]],
            ["official", "=", 1],
        ]
    if mode == "all_releases":
        return ["official", "=", 1]
    if mode.startswith("producer:p"):
        producer_id = mode.split(":", 1)[1]
        return ["producer", "=", ["id", "=", producer_id]]
    raise CollectorError(f"不支持的 VNDB 采集目标：{target_value}")


def _is_pure_mtl_zh_patch(item: dict) -> bool:
    """过滤民间汉化中的纯机翻条目（全部中文语言项都标记 mtl=true）。"""
    langs = [
        entry for entry in (item.get("languages") or [])
        if isinstance(entry, dict) and entry.get("lang") in ("zh-Hans", "zh-Hant")
    ]
    return bool(langs) and all(bool(entry.get("mtl")) for entry in langs)


def _is_stale_backfill(released: str | None, *, cutoff_iso: str) -> bool:
    """跳过 VNDB 词条补录的老旧历史发售（早于近期窗口且非 TBA），避免 2010 年代考古条目占库。"""
    value = str(released or "").strip()
    if not value or value.upper() == "TBA":
        return False
    if len(value) == 4 and value.isdigit():
        return f"{value}-12-31" < cutoff_iso
    if len(value) == 7 and value[4] == "-":
        return f"{value}-28" < cutoff_iso
    if len(value) == 10 and value[4] == "-" and value[7] == "-":
        return value < cutoff_iso
    return False


def _retry_at_from_response(resp: httpx.Response) -> datetime:
    now = datetime.now(timezone.utc)
    retry_after = resp.headers.get("retry-after")
    if retry_after and retry_after.strip().isdigit():
        seconds = max(60, min(int(retry_after.strip()), 3600))
        return (now + timedelta(seconds=seconds)).replace(tzinfo=None)
    return (now + timedelta(minutes=15)).replace(tzinfo=None)


class VndbCollector:
    platform = Platform.VNDB
    proxy_url: str | None = None
    source_config: dict | None = None

    async def _post_query(self, client: httpx.AsyncClient, payload: dict[str, Any]) -> list[dict]:
        last_error: Exception | None = None
        for attempt in range(3):
            if attempt:
                await asyncio.sleep(min(2**attempt, 8))
            try:
                resp = await client.post(
                    VNDB_RELEASE_ENDPOINT,
                    json=payload,
                    headers={"User-Agent": USER_AGENT, "Content-Type": "application/json"},
                )
            except httpx.HTTPError as exc:
                last_error = exc
                continue
            if resp.status_code == 429:
                raise CollectorDeferred(
                    "VNDB API 限流，已顺延下次采集",
                    retry_at=_retry_at_from_response(resp),
                )
            if resp.status_code >= 500:
                last_error = CollectorError(f"VNDB API HTTP {resp.status_code}")
                continue
            if resp.status_code >= 400:
                err = CollectorError(f"VNDB API 请求失败（HTTP {resp.status_code}）：{resp.text[:200]}")
                err.stop_fallback = True  # type: ignore[attr-defined]
                raise err
            try:
                body = resp.json()
            except ValueError as exc:
                raise CollectorError(f"VNDB API 返回非 JSON：{exc}") from exc
            results = body.get("results")
            if not isinstance(results, list):
                raise CollectorError("VNDB API 响应缺少 results 列表")
            return [entry for entry in results if isinstance(entry, dict) and entry.get("id")]
        raise CollectorError(f"VNDB API 请求失败：{last_error}")

    async def fetch(self, target_type: str, target_value: str, limit: int = 30) -> FetchResult:
        if target_type != "releases":
            raise CollectorError(f"VNDB 不支持采集类型：{target_type}")
        mode = normalize_vndb_target(target_value)
        base_filter = build_vndb_filter(mode)
        cfg = self.source_config if isinstance(self.source_config, dict) else {}
        allow_mtl = bool(cfg.get("allow_mtl", False))
        include_backfill = bool(cfg.get("include_backfill", mode.startswith("producer:")))
        source_name = str(cfg.get("name") or PRESET_LABELS.get(mode) or f"VNDB · {mode}").strip()
        is_official_target = bool(cfg.get("is_official"))
        page_size = max(10, min(int(limit or 30), 50))

        now_utc = datetime.now(timezone.utc)
        fetched_at = now_utc.isoformat()
        today = now_utc.date()
        backfill_cutoff = (today - timedelta(days=180)).isoformat()
        window_start = (today - timedelta(days=14)).isoformat()
        window_end = (today + timedelta(days=120)).isoformat() if mode != "zh_patch" else today.isoformat()

        queries: list[dict[str, Any]] = [
            # 1) 最新登记条目：第一时间捕捉新作公开、Steam/官中页面上架与最新汉化补丁
            {
                "filters": base_filter,
                "fields": VNDB_RELEASE_FIELDS,
                "sort": "id",
                "reverse": True,
                "results": page_size,
            },
            # 2) 近期与即将发售窗口（有界日期避开 TBA 霸榜）：捕捉临近发售与跳票/改期
            {
                "filters": [
                    "and",
                    base_filter,
                    ["released", ">=", window_start],
                    ["released", "<=", window_end],
                ],
                "fields": VNDB_RELEASE_FIELDS,
                "sort": "released",
                "reverse": True,
                "results": page_size,
            },
        ]

        seen: set[str] = set()
        merged: list[dict] = []
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(25.0),
            follow_redirects=False,
            **http_proxy_kwargs(self.proxy_url),
        ) as client:
            for query in queries:
                rows = await self._post_query(client, query)
                for row in rows:
                    rid = str(row.get("id") or "").strip()
                    if not rid or rid in seen:
                        continue
                    if mode == "zh_patch" and not allow_mtl and _is_pure_mtl_zh_patch(row):
                        continue
                    if not include_backfill and _is_stale_backfill(row.get("released"), cutoff_iso=backfill_cutoff):
                        continue
                    seen.add(rid)
                    item = dict(row)
                    item["_target_mode"] = mode
                    item["_source_name"] = source_name
                    item["_source_external_id"] = f"vndb:{mode}"
                    item["_target_official"] = is_official_target
                    item["_fetched_at"] = fetched_at
                    item["external_id"] = f"vndb:{rid}"
                    merged.append(item)

        return FetchResult(
            platform=self.platform,
            fetch_kind="vndb_releases",
            items=merged,
        )
