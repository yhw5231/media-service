"""端到端验证：真实注册的 qimei → 写进账号 → getvinfo 是否接受（em=0, fhd=197）。"""
import asyncio
import json
import os
import sqlite3
import sys

ROOT = r"D:\NET\ai\media-service"
sys.path.insert(0, os.path.join(ROOT, "replica"))
os.environ.setdefault("TV_QIMEI_SO",
                      os.path.join(ROOT, "temp", "native", "_so", "lib", "arm64-v8a", "libqimei.so"))

DB = os.path.join(ROOT, "replica", "data", "replica.db")

from server import qimei_reg, vinfo_phone  # noqa: E402

ok = bad = 0


def ck(name, cond, detail=""):
    global ok, bad
    if cond:
        ok += 1
        print(f"  ✓ {name}  {detail}")
    else:
        bad += 1
        print(f"  ✗ {name}  {detail}")


print("=== 1) 连续注册两次，确认服务端每次签发不同 qimei ===")
r1 = qimei_reg.register()
r2 = qimei_reg.register()
print("  #1:", r1.get("qimei36"), "ok=", r1.get("ok"))
print("  #2:", r2.get("qimei36"), "ok=", r2.get("ok"))
ck("注册成功", r1.get("ok") and r2.get("ok"), r1.get("why", ""))
ck("两次不同（服务端实时签发）",
   bool(r1.get("qimei36")) and r1.get("qimei36") != r2.get("qimei36"))
ck("长度均为 36", len(r1.get("qimei36", "")) == 36
   and len(r2.get("qimei36", "")) == 36)
ck("均为合法 hex",
   all(c in "0123456789abcdef" for c in (r1.get("qimei36") or "x")))

if not r1.get("ok"):
    print("\n注册未成功，停止")
    sys.exit(1)

REAL = r1["qimei36"]

print("\n=== 2) 写进账号 id=11 ===")
con = sqlite3.connect(DB, timeout=10)
con.row_factory = sqlite3.Row
con.execute("UPDATE accounts SET qimei=?, qimei16=? WHERE id=11",
            (REAL, r1["qimei16"]))
con.commit()
row = dict(con.execute("SELECT * FROM accounts WHERE id=11").fetchone())
con.close()
print(f"  qimei  = {row['qimei']}")
print(f"  qimei16= {row['qimei16']}")


print("\n=== 3) getvinfo 是否接受这个真实 qimei ===")


async def probe(defn="fhd"):
    r = await vinfo_phone.getvinfo_phone(
        "i0032qxbi2v", defn, account=row, platform="10303", sdtfrom="v5000",
        encrypt_ver="2.0")
    items = r.get("items") or []
    sent = ((r.get("request") or {}).get("params") or {}).get("qimei")
    return r, (items[0].get("br") if items else None), sent


r, br, sent = asyncio.run(probe())
print(f"  s={r.get('s')} em={r.get('em')} exem={r.get('exem')} br={br}")
print(f"  实际发送的 qimei = {sent!r}")
ck("qimei 真的发出去了", sent == REAL, f"{sent!r}")
ck("服务端接受（em=0）", r.get("em") == 0, f"em={r.get('em')} exem={r.get('exem')}")
ck("拿到 1080P（br=197）", br == 197, f"br={br}")

fl = [(x.get("defn"), x.get("br"), x.get("sb")) for x in (r.get("defn_list") or [])]
print(f"  档位表: {fl}")

print(f"\n通过 {ok} 项，失败 {bad} 项")
print("REAL QIMEI OK" if bad == 0 else "REAL QIMEI BROKEN")

json.dump({"qimei36": REAL, "qimei16": r1["qimei16"],
           "verified": bad == 0},
          open(os.path.join(ROOT, "temp", "dumps", "tools", "_qimei_real.json"), "w",
               encoding="utf-8"), ensure_ascii=False, indent=2)