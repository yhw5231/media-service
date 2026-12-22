"""`response_type=code` 线路：QQ 授权码 → 视频侧票据（绕开 skey 的唯一办法）。

两条"落点"（同一个 code，两个服务都能收）：

  A. auth_center（**已验证可打**，与 QQ_HULIAN 同一个传输）
       POST /trpc.video_ucenter.auth_center.AuthCenter/Login
       LoginToken{1: QQ_CODE(11), 2: appid, 5: code}          ← 码放 token_value
       假码 → trpc-func-ret=1112 `qq QQCodeLogin GetToken err..: qq api error code:100068,msg:invalid code`
       ⇒ 说明服务端会拿 code 去 QQ 换 token，封装正确，只等真码。

  B. anywhere_door（新账号中台，`com.tencent.video.login.kmm`）
       POST /trpc.anywhere_door.account.Account/Login
       LoginRequest{1: THIRD(1), 2: ThirdLoginRequest{1: OAUTH(1),
                    2: ThirdOauthLoginInfo{1: QQ(1), 2: app_id, 3: code}}}
       无码/假码 → trpc-func-ret=1100006 `unknown platform: 0`   ← 已修，见 docs/21 §9 §10
       ⇒ platform 在 RequestHead.version_info，用 HTTP 头 `trpc-trans-info`
         的 `qqlive_head`（RequestHead pb, base64）送进去；修好后假码 →
         `1107025 [1][100005] param code is wrong or lost`。
         现成实现在 `replica/server/applogin.account_login()`，探针 `tools/acc_login_probe.py`。

两者对 code 的要求完全相同：`response_type=code` 的**一次性授权码**（不是 access_token），
有效期约 10 分钟、只能换一次。access_token 当码用会被 QQ 判 `100068 invalid code`（已实测）。

签名（`m_authorize` 的 `sign`）与 `response_type=token` 那条完全一样：
    sign = md5(f"{pkg}_{md5(cert_der)}_{ts}")        # 官方包 pkg=com.tencent.qqlive,
                                                     # cert md5=106409a8f91a970d58beb2263ce7550f
"""
from __future__ import annotations

import hashlib
import json
import time
from typing import Any
from urllib.parse import urlencode

import httpx

from . import settings_service, upstream

from . import proto, trpc_frame, tvlogin

# --- 常量（全部来自官方包 dump，见 docs/17 §12 字段表）---------------------
QQ_PKG = "com.tencent.qqlive"
QQ_CERT_MD5 = "106409a8f91a970d58beb2263ce7550f"
QQ_APPID = "101795054"          # 腾讯视频（AuthCenter 侧 token_appid / ThirdOauthLoginInfo.app_id）
QQ_OAUTH_APPID = "101795054"    # m_authorize 的 client_id（本次扫码出票用的就是它）
QQ_AUTHORIZE_URL = "https://openmobile.qq.com/oauth2.0/m_authorize?"
QQ_REDIRECT_URI = "auth://tauth.qq.com/"
QQ_PF = "openmobile_android"

PATH_AUTH_LOGIN = "/trpc.video_ucenter.auth_center.AuthCenter/Login"
PATH_DOOR_LOGIN = "/trpc.anywhere_door.account.Account/Login"
HOST = "pbaccess.video.qq.com"

QQ_CODE_KEY_TYPE = 11        # TokenKeyType.QQ_CODE
LOGIN_TYPE_THIRD = 1         # LoginType.THIRD
THIRD_LOGIN_OAUTH = 1        # ThirdLoginType.OAUTH
THIRD_TYPE_QQ = 1            # ThirdType.QQ
THIRD_TYPE_WX = 2

