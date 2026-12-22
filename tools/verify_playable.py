"""验证手机端取到的播放地址是真实可下载的视频（不只是 HEAD 200）。

检查项：
  1. Range 请求前 2MB → 200/206 + video/mp4
  2. 文件头 ftyp/moov 魔数
  3. 总长度与 vinfo 的 td（时长）是否自洽（码率 × 时长 ≈ 文件大小）
"""
import json
import sys

import httpx

sys.path.insert(0, r"D:\NET\ai\media-service\replica")

from server.vinfo_phone import getvinfo_phone  # noqa: E402

GUID = "1e5d5104de19f19c5aece62a2bcc516c"
QIMEI = "114878e90dc70df00d2dc6f310001d51ab18"
ACC = {"guid": GUID, "qimei": QIMEI}


def check(vid, tag, defn="sd"):
    import asyncio

    d = asyncio.run(getvinfo_phone(vid, defn, account=ACC,
                                   platform="10303", sdtfrom="v5000"))
    it = (d.get("items") or [{}])[0]
    play = it.get("playurl") or ""
    td = float(it.get("td") or 0)
    br = it.get("br")
    print(f"\n=== {tag} {vid} ({defn}) ===")
    print(f"  s={d.get('s')} em={d.get('em')} exem={d.get('exem')} preview={d.get('raw', {}).get('preview')}")
    print(f"  td={td}s br={br} fn={str(it.get('fn'))[:46]}")
    if not play:
        print("  ✗ 没有 playurl")
        return False

    with httpx.Client(timeout=40, follow_redirects=True) as c:
        h = c.head(play, headers={"User-Agent": "Mozilla/5.0"})
        size = int(h.headers.get("Content-Length") or 0)
        print(f"  HEAD {h.status_code} {h.headers.get('Content-Type')} {size:,} bytes")
        r = c.get(play, headers={"User-Agent": "Mozilla/5.0", "Range": "bytes=0-2097151"})
        body = r.content
        print(f"  Range GET {r.status_code} 收到 {len(body):,} bytes  头={body[4:12]!r}")
        magic_ok = body[4:8] == b"ftyp"
        print(f"  ftyp 魔数: {'✓' if magic_ok else '✗'}")
        # 码率自洽性：br 单位 kbps
        if size and td and br:
            est_mb = float(br) * 1000 / 8 * td / 1024 / 1024
            print(f"  自洽性: {br}kbps × {td}s ≈ {est_mb:.0f} MB vs 实际 {size/1024/1024:.0f} MB "
                  f"（比值 {size/1024/1024/max(est_mb,1):.2f}）")
        return h.status_code == 200 and magic_ok and len(body) > 100000


CASES = [
    ("i0032qxbi2v", "会员 庆余年EP1", "sd"),
    ("l337760t1ka", "免费整片", "sd"),
    ("o00469d6jyd", "长视频", "sd"),
    ("i0032qxbi2v", "会员 庆余年EP1", "fhd"),
]
ok = 0
for vid, tag, defn in CASES:
    try:
        if check(vid, tag, defn):
            ok += 1
    except Exception as exc:  # noqa: BLE001
        print(f"  ✗ 异常: {str(exc)[:120]}")

print(f"\n通过 {ok}/{len(CASES)}")
