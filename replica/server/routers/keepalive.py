"""账号保活相关接口（复刻 auth_center.RefreshToken / anywhere_door.Account.Refresh）。

原客户端保活机制（逆向结论，见 docs/03）：

1. `LoginDaemonImpl` 是保活调度器，对外暴露 scheduleRefresh(type, restart, sourceType)。
2. 下次刷新时刻 = videoCreateTime + min(accessTokenExpireTime, videoExpireTime)，
   再用服务端下发的时钟偏移修正，落到 AlarmManager（日志 "alarmNotifiy AUTO_REFRESH_TOKEN:"）。
3. 到点后按登录类型分发给 QQLoginRequestHandler / WXLoginRequestHandler /
   PhoneLoginRequestHandler，调用：
        POST /trpc.video_ucenter.auth_center.AuthCenter/RefreshToken
        body RefreshTokenRequest{dev_info, login_token_list, refreshtype_mask,
                                 use_video_server_token, user_quick_login,
                                 source, sign_info, refresh_type}
   source: 0=SOURCE_NORMAL, 1=SOURCE_QUICK_LOGIN, 2=SOURCE_CHECK_TOKEN_STATE
4. 失败重试有次数上限（mRefreshTimes）与退避，超过上限则判定登录态失效，通知 UI 重新登录。
5. 投屏（cast）场景走另一条：GET /trpc.kt_st_login.authrefresh.Authrefresh/CheckAndGetToken
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse, Response

from .. import db, keepalive_worker, proto, security
from .admin import require_admin

router = APIRouter()

SOURCE_NAMES = {0: "SOURCE_NORMAL", 1: "SOURCE_QUICK_LOGIN", 2: "SOURCE_CHECK_TOKEN_STATE"}


def _token_payload(user: dict, tok: dict) -> dict[str, Any]:
    inner = {
        "vuser": int(user.get("vuserid", "0").split("_")[-1][:8] or 0, 16),
        "vsession_key": tok["access_token"],
        "expire_time": tok["expire_at"],
    }
    body: dict[str, Any] = {
        "code": 0,
        "msg": "ok",
        "inner_token": inner,
        "vuserver_token": inner,
        "next_logintype": "",
        "is_openplatform_overdue": bool(user.get("is_vip") == 0 and user.get("vip_expire_at")),
        "fvip_info": {"role": 0, "p_vuid": 0},
        "user_token_info": {
            "nick_name": user.get("nick") or "",
            "faceimage_url": user.get("avatar") or "",
            "open_id": user.get("openid") or user.get("uin") or "",
            "access_token": tok["access_token"],
            "user_type": int(user.get("login_type") or 0),
        },
        "vqq": security.token_bundle(user, tok),
    }
    if user.get("login_type") == 1:
        body["qquser_token_info"] = {
            "qq_nick_name": user.get("nick") or "",
            "qq_faceimage_url": user.get("avatar") or "",
            "qq_uin": user.get("uin") or "",
            "qq_openid": user.get("openid") or "",
            "access_token": tok["access_token"],
            "refresh_token": tok["refresh_token"],
            "access_token_expiretime": tok["expire_at"],
        }
    elif user.get("login_type") == 2:
        body["wxuser_token_info"] = {
            "wx_nick_name": user.get("nick") or "",
            "wx_faceimage_url": user.get("avatar") or "",
            "wx_openid": user.get("openid") or "",
            "access_token": tok["access_token"],
            "refresh_token": tok["refresh_token"],
            "access_token_expiretime": tok["expire_at"],
        }
    return body


def _emit(request: Request, payload: dict, schema: dict):
    enc = request.query_params.get("enc", "")
    if enc == "pb" or "application/x-protobuf" in request.headers.get("accept", ""):
        return Response(content=proto.encode(schema, payload), media_type="application/x-protobuf")
    return JSONResponse(payload)


def _resolve(request: Request, body: dict, authorization: str | None):
    """优先用 Bearer，其次用 body 里的 refresh_token / access_token。"""
    tok = security.bearer(authorization)
    if tok:
        return tok
    rt = body.get("refresh_token") or ""
    if not rt:
        for t in body.get("login_token_list") or []:
            if int(t.get("token_key_type") or 0):
                rt = str(t.get("refresh_value") or "")
                break
    if rt:
        return security.find_refresh(rt)
    at = body.get("access_token") or ""
    if at:
        return security.find_token(at)
    return None


@router.post("/trpc.video_ucenter.auth_center.AuthCenter/RefreshToken")
@router.post("/trpc.anywhere_door.account.Account/Refresh")
async def refresh_token(request: Request, authorization: str | None = Header(default=None)):
    try:
        body = await request.json()
    except Exception:
        body = {}
    ip = request.client.host if request.client else ""
    tok = _resolve(request, body, authorization)
    if not tok:
        return _emit(request, {"code": 1401, "msg": "refresh_token invalid", "inner_token": None}, proto.REFRESH_RESPONSE)

    if tok["revoked"]:
        return _emit(request, {"code": 1402, "msg": "token revoked", "inner_token": None}, proto.REFRESH_RESPONSE)
    if tok["refresh_expire_at"] <= db.now():
        security.revoke(tok["id"])
        return _emit(request, {"code": 1403, "msg": "refresh_token expired", "inner_token": None}, proto.REFRESH_RESPONSE)

    new = security.refresh_token(tok["refresh_token"]) or tok
    user = db.row("SELECT * FROM users WHERE id=?", (new["user_id"],))
    if not user or int(user.get("status") or 1) == 0:
        return _emit(request, {"code": 1003, "msg": "account forbidden", "inner_token": None}, proto.REFRESH_RESPONSE)

    dev = body.get("dev_info") or {}
    device_id = dev.get("devid") or new.get("device_id")
    if device_id:
        db.execute("UPDATE devices SET last_seen=?, ip=? WHERE device_id=?", (db.now(), ip, device_id))

    payload = _token_payload(user, new)
    payload["detail"] = {
        "source": int(body.get("source") or 0),
        "source_name": SOURCE_NAMES.get(int(body.get("source") or 0), "UNSPECIFIED"),
        "refreshtype_mask": int(body.get("refreshtype_mask") or 0),
        "refresh_type": int(body.get("refresh_type") or 0),
        "refresh_count": new["refresh_count"],
        "expire_in": max(0, new["expire_at"] - db.now()),
    }
    return _emit(request, payload, proto.REFRESH_RESPONSE)


@router.post("/api/v1/auth/refresh")
async def refresh_simple(request: Request, authorization: str | None = Header(default=None)):
    """管理后台用的简化入口：body {refresh_token} 或 header Authorization。"""
    return await refresh_token(request, authorization)


# ---------------------------------------------------------------------------
# 投屏 / 静默登录 / 心跳 / 状态查询
# ---------------------------------------------------------------------------
@router.get("/trpc.kt_st_login.authrefresh.Authrefresh/CheckAndGetToken")
async def check_and_get_token(
    source_sence: str = "cast",
    guid: str = "",
    authorization: str | None = Header(default=None),
):
    tok = security.bearer(authorization)
    if not tok:
        return JSONResponse({"code": 1401, "msg": "not login"})
    user = db.row("SELECT * FROM users WHERE id=?", (tok["user_id"],))
    return {
        "code": 0,
        "msg": "ok",
        "source_sence": source_sence,
        "guid": guid,
        "access_token": tok["access_token"],
        "expire_at": tok["expire_at"],
        "expire_in": max(0, tok["expire_at"] - db.now()),
        "vuserid": user.get("vuserid"),
    }


@router.post("/api/v1/auth/autologin")
async def autologin(request: Request):
    """快速登录（原客户端 user_quick_login=true 的静默续期路径）。"""
    try:
        body = await request.json()
    except Exception:
        body = {}
    rt = body.get("refresh_token") or ""
    tok = security.find_refresh(rt) if rt else None
    if not tok:
        return JSONResponse({"code": 1401, "msg": "需要重新登录", "need_login": True}, status_code=401)
    if tok["refresh_expire_at"] <= db.now() or tok["revoked"]:
        return JSONResponse({"code": 1403, "msg": "登录态已过期", "need_login": True}, status_code=401)
    new = security.refresh_token(rt) or tok
    user = db.row("SELECT * FROM users WHERE id=?", (new["user_id"],))
    return JSONResponse({"code": 0, "msg": "ok", "need_login": False, **_token_payload(user, new)})


@router.post("/api/v1/auth/heartbeat")
async def heartbeat(request: Request, authorization: str | None = Header(default=None)):
    """设备心跳：后台据此维护"在线设备/会话"，对应原客户端的保活探针。"""
    try:
        body = await request.json()
    except Exception:
        body = {}
    tok = security.bearer(authorization)
    if not tok and body.get("refresh_token"):
        tok = security.find_refresh(str(body["refresh_token"]))
    dev_id = body.get("devid") or (tok or {}).get("device_id")
    if dev_id:
        db.execute("UPDATE devices SET last_seen=? WHERE device_id=?", (db.now(), dev_id))
    alive = bool(tok and security.token_alive(tok))
    return {
        "code": 0,
        "msg": "ok",
        "server_time": db.now(),
        "token_alive": alive,
        "expire_in": max(0, tok["expire_at"] - db.now()) if tok else 0,
        "next_refresh_in": max(0, (tok["expire_at"] - db.now()) if tok else 0),
        "device_id": dev_id,
    }


@router.get("/api/v1/auth/token/state")
async def token_state(authorization: str | None = Header(default=None), refresh_token: str = ""):
    tok = security.bearer(authorization) or (security.find_refresh(refresh_token) if refresh_token else None)
    if not tok:
        return {"code": 1401, "msg": "invalid token", "state": "unknown"}
    state = "valid"
    if tok["revoked"]:
        state = "revoked"
    elif tok["refresh_expire_at"] <= db.now():
        state = "refresh_expired"
    elif tok["expire_at"] <= db.now():
        state = "access_expired"
    return {
        "code": 0,
        "msg": "ok",
        "state": state,
        "expire_at": tok["expire_at"],
        "refresh_expire_at": tok["refresh_expire_at"],
        "expire_in": max(0, tok["expire_at"] - db.now()),
        "refresh_count": tok["refresh_count"],
        "refreshed_at": tok["refreshed_at"],
    }


# ---------------------------------------------------------------------------
# 管理端：账号池自动保活（后台"自动保活"卡片 / 手动触发）
# ---------------------------------------------------------------------------
@router.get("/admin/api/keepalive")
async def keepalive_status(authorization: str | None = Header(default=None)):
    """当前保活配置 + 上一轮结果 + 还有多少账号该续期。"""
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    return {"code": 0, "msg": "ok", "keepalive": keepalive_worker.status()}


@router.post("/admin/api/keepalive/run")
async def keepalive_run(request: Request, authorization: str | None = Header(default=None)):
    """立刻跑一轮保活（body: {force: true} 时忽略提前量、直接续期）。"""
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    force = bool(body.get("force"))
    result = keepalive_worker.run_once(force=force)
    if result.get("skipped"):
        return JSONResponse({"code": 409, "msg": result["skipped"]}, status_code=409)
    return {"code": 0, "msg": "ok", "result": result, "keepalive": keepalive_worker.status()}


@router.post("/admin/api/keepalive/config")
async def keepalive_config(request: Request, authorization: str | None = Header(default=None)):
    """改保活参数：{enabled, interval(秒), lead(秒)}，持久化、下一轮生效。"""
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    enabled = body.get("enabled")
    cfg = keepalive_worker.update_config(
        enabled=None if enabled is None else bool(enabled),
        interval=body.get("interval"),
        lead=body.get("lead"),
    )
    return {"code": 0, "msg": "保活参数已保存", "keepalive": keepalive_worker.status(), "config": cfg}
