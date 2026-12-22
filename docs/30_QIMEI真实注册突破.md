# 30 · QIMEI 真实注册：突破到"服务端接受请求"，卡在响应解密

> 本轮接续 `docs/29`。结论先行：
> 1. **推翻了上一轮的"输入无关"判断**：`U.r` 的输入（`String[]` 的构造方式）错了，导致 native 走早退分支。
> 2. **拿到了 native 自己构造的外层信封**（`{"cpt":"1","ext":...,"ky":...,"nn":...,"pms":...,"sn":...,"tm":...}`），
>    按 `z/e.smali` 的方式 POST 到 `https://snowflake.qq.com/ola/v2`，**服务端返回 `{"code":0,"data":"..."}`**
>    （此前 100+ 次猜测全部 `code:-1`）。这是协议还原的决定性突破。
> 3. **仍未拿到 qimei**：响应 `data` 是加密的（base64 → 80 字节），本轮未能解出密钥/算法；
>    同时 `native → Java z/e.p(cmd, body)` 回调在 Unicorn 里没有发生。
> 4. 因此**没有**新增 `replica/server/qimei_reg.py`，**没有**改 `qimei_gen.ensure_qimei` 的优先级，
>    **没有**伪造注册成功。`accounts.qimei` 保持现状。

---

## 1. 上一轮的关键错误：`String[]` 构造错了

`docs/29` §4 说 `ax/b.b()` 把 `ConcurrentHashMap` 拍平成 `String[]`，`temp/reverse/scripts/tools/qimei_reg_emu.py:user_info_pairs()`
把它实现成 **key/value 交替**的 30 元素数组。**这是错的。**

证据：`temp/reverse/dex/_off30/com/tencent/qimei/ax/b.smali:1034-1124`：

```smali
new-array v1, v0, [Ljava/lang/String;      # v0 = UserInfoType.MAX_TYPE_SIZE (= 15)
...
:cond_1cb
invoke-interface {v3}, Ljava/util/Map$Entry;->getValue()Ljava/lang/Object;
move-result-object v3
aput-object v3, v1, v4                     # v4 = parseInt(entry.getKey())
```

即：**数组长度恒为 15，下标就是 UserInfoType 的序号，元素只有 value，没有 key**。

正确构造（`temp/reverse/scripts/tools/qimei_reg_final.py:user_info_pairs()`）：

```python
vals = {0: APP_KEY, 1: "1", 2: "8.1.3.171", 6: "13", 9: "Pixel",
        10: "1", 12: "0", 14: "0"}
return [vals.get(i, "") for i in range(15)]
```

**实测差异**（同一套 emulator，只改这一处）：

| 数组 | native 构造的 `ext` | 服务端响应 |
|---|---|---|
| 错误（30 元素 k/v 交替） | `{"app_key":"0"}` | `{"code":0,"data":"..."}` |
| 正确（15 元素纯 value） | `{"app_key":"00000VAFHI3U915P"}` | `{"code":0,"data":"..."}` |

（两者都返回 `code:0`，但只有正确数组携带真实 appKey，才可能签出有效 qimei。）

复现：`python temp/reverse/scripts/tools\_probe_correct_array.py`。

---

## 2. 突破：native 自己构造了可被服务端接受的请求体

### 2.1 信封内容

`U.r`（`0xd20c4`）在执行过程中通过 `NewStringUTF` 产出的 JSON 字符串（1559 字符）：

```json
{
  "cpt": "1",
  "ext": "{\"app_key\":\"00000VAFHI3U915P\"}",
  "ky": "<base64, 256 字节二进制>",
  "nn": "0000000000000000",
  "pms": "<base64, 752 字节二进制>",
  "sn": "<32 字节 hex>",
  "tm": "<毫秒时间戳>"
}
```

捕获方式：`@_cn._handler("NewStringUTF")` 里打印 `read_cstr(x1)`，
证据文件：`tools/_qimei_body_correct_0.txt`。

### 2.2 服务端实测

```
POST https://snowflake.qq.com/ola/v2
Content-Type: application/json
body = <上述 1559 字符，原样>

HTTP 200
{"code":0,"data":"Cz5XzTU+W5B1gQxQnk2dI7c21PF8iT66VEy5/xUNB68eyLvh1vPuZw0w6l+aBqlUgAhAyxP4gn592QMtlYSSaJjbFzRelBbdVnZU9wgZtJw="}
```

对比 `docs/29` §9 的全部猜测请求（均 `{"code":-1,"data":""}`）：
**这次是唯一一次 `code:0`**，证明该 body 结构、字段、加密/编码格式全部正确。
连续 3 次 POST 得到 3 个不同的 `data`（每次 80 字节 base64），
说明服务端在**实时签发**新值（可能是新 qimei 或带随机 nonce 的密文）。

