"""账号池自动保活调度器（docs/03 `LoginDaemonImpl.scheduleRefresh` 的服务端等价物）。

手机端靠 AlarmManager 定时唤醒续期；复刻端没有系统闹钟，改用一个**守护线程**：
每 `interval` 秒扫一遍账号池，把「剩余有效期 < lead / 已过期 / refresh 已过期」的账号
逐一续期（`accounts.keepalive_tick`）。

为什么必须常驻定时，而不是"取号时懒续期"：

* 真实凭证（anywhere_door 签发）的 vsession 只有 **2 小时**（Refresh 响应字段 9 = 7200），
  只要 2 小时内没人通过网关取号，账号就必然过期；
* `Account/Refresh` 会**轮换 vsession**，续期成功必须立刻落库（由 accounts.refresh_real 保证）；
* 网络抖动 ≠ 登录态失效：临时失败保留原票、下一轮重试，只有上游明确拒绝才置 status=-1。

线程安全：
* 单轮用 `_tick_guard` 互斥，避免"立即保活"按钮和定时轮同时打同一批号；
* 每个账号内部还有 `accounts._account_lock`，网关取号与定时续期撞上时也不会并发轮换。
"""
from __future__ import annotations

import json
import threading
import time
from typing import Any

from . import accounts, db
from .config import KEEPALIVE_ENABLED, KEEPALIVE_INTERVAL, KEEPALIVE_LEAD

#: 启动后先等一会儿再跑第一轮：让 db.init_db / 身份回填先完成，避免抢锁
INITIAL_DELAY = 8.0

_thread: threading.Thread | None = None
_stop = threading.Event()
_tick_guard = threading.Lock()
_state: dict[str, Any] = {
    "started_at": 0,
    "last_run": 0,
    "last_result": None,
    "last_error": "",
    "next_at": 0,
    "rounds": 0,
}


def _clamp_int(value: Any, default: int, low: int, high: int) -> int:
    try:
        got = int(str(value).strip())
    except (TypeError, ValueError):
        got = default
    return max(low, min(high, got))


def config() -> dict[str, Any]:
    """运行时配置：`service_settings` 优先（后台可改），其次环境变量默认值。"""
    enabled_raw = db.setting("keepalive_enabled", "1" if KEEPALIVE_ENABLED else "0")
    interval_raw = db.setting("keepalive_interval", str(KEEPALIVE_INTERVAL))
    lead_raw = db.setting("keepalive_lead", str(KEEPALIVE_LEAD))
    return {
        "enabled": str(enabled_raw).strip().lower() not in ("0", "false", "no", "off", ""),
        "interval": _clamp_int(interval_raw, KEEPALIVE_INTERVAL, 30, 86400),
        "lead": _clamp_int(lead_raw, KEEPALIVE_LEAD, 60, 7 * 86400),
    }


def update_config(*, enabled: bool | None = None, interval: Any = None,
                  lead: Any = None) -> dict[str, Any]:
    """改保活参数（持久化到 service_settings，下一轮生效，无需重启）。"""
    if enabled is not None:
        db.set_setting("keepalive_enabled", "1" if enabled else "0")
    if interval is not None:
        db.set_setting("keepalive_interval", str(_clamp_int(interval, KEEPALIVE_INTERVAL, 30, 86400)))
    if lead is not None:
        db.set_setting("keepalive_lead", str(_clamp_int(lead, KEEPALIVE_LEAD, 60, 7 * 86400)))
    return config()


def running() -> bool:
    return bool(_thread and _thread.is_alive())


def start(initial_delay: float = INITIAL_DELAY) -> bool:
    """启动守护线程（重复调用是幂等的）。"""
    global _thread
    if running():
        return False
    _stop.clear()
    _thread = threading.Thread(target=_loop, args=(float(initial_delay),),
                               name="tvk-keepalive", daemon=True)
    _thread.start()
    _state["started_at"] = int(time.time())
    return True


def stop(timeout: float = 3.0) -> None:
    _stop.set()
    thread = _thread
    if thread and thread.is_alive():
        thread.join(timeout)


def _loop(initial_delay: float) -> None:
    if _stop.wait(max(0.0, initial_delay)):
        return
    while not _stop.is_set():
        cfg = config()
        _state["next_at"] = int(time.time()) + cfg["interval"]
        if cfg["enabled"]:
            try:
                run_once(lead=cfg["lead"])
            except Exception as exc:  # noqa: BLE001  任何异常都不允许杀死守护线程
                _state["last_error"] = f"{type(exc).__name__}: {exc}"
        if _stop.wait(cfg["interval"]):
            return


def run_once(*, force: bool = False, lead: int | None = None) -> dict[str, Any]:
    """立刻跑一轮（后台"立即保活"按钮 / 定时线程共用）。"""
    if not _tick_guard.acquire(blocking=False):
        return {"skipped": "上一轮保活还没结束，请稍后再试"}
    try:
        result = accounts.keepalive_tick(force=force, lead=lead)
        _state.update({
            "last_run": int(time.time()),
            "last_result": result,
            "last_error": "",
            "rounds": int(_state.get("rounds") or 0) + 1,
        })
        return result
    finally:
        _tick_guard.release()


def status() -> dict[str, Any]:
    """给管理后台看的保活状态（含持久化的上一轮结果，重启后仍可见）。"""
    cfg = config()
    last_result: dict[str, Any] | None = None
    raw_result = db.setting("keepalive_last_result", "")
    if raw_result:
        try:
            last_result = json.loads(raw_result)
        except ValueError:
            last_result = None
    last_run = _clamp_int(db.setting("keepalive_last_run", "0") or 0, 0, 0, 2 ** 31 - 1)
    now = int(time.time())
    due = accounts.stats().get("due", 0)
    return {
        "enabled": cfg["enabled"],
        "interval": cfg["interval"],
        "lead": cfg["lead"],
        "worker_running": running(),
        "rounds": int(_state.get("rounds") or 0),
        "last_run": last_run,
        "last_result": last_result,
        "next_run_in": max(0, int(_state.get("next_at") or 0) - now),
        "due": due,
        "last_error": str(_state.get("last_error") or ""),
        "server_time": now,
    }
