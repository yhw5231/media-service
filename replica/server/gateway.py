"""客户端网关：用账号池里保存的账号代为请求上游，并把结果归一化返回给客户端。

调用关系：

    客户端 ── X-API-Key ──► /api/v1/gateway/vinfo
                                │
                                ├─ 选号（账号等级 → 近 24h 成功率；低于 30% 不参与）
                                ├─ 校验/续期令牌（accounts.ensure_token）
                                ├─ 生成 ckey（绑定该账号的 guid，见 docs/04 §4）
                                ├─ 请求上游（vv.video.qq.com）
                                └─ 解析 → 归一化 → 回给客户端

上游请求里会带上该账号的真实身份：Authorization: Bearer <access_token> + openid/uin/
vuserid + guid + ckey，因此"是谁在请求"由账号池决定，而不是由客户端决定。
"""
from __future__ import annotations

import os as _os

import json
import os
import secrets
import time
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx

from . import upstream

from . import accounts, cache, catalog, db, playback_stats, quality, security, settings_service
from .config import (
    ACCEPT_CLIENT_CKEY,
    CKEY_ENCRYPT_VER,
    DEFINITIONS,
    GATEWAY_MODE,
    LIVE_BASE,
    LIVE_UA,
    PLATFORM_ANDROID,
    SDTFROM_ANDROID,
    PLATFORM_PHONE as PHONE_PLATFORM_CFG,
    SDTFROM_PHONE as SDTFROM_PHONE_CFG,
    STREAM_URL_TTL,
    VIP_LEVEL_LABEL,
)

STRATEGY = "vip_first"
ATTEMPTS = 3


# ---------------------------------------------------------------------------
# 路由决策：免费内容 + 免费清晰度 → 客户端直连上游；其余 → 后台代取
#
# 口径（docs/46 §8.1）：
#   * direct  = 内容本身免费**且**请求的清晰度不需要会员（`defn_level(defn) == 0`，
#               当前 DEFINITIONS 里就是 sd/hd/shd，匿名可得，实测 720P 封顶）
#               → 客户端直接请求上游，后台完全不参与；
#   * proxy   = 其余全部交给后台：会员专属内容，或免费内容但请求的清晰度需要会员
#               （fhd/uhd；判定一律读 `DEFINITIONS[defn]["level"]`，不写死档位名）。
#   "免费内容"与"免费清晰度"是**两个条件**，缺一不可——免费片的 1080P 同样要会员。
# ---------------------------------------------------------------------------
DEFN_LEVEL = {d: int(v.get("level", 0)) for d, v in DEFINITIONS.items()}


def defn_level(defn: str) -> int:
    """该清晰度本身需要的会员等级（0 = 匿名可得）。"""
    return DEFN_LEVEL.get(defn, 2 if quality.tier_rank(defn)[0] >= 2160 else 1)


def required_level(defn: str, content_vip_only: bool = False) -> int:
    """这条内容在这个档位上需要的会员等级 = max(清晰度等级, 内容等级)。"""
    lvl = defn_level(defn)
    return max(lvl, 1 if content_vip_only else 0)


def decide(vid: str, defn: str = "hd", cid: str = "", force: bool = False,
           vip_hint: bool | None = None) -> dict[str, Any]:
    """判断这次请求该"客户端直连上游"还是"后台代取"。

    两个条件同时成立才直连：**内容免费** 且 **清晰度不需要会员**。
    任一条件不满足（会员内容 / shd·fhd·uhd 清晰度）都走后台账号池。

    vip_hint：上游探测到的会员属性（`preview < td` 即会员内容），优先于本地片库。
    """
    item = catalog.get_catalog_item(vid) or {}
    content_vip = bool(item.get("vip_only")) if vip_hint is None else bool(vip_hint)
    defn_lvl = defn_level(defn)
    lvl = required_level(defn, content_vip)
    if force:
        route, reason = "proxy", "客户端显式要求走后台（force=true）"
    elif GATEWAY_MODE == "all":
        route, reason = "proxy", "网关为 all 模式：全部走后台"
    elif content_vip:
        route, reason = "proxy", f"{VIP_LEVEL_LABEL.get(lvl, 'VIP')} 专属内容：由后台账号池代取"
    elif defn_lvl > 0:
        route, reason = (
            "proxy",
            f"免费内容，但 {defn}（{DEFINITIONS.get(defn, {}).get('label', defn)}）属于"
            f"{VIP_LEVEL_LABEL.get(defn_lvl, 'VIP')} 清晰度：需要账号权限，由后台账号池代取",
        )
    else:
        route, reason = "direct", "免费内容 + 免费清晰度：客户端直接请求上游，不经过后台"
    return {
        "route": route,
        "reason": reason,
        "required_level": lvl,
        "required_label": VIP_LEVEL_LABEL.get(lvl, "免费"),
        "content_vip_only": content_vip,
        # 这次请求的档位本身是不是会员清晰度
        "defn_requires_vip": defn_lvl > 0,
        # 只有"内容免费 + 清晰度免费"才算后台完全不参与
        "backend_free": (not content_vip) and defn_lvl == 0,
        "vid": vid,
        "defn": defn,
        "cid": cid or item.get("cid", ""),
        "gateway_mode": GATEWAY_MODE,
    }


async def _resolve_free(vid: str, defn: str, account: dict | None = None) -> dict[str, Any]:
    """免费内容也走一次解析，把可播地址一并给出。

    走手机端 getvinfo（`platform=10303` + cKey），需要上游票据或匿名设备身份。

    `account`：调用方已选定的账号（可用时带上）。免费内容同样受账号权限影响——
    没有 Cookie 时上游只回 ≤720P（docs/23 §8），所以只要账号池里有可用号就用它请求，
    这样"免费片 + 会员账号"也能拿到 fhd 档位；没有账号才退回匿名（≤720P）。
    """
    import time as _t

    started = _t.time()
    from .vinfo_phone import getvinfo_phone

    try:
        res = await getvinfo_phone(vid, defn, account=account, platform=PHONE_PLATFORM,
                                   sdtfrom=PHONE_SDTFROM)
        it = (res.get("items") or [{}])[0]
        raw = res.get("raw") or {}
        return {
            "upstream": "https://vv.video.qq.com/getvinfo",
            "upstream_params": {"otype": "json", "vid": vid, "defn": defn,
                                "platform": PHONE_PLATFORM, "sdtfrom": PHONE_SDTFROM,
                                "device": 33, "encryptVer": "2.0"},
            "s": res.get("s"),
            "em": res.get("em"),
            "exem": res.get("exem"),
            "preview": raw.get("preview"),
            "duration": it.get("td"),
            "defn": it.get("defn") or defn,
            "br": it.get("br"),
            "title": it.get("title") or str((((res.get("raw") or {}).get("vl") or {}).get("vi") or [{}])[0].get("ti") or ""),
            "playurl": it.get("playurl"),
            "fn": it.get("fn"),
            "lines": it.get("lines") or [],
            "defn_list": res.get("defn_list") or [],
            "latency_ms": int((_t.time() - started) * 1000),
            "note": "手机端 getvinfo（platform=10303 + cKey, encryptVer=2.0）",
        }
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)[:200]}


def _direct_payload(vid: str, defn: str, cid: str, dec: dict, rid: str) -> dict[str, Any]:
    """免费内容 + 免费清晰度：告诉客户端"自己请求"，并给出应调用的直连接口。

    能走到这里的档位一定是免费清晰度（会员清晰度由 `decide()` 判成 proxy），
    所以这里不涉及任何"降档"话术，也不提账号池。
    """
    return {
        "code": 0,
        "msg": "免费内容 + 免费清晰度，客户端直接请求上游即可（后台未参与本次请求）",
        "request_id": rid,
        "route": dec,
        "data": None,
        "direct": {
            "owner": "client",
            "method": "GET",
            "path": "/getvinfo",
            "upstream_url": LIVE_BASE.rstrip("/") + "/getvinfo",
            "params": {"otype": "json", "vid": vid, "defn": defn, "cid": cid, "charge": 0,
                       "platform": PHONE_PLATFORM, "sdtfrom": PHONE_SDTFROM,
                       "device": 33, "encryptVer": "2.0",
                       # ⚠️ cKey 必填：缺了上游回 em=85（docs/18 §4 A1）。
                       # 匿名也需要一个 stable guid 来生成 cKey——不需要登录，但需要设备身份。
                       "cKey": "<用你的 guid + vid + platform 生成>"},
            "note": ("免费内容 + 免费清晰度：不需要登录、不需要账号池、不占后台配额；"
                     "getvinfo 仍要求 cKey（由稳定的 guid+vid+platform 生成，缺了回 em=85），"
                     "匿名可拿到 ≤720P。需要会员清晰度（fhd/uhd）时改走 /api/v1/gateway/vinfo 由后台代取。"),
        },
        "trace": {
            "account_id": None,
            "strategy": None,
            "upstream": "none",
            "total_ms": 0,
            "attempts": [],
            "decision": dec,
            "ckey_source": "free",
            "vkey_source": "free",
        },
    }


