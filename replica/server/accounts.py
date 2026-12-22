"""账号池：保存扫码登录得到的账号，并按策略提供给网关使用。

设计要点（与原客户端习惯对齐）：

* 每个账号保存完整的"客户端身份"：`vuserid / access_token / refresh_token / openid /
  guid / devid / platform / sdtfrom`，网关发请求时把它们原样带上；
* 令牌过期时先用 refresh_token 静默续期（等价于 docs/03 的 RefreshToken），续期失败才标记失效；
* **自动保活**：`keepalive_tick()` 每 `TVK_KEEPALIVE_INTERVAL` 秒扫一遍账号池，把即将过期/
  已过期的账号提前续期（进程内守护线程，见 `server/keepalive_worker.py`）；
  真实凭证（anywhere_door 签发）的 vsession 只有 2 小时，懒续期一定会掉线，所以必须定时；
* **续期失败要分类**：网络/5xx = 临时失败（保留原票、等下一轮重试）；上游明确拒绝
  （trpc 登录态异常）= 永久失效（status=-1，需重新扫码）。把两者混为一谈会让临时抖动
  把好号一个个停用；
* 帐号按小时统计取流成功率：IP/网络/片源等非帐号错误排除，不再按分数自动停用；
* 解析选号：先比账号等级，再比近 24 小时成功率；无有效样本按 100% 参与比较
  （仅用于选号，不改写后台展示），成功率低于 30% 的账号不参与解析；
* **可迁移**：`export_bundle()` / `import_bundle()` 把"凭证 + 设备身份 + 本地用户/令牌"
  整体打包，换机后无需重新登录（设备身份必须原样保留，换 guid/qimei = 换了一台设备）。
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from typing import Any

from . import db, identity as ident_mod, playback_stats, security, settings_service
from .config import (
    KEEPALIVE_LEAD,
    KEEPALIVE_MAX_PER_ROUND,
    PLATFORM_ANDROID,
    PLATFORM_PHONE,
    SDTFROM_ANDROID,
    SDTFROM_PHONE,
)

#: 新扫码/导入的账号默认落**手机端**身份：账号池的真实票本来就是手机扫码来的，
#: 网关取流也用 10303/v5000（见 docs/47）。旧值 10201/v1010 会被上游判 em=93。
DEFAULT_PLATFORM = PLATFORM_PHONE
DEFAULT_SDTFROM = SDTFROM_PHONE

STRATEGIES = ("vip_first", "round_robin", "least_fail")
VIP_ONLY_DEFNS = {"shd", "fhd", "uhd"}
#: 参与解析所需的最低近 24 小时成功率（百分比，包含边界 30%）。
MIN_SELECT_SUCCESS_RATE = 30


# ---------------------------------------------------------------------------
# 读取 / 展示
# ---------------------------------------------------------------------------
def _mask(s: str | None, keep: int = 8) -> str:
    if not s:
        return ""
    if len(s) <= keep * 2:
        return s[:2] + "***"
    return f"{s[:keep]}…{s[-4:]}"


def parse_vip_expire_at(value: Any) -> int:
    """权益到期统一为秒。0 表示未知，1 是 TV 端的长期有效标记。"""
    if value is None or value == "":
        return 0
    ts = _as_int(value, -1)
    # 与管理页的北京时间输入范围一致（2000-01-01 至 9999-12-31）。
    minimum, maximum = 946656000, 253402300799 - 8 * 3600
    if minimum * 1000 <= ts <= maximum * 1000 + 999:
        ts //= 1000
    if ts in (0, 1) or minimum <= ts <= maximum:
        return ts
    raise ValueError("权益到期时间须为有效的 Unix 时间戳")


def _stored_vip_expiry(value: Any) -> int | None:
    """容忍旧资料的缺失或无效日期，保留管理员显式清空的 0。"""
    try:
        return parse_vip_expire_at(value) if value is not None else None
    except ValueError:
        return None


def _account_rows(clause: str, params=()) -> list[dict]:
    """旧账号可沿用关联的腾讯用户资料，显式清空后不再回填。"""
    rows = db.rows("SELECT a.*, u.vip_expire_at AS user_vip_expire_at, u.phone AS user_phone FROM accounts a "
                   "LEFT JOIN users u ON u.id=a.user_id " + clause, params)
    for row in rows:
        fallback = row.pop("user_vip_expire_at")
        user_phone = row.pop("user_phone", None)
        value = row["vip_expire_at"]
        row["vip_expire_at"] = _stored_vip_expiry(fallback if value is None else value)
        # 手机号账号没有 uin/openid；号码保存在关联的 users.phone，展示与重新登录都要用。
        row["phone"] = str(row.get("phone") or user_phone or "")
        if not row["phone"] and int(row.get("login_type") or 0) == 3:
            legacy = str(row.get("uin") or row.get("openid") or "")
            if legacy.isdigit():
                row["phone"] = legacy
    return rows


def public(row: dict, *, with_token: bool = False, playback: dict | None = None) -> dict[str, Any]:
    """给后台/网关看的安全视图（默认不返回完整令牌）。

    注意：真实凭证的 `vusession` / `vurefresh` 同样是**可直接登录的票据**，
    列表/详情接口一律脱敏；要整包带走请走 `/admin/api/accounts/export`。
    """
    if not row:
        return {}
    out = dict(row)
    out["access_token_masked"] = _mask(out.get("access_token"))
    out["refresh_token_masked"] = _mask(out.get("refresh_token"))
    out["vusession_masked"] = _mask(out.get("vusession"))
    out["vurefresh_masked"] = _mask(out.get("vurefresh"))
    if not with_token:
        for secret in ("access_token", "refresh_token", "openid_token",
                       "vusession", "vurefresh", "cookies_json",
                       "third_refresh_token", "im_token"):
            out.pop(secret, None)
        # 权益探测的完整证据只在"权益"接口里返回，列表里只留 last_profile_at
        out.pop("profile_json", None)
    out["expire_in"] = max(0, (out.get("expire_at") or 0) - db.now())
    out["refresh_in"] = max(0, (out.get("refresh_expire_at") or 0) - db.now())
    out["vip_label"] = ("普通", "VIP", "SVIP")[account_level(out)]
    out["vip_expire_at"] = _stored_vip_expiry(out.get("vip_expire_at")) or None
    out["state"] = account_state(out)
    out["state_label"], out["state_tone"] = state_label(out["state"])
    out["state_detail"] = state_detail(out)
    out["playback"] = playback if playback is not None else playback_stats.read([row["id"]])[row["id"]]
    # 保留旧接口字段名，但不再返回历史加减分。无有效样本时为 null。
    out["health"] = out["playback"]["success_rate"]
    return out


def identity_of(row: dict) -> dict[str, Any]:
    """账号行 → 统一设备身份（网关取流/日志共用）。"""
    return ident_mod.for_account(dict(row or {}))


def account_state(row: dict) -> str:
    """账号池里的"能不能用"三态（与网关真实行为一致）。

    * `ready`             —— 网关可直接拿来请求上游（令牌还有效，或已到期但会在取流时
                           先自动续期；后者网关同样能救回来，所以不算"过期"）；
    * `refresh_expired`   —— 续期票本身过期 / 登录态已被上游判定失效（status<0），
                           网关一定用不了，只能重新扫码；
    * `disabled`          —— 管理员手动停用。

    旧实现把 `access_expired` 单独当成"已过期"展示，但网关取流前会先续期，
    这种号其实照常出片——后台因此出现"账号池可用、列表却显示已过期"的矛盾。
    """
    status = int(row.get("status") or 0)
    if status < 0:
        return "refresh_expired"
    if status == 0:
        return "disabled"
    if (row.get("refresh_expire_at") or 0) <= db.now():
        return "refresh_expired"
    return "ready"


def state_label(state: str) -> tuple[str, str]:
    """账号池状态 → (文案, 语气)。语气：ok / warn / bad / muted。"""
    return {
        "ready": ("可用", "ok"),
        "refresh_expired": ("需重新登录", "bad"),
        "disabled": ("已停用", "muted"),
        "invalid": ("需重新登录", "bad"),
        "access_expired": ("可用", "ok"),
    }.get(state, ("未知", "muted"))


def state_detail(row: dict) -> str:
    """状态后面那行小字：剩余时长 / 为什么不可用。"""
    state = account_state(row)
    if state == "ready":
        left = (row.get("expire_at") or 0) - db.now()
        if left > 0:
            return f"令牌剩余 {_human(left)}"
        return "令牌已到期，取流时自动续期"
    if state == "refresh_expired":
        if int(row.get("login_type") or 0) == 3:
            return "登录态失效，请重新验证码登录"
        return "登录态失效，请重新扫码登录"
    if state == "disabled":
        err = str(row.get("last_error") or "").strip()
        return err or "已手动停用，可在下面重新启用"
    return ""


def _human(seconds: int) -> str:
    seconds = max(0, int(seconds))
    if seconds >= 86400:
        return f"{seconds // 86400} 天 {seconds % 86400 // 3600} 小时"
    if seconds >= 3600:
        return f"{seconds // 3600} 小时 {seconds % 3600 // 60} 分"
    if seconds >= 60:
        return f"{seconds // 60} 分 {seconds % 60} 秒"
    return f"{seconds} 秒"


#: 兼容早期前端传来的状态过滤值（旧版把"访问票过期"单独当一种状态）
_STATE_ALIASES = {"access_expired": "ready", "invalid": "refresh_expired"}


def list_accounts(status: str = "", keyword: str = "", limit: int = 100) -> list[dict]:
    want = _STATE_ALIASES.get(status, status)
    rows = _account_rows("ORDER BY a.status DESC, a.id ASC LIMIT ?", (limit,))
    playback = playback_stats.read(r["id"] for r in rows)
    out = []
    for r in rows:
        r2 = public(r, playback=playback[r["id"]])
        if want and r2["state"] != want:
            continue
        if keyword:
            hay = " ".join(str(r.get(k) or "") for k in ("nick", "uin", "openid", "vuserid", "phone", "remark", "source"))
            if keyword.lower() not in hay.lower():
                continue
        out.append(r2)
    return out


def get(account_id: int) -> dict | None:
    rows = _account_rows("WHERE a.id=?", (account_id,))
    return rows[0] if rows else None


def stats() -> dict[str, int]:
    rows = db.rows("SELECT id, status, health, expire_at, refresh_expire_at FROM accounts")
    states = [account_state(r) for r in rows]
    playback = playback_stats.read(r["id"] for r in rows)
    rates = [p["success_rate"] for p in playback.values() if p["success_rate"] is not None]
    return {
        "total": len(rows),
        # 网关现在就能用的号（含"令牌已到期、取流时自动续期"的号）
        "ready": sum(1 for s in states if s == "ready"),
        # 只有续期票也过期 / 登录态被上游拒绝才算"需要重新扫码"
        "expired": sum(1 for s in states if s == "refresh_expired"),
        "refresh_expired": sum(1 for s in states if s == "refresh_expired"),
        "disabled": sum(1 for s in states if s == "disabled"),
        "vip": db.row("SELECT COUNT(*) c FROM accounts WHERE is_vip=1 AND status=1")["c"],
        # 现在就该续期的账号数（定时保活的工作量），后台用它显示"待续期"
        "due": sum(1 for r in rows if refresh_due(r)),
        "avg_health": round(sum(rates) / len(rates)) if rates else 0,
    }


# ---------------------------------------------------------------------------
# 写入
# ---------------------------------------------------------------------------
def register_from_user(
    user: dict,
    tok: dict,
    *,
    source: str = "manual",
    vip_expire_at: int | None = None,
    identity: dict | None = None,
    guid: str = "",
    devid: str = "",
    device_model: str = "",
    platform: str = DEFAULT_PLATFORM,
    sdtfrom: str = DEFAULT_SDTFROM,
    remark: str = "",
) -> int:
    """把一个已登录账号登记进账号池（扫码确认后就走这里）。

    `identity` 必须与登录时 `AuthCenter/Login` 的 `dev_info` 是同一组；
    不传时按 owner（登录类型 + uin/openid/vuserid）取/建设备身份。
    """
    ident = identity
    if ident:
        if guid and str(ident.get("guid") or "") != str(guid):
            raise ident_mod.IdentityError(
                f"账号身份冲突：登录 guid={guid}，落库身份 guid={ident.get('guid')}")
        # 账号标识（uin/openid/手机号）与设备 guid 建立别名，换标识也命中同一台设备。
        ident_mod.claim(ident["guid"], ident_mod.owner_for_user(user))
    else:
        ident = ident_mod.ensure(
            owner=ident_mod.owner_for_user(user),
            guid=guid,
            devid=devid,
            model=device_model or ident_mod.DEFAULT_MODEL,
            platform=platform,
            sdtfrom=sdtfrom,
        )

    guid = str(ident["guid"])
    devid = str(ident.get("devid") or f"dev_{guid[:12]}")
    device_model = str(ident.get("model") or device_model or ident_mod.DEFAULT_MODEL)
    platform = str(ident.get("platform") or platform or DEFAULT_PLATFORM)
    sdtfrom = str(ident.get("sdtfrom") or sdtfrom or DEFAULT_SDTFROM)
    qimei = str(ident.get("qimei36") or "")
    qimei16 = str(ident.get("qimei16") or (qimei[:16] if qimei else ""))

    return db.execute(
        "INSERT INTO accounts(source,login_type,uin,openid,nick,avatar,vuserid,"
        "access_token,refresh_token,expire_at,refresh_expire_at,is_vip,vip_type,vip_expire_at,guid,devid,"
        "device_model,platform,sdtfrom,qimei,qimei16,status,health,created_at,user_id,remark)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,100,?,?,?)",
        (
            source,
            int(user.get("login_type") or 0),
            user.get("uin"),
            user.get("openid"),
            user.get("nick"),
            user.get("avatar"),
            user.get("vuserid"),
            tok["access_token"],
            tok["refresh_token"],
            tok["expire_at"],
            tok["refresh_expire_at"],
            int(user.get("is_vip") or 0),
            int(user.get("vip_type") or 0),
            vip_expire_at,
            guid,
            devid,
            device_model,
            platform,
            sdtfrom,
            qimei,
            qimei16,
            db.now(),
            user.get("id"),
            remark,
        ),
    )


def register_external(
    *,
    login_type: int,
    ident: str,
    nick: str = "",
    avatar: str = "",
    access_token: str = "",
    refresh_token: str = "",
    expire_at: int = 0,
    is_vip: int = 0,
    vip_type: int = 0,
    vip_expire_at: int | None = None,
    guid: str = "",
    devid: str = "",
    identity: dict | None = None,
    source: str = "client-login",
    remark: str = "",
    vusession: str = "",
) -> tuple[int | None, str]:
    """把"客户端方式登录"拿到的**真实账号**登记进账号池。

    与 import_account 的区别：这里会同时
      ① 建/找本地用户，② 把真实票据登记进 tokens 表（网关原样使用），
      ③ 写 accounts 表并标记来源（client-login / oauth / real-ticket）。

    ⚠️ `guid` 不再用 `md5(access_token)` 兜底：必须传入登录时用的身份，
    或由 owner（uin/openid）复用同一组设备身份（见 server/identity.py）。
    """
    if not access_token:
        return None, "缺少 access_token（登录未成功）"
    if db.row("SELECT id FROM accounts WHERE access_token=?", (access_token,)):
        return None, "该账号已在池中"

    from .routers.auth import LOGIN_TYPE_PHONE, LOGIN_TYPE_QQ, LOGIN_TYPE_WX, find_or_create_user

    lt = {1: LOGIN_TYPE_QQ, 2: LOGIN_TYPE_WX, 3: LOGIN_TYPE_PHONE}.get(int(login_type), LOGIN_TYPE_QQ)
    user, _new = find_or_create_user(lt, ident or (nick or "client"), nick=nick, avatar=avatar)
    if is_vip or vip_type:
        db.execute("UPDATE users SET is_vip=?, vip_type=? WHERE id=?", (int(is_vip), int(vip_type), user["id"]))
        user = db.row("SELECT * FROM users WHERE id=?", (user["id"],))

    ident_obj = identity or ident_mod.ensure(
        owner=ident_mod.owner_for_ident(lt, ident),
        guid=guid,
        devid=devid,
        platform=DEFAULT_PLATFORM,
        sdtfrom=DEFAULT_SDTFROM,
    )
    if guid and str(ident_obj.get("guid") or "") != str(guid):
        raise ident_mod.IdentityError(
            f"账号身份冲突：登录 guid={guid}，落库身份 guid={ident_obj.get('guid')}")
    guid = str(ident_obj["guid"])
    devid = str(ident_obj.get("devid") or f"dev_{guid[:12]}")
    tok = security.adopt_tokens(
        user["id"], access_token, refresh_token,
        access_expire_at=expire_at,
        device={"device_id": devid, "guid": guid, "sdtfrom": DEFAULT_SDTFROM,
                "platform": DEFAULT_PLATFORM, "app_ver": settings_service.app_version_code()},
        source=source,
    )
    account_id = register_from_user(
        user, tok, source=source, identity=ident_obj,
        vip_expire_at=vip_expire_at,
        remark=remark or "客户端登录（真实票据）",
    )
    if vusession:
        # openid_token 列复用为"会话票据"（web 端 getinfo 认 vqq_vusession）
        db.execute("UPDATE accounts SET openid_token=? WHERE id=?", (vusession, account_id))
    return account_id, "ok"



def _assign_qimei(access_token: str) -> str:
    """给老账号补 QIMEI36（新链路在登录前就由 identity.ensure 注册）。

    真实注册由 `qimei_gen.acquire()` 负责；`TVK_QIMEI_LOCAL=1` 才允许本地回退。
    """
    try:
        from . import qimei_gen
    except Exception:
        return ""
    row = db.row("SELECT id, vuserid, uin, openid, guid, qimei, qimei16 "
                 "FROM accounts WHERE access_token=? ORDER BY id DESC LIMIT 1",
                 (access_token,))
    if not row:
        return ""
    return qimei_gen.ensure_qimei(dict(row))


def import_account(
    *,
    access_token: str,
    refresh_token: str = "",
    nick: str = "手动导入",
    avatar: str = "",
    login_type: int = 1,
    uin: str = "",
    openid: str = "",
    vuserid: str = "",
    is_vip: int = 0,
    vip_type: int = 0,
    vip_expire_at: int | None = None,
    expire_at: int = 0,
    guid: str = "",
    identity: dict | None = None,
    qimei36: str = "",
    qimei16: str = "",
    devid: str = "",
    device_model: str = "",
    platform: str = DEFAULT_PLATFORM,
    sdtfrom: str = DEFAULT_SDTFROM,
    force_rebind: bool = False,
    remark: str = "手动导入",
) -> tuple[bool, str]:
    """手动导入一个已有令牌的账号（例如从真机抓包/其他系统迁移过来）。

    尽量把真机的 `guid + qimei36 + devid + device_model` 一起导入；
    没给时按 uin/openid 复用同一组设备身份（不会每次导入都换设备）。
    """
    if not access_token:
        return False, "access_token 不能为空"
    if vip_expire_at is not None:
        vip_expire_at = parse_vip_expire_at(vip_expire_at)
    if db.row("SELECT id FROM accounts WHERE access_token=?", (access_token,)):
        return False, "该 access_token 已在账号池中"
    t = db.now()
    expire_at = expire_at or (t + 3600 * 24)

    # 关联/创建一个本地账号，保证网关带 Bearer 请求时上游能识别身份
    from .routers.auth import LOGIN_TYPE_PHONE, LOGIN_TYPE_QQ, LOGIN_TYPE_WX, find_or_create_user

    lt = {1: LOGIN_TYPE_QQ, 2: LOGIN_TYPE_WX, 3: LOGIN_TYPE_PHONE}.get(login_type, LOGIN_TYPE_QQ)
    ident = uin or openid or vuserid or ("imported_" + access_token[-6:])
    user, _is_new = find_or_create_user(lt, ident, nick=nick, avatar=avatar or "/static/assets/avatar/5.png")

    owner = ident_mod.owner_for_ident(lt, uin or openid or vuserid)
    if not owner:
        owner = "import:" + hashlib.md5(access_token.encode()).hexdigest()[:16]
    ident_obj = identity or ident_mod.ensure(
        owner=owner,
        guid=guid,
        qimei36=qimei36,
        qimei16=qimei16,
        devid=devid,
        model=device_model or "Imported Device",
        platform=platform,
        sdtfrom=sdtfrom,
        force_rebind=force_rebind,
    )
    if guid and str(ident_obj.get("guid") or "") != str(guid):
        raise ident_mod.IdentityError(
            f"账号身份冲突：导入 guid={guid}，落库身份 guid={ident_obj.get('guid')}")

    guid = str(ident_obj["guid"])
    devid = str(ident_obj.get("devid") or f"dev_{guid[:12]}")
    device_model = str(ident_obj.get("model") or device_model or "Imported Device")
    platform = str(ident_obj.get("platform") or platform)
    sdtfrom = str(ident_obj.get("sdtfrom") or sdtfrom)
    qimei = str(ident_obj.get("qimei36") or "")
    qimei16 = str(ident_obj.get("qimei16") or (qimei[:16] if qimei else ""))

    db.execute(
        "INSERT INTO accounts(source,login_type,uin,openid,nick,avatar,vuserid,access_token,"
        "refresh_token,expire_at,refresh_expire_at,is_vip,vip_type,vip_expire_at,guid,devid,device_model,"
        "platform,sdtfrom,qimei,qimei16,status,health,created_at,remark,user_id)"
        " VALUES('manual',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,100,?,?,?)",
        (
            login_type,
            uin,
            openid,
            nick,
            avatar or "/static/assets/avatar/5.png",
            vuserid or user.get("vuserid") or "",
            access_token,
            refresh_token,
            expire_at,
            expire_at + 86400 * 30,
            is_vip,
            vip_type,
            vip_expire_at,
            guid,
            devid,
            device_model,
            platform,
            sdtfrom,
            qimei,
            qimei16,
            t,
            remark,
            user.get("id"),
        ),
    )
    return True, "导入成功"


def set_status(account_id: int, status: int) -> bool:
    db.execute("UPDATE accounts SET status=? WHERE id=?", (status, account_id))
    return True


def set_remark(account_id: int, remark: str) -> bool:
    db.execute("UPDATE accounts SET remark=? WHERE id=?", (remark, account_id))
    return True


def delete(account_id: int) -> bool:
    db.execute("DELETE FROM accounts WHERE id=?", (account_id,))
    return True


# ---------------------------------------------------------------------------
# 账号池票据 ↔ 本机令牌表（tokens）的对应关系
#
# 两套东西必须分清：
#   * accounts.access_token / refresh_token（或 vusession / vurefresh）= 扫码得到的真实腾讯票，
#     **网关取流用的就是它**，续期只更新 accounts，从不回写 tokens；
#   * tokens 表 = /api/v1/auth/* 模拟客户端登录签发的票，其中 vqq_at_* 是本机自签的假票，
#     网关永远不会使用。
#
# 以前后台"令牌与保活"页只按 user_id 把两者摆在一起，看起来像是账号池的票，
# 实际是一堆历史票和假票。这里提供一套精确匹配 + 同步/清理工具。
# ---------------------------------------------------------------------------
def token_for_account(row: dict) -> dict | None:
    """找这条账号池记录在本机 `tokens` 表里对应的那一行（可能已被轮换）。

    匹配优先级：refresh_token → access_token → (guid, devid)。
    refresh 是长期票、很少变，所以它最稳；access 每次续期都会轮换，
    只有当 account 与 tokens 刚好同源时才对得上。
    """
    if not row:
        return None
    rt = str(row.get("vurefresh") or row.get("refresh_token") or "")
    if rt:
        hit = db.row("SELECT * FROM tokens WHERE refresh_token=? ORDER BY id DESC LIMIT 1", (rt,))
        if hit:
            return hit
    at = str(row.get("vusession") or row.get("access_token") or "")
    if at:
        hit = db.row("SELECT * FROM tokens WHERE access_token=? ORDER BY id DESC LIMIT 1", (at,))
        if hit:
            return hit
    guid = str(row.get("guid") or "")
    devid = str(row.get("devid") or "")
    if guid:
        hit = db.row(
            "SELECT * FROM tokens WHERE guid=? AND COALESCE(device_id,'')=? ORDER BY id DESC LIMIT 1",
            (guid, devid),
        )
        if hit:
            return hit
    return None


def account_for_token(*, access_token: str = "", refresh_token: str = "",
                      guid: str = "", devid: str = "") -> dict | None:
    """反过来：这张本机令牌是不是某个账号池账号"正在用"的票。"""
    if access_token:
        hit = db.row(
            "SELECT * FROM accounts WHERE access_token=? OR vusession=? ORDER BY id DESC LIMIT 1",
            (access_token, access_token),
        )
        if hit:
            return hit
    if refresh_token:
        hit = db.row(
            "SELECT * FROM accounts WHERE refresh_token=? OR vurefresh=? ORDER BY id DESC LIMIT 1",
            (refresh_token, refresh_token),
        )
        if hit:
            return hit
    if guid:
        hit = db.row(
            "SELECT * FROM accounts WHERE guid=? AND COALESCE(devid,'')=? ORDER BY id DESC LIMIT 1",
            (guid, devid),
        )
        if hit:
            return hit
    return None


def sync_token_rows(*, prune_orphans: bool = True) -> dict[str, Any]:
    """把账号池当前票同步进 `tokens`，并按需清掉对不上的旧票。

    做的事：

    1. **同步**：每个账号池账号若有对应 token 行，就把 `access_token / refresh_token /
       expire_at / refresh_expire_at` 更新成账号池当前值（续期后的新票）；
       没有就新建一行（user_id 用账号的 user_id，没有就找/建一个占位用户）。
    2. **清理（prune_orphans=True）**：
       * 指向已不存在用户的孤儿令牌；
       * 属于某账号池账号、但已被轮换掉的历史票（再拿去请求上游必然失败）。
    3. **不动** `vqq_at_*` 本机自签票（`/api/v1/auth/*` 联调还在用）。
    """
    synced = created = 0
    pruned_orphans = pruned_rotated = 0
    rows = db.rows("SELECT * FROM accounts ORDER BY id")
    for row in rows:
        at = str(row.get("vusession") or row.get("access_token") or "")
        rt = str(row.get("vurefresh") or row.get("refresh_token") or "")
        if not at:
            continue
        tok = token_for_account(row)
        if tok:
            db.execute(
                "UPDATE tokens SET access_token=?, refresh_token=?, expire_at=?, refresh_expire_at=?,"
                " revoked=0 WHERE id=?",
                (at, rt or tok["refresh_token"], int(row.get("expire_at") or 0),
                 int(row.get("refresh_expire_at") or 0), tok["id"]),
            )
            synced += 1
            continue
        uid = _as_int(row.get("user_id"))
        if not uid or not db.row("SELECT id FROM users WHERE id=?", (uid,)):
            continue
        db.execute(
            "INSERT INTO tokens(user_id,access_token,refresh_token,expire_at,refresh_expire_at,"
            "device_id,guid,sdtfrom,platform,app_ver,created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (uid, at, rt or ("vqq_rt_sync_" + str(row.get("id"))), int(row.get("expire_at") or 0),
             int(row.get("refresh_expire_at") or 0), row.get("devid"), row.get("guid"),
             row.get("sdtfrom"), row.get("platform"), "account-sync", db.now()),
        )
        created += 1

    if prune_orphans:
        pruned_orphans = db.row(
            "SELECT COUNT(*) c FROM tokens t WHERE NOT EXISTS (SELECT 1 FROM users u WHERE u.id=t.user_id)"
        )["c"]
        if pruned_orphans:
            db.execute("DELETE FROM tokens WHERE user_id NOT IN (SELECT id FROM users)")
        # 被轮换掉的历史票：refresh 对得上某个账号池账号，但 access 已经不是当前票
        stale = db.rows(
            "SELECT t.id FROM tokens t WHERE t.access_token NOT LIKE 'vqq_at_%'"
            " AND EXISTS (SELECT 1 FROM accounts a WHERE (a.refresh_token=t.refresh_token"
            "   OR a.vurefresh=t.refresh_token) AND COALESCE(a.access_token,'')<>t.access_token"
            "   AND COALESCE(a.vusession,'')<>t.access_token)"
        )
        if stale:
            marks = ",".join("?" * len(stale))
            db.execute(f"DELETE FROM tokens WHERE id IN ({marks})", [s["id"] for s in stale])
            pruned_rotated = len(stale)

    return {
        "msg": (f"同步 {synced + created} 个账号票据"
                + (f"，清理孤儿令牌 {pruned_orphans} 条、轮换旧票 {pruned_rotated} 条" if prune_orphans else "")),
        "synced": synced,
        "created": created,
        "pruned_orphans": pruned_orphans,
        "pruned_rotated": pruned_rotated,
    }


def mark_success(account_id: int) -> None:
    playback_stats.record(account_id, "success")


def mark_fail(account_id: int, error: str, *, account_related: bool | None = None) -> None:
    if account_related is None:
        account_related = playback_stats.account_failure(error)
    playback_stats.record(account_id, "failed" if account_related else "excluded", error=error)


# ---------------------------------------------------------------------------
# 令牌续期
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# 真实续期（anywhere_door.Account/Refresh）
# ---------------------------------------------------------------------------
def _read_varint(b: bytes, i: int) -> tuple[int, int]:
    shift = val = 0
    while True:
        x = b[i]
        i += 1
        val |= (x & 0x7F) << shift
        if not x & 0x80:
            return val, i
        shift += 7


def _pb_parse(b: bytes) -> dict[int, object]:
    out: dict[int, object] = {}
    i = 0
    while i < len(b):
        key, i = _read_varint(b, i)
        fno, wt = key >> 3, key & 7
        if wt == 0:
            out[fno], i = _read_varint(b, i)
        elif wt == 2:
            ln, i = _read_varint(b, i)
            out[fno] = b[i:i + ln]
            i += ln
        elif wt == 5:
            out[fno] = b[i:i + 4]
            i += 4
        elif wt == 1:
            out[fno] = b[i:i + 8]
            i += 8
        else:
            break
    return out


def is_real_credential(row: dict) -> bool:
    """判断是不是 anywhere_door 签发的真实凭证（而不是本地签的假票）。"""
    rt = str(row.get("vurefresh") or row.get("refresh_token") or "")
    tok = str(row.get("vusession") or row.get("access_token") or "")
    if len(rt) < 40:
        return False
    # 本地 security.issue_tokens 签的票形如 vqq_rt_* / vqq_at_*
    if rt.startswith("vqq_") or tok.startswith("vqq_"):
        return False
    return True


REAL_REFRESH_TIMEOUT = float(os.getenv("TVK_KEEPALIVE_HTTP_TIMEOUT", "20"))


def _as_int(value: Any, default: int = 0) -> int:
    """单元格 → int。None / 空串 / `vuserid_10001` 这类脏值一律回退 default。"""
    try:
        text = str(value if value is not None else "").strip()
        return int(text) if text else default
    except (TypeError, ValueError):
        return default


def _vuid_of(row: dict) -> int:
    """账号的 vuid：优先 vuserid，其次 uin；非数字（历史数据里的 `vuserid_10001`）自动跳过。"""
    for key in ("vuserid", "uin", "vuid"):
        value = _as_int(row.get(key))
        if value > 0:
            return value
    return 0


# 同一账号同一时刻只允许一个续期请求：Account/Refresh 会**轮换 vsession**，
# 并发续期会出现"后写库的票 ≠ 上游实际有效的票"，账号随即变砖。
_REFRESH_LOCKS: dict[int, threading.Lock] = {}
_REFRESH_LOCKS_GUARD = threading.Lock()


def _account_lock(account_id: Any) -> threading.Lock:
    key = _as_int(account_id)
    with _REFRESH_LOCKS_GUARD:
        lock = _REFRESH_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _REFRESH_LOCKS[key] = lock
        return lock


def _classify_refresh(status_code: int, trpc_ret: str, trpc_msg: str) -> str:
    """续期失败分类：临时（网络/5xx/429/上游忙）→ transient；其余 → upstream（被拒）。"""
    if status_code >= 500 or status_code == 429:
        return "transient"
    text = f"{trpc_ret} {trpc_msg}".lower()
    if any(k in text for k in ("timeout", "unavailable", "internal", "busy", "retry", "too many")):
        return "transient"
    return "upstream"


def _refresh_request_body(row: dict) -> tuple[bytes, str]:
    """原始 KMM 结构：vuid / vusession / vurefresh 平铺。

    ⚠️ **不要**再带 `sign_info`（字段 5）。该字段在协议里声明为 `bytes`，但服务端按
    `RefreshRequest` 的 message 去解 —— 传嵌套 pb 会直接回
    `ret=1 "service codec Unmarshal: proto: cannot parse invalid wire-format data"`。
    历史代码（以及 tools/verify_refresh_manual.py）恰恰传了它，所以以前的"续期"其实
    一直是**被服务端拒绝后又被误判成 1110001**（详见 docs/45）。
    """
    from . import applogin

    vuid = _vuid_of(row)
    body = applogin.pb_encode({
        "vuid": (1, "int64"), "vusession": (2, "string"), "vurefresh": (3, "string"),
    }, {"vuid": vuid,
        "vusession": str(row.get("vusession") or row.get("access_token") or ""),
        "vurefresh": str(row.get("vurefresh") or row.get("refresh_token") or "")})
    return body, "raw"


def _wrapped_refresh_body(row: dict, key_type: int, *, with_vsession: bool = True) -> bytes:
    """KMM 包装结构：`RefreshRequest{req: <RefreshTokenRequest 字节>, version: 1}`。

    APK 里 `protocol.vb.pb.kmm.RefreshRequest` 只有两个字段：
    1 = `req`(bytes)、2 = `version`(int)；真正的刷新内容（`RefreshTokenRequest`，
    含 `login_token_list[].refresh_value`）序列化后塞进 `req`。
    App 的"长期换票"就是走这个形状——`refresh_value` 是长期刷新票，不依赖 vsession 是否新鲜。
    """
    from . import applogin, proto

    vuid = _vuid_of(row)
    dev = {"plat_type": 10201, "guid": str(row.get("guid") or ""),
           "devid": str(row.get("devid") or ""), "qimei36": str(row.get("qimei") or "")}
    token: dict[str, Any] = {
        "token_key_type": int(key_type),
        "token_uin": vuid,
        "refresh_value": str(row.get("vurefresh") or row.get("refresh_token") or ""),
    }
    if with_vsession:
        token["token_value"] = str(row.get("vusession") or row.get("access_token") or "")
    inner = proto.encode(proto.REFRESH_REQUEST, {
        "dev_info": dev,
        "login_token_list": [token],
        "refreshtype_mask": 3,
        "use_video_server_token": True,
        "user_quick_login": True,
        "source": 1,                       # SOURCE_QUICK_LOGIN：冷启动/长期票换票
    })
    return applogin.pb_encode(applogin.KMM_REFRESH_ENVELOPE,
                              {"req": inner, "version": 1})


def _post_refresh(head: bytes, body: bytes) -> dict[str, Any]:
    """发一次 Account/Refresh，返回 `{status, content, ret, err}`（网络异常单独标记）。"""
    from . import upstream

    from . import applogin

    headers = dict(applogin.REQUIRED_HEADERS)
    headers["Content-Type"] = applogin.CONTENT_TYPE_PB
    headers["Accept"] = "*/*"
    headers["trpc-trans-info"] = applogin.head_trans_info(head)
    try:
        with upstream.client(timeout=REAL_REFRESH_TIMEOUT, verify=False,
                          follow_redirects=True) as c:
            r = c.post(f"https://{applogin.HOST_TRANSPARENT}"
                       "/trpc.anywhere_door.account.Account/Refresh",
                       headers=headers, content=body)
    except Exception as exc:  # noqa: BLE001
        return {"network": True, "error": f"{type(exc).__name__}: {str(exc)[:200]}"}
    ret = str(r.headers.get("trpc-func-ret") or r.headers.get("trpc-ret") or "").strip()
    err = str(r.headers.get("trpc-error-msg") or "").strip()
    return {"status": r.status_code, "content": r.content, "ret": ret, "err": err}


def _extract_refresh(content: bytes) -> dict[str, Any]:
    """从 Refresh 响应里取新票与奖励字段。

    字段表（`classes19/com/tencent/video/login/kmm/RefreshResponse`，Wire 适配器）：
        1 vuid · 2 vusession · 3 vusession_expire_timestamp · 4 vurefresh
        5 third_info{1 third_type, 2 app_id, 3 open_id, 4 access_token, 5 refresh_token}
        6 user_info{1 user_nick, 2 user_head, 3 ?}
        7 fvip_info · 8 extra_info{1 im_token}
        **9 不在协议里** —— 实测返回 7200，是服务端附带的 TTL 提示（客户端不读）。
    """
    d = _pb_parse(content)
    new_sess = ((d.get(2) or b"").decode("utf-8", "replace").strip()
                if isinstance(d.get(2), bytes) else "")
    new_ref = ((d.get(4) or b"").decode("utf-8", "replace").strip()
               if isinstance(d.get(4), bytes) else "")

    third_raw = d.get(5)
    third = _pb_parse(third_raw) if isinstance(third_raw, bytes) else {}
    openid_new = (third.get(3) or b"").decode("utf-8", "replace").strip() \
        if isinstance(third.get(3), bytes) else ""
    third_rt = (third.get(5) or b"").decode("utf-8", "replace").strip() \
        if isinstance(third.get(5), bytes) else ""

    user_raw = d.get(6)
    user = _pb_parse(user_raw) if isinstance(user_raw, bytes) else {}
    nick_new = (user.get(1) or b"").decode("utf-8", "replace").strip() \
        if isinstance(user.get(1), bytes) else ""
    head_url = (user.get(2) or b"").decode("utf-8", "replace").strip() \
        if isinstance(user.get(2), bytes) else ""
    if not head_url.startswith(("http://", "https://")):
        head_url = ""

    extra_raw = d.get(8)
    extra = _pb_parse(extra_raw) if isinstance(extra_raw, bytes) else {}
    im_token = (extra.get(1) or b"").decode("utf-8", "replace").strip() \
        if isinstance(extra.get(1), bytes) else ""

    return {"vusession": new_sess, "vurefresh": new_ref, "expire": d.get(3),
            "ttl": d.get(9) if isinstance(d.get(9), int) else 0,
            "openid": openid_new, "third_refresh_token": third_rt,
            "nick": nick_new, "avatar": head_url, "im_token": im_token,
            "fields": sorted(d.keys())}


#: 这些错误码意味着"当前会话状态不行"，值得再用长期票（包装结构）试一次
_LONGTERM_RETRY_HINTS = {"1110001", "1110003", "1100999", ""}


def _try_refresh_requests(row: dict) -> dict[str, Any]:
    """先发原始结构；被上游拒绝时再按 App 的"长期换票"形状重试。

    返回 `{ok, via, ...}`；`via` 记录是哪一种结构成功（raw / wrapped:4 / …），
    失败时 `error` 里带上每次的 trpc 码，方便后台定位。
    """
    import httpx  # noqa: F401  (确认依赖存在，便于错误提示)

    from . import applogin

    device = {"guid": row.get("guid") or "", "devid": row.get("devid") or "",
              "model": row.get("device_model") or "", "qimei36": row.get("qimei") or ""}
    head = applogin.build_request_head(platform=4, func="Refresh", device=device)

    # 顺序（2026-11-30 实测确定，见 docs/45）：
    #   1. raw：vuid/vusession/vurefresh 平铺，**不带 sign_info** —— 活会话下唯一稳定成功
    #   2. wrapped:4：App 的 RefreshRequest{req,version} 包装（key_type=4）
    #   3. wrapped-rt:4：只带 vurefresh 的长期票形状
    #   4. wrapped:34：VIDEO_SAFE
    body, name = _refresh_request_body(row)
    attempts = [
        (name, body),
        ("wrapped:4", _wrapped_refresh_body(row, 4)),
        ("wrapped-rt:4", _wrapped_refresh_body(row, 4, with_vsession=False)),
        ("wrapped:34", _wrapped_refresh_body(row, 34)),
    ]

    errors: list[str] = []
    saw_upstream = False
    for name, body in attempts:
        got = _post_refresh(head, body)
        if got.get("network"):
            errors.append(f"{name}=network({got.get('error')})")
            continue
        if got.get("status") != 200 or got.get("ret") or got.get("err"):
            errors.append(f"{name}={got.get('ret') or got.get('status')}"
                          + (f"({got['err']})" if got.get("err") else ""))
            saw_upstream = True
            continue
        parsed = _extract_refresh(got.get("content") or b"")
        if parsed["vusession"]:
            return {"ok": True, "kind": "ok", "via": name, **parsed,
                    "attempts": errors}
        errors.append(f"{name}=no_vsession(fields={parsed['fields']})")
        saw_upstream = True
    # 只要有任意一次是"上游明确拒绝"，就按失效处理；全都连不上才当临时故障
    return {"ok": False, "kind": "upstream" if saw_upstream else "network",
            "error": "; ".join(errors)[:600], "attempts": errors}


def refresh_real(row: dict) -> dict[str, Any]:
    """调 anywhere_door.Account/Refresh 续期，成功后**立刻把新 vsession 写回库**。

    返回 `{"ok": bool, "kind": "ok|network|transient|upstream|invalid", "error": str, ...}`。

    两种请求形状都试（见 `_try_refresh_requests`）：
      1. `raw`：vuid/vusession/vurefresh 平铺（历史实现）；
      2. `wrapped`：`RefreshRequest{req: RefreshTokenRequest, version}` —— App 的真实形状，
         `refresh_value` 放长期刷新票，**不依赖 vsession 是否新鲜**，这是"长期换票"的关键。

    为什么必须落库：该接口会**轮换 vsession**（docs/25 §2），旧票随即失效。
    只把新票记到日志/临时文件里，账号就会"看起来正常、实际已掉权限"。
    """
    account_id = _as_int(row.get("id"))
    with _account_lock(account_id):
        fresh = get(account_id) or row
        # 别的线程/定时任务刚续过：直接复用，别拿同一份 vurefresh 再轮换一次
        if (_as_int(fresh.get("expire_at")) > db.now() + 60
                and _as_int(fresh.get("last_refresh_at")) > _as_int(row.get("last_refresh_at"))):
            return {"ok": True, "kind": "ok", "reused": True,
                    "vusession": fresh.get("access_token"),
                    "vurefresh": fresh.get("refresh_token"),
                    "expire": fresh.get("expire_at")}

        vuid = _vuid_of(fresh)
        vsess = str(fresh.get("vusession") or fresh.get("access_token") or "")
        vref = str(fresh.get("vurefresh") or fresh.get("refresh_token") or "")
        if not (vuid and vsess and vref):
            return {"ok": False, "kind": "invalid",
                    "error": "缺少 vuid / vusession / vurefresh，无法调用 Account/Refresh"}

        try:
            got = _try_refresh_requests(fresh)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "kind": "network", "error": f"{type(exc).__name__}: {exc}"}
        if not got.get("ok"):
            error = str(got.get("error") or "未知错误")
            kind = str(got.get("kind") or "upstream")
            # 网络类错误：保留原票重试；上游拒绝：这条会话真的没了
            if "network(" in error and "=111" not in error and "no_vsession" not in error:
                return {"ok": False, "kind": "network", "error": error}
            return {"ok": False, "kind": kind, "error": error,
                    "attempts": got.get("attempts")}

        new_sess = str(got.get("vusession") or "")
        new_ref = str(got.get("vurefresh") or "")
        exp = got.get("expire")
        ttl = int(got.get("ttl") or 0)
        openid_new = str(got.get("openid") or "")
        head_url = str(got.get("avatar") or "")
        nick_new = str(got.get("nick") or "")
        im_token = str(got.get("im_token") or "")
        third_rt = str(got.get("third_refresh_token") or "")
        via = str(got.get("via") or "raw")

        t = db.now()
        expire_at = exp if isinstance(exp, int) and exp > 10 ** 9 else (t + (ttl or 7200))
        sets = ["access_token=?", "vusession=?", "refresh_token=?", "vurefresh=?",
                "expire_at=?", "refresh_expire_at=?", "last_refresh_at=?", "last_error=''",
                "refresh_via=?",
                # 手工停用（status=0）不要被续期偷偷复活；只有"失效"(-1)才恢复为启用
                "status=CASE WHEN status<0 THEN 1 ELSE status END"]
        args: list[Any] = [new_sess, new_sess, new_ref or vref, new_ref or vref,
                           expire_at, t + 86400 * 30, t, via]
        if openid_new and not str(fresh.get("openid") or "").strip():
            sets.append("openid=?")
            args.append(openid_new[:200])
        if nick_new and not str(fresh.get("nick") or "").strip():
            sets.append("nick=?")
            args.append(nick_new[:200])
        if head_url and not str(fresh.get("avatar") or "").strip():
            sets.append("avatar=?")
            args.append(head_url[:500])
        # 服务端在续期响应里会回 `third_info.refresh_token`（QQ 侧刷新票）与
        # `extra_info.im_token`；App 会把它们存下来用于"冷启动快速登录"，这里同样落库，
        # 避免下次冷启动缺票（导出的迁移包也会带上）。
        if third_rt:
            sets.append("third_refresh_token=?")
            args.append(third_rt[:400])
        if im_token:
            sets.append("im_token=?")
            args.append(im_token[:2000])
        args.append(account_id)
        db.execute(f"UPDATE accounts SET {', '.join(sets)} WHERE id=?", args)

        if fresh.get("user_id") and (head_url or nick_new):
            db.execute(
                "UPDATE users SET avatar=CASE WHEN avatar IS NULL OR avatar='' THEN ? ELSE avatar END,"
                " nick=CASE WHEN nick IS NULL OR nick='' THEN ? ELSE nick END WHERE id=?",
                (head_url[:500], nick_new[:200], fresh["user_id"]))
        return {"ok": True, "kind": "ok", "vusession": new_sess,
                "vurefresh": new_ref or vref, "expire": expire_at,
                "ttl": ttl, "via": via, "openid": openid_new, "avatar": head_url}


def ensure_token(row: dict, *, force: bool = False, refresh_before: int = 60) -> tuple[dict, str]:
    """确保账号令牌可用：临近/已过期就用 refresh_token 续期。

    `refresh_before`：剩余有效期小于它就去续期（默认 60s，即"快过期才续"）。
    定时保活会传 `lead`（默认 1800s）——**必须提前续期**：真实 vsession 只有 2 小时，
    过期之后再调 `Account/Refresh` 会被上游判 `1110001 登录态异常`，账号只能重新扫码。

    返回 `(账号行, state)`，state 取值：

    | state | 含义 | 后续处理 |
    |---|---|---|
    | `ok` | 令牌仍有效，没动 | 继续用 |
    | `refreshed` | 已续期（可能轮换了 vsession） | 用返回的新行 |
    | `reissued` | 本地令牌表里没有对应记录，已重签（仅本地票） | 继续用 |
    | `refresh_failed` | 续期请求失败（网络/上游临时故障） | 保留原票，下一轮自动重试 |
    | `failed` | 上游明确拒绝（登录态失效） | status=-1，需重新扫码 |
    | `refresh_expired` | refresh_token 本身过期 | status=-1，需重新扫码 |

    **关键**：真实续期失败时不能返回 `ok`（旧实现就是这么写的，导致后台显示
    "令牌仍有效"、批量保活统计为成功，而账号其实已经过期 21 小时）。
    """
    now = db.now()
    if _as_int(row.get("refresh_expire_at")) <= now:
        db.execute(
            "UPDATE accounts SET status=-1, last_error='refresh_token 已过期，请重新扫码' WHERE id=?",
            (row["id"],))
        return get(row["id"]) or row, "refresh_expired"

    if not force and _as_int(row.get("expire_at")) > now + max(0, int(refresh_before)):
        return row, "ok"

    # 真实（anywhere_door 签发）凭证：必须走真实续期并落库。
    # 否则下面的 security.find_refresh/issue_tokens 会用**本地假票**覆盖真实 vsession，
    # 导致账号看起来正常、实际已掉权限（fhd 掉回 shd 就是这么来的）。
    if is_real_credential(row):
        got = refresh_real(row)
        if got.get("ok"):
            return get(row["id"]) or row, "refreshed"
        error = str(got.get("error") or "未知错误")
        kind = str(got.get("kind") or "upstream")
        if kind == "invalid":
            # 凭证字段残缺（没有 vuserid / vsession / vurefresh），续期无从下手
            db.execute(
                "UPDATE accounts SET status=-1, last_error=? WHERE id=?",
                (f"凭证不完整，需重新扫码：{error}"[:400], row["id"]))
            return get(row["id"]) or row, "failed"
        if kind in ("network", "transient"):
            label = "网络异常" if kind == "network" else "上游临时故障"
            db.execute("UPDATE accounts SET last_error=? WHERE id=?",
                       (f"续期失败（{label}，稍后自动重试）：{error}"[:400], row["id"]))
            return row, "refresh_failed"
        # 上游明确拒绝：登录态已作废，只能重新扫码
        db.execute(
            "UPDATE accounts SET status=-1, last_error=? WHERE id=?",
            (f"登录态已失效，请重新扫码：{error}"[:400], row["id"]))
        return get(row["id"]) or row, "failed"

    rt = str(row.get("refresh_token") or "")
    tok = security.find_refresh(rt) if rt else None
    if tok:
        new = security.refresh_token(rt)
        if new:
            db.execute(
                "UPDATE accounts SET access_token=?, expire_at=?, last_refresh_at=?,"
                " status=CASE WHEN status<0 THEN 1 ELSE status END WHERE id=?",
                (new["access_token"], new["expire_at"], db.now(), row["id"]),
            )
            return get(row["id"]) or row, "refreshed"

    # 令牌表里没有对应记录（例如手动导入账号）：直接按账号信息重建一条令牌
    uid = row.get("user_id")
    if not uid:
        user = db.row("SELECT * FROM users WHERE uin=? OR openid=?",
                      (row.get("uin") or "", row.get("openid") or ""))
        uid = user["id"] if user else None
    if uid:
        issued = security.issue_tokens(
            uid,
            {"device_id": row.get("devid"), "guid": row.get("guid"), "sdtfrom": row.get("sdtfrom"),
             "platform": row.get("platform"), "app_ver": settings_service.app_version_code()},
        )
        db.execute(
            "UPDATE accounts SET access_token=?, refresh_token=?, expire_at=?, refresh_expire_at=?,"
            " last_refresh_at=?, status=CASE WHEN status<0 THEN 1 ELSE status END WHERE id=?",
            (issued["access_token"], issued["refresh_token"], issued["expire_at"],
             issued["refresh_expire_at"], db.now(), row["id"]),
        )
        return get(row["id"]) or row, "reissued"

    db.execute("UPDATE accounts SET status=-1, last_error='无法续期：缺少账号关联或 refresh_token' WHERE id=?",
               (row["id"],))
    return get(row["id"]) or row, "failed"


def refresh_due(row: dict, *, lead: int | None = None) -> bool:
    """这个账号现在该不该续期（供定时保活筛选）。"""
    if _as_int(row.get("status")) != 1:
        return False
    lead = KEEPALIVE_LEAD if lead is None else int(lead)
    now = db.now()
    if _as_int(row.get("refresh_expire_at")) <= now:
        return True                      # refresh 也过期了：至少要标成"需重新扫码"
    return _as_int(row.get("expire_at")) - now <= lead


def _summarize(rows: list[dict], states: list[tuple[dict, str]]) -> dict[str, Any]:
    out: dict[str, Any] = {"checked": len(rows), "refreshed": 0, "ok": 0,
                           "failed": 0, "transient": 0, "expired": 0, "items": []}
    for cur, state in states:
        cur = cur or {}
        if state in ("refreshed", "reissued"):
            out["refreshed"] += 1
        elif state == "ok":
            out["ok"] += 1
        elif state == "refresh_failed":
            out["transient"] += 1
        elif state == "refresh_expired":
            out["expired"] += 1
        else:
            out["failed"] += 1
        out["items"].append({
            "id": cur.get("id"),
            "nick": cur.get("nick"),
            "result": state,
            "error": str(cur.get("last_error") or "")[:300],
            "expire_in": max(0, _as_int(cur.get("expire_at")) - db.now()),
        })
    return out


def refresh_all(force: bool = False) -> dict[str, Any]:
    """批量保活：把所有启用账号的令牌续期/校验一遍（供后台按钮/定时任务调用）。

    单个账号异常**不能**拖垮整批：逐个 try/except，并把错误写进结果。
    """
    rows = db.rows("SELECT * FROM accounts WHERE status=1 ORDER BY id ASC")
    states: list[tuple[dict, str]] = []
    for r in rows:
        try:
            cur, state = ensure_token(r, force=force)
        except Exception as exc:  # noqa: BLE001
            db.execute("UPDATE accounts SET last_error=? WHERE id=?",
                       (f"续期异常：{type(exc).__name__}: {str(exc)[:200]}"[:400], r["id"]))
            cur, state = get(r["id"]) or r, "failed"
        states.append((cur, state))
    return _summarize(rows, states)


def keepalive_tick(*, force: bool = False, lead: int | None = None,
                   limit: int | None = None) -> dict[str, Any]:
    """定时保活的一轮：只处理"该续期"的账号，并把结果落到 service_settings。

    与 `refresh_all()` 的区别：这里不碰还新鲜的账号（避免每 5 分钟就轮换一次 vsession，
    无谓增加上游风控暴露面），只处理剩余有效期 < `lead` 或 refresh 已过期的。
    """
    started = db.now()
    started_ms = int(time.time() * 1000)
    rows = db.rows("SELECT * FROM accounts WHERE status=1 ORDER BY expire_at ASC, id ASC")
    lead = KEEPALIVE_LEAD if lead is None else int(lead)
    due = [r for r in rows if force or refresh_due(r, lead=lead)]
    limit = KEEPALIVE_MAX_PER_ROUND if limit is None else int(limit)
    batch = due[:max(0, limit)]

    states: list[tuple[dict, str]] = []
    for r in batch:
        try:
            # 关键：按 lead 提前续期，而不是等到过期才续
            # （过期后再调 Account/Refresh 会被上游判 1110001 登录态异常）
            cur, state = ensure_token(r, force=force, refresh_before=lead)
        except Exception as exc:  # noqa: BLE001
            db.execute("UPDATE accounts SET last_error=? WHERE id=?",
                       (f"续期异常：{type(exc).__name__}: {str(exc)[:200]}"[:400], r["id"]))
            cur, state = get(r["id"]) or r, "failed"
        states.append((cur, state))

    out = _summarize(rows, states)
    out.update({
        "started_at": started,
        "finished_at": db.now(),
        "due": len(due),
        "batch": len(batch),
        "lead": lead,
        "force": bool(force),
    })
    out["duration_ms"] = max(0, int(time.time() * 1000) - started_ms)
    # 只保留前 30 条明细，避免 service_settings 里存一大坨
    out["items"] = out["items"][:30]
    db.set_setting("keepalive_last_run", str(out["finished_at"]))
    db.set_setting("keepalive_last_result", json.dumps(out, ensure_ascii=False))
    return out


# ---------------------------------------------------------------------------
# 选择策略
# ---------------------------------------------------------------------------
def account_level(row: dict) -> int:
    """0=免费可用 1=VIP 2=SVIP。"""
    if int(row.get("vip_type") or 0) >= 2:
        return 2
    if int(row.get("vip_type") or 0) == 1 or int(row.get("is_vip") or 0) == 1:
        return 1
    return 0


def select(
    need_vip: bool = False,
    strategy: str = "vip_first",
    exclude: set[int] | None = None,
    need_level: int = 0,
    proxy_only: bool = True,
) -> dict | None:
    """按策略挑一个可用账号。

    need_level: 需要的会员等级（0 免费内容、1 VIP、2 SVIP）。
    proxy_only=True 时（默认）只挑**有资格**的号：付费内容必须用会员号。

    所有策略共用解析规则：账号等级高者优先，同等级选近 24 小时成功率高的。
    从未使用或只有排除样本的账号没有有效成功率，比较时按 100% 处理；这只是
    选号口径，不写回 ``playback_stats``，后台仍显示「无有效样本」。
    有有效样本但成功率低于 30% 的账号不参与本次选号，也不会因此被停用。
    兼容保留的策略名只用于等级与成功率都相同时的次序：round_robin 按最久
    未使用优先，least_fail 按同期账号失败次数少优先。
    """
    exclude = exclude or set()
    rows = db.rows("SELECT * FROM accounts WHERE status=1 ORDER BY id ASC")
    cand = [r for r in rows if r["id"] not in exclude and account_state(r) != "refresh_expired"]
    if need_vip and need_level < 1:
        need_level = 1
    if need_level > 0 and proxy_only:
        cand = [r for r in cand if account_level(r) >= need_level]
    if need_level > 0 and not proxy_only:
        # 调试模式：没会员号也允许降级处理，但会员号优先
        cand.sort(key=lambda r: -account_level(r))
    if not cand:
        return None
    playback = playback_stats.read(r["id"] for r in cand)

    def _rate(r: dict) -> float:
        p = playback[r["id"]]
        # 无有效样本时仅供选号比较使用 100%，展示口径仍为 None。
        return p["success_count"] / p["total"] if p["total"] else 1.0

    def _eligible(r: dict) -> bool:
        p = playback[r["id"]]
        if not p["total"]:
            return True
        # 用整数交叉相乘判断，避免 29.995% 之类的边界被四舍五入成 30%。
        return p["success_count"] * 100 >= MIN_SELECT_SUCCESS_RATE * p["total"]

    cand = [r for r in cand if _eligible(r)]
    if not cand:
        return None

    # 核心优先级：账号等级（SVIP > VIP > 普通）→ 近 24 小时成功率。
    def _priority(r: dict) -> tuple[float, float]:
        return -account_level(r), -_rate(r)

    if strategy == "round_robin":
        cand.sort(key=lambda r: (*_priority(r), r.get("last_used_at") or 0, r["id"]))
        return cand[0]
    if strategy == "least_fail":
        cand.sort(key=lambda r: (*_priority(r),
                                 playback[r["id"]]["fail_count"], r.get("last_used_at") or 0, r["id"]))
        return cand[0]
    # vip_first（默认）：等级与成功率都相同时，较久未使用的优先，最后按 ID。
    cand.sort(key=lambda r: (*_priority(r),
                             r.get("last_used_at") or 0, r["id"]))
    return cand[0]


# ---------------------------------------------------------------------------
# 账号池迁移：导出 / 导入
# ---------------------------------------------------------------------------
#: 迁移包格式标识（导入时校验，避免把别的 JSON 当账号池灌进来）
BUNDLE_KIND = "tvk-account-pool"
BUNDLE_VERSION = 1

#: 导出哪些账号字段：**凭证 + 设备身份 + 运行状态**都要带上，
#: 少一个 guid/qimei 就等于换了一台设备（上游会当成新设备，甚至直接掉权限）。
ACCOUNT_EXPORT_FIELDS = (
    "source", "login_type", "uin", "openid", "nick", "avatar", "vuserid",
    "access_token", "refresh_token", "openid_token", "vusession", "vurefresh",
    "third_refresh_token", "im_token",
    "expire_at", "refresh_expire_at", "is_vip", "vip_type", "vip_expire_at", "guid", "devid",
    "device_model", "platform", "sdtfrom", "qimei", "qimei16", "appid",
    "caller_id", "credential_domain", "cookies_json", "dsextinfo",
    "status", "health", "success_count", "fail_count",
    "last_used_at", "last_refresh_at", "created_at", "last_error", "remark",
)

IDENTITY_EXPORT_FIELDS = (
    "guid", "devid", "qimei36", "qimei16", "model", "os_ver",
    "platform", "sdtfrom", "app_ver", "qimei_source",
)

USER_EXPORT_FIELDS = (
    "login_type", "uin", "openid", "nick", "avatar", "phone",
    "vuserid", "is_vip", "vip_type",
)


def export_bundle(account_ids: list[int] | None = None, *,
                  include_disabled: bool = True) -> dict[str, Any]:
    """把账号池打包成可迁移的 JSON。

    包含三样东西，缺一不可：

    1. `account`  —— 凭证（vsession/vurefresh/access_token…）与状态、备注；
    2. `identity` —— 设备指纹（guid / devid / qimei36 / qimei16 / model / platform / sdtfrom）；
    3. `user`     —— 本地用户资料（昵称、会员标记），以及 `tokens`（本机 Bearer 校验用）。

    迁移到另一台机器后，设备身份必须**原样**落库，否则上游看到的是"新设备"。
    """
    if account_ids:
        ids = [_as_int(i) for i in account_ids if _as_int(i) > 0]
        marks = ",".join("?" * len(ids))
        rows = _account_rows(f"WHERE a.id IN ({marks}) ORDER BY a.id", ids) if ids else []
    else:
        rows = _account_rows("ORDER BY a.id")
    items: list[dict[str, Any]] = []
    for row in rows:
        if not include_disabled and _as_int(row.get("status")) != 1:
            continue
        row = dict(row)
        ident = identity_of(row)
        user = db.row("SELECT * FROM users WHERE id=?", (row.get("user_id"),)) if row.get("user_id") else None
        if not user and (row.get("uin") or row.get("openid") or row.get("vuserid")):
            # 老数据/手工导入可能没有 user_id：按账号标识兜底找一次，避免迁移包缺资料
            user = db.row(
                "SELECT * FROM users WHERE login_type=? AND (uin=? OR openid=? OR vuserid=?)"
                " ORDER BY id DESC LIMIT 1",
                (row.get("login_type") or 0, row.get("uin") or "", row.get("openid") or "",
                 row.get("vuserid") or ""))
        tokens = db.rows(
            "SELECT access_token,refresh_token,expire_at,refresh_expire_at,device_id,guid,"
            "sdtfrom,platform,app_ver,refresh_count,created_at FROM tokens"
            " WHERE access_token=? OR refresh_token=? ORDER BY id DESC",
            (row.get("access_token") or "", row.get("refresh_token") or ""))
        profile = {k: (user or {}).get(k) for k in USER_EXPORT_FIELDS}
        if not user:
            # 没有本地用户行时用账号字段兜底，保证迁移包总是带得走资料
            profile.update({
                "login_type": row.get("login_type"),
                "uin": row.get("uin"),
                "openid": row.get("openid"),
                "nick": row.get("nick"),
                "avatar": row.get("avatar"),
                "phone": "",
                "vuserid": row.get("vuserid"),
                "is_vip": row.get("is_vip"),
                "vip_type": row.get("vip_type"),
            })
        items.append({
            "account": {k: row.get(k) for k in ACCOUNT_EXPORT_FIELDS},
            "identity": {k: ident.get(k) for k in IDENTITY_EXPORT_FIELDS},
            "user": profile,
            "tokens": tokens,
        })
    return {
        "kind": BUNDLE_KIND,
        "version": BUNDLE_VERSION,
        "app_version": settings_service.app_version_code(),
        "exported_at": db.now(),
        "count": len(items),
        "note": ("包含真实登录凭证与设备指纹，等价于账号密码；仅用于自有设备迁移，勿外传。"
                 "导入端会原样复用 guid/qimei/devid，换掉它们 = 换设备。"),
        "accounts": items,
    }


def _bundle_items(bundle: Any) -> list[dict]:
    if isinstance(bundle, list):
        items = bundle
    elif isinstance(bundle, dict):
        items = bundle.get("accounts") or bundle.get("items") or []
    else:
        items = []
    return [it for it in items if isinstance(it, dict)]


def _import_one(acc: dict, ident_hint: dict, user_hint: dict, *,
                mode: str, remark: str, warnings: list[str]) -> dict[str, Any]:
    """导入单个账号（内部函数，异常由调用方统一收敛成 failed 条目）。"""
    from .routers.auth import LOGIN_TYPE_PHONE, LOGIN_TYPE_QQ, LOGIN_TYPE_WX, find_or_create_user

    access_token = str(acc.get("access_token") or "").strip()
    if not access_token:
        raise ValueError("缺少 access_token：没有凭证的账号无法迁移（请重新扫码）")

    login_type = _as_int(acc.get("login_type") or user_hint.get("login_type") or 1, 1)
    uin = str(acc.get("uin") or user_hint.get("uin") or "")
    openid = str(acc.get("openid") or user_hint.get("openid") or "")
    vuserid = str(acc.get("vuserid") or user_hint.get("vuserid") or "")
    nick = str(acc.get("nick") or user_hint.get("nick") or "")
    avatar = str(acc.get("avatar") or user_hint.get("avatar") or "")
    phone = str(user_hint.get("phone") or "")

    # 1) 去重：同一 access_token / 同一账号标识视为同一个账号
    existing = db.row("SELECT * FROM accounts WHERE access_token=?", (access_token,))
    if not existing:
        where, args = ["login_type=?"], [login_type]
        if uin:
            where.append("uin=?")
            args.append(uin)
        elif openid:
            where.append("openid=?")
            args.append(openid)
        elif vuserid:
            where.append("vuserid=?")
            args.append(vuserid)
        if len(where) > 1:
            existing = db.row(
                "SELECT * FROM accounts WHERE " + " AND ".join(where)
                + " ORDER BY id DESC LIMIT 1", args)
    if existing and mode == "merge":
        return {"result": "skipped", "account_id": existing["id"],
                "reason": "账号已在池中（access_token / 账号标识重复）"}

    # 旧迁移包没有该字段，覆盖时保留本地已记录的权益时间。
    vip_expire_at = acc.get("vip_expire_at", user_hint.get("vip_expire_at"))
    if vip_expire_at is not None:
        vip_expire_at = parse_vip_expire_at(vip_expire_at)
    elif existing and mode == "overwrite":
        vip_expire_at = existing.get("vip_expire_at")

    # 2) 本地用户（网关带 Bearer、后台展示都指向它）
    lt = {1: LOGIN_TYPE_QQ, 2: LOGIN_TYPE_WX, 3: LOGIN_TYPE_PHONE}.get(login_type, LOGIN_TYPE_QQ)
    ident_for_user = (uin or openid or vuserid
                      or ("imported_" + hashlib.md5(access_token.encode()).hexdigest()[:10]))
    user, _is_new = find_or_create_user(lt, ident_for_user, nick=nick, avatar=avatar, phone=phone)
    db.execute(
        "UPDATE users SET nick=COALESCE(NULLIF(?,''), nick), avatar=COALESCE(NULLIF(?,''), avatar),"
        " vuserid=COALESCE(NULLIF(?,''), vuserid), is_vip=?, vip_type=?,"
        " phone=COALESCE(NULLIF(?,''), phone) WHERE id=?",
        (nick, avatar, vuserid,
         _as_int(acc.get("is_vip") or user_hint.get("is_vip")),
         _as_int(acc.get("vip_type") or user_hint.get("vip_type")),
         phone, user["id"]))

    # 3) 设备身份：原样复用（**不重新注册 qimei**，否则就是另一台设备）
    guid = str(ident_hint.get("guid") or acc.get("guid") or "").strip().lower()
    q36 = str(ident_hint.get("qimei36") or acc.get("qimei") or "").strip()
    q16 = str(ident_hint.get("qimei16") or acc.get("qimei16") or (q36[:16] if q36 else "")).strip()
    devid = str(ident_hint.get("devid") or acc.get("devid") or "")
    model = str(ident_hint.get("model") or acc.get("device_model") or "")
    platform = str(ident_hint.get("platform") or acc.get("platform") or DEFAULT_PLATFORM)
    sdtfrom = str(ident_hint.get("sdtfrom") or acc.get("sdtfrom") or DEFAULT_SDTFROM)
    os_ver = str(ident_hint.get("os_ver") or "")
    owner = ident_mod.owner_for_ident(login_type, uin or openid or vuserid)
    identity_warning = ""
    fallback_ident = {
        "guid": guid, "devid": devid or (ident_mod.devid_for(guid) if guid else ""),
        "qimei36": q36, "qimei16": q16, "model": model, "platform": platform,
        "sdtfrom": sdtfrom, "os_ver": os_ver,
    }
    if guid and not ident_mod.valid_guid(guid):
        # 历史数据里可能存着非 32 位 hex 的 guid（例如 guid_pixel8_001）。
        # 这种值进不了设备身份表，但账号行要原样搬迁 —— 导入不能因此失败。
        identity_warning = "guid 不是 32 位 hex（历史数据），已原样保留但未登记设备身份"
        warnings.append(f"{ident_for_user}：{identity_warning}")
        ident = fallback_ident
    else:
        try:
            ident = ident_mod.ensure(
                owner=owner, guid=guid, qimei36=q36, qimei16=q16, devid=devid,
                model=model, os_ver=os_ver, platform=platform, sdtfrom=sdtfrom)
        except ident_mod.IdentityError as exc:
            # 目标机已把该账号绑到别的设备：显式换机，别让整批导入失败
            warnings.append(f"{ident_for_user}：{exc}；已按导入的 guid 重新绑定")
            try:
                ident = ident_mod.ensure(
                    owner=owner, guid=guid, qimei36=q36, qimei16=q16, devid=devid,
                    model=model, os_ver=os_ver, platform=platform, sdtfrom=sdtfrom,
                    force_rebind=True, force_qimei=True)
            except Exception as exc2:  # noqa: BLE001
                identity_warning = f"设备身份未登记（{type(exc2).__name__}: {exc2}）"
                warnings.append(f"{ident_for_user}：{identity_warning}")
                ident = fallback_ident
        except Exception as exc:  # noqa: BLE001  严格模式下 qimei 缺失会抛 NativeUnavailable
            identity_warning = f"设备身份未登记（{type(exc).__name__}: {exc}）"
            warnings.append(f"{ident_for_user}：{identity_warning}")
            ident = fallback_ident

    guid = str(ident.get("guid") or guid)
    devid = str(ident.get("devid") or devid)
    q36 = str(ident.get("qimei36") or q36)
    q16 = str(ident.get("qimei16") or q16)

    # 4) 本地令牌表（只影响本机 /api/v1/auth/* 的 Bearer 校验，网关用的是账号表）
    refresh_token = str(acc.get("refresh_token") or "")
    try:
        security.adopt_tokens(
            user["id"], access_token, refresh_token,
            access_expire_at=_as_int(acc.get("expire_at")),
            refresh_expire_at=_as_int(acc.get("refresh_expire_at")),
            device={"device_id": devid, "guid": guid, "sdtfrom": sdtfrom,
                    "platform": platform, "app_ver": settings_service.app_version_code()},
            source="import-bundle")
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"{ident_for_user}：本地令牌表登记失败（{type(exc).__name__}: {exc}）")

    # 5) 落账号行（状态/健康度/时间戳按导入包原样保留）
    fields: dict[str, Any] = {
        "source": str(acc.get("source") or "imported"),
        "login_type": login_type,
        "uin": uin,
        "openid": openid,
        "nick": nick,
        "avatar": avatar,
        "vuserid": vuserid,
        "access_token": access_token,
        "refresh_token": refresh_token,
        "openid_token": acc.get("openid_token"),
        "vusession": str(acc.get("vusession") or access_token),
        "vurefresh": str(acc.get("vurefresh") or refresh_token),
        "expire_at": _as_int(acc.get("expire_at")),
        "refresh_expire_at": _as_int(acc.get("refresh_expire_at")),
        "is_vip": _as_int(acc.get("is_vip")),
        "vip_type": _as_int(acc.get("vip_type")),
        "vip_expire_at": vip_expire_at,
        "guid": guid,
        "devid": devid,
        "device_model": str(ident.get("model") or model),
        "platform": str(ident.get("platform") or platform),
        "sdtfrom": str(ident.get("sdtfrom") or sdtfrom),
        "qimei": q36,
        "qimei16": q16,
        "appid": acc.get("appid"),
        "caller_id": acc.get("caller_id"),
        "credential_domain": acc.get("credential_domain"),
        "cookies_json": acc.get("cookies_json"),
        "dsextinfo": acc.get("dsextinfo"),
        "status": _as_int(acc.get("status"), 1),
        "health": _as_int(acc.get("health"), 100),
        "success_count": _as_int(acc.get("success_count")),
        "fail_count": _as_int(acc.get("fail_count")),
        "last_used_at": acc.get("last_used_at"),
        "last_refresh_at": acc.get("last_refresh_at"),
        "created_at": _as_int(acc.get("created_at")) or db.now(),
        "last_error": str(acc.get("last_error") or ""),
        "remark": str(acc.get("remark") or remark or "导入"),
        "user_id": user["id"],
    }
    if existing and mode == "overwrite":
        sets = ", ".join(f"{k}=?" for k in fields)
        db.execute(f"UPDATE accounts SET {sets} WHERE id=?", (*fields.values(), existing["id"]))
        return {"result": "updated", "account_id": existing["id"],
                "identity_warning": identity_warning}
    cols = ", ".join(fields)
    marks = ",".join("?" * len(fields))
    new_id = db.execute(f"INSERT INTO accounts({cols}) VALUES({marks})", tuple(fields.values()))
    return {"result": "imported", "account_id": new_id,
            "identity_warning": identity_warning}


def import_bundle(bundle: Any, *, mode: str = "merge", remark: str = "") -> dict[str, Any]:
    """把 `export_bundle()` 的产物导入本机账号池。

    `mode`：
      * `merge`（默认）—— 池里已有的账号跳过，只补新的；
      * `overwrite` —— 用包里的凭证/身份覆盖同账号记录（迁移后主用机换了就用它）；
      * `duplicate` —— 不去重，原样再插一条。

    导入过程**不访问上游**：不重新注册 qimei、不调用 Refresh，凭证与设备指纹原样落库。
    """
    mode = (mode or "merge").strip().lower()
    if mode not in ("merge", "overwrite", "duplicate"):
        return {"ok": False, "msg": f"未知导入模式 {mode!r}（merge / overwrite / duplicate）"}
    if isinstance(bundle, dict) and bundle.get("kind") not in (None, "", BUNDLE_KIND):
        return {"ok": False, "msg": f"文件不是账号池迁移包（kind={bundle.get('kind')!r}）"}
    items = _bundle_items(bundle)
    if not items:
        return {"ok": False, "msg": "导入内容里没有 accounts 条目"}

    out: dict[str, Any] = {"ok": True, "imported": 0, "updated": 0, "skipped": 0,
                           "failed": 0, "count": len(items), "items": [], "warnings": []}
    for index, item in enumerate(items):
        acc = dict(item.get("account") or item)
        ident_hint = item.get("identity") or {}
        user_hint = item.get("user") or {}
        label = str(acc.get("uin") or acc.get("openid") or acc.get("nick") or f"#{index + 1}")
        try:
            result = _import_one(acc, ident_hint if isinstance(ident_hint, dict) else {},
                                 user_hint if isinstance(user_hint, dict) else {},
                                 mode=mode, remark=remark or "账号池迁移导入",
                                 warnings=out["warnings"])
        except Exception as exc:  # noqa: BLE001
            out["failed"] += 1
            out["items"].append({"ident": label, "result": "failed",
                                 "error": f"{type(exc).__name__}: {exc}"})
            continue
        name = str(result.pop("result"))
        if name in ("imported", "updated", "skipped"):
            out[name] += 1
        out["items"].append({"ident": label, **result})
    return out
