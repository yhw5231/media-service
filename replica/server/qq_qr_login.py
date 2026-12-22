"""手机 QQ 扫码登录（服务端直连 ptlogin2 + 移动端授权页）—— **跨网络可用**。

为什么不是"本地确认页"：
    旧实现的二维码内容是 `http://<内网IP>:18710/scan/{id}`，手机必须和服务器同网；
    真正的扫码登录是「腾讯出码 → 手机 QQ 扫 → 腾讯把一次性 code 交给服务端」。

链路（每一步都有实测依据）：

    ① 出码  GET https://xui.ptlogin2.qq.com/ssl/ptqrshow
              ?appid=716027609&daid=381&pt_3rd_aid=101795054&u1=<m_authorize URL>
              → 200 image/png（111×111）+ Set-Cookie: qrsig=<64 hex>
    ② 轮询  GET https://xui.ptlogin2.qq.com/ssl/ptqrlogin
              ?ptqrtoken=hash33(qrsig)&aid=716027609&daid=381&pt_3rd_aid=101795054&u1=…
              → ptuiCB('<ret>','0','<url>','0','<msg>','<nick>')
                 ret: 66 未扫码 / 67 已扫码待确认 / 0 成功 / 65 失效 / 68 取消
    ③ 取码  成功时 ptlogin 给的是「浏览器该跳去的 URL」：
              ptlogin2 check_sig → m_authorize → auth://tauth.qq.com/?code=…
              服务端用**同一会话的 cookie** 跟着走一遍 HTTP 跳转，从 Location / 页面里取 `code`
    ④ 换票  code → anywhere_door.Account/Login（`applogin.account_login`）
              → vusession + vurefresh（长期保活就靠这两样，见 docs/25 §2）
    ⑤ 入池  写 accounts + device_identities（同一 vuid 重扫覆盖旧凭证，不产生重复账号）

关键坑（都不是猜的）：

* **u1 必须是 `openmobile.qq.com/oauth2.0/m_authorize`（带 pf+sign）**，
  用 `graph.qq.com/oauth2.0/authorize?client_id=101795054` 手机扫完会报
  **「请求的应用不存在」**——101795054 是移动端 appid，PC 网站应用（graph）不认。
* **u1 不能自己再 quote()**：httpx 会编码一次，自己再编一次变成 `%253A` 双重编码，
  腾讯 WAF 直接 403 空响应（容器里必现）。
* `qrsig` 与 ptlogin 的 cookie 只留在服务端内存，不下发给浏览器。
* 会话 180 秒过期；进程重启即失效（短生命周期，不落库）。
"""
from __future__ import annotations

import base64
import os
import re
import secrets
import threading
import time
from typing import Any
from urllib.parse import parse_qs, urljoin, urlsplit

import httpx

from . import db, upstream
from .qq_code_login import qq_sign

PT_SHOW = "https://xui.ptlogin2.qq.com/ssl/ptqrshow"
PT_POLL = "https://xui.ptlogin2.qq.com/ssl/ptqrlogin"

#: ptlogin2 侧的 appid（QQ 互联网页/移动端登录固定用它）
PTLOGIN_APPID = os.getenv("TVK_QQ_QR_PT_APPID", "716027609")
#: 腾讯视频的 QQ 互联 appid：决定 code 归属哪个应用
PT_3RD_AID = os.getenv("TVK_QQ_QR_APPID", "101795054")
DAID = os.getenv("TVK_QQ_QR_DAID", "381")
#: 手机 QQ 扫码确认后「回到」的页面。腾讯官方授权页用的是 `http://connect.qq.com`，
#: 这一点很关键：改成 m_authorize/graph 会让手机端解析不到应用（「请求的应用不存在」）。
U1_DEFAULT = os.getenv("TVK_QQ_QR_U1", "http://connect.qq.com").strip() or "http://connect.qq.com"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
TTL = 180

RET_STATE = {0: "confirmed", 65: "expired", 66: "pending", 67: "scanned", 68: "canceled"}
STATE_LABEL = {
    "pending": "等待扫码（用手机 QQ 扫）",
    "scanned": "已扫码，请在手机上点确认",
    "confirmed": "登录成功",
    "expired": "二维码已失效，请重新生成",
    "canceled": "已在手机上取消",
    "failed": "登录失败",
}

