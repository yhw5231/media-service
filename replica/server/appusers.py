"""服务用户（终端用户）与设备授权。

与 `users` / `accounts` 的区别：
    * `users` / `accounts` 是腾讯账号（账号池，供网关代取播放地址）；
    * `app_users` 是本复刻服务自己的用户，注册/登录后使用客户端网关；
    * 每个服务用户可授权 N 台设备（`max_devices`，0=不限），
      登录时自动绑定当前设备，超配额返回 `limit`，由用户解绑旧设备或管理员调整配额。

设备标识：
    客户端登录/取流时带 `device_id`（或 `X-Device-Id`）。没有真实设备号时可用
    guid / 安装 id 代替，只要同一台设备稳定即可。
"""
from __future__ import annotations

import re
import secrets
import sqlite3
from typing import Any

from . import db, membership, security
from .config import APP_DEFAULT_MAX_DEVICES, APP_SESSION_TTL

USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")
MIN_PASSWORD = 6

#: 管理后台可改的字段（password 单独处理）
EDITABLE_FIELDS = {"nick", "phone", "email", "status", "max_devices", "expire_at", "remark"}
EDITABLE_FIELDS |= {"parse_limit", "quota_reset"}


# ---------------------------------------------------------------------------
# 展示
# ---------------------------------------------------------------------------
def device_count(user_id: int, status: int | None = 1) -> int:
    if status is None:
        sql = "SELECT COUNT(*) c FROM app_devices WHERE user_id=?"
        args: tuple = (user_id,)
    else:
        sql = "SELECT COUNT(*) c FROM app_devices WHERE user_id=? AND status=?"
        args = (user_id, status)
    return int(db.row(sql, args)["c"] or 0)


def public(row: dict | None, *, with_count: bool = True) -> dict[str, Any]:
    if not row:
        return {}
    out = dict(row)
    out.pop("password", None)
    out.pop("salt", None)
    if with_count:
        out["device_count"] = device_count(row["id"])
        out["device_count_all"] = device_count(row["id"], None)
    status = quota_status(row)
    base_max = int(row.get("max_devices") or 0)
    out["base_max_devices"] = base_max
    out["base_parse_limit"] = int(row.get("parse_limit") or 0)
    out["base_source"] = "plan" if row.get("subscription_id") else "free"
    out["bonus_devices"] = int(row.get("bonus_devices") or 0)
    out["max_devices"] = effective_max_devices(row)
    out["parse_limit"] = status["limit"]
    out["parse_used"] = status["used"]
    out["parse_buckets"] = status["buckets"]
    max_dev = out["max_devices"]
    out["max_devices_label"] = "不限" if max_dev == 0 else f"{max_dev} 台"
    out["state"] = user_state(out)
    out["quota"] = status
    out["subscription"] = membership.current_subscription(out)
    return out


from .authorization import quota_status, consume_quota, create_match, bind_match, effective_max_devices, _public_quota


def user_state(row: dict) -> str:
    if int(row.get("status") or 0) != 1:
        return "disabled"
    exp = row.get("expire_at")
    if exp and int(exp) <= db.now():
        return "expired"
    return "active"


def public_device(row: dict | None) -> dict[str, Any]:
    if not row:
        return {}
    out = dict(row)
    # 设备级清晰度：None 与 "" 对客户端含义相同（跟随客户端/不限制）
    out["default_defn"] = out.get("default_defn") or ""
    out["max_defn"] = out.get("max_defn") or ""
    out["state"] = "authorized" if int(out.get("status") or 0) == 1 else "revoked"
    last = int(out.get("last_seen") or 0)
    out["online"] = bool(last and db.now() - last <= 600)
    out["last_seen_in"] = max(0, db.now() - last) if last else None
    return out


# ---------------------------------------------------------------------------
# 用户
# ---------------------------------------------------------------------------
def get(user_id: int) -> dict | None:
    return db.row("SELECT * FROM app_users WHERE id=?", (user_id,))


