# 28 · `dsextinfo` 还原（`TPDataTransportMgr.getGlobalAccessibleNativeInfo(11)`）

> 目标：还原 `getvinfo` 请求里 `dsextinfo` 参数的真实取值。
> 结论先说：**index=11 不是常量、不是设备指纹，是「P2P / 下载策略」运行时状态串**；
> 结构已经完全还原，具体数值取决于进程内的 P2P 配置与统计，**纯服务端无法忠实复现**。
> 实测该参数对 `s/em/br/fl.fi` 无任何可观测影响（见 §8 与 `temp/reverse/scripts/tools/dsext_baseline.py`）。

---

## 0. 结论速览

| 问题 | 结论 | 证据 |
|---|---|---|
| Java 声明在哪 | `classes15.dex` → `Lcom/tencent/thumbplayer/core/datatransport/api/TPDataTransportMgr;`，**不是 native 方法**（普通静态方法，转发给 Bridge） | `tools/dexscan.py TPDataTransportMgr`；`temp/reverse/dex/_off15x/.../api/TPDataTransportMgr.smali:698` |
| 真正的 native 方法 | `TPDownloadProxyNative.getGlobalAccessibleNativeInfo(I)[B` | `temp/reverse/dex/_off15x/.../jni/TPDownloadProxyNative.smali:5317` |
| 实现在哪个 .so | `libDownloadProxy.so`（**不是** `libTPCore-tvideo.so`），用 `RegisterNatives` 动态注册 | `JNI_OnLoad @0x403784` → `0x4036cc`（`RegisterNatives`，36 个方法） |
| index=11 是什么 | `GetDownloadStrategyExtinfo()`，返回形如 `sourcetype=%d&abtest=%d&p2p=%d&…&seed_num=%d&nat_type=%d&uin=%llu&ip_type=%d&punch_ability=0` 的 **URL query 片段** | `0x3bc4f4` 分发表 → `0x3bc5b8` → `0x3fd150` |
| 分类 | **运行时统计/配置**（P2P 模式、打洞状态、nat 类型、账号 uin、IP 栈类型） | 反汇编里只有全局变量读取 + `to_string/insert/append`，无任何 `Build.*`/`ANDROID_ID`/MAC |
| 能否服务端复现 | **不能忠实复现**，只能按默认值近似；缺的是 App 进程内的 P2P/网络运行时状态 | 见 §7 |
| 对 getvinfo 的影响 | 无（不带 / 空串 / 随机值，`s=o em=0 br/fl` 全一致） | `temp/reverse/scripts/tools/dsext_baseline.py`（lead 已跑） |

**一句话**：`dsextinfo` 是播放器把「本机 P2P 加速能力与策略」捎带给服务端的信息，
服务端目前不校验；我们默认**不发送**（保持现状），需要时可用 `REPLICA_DSEXTINFO=model` 打开近似值。

---

## 1. 调用链（Java → JNI → native）

```
temp/reverse/dex/_off15/com/tencent/qqlive/tvkplayer/vinfo/d/j.smali
  2486  const/16 p1, 0xb                       ← index = 11
  2489  invoke-static {p1}, TPDataTransportMgr->getGlobalAccessibleNativeInfo(I)
  2493  const-string/jumbo v4, "dsextinfo"
  2495  invoke-interface {v2, v4, p1}, Map->put
        │
        ▼
TPDataTransportMgr.getGlobalAccessibleNativeInfo(I)        (classes15.dex, smali:698)
        │  TPDataTransportFactory.getInstance().getDataTransportMgr()
        ▼
ITPDataTransportMgrBridge.getGlobalAccessibleNativeInfo(I)  (接口)
        ├── TPDataTransportMgrWrapper.getGlobalAccessibleNativeInfo  (smali:1509)   ← 本地（默认）
        └── TPDataTransportRemoteMgrWrapper.getGlobalAccessibleNativeInfo (smali:2182) ← 走 AIDL 到 :service 进程
        │
        │  ★ 门禁：if (!isNativeInit()) return "";        (smali:1513-1540, 日志 "native not loaded!")
        ▼
TPDownloadProxyNative.getGlobalAccessibleNativeInfo(I)[B   (smali:5317, native 声明)
        │  System.loadLibrary("DownloadProxy") → libDownloadProxy.so
        ▼
libDownloadProxy.so : Java_... 由 JNI_OnLoad 动态注册 → 0x404ac0
        ▼
TVKDLProxy_GetGlobalAccessibleNativeInfo(int) @0x3bc4f4   (GlobalInfo.cpp:488)
        ▼  switch(index)
GetDownloadStrategyExtinfo() @0x3fd150                   (GlobalInfo.cpp:4249)
```

