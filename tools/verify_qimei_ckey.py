"""关键验证：账号有 qimei 后，ckey 重新生成，服务端是否仍接受（em=0）。"""
import asyncio
import os
import sqlite3
import sys

DB = r"D:\NET\ai\media-service\replica\data\replica.db"
os.environ["TVK_DB"] = DB
sys.path.insert(0, r"D:\NET\ai\media-service\replica")

from server import vinfo_phone  # noqa: E402

con = sqlite3.connect(DB)
con.row_factory = sqlite3.Row
row = dict(con.execute("SELECT * FROM accounts WHERE id=11").fetchone())
print(f"id=11 vuid={row.get('vuserid')} qimei={row.get('qimei')} "
      f"qimei16={row.get('qimei16')}\n")


async def main():
    print("=== 1) 带账号 qimei（新行为）===")
    r = await vinfo_phone.getvinfo_phone(
        "i0032qxbi2v", "fhd", account=row, platform="10303", sdtfrom="v5000",
        encrypt_ver="2.0")
    req = r.get("request") or {}
    p = req.get("params") or {}
    print(f"  s={r.get('s')} em={r.get('em')} exem={r.get('exem')} "
          f"vi={len(r.get('items') or [])}")
    print(f"  qimei 已发送: {p.get('qimei')!r}")
    print(f"  abuserid    : {p.get('abuserid')!r}")
    print(f"  ckey_len    : {req.get('ckey_len')}")
    dl = [(x.get('defn'), x.get('br'), x.get('sb')) for x in (r.get('defn_list') or [])]
    print(f"  fl={dl}")
    br = (r.get('items') or [{}])[0].get('br')
    print(f"  br={br}  {'✅ 1080P' if br == 197 else ''}")

    print("\n=== 2) 对照：不带 qimei（旧行为）===")
    acc2 = dict(row)
    acc2["qimei"] = ""
    r2 = await vinfo_phone.getvinfo_phone(
        "i0032qxbi2v", "fhd", account=acc2, platform="10303", sdtfrom="v5000",
        encrypt_ver="2.0")
    p2 = (r2.get("request") or {}).get("params") or {}
    print(f"  s={r2.get('s')} em={r2.get('em')} br={(r2.get('items') or [{}])[0].get('br')}")
    print(f"  qimei 发送值: {p2.get('qimei')!r}")

    print("\n=== 3) ckey 是否随 qimei 变化 ===")
    ck_a = vinfo_phone._ckey_for(row.get("guid"), "i0032qxbi2v", "10303", row.get("qimei"))
    ck_b = vinfo_phone._ckey_for(row.get("guid"), "i0032qxbi2v", "10303", "")
    print(f"  带 qimei 的 ckey: {ck_a[:24]}… (len {len(ck_a)})")
    print(f"  空 qimei 的 ckey: {ck_b[:24]}… (len {len(ck_b)})")
    print(f"  两者不同: {ck_a != ck_b}")


asyncio.run(main())