def get_by_username(username: str) -> dict | None:
    return db.row("SELECT * FROM app_users WHERE username=?", ((username or "").strip(),))


def register(
    username: str,
    password: str,
    *,
    nick: str = "",
    phone: str = "",
    email: str = "",
    max_devices: int | None = None,
    status: int = 1,
    expire_at: int | None = None,
    remark: str = "",
    parse_limit: int | None = None,
    quota_reset: str | None = None,
    expire_days: int | None = None,
    source: str = "admin",
    ip: str = "",
    device_id: str = "",
    registration_code: str = "",
    registration_code_hash: str = "",
    oauth_subject: str = "",
    registration_details: dict[str, Any] | None = None,
) -> tuple[dict | None, str]:
    """创建服务用户。

    没显式传参时，一律取「系统设置」里的默认值（设备授权数 / 解析次数 / 重置规则 /
    有效期天数），顺序是：显式参数 > 系统设置 > 环境变量兜底。
    """
    from . import settings_service

    username = (username or "").strip()
    if not USERNAME_RE.match(username):
        return None, "用户名需 3-32 位字母、数字、下划线、点或短横线"
    if len(password or "") < MIN_PASSWORD:
        return None, f"密码至少 {MIN_PASSWORD} 位"
    if source not in ("admin", "normal", "yaohuo"):
        return None, "注册方式无效"
    if source == "yaohuo":
        max_devices = settings_service.get("app_oauth_default_max_devices")
        parse_limit = settings_service.get("app_oauth_default_parse_limit")
        quota_reset = settings_service.get("app_oauth_default_quota_reset")
        expire_days = settings_service.get("app_oauth_default_expire_days")
    policy = {key: settings_service.get(key) for key in (
        "app_register_enabled", "app_oauth_enabled", "app_oauth_register_enabled",
        "app_register_code_required", "app_register_ip_limit",
        "app_register_ip_window_hours", "app_register_device_limit")}
    device_id = str(device_id or "").strip()
    if len(device_id) > 200:
        return None, "设备标识最多 200 字"
    pwd, salt = security.hash_password(password)
    t = db.now()
    redeem_result: dict[str, Any] | None = None

    try:
        max_devices = membership.integer(settings_service.app_default_max_devices() if max_devices is None else max_devices, "设备数", 0, 10000)
        parse_limit = membership.integer(settings_service.app_default_parse_limit() if parse_limit is None else parse_limit, "解析次数", 0, 1_000_000)
        status = membership.integer(status, "状态", 0, 1)
        days = membership.integer(settings_service.app_default_expire_days() if expire_days is None else expire_days, "有效天数", 0, 36500)
        if expire_at not in (None, "", 0, "0"):
            expire_at = membership.integer(expire_at, "到期时间", 0, 253402300799)
        else:
            expire_at = None
    except ValueError as exc:
        return None, str(exc)
    reset_rule = str(quota_reset or "").strip().lower() or settings_service.app_default_quota_reset()
    if reset_rule not in ("daily", "weekly", "monthly"):
        return None, "重置规则须为 daily / weekly / monthly"
    if expire_at is None and days > 0:
        expire_at = t + days * 86400
    # Explicit defaults also apply when an existing database still has DEFAULT 0.
    values = (
            username,
            pwd,
            salt,
            (nick or "").strip() or username,
            (phone or "").strip(),
            (email or "").strip(),
            status,
            max_devices,
            expire_at,
            remark or "",
            t,
            t,
            parse_limit,
            reset_rule,
            max_devices,
            parse_limit,
            reset_rule,
        )
    try:
        with db.cursor() as cur:
            cur.execute("BEGIN IMMEDIATE")
            if source == "yaohuo":
                if not policy["app_oauth_enabled"]:
                    raise ValueError("第三方授权登录已关闭")
                if not oauth_subject:
                    raise ValueError("缺少第三方用户标识")
                existing = cur.execute("SELECT u.* FROM app_oauth_identities i JOIN app_users u ON u.id=i.user_id "
                                       "WHERE i.provider='yaohuo' AND i.subject=?", (oauth_subject,)).fetchone()
                if existing:
                    return dict(existing), "ok"
                if not policy["app_oauth_register_enabled"]:
                    raise ValueError("第三方授权注册已关闭")
            if source == "normal" and not policy["app_register_enabled"]:
                raise ValueError("普通注册已关闭")
            if source != "admin":
                if policy["app_register_device_limit"]:
                    if not device_id:
                        raise ValueError("注册需要设备标识，请使用支持设备标识的客户端")
                    count = cur.execute("SELECT COUNT(*) FROM app_registrations WHERE device_id=?", (device_id,)).fetchone()[0]
                    if count >= policy["app_register_device_limit"]:
                        raise ValueError("此设备注册账号数已达上限")
                if policy["app_register_ip_limit"]:
                    if not ip:
                        raise ValueError("无法识别注册 IP")
                    since = t - policy["app_register_ip_window_hours"] * 3600
                    count = cur.execute("SELECT COUNT(*) FROM app_registrations WHERE ip=? AND created_at>=?", (ip, since)).fetchone()[0]
                    if count >= policy["app_register_ip_limit"]:
                        raise ValueError("此 IP 在统计周期内注册账号数已达上限")
                if policy["app_register_code_required"] and not (registration_code or registration_code_hash):
                    raise ValueError("注册需要有效注册码")
            if cur.execute("SELECT 1 FROM app_users WHERE username=?", (username,)).fetchone():
                raise ValueError("用户名已存在")
            cur.execute("INSERT INTO app_users(username,password,salt,nick,phone,email,status,max_devices,"
                        "expire_at,remark,created_at,updated_at,parse_limit,quota_reset,"
                        "free_max_devices,free_parse_limit,free_quota_reset) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", values)
            uid = cur.lastrowid
            if source != "admin":
                cur.execute("INSERT INTO app_registrations(user_id,username,source,ip,device_id,created_at) VALUES(?,?,?,?,?,?)",
                            (uid, username, source, ip, device_id, t))
                if registration_code or registration_code_hash:
                    fresh = dict(cur.execute("SELECT * FROM app_users WHERE id=?", (uid,)).fetchone())
                    redeem_result = membership.redeem_in_transaction(
                        cur, fresh, registration_code_hash or membership.code_hash(registration_code), purpose="registration")
            if source == "yaohuo":
                cur.execute("INSERT INTO app_oauth_identities(provider,subject,user_id,created_at) VALUES('yaohuo',?,?,?)",
                            (oauth_subject, uid, t))
    except ValueError as exc:
        return None, str(exc)
    except sqlite3.IntegrityError:
        return None, "用户名或授权账号已存在"
    if registration_details is not None and redeem_result is not None:
        registration_details.clear()
        registration_details.update(redeem_result)
    return get(uid), "ok"


