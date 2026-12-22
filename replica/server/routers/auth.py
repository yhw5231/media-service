"""登录相关接口（复刻 trpc.video_ucenter.auth_center.AuthCenter）。

原客户端链路（逆向结论，见 docs/02）：

    QQ/微信/手机号 前置 SDK ──> LoginToken（票据）
        │  token_key_type: 1 QQ_STRONG / 2 QQ_WEAK / 21 QQ_CODE_BIND / 24 WX_CODE
        │                  17 PHONE_VERIFY_CODE / 18 PHONE_ONE_CLICK / 33 VIDEO_PHONE ...
        ▼
    POST /trpc.video_ucenter.auth_center.AuthCenter/Login        （protobuf）
        body: LoginRequest{login_token_list, from, dev_info, app_type,
                           is_user_initiative, use_video_server_token,
                           user_quick_login, sign_info}
        resp: LoginResponse{inner_token, qquser_token_info, wxuser_token_info,
                            user_token_info, tel_bind_info, fvip_info,
                            bnew_user, next_logintype, extend_data}
        ▼
    客户端落库：vqq_access_token / vqq_refresh_token / vqq_openid / vqq_vuserid
"""
from __future__ import annotations

import hashlib
import random
import re
import time
from typing import Any

from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse, Response

from .. import db, proto, security, settings_service
from ..config import ACCESS_TOKEN_TTL

router = APIRouter()

LOGIN_TYPE_QQ = 1
LOGIN_TYPE_WX = 2
LOGIN_TYPE_PHONE = 3

TOKEN_KEY_TYPE_NAMES = {
    1: "QQ_STRONG",
    2: "QQ_WEAK",
    3: "QQ_VASKEY",
    4: "VUID",
    6: "QQ_CODE",
    15: "THIRD_APP_QQ",
    16: "THIRD_APP_WX",
    17: "PHONE_VERIFY_CODE",
    18: "PHONE_ONE_CLICK",
    21: "QQ_CODE_BIND",
    23: "WX_TOKEN",
    24: "WX_CODE",
    27: "TEL_PHONE",
    33: "VIDEO_PHONE",
    38: "VIDEO_SERVER_TOKEN",
    40: "PHONE_TOKEN",
}


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------
def _err(code: int, msg: str) -> dict[str, Any]:
    return {"code": code, "msg": msg, "inner_token": None}


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "0.0.0.0"


def upsert_device(dev: dict | None, ip: str = "") -> dict | None:
    if not dev:
        return None
    device_id = dev.get("devid") or dev.get("guid") or ""
    if not device_id:
        return None
    existed = db.row("SELECT * FROM devices WHERE device_id=?", (device_id,))
    t = db.now()
    if existed:
        db.execute(
            "UPDATE devices SET guid=?, ip=?, last_seen=? WHERE device_id=?",
            (dev.get("guid"), ip, t, device_id),
        )
    else:
        db.execute(
            "INSERT INTO devices(device_id,guid,model,os_ver,app_ver,ip,first_seen,last_seen)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (
                device_id,
                dev.get("guid"),
                dev.get("model") or "Replica Device",
                dev.get("os_ver") or "Android 14",
                dev.get("app_ver") or settings_service.app_version_code(),
                ip,
                t,
                t,
            ),
        )
    return db.row("SELECT * FROM devices WHERE device_id=?", (device_id,))


def find_or_create_user(login_type: int, ident: str, nick: str = "", avatar: str = "", phone: str = "") -> tuple[dict, bool]:
    """ident: QQ 的 uin / 微信的 openid / 手机号。"""
    if login_type == LOGIN_TYPE_QQ:
        user = db.row("SELECT * FROM users WHERE login_type=1 AND uin=?", (ident,))
    elif login_type == LOGIN_TYPE_WX:
        user = db.row("SELECT * FROM users WHERE login_type=2 AND openid=?", (ident,))
    else:
        user = db.row("SELECT * FROM users WHERE login_type=3 AND phone=?", (ident,))
    if user:
        db.execute("UPDATE users SET last_login_at=? WHERE id=?", (db.now(), user["id"]))
        return user, False

    t = db.now()
    default_nick = {
        LOGIN_TYPE_QQ: f"QQ用户{ident[-4:]}" if ident else "QQ用户",
        LOGIN_TYPE_WX: f"微信用户{ident[-4:]}" if ident else "微信用户",
        LOGIN_TYPE_PHONE: f"手机用户{ident[-4:]}" if ident else "手机用户",
    }[login_type]
    uid = db.execute(
        "INSERT INTO users(uin,openid,login_type,nick,avatar,phone,vuserid,is_vip,vip_type,status,created_at,last_login_at)"
        " VALUES(?,?,?,?,?,?,?,0,0,1,?,?)",
        (
            ident if login_type == LOGIN_TYPE_QQ else None,
            # 手机号也写入 openid 列作为登录标识：ux_users_identity 唯一索引按
            # (login_type, uin, openid) 判重，两列都为 NULL 时只能存在一个手机号用户。
            ident if login_type in (LOGIN_TYPE_WX, LOGIN_TYPE_PHONE) else None,
            login_type,
            nick or default_nick,
            avatar or f"/static/assets/avatar/{random.randint(1, 6)}.png",
            phone or (ident if login_type == LOGIN_TYPE_PHONE else None),
            f"vuserid_{hashlib.md5(ident.encode()).hexdigest()[:10]}",
            t,
            t,
        ),
    )
    return db.row("SELECT * FROM users WHERE id=?", (uid,)), True


