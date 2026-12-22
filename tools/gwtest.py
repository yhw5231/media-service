import json
import os
import sys

DB = r"D:\NET\ai\media-service\replica\server\data\_gw_test.db"
for suffix in ("", "-wal", "-shm"):
    p = DB + suffix
    if os.path.exists(p):
        os.remove(p)
os.environ["TVK_DB"] = DB
sys.path.insert(0, r"D:\NET\ai\media-service\replica")

from fastapi.testclient import TestClient  # noqa: E402

from server.main import app  # noqa: E402

c = TestClient(app)
ok = 0
bad = 0


def ck(name, cond, detail=""):
    global ok, bad
    if cond:
        ok += 1
        print(f"  OK   {name}")
    else:
        bad += 1
        print(f"  FAIL {name}  {str(detail)[:240]}")


adm = c.post("/admin/api/login", json={"username": "admin", "password": "admin888"}).json()
h = {"Authorization": "Bearer " + adm["token"]}
ck("管理员登录", bool(adm.get("token")))

print("\n[1] 扫码登录 → 保存账号")
s = c.post("/admin/api/qr/create", json={"kind": "qq"}, headers=h).json()
ck("创建二维码", s.get("code") == 0 and s["session"]["state"] == "pending", s)
qr_id = s["session"]["id"]
img = s["session"].get("qr_image", "")
ck("二维码是 PNG dataURL", img.startswith("data:image/png;base64,") and len(img) > 2000, len(img))
ck("二维码内容指向确认页", "/scan/" in s["session"]["payload"], s["session"].get("payload"))

page = c.get(f"/scan/{qr_id}")
ck("手机确认页可访问", page.status_code == 200 and "确认登录" in page.text, page.status_code)

sc = c.post(f"/admin/api/qr/{qr_id}/simulate", json={"nick": "扫码用户"}, headers=h).json()
ck("模拟扫码 → scanned", sc.get("code") == 0 and sc["session"]["state"] == "scanned", sc.get("msg"))
ck("扫码身份已登记", bool((sc.get("session") or {}).get("scan_nick")), sc.get("session", {}).get("scan_nick"))

cf = c.post(f"/admin/api/qr/{qr_id}/confirm", headers=h).json()
ck("确认登录 → confirmed", cf.get("code") == 0 and cf["session"]["state"] == "confirmed", cf.get("msg"))
acc = (cf.get("session") or {}).get("account") or {}
ck("账号已入库", bool(acc.get("id")) and bool(acc.get("nick")), acc)
ck("账号带令牌", len(acc.get("access_token_masked") or "") > 0, acc.get("access_token_masked"))
pool = c.get("/admin/api/accounts", headers=h).json()
ck("账号池列表", pool.get("code") == 0 and len(pool["items"]) >= 1, pool.get("stats"))
ck("账号池统计", (pool.get("stats") or {}).get("total", 0) >= 1, pool.get("stats"))

print("\n[2] 客户端网关：后台用保存的账号发起请求")
key = "tvk_demo_6f1c2b9a4e7d"
r = c.post("/api/v1/gateway/vinfo", json={"vid": "mzc00200x9k2q7f", "defn": "hd"},
           headers={"X-API-Key": key})
d = r.json()
ck("网关取播放地址", d.get("code") == 0, d)
ck("返回 playurl 含 vkey", "?vkey=" in (d.get("data") or {}).get("playurl", ""), (d.get("data") or {}).get("playurl"))
ck("trace 标出使用的账号", bool((d.get("trace") or {}).get("account_id")), d.get("trace"))
ck("响应头带 X-Account-Id", r.headers.get("x-account-id") not in (None, ""), r.headers.get("x-account-id"))
ck("urls 多清晰度", len((d.get("data") or {}).get("urls", [])) >= 2, len((d.get("data") or {}).get("urls", [])))

r = c.post("/api/v1/gateway/vinfo", json={"vid": "mzc00200x9k2q7f", "defn": "shd"},
           headers={"X-API-Key": key})
d2 = r.json()
ck("高清请求成功", d2.get("code") == 0, d2.get("msg"))
ck("会员优先选号", d2["data"]["account"]["vip_type"] >= 1, d2["data"]["account"])
ck("shd 未被降级", d2["data"]["defn"] == "shd", d2["data"]["defn"])

r = c.post("/api/v1/gateway/vinfo", json={"vid": "mzc00200x9k2q7f", "defn": "hd"}, headers={"X-API-Key": "bad"})
ck("错误 Key 被拒", r.status_code == 401 and r.json().get("code") == 40101, r.text[:120])

