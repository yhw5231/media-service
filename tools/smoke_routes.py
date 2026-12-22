"""按 openapi.json 的真实路由逐条冒烟（不猜路径）。"""
from __future__ import annotations

import json
import urllib.error
import urllib.request

B = "http://127.0.0.1:18710"


def call(path, method="GET", body=None, headers=None, timeout=60):
    data = json.dumps(body).encode() if body is not None else None
    h = {"Content-Type": "application/json"} if data else {}
    h.update(headers or {})
    req = urllib.request.Request(B + path, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode()
            try:
                return r.status, json.loads(raw)
            except Exception:
                return r.status, raw[:150]
    except urllib.error.HTTPError as e:  # type: ignore[attr-defined]
        raw = e.read().decode()
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, raw[:150]
    except Exception as e:  # noqa: BLE001
        return 0, str(e)[:120]


_, spec = call("/openapi.json")
paths = spec.get("paths") or {}

_, lg = call("/admin/api/login", "POST", {"username": "admin", "password": "admin888"})
AH = {"Authorization": "Bearer " + lg["token"]}
_, keys = call("/admin/api/apikeys", headers=AH)
KEY = next((k["key"] for k in keys["items"] if k["status"] == 1), "")
KH = {"X-API-Key": KEY}

SUBST = {"account_id": "1", "key_id": "1", "pid": "1", "qr_id": "x",
         "sid": "x", "token_id": "1", "user_id": "1", "vid": "i0032qxbi2v"}

# 破坏性方法只读不写
DESTRUCTIVE = ("DELETE", "PUT", "PATCH")

BODIES = {
    "/api/v1/gateway/vinfo": {"vid": "l337760t1ka", "defn": "sd"},
    "/api/v1/gateway/route": {"vid": "i0032qxbi2v", "defn": "shd"},
    "/api/v1/gateway/batch": {"items": [{"vid": "l337760t1ka", "defn": "sd"}]},
    "/admin/api/login": {"username": "admin", "password": "admin888"},
}

ok = bad = skip = 0
fails = []
for path, methods in sorted(paths.items()):
    ms = [m.upper() for m in methods if m in ("get", "post", "put", "patch", "delete")]
    if not ms:
        continue
    m = "GET" if "GET" in ms else ms[0]
    if m in DESTRUCTIVE:
        skip += 1
        continue

    concrete = path
    for k, v in SUBST.items():
        concrete = concrete.replace("{" + k + "}", v)
    if "{" in concrete:
        skip += 1
        continue

    body = None
    if m == "POST":
        body = BODIES.get(path, {})

    hdr = AH if concrete.startswith("/admin/") else (KH if concrete.startswith("/api/v1") else {})
    st, d = call(concrete, m, body, hdr)
    if st >= 500 or st == 0:
        bad += 1
        fails.append((m, concrete, st, str(d)[:140]))
        print(f"  \u2717 {m:5s} {concrete:46s} {st} {str(d)[:110]}")
    else:
        ok += 1

print(f"\n通过 {ok} · 失败 {bad} · 跳过 {skip}（DELETE/PUT/PATCH/未替换参数）")
if fails:
    print("\n失败明细：")
    for f in fails:
        print(" ", f)
print("ROUTES PASSED" if bad == 0 else "ROUTES FAILED")