def login_response(user: dict, tok: dict, is_new: bool, ip: str) -> dict[str, Any]:
    flat = security.token_bundle(user, tok)
    inner = {
        "vuser": int(hashlib.md5((user.get("vuserid") or "0").encode()).hexdigest()[:8], 16),
        "vsession_key": tok["access_token"],
        "expire_time": tok["expire_at"],
    }
    body: dict[str, Any] = {
        "code": 0,
        "msg": "ok",
        "inner_token": inner,
        "vuserver_token": inner,
        "bnew_user": is_new,
        "next_logintype": "",
        "extend_data": {"sdtfrom": tok.get("sdtfrom") or "", "platform": str(tok.get("platform") or "")},
        "tel_bind_info": {
            "is_bind": 1 if user.get("phone") else 0,
            "bind_type": 1 if user.get("phone") else 0,
            "bind_vuid": inner["vuser"],
            "nick_name": user.get("nick") or "",
            "face_url": user.get("avatar") or "",
            "has_property": False,
            "is_allow_bind": True,
        },
        "fvip_info": {"role": 0, "p_vuid": 0},
        "user_token_info": {
            "nick_name": user.get("nick") or "",
            "faceimage_url": user.get("avatar") or "",
            "open_id": user.get("openid") or user.get("uin") or "",
            "access_token": tok["access_token"],
            "user_type": int(user.get("login_type") or 0),
        },
        "vqq": flat,
        "ip": ip,
    }
    if user.get("login_type") == LOGIN_TYPE_QQ:
        body["qquser_token_info"] = {
            "qq_nick_name": user.get("nick") or "",
            "qq_faceimage_url": user.get("avatar") or "",
            "qq_uin": user.get("uin") or "",
            "qq_openid": user.get("openid") or "",
            "access_token": tok["access_token"],
            "refresh_token": tok["refresh_token"],
            "access_token_expiretime": tok["expire_at"],
        }
    elif user.get("login_type") == LOGIN_TYPE_WX:
        body["wxuser_token_info"] = {
            "wx_nick_name": user.get("nick") or "",
            "wx_faceimage_url": user.get("avatar") or "",
            "wx_openid": user.get("openid") or "",
            "access_token": tok["access_token"],
            "refresh_token": tok["refresh_token"],
            "access_token_expiretime": tok["expire_at"],
        }
    return body


def _maybe_pb(request: Request, payload: dict, schema: dict) -> Response:
    """当客户端要求 protobuf（?enc=pb 或 Accept: application/x-protobuf）时输出真实 PB 字节。"""
    enc = request.query_params.get("enc", "")
    accept = request.headers.get("accept", "")
    if enc != "pb" and "application/x-protobuf" not in accept:
        return JSONResponse(payload)
    return Response(content=proto.encode(schema, payload), media_type="application/x-protobuf")


def _pick_token_value(tokens: list[dict]) -> tuple[int, dict] | tuple[None, None]:
    """按客户端习惯，取列表中"强度最高"的一张票据（QQ_STRONG > QQ_CODE > ...）。"""
    if not tokens:
        return None, None
    priority = {1: 0, 6: 1, 21: 2, 2: 3, 24: 4, 23: 5, 17: 6, 18: 7, 27: 8, 33: 9}
    best = min(tokens, key=lambda t: priority.get(int(t.get("token_key_type") or 0), 99))
    return int(best.get("token_key_type") or 0), best


