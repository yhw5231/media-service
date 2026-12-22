"""腾讯视频 ckey 生成 —— 基于 Unicorn 指令级模拟原生 libckeygenerator.so（真实复刻，非猜测算法）。

=====================================================================================
依赖
=====================================================================================
    pip install unicorn pyelftools
    * unicorn   2.1.x   —— ARM32 指令级模拟
    * pyelftools 0.33   —— 解析 .so 的 ELF 头 / 动态符号 / 重定位

不需要 capstone（仅调试用）。

=====================================================================================
用法
=====================================================================================
    from server.ckey_native import make_ckey, ck_version, available

    if available():                       # .so 存在且依赖齐全
        ck = make_ckey(guid="8f2c...", vid="mzc00200x9k2q7f",
                       platform="10201", encrypt_ver="4.2")
        # -> '--01' + base64url(...)  形如
        #    --01LLsmMzTbud3IYispB3az8OX602SuGgD4MABtQoVadn68InASpnEH7UGlvlUthWKTLb...
        params["cKey"] = ck

    ck_version()      -> 'ckey.42.2.2.1'        （原生 getCKeyVersion() 的返回值）
    make_ckey(...)    -> str                    （同输入同输出；见下"可复现性"）
    genckey_raw(...)  -> dict                   （底层：任意槽位自定义 + 返回中间量）

=====================================================================================
这套代码在做什么（一句话）
=====================================================================================
把 TV 版 APK 里的 armeabi(32 位 ARM) libckeygenerator.so 按 ELF 规则映射进 Unicorn，
用 Python 桩实现它 import 的 11 个 bionic/libc 函数 + 一个假 JNIEnv，
然后**直接执行**它导出的 Java_..._GenCKey，取回 jbyteArray 里的字节串。
即：ckey 由原生代码本身算出，Python 侧没有重新实现任何密码学。

=====================================================================================
置信度（重要，请连同 docs/11_ckey算法还原.md 一起看）
=====================================================================================
[已确认 · 高]  ckey = "--01" + base64url( ciphertext || 4字节尾 )，见 §输出结构
[已确认 · 高]  原生函数入口/ABI/返回体：Java_..._GenCKey @0xb12c(Thumb)
[已确认 · 高]  算法族 = 内置密钥的对称加密 + 自定义 base64url + 时间戳/随机 nonce，
               不是 RSA 签名、不是纯 HMAC；无 AES/SHA/RSA 外部依赖（全部内联实现）
[已确认 · 高]  lrand48 + time() 参与，故"同输入"仍会产生不同 ckey；
               本模块默认每次调用前重置 lrand48 与所有 scratch 内存 → 完全可复现
[推测 · 中]   9 个字符串/1 个整型数组入参到语义字段（guid/vid/platform/...）的对应关系。
               原生 .so 的 GenCKey 实际 ABI 与 dex 里声明的
               genCKey(J I S S S S S S [I I S S S S [B) **不一致**（证据见文档 §ABI），
               所以字段位置只能在"看起来合理"的假设下填，见 FIELD_MAP。
[未还原 · 低]  具体分组密码轮函数与内置密钥；不打算重写（直接用 .so 跑，保真度 100%）

=====================================================================================
可复现性
=====================================================================================
原生代码每次会消耗 10 次 lrand48() 作为 nonce，所以真实 App 里同样的入参会得到不同 ckey
（这是设计如此）。本模块在每次调用前把 lrand48 状态复位到 bionic 默认种子
0x1234ABCD330E，并把对象区/堆/栈 scratch 清零，因此：
    make_ckey(相同参数)  ->  完全相同字符串
    make_ckey(..., reseed=False)  ->  nonce 递进（更接近真实 App 连续调用行为）
"""

from __future__ import annotations

import os
import struct
import threading
import time

try:  # 作为包导入：server.ckey_native
    from . import native_archive as _na
except ImportError:  # 作为顶层模块导入：sys.path 指向 replica/server
    import native_archive as _na  # type: ignore[no-redef]

__all__ = [
    "CKEY_VERSION_UNKNOWN",
    "available",
    "ck_version",
    "make_ckey_tv",
    "make_ckey",              # 兼容别名 = make_ckey_tv
    "genckey_raw",
    "available_phone",
    "ck_version_phone",
    "make_ckey_phone",
    "genckey_phone_raw",
    "split_ckey_buffer",
    "FIELD_MAP",
    "FIELD_MAP_PHONE",
    "DEFAULT_INTS",
    "DEFAULT_INTS_PHONE",
    "DEFAULT_SS",
    "CKeyError",
]

CKEY_VERSION_UNKNOWN = "unknown"

# ---------------------------------------------------------------------------
# .so 定位
# ---------------------------------------------------------------------------
_HERE = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.path.abspath(os.path.join(_HERE, "..", ".."))

#: 按优先级尝试的原生库路径（均来自 腾讯视频-TV-.apk 的 lib/armeabi/）
#: 注意：`.so` 已从仓库移出，归档在 `temp/native/`（见 native_archive）。
#: 默认实现是纯 Python（`ckey_pure`），下面只有 native 模式/对拍才用得上。
SO_CANDIDATES = (
    os.environ.get("TV_CKEY_SO", ""),
    os.path.join(_HERE, "..", "lib", "libckeygenerator_arm64.so"),
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib", "libckeygenerator_arm32.so"),
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib", "libckeygenerator_arm64.so"),
    os.path.join(_PROJECT_ROOT, "replica", "lib", "libckeygenerator.so"),
    os.path.join(_na.TV_APK, "lib", "armeabi", "libckeygenerator.so"),
    _na.archive("lib", "libckeygenerator_arm32.so"),
    _na.archive("lib", "libckeygenerator_arm64.so"),
    _na.archive("lib", "libckeygenerator.so"),
    _na.archive("lib", "armeabi", "libckeygenerator.so"),
)

#: 手机版（arm64-v8a，ckey.5104.5.1.002）原生库路径
SO_CANDIDATES_PHONE = (
    os.environ.get("TV_CKEY_SO_PHONE", ""),
    # 基于 __file__ 的相对路径：宿主机 = replica/lib/arm64-v8a/...，
    # 容器 = /app/lib/arm64-v8a/...（随镜像发布，重建后仍可用）
    os.path.join(_HERE, "..", "lib", "arm64-v8a", "libckeygenerator.so"),
    os.path.join(_HERE, "native", "libckeygenerator.so"),
    os.path.join(_PROJECT_ROOT, "replica", "lib", "arm64-v8a", "libckeygenerator.so"),
    _na.archive("lib", "arm64-v8a", "libckeygenerator.so"),
    _na.legacy("_so", "lib", "arm64-v8a", "libckeygenerator.so"),
)


#: TV 版 GenCKey 入口（Thumb：函数体起点 0xb12c、导出符号值 0xb12d）
GEN_CKEY_ADDR = 0xB12D
GET_VERSION_ADDR = 0xB2FD

#: 原生签名里那个 int[] 参数。诚实标注：语义未确认，取一组小的固定值。
DEFAULT_INTS = (1, 2, 3, 4)

#: 逻辑字段 -> 原生入参槽位。
#: 槽位名来自对 GenCKey 反汇编的实测（见文档 §ABI 表）：
#:   "r2"  = 第 3 个寄存器参数（jstring）
#:   "s08".."s2c" = 调用者栈上第 8/12/16/.../44 字节处的 32 位槽
FIELD_MAP = {
    "guid": "r2",        # 设备 guid（TVKCommParams.getStaGuid）
    "vid": "s08",        # 资源 id
    "platform": "s0c",   # 平台号 "10201"
    "app_ver": "s10",    # 客户端版本
    "device": "s14",     # 机型/厂商
    "os_ver": "s18",     # 系统版本
    "qimei": "s1c",      # Qimei36
    "extra1": "s20",     # 预留
    "encrypt_ver": "s24",  # 加密协议版本 "4.1"/"4.2"/"5.1"
}

SLOT_NAMES = ("r2", "s08", "s0c", "s10", "s14", "s18", "s1c", "s20", "s24")


