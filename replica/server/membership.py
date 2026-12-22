"""站内积分与订阅：余额、流水、权益、兑换必须在同一 SQLite 事务内提交。"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
from typing import Any

from . import db, settings_service
from .authorization import _period, _quota, _public_quota, effective_max_devices

PLAN_FIELDS = {"name", "description", "price_points", "duration_days",
               "max_devices", "parse_limit", "quota_reset", "status"}
CODE_KINDS = ("points", "plan", "registration", "quota")
MAX_IMPORT_CODES = 5000
MAX_DEVICES = settings_service.DEFAULT_USER_MAX_DEVICES_LIMIT
MAX_PARSE_LIMIT = settings_service.DEFAULT_USER_MAX_PARSE_LIMIT


def integer(value: Any, label: str, minimum: int = 0, maximum: int = 1_000_000_000) -> int:
    if isinstance(value, bool) or not re.fullmatch(r"-?\d+", str(value)):
        raise ValueError(f"{label}须为整数")
    result = int(value)
    if not minimum <= result <= maximum:
        raise ValueError(f"{label}须在 {minimum} 至 {maximum} 之间")
    return result


def text(value: Any, label: str, maximum: int, required: bool = False) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{label}须为文本")
    value = value.strip()
    if len(value) > maximum or (required and not value):
        raise ValueError(f"{label}不能为空且最多 {maximum} 字" if required else f"{label}最多 {maximum} 字")
    return value


def request_key(value: Any, prefix: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{8,100}", value):
        raise ValueError("request_id 须为 8-100 位字母、数字或 _ . : -，重试须复用同一值")
    return prefix + value


def save_plan(fields: dict, plan_id: int | None = None) -> dict:
    old = db.row("SELECT * FROM subscription_plans WHERE id=?", (plan_id,)) if plan_id else None
    if plan_id and not old:
        raise ValueError("套餐不存在")
    values = {**(old or {"description": "", "status": 1}),
              **{k: v for k, v in fields.items() if k in PLAN_FIELDS}}
    values["name"] = text(values.get("name"), "套餐名称", 80, True)
    values["description"] = text(values["description"], "套餐说明", 500)
    for key, label, low, high in [("price_points", "积分价格", 0, 1_000_000_000),
                                  ("duration_days", "有效天数", 1, 36500),
                                  ("max_devices", "设备数", 0, 10000),
                                  ("parse_limit", "解析次数", 0, 1_000_000),
                                  ("status", "状态", 0, 1)]:
        values[key] = integer(values.get(key), label, low, high)
    if values.get("quota_reset") not in ("daily", "weekly", "monthly"):
        raise ValueError("重置周期须为 daily / weekly / monthly")
    keys = sorted(PLAN_FIELDS)
    args = [values[k] for k in keys]
    if old:
        db.execute("UPDATE subscription_plans SET " + ",".join(k + "=?" for k in keys) +
                   ",updated_at=? WHERE id=?", [*args, db.now(), plan_id])
    else:
        plan_id = db.execute("INSERT INTO subscription_plans(" + ",".join(keys) +
                             ",created_at,updated_at) VALUES(" + ",".join("?" for _ in range(len(keys)+2)) +
                             ")", [*args, db.now(), db.now()])
    return db.row("SELECT * FROM subscription_plans WHERE id=?", (plan_id,))


def list_plans(admin: bool = False) -> list[dict]:
    return db.rows("SELECT * FROM subscription_plans" + ("" if admin else " WHERE status=1") + " ORDER BY id DESC")


def _user(cur, user_id: int) -> dict:
    row = cur.execute("SELECT * FROM app_users WHERE id=?", (user_id,)).fetchone()
    if not row:
        raise ValueError("用户不存在")
    if row["status"] != 1:
        raise ValueError("账号已停用")
    return dict(row)


def _plan(cur, plan_id: Any, *, active_only: bool = True) -> dict:
    plan_id = integer(plan_id, "套餐 ID", 1)
    row = cur.execute("SELECT * FROM subscription_plans WHERE id=?" + (" AND status=1" if active_only else ""),
                      (plan_id,)).fetchone()
    if not row:
        raise ValueError("套餐不存在或已下架" if active_only else "套餐不存在")
    return dict(row)


def _points(cur, user: dict, amount: int, kind: str, remark: str, actor: str, key: str | None = None) -> dict:
    balance = user["points"] + amount
    if balance < 0:
        raise ValueError("积分余额不足")
    if balance > 1_000_000_000_000:
        raise ValueError("积分余额超过上限")
    cur.execute("UPDATE app_users SET points=?,updated_at=? WHERE id=?", (balance, db.now(), user["id"]))
    cur.execute("INSERT INTO point_ledger(user_id,username,amount,balance,kind,remark,actor,request_key,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?)", (user["id"], user["username"], amount, balance, kind, remark, actor, key, db.now()))
    return dict(cur.execute("SELECT * FROM point_ledger WHERE id=?", (cur.lastrowid,)).fetchone())


def adjust_points(user_id: int, fields: dict, actor: str) -> dict:
    amount = integer(fields.get("amount"), "调整积分", -1_000_000_000)
    if not amount:
        raise ValueError("调整积分不能为 0")
    remark = text(fields.get("remark", ""), "调整原因", 500, True)
    key = request_key(fields.get("request_id"), "adjust:")
    with db.cursor() as cur:
        cur.execute("BEGIN IMMEDIATE")
        user = _user(cur, user_id)
        old = cur.execute("SELECT * FROM point_ledger WHERE user_id=? AND request_key=?", (user_id, key)).fetchone()
        if old:
            if old["amount"] != amount or old["remark"] != remark:
                raise ValueError("同一 request_id 不能用于不同的积分调整")
            return dict(old)
        return _points(cur, user, amount, "admin", remark, actor, key)


def _activate(cur, user: dict, plan: dict, source: str, actor: str, paid: int = 0, key: str | None = None) -> dict:
    now = db.now()
    expires = max(now, user["expire_at"] or now) + plan["duration_days"] * 86400
    cur.execute("INSERT INTO user_subscriptions(user_id,username,plan_id,plan_json,source,points_paid,"
                "start_at,expire_at,actor,request_key,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (user["id"], user["username"], plan["id"], json.dumps(plan, ensure_ascii=False),
                 source, paid, now, expires, actor, key, now))
    subscription_id = cur.lastrowid
    cur.execute("UPDATE app_users SET subscription_id=?,expire_at=?,max_devices=?,parse_limit=?,quota_reset=?,"
                "parse_used=0,quota_period=?,updated_at=? WHERE id=?",
                (subscription_id, expires, plan["max_devices"], plan["parse_limit"], plan["quota_reset"],
                 _period(plan["quota_reset"], now), now, user["id"]))
    return _subscription(dict(cur.execute("SELECT * FROM user_subscriptions WHERE id=?", (subscription_id,)).fetchone()))


def _subscription(row: dict | None) -> dict | None:
    if not row:
        return None
    row = dict(row)
    row["plan"] = json.loads(row.pop("plan_json"))
    return row


def subscribe(user_id: int, fields: dict, actor: str, *, grant: bool = False) -> dict:
    plan_id = integer(fields.get("plan_id"), "套餐 ID", 1)
    key = request_key(fields.get("request_id"), "grant:" if grant else "purchase:")
    with db.cursor() as cur:
        cur.execute("BEGIN IMMEDIATE")
        user = _user(cur, user_id)
        old = cur.execute("SELECT * FROM user_subscriptions WHERE user_id=? AND request_key=?", (user_id, key)).fetchone()
        if old:
            if old["plan_id"] != plan_id:
                raise ValueError("同一 request_id 不能购买不同套餐")
            return _subscription(dict(old))
        plan = _plan(cur, plan_id)
        if not grant:
            _points(cur, user, -plan["price_points"], "purchase", "购买套餐：" + plan["name"], actor, key)
        return _activate(cur, user, plan, "admin" if grant else "points", actor, 0 if grant else plan["price_points"], key)


def current_subscription(user: dict) -> dict | None:
    if not user.get("subscription_id"):
        return None
    row = _subscription(db.row("SELECT * FROM user_subscriptions WHERE id=? AND user_id=?",
                               (user["subscription_id"], user["id"])))
    if row:
        row["effective_expire_at"] = user.get("expire_at")
        row["active"] = user["status"] == 1 and (not user.get("expire_at") or user["expire_at"] > db.now())
    return row


def history(table: str, user_id: int | None, page: int = 1, size: int = 20) -> dict:
    if table not in ("point_ledger", "user_subscriptions"):
        raise ValueError("无效记录类型")
    page, size = max(1, page), max(1, min(size, 100))
    where, args = (" WHERE user_id=?", [user_id]) if user_id is not None else ("", [])
    total = db.row("SELECT COUNT(*) c FROM " + table + where, args)["c"]
    items = db.rows("SELECT * FROM " + table + where + " ORDER BY id DESC LIMIT ? OFFSET ?", args + [size, (page-1)*size])
    return {"items": [_subscription(item) for item in items] if table == "user_subscriptions" else items,
            "total": total, "page": page, "size": size}


def _code_hash(code: str) -> str:
    return hashlib.sha256(code.encode("ascii")).hexdigest()


def _code_kind(value: Any) -> str:
    if value not in CODE_KINDS:
        raise ValueError("兑换码类型须为 points / plan / registration / quota")
    return value


def _code_options(cur, fields: dict, kind: str, *, restore: bool = False) -> dict:
    """Validate one code type's benefit snapshot. ``restore`` allows delisted plans."""
    max_uses = integer(fields.get("max_uses", 1), "每码可用次数", 1, 1_000_000)
    days = integer(fields.get("expire_days", 0), "兑换码有效天数", 0, 36500)
    points = 0
    plan = None
    add_devices = 0
    add_parse_limit = 0
    parse_period = "daily"
    if kind == "points":
        points = integer(fields.get("points"), "充值积分", 1)
    elif kind == "plan":
        plan = _plan(cur, fields.get("plan_id"), active_only=not restore)
    elif kind == "quota":
        raw_devices = fields.get("add_devices", 0)
        raw_parse = fields.get("add_parse_limit", 0)
        parse_period = str(fields.get("parse_period") or "daily").strip().lower()
        if parse_period not in ("daily", "weekly", "monthly"):
            raise ValueError("解析增量重置周期须为 daily / weekly / monthly")
        add_devices = integer(0 if raw_devices in (None, "") else raw_devices, "增加设备数", 0, MAX_DEVICES)
        add_parse_limit = integer(0 if raw_parse in (None, "") else raw_parse, "增加解析次数", 0, MAX_PARSE_LIMIT)
        if not add_devices and not add_parse_limit:
            raise ValueError("增加设备数和增加解析次数至少填写一项正数")
    return {"max_uses": max_uses, "expire_days": days, "points": points, "plan": plan,
            "add_devices": add_devices, "add_parse_limit": add_parse_limit, "parse_period": parse_period}


