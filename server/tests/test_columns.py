"""专栏从既有的公开正文建立索引，不能把修订号当成游戏版本。"""

from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import create_engine, text

from app.api import main as api_main, public_feeds
from app.clock import utcnow
from app.models import ContentSchedule, ContentVersion, Event, Evidence, MetricSnapshot, Product, RawContent, RedeemCode, Source
from app.release_tags import backfill_release_tags, highlight_kind, release_name, release_tag
from app.services.calendar import calendar_entries
from app.services.columns import _extract_declared_end
from app.services.content_preview import excerpt
from app.services.product_matching import foreign_product
from app.services.ingest import ingest_items


@pytest.mark.parametrize("title, expected", [
    ("《鸣潮》４．８版本前瞻", "4.8"), ("V4.8 商店上新", "4.8"),
    ("Version 4.8 Special Program", "4.8"), ("Ver. 4.8.1 更新", "4.8.1"),
    ("4.8 版本「新篇」PV", "4.8"), ("4.8 卡池详情", "4.8"),
    ("4.8「新篇」版本前瞻", "4.8"),
    ("12.12 维护公告 10:00", None), ("2026.12.12版本调整", None),
    ("EP3.6 先约电台", None), ("4.8版本和4.9版本对比", None),
    ("价格 9.99 元，折扣 2.5%", None), ("前瞻特别节目", None),
])
def test_release_tag(title, expected):
    assert release_tag(title) == expected


@pytest.mark.parametrize("title, name, kind", [
    ("《鸣潮》4.8 版本「来自胶卷的旅客」更新维护公告", "来自胶卷的旅客", "update"),
    ("４．８版本 PV「解冻」", "解冻", "trailer"),
    ("４．８版本「向海而行，直到黎明」更新说明", "向海而行，直到黎明", "update"),
    ("「风起之时」4.8版本更新说明", "风起之时", "update"),
    ("4.8版本「商城」上新说明", None, None),
    ("4.8版本「商店」商品一览", None, None),
    ("4.8版本 PV 音乐已上线", None, None),
    ("4.8版本内容前瞻", None, "preview"),
    ('Version 4.8 "Over the Mountains, Towards the Distant Sea" Update Announcement',
     "Over the Mountains, Towards the Distant Sea", "update"),
    ("4.8「夏日」版本前瞻特别节目", "夏日", "preview"),
    ('Version 4.8 Trailer: "A New Dawn"', "A New Dawn", "trailer"),
    ("4.8 版本活动一览", None, "events"),
    ("4.8 版本限时活动「夏日」", None, None),
    ("4.8 版本「某角色」卡池开启", None, None),
    ("4.8版本角色 PV「闪光」", None, None),
    ("4.8.1 版本「小更新」", None, None),
])
def test_release_features_require_version_context(title, name, kind):
    assert release_name(title, "4.8") == name
    assert highlight_kind(title, name) == kind


def test_backfill_release_tags_batched():
    with create_engine("sqlite://").begin() as conn:
        conn.execute(text("CREATE TABLE content_versions (id INTEGER PRIMARY KEY, title TEXT, text TEXT, release_tag TEXT)"))
        conn.execute(text("INSERT INTO content_versions (id, title, text) VALUES (:id, :title, :body)"), [
            {"id": i, "title": "4.8版本更新" if i == 1 else "公告", "body": "Version 4.9" if i == 501 else ""}
            for i in range(1, 502)
        ])
        backfill_release_tags(conn)
        assert conn.execute(text("SELECT id, release_tag FROM content_versions WHERE release_tag IS NOT NULL")).all() == [
            (1, "4.8"), (501, "4.9"),
        ]


async def _item(session, number, title, *, community="wuwa", official=True, hidden=False, platform="bilibili"):
    source = Source(platform=platform, name=f"账号 {number}", external_id=str(number),
                    identity="official" if official else "user")
    session.add(source)
    await session.flush()
    item = RawContent(community=community, source_id=source.id, external_id=str(number), platform=platform,
                      content_type="post", hidden=hidden, published_at=utcnow() - timedelta(days=number))
    session.add(item)
    await session.flush()
    session.add(ContentVersion(raw_content_id=item.id, title=title, version=1))
    await session.flush()
    return item


