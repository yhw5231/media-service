"""未授权设备：识别、激活码、同局域网待授权列表。

背景（docs/52 §2.1 / §4.3）
--------------------------
官方客户端改包后**只改域名**，不会带 `X-API-Key` / `Authorization`，
也不会带 `X-Device-Id`。但它自己的请求里本来就有设备标识：

    手机版  POST /getvinfo 表单：`guid`（32 hex）+ `qimei`（36 hex）
    TV 版   /qyvide/client/<install_id>/getvinfo：install_id 在路径里
    PC 版   /qyvide/client/<原始 query>：query 里的 `guid`
    iOS     /getinfo 的 query：可能没有 guid → 退化成按 IP 识别

因此本模块做三件事：

1. `identify()`：从官方请求里取设备号（guid > install_id > qimei > IP）；
2. `touch()`：把未授权的设备请求记到 `pending_devices`，并给它一个 8 位激活码；
3. `bind()`：用户在同局域网的用户中心（/bind）点「授权」，或输入激活码，把设备
   绑到自己的服务用户账号（写 `app_devices`），之后同一 `device_id` 的请求直接放行。

安全边界
--------
* 列表只展示**同局域网**的设备（用户中心请求 IP 与设备 IP 同 /24，或用户中心在本机）；
* 按设备 ID 授权要求同局域网；激活码授权不要求（码本身就是"在设备旁边看到"的凭证）；
* 激活码 30 分钟有效、每次请求续期；绑定成功后 `pending_devices.bound_at` 落库，
  同一设备不会再出现在列表里。
"""
from __future__ import annotations

import ipaddress
import os
import re
import secrets
from typing import Any
from urllib.parse import unquote
from xml.sax.saxutils import escape

from fastapi.responses import JSONResponse, Response

from . import appusers, db

#: 8 位激活码字符集（去掉 0/O/1/I，避免用户念错）
CODE_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
CODE_LEN = 8
#: 激活码有效期（秒）
CODE_TTL = int(os.getenv("TVK_DEVICE_CODE_TTL", "1800"))
#: 未授权记录保留时长（秒）：超过后不再展示、不能绑定
PENDING_TTL = int(os.getenv("TVK_DEVICE_PENDING_TTL", "86400"))
#: 列表展示窗口（秒）：只展示最近 2 小时内还在请求的设备
VISIBLE_WINDOW = int(os.getenv("TVK_DEVICE_VISIBLE_WINDOW", "7200"))

_INSTALL_RE = re.compile(r"^/qyvide/client/([^/]+)(?:/|$)")
#: `/qyvide/client/otype=xml&vid=...` 是 PC 兼容层把 query 塞进路径的形态，不是设备号
_NOT_DEVICE = {"getvinfo", "getvbkey", "getvkey", "playable", "i-tvbin"}

#: 关闭开关（`TVK_DEVICE_PENDING=0`）：退回旧的"直接 40102"行为
ENABLED = os.getenv("TVK_DEVICE_PENDING", "1").strip().lower() in {"1", "true", "yes", "on"}


def enabled() -> bool:
    return ENABLED


