"""Standard-library AES, reused from the workspace qimei_pure implementation."""
from __future__ import annotations

_SBOX = bytes.fromhex(
    "637c777bf26b6fc53001672bfed7ab76ca82c97dfa5947f0add4a2af9ca472c0"
    "b7fd9326363ff7cc34a5e5f171d8311504c723c31896059a071280e2eb27b275"
    "09832c1a1b6e5aa0523bd6b329e32f8453d100ed20fcb15b6acbbe394a4c58cf"
    "d0efaafb434d338545f9027f503c9fa851a3408f929d38f5bcb6da2110fff3d2"
    "cd0c13ec5f974417c4a77e3d645d197360814fdc222a908846eeb814de5e0bdb"
    "e0323a0a4906245cc2d3ac629195e479e7c8376d8dd54ea96c56f4ea657aae08"
    "ba78252e1ca6b4c6e8dd741f4bbd8b8a703eb5664803f60e613557b986c11d9e"
    "e1f8981169d98e949b1e87e9ce5528df8ca1890dbfe6426841992d0fb054bb16")
_INV_SBOX = bytearray(256)
for _i, _s in enumerate(_SBOX):
    _INV_SBOX[_s] = _i
_INV_SBOX = bytes(_INV_SBOX)
_RCON = (0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36)


def _xtime(a: int) -> int:
    a <<= 1
    return (a ^ 0x11B) & 0xFF if a & 0x100 else a


def _gmul(a: int, b: int) -> int:
    """GF(2^8) 乘法（AES 多项式 0x11b）。"""
    r = 0
    while b:
        if b & 1:
            r ^= a
        a = _xtime(a)
        b >>= 1
    return r


#: 解密用的逆 MixColumns 系数矩阵（行优先）
_MUL9 = [_gmul(i, 9) for i in range(256)]
_MUL11 = [_gmul(i, 11) for i in range(256)]
_MUL13 = [_gmul(i, 13) for i in range(256)]
_MUL14 = [_gmul(i, 14) for i in range(256)]


class AES:
    """AES 分组密码（ECB 单块加/解密 + CBC 便捷封装）。"""

    def __init__(self, key: bytes):
        if len(key) not in (16, 24, 32):
            raise ValueError("AES key 必须是 16/24/32 字节")
        self.key = bytes(key)
        self.nk = len(key) // 4
        self.nr = self.nk + 6
        self._w = self._expand(self.key)

    # -- 密钥扩展 ---------------------------------------------------------
    def _expand(self, key: bytes) -> list[list[int]]:
        nk, nr = self.nk, self.nr
        w = [list(key[4 * i:4 * i + 4]) for i in range(nk)]
        for i in range(nk, 4 * (nr + 1)):
            t = list(w[i - 1])
            if i % nk == 0:
                t = t[1:] + t[:1]
                t = [_SBOX[b] for b in t]
                t[0] ^= _RCON[i // nk - 1]
            elif nk > 6 and i % nk == 4:
                t = [_SBOX[b] for b in t]
            w.append([w[i - nk][j] ^ t[j] for j in range(4)])
        return w

    # -- 单块 -------------------------------------------------------------
    def encrypt_block(self, blk: bytes) -> bytes:
        s = [list(blk[i::4]) for i in range(4)]        # 列主序 state[r][c]
        self._add_round_key(s, 0)
        for rnd in range(1, self.nr):
            self._sub_bytes(s)
            self._shift_rows(s)
            self._mix_columns(s)
            self._add_round_key(s, rnd)
        self._sub_bytes(s)
        self._shift_rows(s)
        self._add_round_key(s, self.nr)
        return bytes(s[r][c] for c in range(4) for r in range(4))

    def decrypt_block(self, blk: bytes) -> bytes:
        s = [list(blk[i::4]) for i in range(4)]
        self._add_round_key(s, self.nr)
        for rnd in range(self.nr - 1, 0, -1):
            self._inv_shift_rows(s)
            self._inv_sub_bytes(s)
            self._add_round_key(s, rnd)
            self._inv_mix_columns(s)
        self._inv_shift_rows(s)
        self._inv_sub_bytes(s)
        self._add_round_key(s, 0)
        return bytes(s[r][c] for c in range(4) for r in range(4))

    # -- 步骤 -------------------------------------------------------------
    def _add_round_key(self, s, rnd):
        w = self._w
        for c in range(4):
            col = w[rnd * 4 + c]
            for r in range(4):
                s[r][c] ^= col[r]

    @staticmethod
    def _sub_bytes(s):
        for r in range(4):
            row = s[r]
            for c in range(4):
                row[c] = _SBOX[row[c]]

    @staticmethod
    def _inv_sub_bytes(s):
        for r in range(4):
            row = s[r]
            for c in range(4):
                row[c] = _INV_SBOX[row[c]]

    @staticmethod
    def _shift_rows(s):
        for r in range(1, 4):
            s[r] = s[r][r:] + s[r][:r]

    @staticmethod
    def _inv_shift_rows(s):
        for r in range(1, 4):
            s[r] = s[r][-r:] + s[r][:-r]

    @staticmethod
    def _mix_columns(s):
        for c in range(4):
            a0, a1, a2, a3 = s[0][c], s[1][c], s[2][c], s[3][c]
            s[0][c] = _xtime(a0) ^ (_xtime(a1) ^ a1) ^ a2 ^ a3
            s[1][c] = a0 ^ _xtime(a1) ^ (_xtime(a2) ^ a2) ^ a3
            s[2][c] = a0 ^ a1 ^ _xtime(a2) ^ (_xtime(a3) ^ a3)
            s[3][c] = (_xtime(a0) ^ a0) ^ a1 ^ a2 ^ _xtime(a3)

    @staticmethod
    def _inv_mix_columns(s):
        for c in range(4):
            a0, a1, a2, a3 = s[0][c], s[1][c], s[2][c], s[3][c]
            s[0][c] = _MUL14[a0] ^ _MUL11[a1] ^ _MUL13[a2] ^ _MUL9[a3]
            s[1][c] = _MUL9[a0] ^ _MUL14[a1] ^ _MUL11[a2] ^ _MUL13[a3]
            s[2][c] = _MUL13[a0] ^ _MUL9[a1] ^ _MUL14[a2] ^ _MUL11[a3]
            s[3][c] = _MUL11[a0] ^ _MUL13[a1] ^ _MUL9[a2] ^ _MUL14[a3]


def aes_cbc_encrypt(key: bytes, iv: bytes, data: bytes) -> bytes:
    """AES-CBC 加密；**不做** PKCS5 填充（调用方负责对齐）。"""
    if len(data) % 16:
        raise ValueError("AES-CBC 数据必须是 16 的倍数")
    c = AES(key)
    out = bytearray()
    prev = bytes(iv)
    for i in range(0, len(data), 16):
        blk = bytes(x ^ y for x, y in zip(data[i:i + 16], prev))
        prev = c.encrypt_block(blk)
        out += prev
    return bytes(out)


def aes_cbc_decrypt(key: bytes, iv: bytes, data: bytes) -> bytes:
    """AES-CBC 解密；**不**去填充。"""
    if len(data) % 16:
        raise ValueError("AES-CBC 密文必须是 16 的倍数")
    c = AES(key)
    out = bytearray()
    prev = bytes(iv)
    for i in range(0, len(data), 16):
        blk = data[i:i + 16]
        out += bytes(x ^ y for x, y in zip(c.decrypt_block(blk), prev))
        prev = blk
    return bytes(out)


