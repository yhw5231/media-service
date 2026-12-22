"""验证 served_defn：请求 uhd 时客户端能看出实际只给了 shd。"""
import json
import urllib.request

B = "http://127.0.0.1:18710"
KEY = "tvk_232e711e718ca19a71c5468083eea4a8"


def gw(vid, defn):
    req = urllib.request.Request(
        B + "/api/v1/gateway/vinfo",
        data=json.dumps({"vid": vid, "defn": defn}).encode(),
        headers={"Content-Type": "application/json", "X-API-Key": KEY})
    return json.loads(urllib.request.urlopen(req, timeout=90).read().decode())


for vid, defn in (("i0032qxbi2v", "uhd"), ("i0032qxbi2v", "fhd"),
                  ("o00469d6jyd", "fhd"), ("l337760t1ka", "shd")):
    d = gw(vid, defn)
    dat = d.get("data") or {}
    print(f"{vid:14s} 请求={defn:4s} → served={dat.get('served_defn')} "
          f"served_br={dat.get('served_br')} defn={dat.get('defn')} "
          f"label={dat.get('defn_label')}")
    dl = [(x.get("defn"), x.get("br"), x.get("sb"), x.get("lmt"))
          for x in (dat.get("defn_list") or [])]
    print(f"    fl={dl}")
    print(f"    playurl={str(dat.get('playurl'))[:60]}")
    print(f"    preview={dat.get('preview')} duration={dat.get('duration')}")
    print()