import json
import urllib.request

B = "http://127.0.0.1:18710"
H = {"Content-Type": "application/json", "X-API-Key": "tvk_demo_6f1c2b9a4e7d"}


def gw(vid, defn):
    req = urllib.request.Request(
        B + "/api/v1/gateway/vinfo",
        data=json.dumps({"vid": vid, "defn": defn}).encode(), headers=H)
    return json.loads(urllib.request.urlopen(req, timeout=60).read().decode())


for vid, tag in (("l337760t1ka", "免费整片"), ("i0032qxbi2v", "会员内容")):
    d = gw(vid, "fhd")
    tr = d.get("trace") or {}
    r = d.get("resolved") or {}
    dat = d.get("data") or {}
    route = (d.get("route") or {}).get("route")
    print(f"[{tag}] route={route} upstream_api={tr.get('upstream_api')} code={d.get('code')}")
    if r:
        print(f"    resolved em={r.get('em')} free_full={r.get('free_full')} playurl={str(r.get('playurl'))[:60]}")
    print(f"    data defn={dat.get('defn')} preview={dat.get('preview')} playurl={str(dat.get('playurl'))[:56]}")
