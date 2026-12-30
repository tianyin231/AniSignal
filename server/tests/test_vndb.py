"""VNDB Kana API v2 采集器、解析器与 R18 图片剥离策略单测。"""

from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.clock import utcnow
from app.collectors.base import CollectorDeferred
from app.collectors.vndb import VndbCollector, build_vndb_filter, normalize_vndb_target
from app.models import ContentVersion, RawContent
from app.parsers.vndb import parse_release, parse_vndb_released_at
from app.schemas.api import validate_target_value
from app.services.ingest import ingest_items


def _sample_release(
    rid: str = "r120001",
    *,
    title: str = "Sample Visual Novel",
    alttitle: str = "サンプル作品",
    zh_title: str = "示例视觉小说",
    released: str = "2026-12-20",
    official: bool = True,
    patch: bool = False,
    minage: int = 0,
    sexual: int = 0,
    violence: int = 0,
    mtl: bool = False,
    olang: str = "ja",
    lang: str = "zh-Hans",
) -> dict:
    return {
        "id": rid,
        "title": title,
        "alttitle": alttitle,
        "released": released,
        "official": official,
        "patch": patch,
        "freeware": False,
        "minage": minage,
        "platforms": ["win", "swi"],
        "languages": [{"lang": lang, "title": zh_title, "mtl": mtl, "main": True}],
        "producers": [
            {"id": "p13", "name": "Key", "original": "Key", "developer": True, "publisher": False},
            {"id": "p99", "name": "HIKARI FIELD", "original": None, "developer": False, "publisher": True},
        ],
        "extlinks": [{"url": "https://store.steampowered.com/app/123456/", "label": "Steam", "name": "steam"}],
        "vns": [
            {
                "id": "v50001",
                "title": title,
                "alttitle": alttitle,
                "olang": olang,
                "released": released,
                "image": {
                    "url": "https://t.vndb.org/cv/01/50001.jpg",
                    "sexual": sexual,
                    "violence": violence,
                },
            }
        ],
        "_target_mode": "zh_official",
        "_source_name": "VNDB · 官方中文发售",
        "_source_external_id": "vndb:zh_official",
        "_fetched_at": utcnow().replace(tzinfo=timezone.utc).isoformat(),
    }


def test_vndb_target_normalization_and_validation() -> None:
    assert normalize_vndb_target("zh_official") == "zh_official"
    assert normalize_vndb_target("  ZH_PATCH ") == "zh_patch"
    assert normalize_vndb_target("p13") == "producer:p13"
    assert normalize_vndb_target("https://vndb.org/p30") == "producer:p30"
    assert validate_target_value("vndb", "releases", "https://vndb.org/p13") == "producer:p13"
    assert validate_target_value("vndb", "releases", "cn_original") == "cn_original"

    with pytest.raises(ValueError):
        validate_target_value("vndb", "releases", "invalid_mode")
    with pytest.raises(ValueError):
        validate_target_value("vndb", "feed", "zh_official")


def test_vndb_filter_modes() -> None:
    assert build_vndb_filter("zh_official")[0] == "and"
    assert ["official", "=", 1] in build_vndb_filter("zh_official")
    assert ["official", "!=", 1] in build_vndb_filter("zh_patch")
    assert ["lang", "=", "ja"] in build_vndb_filter("ja_official")
    assert build_vndb_filter("cn_original")[1][0] == "vn"
    assert build_vndb_filter("producer:p13") == ["producer", "=", ["id", "=", "p13"]]


def test_vndb_parser_r18_and_suggestive_media_stripping() -> None:
    # 1) R18 (minage >= 18): 剥离封面图，完整保留文字情报
    r18_raw = _sample_release("r180001", minage=18, sexual=0, violence=0, released="2027-02-26")
    r18 = parse_release(r18_raw)
    assert r18.media == []
    assert r18.extra["r18"] is True
    assert r18.extra["media_stripped"] is True
    assert "示例视觉小说" in r18.title
    assert "2027-02-26" in (r18.text or "")
    assert "Key" in (r18.text or "")
    assert "https://store.steampowered.com/app/123456/" in (r18.text or "")

    # 2) 全年龄但图片存在性暗示或暴力标记 (sexual >= 1 / violence >= 1): 同样剥离封面
    suggestive = parse_release(_sample_release("r180002", minage=0, sexual=1, violence=0))
    assert suggestive.media == []
    assert suggestive.extra["r18"] is False
    assert suggestive.extra["media_stripped"] is True

    violent = parse_release(_sample_release("r180003", minage=15, sexual=0, violence=1))
    assert violent.media == []
    assert violent.extra["media_stripped"] is True

    # 3) 全年龄且封面安全 (sexual=0, violence=0): 正常保留封面
    safe = parse_release(_sample_release("r180004", minage=0, sexual=0, violence=0))
    assert safe.media == ["https://t.vndb.org/cv/01/50001.jpg"]
    assert safe.extra["r18"] is False
    assert safe.extra["media_stripped"] is False


