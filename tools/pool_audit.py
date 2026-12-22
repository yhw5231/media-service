"""检查账号池里现有账号的凭证完整性（有没有 vurefresh）。"""
import sqlite3

DB = r"D:\NET\ai\media-service\replica\data\replica.db"
con = sqlite3.connect(DB)
con.row_factory = sqlite3.Row

rows = con.execute(
    "SELECT id, source, login_type, uin, openid, vuserid, nick, status, health, "
    "length(access_token) al, length(refresh_token) rl, vip_type, is_vip, "
    "expire_at, remark FROM accounts ORDER BY id").fetchall()

print(f"{'id':<3} {'source':<12} {'uin':<12} {'vuserid':<12} {'status':<6} "
      f"{'health':<6} {'vsess':<6} {'vref':<6} {'vip':<4}")
print("-" * 92)
for r in rows:
    print(f"{r['id']:<3} {str(r['source'] or '')[:11]:<12} {str(r['uin'] or '')[:11]:<12} "
          f"{str(r['vuserid'] or '')[:11]:<12} {r['status']:<6} {r['health']:<6} "
          f"{r['al'] or 0:<6} {r['rl'] or 0:<6} {r['vip_type'] or 0:<4}")

print("\n=== 有 vurefresh 的账号 ===")
have = [r for r in rows if (r["rl"] or 0) > 0]
if have:
    for r in have:
        print(f"  id={r['id']} source={r['source']} vuserid={r['vuserid']} "
              f"vref_len={r['rl']} remark={str(r['remark'])[:40]}")
else:
    print("  无")

print("\n=== 关键判定 ===")
print(f"  账号总数: {len(rows)}")
print(f"  有 vusession: {sum(1 for r in rows if (r['al'] or 0) > 0)}")
print(f"  有 vurefresh: {len(have)}")
print(f"  → 若无 vurefresh，账号无法自动保活（每次都要重新扫码）")