def request_id() -> str:
    return "rq_" + secrets.token_hex(8)


CKEY_MODE = os.getenv("TVK_CKEY_MODE", "auto")  # auto | native | replica
LAST_CKEY_MODE = "replica"
#: 手机端平台号 / sdtfrom：唯二能拿到 `s=o em=0` 的组合（实测，见 docs/18 §4、docs/47）。
#: 从 config 统一取，避免这里与 config 各写一份；可用 TVK_PHONE_PLATFORM 覆盖。
PHONE_PLATFORM = PHONE_PLATFORM_CFG
PHONE_SDTFROM = SDTFROM_PHONE_CFG

_TS_OFFSET = {"offset": 0, "at": 0.0}
_META_CACHE: dict[str, dict] = {}


async def _live_meta(vid: str, account: dict | None = None) -> dict:
    """探测真实节目的会员属性（**用手机端 getvinfo**，与主链路同源），缓存 10 分钟。

    为什么不用 web `getinfo`：web 端对会员内容只给 `preview=180`（试看），
    而手机端 + cKey 给 `preview = td`（全长），两者判定基准不一致会导致路由误判。

    ⚠️ 必须带登录态（account）：匿名探测拿不到会员档位，会员内容会被
    `preview < td` 误判成"免费直连"，进而让客户端绕过后台、只拿到免费清晰度。
    缓存键按「是否带登录态」区分，避免匿名结论污染会员判定（docs/23 §8）。
    """
    key = f"{vid}|{'auth' if account else 'anon'}"
    hit = _META_CACHE.get(key)
    if hit and time.time() - hit["at"] < 600:
        return hit
    try:
        from .vinfo_phone import getvinfo_phone

        acc = None
        if account:
            acc = {
                "guid": account.get("guid") or "",
                "qimei": account.get("qimei") or "",
                "vusession": account.get("vusession") or account.get("access_token") or "",
                "vuserid": account.get("vuserid") or account.get("vuid") or "",
            }
        res = await getvinfo_phone(vid, "sd", account=acc, platform=PHONE_PLATFORM,
                                   sdtfrom=PHONE_SDTFROM)
        it = (res.get("items") or [{}])[0]
        raw = res.get("raw") or {}
        td = float(it.get("td") or 0)
        prev = float(raw.get("preview") or 0)
        # 手机端能给全长 ⇒ 非会员专属；给不出（preview<td）⇒ 会员内容
        vip_only = bool(td and prev and prev < td * 0.98)
        meta = {
            "at": time.time(),
            "s": res.get("s"),
            "em": res.get("em"),
            "exem": res.get("exem"),
            "td": td,
            "preview": prev,
            "vip_only": vip_only,
            "ok": res.get("s") == "o",
            "with_account": bool(account),
            "source": "phone/getvinfo",
            # 这次探测用的是**账号视角**，`fl.fi` 就是该片源的完整档位表；
            # 直连分支也要用这份（而不是匿名请求的那份）告诉客户端「到底有哪几档」，
            # 因为匿名/登录态不全时上游会把受限档直接从表里删掉（docs/23 §8.5、docs/49）。
            "defn_list": res.get("defn_list") or [],
        }
    except Exception as exc:  # noqa: BLE001
        meta = {"at": time.time(), "vip_only": None, "ok": False,
                "error": str(exc)[:120], "source": "phone/getvinfo",
                "with_account": bool(account)}
    _META_CACHE[key] = meta
    return meta

async def server_ts() -> int:
    """用 vv.video.qq.com/checktime 校准时间（ckey 内嵌时间戳，偏差过大会被拒）。"""
    now = time.time()
    if now - _TS_OFFSET["at"] < 60:
        return int(now + _TS_OFFSET["offset"])
    try:
        async with upstream.async_client(timeout=6) as client:
            r = await client.get("https://vv.video.qq.com/checktime", params={"otype": "json"})
            txt = r.text.strip()
            import re as _re

            m = _re.search(r'"t"\s*:\s*"?(\d{9,11})', txt)
            if m:
                _TS_OFFSET["offset"] = int(m.group(1)) - now
                _TS_OFFSET["at"] = now
                return int(m.group(1))
    except Exception:  # noqa: BLE001
        pass
    _TS_OFFSET["at"] = now
    return int(now + _TS_OFFSET["offset"])


def _ckey_for(account: dict, vid: str = "", identity: dict | None = None) -> str:
    """生成 cKey。

    默认走**纯 Python**（`server.ckey_pure`：TEA-16 轮 + 自定义 base64url，与本仓库
    验证过的 native 逐字节一致；见 `tools/verify_ckey_pure.py`）。
    `TVK_CKEY_IMPL` / `TVK_CKEY_MODE` 可切到 `native`（Unicorn 模拟 .so）或 `replica`。
    """
    global LAST_CKEY_MODE
    identity = identity or {}
    guid = identity.get("guid") or account.get("guid") or "guid_unknown"
    platform = identity.get("platform") or account.get("platform") or PLATFORM_ANDROID
    try:
        from . import ckey as _ck

        key = _ck.make_ckey(
            guid, vid, platform,
            ts=_TS_OFFSET.get("ts") or None,
            encrypt_ver=CKEY_ENCRYPT_VER,
            qimei=str(identity.get("qimei36") or account.get("qimei") or ""),
            app_ver=settings_service.app_version(),
            uin=str(account.get("uin") or ""),
        )
        LAST_CKEY_MODE = _ck.LAST_BACKEND or "python"
        return key
    except Exception:  # noqa: BLE001
        LAST_CKEY_MODE = "replica"
        return security.make_ckey(guid, account.get("uin") or "", platform)


def _upstream_params(account: dict, vid: str, defn: str, cid: str = "", charge: int = 0,
                     ckey: str = "", identity: dict | None = None) -> dict[str, Any]:
    """老式 `GET /getvinfo` 参数（带 query 的 web/复刻自建上游用）。

    ⚠️ **live 上游（vv.video.qq.com）不要用这个函数**：实测 `platform=10201` 会被
    判 `em=93`（账号限制）/ 旧式 cKey 被判 `em=85.-12`（docs/18 §4、docs/20）。
    真实腾讯 upstream 请走 `_live_getinfo()`（手机端 `platform=10303` + `libckeygenerator`
    cKey，`encryptVer=2.0`），见 `docs/47`。

    这里仍然尊重账号自带的 `platform`（例如自建上游需要保持原样时），
    但**不再**把它当成 live 的手机端平台号使用。
    """
    identity = identity or {}
    # 默认 pool 模式：一个账号=一台固定设备，忽略客户端 cKey，使用账号自己的 cKey。
    # 只有显式打开 TVK_ACCEPT_CLIENT_CKEY 且 device_mode=client 时才透传客户端 cKey。
    client_ckey = ckey if (ACCEPT_CLIENT_CKEY and identity.get("source") == "client") else ""
    return {
        "otype": "json",
        "vid": vid,
        "cid": cid,
        "defn": defn,
        "defnswitch": 1,
        "charge": charge,
        "platform": identity.get("platform") or account.get("platform") or PLATFORM_ANDROID,
        "sdtfrom": identity.get("sdtfrom") or account.get("sdtfrom") or SDTFROM_ANDROID,
        "appVer": settings_service.app_version(),
        "device": 33,
        "encryptVer": CKEY_ENCRYPT_VER,
        "guid": identity.get("guid") or account.get("guid") or "",
        "devid": identity.get("devid") or account.get("devid") or "",
        "qimei": identity.get("qimei36") or "",
        "devicemodel": identity.get("model") or "",
        "openid": account.get("openid") or "",
        "uin": account.get("uin") or "",
        "vuserid": account.get("vuserid") or "",
        "viptype": int(account.get("vip_type") or 0),
        "screeninfo": "1080*2340",
        "cKey": client_ckey or _ckey_for(account, vid, identity),
        "retry": 0,
        "ipstack": 0,
        "spgzip": 1,
    }


