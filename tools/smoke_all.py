"""全接口冒烟测试：确认后台没有 500 / 崩溃的流程。"""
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
                return r.status, raw[:200]
    except urllib.error.HTTPError as e:  # type: ignore[attr-defined]
        raw = e.read().decode()
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, raw[:200]
    except Exception as e:  # noqa: BLE001
        return 0, str(e)[:120]


_, lg = call("/admin/api/login", "POST", {"username": "admin", "password": "admin888"})
AH = {"Authorization": "Bearer " + lg["token"]}
_, keys = call("/admin/api/apikeys", headers=AH)
KEY = next((k["key"] for k in keys["items"] if k["status"] == 1), "")
KH = {"X-API-Key": KEY}

FREE = "l337760t1ka"
VIP = "i0032qxbi2v"

# (method, path, body, headers, 期望不含 500)
CASES = [
    # 公共
    ("GET", "/api/health", None, {}, True),
    ("GET", "/api/v1/definitions", None, KH, True),
    ("GET", "/api/v1/catalog", None, KH, True),
    ("GET", f"/api/v1/catalog/{VIP}", None, KH, True),
    ("POST", "/api/v1/gateway/route", {"vid": VIP, "defn": "shd"}, KH, True),
    ("POST", "/api/v1/gateway/vinfo", {"vid": FREE, "defn": "hd"}, KH, True),
    ("POST", "/api/v1/gateway/vinfo", {"vid": VIP, "defn": "shd"}, KH, True),
    ("POST", "/api/v1/gateway/vinfo", {"vid": VIP, "defn": "shd", "client_type": "web"}, KH, True),
    ("POST", "/api/v1/gateway/vinfo", {"vid": VIP, "defn": "shd", "client_type": "tv"}, KH, True),
    ("POST", "/api/v1/gateway/vinfo", {"vid": VIP, "defn": "shd", "client_type": "ios"}, KH, True),
    ("POST", "/api/v1/gateway/batch", {"items": [{"vid": FREE, "defn": "hd"}, {"vid": VIP, "defn": "shd"}]}, KH, True),
    ("POST", "/api/v1/parse", {"url": f"https://v.qq.com/x/cover/{VIP}.html"}, KH, True),
    ("POST", "/api/v1/parse", {"text": f"看这个 https://v.qq.com/x/cover/{VIP}.html 好看"}, KH, True),
    ("GET", "/api/v1/keepalive/status", None, KH, True),
    # 管理端
    ("GET", "/admin/api/accounts", None, AH, True),
    ("GET", "/admin/api/accounts/stats", None, AH, True),
    ("GET", "/admin/api/users", None, AH, True),
    ("GET", "/admin/api/tokens", None, AH, True),
    ("GET", "/admin/api/devices", None, AH, True),
    ("GET", "/admin/api/play/records", None, AH, True),
    ("GET", "/admin/api/parse/tasks", None, AH, True),
    ("GET", "/admin/api/logs", None, AH, True),
    ("GET", "/admin/api/apikeys", None, AH, True),
    ("GET", "/admin/api/admins", None, AH, True),
    ("GET", "/admin/api/gateway/logs", None, AH, True),
    ("GET", "/admin/api/gateway/health", None, AH, True),
    ("GET", "/admin/api/login/payloads", None, AH, True),
    ("GET", "/admin/api/dashboard", None, AH, True),
]

ok = 0
bad = 0
for method, path, body, hdr, _ in CASES:
    st, d = call(path, method, body, hdr)
    crashed = st >= 500 or st == 0
    detail = ""
    if crashed:
        detail = str(d)[:150]
    if crashed:
        bad += 1
        print(f"  \u2717 {method:5s} {path:42s} HTTP {st} {detail}")
    else:
        ok += 1
        print(f"  \u2713 {method:5s} {path:42s} HTTP {st}")

print(f"\n通过 {ok} 项，失败 {bad} 项")
print("SMOKE PASSED" if bad == 0 else "SMOKE FAILED")
