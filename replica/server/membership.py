"""站内积分与订阅：余额、流水、权益、兑换必须在同一 SQLite 事务内提交。"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
from typing import Any

from . import db
from .authorization import _period

PLAN_FIELDS = {"name", "description", "price_points", "duration_days",
               "max_devices", "parse_limit", "quota_reset", "status"}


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


def _plan(cur, plan_id: Any) -> dict:
    plan_id = integer(plan_id, "套餐 ID", 1)
    row = cur.execute("SELECT * FROM subscription_plans WHERE id=? AND status=1", (plan_id,)).fetchone()
    if not row:
        raise ValueError("套餐不存在或已下架")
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


def create_codes(fields: dict, actor: str) -> dict:
    kind = fields.get("kind")
    if kind not in ("points", "plan", "registration"):
        raise ValueError("兑换码类型须为 points / plan / registration")
    count = integer(fields.get("count", 1), "生成数量", 1, 100)
    max_uses = integer(fields.get("max_uses", 1), "每码可用次数", 1, 1000000)
    days = integer(fields.get("expire_days", 0), "兑换码有效天数", 0, 36500)
    points = integer(fields.get("points"), "充值积分", 1) if kind == "points" else 0
    batch = secrets.token_hex(8)
    now = db.now()
    expires = now + days * 86400 if days else None
    codes = []
    with db.cursor() as cur:
        cur.execute("BEGIN IMMEDIATE")
        plan = _plan(cur, fields.get("plan_id")) if kind == "plan" else None
        for _ in range(count):
            raw = secrets.token_hex(12).upper()
            cur.execute("INSERT INTO redemption_codes(code_hash,code_hint,kind,points,plan_id,plan_json,batch,"
                        "expires_at,actor,created_at,max_uses) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                        (_code_hash(raw), raw[-4:], kind, points, plan["id"] if plan else None,
                         json.dumps(plan, ensure_ascii=False) if plan else None, batch, expires, actor, now, max_uses))
            codes.append("-".join(raw[i:i+6] for i in range(0, 24, 6)))
    return {"batch": batch, "codes": codes, "expires_at": expires, "max_uses": max_uses}


def code_hash(code: Any) -> str:
    if not isinstance(code, str) or len(code) > 80:
        raise ValueError("请输入有效兑换码")
    code = re.sub(r"[-\s]", "", code).upper()
    if not re.fullmatch(r"[0-9A-F]{24}", code):
        raise ValueError("兑换码无效")
    return _code_hash(code)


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
    items = db.rows("SELECT id,code_hint,kind,points,plan_json,batch,status,expires_at,redeemed_username,redeemed_at,"
                    "actor,created_at,max_uses,used_count FROM redemption_codes" + where + " ORDER BY id DESC LIMIT ? OFFSET ?",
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
