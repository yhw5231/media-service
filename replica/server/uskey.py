"""Pure-Python reconstruction of the local UsKey-style token transform.

Public API:
    make_uskey(device_hex36: str, business_info: str) -> str

Only the Python standard library is used; every transform below is ordinary
Python arithmetic and byte manipulation.

For deterministic testing, the two optional environment variables
``USKEY_FIXED_TIME_MS`` and ``USKEY_FIXED_RAND`` may be set to integers.  When
unset, the realtime millisecond clock and a 31-bit random source are used.
"""
from __future__ import annotations

import hashlib
import os
import time
import zlib

__all__ = ["make_uskey"]

# Fixed public initialization parameters (ASCII strings).
_INIT_A = b"00000VAFHI3U915P"      # 16 bytes
_INIT_B = b"9.04.90.32548"         # 默认 App 版本；运行时可被系统设置覆盖
_INIT_C = b"7800197"               # 7 bytes

# Constants recovered from the native transform.
_A16 = bytes.fromhex("a1618789f2b7d597117b6c589c6ec33c")
_K_WHITE = bytes.fromhex("b3641e0930f54c04330bcd6c20101641")
_K_TEA = bytes.fromhex("b3641ea93bf54cf4338bcd6c20164178")
_K_AES = bytes.fromhex("b3641ea93bf54cf4338bcd6c20121641")
_ALPHABET = "CDABEFIJHGKLOPMNQRSTWXUVYZabecdfighlmjpqknouyzvrstwx0312546978+/="
_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")


# ---------------------------------------------------------------------------
# Serialization of the input record (163 bytes for the fixed-length inputs).
# ---------------------------------------------------------------------------
def _timestamp_ms() -> int:
    fixed = os.getenv("USKEY_FIXED_TIME_MS")
    if fixed is None or fixed == "":
        fixed = os.getenv("DECRYPT_FIXED_TIME_MS")
    if fixed is not None and fixed != "":
        return int(fixed)
    return time.time_ns() // 1_000_000


def _rand_values(count: int = 6) -> list[int]:
    fixed = os.getenv("USKEY_FIXED_RAND")
    if fixed is None or fixed == "":
        fixed = os.getenv("DECRYPT_FIXED_RAND")
    if fixed is not None and fixed != "":
        return [int(fixed) & 0xFFFFFFFF] * count
    # Native rand() yields a non-negative 31-bit value.
    import secrets
    return [secrets.randbits(31) for _ in range(count)]


def _packed_timestamp_field(time_ms: int) -> bytes:
    """原生先把毫秒时间戳格式化为十进制串，再按两位十进制数字压成一个 BCD 字节。

    奇数位末尾补一个 0 作为低半字节；BCD 串后再补 8 个 0 字节，整体用
    两字节大端长度前缀写入记录。时间戳为 0 时正好退化为 00 09 + 9 个 0。
    """
    digits = str(int(time_ms))
    packed = bytearray()
    for i in range(0, len(digits), 2):
        pair = digits[i:i + 2]
        if len(pair) == 1:
            pair += "0"
        packed.append(int(pair, 16))          # 仅含 0-9，按十六进制表示 BCD
    payload = bytes(packed) + b"\x00" * 8
    return len(payload).to_bytes(2, "big") + payload


def _serialize(device_hex36: str, business_info: str, time_ms: int,
               init_b: bytes = _INIT_B) -> bytes:
    device_raw = bytes.fromhex(device_hex36)
    if len(device_raw) != 18:
        raise ValueError("device_hex36 must decode to 18 bytes")
    business_ascii = business_info.encode("ascii")
    digest_business = hashlib.md5(business_ascii).digest()
    digest_empty = hashlib.md5(b"").digest()

    body = bytearray()
    body += b"\x00\x00\x04\x59"
    for tag, value in ((_INIT_A, _INIT_A), (init_b, init_b), (_INIT_C, _INIT_C)):
        body += len(tag).to_bytes(2, "big") + value
    body += b"\x00\x12" + device_raw
    body += b"\x00\x10" + digest_business
    body += b"\x00" * 4
    body += (time_ms & 0xFFFFFFFFFFFFFFFF).to_bytes(8, "big")
    body += _packed_timestamp_field(time_ms)
    body += b"\x00\x08" + b"\x00" * 8
    body += b"\x00" * 18              # nine empty length-prefixed fields
    body += b"\x00\x10" + digest_empty
    body += b"\x00" * 8               # four empty length-prefixed fields
    return len(body).to_bytes(2, "big") + bytes(body)