_SESSIONS: dict[str, dict[str, Any]] = {}
_LOCK = threading.Lock()


def hash33(text: str) -> int:
    """ptlogin 的 `ptqrtoken` 算法：累加 `e = e*33 + ord(ch)`，取低 31 位。"""
    value = 0
    for ch in text:
        value += (value << 5) + ord(ch)
    return value & 0x7FFFFFFF


def _decode_qr_content(png: bytes) -> str:
    """从腾讯返回的二维码 PNG 中读出实际扫码链接（解码器可选）。"""
    try:
        from io import BytesIO
        from PIL import Image
        import cv2
        import numpy as np

        with Image.open(BytesIO(png)) as image_check:
            image_check.verify()
        image = cv2.imdecode(np.frombuffer(png, dtype=np.uint8), cv2.IMREAD_COLOR)
        value, _points, _straight = cv2.QRCodeDetector().detectAndDecode(image)
        return str(value or "")
    except Exception:  # noqa: BLE001
        return ""


# ---------------------------------------------------------------------------
# 1:1 复刻腾讯授权页：m_authorize → xlogin →（带 cookie/Referer）ptqrshow
# ---------------------------------------------------------------------------
def _unescape_js(text: str) -> str:
    """页面里的 `\\x3A\\x2F` 这种转义还原成正常字符。"""
    return re.sub(r"\\x([0-9A-Fa-f]{2})", lambda m: chr(int(m.group(1), 16)), text)


def prepare(client: httpx.Client) -> dict[str, Any]:
    """打开 m_authorize 授权页，拿到 xlogin 地址（含 sign/time/client_id…）。

    这一步**不能省**：xlogin 的查询串会作为 `pt_openlogin_data` 随轮询一起发给 ptlogin，
    ptlogin 靠它知道"这是一次移动端 OAuth 授权"，确认后才会把 code 交出来；
    少了它，手机 QQ 扫完只会提示「请求的应用不存在」。
    """
    from . import applogin

    ts = str(int(time.time()))
    m_url = applogin.qq_authorize_url(sign=qq_sign(ts), ts=ts)
    if "response_type=token" in m_url:
        m_url = m_url.replace("response_type=token", "response_type=code")
    r = client.get(m_url)
    m = re.search(r'var src = "([^"]+)"', r.text or "")
    if not m:
        raise RuntimeError(
            f"授权页没有返回跳转地址（HTTP {r.status_code}，{len(r.text or '')}B）："
            f"{(r.text or '')[:120]}")
    xlogin = _unescape_js(m.group(1))
    client.get(xlogin)          # 拿 pt_login_sig / pt_clientip 等 cookie
    return {
        "m_authorize": m_url,
        "xlogin": xlogin,
        "openlogin_data": urlsplit(xlogin).query,
        "u1": U1_DEFAULT,
    }


def _show_params(info: dict[str, Any]) -> dict[str, str]:
    """与腾讯授权页完全一致的出码参数（s=8&e=0&type=0，u1=connect.qq.com）。"""
    return {
        "s": "8", "e": "0", "appid": PTLOGIN_APPID, "type": "0",
        "t": f"{time.time():.6f}",
        "u1": info["u1"],
        "daid": DAID, "pt_3rd_aid": PT_3RD_AID,
    }


def _poll_params(sess: dict[str, Any]) -> dict[str, str]:
    info = sess["oauth"]
    params = {
        "u1": info["u1"],
        "from_ui": "1", "type": "1", "ptlang": "2052",
        "ptqrtoken": str(hash33(str(sess["qrsig"]))),
        "daid": DAID, "aid": PTLOGIN_APPID, "pt_3rd_aid": PT_3RD_AID,
        # 关键：把 xlogin 的整串参数带上，ptlogin 据此走"移动端 OAuth"，成功后才给 code
        "pt_openlogin_data": info["openlogin_data"],
        "device": "2", "ptopt": "1", "pt_uistyle": "35",
        "jsver": "526f1ebd", "r": f"{time.time():.6f}",
    }
    aegis = sess.get("aegis_uid") or ""
    if aegis:
        params["aegis_uid"] = aegis
    return params