复现：`python temp/reverse/scripts/tools\_post_native_body.py`、`python temp/reverse/scripts/tools\_post_again.py`。

### 2.3 字段含义（已确认部分）

| 字段 | 长度 | 推断 |
|---|---|---|
| `cpt` | 1 字符 | 固定 `"1"`，大概率 cmd/协议版本 |
| `ext` | JSON 字符串 | `{"app_key":"<appKey>"}`，appKey 唯一出现位置 |
| `ky` | 256 字节（RSA-2048 密文） | 会话密钥；两次不同 body 的 `ky` 完全相同 ⇒ 模拟器里是确定性的 |
| `nn` | 16 hex 零 | nonce/填充 |
| `pms` | 752 字节 | 加密后的设备指纹/请求体 |
| `sn` | 32 字节 hex | 签名或会话 nonce |
| `tm` | 毫秒时间戳 | 实时性校验 |

---

## 3. 卡点：`z/e.p(cmd, body)` 回调没有发生

### 3.1 证据（全部可复现）

`python temp/reverse/scripts/tools\qimei_reg_final.py` 输出：

```
=== U.r 返回 ===
{"error":0,"msg":"","nct":0,"type":"net"}

=== 截获的 native -> Java z/e.p(cmd, body) ===
（无）

=== 关键 JNI 证据 ===
U.r 期间 JNI 查找数: 110
FindClass(z/e) 次数: 0
GetStaticMethodID(p) 次数: 0
U.r 期间查找的类: android/app/ActivityThread, android/content/Context,
  android/net/Uri, android/os/SystemProperties, android/provider/Settings$Secure,
  android/system/Os, android/view/SurfaceView, android/view/Window,
  android/view/accessibility/AccessibilityManager, java/lang/System,
  java/lang/Thread, java/net/NetworkInterface
```

- `FindClass` / `GetStaticMethodID` / `GetMethodID` 在 `ckey_qimei.py:2099/2078/2068` **都已经 hook 且返回非 NULL**；
  `temp/reverse/scripts/tools/qimei_reg_emu.py:157-159` 的 `CallStaticObjectMethod*` hook 也正确。
  native 调用过的静态方法可被完整记录（`stat`、`getProperty`、`currentApplication` 等），
  其中**没有 `p`**。
- 全程没有 `socket/connect/sendto` 调用。
- `U.n2(ctx, appKey, registry, true)` 里 native 确实调用了 `GetStringUTFChars(registry)`
  （LR=`0x66cd4`），但对 registry 缓冲区的 **CPU 读次数 = 0**
  （`UC_HOOK_MEM_READ` 钩子，`temp/reverse/scripts/tools/_probe_reg_reads.py`）。
  即注册表串被读取指针后没有真的解析，`z/e.p` 的 jmethodID 从未被解析出来。
- `U.n(Context, String, Object[], Z)`（传真 `Class[]`）在 `_off30` 里**没有任何 Java 调用方**
  （grep `U;->n(` 无结果），只有 `U.n2` 是唯一初始化入口。

### 3.2 `type:"net"` 信封的来源（精确到代码）

`U.r` 在 `0xd20c4`，经控制流平坦化状态机走到 `0xd2210` 调用核心执行函数 `0xdccac(w3=7)`，
随后由 `0x73120` 一带的 `std::string::append` 拼出信封。关键链条（用 `memmove` hook 抓到）：

```
memmove d=0x701fea31 s=0x15878("net") n=3   lr=0x1abdb4   ← 从 .rodata 取 "net"
memmove d=0x701fe34a s=0x701fe349 n=3       lr=0x1abca4
memmove d=0x701fe431 s=0x701fe381 n=5 "\"net\"" lr=0x1ac06c
memmove d=0x10001da53 s=0x701fe431 n=5 "\"net\"" lr=0x1ac06c
```

信封字符串由 `0x73120` 依次 append `"error":`、`"msg":`、`"nct":`、`"type":`，
由 `0x732c4` append `"net"`。

`Java` 侧 `z/d.smali:104-121` 在 `error==0` 时强制读 `"body"` 键；
该信封**没有 `body`**，因此抛 `JSONException` → `a/b` 保持 -1 → `b()` 返回 false
（`z/d.smali:441-472`）。所以 `type:"net"` **是失败信封，不是"需要网络"的正常信号**。

### 3.3 排除的假设（都实测过）

| 假设 | 实测结果 |
|---|---|
| `FindClass/GetStaticMethodID` hook 失效 | 否，已记录 110 次 JNI 查找，方法名回填正常 |
| `dlopen("libc.so")` 返回 NULL 导致早退 | 返回假 handle 后行为不变（`temp/reverse/scripts/tools/_probe_dlopen.py`） |
| `GetObjectArrayElement` 输入错误 | 修正后从早退分支进入"构造真实 body"分支（**关键突破**），但仍不调 `p` |
| 反模拟器检查（NetworkInterface / accessibility / qilogo.bmp / Thread.getStackTrace） | 逐项喂真机值，`type:"net"` 不变（`temp/reverse/scripts/tools/_probe_antienv.py`） |
| `system properties` 为空 | 打开 `TV_QIMEI_PROPS=1` 会在 `JNI_OnLoad` 直接崩溃（内存未映射），不可用 |
| `U.n` 传真 `Class[]` | 无效果，且 Java 侧从不调用 `U.n` |

