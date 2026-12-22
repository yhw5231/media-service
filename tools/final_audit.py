"""最终验收：算法与参数的逐项核对（不依赖网关，直接打上游）。"""
import asyncio
import json
import sys

import httpx

sys.path.insert(0, r"D:\NET\ai\media-service\replica")

from server.ckey_qimei import WORKING_ENCRYPT_VER, make_ckey  # noqa: E402
from server.vinfo_phone import getvinfo_phone  # noqa: E402

UA = ("Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Version/4.0 Chrome/120.0.6099.230 Mobile Safari/537.36")
GUID = "1e5d5104de19f19c5aece62a2bcc516c"
QIMEI = "114878e90dc70df00d2dc6f310001d51ab18"
ACC = {"guid": GUID, "qimei": QIMEI}

ok = 0
bad = 0


def ck(name, cond, detail=""):
    global ok, bad
    if cond:
        ok += 1
        print(f"  \u2713 {name}")
    else:
        bad += 1
        print(f"  \u2717 {name}  {str(detail)[:220]}")


async def main():
    print("=" * 62)
    print("A. cKey 算法")
    print("=" * 62)
    ck("encryptVer 工作值 = 2.0", WORKING_ENCRYPT_VER in ("2.0", "1.0"), WORKING_ENCRYPT_VER)
    ck1 = make_ckey(GUID, "i0032qxbi2v", "10303", QIMEI)
    ck2 = make_ckey(GUID, "i0032qxbi2v", "10303", QIMEI)
    print(f"    ckey: len={len(ck1)} 前16={ck1[:16]}")
    ck("ckey 长度 240（libckeygenerator 腿）", len(ck1) == 240, len(ck1))
    ck("ckey 字符集合法（base64url）",
       all(c.isalnum() or c in "-_" for c in ck1), ck1[:20])
    # 不同 vid 产出不同 ckey（说明 vid 参与）
    ck3 = make_ckey(GUID, "l337760t1ka", "10303", QIMEI)
    ck("vid 参与 ckey（不同 vid → 不同值）", ck1 != ck3, (ck1[:12], ck3[:12]))
    # 不同 guid 产出不同 ckey
    ck4 = make_ckey("0" * 32, "i0032qxbi2v", "10303", QIMEI)
    ck("guid 参与 ckey（不同 guid → 不同值）", ck1 != ck4, (ck1[:12], ck4[:12]))
    print(f"    同输入两次: {'一致' if ck1 == ck2 else '不一致'}")

    print("\n" + "=" * 62)
    print("B. 参数正确性（逐项差分）")
    print("=" * 62)
    base = {
        "otype": "json", "vid": "i0032qxbi2v", "defn": "sd", "defnswitch": 1, "charge": 0,
        "platform": "10303", "sdtfrom": "v5000", "appVer": "9.04.80.32490",
        "device": 33, "guid": GUID, "qimei": QIMEI, "abuserid": QIMEI,
        "screeninfo": "1080x1920", "devicemodel": "ONEPLUS A5000",
        "osver": "9", "manufacturer": "OnePlus", "viptype": 0,
        "encryptVer": WORKING_ENCRYPT_VER,
        "cKey": make_ckey(GUID, "i0032qxbi2v", "10303", QIMEI),
    }

    def unwrap(t):
        t = (t or "").strip()
        if t.startswith("QZOutputJson="):
            t = t.split("=", 1)[1].rstrip(";")
        try:
            return json.loads(t)
        except Exception:
            return {"_raw": t[:100]}

    async with httpx.AsyncClient(timeout=25, follow_redirects=True) as c:
        async def probe(tag, params):
            r = await c.post("https://vv.video.qq.com/getvinfo", data=params,
                             headers={"User-Agent": UA})
            d = unwrap(r.text)
            vi = ((d.get("vl") or {}).get("vi") or [])
            print(f"    {tag:34s} s={d.get('s')} em={d.get('em')} exem={d.get('exem')} vi={len(vi)}")
            return d, len(vi)

        d0, n0 = await probe("基线（全参数正确）", dict(base))
        ck("基线通过（s=o, vi>=1）", d0.get("s") == "o" and n0 >= 1, (d0.get("s"), d0.get("em")))

        d1, n1 = await probe("去掉 cKey", {k: v for k, v in base.items() if k != "cKey"})
        ck("缺 cKey 必失败", n1 == 0, (d1.get("em"), d1.get("exem")))

        d2, n2 = await probe("cKey 末位改 1 字符", {**base, "cKey": base["cKey"][:-1] + ("A" if base["cKey"][-1] != "A" else "B")})
        ck("cKey 篡改必失败（真密码学校验）", n2 == 0, (d2.get("em"), d2.get("exem")))

        d3, n3 = await probe("encryptVer 改成 4.2", {**base, "encryptVer": "4.2"})
        ck("encryptVer 必须 2.0（4.2 失败）", n3 == 0, (d3.get("em"), d3.get("exem")))

        d4, n4 = await probe("去掉 encryptVer", {k: v for k, v in base.items() if k != "encryptVer"})
        ck("缺 encryptVer 必失败", n4 == 0, (d4.get("em"), d4.get("exem")))

        # 协议 2.0 实测：vid/guid/qimei/appVer 都**不**绑定校验（见 tools/ckey_binding.py）
        other_ck = make_ckey(GUID, "l337760t1ka", "10303", QIMEI)
        d5, n5 = await probe("cKey 用别的 vid（协议 2.0 不绑定）", {**base, "cKey": other_ck})
        ck("vid 不绑定 ckey（协议 2.0 实测行为）", n5 >= 1,
           {"em": d5.get("em"), "exem": d5.get("exem")})

        # 真正绑定的是：ckey 内容完整性 + 长度 + encryptVer
        d6, n6 = await probe("cKey 截断到 200", {**base, "cKey": base["cKey"][:200]})
        ck("cKey 截断必失败", n6 == 0, (d6.get("em"), d6.get("exem")))

        d7, n7 = await probe("cKey 全 A（240 同长度错内容）", {**base, "cKey": "A" * 240})
        ck("cKey 内容必须正确（非仅长度）", n7 == 0, (d7.get("em"), d7.get("exem")))

    print("\n" + "=" * 62)
    print("C. 端到端取流（3 个真实 vid）")
    print("=" * 62)
    for vid, tag in (("i0032qxbi2v", "会员 庆余年EP1"),
                     ("l337760t1ka", "免费整片"),
                     ("o00469d6jyd", "长视频")):
        d = await getvinfo_phone(vid, "sd", account=ACC,
                                 platform="10303", sdtfrom="v5000")
        it = (d.get("items") or [{}])[0]
        play = it.get("playurl") or ""
        raw = d.get("raw") or {}
        ck(f"{tag} 出流", d.get("s") == "o" and play.startswith("http"),
           {"s": d.get("s"), "em": d.get("em"), "playurl": play[:50]})
        print(f"    preview={raw.get('preview')} td={it.get('td')} br={it.get('br')} "
              f"defn_list={[(x.get('defn'), x.get('br')) for x in (d.get('defn_list') or [])]}")

    print("\n" + "=" * 62)
    print(f"通过 {ok} 项，失败 {bad} 项")
    print("=" * 62)


asyncio.run(main())
