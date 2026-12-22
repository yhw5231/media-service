"""腾讯视频 ckey 生成 —— 纯 Python 实现（无 unicorn / 无 .so / 无 subprocess）。

对等替换 ``server.ckey_native``：同样的函数名、同样的签名、同样的返回字符串。

    available_phone() -> True
    make_ckey_phone(guid, vid="", platform="10201", ts=None, encrypt_ver="5.1", **kw) -> str
    make_ckey_tv(guid, vid="", platform="10201", ts=None, encrypt_ver="4.2", **kw) -> str
    ck_version() -> "ckey.5104.5.1.002"
    ck_version_phone() -> "ckey.5104.5.1.002"
    verify_ckey(text, ttl=300) -> dict | None      # 生成路径的严格逆运算
    parse_phone_plaintext(plain) -> dict           # 只解明文记录（调试用）
    decrypt_phone_cipher(ct) -> bytes              # 只解分组密码（调试用）

``verify_ckey`` 是本模块生成路径的**逆运算**（真算法校验，不依赖 .so/unicorn）：
自定义 base64 解码 → XTEA 双重链接反推 → 用明文首个 ``BE16`` 定位明文 →
校验魔数/字段链/尾部 ``BE32`` 记录校验 → ``ts`` 时间窗。任一环节不符返回 ``None``。
它同时能验**原生库直出的 ckey**（已用 20 组 native 产物交叉验证）。

算法（手机版 arm64 libckeygenerator.so，ckey.5104.5.1.002）
-------------------------------------------------------------
1. 拼一段**明文记录** P（见 ``_build_record``）：BE16 长度 + 若干定长大端整数 +
   一串 ``BE16 len + bytes`` 的字符串字段。
2. 用 bionic ``rand()``（srand(1) 起 9 次）造 8 字节 IV + 1 字节前缀：
   ``IV[0] = (rand()&0xF8) | pad``。
3. 明文流 = ``[r] + P``，零填充到 8 的整数倍；再前置一个 IV 块，逐块做
   **16 轮 XTEA 变体**（delta=0x9E3779B9，sum 从 delta 起），块间是
   ``S_i = raw_i ^ out_{i-1}``、``out_i = TEA(S_i) ^ S_{i-1}`` 的双重链接。
4. 记录 = 8 字节 srand(ts) 后 4 个 ``rand()%255`` 的混淆块 + 密文 + BE32 校验，
   最后用自定义字母表 base64（``..._-``，无 ``=`` 填充）编码。

密钥固定来自 .so 的 .rodata @0x44271（16 字节），无外部依赖。

参数速查（还原报告 docs/_drafts/C_ckey_pure.md 有完整证据）
------------------------------------------------------------
* 分组密码：**16 轮 XTEA 固定索引变体**，``delta = 0x9E3779B9``，``sum`` 从 delta 起；
  密钥 = ``.rodata 0x44271`` 的 16 字节，按大端切成 ``k0..k3``（= ``PHONE_KEY``）。
* 块间：``S_i = raw_i ^ C_{i-1}``，``C_i = XTEA(S_i) ^ S_{i-1}``（``C_0 = S_0 = 0``）。
* 随机前缀：``pad+3`` 字节（``pad = (-(明文长+2)) % 8``，首字节低 3 位存 pad）。
* base64 字母表：``A-Za-z0-9`` + **``-``(62) + ``_``(63)** —— 与标准 base64url 相反。
* ``hash131``：``h = 0; for b: h = (h*131 + b) & 0xFFFFFFFF``，最后 ``& 0x7FFFFFFF``。
* 记录校验：``h = (明文长-2) >> 8``，再对 ``明文[1:]`` 做 hash131，``BE32`` 附在密文后。
* 长度：密文 = ``8 * ceil((明文长 + pad + 3) / 8)``，最终字符数 = 无填充 base64 长度。
* 闸门：``ts <= 0`` 原生直接返回空（本模块与 ``ckey_native`` 一样抛 ``ValueError``）。
"""

from __future__ import annotations

import struct
import threading
import time

