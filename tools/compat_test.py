"""验证：import ckey_qimei 后，ckey_native 的 arm32(tv) 路径是否失效（既有兼容问题）。"""
import os
import sys

ROOT = r"D:\NET\ai\media-service"
sys.path.insert(0, os.path.join(ROOT, "replica"))
os.environ.setdefault("TV_QIMEI_SO",
                      os.path.join(ROOT, "temp", "native", "_so", "lib", "arm64-v8a", "libqimei.so"))

GUID = "1e5d5104de19f19c5aece62a2bcc516c"
VID = "o00469d6jyd"
QIMEI = "5e937a6cc4d5364cf9fdfad8e1616834f9c1"

FROM_Q = "--from-qimei" in sys.argv

from server import ckey_native as cn  # noqa: E402

if FROM_Q:
    from server import ckey_qimei  # noqa: E402,F401   ← 会覆盖全局 _HANDLERS

print(f"import ckey_qimei: {FROM_Q}")
for name, fn in (("phone", lambda: cn.make_ckey_phone(GUID, VID, "10303", qimei=QIMEI)),
                 ("tv", lambda: cn.make_ckey_tv(GUID, VID, "10201", qimei=QIMEI))):
    try:
        k = fn()
        print(f"  {name:6s} OK len={len(k)} prefix={k[:12]}…")
    except Exception as exc:  # noqa: BLE001
        print(f"  {name:6s} FAIL {type(exc).__name__}: {str(exc)[:100]}")