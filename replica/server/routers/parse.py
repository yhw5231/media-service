"""视频解析接口（分享链接 → vid/cid → 播放地址）。

原客户端并不存在一个叫"解析"的 cgi，而是一条固定的**深链路由链路**（见 docs/05）：

    SchemeRouterActivity（txvideo:// / tenvideo2:// / https://v.qq.com）  ← 注册在
        AndroidManifest 的 intent-filter：
            <data scheme="txvideo" host="v.qq.com" path="/VideoDetailActivity">
            <data scheme="https"   host="v.qq.com">
            <data scheme="https"   host="vurl.link">
            <data scheme="https"   host="vurl.qq.com">
        ▼
    VideoDetailActivity（cid, vid, isAutoPlay, expansion ...）
        ▼
    「播放源」列表：/trpc.videosearch.search_cgi.http/load_playsource_list_info
        ▼
    getvinfo（见 docs/04）  →  直链 m3u8 / mp4

本文件把这条链路复刻成显式的 REST 接口，便于后台/第三方调用。
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any
from urllib.parse import parse_qs, urlparse

from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse

from .. import (
    cache, catalog, db, gateway, parse_records, quality, quality_ladder, security,
    settings_service,
)
from ..config import DEFINITIONS, PLATFORM_PHONE, SDTFROM_PHONE, STREAM_URL_TTL

router = APIRouter()
#: 结果结构版本。改口径就 +1：旧版脏结果（单档/降档冒充）自动失效（见 `_is_live_result`）。
LIVE_PARSE_VERSION = 4


def _merge_qualities(ladder: dict[str, Any], playurls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把 `summarize().all_defns` 与逐档实测结果合并成客户端要的 7 档列表。"""
    by_probe = {p["defn"]: p for p in playurls or []}
    out: list[dict[str, Any]] = []
    for tier in ladder.get("all_defns") or []:
        p = by_probe.get(tier["defn"]) or {}
        out.append({
            **{k: tier.get(k) for k in ("defn", "label", "br", "vh", "resolution",
                                        "declared", "available", "requires", "level",
                                        "is_4k", "vip", "sb", "reason", "reason_code")},
            "url": p.get("url") or "",
            "fn": p.get("fn") or "",
            "vkey": p.get("vkey") or "",
        })
    return out


class ParseUpstreamError(RuntimeError):
    """真实解析失败，不能用演示地址代替成功结果。"""


def _ladder_score(res: dict[str, Any] | None) -> tuple[int, int, int]:
    """给一次上游响应打分：档位表里有多少档、有没有 4K、有没有真直链。

    4K 解析要跨平台对比（手机 10303 / TV 10503 / 网页 101001），
    同一个 vid 在不同平台的 `fl.fi` 可能不一样，取档位最全的那份（docs/50 §3）。
    """
    res = res or {}
    tiers = [t for t in (res.get("defn_list") or []) if isinstance(t, dict)]
    names = {(t.get("defn") or t.get("name") or "").lower() for t in tiers}
    four_k = len(names & set(quality.FOUR_K_DEFNS))
    ok = 1 if str(res.get("s")) == "o" and (res.get("items") or [{}])[0].get("playurl") else 0
    return four_k, len(names), ok

