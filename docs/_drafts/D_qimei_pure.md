# D · QIMEI 纯 Python 复刻：解密已 byte-exact，信封序列化 byte-exact / 密码学字段未还原

> 任务：把 `replica/server/qimei_reg.py` 里依赖 `libqimei.so`（Unicorn）的两件事
> —— ①native `U.r(Z=1)` 构造注册信封、②native `U.a(mode=2,…)` 解密响应 ——
> 用**纯 Python**（只用标准库）重实现，并与 native 逐字节对齐。
>
> 结论先行：
>
> | 环节 | 状态 | 验证 | 一句话 |
> |---|---|---|---|
> | 响应解密 `U.a(mode=2)` | ✅ 等价 | **55/55 组**（3 个真实服务端样本 + 52 组合成密文），逐字节 + qimei36 全一致 | AES-128-CBC / key = IV = 16 个 0 / PKCS#5 / 标准字母表 base64（NO_WRAP） |
> | 信封的**文本序列化**（键顺序、`\/` 转义、无空格） | ✅ 等价 | **52/52 组** byte-exact（含 cpt=1/2 两种键集合） | 手写 JSON：`{"cpt","ext","ky","nn","pms","sn","tm"}`，`/` 写成 `\/` |
> | 信封中 `cpt` / `ext` / `nn` / `tm` | ✅ 等价 | 同上 52 组，纯 Python **独立算出**后比对 | `cpt=f(cmd)`、`ext={"app_key":…}`、`nn=16×'0'`、`tm=unix 毫秒` |
> | 信封中 `ky` / `pms` / `sn` 的**生成** | ❌ 未完成 | —— | 已定形（见 §5–§7），但算法/密钥未还原 ⇒ 纯 Python 无法独立生产 |
>
> 也就是说：**解密侧可以完全下线 `libqimei.so`**；**信封侧只能下线"拼串"这一层**，
> `ky`/`pms`/`sn` 三段仍需 native（或继续逆向）。没有任何一处用"能解出 protobuf /
> 能拼出 JSON"冒充等价：`qimei36` 是 55 组逐字节比对过的。
>
> 本报告所有结论都标了证据（`.so` vaddr / smali 行号 / oracle 差分）。
> 标 **未确认** 的地方就是没打通的地方，没有推测当结论。

---

## 1. 交付物

| 文件 | 内容 |
|---|---|
| `replica/server/qimei_pure.py` | 纯 Python 实现（**不 import unicorn、不读 .so**，仅 `base64/json/time`）：`AES`(128/192/256) + `aes_cbc_encrypt/decrypt` + `pkcs5_pad/unpad` + `decrypt_response` + `parse_qimei36` + `parse_qimei` + `envelope_fields` + `assemble_envelope` + `build_register_body` + `available()` |
| `tools/qimei_pure_verify.py` | 等价性验证：native 在**子进程**里跑（隔离 Unicorn 全局 handler 污染），父进程只跑纯 Python；A/B/C/D/E 五段检查，不一致即 `sys.exit(1)` |
| `docs/_drafts/D_qimei_pure.md` | 本文 |

未改动任何既有文件（`qimei_reg.py` / `qimei_gen.py` / `ckey_qimei.py` 全部原样）。

### 用法

```powershell
$env:PYTHONIOENCODING="utf-8"
python tools\qimei_pure_verify.py               # 52 组；约 20s；退出码 0 = 全绿
python tools\qimei_pure_verify.py --cases 60    # 加大样本
```

```python
import sys; sys.path.insert(0, r"D:\NET\ai\media-service\replica")
from server import qimei_pure as QP
QP.available()                       # True（无外部依赖）
pb   = QP.decrypt_response(data_b64) # -> protobuf 字节
q36  = QP.parse_qimei36(pb)          # -> 36 位十六进制
body, url = QP.build_register_body(dev, now_ms=None,
                                   parts={"ky": ..., "pms": ..., "sn": ...})
```

---

## 2. 纯 Python 里没有的东西

- `import unicorn` / `from unicorn …`：**零**。`qimei_pure.py` 只 import `base64`、`json`、`time`。
  验证工具在父进程里跑纯 Python 时也断言过 `"unicorn" not in sys.modules`。
