"""从 mp4 文件头解析真实时长（mvhd box），验证 preview=2687 是否等于可播时长。

不依赖 ffprobe：直接解析 ISO BMFF 的 moov/mvhd。
码率自洽性：br 单位实测是 KB/s（97MB/2687s≈36 ✓）。
"""
import asyncio
import struct
import sys

import httpx

sys.path.insert(0, r"D:\NET\ai\media-service\replica")

from server.vinfo_phone import getvinfo_phone  # noqa: E402

GUID = "1e5d5104de19f19c5aece62a2bcc516c"
QIMEI = "114878e90dc70df00d2dc6f310001d51ab18"
ACC = {"guid": GUID, "qimei": QIMEI}


def find_box(buf: bytes, name: bytes, start: int = 0) -> tuple[int, int] | None:
    """在 buf 里找 box，返回 (payload_offset, payload_len)。"""
    i = start
    while i + 8 <= len(buf):
        size = struct.unpack(">I", buf[i:i + 4])[0]
        typ = buf[i + 4:i + 8]
        if size == 1 and i + 16 <= len(buf):
            size = struct.unpack(">Q", buf[i + 8:i + 16])[0]
            hdr = 16
        else:
            hdr = 8
        if size < hdr:
            break
        if typ == name:
            return i + hdr, size - hdr
        if typ in (b"moov", b"trak", b"mdia"):
            inner = find_box(buf, name, i + hdr)
            if inner:
                return inner
        i += size
    return None


def mvhd_duration(buf: bytes) -> float:
    box = find_box(buf, b"mvhd")
    if not box:
        return -1
    off, _ = box
    ver = buf[off]
    if ver == 1:
        timescale = struct.unpack(">I", buf[off + 20:off + 24])[0]
        dur = struct.unpack(">Q", buf[off + 24:off + 32])[0]
    else:
        timescale = struct.unpack(">I", buf[off + 12:off + 16])[0]
        dur = struct.unpack(">I", buf[off + 16:off + 20])[0]
    return dur / timescale if timescale else -1


async def check(vid, tag, defn="sd"):
    d = await getvinfo_phone(vid, defn, account=ACC, platform="10303", sdtfrom="v5000")
    it = (d.get("items") or [{}])[0]
    play = it.get("playurl") or ""
    raw = d.get("raw") or {}
    preview = raw.get("preview")
    td = it.get("td")
    print(f"\n=== {tag} {vid} ({defn}) ===")
    print(f"  vinfo: preview={preview} td={td} br={it.get('br')}KB/s")
    if not play:
        print("  ✗ 无 playurl")
        return

    with httpx.Client(timeout=60, follow_redirects=True) as c:
        # moov 通常在文件头或尾。先取头 1MB
        r = c.get(play, headers={"User-Agent": "Mozilla/5.0", "Range": "bytes=0-1048575"})
        dur = mvhd_duration(r.content)
        src = "头1MB"
        if dur < 0:
            h = c.head(play, headers={"User-Agent": "Mozilla/5.0"})
            total = int(h.headers.get("Content-Length") or 0)
            if total > 0:
                start = max(0, total - 1048576)
                r2 = c.get(play, headers={"User-Agent": "Mozilla/5.0",
                                          "Range": f"bytes={start}-{total - 1}"})
                dur = mvhd_duration(r2.content)
                src = "尾1MB"
        size = int(c.head(play, headers={"User-Agent": "Mozilla/5.0"}).headers.get("Content-Length") or 0)
        print(f"  mp4 mvhd 时长 = {dur:.2f}s （取自{src}）  文件 {size/1024/1024:.1f} MB")
        if dur > 0 and td:
            ratio = dur / float(td)
            print(f"  与 td 比值 = {ratio:.4f} → {'✓ 完整视频' if ratio > 0.95 else '✗ 只有片段'}")
        if dur > 0 and size:
            print(f"  实际码率 = {size/1024/dur:.1f} KB/s（vinfo 报 {it.get('br')}）")


async def main():
    await check("i0032qxbi2v", "会员 庆余年EP1", "sd")
    await check("i0032qxbi2v", "会员 庆余年EP1", "fhd")
    await check("l337760t1ka", "免费整片", "sd")


asyncio.run(main())
