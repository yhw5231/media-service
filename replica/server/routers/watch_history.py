"""Small authenticated history requests; these never consume parse quota."""
from __future__ import annotations

import gzip
import json

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from .. import watch_history
from .appusers import _require_user

router = APIRouter()


@router.api_route("/api/v1/app/history", methods=["GET", "POST"])
async def history(request: Request):
    return await _library(request, favorites=False)


@router.api_route("/api/v1/app/favorites", methods=["GET", "POST"])
async def favorites(request: Request):
    return await _library(request, favorites=True)


async def _library(request: Request, *, favorites: bool):
    user, _, denial = await _require_user(request, allow_expired=True)
    if denial is not None:
        return denial
    try:
        since = request.query_params.get("since", "")
        changes = []
        if request.method == "POST":
            raw = await request.body()
            if len(raw) > watch_history.MAX_BODY_BYTES:
                return JSONResponse({"code": 413, "msg": "同步请求过大"}, status_code=413)
            body = json.loads(raw)
            if not isinstance(body, dict) or set(body) - {"since", "changes"}:
                raise ValueError("请求格式无效")
            since = body.get("since", "")
            changes = watch_history.validate_changes(body.get("changes", []), favorites=favorites)
        if not isinstance(since, str) or len(since) > 100:
            raise ValueError("since 无效")
    except (ValueError, UnicodeError) as exc:
        return JSONResponse({"code": 400, "msg": str(exc)}, status_code=400)
    result = await run_in_threadpool(watch_history.sync, user["id"], since, changes, favorites=favorites)
    raw = json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode()
    headers = {"Cache-Control": "private, no-store", "Vary": "Accept-Encoding"}
    accepts_gzip = any(part.split(";")[0].strip().lower() == "gzip" and
                       not any(p.strip() in ("q=0", "q=0.0", "q=0.00", "q=0.000") for p in part.split(";")[1:])
                       for part in request.headers.get("accept-encoding", "").split(","))
    if len(raw) >= 800 and accepts_gzip:
        raw = gzip.compress(raw, compresslevel=5, mtime=0)
        headers["Content-Encoding"] = "gzip"
    return Response(raw, media_type="application/json", headers=headers)
