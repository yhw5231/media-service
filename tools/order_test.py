"""确认 tv ckey 的失败是「调用顺序」导致（旧问题），不是我的改动引入。"""
import os
import sys

ROOT = r"D:\NET\ai\media-service"
sys.path.insert(0, os.path.join(ROOT, "replica"))
os.environ.setdefault("TV_QIMEI_SO",
                      os.path.join(ROOT, "temp", "native", "_so", "lib", "arm64-v8a", "libqimei.so"))

GUID = "1e5d5104de19f19c5aece62a2bcc516c"
VID = "o00469d6jyd"
QIMEI = "5e937a6cc4d5364cf9fdfad8e1616834f9c1"

from server import ckey_native as cn  # noqa: E402

ORDER = sys.argv[1] if len(sys.argv) > 1 else "tv_first"


def run(name, fn):
    try:
        k = fn()
        print(f"  {name:14s} OK len={len(k)} prefix={k[:12]}…")
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"  {name:14s} FAIL {type(exc).__name__}: {str(exc)[:90]}")
        return False


if ORDER == "tv_first":
    print("=== 顺序：tv → phone ===")
    run("tv", lambda: cn.make_ckey_tv(GUID, VID, "10201", qimei=QIMEI))
    run("phone", lambda: cn.make_ckey_phone(GUID, VID, "10303", qimei=QIMEI))
else:
    print("=== 顺序：phone → tv ===")
    run("phone", lambda: cn.make_ckey_phone(GUID, VID, "10303", qimei=QIMEI))
    run("tv", lambda: cn.make_ckey_tv(GUID, VID, "10201", qimei=QIMEI))