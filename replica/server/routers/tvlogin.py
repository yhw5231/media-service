"""TV 版扫码登录接入（管理端）：出真二维码 → 手机扫码 → 票据入账号池。

依赖 `server/tvqr.py`（从 TV APK 还原的协议：GenerateWSID → WSS 长连接 → qrencode 出码
→ 手机 H5 推送 scanreport：event=1 已扫码 / event=2 已确认并携带整套票据）。
"""
from __future__ import annotations

import asyncio
import base64
import json
import time
from typing import Any

from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse, Response

from .. import accounts, db
from ..routers.admin import require_admin

router = APIRouter()

def archive_payload(source: str, payload: dict, tokens: dict, ident: str = "",
                    domain: str = "tv", account_id: int | None = None, note: str = "") -> int:
    """把一次登录的**完整报文**存进 login_payloads，永不裁剪。

    以后需要任何字段（token/角色/权益/扩展位）直接从库里取，不用重新扫码。
    """
    return db.execute(
        "INSERT INTO login_payloads(at,source,domain,ident,payload_json,tokens_json,account_id,note)"
        " VALUES(?,?,?,?,?,?,?,?)",
        (
            db.now(), source, domain, ident or "",
            json.dumps(payload, ensure_ascii=False),
            json.dumps(tokens, ensure_ascii=False),
            account_id, note[:200],
        ),
    )


#: sid -> {started_at, imported_account_id, state, error, tokens}
SESSIONS: dict[str, dict[str, Any]] = {}


def _vip_level(tokens: dict) -> tuple[int, int, int]:
    """取当前视频会员档位对应的到期时间。NBA/SNBA 是独立的体育权益。"""
    vp = tokens.get("vip_expire")
    if not isinstance(vp, dict):
        vp = {"vip": vp}
    now = db.now()
    latest = 0
    for key, level in (("svip", 2), ("vip", 1)):
        try:
            end = accounts.parse_vip_expire_at(vp.get(key))
        except ValueError:
            continue
        if end == 1 or end > now:
            return level, 1, end
        latest = max(latest, end)
    return 0, 0, latest


def _import_tokens(tokens: dict) -> tuple[int | None, str]:
    """把 TV 端推回来的票据登记进账号池。"""
    access = str(tokens.get("access_token") or "")
    if not access:
        return None, "推送里没有 access_token"
    login_type = 2 if str(tokens.get("appid") or "").startswith("wx") else 1
    ident = str(tokens.get("openid") or tokens.get("vuserid") or tokens.get("uin") or "")
    # TV 登录推送里没有 refresh_token：续期票据在 extend_field.vurefresh，
    # 会话票据是 vusession；两者都要留，web 端 getinfo 认的是 vusession。
    refresh = str(tokens.get("refresh_token") or "") or str(
        (tokens.get("extend_field") or {}).get("vurefresh") or "")
    vusession = str(tokens.get("vusession") or "")
    appid = str(tokens.get("appid") or "")
    kl = str(tokens.get("kt_login") or "qq")
    vip_type, is_vip, vip_expire_at = _vip_level(tokens)
    return accounts.register_external(
        login_type=login_type,
        ident=ident,
        nick=str(tokens.get("nick") or tokens.get("kt_nick_name") or "TV 扫码账号"),
        avatar=str(tokens.get("avatar") or ""),
        access_token=access,
        refresh_token=refresh,
        vip_expire_at=vip_expire_at or None,
        is_vip=is_vip,
        vip_type=vip_type,
        source="tv-qrlogin",
        remark=f"TV 扫码登录（真实票据 · {kl} · appid={appid}）",
        vusession=vusession,
    )


