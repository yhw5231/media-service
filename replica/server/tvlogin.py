"""客户端登录协议的忠实实现（服务端扮演客户端）。

复刻自 `com.tencent.qqlive.modules.vb.loginservice.LoginRequestModel`：

    POST https://pbaccess.video.qq.com/trpc.video_ucenter.auth_center.AuthCenter/Login
         Content-Type: application/x-protobuf
         body = LoginRequest{
           1: repeated LoginToken   —— 票据（QQ access_token / 微信 code / 手机验证码）
           2: from                 —— 来源场景
           3: DevInfo               —— guid/devid/qimei36/plat_type
           4: app_type              —— 端类型（手机腾讯视频 1000）
           5: is_user_initiative
           6: use_video_server_token
           7: user_quick_login
           9: SignInfo              —— 风控签名
         }
    响应 LoginResponse{inner_token, qquser_token_info, wxuser_token_info, ...}

    续期：POST .../AuthCenter/RefreshToken   body = RefreshTokenRequest{...}
    登出：POST .../AuthCenter/Logout

票据种类（TokenKeyType，见 docs/02）：
    1 QQ_STRONG  2 QQ_WEAK  6 QQ_CODE  21 QQ_CODE_BIND  24 WX_CODE  23 WX_TOKEN
    17 PHONE_VERIFY_CODE  18 PHONE_ONE_CLICK  27 TEL_PHONE  33 VIDEO_PHONE

说明：本模块**只讲协议**，不内置任何腾讯 appid/secret。要真正登录成功，需要你
自己的 QQ互联/微信开放平台应用凭据（环境变量注入），或直接导入已有票据。
"""
from __future__ import annotations

import json
from typing import Any

import httpx

from . import settings_service, upstream

from . import proto, qimei_gen
from .config import PLATFORM_ANDROID, SDTFROM_ANDROID

PB_BASE = "https://pbaccess.video.qq.com"
LOGIN_PATH = "/trpc.video_ucenter.auth_center.AuthCenter/Login"
REFRESH_PATH = "/trpc.video_ucenter.auth_center.AuthCenter/RefreshToken"
LOGOUT_PATH = "/trpc.video_ucenter.auth_center.AuthCenter/Logout"

UA = (
    "Mozilla/5.0 (Linux; Android 14; Pixel 8 Build/UQ1A.240205.004) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Version/4.0 Chrome/120.0.6099.230 Mobile Safari/537.36"
)


def build_headers(dev: dict, *, pb: bool = True) -> dict[str, str]:
    """尽量贴近客户端 VBPBRequest 的请求头（未知字段不臆造，缺失就用最小集）。"""
    h = {
        "User-Agent": UA,
        # ↓ 这两个头是打通 pbaccess 的关键：缺了返回 {"ret":20607}，
        #   带了才会真正转发到 QQ/微信校验（实测见 docs/13 §实测）
        "Origin": "https://v.qq.com",
        "Referer": "https://v.qq.com/",
        "Content-Type": "application/x-protobuf" if pb else "application/json",
        "Accept": "application/x-protobuf",
        "Accept-Encoding": "gzip",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "q-guid": str(dev.get("guid") or ""),
        "qimei36": str(dev.get("qimei36") or ""),
        "app-ver": settings_service.app_version(),
        "plat-type": str(dev.get("plat_type") or PLATFORM_ANDROID),
    }
    return {k: v for k, v in h.items() if v}


def make_dev(guid: str, qimei36: str = "", devid: str = "",
             plat_type: str = PLATFORM_ANDROID, *, model: str = "",
             os_ver: str = "", qimei16: str = "",
             require_qimei: bool = True) -> dict:
    """构造 `DevInfo`（登录/续期共用）。

    ⚠️ 设备身份必须来自 `server.identity.ensure()`：qimei36 必须是 36 位 hex。
    旧实现用 `guid[:36]` 兜底（guid 是 32 位 md5 → 只有 32 位假 qimei），已移除。
    `require_qimei=False` 只给离线探针脚本用，会显式发送空 qimei，不会伪造。
    """
    guid = str(guid or "").strip()
    if not guid:
        raise ValueError("make_dev: guid 不能为空（请先 identity.ensure()）")
    q36 = str(qimei36 or "").strip()
    if not qimei_gen.valid_qimei36(q36):
        if require_qimei:
            raise ValueError(
                "make_dev: qimei36 必须是 36 位十六进制（官方形态），"
                f"收到 {q36!r}。请先用 server.identity.ensure() 取设备身份，"
                "禁止用 guid 截断兜底。")
        q36 = ""
    return {
        "plat_type": int(plat_type),
        "push_token": "",
        "guid": guid,
        "devid": str(devid or f"dev_{guid[:12]}"),
        "from_info": "replica",
        "qimei36": q36,
        "qimei16": str(qimei16 or (q36[:16] if q36 else "")),
        "model": str(model or ""),
        "os_ver": str(os_ver or ""),
    }


