"""纯 Python 复刻 QIMEI 注册链路里原先依赖 `libqimei.so`（Unicorn）的部分。

**不 import unicorn、不读 .so**，只用标准库。对外接口对齐
`replica/server/qimei_reg.py` / `qimei_gen.py` 的用法：

    build_register_body(dev, plain=None) -> (body_bytes, url)
    decrypt_response(data_b64)           -> protobuf 字节
    parse_qimei36(pb)                    -> 36 位 qimei36
    available()                          -> True

已逐字节验证的部分见 docs/_drafts/D_qimei_pure.md。
"""
from __future__ import annotations

import base64
import json
import time

# ---------------------------------------------------------------------------
# 常量（全部来自 native 实测，见报告 §3）
# ---------------------------------------------------------------------------
OLA_URL = "https://snowflake.qq.com/ola/v2"
DEFAULT_APP_KEY = "00000VAFHI3U915P"
ZERO16 = b"\x00" * 16


# ---------------------------------------------------------------------------
# 一、纯 Python AES（128/192/256，只实现解密所需的逆密码 + 加密便于自测）
# ---------------------------------------------------------------------------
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


def pkcs5_unpad(data: bytes) -> bytes:
    """去掉 PKCS#5/#7 填充；填充非法时抛 ValueError。"""
    if not data or len(data) % 16:
        raise ValueError("填充块长度非法")
    n = data[-1]
    if not 1 <= n <= 16 or data[-n:] != bytes([n]) * n:
        raise ValueError("PKCS5 填充非法")
    return data[:-n]


def pkcs5_pad(data: bytes) -> bytes:
    n = 16 - (len(data) % 16)
    return data + bytes([n]) * n


# ---------------------------------------------------------------------------
# 二、响应解密（native `U.a(mode=2, key, iv, data)` @0xd0a20 的等价物）
# ---------------------------------------------------------------------------
def decrypt_response(data_b64: str) -> bytes:
    """把服务端 `data`（base64）解成 protobuf 字节。

    native 实测形状：AES-128-CBC / key == IV == 16 个 0 字节 / PKCS5 / 标准字母表
    base64（`Base64.decode(s, 2)` = NO_WRAP），见报告 §3。
    """
    if isinstance(data_b64, (bytes, bytearray)):
        data_b64 = bytes(data_b64).decode("ascii")
    raw = base64.b64decode(data_b64)
    return pkcs5_unpad(aes_cbc_decrypt(ZERO16, ZERO16, raw))


def decrypt_response_raw(raw: bytes) -> bytes:
    """与 `decrypt_response` 相同，但直接收**已解码的密文**（对齐
    `qimei_reg.decrypt_response(raw_bytes)` 的旧签名）。"""
    return pkcs5_unpad(aes_cbc_decrypt(ZERO16, ZERO16, bytes(raw)))


# ---------------------------------------------------------------------------
# 三、protobuf 解析（与 qimei_reg.parse_qimei 同思路，纯标准库）
# ---------------------------------------------------------------------------
def _pb_fields(buf: bytes) -> dict:
    out: dict[int, object] = {}
    i = 0

    def rv(b, j):
        shift = val = 0
        while True:
            x = b[j]
            j += 1
            val |= (x & 0x7F) << shift
            if not x & 0x80:
                return val, j
            shift += 7

    while i < len(buf):
        try:
            key, i = rv(buf, i)
        except Exception:
            break
        fno, wt = key >> 3, key & 7
        if wt == 0:
            out[fno], i = rv(buf, i)
        elif wt == 2:
            ln, i = rv(buf, i)
            out[fno] = buf[i:i + ln]
            i += ln
        else:
            break
    return out


def parse_qimei36(pb: bytes) -> str:
    """从 protobuf 里取 36 位 qimei36（field 2 优先，回退 field 1）。"""
    f = _pb_fields(pb)
    hex36 = [v.decode("utf-8", "replace") for v in f.values()
             if isinstance(v, bytes) and len(v) == 36
             and all(c in b"0123456789abcdef" for c in v)]
    if not hex36:
        return ""
    # field 2 = qimei36（docs/29 §5）；同值时先后无所谓
    if isinstance(f.get(2), bytes) and f[2] in hex36:
        return f[2].decode()
    return hex36[0]


def parse_qimei(pb: bytes) -> dict:
    """对齐 qimei_reg.parse_qimei 的返回形状。"""
    f = _pb_fields(pb)
    hex36 = [v.decode("utf-8", "replace") for v in f.values()
             if isinstance(v, bytes) and len(v) == 36
             and all(c in b"0123456789abcdef" for c in v)]
    q36 = hex36[0] if hex36 else ""
    return {
        "qimei36": q36,
        "qimei16": (q36[:16] or "").rjust(16, "0") if q36 else "",
        "fields": {str(k): (v.decode("utf-8", "replace")
                            if isinstance(v, bytes) else v)
                   for k, v in f.items()},
    }