def _headers_for(account: dict) -> dict[str, str]:
    h = {
        "User-Agent": LIVE_UA,
        "Accept": "application/json",
    }
    if account.get("access_token"):
        h["Authorization"] = "Bearer " + account["access_token"]
    if account.get("guid"):
        h["X-Guid"] = str(account["guid"])
    return h


async def _live_getinfo(account: dict, vid: str, defn: str) -> tuple[int, str, int]:
    """live 模式取流：**纯手机端** `getvinfo`（POST + form body）。

    实测打通组合（docs/19）：
        GET/POST https://vv.video.qq.com/getvinfo
            otype=json&vid&defn&defnswitch=1&charge=0
            platform=10303&sdtfrom=v5000&device=33&appVer=<当前模拟 App 版本>
            encryptVer=2.0
            cKey=<ckey_qimei.make_ckey() 240 字符>
            guid&qimei&abuserid&screeninfo&devicemodel&osver&manufacturer&viptype
        → s=o em=0 exem=0，vl.vi[0].ul.ui[0].url + fn + ?vkey=fvkey 可直接播

    历史：encryptVer>=4.x 需要 `libqimei.so:genCKey` 的 1130 字符 cKey（未复刻，服务端 85.-12）；
          2.0 腿用 `libckeygenerator.so:GenCKey`（已复刻，240 字符）→ 通过校验。

    TVK_UPSTREAM=web 时强制走 web 端 `getinfo`（仅作兜底/对照）。
    """
    import json as _json
    import os as _os
    import time as _t

    from . import vinfo_live

    started = _t.time()
    mode = _os.getenv("TVK_UPSTREAM", "phone").lower()

    if mode == "web":
        globals()["LAST_UPSTREAM"] = "web"
        params = {"otype": "json", "vids": vid, "defn": defn,
                  "platform": "101001", "sdtfrom": "v1010",
                  "appVer": settings_service.app_version()}
        headers = {"User-Agent": vinfo_live.UA, "Referer": "https://v.qq.com/"}
        tok = account.get("access_token") or ""
        if tok:
            headers["Cookie"] = (f"vqq_vusession={tok}; vqq_vuserid={account.get('vuserid') or ''}")
        async with upstream.async_client(timeout=25, follow_redirects=True) as client:
            r = await client.get("https://vv.video.qq.com/getinfo", params=params, headers=headers)
        return r.status_code, r.text, int((_t.time() - started) * 1000)

    from .vinfo_phone import getvinfo_phone

    acc = {
        "guid": account.get("guid") or "",
        "qimei": account.get("qimei") or "",
        "vusession": account.get("access_token") or "",
        "vuserid": account.get("vuserid") or "",
        # 4K 档需要按账号真实等级上报 viptype，并带上账号自己的设备型号。
        "vip_type": account.get("vip_type") or 0,
        "is_vip": account.get("is_vip") or 0,
        "device_model": account.get("device_model") or "",
        "devid": account.get("devid") or "",
    }
    res = await getvinfo_phone(
        vid, defn, account=acc,
        platform=PHONE_PLATFORM,
        sdtfrom=PHONE_SDTFROM,
        raw_response=True,
    )
    globals()["LAST_UPSTREAM"] = "phone" if res.get("s") == "o" else "phone(em=%s)" % res.get("em")
    raw = res.get("raw") or res
    return int(res.get("http_status") or 200), _json.dumps(raw, ensure_ascii=False), int((_t.time() - started) * 1000)


async def _request_upstream(path: str, params: dict, headers: dict) -> tuple[int, str, int]:
    """向真实上游发 GET，返回 (http_status, body_text, latency_ms)。"""
    started = time.time()
    async with upstream.async_client(timeout=20, follow_redirects=True) as client:
        resp = await client.get(LIVE_BASE.rstrip("/") + path, params=params, headers=headers)
    return resp.status_code, resp.text, int((time.time() - started) * 1000)


def _account_playback_failure(body: str, status: int) -> bool:
    from .vinfo_phone import _unwrap

    raw = _unwrap(body)
    if not isinstance(raw, dict):
        return False
    return playback_stats.account_failure(json.dumps(raw, ensure_ascii=False),
                                          http_status=status, em=raw.get("em"))


def _parse_vinfo(body: str) -> dict | None:
    """把上游 getvinfo 响应（JSON 或 XML）解析成统一的内部结构。"""
    try:
        data = json.loads(body)
    except Exception:
        # 上游返回 XML（otype=xml）
        import re

        def tag(name: str) -> str:
            m = re.search(rf"<{name}>(.*?)</{name}>", body, re.S)
            return m.group(1) if m else ""

        fn = tag("fn")
        if not fn:
            if tag("s") == "f":
                return {key: tag(key) for key in ("s", "em", "exem", "msg", "code")}
            return None
        data = {
            "s": tag("s") or "o",
            "vl": {"vi": [{
                "fn": fn,
                "fvkey": tag("fvkey"),
                "url": tag("url"),
                "br": tag("br"),
                "defn": tag("defn"),
                "cname": tag("cname"),
                "vh": tag("vh"),
            }]},
        }
    if not isinstance(data, dict):
        return None
    return data



def _picked_tier(vinfo: dict, requested: str = "", br: Any = None) -> dict | None:
    """从 `defn_list` 里找出**实际服务**的档位。

    依据：`defn_list` 来自上游 `fl.fi`，其 `sb=1` 的那一档就是服务端
    实际签发直链的档位（实测：请求 fhd → fhd.sb=1；
    请求 uhd 而降级 → shd.sb=1、fhd.sb=0）。

    `requested`：本次实际请求的档位。低档请求时上游会回多个 `sb=1`（sd/hd 都可用），
    此时必须按请求值取，否则会把「请求 sd」误报成「服务 hd」。
    """
    dl = (vinfo or {}).get("defn_list") or []
    # 实际文件码率优先于 sb：sb 可能同时标记多个可选档，也可能与静默降档不一致。
    matched = [x for x in dl if br is not None and x.get("br") is not None
               and str(x["br"]) == str(br)]
    if matched:
        return next((x for x in matched if (x.get("defn") or x.get("name")) == requested), matched[0])
    picked = [x for x in dl if str(x.get("sb")) == "1"]
    if not picked:
        return None
    if requested:
        exact = next((x for x in picked if str(x.get("defn") or x.get("name")) == requested), None)
        if exact:
            return exact
    return max(picked, key=lambda x: float(x.get("br") or 0))


def _served_defn(vinfo: dict, chosen: dict) -> str | None:
    t = _picked_tier(vinfo, str(chosen.get("defn") or ""), chosen.get("br"))
    if t:
        return t.get("defn") or t.get("name")
    return chosen.get("defn") or None


def _served_br(vinfo: dict, chosen: dict) -> int | None:
    t = _picked_tier(vinfo, str(chosen.get("defn") or ""), chosen.get("br"))
    if t and t.get("br"):
        return t.get("br")
    return chosen.get("br") or None


def _served_label(vinfo: dict, chosen: dict) -> str | None:
    """用上游 `cname`（带真实分辨率，如「准高清;(720P)」）做标签。"""
    t = _picked_tier(vinfo, str(chosen.get("defn") or ""), chosen.get("br"))
    if t and t.get("cname"):
        return str(t["cname"])
    return chosen.get("cname") or None


def _defn_label(defn: str) -> str:
    return catalog.DEFINITIONS.get(defn, {}).get("label", defn)


def _line_playurl(base: str, fn: str, fvkey: str) -> str:
    """CDN 入口 base + fn + vkey；已经带 query 的完整地址原样保留。"""
    if not base:
        return ""
    if "?" in base:
        return base
    if fn and fvkey:
        return f"{base}{fn}?vkey={fvkey}" if not base.endswith(fn) else f"{base}?vkey={fvkey}"
    return base


