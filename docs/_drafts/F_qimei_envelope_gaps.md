# F · QIMEI 注册信封的三个缺口字段：`ky` / `pms` / `sn`

> 目标：把 `replica/server/qimei_pure.py` 里最后三个必须靠 `libqimei.so`（Unicorn）
> 才能产出的字段 `ky` / `pms` / `sn` 也做成**纯 Python**，彻底下线 native。
>
> 结论先行（每条都有 vaddr / 差分 / 服务端实测回显）：
>
> | 字段 | 算法是否还原 | 纯 Python 能否独立产出 | 服务端是否认 | 一句话 |
> |---|---|---|---|---|
> | `ky` | ✅ **完全还原** | ✅ 能（RSA-2048/PKCS#1 v1.5，明文 = 32×`0x00`） | 🟡 过了 `ky` 检查（没有 `-4`），但整信封卡在 `sn`（`-17`） | 模数 n 已在 native 运行时上下文里取证，`pow(m,e,n)==c` **逐位验证通过** |
> | `pms` | ✅ **完全还原**（含内层 AES 密钥） | ✅ 能，且**逐字节相同** | ✅ **实测 `code:0`**（`sn`/`ky` 用 native 值） | `AES128CBC(K1,I1)` over 743B protobuf，外面再套一层 `AES128CBC(0,0)` |
> | `sn` | 🟡 结构 + 白化 **完全还原**；核心 16B 未还原 | ❌ 不能（核心是 native 的 MD5，输入未定位） | 它是 `-17` 的唯一来源 | `4c438510 ‖ 2B ‖ 00000000 ‖ 白化(MD5) ‖ 8×00`，且**与 `ky` 绑定**（请求级签名） |
>
> 三个东西都不是"能生成但服务端不认"含糊过去：`pms` 有 `code:0` 回显；
> `ky` 有 `pow(m,e,n)==c` 的数学校验 + 错误码分级实测；`sn` 明确说明缺哪一步。

---

## 1. 交付物与用法

| 文件 | 变更 |
|---|---|
| `replica/server/qimei_pure.py` | **在原文件上追加**：`RSA_MODULUS`/`RSA_E`/`RSA_MODULUS_OK`、`rsa_pkcs1v15_block`、`rsa_encrypt_ky`、`ky_selfcheck`、`ky_verify_against_native`、`PMS_*` 常量、`build_pms_payload`、`build_pms`、`pms_selfcheck`、`pms_json_fingerprint`、`SN_*` 常量、`pack_sn`、`build_sn`、`selfcheck`；`build_register_body` 现在**没有 `parts` 也能自己算 `ky`** |
| `temp/reverse/scripts/tools/qimei_envelope_probe.py` | 新增（hook / dump / 验证，可复现） |
| `docs/_drafts/F_qimei_envelope_gaps.md` | 本文 |

原有 API 全部保持：`AES`/`aes_cbc_encrypt`/`aes_cbc_decrypt`/`pkcs5_pad`/`pkcs5_unpad`/
`decrypt_response`/`parse_qimei36`/`parse_qimei`/`envelope_fields`/`assemble_envelope`/
`build_register_body(dev, parts=…)` 签名未变，`QimeiPureGap` 仍在。

```powershell
$env:PYTHONIOENCODING="utf-8"
# 1) dump 现场（大数上下文 / pms 的三个 AES 现场 / sn 记录 / 内存落点）
python temp/reverse/scripts/tools\qimei_envelope_probe.py dump --out _probe --log-copies 200
# 2) 在 ctx 里搜 RSA 模数并用 pow(m,e,n)==c 验证
python temp/reverse/scripts/tools\qimei_envelope_probe.py findn --dir _probe
# 3) pms 结构与逐字节复算
python temp/reverse/scripts/tools\qimei_envelope_probe.py pms --dir _probe
# 4) sn 结构
python temp/reverse/scripts/tools\qimei_envelope_probe.py sn --dir _probe
# 5) 端到端 + 服务端实测矩阵（A~F）
python temp/reverse/scripts/tools\qimei_envelope_probe.py verify --dir _probe --post
```

```python
import sys; sys.path.insert(0, r"D:\NET\ai\media-service\replica")
from server import qimei_pure as QP
QP.selfcheck()                       # 布尔项全 True；另 3 项是实测数值
ky  = QP.rsa_encrypt_ky()            # 344 字符，每次不同（RSA 随机填充）
pms = QP.build_pms(proto_743B)       # 与 native 逐字节相同
sn  = QP.build_sn(digest16=…, field456=…)   # 不给 digest 就抛 QimeiPureGap
body, url = QP.build_register_body(dev, parts={"pms_proto": proto, "sn": sn})
```

