"""账号权益查询：优先会员中心 H5，到期查询不可用时回退手机端播放探测。

为什么登录后显示"普通"是错的：

* `anywhere_door.Account/Login` 的 `fvip_info` 只表达**家庭会员子账号**角色，
  普通 VIP/SVIP 恒为空（实测：会员号登录后 `fvip_info = {}`，见 login_payloads）；
* 腾讯视频 App 自己判断"这个号能播什么"，看的也是**播放鉴权结果**：
  清晰度阶梯（`fl.fi[]`）里的 `lmt`（会员限定）/`sb`（已订阅）与最终下发的 `defn`，
  见 docs/23、docs/26、docs/40 §5。

旧的 App vipinfo 接口：
    `/trpc.query_vipinfo.vipinfo.QueryVipInfo/GetVipUserInfo` 在透明网关（pbaccess）上返回
    `10401 unknown`，换 `vip.video.qq.com` 返回 `-301005`（要 TRPC 二进制封包 + 内部鉴权），
    详见 docs/41 §5。会员中心另用 GetVipUserInfoH5 JSON 接口（server/vipinfo.py），
    可凭现有登录态查询会员等级和日期；失败时仍用播放接口判断权益，保留原日期。

判定口径（实测）：

| 账号能拿到的最高档 | 判定 |
|---|---|
| `uhd`（4K 臻彩）实际下发 | SVIP（vip_type=2） |
| `fhd`（1080P VIP 尊享）实际下发 | VIP（vip_type=1） |
| 只能 `sd/hd/shd`（≤720P） | 普通（vip_type=0） |

探测用一条**会员独占**的片（默认 `i0032qxbi2v`，庆余年 EP1）+ 一条免费片做对照；
请求参数与 App 一致：`platform=10303`、`sdtfrom=v1010`、`cKey`（手机端 ckey）、
`Cookie: vqq_vusession=…; vqq_vuserid=…`。
"""
from __future__ import annotations

import asyncio
import json
import os
from typing import Any

from . import accounts, db, vinfo_phone, vipinfo
from .config import FREE_SAMPLE_VID, PLATFORM_PHONE, SDTFROM_PHONE, VIP_SAMPLE_VID

#: 会员独占片（用于判定 VIP/SVIP），可用 env 覆盖
PROBE_VIP_VID = os.getenv("TVK_VIP_PROBE_VID", VIP_SAMPLE_VID)
#: 免费片（用于对照：账号本身是否可用）
PROBE_FREE_VID = os.getenv("TVK_FREE_PROBE_VID", FREE_SAMPLE_VID)
#: 与 App 一致：手机端平台号 10303（10201 会被判 em=93，见 docs/13 §2、docs/19）
PROBE_PLATFORM = PLATFORM_PHONE

DEFN_RANK = {"sd": 0, "msd": 0, "hd": 1, "shd": 2, "fhd": 3, "uhd": 4}
VIP_MIN_RANK = DEFN_RANK["fhd"]
SVIP_MIN_RANK = DEFN_RANK["uhd"]


def _rank(defn: Any) -> int:
    return DEFN_RANK.get(str(defn or "").lower(), -1)


def _defn_list(res: dict) -> list[dict]:
    out = []
    for d in (res.get("defn_list") or []):
        out.append({
            "defn": d.get("defn") or d.get("name"),
            "br": d.get("br"),
            "lmt": d.get("lmt"),
            "sb": d.get("sb"),
        })
    return out


def _granted_rank(res: dict) -> int:
    """`fl.fi[]` 里 `sb=1`（已订阅/可下发）的最高档。

    实测（docs/23、docs/26）：
      * 匿名/非会员请求 fhd → 列表里**根本没有 fhd 项**，最高只到 shd（720P）；
      * 会员请求 fhd → 出现 fhd 项且 `lmt=1, sb=1`；
      * SVIP 请求 uhd → 出现 uhd 项且 `sb=1`。
    所以"sb=1 的最高档"就是上游真实允许的清晰度上限。
    """
    ranks = [_rank(d.get("defn")) for d in _defn_list(res) if int(d.get("sb") or 0) == 1]
    ranks = [r for r in ranks if r >= 0]
    if ranks:
        return max(ranks)
    # 回退：老接口只回 vi[0] 时用它的 defn
    items = res.get("items") or []
    return _rank(items[0].get("defn")) if items else -1


def _has_uhd_entry(res: dict) -> bool:
    return any(_rank(d.get("defn")) >= SVIP_MIN_RANK for d in _defn_list(res))


def _first_item(res: dict) -> dict:
    items = res.get("items") or []
    return items[0] if items else {}


async def _probe_one(account: dict, vid: str, defn: str) -> dict[str, Any]:
    try:
        res = await vinfo_phone.getvinfo_phone(
            vid, defn, account=account, platform=PROBE_PLATFORM, sdtfrom=SDTFROM_PHONE)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:160]}"}
    first = _first_item(res)
    dl = _defn_list(res)
    return {
        "ok": str(res.get("s")) == "o",
        "requested": defn,
        "granted_rank": _granted_rank(res),
        "granted_defn": next((d["defn"] for d in sorted(dl, key=lambda x: -_rank(x["defn"]))
                              if int(d.get("sb") or 0) == 1), None),
        "has_uhd_entry": _has_uhd_entry(res),
        "defn": first.get("defn"),
        "br": first.get("br"),
        "cname": first.get("cname"),
        "has_playurl": bool(first.get("playurl")),
        "preview": res.get("preview"),
        "td": res.get("td"),
        "em": res.get("em"),
        "exem": res.get("exem"),
        "defn_list": dl[:8],
    }


