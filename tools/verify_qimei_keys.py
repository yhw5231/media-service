"""核实：Qimei.getQimei16/getQimei36 到底读的是响应键还是策略开关。"""
import io
import re

p = r"D:\NET\ai\media-service\temp\reverse\dex\_off30\com\tencent\qimei\sdk\Qimei.smali"
lines = io.open(p, encoding="utf-8", errors="replace").read().split("\n")

for target in ("getQimei16", "getQimei36"):
    for i, ln in enumerate(lines):
        if ln.startswith(".method") and f"->{target}(" in ln:
            print(f"\n{'=' * 70}\n{ln.strip()}")
            for j in range(i + 1, min(len(lines), i + 80)):
                t = lines[j].strip()
                if t.startswith(".end method"):
                    break
                if not t or t.startswith(".line") or t.startswith(".local"):
                    continue
                print(f"  {j + 1:5d}: {t[:104]}")
            break

# 同时看 al/c 的响应键解析
p2 = r"D:\NET\ai\media-service\temp\reverse\dex\_off30\com\tencent\qimei\al\c.smali"
s2 = io.open(p2, encoding="utf-8", errors="replace").read()
print(f"\n{'=' * 70}\n=== al/c.smali 的 const-strings ===")
for m in re.finditer(r'const-string(?:/jumbo)?\s+(\w+),\s*"([^"]{1,30})"', s2):
    print(f"  {m.group(1):4s} {m.group(2)!r}")