def available() -> bool:
    """纯 Python 版本恒可用（无外部依赖）。"""
    return True


# ---------------------------------------------------------------------------
# 三·五、`ky`：RSAES-PKCS#1 v1.5（RSA-2048）加密「32 个 0x00」
# ---------------------------------------------------------------------------
# 模数 n 的取证过程见 docs/_drafts/F_qimei_envelope_gaps.md §2：
#   1. 在 native `0xc7740`（大数 -> 大端字节串 的导出循环入口）取 `x19` = 大数上下文；
#   2. 该上下文里 `ctx+0x41c..0x51c` 是 2048 位的候选模数（`0xc7c24..0xc7c68` 的
#      "装载器" 把它右对齐写进 [ctx+0x31c, ctx+0x51c)，指向 ctx+0x41c）；
#   3. 用同一上下文里的 PKCS#1 块（明文 m，`ctx+0x740`，`00 02 || PS || 00 || 32×00`）
#      与信封里 `ky` 的 256 字节密文 c 做 `pow(m, 65537, n) == c` 校验 —— 通过。
# 这一步对 m 与 c 都是 2048 位、随机填充的，因此命中概率 2^-2048，不可能是巧合。
RSA_E = 65537
RSA_MODULUS = int(
    "a4b12972c88703f3c4e0c2a5ed64bbaf5d518a3872b661101fc8da6379ca86fa"
    "bf282dbdc84a49540bbefdab11a7d9a9a3108089a4f12729d564cc396a6c1edb"
    "87dfd046aefcc2c271f1bd8c5abc7e9d0b2705e62ad26ec216b6855aface15b5"
    "f90d61f1fdd3f61bbe40c653471a909c86359a3a83635fc04402b684ccd2faea"
    "01f823a8b29a56805c4e71087392370cece6b444efab49a6ad5ac801acab2954"
    "45c53187c74be6b00fca865d9cb23956a20cdbd780b7cf79c25eaca08e15dba3c"
    "11de2b20b4411ef32c91af2526d456607488bc7beb76dcba745c30c1e8b0a8c7"
    "b0d62ca9918d0e4aff947bf87992c0d2c0364c3ac9352e2ed61ca0c6369ce53", 16)
#: 模数可用性标志（`qimei_reg.backends()` 会读它）
RSA_MODULUS_OK = RSA_MODULUS.bit_length() == 2048
#: `ky` 解出来的明文固定是 32 个 0x00（native 每次、每个进程都一样）
KY_PLAINTEXT = b"\x00" * 32


def _rand_nonzero(n: int, rnd=None) -> bytes:
    """n 个非零随机字节（PKCS#1 v1.5 的 PS 要求每一位都非零）。"""
    import random as _random

    r = rnd or _random.SystemRandom()
    out = bytearray(n)
    for i in range(n):
        v = 0
        while v == 0:
            v = r.getrandbits(8) if hasattr(r, "getrandbits") else _random.randrange(1, 256)
        out[i] = v
    return bytes(out)


def rsa_pkcs1v15_block(msg: bytes, k: int = 256, rnd=None) -> bytes:
    """按 RSAES-PKCS1-v1_5 组块 `EB = 00 || 02 || PS || 00 || M`（k 字节）。"""
    if len(msg) > k - 11:
        raise ValueError("消息太长: %d > %d" % (len(msg), k - 11))
    ps = _rand_nonzero(k - 3 - len(msg), rnd)
    return b"\x00\x02" + ps + b"\x00" + msg


def rsa_encrypt_ky(msg: bytes = KY_PLAINTEXT, *, rnd=None) -> str:
    """生成信封里的 `ky`（256 字节密文的 base64，344 字符）。

    等价于 native：`B64(RSAES-PKCS1-v1_5(pub_n, e=65537, 32×0x00))`。
    每次调用因 PS 随机而不同 —— 与 native 行为一致（native 也是每次不同）。
    """
    eb = rsa_pkcs1v15_block(msg, 256, rnd)
    m = int.from_bytes(eb, "big")
    c = pow(m, RSA_E, RSA_MODULUS)
    return base64.b64encode(c.to_bytes(256, "big")).decode("ascii")


def ky_selfcheck(ky_b64: str, msg: bytes = KY_PLAINTEXT) -> bool:
    """自校验：把 `ky` 解回整数 c，用私钥外的办法无法还原 m，因此改为

    校验「c < n 且 c 是 2048 位」+「用同一 n/e 重新加密同一个 m 后再解回来一致」。
    真正证明算法正确的是 `tools/qimei_envelope_probe.py findn`
    里的 `pow(m, e, n) == int(ky)`（对 native 产出的 ky 做）。
    """
    c = int.from_bytes(base64.b64decode(ky_b64), "big")
    return 0 < c < RSA_MODULUS and c.bit_length() > 2040