def create_codes(fields: dict, actor: str) -> dict:
    kind = _code_kind(fields.get("kind"))
    count = integer(fields.get("count", 1), "生成数量", 1, 100)
    batch = secrets.token_hex(8)
    now = db.now()
    codes = []
    with db.cursor() as cur:
        cur.execute("BEGIN IMMEDIATE")
        options = _code_options(cur, fields, kind)
        expires = now + options["expire_days"] * 86400 if options["expire_days"] else None
        plan = options["plan"]
        for _ in range(count):
            raw = secrets.token_hex(12).upper()
            cur.execute("INSERT INTO redemption_codes(code_hash,code_hint,kind,points,plan_id,plan_json,batch,"
                        "expires_at,actor,created_at,max_uses,add_devices,add_parse_limit,parse_period) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (_code_hash(raw), raw[-4:], kind, options["points"], plan["id"] if plan else None,
                         json.dumps(plan, ensure_ascii=False) if plan else None, batch, expires, actor, now,
                         options["max_uses"], options["add_devices"], options["add_parse_limit"], options["parse_period"]))
            codes.append("-".join(raw[i:i+6] for i in range(0, 24, 6)))
    return {"batch": batch, "codes": codes, "expires_at": expires, "max_uses": options["max_uses"], "kind": kind}


