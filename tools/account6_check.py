"""验证真实账号（id=6）的凭证是否可用：vusession 能否取流、vurefresh 能否续期。"""
import asyncio
import sqlite3
import sys

sys.path.insert(0, r"D:\NET\ai\media-service\replica")

from server import accounts, vinfo_phone  # noqa: E402

DB = r"D:\NET\ai\media-service\replica\data\replica.db"
con = sqlite3.connect(DB)
con.row_factory = sqlite3.Row
row = con.execute("SELECT * FROM accounts WHERE id=6").fetchone()
if not row:
    print("id=6 不存在")
    raise SystemExit(1)

acc = dict(row)
print("=== 账号 id=6 ===")
for k in ("source", "uin", "vuserid", "nick", "login_type", "vip_type", "is_vip",
          "expire_at", "guid", "platform", "sdtfrom"):
    print(f"  {k:12s} = {str(acc.get(k))[:60]}")
print(f"  vsession len = {len(str(acc.get('access_token') or ''))}")
print(f"  vurefresh len= {len(str(acc.get('refresh_token') or ''))}")

GUID = str(acc.get("guid") or "1e5d5104de19f19c5aece62a2bcc516c")
QIMEI = "114878e90dc70df00d2dc6f310001d51ab18"


async def main():
    print("\n=== 1) 用这个账号取流（验证 vusession 有效）===")
    r = await vinfo_phone.getvinfo_phone(
        "i0032qxbi2v", "shd", account=acc, platform="10303", sdtfrom="v5000",
        encrypt_ver="2.0", guid=GUID, extra={"qimei": QIMEI, "abuserid": QIMEI})
    items = r.get("items") or []
    print(f"  s={r.get('s')} em={r.get('em')} exem={r.get('exem')} vi={len(items)}")
    if items:
        it = items[0]
        print(f"  br={it.get('br')} preview={r.get('preview')} td={r.get('td')}")
        print(f"  playurl={str(it.get('playurl'))[:70]}")

    print("\n=== 2) 用 vurefresh 续期（验证能否保活）===")
    try:
        cur, state = accounts.ensure_token(acc)
        print(f"  ensure_token -> state={state}")
        if cur:
            print(f"  vsession len={len(str(cur.get('access_token') or ''))} "
                  f"vurefresh len={len(str(cur.get('refresh_token') or ''))}")
    except Exception as exc:  # noqa: BLE001
        print(f"  ERR {type(exc).__name__}: {str(exc)[:160]}")


asyncio.run(main())