def update(user_id: int, fields: dict[str, Any]) -> tuple[dict | None, str]:
    row = get(user_id)
    if not row:
        return None, "用户不存在"
    fields = dict(fields or {})
    if "expire_days" in fields:
        if "expire_at" in fields:
            return None, "有效天数与到期时间只能选择一项"
        try:
            days = membership.integer(fields.pop("expire_days"), "有效天数", 0, 36500)
        except ValueError as exc:
            return None, str(exc)
        fields["expire_at"] = db.now() + days * 86400 if days else None
    sets, args, clean = [], [], {}
    for key, value in (fields or {}).items():
        if key not in EDITABLE_FIELDS:
            continue
        if key == "quota_reset" and value not in ("daily", "weekly", "monthly"):
            return None, "重置规则须为 daily / weekly / monthly"
        if key in ("status", "max_devices", "expire_at", "parse_limit"):
            try:
                bounds = {"status": ("状态", 1), "max_devices": ("设备数", 10000),
                          "parse_limit": ("解析次数", 1_000_000), "expire_at": ("到期时间", 253402300799)}
                label, maximum = bounds[key]
                value = None if key == "expire_at" and value in (None, "") else membership.integer(value, label, 0, maximum)
            except ValueError as exc:
                return None, str(exc)
            if key == "expire_at" and value == 0:
                value = None
        sets.append(f"{key}=?")
        args.append(value)
        clean[key] = value
    if not sets:
        return row, "没有可更新字段"
    if "quota_reset" in clean and clean["quota_reset"] != row["quota_reset"]:
        sets.append("quota_period=''")
    # 尚未开通套餐的账号，管理员编辑的就是注册免费基础额度；套餐用户仅覆盖当前基础配额，
    # 不修改 free_* 原始免费额度，兑换码增量 bonus_* 也始终由独立字段保存。
    if not row.get("subscription_id"):
        for key, column in (("max_devices", "free_max_devices"), ("parse_limit", "free_parse_limit"),
                            ("quota_reset", "free_quota_reset")):
            if key in clean:
                sets.append(f"{column}=?")
                args.append(clean[key])
    sets.append("updated_at=?")
    args.append(db.now())
    args.append(user_id)
    db.execute(f"UPDATE app_users SET {', '.join(sets)} WHERE id=?", args)
    return get(user_id), "ok"


