# 11 · ckey 生成算法还原（libckeygenerator.so · 指令级模拟）

> 目标：搞清楚 `getvinfo` 的 `cKey` 参数怎么来的，并给出可用的复刻实现。
> 结论先行：**算法已被完整跑通——不是在 Python 里重写密码学，而是用 Unicorn 直接执行原生 `.so`**，
> 产出与真机同源的 ckey；`make_ckey()` 已交付于 `replica/server/ckey_native.py`。
> 唯一没做成的是"服务端验收"这一步：本机网络找不到可播的 vid，服务端在鉴权之前就把请求拒了（详见 §7）。

---

## 0. 结论摘要

| 项 | 结论 | 置信度 |
|---|---|---|
| 算法族 | **内置密钥的对称分组加密 + 自定义 base64url + 时间戳/随机 nonce**，不是 RSA 签名、也不是纯 HMAC | 高 |
| 是否有内置私钥 | 没有任何 RSA/ECC 私钥参与 ckey；`subjectPublicKeyInfo` / `encryptedDigest` / PKCS#7 那套是**启动期读 APK 签名证书**用的，不在 `GenCKey` 路径上 | 高 |
| 外部密码库依赖 | **无**。导入符号里没有 AES/SHA/RSA 任何一条；全部内联实现 | 高 |
| 动态模拟 | **成功**。Unicorn 跑通 `GenCKey`，`getCKeyVersion()` 返回 `ckey.42.2.2.1` | 高 |
| 输出结构 | `"--01" + base64url( ciphertext ‖ 4 字节尾 )`，ciphertext 长度为 16 的整数倍 | 高（实测字节级） |
| 明文结构 | 一串 **u16 大端长度前缀 + 内容** 的字段流，含 4 字节**大端** Unix 时间戳 | 高 |
| 入参槽位语义 | 9 个字符串槽 + 1 个 int[]；**哪个槽是 guid/vid/platform 属于推断**（见 §5 的 ABI 冲突） | 中 |
| 服务端验收 | **未通过验收 = 未证实**（不是"被拒绝"）。见 §7 | — |

---

## 1. 素材与版本

| 文件 | ABI | 版本串 | 大小 |
|---|---|---|---|
| `temp/apk/_tv/lib/armeabi/libckeygenerator.so`（`腾讯视频-TV-.apk` 内**唯一** ABI） | ARM32 Thumb-2 | `ckey.42.2.2.1` @ `.rodata+0x1ea4c` | 140,616 |
| `F:\浏览器下载\APK\腾讯视频-手机.apk` → `lib/arm64-v8a/libckeygenerator.so` | AArch64 | `ckey.5104.5.1.002` | 329,616 |

> 关键情报：TV 版 APK 里**只有 armeabi 一个 ABI**（`lib/` 下只有 `armeabi/`），
> 所以 TV 端跑的一定是这份 32 位库、走的是 4.2 分支。
> 源码路径线索印证：`.rodata+0x1f45c` = `/data/projects/oss/voss/web/42ckey_so_gen/code/all_v2/android/jni/../../src/android/com_tencent_qqlive_ck_CKeyFacade.cpp`
> （手机版对应 `/Users/wanmingyue/git_code/video_security/cvkey_project/ckey5_task_encrypt/...`，即 5.1 分支。）

`.comment` = `Android clang version 5.0.300080`，`GCC: (GNU) 4.9.x`（libc++abi 内置）。

---

## 2. ELF 静态结构

```
PT_LOAD  vaddr=0x00000000 filesz=0x020564 memsz=0x020564 flags=R+X   # .text/.rodata
PT_LOAD  vaddr=0x00021cd0 filesz=0x001394 memsz=0x008be9 flags=RW    # .data.rel.ro/.got/.bss
.text    0x00005d48 .. 0x0001cef8     (94.6 KB 代码)
.rodata  0x0001e9a0 .. 0x00020564
.got     0x00022dc0 .. 0x00023000     (PLT 的 GOT 槽在 0x22f04 起)
```

### 2.1 导出符号（9 个 JNI 入口）

| 地址 | 符号 |
|---|---|
| `0x0000ad84` | `Java_com_tencent_qqlive_ck_CKeyFacade_CkeyMoudleInit` |
| `0x0000ae18` | `Java_com_tencent_qqlive_ck_CKeyFacade_CkeyMoudleUnit` |
| `0x0000ae18` | `Java_com_tencent_qqlive_ck_CKeyFacade_Registration` |
| **`0x0000b12d`** | **`Java_com_tencent_qqlive_ck_CKeyFacade_GenCKey`**（函数体起点 `0xb12c`，Thumb） |
| `0x0000b2fd` | `Java_com_tencent_qqlive_ck_CKeyFacade_getCKeyVersion` |
| `0x0000b355` | `..._getFlag`、`..._SetIpPort`、`..._taskEncrypt`、`..._mingyuetest` |
| `0x0000b481` | `JNI_OnLoad`（仅 0x4c 字节，无 RegisterNatives） |

