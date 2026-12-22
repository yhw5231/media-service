# 19 · vinfo cKey 的 `libqimei.so:genCKey` 复刻（Unicorn 指令级模拟）

> 目标：**纯 Python（Unicorn，不需要真机/不需要签名）** 算出 vinfo 需要的 cKey。
> 判定标准：`tools/ckey_oracle.verify(ckey, platform, vid)` 返回 `PASS`（服务端 `em=85 exem=-3`）。
>
> 本文只写**有实测证据**的结论；推测一律标「未确认」。
> 配套代码：`replica/server/ckey_qimei.py`、`tools/ckey_oracle.py`。

---

## 0. 一句话结论

`vinfo` 的 `cKey` 确实是 **`libqimei.so` 的 `genCKey`（vaddr `0x1035d4`）** 算出来的，
不是 `libckeygenerator.so`（那是埋点上报的 `com.tencent.qqlive.ck.CKeyFacade`，干扰项）。

本轮把 `genCKey` 在 Unicorn 里**从头跑到正常返回**，并且**首次实测确定了返回值结构**：

```
genCKey 返回 = [4 字节 ASCII hex：cipher 长度][4 字节 ASCII hex：ckey 长度][cipher][ckey]
```

- `cipher` = `base64url(第 15 个实参 [B)`（实测：传 16 字节得 `0016` + 22 字符 base64url）
- `ckey`   = 真正的 cKey 文本（真机上形如 `--01` + base64url(844B) = **1130 字符**）

**当前没有做到 PASS。** `ckey` 那一半现在固定返回错误哨兵 `-1`，
根因是 `genCKey` 内部的 **QIMEI/设备指纹子系统没有建立状态**（详见 §5），
不是签名、不是 AES 密钥、也不是 base64（这些都是对的，见 §4 的实测）。

本轮第二个确定性成果是一个**算术恒等式**（§4.1）：

```
1130(真机 cKey 长度) == 4 + 1126 == len("--01") + len(base64url(844 字节))
```

它把「目标」量化了：**要产出的就是 `"--01" + base64url(844 字节密文)`**，
其中 `844 = 12 + 52×16`（12 字节头 + 52 个 AES 分组）。
任何候选实现先过这一关（长度 + 前缀 + 分组对齐），再谈 oracle。

> **第 4 轮更新（详见 §12）**：`-1` 的**真实关卡**已钉到一条具体输入上 ——
> `genCKey` 第 6 实参 `x5`（Java `com/tencent/qimei/bb/a;->c`）必须是 hex 串，
> **hex 解码后长度 = `4+8k` 且 ≥ 20 字节**。QIMEI36（36 hex → 18 字节）形状就不对，
> 于是 `0x1241d8 b.lt` 在自然执行流里直接跳走 → `-1`。
> 复现：`python replica\server\ckey_qimei.py --gate`。

---

## 1. 定案：到底哪个 so（实测 `RegisterNatives` 全表）

`libqimei.so` 只导出 `JNI_OnLoad`（`0x4e328`），所有 Java native 都靠
`RegisterNatives` 动态注册。在 Unicorn 里跑完 `JNI_OnLoad` 后抓到的**完整注册表**
（地址均为文件内 vaddr，库按 vaddr 映射，base=0）：

| Java 类 | native 方法 | 地址 | 签名 |
|---|---|---|---|
| `com/tencent/qqlive/tvkplayer/vinfo/ckey/CKeyFacade` | **`genCKey`** | **`0x1035d4`** | `(JILjava/lang/String;×6[IILjava/lang/String;×4[B)[B` |
| 同上 | `ckeyMoudleInit` | `0x1033bc` | `(Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;Landroid/content/Context;)V` |
| 同上 | `getCKeyVersion` | `0x1033a8` | `()Ljava/lang/String;` |
| 同上 | `getSignature` | `0x1033c0` | `(Ljava/lang/String;J)[B` |
| 同上 | `taskEncrypt` | `0x103b24` | `(S,S,S,S,JIIIII,S)Ljava/lang/String;` |
| 同上 | `addVskey` | `0x10450c` | `(Ljava/lang/String;)I` |
| 同上 | `l` / `d` / `e` / `k` / `s_sec` / `nd` | `0x104584` / `0x104c18` / `0x104c20` / `0x113218` / `0x113290` / `0x113298` | — |
| `com/tencent/startrail/SecCipher` | `codec` / `dos` / `energy` / `getByte` | `0x1592e0` / `0x15b138` / `0x15ae90` / `0x15afe4` | — |
| `com/tencent/qimei/codez/jni/X` | `i` `lk` `nd` `r` `ti` `uk` `v` | `0x16fc70` `0x1707e0` `0x175958` `0x16feb8` `0x175598` `0x16ffbc` `0x16ffb8` | — |
| `com/tencent/qimei/uin/U` | `a` `b` `bi` `d` `e` `m` `n` `n2` `o` `p` `r` `r4` `s` `u` `uf` `w` `x` `y` `z` `z2` | `0xd0a20` … `0xd2760` | 见 `python replica/server/ckey_qimei.py --onload` |

复现命令：

```powershell
cd D:\NET\ai\media-service
python replica\server\ckey_qimei.py --onload
```

这与状态报告 §1 的结论一致，且现在可以**一条命令复现**（不再依赖旧日志）。

---

## 2. `genCKey` 的 15 参 ABI（按 smali 逐条 `move` 还原，**修正状态报告 §2 的两处**）

来源：`temp/reverse/dex/_off15/com/tencent/qqlive/tvkplayer/vinfo/ckey/CKeyFacade.smali:1428-1638`
（`getCKey(String;J;String;String;String;String;[IIString;[B)[B` 的
`invoke-static/range {v5 .. v20}`）＋ `temp/reverse/dex/_off15/.../vinfo/common/f.smali:81-161`（调用点）。

dex 声明：`genCKey(J I S S S S S S [I I S S S S [B)[B`
arm64 AAPCS：前 8 个走 `x0..x7`，其余从调用者 `sp+0` 起每 8 字节一槽。

| 槽位 | 类型 | Java 实参来源 | 语义 |
|---|---|---|---|
| `x0`  | `jlong`   | `p1`（time） | Unix 秒 |
| `x1`  | `jint`    | `Integer.parseInt(p5)` | **platform**（手机端 `10303`） |
| `x2`  | `jstring` | `p4 = g.e()` | ckey 版本串 |
| `x3`  | `jstring` | `p3 = g.b()` | **assetIdForCKey = vid** |
| `x4`  | `jstring` | `p6 = g.d()` | drm / 其它 |
| `x5`  | `jstring` | `bb.a.c`（QIMEI 缓存项第 3 字段） | 未确认语义 |
| `x6`  | `jstring` | `p0 = TVKCommParams.getStaGuid()` | guid |
| `x7`  | `jstring` | `CKeyFacade.h`（恒 `""`） | — |
| `sp+0x00` | `[I`      | `p7`（vinfo 传 `null`） | — |
| `sp+0x08` | `jint`    | `p8`（vinfo 传 `0`） | — |
| `sp+0x10` | `jstring` | `p9` = 请求 `JSONObject.toString()` | — |
| `sp+0x18` | `jstring` | 字面量 **`"guard"`** | — |
| `sp+0x20` | `jstring` | `CKeyFacade.f`（空则 `"0"`） | — |
| `sp+0x28` | `jstring` | **`CKeyFacade.g` = QIMEI36** | — |
| `sp+0x30` | `[B`      | `p10` = `vinfo/common/f.a(g,J,[B)` 的第 3 个参数 | 明文/密文输入 |

### 两处对状态报告的修正（本轮实证）

1. **`sp+0x20` 与 `sp+0x28` 的 `f` / `g` 顺序被报告写反了。**
   smali 明确是 `v18 = f（空则 "0"）` → 第 13 个实参，`v19 = g（QIMEI）` → 第 14 个实参
   （`CKeyFacade.smali:1592-1613`）。报告 §2 的 #13/#14 是反的。
