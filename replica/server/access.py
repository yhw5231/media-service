"""Shared authorization gate for every endpoint that produces a playback URL."""
from __future__ import annotations
import json
import os
import time
from urllib.parse import parse_qs
from fastapi.responses import JSONResponse
from . import appusers, db, gateway, parse_records, pending
from .authorization import consume_quota, create_match

PARSE_PATHS = {"/api/v1/parse/link", "/api/v1/parse/clipboard", "/api/v1/parse/batch", "/api/v1/gateway/vinfo", "/api/v1/gateway/parse", "/api/v1/gateway/batch", "/getvinfo", "/batchvinfo", "/getvmind", "/api/v1/play/vkey"}
#: 官方客户端兼容路径（手机/TV/iOS/PC 改包后打过来的取流与 vkey 刷新）。
#: 它们会用到账号池的 VIP 票据，**默认必须带凭据**；`TVK_OFFICIAL_OPEN=1` 时整体放行。
OFFICIAL_PATHS = {"/getvinfo", "/batchvinfo", "/getvmind", "/getvbkey", "/getinfo", "/gv"}
#: 改包客户端把官方解析域名改成了各自中转前缀（qtv.dajingyu.cc.cd）：
#: 手机 `/txsp/getvinfo`、`/txsp/batchvinfo`、`/txsp/gv`；iOS `/gv/**`。
#: 这些前缀与根路径一样属于官方取流入口，走同一套设备授权/免闸门规则。
OFFICIAL_PREFIXES = ("/qyvide/", "/txsp/", "/gv/", "/tencent_video/")
GATED_PATHS = PARSE_PATHS | OFFICIAL_PATHS | {"/api/v1/gateway/route"}

#: 官方客户端（改包后）只改 URL、不会带 `X-API-Key`。开启这个开关后，
#: getvinfo 家族对官方客户端免闸门（docs/52 §11.4 方案 A 的前置）。
#: 代价：这些路径不再计配额、也不做设备校验 —— 生产环境请配合设备授权/网关限流。
OFFICIAL_OPEN = os.getenv("TVK_OFFICIAL_OPEN", "0").strip().lower() in {"1", "true", "yes", "on"}
OFFICIAL_OPEN_PATHS = {"/getvinfo", "/batchvinfo", "/getvmind"}

def params(request, raw):
    body = {}
    try:
        body = json.loads(raw) if raw else {}
    except (ValueError, UnicodeError):
        body = {k: v[-1] for k, v in parse_qs(raw.decode("utf-8", "replace")).items()}
    if not isinstance(body, dict): body = {}
    body.update(dict(request.query_params))
    return body

def device_id(request, body, sess=None):
    nested = body.get("device") if isinstance(body.get("device"), dict) else {}
    return str(request.headers.get("x-device-id") or body.get("device_id") or body.get("devid") or nested.get("device_id") or nested.get("devid") or nested.get("guid") or (sess or {}).get("device_id") or "").strip()[:200]

def challenge(request, body):
    return JSONResponse({"code": 40102, "msg": "客户端未授权，请登录有配额的用户并输入匹配码绑定；匹配码30分钟有效", "match": create_match(device_id(request, body), str(body.get("poll_token") or "")), "data": None}, status_code=401)

def _items(path, body):
    if path.endswith("/batch"):
        raw = body.get("items")
        if not isinstance(raw, list) or not raw: return []
        cap = 20 if "/gateway/" in path else 50
        if any(not isinstance(it, (str, dict)) for it in raw[:cap]): return []
        return [it if isinstance(it, dict) else {"vid" if "/gateway/" in path else "share_text": it} for it in raw[:cap]]
    if path == "/batchvinfo":
        return [{"vid": v} for v in str(body.get("vids") or body.get("vid") or "").replace(" ", "").split(",") if v]
    return [body]

def _principal(request, body):
    """管理员令牌 / API Key / 服务用户令牌 —— 官方客户端改包后都不会带。"""
    from .routers.admin import _check_admin
    token = request.headers.get("authorization", "").split(" ", 1)[-1].strip() or request.headers.get("x-app-token", "")
    if _check_admin(token):
        return {"kind": "admin", "key": {}}
    key_token = request.headers.get("x-api-key") or request.query_params.get("key") or (token if token.startswith("tvk_") else "")
    if key_token:
        key = gateway.read_api_key(key_token)
        return {"kind": "api_key", "key": key} if key else None
    auth = appusers.authenticate(token)
    if not auth:
        return None
    dev_id = device_id(request, body, auth["session"])
    device = appusers.is_device_authorized(auth["user"]["id"], dev_id)
    if not device:
        return None
    return {"kind": "user", **auth, "device": device, "device_id": dev_id}


def _device_principal(info):
    """官方客户端（只改域名、不带凭据）：按 guid / install_id / QIMEI 找已授权设备。

    识别顺序见 `pending.identity()`：install_id（路径）> X-Device-Id > guid > cKey.guid > qimei > IP。
    命中 `app_devices`（device_id 或 qimei）且用户有效 → 按该用户的配额放行；
    否则记一条待授权记录并回激活码。
    """
    row = appusers.find_authorized_device(info["device_id"], info.get("qimei") or "")
    if not row:
        return None
    user = appusers.get(row["user_id"])
    if not user:
        return None
    return {"kind": "device", "user": user, "device": row, "device_id": info["device_id"], "source": info["source"]}