def normalize(vinfo: dict, account: dict, vid: str, defn: str, cid: str = "") -> dict[str, Any]:
    """上游原始结构 → 客户端固定格式。"""
    item = catalog.get_catalog_item(vid) or {}
    vi_list = (vinfo.get("vl") or {}).get("vi") or []
    chosen = next((x for x in vi_list if str(x.get("defn")) == defn), vi_list[0] if vi_list else {})

    urls = []
    seen_urls: set[str] = set()
    for x in vi_list:
        fn = str(x.get("fn") or "")
        fvkey = str(x.get("fvkey") or "")
        base_url = str(x.get("url") or "")
        # 优先使用归一化阶段收集的全部 CDN 线路（ul.ui[]）；旧结构/测试夹具
        # 只有单条 url/playurl 时退化为单线路。多线路是客户端测速与切换的基础。
        lines = [line for line in (x.get("lines") or []) if isinstance(line, dict)]
        if not lines:
            for u in ((x.get("ul") or {}).get("ui") or []):
                if not isinstance(u, dict):
                    continue
                entry = str(u.get("url") or "")
                if entry:
                    lines.append({
                        "url": entry,
                        "playurl": _line_playurl(entry, fn, fvkey),
                        "vt": u.get("vt"),
                    })
        if not lines:
            lines = [{
                "url": base_url,
                "playurl": x.get("playurl") or _line_playurl(base_url, fn, fvkey),
                "vt": x.get("vt"),
            }]
        for line in lines:
            entry = str(line.get("url") or "")
            playurl = str(line.get("playurl") or "") or _line_playurl(entry, fn, fvkey)
            if not playurl or playurl in seen_urls:
                continue
            seen_urls.add(playurl)
            urls.append({
                "defn": x.get("defn"),
                "label": x.get("cname") or _defn_label(str(x.get("defn"))),
                "br": x.get("br"),
                "fh": x.get("vh"),
                "fn": fn,
                "url": playurl,
                "vkey": fvkey,
                "td": x.get("td"),
                "vt": line.get("vt") if line.get("vt") is not None else x.get("vt"),
            })

    # 直链必须对应"实际选中的清晰度"，而不是列表第一项
    chosen_url = ""
    for u in urls:
        if u["defn"] == (chosen.get("defn") or defn):
            chosen_url = u["url"]
            break
    if not chosen_url and urls:
        chosen_url = urls[0]["url"]

    # 真实上游用 vi.ct 表示 vkey 有效期（秒）；实测 21600=6h。
    # 如果上游没给，再退回复刻端默认值。
    try:
        # Mock catalog 的 ct 现在也对齐 STREAM_URL_TTL；这里仍只采信 live 的 ct，
        # 避免上游字段变化被误读成 TTL。
        expire_in = int(chosen.get("expire_in") or chosen.get("ct")
                        or vinfo.get("expire_in") or STREAM_URL_TTL)
    except (TypeError, ValueError):
        expire_in = STREAM_URL_TTL

    served = _served_defn(vinfo, chosen)
    chosen_defn = chosen.get("defn") or defn
    for u in urls:
        # 同一档位的全部线路都要标成实际下发档；只改 chosen_url 会让客户端
        # 按 served_defn 过滤时只剩一条线路。
        if u["defn"] == chosen_defn and served:
            u["defn"] = served
            u["label"] = _served_label(vinfo, chosen) or _defn_label(served)
    # 阶梯事实：有哪几档 / 最高哪一档 / 为什么没给到请求的那一档（docs/50）
    from . import quality_ladder as _ql

    facts = _ql.summarize(vinfo.get("defn_list") or [], requested=defn, served=served or "")
    # 本次实际签发的档位是已证实可用的那一档（直链由上游本次返回）。summarize 在
    # 只传声明侧时把 available 留空，若此处不落账，SVIP 请求 uhd 已成功仍会得到
    # available_4k=[]、svip_required=["uhd","suhd"]，客户端/排障会误以为没拿到 4K。
    if served:
        chosen_fn = str(chosen.get("fn") or next((u.get("fn") for u in urls if u.get("defn") == served), "") or "")
        chosen_vkey = str(chosen.get("fvkey") or next((u.get("vkey") for u in urls if u.get("defn") == served), "") or "")
        for tier in list(facts.get("all_defns") or []) + list(facts.get("defn_list") or []):
            if tier.get("defn") != served:
                continue
            tier["available"] = True
            if chosen_url:
                tier["url"] = chosen_url
            if chosen_fn:
                tier["fn"] = chosen_fn
            if chosen_vkey:
                tier["vkey"] = chosen_vkey
        four_k = list(facts.get("four_k_defns") or [])
        if served in four_k:
            facts["available_4k"] = [served]
            facts["svip_required"] = [d for d in four_k if d != served]
            facts["has_4k"] = True

    return {
        "vid": vid or chosen.get("vid"),
        "cid": cid or vinfo.get("cid") or item.get("cid", ""),
        # 手机端 getvinfo 的 vi.ti 才是逐集名称；本地片库标题只作兜底。
        "title": vinfo.get("title") or chosen.get("ti") or vinfo.get("ti") or item.get("title") or f"视频 {vid}",
        "category": item.get("category", ""),
        "year": item.get("year", 0),
        "episode": item.get("episode", 1),
        # 时长优先用上游 td（真实值），片库值只兜底
        "duration": float(chosen.get("td") or vinfo.get("td")
                          or next((u.get("td") for u in urls if u.get("td")), 0)
                          or item.get("duration") or 0),
        # defn 必须等于「实际下发」的那一档：回显请求值会让客户端把 480P 标成 1080P
        "defn": served or chosen.get("defn") or defn,
        "defn_label": _served_label(vinfo, chosen) or _defn_label(defn),
        # 实际服务的档位：请求 uhd 但账号只有 fhd 时服务端会静默降级，
        # 必须让客户端知道真实拿到的是哪一档（依据 fl.fi 里 sb=1 的那档）。
        "served_defn": served,
        "served_br": _served_br(vinfo, chosen),
        "vip_only": int(vinfo.get("vip_only") or (item.get("vip_only") or 0)),
        "preview": vinfo.get("preview") or 0,
        "playurl": chosen_url,
        "urls": urls,
        "defn_list": facts["defn_list"],
        "all_defns": facts.get("all_defns") or [],
        "four_k_defns": facts.get("four_k_defns") or [],
        "available_4k": facts.get("available_4k") or [],
        "svip_required": facts.get("svip_required") or [],
        "has_4k": bool(facts.get("has_4k")),
        "tiers_detail": facts["tiers_detail"],
        "declared_defns": facts["declared_defns"],
        "available_defns": facts["available_defns"],
        "max_defn": facts["max_defn"],
        "max_label": facts["max_label"],
        "defn_summary": facts["defn_summary"],
        "quality_note": facts["quality_note"],
        "quality_verified": facts["quality_verified"],
        "expire_in": expire_in,
        "account": {
            "id": account.get("id"),
            "nick": account.get("nick"),
            "vip_type": int(account.get("vip_type") or 0),
            "is_vip": int(account.get("is_vip") or 0),
            "vip_label": (
                "SVIP" if int(account.get("vip_type") or 0) >= 2
                else ("VIP" if (int(account.get("vip_type") or 0) == 1 or int(account.get("is_vip") or 0) == 1) else "普通")
            ),
            "source": account.get("source"),
        },
    }


def _render_client(data: dict, client_type: str, client_dev: dict | None, identity_guid: str = "") -> dict:
    """把内部归一化结构渲染成客户端格式，并做响应侧设备码回映射。"""
    from . import pipeline as _pl

    # 历史免费直连缓存只存了完整 URL，补回鉴权字段供 TV/手机客户端拼接播放地址。
    data = {**data, "urls": [
        {**u, "vkey": u.get("vkey") or
         next(iter(parse_qs(urlsplit(str(u.get("url") or "")).query).get("vkey", [])), "")}
        for u in data.get("urls") or []
    ]}
    try:
        rendered = _pl.render(data, client_type, None)
        if isinstance(rendered, dict) and isinstance(rendered.get("data"), dict):
            data = rendered["data"]
    except Exception:
        pass
    if client_dev and client_dev.get("guid") and identity_guid \
            and client_dev["guid"] != identity_guid:
        try:
            data = _pl.map_response(data, {str(identity_guid): str(client_dev["guid"])})
        except Exception:
            pass
    return data


