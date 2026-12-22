"""`vskey` 的**纯 Python** 来源：解 APK 内置的 `vsAppkey`（RSA-3072 密文）。

背景（docs/40 §5.4、docs/41 §5.3）：
  * 手机上 `CKeyFacade.init(ctx, appId, vsAppkey)` → `com.tencent.qimei.bb.c` 做
    `Base64.decode → RSA 公钥解密 → Properties.load → props["vskey"]`；
  * RSA 公钥（3072 bit / e=65537）**内联在 `classes31/.../qimei/bb/c.smali`**；
  * `vsAppkey` 是 APK 常量（`"<vvAppkey>|<vsAppkey>"` 的第二段，384 字节 RSA 密文）。

本模块只用标准库：`pow(c, e, n)` + PKCS#1 v1.5 去填充 + `Properties` 解析。
密文/公钥都可以用环境变量覆盖（便于换版本或从仓库中剥离）：

    TVK_VSAPPKEY_10303   / TVK_VSAPPKEY_10503   —— 覆盖对应平台的 base64 密文
    TVK_VSAPPKEY_FILE                            —— 覆盖文件：每行 "<platform> <base64>"
    TVK_VSKEY_DISABLE=1                          —— 完全禁用（返回 None）
"""
from __future__ import annotations

import base64
import os
import threading

#: APK 内置的 RSA 公钥（X.509 SubjectPublicKeyInfo, base64）
RSA_PUBKEY_B64 = (
    "MIIBojANBgkqhkiG9w0BAQEFAAOCAY8AMIIBigKCAYEAvrKogXQuH0o0JcHsLKnEqr74NTWwI4Z65kTg0/z"
    "/O5dYTWbU5VgZUMWm110wCIdzozx/x4jiCPX0Ya/casUF6wpWXGoMV93qWB2p4EPBmxjSNLxjxPgTWfOyMt"
    "4v1ELHy9OTsFfFqbPQ1wSkSLQEn7J+0ZSGxZZXsUmkvuUJwd/PwVu79CjrCVSZsgnmqcplKvbVqYT8B8zBq"
    "nz3lIcBeMINWYu4id6MggiREGc07jw/VRYcu/Y8E8UKkRfa+bxPSzBaMLWRzGxXHLhrgHFDhBdINOXJit0A"
    "4AhJ0AckMsEcFUSE2WFW5F8a8gam/ZD7nj5tnyVM034qggV+W9PyhS3B6BRgIkFHkNr0y4zbw+RQDCSkGGq"
    "VBCHOWFhNR+olWimhhwaxWK4DMRVHlOyI/PE9/Kp0Xud7UM65r/jLgMG39Oz7ipfeqa4SrTYaBemYWv9YQ0"
    "9a7Tn5unIb0nxmLHobTQBngbKoqcXGm56toYWhG+LQfcSjOaTbQ3fPSDFBAgMBAAE="
)

#: APK 内置的两条 `vsAppkey`（base64, 各 384 字节 RSA-3072 密文）——仅本地研究用
VSAPPKEY = {
    # platform=10303 / sdtfrom=v5000（手机端主力）
    "10303": (
        "keL/vuteYGPFlByJ42ChL5I5DiNl/wfjaFxTeu9wn97/iZFzFjAv/6UyVd6VUSDAv+MjBtmdEzEG"
        "68xK4bijvYTr0UL6ZMUsLXVm5krPsOvAoHNhrEhLTBa04p2w11iKthu4x1xbo4FSyY6vVTBiLPEv"
        "9RLLDREQx80W9kRe/VnzMYVWx5/nOg166Jx0oINOz5OHERxfk/lNg3BL8OR0htW+/wjfEJ3p8bkB"
        "/DMU7jR5kjhV3wDzzWcauo0DiWOIVdKM+zIlQIF6U5PG07cnxh/tO86TP5qOxIZxWFfX1golSVaV"
        "fJmIPSfE4VUTZYuXRgpnelTzEZU2MpYOTJSTJFBbSD/FPZ5/cmnml2o71h6PIt1pp6oF5s6twYSN"
        "UA+iyfbb3NB+A+qImlmFp0+OmGHmcQQPHwBoFA6ah9o6oWjiCfgY9Cv0dbcMV6osQpHutbgaugJy"
        "1KjZ4iPewmNkZC0s92i+ufpu0Veq3oHWlf++2HjWFjaCESoJ7W0LPVFA"
    ),
    # platform=10503 / sdtfrom=v6133
    "10503": (
        "uT/zCnP+No0EvqGQqtYNHpklzdLNWqHWTQxido28/475lroiao7xldprbUCRF8HkNNB64hr3ziCq"
        "8ZFsadfflX6M2H5q6y1XmxWWaFcYfcb+Hbd5BYlBOCFABosGVGr05aUWMG00rt0YWttv1U5s61Ak"
        "Osz47DYx9kxev3STDksAgJU6ukHEO0xBo3++5BgnHXK1Sb7MnB4SlExfyRY5Xo0eoSlDFDYYlyve"
        "bld2Ni9sSI0k7xsVr94x4FTDRhd/rcf9QUiPQop1cYDxnWviA46ze+w+S3nXLmI61/jC5kLoLy7S"
        "VXyNLQSY14HVdj7jxwcu0mcT58Wfrvo9uulSOQ1ZUAzECYpUknG4XGkiVQnsOx8LmSrZbLqx8HpT"
        "pEtO92ysZCl8lzn+Twi2UhkNzh6zRatebYhRoMg2PQSVNrN9+VVZDS/gnnk1LWE9mxZaxRsfhaTp"
        "pF9N4Ix0q4QZtfmsjJ3V/5kI3AhgDq6PvUUOPa89gQi0bMCmsyeIy6Mk"
    ),
}