async def _watch(sid: str, sess) -> None:
    """后台等待扫码结果；拿到票据就入池。"""
    info = SESSIONS.setdefault(sid, {})
    try:
        res = await sess.wait_login(600)
        tokens = (res or {}).get("tokens") or {}
        info["state"] = (res or {}).get("state") or "unknown"
        info["tokens"] = dict(tokens)          # 原始票据留在这里，只在 API 输出时脱敏
        try:
            info["payload_id"] = archive_payload(
                "tv-qr", res or {}, tokens,
                ident=str(tokens.get("openid") or tokens.get("vuserid") or ""),
                domain="tv",
                note=f"TV 扫码推送；state={info.get('state')}",
            )
        except Exception as exc:  # noqa: BLE001
            info["archive_error"] = str(exc)[:120]
        if info["state"] == "confirmed" and tokens:
            acc_id, msg = _import_tokens(tokens)
            info["imported_account_id"] = acc_id
            info["import_msg"] = msg
            if acc_id:
                info["account"] = accounts.public(accounts.get(acc_id) or {})
    except Exception as exc:  # noqa: BLE001
        info["state"] = "error"
        info["error"] = str(exc)[:300]


WEB_TOKEN_KEYS = ("vqq_access_token", "vqq_refresh_token", "vqq_openid", "vqq_vuserid",
                  "vqq_vusession", "vqq_uin", "vqq_vip_type", "vqq_nick",
                  "vqq_original_vuserid", "vqq_nickname")


@router.post("/admin/api/accounts/import-web")
async def import_web(request: Request, authorization: str | None = Header(default=None)):
    """网页域登录（v.qq.com 扫码）的 cookie 全量接管。

    web 域凭据与 `/getinfo` 同域，**权益判定才准**（TV 域票据在 web 接口里
    会被判 isVip:false / verifyToken failed，见 docs/13）。
    """
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    body = await request.json()
    cookies = body.get("cookies") or {}
    storage = body.get("storage") or {}
    if not isinstance(cookies, dict) or not cookies:
        return JSONResponse({"code": 400, "msg": "cookies 不能为空"}, status_code=400)

    merged = dict(cookies)
    for k, v in (storage or {}).items():
        if k.lower() in (x.lower() for x in WEB_TOKEN_KEYS):
            merged.setdefault(k, v)

    def pick(*names):
        for n in names:
            if merged.get(n):
                return str(merged[n])
        return ""

    at = pick("vqq_access_token", "access_token")
    vs = pick("vqq_vusession", "vusession")
    openid = pick("vqq_openid", "openid")
    vuid = pick("vqq_vuserid", "vuserid")
    uin = pick("vqq_uin", "uin")
    nick = pick("vqq_nick", "vqq_nickname", "nick") or "网页登录账号"
    rt = pick("vqq_refresh_token", "refresh_token")

    payload_id = archive_payload(
        "web-qr",
        {"cookies": cookies, "storage": storage, "ua": body.get("ua", "")},
        {"access_token": at, "vusession": vs, "refresh_token": rt,
         "openid": openid, "vuserid": vuid, "uin": uin},
        ident=openid or vuid or uin, domain="web", note="网页域扫码登录（cookie 全量）",
    )

    if not (at or vs):
        return JSONResponse({
            "code": 400, "msg": "cookie 里没有 vqq_access_token / vqq_vusession",
            "payload_id": payload_id, "cookie_keys": sorted(cookies.keys())[:30],
        }, status_code=400)

    account_id, msg = accounts.register_external(
        login_type=1,
        ident=openid or vuid or uin or "web",
        nick=nick, avatar="",
        access_token=at or vs, refresh_token=rt,
        source="web-qrlogin", remark="网页域扫码登录（与 /getinfo 同域）",
        vusession=vs,
    )
    if account_id:
        db.execute(
            "UPDATE accounts SET credential_domain='web', cookies_json=?, vusession=?, openid=? WHERE id=?",
            (json.dumps(merged, ensure_ascii=False), vs, openid, account_id),
        )
        db.execute("UPDATE login_payloads SET account_id=? WHERE id=?", (account_id, payload_id))

    return {
        "code": 0 if account_id else 409,
        "msg": msg,
        "account_id": account_id,
        "payload_id": payload_id,
        "detected": {"access_token": bool(at), "vusession": bool(vs), "openid": openid,
                     "vuserid": vuid, "uin": uin, "cookie_count": len(cookies)},
    }


