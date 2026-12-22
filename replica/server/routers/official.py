"""官方客户端兼容路由（手机 / TV / iOS / PC 改包后直接打过来）。

契约见 docs/52 §11.3 / §12.3：

    GET/POST /getvinfo                      手机版、TV 版（POST 表单 + otype=xml）
    GET/POST /getvbkey                      TV 版 6h 后的 vkey 刷新
    GET/POST /getinfo                       iOS（web 形态，默认 QZOutputJson= 包裹）
    GET/POST /qyvide/client/<id>/getvinfo   TV 注入层 / PC 兼容层
    GET/POST /qyvide/getvinfo               同上（无 /client 前缀）
    GET      /qyvide/i-tvbin/app/playable   TV 注入层「按清晰度鉴权」（只打标，不阻断）

出流策略 = docs/52 §11.4 方案 A：

    * `gateway.call_vinfo()` —— 免费内容 + 免费清晰度 → 匿名调上游；
      会员内容 / 会员清晰度（fhd/uhd/suhd）→ 账号池。
    * 没有 mock：本项目只转发真实上游，演示数据已移除。

响应形状对齐官方（docs/52 §12.4）：

    * 根节点 `<root>`；
    * `vl.vi` 只回「实际下发」的那一档（不是请求值，避免把 480P 标成 1080P）；
    * `fl.fi` 给全阶梯（`sb=1` 表示可下发）；
    * `preview` / `td` 原样透传（否则客户端按试看截断）；
    * `ct` = vkey 有效期（上游 21600s）；
    * **不回 ckey**（客户端不读，误用会让下一次上游 em=85）。
"""
from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import parse_qs, urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from .. import cache, quality
from ..config import DEFINITIONS, STREAM_URL_TTL
from ..gateway import call_vinfo
from .play import _emit, _params

router = APIRouter()

DEFAULT_DEFN = "shd"


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------
def _int(value: Any, default: int = 0) -> int:
    """宽松取整：上游 `preview`/`ct` 可能是 `2730.22` 这种浮点串，不能直接 int()。"""
    try:
        return int(float(str(value).strip()))
    except Exception:  # noqa: BLE001
        return default


def _float(value: Any, default: float = 0.0) -> float:
    try:
        return float(str(value).strip())
    except Exception:  # noqa: BLE001
        return default


#: `format` 传数字 defnid（10001..10221）时反查档位名
_DEFN_BY_ID = {str(meta.get("defnid")): name for name, meta in DEFINITIONS.items() if meta.get("defnid")}

#: 复刻端/官方文件名里的档位段：`<vid>.p4.pdl.m3u8` → shd
_FN_SEGMENT_DEFN = {
    "p2": "sd", "p3": "hd", "p4": "shd", "p5": "fhd",
    "p5h": "hdr10", "p6": "uhd", "p7": "suhd",
}


def _flag(value: Any) -> bool:
    """官方客户端的布尔参数：`1/true/yes/on`。"""
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def _defn_from_format(value: Any) -> str:
    """`format` 既可能是档位名（`shd`），也可能是 defnid（`10003`）。"""
    raw = str(value or "").strip()
    if raw in DEFINITIONS:
        return raw
    return _DEFN_BY_ID.get(raw, "")


def _defn_from_filename(fn: str) -> str:
    """从 `filename/fn` 的 `.pN.` 段反推档位（TV 的 getvbkey 只保证给 filename）。"""
    m = re.search(r"\.(p\d+h?)\.", str(fn or "").lower())
    return _FN_SEGMENT_DEFN.get(m.group(1), "") if m else ""


def _defn_of(p: dict[str, Any]) -> str:
    """从官方请求里取清晰度：手机/TV 用 `defn`，TV getvbkey 用 `format`，TV 注入层用 `definition`。

    官方客户端可能传档位名（`uhd`/`suhd`）、别名（`4K`/`2160p`/`1080p`）或数字
    defnid（`10220`）。历史实现只认 DEFINITIONS 里的精确名字，其余一律落回
    DEFAULT_DEFN（shd）——请求 4K 会被悄悄改成 720P，必须统一规范化。
    """
    for key in ("defn", "definition", "defnname"):
        raw = str(p.get(key) or "").strip()
        if not raw:
            continue
        by_id = _defn_from_format(raw)
        if by_id:
            return by_id
        try:
            cleaned = quality.clean(raw, allow_dynamic=False)
        except quality.DefnError:
            cleaned = ""
        if cleaned in DEFINITIONS:
            return cleaned
    by_format = _defn_from_format(p.get("format"))
    if by_format:
        return by_format
    return DEFAULT_DEFN