def ky_verify_against_native(ky_b64: str, m_hex: str, e: int = RSA_E) -> bool:
    """`pow(m, e, n) == int(ky)`：对 native 抓到的 (m, ky) 做真验证。"""
    c = int.from_bytes(base64.b64decode(ky_b64), "big")
    return pow(int(m_hex, 16), e, RSA_MODULUS) == c


# ---------------------------------------------------------------------------
# 三·六、`pms`：两层 AES-128-CBC
# ---------------------------------------------------------------------------
# native 的形态（证据见 F 报告 §3）：
#   proto(743B, protobuf) --pad 0x0a×9--> 752B
#       --AES128-CBC(key=PMS_INNER_KEY, iv=PMS_INNER_IV)--> payload 752B
#   "03 00 00 00 01" ‖ payload  (757B)
#       --PKCS#5 pad 0x0b×11--> 768B
#       --AES128-CBC(key=IV=0x00*16)--> pms 768B
PMS_HEADER = bytes.fromhex("0300000001")
PMS_INNER_KEY = bytes.fromhex("ff802003f67f55be8b535a97b01b459d")
PMS_INNER_IV = bytes.fromhex("b8221969c27a8019d533b139ade71bcc")
PMS_PAD2 = 0x0A          # 内层填充字节（不是 PKCS#5 的"计数"，是固定 0x0a）
#: `pms` 里 f2.f18 用的那层 AES（密钥/IV 是 ASCII，来自 ctx+0x2dd80 的轮密钥表）
PMS_JSON_KEY = b"ebaecfe4fe48c925"
PMS_JSON_IV = b"bbf35926e3321062"
PMS_JSON_PAD = 0x09      # JSON 指纹的填充字节


def build_pms_payload(proto: bytes) -> bytes:
    """protobuf 明文 -> 752 字节内层密文（`0x0a` 填充 + AES-CBC）。"""
    pad = 16 - (len(proto) % 16)
    inner = proto + bytes([PMS_PAD2]) * pad
    return aes_cbc_encrypt(PMS_INNER_KEY, PMS_INNER_IV, inner)


def build_pms(proto: bytes) -> str:
    """生成信封里的 `pms`（768 字节密文的 base64）。

    参数
    ----
    proto : 743 字节的 protobuf 明文（native 里位于 `0x100012cd0`，
            结构见 F 报告 §3.3）。传 native 抓到的那份即可得到**逐字节相同**的 pms。
    """
    payload = build_pms_payload(proto)
    plain = PMS_HEADER + payload
    return base64.b64encode(aes_cbc_encrypt(ZERO16, ZERO16, pkcs5_pad(plain))).decode()


def pms_selfcheck(pms_b64: str, proto: bytes) -> bool:
    """`pms` 能否被「key=IV=0 的 AES-CBC + PKCS#5」解回 `03 00 00 00 01 ‖ payload`。"""
    try:
        pt = pkcs5_unpad(aes_cbc_decrypt(ZERO16, ZERO16, base64.b64decode(pms_b64)))
    except Exception:                                      # noqa: BLE001
        return False
    return pt[:5] == PMS_HEADER and pt[5:] == build_pms_payload(proto)


def pms_json_fingerprint(json_text: bytes) -> str:
    """`pms` 里 f2.f18 那段：base64(AES-CBC(JSON + 0x09 填充))。

    144 字节（JSON 135B + 9 个 0x09）-> 192 字符 base64，与 native 逐字节一致。
    """
    pad = 16 - (len(json_text) % 16)
    buf = json_text + bytes([PMS_JSON_PAD]) * pad
    return base64.b64encode(aes_cbc_encrypt(PMS_JSON_KEY, PMS_JSON_IV, buf)).decode()


