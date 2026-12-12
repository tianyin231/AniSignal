"""事件聚合引擎与分类单测。"""

from sqlalchemy import func, select

from app.models import (
    ClassificationRule,
    ContentMatch,
    Event,
    EventRevision,
    Evidence,
    Product,
    ProductSignal,
    RawContent,
)
from app.services.classify import classify_content, seed_defaults
from app.services.events import cluster_announcements, run_aggregation
from app.services.ingest import ingest_items

from tests.factories import VIDEO_RAW


async def _video(bvid: str, title: str, owner_mid: int = 100, owner: str = "用户") -> dict:
    return dict(VIDEO_RAW, bvid=bvid, title=title, owner_mid=owner_mid, owner_name=owner, description="")


async def _seed_rules(session):
    added = await seed_defaults(session)
    assert added > 0


async def test_classification_keyword_priority(session):
    await _seed_rules(session)
    rules = list((await session.execute(select(ClassificationRule))).scalars())
    # "开箱" 优先于 "到货"（priority 更小）
    c = classify_content(_make_norm("爱弥斯键盘到货开箱"), rules)
    assert c == "unboxing"
    # 未命中关键词的官方公告（notice 走 kuro 流程，这里直接验证兜底函数属性）
    c2 = classify_content(_make_norm("随便一个标题"), rules)
    assert c2 is None


def _make_norm(title: str):
    from app.models.enums import Identity, Platform
    from app.schemas.content import ContentType, NormalizedAuthor, NormalizedContent

    return NormalizedContent(
        platform=Platform.BILIBILI,
        content_type=ContentType.VIDEO,
        external_id="BVtest",
        author=NormalizedAuthor(external_id="1", name="x", identity=Identity.USER),
        title=title,
    )


async def test_official_announcements_merged_into_event(session):
    await _seed_rules(session)
    # 两条同类官方延期公告（标题共享片段，72h 内）→ 一个事件两证据
    a = dict(VIDEO_RAW, bvid="BVoff1", title="爱弥斯联名键盘延期发货公告", owner_mid=1955897084, owner_name="鸣潮")
    b = dict(VIDEO_RAW, bvid="BVoff2", title="爱弥斯联名键盘延期公告（更新）", owner_mid=1955897084, owner_name="鸣潮")
    await ingest_items(session, "bilibili_search", [a, b])
    stats = await run_aggregation(session)
    await session.commit()

    events = list((await session.execute(select(Event))).scalars())
    delay_events = [e for e in events if e.category == "delay"]
    assert len(delay_events) == 1
    event = delay_events[0]
    assert event.identity == "official"
    assert event.confidence == "high"
    count = await session.scalar(
        select(func.count(Evidence.id)).where(Evidence.event_id == event.id)
    )
    assert count == 2
    assert stats.events_created >= 1


async def test_aggregation_idempotent(session):
    await _seed_rules(session)
    a = dict(VIDEO_RAW, bvid="BVidem", title="爱弥斯联名键盘延期发货公告", owner_mid=1955897084, owner_name="鸣潮")
    await ingest_items(session, "bilibili_search", [a])
    await run_aggregation(session)
    await session.commit()
    revisions_1 = await session.scalar(select(func.count(EventRevision.id)))
    stats2 = await run_aggregation(session)
    await session.commit()

    # 第二次运行：无新事件、无新证据、无新修订
    assert stats2.events_created == 0
    assert stats2.evidences_added == 0
    assert stats2.revisions_written == 0
    revisions_2 = await session.scalar(select(func.count(EventRevision.id)))
    assert revisions_2 == revisions_1


async def test_product_contents_become_candidates_instead_of_stage(session):
    await _seed_rules(session)
    session.add(
        Product(
            slug="aymiss-keyboard",
            name="爱弥斯联名键盘",
            watch_terms=["爱弥斯"],
        )
    )
    await session.commit()

    # 来源身份本身不等于自购到货，仍需明确的逐轴证据判断。
    seeded = dict(VIDEO_RAW, bvid="BVseed", title="爱弥斯键盘开箱：官方送测样品", owner_mid=500, owner_name="送测UP")
    users = [
        await _video("BVu1", "爱弥斯键盘开箱第一天", owner_mid=601, owner="用户甲"),
        await _video("BVu2", "爱弥斯键盘开箱，等了好久", owner_mid=602, owner="用户乙"),
        await _video("BVu3", "爱弥斯键盘终于开箱了！", owner_mid=603, owner="用户丙"),
    ]
    await ingest_items(session, "bilibili_search", [seeded, *users])
    from app.models import Source

    sources = list((await session.execute(select(Source))).scalars())
    for source in sources:
        if source.external_id == "500":
            source.identity = "seeded"
        elif source.external_id in {"601", "602", "603"}:
            source.identity = "user"
    await run_aggregation(session)
    await session.commit()

    product = await session.scalar(select(Product))
    assert product.computed_stage == 0

    unboxing_events = list(
        (await session.execute(select(Event).where(Event.category == "unboxing"))).scalars()
    )
    assert len(unboxing_events) == 1
    event = unboxing_events[0]
    assert event.product_id == product.id
    assert event.status_label is None
    assert event.confidence == "low"
    assert "最新自动判断见商品履约状态" in event.conclusion
    signals = list(
        await session.scalars(
            select(ProductSignal).where(ProductSignal.product_id == product.id)
        )
    )
    assert len(signals) == 4
    assert {signal.review_status for signal in signals} == {"candidate"}


