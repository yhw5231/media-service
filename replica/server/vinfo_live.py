"""真实上游取流：`/getinfo`（web 端，匿名可用）。

重要修正（见 docs/13）：
    免费内容可用的接口是     https://vv.video.qq.com/getinfo?vids=<vid>&platform=101001
    而不是客户端用的           /getvinfo?vid=<vid>&platform=10201
    后者对匿名请求返回 em=85（该类型不服务）/ em=93（平台不匹配）。

响应包一层 `QZOutputJson=…;`，播放地址 = `ul.ui[0].url + fn + "?vkey=" + fvkey`。
"""
from __future__ import annotations

import json
import re
from typing import Any

import httpx

from . import settings_service, upstream

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

DEFAULT_GUID = "0123456789abcdef0123456789abcdef"


def _unwrap(text: str) -> dict:
    t = (text or "").strip()
    m = re.match(r"^QZOutputJson=(.*);?$", t, re.S)
    if m:
        t = m.group(1)
    body = t.rstrip().rstrip(";").strip()
    try:
        return json.loads(body)
    except Exception:
        # 容错：截到最后一个 } 再试一次（有些响应尾部会拼 `{}` 之类）
        i = body.rfind("}")
        if i > 0:
            try:
                return json.loads(body[:i + 1])
            except Exception:
                pass
        return {"_raw": (text or "")[:300]}


def _playurl_for(base: str, fn: str, fvkey: str) -> str:
    if not base:
        return ""
    if "?" in base:
        return base
    if fn and fvkey:
        return f"{base}{fn}?vkey={fvkey}" if not base.endswith(fn) else f"{base}?vkey={fvkey}"
    return base


def _lines_for(x: dict, base: str, fn: str, fvkey: str) -> list[dict]:
    lines: list[dict] = []
    for u in ((x.get("ul") or {}).get("ui") or []):
        if not isinstance(u, dict):
            continue
        entry = str(u.get("url") or "")
        if not entry:
            continue
        lines.append({
            "url": entry,
            "playurl": _playurl_for(entry, fn, fvkey),
            "vt": u.get("vt"),
            "name": u.get("name"),
        })
    if not lines and base:
        lines.append({
            "url": base,
            "playurl": _playurl_for(base, fn, fvkey),
            "vt": x.get("vt"),
            "name": x.get("name"),
        })
    return lines


def normalize(raw: dict) -> dict[str, Any]:
    """把 /getinfo 的原始结构归一化。"""
    vi = ((raw.get("vl") or {}).get("vi") or [])
    if not vi:
        return {"s": raw.get("s"), "em": raw.get("em"), "msg": raw.get("msg"), "items": []}

    items = []
    for x in vi:
        base = ""
        ui = ((x.get("ul") or {}).get("ui") or [])
        if ui:
            base = str(ui[0].get("url") or "")
        if not base:
            base = str(x.get("url") or "")
        fn = str(x.get("fn") or "")
        fvkey = str(x.get("fvkey") or "")
        lines = _lines_for(x, base, fn, fvkey)
        play = lines[0]["playurl"] if lines else (str(x.get("playurl") or "") or _playurl_for(base, fn, fvkey))
        if not lines and play:
            lines = [{"url": base, "playurl": play, "vt": x.get("vt"), "name": x.get("name")}]
        items.append({
            "vid": x.get("vid"),
            "fn": fn,
            "fvkey": fvkey,
            "url": base,
            "br": x.get("br"),
            "defn": x.get("defn"),
            "cname": x.get("cname"),
            "vh": x.get("vh"),
            "wh": x.get("wh"),
            "td": x.get("td"),
            "title": str(x.get("ti") or ""),
            "preview": raw.get("preview"),
            # vi.ct = vkey 有效期（秒），实测 21600
            "ct": x.get("ct"),
            "expire_in": x.get("ct"),
            "playurl": play,
            # 全部等价 CDN 线路（ul.ui[]），供客户端测速/并行/切换。
            "lines": lines,
        })
    total = items[0].get("td") or 0
    preview = raw.get("preview") or 0
    free_full = bool(total and preview and float(preview) >= float(total) * 0.98)
    return {
        "s": raw.get("s"),
        "em": raw.get("em"),
        "msg": raw.get("msg"),
        "title": items[0].get("title") or "",
        "preview": preview,
        "td": total,
        "free_full": free_full,
        "items": items,
    }


async def getinfo(
    vid: str,
    defn: str = "sd",
    *,
    platform: str = "101001",
    sdtfrom: str = "v1010",
    guid: str = DEFAULT_GUID,
    timeout: float = 25.0,
) -> dict[str, Any]:
    """匿名取播放信息（web 端）。返回归一化结构。"""
    params = {
        "otype": "json",
        "vids": vid,
        "defn": defn,
        "platform": platform,
        "sdtfrom": sdtfrom,
        "appVer": settings_service.app_version(),
        "device": 33,
        "guid": guid,
        "ipstack": 0,
        "spport": 1,
        "spgzip": 1,
    }
    async with upstream.async_client(timeout=timeout, follow_redirects=True) as client:
        r = await client.get("https://vv.video.qq.com/getinfo", params=params,
                             headers={"User-Agent": UA, "Accept": "*/*",
                                      "Referer": "https://v.qq.com/"})
    data = _unwrap(r.text)
    out = normalize(data)
    out["http_status"] = r.status_code
    return out


def pick(items: list[dict], defn: str) -> dict:
    for it in items:
        if it.get("defn") == defn:
            return it
    return items[0] if items else {}
