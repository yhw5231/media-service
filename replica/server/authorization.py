"""Atomic quota and one-time device pairing, persisted in SQLite."""
from __future__ import annotations
import hashlib
import secrets
from datetime import datetime, timezone, timedelta
from typing import Any
from . import db

TZ = timezone(timedelta(hours=8))

def _period(reset: str, now_ts: int | None = None) -> str:
    dt = datetime.fromtimestamp(db.now() if now_ts is None else now_ts, TZ)
    if reset == "weekly":
        year, week, _ = dt.isocalendar()
        return f"{year}-W{week:02d}"
    return dt.strftime("%Y-%m" if reset == "monthly" else "%Y-%m-%d")

def _quota(cur, user_id):
    row = cur.execute("SELECT * FROM app_users WHERE id=?", (user_id,)).fetchone()
    if not row: raise ValueError("用户不存在")
    user = dict(row)
    current = _period(user["quota_reset"])
    if user["quota_period"] != current:
        cur.execute("UPDATE app_users SET parse_used=0,quota_period=? WHERE id=?", (current, user_id))
        user.update(parse_used=0, quota_period=current)
    return user

def _public_quota(user):
    dt = datetime.fromtimestamp(db.now(), TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    reset = user["quota_reset"]
    if reset == "weekly": next_dt = dt + timedelta(days=7-dt.weekday())
    elif reset == "monthly": next_dt = dt.replace(year=dt.year+1, month=1, day=1) if dt.month == 12 else dt.replace(month=dt.month+1, day=1)
    else: next_dt = dt + timedelta(days=1)
    limit, used = user["parse_limit"], user["parse_used"]
    return {"limit": limit, "used": used, "remaining": max(0, limit-used), "reset": reset, "period": user["quota_period"], "next_reset_at": int(next_dt.timestamp()), "timezone": "Asia/Shanghai"}

def quota_status(user):
    with db.cursor() as cur:
        cur.execute("BEGIN IMMEDIATE")
        return _public_quota(_quota(cur, user["id"]))

def consume_quota(user, amount=1):
    if amount < 0: raise ValueError("amount must be nonnegative")
    with db.cursor() as cur:
        cur.execute("BEGIN IMMEDIATE")
        fresh = _quota(cur, user["id"])
        active = fresh["status"] == 1 and (not fresh["expire_at"] or fresh["expire_at"] > db.now())
        ok = active and fresh["parse_used"] + amount <= fresh["parse_limit"]
        if ok and amount:
            cur.execute("UPDATE app_users SET parse_used=parse_used+?,request_count=request_count+? WHERE id=?", (amount, amount, user["id"]))
            fresh["parse_used"] += amount
        return ok, _public_quota(fresh)

def create_match(device_id, secret=""):
    device_id = (device_id or "").strip()[:200] or "pending_" + secrets.token_hex(16)
    now = db.now()
    token = secrets.token_urlsafe(32)
    with db.cursor() as cur:
        cur.execute("BEGIN IMMEDIATE")
        cur.execute("DELETE FROM device_matches WHERE expires_at<=?", (now,))
        if secret:
            existing = cur.execute("SELECT * FROM device_matches WHERE device_id=? AND secret_hash=? AND bound_at IS NULL", (device_id, hashlib.sha256(secret.encode()).hexdigest())).fetchone()
            if existing:
                return {"code": existing["code"], "device_id": device_id, "poll_token": secret, "expires_at": existing["expires_at"], "expires_in": existing["expires_at"]-now}
        # A new poll credential invalidates the previous challenge for this device.
        cur.execute("DELETE FROM device_matches WHERE device_id=? AND bound_at IS NULL", (device_id,))
        while True:
            code = "".join(secrets.choice("23456789ABCDEFGHJKLMNPQRSTUVWXYZ") for _ in range(8))
            if not cur.execute("SELECT 1 FROM device_matches WHERE code=?", (code,)).fetchone(): break
        cur.execute("INSERT INTO device_matches(code,device_id,secret_hash,created_at,expires_at) VALUES(?,?,?,?,?)", (code, device_id, hashlib.sha256(token.encode()).hexdigest(), now, now+1800))
    return {"code": code, "device_id": device_id, "poll_token": token, "expires_at": now+1800, "expires_in": 1800}

def bind_match(user, code, secret="", **kwargs):
    now = db.now()
    with db.cursor() as cur:
        cur.execute("BEGIN IMMEDIATE")
        fresh = _quota(cur, user["id"])
        if fresh["status"] != 1 or (fresh["expire_at"] and fresh["expire_at"] <= now): return None, "用户已停用或到期"
        if fresh["parse_used"] >= fresh["parse_limit"]: return None, "解析配额不足，请联系管理员"
        match = cur.execute("SELECT * FROM device_matches WHERE code=? AND expires_at>? AND bound_at IS NULL", (code.upper(), now)).fetchone()
        if not match: return None, "匹配码无效、已使用或已过期，请重新获取"
        owner = cur.execute("SELECT * FROM app_devices WHERE device_id=? AND status=1 AND user_id<>?", (match["device_id"], user["id"])).fetchone()
        if owner: return None, "设备已绑定其他用户，请先解绑"
        device = cur.execute("SELECT * FROM app_devices WHERE user_id=? AND device_id=?", (user["id"], match["device_id"])).fetchone()
        count = cur.execute("SELECT COUNT(*) FROM app_devices WHERE user_id=? AND status=1", (user["id"],)).fetchone()[0]
        if (not device or device["status"] != 1) and fresh["max_devices"] > 0 and count >= fresh["max_devices"]: return None, "设备授权数量已达上限"
        cur.execute("INSERT INTO app_devices(user_id,device_id,name,model,platform,status,first_seen,last_seen,last_ip) VALUES(?,?,?,?,?,1,?,?,?) ON CONFLICT(user_id,device_id) DO UPDATE SET status=1,last_seen=excluded.last_seen,last_ip=excluded.last_ip", (user["id"], match["device_id"], kwargs.get("name") or "匹配码设备", kwargs.get("model") or "", kwargs.get("platform") or "", now, now, kwargs.get("ip") or ""))
        cur.execute("UPDATE device_matches SET user_id=?,bound_at=? WHERE code=?", (user["id"], now, code.upper()))
        dev = dict(cur.execute("SELECT * FROM app_devices WHERE user_id=? AND device_id=?", (user["id"], match["device_id"])).fetchone())
    return dev, "bound"

def poll_match(code, poll_token):
    from . import appusers
    match = db.row("SELECT * FROM device_matches WHERE code=? AND expires_at>?", (code.upper(), db.now()))
    if not match or not secrets.compare_digest(match["secret_hash"], hashlib.sha256(poll_token.encode()).hexdigest()): return None
    if not match["bound_at"]: return {"state": "pending", "expires_at": match["expires_at"]}
    user = appusers.get(match["user_id"])
    if not user or appusers.user_state(user) != "active" or not appusers.is_device_authorized(user["id"], match["device_id"]): return None
    # Single token claim; parallel polls cannot issue extra sessions.
    with db.cursor() as cur:
        cur.execute("BEGIN IMMEDIATE")
        cur.execute("DELETE FROM device_matches WHERE code=? AND secret_hash=?", (code.upper(), match["secret_hash"]))
        if cur.rowcount != 1: return None
    return {"state": "bound", "device_id": match["device_id"], **appusers.issue_session(user["id"], device_id=match["device_id"])}

