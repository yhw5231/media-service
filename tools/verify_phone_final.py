"""独立验证：手机端 getvinfo + encryptVer=2.0 + ckey_qimei.make_ckey() 是否真出流。"""
import json
import sys
import time

import httpx

sys.path.insert(0, r"D:\NET\ai\media-service\replica")

from server.ckey_qimei import WORKING_ENCRYPT_VER, make_ckey  # noqa: E402

UA = ("Mozilla/5.0 (Linux; Android 14; Pixel 8 Build/UQ1A.240205.004) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Version/4.0 Chrome/120.0.6099.230 Mobile Safari/537.36")
GUID = "1e5d5104de19f19c5aece62a2bcc516c"
QIMEI = "114878e90dc70df00d2dc6f310001d51ab18"

print("WORKING_ENCRYPT_VER =", WORKING_ENCRYPT_VER)


def unwrap(t):
    t = (t or "").strip()
    if t.startswith("QZOutputJson="):
        t = t.split("=", 1)[1].rstrip(";")
    try:
        return json.loads(t)
    except Exception:
        return {"_raw": t[:160]}


def run(vid, platform="10303", enc=None):
    enc = enc or WORKING_ENCRYPT_VER
    ck = make_ckey(GUID, vid, platform, QIMEI)
    p = {
        "otype": "json", "vid": vid, "defn": "sd", "defnswitch": 1, "charge": 0,
        "platform": platform, "sdtfrom": "v5000", "appVer": "9.04.80.32490",
        "device": 33, "guid": GUID, "qimei": QIMEI, "abuserid": QIMEI,
        "screeninfo": "1080x1920", "devicemodel": "ONEPLUS A5000",
        "osver": "9", "manufacturer": "OnePlus", "viptype": 0,
        "encryptVer": enc, "cKey": ck,
    }
    with httpx.Client(timeout=25, follow_redirects=True) as c:
        r = c.post("https://vv.video.qq.com/getvinfo", data=p,
                   headers={"User-Agent": UA, "Accept-Encoding": "gzip"})
    return ck, unwrap(r.text)


for vid in ("i0032qxbi2v", "l337760t1ka", "o00469d6jyd"):
    ck, d = run(vid)
    vi = ((d.get("vl") or {}).get("vi") or [])
    print(f"\n=== {vid} ===")
    print(f"  ckey len={len(ck)} prefix={ck[:4]!r}")
    print(f"  s={d.get('s')} em={d.get('em')} vi={len(vi)} code={d.get('code')}")
    if vi:
        it = vi[0]
        url = str(it.get("url") or "")
        fn = str(it.get("fn") or "")
        fvkey = str(it.get("fvkey") or "")
        print(f"  fn={fn}")
        print(f"  fvkey={fvkey} br={it.get('br')} td={it.get('td')}")
        print(f"  url={url[:80]}")
        play = (url + fn + "?vkey=" + fvkey) if url and fn else url
        try:
            h = httpx.head(play, timeout=20, follow_redirects=True,
                           headers={"User-Agent": "Mozilla/5.0"})
            print(f"  HEAD {h.status_code} {h.headers.get('Content-Type')} {h.headers.get('Content-Length')}")
        except Exception as exc:
            print("  HEAD err:", str(exc)[:80])
    else:
        print(f"  msg={str(d.get('msg'))[:60]}")