__all__ = [
    "available_phone",
    "available",
    "make_ckey_phone",
    "make_ckey_tv",
    "make_ckey",
    "verify_ckey",
    "parse_phone_plaintext",
    "decrypt_phone_cipher",
    "build_phone_plaintext",
    "phone_cipher",
    "ck_version",
    "ck_version_phone",
    "CKeyError",
    "CKeyFormatError",
    "CKEY_VERSION",
    "PHONE_KEY",
]

#: 手机版原生 getCKeyVersion() 的返回值
CKEY_VERSION = "ckey.5104.5.1.002"

#: TV 版（armeabi）自报版本；纯 Python 版尚未还原该腿
CKEY_VERSION_TV = "ckey.42.2.2.1"

CKeyError = RuntimeError


# ===========================================================================
#  .so 静态常量
# ===========================================================================
#: 手机版 XTEA 变体密钥：libckeygenerator.so(arm64) .rodata vaddr 0x44271，16 字节
PHONE_KEY = bytes.fromhex("89bc47092cdd9671454bc11e4dc15360")
_PHONE_K = struct.unpack(">IIII", PHONE_KEY)

#: XTEA 黄金分割常量
DELTA = 0x9E3779B9
#: 轮数（反汇编 mov w9,#0x10；sum 初值 = DELTA，每轮 += DELTA）
ROUNDS = 16

#: 记录头里的固定魔数（.rodata 0x4426c 附近，反汇编 mov w10,#0x2f9a / movk #0x4db9）
MAGIC = 0x4DB92F9A

#: 自定义 base64 字母表：.rodata vaddr 0x442ba（注意末两位是 '_' 然后 '-'，
#: 即比标准 base64url 的 "-_" 顺序相反）
B64_ALPHA = ("ABCDEFGHIJKLMNOPQRSTUVWXYZ"
             "abcdefghijklmnopqrstuvwxyz"
             "0123456789_-")

#: 记录里出现的固定串：0x9ed4() 在全局状态为空时构造出 "4"
_STATE_TOKEN = b"4"

#: 无设备状态时 __system_property_get("ro.serialno") 返回空 ⇒ 代码回落成 "null"
_SERIALNO_FALLBACK = b"null"

#: 原生断言：mode <= 10（反汇编 cmp w28,#0xa / b.le）
MODE_MAX = 10

#: ckey_native 的默认整型槽（DEFAULT_INTS_PHONE）
DEFAULT_INTS = (1, 2, 3, 4, 5, 6, 7, 8)
#: ckey_native 的默认 int 参数
DEFAULT_INT_A = 7
DEFAULT_INT_B = 8
DEFAULT_INT_C = 9
DEFAULT_MODE = 1

#: ckey_native 的 DEFAULT_SS
DEFAULT_SS = "0123456789abcdef"
#: 原生断言：ss 长度只能是 8 或 16（ckey_native.PHONE_SS_LEN）
PHONE_SS_LEN = (8, 16)


# ===========================================================================
#  bionic rand()（TYPE_3 加法反馈，rand/srand 与 random/srandom 同源）
# ===========================================================================
class BionicRand:
    """bionic ``srand()/rand()` 的逐位复刻（与 ckey_native._Random 等价）。"""

    __slots__ = ("r", "f", "b")

    def __init__(self, seed=1):
        self.r = [0] * 344
        self.f = 0
        self.b = 0
        self.seed(seed)

    def seed(self, s):
        r = self.r
        r[0] = s & 0xFFFFFFFF
        for i in range(1, 31):
            hi, lo = divmod(r[i - 1], 127773)
            word = 16807 * lo - 2836 * hi
            if word < 0:
                word += 2147483647
            r[i] = word
        self.f = 3
        self.b = 0
        for _ in range(310):
            self.next()

    def next(self):
        r = self.r
        r[self.f] = (r[self.f] + r[self.b]) & 0xFFFFFFFF
        out = (r[self.f] >> 1) & 0x7FFFFFFF
        self.f = 0 if self.f + 1 >= 31 else self.f + 1
        self.b = 0 if self.b + 1 >= 31 else self.b + 1
        return out