def _cached_gateway_result(
    *,
    vid: str,
    defn: str,
    cid: str,
    dec: dict,
    hit: dict,
    rid: str,
    started: float,
    client_type: str,
    client_dev: dict | None,
    api_key_id: int | None,
    app_user_id: int | None,
    device_id: str,
    ip: str,
) -> dict[str, Any]:
    """缓存命中的网关响应：跳过选号/续期/上游，只做渲染与日志。"""
    meta = hit.get("meta") or {}
    data = dict(hit.get("data") or {})
    # 缓存剩余时间比原始 expire_in 更准，避免客户端以为还有完整 2 小时
    if meta.get("expires_in") is not None:
        data["expire_in"] = meta["expires_in"]
    data = _render_client(data, client_type, client_dev)
    account = data.get("account") or {}
    account_id = account.get("id") or meta.get("account_id")
    total_ms = int((time.time() - started) * 1000)
    result = {
        "code": 0,
        "msg": "ok（解析缓存命中）",
        "request_id": rid,
        "route": dec,
        "client_type": client_type,
        "cached": True,
        "cache": meta,
        "data": data,
        "trace": {
            "account_id": account_id,
            "strategy": None,
            "token_state": "cache",
            "upstream": "cache",
            "latency_ms": 0,
            "total_ms": total_ms,
            "attempts": [],
            "decision": dec,
            "cache": "hit",
            "cache_age": meta.get("age"),
            "cache_expires_in": meta.get("expires_in"),
            "ckey_source": "cache",
            "vkey_source": "cache",
            "app_user_id": app_user_id,
            "device_id": device_id,
        },
    }
    _log(
        rid, account_id, "vinfo", vid, "success", total_ms, "", {"cache": meta}, data,
        api_key_id=api_key_id, app_user_id=app_user_id, device_id=device_id, ip=ip,
        upstream="cache",
    )
    return result


async def call_vinfo(
    vid: str,
    defn: str = "shd",
    cid: str = "",
    charge: int = 0,
    strategy: str | None = None,
    exclude: set[int] | None = None,
    api_key_id: int | None = None,
    ip: str = "",
    force: bool = False,
    ckey: str = "",
    client_type: str = "android",
    device_mode: str = "pool",
    client_dev: dict | None = None,
    app_user: dict | None = None,
    device_id: str = "",
    probe_all: bool = False,
) -> dict[str, Any]:
    """优先请求指定档，失败或被静默降档时逐级向下，找到可播档即停止。

    `probe_all=True` 时再把声明侧剩下的档（含更高的 fhd/hdr10/uhd/suhd）各取一次，
    把每一档的直链一起写进 `data.all_defns`（docs/50）。默认关闭以省上游请求。
    """
    candidates = quality.fallback_defns(defn)
    started = time.time()
    quality_attempts = []
    observed = {}
    declared = {}
    result: dict[str, Any] = {}
    while pending := [d for d in candidates if d not in {a["defn"] for a in quality_attempts}]:
        candidate = pending[0]
        result = await _call_vinfo_once(
            vid, candidate, cid, charge=charge, strategy=strategy,
            exclude=set(exclude or ()), api_key_id=api_key_id, ip=ip,
            force=force, ckey=ckey, client_type=client_type,
            device_mode=device_mode, client_dev=client_dev,
            app_user=app_user, device_id=device_id,
        )
        data = result.get("data") or {}
        for tier in data.get("defn_list") or (result.get("trace") or {}).get("defn_list") or []:
            name = tier.get("defn") or tier.get("name")
            if name:
                declared[name] = tier
        candidates = quality.fallback_defns(defn, list(declared.values()))
        served = data.get("served_defn") or data.get("defn") or ""
        playable = result.get("code") == 0 and bool(data.get("playurl"))
        quality_attempts.append({
            "defn": candidate, "served_defn": served,
            "result": ("ok" if playable and served == candidate else
                       "downgraded" if playable else "unavailable"),
            "msg": result.get("msg") or "",
        })
        if playable and served in candidates:
            observed[served] = result
            if served == candidate and not any(c not in {a["defn"] for a in quality_attempts}
                                                for c in candidates[:candidates.index(candidate)]):
                break
    else:
        if not observed and result.get("code") == 0:
            result = {**result, "code": 5003, "msg": "指定清晰度及更低档位均未返回可用直链",
                      "data": None}
    result = next((observed[d] for d in candidates if d in observed), result)

    data = result.get("data")
    served = (data or {}).get("served_defn") or (data or {}).get("defn") or ""

    # 原始请求档的降级说明：主循环最后选中的是"实际服务档"那一次尝试，
    # 它内部的 quality_note 是按实际档（如 fhd）生成的，等于没有说明。
    # 这里按**用户请求的档**重算一次，保证请求 4K 却拿到 1080P 时响应里
    # 明确写出原因（而不是空字符串让客户端误以为没有降级）。
    if isinstance(data, dict) and served and served != defn:
        from . import quality_ladder as _ql_note

        _note_tiers = list(declared.values()) or (data.get("defn_list") or [])
        _note_facts = _ql_note.summarize(_note_tiers, requested=defn, served=served)
        _note = str(_note_facts.get("quality_note") or "")
        if quality.defn_level(defn) >= 2 and "SVIP" not in _note:
            _note = (_note + "；" if _note else "") + (
                f"{defn} 属于 SVIP 4K 档：需要账号池中有效的 SVIP 账号"
                "登录态具备 4K 权益，且该片源提供 4K"
            )
        if _note:
            data["quality_note"] = _note
        data["requested_defn"] = str(defn)
        data["quality_fallback"] = True
        result["quality_note"] = data.get("quality_note", "")
    echo = {"requested_defn": str(defn),
            "quality_fallback": bool(served and served != candidates[0]),
            "attempted_defns": [a["defn"] for a in quality_attempts]}
    result.update(echo)
    if isinstance(data, dict):
        data.update(echo)
    trace = result.setdefault("trace", {})
    trace.update(echo)
    trace["quality_attempts"] = quality_attempts
    trace["total_ms"] = int((time.time() - started) * 1000)

    # ── 全清晰度补测（docs/50）：把没请求过的声明档也取一次，填进 all_defns ──
    if isinstance(data, dict):
        # 主循环已经试过的档（含实际服务的 served 档）先回填，避免 all_defns 里
        # 出现"served=fhd 但 fhd.available=None、没有 url"的自相矛盾。
        served_url = data.get("playurl") or ""
        att = {a["defn"]: a for a in quality_attempts}
        for tier in data.get("all_defns") or []:
            d = tier.get("defn")
            if d == served and served_url:
                tier["available"] = True
                tier["url"] = served_url
            elif d in att:
                ok = att[d]["result"] == "ok"
                tier["available"] = ok
                if not ok:
                    tier.setdefault("reason", att[d].get("msg") or
                                    f"上游实际下发 {att[d].get('served_defn') or '未知档'}")
    if probe_all and isinstance(data, dict) and declared:
        attempted = {a["defn"] for a in quality_attempts}
        remaining = [d for d in sorted(declared, key=lambda x: quality.tier_rank(x, declared[x]))
                     if d not in attempted]
        # 上游 fl.fi 会按登录态裁剪（普通 VIP 号看不到 SVIP 的 4K 档）。全量探测时
        # 对未声明的付费档（fhd/hdr10/uhd/suhd）也各试一次：拿得到就是真 4K，
        # 拿不到就如实记录降级/无权限原因，而不是因为"没声明"直接当成不存在。
        for d in quality.DEFN_ORDER:
            if d not in declared and d not in attempted and quality.defn_level(d) >= 1:
                remaining.append(d)
        extra: dict[str, dict[str, Any]] = {}
        for d in remaining:
            r = await _call_vinfo_once(
                vid, d, cid, charge=charge, strategy=strategy,
                exclude=set(exclude or ()), api_key_id=api_key_id, ip=ip,
                force=force, ckey=ckey, client_type=client_type,
                device_mode=device_mode, client_dev=client_dev,
                app_user=app_user, device_id=device_id,
            )
            dd = r.get("data") or {}
            ok = bool(dd.get("playurl")) and (dd.get("served_defn") or dd.get("defn")) == d
            extra[d] = {
                "url": dd.get("playurl") or "" if ok else "",
                "fn": next((u.get("fn") for u in (dd.get("urls") or [])
                            if u.get("defn") == d), ""),
                "vkey": next((u.get("vkey") for u in (dd.get("urls") or [])
                              if u.get("defn") == d), ""),
                "available": ok,
                "reason": "" if ok else (dd.get("quality_note") or r.get("msg") or "上游未返回该档直链"),
            }
        for tier in data.get("all_defns") or []:
            e = extra.get(tier.get("defn"))
            if not e:
                continue
            tier["url"] = e["url"]
            tier["fn"] = e["fn"]
            tier["vkey"] = e["vkey"]
            tier["available"] = e["available"]
            if e["reason"]:
                tier.setdefault("reason", e["reason"])
        # 全量探测可能真的拿到了 4K：同步刷新 4K 事实字段，供客户端/排障直接读取。
        _all = data.get("all_defns") or []
        _four_k = [t.get("defn") for t in _all if t.get("is_4k")]
        _avail_4k = [t.get("defn") for t in _all if t.get("is_4k") and t.get("available") is True]
        data["four_k_defns"] = _four_k
        data["available_4k"] = _avail_4k
        data["svip_required"] = [d for d in _four_k if d not in _avail_4k]
        data["has_4k"] = bool(_avail_4k)
        trace["probe_all"] = [{"defn": d, **v} for d, v in extra.items()]
    return result


