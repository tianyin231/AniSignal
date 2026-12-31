"""自定义网页监控（web_page）端到端测试：通用解析栈、SSRF/304、Admin 目标与 Diff 修订通知、用户定制监控。"""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.collectors.base import CollectorError
from app.collectors.web_page import (
    FetchedPage,
    WebPageCollector,
    public_web_url,
    web_rule_signature,
)
from app.models import ContentVersion, CustomFeed, CustomFeedItem, RawContent, User
from app.services.auth import create_session, hash_password
from app.services.collect import run_collection
from app.services.content_diff import build_version_history
from app.services.custom_feeds import sweep_custom_feeds
from app.services.ingest import reparse_contents
from app.services.revision_notifications import load_official_revision_events
from app.services.web_parser import (
    WebParseError,
    extract_list,
    extract_page,
    normalize_web_config,
)

ARTICLE_HTML = """<!doctype html>
<html>
<head>
  <title>AniSignal Release Notes</title>
  <meta property="og:title" content="AniSignal v2.1 发布说明">
  <meta property="og:site_name" content="AniSignal Docs">
  <meta property="og:image" content="https://example.com/assets/banner.png">
  <meta property="article:published_time" content="2026-11-25T08:00:00Z">
  <link rel="alternate" type="application/rss+xml" title="官方更新 RSS" href="/feed.xml">
</head>
<body>
  <header><nav><a href="/">Home</a><a href="/login">Login</a></nav></header>
  <main>
    <article>
      <h1>AniSignal v2.1 发布说明</h1>
      <p>本次更新正式上线轻量自定义网页监控能力，支持单页变更追踪与列表页新增文章发现。</p>
      <div class="live-counter">当前在线人数：9821</div>
      <section id="pricing">
        <h2>方案与价格</h2>
        <table>
          <tr><th>方案</th><th>价格</th></tr>
          <tr><td>基础版</td><td>免费</td></tr>
          <tr><td>专业版</td><td>$19/月</td></tr>
        </table>
      </section>
      <section id="changelog">
        <h2>更新日志</h2>
        <ul>
          <li>新增 CSS/XPath 选择器裁剪与忽略行去噪</li>
          <li>接入 Trafilatura + Readability + html2text 通用解析栈</li>
        </ul>
      </section>
      <img src="/assets/screenshot.png" alt="preview">
    </article>
  </main>
  <footer>Copyright 2026</footer>
</body>
</html>
"""

ARTICLE_HTML_V2 = ARTICLE_HTML.replace("$19/月", "$29/月").replace(
    "<li>接入 Trafilatura + Readability + html2text 通用解析栈</li>",
    "<li>接入 Trafilatura + Readability + html2text 通用解析栈</li>\n          <li>新增列表页自动发现与全文补读</li>",
)

LIST_HTML = """<!doctype html>
<html>
<head>
  <title>项目公告列表</title>
  <meta property="og:site_name" content="OpenProject">
  <link rel="alternate" type="application/atom+xml" title="Atom Feed" href="/atom.xml">
</head>
<body>
  <nav><a href="/about">关于我们</a><a href="/login">登录</a></nav>
  <main>
    <ul class="posts">
      <li>
        <time datetime="2026-11-25">2026-11-25</time>
        <a href="/blog/v2-release?utm_source=twitter#top">v2.0 正式发布：全面支持插件系统</a>
      </li>
      <li>
        <time datetime="2026-11-20">2026-11-20</time>
        <a href="/blog/roadmap-2027">2027 年度路线图与架构规划</a>
      </li>
      <li>
        <a href="/blog/2026/?label=copilot">copilot</a>
      </li>
      <li>
        <a href="/docs/quickstart">快速开始文档</a>
      </li>
      <li>
        <a href="/assets/guide.pdf">下载 PDF 手册</a>
      </li>
      <li>
        <a href="https://external.other/promo">外部推广链接</a>
      </li>
    </ul>
  </main>
</body>
</html>
"""

SPA_HTML = """<!doctype html>
<html><head><title>App</title></head>
<body><div id="root"></div><noscript>Please enable JavaScript to view this app.</noscript></body>
</html>"""


class _FakeRedis:
    def __init__(self) -> None:
        self.store: dict[str, object] = {}

    async def get(self, key: str):
        return self.store.get(key)

    async def set(self, key: str, value, ex=None, px=None, nx: bool = False):
        if key.startswith("anisignal:politeness:"):
            return True
        if nx and key in self.store:
            return False
        self.store[key] = value
        return True

    async def pttl(self, key: str):
        return 0

    async def delete(self, *keys: str):
        for key in keys:
            self.store.pop(key, None)
        return len(keys)

    async def release_if_match(self, key: str, token: str):
        if self.store.get(key) == token:
            self.store.pop(key, None)


# ---------- 1. 通用网页解析引擎单测 ----------


def test_extract_page_preserves_tables_and_detects_rss():
    page = extract_page(ARTICLE_HTML, "https://example.com/release")
    assert page.title == "AniSignal v2.1 发布说明"
    assert page.site_name == "AniSignal Docs"
    assert page.published_at == datetime(2026, 11, 25, 8, 0, tzinfo=timezone.utc)
    assert "$19/月" in page.text
    assert "新增 CSS/XPath 选择器裁剪与忽略行去噪" in page.text
    assert "https://example.com/assets/banner.png" in page.media
    assert len(page.detected_feeds) == 1
    assert page.detected_feeds[0].url == "https://example.com/feed.xml"
    assert page.detected_feeds[0].feed_type == "rss"
    assert page.spa_warning is False

    # 文档站标题末尾的 ¶ / # 锚点符号自动清理
    docs_page = extract_page("<html><body><h1>Release Notes¶</h1><p>Updated release notes text.</p></body></html>", "https://docs.example.com/rn")
    assert docs_page.title == "Release Notes"


