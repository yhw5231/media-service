"""腾讯视频 vinfo cKey —— Unicorn 指令级模拟 libqimei.so 的 genCKey（真机同款原生算法）。

=====================================================================================
为什么是 libqimei.so
=====================================================================================
App 里有两个 CKeyFacade：
  * com.tencent.qqlive.tvkplayer.vinfo.ckey.CKeyFacade  -> 由 **libqimei.so** 注册
    （genCKey / ckeyMoudleInit / getSignature / addVskey ...）—— **vinfo 的 cKey 出自这里**
  * com.tencent.qqlive.ck.CKeyFacade                   -> 由 libckeygenerator.so 注册
    （GenCKey / taskEncrypt ...）—— 埋点上报用，与 vinfo 无关（干扰项）

本模块用 Unicorn 把 lib/arm64-v8a/libqimei.so 按 ELF 规则映射进内存，
用 Python 桩实现它 import 的 bionic/libc 与一个假 JNIEnv，
然后**直接执行**原生 JNI_OnLoad -> RegisterNatives -> ckeyMoudleInit -> genCKey，
取回 jbyteArray 里的字节串。Python 侧没有重新实现任何密码学。

=====================================================================================
用法
=====================================================================================
    from server.ckey_qimei import make_ckey, available

    if available():
        ck = make_ckey(guid="1e5d5104de19f19c5aece62a2bcc516c", vid="o00469d6jyd",
                       platform="10303", qimei="114878e90dc70df00d2dc6f310001d51ab18")
        params["cKey"] = ck          # '--01' + base64url(844B)

命令行自检::

    python -m server.ckey_qimei --onload     # 只跑 JNI_OnLoad，打印 RegisterNatives 表
    python -m server.ckey_qimei --selftest   # 跑完整链路，打印 ckey
"""

from __future__ import annotations

import os
import struct
import sys
import threading
import time

try:  # 作为包导入：server.ckey_qimei
    from . import native_archive as _na
except ImportError:  # 作为顶层模块导入
    import native_archive as _na  # type: ignore[no-redef]

__all__ = [
    "CKeyError",
    "available",
    "so_path",
    "make_ckey",
    "make_ckey_ex",
    "gen_ckey_raw",
    "gate_report",
    "ckey_module_init",
    "registered_natives",
    "GEN_CKEY_ADDR",
    "CKEY_MODULE_INIT_ADDR",
    "JNI_ONLOAD_ADDR",
]

# ---------------------------------------------------------------------------
# 原生库定位
# ---------------------------------------------------------------------------
_HERE = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.path.abspath(os.path.join(_HERE, "..", ".."))

SO_CANDIDATES = (
    os.environ.get("TV_QIMEI_SO", ""),
    # 仓库默认是纯 Python（`qimei_pure` / `ckey_qimei_pure`），**.so 已归档到
    # temp/native/**（见 native_archive.py），不再随仓库发布。
    # 需要 native 模式/对拍时，通过 TV_QIMEI_SO 或下列归档路径加载。
    os.path.join(_HERE, "native", "libqimei.so"),
    os.path.join(_PROJECT_ROOT, "replica", "lib", "arm64-v8a", "libqimei.so"),
    _na.archive("server", "native", "libqimei.so"),
    _na.legacy("_so", "lib", "arm64-v8a", "libqimei.so"),
)

#: 从 `RegisterNatives` 实测得到的三个入口（见 docs/19_ckey_qimei复刻.md）
JNI_ONLOAD_ADDR = 0x4E328
CKEY_MODULE_INIT_ADDR = 0x1033BC
GEN_CKEY_ADDR = 0x1035D4
GET_CKEY_VERSION_ADDR = None      # 运行时从注册表读取


class CKeyError(RuntimeError):
    pass


def so_path():
    for p in SO_CANDIDATES:
        if p and os.path.isfile(p):
            return p
    return None


def available():
    if so_path() is None:
        return False
    try:
        import unicorn  # noqa: F401
        from elftools.elf.elffile import ELFFile  # noqa: F401
    except Exception:
        return False
    return True


# ---------------------------------------------------------------------------
# 复用 ckey_native._Emu64 的骨架（ELF 加载 / 重定位 / JNI 虚表 / 栈布局）
# ---------------------------------------------------------------------------
try:
    from . import ckey_native as _cn
except Exception:                                    # 直接以脚本方式运行
    import importlib.util as _ilu

    def _load_cn():
        p = os.path.join(_HERE, "ckey_native.py")
        spec = _ilu.spec_from_file_location("_ckey_native_mod", p)
        m = _ilu.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m

    _cn = _load_cn()


# 额外的内存区域
TCB_BASE = 0x30000000          # 假 TLS 块（tpidr_el0 指向这里）
TCB_SIZE = 0x1000
VM_TBL = 0x31000000            # 假 JavaVM 的 JNIInvokeInterface 表
VM_SIZE = 0x1000
ENV_ERRNO = 0x31001000         # errno 单元
TMP_BASE = 0x32000000          # 各种临时缓冲
TMP_SIZE = 0x400000
QHEAP_BASE = 0x100000000       # libqimei 专用堆（分配量比 libckeygenerator 大两个数量级）
QHEAP_SIZE = 0x40000000
QHEAP_END = QHEAP_BASE + QHEAP_SIZE
MMAP_BASE = 0x200000000        # 原生 mmap 的落地区
A_BRK = 0x300000000            # 原生 brk 返回值
MID_BASE = 0x1D000000          # 假 jmethodID/jfieldID 空间（必须可读：见 _setup_mem）
MID_SIZE = 0x100000

#: 是否启用模拟的 system property 表（默认关闭：JNI_OnLoad 打开后会在 0x9a818 处
#: 索引一个需要真实 Java 静态字段的数组，先关掉保证初始化链路干净）
_USE_PROPS = os.environ.get("TV_QIMEI_PROPS", "") == "1"

JNI_NAMES_EXTRA = {
    # 补全 libqimei.so 可能用到的 JNIEnv 槽位（索引见 jni.h 顺序）
    13: "Throw", 14: "ThrowNew", 16: "ExceptionDescribe", 18: "FatalError",
    19: "PushLocalFrame", 20: "PopLocalFrame", 24: "IsSameObject",
    25: "NewLocalRef", 26: "EnsureLocalCapacity", 27: "AllocObject",
    28: "NewObject", 29: "NewObjectV", 30: "NewObjectA",
    31: "GetObjectClass", 32: "IsInstanceOf",
    144: "GetStaticFieldID", 164: "GetStringLength",
    172: "NewObjectArray", 173: "GetObjectArrayElement",
    200: "GetByteArrayRegion",
    215: "RegisterNatives", 216: "UnregisterNatives",
    217: "MonitorEnter", 218: "MonitorExit", 219: "GetJavaVM",
    220: "GetStringRegion", 221: "GetStringUTFRegion",
    226: "NewWeakGlobalRef", 227: "DeleteWeakGlobalRef",
    228: "ExceptionCheck",
}
for _i in range(34, 112, 3):
    JNI_NAMES_EXTRA[_i] = "CallObjectMethod"
    JNI_NAMES_EXTRA[_i + 1] = "CallObjectMethodV"
    JNI_NAMES_EXTRA[_i + 2] = "CallObjectMethodA"
for _i in range(114, 144, 3):
    JNI_NAMES_EXTRA[_i] = "CallStaticObjectMethod"
    JNI_NAMES_EXTRA[_i + 1] = "CallStaticObjectMethodV"
    JNI_NAMES_EXTRA[_i + 2] = "CallStaticObjectMethodA"

JNI_ALL = dict(_cn._Emu64.JNI_NAMES)
JNI_ALL.update(JNI_NAMES_EXTRA)

# ---------------------------------------------------------------------------
#  第 4 轮定位到的 `-1` 真实关卡（全部实测，见 docs/19 §12）
# ---------------------------------------------------------------------------
#: 0x11ba54 = genCKey 内部的大函数（栈帧 ~0xc2d0），`-1` 在它里面产生。
GEN_CORE_ADDR = 0x11BA54
#: 0x1241d4 `cmp w21,#0x10` / 0x1241d8 `b.lt 0x1242e4` —— **当前实测真正在跳的分支**
GATE_LEN_CMP_ADDR = 0x1241D4
GATE_LEN_FAIL_ADDR = 0x1242E4          # b.lt / cbnz 的汇合点 → 0x1242f0 → -1
GATE_LEN_PASS_ADDR = 0x1242F4          # 过了长度门之后的第一条指令
#: 0x1241ec `ldr q0,[x8]`：CBC 解密用的 16 字节 TEA 密钥（每次运行都一样）
TEA_KEY_ADDR = 0x1241EC
#: 0x1244e8 `b.ne 0x12469c`：解密结果的 8 字节自洽校验（不匹配 → -1）
CHAIN_CMP_ADDR = 0x1244E4
#: 0x12461c：hash33(m = m*33 + byte) 与 blob 末 4 字节比较（不匹配 → 0x12576c → -1）
HASH33_CMP_ADDR = 0x12461C
#: 0x12470c `cbz w25, #0x1247e0`；`-1` 在 0x124710；成功/生成块在 0x1247e0
MAKE_MINUS1_ADDR = 0x124710
GEN_OK_BLOCK_ADDR = 0x1247E0
#: 0x706f8 = **hex 解码器**（不是 base64）：hex 串 → 二进制，长度==1 时返回空串
HEX_DECODE_ADDR = 0x706F8
#: 实测抓到的 TEA 密钥明文（16 字节）；0x1241ec 处从 [x8] 读到的就是它，多次运行恒定
TEA_KEY = bytes.fromhex("1f51d36b8cc8dc9f0842880c7486bab5")
#: 0x124214/0x124224/0x12422c：TEA 变体的 delta 常量
TEA_DELTA0 = 0xE3779B90
TEA_DELTA_STEP = 0x61C88647
#: "%lld" 的 .rodata 地址（-1 由 __vsnprintf_chk(该格式, -1) 生成）
FMT_LLD_ADDR = 0x148B1

#: 关卡要求的形状：len(hex_decode(x5)) = 4 + 8k 且 >= 20（实测 QIMEI36→18 字节必然失败）
GATE_MIN_DECODED = 20


