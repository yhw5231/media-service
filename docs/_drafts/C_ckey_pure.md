# C. cKey 生成算法的纯 Python 还原（libckeygenerator.so）

> 交付物：`replica/server/ckey_pure.py`（纯 Python 实现）、`tools/ckey_pure_verify.py`（等价性验证）、
> 本文档（还原报告）。
> 验证方式：与 `replica/server/ckey_native.py`（Unicorn 指令级模拟）逐字节对拍。
> 结论：**手机腿（arm64-v8a, ckey.5104.5.1.002）✅ 纯 Python 完全等价**；**TV 腿（armeabi, ckey.42.2.2.1）❌ 未完成**（显式 `NotImplementedError`）。

---

## 0.1 参数速查表（一眼核对用）

| 项 | 值 | 出处 |
|---|---|---|
| 分组密码 | XTEA **固定索引变体**：`v0 += ((v1<<4)+k0) ^ (v1+sum) ^ ((v1>>5)+k1)`；`v1 += ((v0<<4)+k2) ^ (v0+sum) ^ ((v0>>5)+k3)` | `0xBF48` / `0x6818` |
| 轮数 | **16** | `0xBF88 mov w9,#0x10`（TV：`0x68B0` 循环到 `16*delta`） |
| delta | **0x9E3779B9**；`sum` **从 delta 起**（=第 i 轮用 `(i+1)*delta`），不是从 0 | `0xC168..0xC17C`、`0xC1B0`；TV 字面池 `0x68E8/0x68EC` |
| 字序 | 块内两字按**大端**解释成 v0/v1；输出也按大端落盘 | `0xC160/0xC164` 的 `rev` |
| 手机密钥 | `.rodata vaddr **0x44271**` 的 16 字节 `89 BC 47 09 2C DD 96 71 45 4B C1 1E 4D C1 53 60` ⇒ `k0..k3 = 0x89BC4709, 0x2CDD9671, 0x454BC11E, 0x4DC15360` | 静态 + 运行时 |
| TV 密钥 | `.rodata vaddr **0x1EA84**` 的 16 字节 `36 4B 3F 63 BF 99 04 5B C3 EF 8C 25 BA D5 66 26` ⇒ `0x364B3F63, 0xBF99045B, 0xC3EF8C25, 0xBAD56626`（TV 腿未实现，仅记录） | 静态 + `r12` 跟踪 |
| 块间链接 | `S_i = raw_i ^ C_{i-1}`；`C_i = XTEA(S_i) ^ S_{i-1}`；`C_0 = S_0 = 0` | `0xC288`/`0xC1C8`；TV `0x6A08/0x6A1A/0x6A26/0x6A36` |
| 随机前缀 | **`pad+3` 字节**，`iv[0] = (rand()&0xF8) | pad`，`pad = (-(明文长+2)) % 8` | `0xBF70..0xC0C8` |
| base64 字母表 | `ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-`，**`-` = 62、`_` = 63**（比 base64url 反），**无 `=` 填充** | `.rodata 0x442BA`；`0xC568` |
| hash131 | `h=0; for b in data: h = (h*131 + b) & 0xFFFFFFFF`，末尾 `& 0x7FFFFFFF`（131 = `0x83`） | `0xCC00`、`0xCC6C` |
| record hash | `h = (明文长 - 2) >> 8`，再对 `明文[1:]` 跑 hash131，`& 0x7FFFFFFF`，以 `BE32` 附在密文后 | `0xD460..0xD4A8` |
| 长度公式 | 密文字节 = `8 * ceil((明文长 + pad + 3) / 8)`；记录 = `8 + 密文 + 4`；字符数 = 无填充 base64 长度 | 差分拟合 + 单步确认 |
| `ts<=0` 闸门 | 原生 `cmp x19,#0; b.le` → 直接返回空；`ckey_native` 包装层抛 `ValueError`，`ckey_pure` 同文案 | `0x9A78` `0x9B74` |
| 魔数 | `0x4DB92F9A`，**唯一按小端落盘**的字段（明文里是 `9A 2F B9 4D`） | `0xCD04` |
| `mode` 上限 | `mode <= 10`（超过返回 -1） | `0xCCA8` `cmp w28,#0xa` |
| `ss` 长度 | 只能是 8 或 16；**16 字符按十六进制半字节**解释（非 hex 字符一律当 0）；8 字符按原字节 | `0xD0A8..0xD318` + oracle 逐值实测 |