# ===========================================================================
#  XTEA 变体（16 轮，sum 从 DELTA 起）
# ===========================================================================
_M32 = 0xFFFFFFFF


def _xor(a, b):
    return bytes(x ^ y for x, y in zip(a, b))


def _tea_encrypt(block, k=_PHONE_K):
    """8 字节块 → 8 字节块。v0/v1 为大端 32 位；sum 初值 = DELTA。"""
    v0, v1 = struct.unpack(">II", block)
    s = DELTA
    k0, k1, k2, k3 = k
    for _ in range(ROUNDS):
        v0 = (v0 + ((((v1 << 4) & _M32) + k0) ^ ((v1 + s) & _M32)
                    ^ (((v1 >> 5) + k1) & _M32))) & _M32
        v1 = (v1 + ((((v0 << 4) & _M32) + k2) ^ ((v0 + s) & _M32)
                    ^ (((v0 >> 5) + k3) & _M32))) & _M32
        s = (s + DELTA) & _M32
    return struct.pack(">II", v0, v1)


def _tea_decrypt(block, k=_PHONE_K):
    v0, v1 = struct.unpack(">II", block)
    k0, k1, k2, k3 = k
    for i in range(ROUNDS - 1, -1, -1):
        s = ((i + 1) * DELTA) & _M32
        v1 = (v1 - ((((v0 << 4) & _M32) + k2) ^ ((v0 + s) & _M32)
                    ^ (((v0 >> 5) + k3) & _M32))) & _M32
        v0 = (v0 - ((((v1 << 4) & _M32) + k0) ^ ((v1 + s) & _M32)
                    ^ (((v1 >> 5) + k1) & _M32))) & _M32
    return struct.pack(">II", v0, v1)


# ===========================================================================
#  自定义 base64（无填充）
# ===========================================================================
def b64_enc(data):
    a = B64_ALPHA
    out = []
    n = len(data)
    i = 0
    while i + 3 <= n:
        x, y, z = data[i], data[i + 1], data[i + 2]
        out.append(a[x >> 2])
        out.append(a[((x << 4) | (y >> 4)) & 0x3F])
        out.append(a[((y << 2) | (z >> 6)) & 0x3F])
        out.append(a[z & 0x3F])
        i += 3
    rem = n - i
    if rem == 1:
        x = data[i]
        out.append(a[x >> 2])
        out.append(a[(x << 4) & 0x3F])
    elif rem == 2:
        x, y = data[i], data[i + 1]
        out.append(a[x >> 2])
        out.append(a[((x << 4) | (y >> 4)) & 0x3F])
        out.append(a[(y << 2) & 0x3F])
    return "".join(out)


def b64_dec(text):
    rev = {c: i for i, c in enumerate(B64_ALPHA)}
    out = bytearray()
    acc = 0
    nbits = 0
    for ch in text:
        acc = (acc << 6) | rev[ch]
        nbits += 6
        if nbits >= 8:
            nbits -= 8
            out.append((acc >> nbits) & 0xFF)
    return bytes(out)


# ===========================================================================
#  哈希（h = h*131 + b，最后 & 0x7FFFFFFF）
# ===========================================================================
def _hash131(data):
    h = 0
    for b in data:
        h = (h * 0x83 + b) & _M32
    return h & 0x7FFFFFFF


# ===========================================================================
#  ss 字段：16 个十六进制字符 → 8 字节；8 字符 → 原样 8 字节
# ===========================================================================
def _nibble(c):
    """单个 ASCII 字符 → 半字节。

    复刻 .so 里 0xD0FC..0xD318 的向量化换算（三路 cmhi 掩码选中
    digit / A-F / a-f 分支），非十六进制字符三个分支都不命中，结果恒为 0
    —— 该结论用 oracle 对全部 256 个字节值逐一实测确认。
    """
    if 0x30 <= c <= 0x39:            # '0'..'9'
        return c - 0x30
    if 0x41 <= c <= 0x46:            # 'A'..'F'
        return c - 0x37
    if 0x61 <= c <= 0x66:            # 'a'..'f'
        return c - 0x57
    return 0