def authenticate_from_token(token_key_type: int, tok: dict) -> tuple[dict, bool]:
    """把 LoginToken 换算成账号。真实服务端是校验票据签名，复刻端退化为"票据即身份"。"""
    uin = str(tok.get("token_uin") or "")
    value = str(tok.get("token_value") or "")
    if token_key_type in (1, 2, 3, 6, 15, 21):
        ident = uin or value
        return find_or_create_user(LOGIN_TYPE_QQ, ident, nick=str(tok.get("token_code") or ""))
    if token_key_type in (16, 23, 24):
        ident = str(tok.get("third_appid") or value or uin)
        return find_or_create_user(LOGIN_TYPE_WX, ident)
    if token_key_type in (17, 18, 27, 33, 40):
        phone = re.sub(r"\D", "", str(tok.get("tokenid") or value or uin))
        return find_or_create_user(LOGIN_TYPE_PHONE, phone, phone=phone)
    ident = uin or value or "unknown"
    return find_or_create_user(LOGIN_TYPE_QQ, ident)


# ---------------------------------------------------------------------------
# 1. trpc 登录（PB 同构）
# ---------------------------------------------------------------------------
@router.post("/trpc.video_ucenter.auth_center.AuthCenter/Login")
@router.post("/trpc.anywhere_door.account.Account/Login")
async def trpc_login(request: Request):
    body = await request.json()
    ip = _client_ip(request)
    tokens: list[dict] = body.get("login_token_list") or body.get("login_token") or []
    dev = body.get("dev_info")
    upsert_device(dev, ip)

    if not tokens and body.get("login_type") and body.get("ident"):
        tokens = [{"token_key_type": int(body["login_type"]), "token_value": body["ident"], "token_uin": body.get("uin")}]

    token_key_type, tok = _pick_token_value(tokens)
    if tok is None:
        return _maybe_pb(request, _err(1001, "login_token_list is empty"), proto.LOGIN_RESPONSE)

    if int(body.get("app_type") or 0) not in (0, 1000, 1001):
        # 原服务按 app_type 区分端（1000=手机腾讯视频），复刻端仅做记录
        pass

    user, is_new = authenticate_from_token(token_key_type, tok)
    if int(user.get("status") or 1) == 0:
        return _maybe_pb(request, _err(1003, "account forbidden"), proto.LOGIN_RESPONSE)

    issued = security.issue_tokens(
        user["id"],
        {
            "device_id": (dev or {}).get("devid"),
            "guid": (dev or {}).get("guid"),
            "sdtfrom": body.get("sdtfrom") or "v1010",
            "platform": str((dev or {}).get("plat_type") or "10201"),
            "app_ver": str(body.get("app_ver") or settings_service.app_version_code()),
        },
    )
    payload = login_response(user, issued, is_new, ip)
    payload["detail"] = {
        "token_key_type": token_key_type,
        "token_key_type_name": TOKEN_KEY_TYPE_NAMES.get(token_key_type, "UNSPECIFIED"),
        "from": body.get("from"),
        "user_quick_login": body.get("user_quick_login"),
        "use_video_server_token": body.get("use_video_server_token"),
    }
    return _maybe_pb(request, payload, proto.LOGIN_RESPONSE)


# ---------------------------------------------------------------------------
# 2. 便捷登录入口（管理后台/联调用，语义等价于上一节）
# ---------------------------------------------------------------------------
@router.post("/api/v1/auth/qq/login")
async def qq_login(request: Request):
    body = await request.json()
    ident = str(body.get("uin") or body.get("openid") or body.get("code") or "").strip()
    if not ident:
        return JSONResponse({"code": 1001, "msg": "uin/openid/code 不能为空"}, status_code=400)
    user, is_new = find_or_create_user(
        LOGIN_TYPE_QQ, ident, nick=body.get("nick") or "", avatar=body.get("avatar") or ""
    )
    tok = security.issue_tokens(
        user["id"],
        {
            "device_id": body.get("devid") or f"dev_{ident}",
            "guid": body.get("guid") or hashlib.md5(ident.encode()).hexdigest(),
            "sdtfrom": "v1010",
            "platform": "10201",
            "app_ver": settings_service.app_version_code(),
        },
    )
    return JSONResponse(login_response(user, tok, is_new, _client_ip(request)))