注意：符号名是 **`GenCKey`（大写 G）**，而 dex 里声明的 native 方法名是 `genCKey`（小写 g）——
两者靠 `dlsym` 名字匹配，理论上不该对上；实测该库另有 `mingyuetest` 之类的调试入口，
说明这版 `.so` 与 dex 之间存在版本漂移（与 §5 的 ABI 冲突互相印证）。

### 2.2 导入符号（全部，共 65 个）——**没有任何密码学库**

```
memset memcpy memmove memcmp memchr strlen strcpy strncpy strncat strcmp strncmp
strcasecmp strstr strerror malloc calloc realloc free
snprintf sprintf printf fprintf puts putchar fputs fputc
time clock_gettime lrand48 getpid usleep
socket connect select ioctl inet_addr gethostbyname close read write
fopen fread fclose fseek ftell fwrite
inflate inflateInit2_ inflateEnd crc32
pthread_mutex_lock/unlock/getspecific/setspecific/key_create/key_delete
__android_log_print __stack_chk_fail __stack_chk_guard(*) __sF(*)
abort raise syscall __cxa_atexit __cxa_finalize __gnu_Unwind_Find_exidx
```
（`(*)` 为数据导入。`_ZNSt*`/`__cxa_*`/`_Unwind_*` 全部是库内自带实现，libc++abi 静态链入。）

**判据**：若走 OpenSSL/mbedTLS，必然出现 `AES_encrypt`、`EVP_*`、`SHA256_Init` 之类；
这里一条都没有 → 轮函数是自己写的（自研/魔改），这正是"算法不能靠符号猜"的原因。

### 2.3 `.rodata` 关键常量

| 偏移 | 内容 | 用途判断 |
|---|---|---|
| `0x1e9a0` | `ba903a541817b735...f248be8c3`（**128 个 hex 字符 = 64 字节**） | 内置密钥/白盒种子候选（置信度：中，未逐字节验证引用点） |
| `0x1e9a8` | `ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-` | **自定义 base64url 字母表**（最后一字符是 `-`、倒数第二 `_`） |
| `0x1ea4c` | `ckey.42.2.2.1` | 版本串，`getCKeyVersion()` 直接返回它 |
| `0x1ea68` | `%02x` / `0x1f414` `%02X` | hex 编码 |
| `0x20064` | `7MD5_CTX`（typeinfo 名） | 库内确实带一个 MD5 实现；是否参与 ckey 未逐一确认（置信度：低） |
| `0x1f518` | `modulus=` / `0x%x` | 疑似打印 RSA modulus 的调试残留；`GenCKey` 路径未引用 |
| `0x1edec..0x1f3dc` | `META-INF/`、`*.RSA`、`tbsCertificate`、`subjectPublicKeyInfo`、`encryptedDigest` … | **APK 签名证书解析**（mini-unzip + PKCS#7/X.509），用于 Registration/初始化期做"是否本 App"校验 |

> 关于任务背景里"字符串里有 `subjectPublicKeyInfo`/`encryptedDigest`/`getSignature`，怀疑 PKCS#7 签名"：
> 这些字符串**确实存在**，但它们服务于 `CkeyMoudleInit`/`Registration` 的**证书链解析**（配套
> `unzLocateFile *.RSA or *.DSA failed`、`getPackageResourcePath`、`CertificateFactory`/`X.509` 等 JNI 反射字符串）。
> `GenCKey` 的调用图里**没有**引用它们（§3）。所以 ckey 本身不是 CMS 签名（置信度：高）。

---

## 3. `GenCKey` 控制流（实测反汇编）

```
Java_..._GenCKey @0xb12c   (Thumb, 0x1d0 字节)
├─ push {r4..r7,lr} / push {r4..r7}       → 保存 9 word
├─ add sp, #-(0x994)                       → 大栈帧（6 个 char[0x100] + 1 个 char[0x400] + 1 个 char[0x40]）
├─ 读入参：r2 = jstring A；栈上 12 个 word（argbase = sp+0x9b8）
├─ memset ×6（各 0x100）→ 6 个字符串缓冲：sp+0x18c / 0x28c / 0x38c / 0x48c / 0x8c / 0x10c
├─ sub_aba4(env, jstring, buf) ×6          → GetStringUTFLength/GetStringUTFChars/memcpy/Release
│     实测落位：r2→0x18c, [sp+0x08]→0x28c, [sp+0x18]→0x38c,
│               [sp+0x1c]→0x48c, [sp+0x20]→0x8c,  [sp+0x24]→0x10c
├─ memset(sp+0x4c, 0, 0x40)
├─ sub_ad24(env, jintArray, sp+0x4c)        → GetIntArrayElements 拷贝 int 数组，返回个数
├─ memset(sp+0x58c, 0, 0x400)               ← 输出缓冲
└─ sub_5e58(env?, buf0x18c, jstring?, ..., 12 个栈参)   ← **核心**
      返回 0 → 继续；返回非 0 → strncpy(out, 错误串, 0x400)
   └─ sub_aafc(env, out)                    → strlen + NewByteArray + SetByteArrayRegion
```

`sub_aba4` 的 JNI 索引实测（`JNIEnv*` 函数表，ARM32 下 `[env[0] + idx*4]`）：

