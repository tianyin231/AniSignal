"""内置山湖壁纸。固定编号决定构图与日/夜配色（0-49 夜景、50-99 晨光/晴空），显示与下载共用同一份无外部引用的 SVG。"""

from functools import lru_cache
from math import sin
from random import Random


# 夜空、天光、地平线、远山、近岸、日月（0..49，适配深色模式）
_DARK_PALETTES = (
    ("141c46", "6863aa", "ffab90", "64629b", "131f40", "fff6d8"),
    ("071834", "14647d", "8ff9da", "3b708c", "0b233b", "e2fff2"),
    ("173357", "647fb3", "ffc6ac", "897e9a", "182945", "fff0cc"),
    ("252249", "a86893", "ffba73", "a35f78", "2e203d", "fff4be"),
    ("112448", "4974a3", "d5edff", "6288b0", "132e4c", "f8fcff"),
)

# 晴空/晨雾/樱霞/春湖/暖杏日景（50..99，适配浅色模式）
_LIGHT_PALETTES = (
    ("5d97d6", "a9d0f5", "f4f8ff", "7fa2c9", "3c5a7a", "fffdf4"),
    ("7f94cf", "d3b5d6", "ffe4dc", "a893b8", "534a6b", "fff8eb"),
    ("4f9eb0", "9fd8d6", "eefcf8", "68a3a8", "2f5e66", "fffef2"),
    ("7b8fd1", "bac9f2", "f2f4ff", "8e9ec7", "465378", "ffffff"),
    ("6d92c4", "d9b6a3", "fff0dc", "9c8fa3", "4d4c5c", "fff9e6"),
)


def _ridge(rng: Random, layer: int, center: int) -> str:
    """由低频山势和逐层缩小的局部起伏生成轮廓。"""
    height = 530 + 47 * layer
    phase = rng.uniform(0, 6)
    points = []
    for x in range(0, 1921, 12):
        slope = abs(x - center) / 960
        y = height - slope * (95 + 45 * layer) + 42 * sin(x / 135 + phase)
        y += 17 * sin(x / 38 + phase) + 7 * sin(x / 17) + rng.uniform(-8, 8)
        points.append(f"{x},{round(y)}")
    return "M" + " ".join(points) + " V740 H0 Z"


@lru_cache(maxsize=64)
def landscape(key: int) -> bytes:
    rng = Random(key)
    daylight = key >= 50
    palettes = _LIGHT_PALETTES if daylight else _DARK_PALETTES
    sky, air, haze, ridge, shore, sun = palettes[key % len(palettes)]
    cx, cy = rng.randint(790, 1130), rng.randint(280, 420) if daylight else rng.randint(300, 435)
    radius = rng.randint(52, 84)
    parts = [f"""<svg xmlns="http://www.w3.org/2000/svg" width="1920" height="1080" viewBox="0 0 1920 1080">
<defs>
  <linearGradient id="sky" x2="0" y2="1">
    <stop stop-color="#{sky}"/><stop offset=".55" stop-color="#{air}"/><stop offset="1" stop-color="#{haze}"/>
  </linearGradient>
  <radialGradient id="light">
    <stop stop-color="#{sun}" stop-opacity="{'.92' if daylight else '.84'}"/><stop offset=".36" stop-color="#{haze}" stop-opacity=".42"/>
    <stop offset="1" stop-color="#{haze}" stop-opacity="0"/>
  </radialGradient>
  <linearGradient id="lake" x2="0" y2="1">
    <stop stop-color="#{haze}"/><stop offset=".43" stop-color="#{air}"/><stop offset="1" stop-color="#{shore}"/>
  </linearGradient>
  <linearGradient id="mist" x2="0" y2="1">
    <stop stop-color="#{haze}" stop-opacity="0"/><stop offset="1" stop-color="#{haze}" stop-opacity="{'.76' if daylight else '.7'}"/>
  </linearGradient>
</defs>
<path fill="url(#sky)" d="M0 0H1920V740H0Z"/>
<circle fill="url(#light)" cx="{cx}" cy="{cy}" r="{660 if daylight else 580}"/>
<circle fill="#{sun}" cx="{cx}" cy="{cy}" r="{radius}"/>"""]
    if daylight:
        # 日景绘柔雾云带，保持浅色通透感
        parts.append(f'<g fill="#{sun}">')
        for _ in range(14):
            x, y = rng.randrange(-100, 1920), rng.randrange(90, 460)
            w, h = rng.randint(160, 420), rng.randint(18, 42)
            parts.append(
                f'<path d="M{x} {y}Q{x + w // 2} {y - h} {x + w} {y}Q{x + w // 2} {y + h // 2} {x} {y}Z" '
                f'opacity="{rng.uniform(.14, .34):.2f}"/>'
            )
        parts.append("</g>")
    else:
        parts.append(f'<g fill="#{sun}">')
        for _ in range(130):
            x, y = rng.randrange(1920), rng.randrange(390)
            parts.append(f'<circle cx="{x}" cy="{y}" r="{rng.choice((0.7, 1, 1.6))}" opacity="{rng.uniform(.3, .9):.2f}"/>')
        parts.append("</g>")
    for i in range(4):
        path = _ridge(rng, i, cx)
        parts.append(f'<path d="{path}" fill="#{ridge if i < 2 else shore}" opacity="{(.45, .68, .58, .92)[i] if daylight else (.53, .8, .65, 1)[i]}"/>')
        if i != 3:
            parts.append('<path d="M0 360H1920V740H0Z" fill="url(#mist)"/>')
    parts.append(f'<path fill="url(#lake)" d="M0 740H1920V1080H0Z"/><g stroke="#{sun}" stroke-linecap="round">')
    for i in range(80):
        y = 743 + i * 4
        x = cx + rng.randint(-25 - i, 25 + i)
        parts.append(f'<path d="M{x} {y}h{rng.randint(6, 100)}" stroke-width="{rng.randint(1, 4)}" opacity="{.7 - i / 125:.2f}"/>')
    for _ in range(60):
        x, y = rng.randrange(1920), rng.randrange(746, 1040)
        parts.append(f'<path d="M{x} {y}h{rng.randint(24, 158)}" stroke-width="2" opacity=".15"/>')
    parts.append(f"""</g>
<g fill="#{shore}">
  <path d="M0 595Q175 690 336 737L408 747L442 758L526 761Q563 775 655 780L423 786L382 794L248 798L0 825Z"/>
  <path d="M1920 627L1760 698L1734 695L1693 723L1641 732L1595 749Q1521 753 1434 767L1605 768L1650 779L1920 801Z"/>
  <path d="M0 865Q450 942 712 1080H0ZM1920 901Q1550 932 1306 1080H1920Z"/>
""")
    for _ in range(80):
        side = rng.choice((-1, 1))
        offset = rng.randrange(390)
        x = offset if side < 0 else 1920 - offset
        y = 894 + offset // 4 if side < 0 else 930 + offset // 5
        h = rng.randint(48, 186)
        parts.append(f'<path transform="translate({x} {y}) scale({h / 100:.2f})" d="M0 -100L-8 -74H-5L-13 -52L-7 -54L-18 -30L-10 -32L-23 0H23L10 -32L18 -30L7 -54L13 -52L5 -74H8Z"/>')
    parts.append("</g></svg>")
    return "".join(parts).encode("ascii")
