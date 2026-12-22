"""确认 ckey 在缺 .so 时也给出明确的 NativeUnavailable（而不是含糊的 CKeyError）。"""
import os
import sys

ROOT = r"D:\NET\ai\media-service"
sys.path.insert(0, os.path.join(ROOT, "replica"))

from server import ckey_native as cn  # noqa: E402
from server import ckey_qimei as cq    # noqa: E402
from server import selfcheck  # noqa: E402

G, V, Q = "1e5d5104de19f19c5aece62a2bcc516c", "i0032qxbi2v", "924413198024891bc914c48d10001951ab1c"

print("=== 正常 ===")
try:
    k = cq.make_ckey(G, V, "10303", Q)
    print(f"  qimei ckey len={len(k)} ✅")
except Exception as exc:  # noqa: BLE001
    print(f"  ❌ {type(exc).__name__}: {str(exc)[:110]}")

# 模拟缺 .so
orig_q = cq.SO_CANDIDATES
orig_cn = cn.SO_CANDIDATES_PHONE
cq.SO_CANDIDATES = (r"D:\不存在\libqimei.so",)
cn.SO_CANDIDATES_PHONE = (r"D:\不存在\libckeygenerator.so",)
os.environ["TV_QIMEI_SO"] = r"D:\不存在\libqimei.so"
os.environ["TV_CKEY_SO_PHONE"] = r"D:\不存在\libckeygenerator.so"

print("\n=== 缺 .so：ckey_qimei 行为 ===")
try:
    k = cq.make_ckey(G, V, "10303", Q)
    print(f"  ❌ 仍返回 len={len(k)}（不该）")
except selfcheck.NativeUnavailable as exc:
    print(f"  ✅ NativeUnavailable: {str(exc)[:150]}")
except Exception as exc:  # noqa: BLE001
    print(f"  ⚠️ {type(exc).__name__}: {str(exc)[:150]}")

print("\n=== 缺 .so：ckey_native 行为 ===")
try:
    k = cn.make_ckey_phone(G, V, "10303", qimei=Q)
    print(f"  ❌ 仍返回 len={len(k)}（不该）")
except selfcheck.NativeUnavailable as exc:
    print(f"  ✅ NativeUnavailable: {str(exc)[:150]}")
except Exception as exc:  # noqa: BLE001
    print(f"  ⚠️ {type(exc).__name__}: {str(exc)[:150]}")

cq.SO_CANDIDATES = orig_q
cn.SO_CANDIDATES_PHONE = orig_cn
for k in ("TV_QIMEI_SO", "TV_CKEY_SO_PHONE"):
    os.environ.pop(k, None)
print("\n还原后 ok:", selfcheck.check_native()["ok"])