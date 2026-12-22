"""在线（真实）节目列表与播放信息 —— 全程匿名可取，不需要任何账号票据。

本模块是 `catalog.py` 的"活数据"补充：`catalog.py` 复刻的是**响应结构**（本地造数据），
本模块负责**真的去腾讯拉数据**，用于填充片库 / 校验复刻结果。

===============================================================================
接口参数来源与实测状态（2026-11-27，匿名，无 token / 无 cookie / 无手机号）
===============================================================================

[1] 搜索 / 列表   —— 实测可用 (HTTP 200, ~290KB 真实数据)
    POST https://pbaccess.video.qq.com/trpc.videosearch.mobile_search.HttpMobileRecall/MbSearchHttp
    Header: Content-Type: application/json ; Origin/Referer: https://v.qq.com
    Body  : {"query":"新闻","page_num":0,"page_size":10}
    响应  : data.normalList.itemList[]  (每条含 doc / videoInfo / nestedDocs / richDocs ...)

    * 承载「节目 id + 标题 + 封面 + 简介」的那一层：
        item.doc.id            —— 11 位 **vid**（当 doc.dataType == 1，即单视频）
        item.doc.id            —— **cid**（当 doc.dataType != 1，即剧集/专辑壳）
        item.videoInfo.title   —— 标题（含 <em> 高亮标签，需剥离）
        item.videoInfo.imgUrl  —— 封面
        item.videoInfo.descrip —— 简介
        item.videoInfo.playSites[].episodeInfoList[].id —— 剧集壳里的首集 vid
    注意：原始 body 里**没有** `"vid":"` 字面量（正则 0 命中），id 只在 doc.id 里。

[2] 按 cid 取封面/分集 —— 实测可用 (HTTP 200, 1843B)
    GET https://node.video.qq.com/x/api/float_vinfo2?cid=<cid>
    响应 : {"typ":[["脱口秀"]], "nam":[[演员...]], "sell":{...},
            "c":{"title","description","pic","video_ids":[49 个 vid],
                 "clips_ids":[...], "year","type","column_id","vid"}}

[3] 播放信息      —— 实测可用 (s=o / em=0 / vl.vi[0].fn 有值)
    GET https://vv.video.qq.com/getinfo?<params>
    必需参数（顺序无关）：
        vids=<vid>        ← 注意是 **vids**（复数），不是 vid
        platform=101001   ← **关键**。网页端 web 平台号
        sdtfrom=v1010
        defnpayver=1
        otype=json
        defn=sd|hd|shd|fhd
        guid=<32 位 hex>
        tm=<unix 秒>
        charge=0
        host=v.qq.com
    返回 : QZOutputJson={...};   （需剥掉前缀与结尾分号）

    ★ 为什么必须 platform=101001：
      同一 vid 下 platform=10201 / 40201 / 11(无 sdtfrom) / 缺省 全部返回
        {"s":"f","em":85,"msg":"这个视频被外星人劫走，暂时看不了了~"}
      platform=101001（或 11 + sdtfrom=v1010）才返回 {"s":"o","em":0}。
      同时 `/getvinfo` 的 vid= 单数参数名 + platform=10201 组合**恒定** em=85，
      这是之前所有尝试失败的唯一原因。

    ★ preview 字段 = 未登录时**可播时长（秒）**，比对 vi[0].td 即可判定是否免费：
        preview >= td  → 整片免费（本模块 vip=False）
        preview <  td  → 只能试看 preview 秒（会员内容）

[4] 已排除（别再试，浪费 40 分钟）
    - 网页频道页 https://v.qq.com/channel/movie 等：JS 壳，HTML 里 0 个 vid
    - POST .../trpc.universal_backend_service.page_server_rpc.PageServer/GetPageData
        → {"ret":400,"msg":"server err"}
    - POST .../trpc.video_layout.channel_router.ChannelRouter/getChannelPage
        → {"ret":10401,"msg":"unknow error."}
    - POST .../trpc.vector_layout.page_view.PageService/getPage  → {"ret":0,"msg":""}（空）
    - GET  https://s.video.qq.com/get_playsource?id=<cid>&type=4  → WinError 10054 被 RST
    - GET  https://list.video.qq.com/fcgi-bin/list_common_cgi?...  → WinError 10054 被 RST
    - TV 端 /i-tvbin/qtv_video/get_channel_index、home_page/hp_real_waterfall
        → 返回 jce 二进制或无 vid（smali 里这些路径**只定义了常量**，
          `nb/a;->u` 等字段在 smalitv1..6 / smali5 / smali21 中均无调用点，
          真实参数拼接方在其它 dex，未能定位到必需参数集）

===============================================================================
"""
from __future__ import annotations

