"""从 getvinfo 原始响应里找会员等级线索（vl.vi / fl.fi / 顶层字段）。"""
import asyncio
import json
import sqlite3
import sys

sys.path.insert(0, r"D:\NET\ai\media-service\replica")

from server import vinfo_phone  # noqa: E402

con = sqlite3.connect(r"D:\NET\ai\media-service\replica\data\replica.db")
con.row_factory = sqlite3.Row
row = dict(con.execute("SELECT * FROM accounts WHERE id=11").fetchone())


async def main():
    r = await vinfo_phone.getvinfo_phone(
        "i0032qxbi2v", "fhd", account=row, platform="10303", sdtfrom="v5000",
        encrypt_ver="2.0")
    raw = r.get("raw") or {}
    print("=== 顶层字段 ===")
    for k in raw:
        if k in ("vl", "fl"):
            continue
        print(f"  {k} = {json.dumps(raw[k], ensure_ascii=False)[:120]}")

    print("\n=== vl ===")
    vl = raw.get("vl") or {}
    print("  vl keys:", list(vl.keys()))
    for it in (vl.get("vi") or [])[:1]:
        print("  vi[0] keys:", list(it.keys()))
        for k, v in it.items():
            if k in ("ul", "fvkey", "url", "fn"):
                continue
            print(f"    {k} = {json.dumps(v, ensure_ascii=False)[:110]}")

    print("\n=== fl.fi 完整字段（第一个档位）===")
    fi = ((raw.get("fl") or {}).get("fi") or [])
    if fi:
        print(json.dumps(fi[0], ensure_ascii=False, indent=1)[:1200])

    print("\n=== 所有档位的 vip 相关标记 ===")
    for x in fi:
        print(f"  {x.get('name'):5s} br={x.get('br'):4} sb={x.get('sb')} "
              f"lmt={x.get('lmt')} tvmsrlmt={x.get('tvmsrlmt')} "
              f"super={x.get('super')} hdr10enh={x.get('hdr10enh')} "
              f"recommend={x.get('recommend')} resolution={x.get('resolution')}")


asyncio.run(main())