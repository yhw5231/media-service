"""交叉验证：手机端参数 vs 端点（getvinfo / getinfo），定位 em=85 的确切原因。"""
import json
import sys
import time

import httpx

sys.path.insert(0, r"D:\NET\ai\media-service\replica")
from server.ckey_native import make_ckey_phone  # noqa: E402

UA_PHONE = ("Mozilla/5.0 (Linux; Android 14; Pixel 8 Build/UQ1A.240205.004) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Version/4.0 Chrome/120.0.6099.230 Mobile Safari/537.36")
UA_WEB = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
GUID = "0123456789abcdef0123456789abcdef"
TS = str(int(time.time()))

VIDS = [
    ("i0032qxbi2v", "庆余年EP1 长视频"),
    ("l337760t1ka", "整片免费 41min"),
    ("d3377u4n3zt", "短视频"),
    ("mzc00200803dr6b", "另一长视频"),
]


def unwrap(t: str) -> dict:
    t = (t or "").strip()
    if t.startswith("QZOutputJson="):
        t = t.split("=", 1)[1].rstrip(";")
    try:
        return json.loads(t)
    except Exception:
        return {"_raw": t[:150]}


def summarize(d):
    vi = ((d.get("vl") or {}).get("vi") or [])
    return f"s={d.get('s')} em={d.get('em')} vi={len(vi)}" + (
        f" br={vi[0].get('br')}" if vi else f" msg={str(d.get('msg'))[:22]}")


def main():
    with httpx.Client(timeout=25, follow_redirects=True) as c:
        for vid, tag in VIDS:
            ck = make_ckey_phone(GUID, vid, "10201")
            print(f"\n=== {vid}  {tag} ===")

            # 1) getvinfo + 手机参数 + cKey
            p1 = {"otype": "json", "vid": vid, "defn": "sd", "defnswitch": 1, "charge": 0,
                  "platform": "10201", "sdtfrom": "v1010", "appVer": "9.04.80.32490",
                  "device": 33, "encryptVer": "5.1", "guid": GUID, "cKey": ck,
                  "screeninfo": "1080*2340"}
            d = unwrap(c.get("https://vv.video.qq.com/getvinfo", params=p1,
                             headers={"User-Agent": UA_PHONE}).text)
            print(f"  1) getvinfo  vid=   platform=10201 +cKey   {summarize(d)}")

            # 2) getinfo + 手机参数（端点换成 getinfo，参数基本照搬）
            p2 = {"otype": "json", "vids": vid, "vid": vid, "defn": "sd", "defnswitch": 1,
                  "charge": 0, "platform": "10201", "sdtfrom": "v1010",
                  "appVer": "9.04.80.32490", "device": 33, "encryptVer": "5.1",
                  "guid": GUID, "cKey": ck, "screeninfo": "1080*2340"}
            d = unwrap(c.get("https://vv.video.qq.com/getinfo", params=p2,
                             headers={"User-Agent": UA_PHONE}).text)
            print(f"  2) getinfo   vids=  platform=10201 +cKey   {summarize(d)}")

            # 3) getinfo + vids + platform=101001（已知可用基线）
            p3 = {"otype": "json", "vids": vid, "defn": "sd", "platform": "101001", "sdtfrom": "v1010"}
            d = unwrap(c.get("https://vv.video.qq.com/getinfo", params=p3,
                             headers={"User-Agent": UA_WEB, "Referer": "https://v.qq.com/"}).text)
            print(f"  3) getinfo   vids=  platform=101001      {summarize(d)}")

            # 4) getvinfo + vid + platform=101001（单数 vid + web platform）
            p4 = {"otype": "json", "vid": vid, "defn": "sd", "platform": "101001", "sdtfrom": "v1010"}
            d = unwrap(c.get("https://vv.video.qq.com/getvinfo", params=p4,
                             headers={"User-Agent": UA_WEB, "Referer": "https://v.qq.com/"}).text)
            print(f"  4) getvinfo  vid=   platform=101001      {summarize(d)}")


main()