async def test_archive_keeps_distinct_content_scopes_and_visible_evidence(client, session):
    update = await _item(session, 1, "4.8版本更新")
    preview = await _item(session, 2, "Version 4.8 Special Program", platform="youtube")
    guide = await _item(session, 3, "V4.8 玩法详解", official=False)
    await _item(session, 4, "V4.8 版本前瞻", community="hsr")
    await _item(session, 5, "4.9版本预测", official=False)
    hidden = await _item(session, 6, "4.9版本更新", hidden=True)
    await _item(session, 7, "V4.8 不能跨区", community="ai")
    event = Event(community="wuwa", title="前瞻", category="version_update")
    session.add(event)
    await session.flush()
    session.add_all([
        Evidence(event_id=event.id, raw_content_id=preview.id),
        Evidence(event_id=event.id, raw_content_id=update.id, role="excluded"),
        ContentSchedule(raw_content_id=preview.id, kind="broadcast", title="历史前瞻",
                        start_at=utcnow() - timedelta(days=180)),
        ContentSchedule(raw_content_id=hidden.id, kind="activity", title="已隐藏", start_at=utcnow()),
        RedeemCode(raw_content_id=update.id, code="NEW", expires_at=utcnow() + timedelta(days=1)),
        RedeemCode(raw_content_id=preview.id, code="OLD", expires_at=utcnow() - timedelta(days=1)),
        RedeemCode(raw_content_id=hidden.id, code="HIDDEN"),
    ])
    await session.commit()
    data = (await client.get("/api/columns?community=all")).json()
    assert [(c["key"], c["count"]) for c in data["columns"]] == [("wuwa:v4.8", 3), ("hsr:v4.8", 1)]
    assert data["current"] == "wuwa:v4.8"
    assert [i["event_id"] for i in data["items"]] == [None, event.id, None]
    assert [s["title"] for s in data["schedules"]] == ["历史前瞻"]
    assert [c["code"] for c in data["codes"]] == ["NEW"]
    assert (await client.get(f"/api/contents/{update.id}")).json()["column_key"] == data["current"]
    assert (await client.get(f"/api/contents/{guide.id}")).json()["column_key"] == data["current"]
    matched = (await client.get("/api/columns?community=wuwa&q=special")).json()
    assert matched["total"] == 1 and matched["items"][0]["id"] == preview.id
    assert matched["columns"][0]["count"] == 3
    assert not (await client.get("/api/columns?community=wuwa&q=%25")).json()["items"]
    older = (await client.get("/api/columns?community=wuwa&channel=official&order=asc&limit=1")).json()
    assert older["total"] == 2 and older["items"][0]["id"] == preview.id
    assert (await client.get("/api/columns?community=wuwa&column=hsr:v4.8")).status_code == 404
    assert (await client.get("/api/columns?community=wuwa&column=wuwa:v4.9")).status_code == 404
    client.cookies.set("anisignal_session", "live")
    client.cookies.set("anisignal_hidden", "hsr.game:youtube")
    blocked = (await client.get("/api/columns?community=all")).json()
    assert len(blocked["columns"]) == 1 and blocked["total"] == 2 and not blocked["schedules"]
    assert (await client.get("/api/columns?community=hsr")).json()["total"] == 1


async def test_archive_follows_latest_content_without_duplicating_revisions(client, session):
    item = await _item(session, 1, "4.8版本更新公告")
    session.add(ContentVersion(raw_content_id=item.id, title="4.9版本更新公告", version=2))
    await session.commit()
    data = (await client.get("/api/columns?community=wuwa")).json()
    assert len(data["columns"]) == 1 and data["current"] == "wuwa:v4.9"
    assert data["items"][0]["revisions"] == 1 and data["total"] == 1
    item.hidden = True
    await session.commit()
    assert not (await client.get("/api/columns?community=wuwa")).json()["columns"]


async def test_release_features_stay_visible_across_filters_and_respect_scope(client, session):
    await _item(session, 1, "4.8版本「隐藏」更新公告", hidden=True)
    await _item(session, 2, "4.8版本「猜测」更新说明", official=False)
    await _item(session, 3, "4.8版本「另一个游戏」更新公告", community="hsr")
    update = await _item(session, 4, "4.8版本「新篇」更新说明")
    trailer = await _item(session, 5, "4.8版本 PV「新篇」", platform="youtube")
    session.add(ContentVersion(raw_content_id=trailer.id, version=2, title="4.8版本 PV「新篇」",
                               normalized_json={"media": ["https://example.com/poster.jpg"]}))
    await _item(session, 6, "4.8版本 PV「新篇」")
    await _item(session, 7, "4.7版本「往期」前瞻特别节目")
    await session.commit()
    params = {"community": "all", "column": "wuwa:v4.8", "limit": 1, "channel": "community", "q": "无匹配"}
    data = (await client.get("/api/columns", params=params)).json()
    assert not data["items"]
    assert {c["key"]: c.get("subtitle") for c in data["columns"]} == {
        "wuwa:v4.8": "新篇", "wuwa:v4.7": "往期", "hsr:v4.8": "另一个游戏",
    }
    assert [h["id"] for h in data["highlights"]] == [update.id, trailer.id]
    assert data["highlights"][1]["cover"] == "https://example.com/poster.jpg"
    client.cookies.set("anisignal_session", "live")
    client.cookies.set("anisignal_hidden", "hsr.game:youtube")
    filtered = (await client.get("/api/columns", params=params)).json()
    assert all(c["community"] == "wuwa" for c in filtered["columns"])
    assert all(h["id"] != trailer.id and not h["cover"] for h in filtered["highlights"])


