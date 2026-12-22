"""设备身份的**唯一来源**。

一个账号 = 一台设备 = 一组固定身份：

    guid / devid / qimei36 / qimei16 / model / os_ver / platform / sdtfrom / app_ver

设计约束（docs/38）：

1. **只生成一次，落库存 `device_identities`**，之后登录、续期、取流、ckey 全部复用；
2. qimei36 必须是 36 位 hex，来自 `snowflake.qq.com/ola/v2` 真实注册，
   或由 `TVK_QIMEI_LOCAL=1` 显式回退本地生成；
3. 禁止再用 `md5(guid)` / `guid[:36]` / `md5(access_token)` 临时拼设备身份；
4. 登录请求里的 `dev_info` 与落库账号的 `guid/qimei` 必须是同一组。
"""
from __future__ import annotations

import hashlib
import os
import secrets
import sys
from typing import Any

# `python -m server.identity` 自测时用临时库，避免污染真实账号池。
if __name__ == "__main__" and not os.environ.get("TVK_DB"):
    import tempfile

    _td = tempfile.TemporaryDirectory(prefix="tvk-identity-")
    os.environ["TVK_DB"] = os.path.join(_td.name, "identity.db")
    os.environ.setdefault("TVK_QIMEI_LOCAL", "1")

from . import db, qimei_gen, settings_service
from .config import (
    PLATFORM_ANDROID,
    PLATFORM_PHONE,
    SDTFROM_ANDROID,
    SDTFROM_PHONE,
)

#: 新建设备身份默认用**手机端**平台号：账号池的真实票是手机扫码来的，
#: 网关取流也用 10303/v5000（见 docs/47）。旧库里的 10201/v1010 由 init_db 逐步迁移。
DEFAULT_PLATFORM = PLATFORM_PHONE
DEFAULT_SDTFROM = SDTFROM_PHONE

DEFAULT_MODEL = "Replica Device"
DEFAULT_OS = "Android 14"
GUID_LEN = 32

IDENTITY_FIELDS = (
    "guid", "devid", "qimei36", "qimei16", "model", "os_ver",
    "platform", "sdtfrom", "app_ver", "owner", "qimei_source",
)


class IdentityError(ValueError):
    """设备身份不合法（缺 guid、qimei 不是 36 位、身份冲突等）。"""


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def new_guid() -> str:
    """生成官方形态的 32 位小写 hex guid（与真机 `DeviceHelper.getGUID()` 同形）。"""
    return hashlib.md5(secrets.token_bytes(16)).hexdigest()


def valid_guid(value: Any) -> bool:
    v = str(value or "").strip()
    return len(v) == GUID_LEN and all(c in "0123456789abcdefABCDEF" for c in v)


def devid_for(guid: str) -> str:
    return "dev_" + str(guid or "")[:12]


def owner_for_user(user: dict) -> str:
    """账号维度的稳定 owner key：同一账号重复登录必须命中同一条设备身份。"""
    login_type = int(user.get("login_type") or 0)
    ident = (user.get("uin") or user.get("openid") or user.get("vuserid")
             or user.get("id") or "")
    return f"login:{login_type}:{ident}" if ident else ""


def owner_for_ident(login_type: int, ident: str) -> str:
    return f"login:{int(login_type or 0)}:{ident}" if str(ident or "").strip() else ""


# ---------------------------------------------------------------------------
# 读
# ---------------------------------------------------------------------------
def get(guid: str) -> dict[str, Any] | None:
    guid = str(guid or "").strip().lower()
    if not guid:
        return None
    row = db.row("SELECT * FROM device_identities WHERE guid=?", (guid,))
    return dict(row) if row else None


