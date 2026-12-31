"""纯领域输入/出参校验与规范化原语（无 DB/IO、无服务层依赖）。

供 `app.schemas.api`、URL 清洗服务与网页监控解析器共同复用，确保 `schemas` 层严格保持单向依赖。
"""

from __future__ import annotations

import ipaddress
import re
from re import _parser as re_parser
from urllib.parse import urlparse

from parsel import Selector

# =============================================================================
# URL 静态安全校验（站内路径 / 公网 http(s) / 媒体地址 / 服务端端点）
# =============================================================================

_INTERNAL_HOSTS = frozenset({"localhost", "127.0.0.1", "0.0.0.0", "::1", "metadata.google.internal"})
_INTERNAL_SUFFIXES = (
    ".localhost",
    ".local",
    ".internal",
    ".nip.io",
    ".sslip.io",
    ".localtest.me",
    ".vcap.me",
)

_MAX_URL_LEN = 512


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def is_internal_path(value: str) -> bool:
    """站内路径：单个 `/` 开头，不含反斜杠与控制字符。

    反斜杠必须显式排除——浏览器解析 special scheme 时会把路径里的 `\\` 规范化成
    `/`，于是 `/\\evil.com` 实际是 `https://evil.com/`。
    """
    if not value or len(value) > _MAX_URL_LEN:
        return False
    if "\\" in value or _has_control_chars(value):
        return False
    return value.startswith("/") and not value.startswith("//")


def _is_internal_ip_literal(host: str) -> bool:
    """host 是 IP 字面量且落在不可公开访问区间（回环/私网/链路本地/保留/组播/未指定）。"""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)  # ::ffff:127.0.0.1 的 is_loopback 是 False
    if mapped is not None:
        ip = mapped
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


def is_public_http_url(value: str) -> bool:
    """公网 http(s) URL：scheme 白名单 + host 不是内网 IP 字面量或已知内网主机名。"""
    if not value or len(value) > _MAX_URL_LEN:
        return False
    if "\\" in value:
        # `urlparse` 读 `https://evil.com\@good.com` 的 host 是 good.com，而浏览器按
        # WHATWG 规范把 special scheme 下的 `\` 当 `/`，实际导航到 evil.com——服务端
        # 判据与浏览器判据在这里分叉，所以含反斜杠的 URL 一律不收。
        return False
    try:
        parsed = urlparse(value)
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"}:
        return False
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    if host in _INTERNAL_HOSTS or host.endswith(_INTERNAL_SUFFIXES):
        return False
    return not _is_internal_ip_literal(host)


def safe_link(value: object) -> str | None:
    """会进 `href` 的字段统一走这里：站内路径或公网 http(s)，其余一律 None。

    返回 None 表示「这个值不能下发给前端」，由调用方决定是 400 还是丢弃——不要
    静默清空后当成保存成功，那会让管理员以为存进去了。
    """
    raw = str(value or "").strip()
    if not raw:
        return None
    if is_internal_path(raw) or is_public_http_url(raw):
        return raw
    return None


def safe_media_url(value: object) -> str | None:
    """图片/视频地址（进 `src`）：只要求 http(s)，允许内网主机。

    媒体是浏览器侧加载、不是服务端出站，所以不套公网主机限制（自托管图床合法）；
    但 `javascript:` / `data:` / `file:` 一律拒——它们不是 http(s)。
    """
    raw = str(value or "").strip()
    if not raw or len(raw) > _MAX_URL_LEN or "\\" in raw:
        return None
    try:
        parsed = urlparse(raw)
    except ValueError:
        return None
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return None
    return raw


def safe_endpoint(value: object) -> str | None:
    """服务端出站目标（AI base_url 等）：只卡 scheme，**不**卡内网主机。

    自托管 LLM 与 docker 内网桥接地址（`http://astrbot:6185`、`http://vllm:8000/v1`）
    是正当部署形态，拒内网会把这类部署打死。
    """
    raw = str(value or "").strip()
    if not raw or len(raw) > _MAX_URL_LEN:
        return None
    if "\\" in raw:
        return None  # httpx 与浏览器对 `\` 的归一化不一致，一律不收
    try:
        parsed = urlparse(raw)
    except ValueError:
        return None
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return None
    return raw


def safe_link_list(values: object) -> list[str]:
    """批量收敛（媒体列表等）：逐个判定，丢掉不合法的，不整体失败。"""
    if not isinstance(values, (list, tuple)):
        return []
    return [item for item in (safe_media_url(v) for v in values) if item]


# =============================================================================
# 网页监控配置校验与规范化（CSS / XPath 选择器与过滤规则）
# =============================================================================

MAX_SELECTOR_LEN = 200
MAX_LINK_PATTERN_LEN = 200
MAX_IGNORE_PATTERNS = 10
MAX_IGNORE_PATTERN_LEN = 120


class WebParseError(ValueError):
    """网页解析或选择器配置错误（可安全展示给管理员/用户）。"""


def _is_xpath(expr: str) -> tuple[bool, str]:
    raw = expr.strip()
    if raw.lower().startswith("xpath:"):
        return True, raw[6:].strip()
    if raw.startswith(("/", "(/", "./", "../")):
        return True, raw
    return False, raw


def validate_selector(expr: str, *, label: str = "选择器") -> str:
    """校验 CSS 或 XPath 选择器语法，入库前拦截非法表达式。"""
    cleaned = expr.strip()
    if not cleaned:
        return ""
    if len(cleaned) > MAX_SELECTOR_LEN:
        raise WebParseError(f"{label}长度不能超过 {MAX_SELECTOR_LEN} 字符")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cleaned):
        raise WebParseError(f"{label}不能包含控制字符")
    probe = Selector(text="<html><body><div></div></body></html>")
    is_xp, body = _is_xpath(cleaned)
    if not body:
        raise WebParseError(f"{label}不能为空")
    try:
        if is_xp:
            probe.xpath(body)
        else:
            probe.css(body)
    except Exception as exc:  # noqa: BLE001 - cssselect / lxml 会抛出不同语法异常
        raise WebParseError(f"{label}语法无效：{exc}") from None
    return cleaned