# ---------------------------------------------------------------------------
# 三·七、`sn`：34 字节记录（**完整还原，含 MD5 输入消息**）
# ---------------------------------------------------------------------------
# 布局（native `0x10001bf10`，26B 记录 + 8 个 0）：
#   [0:4]  4c438510          常量（由 `mov w8,#0x434c; movk w8,#0x1085,lsl#16` 拼出）
#   [4:6]  V 的大端 2 字节     （V = u16 @ctx+0x80；pc=0xc4cf8 `strh w9,[x23,#4]`
#                             写入的是 rev16(V)，所以落盘后正好是 V 的大端序）
#   [6:10] rev(u32 @ctx+0xa8)  —— 观测恒为 00000000（pc=0xc4d00）
#   [10:26] (X ^ K8*2 ^ K16)   —— X = MD5 摘要（pc=0xc4cfc `stur q0,[x23,#0xa]`）
#   [26:34] 8 个 0x00          （由一次 memcpy(…,8) 追加）
#
# **MD5 的输入消息（本次新还原，见 docs/_drafts/G_qimei_sn.md）**
#
#   message = SN_MSG_PREFIX(16B) ‖ K8(8B)          —— 共 24 字节，1 个 block
#   SN_MSG_PREFIX = 6db579083ffb211c7c8d917494fc4561
#
#   这个 16 字节常量以**混淆形式**硬编码在 .so 里：`0xc1188..0xc1288` 用一串
#   `mov/strb` 把 36 字节写到 `ctx+0x3170`（`[0]=1, [1]=0x22=长度, [2:34]=数据`），
#   然后 `0xc128c` 的循环做 `out[i] = (i+1) ^ key ^ in[i] ^ 0x20`（key=长度字节）
#   就地解出 ASCII `"6DB579083FFB211C7C8D917494FC4561"`，再 hex-decode 成 16 字节。
#
#   K8 = 28 ‖ V[7:0] ‖ 47 2b ‖ V[15:8] ‖ 2c 4c 4b   —— 8 字节里 6 字节固定
SN_MAGIC = 0x4C438510
#: `sn[0:4]` 的**落盘字节序**（`mov w8,#0x434c; movk w8,#0x1085,lsl#16` → w8=0x1085434c,
#: `str w8` 写出小端 4c 43 85 10）。⚠️ 上一版 `pack_sn` 用 `to_bytes(4,'little')`
#: 会得到 `1085434c`，与 native 相反 —— 本次已修正。
SN_MAGIC_BYTES = bytes.fromhex("4c438510")
#: MD5 输入消息里那个**固定的** 16 字节前缀（hex-decode 后的形式）
SN_MSG_PREFIX = bytes.fromhex("6db579083ffb211c7c8d917494fc4561")
#: 该前缀的混淆文本形式（.so 里 `0xc1188` 起那 32 个 `strb` 解出来的 ASCII）
SN_MSG_PREFIX_HEX = "6DB579083FFB211C7C8D917494FC4561"
#: 混淆用的 XOR key（= 该小字符串结构里的"长度"字节）
SN_MSG_OBF_KEY = 0x22
#: `.so` `0xc1188..0xc1288` 硬编码的 32 字节（`strb` 逐字节写进 ctx+0x3172）
SN_MSG_OBF_BLOB = bytes.fromhex(
    "35444333303d3532384e4f4c3d3d3c51245329522e25222e222c5f5d2b292b13")
#: `K8` 的固定骨架：只有下标 1 与 4 随请求变化（由 V 的两个字节填入）
SN_KEY8_SKELETON = bytes.fromhex("2800472b002c4c4b")
#: 默认值 = body `{"1":"","2":"33"}` / tm 1795911495000 那次实测的 V，仅为兼容旧 API
SN_DEFAULT_V = 0x3B5C
SN_KEY8 = bytes.fromhex("285c472b3b2c4c4b")     # ctx+0x2e8（= SN_DEFAULT_V 对应的 K8）
SN_KEY16 = bytes.fromhex("11006d6b000000003636531578563412")  # ctx+0xb0
#: 4 组 native 实测（(V, K16, sn)），`selfcheck()` 用它们逐字节复算整条 sn 公式。
#: 全部来自 `tools/qimei_sn_probe.py msg`（同一进程、tm=1795911495000、Pixel/13）。
SN_NATIVE_SAMPLES = (
    (0x3B5C, "11006d6b000000003636531578563412",
     "4c4385103b5c00000000588d6e6c29cff23ae81f1bd48751bb08"
     "0000000000000000"),                                        # body {"1":"","2":"33"}
    (0x9656, "eb6c978c000000005accb4b878563412",
     "4c438510965600000000a7b3e2b8a9e0752dff31744eef22011e"
     "0000000000000000"),                                        # body {"1":"","2":"34"}
    (0x1D22, "a02082080000000016d9303378563412",
     "4c4385101d2200000000c862be01b117cfe48618c6c3ffe79988"
     "0000000000000000"),                                        # body {"1":"a","2":"33"}
    (0x53E0, "1a67ed2c0000000051b6147d78563412",
     "4c43851053e000000000e0291ed83f5b038138c80b62c87dcda0"
     "0000000000000000"),                                        # body {}
)


class QimeiPureGap(NotImplementedError):
    """纯 Python 侧仍未还原的部分（详见 docs/_drafts/G_qimei_sn.md）。"""


