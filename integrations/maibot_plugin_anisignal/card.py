"""固定高度的三条情报卡；用字形渲染，新闻文字不交给图像模型。"""

from __future__ import annotations

import base64
import io
from pathlib import Path
from typing import Any


DEFAULT_FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/STHeiti Light.ttc",
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simhei.ttf",
)

COMMUNITY_COLORS = {
    "wuwa": "#bc922f",
    "blhx": "#368fba",
    "hsr": "#8671b8",
    "arknights": "#c7803c",
    "genshin": "#3b8a6b",
    "endfield": "#5a6b8c",
    "ai": "#2f6f9f",
    "galgame": "#7c5cbf",
}

COMMUNITY_LABELS = {
    "wuwa": "鸣潮",
    "blhx": "碧蓝航线",
    "hsr": "星穹铁道",
    "arknights": "明日方舟",
    "genshin": "原神",
    "endfield": "终末地",
    "ai": "AI 快讯",
    "galgame": "Galgame 快讯",
}


def find_chinese_font(font_path: str = "", data_dir: Path | None = None) -> str | None:
    """按自定义路径 → 插件数据目录 → 系统常见中文字体顺序查找可用字体。"""
    candidates: list[str] = []
    if font_path and font_path.strip():
        candidates.append(font_path.strip())
    if data_dir is not None:
        for name in ("NotoSansCJKsc-Regular.otf", "NotoSansCJK-Regular.ttc", "wqy-zenhei.ttc"):
            candidates.append(str(data_dir / name))
    candidates.extend(DEFAULT_FONT_CANDIDATES)
    return next((p for p in candidates if p and Path(p).is_file()), None)


