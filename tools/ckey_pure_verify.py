#!/usr/bin/env python
"""ckey_pure 与 ckey_native(oracle) 的等价性验证。

用法（Windows / PowerShell，工作目录 = 项目根）::

    python tools\\ckey_pure_verify.py                 # 默认：vectors + oracle 200 + fuzz 200 + verify 100
    python tools\\ckey_pure_verify.py --vectors       # 只跑离线向量（不需要 unicorn）
    python tools\\ckey_pure_verify.py --oracle 300    # 随机 300 组，逐条与 native 比对
    python tools\\ckey_pure_verify.py --fuzz 500      # 只跑 pure：确定性 / 长度模型自洽
    python tools\\ckey_pure_verify.py --verify 200    # verify_ckey 回环：生成→解包→篡改必须失败
    python tools\\ckey_pure_verify.py --tv            # 顺便验 TV 腿（预期 NotImplementedError）
    python tools\\ckey_pure_verify.py --seed 12345

判定标准：**逐字节完全相同**才算通过。任何一条不等 → 打印差异并 ``sys.exit(1)``。

三条腿的状态
------------
* phone（arm64-v8a, ckey.5104.5.1.002）：pure 与 native 完全等价 → ✅
* tv（armeabi, ckey.42.2.2.1）：
  - ``ckey_native.make_ckey_tv`` 在本仓库里默认**必崩**（SO_CANDIDATES 把 *_arm64.so
    放在第一位，arm32 引擎拿 arm64 库去解码 → UC_ERR_WRITE_UNMAPPED）；
  - 把 ``TV_CKEY_SO`` 指到 ``replica/lib/libckeygenerator_arm32.so`` 后 native 才可用
    （本脚本会自动这么做，只为报告可测性）；
  - ``ckey_pure.make_ckey_tv`` 目前是显式 ``NotImplementedError``（见 docs/_drafts/C_ckey_pure.md），
    所以 TV 腿只做“是否按声明报错”的检查，**不假装等价**。
"""

from __future__ import annotations

