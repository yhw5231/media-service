"""验证修复后：用整行 DB 记录（只有 access_token 键）也能拿到 fhd。"""
import asyncio
import sqlite3
import sys

sys.path.insert(0, r"D:\NET\ai\media-service\replica")

from server import vinfo_phone  # noqa: E402

con = sqlite3.connect(r"D:\NET\ai\media-service\replica\data\replica.db")
con.row_factory = sqlite3.Row
row = dict(con.execute("SELECT * FROM accounts WHERE id=11").fetchone())


async def main():
    print("=== 用整行 DB 记录（修 _cookie_for 之前这条路是坏的）===")
    for defn in ("shd", "fhd", "uhd"):
        r = await vinfo_phone.getvinfo_phone(
            "i0032qxbi2v", defn, account=row, platform="10303", sdtfrom="v5000",
            encrypt_ver="2.0")
        items = r.get("items") or []
        dl = [(x.get("defn"), x.get("br"), x.get("sb"))
              for x in (r.get("defn_list") or [])]
        br = items[0].get("br") if items else None
        print(f"  defn={defn:4s} s={r.get('s')} em={r.get('em')} br={br} {dl}")

    print("\n=== 只看 cookie 拼装 ===")
    c = vinfo_phone._cookie_for(row) or ""
    tok = str(row.get("access_token") or "")
    print("  ", c.replace(tok, "<TOKEN>")[:140])
    print("  包含 vqq_vusession:", "vqq_vusession=" in c)
    print("  包含 vqq_vuserid  :", "vqq_vuserid=" in c)
    print("  误用 access_token=:", "access_token=" in c)


asyncio.run(main())