| 偏移 | idx | 函数 |
|---|---|---|
| `0xa9*4 = 0x2a4` | 169 | `GetStringUTFChars` |
| `0xa8*4 = 0x2a0` | 168 | `GetStringUTFLength` |
| `0xaa*4 = 0x2a8` | 170 | `ReleaseStringUTFChars` |
| `0xab*4 = 0x2ac` | 171 | `GetArrayLength` |
| `0xbb*4 = 0x2ec` | 187 | `GetIntArrayElements` |
| `0xc3*4 = 0x30c` | 195 | `ReleaseIntArrayElements` |
| `0xb0*4 = 0x2c0` | 176 | `NewByteArray` |
| `0xd0*4 = 0x340` | 208 | `SetByteArrayRegion` |

---

## 4. 输出结构（字节级实测）

对一次运行做 `memcpy` 级追踪，得到完整链路：

```
[12 个 plaintext 字段，见 §4.2]
        │ 对称加密（16 字节块）
        ▼
ciphertext (96 / 112 字节，16 的整数倍)
        │ 追加 4 字节尾
        ▼
plain = ciphertext ‖ tail(4)
        │ 自定义 base64url（字母表 @0x1e9a8，无 '=' 填充）
        ▼
b64 (134 / 156 … 字符)
        │ 前置 ASCII "--01"
        ▼
ckey = "--01" + b64                        ← GenCKey 的返回值（jbyteArray→UTF-8）
```

实测样本（emulator 输出，输入 ts=1700000000）：

```
--016U39DaInJ0WmS7eYRtIx_mjQz6jgb5klECLzeHSAb_Ij4ul4m-vbfoU_HbqsG_AAg63U7qpwI6QPVamXq7_CLpJxM9f-1Uy8bq2DpmCeGULiQ6qip7okjKkb9UdBUsxXm0NqjA
     └── base64url ──┘
```
base64url 解码 → **100 字节** = 96(cipher) + 4(tail)；换更长入参后 → **116 字节** = 112 + 4。
ciphertext 长度恒为 16 的倍数 → 分组密码（AES/DES/TEA 族）确定无疑。
尾部 4 字节**不是** zlib `crc32`、也不是 `adler32`（实测比对不符）→ 记为**未确认**的校验/长度字段。

### 4.1 `--01` 前缀

所有输出固定以 `--01` 开头（4 个 ASCII 字符）。含义未定（版本/标志位候选）。
对应 Java 侧 `getCKey` 链路未见对该前缀的解析——Java 侧解析的是 §6 那个 8 字节长度头。

### 4.2 明文（加密前）实测布局

在 `memcpy` 前后对栈做快照，捕获到明文缓冲（地址 `sp+0x3b6` 附近，逐字段填充）：

```
offset +0x00 : 00 42                     ← 待确认（可能为长度/标志）
offset +0x02 : 00 00 00 01               ← 待确认（疑似协议版本 = 1）
offset +0x06 : 6d 69 6e 67 42 ("mingB")  ← 待确认（疑似内部标记）
offset +0x0b : 00 0c 00 00 00 00 00      ← 待确认
offset +0x12 : 65 53 f1 00               ← **Unix 时间戳，大端 u32** = 1700000000 ✓
offset +0x16 : 00 06 "SLOT1C"            ← u16 大端长度(6) + 内容
offset +0x1e : 00 06 "SLOT18"
offset +0x26 : 00 07 "GUID_R2"
offset +0x2f : 00 06 "SLOT08"
offset +0x37 : 00 06 "SLOT24"
offset +0x3f : 00 00 ...                 ← 后续若干个"长度为 0"的空字段
```

* 时间戳确证：`time()` 桩返回 1700000000 = `0x6553F100`，明文里就是 `65 53 f1 00`（**大端**）。
* 字符串采用 **2 字节大端长度前缀**（`06` 对应 6 字节），空字段同样占 2 字节（`00 00`）。
* 明文长度计数器（`sp+0x70` 处的 u32）随字段追加递增：`0x1c → 0x24 → 0x2c → 0x35 → 0x3d → 0x49 → 0x4b → 0x4d → 0x4f`。
* 追踪到的 9 个字符串槽里，只有 **5 个**进入明文（`SLOT1C, SLOT18, GUID_R2, SLOT08, SLOT24`）；
  其余 4 个（`SLOT0C, SLOT10, SLOT14, SLOT20`）被当作函数实参直接传给核心 `sub_5e58`，
  推测是**密钥材料/nonce 派生输入**（置信度：中）。

---

## 5. ABI：一个必须记录的坑（重要）

dex（`temp/reverse/smali/smalitv3/.../CKeyFacade.smali:354`，与手机版 `temp/evidence/_evidence/play/CKeyFacade.smali:1099` 同签名）声明：

```
genCKey(J I S S S S S S [I I S S S S [B)byte[]      // 16 个 32 位 slot
```

在 ARM32 AAPCS 下 `J` 占 `r2:r3`，其后全部在栈上（14 word）。
但反汇编 `GenCKey@0xb12c` 实测的入参读取是：

