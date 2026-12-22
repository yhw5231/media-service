"""腾讯视频客户端接口复刻服务（com.tencent.qqlive）。

启动：
    python run.py            # 或 uvicorn server.main:app --port 18710

页面：
    http://127.0.0.1:18710/          管理后台
    http://127.0.0.1:18710/docs      自动生成的 Swagger（全部复刻接口）
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import db, gateway, access, settings_service
from .clientip import ClientIPMiddleware
from .code_version import code_version, code_version_info
from .config import DB_PATH, HOST, PORT
from .routers import (
    admin,
    appusers,
    appoauth,
    client_updates,
    watch_history,
    auth,
    gateway as gateway_api,
    keepalive,
    official,
    parse,
    play,
    qrlogin,
    tvlogin,
    settings,
    membership,
)

WEB_DIR = Path(__file__).resolve().parent.parent / "web"


def _frontend_build() -> str:
    """前端脚本/样式的指纹，用作静态资源 URL 的版本号。

    以前 ``app.js?v=...`` 的手写版本号不会随代码更新，浏览器会继续使用旧脚本，
    导致后端已经上线的新页面（例如验证码登录、重新登录按钮）在管理端看不到。
    这里按文件内容计算指纹，每次发版 URL 自动变化；静态文件同时要求浏览器 revalidate。
    """
    digest = hashlib.sha256()
    for name in ("app.js", "style.css"):
        try:
            digest.update((WEB_DIR / "assets" / name).read_bytes())
        except OSError:
            continue
    return digest.hexdigest()[:12]


_ASSET_URL_VERSION_RE = re.compile(r'(/static/assets/(?:app\.js|style\.css))(?:\?v=[^"\']*)?')

app = FastAPI(
    title="腾讯视频 App 接口复刻服务",
    # OpenAPI/文档展示的是服务端代码版本；模拟的 App 版本是运行时设置。
    version=code_version(),
    description=(
        "对腾讯视频 Android 客户端的**登录 / 账号保活 / 视频播放 / 视频解析**"
        "四类接口做同构复刻，并扩展**解析缓存 / 服务用户 / 设备授权**能力，供联调与管理使用。"
        "逆向分析见 docs/ 目录。"
    ),
)

TAG_RULES = [
    ("login", ("AuthCenter/Login", "auth/qq", "auth/wx", "auth/phone", "auth/me")),
    ("keepalive", ("RefreshToken", "Refresh", "autologin", "heartbeat", "token/state", "CheckAndGetToken")),
    ("play", ("getvinfo", "checktime", "batchvinfo", "getvmind", "play/vkey", "play/definitions")),
    ("parse", ("parse/", "parse-cache")),
    ("appusers", ("/api/v1/app", "app-users", "app-devices", "app-stats", "app-sessions")),
    ("qr", ("qr/", "/scan/", "apikeys", "accounts")),
    ("gateway", ("gateway/",)),
]


def _tag_for(path: str) -> str:
    for tag, keys in TAG_RULES:
        if any(k in path for k in keys):
            return tag
    return "other"


def _safe_log(**kwargs) -> None:
    """写日志失败不能影响业务响应。"""
    try:
        db.execute(
            "INSERT INTO request_logs(ts,method,path,status,cost_ms,ip,ua,req,resp,tag)"
            " VALUES(:ts,:method,:path,:status,:cost_ms,:ip,:ua,:req,:resp,:tag)",
            kwargs,
        )
    except Exception:
        pass


def _log_preview(raw: bytes, limit: int | None, *, complete: bool = False) -> str:
    """Keep passwords, Redis URLs and device claim credentials out of request logs.

    ``complete=True`` 用于失败请求：不截断 JSON/文本正文；``limit=None`` 表示全文。
    """
    def redact(value):
        if isinstance(value, dict):
            return {key: "[redacted]" if (any(part in key.lower() for part in ("password", "token", "secret", "pairing_key", "auth_key", "redis_url", "ticket", "registration_code", "upstream_proxy"))
                    or (value.get("key") in ("upstream_proxy", "upstream_relay_token") and key in ("value", "default"))
                    or (key.lower() in ("code", "codes", "authorization_url") and isinstance(item, (str, list)))) else redact(item) for key, item in value.items()}
        if isinstance(value, list): return [redact(item) for item in value]
        return value
    try:
        text = json.dumps(redact(json.loads(raw)), ensure_ascii=False)
        return text if limit is None else text[:limit]
    except (ValueError, UnicodeError):
        if complete:
            text = raw.decode("utf-8", "replace")
            return text if limit is None else text[:limit]
        # Only JSON is needed for these sensitive setup/pairing APIs.
        return "[non-JSON body omitted]"


db.init_db(seed=True)


@app.on_event("startup")
async def _startup():
    db.init_db(seed=True)
    from .relay import hub
    hub.start()
    # 老账号补齐 device_identities（无网络；新账号在登录前就已落库）
    try:
        from . import identity

        identity.backfill_accounts()
    except Exception:
        pass
    # 启动时清掉已过期的解析缓存，避免数据库无限增长
    try:
        from . import cache

        cache.purge(expired_only=True)
    except Exception:
        pass
    # 解析记录只保留有限天数（默认 30 天），启动时清掉超期记录。
    try:
        from . import parse_records

        parse_records.purge_expired()
    except Exception:
        pass
    # 原生资产自检：缺 .so 时在日志里明确报错（不静默）
    from . import selfcheck

    selfcheck.log_startup_report()
    # 账号池自动保活（守护线程）：真实 vsession 只有 2 小时，必须定时续期
    from . import keepalive_worker

    keepalive_worker.start()


@app.on_event("shutdown")
async def _shutdown():
    from .relay import hub
    hub.stop()
    try:
        from . import keepalive_worker

        keepalive_worker.stop()
    except Exception:
        pass


@app.middleware("http")
async def log_requests(request: Request, call_next):
    started = time.time()
    body_text = ""
    body_full = ""
    raw = await request.body()
    if raw and request.method in ("POST", "PUT", "PATCH"):
        body_text = _log_preview(raw, 2000)
        body_full = _log_preview(raw, None, complete=True)

        async def receive():
            return {"type": "http.request", "body": raw, "more_body": False}

        request._receive = receive  # 让下游仍能读取 body

    ctx, denial = access.guard(request, raw)
    if denial is not None:
        return denial
    try:
        response = await call_next(request)
    except Exception as exc:  # noqa: BLE001
        access.finish(ctx, {"msg": f"{type(exc).__name__}: {exc}"}, 500)
        _safe_log(
            ts=db.now(), method=request.method, path=request.url.path, status=500,
            cost_ms=int((time.time() - started) * 1000),
            ip=request.client.host if request.client else "",
            ua=request.headers.get("user-agent", "")[:200],
            req=body_full, resp=f"exception: {type(exc).__name__}: {exc}",
            tag=_tag_for(request.url.path),
        )
        return JSONResponse({"code": 500, "msg": f"服务异常: {exc}"}, status_code=500)

    if ctx:
        result_raw = b""
        async for chunk in response.body_iterator:
            result_raw += chunk
        response.body_iterator = _iter_once(result_raw)
        try:
            result_data = json.loads(result_raw)
        except (ValueError, UnicodeError):
            # Raw playback endpoints may serialize XML.
            import xml.etree.ElementTree as ET
            try:
                root = ET.fromstring(result_raw)
                result_data = {"s": root.findtext("s"), "msg": root.findtext("msg")}
            except ET.ParseError:
                result_data = {"msg": result_raw.decode("utf-8", "replace")[:2000]}
        access.finish(ctx, result_data, response.status_code, raw=result_raw)
        if ctx.get("quota"):
            response.headers["X-Parse-Remaining"] = str(ctx["quota"]["remaining"])
    path = request.url.path
    if path.startswith(("/static/", "/assets/")):
        # 管理端静态脚本/样式必须每次向服务端确认是否更新；不能靠浏览器的启发式缓存。
        response.headers["Cache-Control"] = "no-cache, max-age=0, must-revalidate"
        if "expires" in response.headers:
            del response.headers["expires"]
    is_error = int(response.status_code) >= 400
    if is_error or not path.startswith(("/static", "/favicon", "/admin/api/logs")):
        resp_preview = ""
        ct = response.headers.get("content-type", "")
        if is_error or ("json" in ct and int(response.headers.get("content-length", "0") or 0) < 8000):
            try:
                resp_raw = b""
                async for chunk in response.body_iterator:  # type: ignore[attr-defined]
                    resp_raw += chunk
                # 失败请求：请求和响应正文都完整落库（不按 1500/2000 字符截断）。
                resp_preview = _log_preview(
                    resp_raw, None if is_error else 1500, complete=is_error)
                response.body_iterator = _iter_once(resp_raw)  # type: ignore[attr-defined]
            except Exception:
                resp_preview = ""
        logged_path = path
        if is_error and request.url.query:
            logged_path = f"{path}?{request.url.query}"
        _safe_log(
            ts=db.now(), method=request.method, path=logged_path, status=response.status_code,
            cost_ms=int((time.time() - started) * 1000),
            ip=request.client.host if request.client else "",
            ua=request.headers.get("user-agent", "")[:200],
            req=body_full if is_error else body_text, resp=resp_preview, tag=_tag_for(path),
        )
    return response


async def _iter_once(raw: bytes):
    yield raw


# 真实客户端 IP：**最后**注册 -> 处于中间件最外层，
# 这样上面 log_requests 记下的 ip、以及所有业务代码里的 request.client 都是真实访客地址。
# 未配置 TVK_TRUSTED_PROXIES 时不解析任何代理头，行为与直连一致。
app.add_middleware(ClientIPMiddleware)


#: 客户端统一 API 前缀。`/txsp/<rest>` 与根路径 `<rest>` 等价（历史同步、网关、
#: 账户、更新、管理后台等全部路由），根路径暂时保留兼容旧客户端。
#: 例外：`/txsp/definitionauth` 是手机改包端专用的 gRPC 权益中继，保留其 501 响应。
CLIENT_API_PREFIX = "/txsp"


@app.middleware("http")
async def client_prefix_rewrite(request: Request, call_next):
    """在最外层中间件把 `/txsp/...` 规范化为根路径后再走鉴权/路由/日志。

    必须在 `log_requests`（内含 access.guard）之前执行，守卫与 `pending.identity`
    才能像处理根路径一样处理 `/txsp/getvinfo` 等官方入口。
    """
    path = request.scope.get("path") or ""
    if path == CLIENT_API_PREFIX or path.startswith(CLIENT_API_PREFIX + "/"):
        rest = path[len(CLIENT_API_PREFIX):] or "/"
        if not rest.startswith("/"):
            rest = "/" + rest
        # 手机改包端专用：保持原路径由 official.router 显式处理（返回 501 说明）。
        if not (rest == "/definitionauth" or rest.startswith("/definitionauth/")):
            request.scope["path"] = rest
            request.scope["txsp_original_path"] = path
            raw = request.scope.get("raw_path")
            if isinstance(raw, (bytes, bytearray)) and (
                raw == b"/txsp" or raw.startswith(b"/txsp/")
            ):
                request.scope["raw_path"] = bytes(raw[len(CLIENT_API_PREFIX):]) or b"/"
    return await call_next(request)


app.include_router(auth.router, tags=["登录"])
app.include_router(keepalive.router, tags=["账号保活"])
app.include_router(play.router, tags=["视频播放"])
app.include_router(official.router, tags=["官方客户端兼容"])
app.include_router(parse.router, tags=["视频解析"])
app.include_router(qrlogin.router, tags=["扫码登录与账号池"])
app.include_router(tvlogin.router, tags=["TV 扫码登录"])
app.include_router(appusers.router, tags=["服务用户与设备"])
app.include_router(appoauth.router, tags=["第三方授权登录"])
app.include_router(client_updates.router, tags=["客户端版本更新"])
app.include_router(watch_history.router, tags=["观看记录同步"])
app.include_router(gateway_api.router, tags=["客户端网关"])
app.include_router(admin.router, tags=["管理后台"])
app.include_router(settings.router, tags=["初始化与解析配额"])
app.include_router(membership.router, tags=["积分与订阅套餐"])


@app.get("/api/client-ip", tags=["诊断"])
async def client_ip(request: Request):
    """当前请求解析出的客户端 IP（验证反向代理 / 真实 IP 配置是否生效）。

    `source=peer` 表示未经过受信反代（或未配置 `TVK_TRUSTED_PROXIES`），
    `source=x-forwarded-for` / `x-real-ip` / `forwarded` 表示已按代理头还原真实 IP。
    """
    from . import clientip as _clientip
    from . import config as _config

    return {
        "code": 0,
        "msg": "ok",
        "ip": request.client.host if request.client else "",
        "source": getattr(request.state, "client_ip_source", "peer"),
        "proxy_peer": getattr(request.state, "proxy_peer", ""),
        "trusted_proxies": _config.TRUSTED_PROXIES,
        "proxy_header": _config.PROXY_HEADER,
        "resolved": _clientip.describe(),
    }


@app.get("/api/health")
async def health():
    from . import selfcheck

    native = selfcheck.check_native()
    version_info = code_version_info()
    return {
        "code": 0,
        # 缺原生资产时不再谎报 ok，避免"接口 200 但算法不可用"
        "msg": "ok" if native["ok"] else "degraded: 缺少原生资产",
        "app": "qqlive-replica",
        # 项目代码版本（GitHub 提交）与模拟客户端版本分开返回。
        "version": version_info["version"],
        "code_version": version_info["version"],
        "code_version_full": version_info["full"],
        "code_version_url": version_info["url"],
        "code_version_source": version_info["source"],
        "code_version_date": version_info["date"],
        "code_version_subject": version_info["subject"],
        # 兼容旧字段名：这里始终是当前生效的模拟 App 版本，不用于界面“版本”展示。
        "app_version": settings_service.app_version(),
        "app_version_code": settings_service.app_version_code(),
        "ui_build": _frontend_build(),
        "db": str(DB_PATH),
        "time": db.now(),
        "native": {
            "ok": native["ok"],
            # python = 纯 Python（默认，无需 .so）；native = 走归档的原生库
            "mode": native.get("mode", "python"),
            "missing": native["missing"],
            "absent_native": native.get("absent_native", []),
            "paths": native["paths"],
            "deps": native["deps"],
        },
        "qimei_mode": ("local(伪造，已禁用真实注册)"
                       if not selfcheck.strict_mode() else "real(严格)"),
    }


# ---------------------------------------------------------------------------
# 静态资源 / 管理后台
# ---------------------------------------------------------------------------
if (WEB_DIR / "assets").exists():
    app.mount("/assets", StaticFiles(directory=str(WEB_DIR / "assets")), name="assets")

if (WEB_DIR).exists():
    app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")


@app.get("/")
async def index():
    index_file = WEB_DIR / "index.html"
    if index_file.exists():
        build = _frontend_build()
        html = index_file.read_text(encoding="utf-8")
        # 即使部署时保留了旧的 index.html，也由服务端动态写入本次构建指纹。
        html = _ASSET_URL_VERSION_RE.sub(lambda m: f"{m.group(1)}?v={build}", html)
        return Response(
            content=html, media_type="text/html; charset=utf-8",
            headers={
                "Cache-Control": "no-cache, no-store, must-revalidate",
                "Pragma": "no-cache", "Expires": "0", "X-UI-Build": build,
            },
        )
    return JSONResponse({"code": 0, "msg": "管理后台前端尚未生成", "docs": "/docs"})


def main():
    import uvicorn

    uvicorn.run("server.main:app", host=HOST, port=PORT, reload=False, log_level="info")


if __name__ == "__main__":
    main()