class QimeiEmu(_cn._Emu64):
    """libqimei.so 的 arm64 模拟器。"""

    JNI_NAMES = JNI_ALL

    #: 记录 RegisterNatives 结果：[(class_name, [(name, sig, addr), ...])]
    def __init__(self, path, run_init=False, verbose=0, trace=False):
        self.natives = {}
        self.pc_ring = []
        self.trace = trace
        self.threads = []
        self.jstrings = {}
        self.call_log = []
        self.setbyte_log = []
        self.newbyte_log = []
        self.align_oncalls = []
        self.import_trace = False
        self.classes = {}
        _cn._Emu64.__init__(self, path, run_init=run_init, verbose=verbose)
        self._init_fake_java()
        self._install_svc_hooks()

    # --- 原生 svc #0（libqimei 自己内联了 10 处系统调用，不走 PLT） ------
    SVC_NUM = {
        56: "openat", 57: "close", 63: "read", 64: "write", 62: "lseek",
        78: "readlinkat", 79: "newfstatat", 80: "fstat", 43: "statfs",
        44: "fstatfs", 34: "mkdirat", 35: "unlinkat", 48: "faccessat",
        54: "ftruncate", 29: "ioctl", 82: "renameat",
        93: "exit", 94: "exit_group", 95: "umask",
        96: "set_tid_address", 98: "futex", 115: "clock_getres",
        113: "clock_gettime", 114: "clock_getres", 169: "gettimeofday",
        172: "getpid", 174: "getuid", 178: "gettid", 123: "sched_getaffinity",
        129: "kill", 131: "sigaltstack", 132: "rt_sigaction",
        134: "rt_sigprocmask", 160: "uname", 163: "getrlimit",
        167: "prlimit64", 179: "sysinfo", 214: "brk", 215: "munmap",
        216: "mremap", 220: "clone", 221: "execve", 222: "mmap",
        226: "mprotect", 227: "clock_nanosleep", 233: "madvise",
        240: "wait4", 260: "wait4", 261: "prctl", 25: "fcntl",
        198: "socket", 199: "socketpair", 200: "bind", 201: "listen",
        202: "accept", 203: "connect", 204: "getsockname",
        205: "getpeername", 206: "sendto", 207: "recvfrom",
        208: "getsockopt", 209: "setsockopt", 211: "sendmsg",
        212: "recvmsg",
    }

    def _setup_jni(self):
        """把 0..232 全部 JNI 槽都填上 hook。

        之前只填 `JNI_NAMES` 里列到的槽，**没列到的槽是 0**；
        原生一旦 `ldr x8,[env]; ldr x8,[x8,#idx*8]; blr x8` 就会跳到地址 0
        （实测 0x6703c，idx=29 = NewObjectV，就是这种情况）。
        """
        from unicorn import UC_PROT_ALL
        nslot = 233
        tbl = bytearray(nslot * 8)
        for idx in range(nslot):
            nm = JNI_ALL.get(idx) or ("jni_slot_%d" % idx)
            struct.pack_into("<Q", tbl, idx * 8, self._alloc_hook("jni:" + nm))
        self.uc.mem_write(_cn.JNI_TBL, bytes(tbl))
        self.uc.mem_write(_cn.ENV_SLOT, struct.pack("<Q", _cn.JNI_TBL))
        self.env = _cn.ENV_SLOT

    # ================= 假 Java 运行时（对象/类/methodId 记账）相关 =================
    def _init_fake_java(self):
        self.obj_class = {}      # obj_ptr -> class_name
        self.mid_name = {}       # mid -> (name, sig)
        self.obj_meta = {}       # obj_ptr -> dict（假对象携带的额外数据）
        self._mid_seq = [0]

    def new_class(self, name):
        a = self.tmp(len(name) + 1)
        self.uc.mem_write(a, name.encode() + b"\x00")
        self.classes[a] = name
        return a

    def new_obj(self, cls_name, **meta):
        a = self.alloc(0x40)
        cls = self.new_class(cls_name)
        self.wr64(a, cls)
        self.obj_class[a] = cls_name
        self.obj_meta[a] = dict(meta)
        return a

    def class_of(self, obj):
        name = self.obj_class.get(obj)
        if name is None:
            # 未知对象：返回一个通用类
            return self.new_class("java/lang/Object")
        return self.new_class(name)

    def mid_for(self, name, sig):
        self._mid_seq[0] += 1
        mid = 0x1D000000 + (self._mid_seq[0] * 0x10)
        self.mid_name[mid] = (name, sig)
        return mid

    def _on_code(self, uc, address, size, user):
        nm = self.import_at.get(address)
        if nm is not None and self.import_trace:
            self.call_log.append((nm, tuple(self.args(4)[:4])))
        return _cn._Emu64._on_code(self, uc, address, size, user)

    def _install_svc_hooks(self):
        from unicorn import UC_HOOK_CODE
        sec = self.elf.get_section_by_name(".text")
        off = sec.header.sh_offset
        addr = sec.header.sh_addr
        n = sec.header.sh_size // 4
        words = struct.unpack_from("<%dI" % n, self.raw, off)
        self.svc_sites = []
        for i, w in enumerate(words):
            if (w & 0xFFE0001F) == 0xD4000001:
                self.svc_sites.append(addr + 4 * i)
        for a in self.svc_sites:
            self.uc.hook_add(UC_HOOK_CODE, self._on_svc, begin=a, end=a + 4)
        self.mmap_next = MMAP_BASE

    def _mmap_alloc(self, n):
        n = (n + 0xFFF) & ~0xFFF
        a = self.mmap_next
        self.mmap_next = a + max(n, 0x1000)
        self._map(a, max(n, 0x1000))
        return a

    def _on_svc(self, uc, address, size, user):
        R = self._R
        nr = self.reg(R.UC_ARM64_REG_X8)
        a = [self.reg(getattr(R, "UC_ARM64_REG_X%d" % i)) for i in range(6)]
        # 有符号化前 6 个参数（ioctl/fcntl 等需要负数）
        sa = [v - (1 << 64) if v & (1 << 63) else v for v in a]
        name = self.SVC_NUM.get(nr, "sys%d" % nr)
        ret = self._syscall(name, nr, a, sa)
        self.uc.reg_write(R.UC_ARM64_REG_X0, ret & 0xFFFFFFFFFFFFFFFF)
        self.uc.reg_write(R.UC_ARM64_REG_PC, address + 4)
        if self.verbose:
            self.logs.append("[svc] %s(%s) = %#x" % (name, sa[:4], ret & 0xFFFFFFFFFFFFFFFF))

    def _syscall(self, name, nr, a, sa):
        if name in ("openat",):
            path = self.read_cstr(a[1]) if a[1] else ""
            self.logs.append("[openat] %r flags=%#x" % (path, a[2]))
            if "urandom" in path or path.endswith("/random"):
                return 0x5A5A
            return -1
        if name == "close":
            return 0
        if name == "read":
            buf, n = a[1], a[2]
            if a[0] == 0x5A5A and buf and n:
                self.uc.mem_write(buf, bytes((i * 37 + 11) & 0xFF for i in range(n)))
                return n
            return -1
        if name == "write":
            try:
                self.logs.append("[sys_write] " + repr(self.read_bytes(a[1], min(a[2], 128))))
            except Exception:
                pass
            return a[2]
        if name == "lseek":
            return 0
        if name == "clock_gettime":
            ts = a[1]
            if ts:
                self.wr64(ts, _now())
                self.wr64(ts + 8, 0)
            return 0
        if name == "clock_getres":
            if a[1]:
                self.wr64(a[1], 0)
                self.wr64(a[1] + 8, 1)
            return 0
        if name == "gettimeofday":
            if a[0]:
                self.wr64(a[0], _now())
                self.wr64(a[0] + 8, 0)
            return 0
        if name in ("getpid", "gettid"):
            return 4242
        if name == "getuid":
            return 10000
        if name == "set_tid_address":
            return 4242
        if name == "sched_getaffinity":
            if a[1] and a[2]:
                self.uc.mem_write(a[1], b"\x0f" * min(a[2], 8))
            return 8
        if name == "uname":
            if a[0]:
                self.uc.mem_write(a[0], b"Linux\x00" + b"\x00" * 250)
            return 0
        if name == "brk":
            return A_BRK
        if name == "mmap":
            ln = sa[1]
            if ln <= 0 or ln > 0x10000000:
                return -1
            p = self._mmap_alloc(ln)
            if sa[0]:
                return sa[0]
            return p
        if name in ("munmap", "mprotect", "madvise", "ftruncate", "umask",
                    "futex", "rt_sigaction", "rt_sigprocmask", "sigaltstack",
                    "prctl", "clock_nanosleep", "ioctl", "fcntl"):
            return 0
        if name in ("newfstatat", "fstat", "statfs", "fstatfs", "readlinkat",
                    "faccessat", "renameat", "mkdirat", "unlinkat", "kill",
                    "getrlimit", "prlimit64", "sysinfo", "wait4", "mremap",
                    "execve", "clone", "socket", "socketpair", "bind",
                    "listen", "accept", "connect", "getsockname",
                    "getpeername", "sendto", "recvfrom", "getsockopt",
                    "setsockopt", "sendmsg", "recvmsg"):
            return -1
        if name in ("exit", "exit_group"):
            raise CKeyError("原生调用了 exit_group(%d)" % sa[0])
        return -1

    # --- 堆：libqimei 的分配量远大于 libckeygenerator，单独开一片 ---
    def malloc(self, n):
        n = max((n + 15) & ~15, 32)
        a = self.heap_next
        self.heap_next += n
        if self.heap_next >= QHEAP_END:
            raise CKeyError("heap exhausted after %#x bytes (req=%#x)"
                            % (a - QHEAP_BASE, n))
        if n <= 8192:
            self.uc.mem_write(a, b"\x00" * n)
        return a

    def reset_state(self, reseed_rng=True):
        n = self.obj_next - _cn.OBJ_BASE
        if n:
            self.uc.mem_write(_cn.OBJ_BASE, b"\x00" * n)
        self.obj_next = _cn.OBJ_BASE
        n = self.heap_next - QHEAP_BASE
        if n:
            self.uc.mem_write(QHEAP_BASE, b"\x00" * n)
        self.heap_next = QHEAP_BASE
        self.uc.mem_write(_cn.STACK_TOP - 0x80000, b"\x00" * 0x80000)
        if reseed_rng:
            _cn._rng.seed(1)

    # --- printf 迷你实现 -------------------------------------------
    def _fmt_common(self, fmt, nextarg):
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
            while i < len(fmt) and fmt[i] in "-+0 #'":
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
            longmod = False
            while i < len(fmt) and fmt[i] in "lhqjztL":
                if fmt[i] in "lqj":
                    longmod = True
                i += 1
            if i >= len(fmt):
                break
            conv = fmt[i]
            i += 1
            v = nextarg(conv)
            if conv in "di":
                if longmod:
                    v = v - (1 << 64) if v & (1 << 63) else v
                else:
                    v = v - (1 << 32) if v & 0x80000000 else v
                out.append((spec + "d") % v)
            elif conv == "u":
                out.append((spec + "d") % v)
            elif conv in "xX":
                out.append((spec + conv) % v)
            elif conv == "c":
                out.append(chr(v & 0xFF))
            elif conv == "s":
                out.append(self.read_cstr(v) if v else "(null)")
            elif conv == "p":
                out.append("0x%x" % v)
            elif conv == "n":
                pass
            else:
                out.append("%" + conv)
        return "".join(out)

    def fmt64(self, fmt_addr, words, sp):
        """printf/snprintf 风格的格式化：words 是已取的 xN 值，其余从栈上 8 字节槽取。"""
        fmt = self.read_cstr(fmt_addr)
        pos = [0]

        def nxt(conv):
            i = pos[0]
            pos[0] += 1
            if i < len(words):
                return words[i]
            return self.rd64(sp + 8 * (i - len(words)))

        return self._fmt_common(fmt, nxt)

    def fmt_va(self, fmt_addr, va):
        """AArch64 的 va_list 结构：{void*__stack; void*__gr_top; void*__vr_top;
        int __gr_offs; int __vr_offs;}"""
        fmt = self.read_cstr(fmt_addr)
        if not va:
            return fmt
        try:
            stack = self.rd64(va)
            gr_top = self.rd64(va + 8)
            gr_offs = struct.unpack("<i", self.read_bytes(va + 24, 4))[0]
        except Exception:
            return fmt
        state = {"stack": stack, "gr_top": gr_top, "gr_offs": gr_offs}

        def nxt(conv):
            if state["gr_offs"] < 0:
                p = state["gr_top"] + state["gr_offs"]
                state["gr_offs"] += 8
                return self.rd64(p)
            p = state["stack"]
            state["stack"] += 8
            return self.rd64(p)

        return self._fmt_common(fmt, nxt)

    # --- 内存 -------------------------------------------------------
    def _setup_mem(self):
        from unicorn import UC_PROT_ALL
        _cn._Emu64._setup_mem(self)
        for a, n in ((TCB_BASE, TCB_SIZE), (VM_TBL, VM_SIZE), (TMP_BASE, TMP_SIZE),
                     # ENV_ERRNO 必须单独映射：它正好落在 [VM_TBL, VM_TBL+VM_SIZE) 之后
                     # 一个字节，VM_SIZE=0x1000 时未覆盖，导致 native 的
                     # "*(__errno())=n; return -1" 尾码（0x4efec `str w19,[x8]`）
                     # 触发 UC_ERR_WRITE_UNMAPPED。这是模拟器缺陷，不是 native 越界。
                     (ENV_ERRNO, 0x1000),
                     # 假 jmethodID 空间必须可读：真实 ART 里 jmethodID 是 ArtMethod*，
                     # native 会把它当指针解引用（实测 0x9a818 `ldr x8,[x8,x9,lsl#3]`，
                     # x8 = 0x1d000050 = GetStaticMethodID("u") 的返回值）。
                     (MID_BASE, MID_SIZE)):
            self._map(a, n)
        self._map(QHEAP_BASE, QHEAP_SIZE)
        self.heap_next = QHEAP_BASE
        # 假 TLS：bionic arm64 的 TLS_SLOT_STACK_GUARD 在 tpidr_el0 + 0x28
        self.uc.mem_write(TCB_BASE + 0x28, struct.pack("<Q", 0x5A5A5A5A5A5A5A5A))
        self.uc.reg_write(self._R.UC_ARM64_REG_TPIDR_EL0, TCB_BASE)
        self.tmp_next = TMP_BASE + 0x1000
        self.vm_table()
        if self.trace:
            from unicorn import UC_HOOK_CODE
            self.uc.hook_add(UC_HOOK_CODE, self._on_trace)

    def vm_table(self):
        """构造 JavaVM：JNIInvokeInterface{ reserved[3], DestroyJavaVM, AttachCurrentThread,
        DetachCurrentThread, GetEnv, AttachCurrentThreadAsDaemon }"""
        names = ["vm_r0", "vm_r1", "vm_r2", "vm_DestroyJavaVM",
                 "vm_AttachCurrentThread", "vm_DetachCurrentThread", "vm_GetEnv",
                 "vm_AttachCurrentThreadAsDaemon"]
        for i, nm in enumerate(names):
            if nm.startswith("vm_r"):
                val = 0
            else:
                val = self._alloc_hook(nm)
            self.wr64(VM_TBL + 8 * i, val)
        # JavaVM 对象本身：第一个字段是 JNIInvokeInterface*
        self.vm = VM_TBL + 0x800
        self.wr64(self.vm, VM_TBL)

    def tmp(self, n):
        a = (self.tmp_next + 15) & ~15
        self.tmp_next = a + n
        if self.tmp_next >= TMP_BASE + TMP_SIZE:
            raise CKeyError("临时区耗尽")
        return a

    def _on_trace(self, uc, address, size, user):
        r = self.pc_ring
        r.append(address)
        if len(r) > 4000:
            del r[:2000]

    # --- 重定位：补上 __sF 数据符号 ---------------------------------
    def _apply_relocs(self):
        dynsym = self.elf.get_section_by_name(".dynsym")
        data_imports = {"__stack_chk_guard": self.guard, "__sF": self.sF}
        R_NONE, R_ABS64, R_GLOB, R_JUMP, R_REL = 0, 257, 1025, 1026, 1027
        nrel = 0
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
                    # R_AARCH64_RELATIVE：addend 才是权威值（文件内容常被写成 0），
                    # 不应用的话 .data.rel.ro 里所有函数指针都是 0。
                    add = r.entry.r_addend or 0
                    self.uc.mem_write(off, struct.pack("<Q", add & 0xFFFFFFFFFFFFFFFF))
                    nrel += 1
                    continue
                if typ not in (R_ABS64, R_GLOB, R_JUMP):
                    raise CKeyError("不支持的 relocation 类型 %d @%#x" % (typ, off))
                if symi == 0:
                    continue
                sym = dynsym.get_symbol(symi)
                nm = sym.name
                if sym["st_shndx"] == "SHN_UNDEF":
                    val = data_imports.get(nm) or self._alloc_hook(nm)
                else:
                    val = sym["st_value"]
                self.uc.mem_write(off, struct.pack("<Q", val))
        self.relcount = nrel

    # --- jstring 有类型 ---------------------------------------------
    def new_jstring(self, text, maxlen=1024):
        a = _cn._Emu64.new_jstring(self, text, maxlen)
        self.jstrings[a] = text if isinstance(text, str) else bytes(text).decode("utf-8", "replace")
        return a

    def utf16(self, addr):
        key = ("u16", addr)
        if key in self.jstrings:
            return self.jstrings[key]
        s = self.jstrings.get(addr, "")
        a = self.tmp(len(s) * 2 + 4)
        self.uc.mem_write(a, s.encode("utf-16-le") + b"\x00\x00")
        self.jstrings[key] = a
        return a

    # --- 取参 -------------------------------------------------------
    def rd64(self, addr):
        return struct.unpack("<Q", self.uc.mem_read(addr, 8))[0]

    def wr64(self, addr, v):
        self.uc.mem_write(addr, struct.pack("<Q", v & 0xFFFFFFFFFFFFFFFF))

    # --- 调用 -------------------------------------------------------
    def call(self, addr, argv, timeout=0, budget=300000000):
        """budget: 最多执行多少条指令（防止死循环）"""
        self.pc_ring = []
        try:
            return _cn._Emu64.call(self, addr, argv, timeout=timeout or budget)
        except CKeyError:
            raise

    def dump_state(self, tag=""):
        out = [tag]
        out.append("  pc_ring tail: " + " ".join("%x" % x for x in self.pc_ring[-24:]))
        out.append("  logs: " + repr(self.logs[-25:]))
        out.append("  hooks: " + repr(self.call_log[-25:]))
        return "\n".join(out)


