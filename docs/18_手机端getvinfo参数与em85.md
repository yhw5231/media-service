# 18 · 手机端 `getvinfo` 参数表 · `em=85` 语义 · cKey 现状

> 任务：找出手机端 `getvinfo` 为什么返回 `em=85`，还原缺失的请求参数，让接口返回 `s=o`。
> 目标包：`temp/apk/_apk/TencentVideo_V9.04.90.32548_20563.apk`（`classes15.dex` 反汇编到 `temp/reverse/dex/_off15/`）。
> 结论先行（细节与证据在后）：
>
> 1. **请求形态搞错了**：`getvinfo` 不是 GET + query，而是 **POST + `application/x-www-form-urlencoded` body**，
>    头部只有 `User-Agent: qqlive` / `Accept-Encoding: gzip` / `Host` / `Cookie`。
> 2. **`em=85` 不是"防盗链/参数缺失"，而是"cKey 校验失败"这条家族码**，真正原因在 `exem` 分量。
>    客户端自己的日志把 `(em=85, exem=-3)` 写成 **`ckey error, update clock`**。
> 3. **`spwm`/`spip`/`spsrt`/`spadseg` 根本不在请求参数里**，它们是**响应**侧的 CDN 防盗链/水印/字幕能力字段。
>    "补一个 spwm 签名"这条路是死的。
> 4. 本轮把 cKey 链路推进了一大步：我们生成的 cKey **已经能被服务端解密**（`exem` 从 `-12` 变成 `-4`，
>    且 cKey 内 vid 改错会变成 `-16`），但最后一层校验仍未通过 → **`s=o` 未达成**，原因未确认（见 §8）。
> 5. 副产物：`getinfo` 一旦带上 `encryptVer` 就进入"加密分支"，于是 **`getinfo` 变成了一个 cKey 判定器**
>    （`93.2`/`85.-12`/`85.-4`/`85.-16` 四档），调 cKey 不必再盲猜。实现见
>    `replica/server/vinfo_phone.py::ckey_oracle`。

---

## 0. 结论摘要

| 项 | 结论 | 置信度 |
|---|---|---|
| getvinfo 的 HTTP 方法 | **POST**，参数在 form body（非 query） | **高**（`h.smali:2748-2775` + `o.smali:413-441`） |
| 请求头 | `User-Agent: qqlive`、`Accept-Encoding: gzip`、`Host`、`Cookie`(有登录态时) | **高**（`g$a.smali:20-26`、`j.smali:3010-3157`） |
| `em=85` 语义 | "vinfo 无效"总码；**`requset` 走到了 cKey 校验并失败** | **高**（`h$a.smali:79-113`、`:438-455` + 差分实验） |
| `platform` 是否影响 em | **完全不影响**（40 点平台×版本×cKey 交叉，5 个平台同值） | **高**（§4.3b） |
| `em=93.exem=2` | 给了 `encryptVer` 但**没给 cKey**（缺参数） | **高**（实测，见 §4 A1） |
| `em=61` | vid 不存在 / vid 格式非法（**在 cKey 校验之前**） | **高**（实测，见 §4 D） |
| 有没有"请求级签名参数" | **没有**。getvinfo 唯一的签名就是 `cKey` | **高**（全部请求 key 已穷举，见 §2） |
| `spwm`/`spip`/`spsrt`/`spadseg` | **响应**字段，不是请求参数 | **高**（`d/e.smali:3465`、`TVKVodLogoFeature.smali:1285`、`TVKVodSubtitleFeature.smali:1410`） |
| cKey 算法 | 仍是原生 `GenCKey`（Unicorn 直跑，不需要重写密码学） | **高**（沿用 `docs/11`） |
| cKey 输入槽位语义 | **部分确认**：`x4` = vid（服务端会比对）；其余未闭环 | **中** |
| 拿到 `s=o` | **未达成**（`em=85.exem=-4`） | — |

---

## 1. 请求形态：POST + form body（这是第一处偏差）

### 1.1 证据链

`temp/reverse/dex/_off15/com/tencent/qqlive/tvkplayer/vinfo/d/h.smali:2526-2800`（`private d()V`，真正发请求的地方）：

```smali
# :2564  v0 = j.f()            → 端点 URL（从配置取）
# :2599  v1 = j.a(retry>0)     → 参数 Map
# :2604  aj(url).a(paramMap).a()   → 只为打日志拼 "url?k=v"
# :2621  v5 = j.j()            → 头部 Map
# :2634  日志 "VOD CGI: [vinfo] request url = "
# :2655  日志 "VOD CGI: [vinfo] request headers = "
# :2748  new TVKHttpRequest$a(HttpMethod.POST, v0)      ←★ 方法是 POST
# :2759  .a(h.f())                                       → ？（见 §1.3）
# :2766  .a(o.b(v1, "UTF-8"))                            ←★ 参数编码进 body
# :2775  .a(v5)                                          → 头部
# :2786  .a(j.h())                                       → 备用 host 列表
```

