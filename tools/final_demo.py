"""最终状态确认与端到端自检（真实上游）。

用法（先启动 `python run.py`，并在管理端准备好账号 / API Key）：

    set TVK_API_KEY=tvk_...
    python tools/final_demo.py

> 已移除 mock provider：本脚本只打真实服务，`provider` 字段也不再返回。
"""
import json
import os
import urllib.request

BASE = os.getenv("TVK_API_BASE", "http://127.0.0.1:18710")
KEY = os.getenv("TVK_API_KEY", "")

try:
    d = json.loads(urllib.request.urlopen(f"{BASE}/api/health", timeout=6).read().decode())
    print(f"health: {BASE}  code={d.get('code')} msg={d.get('msg')} app={d.get('app')}")
except Exception as e:  # noqa: BLE001
    print(f"health: {BASE}  ERR {str(e)[:80]}")
    raise SystemExit(1)

if not KEY:
    print("未设置 TVK_API_KEY，跳过网关取流自检。")
    raise SystemExit(0)

H = {"Content-Type": "application/json", "X-API-Key": KEY}

for vid, defn, tag in (
    ("l337760t1ka", "hd", "免费内容"),
    ("i0032qxbi2v", "shd", "会员内容"),
):
    req = urllib.request.Request(
        BASE + "/api/v1/gateway/vinfo",
        data=json.dumps({"vid": vid, "defn": defn}).encode(),
        headers=H,
    )
    try:
        d = json.loads(urllib.request.urlopen(req, timeout=90).read().decode())
    except Exception as e:  # noqa: BLE001
        print(f"[{tag}] 请求失败：{str(e)[:120]}")
        continue
    dat = d.get("data") or {}
    route = (d.get("route") or {}).get("route")
    print(f"[{tag}] route={route} defn={dat.get('defn')} "
          f"preview={dat.get('preview')} duration={dat.get('duration')}")
    print(f"    playurl={str(dat.get('playurl'))[:70]}")
    dl = dat.get("defn_list") or []
    if dl:
        print("    阶梯：" + ", ".join(str(x.get("defn") or x.get("name")) for x in dl))