async def test_localized_version_name_and_shortcuts_prefer_visible_chinese_posts(client, session):
    english = await _item(session, 1, 'Version 4.8 Trailer: "Wind at Dawn"', platform="youtube")
    chinese = await _item(session, 2, '4.8版本PV：「晨风」')
    await _item(session, 3, '4.8版本「晨风」PV')
    await _item(session, 4, '4.7版本「商城」上新说明')
    await session.commit()
    data = (await client.get("/api/columns?community=all")).json()
    assert data["columns"][0]["subtitle"] == "晨风"
    assert data["highlights"][0]["id"] == chinese.id
    assert "subtitle" not in data["columns"][1]
    client.cookies.set("anisignal_session", "live")
    client.cookies.set("anisignal_hidden", "game:bilibili")
    data = (await client.get("/api/columns?community=all")).json()
    assert data["columns"][0]["subtitle"] == "Wind at Dawn"
    assert data["highlights"][0]["id"] == english.id


async def test_sources_keep_page_history_lists_and_repo_releases_separate(client, session, admin_headers):
    await client.post("/api/admin/communities", headers=admin_headers,
                      json={"key": "tools", "label": "工具", "domain": "feed"})
    page = {"url": "https://example.com/plans", "title": "V3.0 服务说明", "is_official": True,
            "source_name": "示例", "watch_mode": "page_watch"}
    for body in ("开放 10 个名额，申请后生效。", "开放 20 个名额，申请后生效。"):
        await ingest_items(session, "web_page_watch", [dict(page, text=body)], community="tools")
    await ingest_items(session, "web_page_list", [
        dict(page, url=f"https://example.com/news/{i}", source_url="https://example.com/news",
             watch_mode="list_watch", title=f"公告 {i}") for i in (1, 2)
    ], community="tools")
    await ingest_items(session, "github_releases", [
        {"repo": repo, "tag_name": tag, "kind": "release", "url": f"https://github.com/{repo}/releases/tag/{tag}"}
        for repo, tag in [("demo/a", "v3.0"), ("demo/a", "v3.1"), ("demo/b", "v3.0")]
    ], community="tools")
    await ingest_items(session, "rss_feed", [{"feed_url": "https://example.com/feed.xml",
                       "source_name": "博客", "title": "3.0版本介绍", "url": "https://example.com/post"}], community="tools")
    await _item(session, 30, "3.0版本前瞻", community="tools")
    await session.commit()
    data = (await client.get("/api/columns?community=tools")).json()
    assert all(c["kind"] == "source" for c in data["columns"])
    assert {c["name"]: c["count"] for c in data["columns"]} == {
        "V3.0 服务说明": 1, "示例": 2, "demo/a": 2, "demo/b": 1, "博客": 1,
    }
    assert (await client.get("/api/feeds/overview?community=tools")).json()["has_source_columns"]
    keys = {c["name"]: c["key"] for c in data["columns"]}
    article = (await client.get("/api/columns", params={"community": "tools", "column": keys[page["title"]]})).json()
    assert article["items"][0]["watch_mode"] == "page_watch"
    assert article["items"][0]["revisions"] == 1
    assert article["items"][0]["last_revision_at"]
    repo = (await client.get("/api/columns", params={"community": "tools", "column": keys["demo/a"]})).json()
    assert {item["tag_name"] for item in repo["items"]} == {"v3.0", "v3.1"}
    assert not repo["codes"] and not repo["schedules"]


async def test_game_site_requires_official_list_or_feed_for_version(client, session):
    page = {"title": "V3.0 版本说明", "url": "https://example.com/watch", "watch_mode": "page_watch",
            "source_name": "公告页", "is_official": True}
    await ingest_items(session, "web_page_watch", [page])
    await ingest_items(session, "web_page_list", [
        dict(page, url="https://example.com/news/article", source_url="https://example.com/news",
             watch_mode="list_watch", title="3.1版本特别节目")
    ])
    await ingest_items(session, "rss_feed", [
        {"title": "V3.2 更新", "feed_url": "https://example.com/rss", "url": "https://example.com/feed/1",
         "source_name": "官方订阅", "first_party": True},
    ])
    await session.commit()
    columns = (await client.get("/api/columns?community=wuwa")).json()["columns"]
    assert {c["name"] for c in columns if c["kind"] == "version"} == {"3.1", "3.2"}
    assert len([c for c in columns if c["kind"] == "source"]) == 3


