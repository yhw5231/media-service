"""手动验证 Account/Refresh 能续期，并**把新 vsession 落库**。

⚠️ Account/Refresh 会**轮换 vsession**（旧票立刻作废）。只"验证成功"却不落库，
等于把账号池里的那张票作废掉 —— docs/25 之后就是这么把 id=11 弄成续期失败的。
所以本脚本默认会把新票写回 `accounts`，只有在明确加 `--dry-run` 时才不写。

用法：
    python tools\\verify_refresh_manual.py             # 验证 + 落库
    python tools\\verify_refresh_manual.py --dry-run   # 只验证（会作废旧票，慎用）
"""
import asyncio
import json
import sqlite3
import sys
import time

sys.path.insert(0, r"D:\NET\ai\media-service\replica")

import httpx  # noqa: E402

from server import applogin  # noqa: E402

DB = r"D:\NET\ai\media-service\replica\data\replica.db"
ACCOUNT_ID = 11
DRY_RUN = "--dry-run" in sys.argv

con = sqlite3.connect(DB, timeout=15)
con.row_factory = sqlite3.Row
acc = dict(con.execute("SELECT * FROM accounts WHERE id=?", (ACCOUNT_ID,)).fetchone())
OLD_SESS = str(acc.get("access_token") or "")
OLD_REF = str(acc.get("refresh_token") or "")
vuid = int(acc.get("vuserid") or 0)


def read_varint(b, i):
    shift = val = 0
    while True:
        x = b[i]
        i += 1
        val |= (x & 0x7F) << shift
        if not x & 0x80:
            return val, i
        shift += 7


def parse(b: bytes) -> dict:
    out, i = {}, 0
    while i < len(b):
        key, i = read_varint(b, i)
        fno, wt = key >> 3, key & 7
        if wt == 0:
            v, i = read_varint(b, i)
            out[fno] = v
        elif wt == 2:
            ln, i = read_varint(b, i)
            out[fno] = b[i:i + ln]
            i += ln
        elif wt == 5:
            out[fno] = b[i:i + 4]
            i += 4
        elif wt == 1:
            out[fno] = b[i:i + 8]
            i += 8
        else:
            break
    return out


async def main():
    head = applogin.build_request_head(platform=4, func="Refresh")
    body = applogin.pb_encode({
        "vuid": (1, "int64"), "vusession": (2, "string"),
        "vurefresh": (3, "string"), "sign_info": (5, "bytes"),
    }, {"vuid": vuid, "vusession": OLD_SESS, "vurefresh": OLD_REF})
    headers = dict(applogin.REQUIRED_HEADERS)
    headers["Content-Type"] = applogin.CONTENT_TYPE_PB
    headers["trpc-trans-info"] = applogin.head_trans_info(head)
    async with httpx.AsyncClient(timeout=20, verify=False, follow_redirects=True) as c:
        r = await c.post(
            f"https://{applogin.HOST_TRANSPARENT}/trpc.anywhere_door.account.Account/Refresh",
            headers=headers, content=body)

    print(f"HTTP {r.status_code}  len={len(r.content)}")
    d = parse(r.content)
    print("\n=== 解析结果 ===")
    for fno in sorted(d):
        v = d[fno]
        if isinstance(v, bytes):
            s = v.decode("utf-8", "replace")
            print(f"  字段{fno} (string, {len(v)}B): {s[:70]}…")
        else:
            print(f"  字段{fno} (varint): {v}")

    new_sess = (d.get(2) or b"").decode("utf-8", "replace")
    new_ref = (d.get(4) or b"").decode("utf-8", "replace")
    print("\n=== 判定 ===")
    print(f"  vuid 一致        : {d.get(1) == vuid}  ({d.get(1)} vs {vuid})")
    print(f"  签发了新 vsession : {bool(new_sess) and new_sess != OLD_SESS}")
    print(f"  签发了新 vurefresh: {bool(new_ref) and new_ref != OLD_REF}")
    if new_sess:
        print(f"    新 vsession: {new_sess[:50]}…")
    if new_ref:
        print(f"    新 vurefresh: {new_ref[:50]}…")
    print(f"  过期时间戳        : {d.get(3)}")

    if new_sess:
        print("\n*** 永久免扫成立：Account/Refresh 能续期 ***")

    if new_sess and not DRY_RUN:
        now = int(time.time())
        expire = d.get(3) if isinstance(d.get(3), int) and d.get(3) > 10 ** 9 else now + 7200
        con.execute(
            "UPDATE accounts SET access_token=?, vusession=?, refresh_token=?, vurefresh=?,"
            " expire_at=?, refresh_expire_at=?, last_refresh_at=?, last_error='' WHERE id=?",
            (new_sess, new_sess, new_ref or OLD_REF, new_ref or OLD_REF,
             expire, now + 86400 * 30, now, ACCOUNT_ID))
        con.commit()
        print("  新票已写回 accounts（id=%s），账号不会因轮换而失效" % ACCOUNT_ID)
    elif new_sess:
        print("  ⚠️ --dry-run：新票**没有**落库，库里的旧票已被上游作废，账号需要重新扫码！")

    json.dump({"reply": d.get(1), "vusession_len": len(new_sess),
               "vusession_prefix": new_sess[:8], "expire": d.get(3),
               "vurefresh_len": len(new_ref), "vurefresh_same": new_ref == OLD_REF,
               "stored": bool(new_sess and not DRY_RUN)},
              open(r"D:\NET\ai\media-service\tools\_refresh_result.json", "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)
    print("  结果已记录到 tools/_refresh_result.json（只记长度/前缀，不落明文票据）")


asyncio.run(main())