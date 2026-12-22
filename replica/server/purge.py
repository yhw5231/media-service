"""清理历史版本自动灌入的演示数据。

> 本项目已**删除演示数据的写入逻辑**（mock provider、演示片库、演示账号、
> 演示服务用户、默认联调 Key 全部移除，见 README / docs/52）。
> 本模块只做一件事：把**已经写进旧库**的演示行清掉，方便老部署升级。
> 默认 dry-run，只有 `apply=True` 才真删。

历史 `TVK_SEED_DEMO=1` 会写入：

| 表 | 内容 |
|---|---|
| `catalog` | 8 条固定演示片（繁花 / 三体 / 漫长的季节 …） |
| `users` | uin=10001..10004 的演示登录用户 |
| `app_users` / `app_devices` | `demo` / `tvbox` 两个演示服务用户及其设备 |
| `accounts` | 备注为「演示账号」、且没有真实 `vusession/vurefresh` 的号 |
| `api_keys` | 默认联调 Key `tvk_demo_6f1c2b9a4e7d` |

用法（在 `replica/` 目录下）：

    python purge_demo.py            # 预览（不写库）
    python purge_demo.py --apply    # 真删
"""
from __future__ import annotations

from typing import Any, Iterable

from . import db

#: 历史演示片库的固定 vid（与已删除的播种代码一一对应）
DEMO_VIDS: tuple[str, ...] = (
    "mzc00200x9k2q7f",
    "mzc00200a8k2q1e",
    "mzc00200c1k2q9a",
    "r4102i95xzo",
    "b0015yzw8ab",
    "u0026ff4qk3m",
    "v0034grsdx1",
    "o0045jh23kd",
)

#: 历史演示登录用户
DEMO_UINS: tuple[str, ...] = ("10001", "10002", "10003", "10004")

#: 历史演示服务用户（用户名）
DEMO_APP_USERS: tuple[str, ...] = ("demo", "tvbox")

#: 历史默认联调 API Key
DEMO_API_KEYS: tuple[str, ...] = ("tvk_demo_6f1c2b9a4e7d",)

#: 历史播种号的备注特征
DEMO_REMARKS: tuple[str, ...] = ("演示账号", "演示数据")
#: 历史播种号挂的设备型号
DEMO_MODELS: tuple[str, ...] = ("Pixel 8", "Xiaomi 13")


def _in(values: Iterable[Any]) -> str:
    values = list(values)
    return ",".join("?" * len(values))


def is_demo_account(row: dict) -> bool:
    """是否是历史版本自动灌进账号池的"演示号"。

    判据（任一命中即算）：备注为演示号；或令牌是本机签的 `vqq_at_*`、没有真实
    `vusession/vurefresh`、型号是播种用的假机型。真实扫码/导入的账号一定带
    anywhere_door 签发的 vusession / vurefresh，不会命中。
    """
    from .accounts import is_real_credential

    remark = str(row.get("remark") or "").strip()
    if remark in DEMO_REMARKS:
        return True
    if is_real_credential(row):
        return False
    token = str(row.get("access_token") or "")
    model = str(row.get("device_model") or "")
    return token.startswith("vqq_at_") and model in DEMO_MODELS


def _demo_account_rows() -> list[dict]:
    rows = db.rows(
        "SELECT id,nick,uin,remark,access_token,device_model,vusession,vurefresh "
        "FROM accounts ORDER BY id"
    )
    return [r for r in rows if is_demo_account(r)]