async def _call_vinfo_once(
    vid: str,
    defn: str = "shd",
    cid: str = "",
    charge: int = 0,
    strategy: str | None = None,
    exclude: set[int] | None = None,
    api_key_id: int | None = None,
    ip: str = "",
    force: bool = False,
    ckey: str = "",
    client_type: str = "android",
    device_mode: str = "pool",
    client_dev: dict | None = None,
    app_user: dict | None = None,
    device_id: str = "",
) -> dict[str, Any]:
    """路由决策 → 选号 → 续期 → 上游请求 → 归一化。

    "免费内容 + 免费清晰度"直接返回 `route=direct`，客户端自己请求上游，
    **完全不碰账号池**；其余（会员内容，或免费内容但请求会员清晰度）才用账号池代取。
    失败自动换号重试（最多 ATTEMPTS 次）。
    """
    strategy = strategy or STRATEGY
    exclude = exclude or set()
    attempts: list[dict] = []
    last_error = ""
    rid = request_id()
    started = time.time()
    app_user_id = int(app_user["id"]) if app_user else None

    _TS_OFFSET["ts"] = await server_ts()
    vip_hint = None
    meta: dict[str, Any] = {}
    # 需要判断内容会员属性的只有 live；探测必须带登录态，否则会员内容会被判成免费。
    # 内容是否会员是"内容属性、与该客户端无关"，所以探测可以借用池里的号；
    # 但这只是判定，不会拿这个号替客户端代取（直连分支见下）。
    _probe_acc = accounts.select(strategy=strategy)
    _probe_acc2 = None
    if _probe_acc:
        try:
            _probe_acc2, _ = accounts.ensure_token(_probe_acc)
        except Exception:  # noqa: BLE001
            _probe_acc2 = _probe_acc
    meta = await _live_meta(vid, _probe_acc2 or _probe_acc)
    vip_hint = meta.get("vip_only")
    dec = decide(vid, defn, cid, force=force, vip_hint=vip_hint)
    if dec["route"] == "direct":
        # 免费内容 + 免费清晰度：缓存命中直接返回，不再请求上游
        if not force:
            hit = cache.get("free", vid, defn)
            if hit and isinstance(hit.get("data"), dict):
                payload = _direct_payload(vid, defn, cid, dec, rid)
                payload["msg"] = "免费内容 + 免费清晰度（解析缓存命中，后台未参与本次请求）"
                cached_data = {**hit["data"], "expire_in": hit["meta"].get("expires_in", STREAM_URL_TTL)}
                payload["data"] = _render_client(cached_data, client_type, client_dev)
                payload["resolved"] = hit["data"]
                payload["cached"] = True
                payload["cache"] = hit["meta"]
                payload["trace"]["cache"] = "hit"
                payload["trace"]["cache_age"] = hit["meta"].get("age")
                payload["trace"]["cache_expires_in"] = hit["meta"].get("expires_in")
                payload["trace"]["total_ms"] = int((time.time() - started) * 1000)
                _log(
                    rid, None, "vinfo", vid, "success", payload["trace"]["total_ms"],
                    "", {"cache": hit["meta"]}, payload["data"],
                    api_key_id=api_key_id, app_user_id=app_user_id,
                    device_id=device_id, ip=ip, upstream="cache",
                )
                return payload

        payload = _direct_payload(vid, defn, cid, dec, rid)
        # 直连分支**不许**向账号池借号：这条路径的存在意义就是"后台连不上也能看免费资源"。
        # 能走到这里说明内容免费且清晰度免费，匿名 + cKey 就能出流，
        # 用不着也不允许用后台账号（以前会从池里随手挑号要高清档，等于 direct 也依赖后台）。
        resolved = await _resolve_free(vid, defn, None)
        payload["resolved"] = resolved
        # 实际下发的档位以 fl.fi 里 sb=1 的最高档为准：请求 fhd 但账号无权限时
        # 上游会静默降级，回显"请求值"会让客户端误以为拿到了 1080P。
        _served = _served_defn(resolved, {"defn": resolved.get("defn") or defn,
                                         "br": resolved.get("br")})
        # 阶梯用**账号视角**那份（`_live_meta` 刚刚已经为判定会员属性请求过同一个视频，
        # 这里只是复用它的 fl.fi，不额外借号、不额外请求）：匿名视角会漏掉受限档，
        # 客户端据此只能显示 240P/480P，看起来像"这个视频只有两档"（docs/49）。
        from . import quality_ladder as _ql

        _ladder_src = (meta.get("defn_list") if isinstance(meta, dict) else None) \
            or resolved.get("defn_list") or []
        _facts = _ql.summarize(_ladder_src, requested=defn, served=_served or "")
        payload["trace"]["defn_list"] = _ladder_src
        # 与 proxy 分支保持一致的 data 结构，方便客户端统一处理
        if resolved.get("playurl"):
            payload["data"] = {
                "s": resolved.get("s"),
                "vid": vid,
                "cid": cid or (catalog.get_catalog_item(vid) or {}).get("cid", ""),
                "title": resolved.get("title") or (catalog.get_catalog_item(vid) or {}).get("title") or f"视频 {vid}",
                # 只回显「实际下发」的档位，请求值放 requested_defn（由路由层补）
                "defn": _served or resolved.get("defn") or defn,
                "defn_label": (catalog.DEFINITIONS.get(_served or defn) or {}).get("label", defn),
                "served_defn": _served,
                "served_br": resolved.get("br"),
                "playurl": resolved.get("playurl"),
                "fn": resolved.get("fn"),
                "br": resolved.get("br"),
                "preview": resolved.get("preview"),
                "duration": resolved.get("duration") or 0,
                "em": resolved.get("em"),
                "exem": resolved.get("exem"),
                "vip_only": 0,
                "expire_in": STREAM_URL_TTL,
                "urls": [{
                    "defn": _served or resolved.get("defn") or defn,
                    "label": (catalog.DEFINITIONS.get(_served or defn) or {}).get("label", defn),
                    "url": line.get("playurl") or resolved.get("playurl"),
                    "fn": resolved.get("fn"),
                    "br": resolved.get("br"),
                    "td": resolved.get("duration"),
                } for line in (resolved.get("lines") or [{"playurl": resolved.get("playurl")}])],
                "defn_list": _facts["defn_list"],
                "tiers_detail": _facts["tiers_detail"],
                "declared_defns": _facts["declared_defns"],
                "available_defns": _facts["available_defns"],
                "max_defn": _facts["max_defn"],
                "max_label": _facts["max_label"],
                "defn_summary": _facts["defn_summary"],
                "quality_note": _facts["quality_note"],
                "quality_verified": _facts["quality_verified"],
            }
            cache.put(
                "free", vid, payload["data"],
                cid=cid or (catalog.get_catalog_item(vid) or {}).get("cid", ""),
                title=(catalog.get_catalog_item(vid) or {}).get("title", ""),
                # 按「实际下发」的档缓存：降档结果不能冒充请求档，否则 4 小时内
                # 所有请求都被这份降档结果糊住（docs/49）。
                defn=_served or defn, source="free",
                link_expire_in=int(payload["data"].get("expire_in") or STREAM_URL_TTL),
            )
        payload["cached"] = False
        if isinstance(payload.get("data"), dict):
            payload["data"] = _render_client(payload["data"], client_type, client_dev)
        payload["trace"]["total_ms"] = int((time.time() - started) * 1000)
        return payload

    # VIP/SVIP 内容：先看网关缓存，命中就不用再选号/续期/请求上游
    if not force:
        hit = cache.get("gateway", vid, defn)
        if hit and isinstance(hit.get("data"), dict):
            # 缓存键必须是实际下发档。旧版本/异常写入可能把降档结果存在请求档名下
            # （键 uhd、内容却是 fhd），命中后会让 4K 请求永远拿到 1080P。
            # 这类记录不再复用，交给下面的实时取流按实际档位重写缓存。
            cached_served = str(hit["data"].get("served_defn") or hit["data"].get("defn") or "")
            if not cached_served or cached_served == defn:
                return _cached_gateway_result(
                    vid=vid, defn=defn, cid=cid, dec=dec, hit=hit, rid=rid,
                    started=started, client_type=client_type, client_dev=client_dev,
                    api_key_id=api_key_id, app_user_id=app_user_id,
                    device_id=device_id, ip=ip,
                )

    need_level = dec["required_level"]
    # 手机端的会员内容全长与会员清晰度是两种权限：低档全长可用普通账号，
    # fhd/4K 仍须按清晰度过滤会员资格，否则轮询可能选到普通号并静默降至 720P。
    _phone_path = str(_os.environ.get("TVK_UPSTREAM", "phone")).lower() != "web"
    quality_tiers = meta.get("defn_list") or []
    for _ in range(ATTEMPTS):
        acc = accounts.select(need_level=need_level, strategy=strategy, exclude=exclude,
                              proxy_only=not _phone_path or defn_level(defn) > 0)
        if not acc:
            # 区分"池里没有可用账号"和"没有对应等级账号"：4K 请求若池里没有
            # SVIP 号，不能悄悄降级成 VIP 号还让调用方以为拿的是 4K。
            tier_label = "SVIP" if need_level >= 2 else ("VIP" if need_level >= 1 else "")
            last_error = (f"账号池没有可用的 {tier_label} 账号，无法取得 {defn} 清晰度"
                          if tier_label else "网关暂不可用")
            break
        exclude.add(acc["id"])
        acc2, token_state = accounts.ensure_token(acc)
        if token_state in ("refresh_failed", "transient"):
            # 续期请求失败（网络/上游临时故障）：这个号现在用不了，但**不要**扣健康度，
            # 否则一次网络抖动就会把整池账号一个个停用。定时保活会继续重试。
            attempts.append({"account_id": acc["id"], "result": "refresh_failed",
                             "detail": str((acc2 or {}).get("last_error") or "")})
            last_error = "账号令牌续期失败（稍后自动重试）"
            accounts.mark_fail(acc["id"], last_error, account_related=False)
            continue
        if token_state in ("refresh_expired", "failed"):
            attempts.append({"account_id": acc["id"], "result": token_state})
            last_error = "账号令牌不可用"
            accounts.mark_fail(acc["id"], last_error, account_related=True)
            continue

        from . import pipeline

        identity = pipeline.pick_identity(acc2, {"device": client_dev or {}}, client_type, device_mode)
        params = _upstream_params(acc2, vid, defn, cid, charge, ckey, identity)
        try:
            status, body, latency = await _live_getinfo(acc2, vid, defn)
        except Exception as exc:  # noqa: BLE001
            attempts.append({"account_id": acc["id"], "result": f"网络异常: {exc}"})
            last_error = f"上游请求异常：{exc}"
            accounts.mark_fail(acc["id"], last_error, account_related=False)
            continue

        parsed = _parse_vinfo(body)
        if _os.getenv("TVK_UPSTREAM", "phone").lower() != "web":
            # 手机端：直接用 vinfo_phone 的归一化结构（地址在 ul.ui[0].url）
            from . import vinfo_phone as _vp

            _raw_d = _vp._unwrap(body)
            _norm = _vp._items(_raw_d)
            quality_tiers = _vp._defn_list(_raw_d) or quality_tiers
            if _norm:
                parsed = {
                    "s": "o",
                    "em": _raw_d.get("em"),
                    "title": str(_norm[0].get("title") or ""),
                    "preview": _raw_d.get("preview"),
                    "defn_list": _vp._defn_list(_raw_d),
                    "vl": {"vi": [{
                        "vid": it.get("vid"), "fn": it.get("fn"), "fvkey": it.get("fvkey"),
                        "url": it.get("url"), "br": it.get("br"),
                        "defn": it.get("defn") or defn, "cname": it.get("cname"),
                        "vh": it.get("vh"), "wh": it.get("wh"),
                        "td": it.get("td"), "preview": _raw_d.get("preview"),
                        "ct": it.get("ct"), "expire_in": it.get("expire_in"),
                        "playurl": it.get("playurl"),
                        "lines": it.get("lines") or [],
                    } for it in _norm]},
                }
        if not parsed:
            from . import vinfo_live

            live_norm = vinfo_live.normalize(vinfo_live._unwrap(body))
            if live_norm.get("items"):
                parsed = {
                    "s": "o",
                    "em": live_norm.get("em"),
                    "title": live_norm.get("title") or "",
                    "preview": live_norm.get("preview"),
                    "vl": {"vi": [{
                        "vid": it.get("vid"), "fn": it.get("fn"), "fvkey": it.get("fvkey"),
                        "url": it.get("url"), "br": it.get("br"), "defn": it.get("defn") or defn,
                        "cname": it.get("cname"), "vh": it.get("vh"), "playurl": it.get("playurl"),
                        "ct": it.get("ct"), "expire_in": it.get("expire_in"),
                        "lines": it.get("lines") or [],
                    } for it in live_norm["items"]]},
                }
        if status != 200 or not parsed or parsed.get("s") not in ("o", None):
            em = (parsed or {}).get("em")
            msg = (parsed or {}).get("msg") or body[:160]
            last_error = f"上游返回失败（HTTP {status}, em={em}）：{msg}"
            attempts.append({"account_id": acc["id"], "result": "upstream_failed", "detail": last_error})
            # 上游已声明完整阶梯且没有请求档时，换账号无法补出片源，不扣账号健康度。
            if quality_tiers and defn not in {t.get("defn") or t.get("name") for t in quality_tiers}:
                accounts.mark_fail(acc["id"], last_error, account_related=False)
                break
            accounts.mark_fail(acc["id"], last_error,
                               account_related=_account_playback_failure(body, status))
            continue

        data = normalize(parsed, acc2, vid, defn, cid)
        if not data.get("playurl"):
            last_error = "上游未返回可用播放地址"
            attempts.append({"account_id": acc["id"], "result": "no_playurl"})
            accounts.mark_fail(acc["id"], last_error,
                               account_related=_account_playback_failure(body, status))
            continue
        accounts.mark_success(acc["id"])
        attempts.append({"account_id": acc["id"], "result": "ok", "latency_ms": latency})

        # 缓存「归一化后的内部结构」，而不是渲染后的客户端格式：
        # 同一个视频可以按不同 client_type 渲染，缓存只存一份。
        # key 用**实际下发**的档：请求 fhd 却只给到 hd 时，按 fhd 存会让下次
        # fhd 请求直接拿到 480P，客户端就再也看不到高档（docs/49）。
        cache.put(
            "gateway", vid, data,
            cid=cid or data.get("cid", ""),
            title=data.get("title", ""),
            defn=data.get("served_defn") or defn,
            source="gateway",
            account_id=acc["id"],
            link_expire_in=int(data.get("expire_in") or STREAM_URL_TTL),
        )

        # ── 客户端类型适配 + 响应侧设备码回映射 ──
        data = _render_client(data, client_type, client_dev, identity.get("guid") or "")

        result = {
            "code": 0,
            "msg": "ok",
            "request_id": rid,
            "route": dec,
            "client_type": client_type,
            "cached": False,
            "data": data,
            "trace": {
                "account_id": acc["id"],
                "strategy": strategy,
                "token_state": token_state,
                "upstream": "live",
                "latency_ms": latency,
                "total_ms": int((time.time() - started) * 1000),
                "attempts": attempts,
                "decision": dec,
                "cache": "miss",
                "ckey_mode": LAST_CKEY_MODE,
                # 真正用于上游请求的 cKey 来源：live 手机端固定用账号池；
                # 特殊 device_mode=client 时可能是客户端提供。
                "ckey_source": ("client" if (ACCEPT_CLIENT_CKEY and ckey
                                and identity.get("source") == "client") else "pool"),
                "vkey_source": "upstream",
                "upstream_api": globals().get("LAST_UPSTREAM", "?"),
                "device_mode": device_mode,
                "client_type": client_type,
                "app_user_id": app_user_id,
                "device_id": device_id,
                "upstream_device": {k: identity.get(k) for k in ("guid", "devid", "platform", "sdtfrom", "model")},
                "client_device": client_dev or {},
                "content_vip": dec.get("content_vip_only"),
                "device_rewritten": bool(client_dev and client_dev.get("guid")
                                         and client_dev.get("guid") != identity.get("guid")),
            },
        }
        _log(rid, acc["id"], "vinfo", vid, "success", latency, last_error="", req=params, resp=data,
             api_key_id=api_key_id, app_user_id=app_user_id, device_id=device_id, ip=ip)
        return result

    result = {
        "code": 5003 if attempts else 5002,
        "msg": last_error or "网关暂不可用",
        "request_id": rid,
        "route": dec,
        "data": None,
        "trace": {
            "account_id": None,
            "strategy": strategy,
            "upstream": "live",
            "total_ms": int((time.time() - started) * 1000),
            "attempts": attempts,
            "decision": dec,
            "cache": "miss",
            "ckey_mode": LAST_CKEY_MODE,
            "defn_list": quality_tiers,
            "app_user_id": app_user_id,
            "device_id": device_id,
        },
    }
    _log(rid, None, "vinfo", vid, "failed", int((time.time() - started) * 1000), last_error, {}, {},
         api_key_id=api_key_id, app_user_id=app_user_id, device_id=device_id, ip=ip)
    return result