---

## 0. 一句话算法

> **手机版**：把 guid/vid/platform/qimei/ss/ver/ts 等拼成一段**大端标量 + `BE16 长度 + 原文` 的明文记录**，
> 用 `srand(1)` 之后的 9 个 `bionic rand()` 造出 `pad+3` 字节随机前缀（`pad = (-(明文长+2)) % 8`，
> 首字节低 3 位存 pad），与前缀拼接后按 8 字节分组做 **16 轮 XTEA 变体**
> （`delta = 0x9E3779B9`，`sum` 从 `delta` 起，密钥 = `.rodata @0x44271` 的 16 字节，
> 按大端解释成 `k0..k3`），分组之间是 `S_i = raw_i ^ C_{i-1}`、`C_i = XTEA(S_i) ^ S_{i-1}` 的**双重链接**；
> 最后在密文前接 8 字节 `srand(ts)` 混淆块、后接 `BE32(自定义哈希)`，
> 用自定义字母表 `…0123456789_-`（注意是 `-` 在 62、`_` 在 63，比 base64url 反）**无填充** base64 输出。

TV 版目前只知道「分组密码同族、密钥不同」，记录布局未映射完，故不实现（见 §7）。

---

## 1. 二进制与地址

| 项 | 手机版 | TV 版 |
|---|---|---|
| 库 | `temp/native/_so/lib/arm64-v8a/libckeygenerator.so`（329 616 B，同 `temp/native/_so2/libckeygenerator.so`、`replica/lib/arm64-v8a/`） | `replica/lib/libckeygenerator_arm32.so`（140 616 B，同 `temp/apk/_tv/lib/armeabi/`） |
| 自报版本 | `ckey.5104.5.1.002` @ rodata `0x441bb` | `ckey.42.2.2.1` @ rodata `0x1ea4c` |
| 源码路径串 | `…/video_security/cvkey_project/ckey5_task_encrypt/…/src/CKey.cpp` @ `0x44145` | `…/oss/voss/web/42ckey_so_gen/code/all_v2/…` @ `0x1f45c` |
| JNI 入口 | `Java_…_GenCKey` @ **0x1472C**（size 1372） | `GenCKey` @ **0xB12C**（Thumb） |
| 核心拼装 | `0xCB7C`（size 0xC64） | 未完全展开 |
| 分组密码 | `0xBF48`（size 0x61C） | `0x6818`；TEA 内联循环 @ `0x688A..0x68B0` |
| 输出编码 | `0xC568`（base64） | 未确认 |
| `.text` / `.rodata` | `0x9880+0x3A7F8` / `0x44080+0x2F98` | `0x5D48+0x171B0` / `0x1E9A0+0x1BC4` |

模块内常量（`ckey_pure.py` 里都有）：`PHONE_KEY`、`DELTA`、`ROUNDS=16`、`MAGIC=0x4DB92F9A`、
`B64_ALPHA`、`MODE_MAX=10`、`PHONE_SS_LEN=(8,16)`。

---

## 2. 手机版的调用链（静态读出）

```
Java_…_GenCKey(env, cls, jstring guid, jlong ts, jstring vid, int a, int b, int c,
               栈: jstring s0, jstring s1, jstring s2, jstring s3,
                   jintArray ints, int mode)          # ABI 由 0x1472C 反汇编确认
  0x1472C: 把 6 个 jstring 复制进栈上 0x100 缓冲：
           guid→sp+0x878  vid→sp+0x778  s0→sp+0x678  s1→sp+0x578
           s2→sp+0x4F8(0x80) s3→sp+0x478(0x80)
           再把 jintArray 拷进 sp+0x438（最多 16 个 int，w25 = 长度，-1 视为"空位"）
  0x9A78: 从 .bss 全局态 0x60060 取 6 个字符串（本项目里全为空串）
          0x9ED4 造出 "4"（全局态为空时的固定 token）
  0xCB7C: 拼明文 → 0xBF48 加密 → 拼记录 → 0xC568 base64
  回跳后再 NewByteArray/SetByteArrayRegion 返回给 Java
```

`ckey_native.py` 的 `FIELD_MAP_PHONE` 与实测一致：`x2=guid, x3=ts(jlong), x4=vid, x5/x6/x7=int`，
栈上依次是 `platform / qimei / ss / encrypt_ver / int[] / mode`。

