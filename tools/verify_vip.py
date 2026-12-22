"""用真实账号验证：VIP 权益到底认不认 + Cookie 传递方式。

疑点：扫码推送里 vip_expire={svip:0,snba:0,nba:0}、vip_infos=""，
      但账号确实是 VIP —— 说明权益信息不在这条推送里，需要单独查。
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

acc = db.row("SELECT * FROM accounts WHERE source='tv-qrlogin' ORDER BY id DESC LIMIT 1")
TOK = acc["access_token"]
VUID = acc["vuserid"]
OPENID = acc["openid"] or ""
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
VIP_VID = "i0032qxbi2v"   # 庆余年EP1（会员）
FREE_VID = "l337760t1ka"

COOKIE_VARIANTS = {
    "无": {},
    "at+vuid": {"vqq_access_token": TOK, "vqq_vuserid": VUID},
    "全量1": {"vqq_access_token": TOK, "vqq_vuserid": VUID,
              "vqq_openid": OPENID, "vqq_vusession": TOK},
    "vusession": {"vqq_vusession": TOK, "vqq_vuserid": VUID},
    "at only": {"vqq_access_token": TOK},
}


async def vip_info_open(cookie: str) -> tuple[int, str]:
    url = "https://tv.video.qq.com/i-tvbin/open/vip_info?version=2.0&format=json"
    async with httpx.AsyncClient(timeout=20, follow_redirects=True) as c:
        r = await c.get(url, headers={"User-Agent": UA, "Cookie": cookie})
    return r.status_code, r.text[:400]


async def vip_info_pay(cookie: str) -> tuple[int, str]:
    url = ("https://tv.video.qq.com/i-tvbin/pay/vip_info?format=json&tv_cgi_ver=2.0"
           "&auto_id=1012&version=10006&platform=10")
    async with httpx.AsyncClient(timeout=20, follow_redirects=True) as c:
        r = await c.get(url, headers={"User-Agent": UA, "Cookie": cookie})
    return r.status_code, r.text[:400]


async def getinfo(vid, defn, cookies):
    params = {"otype": "json", "vids": vid, "defn": defn, "platform": "101001",
              "sdtfrom": "v1010", "appVer": "9.04.80.32490"}
    h = {"User-Agent": UA, "Referer": "https://v.qq.com/"}
    if cookies:
        h["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
    async with httpx.AsyncClient(timeout=25, follow_redirects=True) as c:
        r = await c.get("https://vv.video.qq.com/getinfo", params=params, headers=h)
    n = vinfo_live.normalize(vinfo_live._unwrap(r.text))
    it = (n.get("items") or [{}])[0]
    return n, it


async def main():
    print("== 账号 ==")
    print("id", acc["id"], "| vuserid", VUID, "| openid", OPENID[:20] + "…", "| token", TOK[:16] + "…")

    print("\n== 1) 用不同 Cookie 查 VIP 权益接口 ==")
    for name, ck in COOKIE_VARIANTS.items():
        cookie = "; ".join(f"{k}={v}" for k, v in ck.items())
        st, body = await vip_info_open(cookie)
        print(f"  open/vip_info  [{name:9s}] HTTP {st} {body[:160]}")
        break_ = False
        if name != "无":
            st2, body2 = await vip_info_pay(cookie)
            print(f"  pay/vip_info   [{name:9s}] HTTP {st2} {body2[:160]}")

    print("\n== 2) 会员内容 getinfo：不同 Cookie 对 preview/清晰度的影响 ==")
    for name, ck in COOKIE_VARIANTS.items():
        n, it = await getinfo(VIP_VID, "fhd", ck)
        print(f"  [{name:9s}] em={n.get('em')} preview={n.get('preview')} td={n.get('td')} "
              f"defn={it.get('defn')} br={it.get('br')} cname={it.get('cname')}")

    print("\n== 3) 免费内容对照（确认 Cookie 有效性的另一种方式）==")
    for name in ("无", "全量1"):
        n, it = await getinfo(FREE_VID, "fhd", COOKIE_VARIANTS[name])
        print(f"  [{name:9s}] em={n.get('em')} defn={it.get('defn')} br={it.get('br')} "
              f"cname={it.get('cname')} preview={n.get('preview')} td={n.get('td')}")


asyncio.run(main())