async def test_manual_locked_event_skipped(session):
    await _seed_rules(session)
    await ingest_items(
        session,
        "bilibili_search",
        [dict(VIDEO_RAW, bvid="BVlock", title="爱弥斯键盘延期公告", owner_mid=1955897084, owner_name="鸣潮")],
    )
    await run_aggregation(session)
    await session.commit()

    event = await session.scalar(select(Event))
    event.manual_locked = True
    await session.commit()

    stats = await run_aggregation(session)  # 再跑：证据已全，走 locked 分支或无变化
    await session.commit()
    assert stats.revisions_written == 0
    events = (await session.execute(select(Event))).scalars().all()
    assert len(events) == 1


async def test_unverified_accounts_do_not_advance_stage(session):
    await _seed_rules(session)
    product = Product(slug="p2", name="测试商品", watch_terms=["测试商品"], stage_hint=5)
    session.add(product)
    await session.commit()
    await ingest_items(
        session, "bilibili_search", [await _video("BVhint", "测试商品到货了")]
    )
    await run_aggregation(session)
    await session.commit()
    await session.refresh(product)
    # 未经身份核验的账号不能自动推进；人工展示值也不污染引擎计算值。
    assert product.computed_stage == 0


def test_cluster_shared_title_logic():
    from app.services.events import ContentRow

    def row(title: str, ts) -> ContentRow:
        return ContentRow(
            raw_id=1, platform="kuro_cn", external_id="x", url=None,
            published_at=ts, collected_at=ts, title=title, text="", category="delay",
            identity="official", source_name=None, source_external_id=None,
        )

    from datetime import datetime, timezone

    t0 = datetime(2026, 8, 20, tzinfo=timezone.utc).replace(tzinfo=None)
    a = row("爱弥斯联名键盘延期公告", t0)
    b = row("爱弥斯联名键盘延期发货说明", t0.replace(hour=10))
    c = row("完全无关的另一个公告标题", t0.replace(hour=12))
    clusters = cluster_announcements([a, b, c])
    assert len(clusters) == 2
    assert len(clusters[0]) == 2  # a b 同主题
    assert len(clusters[1]) == 1  # c 独立


def test_game_name_boilerplate_does_not_merge_topics():
    """共享“《鸣潮》”不代表同一事件主题。"""
    from datetime import datetime

    from app.services.events import ContentRow

    ts = datetime(2026, 8, 20, 8)

    def row(raw_id: int, title: str) -> ContentRow:
        return ContentRow(
            raw_id=raw_id,
            platform="kuro_cn",
            external_id=str(raw_id),
            url=None,
            published_at=ts,
            collected_at=ts,
            title=title,
            text="",
            category="official_announce",
            identity="official",
            source_name="鸣潮官网",
            source_external_id=None,
        )

    clusters = cluster_announcements(
        [
            row(1, "《鸣潮》防沉迷系统说明"),
            row(2, "《鸣潮》公平运营声明"),
        ]
    )
    assert len(clusters) == 2


def test_series_name_does_not_merge_different_topics():
    """“先约电台”既是活动名也是音乐栏目名，不能单独作为事件指纹。"""
    from datetime import datetime

    from app.services.events import ContentRow

    ts = datetime(2026, 8, 20, 8)

    def row(raw_id: int, title: str) -> ContentRow:
        return ContentRow(
            raw_id=raw_id,
            platform="kuro_cn" if raw_id == 1 else "bilibili",
            external_id=str(raw_id),
            url=None,
            published_at=ts,
            collected_at=ts,
            title=title,
            text="",
            category="version_update",
            identity="official",
            source_name="鸣潮",
            source_external_id=None,
        )

    clusters = cluster_announcements(
        [
            row(1, "[先约电台]活动说明"),
            row(2, "《鸣潮》先约电台EP3.6——清宵《尘外客》"),
        ]
    )
    assert len(clusters) == 2