| 位置 | 用法 | 说明 |
|---|---|---|
| `r2` | **当 jstring 用**（送进 `GetStringUTFChars`） | 与 dex 的 `J` 低半字冲突 |
| `r3` | 进函数即被覆盖，**未使用** | — |
| `sp+0x00/0x04` | 作为**一个 64 位值**读入（`ldr r2,[r1]; ldr r3,[r1,#4]`） | 与 dex 的 `I`+`S1` 冲突 |
| `sp+0x08 … 0x2c` | 12 个 32 位槽（9 个 string/array + 2 个杂项） | dex 给的是 14 word |

⇒ **`.so` 实际期望的 C 原型与 dex 声明的签名不一致**（`.so` 侧更像
`(env, cls, jstring, jlong ts, jint, jstring×8, jintArray, jint)` 这类形态，
因为 AAPCS 下 `jlong` 需要 8 字节对齐，`r2` 被 jstring 占用后 `ts` 只能落到栈 `+0`）。

这与 §2.1 的符号名大小写不一致（`GenCKey` vs `genCKey`）、版本串 `42.2.2.1`（而非 dex 期望的 5.x）
互相印证：**TV APK 里的这份 armeabi 库与它的 dex 存在版本漂移**。

对本任务的影响：
* **不影响"能算出 ckey"**——我按实测 ABI（r2 + 12 个栈 slot）传参，核心照常跑通并返回结构正确的 ckey。
* **影响"槽位语义"**——无法用 dex 的参数顺序直接套；§4.2 的明文里能直接看到值，
  但"哪个槽是 vid、哪个是 platform"只能靠**推断**。

### `FIELD_MAP`（`ckey_native.py` 内，可覆盖）

| 原生槽位 | 本实现填入的逻辑字段 | 依据 |
|---|---|---|
| `r2` | `guid` | 第 3 个寄存器参数、且是唯一进明文的"字符串"型首参 |
| `sp+0x08` | `vid` | 改它时输出长度变化最剧烈（与 vid 长度相关） |
| `sp+0x0c` | `platform` | 数字串，TV 端为 `10201` |
| `sp+0x10` | `app_ver` | — |
| `sp+0x14` | `device` | — |
| `sp+0x18` | `os_ver` | — |
| `sp+0x1c` | `qimei` | — |
| `sp+0x20` | `extra1` | — |
| `sp+0x24` | `encrypt_ver` | `4.1/4.2/5.1` |

**置信度：中**。这几个字段都确实影响输出（逐个改动都使 ckey 变化，已实测），
但"哪个是 vid"没有独立证据闭环。要闭环需要一个能通过服务端鉴权的实测样本（§7 未达成）。

---

## 6. 与 Java 侧 `getCKeyWithData` 的对应关系

`CKeyFacade.getCKeyWithData(...)` → `getCKey(...)` → `genCKey(...)`，
返回值再被切成 `CKeyInfo{ckey:byte[], cipher:byte[]}`：

```java
// 实测 smali（temp/evidence/_evidence/play/CKeyFacade.smali:1656-1759）
cipherLen = Integer.parseInt(new String(buf[0..4]), 16);   // 4 字节 ASCII 十六进制
ckeyLen   = Integer.parseInt(new String(buf[4..8]), 16);
cipher = buf[8 .. 8+cipherLen];
ckey   = buf[8+cipherLen .. 8+cipherLen+ckeyLen];
```

即 **`[4 字节 hex 长度][4 字节 hex 长度][cipher][ckey]`**。

> 注意：这个"8 字节头"是 `getCKey` 封装层的行为；**本模块模拟的 `GenCKey` 直接返回 ckey 明文串**，
> 没有 8 字节头（实测 `buf[0:4]` = `--01`，不是 hex）。`split_ckey_buffer()` 按上面的规则实现，
> 供需要处理"带头"形态时使用。

Java 侧 `genCKey` 的实参来源（`temp/evidence/_evidence/play/CKeyFacade.smali:1391-1601`，TV 版同构）：

| dex 位置 | 取值 |
|---|---|
| `p0` | `TVKCommParams.getStaGuid()` — 设备 guid |
| `p1` (J) | `curTime` 秒 |
| `p3` | `g.b()` — assetIdForCKey |
| `p4` | `g.e()` |
| `p5` | `String.valueOf(parseInt(g.c()))` — **platform 数字串** |
| `p6` | `g.d()` |
| `p7`/`p8` | `null` / `0` |
| `p9` | `g.g().toString()` — JSON |
| `p10` | `byte[]` |
| 常量 | `v13=""`、`v17="guard"`、`v18=CKeyFacade.f 或 "0"`、`v19=QIMEI`、`v11=qimei 对象字段 c` |

`encryptVer` 由 `common.f.a()` 决定（配置项 `0x41`→`4.1`、`0x42`→`4.2`、默认→`5.1`），
它是 **getvinfo 的独立参数**，不是 ckey 的一部分；但本库自报 `ckey.42.2.2.1`，对应 `4.2`。

---

## 7. 动态模拟方法（Unicorn）

实现在 `replica/server/ckey_native.py`（自包含，约 900 行）。要点：

### 7.1 加载
* **映射到基址 0**：`.so` 是 `ET_DYN`，基址取 0 后所有 `R_ARM_RELATIVE` 重定位**无需修正**
  （addend 已在文件里），只处理 `R_ARM_ABS32/GLOB_DAT/JUMP_SLOT`。
