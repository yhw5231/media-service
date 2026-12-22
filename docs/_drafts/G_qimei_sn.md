# G · `sn` 的 MD5 输入消息 —— 已定位，`sn` 可纯 Python 生成

> 目标：定位 `sn`（34 字节）里那 16 字节 **MD5 摘要的输入消息**，让 `sn` 也能纯 Python 生成。
>
> **结论：输入消息找到了。**
>
> ```
> message = 6db579083ffb211c7c8d917494fc4561 ‖ K8        # 24 字节，1 个 MD5 block
> digest  = MD5(message)                                  # 写进 ctx+0x3170
> sn      = 4c438510 ‖ V(2B,大端) ‖ 00000000 ‖ (digest ^ K8*2 ^ K16) ‖ 00×8
> K8      = 28 ‖ V[7:0] ‖ 47 2b ‖ V[15:8] ‖ 2c 4c 4b
> ```
>
> * 那 16 字节前缀是 `.so` 里的**混淆常量**（`0xc1188` 起 32 个 `strb` + 一个 XOR 循环解出
>   ASCII `"6DB579083FFB211C7C8D917494FC4561"` 再 hex-decode）；
> * `K8` 的 8 字节里 6 字节固定，只有 `V` 的 2 字节随请求变；
> * **4 组不同 body 的 native 实测，纯 Python 逐字节复现 `sn`（4/4）**；
> * **端到端：`ky`/`pms`/`sn` 全部由 `qimei_pure.py` 生成的信封，服务端 `{"code":0}`，
>   解出 36 位 qimei36**（见 §5）。
>
> 仍差一步的只有 **`V`（16 位）与 `K16`（16 字节）的取值来源**：它们是 native 用一整套
> "字符串拼接 + 异或" 的混淆代码从**这次请求**（`ky`/body/…) 派生的，尚未化简成公式。
> 因为 `sn` 与 `ky` 严格绑定（§6 实测），纯 Python 侧要么注入 `(V, K16)`，要么用
> `qimei_pure.frozen_parts()` 里那份自洽的"冻结会话"——后者已实测 `code:0`。

---

## 1. 交付物

| 文件 | 变更 |
|---|---|
| `temp/reverse/scripts/tools/qimei_sn_probe.py` | **新增**。native（Unicorn）子进程挂 5 个钩子抓 `V/K8/K16/MD5 输入/block`，父进程用纯 Python 复算并比对；含 `msg / diff / post / selftest` 四个子命令 |
| `replica/server/qimei_pure.py` | **在原文件上追加**：`sn_key8` / `sn_message` / `sn_digest` / `unpack_sn_obfuscated` / `SN_NATIVE_SAMPLES` / `FROZEN_SESSION` / `frozen_parts()`；`build_sn()` 新增 `sn_v=` / `key16=` 两条通路；`pack_sn()` 新增 `key8/key16/sn_v`；`build_register_body()` 支持 `parts["sn_v"]`+`parts["sn_k16"]`；`selfcheck()` 增加 4 项 |
| `docs/_drafts/G_qimei_sn.md` | 本文 |

原有 API 全部保留（`AES`/`aes_cbc_*`/`pkcs5_*`/`decrypt_response*`/`parse_qimei*`/
`envelope_fields`/`assemble_envelope`/`build_pms*`/`rsa_encrypt_ky`/`build_register_body(dev, parts=…)`
/`QimeiPureGap`），`build_sn(digest16=…, field456=…)` 的老用法照旧可用。

```powershell
$env:PYTHONIOENCODING="utf-8"
python temp/reverse/scripts/tools\qimei_sn_probe.py selftest    # 不需要 native：纯 Python 复算 4 组实测
python temp/reverse/scripts/tools\qimei_sn_probe.py msg         # 跑一次 native，抓 MD5 输入 + 复算 sn
python temp/reverse/scripts/tools\qimei_sn_probe.py diff        # 4 种 body 的差分
python temp/reverse/scripts/tools\qimei_sn_probe.py post --post # 端到端（4 次匿名 POST）
```