---

## 2. `ky`：RSAES-PKCS#1 v1.5（RSA-2048，明文 = 32 个 `0x00`）—— 已完全还原

### 2.1 怎么把模数 n 挖出来的（这是原先唯一的缺口）

前一份报告（`D_qimei_pure.md` §5）已经确认 `ky` 是"一个 2048 位数的字节表示"，
并给出了大数上下文的关键偏移：`ctx+0x2158`（digits，`ldr w11,[x10,x9,lsl#2]` ⇒ **32 位 limb**）、
`ctx+0x318`（位长）、`ctx+0xc0`（limb 数）、`ctx+0x2960`（字节形式）。
缺的是"模数在哪儿"。

本次的做法：**在导出循环入口 `0xc7740` 抓 `x19`（= 大数上下文），整块 dump 0x8000 字节，
然后在整块里按 4 字节对齐扫 256 字节的候选模数，用 `(m, c)` 反证。**

* `m`（明文）就在同一个上下文里：`ctx+0x740` 起始 256 字节 =
  `00 02 ‖ 221 个非零随机 ‖ 00 ‖ 32×00` —— 标准 RSAES-PKCS1-v1_5 加密块；
* `c`（密文）就是信封里 `ky` 的 256 字节（base64 解码）；
* 候选过滤：`bit_length()==2048`、奇数、`c<n`、`m<n`，然后试 `e∈{65537,3,17,5}`；
* 命中条件 `pow(m, e, n) == c` —— 单个 2048 位等式，命中概率 2⁻²⁰⁴⁸，不可能是巧合。

实测输出（`findn`，两次独立进程结果完全一致）：

```
export 事件 1 个
  [0] tag=r0 ctx=0x701f7210 bitlen=0x800 nbytes=0x100 nlimb=0x40
      ctx 在 blob@0x2000；PKCS#1 候选块 ['0x2740']
      EB@ctx+0x740  m=267c6697351ff4aec29cdbaabf2fbe3467cc254f…
      ★ 命中 n: blob@0x241c (ctx+0x41c) view=be e=65537
```

得到的模数（2048 位，已写进 `qimei_pure.RSA_MODULUS`）：

```
a4b12972c88703f3c4e0c2a5ed64bbaf5d518a3872b661101fc8da6379ca86fa
bf282dbdc84a49540bbefdab11a7d9a9a3108089a4f12729d564cc396a6c1edb
87dfd046aefcc2c271f1bd8c5abc7e9d0b2705e62ad26ec216b6855aface15b5
f90d61f1fdd3f61bbe40c653471a909c86359a3a83635fc04402b684ccd2faea
01f823a8b29a56805c4e71087392370cece6b444efab49a6ad5ac801acab2954
45c53187c74be6b00fca865d9cb23956a20cdbd780b7cf79c25eaca08e15dba3c
11de2b20b4411ef32c91af2526d456607488bc7beb76dcba745c30c1e8b0a8c7
b0d62ca9918d0e4aff947bf87992c0d2c0364c3ac9352e2ed61ca0c6369ce53
```

### 2.2 结构对得上（为什么能确定 ctx+0x41c 就是"模数槽"）

`0xc7c24..0xc7c68` 是一个**通用的「大数装载器」**，它把两个 blob 各自右对齐写进
两个 0x200 字节的槽：

```
0xc7c24  lsl   w8, w24, #3
0xc7c28  mov   w23, #0x200
0xc7c2c  add   x25, x19, #0x318          ; x25 = ctx+0x318（位长字段）
0xc7c30  sub   x2, x23, x24              ; 0x200 - len1
0xc7c34  add   x0, x25, #4               ; dst = ctx+0x31c
0xc7c40  str   w8, [x19, #0x318]         ; bitlen = 8*len1
0xc7c44  bl    #0x1eb5f0                 ; memset(ctx+0x31c, 0, 0x200-len1)
0xc7c50  add   x26, x25, #0x204          ; x26 = ctx+0x51c
0xc7c5c  sub   x0, x26, x24              ; dst = ctx+0x51c - len1   ← 右对齐
0xc7c68  bl    #0x1eb060                 ; memcpy(dst, blob1, len1)
...
0xc7c6c  sub   x2, x23, x20
0xc7c8c  bl    #0x1eb5f0                 ; memset(ctx+0x51c, 0, 0x200-len2)
0xc7ca0  sub   x10, x25, x20
0xc7cb8  bl    #0x1eb060                 ; memcpy(ctx+0x71c - len2, blob2, len2)
```