def _ss_bytes(ss):
    raw = ss.encode("utf-8") if isinstance(ss, str) else bytes(ss)
    if len(raw) == 8:
        return raw
    if len(raw) == 16:
        return bytes(((_nibble(raw[2 * i]) << 4) | _nibble(raw[2 * i + 1])) & 0xFF
                     for i in range(8))
    raise ValueError("ss 长度必须是 8 或 16，当前 %d" % len(raw))


# ===========================================================================
#  明文记录组装（对应 0xCB7C 里往 sp+0x7A8 写的那段）
# ===========================================================================
def _be16(v):
    return struct.pack(">H", v & 0xFFFF)


def _be32(v):
    return struct.pack(">I", v & 0xFFFFFFFF)


def _field(data):
    return _be16(len(data)) + data


def build_phone_plaintext(guid, vid="", platform="10201", qimei="", ss=None,
                          encrypt_ver="5.1", ts=0, ints=None,
                          int_a=DEFAULT_INT_A, int_b=DEFAULT_INT_B,
                          int_c=DEFAULT_INT_C, mode=DEFAULT_MODE,
                          state_token=_STATE_TOKEN):
    """返回原生 0xCB7C 喂给 0xBF48 的那段明文（bytes）。

    布局（全部来自反汇编 + oracle 解密双向确认）::

        off 0    BE16  总长-2
        off 2    BE32  int_c | (int_a<<8)
        off 6    4B    魔数 0x4DB92F9A（按小端落盘 → 9A 2F B9 4D）
        off 10   BE32  int_b
        off 14   BE32  hash(状态串A)          # 无状态 ⇒ 0
        off 18   BE32  ts（低 32 位）
        ...      BE16+bytes qimei / platform / guid / vid / "4"
                 BE32 hash(状态串B) / BE32 hash("null")
                 BE32 ints 位图 + 每个 != -1 的 BE32
                 BE16+bytes 状态串C / 状态串D
                 BE16(8) + ss 的 8 字节
                 BE16+bytes encrypt_ver / 状态串E / 状态串F
    """
    if ints is None:
        ints = DEFAULT_INTS
    mode = int(mode)
    if mode > MODE_MAX:
        raise CKeyError("mode 必须 <= %d（原生断言），当前 %d" % (MODE_MAX, mode))
    ts32 = int(ts) & 0xFFFFFFFF

    g = guid.encode("utf-8") if isinstance(guid, str) else bytes(guid)
    v = vid.encode("utf-8") if isinstance(vid, str) else bytes(vid)
    p = platform.encode("utf-8") if isinstance(platform, str) else bytes(platform)
    q = qimei.encode("utf-8") if isinstance(qimei, str) else bytes(qimei)
    ver = (encrypt_ver or "").encode("utf-8") if isinstance(encrypt_ver, str) \
        else bytes(encrypt_ver or b"")
    ssb = _ss_bytes(ss if ss else DEFAULT_SS)

    body = bytearray()
    body += b"\x00\x00"                       # 长度占位，最后回填
    body += _be32((int_c & 0xFF) | ((int_a & 0xFF) << 8))
    body += struct.pack("<I", MAGIC)          # 注意：原生这里没有 rev，按小端落盘
    body += _be32(int_b)
    body += _be32(_hash131(b""))              # 状态串 A（空）
    body += _be32(ts32)
    body += _field(q)
    body += _field(p)
    body += _field(g)
    body += _field(v)
    body += _field(state_token)
    body += _be32(_hash131(b""))              # 状态串 B（空）
    body += _be32(_hash131(_SERIALNO_FALLBACK))
    mask = 0
    tail_ints = bytearray()
    for i in range(min(mode, len(ints))):
        val = int(ints[i])
        if val == -1:
            continue
        mask |= 1 << i
        tail_ints += _be32(val)
    body += _be32(mask)
    body += tail_ints
    body += _field(b"")                       # 状态串 C
    body += _field(b"")                       # 状态串 D
    body += _field(ssb)                       # 8 字节
    body += _field(ver)
    body += _field(b"")                       # 状态串 E
    body += _field(b"")                       # 状态串 F

    body[0:2] = _be16(len(body) - 2)
    return bytes(body)