def set_password(user_id: int, password: str) -> tuple[bool, str]:
    if len(password or "") < MIN_PASSWORD:
        return False, f"密码至少 {MIN_PASSWORD} 位"
    pwd, salt = security.hash_password(password)
    db.execute(
        "UPDATE app_users SET password=?, salt=?, updated_at=? WHERE id=?",
        (pwd, salt, db.now(), user_id),
    )
    # 改密后强制所有旧会话下线
    revoke_sessions(user_id)
    return True, "ok"


def change_password(user_id: int, old_password: str, new_password: str) -> tuple[bool, str]:
    row = get(user_id)
    if not row:
        return False, "用户不存在"
    if not security.verify_password(old_password or "", row["password"], row["salt"]):
        return False, "原密码不正确"
    return set_password(user_id, new_password)


def delete(user_id: int) -> bool:
    db.execute("DELETE FROM app_sessions WHERE user_id=?", (user_id,))
    db.execute("DELETE FROM app_devices WHERE user_id=?", (user_id,))
    db.execute("DELETE FROM app_users WHERE id=?", (user_id,))
    return True


def list_users(keyword: str = "", page: int = 1, size: int = 20) -> dict[str, Any]:
    page = max(1, int(page))
    size = max(1, min(int(size), 100))
    where, args = "", []
    if keyword:
        where = " WHERE username LIKE ? OR nick LIKE ? OR phone LIKE ? OR email LIKE ? OR remark LIKE ?"
        args = [f"%{keyword}%"] * 5
    total = int(db.row(f"SELECT COUNT(*) c FROM app_users{where}", args)["c"] or 0)
    rows = db.rows(
        f"SELECT * FROM app_users{where} ORDER BY id DESC LIMIT ? OFFSET ?",
        args + [size, (page - 1) * size],
    )
    items = []
    for row in rows:
        item = public(row)
        sess = db.row(
            "SELECT COUNT(*) c FROM app_sessions WHERE user_id=? AND revoked=0 AND expire_at>?",
            (row["id"], db.now()),
        )
        item["active_sessions"] = int(sess["c"] or 0)
        item["registration"] = db.row("SELECT source,ip,device_id,created_at FROM app_registrations WHERE user_id=? ORDER BY id LIMIT 1", (row["id"],))
        items.append(item)
    return {"total": total, "page": page, "size": size, "items": items}