class CKeyError(RuntimeError):
    pass


# ===========================================================================
#  Unicorn 引擎（自包含实现）
# ===========================================================================
HOOK_BASE = 0x40000000
HOOK_SIZE = 0x10000
JNI_TBL = 0x41000000
ENV_SLOT = JNI_TBL + 0x8000
OBJ_BASE = 0x42000000
OBJ_END = 0x43000000
HEAP_BASE = 0x44000000
HEAP_SIZE = 0x2000000
STACK_BASE = 0x70000000
STACK_SIZE = 0x200000
STACK_TOP = STACK_BASE + STACK_SIZE - 0x100
RET_MARK = HOOK_BASE + 0xFFF0

_HANDLERS = {}


def _handler(name):
    def deco(fn):
        _HANDLERS[name] = fn
        return fn
    return deco



class _RegProxy32:
    """arm32 引擎的寄存器名代理。

    背景：`ckey_qimei` 导入后会覆盖全局 `_HANDLERS`，它的 handler 里用
    `e._R.UC_ARM64_REG_LR` 这类 arm64 名字。而 `ckey_native._Emu` 是 **arm32**
    引擎，没有 `_R` —— 于是 `make_ckey_tv()` 会抛
    `'_Emu' object has no attribute '_R'`（既有缺陷）。

    这里把 arm64 名字映射到 arm32 名字；未知名字返回 0，
    这些值只用于 verbose 日志，不会影响模拟结果。
    """

    _MAP = {
        "UC_ARM64_REG_LR": "UC_ARM_REG_LR",
        "UC_ARM64_REG_SP": "UC_ARM_REG_SP",
        "UC_ARM64_REG_PC": "UC_ARM_REG_PC",
        "UC_ARM64_REG_TPIDR_EL0": "UC_ARM_REG_C13_C0_3",
    }

    def __init__(self, uc_mod):
        self._uc = uc_mod

    def __getattr__(self, name):
        arm = getattr(self._uc, "arm_const", None)
        mapped = self._MAP.get(name)
        if mapped and arm is not None and hasattr(arm, mapped):
            return getattr(arm, mapped)
        if name.startswith("UC_ARM64_REG_X"):
            try:
                n = int(name[len("UC_ARM64_REG_X"):])
            except ValueError:
                return 0
            if arm is not None and n <= 12 and hasattr(arm, "UC_ARM_REG_R%d" % n):
                return getattr(arm, "UC_ARM_REG_R%d" % n)
            return 0
        return 0