要点：
1. **`TPDataTransportMgr` 本身没有 native 方法**。`dexscan` 显示它的 32 个方法全部有 `code_off`
   （只有 `ITPDataTransportMgrBridge` 是 `abstract`）。所以「Java 侧 native 声明」在
   `TPDownloadProxyNative`，签名是 `(I)[B`（返回 `byte[]`，再经
   `TPDLProxyUtils.byteArrayToString` 转字符串）。
2. 类名出现在 9 个 dex（7/8/9/10/13/14/15/29/31），但**只有 `classes15.dex` 有 class_def**
   ——其余 8 个只是字符串引用（`tools/dexscan.py` 的 `DEFINE` 输出只有 classes15）。
3. 有个**提前返回空串**的门禁：`isNativeInit()==false` 时 Java 层直接 `return ""`。
   也就是说「播放器 native 还没 init」时，真机发出的 `dsextinfo` 就是**空串**。

---

## 2. JNI 入口是怎么定位的（没有 JNI 名字符号）

`libDownloadProxy.so` 的 `.dynsym` 里**没有** `Java_com_tencent_..._TPDownloadProxyNative_...`，
只有 10 个混淆名 `Java_J_N_Mxxxx`。真正机制是 `JNI_OnLoad` 里 `RegisterNatives`：

```
0x403784 JNI_OnLoad
  → 0x4036cc(env)
      0x4036dc  x1 = "com/tencent/thumbplayer/core/datatransport/jni/TPDownloadProxyNative"  (0x922d6)
      0x4036ec  blr [vtable+0x30]      ; FindClass
      0x40370c  blr [vtable+0x6b8]     ; RegisterNatives(env, clazz, table@0x725820, 0x24)
      0x403728  x2 = "Register downloadProxy methods failed"
```

方法表在 `0x725820`，共 **0x24 = 36** 项，每项 24 字节 `{name, sig, fnPtr}`。
用 `.rela.dyn` 反查（`temp/reverse/scripts/tools/dump_qwords.py` 看到的是 `(r_offset, r_info=0x403, r_addend)` 三元组）：

```
r_offset=0x725b20  addend=0xd3b25  → "getGlobalAccessibleNativeInfo"
r_offset=0x725b28  addend=0xa13d9  → "(I)[B"
r_offset=0x725b30  addend=0x404ac0 → ★ 函数指针
```

`(0x725b20-0x725820)/24 = 32`，即第 33 项（0-based 32）。

`0x404ac0` 本体（JNI 桥，26 条指令）：

```
0x404ae0  mov  w0, w2          ; jint index
0x404aec  mov  x8, sp          ; sret
0x404af0  bl   0x3bc4f4        ; std::string TVKDLProxy_GetGlobalAccessibleNativeInfo(int)
0x404b0c  bl   0x4025dc        ; NewByteArray + SetByteArrayRegion
```

> 顺带确认：C 导出 `TPDataTransport_GetGlobalAccessibleNativeInfo`（`0x417b84`，236 字节）
> 是**另一条路**（走 `GetTPDataTransportFactory()` 的虚表 `+0x80`），Java 不走它。
> 两条路最终都落到「按 index 取全局信息」，但 Java 走的是 TVK 层的 `0x3bc4f4`。

---

## 3. 分发表（`0x3bc4f4` = `TVKDLProxy_GetGlobalAccessibleNativeInfo`）

```
0x3bc51c  sub  w8, w0, #8       ; w8 = index-8
0x3bc520  cmp  w8, #6
0x3bc528  b.hi 0x3bc56c         ; index<8 或 index>14 → 走「逐值比较」分支
0x3bc52c  adrp x9, 0xf2000
0x3bc530  add  x9, x9, #0xf9b   ; 跳转表 @0xf2f9b（7 个字节）
0x3bc534  adr  x10, 0x3bc544
0x3bc538  ldrb w11, [x9, x8]
0x3bc53c  add  x10, x10, x11, lsl #2
0x3bc540  br   x10
```