def get_by_owner(owner: str) -> dict[str, Any] | None:
    owner = str(owner or "").strip()
    if not owner:
        return None
    link = db.row("SELECT guid FROM device_identity_owners WHERE owner=?", (owner,))
    if link:
        return get(str(link["guid"]))
    # 兼容旧数据：owner 列（没有别名表时写入的行）
    row = db.row(
        "SELECT * FROM device_identities WHERE owner=? ORDER BY created_at DESC LIMIT 1",
        (owner,),
    )
    if row:
        _link_owner(owner, str(row["guid"]))
        return dict(row)
    return None


def _link_owner(owner: str, guid: str, *, replace: bool = False) -> None:
    """把账号标识（uin/openid/手机号）映射到设备 guid。"""
    owner = str(owner or "").strip()
    guid = str(guid or "").strip().lower()
    if not owner or not guid:
        return
    cur = db.row("SELECT guid FROM device_identity_owners WHERE owner=?", (owner,))
    if cur:
        if str(cur["guid"]) == guid:
            return
        if not replace:
            raise IdentityError(
                f"设备身份冲突：{owner} 已绑定 {cur['guid']}，不能再绑定 {guid}")
        db.execute("UPDATE device_identity_owners SET guid=? WHERE owner=?", (guid, owner))
        return
    try:
        db.execute(
            "INSERT INTO device_identity_owners(owner,guid,created_at) VALUES(?,?,?)",
            (owner, guid, db.now()))
    except Exception:
        # 并发插入：以先落库的为准
        cur = db.row("SELECT guid FROM device_identity_owners WHERE owner=?", (owner,))
        if cur and str(cur["guid"]) != guid and not replace:
            raise IdentityError(
                f"设备身份冲突：{owner} 已绑定 {cur['guid']}，不能再绑定 {guid}")


def claim(guid: str, owner: str, *, replace: bool = False) -> dict[str, Any]:
    """给已存在的设备身份补一个 owner 别名（不新建身份）。"""
    _link_owner(owner, guid, replace=replace)
    return get(guid) or {}


# ---------------------------------------------------------------------------
# 写
# ---------------------------------------------------------------------------
def _insert(guid: str, values: dict[str, Any]) -> dict[str, Any]:
    now = db.now()
    db.execute(
        "INSERT OR IGNORE INTO device_identities("
        "guid,devid,qimei36,qimei16,model,os_ver,platform,sdtfrom,app_ver,"
        "owner,qimei_source,created_at,last_seen) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            guid,
            values.get("devid") or devid_for(guid),
            values.get("qimei36") or "",
            values.get("qimei16") or "",
            values.get("model") or DEFAULT_MODEL,
            values.get("os_ver") or DEFAULT_OS,
            values.get("platform") or DEFAULT_PLATFORM,
            values.get("sdtfrom") or DEFAULT_SDTFROM,
            values.get("app_ver") or settings_service.app_version_code(),
            values.get("owner") or "",
            values.get("qimei_source") or "",
            now,
            now,
        ),
    )
    return get(guid) or {}


def _merge(guid: str, row: dict[str, Any], values: dict[str, Any], *,
           force_qimei: bool = False) -> dict[str, Any]:
    """已存在的身份只补缺，不随意改 qimei（改了就是另一台设备）。"""
    updates: dict[str, Any] = {}

    supplied_q36 = str(values.get("qimei36") or "").strip()
    cur_q36 = str(row.get("qimei36") or "").strip()
    if supplied_q36 and qimei_gen.valid_qimei36(supplied_q36) and (
            force_qimei or not qimei_gen.valid_qimei36(cur_q36)):
        updates["qimei36"] = supplied_q36
        updates["qimei16"] = str(values.get("qimei16") or supplied_q36[:16])
        updates["qimei_source"] = "explicit"
    elif not qimei_gen.valid_qimei36(cur_q36):
        got = qimei_gen.acquire(seed=values.get("seed") or guid)
        updates["qimei36"] = got["qimei36"]
        updates["qimei16"] = got.get("qimei16") or got["qimei36"][:16]
        updates["qimei_source"] = got.get("source") or ""

    for field in ("devid", "model", "os_ver", "platform", "sdtfrom", "app_ver", "owner"):
        if values.get(field) and not str(row.get(field) or "").strip():
            updates[field] = values[field]

    updates["last_seen"] = db.now()
    sets = ", ".join(f"{k}=?" for k in updates)
    db.execute(
        f"UPDATE device_identities SET {sets} WHERE guid=?",
        (*updates.values(), guid),
    )
    return get(guid) or row