@router.post("/api/v1/auth/wx/login")
async def wx_login(request: Request):
    body = await request.json()
    ident = str(body.get("openid") or body.get("code") or "").strip()
    if not ident:
        return JSONResponse({"code": 1001, "msg": "openid/code 不能为空"}, status_code=400)
    user, is_new = find_or_create_user(
        LOGIN_TYPE_WX, ident, nick=body.get("nick") or "", avatar=body.get("avatar") or ""
    )
    tok = security.issue_tokens(
        user["id"],
        {
            "device_id": body.get("devid") or f"dev_{ident}",
            "guid": body.get("guid") or hashlib.md5(ident.encode()).hexdigest(),
            "sdtfrom": "v1010",
            "platform": "10201",
            "app_ver": settings_service.app_version_code(),
        },
    )
    return JSONResponse(login_response(user, tok, is_new, _client_ip(request)))


_sms_codes: dict[str, tuple[str, int]] = {}


@router.post("/api/v1/auth/phone/sms")
async def send_sms(request: Request):
    """等价于原客户端 https://vip.video.qq.com/fcgi-bin/comm_cgi?name=spp_hlw_phone_login&cmd=25460"""
    body = await request.json()
    phone = re.sub(r"\D", "", str(body.get("phone") or ""))
    if not re.fullmatch(r"1\d{10}", phone):
        return JSONResponse({"code": 1002, "msg": "手机号格式不正确"}, status_code=400)
    code = f"{random.randint(0, 999999):06d}"
    _sms_codes[phone] = (code, db.now() + 300)
    return {"code": 0, "msg": "ok", "debug_code": code, "expire_in": 300}


@router.post("/api/v1/auth/phone/login")
async def phone_login(request: Request):
    body = await request.json()
    phone = re.sub(r"\D", "", str(body.get("phone") or ""))
    code = str(body.get("verify_code") or body.get("code") or "")
    saved = _sms_codes.get(phone)
    if saved and saved[1] > db.now():
        if code and code != saved[0]:
            return JSONResponse({"code": 1004, "msg": "验证码错误"}, status_code=400)
    elif code not in ("123456", ""):
        # 未申请验证码时，允许用演示码 123456 直接登录
        return JSONResponse({"code": 1004, "msg": "验证码已过期，请重新获取"}, status_code=400)
    user, is_new = find_or_create_user(LOGIN_TYPE_PHONE, phone, phone=phone)
    tok = security.issue_tokens(
        user["id"],
        {
            "device_id": body.get("devid") or f"dev_{phone}",
            "guid": body.get("guid") or hashlib.md5(phone.encode()).hexdigest(),
            "sdtfrom": "v1010",
            "platform": "10201",
            "app_ver": settings_service.app_version_code(),
        },
    )
    return JSONResponse(login_response(user, tok, is_new, _client_ip(request)))


# ---------------------------------------------------------------------------
# 3. 登出 / 我的信息
# ---------------------------------------------------------------------------
@router.post("/trpc.video_ucenter.auth_center.AuthCenter/Logout")
@router.post("/trpc.anywhere_door.account.Account/Logout")
async def logout(request: Request, authorization: str | None = Header(default=None)):
    tok = security.bearer(authorization)
    body: dict = {}
    try:
        body = await request.json()
    except Exception:
        pass
    if tok:
        security.revoke(tok["id"])
    else:
        # 客户端也会带 login_token 列表登出
        for t in body.get("login_token") or []:
            v = str(t.get("token_value") or "")
            found = security.find_token(v)
            if found:
                security.revoke(found["id"])
    return {"code": 0, "msg": "ok"}


@router.get("/api/v1/auth/me")
async def me(authorization: str | None = Header(default=None)):
    tok = security.bearer(authorization)
    if not tok:
        return JSONResponse({"code": 1401, "msg": "未登录"}, status_code=401)
    user = db.row("SELECT * FROM users WHERE id=?", (tok["user_id"],))
    return {
        "code": 0,
        "msg": "ok",
        "user": {
            "id": user["id"],
            "uin": user["uin"],
            "openid": user["openid"],
            "nick": user["nick"],
            "avatar": user["avatar"],
            "phone": user["phone"],
            "vuserid": user["vuserid"],
            "is_vip": user["is_vip"],
            "vip_type": user["vip_type"],
            "login_type": user["login_type"],
        },
        "token": {
            "access_token": tok["access_token"],
            "expire_at": tok["expire_at"],
            "expire_in": max(0, tok["expire_at"] - db.now()),
            "refresh_count": tok["refresh_count"],
            "guid": tok["guid"],
        },
    }