`0xf2f9b` 的 7 个字节 = `00 1b 03 1d 0a 20 06`（`temp/reverse/scripts/tools/so_bytes.py`）：

| index | 表项 | 目标地址 | 目标行为 |
|---|---|---|---|
| 8 | 0x00 | `0x3bc544` | `to_string(1)` → **常量 `"1"`** |
| 9 | 0x1b | `0x3bc5b0` | `to_string(0x227bf4())` → 能力位掩码 |
| 10 | 0x03 | `0x3bc550` | `0x227ba8()` → 配置字符串 |
| **11** | **0x1d** | **`0x3bc5b8`** | **`0x3fd150` = `GetDownloadStrategyExtinfo()`** |
| 12 | 0x0a | `0x3bc56c` | 落到通用分支 → `snprintf("%d", bool)` → `"0"/"1"` |
| 13 | 0x20 | `0x3bc5c4` | `to_string(0x227c28())` = `to_string(2*flag)` |
| 14 | 0x06 | `0x3bc55c` | `0x252640()` + `0x3b4fa0` |

`index ≤ 7` 或 `> 14` 落到 `0x3bc56c` 起的逐值比较：

```
0x3bc56c  cmp w19, #4 ; b.gt 0x3bc648
  index 2 → 0x3bc67c  ( *(0x718268)+0x28 + +0x48 → "%d" )
  index 3 → 0x3bc58c  ( *(0x718268)+0x20 + +0x30 + +0x40 → "%d" )
  index 5 → 0x3bc698  ( *(0x7180e8) → "%d" )
  index 0/1/4 → 0x3bc6d4   ← default
0x3bc648  cmp w19, #5 ; cmp w19, #0xc
  index 12 → 0x3bc658 ( "%d" of bool from 0x22d468() )
  index 6/7/其它 → 0x3bc6d4
```

**default 分支 `0x3bc6d4` 的日志自报身份**（`temp/reverse/scripts/tools/so_trace.py 0x3bc6d4`）：

```
0x3bc814  x2 = "TVKDownloadProxy.cpp"
0x3bc818  x4 = "TVKDLProxy_GetAdaptiveInfo"
0x3bc81c  x5 = "[adaptive]key:%d, value:%s bps, start_speed:%d, ratio[last trans:%d, speed trans:%d]"
```

即：**0/1/4/6/7/>14 → `GetAdaptiveInfo(key=index)`（返回建议码率 bps 数字）**。
另外 `index 6/7` 会写一个全局 `*(int*)0x71b058 = (index==6)`。

所有分支共用的收尾日志（`0x3bc5d0`）：

```
0x3bc810 x1 = "tpdlcore" ; x2 = "TVKDownloadProxy.cpp" ; x4 = "TVKDLProxy_GetGlobalAccessibleNativeInfo"
0x3bc81c x5 = "get info:%d %s" ; w6 = index ; x7 = 结果串
```

---

## 4. index 表（App 侧证据 + native 分支，双向对齐）

App 里有 6 处调用 `getGlobalAccessibleNativeInfo`，参数名是**明写的**，可以直接对上 native 分支：