⇒ **数 A = 模数 n**（len1 = 0x100 = 256 ⇒ 落在 `ctx+0x41c..0x51c`），
**数 B = 指数 e**（len2 = 3 ⇒ 落在 `ctx+0x719..0x71c`）。

dump 出来的内存逐字节印证：

```
ctx+0x410  00 00 00 00 00 00 00 00 00 00 00 00 a4 b1 29 72      ; ← n 起点 = ctx+0x41c
ctx+0x420  c8 87 03 f3 c4 e0 c2 a5 …
…
ctx+0x510  ac 93 52 e2 ed 61 ca 0c 63 69 ce 53 00 00 00 00      ; ← n 结束 = ctx+0x51c
ctx+0x710  00 00 00 00 00 00 00 00 00 01 00 01 00 00 00 00      ; ← e = 65537 @ctx+0x719
```

顺便把"公钥是怎么来的"也抓到了：native 运行时会把公钥拼成
**DER SubjectPublicKeyInfo**（`30 82 01 0a  02 82 01 01 00 <n>  02 03 01 00 01`），
在内存里能看到一次 271 字节的 `memmove`
（`dst=0x100016d40  head=3082010a0282010100a4b12972c88703…`），
即 `e=65537` 与 `n` 一起被 ASN.1 编码 —— 与上面的结论一致。

### 2.3 n 不在 `.so` 文件里（但它是常量）

在 `libqimei.so` 里搜 n 的各种形式，**全部未命中**：

| 变换 | 结果 |
|---|---|
| 原样 256B / 去掉首字节 / 任意 32B 片段（步长 8） | ✗ |
| 整串倒序、32 位 limb 反序、64 位 limb 反序、按位取反 | ✗ |
| 与单字节 0x00..0xff 异或后再搜 | ✗ |
| 十六进制文本 / base64 文本 | ✗ |
| `n[0:16]+00 01 00 01` | ✗ |

⇒ 和 `0x4c438510`、`ky` 的两个内层 AES 密钥一样，**都是运行时构造的**（`0x1e5xxx`
一带的字符串/常量解密），不是文件里的明文常量。
但**跨进程稳定**：两次独立进程 dump 出来的 n、甚至 `ky` 本身都一模一样
（模拟器的 `srand(1)` 是确定性的），说明它就是 SDK 内建的固定公钥。

### 2.4 纯 Python 实现

```python
def rsa_pkcs1v15_block(msg, k=256, rnd=None):
    ps = _rand_nonzero(k - 3 - len(msg), rnd)      # 221 个非零随机字节
    return b"\x00\x02" + ps + b"\x00" + msg

def rsa_encrypt_ky(msg=KY_PLAINTEXT):              # KY_PLAINTEXT = 32 个 0x00
    eb = rsa_pkcs1v15_block(msg, 256)
    return b64(pow(int.from_bytes(eb, "big"), 65537, RSA_MODULUS).to_bytes(256, "big"))
```

自检（`QP.selfcheck()` + `findn`）：

```
rsa_modulus_bits          2048
ky_len_b64                344          # 256B -> 344 字符（含 "=="）
ky_c_lt_n                 True
native ky 与 native m 的 pow(m,e,n)==c : True      ← 用 native 抓到的 (m, ky) 直接验
```

**"每次不同"是正常的**：native 自己的 `ky` 也是每次不同（PS 随机）。在我们的模拟器里
因为 PRNG 被 `srand(1)` 固定，native 的 `ky` 反而每次都一样 —— 那是模拟器的产物，
不是协议要求。

### 2.5 服务端是否认它（实测）

错误码分级是用"只坏一个字段"实测出来的（同一个信封，其余字段保持 native 原值）：

| 变体 | 回显 | 含义 |
|---|---|---|
| native 原样 | `{"code":0,"data":"…"}` | 基线 |
| 纯 Python 序列化重拼（`ky/pms/sn` 全用 native 值） | `{"code":0,…}` | 与原生**整串相同**（`b.decode()==env` → True） |
| **纯 Python `ky`** | `{"code":-17,"data":""}` | ❗不是 `-4` |
| native `ky` 坏 1 字节 | `{"code":-4,"data":""}` | **`-4` = ky 解密/格式失败** |
| native `pms` 坏 1 字节 | `{"code":-11,"data":""}` | `-11` = pms 解密失败 |
| native `sn` 坏 1 字节 | `{"code":-17,"data":""}` | **`-17` = sn 校验失败** |