* 段权限按 `PT_LOAD` 给足；`--defsym` 之类不需要。
* 内存布局：`0x40000000` 钩子页、`0x41000000` JNIEnv 表、`0x42000000` jstring/数组区、
  `0x44000000` 伪堆（bump allocator）、`0x70000000` 2MB 栈。

### 7.2 三个关键坑（都踩过了）

1. **PLT 是 ARM 态，不是 Thumb**
   `.plt` 从 `0x5a40` 起，`PLT0` 头部 **20 字节**，每个 stub **16 字节**：
   ```
   0x5a50  add ip, pc, #0, #12
   0x5a54  add ip, ip, #0x1d000
   0x5a58  ldr pc, [ip, #0x4a8]!     ; GOT 槽 0x22f04（≠ .got 起点 0x22dc0）
   ```
   `ldr pc,[ip]` **不改指令集状态**，所以 GOT 里必须放"**偶地址 + Thumb 代码**"；
   而 JNI 函数表是经 `blx r3` 调用的，必须放"**奇地址**"（Thumb 位）才会切回 Thumb。
   一开始漏了这个 Thumb 位，表现为"寄存器冻结、PC 以 2 字节步进、最后在 `0x23004` 报
   `UC_ERR_INSN_INVALID`"——排查花了不少时间。

2. **栈保护 canary 是真读 GOT 的**
   `0xb306: ldr r4,[pc]; add r4,pc; ldr r4,[r4]; ldr r3,[r4]; str r3,[sp,#0x404]`
   ⇒ 必须把 `__stack_chk_guard` 的 GOT 槽指向一块真实可读内存（本实现放在钩子页 `0x40000000`）。

3. **`init_array` 不能跑**
   3 个静态构造器在当前桩环境下会跑飞（`memset` 参数被污染，把整段 `.text` 覆写成 `0x7070…`，
   `__stack_chk_fail` 触发）。这些构造器是 libc++ 的 iostream/error_category 初始化，
   **对 ckey 路径无影响** → 默认不跑（`run_init=False`）。`GenCKey` 本身不依赖静态构造。

### 7.3 可复现性

原生每次 `GenCKey` 消耗 **10 次 `lrand48()`**（实测计数）+ 1 次 `time()`。
所以真机同样的入参也会得到**不同的 ckey**（nonce 不同，设计如此）。

本实现：
* `lrand48` 按 POSIX/bionic 算法实现（`X = (0x5DEECE66D·X + 0xB) mod 2^48`，返回 `X>>17`），
  默认种子 = bionic 的 `0x1234ABCD330E`（库内只 import 了 `lrand48`，没有 `srand48`）；
* 每次调用前把**对象区 / 伪堆 / 栈 scratch 清零**并复位 RNG；
* 结果：`make_ckey(相同入参) == make_ckey(相同入参)` —— **完全可复现**（已实测字节相同）；
  `reseed=False` 则 nonce 递进，更接近真机连续调用。

性能：引擎构建 ~0.25 s，每次 `make_ckey` **~15 ms**（x86-64 主机）。

---

## 8. `getvinfo` 实测

### 8.1 本机生成样例（真·原生产出）

```
guid   = 8f2c1d34-5d6e-4f70-8a9b-0c1d2e3f4a5b
vid    = o4103duewfe
ts     = 1764... （当次 time()）
--01i47-pzIEIkiuSnyU4xyRtrV5A9En7auQXG1mECnpHXCVPwo9gEx6DPWSOw-6gBllloTh5CYMaieS7yAsfVpt9KWs8S3oXh-IFKjB05zqmaslLXIzQKTZbB8qXAc1GzfTi2Hpgf2ClN0k4gvHT4_-yKuZRhZWWAwsUdoKdDkAFRDPnVJz6opEJPo8RFua3Uct0rXvkw
```

### 8.2 请求

```
GET https://vv.video.qq.com/getvinfo?otype=json&vid=<vid>&defn=shd&defnswitch=1
    &charge=0&platform=10201&sdtfrom=v1010&device=33&appVer=9.04.80.32490
    &encryptVer=4.2&guid=<guid>&qimei=<qimei>&retry=0&ipstack=0&newnettype=1
    &flowid=1696804501&viptype=1&screeninfo=1080*1920&cKey=<ckey>
```

### 8.3 响应（4 种 cKey 取值，**结果完全一致**）

```
no-ckey          {"ip":"27.217.162.246","retry":1,"s":"f","em":85,"exem":-12,
                  "msg":"这个视频被外星人劫走，暂时看不了了~","type":-12,"code":"85.-12"};
garbage-ckey     {"ip":"27.217.162.246","retry":1,"s":"f","em":85,"exem":-12, ... "code":"85.-12"};
empty-ckey       {"ip":"27.217.162.246","retry":1,"s":"f","em":85,"exem":-12, ... "code":"85.-12"};
good-ckey-4.2    {"ip":"27.217.162.246","retry":1,"s":"f","em":85,"exem":-12, ... "code":"85.-12"};
```

其他候选 vid：