# ===========================================================================
#  libc / bionic 桩
# ===========================================================================
H = _cn._handler
R0 = "UC_ARM64_REG_X0"
R1 = "UC_ARM64_REG_X1"


def _x(e, i):
    return e.reg(getattr(e._R, "UC_ARM64_REG_X%d" % i))


def _sx(e, i, v):
    e.uc.reg_write(getattr(e._R, "UC_ARM64_REG_X%d" % i), v & 0xFFFFFFFFFFFFFFFF)


def _ret(e, v=0):
    _sx(e, 0, v)


def _valid_obj(e, p):
    """我们的假 Java 对象（jstring / jarray）都分配在 OBJ 竞技场里。

    传入 NULL 或野指针时返回 False —— 原生代码确实会拿 NULL 的 jbyteArray
    去调 GetArrayLength（见 genCKey 0x68540 一带），如果不拦住会从 ELF 头
    （vaddr 0 被 PT_LOAD 映射）读出 0x464c457f 当长度，进而 malloc 1.1GB。
    """
    return _cn.OBJ_BASE <= p < _cn.OBJ_END


# --- 基础内存 -------------------------------------------------------------
@H("__memcpy_chk")
def _h_memcpy_chk(e, uc):
    t = _cn._HANDLERS["memcpy"]
    t(e, uc)


@H("__memset_chk")
def _h_memset_chk(e, uc):
    _cn._HANDLERS["memset"](e, uc)


@H("__strcpy_chk")
def _h_strcpy_chk(e, uc):
    _cn._HANDLERS["strcpy"](e, uc)


@H("__strncpy_chk")
def _h_strncpy_chk(e, uc):
    _cn._HANDLERS["strncpy"](e, uc)


@H("__strncpy_chk2")
def _h_strncpy_chk2(e, uc):
    _cn._HANDLERS["strncpy"](e, uc)


@H("__strlen_chk")
def _h_strlen_chk(e, uc):
    _cn._HANDLERS["strlen"](e, uc)


@H("__strchr_chk")
def _h_strchr_chk(e, uc):
    _h_strchr(e, uc)


@H("__strrchr_chk")
def _h_strrchr_chk(e, uc):
    _h_strrchr(e, uc)


@H("__read_chk")
def _h_read_chk(e, uc):
    _ret(e, 0)


@H("__fgets_chk")
def _h_fgets_chk(e, uc):
    _ret(e, 0)


@H("memcpy")
def _h_memcpy(e, uc):
    d, s, n = _x(e, 0), _x(e, 1), _x(e, 2)
    if n:
        e.uc.mem_write(d, e.read_bytes(s, n))
    _ret(e, d)


@H("memmove")
def _h_memmove(e, uc):
    _h_memcpy(e, uc)


@H("memset")
def _h_memset(e, uc):
    d, c, n = _x(e, 0), _x(e, 1), _x(e, 2)
    if n:
        e.uc.mem_write(d, bytes([c & 0xFF]) * n)
    _ret(e, d)


@H("memcmp")
def _h_memcmp(e, uc):
    a, b, n = _x(e, 0), _x(e, 1), _x(e, 2)
    x, y = e.read_bytes(a, n), e.read_bytes(b, n)
    _ret(e, (x > y) - (x < y))


@H("memchr")
def _h_memchr(e, uc):
    a, c, n = _x(e, 0), _x(e, 1), _x(e, 2)
    i = e.read_bytes(a, n).find(bytes([c & 0xFF]))
    _ret(e, a + i if i >= 0 else 0)


@H("strlen")
def _h_strlen(e, uc):
    # libc strlen counts bytes until NUL, not decoded Unicode code points. read_cstr()
    # decodes with errors="replace", so binary constants (the 16-byte cKey whitening
    # mask is not valid UTF-8) became 34 bytes after re-encoding. That made native
    # genCKey XOR with a 34-byte legacy mask and the server rejected it (85.-12).
    p = _x(e, 0)
    n = 0
    while e.read_bytes(p + n, 1) != b"\x00":
        n += 1
    _ret(e, n)


@H("strnlen")
def _h_strnlen(e, uc):
    a, n = _x(e, 0), _x(e, 1)
    raw = e.read_bytes(a, n)
    zero = raw.find(b"\x00")
    _ret(e, zero if zero >= 0 else n)


@H("strcpy")
def _h_strcpy(e, uc):
    d, s = _x(e, 0), _x(e, 1)
    e.uc.mem_write(d, e.read_cstr(s).encode("utf-8", "surrogateescape") + b"\x00")
    _ret(e, d)


@H("strncpy")
def _h_strncpy(e, uc):
    d, s, n = _x(e, 0), _x(e, 1), _x(e, 2)
    b = e.read_cstr(s).encode("utf-8", "surrogateescape")[:n]
    e.uc.mem_write(d, b + b"\x00" * (n - len(b)))
    _ret(e, d)


@H("strcat")
def _h_strcat(e, uc):
    d, s = _x(e, 0), _x(e, 1)
    b = (e.read_cstr(d) + e.read_cstr(s)).encode("utf-8", "surrogateescape")
    e.uc.mem_write(d, b + b"\x00")
    _ret(e, d)


@H("strncat")
def _h_strncat(e, uc):
    d, s, n = _x(e, 0), _x(e, 1), _x(e, 2)
    b = (e.read_cstr(d) + e.read_cstr(s)[:n]).encode("utf-8", "surrogateescape")
    e.uc.mem_write(d, b + b"\x00")
    _ret(e, d)


@H("strcmp")
def _h_strcmp(e, uc):
    x, y = e.read_cstr(_x(e, 0)), e.read_cstr(_x(e, 1))
    _ret(e, (x > y) - (x < y))


@H("strncmp")
def _h_strncmp(e, uc):
    x = e.read_cstr(_x(e, 0))[: _x(e, 2)]
    y = e.read_cstr(_x(e, 1))[: _x(e, 2)]
    _ret(e, (x > y) - (x < y))


@H("strcasecmp")
def _h_strcasecmp(e, uc):
    x, y = e.read_cstr(_x(e, 0)).lower(), e.read_cstr(_x(e, 1)).lower()
    _ret(e, (x > y) - (x < y))


@H("strncasecmp")
def _h_strncasecmp(e, uc):
    x = e.read_cstr(_x(e, 0))[: _x(e, 2)].lower()
    y = e.read_cstr(_x(e, 1))[: _x(e, 2)].lower()
    _ret(e, (x > y) - (x < y))


@H("strchr")
def _h_strchr(e, uc):
    a, c = _x(e, 0), _x(e, 1) & 0xFF
    b = e.read_cstr(a).encode("utf-8", "surrogateescape")
    i = b.find(bytes([c]))
    if i < 0 and c == 0:
        _ret(e, a + len(b))
    else:
        _ret(e, a + i if i >= 0 else 0)


@H("strrchr")
def _h_strrchr(e, uc):
    a, c = _x(e, 0), _x(e, 1) & 0xFF
    b = e.read_cstr(a).encode("utf-8", "surrogateescape")
    i = b.rfind(bytes([c]))
    _ret(e, a + i if i >= 0 else 0)


@H("strpbrk")
def _h_strpbrk(e, uc):
    a, b = _x(e, 0), _x(e, 1)
    s = e.read_cstr(a).encode("utf-8", "surrogateescape")
    setb = set(e.read_cstr(b).encode("utf-8", "surrogateescape"))
    for i, ch in enumerate(s):
        if ch in setb:
            _ret(e, a + i)
            return
    _ret(e, 0)


@H("strstr")
def _h_strstr(e, uc):
    a, b = _x(e, 0), _x(e, 1)
    h, nd = e.read_cstr(a), e.read_cstr(b)
    i = h.find(nd) if nd else 0
    _ret(e, a + len(h[:i].encode("utf-8", "surrogateescape")) if i >= 0 else 0)


@H("strerror")
def _h_strerror(e, uc):
    a = e.tmp(16)
    e.uc.mem_write(a, b"err\x00")
    _ret(e, a)


@H("strerror_r")
def _h_strerror_r(e, uc):
    d, n = _x(e, 1), _x(e, 2)
    if d and n:
        e.uc.mem_write(d, b"err\x00")
    _ret(e, 0)


def _parse_int(e, s):
    s = s.strip()
    neg = s.startswith("-")
    if s[:1] in "+-":
        s = s[1:]
    val = 0
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    base = 10
    low = s.lower()
    if low.startswith("0x"):
        base, s = 16, s[2:]
    elif low.startswith("0") and len(low) > 1:
        base = 8
    for ch in s:
        i = digits.find(ch.lower())
        if i < 0 or i >= base:
            break
        val = val * base + i
    return -val if neg else val


@H("atoi")
def _h_atoi(e, uc):
    v = _parse_int(e, e.read_cstr(_x(e, 0)))
    _ret(e, v & 0xFFFFFFFF)


@H("atol")
def _h_atol(e, uc):
    _ret(e, _parse_int(e, e.read_cstr(_x(e, 0))))


@H("atoll")
def _h_atoll(e, uc):
    _ret(e, _parse_int(e, e.read_cstr(_x(e, 0))))


@H("strtol")
def _h_strtol(e, uc):
    endp = _x(e, 1)
    if endp:
        e.wr64(endp, 0)
    _ret(e, _parse_int(e, e.read_cstr(_x(e, 0))))


@H("strtoll")
def _h_strtoll(e, uc):
    _h_strtol(e, uc)


@H("strtoull_l")
def _h_strtoull_l(e, uc):
    _h_strtol(e, uc)


@H("strtoll_l")
def _h_strtoll_l(e, uc):
    _h_strtol(e, uc)


@H("strtod")
def _h_strtod(e, uc):
    endp = _x(e, 1)
    if endp:
        e.wr64(endp, 0)
    try:
        import struct as _s
        _ret(e, _s.unpack("<Q", _s.pack("<d", float(e.read_cstr(_x(e, 0)) or 0)))[0])
    except Exception:
        _ret(e, 0)


@H("strtof")
def _h_strtof(e, uc):
    _h_strtod(e, uc)


@H("strtold_l")
def _h_strtold_l(e, uc):
    _h_strtod(e, uc)