| index | App 侧调用点 | App 侧参数名/用途 | native 分支（`0x3bc4f4`） | 一致性 |
|---|---|---|---|---|
| 0 | `TVKVodAdaptiveDefinitionFeature.smali:62`（`getSuggestedBitrate()`） | 建议码率，解析失败回落 `"-1"` | default → `GetAdaptiveInfo(0)` 返回 bps 数字 | ✔ 语义吻合 |
| 8 | `vinfo/d/j.smali:279` | JSON 键 **`sdrp`**（`ak.a(str,0)` 转 int） | `to_string(1)` → 常量 `"1"` | ✔ 恒为 1 |
| 9 | `TVKVodChaCha20DrmFeature.smali:221`、`TVKVodTXVDrmFeature.smali:1122` | Map 键 **`ssv`**（DRM/加密方案支持位掩码） | `to_string(0x227bf4())` → `1/5/9/13` | ✔ 位掩码 |
| 10 | `vinfo/d/j.smali:309` | JSON 键 **`ssk`**（字符串） | `0x227ba8()` → 配置字符串 | ✔ 字符串 |
| **11** | **`vinfo/d/j.smali:2486-2495`** | **`dsextinfo`** | **`GetDownloadStrategyExtinfo()`** | ✔ **`ds`=download strategy, `ext`=extinfo** |
| 12 | `vinfo/c/d.smali:1677`、`vinfo/d/h.smali:3069`（`"1".equals(...)`） | 布尔开关 | `snprintf("%d", bool)` → `"0"/"1"` | ✔ |
| 13 | `vinfo/d/j.smali:331` | JSON 键 **`spenclv`**（`ak.a(str,0)` 转 int） | `to_string(2*flag)` | ✔ int |
| 2/3/5 | — | 未在 App 侧找到调用 | 全局配置求和 → 数字 | 未使用 |
| 14 | — | 未在 App 侧找到调用 | 字符串 | 未使用 |

`index 9` 的位掩码算法（`0x227bf4`，24 字节，纯函数）：

```asm
ldrb w8,[*(0x717f70)] ; a
ldrb w9,[*(0x717f78)] ; b
cmp  w8,#0 ; mov w8,#5 ; csinc w8,w8,wzr,ne   ; w8 = (a!=0) ? 5 : 1
cmp  w9,#0 ; orr w10,w8,#8 ; csel w0,w8,w10,eq ; w0 = (b==0) ? w8 : w8|8
```

→ 取值集合 `{1,5,9,13}`，即「两种能力位（bit2=4、bit3=8）的组合」，最低位恒为 1。
这与 App 里 `drm = drm|1` 再取 `ssv` 的用法吻合（见 `TVKVodChaCha20DrmFeature.smali:150-230`）。

> 说明：`TPDataTransportEnum$GlobalAccessibleNativeInfo` 是一个
> **`@Retention(SOURCE)` 的注解**（`temp/reverse/dex/_off15x/.../api/TPDataTransportEnum$GlobalAccessibleNativeInfo.smali:18-20`），
> 只用来给常量做编译期标记，dex 里**没有**任何常量表；所以上表的权威来源只能是 .so 的分发表。

---

## 5. index=11 的完整结构（`GetDownloadStrategyExtinfo` @ `0x3fd150`）

函数自报身份（`0x3fd540-0x3fd57c`）：

```
x2 = "GlobalInfo.cpp" ; x4 = "GetDownloadStrategyExtinfo" ; x5 = "temp: %s" ; w3 = 0x1099 (4249)
```

### 5.1 门禁

```asm
0x3fd174  ldr  x10, [*(0x71ae90)]     ; → 0x72343d  (.data, 初值 0x01)
0x3fd17c  ldrb w9,  [x10]
0x3fd180  cbz  w9, 0x3fd5a4           ; 关掉 → 返回空串
0x3fd5a4  adrp x1, 0xdb000 ; add x1,#0xe9a   ; = 0xdbe9a = ""（空串，已验证该字节为 0）
```

### 5.2 拼接顺序（全部是 `std::string::insert(0,…)` / `append`，无 `snprintf` 分支）

| 步骤 | 代码地址 | 追加内容 | 取值来源 |
|---|---|---|---|
| 1 | `0x3fd1b0-0x3fd208` | `sourcetype=%d` | `*(u8*)*(0x71ae98)` → `0x76052f`（**.bss**，初值 0） |
| 2 | `0x3fd22c-0x3fd290` | `&abtest=%d` | `*(i32*)0x721074`（.data 初值 **-1**） |
| 3 | `0x3fd2b4-0x3fd318` | `<P2P 子串>`（若首字符不是 `&` 先补一个 `&`） | `0x400e0c()` = `GetStrategyExtInfo()`（`p2p_mode_info.cpp:128`） |
| 4 | `0x3fd31c-0x3fd380` | `&seed_num=%d` | `*(i32*)0x72018c`（.data 初值 **20**） |
| 5 | `0x3fd3a4-0x3fd404` | `&nat_type=%d` | `*(u8*)0x724fbc`（.data 初值 **5**） |
| 6 | `0x3fd428-0x3fd488` | `&uin=%llu` | `0x27a538()`（单例 getter）→ `+0xbe8` 取 `u64`（登录账号 uin） |
| 7 | `0x3fd4ac-0x3fd508` | `&ip_type=%d` | `(0x3f82cc() & 1) ? 1 : 3`（IP 栈类型） |
| 8 | `0x3fd52c` | `&punch_ability=0` | **常量** |