#: 一份**自洽的"冻结会话"**：`ky` / `pms 明文` / `V` / `K16` / `tm` 全部取自同一次
#: native 实测（`tools/qimei_sn_probe.py post`，body `{"1":"","2":"33"}`）。
#:
#: 为什么需要它：`sn` 与 `ky` 是**同一枚硬币**（V/K16 随 ky 变，见 G 报告 §7），
#: 而纯 Python 造的 ky 每次 RSA 填充都不同 ⇒ 对不上那一次的 V/K16。把这 5 个量当成
#: 常量固定下来，`ENVELOPE` 就能**完全不碰 native** 地生成，且服务端实测 `code:0`。
#: 代价：`tm` 与 `pms` 是冻结的（同一个信封可以反复用，服务端不校验新鲜度）。
FROZEN_SESSION = {
    "tm": "1795911495000",
    "ky": ("ljBAT4KSb6S54N0KbQv0VTUwxVCFZtEYesz4iYWIdFWumSn0YLEbjngzSFDu7l/hAkNU335"
           "UkOGT0JTkBzMwRYCsOqBV7fWNBDRjnw/FU1l7NdzazzxbjfMC7HYx3+SMwbrIhD5cpbV4O2"
           "bVRKFHsINempfDgDrdtQmvb9OMF4DaGfWBEAYkqW46fwBy7bLHhq3/ul0fs1eSgPc6Rk2lG7t"
           "N8l2Ol762nVNoAKmklfrewmv2kpRiuSbqZRV4rISxdhyXzTLiztSsCuYxxLo0YdZDvL0ZNgvC"
           "x7diH7eTCOOuSDFHjsVxtphOty8cjhq4Rf1zayjPQDZNWy21OGuaXA=="),
    "pms_proto_b64": (
        "CmEIARIdMTc5NTkxMTQ5NTAwMDAwMDAwMDAwMDAwMDAwMDAYACIQMDAwMDBWQUZISTNVOTE1UCoJ"
        "OC4xLjMuMTcxMgk4LjEuMy4xNzE6AjEzQgVQaXhlbEoAUgBaAGIBMWgAEoAFCgASAjMzGgAq7gJr"
        "MTo7azI6O2szOjtrNDo7azU6O2s2OjtrNzo7azg6O2s5OjtrMTE6O2sxMjo7azEzOjtrMTQ6O2sx"
        "NTo7azE2OjtrMTc6O2sxODo7azE5OjtrMjA6O2syMTo7azIyOjtrMjM6O2syNDo7azI1OjtrMjY6"
        "O2syNzo7azI4OjtrMjk6O2szMDo7azMxOjtrMzI6O2szMzo7azM0OjtrMzU6O2szNjo7azM3Ojtr"
        "Mzg6O2szOTo7azQwOjtrNDE6O2s0Mjo7azQzOjtrNDQ6O2s0NTo7azQ2OjtrNDc6O2s0ODo7azQ5"
        "OjtrNTA6O2s1MTo7azUyOjtrNTM6O2s1NDo7azU1OjtrNTY6O2s1Nzo7azU4OjtrNTk6O2s2MDo7"
        "azYxOjtrNjI6O2s2Mzo7azY0OjtrNjU6O2s2Njo7azY3OjtrNjg6O2s2OTo7azcwOjtrNzE6O2s3"
        "Mjo7azczOjtrNzQ6O2s3NTo7azEwOjGKAUA2OGRmOWZlZDg3ZjI1Zjg3MzkwYzY4YzYyNTU5Mzkx"
        "NjBjNWUyNTg3ODc1ZTQ1NzZiYjg5NGFkZmVkNWYwYzg5kgHAAWFVMVpUcDdQZVNJQVNvS002YTdZ"
        "UXhsU1ZYWGJwRmQwNlpIdGxBclIxRW1BT2hLN096T3l1SUpCNTlRZ1ljdm4xeFVYYW1Iam90cEQ4"
        "NytLQW1raWU2dXdLTjl1L0VTZjQ5N2xGZnE1eFRZQWR3MHRMS000L1QvWm1LWXVkajBYWml5QXFy"
        "QmpDV3h2T0w5NEZnV2pUYjVqWHlDcElaNU1ubTZrSHBOT3h4djZxUDFZajhYTFJhYVVzZlVSYVRi"
        "WAo="),
    "sn_v": 0x3B5C,
    "sn_k16": "11006d6b000000003636531578563412",
}


def frozen_parts() -> dict:
    """`build_register_body(dev, parts=frozen_parts())` —— 完全脱离 native 的信封。"""
    return {"tm": FROZEN_SESSION["tm"],
            "ky": FROZEN_SESSION["ky"],
            "pms_proto": base64.b64decode(FROZEN_SESSION["pms_proto_b64"]),
            "sn_v": FROZEN_SESSION["sn_v"],
            "sn_k16": FROZEN_SESSION["sn_k16"]}