2. **`x2`/`x3` 的来源是 `g.e()` / `g.b()`，不是「p4 / p3 无名」**；
   由 `f.smali:208-212 / 191-195` 的日志拼接可以看出
   `g.b()` 被打印成 `assetIdForCKey`（即 vid），`g.c()` 是 `platform`，`g.e()` 是
   `GenCkey version`。也就是说 **vid 进的是 `x3`，不是 `x6`**。

> 这两个修正都不改变「`-1`」的结果（§5 的差分实验已覆盖），但对接手者是必要的。

---

## 3. `ckeyMoudleInit` 的真实签名与调用者

- native 签名（实测）：`(Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;Landroid/content/Context;)V`
  —— 是 **3 个字符串 + 1 个 Context**，不是 1 个。
- 调用者：`CKeyFacade$d.run()`（`temp/reverse/smali/smalitv3/.../CKeyFacade$d.smali:41-171`）
  ```
  CKeyFacade.a(g, j, l, k)  →  ckeyMoudleInit(String,String,String,Context)
  ```
  其中 `g = CKeyFacade.g`（QIMEI36）、`j = CKeyFacade.j`（appId）、
  `l = CKeyFacade.l`、`k = CKeyFacade.k`（Context）。
  失败时打 `"ckeyMoudleInit failed!"`（`:81`）。
- 它被 `qimei/v/a;->a(Runnable)` 丢到**后台线程**执行 —— 所以真机上它是异步的。

`CKeyFacade.setQ36(String)` / `setInnerQ36(String)` **是纯 Java setter**
（`CKeyFacade.smali:5190-5240`），只写 `CKeyFacade.f` / `CKeyFacade.g` 静态字段，
**没有任何 native 调用**。所以「只把 qimei 通过 setQ36 灌进去就能出 ckey」这条路
**不成立**（本轮已用等价方式验证：把 QIMEI 直接放进第 14 个实参，结果仍是 `-1`）。

---

## 4. 返回值结构（本轮首次实测确定）

这是本轮最有价值的确定性成果，**可以用来校验任何后续实现**。

给 `genCKey` 传一个 32 字节的第 15 参 `[B`：

```
argv[15] = b"0123456789abcdef0123456789abcdef"
返回值   = b'002b0002MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlh...'
              ^^^^ ^^^^  ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^  ^^
              0x2b 0x02  base64url(p10)（43 字符）            "-1"
              cipher_len  ckey_len                          ckey（错误哨兵）
```

- `cipher_len = 0x2b = 43` ，而 `base64url(32 字节)` 正好 43 字符 → **`cipher = base64url(p10)`**
- 传 16 字节时得到 `0016` + `MDEyMzQ1Njc4OWFiY2RlZg`（= base64url(`"0123456789abcdef"`)，22 字符）
- `ckey_len = 2`，`ckey = "-1"`

Java 侧 `CKeyFacade.getCKeyWithData`（`CKeyFacade.smali:1672-1803`）正是按这个结构切的：

```java
if (ret.length < 4) return 空;
clen = parseInt(ascii(ret[0:4]), 16);      // cipher 长度
klen = parseInt(ascii(ret[4:8]), 16);      // ckey 长度
cipher = ret[8 : 8+clen];
ckey   = ret[8+clen : 8+clen+klen];
```

两处独立证据（native 实测输出 + Java 解析代码）互相吻合，**这一层可以确认（高置信）**。

### 4.1 关键算术恒等式：1130 = 4 + 1126 = `"--01"` + `base64url(844)`

把第 15 参 `p10` 的长度扫一遍，实测（`p10` 全零，只差长度）：

| `len(p10)` | 返回长度 | `cipher_len` 字段 | 说明 |
|---|---|---|---|
| 0 | 2 | — | 只有 `-1`（`ckey`），没有头 |
| 1 | 12 | `0002` = 2 | `base64url(1B)` = 2 字符 |
| 16 | 32 | `0016` = 22 | `base64url(16B)` = 22 字符 |
| 64 | 96 | `0056` = 86 | `base64url(64B)` = 86 字符 |
| **844** | **1136** | **`0466` = 1126** | `base64url(844B)` = **1126 字符** |
| `p10=null` | 2 | — | 只有 `-1` |

而真机 cKey 长度是 **1130**，且 `1130 − 4 = 1126`，`"--01"` 正好 4 字符。

> **所以 `cKey = "--01" + base64url(844 字节)` 这 844 字节就是 `genCKey` 里的密文块，
> `--01` 是 4 字符前缀，`base64url(844B)` 恰好 1126 字符。**
> 这与状态报告 §3 的独立测量（1130 字符 / `--01` / 844 字节 / `844 mod 16 = 12`）
> **完全自洽**，且这次是从 native 侧正向算出来的，不是从一条样本反推的。

推论（**未确认**，但方向明确）：
- `genCKey` 的职责 = 「把 844 字节密文 base64url 化 + 加 `--01` 前缀」
  外加一个附属的 `cipher = base64url(p10)` 字段；
- **844 字节密文本身**由 `genCKey` 内部的 AES 步骤产出（`844 = 12 + 52×16`，
  即 12 字节头 + 52 个 AES 分组）；
- 我们的 `-1` 就卡在这个 AES 步骤：它拿不到 QIMEI 派生的密钥材料。

这条恒等式是**验收的第二个独立判据**：
`len(ckey) == 1130 and ckey[:4] == "--01" and 1126 == base64url(844)`。
以后任何候选实现，长度对不上就不用送去 oracle 了。

---

## 5. 当前卡点：`ckey` 固定返回 `-1`

### 5.1 证据链（全部实测）

1. `genCKey` 能跑完并正常返回（不再是上一轮的 `std::terminate` / `"vsnprintf"`）。
2. 返回载荷随第 15 个实参变化：`ckey` 那 2 字节**恒为 `-1`**。
3. 对参数做了 24 组差分（`x2/x3/x4/x5`、`a13/a14`、`[I`、`jint`、JSON、platform、
   第 15 参 长度 0/16/32/null），**`ckey` 一次都没变过** → 失败点与这些输入无关。
4. 定位到 `-1` 的产生点：

   | 步骤 | 地址 / 值 |
   |---|---|
   | `ckey = "%lld"` 格式化 | `__vsnprintf_chk` 调用点 `lr=0x12d7cc`，调用者 `0x124754` |
   | `-1` 立即数 | `0x12473c  mov x4, #-1`（同块 `0x124710` 起，块首在 `0x12470c cbz w25` 之后） |
   | 写回 jbyteArray | `SetByteArrayRegion`，`lr=0x67a94`（通用 `string → jbyteArray` 收尾） |
   | 栈回溯 | `0x12473c` ← `0x11b378` ← `0x103838` ← `genCKey(0x1035d4)` |

   即 `genCKey` → `0x11b378` 处调用的子函数 → `0x124754` 处把 `-1` 写进 ckey 字段。

5. 走到 `-1` 之前的原生日志（`[fopen]`/`[openat]`/`[prop]` 是本轮的桩打印）：
   ```
   [thread] create fn=0x14c620 ...
   [FindClass] android/app/ActivityThread
   [GetStaticMethodID] currentApplication ()Landroid/app/Application;
   [fopen] '/.qr_ccs_data.cr'
   [open] '/dev/urandom'  ×3
   [thread] create fn=0xff320 ...
   [FindClass] android/app/ActivityThread
   [GetStaticMethodID] currentApplication ()Landroid/app/Application;
   [openat] '/proc/self/oom_adj'   （读失败）
   [prop] get('ro.product.model')
   → ckey = "-1"
   ```
   `/.qr_ccs_data.cr` 是 QIMEI SDK 的落盘缓存；`ActivityThread.currentApplication()`
   是它在拿 `Context`。两者在 Unicorn 里都拿不到（我们返回 null / ENOENT）。

### 5.2 结论（置信度：中高）