@pytest.mark.parametrize("title, name, kind", [
    ("Version 3.5: Blade of Past Resounds", "Blade of Past Resounds", None),
    ("3.5版本PV《鸣潮：破晓》", "破晓", "trailer"),
    ("《鸣潮：破晓》3.5版本更新公告", "破晓", "update"),
    ("3.5版本年度篇章「破晓」PV", "破晓", "trailer"),
])
def test_edition_names(title, name, kind):
    assert release_name(title, "3.5") == name
    assert highlight_kind(title, name) == kind


async def test_windows_noise_and_sparse_records(client, session):
    await _item(session, 1, "爱弥斯 v0.1 模型")
    await _item(session, 2, "3.3.1版本兼容公告")
    await _item(session, 3, "5.5版本预测")
    await _item(session, 4, "5.0版本配置要求")
    await _item(session, 5, "3.5版本更新公告")
    await _item(session, 6, "3.5版本PV")
    await _item(session, 7, "3.5版本前瞻")
    await _item(session, 8, "3.5版本互动抽奖")
    old = await _item(session, 130, "3.4版本更新公告")
    await _item(session, 9, "3.4版本攻略", official=False)
    await _item(session, 10, "3.4版本复刻回顾")
    post = await _item(session, 11, "盘点", official=False)
    session.add(ContentVersion(raw_content_id=post.id, version=2, title="盘点", text="上次 3.4版本的内容"))
    session.add(RedeemCode(raw_content_id=old.id, code="HISTORY", expires_at=utcnow() - timedelta(days=120)))
    await session.commit()
    data = (await client.get("/api/columns?community=wuwa&quiet=true")).json()
    assert data["current"] == "wuwa:v3.5" and data["total"] == 3
    assert {c["name"] for c in data["columns"] if not c["sparse"]} == {"3.5"}
    assert not {"0.1", "3.3.1", "5.5"} & {c["name"] for c in data["columns"]}
    data = (await client.get("/api/columns?community=wuwa&column=wuwa:v3.4")).json()
    entry = next(c for c in data["columns"] if c["key"] == data["current"])
    assert entry["status"] == "archived" and entry["count"] == data["total"] == 1
    assert entry["last_at"] == old.published_at.isoformat()
    assert [(c["code"], c["expired"]) for c in data["codes"]] == [("HISTORY", True)]


async def test_window_benefits_and_rich_features(client, session):
    en = await _item(session, 2, 'Version 4.0 Trailer: "Dawn"', platform="youtube")
    poster = "https://example.com/cover.jpg"
    session.add(ContentVersion(raw_content_id=en.id, version=2, title='Version 4.0 Trailer: "Dawn"',
                               normalized_json={"media": [poster]}))
    cn = await _item(session, 1, "4.0版本PV《鸣潮：黎明》")
    session.add(ContentVersion(raw_content_id=cn.id, version=2, title="4.0版本PV《鸣潮：黎明》", text="全新区域现已开放"))
    await _item(session, 5, "4.0版本更新公告")
    benefit = await _item(session, 3, "直播福利")
    foreign = await _item(session, 4, "直播福利", community="hsr")
    event = Event(community="wuwa", title="新区域", category="version_update", conclusion="已开放",
                  facts=[{"label": "区域", "value": "海岸"}])
    session.add(event)
    await session.flush()
    now = utcnow().replace(hour=3)
    session.add_all([
        MetricSnapshot(raw_content_id=cn.id, metrics={"view": 120, "like": 9}),
        Evidence(event_id=event.id, raw_content_id=cn.id),
        RedeemCode(raw_content_id=benefit.id, code="BONUS"),
        RedeemCode(raw_content_id=foreign.id, community="hsr", code="OTHER"),
        ContentSchedule(raw_content_id=en.id, kind="maintenance", title="Version 4.0 Update",
                        start_at=now, end_at=now + timedelta(hours=5)),
        ContentSchedule(raw_content_id=benefit.id, kind="maintenance", title="4.0版本更新", start_at=now + timedelta(hours=1)),
        ContentSchedule(raw_content_id=cn.id, kind="raffle", title="抽奖", start_at=now),
    ])
    await session.commit()
    data = (await client.get("/api/columns?community=all&topic=preview&limit=1")).json()
    assert data["columns"][0]["subtitle"] == "黎明"
    assert data["total"] == 2 and data["items"][0]["metrics"]["like"] == 9
    assert data["items"][0]["excerpt"] == "全新区域现已开放"
    assert data["events"][0]["facts"] == event.facts and data["items"][0]["event_summary"] == "已开放"
    trailer = next(h for h in data["highlights"] if h["kind"] == "trailer")
    assert trailer["id"] == cn.id and trailer["cover"] == poster and trailer["cover_platform"] == "youtube"
    assert [c["code"] for c in data["codes"]] == ["BONUS"]
    assert [s["title"] for s in data["schedules"]] == ["4.0版本更新"] and data["schedules"][0]["end_at"]
    en.hidden = True
    other = await _item(session, 6, "4.0版本美术展示")
    session.add(ContentVersion(raw_content_id=other.id, version=2, title="4.0版本美术展示",
                               normalized_json={"media": ["javascript:void(0)", poster]}))
    await session.commit()
    data = (await client.get("/api/columns?community=wuwa")).json()
    assert data["columns"][0]["covers"] == [{"platform": "bilibili", "cover": poster}]