---

## 4. 剩余卡点：响应 `data` 解密

服务端返回 `{"code":0,"data":"<base64(80 bytes)>"}`。
需要把它解成 SDK 期待的 `{"error":0,"body":"<json>","nct":N}` 才能取 `body["1"]`/`body["2"]`。

已排查：

- `.so` 里有 ChaCha20 常量 `expand 32-byte k!`（`0x179a0`），
  运行时在 `pc=0xc0cec` 被读入 ChaCha 状态（`temp/reverse/scripts/tools/_probe_chacha_read.py` 实测）。
- .so 里有 RSA PEM 的头/尾字面量（`0x14b3e` / `0x16acc` / `0x1714c` / `0x152d1`），
  **但 PEM body 不在文件里**，运行时内存里也搜不到 `MII*` / `BEGIN` 串。
- 请求 `ky` = 256 字节（RSA-2048 密文），两次不同 body 完全相同 ⇒ 会话密钥在模拟器里确定性。
- 用 `sn`/`tm`/`ky`/`pms` 的 MD5/SHA256、硬编码串
  （`plzdontcrackme85g`、`&FxU3k%clCon3@QJ`、`[V5QvWd*!OpzHtY*4`）作为 ChaCha20/AES 密钥
  暴力尝试均失败（`temp/reverse/scripts/tools/_try_decrypt.py`）。

下一步方向（未做）：
1. 在 Unicorn 里定位 `0xdccac` 内**处理 HTTP 响应的解密函数**，
   把真实 POST 响应喂进去，直接让 native 产出 `{"error":0,"body":...}`；
2. 或逆向 `ky` 的 RSA 私钥构造链（密钥 body 是运行时拼接/解密的），解出会话密钥后
   用 Python `cryptography` 解密 `data`。

---

## 5. 本轮新增/修改资产

| 文件 | 作用 |
|---|---|
| `docs/30_QIMEI真实注册突破.md` | 本文 |
| `temp/reverse/scripts/tools/qimei_reg_final.py` | 可复现探针：打印 native 构造的信封、JNI 证据、判定；`--post` 真发请求 |
| `temp/reverse/scripts/tools/_probe_correct_array.py` | 修正 `String[]` 后复现突破 |
| `temp/reverse/scripts/tools/_probe_dump_bodies.py` | 导出 native 构造的请求体 |
| `temp/reverse/scripts/tools/_post_native_body.py` | POST 导出 body，验证 `code:0` |
| `temp/reverse/scripts/tools/_post_again.py` | 连续 POST 验证服务端实时签发 |
| `temp/reverse/scripts/tools/_probe_reg_reads.py` | 证明 registry 串未被解析 |
| `temp/reverse/scripts/tools/_probe_antienv.py` | 排除反模拟器假设 |
| `temp/reverse/scripts/tools/_probe_chacha_read.py` | 定位 ChaCha20 常量读取点 `0xc0cec` |
| `temp/reverse/scripts/tools/_probe_memcpy_env.py` / `_probe_net_source.py` | 定位 `type:"net"` 信封构造链 |
| `temp/reverse/scripts/tools/_try_decrypt.py` | 响应解密候选密钥测试（全部失败） |

### 复现

```powershell
$env:PYTHONIOENCODING="utf-8"
python temp/reverse/scripts/tools\qimei_reg_final.py            # 打印信封 + JNI 证据
python temp/reverse/scripts/tools\qimei_reg_final.py --post     # 真发 ola/v2，打印响应
python temp/reverse/scripts/tools\_probe_correct_array.py       # 修正 String[] 后的突破点
python temp/reverse/scripts/tools\_post_native_body.py          # 验证服务端 code:0
```

---

## 6. 判定标准对照

| 标准 | 状态 |
|---|---|
| 截获 native 回调的 `(cmd, body)` | ❌ 未发生（`FindClass z/e` = 0 次） |
| 用它 POST ola/v2 得 `error=0` + `"1"`/`"2"` | ⚠️ 用 **native 自己构造的 body** POST 得 `code:0`（协议突破），但 `data` 未解密，无 qimei |
| 连续两次得到不同 qimei36 | ❌ 无法验证 |
| 写进 `accounts.qimei` 后 getvinfo 正常 | ❌ 未执行（保持本地生成） |

**任何伪造的"注册成功"均未写入。** `qimei_gen.ensure_qimei` 保持现状（本地生成，服务端已接受）。