* `tools/utils/o.smali:413-441`：`b(Map,String)` = `a(Map,String)` 的字节化。
* `tools/utils/o.smali:101-230`：`a(Map,String)` 逐个 `URLEncoder.encode(k)+"="+URLEncoder.encode(v)`，
  用 `&` 连接 —— **就是 form-urlencoded**，不是 JSON。

> 所以：`GET .../getvinfo?otype=...` 与 `POST .../getvinfo` + form body **是两种不同的请求**。
> 实测两者服务端都"能读懂"（把 `otype` 解析成了 json），但 em 不变，说明形态不是 `em=85` 的成因
> —— 不过要实现"和真机一致"，必须用 POST。

### 1.2 头部只有 4 个

`temp/reverse/dex/_off15/.../tools/utils/g$a.smali:20-26`：

```smali
.field public static a:Ljava/lang/String; = "User-Agent"
.field public static b:Ljava/lang/String; = "Accept-Encoding"
.field public static c:Ljava/lang/String; = "Host"
.field public static d:Ljava/lang/String; = "Cookie"
```

`temp/reverse/dex/_off15/.../vinfo/d/j.smali:3010-3157`（`public j()`）：

| 头 | 值 | 证据 |
|---|---|---|
| `User-Agent` | `qqlive`（字面量） | `j.smali:3036` |
| `Accept-Encoding` | `gzip`（受 `is_use_cgi_gzip_for_vod` 控制） | `j.smali:3046-3058` |
| `Host` | `aa.a(j.f())` = 端点去 scheme | `j.smali:3069-3089` |
| `Cookie` | `TVKUserInfo.getLoginCookie()`，**空则不写** | `j.smali:3094-3134` |

**没有任何 `spwm` / `signature` / `X-*` 签名头。**

### 1.3 端点

`temp/reverse/dex/_off15/.../tools/config/g.smali:194`（以及 `:201/:208/:242/:353` 的 test/pre/bk/vv6 变体）：

```
https://vv.video.qq.com/getvinfo
https://testvv.video.qq.com/getvinfo
https://prevv.video.qq.com/getvinfo
https://bkvv6.video.qq.com/getvinfo
https://vv6.video.qq.com/getvinfo
```

`j.smali:2675-2721` 的 `f()` 只是按 `m()`（是否 v4-only）二选一返回配置项
`vinfo_cgi_v4only_host` / `vinfo_cgi_dualstack_host`。
实测 **`vv` / `vv6` / `bkvv6` 三个 host 响应逐字节相同**，换 host 无效。

### 1.4 `otype` 在真机上是 `xml`

`j.smali:2244-2246`：`otype` = `"xml"`。本文与实现里用 `json` 只是为了好解析；
实测服务端优先看 `otype`，`json`/`xml` 都能正常回包（`otype` 缺失也不影响 em）。

---

## 2. 参数表（platform=10201 时**必然携带**的完整集合）

来源：`temp/reverse/dex/_off15/.../vinfo/d/j.smali` 的 `public a(Z)Ljava/util/Map;`（**行 2085-2593**）及其
5 个私有拼装器 `a(Map)`/`b(Map)`/`c(Map)`/`d(Map)`/`e(Map)`，
以及 `vinfo/common/c.smali`、`vinfo/common/f.smali`。

### 2.1 主表

