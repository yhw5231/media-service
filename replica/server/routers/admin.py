"""管理后台接口。

后台是"复刻 4 类接口"的管理面：账号、令牌、保活状态、解析任务、播放记录、
接口清单与在线调试。
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import re
import time
from typing import Any

from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse

from .. import cache, catalog, db, parse_records as record_store, security, settings_service
from ..code_version import code_version_info
from ..config import (
    ACCESS_TOKEN_TTL,
    APP_DEFAULT_MAX_DEVICES,
    CKEY_VERSION,
    JWT_SECRET,
    PLATFORM_ANDROID,
    REFRESH_TOKEN_TTL,
    SDTFROM_ANDROID,
)
from ..proto import DEV_INFO, LOGIN_REQUEST, LOGIN_RESPONSE, LOGIN_TOKEN, REFRESH_REQUEST, SIGN_INFO

router = APIRouter()

ADMIN_TOKEN_TTL = 8 * 3600


# ---------------------------------------------------------------------------
# 管理员会话
# ---------------------------------------------------------------------------
def _sign_admin(username: str, expire: int) -> str:
    raw = f"{username}|{expire}"
    sig = hmac.new(JWT_SECRET.encode(), raw.encode(), hashlib.sha256).hexdigest()[:32]
    return base64.urlsafe_b64encode(f"{raw}|{sig}".encode()).decode().rstrip("=")


def _check_admin(token: str) -> str | None:
    if not token:
        return None
    try:
        raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)).decode()
        username, expire, sig = raw.rsplit("|", 2)
        if int(expire) < int(time.time()):
            return None
        if not hmac.compare_digest(sig, hmac.new(JWT_SECRET.encode(), f"{username}|{expire}".encode(), hashlib.sha256).hexdigest()[:32]):
            return None
        return username
    except Exception:
        return None


async def require_admin(authorization: str | None) -> str | JSONResponse:
    token = (authorization or "").split(" ", 1)[-1].strip()
    user = _check_admin(token)
    if not user:
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    return user


def _deny_admin(checked: str | JSONResponse) -> JSONResponse | None:
    """`require_admin` 的返回值 → 统一的 401 响应（或 None 表示放行）。"""
    if isinstance(checked, JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    return None


@router.post("/admin/api/login")
async def admin_login(request: Request):
    body = await request.json()
    username = str(body.get("username") or "")
    password = str(body.get("password") or "")
    row = db.row("SELECT * FROM admins WHERE username=?", (username,))
    if not row or not security.verify_password(password, row["password"], row["salt"]):
        return JSONResponse({"code": 401, "msg": "用户名或密码错误"}, status_code=401)
    expire = int(time.time()) + ADMIN_TOKEN_TTL
    db.execute("UPDATE admins SET last_login=? WHERE id=?", (db.now(), row["id"]))
    return {
        "code": 0,
        "msg": "ok",
        "token": _sign_admin(username, expire),
        "expire_at": expire,
        "username": username,
    }


# ---------------------------------------------------------------------------
# 系统账号（后台管理员）：只来自 admins 表，不与他处共享
# ---------------------------------------------------------------------------
ADMIN_USERNAME_RE = re.compile(r"^[A-Za-z0-9_.\-]{3,32}$")


def _admin_public(row: dict) -> dict[str, Any]:
    """后台账号的安全视图（永不含 password / salt）。"""
    out = {k: row.get(k) for k in ("id", "username", "created_at", "last_login", "remark")}
    out["role"] = "管理员"
    out["remark"] = out.get("remark") or ""
    return out


def _admins_total() -> int:
    return int(db.row("SELECT COUNT(*) c FROM admins")["c"] or 0)


def _password_problem(password: str) -> str:
    """按「系统设置 → 后台账号策略」里的最小长度校验口令。"""
    from .. import settings_service

    minimum = settings_service.admin_min_password()
    if len(password or "") < minimum:
        return f"密码至少 {minimum} 位"
    return ""


@router.get("/admin/api/admin-users")
async def list_admin_users(authorization: str | None = Header(default=None)):
    """后台系统账号列表（只读展示 + 操作入口，不含口令）。"""
    denied = _deny_admin(await require_admin(authorization))
    if denied:
        return denied
    items = db.rows("SELECT * FROM admins ORDER BY id")
    from .. import settings_service

    return {"code": 0, "msg": "ok", "total": len(items),
            "items": [_admin_public(r) for r in items],
            "stats": {"total": len(items),
                      "logged_in": sum(1 for r in items if r.get("last_login")),
                      "min_password": settings_service.admin_min_password(),
                      "allow_delete_last": settings_service.admin_allow_delete_last()}}


@router.post("/admin/api/admin-users")
async def create_admin_user(request: Request, authorization: str | None = Header(default=None)):
    denied = _deny_admin(await require_admin(authorization))
    if denied:
        return denied
    body = await request.json()
    username = str(body.get("username") or "").strip()
    password = str(body.get("password") or "")
    if not ADMIN_USERNAME_RE.match(username):
        return JSONResponse({"code": 40002, "msg": "用户名需 3-32 位字母、数字、下划线、点或短横线"},
                            status_code=400)
    problem = _password_problem(password)
    if problem:
        return JSONResponse({"code": 40003, "msg": problem}, status_code=400)
    if db.row("SELECT id FROM admins WHERE username=?", (username,)):
        return JSONResponse({"code": 40004, "msg": "该用户名已存在"}, status_code=400)
    hashed, salt = security.hash_password(password)
    uid = db.execute(
        "INSERT INTO admins(username,password,salt,created_at,remark) VALUES(?,?,?,?,?)",
        (username, hashed, salt, db.now(), str(body.get("remark") or "")[:200]),
    )
    return {"code": 0, "msg": "已创建后台账号", "user": _admin_public(db.row("SELECT * FROM admins WHERE id=?", (uid,)))}


@router.patch("/admin/api/admin-users/{admin_id}")
async def update_admin_user(admin_id: int, request: Request,
                            authorization: str | None = Header(default=None)):
    denied = _deny_admin(await require_admin(authorization))
    if denied:
        return denied
    row = db.row("SELECT * FROM admins WHERE id=?", (admin_id,))
    if not row:
        return JSONResponse({"code": 40401, "msg": "后台账号不存在"}, status_code=404)
    body = await request.json()
    sets, args = [], []
    if "remark" in body:
        sets.append("remark=?")
        args.append(str(body.get("remark") or "")[:200])
    if sets:
        args.append(admin_id)
        db.execute(f"UPDATE admins SET {', '.join(sets)} WHERE id=?", args)
    return {"code": 0, "msg": "已更新",
            "user": _admin_public(db.row("SELECT * FROM admins WHERE id=?", (admin_id,)))}


@router.post("/admin/api/admin-users/{admin_id}/password")
async def reset_admin_password(admin_id: int, request: Request,
                               authorization: str | None = Header(default=None)):
    denied = _deny_admin(await require_admin(authorization))
    if denied:
        return denied
    if not db.row("SELECT id FROM admins WHERE id=?", (admin_id,)):
        return JSONResponse({"code": 40401, "msg": "后台账号不存在"}, status_code=404)
    body = await request.json()
    password = str(body.get("password") or "")
    problem = _password_problem(password)
    if problem:
        return JSONResponse({"code": 40003, "msg": problem}, status_code=400)
    hashed, salt = security.hash_password(password)
    db.execute("UPDATE admins SET password=?, salt=? WHERE id=?", (hashed, salt, admin_id))
    return {"code": 0, "msg": "密码已重置"}


@router.delete("/admin/api/admin-users/{admin_id}")
async def delete_admin_user(admin_id: int, authorization: str | None = Header(default=None)):
    denied = _deny_admin(await require_admin(authorization))
    if denied:
        return denied
    row = db.row("SELECT * FROM admins WHERE id=?", (admin_id,))
    if not row:
        return JSONResponse({"code": 40401, "msg": "后台账号不存在"}, status_code=404)
    from .. import settings_service

    if _admins_total() <= 1 and not settings_service.admin_allow_delete_last():
        return JSONResponse({"code": 40005,
                             "msg": "至少需要保留一个后台账号，不能删除最后一个（可在「系统设置」里放开该限制）"},
                            status_code=400)
    db.execute("DELETE FROM admins WHERE id=?", (admin_id,))
    return {"code": 0, "msg": "已删除后台账号"}


# ---------------------------------------------------------------------------
# 概览
# ---------------------------------------------------------------------------
@router.get("/admin/api/overview")
async def overview(authorization: str | None = Header(default=None)):
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)

    # 概览的解析计数与最近解析和「解析记录」页保持同一保留期口径。
    record_store.purge_expired()
    t = db.now()
    stat = {
        "users": db.row("SELECT COUNT(*) c FROM users")["c"],
        "vip_users": db.row("SELECT COUNT(*) c FROM users WHERE is_vip=1")["c"],
        "devices": db.row("SELECT COUNT(*) c FROM devices")["c"],
        "tokens_active": db.row("SELECT COUNT(*) c FROM tokens WHERE revoked=0 AND expire_at>?", (t,))["c"],
        "tokens_total": db.row("SELECT COUNT(*) c FROM tokens")["c"],
        "tokens_need_refresh": db.row(
            "SELECT COUNT(*) c FROM tokens WHERE revoked=0 AND expire_at<=?", (t,)
        )["c"],
        "parse_total": db.row("SELECT COUNT(*) c FROM parse_records")["c"],
        "parse_today": db.row("SELECT COUNT(*) c FROM parse_records WHERE created_at>=?", (t - 86400,))["c"],
        "parse_success": db.row("SELECT COUNT(*) c FROM parse_records WHERE status='success'")["c"],
        "play_total": db.row("SELECT COUNT(*) c FROM play_records")["c"],
        "play_today": db.row("SELECT COUNT(*) c FROM play_records WHERE created_at>=?", (t - 86400,))["c"],
        "catalog": db.row("SELECT COUNT(*) c FROM catalog")["c"],
        "logs": db.row("SELECT COUNT(*) c FROM request_logs")["c"],
        "app_users": db.row("SELECT COUNT(*) c FROM app_users")["c"],
        "app_users_active": db.row(
            "SELECT COUNT(*) c FROM app_users WHERE status=1 AND (expire_at IS NULL OR expire_at>?)", (t,)
        )["c"],
        "app_devices": db.row("SELECT COUNT(*) c FROM app_devices")["c"],
        "app_devices_authorized": db.row("SELECT COUNT(*) c FROM app_devices WHERE status=1")["c"],
    }
    cache_stat = cache.stats()
    stat["cache_active"] = cache_stat["active"]
    stat["cache_hits"] = cache_stat["hits"]
    version_info = code_version_info()
    avg = db.row("SELECT AVG(cost_ms) a FROM parse_records WHERE status='success'")
    stat["parse_avg_ms"] = int(avg["a"] or 0) if avg else 0

    # 近 12 个 2 小时桶的解析量
    buckets = []
    for i in range(11, -1, -1):
        start = t - (i + 1) * 7200
        end = t - i * 7200
        cnt = db.row(
            "SELECT COUNT(*) c FROM parse_records WHERE created_at>=? AND created_at<?", (start, end)
        )["c"]
        buckets.append({"label": time.strftime("%H:%M", time.localtime(end)), "value": cnt})

    return {
        "code": 0,
        "msg": "ok",
        "stat": stat,
        "parse_trend": buckets,
        "recent_parses": db.rows(
            "SELECT id,source AS platform,vid,title,'' AS defn,status,cost_ms,cache_hit,created_at"
            " FROM parse_records ORDER BY id DESC LIMIT 8"
        ),
        "recent_plays": db.rows(
            "SELECT p.id,p.vid,p.title,p.defn,p.created_at,u.nick FROM play_records p"
            " LEFT JOIN users u ON u.id=p.user_id ORDER BY p.id DESC LIMIT 8"
        ),
        "config": {
            "code_version": version_info["version"],
            "code_version_full": version_info["full"],
            "code_version_url": version_info["url"],
            "app_version": settings_service.app_version(),
            "app_version_code": settings_service.app_version_code(),
            "ckey_version": CKEY_VERSION,
            "platform": PLATFORM_ANDROID,
            "sdtfrom": SDTFROM_ANDROID,
            "access_token_ttl": ACCESS_TOKEN_TTL,
            "refresh_token_ttl": REFRESH_TOKEN_TTL,
            "parse_cache_ttl": cache_stat["ttl"],
            "parse_cache_respect_link_ttl": cache_stat["respect_link_ttl"],
            "stream_url_ttl": cache_stat["link_ttl"],
            "app_default_max_devices": APP_DEFAULT_MAX_DEVICES,
        },
    }


# ---------------------------------------------------------------------------
# 账号
# ---------------------------------------------------------------------------
@router.get("/admin/api/users")
async def users(
    keyword: str = "",
    page: int = 1,
    size: int = 20,
    authorization: str | None = Header(default=None),
):
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    size = max(1, min(size, 100))
    page = max(1, page)
    where, args = "", []
    if keyword:
        where = " WHERE uin LIKE ? OR openid LIKE ? OR nick LIKE ? OR phone LIKE ?"
        args = [f"%{keyword}%"] * 4
    total = db.row(f"SELECT COUNT(*) c FROM users{where}", args)["c"]
    items = db.rows(
        f"SELECT * FROM users{where} ORDER BY id DESC LIMIT ? OFFSET ?", args + [size, (page - 1) * size]
    )
    for it in items:
        tok = db.row(
            "SELECT * FROM tokens WHERE user_id=? AND revoked=0 ORDER BY id DESC LIMIT 1", (it["id"],)
        )
        it["token"] = (
            {
                "access_token": tok["access_token"],
                "expire_at": tok["expire_at"],
                "expire_in": max(0, tok["expire_at"] - db.now()),
                "refresh_count": tok["refresh_count"],
                "state": "valid" if security.token_alive(tok) else "expired",
            }
            if tok
            else None
        )
    return {"code": 0, "msg": "ok", "total": total, "page": page, "size": size, "items": items}


@router.patch("/admin/api/users/{user_id}")
async def update_user(user_id: int, request: Request, authorization: str | None = Header(default=None)):
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    body = await request.json()
    allowed = {"nick", "is_vip", "vip_type", "status", "remark", "vip_expire_at", "phone"}
    sets, args = [], []
    for k, v in body.items():
        if k in allowed:
            sets.append(f"{k}=?")
            args.append(v)
    if not sets:
        return JSONResponse({"code": 400, "msg": "没有可更新字段"}, status_code=400)
    args.append(user_id)
    db.execute(f"UPDATE users SET {', '.join(sets)} WHERE id=?", args)
    return {"code": 0, "msg": "ok", "user": db.row("SELECT * FROM users WHERE id=?", (user_id,))}


@router.post("/admin/api/users/{user_id}/revoke")
async def revoke_user_tokens(user_id: int, authorization: str | None = Header(default=None)):
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    security.revoke_all(user_id)
    return {"code": 0, "msg": "已使该账号全部令牌失效（模拟强制下线）"}


# ---------------------------------------------------------------------------
# 令牌
#
# ⚠️ 这里有两套完全不同的东西，以前混在一张表里显示，导致"令牌与保活"页与账号池对不上：
#
#   1. **账号池票据**（`accounts.vusession` / `accounts.vurefresh`）：扫码登录得到的真实
#      腾讯票，网关取流就是用它。续期只更新 accounts 表，**从不回写 tokens**；
#   2. **本机客户端令牌**（`tokens` 表）：`/api/v1/auth/*` 模拟客户端登录签发的票，
#      其中 `vqq_at_*` / `vqq_rt_*` 是本机自签的假票，网关**永远不会**使用。
#
# 所以页面以账号池为主表，tokens 单独分区；关联靠三个标识按优先级匹配：
# refresh_token → access_token → (guid, devid)。只按 user_id 关联是错的：
# 一个用户可能有很多张历史票，而账号池只有一个当前票。
# ---------------------------------------------------------------------------
@router.get("/admin/api/tokens")
async def tokens(page: int = 1, size: int = 20, authorization: str | None = Header(default=None)):
    """本机客户端令牌（`tokens` 表），并标注它是否就是某个账号池账号的当前票。"""
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    size = max(1, min(size, 100))
    page = max(1, page)
    total = db.row("SELECT COUNT(*) c FROM tokens")["c"]
    items = db.rows(
        "SELECT t.*, u.nick, u.uin, u.openid, u.login_type FROM tokens t LEFT JOIN users u ON u.id=t.user_id"
        " ORDER BY t.id DESC LIMIT ? OFFSET ?",
        (size, (page - 1) * size),
    )
    t = db.now()
    from .. import accounts as accounts_mod

    for it in items:
        it["state"] = (
            "revoked" if it["revoked"] else ("valid" if it["expire_at"] > t else "access_expired")
        )
        it["expire_in"] = max(0, it["expire_at"] - t)
        it["refresh_in"] = max(0, it["refresh_expire_at"] - t)
        # 这张票是不是某个账号池账号"正在用"的那张？
        linked = accounts_mod.account_for_token(
            access_token=it.get("access_token") or "",
            refresh_token=it.get("refresh_token") or "",
            guid=it.get("guid") or "",
            devid=it.get("device_id") or "",
        )
        it["account"] = (
            {"id": linked["id"], "nick": linked.get("nick"), "state": accounts_mod.account_state(linked)}
            if linked else None
        )
        # 本机自签的假票：网关不用，标出来免得和真实票混为一谈
        it["local_signed"] = str(it.get("access_token") or "").startswith("vqq_at_")
    return {"code": 0, "msg": "ok", "total": total, "page": page, "size": size, "items": items}


@router.get("/admin/api/pool-tokens")
async def pool_tokens(authorization: str | None = Header(default=None)):
    """账号池票据总览：每个腾讯账号一行，带令牌、续期次数与保活结果。

    这是「令牌与保活」页的主表——网关真正用的就是这里的票。
    """
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    from .. import accounts as accounts_mod
    from .. import keepalive_worker

    rows = db.rows("SELECT * FROM accounts ORDER BY status DESC, id ASC")
    items = []
    for row in rows:
        view = accounts_mod.public(row)
        tok = accounts_mod.token_for_account(row)
        items.append({
            "id": view.get("id"),
            "nick": view.get("nick"),
            "avatar": view.get("avatar"),
            "login_type": view.get("login_type"),
            "uin": view.get("uin"),
            "openid": view.get("openid"),
            "vip_label": view.get("vip_label"),
            "vip_type": view.get("vip_type"),
            "source": view.get("source"),
            "status": view.get("status"),
            "state": view.get("state"),
            "state_label": view.get("state_label"),
            "state_tone": view.get("state_tone"),
            "state_detail": view.get("state_detail"),
            "access_token_masked": view.get("access_token_masked"),
            "refresh_token_masked": view.get("refresh_token_masked"),
            "expire_at": view.get("expire_at"),
            "expire_in": view.get("expire_in"),
            "refresh_expire_at": view.get("refresh_expire_at"),
            "refresh_in": view.get("refresh_in"),
            "refresh_count": tok.get("refresh_count") if tok else None,
            "refreshed_at": tok.get("refreshed_at") if tok else None,
            "last_refresh_at": row.get("last_refresh_at"),
            "refresh_via": row.get("refresh_via"),
            "last_used_at": row.get("last_used_at"),
            "last_error": row.get("last_error"),
            "health": view.get("health"),
            # 本机令牌表里有没有能对上这张真实票的记录（含轮换下来的旧票）
            "token_row": tok.get("id") if tok else None,
            "token_row_synced": bool(tok and tok.get("access_token") == row.get("access_token")),
            "due": accounts_mod.refresh_due(row),
        })
    ka = keepalive_worker.status()
    return {
        "code": 0,
        "msg": "ok",
        "stats": accounts_mod.stats(),
        "keepalive": {
            "enabled": ka.get("enabled"),
            "interval": ka.get("interval"),
            "lead": ka.get("lead"),
            "last_run": ka.get("last_run"),
            "last_result": ka.get("last_result"),
            "next_run_in": ka.get("next_run_in"),
            "due": ka.get("due"),
            "worker_running": ka.get("worker_running"),
        },
        "items": items,
    }


@router.post("/admin/api/pool-tokens/sync")
async def sync_pool_tokens(request: Request, authorization: str | None = Header(default=None)):
    """把账号池当前票同步进 `tokens` 表，并清理对不上的旧票。

    body: `{"prune_orphans": true}` 时同时删除：
      * 指向已不存在用户的孤儿令牌；
      * 属于某账号池账号、但已被轮换掉的历史票（那些票再拿去请求上游一定会失败）。
    `vqq_at_*` 本机自签票默认不动（它们在 `/api/v1/auth/*` 的联调里还有用）。
    """
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    prune = bool(body.get("prune_orphans")) if isinstance(body, dict) else False
    from .. import accounts as accounts_mod

    result = await asyncio.to_thread(accounts_mod.sync_token_rows, prune_orphans=prune)
    return {"code": 0, "msg": result.pop("msg", "已同步"), **result}


@router.post("/admin/api/tokens/{token_id}/revoke")
async def revoke_token(token_id: int, authorization: str | None = Header(default=None)):
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    security.revoke(token_id)
    return {"code": 0, "msg": "已吊销"}


# ---------------------------------------------------------------------------
# 解析任务 / 播放记录 / 设备 / 日志
# ---------------------------------------------------------------------------
@router.get("/admin/api/parse/tasks")
async def parse_tasks(
    page: int = 1,
    size: int = 20,
    status: str = "",
    keyword: str = "",
    authorization: str | None = Header(default=None),
):
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    size = max(1, min(size, 100))
    where, args = [], []
    if status:
        where.append("status=?")
        args.append(status)
    if keyword:
        where.append("(vid LIKE ? OR title LIKE ? OR share_url LIKE ?)")
        args += [f"%{keyword}%"] * 3
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    total = db.row(f"SELECT COUNT(*) c FROM parse_tasks{clause}", args)["c"]
    items = db.rows(
        f"SELECT * FROM parse_tasks{clause} ORDER BY id DESC LIMIT ? OFFSET ?",
        args + [size, (max(1, page) - 1) * size],
    )
    return {"code": 0, "msg": "ok", "total": total, "page": page, "size": size, "items": items}


@router.get("/admin/api/parse-cache")
async def parse_cache_list(
    scope: str = "",
    page: int = 1,
    size: int = 20,
    authorization: str | None = Header(default=None),
):
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    data = cache.list_cache(scope=scope, page=page, size=size)
    return {"code": 0, "msg": "ok", "stats": cache.stats(), **data}


@router.delete("/admin/api/parse-cache/{vid}")
async def parse_cache_delete(
    vid: str,
    scope: str = "",
    defn: str = "",
    authorization: str | None = Header(default=None),
):
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    cache.delete(scope, vid, defn)
    return {"code": 0, "msg": "缓存已删除"}


@router.post("/admin/api/parse-cache/purge")
async def parse_cache_purge(request: Request, authorization: str | None = Header(default=None)):
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    scope = str(body.get("scope") or "")
    expired_only = bool(body.get("expired_only", True))
    n = cache.purge(scope=scope, expired_only=expired_only)
    return {"code": 0, "msg": f"已清理 {n} 条缓存", "deleted": n, "stats": cache.stats()}


@router.get("/admin/api/plays")
async def plays(page: int = 1, size: int = 20, authorization: str | None = Header(default=None)):
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    size = max(1, min(size, 100))
    total = db.row("SELECT COUNT(*) c FROM play_records")["c"]
    items = db.rows(
        "SELECT p.*, u.nick FROM play_records p LEFT JOIN users u ON u.id=p.user_id"
        " ORDER BY p.id DESC LIMIT ? OFFSET ?",
        (size, (max(1, page) - 1) * size),
    )
    return {"code": 0, "msg": "ok", "total": total, "page": page, "size": size, "items": items}


@router.get("/admin/api/devices")
async def devices(authorization: str | None = Header(default=None)):
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    return {"code": 0, "msg": "ok", "items": db.rows("SELECT * FROM devices ORDER BY last_seen DESC LIMIT 100")}


@router.get("/admin/api/logs")
async def logs(limit: int = 50, tag: str = "", authorization: str | None = Header(default=None)):
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    limit = max(1, min(limit, 300))
    if tag:
        items = db.rows(
            "SELECT * FROM request_logs WHERE tag=? ORDER BY id DESC LIMIT ?", (tag, limit)
        )
    else:
        items = db.rows("SELECT * FROM request_logs ORDER BY id DESC LIMIT ?", (limit,))
    return {"code": 0, "msg": "ok", "items": items}


@router.get("/admin/api/catalog")
async def admin_catalog(keyword: str = "", authorization: str | None = Header(default=None)):
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    if keyword:
        items = db.rows(
            "SELECT * FROM catalog WHERE title LIKE ? OR vid LIKE ? OR cid LIKE ? LIMIT 100",
            (f"%{keyword}%",) * 3,
        )
    else:
        items = db.rows("SELECT * FROM catalog LIMIT 100")
    return {"code": 0, "msg": "ok", "items": items}


# ---------------------------------------------------------------------------
# ckey 生成 / 接口清单 / 在线调试
# ---------------------------------------------------------------------------
@router.post("/admin/api/ckey")
async def gen_ckey(request: Request, authorization: str | None = Header(default=None)):
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    body = await request.json() if await request.body() else {}
    guid = str(body.get("guid") or hashlib.md5(str(time.time()).encode()).hexdigest())
    uin = str(body.get("uin") or "")
    vid = str(body.get("vid") or "")
    encrypt_ver = str(body.get("encrypt_ver") or "2.0")
    platform = str(body.get("platform") or PLATFORM_ANDROID)
    try:
        from .. import ckey as _ck

        # 统一入口按 encryptVer 选腿：2.0 走 libckeygenerator，4.2 走 libqimei；
        # 4.2 会把当前系统设置的应用版本写进 cKey 载荷的 ckey_version。
        ckey = _ck.make_ckey(guid, vid, platform, encrypt_ver=encrypt_ver, uin=uin)
        backend = _ck.LAST_BACKEND
    except Exception:  # noqa: BLE001
        ckey = security.make_ckey(guid, uin, PLATFORM_ANDROID)
        backend = "replica"
    return {
        "code": 0,
        "msg": "ok",
        "ckey": ckey,
        "guid": guid,
        "version": CKEY_VERSION,
        "app_version": settings_service.app_version(),
        "encrypt_ver": encrypt_ver,
        "backend": backend,
        "ttl": 300,
        "note": "按 encryptVer 选腿：2.0 走 libckeygenerator 纯 Python 复刻；"
                "4.1/4.2 走 libqimei 纯 Python 复刻（ckey_version 取当前模拟 App 版本）",
    }


@router.get("/admin/api/endpoints")
async def endpoints(authorization: str | None = Header(default=None)):
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    return {"code": 0, "msg": "ok", "groups": ENDPOINT_DOC}


ENDPOINT_DOC = [
    {
        "group": "登录",
        "color": "#4f8cff",
        "items": [
            {
                "method": "POST",
                "path": "/trpc.video_ucenter.auth_center.AuthCenter/Login",
                "origin": "trpc.video_ucenter.auth_center.AuthCenter/Login",
                "desc": "统一登录（PB）。请求 LoginRequest，返回 LoginResponse",
                "body": {
                    "login_token_list": [
                        {"token_key_type": 1, "token_uin": 10001, "token_value": "QQ_STRONG_TICKET"}
                    ],
                    "from": 0,
                    "dev_info": {"plat_type": 10201, "guid": "guid_demo", "devid": "dev_demo"},
                    "app_type": 1000,
                    "is_user_initiative": True,
                    "use_video_server_token": True,
                    "user_quick_login": False,
                },
            },
            {"method": "POST", "path": "/api/v1/auth/qq/login", "origin": "QQ 登录便捷入口", "desc": "body: {uin|openid|code}", "body": {"uin": "10001"}},
            {"method": "POST", "path": "/api/v1/auth/wx/login", "origin": "微信登录便捷入口", "desc": "body: {openid|code}", "body": {"openid": "wx_openid_demo"}},
            {"method": "POST", "path": "/api/v1/auth/phone/sms", "origin": "vip.video.qq.com/fcgi-bin/comm_cgi?name=spp_hlw_phone_login", "desc": "发送短信验证码", "body": {"phone": "13800001111"}},
            {"method": "POST", "path": "/api/v1/auth/phone/login", "origin": "手机号验证码登录", "desc": "body: {phone, verify_code}", "body": {"phone": "13800001111", "verify_code": "123456"}},
            {"method": "POST", "path": "/trpc.video_ucenter.auth_center.AuthCenter/Logout", "origin": "AuthCenter/Logout", "desc": "登出并吊销令牌", "body": {}},
        ],
    },
    {
        "group": "账号保活",
        "color": "#f5a524",
        "items": [
            {
                "method": "POST",
                "path": "/trpc.video_ucenter.auth_center.AuthCenter/RefreshToken",
                "origin": "AuthCenter/RefreshToken",
                "desc": "刷新令牌。source: 0=NORMAL 1=QUICK_LOGIN 2=CHECK_TOKEN_STATE",
                "body": {"refresh_token": "<refresh>", "source": 0, "refreshtype_mask": 3, "refresh_type": 0, "user_quick_login": False},
            },
            {"method": "POST", "path": "/api/v1/auth/autologin", "origin": "user_quick_login 静默续期", "desc": "body: {refresh_token}", "body": {"refresh_token": "<refresh>"}},
            {"method": "GET", "path": "/trpc.kt_st_login.authrefresh.Authrefresh/CheckAndGetToken", "origin": "投屏专用票据检查", "desc": "query: source_sence=cast&guid=...", "body": {}},
            {"method": "POST", "path": "/api/v1/auth/heartbeat", "origin": "保活探针", "desc": "设备心跳，返回下次刷新倒计时", "body": {"devid": "dev_demo"}},
            {"method": "GET", "path": "/api/v1/auth/token/state", "origin": "CheckTokenState", "desc": "查询令牌状态（valid/access_expired/refresh_expired/revoked）", "body": {}},
        ],
    },
    {
        "group": "视频播放",
        "color": "#22c55e",
        "items": [
            {
                "method": "GET",
                "path": "/getvinfo",
                "origin": "vv.video.qq.com/getvinfo",
                "desc": "取播放信息。otype=json|xml，需 cKey 才能拿高清以上",
                "body": {"vid": "i0032qxbi2v", "defn": "shd", "platform": "10201", "sdtfrom": "v1010", "otype": "json", "charge": 0},
            },
            {"method": "GET", "path": "/checktime", "origin": "vv.video.qq.com/checktime", "desc": "服务器时间（用于修正 ckey 时间戳）", "body": {"otype": "json"}},
            {"method": "POST", "path": "/batchvinfo", "origin": "vv.video.qq.com/batchvinfo", "desc": "批量取播放信息", "body": {"vids": "i0032qxbi2v,l337760t1ka", "defn": "hd"}},
            {"method": "GET", "path": "/getvmind", "origin": "vv.video.qq.com/getvmind", "desc": "CDN 调度", "body": {"vid": "i0032qxbi2v"}},
            {"method": "GET", "path": "/api/v1/play/vkey", "origin": "vkey 兑换直链", "desc": "query: vid&fn&defn，返回 ?vkey=&br=&fmt=&sdtfrom= 直链", "body": {}},
        ],
    },
    {
        "group": "视频解析",
        "color": "#a855f7",
        "items": [
            {"method": "POST", "path": "/api/v1/parse/link", "origin": "深链路由 + load_playsource_list_info", "desc": "分享文本/链接 → vid/cid → 全清晰度直链", "body": {"share_text": "https://v.qq.com/x/page/i0032qxbi2v.html", "defn": "shd"}},
            {"method": "POST", "path": "/api/v1/parse/clipboard", "origin": "clip share recognize", "desc": "剪贴板识别", "body": {"clipboard_str": "【腾讯视频】正在热播… https://v.qq.com/x/page/l337760t1ka.html"}},
            {"method": "POST", "path": "/api/v1/parse/batch", "origin": "批量解析", "desc": "items 支持字符串或 {share_text|vid}", "body": {"items": ["https://v.qq.com/x/page/l337760t1ka.html"], "defn": "hd"}},
            {"method": "GET", "path": "/api/v1/parse/playsource", "origin": "load_playsource_list_info", "desc": "按 cid 列出剧集/播放源", "body": {}},
            {"method": "GET", "path": "/api/v1/parse/history", "origin": "解析任务历史", "desc": "最近解析任务", "body": {}},
        ],
    },
    {
        "group": "服务用户与设备",
        "color": "#22d3ee",
        "items": [
            {"method": "POST", "path": "/api/v1/app/register", "origin": "服务用户注册", "desc": "body: {username,password,device_id?}", "body": {"username": "demo2", "password": "demo123456", "device_id": "living-room-tv"}},
            {"method": "POST", "path": "/api/v1/app/login", "origin": "服务用户登录", "desc": "body: {username,password,device_id?}；超设备配额返回 state=limit", "body": {"username": "demo", "password": "demo123", "device_id": "living-room-tv"}},
            {"method": "GET", "path": "/api/v1/app/me", "origin": "当前用户与设备配额", "desc": "Authorization: Bearer app_…", "body": {}},
            {"method": "POST", "path": "/api/v1/app/devices", "origin": "授权新设备", "desc": "受 max_devices 限制；超限返回 40301", "body": {"device_id": "bedroom-tv", "device_name": "卧室电视"}},
            {"method": "DELETE", "path": "/api/v1/app/devices/{ref}", "origin": "解绑设备", "desc": "释放设备配额", "body": {}},
            {"method": "GET", "path": "/admin/api/app-users", "origin": "后台服务用户管理", "desc": "搜索/分页/设备数统计", "body": {}},
            {"method": "POST", "path": "/admin/api/app-users/{id}/devices", "origin": "管理员手动授权设备", "desc": "force=true 可忽略配额", "body": {"device_id": "manual-tv", "force": True}},
        ],
    },
    {
        "group": "解析缓存",
        "color": "#f5a524",
        "items": [
            {"method": "GET", "path": "/admin/api/parse-cache", "origin": "查看缓存", "desc": "返回启用状态、TTL、有效/过期条数与明细", "body": {}},
            {"method": "POST", "path": "/admin/api/parse-cache/purge", "origin": "清理缓存", "desc": "body: {expired_only:true}；false=清空全部", "body": {"expired_only": True}},
            {"method": "DELETE", "path": "/admin/api/parse-cache/{vid}", "origin": "删除单条缓存", "desc": "query: scope&defn", "body": {}},
        ],
    },
]


@router.post("/admin/api/debug/call")
async def debug_call(request: Request, authorization: str | None = Header(default=None)):
    """在线调试台：后台直接以服务端身份调用本服务的任一接口。"""
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    body = await request.json()
    method = str(body.get("method") or "GET").upper()
    path = str(body.get("path") or "")
    payload = body.get("body") or {}
    token = str(body.get("access_token") or "")

    import httpx  # 延迟导入，避免影响服务启动

    if path.startswith("/"):
        url = "http://replica.local" + path
    else:
        url = "http://replica.local/" + path
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        # 进程内调用（ASGI 直连），不依赖外部网络
        transport = httpx.ASGITransport(app=request.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://replica.local", timeout=20) as client:
            if method == "GET":
                resp = await client.get(url, headers=headers)
            else:
                resp = await client.request(method, url, json=payload, headers=headers)
        ctype = resp.headers.get("content-type", "")
        data: Any
        if "json" in ctype:
            data = resp.json()
        else:
            data = resp.text[:4000]
        return {
            "code": 0,
            "msg": "ok",
            "status": resp.status_code,
            "content_type": ctype,
            "elapsed_ms": int(resp.elapsed.total_seconds() * 1000) if resp.elapsed else 0,
            "data": data,
            "request": {"method": method, "url": url, "body": payload},
        }
    except Exception as exc:  # noqa: BLE001
        return {"code": 500, "msg": f"调用失败: {exc}"}


@router.get("/admin/api/schemas")
async def schemas(authorization: str | None = Header(default=None)):
    """导出本服务复刻的 protobuf 字段表（与原客户端一致）。"""
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)

    def dump(schema):
        return [{"tag": tag, "name": name, "type": t if isinstance(t, str) else "message"} for name, (tag, t) in schema.items()]

    return {
        "code": 0,
        "msg": "ok",
        "LoginRequest": dump(LOGIN_REQUEST),
        "LoginResponse": dump(LOGIN_RESPONSE),
        "RefreshTokenRequest": dump(REFRESH_REQUEST),
        "LoginToken": dump(LOGIN_TOKEN),
        "DevInfo": dump(DEV_INFO),
        "SignInfo": dump(SIGN_INFO),
    }