import asyncio
import json
import random
import re
import string
import time
import urllib.parse
from typing import Any

from . import upstream

__all__ = [
    "list_channel",
    "search",
    "get_cover",
    "check_play",
    "play_url",
    "make_guid",
    "CHANNEL_QUERY",
]

# ---------------------------------------------------------------- HTTP 常量
SEARCH_URL = ("https://pbaccess.video.qq.com/"
              "trpc.videosearch.mobile_search.HttpMobileRecall/MbSearchHttp")
FLOAT_VINFO_URL = "https://node.video.qq.com/x/api/float_vinfo2"
GETINFO_URL = "https://vv.video.qq.com/getinfo"

UA_WEB = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

_EM_RE = re.compile(r"</?em>")

#: 频道 id → 搜索关键词。MbSearchHttp 没有"频道"概念，用关键词召回等价内容。
#: 这些 id 取自带"电影/电视剧/综艺/动漫/纪录片"语义的常见腾讯频道号；
#: 未列出的 id 会抛 ValueError（宁可不做，也不瞎猜）。
CHANNEL_QUERY: dict[str, str] = {
    "100113": "电影",
    "100105": "电视剧",
    "100119": "综艺",
    "100109": "动漫",
    "100107": "纪录片",
    "100101": "新闻",
}

#: defn → 中文档位名（getinfo 响应里 vi[0] 不带 cname，用它兜底）
DEFN_LABEL = {"sd": "流畅 270P", "hd": "标清 480P", "shd": "准高清 720P",
              "fhd": "高清 1080P", "uhd": "超清 4K"}


# ---------------------------------------------------------------- 小工具
def make_guid() -> str:
    """32 位 hex 设备号（匿名够用，不绑定任何账号）。"""
    return "".join(random.choices("0123456789abcdef", k=32))


def _strip_em(s: str) -> str:
    return _EM_RE.sub("", s or "").strip()


def _http(url: str, data: bytes | None = None,
          headers: dict[str, str] | None = None, timeout: int = 25) -> tuple[int, str]:
    h = {"User-Agent": UA_WEB, "Referer": "https://v.qq.com/",
         "Accept": "*/*", "Accept-Language": "zh-CN,zh;q=0.9"}
    if headers:
        h.update(headers)
    try:
        with upstream.client(timeout=timeout, follow_redirects=True) as client:
            r = client.request("POST" if data is not None else "GET", url, content=data, headers=h)
        text = r.content.decode("utf-8", "replace")
        return r.status_code, text[:400] if r.is_error else text
    except Exception as exc:  # noqa: BLE001
        return 0, f"{type(exc).__name__}: {exc}"[:300]


def _unwrap_qz(body: str) -> dict[str, Any]:
    """剥掉 getinfo 的 `QZOutputJson=...;` 外壳。"""
    m = re.search(r"QZOutputJson\s*=\s*(\{.*\})\s*;?\s*$", body, re.S)
    raw = m.group(1) if m else body
    try:
        return json.loads(raw)
    except Exception:  # noqa: BLE001
        return {"_raw": body[:400]}


# ---------------------------------------------------------------- 归一化
def _first_episode_vid(vi: dict[str, Any]) -> str:
    """剧集壳（dataType != 1）里挖首集 vid。"""
    for key in ("playSites", "episodeSites"):
        for site in vi.get(key) or []:
            for ep in site.get("episodeInfoList") or []:
                vid = (ep.get("id") or "").strip()
                if len(vid) == 11:
                    return vid
    return ""


def _is_vip(vi: dict[str, Any]) -> bool:
    """尽力判定会员属性。

    实测 UGC/新闻/综艺片段在 MbSearchHttp 里 upayInfo / payStatus **都是空**，
    因此这里只能尽力而为；**权威判定请用 check_play() 的 preview vs td**。
    """
    for key in ("upayInfo", "pcUpayInfo"):
        node = vi.get(key)
        if isinstance(node, dict) and any(v for v in node.values()):
            # 有序字典里出现非零标记即视为收费
            for v in node.values():
                if isinstance(v, (int, float)) and v:
                    return True
                if isinstance(v, str) and v not in ("", "0"):
                    return True
    vd = vi.get("videoDoc") or {}
    pay = str(vd.get("payStatus") or "").strip()
    if pay not in ("", "0", "-1"):
        return True
    # 播放权限字段：0/空 表示可免费看
    pr = str(vi.get("playright") or "").strip()
    if pr not in ("", "0", "1"):
        return True
    return False