def test_extract_page_css_xpath_exclude_and_ignore_patterns():
    # CSS 选择器 + 排除选择器 + 忽略行规则
    page = extract_page(
        ARTICLE_HTML,
        "https://example.com/release",
        selector="main article",
        exclude_selector=".live-counter, #pricing",
        ignore_patterns=["regex:Trafilatura"],
    )
    assert page.extractor == "selector"
    assert "当前在线人数" not in page.text
    assert "$19/月" not in page.text
    assert "Trafilatura" not in page.text
    assert "新增 CSS/XPath 选择器裁剪与忽略行去噪" in page.text

    # XPath 选择器
    xp_page = extract_page(
        ARTICLE_HTML,
        "https://example.com/release",
        selector="//section[@id='pricing']",
    )
    assert xp_page.extractor == "selector"
    assert "$19/月" in xp_page.text
    assert "更新日志" not in xp_page.text

    # 不匹配的选择器必须显式报错
    with pytest.raises(WebParseError, match="未匹配到选择器"):
        extract_page(ARTICLE_HTML, "https://example.com/release", selector="#nonexistent")


def test_normalize_web_config_rejects_bad_selector_and_regex():
    with pytest.raises(WebParseError):
        normalize_web_config({"selector": "div[[[bad"})
    with pytest.raises(WebParseError):
        normalize_web_config({"link_pattern": "regex:[unclosed"})
    cfg = normalize_web_config({
        "selector": " main ",
        "exclude_selector": ".ads",
        "link_pattern": "/blog/",
        "ignore_patterns": ["在线人数", "regex:\\d+分钟前"],
        "fetch_body": True,
    })
    assert cfg["selector"] == "main"
    assert cfg["ignore_patterns"] == ["在线人数", "regex:\\d+分钟前"]


def test_extract_page_flags_spa_shell():
    page = extract_page(SPA_HTML, "https://spa.example.com/")
    assert page.spa_warning is True


def test_extract_list_cleans_urls_and_filters_by_pattern():
    links, meta = extract_list(LIST_HTML, "https://example.com/news", link_pattern="/blog/")
    assert [link.url for link in links] == [
        "https://example.com/blog/v2-release",
        "https://example.com/blog/roadmap-2027",
    ]
    assert links[0].title == "v2.0 正式发布：全面支持插件系统"
    assert links[0].published_at == datetime(2026, 11, 25, 0, 0, tzinfo=timezone.utc)
    assert len(meta["detected_feeds"]) == 1
    assert meta["detected_feeds"][0].url == "https://example.com/atom.xml"


# ---------- 2. SSRF 防护与条件请求 304 ----------


async def test_public_web_url_blocks_private_addresses():
    with pytest.raises(CollectorError, match="私有网络") as exc_info:
        await public_web_url("http://127.0.0.1:8080/secret")
    assert getattr(exc_info.value, "stop_fallback", False) is True
    with pytest.raises(CollectorError, match="私有网络"):
        await public_web_url("http://169.254.169.254/latest/meta-data/")
    with pytest.raises(CollectorError, match="公开 HTTP"):
        await public_web_url("file:///etc/passwd")


async def test_collector_handles_304_and_invalidates_cache_on_rule_change(monkeypatch):
    calls: list[tuple[str | None, str | None]] = []

    async def fake_fetch(url, *, proxy_url=None, etag=None, last_modified=None, timeout=None):
        calls.append((etag, last_modified))
        if etag == '"v1-etag"':
            return FetchedPage(url=url, status_code=304, body=b"", content_type="", etag=etag, not_modified=True)
        return FetchedPage(
            url=url, status_code=200, body=ARTICLE_HTML.encode(), content_type="text/html; charset=utf-8",
            etag='"v1-etag"', last_modified="Wed, 25 Nov 2026 08:00:00 GMT",
        )

    monkeypatch.setattr("app.collectors.web_page.fetch_webpage_bytes", fake_fetch)

    collector = WebPageCollector()
    collector.source_config = {"name": "发布页", "is_official": True, "web": {"selector": "#pricing"}}
    res1 = await collector.fetch("page_watch", "https://example.com/release", 20)
    assert len(res1.items) == 1
    assert collector.last_http_cache is not None
    assert collector.last_http_cache["etag"] == '"v1-etag"'

    # 同一规则带 ETag → 命中 304 短路
    collector2 = WebPageCollector()
    collector2.source_config = {
        "name": "发布页", "is_official": True,
        "web": {"selector": "#pricing"},
        "_http_cache": collector.last_http_cache,
    }
    res2 = await collector2.fetch("page_watch", "https://example.com/release", 20)
    assert collector2.not_modified is True
    assert res2.items == []
    assert calls[-1][0] == '"v1-etag"'

    # 修改选择器后 rule_sig 变化 → 不带旧 ETag，重新完整解析
    collector3 = WebPageCollector()
    collector3.source_config = {
        "name": "发布页", "is_official": True,
        "web": {"selector": "#changelog"},
        "_http_cache": collector.last_http_cache,
    }
    res3 = await collector3.fetch("page_watch", "https://example.com/release", 20)
    assert collector3.not_modified is False
    assert len(res3.items) == 1
    assert calls[-1][0] is None
    assert web_rule_signature({"selector": "#pricing"}) != web_rule_signature({"selector": "#changelog"})
    assert web_rule_signature({"link_pattern": "a|b", "ignore_patterns": ["c"]}) != web_rule_signature(
        {"link_pattern": "a", "ignore_patterns": ["b|c"]})


# ---------- 3. Admin 目标采集、Diff 修订通知、列表补读与预览 ----------


