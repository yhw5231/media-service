"""验证 `replica/server/ckey_qimei_pure.py`（纯 Python genCKey）—— 探测 / 判据脚本。

跑三类判定，最后打印一张判定表，用退出码表达成败：

    A. native vs pure 逐字节对比（≥50 组，第 6 实参 x5 = vskey 容器）
       对每组输入，同时取
           native: hex 解码长度 / 长度门 w21 / 是否过长度门 / 链累加值 / 链比较目标 /
                   hash33 值 / 是否走 0x124710(-1) / 是否到达 0x1247e0(生成块)
           pure  : 同一组读数（ckey_qimei_pure.parse_cache_blob）
       逐字段比对。
    B. 纯 Python `gen_ckey()` 输出的**结构合法性**
       （1130 字符 / `--01` / base64url 字符集 / 解出来正好 844 字节 / 载荷自洽）
    C. **真实服务端**接受性（getvinfo + encryptVer 4.2 / 5.1，匿名、无登录、<=20 次）
       原样打印回显的 s / em / exem / msg。

用法：
    python tools\\ckey_qimei_pure_probe.py             # 全跑
    python tools\\ckey_qimei_pure_probe.py --no-net    # 只跑 A+B
    python tools\\ckey_qimei_pure_probe.py -n 60       # A 的用例数

退出码：
    0  A+B 全过，且 C 与预期一致（纯 Python cKey 被拒 + 对照项通过）
    1  A 或 B 有失败
    2  C 出现非预期结果
    3  A+B 全过但 C 因网络失败跳过
    4  找不到 unicorn / .so，A 无法跑（B、C 照跑）
"""
from __future__ import annotations

import argparse
import json
import os
import random
import struct
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, ".."))
for p in (_ROOT, os.path.join(_ROOT, "replica", "server")):
    if p not in sys.path:
        sys.path.insert(0, p)

import ckey_qimei_pure as P  # noqa: E402

GUID = "1e5d5104de19f19c5aece62a2bcc516c"
VID = "o00469d6jyd"
PLATFORM = "10303"
QIMEI = "114878e90dc70df00d2dc6f310001d51ab18"
TS = 1795798720

ROWS: list[dict] = []


def row(part: str, case: str, result: str, expect: str, note: str = "") -> None:
    ROWS.append({"part": part, "case": case, "result": result,
                 "expect": expect, "note": note})
    print("  [%s] %-52s %-10s (期望 %-10s) %s" % (part, case, result, expect, note))


# ---------------------------------------------------------------------------
#  A. native vs pure
# ---------------------------------------------------------------------------
def native_readings(hexblob: str) -> dict:
    """用 Unicorn 跑一次原生 genCKey，只读地抓 x5 校验那一段的读数。"""
    from unicorn import UC_HOOK_CODE
    import ckey_qimei as cq

    e = cq._engine()
    R, uc = e._R, e.uc
    ev = {"decoded_len": None, "gate_len": None, "len_gate_passed": False,
          "chain": None, "hash_raw": None, "plain": None, "minus1": 0, "ok": 0,
          "hex_len": None, "len_prefail": False}
    hs = []

    def X(i):
        return e.reg(getattr(R, "UC_ARM64_REG_X%d" % i))

    def W(i):
        return e.reg(getattr(R, "UC_ARM64_REG_W%d" % i))

    def rd(p, n):
        try:
            return bytes(uc.mem_read(p, n))
        except Exception:
            return b"\x00" * n

    def dstr(p):
        b = rd(p, 24)
        if b[0] & 1:
            size = struct.unpack_from("<Q", b, 8)[0]
            ptr = struct.unpack_from("<Q", b, 16)[0]
        else:
            size = b[0] >> 1
            ptr = p + 1
        if size > 0x1000:
            return b""
        return rd(ptr, size)

    def hook(addr, fn):
        def cb(uc_, a, s, u):
            try:
                fn()
            except Exception:
                pass
        hs.append(uc.hook_add(UC_HOOK_CODE, cb, begin=addr, end=addr + 1))

    hook(0x123FD0, lambda: ev.update(hex_len=W(8)))
    hook(0x124040, lambda: ev.update(decoded_len=W(22)))
    hook(0x1241D4, lambda: ev.update(gate_len=W(21)))
    hook(0x1242F4, lambda: ev.update(len_gate_passed=True))
    hook(0x1244E4, lambda: ev.update(chain=(rd(X(20), 8), rd(X(15), 8))))
    hook(0x1245D4, lambda: ev.update(plain=dstr(X(19) + 0x9A90)))
    hook(0x124610, lambda: ev.update(hash_raw=W(10)))
    hook(0x124710, lambda: ev.update(minus1=ev["minus1"] + 1))
    hook(0x124720, lambda: ev.update(minus1=ev["minus1"] + 1))   # 另一条 -1 入口
    hook(0x1247E0, lambda: ev.update(ok=ev["ok"] + 1))

    try:
        r = cq.gen_ckey_raw(guid=GUID, vid=VID, platform=PLATFORM, qimei=QIMEI,
                            ts=TS, cache_c=hexblob, json_str='{"vid":"%s"}' % VID)
    finally:
        for h in hs:
            try:
                uc.hook_del(h)
            except Exception:
                pass
    ev["raw_minus1"] = (r["raw"] == b"-1")
    ev["minus1"] = bool(ev["minus1"] > 0 or ev["raw_minus1"])
    ev["ok"] = ev["ok"] > 0
    ev["raw"] = r["raw"]
    return ev


