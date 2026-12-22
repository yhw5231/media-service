"""用真实扫码账号验证：免费内容 / 会员内容 / getvinfo 是否认账号。

账号 5 = TV 扫码登录的真实票据（vip_expire 全 0，即非会员）。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys

os.environ.setdefault("TVK_DB", r"D:\NET\ai\media-service\replica\data\replica.db")
sys.path.insert(0, r"D:\NET\ai\media-service\replica")

import httpx  # noqa: E402

from server import db, vinfo_live  # noqa: E402
from server.ckey_native import make_ckey_phone  # noqa: E402

acc = db.row("SELECT * FROM accounts WHERE source='tv-qrlogin' ORDER BY id DESC LIMIT 1")
print("== 真实账号 ===")
print("id:", acc["id"], "| nick:", acc["nick"], "| vuserid:", acc["vuserid"],
      "| vip_type:", acc["vip_type"], "| guid:", acc["guid"][:16] + "…")
print("access_token:", acc["access_token"][:24] + "…", "| len", len(acc["access_token"]))
print("refresh(vurefresh):", (acc["refresh_token"] or "")[:20] + "…")
print("expire_in:", acc["expire_at"] - db.now())

FREE_VID = "l337760t1ka"      # 整片免费（已验证）
VIP_VID = "i0032qxbi2v"       # 庆余年EP1：preview 180 / td 2687 → 会员内容

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")


async def getinfo(vid, defn="sd", token="", platform="101001"):
    params = {"otype": "json", "vids": vid, "defn": defn, "platform": platform,
              "sdtfrom": "v1010", "appVer": "9.04.80.32490"}
    headers = {"User-Agent": UA, "Referer": "https://v.qq.com/"}
    if token:
        headers["Cookie"] = f"vqq_access_token={token}; vqq_vuserid={acc['vuserid']}"
        headers["Authorization"] = "Bearer " + token
    async with httpx.AsyncClient(timeout=25, follow_redirects=True) as c:
        r = await c.get("https://vv.video.qq.com/getinfo", params=params, headers=headers)
    d = vinfo_live._unwrap(r.text)
    return vinfo_live.normalize(d), d


async def getvinfo_app(vid, defn, token, ckey):
    """模拟手机客户端的 /getvinfo（平台 10201 + ckey + Bearer）。"""
    params = {"otype": "json", "vid": vid, "vids": vid, "defn": defn, "defnswitch": 1,
              "charge": 0, "platform": "10201", "sdtfrom": "v1010",
              "appVer": "9.04.80.32490", "device": 33, "encryptVer": "5.1",
              "guid": acc["guid"], "cKey": ckey}
    headers = {"User-Agent": UA, "Authorization": "Bearer " + token,
               "q-guid": acc["guid"]}
    async with httpx.AsyncClient(timeout=25, follow_redirects=True) as c:
        r = await c.get("https://vv.video.qq.com/getvinfo", params=params, headers=headers)
    return vinfo_live._unwrap(r.text), r.status_code


async def main():
    token = acc["access_token"]

    print("\n== 1) 免费内容：匿名 vs 带账号 ==")
    for tag, tk in (("匿名", ""), ("带账号", token)):
        n, raw = await getinfo(FREE_VID, "sd", tk)
        it = (n.get("items") or [{}])[0]
        print(f"  {tag:6s} em={n.get('em')} s={n.get('s')} defn={it.get('defn')} br={it.get('br')} "
              f"free_full={n.get('free_full')} playurl={'有' if it.get('playurl') else '无'}")

    print("\n== 2) 免费内容请求 1080P(fhd)：看账号能否突破 720P 上限 ==")
    for tag, tk in (("匿名", ""), ("带账号", token)):
        n, raw = await getinfo(FREE_VID, "fhd", tk)
        it = (n.get("items") or [{}])[0]
        print(f"  {tag:6s} em={n.get('em')} defn={it.get('defn')} br={it.get('br')} cname={it.get('cname')}")

    print("\n== 3) 会员内容（庆余年EP1）：非会员账号能拿到什么 ==")
    for defn in ("sd", "hd", "fhd"):
        n, raw = await getinfo(VIP_VID, defn, token)
        it = (n.get("items") or [{}])[0]
        print(f"  defn={defn:4s} em={n.get('em')} preview={n.get('preview')} td={n.get('td')} "
              f"实际={it.get('defn')} br={it.get('br')} playurl={'有' if it.get('playurl') else '无'}")

    print("\n== 4) 客户端 /getvinfo（platform=10201 + native ckey + 真实账号）==")
    ck = make_ckey_phone(acc["guid"], FREE_VID, "10201")
    print("  ckey:", ck[:36] + "…", "len", len(ck))
    raw, st = await getvinfo_app(FREE_VID, "sd", token, ck)
    print("  HTTP", st, "| s=", raw.get("s"), "em=", raw.get("em"), "msg=", str(raw.get("msg"))[:60])
    vi = ((raw.get("vl") or {}).get("vi") or [])
    print("  vi:", len(vi), ("fn=" + str(vi[0].get("fn"))[:50]) if vi else "")


asyncio.run(main())