# anywhere_door（classes18 · com/tencent/video/login/kmm）—— 字段号已按 smali 复核
KMM_LOGIN_REQ = {
    "login_type": (1, "int32"),                 # LoginType
    "third_login_request": (2, {
        "third_login_type": (1, "int32"),       # ThirdLoginType
        "oauth_request": (2, {
            "third_type": (1, "int32"),         # ThirdType: QQ=1 / WX=2
            "app_id": (2, "string"),
            "code": (3, "string"),              # ← 授权码在这里（不是 2 号）
            "is_phone_bind_forbidden": (4, "bool"),
        }),
    }),
    "phone_login_request": (3, {
        "phone_login_type": (1, "int32"),       # PhoneLoginType: ONE_CLICK=1 / CODE=2
        "code_login_info": (2, {"phone_number": (1, "string"),
                                "verification_code": (2, "string"),
                                "area_code": (3, "string")}),
        "one_click_info": (3, {"token": (1, "string")}),
        "extra_info": (7, {"qq_app_id": (1, "string"), "wx_app_id": (2, "string")}),
    }),
    "fvip_login_request": (4, {"origin_vuid": (1, "int64"), "origin_vusession": (2, "string"),
                               "target_vuid": (3, "int64")}),
    "sign_info": (5, {"qimei36": (1, "string"), "h38": (2, "string"),
                      "original_data": (3, "string"), "sign": (4, "string")}),
    "extra_info": (6, {"hw_authcode": (1, "string")}),
}

KMM_LOGIN_RESP = {
    "vuid": (1, "int64"),
    "vusession": (2, "string"),
    "vusession_expire_timestamp": (3, "int64"),
    "vurefresh": (4, "string"),
    "third_info": (5, {"third_type": (1, "int32"), "app_id": (2, "string"),
                       "open_id": (3, "string"), "access_token": (4, "string"),
                       "refresh_token": (5, "string")}),
    "user_info": (6, {"user_nick": (1, "string"), "user_head": (2, "string")}),
    "fvip_info": (7, {"role": (1, "int32"), "parent_vuid": (2, "int64"),
                      "granted_vuid": (3, "int64")}),
    "extra_info": (8, {"is_bind": (1, "bool"), "has_property": (2, "bool"),
                       "is_allow_bind": (3, "bool"), "im_token": (4, "string"),
                       "hw_str_info": (5, "string"), "hw_encrypt_info": (6, "string")}),
}

# anywhere_door 侧的 Refresh / Logout（保活用，字段号同上 dump）
KMM_REFRESH_REQ = {
    "vuid": (1, "int64"), "vusession": (2, "string"), "vurefresh": (3, "string"),
    "third_info": (4, KMM_LOGIN_RESP["third_info"][1]),
    "sign_info": (5, KMM_LOGIN_REQ["sign_info"][1]),
}


# ---------------------------------------------------------------------------
# 1. 出码：m_authorize + response_type=code
# ---------------------------------------------------------------------------
def qq_sign(ts: str | int, *, pkg: str = QQ_PKG, cert_md5: str = QQ_CERT_MD5) -> str:
    """`sign` = md5(pkg + "_" + md5(certDER) + "_" + time)，AuthAgent.smali:1243 同款。"""
    return hashlib.md5(f"{pkg}_{cert_md5}_{ts}".encode()).hexdigest()


