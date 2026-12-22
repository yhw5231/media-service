"""妖火 OAuth 2.0：服务端换票，浏览器绑定 state，一次性票据换取本地会话。"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
from urllib.parse import urlencode

import httpx

from .. import upstream
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse

from .. import appusers, db, membership, settings_service as settings
from .appusers import _body, _device_id_from, _device_payload, _err, _ip, _ua, _user_payload

router = APIRouter()
PREFIX = "/api/v1/app/oauth/yaohuo"
AUTHORIZE_URL = "https://yaohuo.me/OAuth/Authorize.aspx"
TOKEN_URL = "https://yaohuo.me/OAuth/Token.aspx"
PROFILE_URL = "https://yaohuo.me/OAuth/Profile.aspx"
COOKIE = "tvk_oauth_browser"
FLOW_TTL = 600
HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _config() -> dict:
    if not settings.get("app_oauth_enabled"):
        raise ValueError("第三方授权登录已关闭")
    config = {key: settings.get("app_oauth_" + key) for key in ("client_id", "client_secret", "redirect_uri")}
    if not all(config.values()):
        raise ValueError("管理员尚未完成妖火授权配置")
    return config


def _fingerprint(config: dict) -> str:
    return _hash(json.dumps(config, sort_keys=True))


@router.get("/api/v1/app/auth-config")
async def auth_config():
    ready = all(settings.get("app_oauth_" + key) for key in ("client_id", "client_secret", "redirect_uri"))
    return JSONResponse({
        "code": 0, "normal_register_enabled": bool(settings.get("app_register_enabled")),
        "oauth_enabled": bool(settings.get("app_oauth_enabled") and ready),
        "oauth_register_enabled": bool(settings.get("app_oauth_register_enabled")),
        "registration_code_required": bool(settings.get("app_register_code_required")),
        "registration_device_required": bool(settings.get("app_register_device_limit")),
        "oauth_provider": "yaohuo", "oauth_name": "妖火",
    }, headers=HEADERS)


@router.post(PREFIX + "/start")
async def oauth_start(request: Request):
    body = await _body(request)
    try:
        config = _config()
        raw_code = body.get("registration_code") or body.get("code") or ""
        hashed_code = membership.code_hash(raw_code) if raw_code else ""
        device_id = _device_id_from(request, body)
        if len(device_id) > 200:
            raise ValueError("设备标识最多 200 字")
    except ValueError as exc:
        return _err(str(exc))
    state = secrets.token_urlsafe(32)
    browser = request.cookies.get(COOKIE) or secrets.token_urlsafe(32)
    context = {"ip": _ip(request), "device_id": device_id,
               "device_name": str(body.get("device_name") or "")[:200],
               "device_model": str(body.get("device_model") or "")[:200],
               "platform": str(body.get("platform") or "")[:100],
               "code_hash": hashed_code, "config_hash": _fingerprint(config)}
    with db.cursor() as cur:
        cur.execute("DELETE FROM app_oauth_flows WHERE expires_at<=?", (db.now(),))
        cur.execute("INSERT INTO app_oauth_flows(state_hash,browser_hash,context_json,expires_at) VALUES(?,?,?,?)",
                    (_hash(state), _hash(browser), json.dumps(context), db.now() + FLOW_TTL))
    response = JSONResponse({"code": 0, "authorization_url": AUTHORIZE_URL + "?" + urlencode({
        "response_type": "code", "client_id": config["client_id"], "redirect_uri": config["redirect_uri"],
        "scope": "profile", "state": state,
    })}, headers=HEADERS)
    response.set_cookie(COOKIE, browser, max_age=FLOW_TTL, httponly=True, secure=True, samesite="lax", path=PREFIX)
    return response


async def _fetch_profile(config: dict, code: str) -> dict:
    # Only fixed HTTPS provider endpoints are contacted. No provider token reaches the client.
    async with upstream.async_client(timeout=20, follow_redirects=False) as client:
        response = await client.post(TOKEN_URL, data={
            "grant_type": "authorization_code", "code": code, **config,
        })
        response.raise_for_status()
        token = response.json()
        if not isinstance(token, dict) or token.get("error") or not isinstance(token.get("access_token"), str) or not token["access_token"]:
            raise ValueError("妖火授权换票失败，请重试")
        response = await client.get(PROFILE_URL, headers={"Authorization": "Bearer " + token["access_token"]})
        response.raise_for_status()
        return response.json()


def _identity(profile: dict) -> tuple[str, str]:
    if not isinstance(profile, dict):
        raise ValueError("妖火返回的用户资料无效")
    subject = str(profile.get("userid") or "")
    if not re.fullmatch(r"[1-9][0-9]{0,19}", subject):
        raise ValueError("妖火返回的用户标识无效")
    return subject, str(profile.get("nickname") or "妖火用户")[:80]


def _redirect(fragment: dict):
    return RedirectResponse("/bind#" + urlencode(fragment), status_code=303, headers=HEADERS)


@router.get(PREFIX + "/callback")
async def oauth_callback(request: Request):
    state = request.query_params.get("state", "")
    if not state or len(state) > 200:
        return _err("授权 state 无效或已过期，请重新发起登录")
    with db.cursor() as cur:
        cur.execute("BEGIN IMMEDIATE")
        flow = cur.execute("SELECT * FROM app_oauth_flows WHERE state_hash=?", (_hash(state),)).fetchone()
        browser = request.cookies.get(COOKIE, "")
        if (not flow or flow["status"] != "pending" or flow["expires_at"] <= db.now() or not browser
                or not hmac.compare_digest(flow["browser_hash"], _hash(browser))):
            return _err("授权 state 无效或已过期，请重新发起登录")
        cur.execute("UPDATE app_oauth_flows SET status='processing' WHERE state_hash=?", (_hash(state),))
        context = json.loads(flow["context_json"])
    try:
        config = _config()
        if _fingerprint(config) != context["config_hash"]:
            raise ValueError("授权配置已变更，请重新登录")
        code = request.query_params.get("code", "")
        if request.query_params.get("error") or not code or len(code) > 4096:
            raise ValueError("妖火授权已取消或失败，请重试")
        profile = await _fetch_profile(config, code)
        subject, nick = _identity(profile)
        username = "yh_" + subject
        # Never attach an external identity to a local account based on its username.
        if appusers.get_by_username(username):
            username += "_" + secrets.token_hex(3)
        registration_details: dict = {}
        user, msg = appusers.register(username, secrets.token_urlsafe(32), nick=nick,
            source="yaohuo", oauth_subject=subject, ip=context["ip"], device_id=context["device_id"],
            registration_code_hash=context["code_hash"], registration_details=registration_details)
        if not user:
            raise ValueError(msg)
        if appusers.user_state(user) == "disabled":
            raise ValueError("账号已停用，请联系管理员")
        ticket = secrets.token_urlsafe(32)
        stored_context = {**context, "code_hash": ""}
        warnings = registration_details.get("warnings") or []
        if warnings:
            stored_context["registration_notice"] = "授权注册成功；" + "；".join(warnings)
        db.execute("UPDATE app_oauth_flows SET status='ready',ticket_hash=?,user_id=?,expires_at=?,context_json=? WHERE state_hash=?",
                   (_hash(ticket), user["id"], db.now() + 120, json.dumps(stored_context), _hash(state)))
        return _redirect({"oauth_ticket": ticket})
    except httpx.HTTPError:
        message = "妖火授权服务暂不可用，请稍后重试"
    except (ValueError, TypeError) as exc:
        # JSON decoding errors should not expose upstream payloads or credentials.
        message = str(exc) if type(exc) is ValueError else "妖火返回的授权资料无效，请重试"
    db.execute("DELETE FROM app_oauth_flows WHERE state_hash=?", (_hash(state),))
    return _redirect({"oauth_error": message})


@router.post(PREFIX + "/exchange")
async def oauth_exchange(request: Request):
    body = await _body(request)
    ticket = body.get("ticket")
    if not isinstance(ticket, str) or not ticket or len(ticket) > 200:
        return _err("授权票据无效或已过期")
    try:
        _config()
    except ValueError as exc:
        return _err(str(exc))
    with db.cursor() as cur:
        cur.execute("BEGIN IMMEDIATE")
        flow = cur.execute("SELECT * FROM app_oauth_flows WHERE ticket_hash=?", (_hash(ticket),)).fetchone()
        browser = request.cookies.get(COOKIE, "")
        if (not flow or flow["status"] != "ready" or flow["expires_at"] <= db.now() or not browser
                or not hmac.compare_digest(flow["browser_hash"], _hash(browser))):
            return _err("授权票据无效或已过期")
        context = json.loads(flow["context_json"])
        user = cur.execute("SELECT * FROM app_users WHERE id=?", (flow["user_id"],)).fetchone()
        cur.execute("DELETE FROM app_oauth_flows WHERE state_hash=?", (flow["state_hash"],))
    if not user:
        return _err("账号不存在")
    result, msg = appusers.login_user(dict(user), device_id=context["device_id"],
        device_name=context["device_name"], device_model=context["device_model"],
        platform=context["platform"], ip=_ip(request), ua=_ua(request))
    if not result:
        return _err(msg, 40102, 401)
    notice = context.get("registration_notice") or "授权登录成功"
    return JSONResponse({"code": 0, "msg": notice,
        "token": result["session"]["token"], "expire_at": result["session"]["expire_at"],
        "user": _user_payload(result["user"], session=result["session"]),
        **_device_payload(result["device"], result["device_state"])}, headers=HEADERS)
