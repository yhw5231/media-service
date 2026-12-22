"""解析结果缓存（SQLite）。

为什么需要：
    `getvinfo` 下发的直链由 `fvkey`（vkey）鉴权，vkey 有有效期（默认 6h）。
    同一个视频在有效期内被反复解析，既浪费上游账号
    配额，也容易触发风控。这里把「一次解析/取流的结果」按视频落库，后续优先读缓存。

缓存粒度：
    scope + vid + defn。scope 区分三种调用来源（parse / gateway / free），defn 是
    实际下发的清晰度（不同清晰度的直链/vkey 不同，不能混用）。读写都核对实际档位，
    历史降档结果不能按请求档位命中。同一 scope+vid+defn
    只有一行；用户说的「每个视频一个地址」在这里落成「每个视频每个清晰度一份结果」，
    请求同一清晰度直接命中，不再重复解析。

过期策略：
    expires_at = min(now + PARSE_CACHE_TTL, now + 链接有效期 - 安全余量)
    默认 PARSE_CACHE_TTL=4h（按需求），真实 vkey 的 `vi.ct` 实测约 21600s（6h），
    所以实际缓存就是 4 小时（4h 上限小于 6h 链接有效期）。
    如链接有效期变短，会自动跟着缩短；设置 TVK_PARSE_CACHE_RESPECT_LINK_TTL=0 可忽略链接兜底。
"""
from __future__ import annotations

import json
from typing import Any

from . import db, redis_cache
from .config import (
    PARSE_CACHE_ENABLED,
    PARSE_CACHE_RESPECT_LINK_TTL,
    PARSE_CACHE_SAFETY,
    PARSE_CACHE_TTL,
    STREAM_URL_TTL,
)

SCOPES = ("parse", "gateway", "free")
SCOPE_LABELS = {
    "parse": "解析接口",
    "gateway": "网关取流",
    "free": "免费直连",
}


def _row_to_meta(row: dict) -> dict[str, Any]:
    t = db.now()
    return {
        "scope": row["scope"],
        "scope_label": SCOPE_LABELS.get(row["scope"], row["scope"]),
        "vid": row["vid"],
        "cid": row.get("cid") or "",
        "title": row.get("title") or "",
        "defn": row.get("defn") or "",
        "source": row.get("source") or "",
        "account_id": row.get("account_id"),
        "created_at": row.get("created_at"),
        "expires_at": row.get("expires_at"),
        "expires_in": max(0, int(row.get("expires_at") or 0) - t),
        "age": max(0, t - int(row.get("created_at") or t)),
        "hit_count": int(row.get("hit_count") or 0),
        "last_hit_at": row.get("last_hit_at"),
    }


def _expire_ttl(link_expire_in: int | None = None) -> int:
    """计算真实缓存时长（秒）。"""
    ttl = max(0, PARSE_CACHE_TTL)
    if PARSE_CACHE_RESPECT_LINK_TTL:
        link_ttl = int(link_expire_in if link_expire_in is not None else STREAM_URL_TTL)
        ttl = min(ttl, max(0, link_ttl - max(0, PARSE_CACHE_SAFETY)))
    return ttl


def _matches_defn(data: Any, defn: str) -> bool:
    """拒绝把低档结果当作高档缓存；served_defn 优先于旧版的请求值回显。"""
    if not defn or not isinstance(data, dict):
        return True
    actual = data.get("served_defn") or data.get("defn")
    return not actual or actual == defn