---

## 2. 怎么找到的（三步，都可复现）

### 2.1 第一步：找到真正的"摘要落点/消息缓冲"

上一份报告（F §4.4）把 `0xc4b98` 的 `str w11,[x19,#0x3170]` 认成"摘要写出"是对的，但
**消息缓冲的偏移被算错了**（写成了 `ctx+0x188`，实际是 `ctx+0x3188`）。修正后，`ctx` 里就是一个
紧凑的 MD5 context：

```
ctx+0x74   uint32  block 计数
ctx+0x78   uint32  位长度（bitlen）
ctx+0xa0   ptr     消息/block 缓冲 = ctx+0x3188
ctx+0x2e8  8B      白化密钥 K8
ctx+0x3170 16B     state（a,b,c,d）→ 摘要
ctx+0x3180 uint32  补齐后的总位长
ctx+0x3188 64B     **message block**（明文的 24 字节 + 0x80 填充 + 长度尾）
ctx+0xb0   16B     白化密钥 K16
```

证据：`0xc2a64 str x8,[x19,#0xa0]`（`x8 = ctx+0x3170+0x18 = ctx+0x3188`）；
`0xc418c ld4 {v0..v3},[x22]` 里 `x22 = [ctx+0xa0] = 0x701fa398 = ctx+0x3188`；
`0xc4184 bl memcpy` 把 `ctx+0x300`（bitlen 小端 8 字节）追加到 `x22+0x38`。

### 2.2 第二步：钩子直接读 64 字节 block

`temp/reverse/scripts/tools/qimei_sn_probe.py msg` 在 `0xc4094`（MD5 update 尾巴，`x1` = 消息长度）与
`0xc4b98`（摘要落盘）各挂一个 code 钩子，读 `ctx+0x3188` 的 64 字节：

```
body      {"1":"","2":"33"}
MD5 输入  24 字节: 6db579083ffb211c7c8d917494fc4561285c472b3b2c4c4b
          = PREFIX(6db579083ffb211c7c8d917494fc4561) ‖ K8(285c472b3b2c4c4b)
MD5 摘要  61d1442c12e3be71f6750feac42bc351
V         0x3b5c   K8 285c472b3b2c4c4b   K16 11006d6b000000003636531578563412
native sn 4c4385103b5c00000000588d6e6c29cff23ae81f1bd48751bb080000000000000000
纯 Python 4c4385103b5c00000000588d6e6c29cff23ae81f1bd48751bb080000000000000000  -> 逐字节相同 ✓
现场 block 前缀一致=True  0x80 填充=True  长度尾=192 bits (期望 192)
```

* 长度尾巴 `0xc0` = 192 bit = 24 字节 ⇒ **消息只有 24 字节**，单 block，不存在"多次 update 拼接"问题；
* `md5(6db5…4c4b) == 61d1442c12e3be71f6750feac42bc351`，与 native 写进 `ctx+0x3170`
  的四字（`61d1442c / 12e3be71 / f6750fea / c42bc351`，小端）**逐字节相同**。

### 2.3 第三步：那 16 字节前缀是**硬编码常量**（附带找出它的混淆方式）

`0xc1188..0xc1288` 用 34 条 `mov/strb` 往 `ctx+0x3170` 写一个"小字符串"结构：

```
[0]    = 1        （标志）
[1]    = 0x22     （长度 = 34）
[2:34] = 32 字节混淆数据（strb 逐字节写）
```

紧跟的 `0xc128c..0xc12e0` 循环把它**就地解混淆**：

```
for (i = 0; i < 0x20; i++)
    buf[i] = (i + 1) ^ buf[1] ^ buf[i] ^ 0x20;      // buf[1] = 0x22
```

32 个常量（反汇编里逐个 `mov` 出来的）：

```
35 44 43 33 30 3d 35 32 38 4e 4f 4c 3d 3d 3c 51 24 53 29 52 2e 25 22 2e 22 2c 5f 5d 2b 29 2b 13
```

解出来：