最终形态：

```
sourcetype=<S>&abtest=<A>&p2p=<±1>[&ps=..][&punch=..][&speed=..]&seed_num=<N>&nat_type=<T>&uin=<U>&ip_type=<I>&punch_ability=0
```

### 5.3 第 3 步的 P2P 子串（`0x400e0c` = `GetStrategyExtInfo`）

```asm
0x400e74  "&p2p=%d"                       ; w4 = 1，或 -1（若 0x3f78ec()==0 且 (0x3f8174()&1)==0）
0x400ea0  cmp  x8,#0x3d                   ; *(0x76b958) < 61 就跳过明细
0x400ed0  "punch"  ← 0x400c84()
0x400f60  "ps"     ← 0x400b40()
0x401008  "speed"  ← 0x400d24(*(0x7187c8), *(0x719ad8))
0x401074  "%s&%s=%s"                      ; 对 std::map 的每个 kv：cur = cur + "&" + k + "=" + v
0x401120  "p2p_mode_info.cpp" / "GetStrategyExtInfo" / "extInfo: %s" / line 0x80
```

`std::map` 字典序 → 明细顺序是 `ps`、`punch`、`speed`。

### 5.4 字段语义小结

| 字段 | 语义 | 类别 |
|---|---|---|
| `sourcetype` | 数据源类型（P2P/CDN 调度用） | 运行时配置 |
| `abtest` | ABTest 分组 id（默认 -1 = 未命中） | 运行时配置（服务端下发） |
| `p2p` / `ps` / `punch` / `speed` | P2P 是否可用、打洞能力、打洞状态、测速结果 | **运行时统计**（依赖真实网络/NAT） |
| `seed_num` | 种子数（默认 20） | 运行时配置 |
| `nat_type` | NAT 类型（默认 5） | **设备所在网络环境派生** |
| `uin` | 登录账号 uin（未登录 0） | 账号派生 |
| `ip_type` | IP 栈类型（1 或 3） | **网络环境派生** |
| `punch_ability` | 打洞能力，本版本写死 0 | 常量 |

---

## 6. 为什么说它「不是设备指纹」

反汇编 `0x3fd150` + `0x400e0c` 的全部字符串引用（`temp/reverse/scripts/tools/so_trace.py --out` + grep `; "`）只有：

```
"sourcetype=" "&abtest=" "&p2p=%d" "&seed_num=" "&nat_type=" "&uin=" "&ip_type="
"&punch_ability=0" "punch" "ps" "speed" "%s&%s=%s"
"GlobalInfo.cpp" "GetDownloadStrategyExtinfo" "temp: %s"
"p2p_mode_info.cpp" "GetStrategyExtInfo" "extInfo: %s"
```

**没有** `Build.MODEL` / `ANDROID_ID` / `getMacAddress` / `/proc` / `Settings.Secure` / 任何哈希。
所有输入都是「进程内全局变量 + 账号 uin + 网络状态」，所以：

- 换一台**同型号**手机，值可能不同（P2P 统计、NAT 类型、ip_type 不同）；
- 同一台手机**每次播放**也可能不同（`ps/punch/speed` 是实时统计）；
- 与 `guid` / `qimei` / `cKey` 那套**设备身份体系无关**。

---

## 7. 能不能在纯服务端复现？

### 7.1 结构：能（已完全还原）

见 §5，`replica/server/dsext.py` 里 `build_dsextinfo()` 就是这个公式。

### 7.2 数值：不能忠实复现

缺的是**进程内运行时状态**，具体三项：

