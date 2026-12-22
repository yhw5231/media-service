"""积分、订阅套餐、可配置使用次数兑换码的管理端与用户端 API。"""
from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse

from .. import appusers, membership
from .admin import require_admin
from .appusers import _body, _err, _require_user

router = APIRouter()


def _result(fn, key: str = "data", message: str = "ok"):
    try:
        value = fn()
        return {"code": 0, "msg": message, key: value}
    except ValueError as exc:
        return _err(str(exc))


@router.get("/admin/api/subscription-plans")
async def admin_plans(authorization: str | None = Header(default=None)):
    actor = await require_admin(authorization)
    if isinstance(actor, JSONResponse):
        return actor
    return {"code": 0, "items": membership.list_plans(admin=True)}


@router.post("/admin/api/subscription-plans")
async def admin_create_plan(request: Request, authorization: str | None = Header(default=None)):
    actor = await require_admin(authorization)
    if isinstance(actor, JSONResponse):
        return actor
    body = await _body(request)
    return _result(lambda: membership.save_plan(body), "plan", "套餐已创建")


@router.patch("/admin/api/subscription-plans/{plan_id}")
async def admin_update_plan(plan_id: int, request: Request, authorization: str | None = Header(default=None)):
    actor = await require_admin(authorization)
    if isinstance(actor, JSONResponse):
        return actor
    body = await _body(request)
    return _result(lambda: membership.save_plan(body, plan_id), "plan", "套餐已更新")


@router.post("/admin/api/app-users/{user_id}/points")
async def admin_adjust_points(user_id: int, request: Request, authorization: str | None = Header(default=None)):
    actor = await require_admin(authorization)
    if isinstance(actor, JSONResponse):
        return actor
    body = await _body(request)
    return _result(lambda: membership.adjust_points(user_id, body, actor), "ledger", "积分已调整")


@router.post("/admin/api/app-users/{user_id}/subscriptions")
async def admin_grant_plan(user_id: int, request: Request, authorization: str | None = Header(default=None)):
    actor = await require_admin(authorization)
    if isinstance(actor, JSONResponse):
        return actor
    body = await _body(request)
    return _result(lambda: membership.subscribe(user_id, body, actor, grant=True), "subscription", "套餐已开通 / 续期")


@router.get("/admin/api/point-ledger")
async def admin_ledger(user_id: int | None = None, page: int = 1, size: int = 20,
                       authorization: str | None = Header(default=None)):
    actor = await require_admin(authorization)
    if isinstance(actor, JSONResponse):
        return actor
    return {"code": 0, **membership.history("point_ledger", user_id, page, size)}


@router.get("/admin/api/subscriptions")
async def admin_subscriptions(user_id: int | None = None, page: int = 1, size: int = 20,
                              authorization: str | None = Header(default=None)):
    actor = await require_admin(authorization)
    if isinstance(actor, JSONResponse):
        return actor
    return {"code": 0, **membership.history("user_subscriptions", user_id, page, size)}


@router.get("/admin/api/redemption-codes")
async def admin_codes(page: int = 1, size: int = 20, batch: str = "",
                      authorization: str | None = Header(default=None)):
    actor = await require_admin(authorization)
    if isinstance(actor, JSONResponse):
        return actor
    return {"code": 0, **membership.list_codes(page, size, batch)}


@router.post("/admin/api/redemption-codes")
async def admin_create_codes(request: Request, authorization: str | None = Header(default=None)):
    actor = await require_admin(authorization)
    if isinstance(actor, JSONResponse):
        return actor
    body = await _body(request)
    return _result(lambda: membership.create_codes(body, actor), "batch", "兑换码仅本次显示，请及时复制保存")


@router.post("/admin/api/redemption-codes/import")
async def admin_import_codes(request: Request, authorization: str | None = Header(default=None)):
    actor = await require_admin(authorization)
    if isinstance(actor, JSONResponse):
        return actor
    body = await _body(request)
    result = _result(lambda: membership.import_codes(body, actor), "import")
    if isinstance(result, JSONResponse):
        return result
    if result.get("code") == 0:
        count = result["import"]["imported"]
        result["msg"] = f"已导入 {count} 个兑换码" if count else "没有新增兑换码"
    return result


@router.patch("/admin/api/redemption-codes/{code_id}")
async def admin_code_status(code_id: int, request: Request, authorization: str | None = Header(default=None)):
    actor = await require_admin(authorization)
    if isinstance(actor, JSONResponse):
        return actor
    body = await _body(request)
    return _result(lambda: membership.set_code_status(code_id, body.get("status")), message="兑换码状态已更新")


@router.get("/api/v1/app/plans")
async def user_plans(request: Request):
    _user, _sess, deny = await _require_user(request, allow_expired=True)
    if deny:
        return deny
    return {"code": 0, "items": membership.list_plans()}


@router.get("/api/v1/app/wallet")
async def user_wallet(request: Request, page: int = 1, size: int = 20):
    user, _sess, deny = await _require_user(request, allow_expired=True)
    if deny:
        return deny
    return {"code": 0, "points": user["points"], **membership.history("point_ledger", user["id"], page, size)}


@router.get("/api/v1/app/subscriptions")
async def user_subscriptions(request: Request, page: int = 1, size: int = 20):
    user, _sess, deny = await _require_user(request, allow_expired=True)
    if deny:
        return deny
    return {"code": 0, "subscription": membership.current_subscription(user),
            **membership.history("user_subscriptions", user["id"], page, size)}


@router.post("/api/v1/app/subscriptions")
async def user_purchase(request: Request):
    user, _sess, deny = await _require_user(request, allow_expired=True)
    if deny:
        return deny
    body = await _body(request)
    return _result(lambda: membership.subscribe(user["id"], body, user["username"]), "subscription", "套餐购买成功")


@router.post("/api/v1/app/redeem")
async def user_redeem(request: Request):
    user, _sess, deny = await _require_user(request, allow_expired=True)
    if deny:
        return deny
    body = await _body(request)
    try:
        result = membership.redeem(user["id"], body.get("code"))
    except ValueError as exc:
        return _err(str(exc))
    message = "兑换成功"
    warnings = result.get("warnings") or []
    if warnings:
        message += "；" + "；".join(warnings)
    return {"code": 0, "msg": message, "data": result}
