"""查看账号池现状 + 备份数据库。"""
import os
import shutil
import sqlite3
import time

DB = r"D:\NET\ai\media-service\replica\data\replica.db"
BAK_DIR = r"D:\NET\ai\media-service\temp\backup\_backup"
os.makedirs(BAK_DIR, exist_ok=True)
bak = os.path.join(BAK_DIR, "replica_%s.db" % time.strftime("%Y%m%d_%H%M%S"))
shutil.copy2(DB, bak)
print("已备份 ->", bak, f"({os.path.getsize(bak)//1024} KB)\n")

con = sqlite3.connect(DB, timeout=10)
con.row_factory = sqlite3.Row
rows = con.execute("SELECT * FROM accounts ORDER BY id").fetchall()
print(f"共 {len(rows)} 个账号\n")
print(f"{'id':<3} {'source':<12} {'vuserid':<14} {'uin':<12} {'nick':<14} "
      f"{'avatar':<26} {'vip':<4} {'st':<3} {'health':<6} {'rl':<4} remark")
print("-" * 150)
for r in rows:
    d = dict(r)
    av = str(d.get("avatar") or "")
    print(f"{d['id']:<3} {str(d.get('source') or '')[:11]:<12} "
          f"{str(d.get('vuserid') or '')[:13]:<14} {str(d.get('uin') or '')[:11]:<12} "
          f"{str(d.get('nick') or '')[:13]:<14} {av[:25]:<26} "
          f"{d.get('vip_type') or 0:<4} {d.get('status'):<3} {d.get('health'):<6} "
          f"{len(str(d.get('refresh_token') or '')):<4} {str(d.get('remark') or '')[:40]}")

# 按 vuserid 分组，看哪些是同一账号
print("\n=== 按 vuserid 分组 ===")
from collections import defaultdict
g = defaultdict(list)
for r in rows:
    g[str(dict(r).get("vuserid") or "")].append(dict(r)["id"])
for k, v in g.items():
    print(f"  vuserid={k[:20]:<22} -> ids {v}")
con.close()