"""设备级默认清晰度验收：default_defn / max_defn / 请求优先级 / 回显。

用法：
    cd replica && python test_device_defn.py

使用独立的临时 SQLite，不污染 data/replica.db；需要真实账号池与上游（无账号时自动 skip）。
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

_TMP_DB = os.path.join(tempfile.gettempdir(), "tvk_device_defn_test.db")
try:
    os.remove(_TMP_DB)
except OSError:
    pass
os.environ["TVK_DB"] = _TMP_DB
os.environ.pop("TVK_REDIS_URL", None)

from fastapi.testclient import TestClient  # noqa: E402

from server.main import app  # noqa: E402
from server.quality import DefnError, resolve  # noqa: E402
from test_support import has_live_account, requires_live

client = TestClient(app)
OK = 0
FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global OK, FAIL
    if cond:
        OK += 1
        print(f"  [OK] {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name}  {detail}")


def main() -> int:
    if not has_live_account():
        print("SKIP: 需要真实账号池（mock provider 已移除）；先在管理端扫码登录或导入账号。")
        return 0
    # ---- 纯函数：优先级 / 别名 / 截断 -------------------------------------
    print("\n[1] quality.resolve 规则")
    r = resolve("shd", device_default="hd")
    check("显式 defn 优先于设备默认", r["defn"] == "shd" and r["defn_source"] == "request", str(r))
    r = resolve("", device_default="fhd")
    check("没带 defn 用设备默认", r["defn"] == "fhd" and r["defn_source"] == "device_default", str(r))
    r = resolve("auto", device_default="hd")
    check("auto 视同未指定", r["defn"] == "hd" and r["defn_source"] == "device_default", str(r))
    r = resolve("", device_default="", fallback="shd")
    check("都没有时用调用方兜底", r["defn"] == "shd" and r["defn_source"] == "default", str(r))
    r = resolve("1080p")
    check("像素别名 1080p → fhd", r["defn"] == "fhd", str(r))
    r = resolve("4K")
    check("别名大小写不敏感 4K → uhd", r["defn"] == "uhd", str(r))
    r = resolve("msd")
    check("手机端历史档位 msd → sd", r["defn"] == "sd", str(r))
    r = resolve("shd", device_default="hd", max_defn="hd")
    check("超过 max_defn 被截断", r["defn"] == "hd" and r["defn_capped"] is True, str(r))
    r = resolve("sd", max_defn="hd")
    check("低于 max_defn 不截断", r["defn"] == "sd" and r["defn_capped"] is False, str(r))
    try:
        resolve("8k")
        check("非法档位报错", False, "未抛 DefnError")
    except DefnError:
        check("非法档位报错", True)

    # ---- 准备服务用户 + 设备 ----------------------------------------------
    print("\n[2] 服务用户 / 设备")
    adm = client.post("/admin/api/login", json={"username": "admin", "password": "admin888"}).json()
    h = {"Authorization": "Bearer " + adm["token"]}
    reg = client.post(
        "/api/v1/app/register",
        json={
            "username": "defn_user",
            "password": "defn123456",
            "nick": "清晰度验收",
            "device_id": "defn-tv-1",
            "device_name": "客厅电视",
        },
    ).json()
    token = reg.get("token") or ""
    check("注册并拿到令牌", bool(token.startswith("app_")), str(reg)[:200])
    devs = client.get("/admin/api/app-devices?keyword=defn-tv-1", headers=h).json()
    dev = next((d for d in devs.get("items", []) if d.get("device_id") == "defn-tv-1"), None)
    check("后台能查到设备", bool(dev), str(devs)[:300])
    dev_id = dev["id"]
    gh = {"Authorization": "Bearer " + token, "X-Device-Id": "defn-tv-1"}

    # ---- 管理端设置默认 / 上限 ---------------------------------------------
    print("\n[3] 管理端设置 default_defn / max_defn")
    r = client.patch(f"/admin/api/app-devices/{dev_id}", json={"default_defn": "hd"}, headers=h)
    check("设置默认 hd", r.status_code == 200 and r.json()["device"]["default_defn"] == "hd", r.text[:300])
    mine = client.get("/api/v1/app/devices", headers=gh).json()
    check("客户端设备列表带回 default_defn",
          any(d.get("device_id") == "defn-tv-1" and d.get("default_defn") == "hd" for d in mine.get("items", [])),
          str(mine)[:300])
    bad = client.patch(f"/admin/api/app-devices/{dev_id}", json={"default_defn": "8k"}, headers=h)
    check("非法默认值被拒绝", bad.status_code == 400 and bad.json().get("code") == 40001, bad.text[:200])

    # ---- 网关：默认 / 显式 / 别名 ------------------------------------------
    print("\n[4] 网关按设备默认取流")
    g = client.post("/api/v1/gateway/vinfo", json={"vid": "i0032qxbi2v"}, headers=gh).json()
    d = g.get("data") or {}
    check("未带 defn 时用设备默认", g.get("code") == 0 and g.get("effective_defn") == "hd", str(g)[:300])
    check("defn_source=device_default", g.get("defn_source") == "device_default", str(g)[:300])
    check("data.defn 为实际档位 hd", d.get("defn") == "hd", str(d)[:300])
    check("requested_defn 为空", g.get("requested_defn") == "", str(g)[:200])

    g2 = client.post("/api/v1/gateway/vinfo", json={"vid": "i0032qxbi2v", "defn": "sd"}, headers=gh).json()
    check("显式 defn 覆盖设备默认", (g2.get("data") or {}).get("defn") == "sd" and g2.get("defn_source") == "request",
          str(g2)[:300])

    g3 = client.post("/api/v1/gateway/vinfo",
                     json={"vid": "i0032qxbi2v", "defn": "1080p", "force": True}, headers=gh).json()
    check("像素别名 1080p 被正确解析为 fhd",
          g3.get("effective_defn") == "fhd" and (g3.get("data") or {}).get("defn") == "fhd", str(g3)[:300])
    check("响应回显 served_defn", "served_defn" in (g3.get("data") or {}), str(g3.get("data"))[:200])

    # ---- 上限 --------------------------------------------------------------
    print("\n[5] 设备 max_defn 上限")
    client.patch(f"/admin/api/app-devices/{dev_id}",
                 json={"default_defn": "shd", "max_defn": "hd"}, headers=h)
    g4 = client.post("/api/v1/gateway/vinfo", json={"vid": "i0032qxbi2v", "force": True}, headers=gh).json()
    check("默认 shd 被上限截断为 hd", g4.get("effective_defn") == "hd" and g4.get("defn_capped") is True, str(g4)[:300])
    g5 = client.post("/api/v1/gateway/vinfo",
                     json={"vid": "i0032qxbi2v", "defn": "shd", "force": True}, headers=gh).json()
    check("显式 shd 同样被上限截断", g5.get("effective_defn") == "hd" and g5.get("defn_capped") is True, str(g5)[:300])

    print("\n[6] 非法请求 / 清空默认")
    bad_defn = client.post("/api/v1/gateway/vinfo", json={"vid": "i0032qxbi2v", "defn": "invalid quality!"}, headers=gh)
    check("网关拒绝非法 defn", bad_defn.status_code == 400 and bad_defn.json().get("code") == 40002,
          bad_defn.text[:200])
    client.patch(f"/admin/api/app-devices/{dev_id}", json={"default_defn": "", "max_defn": ""}, headers=h)
    g6 = client.post("/api/v1/gateway/vinfo", json={"vid": "i0032qxbi2v", "force": True}, headers=gh).json()
    check("清空后回到调用方兜底", g6.get("defn_source") == "default" and g6.get("effective_defn") == "hd",
          str(g6)[:300])

    # ---- API Key 也能按设备默认 -------------------------------------------
    print("\n[7] API Key + X-Device-Id 命中设备默认")
    client.patch(f"/admin/api/app-devices/{dev_id}", json={"default_defn": "shd"}, headers=h)
    keys = client.get("/admin/api/apikeys", headers=h).json().get("items") or []
    key = next((k["key"] for k in keys if k.get("status") == 1), "")
    check("存在可用 API Key", bool(key), str(keys)[:200])
    ak = client.post("/api/v1/gateway/vinfo",
                     json={"vid": "i0032qxbi2v", "force": True},
                     headers={"X-API-Key": key, "X-Device-Id": "defn-tv-1"}).json()
    check("API Key 场景使用设备默认", ak.get("effective_defn") == "shd" and ak.get("defn_source") == "device_default",
          str(ak)[:300])

    print("\n[8] 网关解析接口同样吃设备默认")
    gp = client.post("/api/v1/gateway/parse",
                     json={"share_text": "https://v.qq.com/x/page/i0032qxbi2v.html", "force": True},
                     headers=gh).json()
    check("parse 未带 defn 用设备默认", gp.get("effective_defn") == "shd" and gp.get("defn_source") == "device_default",
          str(gp)[:300])

    print("\n[9] TV XML / 批量接口回显")
    import xml.etree.ElementTree as ET

    xml = client.post("/api/v1/gateway/vinfo", json={"vid": "i0032qxbi2v", "force": True},
                      headers={**gh, "X-Client-Type": "tv"}, params={"otype": "xml"})
    check("TV XML 200", xml.status_code == 200 and "application/xml" in xml.headers.get("content-type", ""),
          xml.text[:200])
    try:
        root = ET.fromstring(xml.text)
        check("XML 的 defn 是设备默认档 shd", (root.findtext(".//defn") or "") == "shd", xml.text[:400])
    except Exception as exc:  # noqa: BLE001
        check("XML 可解析", False, str(exc))
    batch = client.post("/api/v1/gateway/batch",
                        json={"items": ["i0032qxbi2v"], "defn": "sd", "force": True}, headers=gh).json()
    check("batch 顶层回显 effective_defn", batch.get("effective_defn") == "sd", str(batch)[:300])
    check("batch 每项回显 defn_source",
          (batch.get("items") or [{}])[0].get("defn_source") == "request", str(batch)[:300])

    print(f"\n通过 {OK} 项，失败 {FAIL} 项")
    if FAIL == 0:
        print("ALL PASSED")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