# ---------------------------------------------------------------------------
# 识别
# ---------------------------------------------------------------------------
def _identify_base(request, body: dict[str, Any]) -> tuple[str, str]:
    """返回 `(source, device_id)`；`source` 说明设备号从哪来。"""
    path = request.url.path
    m = _INSTALL_RE.match(path)
    if m:
        cand = unquote(m.group(1)).strip()
        if cand and "=" not in cand and cand.lower() not in _NOT_DEVICE:
            return "install", cand[:128]

    # PC 兼容层把原始 query 塞进路径：/qyvide/client/otype=xml&vid=…&guid=…
    if path.startswith("/qyvide/client/"):
        rest = path[len("/qyvide/client/"):].split("/", 1)[0]
        if "=" in rest:
            from urllib.parse import parse_qsl

            q = dict(parse_qsl(rest, keep_blank_values=True))
            for field in ("guid", "qimei", "devid", "device_id"):
                value = str(q.get(field) or "").strip()
                if value:
                    return field, value[:128]

    header = (request.headers.get("x-device-id") or "").strip()
    if header:
        return "xdevice", header[:128]

    # 手机版：guid 是安装级稳定标识（cKey 也用同一个值）
    guid = str(body.get("guid") or "").strip()
    if guid:
        return "guid", guid[:128]

    # 没有 body.guid 时，尝试从 cKey 里解出 guid（2.0/5.1 腿与 `--01` 容器都能解；
    # 解出来的字段见 docs/11 §4.2：guid/vid/platform/ts）。注意 cKey 每次请求都变，
    # 只能用它**取 guid**，不能拿 cKey 本身当设备主键。
    ckey = str(body.get("cKey") or "").strip()
    if ckey:
        try:
            from . import security

            info = security.verify_ckey(ckey)
        except Exception:  # noqa: BLE001
            info = None
        if info:
            ckey_guid = str(info.get("guid") or "").strip()
            if ckey_guid:
                return "ckey", ckey_guid[:128]

    # 兜底：qimei / devid / device_id / install_id
    for field in ("qimei", "qimei36", "devid", "device_id", "install_id"):
        value = str(body.get(field) or "").strip()
        if value:
            return field, value[:128]

    ip = request.client.host if request.client else ""
    return "ip", f"ip:{ip}"


def _field(body: dict[str, Any], *names: str, limit: int = 128) -> str:
    for name in names:
        value = str(body.get(name) or "").strip()
        if value:
            return value[:limit]
    return ""


def identity(request, body: dict[str, Any]) -> dict[str, Any]:
    """完整设备识别结果：主键 + 设备级 QIMEI + 机型指纹。

    * `device_id`：主键（guid / install_id / qimei / ip:…）；
    * `qimei`：QIMEI36（36 hex，设备级、重装不变），命中它也算同一台设备；
    * `model/osver/manufacturer/screeninfo`：只做展示与指纹比对，不单独当键。
    """
    source, device_id = _identify_base(request, body)
    return {
        "source": source,
        "device_id": device_id,
        "qimei": _field(body, "qimei", "qimei36", limit=64),
        "model": _field(body, "devicemodel", "device_model", limit=100),
        "osver": _field(body, "osver", limit=50),
        "manufacturer": _field(body, "manufacturer", limit=100),
        "screeninfo": _field(body, "screeninfo", limit=50),
        "platform": _field(body, "platform", limit=20),
    }


def identify(request, body: dict[str, Any]) -> tuple[str, str]:
    """兼容入口：只要 `(source, device_id)`。"""
    return _identify_base(request, body)


# ---------------------------------------------------------------------------
# 记录未授权请求
# ---------------------------------------------------------------------------
def _new_code(cur) -> str:
    for _ in range(20):
        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LEN))
        if not cur.execute("SELECT 1 FROM pending_devices WHERE code=?", (code,)).fetchone() and not cur.execute(
            "SELECT 1 FROM device_matches WHERE code=?", (code,)
        ).fetchone():
            return code
    return secrets.token_hex(4).upper()


