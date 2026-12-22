"""`replica/server/qimei_pure.py` 与 native（libqimei.so / Unicorn）的等价性验证。

做四件事，任一项不一致就打印差异并 `sys.exit(1)`：

  A. 响应解密：50+ 组密文，native `U.a(mode=2,key,iv,data)` @0xd0a20 vs 纯 Python
     `qimei_pure.decrypt_response`（AES-128-CBC / key=IV=0 / PKCS5 / 标准 base64）。
  B. 加密方向：native `U.a(mode=1,...)` vs `qimei_pure` 的 AES-CBC 加密（同一 key/iv）。
  C. qimei36：native 解出的 protobuf 用 `qimei_reg.parse_qimei` 与
     `qimei_pure.parse_qimei36` 双解析，36 位串必须完全一样。
  D. 注册信封：50+ 组 dev，native `uin/U.r(Z=1,...)` 产出的 body vs 纯 Python
     `envelope_fields` + `assemble_envelope`（cpt/ext/nn/tm 独立确定，ky/pms/sn 由 native
     注入后再逐字节比对整串）。

native 全部在**子进程**里跑（`qimei_reg.py` 记录的 Unicorn 全局 handler 污染问题），
父进程只 import 纯 Python 模块。

用法：
    python tools\\qimei_pure_verify.py              # 默认 52 组
    python tools\\qimei_pure_verify.py --cases 60
    python tools\\qimei_pure_verify.py --keep       # 保留子进程输出以便排查
"""
from __future__ import annotations

import argparse
import json
import os
import random
import subprocess
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.join(ROOT, "replica"))

from server import qimei_pure as QP  # noqa: E402  纯 Python，不碰 unicorn

#: `.so` 已从仓库移出、归档到 temp/native/；对拍时按候选顺序找归档副本
_SO_CANDIDATES = (
    os.path.join(ROOT, "replica", "server", "native", "libqimei.so"),
    os.path.join(ROOT, "temp", "native", "replica-bundled", "server", "native", "libqimei.so"),
    os.path.join(ROOT, "temp", "native", "_so", "lib", "arm64-v8a", "libqimei.so"),
)
SO = next((p for p in _SO_CANDIDATES if os.path.isfile(p)), _SO_CANDIDATES[0])
REG = os.path.join(ROOT, "replica", "server", "native", "_qimei_registry.json")
APP_KEY = QP.DEFAULT_APP_KEY
FROZEN_TS = 1795911495          # 固定时钟：让 tm 可比较
ZERO = QP.ZERO16


# ---------------------------------------------------------------------------
# 一、构造测试用例（确定性，可复现）
# ---------------------------------------------------------------------------
def make_dev_cases(n: int) -> list[dict]:
    rnd = random.Random(20261129)
    models = ["Pixel", "SM-G9910", "M2007J3SC", "V2055A", "iPhone14,3", ""]
    plat = ["1", "2", "10303", "android", ""]
    cases = [{"app_key": APP_KEY, "guid": "", "qimei": "", "model": "Pixel",
              "platform": "1", "ver": "8.1.3.171", "sdk_int": 33, "cmd": 1,
              "body": '{"1":"","2":"33"}', "max_body": 0x12, "os_ver": "13"}]
    while len(cases) < n:
        cases.append({
            "app_key": APP_KEY,
            "guid": "".join(rnd.choice("0123456789abcdef") for _ in range(32)),
            "qimei": "".join(rnd.choice("0123456789abcdef") for _ in range(16)),
            "model": rnd.choice(models),
            "platform": rnd.choice(plat),
            "ver": ".".join(str(rnd.randint(0, 20)) for _ in range(3)),
            "sdk_int": rnd.choice([28, 29, 30, 31, 33]),
            "cmd": rnd.choice([1, 1, 1, 2, 0, 3, 7, 18]),
            "body": json.dumps({str(k): "".join(rnd.choice("0123456789abcdef")
                                                for _ in range(rnd.randint(0, 12)))
                                for k in range(1, 8)}, separators=(",", ":")),
            "max_body": rnd.choice([0x12, 0x20, 0x40]),
            "os_ver": str(rnd.choice([9, 10, 11, 12, 13, 14])),
        })
    return cases[:n]


def make_crypto_cases(n: int) -> list[dict]:
    """生成 n 组「plaintext（含 36 位 qimei protobuf）」用于加/解密对照。"""
    rnd = random.Random(777)
    out = []
    for i in range(n):
        q36 = "".join(rnd.choice("0123456789abcdef") for _ in range(36))
        q16 = q36[:16]
        # protobuf: field1 = q16-ish 36B, field2 = q36（对齐 docs/29 §5 的形状）
        pb = b"\x0a\x24" + q36.encode() + b"\x12\x24" + q36.encode()
        extra = bytes(rnd.randrange(256) for _ in range(rnd.choice([0, 16, 32, 48])))
        out.append({"pb_hex": (pb + extra).hex(), "q36": q36, "q16": q16})
    return out


