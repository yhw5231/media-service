"""请求流水线：设备身份映射 + 客户端类型适配。

## 1. 设备身份（为什么要"换设备码"）

`getvinfo` 的 `guid` 参与两件事：
  ① ckey 生成（`TVKCKeyGenerator` → `CKeyFacade.getCKeyWithData(guid, ts, vid, …)`）；
  ② 服务端风控按 `guid` 维度计数（同一 token 从多个 guid 出现 = 账号共享特征）。

所以网关必须做到 **一个账号 = 一台固定设备**：
    账号池里的账号 → 绑定一组稳定的设备指纹（guid/devid/qimei36/model/os/sdtfrom/platform）
    → 请求时 **guid 与 ckey 同源**（都用这组），否则校验必失败

## 2. 响应侧要不要换回客户端设备码

`getvinfo` / `getvkey` 的响应里**没有设备字段**，`vkey` 只与 `vid/fn/ expire/账号` 绑定，
所以直链可以直接给客户端用，不需要改写。
但为了兼容"某些接口会回显设备信息"的情况，这里提供双向映射：

    req:  client_device ──(map_up)──►  pool_device
    resp: pool_device   ──(map_down)─►  client_device

## 3. 客户端类型适配

不同端拿到的 getvinfo 结构/字段名不同（TV 还有 `getvkey`），所以内部统一成
`NormalizedMedia` 后，按 `X-Client-Type` 渲染：

    android  → 近似手机版 getvinfo（vl.vi[] + playurl/urls）
    ios      → 同 android，但 platform 用 10202、字段命名保持
    tv       → 大屏风格（列出 vkey/vbkey 语义、多码率）
    web      → 极简（url/defn/expire，方便网页播放器）
    raw      → 原始上游结构（排障用）
"""
from __future__ import annotations

import hashlib
import re
from typing import Any

from . import identity
from .config import STREAM_URL_TTL

CLIENT_TYPES = ("android", "ios", "tv", "web", "raw")

#: 各端 platform / sdtfrom 取值（来自 docs/04 的 getvinfo 参数表）
CLIENT_PROFILE = {
    "android": {"platform": "10201", "sdtfrom": "v1010"},
    "ios": {"platform": "10202", "sdtfrom": "v1010"},
    "tv": {"platform": "10201", "sdtfrom": "v1010"},   # TV 另有 getvkey，sdtfrom 同手机
    "web": {"platform": "11", "sdtfrom": "v1011"},
    "raw": {"platform": "10201", "sdtfrom": "v1010"},
}


def detect_client(headers: dict, explicit: str = "") -> str:
    """优先显式 X-Client-Type，其次按 UA 猜。"""
    c = (explicit or headers.get("x-client-type") or "").strip().lower()
    if c in CLIENT_TYPES:
        return c
    ua = (headers.get("user-agent") or "").lower()
    # TV 客户端 UA 常见：qqlive4Android/…、AndroidTV、leanback、tvbox、OTT…
    if any(k in ua for k in ("androidtv", "leanback", "tvbox", "qqlive4android", "qqlivetv", " ott")):
        return "tv"
    if "tv" in ua:
        return "tv"
    if "iphone" in ua or "ipad" in ua or "ios" in ua:
        return "ios"
    if "mozilla" in ua and "mobile" not in ua:
        return "web"
    return "android"


# ---------------------------------------------------------------------------
# 设备身份
# ---------------------------------------------------------------------------
def account_device(account: dict) -> dict[str, Any]:
    """账号池里绑定的设备指纹（稳定，不随请求变化）。

    qimei 只从账号/身份表取，**不再用 md5(guid) 派生**：
    账号落库时的 qimei 与登录 `dev_info` 必须是同一组（docs/38）。
    """
    ident = identity.for_account(account)
    guid = str(ident.get("guid") or account.get("guid") or "")
    return {
        "guid": guid,
        "devid": str(ident.get("devid") or account.get("devid") or f"dev_{guid[:12]}"),
        "qimei36": str(ident.get("qimei36") or ""),
        "qimei16": str(ident.get("qimei16") or ""),
        "model": str(ident.get("model") or account.get("device_model") or "Replica Device").split("/")[0].strip(),
        "platform": str(ident.get("platform") or account.get("platform") or "10201"),
        "sdtfrom": str(ident.get("sdtfrom") or account.get("sdtfrom") or "v1010"),
        "owner": f"account:{account.get('id')}",
    }


def client_device(payload: dict, client_type: str) -> dict[str, Any]:
    """客户端自报的设备信息（可选，用于透传与响应回填）。"""
    dev = (payload.get("device") or {}) if isinstance(payload, dict) else {}
    guid = str(dev.get("guid") or payload.get("guid") or "").strip()
    if not guid:
        guid = hashlib.md5(f"client-{client_type}".encode()).hexdigest()
    return {
        "guid": guid,
        "devid": str(dev.get("devid") or f"dev_{guid[:12]}"),
        "model": str(dev.get("model") or "Client Device"),
        "platform": str(dev.get("platform") or CLIENT_PROFILE.get(client_type, {}).get("platform", "10201")),
        "sdtfrom": str(dev.get("sdtfrom") or CLIENT_PROFILE.get(client_type, {}).get("sdtfrom", "v1010")),
        "owner": "client",
    }


