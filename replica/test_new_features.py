"""本轮新功能验收：解析缓存 / 服务用户 / 设备授权 / 网关用户令牌。

用法：
    cd replica && python test_new_features.py

使用独立的临时 SQLite，不污染 data/replica.db。
"""
from __future__ import annotations

import os
import sys
import tempfile
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# 必须在 import server.* 之前设置，config 在导入时读取
_TMP_DB = os.path.join(tempfile.gettempdir(), "tvk_new_features_test.db")
try:
    os.remove(_TMP_DB)
except OSError:
    pass
os.environ["TVK_DB"] = _TMP_DB

from fastapi.testclient import TestClient  # noqa: E402

from server.main import app  # noqa: E402
from server.config import PARSE_CACHE_SAFETY, PARSE_CACHE_TTL, STREAM_URL_TTL  # noqa: E402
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
    print("\n[1] 健康检查")
    r = client.get("/api/health")
    check("health 200", r.status_code == 200, r.text[:160])

    print("\n[2] 服务用户注册 / 登录 / 设备配额")
    reg = client.post(
        "/api/v1/app/register",
        json={
            "username": "feature_user",
            "password": "feature123",
            "nick": "验收用户",
            "device_id": "feature-tv-1",
            "device_name": "客厅电视",
        },
    )
    j = reg.json()
    check("注册成功", reg.status_code == 200 and j.get("code") == 0, str(j)[:200])
    check("有默认解析额度的新用户自动授权设备", j.get("device_authorized") is True, str(j)[:200])
    token = j.get("token") or ""
    check("返回用户令牌", token.startswith("app_"), token[:20])

    me = client.get("/api/v1/app/me", headers={"Authorization": "Bearer " + token}).json()
    check("me 返回用户", me.get("code") == 0 and me["user"]["username"] == "feature_user", str(me)[:200])
    check("默认设备配额 3", me["user"]["quota"]["max_devices"] == 3, str(me["user"].get("quota")))
    check("默认每天解析 300 次", me["user"]["parse_quota"]["limit"] == 300 and me["user"]["parse_quota"]["reset"] == "daily", str(me["user"].get("parse_quota")))

    adm = client.post("/admin/api/login", json={"username": "admin", "password": "admin888"}).json()
    h = {"Authorization": "Bearer " + adm["token"]}
    uid = me["user"]["id"]
    client.patch(f"/admin/api/app-users/{uid}", json={"parse_limit": 100, "max_devices": 1}, headers=h)
    match = client.post("/api/v1/app/match", json={"device_id": "feature-tv-1"}).json()["match"]
    bound = client.post("/api/v1/app/bind", headers={"Authorization": "Bearer "+token}, json={"code": match["code"]})
    check("有额度的用户可用匹配码绑定设备", bound.status_code == 200, bound.text[:200])

    second = client.post(
        "/api/v1/app/login",
        json={"username": "feature_user", "password": "feature123", "device_id": "feature-tv-2"},
    ).json()
    check("第二台设备超限 state=limit", second.get("device_state") == "limit", str(second)[:200])
    check("超限时登录仍返回令牌", str(second.get("token") or "").startswith("app_"))

    print("\n[3] 管理员调整配额 / 设备恢复")
    adm = client.post("/admin/api/login", json={"username": "admin", "password": "admin888"}).json()
    h = {"Authorization": "Bearer " + adm["token"]}
    users = client.get("/admin/api/app-users?keyword=feature_user", headers=h).json()
    check("后台能查到服务用户", users.get("total") == 1, str(users)[:200])
    uid = users["items"][0]["id"]

    client.patch(f"/admin/api/app-users/{uid}", json={"max_devices": 2}, headers=h)
    third = client.post(
        "/api/v1/app/login",
        json={"username": "feature_user", "password": "feature123", "device_id": "feature-tv-2"},
    ).json()
    check("配额调整为 2 后可授权第二台", third.get("device_state") == "created", str(third)[:200])
    token = third.get("token") or token

    devices = client.get("/admin/api/app-devices?keyword=feature_user", headers=h).json()
    check("后台设备列表 >= 2", devices.get("total", 0) >= 2, str(devices)[:200])

    print("\n[4] 解析缓存")
    body = {
        "share_text": "https://v.qq.com/x/cover/mzc00200x9k2q7f/mzc00200x9k2q7f.html",
        "defn": "shd",
    }
    first = client.post("/api/v1/parse/link", json=body, headers=h).json()
    check("首次解析成功", first.get("code") == 0, str(first)[:200])
    check("首次解析未命中缓存", first.get("cached") is False)
    check("返回 expire_in", first.get("expire_in") == STREAM_URL_TTL, str(first.get("expire_in")))

    second_parse = client.post("/api/v1/parse/link", json=body, headers=h).json()
    check("再次解析命中缓存", second_parse.get("cached") is True, str(second_parse)[:200])
    check("缓存带 expires_in", (second_parse.get("cache") or {}).get("expires_in", 0) > 0, str(second_parse.get("cache")))
    expected_cache_ttl = min(PARSE_CACHE_TTL, max(0, STREAM_URL_TTL - PARSE_CACHE_SAFETY))
    check(
        "缓存到期 = min(4h, 链接有效期-安全余量)",
        (second_parse.get("cache") or {}).get("expires_in") == expected_cache_ttl,
        f"got={(second_parse.get('cache') or {}).get('expires_in')} expected={expected_cache_ttl}",
    )
    check(
        "缓存期限不超过链接 TTL",
        (second_parse.get("cache") or {}).get("expires_in", 99999) <= STREAM_URL_TTL,
        str(second_parse.get("cache")),
    )

    forced = client.post("/api/v1/parse/link", json={**body, "force": True}, headers=h).json()
    check("force=true 绕过缓存", forced.get("cached") is False, str(forced)[:200])

    cache_list = client.get("/admin/api/parse-cache", headers=h).json()
    check("缓存列表有有效记录", cache_list["stats"]["active"] >= 1, str(cache_list.get("stats"))[:200])
    check("缓存命中次数已累计", cache_list["stats"]["hits"] >= 1, str(cache_list.get("stats"))[:200])

    print("\n[5] 网关用户令牌 + 设备鉴权")
    gh = {"Authorization": "Bearer " + token, "X-Device-Id": "feature-tv-1"}
    g1 = client.post("/api/v1/gateway/vinfo", json={"vid": "mzc00200x9k2q7f", "defn": "shd"}, headers=gh)
    check("用户令牌可调用网关", g1.status_code == 200 and g1.json().get("code") == 0, g1.text[:300])
    check("网关首次未命中缓存", g1.json().get("cached") is False, g1.text[:200])
    g2 = client.post("/api/v1/gateway/vinfo", json={"vid": "mzc00200x9k2q7f", "defn": "shd"}, headers=gh)
    check("网关第二次命中缓存", g2.json().get("cached") is True, g2.text[:200])
    check("网关缓存命中 trace", (g2.json().get("trace") or {}).get("cache") == "hit", g2.text[:200])
    check("响应头 X-Auth-Kind=user", g2.headers.get("x-auth-kind") == "user", str(dict(g2.headers))[:200])

    print("\n[5.0] cKey / vkey 归属")
    ck = client.post(
        "/api/v1/gateway/vinfo",
        json={"vid": "i0032qxbi2v", "defn": "shd", "force": True, "cKey": "CLIENT_SUPPLIED_CKEY"},
        headers={**h, "X-Client-Type": "tv"},
    ).json()
    check("客户端 cKey 默认被忽略", ck.get("code") == 0, str(ck)[:250])
    check("ckey_source=pool", (ck.get("trace") or {}).get("ckey_source") == "pool", str(ck.get("trace"))[:250])
    check("vkey_source=upstream", (ck.get("trace") or {}).get("vkey_source") == "upstream", str(ck.get("trace"))[:250])

    bad = client.post(
        "/api/v1/gateway/vinfo",
        json={"vid": "mzc00200x9k2q7f", "defn": "shd"},
        headers={"Authorization": "Bearer " + token, "X-Device-Id": "un-authorized"},
    )
    check("未授权设备被网关拒绝", bad.status_code == 401 and bad.json().get("code") == 40102, bad.text[:200])

    print("\n[5.1] TV / 手机格式自动转换")
    tv_json = client.post(
        "/api/v1/gateway/vinfo",
        json={"vid": "i0032qxbi2v", "defn": "shd"},
        headers={**h, "X-Client-Type": "tv"},
    )
    tj = tv_json.json()
    check("TV 默认返回 TV JSON", tv_json.status_code == 200 and tj.get("client_type") == "tv", tv_json.text[:200])
    check("TV JSON 带 vkey", bool((tj.get("data") or {}).get("vkey")), tv_json.text[:300])

    tv_xml = client.post(
        "/api/v1/gateway/vinfo",
        json={"vid": "i0032qxbi2v", "defn": "shd"},
        headers={**h, "X-Client-Type": "tv"},
        params={"otype": "xml"},
    )
    check("TV otype=xml 返回 XML", tv_xml.status_code == 200 and "application/xml" in tv_xml.headers.get("content-type", ""), tv_xml.text[:200])
    try:
        root = ET.fromstring(tv_xml.text)
        check("XML 含 vl/vi", root.find(".//vl/vi") is not None)
        check("XML 含 ul/ui/url", root.find(".//ul/ui/url") is not None, tv_xml.text[:300])
        check("XML 含 fn/fvkey/ct", all(root.find(".//" + k) is not None for k in ("fn", "fvkey", "ct")), tv_xml.text[:300])
        base = (root.findtext(".//ul/ui/url") or "")
        check("TV base 以 / 结尾", base.endswith("/"), base)
    except Exception as exc:  # noqa: BLE001
        check("XML 可解析", False, str(exc))

    ua_tv = client.post(
        "/api/v1/gateway/vinfo",
        json={"vid": "i0032qxbi2v", "defn": "shd"},
        headers={**h, "User-Agent": "qqlive4Android/20.5.0.1015"},
    )
    check("TV UA 自动识别为 tv", (ua_tv.json() or {}).get("client_type") == "tv", ua_tv.text[:200])

    print("\n[6] 解绑设备 / 清理缓存")
    delr = client.delete("/api/v1/app/devices/feature-tv-1", headers={"Authorization": "Bearer " + token}).json()
    check("用户可解绑设备", delr.get("code") == 0, str(delr)[:200])
    after = client.post(
        "/api/v1/gateway/vinfo",
        json={"vid": "mzc00200x9k2q7f", "defn": "shd"},
        headers=gh,
    )
    check("解绑后网关拒绝", after.status_code == 401 and after.json().get("code") == 40102, after.text[:200])

    purge = client.post("/admin/api/parse-cache/purge", json={"expired_only": True}, headers=h).json()
    check("清理过期缓存接口可用", purge.get("code") == 0, str(purge)[:200])
    clear = client.post("/admin/api/parse-cache/purge", json={"expired_only": False}, headers=h).json()
    check("清空全部缓存接口可用", clear.get("code") == 0, str(clear)[:200])

    print(f"\n通过 {OK} 项，失败 {FAIL} 项")
    if FAIL == 0:
        print("ALL PASSED")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
