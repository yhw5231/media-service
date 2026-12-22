"""微信开放平台扫码授权，供管理端获取真实授权码并换取腾讯视频账号票据。

为什么要这个模块：
    本机确认页只能拿到"你手填的身份"，拿不到腾讯签发的 `vqq_access_token`。
    要真正用真实账号的资格去请求上游，必须走腾讯的扫码授权，把 `code` 换成
    `access_token`，再走 `AuthCenter/Login` 换视频侧令牌（docs/02）。

配置（环境变量，见 docker-compose.yml）：
    TVK_QQ_APPID / TVK_QQ_SECRET       QQ 互联应用（需在 q.qq.com 配置回调域名）
    TVK_WX_APPID / TVK_WX_SECRET       微信开放平台网站应用（需配置授权回调域）
    TVK_OAUTH_CALLBACK                 回调地址，例如 http://192.168.31.234:18710/oauth/callback

未配置 AppID/Secret 时，`available()` 返回 False，真实微信扫码会明确报错，不会回退到本机演示。
"""
from __future__ import annotations

import hashlib
import secrets
from typing import Any
from urllib.parse import quote, urlencode

import httpx

from . import upstream

from .config import OAUTH_CALLBACK, PUBLIC_BASE, QQ_APPID, QQ_SECRET, WX_APPID, WX_SECRET, public_base

QQ_AUTHORIZE = "https://graph.qq.com/oauth2.0/authorize"
QQ_TOKEN = "https://graph.qq.com/oauth2.0/token"
QQ_OPENID = "https://graph.qq.com/oauth2.0/me"
QQ_USERINFO = "https://graph.qq.com/user/get_user_info"

WX_AUTHORIZE = "https://open.weixin.qq.com/connect/qrconnect"
WX_TOKEN = "https://api.weixin.qq.com/sns/oauth2/access_token"
WX_USERINFO = "https://api.weixin.qq.com/sns/userinfo"

_STATES: dict[str, dict[str, Any]] = {}


def available(kind: str) -> bool:
    if kind == "wx":
        return bool(WX_APPID and WX_SECRET)
    return bool(QQ_APPID and QQ_SECRET)


def callback_url(request_host: str = "") -> str:
    if OAUTH_CALLBACK:
        return OAUTH_CALLBACK
    if not PUBLIC_BASE and request_host.startswith(("http://", "https://")):
        return f"{request_host.rstrip('/')}/oauth/callback"
    return f"{public_base(request_host)}/oauth/callback"


def authorize_url(kind: str, request_host: str = "", qr_id: str = "") -> tuple[str, str]:
    """返回 (授权页 URL, state)。state 会记住 kind 与二维码会话 id。"""
    now = __import__("time").time()
    for old_state, value in list(_STATES.items()):
        if now - float(value.get("created") or 0) > 600:
            _STATES.pop(old_state, None)
    state = secrets.token_urlsafe(16)
    _STATES[state] = {"kind": kind, "qr_id": qr_id, "created": now}
    cb = callback_url(request_host)
    if kind == "wx":
        q = {
            "appid": WX_APPID,
            "redirect_uri": cb,
            "response_type": "code",
            "scope": "snsapi_login",
            "state": state,
        }
        return f"{WX_AUTHORIZE}?{urlencode(q)}#wechat_redirect", state
    q = {
        "response_type": "code",
        "client_id": QQ_APPID,
        "redirect_uri": cb,
        "state": state,
        "scope": "get_user_info",
        "display": "pc",
    }
    return f"{QQ_AUTHORIZE}?{urlencode(q)}", state


def pop_state(state: str) -> dict | None:
    return _STATES.pop(state, None)


async def exchange_code(kind: str, code: str) -> dict[str, Any]:
    """用 code 换 access_token + 用户信息。返回统一结构。"""
    cb = callback_url()
    async with upstream.async_client(timeout=20, follow_redirects=True) as client:
        if kind == "wx":
            r = await client.get(WX_TOKEN, params={
                "appid": WX_APPID, "secret": WX_SECRET, "code": code, "grant_type": "authorization_code",
            })
            data = r.json()
            if "access_token" not in data:
                return {"ok": False, "msg": f"微信换取 token 失败：{data}"}
            openid = data.get("openid", "")
            access_token = data["access_token"]
            info = (await client.get(WX_USERINFO, params={
                "access_token": access_token, "openid": openid, "lang": "zh_CN",
            })).json()
            return {
                "ok": True,
                "kind": "wx",
                "ident": openid,
                "nick": info.get("nickname", ""),
                "avatar": info.get("headimgurl", ""),
                "access_token": access_token,
                "refresh_token": data.get("refresh_token", ""),
                "expire_at": data.get("expires_in", 7200),
                "unionid": data.get("unionid", ""),
            }

        # QQ：token 接口返回 querystring 形式
        r = await client.get(QQ_TOKEN, params={
            "grant_type": "authorization_code",
            "client_id": QQ_APPID, "client_secret": QQ_SECRET,
            "code": code, "redirect_uri": cb, "fmt": "json",
        })
        try:
            data = r.json()
        except Exception:
            data = {k: v[0] for k, v in __import__("urllib.parse", fromlist=["parse_qs"]).parse_qs(r.text).items()}
        if not data.get("access_token"):
            return {"ok": False, "msg": f"QQ 换取 token 失败：{r.text[:200]}"}
        access_token = data["access_token"]
        # 取 openid
        me = (await client.get(QQ_OPENID, params={"access_token": access_token, "fmt": "json"})).json()
        openid = str(me.get("openid", ""))
        info = (await client.get(QQ_USERINFO, params={
            "access_token": access_token, "oauth_consumer_key": QQ_APPID, "openid": openid,
        })).json()
        return {
            "ok": True,
            "kind": "qq",
            "ident": openid,
            "nick": info.get("nickname", ""),
            "avatar": info.get("figureurl_qq_2") or info.get("figureurl_qq_1", ""),
            "access_token": access_token,
            "refresh_token": data.get("refresh_token", ""),
            "expire_at": int(data.get("expires_in", 7776000)),
        }


def fingerprint(*parts: str) -> str:
    return hashlib.md5("|".join(parts).encode()).hexdigest()