class _Emu:
    """把一个 32 位 ARM ELF(.so) 映射进 Unicorn，并桩掉它 import 的 libc。"""

    JNI_NAMES = {
        4: "GetVersion", 6: "FindClass", 15: "ExceptionOccurred", 17: "ExceptionClear",
        21: "NewGlobalRef", 23: "DeleteLocalRef", 31: "GetObjectClass",
        33: "GetMethodID", 34: "CallObjectMethod", 94: "GetFieldID",
        95: "GetObjectField", 113: "GetStaticMethodID", 145: "GetStaticObjectField",
        163: "NewString", 165: "GetStringChars", 166: "ReleaseStringChars",
        167: "NewStringUTF", 168: "GetStringUTFLength", 169: "GetStringUTFChars",
        170: "ReleaseStringUTFChars", 171: "GetArrayLength", 173: "NewObjectArray",
        176: "NewByteArray", 179: "NewIntArray", 184: "GetByteArrayElements",
        187: "GetIntArrayElements", 192: "ReleaseByteArrayElements",
        195: "ReleaseIntArrayElements", 208: "SetByteArrayRegion",
        209: "SetIntArrayRegion",
    }

    def __init__(self, path, run_init=False, verbose=0):
        # 延迟 import：模块可被 import 而无需 unicorn
        from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_LITTLE_ENDIAN
        from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_UNMAPPED, UC_HOOK_MEM_INVALID
        from unicorn import UC_PROT_ALL
        from elftools.elf.elffile import ELFFile

        self._uc_mod = __import__("unicorn", fromlist=["*"])
        self.verbose = verbose
        self.run_init = run_init
        self.raw = open(path, "rb").read()
        self.elf = ELFFile(open(path, "rb"))
        self.uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_LITTLE_ENDIAN)
        self.import_at = {}
        self.hook_next = HOOK_BASE
        self.obj_next = OBJ_BASE
        self.heap_next = HEAP_BASE
        self.logs = []
        self.fault = None
        self.rng0 = 0x1234ABCD330E       # bionic lrand48 默认状态
        self.rng = self.rng0
        self._PROT_ALL = UC_PROT_ALL
        self._UC_HOOK_CODE = UC_HOOK_CODE
        self._setup_mem()
        self._setup_tables()
        self._apply_relocs()
        self._setup_jni()
        self.uc.hook_add(UC_HOOK_CODE, self._on_code,
                         begin=HOOK_BASE, end=HOOK_BASE + HOOK_SIZE)
        self.uc.hook_add(UC_HOOK_MEM_UNMAPPED, self._on_unmapped)
        self.uc.hook_add(UC_HOOK_MEM_INVALID, self._on_unmapped)
        self._arm_reg = self._uc_mod.arm_const
        self.uc.reg_write(self._arm_reg.UC_ARM_REG_SP, STACK_TOP & ~7)
        if run_init:
            self._run_init_array()

    # --- memory -------------------------------------------------------
    def _map(self, addr, size):
        page = 0x1000
        a = addr & ~(page - 1)
        b = (addr + size + page - 1) & ~(page - 1)
        if b > a:
            self.uc.mem_map(a, b - a, self._PROT_ALL)

    def _segments(self):
        for seg in self.elf.iter_segments():
            if seg.header.p_type == "PT_LOAD":
                yield seg

    def _setup_mem(self):
        from unicorn import UC_PROT_ALL
        for seg in self._segments():
            self._map(seg.header.p_vaddr, seg.header.p_memsz)
        for a, n in ((HOOK_BASE, HOOK_SIZE), (JNI_TBL, 0x20000),
                     (OBJ_BASE, OBJ_END - OBJ_BASE), (HEAP_BASE, HEAP_SIZE),
                     (STACK_BASE, STACK_SIZE)):
            self._map(a, n)
        for seg in self._segments():
            n = seg.header.p_filesz
            if n:
                self.uc.mem_write(seg.header.p_vaddr,
                                  self.raw[seg.header.p_offset:seg.header.p_offset + n])
        # 钩子页：整页填 Thumb 的 'bx lr'，每个 import 占 4 字节
        self.uc.mem_write(HOOK_BASE, b"\x70\x47" * (HOOK_SIZE // 2))

    def _alloc_hook(self, name):
        a = self.hook_next
        self.hook_next += 4
        if self.hook_next >= HOOK_BASE + HOOK_SIZE - 0x20:
            raise CKeyError("hook page exhausted")
        self.import_at[a] = name
        return a

    def _bss_alloc(self, n):
        a = self.hook_next
        self.hook_next += n
        return a

    def _setup_tables(self):
        self.guard = self._bss_alloc(16)     # __stack_chk_guard 的真身
        self.uc.mem_write(self.guard, struct.pack("<I", 0x5A5A5A5A))
        self.sF = self._bss_alloc(0x200)     # __sF（stdio 数组占位）

    # --- relocations --------------------------------------------------
    def _apply_relocs(self):
        dynsym = self.elf.get_section_by_name(".dynsym")
        data_imports = {"__stack_chk_guard": self.guard, "__sF": self.sF}
        for secname in (".rel.dyn", ".rel.plt"):
            sec = self.elf.get_section_by_name(secname)
            if not sec:
                continue
            for r in sec.iter_relocations():
                typ = r.entry.r_info_type
                off = r.entry.r_offset
                symi = r.entry.r_info_sym
                if typ in (0, 23):          # NONE / RELATIVE（base=0 无需修正）
                    continue
                if typ not in (2, 21, 22):  # ABS32 / GLOB_DAT / JUMP_SLOT
                    raise CKeyError("unsupported reloc type %d at %#x" % (typ, off))
                if symi == 0:
                    continue
                sym = dynsym.get_symbol(symi)
                nm = sym.name
                if sym["st_shndx"] == "SHN_UNDEF":
                    if nm in data_imports:
                        val = data_imports[nm]
                    else:
                        # PLT 走 GOT 间接跳转，必须置 Thumb 位，否则会按 ARM 解码成垃圾
                        val = self._alloc_hook(nm) | 1
                else:
                    val = sym["st_value"]
                    if not (val & 1) and typ == 22:
                        val |= 1
                self.uc.mem_write(off, struct.pack("<I", val))

    # --- JNI ----------------------------------------------------------
    def _setup_jni(self):
        tbl = bytearray(0x400)
        for idx, nm in self.JNI_NAMES.items():
            struct.pack_into("<I", tbl, idx * 4, self._alloc_hook("jni:" + nm) | 1)
        self.uc.mem_write(JNI_TBL, bytes(tbl))
        self.uc.mem_write(ENV_SLOT, struct.pack("<I", JNI_TBL))
        self.env = ENV_SLOT

    # --- object helpers ----------------------------------------------
    def alloc(self, size, align=8):
        a = (self.obj_next + align - 1) & ~(align - 1)
        self.obj_next = a + size
        if self.obj_next >= OBJ_END:
            raise CKeyError("object arena exhausted")
        return a

    def new_jstring(self, text, maxlen=1024):
        b = text.encode("utf-8") if isinstance(text, str) else bytes(text)
        b = b[:maxlen - 1]
        a = self.alloc(maxlen)
        self.uc.mem_write(a, b + b"\x00" * (maxlen - len(b)))
        return a

    def new_int_array(self, ints):
        a = self.alloc(8 + 4 * len(ints))
        self.uc.mem_write(a, struct.pack("<i", len(ints)))
        if ints:
            self.uc.mem_write(a + 4, struct.pack("<%di" % len(ints), *ints))
        return a

    def new_byte_array(self, data):
        a = self.alloc(8 + len(data))
        self.uc.mem_write(a, struct.pack("<i", len(data)))
        self.uc.mem_write(a + 4, bytes(data))
        return a

    def read_bytes(self, addr, n):
        return bytes(self.uc.mem_read(addr, n))

    def read_cstr(self, addr, maxn=65536):
        if not addr:
            return ""
        out = bytearray()
        while len(out) < maxn:
            try:
                c = self.uc.mem_read(addr + len(out), 1)
            except Exception:
                break
            if c == b"\x00":
                break
            out += c
        return out.decode("utf-8", "replace")

    def rd32(self, addr):
        return struct.unpack("<I", self.uc.mem_read(addr, 4))[0]

    def wr32(self, addr, v):
        self.uc.mem_write(addr, struct.pack("<I", v & 0xFFFFFFFF))

    def reg(self, r):
        return self.uc.reg_read(r)

    def setreg(self, r, v):
        self.uc.reg_write(r, v & 0xFFFFFFFF)

    def args(self, n):
        R = self._arm_reg
        out = [self.reg(R.UC_ARM_REG_R0), self.reg(R.UC_ARM_REG_R1),
               self.reg(R.UC_ARM_REG_R2), self.reg(R.UC_ARM_REG_R3)]
        sp = self.reg(R.UC_ARM_REG_SP)
        for i in range(max(0, n - 4)):
            out.append(self.rd32(sp + 4 * i))
        return out

    def malloc(self, n):
        n = max((n + 15) & ~15, 32)
        a = self.heap_next
        self.heap_next += n
        if self.heap_next >= HEAP_BASE + HEAP_SIZE:
            raise CKeyError("heap exhausted")
        self.uc.mem_write(a, b"\x00" * n)
        return a

    def reset_state(self, reseed_rng=True):
        """清空 scratch 并复位 lrand48，使相同入参得到相同结果。"""
        n = self.obj_next - OBJ_BASE
        if n:
            self.uc.mem_write(OBJ_BASE, b"\x00" * n)
        self.obj_next = OBJ_BASE
        n = self.heap_next - HEAP_BASE
        if n:
            self.uc.mem_write(HEAP_BASE, b"\x00" * n)
        self.heap_next = HEAP_BASE
        self.uc.mem_write(STACK_TOP - 0x40000, b"\x00" * 0x40000)
        if reseed_rng:
            self.rng = self.rng0

    # --- dispatch -----------------------------------------------------
    def _on_unmapped(self, uc, access, address, size, value, user):
        R = self._arm_reg
        self.fault = "unmapped %s @%#x size=%d pc=%#x" % (
            access, address, size, self.reg(R.UC_ARM_REG_PC))
        return False

    def _on_code(self, uc, address, size, user):
        nm = self.import_at.get(address)
        if nm is None:
            return
        fn = _HANDLERS.get(nm[4:] if nm.startswith("jni:") else nm)
        if fn is None:
            self.logs.append("unimplemented import " + nm)
            self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)
            return
        fn(self, uc)

    # --- call ---------------------------------------------------------
    def call(self, addr, argv, timeout=4000000):
        R = self._arm_reg
        sp = STACK_TOP & ~7
        self.uc.reg_write(R.UC_ARM_REG_SP, sp)
        regs = (R.UC_ARM_REG_R0, R.UC_ARM_REG_R1, R.UC_ARM_REG_R2, R.UC_ARM_REG_R3)
        for i in range(min(4, len(argv))):
            self.uc.reg_write(regs[i], argv[i] & 0xFFFFFFFF)
        for i in range(4, len(argv)):
            self.wr32(sp + 4 * (i - 4), argv[i])
        self.import_at[RET_MARK] = "@ret"
        self.uc.reg_write(R.UC_ARM_REG_LR, RET_MARK)
        self.fault = None
        try:
            self.uc.emu_start(addr | 1, RET_MARK, timeout=timeout)
        except CKeyError:
            raise
        except Exception as ex:
            self.fault = "%s" % ex
        if self.fault:
            raise CKeyError("native call failed: %s" % self.fault)
        return self.reg(R.UC_ARM_REG_R0)

    def _run_init_array(self):
        sec = self.elf.get_section_by_name(".init_array")
        if not sec:
            return
        for i in range(sec.header.sh_size // 4):
            fn = struct.unpack("<I", sec.data()[4 * i:4 * i + 4])[0]
            if fn:
                try:
                    self.call(fn | 1, [0, 0, 0])
                except Exception as ex:
                    self.logs.append("init_array[%d] failed: %s" % (i, ex))

    # ================= libc 桩 =================
    @_handler("memset")
    def _h_memset(self, uc):
        R = self._arm_reg
        d, c, n = self.args(3)[:3]
        if n:
            self.uc.mem_write(d, bytes([c & 0xFF]) * n)
        self.setreg(R.UC_ARM_REG_R0, d)

    @_handler("memcpy")
    def _h_memcpy(self, uc):
        R = self._arm_reg
        d, s, n = self.args(3)[:3]
        if n:
            self.uc.mem_write(d, self.read_bytes(s, n))
        self.setreg(R.UC_ARM_REG_R0, d)

    @_handler("memmove")
    def _h_memmove(self, uc):
        self._h_memcpy(uc)

    @_handler("memcmp")
    def _h_memcmp(self, uc):
        R = self._arm_reg
        a, b, n = self.args(3)[:3]
        x, y = self.read_bytes(a, n), self.read_bytes(b, n)
        self.setreg(R.UC_ARM_REG_R0, (x > y) - (x < y))

    @_handler("memchr")
    def _h_memchr(self, uc):
        R = self._arm_reg
        a, c, n = self.args(3)[:3]
        i = self.read_bytes(a, n).find(bytes([c & 0xFF]))
        self.setreg(R.UC_ARM_REG_R0, a + i if i >= 0 else 0)

    @_handler("strlen")
    def _h_strlen(self, uc):
        R = self._arm_reg
        s = self.read_cstr(self.args(1)[0])
        self.setreg(R.UC_ARM_REG_R0, len(s.encode("utf-8", "surrogateescape")))

    @_handler("strcpy")
    def _h_strcpy(self, uc):
        R = self._arm_reg
        d, s = self.args(2)[:2]
        self.uc.mem_write(d, self.read_cstr(s).encode("utf-8", "surrogateescape") + b"\x00")
        self.setreg(R.UC_ARM_REG_R0, d)

    @_handler("strncpy")
    def _h_strncpy(self, uc):
        R = self._arm_reg
        d, s, n = self.args(3)[:3]
        b = self.read_cstr(s).encode("utf-8", "surrogateescape")[:n]
        self.uc.mem_write(d, b + b"\x00" * (n - len(b)))
        self.setreg(R.UC_ARM_REG_R0, d)

    @_handler("strncat")
    def _h_strncat(self, uc):
        R = self._arm_reg
        d, s, n = self.args(3)[:3]
        b = (self.read_cstr(d) + self.read_cstr(s)[:n]).encode("utf-8", "surrogateescape")
        self.uc.mem_write(d, b + b"\x00")
        self.setreg(R.UC_ARM_REG_R0, d)

    @_handler("strcmp")
    def _h_strcmp(self, uc):
        R = self._arm_reg
        a, b = self.args(2)[:2]
        x, y = self.read_cstr(a), self.read_cstr(b)
        self.setreg(R.UC_ARM_REG_R0, (x > y) - (x < y))

    @_handler("strncmp")
    def _h_strncmp(self, uc):
        R = self._arm_reg
        a, b, n = self.args(3)[:3]
        x, y = self.read_cstr(a)[:n], self.read_cstr(b)[:n]
        self.setreg(R.UC_ARM_REG_R0, (x > y) - (x < y))

    @_handler("strcasecmp")
    def _h_strcasecmp(self, uc):
        R = self._arm_reg
        a, b = self.args(2)[:2]
        x, y = self.read_cstr(a).lower(), self.read_cstr(b).lower()
        self.setreg(R.UC_ARM_REG_R0, (x > y) - (x < y))

    @_handler("strstr")
    def _h_strstr(self, uc):
        R = self._arm_reg
        a, b = self.args(2)[:2]
        h, nd = self.read_cstr(a), self.read_cstr(b)
        i = h.find(nd) if nd else 0
        self.setreg(R.UC_ARM_REG_R0,
                    a + len(h[:i].encode("utf-8", "surrogateescape")) if i >= 0 else 0)

    @_handler("strerror")
    def _h_strerror(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, self.new_jstring("error"))

    @_handler("malloc")
    def _h_malloc(self, uc):
        R = self._arm_reg
        n = self.args(1)[0]
        self.setreg(R.UC_ARM_REG_R0, self.malloc(n) if n else 0)

    @_handler("calloc")
    def _h_calloc(self, uc):
        R = self._arm_reg
        a, b = self.args(2)[:2]
        self.setreg(R.UC_ARM_REG_R0, self.malloc(max(1, a * b)))

    @_handler("realloc")
    def _h_realloc(self, uc):
        R = self._arm_reg
        p, n = self.args(2)[:2]
        q = self.malloc(max(1, n))
        if p and n:
            try:
                self.uc.mem_write(q, self.read_bytes(p, n))
            except Exception:
                pass
        self.setreg(R.UC_ARM_REG_R0, q)

    @_handler("free")
    def _h_free(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)

    @_handler("time")
    def _h_time(self, uc):
        R = self._arm_reg
        p = self.args(1)[0]
        t = _time_value()
        if p:
            self.wr32(p, t)
        self.setreg(R.UC_ARM_REG_R0, t)

    @_handler("clock_gettime")
    def _h_clock_gettime(self, uc):
        R = self._arm_reg
        ts = self.args(2)[1]
        if ts:
            self.wr32(ts, _time_value())
            self.wr32(ts + 4, 0)
        self.setreg(R.UC_ARM_REG_R0, 0)

    @_handler("lrand48")
    def _h_lrand48(self, uc):
        self.rng = (0x5DEECE66D * self.rng + 0xB) & ((1 << 48) - 1)
        self.setreg(self._arm_reg.UC_ARM_REG_R0, self.rng >> 17)

    @_handler("srand48")
    def _h_srand48(self, uc):
        seed = self.args(1)[0]
        self.rng = ((seed & 0xFFFFFFFF) << 16) | 0x330E
        self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)

    @_handler("rand")
    def _h_rand(self, uc):
        self.rng = (0x5DEECE66D * self.rng + 0xB) & ((1 << 48) - 1)
        self.setreg(self._arm_reg.UC_ARM_REG_R0, (self.rng >> 17) % 0x7FFFFFFF)

    @_handler("srand")
    def _h_srand(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)

    @_handler("getpid")
    def _h_getpid(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, 4242)

    @_handler("usleep")
    def _h_usleep(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)

    @_handler("abort")
    def _h_abort(self, uc):
        raise CKeyError("native abort()")

    @_handler("raise")
    def _h_raise(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)

    @_handler("syscall")
    def _h_syscall(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, 0xFFFFFFFF)

    @_handler("__stack_chk_fail")
    def _h_stackfail(self, uc):
        raise CKeyError("__stack_chk_fail (canary mismatch)")

    @_handler("__cxa_atexit")
    def _h_atexit(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)

    @_handler("__cxa_finalize")
    def _h_finalize(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)

    @_handler("__gnu_Unwind_Find_exidx")
    def _h_exidx(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)

    @_handler("pthread_mutex_lock")
    def _h_pml(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)

    @_handler("pthread_mutex_unlock")
    def _h_pmu(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)

    @_handler("pthread_key_create")
    def _h_pkc(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)

    @_handler("pthread_key_delete")
    def _h_pkd(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)

    @_handler("pthread_getspecific")
    def _h_pgs(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)

    @_handler("pthread_setspecific")
    def _h_pss(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)

    @_handler("__android_log_print")
    def _h_logprint(self, uc):
        R = self._arm_reg
        a = self.args(4)
        s = self._fmt(a[2], a[3:], self.reg(R.UC_ARM_REG_SP))
        self.logs.append("[log] %s: %s" % (self.read_cstr(a[1]), s))
        self.setreg(R.UC_ARM_REG_R0, len(s))

    @_handler("puts")
    def _h_puts(self, uc):
        R = self._arm_reg
        self.logs.append(self.read_cstr(self.args(1)[0]))
        self.setreg(R.UC_ARM_REG_R0, 1)

    @_handler("putchar")
    def _h_putchar(self, uc):
        R = self._arm_reg
        self.setreg(R.UC_ARM_REG_R0, self.args(1)[0])

    @_handler("fputs")
    def _h_fputs(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)

    @_handler("fputc")
    def _h_fputc(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)

    @_handler("printf")
    def _h_printf(self, uc):
        R = self._arm_reg
        a = self.args(4)
        self.logs.append(self._fmt(a[0], a[1:], self.reg(R.UC_ARM_REG_SP)))
        self.setreg(R.UC_ARM_REG_R0, 0)

    @_handler("fprintf")
    def _h_fprintf(self, uc):
        R = self._arm_reg
        a = self.args(4)
        self.logs.append(self._fmt(a[1], a[2:], self.reg(R.UC_ARM_REG_SP)))
        self.setreg(R.UC_ARM_REG_R0, 0)

    @_handler("snprintf")
    def _h_snprintf(self, uc):
        R = self._arm_reg
        a = self.args(4)
        d, n, fmt = a[0], a[1], a[2]
        s = self._fmt(fmt, a[3:], self.reg(R.UC_ARM_REG_SP))
        b = s.encode("utf-8", "surrogateescape")[:max(0, n - 1)]
        if n:
            self.uc.mem_write(d, b + b"\x00")
        self.setreg(R.UC_ARM_REG_R0, len(b))

    @_handler("sprintf")
    def _h_sprintf(self, uc):
        R = self._arm_reg
        a = self.args(4)
        d, fmt = a[0], a[1]
        b = self._fmt(fmt, a[2:], self.reg(R.UC_ARM_REG_SP)).encode("utf-8", "surrogateescape")
        self.uc.mem_write(d, b + b"\x00")
        self.setreg(R.UC_ARM_REG_R0, len(b))

    @_handler("inflateInit2_")
    def _h_inflate_init(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, 0xFFFFFFFE)

    @_handler("inflate")
    def _h_inflate(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, 0xFFFFFFFE)

    @_handler("inflateEnd")
    def _h_inflate_end(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)

    def _nullret(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)

    # 文件/网络：ckey 生成路径不会真正用到，直接失败返回
    for _n in ("fopen", "fread", "fclose", "fseek", "ftell", "fwrite", "crc32",
               "gethostbyname", "socket", "connect", "select", "ioctl",
               "inet_addr", "close", "read", "write"):
        _HANDLERS[_n] = _nullret

    # ================= JNI 桩 =================
    @_handler("GetVersion")
    def _j_version(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, 0x10006)

    @_handler("GetStringUTFChars")
    def _j_getchars(self, uc):
        R = self._arm_reg
        a = self.args(3)
        self.setreg(R.UC_ARM_REG_R0, a[1])
        if a[2]:
            self.wr32(a[2], 0)

    @_handler("GetStringUTFLength")
    def _j_utflen(self, uc):
        R = self._arm_reg
        s = self.read_cstr(self.args(2)[1])
        self.setreg(R.UC_ARM_REG_R0, len(s.encode("utf-8", "surrogateescape")))

    @_handler("ReleaseStringUTFChars")
    def _j_relchars(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)

    @_handler("GetArrayLength")
    def _j_arrlen(self, uc):
        R = self._arm_reg
        self.setreg(R.UC_ARM_REG_R0, struct.unpack("<i", self.read_bytes(self.args(2)[1], 4))[0])

    @_handler("GetIntArrayElements")
    def _j_iatelem(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, self.args(3)[1] + 4)

    @_handler("ReleaseIntArrayElements")
    def _j_irel(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)

    @_handler("GetByteArrayElements")
    def _j_batelem(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, self.args(3)[1] + 4)

    @_handler("ReleaseByteArrayElements")
    def _j_brel(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)

    @_handler("NewByteArray")
    def _j_newba(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0,
                    self.new_byte_array(b"\x00" * self.args(2)[1]))

    @_handler("NewIntArray")
    def _j_newia(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0,
                    self.new_int_array([0] * self.args(2)[1]))

    @_handler("SetByteArrayRegion")
    def _j_setba(self, uc):
        R = self._arm_reg
        a = self.args(5)
        arr, st, ln, buf = a[1], a[2], a[3], a[4]
        if ln:
            self.uc.mem_write(arr + 4 + st, self.read_bytes(buf, ln))
        self.setreg(R.UC_ARM_REG_R0, 0)

    @_handler("SetIntArrayRegion")
    def _j_setia(self, uc):
        R = self._arm_reg
        a = self.args(5)
        arr, st, ln, buf = a[1], a[2], a[3], a[4]
        if ln:
            self.uc.mem_write(arr + 4 + st * 4, self.read_bytes(buf, ln * 4))
        self.setreg(R.UC_ARM_REG_R0, 0)

    @_handler("NewStringUTF")
    def _j_newutf(self, uc):
        R = self._arm_reg
        self.setreg(R.UC_ARM_REG_R0, self.new_jstring(self.read_cstr(self.args(2)[1])))

    @_handler("NewGlobalRef")
    def _j_ngr(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, self.args(2)[1])

    @_handler("DeleteLocalRef")
    def _j_dlr(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)

    @_handler("ExceptionCheck")
    def _j_excchk(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)

    @_handler("ExceptionOccurred")
    def _j_excocc(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)

    @_handler("ExceptionClear")
    def _j_excclr(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)

    @_handler("GetMethodID")
    def _j_gmid(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)

    @_handler("GetFieldID")
    def _j_gfid(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)

    @_handler("GetStaticMethodID")
    def _j_gsmid(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)

    @_handler("GetStaticObjectField")
    def _j_gsobj(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)

    @_handler("GetObjectField")
    def _j_gobj(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)

    @_handler("CallObjectMethod")
    def _j_com(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)

    @_handler("FindClass")
    def _j_fc(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)

    @_handler("GetObjectClass")
    def _j_goc(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)

    @_handler("NewObjectArray")
    def _j_noa(self, uc):
        self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)

    # --- printf 迷你实现 ---------------------------------------------
    def _fmt(self, fmt_addr, regwords, sp):
        fmt = self.read_cstr(fmt_addr)
        words = list(regwords)
        pos = [0]

        def nxt():
            i = pos[0]
            pos[0] += 1
            if i < len(words):
                return words[i]
            return self.rd32(sp + 4 * (i - len(words)))

        out = []
        i = 0
        while i < len(fmt):
            c = fmt[i]
            if c != "%":
                out.append(c)
                i += 1
                continue
            i += 1
            if i < len(fmt) and fmt[i] == "%":
                out.append("%")
                i += 1
                continue
            spec = "%"
            while i < len(fmt) and fmt[i] in "-+0 #":
                spec += fmt[i]
                i += 1
            while i < len(fmt) and fmt[i].isdigit():
                spec += fmt[i]
                i += 1
            if i < len(fmt) and fmt[i] == ".":
                spec += "."
                i += 1
                while i < len(fmt) and fmt[i].isdigit():
                    spec += fmt[i]
                    i += 1
            while i < len(fmt) and fmt[i] in "lhqjztL":
                i += 1
            if i >= len(fmt):
                break
            conv = fmt[i]
            i += 1
            v = nxt()
            if conv in "di":
                out.append((spec + "d") % (v - (1 << 32) if v & 0x80000000 else v))
            elif conv == "u":
                out.append((spec + "d") % v)
            elif conv in "xX":
                out.append((spec + conv) % v)
            elif conv == "c":
                out.append(chr(v & 0xFF))
            elif conv == "s":
                out.append(self.read_cstr(v))
            elif conv == "p":
                out.append("0x%x" % v)
            else:
                out.append("%" + conv)
        return "".join(out)


