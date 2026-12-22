"""从官方 APK 取出 TokenKeyType 的真实枚举值（版本已重编号）。"""
import os
import re
import subprocess
import zipfile

APK = r"D:\NET\ai\media-service\temp\apk\_apk\TencentVideo_V9.04.90.32548_20563.apk"
WORK = r"D:\NET\ai\media-service\temp\reverse\dex\_tk"
BAKSMALI = r"D:\NET\ai\media-service\temp\tools_bin\baksmali.jar"
os.makedirs(WORK, exist_ok=True)

z = zipfile.ZipFile(APK)
hit = None
for n in sorted(z.namelist()):
    if not re.match(r"classes\d*\.dex$", n):
        continue
    b = z.read(n)
    if b"QQ_HULIAN" in b and b"TokenKeyType" in b:
        hit = n
        break
print("TokenKeyType 所在 dex:", hit)
if not hit:
    raise SystemExit(1)

dexpath = os.path.join(WORK, hit)
if not os.path.exists(dexpath):
    z.extract(hit, WORK)
out = os.path.join(WORK, hit.replace(".dex", ""))
if not os.path.isdir(out):
    r = subprocess.run(["java", "-Xmx3g", "-jar", BAKSMALI, "d", dexpath, "-o", out],
                       capture_output=True, text=True)
    print("baksmali rc=", r.returncode, (r.stderr or "")[:120])

target = None
for root, _, fs in os.walk(out):
    for f in fs:
        if f == "TokenKeyType.smali":
            target = os.path.join(root, f)
            break
    if target:
        break
print("文件:", (target or "").replace(WORK, ""))
if not target:
    raise SystemExit(1)

lines = open(target, encoding="utf-8", errors="replace").read().split("\n")
consts, pending, res = {}, None, {}
for l in lines:
    s = l.strip()
    m = re.search(r"^const/(?:4|16) (\w+), (0x[0-9a-fA-F]+|-?\d+)$", s)
    if m:
        consts[m.group(1)] = int(m.group(2), 0)
        continue
    m = re.search(r'const-string(?:/jumbo)? (\w+), "([^"]+)"', s)
    if m:
        pending = (m.group(1), m.group(2))
        continue
    m = re.search(r"invoke-direct \{([^}]*)\}, L[\w/$]+;-><init>\(Ljava/lang/String;I", s)
    if m and pending:
        regs = [r.strip() for r in m.group(1).split(",")]
        if len(regs) >= 3 and regs[1] == pending[0]:
            v = consts.get(regs[2])
            if v is not None and pending[1] not in res:
                res[pending[1]] = v
        pending = None

print(f"\n共 {len(res)} 个枚举值：")
for k, v in sorted(res.items(), key=lambda kv: kv[1]):
    print(f"  {v:5d}  {k}")