def test_youtube_same_character_videos_require_semantic_match():
    """同角色的不同栏目视频不能仅凭公共英文片段自动合并。"""
    from datetime import datetime

    from app.services.events import ContentRow

    ts = datetime(2026, 8, 20, 8)

    def row(raw_id: int, title: str) -> ContentRow:
        return ContentRow(
            raw_id=raw_id,
            platform="youtube",
            external_id=str(raw_id),
            url=None,
            published_at=ts,
            collected_at=ts,
            title=title,
            text="",
            category=None,
            identity="official",
            source_name="Wuthering Waves",
            source_external_id="UCofficial",
        )

    rows = [
        row(1, "Resonator Highlights | Qingxiao"),
        row(2, "Wuthering Waves Resonator Combat Showcase | Qingxiao"),
    ]
    assert len(cluster_announcements(rows)) == 2
    assert len(cluster_announcements(rows, {(1, 2)})) == 1


def test_announcement_groups_respect_titles_decisions_and_entire_window():
    from datetime import timedelta

    from app.clock import utcnow
    from app.services.events import ContentRow

    start = utcnow() - timedelta(days=5)

    def row(i, title, hours=0, *, game="wuwa", category="version_update"):
        at = start + timedelta(hours=hours)
        return ContentRow(i, "x", str(i), None, at, at, title, "", category, "official", None, None, game)

    login = row(1, "[Whither the Wind] Limited-Time Login Event")
    preview = row(2, "Wuthering Waves Version 4.0 Geographic Preview")
    zh = row(3, "风之所向限时签到活动")
    assert len(cluster_announcements([login, preview, zh], [(1, 3)])) == 2
    assert len(cluster_announcements([login, row(4, login.title.upper())])) == 1
    assert len(cluster_announcements([login, row(4, login.title, game="hsr")], [(1, 4)])) == 2
    assert len(cluster_announcements([login, row(4, login.title)], distinct_pairs=[(4, 1)])) == 2
    groups = cluster_announcements([zh, preview, login], [(1, 3), (2, 3)], distinct_pairs=[(1, 2)])
    assert [{r.raw_id for r in group} for group in groups] == [{1, 3}, {2}]
    for hours, expected in [(72, 1), (73, 2)]:
        series = [zh, row(4, zh.title, 48), row(5, zh.title, hours)]
        assert len(cluster_announcements(series, [(4, 5)])) == expected
    bridge = row(4, "一则消息", category="official_announce")
    delay = row(5, "联名键盘延期", category="delay")
    assert len(cluster_announcements([zh, bridge, delay], [(3, 4), (4, 5)])) == 2

    series = [row(i, title) for i, title in enumerate([
        "商店上新 | V4.8 来自胶卷的旅客", "4.8版本PV：「来自胶卷的旅客」",
        "4.8版本「来自胶卷的旅客」前瞻特别节目", "4.8版本「来自胶卷的旅客」前瞻特别节目回顾长图",
    ], start=1)]
    for item in series:
        item.source_external_id = "official"
    assert len(cluster_announcements(series)) == 4
    overview = row(5, "Version 4.8 Special Program")
    overview.platform = "youtube"
    assert len(cluster_announcements([*series[2:], overview], [(3, 5), (4, 5)])) == 2
    repost = row(5, series[1].title)
    repost.source_external_id = "official"
    assert len(cluster_announcements([series[1], repost])) == 1
    series[3].platform = "game_official"
    assert len(cluster_announcements(series)) == 4


async def test_strong_negative_blocks_transitive_official_merge(session):
    await _seed_rules(session)
    await ingest_items(session, "kuro_notices", [
        {"platform": "kuro_cn", "entry": {"id": str(i), "tabTitle": {"zh-Hans": title}}, "detail": None}
        for i, title in enumerate(["签到奖励一览", "前瞻直播入口", "新地图实机展示"], start=1)
    ])
    a, b, c = await session.scalars(select(RawContent.id).order_by(RawContent.id))
    for x, y, same, score in [(a, b, True, .91), (b, c, True, .99), (a, c, False, .96)]:
        session.add(ContentMatch(left_raw_id=x, right_raw_id=y, is_same_event=same, confidence=score, model="test"))
    await session.commit()
    await run_aggregation(session)
    await session.commit()
    groups = dict((await session.execute(select(Evidence.raw_content_id, Evidence.event_id))).all())
    assert groups[a] != groups[b] == groups[c]
    assert (await run_aggregation(session)).revisions_written == 0