@H("pow")
def _h_pow(e, uc):
    import math
    import struct as _s
    a = _s.unpack("<d", _s.pack("<Q", _x(e, 0)))[0]
    b = _s.unpack("<d", _s.pack("<Q", _x(e, 1)))[0]
    try:
        _ret(e, _s.unpack("<Q", _s.pack("<d", math.pow(a, b)))[0])
    except Exception:
        _ret(e, 0)


# --- 内存分配 -------------------------------------------------------------
@H("malloc")
def _h_malloc(e, uc):
    n = _x(e, 0)
    _ret(e, e.malloc(n) if n else 0)


@H("calloc")
def _h_calloc(e, uc):
    a, b = _x(e, 0), _x(e, 1)
    _ret(e, e.malloc(max(1, a * b)))


@H("realloc")
def _h_realloc(e, uc):
    p, n = _x(e, 0), _x(e, 1)
    if not p:
        _ret(e, e.malloc(max(1, n)))
        return
    q = e.malloc(max(1, n))
    try:
        e.uc.mem_write(q, e.read_bytes(p, n))
    except Exception:
        pass
    _ret(e, q)


@H("free")
def _h_free(e, uc):
    _ret(e, 0)


@H("posix_memalign")
def _h_posix_memalign(e, uc):
    out, n = _x(e, 0), _x(e, 2)
    if out:
        e.wr64(out, e.malloc(max(1, n)))
    _ret(e, 0)


@H("__errno")
def _h_errno(e, uc):
    _ret(e, ENV_ERRNO)


# --- 时间 -----------------------------------------------------------------
def _now():
    t = _cn._TIME_OVERRIDE if _cn._TIME_OVERRIDE is not None else time.time()
    return int(t)


@H("time")
def _h_time(e, uc):
    p = _x(e, 0)
    t = _now()
    if p:
        e.wr64(p, t)
    _ret(e, t)


@H("clock_gettime")
def _h_clock_gettime(e, uc):
    ts = _x(e, 1)
    if ts:
        e.wr64(ts, _now())
        e.wr64(ts + 8, 0)
    _ret(e, 0)


@H("gettimeofday")
def _h_gettimeofday(e, uc):
    tv = _x(e, 0)
    if tv:
        e.wr64(tv, _now())
        e.wr64(tv + 8, 0)
    _ret(e, 0)


@H("localtime")
def _h_localtime(e, uc):
    a = e.tmp(64)
    e.uc.mem_write(a, b"\x00" * 64)
    _ret(e, a)


@H("localtime_r")
def _h_localtime_r(e, uc):
    _ret(e, _x(e, 1))


@H("strftime_l")
def _h_strftime_l(e, uc):
    d, mx = _x(e, 0), _x(e, 1)
    if d and mx:
        e.uc.mem_write(d, b"\x00")
    _ret(e, 0)


# --- 杂项 ---------------------------------------------------------------
@H("getpid")
def _h_getpid(e, uc):
    _ret(e, 4242)


@H("getuid")
def _h_getuid(e, uc):
    _ret(e, 10000)


@H("getenv")
def _h_getenv(e, uc):
    name = e.read_cstr(_x(e, 0))
    env = {
        "ANDROID_DATA": "/data",
        "ANDROID_ROOT": "/system",
        "TMPDIR": "/data/local/tmp",
        "PATH": "/system/bin",
    }
    if name in env:
        a = e.tmp(len(env[name]) + 1)
        e.uc.mem_write(a, env[name].encode() + b"\x00")
        _ret(e, a)
        return
    _ret(e, 0)


@H("__ctype_get_mb_cur_max")
def _h_mbmax(e, uc):
    _ret(e, 1)


@H("uname")
def _h_uname(e, uc):
    p = _x(e, 0)
    if p:
        e.uc.mem_write(p, b"Linux\x00" + b"\x00" * 250)
    _ret(e, 0)


@H("sysconf")
def _h_sysconf(e, uc):
    _ret(e, 4096)


@H("getauxval")
def _h_getauxval(e, uc):
    # AT_HWCAP / AT_PAGESZ 等；返回 0 表示不可用
    _ret(e, 0)


#: 模拟的 system property 表（真机 OnePlus A5000 / Android 9 的取值，来自真实样本请求头）
SYSPROPS = {
    "ro.product.model": "ONEPLUS A5000",
    "ro.product.brand": "OnePlus",
    "ro.product.manufacturer": "OnePlus",
    "ro.product.name": "OnePlus5",
    "ro.product.device": "OnePlus5",
    "ro.product.board": "msm8998",
    "ro.hardware": "qcom",
    "ro.board.platform": "msm8998",
    "ro.build.version.sdk": "28",
    "ro.build.version.release": "9",
    "ro.build.version.release_or_codename": "9",
    "ro.build.version.incremental": "eng.hudson.20200101",
    "ro.build.version.security_patch": "2020-01-01",
    "ro.build.display.id": "PKQ1.180716.001",
    "ro.build.fingerprint": "OnePlus/OnePlus5/OnePlus5:9/PKQ1.180716.001/1:user/release-keys",
    "ro.build.type": "user",
    "ro.build.tags": "release-keys",
    "ro.build.characteristics": "nosdcard",
    "ro.serialno": "0d1e5c51",
    "ro.debuggable": "0",
    "ro.secure": "1",
    "ro.kernel.qemu": "0",
    "ro.product.cpu.abi": "arm64-v8a",
    "ro.product.cpu.abilist": "arm64-v8a,armeabi-v7a,armeabi",
    "ro.board.platform": "msm8998",
    "gsm.sim.state": "READY",
    "gsm.operator.iso-country": "cn",
    "gsm.version.baseband": "MPSS.AT.2.0.c4",
    "persist.sys.timezone": "Asia/Shanghai",
    "persist.sys.language": "zh",
    "persist.sys.country": "CN",
    "net.hostname": "localhost",
}


@H("__system_property_get")
def _h_sysprop_get(e, uc):
    name, buf = _x(e, 0), _x(e, 1)
    key = e.read_cstr(name)
    val = SYSPROPS.get(key, "") if _USE_PROPS else ""
    # TV_QIMEI_SDK 覆盖 ro.build.version.sdk（与 U.r 的 SDK_INT 实参保持一致时更贴近真机；
    # 例：TV_QIMEI_SDK=33 表示 Android 13）
    _sdk = os.environ.get("TV_QIMEI_SDK", "")
    if _sdk and key == "ro.build.version.sdk":
        val = _sdk
    if _sdk and key in ("ro.build.version.release", "ro.build.version.release_or_codename"):
        val = os.environ.get("TV_QIMEI_SDK_RELEASE", val)
    if e.verbose:
        e.logs.append("[prop] get(%r) = %r" % (key, val))
    if buf:
        e.uc.mem_write(buf, val.encode() + b"\x00")
    _ret(e, len(val))


@H("__system_property_find")
def _h_sysprop_find(e, uc):
    _ret(e, 0)


@H("__system_property_read")
def _h_sysprop_read(e, uc):
    _ret(e, 0)


@H("dlopen")
def _h_dlopen(e, uc):
    e.logs.append("[dlopen] %r" % e.read_cstr(_x(e, 0)))
    _ret(e, 0)


@H("dlsym")
def _h_dlsym(e, uc):
    e.logs.append("[dlsym] %r" % e.read_cstr(_x(e, 1)))
    _ret(e, 0)


@H("dlclose")
def _h_dlclose(e, uc):
    _ret(e, 0)


@H("dladdr")
def _h_dladdr(e, uc):
    _ret(e, 0)


@H("dl_iterate_phdr")
def _h_dliter(e, uc):
    _ret(e, 0)


@H("mprotect")
def _h_mprotect(e, uc):
    _ret(e, 0)


@H("madvise")
def _h_madvise(e, uc):
    _ret(e, 0)


@H("mlock")
def _h_mlock(e, uc):
    _ret(e, 0)


@H("munlock")
def _h_munlock(e, uc):
    _ret(e, 0)


@H("mincore")
def _h_mincore(e, uc):
    _ret(e, 0)


@H("access")
def _h_access(e, uc):
    _ret(e, -1)


@H("open")
def _h_open(e, uc):
    name = e.read_cstr(_x(e, 0))
    e.logs.append("[open] %r" % name)
    if "urandom" in name:
        _ret(e, 0x5A5A)
        return
    _ret(e, -1)


@H("__open_2")
def _h_open2(e, uc):
    _h_open(e, uc)


@H("read")
def _h_read(e, uc):
    fd, buf, n = _x(e, 0), _x(e, 1), _x(e, 2)
    if fd == 0x5A5A and buf and n:
        # 伪 /dev/urandom：确定性填充
        e.uc.mem_write(buf, bytes((i * 37 + 11) & 0xFF for i in range(n)))
        _ret(e, n)
        return
    _ret(e, -1)


@H("close")
def _h_close(e, uc):
    _ret(e, 0)


@H("write")
def _h_write(e, uc):
    fd, buf, n = _x(e, 0), _x(e, 1), _x(e, 2)
    try:
        e.logs.append("[write] " + repr(e.read_bytes(buf, min(n, 256))))
    except Exception:
        pass
    _ret(e, n)


@H("lseek")
def _h_lseek(e, uc):
    _ret(e, 0)


@H("fcntl")
def _h_fcntl(e, uc):
    _ret(e, 0)


@H("stat")
def _h_stat(e, uc):
    _ret(e, -1)


@H("lstat")
def _h_lstat(e, uc):
    _ret(e, -1)


@H("fstatat64")
def _h_fstatat64(e, uc):
    _ret(e, -1)


@H("statfs")
def _h_statfs(e, uc):
    _ret(e, -1)


@H("ftruncate")
def _h_ftruncate(e, uc):
    _ret(e, -1)


@H("rename")
def _h_rename(e, uc):
    _ret(e, -1)


@H("chmod")
def _h_chmod(e, uc):
    _ret(e, -1)


@H("mkdir")
def _h_mkdir(e, uc):
    _ret(e, -1)


@H("fopen")
def _h_fopen(e, uc):
    e.logs.append("[fopen] %r" % e.read_cstr(_x(e, 0)))
    _ret(e, 0)


@H("fclose")
def _h_fclose(e, uc):
    _ret(e, 0)


@H("fread")
def _h_fread(e, uc):
    _ret(e, 0)


@H("fwrite")
def _h_fwrite(e, uc):
    _ret(e, 0)


@H("fflush")
def _h_fflush(e, uc):
    _ret(e, 0)


@H("feof")
def _h_feof(e, uc):
    _ret(e, 1)


@H("ferror")
def _h_ferror(e, uc):
    _ret(e, 0)


@H("fgets")
def _h_fgets(e, uc):
    _ret(e, 0)


@H("fputc")
def _h_fputc(e, uc):
    _ret(e, _x(e, 0))


@H("puts")
def _h_puts(e, uc):
    e.logs.append("[puts] " + e.read_cstr(_x(e, 0)))
    _ret(e, 1)


@H("putchar")
def _h_putchar(e, uc):
    _ret(e, _x(e, 0))


@H("opendir")
def _h_opendir(e, uc):
    _ret(e, 0)


@H("readdir")
def _h_readdir(e, uc):
    _ret(e, 0)


@H("closedir")
def _h_closedir(e, uc):
    _ret(e, 0)


@H("popen")
def _h_popen(e, uc):
    _ret(e, 0)


@H("pclose")
def _h_pclose(e, uc):
    _ret(e, 0)


@H("socket")
def _h_socket(e, uc):
    _ret(e, -1)


@H("bind")
def _h_bind(e, uc):
    _ret(e, -1)


@H("connect")
def _h_connect(e, uc):
    _ret(e, -1)


@H("sendto")
def _h_sendto(e, uc):
    _ret(e, -1)


@H("recvfrom")
def _h_recvfrom(e, uc):
    _ret(e, -1)


@H("setsockopt")
def _h_setsockopt(e, uc):
    _ret(e, -1)


@H("getsockopt")
def _h_getsockopt(e, uc):
    _ret(e, -1)


@H("shutdown")
def _h_shutdown(e, uc):
    _ret(e, -1)


@H("getaddrinfo")
def _h_getaddrinfo(e, uc):
    _ret(e, -2)


@H("freeaddrinfo")
def _h_freeaddrinfo(e, uc):
    _ret(e, 0)


@H("inet_addr")
def _h_inet_addr(e, uc):
    _ret(e, 0xFFFFFFFF)


@H("inet_ntoa")
def _h_inet_ntoa(e, uc):
    a = e.tmp(16)
    e.uc.mem_write(a, b"0.0.0.0\x00")
    _ret(e, a)


@H("inet_pton")
def _h_inet_pton(e, uc):
    _ret(e, 0)


@H("ioctl")
def _h_ioctl(e, uc):
    _ret(e, -1)


@H("epoll_create")
def _h_epoll_create(e, uc):
    _ret(e, -1)


@H("epoll_ctl")
def _h_epoll_ctl(e, uc):
    _ret(e, -1)


@H("epoll_wait")
def _h_epoll_wait(e, uc):
    _ret(e, 0)


@H("signal")
def _h_signal(e, uc):
    _ret(e, 0)


