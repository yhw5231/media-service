"""全参数矩阵：补齐官方参数后，看档位/码率是否变化。

官方来源（_off15/.../vinfo/d/j.smali）：
    charge        = TVKPlayerVideoInfo.isNeedCharge() ? "1" : "0"     ← 我们写死 0
    qimei         = TVKCommParams.getQimei36()                        ← 我们空
    devicemodel   = al.d()                                            ← 我们空
    osver         = al.i()                                            ← 我们空
    manufacturer  = al.e()                                            ← 我们空
    screeninfo    = al.c(ctx) + "*" + al.d(ctx)   (宽*高)              ← 我们写死 1080*1920
    abuserid      = TVKCommParams.getAbUserId()                       ← 我们空
    dsextinfo     = TPDataTransportMgr.getGlobalAccessibleNativeInfo(0xb) ← 我们没带
"""
import asyncio
import sqlite3
import sys

sys.path.insert(0, r"D:\NET\ai\media-service\replica")

from server import vinfo_phone  # noqa: E402

con = sqlite3.connect(r"D:\NET\ai\media-service\replica\data\replica.db")
con.row_factory = sqlite3.Row
row = dict(con.execute("SELECT * FROM accounts WHERE id=11").fetchone())

GUID = str(row.get("guid") or "")
QIMEI = "114878e90dc70df00d2dc6f310001d51ab18"   # 36 hex（QIMEI36 形态）
DEVMODEL = "ONEPLUS A5000"
OSVER = "9"
MANUF = "OnePlus"
SCREEN = "1080*1920"
VID = "i0032qxbi2v"

DEV_FULL = {
    "qimei": QIMEI, "abuserid": QIMEI,
    "devicemodel": DEVMODEL, "osver": OSVER, "manufacturer": MANUF,
    "screeninfo": SCREEN,
    "dsextinfo": "1_0|0|-|0|0|0|0|0|0|0|0",
}


async def run(tag, defn, extra):
    r = await vinfo_phone.getvinfo_phone(
        VID, defn, account=row, platform="10303", sdtfrom="v5000",
        encrypt_ver="2.0", guid=GUID, extra=extra)
    items = r.get("items") or []
    dl = [(x.get("defn"), x.get("br"), x.get("sb"))
          for x in (r.get("defn_list") or [])]
    br = items[0].get("br") if items else None
    fs = items[0].get("fs") if items else None
    print(f"  {tag:40s} s={r.get('s')} em={r.get('em')} br={br} fs={fs}")
    print(f"      {dl}")
    return br, dl


async def main():
    print("=== 1) defn=fhd：逐项加参数，看码率/档位是否变化 ===")
    await run("基线（不带）", "fhd", None)
    await run("charge=1", "fhd", {"charge": "1"})
    await run("qimei=36hex", "fhd", {"qimei": QIMEI})
    await run("devicemodel/osver/manufacturer", "fhd",
              {"devicemodel": DEVMODEL, "osver": OSVER, "manufacturer": MANUF})
    await run("screeninfo=1080*1920", "fhd", {"screeninfo": SCREEN})
    await run("abuserid=qimei", "fhd", {"abuserid": QIMEI})
    await run("dsextinfo", "fhd", {"dsextinfo": DEV_FULL["dsextinfo"]})
    await run("全部（官方全套）", "fhd", DEV_FULL)
    await run("全部 + charge=1", "fhd", {**DEV_FULL, "charge": "1"})

    print("\n=== 2) defn=uhd（看 SVIP 档位是否会冒出来）===")
    await run("基线", "uhd", None)
    await run("全部 + charge=1", "uhd", {**DEV_FULL, "charge": "1"})

    print("\n=== 3) 试非标准 defn 名（可能有更高档）===")
    for d in ("hdr", "2k", "4k", "msd", "bd"):
        await run(f"defn={d}", d, {**DEV_FULL, "charge": "1"})


asyncio.run(main())