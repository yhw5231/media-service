# 29 · QIMEI 注册协议还原（`snowflake.qq.com/ola/v2`）

> 目标：纯服务端向腾讯注册一个新 QIMEI，拿到真的 qimei16 / qimei36。
> 本轮结论：**协议主体（请求体字段表、设备字段来源、响应结构、qimei 落点）已完整还原；
> 但"外层信封 + 签名/加密 + 真正的传输"在 `libqimei.so` 里，本轮未能复现，
> 因此纯服务端注册仍不可行。** 下面每一条都标了证据位置；卡点写在第 11 节，不含糊。

---

## 0. 一句话结论

| 问题 | 结论 |
|---|---|
| `ola/v2` 收什么 | 一个 **JSON 对象**（`[]` 和非 JSON 一律 400）。正常请求体由 **Java 侧 `al/d.a(appKey)` 构造**，然后交给 native `uin/U.r(...)`；native 负责外层（appKey/cmd/签名/加密）并真正发出 |
| AES 密钥 | **网络请求体不加密**。`t/a;->b(plain,key)` 的 AES/CBC 只用于**本地 KV 存储**（`ad/*` 四个类），与 `ola/v2` 无关。这是对上一轮文档的**更正** |
| 加密层次 | 字段级？整体？—— **Java 层没有加密**；`z/e.p` 原样 `POST` `p1` 字符串。加密（若有）在 native 内部 |
| 响应解析 | `{"error":<int>,"body":"<json 字符串>","nct":<long>}`；失败是 `{"error":<int>,"type":"...","msg":"..."}`。**qimei16 = body 里的键 `"1"`，qimei36 = 键 `"2"`**（回退键 `q16`/`q36`）。**明文，不解密** |
| appid/appKey | **`00000VAFHI3U915P`**（腾讯视频主 appKey）。另有 COS 子 SDK 用的 `0AND0VEVB24UBGDU` |
| 设备指纹 | 需要（机型/厂商/androidId/oaid/进程名/APK 签名摘要…），但**这些都能在服务端伪造或从 APK 算出**，不是卡点 |

---

## 1. 请求链路全景（Java → native）

```
al/g.smali:661        al/d.a(appKey)                 ← 构造请求体 JSON（纯 Java，明文）
al/g.smali:786-806    CMD.REGISTER.b()/a() = 1 / 18
                      U.a(appKey, body, 1, 18)
uin/U.smali:239-289   → native  r(Z, SDK_INT, cmd, body, maxBody, String[], "")
                        ↑ 真正发请求；返回响应信封字符串
al/g.smali:814-823    new z/d(<返回串>)               ← 解析响应
z/d.smali:26-314      {"error":..,"body":..,"nct":..} / {"error":..,"type":..,"msg":..}
al/g.smali:919        aq/f.a(appKey, z/d->d)          ← 从 body 里取 qimei
aq/f.smali:64-110     al/c.a / al/c.b                 ← 键 "1" / "2"（回退 "q16"/"q36"）
```

### 1.1 传输原语（Java 侧）

`com/tencent/qimei/z/e.smali:135-341` `p(I Ljava/lang/String;)Ljava/lang/String;`：

```java
// 第 1 个参数（int）完全没用到；URL 与 body 都由调用方决定
URL url;
if (!w/a.a.isEmpty())                       // w/a.a = appKey（字段，不是方法）
    url = au/a.a(appKey).b.n;               // 每个 appKey 的"自定义 URL"（策略配置里）
if (url.isEmpty())
    url = ae/c.a ? "https://test.snowflake.qq.com/ola/v2"
                 : "https://snowflake.qq.com/ola/v2";
// 固定：POST, connectTimeout=30000, readTimeout=10000,
//       Content-Type: application/json, doInput/doOutput, 不跟随重定向
//       body = p1 原样 write  →  没有额外 header，没有签名头
```

**证据**：`z/e.smali:146-216`（URL 选择 + `Content-Type: application/json`）、
`:236-346`（`OutputStreamWriter.write(p1)`）。

