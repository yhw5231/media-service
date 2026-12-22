"""用新拿到的完整账号验证：Account/Refresh 能否续期（决定是否永久免扫）。"""
import asyncio
import json
import sqlite3
import sys

sys.path.insert(0, r"D:\NET\ai\media-service\replica")

import httpx  # noqa: E402

from server import applogin, vinfo_phone  # noqa: E402

DB = r"D:\NET\ai\media-service\replica\data\replica.db"
con = sqlite3.connect(DB)
con.row_factory = sqlite3.Row
row = con.execute("SELECT * FROM accounts WHERE id=11").fetchone()
if not row:
    row = con.execute("SELECT * FROM accounts ORDER BY id DESC LIMIT 1").fetchone()
acc = dict(row)
vuid = str(acc.get("vuserid") or "")
vsess = str(acc.get("access_token") or "")
vref = str(acc.get("refresh_token") or "")

print(f"账号 id={acc['id']}  vuid={vuid}")
print(f"  vsession  len={len(vsess)}")
print(f"  vurefresh len={len(vref)}\n")


async def refresh(platform: int):
    head = applogin.build_request_head(platform=platform, func="Refresh")
    body = applogin.pb_encode({
        "vuid": (1, "int64"), "vusession": (2, "string"),
        "vurefresh": (3, "string"), "sign_info": (5, "bytes"),
    }, {"vuid": int(vuid or 0), "vusession": vsess,
        "vurefresh": vref})
    headers = dict(applogin.REQUIRED_HEADERS)
    headers["Content-Type"] = applogin.CONTENT_TYPE_PB
    headers["trpc-trans-info"] = applogin.head_trans_info(head)
    url = f"https://{applogin.HOST_TRANSPARENT}/trpc.anywhere_door.account.Account/Refresh"
    async with httpx.AsyncClient(timeout=20, verify=False, follow_redirects=True) as c:
        r = await c.post(url, headers=headers, content=body)
    trpc = {k: v for k, v in r.headers.items() if k.lower().startswith("trpc")}
    return r, trpc


async def main():
    print("=== Account/Refresh ===")
    for plat in (4, 2):
        r, trpc = await refresh(plat)
        ret = trpc.get("trpc-func-ret", "-")
        msg = str(trpc.get("trpc-error-msg", ""))[:60]
        print(f"  platform={plat}  http={r.status_code} ret={ret:<10s} {msg}")
        if r.content:
            print(f"    len={len(r.content)}")
            try:
                d = applogin.pb_decode(r.content, {
                    "vuid": (1, "int64"), "vusession": (2, "string"),
                    "vusession_expire_timestamp": (3, "int64"),
                    "vurefresh": (4, "string")})
                print("    decoded:", json.dumps(d, ensure_ascii=False)[:260])
                if d.get("vusession"):
                    print("    *** 续期成功，新 vsession 已签发 ***")
            except Exception as exc:  # noqa: BLE001
                print("    hex:", r.content[:48].hex(), "|", str(exc)[:60])

    print("\n=== 取流验证（用这个账号）===")
    QIMEI = "114878e90dc70df00d2dc6f310001d51ab18"
    res = await vinfo_phone.getvinfo_phone(
        "i0032qxbi2v", "shd", account=acc, platform="10303", sdtfrom="v5000",
        encrypt_ver="2.0", guid=str(acc.get("guid") or ""),
        extra={"qimei": QIMEI, "abuserid": QIMEI})
    items = res.get("items") or []
    print(f"  s={res.get('s')} em={res.get('em')} exem={res.get('exem')} vi={len(items)}")
    if items:
        print(f"  br={items[0].get('br')} playurl={str(items[0].get('playurl'))[:60]}")


asyncio.run(main())