def get(scope: str, vid: str, defn: str = "") -> dict[str, Any] | None:
    """读缓存。命中时返回 {"data": ..., "meta": {...}}，并累计命中次数。"""
    if not PARSE_CACHE_ENABLED or not vid or scope not in SCOPES:
        return None
    if redis_cache.configured_url():
        try:
            hit = redis_cache.get(scope, vid, defn)
            if hit and not _matches_defn(hit["data"], defn):
                redis_cache.delete(scope, vid, defn)
                return None
            return {"data": hit["data"], "meta": _row_to_meta(hit["row"])} if hit else None
        except Exception as exc:
            redis_cache.mark_error(exc)
            return None
    row = db.row(
        "SELECT * FROM parse_cache WHERE scope=? AND vid=? AND defn=?",
        (scope, vid, (defn or "")),
    )
    if not row:
        return None
    t = db.now()
    if int(row.get("expires_at") or 0) <= t:
        db.execute("DELETE FROM parse_cache WHERE id=?", (row["id"],))
        return None
    try:
        data = json.loads(row["result_json"])
    except Exception:
        db.execute("DELETE FROM parse_cache WHERE id=?", (row["id"],))
        return None
    if not _matches_defn(data, defn):
        db.execute("DELETE FROM parse_cache WHERE id=?", (row["id"],))
        return None
    db.execute(
        "UPDATE parse_cache SET hit_count=hit_count+1, last_hit_at=? WHERE id=?",
        (t, row["id"]),
    )
    row["hit_count"] = int(row.get("hit_count") or 0) + 1
    row["last_hit_at"] = t
    return {"data": data, "meta": _row_to_meta(row)}


def put(
    scope: str,
    vid: str,
    result: Any,
    *,
    cid: str = "",
    title: str = "",
    defn: str = "",
    source: str = "",
    account_id: int | None = None,
    link_expire_in: int | None = None,
    ttl: int | None = None,
) -> bool:
    """写缓存（同 scope+vid+defn 覆盖）。返回是否真的写入。"""
    if not PARSE_CACHE_ENABLED or not vid or scope not in SCOPES:
        return False
    if not _matches_defn(result, defn):
        return False
    seconds = _expire_ttl(link_expire_in) if ttl is None else max(0, int(ttl))
    if seconds <= 0:
        return False
    if redis_cache.configured_url():
        try:
            return redis_cache.put(scope, vid, result, seconds, cid=cid, title=title, defn=defn or "", source=source, account_id=account_id)
        except Exception as exc:
            redis_cache.mark_error(exc)
            return False
    try:
        payload = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
    except Exception:
        return False
    t = db.now()
    key_defn = defn or ""
    try:
        db.execute(
            "INSERT INTO parse_cache(scope,vid,defn,cid,title,source,account_id,result_json,"
            "created_at,expires_at,hit_count,last_hit_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,0,NULL)"
            " ON CONFLICT(scope,vid,defn) DO UPDATE SET"
            " cid=excluded.cid,title=excluded.title,source=excluded.source,"
            " account_id=excluded.account_id,result_json=excluded.result_json,"
            " created_at=excluded.created_at,expires_at=excluded.expires_at",
            (scope, vid, key_defn, cid, title, source, account_id, payload, t, t + seconds),
        )
        return True
    except Exception:
        return False


def delete(scope: str, vid: str, defn: str = "") -> bool:
    if redis_cache.configured_url():
        return redis_cache.delete(scope, vid, defn)
    if scope and defn:
        db.execute(
            "DELETE FROM parse_cache WHERE scope=? AND vid=? AND defn=?",
            (scope, vid, defn),
        )
    elif scope:
        db.execute("DELETE FROM parse_cache WHERE scope=? AND vid=?", (scope, vid))
    elif defn:
        db.execute("DELETE FROM parse_cache WHERE vid=? AND defn=?", (vid, defn))
    else:
        db.execute("DELETE FROM parse_cache WHERE vid=?", (vid,))
    return True