@H("sleep")
def _h_sleep(e, uc):
    _ret(e, 0)


@H("usleep")
def _h_usleep(e, uc):
    _ret(e, 0)


@H("syscall")
def _h_syscall(e, uc):
    _ret(e, -1)


@H("abort")
def _h_abort(e, uc):
    raise CKeyError("native abort()")


@H("raise")
def _h_raise(e, uc):
    _ret(e, 0)


@H("__stack_chk_fail")
def _h_scf(e, uc):
    raise CKeyError("__stack_chk_fail（canary 不匹配）")


@H("android_set_abort_message")
def _h_aam(e, uc):
    e.logs.append("[abort_msg] " + e.read_cstr(_x(e, 0)))
    _ret(e, 0)


@H("__cxa_atexit")
def _h_cxa_atexit(e, uc):
    _ret(e, 0)


@H("__cxa_finalize")
def _h_cxa_final(c, uc):
    _ret(c, 0)


@H("syslog")
def _h_syslog(e, uc):
    e.logs.append("[syslog] " + e.read_cstr(_x(e, 1)))
    _ret(e, 0)


@H("openlog")
def _h_openlog(e, uc):
    _ret(e, 0)


@H("closelog")
def _h_closelog(e, uc):
    _ret(e, 0)


@H("vasprintf")
def _h_vasprintf(e, uc):
    _ret(e, -1)


@H("vfprintf")
def _h_vfprintf(e, uc):
    _ret(e, 0)


@H("snprintf")
def _h_snprintf(e, uc):
    d, n, fmt = _x(e, 0), _x(e, 1), _x(e, 2)
    sp = e.reg(e._R.UC_ARM64_REG_SP)
    s = e.fmt64(fmt, [_x(e, 3), _x(e, 4), _x(e, 5), _x(e, 6), _x(e, 7)], sp)
    b = s.encode("utf-8", "surrogateescape")[: max(0, n - 1)]
    if d and n:
        e.uc.mem_write(d, b + b"\x00")
    _ret(e, len(b))


@H("vsnprintf")
def _h_vsnprintf(e, uc):
    d, n, fmt, va = _x(e, 0), _x(e, 1), _x(e, 2), _x(e, 3)
    s = e.fmt_va(fmt, va)
    b = s.encode("utf-8", "surrogateescape")[: max(0, n - 1)]
    if d and n:
        e.uc.mem_write(d, b + b"\x00")
    _ret(e, len(b))


@H("__vsnprintf_chk")
def _h_vsnprintf_chk(e, uc):
    # (char* dest, size_t size, int flags, size_t slen, const char* fmt, va_list ap)
    d, n, fmt, va = _x(e, 0), _x(e, 1), _x(e, 4), _x(e, 5)
    s = e.fmt_va(fmt, va)
    b = s.encode("utf-8", "surrogateescape")[: max(0, n - 1)]
    if d and n:
        e.uc.mem_write(d, b + b"\x00")
    _ret(e, len(b))


@H("sprintf")
def _h_sprintf(e, uc):
    d, fmt = _x(e, 0), _x(e, 1)
    sp = e.reg(e._R.UC_ARM64_REG_SP)
    s = e.fmt64(fmt, [_x(e, 2), _x(e, 3), _x(e, 4), _x(e, 5), _x(e, 6), _x(e, 7)], sp)
    b = s.encode("utf-8", "surrogateescape")
    if d:
        e.uc.mem_write(d, b + b"\x00")
    _ret(e, len(b))


@H("printf")
def _h_printf(e, uc):
    sp = e.reg(e._R.UC_ARM64_REG_SP)
    s = e.fmt64(_x(e, 0), [_x(e, 1), _x(e, 2), _x(e, 3), _x(e, 4), _x(e, 5),
                           _x(e, 6), _x(e, 7)], sp)
    e.logs.append("[printf] " + s)
    _ret(e, len(s))


@H("fprintf")
def _h_fprintf(e, uc):
    sp = e.reg(e._R.UC_ARM64_REG_SP)
    s = e.fmt64(_x(e, 1), [_x(e, 2), _x(e, 3), _x(e, 4), _x(e, 5), _x(e, 6),
                           _x(e, 7)], sp)
    e.logs.append("[fprintf] " + s)
    _ret(e, len(s))


@H("sscanf")
def _h_sscanf(e, uc):
    _ret(e, 0)


@H("vsscanf")
def _h_vsscanf(e, uc):
    _ret(e, 0)


# --- 线程 / 同步 ---------------------------------------------------------
@H("pthread_mutex_init")
def _h_pmi(e, uc):
    _ret(e, 0)


@H("pthread_mutex_destroy")
def _h_pmd(e, uc):
    _ret(e, 0)


@H("pthread_mutex_lock")
def _h_pml(e, uc):
    _ret(e, 0)


@H("pthread_mutex_unlock")
def _h_pmu(e, uc):
    _ret(e, 0)


@H("pthread_mutexattr_init")
def _h_pmai(e, uc):
    _ret(e, 0)


@H("pthread_mutexattr_destroy")
def _h_pmad(e, uc):
    _ret(e, 0)


@H("pthread_mutexattr_settype")
def _h_pmast(e, uc):
    _ret(e, 0)


@H("pthread_rwlock_rdlock")
def _h_prrd(e, uc):
    _ret(e, 0)


@H("pthread_rwlock_wrlock")
def _h_prwr(e, uc):
    _ret(e, 0)


@H("pthread_rwlock_unlock")
def _h_prul(e, uc):
    _ret(e, 0)


@H("pthread_key_create")
def _h_pkc(e, uc):
    key = _x(e, 0)
    if key:
        e.wr64(key, 0x77)
    _ret(e, 0)


@H("pthread_key_delete")
def _h_pkd(e, uc):
    _ret(e, 0)


@H("pthread_getspecific")
def _h_pgs(e, uc):
    k = _x(e, 0)
    addr = TCB_BASE + 0x100 + (k & 0xFF) * 8
    _ret(e, e.rd64(addr))


@H("pthread_setspecific")
def _h_pss(e, uc):
    k, v = _x(e, 0), _x(e, 1)
    e.wr64(TCB_BASE + 0x100 + (k & 0xFF) * 8, v)
    _ret(e, 0)


@H("pthread_once")
def _h_pthread_once(e, uc):
    once, fn = _x(e, 0), _x(e, 1)
    cur = e.rd64(once) if once else 0
    if cur:
        _ret(e, 0)
        return
    e.wr64(once, 2)
    e.align_oncalls.append((fn, once))
    _ret(e, 0)


@H("pthread_create")
def _h_pthread_create(e, uc):
    th, attr, fn, arg = _x(e, 0), _x(e, 1), _x(e, 2), _x(e, 3)
    h = 0x4C00 + 0x20 * len(e.threads)
    e.threads.append({"handle": h, "fn": fn, "arg": arg, "done": False})
    e.logs.append("[thread] create fn=%#x arg=%#x -> %#x" % (fn, arg, h))
    if th:
        e.wr64(th, h)
    _ret(e, 0)


@H("pthread_join")
def _h_pthread_join(e, uc):
    _ret(e, 0)


@H("pthread_detach")
def _h_pthread_detach(e, uc):
    _ret(e, 0)


@H("pthread_cond_wait")
def _h_cond_wait(e, uc):
    _ret(e, 0)


@H("pthread_cond_signal")
def _h_cond_signal(e, uc):
    _ret(e, 0)


@H("pthread_cond_broadcast")
def _h_cond_broadcast(e, uc):
    _ret(e, 0)


@H("pthread_cond_destroy")
def _h_cond_destroy(e, uc):
    _ret(e, 0)


@H("pthread_cond_timedwait")
def _h_cond_timedwait(e, uc):
    _ret(e, 0)


# --- locale / 宽字符：不参与 ckey，最小化 ---------------------------------
def _nullret(c, uc):
    _ret(c, 0)


for _n in ("newlocale", "freelocale", "uselocale", "mbrlen", "mbrtowc",
           "mbsrtowcs", "mbsnrtowcs", "mbtowc", "wcrtomb", "wcslen",
           "wcsnrtombs", "wmemchr", "iswlower_l"):
    H(_n)(_nullret)


# ===========================================================================
#  JNI 桩
# ===========================================================================
@H("GetVersion")
def _j_version(e, uc):
    _ret(e, 0x10006)


@H("GetJavaVM")
def _j_getjavavm(e, uc):
    out = _x(e, 1)
    if out:
        e.wr64(out, e.vm)
    _ret(e, 0)


@H("GetStringUTFChars")
def _j_getchars(e, uc):
    s, iscopy = _x(e, 1), _x(e, 2)
    if iscopy:
        e.wr32(iscopy, 0)
    _ret(e, s if _valid_obj(e, s) else 0)


@H("GetStringUTFLength")
def _j_utflen(e, uc):
    s = _x(e, 1)
    if not _valid_obj(e, s):
        _ret(e, 0)
        return
    txt = _jstrings(e).get(s)
    if txt is None:
        # ckey_native._Emu64 的 new_jstring 不登记 jstrings，退回按 C 串读内存
        try:
            txt = e.read_cstr(s)
        except Exception:
            txt = ""
    _ret(e, len(txt.encode("utf-8", "surrogateescape")))


@H("ReleaseStringUTFChars")
def _j_relchars(e, uc):
    _ret(e, 0)


@H("GetStringLength")
def _j_strlen(e, uc):
    _ret(e, len(_jstrings(e).get(_x(e, 1), "")))


@H("GetStringChars")
def _j_getchars16(e, uc):
    s, iscopy = _x(e, 1), _x(e, 2)
    if iscopy:
        e.wr32(iscopy, 0)
    _ret(e, e.utf16(s))


@H("ReleaseStringChars")
def _j_relchars16(e, uc):
    _ret(e, 0)


@H("GetStringRegion")
def _j_getstrregion(e, uc):
    _ret(e, 0)


@H("GetStringUTFRegion")
def _j_getutfregion(e, uc):
    s, start, n, buf = _x(e, 1), _x(e, 2), _x(e, 3), _x(e, 4)
    b = _jstrings(e).get(s, "").encode("utf-8", "surrogateescape")[start:start + n]
    if buf:
        e.uc.mem_write(buf, b + b"\x00")
    _ret(e, 0)


@H("GetArrayLength")
def _j_arrlen(e, uc):
    a = _x(e, 1)
    if not _valid_obj(e, a):
        _ret(e, 0)
        return
    try:
        _ret(e, struct.unpack("<i", e.read_bytes(a, 4))[0])
    except Exception:
        _ret(e, 0)


@H("GetIntArrayElements")
def _j_iatelem(e, uc):
    a = _x(e, 1)
    _ret(e, (a + 4) if _valid_obj(e, a) else 0)


@H("ReleaseIntArrayElements")
def _j_irel(e, uc):
    _ret(e, 0)


@H("GetByteArrayElements")
def _j_batelem(e, uc):
    a = _x(e, 1)
    _ret(e, (a + 4) if _valid_obj(e, a) else 0)


@H("ReleaseByteArrayElements")
def _j_brel(e, uc):
    _ret(e, 0)


@H("NewByteArray")
def _j_newba(e, uc):
    n = _x(e, 1)
    a = e.new_byte_array(b"\x00" * n)
    _lst(e, "newbyte_log").append((a, n))
    _ret(e, a)


@H("NewIntArray")
def _j_newia(e, uc):
    _ret(e, e.new_int_array([0] * _x(e, 1)))


@H("SetByteArrayRegion")
def _j_setba(e, uc):
    arr, st, ln, buf = _x(e, 1), _x(e, 2), _x(e, 3), _x(e, 4)
    if ln and _valid_obj(e, arr):
        data = e.read_bytes(buf, ln)
        e.uc.mem_write(arr + 4 + st, data)
        _lst(e, "setbyte_log").append(data)
        try:
            if getattr(e, "verbose", False) and hasattr(e, "_R") and hasattr(e, "logs"):
                e.logs.append("[SetByteArrayRegion] arr=%#x off=%d len=%d lr=%#x %r"
                              % (arr, st, ln, e.reg(e._R.UC_ARM64_REG_LR), data[:64]))
        except Exception:
            pass
    _ret(e, 0)


@H("GetByteArrayRegion")
def _j_getba(e, uc):
    arr, st, ln, buf = _x(e, 1), _x(e, 2), _x(e, 3), _x(e, 4)
    if ln and _valid_obj(e, arr):
        e.uc.mem_write(buf, e.read_bytes(arr + 4 + st, ln))
    _ret(e, 0)


@H("SetIntArrayRegion")
def _j_setia(e, uc):
    arr, st, ln, buf = _x(e, 1), _x(e, 2), _x(e, 3), _x(e, 4)
    if ln and _valid_obj(e, arr):
        e.uc.mem_write(arr + 4 + st * 4, e.read_bytes(buf, ln * 4))
    _ret(e, 0)


@H("NewStringUTF")
def _j_newutf(e, uc):
    _ret(e, e.new_jstring(e.read_cstr(_x(e, 1))))