# ===========================================================================
#  对外 API
# ===========================================================================
_LOCK = threading.RLock()
_ENGINE = None
_ENGINE_PATH = None
_VERSION = None


def _find_so():
    for p in SO_CANDIDATES:
        if p and os.path.isfile(p):
            return p
    return None


def available():
    """依赖与 .so 是否就绪。"""
    if _find_so() is None:
        return False
    try:
        import unicorn  # noqa: F401
        from elftools.elf.elffile import ELFFile  # noqa: F401
    except Exception:
        return False
    return True


def _engine():
    global _ENGINE, _ENGINE_PATH, _VERSION
    if _ENGINE is not None:
        return _ENGINE
    path = _find_so()
    if path is None:
        raise CKeyError(
            "找不到 libckeygenerator.so；请设置环境变量 TV_CKEY_SO，或放到 _tv/lib/armeabi/")
    if _ENGINE_PATH != path:
        _ENGINE = _Emu(path)
        _ENGINE_PATH = path
        _VERSION = None
    return _ENGINE


def ck_version():
    """原生 getCKeyVersion()：TV 版 armeabi 库返回 'ckey.42.2.2.1'。"""
    global _VERSION
    if _VERSION:
        return _VERSION
    eng = _engine()
    with _LOCK:
        eng.reset_state(True)
        r = eng.call(GET_VERSION_ADDR, [eng.env, 0])
        _VERSION = eng.read_cstr(r) if r else CKEY_VERSION_UNKNOWN
    return _VERSION