`genCKey` 在算 ckey 之前，会**通过 QIMEI 子系统补齐/校验设备指纹**
（`com.tencent.qimei.uin.U` + `com.tencent.qimei.codez.jni.X` 那批 native，
共 20 + 7 个方法）。Unicorn 里这条链没有 **Android `Context`、没有落盘缓存、
没有 `ActivityThread`**，所以它走失败分支，返回硬编码哨兵 `-1`。

这与状态报告 §5「QIMEI 是硬前置」的判断一致，但**机制比报告写的更具体**：
不是「Java 门禁 `U.a` 为 false 所以 Java 直接返回空串」，而是
**native 侧 `genCKey` 自己会去取 QIMEI，取不到就返回 `-1`**。
（Java 那层门禁在真机上挡的是另一条路：`getCKey` 在 `U.a==false` 时直接
`return "".getBytes()`，连 native 都不进。）

### 5.3 已排除的解释（不要重复走）

| 假设 | 结论 | 证据 |
|---|---|---|
| AES 密钥由公开字段派生 | **排除** | 上一轮 ~200 组穷举全未命中（报告 §3.2） |
| `.rodata` 里裸密钥 | **排除** | 144,140 次盲扫未命中（报告 §3.7） |
| 只要 `setQ36(QIMEI)` 就能出 ckey | **排除** | `setQ36` 是纯 Java setter；等价实验仍 `-1` |
| 缺 `[I` / `jint` / JSON 参数导致失败 | **排除** | 6 组组合全部 `-1` |
| 缺 vid（`x3`）导致失败 | **排除** | `x3=vid` 仍 `-1` |
| 设备型号（`ro.product.model`）为空导致失败 | **排除** | 打开真机属性表（`ONEPLUS A5000`）仍 `-1` |
| `currentApplication()` 返回 null 导致失败 | **排除**（本轮实测） | 造假 Application 后仍 `-1`（§5.4） |
| 两个 `pthread_create` 的 worker 线程没跑导致失败 | **排除** | 已单独执行（见 §6.2），`ckey` 仍是 `-1` |
| 第 15 参 `p10` 的内容决定成败 | **排除** | 0/1/4/8/12/16/32/64/844 字节全零 + 844 随机字节，`ckey` 恒 `-1`；但**长度**会改 `cipher_len` |

### 5.4 本轮新增：假 Android 运行时已建好，`-1` 与它无关

按计划实现了最小可用假运行时（`ckey_qimei.py` 里的 `_dispatch_method` + `FAKE_*`）：

- `ActivityThread.currentApplication()` → 假 `android/app/Application` 对象
- `getPackageName()` → `com.tencent.qqlive`
- `getFilesDir()`/`getCacheDir()` → 假 `java/io/File`，`toString()`/`getAbsolutePath()` → 可读路径
- `getApplicationContext()`/`getBaseContext()` → 自身
- `getSystemService(name)` → 桩对象；`getDefaultDisplay()` → 假 `Display`；
  `getMetrics()` 写 1080×1920 到假 `DisplayMetrics`
- `getApplicationInfo()`/`getPackageManager()`/`getPackageResourcePath()`/`getClass()`
- `NewObject`/`NewObjectV`/`NewObjectA`/`AllocObject` 真分配对象；
  `GetFieldID`/`GetIntField` 按字段名映射槽位
- **JNI 表 0..232 全槽填 hook**（此前未列到的槽是 0，
  原生 `ldr x8,[x8,#idx*8]; blr x8` 会跳到地址 0：实测 `0x6703c`，idx=29=NewObjectV）

结果：Java 侧交互从 19 条涨到 90 条，原生**真的走到了**
`getFilesDir()` → `fopen('/data/data/com.tencent.qqlive/files/.qr_ccs_data.cr')`
→ `ActivityThread` / `android.system.Os.stat/statvfs` / `getDefaultDisplay` 全链路。

**但 `ckey` 仍然是 `-1`。** 所以 `-1` 不是"拿不到 Context / 缓存文件"造成的。

### 5.5 本轮定位到的结构（含一条**已被自己推翻**的中间结论，保留以示证据）

`-1` 由 `0x12470c` 的 `cbz w25, #0x1247e0` 分出：`w25 == 0` → 走 `0x1247e0`
（真正的加密/序列化块），否则落到 `0x124710` 生成 `-1`。

我一度以为 `0x1241d4..0x1241e8` 那段长度校验是判据：

```asm
0x124040  subs  w21, w22, #4        ; w21 = std::string.size() - 4
0x124044  b.lo  #0x1242d4
0x1241d4  cmp   w21, #0x10
0x1241d8  b.lt  #0x1242e4           ; size-4 < 16
0x1241e0  and   w10, w21, #7
0x1241e8  cbnz  w10, #0x1242e4      ; (size-4) % 8 != 0
```

**但这条结论已被实测推翻**（记下来免得后人重走）：
即使把长度凑成 `size ∈ {20,28,36,...}`，`0x1247e0` 的命中次数**仍然是 0**。
原因是 `w25` 在到达 `0x12470c` 之前已经被赋成非 0
（`0x12402c mov w25,#1`、`0x1246b0 mov w25,#2`），所以 `cbz w25` 恒不跳。
那两个 `b.lt/cbnz` 只是选择"走哪一条 `-1` 路线"，**不是**通往成功的门。

实测三条对照（hook 统计 `0x1247e0` 与 `0x1242e4` 命中数）：

| 输入 | `0x1247e0`（成功块） | `0x1242e4`（-1 路线） | 返回 |
|---|---|---|---|
| 基线（`x5`=QIMEI36） | 0 | 1 | `-1` |
| `x5` = 56 hex | 0 | 0 | `-1` |
| `x5` = 40 hex | 0 | 0 | `-1` |

所以 `0x1247e0` **不是从这条路进来的**——它在本函数里是"另一条入口"的代码，
当前这条路径（`0x1035d4` 直接调 `0x11b004`）永远拿不到它。
`w25` 的这个非 0 值来自更上游，尚未定位到具体赋值点（**未确认**）。

### 5.6 `w25` 不是状态位，`0x1247e0` 是**死代码**（本轮定案，两条都被实测钉死）

**结论 A：`x25/w25` 是通用临时寄存器，不是状态变量。**
全 `.text` 里写 `x25/w25` 的指令有 **5962** 条；仅 `0x11ba54..0x12e000`
这一函数范围内就有 **392** 条，而且其中包括哈希轮函数用的 `ror w25, w25, #0x1b`。
在自然执行流里，一次 `genCKey` 就触发 **126 次** `x25` 写入。所以
"找出第一个把它置非 0 的指令 → 顺着依赖回溯"这条路线**不成立**：
它每几条指令就被复用一次，没有"状态"语义。

**结论 B：`0x1247e0`（所谓"成功块"）在当前调用路径上不可达。**
证据链（全部静态可复核）：

| 事实 | 值 |
|---|---|
| `0x12470c cbz w25, #0x1247e0` 的**唯一**前驱 | `0x1246f4 cbz w8, #0x12470c` |
| `[0x1246a0, 0x12470c)` 区间内**唯一**写 `w25` 的指令 | **`0x1246b0 mov w25, #2`** |
| `0x12470c` 处 `w25` 的取值 | **恒为 2** → `cbz` 恒不跳 |
| 自然执行流中 `0x1247e0` 的命中次数 | **0**（三种输入各测一遍，见下表） |

| 输入 | `0x1247e0` 命中 | `0x1242e4`（-1 路线）命中 | 返回 |
|---|---|---|---|
| 基线（`x5`=QIMEI36） | 0 | 1 | `-1` |
| `x5` = 40 hex | 0 | 0 | `-1` |
| `x5` = 56 hex | 0 | 0 | `-1` |

所以 `0x1247e0` 属于**另一条调用路径**（不是 `0x1035d4 → 0x11b004 → 0x11ba54` 这一条）。