def purge(scope: str = "", expired_only: bool = True) -> int:
    """清理缓存，返回删除行数。"""
    if scope and scope not in SCOPES:
        return 0
    if redis_cache.configured_url():
        return redis_cache.purge(scope, expired_only)
    before = int(db.row("SELECT COUNT(*) c FROM parse_cache")["c"] or 0)
    if expired_only:
        if scope:
            db.execute("DELETE FROM parse_cache WHERE scope=? AND expires_at<=?", (scope, db.now()))
        else:
            db.execute("DELETE FROM parse_cache WHERE expires_at<=?", (db.now(),))
    else:
        if scope:
            db.execute("DELETE FROM parse_cache WHERE scope=?", (scope,))
        else:
            db.execute("DELETE FROM parse_cache")
    after = int(db.row("SELECT COUNT(*) c FROM parse_cache")["c"] or 0)
    return max(0, before - after)


def stats() -> dict[str, Any]:
    t = db.now()
    backend = "redis" if redis_cache.configured_url() else "sqlite"
    error = ""
    if backend == "redis":
        try:
            rows = [r for _, r in redis_cache.metadata()]
        except Exception as exc:
            error = type(exc).__name__
            rows = []
    else:
        rows = db.rows("SELECT scope, expires_at, hit_count FROM parse_cache")
    active = [r for r in rows if int(r["expires_at"] or 0) > t]
    expired = len(rows) - len(active)
    by_scope = []
    for scope in SCOPES:
        sub = [r for r in rows if r["scope"] == scope]
        by_scope.append({
            "scope": scope,
            "label": SCOPE_LABELS.get(scope, scope),
            "total": len(sub),
            "active": sum(1 for r in sub if int(r["expires_at"] or 0) > t),
            "hits": sum(int(r["hit_count"] or 0) for r in sub),
        })
    return {
        "backend": backend,
        "error": error,
        "enabled": PARSE_CACHE_ENABLED,
        "ttl": PARSE_CACHE_TTL,
        "ttl_label": _human(PARSE_CACHE_TTL),
        "actual_ttl_hint": (
            f"上限 {_human(PARSE_CACHE_TTL)}；链接有效期 {_human(STREAM_URL_TTL)}，"
            f"缓存取两者较小值（当前约 {_human(min(PARSE_CACHE_TTL, STREAM_URL_TTL))}）"
            if PARSE_CACHE_RESPECT_LINK_TTL else f"固定 {_human(PARSE_CACHE_TTL)}"
        ),
        "respect_link_ttl": PARSE_CACHE_RESPECT_LINK_TTL,
        "link_ttl": STREAM_URL_TTL,
        "total": len(rows),
        "active": len(active),
        "expired": expired,
        "hits": sum(int(r["hit_count"] or 0) for r in rows),
        "by_scope": by_scope,
    }


def list_cache(scope: str = "", page: int = 1, size: int = 20) -> dict[str, Any]:
    page = max(1, int(page))
    size = max(1, min(int(size), 100))
    if redis_cache.configured_url():
        data = sorted([r for _, r in redis_cache.metadata() if not scope or r["scope"] == scope], key=lambda r: r["created_at"], reverse=True)
        return {"total": len(data), "page": page, "size": size, "items": [_row_to_meta(r) for r in data[(page-1)*size:page*size]]}
    where, args = "", []
    if scope and scope in SCOPES:
        where = " WHERE scope=?"
        args.append(scope)
    total = int(db.row(f"SELECT COUNT(*) c FROM parse_cache{where}", args)["c"] or 0)
    rows = db.rows(
        f"SELECT scope,vid,cid,title,defn,source,account_id,created_at,expires_at,"
        f"hit_count,last_hit_at FROM parse_cache{where} ORDER BY created_at DESC LIMIT ? OFFSET ?",
        args + [size, (page - 1) * size],
    )
    return {
        "total": total,
        "page": page,
        "size": size,
        "items": [_row_to_meta(r) for r in rows],
    }


def _human(sec: int) -> str:
    sec = max(0, int(sec or 0))
    if sec % 3600 == 0:
        return f"{sec // 3600}小时"
    if sec >= 60:
        return f"{sec / 60:.0f}分钟"
    return f"{sec}秒"