# ---------------------------------------------------------------------------
# 会话
# ---------------------------------------------------------------------------
def issue_session(
    user_id: int,
    *,
    device_id: str = "",
    ip: str = "",
    ua: str = "",
    ttl: int | None = None,
) -> dict[str, Any]:
    token = "app_" + secrets.token_urlsafe(32).replace("-", "").replace("_", "")
    t = db.now()
    expire_at = t + int(ttl or APP_SESSION_TTL)
    db.execute(
        "INSERT INTO app_sessions(user_id,token,device_id,ip,ua,created_at,expire_at,revoked)"
        " VALUES(?,?,?,?,?,?,?,0)",
        (user_id, token, device_id or "", ip or "", (ua or "")[:300], t, expire_at),
    )
    return {"token": token, "created_at": t, "expire_at": expire_at}


def session_by_token(token: str) -> dict | None:
    if not token:
        return None
    return db.row("SELECT * FROM app_sessions WHERE token=? AND revoked=0", (token,))


def authenticate(token: str, *, allow_expired: bool = False) -> dict[str, Any] | None:
    """校验用户令牌。返回 {"user": 用户行, "session": 会话行}。"""
    sess = session_by_token(token)
    if not sess:
        return None
    if int(sess.get("expire_at") or 0) <= db.now():
        db.execute("UPDATE app_sessions SET revoked=1 WHERE id=?", (sess["id"],))
        return None
    user = get(sess["user_id"])
    if not user or user_state(user) not in (("active", "expired") if allow_expired else ("active",)):
        return None
    return {"user": user, "session": sess}


def login(
    username: str,
    password: str,
    *,
    device_id: str = "",
    device_name: str = "",
    device_model: str = "",
    platform: str = "",
    ip: str = "",
    ua: str = "",
) -> tuple[dict[str, Any] | None, str]:
    row = get_by_username(username)
    if not row or not security.verify_password(password or "", row["password"], row["salt"]):
        return None, "用户名或密码错误"
    return login_user(row, device_id=device_id, device_name=device_name, device_model=device_model,
                      platform=platform, ip=ip, ua=ua)


def login_user(row: dict, *, device_id: str = "", device_name: str = "",
               device_model: str = "", platform: str = "", ip: str = "", ua: str = ""):
    """Create a local session after password or server-side OAuth identity verification."""
    state = user_state(row)
    if state == "disabled":
        return None, "账号已停用，请联系管理员"

    sess = issue_session(row["id"], device_id=device_id, ip=ip, ua=ua)
    db.execute(
        "UPDATE app_users SET last_login_at=?, last_login_ip=?, updated_at=? WHERE id=?",
        (db.now(), ip or "", db.now(), row["id"]),
    )
    device = None
    device_state = "expired" if state == "expired" else "not_requested"
    if device_id and state != "expired":
        device, device_state = ensure_device(
            row,
            device_id,
            name=device_name,
            model=device_model,
            platform=platform,
            ip=ip,
        )
    return {
        "user": get(row["id"]),
        "session": sess,
        "device": device,
        "device_state": device_state,
    }, "ok"


def revoke_sessions(user_id: int) -> int:
    before = int(
        db.row("SELECT COUNT(*) c FROM app_sessions WHERE user_id=? AND revoked=0", (user_id,))["c"] or 0
    )
    db.execute("UPDATE app_sessions SET revoked=1 WHERE user_id=? AND revoked=0", (user_id,))
    return before


def revoke_session(token: str) -> bool:
    db.execute("UPDATE app_sessions SET revoked=1 WHERE token=?", (token,))
    return True


# ---------------------------------------------------------------------------
# 设备授权
# ---------------------------------------------------------------------------
def get_device(device_pk: int) -> dict | None:
    return db.row("SELECT * FROM app_devices WHERE id=?", (device_pk,))


def get_user_device(user_id: int, device_id: str) -> dict | None:
    return db.row(
        "SELECT * FROM app_devices WHERE user_id=? AND device_id=?",
        (user_id, (device_id or "").strip()),
    )


