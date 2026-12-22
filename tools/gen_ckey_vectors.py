"""用 native(.so via Unicorn) 生成 cKey 基准向量，供纯 Python 实现离线回归。

产物：tools/_ckey_vectors.json
    {"phone": [{"args": {...}, "out": "<ckey 字符串>"}...],
     "tv":    [...]}
生成后，纯 Python 实现应当逐条复现 out（不需要 unicorn）。
"""
import json
import os
import random
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'replica'))

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '_ckey_vectors.json')

GUIDS = [
    'a6a6dbd185d4342ba9387b414c91ce4b',
    '0123456789abcdef0123456789abcdef',
    'ffffffffffffffffffffffffffffffff',
    '00000000000000000000000000000000',
    'DEADBEEFDEADBEEFDEADBEEFDEADBEEF',
]
VIDS = [
    '', 'q4100dpkd26', 'l337760t1ka', 'mzc00200x9k2q7f', 'w00400y30sh',
    'a' * 40, '视频测试vid01', '0000000000', 'Zz9_-',
]
PLATFORMS = ['10201', '10303', '101001', '40201', '11', '2', '0', '']
TSS = [1795907286, 1, 4102444800, 1700000000, 946684800]  # 实测 native 对 ts<=0 直接返回空


def main():
    from server import ckey_native as cn

    rnd = random.Random(20261129)
    vectors = {'phone': [], 'tv': []}

    phone_ok = cn.available_phone()
    # 实测：arm32 引擎当前恒 UC_ERR_WRITE_UNMAPPED（TV 腿不可用），
    # 因此 TV 腿不在这里造向量，改用"真实服务端接受性"验证。
    tv_ok = False
    print('oracle: phone=%s (tv 跳过: arm32 引擎实测不可用)' % phone_ok)

    if phone_ok:
        cases = []
        for i in range(48):
            cases.append({
                'guid': rnd.choice(GUIDS),
                'vid': rnd.choice(VIDS),
                'platform': rnd.choice(PLATFORMS),
                'ts': rnd.choice(TSS),
                'encrypt_ver': rnd.choice(['2.0', '5.1', '4.2', '1.0']),
            })
        # 固定 3 条便于人眼比对
        cases.append({'guid': GUIDS[0], 'vid': 'q4100dpkd26', 'platform': '10303',
                      'ts': 1795907286, 'encrypt_ver': '2.0'})
        cases.append({'guid': GUIDS[0], 'vid': 'q4100dpkd26', 'platform': '10303',
                      'ts': 1795907286, 'encrypt_ver': '5.1'})
        cases.append({'guid': GUIDS[0], 'vid': '', 'platform': '10201',
                      'ts': 0, 'encrypt_ver': '2.0'})
        for c in cases:
            try:
                out = cn.make_ckey_phone(c['guid'], c['vid'], c['platform'],
                                         ts=c['ts'], encrypt_ver=c['encrypt_ver'])
            except Exception as e:  # noqa: BLE001
                out = None
                c['error'] = repr(e)[:120]
            vectors['phone'].append({'args': c, 'out': out})
        print('phone vectors:', len(vectors['phone']),
              'ok:', sum(1 for v in vectors['phone'] if v['out']))

    if tv_ok:
        for i in range(24):
            c = {
                'guid': rnd.choice(GUIDS),
                'vid': rnd.choice(VIDS),
                'platform': rnd.choice(PLATFORMS),
                'ts': rnd.choice(TSS),
                'encrypt_ver': rnd.choice(['4.2', '5.1']),
            }
            try:
                out = cn.make_ckey_tv(c['guid'], c['vid'], c['platform'],
                                      ts=c['ts'], encrypt_ver=c['encrypt_ver'])
            except Exception as e:  # noqa: BLE001
                out = None
                c['error'] = repr(e)[:120]
            vectors['tv'].append({'args': c, 'out': out})
        print('tv vectors:', len(vectors['tv']), 'ok:', sum(1 for v in vectors['tv'] if v['out']))

    json.dump(vectors, open(OUT, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print('written', OUT)
    for v in vectors['phone'][-3:]:
        print(' sample', v['args']['encrypt_ver'], len(v['out'] or ''), (v['out'] or '')[:40])


if __name__ == '__main__':
    main()