```
mzc00200x9k2q7f  em=61 exem=1  code=61.1   （无 cKey / 有 cKey 均同）
mzc00200a8k2q1e  em=61 exem=1  code=61.1   （有 cKey 亦同）
r4102i95xzo / b0015yzw8ab / o0045jh23kd / v0034grsdx1 / x4103giiwgg → em=85 type=-12
```

### 8.4 结论：**未证实**（不是"被拒绝"）

* 垃圾 cKey / 空 cKey / 我方 cKey **三者响应字节完全相同** ⇒ 该 vid 在 **进入 ckey 校验之前**
  就被 `em:85 / type:-12` 拒了（内容不可用 / 需登录 / 地域限制）。
* `em:61` 明确是"视频不存在"。
* 因此**无法用这批 vid 判定 ckey 是否被接受**——不是我们的 ckey 被判错，而是压根没走到那一步。
* 要闭环需要：一个**当次可播**的 `vid`（长视频，非短视频；`em:85/-12` 的短视频走 `getvinfo` 永远拿不到），
  或带上一个**有效登录态**（`vusession`/`access_token`）再测。

未完成原因（诚实记录）：本机只能从 `v.qq.com` 首页拿到 2 个短视频 vid，`get_playsource`
接口对本站 IP 直接 `ConnectionReset`，`/x/cover/*.html` 均为 95 KB 的 JS 壳（无 SSG 的 vid），
没有找到可播长视频 vid 的公开入口。

---

## 9. 剩余不确定点

1. **槽位语义**（置信度：中）——哪个槽对应 vid/platform/qimei。见 §5 `FIELD_MAP`。
   闭环方法：拿一个可播 vid + 真机日志（`TVKCKeyGenerator` 会打印
   `GenCkey version = … curTime = … assetIdForCKey = … platform = … ckey = …`），
   把真机 ckey 与本文档不同槽位填法的输出做比对。
2. **对称加密的具体算法与内置密钥**——未还原（也不需要：直接跑 .so 保真）。
   若要纯 Python 重写，建议从 `0x1e9a0` 那 64 字节常量的引用点下手（`GenCKey` 核心 `sub_5e58` 内部）。
3. **`--01` 前缀 + 尾部 4 字节** 的确切含义（非 crc32/adler32）。
4. **明文头部 `00 42` / `00 00 00 01` / `"mingB"`** 的语义。
5. **`GenCKey` 与 dex 的签名漂移**（§5）是否意味着真机 32 位路径其实走别的入口
   （例如 `taskEncrypt`）——需要真机动态验证。

---

## 10. 复现步骤

```powershell
# 依赖
python -m pip install unicorn pyelftools

# .so 从 TV APK 解包（若 _tv 目录被清空）
python -c "import zipfile;z=zipfile.ZipFile(r'F:\浏览器下载\APK\腾讯视频-TV-.apk');z.extract('lib/armeabi/libckeygenerator.so', r'D:\NET\ai\media-service\_tv')"

# 自检
$env:PYTHONIOENCODING="utf-8"
python -c "import sys;sys.path.insert(0,r'D:\NET\ai\media-service\replica');from server import ckey_native as K;print(K.ck_version());print(K.make_ckey('guid-1',vid='vid-1',platform='10201',ts=1764300000,encrypt_ver='4.2'))"
```


---

## 11. 手机版 arm64 与 TV 版 arm32 的差异（第二轮：手机版 ckey 5.1）

> 结论：**手机版已经跑通**。`make_ckey_phone()` 直接执行手机版
> `lib/arm64-v8a/libckeygenerator.so`，`getCKeyVersion()` 实测返回
> **`ckey.5104.5.1.002`**，产出 208 字符的 base64url 文本，同入参可复现。
> 但**两条链路的入参 ABI、输出格式、随机源全都不同**，不能互换。

### 11.1 两条链路对照

| 维度 | TV 版（第 10 章） | 手机版（本章） |
|---|---|---|
| 来源 APK | `腾讯视频-TV-.apk`（**只有 armeabi**） | `腾讯视频-手机.apk` |
| 库路径 | `lib/armeabi/libckeygenerator.so` | `lib/arm64-v8a/libckeygenerator.so` |
| 架构 | ARM32 Thumb-2 | AArch64 |
| 大小 | 140,616 | 329,616 |
| 版本串 | `ckey.42.2.2.1` @`.rodata+0x1ea4c` | **`ckey.5104.5.1.002`** @`.rodata+0x441bb`（实测确认） |
| `GenCKey` 地址 | `0xb12d`（Thumb，符号值带低位） | `0x1472c`（函数体 0x55c 字节） |
| `getCKeyVersion` | `0xb2fd` | `0x14c88` |
| 随机源 | `lrand48()`（无 `srand48` 导入 → 固定默认种子） | **`rand()` / `srand()`**（`lrand48` 不再导入） |
| 输出前缀 | `"--01"` + base64url | **无前缀**，纯 base64url 文本 |
| 输出样本长度 | 138 / 159 / 202（随入参变化） | 176 / 187 / 208（随入参变化） |
| 解码后 | 96~116 字节，含**明文可见**字段（u16 大端长度 + 大端时间戳） | **156 字节，全密文**（解不出明文，雪崩） |
| 时间戳来源 | `time()` 返回值（实测 `65 53 f1 00` = 1700000000 大端） | **入参 jlong `x3`**（不是 `time()`） |
| base64 字母表 | `A-Za-z0-9_-` @`0x1e9a8` | **同一张表** @`0x442ba` |
| 内置 64 字节常量 | `ba903a54…f248be8c3` @`0x1e9a0` | **完全相同的 128 hex 字符** @`0x44080` |
| 内置 MD5 痕迹 | `7MD5_CTX` @`0x20064` | `7MD5_CTX` @`0x45020` |

