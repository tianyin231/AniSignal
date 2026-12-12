"""专栏从既有的公开正文建立索引，不能把修订号当成游戏版本。"""

from datetime import timedelta

import pytest
from sqlalchemy import create_engine, text

from app.clock import utcnow
from app.models import ContentSchedule, ContentVersion, Event, Evidence, RawContent, RedeemCode, Source
from app.release_tags import backfill_release_tags, highlight_kind, release_name, release_tag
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