async def test_admin_page_watch_e2e_diff_and_revision_notification(client, session_factory, admin_headers, monkeypatch):
    monkeypatch.setattr("app.collectors.web_page.public_web_url", AsyncMock(side_effect=lambda u: u))
    monkeypatch.setattr("app.services.collect.SessionLocal", session_factory)

    # 非法选择器被 Pydantic 422 拦截
    bad = await client.post(
        "/api/admin/collect-targets",
        headers=admin_headers,
        json={
            "platform": "web_page",
            "target_type": "page_watch",
            "target_value": "https://example.com/release",
            "community": "wuwa",
            "web_config": {"selector": "div[[[invalid"},
        },
    )
    assert bad.status_code == 422

    # 创建单页官方监控目标
    created = await client.post(
        "/api/admin/collect-targets",
        headers=admin_headers,
        json={
            "platform": "web_page",
            "target_type": "page_watch",
            "target_value": "https://example.com/release",
            "display_name": "官方发布说明",
            "community": "wuwa",
            "is_official": True,
            "web_config": {"exclude_selector": ".live-counter"},
        },
    )
    assert created.status_code == 201
    target_id = created.json()["id"]
    assert created.json()["web_config"] == {"exclude_selector": ".live-counter"}

    html_state = {"body": ARTICLE_HTML, "etag": '"etag-1"'}

    async def fake_fetch(url, *, proxy_url=None, etag=None, last_modified=None, timeout=None):
        if etag == html_state["etag"]:
            return FetchedPage(url=url, status_code=304, body=b"", content_type="", etag=etag, not_modified=True)
        return FetchedPage(
            url=url, status_code=200, body=html_state["body"].encode("utf-8"),
            content_type="text/html; charset=utf-8", etag=html_state["etag"],
        )

    monkeypatch.setattr("app.collectors.web_page.fetch_webpage_bytes", fake_fetch)

    # 首次采集：入库 v1
    fake_redis = _FakeRedis()
    r1 = await run_collection(fake_redis, target_id)
    assert r1["status"] == "success"
    assert r1["items_new"] == 1

    # 第二次采集：ETag 命中 304，不生成新版本
    r2 = await run_collection(fake_redis, target_id)
    assert r2["status"] == "success"
    assert r2["items_found"] == 0

    # 页面实质变更（价格 $19→$29，新增日志条目）
    html_state["body"] = ARTICLE_HTML_V2
    html_state["etag"] = '"etag-2"'
    r3 = await run_collection(fake_redis, target_id)
    assert r3["status"] == "success"

    async with session_factory() as s:
        raw = await s.scalar(select(RawContent).where(RawContent.platform == "web_page"))
        assert raw is not None
        versions = list(
            await s.scalars(
                select(ContentVersion)
                .where(ContentVersion.raw_content_id == raw.id)
                .order_by(ContentVersion.version.asc())
            )
        )
        assert len(versions) == 2
        history = build_version_history(raw.id, versions, platform="web_page")
        assert history["revision_count"] == 1
        assert history["has_source_revision"] is True
        assert history["diff"] is not None

        # 自动接入官方修订通知管线（邮件 / Webhook / Bot / RSS）
        rev_events, _ = await load_official_revision_events(s, communities=["wuwa"])
        assert len(rev_events) == 1
        assert rev_events[0]["content_id"] == raw.id
        assert rev_events[0]["platform"] == "web_page"
        assert any("$29/月" in line or "列表页自动发现" in line for line in rev_events[0]["change_lines"])

        # reparse_contents 可无损重算
        reparse = await reparse_contents(s, "web_page")
        assert reparse["failed"] == 0
        assert reparse["checked"] == 1
        assert reparse["updated"] == 0  # 原始 JSON 是首版，重算不能把 $29/月 改回 $19/月。


async def test_admin_list_watch_and_preview(client, session_factory, admin_headers, monkeypatch):
    monkeypatch.setattr("app.collectors.web_page.public_web_url", AsyncMock(side_effect=lambda u: u))
    monkeypatch.setattr("app.services.collect.SessionLocal", session_factory)

    fetched_urls: list[str] = []

    async def fake_fetch(url, *, proxy_url=None, etag=None, last_modified=None, timeout=None):
        fetched_urls.append(url)
        if url == "https://example.com/news":
            return FetchedPage(url=url, status_code=200, body=LIST_HTML.encode("utf-8"), content_type="text/html")
        body = f"<html><head><title>Detail {url}</title></head><body><main><p>这是文章 {url} 的完整正文内容，包含详细技术说明与版本亮点。</p></main></body></html>"
        return FetchedPage(url=url, status_code=200, body=body.encode("utf-8"), content_type="text/html")

    monkeypatch.setattr("app.collectors.web_page.fetch_webpage_bytes", fake_fetch)

    # 预览端点
    prev = await client.post(
        "/api/admin/web-page/preview",
        headers=admin_headers,
        json={
            "url": "https://example.com/news",
            "mode": "list_watch",
            "web_config": {"link_pattern": "/blog/"},
        },
    )
    assert prev.status_code == 200
    pdata = prev.json()
    assert len(pdata["items"]) == 2
    assert pdata["detected_feeds"][0]["url"] == "https://example.com/atom.xml"

    # 创建 list_watch 目标并采集
    created = await client.post(
        "/api/admin/collect-targets",
        headers=admin_headers,
        json={
            "platform": "web_page",
            "target_type": "list_watch",
            "target_value": "https://example.com/news",
            "display_name": "官方博客列表",
            "community": "wuwa",
            "web_config": {"link_pattern": "/blog/", "fetch_body": True},
        },
    )
    assert created.status_code == 201
    target_id = created.json()["id"]

    fetched_urls.clear()
    fake_redis = _FakeRedis()
    res = await run_collection(fake_redis, target_id)
    assert res["status"] == "success"
    assert res["items_new"] == 2
    # 1 次列表页 + 2 次新文章全文补读
    assert len(fetched_urls) == 3

    # 再次采集：已有文章不再重复抓取正文
    fetched_urls.clear()
    res2 = await run_collection(fake_redis, target_id)
    assert res2["status"] == "success"
    assert res2["items_new"] == 0
    assert fetched_urls == ["https://example.com/news"]
    async with session_factory() as reader:
        versions = list(await reader.scalars(select(ContentVersion)))
        assert len(versions) == 2
        assert all("完整正文" in v.text for v in versions)
        article_id = versions[0].raw_content_id
        original = (await reader.get(RawContent, article_id)).content_hash

    edited = await client.patch(f"/api/admin/contents/{article_id}", headers=admin_headers,
                                json={"text": "编辑更正的正文", "base_version": 1})
    assert edited.status_code == 200
    await run_collection(fake_redis, target_id)
    async with session_factory() as reader:
        article = await reader.get(RawContent, article_id)
        assert article.content_hash == original
        latest = await reader.get(ContentVersion, article.latest_version_id)
        assert latest.version == 2 and latest.text == "编辑更正的正文"