async def test_preview_keeps_active_edition_and_assigns_untagged_codes_once(client, session):
    await _item(session, 35, "《鸣潮》4.0版本更新公告")
    await _item(session, 34, "4.0版本活动一览")
    await _item(session, 2, "4.0版本问题修复")
    await _item(session, 6, "4.1版本前瞻")
    await _item(session, 5, "4.1版本PV")
    await _item(session, 4, "4.1版本特别节目")
    benefit = await _item(session, 3, "直播福利")
    session.add(RedeemCode(raw_content_id=benefit.id, code="PREVIEW"))
    await session.commit()
    active = (await client.get("/api/columns?community=wuwa&topic=issue")).json()
    assert active["current"] == "wuwa:v4.0" and not active["codes"]
    assert [c["status"] for c in active["columns"]] == ["active", "upcoming"]
    assert "subtitle" not in active["columns"][0]
    assert active["total"] == 1
    upcoming = (await client.get("/api/columns?community=wuwa&column=wuwa:v4.1")).json()
    assert [c["code"] for c in upcoming["codes"]] == ["PREVIEW"]


async def test_early_collaboration_does_not_archive_upcoming_release(client, session):
    teaser = "联动将于4.8版本正式上线"
    assert highlight_kind(teaser, None) is None
    await _item(session, 85, teaser)
    await _item(session, 80, "4.8版本前瞻特别节目预告")
    previous = await _item(session, 44, "4.7版本前瞻")
    await _item(session, 43, "4.7版本PV")
    await _item(session, 40, "4.7版本活动一览")
    preview = await _item(session, 6, "4.8版本「新篇」前瞻特别节目")
    await _item(session, 3, "4.8版本PV「新篇」")
    await _item(session, 2, "4.8版本更新公告")
    launch = utcnow() + timedelta(days=10)
    session.add_all([
        ContentSchedule(raw_content_id=previous.id, kind="maintenance", title="4.7版本更新维护",
                        start_at=utcnow() - timedelta(days=30)),
        ContentSchedule(raw_content_id=preview.id, kind="maintenance", title="4.8版本预下载开启",
                        start_at=launch - timedelta(days=2)),
        ContentSchedule(raw_content_id=preview.id, kind="maintenance", title="Version 4.8 Release", start_at=launch),
        ContentSchedule(raw_content_id=preview.id, kind="activity", title="4.8版本上线", start_at=launch),
    ])
    await session.commit()
    data = (await client.get("/api/columns?community=wuwa&column=wuwa:v4.8")).json()
    current, upcoming = data["columns"]
    assert current["status"] == "active" and current["end_at"] == launch.isoformat()
    assert upcoming["subtitle"] == "新篇" and upcoming["status"] == "upcoming"
    assert upcoming["launch_at"] == launch.isoformat() and data["total"] == 3
    assert len(data["schedules"]) == 2
    assert data["schedules"][1]["title"] == "4.8版本上线" and data["schedules"][1]["kind"] == "maintenance"


async def test_chapter_trailer_matches_confirmed_edition_name(client, session):
    await _item(session, 3, "《鸣潮：新篇》4.0版本前瞻通讯")
    for number, name in [(2, "新篇"), (1, "其他角色")]:
        title = f"《鸣潮：{name}》PV｜主题预告"
        raw = await _item(session, number, title)
        session.add(ContentVersion(raw_content_id=raw.id, version=2, title=title, text="4.0版本"))
    await session.commit()
    data = (await client.get("/api/columns?community=wuwa&topic=preview")).json()
    assert data["columns"][0]["subtitle"] == "新篇"
    assert [h["title"] for h in data["highlights"] if h["kind"] == "trailer"] == ["《鸣潮：新篇》PV｜主题预告"]


