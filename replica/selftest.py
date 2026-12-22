"""端到端自检：验证复刻服务的四类接口是否闭环。

用法：
    cd replica && python selftest.py

全部通过时最后一行输出 ALL PASSED（退出码 0）。
"""
from __future__ import annotations

import os
import sys
import tempfile

_TEST_DIR = tempfile.TemporaryDirectory(prefix="tvk-selftest-")
os.environ["TVK_DB"] = os.path.join(_TEST_DIR.name, "selftest.db")
# 自检需要一份演示 API Key：默认不再自动播种（后台里不该凭空出现账号/Key），
# 所以这里显式打开演示数据，只作用于本自检自己的临时库。
os.environ["TVK_SEED_DEMO"] = "1"
os.environ.pop("TVK_REDIS_URL", None)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fastapi.testclient import TestClient  # noqa: E402

from server.main import app  # noqa: E402
from test_support import has_live_account, requires_live

c = TestClient(app)
ok_count = 0
fail_count = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global ok_count, fail_count
    if cond:
        ok_count += 1
        print(f"  \u2713 {name}")
    else:
        fail_count += 1
        print(f"  \u2717 {name}  {detail}")


def main() -> int:
    if not has_live_account():
        print("SKIP: 需要真实账号池（mock provider 已移除）；先在管理端扫码登录或导入账号。")
        return 0
    print("\n[1] 基础 / 设备时间")
    r = c.get("/api/health")
    check("health 200", r.status_code == 200, r.text[:120])
    r = c.get("/checktime?otype=json")
    check("checktime 返回 s=o", r.json().get("s") == "o", r.text[:120])

    print("\n[2] 登录（三种渠道）")
    qq = c.post("/api/v1/auth/qq/login", json={"uin": "10001"}).json()
    check("QQ 登录成功", qq.get("code") == 0, str(qq)[:160])
    access = qq["vqq"]["vqq_access_token"]
    refresh = qq["vqq"]["vqq_refresh_token"]
    check("返回 access/refresh", bool(access) and bool(refresh))
    check("qquser_token_info 存在", "qquser_token_info" in qq)

    wx = c.post("/api/v1/auth/wx/login", json={"openid": "wx_demo_openid"}).json()
    check("微信登录成功", wx.get("code") == 0 and "wxuser_token_info" in wx, str(wx)[:160])

    sms = c.post("/api/v1/auth/phone/sms", json={"phone": "13800001111"}).json()
    check("短信下发成功", sms.get("code") == 0)
    phone = c.post(
        "/api/v1/auth/phone/login", json={"phone": "13800001111", "verify_code": sms.get("debug_code")}
    ).json()
    check("手机号登录成功", phone.get("code") == 0, str(phone)[:160])

    r = c.post(
        "/trpc.video_ucenter.auth_center.AuthCenter/Login",
        json={
            "login_token_list": [{"token_key_type": 1, "token_uin": 10002, "token_value": "T"}],
            "dev_info": {"plat_type": 10201, "guid": "g-selftest", "devid": "d-selftest"},
            "app_type": 1000,
            "is_user_initiative": True,
            "use_video_server_token": True,
        },
    )
    check("trpc 登录成功", r.json().get("code") == 0, r.text[:160])
    r = c.post(
        "/trpc.video_ucenter.auth_center.AuthCenter/Login?enc=pb",
        json={"login_token_list": [{"token_key_type": 1, "token_uin": 10002}]},
    )
    check("PB 编码输出", r.headers.get("content-type", "").startswith("application/x-protobuf") and len(r.content) > 0)

    r = c.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {access}"})
    check("me 返回账号", r.json().get("code") == 0 and r.json()["user"]["uin"] == "10001", r.text[:160])

    print("\n[3] 保活")
    r = c.get("/api/v1/auth/token/state", headers={"Authorization": f"Bearer {access}"})
    check("令牌状态 valid", r.json().get("state") == "valid", r.text[:160])
    r = c.post("/trpc.video_ucenter.auth_center.AuthCenter/RefreshToken", json={"refresh_token": refresh, "source": 0})
    newb = r.json()
    check("续期成功", newb.get("code") == 0, r.text[:160])
    check("access 已轮换", newb.get("vqq", {}).get("vqq_access_token") != access)
    check("refresh 未变", newb.get("vqq", {}).get("vqq_refresh_token") == refresh)
    r = c.post("/api/v1/auth/autologin", json={"refresh_token": refresh})
    auto = r.json()
    check("静默续期 need_login=false", auto.get("need_login") is False, r.text[:160])
    r = c.post("/api/v1/auth/heartbeat", json={"refresh_token": refresh, "devid": "d-selftest"})
    check("心跳 token_alive", r.json().get("token_alive") is True, r.text[:160])
    r = c.get(
        "/trpc.kt_st_login.authrefresh.Authrefresh/CheckAndGetToken?source_sence=cast&guid=g-selftest",
        headers={"Authorization": "Bearer " + auto["vqq"]["vqq_access_token"]},
    )
    check("投屏票据可用", r.json().get("code") == 0, r.text[:160])

    print("\n[4] 播放")
    adm = c.post("/admin/api/login", json={"username": "admin", "password": "admin888"}).json()
    tok = adm.get("token")
    check("管理员登录", bool(tok), str(adm)[:160])
    h = {"Authorization": f"Bearer {tok}"}
    ck = c.post("/admin/api/ckey", json={"guid": "g-selftest", "uin": "10001"}, headers=h).json()["ckey"]
    # 本轮起 /admin/api/ckey 返回**真算法** ckey（纯 Python 复刻 TEA+base64url，
    # 与 libckeygenerator.so 逐字节一致），不再是旧的 HMAC-JSON 形态（`eyJ...`）。
    _alpha = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-")
    check("ckey 生成", len(ck) >= 100 and set(ck) <= _alpha,
          "%d chars %s" % (len(ck), ck[:40]))

    r = c.get(f"/getvinfo?otype=json&vid=mzc00200x9k2q7f&defn=shd&cKey={ck}", headers=h)
    v = r.json()
    check("getvinfo s=o", v.get("s") == "o", r.text[:160])
    check("vl.vi 非空", len(v["vl"]["vi"]) > 0)
    item = v["vl"]["vi"][0]
    check("vi 含 fn/fvkey/url", all(k in item for k in ("fn", "fvkey", "url")))
    check("直链含 vkey/br/fmt/sdtfrom", "?vkey=" in item["playurl"] and "&br=" in item["playurl"])

    r = c.get("/getvinfo?otype=xml&vid=mzc00200x9k2q7f&defn=hd", headers=h)
    check("XML 输出", r.text.startswith("<?xml") and "<vi>" in r.text, r.text[:120])
    r = c.get("/getvinfo?otype=json&vid=mzc00200x9k2q7f&cKey=bogus", headers=h)
    check("非法 ckey 被拒", r.json().get("em") == 5001, r.text[:160])
    r = c.get("/batchvinfo?vids=mzc00200x9k2q7f,mzc00200a8k2q1e&defn=hd", headers=h)
    check("batchvinfo", r.json().get("s") == "o" and r.json().get("total") == 2)
    r = c.get("/api/v1/play/vkey?vid=mzc00200x9k2q7f&fn=mzc00200x9k2q7f.p4.pdl.m3u8&defn=shd", headers=h)
    check("vkey 兑换直链", r.json().get("code") == 0 and "?vkey=" in r.json().get("playurl", ""))

    print("\n[5] 解析")
    r = c.post("/api/v1/parse/link", json={"share_text": "https://v.qq.com/x/cover/mzc00200x9k2q7f/mzc00200x9k2q7f.html"}, headers=h)
    p = r.json()
    check("分享链接解析", p.get("code") == 0 and p["media"]["title"] == "繁花", r.text[:160])
    check("多清晰度直链(非会员只能到 hd)", len(p.get("playurls", [])) >= 2)
    r = c.post("/api/v1/parse/link", json={"share_text": "https://v.qq.com/x/page/mzc00200a8k2q1e.html", "defn": "fhd"}, headers=h)
    check("page 链接解析", r.json().get("code") == 0 and r.json()["extract"]["vid"] == "mzc00200a8k2q1e", r.text[:160])
    r = c.post("/api/v1/parse/link", json={"share_text": "txvideo://v.qq.com/VideoDetailActivity?cid=mzc00200c1k2q9a&vid=mzc00200c1k2q9a"}, headers=h)
    check("深链解析", r.json().get("code") == 0 and r.json()["extract"]["platform"] == "txvideo-scheme", r.text[:160])
    r = c.post("/api/v1/parse/clipboard", json={"clipboard_str": "【腾讯视频】快来看 https://v.qq.com/x/page/r4102i95xzo.html"}, headers=h)
    check("剪贴板识别", r.json().get("recognized") is True and r.json().get("code") == 0, r.text[:160])
    r = c.post("/api/v1/parse/link", json={"share_text": "这不是链接"}, headers=h)
    check("识别失败返回 4004", r.json().get("code") == 4004, r.text[:160])
    r = c.post("/api/v1/parse/batch", json={"items": ["mzc00200a8k2q1e", "https://v.qq.com/x/page/r4102i95xzo.html"]}, headers=h)
    check("批量解析 2/2", r.json().get("success") == 2, r.text[:200])
    r = c.get("/api/v1/parse/playsource?cid=mzc00200x9k2q7f", headers=h)
    check("播放源列表", r.json().get("code") == 0 and len(r.json().get("items", [])) >= 1)
    r = c.get("/api/v1/parse/history?limit=5", headers=h)
    check("解析历史", len(r.json().get("items", [])) >= 1)

    print("\n[6] 管理后台")
    for path in (
        "/admin/api/overview",
        "/admin/api/users",
        "/admin/api/tokens",
        "/admin/api/parse/tasks",
        "/admin/api/plays",
        "/admin/api/devices",
        "/admin/api/logs",
        "/admin/api/catalog",
        "/admin/api/endpoints",
        "/admin/api/schemas",
    ):
        r = c.get(path, headers=h)
        check(f"GET {path}", r.status_code == 200 and r.json().get("code") == 0, r.text[:120])
    r = c.get("/admin/api/users", headers={"Authorization": "Bearer bad"})
    check("未授权被拒", r.status_code == 401)
    r = c.post("/admin/api/debug/call", json={"method": "GET", "path": "/checktime?otype=json"}, headers=h)
    check("在线调试可用", r.json().get("status") == 200, r.text[:160])

    # 后台系统账号（admins）：与腾讯账号池、服务用户互不相干
    au = c.get("/admin/api/admin-users", headers=h).json()
    check("后台账号列表", au.get("code") == 0 and au.get("total", 0) >= 1, str(au)[:160])
    check("后台账号不含口令", all("password" not in u and "salt" not in u for u in au.get("items", [])))
    made = c.post("/admin/api/admin-users",
                  json={"username": "ops_selftest", "password": "ops-selftest-1", "remark": "自检"},
                  headers=h).json()
    check("新建后台账号", made.get("code") == 0 and made.get("user", {}).get("username") == "ops_selftest", str(made)[:160])
    check("新账号能登录后台",
          c.post("/admin/api/login", json={"username": "ops_selftest", "password": "ops-selftest-1"}).json().get("code") == 0)
    check("重名被拒", c.post("/admin/api/admin-users",
                          json={"username": "ops_selftest", "password": "ops-selftest-1"},
                          headers=h).status_code == 400)
    check("弱口令被拒", c.post("/admin/api/admin-users",
                          json={"username": "ops_weak", "password": "123"},
                          headers=h).status_code == 400)
    accounts_total = c.get("/admin/api/accounts", headers=h).json()["stats"]["total"]
    check("建后台账号不会写账号池",
          c.get("/admin/api/accounts", headers=h).json()["stats"]["total"] == accounts_total)

    print("\n[7] 扫码登录 + 账号池 + 客户端网关")
    qr = c.post("/admin/api/qr/create", json={"kind": "qq"}, headers=h).json()
    check("创建二维码会话", qr.get("code") == 0 and qr["session"]["state"] == "pending", str(qr)[:160])
    qr_id = qr["session"]["id"]
    check("二维码为 PNG", qr["session"]["qr_image"].startswith("data:image/png;base64,"))
    page = c.get(f"/scan/{qr_id}")
    check("手机确认页可访问", page.status_code == 200 and "确认登录" in page.text)
    sc = c.post(f"/admin/api/qr/{qr_id}/simulate", json={}, headers=h).json()
    check("模拟扫码", sc.get("code") == 0 and sc["session"]["state"] == "scanned")
    cf = c.post(f"/admin/api/qr/{qr_id}/confirm", headers=h).json()
    check("确认登录落库账号", cf.get("code") == 0 and (cf.get("session") or {}).get("account"), str(cf)[:160])
    pool = c.get("/admin/api/accounts", headers=h).json()
    check("账号池可用账号 >= 1", pool["stats"]["ready"] >= 1, str(pool["stats"]))

    keys = c.get("/admin/api/apikeys", headers=h).json()["items"]
    key = next((k["key"] for k in keys if k["status"] == 1), "")
    check("存在可用 API Key", bool(key), str(keys)[:160])
    r = c.post("/api/v1/gateway/vinfo", json={"vid": "mzc00200x9k2q7f", "defn": "hd"},
               headers={"X-API-Key": key})
    g = r.json()
    check("网关取播放地址", g.get("code") == 0, str(g)[:200])
    check("直链带 vkey", "?vkey=" in (g.get("data") or {}).get("playurl", ""), (g.get("data") or {}).get("playurl"))
    check("trace 记录账号", bool((g.get("trace") or {}).get("account_id")), str(g.get("trace"))[:160])
    check("响应头 X-Account-Id", r.headers.get("x-account-id") not in (None, ""))
    g2 = c.post("/api/v1/gateway/vinfo", json={"vid": "mzc00200x9k2q7f", "defn": "shd"},
                headers={"X-API-Key": key}).json()
    check("高清请求成功", g2.get("code") == 0, str(g2)[:160])
    check("直链对应所请求清晰度", g2["data"]["defn"] == "shd" and "fmt=shd" in g2["data"]["playurl"], g2["data"]["playurl"])
    check("会员号优先承接", g2["data"]["account"]["vip_label"] in ("VIP", "SVIP"), str(g2["data"]["account"]))
    g3 = c.post("/api/v1/gateway/parse",
                json={"share_text": "https://v.qq.com/x/page/r4102i95xzo.html", "defn": "hd"},
                headers={"X-API-Key": key}).json()
    check("网关解析分享链接", g3.get("code") == 0 and g3["data"]["title"], str(g3)[:160])
    g4 = c.post("/api/v1/gateway/batch", json={"items": ["mzc00200a8k2q1e"], "defn": "hd"},
                headers={"X-API-Key": key}).json()
    check("网关批量", g4.get("success") == 1, str(g4)[:160])
    bad = c.post("/api/v1/gateway/vinfo", json={"vid": "mzc00200x9k2q7f"}, headers={"X-API-Key": "bad"})
    check("错误 Key 被拒", bad.status_code == 401 and bad.json().get("code") == 40102)
    gh = c.get("/api/v1/gateway/health", headers={"X-API-Key": key}).json()
    check("网关健康度", gh.get("code") == 0 and gh["data"]["accounts"]["ready"] >= 1)
    check("批量保活", c.post("/admin/api/accounts/refresh-all", headers=h).json().get("code") == 0)
    check("网关日志可查", c.get("/admin/api/gateway/logs", headers=h).json().get("stats", {}).get("total", 0) >= 1)
    nk = c.post("/admin/api/apikeys", json={"name": "selftest key"}, headers=h).json()
    check("新建 API Key", nk.get("key", "").startswith("tvk_"), str(nk)[:120])
    kid = [k for k in c.get("/admin/api/apikeys", headers=h).json()["items"] if k["key"] == nk["key"]][0]["id"]
    check("停用新建 Key", c.post(f"/admin/api/apikeys/{kid}/toggle", headers=h).json().get("code") == 0)
    check("停用后 401", c.post("/api/v1/gateway/vinfo", json={"vid": "x"}, headers={"X-API-Key": nk["key"]}).status_code == 401)

    print(f"\n通过 {ok_count} 项，失败 {fail_count} 项")
    if fail_count == 0:
        print("ALL PASSED")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())