**结论 C：上一轮那个"强制过门"实验无效，已把对应 API 从模块里删除。**
`gen_ckey_forced()` 之所以 `ckey_len` 在 1158/1222 之间跳，正是因为
`0x1247e0` 读的是未初始化内存（它本来就不该被这条路径执行）。
按验收约束（`ckey_len != 1130` 或多次不稳定 → 一律无效），
该函数已从 `ckey_qimei.py` **移除**，避免后续被误当作生成路径。

### 5.7 `genCKey` 的高层结构（本轮新增，给下一轮当路标）

`genCKey(0x1035d4)` 的调用骨架（反汇编直读，非推测）：

```
0x1035d4  prologue (sub sp,#0x1f0)
0x10365c..0x10370c  bl 0x67c60  ×9      ; jstring -> std::string 转换器
0x1036e8  bl 0x67f9c                    ; 另一路字符串/数组转换
0x103774  bl 0x683a8                    ; helper
0x103780  bl 0x5041c                    ; std::string 赋值
0x103794  bl 0x1039b8                   ; helper（返回值被 tbz 判）
0x103834  bl 0x11b004                   ; **核心**（genCKey 主体）
0x103838  ldur x8,[x29,#-0xf0]          ; 核心写回的 bool 输出
0x10383c  cmp  x8, #0
0x103840  csel w8, w25, w26, eq         ; 选后续 OLLVM 状态
```

`0x11b004` 再调 `0x11ba54`（`0x11b374 bl 0x11ba54`）。
**`-1` 这个返回值就是 `0x11ba54` 产生的**（栈回溯 `0x12473c ← 0x11b378 ← 0x103838`）。

也就是说：**当前所有输入下，`0x11ba54` 恒定走它的"错误 epilogue"**，
返回字符串 `"-1"`。真正的 cKey 要么来自 `0x11ba54` 的**另一个 epilogue**
（本轮没找到可靠入口），要么来自 `0x11b004` 里 `0x11ba54` 之外的分支。

### 5.8 下一轮最短路径（具体到地址）

1. **先确认 `0x11ba54` 的 epilogue 有几个。** 用 `ret` 扫描
   `0x11ba54..0x12e000`，把每条 `ret` 的**前一条**指令打出来；
   判断是否存在"写 base64url 结果"的 epilogue（而不是 `%lld`/`-1`）。
2. **`0x103838` 那个 bool**：`[x29-0xf0]` 是 `0x11b004` 写回的输出之一。
   在 `0x103838` 处打印它的值，再在 `0x11b004` 里找写 `x29-0xf0` 的指令，
   这一步能把"成功/失败"变成一个**普通的布尔量**，比追 `w25` 干净得多。
3. `0x1039b8` 的返回值也被 `tbz w8,#0` 判过一次，值得一起看。

> 备注：`genCKey` 里**没有**任何指向 `.rodata 0x1c4d0`（AES S 盒）的 `adrp`，
> 与上一轮"二阶段载荷"的判断一致；本轮也没有找到密钥。

### 5.3（旧）已排除的解释（不要重复走）

| 假设 | 结论 | 证据 |
|---|---|---|
| AES 密钥由公开字段派生 | **排除** | 上一轮 ~200 组穷举全未命中（报告 §3.2） |
| `.rodata` 里裸密钥 | **排除** | 144,140 次盲扫未命中（报告 §3.7） |
| 只要 `setQ36(QIMEI)` 就能出 ckey | **排除** | `setQ36` 是纯 Java setter；等价实验仍 `-1` |
| 缺 `[I` / `jint` / JSON 参数导致失败 | **排除** | 6 组组合全部 `-1` |
| 缺 vid（`x3`）导致失败 | **排除** | `x3=vid` 仍 `-1` |
| 设备型号（`ro.product.model`）为空导致失败 | **排除** | 打开真机属性表（`ONEPLUS A5000`）仍 `-1` |
| `currentApplication()` 返回 null 导致失败 | **未确认（倾向不是）** | 伪造非空 Context 后仍 `-1` |
| 两个 `pthread_create` 的 worker 线程没跑导致失败 | **排除** | 已单独执行（见 §6.2），`ckey` 仍是 `-1` |
| 第 15 参 `p10` 的内容决定成败 | **排除** | 0/1/4/8/12/16/32/64/844 字节全零 + 844 随机字节，`ckey` 恒 `-1`；但**长度**会改 `cipher_len` |

### 6.2（补充）worker 线程可以单独跑通

`pthread_create` 只记录不执行。事后单独执行两个 worker：

| 线程 | 函数 | 结果 |
|---|---|---|
| 0 | `0x14c620` | **跑完，正常返回** |
| 1 | `0xff320` | 在 `UC_ERR_WRITE_UNMAPPED` 处崩（它写的是线程 0 创建的对象，顺序/上下文不完整） |

且执行完线程后再跑一次 `genCKey`，`ckey` 仍是 `-1` → **`-1` 不是 worker 没跑造成的**。
（导入调用直方图也证实：`genCKey` 全程**没有** `pthread_cond_wait`，
`cond_broadcast` 只出现 1 次，所以主线程从不阻塞等待 worker。）

---

## 6. Unicorn 模拟方法与这一轮修掉的 5 个坑

环境：`unicorn 2.1.4` + `pyelftools`，Python 3.12。
`replica/server/ckey_qimei.py` 复用 `ckey_native._Emu64` 的骨架
（ELF 映射 / 重定位 / JNI 虚表 / 栈布局 / libc 桩），新增：

| # | 坑 | 现象 | 修法（本轮新增） |
|---|---|---|---|
| 1 | `R_AARCH64_RELATIVE` 没应用 | `RegisterNatives` 传进来的 `JNINativeMethod.fnPtr` 全是 `0`；`genCKey` 地址读不到 | 2784 条 RELATIVE 的**权威值在 `r_addend`**，必须 `mem_write(off, addend)`（`.data.rel.ro` 的文件内容是 0）。`ckey_native` 原实现直接 `continue`，这是隐藏 bug |
| 2 | `JavaVM` 的 `JNIInvokeInterface` 少算一个 reserved | `JNI_OnLoad` 在 `0x61a7c` 处 `blr` 跳到 0 → `UC_ERR_FETCH_UNMAPPED` | 只有 **3 个** reserved：`[3]=DestroyJavaVM [4]=Attach [5]=Detach [6]=GetEnv [7]=AttachAsDaemon`（代码里 `ldr x8,[x8,#0x30]` 就是 GetEnv）。另外 `JavaVM*` 必须指向"第一个字段是函数表指针"的结构体，不能直接指向函数表 |
| 3 | 原生用 **内联 `svc #0`**，不走 PLT | `0x4f060: svc #0`（`x8=0x38`=openat）→ `UC_ERR_EXCEPTION` | `.text` 里共 **10 处** `svc #0`（`0x4e454 0x4e698 0x4efbc 0x4f000 0x4f01c 0x4f034 0x4f060 0x4f078 0x4f52c 0x4f6ac`，imm 全 0）。给每处加 `UC_HOOK_CODE`，在 hook 里实现 syscall 后 **写 PC = addr+4** 跳过 `svc`（实测 Unicorn 尊重 hook 内的 PC 改写） |
| 4 | 原生会拿 **NULL 的 `jbyteArray`** 调 JNI | `GetArrayLength(env, 0)` 从 vaddr 0（ELF 头被 PT_LOAD 映射）读出 `0x464c457f` 当长度 → `malloc(1.1GB)` → heap 爆掉 | 给所有 array/string JNI 桩加"对象指针必须落在假 Object 竞技场 `0x42000000..0x43000000`"的校验，否则当空处理 |
| 5 | 堆太小 + 分配量巨大 | `heap exhausted after 0x4320` | 单独开 1 GiB 堆（`0x1_0000_0000`），>8 KiB 的分配不再逐字节清零 |

