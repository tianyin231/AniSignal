"""官方跨平台内容匹配：规则缩小候选，LLM 只做同一事件二选一判断。"""

import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import utcnow
from app.communities import DEFAULT_COMMUNITY
from app.models import ContentMatch, ContentVersion, RawContent, Source
from app.services.ai import ai_available, chat, get_ai_config, record_usage
from app.services.html import strip_html_plain as _plain

logger = logging.getLogger(__name__)

MATCH_WINDOW = timedelta(hours=72)
MATCH_CONFIDENCE = 0.9
_LOOKBACK = timedelta(days=45)
_MAX_CANDIDATES_PER_CONTENT = 8
_PROMPT_BATCH_SIZE = 8


@dataclass(frozen=True)
class MatchContent:
    id: int
    platform: str
    published_at: datetime
    title: str
    text: str
    category: str | None
    community: str = DEFAULT_COMMUNITY
    source_id: int | None = None


@dataclass(frozen=True)
class MatchPair:
    left: MatchContent
    right: MatchContent

    @property
    def key(self) -> tuple[int, int]:
        return tuple(sorted((self.left.id, self.right.id)))


@dataclass
class MatchStats:
    candidates: int = 0
    decisions: int = 0
    positive: int = 0
    failed_batches: int = 0
    skipped_reason: str | None = None


async def match_official_contents(
    session: AsyncSession, content_ids: list[int] | None = None
) -> MatchStats:
    """匹配近期跨平台官方内容；指定 content_ids 时重新判断相关旧配对。"""
    stats = MatchStats()
    config = await get_ai_config(session)
    if not ai_available(config):
        stats.skipped_reason = "ai_not_configured"
        return stats

    now = utcnow()
    cutoff = now - _LOOKBACK
    communities: set[str] | None = None
    since = cutoff
    until: datetime | None = None
    if content_ids:
        seed_rows = (
            await session.execute(
                select(RawContent.id, RawContent.community, RawContent.published_at)
                .join(Source, RawContent.source_id == Source.id)
                .where(
                    RawContent.id.in_(content_ids),
                    Source.identity == "official",
                    RawContent.published_at.is_not(None),
                    RawContent.published_at >= cutoff,
                )
            )
        ).all()
        if not seed_rows:
            return stats
        communities = {comm or DEFAULT_COMMUNITY for _, comm, _ in seed_rows}
        pub_times = [pub for _, _, pub in seed_rows]
        since = max(cutoff, min(pub_times) - MATCH_WINDOW)
        until = max(pub_times) + MATCH_WINDOW

    rows = await _load_recent_official(
        session, communities=communities, since=since, until=until
    )
    if not rows:
        return stats
    by_id = {row.id: row for row in rows}
    base_ids = set(content_ids or []) & by_id.keys()
    if content_ids and not base_ids:
        return stats

    candidates = _candidate_pairs(rows, base_ids or None)
    if not candidates:
        return stats
    left_ids = {pair.key[0] for pair in candidates}
    right_ids = {pair.key[1] for pair in candidates}
    existing = {
        (row.left_raw_id, row.right_raw_id): row
        for row in await session.scalars(
            select(ContentMatch).where(
                ContentMatch.left_raw_id.in_(left_ids),
                ContentMatch.right_raw_id.in_(right_ids),
            )
        )
    }
    if not content_ids:
        candidates = [pair for pair in candidates if pair.key not in existing]
    stats.candidates = len(candidates)

    for start in range(0, len(candidates), _PROMPT_BATCH_SIZE):
        batch = candidates[start : start + _PROMPT_BATCH_SIZE]
        prompt = _build_prompt(batch)
        started = time.monotonic()
        try:
            raw_response, usage = await chat(
                config,
                _MATCH_SYSTEM_PROMPT,
                prompt,
                json_mode=True,
            )
            allowed_pairs = {pair.key for pair in batch}
            decisions = _complete_missing_decisions(
                _parse_decisions(raw_response, allowed_pairs), allowed_pairs
            )
        except Exception as exc:  # noqa: BLE001 - 匹配失败不阻断采集
            stats.failed_batches += 1
            logger.warning("official content match failed: %r", exc)
            await record_usage(
                session,
                task="match_official_content",
                config=config,
                usage=None,
                duration_ms=int((time.monotonic() - started) * 1000),
                ref_id=batch[0].left.id,
                status="failed",
            )
            continue

        await record_usage(
            session,
            task="match_official_content",
            config=config,
            usage=usage,
            duration_ms=int((time.monotonic() - started) * 1000),
            ref_id=batch[0].left.id,
        )
        for key, decision in decisions.items():
            row = existing.get(key)
            if row is None:
                row = ContentMatch(left_raw_id=key[0], right_raw_id=key[1])
                session.add(row)
                existing[key] = row
            row.is_same_event = decision["same_event"]
            row.confidence = decision["confidence"]
            row.reason = decision["reason"][:500]
            row.model = config["model"]
            row.updated_at = utcnow()
            stats.decisions += 1
            if row.is_same_event and row.confidence >= MATCH_CONFIDENCE:
                stats.positive += 1
        await session.commit()
    return stats