这个方法带 `@com.tencent.qimei.q.b` 注解 → 它**不是给 Java 调的**，是 native 通过
`RegisterNatives` 反调 Java 的"HTTP 兜底实现"（见 §6）。

---

## 2. 请求体字段表（`al/d;->a(Ljava/lang/String;)Ljava/lang/String;`）

`com/tencent/qimei/al/d.smali:494-1078`。键是**数字字符串**，值是字符串；键 `"12"` 是
一个**嵌套 JSON 对象的字符串**（不是对象）。

| 键 | 取值 | 证据（al/d.smali 行） |
|---|---|---|
| `"1"` | `as/a.b()` → `al/n.g` = **channelID**（`IQimeiSDK.setChannelID` 设置；默认 `""`） | 533-540；`al/n.smali:6100-6104` |
| `"2"` | `context.getApplicationInfo().targetSdkVersion` | 542-565 |
| `"3"` | `as/a.c()`（受策略开关 `av/a->h` 控制，关则 `""`） | 567-604 |
| `"4"` | `U.a("ro.product.board")`（native 读系统属性，见 §3 表 0x0d） | 606-619 |
| `"5"` | 固定 `""` | 621-626 |
| `"6"` | 策略配置 `aw/b->p`；为空则 `ah/p.a(7, ah/b)`（7 号设备项） | 628-710 |
| `"7"` | 条件成立时 `ah/p.a(1, ah/i)`，否则 `""`（开关 `av/a->o`） | 712-771 |
| `"8"` | 条件成立时 `ah/p.a(2, ah/j)`，否则 `""`（开关 `av/a->p`） | 773-832 |
| `"9"` | `ah/o.a()` —— 设备标识项（OAID/oaid 类，见 §3 表 0x06） | 834-841 |
| `"10"` | 条件成立时 `ah/p.a(4, ah/l)`，否则 `""`（开关 `av/a->q`） | 843-902 |
| `"11"` | 条件成立时 `ah/p.a(5, ah/n)`，否则 `""`（开关 `av/a->r`） | 904-963 |
| `"12"` | **嵌套 JSON 字符串**，见 §2.1 | 1030-1037 |
| `"13"` | `as/a.f()` → `al/n.h`（另一个宿主可设的串，默认 `""`） | 965-972 |
| `"14"` | `w/c.g()` | 974-981 |
| `"15"` | `ae/g.b`（APK/渠道信息缓存串） | 984-1023 |
| `"16"` | `ae/g.c` | 1017-1028 |
| `"19"` | `w/c.t()` | 1039-1046 |

> 注：`"12"` 插在最后写，但键名是 12（顺序无关）。

### 2.1 嵌套对象 `"12"`（`al/d;->a(w/c, ah/o, an/b)`，`al/d.smali:6-492`）