d3 = c.post("/api/v1/gateway/parse",
            json={"share_text": "https://v.qq.com/x/cover/mzc00200a8k2q1e/mzc00200a8k2q1e.html", "defn": "hd"},
            headers={"X-API-Key": key}).json()
ck("网关解析分享链接", d3.get("code") == 0 and d3["data"]["title"] == "三体", d3.get("msg"))
ck("解析结果带 extract", bool((d3["data"].get("extract") or {}).get("vid")), d3["data"].get("extract"))

d4 = c.post("/api/v1/gateway/parse", json={"share_text": "随便一段话"},
            headers={"X-API-Key": key})
ck("无法识别返回 40004", d4.json().get("code") == 40004, d4.json())

d5 = c.post("/api/v1/gateway/batch",
            json={"items": ["mzc00200x9k2q7f", "https://v.qq.com/x/page/r4102i95xzo.html"], "defn": "hd"},
            headers={"X-API-Key": key}).json()
ck("批量网关 2/2", d5.get("success") == 2, d5.get("msg"))

d6 = c.get("/api/v1/gateway/health", headers={"X-API-Key": key}).json()
ck("网关健康度", d6.get("code") == 0 and d6["data"]["accounts"]["ready"] >= 1, d6)

print("\n[3] 账号维护")
r = c.post("/admin/api/accounts/refresh-all", headers=h).json()
ck("批量保活", r.get("code") == 0 and r["result"]["refreshed"] + r["result"]["ok"] >= 1, r.get("result"))
acc_id = acc.get("id")
r = c.patch(f"/admin/api/accounts/{acc_id}", json={"remark": "扫码来的会员号"}, headers=h).json()
ck("改备注", r.get("code") == 0, r.get("msg"))
r = c.post(f"/admin/api/accounts/{acc_id}/refresh", headers=h).json()
ck("单号续期", r.get("code") == 0, r.get("msg"))
r = c.post(f"/admin/api/accounts/{acc_id}/test", json={"vid": "mzc00200x9k2q7f", "defn": "hd"}, headers=h).json()
ck("单号测活", r.get("code") == 0, r.get("msg"))
r = c.patch(f"/admin/api/accounts/{acc_id}", json={"status": 0}, headers=h).json()
ck("停用账号", r.get("account", {}).get("state") == "disabled", r.get("account", {}).get("state"))
r = c.patch(f"/admin/api/accounts/{acc_id}", json={"status": 1, "reset_health": True}, headers=h).json()
ck("启用并重置健康度", r.get("account", {}).get("status") == 1, r.get("account", {}).get("state"))

print("\n[4] API Key 管理 & 日志")
ks = c.get("/admin/api/apikeys", headers=h).json()
ck("Key 列表", ks.get("code") == 0 and len(ks["items"]) >= 1, ks.get("items"))
nk = c.post("/admin/api/apikeys", json={"name": "测试 Key", "quota": 5}, headers=h).json()
ck("新建 Key 返回明文", nk.get("key", "").startswith("tvk_"), nk.get("key"))
new_key = nk["key"]
r = c.post("/api/v1/gateway/vinfo", json={"vid": "mzc00200x9k2q7f", "defn": "hd"}, headers={"X-API-Key": new_key})
ck("新 Key 可用", r.json().get("code") == 0, r.text[:120])
kid = [k for k in c.get("/admin/api/apikeys", headers=h).json()["items"] if k["key"] == new_key][0]["id"]
r = c.post(f"/admin/api/apikeys/{kid}/toggle", headers=h).json()
ck("停用 Key", r.get("code") == 0, r.get("msg"))
r = c.post("/api/v1/gateway/vinfo", json={"vid": "mzc00200x9k2q7f", "defn": "hd"}, headers={"X-API-Key": new_key})
ck("停用后不可用", r.status_code == 401, r.status_code)
lg = c.get("/admin/api/gateway/logs?limit=10", headers=h).json()
ck("网关日志", lg.get("code") == 0 and lg["stats"]["total"] >= 1, lg.get("stats"))
ck("日志有成功记录", any(x["status"] == "success" for x in lg["items"]), lg["items"][:1])

print(f"\n通过 {ok}，失败 {bad}")
print("ALL PASSED" if bad == 0 else "FAILED")
sys.exit(0 if bad == 0 else 1)