def _normalize_code(code: Any) -> str:
    if not isinstance(code, str) or len(code) > 80:
        raise ValueError("请输入有效兑换码")
    code = re.sub(r"[-\s]", "", code).upper()
    if not re.fullmatch(r"[0-9A-F]{24}", code):
        raise ValueError("兑换码无效")
    return code


def code_hash(code: Any) -> str:
    return _code_hash(_normalize_code(code))


def _parse_import_codes(raw: Any) -> tuple[list[tuple[str, str]], int]:
    """Return normalized unique codes (with digests) and the count of in-input duplicates."""
    if isinstance(raw, str):
        parts: list[Any] = re.split(r"[\r\n,，;；]+", raw)
    elif isinstance(raw, list):
        parts = raw
    else:
        raise ValueError("请粘贴要导入的兑换码")
    entries: list[tuple[str, str]] = []
    seen: set[str] = set()
    duplicate_count = 0
    ordinal = 0
    for part in parts:
        if not isinstance(part, str):
            raise ValueError("兑换码列表包含无效内容")
        if not part.strip():
            continue
        ordinal += 1
        try:
            normalized = _normalize_code(part)
        except ValueError:
            raise ValueError(f"第 {ordinal} 个兑换码格式无效：应为 24 位十六进制兑换码") from None
        hashed = _code_hash(normalized)
        if hashed in seen:
            duplicate_count += 1
            continue
        seen.add(hashed)
        entries.append((normalized, hashed))
    if not entries:
        raise ValueError("请至少输入一个有效兑换码")
    if len(entries) > MAX_IMPORT_CODES:
        raise ValueError(f"单次最多导入 {MAX_IMPORT_CODES} 个兑换码")
    return entries, duplicate_count