| 键 | 取值 | 行 |
|---|---|---|
| `harmony` | 反射 `com.huawei.system.BuildEx.getOsBrand()`，等于 `"harmony"` → `"1"` 否则 `"0"` | 15-62 |
| `clone` | `w/c.q()` ? `"1"` : `"0"`（是否克隆/多开） | 64-81 |
| `containe` | `w/c.f()`（容器/虚拟空间标识） | 83-90 |
| `oz` | `ah/o.d()`（设备指纹 OZ 主值） | 92-99 |
| `oz2` | `ah/o.e()`（OZ 副值） | 101-108 |
| `oo` | 开关 `av/a->v` 打开时 `ah/p.a(9, ah/e)`，否则 `""` | 110-160 |
| `kelong` | `an/b.a()` ? `"1"` : `"0"` | 162-179 |
| `ip` | `ah/o.c()` | 181-188 |
| `multiUser` | `ae/f.a(context)` | 190-206 |
| `bod` | `U.a("androidId")` | 208-221 |
| `brd` | `U.a("ro.product.brand")` | 223-236 |
| `dv` | `U.a("ro.product.device")` | 238-251 |
| `firstLevel` | `U.a("ro.product.first_api_level")` | 253-266 |
| `manufact` | `U.a("ro.product.manufacturer")` | 268-281 |
| `name` | `U.a("ro.product.name")` | 283-296 |
| `host` | `U.a("ro.build.host")` | 298-311 |
| `kernel` | `w/c.o`，为空则 `U.d()`（native `u()`） | 313-343 |
| `pre` | `w/a.h()` = `ApplicationInfo.flags`（int→字符串） | 345-356；`w/a.smali:1351+` |
| `av` | `w/a.f()` —— 设备 UA 串（内部把 `\|` 转成 `%7C`） | 358-365；`w/a.smali:831-1234` |
| `ch` | `w/a.a()` —— **APK 签名摘要**（读 `sourceDir` 的 ZIP EOCD `0x06054b50` → 签名块） | 367-374；`w/a.smali:20-111`；`ae/a.smali:212+` |
| `svr` | `w/a.c()`（当前进程名）或 `w/a.e()`（包名），取最后一个 `:` 之后 | 376-430 |
| `fit` | `w/a.d()` = `PackageInfo.firstInstallTime`（long） | 432-439；`w/a.smali:620+` |
| `jv` | `as/d.getSdkVersion()` | 441-452 |
| `ubsa` | `ah/o.b` ? `"1"` : `"0"` | 454-470 |

---

## 3. 设备属性命令表（`com/tencent/qimei/s/b`，Base64+反转混淆，已解出）

`U.a(String)` 的参数就是这张表里的字符串；`s/b.a(int)` 返回它。
证据：`s/b.smali` 的 `<clinit>`（`s/a.a(b64, map, prev, idx)`）+ `s/b.a(String)` 的
`Base64.decode(..,2)` → `reverse()`。

| idx | 字符串 | idx | 字符串 |
|---|---|---|---|
| 0x01 | `qimei` | 0x0d | `ro.product.board` |
| 0x02 | `qimei36` | 0x0e | `ro.product.brand` |
| 0x03 | `QIMEI_DENGTA` | 0x0f | `ro.product.device` |
| 0x04 | `BEACON_QIMEI_1` | 0x10 | `ro.product.first_api_level` |
| 0x05 | `qimei_v2` | 0x11 | `ro.product.manufacturer` |
| 0x06 | `oaid` | 0x12 | `ro.product.name` |
| 0x07 | `imei` | 0x13 | `ro.build.host` |
| 0x08 | `imsi` | 0x14 | `com.tencent.qimei.sdk.QimeiSDK` |
| 0x09 | `mac` | 0x15 | `beaconIdSrc` |
| 0x0a | `cid` | 0x16 | `https://staticfile.qq.com/qimei/qimeisdk-web/latest/fingerprint.js` |
| 0x0b | `updateQimei` | 0x17 | `sys.tencent.win.qimei` |
| 0x0c | `androidId` | 0x18 | `sys.tencent.model` |
| | | 0x19 | `sys.tencent.guid` |

复现：`python temp/reverse/scripts/tools\qimei_sb_decode.py`

---

## 4. 传给 native 的 userInfo 数组

`uin/U.a(appKey, body, cmd, max)` 内部先 `ax/b.a(appKey)`，再把 `ax/b.b()`
（`ConcurrentHashMap`）拍平成 `String[]` 一起交给 native。
键是 `UserInfoType.toString()`，而 `toString()` 返回枚举的 `value`（= 序号）。

证据：`ax/b.smali:181-2099`（`b()` 填 map）、`:795-799`（`TYPE_APP_KEY` ← appKey）、
`:769`（`TYPE_SDK_VERSION` ← 硬编码 `8.1.3.171`）；
`UserInfoType.smali:56-537`（clinit，`<init>(name, ordinal, value)` 三处同值）、
`:1918-1934`（`toString()` 返回 `value`）。

