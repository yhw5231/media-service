"""视频播放接口（复刻 `vv.video.qq.com/getvinfo` 等）。

**只转发真实上游**：mock provider 与内置演示片库已移除。
`/getvinfo`、`/getvbkey`、`/getinfo`、`/qyvide/*` 统一交给 `routers/official.py`
（内部走 `gateway.call_vinfo()`：免费内容+免费清晰度→匿名上游；会员内容/会员清晰度→账号池）。

原客户端请求（TVKVodRequestBuilder.buildVinfoRequestParams，见 docs/04）：

    POST/GET https://vv.video.qq.com/getvinfo?<params>
      otype=json|xml      flowid           vid
      charge=0|1          platform         sdtfrom
      defnswitch=1|0      defn             retry=1|0
      appVer              device=33        cKey=<libckeygenerator 生成>
      encryptVer=5.1      guid             qimei
      devicemodel         osver            manufacturer
      screeninfo=1080*1920                 dsextinfo
      viptype             abuserid         openid

配套接口：
    https://vv.video.qq.com/checktime?otype=json      服务器时间
    https://vv.video.qq.com/batchvinfo                批量取播放信息
    https://vv.video.qq.com/getvmind?otype=xml        CDN 调度
"""
from __future__ import annotations

from typing import Any
from urllib.parse import unquote_plus, urlparse
from xml.sax.saxutils import escape

from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from .. import db, settings_service
from ..config import DEFINITIONS, STREAM_URL_TTL

router = APIRouter()


def _to_xml(node: Any, name: str = "root") -> str:
    """把 dict/list 序列化成 vv.video.qq.com 那种极简 XML。"""
    if isinstance(node, dict):
        inner = "".join(_to_xml(v, k) for k, v in node.items())
        return f"<{name}>{inner}</{name}>"
    if isinstance(node, list):
        return "".join(_to_xml(v, name) for v in node)
    if node is None:
        return f"<{name}></{name}>"
    if isinstance(node, bool):
        return f"<{name}>{1 if node else 0}</{name}>"
    return f"<{name}>{escape(str(node))}</{name}>"


def _emit(payload: dict, otype: str, root: str = "root"):
    """官方 getvinfo/checktime 的 XML 根节点是 `<root>`（docs/35 §1.2）。"""
    if otype == "xml":
        return PlainTextResponse(
            '<?xml version="1.0" encoding="utf-8"?>\n' + _to_xml(payload, root),
            media_type="application/xml",
        )
    return JSONResponse(payload)


def _num(v, default=0):
    try:
        return int(str(v))
    except Exception:  # noqa: BLE001
        return default


async def _params(request: Request) -> dict[str, Any]:
    """官方客户端参数解析。

    手机/TV 发的是 `application/x-www-form-urlencoded`（参数全在 body，URL 不带 query），
    iOS/PC 可能是 JSON。**必须走框架的表单解析**：手工 split 不会做 `%2B`/`+` 解码，
    cKey / dsextinfo 这类值会被改坏（docs/52 §11.2）。
    """
    q = dict(request.query_params)
    if request.method == "POST":
        ctype = (request.headers.get("content-type") or "").lower()
        if "json" in ctype:
            try:
                body = await request.json()
                if isinstance(body, dict):
                    q.update({k: v for k, v in body.items() if k not in q})
                    return q
            except Exception:  # noqa: BLE001
                pass
        try:
            form = await request.form()
            for key, value in form.multi_items():
                if key not in q:
                    q[key] = value if isinstance(value, str) else str(value)
            return q
        except Exception:  # noqa: BLE001
            raw = (await request.body()).decode("utf-8", "replace")
            for part in raw.split("&"):
                if "=" in part:
                    k, v = part.split("=", 1)
                    q.setdefault(k, unquote_plus(v))
    return q


def _official():
    """延迟导入，避免 play ↔ official 的循环 import。"""
    from . import official

    return official


# ---------------------------------------------------------------------------
# getvinfo
# ---------------------------------------------------------------------------
@router.get("/getvinfo")
@router.post("/getvinfo")
async def getvinfo(request: Request, authorization: str | None = Header(default=None)):
    """官方客户端（手机/TV/iOS 改包后）的取流入口。

    统一交给 `official.official_vinfo()`：按 docs/52 §11.4「方案 A」分流
    （免费内容 + 免费清晰度走匿名上游，会员内容 / 会员清晰度走账号池），
    并输出官方形状（根 `<root>`、单条 `vi`、`fl.fi` 全阶梯、`preview/td` 透传、不回 ckey）。
    """
    p = await _params(request)
    return await _official().official_vinfo(request, p)


