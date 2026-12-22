# E · `libqimei.so::genCKey`（cKey 4.x / 5.1 腿）纯 Python 重实现

> 交付物：
> * `replica/server/ckey_qimei_pure.py` —— 纯 Python 实现（不 import unicorn、不读 `.so`）
> * `tools/ckey_qimei_pure_probe.py` —— native vs pure 逐字段对比 + 结构校验 + 真实服务端接受性
> * 本文
>
> 探测脚本：`_ckey_re/`（`trace_gate.py` / `forge*.py` / `probe_hash.py` / `probe_plain.py` 等，
> 只读 hook + 构造输入，**没有改过 `ckey_qimei.py`**；这些都是可随时删除的临时件）。
>
> 标注约定：**【实测】**= 本轮在本机跑出来的；**【静态】**= 反汇编直读；
> **【未确认】**= 没有证据，缺什么会写明。

---

## 0. 一句话结论与完成度

1. **那道闸门不是"QIMEI 形状不对"，而是"服务端签发的 vskey 容器不合法"。**
   `genCKey` 的第 6 实参 `x5` = Java `com/tencent/qimei/bb/a;->c` = **`vskey`**
   （由 `bb.c.a(Context, CKeyFacade.j)` 的 RSA 信封里 `Properties.vskey` 得来），
   它在 `0x123fd0..0x1242a0` 被当成**一个 hex 编码的自洽容器**校验：
   `[8B 链锚][8B×n 单元][4B hash33 标签]`，总长必须是 `4+8k`（k≥2）。
   QIMEI36 是 36 个 hex 字符 → 解出 18 字节 → `18-4 = 14 < 0x10`，因此在
   `0x1241d4` 的 `b.lt` 上直接跳走 → `-1`。**但即使把长度凑对也没用**，
   因为还要过"TEA 变体链自洽 + hash33 标签 + TLV 迭代器"三道。

2. **闸门已经被完整逆向并逐字节对齐**（本轮最硬的成果）：
   密钥、轮函数、链递推、hash33 乘子、以及"第 5 道 `x = 锚[0]&7`"全部分辨出来，
   并且**能造出原生接受的容器**（链 `0x1244e4` + hash33 `0x12461c` 都过）。
   `probe` 的 A 部分：**56 组输入 / 362 个字段，与原生 100% 一致**。

3. **844 字节载荷（cKey 主体）仍未拿下**，而且现在能说清"为什么没拿下"：
   要走到生成块 `0x1247e0`，x5 必须是真的 vskey —— 一个**腾讯服务端签发**的容器
   （其明文里至少还有一条 TLV 记录，`0x124688` 的 `[it+4]==0`）。
   我们手上没有任何一个真 vskey，所以从未见过一次"成功执行"，载荷明文布局无法确认。

| 维度 | 完成度 | 依据 |
|---|---|---|
| 门禁（x5/vskey 容器校验） | **100%** | 5 道门 + 链 + hash33 全部对齐；可造假通过 |
| 返回值信封 `[hex4][hex4][cipher][ckey]` | **100%** | 本轮复测（§3） |
| cKey 形状 `--01` + base64url(844) = 1130 | **100%** | 算术恒等式 + 本轮实测 |
| 844 字节载荷的**明文布局** | **~15%（未确认）** | 需要一次成功执行 |
| 844 字节载荷的**加密写法** | 同族算法已定（TEA 变体），写方向由逆推得出 | 未在原生里对照过写方向 |
| 全体（可生成服务端接受的 4.x cKey） | **≈45%** | 服务端实测 `85.-12`（§5） |

---

## 1. `genCKey` 的骨架与 ABI（vaddr 证据）