| key | 枚举 | 值来源 |
|---|---|---|
| `"0"` | TYPE_APP_KEY | appKey |
| `"1"` | TYPE_NET_WORK_TYPE | 网络类型 |
| `"2"` | TYPE_SDK_VERSION | `8.1.3.171` |
| `"3"` | TYPE_APP_VERSION | 宿主 App 版本 |
| `"4"` | TYPE_CHANNEL_ID | channelID |
| `"5"` | TYPE_USER_ID_PARAM | 自定义 userId |
| `"6"` | TYPE_OS_VERSION | Android 版本 |
| `"7"` | TYPE_Q16 | 已有 qimei16（更新时非空） |
| `"8"` | TYPE_Q36 | 已有 qimei36 |
| `"9"` | TYPE_MODEL | Build.MODEL |
| `"10"` | TYPE_PRE_AUDIT_STATE | `enableAudit` 状态 `"1"/"0"` |
| `"11"` | TYPE_OZ | 设备 OZ |
| `"12"` | TYPE_EXT_FLAG | `av/b->J` |
| `"13"` | TYPE_EXT_DATA | 宿主自定义 |
| `"14"` | TYPE_RE_AID | 是否重新取 aid |
| `"15"` | MAX_TYPE_SIZE | 边界值 |

**注意**：`"0"`..`"15"` 与请求体里的 `"1"`..`"19"` 是**两套不同命名空间**，别混。

---

## 5. 响应结构与 qimei 落点（对上一轮文档的重要更正）

`z/d.smali:26-314`：

```
成功： {"error":0, "body":"<JSON 字符串>", "nct":<long>}
失败： {"error":<非0>, "type":"<...>", "msg":"<...>"}
```

`z/d.a(String msg)`（`:373-439`）把 `msg` 再当 JSON 解出 `ic` / `rc` / `em`。

`body` 里的 qimei（`al/c.smali` 的 4 个注解常量）：

| 常量 | 键 | 用途 | 证据 |
|---|---|---|---|
| `al/c.a` | `"1"` | **qimei16** | `al/c.smali:23-42` |
| `al/c.b` | `"2"` | **qimei36** | `al/c.smali:46-60` |
| `al/c.c` | `"q16"` | 回退 qimei16 | `al/c.smali:64-78` |
| `al/c.d` | `"q36"` | 回退 qimei36 | `al/c.smali:82-96` |

`aq/f.a(appKey, body)`（`aq/f.smali:64-110`）：
`new Qimei(al/c.a(body), al/c.b(body), appKey)`，若 `isEmpty()` 再试 `al/c.c`/`al/c.d`。

`Qimei(String p1, String p2, String p3)` → `b=p1, c=p2, a=p3`（`Qimei.smali:40-72`），
`getQimei16()` 返回 **`b`**（= 响应键 `"1"`）、`getQimei36()` 返回 **`c`**（= 响应键 `"2"`）
（`Qimei.smali:75-120` / `:122-166`）。

### 5.1 ⚠️ 更正：`av/a->e`/`f` 不是 QIMEI 的 KV 键

上一轮 `docs/27` §1.3 写"qimei16 是 KV 键 `"2"`、qimei36 是键 `"3"`"，**这是错的**。

`getQimei16()`/`getQimei36()` 里出现的 `av/a->e` / `av/a->f` 是拿去
`av/d.a(ab/b, aw/b.t)` 的 **策略开关键**（读 `aw/b` 的 JSON 字段 `t`，返回 Boolean）——
意思是"这个 appKey 的策略是否允许返回 q16/q36"，不是取值键。
证据：`Qimei.smali:75-100`（`av/d.a(av/a->e, aw/b->t)` → `Boolean`），
`av/d.smali`（按 key 从策略 JSON 取值）。

所以：
- qimei16/36 的真实来源是**服务端响应 body 的 `"1"`/`"2"`**；
- `"2"`/`"3"` 只是策略 JSON 里的两个开关键名（`av/a` clinit 的映射本身没错，是**语义**被误读了）。

### 5.2 本地缓存

拿到后由 `al/b` 持有 `Qimei` 对象，落盘走 `ad/*`（`ad/a`、`ad/d`、`ad/g`、`ad/i`、`ad/n`）
——也就是 §7 里那套 AES 加密的 KV，不是明文二进制块。