# ===========================================================================
#  加密（对应 0xBF48）
# ===========================================================================
def _random_prefix(pad, rng):
    """反汇编 0xBF70..0xC0C8 的"随机前缀"：共 pad+3 字节。

    ``iv[0] = (rand() & 0xF8) | pad``，随后 pad 字节来自 prologue 循环，
    再 2 字节来自 w28<3 的派发循环；两者合起来就是把 pad+3 个 rand() 字节
    连续写进 S 缓冲（写满 8 字节就冲出一个分组）。
    """
    n = pad + 3
    buf = bytearray(n)
    for i in range(n):
        v = rng.next()
        buf[i] = ((v & 0xF8) | pad) if i == 0 else (v & 0xFF)
    return bytes(buf)


def phone_random_prefix(pad, seed=1):
    """独立版本（自带 PRNG），便于单测。"""
    return _random_prefix(pad, BionicRand(seed))


def _cipher_stream(prefix, plain):
    """prefix + 明文 + 零填充 → 逐块加密（双重链接）。"""
    stream = bytearray(prefix)
    stream += plain
    rem = len(stream) % 8
    if rem:
        stream += b"\x00" * (8 - rem)

    out = bytearray()
    s_prev = b"\x00" * 8          # S_0（第一块的输出异或用它 = 0）
    o_prev = b"\x00" * 8          # 第一块没有"前置密文"
    for i in range(0, len(stream), 8):
        raw = bytes(stream[i:i + 8])
        s = _xor(raw, o_prev)
        blk = _xor(_tea_encrypt(s), s_prev)
        out += blk
        o_prev = blk
        s_prev = s
    return bytes(out)


def phone_cipher(plain, seed=1):
    """明文 → (ciphertext, prefix)。

    ciphertext 长度 = 8*ceil((len(plain)+pad+3)/8)，pad = (-(len(plain)+2)) % 8。
    """
    pad = (8 - ((len(plain) + 10) % 8)) % 8
    prefix = phone_random_prefix(pad, seed)
    return _cipher_stream(prefix, plain), prefix


def _record_hash(plain):
    """记录尾部 4 字节校验：h 初值 = (len-2)>>8，遍历 plain[1:]。"""
    n = len(plain)
    h = (n - 2) >> 8
    for b in plain[1:]:
        h = (h * 0x83 + b) & _M32
    return h & 0x7FFFFFFF


def _suffix(ts, rng=None):
    """srand(ts) 之后 4 个 rand()%255 组成的 8 字节混淆块。

    ``rng`` 传入时复用同一个 PRNG（原生就是全局状态：先 srand(ts) 再取 4 次），
    这样 ``reseed=False`` 的连续调用也能与原生保持一致。
    """
    rng = rng if rng is not None else BionicRand()
    rng.seed(int(ts) & 0xFFFFFFFF)
    b = [rng.next() % 255 for _ in range(4)]
    return bytes(b + [b[0] ^ 0x6A, b[1] ^ 0x66, b[2] ^ 0x10, b[3] ^ 0xFE])


#: 全局 PRNG（原生 .so 里也是全局状态；reseed=True 时每次复位到 seed）
_RNG = BionicRand()
_RNG0 = 1
_LOCK = threading.Lock()


# ===========================================================================
#  对外接口（与 ckey_native 同名同签名）
# ===========================================================================
def available_phone():
    return True


def available():
    return True


def ck_version_phone():
    return CKEY_VERSION


def ck_version():
    return CKEY_VERSION


def _pick_ss(ss):
    """与 ckey_native.make_ckey_phone 一致：空或长度不是 8/16 时回落到默认值。"""
    if not ss:
        return DEFAULT_SS
    if len(ss) not in PHONE_SS_LEN:
        return DEFAULT_SS
    return ss