---

# 第二轮（接 GOAE 修复）：越界写定位 + 拿到完整信封 + 解密卡点归位

> 本轮结论先行：
> 1. **`PC=0x4efec` 的 `UC_ERR_WRITE_UNMAPPED` 不是 native 越界写，是模拟器缺陷**：
>    `__errno` 单元 `0x31001000` 正好落在已映射区 `[0x31000000,0x31001000)` 之后一字节。
>    修好后**故障消失**，`U.r` 正常返回。`X1=0x100000a52` 与故障无关。
> 2. **同类第二个缺陷**：假 `jmethodID` 空间 `0x1D000000` 未映射，导致
>    `TV_QIMEI_PROPS=1` 时 `JNI_OnLoad` 在 `0x9a818` 读未映射。修好后
>    **props 可以打开**，`ro.build.version.sdk` 能喂真值。
> 3. **本轮真正的突破**：`U.r` 第一个参数 **`Z`** 决定走哪条分支。
>    `Z=0` → 失败信封 `{"error":0,"msg":"","nct":0,"type":"net"}`；
>    `Z=1` → **返回完整请求信封（1581 字节）**。
>    生产注册路径 `al/p.smali:540` 传的正是 `Z=1`（`const/4 v1, 0x1`）。
> 4. **响应解密仍未解出**，但把两个函数定位纠正了（`0xd8cd4` 是解析器不是解密器，
>    `0xdccac` 是扁平化主引擎不是 ChaCha20），并从 smali 拿到 SDK 对称解密的
>    确切形状（AES，**key == IV**，走 native `U.a(I,[B,[B,[B)` @`0xd0a20`）。
> 5. **没有伪造任何 qimei**；没有新增 `replica/server/qimei_reg.py`；
>    `qimei_gen.ensure_qimei` 保持本地生成。

---

## 7. 越界写定位：`0x4efec` 是我们自己的 errno 单元

### 7.1 反汇编（`temp/reverse/scripts/tools/_dis_0x4e.py`）

```
.text vaddr=0x4e130 off=0x4e130 size=0x19cd54

0x4efd0  stp   x29, x30, [sp, #-0x20]!
0x4efd4  str   x19, [sp, #0x10]
0x4efd8  mov   x29, sp
0x4efdc  mov   w19, w0            <-- w0 = errno 值
0x4efe0  bl    #0x1eafe0          <-- __errno()
0x4efe4  mov   x8, x0             <-- x8 = errno 单元地址
0x4efe8  mov   x0, #-1            <-- 返回 -1
0x4efec  str   w19, [x8]          <-- ***崩溃点***
0x4eff0  ldr   x19, [sp, #0x10]
0x4eff4  ldp   x29, x30, [sp], #0x20
0x4eff8  ret
```

这是 bionic 标准的 **“`*__errno()=err; return -1;`”尾码**。
故障时 `X8=0x31001000`，正是 `__errno` 的返回值，不是 native 算出来的指针。

### 7.2 根因：`0x31001000` 未映射

`replica/server/ckey_qimei.py`（修复前）：

```python
VM_TBL   = 0x31000000
VM_SIZE  = 0x1000
ENV_ERRNO = 0x31001000        # <-- 恰好是 [0x31000000, 0x31001000) 的下一个字节
...
for a, n in ((TCB_BASE, TCB_SIZE), (VM_TBL, VM_SIZE), (TMP_BASE, TMP_SIZE)):
    self._map(a, n)           # 只映射到 0x31000FFF
```

即 `0x31001000` **从来没被映射**。任何一次 libc 失败路径都会写崩。

### 7.3 修复

`replica/server/ckey_qimei.py::QimeiEmu._setup_mem` 增加 `(ENV_ERRNO, 0x1000)`。

### 7.4 修复前后实测（`python temp/reverse/scripts/tools\qimei_find_fault.py`）

修复前：

```
native 失败: CKeyError native call failed: Invalid memory write (UC_ERR_WRITE_UNMAPPED)
  fault: Invalid memory write (UC_ERR_WRITE_UNMAPPED)
  PC=0x4efec LR=0x4efe4
  X0  = 0xffffffffffffffff
  X1  = 0x100000a52        <-- 与故障无关的残留值
  X8  = 0x31001000         <-- __errno 返回
```

修复后：

```
native r() -> 0x4200fd40
  ret: {"error":0,"msg":"","nct":0,"type":"net"}
```

**结论：`X1=0x100000a52` 不是“被当成指针的整数”，`0x4efec` 也不是 native 写坏内存。**
真正触发它的是上游某个 libc 调用返回 `-1`（日志里是 `/etc/xcpuinfo` / `/proc/self/oom_adj`
的 `openat` 失败），然后走了 errno 尾码。

---

## 8. 第二个同类缺陷：假 jmethodID 不可解引用（`0x9a818`）