---

## 3. 明文记录布局（静态读出 + oracle 解密双向确认）

`0xCB7C` 往 `sp+0x7A8` 顺序写；`BE16 len` 表示「2 字节大端长度 + 原文字节」：

| 偏移 | 宽度 | 内容 | 来源/证据 |
|---|---|---|---|
| 0 | 2 | `BE16(总长-2)`，最后回填 | `0xD460..0xD470` |
| 2 | 4 | `BE32(int_c \| (int_a<<8))` | `0xCD04..0xCD10`（`orr w2,w23,w26,lsl#8`） |
| 6 | 4 | 魔数 **`0x4DB92F9A`，按小端落盘 → `9A 2F B9 4D`** | `0xCD04` `movk #0x4db9`；这里**没有** `rev`，是全局唯一的例外 |
| 10 | 4 | `BE32(int_b)` | `0xCD20` |
| 14 | 4 | `BE32(hash(状态串A))`，无状态时 0 | `0xCBF4` |
| 18 | 4 | `BE32(ts & 0xFFFFFFFF)` | `0xCD28`（`rev w9,w25`，w25 = x3 低 32 位） |
| 22 | … | `BE16+qimei` | `0xCD2C` |
| … | … | `BE16+platform` | `0xCD6C` |
| … | … | `BE16+guid` | `0xCDB8` |
| … | … | `BE16+vid` | `0xCDFC` |
| … | … | `BE16+"4"` | `0xCE40` |
| … | 4 | `BE32(hash(状态串B))` | `0xCE94`（`rev w27`） |
| … | 4 | `BE32(hash("null"))` = `0x0EDC3367` | `0xCEA4`；`__system_property_get("ro.serialno")` 返回空 ⇒ 代码回落成 `"null"` 再哈希（`0xCC88`） |
| … | 4 | `BE32(ints 位图)`：第 i 位 = `(ints[i] != -1)` | `0xCEFC..0xCF74`（NEON 展开）+ `0xCF84` 标量尾巴 |
| … | 4×n | 每个 `!= -1` 的 `ints[i]` 按 `BE32` 顺序追加，遍历 `0..mode-1` | `0xCFD0..0xD010` |
| … | … | `BE16+状态串C` / `BE16+状态串D` | `0xD014`（先 sp+0x688 再 sp+0x588） |
| … | 2+8 | `BE16(8)` + **ss 的 8 字节**（见 §5） | `0xD0A0..0xD384` |
| … | … | `BE16+encrypt_ver` | `0xD388` |
| … | … | `BE16+状态串E` / `BE16+状态串F` | `0xD3D8` / `0xD41C` |

本项目从不跑 `JNI_OnLoad`/`init_array`，`.bss` 全局态 0x60060 全 0 ⇒ 6 个「状态串」都是空串、
`hash("")=0`，字段长度全 0。实测明文（guid=`a6a6…ce4b`, vid=`q4100dpkd26`, platform=`10303`,
qimei=``, ss=默认, ver=`2.0`, ts=1795907286, ints=(1..8), mode=1, a/b/c=7/8/9）共 **120 字节**：

```
00 76 | 00 00 07 09 | 9a 2f b9 4d | 00 00 00 08 | 00 00 00 00 | 6b 0b 5e d6
00 00 | 00 05 31 30 33 30 33 | 00 20 <32B guid> | 00 0b <11B vid> | 00 01 34
00 00 00 00 | 0e dc 33 67 | 00 00 00 01 | 00 00 00 01
00 00 | 00 00 | 00 08 01 23 45 67 89 ab cd ef | 00 03 32 2e 30 | 00 00 | 00 00
```

---

## 4. 分组密码（静态读出 + oracle 验证）

`0xBF48`（手机）/ `0x6818`（TV）是同一个族：**每块 8 字节，两块 32 位字按大端解释**：

```python
sum = DELTA                       # 0x9E3779B9（注意：不是 0）
for _ in range(16):               # 0xBF88 mov w9,#0x10
    v0 += ((v1<<4) + k0) ^ (v1 + sum) ^ ((v1>>5) + k1)
    v1 += ((v0<<4) + k2) ^ (v0 + sum) ^ ((v0>>5) + k3)
    sum += DELTA
```

* 这是 **XTEA 的固定密钥索引变体**：经典 XTEA 用 `sum & 3` / `(sum>>11) & 3` 选密钥字，
  这里写死成 `k0,k1` 给 v0、`k2,k3` 给 v1，因此**没有**密钥调度，纯 16 轮 Feistel 型 ARX。