def make_ckey_phone(guid, vid="", platform="10201", ts=None, encrypt_ver="5.1",
                    qimei="", *, ss=None, reseed=True, ints=None,
                    int_a=DEFAULT_INT_A, int_b=DEFAULT_INT_B, int_c=DEFAULT_INT_C,
                    mode=DEFAULT_MODE, seed=1, **_kw):
    """生成手机版 ckey（等价于 ckey_native.make_ckey_phone）。

    ``ts`` 必须 > 0，否则与 ``ckey_native`` 一样抛 ``ValueError``。
    ``reseed=True``（默认）时每次把全局 PRNG 复位到 ``seed``（原生里是 1），
    因此同输入同输出；``reseed=False`` 则延续上一次调用留下的 PRNG 状态，
    与原生连续调用的行为一致。
    """
    global _RNG
    ts = int(ts if ts is not None else time.time())
    if ts <= 0:
        # 原生对 x3<=0 直接返回空；ckey_native 的包装层把它变成 ValueError。
        # 这里保持与 ckey_native.make_ckey_phone 完全一致的语义（含报错文案）。
        raise ValueError("ts 必须为正（原生对 x3<=0 直接返回空）")
    plain = build_phone_plaintext(guid, vid, platform, qimei, _pick_ss(ss),
                                  encrypt_ver, ts, ints=ints, int_a=int_a,
                                  int_b=int_b, int_c=int_c, mode=mode)
    with _LOCK:
        if reseed:
            _RNG.seed(seed)
        pad = (8 - ((len(plain) + 10) % 8)) % 8
        prefix = _random_prefix(pad, _RNG)      # 0xBF48 的 pad+3 次 rand()
        ct = _cipher_stream(prefix, plain)
        sfx = _suffix(ts, _RNG)                 # 0xCB7C 的 srand(ts) + 4 次 rand()
    rec = sfx + ct + _be32(_record_hash(plain))
    return b64_enc(rec)


def make_ckey_tv(guid, vid="", platform="10201", ts=None, encrypt_ver="4.2",
                 **_kw):
    """TV 版（armeabi / arm32）：尚未还原，显式报错，绝不返回假值。

    已确认的事实（详见 docs/_drafts/C_ckey_pure.md §7）：
    * ``ckey_native.make_ckey_tv`` 在本仓库里默认必崩，原因是
      ``SO_CANDIDATES`` 把 arm64 库排在第一位、而 TV 走 arm32 引擎；
      把 ``TV_CKEY_SO`` 指到 ``replica/lib/libckeygenerator_arm32.so`` 之后
      oracle 是可用的（``--01`` + 148 字符）。
    * TV 的分组密码与手机版同族：16 轮、delta=0x9E3779B9、sum 从 delta 起，
      但密钥是 TV .rodata @0x1ea84 的另一组 16 字节。
    * 尚未映射出来的部分：明文记录布局 / 外层拼装 / 尾部校验，因此不做实现。
    """
    raise NotImplementedError(
        "TV 版 ckey（armeabi libckeygenerator.so, ckey.42.2.2.1）的纯 Python 实现尚未完成："
        "分组密码已确认与手机版同族（16 轮 XTEA 变体，密钥在 TV .rodata 0x1ea84），"
        "但明文记录布局与外层拼装尚未映射完整，所以不做近似实现。"
        "本仓库里 ckey_native.make_ckey_tv 默认也不可用（它会加载 *_arm64.so），"
        "把 TV_CKEY_SO 指到 replica/lib/libckeygenerator_arm32.so 才能拿到 oracle。"
        "详见 docs/_drafts/C_ckey_pure.md §7。")


#: 兼容别名（与 ckey_native 一致：make_ckey 指 TV 版）
make_ckey = make_ckey_tv


# ===========================================================================
#  解包 / 校验（verify_ckey）—— 生成路径的严格逆运算
# ===========================================================================
#: 记录里那 4 字节魔数在明文中的字节形态
_MAGIC_LE = struct.pack("<I", MAGIC)
#: 8 字节混淆块后半段与前半段的固定异或掩码（0xCB7C: 0xD518..0xD5D0）
_SUFFIX_MASK = (0x6A, 0x66, 0x10, 0xFE)


