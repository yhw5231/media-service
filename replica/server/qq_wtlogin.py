"""第二步 `qq_wtlogin` 的处理模块（结论：纯服务端补不齐，失败要给证据）。

背景（详见 `docs/17_qq_wtlogin第二步.md`）：

    AuthCenter/Login（QQ_HULIAN 票）→ 成功但只给"半张票"：
        inner_token{vuser, vsession_key}  +  qquser_token_info  +  extend_data{im_token}
        next_logintype = "qq_wtlogin"
        user_token_info / fvip_info      = 空

    `qq_wtlogin` 不是"另一个接口"，而是要求客户端再发一条
        LoginToken{token_key_type = QQ_STRONG(1), token_uin = 真实 QQ 号, token_value = skey}
    服务端拿 (uin, skey) 去调 QQ 的 ptlogin 校验（错误串 `pt intf`）：
        子码 114 = uin 非法；子码 101 = skey 非法。

    而 OAuth implicit 票里**没有** uin、也**没有** skey，APK 里也没有
    libwtlogin/libmsf，所以这一步在本仓库范围内**无法纯服务端完成**。

本模块的契约：

    res = await complete(access_token, openid)
    res["ok"]              -> 是否拿到"完整登录"（user_token_info 非空）
    res["inner_token"]     -> 即使没完整登录，也把到手的 vsession 交出去（可直接用于播放/直播）
    res["blocked_at"]      -> 卡在哪一步（"qq_wtlogin" / "strong_verify" / None）
    res["excluded"]        -> 已排除的补票方案（每条带服务端原始错误码，供复盘）
    res["closest_response"]-> 最接近成功的那次 LoginResponse（原样字典 + trpc 头 + 请求摘要）

若调用方**自己**已经拿到了 skey（见 docs/17 §6.1），传 `uin=` / `skey=` 即可自动重试强票。
"""
from __future__ import annotations

import json
from typing import Any

import httpx

from . import upstream

from . import proto, tvlogin

QQ_APPID = "101795054"
NEXT_QQ_WTLOGIN = "qq_wtlogin"

# 静态排除表：这些方案已用真实票实测过，服务端拒收/忽略（docs/17 §3.2）
_STATIC_EXCLUDED = [
    {
        "variant": "hulian_extra_fields",
        "detail": "QQ_HULIAN(10) 补 token_code=pfkey / third_appid / refresh_value",
        "result": "响应字节级一致（仍 qq_wtlogin），服务端忽略这些字段",
    },
    {
        "variant": "uin_openid_112",
        "detail": "token_key_type=UIN_OPENID(112) + access_token",
        "result": "trpc-func-ret=1002, trpc-error-msg='login type 112 invalid'",
    },
    {
        "variant": "uin_wt_openid_113",
        "detail": "token_key_type=UIN_WT_OPENID(113) + access_token",
        "result": "trpc-func-ret=1002, trpc-error-msg='login type 113 invalid'",
    },
    {
        "variant": "qq_code_11",
        "detail": "token_key_type=QQ_CODE(11) 把 access_token 当授权码",
        "result": "trpc-func-ret=1112, 'qq QQCodeLogin GetToken err..: qq api error code:100068,msg:invalid code'",
        "note": "QQ_CODE 需要真正的 response_type=code 授权码，不是 access_token",
    },
    {
        "variant": "multi_token",
        "detail": "同时提交 QQ_HULIAN + QQ_WEAK/QQ_STRONG",
        "result": "含 STRONG/WEAK 即 -500004 'Verify fail, 114:invalid uin'；只含 HULIAN 回到基线",
    },
    {
        "variant": "sign_info",
        "detail": "补 SignInfo{qimei36,h38,original_data,sign}",
        "result": "官方 App 这条 Login 不传 sign_info（u2.smali:22345 默认位掩码），不是门槛",
    },
    {
        "variant": "request_flags",
        "detail": "use_video_server_token / from / app_type 微调",
        "result": "响应无变化（始终 qq_wtlogin）",
    },
]


