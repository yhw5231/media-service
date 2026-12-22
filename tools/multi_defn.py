"""确认 getvinfo 是否支持一次返回多档清晰度。

对比：
  A) defnswitch=1 + defn=shd        当前用法
  B) defnswitch=0                   关闭清晰度切换
  C) 不带 defn                      让服务端给默认
  D) fl/fv 参数（多档列表开关）
  E) web getinfo 对照（vids= 复数，看它返回几档）
"""
import asyncio
import json
import sys

import httpx

sys.path.insert(0, r"D:\NET\ai\media-service\replica")

from server.ckey_qimei import WORKING_ENCRYPT_VER, make_ckey  # noqa: E402

UA = ("Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Version/4.0 Chrome/120.0.6099.230 Mobile Safari/537.36")
UA_WEB = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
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


def base_params(defn, vid=VID):
    return {
        "otype": "json", "vid": vid, "defn": defn, "charge": 0,
        "platform": "10303", "sdtfrom": "v5000", "appVer": "9.04.80.32490",
        "device": 33, "guid": GUID, "qimei": QIMEI, "abuserid": QIMEI,
        "screeninfo": "1080x1920", "devicemodel": "ONEPLUS A5000",
        "osver": "9", "manufacturer": "OnePlus", "viptype": 0,
        "encryptVer": WORKING_ENCRYPT_VER, "cKey": make_ckey(GUID, vid, "10303", QIMEI),
    }


async def main():
    variants = [
        ("A defnswitch=1 defn=shd", {**base_params("shd"), "defnswitch": 1}),
        ("B defnswitch=0 defn=shd", {**base_params("shd"), "defnswitch": 0}),
        ("C 无 defnswitch", base_params("shd")),
        ("D +fl=1 fv=1", {**base_params("shd"), "defnswitch": 1, "fl": 1, "fv": 1}),
        ("E +fhd 请求", {**base_params("fhd"), "defnswitch": 1}),
        ("F +uhd 请求", {**base_params("uhd"), "defnswitch": 1}),
    ]
    async with httpx.AsyncClient(timeout=25, follow_redirects=True) as c:
        for name, p in variants:
            r = await c.post("https://vv.video.qq.com/getvinfo", data=p,
                             headers={"User-Agent": UA})
            d = unwrap(r.text)
            vi = ((d.get("vl") or {}).get("vi") or [])
            defns = [(x.get("defn"), x.get("br")) for x in vi]
            fl = (d.get("fl") or {}).get("fi") or []
            print(f"{name:26s} s={d.get('s')} em={d.get('em')} vi={len(vi)} {defns}")
            if fl:
                print(f"      fl.fi 档位: {[(x.get('name'), x.get('br')) for x in fl]}")
            # 看 vi[0] 是否含多档信息
            if vi:
                keys = [k for k in vi[0] if k in ("ul", "fu", "fv", "fg", "fl", "ft", "multi")]
                if keys:
                    print(f"      vi[0] 多档字段: {keys}")

        # web 对照
        p = {"otype": "json", "vids": VID, "defn": "shd", "platform": "101001", "sdtfrom": "v1010"}
        r = await c.get("https://vv.video.qq.com/getinfo", params=p,
                        headers={"User-Agent": UA_WEB, "Referer": "https://v.qq.com/"})
        d = unwrap(r.text)
        vi = ((d.get("vl") or {}).get("vi") or [])
        print(f"{'web getinfo':26s} s={d.get('s')} em={d.get('em')} vi={len(vi)} "
              f"{[(x.get('defn'), x.get('br')) for x in vi]}")
        fl = (d.get("fl") or {}).get("fi") or []
        print(f"      web fl.fi: {[(x.get('name'), x.get('br')) for x in fl][:8]}")


asyncio.run(main())