> 顺带更正 `docs/27` §1.5：那里说"本地缓存是 `ae/a` 的 RandomAccessFile 二进制块、
> 头魔数 `0x06054b50`"。实际 `ae/a` 只有两个方法，`ae/a.a(String path)` 读的是
> **APK 文件**（`sourceDir`），`0x06054b50` = ZIP EOCD 签名 `PK\x05\x06`，
> 用来定位 **APK Signing Block** 取签名摘要 —— 它服务的是请求体的 `ch` 字段
> （`w/a.smali:20-111` → `ae/a.smali:212-292`），**不是** QIMEI 缓存格式。

---

## 6. native → Java 回调注册表（14 个，已解出）

`ax/a.smali` 把 14 个类塞进 `q/a`，`q/a.a(key, Class)` 扫描 `@q/b` 注解方法，
每条记成 `[类路径, 方法名, 方法签名, key]`；`ax/a.a()` 拼成
`[["..","..","..","k1"], ...]` 字符串交给 native（`ax/a.smali:220-447`，
`q/a.smali:346-469`）。

复现：`python temp/reverse/scripts/tools\qimei_registry_build.py`

| key | 类 | 方法 | 签名 |
|---|---|---|---|
| k1 | com/tencent/qimei/r/d | sendSample | `(III)I` |
| k2 | com/tencent/qimei/r/c | sendError | `(III)I` |
| k3 | com/tencent/qimei/p/a | getLauncherActivity | `(Landroid/content/Context;)Landroid/app/Activity;` |
| **k4** | **com/tencent/qimei/z/e** | **p** | **`(ILjava/lang/String;)Ljava/lang/String;`** ← HTTP |
| k5 | com/tencent/qimei/z/c | s | `(Ljava/lang/String;)Ljava/lang/String;` (HEAD) |
| k6 | com/tencent/qimei/z/b | g | `(Ljava/lang/String;Ljava/lang/String;II)Ljava/lang/String;` (下载) |
| k7 | com/tencent/qimei/v/h | s | `(Ljava/lang/String;)Z` |
| k8 | com/tencent/qimei/aj/d | sendSoLoadError | `(Ljava/lang/String;)I` |
| k9 | com/tencent/qimei/z/a | getCertificateChains | `()Ljava/lang/String;` |
| k10 | com/tencent/qimei/aw/a | uap | `()Z` |
| k11 | com/tencent/qimei/v/g | rdl | `(Landroid/content/Context;)Z` |
| k12 | com/tencent/qimei/ad/a | wrc | `(ILjava/lang/String;Ljava/lang/String;)Ljava/lang/String;` |
| k13 | com/tencent/qimei/v/e | checkAutokey | `(JJLjava/lang/String;)Z` |
| k14 | com/tencent/qimei/v/i | reportDisplayInfo | `(Ljava/lang/String;)Z` |

---

## 7. AES：只用于本地存储，**不在网络链路上**

`t/a.smali` 的 `a([B,[B,I)` / `b(String,String)`（AES/CBC/PKCS5，key 兼作 IV）
**只有 4 个调用方**，全在本地 KV 层：

```
ad/a.smali:39,47,165,173     ad/d.smali:185,189,331,339
ad/g.smali:110,129           ad/i.smali:512,523
ap/c.smali:54,225            （ap/c 是加密后的配置读写）
```

`al/d`（请求体）、`al/g`（注册流程）、`z/e`（传输）**一次都没调用 `t/a`**。
`grep -l 'Lcom/tencent/qimei/t/a;'` 的结果就是上面这些，可以自己复核。

> 所以上一轮 `docs/27` §1.4 写的"请求体经 `t/a;->b(String,String)` 处理 AES"是**误判**，
> 现予更正。

---

## 8. appKey

- 主 appKey（腾讯视频 QIMEI）：**`00000VAFHI3U915P`**
  来源：`temp/reverse/dex/_off14\com\tencent\qqlive\services\kpae\f0.smali:124-129`
  `QimeiSDK.getInstance("00000VAFHI3U915P")`（类 `KaQiMeiSdkUtils`）。