def _trpc_headers(h: Any) -> dict[str, str]:
    keys = ("trpc-ret", "trpc-func-ret", "trpc-error-msg", "trpc-request-id")
    return {k: h.get(k) for k in keys if h.get(k)}


def _summarize_tokens(tokens: list[dict]) -> list[dict]:
    out = []
    for t in tokens:
        item = {k: v for k, v in t.items() if v not in ("", 0, None)}
        # 票值只留指纹，避免把凭据写进日志/数据库
        for k in ("token_value", "token_code", "refresh_value"):
            if item.get(k):
                v = str(item[k])
                item[k] = f"{v[:4]}…({len(v)}B)"
        out.append(item)
    return out


async def _post(tokens: list[dict], dev: dict, *, timeout: float = 20.0) -> tuple[bytes, dict, dict]:
    body = tvlogin.build_login_request(tokens, dev)
    headers = tvlogin.build_headers(dev)
    headers["trpc-trans-info"] = json.dumps({"platform": "10201"})
    async with upstream.async_client(timeout=timeout, follow_redirects=True) as client:
        r = await client.post(tvlogin.PB_BASE + tvlogin.LOGIN_PATH, content=body, headers=headers)
    req = {
        "url": tvlogin.PB_BASE + tvlogin.LOGIN_PATH,
        "body_len": len(body),
        "body_hex": body.hex(),
        "tokens": _summarize_tokens(tokens),
    }
    return r.content, _trpc_headers(r.headers), req


def _decode(raw: bytes) -> dict:
    if not raw:
        return {}
    try:
        return proto.decode(proto.LOGIN_RESPONSE, raw)
    except Exception:  # noqa: BLE001
        return {}


def _is_complete(data: dict) -> bool:
    """官方 App 的判定口径（LoginRequestModel.B()）：有 user_token_info 才算完整。"""
    return bool(data.get("user_token_info"))


