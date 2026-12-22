"""账号池登录方式（扫码 / 验证码）共用的设备身份规划。

规则：

* 新账号不指定设备码 → 系统生成合法 32 位 hex guid；
* 新账号指定设备码 → 使用该 guid；身份表里已有则复用整组设备信息，没有则只创建一次；
* 过期/失效账号重新登录 → 固定使用账号原来的整组设备信息（guid/devid/qimei/model/…），
  不允许悄悄换设备；若显式传了不同的设备码，直接拒绝。

登录请求与最终落库必须使用同一组身份（docs/38）。因此这里解析出的 `identity`
会随登录会话保存，换票前后都使用它。
"""
from __future__ import annotations

import re
from typing import Any

from . import accounts, db, identity, qimei_gen, settings_service
from .config import (
    PLATFORM_ANDROID,
    PLATFORM_PHONE,
    SDTFROM_ANDROID,
    SDTFROM_PHONE,
)

LOGIN_TYPE_QQ = 1
LOGIN_TYPE_WX = 2
LOGIN_TYPE_PHONE = 3

#: 新建设备身份的默认描述。QQ 扫码保持既有取值；验证码登录按手机端平台号落库。
PROFILE_DEFAULTS = {
    LOGIN_TYPE_QQ: {
        "model": "QQ 扫码设备", "platform": PLATFORM_ANDROID, "sdtfrom": SDTFROM_ANDROID,
    },
    LOGIN_TYPE_WX: {
        "model": "微信扫码设备", "platform": PLATFORM_ANDROID, "sdtfrom": SDTFROM_ANDROID,
    },
    LOGIN_TYPE_PHONE: {
        "model": "手机号登录设备", "platform": PLATFORM_PHONE, "sdtfrom": SDTFROM_PHONE,
    },
}

LOGIN_TYPE_LABEL = {LOGIN_TYPE_QQ: "QQ", LOGIN_TYPE_WX: "微信", LOGIN_TYPE_PHONE: "手机号"}
IDENTITY_SNAPSHOT_FIELDS = (
    "guid", "devid", "qimei36", "qimei16", "model", "os_ver",
    "platform", "sdtfrom", "app_ver", "owner", "qimei_source",
)


class LoginIdentityError(ValueError):
    """登录设备/目标账号不合法，带建议 HTTP 状态码。"""

    def __init__(self, message: str, *, status_code: int = 400, code: int | None = None):
        super().__init__(message)
        self.status_code = int(status_code)
        self.code = int(code if code is not None else status_code)