def import_codes(fields: dict, actor: str) -> dict:
    """Restore saved plaintext codes as a batch without ever overwriting existing records.

    The operator supplies the lost metadata (type, benefit snapshot, uses and expiry).
    Only normalized SHA-256 digests and last four characters are persisted. Codes that
    already exist are skipped so usage, type and remaining uses cannot be reset by import.
    """
    kind = _code_kind(fields.get("kind"))
    entries, duplicate_count = _parse_import_codes(fields.get("codes"))
    now = db.now()
    with db.cursor() as cur:
        cur.execute("BEGIN IMMEDIATE")
        options = _code_options(cur, fields, kind, restore=True)
        existing: set[str] = set()
        hashes = [hashed for _, hashed in entries]
        for start in range(0, len(hashes), 400):
            chunk = hashes[start:start + 400]
            existing.update(row[0] for row in cur.execute(
                "SELECT code_hash FROM redemption_codes WHERE code_hash IN (" + ",".join("?" for _ in chunk) + ")",
                chunk))
        fresh = [(normalized, hashed) for normalized, hashed in entries if hashed not in existing]
        batch = secrets.token_hex(8) if fresh else ""
        expires = now + options["expire_days"] * 86400 if options["expire_days"] else None
        plan = options["plan"]
        for normalized, hashed in fresh:
            cur.execute("INSERT INTO redemption_codes(code_hash,code_hint,kind,points,plan_id,plan_json,batch,"
                        "expires_at,actor,created_at,max_uses,add_devices,add_parse_limit,parse_period) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (hashed, normalized[-4:], kind, options["points"], plan["id"] if plan else None,
                         json.dumps(plan, ensure_ascii=False) if plan else None, batch, expires, actor, now,
                         options["max_uses"], options["add_devices"], options["add_parse_limit"], options["parse_period"]))
    return {"kind": kind, "batch": batch, "imported": len(fresh),
            "skipped_existing": len(entries) - len(fresh), "skipped_duplicate": duplicate_count,
            "total": len(entries) + duplicate_count, "expires_at": expires, "max_uses": options["max_uses"]}