def dev_identity(guid: str = "", *, owner: str = "", qimei36: str = "",
                 devid: str = "", model: str = "", os_ver: str = "",
                 platform: str = PLATFORM_ANDROID,
                 sdtfrom: str = SDTFROM_ANDROID) -> dict:
    """按 guid / owner 取（或首次创建）稳定设备身份，并转成 `DevInfo`。

    登录、续期、探针脚本统一走这里，保证 dev_info 与账号落库的身份同源。
    """
    from . import identity

    ident = identity.ensure(
        owner=owner, guid=guid, qimei36=qimei36, devid=devid,
        model=model, os_ver=os_ver, platform=platform, sdtfrom=sdtfrom,
    )
    return make_dev(ident["guid"], ident["qimei36"], ident["devid"],
                    model=model, os_ver=os_ver)


def probe_dev(guid: str) -> dict:
    """离线探针用：不注册 qimei、不伪造，qimei36 显式留空。"""
    return make_dev(guid, "", "", require_qimei=False)


def _safe_int(v) -> int:
    try:
        return int(str(v).strip())
    except Exception:
        return 0


def make_token(
    key_type: int,
    value: str,
    *,
    uin: int | str = 0,
    appid: str = "",
    tokenid: str = "",
    code: str = "",
    refresh_value: str = "",
    third_appid: str = "",
) -> dict:
    return {
        "token_key_type": int(key_type),
        "token_appid": appid,
        "token_uin": _safe_int(uin),
        "tokenid": tokenid,
        "token_value": value,
        "token_code": code,
        "refresh_value": refresh_value,
        "third_appid": third_appid,
    }


def build_login_request(
    tokens: list[dict],
    dev: dict,
    *,
    from_scene: int = 0,
    app_type: int = 1000,
    is_user_initiative: bool = True,
    use_video_server_token: bool = True,
    user_quick_login: bool = False,
    sign_info: dict | None = None,
) -> bytes:
    body = {
        "login_token_list": tokens,
        "from": from_scene,
        "dev_info": dev,
        "app_type": app_type,
        "is_user_initiative": is_user_initiative,
        "use_video_server_token": use_video_server_token,
        "user_quick_login": user_quick_login,
    }
    if sign_info:
        body["sign_info"] = sign_info
    return proto.encode(proto.LOGIN_REQUEST, body)


def parse_login_response(raw: bytes) -> dict[str, Any]:
    data = proto.decode(proto.LOGIN_RESPONSE, raw)
    return normalize_login(data)


def normalize_login(data: dict) -> dict[str, Any]:
    """把 LoginResponse 摊平成账号池需要的字段。"""
    qq = data.get("qquser_token_info") or {}
    wx = data.get("wxuser_token_info") or {}
    inner = data.get("inner_token") or {}
    user = data.get("user_token_info") or {}
    src = qq if qq else wx

    access = qq.get("access_token") or wx.get("access_token") or user.get("access_token") or ""
    refresh = qq.get("refresh_token") or wx.get("refresh_token") or ""
    expire_at = qq.get("access_token_expiretime") or wx.get("access_token_expiretime") or inner.get("expire_time") or 0
    return {
        "ok": bool(access),
        "raw": data,
        "login_type": 1 if qq else (2 if wx else 0),
        "uin": qq.get("qq_uin") or "",
        "openid": qq.get("qq_openid") or wx.get("wx_openid") or user.get("open_id") or "",
        "nick": qq.get("qq_nick_name") or wx.get("wx_nick_name") or user.get("nick_name") or "",
        "avatar": qq.get("qq_faceimage_url") or wx.get("wx_faceimage_url") or user.get("faceimage_url") or "",
        "access_token": access,
        "refresh_token": refresh,
        "expire_at": int(expire_at or 0),
        "vuser": inner.get("vuser"),
        "vsession_key": inner.get("vsession_key"),
        "is_openplatform_overdue": bool(data.get("is_openplatform_overdue")),
        "next_logintype": data.get("next_logintype") or "",
        "bnew_user": bool(data.get("bnew_user")),
    }