### 8.1 现象

打开 `TV_QIMEI_PROPS=1` 后 `JNI_OnLoad` 直接失败：

```
File "replica\server\ckey_qimei.py", line 2609, in _jni_onload
    e.call(JNI_ONLOAD_ADDR, [e.vm, 0])
server.ckey_native.CKeyError: native call failed: Invalid memory read (UC_ERR_READ_UNMAPPED)
```

### 8.2 反汇编

```
0x9a810  ldur  x8, [x29, #-0x88]
0x9a814  ldur  x9, [x29, #-0x90]
0x9a818  ldr   x8, [x8, x9, lsl #3]     <-- 崩溃
0x9a81c  ldr   x9, [x24, #0x30]
0x9a820  ldr   x9, [x9]
0x9a824  cmp   x9, x8
```

故障寄存器：`X8 = 0x1d000050`，`X9 = 0`。
`0x1d000050` 正是上一条日志里 `GetStaticMethodID  u ()Ljava/lang/String;  -> 0x1d000050` 的返回值。

### 8.3 根因

真实 ART 里 **`jmethodID` 就是 `ArtMethod*`**，可以解引用。
而我们的模拟器把 methodID 做成纯整数 `0x1D000000 + seq*0x10`，且
**从未映射这块地址**（`replica/server/ckey_qimei.py::mid_for`）。

### 8.4 修复

```python
MID_BASE = 0x1D000000          # 假 jmethodID/jfieldID 空间（必须可读）
MID_SIZE = 0x100000
...
for a, n in (..., (MID_BASE, MID_SIZE)):
    self._map(a, n)
```

### 8.5 修复后实测（`python temp/reverse/scripts/tools\_probe_props_fault.py`）

```
_USE_PROPS = True
JNI_OnLoad ok
   [FindClass] com/tencent/qimei/uin/U
   [GetStaticMethodID] u ()Ljava/lang/String; -> 0x1d000050
   [prop] get('ro.build.version.sdk') = '28'
```

---

## 9. `__system_property_get`：RO 属性现在能喂真值

- 门在 `replica/server/ckey_qimei.py:132`：`_USE_PROPS = os.environ.get("TV_QIMEI_PROPS") == "1"`。
- 第 1 轮记录的“打开 `TV_QIMEI_PROPS=1` 会在 `JNI_OnLoad` 崩溃”**真正原因是 §8 的 methodID 未映射**，
  与属性值本身无关。修 §8 后 props 可以正常启用。
- `SYSPROPS` 表（`ckey_qimei.py:1143-1187`）已含：
  `ro.build.version.sdk=28`、`ro.product.device=OnePlus5`、`ro.product.board=msm8998`、
  `ro.build.version.release=9`、`ro.build.fingerprint` 等 30+ 项。
- 本轮新增 `TV_QIMEI_SDK` 覆盖（用于把 prop 与 `U.r` 的 `SDK_INT` 实参对齐）：

```powershell
$env:TV_QIMEI_PROPS="1"; $env:TV_QIMEI_SDK="33"; $env:TV_QIMEI_SDK_RELEASE="13"
```

**重要**：即使 `ro.build.version.sdk` 返回空，`U.r` 也**不会**因此崩溃（§7 已证明崩溃是 errno 单元）。
sdk 只影响 native 内部的分支/字段，不构成“垃圾指针”。

---

## 10. 本轮真正的突破：`U.r` 的第一个参数 **`Z`**

### 10.1 两个 Java 包装

`temp/reverse/dex/_off30/com/tencent/qimei/uin/U.smali`：

| 行 | 方法 | 传给 native `r` 的 Z | 代码 |
|---|---|---|---|
| 187-237 | `a(String,int,String,int,String)` | **`1`**（`const/4 v1, 0x1`，第 195 行） | `r(Z, SDK_INT, p1, p2, p3, b(), p4)` |
| 239-289 | `a(String,String,int,int)` | **`0`**（`const/4 v1, 0x0`，第 247 行） | `r(Z, SDK_INT, p2, p1, p3, b(), "")` |

### 10.2 实测对照（同一套模拟器，只改 Z）

`python temp/reverse/scripts/tools\qimei_reg_final2.py --compare`：

```
========================================================================
=== U.r(Z=0) 返回 41 字符 ===
  {"error":0,"msg":"","nct":0,"type":"net"}
  NewStringUTF 信封数: 1
  FindClass(z/e) 次数: 0

========================================================================
=== U.r(Z=1) 返回 1573 字符 ===
  {"cpt":"1","ext":"{\"app_key\":\"00000VAFHI3U915P\"}","ky":"MRdeeu3IGGe4Ng6qZ...
  NewStringUTF 信封数: 1
  FindClass(z/e) 次数: 0
```