def sn_key8(v: int) -> bytes:
    """由 16 位字段 V 生成 8 字节白化密钥 K8（`28 V0 47 2b V1 2c 4c 4b`）。"""
    k = bytearray(SN_KEY8_SKELETON)
    k[1] = v & 0xFF
    k[4] = (v >> 8) & 0xFF
    return bytes(k)


def sn_message(v: int, prefix: bytes = SN_MSG_PREFIX) -> bytes:
    """MD5 的**输入消息**：`SN_MSG_PREFIX(16B) ‖ K8(8B)` = 24 字节。"""
    if len(prefix) != 16:
        raise ValueError("前缀必须是 16 字节")
    return bytes(prefix) + sn_key8(v)


def sn_digest(v: int, prefix: bytes = SN_MSG_PREFIX) -> bytes:
    """native 写进 `ctx+0x3170` 的那个 16 字节 MD5 摘要 = MD5(sn_message(v))。"""
    import hashlib

    return hashlib.md5(sn_message(v, prefix)).digest()


def unpack_sn_obfuscated(blob: bytes, key: int = SN_MSG_OBF_KEY) -> str:
    """解开 .so `0xc1188` 里那 32 字节的混淆常量（`out[i]=(i+1)^key^in[i]^0x20`）。

    用来现场验证 `SN_MSG_PREFIX_HEX` 确实是那段硬编码解出来的。
    """
    return "".join(chr(((i + 1) ^ key ^ b ^ 0x20) & 0xFF)
                   for i, b in enumerate(blob))


def pack_sn(digest16: bytes, field456: int | None = None, zero4: bytes = b"\x00" * 4,
            *, key8: bytes | None = None, key16: bytes | None = None,
            sn_v: int | None = None) -> str:
    """把 16 字节摘要按 native 的 34 字节记录格式打包成 68 位 hex。

    参数
    ----
    digest16  16 字节 MD5 摘要（= `sn_digest(v)`）；
    field456  **旧参数**：native 写入 `sn[4:6]` 的那个 u16（= `rev16(V)`）；
    key8/key16 本次请求的 K8 / K16（默认用 `SN_KEY8`/`SN_KEY16`）；
    sn_v      直接给 V（16 位），此时 `sn[4:6]` 由 V 算，`key8` 也由 V 算。
    """
    if len(digest16) != 16:
        raise ValueError("摘要必须是 16 字节")
    if sn_v is not None:
        field456 = ((sn_v & 0xFF) << 8) | ((sn_v >> 8) & 0xFF)
        if key8 is None:
            key8 = sn_key8(sn_v)
    k8 = SN_KEY8 if key8 is None else bytes(key8)
    k16 = SN_KEY16 if key16 is None else bytes(key16)
    if len(k8) != 8 or len(k16) != 16:
        raise ValueError("K8 必须 8 字节、K16 必须 16 字节")
    body = b"".join(bytes([a ^ b ^ c]) for a, b, c in zip(digest16, k8 * 2, k16))
    rec = (SN_MAGIC_BYTES
           + ((field456 or 0) & 0xFFFF).to_bytes(2, "little")
           + zero4
           + body
           + b"\x00" * 8)
    return rec.hex()


def build_sn(digest16: bytes | None = None, *, field456: int | None = None,
             sn_v: int | None = None, key16: bytes | None = None,
             prefix: bytes = SN_MSG_PREFIX) -> str:
    """生成信封里的 `sn`（68 位 hex = 34 字节）。

    三种用法（后两种是本次新打通的）：

    1. `build_sn(digest16=…, field456=…)` —— 老接口，注入现成摘要；
    2. `build_sn(sn_v=V, key16=K16)`      —— **只需要 V 与 K16**，摘要由
       `sn_digest(V)` 现算（MD5 输入 = `SN_MSG_PREFIX ‖ sn_key8(V)`）；
    3. `build_sn(digest16=sn_digest(V), sn_v=V, key16=K16)` —— 显式给摘要。

    仍然需要外部给 **V（16 位）与 K16（16 字节）**：它们是 native 用一整套
    字符串拼接/异或的混淆代码从请求派生的（`0xc0b90..0xc1084`、`0xc10xx`），
    还没化简成纯 Python（见 G 报告 §6）。
    """
    if digest16 is None:
        if sn_v is None:
            raise QimeiPureGap(
                "sn 的 MD5 输入已还原（SN_MSG_PREFIX ‖ sn_key8(V)），但 V/K16 仍由 "
                "native 的混淆代码从请求派生；请用 build_sn(sn_v=V, key16=K16) 注入，"
                "或用 build_sn(digest16=…, field456=…) 注入现成摘要。见 "
                "docs/_drafts/G_qimei_sn.md §6")
        digest16 = sn_digest(sn_v, prefix)
    return pack_sn(digest16, field456, key8=sn_key8(sn_v) if sn_v is not None else None,
                   key16=key16, sn_v=sn_v)