class CKeyFormatError(ValueError):
    """ckey 结构不合法（供 verify_ckey 内部使用，正常不会外泄）。"""


def _rd16(buf, off, what):
    if off + 2 > len(buf):
        raise CKeyFormatError("越界读取 BE16(%s) @%d" % (what, off))
    return struct.unpack_from(">H", buf, off)[0], off + 2


def _rd32(buf, off, what):
    if off + 4 > len(buf):
        raise CKeyFormatError("越界读取 BE32(%s) @%d" % (what, off))
    return struct.unpack_from(">I", buf, off)[0], off + 4


def _rd_field(buf, off, what):
    n, off = _rd16(buf, off, what + ".len")
    if off + n > len(buf):
        raise CKeyFormatError("越界读取字段 %s（len=%d）@%d" % (what, n, off))
    return bytes(buf[off:off + n]), off + n


def _text(raw):
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise CKeyFormatError("字段不是合法 UTF-8")


def parse_phone_plaintext(plain):
    """把 ``build_phone_plaintext()`` 的字节流解析回字段字典（严格校验）。

    任何结构不符 → ``CKeyFormatError``。``verify_ckey()`` 会把它变成 ``None``。
    """
    plain = bytes(plain)
    n = len(plain)
    if n < 22:
        raise CKeyFormatError("明文太短（%d）" % n)

    total, off = _rd16(plain, 0, "total")
    if total != n - 2:
        raise CKeyFormatError("长度字段 %d 与实际 %d 不符" % (total, n - 2))

    ab, off = _rd32(plain, off, "int_a/c")
    if plain[off:off + 4] != _MAGIC_LE:
        raise CKeyFormatError("魔数不符：%s" % plain[off:off + 4].hex())
    off += 4
    int_b, off = _rd32(plain, off, "int_b")
    hash_a, off = _rd32(plain, off, "hash_a")
    ts, off = _rd32(plain, off, "ts")

    qimei, off = _rd_field(plain, off, "qimei")
    platform, off = _rd_field(plain, off, "platform")
    guid, off = _rd_field(plain, off, "guid")
    vid, off = _rd_field(plain, off, "vid")
    token, off = _rd_field(plain, off, "token")
    hash_b, off = _rd32(plain, off, "hash_b")
    hash_serial, off = _rd32(plain, off, "hash_serial")
    mask, off = _rd32(plain, off, "ints_mask")

    ints = []
    for i in range(16):
        if mask & (1 << i):
            v, off = _rd32(plain, off, "int[%d]" % i)
            ints.append((i, struct.unpack(">i", struct.pack(">I", v))[0]))

    st_c, off = _rd_field(plain, off, "state_c")
    st_d, off = _rd_field(plain, off, "state_d")
    ss, off = _rd_field(plain, off, "ss")
    if len(ss) != 8:
        raise CKeyFormatError("ss 长度应为 8，实际 %d" % len(ss))
    ver, off = _rd_field(plain, off, "encrypt_ver")
    st_e, off = _rd_field(plain, off, "state_e")
    st_f, off = _rd_field(plain, off, "state_f")
    if off != n:
        raise CKeyFormatError("尾部还有 %d 字节未解析" % (n - off))

    return {
        "guid": _text(guid),
        "vid": _text(vid),
        "platform": _text(platform),
        "qimei": _text(qimei),
        "encrypt_ver": _text(ver),
        "ts": ts,
        "int_a": (ab >> 8) & 0xFF,
        "int_c": ab & 0xFF,
        "int_b": int_b,
        "ints": [v for _, v in ints],
        "ints_mask": mask,
        "hash_a": hash_a,
        "hash_b": hash_b,
        "hash_serial": hash_serial,
        "ss": ss.hex(),
        "token": _text(token),
        "state": [_text(st_c), _text(st_d), _text(st_e), _text(st_f)],
        "plain_len": n,
    }


