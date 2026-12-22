"""客户端侧网关接口：客户端只认 API Key，账号由后台代为使用。

    POST /api/v1/gateway/vinfo     取播放地址（相当于客户端调 getvinfo）
    POST /api/v1/gateway/parse     分享文本 → 播放地址（相当于"解析"）
    POST /api/v1/gateway/batch     批量取播放地址
    GET  /api/v1/gateway/health    网关健康度（可用账号数、策略）

鉴权：`X-API-Key` 头（也支持 `?key=` 或 `Authorization: Bearer tvk_...`）。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse, Response

from .. import accounts, appusers, db, gateway, quality
from ..routers.parse import extract

router = APIRouter()

STRATEGIES = {"vip_first", "round_robin", "least_fail"}


def _key_from(request: Request, x_api_key: str | None, authorization: str | None) -> str:
    if x_api_key:
        return x_api_key.strip()
    q = request.query_params.get("key")
    if q:
        return q.strip()
    if authorization and authorization.strip().startswith("Bearer tvk_"):
        return authorization.split(" ", 1)[1].strip()
    return ""


def _deny(msg: str = "鉴权失败，请先登录", request: Request | None = None) -> JSONResponse:
    return JSONResponse({"code": 40101, "msg": msg, "data": None}, status_code=401)


def _principal(
    request: Request,
    x_api_key: str | None,
    authorization: str | None,
) -> dict[str, Any] | None:
    """两种鉴权：管理端 API Key（内部/联调）或服务用户令牌（终端客户端）。"""
    principal = getattr(request.state, "parse_principal", None)
    if principal:
        return principal
    raw = _key_from(request, x_api_key, authorization)
    if raw:
        key = gateway.read_api_key(raw)
        if key:
            return {"kind": "api_key", "key": key}
        return None
    bearer = ""
    if authorization and authorization.strip().lower().startswith("bearer "):
        bearer = authorization.strip().split(" ", 1)[1].strip()
    if bearer:
        auth = appusers.authenticate(bearer)
        if auth:
            return {"kind": "user", "user": auth["user"], "session": auth["session"]}
    return None


def _device_guard(principal: dict[str, Any], request: Request, body: dict[str, Any]) -> JSONResponse | None:
    """用户令牌必须绑定已授权设备；API Key 不校验（内部调用）。"""
    if principal.get("kind") != "user":
        return None
    user = principal["user"]
    sess = principal.get("session") or {}
    device_id = (request.headers.get("x-device-id") or "").strip()
    if not device_id:
        nested = body.get("device") if isinstance(body.get("device"), dict) else {}
        device_id = str(
            body.get("device_id")
            or nested.get("device_id")
            or nested.get("devid")
            or nested.get("guid")
            or sess.get("device_id")
            or ""
        ).strip()
    if not device_id:
        return JSONResponse(
            {"code": 40302, "msg": "缺少设备标识：请带 X-Device-Id，或登录时传 device_id", "data": None},
            status_code=403,
        )
    device = appusers.is_device_authorized(user["id"], device_id)
    if not device:
        return JSONResponse(
            {
                "code": 40303,
                "msg": "该设备未授权或授权设备数已满，请先登录并在「我的设备」中授权/解绑",
                "data": None,
            },
            status_code=403,
        )
    appusers.touch_device(device["id"], _ip(request))
    principal["device"] = device
    principal["device_id"] = device_id
    return None


def _trace_headers(res: dict, principal: dict[str, Any] | None) -> dict[str, str]:
    trace = res.get("trace") or {}
    principal = principal or {}
    key = principal.get("key") or {}
    user = principal.get("user") or {}
    return {
        "X-Request-Id": str(res.get("request_id") or ""),
        "X-Account-Id": str(trace.get("account_id") or ""),
        "X-Upstream": str(trace.get("upstream") or ""),
        "X-Api-Key-Id": str(key.get("id") or ""),
        "X-Auth-Kind": str(principal.get("kind") or ""),
        "X-App-User-Id": str(user.get("id") or ""),
        "X-Device-Id": str(principal.get("device_id") or ""),
        "X-Cache": str(trace.get("cache") or ""),
    }


def _auth_echo(principal: dict[str, Any]) -> dict[str, Any]:
    user = principal.get("user") or {}
    key = principal.get("key") or {}
    if principal.get("kind") == "user":
        return {
            "kind": "user",
            "user_id": user.get("id"),
            "username": user.get("username"),
            "device_id": principal.get("device_id"),
        }
    return {"kind": "api_key", "api_key_id": key.get("id"), "name": key.get("name")}


def _wants_xml(request: Request, body: dict[str, Any]) -> bool:
    """TV 端可显式要求 XML：?otype=xml / ?format=xml / Accept: application/xml。"""
    raw = str(
        body.get("format")
        or body.get("otype")
        or request.query_params.get("format")
        or request.query_params.get("otype")
        or ""
    ).strip().lower()
    if raw in ("xml", "1"):
        return True
    if raw in ("json", "0"):
        return False
    return "xml" in (request.headers.get("accept") or "").lower()


def _xml_response(res: dict, principal: dict[str, Any] | None, request: Request, body: dict[str, Any]):
    """网关结果 → TV 端 XML；失败仍用 JSON，避免把错误包成空 XML。"""
    if not _wants_xml(request, body) or res.get("code") != 0 or not isinstance(res.get("data"), dict):
        return None
    from .. import tvxml

    try:
        content = tvxml.build(res["data"])
    except Exception:
        return None
    headers = _trace_headers(res, principal)
    headers["X-Format"] = "xml"
    return Response(
        content=content,
        media_type="application/xml; charset=utf-8",
        headers=headers,
    )


def _attach_payload(res: dict, client_type: str, client_dev: dict | None) -> None:
    """按客户端类型渲染 payload，并把账号设备码映射回客户端设备码。"""
    from .. import pipeline

    if res.get("code") != 0 or not isinstance(res.get("data"), dict):
        return
    payload = pipeline.render(res["data"], client_type, res.get("trace"))
    tr = res.get("trace") or {}
    up = (tr.get("upstream_device") or {}).get("guid") or ""
    cli = (client_dev or {}).get("guid") or ""
    if up and cli and up != cli:
        payload = pipeline.map_response(payload, {up: cli})
    res["payload"] = payload
    res["client_type"] = client_type


def _ip(request: Request) -> str:
    return request.client.host if request.client else ""


# ---------------------------------------------------------------------------
# 清晰度（defn）解析：显式请求 > 设备默认 > 调用方兜底，再套设备上限
# ---------------------------------------------------------------------------
def _device_hint(principal: dict[str, Any], request: Request, body: dict[str, Any]) -> dict[str, Any] | None:
    """找本次请求对应的设备记录。

    服务用户令牌由 `_device_guard` 放进 principal["device"]；
    API Key 没有设备上下文，允许用 `X-Device-Id` / body.device_id 显式指定。
    """
    dev = principal.get("device")
    if dev:
        return dev
    did = (request.headers.get("x-device-id") or "").strip()
    if not did:
        nested = body.get("device") if isinstance(body.get("device"), dict) else {}
        did = str(
            body.get("device_id")
            or nested.get("device_id")
            or nested.get("devid")
            or nested.get("guid")
            or ""
        ).strip()
    return appusers.find_device(did) if did else None


def _resolve_request_defn(
    raw: Any,
    device: dict[str, Any] | None,
    fallback: str = "hd",
) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    try:
        return quality.resolve(
            raw,
            device_default=(device or {}).get("default_defn") or "",
            max_defn=(device or {}).get("max_defn") or "",
            fallback=fallback,
            allow_dynamic=True,
        ), None
    except quality.DefnError as exc:
        return None, JSONResponse(
            {"code": 40002, "msg": str(exc), "requested_defn": str(raw or "")},
            status_code=400,
        )


def _echo_defn(res: dict[str, Any], resolved: dict[str, Any]) -> None:
    """把"请求了什么/实际请求了什么/默认值从哪来"回显给客户端与日志。"""
    echo = {
        "requested_defn": resolved.get("requested_defn", ""),
        "effective_defn": resolved.get("defn", ""),
        "defn_source": resolved.get("defn_source", ""),
        "defn_capped": bool(resolved.get("defn_capped")),
    }
    res.update(echo)
    tr = res.setdefault("trace", {})
    tr.update(echo)
    tr["device_default_defn"] = resolved.get("device_default", "")
    tr["device_max_defn"] = resolved.get("max_defn", "")
    payload = res.get("payload")
    for holder in (res.get("data"), (payload or {}).get("data") if isinstance(payload, dict) else None):
        if isinstance(holder, dict):
            holder.update(echo)


# ---------------------------------------------------------------------------
# 路由决策（客户端先问一次：这条内容该直连还是走后台）
# ---------------------------------------------------------------------------
def _route_next(dec: dict[str, Any]) -> str:
    """给客户端的下一步指引。"""
    if dec.get("route") != "direct":
        return "调用 POST /api/v1/gateway/vinfo 由后台代取"
    return f"客户端直接请求上游 /getvinfo（{dec.get('defn')} 匿名可得，不经过后台）"


def _account_usage(dec: dict[str, Any]) -> str:
    """这次请求会不会消耗后台账号池。客户端可据此决定"后台挂了要不要提示用户"。"""
    return "none" if dec.get("route") == "direct" else "pool"


@router.post("/api/v1/gateway/route")
async def gateway_route(
    request: Request,
    x_api_key: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
):
    principal = _principal(request, x_api_key, authorization)
    if not principal:
        return _deny(request=request)
    try:
        body = await request.json()
    except Exception:
        body = {}
    deny = _device_guard(principal, request, body)
    if deny:
        return deny
    vid = str(body.get("vid") or "").strip()
    if not vid and body.get("share_text"):
        ex = extract(str(body["share_text"]))
        vid = ex.get("vid", "")
        body.setdefault("cid", ex.get("cid", ""))
    if not vid:
        return JSONResponse({"code": 40001, "msg": "vid 或 share_text 不能为空"}, status_code=400)
    resolved, bad_defn = _resolve_request_defn(
        body.get("defn"), _device_hint(principal, request, body), "hd"
    )
    if bad_defn:
        return bad_defn
    dec = gateway.decide(
        vid,
        resolved["defn"],
        str(body.get("cid") or ""),
        force=bool(body.get("force")),
    )
    return {
        "code": 0,
        "msg": "ok",
        "route": dec,
        "requested_defn": resolved["requested_defn"],
        "effective_defn": resolved["defn"],
        "defn_source": resolved["defn_source"],
        "defn_capped": resolved["defn_capped"],
        "auth": _auth_echo(principal),
        "next": _route_next(dec),
        "account_usage": _account_usage(dec),
    }


# ---------------------------------------------------------------------------
# 取播放地址
# ---------------------------------------------------------------------------
@router.post("/api/v1/gateway/vinfo")
async def gateway_vinfo(
    request: Request,
    x_api_key: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
):
    principal = _principal(request, x_api_key, authorization)
    if not principal:
        return _deny(request=request)

    try:
        body = await request.json()
    except Exception:
        body = {}
    deny = _device_guard(principal, request, body)
    if deny:
        return deny
    vid = str(body.get("vid") or "").strip()
    if not vid:
        return JSONResponse({"code": 40001, "msg": "vid 不能为空"}, status_code=400)
    resolved, bad_defn = _resolve_request_defn(
        body.get("defn"), _device_hint(principal, request, body), "hd"
    )
    if bad_defn:
        return bad_defn
    defn = resolved["defn"]
    strategy = str(body.get("strategy") or "vip_first")
    if strategy not in STRATEGIES:
        strategy = "vip_first"

    from .. import pipeline

    client_type = pipeline.detect_client(dict(request.headers), str(body.get("client_type") or ""))
    device_mode = str(body.get("device_mode") or "pool")
    client_dev = body.get("device") or None

    res = await gateway.call_vinfo(
        vid=vid,
        defn=defn,
        cid=str(body.get("cid") or ""),
        charge=int(body.get("charge") or 0),
        strategy=strategy,
        api_key_id=(principal.get("key") or {}).get("id"),
        ip=_ip(request),
        force=bool(body.get("force")),
        ckey=str(body.get("cKey") or body.get("ckey") or request.headers.get("x-ckey") or ""),
        client_type=client_type,
        device_mode=device_mode,
        client_dev=client_dev,
        app_user=principal.get("user"),
        device_id=principal.get("device_id") or "",
        probe_all=bool(body.get("probe_all") or body.get("all")),
    )
    _attach_payload(res, client_type, client_dev)
    _echo_defn(res, resolved)
    xml = _xml_response(res, principal, request, body)
    if xml is not None:
        return xml
    return JSONResponse(res, headers=_trace_headers(res, principal))


# ---------------------------------------------------------------------------
# 解析（分享文本 → 播放地址）
# ---------------------------------------------------------------------------
@router.post("/api/v1/gateway/parse")
async def gateway_parse(
    request: Request,
    x_api_key: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
):
    principal = _principal(request, x_api_key, authorization)
    if not principal:
        return _deny(request=request)

    try:
        body = await request.json()
    except Exception:
        body = {}
    deny = _device_guard(principal, request, body)
    if deny:
        return deny
    share = str(body.get("share_text") or body.get("url") or mean_text(body))
    if not share:
        return JSONResponse({"code": 40001, "msg": "share_text 不能为空"}, status_code=400)

    ex = extract(share)
    vid = str(body.get("vid") or ex.get("vid") or "")
    cid = str(body.get("cid") or ex.get("cid") or "")
    resolved, bad_defn = _resolve_request_defn(
        body.get("defn"), _device_hint(principal, request, body), "shd"
    )
    if bad_defn:
        return bad_defn
    defn = resolved["defn"]
    strategy = str(body.get("strategy") or "vip_first")
    if strategy not in STRATEGIES:
        strategy = "vip_first"

    if not vid:
        res = {
            "code": 40004,
            "msg": "未识别到 vid，请检查链接或直接传 vid",
            "request_id": gateway.request_id(),
            "data": None,
            "trace": {"extract": ex, "upstream": "none", "attempts": []},
        }
        return JSONResponse(res, status_code=400, headers=_trace_headers(res, principal))

    from .. import pipeline

    client_type = pipeline.detect_client(dict(request.headers), str(body.get("client_type") or ""))
    res = await gateway.call_vinfo(
        vid=vid, defn=defn, cid=cid, strategy=strategy,
        api_key_id=(principal.get("key") or {}).get("id"), ip=_ip(request),
        force=bool(body.get("force")),
        ckey=str(body.get("cKey") or body.get("ckey") or ""),
        app_user=principal.get("user"),
        device_id=principal.get("device_id") or "",
        client_type=client_type,
    )
    if res.get("code") == 0 and isinstance(res.get("data"), dict):
        res["data"]["extract"] = {
            "raw": ex.get("raw"),
            "platform": ex.get("platform"),
            "matched": ex.get("matched"),
            "cid": cid,
            "vid": vid,
        }
    elif res.get("code") == 0:
        # 免费内容 route=direct 且上游未给出直链时 data 可能为 null，
        # 不能直接往 None 上写字段（否则 500）。把识别结果放进 trace 供排障。
        res.setdefault("trace", {})["extract"] = ex
    else:
        res["trace"]["extract"] = ex
    _echo_defn(res, resolved)
    xml = _xml_response(res, principal, request, body)
    if xml is not None:
        return xml
    return JSONResponse(res, headers=_trace_headers(res, principal))


def mean_text(body: dict) -> str:
    return str(body.get("text") or body.get("clipboard_str") or "")


# ---------------------------------------------------------------------------
# 批量
# ---------------------------------------------------------------------------
@router.post("/api/v1/gateway/batch")
async def gateway_batch(
    request: Request,
    x_api_key: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
):
    principal = _principal(request, x_api_key, authorization)
    if not principal:
        return _deny(request=request)

    try:
        body = await request.json()
    except Exception:
        body = {}
    deny = _device_guard(principal, request, body)
    if deny:
        return deny
    items = body.get("items") or []
    if not isinstance(items, list) or not items:
        return JSONResponse({"code": 40001, "msg": "items 不能为空"}, status_code=400)
    resolved, bad_defn = _resolve_request_defn(
        body.get("defn"), _device_hint(principal, request, body), "hd"
    )
    if bad_defn:
        return bad_defn
    defn = resolved["defn"]
    strategy = str(body.get("strategy") or "vip_first")
    if strategy not in STRATEGIES:
        strategy = "vip_first"

    out: list[dict[str, Any]] = []
    from .. import pipeline

    client_type = pipeline.detect_client(dict(request.headers), str(body.get("client_type") or ""))
    for it in items[:20]:
        if isinstance(it, str):
            vid, cid = it.strip(), ""
        else:
            vid = str(it.get("vid") or "")
            cid = str(it.get("cid") or "")
            if not vid and (it.get("share_text") or it.get("url")):
                ex = extract(str(it.get("share_text") or it.get("url")))
                vid, cid = ex.get("vid", ""), ex.get("cid", "")
        if not vid:
            out.append({"code": 40004, "msg": "缺少 vid", "data": None})
            continue
        out.append(await gateway.call_vinfo(
            vid, defn, cid, strategy=strategy,
            api_key_id=(principal.get("key") or {}).get("id"), ip=_ip(request),
            force=bool(body.get("force")),
            app_user=principal.get("user"),
            device_id=principal.get("device_id") or "",
            client_type=client_type,
        ))

    ok = sum(1 for x in out if x.get("code") == 0)
    for item in out:
        if isinstance(item, dict):
            _echo_defn(item, resolved)
    return {
        "code": 0,
        "msg": f"成功 {ok}/{len(out)}",
        "request_id": gateway.request_id(),
        "requested_defn": resolved["requested_defn"],
        "effective_defn": resolved["defn"],
        "defn_source": resolved["defn_source"],
        "defn_capped": resolved["defn_capped"],
        "total": len(out),
        "success": ok,
        "items": out,
    }


# ---------------------------------------------------------------------------
# 健康度
# ---------------------------------------------------------------------------
@router.get("/api/v1/gateway/health")
async def gateway_health(
    request: Request,
    x_api_key: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
):
    principal = _principal(request, x_api_key, authorization)
    if not principal:
        return _deny(request=request)
    st = accounts.stats()
    recent = db.rows(
        "SELECT status, cost_ms, ts FROM gateway_logs ORDER BY id DESC LIMIT 20"
    )
    ok = sum(1 for r in recent if r["status"] == "success")
    key = principal.get("key") or {}
    user = principal.get("user") or {}
    return {
        "code": 0,
        "msg": "ok",
        "data": {
            "accounts": st,
            "strategies": sorted(STRATEGIES),
            "recent_success_rate": round(ok / len(recent) * 100, 1) if recent else 100.0,
            "auth": _auth_echo(principal),
            "api_key": {
                "id": key.get("id"),
                "name": key.get("name") or user.get("username"),
                "used": key.get("used") if principal.get("kind") == "api_key" else user.get("request_count"),
                "quota": key.get("quota") if principal.get("kind") == "api_key" else 0,
            },
        },
    }