# ---------------------------------------------------------------------------
# Stream/check layer: fixed constant, RC4, CRC32 -> 16-byte B and 24-byte H.
# ---------------------------------------------------------------------------
def _rc4_keystream(key: bytes, count: int) -> bytes:
    s = list(range(256))
    j = 0
    for i in range(256):
        j = (j + s[i] + key[i % len(key)]) & 0xFF
        s[i], s[j] = s[j], s[i]
    i = j = 0
    out = bytearray()
    for _ in range(count):
        i = (i + 1) & 0xFF
        j = (j + s[i]) & 0xFF
        s[i], s[j] = s[j], s[i]
        out.append(s[(s[i] + s[j]) & 0xFF])
    return bytes(out)


def _header_from_business(business_info: str) -> tuple[bytes, bytes, bytes]:
    """Return (H24, T16, B16).  These depend only on business_info."""
    m = hashlib.md5(business_info.encode("ascii")).digest()
    h32 = bytes(v for i in range(16) for v in (m[i], _A16[15 - i]))
    t16 = hashlib.md5(h32).digest()

    rot = _A16[14:] + _A16[:14]              # rotate right by two bytes
    stream = _rc4_keystream(rot[:8] * 32, 8)
    m8 = bytes(a ^ b for a, b in zip(rot[:8], stream))
    z16 = bytes(a ^ b for a, b in zip(t16, m8 + b"\x00" * 8))

    crc = zlib.crc32(z16) & 0xFFFFFFFF
    # ~crc -> rev32 -> low 16 bits; stored little-endian.
    swapped = int.from_bytes(crc.to_bytes(4, "little"), "big")
    crc_le = (swapped & 0xFFFF).to_bytes(2, "little")
    header = bytes.fromhex("000057040111") + z16 + crc_le
    b16 = z16[2:16] + crc_le
    return header, t16, b16


# ---------------------------------------------------------------------------
# TEA-like block transform and feedback chain.
# ---------------------------------------------------------------------------
_MASK32 = 0xFFFFFFFF
_DELTA = 0x9E3779B9


def _tea_encrypt(block: bytes, key: bytes) -> bytes:
    v0 = int.from_bytes(block[0:4], "big")
    v1 = int.from_bytes(block[4:8], "big")
    k0, k1, k2, k3 = (int.from_bytes(key[i:i + 4], "big") for i in (0, 4, 8, 12))
    total = _DELTA
    for _ in range(16):
        mix = ((k0 + ((v1 << 4) & _MASK32)) ^ (v1 + total) ^ (k1 + (v1 >> 5))) & _MASK32
        v0 = (v0 + mix) & _MASK32
        mix = ((k2 + ((v0 << 4) & _MASK32)) ^ (v0 + total) ^ (k3 + (v0 >> 5))) & _MASK32
        v1 = (v1 + mix) & _MASK32
        total = (total + _DELTA) & _MASK32
    return v0.to_bytes(4, "big") + v1.to_bytes(4, "big")


def _tea_layer(record: bytes, rand_values: list[int]) -> bytes:
    """Return the raw feedback-chain output (multiple of 8; 176 or 184 bytes).

    首块由 ``r`` 个随机字节（r=1..8）和记录的前 ``8-r`` 个字节拼成。
    ``r = (1 - len(record)) mod 8``（余数为 0 时取 8），使剩余记录长度恒为
    8k+1，最后 1 字节再补 7 个零组成尾块。时间戳字段变长后记录为 169 字节，
    对应 r=8、raw 长 184；旧版固定 r=6/raw176 只适用于 163/164 字节记录。
    """
    n = len(record)
    r = (1 - n) % 8 or 8
    prefix = bytearray(r)
    # 首字节低 3 位编码 r-3（模 8）：r=6→3、r=5→2、r=8→5。
    prefix[0] = (rand_values[0] & 0xF8) | ((r - 3) & 0x07)
    for i in range(1, r):
        prefix[i] = rand_values[i % len(rand_values)] & 0xFF
    first = bytes(prefix) + record[:8 - r]
    c = _tea_encrypt(first, _K_TEA)
    out = bytearray(c)
    prev_m = first
    pos = 8 - r
    while n - pos >= 8:
        p = record[pos:pos + 8]
        pos += 8
        m = bytes(a ^ b for a, b in zip(p, c))
        e = _tea_encrypt(m, _K_TEA)
        c = bytes(a ^ b for a, b in zip(e, prev_m))
        out += c
        prev_m = m
    if pos < n:
        tail = record[pos:]
        p = tail + b"\x00" * (8 - len(tail))
        m = bytes(a ^ b for a, b in zip(p, c))
        e = _tea_encrypt(m, _K_TEA)
        c = bytes(a ^ b for a, b in zip(e, prev_m))
        out += c
        pos = n
    return bytes(out)