def touch(info: dict[str, Any], *, ip: str = "", ua: str = "", path: str = "") -> dict[str, Any]:
    """记录/更新一台未授权设备，返回带激活码的记录。"""
    now = db.now()
    source = str(info.get("source") or "ip")
    device_id = str(info.get("device_id") or "")
    key = f"{source}:{device_id}"
    qimei = str(info.get("qimei") or "")[:64]
    model = str(info.get("model") or "")[:100]
    osver = str(info.get("osver") or "")[:50]
    manufacturer = str(info.get("manufacturer") or "")[:100]
    screeninfo = str(info.get("screeninfo") or "")[:50]
    platform = str(info.get("platform") or "")[:20]
    with db.cursor() as cur:
        cur.execute("BEGIN IMMEDIATE")
        # 清理过期的未授权记录（已绑定的保留作审计）
        cur.execute("DELETE FROM pending_devices WHERE bound_at IS NULL AND last_seen<?", (now - PENDING_TTL,))
        row = cur.execute("SELECT * FROM pending_devices WHERE device_key=?", (key,)).fetchone()
        if row is None:
            code = _new_code(cur)
            cur.execute(
                "INSERT INTO pending_devices(device_key,device_id,qimei,source,ip,ua,platform,model,osver,"
                "manufacturer,screeninfo,last_path,hits,code,code_expires,first_seen,last_seen)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,1,?,?,?,?)",
                (key, device_id, qimei, source, ip or "", (ua or "")[:300], platform, model, osver,
                 manufacturer, screeninfo, path, code, now + CODE_TTL, now, now),
            )
        else:
            code = row["code"] or ""
            expires = int(row["code_expires"] or 0)
            if not code or expires <= now:
                code = _new_code(cur)
                expires = now + CODE_TTL
            cur.execute(
                "UPDATE pending_devices SET ip=COALESCE(NULLIF(?,''),ip),ua=COALESCE(NULLIF(?,''),ua),"
                "qimei=COALESCE(NULLIF(?,''),qimei),platform=COALESCE(NULLIF(?,''),platform),"
                "model=COALESCE(NULLIF(?,''),model),osver=COALESCE(NULLIF(?,''),osver),"
                "manufacturer=COALESCE(NULLIF(?,''),manufacturer),screeninfo=COALESCE(NULLIF(?,''),screeninfo),"
                "last_path=?,hits=hits+1,code=?,code_expires=?,last_seen=? WHERE id=?",
                (ip or "", (ua or "")[:300], qimei, platform, model, osver, manufacturer, screeninfo,
                 path, code, expires, now, row["id"]),
            )
        return dict(cur.execute("SELECT * FROM pending_devices WHERE device_key=?", (key,)).fetchone())


# ---------------------------------------------------------------------------
# 局域网判定
# ---------------------------------------------------------------------------
def _same_lan(console_ip: str, device_ip: str) -> bool:
    try:
        a = ipaddress.ip_address(str(console_ip or ""))
        b = ipaddress.ip_address(str(device_ip or ""))
    except ValueError:
        return False
    if a == b:
        return True
    # 用户中心开在本机（127.0.0.1）时，视为"在后台这台机器旁边"，内网设备都算同网
    if a.is_loopback:
        return b.is_private or b.is_loopback
    if a.version != b.version:
        return False
    prefix = 24 if a.version == 4 else 64
    return ipaddress.ip_network(f"{a}/{prefix}", strict=False) == ipaddress.ip_network(f"{b}/{prefix}", strict=False)


def _public(row: dict[str, Any], console_ip: str) -> dict[str, Any]:
    now = db.now()
    return {
        "id": row["id"],
        "device_id": row["device_id"],
        "source": row["source"],
        "ip": row["ip"] or "",
        "ua": row["ua"] or "",
        "platform": row["platform"] or "",
        "qimei": row["qimei"] or "",
        "model": row["model"] or "",
        "osver": row["osver"] or "",
        "hits": int(row["hits"] or 0),
        "code": row["code"] or "",
        "code_expires": int(row["code_expires"] or 0),
        "code_expires_in": max(0, int(row["code_expires"] or 0) - now),
        "first_seen": row["first_seen"],
        "last_seen": row["last_seen"],
        "same_lan": _same_lan(console_ip, row["ip"] or ""),
    }


def list_pending(console_ip: str, *, limit: int = 30, include_all: bool = False) -> list[dict[str, Any]]:
    now = db.now()
    rows = db.rows(
        "SELECT * FROM pending_devices WHERE bound_at IS NULL AND last_seen>=? "
        "ORDER BY last_seen DESC LIMIT ?",
        (now - VISIBLE_WINDOW, max(1, min(int(limit or 30), 100))),
    )
    items = [_public(row, console_ip) for row in rows]
    if not include_all:
        items = [item for item in items if item["same_lan"]]
    return items