# ---------------------------------------------------------------------------
# 二、native 侧（子进程执行）
# ---------------------------------------------------------------------------
def native_child(spec_path: str, out_path: str) -> int:
    os.environ.setdefault("TV_QIMEI_SO", SO)
    os.environ.setdefault("TV_QIMEI_PROPS", "1")
    from server import ckey_native as _cn
    from server import ckey_qimei as q

    spec = json.load(open(spec_path, encoding="utf-8"))
    res = {"envelopes": [], "crypto": [], "real": [], "native_err": []}

    captured: list[str] = []

    @_cn._handler("NewStringUTF")
    def _nsu(e, uc):
        s = e.read_cstr(q._x(e, 1))
        if s.startswith("{") and '"cpt"' in s:
            captured.append(s)
        q._ret(e, e.new_jstring(s, maxlen=max(1024, len(s.encode()) + 1)))

    e = q._engine()
    errno_cell = e.tmp(16)
    _cn._HANDLERS["__errno"] = lambda e_, uc: q._ret(e_, errno_cell)
    q._jni_onload(e)
    q._flush_threads(e)
    nat = q.registered_natives()["com/tencent/qimei/uin/U"]
    ctx = e.new_obj("android/content/Context", kind="app")
    registry = (open(REG, encoding="utf-8").read().strip()
                if os.path.exists(REG) else "[]")
    e.call(nat["n2"], [e.env, 0, ctx, e.new_jstring(APP_KEY),
                       e.new_jstring(registry), 1])
    q._flush_threads(e)

    def build_env(case, ts=FROZEN_TS):
        import struct as _s
        _cn._TIME_OVERRIDE = ts
        captured.clear()
        vals = {0: case.get("app_key", APP_KEY), 1: "1", 2: case.get("ver", "8.1.3.171"),
                3: case.get("ver", "8.1.3.171"), 6: case.get("os_ver", "13"),
                9: case.get("model", "Pixel"), 10: "1", 12: "0", 14: "0"}
        if case.get("guid"):
            vals[11] = case["guid"]
        texts = [vals.get(i, "") for i in range(15)]
        arr = e.alloc(8 + 8 * len(texts))
        e.uc.mem_write(arr, _s.pack("<i", len(texts)) + b"\x00\x00\x00\x00")
        for i, t in enumerate(texts):
            e.wr64(arr + 8 + 8 * i, e.new_jstring(t))
        e.call(nat["r"], [e.env, 0, 1, int(case.get("sdk_int", 33)),
                          int(case.get("cmd", 1)),
                          e.new_jstring(case.get("body", '{"1":"","2":"33"}')),
                          int(case.get("max_body", 0x12)), arr, e.new_jstring("")])
        q._flush_threads(e)
        return captured[-1] if captured else ""

    # --- D: 信封 ---
    for i, case in enumerate(spec["dev_cases"]):
        try:
            body = build_env(case)
            res["envelopes"].append({"i": i, "body": body})
        except Exception as exc:  # noqa: BLE001
            res["native_err"].append("envelope[%d] %s" % (i, str(exc)[:200]))
            res["envelopes"].append({"i": i, "body": ""})
    # 同参数再跑一次，用于观测 ky/pms/sn 的 run-to-run 稳定性
    try:
        b1 = build_env(spec["dev_cases"][0])
        b2 = build_env(spec["dev_cases"][0])
        res["repeat"] = [b1, b2]
    except Exception as exc:  # noqa: BLE001
        res["native_err"].append("repeat %s" % str(exc)[:200])

    # --- A/B/C: 加解密 ---
    import struct as _s
    addr = nat["a"]
    cls = e.new_class("com/tencent/qimei/uin/U")

    def ncall(mode, key, iv, data):
        k = e.new_byte_array(list(key))
        v = e.new_byte_array(list(iv))
        d = e.new_byte_array(list(data))
        e.call(addr, [e.env, cls, mode, k, v, d])
        ptr = e.reg(e._R.UC_ARM64_REG_X0)
        if not ptr:
            return None
        n = _s.unpack("<i", e.read_bytes(ptr, 4))[0]
        if not (0 < n <= 1 << 20):
            return None
        return bytes(e.read_bytes(ptr + 4, n))

    for c in spec["crypto_cases"]:
        pt = bytes.fromhex(c["pb_hex"])
        enc = ncall(1, ZERO, ZERO, pt)
        dec = ncall(2, ZERO, ZERO, enc) if enc else None
        res["crypto"].append({"pb_hex": c["pb_hex"], "q36": c["q36"],
                              "native_enc": enc.hex() if enc else None,
                              "native_dec": dec.hex() if dec else None})

    for s in spec["real_samples"]:
        raw = __import__("base64").b64decode(s)
        dec = ncall(2, ZERO, ZERO, raw)
        res["real"].append({"b64": s, "native_dec": dec.hex() if dec else None})

    json.dump(res, open(out_path, "w", encoding="utf-8"))
    return 0


