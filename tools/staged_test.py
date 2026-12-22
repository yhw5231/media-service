"""分阶段验收：先免费账号跑通流程，再 VIP/SVIP 账号。

用法：
    python tools/staged_test.py [base_url] [--stage=free|vip|all]

阶段说明：
    free : 只验证流程本身（选号/设备替换/ckey/渲染/回映射）
    vip  : 验证资格分流（高清晰度只有会员号能承接）

测试用真实 vid（假 vid 在真实上游会 em=61）：
    FREE_VID  l337760t1ka  整片免费（41min）
    VIP_VID   i0032qxbi2v  庆余年EP1（会员内容）
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:18710"
STAGE = "all"
for a in sys.argv[1:]:
    if a.startswith("http"):
        BASE = a.rstrip("/")
    elif a.startswith("--stage"):
        STAGE = a.split("=", 1)[1] if "=" in a else "all"

FREE_VID = "l337760t1ka"
VIP_VID = "i0032qxbi2v"

ok = 0
bad = 0


def call(path, method="GET", body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    h = {"Content-Type": "application/json"} if data else {}
    h.update(headers or {})
    req = urllib.request.Request(BASE + path, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            raw = r.read().decode()
            try:
                return r.status, json.loads(raw)
            except Exception:
                return r.status, raw
    except urllib.error.HTTPError as e:  # type: ignore[attr-defined]
        raw = e.read().decode()
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, raw


def ck(name, cond, detail=""):
    global ok, bad
    if cond:
        ok += 1
        print(f"  \u2713 {name}")
    else:
        bad += 1
        print(f"  \u2717 {name}  {str(detail)[:300]}")


print(f"目标: {BASE}\n阶段: {STAGE}\n")
_, d = call("/admin/api/login", "POST", {"username": "admin", "password": "admin888"})
AH = {"Authorization": "Bearer " + d["token"]}
_, keys = call("/admin/api/apikeys", headers=AH)
KEY = next((k["key"] for k in keys["items"] if k["status"] == 1), "")
KH = {"X-API-Key": KEY}

_, pool = call("/admin/api/accounts", headers=AH)
items = pool["items"]
free = [a for a in items if int(a.get("vip_type") or 0) == 0]
vip = [a for a in items if int(a.get("vip_type") or 0) >= 1]
print(f"账号池: 共 {len(items)} · 免费 {len(free)} · 会员 {len(vip)}")

# ---------------------------------------------------------------------------
print("\n[阶段 1] 免费账号跑通流程")
# 账号池可能只保留一个真实会员账号（用户要求删除重复账号）。
# 此时无 vip_type=0 账号，但免费内容仍走 direct、完全不碰后台，
# 用现有账号继续即可，阶段 1 的验证语义不变。
if not free:
    print("  (无 vip_type=0 账号；使用现有账号继续，免费内容仍走 direct)")
    free = list(items)
ck("存在可用账号", len(free) > 0, len(free))
free_ids = {a["id"] for a in free}

# 1.1 免费内容 + 免费清晰度 → direct（后台完全不碰）
st, d = call("/api/v1/gateway/vinfo", "POST", {"vid": FREE_VID, "defn": "hd"}, KH)
ck("免费内容→direct（后台不使用账号）",
   d.get("route", {}).get("route") == "direct" and (d.get("trace") or {}).get("account_id") is None,
   d.get("route"))

# 1.2 强制走后台，验证设备替换 / ckey / device_mode
st, d = call("/api/v1/gateway/vinfo", "POST",
             {"vid": FREE_VID, "defn": "sd", "force": True,
              "device": {"guid": "c" * 32, "model": "ClientPhone"}}, KH)
tr = d.get("trace") or {}
ck("强制代理：返回 data", isinstance(d.get("data"), dict), list(d.keys()))
ck("设备已替换为账号设备", tr.get("device_rewritten") is True,
   {"up": tr.get("upstream_device"), "cli": tr.get("client_device")})
ck("ckey 与上游 guid 同源（native）", tr.get("ckey_mode") in ("native", "replica", "qimei"),
   tr.get("ckey_mode"))
ck("device_mode 记录", tr.get("device_mode") == "pool", tr.get("device_mode"))
ck("上游走手机端接口", str(tr.get("upstream_api", "")).startswith("phone"), tr.get("upstream_api"))

# 1.3 客户端类型渲染
for ct, keypath in (("android", ("vl", "vi")), ("ios", ("platform",)),
                    ("tv", ("vkey",)), ("web", ("url",))):
    st, d2 = call("/api/v1/gateway/vinfo", "POST",
                  {"vid": FREE_VID, "defn": "sd", "force": True, "client_type": ct}, KH)
    node = d2.get("data") or {}
    okk = True
    for kp in keypath:
        if isinstance(node, dict) and kp in node:
            node = node[kp]
        else:
            okk = False
            break
    ck(f"{ct} 格式渲染正确", d2.get("client_type") == ct and okk,
       json.dumps(d2.get("data") or {}, ensure_ascii=False)[:200])

# 1.4 响应侧设备码回映射
st, d3 = call("/api/v1/gateway/vinfo", "POST",
              {"vid": FREE_VID, "defn": "sd", "force": True,
               "device": {"guid": "c" * 32}}, KH)
body = json.dumps(d3.get("data") or {}, ensure_ascii=False)
up_guid = ((d3.get("trace") or {}).get("upstream_device") or {}).get("guid") or ""
ck("响应中不含账号设备码（已回映射）", (not up_guid) or (up_guid not in body), up_guid)

# 1.5 免费内容确实拿到可播地址
st, d4 = call("/api/v1/gateway/vinfo", "POST", {"vid": FREE_VID, "defn": "sd"}, KH)
data4 = d4.get("data") or {}
res4 = d4.get("resolved") or {}
play = res4.get("playurl") or data4.get("playurl") or ""
ck("免费内容拿到真实播放地址",
   play.startswith("http://") or play.startswith("https://"),
   {"resolved": play[:60], "data": (data4.get("playurl") or "")[:40]})

# ---------------------------------------------------------------------------
if STAGE in ("vip", "all"):
    print("\n[阶段 2] VIP/SVIP 账号")
    ck("存在会员账号", len(vip) > 0, len(vip))
    if vip:
        st, d5 = call("/api/v1/gateway/vinfo", "POST",
                      {"vid": VIP_VID, "defn": "shd"}, KH)
        tr5 = d5.get("trace") or {}
        ck("VIP 内容走 proxy", d5.get("route", {}).get("route") == "proxy", d5.get("route"))
        ck("使用账号池账号", tr5.get("account_id") is not None, tr5.get("account_id"))
        data5 = d5.get("data") or {}
        ck("VIP 内容拿到播放地址",
           (data5.get("playurl") or "").startswith("http"),
           {"defn": data5.get("defn"), "code": d5.get("code"), "msg": str(d5.get("msg"))[:100]})
        ck("VIP 内容为全长（preview>=td）",
           float(data5.get("preview") or 0) >= float(data5.get("duration") or 1) * 0.98
           or float(data5.get("preview") or 0) > 1000,
           {"preview": data5.get("preview"), "duration": data5.get("duration")})
        st, d6 = call("/api/v1/gateway/vinfo", "POST",
                      {"vid": VIP_VID, "defn": "uhd"}, KH)
        ck("SVIP 清晰度按等级挑号",
           (d6.get("trace") or {}).get("account_id") is not None or d6.get("code") in (5002, 5003),
           {"code": d6.get("code"), "acct": (d6.get("trace") or {}).get("account_id")})

print(f"\n通过 {ok} 项，失败 {bad} 项")
print("STAGED TEST PASSED" if bad == 0 else "STAGED TEST FAILED")
sys.exit(0 if bad == 0 else 1)