def _vid_of(p: dict[str, Any]) -> str:
    raw = str(p.get("vid") or p.get("vids") or "").strip()
    return raw.split(",")[0].strip() if raw else ""


def _tier_row(tier: dict[str, Any]) -> dict[str, Any]:
    """`defn_list` 的一档 → 官方 `fl.fi` 的一项。"""
    defn = str(tier.get("defn") or tier.get("name") or "")
    meta = DEFINITIONS.get(defn, {})
    available = tier.get("available")
    return {
        "id": meta.get("defnid", 0),
        "name": defn,
        "formatdefn": defn,
        "cname": tier.get("label") or meta.get("label", defn),
        "br": tier.get("br") or meta.get("br", 0),
        # lmt=1 表示该档要会员；sb=1 表示本次可下发
        "lmt": 1 if available is False else (1 if meta.get("vip") else 0),
        "sb": 0 if available is False else 1,
        "drm": 0,
        "vh": tier.get("height") or 0,
        "width": tier.get("width") or 0,
        "height": tier.get("height") or 0,
        "fs": 0,
    }


def _base_and_fn(playurl: str, fn: str) -> tuple[str, str]:
    """从完整直链里拆出 `ul.ui.url` 基址（官方要求以 `/` 结尾）。"""
    path = playurl.split("?", 1)[0]
    if fn and path.endswith(fn):
        path = path[: -len(fn)]
    return path.rstrip("/") + "/"


# ---------------------------------------------------------------------------
# 解析：两种 provider 统一成「官方形状」
# ---------------------------------------------------------------------------
async def _resolve(
    vid: str,
    defn: str,
    cid: str = "",
    charge: int = 0,
    force: bool = False,
) -> tuple[bool, dict[str, Any]]:
    """真实上游取流，返回 (是否成功, 官方形状的 payload)。"""
    payload = await call_vinfo(
        vid,
        defn,
        cid,
        charge=charge,
        force=force,
        client_type="android",
    )
    return _from_gateway(vid, defn, payload)