@H("NewString")
def _j_newstring(e, uc):
    n = _x(e, 2)
    raw = e.read_bytes(_x(e, 1), n * 2) if n else b""
    try:
        s = raw.decode("utf-16-le").split("\x00")[0]
    except Exception:
        s = ""
    _ret(e, e.new_jstring(s))


@H("NewGlobalRef")
def _j_ngr(e, uc):
    _ret(e, _x(e, 1))


@H("NewWeakGlobalRef")
def _j_nwgr(e, uc):
    _ret(e, _x(e, 1))


@H("DeleteWeakGlobalRef")
def _j_dwgr(e, uc):
    _ret(e, 0)


@H("DeleteLocalRef")
def _j_dlr(e, uc):
    _ret(e, 0)


@H("DeleteGlobalRef")
def _j_dgr(e, uc):
    _ret(e, 0)


@H("IsSameObject")
def _j_issame(e, uc):
    _ret(e, 1 if _x(e, 1) == _x(e, 2) else 0)


@H("IsInstanceOf")
def _j_isinst(e, uc):
    _ret(e, 1)


@H("ExceptionCheck")
def _j_excchk(e, uc):
    _ret(e, 0)


@H("ExceptionOccurred")
def _j_excocc(e, uc):
    _ret(e, 0)


@H("ExceptionClear")
def _j_excclr(e, uc):
    _ret(e, 0)


@H("ExceptionDescribe")
def _j_excdesc(e, uc):
    _ret(e, 0)


@H("Throw")
def _j_throw(e, uc):
    _ret(e, 0)


@H("ThrowNew")
def _j_thrownew(e, uc):
    e.logs.append("[ThrowNew] %s: %s" % (e.read_cstr(_x(e, 1)), e.read_cstr(_x(e, 2))))
    _ret(e, 0)


@H("FatalError")
def _j_fatal(e, uc):
    raise CKeyError("JNI FatalError: " + e.read_cstr(_x(e, 1)))


@H("PushLocalFrame")
def _j_plf(e, uc):
    _ret(e, 0)


@H("PopLocalFrame")
def _j_polf(e, uc):
    _ret(e, 0)


@H("EnsureLocalCapacity")
def _j_elc(e, uc):
    _ret(e, 0)


@H("GetMethodID")
def _j_gmid(e, uc):
    name = e.read_cstr(_x(e, 2))
    sig = e.read_cstr(_x(e, 3))
    mid = e.mid_for(name, sig)
    if e.verbose:
        e.logs.append("[GetMethodID] %r %s -> %#x" % (name, sig, mid))
    _ret(e, mid)


@H("GetStaticMethodID")
def _j_gsmid(e, uc):
    name = e.read_cstr(_x(e, 2))
    sig = e.read_cstr(_x(e, 3))
    mid = e.mid_for(name, sig)
    if e.verbose:
        e.logs.append("[GetStaticMethodID] %s %s -> %#x" % (name, sig, mid))
    _ret(e, mid)


@H("GetFieldID")
def _j_gfid(e, uc):
    name = e.read_cstr(_x(e, 2))
    _ret(e, e.mid_for("field:" + name, e.read_cstr(_x(e, 3))))


@H("GetStaticFieldID")
def _j_gsfid(e, uc):
    _ret(e, 0x1D000000)


@H("FindClass")
def _j_fc(e, uc):
    name = e.read_cstr(_x(e, 1))
    e.logs.append("[FindClass] " + name)
    # 返回一个可读的假 jclass：把类名放在 tmp 区，read_cstr 就能拿到
    a = e.tmp(len(name) + 1)
    e.uc.mem_write(a, name.encode() + b"\x00")
    _classes(e)[a] = name
    _ret(e, a)


@H("GetObjectClass")
def _j_goc(e, uc):
    obj = _x(e, 1)
    cls = e.class_of(obj)
    if e.verbose:
        e.logs.append("[GetObjectClass] obj=%#x -> %#x (%s)" % (obj, cls, _classes(e).get(cls)))
    _ret(e, cls)


@H("AllocObject")
def _j_allocobj(e, uc):
    _ret(e, 0x1E000000)


#: DisplayMetrics / Point / 各种"纯数据"Java 类：字段名 -> 槽位偏移
FIELD_OFF = {
    "widthPixels": 0, "heightPixels": 4, "densityDpi": 8, "density": 12,
    "scaledDensity": 16, "xdpi": 20, "ydpi": 24, "x": 0, "y": 4,
}


def _new_data_obj(e, cls_name, size=0x60):
    a = e.new_obj(cls_name, kind="data")
    buf = e.malloc(size)
    e.wr64(a + 8, buf)
    e.wr64(a + 16, size)
    e.obj_meta[a]["buf"] = buf
    return a


@H("NewObject")
def _j_newobj(e, uc):
    cls = _x(e, 1)
    name = _classes(e).get(cls, "java/lang/Object")
    _ret(e, _new_data_obj(e, name))


@H("NewObjectV")
def _j_newobjv(e, uc):
    cls = _x(e, 1)
    name = _classes(e).get(cls, "java/lang/Object")
    _ret(e, _new_data_obj(e, name))


@H("NewObjectA")
def _j_newobja(e, uc):
    cls = _x(e, 1)
    name = _classes(e).get(cls, "java/lang/Object")
    _ret(e, _new_data_obj(e, name))


@H("AllocObject")
def _j_allocobj2(e, uc):
    cls = _x(e, 1)
    name = _classes(e).get(cls, "java/lang/Object")
    _ret(e, _new_data_obj(e, name))


@H("GetObjectField")
def _j_gobj(e, uc):
    _ret(e, 0)


@H("GetStaticObjectField")
def _j_gsobj(e, uc):
    _ret(e, 0)


@H("GetIntField")
def _j_gintf(e, uc):
    obj, mid = _x(e, 1), _x(e, 2)
    item = _mid_name(e).get(mid) or ("", "")
    fname = item[0][6:] if item[0].startswith("field:") else item[0]
    meta = _obj_meta(e).get(obj) or {}
    buf = meta.get("buf")
    if buf:
        off = FIELD_OFF.get(fname, -1)
        if off >= 0:
            try:
                _ret(e, struct.unpack("<i", e.read_bytes(buf + off, 4))[0])
                return
            except Exception:
                pass
    _ret(e, 0)


@H("GetStaticIntField")
def _j_gsintf(e, uc):
    _ret(e, 0)


@H("SetObjectField")
def _j_sobj(e, uc):
    _ret(e, 0)


@H("SetIntField")
def _j_sintf(e, uc):
    _ret(e, 0)


@H("MonitorEnter")
def _j_monenter(e, uc):
    _ret(e, 0)


@H("MonitorExit")
def _j_monexit(e, uc):
    _ret(e, 0)


@H("NewObjectArray")
def _j_noa(e, uc):
    _ret(e, 0)


@H("GetObjectArrayElement")
def _j_goae(e, uc):
    """真正读数组元素。

    假 jobjectArray 的布局（本项目统一约定）：
        +0x00 : int32 长度
        +0x08 : jstring 指针 × N（每 8 字节一个）

    之前这里恒返回 0（NULL），导致 `libqimei.so:uin/U.r` 拿到全空的
    UserInfo 数组 → 判定数据不全 → 返回 `{"body":"","error":0,...,"type":""}`。
    这正是 QIMEI 注册一直拿不到 qimei 的直接原因。
    """
    arr = _x(e, 1)
    idx = _x(e, 2)
    try:
        n = struct.unpack("<i", e.read_bytes(arr, 4))[0]
        if idx < 0 or idx >= n:
            _ret(e, 0)
            return
        ptr = struct.unpack("<Q", e.read_bytes(arr + 8 + 8 * idx, 8))[0]
        # 注意：本 handler 被 QimeiEmu(arm64) 和 _Emu(arm32) 共用，
        # 后者没有 logs/read_cstr，必须完全防御式，否则会打断 ckey。
        try:
            if getattr(e, "verbose", False) and hasattr(e, "logs"):
                e.logs.append("[GetObjectArrayElement] idx=%d -> %#x"
                              % (idx, ptr))
        except Exception:
            pass
        _ret(e, ptr)
    except Exception:
        _ret(e, 0)


for _n in ("CallObjectMethod", "CallObjectMethodV", "CallObjectMethodA",
           "CallStaticObjectMethod", "CallStaticObjectMethodV", "CallStaticObjectMethodA"):
    H(_n)(_nullret)


@H("RegisterNatives")
def _j_regnatives(e, uc):
    cls, methods, cnt = _x(e, 1), _x(e, 2), _x(e, 3)
    cname = "?"
    try:
        cname = e.read_cstr(cls)
    except Exception:
        pass
    table = []
    for i in range(cnt):
        p = methods + 24 * i
        name = e.read_cstr(e.rd64(p))
        sig = e.read_cstr(e.rd64(p + 8))
        fn = e.rd64(p + 16)
        table.append((name, sig, fn))
        e.natives.setdefault(cname, {})[name] = fn
        if e.verbose:
            e.logs.append("[RegisterNatives] %s.%s %s -> %#x" % (cname, name, sig, fn))
    e.logs.append("[RegisterNatives] %s : %d" % (cname, cnt))
    _ret(e, 0)


@H("UnregisterNatives")
def _j_unregnatives(e, uc):
    _ret(e, 0)



# ---------------------------------------------------------------------------
#  与 ckey_native._Emu64 共存的兼容层
# ---------------------------------------------------------------------------
#  `_HANDLERS` 是 ckey_native 里的**全局** dict；ckey_qimei 导入时会覆盖同名的
#  JNI handler。那些 handler 里用到了 QimeiEmu 才有的属性（jstrings / mid_name /
#  obj_meta / classes / tmp / mid_for ...）。若不兼容，**import 本模块就会
#  让 ckey_native.make_ckey_phone() 崩掉**（实测：
#  `'_Emu64' object has no attribute 'jstrings'`）。
#  下面这些 accessor 对两种引擎都安全。

def _install_class_defaults():
    """让 ckey_native._Emu64 也能安全走到本模块的 JNI handler。

    只在**类**上放 None 占位；真正取值时 `_attr_dict` / `_lst` 会在**实例**上
    建独立的 dict/list，所以不会跨实例串数据。
    """
    C = getattr(_cn, "_Emu64", None)
    if C is None:
        return
    for k in ("jstrings", "classes", "mid_name", "obj_meta"):
        if not hasattr(C, k):
            setattr(C, k, None)


def _lst(e, name):
    v = getattr(e, name, None)
    if v is None:
        v = []
        try:
            setattr(e, name, v)
        except Exception:
            pass
    return v


def _attr_dict(e, name):
    d = getattr(e, name, None)
    if d is None:
        d = {}
        try:
            setattr(e, name, d)
        except Exception:
            pass
    return d


def _jstrings(e):
    return _attr_dict(e, "jstrings")


def _classes(e):
    return _attr_dict(e, "classes")


def _mid_name(e):
    return _attr_dict(e, "mid_name")


def _obj_meta(e):
    return _attr_dict(e, "obj_meta")


def _mid_for(e, name, sig):
    f = getattr(e, "mid_for", None)
    if f is not None:
        return f(name, sig)
    m = _mid_name(e)
    for k, v in m.items():
        if v == (name, sig):
            return k
    mid = 0x1D000000 + (len(m) + 1) * 0x10
    m[mid] = (name, sig)
    return mid


def _class_of(e, obj):
    f = getattr(e, "class_of", None)
    if f is not None:
        return f(obj)
    return _new_class(e, "java/lang/Object")


def _new_class(e, name):
    cls = _classes(e)
    for k, v in cls.items():
        if v == name:
            return k
    a = _tmp(e, len(name) + 1)
    e.uc.mem_write(a, name.encode() + b"\x00")
    cls[a] = name
    return a


def _tmp(e, n):
    f = getattr(e, "tmp", None)
    if f is not None:
        return f(n)
    # 退路：用对象竞技场（_Emu64 有 alloc）
    return e.alloc(n)


# ===========================================================================
#  假 Android 运行时：Context / Application / File 的最小可用实现
# ===========================================================================
# genCKey 会走 QIMEI SDK，而 QIMEI SDK 要一个 android.content.Context：
#     ActivityThread.currentApplication()  -> Application
#     getFilesDir()/getCacheDir()          -> File -> getAbsolutePath()
#     getPackageName()                     -> "com.tencent.qqlive"
#     getSystemService(name)                -> 桩对象
# 下面这套让这条链"看起来"成立，从而能进到真正的 QIMEI/AES 分支。
FAKE_PKG = "com.tencent.qqlive"
FAKE_FILES_DIR = "/data/data/com.tencent.qqlive/files"
FAKE_CACHE_DIR = "/data/data/com.tencent.qqlive/cache"


def _fake_app(e):
    a = _obj_meta(e).get("__app__")
    if a is None:
        a = e.new_obj("android/app/Application", kind="app")
        e.obj_meta["__app__"] = a
    return a


def _fake_file(e, path):
    key = "__file__" + path
    a = _obj_meta(e).get(key)
    if a is None:
        a = e.new_obj("java/io/File", kind="file", path=path)
        e.obj_meta[key] = a
    return a