- 同一个 appKey 也被传给 Beacon：`e41/a;->b(Context, appKey, Z)` 里同时
  `BeaconReport.start(context, appKey, cfg)` 和 `QimeiSDK.getInstance(appKey)`
  （`temp/reverse/dex/_off30\e41\a.smali:105-320`，appKey 存 `e41/a;->b` 静态字段）。
- COS 子 SDK 另用一个：`0AND0VEVB24UBGDU`
  （`temp/reverse/dex/_off27\com\tencent\cos\xml\BeaconService.smali:3312`）。
- SDK 里还有一个"未设置"哨兵值 `0IOS0HZ21B510CEZ`
  （`w/a.smali:474`，`w/a.b(String)` 拒绝写入它）。

`appKey` 的作用：
1. `w/a.a` 字段（`QimeiSDK.getInstance` → `w/a.b(appKey)`），
   用于 `z/e.p` 查"每个 appKey 的自定义 URL"（策略 `aw/b->n`）；
2. 作为 `TYPE_APP_KEY` 进 `String[]` 交给 native。

**注意**：`appKey` **不在** Java 侧请求体里（`al/d` 的 19 个键里没有它）。
上一版曾误以为 `al/d` 的 `ch` 是 appKey，实际 `ch = w/a.a()` 方法 = **APK 签名摘要**
（`w/a.smali:20-111` → `ae/a.a(sourceDir)` 读 ZIP EOCD + 签名块）。

---

## 9. 实测一：HTTP 直连探测（`temp/reverse/scripts/tools\qimei_reg_probe.py`）

```
GET  https://snowflake.qq.com/ola/v2                      -> 200 {"code":-1,"data":""}
POST 同上, body={}                                        -> 200 {"code":-1,"data":""}
POST 同上, body=[]                                        -> 400 （空 body）
POST 同上, Content-Type: application/octet-stream, {}     -> 400
POST 同上, body={"appid":"00000VAFHI3U915P"}              -> 200 {"code":-1,"data":""}
POST 同上, body={"0":"00000VAFHI3U915P"}                  -> 200 {"code":-1,"data":""}
POST 同上, body={"appid":..,"cmd":1,"data":"{}"}          -> 200 {"code":-1,"data":""}
POST 同上, body={"1":..,"2":"33"} / {"q16":"","q36":""}   -> 200 {"code":-1,"data":""}
GET  .../ola/v2?cmd=1 / ?appkey=...                       -> 200 {"code":-1,"data":""}
POST .../ola/v2/                                          -> 404
test.snowflake.qq.com 全部同正式环境                       -> 200 {"code":-1,"data":""}
```

**解读**（可复核）：
- `[]` → 400 而 `{}` → 200 ⇒ 服务端**确实在解析 JSON 对象**，不是无脑 200；
- 任何"猜出来的"字段组合都还是 `code:-1` ⇒ 缺的不是某个业务字段，而是**外层信封**；
- 服务端错误体是 `{"code":..,"data":..}`，而 SDK 期待 `{"error":..,"body":..}` ⇒
  两者之间还有一层网关转换（在 native 里）。

共探测 100+ 次请求（`temp/reverse/scripts/tools\qimei_reg_probe0.py`、`probe1.py`、`probe2.py`），
全部使用假设备信息，未涉及任何真实用户数据。

---

## 10. 实测二：Unicorn 直接跑 native `uin/U.r(...)`

`replica\server\ckey_qimei.py` 已有可用的 arm64 模拟器骨架（`JNI_OnLoad` +
`RegisterNatives` + JNI 桩）。本轮加了 `temp/reverse/scripts/tools\qimei_reg_emu.py`，直接调用

```
com/tencent/qimei/uin/U -> r   (注册地址 0xd20c4)
签名 r(Z I I Ljava/lang/String; I [Ljava/lang/String; Ljava/lang/String;)Ljava/lang/String;
```

结果（可复现）：