async def start(redirect: str = QQ_REDIRECT_URI, *, appid: str = QQ_OAUTH_APPID,
                pkg: str = QQ_PKG, cert_md5: str = QQ_CERT_MD5,
                ts: str | int | None = None, style: str = "qr") -> dict[str, Any]:
    """生成 `m_authorize?...&response_type=code&...`。

    返回的 `url` 直接渲染成二维码即可；`sign`/`time` 一并给出便于复现。
    注意：`response_type=code` 时回调形如 `auth://tauth.qq.com/?code=XXXX&state=...`，
    `code` 只能用一次、约 10 分钟过期，**每次出码都要重新 start()**。
    """
    ts = str(int(time.time())) if ts is None else str(ts)
    sign = qq_sign(ts, pkg=pkg, cert_md5=cert_md5)
    q = {
        "client_id": appid,
        "pf": QQ_PF,
        "sign": sign,
        "time": ts,
        "display": "mobile",
        "response_type": "code",
        "redirect_uri": redirect,
        "cancel_display": "1",
        "switch": "1",
        "compat_v": "1",
        "style": style,
        "show_download_ui": "false",
    }
    url = QQ_AUTHORIZE_URL + urlencode(q)
    return {
        "ok": True,
        "url": url,
        "response_type": "code",
        "sign": sign,
        "time": ts,
        "appid": appid,
        "pkg": pkg,
        "cert_md5": cert_md5,
        "callback_expect": f"{redirect}?code=<一次性授权码>",
        "on_callback": "把 code 原样交给 complete(code)；不要缓存，只能换一次",
        "note": "sign 公式 = md5(pkg_md5(certDER)_time)；若 QQ 回 'sign 校验失败' 先对 time 的时钟偏差",
    }


# ---------------------------------------------------------------------------
# 2. 换票：两条落点
# ---------------------------------------------------------------------------
def _trpc(h: Any) -> dict[str, str]:
    keys = ("trpc-ret", "trpc-func-ret", "trpc-error-msg", "trpc-request-id")
    return {k: h.get(k) for k in keys if h.get(k)}


async def exchange_auth_center(code: str, *, appid: str = QQ_APPID,
                               dev: dict, timeout: float = 20.0) -> dict[str, Any]:
    """落点 A：`AuthCenter/Login` + `TokenKeyType=QQ_CODE(11)`（传输已验证可用）。

    `dev` 必须由 `server.identity.ensure()` 产出（guid + 36 位 qimei36），
    保证登录设备与后续落库/取流是同一台。
    """
    if not dev:
        raise ValueError("exchange_auth_center: dev 不能为空（请先 identity.ensure()）")
    tok = tvlogin.make_token(QQ_CODE_KEY_TYPE, code, uin=1, appid=appid)
    body = tvlogin.build_login_request([tok], dev)
    h = tvlogin.build_headers(dev)
    h["trpc-trans-info"] = json.dumps({"platform": "10201"})
    async with upstream.async_client(timeout=timeout, follow_redirects=True) as c:
        r = await c.post(f"https://{HOST}{PATH_AUTH_LOGIN}", content=body, headers=h)
    data = proto.decode(proto.LOGIN_RESPONSE, r.content) if r.content else {}
    inner = data.get("inner_token") or {}
    ok = bool(data.get("user_token_info")) or bool(inner.get("vsession_key"))
    return {
        "sink": "auth_center",
        "url": f"https://{HOST}{PATH_AUTH_LOGIN}",
        "ok": ok,
        "http_status": r.status_code,
        "trpc": _trpc(r.headers),
        "next_logintype": data.get("next_logintype"),
        "vuser": inner.get("vuser"),
        "vsession_key": inner.get("vsession_key"),
        "qquser_token_info": data.get("qquser_token_info") or {},
        "wxuser_token_info": data.get("wxuser_token_info") or {},
        "user_token_info": data.get("user_token_info") or {},
        "fvip_info": data.get("fvip_info") or {},
        "request": {"token_key_type": QQ_CODE_KEY_TYPE, "token_appid": appid,
                    "body_hex": body.hex()},
        "response": data,
        "raw_hex": r.content[:96].hex(),
    }


