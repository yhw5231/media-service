"""用会员中心 H5 接口查询视频会员等级和到期时间。

请求及字段来源：film.video.qq.com/x/vip-center/ 的 PayVip.fetchPayInfo、
buildPayInfoQueryParams、Header.endTime 和 core-login.buildCSRF（docs/42 §4.2）。
只使用账号已有的登录态；NBA 等体育权益不参与视频会员日期的选择。
"""
from __future__ import annotations

import json
from datetime import datetime, time, timedelta, timezone
from http.cookies import CookieError, SimpleCookie
from typing import Any

import httpx

from . import accounts, db, upstream

URL = "https://vip.video.qq.com/rpc/trpc.query_vipinfo.vipinfo.QueryVipInfo/GetVipUserInfoH5"
SOURCE = "腾讯视频会员中心 H5"
BEIJING = timezone(timedelta(hours=8))


def _hash33(value: str) -> int:
    result = 5381
    for char in value:
        result = (result * 33 + ord(char)) & 0x7fffffff
    return result


def _login(account: dict) -> tuple[str, dict[str, int]]:
    raw = account.get("cookies_json") or {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            try:
                cookie = SimpleCookie()
                cookie.load(raw)
                raw = {key: value.value for key, value in cookie.items()}
            except CookieError:
                raw = {}
    if not isinstance(raw, dict):
        raw = {}
    kind = {1: "qq", 2: "wx", 3: "phone"}.get(account.get("login_type"), "qq")
    prefix = "vqq_" if kind == "qq" else ""
    # 续令牌后以账号行的新会话为准，不能重新使用 cookies_json 中的旧票。
    session = str(account.get("vusession") or account.get("access_token")
                  or raw.get(prefix + "vusession") or "")
    vuid = str(account.get("vuserid") or raw.get(prefix + "vuserid") or "")
    if not vuid.isdigit() and str(account.get("uin") or "").isdigit():
        vuid = str(account["uin"])
    if not session or not vuid.isdigit():
        raise ValueError("缺少视频登录会话或 vuserid，请重新扫码登录")
    values = {"main_login": kind, prefix + "vuserid": vuid, prefix + "vusession": session}
    csrf = {"g_vstk": _hash33(session)}
    for key in ("appid", "openid", "access_token"):
        value = raw.get(prefix + key) or account.get(key)
        if key == "access_token" and value == raw.get(prefix + "vusession"):
            value = session
        if value and (key != "access_token" or str(value) != session):
            values[prefix + key] = str(value)
            if key == "access_token":
                csrf["g_actk"] = _hash33(str(value))
    # Cookie 值不会经过 URL 拼接；拒绝分隔符，避免导入资料改变其他字段。
    if any(any(char in value for char in ";\r\n") for value in values.values()):
        raise ValueError("登录会话格式无效，请重新扫码登录")
    return "; ".join(f"{key}={value}" for key, value in values.items()), csrf


def _expiry(value: Any) -> int | None:
    try:
        return accounts.parse_vip_expire_at(value) or None
    except ValueError:
        pass
    if not isinstance(value, str):
        return None
    try:
        value = value.strip()
        parsed = datetime.fromisoformat(value)
        if len(value) == 10:
            parsed = datetime.combine(parsed.date(), time(23, 59, 59))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=BEIJING)
        return accounts.parse_vip_expire_at(int(parsed.timestamp())) or None
    except (ValueError, OverflowError, OSError):
        return None


def parse(payload: Any) -> dict[str, Any]:
    """只接受明确成功的会员资料；没有日期时保留原来的记录。"""
    if not isinstance(payload, dict) or not isinstance(payload.get("result"), dict):
        return {"ok": False, "msg": "会员接口未返回有效资料"}
    code = payload["result"].get("code")
    if str(code) != "0":
        return {"ok": False, "msg": f"会员接口返回错误（{code}）"}
    premium = payload.get("svip_info")
    premium = premium if isinstance(premium, dict) else {}
    if "vip" not in payload:
        return {"ok": False, "msg": "会员接口缺少视频会员状态"}
    try:
        basic_active = int(payload["vip"]) > 0
        premium_active = int(premium.get("vip") or 0) > 0
    except (TypeError, ValueError, OverflowError):
        return {"ok": False, "msg": "会员接口返回的视频会员状态无效"}
    level = 2 if premium_active else (1 if basic_active else 0)
    # VIP 和 SVIP 的期限不同，SVIP 不能沿用普通 VIP 的日期。
    end = _expiry((premium if level == 2 else payload).get("endTime"))
    if level == 0:
        end = max(filter(None, (end, _expiry(premium.get("endTime")))), default=None)
    return {
        "ok": True, "vip_type": level, "is_vip": int(level > 0),
        "vip_label": ("普通", "VIP", "SVIP")[level],
        "vip_expire_at": end, "expiry_updated": end is not None,
        "expiry_msg": "" if end is not None else "会员接口未返回对应视频会员的到期时间，已保留原记录",
        "source": SOURCE, "probed_at": db.now(),
    }


async def fetch(account: dict) -> dict[str, Any]:
    try:
        cookie, params = _login(account)
    except ValueError as exc:
        return {"ok": False, "msg": str(exc)}
    headers = {
        "Cookie": cookie, "Content-Type": "text/plain;charset=utf-8",
        "Origin": "https://film.video.qq.com",
        "Referer": "https://film.video.qq.com/x/vip-center/",
        "User-Agent": "Mozilla/5.0", "Cache-Control": "no-cache",
    }
    try:
        async with upstream.async_client(timeout=8, follow_redirects=False) as client:
            response = await client.post(URL, params=params, headers=headers,
                                         content=json.dumps({"geticon": 1, "viptype": "svip", "platform": 3000}))
        response.raise_for_status()
        for key in ("trpc-ret", "trpc-func-ret"):
            code = response.headers.get(key, "0")
            if code != "0":
                return {"ok": False, "msg": f"会员接口未接受当前登录态或请求（{code}），已保留原记录"}
        return parse(response.json())
    except (httpx.HTTPError, OSError, ValueError) as exc:
        # 异常文本可能包含带鉴权参数的 URL；只向管理端返回异常类型。
        return {"ok": False, "msg": f"会员到期查询失败（{type(exc).__name__}），已保留原记录"}