async def login(
    tokens: list[dict],
    dev: dict,
    *,
    timeout: float = 20.0,
    live: bool = True,
    extra_headers: dict | None = None,
) -> dict[str, Any]:
    """执行一次真实登录请求。

    live=False 时只做协议校验（返回将要发送的字节长度与 hex 片段），便于离线联调。
    """
    body = build_login_request(tokens, dev)
    headers = build_headers(dev)
    if extra_headers:
        headers.update(extra_headers)
    if not live:
        return {
            "ok": False,
            "mode": "dry-run",
            "request_bytes": len(body),
            "request_hex": body[:64].hex(),
            "url": PB_BASE + LOGIN_PATH,
            "headers": headers,
        }

    async with upstream.async_client(timeout=timeout, follow_redirects=True) as client:
        r = await client.post(PB_BASE + LOGIN_PATH, content=body, headers=headers)
    out: dict[str, Any] = {
        "ok": False,
        "http_status": r.status_code,
        "url": PB_BASE + LOGIN_PATH,
        "content_type": r.headers.get("content-type", ""),
    }
    if r.status_code == 200 and r.content:
        try:
            parsed = parse_login_response(r.content)
            parsed["http_status"] = r.status_code
            return parsed
        except Exception as exc:  # noqa: BLE001
            out["error"] = f"protobuf 解析失败: {exc}"
            out["body_hex"] = r.content[:64].hex()
            return out
    out["error"] = (r.text or "")[:300] or f"HTTP {r.status_code}"
    return out


async def refresh(refresh_token: str, dev: dict, *, timeout: float = 20.0) -> dict[str, Any]:
    """真实续期请求（等价于 docs/03 的 RefreshToken）。"""
    body = proto.encode(proto.REFRESH_REQUEST, {
        "dev_info": dev,
        "login_token_list": [make_token(1, "", refresh_value=refresh_token)],
        "refreshtype_mask": 3,
        "use_video_server_token": True,
        "user_quick_login": True,
        "source": 0,
    })
    async with upstream.async_client(timeout=timeout, follow_redirects=True) as client:
        r = await client.post(PB_BASE + REFRESH_PATH, content=body, headers=build_headers(dev))
    if r.status_code == 200 and r.content:
        try:
            return normalize_login(proto.decode(proto.REFRESH_RESPONSE, r.content))
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "http_status": r.status_code, "error": f"解析失败: {exc}"}
    return {"ok": False, "http_status": r.status_code, "error": (r.text or "")[:300]}


async def getvinfo_live(
    vid: str,
    defn: str,
    access_token: str,
    guid: str,
    *,
    ckey: str = "",
    qimei: str = "",
    timeout: float = 20.0,
) -> dict[str, Any]:
    """真实请求 vv.video.qq.com/getvinfo（客户端同款参数，见 docs/04 §2）。"""
    params = {
        "otype": "json",
        "vid": vid,
        "defn": defn,
        "defnswitch": 1,
        "charge": 0,
        "platform": PLATFORM_ANDROID,
        "sdtfrom": SDTFROM_ANDROID,
        "appVer": settings_service.app_version(),
        "device": 33,
        "encryptVer": "5.1",
        "guid": guid,
        "retry": 0,
        "ipstack": 0,
        "spport": 1,
        "spgzip": 1,
        "cKey": ckey,
    }
    if qimei:
        params["qimei"] = qimei
        params["abuserid"] = qimei
    headers = {
        "User-Agent": UA,
        "Accept": "application/json",
        "Authorization": f"Bearer {access_token}" if access_token else "",
        "q-guid": guid,
        "qimei36": qimei,
        "app-ver": settings_service.app_version_code(),
    }
    headers = {k: v for k, v in headers.items() if v}
    async with upstream.async_client(timeout=timeout, follow_redirects=True) as client:
        r = await client.get("https://vv.video.qq.com/getvinfo", params=params, headers=headers)
    try:
        data = json.loads(r.text)
    except Exception:
        data = {"s": "f", "msg": r.text[:200]}
    return {"http_status": r.status_code, "data": data, "content_type": r.headers.get("content-type", "")}
