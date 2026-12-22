"""帐号取流成功率：按小时持久化，仅将明确的帐号错误计入失败。"""
from __future__ import annotations

import re
from typing import Iterable

from . import db

HOURS = 24
RETENTION_HOURS = 7 * 24


def account_failure(error: str, *, http_status: int = 200, em: object = None) -> bool:
    """未知原因也排除，不能仅凭无法播放就认定帐号有问题。"""
    if http_status != 200 or str(em).split(".")[0] in {"80", "85", "93"}:
        # 地域版权、cKey、平台参数错误都与帐号本身的可用性无关。
        return False
    text = str(error or "").lower()
    if re.search(
        r"地域|地区|区域|版权|片源|清晰度|视频不存在|网络|超时|连接|代理|ckey|"
        r"timeout|timed out|connection|proxy|geo.?block|region|rate.limit|too many requests|"
        r"\bip\b|ip地址|ip限制|ip异常|ip封禁", text
    ):
        return False
    return bool(re.search(
        r"(?:帐号|账号|账户|登录态|令牌|凭证|会话).{0,12}(?:失效|过期|异常|封禁|冻结|不可用|无效)|"
        r"(?:会员权益|会员权限)不足|未登录|请(?:重新)?登录|请重新扫码|"
        r"(?:invalid|expired|revoked)\s+(?:access[ _-]?)?(?:token|session|credential)|"
        r"(?:token|session|credential)\s+(?:is\s+)?(?:invalid|expired|revoked)|"
        r"account\s+(?:is\s+)?(?:banned|disabled|locked|suspended)", text
    ))


def record(account_id: int, outcome: str, *, error: str = "") -> None:
    """每次实际取流尝试记一次；与累计计数、最近使用信息原子更新。"""
    column = {"success": "success_count", "failed": "fail_count",
              "excluded": "excluded_count"}[outcome]
    now = db.now()
    hour = now // 3600 * 3600
    with db.cursor() as cur:
        cur.execute(
            f"INSERT INTO account_playback_hours(account_id,hour_start,{column})"
            " SELECT id,?,1 FROM accounts WHERE id=?"
            f" ON CONFLICT(account_id,hour_start) DO UPDATE SET {column}={column}+1",
            (hour, account_id),
        )
        counts = f", {column}={column}+1" if outcome != "excluded" else ""
        cur.execute(
            f"UPDATE accounts SET last_used_at=?, last_error=?{counts} WHERE id=?",
            (now, str(error)[:300], account_id),
        )
        cur.execute("DELETE FROM account_playback_hours WHERE hour_start<?",
                    (hour - (RETENTION_HOURS - 1) * 3600,))


def read(account_ids: Iterable[int], *, at: int | None = None) -> dict[int, dict]:
    """一次查询批量读取，返回最近 23 个整小时及当前小时（从旧到新）。"""
    ids = list(dict.fromkeys(account_ids))
    if not ids:
        return {}
    end = (db.now() if at is None else at) // 3600 * 3600
    start = end - (HOURS - 1) * 3600
    marks = ",".join("?" for _ in ids)
    rows = db.rows(
        f"SELECT * FROM account_playback_hours WHERE account_id IN ({marks})"
        " AND hour_start BETWEEN ? AND ?", (*ids, start, end),
    )
    by_hour = {(r["account_id"], r["hour_start"]): r for r in rows}

    def summary(success: int, failed: int, excluded: int) -> dict:
        total = success + failed
        rate = success * 100 / total if total else None
        return {"success_count": success, "fail_count": failed,
                "excluded_count": excluded, "total": total,
                "success_rate": round(rate, 2) if rate is not None else None,
                "tone": ("muted" if rate is None else "ok" if rate > 90
                         else "warn" if rate >= 50 else "bad")}

    result = {}
    for account_id in ids:
        hours = []
        for hour in range(start, end + 1, 3600):
            row = by_hour.get((account_id, hour), {})
            hours.append({"hour_start": hour, **summary(
                row.get("success_count", 0), row.get("fail_count", 0),
                row.get("excluded_count", 0))})
        result[account_id] = {"hours": hours, **summary(
            sum(h["success_count"] for h in hours),
            sum(h["fail_count"] for h in hours),
            sum(h["excluded_count"] for h in hours))}
    return result