也就是说：纯 Python 的 `ky` **没有被判 `-4`**（服务端把它解出来了、格式也认），
整信封卡在 `sn`——因为 `sn` 是覆盖整个请求的签名/校验值。

并且这一点用 **native 自己**也复现了（排除"我们的 ky 有问题"）：

```
同一进程连跑两次 U.r（RNG 前进）→ call1 与 call2 的 ky 不同（native 产出，都是合法 RSA）
  call1 全部字段        → {"code":0,…}
  call2 全部字段        → {"code":0,…}
  ky2 + pms1/sn1        → {"code":-17,"data":""}      ← 换成一个"完全合法"的 native ky 也一样
  ky1 + pms2/sn2        → {"code":-17,"data":""}
```

⇒ **`sn` 与 `ky` 绑定**（请求级签名）。所以"纯 Python `ky` 单独替换"必然 `-17`，
这不是 `ky` 的问题，而是 `sn` 还没还原。这一点在 §4 里是同一枚硬币的另一面。

---

## 3. `pms`：两层 AES-128-CBC + 743B protobuf —— 已完全还原（服务端认）

### 3.1 结论形状

```
proto (743B protobuf)                                   ← 明文
  + 0x0a × 9                                            ← 填充字节是固定的 0x0a（不是 PKCS#5 的计数）
  = 752B
  -- AES-128-CBC(key=K1, iv=I1) --> payload 752B
"03 00 00 00 01" ‖ payload  = 757B
  + PKCS#5 0x0b × 11                                    ← 这一层是真的 PKCS#5（0x0b == 11 == 填充长度）
  = 768B
  -- AES-128-CBC(key=IV=0x00×16) --> pms 768B
```

```
K1 = ff802003f67f55be8b535a97b01b459d
I1 = b8221969c27a8019d533b139ade71bcc
```

证据：`pms` 解密后的明文头 `0300000001`（恒） + 752 字节 = 47 个块；
内层用 `K1/I1` 复算，与 native 的 payload **逐字节相同**；外层用 key=IV=0 复算，
与信封里的 `pms` **逐字节相同**。

`temp/reverse/scripts/tools\qimei_envelope_probe.py pms --dir _probe` 的实际输出：

```
pms: 768 字节 -> AES128-CBC(key=IV=0) -> 明文 757 字节
  明文头 5B 0300000001 ；payload 752 字节（16 的倍数: True）
  内层 protobuf 长度 743（来自 memmove dst=0x100012fc0 src=0x100012cd0 n=743 lr=0x1abaf0）
  0x0a 填充 9 字节 -> 752
  AES128-CBC(key=ff802003f67f55be8b535a97b01b459d, iv=b8221969c27a8019d533b139ade71bcc) == payload ? True
  再 AES128-CBC(key=IV=0) == pms ? True
```

### 3.2 `K1/I1` 是怎么拿到的（这是原先的第二个缺口）

前一份报告只把 `pms` 定形到"757 字节环境指纹块"，不知道里面是什么。
本次在 `0xdfa08` 上装代码钩子，发现那里是**内联的 AES 轮**：

```
0xdfa00  ldr  x11, [sp, #0x148]      ; x11 = 上一块密文 / IV
0xdfa08  ldrb w13, [x11, x12]        ; ← 16 字节 eor 的内层循环体（x12 = 0..15）
0xdfa0c  ldrb w14, [x10, x12]
0xdfa10  eor  w13, w14, w13
0xdfa14  strb w13, [x10, x12]        ; x10 = 明文块（就地变密文）
0xdfa1c  cmp  x12, #0x10
0xdfa20  b.ne #0xdfa08
0xdfa28  ldr  s0, [x21, x11]         ; x21 = 轮密钥表
0xdfa2c  ldr  s1, [x10, x11]
0xdfa38  eor  v0.8b, v1.8b, v0.8b    ; AddRoundKey(0)
0xdfa64  ldrb w16, [x14, x15]
0xdfa68  ldrb w16, [x27, x16]        ; x27 = S 盒
0xdfa6c  strb w16, [x14, x15]        ; SubBytes（按列，步长 4）
```

钩子按"一个 pass 的第一块第一字节"过滤（`x12==0 且 x11 != x10-16`），
一次 `U.r` 里抓到 **3 个不同的 AES pass**：