* 反汇编证据：`0xBF88?` → `mov w9,#0x10`（轮数）；`0xC168..0xC17C` 取 `0x79B9/0x9E37` 组出 delta；
  `0xC1B0 add w15,w15,w23`（`sum += delta` 在轮末，故第 i 轮用的 sum 是 `(i+1)*delta`）。
* 用 `sum0=DELTA` 才能复现：`XTEA_enc(IV=66 C6 69 73 51 FF 4A EC) = CF BE 27 B8 64 11 22 2C`，
  与实跑密文首块逐字节一致（其余三种组合 16/32 轮 × `sum0∈{0,delta}` × 大小端均不匹配）。

**分组链接（双重链接，非常规 CBC）**：

```
S_i = raw_i ^ C_{i-1}          # 与前一块"密文"异或
C_i = XTEA(S_i) ^ S_{i-1}      # 再与前一块"异或后的明文"异或
```

`raw` 流 = **`pad+3` 字节随机前缀 + 明文**，末尾补 0 到 8 的整数倍；
`pad = (8 - ((明文长+10) % 8)) % 8`，也就是 `(-(明文长+2)) % 8`。
`IV` 的首字节是 `(rand()&0xF8) | pad`，**低 3 位存的就是 pad**（接收端据此去填充）。

**随机前缀的确切字节数**（`0xBF70..0xC0C8` 的分支很绕，靠单步跟踪 S 缓冲确认）：

1. prologue：`iv[0] = (rand()&0xF8)|pad`，随后再取 `pad` 个 `rand()` 写到 `iv[1..pad]`；
2. 派发循环（`w28<3`）再取 **2** 个 `rand()` 字节，写满 8 字节就先冲出一个分组；

⇒ 前缀共 `pad+3` 字节，`pad=5/6/7` 时会在中途跨过分组边界（`pad=6` 时是「整块 8 字节 + 1 字节」）。
所以**不能**简单地把它当成「8 字节 IV 块」——这是本轮最容易读错的地方。

密文长度 = `8 * ceil((明文长 + pad + 3) / 8)`。实测 `plain=120 → pad=6 → 17 块 = 136 字节`，
加前缀 8 + 尾部 4 共 148 字节，base64 后 198 字符 ✅。

**PRNG**：bionic 的 `rand()/srand()`（TYPE_3 加法反馈，344 字状态、r[0..30] 用 Park–Miller
`16807/12773` 初始化、取 `r[f]>>1`）。`ckey_native` 用 `_Random`，`ckey_pure` 用等价的
`BionicRand`。IV 这一路**不重新 srand**，直接从「srand(1) 后的状态」连续取（9 次）；
`ckey_native` 每次调用前 `reset_state(reseed=True)` 把种子复位到 1，所以同输入同输出。

---

## 5. `ss` 字段（8 或 16 字符 → 8 字节）

* 长度必须 8 或 16（`0xD0A8..0xD0B8` 的 3 路比较，否则 `ret -3`）。
  `make_ckey_phone` 里与 `ckey_native` 一致：空或长度不对时**回落到 `DEFAULT_SS`**。
* **16 字符**：逐对做「十六进制半字节」转换，`0xD0FC..0xD318` 是全 NEON 展开
  （`c+0xD0`/`c+0xBF`/`c+0x9F` 三路掩码分别命中 `0-9`/`A-F`/`a-f`）。
  非十六进制字符三路都不命中 ⇒ 结果恒为 **0**。
  这条是**用 oracle 逐个字节实测 256 个值**确认的（`nibble→chars` 表里除 16 个 hex 字符外全部落 0）。
* **8 字符**：直接当 8 字节用。

因此 `ss='0123456789abcdef'` ≡ `ss='01234567'`（都得到 `01 23 45 67 89 ab cd ef`），实测两者输出完全相同。

---

## 6. 输出编码与长度公式

* 密文记录 = `8 字节混淆块 || 密文 || BE32(尾部校验)`，然后
  **自定义 base64、无 `=` 填充**，字母表 = `.rodata 0x442ba`：
  `ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-`
  （**`-` 是 62、`_` 是 63**，与标准 base64url 相反；`ckey_pure.b64_enc` 按此实现）。