- 不读 `libqimei.so`、不读 `_qimei_registry.json`、不联网。
- AES 是手写实现（未 `pip install` 任何东西），已用 FIPS-197 官方向量自检：

  ```
  AES-128 key=000102…0f  pt=00112233445566778899aabbccddeeff
      -> ct=69c4e0d86a7b0430d8cdb78070b4c55a  ✓ (= FIPS-197 附录 B)
  AES-256 同 pt -> 8ea2b7ca516745bfeafc49904b496089  ✓ (= FIPS-197 附录 C.3)
  ```

---

## 3. 响应解密：对称算法的确切形状（✅ 等价）

### 3.1 形状

| 项 | 值 | 证据 |
|---|---|---|
| 算法 | **AES-128** | smali `t/a.smali:98-100` `SecretKeySpec(p1,"AES")`；key 16 字节 |
| 模式 | **CBC** | `t/a.smali:107` `"AES/CBC/PKCS5Padding"` |
| 密钥 | **16 个 0x00** | `qimei_reg.py:33`（既有实现即用零 key）+ oracle：换成任意其它 key 一律 NULL（§3.3） |
| IV | **= key = 16 个 0x00** | `t/a.smali:103-105` `IvParameterSpec(p1)`（**IV 就是 key**） |
| 填充 | **PKCS#5/#7**（块内 1..16 个 `n`） | `t/a.smali:107` `PKCS5Padding`；实测末 4 字节 `04 04 04 04` |
| base64 | **标准字母表 + NO_WRAP**（flag=2，非 URL_SAFE） | `t/a.smali:51-54` `Base64.decode(p0, 2)`；密文里出现 `+` `/` |
| 入口 | native `U.a(I,[B,[B,[B)` @ **0xd0a20**，实参 `(mode, key, iv, data)`；Java 包装 `U.b` 在 `U.smali:461-489` | `docs/29` §10 注册表 dump；`docs/30` §11.3 |

smali 原文（`temp/reverse/dex/_off30/com/tencent/qimei/t/a.smali`）：

```smali
.method public static a(Ljava/lang/String;Ljava/lang/String;)Ljava/lang/String;   # :48
    const/4 v0, 0x2                                                              # :51
    invoke-static {p0, v0}, Landroid/util/Base64;->decode(Ljava/lang/String;I)[B  # :54  NO_WRAP
    const-string/jumbo v1, "UTF-8"                                               # :58
    invoke-virtual {p1, v1}, Ljava/lang/String;->getBytes(Ljava/lang/String;)[B   # :61  key=UTF-8
    invoke-static {p0, p1, v0}, Lcom/tencent/qimei/t/a;->a([B[BI)[B                # :66  (data,key,mode)

.method public static a([B[BI)[B                                                  # :82
    invoke-static {p2, p1, p1, p0}, Lcom/tencent/qimei/u<in/U;->b(I[B[B[B)[B      # :86  native 优先
    if-eqz v0, :cond_7 ; return-object v0                                        # :90-92
    invoke-direct {v0, p1, "AES"}, SecretKeySpec-><init>                          # :100
    invoke-direct {v1, p1}, IvParameterSpec-><init>                               # :105  ← IV == key
    const-string/jumbo p1, "AES/CBC/PKCS5Padding"                                # :107
```

### 3.2 纯 Python 复现

```python
raw = base64.b64decode(data_b64)                       # 标准字母表，NO_WRAP
pt  = pkcs5_unpad(aes_cbc_decrypt(b"\x00"*16, b"\x00"*16, raw))
```

3 个真实服务端 `data`（`tools/_qimei_resp_samples.json`）解出的明文：

```
0a24 d63a3ba44c2a338195b68b6410001181ab1c 1224 d63a3ba44c2a338195b68b6410001181ab1c 04040404
0a24 dc317b9bb1aaebbade327dc810001601ab1c 1224 dc317b9bb1aaebbade327dc810001601ab1c 04040404
0a24 39529b8bae20b62cac55e37310001961ab1c 1224 39529b8bae20b62cac55e37310001961ab1c 04040404
```

即 protobuf `field1 = "$<qimei36>"`、`field2 = "$<qimei36>"`（`0a`=field1/WT2，`12`=field2/WT2，
`0x24`=36 长度），与 `tools/_ola_decrypted.json` 记录的明文一字不差，
qimei36 与 `tools/_qimei_decrypted.json` 逐条相同。

### 3.3 为什么"零 key"是确定的（oracle 差分）