```
'6DB579083FFB211C7C8D917494FC4561'      （大写 hex 文本，32 字符）
→ hex-decode → 6db57908 3ffb211c 7c8d9174 94fc4561
```

`qimei_pure.unpack_sn_obfuscated(SN_MSG_OBF_BLOB)` 复现这一步，`selfcheck()` 里
`sn_obf_blob_decode == True`。

> 为什么还要绕一圈 hex 文本？因为 native 后面把这段文本 hex-decode 成 16 字节
> （`0xc12f0 bl 0x5041c` + `0xc130c bl 0x706f8`），拼上 `K8` 再喂 MD5。看到 16 字节
> `6db5…4561` 在 heap `0x10001bec0`、`K8` 紧跟其后在 `0x10001bed0` —— 24 字节的
> 消息缓冲就是这么来的（`memmove dst=0x10001be90 src=ctx+0x3172 n=32` 复制的是那段
> 大写 hex 文本，`memcpy dst=0x10001bed0 src=ctx+0x3171 n=8` 复制的是 K8）。

### 2.4 `K8` 的构成（6 字节固定 + V 的 2 字节）

`0xc105c..0xc1084`：

```
0xc105c  x9 = 0x4b4c2c00_2b470028      ; 立即数 → "28 ?? 47 2b ?? 2c 4c 4b"
0xc1074  str x9, [ctx+0x2e8]
0xc107c  strb w27, [ctx+0x2e9]         ; K8[1] = V 的低字节
0xc1084  strb w26, [ctx+0x2ec]         ; K8[4] = V 的高字节
```

`V` 就是 native 那个 16 位字段 `ctx+0x80`，它同时出现在 `sn[4:6]`：

```
0xc4ccc  ldr  w9, [x19, #0x80]         ; V
0xc4ce4  rev16 w9, w9
0xc4cf8  strh w9, [x23, #4]            ; sn[4:6] = V 的大端 2 字节
```

实测 4 组（`diff`）：

| body | V | K8 | sn[4:6] |
|---|---|---|---|
| `{"1":"","2":"33"}` | `0x3b5c` | `285c472b3b2c4c4b` | `3b5c` |
| `{"1":"","2":"34"}` | `0x9656` | `2856472b962c4c4b` | `9656` |
| `{"1":"a","2":"33"}` | `0x1d22` | `2822472b1d2c4c4b` | `1d22` |
| `{}` | `0x53e0` | `28e0472b532c4c4b` | `53e0` |

⇒ `K8 = 28 ‖ V[7:0] ‖ 47 2b ‖ V[15:8] ‖ 2c 4c 4b`，`sn[4:6] = V.to_bytes(2,"big")`。
**这解释了 F 报告里 "`sn[4:6]` 也跟着变" 的原因：`sn[4:6]` 与 `K8` 是同一个 `V` 的两处投影。**

### 2.5 4 组差分：纯 Python 复算 4/4

```
$ python temp/reverse/scripts/tools\qimei_sn_probe.py diff
body                   V      K8                 K16                                sn[4:6]
{"1":"","2":"33"}      0x3b5c 285c472b3b2c4c4b   11006d6b000000003636531578563412   3b5c
{"1":"","2":"34"}      0x9656 2856472b962c4c4b   eb6c978c000000005accb4b878563412   9656
{"1":"a","2":"33"}     0x1d22 2822472b1d2c4c4b   a02082080000000016d9303378563412   1d22
{}                     0x53e0 28e0472b532c4c4b   1a67ed2c0000000051b6147d78563412   53e0
  ... 每组都打印 "纯 Python == native sn -> 逐字节相同 ✓"
4/4 组逐字节复现
```

---

## 3. `sn` 的完整公式（已定稿）

```
V     = 16 位字段（ctx+0x80）                          ← 未化简，需注入
K8    = 28 ‖ V[7:0] ‖ 47 2b ‖ V[15:8] ‖ 2c 4c 4b       ← 由 V 决定
K16   = 16 字节（ctx+0xb0）                             ← 未化简，需注入
msg   = 6db579083ffb211c7c8d917494fc4561 ‖ K8          ← **24 字节 MD5 输入**
dig     = MD5(msg)
body16  = dig ^ (K8 ‖ K8) ^ K16                         ← 整数按字节异或
sn      = 4c438510 ‖ V(2B,大端) ‖ 00000000 ‖ body16 ‖ 0000000000000000
```