# ---------------------------------------------------------------------------
# 三、父进程：对比
# ---------------------------------------------------------------------------
FAILS: list[str] = []


def fail(msg: str):
    FAILS.append(msg)
    print("  ✗ " + msg)


def ok(msg: str):
    print("  ✓ " + msg)


def norm_native_body(s: str) -> str:
    r"""native 的 JSON 里 `\/` 是合法转义；逐字节比较时**保持原样**（纯 Python 也这么写）。"""
    return s


def compare_envelope(idx: int, case: dict, body: str):
    if not body:
        fail("信封[%d]: native 未产出信封" % idx)
        return
    try:
        nat = json.loads(norm_native_body(body))
    except Exception as exc:  # noqa: BLE001
        fail("信封[%d]: native body 不是 JSON (%s)" % (idx, str(exc)[:80]))
        return
    pure = QP.envelope_fields(case, now_ms=FROZEN_TS * 1000)
    for k in ("cpt", "nn", "tm"):
        if nat.get(k) != pure[k]:
            fail("信封[%d].%s: native=%r pure=%r" % (idx, k, nat.get(k), pure[k]))
    if nat.get("ext") != pure["ext"]:
        fail("信封[%d].ext: native=%r pure=%r" % (idx, nat.get("ext"), pure["ext"]))
    # 键集合：cpt=="1" 才有 ky
    want_keys = (["cpt", "ext", "ky", "nn", "pms", "sn", "tm"] if pure["cpt"] == "1"
                 else ["cpt", "ext", "nn", "pms", "sn", "tm"])
    if list(nat) != want_keys:
        fail("信封[%d]: 键集合/顺序 %s != 期望 %s" % (idx, list(nat), want_keys))
    # 整串序列化（ky/pms/sn 用 native 值注入）
    rebuilt = QP.assemble_envelope(pure, ky=nat.get("ky"), pms=nat["pms"], sn=nat["sn"])
    if rebuilt.decode() != body:
        # 打印第一个不同位置
        a, b = rebuilt.decode(), body
        pos = next((i for i in range(min(len(a), len(b))) if a[i] != b[i]), min(len(a), len(b)))
        fail("信封[%d]: 整串不等 len %d/%d, 首个差异 @%d: pure=%r native=%r"
             % (idx, len(a), len(b), pos, a[pos:pos + 30], b[pos:pos + 30]))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", type=int, default=52)
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--child", nargs=2, metavar=("SPEC", "OUT"))
    a = ap.parse_args()
    if a.child:
        return native_child(a.child[0], a.child[1])

    n = a.cases
    dev_cases = make_dev_cases(n)
    crypto_cases = make_crypto_cases(n)
    real_path = os.path.join(ROOT, "tools", "_qimei_resp_samples.json")
    real = json.load(open(real_path, encoding="utf-8"))["samples"]
    exp_path = os.path.join(ROOT, "tools", "_qimei_decrypted.json")
    expected36 = [r["2"] for r in json.load(open(exp_path, encoding="utf-8"))["results"]]

    tmp = tempfile.mkdtemp(prefix="qimei_pure_verify_")
    spec = os.path.join(tmp, "spec.json")
    outp = os.path.join(tmp, "native.json")
    json.dump({"dev_cases": dev_cases, "crypto_cases": crypto_cases,
               "real_samples": real}, open(spec, "w", encoding="utf-8"))

    print("=" * 78)
    print("QIMEI 纯 Python vs native 等价性验证")
    print("  信封组数=%d  加解密组数=%d  真实响应样本=%d" % (n, n, len(real)))
    print("  native 子进程输出: %s" % outp)
    print("=" * 78)

    t = __import__("time").time()
    proc = subprocess.run([sys.executable, os.path.abspath(__file__),
                           "--child", spec, outp],
                          cwd=ROOT, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        print(proc.stdout[-2000:])
        print(proc.stderr[-4000:], file=sys.stderr)
        print("native 子进程失败")
        return 2
    print("native 用时 %.1fs" % (__import__("time").time() - t))
    nat = json.load(open(outp, encoding="utf-8"))
    for err in nat.get("native_err", []):
        fail("native 侧异常: " + err)

    # ---- A: 真实服务端响应样本 ----
    print("\n[A] 真实响应样本解密（服务端实际下发的 data）")
    for i, (r, exp) in enumerate(zip(nat["real"], expected36)):
        if r["native_dec"] is None:
            fail("样本[%d]: native 解密返回 NULL" % i)
            continue
        native_pt = bytes.fromhex(r["native_dec"])
        pure_pt = QP.decrypt_response(r["b64"])
        if pure_pt != native_pt:
            fail("样本[%d]: 纯 Python 解密 != native (%d vs %d 字节)"
                 % (i, len(pure_pt), len(native_pt)))
            continue
        q36 = QP.parse_qimei36(pure_pt)
        if q36 != exp:
            fail("样本[%d]: qimei36 %r != 期望 %r" % (i, q36, exp))
            continue
        ok("样本[%d]: 解密 %d 字节一致, qimei36=%s" % (i, len(pure_pt), q36))

    # ---- B/C: 合成加解密 ----
    print("\n[B/C] 合成密文：native 加/解密 vs 纯 Python（%d 组）" % len(nat["crypto"]))
    enc_bad = dec_bad = q_bad = 0
    for i, c in enumerate(nat["crypto"]):
        pt = bytes.fromhex(c["pb_hex"])
        if not c["native_enc"]:
            fail("加解密[%d]: native mode=1 返回 NULL" % i)
            continue
        native_ct = bytes.fromhex(c["native_enc"])
        pure_ct = QP.aes_cbc_encrypt(ZERO, ZERO, QP.pkcs5_pad(pt))
        if pure_ct != native_ct:
            enc_bad += 1
            fail("加解密[%d]: 加密不等 native (len %d/%d)" % (i, len(pure_ct), len(native_ct)))
        if not c["native_dec"]:
            fail("加解密[%d]: native mode=2 返回 NULL" % i)
            continue
        native_pt = bytes.fromhex(c["native_dec"])
        pure_pt = QP.decrypt_response(__import__("base64").b64encode(native_ct).decode())
        if pure_pt != native_pt:
            dec_bad += 1
            fail("加解密[%d]: 解密不等 native (len %d/%d)" % (i, len(pure_pt), len(native_pt)))
        if pure_pt != pt:
            dec_bad += 1
            fail("加解密[%d]: 往返明文不一致" % i)
        q36 = QP.parse_qimei36(pure_pt)
        if q36 != c["q36"]:
            q_bad += 1
            fail("加解密[%d]: qimei36 %r != %r" % (i, q36, c["q36"]))
    if not (enc_bad or dec_bad or q_bad):
        ok("%d 组：AES-CBC 加密/解密/PKCS5/qimei36 全部与 native 一致" % len(nat["crypto"]))

    # ---- D: 信封 ----
    print("\n[D] 注册信封（%d 组 dev，时钟冻结在 %d）" % (n, FROZEN_TS))
    for i, (case, ent) in enumerate(zip(dev_cases, nat["envelopes"])):
        compare_envelope(i, case, ent["body"])
    if not FAILS:
        # 只在全绿时打一行汇总，避免刷屏
        all_body = [e["body"] for e in nat["envelopes"] if e["body"]]
        if all_body:
            ok("%d 组信封：cpt/ext/nn/tm 与整串序列化（含 `\\/` 转义）全部 byte-exact"
               % len(all_body))

    # ---- 附带观测：native 侧 run-to-run 稳定性 ----
    print("\n[E] native 自身 run-to-run 稳定性（同参数连跑两次）")
    rep = nat.get("repeat") or []
    if len(rep) == 2 and all(rep):
        f1 = json.loads(norm_native_body(rep[0]))
        f2 = json.loads(norm_native_body(rep[1]))
        for k in ("cpt", "ext", "nn", "tm", "ky", "pms", "sn"):
            same = f1.get(k) == f2.get(k)
            print("    %-4s %s" % (k, "相同" if same else "不同"))
        print("    说明：ky 每次不同（RSA PKCS#1 v1.5 随机填充）；"
              "pms/sn 在**同一进程内**因 RNG 前进而不同，"
              "新进程固定时钟下可复现。")
    else:
        fail("repeat 观测缺失")

    print("\n" + "=" * 78)
    if FAILS:
        print("失败 %d 项：" % len(FAILS))
        for m in FAILS[:40]:
            print("  - " + m)
        print("=" * 78)
        return 1
    print("全部通过：解密/加密/qimei36/信封序列化均与 native 逐字节一致")
    print("=" * 78)
    if not a.keep:
        for f in (spec, outp):
            try:
                os.remove(f)
            except OSError:
                pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