def ensure(
    *,
    owner: str = "",
    guid: str = "",
    qimei36: str = "",
    qimei16: str = "",
    devid: str = "",
    model: str = "",
    os_ver: str = "",
    platform: str = "",
    sdtfrom: str = "",
    app_ver: str = "",
    seed: str = "",
    force_qimei: bool = False,
    force_rebind: bool = False,
) -> dict[str, Any]:
    """取/建设备身份：同一 owner 或同一 guid 永远得到同一组。

    - 已有身份：补缺字段，qimei 保持原值（除非原值非法，或显式 force_qimei）；
    - 没有身份：有 guid 用 guid，否则用 owner 查；都没有才新建 guid；
    - 新建时 qimei 缺省走真实注册（`TVK_QIMEI_LOCAL=1` 时本地回退）。
    """
    owner = str(owner or "").strip()
    guid = str(guid or "").strip().lower()
    model = str(model or "").strip()
    os_ver = str(os_ver or "").strip()
    platform = str(platform or "").strip()
    sdtfrom = str(sdtfrom or "").strip()
    app_ver = str(app_ver or "").strip()

    if guid and not valid_guid(guid):
        raise IdentityError(
            f"guid 必须是 32 位 hex（官方形态），收到 {guid!r}；"
            "请用 server.identity.new_guid() 生成，或使用真机导出的 guid"
        )

    owner_row = get_by_owner(owner) if owner else None
    if guid and owner_row and str(owner_row["guid"]) != guid:
        if not force_rebind:
            raise IdentityError(
                f"账号 {owner} 已绑定设备 {owner_row['guid']}，不能再绑定 {guid}；"
                "一个账号只允许一台设备（如需换机请显式传 force_rebind=true）")
        # 显式换机：旧身份退役保留（便于审计），新 guid 重新登记。
        db.execute(
            "UPDATE device_identities SET owner=? WHERE guid=?",
            (f"retired:{owner}:{owner_row['guid']}", owner_row["guid"]))
        owner_row = None

    row = get(guid) if guid else owner_row
    values = {
        "qimei36": qimei36, "qimei16": qimei16, "devid": devid,
        "model": model, "os_ver": os_ver, "platform": platform,
        "sdtfrom": sdtfrom, "app_ver": app_ver, "owner": owner, "seed": seed or guid or owner,
    }
    if row:
        merged = _merge(str(row["guid"]), row, values, force_qimei=force_qimei)
        if owner:
            _link_owner(owner, str(merged["guid"]), replace=force_rebind)
        return merged

    if not guid:
        guid = new_guid()
    q36 = str(qimei36 or "").strip()
    if qimei_gen.valid_qimei36(q36):
        source = "explicit"
    else:
        got = qimei_gen.acquire(seed=seed or guid or owner)
        q36 = got["qimei36"]
        qimei16 = got.get("qimei16") or q36[:16]
        source = got.get("source") or ""
    values.update({"qimei36": q36, "qimei16": qimei16 or q36[:16],
                   "qimei_source": source})
    created = _insert(guid, values)
    if owner:
        _link_owner(owner, guid, replace=force_rebind)
    return created