* 8 字节混淆块：`srand(ts&0xFFFFFFFF)` 之后取 4 个 `rand()%255` 得 `b0..b3`，
  输出 `b0 b1 b2 b3 (b0^0x6A) (b1^0x66) (b2^0x10) (b3^0xFE)`（`0xD4E0..0xD5D8`）。
* 尾部校验（`0xD460..0xD4A8`）：`h = (明文长-2)>>8`，再对 `明文[1:]` 做 `h = h*131 + b`（32 位回绕），
  最后取 `h & 0x7FFFFFFF`，按 `BE32` 附在密文后。
* 最终字符数 = `len(b64(12 + 密文长))`，即 `4*floor(n/3) + {0,2,3}`（`n%3` 决定）。
  实测长度谱：`116/124/132/140/148/156/180/230/240` 等，全部由明文长决定
  （vid 每 +8 字节涨 8 字节密文 ≈ 10~11 字符）。

---

## 7. TV 腿（armeabi / ckey.42.2.2.1）状态：❌ 未完成

> **arm32 算法还原到哪一步（一句话）**：**分组密码这一层已 100% 还原**（结构、16 轮、delta、`sum` 初值、
> 字序、密钥的 16 字节内容与 vaddr 全部确认，且与手机版同族），
> **块间链接也确认与手机版一致**；**但明文记录布局 + 外层拼装（`--01` 之后那 108 字节的真实构成）
> 未打通**，所以整条腿按 0% 交付、显式 `NotImplementedError`（不返回近似值）。
> 换算成进度：密码层 ≈ 100%，记录层 ≈ 0%，整体不可用。

**先说一个对后续工作很重要的事实**：`ckey_native.make_ckey_tv` 在本仓库里**默认必崩**，
但原因不是 arm32 引擎本身坏，而是 `SO_CANDIDATES` 把
`replica/lib/libckeygenerator_arm64.so` 排在第一位，于是 arm32 引擎拿 arm64 的库去解码
（实测崩在 `pc=0xB148` 写 `0x80000000`）。把环境变量指对之后 oracle 立刻就活了：

```powershell
$env:TV_CKEY_SO='D:\NET\ai\media-service\replica\lib\libckeygenerator_arm32.so'
python -c "import sys;sys.path.insert(0,'replica');from server import ckey_native as cn;print(cn.ck_version());print(cn.make_ckey_tv('a6a6dbd185d4342ba9387b414c91ce4b','q4100dpkd26','10201',ts=1795907286))"
# -> ckey.42.2.2.1
# -> --01LwpImT3ZrA1HsVpNmOqWxuT34ofIB93MClFd7S4ojGIDAHSXCR6t2MuZBOjZA_6qjvDe9unQyVMUJVHq4ii8Jcrg0BIRWBJefR6fHUR3mBgNHuwz6mxfuHJ4j9OP1CU8EHfm06qcOCoLW_iD
```

`tools/ckey_pure_verify.py` 会自动做这件事（只为报告可测性）。

已静态/动态确认的部分：

| 结论 | 证据 |
|---|---|
| TV 输出 = `"--01"` + 自定义 base64 | 实跑字符串前缀；字母表同手机版 `.rodata 0x1ea98` |
| 输出 148 字符（vid 11）→ 解码 108 字节 = **8 + 96 + 4** | 实测；vid 空/1 字符时 134 字符（差 8 字节） |
| 分组密码与手机版**同族同参数**：8 字节块、16 轮、`delta=0x9E3779B9`、`sum` 从 delta 起、大端字 | `0x68B0` 循环；`0x68E8/0x68EC` 字面池里正好是 `16*delta` 与 `delta`；`0x68AE cmp r1,r6 / bne` |
| 密钥在 `.rodata` **0x1EA84** 的 16 字节：`36 4B 3F 63 BF 99 04 5B C3 EF 8C 25 BA D5 66 26` ⇒ `k0..k3 = 0x364B3F63, 0xBF99045B, 0xC3EF8C25, 0xBAD56626` | 运行到 `0x6850` 时 `r12=0x1EA84`；`0x6856..0x6876` 是 4 字的 bswap 拷贝，`0x6878` 后从栈上取 `k0..k3` |
| 链接方式与手机版相同：`S_i = raw_i ^ C_{i-1}`、`C_i = XTEA(S_i) ^ S_{i-1}` | `0x6A08`（块 ^= 前一块输出）、`0x6A1A`（调 TEA）、`0x6A26`（^= 前一 S）、`0x6A36`（S 轮转） |
| 一次调用里 TEA 被调用 **13** 次（12 次来自分块循环 `lr=0x6A25`，1 次来自 `lr=0x6A93`） | 逐指令跟踪 |