# ---------- 4. 用户定制监控（共享单次抓页 + 独立选择器 + Diff 变更与首抓免推） ----------


async def _login_user(session, client, email: str) -> User:
    user = User(
        email=email,
        password_hash=hash_password("Pass1234!"),
        display_name=email.split("@")[0],
        is_verified=True,
        notification_enabled=True,
    )
    session.add(user)
    await session.commit()
    token = await create_session(session, user)
    client.cookies.set("anisignal_session", token)
    return user


async def test_custom_page_watch_shared_fetch_isolated_selectors_and_diff_push(
    client, session, monkeypatch
):
    monkeypatch.setattr("app.collectors.web_page.public_web_url", AsyncMock(side_effect=lambda u: u))
    pushed_feeds: list[tuple[int, int]] = []

    async def fake_push(s, feed, new_count):
        pushed_feeds.append((feed.id, new_count))
        return True

    monkeypatch.setattr("app.services.custom_feeds.push_custom_feed_digest", fake_push)

    # 用户 A 监控 #pricing，用户 B 监控同一 URL 的 #changelog
    user_a = await _login_user(session, client, "alice@example.com")
    resp_a = await client.post(
        "/api/account/custom-feeds",
        json={
            "name": "价格页监控",
            "kind": "page_watch",
            "platform": "web_page",
            "target_value": "https://example.com/release",
            "interval_minutes": 60,
            "push_enabled": True,
            "is_public": True,
            "filters": {"selector": "#pricing"},
        },
    )
    assert resp_a.status_code == 201
    feed_a_id = resp_a.json()["id"]

    # 账号预览端点：非法协议拦截
    bad_scheme = await client.post(
        "/api/account/web-page/preview",
        json={"url": "ftp://example.com/x", "mode": "page_watch"},
    )
    assert bad_scheme.status_code == 400

    user_b = await _login_user(session, client, "bob@example.com")
    resp_b = await client.post(
        "/api/account/custom-feeds",
        json={
            "name": "更新日志监控",
            "kind": "page_watch",
            "platform": "web_page",
            "target_value": "https://example.com/release",
            "interval_minutes": 60,
            "push_enabled": True,
            "is_public": True,
            "filters": {"selector": "#changelog"},
        },
    )
    assert resp_b.status_code == 201
    feed_b_id = resp_b.json()["id"]
    assert user_a.id != user_b.id

    fetch_count = 0
    current_html = {"body": ARTICLE_HTML}

    async def fake_fetch(url, *, proxy_url=None, etag=None, last_modified=None, timeout=None):
        nonlocal fetch_count
        fetch_count += 1
        return FetchedPage(url=url, status_code=200, body=current_html["body"].encode("utf-8"), content_type="text/html")

    monkeypatch.setattr("app.services.custom_feeds.fetch_webpage_bytes", fake_fetch)

    # 第 1 轮：共享源只抓 1 次 HTTP，两人各建初始快照，均不发首次骚扰推送
    fake_redis = _FakeRedis()
    s1 = await sweep_custom_feeds(session, fake_redis)
    assert fetch_count == 1
    assert s1["new_items"] == 2
    assert pushed_feeds == []

    # 复位调度时间模拟下轮轮询
    for feed_id in (feed_a_id, feed_b_id):
        feed = await session.get(CustomFeed, feed_id)
        feed.next_run_at = None
        if feed.source_id:
            from app.models import CustomFeedSource

            src = await session.get(CustomFeedSource, feed.source_id)
            src.next_run_at = None
    await session.commit()

    # 第 2 轮：页面未变 → 0 新条目、0 推送
    s2 = await sweep_custom_feeds(session, fake_redis)
    assert fetch_count == 2
    assert s2["new_items"] == 0
    assert pushed_feeds == []

    # 第 3 轮：仅修改 #pricing 价格（#changelog 保持不变）
    current_html["body"] = ARTICLE_HTML.replace("$19/月", "$29/月")
    for feed_id in (feed_a_id, feed_b_id):
        feed = await session.get(CustomFeed, feed_id)
        feed.next_run_at = None
        if feed.source_id:
            from app.models import CustomFeedSource

            src = await session.get(CustomFeedSource, feed.source_id)
            src.next_run_at = None
    await session.commit()

    s3 = await sweep_custom_feeds(session, fake_redis)
    assert fetch_count == 3
    assert s3["new_items"] == 1
    assert pushed_feeds == [(feed_a_id, 1)]

    # 详情页 API 返回 Diff 变更标签与变更摘录行
    detail_a = await client.get(f"/api/custom/feeds/{feed_a_id}")
    assert detail_a.status_code == 200
    items_a = detail_a.json()["items"]
    assert len(items_a) == 2
    latest_a = items_a[0]
    assert latest_a["title"].startswith("[页面变更")
    assert latest_a["change_label"]
    assert any("$29/月" in line for line in latest_a["change_lines"])

    # 用户 B 的 #changelog 没有变化，仍只有初始快照 1 条
    items_b = list(
        await session.scalars(select(CustomFeedItem).where(CustomFeedItem.feed_id == feed_b_id))
    )
    assert len(items_b) == 1