async def test_different_topics_not_merged(session):
    """同类目但标题无共享片段的两条官方公告 → 各自成事件（修复回归）。"""
    await _seed_rules(session)
    await ingest_items(
        session,
        "kuro_notices",
        [
            {"platform": "kuro_cn", "entry": {"id": "7001", "tabTitle": {"zh-Hans": "防沉迷系统机制说明"}}, "detail": None},
            {"platform": "kuro_cn", "entry": {"id": "7002", "tabTitle": {"zh-Hans": "问题反馈渠道调整公告"}}, "detail": None},
        ],
    )
    await run_aggregation(session)
    await session.commit()
    announces = list(
        (await session.execute(select(Event).where(Event.category == "official_announce"))).scalars()
    )
    assert len(announces) == 2, "不同主题的公告不应合并"


async def test_historical_split_preserves_title_link_without_alerts(session):
    from datetime import timedelta

    from app.clock import utcnow
    from app.repair_events import repair
    from app.services.notifications import _business_revision

    await _seed_rules(session)
    titles = ["《鸣潮》防沉迷系统说明", "《鸣潮》公平运营声明"]
    await ingest_items(session, "kuro_notices", [
        {"platform": "kuro_cn", "entry": {"id": str(8201 + i), "tabTitle": {"zh-Hans": title}}, "detail": None}
        for i, title in enumerate(titles)
    ])
    raws = list(await session.scalars(select(RawContent).order_by(RawContent.id)))
    for i, raw in enumerate(raws):
        raw.published_at = utcnow() - timedelta(days=10 - i)
    old = Event(title=titles[1], category="version_update", summary="错误的混合摘要", summary_status="ai")
    session.add(old)
    await session.flush()
    session.add_all([Evidence(event_id=old.id, raw_content_id=raw.id) for raw in raws])
    await session.commit()

    changes = await repair(session)
    assert changes["events_created"] == 1 and changes["events_deactivated"] == 0
    assert old.is_active and old.title == titles[1] and old.last_updated_at == raws[1].published_at
    assert old.summary_status == "fallback" and titles[1] in old.summary
    assert list(await session.scalars(select(Evidence.raw_content_id).where(Evidence.event_id == old.id))) == [raws[1].id]
    revisions = list(await session.scalars(select(EventRevision)))
    assert revisions and not any(_business_revision(row) for row in revisions)
    assert (await repair(session))["revisions_written"] == 0
    assert (await run_aggregation(session)).events_deactivated == 0


async def test_official_recompute_reconciles_stale_evidence(session):
    """规则变化或旧聚合误判后，重算应精确对账而不是只追加证据。"""
    await _seed_rules(session)
    await ingest_items(
        session,
        "kuro_notices",
        [
            {"platform": "kuro_cn", "entry": {"id": "7101", "tabTitle": {"zh-Hans": "《鸣潮》防沉迷系统说明"}}, "detail": None},
            {"platform": "kuro_cn", "entry": {"id": "7102", "tabTitle": {"zh-Hans": "《鸣潮》公平运营声明"}}, "detail": None},
        ],
    )
    raw_ids = list(await session.scalars(select(RawContent.id).order_by(RawContent.id)))
    stale = Event(
        title="《鸣潮》防沉迷系统说明",
        category="official_announce",
        identity="official",
        confidence="high",
        regions=["cn"],
    )
    session.add(stale)
    await session.flush()
    session.add_all([Evidence(event_id=stale.id, raw_content_id=raw_id) for raw_id in raw_ids])
    await session.commit()

    stats = await run_aggregation(session)
    await session.commit()

    active = list(
        await session.scalars(
            select(Event).where(Event.category == "official_announce", Event.is_active.is_(True))
        )
    )
    assert len(active) == 2
    evidence_sets = []
    for event in active:
        evidence_sets.append(
            set(await session.scalars(select(Evidence.raw_content_id).where(Evidence.event_id == event.id)))
        )
    assert sorted(len(ids) for ids in evidence_sets) == [1, 1]
    assert set().union(*evidence_sets) == set(raw_ids)
    assert stats.evidences_removed == 1

    second = await run_aggregation(session)
    await session.commit()
    assert second.events_created == 0
    assert second.evidences_added == 0
    assert second.evidences_removed == 0
    assert second.revisions_written == 0


