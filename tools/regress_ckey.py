"""ckey 回归（考虑 arm32/arm64 引擎共存约束）。

关键约束（已实测）：
  `import ckey_qimei` 会用 arm64 语义的 handler 覆盖全局 `_HANDLERS`，
  之后 `ckey_native.make_ckey_tv`（arm32）必须显式拒绝，否则静默出错。
  所以 tv ckey 只能在**未导入 ckey_qimei** 的进程里测。
"""
import os
import sys

ROOT = r"D:\NET\ai\media-service"
sys.path.insert(0, os.path.join(ROOT, "replica"))
# `.so` 已归档到 temp/native/（不在仓库里）；按候选顺序找第一个存在的副本
_SO_CANDIDATES = (
    os.path.join(ROOT, "temp", "native", "replica-bundled", "server", "native", "libqimei.so"),
    os.path.join(ROOT, "temp", "native", "_so", "lib", "arm64-v8a", "libqimei.so"),
    os.path.join(ROOT, "replica", "server", "native", "libqimei.so"),
)
os.environ.setdefault(
    "TV_QIMEI_SO",
    next((p for p in _SO_CANDIDATES if os.path.isfile(p)), _SO_CANDIDATES[0]))

GUID = "1e5d5104de19f19c5aece62a2bcc516c"
VID = "o00469d6jyd"
QIMEI = "5e937a6cc4d5364cf9fdfad8e1616834f9c1"

from server import ckey_native as cn  # noqa: E402

ok = bad = 0


def ck(name, cond, detail=""):
    global ok, bad
    if cond:
        ok += 1
        print(f"  ✓ {name}  {detail}")
    else:
        bad += 1
        print(f"  ✗ {name}  {detail}")


print("=== 阶段 A：只 import ckey_native（arm32 可用）===")
try:
    k = cn.make_ckey_phone(GUID, VID, "10303", qimei=QIMEI)
    ck("phone ckey = 240", len(k) == 240, f"len={len(k)} {k[:12]}…")
except Exception as exc:  # noqa: BLE001
    ck("phone ckey", False, str(exc)[:110])

try:
    k2 = cn.make_ckey_tv(GUID, VID, "10201", qimei=QIMEI)
    ck("tv ckey 以 --01 开头", k2.startswith("--01"), f"len={len(k2)} {k2[:12]}…")
except Exception as exc:  # noqa: BLE001
    ck("tv ckey", False, str(exc)[:110])

try:
    a = cn.make_ckey_phone(GUID, VID, "10303", qimei=QIMEI)
    b = cn.make_ckey_phone(GUID, VID, "10303", qimei=QIMEI)
    ck("phone ckey 确定性", a == b)
except Exception as exc:  # noqa: BLE001
    ck("确定性", False, str(exc)[:110])

print("\n=== 阶段 B：import ckey_qimei（arm64 语义）===")
from server import ckey_qimei as cq  # noqa: E402

try:
    k3 = cq.make_ckey(GUID, VID, "10303", QIMEI)
    ck("qimei ckey = 240", len(k3) == 240, f"len={len(k3)} {k3[:12]}…")
except Exception as exc:  # noqa: BLE001
    ck("qimei ckey", False, str(exc)[:110])

try:
    k4 = cn.make_ckey_phone(GUID, VID, "10303", qimei=QIMEI)
    ck("import 后 phone 仍可用", len(k4) == 240, f"len={len(k4)}")
except Exception as exc:  # noqa: BLE001
    ck("import 后 phone", False, str(exc)[:110])

# arm32 必须明确拒绝（不能静默给错值）
try:
    k5 = cn.make_ckey_tv(GUID, VID, "10201", qimei=QIMEI)
    ck("arm32 应显式拒绝（防静默错误）", False,
       f"未拒绝！返回 len={len(k5)} {k5[:12]!r}")
except Exception as exc:  # noqa: BLE001
    is_guard = "不可用" in str(exc)
    ck("arm32 应显式拒绝（防静默错误）", is_guard, str(exc)[:90])

print("\n=== 阶段 C：服务端仍接受 ===")
import asyncio
import sqlite3

from server import vinfo_phone  # noqa: E402

con = sqlite3.connect(os.path.join(ROOT, "replica", "data", "replica.db"), timeout=10)
con.row_factory = sqlite3.Row
row = dict(con.execute("SELECT * FROM accounts WHERE id=11").fetchone())
con.close()


async def probe():
    r = await vinfo_phone.getvinfo_phone(
        "i0032qxbi2v", "fhd", account=row, platform="10303", sdtfrom="v5000",
        encrypt_ver="2.0")
    items = r.get("items") or []
    return r, (items[0].get("br") if items else None)


r, br = asyncio.run(probe())
ck("getvinfo em=0 且 fhd=197", r.get("em") == 0 and br == 197,
   f"s={r.get('s')} em={r.get('em')} br={br}")

print(f"\n通过 {ok} 项，失败 {bad} 项")
print("CKEY REGRESSION OK" if bad == 0 else "CKEY REGRESSION BROKEN")