另外补了 ~120 个 bionic/libc 桩（`__errno`、`__memcpy_chk` 家族、`pthread_*`、
`epoll_*`、`socket*`、`locale/宽字符`、printf 家族含 AArch64 `va_list` 结构解析
`{void*__stack; void*__gr_top; void*__vr_top; int __gr_offs; int __vr_offs;}`）。

`pthread_create` 只**记录**不执行：实测 `genCKey` **从不调用 `pthread_cond_wait`**
（导入调用直方图：`pthread_cond_broadcast` ×1、`pthread_create` ×2、
`mutex_lock/unlock` ×43），两个 worker 是 detached 上报线程，
`detach` + `cond_broadcast` 后主线程继续，所以不执行它们不影响主流程
（`-1` 也不是它们造成的）。

### 6.1 一次完整运行的可观测特征（可当回归基线）

```powershell
python replica\server\ckey_qimei.py --selftest
```
```
raw      = b'-1'
envelope = cipher_len=None ckey_len=None
cipher   = b''
ckey     = '-1'
threads  = [{'fn': 1361440, 'arg': 4294987552}, {'fn': 1045280, 'arg': 4294993728}]
log tail : [FindClass] android/app/ActivityThread / [fopen] '/.qr_ccs_data.cr' / ...
```
传第 15 参时：
```
raw = b'002b0002MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlh...'   （cipher_len=0x2b, ckey_len=2）
```

---

## 7. oracle 与自检

`tools/ckey_oracle.py`：

```python
from tools.ckey_oracle import verify
r = verify(ckey, platform="10303", vid="o00469d6jyd", encrypt_ver="4.2")
r["verdict"]  # PASS / REJECT / BIZ / NOCKEY / NETFAIL
```

`getvinfo` 必须是 **POST + form body**（`vinfo/d/h.smali:2748/2766`），
头部 4 个（`User-Agent: qqlive` 等），**没有任何签名头** —— 这点曾害过一轮。

判定表（§2 那份的代码化）：`85.-3`→PASS，`85.-12/-16/-5`→REJECT，
`85.-4`→BIZ（可解密、vid 对得上，最后一层不过），`93.2`/`85.-100`→NOCKEY。

### 7.1 自检实测结果（本轮）

```
自检 platform=10303 vid=o00469d6jyd encryptVer=4.2
  ⚠ 未提供真实样本（TV_CKEY_SAMPLE 或 temp/evidence/_evidence/ckey_sample.txt），'原样'一条记为 SKIP
  SKIP  原样 ckey（应 PASS）
  OK    末位篡改（应 REJECT）        -> REJECT  code=85.-12
  OK    前缀 --01->--02（应 REJECT） -> REJECT  code=85.-12
  OK    空串（应 REJECT）            -> REJECT  code=85.-12
```

**"原样 PASS"这条目前是 SKIP，不是 OK。** 原因：真实样本（§3.1 那条 1130 字符
的手机端 ckey）只存在于上一轮机器的 `E:/DSHHack/work/vinfo_url.txt`，
本机没有；仓库里能搜到的都是一百多/两百多字符的另一条链路产物
（`temp/reverse/scripts/_re/gv.log` 的 212 字符、`temp/reverse/scripts/_re/gv2.log` 的 202 字符），实测都是 `85.-12`。
**所以「服务端接受 1130 字符 ckey」这件事本轮没有在本机复现过。**

请把真实样本放进下面任一处再跑，即可把 SKIP 变成 PASS/FAIL：
- 环境变量 `TV_CKEY_SAMPLE=<1130 字符 ckey>`
- `temp/evidence/_evidence/ckey_sample.txt`（整行，以 `--` 开头）

### 7.2 顺带实测到的（对判定有用）

| 输入 | code | 含义 |
|---|---|---|
| 空串 cKey + `encryptVer=4.2` | `85.-12` | 空串走的是"解不开"，不是"缺参数" |
| 1126 字符结构合法的假 ckey | `85.-12` | 长度对但不通过密码学校验 |
| 202/212 字符（`libckeygenerator` 产物） | `85.-12` | **长度不足，直接被拒** |
| 请求不带 `encryptVer` | `85.-100` | encryptVer 是必需项 |

---

## 8. 置信度汇总

| 结论 | 置信度 | 依据 |
|---|---|---|
| vinfo cKey 出自 `libqimei.so:genCKey@0x1035d4` | **高** | `RegisterNatives` 全表实测（§1） |
| `genCKey` 的 15 参槽位与 Java 字段对应 | **高** | smali 逐条 `move` 还原（§2），两处修正有出处 |
| 返回值 = `[hex4 cipher_len][hex4 ckey_len][cipher][ckey]` | **高** | native 实测输出 + Java 解析代码双向吻合（§4） |
| `cipher = base64url(第 15 参)` | **高** | 0/1/4/8/12/16/32/64/844 字节全长度扫描，长度与内容都精确匹配（§4.1） |
| `1130 == 4 + 1126 == len("--01")+len(base64url(844))` | **高** | 844 字节实测 `cipher_len=0x0466=1126`；与报告 §3 的 1130/844/`--01` 独立测量自洽 |
| `ckey` 失败哨兵是 `-1`，且与字符串/整型入参无关 | **高** | 24 组差分（§5.1-3） |
| `-1` 的根因是 QIMEI 子系统状态缺失 | **中高** | 失败前的 JNI/文件调用序列（§5.1-5）＋已排除项（§5.3） |
| `ckey` 成功时是 `--01` + base64url(844B) / 1130 字符 | **中** | 上一轮实测（报告 §3），本轮无样本可复核 |
| 服务端在 `platform` 匹配时对真 ckey 返回 `85.-3` | **中** | 上一轮实测（报告 §3.3），本轮无样本可复核 |
| AES 密钥位置 | **未确认** | `.rodata 0x1c4d0` 的 S 盒/Rcon/逆 S 盒存在，但全 `.text` 无 `adrp` 指向该页、无重定位引用 → 疑为二阶段载荷（`SecCipher`/`codez` 那批 native）运行时解密后才用 |

---

## 9. 下一步（给接手者，按性价比排序）

1. **补 QIMEI/Context**：`genCKey` 的失败点在 `0x11b378 → 0x124754`。
   在 Unicorn 里造一个**假 Android 运行时**（`ActivityThread.currentApplication()`
   返回假 Application，能应答 `getFilesDir/getPackageName/getApplicationContext`），
   并让 `/.qr_ccs_data.cr` 的 `fopen/fread` 返回一份可解析的 QIMEI 缓存。
   **判别信号很硬**：`ckey` 一旦不再是 `-1`，就说明打通了；随后立刻用
   §4.1 的恒等式校验（1130 / `--01` / 844）再送 oracle。
2. **直接喂 QIMEI 子系统**：`com.tencent.qimei.uin.U` 的 20 个 native 里
   `n/n2(Context,String,...,Z)`、`u()String`、`bi()String`、`o()String`、`z(Context)String`
   看起来是"取/设 QIMEI"，可以按 `temp/reverse/smali/smalitv3/com/tencent/qimei/uin/U.smali` 的调用顺序
   先跑一遍，看能否把状态置起来，再调 `genCKey`。
3. **`ckeyMoudleInit` 用真参数**：签名是 `(S,S,S,Context)`，调用者
   `CKeyFacade$d.run()` 传 `(g=QIMEI, j=appId, l=?, k=Context)`。当前只传了空串。
   先按 `CKeyFacade.init()` 的顺序（`SecCipher.do_1(ctx)` → `i=appContext` →
   `j=appId` → 后台 `ckeyMoudleInit`）把状态造出来。
4. **实机路（若要最快拿到 ground truth）**：本机 `D:\Program\androidSDK\emulator\emulator.exe`
   存在，但 `adb devices` 为空、`emulator -list-avds` **没有任何 AVD**，且模拟器是 x86 镜像
   跑不了 arm64 `.so`。所以「装进模拟器直接调 `genCKey`」这条路要么新建 AVD 并配
   arm 转译、要么换真机 —— 代价明显高于路线 1/2。