def decrypt_phone_cipher(ct):
    """密文（8 的整数倍）→ raw 流（前缀 + 明文 + 尾部 0 填充）。"""
    ct = bytes(ct)
    if not ct or len(ct) % 8:
        raise CKeyFormatError("密文长度 %d 不是 8 的正整数倍" % len(ct))
    blocks = [ct[i:i + 8] for i in range(0, len(ct), 8)]
    s_prev = b"\x00" * 8
    c_prev = b"\x00" * 8
    out = bytearray()
    for blk in blocks:
        s = _tea_decrypt(_xor(blk, s_prev))       # S_i = D(C_i ^ S_{i-1})
        out += _xor(s, c_prev)                    # raw_i = S_i ^ C_{i-1}
        c_prev = blk
        s_prev = s
    return bytes(out)


def verify_ckey(text, ttl=300):
    """解包并校验手机版 ckey（真算法，纯 Python）。

    返回 ``{"guid", "vid", "platform", "ts", "version", ...}`` 或 ``None``。

    校验项（任一不满足即 ``None``，不会抛异常）：

    1. 自定义 base64url 解码成功（字母表 ``A-Za-z0-9_-``，无填充）；
    2. 记录结构：``8 字节混淆块 || 密文 || BE32(校验)``，密文长度是 8 的正整数倍；
    3. 8 字节混淆块满足 ``b[4..8] = b[0..4] ^ (0x6A,0x66,0x10,0xFE)``；
    4. XTEA 解密成功，且首字节低 3 位（pad）与明文长度自洽；
    5. 明文 ``BE16`` 长度字段 == 实际长度 - 2、魔数 == ``0x4DB92F9A``、字段链刚好用完；
    6. 尾部 ``BE32`` 记录校验 == ``_record_hash(明文)``（篡改任一处都会失配）；
    7. ``ts``（记录里是低 32 位）落在 ``[now-ttl, now+ttl]`` 窗口内。

    注意：``ts`` 在记录里只存低 32 位，所以 > 2**32 的时间戳无法还原，
    这类 ckey 的窗口校验会失败（这是格式本身的限制，不是实现缺陷）。
    """
    if not text or not isinstance(text, str):
        return None
    try:
        if len(text) % 4 == 1:                    # 不可能出现的 base64 长度
            return None
        rec = b64_dec(text)
    except Exception:                             # noqa: BLE001
        return None
    if len(rec) < 8 + 8 + 4:
        return None

    prefix = rec[:8]
    ct = rec[8:-4]
    digest = struct.unpack(">I", rec[-4:])[0]

    # 3) 混淆块的固定自反关系
    for i in range(4):
        if prefix[4 + i] != (prefix[i] ^ _SUFFIX_MASK[i]):
            return None

    try:
        raw = decrypt_phone_cipher(ct)

        # 4) pad 在首字节低 3 位
        pad = raw[0] & 7
        off = pad + 3
        if off + 2 > len(raw):
            return None
        plain_len, _ = _rd16(raw, off, "plain_len")
        plain_len += 2
        if off + plain_len > len(raw):
            return None
        plain = raw[off:off + plain_len]
        if pad != (8 - ((plain_len + 10) % 8)) % 8:
            return None
        if any(raw[off + plain_len:]):            # 尾部应是 8 对齐的 0 填充
            return None

        # 6) 记录校验
        if digest != _record_hash(plain):
            return None

        # 5) 明文结构
        info = parse_phone_plaintext(plain)
    except CKeyFormatError:
        return None
    except Exception:                             # noqa: BLE001
        return None

    # 7) 时间窗
    now = int(time.time())
    if abs(now - info["ts"]) > int(ttl):
        return None

    info.update({
        "version": CKEY_VERSION,                  # 与 security.make_ckey 的 "v" 同义
        "ckey_version": CKEY_VERSION,
        "now": now,
        "ttl": int(ttl),
        "age": now - info["ts"],
        "digest": digest,
        "cipher_len": len(ct),
        "key_len": len(text),
    })
    return info
