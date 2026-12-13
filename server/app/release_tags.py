"""从发版用语中提取游戏版本号，与原文修订序号分开存储。"""

import re
import unicodedata
from functools import lru_cache

from sqlalchemy import text
from sqlalchemy.engine import Connection


_NUMBER = r"[0-9]{1,2}\.[0-9]{1,3}(?:\.[0-9]{1,4})?"
_RELEASE = re.compile(
    rf"(?<![a-z0-9.])(?:ver(?:sion)?\.?|v|版本(?:号)?)\s*[:：]?\s*({_NUMBER})(?![0-9]|\.[0-9])"
    rf"|(?<![a-z0-9.])({_NUMBER})\s*(?=(?:[「『《][^」』》\n]{{1,48}}[」』》]\s*)?版本|版(?:更新|前瞻|维护)|前瞻特别节目|卡池)",
    re.I,
)


def release_tag(title: str | None, body: str | None = None) -> str | None:
    """标题优先，正文仅看开头。多个不同版本的合集不猜归属，普通日期、金额和 EP 编号不入栏。"""
    for sample in ((title or "")[:512], (body or "")[:180]):
        normalized = unicodedata.normalize("NFKC", sample)
        tags = {a or b for a, b in _RELEASE.findall(normalized)}
        if tags:
            return tags.pop() if len(tags) == 1 else None
    return None


@lru_cache(maxsize=128)
def _edition_pattern(tag: str) -> re.Pattern:
    number = rf"(?<![0-9.]){re.escape(tag)}(?![0-9]|\.[0-9])"
    name = r'[「『“"《]([^《》「」『』“”"\n]{1,72})[」』”"》]'
    # 仅接受紧邻版本号、版本 PV 的标题名，避免把「角色」「活动」误作版本名。
    return re.compile(
        rf'{number}\s*版本\s*(?:(?:PV|年度篇章|年度版本|新篇章)\s*)?[：:]?\s*{name}'
        rf'|{number}\s*{name}\s*版本'
        rf'|(?=《[^》:]+:|[「『“"]){name}\s*{number}\s*版本(?=更新说明|更新公告|前瞻特别节目)'
        rf'|(?:ver(?:sion)?\.?|v)\s*{number}\s*(?:trailer\s*)?[:：]?\s*{name}',
        re.I,
    )


def release_name(title: str, tag: str) -> str | None:
    """从官方标题中读取有明确位置的版本名，缺失或含义不明时保留版号。"""
    normalized = unicodedata.normalize("NFKC", title)
    match = _edition_pattern(tag).search(normalized)
    if not match:
        number = rf"(?<![\d.]){re.escape(tag)}(?![\d.])"
        if not re.search(number, normalized):
            return None
        book = re.search(r"《[^《》:\n]{1,24}:([^《》\n]{1,48})》", normalized)
        if book and re.search(r"版本\s*(?:PV|更新|前瞻|预告)|年度篇章", normalized, re.I):
            return book[1].strip()
        plain = re.search(
            rf"(?:version\s*{number}(?:\s+trailer)?|{number}\s*版本\s*(?:PV|年度篇章|新篇章)?)"
            r"\s*:\s*([^|\n《「『]{1,72}?)(?=\s*(?:[|]|更新公告|更新说明|前瞻特别节目|版本PV|$))",
            normalized, re.I,
        )
        if plain and not re.match(r"活动|角色|卡池|更新|维护|商城|签到", plain[1]):
            return plain[1].strip()
        return None
    if re.match(r"\s*(?:上新|活动|角色|卡池|祈愿|签到|限时|武器|时装|招募|唤取|跃迁)", normalized[match.end():]):
        return None
    # 全角版号可以匹配半角索引，展示名称时保留官方原文中的全角标点。
    start, end = match.span(match.lastindex)
    if normalized[start:end].strip() in {"商城", "商店", "礼包", "通行证", "限时商城", "限时商店"}:
        return None
    original = title if len(title) == len(normalized) else normalized
    value = original[start:end].strip()
    if normalized[start - 1] == "《":
        value = re.split("[:：]", value, maxsplit=1)[-1].strip()
    return value or None


def prefer_localized(previous: str | None, candidate: str) -> bool:
    """同版多语种公告优先中文；同语言保持查询的发布时间顺序。"""
    def score(text):
        if re.search(r"[\u3040-\u30ff\uac00-\ud7af]|バージョン", text):
            return 0
        if re.search(r"版本|更新公告|前瞻|特别节目|年度篇章", text):
            return 2
        return int(bool(re.search(r"[\u4e00-\u9fff]", text)))

    return not previous or score(candidate) > score(previous)


_HIGHLIGHTS = {
    "update": re.compile(r"(?<![于在\d.])\d+\.\d+\s*版本(?:正式上线|现已上线)|版本更新(?:维护|公告|说明|内容|详情|介绍|一览|$)|更新维护公告|版本维护公告|patch notes|version [\d.]+\s+update (?:details|announcement)", re.I),
    "preview": re.compile(r"版本(?:内容)?前瞻|前瞻特别节目|版本特别节目|special program|version preview|version [\d.]+ update preview", re.I),
    "trailer": re.compile(r"(?:年度篇章|版本)\s*(?:PV|预告片)(?!\s*(?:音乐|主题曲|原声|曲|OST|BGM))|version [\d.]+.*?trailer", re.I),
    "events": re.compile(r"版本活动(?:一览|总览|汇总|速递|日历)|活动日历", re.I),
}


def highlight_kind(title: str, name: str | None) -> str | None:
    """重点入口只取整版公告，日常维护和单角色 PV 仍留在时间线。"""
    title = unicodedata.normalize("NFKC", title)
    if name:
        escaped = re.escape(unicodedata.normalize("NFKC", name))
        # 年度篇章 PV 常仅在正文标注版号，标题须与本版已确认的篇章名完整匹配。
        title = re.sub(rf"《[^》:\n]+:\s*{escaped}》\s*(?=PV)", "版本", title, flags=re.I)
        title = re.sub(rf'[「『“"《]\s*{escaped}\s*[」』”"》]', '', title)
    title = re.sub(r"《[^》\n]+[:：][^》\n]+》", "", title)
    title = re.sub(r"版本\s*(?:年度篇章|新篇章)?\s*", "版本", title)
    if name:
        title = title.replace(":" + unicodedata.normalize("NFKC", name), "")
    return next((key for key, pattern in _HIGHLIGHTS.items() if pattern.search(title)), None)


def backfill_release_tags(bind: Connection) -> None:
    """分批回填旧库，只读标题与正文开头；不触碰原文、修订号和时间。"""
    cursor = 0
    while rows := bind.execute(text(
        "SELECT id, substr(title, 1, 512), substr(text, 1, 180) FROM content_versions "
        "WHERE id > :cursor ORDER BY id LIMIT 500"
    ), {"cursor": cursor}).all():
        values = [{"id": row_id, "tag": tag} for row_id, title, body in rows if (tag := release_tag(title, body))]
        if values:
            bind.execute(text("UPDATE content_versions SET release_tag = :tag WHERE id = :id"), values)
        cursor = rows[-1][0]