| pass | 明文缓冲 | 32 字节变 | AES key | IV |
|---|---|---|---|---|
| 1 | `0x100010dd0` | 144B = JSON(135B)+9×`0x09` | `65626165636665346665343863393235` = **ASCII `"ebaecfe4fe48c925"`** | `"bbf35926e3321062"` |
| 2 | `0x100012fc0` | 752B = protobuf(743B)+9×`0x0a` | `ff802003f67f55be8b535a97b01b459d` | `b8221969c27a8019d533b139ade71bcc` |
| 3 | `0x100019700` | 768B = `0300000001`‖payload+11×`0x0b` | **全 0** | **全 0** |

`x21` 指的就是轮密钥表，其前 16 字节 == 密钥、其后 176 字节 == 标准 AES-128 密钥扩展
（本实现 `AES(key)._w` 拼起来与之**逐字节相同**，已断言）；`x27` 前 16 字节 =
`637c777bf26b6fc53001672bfed7ab76` = 标准 AES S 盒。⇒ 这就是标准 AES-128-CBC。

顺便确认了 `K1/I1` 是**常量**（不是随机会话密钥）：

| 变体 | K1/I1 是否变化 | pms 是否变化 |
|---|---|---|
| 同参数再跑一次（新进程） | 不变 | 不变（连 `ky` 都不变） |
| `tm` −3600s | 不变 | 变（protobuf 里 f1.f2 的时间串变了） |
| 换 `UserInfo[9]`（机型） | 不变 | 变（protobuf 里 f1.f8 变了） |

### 3.3 protobuf 明文长什么样（743 字节）

```
f1 msg(97) {                          ← 设备/环境
  f1 varint=1
  f2 len=29 '17959114950000000000000000000'   ← tm(秒) + 19 个 '0'，定长 29
  f3 varint=0
  f4 len=16 '00000VAFHI3U915P'                ← appKey
  f5 len=9  '8.1.3.171'
  f6 len=9  '8.1.3.171'
  f7 len=2  '13'                              ← os 版本
  f8 len=5  'Pixel'                           ← 机型
  f9/f10/f11 len=0 ''
  f12 len=1 '1'
  f13 varint=0
}
f2 msg(640) {                         ← 请求体 + 两段"指纹"
  f1 len=0 ''                                 ← body JSON 的 "1"
  f2 len=2 '33'                               ← body JSON 的 "2"
  f3 len=0 ''
  f5 len=366 'k1:;k2:;…;k75:;k10:1'           ← native 回调注册表的自检串（哈希表序）
  f17 len=64 '68df9fed87f25f87390c68c6255939160c5e2587875e4576bb894adfed5f0c89'
  f18 len=192 'aU1ZTp7PeSIASoKM6a7YQxlSVXXbpFd06…'  ← base64(pass1 输出的 144 字节)
}
```

* `f18` 已验：`base64decode(f18) == AES128CBC("ebaecfe4fe48c925","bbf35926e3321062")(JSON + 9×0x09)`，
  与 pass 1 的现场输出**逐字节相同**；纯 Python 侧对应 `qimei_pure.pms_json_fingerprint()`。
* pass 1 的 JSON（135 字节，键序是 native 自己的哈希表序，不是字典序）：

  ```
  {"0":1795911495,"10":0,"11":1,"12":0,"13":"","16":1,"17":0,"2":[],
   "21":2,"22":"arm64-v8a","23":[],"25":0,"26":"","27":0,"28":0,"4.1":5}
  ```
* `f17` 那 64 位 hex **不是** `sha256(JSON)` / `sha256(pass1 输出)` / `sha256(f18 文本)`，
  输入未定位（不影响 `pms` 复现：给什么明文就加什么密）。
* **`pms` 与 `body` 有关**（`f2.f1/f2/f5` 来自 body）—— 这一点修正了上一份报告
  `D_qimei_pure.md` §6.2 的说法（"改 body 后 pms 一个字节都不变"）。本次差分：
  `body` 从 `{"1":"","2":"33"}` 改成 19 键 JSON，`pms` 会变。

### 3.4 纯 Python 实现与"还缺的一小块"

```python
def build_pms_payload(proto):
    pad = 16 - len(proto) % 16
    return aes_cbc_encrypt(PMS_INNER_KEY, PMS_INNER_IV, proto + b"\x0a" * pad)

def build_pms(proto):
    return b64(aes_cbc_encrypt(ZERO16, ZERO16,
                               pkcs5_pad(PMS_HEADER + build_pms_payload(proto))))
```

**加密这一半是 100% 纯 Python 且逐字节相同。**
仍然需要调用方提供那 743 字节 `protobuf` 明文，原因老实说：
`f2.f5`（`k1:;…`，366 字节，内容来自宿主 App 的 JNI 回调注册表）、`f17`（未定位的
64 位 hex）、以及 `f1` 里若干来自 native 内部 props 的字段（`"22":"arm64-v8a"` 等），
它们的拼装属于 native 的"设备信息采集"逻辑，本次没有逐字段重实现。
在纯 Python 侧用 `parts={"pms_proto": …}` 传入即可。