| key | 取值来源 | 是否必需 | 证据 |
|---|---|---|---|
| `retry` | `a(Z)` 的参数：首次 `0`、重试 `1` | 陪跑 | `j.smali:2126-2134` |
| `otype` | 常量 `xml` | 陪跑（影响回包格式） | `j.smali:2244-2246` |
| `flowid` | `vinfo/a/g.a()`（流量/实验 id） | 陪跑 | `j.smali:2258` |
| `vid` | `ITVKAsset.getVid()`（快播类走 `RSAUtils.getNewVid(previd)`） | **必需**（去掉 → `em=61.0`） | `j.smali:2269`、`j.smali:1725-1773` |
| `charge` | `TVKPlayerVideoInfo.isNeedCharge()` | 陪跑 | `j.smali:2287` |
| `platform` | `tools/baseinfo/a.f()` → 宿主注入（手机端 `10201`） | **必需** | `j.smali:2291`、`baseinfo/a.smali:691-771` |
| `sdtfrom` | `tools/baseinfo/a.h()` → 宿主注入（`v1010`） | **必需** | `j.smali:2300` |
| `defnswitch` | `vinfo/a/g.h()` | 陪跑（实测不影响 em） | `j.smali:2324` |
| `defn` | `vinfo/a/g.c()` | **必需**（去掉 → 仍 85，但属核心参数） | `j.smali:2335` |
| `ipstack` | `tools/utils/aa.d()` | 陪跑 | `j.smali:2357` |
| `device` | 常量 `0x21` = **33** | 陪跑 | `j.smali:2355-2367` |
| `appVer` | `tools/utils/al.b(ctx)` | **必需** | `j.smali:2381` |
| `openid` | `TVKUserInfo.getWxOpenID()`（微信登录才有） | 条件 | `j.smali:2405` |
| `encryptVer` | `vinfo/common/f.a()`：配置 `0x41`→`4.1`、`0x42`→`4.2`、默认→**`5.1`** | **必需**（getvinfo 侧去掉 → `85.-12`） | `j.smali:2410`、`common/f.smali:284-311` |
| `abuserid` | `TVKCommParams.getAbUserId()` | 陪跑 | `j.smali:2419` |
| `viptype` | `TVKUserInfo.getVipType().ordinal()` | 陪跑 | `j.smali:2443` |
| `screeninfo` | `al.c(ctx)+"*"+al.d(ctx)`（宽*高） | 陪跑 | `j.smali:2481` |
| `dsextinfo` | **`TPDataTransportMgr.getGlobalAccessibleNativeInfo(11)`**（native，取不到） | 陪跑（实测不改变 em） | `j.smali:2493` |
| `guid` | `TVKCommParams.getStaGuid()` | **必需** | `j.smali:2497` |
| `qimei` | `TVKCommParams.getQimei36()`（36 位） | 陪跑（实测不改变 em） | `j.smali:2506` |
| `devicemodel` | `al.d()` | 陪跑 | `j.smali:2515` |
| `osver` | `al.i()` | 陪跑 | `j.smali:2524` |
| `manufacturer` | `al.e()` | 陪跑 | `j.smali:2533` |
| `spgzip` | 常量 `1`（受 `is_use_cgi_gzip_for_vod`） | 陪跑 | `j.smali:1312` |
| `dtype` | 由 `vinfo/a/g.b()` 决定（多数情况 `1`，部分 `3`） | 陪跑 | `j.smali:1314-1345` |
| `clip` | 常量 `4` | 陪跑 | `j.smali:1428` |
| `abtestid` | `k()`（实验集合，超 64 字符则 `ABTEST_OVERFLOW`） | 陪跑 | `j.smali:904-911` |
| `reportparams` | `abtestid=…`，追加到已有值后 | 陪跑 | `j.smali:914-960` |
| `sptest` / `spvideo` / `spaudio` / `toushe` / `from_platform` | `vinfo/common/c.a(g)` 从宿主 extraMap 挑（`vinfo_key_*`） | 陪跑 | `common/c.smali:32-105` |
| `openid` / `access_token` / `pf` / `oauth_consumer_key` | `vinfo/common/c.a(Map, TVKUserInfo)`（有登录态才写） | 条件 | `common/c.smali:711-738` |
| `drm` / `livedrm` | 由 asset/extra 决定 | 陪跑 | `j.smali:782-804`、`common/c.smali:494-526` |
| **`cKey`** | `vinfo/common/f.a(vinfo/common/g, ts, logger)` | **必需（决定性）** | `j.smali:2113`、`j.smali:2548`、`common/f.smali:313-455` |

### 2.2 明确**不在**请求里的东西

| 名字 | 真实身份 | 证据 |
|---|---|---|
| `spwm` | 水印/Logo 开关（`enable_static_and_dynamics_logo_with_stamp_v1` 时置 `8`） | `TVKVodLogoFeature.smali:1285-1295` |
| `spip` | **响应**字段：`TVKVodVideoInfo$ReferUrl.setSpip()` | `vinfo/d/e.smali:3465-3472` |
| `spsrt` | **响应**字段：字幕能力（`spsrt_capability=3`） | `TVKVodSubtitleFeature.smali:1398-1415`、`TVKMediaPlayerConfig$PlayerConfig.smali:677` |
| `spadseg` | 与 `spwm` 同一处的水印/贴片参数族 | `TVKVodLogoFeature.smali:1285` 附近 |
| `spa` / `ssk` / `spenclv` / `sdrp` / `ea` | **不是请求参数**，是 `vinfo/common/g$a` 里那个 JSONObject 的键，**只喂给 cKey** | `j.smali:214-347`（构造 `{"ea","spa","sdrp","ssk","spenclv"}`）→ `g$a.a(JSONObject)` → `common/f.a()` |
| `spmod` | 全包**不存在**这个字符串 | 33 个 dex 字符串扫描，0 命中 |

