"""QQ / 微信真实扫码登录、账号池与 API Key 管理。

链路：

    管理端 POST /admin/api/qr/qq/start        腾讯 QQ 真实扫码出码
    管理端 POST /admin/api/qr/create          微信开放平台真实授权出码
    管理端 GET  /admin/api/qr/{id}            轮询状态（pending → confirmed / failed）
"""
from __future__ import annotations

import asyncio
import json
import os as _os
import secrets
import time

from fastapi import APIRouter, Header, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from .. import (
    accounts, applogin, db, gateway, identity, login_identity, oauth,
    phone_login, qq_qr_login, qrsvc, security, purge, settings_service,
)
from ..routers.admin import require_admin
from ..config import FREE_SAMPLE_VID, PLATFORM_ANDROID, SDTFROM_ANDROID

router = APIRouter()
identity_mod = identity


# ---------------------------------------------------------------------------
# 二维码会话
# ---------------------------------------------------------------------------
def _base_url(request: Request) -> str:
    # 手机要能访问，必须用访问者实际使用的地址（局域网 IP 也能扫）
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or f"{request.url.hostname}:{request.url.port}"
    return f"{proto}://{host}"


@router.post("/admin/api/qr/create")
async def qr_create(request: Request, authorization: str | None = Header(default=None)):
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    kind = str(body.get("kind") or "qq").lower()
    if kind not in ("qq", "wx"):
        return JSONResponse({"code": 400, "msg": "kind 只支持 qq / wx"}, status_code=400)
    if kind != "wx":
        return JSONResponse({"code": 400, "msg": "QQ 请使用腾讯 QQ 扫码接口"}, status_code=400)
    try:
        plan = login_identity.prepare_scan_plan(login_identity.LOGIN_TYPE_WX, body)
    except login_identity.LoginIdentityError as exc:
        return JSONResponse({"code": exc.code, "msg": str(exc)}, status_code=exc.status_code)
    plan["device"] = login_identity.public_device(plan)
    try:
        session = qrsvc.create(kind, _base_url(request), request.client.host if request.client else "",
                               login_context=plan)
    except ValueError as exc:
        return JSONResponse({"code": 400, "msg": str(exc)}, status_code=400)
    return {"code": 0, "msg": "ok", "session": session, "oauth_available": True}


@router.get("/admin/api/qr/{qr_id}")
async def qr_status(qr_id: str, authorization: str | None = Header(default=None)):
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    session = qrsvc.get(qr_id)
    if not session:
        return JSONResponse({"code": 404, "msg": "二维码不存在"}, status_code=404)
    return {"code": 0, "msg": "ok", "session": session}


@router.post("/admin/api/qr/{qr_id}/cancel")
async def qr_cancel_admin(qr_id: str, authorization: str | None = Header(default=None)):
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    res = qrsvc.cancel(qr_id)
    return JSONResponse(res, status_code=200 if res.get("code") == 0 else res["code"])