```
uin/U.r -> 0xd20c4
call U.n2(ctx, appKey, registry[1032], true)
native r() returned 0x420166f8
  -> '{"error":0,"msg":"","nct":0,"type":"net"}'
```

native 内部做了什么（日志去重后）：
- `FindClass android/system/Os`、`__system_property_get`、`/proc/sys/kernel/random/boot_id`、
  `/dev/urandom`、`/proc/self/{cmdline,mountinfo,mounts,maps,oom_adj}`、`/etc/xcpuinfo`
  → 设备指纹采集；
- `SystemProperties.get`、`NetworkInterface.getNetworkInterfaces/hasMoreElements/nextElement/isUp/getName`
  → 网络状态（本轮补了假 NetworkInterface，它确实遍历了）；
- `fopen /data/data/com.tencent.qqlive/files/qilogo.bmp` → 它自己的指纹缓存文件；
- **没有** `FindClass com/tencent/qimei/z/e`，**没有** `GetStaticMethodID p`，
  **没有**任何 `socket/connect/sendto`。

也就是说：`r()` 在模拟器里**走不到真正的传输**，直接返回固定的
`{"error":0,"msg":"","nct":0,"type":"net"}`（换任何 body 都一样，已用
`QIMEI_JAVA_BODY` 试过长/短两种）。

另外用 `--onload` 打出的注册表（可直接复核）：

```
== com/tencent/qimei/uin/U
   a 0xd0a20   b 0xd1ed8   bi 0xd1a24  d 0xd20b0   e 0xd20b8   m 0xd2280
   n 0xd0990   n2 0xd09d8  o 0xd1ef0   p 0xd1c78   r 0xd20c4   r4 0xd123c
   s 0xd24f4   u 0xd18ac  uf 0xd2760  w 0xf9f78   x 0xd1b8c   y 0xd240c
   z 0xd1f88   z2 0xd201c
== com/tencent/qimei/codez/jni/X
   i 0x16fc70  lk 0x1707e0  nd 0x175958  r 0x16feb8  ti 0x175598  uk 0x16ffbc  v 0x16ffb8
```

`libqimei.so` 里与协议相关、**Java 侧完全没有**的字符串（说明这些都在 native）：

```
0x1494b  QmUin          0x14951  body        0x14956  q16
0x16379  error          0x1637f  q36         0x16383  EMPTY
0x178b0  &FxU3k%clCon3@QJ        0x17dcc  [V5QvWd*!OpzHtY*4
0x17cb0  abcdefghijklmnop        0x17e00  plzdontcrackme85g
0x179a0  expand 32-byte k!       (ChaCha20 常量)
0x14b3e  -----BEGIN RSA PRIVATE KEY----- / 0x1714c -----BEGIN PUBLIC KEY-----
0x16b0a  au.qq.com
0x14583  119.147.6.188  0x15364 101.91.42.177  0x159ea 120.241.201.81
0x16b92  120.204.207.106 0x16da2 111.30.185.56 0x16f6f 42.81.178.185
0x1751c  60.28.215.120  0x173b1 220.196.132.14
```

---

## 11. 卡点：纯服务端**本轮仍不可行**，具体缺什么

不是"再猜几个字段"的问题，缺的是三样东西，全部在 `libqimei.so` 里：

1. **外层信封**
   Java 只产出 §2 那个 19 键的 body；native 在发出前还要加东西（`cmd`=1 怎么表达、
   appKey 放哪、是否包一层）。证据：`U.r` 的形参里有 `appKey`（经 `String[]`）和
   `cmd`/`maxBody`，而 `z/e.p` 只收到 `(int, String)` 且 **int 未被使用**
   （`z/e.smali:141` 直接把 `p0` 覆盖成 `"UTF-8"`）⇒ 信封是 native 拼的。

2. **签名 / 加密**
   `.so` 里有 `QmUin`、ChaCha20 常量（`expand 32-byte k!`）、两把 RSA PEM、
   多组可疑密钥串（`&FxU3k%clCon3@QJ`、`[V5QvWd*!OpzHtY*4`、`plzdontcrackme85g`…）。
   这些常量**只在 native 里**，Java 侧没有对应实现，也没有对应的 key 传入点
   （`t/a` 的 AES key 是本地存储用的，见 §7）。