async def test_community_spam_removed_before_count_and_paging(client, session):
    await _item(session, 9, "4.7版本更新公告")
    guide = await _item(session, 8, "4.7版本攻略", official=False)
    for number, title in enumerate(["代肝价格表", "剧情泄露", "泄密", "内鬼消息", "爆料", "Leaks"], 1):
        await _item(session, number, f"4.7版本{title}", official=False)
    data = (await client.get("/api/columns?community=wuwa&channel=community&limit=1")).json()
    assert data["columns"][0]["count"] == 2
    assert data["total"] == 1 and data["items"][0]["id"] == guide.id
    assert (await client.get("/api/columns?community=wuwa&q=代肝")).json()["total"] == 0


def test_steam_excerpt_strips_bbcode_before_truncation():
    assert excerpt('[img src="https://example.com/a"] [h1]更新[/h1]\n[b] 内容 [/b] [url=x]说明[/url]') == "更新 内容 说明"
    assert excerpt("[img]https://example.com/image.jpg[/img]") is None
    assert excerpt("[News]  <b>内容</b>   标签") == "[News] 内容 标签"


async def test_column_events_exclude_boilerplate_and_metadata(client, session):
    raw = await _item(session, 1, "4.7版本更新公告")
    other = await _item(session, 2, "4.7版本前瞻")
    neutral = [{"label": key, "value": "内容"} for key in ("类目", "首见时间", "证据数", "来源平台")]
    for title, summary, conclusion, count in [
        ("角色头像", "本期角色头像已发布，玩家可自行下载。", "官方版本/活动信息", 1),
        ("话题动态", None, "官方发布新公告", 1),
        ("4.7版本维护公告", "官方版本/活动信息", "官方发布新公告", 2),
        ("补偿公告", "维护延长两小时，发放补偿。", "官方发布新公告", 1),
    ]:
        event = Event(community="wuwa", title=title, category="version_update", summary=summary,
                      conclusion=conclusion, facts=neutral)
        session.add(event)
        await session.flush()
        for item in [raw, other][:count]:
            session.add(Evidence(raw_content_id=item.id, event_id=event.id))
    await session.commit()
    data = (await client.get("/api/columns?community=wuwa")).json()
    assert {e["title"] for e in data["events"]} == {"补偿公告", "4.7版本维护公告"}
    assert all(not e["facts"] and not e["conclusion"] for e in data["events"])
    assert not data["events"][0]["summary"]


async def test_archive_recalls_unknown_expiry_without_exposing_disabled_codes(client, session):
    item = await _item(session, 110, "3.5版本更新公告")
    session.add_all([RedeemCode(raw_content_id=item.id, code="PAST"),
                     RedeemCode(raw_content_id=item.id, code="REMOVED", status="disabled")])
    await session.commit()
    data = (await client.get("/api/columns?community=wuwa")).json()
    assert [(code["code"], code["expired"]) for code in data["codes"]] == [("PAST", True)]


async def test_schedule_matches_translations_and_keeps_phases_separate(client, session):
    item = await _item(session, 1, "4.7版本更新公告")
    start = utcnow() + timedelta(days=1)
    titles = [
        ("pool", "4.7版本活动跃迁（其二）"), ("pool", "Version 4.7 Event Warp: Phase II"),
        ("pool", "上半卡池"), ("activity", "材料双倍掉落"), ("activity", "Double Drop Event"),
        ("activity", "限时战斗活动"), ("activity", "Combat Event"),
    ]
    for kind, title in titles:
        end = start + timedelta(days=5) if title.isascii() else None
        session.add(ContentSchedule(raw_content_id=item.id, title=title, kind=kind, start_at=start, end_at=end))
    await session.commit()
    schedules = (await client.get("/api/columns?community=wuwa")).json()["schedules"]
    assert {s["title"] for s in schedules} == {"4.7版本活动跃迁（其二）", "上半卡池", "材料双倍掉落", "限时战斗活动"}
    assert all(s["end_at"] for s in schedules if s["title"] != "上半卡池")


async def test_cover_ranking_prioritizes_video_and_avoids_infographics(client, session):
    for n, title, video in [
        (1, "4.0版本前瞻特别节目回顾长图", False),
        (2, "4.0版本前瞻", False),
        (3, "4.0版本角色演示", True),
        (4, "4.0版本PV", True),
    ]:
        raw = await _item(session, n, title)
        raw.content_type = "video" if video else "post"
        session.add(ContentVersion(raw_content_id=raw.id, version=2, title=title,
                                   normalized_json={"media": [f"https://example.com/{n}.jpg"]}))
    await session.commit()
    data = (await client.get("/api/columns?community=wuwa")).json()
    assert [c["cover"] for c in data["columns"][0]["covers"]] == [
        f"https://example.com/{n}.jpg" for n in [4, 3, 2, 1]
    ]


