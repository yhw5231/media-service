"""在手机端 APK 的 dex 里精确定位"扫码登录"的实现类与接口。

线索：埋点名 `login_panel_qqbtn_qrcode_request` / `login_panel_wxbtn_qrcode_request`
      → 手机登录面板确实有 QQ/微信扫码按钮。
思路：先扫哪些类引用了这些埋点，再反向找它们调用的接口。
"""
import os
import re
import zipfile

APK = r"F:\浏览器下载\APK\腾讯视频-手机.apk"
WORK = r"D:\NET\ai\media-service\temp\reverse\dex\_ql"
os.makedirs(WORK, exist_ok=True)

z = zipfile.ZipFile(APK)
dexes = sorted([n for n in z.namelist() if re.match(r"classes\d*\.dex$", n)])

MARKERS = [b"login_panel_qqbtn_qrcode", b"login_panel_wxbtn_qrcode"]
print("=== 哪些 dex 含扫码埋点 ===")
hit_dex = []
for n in dexes:
    b = z.read(n)
    c = sum(len(re.findall(m, b)) for m in MARKERS)
    if c:
        hit_dex.append(n)
        print(f"  {n:14s} x{c}")
        ids = sorted({m.group(0).decode() for m in re.finditer(rb"11[0-9]{8}", b)})
        print(f"      appid 候选: {ids[:10]}")

if not hit_dex:
    print("  未命中")
    raise SystemExit(1)

# 把命中的 dex 解出来
for n in hit_dex[:1]:
    if not os.path.exists(os.path.join(WORK, n)):
        z.extract(n, WORK)

n = hit_dex[0]
b = z.read(n)

print(f"\n=== {n} 里与 qrcode 相关的类名 ===")
names = set()
for m in re.finditer(rb"L([A-Za-z0-9_/$]*[Qq][Rr][Cc]ode[A-Za-z0-9_/$]*);", b):
    names.add(m.group(1).decode())
for m in re.finditer(rb"L([A-Za-z0-9_/$]*QrLogin[A-Za-z0-9_/$]*);", b):
    names.add(m.group(1).decode())
for x in sorted(names)[:40]:
    print("  ", x)

print(f"\n=== {n} 里的 URL / 接口 ===")
seen = set()
for m in re.finditer(rb"https?://[A-Za-z0-9./_\-?=&%+:#~]{6,120}", b):
    u = m.group(0).decode("latin1")
    if any(k in u.lower() for k in ("login", "qr", "scan", "ptlogin", "openmobile",
                                     "auth", "uuid", "wx")):
        if u not in seen:
            seen.add(u)
            print("  ", u[:130])
print(f"  共 {len(seen)} 条")

print(f"\n=== {n} 里含 qr 的路径/参数串 ===")
seen2 = set()
for m in re.finditer(rb"[/][A-Za-z0-9_\-]*(?:qr|Qr|QR)[A-Za-z0-9_\-/]*", b):
    v = m.group(0).decode("latin1")
    if 4 < len(v) < 60 and v not in seen2:
        seen2.add(v)
        print("  ", v)
print(f"  共 {len(seen2)} 条")