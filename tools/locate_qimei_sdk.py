"""定位 QIMEI SDK：哪个 dex 含 com/tencent/qimei，以及 QIMEI36 的生成入口。"""
import re
import zipfile

APK = r"F:\浏览器下载\APK\腾讯视频-手机.apk"
z = zipfile.ZipFile(APK)
dexes = sorted([n for n in z.namelist() if re.match(r"classes\d*\.dex$", n)])

print("=== 含 com/tencent/qimei 的 dex ===")
hits = []
for n in dexes:
    b = z.read(n)
    c = b.count(b"Lcom/tencent/qimei/")
    if c:
        hits.append((n, c))
        print(f"  {n:16s} {c} 处")
if not hits:
    print("  未找到 com/tencent/qimei")
    raise SystemExit(1)

# 在命中最多的 dex 里找关键类名与字符串
hits.sort(key=lambda x: -x[1])
n = hits[0][0]
b = z.read(n)
print(f"\n=== {n} 里的 QIMEI 类名（前 40）===")
names = set()
for m in re.finditer(rb"Lcom/tencent/qimei/([A-Za-z0-9_/$]+);", b):
    names.add(m.group(1).decode())
for x in sorted(names)[:40]:
    print("  com/tencent/qimei/" + x)
print(f"  共 {len(names)} 个")

print(f"\n=== {n} 里的 QIMEI 相关字符串（qimei/36/newUser 等）===")
seen = set()
for m in re.finditer(rb"[A-Za-z0-9_:/.]{4,60}", b):
    s = m.group(0).decode("latin1")
    low = s.lower()
    if ("qimei" in low or "q36" in low) and s not in seen and len(s) < 50:
        seen.add(s)
for x in sorted(seen)[:40]:
    print("  ", x)
print(f"  共 {len(seen)} 条")