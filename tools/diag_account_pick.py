"""查网关实际用了哪个账号，并核对各账号的 vip_type / 凭证来源。"""
import json
import sqlite3
import urllib.request

B = "http://127.0.0.1:18710"
KEY = "tvk_232e711e718ca19a71c5468083eea4a8"
DB = r"D:\NET\ai\media-service\replica\data\replica.db"

req = urllib.request.Request(
    B + "/api/v1/gateway/vinfo",
    data=json.dumps({"vid": "i0032qxbi2v", "defn": "fhd"}).encode(),
    headers={"Content-Type": "application/json", "X-API-Key": KEY})
d = json.loads(urllib.request.urlopen(req, timeout=90).read().decode())
tr = d.get("trace") or {}
dat = d.get("data") or {}
print("=== 本次请求 ===")
print("  account_id:", tr.get("account_id"))
print("  strategy  :", tr.get("strategy"))
print("  attempts  :", json.dumps(tr.get("attempts"), ensure_ascii=False)[:200])
print("  served    :", dat.get("served_defn"), dat.get("served_br"))
print("  account   :", json.dumps(dat.get("account"), ensure_ascii=False)[:200])

con = sqlite3.connect(DB, timeout=10)
con.row_factory = sqlite3.Row
print("\n=== 账号池（选号相关字段）===")
for r in con.execute("SELECT id, source, vuserid, vip_type, is_vip, health, status, "
                     "substr(access_token,1,14) tok, length(refresh_token) rl "
                     "FROM accounts ORDER BY id"):
    print(f"  id={r['id']:<3} {str(r['source'] or '')[:10]:<11} "
          f"vuid={str(r['vuserid'] or '')[:12]:<13} vip={r['vip_type']} "
          f"isvip={r['is_vip']} health={r['health']:<4} st={r['status']} "
          f"tok={r['tok']} rl={r['rl']}")
con.close()