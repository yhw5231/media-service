"""服务用户 API：注册 / 登录 / 设备授权 / 后台管理。

公开接口（客户端使用）:
    POST   /api/v1/app/register              注册（可同时绑定设备）
    POST   /api/v1/app/login                 登录（可同时绑定设备）
    POST   /api/v1/app/logout                退出当前会话
    GET    /api/v1/app/me                    当前用户 + 设备配额
    PATCH  /api/v1/app/me                    修改昵称/手机/邮箱
    POST   /api/v1/app/password              修改密码（原密码）
    GET    /api/v1/app/devices               我的设备
    POST   /api/v1/app/devices               授权新设备（受 max_devices 限制）
    POST   /api/v1/app/devices/{ref}/authorize  重新授权已撤销设备
    DELETE /api/v1/app/devices/{ref}         解绑设备（释放配额）

管理接口（管理员令牌）:
    GET/POST        /admin/api/app-users
    PATCH/DELETE    /admin/api/app-users/{id}
    POST            /admin/api/app-users/{id}/password
    POST            /admin/api/app-users/{id}/revoke
    GET/POST        /admin/api/app-users/{id}/devices
    GET             /admin/api/app-users/{id}/sessions
    POST            /admin/api/app-sessions/{id}/revoke
    GET             /admin/api/app-devices
    PATCH/DELETE    /admin/api/app-devices/{id}
    GET             /admin/api/app-stats
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse

from .. import appusers, db, pending, quality
from ..authorization import effective_max_devices
from .admin import require_admin

router = APIRouter()


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------
def _ip(request: Request) -> str:
    return request.client.host if request.client else ""


def _ua(request: Request) -> str:
    return request.headers.get("user-agent", "")[:300]


def _bearer(request: Request) -> str:
    raw = request.headers.get("authorization", "") or ""
    if raw.lower().startswith("bearer "):
        return raw.split(" ", 1)[1].strip()
    return (request.headers.get("x-app-token", "") or "").strip()


def _err(msg: str, code: int = 40001, status: int = 400) -> JSONResponse:
    return JSONResponse({"code": code, "msg": msg}, status_code=status)


async def _require_user(request: Request, *, allow_expired: bool = False) -> tuple[dict | None, dict | None, JSONResponse | None]:
    token = _bearer(request)
    if not token:
        return None, None, _err("缺少用户令牌（Authorization: Bearer app_…）", 40101, 401)
    auth = appusers.authenticate(token, allow_expired=allow_expired)
    if not auth:
        return None, None, _err("用户令牌无效或已过期，请重新登录", 40101, 401)
    return auth["user"], auth["session"], None


async def _body(request: Request) -> dict[str, Any]:
    try:
        data = await request.json()
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _device_id_from(request: Request, body: dict[str, Any]) -> str:
    """设备标识优先级：X-Device-Id > body.device_id > body.device.device_id/guid。"""
    dev = request.headers.get("x-device-id", "") or ""
    if dev:
        return dev.strip()
    dev = str(body.get("device_id") or body.get("devid") or "").strip()
    if dev:
        return dev
    nested = body.get("device") if isinstance(body.get("device"), dict) else {}
    return str(nested.get("device_id") or nested.get("devid") or nested.get("guid") or "").strip()


def _device_quota(user: dict[str, Any]) -> dict[str, Any]:
    max_devices = effective_max_devices(user)
    used = appusers.device_count(user["id"])
    return {
        "max_devices": max_devices, "used_devices": used, "unlimited": max_devices == 0,
        "remaining_slots": None if max_devices == 0 else max(0, max_devices - used),
        "base_max_devices": int(user.get("max_devices") or 0),
        "bonus_devices": int(user.get("bonus_devices") or 0),
        "base_source": "plan" if user.get("subscription_id") else "free",
    }


def _user_payload(user: dict, *, session: dict | None = None) -> dict[str, Any]:
    out = appusers.public(user)
    out["parse_quota"] = out.pop("quota")
    if session:
        out["session"] = {
            "device_id": session.get("device_id"),
            "created_at": session.get("created_at"),
            "expire_at": session.get("expire_at"),
        }
    out["devices"] = appusers.list_devices(user_id=user["id"], size=100)["items"]
    out["quota"] = _device_quota(user)
    return out


def _device_payload(device: dict | None, state: str) -> dict[str, Any]:
    return {
        "device": appusers.public_device(device) if device else None,
        "state": state,
        "device_state": state,
        "authorized": state in ("ok", "created", "reactivated"),
        "device_authorized": state in ("ok", "created", "reactivated"),
    }


def _defn_fields(body: dict[str, Any]) -> tuple[dict[str, str], str]:
    """取出并校验设备级清晰度字段；空值表示"跟随客户端"/"不限制"。"""
    out: dict[str, str] = {}
    for key in ("default_defn", "max_defn"):
        if key not in body:
            continue
        try:
            out[key] = quality.clean(body.get(key))
        except quality.DefnError as exc:
            return {}, str(exc)
    return out, ""


def _save_defn_fields(device_id: int, fields: dict[str, str]) -> None:
    if not fields:
        return
    sets = ", ".join(f"{k}=?" for k in fields)
    db.execute(f"UPDATE app_devices SET {sets} WHERE id=?", (*fields.values(), device_id))


# ---------------------------------------------------------------------------
# 公开：注册 / 登录 / 当前用户
# ---------------------------------------------------------------------------
@router.post("/api/v1/app/register")
async def app_register(request: Request):
    body = await _body(request)
    username = str(body.get("username") or "").strip()
    password = str(body.get("password") or "")
    if not username or not password:
        return _err("username 与 password 不能为空")
    registration_details: dict[str, Any] = {}
    user, msg = appusers.register(
        username,
        password,
        nick=str(body.get("nick") or ""),
        phone=str(body.get("phone") or ""),
        email=str(body.get("email") or ""),
        source="normal",
        ip=_ip(request),
        device_id=_device_id_from(request, body),
        registration_code=body.get("registration_code") or body.get("code") or "",
        registration_details=registration_details,
    )
    if not user:
        return _err(msg)
    device_id = _device_id_from(request, body)
    device_state = "not_requested"
    device = None
    if device_id:
        device, device_state = appusers.ensure_device(
            user,
            device_id,
            name=str(body.get("device_name") or ""),
            model=str(body.get("device_model") or ""),
            platform=str(body.get("platform") or ""),
            ip=_ip(request),
        )
    sess = appusers.issue_session(user["id"], device_id=device_id, ip=_ip(request), ua=_ua(request))
    success_msg = "注册成功"
    warnings = registration_details.get("warnings") or []
    if warnings:
        success_msg += "；" + "；".join(warnings)
    return {
        "code": 0,
        "msg": success_msg,
        "token": sess["token"],
        "expire_at": sess["expire_at"],
        "user": _user_payload(user, session={"device_id": device_id, **sess}),
        "redemption": registration_details or None,
        **_device_payload(device, device_state),
    }


@router.post("/api/v1/app/login")
async def app_login(request: Request):
    body = await _body(request)
    username = str(body.get("username") or "").strip()
    password = str(body.get("password") or "")
    if not username or not password:
        return _err("username 与 password 不能为空")
    device_id = _device_id_from(request, body)
    got, msg = appusers.login(
        username,
        password,
        device_id=device_id,
        device_name=str(body.get("device_name") or ""),
        device_model=str(body.get("device_model") or ""),
        platform=str(body.get("platform") or ""),
        ip=_ip(request),
        ua=_ua(request),
    )
    if not got:
        return _err(msg, 40102, 401)
    user = got["user"]
    device = got["device"]
    state = got["device_state"]
    payload = {
        "code": 0,
        "msg": "ok" if state in ("ok", "created", "reactivated", "not_requested")
               else {"expired": "账号已到期，请购买套餐或兑换续期", "limit": "设备数已达上限，请先解绑旧设备", "quota_exhausted": "解析配额不足，请联系管理员", "owned": "设备已绑定其他用户"}.get(state, "该设备已被撤销授权，请重新获取匹配码"),
        "token": got["session"]["token"],
        "expire_at": got["session"]["expire_at"],
        "user": _user_payload(user, session=got["session"]),
        **_device_payload(device, state),
    }
    if state == "limit":
        max_devices = effective_max_devices(user)
        payload["hint"] = (
            f"账号最多授权 {max_devices} 台设备，请先在「我的设备」中解绑，"
            "或联系管理员调整配额。"
        )
        payload["devices"] = appusers.list_devices(user_id=user["id"], size=100)["items"]
    return payload


@router.get("/api/v1/app/me")
async def app_me(request: Request):
    user, sess, deny = await _require_user(request, allow_expired=True)
    if deny:
        return deny
    return {"code": 0, "msg": "ok", "user": _user_payload(user, session=sess)}


@router.patch("/api/v1/app/me")
async def app_update_me(request: Request):
    user, sess, deny = await _require_user(request)
    if deny:
        return deny
    body = await _body(request)
    updated, msg = appusers.update(
        user["id"], {k: body[k] for k in ("nick", "phone", "email") if k in body}
    )
    if not updated:
        return _err(msg)
    return {"code": 0, "msg": "已更新", "user": _user_payload(updated, session=sess)}


@router.post("/api/v1/app/password")
async def app_change_password(request: Request):
    user, sess, deny = await _require_user(request)
    if deny:
        return deny
    body = await _body(request)
    old = str(body.get("old_password") or body.get("old") or "")
    new = str(body.get("new_password") or body.get("new") or "")
    ok, msg = appusers.change_password(user["id"], old, new)
    if not ok:
        return _err(msg, 40003, 400)
    # 改密会吊销全部旧会话；这里给当前请求签发一个新令牌，避免用户立刻掉线。
    fresh = appusers.issue_session(
        user["id"], device_id=sess.get("device_id") or "", ip=_ip(request), ua=_ua(request)
    )
    return {"code": 0, "msg": "密码已修改，旧会话已全部下线", "token": fresh["token"],
            "expire_at": fresh["expire_at"]}


@router.post("/api/v1/app/logout")
async def app_logout(request: Request):
    user, sess, deny = await _require_user(request, allow_expired=True)
    if deny:
        return deny
    appusers.revoke_session(sess["token"])
    return {"code": 0, "msg": "已退出登录"}


# ---------------------------------------------------------------------------
# 公开：设备
# ---------------------------------------------------------------------------
@router.get("/api/v1/app/devices")
async def app_devices(request: Request):
    user, _sess, deny = await _require_user(request)
    if deny:
        return deny
    items = appusers.list_devices(user_id=user["id"], size=100)["items"]
    return {
        "code": 0,
        "msg": "ok",
        "items": items,
        "quota": _device_quota(user),
    }


@router.post("/api/v1/app/match")
async def app_match(request: Request):
    body = await _body(request)
    device_id = _device_id_from(request, body)
    if not device_id:
        return _err("缺少 device_id")
    return {"code": 0, "msg": "ok", "match": appusers.create_match(device_id, str(body.get("secret") or ""))}


@router.post("/api/v1/app/bind")
async def app_bind(request: Request):
    user, _sess, deny = await _require_user(request)
    if deny: return deny
    body = await _body(request)
    code = str(body.get("code") or body.get("match_code") or "").strip()
    name = str(body.get("device_name") or "")
    # 先按"未授权设备激活码"绑定（官方客户端只改域名时走这条），再回落到客户端匹配码
    device, state = pending.bind(user, code=code, name=name, ip=_ip(request))
    if not device and state == "not_found":
        device, state = appusers.bind_match(user, code, str(body.get("secret") or ""), name=name, model=str(body.get("device_model") or ""), platform=str(body.get("platform") or ""), ip=_ip(request))
    if not device: return _err(state, 40303, 403)
    return {"code": 0, "msg": "绑定成功", "device": appusers.public_device(device), "state": state, "quota": appusers.quota_status(user)}


@router.post("/api/v1/app/match/poll")
async def app_match_poll(request: Request):
    from ..authorization import poll_match
    body = await _body(request)
    result = poll_match(str(body.get("code") or ""), str(body.get("poll_token") or ""))
    if result is None: return _err("匹配已过期、凭证无效或已领取，请重新获取匹配码", 40102, 401)
    return {"code": 0, "msg": "ok", **result}


@router.post("/api/v1/app/devices")
async def app_authorize_device(request: Request):
    user, _sess, deny = await _require_user(request)
    if deny:
        return deny
    body = await _body(request)
    device_id = _device_id_from(request, body)
    if not device_id:
        return _err("缺少设备标识（X-Device-Id 或 device_id）", 40302, 400)
    device, state = appusers.ensure_device(
        user,
        device_id,
        name=str(body.get("device_name") or body.get("name") or ""),
        model=str(body.get("device_model") or body.get("model") or ""),
        platform=str(body.get("platform") or ""),
        ip=_ip(request),
    )
    if state in ("quota_exhausted", "owned"):
        return _err("解析配额不足或设备已属于其他用户，请使用匹配码绑定", 40303, 403)
    if state == "limit":
        max_devices = effective_max_devices(user)
        return JSONResponse(
            {
                "code": 40301,
                "msg": f"设备数已达上限（{max_devices} 台），请先解绑旧设备",
                "quota": _device_quota(user),
                "items": appusers.list_devices(user_id=user["id"], size=100)["items"],
            },
            status_code=403,
        )
    return {"code": 0, "msg": "设备已授权" if state == "created" else "设备状态已更新",
            **_device_payload(device, state)}


def _find_user_device(user_id: int, ref: str) -> dict | None:
    ref = str(ref or "").strip()
    if not ref:
        return None
    if ref.isdigit():
        row = appusers.get_device(int(ref))
        if row and int(row["user_id"]) == int(user_id):
            return row
    return appusers.get_user_device(user_id, ref)


@router.post("/api/v1/app/devices/{ref}/authorize")
async def app_reauth_device(ref: str, request: Request):
    user, _sess, deny = await _require_user(request)
    if deny:
        return deny
    row = _find_user_device(user["id"], ref)
    if not row:
        return _err("设备不存在", 40401, 404)
    device, state = appusers.ensure_device(
        user, row["device_id"], name=row.get("name") or "", model=row.get("model") or "",
        platform=row.get("platform") or "", ip=_ip(request),
    )
    if state in ("quota_exhausted", "owned"):
        return _err("解析配额不足或设备已属于其他用户，请使用匹配码绑定", 40303, 403)
    if state == "limit":
        return _err(f"设备数已达上限（{effective_max_devices(user)} 台），请先解绑旧设备", 40301, 403)
    return {"code": 0, "msg": "设备已重新授权", **_device_payload(device, state)}


@router.delete("/api/v1/app/devices/{ref}")
async def app_delete_device(ref: str, request: Request):
    user, _sess, deny = await _require_user(request)
    if deny:
        return deny
    row = _find_user_device(user["id"], ref)
    if not row:
        return _err("设备不存在", 40401, 404)
    appusers.delete_device(row["id"])
    return {
        "code": 0,
        "msg": "设备已解绑",
        "quota": _device_quota(user),
    }


# ---------------------------------------------------------------------------
# 公开：待授权设备（官方客户端只改域名、不带凭据时）
# ---------------------------------------------------------------------------
def _pending_error(state: str) -> str:
    return "激活码无效、已使用或设备已被授权" if state == "not_found" else (state or "授权失败")


@router.get("/api/v1/app/pending-devices")
async def app_pending_devices(request: Request):
    """同局域网内正在请求、但尚未授权的设备（自动刷新用，只读）。"""
    user, _sess, deny = await _require_user(request)
    if deny:
        return deny
    try:
        limit = int(request.query_params.get("limit") or 30)
    except ValueError:
        limit = 30
    return {"code": 0, "msg": "ok", "items": pending.list_pending(_ip(request), limit=limit)}


@router.post("/api/v1/app/pending-devices/{ref}/bind")
async def app_bind_pending_device(ref: str, request: Request):
    """按列表里的记录授权（要求同局域网；跨网络请用激活码）。"""
    user, _sess, deny = await _require_user(request)
    if deny:
        return deny
    body = await _body(request)
    device, state = pending.bind(user, ref=ref, name=str(body.get("device_name") or ""), ip=_ip(request))
    if not device:
        return _err(_pending_error(state), 40303, 403)
    return {"code": 0, "msg": "设备已授权", "device": appusers.public_device(device), "state": state, "quota": appusers.quota_status(user)}


@router.post("/api/v1/app/pending-devices/bind-code")
async def app_bind_pending_code(request: Request):
    """按 8 位激活码授权（客户端报错里/电视屏幕上的码）。"""
    user, _sess, deny = await _require_user(request)
    if deny:
        return deny
    body = await _body(request)
    code = str(body.get("code") or "").strip()
    if not code:
        return _err("缺少激活码")
    device, state = pending.bind(user, code=code, name=str(body.get("device_name") or ""), ip=_ip(request))
    if not device:
        return _err(_pending_error(state), 40303, 403)
    return {"code": 0, "msg": "设备已授权", "device": appusers.public_device(device), "state": state, "quota": appusers.quota_status(user)}


# ---------------------------------------------------------------------------
# 管理端：服务用户
# ---------------------------------------------------------------------------
async def _admin(authorization: str | None) -> JSONResponse | None:
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    return None


@router.get("/admin/api/app-users")
async def admin_app_users(
    keyword: str = "",
    page: int = 1,
    size: int = 20,
    authorization: str | None = Header(default=None),
):
    deny = await _admin(authorization)
    if deny:
        return deny
    data = appusers.list_users(keyword=keyword, page=page, size=size)
    return {"code": 0, "msg": "ok", **data, "stats": appusers.stats()}


@router.post("/admin/api/app-users")
async def admin_create_app_user(request: Request, authorization: str | None = Header(default=None)):
    deny = await _admin(authorization)
    if deny:
        return deny
    body = await _body(request)
    user, msg = appusers.register(
        str(body.get("username") or ""),
        str(body.get("password") or ""),
        nick=str(body.get("nick") or ""),
        phone=str(body.get("phone") or ""),
        email=str(body.get("email") or ""),
        max_devices=body.get("max_devices"),
        status=body.get("status", 1),
        expire_at=body.get("expire_at"),
        remark=str(body.get("remark") or ""),
        parse_limit=body.get("parse_limit"),
        quota_reset=body.get("quota_reset"),
        expire_days=body.get("expire_days"),
    )
    if not user:
        return _err(msg)
    return {"code": 0, "msg": "创建成功", "user": appusers.public(user)}


@router.patch("/admin/api/app-users/{user_id}")
async def admin_update_app_user(
    user_id: int, request: Request, authorization: str | None = Header(default=None)
):
    deny = await _admin(authorization)
    if deny:
        return deny
    body = await _body(request)
    user, msg = appusers.update(user_id, body)
    if not user:
        return _err(msg, 40401 if msg == "用户不存在" else 40001, 404 if msg == "用户不存在" else 400)
    return {"code": 0, "msg": "已更新", "user": appusers.public(user)}


@router.delete("/admin/api/app-users/{user_id}")
async def admin_delete_app_user(user_id: int, authorization: str | None = Header(default=None)):
    deny = await _admin(authorization)
    if deny:
        return deny
    if not appusers.get(user_id):
        return _err("用户不存在", 40401, 404)
    appusers.delete(user_id)
    return {"code": 0, "msg": "已删除"}


@router.post("/admin/api/app-users/{user_id}/password")
async def admin_reset_app_password(
    user_id: int, request: Request, authorization: str | None = Header(default=None)
):
    deny = await _admin(authorization)
    if deny:
        return deny
    body = await _body(request)
    ok, msg = appusers.set_password(user_id, str(body.get("password") or ""))
    if not ok:
        return _err(msg)
    return {"code": 0, "msg": "密码已重置，该用户全部会话已下线"}


@router.post("/admin/api/app-users/{user_id}/revoke")
async def admin_revoke_app_sessions(user_id: int, authorization: str | None = Header(default=None)):
    deny = await _admin(authorization)
    if deny:
        return deny
    n = appusers.revoke_sessions(user_id)
    return {"code": 0, "msg": f"已下线 {n} 个会话"}


@router.get("/admin/api/app-users/{user_id}/devices")
async def admin_user_devices(user_id: int, authorization: str | None = Header(default=None)):
    deny = await _admin(authorization)
    if deny:
        return deny
    return {"code": 0, "msg": "ok", **appusers.list_devices(user_id=user_id, size=100)}


@router.post("/admin/api/app-users/{user_id}/devices")
async def admin_authorize_user_device(
    user_id: int, request: Request, authorization: str | None = Header(default=None)
):
    deny = await _admin(authorization)
    if deny:
        return deny
    body = await _body(request)
    device_id = _device_id_from(request, body)
    if not device_id:
        return _err("device_id 不能为空")
    device, state = appusers.authorize_device(
        user_id,
        device_id,
        name=str(body.get("device_name") or body.get("name") or ""),
        model=str(body.get("device_model") or body.get("model") or ""),
        platform=str(body.get("platform") or ""),
        ip=_ip(request),
        force=bool(body.get("force", True)),
    )
    if not device:
        return _err(state if state != "limit" else "设备数已达上限", 40301, 403)
    fields, msg = _defn_fields(body)
    if msg:
        return _err(msg)
    if fields:
        _save_defn_fields(device["id"], fields)
        device = appusers.get_device(device["id"])
    return {"code": 0, "msg": "设备已授权", **_device_payload(device, state)}


@router.get("/admin/api/app-users/{user_id}/sessions")
async def admin_user_sessions(user_id: int, authorization: str | None = Header(default=None)):
    deny = await _admin(authorization)
    if deny:
        return deny
    t = db.now()
    items = db.rows(
        "SELECT id,device_id,ip,ua,created_at,expire_at,revoked FROM app_sessions"
        " WHERE user_id=? ORDER BY id DESC LIMIT 100",
        (user_id,),
    )
    for it in items:
        it["state"] = "revoked" if it["revoked"] else ("active" if it["expire_at"] > t else "expired")
        it["expire_in"] = max(0, int(it["expire_at"]) - t)
    return {"code": 0, "msg": "ok", "items": items}


@router.post("/admin/api/app-sessions/{session_id}/revoke")
async def admin_revoke_session(session_id: int, authorization: str | None = Header(default=None)):
    deny = await _admin(authorization)
    if deny:
        return deny
    db.execute("UPDATE app_sessions SET revoked=1 WHERE id=?", (session_id,))
    return {"code": 0, "msg": "会话已下线"}


# ---------------------------------------------------------------------------
# 管理端：设备
# ---------------------------------------------------------------------------
@router.get("/admin/api/app-devices")
async def admin_app_devices(
    keyword: str = "",
    status: str = "",
    page: int = 1,
    size: int = 20,
    authorization: str | None = Header(default=None),
):
    deny = await _admin(authorization)
    if deny:
        return deny
    data = appusers.list_devices(keyword=keyword, status=status, page=page, size=size)
    return {"code": 0, "msg": "ok", **data, "stats": appusers.stats()}


@router.patch("/admin/api/app-devices/{device_id}")
async def admin_update_app_device(
    device_id: int, request: Request, authorization: str | None = Header(default=None)
):
    deny = await _admin(authorization)
    if deny:
        return deny
    row = appusers.get_device(device_id)
    if not row:
        return _err("设备不存在", 40401, 404)
    body = await _body(request)
    sets, args = [], []
    if "status" in body:
        sets.append("status=?")
        args.append(1 if int(body.get("status") or 0) else 0)
    for key in ("name", "model", "platform", "remark"):
        if key in body:
            sets.append(f"{key}=?")
            args.append(str(body[key] or ""))
    fields, msg = _defn_fields(body)
    if msg:
        return _err(msg)
    for key, value in fields.items():
        sets.append(f"{key}=?")
        args.append(value)
    if not sets:
        return _err("没有可更新字段")
    args.append(device_id)
    db.execute(f"UPDATE app_devices SET {', '.join(sets)} WHERE id=?", args)
    return {"code": 0, "msg": "已更新", "device": appusers.public_device(appusers.get_device(device_id))}


@router.delete("/admin/api/app-devices/{device_id}")
async def admin_delete_app_device(device_id: int, authorization: str | None = Header(default=None)):
    deny = await _admin(authorization)
    if deny:
        return deny
    if not appusers.get_device(device_id):
        return _err("设备不存在", 40401, 404)
    appusers.delete_device(device_id)
    return {"code": 0, "msg": "已删除"}


@router.get("/admin/api/app-stats")
async def admin_app_stats(authorization: str | None = Header(default=None)):
    deny = await _admin(authorization)
    if deny:
        return deny
    return {"code": 0, "msg": "ok", "data": appusers.stats()}