def find_device(device_id: str) -> dict | None:
    """按设备标识找一条设备记录（用于 API Key 场景：没有服务用户上下文）。

    同一 `device_id` 可能属于不同用户（UNIQUE 只在 user_id 内），优先取已授权的。
    """
    did = (device_id or "").strip()
    if not did:
        return None
    return db.row(
        "SELECT * FROM app_devices WHERE device_id=?"
        " ORDER BY (status=1) DESC, id ASC LIMIT 1",
        (did,),
    )


def is_device_authorized(user_id: int, device_id: str) -> dict | None:
    row = get_user_device(user_id, device_id)
    if row and int(row.get("status") or 0) == 1:
        return row
    return None


def find_authorized_device(device_id: str, qimei: str = "") -> dict | None:
    """官方客户端用：按设备号（或设备级 QIMEI36）找一台「已授权且账号有效」的设备。

    同一 `device_id` 可能被不同用户绑定（UNIQUE 只在 user_id 内），取最近活跃的一条；
    用户停用 / 已到期的不算授权。`qimei` 是设备级标识（重装不变），命中它也算同一台设备。
    """
    did = (device_id or "").strip()
    qm = (qimei or "").strip()
    if not did and not qm:
        return None
    row = db.row(
        "SELECT d.*, u.status AS user_status, u.expire_at AS user_expire_at"
        " FROM app_devices d JOIN app_users u ON u.id=d.user_id"
        " WHERE d.status=1 AND (d.device_id=? OR (?<>'' AND d.qimei=?))"
        " ORDER BY (d.device_id=?) DESC, COALESCE(d.last_seen,0) DESC, d.id ASC LIMIT 1",
        (did, qm, qm, did),
    )
    if not row:
        return None
    if int(row.get("user_status") or 0) != 1:
        return None
    if row.get("user_expire_at") and int(row["user_expire_at"]) <= db.now():
        return None
    return row


def ensure_device(
    user: dict, device_id: str, *, name: str = "", model: str = "",
    platform: str = "", ip: str = "", qimei: str = "", force: bool = False,
) -> tuple[dict | None, str]:
    """Atomically enforce ownership and device limits for legacy login/admin paths."""
    from .authorization import _quota
    device_id = (device_id or "").strip()[:200]
    qimei = (qimei or "").strip()[:64]
    if not device_id: return None, "missing"
    t = db.now()
    with db.cursor() as cur:
        cur.execute("BEGIN IMMEDIATE")
        fresh = _quota(cur, user["id"])
        if not force and (fresh["status"] != 1 or (fresh["expire_at"] and fresh["expire_at"] <= t)
                          or _public_quota(fresh)["remaining"] <= 0):
            return None, "quota_exhausted"
        owner = cur.execute("SELECT id FROM app_devices WHERE device_id=? AND status=1 AND user_id<>?", (device_id, user["id"])).fetchone()
        if owner: return None, "owned"
        if qimei:
            owner = cur.execute("SELECT id FROM app_devices WHERE qimei=? AND status=1 AND user_id<>?", (qimei, user["id"])).fetchone()
            if owner: return None, "owned"
        old = cur.execute("SELECT * FROM app_devices WHERE user_id=? AND device_id=?", (user["id"], device_id)).fetchone()
        if old and old["status"] != 1 and not force: return dict(old), "revoked"
        count = cur.execute("SELECT COUNT(*) FROM app_devices WHERE user_id=? AND status=1", (user["id"],)).fetchone()[0]
        max_devices = effective_max_devices(fresh)
        if not force and not old and max_devices > 0 and count >= max_devices:
            return None, "limit"
        cur.execute("INSERT INTO app_devices(user_id,device_id,qimei,name,model,platform,status,first_seen,last_seen,last_ip) VALUES(?,?,?,?,?,?,1,?,?,?) ON CONFLICT(user_id,device_id) DO UPDATE SET status=1,last_seen=excluded.last_seen,last_ip=excluded.last_ip,qimei=COALESCE(NULLIF(?,''),qimei),name=COALESCE(NULLIF(?,''),name),model=COALESCE(NULLIF(?,''),model),platform=COALESCE(NULLIF(?,''),platform)", (user["id"], device_id, qimei, name or "未命名设备", model or "", platform or "", t, t, ip or "", qimei, name, model, platform))
        result = dict(cur.execute("SELECT * FROM app_devices WHERE user_id=? AND device_id=?", (user["id"], device_id)).fetchone())
        return result, "created" if not old else "reactivated" if old["status"] != 1 else "ok"