def make_cases(n: int) -> list[str]:
    """构造 A 部分的用例集：随机容器 + 边界长度 + 伪造容器 + 真机 QIMEI36。"""
    rng = random.Random(0x5161)
    cases: list[str] = [
        QIMEI,                                        # 真机 QIMEI36（18B）
        "",
        "AABBCCDDEEFF0011",                           # 8B：太短
        "00" * 16,                                    # 16B：仍不够
        "00" * 20,                                    # 20B：形状刚好
        "00" * 28,
        "A" * 39,                                     # 奇数长度
        "ZZ" * 20,                                    # 非 hex
        "AB" * 300,                                   # 超长（>0x3ff）
    ]
    # 伪造容器（链+标签都对，原生会走到 TLV 迭代器那一步）
    for nmid in range(0, 4):
        M = bytes([rng.randrange(256) for _ in range(8)])
        mids = [bytes([0xA0 + i]) * 8 for i in range(nmid)]
        cases.append(P.forge_cache_blob(M, mids).hex())
    # 真·随机容器（绝大多数会在长度门/链上失败）
    while len(cases) < n:
        k = rng.choice([2, 2, 3, 4, 6])
        total = 4 + 8 * k
        cases.append(bytes(rng.randrange(256) for _ in range(total)).hex())
    return cases[:max(n, 12)]


def part_a(n: int) -> bool | None:
    print("\n=== A. native vs pure：x5（vskey）容器校验逐字段对比（%d 组）===" % n)
    try:
        import ckey_qimei as _cq  # noqa: F401  仅探测可用性
    except Exception as ex:
        row("A", "native 引擎可用性", "SKIP", "OK", "import ckey_qimei 失败：%s" % ex)
        return None
    cases = make_cases(n)
    ok_all = True
    nfields = 0
    for i, hexblob in enumerate(cases):
        try:
            nat = native_readings(hexblob)
        except Exception as ex:
            row("A", "case#%02d native 异常" % i, "FAIL", "OK", repr(ex)[:80])
            ok_all = False
            continue
        pure = P.parse_cache_blob(hexblob)
        g = pure["gate"]
        checks = []
        # 1) hex 解码后的长度（非 hex 时原生解出空串 → 0）
        nat_dec = nat["decoded_len"]
        if nat_dec is not None:
            checks.append(("decoded_len", nat_dec, len(pure.get("decoded") or b"")))
        # 2) 长度门 w21
        if nat["gate_len"] is not None:
            checks.append(("gate_len", nat["gate_len"], g["gate_len"]))
        # 3) 是否过长度门（原生的 0x1242f4 在 5 道门都过之后才到达）
        checks.append(("len_gate_passed", nat["len_gate_passed"],
                       pure["pass_to_0x1242f4"]))
        # 4) 链累加值 / 比较目标
        if nat["chain"] is not None:
            acc, tgt = nat["chain"]
            checks.append(("chain_acc", acc,
                           pure["chain_acc"][-1] if pure["chain_acc"] else b""))
            checks.append(("chain_target", tgt, pure["chain_target"] or b""))
            checks.append(("chain_ok", acc == tgt, pure["chain_ok"]))
        # 5) hash33（用原生自己的明文缓冲，比纯 Python 的 hash33 实现）
        if nat["plain"] is not None and nat["hash_raw"] is not None:
            checks.append(("hash33", nat["hash_raw"] & 0x7FFFFFFF,
                           P.hash33(nat["plain"])))
        # 6) 末态：-1（纯 Python 只能预测"一定 -1"；全过时第 6 道门未建模 → 不预测）
        pred = pure.get("returns_minus1")
        if pred is not None:
            checks.append(("returns_minus1", nat["minus1"], pred))
        bad = [(nm, a, b) for nm, a, b in checks if a != b]
        nfields += len(checks)
        tag = hexblob[:24] + ("…" if len(hexblob) > 24 else "")
        if bad:
            ok_all = False
            row("A", "case#%02d %s" % (i, tag), "FAIL", "MATCH",
                "; ".join("%s native=%r pure=%r" % (nm, a, b) for nm, a, b in bad)[:150])
        else:
            row("A", "case#%02d %s" % (i, tag), "MATCH", "MATCH",
                "len=%s chain=%s hash=%s" % (nat["decoded_len"],
                                             "ok" if pure["chain_ok"] else "fail",
                                             "ok" if pure["tag_ok"] else "fail"))
    print("  —— A 共比对 %d 个字段 / %d 组" % (nfields, len(cases)))
    return ok_all