async def test_columns_public_cache_scope_and_visibility(client, session, monkeypatch):
    item = await _item(session, 1, "4.8版本更新公告")
    await _item(session, 2, "4.8版本前瞻", platform="youtube")
    await session.commit()
    stored = {}
    redis = AsyncMock()
    redis.get.side_effect = stored.get
    redis.set.side_effect = lambda key, value, ex: stored.update({key: value})
    monkeypatch.setattr(api_main.app.state, "redis", redis, raising=False)
    archive = AsyncMock(wraps=public_feeds.column_archive)
    monkeypatch.setattr(public_feeds, "column_archive", archive)
    url = "/api/columns?community=wuwa"
    first = (await client.get(url)).json()
    assert first["total"] == 2
    assert (await client.get(url)).json() == first
    assert archive.await_count == 1
    assert redis.set.call_args.kwargs["ex"] == public_feeds.PUBLIC_CACHE_SECONDS
    for params in ("&topic=update", "&quiet=true", "&offset=30", "&column=wuwa:v4.8"):
        assert (await client.get(url + params)).status_code == 200
    assert len(stored) == 5
    item.hidden = True
    await session.commit()
    assert (await client.get(url)).json()["total"] == 1
    assert (await client.get(url + "&column=missing")).status_code == 404
    reads = redis.get.await_count
    await client.get(url + "&q=前瞻")
    await client.get(url + "&limit=1")
    client.cookies.set("anisignal_session", "live")
    client.cookies.set("anisignal_hidden", "game:youtube")
    await client.get(url)
    assert redis.get.await_count == reads
    assert len(stored) == 6


async def test_blank_event_uses_visible_evidence(client, session):
    hidden = await _item(session, 4, "隐藏标题", hidden=True)
    blank = await _item(session, 3, "  ")
    visible = await _item(session, 2, "有效公告")
    event = Event(title="  ", category="official_announce")
    session.add(event)
    await session.flush()
    for item in (hidden, blank, visible):
        session.add(Evidence(event_id=event.id, raw_content_id=item.id))
    await session.commit()
    assert (await client.get(f"/api/events/{event.id}")).json()["title"] == "有效公告"
    visible.hidden = True
    await session.commit()
    assert (await client.get("/api/events?community=wuwa")).json()["items"][0]["title"] == "未命名事件"


def test_steam_escaped_brackets():
    assert excerpt(r"\[New Resonator\] [b]上线[/b]") == "[New Resonator] 上线"


async def test_game_products_reject_foreign_names(client, session):
    assert not foreign_product("鸣潮 × 战双联名手柄", "wuwa")
    assert not foreign_product("角色手办", "wuwa")
    product = Product(slug="foreign", community="wuwa", name="战双帕弥什福袋")
    session.add(product)
    await session.commit()
    assert not (await client.get("/api/products?community=wuwa")).json()["items"]
    assert (await client.get("/api/products/foreign")).status_code == 404


async def test_calendar_and_columns_normalize_same_day_activities(client, session):
    item = await _item(session, 1, "4.7版本更新公告")
    start = (utcnow() + timedelta(days=1)).replace(hour=1)
    for i, title in enumerate(["瑞幸咖啡 × 原神联动", "瑞幸咖啡·原神 联动上线", "[呜呜企划・整备]限时委托活动",
                               "限时委托活动", "Lollo Campaign: Groundwork Featured Commission Event", "另一个活动"]):
        session.add(ContentSchedule(raw_content_id=item.id, title=title, kind="activity",
                                    start_at=start + timedelta(hours=int(i == 1)), end_at=start + timedelta(days=3)))
    await session.commit()
    expected = {"瑞幸咖啡 × 原神联动", "[呜呜企划・整备]限时委托活动", "另一个活动"}
    assert {e["title"] for e in await calendar_entries(session, "wuwa")} == expected
    assert {e["title"] for e in (await client.get("/api/columns?community=wuwa")).json()["schedules"]} == expected