import argparse
import io
import json
import os
import random
import sys
import time
import traceback

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
for _p in (os.path.join(_ROOT, "replica"), _ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

# Windows 控制台默认 GBK，中文/符号会炸；统一按 UTF-8 输出（不会 raise）。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                          # pragma: no cover
        pass

# --- 让 TV(arm32) 的 oracle 可用：必须在 import ckey_native 之前设好环境变量 -------
def _point_tv_so():
    if os.environ.get("TV_CKEY_SO"):
        return os.environ["TV_CKEY_SO"]
    for rel in (("replica", "lib", "libckeygenerator_arm32.so"),
                ("replica", "lib", "armeabi", "libckeygenerator.so"),
                ("temp", "apk", "_tv", "lib", "armeabi", "libckeygenerator.so")):
        p = os.path.join(_ROOT, *rel)
        if os.path.isfile(p):
            os.environ["TV_CKEY_SO"] = p
            return p
    return None


TV_SO = _point_tv_so()

from server import ckey_pure as pure          # noqa: E402
try:
    from server import ckey_native as native   # noqa: E402
except Exception:                             # pragma: no cover
    native = None

VECTORS = os.path.join(_HERE, "_ckey_vectors.json")

HEX = "0123456789abcdefABCDEF"
ALNUM = "abcdefghijklmnopqrstuvwxyz0123456789"

GUIDS = [
    "a6a6dbd185d4342ba9387b414c91ce4b",     # 32 hex 小写
    "A6A6DBD185D4342BA9387B414C91CE4B",     # 32 hex 大写
    "0" * 32,
    "f" * 32,
    "0123456789ABCDEF0123456789abcdef",     # 大小写混合
    "",                                      # 空
    "abc",                                   # 短
    "中文guid",                              # 非 ASCII
    "g" * 64,                                # 超长非 hex
]

VIDS = [
    "",                                      # 空串
    "q",                                     # 1 字节
    "q4100dpkd26",                           # 11 位（真实 vid 形状）
    "mzc00200x9k2q7f",
    "x" * 40,                                # 超长
    "x" * 200,                               # 极长
    "中文测试视频",                            # 中文
    "Ω≈ç√∫˜µ",                               # 多字节非中文
    "Zz9_-",                                 # 自定义 base64 字母表里那几个
    "~!@#$%^&*()",
    "a" * 8, "a" * 9, "a" * 10, "a" * 17, "a" * 18,   # 8 字节块边界
    "a b c",
    "0" * 32,
]

PLATFORMS = ["", "0", "1", "11", "10201", "10303", "101001", "1234567890",
             "9" * 100]

VERS = ["", "1", "2.0", "4.1", "4.2", "5.1", "10.10.10", "x" * 40]

TSS = [1, 2, 3, 1000000, 1795907286, 1795907287, 0x7FFFFFFF, 0x80000000,
       0x100000000, 0xFFFFFFFF, 0x1FFFFFFFF, 1234567890, 2 ** 40 + 12345,
       2 ** 60 + 7]

SSS = [None, "0123456789abcdef", "01234567", "DEADBEEFdeadbeef", "zzzzzzzz",
       "AAAAAAAA", "0000000000000000", "GGGGGGGGGGGGGGGG", "xyz!@#$%^&*()_+=;"]


# ---------------------------------------------------------------------------
#  工具
# ---------------------------------------------------------------------------
class Report:
    def __init__(self):
        self.ok = 0
        self.bad = 0
        self.fails = []

    def check(self, tag, args, got, want, got_exc=None, want_exc=None):
        same = (got == want) and (type(got_exc) is type(want_exc))
        if same:
            self.ok += 1
            return True
        self.bad += 1
        self.fails.append((tag, args, got, want, got_exc, want_exc))
        print("\n[DIFF] %s  args=%r" % (tag, args))
        if got_exc or want_exc:
            print("   pure  -> %r  %s" % (got, _fmt_exc(got_exc)))
            print("   native-> %r  %s" % (want, _fmt_exc(want_exc)))
        else:
            print("   pure  (len=%d): %r" % (len(got or ""), got))
            print("   native(len=%d): %r" % (len(want or ""), want))
            if got and want:
                for i, (a, b) in enumerate(zip(got, want)):
                    if a != b:
                        print("   首个差异 @%d: pure=%r native=%r" % (i, a, b))
                        break
        return False

    def summary(self, title):
        total = self.ok + self.bad
        rate = (100.0 * self.ok / total) if total else 100.0
        print("\n== %s: %d/%d 等价 (%.2f%%)%s"
              % (title, self.ok, total, rate, "" if not self.bad else "  ❌ 有差异"))
        return self.bad == 0


def _fmt_exc(e):
    if e is None:
        return ""
    return "%s(%s)" % (type(e).__name__, e)


def call(fn, kwargs):
    try:
        return fn(**kwargs), None
    except Exception as ex:                   # noqa: BLE001
        return None, ex


def native_available():
    if native is None:
        return False
    try:
        return bool(native.available_phone())
    except Exception:
        return False


# ---------------------------------------------------------------------------
#  1) 离线向量
# ---------------------------------------------------------------------------
def run_vectors(rep):
    if not os.path.isfile(VECTORS):
        print("[vectors] 缺少 %s，跳过" % VECTORS)
        return None
    with io.open(VECTORS, encoding="utf-8") as fh:
        data = json.load(fh)
    items = data.get("phone") or []
    print("[vectors] %s: %d 条 phone 向量" % (os.path.basename(VECTORS), len(items)))
    for i, item in enumerate(items):
        args = dict(item["args"])
        want = item.get("out")
        exp_exc = None
        if item.get("error") or want is None:
            exp_exc = item.get("error") or "empty"
        got, exc = call(pure.make_ckey_phone, args)
        if exp_exc is not None and exc is not None:
            rep.ok += 1
            continue
        rep.check("vector#%d" % i, args, got, want, exc, None)
    return rep.bad == 0


# ---------------------------------------------------------------------------
#  2) 随机对拍 oracle
# ---------------------------------------------------------------------------
def random_case(rnd, wide=True):
    c = {
        "guid": rnd.choice(GUIDS) if rnd.random() < 0.4 else
                "".join(rnd.choice(HEX) for _ in range(rnd.choice([0, 4, 16, 32, 48]))),
        "vid": rnd.choice(VIDS) if rnd.random() < 0.5 else
               "".join(rnd.choice(ALNUM + "-_.") for _ in range(rnd.randint(0, 60))),
        "platform": rnd.choice(PLATFORMS) if rnd.random() < 0.5
                    else str(rnd.randint(0, 10 ** 6)),
        "ts": rnd.choice(TSS) if rnd.random() < 0.5 else rnd.randint(1, 2 ** 45),
        "encrypt_ver": rnd.choice(VERS),
    }
    if wide and rnd.random() < 0.25:
        c["ss"] = rnd.choice(SSS)
    if wide and rnd.random() < 0.2:
        c["ints"] = tuple(rnd.choice([1, 2, 3, -1, 0, 2 ** 31 - 1, -5])
                          for _ in range(rnd.randint(1, 10)))
        c["mode"] = rnd.randint(0, min(pure.MODE_MAX, len(c["ints"])))
    if wide and rnd.random() < 0.2:
        c["int_a"] = rnd.randint(0, 255)
        c["int_b"] = rnd.randint(0, 2 ** 32 - 1)
        c["int_c"] = rnd.randint(0, 255)
    if wide and rnd.random() < 0.2:
        c["qimei"] = rnd.choice(["", "q" * 36, "a1b2c3d4e5f6", "中文"])
    return c


def run_oracle(rep, n, seed):
    if not native_available():
        print("[oracle] 没有可用的 native oracle（缺 unicorn / .so），跳过")
        return None
    rnd = random.Random(seed)
    print("[oracle] 随机 %d 组 phone 用例，pure vs native ..." % n)
    t0 = time.time()
    for i in range(n):
        c = random_case(rnd)
        got, gexc = call(pure.make_ckey_phone, c)
        want, wexc = call(native.make_ckey_phone, c)
        rep.check("oracle#%d" % i, c, got, want, gexc, wexc)
    print("[oracle] 用时 %.1fs" % (time.time() - t0))
    return rep.bad == 0


# ---------------------------------------------------------------------------
#  3) pure 自检（不需要 oracle）
# ---------------------------------------------------------------------------
def run_fuzz(rep, n, seed):
    rnd = random.Random(seed ^ 0x5EED)
    print("[fuzz] pure 自检 %d 组（确定性 / 长度模型 / 不崩）..." % n)
    bad0 = rep.bad
    for i in range(n):
        c = random_case(rnd)
        a, ea = call(pure.make_ckey_phone, c)
        b, eb = call(pure.make_ckey_phone, c)
        if (a != b) or (type(ea) is not type(eb)):
            rep.bad += 1
            print("\n[FUZZ] #%d 同输入不同输出: %r vs %r" % (i, a, b))
            continue
        if ea is not None:
            # ts<=0 → 与 native 一致的 ValueError
            if not (isinstance(ea, ValueError) and int(c["ts"]) <= 0):
                rep.bad += 1
                print("\n[FUZZ] #%d 非预期异常: %r" % (i, ea))
            else:
                rep.ok += 1
            continue
        plain = pure.build_phone_plaintext(
            c["guid"], c["vid"], c["platform"], c.get("qimei", ""),
            pure._pick_ss(c.get("ss")), c["encrypt_ver"], c["ts"],
            ints=c.get("ints"), int_a=c.get("int_a", pure.DEFAULT_INT_A),
            int_b=c.get("int_b", pure.DEFAULT_INT_B),
            int_c=c.get("int_c", pure.DEFAULT_INT_C),
            mode=c.get("mode", pure.DEFAULT_MODE))
        pad = (8 - ((len(plain) + 10) % 8)) % 8
        blocks = (len(plain) + pad + 3 + 7) // 8
        want_len = pure.b64_enc(bytes(8 + 8 * blocks + 4))
        if len(a) != len(want_len):
            rep.bad += 1
            print("\n[FUZZ] #%d 长度模型不自洽: 实际 %d 期望 %d (plain=%d)"
                  % (i, len(a), len(want_len), len(plain)))
            continue
        if any(ch not in pure.B64_ALPHA for ch in a):
            rep.bad += 1
            print("\n[FUZZ] #%d 输出含字母表外字符" % i)
            continue
        rep.ok += 1
    return rep.bad == bad0


# ---------------------------------------------------------------------------
#  4) verify_ckey 回环自检（生成 → 解包，篡改必须失败）
# ---------------------------------------------------------------------------
def run_verify(rep, n, seed):
    if not hasattr(pure, "verify_ckey"):
        print("[verify] ckey_pure 没有 verify_ckey，跳过")
        return None
    rnd = random.Random(seed ^ 0xC4E7)
    now = int(time.time())
    print("[verify] verify_ckey 回环自检 %d 组 ..." % n)
    bad0 = rep.bad
    for i in range(n):
        c = random_case(rnd)
        c["ts"] = now - rnd.randint(0, 120)          # 落进窗口
        key, exc = call(pure.make_ckey_phone, c)
        if exc is not None or not key:
            rep.bad += 1
            print("\n[VERIFY] #%d 生成失败: %r" % (i, exc))
            continue
        d = pure.verify_ckey(key)
        want = {"guid": c["guid"], "vid": c["vid"], "platform": c["platform"],
                "ts": c["ts"] & 0xFFFFFFFF, "encrypt_ver": c["encrypt_ver"]}
        got = {k: (d or {}).get(k) for k in want}
        if got != want:
            rep.bad += 1
            print("\n[VERIFY] #%d 回环字段不一致\n  want=%r\n  got =%r" % (i, want, got))
            continue
        # 篡改任意一个字符都必须失败
        muts = [0, len(key) // 3, len(key) // 2, len(key) - 2]
        ok_mut = True
        for pos in muts:
            ch = "A" if key[pos] != "A" else "B"
            bad_key = key[:pos] + ch + key[pos + 1:]
            if pure.verify_ckey(bad_key) is not None:
                ok_mut = False
                print("\n[VERIFY] #%d 篡改 @%d 竟然通过校验" % (i, pos))
        if not ok_mut:
            rep.bad += 1
            continue
        # 截断 / 超窗口 / 空 / 旧 JSON 形态都必须失败
        if pure.verify_ckey(key[:-3]) is not None:
            rep.bad += 1
            print("\n[VERIFY] #%d 截断后竟然通过校验" % i)
            continue
        stale = pure.make_ckey_phone(c["guid"], c["vid"], c["platform"],
                                    ts=now - 3600, encrypt_ver=c["encrypt_ver"])
        if pure.verify_ckey(stale, ttl=300) is not None:
            rep.bad += 1
            print("\n[VERIFY] #%d 过期 ckey 竟然通过校验" % i)
            continue
        if pure.verify_ckey("") is not None or pure.verify_ckey("!!!") is not None:
            rep.bad += 1
            print("\n[VERIFY] #%d 空/非法输入竟然通过校验" % i)
            continue
        rep.ok += 1

    # native 产物也必须能验（证明 verify 是"真算法"的逆，而不是自产自销）
    if native_available():
        cnt = 0
        for _ in range(20):
            c = random_case(rnd)
            c["ts"] = now - rnd.randint(0, 60)
            key, exc = call(native.make_ckey_phone, c)
            if exc is not None or not key:
                continue
            d = pure.verify_ckey(key)
            want = {"guid": c["guid"], "vid": c["vid"], "platform": c["platform"],
                    "ts": c["ts"] & 0xFFFFFFFF}
            if d and all(d.get(k) == v for k, v in want.items()):
                cnt += 1
                rep.ok += 1
            else:
                rep.bad += 1
                print("\n[VERIFY] native 产物无法还原: args=%r" % (c,))
        print("[verify] native 产物解包: %d/20 通过" % cnt)
    return rep.bad == bad0


# ---------------------------------------------------------------------------
#  5) TV 腿：只检查“是否按声明报错”
# ---------------------------------------------------------------------------
def run_tv(rep):
    print("\n[tv] TV(armeabi) 腿检查 ...")
    print("     TV_CKEY_SO = %s" % TV_SO)
    if TV_SO and native is not None:
        try:
            print("     native ck_version() = %r" % native.ck_version())
            got = native.make_ckey_tv(GUIDS[0], "q4100dpkd26", "10201", ts=1795907286)
            print("     native make_ckey_tv -> %d 字符: %r..." % (len(got), got[:24]))
        except Exception as ex:                # noqa: BLE001
            print("     native make_ckey_tv 失败: %s" % ex)
    try:
        v = pure.make_ckey_tv(GUIDS[0], "q4100dpkd26", "10201", ts=1795907286)
        rep.bad += 1
        print("     [FAIL] pure.make_ckey_tv 竟然返回了值（不允许伪造）: %r" % v)
    except NotImplementedError as ex:
        rep.ok += 1
        print("     [OK]   pure.make_ckey_tv 按声明抛 NotImplementedError")
        print("            %s" % str(ex).splitlines()[0])
    except Exception as ex:                    # noqa: BLE001
        rep.bad += 1
        print("     [FAIL] pure.make_ckey_tv 抛了非 NotImplementedError: %r" % ex)
    return rep.bad == 0


# ---------------------------------------------------------------------------
def main(argv=None):
    ap = argparse.ArgumentParser(description="ckey_pure 等价性验证")
    ap.add_argument("--vectors", action="store_true", help="只跑离线向量")
    ap.add_argument("--oracle", type=int, metavar="N", help="随机 N 组对拍 native")
    ap.add_argument("--fuzz", type=int, metavar="N", help="pure 自检 N 组")
    ap.add_argument("--verify", type=int, metavar="N",
                    help="verify_ckey 回环自检 N 组（生成→解包→篡改必须失败）")
    ap.add_argument("--tv", action="store_true", help="额外检查 TV 腿")
    ap.add_argument("--seed", type=int, default=20261129)
    ap.add_argument("--no-defaults", action="store_true",
                    help="不给任何模式时默认跑 vectors+oracle200+fuzz200+verify100")
    a = ap.parse_args(argv)

    mode_given = (a.vectors or a.oracle is not None or a.fuzz is not None
                  or a.verify is not None or a.tv or a.no_defaults)
    do_vec = a.vectors or not mode_given
    do_orc = a.oracle if a.oracle is not None else (200 if not mode_given else 0)
    do_fz = a.fuzz if a.fuzz is not None else (200 if not mode_given else 0)
    do_vf = a.verify if a.verify is not None else (100 if not mode_given else 0)
    do_tv = a.tv or not mode_given

    print("=" * 78)
    print("ckey_pure 等价性验证    python %s" % sys.version.split()[0])
    print("  pure  : %s" % pure.__file__)
    print("  native: %s" % (getattr(native, "__file__", "N/A")))
    print("  native oracle: %s" % ("可用" if native_available() else "不可用"))
    print("=" * 78)

    rep = Report()
    results = {}
    if do_vec:
        results["vectors"] = run_vectors(rep)
    if do_orc:
        results["oracle"] = run_oracle(rep, do_orc, a.seed)
    if do_fz:
        results["fuzz"] = run_fuzz(rep, do_fz, a.seed)
    if do_vf:
        results["verify"] = run_verify(rep, do_vf, a.seed)
    if do_tv:
        results["tv"] = run_tv(rep)

    print("\n" + "=" * 78)
    ok = rep.summary("总计")
    for k, v in results.items():
        print("  %-8s %s" % (k, {True: "[OK] 通过", False: "[FAIL] 未通过",
                                 None: "[SKIP] 跳过"}[v]))
    print("=" * 78)
    if rep.fails:
        print("\n失败明细（最多 10 条）:")
        for tag, args, got, want, ge, we in rep.fails[:10]:
            print("  %s args=%r" % (tag, args))
    if not ok:
        sys.exit(1)
    print("全部等价 [OK]")
    return 0


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:                          # noqa: BLE001
        traceback.print_exc()
        sys.exit(1)