def test_vndb_released_date_parsing() -> None:
    fetched = "2026-12-17T06:00:00+00:00"
    assert parse_vndb_released_at("2026-12-20", fetched_at=fetched) == datetime(2026, 12, 20, tzinfo=timezone.utc)
    assert parse_vndb_released_at("2027-03", fetched_at=fetched) == datetime(2027, 3, 28, tzinfo=timezone.utc)
    assert parse_vndb_released_at("2027", fetched_at=fetched) == datetime(2027, 12, 31, tzinfo=timezone.utc)
    assert parse_vndb_released_at("TBA", fetched_at=fetched) == datetime(2026, 12, 17, 6, 0, tzinfo=timezone.utc)


@pytest.mark.asyncio
async def test_vndb_collector_filters_mtl_dedupes_and_avoids_tba_flood(monkeypatch: pytest.MonkeyPatch) -> None:
    seen_payloads: list[dict] = []
    today_str = (utcnow() - timedelta(days=1)).strftime("%Y-%m-%d")
    human_patch = _sample_release("r200001", official=False, patch=True, mtl=False, released=today_str)
    mtl_patch = _sample_release("r200002", official=False, patch=True, mtl=True, released=today_str)
    old_backfill = _sample_release("r200003", official=False, patch=True, mtl=False, released="2012-05-01")

    async def fake_post(self, url, *, json=None, headers=None, **kwargs):
        seen_payloads.append(json)
        if json["sort"] == "id":
            return httpx.Response(200, json={"results": [human_patch, mtl_patch, old_backfill], "more": False})
        return httpx.Response(200, json={"results": [human_patch], "more": False})

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    collector = VndbCollector()
    collector.source_config = {"name": "VNDB 汉化测试"}
    res = await collector.fetch("releases", "zh_patch", limit=20)

    assert len(seen_payloads) == 2
    assert seen_payloads[0]["sort"] == "id"
    assert seen_payloads[1]["sort"] == "released"
    # 第二次按 released 排序必须带上限过滤，防止 TBA 占满首页
    assert any(isinstance(clause, list) and clause[0] == "released" and clause[1] == "<=" for clause in seen_payloads[1]["filters"])
    # 去重且过滤掉纯机翻补丁
    assert [item["id"] for item in res.items] == ["r200001"]
    assert res.items[0]["external_id"] == "vndb:r200001"


@pytest.mark.asyncio
async def test_vndb_collector_429_raises_deferred(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_post(self, url, *, json=None, headers=None, **kwargs):
        return httpx.Response(429, headers={"retry-after": "120"}, text="rate limited")

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    with pytest.raises(CollectorDeferred):
        await VndbCollector().fetch("releases", "ja_official", limit=10)


@pytest.mark.asyncio
async def test_vndb_release_delay_appends_content_version(session) -> None:
    from sqlalchemy import select

    initial = _sample_release("r300001", released="2026-12-25", minage=18)
    s1 = await ingest_items(session, "vndb_releases", [initial], community="galgame")
    assert s1.items_new == 1
    assert s1.items_updated == 0

    delayed = _sample_release("r300001", released="2027-02-26", minage=18)
    s2 = await ingest_items(session, "vndb_releases", [delayed], community="galgame")
    assert s2.items_new == 0
    assert s2.items_updated == 1

    raw = await session.scalar(select(RawContent).where(RawContent.external_id == "vndb:r300001"))
    assert raw is not None
    assert raw.community == "galgame"
    assert raw.raw_only and not raw.visible  # 结构化来源仅可在原文模式查看，未进入已审列表
    versions = list(
        await session.scalars(
            select(ContentVersion).where(ContentVersion.raw_content_id == raw.id).order_by(ContentVersion.version)
        )
    )
    assert len(versions) == 2
    assert "2026-12-25" in (versions[0].text or "")
    assert "2027-02-26" in (versions[1].text or "")