> 这一条直接否掉了任务书里"很可能是 `spwm`/`signature`/`spip` 这类请求级签名/防盗链参数"的假设。

---

## 3. `em=85` 的语义

### 3.1 客户端自己怎么说

`temp/reverse/dex/_off15/.../vinfo/d/h$a.smali`（`retryOnVinfoInvalid`）:

```smali
:79   .method private a(Lcom/tencent/qqlive/tvkplayer/vinfo/d/k;)Z
:87     invoke-virtual {p1}, k;->a()I      # a() = em
:91     const/16 v1, 0x55                # 85
:93     if-ne v0, v1, :cond_11
:96     invoke-virtual {p1}, k;->b()I      # b() = exem
:100    const/4 v0, -0x3
:102    if-ne p1, v0, :cond_11
:104    const/4 p1, 0x1                   # → true
```

调用处 `h$a.smali:413-455`：

```smali
:413  invoke-virtual {v0}, k;->c()I        # c() = 响应里的 retry
:419  if-eq v1, 0x1, :cond_56              # retry != 1 → "server does not advise"
:438  invoke-direct {p0, v0}, h$a;->a(k)Z
:442  if-eqz v0, :cond_84
:451  const-string "VOD CGI: [retryOnVinfoInvalid] ckey error, update clock"   ←★
:466  sput-wide p1, vinfo/b/a;->a:J        # 用响应里的服务器时间校正时钟
```

**所以 `em=85` 的语义族是 "vinfo 无效"，而且 `(85, -3)` 被明确注释为 `ckey error`。**
我们拿到的 `exem` 只是换成了 `-4`/`-12`/`-16` 这些**同一族**的子原因。

### 3.2 实测出来的 `em.exem` 字典

| 码 | 含义 | 判定证据 |
|---|---|---|
| `0.2` | 成功 | §4 L2/A5 |
| `93.2` | 给了 `encryptVer` 但**没有 `cKey`** | §4 A1/A3 |
| `85.-100` | 通过 `getinfo` 请求且**完全没带 `encryptVer`**（走不到加密分支） | §4（`getinfo` + `ev=None` + `cKey`） |
| `85.-12` | **cKey 解不开**（乱码 / 长度不对 / 非本系统产出） | §4 A2/A4/B3 |
| `85.-4` | **cKey 能解开、vid 绑定通过，但最后一层校验不过** ← 本轮终点 | §4 B4/E1-E4 |
| `85.-5` | cKey 里有整型参数越界（实测把原生 `x6` 设成 `10201` 时出现） | §4（`gv_sweep2`） |
| `85.-16` | **cKey 内的 vid 与请求 vid 不一致** | §4 B5 |
| `61.0` | 缺 `vid` | §4（drop vid） |
| `61.1` | vid 格式合法但查不到（在 cKey 校验**之前**就返回） | §4 D |
| `61.4` | vid 格式非法 | §4 D |

> `em=61` 与 `em=85` 的先后关系很关键（§4 D）：`mzc00200x9k2q7f` / `z0012abcdefg`
> 这类 vid 在 getvinfo 上直接回 `61.1`，**连 cKey 都不校验**；而 11 位"真 vid"
> 一律走到 `85.*`。也就是说 **`em=85` 是"vid 通过、在 cKey 关口的失败"**，
> 不是"该视频不由 getvinfo 服务"。

---

## 4. 差分实验矩阵

完整脚本 `temp/evidence/_evidence/gv_final.py`，输出存档 `temp/evidence/_evidence/gv_final_out.txt`。以下为逐字复制的实测结果。

### 4.0 控制组：`getinfo` 匿名可用（复现上一轮结论）

```
L2  getinfo 无 encryptVer  (i0032qxbi2v)  -> o|em=0.2|vi=1     ✅ 有 fn
```

### 4.1 打开 `encryptVer` → `getinfo` 变成 cKey 判定器（**关键发现**）

```
A1  getinfo ev=5.1 无 cKey             -> f|em=93.2   |vi=0
A2  getinfo ev=5.1 垃圾cKey(208 个 x)  -> f|em=85.-12 |vi=0
A3  getinfo ev=4.2 无 cKey             -> f|em=93.2   |vi=0
A4  getinfo ev=4.2 垃圾cKey            -> f|em=85.-12 |vi=0
A5  getinfo ev=4.2 无 cKey  p=40201    -> o|em=0.2    |vi=1   ✅
A6  getinfo ev=4.2 垃圾cKey p=40201    -> f|em=85.-12 |vi=0
```