async def call_with_account(account: dict, vid: str, defn: str = "hd", cid: str = "") -> dict[str, Any]:
    """只用指定账号跑一次上游请求（用于后台"单号测活"）。

    ⚠️ 以前这里直接走 `_upstream_params` + `_request_upstream`，也就是老式
    `platform=10201` + 旧 cKey 的请求：对真实腾讯上游必然是 `em=85.-12` / `em=93`，
    所以「账号测活」永远失败、还把账号健康度一路扣到停用。
    现在与主链路 `call_vinfo` 保持一致：live 下走 `_live_getinfo()`（手机端 10303）。
    """
    rid = request_id()
    started = time.time()
    acc, token_state = accounts.ensure_token(account)
    if token_state in ("failed", "refresh_expired", "refresh_failed", "transient"):
        reason = str((acc or {}).get("last_error") or token_state)
        accounts.mark_fail(account["id"], reason,
                           account_related=token_state in ("failed", "refresh_expired"))
        _log(rid, (acc or {}).get("id"), "vinfo", vid, "failed", 0, reason, {}, {})
        return {"code": 5003, "msg": f"账号令牌不可用：{reason}", "request_id": rid,
                "data": None,
                "trace": {"account_id": (acc or {}).get("id"), "token_state": token_state}}

    live_phone = str(os.getenv("TVK_UPSTREAM", "phone")).lower() != "web"
    params = _upstream_params(acc, vid, defn, cid)
    try:
        status, body, latency = await _live_getinfo(acc, vid, defn)
    except Exception as exc:  # noqa: BLE001
        accounts.mark_fail(acc["id"], f"网络异常: {exc}", account_related=False)
        _log(rid, acc["id"], "vinfo", vid, "failed", int((time.time() - started) * 1000), str(exc), params, {})
        return {"code": 5003, "msg": f"上游请求异常：{exc}", "request_id": rid,
                "data": None, "trace": {"account_id": acc["id"], "token_state": token_state}}

    parsed = _parse_vinfo(body)
    if live_phone:
        # 手机端响应结构与 web 不同：用 vinfo_phone 的归一化结构（地址在 ul.ui[0].url）
        from . import vinfo_phone as _vp

        _raw_d = _vp._unwrap(body)
        _norm = _vp._items(_raw_d)
        if _norm:
            parsed = {
                "s": "o",
                "em": _raw_d.get("em"),
                "preview": _raw_d.get("preview"),
                "defn_list": _vp._defn_list(_raw_d),
                "vl": {"vi": [{
                    "vid": it.get("vid"), "fn": it.get("fn"), "fvkey": it.get("fvkey"),
                    "url": it.get("url"), "br": it.get("br"),
                    "defn": it.get("defn") or defn, "cname": it.get("cname"),
                    "vh": it.get("vh"), "wh": it.get("wh"),
                    "td": it.get("td"), "preview": _raw_d.get("preview"),
                    "ct": it.get("ct"), "expire_in": it.get("expire_in"),
                    "playurl": it.get("playurl"),
                    "lines": it.get("lines") or [],
                } for it in _norm]},
            }
    if status != 200 or not parsed or parsed.get("s") not in ("o", None):
        err = f"上游返回失败（HTTP {status}）：{(parsed or {}).get('msg') or body[:160]}"
        accounts.mark_fail(acc["id"], err, account_related=_account_playback_failure(body, status))
        _log(rid, acc["id"], "vinfo", vid, "failed", latency, err, params, {})
        return {"code": 5003, "msg": err, "request_id": rid, "data": None,
                "trace": {"account_id": acc["id"], "token_state": token_state, "latency_ms": latency}}

    data = normalize(parsed, acc, vid, defn, cid)
    if not data.get("playurl"):
        err = "上游未返回可用播放地址"
        accounts.mark_fail(acc["id"], err, account_related=_account_playback_failure(body, status))
        _log(rid, acc["id"], "vinfo", vid, "failed", latency, err, params, {})
        return {"code": 5003, "msg": err, "request_id": rid, "data": None,
                "trace": {"account_id": acc["id"], "token_state": token_state, "latency_ms": latency}}
    accounts.mark_success(acc["id"])
    _log(rid, acc["id"], "vinfo", vid, "success", latency, "", params, data)
    return {
        "code": 0,
        "msg": "ok",
        "request_id": rid,
        "data": data,
        "trace": {
            "account_id": acc["id"],
            "token_state": token_state,
            "upstream": "live",
            "latency_ms": latency,
            "attempts": [{"account_id": acc["id"], "result": "ok"}],
        },
    }


