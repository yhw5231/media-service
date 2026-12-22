"""验证自检行为：正常 / 缺 .so 两种情况。"""
import json
import os
import sys

ROOT = r"D:\NET\ai\media-service"
sys.path.insert(0, os.path.join(ROOT, "replica"))

from server import qimei_gen, selfcheck  # noqa: E402

print("=" * 70)
print("场景 1：资产齐全（正常）")
print("=" * 70)
st = selfcheck.check_native()
print("  ok      :", st["ok"])
print("  missing :", st["missing"])
print("  ckey    :", st["paths"]["ckey_phone"],
      f"({st['bytes']['ckey_phone'] // 1024} KB)")
print("  qimei   :", st["paths"]["qimei_so"],
      f"({st['bytes']['qimei_so'] // 1024} KB)")
print("  registry:", st["paths"]["qimei_registry"],
      f"({st['bytes']['qimei_registry']} B)")
print("  deps    :", st["deps"])
print("  strict  :", selfcheck.strict_mode())
try:
    selfcheck.require_native()
    print("  require_native: 通过 ✅")
except Exception as exc:  # noqa: BLE001
    print("  require_native: 抛错 ❌", str(exc)[:100])

print()
print("=" * 70)
print("场景 2：模拟缺 .so（把 TV_QIMEI_SO 指向不存在的路径 + 隐藏 native）")
print("=" * 70)
# 用环境变量指向不存在文件；同时把 selfcheck 的候选路径临时清空
os.environ["TV_QIMEI_SO"] = r"D:\不存在\libqimei.so"
os.environ["TV_CKEY_SO_PHONE"] = r"D:\不存在\libckeygenerator.so"
orig_q = selfcheck.QIMEI_SO_CANDIDATES
orig_c = selfcheck.CKEY_PHONE_CANDIDATES
orig_r = selfcheck.REGISTRY_CANDIDATES
selfcheck.QIMEI_SO_CANDIDATES = (r"D:\不存在\libqimei.so",)
selfcheck.CKEY_PHONE_CANDIDATES = (r"D:\不存在\libckeygenerator.so",)
selfcheck.REGISTRY_CANDIDATES = (r"D:\不存在\_qimei_registry.json",)

st2 = selfcheck.check_native()
print("  ok      :", st2["ok"])
print("  missing :", st2["missing"])
print("  strict  :", selfcheck.strict_mode())

print("\n  --- require_native 应明确抛错 ---")
try:
    selfcheck.require_native()
    print("  ❌ 没有抛错（不符合预期）")
except selfcheck.NativeUnavailable as exc:
    print("  ✅ 抛出 NativeUnavailable:")
    print("     ", str(exc)[:200])

print("\n  --- ensure_qimei 应明确抛错（严格模式）---")
try:
    v = qimei_gen.ensure_qimei({"id": 999, "vuserid": "X", "qimei": ""})
    print("  ❌ 静默返回了:", v[:20], "（不符合预期）")
except selfcheck.NativeUnavailable as exc:
    print("  ✅ 抛出 NativeUnavailable:")
    print("     ", str(exc)[:220])
except Exception as exc:  # noqa: BLE001
    print("  ⚠️ 抛了别的异常:", type(exc).__name__, str(exc)[:150])

print("\n  --- 非严格模式（TVK_QIMEI_LOCAL=1）应回退本地 ---")
os.environ["TVK_QIMEI_LOCAL"] = "1"
print("  strict:", selfcheck.strict_mode())
try:
    v = qimei_gen.ensure_qimei({"id": None, "vuserid": "X", "qimei": ""})
    print("  ✅ 回退本地生成:", v[:20], "len =", len(v))
except Exception as exc:  # noqa: BLE001
    print("  ❌", type(exc).__name__, str(exc)[:150])

# 还原
selfcheck.QIMEI_SO_CANDIDATES = orig_q
selfcheck.CKEY_PHONE_CANDIDATES = orig_c
selfcheck.REGISTRY_CANDIDATES = orig_r
for k in ("TV_QIMEI_SO", "TV_CKEY_SO_PHONE", "TVK_QIMEI_LOCAL"):
    os.environ.pop(k, None)

print("\n" + "=" * 70)
print("还原后确认资产仍齐全：", selfcheck.check_native()["ok"])
print("=" * 70)