native `0xd0a20` 的 mode 语义是可用作判据的：

- `mode=1` = 加密，输入 768B → 输出 **784B**（`+16` = PKCS#5 加了一个整块）；
- `mode=2` = 解密，**PKCS#5 校验失败会返回 NULL**（`qimei_reg._decrypt_inprocess` 拿不到指针）。

实测（本次）：

| 输入 | key | 结果 |
|---|---|---|
| 真实 80B `data` ×3 | 16×0x00 | 非 NULL，76B，padding `04 04 04 04` |
| `pms` 768B（见 §6） | 16×0x00 | 非 NULL，**757B**（padding 11×`0x0b`，校验通过） |
| `pms` 明文内层 752B | 16×0x00 | **NULL** |
| 同上 | `&FxU3k%clCon3@QJ` / `[V5QvWd*!OpzHtY*4` / `plzdontcrackme85g` | **NULL** |

随机数据恰好通过 PKCS#5 校验的概率 ≈ 0.4%，而 55 组全部通过 ⇒ 这就是真实参数，不是巧合。

### 3.4 验证覆盖（✅ 55/55）

`tools/qimei_pure_verify.py` 的 A/B/C 三段：

- **A**：3 个真实服务端样本 → native 解 vs 纯 Python 解逐字节相同 + qimei36 相同；
- **B**：52 组合成明文（含 36 位十六进制 + 随机尾巴，长度 44/60/76/92B）：
  - `native mode=1` 的密文 vs `qimei_pure.aes_cbc_encrypt(pkcs5_pad(pt))` **逐字节相同**（52/52）
  - `native mode=2` 的明文 vs `qimei_pure.decrypt_response(b64(native 密文))` **逐字节相同**（52/52）
  - 往返明文 == 原明文（52/52）
- **C**：`qimei_pure.parse_qimei36` vs `qimei_reg.parse_qimei` 取出的 36 位串（52/52 + 3 真实样本）

**等价率 100%（55/55 个密文、55/55 个 qimei36）。**

---

## 4. 注册信封：逐字段来源（✅ 序列化 / 🟡 密码学字段）

### 4.1 字段表

`U.r(Z=1, sdkInt, cmd=1, body, maxBody=0x12, String[15], "")` 通过 `NewStringUTF`
产出的信封。开头截断示例（真实一次运行，1559–1673 字节不等）：

```json
{"cpt":"1","ext":"{\"app_key\":\"00000VAFHI3U915P\"}","ky":"ljBAT…7l\/hAkNU…",
 "nn":"0000000000000000","pms":"Ws2n3vWW…","sn":"4c4385103b5c00000000…","tm":"1795911495000"}
```

| 字段 | 长度 | 来源 | 类型 | 证据 |
|---|---|---|---|---|
| `cpt` | 1 | **`f(cmd)`**：`cmd∈{1,2}` → `"1"`；`cmd∈{0,3,4,5,6,18,19,20}` → `"2"` | 常量表 | 10 次 `--cmd` 差分矩阵（下表 4.4）；且 `cpt=="1"` 时才有 `ky` |
| `ext` | 30 | `{"app_key":"<appKey>"}`，**appKey 取 native 自身的初始化状态** | 设备/宿主事实 | 改 `n2(appKey)` 实参、改 `UserInfo[0]` **都不变**（3 组差分），始终 `00000VAFHI3U915P` ⇒ 未确认它到底从哪个槽取值 |
| `ky` | 344 b64 = **256B** | 加密的"密钥槽"（内容 = 32 个 0，见 §5） | 随机（PKCS#1 填充） | 每跑必变（256B 里 254B 不同） |
| `nn` | 16 | **`"0000000000000000"`**（16 个 ASCII '0'） | 常量 | 52 组 + 10 组 cmd 矩阵从未变化 |
| `pms` | cmd=1: 1024 b64 = **768B**；其它 cmd: 172 b64 = **129B** | 加密的环境指纹块（见 §6） | tm + RNG | 长度随 cmd 变（差分矩阵） |
| `sn` | 68 hex = **34B** | 与 `body` 相关的签名/摘要结构（见 §7） | body + RNG | 只改 `body` → 只有 `sn` 变（`4c438510 3b5c…` → `4c438510 9a19…`） |
| `tm` | 13 | **unix 毫秒**：`floor(time())*1000` | 时间 | 固定 `_TIME_OVERRIDE=1795911495` → `tm="1795911495000"`（模拟器的 libc `time/gettimeofday/clock_gettime` 只给秒、微秒=0；真机上会有真实毫秒） |