# ---------------------------------------------------------------------------
#  B. 结构合法性
# ---------------------------------------------------------------------------
def part_b() -> bool:
    print("\n=== B. 纯 Python gen_ckey() 的结构合法性 ===")
    base = {"ts": TS, "platform": PLATFORM, "vid": VID, "guid": GUID, "qimei": QIMEI,
            "ckey_version": "V3.0.001"}
    ck = P.gen_ckey(base)
    ok = True

    def chk(name, cond, expect="PASS", note=""):
        nonlocal ok
        row("B", name, "PASS" if cond else "FAIL", expect, note)
        ok = ok and bool(cond)

    chk("available() == True", P.available() is True)
    chk("长度 == 1130", len(ck) == P.CKEY_LEN, note="len=%d" % len(ck))
    chk("前缀 == --01", ck.startswith("--01"), note=ck[:4])
    alpha = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")
    chk("base64url 字符集", set(ck[4:]) <= alpha)
    try:
        pl = P.uncontainer(ck)
        chk("解出 844 字节载荷", len(pl) == P.PAYLOAD_LEN, note="len=%d" % len(pl))
    except Exception as ex:
        pl = b""
        chk("解出 844 字节载荷", False, note=repr(ex))
    v = P.validate_cache_blob(pl)
    chk("载荷自洽（链+hash33）", v["verdict"] == "GATE_OK",
        note="verdict=%s chain_ok=%s tag_ok=%s" % (v["verdict"], v["chain_ok"], v["tag_ok"]))
    ck2 = P.gen_ckey(dict(base))
    chk("确定性（同输入同输出）", ck == ck2)
    ck3 = P.gen_ckey(dict(base, vid="i0032qxbi2v"))
    chk("vid 变化 → cKey 变化", ck3 != ck)
    try:
        P.gen_ckey(base, strict=True)
        chk("strict=True 必须抛错（载荷未定案）", False)
    except P.CKeyError:
        chk("strict=True 必须抛错（载荷未定案）", True)
    try:
        P.gen_ckey(base, strict="vskey")
        chk("strict='vskey' 无 vskey 必须抛错", False)
    except P.CKeyError:
        chk("strict='vskey' 无 vskey 必须抛错", True)
    forged = P.forge_cache_blob(bytes.fromhex("0001020304050607"), [b"\xa0" * 8]).hex()
    try:
        P.gen_ckey(dict(base, cache_c=forged), strict="vskey")
        chk("strict='vskey' 接受自造容器", True, note="链+hash33 自洽即可")
    except P.CKeyError as ex:
        chk("strict='vskey' 接受自造容器", False, note=str(ex)[:90])
    return ok


