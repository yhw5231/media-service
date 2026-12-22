"""真模拟缺 .so：把所有候选路径清空后再调用，验证是否明确报错。"""
import os
import sys

ROOT = r"D:\NET\ai\media-service"
sys.path.insert(0, os.path.join(ROOT, "replica"))

from server import ckey_native as cn  # noqa: E402
from server import ckey_qimei as cq    # noqa: E402
from server import selfcheck  # noqa: E402
from server import qimei_gen  # noqa: E402

G, V, Q = "1e5d5104de19f19c5aece62a2bcc516c", "i0032qxbi2v", "924413198024891bc914c48d10001951ab1c"

# 清空所有候选（模拟镜像里根本没有 .so）
cq.SO_CANDIDATES = ()
cn.SO_CANDIDATES_PHONE = ()
cn.SO_CANDIDATES = ()
selfcheck.QIMEI_SO_CANDIDATES = ()
selfcheck.CKEY_PHONE_CANDIDATES = ()
selfcheck.REGISTRY_CANDIDATES = ()
os.environ.pop("TV_QIMEI_SO", None)
os.environ.pop("TV_CKEY_SO_PHONE", None)

st = selfcheck.check_native()
print("=== selfcheck ===")
print("  ok     :", st["ok"])
print("  missing:", st["missing"])

print("\n=== ckey_qimei.make_ckey ===")
try:
    k = cq.make_ckey(G, V, "10303", Q)
    print(f"  ❌ 静默返回 len={len(k)}")
except selfcheck.NativeUnavailable as exc:
    print(f"  ✅ NativeUnavailable: {str(exc)[:180]}")
except Exception as exc:  # noqa: BLE001
    print(f"  ⚠️ {type(exc).__name__}: {str(exc)[:160]}")

print("\n=== ckey_native.make_ckey_phone ===")
try:
    k = cn.make_ckey_phone(G, V, "10303", qimei=Q)
    print(f"  ❌ 静默返回 len={len(k)}")
except selfcheck.NativeUnavailable as exc:
    print(f"  ✅ NativeUnavailable: {str(exc)[:180]}")
except Exception as exc:  # noqa: BLE001
    print(f"  ⚠️ {type(exc).__name__}: {str(exc)[:160]}")

print("\n=== qimei_gen.ensure_qimei（严格模式）===")
try:
    v = qimei_gen.ensure_qimei({"id": None, "vuserid": "T", "qimei": ""})
    print(f"  ❌ 静默返回 {v[:16]}…")
except selfcheck.NativeUnavailable as exc:
    print(f"  ✅ NativeUnavailable: {str(exc)[:180]}")
except Exception as exc:  # noqa: BLE001
    print(f"  ⚠️ {type(exc).__name__}: {str(exc)[:160]}")

print("\n=== 非严格模式应允许本地回退 ===")
os.environ["TVK_QIMEI_LOCAL"] = "1"
try:
    v = qimei_gen.ensure_qimei({"id": None, "vuserid": "T", "qimei": ""})
    print(f"  ✅ 回退本地: {v[:16]}… len={len(v)}")
except Exception as exc:  # noqa: BLE001
    print(f"  ❌ {type(exc).__name__}: {str(exc)[:160]}")