### 4.2 序列化规则（这就是"整串 byte-exact"的那一层）

1. 键顺序固定：`cpt, ext, ky, nn, pms, sn, tm`；`cpt=="2"` 时 **`ky` 整个键都不出现**
   （键顺序变为 `cpt, ext, nn, pms, sn, tm`）。
2. 值是字符串，**`/` 被写成 `\/`**（合法但非主流的 JSON 转义 —— 手写序列化的指纹），
   `"` 写成 `\"`；`{`/`}`/`:` 不转义。
3. 无空格、无换行；`ext` 是**字符串**（不是嵌套对象）。

纯 Python 侧对应 `envelope_fields()` + `assemble_envelope()`，验证 52/52 byte-exact
（52 组里混合了 `cmd∈{1,2,0,3,7,18}`，因此两种键集合都覆盖到）。

### 4.3 差分实验（谁影响谁）

同一套模拟器，只改一处，看哪些字段变：

| 变量 | cpt | ext | ky | nn | pms | sn | tm |
|---|---|---|---|---|---|---|---|
| `UserInfo[0..14]` 任一项（appKey/网络/版本/机型/OZ/extFlag…） | = | = | = | = | **=** | = | = |
| `sdkInt`（28/29/33）、`maxBody`、`appKey`（n2 实参） | = | = | = | = | **=** | = | = |
| `body`（`{"1":"","2":"33"}` → 19 键长 JSON） | = | = | = | = | **=** | **变** | = |
| `cmd` | **变** | = | **有无变** | = | **长度变** | = | = |
| `tm`（时钟 ±3600s） | = | = | = | = | **变**（含前 96B） | **变** | 变 |
| 同进程再跑一次（RNG 前进） | = | = | **变** | = | **变**（96B 之后） | **变** | = |
| **新进程** + 同一冻结时钟 | = | = | **=** | = | **=** | **=** | = |

最后两行是关键：随机性来自 native 内部**确定性种子**的 PRNG（模拟器的 `rand()/srand(1)`
与伪 `/dev/urandom`），所以"新进程 + 固定时钟"能完整复现，而"同进程第二次调用"不能。
⇒ 纯 Python 与 native 想要**同一次调用**逐字节相同，本来就不成立（真实设备同理）。

`cmd` 矩阵（冻结时钟）：

| cmd | 0 | **1** | 2 | 3 | 4 | 5 | 6 | 18 | 19 | 20 |
|---|---|---|---|---|---|---|---|---|---|---|
| `cpt` | 2 | **1** | 1 | 2 | 2 | 2 | 2 | 2 | 2 | 2 |
| 有 `ky` | 否 | **是** | 是 | 否 | 否 | 否 | 否 | 否 | 否 | 否 |
| `pms`(B) | 129 | **768** | 129 | 129 | 129 | 129 | 129 | 129 | 129 | 129 |

### 4.4 状态

- ✅ **可以下线 native 的部分**：整串 JSON 的构造（键顺序、转义、`cpt/ext/nn/tm` 的取值）。
- 🟡 **不能下线**：`ky`、`pms`、`sn` 三个值本身（下一节起）。

---

## 5. `ky` 的确切结构：RSA-2048 + PKCS#1 v1.5，明文 = 32 个 0（❌ 密钥未还原）

### 5.1 证据一：它由大数库的"导出"循环写出

对 `ky` 的 256 字节缓冲装 `UC_HOOK_MEM_WRITE` 后，运行期抓到的写入是：

```
=== ky: 256 writes ===
   off=255 size=1 pc=0xc7794 lr=0xc7740
   off=254 size=1 pc=0xc7794 lr=0xc7740
   ...
   distinct (pc,lr): [('0xc7794','0xc7740', 256)]      # 256 次单字节、逆序写
```

反汇编（`temp/reverse/scripts/tools/so_dis.py temp/native/_so\lib\arm64-v8a\libqimei.so 0xc76c0`）：