**`Z=1` 时 `U.r` 返回的就是完整请求信封** —— 这正是判定标准里的“body 非空”。
（第 1 轮之所以一直只看到 `type:"net"`，是因为所有探针都传了 `Z=0`。）

### 10.3 生产路径证据：`al/p.smali:540`

```smali
.line 72
invoke-static {v2, v4, v0, v3, v1}, Lcom/tencent/qimei/uin/U;->a(Ljava/lang/String;ILjava/lang/String;ILjava/lang/String;)Ljava/lang/String;
move-result-object v1
const-string/jumbo v0, "4"
```

`al/p` 是 REGISTER 命令的协议类；它用的就是 **5 参数 → Z=1** 那个重载。
（`aj/a.smali:185`、`al/g.smali:806`、`au/e.smali:368`、`ay/e.smali:916` 等用的是 4 参数 → Z=0，
它们把结果直接喂给 `z/d` 解析 `{"error","body","nct"}`。）

### 10.4 连带的观测

- 信封 1581 字节，`ky` = 344 b64 chars = **256 字节**，`pms` = 1024 b64 chars = **768 字节**
  （第 1 轮记录的 752 字节是旧探针读法，以本轮 768 为准）。
- 我们的假 jstring 默认 `maxlen=1024`，会把 1581 字节的信封截断到 1023；
  `temp/reverse/scripts/tools/qimei_reg_final2.py` 里已改成按实际长度分配，否则 Java 侧拿到的返回值是残缺的。
- 每次 POST 的 `tm`、`sn` 都不同，`ky`/`nn` 相同。

---

## 11. 响应解密：定位校正 + 本轮已排除项

### 11.1 校正一：`0xd8cd4` 是**结果信封解析器**，不是解密函数

`.rodata` 交叉引用（`temp/reverse/scripts/tools/_xref_rodata.py`，adrp+add 扫描）：

```
0x16379 'error'  <- 0xd8d0c
0x16d64 'type'   <- 0xd8d6c
0x1453c 'nct'    <- 0xd8db0
0x14951 'body'   <- 0xd755c     (在 0xd7554..0xd7590 里作为“取哪个 key”的 csel 操作数)
0x14827 'msg'    <- 0xd756c
0x14d40 'local'  <- 0xd74bc
0x174a5 'sever'  <- 0xd74b0
0x15878 'net'    <- 0xd74d8
```

`0xd74d0 cmp x9, #0xc8` + `csel x1, ... "net"`：**`0xc8` = HTTP 200**。
即这段就是“按 HTTP 状态码挑 `type`（`local`/`sever`/`net`）并取 `body`/`msg`”的逻辑，
与 `temp/reverse/dex/_off30/com/tencent/qimei/z/d.smali:91-192`（`getInt("error")` → 0 则
`getString("body")`，否则 `getString("type")`+`getString("msg")`；再 `getLong("nct")`）**完全一致**。

所以 `0xd8cd4` **不是 ChaCha20 解密入口**；第 1 轮把它当成“JSON 解析 + 解密”是不准确的。

### 11.2 校正二：`0xdccac` 是扁平化主引擎，不是 ChaCha20

`temp/reverse/scripts/tools/_probe_dccac_args.py`（hook `0xdccac` 入口，U.r(Z=1) 期间 18 次调用）：

```
#0  lr=0xd2218  w3=0x7  w4=0x21  x5=0x701ffe70     <- U.r 的命令分发；w4=0x21=33=SDK_INT
#2  lr=0xd728c  w3=0x5  w4=0x21
#4  lr=0x60a8c  w3=0xa  w4=0x0
#6  lr=0x60d34  w3=0xe  w4=0x0
#10 lr=0xd825c  w3=0x2  w4=0x0
#16 lr=0x60b28  w3=0xb  w4=0x0
```

同一函数被 `w3` 当作命令号反复进入（7=U.r、5、2、0xa、0xb、0xe、0xf），
且 `U.r` 的第一条调用就是 `0xd2218 bl 0xdccac(w3=7, w4=SDK_INT)`。
**它是控制流扁平化后的总引擎**，ChaCha20 常量只是它内部被用的一个表。

### 11.3 拿到 SDK 的对称解密确切形状（关键资产）

`temp/reverse/dex/_off30/com/tencent/qimei/t/a.smali`：

```smali
# t/a.a(String b64, String key)  —— 第 48-80 行
invoke-static {p0, v0}, Landroid/util/Base64;->decode(Ljava/lang/String;I)[B   # v0 = 2
invoke-virtual {p1, v1}, Ljava/lang/String;->getBytes(Ljava/lang/String;)[B     # key = UTF-8
invoke-static {p0, p1, v0}, Lcom/tencent/qimei/t/a;->a([B[BI)[B

# t/a.a([B,[B,I)  —— 第 82-123 行
invoke-static {p2, p1, p1, p0}, Lcom/tencent/qimei/uin/U;->b(I[B[B[B)[B        # native 优先
# 若 native 返回 null，回退：
new SecretKeySpec(p1, "AES")
new IvParameterSpec(p1)                                                        # ***IV == key***
Cipher.getInstance("AES/CBC/PKCS5Padding").init(p2, key, iv)
```