async def _load_recent_official(
    session: AsyncSession,
    *,
    communities: set[str] | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
) -> list[MatchContent]:
    # 仅投影匹配所需的轻量列，杜绝拉取 RawContent.raw_json / ContentVersion.normalized_json 大字段。
    conditions = [
        Source.identity == "official",
        RawContent.published_at.is_not(None),
        RawContent.published_at >= (since or utcnow() - _LOOKBACK),
    ]
    if until is not None:
        conditions.append(RawContent.published_at <= until)
    if communities is not None:
        conditions.append(RawContent.community.in_(communities))
    result = await session.execute(
        select(
            RawContent.id,
            RawContent.platform,
            RawContent.external_id,
            RawContent.published_at,
            RawContent.community,
            RawContent.source_id,
            ContentVersion.title,
            func.substr(ContentVersion.text, 1, 4000).label("text"),
            ContentVersion.category,
        )
        .join(ContentVersion, ContentVersion.id == RawContent.latest_version_id)
        .join(Source, RawContent.source_id == Source.id)
        .where(*conditions)
    )
    return [
        MatchContent(
            id=row.id,
            platform=row.platform,
            published_at=row.published_at,
            title=(row.title or row.external_id).strip(),
            text=_plain(row.text or "")[:800],
            category=row.category,
            community=row.community or DEFAULT_COMMUNITY,
            source_id=row.source_id,
        )
        for row in result.all()
    ]


def _candidate_pairs(
    rows: list[MatchContent], base_ids: set[int] | None
) -> list[MatchPair]:
    pairs: list[tuple[timedelta, MatchPair]] = []
    for index, left in enumerate(rows):
        for right in rows[index + 1 :]:
            if left.platform == right.platform and (
                not left.source_id or not right.source_id or left.source_id == right.source_id
            ):
                continue
            # 跨分区（鸣潮/碧蓝航线）的官方内容永不配对
            if left.community != right.community:
                continue
            if base_ids and left.id not in base_ids and right.id not in base_ids:
                continue
            distance = abs(left.published_at - right.published_at)
            if distance <= MATCH_WINDOW:
                ordered = (left, right) if left.id < right.id else (right, left)
                pairs.append((distance, MatchPair(*ordered)))

    # 每条内容只送最接近的少量跨平台候选，避免把整段时间窗交给模型盲猜。
    selected: list[MatchPair] = []
    counts: dict[int, int] = {}
    seen: set[tuple[int, int]] = set()
    for _, pair in sorted(pairs, key=lambda item: item[0]):
        if pair.key in seen:
            continue
        if any(counts.get(content_id, 0) >= _MAX_CANDIDATES_PER_CONTENT for content_id in pair.key):
            continue
        for content_id in pair.key:
            counts[content_id] = counts.get(content_id, 0) + 1
        seen.add(pair.key)
        selected.append(pair)
    return selected


_MATCH_SYSTEM_PROMPT = """你是跨平台官方内容核对器。判断两条官方内容是否是同一次发布的同一公告、同一视频或同一素材。
同角色、同版本、同活动但内容不同，必须判定为 false。只有标题翻译、文案翻译或平台转发形式不同，核心发布物一致时才判定为 true。
国服与国际服仅翻译不同可判定为 true；若上线时间、奖励、价格、开放范围或兑换码有实质差别，必须判定为 false。
只能依据给出的标题、正文和发布时间判断，不得补充外部事实。返回 JSON：
{"matches":[{"left_id":1,"right_id":2,"same_event":true,"confidence":0.96,"reason":"简短证据"}]}
必须逐项返回所有候选，confidence 为 0 到 1。"""


def _build_prompt(pairs: list[MatchPair]) -> str:
    payload = []
    for pair in pairs:
        payload.append(
            {
                "left": {
                    "id": pair.left.id,
                    "platform": pair.left.platform,
                    "published_at": pair.left.published_at.isoformat(),
                    "title": pair.left.title,
                    "text": pair.left.text,
                },
                "right": {
                    "id": pair.right.id,
                    "platform": pair.right.platform,
                    "published_at": pair.right.published_at.isoformat(),
                    "title": pair.right.title,
                    "text": pair.right.text,
                },
            }
        )
    return json.dumps({"candidates": payload}, ensure_ascii=False)


def _parse_decisions(
    response: str, allowed_pairs: set[tuple[int, int]]
) -> dict[tuple[int, int], dict]:
    cleaned = response.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.I)
    data = json.loads(cleaned)
    result: dict[tuple[int, int], dict] = {}
    for item in data.get("matches") or []:
        key = tuple(sorted((int(item["left_id"]), int(item["right_id"]))))
        same_event = item.get("same_event")
        if key not in allowed_pairs or not isinstance(same_event, bool):
            continue
        confidence = max(0.0, min(1.0, float(item.get("confidence") or 0)))
        result[key] = {
            "same_event": same_event,
            "confidence": confidence,
            "reason": str(item.get("reason") or "模型未提供理由"),
        }
    return result


def _complete_missing_decisions(
    decisions: dict[tuple[int, int], dict],
    allowed_pairs: set[tuple[int, int]],
) -> dict[tuple[int, int], dict]:
    for key in allowed_pairs - decisions.keys():
        decisions[key] = {
            "same_event": False,
            "confidence": 0.0,
            "reason": "模型未返回该候选，按保守策略不合并",
        }
    return decisions