# ---------------------------------------------------------------------------
# Pure-Python AES-128 block encryption (FIPS-197), used in CBC mode.
# ---------------------------------------------------------------------------
_SBOX = (
    0x63,0x7c,0x77,0x7b,0xf2,0x6b,0x6f,0xc5,0x30,0x01,0x67,0x2b,0xfe,0xd7,0xab,0x76,
    0xca,0x82,0xc9,0x7d,0xfa,0x59,0x47,0xf0,0xad,0xd4,0xa2,0xaf,0x9c,0xa4,0x72,0xc0,
    0xb7,0xfd,0x93,0x26,0x36,0x3f,0xf7,0xcc,0x34,0xa5,0xe5,0xf1,0x71,0xd8,0x31,0x15,
    0x04,0xc7,0x23,0xc3,0x18,0x96,0x05,0x9a,0x07,0x12,0x80,0xe2,0xeb,0x27,0xb2,0x75,
    0x09,0x83,0x2c,0x1a,0x1b,0x6e,0x5a,0xa0,0x52,0x3b,0xd6,0xb3,0x29,0xe3,0x2f,0x84,
    0x53,0xd1,0x00,0xed,0x20,0xfc,0xb1,0x5b,0x6a,0xcb,0xbe,0x39,0x4a,0x4c,0x58,0xcf,
    0xd0,0xef,0xaa,0xfb,0x43,0x4d,0x33,0x85,0x45,0xf9,0x02,0x7f,0x50,0x3c,0x9f,0xa8,
    0x51,0xa3,0x40,0x8f,0x92,0x9d,0x38,0xf5,0xbc,0xb6,0xda,0x21,0x10,0xff,0xf3,0xd2,
    0xcd,0x0c,0x13,0xec,0x5f,0x97,0x44,0x17,0xc4,0xa7,0x7e,0x3d,0x64,0x5d,0x19,0x73,
    0x60,0x81,0x4f,0xdc,0x22,0x2a,0x90,0x88,0x46,0xee,0xb8,0x14,0xde,0x5e,0x0b,0xdb,
    0xe0,0x32,0x3a,0x0a,0x49,0x06,0x24,0x5c,0xc2,0xd3,0xac,0x62,0x91,0x95,0xe4,0x79,
    0xe7,0xc8,0x37,0x6d,0x8d,0xd5,0x4e,0xa9,0x6c,0x56,0xf4,0xea,0x65,0x7a,0xae,0x08,
    0xba,0x78,0x25,0x2e,0x1c,0xa6,0xb4,0xc6,0xe8,0xdd,0x74,0x1f,0x4b,0xbd,0x8b,0x8a,
    0x70,0x3e,0xb5,0x66,0x48,0x03,0xf6,0x0e,0x61,0x35,0x57,0xb9,0x86,0xc1,0x1d,0x9e,
    0xe1,0xf8,0x98,0x11,0x69,0xd9,0x8e,0x94,0x9b,0x1e,0x87,0xe9,0xce,0x55,0x28,0xdf,
    0x8c,0xa1,0x89,0x0d,0xbf,0xe6,0x42,0x68,0x41,0x99,0x2d,0x0f,0xb0,0x54,0xbb,0x16,
)
_RCON = (0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36)


def _xtime(a: int) -> int:
    a <<= 1
    if a & 0x100:
        a ^= 0x11B
    return a & 0xFF