### 3.5 服务端是否认它（实测 ✅）

```
A native 原样          HTTP 200  {"code":0,"data":"uLt1Xjq2ohKh8B/…"}
B 纯 Python pms        HTTP 200  {"code":0,"data":"pRACuYLs4rOi0aRekzJN70…"}   ← 服务端认
C 纯 Python ky         HTTP 200  {"code":-17,"data":""}                       ← 卡在 sn
D 破坏 sn 1 字节        HTTP 200  {"code":-17,"data":""}
E 破坏 ky 1 字节        HTTP 200  {"code":-4,"data":""}
F 破坏 pms 1 字节       HTTP 200  {"code":-11,"data":""}
```

`B` 与 `A` 只差 `pms` 的来源（纯 Python 复算 vs native 原值），且两者**字节相同**，
服务端照常 `code:0` 并下发 `data`（能用零 key 解出 36 位 qimei）。

---

## 4. `sn`：34 字节记录 —— 结构已还原，核心 16 字节未还原

### 4.1 布局（逐条对应到指令）

内存落点 `0x10001bf10`；`memmove(dst=0x10001bf10, src=0x10001bef0, 26)` +
`memcpy(dst=0x10001bf2a, src=<8 个 0>, 8)` ⇒ 26 + 8 = 34。

```
[0 :4 ] 4c 43 85 10              常量（0xc4cd8: mov w8,#0x434c; movk w8,#0x1085,lsl#16; str w8,[x23]）
[4 :6 ] byteswap16(u32 @ctx+0x80)   （0xc4ce4: rev16 w9,w9；0xc4cf8: strh w9,[x23,#4]）
[6 :10] rev(u32 @ctx+0xa8)          （0xc4cec: rev w8,w8；0xc4d00: stur w8,[x23,#6]）
                                   —— 观测恒为 00 00 00 00
[10:26] 白化后的 MD5 摘要（16B）      （0xc4cfc: stur q0,[x23,#0xa]）
[26:34] 00 × 8
```

白化（`0xc4c88..0xc4cd4`）：

```
for i in 0..15:  t[i]   = src16[i] ^ K8[i & 7]        ; K8  = ctx+0x2e8 (8 字节)
q0 = t ^ K16                                          ; K16 = ctx+0xb0  (16 字节)
sn[10:26] = q0
```

```
K8  = 285c472b3b2c4c4b
K16 = 11006d6b000000003636531578563412
```

**白化是可逆的**（已断言 `sn_dewhite_reversible == True`），所以能把任意一个 native
`sn` 反推回它真正的 16 字节摘要：

```
sn[10:26] = 588d6e6c29cff23ae81f1bd48751bb08
摘要      = 61d1442c12e3be71f6750feac42bc351      （= sn[10:26] ^ (K8*2) ^ K16）
```

`sn[4:6]` 也不是随机的：它等于 `ctx+0x80` 那个 4 字节字段做 `rev16` 后的低 16 位，
而 `ctx+0x80` 紧跟着 MD5 的 IV（`89abcdef fedcba98 76543210`）⇒ 它和 MD5 计算是同一套状态。

### 4.2 那 16 字节是 **MD5**（轮常量是铁证）

`0xc4860..0xc4be0` 这一段里能直接读出 MD5 的全部 64 个轮常量（`movz`+`movk` 拼出来的）：

```
0xffeff47d 0x85845dd1 0x6fa87e4f 0xfe2ce6e0 0xa3014314 0x4e0811a1
0xf7537e82 0xbd3af235 0x2ad7d2bb   ← MD5 T[55..63]
还有 0x289b7ec6 0xeaa127fa 0xd4ef3085 0x04881d05 0xd9d4d039 0xe6db99e5
     0x1fa27cf8 0xc4ac5665 0xf4292244 0x432aff97 0xab9423a7 0xfc93a039
     0x655b59c3 0x8f0ccc92 …
```

配合 `orn/eor`（MD5 的 `F/G/H/I` 选择函数）+ `ror #0x16/#0x11/#0xb/#0x1a`
（= 左旋 10/15/21/6，正是 MD5 第 4 轮的 s 序列），以及 `ctx+0x84..0x93` 里
MD5 的标准 IV（`89abcdef fedcba98 76543210`），可以确定：**这是个标准 MD5**，
摘要经 `str w11,[x19,#0x3170]`（pc=`0xc4b98`）落到 `ctx+0x3170`，再被搬进 `sn`。

