"""验证 KMM 登录结果 → 账号池 的落库路径（用假数据，直读库校验）。"""
import json
import sqlite3
import urllib.request

B = "http://127.0.0.1:18710"
DB = r"D:\NET\ai\media-service\replica\data\replica.db"
FAKE = "999000111"


def api(path, body=None, token=None, method=None):
    h = {"Content-Type": "application/json"}
    if token:
        h["Authorization"] = "Bearer " + token
    req = urllib.request.Request(B + path,
                                 data=json.dumps(body).encode() if body else None,
                                 headers=h, method=method)
    with urllib.request.urlopen(req, timeout=20) as r:
        raw = r.read().decode()
        return r.status, (json.loads(raw) if raw else {})


ok = bad = 0


def ck(name, cond, detail=""):
    global ok, bad
    if cond:
        ok += 1
        print(f"  ✓ {name}")
    else:
        bad += 1
        print(f"  ✗ {name}  {str(detail)[:200]}")


tok = api("/admin/api/login", {"username": "admin", "password": "admin888"})[1]["token"]

st, res = api("/admin/api/accounts/import", {
    "login_type": 1, "vuserid": FAKE, "openid": FAKE, "uin": FAKE,
    "nick": "自检-假账号", "avatar": "",
    "access_token": "FAKE_VUSESSION_FOR_SELFTEST",
    "refresh_token": "FAKE_VUREFRESH_FOR_SELFTEST",
    "expire_at": 0, "is_vip": 0, "vip_type": 0,
    "guid": "0123456789abcdef0123456789abcdef",
    "remark": "selftest-only",
}, tok)
print("import:", st, json.dumps(res, ensure_ascii=False)[:160])

con = sqlite3.connect(DB)
con.row_factory = sqlite3.Row
row = con.execute("SELECT id, vuserid, access_token, refresh_token, source "
                  "FROM accounts WHERE vuserid=?", (FAKE,)).fetchone()
print("\n直读库:", {k: (str(row[k])[:28] if k in ("access_token", "refresh_token") else row[k])
                    for k in row.keys()} if row else "(无)")

print("\n[断言]")
ck("导入成功", st == 200 and res.get("code") == 0, res)
ck("vuserid 落库", bool(row and row["vuserid"] == FAKE), row and row["vuserid"])
ck("vusession 落库", bool(row and (row["access_token"] or "").startswith("FAKE_VUSESSION")),
   row and (row["access_token"] or "")[:20])
ck("vurefresh 落库", bool(row and (row["refresh_token"] or "").startswith("FAKE_VUREFRESH")),
   row and (row["refresh_token"] or "")[:20])

# 清理：直接删（API DELETE 受外键影响会 500，这是另一个已知问题）
if row:
    con2 = sqlite3.connect(DB)
    try:
        con2.execute("DELETE FROM accounts WHERE id=?", (row["id"],))
        con2.commit()
    except Exception as exc:  # noqa: BLE001
        print("  清理异常:", str(exc)[:120])
    left = con2.execute("SELECT COUNT(*) FROM accounts WHERE vuserid=?", (FAKE,)).fetchone()[0]
    ck("清理干净", left == 0, f"残留 {left}")

print(f"\n通过 {ok} 项，失败 {bad} 项")
print("IMPORT PATH OK" if bad == 0 else "IMPORT PATH BROKEN")