def _sweep(now: int) -> None:
    for sid in [k for k, v in _SESSIONS.items() if now - int(v["created"]) > TTL + 60]:
        sess = _SESSIONS.pop(sid, None)
        _close_client(sess)


def _close_client(sess: dict | None) -> None:
    client = (sess or {}).get("client")
    if client is not None:
        try:
            client.close()
        except Exception:  # noqa: BLE001
            pass
        sess["client"] = None


def _mask_secret(text: str) -> str:
    """日志/返回里出现的 code 只留前缀。"""
    return re.sub(r"(code=)([0-9A-Za-z]{6})[0-9A-Za-z]+", r"\1\2…", str(text or ""))


def _snapshot(sess: dict) -> dict[str, Any]:
    """给浏览器/后台看的视图：**不含 qrsig / code**。"""
    now = db.now()
    state = str(sess.get("state") or "pending")
    out = {
        "id": sess["id"],
        "mode": "qq-real",
        "kind": "qq",
        "state": state,
        "state_label": STATE_LABEL.get(state, state),
        "expire_in": max(0, int(sess["created"]) + TTL - now),
        "poll_ret": sess.get("ret"),
        "msg": sess.get("msg") or "",
        "has_code": bool(sess.get("code")),
        "account_id": sess.get("account_id"),
        "nick": sess.get("nick") or "",
        "uin": sess.get("uin") or "",
        "account": sess.get("account"),
        "error": sess.get("error") or "",
    }
    # 登录上下文只回传可展示摘要；冻结的原设备身份（含 qimei）留在服务端会话里。
    ctx = sess.get("login_context") or {}
    device_code = str(sess.get("device_code") or ctx.get("guid") or "")
    if device_code:
        out["device_code"] = device_code
        out["guid"] = device_code
    source = str(sess.get("device_source") or ctx.get("device_source") or "")
    if source:
        out["device_source"] = source
    if ctx.get("account_id"):
        out["relogin_account_id"] = int(ctx["account_id"])
    if ctx.get("target_account"):
        out["target_account"] = ctx["target_account"]
    if ctx.get("device"):
        out["device"] = ctx["device"]
    if sess.get("qr_content"):
        out["payload"] = sess["qr_content"]
    if state in ("pending", "scanned") and sess.get("qr_image"):
        out["qr_image"] = sess["qr_image"]
    if sess.get("trace") and state in ("failed", "confirmed"):
        out["trace"] = sess["trace"][-6:]
    return out


def start(*, ip: str = "", ua: str = "",
          login_context: dict[str, Any] | None = None) -> dict[str, Any]:
    """出码：复刻授权页（m_authorize → xlogin）→ 拉腾讯二维码 PNG → 建会话。

    `login_context` 由路由层按账号池策略生成：可携带待重新登录账号、指定设备码
    或冻结的原设备身份。本模块只保存它，换票时由路由层使用。
    """
    now = db.now()
    with _LOCK:
        _sweep(now)
    proxy = upstream.routing_key()
    client = upstream.client(timeout=20, verify=False, follow_redirects=True,
                             headers={"User-Agent": ua or UA})
    try:
        info = prepare(client)
        r = client.get(PT_SHOW, params=_show_params(info),
                       headers={"Referer": info["xlogin"]})
        qrsig = client.cookies.get("qrsig") or ""
    except RuntimeError:
        client.close()
        raise
    except Exception as exc:  # noqa: BLE001
        client.close()
        raise RuntimeError(f"出码请求失败：{type(exc).__name__}: {exc}") from exc

    if r.status_code != 200 or not qrsig or not r.content.startswith(PNG_MAGIC):
        body = r.content[:200].decode("utf-8", "replace")
        client.close()
        raise RuntimeError(
            f"腾讯没有返回二维码（HTTP {r.status_code}，qrsig={'有' if qrsig else '无'}）："
            f"{body or '空响应'}")

    sid = "qqr_" + secrets.token_hex(8)
    sess = {
        "id": sid,
        "qrsig": qrsig,
        "oauth": info,
        "aegis_uid": client.cookies.get("aegis_uid") or "",
        "client": client,
        "proxy": proxy,
        "created": now,
        "state": "pending",
        "ret": 66,
        "code": "",
        "msg": "",
        "nick": "",
        "trace": [],
        "account_id": None,
        "error": "",
        "login_context": dict(login_context or {}),
        "ip": ip,
        "qr_image": "data:image/png;base64," + base64.b64encode(r.content).decode(),
        "qr_content": _decode_qr_content(r.content),
    }
    with _LOCK:
        _SESSIONS[sid] = sess
    return _snapshot(sess)