### 4.3 差分表（谁影响 `sn`）

| 变体（其余不变） | `sn[0:4]` | `sn[4:6]` | `sn[10:26]` |
|---|---|---|---|
| 基线 `body={"1":"","2":"33"}`, tm=1795911495 | `4c438510` | `3b5c` | `588d6e6c29cff23ae81f1bd48751bb08` |
| `body={"1":"","2":"34"}` | 不变 | `f1cc` | 16 字节全变 |
| `body={"1":"a","2":"33"}` | 不变 | `1c89` | 全变 |
| `body={}` | 不变 | `29bb` | 全变 |
| `body` 换成 19 键长 JSON | 不变 | 变 | 全变 |
| `tm` −3600s | 不变 | `80e0` | 全变 |
| `UserInfo[9]`（机型）改 | 不变 | `27a1` | 全变 |
| 全部 `UserInfo[1..14]` 改成标记值 | 不变 | `eb49` | 全变 |
| 同参数、新进程 | 不变 | 不变 | 不变（确定性） |

⇒ `sn` = `f(body, tm, 设备信息)`，与 `pms` 的输入集合一致；
`sn[0:4]` 是硬编码常量，`sn[6:10]` 与 `sn[26:34]` 恒为 0。

### 4.4 还缺什么（明确写出，不用假摘要糊）

**缺的是 MD5 的输入**。已经试过并**排除**的候选（都是"逐字节算出来再比对"）：

| 候选输入 | 结果 |
|---|---|
| `body` JSON 文本、`body+appKey`、`appKey+body`、`body+tm` 等 5 种拼接 | ✗ |
| body protobuf（380B / 640B 两个版本） | ✗ |
| pms protobuf（743B / 742B）、pass2 payload（752B）、757B 明文、`pms`（768B） | ✗ |
| 抓到的**全部 67 个**唯一缓冲（ky/pms/JSON/k1 串/base64/PEM/DER/目录列举…）的前缀、后缀 | ✗ |
| 上述 67 个缓冲的**两两拼接**（约 4500 组） | ✗ |
| 在 `ctx` dump（40KB）里所有 4 字节对齐、长度 ∈ {16,32,…,768} 的窗口 | ✗ |
| 换成 `sha1/sha256/sha512/blake2` 等再试 | ✗ |

下一步（具体、可执行）：

1. 在 `0xc4aXX`（MD5 前的 **message block 装载点**）下代码钩子，把 16 个消息字
   `X[0..15]` 直接从寄存器/栈里 dump 出来 —— 这是最快的一条路：拿到 64 字节的输入块，
   两轮就能确认输入缓冲区；
2. 或者对 `ctx+0x3170`（摘要落点）装**写**钩子并回溯 `x28 = ctx+0x300`、
   `x23 = ctx+0x4980`、`x22 = ctx+0x61a0`（`0xc4980..0xc4a5c` 出现过这三个基址）
   这几个指针是谁填的；
3. 一旦拿到输入，`sn` 就变成 `pack_sn(md5(input), field456)` 一行，
   届时 `build_register_body()` 可以**完全不传 `parts`**。

### 4.5 服务端实测：`sn` 是**请求级签名**，且与 `ky` 绑定

```
A native 原样        → {"code":0,…}
D 坏 sn 1 字节        → {"code":-17,"data":""}      ← -17 = sn 校验失败
C 纯 Python ky       → {"code":-17,"data":""}      ← 只是换了 ky，也报 -17
同一进程两次调用（ky 不同、都是合法 native RSA）：
  ky2 + pms1/sn1     → {"code":-17,"data":""}      ← 换成 native 的 ky 也一样
  call2 全部字段      → {"code":0,…}
```

⇒ `sn` 至少覆盖 `ky`（很可能还覆盖 `pms`/`tm`/`body`）。这也解释了
为什么 §2.5 里"纯 Python `ky`"会得到 `-17` 而不是 `-4`：
`ky` 那一关已经过了，卡在它后面的 `sn`。

**这三个字段的最后一道门就是 `sn`。** 只要 §4.4 打通，整条信封就能彻底脱离 native。

---

## 5. 复核清单（一条命令一条结论）

