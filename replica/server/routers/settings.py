"""Admin storage setup, quota reset and per-user parse audit."""
from __future__ import annotations
import os
from pathlib import Path
from urllib.parse import urlparse
from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse, FileResponse, RedirectResponse
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool
from .. import appusers, db, cache, parse_records as record_store, redis_cache, settings_service, upstream
from .admin import require_admin

router = APIRouter()
WEB = Path(__file__).resolve().parents[2] / "web"

@router.get("/setup")
async def setup_page():
    return RedirectResponse("/#/setup", status_code=302)

@router.get("/bind")
async def bind_page(): return FileResponse(WEB / "bind.html")


# ---------------------------------------------------------------------------
# 系统设置（默认设备授权数 / 解析次数 / 后台账号策略 / 保活 / 服务开关）
# ---------------------------------------------------------------------------
@router.get("/admin/api/system-settings")
async def system_settings(authorization: str | None = Header(default=None)):
    """当前所有可配置项的"当前值 + 默认值 + 来源"。"""
    deny = await require_admin(authorization)
    if isinstance(deny, JSONResponse): return deny
    return {"code": 0, "msg": "ok", **settings_service.snapshot()}


@router.patch("/admin/api/system-settings")
async def update_system_settings(request: Request, authorization: str | None = Header(default=None)):
    """批量保存（整批校验，有一条非法就整批不生效）。

    body: `{"values": {"app_default_max_devices": 3, ...}}` 或直接平铺 `{...}`；
    `restart` 非空表示这些键要重启容器才完全生效。
    """
    deny = await require_admin(authorization)
    if isinstance(deny, JSONResponse): return deny
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"code": 400, "msg": "请求体不是合法 JSON"}, status_code=400)
    values = body.get("values") if isinstance(body, dict) and isinstance(body.get("values"), dict) else body
    if not isinstance(values, dict) or not values:
        return JSONResponse({"code": 400, "msg": "没有要保存的设置项"}, status_code=400)
    try:
        snap, restart = settings_service.update(values)
    except ValueError as exc:
        return JSONResponse({"code": 400, "msg": str(exc)}, status_code=400)
    msg = "设置已保存"
    if restart:
        msg += "；" + "、".join(settings_service.LABELS.get(k, k) for k in restart) + " 需重启容器生效"
    return {"code": 0, "msg": msg, "restart": restart, **snap}


@router.post("/admin/api/system-settings/reset")
async def reset_system_settings(request: Request, authorization: str | None = Header(default=None)):
    """清掉覆盖值，回到环境变量/代码默认（不传 keys 就全部重置）。"""
    deny = await require_admin(authorization)
    if isinstance(deny, JSONResponse): return deny
    try:
        body = await request.json()
    except Exception:
        body = {}
    keys = body.get("keys") if isinstance(body, dict) else None
    if keys is not None and not isinstance(keys, list):
        return JSONResponse({"code": 400, "msg": "keys 必须是数组"}, status_code=400)
    snap = settings_service.reset(keys)
    return {"code": 0, "msg": "已恢复默认值", **snap}


@router.post("/admin/api/system-settings/test-proxy")
async def test_upstream_proxy(request: Request, authorization: str | None = Header(default=None)):
    """Test the supplied draft address without changing the active proxy setting."""
    deny = await require_admin(authorization)
    if isinstance(deny, JSONResponse): return deny
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"code": 400, "msg": "请求体不是合法 JSON"}, status_code=400)
    if isinstance(body, dict) and "upstream_proxy_type" in body:
        try:
            result = await upstream.probe_route(body)
        except ValueError as exc:
            return JSONResponse({"code": 400, "msg": str(exc)}, status_code=400)
        return JSONResponse({"code": 0 if result["ok"] else 502, **result}, status_code=200 if result["ok"] else 502)
    value = body.get("upstream_proxy") if isinstance(body, dict) else None
    if not isinstance(value, str) or len(value) > 2048:
        return JSONResponse({"code": 400, "msg": "请提供不超过 2048 字的上游代理地址"}, status_code=400)
    try:
        result = await upstream.probe_proxy(value)
    except ValueError as exc:
        return JSONResponse({"code": 400, "msg": str(exc)}, status_code=400)
    status = 200 if result["ok"] else 502
    return JSONResponse({"code": 0 if result["ok"] else 502, **result}, status_code=status)