async def exchange_anywhere_door(code: str, *, appid: str = QQ_APPID,
                                 third_type: int = THIRD_TYPE_QQ,
                                 dev: dict, timeout: float = 20.0,
                                 framed: bool = False) -> dict[str, Any]:
    """落点 B：`anywhere_door/Account/Login` + `ThirdOauthLoginInfo`。

    `framed=False` 走明文 pb（透明网关）——**已知卡在 `unknown platform: 0`**；
    `framed=True` 走真 TRPC 帧——pbaccess 的 codec 拒绝（`body type invalid`），
    *-acc 网关则回 10401/10406。保留两条以便 platform 元数据打通后直接可用。
    """
    if not dev:
        raise ValueError("exchange_anywhere_door: dev 不能为空（请先 identity.ensure()）")
    body = proto.encode(KMM_LOGIN_REQ, {
        "login_type": LOGIN_TYPE_THIRD,
        "third_login_request": {
            "third_login_type": THIRD_LOGIN_OAUTH,
            "oauth_request": {"third_type": third_type, "app_id": appid, "code": code},
        },
    })
    if framed:
        frame = trpc_frame.pack_request("trpc.anywhere_door.account.Account", "Login", body,
                                        trans_info={"platform": "10201"})
        headers = {"Content-Type": "application/octet-stream", "Accept": "*/*",
                   "Origin": "https://v.qq.com", "Referer": "https://v.qq.com/",
                   "User-Agent": tvlogin.UA, "plat-type": "10201",
                   "q-guid": dev["guid"], "qimei36": dev["qimei36"],
                   "app-ver": settings_service.app_version()}
        payload: bytes = frame
    else:
        headers = tvlogin.build_headers(dev)
        headers.update({"Content-Type": "application/x-protobuf",
                        "trpc-trans-info": json.dumps({"platform": "10201"})})
        payload = body

    async with upstream.async_client(timeout=timeout, follow_redirects=True) as c:
        r = await c.post(f"https://{HOST}{PATH_DOOR_LOGIN}", content=payload, headers=headers)
    out: dict[str, Any] = {
        "sink": "anywhere_door" + ("(frame)" if framed else ""),
        "url": f"https://{HOST}{PATH_DOOR_LOGIN}",
        "ok": False,
        "http_status": r.status_code,
        "trpc": _trpc(r.headers),
        "request": {"body_hex": payload.hex()[:400], "framed": framed},
    }
    if r.content.startswith(trpc_frame.MAGIC.to_bytes(2, "big")):
        try:
            d = trpc_frame.unpack(r.content)
            out["frame"] = {"ret": d.get("ret"), "func_ret": d.get("func_ret"),
                            "error_msg": d.get("error_msg")}
        except Exception as exc:  # noqa: BLE001
            out["frame_error"] = str(exc)
    elif r.content:
        try:
            d = proto.decode(KMM_LOGIN_RESP, r.content)
            out["response"] = d
            out["vuid"] = d.get("vuid")
            out["vusession"] = d.get("vusession")
            out["vurefresh"] = d.get("vurefresh")
            out["ok"] = bool(d.get("vusession"))
        except Exception:  # noqa: BLE001
            out["raw_hex"] = r.content[:96].hex()
    return out