async def _watch_fixture(client, session, monkeypatch, *, selectors):
    from app.models import CustomFeedSource

    monkeypatch.setattr("app.collectors.web_page.public_web_url", AsyncMock(side_effect=lambda u: u))
    ids = []
    for index, filters in enumerate(selectors):
        await _login_user(session, client, f"reader{index}@example.com")
        result = await client.post("/api/account/custom-feeds", json={
            "name": f"价格页{index}", "kind": "page_watch", "platform": "web_page",
            "target_value": "https://example.com/pricing", "interval_minutes": 60,
            "push_enabled": True, "is_public": True, "filters": filters,
        })
        assert result.status_code == 201, result.text
        ids.append(result.json()["id"])

    requests, pushed = [], []
    redis = _FakeRedis()

    async def fake_push(_session, feed, count):
        pushed.append((feed.id, count))
        return True

    monkeypatch.setattr("app.services.custom_feeds.push_custom_feed_digest", fake_push)

    async def run(html, tag=None):
        async def fetch(url, *, etag=None, **kwargs):
            requests.append(etag)
            cached = bool(etag and etag == tag)
            return FetchedPage(url, 304 if cached else 200, b"" if cached else html.encode(),
                               "text/html", etag=tag, not_modified=cached)

        monkeypatch.setattr("app.services.custom_feeds.fetch_webpage_bytes", fetch)
        for feed_id in ids:
            feed = await session.get(CustomFeed, feed_id)
            feed.next_run_at = None
            source = await session.get(CustomFeedSource, feed.source_id)
            source.next_run_at = None
        await session.commit()
        return await sweep_custom_feeds(session, redis)

    return ids, run, requests, pushed


async def test_shared_page_alerts_compare_the_whole_page_per_reader(client, session, monkeypatch):
    from app.models import CustomSourceItem
    from sqlalchemy import delete

    (a, b), run, requests, pushed = await _watch_fixture(client, session, monkeypatch, selectors=[
        {"selector": "#pricing", "alert_when": "appears", "alert_terms": [" $29/月 ", "PRO"]},
        {"selector": "#pricing", "alert_when": "disappears", "alert_terms": ["$19/月"]},
    ])
    changed = ARTICLE_HTML.replace("$19/月", "$29/月")
    assert (await run(ARTICLE_HTML, "1"))["new_items"] == 2
    assert not pushed
    assert (await run(changed, "2"))["new_items"] == 2
    assert sorted(pushed) == [(a, 1), (b, 1)]
    assert not (await run(changed, "2"))["new_items"]
    assert requests == [None, "1", "2"]
    assert (await run(changed.replace("$29/月", "$29/月，含税"), "3"))["new_items"] == 2
    assert len(pushed) == 2
    # 清理短期共享缓存后，个人历史仍带变更摘录。公开详情从不返回个人条件。
    await session.execute(delete(CustomSourceItem))
    await session.commit()
    mine = (await client.get(f"/api/custom/feeds/{b}")).json()["items"]
    assert [row["notify_eligible"] for row in mine] == [False, True, False]
    assert mine[1]["matched_terms"] == ["$19/月"] and mine[1]["alert_when"] == "disappears"
    assert mine[1]["change_lines"] and not mine[0]["matched_terms"]
    others = (await client.get(f"/api/custom/feeds/{a}")).json()["items"]
    assert others[1]["change_lines"] and "matched_terms" not in others[1]
    hits = (await client.get(f"/api/custom/feeds/{b}?alerts_only=true")).json()
    assert hits["total"] == 1 and hits["items"][0]["id"] == mine[1]["id"]
    assert (await client.get(f"/api/custom/feeds/{a}?alerts_only=true")).status_code == 404
    await run(changed, "3")
    assert requests[-1] is None and len(pushed) == 2


async def test_web_rule_error_and_recovery_are_private_to_each_feed(client, session, monkeypatch):
    (a, b), run, _, _ = await _watch_fixture(client, session, monkeypatch, selectors=[
        {"selector": "#pricing"}, {"selector": "#changelog"},
    ])
    broken = ARTICLE_HTML.replace('id="changelog"', 'id="older"')
    result = await run(broken)
    assert result["new_items"] == 1
    assert (await session.get(CustomFeed, a)).last_collected_at
    mine = (await client.get("/api/account/custom-feeds")).json()[0]
    assert mine["id"] == b and mine["last_error"] and not mine["last_collected_at"]
    assert "#changelog" not in mine["last_error"]
    await run(ARTICLE_HTML)
    mine = (await client.get("/api/account/custom-feeds")).json()[0]
    assert not mine["last_error"] and mine["last_collected_at"]


async def test_invalid_page_must_not_seed_conditional_request(client, session, monkeypatch):
    _, run, requests, _ = await _watch_fixture(client, session, monkeypatch, selectors=[{"selector": "#pricing"}])
    broken = ARTICLE_HTML.replace('id="pricing"', 'id="older"')
    assert (await run(broken, "bad"))["failed"] == 1
    assert (await run(broken, "bad"))["failed"] == 1
    assert requests == [None, None]