```
0xc7770  add  x10, x19, #2, lsl #12
0xc7778  add  x10, x10, #0x158        ; x10 = ctx + 0x2158  (mp_int 的 digits 数组)
0xc777c  ldr  w11, [x10, x9, lsl #2]  ; 取第 i 个 digit
0xc7790  subs w8, w8, #1
0xc7794  strb w15, [x12], #-1         ; *** 逆序逐字节写目的地 ***
0xc77bc  tbnz w8, #0x1f, ...
0xc77dc  bl   #0x51594                ; 交给上层（crc/base64 等）
```

`x19` 是该上下文对象（本次运行 `x19 = 0x701f7210`），`+0x2158` 是 mp_int 的数字区，
`+0x318` 是位长（`0x800` = 2048）、`+0xc0` 是 digit 数。这正是 `mp_to_unsigned_bin` 式的
**大数 → 大端字节串**导出，长度参数 `x2 = 0x100 = 256`：

```
x0=0x701f9368 (=ctx+0x2158, 源 digits)  x1=0x701f9b70 (=ctx+0x2960, 目的)
x2=0x100 (256)                          x19=0x701f7210
```

⇒ `ky` = **一个 2048 位数**的字节表示（RSA 输出）。

### 5.2 证据二：取模幂的输入块就在同一个上下文里

在 `pc=0xc7740`（导出循环入口）处 dump `x19` 指向的 0x4000 字节，扫 PKCS#1 结构：

```
ctx+0x740 = VA 0x701f7950:
  00 02 | PS: 221 字节（全部非零，min=0x01 max=0xff） | 00 | MSG: 32 字节 = 32×0x00
```

- `00 02` 前缀 + 221 个非零随机字节 + `00` 分隔 ⇒ **RSAES-PKCS1-v1_5 加密块**
  （`EB = 00 || 02 || PS || 00 || M`，`len(EB) = 256` = 2048 bit，`len(PS) = 256-3-32 = 221`）。
- `M` = **32 个 0x00**（每次、每个进程都一样），所以 `ky` 每次变化**只来自 PS 的随机填充**。
- 同一 dump 里还有 `00 01` 出现在 `ctx+0x13/0x2b/0x33/0x60`（都是小结构体里的整数，不是块前缀），
  已排除"这是签名块（`00 01` + FF）"的可能。

复现（把这段贴进 `python -` 即可，`e` 是 `ckey_qimei._engine()`）：

```python
from unicorn import UC_HOOK_CODE
from unicorn.arm64_const import UC_ARM64_REG_X19
e, nat, cap = ...          # 与 qimei_reg._build_envelope_inprocess 相同的前置
def on_code(uc, addr, size, user):
    x19 = e.reg(UC_ARM64_REG_X19)
    ctx = e.read_bytes(x19, 0x4000)          # 找 b"\x00\x02" + 221 非零 + b"\x00"
    ...
e.uc.hook_add(UC_HOOK_CODE, on_code, begin=0xc7740, end=0xc7744)
```

### 5.3 未确认的部分

- ❌ **RSA 公钥模数 n / 指数 e**：`.so` 里只有 PEM 头尾字面量（`0x14b3e`
  `-----BEGIN RSA PRIVATE KEY-----`、`0x1714c` `-----BEGIN PUBLIC KEY-----`），
  body 不在文件里（`docs/30` §4 已验：内存里也搜不到 `MII*`）。本次在 `ctx` 上下文里
  扫 256B 高熵滑窗**没有**命中候选模数，说明 key 结构在别的对象里。
- 因此**纯 Python 无法算出 `ky`**：没有 n 就算不出 `m^e mod n`。
- 下一步（具体）：在 `0xbacfc`（包含 0xc7740 的那个大函数，prologue 扫描得到）
  里定位 modexp 的调用点，dump 三个 mp_int（base / exp / mod）的 digits；
  `mp_int` 布局已由 §5.1 给出（`+0x2158` digits、`+0x318` 位长、`+0xc0` digit 数）。

---

## 6. `pms` 的确切结构：AES-128-CBC（key=IV=0）over 757 字节（❌ 明文生成器未还原）

### 6.1 定形（可逐字节验证的那一半）