> 重要：**两版的 64 字节常量与 base64 字母表逐字节相同**（只是偏移不同）。
> 说明"内置密钥材料"跨版本复用，4.2→5.1 换的是**封装格式/入参协议**，不是密钥。

### 11.2 手机版 `GenCKey` 的 AArch64 ABI（反汇编实测）

```
Java_..._GenCKey @0x1472c   (AArch64, 0x55c 字节)
  stp x28,x27,[sp,#-0x60]! / add x29,sp,#0x50 / sub sp,sp,#0x980
  ldr x8,[tpidr_el0,#0x28]   → 栈保护 canary
  mov x25,x2 / mov x19,x0 / mov x24,x4 / mov w21,w5 / mov w20,w6 / mov w23,w7 / mov x22,x3
  ... 6 次 memset(0x100/0x80) + 6 次 GetStringUTFChars（字符串槽）
```

| 位置 | 类型 | 去向 | 说明 |
|---|---|---|---|
| `x0` | `JNIEnv*` | — | |
| `x2` | **jstring** | 缓冲 `sp+0x878` | 第 1 个字符串（= guid 嫌疑） |
| `x3` | **jlong** | 原样传给核心 | **curTime 时间戳** |
| `x4` | **jstring** | 缓冲 `sp+0x778` | 第 2 个字符串 |
| `x5` `x6` `x7` | `jint` | 核心实参 | 3 个整型（实测直接影响密文，见 §11.4） |
| 栈 `+0x00` | jstring | 缓冲 `sp+0x678` | |
| 栈 `+0x08` | jstring | 缓冲 `sp+0x578` | |
| 栈 `+0x10` | jstring | 缓冲 `sp+0x4f8` | **长度必须 8 或 16**（§11.3） |
| 栈 `+0x18` | jstring | 缓冲 `sp+0x478` | |
| 栈 `+0x20` | `jintArray` | 拷贝进 `sp+0x438` | 元素个数一并传入 |
| 栈 `+0x28` | `jint` | 核心实参 | **必须 ≤ 10**（§11.3） |

JNI 表步长在 AArch64 是 **8 字节**（`GetArrayLength` = idx 171 → `[env]+0x558`，
`GetIntArrayElements` = idx 187 → `+0x5d8`，两处实测吻合），与 arm32 的 4 字节不同。

### 11.3 两道"静默失败"闸门（最容易踩的坑）

手机版不满足条件时**不会报错**，而是返回 `NULL`/空串——很容易误判成"模拟器坏了"：

1. **`x3 <= 0` → 直接返回空**
   `0x9b74: cmp x19,#0 ; b.le 0x9c4c`（`x19` 就是 `x3`）。
   ⇒ 时间戳必须为正值。这也反证 `x3` 是 jlong 而非指针。

2. **栈 `+0x10` 那个字符串长度必须 8 或 16**
   `sub_cb7c` 内：
   ```
   0xd0a0 mov  x0, x21
   0xd0a4 bl   strlen
   0xd0a8 cbz  x0, ...        ; 0   → 跳过
   0xd0ac cmp  x0, #8
   0xd0b0 b.eq ...            ; 8   → 跳过
   0xd0b4 cmp  x0, #0x10
   0xd0b8 b.ne 0xd638         ; ≠16 → return -3
   ```
   实测：该缓冲里就是第 6 个字符串槽（`memset` 后 `GetStringUTFChars` 填入）。
   8 与 16 都合法（推测分别对应 64/128 位分组密钥），其它长度 → `sub_cb7c` 返回 `-3`
   → `sub_9a78` 得到空串 → `GenCKey` 返回 `NULL`。

3. **`+0x28` 那个 int 必须 ≤ 10**
   ```
   0xcca8 ldr  w28, [x29,#0x58]
   0xcce8 cmp  w28, #0xa
   0xccec b.gt 0xccdc          ; >10 → return -1
   ```
   实测扫 0..10 全部可跑；取值不同输出不同（≤10 是枚举/版本选择位）。

### 11.4 槽位灵敏度实测（哪一格影响什么）

固定其它入参，逐格替换后与基准对比（首次差异位置 / 长度变化）：

| 改动 | 结果 |
|---|---|
| `x2`（guid） | 长度 187→176，首位差异 @10 |
| `x3`（ts） | 首位差异 @0（全密文雪崩）；`ts=0` → 直接空 |
| `x4`（vid） | 长度 187→176，@10 |
| 栈`+0x00`（platform） | @53（较靠后） |
| 栈`+0x08` | @10 |
| 栈`+0x10`（ss） | **@138（只动尾部校验区）**；8↔16 只改变尾部 |
| 栈`+0x18` | @10 |
| `int[]` | @128（只动尾部） |
| `x5` / `x6` / `x7` | @21 / @32 / @21 |