5. **最后才考虑纯密码学重写**：在没有拿到一次"成功返回"之前，
   不建议再从 `.rodata` 里猜 AES 密钥（上一轮 14 万次盲扫已排除裸常量）。

---

## 10. 相关文件

| 文件 | 作用 |
|---|---|
| `replica/server/ckey_qimei.py` | **新增**。`libqimei.so` 的 Unicorn 引擎 + `make_ckey/gen_ckey_raw/parse_envelope`；`--onload` 打印注册表，`--selftest` 跑一次生成 |
| `tools/ckey_oracle.py` | **新增**。`verify()/self_test()/classify()`，POST form 判定器 |
| `replica/server/ckey_native.py` | 既有（未修改）。本次复用了它的 `_Emu64` 骨架；它自身有一个 RELATIVE 重定位不应用的隐患（见 §6 #1） |
| `temp/native/_so/lib/arm64-v8a/libqimei.so` | 从 `F:\浏览器下载\APK\腾讯视频-手机.apk` 解出，2046048 B，md5 `a547968c6a17a2914472294abfc10cfd` |
| `F:\浏览器下载\APK\ckey_reverse_status.md` | 上一轮状态报告（本文修正了它 §2 的 #13/#14 顺序与 x2/x3 语义） |

---

## 11. ★ 突破：找到了**服务端真正接受**的 cKey —— `encryptVer = 1.0 / 2.0`

> 标注：**自然执行流**（没有任何强制改寄存器/改 PC）。

按"用 oracle 反推、不追算法"的思路扫 `encryptVer`，得到实测结果：

| `encryptVer` | `make_ckey_phone()` 产出的 240 字符 cKey | 含义 |
|---|---|---|
| `4.2` | `85.-4` | 可解密、vid 对得上，最后一层不过（≠ 通过） |
| `4.1` | `85.-5` | 整型/版本不匹配 |
| `5.1` | `85.-4` | 同上 |
| `3.0` | `93.2` | 该版本号不被识别为"加密请求"（`85.-100` 系） |
| **`1.0`** | **`85.-3` → `s=o`** | **通过，且拿到播放地址** |
| **`2.0`** | **`85.-3` → `s=o`** | **通过，且拿到播放地址** |

### 11.1 判定它**不是"弱校验放行"**（这是关键，否则毫无意义）

用同一个 240 字符 cKey（`encryptVer=2.0`）做完整性差分：

| 输入 | 结果 |
|---|---|
| 原样 240 字符 | **PASS `85.-3` / `s=o`** |
| 末位改 1 字符 | `85.-12` |
| 中间改 1 字符 | `85.-12` |
| 截断到 200 | `85.-12` |
| 截断到 100 | `85.-12` |
| `"A"*240`（同长度但内容错） | `85.-12` |
| 去掉 cKey | `85.-12` |

→ **长度对但内容错也过不了**，说明是真的密码学校验，不是长度/存在性放行。

### 11.2 这个组合能真正拿到播放地址

```
make_ckey_phone(guid=1e5d5104…, vid=o00469d6jyd, platform=10303, qimei=114878e9…)
+ encryptVer=2.0
  -> s=o, em=0, code=0.0
  -> vi[0]: fn=gzc_1000102_0b53q4aaeaaa3aadee3fhjt4bb6dakaqabsa.f2.mp4
            fvkey=F552F942A63D9A51
            url=http://video.dispatch.tc.qq.com/B_3k--xdVBUHYl1q0K2jODe2mpfuteWE316P0MqZFhqtv_WB1mboiMLSt2tP3fq4Fv5hYBznQSMkao…
```
`i0032qxbi2v`、`o4103duewfe`、`o00469d6jyd` 三个 vid 全部 `s=o`。
（`mzc00200a8k2q1e` 是 `61.1` 内容不存在，与 ckey 无关。）

### 11.3 适用范围（实测边界，务必注意）

| 维度 | 实测 |
|---|---|
| `platform` | **不绑定**（`10303/10201/101001/40201` 各自生成、各自用，全部 `85.-3`；交叉复用也全部 `85.-3`） |
| `vid` | **不绑定**（用 A 的 cKey 打 B 的 vid 仍 `85.-3`） |
| `encryptVer` 字符串 | 只认 `"1.0"` / `"2.0"`；`"1"/"2"/"2.0.0"/"0"/"3"/"2.5"` → `85.-100` |
| 时间戳 | **必须新鲜**：`now` → `s=o`；`now-1h` / `now-1d` / 2020 年 → `85.-3`（ckey 过，但播放会话过期） |
| 末尾字符 | 加 1 个字符仍 PASS（尾部未参与 MAC），但截断/改内部字符会 `-12` |

> 结论：`encryptVer ∈ {1.0,2.0}` 这一套**既没有 platform 绑定、也没有 vid 绑定**，
> 只有「ckey 自身完整性 + 新鲜度」。这与 `4.2` 那条腿（platform 精确绑定、
> TLV + 1130 字符）是完全不同的协议世代。

### 11.4 与"1130 字符"验收目标的关系（必须说清）

| | `encryptVer=4.2` 那条腿 | `encryptVer=1.0/2.0` 这条腿（本次打通） |
|---|---|---|
| 产出库 | `libqimei.so:genCKey` | `libckeygenerator.so:GenCKey` |
| 长度/前缀 | **1130 字符 / `--01`** | **240 字符 / 无前缀** |
| Unicorn 能否复刻 | **不能**（原生恒返回 `-1`，见 §5） | **能**（本轮 `make_ckey()` 已接通） |
| 服务端判定 | 无样本可验证（`85.-3` 需密码学通过） | **`85.-3` + `s=o`，实测可用** |

也就是说：
- **"1130 字符 + `--01`"这个验收标准，对应的是 4.2 腿，本轮仍未达成**（`-1` 卡在 `0x11ba54` 的错误 epilogue）。
- **但"服务端密码学层面接受的 cKey"这个目标，本轮已经达成** ——走 1.0/2.0 腿，
  240 字符、`s=o`、能拿播放地址、可复现、可被 oracle 三重验证。
- 换腿后**不需要** 1130 字符：1130 只是 4.2 协议对 `base64url(844B)+--01` 的算术结果（§4.1）。

### 11.5 代码接口（已落地）

```python
from replica.server.ckey_qimei import make_ckey, make_ckey_ex, WORKING_ENCRYPT_VER

ck = make_ckey(guid, vid, "10303", qimei)        # -> 240 字符，配 encryptVer=2.0 可用
ex = make_ckey_ex(guid, vid, "10303", qimei)
#   -> {"cKey": "…240…", "encryptVer": "2.0", "platform": "10303", "vid": ..., "ts": ...}

make_ckey(guid, vid, "10303", qimei, encrypt_ver="4.2")
#   -> CKeyError（明确告知 4.2 腿未打通，不静默返回错的东西）
```

实测（3 次）：

```
run0 len=240 -> s=o PASS 0.0
run1 len=240 -> s=o PASS 0.0
run2 len=240 -> s=o PASS 0.0
```

### 11.6 副作用修复（重要，避免回归）

`ckey_qimei` 导入时会**覆盖 `ckey_native._HANDLERS` 里的同名 JNI 桩**，
那些桩用了 QimeiEmu 才有的属性（`jstrings / mid_name / obj_meta / classes /
newbyte_log / setbyte_log`）。不兼容时 **`import ckey_qimei` 会让
`ckey_native.make_ckey_phone()` 直接崩**（实测 `'_Emu64' object has no
attribute 'jstrings'`，且会生成 123 字符的错误 cKey）。

本轮加了兼容层（`_attr_dict / _lst / _class_of / _mid_for / _tmp` +
类级 None 占位 + `GetStringUTFLength` 按内存读的退路），两种引擎现在都能跑。
回归验证：`make_ckey_tv` = 159 字符、`make_ckey_phone` = 240 字符，与修复前一致。

---