async def test_preview_page_checks_full_extraction_without_recording(client, session, monkeypatch):
    await _login_user(session, client, "preview@example.com")
    url = "https://example.com/pricing"
    html = ARTICLE_HTML.replace("$19/月", ("something " * 130) + "EarLy Bird")
    fetch = AsyncMock(return_value=FetchedPage(url, 200, html.encode(), "text/html"))
    monkeypatch.setattr("app.collectors.web_page.fetch_webpage_bytes", fetch)
    filters = {"alert_when": "appears", "alert_terms": ["Early bird", "Other"]}
    preview = await client.post("/api/account/web-page/preview", json={
        "url": url, "web_config": {"selector": "#pricing"}, **filters,
    })
    assert preview.status_code == 200 and preview.json()["matched_terms"] == ["Early bird"]
    assert "EarLy Bird" not in preview.json()["text_preview"]
    for mode, values in [
        ("list_watch", filters), ("page_watch", {"alert_when": "oops", "alert_terms": ["xxx"]}),
        ("page_watch", {"alert_when": "appears", "alert_terms": []}),
        ("page_watch", {"alert_terms": ["no direction"]}),
        ("page_watch", {"alert_when": "appears", "alert_terms": [" "] * 11}),
    ]:
        invalid = await client.post("/api/account/web-page/preview", json={"url": url, "mode": mode, **values})
        assert invalid.status_code == 400
    assert fetch.await_count == 1 and await session.scalar(select(CustomFeed.id)) is None


async def test_changed_rule_retries_parse_errors_but_keeps_network_backoff(client, session, monkeypatch):
    from app.clock import utcnow
    from app.models import CustomFeedSource
    from datetime import timedelta

    (item,), run, _, _ = await _watch_fixture(client, session, monkeypatch, selectors=[{"selector": "#missing"}])
    assert (await run(ARTICLE_HTML))["failed"] == 1
    source = await session.scalar(select(CustomFeedSource))
    assert source.next_run_at and source.last_error
    path = f"/api/account/custom-feeds/{item}"
    response = await client.patch(path, json={"filters": {"selector": "#pricing"}})
    assert response.status_code == 200
    await session.refresh(source)
    assert source.next_run_at is None
    assert (await run(ARTICLE_HTML))["new_items"] == 1
    source.last_error = "network failure"
    source.next_run_at = utcnow() + timedelta(hours=1)
    await session.commit()
    assert (await client.patch(path, json={"filters": {"selector": "#changelog"}})).status_code == 200
    await session.refresh(source)
    assert source.next_run_at > utcnow()


async def test_page_cursor_advances_only_with_feed_items(client, session, monkeypatch):
    from app.services import intent_filter

    (item,), run, _, pushed = await _watch_fixture(client, session, monkeypatch, selectors=[
        {"selector": "#pricing", "intent_prompt": "只看价格和订阅套餐"},
    ])

    async def allow(*args):
        return args[-1]

    async def interrupted(db, feed, candidates):
        await db.commit()  # AI 用量独立提交。
        raise RuntimeError("interrupted after usage")

    monkeypatch.setattr(intent_filter, "evaluate_custom_feed_intent", allow)
    await run(ARTICLE_HTML)
    feed = await session.get(CustomFeed, item)
    cursor = feed.page_cursor
    monkeypatch.setattr(intent_filter, "evaluate_custom_feed_intent", interrupted)
    changed = ARTICLE_HTML.replace("$19/月", "$29/月")
    await run(changed)
    await session.refresh(feed)
    assert cursor == feed.page_cursor and not pushed
    monkeypatch.setattr(intent_filter, "evaluate_custom_feed_intent", allow)
    assert (await run(changed))["new_items"] == 1
    assert pushed == [(item, 1)]


async def test_page_notifications_send_only_current_hits_and_keep_manual_history(client, session, monkeypatch):
    from datetime import timedelta
    from app.clock import utcnow
    from app.models import BotTarget, NotificationDelivery
    from app.services import bot_custom, custom_feeds

    digest = custom_feeds.push_custom_feed_digest
    (item,), run, _, pushed = await _watch_fixture(client, session, monkeypatch, selectors=[
        {"selector": "#pricing", "alert_when": "appears", "alert_terms": ["$29/月"]},
    ])
    states = ["$19/月", "$29/月", "$19/月", "$29/月", "$39/月"]
    for i, value in enumerate(states):
        assert (await run(ARTICLE_HTML.replace("$19/月", value), str(i)))["new_items"] == 1
    assert pushed == [(item, 1), (item, 1)]
    target = BotTarget(client_id="legacy", name="监控推送", umo="test", config={"custom_feed_ids": [item]})
    args = (session, target, [], utcnow() - timedelta(days=1), utcnow() + timedelta(minutes=1))
    assert len(await bot_custom.candidates(*args, alerts_only=True)) == 2
    assert len(await bot_custom.candidates(*args)) == 5
    send = AsyncMock(return_value={"status": "sent"})
    monkeypatch.setattr("app.services.notifications.send_admin_email", send)
    feed = await session.get(CustomFeed, item)
    assert await digest(session, feed, 1)
    notice = await session.scalar(select(NotificationDelivery))
    newest = await session.scalar(select(CustomFeedItem.id).where(CustomFeedItem.notify_eligible.is_(True))
                                  .order_by(CustomFeedItem.id.desc()).limit(1))
    assert notice.content_ids == [newest]
    assert "$29/月" in notice.body and "$39/月" not in notice.body
    assert not await digest(session, feed, 1)
    send.assert_awaited_once()