VID_RE = re.compile(r"^[a-z0-9]{11}$")
PATTERNS = [
    # https://v.qq.com/x/cover/<cid>/<vid>.html
    re.compile(r"v\.qq\.com/x/cover/(?P<cid>[a-z0-9]{8,16})/(?P<vid>[a-z0-9]{8,16})\.html"),
    # https://v.qq.com/x/cover/<cid>.html
    re.compile(r"v\.qq\.com/x/cover/(?P<cid>[a-z0-9]{8,16})"),
    # https://v.qq.com/x/page/<vid>.html
    re.compile(r"v\.qq\.com/x/page/(?P<vid>[a-z0-9]{8,16})\.html"),
    # https://m.v.qq.com/play/<vid>/<cid>.html
    re.compile(r"m\.v\.qq\.com/play/(?P<vid>[a-z0-9]{8,16})/(?P<cid>[a-z0-9]{8,16})\.html"),
    # https://m.v.qq.com/x/m/play?cid=xxx&vid=yyy
    re.compile(r"m\.v\.qq\.com/x/m/play\?(?P<query>[^\s\"'<>]+)"),
    # https://v.qq.com/x/cover/<cid>/<vid>.html 之外的老格式 /tv/<cid>/<ep>.html
    re.compile(r"v\.qq\.com/tv/(?P<cid>[a-z0-9]{8,16})/(?P<ep>\d+)\.html"),
    # 电影详情页
    re.compile(r"v\.qq\.com/detail/m/(?P<cid>[a-z0-9]{8,16})"),
    # txvideo://v.qq.com/VideoDetailActivity?cid=xxx&vid=yyy
    re.compile(r"txvideo://v\.qq\.com/VideoDetailActivity\?(?P<query>[^\s\"'<>]+)"),
    # tenvideo2://?action=1&cover_id=xxx&video_id=yyy
    re.compile(r"tenvideo2://\?(?P<query>[^\s\"'<>]+)"),
    # https://vurl.qq.com/VideoDetailActivity?cid=xxx&vid=yyy
    re.compile(r"vurl\.qq\.com/VideoDetailActivity\?(?P<query>[^\s\"'<>]+)"),
]


def extract(share_text: str) -> dict[str, Any]:
    """从任意分享文本里提取 cid / vid，并判断来源平台。"""
    text = (share_text or "").strip()
    result: dict[str, Any] = {"raw": text, "cid": "", "vid": "", "platform": "", "matched": ""}

    for pat in PATTERNS:
        m = pat.search(text)
        if not m:
            continue
        gd = m.groupdict()
        if gd.get("query"):
            q = parse_qs(gd["query"])
            vid = (q.get("vid") or q.get("video_id") or [""])[0]
            cid = (q.get("cid") or q.get("cover_id") or [""])[0]
        else:
            vid = gd.get("vid") or ""
            cid = gd.get("cid") or ""
        result.update(cid=cid, vid=vid, matched=pat.pattern[:40])
        break

    if not result["vid"] and not result["cid"]:
        # 兜底 1：整段文本就是一个 id（客户端也支持直接粘贴 vid）
        if re.fullmatch(r"[a-z0-9]{8,16}", text.lower()):
            result["vid"] = text.lower()
            result["matched"] = "bare-id"
        else:
            # 兜底 2：文本里夹着的 11 位 vid
            for cand in re.findall(r"\b([a-z0-9]{11})\b", text):
                if VID_RE.match(cand):
                    result["vid"] = cand
                    result["matched"] = "bare-vid"
                    break

    low = text.lower()
    if "txvideo" in low:
        result["platform"] = "txvideo-scheme"
    elif "tenvideo2" in low:
        result["platform"] = "tenvideo2-scheme"
    elif "vurl" in low:
        result["platform"] = "vurl"
    elif "m.v.qq.com" in low:
        result["platform"] = "m-site"
    elif "v.qq.com" in low:
        result["platform"] = "www-site"
    elif result["vid"]:
        result["platform"] = "bare"
    return result


def _resolve_catalog(cid: str, vid: str) -> dict | None:
    if vid:
        row = catalog.get_catalog_item(vid)
        if row:
            return row
    if cid:
        return db.row("SELECT * FROM catalog WHERE cid=? ORDER BY episode LIMIT 1", (cid,))
    return None


def _record_parse(
    *,
    source: str,
    share_url: str,
    platform: str,
    vid: str,
    cid: str,
    title: str,
    defn: str,
    status: str,
    cost_ms: int,
    error: str,
    result_json: str,
    ip: str,
    cache_hit: int = 0,
    cache_age: int = 0,
) -> int:
    return db.execute(
        "INSERT INTO parse_tasks(source,share_url,platform,vid,cid,title,defn,status,cost_ms,error,"
        "result_json,ip,created_at,cache_hit,cache_age)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            source,
            share_url,
            platform,
            vid,
            cid,
            title,
            defn,
            status,
            cost_ms,
            error,
            result_json,
            ip,
            db.now(),
            int(cache_hit),
            int(cache_age),
        ),
    )