def _dispatch_method(e, obj, mid, arg1=0, arg2=0):
    """按 methodId 记录的方法名分派；返回 jvalue（指针或整数）。"""
    item = _mid_name(e).get(mid)
    name = item[0] if item else ""
    meta = _obj_meta(e).get(obj) or {}
    if e.verbose:
        e.logs.append("[CallMethod] %r on %s obj=%#x" % (name, meta.get("kind"), obj))
    if name in ("currentApplication",):
        return _fake_app(e)
    if name in ("getApplicationContext", "getBaseContext", "getApplication"):
        return _fake_app(e)
    if name in ("getFilesDir", "getNoBackupFilesDir"):
        return _fake_file(e, FAKE_FILES_DIR)
    if name in ("getCacheDir", "getCodeCacheDir"):
        return _fake_file(e, FAKE_CACHE_DIR)
    if name in ("getExternalFilesDir", "getExternalCacheDir"):
        return _fake_file(e, "/sdcard/Android/data/" + FAKE_PKG + "/files")
    if name in ("getAbsolutePath", "getPath", "getCanonicalPath", "getCanonicalFile"):
        p = meta.get("path", FAKE_FILES_DIR)
        if name == "getCanonicalFile":
            return _fake_file(e, p)
        return e.new_jstring(p)
    if name in ("exists", "mkdirs", "mkdir", "canRead", "canWrite", "isDirectory"):
        return 1
    if name in ("getName", "getHost"):
        return e.new_jstring(FAKE_PKG)
    if name == "getPackageName":
        return e.new_jstring(FAKE_PKG)
    if name == "getPackageCodePath":
        return e.new_jstring("/data/app/" + FAKE_PKG + "-1/base.apk")
    if name == "getSystemService":
        svc = e.read_cstr(arg1) if arg1 else ""
        return e.new_obj("android/os/Object", kind="service", name=svc)
    if name == "toString":
        return e.new_jstring(meta.get("path", FAKE_PKG))
    if name in ("hashCode",):
        return 1
    if name in ("length", "size"):
        return 0
    if name == "getDefaultDisplay":
        return e.new_obj("android/view/Display", kind="display", w=1080, h=1920)
    if name in ("getWidth", "getHeight", "getRawWidth", "getRawHeight"):
        return 1080 if "idth" in name else 1920
    if name in ("getMetrics", "getRealMetrics"):
        dm = arg1
        buf = (_obj_meta(e).get(dm) or {}).get("buf")
        if buf:
            for i, v in enumerate((1080, 1920, 480, 480, 0, 0, 0, 0)):
                try:
                    e.wr32(buf + 4 * i, v)
                except Exception:
                    break
        return 0
    if name in ("getInt",):
        return 0
    if name in ("getString",):
        return e.new_jstring("")
    if name in ("getIdentifier",):
        return 0
    if name in ("loadLibrary", "load"):
        return 0
    if name in ("getBytes", "toByteArray"):
        return e.new_byte_array(b"")
    # 其它一律返回 null / 0（不抛异常）
    return 0


def _jni_call(e, uc, static):
    obj = 0 if static else _x(e, 1)
    mid = _x(e, 2) if static else _x(e, 2)
    mid = _x(e, 2)
    if static:
        cls, mid, a1 = _x(e, 1), _x(e, 2), _x(e, 3)
        obj = 0
        val = _dispatch_method(e, obj, mid, a1, 0)
    else:
        val = _dispatch_method(e, obj, mid, _x(e, 3), _x(e, 4))
    _ret(e, val)


@H("CallObjectMethod")
def _j_com(e, uc):
    _jni_call(e, uc, False)


@H("CallObjectMethodV")
def _j_comv(e, uc):
    _jni_call(e, uc, False)


@H("CallObjectMethodA")
def _j_coma(e, uc):
    _jni_call(e, uc, False)


@H("CallStaticObjectMethod")
def _j_csom(e, uc):
    _jni_call(e, uc, True)


@H("CallStaticObjectMethodV")
def _j_csomv(e, uc):
    _jni_call(e, uc, True)


@H("CallStaticObjectMethodA")
def _j_csoma(e, uc):
    _jni_call(e, uc, True)


#: Android 的 File 目录接口在 QIMEI 里还会被反射成
#: ActivityThread.getSystemContext()/currentActivityThread() 等
@H("GetStaticObjectField")
def _j_gsobj2(e, uc):
    cls, fid = _x(e, 1), _x(e, 2)
    _ret(e, 0)


# --- JavaVM -------------------------------------------------------------
@H("vm_GetEnv")
def _v_getenv(e, uc):
    out, ver = _x(e, 1), _x(e, 2)
    if out:
        e.wr64(out, e.env)
    _ret(e, 0)


@H("vm_AttachCurrentThread")
def _v_attach(e, uc):
    out = _x(e, 1)
    if out:
        e.wr64(out, e.env)
    _ret(e, 0)


@H("vm_AttachCurrentThreadAsDaemon")
def _v_attachd(e, uc):
    return _v_attach(e, uc)


@H("vm_DetachCurrentThread")
def _v_detach(e, uc):
    _ret(e, 0)


@H("vm_DestroyJavaVM")
def _v_destroy(e, uc):
    _ret(e, 0)


# ===========================================================================
#  引擎管理
# ===========================================================================
_LOCK = threading.RLock()
_ENGINE = None
_STATE = {"path": None, "init_done": False, "version": None, "natives": {}}


def _engine():
    global _ENGINE
    if _ENGINE is not None:
        return _ENGINE
    p = so_path()
    if p is None:
        raise CKeyError(
            "找不到 libqimei.so；请设置环境变量 TV_QIMEI_SO，或放到 "
            "_so/lib/arm64-v8a/libqimei.so")
    _ENGINE = QimeiEmu(p, verbose=int(os.environ.get("TV_QIMEI_VERBOSE", "0")))
    _STATE["path"] = p
    return _ENGINE


def registered_natives():
    with _LOCK:
        e = _engine()
        if not e.natives:
            _jni_onload(e)
        return {k: dict(v) for k, v in e.natives.items()}


def _jni_onload(e):
    """执行 JNI_OnLoad(JavaVM*, void*)；返回其返回值（JNI 版本）。"""
    e.call(JNI_ONLOAD_ADDR, [e.vm, 0])
    return e.reg(e._R.UC_ARM64_REG_X0)


def _flush_threads(e, deadline=4000):
    """把 pthread_create 记录下来的工作线程按顺序跑完（共享同一 UC 实例）。"""
    n = 0
    while n < len(e.threads):
        t = e.threads[n]
        n += 1
        if t["done"]:
            continue
        t["done"] = True
        e.logs.append("[thread] run fn=%#x arg=%#x" % (t["fn"], t["arg"]))
        e.call(t["fn"], [t["arg"]])


def _setup(e):
    """JNI_OnLoad -> ckeyMoudleInit。"""
    if _STATE["init_done"]:
        return
    _jni_onload(e)
    _flush_threads(e)
    try:
        e.call(CKEY_MODULE_INIT_ADDR, [e.env, 0x1E000000, e.new_jstring("")])
        _flush_threads(e)
    except CKeyError as ex:
        e.logs.append("[ckeyMoudleInit] %s" % ex)
    _STATE["init_done"] = True


def ckey_module_init():
    """显式跑一次模块初始化（幂等）。"""
    with _LOCK:
        e = _engine()
        _setup(e)
        return dict(_STATE)


# ---------------------------------------------------------------------------
# 对外：生成 ckey
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
#  genCKey 的 15 参 ABI（来源：_off15/.../vinfo/ckey/CKeyFacade.smali:1428-1638
#  与 vinfo/common/f.smali:81-161，逐条 move 还原，比状态报告的表格更准）
# ---------------------------------------------------------------------------
#   dex 声明：
#     genCKey(J I S S S S S S [I I S S S S [B)[B
#
#   arm64 AAPCS：x0..x7 走前 8 个，其余从调用者 sp+0 开始每 8 字节一个槽。
#
#   槽位  类型      实参来源（Java）                          语义
#   ----  --------  ----------------------------------------  --------------------
#   x0    jlong     p1 (time)                                 Unix 秒
#   x1    jint      Integer.parseInt(p5)                      platform（10303=手机）
#   x2    jstring   p4 = g.e()                                ckey 版本串
#   x3    jstring   p3 = g.b()                                assetIdForCKey = vid
#   x4    jstring   p6 = g.d()                                drm/其它
#   x5    jstring   bb.a.c（QIMEI 缓存项的第三个字段）
#   x6    jstring   p0 = guid
#   x7    jstring   CKeyFacade.h（恒为 ""）
#   st+00 [I        p7（vinfo 传 null）
#   st+08 jint      p8（vinfo 传 0）
#   st+10 jstring   p9 = 请求 JSON 的 toString()
#   st+16 jstring   字面量 "guard"
#   st+24 jstring   CKeyFacade.f（空则 "0"）—— **不是** QIMEI（状态报告此处标反）
#   st+32 jstring   CKeyFacade.g = QIMEI36
#   st+40 [B        p10（vinfo 传 null；其它重载会传 "" 的字节）
#
#   返回值结构（实测，见 docs/19 §4）：
#       [4 字节 ASCII hex：cipher 长度][4 字节 ASCII hex：ckey 长度][cipher][ckey]
#   其中 cipher = base64url(p10)（p10 为空则长度 0），ckey = 真正的 cKey 串
#   （真机上形如 '--01' + base64url(844B) = 1130 字符）。

#: 手机端 ckey 版本串（libqimei 自报 V3.0.001；libckeygenerator 自报 ckey.5104.5.1.002）
DEFAULT_CKEY_VERSION = "V3.0.001"


def parse_envelope(buf: bytes) -> dict:
    """拆 genCKey 的返回值：[4 hex cipher_len][4 hex ckey_len][cipher][ckey]。"""
    out = {"raw": buf, "cipher_len": None, "ckey_len": None,
           "cipher": b"", "ckey": b""}
    if not buf or len(buf) < 8:
        return out
    try:
        cl = int(buf[0:4].decode("ascii"), 16)
        kl = int(buf[4:8].decode("ascii"), 16)
    except Exception:
        return out
    out["cipher_len"], out["ckey_len"] = cl, kl
    out["cipher"] = buf[8:8 + cl]
    out["ckey"] = buf[8 + cl:8 + cl + kl]
    return out


def gen_ckey_raw(*, guid, vid="", platform="10303", qimei="", ts=None,
                 encrypt_ver="4.2", ckey_version=DEFAULT_CKEY_VERSION,
                 drm="", cache_c=None, inner_q36="0", json_str="",
                 guard="guard", data=None, int_arr=None, int_arg=0,
                 reinit=False):
    """底层：按上表把 15 个实参摆好后直接执行原生 genCKey。

    返回 dict：
        ret      原生 jbyteArray 指针
        raw      返回的字节串
        envelope parse_envelope(raw)
        cipher   base64url 过的 p10
        ckey     原生算出的 cKey 文本（成功时形如 '--01...'）
        log      原生侧日志（fopen/openat/prop/thread/svc ...）
        threads  pthread_create 记录（只记录不执行：它们是 detached 上报线程）
    """
    e = _engine()
    ts = int(ts if ts is not None else time.time())
    with _LOCK:
        if reinit:
            _STATE["init_done"] = False
        _setup(e)
        _cn._TIME_OVERRIDE = ts
        try:
            e.setbyte_log = []
            e.threads = []
            e.logs = e.logs[-200:]
            js = {
                "x2": e.new_jstring(ckey_version or ""),
                "x3": e.new_jstring(vid or ""),
                "x4": e.new_jstring(drm or ""),
                "x5": e.new_jstring(qimei if cache_c is None else cache_c),
                "x6": e.new_jstring(guid or ""),
                "a11": e.new_jstring(json_str or ""),
                "a12": e.new_jstring(guard or "guard"),
                "a13": e.new_jstring(inner_q36 if inner_q36 else "0"),
                "a14": e.new_jstring(qimei or ""),
            }
            ia = e.new_int_array(int_arr) if int_arr else 0
            ba = (e.new_byte_array(data) if isinstance(data, (bytes, bytearray))
                  else (data or 0))
            argv = [e.env, 0x1E000000,
                    ts, int(platform),
                    js["x2"], js["x3"], js["x4"], js["x5"],
                    js["x6"], 0,
                    ia, int(int_arg), js["a11"], js["a12"], js["a14"], js["a13"],
                    ba]
            ret = e.call(GEN_CKEY_ADDR, argv, timeout=600000000)
            out = {"ret": ret, "raw": b"", "cipher": b"", "ckey": None,
                   "envelope": parse_envelope(b""),
                   "log": list(e.logs), "threads": list(e.threads),
                   "ts": ts, "platform": str(platform)}
            if ret:
                n = struct.unpack("<i", e.read_bytes(ret, 4))[0]
                raw = e.read_bytes(ret + 4, n) if n > 0 else b""
                env = parse_envelope(raw)
                out["raw"] = raw
                out["envelope"] = env
                out["cipher"] = env["cipher"]
                ck = env["ckey"] or raw
                out["ckey"] = ck.decode("utf-8", "replace") if ck else None
            return out
        finally:
            _cn._TIME_OVERRIDE = None