3. **传输通道**
   模拟器里 `r()` 既不调 Java 的 `p`，也不调 `socket/connect`，直接返回
   `{"error":0,...,"type":"net"}`。要么它需要 `U.n(Context, appKey, Object[], Z)`
   传入**真实的 Class 对象**（我们只能给假 jclass，`U.n` 无任何动作），
   要么它依赖 native 里另一条未复现的初始化链。**这是本轮没能突破的那一步。**

另外，即使拿到 wire 字节，还有两个**可解但未做**的前置：
- `ch` 字段 = APK 签名摘要（`ae/a.a(sourceDir)`，读 ZIP EOCD + APK Signing Block）。
  我们有 APK（`temp/apk/_apk\`），可以算，但本轮没实现。
- `oz`/`oz2`/`oo`/`"9"` 等 OZ 指纹项来自 `ah/o` + native `uin/U.z*`，需要设备侧
  指纹算法；服务端只能用假值。

---

## 12. 本轮新增/可复现资产

| 文件 | 作用 |
|---|---|
| `docs\29_QIMEI注册协议还原.md` | 本文 |
| `temp/reverse/scripts/tools\qimei_reg_probe.py` | **可复现探针**：按字段表构造请求体并打印；`--post` 真发 `ola/v2` 并打印请求/响应；`--emu` 跑 native 抓包 |
| `temp/reverse/scripts/tools\qimei_reg_emu.py` | Unicorn 跑 `uin/U.r(...)`，抓 native 传给 Java `z/e.p(cmd, body)` 的 body（本轮未抓到，日志/PC 可查） |
| `temp/reverse/scripts/tools\qimei_registry_build.py` | 生成 native 的 14 个回调注册表串（`tools\_qimei_registry.json`） |
| `temp/reverse/scripts/tools\qimei_sb_decode.py` | 解 `s/b` 的 Base64+反转设备属性表 |
| `temp/reverse/scripts/tools\qimei_so_strings.py` | 导 `libqimei.so` 字符串（`temp/evidence/_evidence\qimei_so_strings.txt`） |
| `temp/reverse/scripts/tools\qimei_so_json.py` | 在 `.so` 里找 JSON/URL 片段 |
| `temp/reverse/scripts/tools\so_disasm_at.py` | 反汇编 `.so` 指定地址（定位崩溃点用） |
| `temp/reverse/scripts/tools\so_got_name.py` | GOT 槽 → 导入符号名 |
| `temp/reverse/scripts/tools\dex_find_ref.py` | 找引用某个类型描述符的 dex |

### 复现

```powershell
$env:PYTHONIOENCODING="utf-8"

# 字段表 + 构造出来的请求体（不发网络）
python temp/reverse/scripts/tools\qimei_reg_probe.py --table

# 真发一次 ola/v2（假设备信息）
python temp/reverse/scripts/tools\qimei_reg_probe.py --post

# 跑 native 抓包（会打印 native 日志 / Java 回调 / socket 数据）
python temp/reverse/scripts/tools\qimei_reg_probe.py --emu

# 解设备属性表 / 生成回调注册表
python temp/reverse/scripts/tools\qimei_sb_decode.py
python temp/reverse/scripts/tools\qimei_registry_build.py
```

---

## 13. 没有做的事（避免误导）

- **没有**新增 `replica\server\qimei_reg.py`，**没有**改
  `qimei_gen.ensure_qimei` 的优先级。
  理由：真实注册没打通，加一个"永远失败再回退"的分支只会让调用链变复杂、
  且容易让人以为已经走真实注册。等 §11 的第 1/2/3 条任一被突破再加。
- **没有**伪造"注册成功"。当前 `accounts.qimei` 仍是本地生成（`qimei_gen.py`）。
- 判定标准里的"连续两次注册得到不同 qimei"无法验证，因为一次都没注册成功。