def get(sid: str) -> dict[str, Any] | None:
    with _LOCK:
        sess = _SESSIONS.get(sid)
        return _snapshot(sess) if sess else None


def context(sid: str) -> dict[str, Any]:
    """取会话内部登录上下文（仅供服务端换票使用，不直接返回给前端）。"""
    with _LOCK:
        sess = _SESSIONS.get(sid)
        return dict((sess or {}).get("login_context") or {})


def poll(sid: str) -> dict[str, Any] | None:
    """轮询一次上游状态；扫到并确认后把 code 记进会话（不返回给前端）。"""
    with _LOCK:
        sess = _SESSIONS.get(sid)
    if not sess:
        return None
    now = db.now()
    if sess["state"] in ("confirmed", "expired", "canceled") or sess.get("error"):
        return _snapshot(sess)

    params = _poll_params(sess)
    client = sess.get("client")
    try:
        proxy = upstream.routing_key()
        if client is None or sess.get("proxy") != proxy:
            previous = client
            client = upstream.client(cookies=previous.cookies if previous else None,
                                     timeout=15, verify=False, follow_redirects=False,
                                     headers={"User-Agent": UA})
            sess["client"] = client
            sess["proxy"] = proxy
            if previous is not None:
                previous.close()
        r = client.get(PT_POLL, params=params,
                       headers={"Referer": sess["oauth"]["xlogin"]})
        body = r.text or ""
    except Exception as exc:  # noqa: BLE001
        sess["msg"] = f"{type(exc).__name__}: {exc}"
        return _snapshot(sess)

    m = re.search(r"ptuiCB\(([^)]*)\)", body)
    parts = re.findall(r"'([^']*)'", m.group(1)) if m else []
    if len(parts) < 5:
        sess["msg"] = f"无法解析 ptqrlogin 响应：{body[:120]}"
        return _snapshot(sess)

    ret_raw, url, msg = parts[0], parts[2], parts[4]
    nick = parts[5] if len(parts) > 5 else ""
    try:
        ret = int(ret_raw)
    except ValueError:
        ret = -1
    sess["ret"] = ret
    sess["msg"] = msg or ""
    state = RET_STATE.get(ret)
    if state:
        sess["state"] = state
    if nick:
        sess["nick"] = nick
    if ret == 0:
        # ptlogin 的成功 URL 里带 `uin=<QQ号>`；先记下来，
        # 登录时要用它先建设备身份（RequestHead.device_info / sign_info.qimei36）。
        try:
            uin = str((parse_qs(urlsplit(url).query).get("uin") or [""])[0]).strip()
            if uin.isdigit():
                sess["uin"] = uin
        except Exception:  # noqa: BLE001
            pass
        code, trace = _resolve_code(sess, url)
        sess["trace"] = trace
        sess["ptuicb_url"] = _mask_secret(url)
        if code:
            sess["code"] = code
            sess["state"] = "confirmed"
        else:
            sess["state"] = "failed"
            sess["error"] = ("腾讯确认登录了，但服务端没能从回调里取到 code。"
                             "展开 trace 可看到跳转链路（已做脱敏）。")
    if now - int(sess["created"]) > TTL and sess["state"] in ("pending", "scanned"):
        sess["state"] = "expired"
    return _snapshot(sess)


# ---------------------------------------------------------------------------
# 取码：ptlogin 成功 URL → 跟着 HTTP 跳转 → auth://tauth.qq.com/?code=…
# ---------------------------------------------------------------------------
def _code_from_url(url: str) -> str:
    if not url:
        return ""
    frag = urlsplit(url)
    for qs in (frag.query, frag.fragment, url.split("?", 1)[-1]):
        try:
            q = parse_qs(qs)
        except Exception:  # noqa: BLE001
            continue
        for key in ("code", "auth_code"):
            if q.get(key):
                return str(q[key][0])
    return ""


