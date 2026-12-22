"""Optional Redis parse cache. Keys live under tvk:parse-cache:v1: only."""
from __future__ import annotations
import hashlib
import json
import logging
import os
from . import db

PREFIX = "tvk:parse-cache:v1:"
_client = None
_url = None
_last_error = ""

def configured_url():
    env = os.getenv("TVK_REDIS_URL", "").strip()
    if env: return env
    row = db.row("SELECT value FROM service_settings WHERE key='redis_url'")
    return row["value"] if row else ""

def client():
    global _client, _url
    url = configured_url()
    if not url: return None
    if url != _url or _client is None:
        import redis
        if _client is not None: _client.close()
        _client = redis.Redis.from_url(url, decode_responses=True, socket_timeout=1, socket_connect_timeout=1, health_check_interval=30)
        _url = url
    return _client

def _key(scope, vid, defn):
    return PREFIX + hashlib.sha256(json.dumps([scope, vid, defn or ""], separators=(",", ":")).encode()).hexdigest()

def mark_error(exc):
    global _last_error
    _last_error = type(exc).__name__
    logging.getLogger(__name__).warning("Redis cache unavailable: %s", _last_error)

def get(scope, vid, defn):
    conn = client(); key = _key(scope, vid, defn)
    row = conn.hgetall(key)
    if not row or int(row["expires_at"]) <= db.now(): return None
    row["hit_count"] = conn.hincrby(key, "hit_count", 1)
    conn.hset(key, "last_hit_at", db.now())
    # Never resurrect a key that expired between HGETALL and HINCRBY.
    conn.expireat(key, int(row["expires_at"]))
    result = json.loads(row.pop("result_json"))
    return {"data": result, "row": _typed(row)}

def _typed(row):
    for k in ("created_at", "expires_at", "hit_count", "last_hit_at", "account_id"):
        if k in row: row[k] = int(row[k]) if row[k] not in (None, "") else None
    return row

def put(scope, vid, result, seconds, **meta):
    now = db.now()
    row = {"scope": scope, "vid": vid, **meta, "result_json": json.dumps(result, ensure_ascii=False, separators=(",", ":")), "created_at": now, "expires_at": now+seconds, "hit_count": 0, "last_hit_at": ""}
    row = {k: "" if v is None else v for k, v in row.items()}
    conn = client(); key = _key(scope, vid, meta.get("defn", ""))
    with conn.pipeline(transaction=True) as pipe:
        pipe.hset(key, mapping=row)
        pipe.expireat(key, now+seconds)
        pipe.execute()
    return True

def metadata():
    conn = client()
    fields = ["scope", "vid", "cid", "title", "defn", "source", "account_id", "created_at", "expires_at", "hit_count", "last_hit_at"]
    for key in conn.scan_iter(match=PREFIX+"*", count=100):
        values = conn.hmget(key, fields)
        if not values[0]: continue
        row = _typed(dict(zip(fields, values)))
        if (row.get("expires_at") or 0) > db.now(): yield key, row

def delete(scope, vid, defn):
    conn = client()
    if scope and defn:
        conn.delete(_key(scope, vid, defn))
    else:
        for key, row in metadata():
            if row["vid"] == vid and (not scope or row["scope"] == scope) and (not defn or row["defn"] == defn): conn.delete(key)
    return True

def purge(scope, expired_only):
    if expired_only: return 0  # Redis expires each key itself.
    conn = client(); count = 0
    for key, row in metadata():
        if not scope or row["scope"] == scope: count += conn.delete(key)
    return count