_TIME_OVERRIDE = None


def _time_value():
    # 原生只用它做时间戳；允许外部临时改写（两条链路共用）
    t = _TIME_OVERRIDE
    if t is None:
        t = _Emu._time_override if hasattr(_Emu, "_time_override") else None
    return int(t if t is not None else time.time())


_Emu._time_override = None


def genckey_raw(slots, ts=None, ints=None, reseed=True):
    """底层：完全自定义 9 个字符串槽位。

    slots: 长度 9 的序列，顺序 = ("r2","s08","s0c","s10","s14","s18","s1c","s20","s24")
    ts:    Unix 秒；None => 当前时间
    ints:  传给原生 int[] 参数的值
    返回 {'ckey': str|None, 'ints': [...], 'version': str, 'log': [...]}
    """
    if len(slots) != 9:
        raise ValueError("slots 必须是 9 个字符串")
    eng = _engine()
    ts = int(ts if ts is not None else time.time())
    ints = list(ints if ints is not None else DEFAULT_INTS)
    with _LOCK:
        eng.reset_state(reseed)
        _Emu._time_override = ts
        try:
            js = [eng.new_jstring(str(s)) for s in slots]
            ia = eng.new_int_array(ints)
            argv = [eng.env, 0, js[0], 0,
                    ts & 0xFFFFFFFF, (ts >> 32) & 0xFFFFFFFF,
                    js[1], js[2], js[3], js[4], js[5], js[6], js[7], js[8],
                    ia, 0]
            ret = eng.call(GEN_CKEY_ADDR, argv)
            if not ret:
                return {"ckey": None, "ints": ints, "version": ck_version(), "log": list(eng.logs)}
            n = struct.unpack("<i", eng.read_bytes(ret, 4))[0]
            raw = eng.read_bytes(ret + 4, n) if n > 0 else b""
            txt = raw.decode("utf-8", "replace")
            return {"ckey": txt or None, "ints": ints,
                    "version": ck_version(), "log": list(eng.logs)}
        finally:
            _Emu._time_override = None


