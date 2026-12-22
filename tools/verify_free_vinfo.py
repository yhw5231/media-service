"""用真实 vid 验证 getvinfo（匿名 / 带 native ckey），并给出最终可播地址。"""
import json
import re
import sys

sys.path.insert(0, r"D:\NET\ai\media-service\replica")

import urllib.parse
import urllib.request

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

VIDS = ["s3377l1a54g", "d3377u4n3zt"]


def getvinfo(vid, defn="sd", ckey="", guid="0123456789abcdef0123456789abcdef"):
    params = {
        "otype": "json", "vid": vid, "defn": defn, "defnswitch": 1, "charge": 0,
        "platform": "10201", "sdtfrom": "v1010", "appVer": "9.04.80.32490",
        "device": 33, "encryptVer": "5.1", "guid": guid, "retry": 0,
        "ipstack": 0, "spport": 1, "spgzip": 1,
    }
    if ckey:
        params["cKey"] = ckey
    url = "https://vv.video.qq.com/getvinfo?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=25) as r:
        raw = r.read().decode("utf-8", "replace")
    t = raw.strip()
    m = re.match(r"^QZOutputJson=(.*);?$", t, re.S)
    if m:
        t = m.group(1)
    try:
        return json.loads(t)
    except Exception:
        return {"_raw": raw[:400]}


def show(tag, d):
    vi = ((d.get("vl") or {}).get("vi") or [])
    print(f"[{tag}] s={d.get('s')} em={d.get('em')} msg={str(d.get('msg'))[:50]} vi={len(vi)}")
    if vi:
        x = vi[0]
        print(f"        fn={x.get('fn')} br={x.get('br')} defn={x.get('defn')} cname={x.get('cname')}")
        print(f"        url={str(x.get('url'))[:100]}")
        print(f"        fvkey={str(x.get('fvkey'))[:28]}…")
        print(f"        defnlist={[y.get('defn') for y in vi]}")
    return vi


print("== 1) 匿名（不带 ckey），sd ==")
base = None
for vid in VIDS:
    d = getvinfo(vid, "sd")
    vi = show(vid, d)
    if vi and base is None:
        base = vid
        best = d

if not base:
    print("\n匿名 sd 都失败，尝试带 native ckey")
else:
    print(f"\n== 2) 同一 vid 请求高清 shd（匿名 vs native ckey）==")
    for tag, use_ck in (("匿名", False), ("native ckey", True)):
        ck = ""
        if use_ck:
            from server import ckey_native

            ck = ckey_native.make_ckey_phone("0123456789abcdef0123456789abcdef", base, "10201")
            print(f"   ckey={ck[:40]}… (len {len(ck)})")
        d = getvinfo(base, "shd", ck)
        show(f"{base}/{tag}", d)

    print("\n== 3) 拼出最终播放地址 ==")
    vi = ((best.get("vl") or {}).get("vi") or [])
    if vi:
        x = vi[0]
        url = str(x.get("url") or "")
        fv = str(x.get("fvkey") or "")
        play = f"{url}?vkey={fv}&br={x.get('br')}&fmt={x.get('defn')}&sdtfrom=v1010" if fv else url
        print("  playurl:", play[:200])
        open(r"D:\NET\ai\media-service\tools\_free_vid.json", "w", encoding="utf-8").write(
            json.dumps({"vid": base, "playurl": play, "vi": vi}, ensure_ascii=False, indent=2))
        print("  已保存 tools/_free_vid.json")
