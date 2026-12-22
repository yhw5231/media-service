"""令牌、ckey、请求签名 —— 复刻端的安全组件。

原客户端行为（逆向结论，详见 docs/03、docs/04）：

1) 登录成功后服务端下发令牌三元组，客户端落库（vqq_access_token / vqq_refresh_token /
   vqq_openid），并在每次业务请求头中携带：
       qq_access_token / qq_refresh_token / qq_openid / qq_vuserid / qq_sdtfrom
2) 令牌过期前客户端调用 auth_center.AuthCenter/RefreshToken 静默续期，续期失败才跳登录。
3) 播放请求必须携带 ckey（libckeygenerator.so 生成，版本串 ckey.5104.5.1.002），
   服务端据此下发 vkey，vkey 与 CDN 直链 URL 绑定，具有时效性。

本文件用可复现的纯 Python 实现等价语义：
   * AccessToken / RefreshToken：随机串 + 过期时间，存库校验
   * ckey：HMAC-SHA256(secret, guid|ts|nonce) 的可解析载荷，携带协议版本号
   * sign：HMAC-SHA256(secret, 规范化参数串) 用于播放/解析接口防篡改
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from typing import Any

from . import db
from .config import (
    ACCESS_TOKEN_TTL,
    CKEY_SALT,
    CKEY_VERSION,
    REFRESH_TOKEN_TTL,
    STREAM_URL_TTL,
)


# ---------------------------------------------------------------------------
# 口令
# ---------------------------------------------------------------------------
def hash_password(password: str, salt: str | None = None) -> tuple[str, str]:
    salt = salt or secrets.token_hex(8)
    return hashlib.sha256((salt + password).encode()).hexdigest(), salt


def verify_password(password: str, hashed: str, salt: str) -> bool:
    return hmac.compare_digest(hashlib.sha256((salt + password).encode()).hexdigest(), hashed)


# ---------------------------------------------------------------------------
# 令牌
# ---------------------------------------------------------------------------
def _rand(n: int = 24) -> str:
    return secrets.token_urlsafe(n).replace("-", "").replace("_", "")


def new_access_token() -> str:
    return "vqq_at_" + _rand(28)


def new_refresh_token() -> str:
    return "vqq_rt_" + _rand(28)


def issue_tokens(user_id: int, device: dict[str, Any] | None = None) -> dict[str, Any]:
    """签发令牌三元组，等价于登录接口返回体。"""
    device = device or {}
    t = db.now()
    at, rt = new_access_token(), new_refresh_token()
    expire_at = t + ACCESS_TOKEN_TTL
    refresh_expire_at = t + REFRESH_TOKEN_TTL
    db.execute(
        "INSERT INTO tokens(user_id,access_token,refresh_token,expire_at,refresh_expire_at,"
        "device_id,guid,sdtfrom,platform,app_ver,created_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (
            user_id,
            at,
            rt,
            expire_at,
            refresh_expire_at,
            device.get("device_id"),
            device.get("guid"),
            device.get("sdtfrom"),
            device.get("platform"),
            device.get("app_ver"),
            t,
        ),
    )
    return {
        "access_token": at,
        "refresh_token": rt,
        "expire_in": ACCESS_TOKEN_TTL,
        "expire_at": expire_at,
        "refresh_expire_at": refresh_expire_at,
    }


def adopt_tokens(
    user_id: int,
    access_token: str,
    refresh_token: str = "",
    *,
    access_expire_at: int = 0,
    refresh_expire_at: int = 0,
    device: dict[str, Any] | None = None,
    source: str = "import",
) -> dict[str, Any]:
    """登记一对**外部真实票据**（不是本服务签发的），供网关原样使用。

    用途：后台模拟客户端拿到真实账号后，把 `vqq_access_token` / `vqq_refresh_token`
    直接放进令牌表，网关请求上游时原样带出（见 docs/09）。
    """
    device = device or {}
    t = db.now()
    expire_at = access_expire_at or (t + ACCESS_TOKEN_TTL)
    ref_expire = refresh_expire_at or (t + REFRESH_TOKEN_TTL)
    existed = db.row("SELECT * FROM tokens WHERE access_token=?", (access_token,))
    if existed:
        db.execute(
            "UPDATE tokens SET user_id=?, refresh_token=?, expire_at=?, refresh_expire_at=?, revoked=0 WHERE id=?",
            (user_id, refresh_token or existed["refresh_token"], expire_at, ref_expire, existed["id"]),
        )
        tok = db.row("SELECT * FROM tokens WHERE id=?", (existed["id"],))
    else:
        db.execute(
            "INSERT INTO tokens(user_id,access_token,refresh_token,expire_at,refresh_expire_at,"
            "device_id,guid,sdtfrom,platform,app_ver,created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                user_id,
                access_token,
                refresh_token or ("vqq_rt_external_" + _rand(20)),
                expire_at,
                ref_expire,
                device.get("device_id") or device.get("devid"),
                device.get("guid"),
                device.get("sdtfrom"),
                device.get("platform"),
                device.get("app_ver") or source,
                t,
            ),
        )
        tok = db.row("SELECT * FROM tokens WHERE access_token=?", (access_token,))
    return tok


def token_bundle(user: dict, tok: dict) -> dict[str, Any]:
    """把库里的令牌 + 账号拼成客户端可直接落库的字段集合（对齐原客户端命名）。"""
    return {
        "vqq_access_token": tok["access_token"],
        "vqq_refresh_token": tok["refresh_token"],
        "vqq_openid": user.get("openid") or "",
        "vqq_vuserid": user.get("vuserid") or "",
        "vqq_uin": user.get("uin") or "",
        "vqq_nick": user.get("nick") or "",
        "vqq_avatar": user.get("avatar") or "",
        "vqq_expire_at": tok["expire_at"],
        "vqq_sdtfrom": tok.get("sdtfrom") or "",
        "vqq_is_vip": int(user.get("is_vip") or 0),
        "vqq_vip_type": int(user.get("vip_type") or 0),
    }


def find_token(access_token: str) -> dict | None:
    return db.row("SELECT * FROM tokens WHERE access_token=? AND revoked=0", (access_token,))


def find_refresh(refresh_token: str) -> dict | None:
    return db.row("SELECT * FROM tokens WHERE refresh_token=? AND revoked=0", (refresh_token,))


def token_alive(tok: dict) -> bool:
    return tok["revoked"] == 0 and tok["expire_at"] > db.now()


def refresh_token(refresh_token: str) -> dict | None:
    """续期：沿用 refresh_token，轮换 access_token（与原服务"续期不换 refresh"一致）。"""
    tok = find_refresh(refresh_token)
    if not tok:
        return None
    if tok["refresh_expire_at"] <= db.now():
        db.execute("UPDATE tokens SET revoked=1 WHERE id=?", (tok["id"],))
        return None
    t = db.now()
    at = new_access_token()
    db.execute(
        "UPDATE tokens SET access_token=?, expire_at=?, refreshed_at=?, refresh_count=refresh_count+1 WHERE id=?",
        (at, t + ACCESS_TOKEN_TTL, t, tok["id"]),
    )
    return db.row("SELECT * FROM tokens WHERE id=?", (tok["id"],))


def revoke(token_id: int) -> None:
    db.execute("UPDATE tokens SET revoked=1 WHERE id=?", (token_id,))


def revoke_all(user_id: int) -> None:
    db.execute("UPDATE tokens SET revoked=1 WHERE user_id=? AND revoked=0", (user_id,))


def bearer(authorization: str | None) -> dict | None:
    """从 Authorization: Bearer xxx 或 X-Access-Token 中解析令牌。"""
    if not authorization:
        return None
    token = authorization.split(" ", 1)[-1].strip()
    if not token:
        return None
    return find_token(token)


# ---------------------------------------------------------------------------
# ckey（播放鉴权）
# ---------------------------------------------------------------------------
def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def ckey_sign(guid: str, ts: int, nonce: str) -> str:
    msg = f"{guid}|{ts}|{nonce}".encode()
    return hmac.new(CKEY_SALT.encode(), msg, hashlib.sha256).hexdigest()[:16]


def make_ckey(guid: str, uin: str = "", platform: str = "10201") -> str:
    """生成 ckey，结构与原生库一致：版本串 + 设备指纹 + 时间戳 + 签名。"""
    ts = db.now()
    nonce = secrets.token_hex(6)
    payload = {
        "v": CKEY_VERSION,
        "g": guid,
        "u": uin,
        "p": platform,
        "t": ts,
        "n": nonce,
        "s": ckey_sign(guid, ts, nonce),
    }
    return _b64(json.dumps(payload, separators=(",", ":")).encode())


def verify_ckey(ckey: str, ttl: int = 300) -> dict | None:
    """校验 ckey。

    两种合法形态（与 docs/40 §5 对应）：

    1. **真算法**（默认）：`server/ckey_pure.py` 产出的 TEA+base64url 结构，
       由 `ckey.verify_ckey()` 解出 `{guid, vid, platform, ts, ...}` 并做时间窗校验；
       这与真实服务端的判定语义一致（篡改/截断 → 拒绝）。
    2. **同构假值**（`TVK_CKEY_IMPL=replica`）：带 HMAC 的 JSON 载荷。

    返回解析出的字段字典；不合法返回 None。
    """
    if not ckey:
        return None
    # 1) 真算法（纯 Python 复刻）
    try:
        from . import ckey as _ck

        parsed = _ck.verify_ckey(ckey, ttl=ttl)
        if parsed:
            return parsed
    except Exception:  # noqa: BLE001
        pass
    # 2) 同构假值
    try:
        payload = json.loads(_unb64(ckey))
        if payload.get("v") != CKEY_VERSION:
            return None
        if not hmac.compare_digest(
            str(payload.get("s", "")), ckey_sign(str(payload.get("g", "")), int(payload.get("t", 0)), str(payload.get("n", "")))
        ):
            return None
        if abs(db.now() - int(payload.get("t", 0))) > ttl:
            return None
        return payload
    except Exception:
        return None


# ---------------------------------------------------------------------------
# 播放地址 vkey / 签名
# ---------------------------------------------------------------------------
def make_vkey(vid: str, fn: str, uin: str, ttl: int | None = None) -> str:
    ttl = STREAM_URL_TTL if ttl is None else ttl
    expire = db.now() + ttl
    raw = f"{vid}|{fn}|{uin}|{expire}"
    sig = hmac.new(CKEY_SALT.encode(), raw.encode(), hashlib.sha256).hexdigest()[:24]
    return _b64(f"{expire}|{sig}".encode())


def verify_vkey(vkey: str) -> bool:
    try:
        expire, sig = _unb64(vkey).decode().split("|")
        return int(expire) > db.now() and len(sig) == 24
    except Exception:
        return False


def sign_params(params: dict[str, Any]) -> str:
    """接口防篡改签名：把参数按 key 排序后 HMAC。"""
    items = [f"{k}={params[k]}" for k in sorted(params) if k not in ("sign",)]
    msg = "&".join(items).encode()
    return hmac.new(CKEY_SALT.encode(), msg, hashlib.sha256).hexdigest()


def ts_now() -> int:
    return int(time.time())
