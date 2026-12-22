import json
import os
import sys

DB = r"D:\NET\ai\media-service\replica\server\data\_rt.db"
for s in ("", "-wal", "-shm"):
    p = DB + s
    if os.path.exists(p):
        os.remove(p)
os.environ["TVK_DB"] = DB
sys.path.insert(0, r"D:\NET\ai\media-service\replica")

from fastapi.testclient import TestClient  # noqa: E402

from server.main import app  # noqa: E402

c = TestClient(app)
K = "tvk_demo_6f1c2b9a4e7d"

cases = [
    ("r4102i95xzo", "hd", "免费内容 + 免费清晰度"),
    ("r4102i95xzo", "shd", "免费内容 + VIP 清晰度"),
    ("mzc00200x9k2q7f", "hd", "VIP 内容 + 免费清晰度"),
    ("mzc00200x9k2q7f", "uhd", "VIP 内容 + SVIP 清晰度"),
]
for vid, defn, label in cases:
    r = c.post("/api/v1/gateway/vinfo", json={"vid": vid, "defn": defn},
               headers={"X-API-Key": K}).json()
    print(f"{label:24s} -> {r['route']['route']:6s} | {r['route']['reason']} | code={r['code']} acc={r['trace'].get('account_id')}")

r = c.post("/api/v1/gateway/route", json={"vid": "r4102i95xzo", "defn": "hd"},
           headers={"X-API-Key": K}).json()
print("\nroute api next:", r["next"])
r = c.post("/api/v1/gateway/vinfo", json={"vid": "r4102i95xzo", "defn": "hd", "force": True},
           headers={"X-API-Key": K}).json()
print("force proxy  :", r["route"]["route"], r["code"], (r.get("data") or {}).get("defn"))
r = c.post("/api/v1/gateway/vinfo", json={"vid": "mzc00200x9k2q7f", "defn": "uhd"},
           headers={"X-API-Key": K}).json()
acc = (r.get("data") or {}).get("account") or {}
print("uhd 代取账号 :", acc.get("nick"), acc.get("vip_label"), "defn=", (r.get("data") or {}).get("defn"))
for s in ("", "-wal", "-shm"):
    p = DB + s
    if os.path.exists(p):
        os.remove(p)
