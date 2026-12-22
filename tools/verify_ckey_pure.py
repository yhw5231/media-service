"""独立验收：纯 Python cKey 实现 vs native(.so) 基准向量。

设计要点（这是"算法纯 Python 化"的验收闸门）：
  * 默认路径**离线**：只读 `tools/_ckey_vectors.json`（native 事先造好的 ground truth），
    不 import unicorn、不碰 .so；
  * `--oracle` 时才现场跑 native 做随机对拍（需要 unicorn）；
  * 任何一条不等 → 退出码 1。

用法：
    python tools/verify_ckey_pure.py                 # 离线跑基准向量
    python tools/verify_ckey_pure.py --oracle 60     # 现场随机对拍 60 组
    python tools/verify_ckey_pure.py --purity        # 额外断言：默认路径没加载 unicorn/.so
"""
from __future__ import annotations

import argparse
import json
import os
import random
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VECTORS = os.path.join(ROOT, 'tools', '_ckey_vectors.json')


def load_pure():
    sys.path.insert(0, os.path.join(ROOT, 'replica'))
    from server import ckey_pure  # noqa: WPS433

    return ckey_pure


def run_vectors(mod) -> tuple[int, int, list[str]]:
    data = json.load(open(VECTORS, encoding='utf-8'))
    ok = bad = 0
    problems = []
    for v in data.get('phone', []):
        a = v['args']
        want = v['out']
        try:
            got = mod.make_ckey_phone(a['guid'], a['vid'], a['platform'],
                                      ts=a['ts'], encrypt_ver=a['encrypt_ver'])
        except Exception as e:  # noqa: BLE001
            got = None
            err = repr(e)[:80]
        else:
            err = ''
        if (want or None) == (got or None):
            ok += 1
        else:
            bad += 1
            problems.append('%-40s want=%-12r got=%-12r %s'
                            % (a, (want or '')[:24], (got or '')[:24], err))
    return ok, bad, problems


def run_oracle(mod, n: int) -> tuple[int, int, list[str]]:
    sys.path.insert(0, os.path.join(ROOT, 'replica'))
    from server import ckey_native as nat

    rnd = random.Random(20261129)
    guids = ['a6a6dbd185d4342ba9387b414c91ce4b', '0123456789abcdef0123456789abcdef',
             'ffffffffffffffffffffffffffffffff', 'DEADBEEFDEADBEEFDEADBEEFDEADBEEF']
    vids = ['', 'q4100dpkd26', 'l337760t1ka', 'mzc00200x9k2q7f', 'a' * 40, '视频测试vid01', 'Zz9_-']
    plats = ['10201', '10303', '101001', '40201', '11', '2', '0', '']
    tss = [1795907286, 1, 4102444800, 1700000000]
    vers = ['2.0', '5.1', '4.2', '1.0']
    ok = bad = 0
    problems = []
    for _ in range(n):
        c = (rnd.choice(guids), rnd.choice(vids), rnd.choice(plats),
             rnd.choice(tss), rnd.choice(vers))
        try:
            want = nat.make_ckey_phone(c[0], c[1], c[2], ts=c[3], encrypt_ver=c[4])
        except Exception as e:  # noqa: BLE001
            problems.append('native 异常（跳过）: %r %s' % (c, e))
            continue
        try:
            got = mod.make_ckey_phone(c[0], c[1], c[2], ts=c[3], encrypt_ver=c[4])
        except Exception as e:  # noqa: BLE001
            got = None
            problems.append('pure 异常: %r %s' % (c, e))
        if (want or None) == (got or None):
            ok += 1
        else:
            bad += 1
            problems.append('MISMATCH %r\n  native=%r\n  pure  =%r' % (c, want, got))
    return ok, bad, problems


PURITY_SNIPPET = r'''
import sys, os
BLOCK = ("unicorn", "capstone", "elftools")
class Blocker:
    def find_module(self, name, path=None):
        if name.split(".")[0] in BLOCK:
            raise ImportError("purity gate: %s is banned" % name)
        return None
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in BLOCK:
            raise ImportError("purity gate: %s is banned" % name)
        return None
sys.meta_path.insert(0, Blocker())
_real_open = open
def guarded_open(file, *a, **kw):
    if isinstance(file, (str, bytes)) and str(file).lower().endswith(".so"):
        raise PermissionError("purity gate: 不许打开 .so (%s)" % file)
    return _real_open(file, *a, **kw)
import builtins
builtins.open = guarded_open
sys.path.insert(0, os.path.join(os.getcwd(), "replica"))
from server import ckey_pure
k = ckey_pure.make_ckey_phone("a6a6dbd185d4342ba9387b414c91ce4b", "q4100dpkd26", "10303",
                              ts=1795907286, encrypt_ver="2.0")
assert k and len(k) > 60, k
mods = [m for m in sys.modules if m.split(".")[0] in BLOCK]
assert not mods, "还加载了: %r" % mods
print("PURITY OK len=%d" % len(k))
'''


def run_purity() -> bool:
    p = subprocess.run([sys.executable, '-c', PURITY_SNIPPET], cwd=ROOT,
                       capture_output=True, text=True)
    sys.stdout.write(p.stdout)
    if p.returncode != 0:
        sys.stdout.write(p.stderr[-1500:])
    return p.returncode == 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--oracle', type=int, default=0, help='现场随机对拍组数（需要 unicorn）')
    ap.add_argument('--purity', action='store_true', help='额外跑纯 Python 洁净度断言')
    a = ap.parse_args()

    try:
        mod = load_pure()
    except Exception as e:  # noqa: BLE001
        print('无法导入 server.ckey_pure:', repr(e))
        return 2
    print('ckey_pure:', getattr(mod, '__file__', '?'))

    ok, bad, problems = run_vectors(mod)
    print('基准向量: ok=%d bad=%d' % (ok, bad))
    for p in problems[:10]:
        print('  ', p)

    total_bad = bad
    if a.oracle:
        ok2, bad2, probs2 = run_oracle(mod, a.oracle)
        print('现场对拍: ok=%d bad=%d' % (ok2, bad2))
        for p in probs2[:10]:
            print('  ', p)
        total_bad += bad2

    if a.purity:
        if not run_purity():
            print('洁净度断言失败')
            total_bad += 1

    print('结果:', '通过' if total_bad == 0 else '失败(%d)' % total_bad)
    return 0 if total_bad == 0 else 1


if __name__ == '__main__':
    sys.exit(main())