_LOCK = threading.Lock()
_CACHE: dict[str, dict | None] = {}


# ---------------------------------------------------------------------------
# DER / RSA（与 tools/decrypt_vsappkey.py 同一套纯标准库实现）
# ---------------------------------------------------------------------------
def _b64d(s: str) -> bytes:
    s = s.strip()
    return base64.b64decode(s + "=" * (-len(s) % 4))


def _der_len(buf: bytes, i: int) -> tuple[int, int]:
    b = buf[i]
    if b < 0x80:
        return b, i + 1
    n = b & 0x7F
    return int.from_bytes(buf[i + 1:i + 1 + n], "big"), i + 1 + n


def _der_tlv(buf: bytes, i: int) -> tuple[int, bytes, int]:
    tag = buf[i]
    ln, j = _der_len(buf, i + 1)
    return tag, buf[j:j + ln], j + ln


def parse_spki(blob: bytes) -> dict:
    tag, body, _ = _der_tlv(blob, 0)
    if tag != 0x30:
        raise ValueError("不是 SEQUENCE")
    i = 0
    _, _, i = _der_tlv(body, i)               # AlgorithmIdentifier
    tag, bits, i = _der_tlv(body, i)          # BIT STRING
    if tag != 0x03:
        raise ValueError("缺 BIT STRING")
    tag, seq, _ = _der_tlv(bits[1:], 0)       # RSAPublicKey
    if tag != 0x30:
        raise ValueError("缺 RSAPublicKey")
    j = 0
    _, n_raw, j = _der_tlv(seq, j)
    _, e_raw, j = _der_tlv(seq, j)
    return {"n": int.from_bytes(n_raw, "big"), "e": int.from_bytes(e_raw, "big")}


def rsa_public_unwrap(n: int, e: int, cipher: bytes) -> bytes:
    k = (n.bit_length() + 7) // 8
    if len(cipher) != k:
        cipher = cipher.rjust(k, b"\x00")[-k:]
    c = int.from_bytes(cipher, "big")
    if c >= n:
        raise ValueError("c >= n")
    em = pow(c, e, n).to_bytes(k, "big")
    if not em or em[0] != 0:
        raise ValueError("EM 首字节非 0（公钥不匹配）")
    if em[1] not in (0x01, 0x02):
        raise ValueError("未知 PKCS#1 块类型 %#x" % em[1])
    sep = em.find(b"\x00", 2)
    if sep < 0:
        raise ValueError("PS 后无分隔符")
    return em[sep + 1:]


def _parse_props(text: str) -> dict:
    out = {}
    for line in text.replace("\r\n", "\n").split("\n"):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip()
    return out


# ---------------------------------------------------------------------------
# 对外
# ---------------------------------------------------------------------------
def _cipher_for(platform: str) -> str | None:
    p = str(platform or "")
    env = os.getenv("TVK_VSAPPKEY_" + p)
    if env:
        return env.strip()
    path = os.getenv("TVK_VSAPPKEY_FILE")
    if path and os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            parts = line.split()
            if len(parts) >= 2 and parts[0] == p:
                return parts[1].strip()
    return VSAPPKEY.get(p)


def get(platform: str = "10303") -> dict | None:
    """返回 `{platform, sdtfrom, vskey, pkg}`；解不出返回 None（不伪造）。"""
    if (os.getenv("TVK_VSKEY_DISABLE") or "").strip() in ("1", "true", "yes"):
        return None
    p = str(platform or "10303")
    with _LOCK:
        if p in _CACHE:
            return _CACHE[p]
        cipher = _cipher_for(p)
        if not cipher:
            _CACHE[p] = None
            return None
        try:
            key = parse_spki(_b64d(RSA_PUBKEY_B64))
            props = _parse_props(rsa_public_unwrap(key["n"], key["e"], _b64d(cipher)).decode("utf-8", "replace"))
        except Exception:  # noqa: BLE001
            _CACHE[p] = None
            return None
        if not props.get("vskey"):
            _CACHE[p] = None
            return None
        props.setdefault("platform", p)
        _CACHE[p] = props
        return props


def vskey_for(platform: str = "10303") -> str | None:
    props = get(platform)
    return props.get("vskey") if props else None


def sdtfrom_for(platform: str = "10303") -> str | None:
    props = get(platform)
    return props.get("sdtfrom") if props else None


if __name__ == "__main__":
    import json

    for plat in ("10303", "10503"):
        print(plat, "->", json.dumps(get(plat), ensure_ascii=False))
