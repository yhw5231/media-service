"""微信开放平台真实扫码 OAuth 会话：授权码由腾讯视频登录接口换票后入池。"""
from __future__ import annotations

import base64
import io
import json
import secrets
from typing import Any

from . import db

QR_TTL = 180  # 二维码有效期（秒）

STATE_LABELS = {
    "pending": "等待扫码",
    "confirmed": "登录成功",
    "failed": "登录失败",
    "canceled": "已取消",
    "expired": "二维码已失效",
}


# ---------------------------------------------------------------------------
# 二维码
# ---------------------------------------------------------------------------
def qr_png_data_url(text: str) -> str:
    """生成二维码 PNG 的 data URL（纯本地，无外链）。"""
    try:
        import qrcode
        from qrcode.constants import ERROR_CORRECT_M

        qr = qrcode.QRCode(version=None, error_correction=ERROR_CORRECT_M, box_size=8, border=2)
        qr.add_data(text)
        qr.make(fit=True)
        img = qr.make_image(fill_color="#0b1220", back_color="#ffffff")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    except Exception:
        return ""


def _new_qr_id() -> str:
    return "qr_" + secrets.token_hex(10)


# ---------------------------------------------------------------------------
# 会话生命周期
# ---------------------------------------------------------------------------
def _row_to_dict(row: dict) -> dict[str, Any]:
    out = dict(row)
    raw_context = out.pop("login_context", "") or ""
    out["expire_in"] = max(0, int(row["expire_at"]) - db.now())
    out["state_label"] = STATE_LABELS.get(row["state"], row["state"])
    hint = str(row.get("hint") or "")
    if ":" in hint:
        out["mode"] = hint.split(":", 1)[0]
        out["hint"] = hint.split(":", 1)[1]
    else:
        out["mode"] = "oauth"
    ctx: dict[str, Any] = {}
    if raw_context:
        try:
            ctx = json.loads(raw_context)
        except Exception:
            ctx = {}
    if ctx.get("guid"):
        out["device_code"] = ctx["guid"]
        out["guid"] = ctx["guid"]
    if ctx.get("device_source"):
        out["device_source"] = ctx["device_source"]
    if ctx.get("account_id"):
        out["relogin_account_id"] = int(ctx["account_id"])
    if ctx.get("target_account"):
        out["target_account"] = ctx["target_account"]
    if ctx.get("device"):
        out["device"] = ctx["device"]
    return out


def expire_if_needed(row: dict) -> dict:
    if row["state"] in ("pending", "scanned") and int(row["expire_at"]) <= db.now():
        db.execute("UPDATE qr_sessions SET state='expired' WHERE id=?", (row["id"],))
        row = db.row("SELECT * FROM qr_sessions WHERE id=?", (row["id"],)) or row
    return row


def create(kind: str, base_url: str, ip: str = "",
           login_context: dict[str, Any] | None = None) -> dict[str, Any]:
    """创建真实微信开放平台 OAuth 会话；没有配置时拒绝出码。"""
    if kind != "wx":
        raise ValueError("此接口只创建微信 OAuth 二维码；QQ 请使用腾讯 QQ 扫码接口")

    from . import oauth

    if not oauth.available(kind):
        raise ValueError("微信真实扫码未配置：请设置 TVK_WX_APPID 和 TVK_WX_SECRET 后重启服务")
    qr_id = _new_qr_id()
    hint = f"{secrets.token_hex(3).upper()}-{secrets.token_hex(3).upper()}"
    mode = "oauth"
    payload, _state = oauth.authorize_url(kind, base_url, qr_id=qr_id)
    if not payload.startswith("https://open.weixin.qq.com/"):
        raise ValueError("微信授权地址生成失败")
    t = db.now()
    db.execute(
        "INSERT INTO qr_sessions(id,kind,state,payload,hint,ip,created_at,expire_at,login_context)"
        " VALUES(?,?,?,?,?,?,?,?,?)",
        (qr_id, kind, "pending", payload, f"oauth:{hint}", ip, t, t + QR_TTL,
         json.dumps(login_context or {}, ensure_ascii=False)),
    )
    row = db.row("SELECT * FROM qr_sessions WHERE id=?", (qr_id,))
    out = _row_to_dict(row)
    if row["state"] == "failed":
        out["error"] = str(row.get("scan_nick") or "腾讯视频未签发账号票据")
    out["mode"] = mode
    out["qr_image"] = qr_png_data_url(payload)
    return out


def get(qr_id: str) -> dict | None:
    row = db.row("SELECT * FROM qr_sessions WHERE id=?", (qr_id,))
    if not row:
        return None
    row = expire_if_needed(row)
    out = _row_to_dict(row)
    if row["state"] == "failed":
        out["error"] = str(row.get("scan_nick") or "腾讯视频未签发账号票据")
    if row["state"] == "pending":
        out["qr_image"] = qr_png_data_url(row["payload"])
    if row.get("account_id"):
        acc = db.row("SELECT * FROM accounts WHERE id=?", (row["account_id"],))
        if acc:
            from .accounts import public

            out["account"] = public(acc)
    return out


def cancel(qr_id: str) -> dict:
    row = get_raw(qr_id)
    if not row:
        return {"code": 404, "msg": "二维码不存在"}
    if row["state"] == "confirmed":
        return {"code": 409, "msg": "已确认登录，不能取消"}
    db.execute("UPDATE qr_sessions SET state='canceled' WHERE id=?", (qr_id,))
    return {"code": 0, "msg": "canceled", "session": get(qr_id)}


def get_raw(qr_id: str) -> dict | None:
    return db.row("SELECT * FROM qr_sessions WHERE id=?", (qr_id,))