def pick_identity(account: dict, payload: dict, client_type: str, mode: str = "pool") -> dict[str, Any]:
    """决定这次上游请求用谁的身份。

    mode = "pool"   （默认/推荐）：用账号自己的固定设备 → 一个账号一台设备，最像真机
    mode = "client" （可选）    ：用客户端设备 → ckey 也会用客户端 guid 生成（仅调试/特殊场景）
    """
    pool = account_device(account)
    if mode == "client":
        cli = client_device(payload, client_type)
        known = identity.get(cli["guid"]) or {}
        # 客户端设备的 qimei 必须与客户端 guid 同源；没注册过就留空，绝不沿用账号池的 qimei。
        return {**pool, **{k: cli[k] for k in ("guid", "devid", "model", "platform", "sdtfrom")},
                "qimei36": str(known.get("qimei36") or ""),
                "qimei16": str(known.get("qimei16") or ""),
                "owner": "client", "source": "client"}
    return {**pool, "source": "pool"}


_GUID_RE = re.compile(r"[0-9a-f]{32}", re.I)


def map_response(obj: Any, mapping: dict[str, str]) -> Any:
    """响应侧双向映射：把 pool 的设备码换回客户端的（递归处理 dict/list/str）。

    `getvinfo` 响应通常没有设备字段，这里主要覆盖"回显设备信息"的接口。
    """
    if not mapping:
        return obj
    if isinstance(obj, dict):
        return {k: map_response(v, mapping) for k, v in obj.items()}
    if isinstance(obj, list):
        return [map_response(v, mapping) for v in obj]
    if isinstance(obj, str):
        out = obj
        for src, dst in mapping.items():
            if src and src in out:
                out = out.replace(src, dst)
        return out
    return obj


# ---------------------------------------------------------------------------
# 客户端类型 → 响应格式
# ---------------------------------------------------------------------------
def render(data: dict, client_type: str, trace: dict | None = None) -> dict:
    """把内部归一化结构渲染成该客户端期望的格式。

    原则：**保留归一化结构里的公共字段**（preview/duration/urls/vip_only/defn_label…），
    再按端追加该端特有的字段。不能因为渲染而丢掉信息。
    """
    ct = client_type if client_type in CLIENT_TYPES else "android"
    urls = data.get("urls") or []
    defn = data.get("defn")
    playurl = data.get("playurl")
    expire = data.get("expire_in", STREAM_URL_TTL)

    if ct == "raw":
        return {"code": 0, "msg": "ok", "data": data, "trace": trace or {}}

    # 各端共有的公共字段（原样带过去）
    common = {
        "s": "o",
        "vid": data.get("vid"),
        "cid": data.get("cid"),
        "title": data.get("title"),
        "defn": defn,
        "defnname": data.get("defn_label"),
        "defn_label": data.get("defn_label"),
        # 实际服务的档位（请求 uhd 但账号只有 fhd 时，服务端会静默降级）
        "served_defn": data.get("served_defn"),
        "served_br": data.get("served_br"),
        "playurl": playurl,
        "preview": data.get("preview"),
        "duration": data.get("duration") or 0,
        "vip_only": data.get("vip_only"),
        "category": data.get("category"),
        "year": data.get("year"),
        "episode": data.get("episode"),
        "exptime": expire,
        "expire_in": expire,
        "account": data.get("account"),
        "defn_list": data.get("defn_list") or [],
        # 完整 7 档（sd/hd/shd/fhd/hdr10/uhd/suhd）：每档带 available/requires/url。
        # 客户端要"列出所有清晰度（含 SVIP 4K）"时用这个，不要只看 defn_list。
        "all_defns": data.get("all_defns") or [],
        "qualities": data.get("qualities") or data.get("all_defns") or [],
        "four_k_defns": data.get("four_k_defns") or [],
        "available_4k": data.get("available_4k") or [],
        "svip_required": data.get("svip_required") or [],
        "has_4k": bool(data.get("has_4k")),
        # 清晰度事实（docs/49）：这个视频有哪几档 / 最高哪一档 / 为什么没给到请求档。
        # 客户端据此可以只显示真实存在的档位，而不是"后台没给就以为只有两档"。
        "max_defn": data.get("max_defn"),
        "max_label": data.get("max_label"),
        "available_defns": data.get("available_defns") or [],
        "declared_defns": data.get("declared_defns") or [],
        "defn_summary": data.get("defn_summary") or "",
        "quality_note": data.get("quality_note") or "",
        "quality_verified": bool(data.get("quality_verified")),
        "urls": [
            {"defn": u.get("defn"), "defnname": u.get("label"), "label": u.get("label"),
             "br": u.get("br"), "vh": u.get("fh"), "fn": u.get("fn"),
             "vkey": u.get("vkey"), "url": u.get("url")}
            for u in urls
        ],
    }

    if ct == "web":
        out = {
            "code": 0,
            "msg": "ok",
            "data": {
                **common,
                "url": playurl,
                "type": "hls" if ".m3u8" in (playurl or "") else "mp4",
                "expire_at": expire,
                "alternatives": [
                    {"defn": u.get("defn"), "url": u.get("url"), "label": u.get("label")}
                    for u in urls
                ],
            },
        }
    elif ct == "tv":
        out = {
            "code": 0,
            "msg": "ok",
            "data": {
                **common,
                "vkey": next((u.get("vkey") for u in urls if u.get("defn") == defn), ""),
            },
        }
    else:
        # android / ios：贴近手机版 getvinfo
        out = {
            "code": 0,
            "msg": "ok",
            "data": {
                **common,
                "vl": {"vi": [
                    {"vid": data.get("vid"), "fn": u.get("fn"), "fvkey": u.get("vkey"),
                     "url": (u.get("url") or "").split("?")[0], "br": u.get("br"),
                     "defn": u.get("defn"), "cname": u.get("label"), "vh": u.get("fh")}
                    for u in urls
                ]},
            },
        }
        if ct == "ios":
            out["data"]["platform"] = CLIENT_PROFILE["ios"]["platform"]

    if trace:
        out["trace"] = {k: trace.get(k) for k in
                        ("account_id", "strategy", "upstream", "total_ms",
                         "ckey_mode", "device_mode")}
    return out