async def test_high_confidence_cross_language_match_merges_official_contents(
    session, monkeypatch
):
    from datetime import timedelta, timezone

    from app.clock import utcnow
    from app.services import similarity
    from app.services.settings import set_setting
    from tests.factories import YOUTUBE_ITEM

    await set_setting(
        session,
        "ai",
        {"base_url": "https://api.example.com/v1", "model": "test-model", "api_key": "x"},
    )
    published = (utcnow() - timedelta(days=1)).replace(tzinfo=timezone.utc)
    bili = dict(
        VIDEO_RAW,
        bvid="BVofficial",
        title="《鸣潮》先约电台EP3.6——清宵《尘外客》版本",
        description="清宵角色音乐现已发布",
        owner_mid=1955897084,
        owner_name="鸣潮",
        pubdate=int(published.timestamp()),
    )
    youtube = dict(
        YOUTUBE_ITEM,
        id="qaVli_4qiVs",
        title='Wuthering Waves EP3.6 — Qingxiao - "Outside the Mountain"',
        published=(published + timedelta(seconds=4)).isoformat(),
    )
    await ingest_items(session, "bilibili_search", [bili])
    await ingest_items(session, "youtube_rss", [youtube])
    raw_ids = list(await session.scalars(select(RawContent.id).order_by(RawContent.id)))

    async def fake_chat(config, system, user, *, json_mode=False):
        return (
            '{"matches":[{"left_id":%d,"right_id":%d,"same_event":true,'
            '"confidence":0.97,"reason":"中英文标题和发布时间对应"}]}'
            % tuple(raw_ids),
            {"prompt_tokens": 100, "completion_tokens": 30},
        )

    monkeypatch.setattr(similarity, "chat", fake_chat)
    match_stats = await similarity.match_official_contents(session, raw_ids)
    assert match_stats.positive == 1
    match = await session.scalar(select(ContentMatch))
    assert match.is_same_event is True
    assert match.confidence == 0.97

    await run_aggregation(session)
    await session.commit()
    events = list(await session.scalars(select(Event).where(Event.is_active.is_(True))))
    assert len(events) == 1
    assert events[0].title.startswith("《鸣潮》先约电台")
    assert "AI 高置信匹配" in events[0].confidence_reason
    evidence_count = await session.scalar(
        select(func.count(Evidence.id)).where(Evidence.event_id == events[0].id)
    )
    assert evidence_count == 2


def test_missing_llm_match_result_can_be_completed_conservatively():
    from app.services.similarity import _complete_missing_decisions, _parse_decisions

    allowed = {(1, 2), (3, 4)}
    decisions = _parse_decisions(
        '{"matches":[{"left_id":1,"right_id":2,"same_event":true,'
        '"confidence":0.95,"reason":"同一发布"}]}',
        allowed,
    )
    decisions = _complete_missing_decisions(decisions, allowed)

    assert decisions[(1, 2)]["same_event"] is True
    assert decisions[(3, 4)] == {
        "same_event": False,
        "confidence": 0.0,
        "reason": "模型未返回该候选，按保守策略不合并",
    }


async def test_scoped_aggregation_only_touches_requested_communities(session):
    """按分区增量聚合只对目标分区对账，不加载也不停用其他分区的既有事件。"""
    await _seed_rules(session)
    await ingest_items(
        session,
        "kuro_notices",
        [{"platform": "kuro_cn", "entry": {"id": "8101", "tabTitle": {"zh-Hans": "《鸣潮》2.5版本更新公告"}}, "detail": None}],
        community="wuwa",
    )
    await run_aggregation(session, communities={"wuwa"})
    await session.commit()

    wuwa_events = list(await session.scalars(select(Event).where(Event.community == "wuwa", Event.is_active.is_(True))))
    assert len(wuwa_events) == 1

    # 对另一个游戏分区单独聚合，不得把 wuwa 的现存事件误判为空而停用
    await ingest_items(
        session,
        "bilibili_search",
        [{**VIDEO_RAW, "bvid": "BVark1", "title": "明日方舟版本更新维护公告", "owner_mid": 161775300, "owner_name": "明日方舟"}],
        community="arknights",
    )
    await run_aggregation(session, communities={"arknights"})
    await session.commit()

    wuwa_after = list(await session.scalars(select(Event).where(Event.community == "wuwa", Event.is_active.is_(True))))
    ark_after = list(await session.scalars(select(Event).where(Event.community == "arknights", Event.is_active.is_(True))))
    assert len(wuwa_after) == 1
    assert len(ark_after) == 1
