"""手机号验证码登录：短信下发协议 + 短期挑战会话。

短信下发复刻自官方 Android 9.04.90.32548（classes8.dex）：

    POST https://vip.video.qq.com/fcgi-bin/comm_cgi
         ?name=spp_hlw_phone_login&cmd=25460&otype=xjson
    Content-Type: application/json
    {"area_code":"+86","phone":"<手机号>","from":"direct_phone_login"}

APK 同时会带设备 Cookie（captcha_ticket / captcha_code / qimei36 / platform=3 / app_ver / video_appid=1000005）、
`Uniqueid = md5("vuid=&device_id=&phone=<手机号>")`（官方 `getGuid()` 默认返回空串），以及 QIMEI SDK 在运行时
注入的 `Uk`（官方 ``libqimei.so`` 对设备信息与 Uniqueid 的签名）。以下任一项不对，腾讯短信接口都会
返回 ``ret=-1004 网络异常``，所以这里全部按官方 APK 9.04.90.32548 对齐：

* 发码前必须先完成腾讯图形验证码（防水墙策略 iRet=103 / appid=2056554487），
  `captcha_ticket` 与 `captcha_code`（SDK 的 ticket / randstr）必须非空且由官方 SDK 签发；
* `area_code` 在短信 JSON 里是带加号的展示值（中国大陆为 ``"+86"``），不是登录换票字段的 ``"86"``；
* `Uk` 由官方算法生成，其中时间戳及其派生的 BCD 字段必须真实写入签名记录。

`Uk` 由纯 Python :mod:`server.uskey` 计算，也可用 `TVK_PHONE_USKEY` 显式覆盖用于对拍。
上游拒绝时会原样返回失败，不会生成本地假验证码。

返回语义（实测）：正确票据/加号/签名时上游回 ``ret=0``；但旧版/缺少票据的请求可能实际已下发
短信却返回 ``ret=-1004 网络异常``。解析层把 ``ret=0`` 标为 confirmed，把精确的 -1004 通用
回包标为 unconfirmed（已受理、送达未确认），两种情况都允许继续输入验证码。

验证码本身只由腾讯下发到手机，服务端不保存、不回显。这里只保存短期的登录上下文
（待重新登录账号 / 指定设备码 / 解析后的设备身份），供随后的一次登录请求使用。
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import secrets
import threading
from typing import Any

from . import db, settings_service, upstream

#: 官方样本版本（也是系统设置的默认值）。运行时以 settings_service.app_version()
#: 为准，使 app_ver / UA / UsKey 的版本参数可由管理员统一配置。
SMS_APP_VERSION = "9.04.90.32548"

SMS_URL = ("https://vip.video.qq.com/fcgi-bin/comm_cgi"
           "?name=spp_hlw_phone_login&cmd=25460&otype=xjson")
#: 官方登录页 m.v.qq.com/z/app/pic_shield + VftShield 使用的 TCaptcha 应用。
PHONE_CAPTCHA_APPID = "2056554487"
#: 官方 VftShield 图形验证策略（TWW_VERIFY）；仅文档/测试用途。
PHONE_CAPTCHA_STRATEGY = 103
CHALLENGE_TTL = 300
MAX_ATTEMPTS = 5

_CHALLENGES: dict[str, dict[str, Any]] = {}
_LOCK = threading.Lock()


class PhoneLoginError(RuntimeError):
    """短信链路或登录上下文错误（可直接展示给管理员）。"""


def _sweep(now: int) -> None:
    for key in [k for k, v in _CHALLENGES.items() if int(v.get("expire_at") or 0) <= now]:
        _CHALLENGES.pop(key, None)


def create_challenge(phone: str, plan: dict[str, Any], *, ttl: int = CHALLENGE_TTL) -> dict[str, Any]:
    """保存一次验证码登录的设备/账号上下文，返回不含验证码的挑战摘要。"""
    now = db.now()
    cid = "phc_" + secrets.token_hex(12)
    entry = {
        "id": cid,
        "phone": phone,
        "plan": copy.deepcopy(plan),
        "created_at": now,
        "expire_at": now + int(ttl),
        "attempts": 0,
    }
    with _LOCK:
        _sweep(now)
        # 同一手机号只保留最新一次挑战，避免旧设备码/旧验证码混用。
        for old in [k for k, v in _CHALLENGES.items() if v.get("phone") == phone]:
            _CHALLENGES.pop(old, None)
        _CHALLENGES[cid] = entry
    return {"challenge_id": cid, "expires_in": int(ttl), "expire_at": entry["expire_at"]}


def get_challenge(cid: str) -> dict[str, Any] | None:
    cid = str(cid or "").strip()
    if not cid:
        return None
    now = db.now()
    with _LOCK:
        _sweep(now)
        entry = _CHALLENGES.get(cid)
        return copy.deepcopy(entry) if entry else None


def finish_challenge(cid: str, *, ok: bool) -> None:
    """登录成功后销毁挑战；失败累计次数，超过上限也要求重新获取验证码。"""
    with _LOCK:
        entry = _CHALLENGES.get(str(cid or ""))
        if not entry:
            return
        if ok:
            _CHALLENGES.pop(entry["id"], None)
            return
        entry["attempts"] = int(entry.get("attempts") or 0) + 1
        if entry["attempts"] >= MAX_ATTEMPTS:
            _CHALLENGES.pop(entry["id"], None)


def clear_challenges() -> None:
    """测试/停机清理。"""
    with _LOCK:
        _CHALLENGES.clear()


def _sms_headers(phone: str, device: dict[str, Any], *,
                 captcha_ticket: str = "", captcha_code: str = "") -> dict[str, str]:
    qimei36 = str(device.get("qimei36") or device.get("qimei") or "")
    # 官方 g.k(String phone) 的真实拼接：c0.a().getGuid() 走 b$a 默认实现返回空串，
    # 所以 device_id 为空（不是账号的 32 位 guid；guid 只通过身份表影响其他登录字段）。
    uniqueid = hashlib.md5(f"vuid=&device_id=&phone={phone}".encode()).hexdigest()
    # 实际运行时配置：VBLoginBusinessConfigServiceImpl.getPlatform() = "3"，
    # getNetAppID() = 1000005。误用旧 Android platform=10303 或 QQ 互联 appid
    # 101795054 会被短信接口判为环境异常（ret=-1004）。
    video_appid = os.getenv("TVK_PHONE_VIDEO_APPID", "1000005").strip() or "1000005"
    platform = os.getenv("TVK_PHONE_VIDEO_PLATFORM", "3").strip() or "3"
    app_ver = settings_service.app_version()
    # 官方 y3.d() 的 Cookie 顺序与字段名；ticket/code 来自 TCaptcha 成功回调
    # （官方 JS bridge: ticket=res.ticket, code=res.randstr）。
    cookie = (f"captcha_ticket={captcha_ticket};captcha_code={captcha_code};"
              f"vdevice_qimei36={qimei36};"
              f"video_platform={platform};app_ver={app_ver};video_appid={video_appid}")
    headers = {
        "User-Agent": (f"TMMLoginService/1.0 (Kotlin Multiplatform) video_appid/{video_appid} "
                       f"ua_vversion_name/{app_ver} Version/1.0.0"),
        "Content-Type": "application/json",
        "Referer": "https://v.qq.com/",
        "Cookie": cookie,
        "Uniqueid": uniqueid,
    }
    uskey = os.getenv("TVK_PHONE_USKEY", "").strip()
    if not uskey:
        # 手机版短信接口要求 Uk == UsKey.getUsKey(Uniqueid)。由纯 Python 且已对拍
        # 修正后的本地原生实现的算法生成；不能再使用旧损坏记录路径。
        from . import uskey as uskey_mod
        try:
            uskey = uskey_mod.make_uskey(device_hex36=qimei36, business_info=uniqueid)
        except Exception as exc:  # noqa: BLE001
            raise PhoneLoginError(f"UsKey 生成失败：{type(exc).__name__}: {exc}") from exc
    headers["Uk"] = uskey
    return headers


def _parse_sms_response(content: bytes, status_code: int) -> dict[str, Any]:
    text = (content or b"").decode("utf-8", "replace").strip()
    if not text:
        return {"ok": False, "ret": None, "http_status": status_code,
                "msg": f"短信服务返回空响应（HTTP {status_code}）", "raw": ""}
    try:
        data = json.loads(text)
    except Exception:
        return {"ok": False, "ret": None, "http_status": status_code,
                "msg": f"短信服务响应无法解析（HTTP {status_code}）：{text[:160]}",
                "raw": text}
    if not isinstance(data, dict):
        return {"ok": False, "ret": None, "http_status": status_code,
                "msg": "短信服务响应格式异常", "raw": text}
    ret = data.get("ret", data.get("code"))
    msg = str(data.get("msg") or data.get("errmsg") or data.get("message") or "")
    ret_text = str(ret).strip()
    http_ok = status_code == 200
    confirmed = http_ok and ret_text in ("0", "0.0")
    # 实测：手机号确实收到验证码，但腾讯该接口仍可能返回 HTTP 200 +
    # {"ret":-1004,"msg":"网络异常，请稍后重试。"}。这是"请求已受理/结果不明确"
    # 的通用回包（也用于防枚举），不能当成发送失败，否则会阻断后续验证码登录。
    ambiguous = http_ok and ret_text in ("-1004", "-1004.0") and "网络异常" in msg
    accepted = confirmed or ambiguous
    if not accepted and not msg:
        msg = f"ret={ret}"
    return {
        "ok": accepted, "accepted": accepted, "confirmed": confirmed,
        "delivery_status": "confirmed" if confirmed else ("unconfirmed" if ambiguous else "rejected"),
        "ret": ret, "http_status": status_code, "msg": msg, "raw": text,
    }


async def send_code(phone: str, *, area_code: str = "86",
                    device: dict[str, Any] | None = None,
                    captcha_ticket: str = "", captcha_code: str = "") -> dict[str, Any]:
    """调用腾讯短信下发接口。不返回/记录验证码。

    ``captcha_ticket`` / ``captcha_code`` 必须是一次成功的官方 TCaptcha 认证结果。
    ``area_code`` 在管理端仍是纯数字（如 86），发给腾讯时必须带 ``+``（如 +86）。
    返回 ``ok/accepted``、``delivery_status``（confirmed/unconfirmed/rejected）及原始响应。
    """
    if not device or not str(device.get("guid") or ""):
        raise PhoneLoginError("发送验证码前必须确定设备身份")
    digits = "".join(ch for ch in str(area_code or "86") if ch.isdigit()) or "86"
    # 官方 a4.b() 原样序列化 g.j 的 "+86"，不会去掉加号。
    payload = {"area_code": "+" + digits, "phone": str(phone), "from": "direct_phone_login"}
    headers = _sms_headers(str(phone), device, captcha_ticket=str(captcha_ticket or ""),
                           captcha_code=str(captcha_code or ""))
    try:
        async with upstream.async_client(timeout=15, verify=False, follow_redirects=False) as client:
            response = await client.post(SMS_URL, headers=headers, json=payload)
    except Exception as exc:  # noqa: BLE001
        raise PhoneLoginError(f"短信服务请求失败：{type(exc).__name__}: {exc}") from exc
    return _parse_sms_response(response.content, response.status_code)