### 纯 Python 实现（`replica/server/qimei_pure.py`）

```python
SN_MSG_PREFIX = bytes.fromhex("6db579083ffb211c7c8d917494fc4561")
SN_KEY8_SKELETON = bytes.fromhex("2800472b002c4c4b")

def sn_key8(v):                      # 28 V0 47 2b V1 2c 4c 4b
    k = bytearray(SN_KEY8_SKELETON); k[1] = v & 0xFF; k[4] = (v >> 8) & 0xFF
    return bytes(k)

def sn_message(v):                   # 24 字节 = 前缀 ‖ K8
    return SN_MSG_PREFIX + sn_key8(v)

def sn_digest(v):                    # MD5(sn_message(v))
    return hashlib.md5(sn_message(v)).digest()

def build_sn(sn_v=V, key16=K16):     # 只给 V 与 K16 即可产出整条 sn
    ...
```

```python
import sys; sys.path.insert(0, r"D:\NET\ai\media-service\replica")
from server import qimei_pure as QP
QP.build_sn(sn_v=0x3B5C, key16=bytes.fromhex("11006d6b000000003636531578563412"))
# '4c4385103b5c00000000588d6e6c29cff23ae81f1bd48751bb080000000000000000'  == native
```

`QP.selfcheck()`（全部布尔项都是 True，除 3 个数值项）：

```
aes128_fips197             True
rsa_modulus_bits           2048
ky_len_b64                 344
ky_c_lt_n                  True
pms_len_b64                44
pms_roundtrip              True
sn_pack_len34              True
sn_dewhite_reversible      True
sn_native_samples_match    4/4          ← 4 组 native 实测逐字节复算
sn_msg_len24               True
sn_prefix_hex_decode       True
sn_obf_blob_decode         True         ← .so 里那 32 字节混淆常量能解出前缀
```

> ⚠️ **顺手修掉了上一版的一个字节序 bug**：`pack_sn` 原来用
> `SN_MAGIC.to_bytes(4,"little")`，产出 `1085434c…`，而 native 落盘是 `4c438510…`
> （`mov w8,#0x434c; movk w8,#0x1085,lsl#16` → `w8=0x1085434c`，`str w8` 小端写）。
> 旧自检只跟自己比所以一直"True"。现在用 `SN_MAGIC_BYTES = 4c438510`。

---

## 4. `sn` 输入消息里**有没有** `ky` / `pms` / `tm`？

**没有。** 消息只有 24 字节，构成是"常量 16B + K8 8B"，`ky`（256B）、`pms`（768B）、
`tm`、`nn`、`cpt`、`ext`、body 都**不在** MD5 输入里。

那 `sn` 为什么和 `ky` 绑定（F §4.5 的 `-17`）？因为绑定发生在 **`K8`/`K16`/`V` 里**：

* `K8` 的 2 个字节来自 `V`，`K16` 由 native 混淆代码派生（§6）；
* 实测：**同 body、同 tm、只有 `ky` 不同**的两次调用，`V`/`K16` 都不一样：

  ```
  call0  ky[:16]=9630404f82926fa4…  V=0xeef4  K16=cd8ce4b9…babf81c078563412
  call1  ky[:16]=31175e7aedc81867…  V=0xabb3  K16=cb5b817f…6dda478578563412
  ```

* 端到端也印证了：只换 `ky`（换成纯 Python 现造的合法 RSA 密文），`sn` 不变 ⇒ `-17`（§5 D）。

⇒ **`sn` 的"签名"性来自 `V`/`K16`，而不是 MD5 输入里的 `ky` 字节。**

---

## 5. 端到端验收（原始回显）

`python temp/reverse/scripts/tools\qimei_sn_probe.py post --post`（4 次匿名请求，无登录）：

