"""设备身份统一自检（离线）。

验证 docs/38 的约束：
  1. make_dev 拒绝 32 位/空 qimei，不再用 guid 截断兜底；
  2. 同一 owner/guid 反复取身份 → guid/qimei 不变；
  3. 导入账号、扫码确认、客户端登录落库的身份与登录 dev_info 是同一组；
  4. 网关取流用的 qimei 就是账号落库的 qimei（不再 md5(guid) 派生）。

用法：
    cd replica && python test_identity.py
全部通过时最后一行 ALL PASSED（退出码 0）。
"""
from __future__ import annotations

import os
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

_TEST_DIR = tempfile.TemporaryDirectory(prefix="tvk-identity-")
os.environ["TVK_DB"] = os.path.join(_TEST_DIR.name, "identity.db")
os.environ["TVK_QIMEI_LOCAL"] = "1"
os.environ.pop("TVK_REDIS_URL", None)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fastapi.testclient import TestClient  # noqa: E402

from server import accounts, db, identity, pipeline, qimei_gen, tvlogin  # noqa: E402
from server.main import app  # noqa: E402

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
    h = {"Authorization": "Bearer " + c.post(
        "/admin/api/login", json={"username": "admin", "password": "admin888"}
    ).json()["token"]}

    print("\n[1] make_dev 不再伪造 qimei")
    guid = identity.new_guid()
    try:
        tvlogin.make_dev(guid, "")
        check("空 qimei 被拒", False)
    except ValueError:
        check("空 qimei 被拒", True)
    try:
        tvlogin.make_dev(guid, guid[:32])
        check("32 位 qimei 被拒", False)
    except ValueError:
        check("32 位 qimei 被拒", True)
    q36 = qimei_gen.make_qimei(guid)["qimei36"]
    dev = tvlogin.make_dev(guid, q36)
    check("36 位 qimei 通过", dev["qimei36"] == q36 and dev["qimei16"] == q36[:16])
    probe = tvlogin.probe_dev(guid)
    check("探针显式空 qimei（不伪造）", probe["qimei36"] == "")

    print("\n[2] identity.ensure 幂等")
    a = identity.ensure(owner="login:1:10001")
    b = identity.ensure(owner="login:1:10001")
    check("同 owner 同 guid", a["guid"] == b["guid"])
    check("qimei 36 位", qimei_gen.valid_qimei36(a["qimei36"]))
    check("devid 与 guid 同源", a["devid"] == "dev_" + a["guid"][:12])
    c1 = identity.ensure(guid=a["guid"])
    check("同 guid 复用", c1["qimei36"] == a["qimei36"])
    try:
        identity.ensure(owner="login:1:10001", guid=identity.new_guid())
        check("同账号换 guid 被拒", False)
    except identity.IdentityError:
        check("同账号换 guid 被拒", True)

    print("\n[3] 导入账号：身份稳定、qimei 合法")
    r = c.post("/admin/api/accounts/import", headers=h, json={
        "access_token": "test_at_import_1",
        "refresh_token": "test_rt_import_1",
        "uin": "160134033",
        "nick": "导入会员",
        "is_vip": 1,
        "vip_type": 1,
    })
    check("导入成功", r.status_code == 200 and r.json().get("code") == 0, r.text[:160])
    items = c.get("/admin/api/accounts", headers=h).json()["items"]
    acc1 = next(i for i in items if i.get("uin") == "160134033")
    check("账号 qimei 36 位", qimei_gen.valid_qimei36(acc1.get("qimei")), str(acc1)[:200])
    check("账号 devid 与 guid 同源", acc1["devid"] == "dev_" + acc1["guid"][:12])
    ident1 = identity.get(acc1["guid"])
    check("身份表已落库", bool(ident1) and ident1["qimei36"] == acc1["qimei"])

    r = c.post("/admin/api/accounts/import", headers=h, json={
        "access_token": "test_at_import_2", "uin": "160134033", "nick": "导入会员",
    })
    check("二次导入成功", r.status_code == 200 and r.json().get("code") == 0, r.text[:160])
    items = c.get("/admin/api/accounts", headers=h).json()["items"]
    same = [i for i in items if i.get("uin") == "160134033" and i.get("guid") == acc1["guid"]]
    check("同账号二次导入复用同一 guid", len(same) >= 2, str([i.get("id") for i in items]))

    print("\n[4] 客户端登录：无 guid/owner 直接 400，不生成新设备")
    r = c.post("/admin/api/accounts/login/qq", headers=h,
               json={"access_token": "fake", "live": False})
    check("缺 guid/owner 返回 400", r.status_code == 400, r.text[:160])

    r = c.post("/admin/api/accounts/login/qq", headers=h,
               json={"access_token": "fake", "openid": "OPENID_IDENT", "live": False})
    check("有 owner 时进入上游 dry-run", r.status_code in (502, 200), r.text[:160])
    i1 = identity.get_by_owner("login:1:OPENID_IDENT")
    check("登录前已创建身份", bool(i1) and qimei_gen.valid_qimei36(i1["qimei36"]), str(i1)[:160])
    c.post("/admin/api/accounts/login/qq", headers=h,
           json={"access_token": "fake", "openid": "OPENID_IDENT", "live": False})
    i2 = identity.get_by_owner("login:1:OPENID_IDENT")
    check("二次登录复用同一身份", i1["guid"] == i2["guid"] and i1["qimei36"] == i2["qimei36"])

    print("\n[5] 扫码确认：重复扫码同一 guid/qimei")
    qr = c.post("/admin/api/qr/create", headers=h, json={"kind": "qq"}).json()["session"]
    c.post(f"/admin/api/qr/{qr['id']}/simulate", headers=h,
           json={"ident": "160134033", "nick": "扫码会员"})
    cf1 = c.post(f"/admin/api/qr/{qr['id']}/confirm", headers=h).json()
    check("确认落库", cf1.get("code") == 0, str(cf1)[:160])
    acc_a = cf1["session"]["account"]
    qr2 = c.post("/admin/api/qr/create", headers=h, json={"kind": "qq"}).json()["session"]
    c.post(f"/admin/api/qr/{qr2['id']}/simulate", headers=h,
           json={"ident": "160134033", "nick": "扫码会员"})
    cf2 = c.post(f"/admin/api/qr/{qr2['id']}/confirm", headers=h).json()
    acc_b = cf2["session"]["account"]
    check("重复扫码复用同一 guid", acc_a["guid"] == acc_b["guid"], f"{acc_a['guid']} vs {acc_b['guid']}")
    check("重复扫码复用同一 qimei", acc_a["qimei"] == acc_b["qimei"])

    print("\n[5.1] 显式换机（force_rebind）")
    new_guid = identity.new_guid()
    r = c.post("/admin/api/accounts/import", headers=h, json={
        "access_token": "test_at_rebind", "uin": "160134033",
        "guid": new_guid, "force_rebind": True, "nick": "换机导入",
    })
    check("换机导入成功", r.status_code == 200 and r.json().get("code") == 0, r.text[:160])
    reb = db.row("SELECT * FROM accounts WHERE guid=?", (new_guid,))
    check("新账号用新 guid", bool(reb) and qimei_gen.valid_qimei36(dict(reb)["qimei"]))
    old = identity.get(acc_a["guid"])
    check("旧身份退役", bool(old) and (old.get("owner") or "").startswith("retired:"), str(old))

    print("\n[6] register_external 用登录身份落库")
    login_ident = identity.ensure(owner="login:1:777888", model="Pixel 8 / Android 14")
    aid, msg = accounts.register_external(
        login_type=1, ident="777888", nick="客户端登录号",
        access_token="test_at_ext_1", refresh_token="test_rt_ext_1",
        source="client-login-qq", identity=login_ident,
    )
    check("external 落库", bool(aid), msg)
    row = dict(accounts.get(aid))
    check("落库 guid == 登录 guid", row["guid"] == login_ident["guid"])
    check("落库 qimei == 登录 qimei", row["qimei"] == login_ident["qimei36"])
    identity.claim(login_ident["guid"], "login:1:OPENID_777")
    check("owner 别名指向同一 guid",
          (identity.get_by_owner("login:1:OPENID_777") or {}).get("guid") == login_ident["guid"])

    print("\n[7] 网关取流身份与账号一致")
    pdev = pipeline.account_device(row)
    check("account_device.guid == 账号 guid", pdev["guid"] == row["guid"])
    check("account_device.qimei == 账号 qimei", pdev["qimei36"] == row["qimei"])
    check("qimei 不再 md5 派生", pdev["qimei36"] != __import__("hashlib").md5(
        row["guid"].encode()).hexdigest()[:36])

    print("\n[8] 老账号 backfill（无网络）")
    legacy_guid = identity.new_guid()
    legacy_q36 = qimei_gen.make_qimei("legacy")["qimei36"]
    db.execute(
        "INSERT INTO accounts(source,login_type,uin,nick,access_token,refresh_token,"
        "expire_at,refresh_expire_at,guid,devid,device_model,platform,sdtfrom,qimei,qimei16,"
        "status,health,created_at) VALUES('manual',1,'999001','老账号','test_at_legacy',"
        "'test_rt_legacy',?,?,?,?,?,?,?,?,?,1,100,?)",
        (db.now() + 3600, db.now() + 86400, legacy_guid, "dev_" + legacy_guid[:12],
         "Old Device", "10201", "v1010", legacy_q36, legacy_q36[:16], db.now()),
    )
    st = identity.backfill_accounts()
    check("backfill 执行", st["created"] >= 1, str(st))
    legacy = identity.get(legacy_guid)
    check("老账号身份补齐", bool(legacy) and legacy["qimei36"] == legacy_q36, str(legacy))
    check("老账号标记 legacy", legacy.get("qimei_source") == "legacy")

    print(f"\n{ok_count} passed, {fail_count} failed")
    if fail_count:
        return 1
    print("ALL PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