def _log(
    rid: str,
    account_id: int | None,
    action: str,
    vid: str,
    status: str,
    cost: int,
    last_error: str = "",
    req: dict | None = None,
    resp: dict | None = None,
    api_key_id: int | None = None,
    ip: str = "",
    app_user_id: int | None = None,
    device_id: str = "",
    upstream: str | None = None,
) -> None:
    try:
        db.execute(
            "INSERT INTO gateway_logs(ts,api_key_id,account_id,action,vid,status,cost_ms,upstream,"
            "error,req,resp,ip,app_user_id,device_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                db.now(),
                api_key_id,
                account_id,
                action,
                vid,
                status,
                cost,
                upstream or "live",
                (last_error or "")[:400],
                json.dumps(req or {}, ensure_ascii=False)[:1500],
                json.dumps(resp or {}, ensure_ascii=False)[:1500],
                ip,
                app_user_id,
                device_id or "",
            ),
        )
    except Exception:
        pass


def read_api_key(raw: str | None) -> dict | None:
    if not raw:
        return None
    key = db.row("SELECT * FROM api_keys WHERE key=? AND status=1", (raw.strip(),))
    if not key:
        return None
    if key["quota"] and key["used"] >= key["quota"]:
        return None
    db.execute("UPDATE api_keys SET used=used+1, last_used_at=? WHERE id=?", (db.now(), key["id"]))
    return key