- `Base64.decode(s, 2)`：flag `2` = `NO_WRAP`（标准字母表，不是 URL_SAFE），
  与服务端 `data` 里的 `+` `/` 一致。
- `U.b(I,[B,[B,[B)` 只是 `U.a(I,[B,[B,[B)` 的 Java 包装（`U.smali:461-489`），
  实参顺序 = `(mode, key, iv, data)`。
- **`key == IV`** —— 这是第 1 轮试 AES 时漏掉的关键约束。

### 11.4 用 native 自己当 oracle（`0xd0a20`，`U.a(I,[B,[B,[B)`）

`temp/reverse/scripts/tools/_try_native_decrypt.py`：`mode=1` 恒返回非 NULL；`mode=2`（DECRYPT）在
key/padding 不对时返回 **NULL**（PKCS5 校验失败）。所以 `mode=2 + 非NULL` 就是
“密钥正确”的判定器。

本轮试过而**全部失败**（都是 NULL 或不可读）：

| 尝试 | 规模 | 结果 |
|---|---|---|
| `0xd0a20(mode=2, key=key, iv=key, data)`，6 个候选串 × {原文,md5,sha256} × 3 个样本 | 216 组 | 0 命中 |
| 全内存 AES-ECB / AES-CBC(iv=0) / **AES-CBC(iv=key)**，16/32B 滑窗 | **2 290 675 字节** | 0 命中 |
| 补扫 OBJ 竞技场 / JNI 表 / HOOK 区 | 265 600 字节 | 0 命中 |
| 信封派生密钥（`ky`/`pms` 的 `[:16]/[:32]/[-16:]/[-32:]`、其 md5/sha256、`sn` hex、`nn`、`tm`、appKey） | 27 个候选 | 0 命中 |

扫描覆盖区间（`temp/reverse/scripts/tools/_probe_session_key2.py` 实测打印）：

```
扫 heap 125984 字节 / tmp 6571 / tcb 4096 / stack 2097152 / mmap 8192
扫 so_data0x1efa40 30144 / so_data0x1fa510 18536 / obj 68992 / jni 131072 / hook 65536
```

**结论：会话密钥不是可达内存里连续 16/32 字节的裸 AES 密钥**，或者响应根本不是 AES-CBC。
（`ky` 256B / `pms` 768B 都是 16 的倍数，块长证据仍指向分组密码。）

### 11.5 `popen` 是新增线索

`temp/reverse/scripts/tools/qimei_reg_emu.py` 的 libc 导入去重表里出现 `popen`（第 1 轮没有记录），
配合 `fopen('/data/data/com.tencent.qqlive/files/qilogo.bmp')`。
下一步值得查 `popen` 执行了什么命令（可能参与设备指纹/密钥派生）。

---

## 12. 卡点精确定位（不是“response 解不开”这么笼统）

本轮把“为什么 native 不自己完成全流程”钉到了具体调用图：

1. **native 从不调用注册给它的 Java 网络回调。**
   `U.r` 期间 `FindClass(com/tencent/qimei/z/*)` = **0 次**（上面 --compare 实测打印），
   而注册表 `k4 = com/tencent/qimei/z/e#p`、`k5 = z/c#s`、`k6 = z/b#g`。
   `CallStaticObjectMethodV` 只出现 `currentActivityThread / currentApplication /
   getNetworkInterfaces / getProperty / stat / statvfs / lstat`。
2. **native 也不自己发 socket。** `qimei_reg_emu.py` 全量日志里没有
   `socket/connect/sendto/recvfrom/getaddrinfo`（本轮 Z=0/Z=1 都验过）。
   但确实调用了内部 `0xba0c0`（“net_bridge”）：

   ```
   net_bridge 0xba0c0 lr=0xd7610 x0=0x41008000 x1='00000VAFHI3U915P' x2=0x1 x3=0x701fe5c0 x4=0x701fea30
   ```

   `0xba0c0` → `0xb976c` → `0xb8614`，是一条 C++ 内部抽象调用（`0xba110` 处
   `stp x8,x9` 构造 vtable、`0xba170 blr x8` 虚调用）。
3. **失败落点**：`0xd75d0` 分支把期望状态写成 `0xc8`(200)，调用 `0xba0c0`
   拿回空响应后，`0xd7590 bl 0xd8cd4` 用空响应解析出
   `{"error":0,"msg":"","nct":0,"type":"net"}`。

   ```
   0xd75d4  mov   w8, #0xc8            ; 期望 HTTP 200
   0xd758c  mov   x0, x21              ; error 值
   0xd7590  bl    #0xd8cd4             ; 结果信封解析/渲染
   ```