_MAX_REGEX_BOUNDED_REPEAT = 64
_MAX_REGEX_UNBOUNDED_REPEATS = 3
_REPEAT_OPS = frozenset({
    re_parser.MAX_REPEAT,
    re_parser.MIN_REPEAT,
    getattr(re_parser, "POSSESSIVE_REPEAT", re_parser.MAX_REPEAT),
})
_FORBIDDEN_REGEX_OPS = frozenset({
    re_parser.ASSERT,
    re_parser.ASSERT_NOT,
    re_parser.GROUPREF,
    re_parser.GROUPREF_EXISTS,
})


def _check_regex_nodes(nodes, *, in_repeat: bool, stats: dict[str, int], label: str) -> None:
    for op, av in nodes:
        if op in _FORBIDDEN_REGEX_OPS:
            raise WebParseError(f"{label}正则表达式不支持前后断言或反向引用")
        if op in _REPEAT_OPS:
            _min_c, max_c, sub = av
            is_loop = max_c == re_parser.MAXREPEAT or max_c > 1
            if is_loop:
                if in_repeat:
                    raise WebParseError(f"{label}正则表达式不能包含嵌套重复量词")
                if max_c == re_parser.MAXREPEAT:
                    stats["unbounded"] += 1
                    if stats["unbounded"] > _MAX_REGEX_UNBOUNDED_REPEATS:
                        raise WebParseError(f"{label}正则表达式包含过多无界重复量词，请简化")
                elif max_c > _MAX_REGEX_BOUNDED_REPEAT:
                    raise WebParseError(f"{label}正则表达式重复次数过大")
            _check_regex_nodes(sub, in_repeat=in_repeat or is_loop, stats=stats, label=label)
        elif op == re_parser.SUBPATTERN:
            _check_regex_nodes(av[3], in_repeat=in_repeat, stats=stats, label=label)
        elif op == re_parser.BRANCH:
            if in_repeat:
                raise WebParseError(f"{label}正则表达式不能在重复量词内使用分支选择")
            for branch in av[1]:
                _check_regex_nodes(branch, in_repeat=in_repeat, stats=stats, label=label)


def compile_safe_regex(pattern: str, *, flags: int = 0, label: str = "匹配规则") -> re.Pattern[str]:
    """编译并校验用户正则，拦截嵌套量词、重复分支、回溯引用与前后断言（防 ReDoS）。"""
    try:
        parsed = re_parser.parse(pattern, flags)
    except re.error as exc:
        raise WebParseError(f"{label}正则表达式无效：{exc}") from None
    _check_regex_nodes(parsed, in_repeat=False, stats={"unbounded": 0}, label=label)
    try:
        return re.compile(pattern, flags)
    except re.error as exc:
        raise WebParseError(f"{label}正则表达式无效：{exc}") from None


def validate_pattern(expr: str, *, label: str = "匹配规则", max_len: int = MAX_LINK_PATTERN_LEN) -> str:
    cleaned = expr.strip()
    if not cleaned:
        return ""
    if len(cleaned) > max_len:
        raise WebParseError(f"{label}长度不能超过 {max_len} 字符")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cleaned):
        raise WebParseError(f"{label}不能包含控制字符")
    if cleaned.lower().startswith("regex:"):
        pattern = cleaned[6:].strip()
        if not pattern:
            raise WebParseError(f"{label}正则表达式不能为空")
        compile_safe_regex(pattern, label=label)
    return cleaned


def normalize_web_config(raw: dict | None) -> dict:
    """规整并校验网页监控解析配置（供 Admin 目标与用户定制监控共用）。"""
    if not raw:
        return {}
    if not isinstance(raw, dict):
        raise WebParseError("网页解析配置格式无效")
    allowed = {"selector", "exclude_selector", "link_pattern", "ignore_patterns", "fetch_body"}
    unknown = set(raw) - allowed
    if unknown:
        raise WebParseError(f"不支持的网页配置项：{', '.join(sorted(unknown))}")

    out: dict = {}
    if raw.get("selector"):
        out["selector"] = validate_selector(str(raw["selector"]), label="内容选择器")
    if raw.get("exclude_selector"):
        out["exclude_selector"] = validate_selector(str(raw["exclude_selector"]), label="排除选择器")
    if raw.get("link_pattern"):
        out["link_pattern"] = validate_pattern(str(raw["link_pattern"]), label="链接匹配规则")
    if raw.get("ignore_patterns") is not None:
        raw_ignores = raw["ignore_patterns"]
        if isinstance(raw_ignores, str):
            raw_ignores = [line.strip() for line in raw_ignores.splitlines() if line.strip()]
        if not isinstance(raw_ignores, list) or len(raw_ignores) > MAX_IGNORE_PATTERNS:
            raise WebParseError(f"忽略规则最多 {MAX_IGNORE_PATTERNS} 条")
        cleaned_ignores: list[str] = []
        for item in raw_ignores:
            val = validate_pattern(str(item), label="忽略行规则", max_len=MAX_IGNORE_PATTERN_LEN)
            if val and val not in cleaned_ignores:
                cleaned_ignores.append(val)
        if cleaned_ignores:
            out["ignore_patterns"] = cleaned_ignores
    if "fetch_body" in raw and raw["fetch_body"] is not None:
        out["fetch_body"] = bool(raw["fetch_body"])
    return out