async def complete(code: str, *, appid: str = QQ_APPID, dev: dict,
                   timeout: float = 20.0, also_door: bool = True) -> dict[str, Any]:
    """用授权码换票。先打 auth_center（传输已验证），再试 anywhere_door（备用）。

    `dev` 必须是本次登录实际使用的设备身份（guid + 36 位 qimei36）。
    失败时一定给出 `blocked_at` / `excluded[]` / `closest_response`。
    """
    if not dev:
        raise ValueError("complete: dev 不能为空（请先 identity.ensure()）")
    code = (code or "").strip()
    res: dict[str, Any] = {"ok": False, "code_len": len(code), "sinks": []}
    if not code:
        res.update({"blocked_at": "no_code",
                    "excluded": ["空 code：QQ 会直接判 invalid code，无需发请求"],
                    "closest_response": None})
        return res

    a = await exchange_auth_center(code, appid=appid, dev=dev, timeout=timeout)
    res["sinks"].append(a)
    res["closest_response"] = a
    if a["ok"]:
        res.update({"ok": True, "blocked_at": None, "sink": "auth_center",
                    "inner_token": {"vuser": a["vuser"], "vsession_key": a["vsession_key"]},
                    "qquser_token_info": a["qquser_token_info"],
                    "wxuser_token_info": a["wxuser_token_info"],
                    "user_token_info": a["user_token_info"], "fvip_info": a["fvip_info"]})
        return res

    err = a["trpc"].get("trpc-error-msg") or ""
    if "invalid code" in err or a["trpc"].get("trpc-func-ret") == "1112":
        res["blocked_at"] = "code_invalid"
        res["hint"] = "码无效/已用过/超过 10 分钟：重新 start() 出码再扫"
    elif a["trpc"].get("trpc-func-ret") == "20607":
        res["blocked_at"] = "headers"
        res["hint"] = "缺 Origin/Referer → 网关直接 20607"
    else:
        res["blocked_at"] = f"auth_center:{a['trpc'].get('trpc-func-ret')}"

    res["excluded"] = [
        "access_token 当 code 用 → 1112 / 100068 invalid code（已实测）",
        "token_code 位放码 → 1002 'qq code input error'（码必须放 token_value）",
        "token_key_type=QQ_HULIAN(10)/112/113 换 code → 不认（HULIAN 恒 qq_wtlogin；112/113 直接 1002）",
    ]

    if also_door:
        b = await exchange_anywhere_door(code, appid=appid, dev=dev, timeout=timeout)
        res["sinks"].append(b)
        if b["ok"]:
            b_resp = b.get("response") or {}
            res.update({"ok": True, "blocked_at": None, "sink": "anywhere_door",
                        "vuid": b.get("vuid"), "vusession": b.get("vusession"),
                        "vurefresh": b.get("vurefresh"),
                        "third_info": b_resp.get("third_info") or {},
                        "user_info": b_resp.get("user_info") or {},
                        "fvip_info": b_resp.get("fvip_info") or {},
                        "closest_response": b})
            return res
        msg = (b["trpc"].get("trpc-error-msg") or "") + (b.get("frame", {}).get("error_msg") or "")
        if "unknown platform" in msg:
            res["excluded"].append(
                "anywhere_door 明文 pb → 1100006 'unknown platform: 0'："
                "platform 走 trpc trans_info，透明网关不转发 HTTP 上的 trpc-trans-info")
            res["excluded"].append(
                "anywhere_door 真 TRPC 帧 → pbaccess codec 'body type invalid'；"
                "page-acc 10401 / acc.rec 10406（路由不通）")
        else:
            res["excluded"].append(f"anywhere_door → {b['trpc']} / {b.get('frame')}")
    return res


# ---------------------------------------------------------------------------
# 3. 保活（拿到 vuid/vusession/vurefresh 之后用）
# ---------------------------------------------------------------------------
async def refresh(vuid: int | str, vusession: str, vurefresh: str = "", *,
                  dev: dict, timeout: float = 20.0) -> dict[str, Any]:
    """anywhere_door `Account/Refresh`（同样受 platform 元数据限制，先留作接口）。"""
    if not dev:
        raise ValueError("refresh: dev 不能为空（请先 identity.ensure()）")
    body = proto.encode(KMM_REFRESH_REQ, {
        "vuid": int(vuid or 0), "vusession": vusession or None, "vurefresh": vurefresh or None,
    })
    headers = tvlogin.build_headers(dev)
    headers.update({"Content-Type": "application/x-protobuf",
                    "trpc-trans-info": json.dumps({"platform": "10201"})})
    async with upstream.async_client(timeout=timeout, follow_redirects=True) as c:
        r = await c.post(f"https://{HOST}/trpc.anywhere_door.account.Account/Refresh",
                         content=body, headers=headers)
    out = {"http_status": r.status_code, "trpc": _trpc(r.headers), "ok": False}
    if r.content:
        try:
            d = proto.decode(KMM_LOGIN_RESP, r.content)
            out.update({"response": d, "ok": bool(d.get("vusession"))})
        except Exception:  # noqa: BLE001
            out["raw_hex"] = r.content[:96].hex()
    return out