```
[0] native 现场：V=0x3b5c  K16=11006d6b000000003636531578563412  tm=1795911495000
    MD5 输入 = 6db579083ffb211c7c8d917494fc4561285c472b3b2c4c4b
    纯 Python sn == native sn ? True
    pms 明文 protobuf: 743 字节；纯 Python pms == native pms ? True

[P] 服务端实测 https://snowflake.qq.com/ola/v2
  A native ky+pms+sn         HTTP 200  code=0  data_len=108  qimei36=ff91b1c453277d55f211d9ce10001c51ab1d
  B 纯 Python sn             HTTP 200  code=0  data_len=108  qimei36=40d7742490e326dde3ad83c3100013b1ab1d
  C 纯 Python sn+pms         HTTP 200  code=0  data_len=108  qimei36=8f941df78576f4f9305d4bc410001d31ab1d
  D 全纯 Python (ky/sn/pms)  HTTP 200  {"code":-17,"data":""}   data_len=0
```

原样回显（节选，全部字段见 `_probe_sn/post.json`）：

```
A  {"code":0,"data":"uInsDvwkvHd4dkF4OpdwippghW02EWWc3+2zysnj0bp+FhTSsyZTlc89doIjK7mRGcLYfqdeM3MhAQbg1bWzxIhjvAkrN1mqCxcO4b
B  {"code":0,"data":"QZzaJAHiaT7KR+zG3tHYWAwlc3vEJQs3WR+VNgfC5WbOMmkQf1chqgUBqYZd6Oj7a4CJhfaobybpU82FfSvgDXGHwEkhF8SAxDOa3I
C  {"code":0,"data":"JCItV+1lZY+gs8+Slyxmx6Q6MzCtHT0iqIMY6VTG/ZysuGZKVpCbg1TLRPLFUJzupCj2g2xoGBQM4ILzdEwII5or9NznT2I4pd9mJw
D  {"code":-17,"data":""}
```

* **B 是本报告最重要的一条**：信封里 `ky`/`pms` 是 native 原值，`sn` 是**纯 Python 现算的**
  （只喂了 `V` 与 `K16`），服务端 `code:0` 并下发 108 字节 `data` —— **`sn` 算法完全复刻**。
* C 进一步：`sn` + `pms` 都纯 Python ⇒ 仍然 `code:0`。
* D 挂了，原因不是 `sn` 算法错，而是 `ky` 换了（见 §6）：`V`/`K16` 对不上这次 `ky`。

### 5.1 完全脱离 .so 的信封（`frozen_parts()`）

既然 `V`/`K16` 与那一次 `ky` 是配套的，把这**一组常量**固定下来，就能在不碰 native 的前提下
产出一个服务端照收的信封（`qimei_pure.FROZEN_SESSION` = `ky` + 743B `pms` 明文 + `V` + `K16` + `tm`）：

```python
body, url = QP.build_register_body({"app_key": QP.DEFAULT_APP_KEY},
                                   parts=QP.frozen_parts())
```

```
body len 1576
pms 由 743B proto 现算 -> 与 native 逐字节相同
sn  4c4385103b5c00000000588d6e6c29cff23ae81f1bd48751bb080000000000000000
HTTP 200 {"code":0,"data":"4n4QQTYF7/pyf6vBQRfvXWSC2Dllb7QKVdptst5wbT4msyoY+0dSwIc3FprstICUmPIw7q0Er5GGAGWgssLLkZNNMzUYfQV0na9PKnpMCEE="}
qimei36 = 6ea72173fbd9050d319970b0100010f1ab1d
data_len = 108
```

**这一次请求里 `ky`、`pms`、`sn` 三个字段全部由 `qimei_pure.py` 生成，没有任何 native 调用**
（`frozen_parts()` 只读 `qimei_pure` 里的常量），服务端 `{"code":0}` 并下发 36 位 qimei36。
按"能生成 + 服务端认"这条硬标准：**`sn` 这一扇门已经打开**。

累计匿名请求：5 次（A/B/C/D + frozen），未登录、未用任何账号。