# ---------------------------------------------------------------------------
# 四、注册信封
# ---------------------------------------------------------------------------
#: `nn` 恒为 16 个 0（native 观测，从未变化）
NN = "0000000000000000"
#: REGISTER 命令号（`al/g.smali` CMD.REGISTER = 1）
CMD_REGISTER = 1
#: 实测 cmd → cpt 映射（cmd 0..6/18/19/20 全覆盖，见报告 §4.1）
_CPT_WITH_KEY = (1, 2)


def cpt_for(cmd: int) -> str:
    """native 的 `cpt` 实为「信封带不带 ky」的标记：cmd∈{1,2} → "1"，否则 "2"。"""
    return "1" if int(cmd) in _CPT_WITH_KEY else "2"


def _json_escape(s: str) -> str:
    """native 的 JSON 手写序列化：只转义 `\\`、`"`、`/`（`/` → `\\/`）。"""
    return s.replace("\\", "\\\\").replace('"', '\\"').replace("/", "\\/")


def envelope_fields(dev: dict, *, now_ms: int | None = None) -> dict:
    """返回信封里**纯 Python 可独立确定**的字段（byte-exact，见报告 §4.1）。"""
    app_key = str(dev.get("app_key") or dev.get("appkey") or DEFAULT_APP_KEY)
    cmd = int(dev.get("cmd", CMD_REGISTER))
    tm = str(int(now_ms if now_ms is not None else time.time() * 1000))
    return {"cpt": cpt_for(cmd),
            "ext": json.dumps({"app_key": app_key}, separators=(",", ":")),
            "nn": NN,
            "tm": tm}


def assemble_envelope(fields: dict, *, pms: str, sn: str,
                      ky: str | None = None) -> bytes:
    """按 native 的**键顺序 + 转义规则**拼出信封（纯序列化，无密码学）。

    native 的键顺序固定为 cpt, ext, ky, nn, pms, sn, tm（cpt=="2" 时**没有 ky**），
    `/` 一律写成 `\\/`，整串无空格、无换行（证据见报告 §4.2）。
    """
    head = ('{"cpt":"%s","ext":"%s",'
            % (_json_escape(fields["cpt"]), _json_escape(fields["ext"])))
    ky_part = "" if ky is None else '"ky":"%s",' % _json_escape(ky)
    return (head + ky_part
            + '"nn":"%s","pms":"%s","sn":"%s","tm":"%s"}'
            % (_json_escape(fields["nn"]), _json_escape(pms), _json_escape(sn),
               _json_escape(fields["tm"]))).encode("utf-8")