# ---------------------------------------------------------------------------
# checktime / batchvinfo / getvmind
# ---------------------------------------------------------------------------
@router.get("/checktime")
@router.post("/checktime")
async def checktime(request: Request):
    """服务器校时：cKey 内嵌时间戳，偏差过大会被上游判 em=85。"""
    p = await _params(request)
    otype = p.get("otype", "json")
    payload = {
        "s": "o",
        "t": str(db.now()),
        "ip": request.client.host if request.client else "",
        "msg": "",
    }
    return _emit(payload, otype)


@router.get("/batchvinfo")
@router.post("/batchvinfo")
async def batchvinfo(request: Request):
    """批量取流：逐个 vid 走真实上游（最多 5 个，避免把上游打爆）。"""
    p = await _params(request)
    otype = str(p.get("otype") or "json")
    raw = p.get("vids") or p.get("vid") or ""
    vids = [v for v in str(raw).replace(" ", "").split(",") if v][:5]
    if not vids:
        return _emit({"s": "f", "msg": "vids is empty", "em": 4001, "vl": {"vi": []}}, otype)
    defn = str(p.get("defn") or "shd")
    cid = str(p.get("cid") or "")
    charge = _num(p.get("charge"), 0)
    official = _official()
    vi: list[dict] = []
    data: list[dict] = []
    for vid in vids:
        ok, payload = await official._resolve(vid, defn, cid, charge)
        items = (payload.get("vl") or {}).get("vi") or []
        if ok and items:
            vi.append(items[0])
        data.append(payload)
    return _emit(
        {
            "s": "o" if vi else "f",
            "msg": "" if vi else "批量取流未拿到可用直链",
            "vl": {"vi": vi},
            "data": data,
            "total": len(vids),
        },
        otype,
    )


@router.get("/getvmind")
@router.post("/getvmind")
async def getvmind(request: Request):
    """CDN 调度信息。

    真实上游的 `getvmind` 需要额外签名参数；这里用"实际取流拿到的 CDN 节点"回答，
    保证 `host/iplist` 是真实可用的调度结果，而不是编造值。
    """
    p = await _params(request)
    otype = str(p.get("otype") or "json")
    vid = str(p.get("vid") or "").strip()
    if not vid:
        return _emit({"s": "f", "msg": "vid is empty", "em": 4001}, otype)
    official = _official()
    ok, payload = await official._resolve(vid, str(p.get("defn") or "hd"), str(p.get("cid") or ""), 0)
    host = ""
    if ok:
        base = ((payload.get("vl") or {}).get("vi") or [{}])[0].get("base") or ""
        host = urlparse(base).hostname or ""
    return _emit(
        {
            "s": "o" if host else "f",
            "msg": "" if host else "未取到可用 CDN 节点",
            "vid": vid,
            "host": host,
            "iplist": [host] if host else [],
            "strategyparam": {"sp": 0, "retry": 0},
        },
        otype,
    )


# ---------------------------------------------------------------------------
# vkey 兑换直链（客户端播放前的最后一步）
# ---------------------------------------------------------------------------
@router.get("/api/v1/play/vkey")
@router.post("/api/v1/play/vkey")
async def play_vkey(request: Request):
    """按 `vid + defn` 重新取一次流，返回新签的 vkey 与直链。"""
    p = await _params(request)
    vid = str(p.get("vid") or "").strip()
    defn = str(p.get("defn") or "shd")
    want_fn = str(p.get("fn") or "").strip()
    if not vid:
        return JSONResponse({"code": 4001, "msg": "vid 必填"}, status_code=400)
    official = _official()
    ok, payload = await official._resolve(vid, defn, str(p.get("cid") or ""), _num(p.get("charge"), 0), force=True)
    vi = ((payload.get("vl") or {}).get("vi") or [{}])[0]
    if not ok:
        return JSONResponse(
            {"code": 5002, "msg": payload.get("msg") or "上游未返回可用直链"}, status_code=502
        )
    return {
        "code": 0,
        "msg": "ok",
        "vid": vid,
        "defn": vi.get("defn") or defn,
        "fn": vi.get("fn") or want_fn,
        "fvkey": vi.get("fvkey") or "",
        "url": vi.get("base") or "",
        "playurl": vi.get("playurl") or "",
        "expire_in": vi.get("ct") or STREAM_URL_TTL,
    }


@router.get("/api/v1/play/definitions")
async def definitions():
    return {
        "code": 0,
        "msg": "ok",
        "items": [
            {"defn": k, "defnid": v["defnid"], "br": v["br"], "label": v["label"], "vip": v["vip"]}
            for k, v in DEFINITIONS.items()
        ],
        "app_ver": settings_service.app_version(),
        "app_version_code": settings_service.app_version_code(),
    }
