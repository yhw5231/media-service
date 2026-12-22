"""最终验收汇总：跑所有关键测试并给出统一结论。

注意：本机沙箱禁止子进程通过管道捕获输出（EPERM），
所以这里用临时文件重定向，而不是 capture_output。
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile

SUITES = [
    ("算法与参数审计", "tools/final_audit.py"),
    ("可播性验证", "tools/verify_playable.py"),
    ("mp4 真实时长", "tools/mp4_duration.py"),
    ("网关分阶段", "tools/staged_test.py"),
    ("全链路", "tools/fullchain.py"),
    ("全路由冒烟", "tools/smoke_routes.py"),
]

results = []
for name, script in SUITES:
    fd, tmp = tempfile.mkstemp(suffix=".log")
    os.close(fd)
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            r = subprocess.run([sys.executable, script], stdout=fh,
                               stderr=subprocess.STDOUT, cwd=os.getcwd())
        out = open(tmp, encoding="utf-8", errors="replace").read()
    finally:
        try:
            os.remove(tmp)
        except Exception:
            pass

    passed = r.returncode == 0
    summary = ""
    for ln in reversed([x.strip() for x in out.splitlines() if x.strip()][-12:]):
        if any(k in ln for k in ("通过", "PASSED", "FAILED")):
            summary = ln
            break
    results.append((name, passed, summary, out))
    print(f"{'✓' if passed else '✗'} {name:16s} {summary}")

allok = all(p for _, p, _, _ in results)
if not allok:
    print("\n--- 失败详情 ---")
    for name, passed, _, out in results:
        if passed:
            continue
        print(f"\n[{name}]")
        for ln in [x for x in out.splitlines() if "✗" in x][:8]:
            print("  " + ln.strip()[:180])

print("\n" + "=" * 56)
print("全部通过" if allok else "存在失败项")
print("=" * 56)
sys.exit(0 if allok else 1)