async def _live_parse(
    vid: str,
    cid: str,
    defn: str,
    *,
    force: bool = False,
    strategy: str = "vip_first",
    probe_all: bool = False,
) -> dict[str, Any]:
    """用账号池解析指定清晰度，不可用时逐级向下，首个可播档即返回。

    显式传入 `probe_all=True` 时，**声明侧的所有档都会各请求一次**，把声明清晰度
    （sd/hd/shd/fhd/hdr10/uhd/suhd）的直链一次性返回给客户端（docs/50）。
    4K 两档（uhd/suhd）需要 SVIP：选号时按 `need_level=2` 优先挑 SVIP 号，
    没有 SVIP 号时仍会请求，但会被上游降档，结果按"locked/降级"如实回报。
    """
    from .. import accounts, pipeline, vinfo_phone

    candidates = quality.fallback_defns(defn)
    # 4K / HDR 档优先用 SVIP 号（level>=2）；没有就退回会员号并如实回报降级。
    need_level = quality.defn_level(defn)
    acc = None
    if need_level >= 2:
        acc = accounts.select(need_level=2, strategy=strategy)
    # 优先使用会员；访问票待续期的会员也应先续期再尝试。
    acc = acc or accounts.select(need_vip=True, strategy=strategy) or accounts.select(strategy=strategy)
    if not acc:
        raise ParseUpstreamError("网关暂不可用")
    try:
        acc2, token_state = await asyncio.to_thread(accounts.ensure_token, acc)
    except Exception as exc:  # noqa: BLE001
        raise ParseUpstreamError("账号令牌续期失败，请在账号池检查登录态") from exc
    if token_state in ("refresh_expired", "failed", "refresh_failed"):
        raise ParseUpstreamError(f"账号令牌不可用：{token_state}，请续期或重新扫码")
    acc2 = acc2 or acc

    identity = pipeline.pick_identity(acc2, {}, "android", "pool")
    account_for_upstream = {
        "guid": identity.get("guid") or acc2.get("guid") or "",
        "qimei": identity.get("qimei36") or acc2.get("qimei") or "",
        "vusession": acc2.get("vusession") or acc2.get("access_token") or "",
        "vuserid": acc2.get("vuserid") or acc2.get("uin") or "",
        # 4K/SVIP 判定：上游按账号真实等级与设备型号裁剪 fl.fi（docs/50）。
        "vip_type": acc2.get("vip_type") or 0,
        "is_vip": acc2.get("is_vip") or 0,
        "device_model": acc2.get("device_model") or "",
        "devid": acc2.get("devid") or "",
    }
    upstream_guid = identity.get("guid") or None

    async def fetch(d: str) -> dict:
        try:
            res = await vinfo_phone.getvinfo_phone(
                vid, d,
                account=account_for_upstream,
                platform=PLATFORM_PHONE,
                sdtfrom=SDTFROM_PHONE,
                guid=upstream_guid,
            )
        except Exception as exc:  # noqa: BLE001
            return {"s": "f", "msg": f"上游请求异常：{type(exc).__name__}"}
        # 4K 档（uhd/suhd）：手机平台 10303 若被降档，再试 TV 平台 10503/v6133
        # 与网页平台 101001/v1010，取 fl.fi 档位更全的那份（docs/50 §3）。
        def exact(r: dict) -> bool:
            first = (r.get("items") or [{}])[0] or {}
            actual = gateway._served_defn(r, {**first, "defn": first.get("defn") or d})
            return str(r.get("s")) == "o" and bool(first.get("playurl")) and actual == d

        if quality.defn_level(d) < 2 or exact(res):
            return res
        best = res
        for platform, sdtfrom in (("10503", "v6133"), ("101001", "v1010")):
            try:
                alt = await vinfo_phone.getvinfo_phone(
                    vid, d, account=account_for_upstream,
                    platform=platform, sdtfrom=sdtfrom, guid=upstream_guid,
                    encrypt_ver="4.2" if platform != "101001" else "2.0",
                    # 4.2 腿的 cKey 里带 appVer，请求参数必须同版本，
                    # 否则服务端回 85.-5（cKey 整型参数越界，实测见 docs/50 §3）。
                    # 两处都取系统设置，保证请求参数与 cKey 载荷一致且可运行时修改。
                    app_ver=settings_service.app_version(),
                )
            except Exception:  # noqa: BLE001
                continue
            if exact(alt):
                return alt
            if _ladder_score(alt) > _ladder_score(best):
                best = alt
        return best

    playurls = []
    observed = {}
    declared = {}
    discovered = False
    while pending := [d for d in candidates if d not in {p["defn"] for p in playurls}]:
        d = pending[0]
        res = await fetch(d) or {}
        tiers = res.get("defn_list") or []
        for tier in tiers:
            name = tier.get("defn") or tier.get("name")
            if name:
                declared[name] = tier
        candidates = quality.fallback_defns(defn, list(declared.values()))
        first = (res.get("items") or [{}])[0] or {}
        served = gateway._served_defn({"defn_list": tiers}, {**first, "defn": first.get("defn") or d})
        playable = str(res.get("s")) == "o" and bool(first.get("playurl"))
        exact = playable and served == d
        if not exact and not declared and not discovered:
            # 失败响应可能完全没有 fl.fi；单独补取元数据后再决定下一档，
            # 避免把同分辨率的中间档直接跳过去。
            discovered = True
            meta = await gateway._live_meta(vid, account_for_upstream)
            for tier in meta.get("defn_list") or []:
                name = tier.get("defn") or tier.get("name")
                if name:
                    declared[name] = tier
            candidates = quality.fallback_defns(defn, list(declared.values()))
        tier = next((t for t in tiers if (t.get("defn") or t.get("name")) == d), {})
        item = {"defn": d, "label": quality_ladder.label_of(d, tier.get("cname")),
                "br": tier.get("br"), "url": first.get("playurl") if exact else "",
                "fn": first.get("fn") if exact else "",
                "vkey": first.get("fvkey") if exact else "",
                "available": exact, "vip": str(tier.get("lmt")) == "1" or bool(DEFINITIONS.get(d, {}).get("vip"))}
        if not exact:
            item["reason_code"] = "downgraded" if playable else "upstream_error"
            lvl = quality.defn_level(d)
            hint = "（该档需要 SVIP 账号）" if lvl >= 2 else ("（该档需要 VIP 账号）" if lvl == 1 else "")
            item["reason"] = (f"上游实际下发 {served}，本档不可用{hint}" if playable else
                              f"{res.get('msg') or res.get('hint') or '上游未返回可用直链'}"
                              f"（em={res.get('em')}, exem={res.get('exem')}）")
        playurls.append(item)
        if playable and served in candidates:
            observed[served] = res
            if exact and not any(c not in {p["defn"] for p in playurls}
                                 for c in candidates[:candidates.index(d)]):
                break

    # ── 全清晰度补测（docs/50）──
    # 主循环只从请求档向下试；客户端要"所有清晰度"时，声明侧剩下的档（含更高的
    # fhd/hdr10/uhd/suhd）也要各请求一次，才能把每一档的直链一起返回。
    if probe_all and declared:
        attempted = {p["defn"] for p in playurls}
        remaining = [d for d in sorted(declared, key=lambda x: quality.tier_rank(x, declared[x]))
                     if d not in attempted]
        # 上游 fl.fi 会按登录态裁剪（VIP 号看不到 SVIP 的 4K 档）。为了"4K 到底能不能拿"
        # 有结论，付费档（fhd/hdr10/uhd/suhd）即使没被声明也直接请求一次：
        # 拿得到就是真 4K，拿不到就留下上游的降档/错误原因（docs/50 §3）。
        for d in quality.DEFN_ORDER:
            if d not in declared and d not in attempted and quality.defn_level(d) >= 1:
                remaining.append(d)
        for d in remaining:
            res = await fetch(d) or {}
            tiers = res.get("defn_list") or []
            for tier in tiers:
                name = tier.get("defn") or tier.get("name")
                if name:
                    declared.setdefault(name, tier)
            first = (res.get("items") or [{}])[0] or {}
            served_d = gateway._served_defn({"defn_list": tiers},
                                            {**first, "defn": first.get("defn") or d})
            playable = str(res.get("s")) == "o" and bool(first.get("playurl"))
            exact = playable and served_d == d
            tier = next((t for t in tiers if (t.get("defn") or t.get("name")) == d),
                        declared.get(d) or {})
            item = {"defn": d, "label": quality_ladder.label_of(d, tier.get("cname")),
                    "br": tier.get("br"), "url": first.get("playurl") if exact else "",
                    "fn": first.get("fn") if exact else "",
                    "vkey": first.get("fvkey") if exact else "",
                    "available": exact,
                    "vip": str(tier.get("lmt")) == "1" or bool(DEFINITIONS.get(d, {}).get("vip"))}
            if not exact:
                item["reason_code"] = "downgraded" if playable else "upstream_error"
                lvl = quality.defn_level(d)
                hint = "（该档需要 SVIP 账号）" if lvl >= 2 else (
                    "（该档需要 VIP 账号）" if lvl == 1 else "")
                item["reason"] = (
                    f"上游实际下发 {served_d}（同一份文件），本档不存在/无权限{hint}" if playable
                    else f"{res.get('msg') or res.get('hint') or '上游未返回可用直链'}"
                         f"（em={res.get('em')}, exem={res.get('exem')}）")
            playurls.append(item)
            if exact:
                observed[d] = res

    served = next((d for d in candidates if d in observed), "")
    if not served:
        raise ParseUpstreamError("指定清晰度及更低档位均解析失败：" + "；".join(
            f"{p['defn']}: {p.get('reason', '')}" for p in playurls))
    attempted_defns = [p["defn"] for p in playurls]
    partial = any(p.get("reason_code") == "upstream_error" for p in playurls)
    res = observed[served]
    first = res["items"][0]
    tiers = res.get("defn_list") or []
    raw = res.get("raw") or {}
    vi0 = (((raw.get("vl") or {}).get("vi")) or [{}])[0] or {}
    # 若低档直接请求失败，仍可使用高档请求中已确认归属于该低档的真实直链。
    selected_tier = declared.get(served) or {}
    selected = {"defn": served, "label": quality_ladder.label_of(served, first.get("cname") or selected_tier.get("cname")),
                "br": first.get("br"), "url": first["playurl"],
                "fn": first.get("fn") or "", "vkey": first.get("fvkey") or "",
                "available": True, "vip": str(selected_tier.get("lmt")) == "1" or bool(DEFINITIONS.get(served, {}).get("vip"))}
    playurls = [selected if p["defn"] == served else p for p in playurls]
    if not any(p["defn"] == served for p in playurls):
        playurls.append(selected)
    ladder = quality_ladder.summarize(list(declared.values()) or tiers,
                                      requested=defn, served=served, probed=playurls)
    # 客户端要的"所有清晰度"：7 档全列，每档带上真实直链或不可用原因。
    qualities = _merge_qualities(ladder, playurls)

    return {
        "playurls": playurls,
        "qualities": qualities,
        "defn_list": quality_ladder.normalize_declared(declared.values()),
        "all_defns": ladder.get("all_defns") or [],
        "four_k_defns": ladder.get("four_k_defns") or [],
        "available_4k": ladder.get("available_4k") or [],
        "svip_required": ladder.get("svip_required") or [],
        "served_defn": served,
        "max_defn": ladder.get("max_defn") or served,
        "available_defns": ladder.get("available_defns") or [],
        "defn_summary": ladder.get("defn_summary") or "",
        "quality_note": ladder.get("quality_note") or "",
        "media": {
            "vid": vid,
            "cid": cid or str(vi0.get("cid") or ""),
            "title": str(vi0.get("ti") or ""),
            "duration": float(first.get("td") or vi0.get("td") or 0),
            "defn": served,
            "preview": raw.get("preview"),
            "em": raw.get("em"),
        },
        "expire_in": int(first.get("expire_in") or first.get("ct") or STREAM_URL_TTL),
        "account_id": acc2.get("id"),
        "upstream": "phone/getvinfo",
        "quality_probe_version": LIVE_PARSE_VERSION,
        "partial": partial,
        "quality_fallback": served != candidates[0],
        "attempted_defns": attempted_defns,
    }


