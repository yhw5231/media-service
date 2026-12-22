"""按账号生成并保存 QIMEI（qimei16 / qimei36）。

官方事实（本轮从 APK 逆向确认，见 docs/27）：
  * QIMEI SDK 在 `classes30.dex`，包 `com/tencent/qimei`
  * `Qimei.getQimei16()` 读键 `"2"`，`getQimei36()` 读键 `"3"`
    （`com/tencent/qimei/av/a.smali` 的 clinit：e="2"、f="3"）
  * 这两个值是 **QIMEI 服务端下发**的，服务端地址：
        https://snowflake.qq.com/ola/v2        （正式）
        https://test.snowflake.qq.com/ola/v2   （测试）
    实测该端点在线：无参数时回 `{"code":-1,"data":""}`
  * 长度约束来自 `com/tencent/qimei/t/a;->a(String)`：
    不足 16 位左侧补 `"0"`，然后 `substring(0, 16)` → **qimei16 恒为 16 字符**
  * 本地缓存是 RandomAccessFile 二进制块，块头魔数 `0x06054b50`、头长 `0x14`（小端）
    （`com/tencent/qimei/ae/a.smali`）

我们的做法：
  * **首选真实注册**（server/qimei_reg.py）：向 `snowflake.qq.com/ola/v2` 注册，
    解析服务端签发的 qimei36；
  * 显式设置 `TVK_QIMEI_LOCAL=1` 才回退本地生成（形态一致）；
  * 严格模式（默认）下真实注册失败会**明确报错**，不静默造值；
  * 每个设备身份只注册一次，之后由 `server/identity.py` 持久化复用。
"""
from __future__ import annotations

import hashlib
import os
import secrets

QIMEI16_LEN = 16
QIMEI36_LEN = 36


def make_qimei(seed: str | None = None) -> dict[str, str]:
    """生成一对 qimei16 / qimei36。

    seed 给定时按 sha256 派生（同一账号永远得到同一组，便于复现）；
    不给则用 `secrets` 取真随机。
    """
    if seed:
        digest = hashlib.sha256(("qimei|" + seed).encode()).digest()
        raw16 = digest[:8]
        raw36 = digest[8:26]
    else:
        raw16 = secrets.token_bytes(8)
        raw36 = secrets.token_bytes(18)

    q16 = raw16.hex()[:QIMEI16_LEN].lower()
    q36 = raw36.hex()[:QIMEI36_LEN].lower()
    # 官方 pad 逻辑：不足 16 位左侧补 "0"
    q16 = q16.rjust(QIMEI16_LEN, "0")
    return {"qimei16": q16, "qimei36": q36}


def make_qimei36(seed: str | None = None) -> str:
    return make_qimei(seed)["qimei36"]


def valid_qimei36(value: str | None) -> bool:
    if not value:
        return False
    v = str(value).strip()
    if len(v) != QIMEI36_LEN:
        return False
    try:
        int(v, 16)
    except ValueError:
        return False
    return True


def acquire(seed: str | None = None) -> dict[str, str]:
    """取一组 qimei（不过账号表），返回 {qimei36, qimei16, source}。

    * `TVK_QIMEI_LOCAL=1` → 本地生成（source=local），离线测试用；
    * 否则优先向 `snowflake.qq.com/ola/v2` 真实注册（source=ola）；
    * 真实注册不可用/失败 → 严格模式直接抛 `NativeUnavailable`，**不静默造值**。
    """
    from . import selfcheck as _sc

    if os.environ.get("TVK_QIMEI_LOCAL", "") == "1":
        q = make_qimei(seed)
        q["source"] = "local"
        return q

    st = _sc.check_native()
    if not st["ok"]:
        raise _sc.NativeUnavailable(
            "缺少原生资产，无法真实注册 QIMEI：%s。%s "
            "（如确实要用本地伪值，显式设置 TVK_QIMEI_LOCAL=1）"
            % ("；".join(st["missing"]), st["hint"]))

    err = ""
    try:
        from . import qimei_reg

        got = qimei_reg.register()
        if got.get("ok") and valid_qimei36(got.get("qimei36")):
            q36 = got["qimei36"]
            return {
                "qimei36": q36,
                "qimei16": got.get("qimei16") or q36[:16],
                "source": "ola",
            }
        err = str(got.get("why") or "未知原因")
    except Exception as exc:  # noqa: BLE001
        err = "%s: %s" % (type(exc).__name__, str(exc)[:160])

    if _sc.strict_mode():
        raise _sc.NativeUnavailable(
            "真实 QIMEI 注册失败：%s。为避免静默使用伪造设备身份，已中止。"
            "（如确实要回退本地伪值，显式设置 TVK_QIMEI_LOCAL=1）" % err)
    q = make_qimei(seed)
    q["source"] = "local-fallback"
    return q


def ensure_qimei(account: dict, *, persist: bool = True,
                 prefer_real: bool = True) -> str:
    """确保账号有 qimei36。

    优先级：
      1. 已有合法 qimei → 直接用（一个账号只注册一次，保持稳定）
      2. 没有 → `acquire()`：真实注册 / 显式本地回退
      3. 落库 `accounts.qimei` / `qimei16`

    注意：新链路（server/identity.py）在**登录前**就创建身份并注册 qimei，
    这里保留给老数据回填与导入接口兼容。
    """
    cur = str((account or {}).get("qimei") or "").strip()
    if valid_qimei36(cur):
        return cur

    seed = "|".join(str((account or {}).get(k) or "") for k in
                    ("vuserid", "uin", "openid", "id", "guid"))
    if prefer_real:
        got = acquire(seed or None)
    else:
        got = make_qimei(seed or None)
        got["source"] = "local"
    val, q16 = got["qimei36"], got.get("qimei16") or got["qimei36"][:16]

    if persist and (account or {}).get("id") is not None:
        try:
            from . import db
            db.execute("UPDATE accounts SET qimei=?, qimei16=? WHERE id=?",
                       (val, q16, account["id"]))
            account["qimei"] = val
            account["qimei16"] = q16
        except Exception:
            pass

        # 已有 device_identities 行时同步，避免身份表与账号表各说各话。
        guid = str((account or {}).get("guid") or "").strip()
        if guid:
            try:
                from . import identity
                if identity.get(guid):
                    identity.ensure(guid=guid, qimei36=val, qimei16=q16,
                                    force_qimei=True)
            except Exception:
                pass
    return val


def backfill() -> dict[str, int]:
    """给所有 qimei 为空/非法的账号补一个（真实注册，失败按严格模式报错）。"""
    from . import db

    rows = db.rows("SELECT id, vuserid, uin, openid, guid, qimei, qimei16 FROM accounts")
    fixed = ok = 0
    for r in rows:
        acc = dict(r)
        has36 = valid_qimei36(acc.get("qimei"))
        has16 = bool(str(acc.get("qimei16") or "").strip())
        if has36 and has16:
            ok += 1
            continue
        ensure_qimei(acc)
        fixed += 1
    return {"total": len(rows), "already_ok": ok, "fixed": fixed}


if __name__ == "__main__":
    import json
    import sys

    if len(sys.argv) > 1 and sys.argv[1] == "--backfill":
        sys.path.insert(0, r"D:\NET\ai\media-service\replica")
        print(json.dumps(backfill(), ensure_ascii=False))
    else:
        print("示例：")
        for seed in ("160134033", None, None):
            print("  ", json.dumps(make_qimei(seed), ensure_ascii=False))
        print("\n校验：")
        for v in ("114878e90dc70df00d2dc6f310001d51ab18", "abc", "", None):
            print(f"  {v!r} -> {valid_qimei36(v)}")
