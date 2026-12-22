"""全链路验收：路由分流 → 免费直连 → VIP 代取 → 解析 → 批量 → 保活。

用法：
    python tools/fullchain.py [base_url]
默认 http://127.0.0.1:18710。可对容器（http://192.168.31.234:18710）执行。
"""
from __future__ import annotations

import json
import sys
import time
import urllib.request

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:18710").rstrip("/")
ADMIN = ("admin", "admin888")

ok = 0
bad = 0


def call(path, method="GET", body=None, headers=None):
    url = BASE + path
    data = json.dumps(body).encode() if body is not None else None
    h = {"Content-Type": "application/json"} if data else {}
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            raw = r.read().decode()
            try:
                return r.status, json.loads(raw), dict(r.headers)
            except Exception:
                return r.status, raw, dict(r.headers)
    except urllib.error.HTTPError as e:  # type: ignore[attr-defined]
        raw = e.read().decode()
        try:
            return e.code, json.loads(raw), dict(e.headers)
        except Exception:
            return e.code, raw, dict(e.headers)


def ck(name, cond, detail=""):
    global ok, bad
    if cond:
        ok += 1
        print(f"  \u2713 {name}")
    else:
        bad += 1
        print(f"  \u2717 {name}  {str(detail)[:300]}")


print(f"目标服务: {BASE}\n")

print("[0] 服务与管理员")
st, d, _ = call("/api/health")
ck("health", st == 200 and d.get("code") == 0, d)
st, d, _ = call("/admin/api/login", "POST", {"username": ADMIN[0], "password": ADMIN[1]})
ck("管理员登录", st == 200 and d.get("token"), d)
ADMIN_H = {"Authorization": "Bearer " + d["token"]}

st, keys, _ = call("/admin/api/apikeys", headers=ADMIN_H)
key = next((k["key"] for k in keys["items"] if k["status"] == 1), "")
ck("存在可用 API Key", bool(key), keys)
API_H = {"X-API-Key": key}

st, acc, _ = call("/admin/api/accounts", headers=ADMIN_H)
stats = acc["stats"]
print(f"      账号池: 共 {stats['total']} · 可用 {stats['ready']} · 会员 {stats['vip']} · 均健康 {stats['avg_health']}")
newest = acc["items"][0] if acc["items"] else {}
if newest:
    print(f"      最新账号: #{newest['id']} {newest['nick']} · {newest['vip_label']} · {newest['source']} · 令牌 {newest['access_token_masked']}")

print("\n[1] 路由分流（免费直连 / 会员走后台）")
cases = [
    ("l337760t1ka", "hd", "direct", "免费内容+免费清晰度"),
    ("l337760t1ka", "shd", "proxy", "免费内容+VIP清晰度"),
    # 手机端 getvinfo + cKey 对会员内容也能给全长（preview=td），
    # 所以"会员内容 + 免费清晰度"走 direct 是正确行为，不强制 proxy。
    ("i0032qxbi2v", "hd", "direct", "VIP内容+免费清晰度(手机端可直连)"),
    ("i0032qxbi2v", "fhd", "proxy", "VIP内容+蓝光"),
]
for vid, defn, want, label in cases:
    st, d, _ = call("/api/v1/gateway/route", "POST", {"vid": vid, "defn": defn}, API_H)
    got = (d.get("route") or {}).get("route")
    ck(f"{label} → {want}", st == 200 and got == want, d.get("route"))

print("\n[2] 免费内容：客户端直连（后台不参与）")
st, d, _ = call("/api/v1/gateway/vinfo", "POST", {"vid": "l337760t1ka", "defn": "hd"}, API_H)
ck("网关返回 direct", d.get("route", {}).get("route") == "direct", d.get("route"))
ck("后台未使用账号", (d.get("trace") or {}).get("account_id") is None, d.get("trace"))
ck("给出客户端直连接口", (d.get("direct") or {}).get("path") == "/getvinfo", d.get("direct"))
st, dv, _ = call((d.get("direct") or {}).get("path", "/getvinfo") + "?otype=json&vid=l337760t1ka&defn=hd")
ck("客户端直取免费清晰度成功", st == 200 and dv.get("s") == "o" and dv["vl"]["vi"], str(dv)[:160])
print(f"      直连拿到 {len(dv['vl']['vi'])} 档清晰度: {[x['defn'] for x in dv['vl']['vi']]}")

print("\n[3] VIP 内容：后台用账号池票据代取并重组")
st, d, _ = call("/api/v1/gateway/vinfo", "POST", {"vid": "i0032qxbi2v", "defn": "shd"}, API_H)
data = d.get("data") or {}
tr = d.get("trace") or {}
ck("代取成功", d.get("code") == 0, d)
ck("使用池中账号", tr.get("account_id") is not None, tr)
ck("直链为 shd", data.get("defn") == "shd" and (data.get("playurl") or "").startswith("http"),
   {"defn": data.get("defn"), "playurl": (data.get("playurl") or "")[:70]})
# 上游 getvinfo 每次只回"选中档"的直链（vi=1），档位表在 fl.fi 里
dl = data.get("defn_list") or []
ck("返回可选清晰度表（fl.fi）", len(dl) >= 2,
   [(x.get("defn"), x.get("br")) for x in dl])
ck("账号信息随响应返回", bool((data.get("account") or {}).get("nick")), data.get("account"))
if tr.get("account_id"):
    st, a2, _ = call(f"/admin/api/accounts", headers=ADMIN_H)
    used = next((x for x in a2["items"] if x["id"] == tr["account_id"]), {})
    print(f"      本次由 #{tr['account_id']} {used.get('nick')}（{used.get('vip_label')}）代取 · 耗时 {tr.get('total_ms')}ms")

print("\n[4] 解析 + 批量")
st, d, _ = call("/api/v1/gateway/parse", "POST",
                {"share_text": "https://v.qq.com/x/cover/i0032qxbi2v/i0032qxbi2v.html", "defn": "shd"}, API_H)
ck("分享链接解析", d.get("code") == 0 and (d.get("data") or {}).get("title"), d.get("msg"))
ck("解析带 extract", bool(((d.get("data") or {}).get("extract") or {}).get("vid")), (d.get("data") or {}).get("extract"))
st, d, _ = call("/api/v1/gateway/batch", "POST",
                {"items": ["l337760t1ka", "i0032qxbi2v"], "defn": "hd"}, API_H)
ck("批量（含直连与代取混合）", d.get("success", 0) >= 1, d.get("msg"))
routes = [(x.get("route") or {}).get("route") for x in (d.get("items") or [])]
print(f"      批量路由: {routes}")

print("\n[5] 保活与可观测")
st, d, _ = call("/admin/api/accounts/refresh-all", "POST", {}, ADMIN_H)
ck("账号池批量保活", st == 200 and d.get("code") == 0, d.get("result", {}).get("refreshed"))
st, d, _ = call("/admin/api/gateway/logs?limit=10", headers=ADMIN_H)
ck("网关日志", st == 200 and d["stats"]["total"] >= 1, d.get("stats"))
st, d, _ = call("/api/v1/gateway/health", headers=API_H)
ck("网关健康度", st == 200 and d["data"]["accounts"]["ready"] >= 1, d.get("data", {}).get("accounts"))

print(f"\n通过 {ok} 项，失败 {bad} 项")
print("FULL CHAIN PASSED" if bad == 0 else "FULL CHAIN FAILED")
sys.exit(0 if bad == 0 else 1)