def _expand_key(key: bytes) -> list[bytes]:
    words = [list(key[i:i + 4]) for i in range(0, 16, 4)]
    for i in range(4, 44):
        t = words[i - 1][:]
        if i % 4 == 0:
            t = t[1:] + t[:1]
            t = [_SBOX[b] for b in t]
            t[0] ^= _RCON[i // 4 - 1]
        words.append([words[i - 4][j] ^ t[j] for j in range(4)])
    return [bytes(sum(words[i:i + 4], [])) for i in range(0, 44, 4)]


def _aes_encrypt_block(block: bytes, round_keys: list[bytes]) -> bytes:
    s = [block[i] ^ round_keys[0][i] for i in range(16)]
    for rnd in range(1, 11):
        s = [_SBOX[b] for b in s]
        # ShiftRows on a column-major 4x4 state.
        shifted = s[:]
        for row in range(1, 4):
            for col in range(4):
                shifted[row + 4 * col] = s[row + 4 * ((col + row) % 4)]
        s = shifted
        if rnd < 10:
            mixed = [0] * 16
            for col in range(4):
                a0, a1, a2, a3 = s[4 * col:4 * col + 4]
                x = a0 ^ a1 ^ a2 ^ a3
                mixed[4 * col] = a0 ^ x ^ _xtime(a0 ^ a1)
                mixed[4 * col + 1] = a1 ^ x ^ _xtime(a1 ^ a2)
                mixed[4 * col + 2] = a2 ^ x ^ _xtime(a2 ^ a3)
                mixed[4 * col + 3] = a3 ^ x ^ _xtime(a3 ^ a0)
            s = mixed
        s = [s[i] ^ round_keys[rnd][i] for i in range(16)]
    return bytes(s)


def _aes_cbc_encrypt(key: bytes, iv: bytes, data: bytes) -> bytes:
    round_keys = _expand_key(key)
    prev = iv
    out = bytearray()
    for i in range(0, len(data), 16):
        block = bytes(a ^ b for a, b in zip(data[i:i + 16], prev))
        prev = _aes_encrypt_block(block, round_keys)
        out += prev
    return bytes(out)


# ---------------------------------------------------------------------------
# Custom-alphabet Base64.
# ---------------------------------------------------------------------------
def _custom_base64(data: bytes) -> str:
    out = []
    n = len(data)
    for i in range(0, n, 3):
        chunk = data[i:i + 3]
        pad = 3 - len(chunk)
        v = int.from_bytes(chunk + b"\x00" * pad, "big")
        idxs = [(v >> 18) & 63, (v >> 12) & 63, (v >> 6) & 63, v & 63]
        take = 4 - pad
        out.extend(_ALPHABET[idxs[j]] if j < take else "=" for j in range(4))
    return "".join(out)


# ---------------------------------------------------------------------------
# Public entry point.
# ---------------------------------------------------------------------------
def _runtime_app_version() -> str:
    """当前模拟 App 版本；独立工具直接导入本文件时回落到默认常量。"""
    try:
        from . import settings_service

        return settings_service.app_version()
    except Exception:  # noqa: BLE001
        return _INIT_B.decode("ascii")


def make_uskey(device_hex36: str, business_info: str, *,
               app_version: str | None = None) -> str:
    """Generate the printable token for a 36-hex device value and 32-hex business string.

    The version field is an input to the signed record. By default it follows the
    configured simulated App version, so changing that setting changes the
    derived UsKey (the observed default remains byte-for-byte compatible).
    """
    if not isinstance(device_hex36, str) or not isinstance(business_info, str):
        raise TypeError("device_hex36 and business_info must be strings")
    if len(device_hex36) != 36 or len(business_info) != 32:
        raise ValueError("expected 36-hex device value and 32-character business_info")
    if any(char not in _HEX_DIGITS for char in device_hex36):
        raise ValueError("device_hex36 must contain only ASCII hexadecimal characters")
    if any(char not in _HEX_DIGITS for char in business_info):
        raise ValueError("business_info must contain only ASCII hexadecimal characters")
    version = str(app_version if app_version is not None else _runtime_app_version()).strip()
    if not version:
        version = _INIT_B.decode("ascii")
    try:
        init_b = version.encode("ascii")
    except UnicodeEncodeError as exc:
        raise ValueError("app_version must contain only ASCII characters") from exc

    header, _t16, b16 = _header_from_business(business_info)
    record = _serialize(device_hex36, business_info, _timestamp_ms(), init_b=init_b)
    raw = _tea_layer(record, _rand_values(8))
    mask16 = bytes(a ^ b for a, b in zip(_K_WHITE, b16))
    whitened = bytes(raw[i] ^ mask16[i % 16] for i in range(len(raw)))

    pad_len = 16 - (len(whitened) % 16)   # PKCS#7: raw176→+16, raw184→+8, cipher共192
    padded = whitened + bytes([pad_len]) * pad_len
    cipher = _aes_cbc_encrypt(_K_AES, _K_AES, padded)
    message = header + cipher             # 24 + 192 = 216 bytes
    return _custom_base64(message)
