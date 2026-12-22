"""查清 2.0 协议的 ckey 到底绑定哪些参数。

已知：vid / guid 不绑定（实测）。
要测：platform、时间戳、qimei、appVer。
"""
import asyncio
import json
import sys
import time

import httpx

sys.path.insert(0, r"D:\NET\ai\media-service\replica")

from server.ckey_qimei import WORKING_ENCRYPT_VER, make_ckey  # noqa: E402

UA = ("Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Version/4.0 Chrome/120.0.6099.230 Mobile Safari/537.36")
GUID = "1e5d5104de19f19c5aece62a2bcc516c"
QIMEI = "114878e90dc70df00d2dc6f310001d51ab18"
VID = "i0032qxbi2v"


def unwrap(t):
    t = (t or "").strip()
    if t.startswith("QZOutputJson="):
        t = t.split("=", 1)[1].rstrip(";")
    try:
        return json.loads(t)
    except Exception:
        return {"_raw": t[:100]}


async def main():
    async with httpx.AsyncClient(timeout=25, follow_redirects=True) as c:
        async def probe(tag, ck_platform="10303", req_platform="10303",
                        ck_qimei=QIMEI, req_qimei=QIMEI,
                        ck_appver="9.04.80.32490", req_appver="9.04.80.32490",
                        ck_ts=None):
            ck = make_ckey(GUID, VID, ck_platform, ck_qimei) if ck_ts is None else None
            p = {
                "otype": "json", "vid": VID, "defn": "sd", "defnswitch": 1, "charge": 0,
                "platform": req_platform, "sdtfrom": "v5000", "appVer": req_appver,
                "device": 33, "guid": GUID, "qimei": req_qimei, "abuserid": req_qimei,
                "screeninfo": "1080x1920", "devicemodel": "ONEPLUS A5000",
                "osver": "9", "manufacturer": "OnePlus", "viptype": 0,
                "encryptVer": WORKING_ENCRYPT_VER, "cKey": ck or "",
            }
            r = await c.post("https://vv.video.qq.com/getvinfo", data=p,
                             headers={"User-Agent": UA})
            d = unwrap(r.text)
            vi = ((d.get("vl") or {}).get("vi") or [])
            print(f"  {tag:44s} s={d.get('s')} em={d.get('em')} exem={d.get('exem')} vi={len(vi)}")
            return d, len(vi)

        print("=== platform ===")
        await probe("ckey 10303 / 请求 10303（匹配）")
        await probe("ckey 10303 / 请求 10201（不匹配）", req_platform="10201")
        await probe("ckey 10201 / 请求 10303（不匹配）", ck_platform="10201")
        await probe("ckey 10303 / 请求 101001（不匹配）", req_platform="101001")

        print("\n=== qimei ===")
        await probe("ckey qimei 一致")
        await probe("ckey qimei 不同 / 请求另一个", req_qimei="0" * 36)
        await probe("ckey 用别的 qimei", ck_qimei="f" * 36)

        print("\n=== appVer ===")
        await probe("appVer 一致")
        await probe("请求 appVer 不同", req_appver="9.04.90.32548")

        print("\n=== 长度/结构 ===")
        base_ck = make_ckey(GUID, VID, "10303", QIMEI)
        for tag, ck in (
            ("原样 240", base_ck),
            ("截断到 200", base_ck[:200]),
            ("截断到 100", base_ck[:100]),
            ("补长到 300", base_ck + "A" * 60),
            ("全 A 240", "A" * 240),
            ("空", ""),
        ):
            p = {
                "otype": "json", "vid": VID, "defn": "sd", "defnswitch": 1, "charge": 0,
                "platform": "10303", "sdtfrom": "v5000", "appVer": "9.04.80.32490",
                "device": 33, "guid": GUID, "qimei": QIMEI, "abuserid": QIMEI,
                "screeninfo": "1080x1920", "devicemodel": "ONEPLUS A5000",
                "osver": "9", "manufacturer": "OnePlus", "viptype": 0,
                "encryptVer": WORKING_ENCRYPT_VER, "cKey": ck,
            }
            r = await c.post("https://vv.video.qq.com/getvinfo", data=p,
                             headers={"User-Agent": UA})
            d = unwrap(r.text)
            vi = ((d.get("vl") or {}).get("vi") or [])
            print(f"  {tag:44s} s={d.get('s')} em={d.get('em')} exem={d.get('exem')} vi={len(vi)}")


asyncio.run(main())
