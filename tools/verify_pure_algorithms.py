"""一键验收：所有"原 .so 算法"的纯 Python 实现（含洁净度断言）。

跑三件事：
  1. `tools/verify_ckey_pure.py --purity`
     cKey（libckeygenerator）纯 Python 版 vs native 基准向量 + 现场对拍 + "不加载 unicorn/.so"
  2. `tools/qimei_pure_verify.py`
     QIMEI 响应解密 / 信封序列化 / AES 往返 vs native
  3. 本文件内置的 qimei 洁净度断言
     `qimei_pure` 在禁用 unicorn/capstone/elftools 且禁止打开 .so 的前提下，
     仍能独立完成：AES 往返 + 信封字段计算 + ky(RSA) 生成。

用法：
    python tools/verify_pure_algorithms.py            # 全部
    python tools/verify_pure_algorithms.py --fast     # 跳过现场对拍（离线/CI）
"""
from __future__ import annotations

import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

QIMEI_PURITY = r'''
import base64, hashlib, os, sys, json
BLOCK = ("unicorn", "capstone", "elftools")
class Blocker:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in BLOCK:
            raise ImportError("purity gate: %s banned" % name)
        return None
    def find_module(self, name, path=None):
        if name.split(".")[0] in BLOCK:
            raise ImportError("purity gate: %s banned" % name)
        return None
sys.meta_path.insert(0, Blocker())
_real = open
def guarded(file, *a, **kw):
    if isinstance(file, (str, bytes)) and str(file).lower().endswith(".so"):
        raise PermissionError("purity gate: no .so")
    return _real(file, *a, **kw)
import builtins; builtins.open = guarded
sys.path.insert(0, os.path.join(os.getcwd(), "replica"))
from server import qimei_pure as qp

# 1) AES 往返（key=iv=0）
pt = b"hello-qimei-" * 7
ct = qp.aes_cbc_encrypt(b"\x00"*16, b"\x00"*16, qp.pkcs5_pad(pt))
assert qp.pkcs5_unpad(qp.aes_cbc_decrypt(b"\x00"*16, b"\x00"*16, ct)) == pt, "aes roundtrip"

# 2) 信封字段（cpt/ext/nn/tm）
dev = {"guid": "a6a6dbd185d4342ba9387b414c91ce4b", "app_key": qp.DEFAULT_APP_KEY,
       "sdk_int": 33, "body": '{"1":"","2":"33"}'}
f = qp.envelope_fields(dev, now_ms=1795911495000)
assert f.get("nn") and f.get("cpt") in ("1", "2"), f

# 3) ky（RSA-2048 / PKCS#1 v1.5）可生成 + 自校验
ky = qp.rsa_encrypt_ky()
raw = base64.b64decode(ky + "=" * (-len(ky) % 4))
assert len(raw) == 256, len(raw)

# 4) pms 可生成
try:
    pms = qp.build_pms(b"\x08\x01")
    assert isinstance(pms, str) and pms
except Exception as e:
    raise AssertionError("build_pms failed: %r" % (e,))

mods = [m for m in sys.modules if m.split(".")[0] in BLOCK]
assert not mods, "banned modules loaded: %r" % mods
print("QIMEI PURITY OK  ky=256B pms=%d nn=%s cpt=%s" % (len(pms), f.get("nn"), f.get("cpt")))
'''


APP_PURITY = r'''
import os, sys
BLOCK = ("unicorn", "capstone", "elftools")
class Blocker:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in BLOCK:
            raise ImportError("purity gate: %s banned" % name)
        return None
    def find_module(self, name, path=None):
        if name.split(".")[0] in BLOCK:
            raise ImportError("purity gate: %s banned" % name)
        return None
sys.meta_path.insert(0, Blocker())
_real = open
def guarded(file, *a, **kw):
    if isinstance(file, (str, bytes)) and str(file).lower().endswith(".so"):
        raise PermissionError("purity gate: no .so (%s)" % file)
    return _real(file, *a, **kw)
import builtins; builtins.open = guarded
sys.path.insert(0, os.path.join(os.getcwd(), "replica"))
import server.main as m
from server import ckey, security
k = ckey.make_ckey_phone("a6a6dbd185d4342ba9387b414c91ce4b", "q4100dpkd26", "10303")
assert k and len(k) >= 100, k
assert security.verify_ckey(k), "replica 侧校验失败(2.0)"
# 4.2 腿（libqimei 算法 + vskey）也必须是纯 Python
k42 = ckey.make_ckey("a6a6dbd185d4342ba9387b414c91ce4b", "q4100dpkd26", "10303",
                     encrypt_ver="4.2", qimei="264273e38f11805bacca43e010001591ab1d")
assert k42.startswith("--01") and len(k42) > 500, (k42[:40], len(k42))
assert security.verify_ckey(k42), "replica 侧校验失败(4.2)"
mods = [n for n in sys.modules if n.split(".")[0] in BLOCK]
assert not mods, "banned modules loaded: %r" % mods
print("APP PURITY OK  routes=%d 2.0=%dB 4.2=%dB backend=%s" % (len(m.app.routes), len(k), len(k42), ckey.LAST_BACKEND))
'''


def run(tag: str, args: list[str], cwd: str | None = None) -> tuple[bool, str]:
    p = subprocess.run([sys.executable] + args, cwd=cwd or ROOT,
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace")
    out = (p.stdout or "") + (("\n" + p.stderr) if p.returncode else "")
    tail = "\n".join([l for l in out.strip().split("\n") if l.strip()][-4:])
    return p.returncode == 0, tail


def main() -> int:
    fast = "--fast" in sys.argv
    rows = []

    args = ["tools/verify_ckey_pure.py", "--purity"]
    if not fast:
        args += ["--oracle", "25"]
    rows.append(("cKey 纯 Python（libckeygenerator）", run("ckey", args)))

    rows.append(("QIMEI 解密/信封（native 对拍）", run("qimei", ["tools/qimei_pure_verify.py"])))

    p = subprocess.run([sys.executable, "-c", QIMEI_PURITY], cwd=ROOT,
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    rows.append(("QIMEI 洁净度断言（无 .so）", (p.returncode == 0,
                                            (p.stdout or p.stderr).strip()[-200:])))

    p2 = subprocess.run([sys.executable, "-c", APP_PURITY], cwd=ROOT,
                        capture_output=True, text=True, encoding="utf-8", errors="replace")
    tail2 = ((p2.stdout or "") + (p2.stderr or "")).strip()
    rows.append(("整机洁净启动（FastAPI 全路由 + cKey 生成/校验，禁用 unicorn/.so）",
                 (p2.returncode == 0, tail2[-220:])))

    print("=" * 78)
    bad = 0
    for name, (ok, tail) in rows:
        print(("PASS  " if ok else "FAIL  ") + name)
        for line in tail.split("\n"):
            if line.strip():
                print("        " + line.strip()[:160])
        bad += 0 if ok else 1
    print("=" * 78)
    print("结果:", "全部通过" if bad == 0 else "失败 %d 项" % bad)
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