async def finish_parse(
    share_text: str,
    vid: str = "",
    cid: str = "",
    defn: str = "shd",
    ip: str = "",
    force: bool = False,
    probe_all: bool = False,
) -> dict[str, Any]:
    started = time.time()
    requested_defn = str(defn or "")
    try:
        defn = quality.resolve(defn, fallback="shd", allow_dynamic=True)["defn"]
    except quality.DefnError as exc:
        return {"code": 4002, "msg": str(exc), "requested_defn": requested_defn, "playurls": []}
    ex = extract(share_text) if share_text else {"cid": cid, "vid": vid, "platform": "manual"}
    vid = vid or ex["vid"]
    cid = cid or ex["cid"]
    item = _resolve_catalog(cid, vid)
    if not vid and item:
        vid = item["vid"]
    if not cid and item:
        cid = item["cid"]

    if not vid:
        cost = int((time.time() - started) * 1000)
        _record_parse(
            source=ex.get("platform", ""),
            share_url=share_text,
            platform=ex.get("platform", ""),
            vid="",
            cid=cid,
            title="",
            defn=defn,
            status="failed",
            cost_ms=cost,
            error="未识别到 vid",
            result_json="",
            ip=ip,
        )
        return {
            "code": 4004,
            "msg": "未识别到 vid，请检查链接或直接填写 vid",
            "extract": ex,
        }

    # ── 缓存优先：同一视频 + 清晰度（scope=parse）有效期内的结果直接复用 ──
    # 只认新结构（带 playurls[].available），旧版离线演示结果不再命中：
    # 那些地址指向 replica.local，会把"只有 720P"的问题藏起来。
    if not force:
        hit = cache.get("parse", vid, defn)
        if hit and _is_live_result(hit.get("data")):
            cached = dict(hit["data"])
            meta = hit["meta"]
            cached["extract"] = ex
            cached["requested_defn"] = requested_defn
            cached["quality_fallback"] = cached.get("served_defn") != defn
            cached["cached"] = True
            cached["cache"] = meta
            cached["expire_in"] = int(meta.get("expires_in") or cached.get("expire_in") or STREAM_URL_TTL)
            cached["cost_ms"] = int((time.time() - started) * 1000)
            _record_parse(
                source=ex.get("platform", "manual"),
                share_url=share_text or vid,
                platform=ex.get("platform", ""),
                vid=vid,
                cid=cid or (cached.get("media") or {}).get("cid", ""),
                title=(cached.get("media") or {}).get("title", ""),
                defn=cached.get("defn") or defn,
                status="success",
                cost_ms=cached["cost_ms"],
                error="",
                result_json=json.dumps(cached.get("playurls") or [], ensure_ascii=False),
                ip=ip,
                cache_hit=1,
                cache_age=int(meta.get("age") or 0),
            )
            return cached

    # ── 真实上游 getvinfo（带账号 Cookie），指定档不可用时逐级回退 ──
    try:
        live = await _live_parse(vid, cid, defn, force=force, probe_all=probe_all)
    except ParseUpstreamError as exc:
        cost = int((time.time() - started) * 1000)
        _record_parse(
            source=ex.get("platform", "manual"), share_url=share_text or vid,
            platform=ex.get("platform", ""), vid=vid, cid=cid, title="",
            defn=defn, status="failed", cost_ms=cost, error=str(exc),
            result_json="", ip=ip,
        )
        return {"code": 5003, "msg": str(exc), "extract": ex,
                "upstream": "phone/getvinfo", "playurls": [], "cost_ms": cost}

    if live is not None:
        media = dict(live["media"])
        cat = _resolve_catalog(cid, vid) or {}
        # 片库里有的字段（分类/年份/封面）补上；没有就用上游的
        for k in ("category", "year", "episode", "tags", "cover"):
            if cat.get(k) not in (None, ""):
                media[k] = cat[k]
        media.setdefault("title", "")
        media["title"] = media["title"] or cat.get("title") or f"视频 {vid}"
        result = {
            "code": 0,
            "msg": "ok",
            "extract": ex,
            "media": media,
            "defn": live["served_defn"],
            # 请求的档位与原值，便于客户端/排障区分"要了 fhd 实际给了 shd"
            "requested_defn": requested_defn,
            "served_defn": live["served_defn"],
            "playurls": live["playurls"],
            # 7 档全清晰度（每档带直链或不可用原因，docs/50）
            "qualities": live.get("qualities") or [],
            "all_defns": live.get("all_defns") or [],
            "four_k_defns": live.get("four_k_defns") or [],
            "available_4k": live.get("available_4k") or [],
            "svip_required": live.get("svip_required") or [],
            "defn_list": live["defn_list"],
            "max_defn": live.get("max_defn"),
            "available_defns": live.get("available_defns") or [],
            "defn_summary": live.get("defn_summary") or "",
            "quality_note": live.get("quality_note") or "",
            "suggest_defn": live["served_defn"],
            "expire_in": live["expire_in"],
            "upstream": live["upstream"],
            "account_id": live.get("account_id"),
            "quality_probe_version": live["quality_probe_version"],
            "partial": live["partial"],
            "quality_fallback": live["quality_fallback"],
            "attempted_defns": live["attempted_defns"],
            "cost_ms": int((time.time() - started) * 1000),
            "cached": False,
        }
        if not live["partial"]:
            cache.put(
                "parse", vid, result, cid=cid or media.get("cid", ""),
                title=media.get("title", ""), defn=live["served_defn"], source="parse/live",
                account_id=live.get("account_id"),
                link_expire_in=int(result["expire_in"] or STREAM_URL_TTL),
            )
        _record_parse(
            source=ex.get("platform", "manual"),
            share_url=share_text or vid,
            platform=ex.get("platform", ""),
            vid=vid,
            cid=cid,
            title=media["title"],
            defn=live["served_defn"],
            status="success",
            cost_ms=result["cost_ms"],
            error="",
            result_json=json.dumps(result["playurls"], ensure_ascii=False),
            ip=ip,
        )
        return result