def make_ckey_tv(guid, vid="", platform="10201", ts=None, encrypt_ver="4.2",
              *, qimei="", app_ver="", device="", os_ver="",
              extra1="", reseed=True, ints=None):
    """生成 **TV 版** ckey（armeabi / ckey.42.2.2.1，真机同款，由原生 .so 算出）。

    参数
    ----
    guid        : 设备 guid（getvinfo 的 guid 参数必须与之一致）
    vid         : 资源 id，如 'mzc00200x9k2q7f'
    platform    : 平台号字符串，Android/TV 常见 '10201'
    ts          : Unix 秒；None => 当前时间
    encrypt_ver : '4.1' / '4.2' / '5.1'（TV 版 .so 自报 ckey.42.2.2.1 => 4.2）
    qimei/app_ver/device/os_ver/extra1 : 设备指纹片段，留空则用空串
    reseed      : True => 每次调用前复位 lrand48，结果完全可复现

    返回
    ----
    ckey 字符串，形如 '--01' + base64url(cipher||tag)；
    失败返回 None（调用 genckey_raw 可看 log/原因）。
    """
    # arm32(tv) 路径依赖 ckey_native 自己的 libc/JNI 桩。
    # 一旦 `ckey_qimei` 被 import，它会用 **arm64 语义**的 handler 覆盖全局
    # `_HANDLERS`，此时 arm32 模拟会产出于错误的 ckey（实测前缀变成乱码），
    # 而不是报错 —— 静默错误比失败更危险，所以这里显式拦住。
    # 用 sys.modules 判断，**绝不能 import** —— 导入本身就会覆盖 handler。
    import sys as _sys

    _arm64_handlers = any(k.endswith("ckey_qimei") for k in _sys.modules)
    if _arm64_handlers:
        raise CKeyError(
            "make_ckey_tv(arm32) 不可用：ckey_qimei 已导入并覆盖了全局 JNI handler，"
            "arm32 模拟会产出错误结果。请在独立进程里计算 tv 端 ckey，"
            "或改用 make_ckey_phone / ckey_qimei.make_ckey（均为 arm64）。")


    fields = {
        "guid": guid, "vid": vid, "platform": platform, "app_ver": app_ver,
        "device": device, "os_ver": os_ver, "qimei": qimei, "extra1": extra1,
        "encrypt_ver": encrypt_ver,
    }
    by_slot = {}
    for k, slot in FIELD_MAP.items():
        by_slot[slot] = str(fields.get(k, ""))
    slots = [by_slot.get(s, "") for s in SLOT_NAMES]
    res = genckey_raw(slots, ts=ts, ints=ints, reseed=reseed)
    return res["ckey"]


#: 兼容别名：老代码里的 make_ckey 一律指 TV(arm32/4.2) 版本。
#: 手机版请用 make_ckey_phone()。
make_ckey = make_ckey_tv


def split_ckey_buffer(buf):
    """按 Java 侧 getCKeyWithData 的解析规则切分 GenCKey 的返回值。

    buf[0:4]  = 4 字节 ASCII 十六进制：cipher 长度
    buf[4:8]  = 4 字节 ASCII 十六进制：ckey 长度
    buf[8:8+cipherLen]   = cipher
    buf[8+cipherLen:...] = ckey

    注意：TV 版 armeabi 库的 GenCKey 实测直接返回 ckey 明文串（本模块的结果），
    并没有 8 字节头；带头的形态出现在手机版 getCKey 的封装路径里。
    """
    assert len(buf) >= 8
    cl = int(buf[0:4].decode("ascii"), 16)
    kl = int(buf[4:8].decode("ascii"), 16)
    cipher = buf[8:8 + cl]
    ckey = buf[8 + cl:8 + cl + kl]
    return {"cipher_len": cl, "ckey_len": kl, "cipher": cipher, "ckey": ckey}


# ===========================================================================
#  手机版（arm64-v8a，ckey.5104.5.1.002）引擎
# ===========================================================================
# 与 TV 版（arm32 / ckey.42.2.2.1）的差别见 docs/11_ckey算法还原.md §11。
# AArch64 没有 Thumb/ARM 双态问题，GOT 里直接放偶地址即可；
# 参数走 x0..x7 + 栈 8 字节对齐，比 arm32 干净很多。

PHONE_GEN_CKEY_ADDR = 0x1472C
PHONE_GET_VERSION_ADDR = 0x14C88
PHONE_GETENCSS_ADDR = 0x152E0

#: 手机版原生要求的"密钥种子"长度只能为 8 或 16（实测断言，见文档 §11.3）。
PHONE_SS_LEN = (8, 16)
DEFAULT_SS = "0123456789abcdef"      # 16 字符占位；实测只影响尾部校验区

DEFAULT_INTS_PHONE = (1, 2, 3, 4, 5, 6, 7, 8)

#: 手机版入参槽的语义映射（推断，置信度：中）。
#: 注意 x3 不是 jstring 而是 **jlong curTime**（实测：x3<=0 直接返回空，x3+1 输出变化），
#: 这与 dex 里 getCKeyWithData(String guid, J curTime, ...) 的参数顺序吻合。
FIELD_MAP_PHONE = {
    "guid": "x2",        # 第 3 个寄存器参数（jstring）
    "vid": "x4",         # 第 5 个寄存器参数（jstring）
    "platform": "st00",  # 栈 +0x00
    "qimei": "st08",     # 栈 +0x08
    "ss": "st10",        # 栈 +0x10 —— 必须 8 或 16 字符
    "encrypt_ver": "st18",   # 栈 +0x18
}

PHONE_SLOT_NAMES = ("x2", "x4", "st00", "st08", "st10", "st18")


class _Arm64RegShim:
    """把 arm32 的寄存器名映射到 arm64，让同一批 handler 直接复用。"""
    from unicorn.arm64_const import (
        UC_ARM64_REG_X0 as UC_ARM_REG_R0,
        UC_ARM64_REG_X1 as UC_ARM_REG_R1,
        UC_ARM64_REG_X2 as UC_ARM_REG_R2,
        UC_ARM64_REG_X3 as UC_ARM_REG_R3,
        UC_ARM64_REG_SP as UC_ARM_REG_SP,
        UC_ARM64_REG_PC as UC_ARM_REG_PC,
    )