def _read_std_string(e, p):
    """尽力读一个 libc++ std::string 对象（两种布局都试）。返回 (size, bytes) 或 None。"""
    try:
        b = bytes(e.uc.mem_read(p, 24))
    except Exception:
        return None
    flag = b[0]
    cand = []
    if flag & 1:                      # 长串布局：size@+8, ptr@+16
        size = struct.unpack_from("<Q", b, 8)[0]
        ptr = struct.unpack_from("<Q", b, 16)[0]
        if 0 <= size <= 0x4000:
            cand.append((1, size, ptr))
    else:
        cand.append((0, flag >> 1, p + 1))
        size = struct.unpack_from("<Q", b, 8)[0]
        ptr = struct.unpack_from("<Q", b, 16)[0]
        if 0 < size <= 0x4000:
            cand.append((1, size, ptr))
    for _kind, size, ptr in cand:
        try:
            return size, (bytes(e.uc.mem_read(ptr, size)) if size else b"")
        except Exception:
            continue
    return None


def gate_report(*, guid, vid="", platform="10303", qimei="", cache_c=None, ts=None,
                encrypt_ver="4.2", ckey_version=DEFAULT_CKEY_VERSION, drm="",
                inner_q36="0", json_str="", guard="guard", data=None,
                int_arr=None, int_arg=0, reinit=False):
    """诊断：报告 `-1` 关卡到底在校验什么（第 4 轮结论的**可复现**入口）。

    返回 dict：
        input_hex        关卡校验的那个 std::string（= 第 6 实参 x5 经模块缓存得到的
                         hex 串；Java 侧是 `com/tencent/qimei/bb/a;->c`）
        decoded_len      = hex_decode(input_hex) 的长度（实测 QIMEI36 → 18）
        gate_len         = decoded_len - 4（0x1241d4 的 w21）
        len_gate_passed  是否到达 0x1242f4（= 长度/对齐门通过）
        chain_cmp        0x1244e4 处比较的两个 8 字节（解密结果 vs blob 自身）
        ok_block        是否到达 0x1247e0（真正的生成块）
        minus1           是否执行了 0x124710（`mov x4,#-1`）
        raw / ckey       原生返回值

    用法::

        from server.ckey_qimei import gate_report
        gate_report(guid=..., vid=..., qimei=..., cache_c="AA"*20)

    **不要**用它的输出代替 ckey；它只是把"卡在哪一步"变成可测的量。
    """
    from unicorn import UC_HOOK_CODE

    e = _engine()
    ev = {"input_hex": None, "decoded_len": None, "gate_len": None,
          "len_gate_passed": False, "chain_cmp": None, "ok_block": False,
          "minus1": False}
    _handles = []
    R = e._R

    def _reg(i):
        return e.reg(getattr(R, "UC_ARM64_REG_X%d" % i))

    def _bytes(p, n):
        try:
            return bytes(e.uc.mem_read(p, n))
        except Exception:
            return b""

    def _hook(addr, fn):
        def cb(uc, address, size, user):
            try:
                fn()
            except Exception:
                pass
        _handles.append(e.uc.hook_add(UC_HOOK_CODE, cb, begin=addr, end=addr + 1))

    def on_gate():
        s = _read_std_string(e, _reg(19) + 0x800)
        if s:
            ev["input_hex"] = s[1].decode("ascii", "replace")

    _hook(0x123FD0, on_gate)
    _hook(0x124040, lambda: ev.update(decoded_len=e.reg(R.UC_ARM64_REG_W22)))
    _hook(0x1241D4, lambda: ev.update(gate_len=e.reg(R.UC_ARM64_REG_W21)))
    _hook(GATE_LEN_PASS_ADDR, lambda: ev.update(len_gate_passed=True))
    _hook(CHAIN_CMP_ADDR, lambda: ev.update(chain_cmp=(
        _bytes(_reg(20), 8).hex(), _bytes(_reg(15), 8).hex())))
    _hook(GEN_OK_BLOCK_ADDR, lambda: ev.update(ok_block=True))
    _hook(MAKE_MINUS1_ADDR, lambda: ev.update(minus1=True))

    res = None
    try:
        res = gen_ckey_raw(guid=guid, vid=vid, platform=platform, qimei=qimei,
                           ts=ts, encrypt_ver=encrypt_ver,
                           ckey_version=ckey_version, drm=drm,
                           cache_c=cache_c, inner_q36=inner_q36,
                           json_str=json_str, guard=guard, data=data,
                           int_arr=int_arr, int_arg=int_arg, reinit=reinit)
    finally:
        for h in _handles:
            try:
                e.uc.hook_del(h)
            except Exception:
                pass
    if res is None:
        raise CKeyError("gate_report: gen_ckey_raw 未返回结果")
    ev["raw"] = res["raw"]
    ev["ckey"] = res["ckey"]
    ev["ok_block"] = bool(ev["ok_block"])
    if ev["decoded_len"] is not None:
        ev["decoded_len"] = int(ev["decoded_len"])
    if ev["gate_len"] is not None:
        ev["gate_len"] = int(ev["gate_len"])
    return ev


#: 实测**唯一**能让服务端密码学接受的 encryptVer（见 docs/19 §11）
WORKING_ENCRYPT_VERS = ("1.0", "2.0")
WORKING_ENCRYPT_VER = "2.0"


def _phone():
    """用 **ckey_native 自己的** arm64 引擎（不要用 QimeiEmu 的 `_engine()`）。

    注意：`ckey_qimei._engine()` 返回的是装了 libqimei.so 的 QimeiEmu，
    而 `make_ckey_phone` 需要的是装了 libckeygenerator.so 的 `_Emu64`。
    """
    return _cn._engine_phone()


def make_ckey(guid, vid="", platform="10303", qimei="", ts=None, encrypt_ver=None):
    """生成一个**服务端密码学接受**的 cKey（实测 `s=o` / `em=0`，能拿到播放地址）。

    重要（实测，见 docs/19 §11）
    ----------------------------
    目前**只有** `encryptVer ∈ {"1.0","2.0"}` 这一套协议会被接受，
    对应的 cKey 是 **240 字符 base64url、且不带 `--01` 前缀**
    （libckeygenerator 的 `GenCKey`，`ckey.5104.5.1.002` 引擎）。

    而手机端 vinfo 线上用的 `encryptVer=4.2` + `--01` + 1130 字符那一套
    由 `libqimei.so:genCKey` 产出，**本模块尚未复刻成功**（原生恒返回 `-1`，
    见 §5）。所以：

        make_ckey(guid, vid)                    -> 240 字符 ckey，配 encryptVer=2.0 可用
        make_ckey(..., encrypt_ver="4.2")       -> 抛 CKeyError（4.2 那条腿还没打通）

    **4.2 那条腿当前的确切卡点**（docs/19 §12，本轮实测）：`x5` 实参
    （Java `com/tencent/qimei/bb/a;->c`）必须是一段 hex 串，hex 解码后长度
    `= 4 + 8k, k >= 2`；真机上是 QIMEI SDK 的加密缓存 blob，我们只能给 QIMEI36
    （36 hex → 18 字节，形状就不对）。用 `gate_report(..., cache_c=<blob>)`
    可以把"还卡不卡在长度门"直接读出来。

    参数
    ----
    guid        : 设备 guid（32 位 hex）
    vid         : 视频 id
    platform    : 平台号（encryptVer 1.0/2.0 下实测**没有被绑定**）
    qimei       : QIMEI36
    ts          : Unix 秒；**必须新鲜**（实测 1 小时前就会退化成 85.-3 业务错）
    encrypt_ver : None -> 用可用的 "2.0"；给 "4.2"/"5.1" 会抛异常

    返回
    ----
    ckey 字符串（240 字符 base64url，无 `--01` 前缀）。

    失败抛 CKeyError。
    """
    if encrypt_ver is not None and str(encrypt_ver) not in WORKING_ENCRYPT_VERS:
        raise CKeyError(
            "encryptVer=%r 这条腿未打通：它需要 libqimei.so:genCKey 产出的 "
            "'--01'+base64url(844B)=1130 字符 cKey，而原生在 Unicorn 里恒返回 '-1'。\n"
            "第 4 轮已把根因压到**一条输入缺失**（见 docs/19 §12）：\n"
            "  genCKey 的第 6 实参 x5（Java 侧 com/tencent/qimei/bb/a;->c）必须是一个\n"
            "  hex 串，hex_decode 后长度 = 4 + 8k 且 >= %d 字节；真机上是 QIMEI SDK 的\n"
            "  加密缓存 blob。我们只能给它 QIMEI36（36 hex → 18 字节），于是\n"
            "  0x1241d8 `b.lt` 直接跳到 0x1242f0 → 0x1246b0 `mov w25,#2` →\n"
            "  0x124710 `mov x4,#-1` → \"%%lld\" → 返回 '-1'。\n"
            "  用 `gate_report(..., cache_c=<hex blob>)` 可以直接看到关卡读数。\n"
            "目前**唯一可用**的组合是 encryptVer ∈ %r（240 字符、无前缀）。"
            % (encrypt_ver, GATE_MIN_DECODED, WORKING_ENCRYPT_VERS))
    _phone()   # 预热/校验 libckeygenerator 引擎可用
    # 注意：**生成**用库自己的版本 "5.1"（= ckey.5104.5.1.002）；
    # "2.0" 是**请求参数** encryptVer，两者不是一回事。实测混用会得到 123 字符的
    # 错误形态（且服务端拒绝）。
    return _cn.make_ckey_phone(guid=guid, vid=vid, platform=str(platform),
                               ts=ts, qimei=qimei, encrypt_ver="5.1")


def make_ckey_ex(guid, vid="", platform="10303", qimei="", ts=None):
    """同 `make_ckey`，但把该一起发出去的参数也返回：

        {"cKey": <240 字符>, "encryptVer": "2.0", "platform": ..., "vid": ..., "ts": ...}

    这是**能直接拿 `s=o` 的完整组合**（实测 3 个 vid 全部 `em=0` 并带 fvkey）。
    """
    ts = int(ts if ts is not None else time.time())
    ck = make_ckey(guid=guid, vid=vid, platform=platform, qimei=qimei, ts=ts)
    return {"cKey": ck, "encryptVer": WORKING_ENCRYPT_VER,
            "platform": str(platform), "vid": vid, "ts": ts}


# ---------------------------------------------------------------------------
# 调试入口
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    import json
    if "-v" in sys.argv:
        os.environ["TV_QIMEI_VERBOSE"] = "1"
    if "--onload" in sys.argv:
        e = _engine()
        rc = _jni_onload(e)
        print("JNI_OnLoad -> %#x" % rc)
        for cls in sorted(e.natives):
            print("== %s" % cls)
            for n in sorted(e.natives[cls]):
                print("   %-24s %#x" % (n, e.natives[cls][n]))
    elif "--selftest" in sys.argv:
        Q = "114878e90dc70df00d2dc6f310001d51ab18"
        G = "1e5d5104de19f19c5aece62a2bcc516c"
        res = gen_ckey_raw(guid=G, vid="o00469d6jyd", platform="10303", qimei=Q,
                           ts=1795798720,
                           json_str='{"vid":"o00469d6jyd"}')
        print("raw      = %r" % res["raw"][:200])
        print("envelope = cipher_len=%s ckey_len=%s" %
              (res["envelope"]["cipher_len"], res["envelope"]["ckey_len"]))
        print("cipher   = %r" % res["cipher"][:80])
        print("ckey     = %r" % res["ckey"])
        print("threads  = %r" % (res["threads"],))
        print("log tail :")
        for l in res["log"][-12:]:
            print("   ", l)
    elif "--gate" in sys.argv:
        Q = "114878e90dc70df00d2dc6f310001d51ab18"
        G = "1e5d5104de19f19c5aece62a2bcc516c"
        print("基线（x5 = QIMEI36，等价于 bb.a.c 只有 QIMEI）：")
        for tag, cc in (("x5=QIMEI36", None),
                        ("x5=40 hex（4+16 字节）", "AABBCCDDEEFF00112233445566778899"
                                                   "AABBCCDD")):
            r = gate_report(guid=G, vid="o00469d6jyd", platform="10303", qimei=Q,
                            ts=1795798720, cache_c=cc,
                            json_str='{"vid":"o00469d6jyd"}')
            print("  %-24s input_hex=%r(%s) decoded_len=%s gate_len=%s "
                  "len_gate_passed=%s chain_cmp=%s ok_block=%s minus1=%s raw=%r" % (
                      tag, (r["input_hex"] or "")[:44],
                      len(r["input_hex"] or ""), r["decoded_len"], r["gate_len"],
                      r["len_gate_passed"], r["chain_cmp"], r["ok_block"],
                      r["minus1"], r["raw"][:40]))
    else:
        print(__doc__)
        print("用法: python ckey_qimei.py --onload | --selftest | --gate [-v]")