def test_extract_declared_edition_end_handles_en_cn_and_rejects_launch_dates():
    launch = (utcnow() - timedelta(days=5)).replace(hour=22, minute=0, second=0, microsecond=0)
    expected_end_bj = launch + timedelta(days=42, hours=8)
    expected_utc = expected_end_bj - timedelta(hours=8)
    en_text = (
        f"Please note that Version 3.4 will run for 42 days, ending on "
        f"{expected_end_bj:%Y/%m/%d %H:%M} (UTC+8)."
    )
    assert _extract_declared_end(en_text, "3.4", launch) == expected_utc

    cn_text = f"<p>4.0版本将于{expected_end_bj:%Y年%m月%d日 %H:%M}（UTC+8）结束，请及时领取奖励。</p>"
    assert _extract_declared_end(cn_text, "4.0", launch) == expected_utc

    # 不能把“将于某日上线”误判为结束日期
    launch_only = f"4.0版本将于{expected_end_bj:%Y年%m月%d日}正式上线，敬请期待。"
    assert _extract_declared_end(launch_only, "4.0", launch) is None

    # 仅声明持续天数时从上线时间起算，超出合理范围（如邮件30天外或365天）直接忽略
    assert _extract_declared_end("4.0版本持续35天，活动丰富。", "4.0", launch) == launch + timedelta(days=35)
    assert _extract_declared_end("4.0版本持续10天。", "4.0", launch) is None


async def test_active_edition_uses_declared_end_or_historical_median(client, session):
    now = utcnow().replace(microsecond=0)

    # 1) 绝区零：官方更新公告明文写了结束日期 -> 直接采用真值且 end_estimated=False
    zzz_launch = (now - timedelta(days=6)).replace(hour=22, minute=0, second=0)
    zzz_end_bj = zzz_launch + timedelta(days=42, hours=8)
    zzz_end_utc = zzz_end_bj - timedelta(hours=8)
    await _item(session, 22, 'Version 3.4 "Finality" Special Program', community="zzz", platform="youtube")
    zzz_upd = await _item(session, 6, 'Version 3.4 "Finality" Update Announcement', community="zzz", platform="youtube")
    await _item(session, 5, "Version 3.4 Events", community="zzz", platform="youtube")
    session.add(ContentVersion(
        raw_content_id=zzz_upd.id, version=2, title='Version 3.4 "Finality" Update Announcement',
        text=f"Version 3.4 will run for 42 days, ending on {zzz_end_bj:%Y/%m/%d %H:%M} (UTC+8).",
    ))
    session.add(ContentSchedule(community="zzz", raw_content_id=zzz_upd.id, kind="maintenance",
                                title="Version 3.4 Update", start_at=zzz_launch))

    # 2) 鸣潮：历史已归档主版本真实时长分别为 40 / 43 / 41 天 -> 当前版按中位数 41 天估算（而非前瞻+70天）
    t40 = now - timedelta(days=5)
    t38 = t40 - timedelta(days=40)
    t37 = t38 - timedelta(days=43)
    t36 = t37 - timedelta(days=41)
    for tag, launch_at in [("3.6", t36), ("3.7", t37), ("3.8", t38), ("4.0", t40)]:
        delta = int((now - launch_at).total_seconds() // 86400)
        await _item(session, delta + 16, f"《鸣潮》{tag}版本前瞻", community="wuwa")
        upd = await _item(session, delta, f"《鸣潮》{tag}版本更新公告", community="wuwa")
        await _item(session, max(delta - 1, 0), f"{tag}版本活动一览", community="wuwa")
        session.add(ContentSchedule(raw_content_id=upd.id, kind="maintenance", title=f"{tag}版本更新维护",
                                    start_at=launch_at))

    # 3) 崩铁：无历史归档版本 -> 默认按 42 天估算，且不泄露内部窗口字段
    hsr_launch = now - timedelta(days=4)
    await _item(session, 20, "4.8版本前瞻特别节目", community="hsr", platform="miyoushe")
    hsr_upd = await _item(session, 4, "4.8版本更新说明", community="hsr", platform="miyoushe")
    await _item(session, 3, "4.8版本活动一览", community="hsr", platform="miyoushe")
    session.add(ContentSchedule(community="hsr", raw_content_id=hsr_upd.id, kind="maintenance",
                                title="4.8版本更新维护", start_at=hsr_launch))
    await session.commit()

    zzz_cur = (await client.get("/api/columns?community=zzz")).json()["columns"][0]
    assert zzz_cur["end_at"] == zzz_end_utc.isoformat()
    assert zzz_cur["end_estimated"] is False

    wuwa_cur = (await client.get("/api/columns?community=wuwa")).json()["columns"][0]
    assert wuwa_cur["end_at"] == (t40 + timedelta(days=41)).isoformat()
    assert wuwa_cur["end_estimated"] is True

    hsr_cur = (await client.get("/api/columns?community=hsr")).json()["columns"][0]
    assert hsr_cur["end_at"] == (hsr_launch + timedelta(days=42)).isoformat()
    assert hsr_cur["end_estimated"] is True
    assert "query_end" not in hsr_cur and "end_confirmed_by_launch" not in hsr_cur
