"""用 cryptography 正确解析两张 APK 的签名证书，判断是否腾讯正式证书。"""
import hashlib
import importlib.util
import zipfile

for m in ("cryptography", "asn1crypto"):
    print(m, bool(importlib.util.find_spec(m)))

APKS = {
    "官方包 9.04.90": r"D:\NET\ai\media-service\temp\apk\_apk\TencentVideo_V9.04.90.32548_20563.apk",
    "旧包 9.04.80": r"F:\浏览器下载\APK\腾讯视频-手机.apk",
}

try:
    from cryptography.hazmat.primitives.serialization import pkcs7 as _pkcs7
    HAVE = True
except Exception as exc:  # noqa: BLE001
    HAVE = False
    print("cryptography pkcs7 不可用:", exc)

for label, path in APKS.items():
    print(f"\n=== {label} ===")
    try:
        z = zipfile.ZipFile(path)
    except Exception as exc:  # noqa: BLE001
        print("  打不开:", exc)
        continue
    blocks = [n for n in z.namelist() if n.upper().startswith("META-INF/")
              and n.upper().endswith((".RSA", ".DSA", ".EC"))]
    print("  签名文件:", blocks)
    for n in blocks:
        raw = z.read(n)
        print(f"    {n}  {len(raw)} bytes  head={raw[:8].hex()}")
        if not HAVE:
            continue
        try:
            certs = _pkcs7.load_der_pkcs7_certificates(raw)
        except Exception:
            try:
                from cryptography.hazmat.primitives.serialization import pkcs7
                certs = pkcs7.load_pem_pkcs7_certificates(raw)
            except Exception as exc:  # noqa: BLE001
                print("      解析失败:", str(exc)[:120])
                continue
        for c in certs:
            der = c.public_bytes(__import__("cryptography.hazmat.primitives.serialization",
                                            fromlist=["Encoding"]).Encoding.DER)
            print("      subject:", c.subject.rfc4514_string()[:120])
            print("      issuer :", c.issuer.rfc4514_string()[:120])
            print("      md5(der):", hashlib.md5(der).hexdigest())
            print("      sha256 :", c.fingerprint(
                __import__("cryptography.hazmat.primitives.hashes",
                           fromlist=["SHA256"]).SHA256()).hex()[:32] + "…")