@router.get("/admin/api/upstream-relay/status")
async def relay_status(authorization: str | None = Header(default=None)):
    deny = await require_admin(authorization)
    if isinstance(deny, JSONResponse):
        return deny
    from ..relay import hub
    status = hub.status()
    return {"code": 0, **status, "clients": hub.clients(),
            "selected_agent": next((a["agent_id"] for a in status["agents"]), None)}


@router.delete("/admin/api/upstream-relay/clients/{agent_id}")
async def revoke_relay_client(agent_id: str, authorization: str | None = Header(default=None)):
    deny = await require_admin(authorization)
    if isinstance(deny, JSONResponse):
        return deny
    from ..relay import hub
    if not await run_in_threadpool(hub.revoke, agent_id):
        return JSONResponse({"code": 404, "msg": "配对客户端不存在"}, status_code=404)
    return {"code": 0, "msg": "客户端认证已撤销；重新连接需使用当前配对密钥重新配对"}


@router.delete("/admin/api/upstream-relay/clients/{agent_id}/record")
async def delete_relay_client_record(agent_id: str, authorization: str | None = Header(default=None)):
    deny = await require_admin(authorization)
    if isinstance(deny, JSONResponse):
        return deny
    from ..relay import hub
    try:
        deleted = await run_in_threadpool(hub.delete_revoked, agent_id)
    except ValueError as exc:
        return JSONResponse({"code": 409, "msg": str(exc)}, status_code=409)
    if not deleted:
        return JSONResponse({"code": 404, "msg": "配对客户端不存在"}, status_code=404)
    return {"code": 0, "msg": "已撤销的配对记录已删除"}


@router.post("/admin/api/upstream-relay/package")
async def relay_package(request: Request, platform: str = "windows-x64", authorization: str | None = Header(default=None)):
    deny = await require_admin(authorization)
    if isinstance(deny, JSONResponse):
        return deny
    from relay_agent.packages import PLATFORMS, PackageUnavailable, build_download
    if platform not in PLATFORMS:
        return JSONResponse({"code": 400, "msg": "请选择 Windows x64 或 Linux x64"}, status_code=400)
    token = settings_service.get("upstream_relay_token")
    if not token:
        return JSONResponse({"code": 400, "msg": "请先生成并保存配对密钥"}, status_code=400)
    try:
        raw = await request.body()
        body = await request.json() if raw else {}
        if not isinstance(body, dict):
            raise ValueError("下载参数须为 JSON 对象")
        # Browser HTTP must not silently make downloaded relay configs plaintext.
        # An explicitly configured WS endpoint remains available for deployments
        # without TLS; bare browser origins always prefer WSS.
        from relay_agent.agent import server_url
        explicit = settings_service.get("upstream_relay_url")
        address = server_url(explicit or body.get("server") or str(request.base_url))
        if not explicit and address.startswith("ws://"):
            address = "wss://" + address[5:]
    except ValueError as exc:
        return JSONResponse({"code": 400, "msg": str(exc)}, status_code=400)
    try:
        data = await run_in_threadpool(build_download, platform, token, address)
    except PackageUnavailable as exc:
        return JSONResponse({"code": 503, "msg": str(exc)}, status_code=503)
    return Response(data, media_type="application/zip",
                    headers={"Content-Disposition": f"attachment; filename=tvk-relay-{platform}.zip",
                             "Cache-Control": "no-store"})


@router.get("/admin/api/app-defaults")
async def app_defaults(authorization: str | None = Header(default=None)):
    """「新建服务用户」表单要预填的默认值（设备数 / 解析次数 / 重置规则 / 有效期）。"""
    deny = await require_admin(authorization)
    if isinstance(deny, JSONResponse): return deny
    return {
        "code": 0,
        "msg": "ok",
        "defaults": {
            "max_devices": settings_service.app_default_max_devices(),
            "parse_limit": settings_service.app_default_parse_limit(),
            "quota_reset": settings_service.app_default_quota_reset(),
            "expire_days": settings_service.app_default_expire_days(),
        },
    }

@router.get("/admin/api/storage")
async def storage(authorization: str | None = Header(default=None)):
    deny = await require_admin(authorization)
    if isinstance(deny, JSONResponse): return deny
    url = redis_cache.configured_url()
    parsed = urlparse(url)
    return {"code": 0, "database": "sqlite", "cache_backend": "redis" if url else "sqlite", "redis_host": parsed.hostname or "", "redis_port": parsed.port if url else None, "redis_from_env": bool(os.getenv("TVK_REDIS_URL")), "initialized": bool(db.row("SELECT 1 FROM service_settings WHERE key='initialized'")), "cache": cache.stats()}