def _norm(vid: str = "", cid: str = "", title: str = "", vip: bool = False,
          cover: str = "", desc: str = "") -> dict[str, Any]:
    """统一节目结构（模块对外契约）。"""
    return {
        "vid": vid or "",
        "cid": cid or "",
        "title": _strip_em(title),
        "vip": bool(vip),
        "cover": cover or "",
        "desc": desc or "",
    }


def _norm_item(item: dict[str, Any]) -> dict[str, Any] | None:
    """MbSearchHttp 的 itemList[i] → 统一结构。无 videoInfo 的（聚合/推荐位）跳过。"""
    doc = item.get("doc") or {}
    vi = item.get("videoInfo")
    if not vi:
        return None
    doc_id = (doc.get("id") or "").strip()
    if not doc_id:
        return None

    if doc.get("dataType") == 1:                    # 单视频：doc.id 就是 vid
        vid, cid = doc_id, ((vi.get("videoDoc") or {}).get("cid") or "")
    else:                                           # 剧集/专辑壳：doc.id 是 cid
        vid, cid = _first_episode_vid(vi), doc_id

    cover = vi.get("imgUrl") or (vi.get("coverDoc") or {}).get("pic") or ""
    return _norm(vid=vid, cid=cid, title=vi.get("title") or "",
                 vip=_is_vip(vi), cover=cover, desc=vi.get("descrip") or "")


# ---------------------------------------------------------------- 同步实现
def _search_sync(keyword: str, page: int, page_size: int) -> list[dict[str, Any]]:
    body = json.dumps({"query": keyword, "page_num": int(page),
                       "page_size": int(page_size)},
                      ensure_ascii=False).encode("utf-8")
    status, text = _http(SEARCH_URL, data=body,
                         headers={"Content-Type": "application/json",
                                  "Origin": "https://v.qq.com"})
    if status != 200:
        raise RuntimeError(f"MbSearchHttp 失败 HTTP {status}: {text[:200]}")
    payload = json.loads(text)
    items = (((payload.get("data") or {}).get("normalList") or {})
             .get("itemList") or [])
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for it in items:
        row = _norm_item(it)
        if not row:
            continue
        key = row["vid"] or row["cid"]
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(row)
    return out


def _get_cover_sync(cid: str) -> dict[str, Any]:
    status, text = _http(f"{FLOAT_VINFO_URL}?cid={urllib.parse.quote(cid)}")
    if status != 200:
        raise RuntimeError(f"float_vinfo2 失败 HTTP {status}: {text[:200]}")
    payload = json.loads(text)
    c = payload.get("c") or {}
    vids = [v for v in (c.get("video_ids") or []) if len(v) == 11]
    clips = [v for v in (c.get("clips_ids") or []) if len(v) == 11]
    genres = [g for grp in (payload.get("typ") or []) for g in (grp or [])]
    return {
        "vid": vids[0] if vids else (clips[0] if clips else ""),
        "cid": cid,
        "title": _strip_em(c.get("title") or ""),
        "vip": False,        # float_vinfo2 不返回会员标记，需 check_play 判定
        "cover": c.get("pic") or "",
        "desc": c.get("description") or "",
        # 额外字段（不影响统一结构契约）
        "year": c.get("year") or "",
        "type": c.get("type"),
        "genres": genres,
        "vids": vids,
        "clips": clips,
    }