def guard(request, raw):
    path = request.url.path
    official = path in OFFICIAL_PATHS or path.startswith(OFFICIAL_PREFIXES)
    if path not in GATED_PATHS and not official: return None, None
    if official and OFFICIAL_OPEN:
        # 官方客户端（手机/TV/iOS/PC 改包后）打过来的取流 / vkey 刷新：免 API Key。
        # 不计配额、不建 parse_records（它们不是"服务用户"，由设备授权另行管控）。
        # ⚠️ 打开这个开关等于把"用账号池票据取流"的能力对外开放，务必配合设备授权/限流。
        return None, None
    body = params(request, raw)
    client_ip = request.client.host if request.client else ""
    principal = _principal(request, body)
    if principal is None and official and pending.enabled():
        # 官方客户端没有凭据，但有 guid/install_id/qimei：授权过就放行，没授权就发激活码
        info = pending.identity(request, body)
        principal = _device_principal(info)
        if principal is None:
            rec = pending.touch(info, ip=client_ip, ua=request.headers.get("user-agent", ""), path=path)
            return None, pending.denial(request, body, rec)
    if not principal: return None, challenge(request, body)
    if principal.get("kind") in ("user", "device"):
        db.execute("UPDATE app_devices SET last_seen=?,last_ip=? WHERE id=? AND (COALESCE(last_seen,0)<? OR COALESCE(last_ip,'')<>?)", (db.now(), client_ip, principal["device"]["id"], db.now()-60, client_ip))
    request.state.parse_principal = principal
    if path not in PARSE_PATHS: return None, None
    items = _items(path, body)
    if not items: return None, JSONResponse({"code": 40001, "msg": "批量 items/vids 不能为空且格式必须正确"}, status_code=400)
    charged = principal["kind"] in ("user", "device")
    quota = None
    if charged:
        ok, quota = consume_quota(principal["user"], len(items))
        if not ok: return None, JSONResponse({"code": 42901, "msg": "解析配额不足；批量请求需有足够额度", "quota": quota}, status_code=429)
    # 解析记录默认保留 30 天：有新记录写入时顺带清理超期记录，避免长期运行后无限增长。
    parse_records.purge_expired()
    ids = []
    from .routers.parse import extract
    for item in items:
        text = str(item.get("share_text") or item.get("clipboard_str") or item.get("url") or item.get("text") or "")
        ex = extract(text)
        vid = str(item.get("vid") or ex.get("vid") or "")
        cid = str(item.get("cid") or ex.get("cid") or "")
        media = db.row("SELECT title FROM catalog WHERE vid=?", (vid,)) or {}
        ids.append(db.execute("INSERT INTO parse_records(user_id,username,device_id,api_key_id,source,vid,cid,title,status,charged,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)", ((principal.get("user") or {}).get("id"), (principal.get("user") or {}).get("username") or ("管理员" if principal["kind"] == "admin" else "API Key"), principal.get("device_id") or device_id(request, body), (principal.get("key") or {}).get("id"), path, vid, cid, media.get("title", ""), "pending", int(charged), db.now())))
    return {"ids": ids, "started": time.monotonic(), "quota": quota}, None

def finish(ctx, payload, status_code=200, raw=None):
    if not ctx: return
    # XML / QZOutputJson 等响应在中间件里先前只取了 s/msg；这里用原始响应还原完整结构，
    # 才能留档官方入口解析出的剧集名称和直链。
    decoded = parse_records.decode_raw(raw, payload) if raw is not None else payload
    if decoded is not None:
        payload = decoded
    outputs = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(outputs, list) and isinstance(payload, dict) and isinstance(payload.get("data"), list): outputs = payload["data"]
    if not isinstance(outputs, list): outputs = [payload] * len(ctx["ids"])
    for i, rid in enumerate(ctx["ids"]):
        result = outputs[i] if i < len(outputs) and isinstance(outputs[i], dict) else {}
        result = result if isinstance(result, dict) else {}
        trace = result.get("trace") or {}
        media = result.get("media") or result.get("data") or {}
        media = media if isinstance(media, dict) else {}
        good = status_code < 400 and (result.get("code") == 0 or result.get("s") == "o")
        error = "" if good else str(result.get("msg") or result.get("error") or f"HTTP {status_code}")
        if not good and trace.get("attempts"):
            error += " | " + json.dumps(trace["attempts"], ensure_ascii=False)
        hit = bool(result.get("cached") or trace.get("cache") == "hit" or trace.get("upstream") == "cache")
        title, links = parse_records.inspect_result(result)
        title = title or str(media.get("title") or result.get("title") or "")
        db.execute("UPDATE parse_records SET title=COALESCE(NULLIF(?,''),title),vid=COALESCE(NULLIF(?,''),vid),cid=COALESCE(NULLIF(?,''),cid),links_json=?,cache_hit=?,status=?,error=?,cost_ms=? WHERE id=?", (title, media.get("vid") or "", media.get("cid") or "", parse_records.encode_links(links), int(hit), "success" if good else "failed", error, int((time.monotonic()-ctx["started"])*1000), rid))