async def complete(
    access_token: str,
    openid: str,
    *,
    appid: str = QQ_APPID,
    uin: int | str | None = None,
    skey: str | None = None,
    dev: dict,
    timeout: float = 20.0,
) -> dict[str, Any]:
    """走完 QQ 扫码后的两条腿。

    1) 先用 QQ_HULIAN(10) 换 inner_token（这条一定能成，产出 vsession）；
    2) 若服务端要 `qq_wtlogin`：只有调用方提供了 (uin, skey) 才可能完成，
       否则返回 blocked_at + excluded + closest_response。
    """
    if not dev:
        raise ValueError("login: dev 不能为空（请先 identity.ensure()）")
    result: dict[str, Any] = {"ok": False, "blocked_at": None, "excluded": list(_STATIC_EXCLUDED)}

    # --- 第一步：QQ_HULIAN ---
    hulian = tvlogin.make_token(10, access_token, uin=1, appid=appid, tokenid=openid)
    raw, hdrs, req = await _post([hulian], dev, timeout=timeout)
    data = _decode(raw)
    if not data:
        result.update({
            "ok": False,
            "blocked_at": "login_hulian",
            "error": "AuthCenter/Login 返回空/不可解析",
            "closest_response": {"request": req, "trpc": hdrs, "body_hex": raw.hex()},
        })
        return result

    inner = data.get("inner_token") or {}
    next_type = (data.get("next_logintype") or "").strip()
    result.update({
        "next_logintype": next_type,
        "inner_token": inner,
        "vuser": inner.get("vuser"),
        "vsession_key": inner.get("vsession_key"),
        "expire_time": inner.get("expire_time"),
        "qquser_token_info": data.get("qquser_token_info") or {},
        "extend_data": data.get("extend_data") or {},
        "closest_response": {"request": req, "trpc": hdrs, "response": data},
    })

    if _is_complete(data):
        result["ok"] = True
        return result

    if next_type != NEXT_QQ_WTLOGIN:
        # 其它 next_logintype（如绑手机）不属于本模块
        result["blocked_at"] = next_type or "unknown"
        return result

    result["blocked_at"] = NEXT_QQ_WTLOGIN

    # --- 第二步：QQ_STRONG(1) 需要 (uin, skey) ---
    if not (uin and skey):
        result["hint"] = (
            "服务端要 QQ 强票：token_uin=真实 QQ 号, token_value=skey（ptlogin2 cookie）。"
            "OAuth 的 access_token/openid 推不出这两者，APK 内也无 libwtlogin/msf。"
            "取 skey 的最小步骤见 docs/17_qq_wtlogin第二步.md §6.1。"
        )
        result["closest_response"]["note"] = "inner_token 已到手，可直接当 vsession 用（播放/直播可用，会员位为空）"
        return result

    tried = []
    for key_type, label in ((1, "qq_strong"), (7, "qq_weak")):
        tok = tvlogin.make_token(key_type, skey, uin=uin, tokenid=str(uin))
        raw2, hdrs2, req2 = await _post([tok], dev, timeout=timeout)
        d2 = _decode(raw2)
        tried.append({
            "variant": label,
            "detail": f"token_key_type={key_type}, token_uin={uin}",
            "trpc-func-ret": hdrs2.get("trpc-func-ret"),
            "trpc-error-msg": hdrs2.get("trpc-error-msg"),
            "next_logintype": d2.get("next_logintype"),
            "has_user_token_info": bool(d2.get("user_token_info")),
        })
        if _is_complete(d2):
            result.update({
                "ok": True,
                "blocked_at": None,
                "inner_token": d2.get("inner_token") or inner,
                "vuser": (d2.get("inner_token") or inner).get("vuser"),
                "vsession_key": (d2.get("inner_token") or inner).get("vsession_key"),
                "user_token_info": d2.get("user_token_info") or {},
                "fvip_info": d2.get("fvip_info") or {},
                "closest_response": {"request": req2, "trpc": hdrs2, "response": d2},
            })
            result["excluded"] = result["excluded"] + tried
            return result

    result["blocked_at"] = "strong_verify"
    result["excluded"] = result["excluded"] + tried
    result["hint"] = (
        "强票被拒：看 trpc-error-msg 里的子码 —— 114=uin 非法（不是这个号），"
        "101=skey 非法（skey 过期/不是同一个 QQ 的 ptlogin 会话）。"
    )
    return result


async def probe(access_token: str, openid: str, *, appid: str = QQ_APPID,
                dev: dict, timeout: float = 20.0) -> dict[str, Any]:
    """把 docs/17 §3.2 的矩阵再跑一遍（复盘用）。

    只做只读探测：最多 4 次请求，不改变任何服务端状态。
    """
    if not dev:
        raise ValueError("probe: dev 不能为空（请先 identity.ensure()）")
    cases = [
        ("10 QQ_HULIAN（基线）", [tvlogin.make_token(10, access_token, uin=1, appid=appid, tokenid=openid)]),
        ("1 QQ_STRONG（access_token 顶替 skey）", [tvlogin.make_token(1, access_token, uin=1, tokenid="1")]),
        ("112 UIN_OPENID", [tvlogin.make_token(112, access_token, uin=1, appid=appid, tokenid=openid)]),
        ("113 UIN_WT_OPENID", [tvlogin.make_token(113, access_token, uin=1, appid=appid, tokenid=openid)]),
    ]
    out = []
    for name, tokens in cases:
        raw, hdrs, _req = await _post(tokens, dev, timeout=timeout)
        d = _decode(raw)
        out.append({
            "case": name,
            "bytes": len(raw),
            "trpc-func-ret": hdrs.get("trpc-func-ret"),
            "trpc-error-msg": hdrs.get("trpc-error-msg"),
            "next_logintype": d.get("next_logintype"),
            "vuser": (d.get("inner_token") or {}).get("vuser"),
            "has_user_token_info": bool(d.get("user_token_info")),
        })
    return {"cases": out}