def authorize_device(
    user_id: int,
    device_id: str,
    *,
    name: str = "",
    model: str = "",
    platform: str = "",
    ip: str = "",
    force: bool = True,
) -> tuple[dict | None, str]:
    user = get(user_id)
    if not user:
        return None, "用户不存在"
    return ensure_device(
        user, device_id, name=name, model=model, platform=platform, ip=ip, force=force
    )


def touch_device(device_pk: int, ip: str = "") -> None:
    db.execute(
        "UPDATE app_devices SET last_seen=?, last_ip=COALESCE(NULLIF(?,''), last_ip) WHERE id=?",
        (db.now(), ip or "", device_pk),
    )


def set_device_status(device_pk: int, status: int) -> bool:
    db.execute("UPDATE app_devices SET status=? WHERE id=?", (1 if status else 0, device_pk))
    return True


def delete_device(device_pk: int) -> bool:
    db.execute("DELETE FROM app_devices WHERE id=?", (device_pk,))
    return True


def list_devices(
    *,
    user_id: int | None = None,
    keyword: str = "",
    status: str = "",
    page: int = 1,
    size: int = 20,
) -> dict[str, Any]:
    page = max(1, int(page))
    size = max(1, min(int(size), 100))
    where, args = [], []
    if user_id:
        where.append("d.user_id=?")
        args.append(int(user_id))
    if status in ("authorized", "revoked"):
        where.append("d.status=?")
        args.append(1 if status == "authorized" else 0)
    if keyword:
        where.append(
            "(d.device_id LIKE ? OR d.name LIKE ? OR d.model LIKE ? OR u.username LIKE ? OR u.nick LIKE ?)"
        )
        args += [f"%{keyword}%"] * 5
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    base = (
        " FROM app_devices d LEFT JOIN app_users u ON u.id=d.user_id" + clause
    )
    total = int(db.row("SELECT COUNT(*) c" + base, args)["c"] or 0)
    rows = db.rows(
        "SELECT d.*, u.username, u.nick AS user_nick, u.status AS user_status" + base +
        " ORDER BY d.status DESC, d.last_seen DESC, d.id DESC LIMIT ? OFFSET ?",
        args + [size, (page - 1) * size],
    )
    return {
        "total": total,
        "page": page,
        "size": size,
        "items": [public_device(r) for r in rows],
    }


# ---------------------------------------------------------------------------
# 统计
# ---------------------------------------------------------------------------
def stats() -> dict[str, Any]:
    t = db.now()
    users = db.rows("SELECT id,status,expire_at,max_devices FROM app_users")
    devices = db.rows("SELECT id,status,last_seen FROM app_devices")
    sessions = db.rows("SELECT id,revoked,expire_at FROM app_sessions")
    active_users = sum(1 for u in users if user_state(u) == "active")
    return {
        "users": len(users),
        "users_active": active_users,
        "users_disabled": sum(1 for u in users if int(u["status"]) != 1),
        "users_expired": sum(1 for u in users if u.get("expire_at") and int(u["expire_at"]) <= t),
        "devices": len(devices),
        "devices_authorized": sum(1 for d in devices if int(d["status"]) == 1),
        "devices_online": sum(
            1 for d in devices
            if int(d["status"]) == 1 and d.get("last_seen") and t - int(d["last_seen"]) <= 600
        ),
        "sessions_active": sum(
            1 for s in sessions
            if not int(s["revoked"]) and int(s["expire_at"]) > t
        ),
        "default_max_devices": APP_DEFAULT_MAX_DEVICES,
    }