**这张表本身就把 `em=85` 的性质定死了**：同一个 `getinfo` 请求，只要
① 去掉 `encryptVer` → `em=0`；
② 加 `encryptVer` 但不给 cKey → `em=93`（缺参数）；
③ 加 `encryptVer` 且给垃圾 cKey → `em=85.-12`。
⇒ `85` 是**"cKey 存在但不合法"**的码，跟"防盗链缺参数"无关。

### 4.2 `getvinfo`：`encryptVer` × `cKey` 四象限

```
B1  getvinfo 无 encryptVer                 -> f|em=85.-12
B2  getvinfo ev=5.1 无 cKey                -> f|em=85.-12   （getvinfo 强制要求加密）
B3  getvinfo ev=5.1 垃圾 cKey              -> f|em=85.-12
B4  getvinfo ev=5.1 **原生真 cKey**        -> f|em=85.-4    ← 本轮推进到的状态
B5  getvinfo ev=5.1 cKey 内 vid ≠ 请求 vid  -> f|em=85.-16   ← 服务端确实解开并比对了 vid
B6  getvinfo ev=4.2 TV 版 `--01…` cKey     -> f|em=85.-12   （TV 4.2 cKey 不被 5.1 分支接受）
```

> 上一轮记录说"无 cKey / 垃圾 cKey / 我方 cKey 三者响应逐字节相同 ⇒ 拦截点在 cKey 校验之前"。
> 本轮复现不出来：只要 cKey 是**手机版 arm64 库的原生产物**，`exem` 就从 `-12` 前进到 `-4`，
> 而把它的 vid 改错还会变成 `-16`。**结论修正：拦截点就在 cKey 校验上，不是它之前。**

### 4.3 平台 / `sdtfrom` / `defn` 全平：都不影响 `em`

```
C platform ∈ {101001,10201,10202,40201,111}  → 全部 f|em=85.-12
C sdtfrom  ∈ {v1010,v1011,v8201,a1010}       → 全部 f|em=85.-12
C defn     ∈ {sd,shd,fhd,auto}               → 全部 f|em=85.-12
```

另有 165 种 `platform × sdtfrom` 组合全量扫描（`temp/evidence/_evidence/gv_probe6.py`）：
**165/165 都是 `85.-12`**。⇒ 平台号猜错不是原因。

### 4.3b `getvinfo` 的响应与 `platform` **完全无关**（40 点全交叉）

`temp/evidence/_evidence/gv_gap.py`：`platform ∈ {40201,101001,111,10202,10201}` ×
`encryptVer ∈ {缺,4.1,4.2,5.1}` × `cKey ∈ {无,手机版真 cKey}`，共 40 组，**每一列 5 个平台完全同值**：

```
                      ckey=N            ckey=Y(手机版真 cKey)
ev 缺失            →  85.-12            85.-100
ev=4.1             →  85.-12            85.-5
ev=4.2             →  85.-12            85.-4
ev=5.1             →  85.-12            85.-4
```

读出三件事：

1. **`platform` 参数在 getvinfo 上不被用来做准入判断**（至少这 5 个值不是），
   所以"手机端平台号不是 10201"这类猜测可以彻底排除。
2. `encryptVer` 缺失但带了 cKey → `85.-100`（服务端不知道该用哪套解密算法）；
   `encryptVer=4.1` + 5.1 的 cKey → `85.-5`（版本分支不匹配）。
   ⇒ `exem` 确实是按 `encryptVer` 分派后逐层校验得到的，**这条链路是 cKey 链路本身**。
3. 只要不是"既带 cKey 又带对 `encryptVer`"，就一定失败；而带对之后落到 `-4`。
   也就是说 **`em=85` 与平台/防盗链/参数缺失都无关，只剩 cKey 内部校验**。

### 4.4 vid 形状：`85` vs `61` 的分水岭

```
D i0032qxbi2v      getvinfo 85.-12   getinfo o|em=0.2   (11 位，web 可播)
D l337760t1ka      getvinfo 85.-12   getinfo —          (11 位)
D x4103giiwgg      getvinfo 85.-12   getinfo o|em=0.2   (11 位)
D zzzzzzzzzzz      getvinfo 85.-12   getinfo 61.4       (11 位但垃圾 → 仍进 cKey 关口)
D mzc00200x9k2q7f  getvinfo 61.1     getinfo 61.1       (12 位 → 直接 61)
D z0012abcdefg     getvinfo 61.1     getinfo 61.1       (12 位 → 直接 61)
```

### 4.5 cKey 内部参数的敏感性（改什么都不动 `-4`）

基线：`make_ckey_phone(guid=G, vid=i0032qxbi2v, platform=10201, encrypt_ver=5.1)` → `85.-4`。