**卡住的地方**：12 个分块 TEA 的输出（例如首块
`XTEA(0x5C000000, 0x904B0300) = 0x3DD4C645, 0x98BF0187`）在解码后的 108 字节里
**按任何字节序都找不到**（BE/LE、字交换都试过），说明 `--01` 之后那 108 字节不是
「8 字节前缀 + 96 字节密文 + 4 字节校验」这么直接，中间还有一层没映射出来的拼装
（TV 的 `0xAB…`/`0xA8…` 一串 helper、`cksover`、以及 `.rodata` 里独有的
`modulus=`、`%s\|%s`、`no need` 都还没读）。

因此按硬性要求，`ckey_pure.make_ckey_tv` **显式 `NotImplementedError`**，不返回任何近似值；
报告到这里为止，不猜测 TV 的字节序/拼装。

下一步建议（给接手的人）：
1. 从 `lr=0x6A25` 回溯 `0x68xx` 的调用者，把 `0xA8xx`/`0xABxx` 一组 helper 逐个读完
   （`0xABA4` 是 jstring→buffer，`0xAD24` 是 int[] 取值）；
2. 用 `0x6A93` 那次单独的 TEA 调用当锚点（它很可能是对「cksover/签名」另一段数据的加密）；
3. 三个 TV 明文/密文对已经可以从 oracle 直接产生，配合单步 hook 足以定位 `--01` 后
   108 字节的真实构成。

---

## 8. 结论来源分类（哪些是静态读出、哪些靠 oracle 差分）

| 结论 | 来源 |
|---|---|
| JNI 入口/ABI、明文记录字段顺序与宽度、`BE16` 长度前缀 | **静态**（`0x1472C`/`0x9A78`/`0xCB7C` 反汇编） |
| 魔数 `0x4DB92F9A` 小端落盘（唯一不 `rev` 的字段） | **静态** + **差分确认**（明文 dump 里是 `9A 2F B9 4D`） |
| `hash = h*131+b`、`&0x7FFFFFFF`、尾部校验种子 `(len-2)>>8` | **静态**（`0xCC00`、`0xD478`）+ **差分确认**（解密出的明文与重算值一致） |
| XTEA 变体参数（16 轮 / `sum0=delta` / 大端字 / 固定密钥索引） | **静态** + **oracle 确认**（IV 加密结果逐字节吻合；另 3 种参数组合都不吻合） |
| 密钥位置与取值 `.rodata 0x44271`（手机）/`0x1EA84`（TV） | **静态** + 运行时寄存器跟踪 |
| 双重链接 `S_i=raw^C_{i-1}`、`C_i=TEA(S_i)^S_{i-1}` | **静态** + **单步跟踪 S/prev 缓冲确认** |
| 随机前缀是 `pad+3` 字节、首字节低 3 位存 pad、`pad=6` 时会跨块 | **单步跟踪**（`pad=1/6/7` 三种路径都跟过）；**纯静态**极易读错 |
| `rand()` 语义（bionic TYPE_3）、`srand(ts)` + 4 次 `rand()%255` 混淆块 | **静态** + **差分确认**（改 ts 只影响前 8 字节解密后的值；9 次 rand 序列与 `seed(1)` 完全吻合） |
| `ss` 的 16 字符→半字节、非 hex ⇒ 0 | **oracle 逐值实测 256 次**（静态那段 NEON 手推容易错） |
| 自定义 base64 字母表顺序（`-` 在 62、`_` 在 63） | **静态**（`.rodata 0x442BA`）+ 实跑比对 |
| 长度公式 `8*ceil((plain+pad+3)/8)`、最终字符数 | **差分**（对 vid/guid/platform/ver 做长度扫描后拟合）+ 单步确认 |
| `encrypt_ver` 不影响手机版输出（只影响 TV 版） | **差分**（`2.0/4.1/4.2/5.1` 输出完全相同；空串只因为长度变了才改变输出） |
| TV 腿的整体布局 | **未确认**（见 §7） |

---

## 9. 边界与已知差异（诚实清单）