def redeem_in_transaction(cur, user: dict, hashed: str, *, purpose: str = "redeem") -> dict:
    """Shared by registration and redemption so benefits and usage commit together."""
    row = cur.execute("SELECT * FROM redemption_codes WHERE code_hash=?", (hashed,)).fetchone()
    if not row or row["status"] != 1:
        raise ValueError("兑换码无效或已停用")
    if row["used_count"] >= row["max_uses"]:
        raise ValueError("兑换码可用次数已用完")
    if row["expires_at"] and row["expires_at"] <= db.now():
        raise ValueError("兑换码已过期")
    if row["kind"] == "registration" and purpose != "registration":
        raise ValueError("此码仅用于注册，请在注册时填写")
    if cur.execute("SELECT 1 FROM redemption_uses WHERE code_id=? AND user_id=?", (row["id"], user["id"])).fetchone():
        raise ValueError("您已使用过此兑换码")
    key = "code:" + str(row["id"])
    if row["kind"] == "points":
        result = {"kind": "points", "ledger": _points(cur, user, row["points"], "redeem",
                  "兑换码充值 · 尾号 " + row["code_hint"], user["username"], key)}
    elif row["kind"] == "plan":
        result = {"kind": "plan", "subscription": _activate(cur, user, json.loads(row["plan_json"]),
                  "code", user["username"], key=key)}
    elif row["kind"] == "quota":
        user = _quota(cur, user["id"])
        add_devices = int(row["add_devices"] or 0)
        add_parse_limit = int(row["add_parse_limit"] or 0)
        raw_period = row["parse_period"]
        parse_period = raw_period if raw_period in ("daily", "weekly", "monthly") else "daily"
        parse_label = {"daily": "解析次数", "weekly": "周解析次数", "monthly": "月解析次数"}[parse_period]
        bonus_parse_col = f"bonus_{parse_period}_limit"
        base_devices = int(user["max_devices"] or 0)
        devices_unlimited = base_devices == 0
        current_bonus_devices = int(user.get("bonus_devices") or 0)
        current_devices = effective_max_devices(user)
        current_bucket_limit = ((int(user["parse_limit"] or 0) if user["quota_reset"] == parse_period else 0)
                                + int(user.get(bonus_parse_col) or 0))
        device_cap, parse_cap = settings_service.user_quota_limits(cur)
        blocked = []
        if add_devices and not devices_unlimited and current_devices >= device_cap:
            blocked.append(f"设备数已达上限（{device_cap} 台）")
        if add_parse_limit and current_bucket_limit >= parse_cap:
            blocked.append(f"{parse_label}已达上限（{parse_cap} 次）")
        if blocked:
            raise ValueError("账号" + "、".join(blocked) + "，不支持继续兑换此兑换码")
        if not add_devices and not add_parse_limit:
            raise ValueError("此兑换码未配置有效的设备或解析增量")

        applied_devices = min(add_devices, device_cap - current_devices) if add_devices and not devices_unlimited else 0
        applied_parse_limit = min(add_parse_limit, parse_cap - current_bucket_limit) if add_parse_limit else 0
        if not applied_devices and not applied_parse_limit:
            raise ValueError("当前账号设备数已不限，无需使用此兑换码")
        new_bonus_devices = current_bonus_devices + applied_devices
        new_bonus_parse = int(user.get(bonus_parse_col) or 0) + applied_parse_limit
        warnings = []
        if add_devices and not devices_unlimited and applied_devices < add_devices:
            warnings.append(f"设备数最高只能提升到上限 {device_cap} 台，本次实际增加 {applied_devices} 台")
        if add_parse_limit and applied_parse_limit < add_parse_limit:
            warnings.append(f"{parse_label}最高只能提升到上限 {parse_cap} 次，本次实际增加 {applied_parse_limit} 次")
        cur.execute(f"UPDATE app_users SET bonus_devices=?,{bonus_parse_col}=?,updated_at=? WHERE id=?",
                    (new_bonus_devices, new_bonus_parse, db.now(), user["id"]))
        user["bonus_devices"] = new_bonus_devices
        user[bonus_parse_col] = new_bonus_parse
        status = _public_quota(user)
        result = {"kind": "quota", "parse_period": parse_period,
                  "quota": {"max_devices": effective_max_devices(user), "parse_limit": status["limit"],
                            "parse_used": status["used"], "remaining": status["remaining"],
                            "parse_period": parse_period, "parse_buckets": status["buckets"],
                            "unlimited": effective_max_devices(user) == 0},
                  "requested": {"add_devices": add_devices, "add_parse_limit": add_parse_limit},
                  "applied": {"add_devices": applied_devices, "add_parse_limit": applied_parse_limit},
                  "limits": {"max_devices": device_cap, "parse_limit": parse_cap},
                  "capped": {"devices": bool(add_devices and not devices_unlimited and applied_devices < add_devices),
                             "parse_limit": bool(add_parse_limit and applied_parse_limit < add_parse_limit)},
                  "warnings": warnings}
    else:
        result = {"kind": "registration"}
    cur.execute("INSERT INTO redemption_uses(code_id,user_id,username,purpose,created_at) VALUES(?,?,?,?,?)",
                (row["id"], user["id"], user["username"], purpose, db.now()))
    cur.execute("UPDATE redemption_codes SET used_count=used_count+1,redeemed_by=?,redeemed_username=?,redeemed_at=? WHERE id=?",
                (user["id"], user["username"], db.now(), row["id"]))
    return result