def _check_play_sync(vid: str, defn: str, guid: str,
                     ckey: str | None) -> dict[str, Any]:
    params = {
        "vids": vid,                 # ★ 复数
        "platform": "101001",        # ★ web 平台号，缺了就是 em=85
        "sdtfrom": "v1010",
        "defnpayver": "1",
        "otype": "json",
        "defn": defn,
        "guid": guid or make_guid(),
        "tm": str(int(time.time())),
        "charge": "0",
        "host": "v.qq.com",
    }
    if ckey:
        params["ckey"] = ckey
    url = GETINFO_URL + "?" + urllib.parse.urlencode(params)
    status, text = _http(url)
    if status != 200:
        raise RuntimeError(f"getinfo 失败 HTTP {status}: {text[:200]}")
    d = _unwrap_qz(text)

    vi_list = ((d.get("vl") or {}).get("vi") or [])
    v = vi_list[0] if vi_list else {}
    # fl.fi[] 是完整清晰度阶梯（含 cname/resolution/br），vi[0] 只有 br
    ladder = [{"defn": f.get("formatdefn"), "cname": f.get("cname"),
               "resolution": f.get("resolution"), "br": f.get("br")}
              for f in ((d.get("fl") or {}).get("fi") or [])]

    preview = int(d.get("preview") or 0)
    td = float(v.get("td") or 0) if str(v.get("td") or "").replace(".", "").isdigit() else 0.0
    free = bool(v) and (preview == 0 or preview >= td - 1)

    play = ""
    bases = [u.get("url") for u in ((v.get("ul") or {}).get("ui") or []) if u.get("url")]
    if bases and v.get("fn") and v.get("fvkey"):
        play = f"{bases[0]}{v['fn']}?vkey={v['fvkey']}"

    cname = next((x["cname"] for x in ladder if x["br"] == v.get("br")), None)
    return {
        "vid": vid,
        "s": d.get("s"),
        "em": d.get("em"),
        "msg": d.get("msg"),
        "ok": d.get("s") == "o" and bool(vi_list),
        "fn": v.get("fn") or "",
        "fvkey": v.get("fvkey") or "",
        "url": play,
        "br": v.get("br"),
        "defn": defn,
        "cname": cname or DEFN_LABEL.get(defn, ""),
        "width": v.get("vw"),
        "height": v.get("vh"),
        "duration": td,
        "preview": preview,
        "free": free,
        "cid": v.get("cid") or "",
        "title": v.get("ti") or "",
        "ladder": ladder,
        "ckey_used": bool(ckey),
        "expire_sec": v.get("ct"),
    }


# ---------------------------------------------------------------- 对外 async API
async def search(keyword: str, page: int = 0, page_size: int = 15) -> list[dict[str, Any]]:
    """按关键词取真实节目列表。

    参数来源：MbSearchHttp（见模块头 [1]）。
    返回统一结构 list[{vid,cid,title,vip,cover,desc}]，已按 vid/cid 去重。
    """
    return await asyncio.to_thread(_search_sync, keyword, page, page_size)


async def list_channel(channel_id: str = "100113", page: int = 0) -> list[dict[str, Any]]:
    """取某频道（默认 100113=电影）的真实节目列表。

    说明（实测）：腾讯没有匿名可用的"频道聚合"JSON 接口 —— 见模块头 [4] 已排除项。
    因此这里用 MbSearchHttp + 频道关键词召回等价内容（真实、可播、带 vid），
    再按频道语义过滤。channel_id 不在 CHANNEL_QUERY 里时抛 ValueError。

    如需严格"频道页瀑布流"，需要 page_context/bucketId（服务端下发的加密串），
    匿名拿不到；TV 端 get_channel_index 返回 jce 且不带 vid。
    """
    key = str(channel_id)
    if key not in CHANNEL_QUERY:
        raise ValueError(
            f"未支持的 channel_id={key!r}；已支持：{sorted(CHANNEL_QUERY)}")
    return await search(CHANNEL_QUERY[key], page=page)


async def get_cover(cid: str) -> dict[str, Any]:
    """按 cid 取剧集封面 / 简介 / 全部分集 vid。参数来源：float_vinfo2（见模块头 [2]）。"""
    return await asyncio.to_thread(_get_cover_sync, cid)


async def check_play(vid: str, defn: str = "shd",
                     guid: str | None = None, ckey: str | None = None) -> dict[str, Any]:
    """匿名拉真实播放信息（getinfo）。参数来源见模块头 [3]。

    返回 dict，关键字段：ok(s=="o" 且 vl.vi 非空)、fn、fvkey、url、br、cname、
    duration、preview、free(preview>=td)、ladder(清晰度阶梯)。

    ckey 传 None 表示纯匿名；实测**带不带 ckey 结果完全一致**（匿名上限 720P），
    见 docs/13_真实节目列表与免费节目验证.md。
    """
    return await asyncio.to_thread(_check_play_sync, vid, defn, guid or "", ckey)


def play_url(vid: str, fn: str, fvkey: str, base: str) -> str:
    """拼最终播放地址：`<cdn基址><fn>?vkey=<fvkey>`（已 HEAD 实测 200 video/mp4）。"""
    if not (fn and fvkey and base):
        return ""
    return f"{base}{fn}?vkey={fvkey}"


if __name__ == "__main__":  # 手工冒烟
    async def _main() -> None:
        rows = await list_channel("100113", 0)
        print(f"list_channel -> {len(rows)} 条")
        for r in rows[:5]:
            print("  ", r)
        hit = next((r for r in rows if r["vid"]), None)
        if hit:
            info = await check_play(hit["vid"])
            print("\ncheck_play:", {k: info[k] for k in
                                    ("s", "em", "ok", "br", "cname", "preview", "free")})

    asyncio.run(_main())