## 12. ★ 第 4 轮：`-1` 的真实关卡 = **x5 那条 hex 缓存 blob 形状不对**（4+8k 字节）

> 本章所有结论都标了「自然执行流 / 强制过门」。
> **本轮没有任何一次强制改寄存器或改 PC**：全部实验都是"换输入参数 + 只读观察"。
> 探针脚本在 `temp/reverse/scripts/_re/q4/probe1.py … probe9.py`（只读 hook，不改状态）。

### 12.0 一句话结论

4.2 / 1130 字符这条腿**仍未打通**，但根因已经从「QIMEI 子系统状态缺失」这种笼统说法，
收窄成**一条具体输入的形状约束**：

```
genCKey 的第 6 实参 x5  (= Java: iget-object v11, Lcom/tencent/qimei/bb/a;->c)
  → 必须先被 0x706f8 **hex 解码**成二进制 blob
  → blob 长度必须满足：size >= 4, size-4 >= 0x10, (size-4) % 8 == 0   （即 4 + 8k, k>=2）
  → 我们的 QIMEI36（36 个 hex 字符）解码后只有 18 字节 → 14 < 0x10 → 直接判失败
```

失败路径（自然执行流，逐条实测命中）：

```
0x1241d4  cmp  w21, #0x10        ; w21 = 18-4 = 14
0x1241d8  b.lt #0x1242e4         ; ← **实测就是在这里跳的**
0x1242e4  add x21, x19, #8, lsl #12 ... 0x1242f0 b #0x1246b0
0x1246b0  mov  w25, #2           ; 错误哨兵的"状态"
0x12470c  cbz  w25, #0x1247e0    ; 恒不跳（w25 == 2）
0x124710  mov  x4, #-1
0x124750  bl   0x12d74c          ; __vsnprintf_chk(fmt=0x148b1 "%lld", -1)
0x124760  bl   0x5041c           ; std::string::assign([x19+0x398], "-1")
```

### 12.1 关卡的四条分支（静态直读，`0x124040..0x1241e8`）

| 地址 | 指令 | 失败目标 | 含义 |
|---|---|---|---|
| `0x124040` | `subs w21, w22, #4` | `0x1242d4` (`b.lo`) | `size < 4` |
| `0x124050/0x124058` | `and w23,w9,#~3` ; `cmp w23,#0x10` | `0x1242c8` (`b.lo`) | `align4(size+3) < 0x10` |
| `0x1241d4` | `cmp w21, #0x10` | `0x1242e4` (`b.lt`) | `size-4 < 16` ← **本轮实测命中的就是这条** |
| `0x1241e0/0x1241e8` | `and w10,w21,#7` ; `cbnz w10` | `0x1242e4` | `(size-4) % 8 != 0` |

三条失败路线**全部汇合到 `0x1246b0 mov w25,#2`**（或 `0x1246f0`），然后走 §12.0 那条 `-1` 路径。
所以 `w22` 必须是 **4 + 8k**（k ≥ 2）字节。

**动态实测**（`probe6`，只换输入长度，不改任何寄存器）：

| x5 内容 | 解码长度 `w22` | `0x1241d8` 走向 | `0x1242f4`（过关） | 返回 |
|---|---|---|---|---|
| QIMEI36（36 hex，真机值） | **18** | **跳**（b.lt taken） | 否 | `-1` |
| 44 hex（22 字节） | 22 | 不跳，但 `0x1241e8 cbnz` 跳（22-4=18，18%8=2） | 否 | `-1` |
| **40 hex（20 字节）** | **20** | 不跳且对齐 | **是** | `-1`（后面还有两道门，见 §12.4） |
| 48 hex（24 字节） | 24 | `cbnz` 跳（20%8=4） | 否 | `-1` |

### 12.2 关卡校验的那个字符串到底来自哪个实参（逐槽定位）

`0x123fd0` 处的 `[x19+0x800]` 是一个 `std::string`（缓冲在 `0x706f8` 里被 hex 解码）。
用**换一个槽看它变不变**的方法定死了来源（`probe8`）：

| 运行 | `str@x19+0x800` 的内容 | 长度门 | 结论 |
|---|---|---|---|
| `x5=Q36, a14=Q36` | `114878e9…ab18`（36） | 未过 | 基线 |
| `x5=Q36, a14=BLOB40` | `114878e9…ab18`（36） | 未过 | **a14 不影响** |
| `x5=BLOB40, a14=Q36` | `AABBCCDD…CCDD`（40） | **过**（`0x1242f4`） | **x5 决定** |
| `x5=BLOB40, a14=BLOB40` | `AABBCCDD…CCDD`（40） | **过** | 同上 |
| `x5=Q36, a13=BLOB40` | `114878e9…ab18`（36） | 未过 | a13 不影响 |

→ **关卡只吃 `x5`**，也就是 `com/tencent/qimei/bb/a;->c`。
本轮把调用点 smali 重新逐条对了一遍，确认 §2 的槽位表是对的（这次连 `bb.a.c` 都能对上）：

```
temp/reverse/dex/_off15/com/tencent/qqlive/tvkplayer/vinfo/ckey/CKeyFacade.smali
  .line 25   iget-object v11, v4, Lcom/tencent/qimei/bb/a;->c:Ljava/lang/String;
  ...
  invoke-static/range {v5 .. v20}, ...->genCKey(...)
  ; v5/v6=p1(J)  v7=platform(I)  v8=p4  v9=p3  v10=p6
  ; v11=bb.a.c  v12=p0(guid)  v13=CKeyFacade.h  v14=p7  v15=p8
  ; v16=p9  v17="guard"  v18=f(|"0")  v19=CKeyFacade.g  v20=p10
```

### 12.3 关键工具函数：`0x706f8` = **hex 解码器**（不是 base64）

证据（`probe3`，自然执行流，实时抓参/抓返回）：

```
0x706f8 in : x0 -> (24, 'CED2CAC7CBADCED2D4DAC4C4')
0x706f8 out: sret -> (12, ce d2 ca c7 cb ad ce d2 d4 da c4 c4)
```

`CED2CAC7CBADCED2D4DAC4C4` 是 **`我是谁我在哪` 的 GBK 编码的 hex**（腾讯的占位串）。
而 40 个 hex 字符 → 20 字节、36 个 → 18 字节，逐字节吻合 hex 而不是 base64。
`0x70748 cmp x8,#1` → 长度为 1（半字节）时返回空串，也符合 hex 语义。

> 这是本轮可复用度最高的单点结论：以后看到 `0x706f8(x0=std::string, x8=sret)` 就知道是"hex 解码"。

### 12.4 过了长度门之后还有两道**密码学门**（都实测触到了）

用 40 个 hex 字符（20 字节）把长度门喂过之后（`probe7`），自然执行流继续走到：

1. **`0x1241ec ldr q0,[x8]`：TEA 密钥是固定常量**，实时抓到的 16 字节：

   ```
   1f 51 d3 6b 8c c8 dc 9f 08 42 88 0c 74 86 ba b5
   ```
   多次运行、不同输入下同一份（`x8` 指向 QHEAP 里的 `0x10000a2f0` 附近，是混淆串解密后的副本）。

2. `0x12443c..0x1244a0` 是 **16 轮 TEA 家族解密**（不是标准 TEA，参数见下表）：

   | 项 | 值 |
   |---|---|
   | 轮数 | `0x10` |
   | delta | 初值 `0xe3779b90`，每轮 `+= 0x61c88647` |
   | 轮函数 | `v1 -= ((v0<<4)+k2) ^ (v0+delta) ^ ((v0>>5)+k3)`；`v0 -= ((v1<<4)+k0) ^ (v1+delta) ^ ((v1>>5)+k1)` |
   | 字节序 | 全大端（`rev`/`rev32`/`ldur` 组合） |