def redeem(user_id: int, code: Any) -> dict:
    hashed = code_hash(code)
    with db.cursor() as cur:
        cur.execute("BEGIN IMMEDIATE")
        user = _user(cur, user_id)
        return redeem_in_transaction(cur, user, hashed)


def list_codes(page: int = 1, size: int = 20, batch: str = "") -> dict:
    page, size = max(1, page), max(1, min(size, 100))
    where, args = (" WHERE batch=?", [batch]) if batch else ("", [])
    total = db.row("SELECT COUNT(*) c FROM redemption_codes" + where, args)["c"]
    items = db.rows("SELECT id,code_hint,kind,points,plan_json,add_devices,add_parse_limit,parse_period,batch,status,expires_at,"
                    "redeemed_username,redeemed_at,actor,created_at,max_uses,used_count FROM redemption_codes" +
                    where + " ORDER BY id DESC LIMIT ? OFFSET ?",
                    args + [size, (page-1)*size])
    for row in items:
        row["plan"] = json.loads(row.pop("plan_json") or "null")
        row["remaining_uses"] = max(0, row["max_uses"] - row["used_count"])
        row["state"] = ("redeemed" if not row["remaining_uses"] else "disabled" if not row["status"]
                        else "expired" if row["expires_at"] and row["expires_at"] <= db.now()
                        else "partial" if row["used_count"] else "unused")
    return {"total": total, "items": items, "page": page, "size": size}


def set_code_status(code_id: int, status: Any) -> None:
    status = integer(status, "状态", 0, 1)
    with db.cursor() as cur:
        cur.execute("BEGIN IMMEDIATE")
        row = cur.execute("SELECT * FROM redemption_codes WHERE id=?", (code_id,)).fetchone()
        if not row:
            raise ValueError("兑换码不存在")
        if row["used_count"] >= row["max_uses"]:
            raise ValueError("次数已用完的码不能更改状态")
        cur.execute("UPDATE redemption_codes SET status=? WHERE id=?", (status, code_id))