```
E1 cKey ts-3600s / +60s / ±600s        → 85.-4  （时间不在服务端校验范围）
E2 cKey guid 换成 uuid36               → 85.-4  （guid 槽没被比对）
E3 cKey st10(ss) 换 17 种候选           → 85.-4  （含 getencSS 出来的真实 52 字符串的 16 字符切片）
E4 cKey platform 槽换 40201            → 85.-4  （platform 槽没被比对）
   cKey vid 换别的 vid                  → 85.-16 （★ 唯一被比对的是 vid）
   cKey vid 置空                        → 85.-16
   mode=0..4 × int[]=[0,0,0]/[1,0,0]/[4,0,0]/[16,0,0]/[64,0,0]/[1..8] → 全部 85.-4
   x5/x6/x7 = 10201                     → x6=10201 时变 85.-5（越界），其余 85.-4
   每次换 nonce（reseed=False）          → 85.-4（不是重放问题）
   同一个 cKey 连发两次                  → 85.-4, 85.-4（同上）
   带真实 vusession Cookie              → 85.-4（不是登录态问题）
```

---

## 5. 那些"签名"到底在哪：`ckSignature` 存在但不在 getvinfo 上

`CKeyFacade` 里确实有签名 API，但**getvinfo 不用它**：

```smali
# temp/reverse/dex/_off15/.../vinfo/ckey/CKeyFacade.smali
:382  .method public static ckSignature(Ljava/lang/String;J)Ljava/lang/String;
:522    invoke-static {v0}, CKeyFacade;->ckBuildSignStr(Map)String     # TreeMap 排序拼 k=v&k=v
:530    invoke-static {p0,p1,p2}, CKeyFacade;->getSignature(String;J)[B  # ★ native
:538    new-instance v4, Ljava/lang/String;-><init>([B)V

:2434 .method private static native getSignature(Ljava/lang/String;J)[B
```

* `ckBuildSignStr` 是 `TreeMap` 排序后 `k=v&k=v`（`CKeyFacade.smali:235-493`）——标准"参数排序拼接"。
* 但**在 `classes15.dex` 里 `ckSignature` 没有任何调用者**（只有 `CKeyFacade` 自己定义）。
  全 33 个 dex 里含 `ckSignature` 的只有 `classes15/17/23/30/31`，其中 `classes23` 的 4 处
  是 `com.huawei.hms` 的同名无关方法。
* 结论：`ckSignature` 是给**宿主 App 别的 CGI**用的，`vinfo/d/h.smali` 的 getvinfo 请求
  只放 `cKey`，**不放任何 `signature`/`spwm`**。

---

## 6. cKey 还原现状（本轮推进的部分）

### 6.1 官方调用链（`classes15` 与旧包一致）

`temp/reverse/dex/_off15/.../vinfo/common/f.smali:313-455`（`a(g, ts, logger)`）→
`temp/reverse/dex/_off15/.../vinfo/ckey/CKeyFacade.smali:1428-1639`：

```
f.a(g, ts, logger):
  v10 = g.b()                      # assetIdForCKey = vid（快播类走 RSAUtils.getNewVid）
  v12 = parseInt(g.c())            # platform（"10201" → 10201）
  v7  = f.a(g.a(), v12, g.f())     # int[3]，见下
  v9  = g.g().toString()           # {"ea","spa","sdrp","ssk","spenclv"}
  v0  = TVKCommParams.getStaGuid()
  v4  = g.e()                      # appVer
  v5  = String.valueOf(v12)        # platform 字符串
  v6  = g.d()                      # sdtfrom
  v8  = 3                          # ★ int[] 的长度，恒为 3
  CKeyFacade.getCKey(guid, ts, vid, appVer, platformStr, sdtfrom, int[3], 3, json)
```

`common/f.smali:457-578` 的 `int[3]` 构造：

```smali
v1 = [0,0,0]
v1[0] = 1 if g.a()==3 ; 0 if g.a()∈{0,4} ; else 4
        # 若 extraMap 同时有 "toushe" 和 "from_platform" → v1[0]=16, v1[1]=parseInt(from_platform)
        # 否则若 extraMap 有 "sptest"                 → v1[0]=0x40
v1[2] = TVKCommParams.getOttFlag()
```

`CKeyFacade.smali:1428-1639` 再把 9 个入参摊成原生 `genCKey` 的 15 个槽：