def _from_gateway(vid: str, defn: str, payload: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
    """gateway 归一化结果 → getvinfo 结构（单条 vi）。"""
    data = payload.get("data") or {}
    served = str(data.get("served_defn") or data.get("defn") or defn)
    urls = data.get("urls") or []
    chosen = next((u for u in urls if u.get("defn") == served), urls[0] if urls else {})
    fn = str(chosen.get("fn") or "")
    playurl = str(chosen.get("url") or data.get("playurl") or "")
    base = _base_and_fn(playurl, fn)
    ok = payload.get("code") == 0 and bool(playurl)
    ladder = data.get("defn_list") or []
    # 官方客户端的清晰度面板来自 `fl.fi`。只回声明档时，普通 VIP 视角永远看不到
    # SVIP 4K 两档，面板就"缺档"。这里把完整 7 档也补进 fl.fi：未声明的档
    # 保留为 sb=0 / lmt=1（锁定、不可下发），客户端可展示但不会误以为可播；
    # 真正探测/取流成功的档由 data.all_defns 的 available/url 决定。
    rows: list[dict[str, Any]] = []
    seen_rows: set[str] = set()
    for tier in ladder:
        row = _tier_row(tier)
        name = str(row.get("name") or "")
        if name and name not in seen_rows:
            seen_rows.add(name)
            rows.append(row)
    for tier in data.get("all_defns") or []:
        name = str(tier.get("defn") or "")
        if not name or name in seen_rows:
            continue
        row = _tier_row(tier)
        if tier.get("available") is not True:
            row["sb"] = 0
            row["lmt"] = 1
        seen_rows.add(name)
        rows.append(row)
    vi = {
        "vid": vid,
        "ti": str(data.get("title") or ""),
        "fn": fn,
        "fvkey": chosen.get("vkey") or "",
        "url": playurl,
        "base": base,
        "ul": {"ui": [{"url": base}]},
        "br": chosen.get("br") or 0,
        "defn": served,
        "cname": chosen.get("label") or data.get("defn_label") or served,
        "ct": _int(data.get("expire_in"), STREAM_URL_TTL),
        "vh": chosen.get("fh") or 0,
        "td": _float(data.get("duration")),
        "preview": _int(data.get("preview")),
        "drm": 0,
        "playurl": playurl,
    }
    out = {
        "s": "o" if ok else "f",
        "msg": "" if ok else str(payload.get("msg") or "上游未返回可用直链"),
        "em": 0 if ok else _int(payload.get("code"), 1),
        "exem": 0,
        "flowid": str(payload.get("request_id") or ""),
        "vid": vid,
        "ti": vi["ti"],
        "td": vi["td"],
        "preview": vi["preview"],
        "vl": {"cnt": 1 if ok else 0, "vi": [vi] if ok else []},
        "fl": {"cnt": len(rows), "fi": rows},
        # true = 这次直接用的解析缓存（没打上游取流）
        "cached": bool(payload.get("cached")),
    }
    return ok, out


# ---------------------------------------------------------------------------
# /getvinfo（统一入口，play.py 的 /getvinfo 直接转到这里）
# ---------------------------------------------------------------------------
async def official_vinfo(request: Request, p: dict[str, Any] | None = None) -> Any:
    p = p if p is not None else await _params(request)
    otype = str(p.get("otype") or "xml").strip().lower()
    vid = _vid_of(p)
    if not vid:
        return _emit(
            {"s": "f", "msg": "vid is empty", "em": 4001, "vl": {"vi": []}},
            "xml" if otype == "xml" else "json",
        )
    defn = _defn_of(p)
    ok, payload = await _resolve(
        vid,
        defn,
        str(p.get("cid") or ""),
        _int(p.get("charge")),
        force=_flag(p.get("force")),
    )
    if otype == "json":
        return JSONResponse(payload)
    return _emit(payload, "xml")


# ---------------------------------------------------------------------------
# /getvbkey —— TV 6h 后刷新 vkey
# ---------------------------------------------------------------------------
#: (vid, fn) → 档位，避免每次刷新都从默认档开始试
_FN_DEFN_CACHE: dict[tuple[str, str], str] = {}


def _vkey_from_url(url: str) -> str:
    try:
        return next(iter(parse_qs(urlsplit(str(url or "")).query).get("vkey", [])), "")
    except Exception:  # noqa: BLE001
        return ""


def _cached_ticket(vid: str, defn: str, want_fn: str, min_remaining: int = 1800) -> dict[str, Any] | None:
    """缓存里若已有一张**同一条 fn**、且剩余有效期够长的票，直接复用。

    同 `fn` 的票可互换（docs/34 §3.1），所以"刷新 vkey"没必要每次都打上游：
    剩余 > 30 分钟就原样给回，剩下的时间再换新的。这样客户端频繁刷新也不会放大上游请求。
    """
    for scope in ("gateway", "free"):
        for cand in dict.fromkeys((defn, "")):
            hit = cache.get(scope, vid, cand)
            if not hit:
                continue
            if int((hit.get("meta") or {}).get("expires_in") or 0) <= min_remaining:
                continue
            data = hit.get("data") if isinstance(hit.get("data"), dict) else {}
            for item in data.get("urls") or []:
                fn = str(item.get("fn") or "")
                if want_fn and fn != want_fn:
                    continue
                key = str(item.get("vkey") or "") or _vkey_from_url(item.get("url"))
                if not (fn and key):
                    continue
                url = str(item.get("url") or "")
                return {
                    "fn": fn,
                    "fvkey": key,
                    "base": _base_and_fn(url, fn),
                    "defn": item.get("defn") or data.get("served_defn") or defn,
                    "ct": int(data.get("expire_in") or STREAM_URL_TTL),
                    "br": item.get("br") or 0,
                    "playurl": url,
                    "reused": True,
                }
    return None


async def _vkey_for_fn(
    vid: str,
    defn: str,
    want_fn: str,
    cid: str = "",
    charge: int = 0,
    force: bool = False,
) -> tuple[dict[str, Any] | None, str, str]:
    """按客户端手里的 `filename` 换一张新 vkey。

    返回 `(vi, 失败原因, 上游这次给的 fn)`。三条硬约束：

    1. **必须是同一条 `fn`**：vkey 与 `path(fn)` 绑定（docs/34 §3.2），换了路径的 vkey 必 403；
    2. `call_vinfo` 内部会逐档回退，请求 shd 可能拿到 hd —— 那种情况**不能**拿 hd 的 vkey
       去顶 shd 的 URL，只能如实报"该档当前不可用"；
    3. 只试有限几档（默认档 → filename 推断档 → 其余档，最多 3 次上游），避免刷新风暴。
    """
    if not force:
        reused = _cached_ticket(vid, defn, want_fn)
        if reused is not None:
            return reused, "", reused["fn"]

    candidates: list[str] = []
    for cand in (defn, _defn_from_filename(want_fn), _FN_DEFN_CACHE.get((vid, want_fn), "")):
        if cand and cand in DEFINITIONS and cand not in candidates:
            candidates.append(cand)
    if not candidates:
        candidates.append(DEFAULT_DEFN)

    upstream_fn = ""
    for cand in candidates[:3]:
        ok, payload = await _resolve(vid, cand, cid, charge, force=True)
        vi = ((payload.get("vl") or {}).get("vi") or [{}])[0]
        served = str(vi.get("fn") or "")
        if ok and served:
            upstream_fn = upstream_fn or served
            if not want_fn or served == want_fn:
                if want_fn:
                    _FN_DEFN_CACHE[(vid, want_fn)] = cand
                    if len(_FN_DEFN_CACHE) > 512:
                        _FN_DEFN_CACHE.clear()
                return vi, "", served
        # 档位不对：继续按 filename 推断出来的档位再试一次
    reason = (
        "上游当前下发的 filename 与客户端请求的不一致（该档位可能已不可用），"
        "请重新走一次 getvinfo 取新地址"
        if want_fn else "上游未返回可用 vkey"
    )
    return None, reason, upstream_fn


@router.get("/getvbkey")
@router.post("/getvbkey")
async def getvbkey(request: Request):
    """TV 刷新 vkey。

    官方 getvbkey 走账号 Cookie/会话；这里用后台的池账号（免费内容则用匿名上游）。
    客户端只做「替换 vkey 后重建 URL」，所以**必须回同一条 `fn` 的 vkey**——
    否则客户端用旧 fn + 新 vkey 拼出来的地址必然 403（docs/34 §3.2）。
    拿不到同一条 fn 时返回 `s=f` + `em=4041`，让客户端重新走 getvinfo。
    """
    p = await _params(request)
    vid = _vid_of(p)
    otype = str(p.get("otype") or "xml").strip().lower()
    if not vid:
        return _emit({"s": "f", "msg": "vid is empty", "em": 4001, "fvkey": "", "url": ""}, otype)
    defn = _defn_of(p)
    want_fn = str(p.get("fn") or p.get("filename") or "").strip()
    vi, reason, upstream_fn = await _vkey_for_fn(
        vid, defn, want_fn, str(p.get("cid") or ""), _int(p.get("charge")),
        force=_flag(p.get("force")),
    )
    if vi is None:
        return _emit(
            {
                "s": "f",
                "msg": reason,
                "em": 4041,
                "vid": vid,
                "requested_defn": defn,
                "requested_filename": want_fn,
                "upstream_filename": upstream_fn,
                "fvkey": "",
                "url": "",
            },
            "xml" if otype == "xml" else "json",
        )
    out = {
        "s": "o",
        "msg": "",
        "vid": vid,
        "fvkey": vi.get("fvkey") or "",
        "url": vi.get("base") or "",
        "fn": vi.get("fn") or "",
        "filename": vi.get("fn") or "",
        "defn": vi.get("defn") or defn,
        "ct": vi.get("ct") or STREAM_URL_TTL,
        "br": vi.get("br") or 0,
        "playurl": vi.get("playurl") or "",
        # true = 直接复用了缓存里同一 fn 的票（没打上游）
        "reused": bool(vi.get("reused")),
    }
    return _emit(out, "xml" if otype == "xml" else "json")


# ---------------------------------------------------------------------------
# /getinfo —— iOS（web 形态）
# ---------------------------------------------------------------------------
@router.get("/getinfo")
@router.post("/getinfo")
async def getinfo(request: Request):
    """iOS 取流。

    ⚠️ 不要把请求原样转发腾讯 web `getinfo`：web 端对会员内容只给 `preview=180`
    （docs/20 §6）。这里统一走后台解析（live 模式内部是手机端 `getvinfo` platform=10303），
    再按 getinfo 结构回答；默认用 `QZOutputJson=` 包裹（官方 web 响应形态），`bare=1` 可关。
    """
    p = await _params(request)
    vid = _vid_of(p)
    if not vid:
        return PlainTextResponse("QZOutputJson={\"s\":\"f\",\"em\":4001,\"msg\":\"vid is empty\"};", media_type="application/json")
    defn = _defn_of(p)
    ok, payload = await _resolve(
        vid,
        defn,
        str(p.get("cid") or ""),
        _int(p.get("charge")),
        force=_flag(p.get("force")),
    )
    payload["charge"] = _int(p.get("charge"))
    if str(p.get("otype") or "").strip().lower() == "xml":
        return _emit(payload, "xml")
    if str(p.get("bare") or "").strip().lower() in ("1", "true", "yes"):
        return JSONResponse(payload)
    return PlainTextResponse(
        "QZOutputJson=" + json.dumps(payload, ensure_ascii=False) + ";",
        media_type="application/json; charset=utf-8",
    )


# ---------------------------------------------------------------------------
# /qyvide/* —— TV 注入层 / PC 兼容层
# ---------------------------------------------------------------------------
async def _playable(request: Request) -> JSONResponse:
    """按清晰度鉴权（DefAuth）。

    契约（`DefAuthRequest.b`，smalitv5:152-313）：`{"ret":0,"def_items":[{defn,playable_status,code,pay_url}]}`。
    该接口只把 `playable_status/code` 写进清晰度表并 post 一个事件，
    **不阻断起播**（`DefAuthControl.f` 在 result 为空时直接 return），所以这里按"能出流就标 1"回答。
    """
    p = await _params(request)
    vid = _vid_of(p)
    defn = _defn_of(p)
    if not vid:
        return JSONResponse({"ret": 0, "def_items": [
            {"defn": defn, "playable_status": 0, "code": 1, "pay_url": ""}
        ]})
    ok, payload = await _resolve(
        vid,
        defn,
        str(p.get("cid") or ""),
        _int(p.get("charge")),
        force=True,
    )
    vi = ((payload.get("vl") or {}).get("vi") or [{}])[0]
    served = vi.get("defn") or defn
    items = []
    for tier in ((payload.get("fl") or {}).get("fi") or []):
        name = str(tier.get("name") or "")
        if not name:
            continue
        granted = ok and (name == served or _int(tier.get("sb")) == 1)
        items.append({"defn": name, "playable_status": 1 if granted else 0,
                      "code": 0 if granted else 1, "pay_url": ""})
    if not items:
        items = [{"defn": defn, "playable_status": 1 if ok else 0,
                  "code": 0 if ok else 1, "pay_url": ""}]
    return JSONResponse({"ret": 0, "def_items": items})


@router.api_route("/qyvide/{rest:path}", methods=["GET", "POST"])
async def qyvide(rest: str, request: Request):
    """TV/PC 注入层约定的转发路径。

    * `/qyvide/client/<install_id>/getvinfo`、`/qyvide/getvinfo`：按最后一段分发；
    * `/qyvide/i-tvbin/app/playable`：TV 按清晰度鉴权；
    * `/qyvide/client/<原始 query>`：PC 兼容层的转发格式是
      `http://<后台>/qyvide/client/%s%.*s`（`%s` 就是**原始 query 串**），
      所以路径里可能直接带 `vid=...&otype=...`，这里按 query 解析后当作 getvinfo 处理；
    * `install_id` 只用于识别设备，不参与取流决策。
    """
    tail = (rest or "").rstrip("/").split("/")[-1].lower()
    if tail == "getvinfo":
        p = await _params(request)
        p.setdefault("otype", "xml")
        return await official_vinfo(request, p)
    if tail in ("getvbkey", "getvkey"):
        return await getvbkey(request)
    if tail == "playable":
        return await _playable(request)

    # PC 兼容层：/qyvide/client/otype=json&vid=... 这种「query 长在路径里」的形态
    if "=" in rest:
        from urllib.parse import parse_qsl

        p = await _params(request)
        for key, value in parse_qsl(rest, keep_blank_values=True):
            if key and key not in p:
                p[key] = value
        if _vid_of(p):
            p.setdefault("otype", "xml")
            return await official_vinfo(request, p)
    return JSONResponse(
        {"code": 404, "msg": f"未知的兼容路径: /qyvide/{rest}", "data": None},
        status_code=404,
    )


# ---------------------------------------------------------------------------
# /txsp/* —— 手机改包客户端（qtv.dajingyu.cc.cd/txsp/）
# ---------------------------------------------------------------------------
# 旧第三方中转的契约（见 temp/domain_patch/reports/phone.md §8）：
#   POST /txsp/getvinfo            表单，TVK XML；等价根路径 /getvinfo
#   POST /txsp/batchvinfo          表单，TVK XML；等价根路径 /batchvinfo
#   POST /txsp/gv                  libtvikplayer 6 个 native vinfo 槽的最终 URL；
#                                  语义同 getvinfo（表单/查询参数、otype 透传）
#   POST /txsp/definitionauth      gRPC 风格 protobuf 清晰度权益接口（见下）
#   /txsp/getvbkey、/txsp/getvkey、/txsp/checktime 一并提供别名，便于客户端统一配置。
def _txsp_getvinfo(request: Request, p: dict[str, Any] | None = None):
    async def run():
        params = p if p is not None else await _params(request)
        # native 槽 / Relay 改写可能只带 query，也可能带表单 body；统一由 _params 合并。
        params.setdefault("otype", "xml")
        return await official_vinfo(request, params)

    return run()


@router.api_route("/txsp/{rest:path}", methods=["GET", "POST"])
async def txsp(rest: str, request: Request):
    """qtv.dajingyu.cc.cd/txsp/* —— 手机版改包客户端的中转入口。

    与根路径入口共用同一份实现与访问守卫（access.guard 把 `/txsp/` 视为官方路径）。
    """
    tail = (rest or "").strip("/").lower()
    last = tail.split("/")[-1] if tail else ""
    if last in ("getvinfo", "gv"):
        return await _txsp_getvinfo(request)
    if last == "batchvinfo":
        from .play import batchvinfo

        return await batchvinfo(request)
    if last == "checktime":
        from .play import checktime

        return await checktime(request)
    if last == "getvmind":
        from .play import getvmind

        return await getvmind(request)
    if last in ("getvbkey", "getvkey"):
        return await getvbkey(request)
    if last == "definitionauth":
        return await _definitionauth(request)
    return JSONResponse(
        {"code": 404, "msg": f"未知的 txsp 兼容路径: /txsp/{rest}", "data": None},
        status_code=404,
    )


@router.api_route("/gv", methods=["GET", "POST"])
@router.api_route("/gv/{rest:path}", methods=["GET", "POST"])
async def gv(request: Request, rest: str = ""):
    """iOS 改包客户端环境槽 `https://qtv.dajingyu.cc.cd/gv////...`。

    注入的 6 个槽是 getvinfo 环境 URL 槽（主/备），尾部补位 `/` 只为等长；
    运行期可能落到 `/gv`（无尾斜杠）、`/gv/`、`/gv////` 或带具体子路径。
    统一按 getvinfo 处理：保留 query 与 POST 表单，otype 默认 xml。
    """
    return await _txsp_getvinfo(request)


@router.api_route("/tencent_video/checktime", methods=["GET", "POST"])
async def tencent_video_checktime(request: Request):
    """TV 改包客户端 `config/d.smali` 里残留的高架调试时间端点。"""
    from .play import checktime

    return await checktime(request)


@router.api_route("/tencent_video/videos", methods=["GET", "POST"])
async def tencent_video_videos(request: Request):
    """TV 改包客户端 `config/d.smali` 里残留的高架调试取流端点（同 getvinfo）。"""
    return await _txsp_getvinfo(request)


#: 旧第三方中转的 definitionauth（手机清晰度权益/面板）走 App 内 gRPC/protobuf。
#: 本仓库尚未实现该协议（docs/50 §5.1），如直接回成功空包会让客户端把全部档位
#: 当成不可用；如实返回 501 + 说明，让客户端回退到 fl.fi / 已实现的 7 档逻辑。
#: 若后续接入官方 gRPC 转发，只需替换此函数实现，路由契约不变。
@router.api_route("/txsp/definitionauth", methods=["GET", "POST"])
async def definitionauth_endpoint(request: Request):
    """显式路由（与通配 `/txsp/{rest}` 同实现）；供 OpenAPI/排障直接定位。"""
    return await _definitionauth(request)


async def _definitionauth(request: Request) -> JSONResponse:
    """清晰度权益 gRPC 中继：当前不可用，明确返回 501（而非伪造 protobuf 成功）。

    请求形态：POST application/octet-stream + Content-Encoding: gzip，
    原样承载 `getVideoDefinitionAuthInfo` / `VIPFilter` 的 protobuf 帧。
    客户端 `DefinitionRelay` 在非 200 时会走异常回调，播放器继续用 getvinfo 的
    `fl.fi`（后台已补齐 7 档并带锁定态）；因此 501 不会阻断起播。
    """
    return JSONResponse(
        {
            "code": 501,
            "msg": (
                "definitionauth（protobuf 清晰度权益接口）暂未接入后台；"
                "请使用 getvinfo 的 fl.fi / 7 档锁定列表。"
            ),
            "data": None,
        },
        status_code=501,
    )