def render_brief_card_bytes(
    brief: dict[str, Any],
    font_path: str = "",
    detail_hint: str = "",
    data_dir: Path | None = None,
) -> bytes:
    """将早报 brief 渲染为 PNG 字节流，供 MaiBot 直接转 base64 发送。"""
    from PIL import Image, ImageDraw, ImageFont

    font_file = find_chinese_font(font_path, data_dir=data_dir)
    if not font_file:
        raise FileNotFoundError("Chinese font is required for brief cards")

    def font(size: int) -> Any:
        return ImageFont.truetype(font_file, size)

    raw_items = brief.get("items") or []
    compact_news = (
        brief.get("mode") == "updates"
        and bool(brief.get("compact_news"))
        and bool(raw_items)
        and all(isinstance(item, dict) and bool(item.get("news")) for item in raw_items)
    )
    items = raw_items[:6] if compact_news else raw_items[:3]
    row_height = 124 if compact_news else 166
    width, height = 960, 180 + len(items) * row_height + 72
    image = Image.new("RGB", (width, height), "#f6f4ed")
    draw = ImageDraw.Draw(image)
    ink, green, muted = "#203c35", "#387861", "#63766f"
    ai_accent, rumor_accent = "#2f6f9f", "#b45309"
    compact_communities = {str(item.get("community") or "") for item in items if isinstance(item, dict)}
    compact_accent = (
        COMMUNITY_COLORS.get(next(iter(compact_communities)), ai_accent)
        if len(compact_communities) == 1
        else ai_accent
    )
    compact_label = str(brief.get("title") or "AI 快讯").strip() or "AI 快讯"
    header_accent = compact_accent if compact_news else green
    draw.rounded_rectangle((20, 20, width - 20, height - 20), radius=24, fill="#fffefa")
    draw.rounded_rectangle((48, 47, 55, 118), radius=3, fill=header_accent)
    draw.text((76, 42), "AniSignal 情报笺", font=font(38), fill=ink)
    date = str(brief.get("date", "")).split(" ", 1)[0]
    subtitle_title = f"{compact_label} · {len(items)} 条" if compact_news else str(brief.get("title") or "今日速报")
    draw.text((78, 101), f"{subtitle_title}  /  {date} · 北京时间", font=font(23), fill=muted)

    def wrapped(text: str, max_width: int, face: Any, lines: int = 2) -> list[str]:
        output_lines: list[str] = []
        current = ""
        for char in text.replace("\n", " "):
            # 中文句末标点可悬挂一格，避免最后一行只剩一个句号。
            if char in "，。！？；：、）》】”’!?.,;:)" and current:
                current += char
                continue
            if draw.textlength(current + char, font=face) > max_width:
                output_lines.append(current)
                current = char
            else:
                current += char
        if current:
            output_lines.append(current)
        if len(output_lines) > lines:
            output_lines = output_lines[:lines]
            output_lines[-1] = output_lines[-1][:-1] + "…"
        return output_lines

    if compact_news:
        for index, item in enumerate(items, 1):
            y = 160 + (index - 1) * row_height
            is_rumor = isinstance(item.get("news"), dict) and item["news"].get("kind") == "rumor"
            accent = rumor_accent if is_rumor else compact_accent
            draw.line((52, y - 6, 908, y - 6), fill="#e7ebe3", width=2)
            draw.text((52, y + 18), f"0{index}", font=font(32), fill=accent)
            source = str(item.get("source_label") or item.get("source") or compact_label)
            meta = f"待核实 · {source}" if is_rumor else source
            draw.text((127, y + 8), meta, font=font(19), fill=rumor_accent if is_rumor else muted)
            when = str(item.get("published_label") or "").removeprefix("发布：").strip()
            if when:
                draw.text((907, y + 8), when, font=font(18), fill=muted, anchor="ra")
            for n, line in enumerate(wrapped(str(item.get("title") or compact_label), 760, font(27), 2)):
                draw.text((126, y + 38 + n * 34), line, font=font(27), fill=ink)
        omitted = int(brief.get("omitted_count") or 0)
        footer_left = " · ".join(p for p in (f"另有 {omitted} 条未列出" if omitted > 0 else "", detail_hint) if p)
        if footer_left:
            draw.text((54, height - 62), footer_left, font=font(21), fill=compact_accent)
        draw.text((906, height - 60), "AniSignal", font=font(19), fill=muted, anchor="ra")
    else:
        for index, item in enumerate(items, 1):
            y = 163 + (index - 1) * row_height
            community = str(item.get("community") or "")
            color = COMMUNITY_COLORS.get(community, green)
            draw.line((52, y - 8, 908, y - 8), fill="#e7ebe3", width=2)
            draw.text((52, y + 14), f"0{index}", font=font(34), fill=color)
            label = item.get("community_label") or COMMUNITY_LABELS.get(community, "情报")
            draw.text((127, y + 7), str(label), font=font(20), fill=color)
            if item.get("published_label"):
                draw.text((907, y + 7), str(item["published_label"]), font=font(18), fill=muted, anchor="ra")
            for n, line in enumerate(wrapped(str(item.get("title") or "新动态"), 760, font(30), 1)):
                draw.text((126, y + 42 + n * 36), line, font=font(30), fill=ink)
            for n, line in enumerate(wrapped(str(item.get("summary") or ""), 760, font(25), 2)):
                draw.text((127, y + 89 + n * 32), line, font=font(25), fill=muted)

        if detail_hint:
            draw.text((54, height - 64), detail_hint, font=font(23), fill=green)
        draw.text((807, height - 62), "AniSignal", font=font(19), fill=muted)

    buf = io.BytesIO()
    image.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def render_brief_card_base64(
    brief: dict[str, Any],
    font_path: str = "",
    detail_hint: str = "",
    data_dir: Path | None = None,
) -> str:
    """将早报 brief 渲染为纯 base64 字符串（无 data URI 前缀）。"""
    png_bytes = render_brief_card_bytes(brief, font_path=font_path, detail_hint=detail_hint, data_dir=data_dir)
    return base64.b64encode(png_bytes).decode("ascii")