async def test_admin_web_cache_needs_successful_ingest_and_live_baseline(session, session_factory, monkeypatch):
    from app.models import CollectTarget
    from app.services.ingest import PARSERS

    target = CollectTarget(platform="web_page", target_type="page_watch", target_value="https://example.org/pricing")
    session.add(target)
    await session.commit()
    redis = _FakeRedis()
    monkeypatch.setattr("app.services.collect.SessionLocal", session_factory)
    etags = []

    async def fetch(url, *, etag=None, **kwargs):
        etags.append(etag)
        return FetchedPage(url, 304 if etag else 200, b"" if etag else ARTICLE_HTML.encode(),
                           "text/html", etag="unchanged", not_modified=bool(etag))

    monkeypatch.setattr("app.collectors.web_page.fetch_webpage_bytes", fetch)
    with monkeypatch.context() as patch:
        patch.setitem(PARSERS, "web_page_watch", (lambda raw: {}["missing"], "1"))
        assert (await run_collection(redis, target.id))["status"] == "failed"
    assert (await run_collection(redis, target.id))["items_new"] == 1
    assert (await run_collection(redis, target.id))["items_found"] == 0
    raw = await session.scalar(select(RawContent).where(RawContent.platform == "web_page"))
    await session.delete(raw)
    await session.commit()
    assert (await run_collection(redis, target.id))["items_new"] == 1
    assert etags == [None, None, "unchanged", None]


async def test_delayed_reader_catches_both_transitions_on_unchanged_shared_webpage(client, session, monkeypatch):
    from sqlalchemy import delete
    from app.models import CustomSourceItem

    (fast, slow), run, _, pushed = await _watch_fixture(client, session, monkeypatch, selectors=[
        {"selector": "#pricing"}, {"selector": "#pricing", "alert_when": "appears", "alert_terms": ["$29/月"]},
    ])
    await run(ARTICLE_HTML, "first")
    slow_feed = await session.get(CustomFeed, slow)
    slow_feed.enabled = False
    await session.commit()
    await run(ARTICLE_HTML.replace("$19/月", "$29/月"), "second")
    await run(ARTICLE_HTML, "third")
    assert pushed == [(fast, 1), (fast, 1)]
    slow_feed.enabled = True
    await session.commit()
    counts = await run(ARTICLE_HTML, "third")
    assert counts["new_items"] == 2 and pushed[-1] == (slow, 1)
    assert (await session.get(CustomFeed, fast)).page_cursor == slow_feed.page_cursor
    assert not (await run(ARTICLE_HTML, "third"))["new_items"]
    # 另一位新读者使用相同提取规则，首轮只保存当前记录，不补推别人的早期变化。
    await session.execute(delete(CustomFeedItem).where(CustomFeedItem.feed_id == slow))
    slow_feed.page_cursor = slow_feed.last_collected_at = None
    await session.commit()
    assert (await run(ARTICLE_HTML, "third"))["new_items"] == 1
    mine = await session.scalar(select(CustomFeedItem).where(CustomFeedItem.feed_id == slow))
    assert not mine.notify_eligible and mine.change_detail["change_label"] == "初始快照"
    assert slow_feed.page_cursor == (await session.scalar(
        select(CustomSourceItem.external_id).order_by(CustomSourceItem.id.desc()).limit(1)))


async def test_private_filter_failure_does_not_block_other_readers(client, session, monkeypatch):
    from app.models import CustomFeedSource
    from app.services import intent_filter

    (bad, good), run, _, pushed = await _watch_fixture(client, session, monkeypatch, selectors=[
        {"selector": "#pricing", "intent_prompt": "只看订阅价格变化"}, {"selector": "#pricing"},
    ])

    async def broken(db, feed, candidates):
        raise RuntimeError("private processing detail")

    monkeypatch.setattr(intent_filter, "evaluate_custom_feed_intent", broken)
    counts = await run(ARTICLE_HTML)
    assert counts["new_items"] == 1 and counts["feeds"] == 1 and not pushed
    source = await session.scalar(select(CustomFeedSource))
    assert not source.last_error and not source.consecutive_failures
    assert (await session.get(CustomFeed, good)).page_cursor
    affected = await session.get(CustomFeed, bad)
    assert not affected.page_cursor and affected.rule_error and "private" not in affected.rule_error

    async def allow(db, feed, candidates):
        return candidates

    monkeypatch.setattr(intent_filter, "evaluate_custom_feed_intent", allow)
    assert (await run(ARTICLE_HTML))["new_items"] == 1
    await session.refresh(affected)
    assert not affected.rule_error and affected.page_cursor and not pushed


async def test_edit_during_intent_check_keeps_new_rule_and_drops_stale_delivery(
    client, session, session_factory, monkeypatch,
):
    from app.services import intent_filter

    (changed, good), run, _, pushed = await _watch_fixture(client, session, monkeypatch, selectors=[
        {"selector": "#pricing", "intent_prompt": "只看订阅价格变化"}, {"selector": "#pricing"},
    ])
    replacement = {"selector": "#pricing", "alert_when": "appears", "alert_terms": ["报名"]}

    async def edit_during_evaluation(db, feed, candidates):
        await db.commit()
        async with session_factory() as editor:
            updated = await editor.get(CustomFeed, feed.id)
            updated.filters = replacement
            updated.enabled = False
            updated.next_run_at = None
            await editor.commit()
        # 模拟慢请求完成后写入编译缓存、单独提交用量。
        feed.filters = {**feed.filters, "_compiled_prompt": "旧提示"}
        await db.commit()
        return candidates

    monkeypatch.setattr(intent_filter, "evaluate_custom_feed_intent", edit_during_evaluation)
    counts = await run(ARTICLE_HTML)
    async with session_factory() as reader:
        paused = await reader.get(CustomFeed, changed)
        assert not paused.enabled and paused.filters == replacement
        assert paused.page_cursor is None and paused.next_run_at is None
        assert not await reader.scalar(select(CustomFeedItem).where(CustomFeedItem.feed_id == changed))
        assert (await reader.get(CustomFeed, good)).page_cursor
    assert counts["new_items"] == 1 and counts["feeds"] == 1 and not pushed