即：**要么让 native 真的走通 0xba0c0 那条内部网络抽象，要么在 Java 侧补上
`z/e.p` 的 JNI 回调语义**。这是下一轮该攻的点，不是“继续猜 AES 密钥”。

---

## 13. 本轮资产

| 文件 | 作用 |
|---|---|
| `temp/reverse/scripts/tools/qimei_reg_final2.py` | **一键复现**：`--compare` 对照 Z=0/Z=1；`--post` 真发 ola/v2 |
| `temp/reverse/scripts/tools/_dis_0x4e.py` / `temp/reverse/scripts/tools/_dis_any.py` | 反汇编指定地址（ELF 段表 + capstone） |
| `temp/reverse/scripts/tools/_probe_props_fault.py` | 复现并 dump `0x9a818` props 崩溃寄存器 |
| `temp/reverse/scripts/tools/_probe_fail_path.py` | 沿 x29 链回溯失败信封的调用者；Z=0/1 对照 |
| `temp/reverse/scripts/tools/_probe_hookfns.py` | hook `0xd8cd4 / 0xda448 / 0xdb380 / 0xba0c0 / 0xdccac` 并 dump 实参 |
| `temp/reverse/scripts/tools/_scan_jsonfn.py` / `temp/reverse/scripts/tools/_xref_rodata.py` | 扫 `error/type/nct/body/msg/net/q16/q36` 的 rodata 引用 |
| `temp/reverse/scripts/tools/_probe_resp_func.py` | 确认 Z=0 命中 `0xd7288`/`0xd7590`，Z=1 只命中 `0xd7288` |
| `temp/reverse/scripts/tools/_try_native_decrypt.py` | 用 native `0xd0a20` 当 oracle 试候选密钥（含 mode 判定） |
| `temp/reverse/scripts/tools/_probe_session_key.py` / `_probe_session_key2.py` | 全内存滑窗找 AES 会话密钥（ECB/CBC-iv0/CBC-ivkey） |
| `temp/reverse/scripts/tools/_probe_key_derived.py` | 信封派生密钥 + OBJ/JNI/HOOK 补扫 |

### 复现

```powershell
$env:PYTHONIOENCODING="utf-8"
python temp/reverse/scripts/tools\qimei_reg_final2.py --compare   # Z=0 失败信封 vs Z=1 完整信封
python temp/reverse/scripts/tools\qimei_reg_final2.py --post      # 真发 ola/v2，打印 code/data
python temp/reverse/scripts/tools\qimei_find_fault.py             # 证明 0x4efec 故障已消失
python temp/reverse/scripts/tools\_probe_props_fault.py           # 证明 props 可以在 JNI_OnLoad 之后正常读
```

---

## 14. 判定标准对照（第二轮）

| 标准 | 状态 | 证据 |
|---|---|---|
| `U.r` 返回**非空 body（信封）** | ✅ 达成 | `--compare`：Z=1 返回 1573-1581 字节信封；Z=0 返回 41 字节失败信封 |
| 信封被服务端接受（`code:0`） | ✅ 达成 | `--post`：`200 {"code":0,"data":"<80B b64>"}`，多次不同（实时签发） |
| 解出 `{"error":0,"body":"..."}` | ❌ 未达成 | §11.4：216 组 native-oracle + 229 万字节内存扫描 + 27 组派生密钥全失败 |
| body 里有 `"1"`/`"2"` 或 `q16`/`q36` | ❌ 未达成 | 同上 |
| 连续两次得到不同 qimei36 | ❌ 无法验证 | —— |
| 写进 `accounts.qimei` 后 getvinfo 仍 `s=o em=0`、`fhd br=197` | ❌ 未执行 | 没有真实 qimei，不做无效写入 |

**本轮没有新增 `replica/server/qimei_reg.py`，没有修改 `qimei_gen.ensure_qimei`，
没有向 `accounts.qimei` 写入任何伪造值。**

### 下一步（按性价比排序）

1. **攻 `0xba0c0` 内部网络抽象**：hook `0xb976c` / `0xb8614` 的虚调用目标，
   看它期待哪个 C++ 接口对象；很可能对应 Java 侧 `z/e.p`（注册表 k4）。
   只要让它调用成功一次，native 就会自己解密并产出 `{"error":0,"body":...}`。
2. **补齐 `U.n2` 的注册表消费语义**：注册串已被 `GetStringUTFChars` 读出
   （实测 1023 字符，`[[class,method,sig,key],...]`，与
   `temp/reverse/dex/_off30/com/tencent/qimei/q/a.smali:346-467`、`ax/a.smali:6-446` 一致），
   但 native 之后没有 `FindClass(z/e)`，说明它把注册表存起来后**在本次 U.r 里没用到**。
3. 查 `popen` 执行的命令（§11.5）。