1. **`ck_version()`**：任务书要求返回 `"ckey.5104.5.1.002"`，`ckey_pure` 照做；
   注意 `ckey_native.ck_version()` 指的是 **arm32/TV** 库，返回 `ckey.42.2.2.1`。
   两者语义不同，这里以任务书为准，已在 docstring 注明。
2. **`ts<=0`**：原生对 `x3<=0` 直接返回空，`ckey_native.make_ckey_phone` 把它变成
   `ValueError("ts 必须为正（原生对 x3<=0 直接返回空）")`。`ckey_pure` **抛同样的 ValueError、同样的文案**，
   便于直接替换 import。`tools/_ckey_vectors.json` 里那条 `ts=0` 用例（`out=null`）因此判为「都异常」= 等价。
3. **`reseed`**：默认 `True`，每次把全局 PRNG 复位到 `seed`（原生是 1）⇒ 同输入同输出。
   `reseed=False` 时纯 Python 版也沿用全局 PRNG 状态（先取 `pad+3` 个、再 `srand(ts)`+4 个），
   实测与 native 连续调用**完全一致**。
4. **`seed` 参数**：`ckey_pure` 额外暴露 `seed=`，只影响随机前缀（native 固定 1）。
   想让纯 Python 版与 native 一致就用默认值。
5. **超长输入**：native 的 jstring→栈缓冲拷到 `0x100`/`0x80` 字节为止（`0xC..` 那段没有边界检查），
   `ckey_pure` 按完整字符串拼（不截断）。实测 ≤100 字符全部一致；>0x80 的 qimei/ss
   属于 native 自己的未定义行为，不作等价承诺。
6. **`mode > 10`**：原生 `cmp w28,#0xa; b.le`，超过就返回 `-1`（无输出）。
   `ckey_pure.build_phone_plaintext` 抛 `CKeyError`。
7. **TV 腿**：未实现（§7）。
8. **`verify_ckey()` 的时间戳上限**：记录里 `ts` 只存**低 32 位**，`ts >= 2**32` 的 ckey
   无法还原原值（窗口校验必然失败）。这是 ckey 格式本身的限制；`make_ckey_phone` 对
   `ts >= 2**32` 仍能生成（与 native 逐字节一致），只是事后无法反推出完整时间戳。
9. **`verify_ckey()` 只覆盖手机腿**：TV 形态（`--01` 前缀）目前直接返回 `None`
   （`b64_dec` 遇到 `-` 之外的 `--01` 前缀会失败/结构不符），不会误判为合法。

---

## 11. `verify_ckey()`：生成路径的严格逆运算

replica 的 `/getvinfo` mock 需要像真服务端那样**校验** ckey，所以 `ckey_pure` 追加了：

```python
verify_ckey(text: str, ttl: int = 300) -> dict | None
```

它完全是 `make_ckey_phone()` 的逆过程，**不碰 .so、不碰 unicorn**，只用 §0.1 的常量：

| 步骤 | 做的事 | 失败即 `None` |
|---|---|---|
| 1 | 自定义 base64 解码（字母表 `A-Za-z0-9_-`，无填充；`len%4==1` 直接拒） | 有字母表外字符 / 长度畸形 |
| 2 | 切 `记录 = prefix(8) \|\| 密文 \|\| BE32(校验)`，密文长度必须是 8 的正整数倍且 ≥8 | 长度不对 |
| 3 | 校验混淆块自反关系 `prefix[4+i] == prefix[i] ^ (0x6A,0x66,0x10,0xFE)` | 前 8 字节被改 |
| 4 | 反推 `S_i = D(C_i ^ S_{i-1})`、`raw_i = S_i ^ C_{i-1}` | 解密结构异常 |
| 5 | `pad = raw[0] & 7`，明文起点 = `pad+3`，用明文首个 `BE16` 取明文长 | 越界 |
| 6 | 自洽性：`pad == (-(明文长+2)) % 8`；明文后的填充必须全 0 | 不一致 |
| 7 | 记录校验 `BE32` == `_record_hash(明文)` | 篡改 / 截断 / 伪造 |
| 8 | 明文结构：`BE16 长度` == 实际-2、魔数 == `0x4DB92F9A`、字段链刚好用完、UTF-8 合法 | 结构不符 |
| 9 | `ts` 落在 `[now-ttl, now+ttl]` | 过期 |

返回：