# ---------------------------------------------------------------------------
# 账号 <-> 身份
# ---------------------------------------------------------------------------
def for_account(account: dict[str, Any]) -> dict[str, Any]:
    """账号行 → 本次请求要用的身份（账号字段优先，身份表补缺）。

    老账号（本轮改造前落库）没有 device_identities 行时，按账号现有 guid/qimei
    原样补一行，**不发网络注册**，避免启动/取流时意外访问腾讯。
    """
    account = dict(account or {})
    guid = str(account.get("guid") or "").strip().lower()
    ident = get(guid) if guid else None
    if ident is None and guid:
        ident = _insert_from_account(account)

    merged: dict[str, Any] = dict(ident or {})
    for field, src in (
        ("guid", "guid"), ("devid", "devid"), ("qimei36", "qimei"),
        ("qimei16", "qimei16"), ("model", "device_model"),
        ("platform", "platform"), ("sdtfrom", "sdtfrom"),
    ):
        value = account.get(src)
        if value not in (None, ""):
            merged[field] = value

    merged.setdefault("guid", guid)
    merged.setdefault("devid", devid_for(guid))
    merged.setdefault("qimei36", "")
    merged.setdefault("qimei16", merged["qimei36"][:16] if merged["qimei36"] else "")
    merged.setdefault("model", account.get("device_model") or DEFAULT_MODEL)
    merged.setdefault("platform", account.get("platform") or DEFAULT_PLATFORM)
    merged.setdefault("sdtfrom", account.get("sdtfrom") or DEFAULT_SDTFROM)
    merged.setdefault("app_ver", settings_service.app_version_code())
    return merged


def _insert_from_account(account: dict[str, Any]) -> dict[str, Any]:
    """把改造前的老账号补成身份行（只读现有字段，不注册新 qimei）。"""
    guid = str(account.get("guid") or "").strip().lower()
    if not guid:
        return {}
    owner = owner_for_user({
        "login_type": account.get("login_type"),
        "uin": account.get("uin"),
        "openid": account.get("openid"),
        "vuserid": account.get("vuserid"),
        "id": account.get("user_id"),
    })
    row = _insert(guid, {
        "devid": account.get("devid"),
        "qimei36": account.get("qimei"),
        "qimei16": account.get("qimei16"),
        "model": account.get("device_model"),
        "platform": account.get("platform"),
        "sdtfrom": account.get("sdtfrom"),
        "owner": owner,
        "qimei_source": "legacy",
    })
    if row and owner:
        try:
            _link_owner(owner, guid)
        except IdentityError:
            pass
    return row


def backfill_accounts() -> dict[str, int]:
    """启动时给老账号补身份行（幂等、无网络）。"""
    created = existed = 0
    for row in db.rows("SELECT * FROM accounts WHERE guid IS NOT NULL AND guid != ''"):
        acc = dict(row)
        if get(acc["guid"]):
            existed += 1
        else:
            _insert_from_account(acc)
            created += 1
    return {"created": created, "existed": existed}


def public(identity: dict[str, Any], *, show_qimei: bool = False) -> dict[str, Any]:
    """给接口/日志用的脱敏视图。"""
    out = {
        "guid": identity.get("guid") or "",
        "devid": identity.get("devid") or "",
        "model": identity.get("model") or "",
        "os_ver": identity.get("os_ver") or "",
        "platform": identity.get("platform") or "",
        "sdtfrom": identity.get("sdtfrom") or "",
        "qimei_source": identity.get("qimei_source") or "",
        "qimei_ok": qimei_gen.valid_qimei36(identity.get("qimei36")),
    }
    if show_qimei:
        out["qimei36"] = identity.get("qimei36") or ""
        out["qimei16"] = identity.get("qimei16") or ""
    return out


if __name__ == "__main__":
    # 自测：TVK_QIMEI_LOCAL=1 python -m server.identity
    import json

    db.init_db(seed=False)
    a = ensure(owner="login:1:10001")
    b = ensure(owner="login:1:10001")
    print(json.dumps({
        "same": a["guid"] == b["guid"],
        "identity": public(a, show_qimei=True),
        "qimei_len": len(a.get("qimei36") or ""),
    }, ensure_ascii=False, indent=1))
    sys.exit(0)