@router.post("/admin/api/storage")
async def save_storage(request: Request, authorization: str | None = Header(default=None)):
    deny = await require_admin(authorization)
    if isinstance(deny, JSONResponse): return deny
    body = await request.json()
    backend = body.get("cache_backend", "sqlite")
    if backend not in ("sqlite", "redis"): return JSONResponse({"code": 400, "msg": "缓存类型须为 sqlite 或 redis"}, status_code=400)
    if os.getenv("TVK_REDIS_URL"):
        return JSONResponse({"code": 400, "msg": "Redis 由 TVK_REDIS_URL 环境变量配置，请在部署环境修改"}, status_code=400)
    url = str(body.get("redis_url") or "").strip() if backend == "redis" else ""
    if backend == "redis":
        try:
            parsed = urlparse(url)
            valid = parsed.scheme in ("redis", "rediss") and bool(parsed.hostname) and (parsed.port is None or 0 < parsed.port <= 65535)
        except ValueError:
            valid = False
        if not valid:
            return JSONResponse({"code": 400, "msg": "请填写 redis:// 或 rediss:// 连接地址"}, status_code=400)
        try:
            import redis
            conn = redis.Redis.from_url(url, socket_timeout=2, socket_connect_timeout=2)
            try: conn.ping()
            finally: conn.close()
        except Exception as exc:
            return JSONResponse({"code": 400, "msg": "Redis 连接失败："+type(exc).__name__+"；请检查密码、端口及容器网络"}, status_code=400)
    with db.cursor() as cur:
        cur.execute("INSERT INTO service_settings(key,value) VALUES('redis_url',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (url,))
        cur.execute("INSERT INTO service_settings(key,value) VALUES('initialized','1') ON CONFLICT(key) DO NOTHING")
    return {"code": 0, "msg": "初始化配置已保存并生效", "cache_backend": backend}

@router.post("/admin/api/app-users/{user_id}/quota-reset")
async def quota_reset(user_id: int, authorization: str | None = Header(default=None)):
    deny = await require_admin(authorization)
    if isinstance(deny, JSONResponse): return deny
    user = appusers.get(user_id)
    if not user: return JSONResponse({"code": 404, "msg": "用户不存在"}, status_code=404)
    from ..authorization import _period
    now_ts = db.now()
    with db.cursor() as cur:
        cur.execute("BEGIN IMMEDIATE")
        fresh = cur.execute("SELECT quota_reset FROM app_users WHERE id=?", (user_id,)).fetchone()
        cur.execute(
            "UPDATE app_users SET parse_used=0,quota_period=?,"
            "bonus_daily_used=0,bonus_weekly_used=0,bonus_monthly_used=0,"
            "bonus_daily_period=?,bonus_weekly_period=?,bonus_monthly_period=? WHERE id=?",
            (_period(fresh["quota_reset"], now_ts), _period("daily", now_ts), _period("weekly", now_ts),
             _period("monthly", now_ts), user_id))
    return {"code": 0, "msg": "配额已重置", "quota": appusers.quota_status(user)}

@router.get("/admin/api/parse-records")
async def parse_records(page: int = 1, size: int = 20, user_id: int = 0, device_id: str = "", status: str = "", cache_hit: str = "", keyword: str = "", authorization: str | None = Header(default=None)):
    deny = await require_admin(authorization)
    if isinstance(deny, JSONResponse): return deny
    # 超期记录不再展示，读取前顺手清理（默认保留 30 天）。
    record_store.purge_expired()
    where, args = [], []
    for field, value in (("user_id", user_id), ("device_id", device_id), ("status", status)):
        if value:
            where.append(field+"=?"); args.append(value)
    if cache_hit in ("0", "1"):
        where.append("cache_hit=?"); args.append(int(cache_hit))
    if keyword:
        where.append("(username LIKE ? OR device_id LIKE ? OR vid LIKE ? OR title LIKE ? OR links_json LIKE ? OR error LIKE ?)")
        args.extend(["%"+keyword+"%"]*6)
    clause = " WHERE "+" AND ".join(where) if where else ""
    size = max(1, min(size, 100)); page = max(1, page)
    total = db.row("SELECT COUNT(*) c FROM parse_records"+clause, args)["c"]
    items = db.rows("SELECT * FROM parse_records"+clause+" ORDER BY id DESC LIMIT ? OFFSET ?", args+[size, (page-1)*size])
    return {
        "code": 0, "total": total, "items": [record_store.with_links(item) for item in items],
        "page": page, "size": size, "retention_days": record_store.retention_days(),
    }