class _Emu64(_Emu):
    """arm64-v8a 变体：只覆盖与架构相关的 6 处，libc/JNI handler 全部复用。"""

    ARGX = ("UC_ARM64_REG_X0", "UC_ARM64_REG_X1", "UC_ARM64_REG_X2", "UC_ARM64_REG_X3",
            "UC_ARM64_REG_X4", "UC_ARM64_REG_X5", "UC_ARM64_REG_X6", "UC_ARM64_REG_X7")

    def __init__(self, path, run_init=False, verbose=0):
        from unicorn import (Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_MODE_LITTLE_ENDIAN,
                             UC_HOOK_CODE, UC_HOOK_MEM_UNMAPPED, UC_HOOK_MEM_INVALID,
                             UC_PROT_ALL)
        from elftools.elf.elffile import ELFFile

        self._uc_mod = __import__("unicorn", fromlist=["*"])
        self.verbose = verbose
        self.run_init = run_init
        self.raw = open(path, "rb").read()
        self.elf = ELFFile(open(path, "rb"))
        self.uc = Uc(UC_ARCH_ARM64, UC_MODE_ARM | UC_MODE_LITTLE_ENDIAN)
        self.import_at = {}
        self.hook_next = HOOK_BASE
        self.obj_next = OBJ_BASE
        self.heap_next = HEAP_BASE
        self.logs = []
        self.fault = None
        self.rng0 = 1                     # bionic rand()/srand(1)
        self.rng = self.rng0
        self._PROT_ALL = UC_PROT_ALL
        self._UC_HOOK_CODE = UC_HOOK_CODE
        self._arm_reg = _Arm64RegShim()
        self._R = self._uc_mod.arm64_const
        self._setup_mem()
        self._setup_tables()
        self._apply_relocs()
        self._setup_jni()
        self.uc.hook_add(UC_HOOK_CODE, self._on_code,
                         begin=HOOK_BASE, end=HOOK_BASE + HOOK_SIZE)
        self.uc.hook_add(UC_HOOK_MEM_UNMAPPED, self._on_unmapped)
        self.uc.hook_add(UC_HOOK_MEM_INVALID, self._on_unmapped)
        self.uc.reg_write(self._R.UC_ARM64_REG_SP, STACK_TOP & ~0xF)
        if run_init:
            self._run_init_array()

    # --- 覆盖：钩子页填 ARM64 `ret` ---
    def _setup_mem(self):
        _Emu._setup_mem(self)
        self.uc.mem_write(HOOK_BASE, struct.pack("<I", 0xD65F03C0) * (HOOK_SIZE // 4))

    def _alloc_hook(self, name):
        a = self.hook_next
        self.hook_next += 0x10
        if self.hook_next >= HOOK_BASE + HOOK_SIZE - 0x40:
            raise CKeyError("hook page exhausted")
        self.import_at[a] = name
        return a

    def _setup_tables(self):
        self.guard = self._bss_alloc(16)
        self.uc.mem_write(self.guard, struct.pack("<Q", 0x5A5A5A5A5A5A5A5A))
        self.sF = self._bss_alloc(0x200)

    def _bss_alloc(self, n):
        a = self.hook_next
        self.hook_next += (n + 15) & ~15
        return a

    # --- 覆盖：.rela.* + 8 字节 ---
    def _apply_relocs(self):
        dynsym = self.elf.get_section_by_name(".dynsym")
        data_imports = {"__stack_chk_guard": self.guard, "__sF": self.sF}
        R_NONE, R_ABS64, R_GLOB, R_JUMP, R_REL = 0, 257, 1025, 1026, 1027
        for secname in (".rela.dyn", ".rela.plt", ".rel.dyn", ".rel.plt"):
            sec = self.elf.get_section_by_name(secname)
            if not sec:
                continue
            for r in sec.iter_relocations():
                typ = r.entry.r_info_type
                off = r.entry.r_offset
                symi = r.entry.r_info_sym
                if typ == R_NONE:
                    continue
                if typ == R_REL:
                    # R_AARCH64_RELATIVE：**权威值在 r_addend**，不是文件内容。
                    # 链接器常把目标位置的内容写成 0（`-z notext` / RELA 语义），
                    # 所以只靠 mem_write(文件内容) 会让 .data.rel.ro 里的函数指针
                    # 全是 0 —— 后果是 RegisterNatives 注册表里 fnPtr=0、
                    # 以及 JNIEnv/JavaVM 的间接调用跳到地址 0。
                    # 实测：libqimei.so 2784 条 RELATIVE 全部靠 addend；
                    #       libckeygenerator.so(arm64) 108 条里 100 条靠 addend。
                    # base=0（按 vaddr 映射），故目标值 == addend。
                    add = r.entry.r_addend or 0
                    self.uc.mem_write(off, struct.pack("<Q", add & 0xFFFFFFFFFFFFFFFF))
                    continue
                if typ not in (R_ABS64, R_GLOB, R_JUMP):
                    raise CKeyError("unsupported reloc type %d at %#x" % (typ, off))
                if symi == 0:
                    continue
                sym = dynsym.get_symbol(symi)
                nm = sym.name
                if sym["st_shndx"] == "SHN_UNDEF":
                    val = data_imports.get(nm) or self._alloc_hook(nm)
                else:
                    val = sym["st_value"]
                self.uc.mem_write(off, struct.pack("<Q", val))

    # --- 覆盖：JNI 表步长 8 字节 ---
    def _setup_jni(self):
        tbl = bytearray(0x900)
        for idx, nm in self.JNI_NAMES.items():
            struct.pack_into("<Q", tbl, idx * 8, self._alloc_hook("jni:" + nm))
        self.uc.mem_write(JNI_TBL, bytes(tbl))
        self.uc.mem_write(ENV_SLOT, struct.pack("<Q", JNI_TBL))
        self.env = ENV_SLOT

    # --- 覆盖：取参 x0..x7 + 栈 8 字节 ---
    def args(self, n):
        R = self._R
        out = [self.reg(getattr(R, x)) for x in self.ARGX]
        sp = self.reg(R.UC_ARM64_REG_SP)
        for i in range(max(0, n - 8)):
            out.append(self.rd64(sp + 8 * i))
        return out

    def rd64(self, addr):
        return struct.unpack("<Q", self.uc.mem_read(addr, 8))[0]

    def wr64(self, addr, v):
        self.uc.mem_write(addr, struct.pack("<Q", v & 0xFFFFFFFFFFFFFFFF))

    def malloc(self, n):
        n = max((n + 15) & ~15, 32)
        a = self.heap_next
        self.heap_next += n
        if self.heap_next >= HEAP_BASE + HEAP_SIZE:
            raise CKeyError("heap exhausted")
        self.uc.mem_write(a, b"\x00" * n)
        return a

    def reset_state(self, reseed_rng=True):
        _Emu.reset_state(self, False)
        self.uc.mem_write(STACK_TOP - 0x80000, b"\x00" * 0x80000)
        if reseed_rng:
            _rng.seed(self.rng0)

    # --- 覆盖：调用约定 ---
    def call(self, addr, argv, timeout=8000000):
        R = self._R
        sp = STACK_TOP & ~0xF
        self.uc.reg_write(R.UC_ARM64_REG_SP, sp)
        for i in range(min(8, len(argv))):
            self.uc.reg_write(getattr(R, self.ARGX[i]), argv[i] & 0xFFFFFFFFFFFFFFFF)
        for i in range(8, len(argv)):
            self.wr64(sp + 8 * (i - 8), argv[i])
        self.import_at[RET_MARK] = "@ret"
        self.uc.reg_write(R.UC_ARM64_REG_LR, RET_MARK)
        self.fault = None
        try:
            self.uc.emu_start(addr, RET_MARK, timeout=timeout)
        except CKeyError:
            raise
        except Exception as ex:
            self.fault = "%s" % ex
        if self.fault:
            raise CKeyError("native call failed: %s" % self.fault)
        return self.reg(R.UC_ARM64_REG_X0)

    def _run_init_array(self):
        sec = self.elf.get_section_by_name(".init_array")
        if not sec:
            return
        for i in range(sec.header.sh_size // 8):
            fn = struct.unpack("<Q", sec.data()[8 * i:8 * i + 8])[0]
            if fn:
                try:
                    self.call(fn, [0, 0, 0])
                except Exception as ex:
                    self.logs.append("init_array[%d] failed: %s" % (i, ex))


# ---- 手机版额外需要的 libc 桩 --------------------------------------------
@_handler("__system_property_get")
def _h_sysprop(self, uc):
    name, buf = self.args(2)[:2]
    if buf:
        self.uc.mem_write(buf, b"\x00")
    self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)


@_handler("dl_iterate_phdr")
def _h_dliter(self, uc):
    self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)


@_handler("android_set_abort_message")
def _h_abortmsg(self, uc):
    self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)