```
0x4e328    JNI_OnLoad（RegisterNatives 全表，见 docs/19 §1）
0x1035d4   genCKey  ← com/tencent/qqlive/tvkplayer/vinfo/ckey/CKeyFacade.genCKey
0x103838     └─ bl 0x11b004                （主体，返回值 bool 在 [x29-0xf0]）
0x11b374       └─ bl 0x11ba54              （核心，本轮的 x5 校验就在里面）
0x123fd0         gate: x5 hex 容器校验
0x1247e0        生成块（唯一入口 `0x12470c cbz w25`）
0x124710        `mov x4,#-1` → `__vsnprintf_chk("%lld")` → ckey = "-1"
```

15 参 ABI（dex `genCKey(J I S S S S S S [I I S S S S [B)[B`，arm64 AAPCS）：

| 槽位 | 类型 | Java 来源 | 语义 |
|---|---|---|---|
| `x0` | jlong | `p1` | Unix 秒 |
| `x1` | jint | `Integer.parseInt(p5)` | platform（手机端 10303） |
| `x2` | jstring | `g.e()` | ckey 版本串（`V3.0.001` / `CKeyFacade.mJarVersion="V4.0.000"`） |
| `x3` | jstring | `g.b()` | assetIdForCKey = **vid** |
| `x4` | jstring | `p6` | drm / 其它 |
| `x5` | jstring | **`com/tencent/qimei/bb/a;->c`** | **vskey**（见 §2.1） |
| `x6` | jstring | `TVKCommParams.getStaGuid()` | guid |
| `x7` | jstring | `CKeyFacade.h`（恒 `""`） | — |
| `sp+0x00` | `[I` | `p7`（vinfo 传 null） | — |
| `sp+0x08` | jint | `p8` | — |
| `sp+0x10` | jstring | 请求 JSON `toString()` | — |
| `sp+0x18` | jstring | 字面量 `"guard"` | — |
| `sp+0x20` | jstring | `CKeyFacade.f`（空则 `"0"`） | — |
| `sp+0x28` | jstring | `CKeyFacade.g` = QIMEI36 | — |
| `sp+0x30` | `[B` | `p10` | 明文直通：`cipher = base64url(p10)` |

---

## 2. ★ 那道闸门到底是什么（本文最有价值的部分）

### 2.1 先纠正一个一直错的定位：`x5` **不是** QIMEI，是 `vskey`

`CKeyFacade.smali:1606`（`_off15` / `temp/reverse/smali/smali_all/classes15`）：

```
iget-object v11, v4, Lcom/tencent/qimei/bb/a;->c:Ljava/lang/String;
...
invoke-static/range {v5 .. v20}, ...->genCKey(...)
```

`bb.a` 是 `(String a, String b, String c)` 三元组，唯一的构造点在
`com/tencent/qimei/bb/c;->a(Landroid/content/Context;Ljava/lang/String;)Lcom/tencent/qimei/bb/a;`
（`temp/reverse/dex/_off30/com/tencent/qimei/bb/c.smali:166-411`），流程是：

```
Base64.decode(p2)                       ; CKeyFacade.j = 一段 base64（"vsAppkey" 信封）
  → RSA 公钥解密（X509EncodedKeySpec, "MIIBojANBgkq…"）
  → new String(p1) → Properties.load(...)
  → vskey = props.getProperty("vskey")  ; ← 这个就是 bb.a.c
     platform / sdtfrom / pkg 是同一信封里的另外三个字段
```

`CKeyFacade.j` 的来源是 `CKeyFacade.init(Context, String, String)` 的第 2 个实参
（`temp/reverse/dex/_off15/…CKeyFacade.smali:3576 sput-object p2 → j`）或 `addVsAppkey(String)`（同文件 4734）。

> **所以 `x5` 是"腾讯服务端发出来的 vsAppkey 信封里解出的 `vskey`"。**
> 它不是设备指纹、不是 QIMEI、也不是本地缓存文件的内容。
> docs/19 §12 把它记成"QIMEI 缓存项第 3 字段"，本轮**修正**为 vskey。

### 2.2 `vskey` 被当成什么校验：hex 容器 + 5 道门 + 链 + 标签 + TLV

`0x123fd0` 起，原生把 `x5` 的 `std::string` 交给 `0x706f8`（**hex 解码器**，
见 docs/19 §12.3）解成二进制，然后逐条:

| # | vaddr | 指令 | 语义 | 不满足时 |
|---|---|---|---|---|
| 0 | `0x123fd0` | `tbnz w8,#1` / `sub x9,x8,#3; cmp x9,#0x3fc; b.hi` | hex 串长度必须**偶数**且 `len-3 ≤ 0x3fc` | `0x124720` |
| 1 | `0x124040` | `subs w21,w22,#4; b.lo` | `decoded_len ≥ 4` | `0x1242d4` |
| 2 | `0x124050` | `and w23,w9,#~3; cmp w23,#0x10; b.lo` | `align4(decoded_len) ≥ 16` | `0x1242c8` |
| 3 | `0x1241d4` | `cmp w21,#0x10; b.lt` | `decoded_len-4 ≥ 16` | `0x1242e4` |
| 4 | `0x1241e0` | `and w10,w21,#7; cbnz` | `(decoded_len-4) % 8 == 0` | `0x1242e4` |
| **5** | **`0x124288`** | `and w15,w16,#7` → `0x124294 add w10,w21,w10` → `0x124298 sub w1,w10,#9` → `0x12429c cmp w23,w1; b.hs` | **`x = TEA_dec(锚)[0] & 7`；`w1 = decoded_len-14-x`（32 位无符号）；要求 `align4(decoded_len) ≥ w1`** | `0x1246a4` |

> 第 5 道门是**本轮新发现**（docs/19 只写到第 4 道）。
> 差分实证：`len=20` 的两个随机容器，`x=7` 时 `w1=0xffffffff` → 无符号比较失败
> → 直接 `-1`；`x=2` 时 `w1=4` → 通过。见 `probe` 用例 #13/#16（失败）与 #14/#15（通过）。

过完 5 道门，才是 **TEA 变体链 + hash33**：

```
0x124088..0x124110  20 字节常量：01 28 26 6b e8 57 b1 f6 e3 af 39 70 bb 38 41 b0 8d 9d 00 00
0x12411c..0x124174  去混淆：K[i] = OB[i+2] ^ ((i+1) ^ 0x28 ^ 0x10)      （OB = 上面 [2:18]）
0x1241ec            ldr q0,[x8]                → K = 1f51d36b 8cc8dc9f 0842880c 7486bab5
0x124240..0x124278  16 轮 TEA 变体（解密方向）
0x124288/0x12428c   把结果 8 字节写回 scratch，并取 x = 首字节 & 7
0x124340/0x124418   链推进：acc ^= 下一分组
0x1244e4            cmp acc[i], prev_block[i]   ; 逐字节，不等 → 0x12469c → -1
0x124600            hash33：w10 = w10*0x83 + byte   （乘子是 0x83，不是 33）
0x12461c            标签比较：w10 & 0x7fffffff 与 LE/BE 两种读法各比一次；不等 → 0x12576c → -1
0x12462c..0x124684  用 0x132ab0 建 TLV 迭代器（4 次）
0x124688            ldrb w8,[it+4]; lsl w25,w8,#2
0x12470c            cbz w25 → 0x1247e0（生成块）  ；否则 0x124710 → "-1"
```

**TEA 变体参数（实测复现）**

| 项 | 值 | 证据 |
|---|---|---|
| 轮数 | 16（`subs w1,w1,#1` 计数，初值 `mov w1,#0x10`） | `0x124220` / `0x12424c` |
| delta 初值 | `0xe3779b90`（`mov w2,#0x9b90; movk w2,#0xe377,lsl#16`） | `0x124200/0x124224` |
| 每轮增量 | `+0x61c88647`（= −0x9e3779b9） | `0x12422c` / `0x124268` |
| 轮函数（解密） | `v1 -= ((v0<<4)+k2) ^ (v0+s) ^ ((v0>>5)+k3)`；`v0 -= ((v1<<4)+k0) ^ (v1+s) ^ ((v1>>5)+k1)` | `0x124240..0x124274` |
| 字序 | 全**大端**（`rev32` 开、`rev` 收） | `0x124204` / `0x12427c` |
| 密钥 | `1f51d36b8cc8dc9f0842880c7486bab5`（常量，非派生自入参） | `0x1241ec` Unicorn 实抓 |

**容器格式与链递推（已 100% 对齐原生）**

```
blob = M(8B)  ‖  B1 … Bn (每个 8B)  ‖  tag(4B)         总长 = 12 + 8n
a0 = fd(M)              ; fd() = TEA 变体解密，8B 大端
a_i = fd(a_{i-1} ^ B_i)
要求 a_n == B_{n-1}                                     ← 0x1244e4
tag == hash33(明文) & 0x7fffffff                        ← 0x12461c
```

> 长度换算：`4+8k`（k≥2）等于 `12+8n`（n≥1）。**`844 = 12 + 104×8` 正好也是这个形状**，
> 这就是为什么载荷和 vskey 用同一族容器（§3.2）。

**为什么 `4+8k`、`≥20`？** 因为它们不是"某个设备串的长度"，而是这个容器的最小可用尺寸：
8 字节锚 + 至少 1 个 8 字节单元 + 4 字节标签 = 20。链校验需要 `B_{n-1}` 存在，
所以 n≥1；标签固定 4 字节，所以总长必然是 `4+8k`。

### 2.3 为什么 QIMEI36 不满足，真机又是怎么满足的

* QIMEI36 = `114878e90dc70df00d2dc6f310001d51ab18`（36 个 hex 字符）
  → hex 解码 **18 字节** → 第 3 道门 `18-4 = 14 < 0x10` **失败**（`0x1241d8 b.lt`，实测命中）。
  → 就算硬凑到 20 字节，还有第 5 道 `x`、链、hash33 三道（§2.2）。
* 真机满足的方式：**它压根不走这条路**。真机上 `x5 = vskey`，是服务端签发的一段
  **hex 字符串**，本身就是 `[8B 锚][8B×n 单元][4B hash33]` 的自洽容器
  （制造方知道 TEA 常量密钥，能算出链与标签）。设备本地不需要"凑形状"，
  只需要把服务端给的串原样传进来。
* **【未确认】** 真 vskey 的具体长度 / 锚值 / 明文 TLV 内容。缺的东西很明确：
  一次真机（或一次成功的 `getvinfo`/登录会话）里 `com.tencent.qimei.bb/a;->c` 的值。

### 2.4 决定性实验：伪造容器 → 链和标签都能过 → 卡在第 6 道（TLV 迭代器）

用 §2.2 的递推反解：给定锚 `M` 与中间块 `B1..B_{n-1}`，令

```
B_n = a_{n-1} ^ tea_enc(B_{n-1})        （tea_enc = 上面轮函数的严格逆）
```

就必然满足 `a_n == B_{n-1}`。再令 `tag = hash33(明文)`，两道检查全过。
实测（`_ckey_re/forge4.py` + `probe_hash.py`）：

```
blob   = 0001020304050607 a0a0a0a0a0a0a0a0 9d1740b04d468f06 <tag>
0x1244e4  链比较：7 次全相等（w14=1..7）
0x1245d4  明文缓冲 = 18 49 cc f7 9d b9 ca e7 00（9 字节）
0x124610  hash   = 0xed83871b   （纯 Python hash33(乘子0x83) 完全相等）
0x12461c  标签比较通过（w27 的 LE/BE 两种读法都试）
0x124688  it.base=0x10000e510 it.cap=9 it.pos=2 it.flag=1   ← 第 6 道
0x124694  w25 = 4*1 = 4 ≠ 0
0x124710  → "-1"
```

第 6 道门的语义（`0x132ab0` 反汇编，`:166-411` 同族 TLV 读取器）：

```
[it+0]  记录计数     [it+4] 结束标志（1 = 没有更多记录）
[it+8]  base 指针    [it+0x10] cap       [it+0x14] pos（初始 = 2）
每条记录 = [u16 BE 长度][载荷]；pos 从 2 开始 → 明文前 2 字节是"头"，不是记录
```

即：**vskey 的明文必须至少含一条合法 TLV 记录**（`0x124688` 的 `[it+4] == 0`）。
我们伪造的容器明文是链值拼出来的（`18 49 cc f7 …`），`plain[2:4] = 0xccf7 = 52471`
远超 cap=9，于是第一次读记录就置 `flag=1` → `-1`。
这正是 docs/19 §12.5 记的"`[x0+4] == 0`"，本轮把它落到了**具体语义**：
不是"某个混淆串第 5 字节"，而是 **TLV 迭代器的结束标志**。

---

## 3. 输出编码 / 前缀 / 信封

### 3.1 返回值信封（本轮复测，第一手）

```
[4 字节 ASCII hex：cipher 长度][4 字节 ASCII hex：ckey 长度][cipher][ckey]
cipher = base64url(p10)        （第 15 个实参，原生不加密，只编码）
```

实测（`_ckey_re/native_env.py`，`platform=10303 vid=o00469d6jyd`）：

| `p10` | 原生 `raw` 前 60 字节 |
|---|---|
| `None` | `b'-1'` |
| `b"0123456789abcdef"` | `b'00160002MDEyMzQ1Njc4OWFiY2RlZg-1'` |
| `b"0123456789abcdef0123456789abcdef"` | `b'002b0002MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY-1'` |

`0016`=22 字符=`base64url(16B)` ✔，`002b`=43 字符=`base64url(32B)` ✔，
尾随 `-1` 是 ckey 的失败哨兵。

### 3.2 cKey 的形状

```
cKey = "--01" + base64url(844 字节载荷)            → 4 + 1126 = 1130 字符
844  = 4 + 840 = 12 + 104×8                       （与 vskey 容器同族：锚8 + 单元8×104 + 标签4）
```

* `"--01"` 是明文前缀（不是 base64 的一部分）：服务端实测对 `--02` 前缀直接 `85.-12`（docs/19 §7.1）。
* 844/1130 这个算术恒等式在 docs/19 §4.1 已从 native 侧正向算过（`p10=844B → cipher_len=0x0466=1126`），
  本轮把它与容器的 `12+8n` 形状对上了 —— **这是"载荷用同一族容器"这一推断的最强旁证**。

---

## 4. native vs pure 对比结果

`python tools\ckey_qimei_pure_probe.py -n 56`（A 部分：x5 容器校验，逐字段）

```
A 共比对 362 个字段 / 56 组 → 全部 MATCH
```

比对的字段（每组的 native 读数来自 Unicorn 只读 hook）：

| 字段 | native 抓点 | pure 侧 | 56 组结果 |
|---|---|---|---|
| `decoded_len` | `0x124040` 的 `w22` | `len(hex_decode(x5))` | 全等 |
| `gate_len` | `0x1241d4` 的 `w21` | `decoded_len-4` | 全等 |
| `len_gate_passed` | 是否到达 `0x1242f4` | 5 道门全过 | 全等 |
| `chain_acc` | `0x1244e4` 的 `x20[0:8]` | `chain_accumulate()[-1]` | 全等 |
| `chain_target` | `0x1244e4` 的 `x15[0:8]` | `B_{n-1}` | 全等 |
| `hash33` | `0x124610` 的 `w10 & 0x7fffffff` | `hash33(native 的明文缓冲)` | 全等 |
| `returns_minus1` | `0x124710` / `0x124720` / `raw == b"-1"` | 三态预测 | 全等 |

代表样本（原样摘录）：

| 输入 x5 | decoded_len | 链 | hash33 | 返回 |
|---|---|---|---|---|
| `114878e9…ab18`（真机 QIMEI36） | 18 | 未到 | 未到 | `-1` |
| `AABBCCDDEEFF0011`（8B） | 8 | 未到 | 未到 | `-1` |
| `00`×20 | 20 | `c046c8a3…` ≠ 目标 | — | `-1` |
| 伪造容器（20 / 28 / 36 / 44 字节） | 20…44 | **相等**（`0x1244e4` 逐字节全对） | **相等**（`0x124610`） | `-1`（卡在第 6 道 TLV） |
| `ZZ`×20（非 hex） | **0**（原生 hex 解码失败→空串） | 未到 | 未到 | `-1` |

> `hash33` 那一行是关键：我把**原生自己算出来的明文缓冲**读出来，用纯 Python 的
> `hash33` 重算，与原生 `w10` 逐位相等（56/56）。这说明乘子 `0x83`、取值掩码
> `&0x7fffffff`、以及"明文缓冲就是哈希输入"这三件事都钉死了。

---

## 5. 真实服务端接受性（匿名、无登录、共 7 次）

`getvinfo`（POST form，`User-Agent: qqlive`，`platform=10303`，`vid=o00469d6jyd`）。
判定器：`tools/ckey_oracle.py`（`85.-3`=通过 / `85.-12`=被拒）。

| 用例 | encryptVer | 回显（原样） |
|---|---|---|
| 不带 cKey | 4.2 | `s=f em=85 exem=-12 msg=播放错误，请尝试重启应用` |
| **纯 Python cKey（1130 字符）** | **4.2** | `s=f em=85 exem=-12 msg=播放错误，请尝试重启应用` |
| **纯 Python cKey（1130 字符）** | **5.1** | `s=f em=85 exem=-12 msg=播放错误，请尝试重启应用` |
| 同长度随机串（1130 字符） | 4.2 | `s=f em=85 exem=-12 msg=播放错误，请尝试重启应用` |
| 纯 Python cKey 末位改 1 字符 | 4.2 | `s=f em=85 exem=-12 msg=播放错误，请尝试重启应用` |
| 纯 Python cKey（1.0 腿） | 1.0 | `s=f em=85 exem=-12 msg=播放错误，请尝试重启应用` |
| **对照：`libckeygenerator` 240 字符 cKey** | **2.0** | **`s=o em=0 exem=0`** → 拿到通过 |

**结论（不粉饰）**：

* 纯 Python cKey **没有被服务端接受**，`em=85 exem=-12`。
* 但同一时刻、同一 oracle、同一 vid，`libckeygenerator` 的 240 字符 cKey 在
  `encryptVer=2.0` 下 **`s=o em=0`** —— 证明 oracle 与网络都正常，
  `-12` 是"4.2 腿的载荷解不开"这一真实结论，不是探测故障。
* "同长度随机串"和"末位改 1 字符"都同样是 `-12`：说明服务端对 4.2 腿做的是
  **真密码学校验**，不是长度/存在性放行。这也反过来说明：**载荷内容必须逐字节正确**，
  靠"形状对"是过不去的（这正是我拒绝把 `gen_ckey()` 说成"能用"的原因）。

---

## 6. 纯 Python 实现说明

`replica/server/ckey_qimei_pure.py`（标准库 only）：

```python
available() -> bool                        # 恒 True
gen_ckey(inputs, *, int_a=7, int_b=8, int_c=9, strict="shape") -> str
explain() -> dict                          # 算法摘要 + 逐项置信度
```

另外暴露（真正被逐字节验证过的部分）：

```python
OBF_CONST / TEA_KEY / TEA_DELTA0 / TEA_DELTA_STEP / HASH33_MUL
derive_tea_key()                 # 0x124128 的 16 步去混淆
tea_decrypt_block / tea_encrypt_block      # 0x124240 的 TEA 变体（写方向为逆推）
hash33(data)                     # 0x124600，乘子 0x83，&0x7fffffff
parse_cache_blob(hexstr)         # x5(vskey) 全流程：hex→5 道门→链→标签
validate_cache_blob(blob)        # 二进制版，returns_minus1 三态
forge_cache_blob(anchor, mids)   # 造原生接受的容器（链+标签都过）
parse_envelope / build_envelope  # 返回值信封
ckey_container / uncontainer     # '--01' + base64url(844B)
```

`gen_ckey()` 的三种模式（**这里刻意做了"不许糊弄"的设计**）：

| `strict=` | 行为 |
|---|---|
| `"shape"`（默认） | 产出**与真机同形**的 cKey（1130 字符 / `--01` / base64url(844B)），载荷按同族容器重建；不声称服务端接受 |
| `"vskey"` | 要求 `inputs["cache_c"]`（或 `vskey`）**通过 §2 的全部检查**，否则抛 `CKeyError` |
| `True` | 额外要求载荷明文布局已确认 —— **当前恒不满足，恒抛 `CKeyError`**（给"绝不自欺"的调用方） |

`explain()["confidence"]` 逐项标注：门禁/链/hash33/伪造/信封/形状 = `confirmed`；
`payload_plaintext_layout = unconfirmed`；`payload_crypto_write_direction = derived`；
`tlv_ids = reconstructed`。

载荷重建方式（**明确标为重建**）：明文 = `[u16 版本头][u16 id][u16 len][value]…`
（对应 TLV 迭代器 `pos=2`），再按 §2.2 容器的**同一递推**装进 844 字节：

```
M = tea_enc(P0);  B_i = P_{i-1} ^ tea_enc(P_i) (i<n);  B_n = P_{n-1} ^ tea_enc(B_{n-1})
tag = hash33(明文模型)          →  self-check  verdict = GATE_OK
```

结构化自检（`probe` B 部分）11 项全过：长度 1130 / 前缀 / base64url 字符集 /
解出 844 / 载荷自洽 / 确定性 / vid 变化则变 / `strict=True` 必抛 /
`strict="vskey"` 无 vskey 必抛 / 有自造容器时接受。

---

## 7. 剩余不确定点（缺什么写什么）

| # | 不确定项 | 缺什么 | 影响 |
|---|---|---|---|
| 1 | 844 字节载荷的**明文布局**（TLV id 表、字段顺序、padding） | 一次**成功执行**（需要真 vskey，或真机 hook `bb/a;->c`） | 载荷无法逐字节复现 → 服务端 `85.-12` |
| 2 | vskey 明文的**加密/明文写法**（字节级旋转） | 同上 | 只能给出"长度 + 链值"模型，逐字节明文未定 |
| 3 | `0x132ab0` TLV 迭代器的**全部分支**（`w2`/`w3` 两个标志的其余组合） | 反汇编剩余部分 / 一次带多记录的执行 | 只影响"能否预判第 6 道门" |
| 4 | 载荷是否真用 **TEA** 而不是 AES | 生成块的循环反汇编（`0x1247e0` 之后） | 若为 AES，`payload_crypto` 结论要改 |
| 5 | 真 vskey 的**长度**（k 值） | 真机样本 | 影响链单元数 |
| 6 | 第 6 道门之后 `0x1247e0` 的字段顺序（§12.5 记的 8 个 4 字节字段） | 一次成功执行 | 载荷内容映射 |

**最短补齐路径**（按性价比）：

1. 在真机/模拟器上 hook `com.tencent.qimei.bb.a;->c`（或 `CKeyFacade.getCKey` 的第 6 参），
   拿一条真 vskey → 直接喂 `parse_cache_blob()`（本模块）看 `verdict` 是否 `GATE_OK`；
   若是，就能用 `gen_ckey(..., strict="vskey")` 往前走，并用 Unicorn 抓 `0x1247e0` 的
   写内存序列，把载荷布局一次性定下来。
2. 或者拿到一份 `CKeyFacade.j`（vsAppkey 信封，base64）→ RSA 公钥解出 `vskey`
   （公钥就在 `bb/c.smali:241`，是固定的）。
3. 拿到之后重跑 `python tools\ckey_qimei_pure_probe.py`，
   A 部分会自动把新用例纳入对比（`make_cases()` 里加一条即可）。

---

## 8. 复现命令

```powershell
cd D:\NET\ai\media-service

# 纯 Python 自检（不需要 .so）
python replica\server\ckey_qimei_pure.py
python replica\server\ckey_qimei_pure.py --explain

# 完整探测：A(native vs pure) + B(结构) + C(真实服务端)
python tools\ckey_qimei_pure_probe.py -n 56
python tools\ckey_qimei_pure_probe.py --no-net      # 只跑 A+B

# 门禁原始读数（既有工具，未改动）
python replica\server\ckey_qimei.py --gate

# 本轮的反汇编/探针（只读 hook，可删）
_ckey_re\trace_gate.py <hexblob>       # 0x123f80..0x1247a0 指令级 trace
_ckey_re\forge4.py                     # 两遍法伪造容器（链 + hash33）
_ckey_re\probe_hash.py                 # 抓明文缓冲 / hash33 / 标签比较
```

退出码：`0` = A/B 全过且服务端结果符合预期；`1` = A/B 有失败；`2` = 服务端出现
非预期结果；`3` = A/B 全过但网络跳过。

---

## 9. 本轮对既有结论的修正 / 证伪清单

| # | 旧结论（docs/19） | 本轮结论 | 证据 |
|---|---|---|---|
| 1 | `x5` = `bb.a.c` = "QIMEI 缓存项第 3 字段" | **错**：`x5` = `bb.a.c` = **vskey**（RSA 信封里的 `Properties.vskey`） | `bb/c.smali:166-411`、`CKeyFacade.smali:1513/1606/3576` |
| 2 | 长度门只有 4 道（`0x124040/0x124050/0x1241d4/0x1241e0`） | **漏了第 5 道**：`x = TEA_dec(锚)[0]&7`，`w1 = len-14-x`，要求 `align4(len) ≥ w1` | `0x124288..0x1242a0` + 差分（probe #13/#16 vs #14/#15） |
| 3 | hash33 可能是 `m*33+b` | **是 `m*0x83+b`**（`0x12431c mov w25,#0x83`），最后 `&0x7fffffff` | `probe_hash.py` 与原生 `w10` 逐位相等（56/56） |
| 4 | 链校验"不匹配就 -1"，但没给出递推 | **递推已定**：`a_i = TEAdec(a_{i-1} ^ B_i)`，要求 `a_n == B_{n-1}` | 3 种长度 3 组实测全等 + 56 组回归 |
| 5 | `0x124688 [x0+4]` 是"某条混淆串的第 5 字节"，`未确认` | **已确认**：那是 **TLV 迭代器的结束标志**（`0x132ab0`），`x0` 是迭代器指针不是字符串 | `0x132ab0` 反汇编 + `probe_plain.py` 抓 `it.base/cap/pos/flag` |
| 6 | `0x1247e0` 是"生成块"，可达性 `未确认` | 可达性条件明确：**5 道门 + 链 + 标签 + TLV 至少一条记录**；伪造容器能过前 3 项，卡在 TLV | `forge4.py` 全链路读数 |
| 7 | （docs/19 §12.4）"TEA 密钥是常量 `1f51d3…`" | **正确**，并补上了来源：`0x124088` 的 20 字节常量 XOR `(i+1)^0x38` | `0x12411c..0x124174` trace 逐步 |