---

## 6. 还没化简的那一块：`V` 与 `K16` 从哪来

现状：`V`（16 位）与 `K16`（16 字节）由 native 的一串混淆代码派生，**还没变成公式**。

已定位的线索（都可用钩子复现）：

| 观察点 | 事实 |
|---|---|
| `0xc2aa0 str w8,[x19,#0x80]` | `V` 由 `orr w8, w27, w26, lsl #8` 拼出（`w27/w26` 来自 `ctx+0x78` / `ctx+0xa0` 一带的中间量） |
| `0xc1084 strb w26,[x19,#0x2ec]` | `K8[4]`（= `V` 的高字节） |
| `0xc0c30 str q0,[x19,#0xb0]` | `K16[0:4]` 取自 `ctx+0x5990` 那个"小字符串"结构的 4 个字节，`K16[4] = [ctx+0xa8] 的高字节` |
| `0xc103c str q0,[x19,#0xb0]` | `K16[8:12]` 取自另一处字符串的 4 字节；`K16[12:16] = 78 56 34 12`（`0x12345678` 常量） |
| `0x1ac07c` / `0x1ac068` | 这些字节是用 libc++ `std::string::append` 一个字节一个字节拼出来的（`ctx+0x5990` / `ctx+0x59a0`） |
| 同 body 连续两次调用 | `V` 与 `K16` 随 `ky` 变（见 §4） |

结论：`V`/`K16` 是**"这次请求"的派生量**（至少随 `body`、`ky` 变），而且被刻意做成
"从字符串对象的头部字节里取几个字节 + 异或"这种反人类的形态。

因此纯 Python 侧现在有三种可用姿势：

| 姿势 | 需要什么 | 服务端 |
|---|---|---|
| `build_sn(sn_v=V, key16=K16)` | 一次 native 抓到的 `V`/`K16` | ✅ 实测 `code:0`（§5 B/C） |
| `build_sn(digest16=…, field456=…)` | 现成摘要（老接口） | ✅（F 报告已验证） |
| `parts=QP.frozen_parts()` | 什么都不用（常量写进代码） | ✅ 实测 `code:0`（§5.1） |

**代价 / 限制（必须说清）**：`frozen_parts()` 里的 `ky` 是固定的 256 字节 RSA 密文、`pms` 里的
`tm` 也是固定的 `1795911495000`。服务端不校验这两者的新鲜度（同一份信封连发 4 次都 `code:0`），
但如果业务上需要"每次一个新 `tm`"，就得重新拿到对应 `(V, K16)` ⇒ 还得进 native。

---

## 7. 下一步（要彻底"每次可变、纯 Python"需要补的东西）

1. **把 `V`/`K16` 化简成公式**（唯一缺口）。建议路径：
   * 在 `0xc0b90..0xc1084` 这段挂 `UC_HOOK_MEM_READ`，把 `ctx+0x5990` / `ctx+0x59a0` 两个
     std::string 的**内容**（而不是对象头）抓下来，看它们是不是 `hex(MD5(...))`、
     `hex(SHA1(...))` 或者别的中间摘要；
   * 拿 3~4 组 `(ky, body, tm) → V/K16` 做约束，先猜"`V`/`K16` 是某个 32 字节摘要的切片"，
     再验证；
   * 注意 `0xc0b90` 那一小段还会碰 `ctx+0xa8`、`ctx+0x2158`、`ctx+0x61a0` 这几个
     大数/摘要共用的 scratch，容易看串。
2. 若确认 `V`/`K16` 由 `ky` 派生：纯 Python 造 `ky` 时**自己决定 PS 填充**（不必随机），
   就能让 `(ky, V, K16)` 三者一起自洽 —— 那样连 `frozen_parts()` 都不需要了。
3. `pms` 的 743 字节明文仍建议保留"调用方给 protobuf"的通路（F §3.4 的老结论），
   也可以把 `frozen_parts()["pms_proto"]` 当成默认值来兜底。

---

## 8. 与 F 报告（`F_qimei_envelope_gaps.md`）的差异