@_handler("isupper")
def _h_isupper(self, uc):
    c = self.args(1)[0] & 0xFF
    self.setreg(self._arm_reg.UC_ARM_REG_R0, 1 if 65 <= c <= 90 else 0)


@_handler("isxdigit")
def _h_isxdigit(self, uc):
    c = self.args(1)[0] & 0xFF
    self.setreg(self._arm_reg.UC_ARM_REG_R0, 1 if chr(c) in "0123456789abcdefABCDEF" else 0)


@_handler("ferror")
def _h_ferror(self, uc):
    self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)


@_handler("syslog")
def _h_syslog(self, uc):
    self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)


@_handler("openlog")
def _h_openlog(self, uc):
    self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)


@_handler("closelog")
def _h_closelog(self, uc):
    self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)


@_handler("vasprintf")
def _h_vasprintf(self, uc):
    self.setreg(self._arm_reg.UC_ARM_REG_R0, 0xFFFFFFFF)


@_handler("vfprintf")
def _h_vfprintf(self, uc):
    self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)


@_handler("pthread_once")
def _h_pthread_once(self, uc):
    self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)


@_handler("pthread_create")
def _h_pthread_create(self, uc):
    self.setreg(self._arm_reg.UC_ARM_REG_R0, 0xFFFFFFFF)


class _Random:
    """bionic/BSD TYPE_3 加法反馈发生器（rand()/srand() 与 random()/srandom() 同源）。"""

    def __init__(self):
        self.r = [0] * 344
        self.f = 0
        self.rb = 0
        self.seed(1)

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
        self.rb = 0
        for _ in range(310):
            self.next()

    def next(self):
        r = self.r
        r[self.f] = (r[self.f] + r[self.rb]) & 0xFFFFFFFF
        out = (r[self.f] >> 1) & 0x7FFFFFFF
        self.f = 0 if self.f + 1 >= 31 else self.f + 1
        self.rb = 0 if self.rb + 1 >= 31 else self.rb + 1
        return out


_rng = _Random()


@_handler("srand")
def _h_srand(self, uc):
    _rng.seed(self.args(1)[0] & 0xFFFFFFFF)
    self.setreg(self._arm_reg.UC_ARM_REG_R0, 0)


@_handler("rand")
def _h_rand(self, uc):
    self.setreg(self._arm_reg.UC_ARM_REG_R0, _rng.next())


# ---- 手机版对外 API ------------------------------------------------------
_PHONE = {"eng": None, "path": None, "ver": None}


def _find_so_phone():
    for p in SO_CANDIDATES_PHONE:
        if p and os.path.isfile(p):
            return p
    return None


def available_phone():
    if _find_so_phone() is None:
        return False
    try:
        import unicorn  # noqa: F401
        from elftools.elf.elffile import ELFFile  # noqa: F401
    except Exception:
        return False
    return True


def _engine_phone():
    if _PHONE["eng"] is not None:
        return _PHONE["eng"]
    path = _find_so_phone()
    if path is None:
        from . import selfcheck as _sc

        _st = _sc.check_native()
        raise CKeyError(
            "找不到手机版 arm64 libckeygenerator.so；请设置 TV_CKEY_SO_PHONE。"
            + ("缺失清单：%s。%s" % ("；".join(_st["missing"]), _st["hint"])
               if _st["missing"] else ""))
    if _PHONE["path"] != path:
        _PHONE["eng"] = _Emu64(path)
        _PHONE["path"] = path
        _PHONE["ver"] = None
    return _PHONE["eng"]


def ck_version_phone():
    """手机版原生 getCKeyVersion()：实测返回 'ckey.5104.5.1.002'。"""
    if _PHONE["ver"]:
        return _PHONE["ver"]
    eng = _engine_phone()
    with _LOCK:
        eng.reset_state(True)
        r = eng.call(PHONE_GET_VERSION_ADDR, [eng.env, 0])
        _PHONE["ver"] = eng.read_cstr(r) if r else CKEY_VERSION_UNKNOWN
    return _PHONE["ver"]


def genckey_phone_raw(slots, ts=None, ints=None, int_a=7, int_b=8, int_c=9,
                      mode=1, reseed=True):
    """底层：自定义 6 个字符串槽（顺序 = PHONE_SLOT_NAMES）+ jlong 时间戳。

    ABI 来自反汇编 GenCKey@0x1472c：
        x0=JNIEnv*  x1=jclass  x2=S(guid)  x3=jlong(ts)  x4=S(vid)
        x5=int      x6=int     x7=int
        栈 +0x00=S +0x08=S +0x10=S(8或16字符) +0x18=S +0x20=int[] +0x28=int(mode)
    """
    if len(slots) != 6:
        raise ValueError("slots 必须是 6 个字符串")
    if len(slots[4]) not in PHONE_SS_LEN:
        raise ValueError("第 5 个槽（st10/ss）长度必须是 8 或 16，当前 %d" % len(slots[4]))
    ts = int(ts if ts is not None else time.time())
    if ts <= 0:
        raise ValueError("ts 必须为正（原生对 x3<=0 直接返回空）")
    eng = _engine_phone()
    ints = list(ints if ints is not None else DEFAULT_INTS_PHONE)
    global _TIME_OVERRIDE
    with _LOCK:
        eng.reset_state(reseed)
        _TIME_OVERRIDE = ts
        try:
            js = [eng.new_jstring(str(s)) for s in slots]
            ia = eng.new_int_array(ints)
            argv = [eng.env, 0, js[0], ts, js[1], int_a, int_b, int_c,
                    js[2], js[3], js[4], js[5], ia, mode]
            ret = eng.call(PHONE_GEN_CKEY_ADDR, argv)
            if not ret:
                return {"ckey": None, "version": ck_version_phone(),
                        "ints": ints, "log": list(eng.logs)}
            n = struct.unpack("<i", eng.read_bytes(ret, 4))[0]
            raw = eng.read_bytes(ret + 4, n) if n > 0 else b""
            return {"ckey": raw.decode("utf-8", "replace") or None,
                    "version": ck_version_phone(), "ints": ints,
                    "log": list(eng.logs)}
        finally:
            _TIME_OVERRIDE = None


def make_ckey_phone(guid, vid="", platform="10201", ts=None, encrypt_ver="5.1",
                    qimei="", *, ss=None, reseed=True, ints=None,
                    int_a=7, int_b=8, int_c=9, mode=1):
    """生成**手机版** ckey（ckey.5104.5.1.002，arm64 原生库直接执行）。

    参数
    ----
    guid        : 设备 guid（getvinfo 的 guid 必须与之一致）
    vid         : 资源 id
    platform    : 平台号，手机版常见 '10201'
    ts          : Unix 秒（= 原生 jlong curTime；必须 > 0）；None => 当前时间
    encrypt_ver : '5.1'（本库自报 ckey.5104.5.1.002）；也可 '4.2'/'4.1' 做对照
    ss          : 原生要求的 8/16 字符种子，缺省 DEFAULT_SS
                  （实测只影响尾部校验区，不改变主体密文）

    返回
    ----
    ckey 字符串（base64url 文本，无 '--01' 前缀）；失败返回 None。
    """
    ss = ss or DEFAULT_SS
    if len(ss) not in PHONE_SS_LEN:
        ss = DEFAULT_SS
    fields = {
        "guid": guid, "vid": vid, "platform": platform,
        "qimei": qimei, "ss": ss, "encrypt_ver": encrypt_ver,
    }
    by_slot = {slot: str(fields.get(k, "")) for k, slot in FIELD_MAP_PHONE.items()}
    slots = [by_slot.get(s, "") for s in PHONE_SLOT_NAMES]
    res = genckey_phone_raw(slots, ts=ts, ints=ints, int_a=int_a, int_b=int_b,
                            int_c=int_c, mode=mode, reseed=reseed)
    return res["ckey"]
