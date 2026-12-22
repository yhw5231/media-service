"""查 nick 为什么回滚：看 users 表与 accounts.public()。"""
import sqlite3

DB = r"D:\NET\ai\media-service\replica\data\replica.db"
con = sqlite3.connect(DB, timeout=10)
con.row_factory = sqlite3.Row

print("=== accounts 表 ===")
for r in con.execute("SELECT id, nick, avatar, user_id FROM accounts WHERE id=11"):
    print(" ", dict(r))

print("\n=== users 表 ===")
for r in con.execute("SELECT id, uin, openid, nick, avatar FROM users"):
    print(" ", dict(r))

print("\n=== accounts.public() 源码 ===")
import io
s = io.open(r"D:\NET\ai\media-service\replica\server\accounts.py", encoding="utf-8").read()
i = s.find("def public")
print(s[i:i+900] if i > 0 else "未找到")