| 缺什么 | 为什么拿不到 | 影响字段 |
|---|---|---|
| ① `TPDataTransportMgr.init()` 之后才有的 native 全局（`0x76052f`、`0x72343d`、`0x721074`、`0x72018c`、`0x724fbc`） | 这些是 .so 的 `.data/.bss`，由 App 启动 + 服务端下发的播放器配置写入；我们只有静态初值 | `sourcetype` `abtest` `seed_num` `nat_type` |
| ② P2P 引擎实时统计（`0x400e0c` 的 `punch/ps/speed`，以及 `*(0x76b958)>=61` 的门槛） | 需要真实的 P2P 会话、STUN 打洞、测速结果 | `p2p/ps/punch/speed` |
| ③ 真机网络栈判定（`0x3f82cc`、`0x3f78ec`、`0x3f8174`） | 依赖当前 WiFi/蜂窝、IPv4/IPv6 可达性、NAT 类型探测 | `ip_type`、`p2p` 的正负号 |

另外还有一个**「可能本来就是空串」**的因素：`TPDataTransportMgrWrapper` 里
`if (!isNativeInit()) return "";`。若 `getvinfo` 发生在播放器 native init 之前，
真机发出的就是空串（此时 `Map.put("dsextinfo","")` 仍然会发送空值）。

**结论**：只能按「静态默认值」近似：

```
sourcetype=0&abtest=-1&p2p=1&seed_num=20&nat_type=5&uin=<账号uin或0>&ip_type=1&punch_ability=0
```

这个近似值**没有任何证据表明服务端会校验**，所以默认**不发送**（见 §9）。

---

## 8. 实测：它对 getvinfo 没有影响

`temp/reverse/scripts/tools/dsext_baseline.py`（lead 跑，同一账号同一 vid，`defn=fhd`，只改 `dsextinfo`）：

```
不带               s=o em=0 br=197 fl=[(sd,36,1),(hd,79,1),(shd,127,0),(fhd,197,1)]
空串               s=o em=0 br=197 同上
"0"                s=o em=0 br=197 同上
"1_0|0|-|0|0|0|0|0|0|0|0"  s=o em=0 br=197 同上
随机 32 hex        s=o em=0 br=197 同上
'{"a":1}'          s=o em=0 br=197 同上
```

与 `docs/26` §2 的「26 个参数逐项补齐，一个字节都没变」一致。
所以**不要为了"更正确"去硬凑**——默认关闭注入。

本轮又用**模型值**独立复核了一次（`temp/reverse/scripts/tools/dsext_probe.py --vid i0032qxbi2v --account-id 11`）：

```
不带 dsextinfo   s=o em=0 br=127 sent=None
空串             s=o em=0 br=127 sent=''
近似值(模型)      s=o em=0 br=127 sent='sourcetype=0&abtest=-1&p2p=1&seed_num=20&nat_type=5&uin=0&ip_type=1&punch_ability=0'
  三次的 fl 完全一致：[(sd,36,1),(hd,79,1),(shd,127,1)]
```

→ **注入模型值不会破坏现有链路**（`s=o em=0`），但也没有任何收益，故仍默认关闭。

---

## 9. 本轮改了什么

| 文件 | 内容 |
|---|---|
| `replica/server/dsext.py` | 新增。`build_dsextinfo()` 按 §5 公式生成；`resolve_dsextinfo()` 读环境变量 `REPLICA_DSEXTINFO`，**默认 `off` → 返回 `None`（不注入）** |
| `replica/server/vinfo_phone.py` | `merged` 里加 4 行：仅在 `resolve_dsextinfo()` 返回非 `None` 时 `setdefault("dsextinfo", …)` |
| `temp/reverse/scripts/tools/dsext_probe.py` | 新增。打印 index 表 + 生成值 + （可选）用它真打一次 getvinfo |
| `temp/reverse/scripts/tools/_dsext_switch_selftest.py` | 新增。验证开关真的生效：`model` → 注入、`off` → 不注入 |
| `tools/dexscan.py` | 新增。最小 dex 解析器，判断「类在哪个 dex 被定义」+ 列方法/`ACC_NATIVE`（避免对 34 个 dex 全跑 baksmali） |
| `temp/reverse/scripts/tools/so_syms.py` / `so_trace.py` / `so_dis.py` / `plt_map.py` / `find_ptr.py` / `dump_qwords.py` / `xref.py` / `so_str.py` / `reloc_at.py` / `where.py` / `so_bytes.py` | 新增。定点分析 .so 的小工具（不整份反汇编） |
| `docs/28_dsextinfo还原.md` | 本文 |

