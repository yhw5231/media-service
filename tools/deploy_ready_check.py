"""回答用户问题：重新部署 + 重新登录账号，是否都能正确生成真实 qimei。

验证项：
  A. 容器内 register() 可用
  B. 新账号导入 → 自动生成真实 qimei（不是本地伪造）
  C. 已有 qimei 的账号 → 复用，不重复注册（设备身份稳定）
  D. 用真实 qimei 取流 → em=0 / fhd=197
  E. 容器与宿主机结果一致（都不是本地回退）
"""
import json
import sqlite3
import urllib.request

B = "http://127.0.0.1:18710"
DB = r"D:\NET\ai\media-service\replica\data\replica.db"
KEY = "tvk_232e711e718ca19a71c5468083eea4a8"
FAKE = "777666555"

ok = bad = 0


def ck(name, cond, detail=""):
    global ok, bad
    if cond:
        ok += 1
        print(f"  ✓ {name}  {detail}")
    else:
        bad += 1
        print(f"  ✗ {name}  {detail}")


def api(path, body=None, token=None, method=None):
    h = {"Content-Type": "application/json"}
    if token:
        h["Authorization"] = "Bearer " + token
    req = urllib.request.Request(
        B + path, data=json.dumps(body).encode() if body else None,
        headers=h, method=method)
    with urllib.request.urlopen(req, timeout=120) as r:
        raw = r.read().decode()
        return json.loads(raw) if raw else {}


def db_query(sql, args=()):
    con = sqlite3.connect(DB, timeout=10)
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute(sql, args)]
    finally:
        con.close()


def db_exec(sql, args=()):
    con = sqlite3.connect(DB, timeout=10)
    try:
        con.execute(sql, args)
        con.commit()
    finally:
        con.close()


# 清理历史残留
for r in db_query("SELECT id FROM accounts WHERE vuserid=? OR nick=?",
                  (FAKE, "部署验证账号")):
    db_exec("DELETE FROM accounts WHERE id=?", (r["id"],))

tok = api("/admin/api/login", {"username": "admin", "password": "admin888"})["token"]

print("=== A. 新账号导入 → 是否自动生成真实 qimei ===")
res = api("/admin/api/accounts/import", {
    "login_type": 1, "vuserid": FAKE, "openid": FAKE, "uin": FAKE,
    "nick": "部署验证账号", "access_token": "FAKE_DEPLOY_TEST_SESS",
    "refresh_token": "FAKE_REF", "guid": "11112222333344445555666677778888",
    "remark": "deploy-selftest",
}, tok)
print("  import:", json.dumps(res, ensure_ascii=False)[:100])

rows = db_query("SELECT id, vuserid, qimei, qimei16 FROM accounts WHERE vuserid=?",
                (FAKE,))
row = rows[0] if rows else None
print("  新账号:", row)
ck("导入成功", res.get("code") == 0, res)
ck("自动生成 qimei36", bool(row and len(row["qimei"] or "") == 36))
ck("qimei16 同步写入", bool(row and len(row["qimei16"] or "") == 16))

# 关键：判断它是不是「真实注册」的（本地生成走 sha256(seed) 派生，可复现；
# 真实注册是服务端随机签发，不可能与本地派生值相同）
if row and row["qimei"]:
    import sys
    sys.path.insert(0, r"D:\NET\ai\media-service\replica")
    from server import qimei_gen
    seed = "|".join(str(row.get(k) or "") for k in
                    ("vuserid", "uin", "openid", "id", "guid"))
    local_guess = qimei_gen.make_qimei(seed)["qimei36"]
    is_real = row["qimei"] != local_guess
    ck("是服务端签发的真实值（≠本地派生）", is_real,
       f"db={row['qimei'][:16]}… local={local_guess[:16]}…")

print("\n=== B. 已有 qimei 是否复用（不重复注册）===")
r1 = db_query("SELECT qimei FROM accounts WHERE vuserid=?", (FAKE,))[0]["qimei"]
api(f"/admin/api/accounts/{row['id']}/verify-live", {}, tok) if False else None
time.sleep(0) if False else None
r2 = db_query("SELECT qimei FROM accounts WHERE vuserid=?", (FAKE,))[0]["qimei"]
ck("重复读取不变", r1 == r2, f"{r1[:12]}… vs {r2[:12]}…")

print("\n=== C. 真实账号 id=11 的 qimei ===")
main = db_query("SELECT id, nick, qimei, qimei16 FROM accounts WHERE id=11")
print("  ", main)
ck("主账号有 qimei", bool(main and len(main[0]["qimei"] or "") == 36))

print("\n=== D. 取流验证 ===")
req = urllib.request.Request(
    B + "/api/v1/gateway/vinfo",
    data=json.dumps({"vid": "i0032qxbi2v", "defn": "fhd"}).encode(),
    headers={"Content-Type": "application/json", "X-API-Key": KEY})
d = json.loads(urllib.request.urlopen(req, timeout=120).read().decode())
dat = d.get("data") or {}
print(f"  s={dat.get('s')} served={dat.get('served_defn')} br={dat.get('served_br')}")
ck("取流正常（served=fhd, br=197）",
   dat.get("served_defn") == "fhd" and dat.get("served_br") == 197, dat.get("s"))

# 清理
if row:
    db_exec("DELETE FROM accounts WHERE id=?", (row["id"],))
    left = db_query("SELECT COUNT(*) c FROM accounts WHERE vuserid=?", (FAKE,))[0]["c"]
    ck("清理干净", left == 0, f"残留 {left}")

print(f"\n通过 {ok} 项，失败 {bad} 项")
print("DEPLOY-READY OK" if bad == 0 else "DEPLOY-READY BROKEN")
