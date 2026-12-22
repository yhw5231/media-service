"""完全复现网关的调用参数，看 fhd 到底在什么条件下出现。"""
import asyncio
import json
import sqlite3
import sys

sys.path.insert(0, r"D:\NET\ai\media-service\replica")

from server import gateway, vinfo_phone  # noqa: E402

DB = r"D:\NET\ai\media-service\replica\data\replica.db"
con = sqlite3.connect(DB)
con.row_factory = sqlite3.Row
row = dict(con.execute("SELECT * FROM accounts WHERE id=11").fetchone())

# 网关内部就是这么构造的
acc = {"guid": row.get("guid") or "", "qimei": row.get("qimei") or "",
       "vusession": row.get("access_token") or "", "vuserid": row.get("vuserid") or ""}
VID = "i0032qxbi2v"


def show(tag, r):
    items = r.get("items") or []
    dl = [(x.get("defn"), x.get("br"), x.get("sb"), x.get("lmt"))
          for x in (r.get("defn_list") or [])]
    br = items[0].get("br") if items else None
    has_fhd = any(d[0] == "fhd" for d in dl)
    print(f"  {tag:44s} s={r.get('s')} em={r.get('em')} br={br} "
          f"fhd={'✅' if has_fhd else '❌'}")
    print(f"      {dl}")


async def main():
    print("=== 1) 完全按网关参数（无 extra）===")
    r = await vinfo_phone.getvinfo_phone(
        VID, "shd", account=acc, platform=gateway.PHONE_PLATFORM,
        sdtfrom=gateway.PHONE_SDTFROM)
    show("shd，无 extra", r)

    print("\n=== 2) 只有 qimei ===")
    r = await vinfo_phone.getvinfo_phone(
        VID, "shd", account=acc, platform=gateway.PHONE_PLATFORM,
        sdtfrom=gateway.PHONE_SDTFROM, extra={"qimei": acc["qimei"]})
    show("shd，extra=qimei", r)

    print("\n=== 3) 加 abuserid ===")
    r = await vinfo_phone.getvinfo_phone(
        VID, "shd", account=acc, platform=gateway.PHONE_PLATFORM,
        sdtfrom=gateway.PHONE_SDTFROM,
        extra={"qimei": acc["qimei"], "abuserid": "114878e90dc70df00d2dc6f310001d51ab18"})
    show("shd，extra=qimei+abuserid", r)

    print("\n=== 4) 无 extra，但用 fhd / uhd ===")
    for d in ("sd", "hd", "shd", "fhd", "uhd"):
        r = await vinfo_phone.getvinfo_phone(
            VID, d, account=acc, platform=gateway.PHONE_PLATFORM,
            sdtfrom=gateway.PHONE_SDTFROM)
        show(f"defn={d}", r)

    print("\n=== 5) 直接调网关内部函数看原始 json ===")
    st, body, ms = await gateway._live_getinfo(row, VID, "shd")
    raw = json.loads(body)
    fl = (raw.get("fl") or {})
    print(f"  http={st} {ms}ms  s={raw.get('s')} em={raw.get('em')}")
    print("  fl:", json.dumps(fl, ensure_ascii=False)[:600])


asyncio.run(main())