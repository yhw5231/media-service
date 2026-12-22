"""分析官方签名 APK：取证书摘要、找真 appid、算 QQ sign、试出二维码。

官方包：D:\\NET\\ai\\TV\\temp\\apk\\_apk\\TencentVideo_V9.04.90.32548_20563.apk
用途：QQ 扫码 `sign = md5(pkgName + "_" + md5(certDER) + "_" + time)`（docs/15 §19）
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import sys
import time
import zipfile

APK = r"D:\NET\ai\media-service\temp\apk\_apk\TencentVideo_V9.04.90.32548_20563.apk"
OLD = r"F:\浏览器下载\APK\腾讯视频-手机.apk"
PKG = "com.tencent.qqlive"


def der_len(b: bytes, i: int) -> tuple[int, int]:
    """读 ASN.1 DER 的 length 字段，返回 (内容长度, 头长度)。"""
    if b[i] < 0x80:
        return b[i], 1
    n = b[i] & 0x7F
    val = int.from_bytes(b[i + 1:i + 1 + n], "big")
    return val, 1 + n


def extract_cert_der(pkcs7: bytes) -> bytes | None:
    """从 PKCS#7 里抠出第一张 X.509 证书的 DER（30 82 ... 30 82 ...）。"""
    for m in re.finditer(rb"\x30\x82", pkcs7):
        i = m.start()
        content, hdr = der_len(pkcs7, i + 2)
        total = 2 + hdr + content
        if i + total > len(pkcs7):
            continue
        cand = pkcs7[i:i + total]
        # X.509 Certificate ::= SEQUENCE { tbsCertificate SEQUENCE, ... }
        if cand[2 + hdr] != 0x30:
            continue
        if b"\x06\x03\x55\x04\x03" not in cand:   # OID 2.5.4.3 CN
            continue
        return cand
    return None


def cert_info(path: str) -> dict:
    z = zipfile.ZipFile(path)
    names = [n for n in z.namelist() if n.upper().startswith("META-INF/")
             and n.upper().endswith((".RSA", ".DSA", ".EC"))]
    out = {"apk": path, "sig_files": names, "certs": [], "dexes": 0, "size_mb": round(0, 1)}
    for n in names:
        raw = z.read(n)
        der = extract_cert_der(raw)
        if not der:
            out["certs"].append({"file": n, "error": "no cert found"})
            continue
        md5 = hashlib.md5(der).hexdigest()
        sha1 = hashlib.sha1(der).hexdigest()
        # 取 CN / O 供人眼确认
        txt = "".join(chr(c) if 32 <= c < 127 else "" for c in der)
        org = re.findall(r"(Tencent|tencent)[A-Za-z ]{0,20}", txt)[:3]
        out["certs"].append({"file": n, "der_len": len(der), "md5": md5, "sha1": sha1,
                             "tencent_hint": org})
    out["dexes"] = len([n for n in z.namelist() if re.match(r"classes\d*\.dex$", n)])
    out["size_mb"] = round(sum(i.file_size for i in z.infolist()) / 1024 / 1024, 1)
    return out


def find_appids(path: str) -> dict:
    """在 dex 里扫 QQ 互联 appid（110xxxxxxx）与微信 appid（wx+16hex）。"""
    z = zipfile.ZipFile(path)
    qq, wx = {}, {}
    for n in z.namelist():
        if not re.match(r"classes\d*\.dex$", n):
            continue
        b = z.read(n)
        for m in re.finditer(rb"110[0-9]{7}", b):
            s = m.group(0).decode()
            qq[s] = qq.get(s, 0) + 1
        for m in re.finditer(rb"wx[0-9a-f]{16}", b):
            s = m.group(0).decode()
            wx[s] = wx.get(s, 0) + 1
    top_qq = sorted(qq.items(), key=lambda kv: -kv[1])[:12]
    top_wx = sorted(wx.items(), key=lambda kv: -kv[1])[:8]
    return {"qq_appid": top_qq, "wx_appid": top_wx,
            "qq_total": len(qq), "wx_total": len(wx)}


def main() -> int:
    print("== 1) 官方包签名 ==")
    info = cert_info(APK)
    print(json.dumps(info, ensure_ascii=False, indent=2)[:1200])

    print("\n== 2) 旧包（我们之前用的）签名对比 ==")
    try:
        old = cert_info(OLD)
        print(json.dumps({"files": old["sig_files"],
                          "certs": [{"md5": c.get("md5"), "file": c.get("file")} for c in old["certs"]]},
                         ensure_ascii=False, indent=2)[:600])
    except Exception as exc:  # noqa: BLE001
        print("  旧包读取失败:", exc)

    print("\n== 3) 官方包里的 appid ==")
    ids = find_appids(APK)
    print("  QQ 候选:", ids["qq_appid"][:8])
    print("  微信候选:", ids["wx_appid"][:5])
    print(f"  去重后 QQ {ids['qq_total']} 个 / 微信 {ids['wx_total']} 个")

    certs = [c for c in info["certs"] if c.get("md5")]
    if certs and ids["qq_appid"]:
        cert_md5 = certs[0]["md5"]
        appid = ids["qq_appid"][0][0]
        ts = int(time.time())
        sign = hashlib.md5(f"{PKG}_{cert_md5}_{ts}".encode()).hexdigest()
        print("\n== 4) 计算的 QQ sign ==")
        print("  pkg   :", PKG)
        print("  cert  :", cert_md5)
        print("  time  :", ts)
        print("  sign  :", sign)
        url = ("https://openmobile.qq.com/oauth2.0/m_authorize?"
               f"client_id={appid}&pf=openmobile_android&sign={sign}&time={ts}"
               "&display=mobile&response_type=token&redirect_uri=auth%3A%2F%2Ftauth.qq.com%2F"
               "&cancel_display=1&switch=1&compat_v=1&style=qr")
        print("\n== 5) 授权页 URL ==")
        print(" ", url[:240])
        open(r"D:\NET\ai\media-service\temp\dumps\tools\_qq_authorize_url.txt", "w", encoding="utf-8").write(url)
        open(r"D:\NET\ai\media-service\temp\evidence\_evidence\official_apk_cert.json", "w", encoding="utf-8").write(
            json.dumps({"cert": info, "appids": ids, "sign": sign, "ts": ts, "url": url},
                       ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