# ---------------------------------------------------------------------------
#  C. 真实服务端接受性
# ---------------------------------------------------------------------------
def part_c(pure_ckey: str, limit: int = 20) -> str:
    print("\n=== C. 真实服务端（getvinfo，匿名，无登录，<=%d 次）===" % limit)
    try:
        from tools.ckey_oracle import verify
    except Exception as ex:
        row("C", "import tools.ckey_oracle", "SKIP", "OK", repr(ex)[:80])
        return "SKIP"

    _alpha = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    _r = random.Random(7)
    jitter = "--01" + "".join(_r.choice(_alpha) for _ in range(1126))
    cases = [
        ("无 cKey（对照组，encryptVer=4.2）", None, "4.2", "REJECT"),
        ("纯 Python cKey（4.2）", pure_ckey, "4.2", "REJECT"),
        ("纯 Python cKey（5.1）", pure_ckey, "5.1", "REJECT"),
        ("同形随机串（4.2）", jitter, "4.2", "REJECT"),
        ("纯 Python cKey 末位改 1 字符（4.2）", pure_ckey[:-1] + ("A" if pure_ckey[-1] != "A" else "B"),
         "4.2", "REJECT"),
        ("纯 Python cKey（1.0 腿，应显示协议不识别）", pure_ckey, "1.0", "REJECT"),
    ]
    # 对照：libckeygenerator 的 240 字符 cKey（另一条腿），用来证明 oracle 不是"全拒"
    try:
        import ckey_qimei as cq
        phone = cq.make_ckey(GUID, VID, PLATFORM, QIMEI, ts=int(time.time()))
        if phone and len(phone) > 0:
            cases.append(("对照：libckeygenerator 240 字符 cKey（encryptVer=2.0）",
                          phone, "2.0", "PASS"))
    except Exception as ex:
        print("  （跳过 libckeygenerator 对照：%s）" % repr(ex)[:70])

    net_fail = 0
    unexpected = 0
    for name, ck, ev, expect in cases[:limit]:
        r = verify(ck, encrypt_ver=ev, vid=VID, platform=PLATFORM,
                   guid=GUID, qimei=QIMEI)
        if r["verdict"] == "NETFAIL":
            net_fail += 1
            row("C", name, "NETFAIL", "—", str(r.get("error"))[:70])
            continue
        got = "PASS" if r["verdict"] == "PASS" else ("REJECT" if r["verdict"] == "REJECT"
                                                    else r["verdict"])
        okv = (got == expect)
        if not okv:
            unexpected += 1
        row("C", name, got, expect,
            "s=%s em=%s exem=%s msg=%s" % (r.get("s"), r.get("em"), r.get("exem"),
                                           str(r.get("msg"))[:40]))
    if net_fail == len(cases):
        return "SKIP"
    return "OK" if unexpected == 0 else "UNEXPECTED"


# ---------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("-n", "--cases", type=int, default=56, help="A 部分用例数（>=50）")
    ap.add_argument("--no-net", action="store_true", help="跳过 C（真实服务端）")
    a = ap.parse_args()

    print("纯 Python genCKey 探测 / 判据表")
    print("  module : replica/server/ckey_qimei_pure.py")
    print("  目标   : libqimei.so genCKey（cKey 4.x / 5.1 腿）")
    print("  上下文 : platform=%s vid=%s guid=%s ts=%d" % (PLATFORM, VID, GUID, TS))

    ok_a = part_a(max(50, a.cases))
    ok_b = part_b()
    status_c = "SKIP"
    if not a.no_net:
        base = {"ts": TS, "platform": PLATFORM, "vid": VID, "guid": GUID,
                "qimei": QIMEI}
        status_c = part_c(P.gen_ckey(base))
    else:
        print("\n=== C. 真实服务端：已跳过（--no-net）===")

    print("\n" + "=" * 86)
    print("判定表汇总（%d 条）" % len(ROWS))
    print("=" * 86)
    print("%-4s %-56s %-10s %-10s" % ("part", "case", "result", "expect"))
    for r in ROWS:
        print("%-4s %-56s %-10s %-10s %s" % (r["part"], r["case"][:56], r["result"],
                                             r["expect"], r["note"][:60]))
    nfail = sum(1 for r in ROWS if r["result"] == "FAIL")
    print("-" * 86)
    print("A(native vs pure) = %s ; B(结构) = %s ; C(服务端) = %s"
          % ("SKIP" if ok_a is None else ("OK" if ok_a else "FAIL"),
             "OK" if ok_b else "FAIL", status_c))
    print("结论：%s" % (
        "A/B 全过；真实服务端按预期拒绝纯 Python cKey（844 字节载荷明文布局未定案），"
        "对照项按预期通过" if (ok_a and ok_b and status_c == "OK") else
        ("A 无法运行（缺 unicorn/.so），B/C 结果见上表" if ok_a is None else
         ("A/B 有失败项，见上表" if not (ok_a and ok_b) else
          ("A/B 全过；C 因网络/--no-net 跳过（未验证服务端接受性）"
           if status_c == "SKIP" else
           "A/B 全过但服务端结果与预期不一致，见上表")))))
    if ok_a is None:
        return 4
    if not (ok_a and ok_b):
        return 1
    if status_c == "OK":
        return 0
    if status_c == "SKIP":
        return 3
    return 2


if __name__ == "__main__":
    sys.exit(main())
