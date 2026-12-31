"""按分 P 读取 B 站字幕。仅向固定 API 发送登录态，字幕文件单独匿名下载。"""

import hashlib
import json
import math
import re
import time
from urllib.parse import urlencode, urlsplit

import httpx

from app.config import get_settings
from app.services.bilibili_session import cookie_header
from app.services.collect_errors import CollectorError
from app.services.collector_proxy import http_proxy_kwargs
from app.services.urls import pin_http_client, resolve_public_http_url

_API = "https://api.bilibili.com"
_CDN = {"aisubtitle.hdslb.com", "subtitle.bilibili.com", "i0.hdslb.com", "i1.hdslb.com", "i2.hdslb.com"}
# WBI 混合密钥的前 32 个字符在 img_key + sub_key 中的位置。
_WBI = (46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
        27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13)


def _signed_params(nav: dict, aid: int, bvid: str, cid: int) -> dict:
    images = nav["wbi_img"]
    keys = "".join(urlsplit(images[k]).path.split("/")[-1].split(".")[0] for k in ("img_url", "sub_url"))
    mix = "".join(keys[i] for i in _WBI)
    params = {"aid": aid, "bvid": bvid, "cid": cid, "wts": int(time.time())}
    payload = urlencode(sorted(params.items())) + mix
    params["w_rid"] = hashlib.md5(payload.encode(), usedforsecurity=False).hexdigest()
    return params


def _priority(track: dict) -> int:
    lang = track["lan"].lower()
    if lang.startswith("zh"):
        return 0
    if lang == "ai-zh":
        return 1
    return 3 if lang.startswith("ai-") else 2


def _cues(body: list, duration: int) -> list[dict]:
    if not isinstance(body, list) or not body or len(body) > 30000:
        raise ValueError
    cues = []
    previous = 0
    for line in body:
        start, end = float(line["from"]), float(line["to"])
        text = line["content"]
        if not (previous <= start < end <= duration + 5 and math.isfinite(end) and isinstance(text, str)):
            raise ValueError
        previous = start
        if text.strip():
            cues.append({"start": start, "end": end, "text": text.strip()})
    if not cues:
        raise ValueError
    return cues


async def _json(client: httpx.AsyncClient, url: str, **kwargs) -> dict:
    data = bytearray()
    async with client.stream("GET", url, follow_redirects=False, **kwargs) as response:
        response.raise_for_status()
        async for chunk in response.aiter_bytes(65536):
            data.extend(chunk)
            if len(data) > 4 * 1024 * 1024:
                raise ValueError
    result = json.loads(data)
    if not isinstance(result, dict):
        raise ValueError
    return result


async def _download(client, track, duration):
    url = track["subtitle_url"]
    if url.startswith("//"):
        url = "https:" + url
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc not in _CDN or parts.fragment:
        raise ValueError
    await resolve_public_http_url(url)
    return _cues((await _json(client, url))["body"], duration)


class BilibiliSubtitles:
    def __init__(self, cookies: dict):
        self.headers = {"Cookie": cookie_header(cookies)} if cookies else {}

    async def fetch(self, bvid: str, page: int) -> dict:
        if not re.fullmatch(r"BV[0-9a-zA-Z]{10}", bvid) or page < 1:
            raise ValueError("无效的视频编号或分 P")
        try:
            proxy_kwargs = http_proxy_kwargs(self)
            async with pin_http_client(
                httpx.AsyncClient(
                    **proxy_kwargs, timeout=get_settings().http_timeout_seconds,
                    headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.bilibili.com/"},
                ),
                proxy=proxy_kwargs.get("proxy"),
            ) as client:
                return await self._fetch(client, bvid, page)
        except (httpx.HTTPError, KeyError, TypeError, ValueError, IndexError, AttributeError, OverflowError):
            raise CollectorError("暂时无法获取视频字幕，请稍后重试") from None

    async def _fetch(self, client, bvid, page):
        nav = await _json(client, _API + "/x/web-interface/nav", headers=self.headers)
        if nav.get("code") == -101 or nav.get("data", {}).get("isLogin") is False:
            return {"status": "login_required"}
        if nav["code"] or not nav["data"]["isLogin"]:
            raise ValueError
        view = await _json(client, _API + "/x/web-interface/view", headers=self.headers, params={"bvid": bvid})
        if view["code"] or view["data"]["bvid"] != bvid:
            raise ValueError
        video = view["data"]
        pages = video["pages"]
        if not pages:
            raise ValueError
        if page > len(pages):
            return {"status": "invalid_page"}
        part = pages[page - 1]
        params = _signed_params(nav["data"], video["aid"], bvid, part["cid"])
        player = await _json(client, _API + "/x/player/wbi/v2", headers=self.headers, params=params)
        if player["code"] or player["data"]["cid"] != part["cid"] or player["data"]["aid"] != video["aid"]:
            raise ValueError
        result = {"bvid": bvid, "page": page, "pages": len(pages), "cid": part["cid"]}
        tracks = player["data"]["subtitle"]["subtitles"]
        if tracks == []:
            return {**result, "status": "absent"}
        client.cookies.clear()
        for track in sorted(tracks, key=_priority):
            try:
                cues = await _download(client, track, part["duration"])
            except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
                continue
            return {**result, "status": "ready", "language": track["lan"], "cues": cues}
        raise CollectorError("字幕文件暂时无法读取，请稍后重试")