# ---------------------------------------------------------------------------
# 微信开放平台真实扫码授权
# ---------------------------------------------------------------------------
OAUTH_DONE_PAGE = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>授权结果</title>
<style>body{margin:0;min-height:100vh;display:grid;place-items:center;background:#070b13;color:#e8eeff;
font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;padding:24px}
.box{max-width:420px;text-align:center}.ok{font-size:44px;line-height:1}.t{font-size:18px;margin:14px 0 6px}
.p{color:#8ea3c9;font-size:13px;line-height:1.8;word-break:break-all}.k{color:#9dbcff;font-family:ui-monospace,monospace;font-size:12px}</style>
</head><body><div class="box"><div class="ok">__ICON__</div><div class="t">__TITLE__</div>
<div class="p">__MSG__</div><div class="p k">__DETAIL__</div></div></body></html>"""


def _page(title: str, msg: str, ok: bool = True, detail: str = "") -> HTMLResponse:
    from html import escape

    page_html = (OAUTH_DONE_PAGE.replace("__ICON__", "✅" if ok else "⚠️")
                 .replace("__TITLE__", escape(title))
                 .replace("__MSG__", escape(msg))
                 .replace("__DETAIL__", escape(detail or "")))
    return HTMLResponse(page_html)


@router.get("/oauth/callback")
async def oauth_callback(request: Request, code: str = "", state: str = "", error: str = ""):
    st = oauth.pop_state(state) or {}
    qr_id = str(st.get("qr_id") or "")
    row = qrsvc.get_raw(qr_id) if qr_id else None
    if not st or not row or st.get("kind") != "wx":
        return _page("授权会话无效", "请回到管理端重新生成微信二维码。", ok=False)
    if row["state"] != "pending":
        return _page("授权会话已结束", "请回到管理端重新生成微信二维码。", ok=False)
    if int(row["expire_at"]) <= db.now():
        db.execute("UPDATE qr_sessions SET state='expired' WHERE id=?", (qr_id,))
        return _page("二维码已过期", "请回到管理端重新生成二维码后再试。", ok=False)
    if error or not code:
        db.execute("UPDATE qr_sessions SET state='canceled' WHERE id=? AND state='pending'", (qr_id,))
        return _page("微信授权已取消", "请回到管理端重新生成二维码后再试。", ok=False)

    from .. import tvlogin
    from ..config import WX_APPID, PLATFORM_ANDROID, SDTFROM_ANDROID

    try:
        try:
            ctx = json.loads(row.get("login_context") or "{}")
        except Exception:
            ctx = {}
        target_id = int(ctx.get("account_id") or 0) or None
        target = accounts.get(target_id) if target_id else None
        if target_id and not target:
            raise ValueError(f"待重新登录的账号 #{target_id} 已不存在")
        if target and ctx.get("identity"):
            owner = identity.owner_for_ident(
                login_identity.LOGIN_TYPE_WX,
                str(target.get("openid") or target.get("uin") or target.get("vuserid") or ""),
            )
            ident, _source = login_identity.ensure_login_identity(ctx, owner=owner)
        else:
            ident = identity.ensure(
                owner=f"oauth-wx-qr:{qr_id}", guid=str(ctx.get("guid") or ""),
                model="微信扫码设备", platform=PLATFORM_ANDROID, sdtfrom=SDTFROM_ANDROID,
            )
        dev = tvlogin.make_dev(
            ident["guid"], ident.get("qimei36") or "", ident.get("devid") or "",
            plat_type=int(PLATFORM_ANDROID), model=ident.get("model") or "",
            os_ver=ident.get("os_ver") or "", qimei16=ident.get("qimei16") or "",
        )
        login_token = tvlogin.make_token(24, code, appid=WX_APPID, third_appid=WX_APPID)
        login_res = await tvlogin.login([login_token], dev, live=True)
        response = await _finish_login(login_res, {}, "oauth-wx-qr", identity=ident,
                                       account_id=target_id)
        result = json.loads(response.body.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        result = {"code": 5001, "msg": f"腾讯视频账号换票失败：{type(exc).__name__}: {exc}"}

    if not result.get("account_id"):
        failure = str(result.get("msg") or "腾讯视频未签发账号票据")[:300]
        db.execute("UPDATE qr_sessions SET state='failed',scan_nick=? WHERE id=? AND state IN ('pending','scanned')",
                   (failure, qr_id))
        return _page("微信账号登录失败", failure, ok=False)

    account_id = int(result["account_id"])
    db.execute("UPDATE qr_sessions SET state='confirmed',account_id=?,confirmed_at=? WHERE id=?",
               (account_id, db.now(), qr_id))
    acc = accounts.public(accounts.get(account_id) or {})
    return _page(
        "微信重新登录成功，账号已恢复" if target_id else "微信登录成功，账号已保存到账号池",
        (f"{acc.get('nick', '微信账号')} 已使用原设备信息恢复登录。" if target_id
         else f"{acc.get('nick', '微信账号')} 已入池；现在可以回到管理端「网关与账号池」查看。"),
        ok=True,
        detail="微信授权码已由腾讯视频登录接口换成账号票据。",
    )


# ---------------------------------------------------------------------------
# 账号池
# ---------------------------------------------------------------------------
@router.post("/admin/api/accounts/purge-demo")
async def purge_demo_accounts(request: Request, authorization: str | None = Header(default=None)):
    """清理历史版本自动灌进账号池的演示号。

    默认 `dry_run=true` 只统计不删；带 `{"confirm": true}` 才真正删除。
    真实扫码 / 导入的账号（带 anywhere_door 签发的 vusession/vurefresh）不会被命中。
    """
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    confirm = bool(body.get("confirm")) if isinstance(body, dict) else False
    result = purge.purge_demo_accounts(dry_run=not confirm)
    return {"code": 0, "msg": "已清理演示账号" if confirm else "已统计演示账号（未删除）", **result}


@router.get("/admin/api/accounts")
async def list_accounts(
    status: str = "",
    keyword: str = "",
    authorization: str | None = Header(default=None),
):
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    return {
        "code": 0,
        "msg": "ok",
        "stats": accounts.stats(),
        "items": accounts.list_accounts(status=status, keyword=keyword),
    }


@router.patch("/admin/api/accounts/{account_id}")
async def patch_account(account_id: int, request: Request, authorization: str | None = Header(default=None)):
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    body = await request.json()
    if "vip_expire_at" in body:
        try:
            vip_expire_at = accounts.parse_vip_expire_at(body["vip_expire_at"])
        except ValueError as exc:
            return JSONResponse({"code": 400, "msg": str(exc)}, status_code=400)
        db.execute("UPDATE accounts SET vip_expire_at=? WHERE id=?", (vip_expire_at, account_id))
    if "status" in body:
        accounts.set_status(account_id, int(body["status"]))
    if "remark" in body:
        accounts.set_remark(account_id, str(body["remark"])[:200])
    if body.get("reset_health"):
        db.execute("UPDATE accounts SET health=100, fail_count=0, status=1, last_error='' WHERE id=?", (account_id,))
    row = accounts.get(account_id)
    if not row:
        return JSONResponse({"code": 404, "msg": "账号不存在"}, status_code=404)
    return {"code": 0, "msg": "ok", "account": accounts.public(row)}


@router.delete("/admin/api/accounts/{account_id}")
async def delete_account(account_id: int, authorization: str | None = Header(default=None)):
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    accounts.delete(account_id)
    return {"code": 0, "msg": "已从账号池移除"}


@router.post("/admin/api/accounts/{account_id}/refresh")
async def refresh_account(account_id: int, authorization: str | None = Header(default=None)):
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    row = accounts.get(account_id)
    if not row:
        return JSONResponse({"code": 404, "msg": "账号不存在"}, status_code=404)
    # 续期是同步 HTTP（可能几秒），丢到线程池里跑，别阻塞事件循环
    cur, state = await asyncio.to_thread(accounts.ensure_token, row, force=True)
    labels = {
        "refreshed": "续期成功，令牌已更新",
        "reissued": "本地令牌已重新签发",
        "ok": "令牌仍有效，无需续期",
        "refresh_failed": "续期请求失败（上游临时故障），已保留原凭证，稍后自动重试",
        "failed": "登录态已失效，需要重新扫码",
        "refresh_expired": "refresh_token 已过期，需要重新扫码",
    }
    return {
        "code": 0,
        "ok": state in ("refreshed", "reissued", "ok"),
        "msg": labels.get(state, state),
        "result": state,
        "via": str((cur or {}).get("refresh_via") or ""),
        "error": str((cur or {}).get("last_error") or ""),
        "account": accounts.public(cur),
    }


@router.post("/admin/api/accounts/{account_id}/test")
async def test_account(account_id: int, request: Request, authorization: str | None = Header(default=None)):
    """用该账号跑一次 getvinfo，验证账号可用性。"""
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    row = accounts.get(account_id)
    if not row:
        return JSONResponse({"code": 404, "msg": "账号不存在"}, status_code=404)
    try:
        body = await request.json()
    except Exception:
        body = {}
    from .parse import VID_RE, extract
    from ..quality import DefnError, clean

    target = str(body.get("vid") or body.get("share_text") or body.get("url") or FREE_SAMPLE_VID).strip()
    extracted = extract(target)
    vid = str(extracted.get("vid") or "")
    if not VID_RE.fullmatch(vid):
        return JSONResponse({"code": 400, "msg": "请提供包含 11 位 vid 的真实视频链接；cid 专辑编号不能用于测活"}, status_code=400)
    try:
        defn = clean(body.get("defn") or "hd") or "hd"
    except DefnError as exc:
        return JSONResponse({"code": 400, "msg": str(exc)}, status_code=400)
    test_target = {"vid": vid, "url": f"https://v.qq.com/x/page/{vid}.html", "defn": defn}
    cur, state = await asyncio.to_thread(accounts.ensure_token, row)
    if state in ("failed", "refresh_expired", "refresh_failed"):
        reason = str((cur or {}).get("last_error") or state)
        return {
            "code": 5002,
            "msg": f"账号令牌不可用：{reason}",
            "token_state": state,
            "gateway": None,
            "test_target": test_target,
        }
    res = await gateway.call_with_account(cur, vid, defn)
    ok = res.get("code") == 0 and bool((res.get("data") or {}).get("playurl"))
    return {
        "code": 0 if ok else 5003,
        "msg": f"账号可用，已验证 {vid}（{(res.get('data') or {}).get('served_defn') or defn}）" if ok else f"该账号请求失败：{res.get('msg') if res.get('code') else '上游未返回可用播放地址'}",
        "token_state": state,
        "gateway": res,
        "test_target": test_target,
    }


@router.post("/admin/api/accounts/refresh-all")
async def refresh_all(request: Request, authorization: str | None = Header(default=None)):
    """手动跑一遍保活（`force=true` 时连还新鲜的账号也一起续期）。"""
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    result = await asyncio.to_thread(accounts.refresh_all, bool(body.get("force")))
    return {"code": 0, "msg": "ok", "result": result}


# ---------------------------------------------------------------------------
# 会员权益：会员中心查询等级和日期，查询失败时回退手机端播放探测
# ---------------------------------------------------------------------------
@router.post("/admin/api/accounts/{account_id}/profile")
async def refresh_account_profile(account_id: int, authorization: str | None = Header(default=None)):
    """凭现有登录态刷新会员等级及到期时间；查询失败时保留原日期。"""
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    row = accounts.get(account_id)
    if not row:
        return JSONResponse({"code": 404, "msg": "账号不存在"}, status_code=404)
    from .. import profile

    res = await profile.refresh(account_id)
    cur = accounts.get(account_id) or row
    return {
        "code": 0 if res.get("ok") else 5004,
        "ok": bool(res.get("ok")),
        "msg": ((f"权益已刷新：{res.get('vip_label')}，到期时间已更新" if res.get("expiry_updated")
                 else f"权益已刷新：{res.get('vip_label')}；{res.get('expiry_msg')}") if res.get("ok")
                else f"权益刷新失败：{res.get('msg')}"),
        "result": res,
        "account": accounts.public(cur),
    }


@router.post("/admin/api/accounts/profiles/refresh-all")
async def refresh_all_profiles(authorization: str | None = Header(default=None)):
    """刷新所有启用账号的会员等级及到期时间，查询不可用时回退播放探测。"""
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    from .. import profile

    result = await profile.refresh_all()
    return {"code": 0, "msg": "ok", "result": result}


# ---------------------------------------------------------------------------
# 账号池迁移：导出 / 导入（凭证 + 设备身份一起搬，换机不用重新登录）
# ---------------------------------------------------------------------------
@router.post("/admin/api/accounts/export")
async def export_accounts(request: Request, authorization: str | None = Header(default=None)):
    """导出账号池（默认全部，含停用/失效号）。

    body: `{ids?: [1,2], include_disabled?: true, download?: false}`；
    `download=true` 时直接返回 `.json` 附件（curl / 脚本用）。
    """
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    ids: list[int] = []
    for value in (body.get("ids") or []):
        try:
            ids.append(int(value))
        except (TypeError, ValueError):
            continue
    bundle = accounts.export_bundle(ids or None,
                                    include_disabled=bool(body.get("include_disabled", True)))
    if body.get("download"):
        filename = time.strftime("tvk-accounts-%Y%m%d-%H%M%S.json", time.localtime())
        return Response(
            content=json.dumps(bundle, ensure_ascii=False, indent=2),
            media_type="application/json; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    return {
        "code": 0,
        "msg": f"已导出 {bundle['count']} 个账号",
        "count": bundle["count"],
        "filename": time.strftime("tvk-accounts-%Y%m%d-%H%M%S.json", time.localtime()),
        "bundle": bundle,
    }


@router.post("/admin/api/accounts/import-bundle")
async def import_accounts_bundle(request: Request, authorization: str | None = Header(default=None)):
    """导入账号池迁移包。

    body: `{bundle: {...}}`，或直接 `{kind, accounts:[...]}` / `{accounts:[...]}` / `[...]`；
    `mode`: `merge`（默认，跳过已存在）/ `overwrite`（覆盖同账号）/ `duplicate`（再插一条）。
    """
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"code": 400, "msg": "请求体不是合法 JSON"}, status_code=400)
    mode = str(body.get("mode") or "merge") if isinstance(body, dict) else "merge"
    if isinstance(body, dict) and isinstance(body.get("bundle"), (dict, list)):
        bundle = body["bundle"]
    elif isinstance(body, dict) and ("accounts" in body or body.get("kind")):
        bundle = body
    elif isinstance(body, list):
        bundle = body
    else:
        return JSONResponse(
            {"code": 400, "msg": "没找到迁移包：请传 {bundle:{...}} 或 {accounts:[...]}"},
            status_code=400)
    result = await asyncio.to_thread(accounts.import_bundle, bundle, mode=mode)
    if not result.get("ok"):
        return JSONResponse({"code": 400, "msg": result.get("msg") or "导入失败",
                             "result": result}, status_code=400)
    msg = (f"导入完成：新增 {result['imported']}，覆盖 {result['updated']}，"
           f"跳过 {result['skipped']}，失败 {result['failed']}")
    return {"code": 0, "msg": msg, "result": result}



@router.post("/admin/api/accounts/import")
async def import_account(request: Request, authorization: str | None = Header(default=None)):
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    body = await request.json()
    try:
        ok, msg = accounts.import_account(
            access_token=str(body.get("access_token") or ""),
            refresh_token=str(body.get("refresh_token") or ""),
            nick=str(body.get("nick") or "手动导入"),
            avatar=str(body.get("avatar") or ""),
            login_type=int(body.get("login_type") or 1),
            uin=str(body.get("uin") or ""),
            openid=str(body.get("openid") or ""),
            vuserid=str(body.get("vuserid") or ""),
            is_vip=int(body.get("is_vip") or 0),
            vip_type=int(body.get("vip_type") or 0),
            vip_expire_at=body.get("vip_expire_at"),
            expire_at=int(body.get("expire_at") or 0),
            guid=str(body.get("guid") or ""),
            qimei36=str(body.get("qimei36") or ""),
            qimei16=str(body.get("qimei16") or ""),
            devid=str(body.get("devid") or ""),
            device_model=str(body.get("device_model") or ""),
            platform=str(body.get("platform") or ""),
            sdtfrom=str(body.get("sdtfrom") or ""),
            force_rebind=bool(body.get("force_rebind") or body.get("rebind_identity")),
            remark=str(body.get("remark") or "手动导入"),
        )
    except ValueError as exc:
        return JSONResponse({"code": 400, "msg": str(exc)}, status_code=400)
    from .. import identity as ident_mod

    row = db.row("SELECT * FROM accounts WHERE access_token=? ORDER BY id DESC LIMIT 1",
                 (str(body.get("access_token") or ""),))
    return JSONResponse({
        "code": 0 if ok else 400,
        "msg": msg,
        "identity": ident_mod.public(accounts.identity_of(dict(row)) if row else {}),
    }, status_code=200 if ok else 400)


# ---------------------------------------------------------------------------
# 真实扫码登录：手机 QQ 扫**腾讯的二维码**（跨网络，不需要同一局域网）
# ---------------------------------------------------------------------------
def _incoming_login_ids(d: dict) -> set[str]:
    ti = d.get("third_info") if isinstance(d.get("third_info"), dict) else {}
    return {str(v) for v in (d.get("vuid"), ti.get("open_id")) if str(v or "")}


def _account_login_ids(row: dict) -> set[str]:
    return {str(row.get(k)) for k in ("vuserid", "uin", "openid") if str(row.get(k) or "")}


def _identity_for_existing(row: dict) -> dict:
    """原账号的完整设备信息（原样，不生成新 guid/qimei）。"""
    return login_identity.snapshot_identity(identity.for_account(dict(row)))


def _ensure_owner_alias(guid: str, owner: str) -> None:
    """把一个账号标识绑定到已确定设备；已有不同设备时抛 IdentityError。"""
    if not owner:
        return
    found = identity.get_by_owner(owner)
    if found:
        if str(found["guid"]) != str(guid):
            raise identity.IdentityError(
                f"账号 {owner} 已绑定设备 {found['guid']}，不能改用 {guid}")
        return
    identity.claim(str(guid), owner)


def _kmm_relogin_update(existing: dict, *, vsess: str, vref: str, exp: int, vuid: str,
                        ident: dict, nick: str, avatar: str, remark: str, source: str) -> None:
    """用新换到的 KMM 票据恢复原账号行；设备字段保持原值。"""
    now = db.now()
    access_exp = exp if exp > now else now + 7200
    db.execute(
        "UPDATE accounts SET access_token=?, vusession=?, refresh_token=?, vurefresh=?,"
        " expire_at=?, refresh_expire_at=?, last_refresh_at=?, last_error='',"
        " status=CASE WHEN status<0 THEN 1 ELSE status END, vuserid=?,"
        " nick=COALESCE(NULLIF(?,''), nick), avatar=COALESCE(NULLIF(?,''), avatar),"
        " remark=?, guid=?, devid=?, qimei=?, qimei16=?,"
        " device_model=?, platform=?, sdtfrom=?, credential_domain='app' WHERE id=?",
        (vsess, vsess, vref, vref, access_exp, now + 86400 * 30, now,
         vuid, nick, avatar, remark,
         ident["guid"], ident["devid"], ident["qimei36"], ident["qimei16"],
         ident.get("model") or "", ident.get("platform") or "",
         ident.get("sdtfrom") or "", existing["id"]))
    if existing.get("user_id"):
        db.execute(
            "UPDATE users SET vuserid=?,"
            " nick=COALESCE(NULLIF(?,''), nick), avatar=COALESCE(NULLIF(?,''), avatar)"
            " WHERE id=?", (vuid, nick, avatar, existing["user_id"]))
    try:
        security.adopt_tokens(
            existing["user_id"], vsess, vref, access_expire_at=access_exp,
            device={"device_id": ident["devid"], "guid": ident["guid"],
                    "sdtfrom": ident.get("sdtfrom"), "platform": ident.get("platform"),
                    "app_ver": ident.get("app_ver") or settings_service.app_version_code()},
            source=source)
    except Exception:  # noqa: BLE001
        pass


def _register_qq_qr_account(d: dict, *, remark: str = "手机 QQ 扫码登录（真实凭证）",
                            identity: dict | None = None,
                            account_id: int | None = None) -> tuple[int | None, str]:
    """把 anywhere_door 的登录响应落进账号池（同步部分：身份 + 用户 + 令牌 + 账号行）。

    * 同一个 vuid 再次扫码时不新增重复账号，而是**覆盖凭证**（重扫=续上登录态）；
    * 已有账号始终沿用原设备身份；指定重新登录时若扫成了另一个账号，拒绝落库；
    * 新账号使用传入的 `identity`（登录请求用的同一组），或按 owner 生成一次。
    """
    vuid = str(d.get("vuid") or "")
    vsess = str(d.get("vusession") or "")
    vref = str(d.get("vurefresh") or "")
    ti = d.get("third_info") or {}
    ui = d.get("user_info") or {}
    fvip = d.get("fvip_info") or {}
    openid = str(ti.get("open_id") or "")
    nick = str(ui.get("user_nick") or "")
    avatar = str(ui.get("user_head") or "")
    role = int(fvip.get("role") or 0) if isinstance(fvip, dict) else 0
    exp = int(d.get("vusession_expire_timestamp") or 0)
    if not (vuid and vsess):
        return None, "登录响应里没有 vuid/vusession"

    if account_id is not None:
        existing = accounts.get(int(account_id))
        if not existing:
            return None, f"待重新登录的账号 #{account_id} 已不存在"
        if not (_incoming_login_ids(d) & _account_login_ids(existing)):
            return None, "扫码登录的 QQ 账号与待重新登录账号不一致，未修改账号池；请使用原账号扫码"
    else:
        existing = db.row(
            "SELECT id FROM accounts WHERE login_type=1 AND (vuserid=? OR uin=?)"
            " ORDER BY id DESC LIMIT 1", (vuid, vuid))
        existing = accounts.get(int(existing["id"])) if existing else None

    owner = identity_mod.owner_for_ident(1, vuid or openid)
    try:
        if identity is not None:
            ident = login_identity.snapshot_identity(identity)
        elif existing:
            ident = _identity_for_existing(existing)
        else:
            ident = identity_mod.ensure(owner=owner, model="QQ 扫码设备",
                                        platform=PLATFORM_ANDROID, sdtfrom=SDTFROM_ANDROID)
        if existing:
            original = _identity_for_existing(existing)
            if ident["guid"] != original["guid"]:
                return None, (f"设备身份冲突：账号 #{existing['id']} 原设备码为 {original['guid']}，"
                              f"本次登录却使用 {ident['guid']}；已拒绝覆盖原设备信息")
            ident = original
        _ensure_owner_alias(ident["guid"], owner)
    except (identity_mod.IdentityError, login_identity.LoginIdentityError) as exc:
        return None, str(exc)
    except Exception as exc:  # noqa: BLE001  qimei 严格模式下可能失败
        return None, f"设备身份不可用：{type(exc).__name__}: {exc}"

    if existing:
        # 重扫：沿用同一行，换掉凭证（旧 vsession 已被上游作废，必须覆盖）。
        # 注意：不要用登录响应里的 fvip_info 覆盖 is_vip/vip_type —— 那个字段只表达
        # "家庭会员子账号"，普通 VIP 恒为空；会员等级由 profile.refresh() 用播放接口实测。
        _kmm_relogin_update(
            existing, vsess=vsess, vref=vref, exp=exp, vuid=vuid, ident=ident,
            nick=nick, avatar=avatar, remark=remark, source="qq-qr-rescan")
        return int(existing["id"]), "已使用原设备信息更新现有账号凭证"

    account_id, msg = accounts.register_external(
        login_type=1, ident=vuid, nick=nick or f"QQ{vuid}", avatar=avatar,
        access_token=vsess, refresh_token=vref, expire_at=exp,
        is_vip=1 if role else 0, vip_type=role,
        source="qr-qq-real", identity=ident, remark=remark, vusession=vsess,
    )
    if account_id:
        # register_from_user 的 INSERT 不带 vusession/vurefresh 列（历史原因），
        # 这里补齐语义字段；vuserid 必须是**真实 vuid**（手机端 Cookie/取流参数都用它）。
        db.execute(
            "UPDATE accounts SET vusession=?, vurefresh=?, vuserid=?,"
            " credential_domain='app' WHERE id=?",
            (vsess, vref, vuid, account_id))
        created = db.row("SELECT user_id FROM accounts WHERE id=?", (account_id,))
        if created and created.get("user_id"):
            db.execute(
                "UPDATE users SET vuserid=? WHERE id=?"
                " AND (vuserid IS NULL OR vuserid='' OR vuserid NOT GLOB '[0-9]*')",
                (vuid, created["user_id"]))
    return account_id, msg


def _register_phone_login_account(d: dict, *, phone: str, identity: dict | None = None,
                                  account_id: int | None = None,
                                  remark: str = "手机号验证码登录（真实凭证）") -> tuple[int | None, str]:
    """把验证码换票结果登记进账号池；同一手机号复用原账号与原设备。"""
    vuid = str(d.get("vuid") or "")
    vsess = str(d.get("vusession") or "")
    vref = str(d.get("vurefresh") or "")
    ui = d.get("user_info") or {}
    fvip = d.get("fvip_info") or {}
    nick = str(ui.get("user_nick") or "")
    avatar = str(ui.get("user_head") or "")
    role = int(fvip.get("role") or 0) if isinstance(fvip, dict) else 0
    exp = int(d.get("vusession_expire_timestamp") or 0)
    if not (vuid and vsess):
        return None, "登录响应里没有 vuid/vusession"
    existing = accounts.get(int(account_id)) if account_id is not None else login_identity.find_phone_account(phone)
    if account_id is not None and not existing:
        return None, f"待重新登录的账号 #{account_id} 已不存在"
    if existing and str(existing.get("phone") or "") and str(existing.get("phone")) != phone:
        return None, "手机号与待重新登录账号不一致，未修改账号池"
    owner = identity_mod.owner_for_ident(3, phone)
    try:
        if identity is not None:
            ident = login_identity.snapshot_identity(identity)
        elif existing:
            ident = _identity_for_existing(existing)
        else:
            ident = identity_mod.ensure(
                owner=owner, model="手机号登录设备",
                platform=login_identity.PROFILE_DEFAULTS[3]["platform"],
                sdtfrom=login_identity.PROFILE_DEFAULTS[3]["sdtfrom"])
        if existing:
            original = _identity_for_existing(existing)
            if ident["guid"] != original["guid"]:
                return None, (f"设备身份冲突：账号 #{existing['id']} 原设备码为 {original['guid']}，"
                              f"本次登录却使用 {ident['guid']}；已拒绝覆盖原设备信息")
            ident = original
        _ensure_owner_alias(ident["guid"], owner)
    except (identity_mod.IdentityError, login_identity.LoginIdentityError) as exc:
        return None, str(exc)
    except Exception as exc:  # noqa: BLE001
        return None, f"设备身份不可用：{type(exc).__name__}: {exc}"

    if existing:
        _kmm_relogin_update(
            existing, vsess=vsess, vref=vref, exp=exp, vuid=vuid, ident=ident,
            nick=nick, avatar=avatar, remark=remark, source="phone-code-relogin")
        if existing.get("user_id"):
            db.execute("UPDATE users SET phone=?, vuserid=? WHERE id=?",
                       (phone, vuid, existing["user_id"]))
        return int(existing["id"]), "已使用原设备信息更新现有手机号账号凭证"

    account_id, msg = accounts.register_external(
        login_type=3, ident=phone, nick=nick or f"手机用户{phone[-4:]}", avatar=avatar,
        access_token=vsess, refresh_token=vref, expire_at=exp,
        is_vip=1 if role else 0, vip_type=role,
        source="phone-code-real", identity=ident, remark=remark, vusession=vsess,
    )
    if account_id:
        db.execute(
            "UPDATE accounts SET vusession=?, vurefresh=?, vuserid=?,"
            " credential_domain='app' WHERE id=?", (vsess, vref, vuid, account_id))
        created = db.row("SELECT user_id FROM accounts WHERE id=?", (account_id,))
        if created and created.get("user_id"):
            db.execute("UPDATE users SET vuserid=?, phone=? WHERE id=?",
                       (vuid, phone, created["user_id"]))
    return account_id, msg


def _ensure_qq_device(uin: str) -> dict:
    """登录**前**按 QQ 号取/建设备身份（登录响应的 vuid 就是这个号，两者命中同一行）。"""
    from .. import identity as ident_mod
    from ..config import PLATFORM_ANDROID, SDTFROM_ANDROID

    ident = ident_mod.ensure(owner=ident_mod.owner_for_ident(1, uin),
                             model="QQ 扫码设备", platform=PLATFORM_ANDROID,
                             sdtfrom=SDTFROM_ANDROID)
    return dict(ident)


def _resolve_qq_login_identity(plan: dict, uin: str) -> tuple[dict, str]:
    """换票前确定设备：重新登录/已有账号一律使用原设备，新账号才生成或指定。"""
    plan = dict(plan or {})
    target = plan.get("target_account") if isinstance(plan.get("target_account"), dict) else {}
    ident_value = str(uin or (target or {}).get("vuserid") or (target or {}).get("uin") or "")
    owner = identity.owner_for_ident(1, ident_value) if ident_value else ""
    if plan.get("identity"):
        ident, source = login_identity.ensure_login_identity(plan, owner=owner)
        return ident, source
    if uin:
        found = db.row(
            "SELECT id FROM accounts WHERE login_type=1 AND (vuserid=? OR uin=?)"
            " ORDER BY id DESC LIMIT 1", (uin, uin))
        existing = accounts.get(int(found["id"])) if found else None
        if existing:
            original = _identity_for_existing(existing)
            requested = login_identity.normalize_device_code(plan.get("guid"))
            if plan.get("device_source") == "specified" and requested != original["guid"]:
                raise login_identity.LoginIdentityError(
                    f"账号 #{existing['id']} 已绑定原设备码 {original['guid']}，"
                    f"不能用 {requested} 重新扫码；请使用账号列表里的「重新扫码」或留空设备码",
                    status_code=409)
            frozen_plan = {**plan, "identity": original, "device_source": "original"}
            ident, _ = login_identity.ensure_login_identity(frozen_plan, owner=owner)
            return ident, "original"
    return login_identity.ensure_login_identity(plan, owner=owner)


async def _finish_qq_qr(sid: str) -> dict:
    """拿到 code → 换票 → 入池 → 回写会话状态（只执行一次）。"""
    from .. import applogin, qq_qr_login

    code = qq_qr_login.take_code(sid)
    if not code:
        return qq_qr_login.mark(sid, state="failed",
                                error="授权码已被使用或丢失，请重新出码") or {}
    # 设备身份要在**调用 Login 之前**定下来：RequestHead.device_info + sign_info.qimei36
    # 都取自它。真实客户端就是这么做的；少了它，上游不会把这次登录记进「登录设备管理」。
    snap_before = qq_qr_login.get(sid) or {}
    plan = qq_qr_login.context(sid)
    uin = str(snap_before.get("uin") or "")
    try:
        ident, device_source = await asyncio.to_thread(_resolve_qq_login_identity, plan, uin)
    except (login_identity.LoginIdentityError, identity.IdentityError) as exc:
        return qq_qr_login.mark(sid, state="failed", error=f"设备身份不可用：{exc}") or {}
    except Exception as exc:  # noqa: BLE001
        return qq_qr_login.mark(
            sid, state="failed", error=f"设备身份不可用：{type(exc).__name__}: {exc}") or {}
    device = dict(ident)
    # 会话展示的设备码以真正用于登录的为准（普通重扫已有账号会沿用原设备码）。
    qq_qr_login.mark(sid, device_code=device["guid"], device_source=device_source,
                     device=login_identity.public_device({"identity": ident}))
    res = await applogin.account_login(third_type=1, code=code, device=device)
    if not res.get("ok"):
        detail = {
            "http_status": res.get("http_status"),
            "trpc": res.get("trpc"),
            "body_hex": str(res.get("body_hex") or "")[:64],
        }
        return qq_qr_login.mark(
            sid, state="failed",
            error=f"授权码换票失败：{res.get('trpc_error_msg') or res.get('trpc_func_ret') or '上游拒绝'}"
                  f"（code={len(code)} 字符）",
            upstream=detail) or {}
    d = res.get("login_response") or {}
    account_id, msg = await asyncio.to_thread(
        _register_qq_qr_account, d, identity=ident, account_id=plan.get("account_id"))
    if account_id:
        # 会员等级：登录响应里的 fvip_info 只表达"家庭会员子账号"，普通 VIP 恒为空，
        # 所以这里用手机端播放接口实测（server/profile.py），失败不影响入池。
        await _refresh_profile_quietly(account_id)
        row = accounts.get(account_id) or {}
        snap = qq_qr_login.mark(sid, state="confirmed", account_id=account_id,
                                account=accounts.public(row), error="",
                                device_code=ident["guid"], device_source=device_source,
                                device=login_identity.public_device({"identity": ident}))
        try:
            db.execute(
                "INSERT INTO login_payloads(at,source,domain,ident,payload_json,tokens_json,"
                "account_id,note) VALUES(?,?,?,?,?,?,?,?)",
                (db.now(), "qq-qr-real", "app", str(d.get("vuid") or ""),
                 json.dumps({"vuid": d.get("vuid"), "third_info": d.get("third_info"),
                             "user_info": d.get("user_info"), "fvip_info": d.get("fvip_info"),
                             # 证据：这次登录有没有带设备身份（决定上游是否记录设备）
                             "device_info": ({k: device.get(k) for k in
                                              ("guid", "devid", "model", "qimei36")}
                                             if device else None)},
                            ensure_ascii=False),
                 json.dumps({"vusession": str(d.get("vusession") or "")[:24],
                             "vurefresh": bool(d.get("vurefresh"))}),
                 account_id, "手机 QQ 扫码登录（真实凭证）"))
        except Exception:  # noqa: BLE001
            pass
        return snap or {}
    return qq_qr_login.mark(sid, state="failed", error=f"入池失败：{msg}") or {}


async def _refresh_profile_quietly(account_id: int) -> dict:
    """探测会员权益；失败只记日志，不打断登录流程。"""
    from .. import profile

    try:
        return await profile.refresh(account_id)
    except Exception as exc:  # noqa: BLE001
        db.execute("UPDATE accounts SET last_error=? WHERE id=?",
                   (f"权益探测异常：{type(exc).__name__}: {exc}"[:300], account_id))
        return {"ok": False, "msg": str(exc)}


@router.post("/admin/api/qr/qq/import-code")
async def qq_import_code(request: Request, authorization: str | None = Header(default=None)):
    """外部浏览器拿到的一次性 `code` → 换票入池。

    用途：在浏览器/真机里完成 QQ 扫码（最贴近 App 行为），把 `auth://tauth.qq.com/?code=…`
    里的 code 交给服务端换票；服务端用与扫码同一套流程（设备身份 + 入池 + 权益探测）。
    """
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    from .. import applogin

    try:
        body = await request.json()
    except Exception:
        body = {}
    code = str(body.get("code") or "").strip()
    if not code:
        return JSONResponse({"code": 400, "msg": "缺少 code"}, status_code=400)

    uin = str(body.get("uin") or "").strip()
    if uin and not uin.isdigit():
        uin = ""
    try:
        plan = await asyncio.to_thread(
            login_identity.prepare_scan_plan, login_identity.LOGIN_TYPE_QQ, body)
        ident, device_source = await asyncio.to_thread(_resolve_qq_login_identity, plan, uin)
    except login_identity.LoginIdentityError as exc:
        return JSONResponse({"code": exc.code, "msg": str(exc)}, status_code=exc.status_code)
    device = dict(ident)
    res = await applogin.account_login(third_type=1, code=code, device=device)
    if not res.get("ok"):
        return JSONResponse({
            "code": 5001,
            "msg": "code 换票失败",
            "http_status": res.get("http_status"),
            "trpc": res.get("trpc"),
            "detail": str(res.get("trpc_error_msg") or "")[:200],
        }, status_code=502)
    d = res.get("login_response") or {}
    account_id, msg = await asyncio.to_thread(
        _register_qq_qr_account, d, identity=ident, account_id=plan.get("account_id"))
    if not account_id:
        return JSONResponse({"code": 409, "msg": msg}, status_code=409)
    await _refresh_profile_quietly(account_id)
    row = accounts.get(account_id) or {}
    return {
        "code": 0,
        "msg": f"登录成功：{accounts.public(row).get('vip_label')}",
        "account_id": account_id,
        "account": accounts.public(row),
        "device_code": ident["guid"], "device_source": device_source,
        "relogin": bool(plan.get("account_id")),
        "login": {"vuid": d.get("vuid"), "user_info": d.get("user_info"),
                  "expire_at": d.get("vusession_expire_timestamp"),
                  "has_vurefresh": bool(d.get("vurefresh")),
                  "device": bool(device)},
    }


@router.post("/admin/api/qr/qq/start")
async def qq_real_start(request: Request, authorization: str | None = Header(default=None)):
    """出码：返回腾讯签发的二维码 PNG（data URL）+ 会话 id。

    二维码内容由腾讯生成，手机 QQ 在**任何网络**扫码都能完成登录。
    body 可选：
      * `device_code` / `guid`：指定 32 位设备码；不传则系统生成；
      * `account_id`：账号池里过期/失效的 QQ 账号，重新扫码时固定沿用其原设备信息。
    """
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        return JSONResponse({"code": 400, "msg": "请求体必须是 JSON 对象"}, status_code=400)
    try:
        plan = await asyncio.to_thread(login_identity.prepare_scan_plan,
                                       login_identity.LOGIN_TYPE_QQ, body)
    except login_identity.LoginIdentityError as exc:
        return JSONResponse({"code": exc.code, "msg": str(exc)}, status_code=exc.status_code)
    plan["device"] = login_identity.public_device(plan)
    try:
        session = await asyncio.to_thread(qq_qr_login.start,
                                          ip=(request.client.host if request.client else ""),
                                          ua=request.headers.get("user-agent", ""),
                                          login_context=plan)
    except RuntimeError as exc:
        return JSONResponse({"code": 502, "msg": str(exc)}, status_code=502)
    return {"code": 0, "msg": "ok", "session": session}


@router.get("/admin/api/qr/qq/{sid}")
async def qq_real_poll(sid: str, authorization: str | None = Header(default=None)):
    """轮询扫码状态；扫到并确认后自动换票、入池，返回账号摘要。"""
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    snapshot = await asyncio.to_thread(qq_qr_login.poll, sid)
    if not snapshot:
        return JSONResponse({"code": 404, "msg": "二维码会话不存在或已过期，请重新生成"},
                            status_code=404)
    if snapshot.get("state") == "confirmed" and not snapshot.get("account_id"):
        snapshot = await _finish_qq_qr(sid)
    return {"code": 0, "msg": "ok", "session": snapshot}


@router.post("/admin/api/qr/qq/{sid}/cancel")
async def qq_real_cancel(sid: str, authorization: str | None = Header(default=None)):
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    snapshot = await asyncio.to_thread(qq_qr_login.cancel, sid)
    if not snapshot:
        return JSONResponse({"code": 404, "msg": "二维码会话不存在"}, status_code=404)
    return {"code": 0, "msg": "已取消", "session": snapshot}


# ---------------------------------------------------------------------------
# 客户端方式登录（真实协议）：QQ / 微信 / 手机号 / 原始票据
# ---------------------------------------------------------------------------
def _login_identity(body: dict, login_type: int = 1):
    """从请求里取/建设备身份，返回 `(dev_info, identity)`。

    设备身份只允许生成一次：必须提供 guid 或 owner/uin/openid，否则报错，
    避免每次登录随机新 guid 把官方设备列表刷成很多台。
    owner 与 `accounts.register_external()` 使用同一套 `login:<类型>:<身份>` 键。
    """
    from .. import identity, tvlogin
    from ..config import PLATFORM_ANDROID

    dev_info = body.get("dev_info") or {}
    owner = str(body.get("owner") or body.get("uin") or body.get("openid")
                or body.get("vuserid") or body.get("phone")
                or body.get("ident") or "").strip()
    guid = str(body.get("guid") or dev_info.get("guid") or "").strip()
    if not owner and not guid:
        raise ValueError(
            "需要 guid 或 owner/uin/openid：设备身份只生成一次，"
            "不能每次登录随机换 guid（会污染官方设备列表并触发风控）")
    owner_key = identity.owner_for_ident(login_type, owner) if owner else ""
    ident = identity.ensure(
        owner=owner_key,
        guid=guid,
        qimei36=str(body.get("qimei36") or dev_info.get("qimei36") or ""),
        qimei16=str(body.get("qimei16") or ""),
        devid=str(body.get("devid") or dev_info.get("devid") or ""),
        model=str(body.get("device_model") or ""),
        platform=str(body.get("platform") or dev_info.get("plat_type") or PLATFORM_ANDROID),
        sdtfrom=str(body.get("sdtfrom") or ""),
        force_qimei=bool(body.get("force_qimei") or dev_info.get("force_qimei")),
    )
    dev = tvlogin.make_dev(
        ident["guid"], ident["qimei36"], ident["devid"],
        plat_type=int(dev_info.get("plat_type") or body.get("plat_type") or PLATFORM_ANDROID),
        model=ident.get("model") or "", os_ver=ident.get("os_ver") or "",
    )
    return dev, ident


def _profile_from_login(res: dict) -> tuple[str, str]:
    """从登录响应里取昵称/头像：QQ 侧票据优先，KMM user_info 兜底。"""
    qq = res.get("qquser_token_info") or {}
    wx = res.get("wxuser_token_info") or {}
    uti = res.get("user_token_info") or {}
    kmm_user = res.get("user_info") or {}
    nick = str(qq.get("qq_nick_name") or wx.get("wx_nick_name") or uti.get("nick_name")
               or kmm_user.get("user_nick") or "")
    avatar = str(qq.get("qq_faceimage_url") or wx.get("wx_faceimage_url")
                 or uti.get("faceimage_url") or kmm_user.get("user_head") or "")
    return nick, avatar


async def _finish_login(res: dict, body: dict, source: str, ident_hint: str = "",
                        identity: dict | None = None,
                        account_id: int | None = None) -> JSONResponse:
    """把 tvlogin 的结果落库；失败时原样返回上游状态，便于排障。

    `identity` 必须就是本次登录 `dev_info` 用的那组身份 —— 登录与落库不能是两台设备。
    """
    if not res.get("ok"):
        return JSONResponse(
            {
                "code": 5001,
                "msg": "登录未成功（上游未签发视频侧令牌）",
                "upstream": {k: v for k, v in res.items() if k != "raw"},
                "hint": "需要有效的 QQ/微信授权票据与对应 appid；或使用 /admin/api/accounts/import 直接导入已有票据",
            },
            status_code=502,
        )
    from .. import accounts as acc_svc, identity as ident_mod

    ident = str(res.get("uin") or res.get("openid") or ident_hint or "")
    if identity and ident:
        # 同一台设备可能先被 openid 命中、后被 uin 命中：都作为 owner 别名，
        # 保证换标识登录仍复用同一台设备；若账号已有另一台设备则拒绝。
        try:
            identity = ident_mod.claim(
                identity["guid"],
                ident_mod.owner_for_ident(int(res.get("login_type") or 1), ident),
            )
        except ident_mod.IdentityError as exc:
            return JSONResponse({"code": 409, "msg": str(exc)}, status_code=409)
    if account_id is not None:
        existing = acc_svc.get(int(account_id))
        if not existing:
            return JSONResponse({"code": 404, "msg": f"待重新登录的账号 #{account_id} 已不存在"}, status_code=404)
        incoming = {str(v) for v in (res.get("uin"), res.get("openid"), res.get("vuser")) if str(v or "")}
        if not (incoming & _account_login_ids(existing)):
            return JSONResponse(
                {"code": 409, "msg": "登录的账号与待重新登录账号不一致，未修改账号池；请使用原账号登录"},
                status_code=409)
        ident_row = identity or {}
        original = _identity_for_existing(existing)
        if ident_row and str(ident_row.get("guid") or "") != original["guid"]:
            return JSONResponse(
                {"code": 409, "msg": "本次登录设备与原账号设备不一致，未修改账号池"}, status_code=409)
        ident_row = original
        now = db.now()
        expire_at = int(res.get("expire_at") or 0) or now + 7200
        refresh_expire_at = max(now + 86400 * 30, expire_at + 86400)
        db.execute(
            "UPDATE accounts SET access_token=?, refresh_token=?, expire_at=?, refresh_expire_at=?,"
            " last_refresh_at=?, last_error='', status=CASE WHEN status<0 THEN 1 ELSE status END,"
            " uin=COALESCE(NULLIF(?,''), uin), openid=COALESCE(NULLIF(?,''), openid),"
            " nick=COALESCE(NULLIF(?,''), nick), avatar=COALESCE(NULLIF(?,''), avatar),"
            " guid=?, devid=?, qimei=?, qimei16=?, device_model=?, platform=?, sdtfrom=? WHERE id=?",
            (str(res.get("access_token") or ""), str(res.get("refresh_token") or ""),
             expire_at, refresh_expire_at, now, str(res.get("uin") or ""),
             str(res.get("openid") or ""), str(res.get("nick") or ""),
             str(res.get("avatar") or ""), ident_row["guid"], ident_row["devid"],
             ident_row["qimei36"], ident_row["qimei16"], ident_row.get("model") or "",
             ident_row.get("platform") or "", ident_row.get("sdtfrom") or "", existing["id"]))
        try:
            security.adopt_tokens(
                existing["user_id"], str(res.get("access_token") or ""),
                str(res.get("refresh_token") or ""), access_expire_at=expire_at,
                refresh_expire_at=refresh_expire_at,
                device={"device_id": ident_row["devid"], "guid": ident_row["guid"],
                        "sdtfrom": ident_row.get("sdtfrom"), "platform": ident_row.get("platform"),
                        "app_ver": ident_row.get("app_ver") or settings_service.app_version_code()},
                source=source + "-relogin")
        except Exception:  # noqa: BLE001
            pass
        return JSONResponse({
            "code": 0, "msg": "已使用原设备信息恢复登录", "account_id": int(account_id),
            "identity": ident_mod.public(ident_row), "relogin": True,
            "login": {k: v for k, v in res.items() if k != "raw"}, "upstream_ok": True,
        })

    account_id, msg = acc_svc.register_external(
        login_type=int(res.get("login_type") or 1),
        ident=ident,
        nick=str(res.get("nick") or ""),
        avatar=str(res.get("avatar") or ""),
        access_token=str(res.get("access_token") or ""),
        refresh_token=str(res.get("refresh_token") or ""),
        expire_at=int(res.get("expire_at") or 0),
        is_vip=int(body.get("is_vip") or 0),
        vip_type=int(body.get("vip_type") or 0),
        source=source,
        identity=identity,
        remark=f"客户端登录（{source}）",
    )
    return JSONResponse({
        "code": 0 if account_id else 409,
        "msg": msg,
        "account_id": account_id,
        "identity": ident_mod.public(identity or {}),
        "login": {k: v for k, v in res.items() if k != "raw"},
        "upstream_ok": True,
    }, status_code=200 if account_id else 409)


@router.post("/admin/api/accounts/login/qq")
async def login_qq(request: Request, authorization: str | None = Header(default=None)):
    """按客户端方式：QQ access_token + openid → AuthCenter/Login。"""
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    from .. import tvlogin

    body = await request.json()
    at = str(body.get("access_token") or "")
    if not at:
        return JSONResponse({"code": 400, "msg": "需要 access_token（QQ 授权得到的）"}, status_code=400)
    try:
        dev, ident = _login_identity(body, 1)
    except ValueError as exc:
        return JSONResponse({"code": 400, "msg": str(exc)}, status_code=400)
    # uin 必须是数字 QQ 号；QQ 互联只回 openid（十六进制），不能当 uin
    uin = body.get("uin") or 0
    if isinstance(uin, str) and not uin.isdigit():
        uin = 0
    token = tvlogin.make_token(
        int(body.get("token_key_type") or 1), at, uin=uin,
        appid=str(body.get("appid") or "101795054"),
        tokenid=str(body.get("openid") or ""), refresh_value=str(body.get("refresh_token") or ""),
    )
    res = await tvlogin.login([token], dev, live=bool(body.get("live", True)))
    return await _finish_login(res, body, "client-login-qq",
                               str(body.get("openid") or ""), identity=ident)


@router.post("/admin/api/accounts/login/qqcode")
async def login_qqcode(request: Request, authorization: str | None = Header(default=None)):
    """QQ 扫码 code 流程：code → AuthCenter QQ_CODE(11) → 完整账号（含 refresh/vurefresh）。

    子代理已验证：假码时服务端返回 QQ 的 `100005 param code is wrong or lost`，
    说明路径/schema/头全对，只差真码。
    """
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    from .. import identity as ident_mod, qq_code_login

    body = await request.json()
    code = str(body.get("code") or "").strip()
    if not code:
        return JSONResponse({"code": 400, "msg": "需要 code"}, status_code=400)
    try:
        dev, ident = _login_identity(body, 1)
    except ValueError as exc:
        return JSONResponse({"code": 400, "msg": str(exc)}, status_code=400)
    res = await qq_code_login.complete(
        code, appid=str(body.get("app_id") or "101795054"), dev=dev)
    if not res.get("ok"):
        return JSONResponse({"code": 5001, "msg": "code 换票失败", "result": _jsonable(res)}, status_code=502)

    inner = res.get("inner_token") or res.get("vusession") or {}
    if not isinstance(inner, dict):
        inner = {}
    vuid = str(res.get("vuid") or inner.get("vuid") or inner.get("vuser") or "")
    vsess = str(res.get("vusession") or inner.get("vusession") or inner.get("vsession_key") or "")
    vref = str(res.get("vurefresh") or inner.get("vurefresh") or "")
    nick, avatar = _profile_from_login(res)
    fvip = res.get("fvip_info") or {}
    vip_role = int(fvip.get("role") or 0) if isinstance(fvip, dict) else 0
    if vuid:
        try:
            ident = ident_mod.claim(
                ident["guid"], ident_mod.owner_for_ident(1, vuid))
        except ident_mod.IdentityError as exc:
            return JSONResponse({"code": 409, "msg": str(exc)}, status_code=409)

    account_id = None
    if vuid and vsess:
        account_id, msg = accounts.register_external(
            login_type=1, ident=vuid, nick=nick or "QQ扫码账号",
            avatar=avatar,
            access_token=vsess, refresh_token=vref,
            expire_at=int(res.get("expire_time") or 0),
            is_vip=1 if vip_role else 0, vip_type=vip_role,
            source="qq-code", identity=ident,
            remark="QQ 扫码 code 流程（完整登录）", vusession=vsess,
        )
        if account_id:
            db.execute("UPDATE accounts SET credential_domain='app', vuserid=?, vurefresh=? WHERE id=?",
                       (vuid, vref, account_id))
    try:
        db.execute(
            "INSERT INTO login_payloads(at,source,domain,ident,payload_json,tokens_json,account_id,note)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (db.now(), "qq-code", "app", vuid, json.dumps(_jsonable(res), ensure_ascii=False),
             json.dumps({"vusession": vsess[:24], "vurefresh": bool(vref)}), account_id,
             "QQ 扫码 code 流程"),
        )
    except Exception:
        pass
    return {"code": 0 if account_id else 409, "msg": "ok" if account_id else "未取到 vuid/vusession",
            "account_id": account_id, "vuid": vuid, "has_refresh": bool(vref),
            "identity": ident_mod.public(ident),
            "fvip_info": fvip, "result": _jsonable(res)}


def _jsonable(o):
    if isinstance(o, bytes):
        return o.hex()[:64]
    if isinstance(o, dict):
        return {k: _jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_jsonable(v) for v in o]
    return o


@router.post("/admin/api/accounts/login/wx")
async def login_wx(request: Request, authorization: str | None = Header(default=None)):
    """按客户端方式：微信 code → AuthCenter/Login（WX_CODE）。"""
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    from .. import tvlogin

    body = await request.json()
    code = str(body.get("code") or "")
    if not code:
        return JSONResponse({"code": 400, "msg": "需要微信授权 code"}, status_code=400)
    try:
        dev, ident = _login_identity(body, 2)
    except ValueError as exc:
        return JSONResponse({"code": 400, "msg": str(exc)}, status_code=400)
    token = tvlogin.make_token(
        24, code, appid=str(body.get("appid") or ""), third_appid=str(body.get("appid") or ""),
    )
    res = await tvlogin.login([token], dev, live=bool(body.get("live", True)))
    return await _finish_login(res, body, "client-login-wx", identity=ident)


@router.post("/admin/api/accounts/login/phone/send-code")
@router.post("/admin/api/accounts/login/phone/send")
@router.post("/admin/api/accounts/login/phone/sms")
async def send_phone_login_code(request: Request, authorization: str | None = Header(default=None)):
    """验证码登录第一步：向手机号发送腾讯验证码，并固定本次登录的设备信息。

    body：`{phone, area_code?="86", device_code?, account_id?,
            captcha_ticket, captcha_code}`。
    不指定设备码时系统生成；传 `account_id` 时使用该账号原来的整组设备信息。

    官方 App 9.04.90 在发码前强制完成腾讯图形验证码（防刷防水墙）：管理端先调用
    TCaptcha SDK，成功回调给出 ticket 与 randstr，再分别作为 captcha_ticket /
    captcha_code 提交。缺少它们时官方客户端根本不会发请求，复刻端也不应把空票据
    发给上游（上游只会返回 -1004「网络异常」）。
    """
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        return JSONResponse({"code": 400, "msg": "请求体必须是 JSON 对象"}, status_code=400)
    captcha_ticket = str(body.get("captcha_ticket") or body.get("captchaTicket") or "").strip()
    captcha_code = str(body.get("captcha_code") or body.get("captchaCode")
                       or body.get("randstr") or "").strip()
    if not captcha_ticket or not captcha_code:
        return JSONResponse({
            "code": 4281, "msg": "请先完成图形验证码", "captcha_required": True,
            "captcha_appid": phone_login.PHONE_CAPTCHA_APPID,
        }, status_code=428)
    if (len(captcha_ticket) > 4096 or len(captcha_code) > 128
            or any(ch in captcha_ticket or ch in captcha_code for ch in "\r\n\0;")):
        return JSONResponse({"code": 4001, "msg": "图形验证码票据格式不正确，请刷新后重试"},
                            status_code=400)
    try:
        area = login_identity.normalize_area_code(body.get("area_code") or body.get("areaCode"))
        phone = login_identity.normalize_phone(body.get("phone"), area_code=area)
        plan = await asyncio.to_thread(
            login_identity.prepare_phone_plan, body, phone=phone, area_code=area)
        ident = login_identity.snapshot_identity(plan.get("identity"))
    except login_identity.LoginIdentityError as exc:
        return JSONResponse({"code": exc.code, "msg": str(exc)}, status_code=exc.status_code)
    plan["device"] = login_identity.public_device({"identity": ident})
    try:
        sent = await phone_login.send_code(
            phone, area_code=area, device=ident,
            captcha_ticket=captcha_ticket, captcha_code=captcha_code)
    except phone_login.PhoneLoginError as exc:
        return JSONResponse({"code": 5021, "msg": str(exc)}, status_code=502)
    if not sent.get("ok"):
        reason = str(sent.get("msg") or f"上游返回 ret={sent.get('ret')}")
        status = 429 if any(word in reason for word in ("频繁", "上限", "限流")) else 502
        return JSONResponse({
            "code": 5021, "msg": f"验证码发送失败：{reason}",
            "upstream": {"ret": sent.get("ret"), "http_status": sent.get("http_status"),
                         "raw": sent.get("raw") or ""},
        }, status_code=status)
    challenge = phone_login.create_challenge(phone, plan)
    delivery = str(sent.get("delivery_status") or ("confirmed" if sent.get("ok") else "rejected"))
    unconfirmed = delivery == "unconfirmed"
    return {
        "code": 0,
        "msg": ("验证码请求已受理，请查收手机短信" if unconfirmed else "验证码已发送，请查收手机短信"),
        "delivery_status": delivery,
        "delivery_confirmed": not unconfirmed,
        "delivery_notice": (
            "上游返回“网络异常，请稍后重试”（ret=-1004），但该接口在验证码已实际下发时"
            "也可能返回此通用提示。请直接查收短信并输入验证码；若未收到，请稍后重试。"
            if unconfirmed else ""),
        "upstream": {"ret": sent.get("ret"), "http_status": sent.get("http_status"),
                     "msg": sent.get("msg") or "", "raw": sent.get("raw") or ""},
        **challenge,
        "phone": phone, "area_code": area,
        "device_code": ident["guid"], "guid": ident["guid"], "device_source": plan.get("device_source"),
        "relogin_account_id": plan.get("account_id"),
        "target_account": plan.get("target_account"),
        "device": plan["device"],
        "note": "验证码只由腾讯发送到手机；服务端不保存、不回显验证码。",
    }


@router.post("/admin/api/accounts/login/phone")
async def login_phone(request: Request, authorization: str | None = Header(default=None)):
    """验证码登录第二步：手机号 + 短信验证码 → anywhere_door.Account/Login。

    body：`{phone, verify_code, challenge_id?, area_code?, device_code?, account_id?}`。
    推荐先调用 `send-code` 并把返回的 `challenge_id` 一并提交，确保短信下发、换票、
    落库三段使用同一组设备身份。成功换到的 vusession/vurefresh 直接进入账号池。
    """
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        return JSONResponse({"code": 400, "msg": "请求体必须是 JSON 对象"}, status_code=400)
    code = str(body.get("verify_code") or body.get("verification_code") or body.get("code") or "").strip()
    if not code:
        return JSONResponse({"code": 400, "msg": "需要 phone 与 verify_code"}, status_code=400)
    try:
        area = login_identity.normalize_area_code(body.get("area_code") or body.get("areaCode"))
        phone = login_identity.normalize_phone(body.get("phone"), area_code=area)
        cid = str(body.get("challenge_id") or body.get("challengeId") or "").strip()
        if cid:
            saved = phone_login.get_challenge(cid)
            if not saved:
                return JSONResponse(
                    {"code": 4091, "msg": "验证码会话不存在或已过期，请重新获取验证码"}, status_code=409)
            if str(saved.get("phone") or "") != phone:
                return JSONResponse(
                    {"code": 4092, "msg": "手机号与本次验证码会话不一致，请重新获取验证码"}, status_code=409)
            plan = saved["plan"]
            body_aid = login_identity.requested_account_id(body)
            if body_aid is not None and plan.get("account_id") and body_aid != int(plan["account_id"]):
                return JSONResponse(
                    {"code": 4093, "msg": "重新登录账号与验证码会话不一致，请重新获取验证码"}, status_code=409)
            body_code = login_identity.requested_device_code(body)
            if body_code and body_code != str(plan.get("guid") or ""):
                return JSONResponse(
                    {"code": 4094, "msg": "设备码与验证码会话不一致，请重新获取验证码"}, status_code=409)
        else:
            plan = await asyncio.to_thread(
                login_identity.prepare_phone_plan, body, phone=phone, area_code=area)
    except login_identity.LoginIdentityError as exc:
        return JSONResponse({"code": exc.code, "msg": str(exc)}, status_code=exc.status_code)
    try:
        ident, device_source = await asyncio.to_thread(
            login_identity.ensure_login_identity, plan,
            owner=identity.owner_for_ident(login_identity.LOGIN_TYPE_PHONE, phone))
    except login_identity.LoginIdentityError as exc:
        return JSONResponse({"code": exc.code, "msg": str(exc)}, status_code=exc.status_code)
    try:
        res = await applogin.account_phone_login(
            phone, code, area_code=area, device=dict(ident))
    except Exception as exc:  # noqa: BLE001
        if cid:
            phone_login.finish_challenge(cid, ok=False)
        return JSONResponse(
            {"code": 5021, "msg": f"验证码登录请求失败：{type(exc).__name__}: {exc}"}, status_code=502)
    if not res.get("ok"):
        if cid:
            phone_login.finish_challenge(cid, ok=False)
        upstream_msg = res.get("trpc_error_msg") or res.get("trpc_func_ret") or "上游拒绝"
        return JSONResponse({
            "code": 5001,
            "msg": f"验证码登录失败：{upstream_msg}",
            "upstream": {
                "http_status": res.get("http_status"), "trpc": res.get("trpc"),
                "body_hex": str(res.get("body_hex") or "")[:64],
            },
        }, status_code=502)
    d = res.get("login_response") or {}
    account_id, msg = await asyncio.to_thread(
        _register_phone_login_account, d, phone=phone, identity=ident,
        account_id=plan.get("account_id"))
    if not account_id:
        if cid:
            phone_login.finish_challenge(cid, ok=False)
        return JSONResponse({"code": 409, "msg": f"入池失败：{msg}"}, status_code=409)
    if cid:
        phone_login.finish_challenge(cid, ok=True)
    await _refresh_profile_quietly(account_id)
    row = accounts.get(account_id) or {}
    try:
        db.execute(
            "INSERT INTO login_payloads(at,source,domain,ident,payload_json,tokens_json,"
            "account_id,note) VALUES(?,?,?,?,?,?,?,?)",
            (db.now(), "phone-code-real", "app", str(d.get("vuid") or ""),
             json.dumps({"vuid": d.get("vuid"), "user_info": d.get("user_info"),
                         "fvip_info": d.get("fvip_info"),
                         "device_info": {k: ident.get(k) for k in
                                         ("guid", "devid", "model", "qimei36")}},
                        ensure_ascii=False),
             json.dumps({"vusession": str(d.get("vusession") or "")[:24],
                         "vurefresh": bool(d.get("vurefresh"))}),
             account_id, "手机号验证码登录（真实凭证）"))
    except Exception:  # noqa: BLE001
        pass
    acc = accounts.public(row)
    return {
        "code": 0, "msg": f"登录成功：{acc.get('vip_label') or '普通'}；{msg}",
        "account_id": account_id, "account": acc, "relogin": bool(plan.get("account_id")),
        "device_code": ident["guid"], "device_source": device_source,
        "identity": identity.public(ident, show_qimei=True),
        "login": {"vuid": d.get("vuid"), "user_info": d.get("user_info"),
                  "expire_at": d.get("vusession_expire_timestamp"),
                  "has_vurefresh": bool(d.get("vurefresh"))},
    }


@router.post("/admin/api/accounts/login/raw")
async def login_raw(request: Request, authorization: str | None = Header(default=None)):
    """完全原样：给定 LoginToken 列表，直接发真实请求（用于抓包对齐）。"""
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    from .. import tvlogin

    body = await request.json()
    tokens = body.get("login_token_list") or []
    if not isinstance(tokens, list) or not tokens:
        return JSONResponse({"code": 400, "msg": "login_token_list 不能为空"}, status_code=400)
    try:
        dev, ident = _login_identity(body, int(body.get("login_type") or 1))
    except ValueError as exc:
        return JSONResponse({"code": 400, "msg": str(exc)}, status_code=400)
    res = await tvlogin.login(tokens, dev, live=bool(body.get("live", True)))
    return await _finish_login(res, body, "client-login-raw", identity=ident)


@router.post("/admin/api/accounts/{account_id}/verify-live")
async def verify_live(account_id: int, request: Request, authorization: str | None = Header(default=None)):
    """用该账号**真打** vv.video.qq.com/getvinfo，返回上游原始结果。"""
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    from .. import tvlogin

    row = accounts.get(account_id)
    if not row:
        return JSONResponse({"code": 404, "msg": "账号不存在"}, status_code=404)
    try:
        body = await request.json()
    except Exception:
        body = {}
    vid = str(body.get("vid") or FREE_SAMPLE_VID)
    defn = str(body.get("defn") or "hd")
    res = await tvlogin.getvinfo_live(
        vid, defn, row.get("access_token") or "", row.get("guid") or "",
        qimei=row.get("qimei") or "")
    upstream = res.get("data") or {}
    return {
        "code": 0 if upstream.get("s") == "o" else 502,
        "msg": "上游返回成功" if upstream.get("s") == "o" else "上游返回失败/受限",
        "http_status": res.get("http_status"),
        "upstream": upstream,
        "account_id": account_id,
        "note": "这是直连 vv.video.qq.com 的原始响应；未带 ckey 时高清会被拒绝（em/msg 见上游）",
    }


# ---------------------------------------------------------------------------
# API Key
# ---------------------------------------------------------------------------
@router.get("/admin/api/apikeys")
async def list_keys(authorization: str | None = Header(default=None)):
    """API Key 列表。

    返回**完整 key**（供「客户端接入」下拉选择与一键复制）：本接口已在管理员鉴权之后，
    且 Key 由后台自己生成、在网关侧等价于"使用该账号池的凭证"；脱敏的 `masked` 仍保留，
    供表格窄列展示。若部署上不希望后台能看到明文，可设 TVK_MASK_APIKEY=1 只回脱敏值。
    """
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    rows = db.rows("SELECT * FROM api_keys ORDER BY id")
    hide = _os.getenv("TVK_MASK_APIKEY", "0").strip().lower() not in ("0", "false", "no", "off", "")
    for r in rows:
        raw = str(r.get("key") or "")
        r["masked"] = (raw[:10] + "…" + raw[-4:]) if len(raw) > 16 else raw
        if hide:
            r["key"] = r["masked"]
    return {"code": 0, "msg": "ok", "items": rows, "masked_only": hide}


@router.post("/admin/api/apikeys")
async def create_key(request: Request, authorization: str | None = Header(default=None)):
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    name = str(body.get("name") or "未命名 Key")[:60]
    quota = int(body.get("quota") or 0)
    key = "tvk_" + secrets.token_hex(16)
    db.execute(
        "INSERT INTO api_keys(name,key,status,quota,created_at,remark) VALUES(?,?,1,?,?,?)",
        (name, key, quota, db.now(), str(body.get("remark") or "")[:200]),
    )
    return {"code": 0, "msg": "ok", "key": key, "note": "完整 Key 只在此处返回一次，请立即保存"}


@router.post("/admin/api/apikeys/{key_id}/toggle")
async def toggle_key(key_id: int, authorization: str | None = Header(default=None)):
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    row = db.row("SELECT * FROM api_keys WHERE id=?", (key_id,))
    if not row:
        return JSONResponse({"code": 404, "msg": "Key 不存在"}, status_code=404)
    new = 0 if row["status"] else 1
    db.execute("UPDATE api_keys SET status=? WHERE id=?", (new, key_id))
    return {"code": 0, "msg": "已" + ("启用" if new else "停用")}


@router.delete("/admin/api/apikeys/{key_id}")
async def delete_key(key_id: int, authorization: str | None = Header(default=None)):
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    db.execute("DELETE FROM api_keys WHERE id=?", (key_id,))
    return {"code": 0, "msg": "已删除"}


# ---------------------------------------------------------------------------
# 网关日志 / 状态
# ---------------------------------------------------------------------------
@router.get("/admin/api/gateway/logs")
async def gateway_logs(limit: int = 50, status: str = "", authorization: str | None = Header(default=None)):
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    limit = max(1, min(limit, 200))
    if status:
        rows = db.rows("SELECT * FROM gateway_logs WHERE status=? ORDER BY id DESC LIMIT ?", (status, limit))
    else:
        rows = db.rows("SELECT * FROM gateway_logs ORDER BY id DESC LIMIT ?", (limit,))
    total = db.row("SELECT COUNT(*) c FROM gateway_logs")["c"]
    success = db.row("SELECT COUNT(*) c FROM gateway_logs WHERE status='success'")["c"]
    avg = db.row("SELECT AVG(cost_ms) a FROM gateway_logs WHERE status='success'")
    return {
        "code": 0,
        "msg": "ok",
        "stats": {"total": total, "success": success, "avg_ms": int((avg or {}).get("a") or 0)},
        "items": rows,
    }


@router.get("/admin/api/gateway/accounts-options")
async def accounts_options(authorization: str | None = Header(default=None)):
    if isinstance(await require_admin(authorization), JSONResponse):
        return JSONResponse({"code": 401, "msg": "管理员未登录"}, status_code=401)
    return {
        "code": 0,
        "msg": "ok",
        "strategies": [
            {"key": "vip_first", "label": "会员优先", "desc": "默认：账号等级优先，同级选近 24 小时成功率高的；无有效样本按 100% 参与选号，低于 30% 不参与解析"},
            {"key": "round_robin", "label": "轮询", "desc": "同样先比账号等级和成功率；两者相同时，较久未使用的账号优先"},
            {"key": "least_fail", "label": "最稳", "desc": "同样先比账号等级和成功率；两者相同时，同期账号失败次数少的优先"},
        ],
        "defns": [
            {"value": "sd", "label": "标清 480P", "vip": False},
            {"value": "hd", "label": "高清 720P", "vip": False},
            {"value": "shd", "label": "超清 1080P", "vip": True},
            {"value": "fhd", "label": "蓝光 1080P", "vip": True},
            {"value": "uhd", "label": "臻彩 4K", "vip": True},
        ],
    }