| genCKey 形参 | 值 |
|---|---|
| `J` | curTime |
| `I` | `parseInt(platform)` |
| `S1` | `appVer`（`p4`） |
| `S2` | `vid`（`p3` = assetIdForCKey） |
| `S3` | `sdtfrom`（`p6`） |
| `S4` | `qimei.bb.a.c` |
| `S5` | `guid`（`p0`） |
| `S6` | `CKeyFacade.h`（初始化为 `""`） |
| `[I` | `int[3]` |
| `I` | `3` |
| `S7` | JSON（`{"ea","spa","sdrp","ssk","spenclv"}`） |
| `S8` | 常量 `"guard"` |
| `S9` | `CKeyFacade.f`，空则 `"0"` |
| `S10` | `CKeyFacade.g`（QIMEI） |
| `[B` | `p10`（`getCKeyWithData` 分支才有；`f.a` 走 9 参重载 → `null`） |

> 注意：`genCKey` 的 **dex 声明**是 `(J I S S S S S S [I I S S S S [B)`——
> 10 个字符串；但 **arm64 `.so` 反汇编实测只取 6 个字符串槽**（`docs/11 §11.2`）。
> 这仍是版本漂移，**没有闭环**。

### 6.2 我们已经能做的

* `ckey_native.make_ckey_phone()` 能跑出 176~208 字符的 base64url（`ckey.5104.5.1.002`）。
* **服务端能解开它**（`exem` 从 `-12` → `-4`；把 vid 改错 → `-16`）。
* 顺手补了两个之前没接上的原生调用（本轮新增脚本 `temp/evidence/_evidence/gv_encss.py`）：
  `getencSS(i)` @ `0x152E0` 在 `i=0..3` 返回 4 条 52 字符的串
  （`Q7iuiqYVTQDmx_2hr2PsT6qY2RSQJEiHR6gx9Y6VA_pmSwe5` 等），
  但它们的 16 字符切片喂进 `ss` 槽对 `exem` 毫无影响。

### 6.3 未闭环的最后一道

* `exem=-4` 对**我们可控的所有输入都不敏感**：ts / guid / platform 槽 / ss / int[] / mode / nonce /
  Cookie 全部试过，一律 `-4`；唯一能改变它的是 cKey 内的 vid（→`-16`）和 `encryptVer`（`4.1`→`-5`）。
* 因此 `-4` 最可能是**"cKey 通过了结构校验（能解密、vid 对得上），但 MAC/签名字段对不上"**，
  而那个 MAC 的输入我们还没找对 —— 候选：
  1. `.so` 需要先 `CkeyMoudleInit` / `Registration` 才能装载正确密钥材料。
     实测 `CkeyMoudleInit`（`0x13fbc`，返回 `0x8`）能跑但输出只变 nonce，
     `Registration`（`0x140d4`）直接 `UC_ERR_EXCEPTION`（它要解析 APK 签名 PKCS#7，缺 Context）。
  2. 那 6 个字符串槽的真实语义（我们按 `docs/11 §5` 的推断填的）。
  3. 我们的 `mode`/`int[]` 与真机的 `int[3] + 3` 组合（已扫过一小片，未见变化）。

**诚实结论：`em=85` 的成因已定位到"cKey 校验失败"这一层，且我们把 cKey 从"解不开"推进到了
"能解开、vid 比对通过"，但最后一层校验仍未通过，`s=o` 未达成，原因标记为"未确认"。**

---

## 7. 交付代码

### 7.1 `replica/server/vinfo_phone.py`（新增，未改动任何既有文件）

```python
async def getvinfo_phone(vid, defn="sd", *, account=None) -> dict
    # -> {"s","em","exem","msg","code","items":[...],"hint","raw","request":{...}}
```

* 按 §2 的完整参数集 + §1 的 **POST / form body / 4 个头部**发请求；
* cKey 内部调 `ckey_native.make_ckey_phone(guid, vid, platform, encrypt_ver)`；
* `account` 只用来选 `guid` 和拼 `Cookie`（`vqq_vusession`/`vqq_vuserid`/`access_token`），
  **不做任何登录动作**；
* `items[]` 里 `{vid,fn,fvkey,url,playurl,br,...}` 与 `vinfo_live.py` 一致；
* `hint` 直接给出 `em.exem` 的实测语义（`EM_HINT`）。

### 7.2 附带：`ckey_oracle()` —— cKey 判定器

```python
async def ckey_oracle(vid, ckey, *, platform="10201", encrypt_ver="5.1") -> dict
```

把 §4.1 的发现包装成工具：用它判 cKey 比用 getvinfo 看 `em=85` 敏感得多
（`93.2` / `85.-12` / `85.-4` / `85.-16` 四档）。

### 7.3 实测（本机，2026-11-28）

```
$ python -c "from server import vinfo_phone as V; ..."
s= f em= 85 exem= -4
hint: cKey 可解密、vid 绑定通过，但最后一层校验不过（本模块当前落点，原因未确认）
items: 0
req: {"method": "POST", "url": "https://vv.video.qq.com/getvinfo", "ckey_len": 198, "has_cookie": false}
oracle(no ckey): f 93 2
```