async def test_shared_list_reuses_enriched_body_and_accepts_corrected_headline(session, monkeypatch):
    from app.models import CustomFeedSource, CustomSourceItem
    from app.services.custom_feeds import fetch_custom_items

    source = CustomFeedSource(platform="web_page", kind="list_watch", target_value="https://example.com/news")
    session.add(source)
    await session.commit()
    feed = CustomFeed(filters={"link_pattern": "/blog/"})
    redis = _FakeRedis()
    html = LIST_HTML
    details = []

    async def fetch(url, **kwargs):
        if url == source.target_value:
            return FetchedPage(url, 200, html.encode(), "text/html")
        details.append(url)
        return FetchedPage(url, 200, ARTICLE_HTML.encode(), "text/html")

    monkeypatch.setattr("app.services.custom_feeds.fetch_webpage_bytes", fetch)
    monkeypatch.setattr("app.collectors.web_page.fetch_webpage_bytes", fetch)
    first = await fetch_custom_items(source, redis, session, feeds=[feed])
    assert len(first) == 2 and all(n.extra["body_extracted"] and n.text for n in first)
    for n in first:
        session.add(CustomSourceItem(source_id=source.id, external_id=n.external_id, normalized=n.model_dump(mode="json")))
    await session.commit()
    html = html.replace("v2.0 正式发布", "v2.1 正式发布")
    second = await fetch_custom_items(source, redis, session, feeds=[feed])
    assert len(details) == 2
    assert any("v2.1" in n.title for n in second)
    assert [(n.text, n.media, n.extra["body_extracted"]) for n in second] == [
        (n.text, n.media, True) for n in first
    ]


@pytest.mark.parametrize("original_selector", ["#pricing", "#not-on-page"])
async def test_rule_edited_during_fetch_is_not_treated_as_parse_failure(
    client, session, session_factory, monkeypatch, original_selector,
):
    from app.models import CustomFeedSource

    (feed_id,), run, _, pushed = await _watch_fixture(
        client, session, monkeypatch, selectors=[{"selector": original_selector}],
    )

    async def change_rule(url, **kwargs):
        async with session_factory() as editor:
            feed = await editor.get(CustomFeed, feed_id)
            feed.filters = {"selector": "main article"}
            feed.next_run_at = None
            await editor.commit()
        return FetchedPage(url, 200, ARTICLE_HTML.encode(), "text/html")

    monkeypatch.setattr("app.services.custom_feeds.fetch_webpage_bytes", change_rule)
    stats = await sweep_custom_feeds(session, _FakeRedis())
    async with session_factory() as reader:
        current = await reader.get(CustomFeed, feed_id)
        source = await reader.get(CustomFeedSource, current.source_id)
        assert not current.rule_error and not source.last_error
        assert current.next_run_at is None and source.next_run_at is None
        assert current.page_cursor is None and not stats["failed"]
    assert (await run(ARTICLE_HTML))["new_items"] == 1 and not pushed


@pytest.mark.parametrize(
    "bad_pattern",
    [
        "regex:(a+)+$",
        "regex:(a*)*$",
        "regex:(a|aa)+$",
        "regex:([a-z]+){2,}$",
        "regex:(?=a+)a+",
        r"regex:(a+)\1",
        "regex:a{200}",
        "regex:.*.*.*.*x",
    ],
)
def test_validate_pattern_rejects_redos_regex(bad_pattern):
    """V2 回归：拦截嵌套量词、重复分支、前后断言、反向引用和过多无界量词。"""
    with pytest.raises(WebParseError):
        normalize_web_config({"ignore_patterns": [bad_pattern]})
    with pytest.raises(WebParseError):
        normalize_web_config({"link_pattern": bad_pattern})


def test_normalize_text_ignores_legacy_redos_and_bounds_long_lines():
    """V2 回归：历史已存危险正则不执行；超长单行在合理时间内完成。"""
    import time
    from app.services.web_parser import normalize_text

    cfg = normalize_web_config({"link_pattern": r"regex:/news/(2025|2026)/\d+"})
    assert cfg["link_pattern"].startswith("regex:")

    t0 = time.perf_counter()
    out = normalize_text("a" * 30000 + "!\n保留行", ignore_patterns=["regex:(a+)+$", r"regex:^skip.*line$"])
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.5
    assert "保留行" in out


async def test_pinned_http_client_blocks_dns_rebinding_and_pins_public_ip(monkeypatch):
    """V3 回归：第一次解析公网通过、建连时重绑定到 127.0.0.1 必须被连接层拦截；公网 IP 则直连该 IP。"""
    import socket
    import httpx
    from app.services import urls as urls_mod

    # 场景 1：模拟 1u.ms 重绑定——第 1 次公网、第 2 次 127.0.0.1
    responses = iter([
        [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 80))],
        [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80))],
    ])
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: next(responses))

    await urls_mod.resolve_public_http_url("http://rebind.example/test")

    dialed: list[tuple[str, int]] = []

    class _FakeInner:
        async def connect_tcp(self, host, port, **_kw):
            dialed.append((host, port))
            raise RuntimeError("connected")

        async def sleep(self, seconds: float):
            pass

    client = urls_mod.pin_http_client(httpx.AsyncClient(follow_redirects=False))
    backend = client._transport._pool._network_backend
    backend._inner = _FakeInner()

    with pytest.raises(urls_mod.EgressBlockedError) as exc_info:
        await backend.connect_tcp("rebind.example", 80)
    assert exc_info.value.stop_fallback is True
    assert "私有网络" in str(exc_info.value)
    assert dialed == []

    # 场景 2：公网域名解析出 93.184.216.34，底层必须直接拨该 IP 字面量而非原始域名
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
    )
    with pytest.raises(RuntimeError, match="connected"):
        await backend.connect_tcp("public.example", 443)
    assert dialed == [("93.184.216.34", 443)]
    await client.aclose()