推论（置信度：中）：
* 主体密文由 **guid + ts + vid + 栈+0x00/+0x08/+0x18 + 3 个 int** 决定；
* `ss` 与 `int[]` 只参与尾部校验 ⇒ **`ss` 用占位值大概率不影响服务端解密**
  （这对"拿不到真机 ss"是个好消息，但仍需真机样本才能确认）。

### 11.5 手机版输出结构

```
208 字符 base64url（字母表 @0x442ba，无 '=' 填充）
  → 解码 156 字节，全密文（时间戳不以下列形式出现：BE/LE 都搜不到）
  → 156 = 12 + 144（=12+9×16） 或 4+152，按 16 分组时余 12（未进一步确认）
```
对照 TV 版：`"--01" + base64url`、解码后**含明文**结构。
⇒ **手机版把 4.2 里那些明文头字段也一并加密了**，这是 5.1 的主要变化之一。

### 11.6 关于"`buf[0..3]=hex(cipherLen)` / `buf[4..7]=hex(ckeyLen)`" 这个布局

* dex 里 `getCKeyWithData` 确实按 `[4 字节 hex cipherLen][4 字节 hex ckeyLen][cipher][ckey]`
  解析（`temp/evidence/_evidence/play/CKeyFacade.smali:1656-1759`）。
* **但实测两条链路的 `GenCKey` 都不是这么返回的**：
  * TV 版返回 `--01…` 明文串；
  * 手机版返回 `EhKT3nh0gyD…` 这串 base64url。
  两者 `buf[0:4]` 都不是十六进制数字。
* ⇒ 那个 8 字节头是 **Java 侧 `getCKey(String,…)[B` 封装层**的产物，不是 native 的返回值。
  本模块的 `GenCKey` 结果可直接当 `cKey=` 用；`split_ckey_buffer()` 仍保留，
  供处理"带头"形态时使用。
* 附带发现（与 TV 版同样的版本漂移）：`.so` 导出符号是 `GenCKey`（大写 G），
  而 dex 声明的是 `genCKey`（小写 g），按 `dlsym` 名字匹配本该对不上。

### 11.7 用法

```python
from server.ckey_native import make_ckey_phone, ck_version_phone

print(ck_version_phone())          # ckey.5104.5.1.002
ck = make_ckey_phone(guid='8f2c1d34-5d6e-4f70-8a9b-0c1d2e3f4a5b',
                     vid='mzc00200x9k2q7f',
                     platform='10201',
                     ts=1764300000,
                     encrypt_ver='5.1')
# -> 'EhKT3nh0gyDPvie4ZBEi…'  208 字符，直接塞进 getvinfo 的 cKey
```

* `ts=None` → 用 `time.time()`；`ts` 必须是正数（§11.3）。
* `reseed=True`（默认）→ 每次调用前复位 `rand()` 与所有 scratch ⇒ **同入参同输出**；
  `reseed=False` → nonce 递进，模拟真机连续调用。
* 单次 `make_ckey_phone()` ≈ **16 ms**（x86-64 主机），引擎初始化 ≈ 0.3 s。
* `make_ckey()` 保留为 **TV 版** 的别名（旧代码不受影响），手机版用 `make_ckey_phone()`。

### 11.8 实测（按 lead 要求：不做真实可播验证）

只做"vid 是否存在"的探测，不抓任何账号：

```
GET https://vv.video.qq.com/getvinfo?otype=json&vid=<vid>
  mzc00200x9k2q7f → {"s":"f","em":61,"exem":1,"code":"61.1"}   # 不存在
  u0026ff4qk3m    → {"s":"f","em":61,"exem":1,"code":"61.1"}   # 不存在
  o4103duewfe     → {"s":"f","em":85,"exem":-12,"type":-12}    # 短视频，getvinfo 不服务
```
并且上一轮已验证：对同一个 vid，**垃圾 cKey / 空 cKey / 我方 cKey 三者响应逐字节相同**
⇒ 服务端在 ckey 校验之前就拒了，不可能用它来判定 ckey 对错。
可播列表与上传/登录态验证交由 lead 侧用真实 vid 完成。

### 11.9 手机版剩余不确定点

1. `ss`（栈+0x10，8/16 字符）的真实取值。实测只影响尾部校验区，
   但"只影响尾部"是在**占位值**下测出来的相对结论；真机值可能同时决定主体密钥。
2. `int[]`（`jintArray`）的元素含义：缺省用 `1..8`，实测只影响尾部。
3. `x5/x6/x7` 三个 int 的语义（实测直接进主体密文，改动即变）。
   怀疑其中包含 platform 的数字形式 / viptype / mode。
4. 156 字节密文的分组边界（12+9×16?），以及是否另有一段明文头。
5. 手机版是否也要求先 `CkeyMoudleInit`/`Registration`（本轮未跑初始化即出结果，
   说明 `GenCKey` 本身不强依赖初始化；但 `Registration` 的证书链校验对服务端是否必要未知）。