# ---------------------------------------------------------------------------
# 绑定
# ---------------------------------------------------------------------------
_BIND_ERRORS = {
    "quota_exhausted": "解析配额不足或账号已到期，请先充值/续期",
    "owned": "设备已绑定其他用户，请先在对方账号解绑",
    "limit": "设备授权数量已达上限，请先解绑旧设备",
    "missing": "设备号缺失，无法授权",
}


def bind(
    user: dict[str, Any],
    *,
    ref: str = "",
    code: str = "",
    name: str = "",
    ip: str = "",
) -> tuple[dict | None, str]:
    """把一台待授权设备绑到当前服务用户。`ref` 为记录 id 或 device_key；`code` 为激活码。"""
    now = db.now()
    row = None
    ref = str(ref or "").strip()
    code = str(code or "").strip().upper()
    if ref:
        if ref.isdigit():
            row = db.row("SELECT * FROM pending_devices WHERE id=? AND bound_at IS NULL", (int(ref),))
        else:
            row = db.row("SELECT * FROM pending_devices WHERE device_key=? AND bound_at IS NULL", (ref,))
    if row is None and code:
        row = db.row("SELECT * FROM pending_devices WHERE code=? AND bound_at IS NULL", (code,))
    if row is None:
        return None, "not_found"

    if int(row["last_seen"] or 0) < now - PENDING_TTL:
        return None, "设备请求已过期，请在客户端重新发起一次解析"
    if code and not ref and int(row["code_expires"] or 0) <= now:
        return None, "激活码已过期，请在客户端重新发起一次解析"
    if ref and not _same_lan(ip, row["ip"] or ""):
        return None, "该设备不在同一局域网，请改用激活码绑定"

    device, state = appusers.ensure_device(
        user,
        row["device_id"],
        name=name or row["model"] or "客户端设备",
        model=row["model"] or "",
        platform=row["platform"] or "",
        ip=ip or row["ip"] or "",
        qimei=row["qimei"] or "",
    )
    if not device:
        return None, _BIND_ERRORS.get(state, "授权失败")
    db.execute(
        "UPDATE pending_devices SET bound_user_id=?,bound_at=? WHERE id=?",
        (user["id"], now, row["id"]),
    )
    return device, state


# ---------------------------------------------------------------------------
# 未授权响应（错误 + 激活码）
# ---------------------------------------------------------------------------
def denial(request, body: dict[str, Any], row: dict[str, Any]) -> Response:
    code = row["code"] or ""
    device_id = row["device_id"] or row["device_key"]
    expires_in = max(0, int(row["code_expires"] or 0) - db.now())
    msg = f"设备未授权：请登录用户中心授权，或在用户中心输入激活码 {code}"

    otype = str(body.get("otype") or request.query_params.get("otype") or "").lower()
    if otype == "xml":
        content = (
            '<?xml version="1.0" encoding="utf-8" standalone="no" ?>'
            "<root><s>f</s><em>40102</em><exem>0</exem>"
            f"<msg>{escape(msg)}</msg>"
            f"<activation_code>{escape(code)}</activation_code>"
            f"<device_id>{escape(str(device_id))}</device_id>"
            f"<expires_in>{expires_in}</expires_in>"
            "<vl><cnt>0</cnt></vl></root>"
        )
        # 200 + s=f：官方客户端只认业务码，HTTP 401 会让它当网络错误反复重试
        return Response(content, media_type="application/xml")

    payload = {
        "code": 40102,
        "msg": msg,
        "activation_code": code,
        "device_id": device_id,
        "expires_in": expires_in,
        "match": {
            "code": code,
            "device_id": device_id,
            "expires_in": expires_in,
            "expires_at": int(row["code_expires"] or 0),
        },
    }
    if request.url.path == "/getinfo":
        # iOS 的 getinfo 只认 QZOutputJson= 包裹
        import json

        text = "QZOutputJson=" + json.dumps(payload, ensure_ascii=False) + ";"
        return Response(text, media_type="application/javascript", status_code=401)
    return JSONResponse(payload, status_code=401)
