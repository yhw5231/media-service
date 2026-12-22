"""分析 ola/v2 响应 data 的形态，判断加密算法。

已知：3 次响应 data 均为 base64，长度相同、内容不同。
"""
import base64
import hashlib
import json
import os

import httpx

ROOT = r"D:\NET\ai\media-service\tools"
body = open(os.path.join(ROOT, "_qimei_body_correct_0.txt"), encoding="utf-8").read()

samples = []
with httpx.Client(timeout=20.0) as c:
    for _ in range(3):
        r = c.post("https://snowflake.qq.com/ola/v2", content=body.encode(),
                   headers={"Content-Type": "application/json"})
        j = r.json()
        samples.append(j["data"])
        print("data:", j["data"][:60], "…")

print()
for i, d in enumerate(samples):
    raw = base64.b64decode(d)
    print(f"[{i}] base64_len={len(d)}  raw_len={len(raw)}")
    print(f"    raw hex : {raw[:32].hex()}")
    print(f"    raw repr: {raw[:40]!r}")
    print(f"    md5     : {hashlib.md5(raw).hexdigest()[:16]}")

raw0 = base64.b64decode(samples[0])
print(f"\n=== 长度分析 ===")
print(f"  raw_len = {len(raw0)}")
for name, n in (("16 的倍数", 16), ("8 的倍数", 8), ("4 的倍数", 4)):
    print(f"  {name}: {len(raw0) % n == 0}")

# 信封里的字段，可能是密钥材料
env = json.loads(body)
print(f"\n=== 信封字段 ===")
for k, v in env.items():
    sv = str(v)
    print(f"  {k:5s} len={len(sv):<5d} {sv[:60]!r}")
    if k in ("ky", "pms"):
        try:
            b = base64.b64decode(v)
            print(f"        b64→{len(b)}B hex={b[:24].hex()}")
        except Exception as exc:  # noqa: BLE001
            print("        b64 解码失败:", str(exc)[:50])

# sn 的形态
sn = env.get("sn", "")
print(f"\n  sn len={len(sn)} 全hex={all(c in '0123456789abcdef' for c in sn)}")
print(f"  sn = {sn}")

# 保存样本
json.dump({"envelope": env, "samples": samples},
          open(os.path.join(ROOT, "_qimei_resp_samples.json"), "w", encoding="utf-8"),
          ensure_ascii=False, indent=2)
print("\n样本已存 tools\\_qimei_resp_samples.json")