@router.get("/admin/api/login/payloads")
async def list_payloads(limit: int = 20, full: int = 0,
                        authorization: str | None = Header(default=None)):
    """登录全量存档列表。`full=1` 返回完整 payload_json。"""
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    rows = db.rows("SELECT * FROM login_payloads ORDER BY id DESC LIMIT ?", (max(1, min(limit, 100)),))
    for r in rows:
        if not full:
            pj = json.loads(r.pop("payload_json") or "{}")
            r["payload_keys"] = sorted(pj.keys())[:20]
        tj = json.loads(r.get("tokens_json") or "{}")
        r["tokens"] = {k: (str(v)[:8] + "…" if k in ("access_token", "vusession", "vurefresh") else v)
                       for k, v in tj.items()}
    return {"code": 0, "msg": "ok", "items": rows}


@router.get("/admin/api/login/payloads/{pid}")
async def get_payload(pid: int, authorization: str | None = Header(default=None)):
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    r = db.row("SELECT * FROM login_payloads WHERE id=?", (pid,))
    if not r:
        return JSONResponse({"code": 404, "msg": "不存在"}, status_code=404)
    r["payload"] = json.loads(r.pop("payload_json") or "{}")
    r["tokens"] = json.loads(r.pop("tokens_json") or "{}")
    return {"code": 0, "msg": "ok", "item": r}


@router.post("/admin/api/tvlogin/start")
async def tvlogin_start(request: Request, authorization: str | None = Header(default=None)):
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    from .. import tvqr

    try:
        sess = await tvqr.start_session()
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"code": 500, "msg": f"创建扫码会话失败：{exc}"}, status_code=502)

    sid = sess.sid
    SESSIONS[sid] = {"started_at": db.now(), "state": "pending"}
    asyncio.create_task(_watch(sid, sess))

    png = (sess.qr or {}).get("qr_png_bytes") or b""
    return {
        "code": 0,
        "msg": "ok",
        "sid": sid,
        "qr_png": "data:image/png;base64," + base64.b64encode(png).decode() if png else "",
        "qr_content": (sess.qr or {}).get("qr_content", ""),
        "expires_in": 180,
        "protocol": "TV 版 web-set：WSS 长连接 + qrencode 出码 + 手机 H5 open_push 推送",
        "next": "用手机腾讯视频扫码并在手机上确认；后台会自动把票据写入账号池",
    }


@router.get("/admin/api/tvlogin/{sid}")
async def tvlogin_status(sid: str, authorization: str | None = Header(default=None)):
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    info = SESSIONS.get(sid)
    if not info:
        return JSONResponse({"code": 404, "msg": "会话不存在"}, status_code=404)
    view = dict(info)
    if isinstance(view.get("tokens"), dict):
        view["tokens"] = {k: (str(v)[:8] + "…" if k in ("access_token", "vusession") else v)
                          for k, v in view["tokens"].items()}
    return {"code": 0, "msg": "ok", "sid": sid, "session": view,
            "age": db.now() - int(info.get("started_at") or db.now())}


@router.get("/admin/api/tvlogin/{sid}/qr.png")
async def tvlogin_qr(sid: str):
    """给手机直接打开的二维码图片（也可用 admin 页里的 base64）。"""
    from .. import tvqr

    sess = tvqr.get_session(sid)
    png = ((getattr(sess, "qr", None) or {}).get("qr_png_bytes") if sess else None) or b""
    if not png:
        return JSONResponse({"code": 404, "msg": "二维码不存在或会话已关闭"}, status_code=404)
    return Response(content=png, media_type="image/png")


@router.post("/admin/api/tvlogin/{sid}/close")
async def tvlogin_close(sid: str, authorization: str | None = Header(default=None)):
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    from .. import tvqr

    try:
        await tvqr.close_session(sid) if hasattr(tvqr, "close_session") else None
    except Exception:
        pass
    SESSIONS.pop(sid, None)
    return {"code": 0, "msg": "已关闭"}