| F 的说法 | 本次修正 |
|---|---|
| §4.4 "`sn` 的 MD5 输入未定位，已排除 body/protobuf/67 个缓冲/4.5k 组合…" | **已定位**：输入是 `常量16B ‖ K8`，24 字节；之前排除不掉是因为比较对象是**摘要**，而真正要找的是一个**硬编码常量**（它不在任何"抓到的缓冲"里，只在 `.so` 的立即数里） |
| §4.1 "`sn[4:6] = byteswap16(ctx+0x80)`，观测恒变" | 对；并补上：它同时决定 `K8[1]`/`K8[4]`（`sn[4:6]` 与 `K8` 是同一个 `V`） |
| §4.2 "摘要由 `str w11,[x19,#0x3170]@0xc4b98` 写出" | 对；但**消息缓冲是 `ctx+0x3188`（不是 `ctx+0x188`）**，`ctx+0x3170` 是 state 不是消息 |
| §4.4 "消息里可能含 ky（256B）与 pms" | **否**：消息只有 24 字节，不含 ky/pms/tm/body；与 ky 的绑定发生在 `V`/`K16` 里（§4、§6） |
| `pack_sn` 的 `sn[0:4]` | **旧实现字节序反了**（产出 `1085434c`），本次修正为 `4c438510` |
| §6.3 "`pms` 与 body 有关" | 不影响本报告；`V`/`K16` 也随 body 变（§2.4） |

---

## 9. 复核清单（一条命令一条结论）

```
$ python temp/reverse/scripts/tools\qimei_sn_probe.py selftest
  [1] 解混淆 '6DB579083FFB211C7C8D917494FC4561' == '6DB579083FFB211C7C8D917494FC4561' ? True
  [2] MD5 输入 len=24  md5=61d1442c12e3be71f6750feac42bc351  == native ? True
  [3] V=0x3b5c/0x9656/0x1d22/0x53e0 -> 4 组 sn 全部 ✓
  [4] 自检表 12 项（布尔项全 True，sn_native_samples_match = 4/4）

$ python temp/reverse/scripts/tools\qimei_sn_probe.py msg
  子进程 1.0s；MD5 输入 24 字节；现场 block 前缀一致=True / 0x80 填充=True / 长度尾=192 bits
  纯 Python sn == native sn -> 逐字节相同 ✓

$ python temp/reverse/scripts/tools\qimei_sn_probe.py diff
  body×4 → V/K8/K16/sn[4:6] 表；4/4 组逐字节复现

$ python temp/reverse/scripts/tools\qimei_sn_probe.py post --post
  A/B/C = code:0（B=纯 Python sn，C=纯 Python sn+pms），D=-17（换了 ky）
```

关键 vaddr（`libqimei.so`，base=0，vaddr == 文件偏移）追加：

| vaddr | 作用 |
|---|---|
| `0xc1188..0xc1288` | 把 32 字节混淆常量 `strb` 进 `ctx+0x3172`（配 `[0]=1,[1]=0x22`） |
| `0xc128c..0xc12e0` | 解混淆循环 `out[i]=(i+1)^key^in[i]^0x20` |
| `0xc12f0` / `0xc130c` | hex→二进制（`ctx+0x3172` 的 32 字符 → 16 字节） |
| `0xc2a64` | `str x8,[x19,#0xa0]`，`ctx+0xa0 = ctx+0x3188`（消息缓冲指针） |
| `0xc418c` | `ld4 {v0..v3},[x22]`（`x22 = ctx+0x3188`，一个 MD5 block） |
| `0xc4094` | MD5 update 尾巴（`x1` = 消息长度 = 24） |
| `0xc105c..0xc1084` | `K8` 骨架立即数 `0x4b4c2c002b470028` + 两处 `strb`（`K8[1]`/`K8[4]` ← `V`） |
| `0xc2aa0` | `str w8,[x19,#0x80]`（`V` 落盘） |
| `0xc0c30` / `0xc103c` | `K16` 的两处 `str q0,[x19,#0xb0]` |