开关用法：

```powershell
# 默认：不发送 dsextinfo（保持现有可用链路）
python temp/reverse/scripts/tools\dsext_probe.py --vid i0032qxbi2v --account-id 11

# 打开近似值注入（模型值，非真机值）
$env:REPLICA_DSEXTINFO="model"
```

> **容器注意**：`replica/Dockerfile` 是 `COPY . .` 把代码打进镜像的，`docker-compose.yml`
> 只挂载了 `./data`。所以新增的 `server/dsext.py` 在**已运行的 `tvk-replica` 容器里不存在**，
> 需要 `docker compose up -d --build` 才生效。因为默认关闭，不重建也**不会**改变现有行为。

---

## 10. 复现命令

```powershell
$env:PYTHONIOENCODING="utf-8"

# 1) 类定义在哪个 dex（classes15），以及是不是 native
python tools\dexscan.py TPDataTransportMgr

# 2) JNI 符号
python temp/reverse/scripts/tools\so_syms.py getGlobalAccessibleNativeInfo      # → libDownloadProxy.so 的 C 导出
python temp/reverse/scripts/tools\plt_map.py libDownloadProxy.so 0x6e66c0       # PLT → 符号名

# 3) 入口 → 分发表 → index 11
python temp/reverse/scripts/tools\so_trace.py libDownloadProxy.so 0x4036cc --max 60     # RegisterNatives + 类名
python temp/reverse/scripts/tools\dump_qwords.py libDownloadProxy.so 0x7d240 0x7d290    # .rela.dyn 里的方法表项
python temp/reverse/scripts/tools\so_trace.py libDownloadProxy.so 0x404ac0 --max 40     # JNI 桥
python temp/reverse/scripts/tools\so_trace.py libDownloadProxy.so 0x3bc4f4 --max 30     # 分发表
python temp/reverse/scripts/tools\so_bytes.py  libDownloadProxy.so 0xf2f9b 7            # 跳转表字节
python temp/reverse/scripts/tools\so_trace.py libDownloadProxy.so 0x3fd150 --max 340    # GetDownloadStrategyExtinfo
python temp/reverse/scripts/tools\so_trace.py libDownloadProxy.so 0x400e0c --max 420    # GetStrategyExtInfo（P2P 子串）
python tools\reloc_at.py  libDownloadProxy.so 0x71ae90 0x71ae98    # 全局指针指向哪
python temp/reverse/scripts/tools\where.py     libDownloadProxy.so 0x72343d 0x76052f    # .data / .bss
python temp/reverse/scripts/tools\so_bytes.py  libDownloadProxy.so 0x721074 4           # 静态初值 -1
```

---

## 11. 存疑 / 没做完的

1. **index 2/3/5/14 的语义没定**：App 侧没有调用点（只有 0/8/9/10/11/12/13 被用到），
   只确认它们分别返回「全局配置求和 → `%d`」「配置字符串」。对 `dsextinfo` 无影响。
2. **`uin` 的宿主对象没定性**：`0x27a538()` 是单例 getter（`__cxa_guard` + 静态对象
   `0x72be40` + `__cxa_atexit` 注册），`+0xbe8` 处按 `u64` 读。没找到类型信息（无 RTTI 名字），
   但从「账号 uin」的语义 + `to_string(unsigned long long)` 看只能是登录态 uin。
3. **`sourcetype` / `nat_type` 的写入点没定位**：只找到 2 处读引用（`0x388848`、`0x3fd174`），
   写入应该来自配置解析（`ParseServiceConfig` / `LoadUnixConfig`），走的是别的指针。
   静态初值分别是 `0`（.bss）和 `5`（.data）。
4. **真机实测缺一次**：如果有真机/抓包，`dsextinfo` 的实际取值可以直接从请求体里读到，
   用来校准 §7 的近似值。目前只能给结构 + 默认值。
5. `libTPCore-tvideo.so` 里**没有**这个 JNI（它的 dynsym 只有 409 个符号，无 `TPDataTransport*`）；
   真正实现在 `libDownloadProxy.so`（7.4 MB，内部静态链入了整个 P2P/download 引擎）。
