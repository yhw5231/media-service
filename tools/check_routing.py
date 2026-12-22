import json
import urllib.request

B = "http://127.0.0.1:18710"
H = {"Content-Type": "application/json", "X-API-Key": "tvk_demo_6f1c2b9a4e7d"}


def gw(vid, defn):
    req = urllib.request.Request(B + "/api/v1/gateway/vinfo",
                                 data=json.dumps({"vid": vid, "defn": defn}).encode(),
                                 headers=H)
    return json.loads(urllib.request.urlopen(req, timeout=50).read().decode())


CASES = [
    ("l337760t1ka", "sd", "免费整片 41min"),
    ("d3377u4n3zt", "sd", "免费短视频"),
    ("i0032qxbi2v", "hd", "会员内容 庆余年EP1"),
    ("i0032qxbi2v", "fhd", "会员内容 1080P"),
]

for vid, defn, tag in CASES:
    d = gw(vid, defn)
    route = (d.get("route") or {}).get("route")
    tr = d.get("trace") or {}
    r = d.get("resolved") or {}
    print(f"[{tag:18s}] vid={vid} defn={defn:4s} route={route} content_vip={tr.get('content_vip')} code={d.get('code')} acct={tr.get('account_id')}")
    if r:
        print(f"    em={r.get('em')} free_full={r.get('free_full')} br={r.get('br')} playurl={str(r.get('playurl'))[:64]}")
    else:
        data = d.get("data") or {}
        print(f"    msg={str(d.get('msg'))[:80]} | defn={data.get('defn')} preview={data.get('preview')} playurl={str(data.get('playurl'))[:60]}")
