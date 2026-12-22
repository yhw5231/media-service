"""端到端验证 fhd(1080P)：网关出流 → 下载头部 → 解析 moov 看真实分辨率/码率。"""
import json
import struct
import urllib.request

B = "http://127.0.0.1:18710"
KEY = "tvk_232e711e718ca19a71c5468083eea4a8"


def gw(vid, defn):
    req = urllib.request.Request(
        B + "/api/v1/gateway/vinfo",
        data=json.dumps({"vid": vid, "defn": defn}).encode(),
        headers={"Content-Type": "application/json", "X-API-Key": KEY})
    return json.loads(urllib.request.urlopen(req, timeout=90).read().decode())


def fetch_head(url, n=1_500_000):
    req = urllib.request.Request(url, headers={"Range": f"bytes=0-{n}"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.status, r.headers.get("Content-Type"), r.read(), r.headers.get("Content-Range")


def parse_mvhd_boxes(data: bytes):
    """在 moov 里找 tkhd（含宽高）与 mvhd（时长/码率参考）。"""
    info = {"ftyp": data[4:12] if len(data) > 12 else b"", "mvhd": None,
            "tkhd": [], "mdhd": [], "stsd": []}

    def walk(buf, start, end, depth=0):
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
            if typ == b"mvhd":
                ver = buf[i + hdr]
                if ver == 0:
                    ts, dur = struct.unpack_from(">II", buf, i + hdr + 12)
                else:
                    ts, dur = struct.unpack_from(">IQ", buf, i + hdr + 20)
                info["mvhd"] = {"timescale": ts, "duration": dur,
                                "seconds": round(dur / ts, 2) if ts else None}
            elif typ == b"tkhd":
                ver = buf[i + hdr]
                off = i + hdr + (76 if ver == 0 else 88)
                if off + 8 <= i + size:
                    w, h = struct.unpack_from(">II", buf, off)
                    if w and h:
                        info["tkhd"].append({"w": w >> 16, "h": h >> 16})
            elif typ in (b"moov", b"trak", b"mdia", b"minf", b"stbl"):
                walk(buf, i + hdr, i + size, depth + 1)
            elif typ == b"mdhd":
                ver = buf[i + hdr]
                if ver == 0:
                    ts, dur = struct.unpack_from(">II", buf, i + hdr + 12)
                else:
                    ts, dur = struct.unpack_from(">IQ", buf, i + hdr + 20)
                info["mdhd"].append({"timescale": ts, "duration": dur})
            elif typ in (b"avc1", b"hvc1", b"hev1", b"mp4v"):
                w, h = struct.unpack_from(">HH", buf, i + hdr + 24)
                info["stsd"].append({"codec": typ.decode(), "w": w, "h": h})
            i += size

    walk(data, 0, len(data))
    return info


for defn in ("shd", "fhd"):
    print(f"\n{'='*66}\n=== {defn} ===")
    d = gw("i0032qxbi2v", defn)
    dat = d.get("data") or {}
    url = dat.get("playurl")
    print(f"  s={dat.get('s')} defn={dat.get('defn')} br={dat.get('br')} "
          f"preview={dat.get('preview')} duration={dat.get('duration')}")
    dl = [(x.get("defn"), x.get("br"), x.get("sb"), x.get("lmt"))
          for x in (dat.get("defn_list") or [])]
    print(f"  fl={dl}")
    if not url:
        print("  无 playurl")
        continue
    print(f"  url={url[:90]}…")
    try:
        st, ct, head, crange = fetch_head(url)
        print(f"  HTTP {st}  {ct}  {len(head)} 字节  Range={crange}")
        if st == 206 or len(head) > 100000:
            info = parse_mvhd_boxes(head)
            print(f"  ftyp={info['ftyp']!r}")
            print(f"  mvhd={info['mvhd']}")
            print(f"  tkhd={info['tkhd']}")
            print(f"  stsd={info['stsd']}")
    except Exception as exc:  # noqa: BLE001
        print("  下载失败:", str(exc)[:120])