def _is_live_result(data: Any) -> bool:
    """缓存里的结果能不能复用。

    只认真实上游的结果：没有 `quality_probe_version` 的旧缓存（指向 replica.local 的
    演示地址）一律不复用，避免拿假地址冒充"解析成功"。
    """
    if not isinstance(data, dict):
        return False
    if data.get("quality_probe_version") != LIVE_PARSE_VERSION or data.get("partial"):
        return False
    for p in (data.get("playurls") or []):
        if isinstance(p, dict) and "replica.local" in str(p.get("url") or ""):
            return False
    return str(data.get("upstream") or "").startswith("phone/") and any(
        p.get("available") and p.get("url") for p in data.get("playurls") or []
        if isinstance(p, dict))


@router.post("/api/v1/parse/link")
async def parse_link(request: Request):
    body = await request.json()
    share = str(body.get("share_text") or body.get("url") or body.get("text") or "")
    vid = str(body.get("vid") or "")
    cid = str(body.get("cid") or "")
    defn = str(body.get("defn") or "shd")
    if not share and not vid and not cid:
        return JSONResponse({"code": 4001, "msg": "share_text / vid / cid 至少提供一个"}, status_code=400)
    res = await finish_parse(
        share, vid, cid, defn,
        request.client.host if request.client else "",
        force=bool(body.get("force")),
        probe_all=bool(body.get("probe_all", False)),
    )
    return JSONResponse(res, status_code=200 if res.get("code") == 0 else 400)