_BODY_CODE_RE = re.compile(
    r"""(?:auth://tauth\.qq\.com/\?|[?&])(?:code|auth_code)=([0-9A-Za-z_\-]{8,})""")
_JS_URL_RE = re.compile(
    r"""(?:location(?:\.href)?\s*=\s*|location\.replace\(\s*)['"](https?://[^'"\s>]+)['"]""")


def _resolve_code(sess: dict, first_url: str) -> tuple[str, list[Any]]:
    """从 ptuiCB 的成功 URL 里把一次性 code 找出来（最多跟 6 跳）。

    典型链路：`ptlogin2.qq.com/check_sig?…` → `openmobile.qq.com/oauth2.0/m_authorize?…`
    → `auth://tauth.qq.com/?code=…`（自定义协议，httpx 不会自动跟，正好从 Location 里读）。
    """
    trace: list[Any] = [["ptuiCB", _mask_secret(first_url)]]
    code = _code_from_url(first_url)
    if code:
        return code, trace

    client = sess.get("client")
    if client is None:
        return "", trace + [["error", "没有可复用的 HTTP 会话"]]
    current = first_url
    for hop in range(6):
        if not current.startswith(("http://", "https://")):
            trace.append(["stop", _mask_secret(current)[:120]])
            break
        try:
            r = client.get(current, follow_redirects=False)
        except Exception as exc:  # noqa: BLE001
            trace.append([f"hop{hop}", f"{type(exc).__name__}: {exc}"])
            break
        trace.append([f"hop{hop}", r.status_code, _mask_secret(str(r.url))[:160]])

        location = r.headers.get("location") or ""
        if location:
            trace.append(["location", _mask_secret(location)[:160]])
            code = _code_from_url(location)
            if code:
                return code, trace
            nxt = urljoin(current, location)
            if nxt.startswith(("http://", "https://")):
                current = nxt
                continue
            break

        body = r.text or ""
        found = _BODY_CODE_RE.search(body)
        code = _code_from_url(body) or (found.group(1) if found else "")
        if code:
            trace.append(["body", "找到 code"])
            return code, trace
        m = _JS_URL_RE.search(body)
        if m:
            current = m.group(1)
            trace.append(["js", _mask_secret(current)[:160]])
            continue
        break

    # 兜底：ptlogin 的 check_sig 有时不直接跳到 s_url，直接拿授权页本身再试一次
    # （u1 = m_authorize，手里已有 ptlogin 的 cookie）
    u1 = str((sess.get("oauth") or {}).get("u1") or "")
    if u1.startswith(("http://", "https://")):
        try:
            r = client.get(u1, follow_redirects=False)
            trace.append(["u1", r.status_code, _mask_secret(str(r.url))[:160]])
            location = r.headers.get("location") or ""
            for candidate in (location, r.text or ""):
                code = _code_from_url(candidate)
                if not code:
                    found = _BODY_CODE_RE.search(candidate)
                    code = found.group(1) if found else ""
                if code:
                    trace.append(["u1", "找到 code"])
                    return code, trace
        except Exception as exc:  # noqa: BLE001
            trace.append(["u1", f"{type(exc).__name__}: {exc}"])
    return "", trace


def take_code(sid: str) -> str:
    """取走一次性 code（换票成功后会话即可丢弃）。"""
    with _LOCK:
        sess = _SESSIONS.get(sid)
        if not sess:
            return ""
        code = str(sess.get("code") or "")
        sess["code"] = ""
        return code


def mark(sid: str, **fields: Any) -> dict[str, Any] | None:
    with _LOCK:
        sess = _SESSIONS.get(sid)
        if not sess:
            return None
        sess.update(fields)
        return _snapshot(sess)


def cancel(sid: str) -> dict[str, Any] | None:
    with _LOCK:
        sess = _SESSIONS.get(sid)
        if not sess:
            return None
        if sess["state"] not in ("confirmed",):
            sess["state"] = "canceled"
        return _snapshot(sess)


def close(sid: str) -> None:
    with _LOCK:
        sess = _SESSIONS.pop(sid, None)
    _close_client(sess)