async def probe(account: dict) -> dict[str, Any]:
    """探测账号实际能拿到哪一档清晰度 → `{vip_type, is_vip, evidence}`。"""
    account = dict(account or {})
    # 手机端 Cookie 用真实 vuid：老数据可能存的是合成 vuserid，这里兜底
    if not str(account.get("vuserid") or "").isdigit() and str(account.get("uin") or "").isdigit():
        account["vuserid"] = str(account["uin"])
    free = await _probe_one(account, PROBE_FREE_VID, "sd")
    fhd = await _probe_one(account, PROBE_VIP_VID, "fhd")
    uhd = await _probe_one(account, PROBE_VIP_VID, "uhd")

    level = 0
    if fhd.get("ok") and int(fhd.get("granted_rank") or -1) >= VIP_MIN_RANK:
        level = 1
    if level and uhd.get("ok") and int(uhd.get("granted_rank") or -1) >= SVIP_MIN_RANK:
        level = 2
    note = ""
    if level == 1 and not uhd.get("has_uhd_entry"):
        note = "该片源没有 4K 档，无法判定 SVIP（保持 VIP）"
    return {
        "vip_type": level,
        "is_vip": 1 if level >= 1 else 0,
        "vip_label": {0: "普通", 1: "VIP", 2: "SVIP"}[level],
        "probed_at": db.now(),
        "threshold": {"vip": "fhd(sb=1)", "svip": "uhd(sb=1)"},
        "note": note,
        "evidence": {
            "free": {"vid": PROBE_FREE_VID, **free},
            "vip": {"vid": PROBE_VIP_VID, **fhd},
            "svip": {"vid": PROBE_VIP_VID, **uhd},
        },
        "source": "phone getvinfo（platform=10303 + cKey + Cookie）",
    }


def save(account_id: int, result: dict[str, Any]) -> dict | None:
    """把探测结果写进账号行（含证据 JSON）与 users 表。"""
    row = db.row("SELECT * FROM accounts WHERE id=?", (account_id,))
    if not row:
        return None
    expiry = accounts._stored_vip_expiry(result.get("vip_expire_at")) or None
    db.execute(
        "UPDATE accounts SET is_vip=?, vip_type=?, profile_json=?, last_profile_at=?,"
        " vip_expire_at=COALESCE(?,vip_expire_at)"
        " WHERE id=?",
        (int(result.get("is_vip") or 0), int(result.get("vip_type") or 0),
         json.dumps(result, ensure_ascii=False), int(result.get("probed_at") or db.now()),
         expiry, account_id))
    if row.get("user_id"):
        db.execute(
            "UPDATE users SET is_vip=?, vip_type=?, vip_expire_at=COALESCE(?,vip_expire_at) WHERE id=?",
            (int(result.get("is_vip") or 0), int(result.get("vip_type") or 0), expiry, row["user_id"]))
    return db.row("SELECT * FROM accounts WHERE id=?", (account_id,))


async def refresh(account_id: int) -> dict[str, Any]:
    """使用现有登录态刷新会员资料，查询失败时保留日期并尝试播放探测。"""
    row = db.row("SELECT * FROM accounts WHERE id=?", (account_id,))
    if not row:
        return {"ok": False, "msg": "账号不存在"}
    if accounts.is_real_credential(row) and int(row.get("expire_at") or 0) <= db.now() + 60:
        row, state = await asyncio.to_thread(accounts.ensure_token, row)
        if state in ("failed", "refresh_expired", "refresh_failed"):
            return {"ok": False, "msg": "登录凭证暂不可用，请先续令牌或重新扫码；已保留会员记录"}
    queried = await vipinfo.fetch(dict(row))
    if queried.get("ok"):
        save(account_id, queried)
        return {"ok": True, "vip_type": queried["vip_type"], "vip_label": queried["vip_label"],
                "expiry_updated": queried["expiry_updated"], "expiry_msg": queried["expiry_msg"],
                "probe": queried}
    result = await probe(dict(row))
    evidence = result.get("evidence") or {}
    if not (evidence.get("vip") or {}).get("ok"):
        # 免费片可播也不能证明会员接口正常，VIP 探测失败时保留原等级。
        reason = (evidence.get("free") or {}).get("error") \
            or (evidence.get("free") or {}).get("em") \
            or (evidence.get("vip") or {}).get("em")
        db.execute("UPDATE accounts SET last_error=? WHERE id=?",
                   (f"权益探测失败：{reason}"[:300], account_id))
        return {"ok": False, "msg": f"{queried.get('msg')}；权益探测失败：{reason}", "probe": result}
    result["expiry_updated"] = False
    result["expiry_msg"] = queried.get("msg") or "会员接口未返回到期时间，已保留原记录"
    save(account_id, result)
    return {"ok": True, "vip_type": result["vip_type"], "vip_label": result["vip_label"],
            "expiry_updated": False, "expiry_msg": result["expiry_msg"], "probe": result}


async def refresh_all() -> dict[str, Any]:
    rows = db.rows("SELECT id FROM accounts WHERE status=1 ORDER BY id")
    out = {"checked": len(rows), "ok": 0, "failed": 0, "items": []}
    for r in rows:
        res = await refresh(int(r["id"]))
        if res.get("ok"):
            out["ok"] += 1
        else:
            out["failed"] += 1
        out["items"].append({"id": r["id"], "result": res.get("vip_label") or "失败",
                             "msg": res.get("msg") or ""})
    return out