@router.post("/api/v1/parse/clipboard")
async def parse_clipboard(request: Request):
    """等价于客户端的"剪贴板识别"（clip share recognize）。"""
    body = await request.json()
    share = str(body.get("clipboard_str") or body.get("share_text") or "")
    ex = extract(share)
    res = await finish_parse(share, ex.get("vid", ""), ex.get("cid", ""), str(body.get("defn") or "shd"),
                             request.client.host if request.client else "",
                             force=bool(body.get("force")))
    res["recognized"] = bool(ex.get("vid") or ex.get("cid"))
    return JSONResponse(res, status_code=200 if res.get("code") == 0 else 400)


@router.post("/api/v1/parse/batch")
async def parse_batch(request: Request):
    body = await request.json()
    items = body.get("items") or []
    if not isinstance(items, list) or not items:
        return JSONResponse({"code": 4001, "msg": "items 不能为空"}, status_code=400)
    out = []
    ip = request.client.host if request.client else ""
    force = bool(body.get("force"))
    for it in items[:50]:
        if isinstance(it, str):
            out.append(await finish_parse(it, defn=str(body.get("defn") or "shd"), ip=ip, force=force))
        else:
            out.append(
                await finish_parse(
                    str(it.get("share_text") or ""),
                    str(it.get("vid") or ""),
                    str(it.get("cid") or ""),
                    str(body.get("defn") or "shd"),
                    ip,
                    force=force,
                )
            )
    ok = sum(1 for x in out if x.get("code") == 0)
    return {"code": 0, "msg": f"成功 {ok}/{len(out)}", "total": len(out), "success": ok, "items": out}