def purge_demo_data(*, apply: bool = False, parts: Iterable[str] | None = None) -> dict[str, Any]:
    """清理演示数据。默认 dry-run（只统计，不写库）。

    `parts` 可只清某几类：`catalog` / `users` / `app_users` / `accounts` / `api_keys`。
    """
    wanted = {p.strip() for p in (parts or ("catalog", "users", "app_users", "accounts", "api_keys")) if p}
    report: dict[str, Any] = {"apply": bool(apply), "parts": sorted(wanted), "deleted": {}, "matched": {}}

    # ---- 演示片库 ----
    if "catalog" in wanted:
        rows = db.rows(
            f"SELECT vid,title FROM catalog WHERE vid IN ({_in(DEMO_VIDS)})", DEMO_VIDS
        )
        report["matched"]["catalog"] = len(rows)
        report["catalog"] = [{"vid": r["vid"], "title": r.get("title")} for r in rows]
        if apply and rows:
            db.execute(f"DELETE FROM catalog WHERE vid IN ({_in(DEMO_VIDS)})", DEMO_VIDS)
            report["deleted"]["catalog"] = len(rows)

    # ---- 演示登录用户（连带 tokens / devices） ----
    if "users" in wanted:
        rows = db.rows(f"SELECT id,uin,nick FROM users WHERE uin IN ({_in(DEMO_UINS)})", DEMO_UINS)
        report["matched"]["users"] = len(rows)
        report["users"] = [{"id": r["id"], "uin": r.get("uin"), "nick": r.get("nick")} for r in rows]
        if apply and rows:
            ids = [r["id"] for r in rows]
            db.execute(f"DELETE FROM tokens WHERE user_id IN ({_in(ids)})", ids)
            db.execute(f"DELETE FROM users WHERE id IN ({_in(ids)})", ids)
            report["deleted"]["users"] = len(rows)

    # ---- 演示服务用户（连带设备） ----
    if "app_users" in wanted:
        rows = db.rows(
            f"SELECT id,username,nick FROM app_users WHERE username IN ({_in(DEMO_APP_USERS)})",
            DEMO_APP_USERS,
        )
        report["matched"]["app_users"] = len(rows)
        report["app_users"] = [
            {"id": r["id"], "username": r.get("username"), "nick": r.get("nick")} for r in rows
        ]
        if apply and rows:
            ids = [r["id"] for r in rows]
            db.execute(f"DELETE FROM app_devices WHERE user_id IN ({_in(ids)})", ids)
            db.execute(f"DELETE FROM app_sessions WHERE user_id IN ({_in(ids)})", ids)
            db.execute(f"DELETE FROM app_users WHERE id IN ({_in(ids)})", ids)
            report["deleted"]["app_users"] = len(rows)

    # ---- 演示账号池账号 ----
    if "accounts" in wanted:
        hits = _demo_account_rows()
        report["matched"]["accounts"] = len(hits)
        report["accounts"] = [
            {"id": r["id"], "nick": r.get("nick"), "uin": r.get("uin")} for r in hits[:50]
        ]
        if apply and hits:
            ids = [r["id"] for r in hits]
            db.execute(f"DELETE FROM accounts WHERE id IN ({_in(ids)})", ids)
            report["deleted"]["accounts"] = len(hits)

    # ---- 默认联调 API Key ----
    if "api_keys" in wanted:
        rows = db.rows(
            f"SELECT id,name FROM api_keys WHERE key IN ({_in(DEMO_API_KEYS)})", DEMO_API_KEYS
        )
        report["matched"]["api_keys"] = len(rows)
        report["api_keys"] = [{"id": r["id"], "name": r.get("name")} for r in rows]
        if apply and rows:
            db.execute(f"DELETE FROM api_keys WHERE key IN ({_in(DEMO_API_KEYS)})", DEMO_API_KEYS)
            report["deleted"]["api_keys"] = len(rows)

    report["remaining"] = {
        "catalog": int((db.row("SELECT COUNT(*) c FROM catalog") or {}).get("c") or 0),
        "accounts": int((db.row("SELECT COUNT(*) c FROM accounts") or {}).get("c") or 0),
        "app_users": int((db.row("SELECT COUNT(*) c FROM app_users") or {}).get("c") or 0),
        "api_keys": int((db.row("SELECT COUNT(*) c FROM api_keys") or {}).get("c") or 0),
    }
    return report


def purge_demo_accounts(*, dry_run: bool = True) -> dict[str, Any]:
    """只清账号池里的演示号（管理端「清理演示账号」按钮用）。"""
    hits = _demo_account_rows()
    if hits and not dry_run:
        ids = [r["id"] for r in hits]
        db.execute(f"DELETE FROM accounts WHERE id IN ({_in(ids)})", ids)
    return {
        "dry_run": bool(dry_run),
        "matched": len(hits),
        "deleted": 0 if dry_run else len(hits),
        "items": [{"id": r["id"], "nick": r.get("nick"), "uin": r.get("uin")} for r in hits[:50]],
        "remaining": int((db.row("SELECT COUNT(*) c FROM accounts") or {}).get("c") or 0),
    }