def _body_value(body: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        value = body.get(key)
        if value not in (None, ""):
            return value
    return None


def requested_account_id(body: dict[str, Any]) -> int | None:
    """读取可选的待重新登录账号 id（兼容几个常见别名）。"""
    value = _body_value(body, "account_id", "relogin_account_id", "target_account_id")
    if value in (None, ""):
        return None
    if isinstance(value, bool):
        raise LoginIdentityError("account_id 必须是正整数", status_code=400)
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise LoginIdentityError("account_id 必须是正整数", status_code=400) from exc
    if number <= 0:
        raise LoginIdentityError("account_id 必须是正整数", status_code=400)
    return number


def requested_device_code(body: dict[str, Any]) -> str:
    """读取可选设备码：`device_code` 为主，兼容 `guid` / `dev_info.guid`。"""
    value = _body_value(body, "device_code", "deviceCode", "guid")
    if value in (None, ""):
        for nested_key in ("dev_info", "device_info", "device"):
            nested = body.get(nested_key)
            if isinstance(nested, dict):
                value = _body_value(nested, "device_code", "guid")
                if value not in (None, ""):
                    break
    return normalize_device_code(value)


def normalize_device_code(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    code = raw.lower()
    if not identity.valid_guid(code):
        raise LoginIdentityError("设备码必须是 32 位十六进制字符串（guid）", status_code=400)
    return code


def normalize_phone(value: Any, *, area_code: str = "86") -> str:
    digits = re.sub(r"\D", "", str(value or ""))
    area = re.sub(r"\D", "", str(area_code or "86")) or "86"
    if area == "86" and len(digits) == 13 and digits.startswith("86"):
        digits = digits[2:]
    if not re.fullmatch(r"1\d{10}", digits):
        raise LoginIdentityError("请输入正确的 11 位手机号", status_code=400)
    return digits


def normalize_area_code(value: Any) -> str:
    area = re.sub(r"\D", "", str(value or "86"))
    if not area or len(area) > 6:
        raise LoginIdentityError("区号格式不正确", status_code=400)
    return area


def snapshot_identity(ident: dict[str, Any]) -> dict[str, Any]:
    """冻结一组完整设备信息，后续登录请求与落库只读这一份。"""
    guid = str((ident or {}).get("guid") or "").strip().lower()
    if not identity.valid_guid(guid):
        raise LoginIdentityError("设备身份缺少合法 guid", status_code=409)
    q36 = str((ident or {}).get("qimei36") or (ident or {}).get("qimei") or "").strip().lower()
    if not qimei_gen.valid_qimei36(q36):
        raise LoginIdentityError(
            "设备身份缺少合法的 36 位 qimei36，无法按原设备信息登录", status_code=409)
    out = {key: (ident or {}).get(key) or "" for key in IDENTITY_SNAPSHOT_FIELDS}
    out["guid"] = guid
    out["qimei36"] = q36
    out["devid"] = str(out.get("devid") or identity.devid_for(guid))
    out["qimei16"] = str(out.get("qimei16") or q36[:16]).lower()
    out["model"] = str(out.get("model") or identity.DEFAULT_MODEL)
    out["os_ver"] = str(out.get("os_ver") or identity.DEFAULT_OS)
    out["platform"] = str(out.get("platform") or PLATFORM_PHONE)
    out["sdtfrom"] = str(out.get("sdtfrom") or SDTFROM_PHONE)
    out["app_ver"] = str(out.get("app_ver") or settings_service.app_version_code())
    return out


def public_device(plan_or_identity: dict[str, Any]) -> dict[str, Any]:
    """设备码的可展示摘要（不暴露 qimei 原值）。"""
    ident = plan_or_identity.get("identity") or {}
    guid = str(plan_or_identity.get("guid") or ident.get("guid") or "")
    q36 = str(ident.get("qimei36") or "")
    return {
        "device_code": guid,
        "guid": guid,
        "devid": str(ident.get("devid") or (identity.devid_for(guid) if guid else "")),
        "model": str(ident.get("model") or ""),
        "platform": str(ident.get("platform") or ""),
        "sdtfrom": str(ident.get("sdtfrom") or ""),
        "qimei_ok": bool(qimei_gen.valid_qimei36(q36)) if q36 else False,
    }


def target_summary(row: dict[str, Any]) -> dict[str, Any]:
    row = dict(row or {})
    state = accounts.account_state(row)
    label, tone = accounts.state_label(state)
    return {
        "id": row.get("id"),
        "nick": row.get("nick") or "",
        "avatar": row.get("avatar") or "",
        "login_type": int(row.get("login_type") or 0),
        "uin": row.get("uin") or "",
        "openid": row.get("openid") or "",
        "vuserid": row.get("vuserid") or "",
        "phone": row.get("phone") or "",
        "state": state,
        "state_label": label,
        "state_tone": tone,
        "state_detail": accounts.state_detail(row),
        "guid": row.get("guid") or "",
        "devid": row.get("devid") or "",
        "device_model": row.get("device_model") or "",
        "platform": row.get("platform") or "",
        "sdtfrom": row.get("sdtfrom") or "",
        "source": row.get("source") or "",
        "remark": row.get("remark") or "",
    }


def _target_plan(row: dict[str, Any], login_type: int, *, device_code: str = "") -> dict[str, Any]:
    """为指定账号构造「原设备重新登录」计划。"""
    row = dict(row or {})
    account_id = int(row.get("id") or 0)
    actual_type = int(row.get("login_type") or 0)
    if actual_type != int(login_type):
        label = LOGIN_TYPE_LABEL.get(int(login_type), str(login_type))
        raise LoginIdentityError(
            f"账号 #{account_id} 不是{label}账号，不能使用该方式重新登录", status_code=409)
    # for_account 会把账号行上的原始设备字段与身份表合并；老账号缺失身份行时只补行、不注册新值。
    ident = identity.for_account(row)
    try:
        snap = snapshot_identity(ident)
    except LoginIdentityError as exc:
        raise LoginIdentityError(
            f"账号 #{account_id} 的原设备信息不完整：{exc}", status_code=409) from exc
    if device_code and device_code != snap["guid"]:
        raise LoginIdentityError(
            f"重新登录必须使用原设备码 {snap['guid']}，不能改为 {device_code}", status_code=409)
    return {
        "mode": "relogin",
        "login_type": int(login_type),
        "account_id": account_id,
        "target_account": target_summary(row),
        "guid": snap["guid"],
        "identity": snap,
        "device_source": "original",
    }


def _fresh_plan(login_type: int, *, device_code: str = "") -> dict[str, Any]:
    if device_code:
        guid = device_code
        source = "specified"
    else:
        guid = identity.new_guid()
        source = "generated"
    return {
        "mode": "new",
        "login_type": int(login_type),
        "account_id": None,
        "target_account": None,
        "guid": guid,
        "identity": None,
        "device_source": source,
    }


def prepare_scan_plan(login_type: int, body: dict[str, Any] | None = None) -> dict[str, Any]:
    """解析扫码登录开始参数。非目标账号的完整身份在确认扫码账号后落定。"""
    body = body if isinstance(body, dict) else {}
    account_id = requested_account_id(body)
    device_code = requested_device_code(body)
    if account_id is not None:
        row = accounts.get(account_id)
        if not row:
            raise LoginIdentityError(f"账号 #{account_id} 不存在", status_code=404)
        return _target_plan(row, login_type, device_code=device_code)
    return _fresh_plan(login_type, device_code=device_code)


def find_phone_account(phone: str) -> dict[str, Any] | None:
    """按手机号找账号池里的手机号账号（优先关联 users.phone，兼容旧 uin/openid 落库）。"""
    rows = accounts._account_rows(
        "WHERE a.login_type=3 AND (u.phone=? OR a.uin=? OR a.openid=?) ORDER BY a.id DESC LIMIT 1",
        (phone, phone, phone),
    )
    return rows[0] if rows else None


def prepare_phone_plan(body: dict[str, Any] | None, *, phone: str, area_code: str = "86") -> dict[str, Any]:
    """解析验证码登录参数并立即落定设备身份（短信下发也要带同一组设备信息）。"""
    body = body if isinstance(body, dict) else {}
    account_id = requested_account_id(body)
    device_code = requested_device_code(body)
    if account_id is not None:
        row = accounts.get(account_id)
        if not row:
            raise LoginIdentityError(f"账号 #{account_id} 不存在", status_code=404)
        plan = _target_plan(row, LOGIN_TYPE_PHONE, device_code=device_code)
        target_phone = str(row.get("phone") or "")
        if not target_phone:
            target_phone = str((identity.for_account(row) or {}).get("phone") or "")
        if target_phone and normalize_phone(target_phone, area_code=area_code) != phone:
            raise LoginIdentityError(
                f"账号 #{account_id} 绑定的手机号与本次登录手机号不一致", status_code=409)
        return plan

    existing = find_phone_account(phone)
    if existing:
        # 同一手机号再次登录：直接按原账号重新登录，沿用原设备信息，不新增重复账号。
        return _target_plan(existing, LOGIN_TYPE_PHONE, device_code=device_code)

    defaults = PROFILE_DEFAULTS[LOGIN_TYPE_PHONE]
    owner = identity.owner_for_ident(LOGIN_TYPE_PHONE, phone)
    plan = _fresh_plan(LOGIN_TYPE_PHONE, device_code=device_code)
    try:
        if plan["device_source"] == "specified":
            ident = identity.ensure(
                owner=owner, guid=plan["guid"], model=defaults["model"],
                platform=defaults["platform"], sdtfrom=defaults["sdtfrom"],
            )
        else:
            # 不指定：同一手机号若已有身份就复用，没有则由 identity 生成新 guid + qimei。
            ident = identity.ensure(
                owner=owner, model=defaults["model"],
                platform=defaults["platform"], sdtfrom=defaults["sdtfrom"],
            )
    except identity.IdentityError as exc:
        raise LoginIdentityError(str(exc), status_code=409) from exc
    snap = snapshot_identity(ident)
    plan["guid"] = snap["guid"]
    plan["identity"] = snap
    return plan


def ensure_login_identity(plan: dict[str, Any], *, owner: str) -> tuple[dict[str, Any], str]:
    """在真正调用登录上游前，把登录计划落定为完整身份。

    返回 `(identity, device_source)`。`device_source` 可能由 generated/specified 变为
    original（例如普通重扫命中了账号池里已有的账号，应沿用原设备）。
    """
    plan = dict(plan or {})
    login_type = int(plan.get("login_type") or 0)
    defaults = PROFILE_DEFAULTS.get(login_type, PROFILE_DEFAULTS[LOGIN_TYPE_QQ])
    frozen = plan.get("identity")
    if frozen:
        snap = snapshot_identity(frozen)
        try:
            ident = identity.ensure(
                owner=owner, guid=snap["guid"], qimei36=snap["qimei36"],
                qimei16=snap["qimei16"], devid=snap["devid"], model=snap["model"],
                os_ver=snap["os_ver"], platform=snap["platform"], sdtfrom=snap["sdtfrom"],
                app_ver=snap["app_ver"],
            )
        except identity.IdentityError as exc:
            raise LoginIdentityError(str(exc), status_code=409) from exc
        return snapshot_identity(ident), str(plan.get("device_source") or "original")

    guid = normalize_device_code(plan.get("guid"))
    if not guid:
        raise LoginIdentityError("登录会话缺少设备码", status_code=409)
    owner_row = identity.get_by_owner(owner) if owner else None
    try:
        if plan.get("device_source") == "specified":
            ident = identity.ensure(
                owner=owner, guid=guid, model=defaults["model"],
                platform=defaults["platform"], sdtfrom=defaults["sdtfrom"],
            )
            return snapshot_identity(ident), "specified"
        # 未指定设备码：若该账号已有原设备，沿用原设备；否则使用系统为本次生成的新 guid。
        if owner_row:
            ident = identity.ensure(
                owner=owner, guid=str(owner_row["guid"]), model=defaults["model"],
                platform=defaults["platform"], sdtfrom=defaults["sdtfrom"],
            )
            return snapshot_identity(ident), "original"
        ident = identity.ensure(
            owner=owner, guid=guid, model=defaults["model"],
            platform=defaults["platform"], sdtfrom=defaults["sdtfrom"],
        )
        return snapshot_identity(ident), "generated"
    except identity.IdentityError as exc:
        raise LoginIdentityError(str(exc), status_code=409) from exc