```python
{"guid", "vid", "platform", "qimei", "encrypt_ver", "ts", "ints", "ints_mask",
 "int_a", "int_c", "int_b", "hash_a", "hash_b", "hash_serial", "ss", "token",
 "state", "plain_len",
 "version": "ckey.5104.5.1.002",   # 与 security.make_ckey 的 "v" 同义
 "ckey_version", "now", "ttl", "age", "digest", "cipher_len", "key_len"}
```

要点：

* **`ck_version()` 语义**：返回 `"ckey.5104.5.1.002"`（任务书要求）；`version` 字段同值。
  记录里的「协议版本」在 `encrypt_ver` 里（`2.0`/`4.2`/`5.1` …）。
* **`ts` 只存低 32 位**：`ts >= 2**32` 的 ckey 无法还原出原值，窗口校验会失败 —— 这是格式限制，
  已在 docstring 写明；测试里请用 `< 2**32` 的时间戳。
* **不是自产自销**：`tools/ckey_pure_verify.py --verify` 会拿 **native 直出**的 20 组 ckey 去解包，
  实测 20/20 能还原出原始 guid/vid/platform/ts，证明它是真算法的逆而不是自家编码的逆。
* **旧 JSON 形态不受影响**：`security.verify_ckey()` 先试本函数，返回 `None` 才回落到 HMAC-JSON 分支
  （实测 `security.make_ckey()` 的老格式仍能通过）。

回环自检（`--verify N`，已并入默认运行）：

1. `make_ckey_phone(...)` → `verify_ckey()` 取回的 `guid/vid/platform/ts/encrypt_ver` 必须**完全相同**；
2. 在 4 个位置各改 1 个字符 → 必须 `None`；
3. 截断 3 字符 → 必须 `None`；
4. `ts = now-3600`（超 300s 窗口）→ 必须 `None`；
5. 空串 / `"!!!"` → 必须 `None`；
6. native 直出的 20 组 → 必须全部解包成功。

实测：`[verify] verify_ckey 回环自检 100 组` + `[verify] native 产物解包: 20/20 通过`，
合计与前面的 vectors/oracle/fuzz 一起 **572/572** 全绿。

---

## 11. 如何验证

```powershell
cd D:\NET\ai\media-service
# 默认：51 条离线向量 + 200 组随机对拍 native + 200 组 pure 自检
#       + 100 组 verify_ckey 回环 + TV 腿声明检查
python tools\ckey_pure_verify.py

# 只跑离线向量（不需要 unicorn）
python tools\ckey_pure_verify.py --vectors

# 只跑 verify_ckey 回环（不需要 unicorn）
python tools\ckey_pure_verify.py --verify 200

# 加大随机量
python tools\ckey_pure_verify.py --oracle 500 --fuzz 500 --verify 200 --seed 12345
```

判定：逐字节完全相同才算过；任何一条不等打印差异并 `sys.exit(1)`。

本轮实测（Windows / Python 3.12.7 / capstone 5.0.7 / unicorn 2.1.4）：

```
== 总计: 572/572 等价 (100.00%)
  vectors  [OK] 通过
  oracle   [OK] 通过
  fuzz     [OK] 通过
  verify   [OK] 通过
  tv       [OK] 通过
```

另外单独跑过两轮更大规模的对拍（脚本内联、未随仓库交付）：

* 覆盖式 + 随机 163 组（guid 8 种 × vid 12 种、platform 9 种、ver 6 种、ts 10 种）：**163/163 一致**；
* 覆盖式 + 随机 382 组（再加 `ss` 8/16/非 hex、`ints`/`mode`/`int_a/b/c`/`qimei` 扰动）：**382/382 一致**；
* `reseed=False` 连跑 3 次：与 native 的递进结果**一致**；
* `--oracle 500 --fuzz 500`：**1051/1051 一致**。

集成侧（lead 写的门面/安全层）也已实测：

```python
from server import ckey_pure as cp, ckey as facade, security
ts = int(time.time())
k = cp.make_ckey_phone("a6a6…ce4b", "q4100dpkd26", "10303", ts=ts, encrypt_ver="2.0")
facade.verify_ckey(k)      # -> dict（走 ckey_pure.verify_ckey）
security.verify_ckey(k)    # -> dict（真算法分支命中）
security.verify_ckey(k[:-2] + "AA")   # -> None（篡改被拒）
security.make_ckey(...)               # -> 旧 HMAC-JSON 形态，仍能被回退分支接受
```