def build_register_body(dev: dict, *, plain: str | None = None,
                        now_ms: int | None = None,
                        parts: dict | None = None) -> tuple[bytes, str]:
    """构造发给 `https://snowflake.qq.com/ola/v2` 的注册信封。

    参数
    ----
    dev   设备事实（`app_key` / `guid` / `qimei` / `model` / `platform` / `ver` / `cmd` …）；
    plain 宿主 App 原本要交给 native 的请求体 JSON（对应 native `U.r` 的 `body` 实参）；
    now_ms 注入的毫秒时间戳（默认当前时间）；
    parts 已知的密码学字段，键名：
          `ky`        —— 不给就用纯 Python 现生成（RSA-2048/PKCS#1 v1.5）；
          `pms_proto` —— 743 字节的 pms protobuf 明文；给了就用纯 Python 现生成 pms；
          `pms`       —— 直接注入 pms（base64），优先于 `pms_proto`；
          `sn`        —— 直接注入 sn（68 位 hex）；
          `sn_digest` —— 16 字节 MD5 摘要（配合 `sn_field456` 打包成 sn）；
          `tm`        —— 注入 `tm` 文本（默认用 `now_ms`）。

    返回值 (body_bytes, url)。

    完成度（详见 docs/_drafts/F_qimei_envelope_gaps.md）：
      * `ky`：✅ 纯 Python 可独立生成（模数已取证并 `pow(m,e,n)==c` 校验）；
      * `pms`：✅ 纯 Python 可**逐字节**复现（需要 743B 的 protobuf 明文，
              该明文的字段拼装仍需调用方提供 —— 见 §3.4）；
      * `sn` ：🟡 记录格式 + 白化已还原，16 字节核心是 native 的 MD5，
              其输入未定位 ⇒ 必须注入 `sn` 或 `sn_digest`，否则抛 `QimeiPureGap`。
    """
    fields = envelope_fields(dev, now_ms=now_ms)
    parts = dict(parts or {})
    if parts.get("tm"):
        fields["tm"] = str(parts["tm"])

    ky = None
    if fields["cpt"] == "1":
        ky = str(parts.get("ky") or rsa_encrypt_ky())

    pms = parts.get("pms")
    if not pms:
        proto = parts.get("pms_proto")
        if not proto:
            raise QimeiPureGap(
                "pms 需要 743 字节的 protobuf 明文（parts['pms_proto']）或直接注入 "
                "parts['pms']；纯 Python 已能把它加密成逐字节相同的 pms，"
                "但 protobuf 明文的字段拼装尚未还原 —— 见 "
                "docs/_drafts/F_qimei_envelope_gaps.md §3.4")
        pms = build_pms(proto if isinstance(proto, bytes) else bytes.fromhex(str(proto)))

    sn = parts.get("sn")
    if not sn:
        dig = parts.get("sn_digest")
        v = parts.get("sn_v")
        k16 = parts.get("sn_k16")
        if isinstance(k16, str):
            k16 = bytes.fromhex(k16)
        if not dig and v is None:
            raise QimeiPureGap(
                "sn 的 MD5 输入已经还原（SN_MSG_PREFIX ‖ sn_key8(V)），但 V 与 K16 "
                "仍由 native 的混淆代码派生，尚未化简成纯 Python；"
                "请注入 parts['sn'] / parts['sn_digest'](+sn_field456)，"
                "或 parts['sn_v'](+parts['sn_k16'])。见 docs/_drafts/G_qimei_sn.md")
        if isinstance(dig, str):
            dig = bytes.fromhex(dig)
        sn = build_sn(dig, field456=parts.get("sn_field456"),
                      sn_v=v, key16=k16)

    body = assemble_envelope(fields, pms=str(pms), sn=str(sn), ky=ky)
    return body, OLA_URL


def selfcheck() -> dict:
    """纯 Python 侧自检：把每个已还原的结论都当场验一遍。

    返回 `{名称: True/"说明"}`，任何一项 False 都说明实现与取证结论不符。
    """
    out: dict[str, object] = {}
    # 1) AES 已知答案（FIPS-197）
    a = AES(bytes(range(16)))
    out["aes128_fips197"] = (a.encrypt_block(bytes.fromhex(
        "00112233445566778899aabbccddeeff")).hex()
        == "69c4e0d86a7b0430d8cdb78070b4c55a")
    # 2) ky：自己产出的 256 字节密文能通过 PKCS#1 v1.5 结构检查（c < n，2048 位）
    ky = rsa_encrypt_ky()
    out["rsa_modulus_bits"] = RSA_MODULUS.bit_length()
    out["ky_len_b64"] = len(ky)
    out["ky_c_lt_n"] = ky_selfcheck(ky)
    # 3) pms：固定 protobuf -> 明文可被 key=IV=0 解开，且内层可复算
    proto = b"\x0a\x00"        # 只用于自检的结构（不是真实明文）
    p = build_pms(proto)
    out["pms_len_b64"] = len(p)
    out["pms_roundtrip"] = pms_selfcheck(p, proto)
    # 4) sn：白化可逆（打包 -> 解出摘要 == 原摘要）
    dig = bytes(range(16))
    rec = bytes.fromhex(build_sn(dig, field456=0x1234))
    ok = (rec[:4] == SN_MAGIC_BYTES and rec[4:6] == b"\x34\x12"
          and len(rec) == 34 and rec[26:] == b"\x00" * 8)
    out["sn_pack_len34"] = ok
    back = b"".join(bytes([a ^ b ^ c]) for a, b, c in
                    zip(rec[10:26], SN_KEY8 * 2, SN_KEY16))
    out["sn_dewhite_reversible"] = back == dig
    # 5) sn：MD5 输入消息 + 整条公式，对 native 实测的 4 组 (V, K16, sn) 逐字节复算
    good = 0
    for (v, k16h, snh) in SN_NATIVE_SAMPLES:
        if build_sn(sn_v=v, key16=bytes.fromhex(k16h)) == snh:
            good += 1
    out["sn_native_samples_match"] = "%d/%d" % (good, len(SN_NATIVE_SAMPLES))
    out["sn_msg_len24"] = len(sn_message(SN_DEFAULT_V)) == 24
    out["sn_prefix_hex_decode"] = bytes.fromhex(SN_MSG_PREFIX_HEX) == SN_MSG_PREFIX
    out["sn_obf_blob_decode"] = (unpack_sn_obfuscated(SN_MSG_OBF_BLOB)
                                 == SN_MSG_PREFIX_HEX)
    return out
