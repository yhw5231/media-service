"""核查 mid_for 是否把 (name,sig) 记入 mid_name —— 决定 z/e.p 回调能否被识别。"""
import os
import sys

ROOT = r"D:\NET\ai\media-service"
sys.path.insert(0, os.path.join(ROOT, "replica"))
os.environ.setdefault("TV_QIMEI_SO",
                      os.path.join(ROOT, "temp", "native", "_so", "lib", "arm64-v8a", "libqimei.so"))

from server import ckey_qimei as q  # noqa: E402

print("=== mid_for 源码 ===")
import inspect
try:
    print(inspect.getsource(q.QimeiEmu.mid_for))
except Exception as exc:  # noqa: BLE001
    print("取源码失败:", str(exc)[:120])
    src = inspect.getsource(q.QimeiEmu)
    for i, ln in enumerate(src.split("\n")):
        if "mid_for" in ln or "mid_name" in ln:
            print(f"  {i}: {ln.strip()[:110]}")

print("\n=== _mid_name ===")
try:
    print(inspect.getsource(q._mid_name))
except Exception as exc:  # noqa: BLE001
    print("取源码失败:", str(exc)[:120])

print("\n=== 实测 mid_for 是否回填 ===")
try:
    e = q._engine()
    mid = e.mid_for("p", "(ILjava/lang/String;)Ljava/lang/String;")
    print("  mid_for ->", hex(mid))
    mp = q._mid_name(e)
    print("  _mid_name(mid) ->", mp.get(mid))
    print("  回填成功:", mp.get(mid) is not None)
except Exception as exc:  # noqa: BLE001
    print("  实测失败:", type(exc).__name__, str(exc)[:160])