**没有拿到 `s=o`。** 可播上游仍是 `vinfo_live.getinfo()`（web 匿名）：

```
$ vinfo_live.getinfo('i0032qxbi2v')  -> s=o em=0  fn=gzc_1000102_0b5324adaaaajiaosezvajtmbv6dgdnqanca.f100001.mp4  br=36
$ vinfo_live.getinfo('l337760t1ka')  -> s=o em=0  fn=gzc_1000035_0bc35aabwaaa6qaogoqisfvzl2gddpuaag2a.f622.mp4     br=47
```

---

## 8. 未确认 / 下一步

| # | 未确认点 | 建议下一步 |
|---|---|---|
| 1 | `exem=-4` 的确切校验项 | 需一个**真机成功样本**（真机同参数的 `cKey` + 响应），与我们的 cKey 做字节级对照；或用 Xposed/Frida 在真机上 hook `genCKey` 打印 15 个入参 |
| 2 | arm64 `.so` 的 6 字符串槽 vs dex 的 10 字符串签名 | 反汇编 `0x1472c` 重新逐条核对 `GetStringUTFChars` 调用点与缓冲偏移（`docs/11 §11.2` 有表，但槽位语义自评"中"） |
| 3 | 是否必须 `CkeyMoudleInit`/`Registration` | `Registration` 当前 `UC_ERR_EXCEPTION`（缺 Android Context + APK 签名）。可尝试伪造 `getPackageResourcePath` / `unzLocateFile` 桩 |
| 4 | `dsextinfo = TPDataTransportMgr.getGlobalAccessibleNativeInfo(11)` 的真值 | 需 `libtpdata.so`/`libtquic_static.so` 里同名 JNI 的 Unicorn 复刻（与 `ckey_native.py` 同套路）。实测它不影响 `em`，优先级低 |
| 5 | `qimei`/`qimei36` 是否需要真值 | 实测不影响 `em`；若最终确认 cKey 校验里含 qimei，可从 `libqimei` 的 `U.a`/`bb.a.c` 取 |
| 6 | 为什么 `l337760t1ka` 的 `getinfo` 时好时坏（`0.0` / `93.3`） | 服务端灰度和/或该片有独立的可用性窗口，与本次结论无关，但记录备查 |

---

## 9. 复现脚本索引（`temp/evidence/_evidence/`，本轮新增）

| 脚本 | 作用 |
|---|---|
| `gv_probe1.py` | `vv/vv6/bkvv6` 三个 host 对比 |
| `gv_probe2.py` | GET vs POST vs JSON body vs raw body |
| `gv_probe3.py` | `getinfo`/`getvinfo` × platform × 逐参数删除 |
| `gv_probe4.py` | size/参数名（`vid` vs `vids`）与"全量参数集" |
| `gv_probe5.py` | vid 有效性控制组 |
| `gv_probe6.py` | 11×11 个 `platform × sdtfrom` 全扫（165 组合） |
| `gv_probe7.py` | `defn`/`charge`/`device`/`encryptVer` 扫描 + vid 形状 |
| `gv_probe8.py` | UA / platform / `otype` 与 `encryptVer` 的交互 |
| `gv_probe9.py` | **`encryptVer` 开关定位（93.2 vs 85.-12 vs 0.2）** |
| `gv_probe10.py` | 用生成的 cKey 做 oracle 标定（首次看到 `-4`） |
| `gv_probe11.py` | cKey 各输入槽敏感性扫描 |
| `gv_probe12.py` | vid/guid 绑定 + encryptVer 变体 |
| `gv_probe13.py` | 带 `vusession` Cookie |
| `gv_abi.py` | GenCKey ABI 假说对照（Java 顺序会崩，佐证 `docs/11 §5` 的 ABI） |
| `gv_sweep1.py` | `int[]` × `mode` 全扫 |
| `gv_sweep2.py` | `x5/x6/x7` 当 platform int / qimei 对齐 / 40201 分支 |
| `gv_sweep3.py` | nonce / 重放 / 服务器时间（`checktime`）对齐 |
| `gv_encss.py` | **调用 `getencSS(0..3)` 取真实密钥料** |
| `gv_ss.py` | 17 组 `ss` 候选 |
| `gv_init.py` | `CkeyMoudleInit` / `Registration` 前置 |
| `gv_gap.py` | **§4.3b：platform × encryptVer × cKey 的 40 点交叉（证明 platform 无关）** |
| `gv_final.py` | §4 的完整矩阵（输出存 `gv_final_out.txt`） |