```
$ python temp/reverse/scripts/tools\qimei_envelope_probe.py dump --out _probe --log-copies 200
  子进程用时 2.4s rc=0

$ python temp/reverse/scripts/tools\qimei_envelope_probe.py findn --dir _probe
  export 事件 1 个
    [0] tag=r0 ctx=0x701f7210 bitlen=0x800 nbytes=0x100 nlimb=0x40
        ctx 在 blob@0x2000；PKCS#1 候选块 ['0x2740']
        EB@ctx+0x740  m=267c6697351ff4aec29cdbaabf2fbe3467cc254f…
        ★ 命中 n: blob@0x241c (ctx+0x41c) view=be e=65537

$ python temp/reverse/scripts/tools\qimei_envelope_probe.py pms --dir _probe
  AES128-CBC(key=ff802003…, iv=b8221969…) == payload ? True
  再 AES128-CBC(key=IV=0) == pms ? True

$ python temp/reverse/scripts/tools\qimei_envelope_probe.py verify --dir _probe --post
  [A] 自检：布尔项全 True，另 3 项给出实测数值（模数 2048 位 / ky 344 字符 / pms b64 长度）
  [B] protobuf 743 字节 -> pms 逐字节相同 ✓
  [C] ky 344 字符，长度正确=True，c<n=True
  [E] 服务端矩阵：A=0 / B(纯 pms)=0 / C(纯 ky)=-17 / D(坏 sn)=-17 / E(坏 ky)=-4 / F(坏 pms)=-11
```

`qimei_pure.selfcheck()`：

```
aes128_fips197           True
rsa_modulus_bits         2048
ky_len_b64               344
ky_c_lt_n                True
pms_len_b64              …            （自检用的迷你 protobuf）
pms_roundtrip            True
sn_pack_len34            True
sn_dewhite_reversible    True
```

---

## 6. 与上一份报告（`D_qimei_pure.md`）的差异

| 上一份的说法 | 本次修正 |
|---|---|
| §5.3 "RSA 模数 n/e 未确认；纯 Python 无法算出 ky" | **已拿到并验证**：n 在 `ctx+0x41c`、e=65537 在 `ctx+0x719`，`pow(m,e,n)==c` 通过 |
| §6.3 "pms 的 752 字节明文怎么构造 —— 未确认" | **已完全定形**：743B protobuf + `0x0a` 填充 + AES-128-CBC(K1,I1)，外面再套 key=IV=0 的 AES-CBC |
| §6.2 "改 body 后 pms 一个字节都不变" | **不成立**：`pms` 的 protobuf 里 `f2` 就是请求体（`f2.f1/f2/f5`），改 body 会变 |
| §7 "`sn` 已排除 md5/sha…；未确认是摘要还是又一层加密" | **是摘要，且是 MD5**（64 个轮常量 + IV + 移位序列）；缺的只是 MD5 的**输入**；另外 `sn` 与 `ky` 绑定（请求级签名） |
| §9 "三段都还原后 `build_register_body(dev)` 即可不需要 parts" | 现在 `ky` 已经不需要，`pms` 只需要一段 protobuf 明文，`sn` 仍需要注入 |

---

## 7. 复现所需的关键 vaddr（全部 base=0，vaddr == 文件偏移映射）

| vaddr | 作用 |
|---|---|
| `0xc7740` | 大数 → 大端字节串 的导出循环入口（`x19` = 大数上下文；`ctx+0x2158` digits / `ctx+0x2960` bytes） |
| `0xc7794` | 逆序逐字节写出（`ky` 256B 的最终落点） |
| `0xc7c24..0xc7c68` | **大数装载器**：把两个 blob 右对齐写进 `[ctx+0x31c,0x51c)`（n）与 `[ctx+0x51c,0x71c)`（e） |
| `0xdfa08` / `0xdfa14` / `0xdfa68` | AES 内联轮（16B eor / 就地写回 / S 盒 SubBytes）；`x21` 轮密钥、`x27` S 盒 |
| `0xc4b98` | MD5 摘要 `str w11,[x19,#0x3170]` |
| `0xc4cbc..0xc4d00` | `sn` 26B 记录的 4 条写出指令 |
| `0x10001bf10` / `0x10001bef0` | `sn` 34B / 26B 缓冲（模拟器内地址，确定性） |
| `0x100012cd0` → `0x100012fc0` | pms 的 protobuf 明文 → 内层密文（`memmove n=743`） |
| `0x100010dd0` | pass 1：JSON 指纹（135B + 9×`0x09`，输出 144B → protobuf `f2.f18`） |
| `0x100019700` | pass 3：`pms` 输出（768B） |

模拟器里 `ky@0x100018080`、`pms@0x100019700`、`sn@0x10001bf10` 都是**确定性地址**，
`--watch 0x10001bf10:0x60` 这类写法可以直接复现上面的写钩子实验。