`pms` = 768 字节 = base64(明文 757 字节 + PKCS#5 填充 11 个 `0x0b`)。

证据链（三条独立）：

1. **native 自己当 oracle**：`U.a(mode=2, key=16×0x00, iv=16×0x00, pms)` 返回 **757 字节**
   （非 NULL 即 PKCS#5 校验通过）。换 key（3 个硬编码串）→ NULL。
2. **纯 Python 复算**：`qimei_pure.aes_cbc_decrypt(0,0,pms)` + `pkcs5_unpad` 的结果与 native
   返回的 757 字节 **完全一致**（`pt == ref` → True）。
3. **结构**：明文头 5 字节 `03 00 00 00 01`，其后 **752 字节 = 47×16**。

```
pms 768B --AES128CBC(key=iv=0)--> 757B = "03 00 00 00 01" + 752B
```

### 6.2 谁会改变它

| 变量 | 影响 |
|---|---|
| `UserInfo[0..14]`、`sdkInt`、`maxBody`、`body`、`appKey` 实参 | **完全不变**（11 组差分，明文逐字节相同） |
| `tm`（时钟 ±3600s） | **全变**（包括前 96 字节） |
| 同进程第二次调用（RNG 前进） | 前 96 字节**不变**，第 96 字节之后全变 |
| 新进程 + 同一冻结时钟 | 完全可复现 |

⇒ `pms` = `f(tm, RNG)` 的**环境指纹块**，与"请求体"无关（这与 `docs/29` 的假设不同：
它并不是 `al/d` 那 19 键 body 的密文；改 body 后 pms 一个字节都不变）。

### 6.3 未确认的部分

- ❌ 752 字节明文怎么构造。已排除：不是再套一层零 key 的 AES-CBC/ECB
  （native `mode=2` 对这段返回 NULL；纯 Python 解出的也是高熵乱码），
  不是 zlib/gzip（无 `78 9c`/`1f 8b`），不是 protobuf（`03 00 00 00` 不是合法 tag）。
- 线索：写入 `pms` 缓冲的代码在 `pc=0xdfa08..0xdfc30` 一带，形态是
  "16 字节 `eor` 链 + 按 4 字节步进的 256 项 S 盒查表 `ldrb w16,[x27,x16]` + 转置再 `eor`"，
  即**分组密码核心**（`docs/30` §11.2 认定 `0xdccac` 是扁平化总引擎，这段在它内部）。
  另有一处 ChaCha20 常量装载（`0xc0d24` 写 `expand 32-byte k`，`docs/_probe_chacha_state.py`），
  但本次实测用「ChaCha20(key=32×0, nonce=0x65a4e57fef44a2a3/0) keystream XOR pms」
  6 种组合都得不到可读明文 ⇒ **未确认** ChaCha 是否参与 pms。
- 下一步（具体）：在 `0xdfa08`（CBC 的 16 字节 `eor` 循环）入口 hook，dump
  `[sp+0x148]`（源）与 `x10`（目的）两个指针，就能在加密**之前**拿到 757 字节明文，
  再对它做 `body`/`tm` 差分即可定位每个字段。

---

## 7. `sn` 的结构（❌ 未还原）

- 长度 **34 字节**（68 hex 字符），布局（多次运行一致）：

  ```
  4c438510 | XX XX | 00 00 00 00 | 16 字节变化 | 00 00 00 00 00 00 00 00
   4B 常量    2B 变化     4B 常量        高熵          8B 常量
  ```

- 与 `body` 相关：把 `{"1":"","2":"33"}` 换成 19 键长 JSON 后，**只有 `sn` 变**
  （`4c438510 3b5c…` → `4c438510 9a19…`），`ky`/`pms` 不变。
- 已排除：`sn[10:26]` 不等于 `md5(body)`、`md5(body+appKey)`、`md5(appKey+body)`、
  `sha256(body)[:16]`；整串也不等于 `sha256(body)[:34]`、`sha1(body)`。
  ⇒ **未确认**它是"摘要 + 计数器"还是又一次加密；缺的是定位写这 34 字节的代码。

---

## 8. 验证工具与实测结果

```
$ python tools\qimei_pure_verify.py --cases 52
==============================================================================
QIMEI 纯 Python vs native 等价性验证
  信封组数=52  加解密组数=52  真实响应样本=3
==============================================================================
native 用时 15.0s

[A] 真实响应样本解密（服务端实际下发的 data）
  ✓ 样本[0]: 解密 76 字节一致, qimei36=d63a3ba44c2a338195b68b6410001181ab1c
  ✓ 样本[1]: 解密 76 字节一致, qimei36=dc317b9bb1aaebbade327dc810001601ab1c
  ✓ 样本[2]: 解密 76 字节一致, qimei36=39529b8bae20b62cac55e37310001961ab1c

[B/C] 合成密文：native 加/解密 vs 纯 Python（52 组）
  ✓ 52 组：AES-CBC 加密/解密/PKCS5/qimei36 全部与 native 一致

[D] 注册信封（52 组 dev，时钟冻结在 1795911495）
  ✓ 52 组信封：cpt/ext/nn/tm 与整串序列化（含 `\/` 转义）全部 byte-exact

[E] native 自身 run-to-run 稳定性（同参数连跑两次）
    cpt 相同 / ext 相同 / nn 相同 / tm 相同 / ky 不同 / pms 不同 / sn 不同

==============================================================================
全部通过：解密/加密/qimei36/信封序列化均与 native 逐字节一致
==============================================================================
EXIT=0
```

要点：

- **"独立生成后比较"**的是 `A`（解密）、`B`（加密 + 往返 + PKCS#5）、`C`（qimei36）、
  以及 `D` 里的 `cpt/ext/nn/tm` —— 这些字段纯 Python **没有**用 native 的任何输出。
- **"注入后比较"**的是 `D` 的整串：`ky/pms/sn` 由 native 提供、纯 Python 只负责
  **序列化**（键顺序 + `\/` 转义 + 无空格）。这一段的等价性是真实的，但范围就是"拼串"。
- 不一致会打印首个差异位置并 `sys.exit(1)`；`--cases` 可放大样本。
- 组数统计：**解密 55 组（3 真实 + 52 合成）、加密 52 组、qimei36 55 组、信封 52 组**。

---

## 9. 剩余缺口（按性价比排序）

1. **`ky` 的 RSA 公钥**（最值钱）：拿到 n/e 之后，纯 Python 就能自造任意合法
   `00 02 || PS || 00 || 32×0` 块并做 modexp ⇒ 信封里 `ky` 可独立生产（随机 PS 自选）。
   入口：`0xbacfc` 里的 modexp；mp_int 布局 `+0x2158`(digits) / `+0x318`(bitlen) / `+0xc0`(used)。
2. **`pms` 的 752 字节明文**：在 `0xdfa08` hook 拿源缓冲 → 逐字段差分
   （`tm` / RNG 两维已确认，`body` / `UserInfo` 已确认无关）。
3. **`sn`**：`0x4c438510` 这个 4 字节魔数很适合当断点条件；先在内存里搜它定位缓冲，
   再装写钩子回溯（本报告的 `ky` 就是这么定位的）。
4. 三段都还原后，`build_register_body(dev)` 即可**不需要 `parts`**；
   但注意 §4.3 的结论：**同一次调用**的逐字节相同永远做不到（RSA 随机 PS + PRNG），
   目标只能是"结构等价 + 自洽 + 服务端接受"（这也是 native 的真实行为）。
5. 与本次任务无关、但顺手确认：`ckey_qimei`（cKey 4.x）那套逻辑未被本报告触碰。

---

## 10. 附：本次用到的定位手法（可复用）

| 手法 | 用法 | 本次命中 |
|---|---|---|
| 冻结时钟 | `_cn._TIME_OVERRIDE = ts`（`ckey_qimei.py:1054`） | 让 `tm` 可比较，消除时间噪声 |
| 字节定位缓冲 | 跑完后在 `uc.mem_regions()` 里 `find(目标字节)` | `ky@0x100018080`、`pms@0x100019700` |
| 写钩子回溯 | `UC_HOOK_MEM_WRITE` 限定区间，记 `(pc, lr)` | `ky` → `0xc7794`（大数导出） |
| 导出循环入口 dump | `pc=0xc7740` 处 dump `x19` 上下文 0x4000B | 抓到 PKCS#1 块 `ctx+0x740` |
| native 当 oracle | `mode=2` 非 NULL ⇒ 密钥/填充正确 | AES 参数确证 |
| 逐字段差分 | 一次只改一个入参，比对全部输出字段 | §4.3 / §6.2 两张表 |
| 新进程 vs 同进程 | 区分"确定性函数"与"RNG 前进" | §4.3 最后两行 |

以上脚本均为一次性探针，任务结束前已删除；上表方法 + 本文 vaddr 足够复现。