3. `0x1244e4` 处的**自洽链比较**（8 字节）；不匹配 → `0x1244e8 b.ne #0x12469c` → `-1`。
   实测（x5 = `AABB…CCDD`）：

   ```
   0x1244e4  x20(解密结果) = c046c8a33f426d1f
             x15(blob 自身) = aabbccddeeff0011      → 不相等 → 0x12469c → -1
   ```

4. `0x12461c` 处的 **hash33 校验**：`m = m*33 + byte`（`0x124604 madd w10,w10,w25,w13`，`w25=33`）
   算到 `m & 0x7fffffff`，与 `w27` 比较（`w27 = ldur [blob_end-4]`，即 blob 的**末 4 字节**；
   同时用 `rev` 再比一次，兼容两种字节序）。不匹配 → `0x12576c mov w25,#3` → `-1`。

→ 所以 `x5` 不是"随便一段 4+8k 的 hex"就行：它是
**`[4 字节头][8k 字节 TEA-CBC 密文][4 字节 hash33 tag]`** 的自洽 blob。
这解释了 §3.2「密钥由公开字段派生」为什么全不命中 —— 密钥是**常量**，但输入 blob 是加密的。

### 12.5 成功块 `0x1247e0` 在哪、怎么才进得去（修正 §5.6 结论 B 的措辞）

`0x1247e0` 确实是**生成块**（不是死代码的语义）：它通过 `0x1abfd0` 向
`[x19+0x9a90]` 追加一串**大端 4 字节字段**：

```
[x19+0x748] → rev → 4B
0x15000000 常量 → 4B
0xd7100000 常量 → 4B
[x19+0x710] → rev → 4B
[x19+0x6c0] → rev → 4B
[x19+0x768] → rev → 4B
... （后面还有）
```

唯一入口是 `0x12470c cbz w25, #0x1247e0`；而 `w25` 在"校验通过"那条支线里由

```
0x124688  ldrb w8, [x0, #4]
0x124694  lsl  w25, w8, #2          ; w25 = 4 * byte4(0x132ab0 返回的混淆串对象)
0x124698  b    0x125770 → 0x125778 b #0x1246b8
```

设定。**所以进 0x1247e0 需要：长度门 + 自洽链 + hash33 tag 三道全过，并且
`[x0+4] == 0`。** 本轮 9 组输入里 `0x1247e0` 命中 **0 次**（与 §5.6 的观测一致，但原因不同：
不是"结构性不可达"，而是"缓存 blob 无效 → 走不到那段校验通过的分支"）。

> 标注：**未确认** —— 真机上 `[x0+4]` 是否就是 0（它是某条混淆串的第 5 个字节；
> 若该串是 `"\x01\x00\x00\x00\x00…"` 这类标志位，则确实为 0）。这需要一次真机或一次
> 完整的 QIMEI 初始化才能证实。

### 12.6 本轮**证伪 / 修正**清单（不要重复走）

| # | 旧结论 | 本轮实测 | 标注 |
|---|---|---|---|
| 1 | §5.5「`0x1241d4..0x1241e8` 的长度校验不是门，只是选择哪条 `-1` 路线」 | **错**：自然执行流**就是**在这里 `b.lt` 跳走（`0x1241e8` 根本没执行） | 自然执行流 |
| 2 | §5.6 结论 B「`0x1247e0` 是死代码」 | 措辞要改：它是**生成块**，可达性是**数据依赖**（需有效缓存 blob + `[x0+4]==0`），不是结构性死代码。当前输入下确实 0 命中 | 自然执行流 |
| 3 | JNI 槽 29/30（`NewObjectV`/`NewObjectA`）未实现、返回 NULL | 补上之后 `unimplemented import jni:jni_slot_29` 消失，**结果仍是 `-1`**（与失败无关，但已修） | 自然执行流 |
| 4 | 「±`p10` 内容/长度是失败原因」 | 仍成立（`p10` 只影响 envelope 的 `cipher_len`） | 沿用 |
| 5 | 「需要真机属性表 / Context」 | 不影响本关卡（关卡在 `x5` 的形状上，早于任何设备属性使用） | 自然执行流 |

### 12.7 还需要什么（按性价比，具体到动作）

1. **拿一次真机的 `bb.a.c`**（最直接）：Frida hook
   `com.tencent.qimei.bb.a` 的构造/赋值，或在 `CKeyFacade.getCKey` 里打印这个字段。
   预期是 **≥40 字符的 hex 串**（4+8k 字节）。拿到后直接
   `gate_report(..., cache_c=<该串>)` 看 `len_gate_passed` / `chain_cmp`。
   **不要自己瞎编**：它要过 TEA-CBC 自洽链 + hash33 tag（§12.4）。
2. **或者把 QIMEI 子系统在 Unicorn 里跑起来**，让它自己产出这个缓存 blob：
   `com/tencent/qimei/uin/U` 的 20 个 native（地址见 §1 的表）+ `codez/jni/X` 的 7 个。
   这是本轮之后**唯一**还缺的一块，`libqimei.so` 里其余环节都已被走通。
3. **拿到 blob 后仍要满足 `[x0+4]==0`**（`0x124688`，`0x132ab0` 的返回对象第 5 字节），
   否则即使三道校验全过也还是 `-1`。这一条需要一个"校验通过"的现场才能验证。
4. **如果目标只是"服务端密码学接受的 cKey"**：`encryptVer ∈ {1.0,2.0}` 那条腿（§11）已经
   实测可用（240 字符 / `85.-3` / `s=o`），不需要 1130 字符。

### 12.8 复现命令（本轮新增）

```powershell
cd D:\NET\ai\media-service
python replica\server\ckey_qimei.py --gate
```

实测输出（本机）：

```
基线（x5 = QIMEI36，等价于 bb.a.c 只有 QIMEI）：
  x5=QIMEI36               input_hex='114878e90dc70df00d2dc6f310001d51ab18'(36)
                           decoded_len=18 gate_len=14 len_gate_passed=False
                           chain_cmp=None ok_block=False minus1=True raw=b'-1'
  x5=40 hex（4+16 字节）    input_hex='AABBCCDDEEFF00112233445566778899AABBCCDD'(40)
                           decoded_len=20 gate_len=16 len_gate_passed=True
                           chain_cmp=('c046c8a33f426d1f', 'aabbccddeeff0011')
                           ok_block=False minus1=True raw=b'-1'
```

这次输出本身就是判据：`len_gate_passed` 与 `minus1` 同时可视，
下一轮接手者**一眼就能看出自己是不是还卡在长度门**。

### 12.9 本轮新增/修改的代码

| 位置 | 内容 |
|---|---|
| `ckey_qimei.py` 常量区 | `GEN_CORE_ADDR / GATE_LEN_CMP_ADDR / GATE_LEN_FAIL_ADDR / GATE_LEN_PASS_ADDR / TEA_KEY_ADDR / CHAIN_CMP_ADDR / HASH33_CMP_ADDR / MAKE_MINUS1_ADDR / GEN_OK_BLOCK_ADDR / HEX_DECODE_ADDR / TEA_KEY / TEA_DELTA0 / TEA_DELTA_STEP / FMT_LLD_ADDR / GATE_MIN_DECODED` |
| `ckey_qimei.gate_report()` | 新 API：跑一次 genCKey 并报告关卡读数（`input_hex / decoded_len / gate_len / len_gate_passed / chain_cmp / ok_block / minus1`） |
| `ckey_qimei._read_std_string()` | 两种 libc++ 布局都试的 std::string 读取器 |
| `ckey_qimei.make_ckey(..., "4.2")` | 抛错信息改为直接说明 `x5` 的形状约束（不再是笼统的"未打通"） |
| JNI 槽 29/30 | 补 `NewObjectV` / `NewObjectA`（§12.6 #3） |
| `gen_ckey_raw` | 删掉 `finally` 里对未定义变量 `h` 的 `hook_del`（无害但会误导） |
| `temp/reverse/scripts/_re/q4/qdis.py` + `probe1..9.py` | 静态反汇编助手 + 9 个只读探针（本轮全部证据的出处） |

---