@router.get("/api/v1/parse/history")
async def parse_history(request: Request, limit: int = 30):
    from .admin import _check_admin
    from .. import appusers
    token = request.headers.get("authorization", "").split(" ", 1)[-1].strip()
    clause, args = "", []
    if not _check_admin(token):
        auth = appusers.authenticate(token)
        if not auth:
            return JSONResponse({"code": 401, "msg": "请登录"}, status_code=401)
        clause = " WHERE user_id=?"
        args.append(auth["user"]["id"])
    limit = max(1, min(limit, 200))
    parse_records.purge_expired()
    rows = db.rows(
        "SELECT * FROM parse_records" + clause + " ORDER BY id DESC LIMIT ?",
        args + [limit],
    )
    return {
        "code": 0,
        "msg": "ok",
        "items": [parse_records.with_links(row) for row in rows],
        "retention_days": parse_records.retention_days(),
    }


@router.get("/api/v1/parse/playsource")
async def playsource(cid: str = "", vid: str = ""):
    """等价于 /trpc.videosearch.search_cgi.http/load_playsource_list_info。"""
    item = _resolve_catalog(cid, vid)
    if not item:
        return {"code": 0, "msg": "ok", "items": []}
    eps = db.rows("SELECT * FROM catalog WHERE cid=?", (item["cid"],))
    return {
        "code": 0,
        "msg": "ok",
        "cid": item["cid"],
        "title": item["title"],
        "items": [
            {
                "vid": e["vid"],
                "cid": e["cid"],
                "episode": e["episode"],
                "title": e["title"],
                "duration": e["duration"],
                "vip_only": e["vip_only"],
                "defs": [{"defn": k, "label": v["label"], "vip": v["vip"]} for k, v in DEFINITIONS.items()],
            }
            for e in eps
        ],
    }
