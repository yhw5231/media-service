"""Public version checks and administrator release configuration."""
from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse

from .. import client_updates
from .admin import require_admin
from .appusers import _body, _err

router = APIRouter()


@router.get("/admin/api/client-updates")
async def list_client_updates(authorization: str | None = Header(default=None)):
    deny = await require_admin(authorization)
    if isinstance(deny, JSONResponse):
        return deny
    return {"code": 0, "items": client_updates.list_updates(), "client_types": client_updates.CLIENT_TYPES}


@router.post("/admin/api/client-updates")
async def create_client_update(request: Request, authorization: str | None = Header(default=None)):
    deny = await require_admin(authorization)
    if isinstance(deny, JSONResponse):
        return deny
    body = await _body(request)
    try:
        result = client_updates.save(body.pop("client_type", ""), body)
        return {"code": 0, "msg": "客户端更新配置已保存", "item": result}
    except ValueError as exc:
        return _err(str(exc))


@router.put("/admin/api/client-updates/{client_type}")
@router.patch("/admin/api/client-updates/{client_type}")
async def save_client_update(client_type: str, request: Request, authorization: str | None = Header(default=None)):
    deny = await require_admin(authorization)
    if isinstance(deny, JSONResponse):
        return deny
    try:
        result = client_updates.save(client_type, await _body(request))
        return {"code": 0, "msg": "客户端更新配置已保存", "item": result}
    except ValueError as exc:
        return _err(str(exc))


@router.delete("/admin/api/client-updates/{client_type}")
async def delete_client_update(client_type: str, authorization: str | None = Header(default=None)):
    deny = await require_admin(authorization)
    if isinstance(deny, JSONResponse):
        return deny
    try:
        client_updates.delete(client_type)
        return {"code": 0, "msg": "客户端更新配置已删除"}
    except ValueError as exc:
        return _err(str(exc))


@router.get("/api/v1/app/update/check")
@router.post("/api/v1/app/update/check")
async def check_client_update(request: Request):
    body = await _body(request) if request.method == "POST" else {}
    params = {**body, **dict(request.query_params)}
    try:
        result = client_updates.check(
            params.get("client_type") or params.get("platform") or request.headers.get("x-client-type", ""),
            params.get("version") or params.get("current_version") or request.headers.get("x-app-version", ""),
            params.get("version_code", params.get("current_version_code", params.get("build_number"))))
        return JSONResponse({"code": 0, "msg": "ok", **result}, headers={"Cache-Control": "no-store"})
    except ValueError as exc:
        return _err(str(exc))
