"""验证高码率 fhd（293）与其他档位的真实分辨率/码率。"""
import asyncio
import json
import sqlite3
import struct
import sys
import urllib.request

sys.path.insert(0, r"D:\NET\ai\media-service\replica")

from server import vinfo_phone  # noqa: E402

con = sqlite3.connect(r"D:\NET\ai\media-service\replica\data\replica.db")
con.row_factory = sqlite3.Row
row = dict(con.execute("SELECT * FROM accounts WHERE id=11").fetchone())


def tkhd_res(url, n=1_200_000):
    req = urllib.request.Request(url, headers={"Range": f"bytes=0-{n}"})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = r.read()
        total = r.headers.get("Content-Range", "")
    # 遍历 moov
    res = []
    def walk(buf, start, end):
        i = start
        while i + 8 <= end:
            size = struct.unpack_from(">I", buf, i)[0]
            typ = buf[i + 4:i + 8]
            hdr = 8
            if size == 1:
                size = struct.unpack_from(">Q", buf, i + 8)[0]
                hdr = 16
            elif size == 0:
                size = end - i
            if size < hdr or i + size > end:
                break
            if typ == b"tkhd":
                ver = buf[i + hdr]
                off = i + hdr + (76 if ver == 0 else 88)
                if off + 8 <= i + size:
                    w, h = struct.unpack_from(">II", buf, off)
                    if w and h:
                        res.append((w >> 16, h >> 16))
            elif typ in (b"moov", b"trak", b"mdia", b"minf", b"stbl"):
                walk(buf, i + hdr, i + size)
            i += size
    walk(data, 0, len(data))
    return res, total


async def main():
    for vid, defns in (("o00469d6jyd", ("shd", "fhd")),
                       ("i0032qxbi2v", ("fhd",))):
        print(f"\n{'='*70}\n=== {vid} ===")
        for defn in defns:
            r = await vinfo_phone.getvinfo_phone(
                vid, defn, account=row, platform="10303", sdtfrom="v5000",
                encrypt_ver="2.0")
            items = r.get("items") or []
            if not items:
                print(f"  {defn}: 无 items")
                continue
            it = items[0]
            url = it.get("playurl")
            fi = ((r.get("raw") or {}).get("fl") or {}).get("fi") or []
            sel = [x for x in fi if x.get("sb") == 1]
            print(f"  defn={defn} br={it.get('br')} "
                  f"选中档={[ (x.get('name'), x.get('br'), x.get('resolution')) for x in sel ]}")
            try:
                res, crange = tkhd_res(url)
                print(f"    tkhd={res}  {crange}")
            except Exception as exc:  # noqa: BLE001
                print("    下载失败:", str(exc)[:100])


asyncio.run(main())