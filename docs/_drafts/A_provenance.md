# A · 后台接口溯源 + 算法实现盘点

> **修订 v2（2026-11-29 07:57）**：`temp/reverse/smali/smali_all/` 已补齐 9.04.90 的**全部 33 个 dex**，
> 因此本文所有登录 / 保活 / TRPC / ilink 证据已从"dex 级"升级为
> `temp/reverse/smali/smali_all/classesN/<路径>.smali:行号` 文件级；旧样本 `temp/reverse/smali/smali3/5/7/8/18/21/27/29`（9.04.80）
> 的引用降级为**对照**保留。

> 本文回答一个问题：**后台这些接口都是从哪儿分析出来的**——哪个 app、哪个 dex、哪个文件、
> 哪个方法、哪些参数；参数的值从哪儿来、怎么算；哪些算法是完整实现的，哪些只是"调用 .so / 模拟执行 .so"，
> 哪些根本没做成。
>
> 本文是**溯源文档**，不重复推导协议内容。协议字段表、样例、时序请看 `docs/01..39`；
> 本文只负责把每条结论钉到「文件 : 方法 : 行号」上，并标注状态。

---

## 1. 阅读指南

### 1.1 这份文档怎么用

| 你想知道 | 看哪一节 |
|---|---|
| 两套 smali 分别是哪个版本、为什么行号会对不上 | §2（**先读这个**） |
| 某个复刻路由对应客户端的哪个接口、证据在哪个文件 | §3 |
| `guid / qimei / cKey / dsextinfo / vkey / sign` 到底怎么来的 | §4 |
| 哪些算法真跑通了、哪些是"同构替代"、哪些靠 .so | §5 |
| 哪些路走不通、为什么 | §6 |
| 怎么自己验一遍 | §7 |
| 所有 `文件:行号` 汇总 | §8 |

### 1.2 三种状态标记（全文统一）

| 标记 | 含义 | 判定标准 |
|---|---|---|
| `实测` | 结论有**对线上服务的真实请求/响应**支撑（抓包、脚本回显、可播性验证） | 有 `tools/*.py` 或 `replica/*test*.py` 的输出，且文档记录了原文 |
| `静态还原` | 结论来自 **smali / .so 静态阅读**，未对上游验证 | 能指到 `文件:方法:行号`，但**没有**线上回显 |
| `未确认` | 有线索但**缺关键输入**（缺 .so、缺证书、缺真 code、行号未复核…） | 文中写清"缺什么" |

补充约定：

* 状态可以叠加，写成 `静态还原 + 实测` 表示"静态读出、并且实测复现了"。
* 本文**不发明证据**。凡是本轮没有亲眼读到的行号，一律写 `未逐行核对` 并指向原文档。

### 1.3 与既有文档的关系

* 本文 §3 的"上游真实接口"一栏，全部来自 `docs/06_接口总清单.md` 的条目；
  本文新增的是 **dex / 文件 / 方法 / 行号** 这一层。
* 本文 §4 的参数清单，来自 `docs/18`（26 个 getvinfo 参数）、`docs/26`（逐项核对）、
  `docs/28`（dsextinfo）、`docs/19`（cKey 4.2 腿）、`docs/29/30`（QIMEI 注册）。
* **凡本文与旧文档冲突，以本文为准**，并会在对应位置写"（更正 docs/NN）"。

---

## 2. 样本与方法

### 2.1 两个 APK 的真实身份（本轮复核，**更正 README/docs/01 的版本口径**）

仓库里实际存在两份样本，**它们的版本号都不是 README 里写的那个组合**：

| 项 | 手机版 | TV 版 |
|---|---|---|
| 落盘位置 | `temp/apk/_apk/TencentVideo_V9.04.90.32548_20563.apk`（166,041,279 B）+ 解包后的 `temp/apk/_apk/dex/`（33 个 dex） | `temp/apk/_tv/`（**TV APK 本体未入库，只有解包产物**：6 dex + `lib/armeabi` + `assets`） |
| 包名 | `com.tencent.qqlive` | **`com.ktcp.csvideo`** |
| versionName | **`9.04.90.32548`** | **`17.9.0.2013`** |
| versionCode | `32548`（0x7f24） | `1252900` |
| DEX 数量 | **33**（`classes.dex` + `classes2..33.dex`） | **6**（`classes.dex` + `classes2..6.dex`） |
| 原生库 | `lib/arm64-v8a/` **53 个**（含 `libckeygenerator.so`、`libqimei.so`） | `lib/armeabi/` **仅一个 ABI**（27 个，含 `libckeygenerator.so`） |
| 电视特征 | 无 | `uses-feature android.software.leanback` / `android.hardware.type.television` |
| 证据 | `temp/apk/_apk/AndroidManifest.decoded.xml:1`（`package="com.tencent.qqlive" versionName="9.04.90.32548" versionCode="32548"`）；`python -c "zipfile…"` 读 APK 条目：13,192 entries / **33 dex** / **53 × arm64-v8a** | `tools/axml.py` 解析 `temp/apk/_tv/AndroidManifest.xml`：`package="com.ktcp.csvideo" versionName="17.9.0.2013" versionCode="1252900"` + `uses-feature leanback/television` |

> **三条硬证据**：
> 1. 手机包 33 dex、全部 `arm64-v8a`，且**同时含 `libqimei.so` 与 `libckeygenerator.so`**（TV 包没有 `libqimei.so`）；
> 2. TV 包 6 dex、只有 `armeabi`，manifest 明写 leanback/television；
> 3. 手机 dex 里 `const-string "9.04.90.32548"` 到处都是，例如
>    `temp/reverse/smali/smali_all/classes10/com/tencent/qqlive/ona/launch/task/launch/monitor/ApmServiceInitTask.smali:231`、
>    `temp/reverse/smali/smali_all/classes10/ko4/d.smali:1546`；而在 `smalitv1..6` 里搜 `32548` **0 命中**。

因此：

* **README/docs/01 里的 `9.04.80.32490` 是上一轮分析时的手机样本**，不是当前 `temp/apk/_apk/dex` 里的那份。
* `replica/server/config.py:74` 仍写着 `APP_VERSION_NAME = "9.04.80.32490"`（`config.py:74-76`），
  这是**历史值**；当前手机样本自报 `9.04.90.32548`。
* 实测取流时 `appVer` 改成 `9.04.90` 仍然 `s=o`（`docs/20` §3 表格），所以这个差异**不影响取流**，只影响溯源准确性。

### 2.2 两套 smali 的对应关系（这是最容易踩的坑）

| 目录 | 内容 | 版本 | 说明 |
|---|---|---|---|
| `temp/reverse/smali/smali_all/classesN/`（N ∈ {"" ,2..33}，**全部 33 个**） | 手机版 dex **逐个**反编译，**已补齐** | **9.04.90.32548** | 由 `tools/decompile_all.ps1` 生成，输入 `temp/apk/_apk/dex/*.dex`，输出 `temp/reverse/smali/smali_all/<dex名>`；本轮补反编译了 `classes3/5/7/8/18/21/27/29` |
| `temp/reverse/smali/smali3/ temp/reverse/smali/smali5/ temp/reverse/smali/smali7/ temp/reverse/smali/smali8/ temp/reverse/smali/smali18/ temp/reverse/smali/smali21/ temp/reverse/smali/smali27/ temp/reverse/smali/smali29/`（**根目录直接是 `com/` 等包**） | 手机版同号 dex 的**另一份**反编译 | **9.04.80.32490**（源包 `F:\浏览器下载\APK\腾讯视频-手机.apk`，即 README 那份） | `tools/decompile_all.ps1:11` 的 `$have` 列表：`classes3,5,7,8,18,21,27,29` —— 这 8 个 dex **原本就被跳过**（早已在 9.04.80 上反编译过）；**现已另存于 `smali_all`，`smaliN` 只作旧样本对照** |
| `temp/reverse/smali/smali5new/` | `classes5` 的又一份反编译（与 `smali5` 同源同大小，27,184 B 的 `l0.smali` 两份完全一致） | 9.04.80 | `docs/15` 用的就是 `smali5new` |
| `temp/reverse/dex/_off/classes8`、`temp/reverse/dex/_off2/classes10`、`temp/reverse/dex/_off26/classes26`、`temp/reverse/dex/_off28/classes28`、`temp/reverse/dex/_off9/…`、`temp/reverse/dex/_off15/…` 等 `_off*` | 单 dex 的补充反编译（登录/播放相关） | 混合 | 本轮已核对：**`temp/reverse/dex/_off/classes8` 与 `temp/reverse/smali/smali_all/classes8` 的三个登录文件字节数完全相同**（`LoginRequestModel.smali` 455,887 / `LoginPBRequest.smali` 21,567 / `h1.smali` 192,653）→ `temp/reverse/dex/_off/classes8` 就是 **9.04.90** 的 classes8 |
| `smalitv1..smalitv6/` | **TV 版** 6 个 dex 反编译 | **17.9.0.2013**（`com.ktcp.csvideo`） | TV 的播放器在 `smalitv3`（`.../tvkplayer/vinfo/vod/`） |

**推论（很重要）**：

* `docs/01..39` 里所有 `smali7:1234`、`smali29:...`、`temp/reverse/dex/_off15/...:2085` 这类引用属于 **9.04.80**；
  复核这些结论请改用 `temp/reverse/smali/smali_all/classesN` 的**同号 dex**，并把行号重新定位（见下）；
* **两个版本的 dex 归属会变**，这是最容易找错文件的地方（本轮实测）：

  | 内容 | 9.04.90（`smali_all`） | 9.04.80（`smaliN`） |
  |---|---|---|
  | 登录业务 `loginservice`（`LoginRequestModel` / `LoginPBRequest` / `h1`） | **`classes8`** | `classes7` |
  | `LoginDaemon` 里的 `alarmNotifiy AUTO_REFRESH_TOKEN:` | `classes8/…/h1.smali:6427` | `temp/reverse/smali/smali7/…/h1.smali:7308` |
  | `com/tencent/ilink/**`（176 个文件引用） | **`classes28`** | `classes27` |
  | `trpc.proto.standard.common.vbpb.RequestProtocol` | **`classes33`** | `classes18` |
  | `spp_hlw_phone_login`（短信下发） | **`classes8`** | `classes10` |
  | `CheckAndGetToken`（投屏保活） | **`classes23` / `classes30`** | `classes7` / `classes10`（`docs/03` 说法） |
  | TRPC 帧 `l0.smali`（`NXNetwork_PBFramePackage`） | `classes5`（行号 **+1** 漂移） | `classes5` |

* **行号漂移量不固定**，必须逐条重定位：
  * `classes5/…/l0.smali`：9.04.90 的 `const/16 v1, 0x10` 在 `:103`（旧 `smali5` `:102`）、`"930"` 在 `:135`（旧 `:134`）——**整体 +1**；
  * `classes8/…/h1.smali`：`scheduleRefresh, type :` 在 `:1640`（旧 `smali7` `:2210`）、`alarmNotifiy…` 在 `:6427`（旧 `:7308`）——**差几百行**；
  * `classes8/…/LoginRequestModel.smali` 与 `LoginPBRequest.smali`：**行号与旧样本逐一相同**（`:20355/:20360/:21755/:21760`、`:37/:69/:91/:100/:109`）；
  * `classes15` 播放器相关（`vinfo/d/j`、`vinfo/common/f`、`vinfo/ckey/CKeyFacade`、`vinfo/d/f`、`tools/config/g`）：**行号与旧样本一致**
    （`j.smali:2085` 仍是 `.method public a(Z)Ljava/util/Map;`，`CKeyFacade.smali:1672` 仍是 `getCKeyWithData`）。

### 2.3 两版差异的一个可复现样例（别把"类名一致"当成"内容一致"）

`trpc.video_media.cover_info_query.CoverInfoQueryApp/AppQuery` 这个接口**只存在于 9.04.90**：

```powershell
# 9.04.90：存在 → classes7，文件级可直接打开
tools\rg\ripgrep-14.1.1-x86_64-pc-windows-msvc\rg.exe -a -n --no-messages `
  'cover_info_query.CoverInfoQueryApp' temp/reverse/smali/smali_all\classes7
# temp/reverse/smali/smali_all\classes7\rb3\b.smali:205:  const-string/jumbo v1, "trpc.video_media.cover_info_query.CoverInfoQueryApp"
# temp/reverse/smali/smali_all\classes7\rb3\b.smali:210:  const-string/jumbo v2, "/trpc.video_media.cover_info_query.CoverInfoQueryApp/AppQuery"

# 9.04.80：0 命中
tools\rg\ripgrep-14.1.1-x86_64-pc-windows-msvc\rg.exe -a -l --no-messages 'CoverInfoQueryApp' smali7 temp/reverse/dex/_off\classes8
# （无输出）
```

也就是说：**类名/方法名大体一致，但个别接口只在某一版存在**，而且 dex 归属与行号都会变
（见 §2.2 的对照表）。引用行号时**必须带版本前缀**，否则复核的人会找错文件。

### 2.4 反编译与检索流程（可复现）

```powershell
# 1) 手机版：33 个 dex 全量反编译（已做过，输出 temp/reverse/smali/smali_all/<dex名>）
powershell -File tools\decompile_all.ps1

# 2) TV 版：6 个 dex
foreach (1..6) { java -jar tools\baksmali.jar d temp/apk/_tv\classesN.dex -o smalitvN --no-debug-info }
```

### 2.5 从字符串到类到方法：两个可复现命令

**（A）只知道接口路径，先定位它在哪个 dex**（走 33 dex 的字符串索引，秒级）：

```powershell
python temp/reverse/scripts/tools\pstr.py 'trpc.video_ucenter.auth_center.AuthCenter' 4
# classes8.dex     /trpc.video_ucenter.auth_center.AuthCenter/Login
# classes8.dex     /trpc.video_ucenter.auth_center.AuthCenter/Logout
# classes8.dex     /trpc.video_ucenter.auth_center.AuthCenter/RefreshToken
# classes8.dex     trpc.video_ucenter.auth_center.AuthCenter
```

**（B）知道类名，定位 dex 与文件，再用 ripgrep 取行号**：

```powershell
# 类名 → dex
python temp/reverse/scripts/tools\clsfind.py 'com/tencent/qqlive/tvkplayer/vinfo/ckey/CKeyFacade' 3
# classes15  Lcom/tencent/qqlive/tvkplayer/vinfo/ckey/CKeyFacade;

# 文件内取行号（必须 -a -n --no-messages）
tools\rg\ripgrep-14.1.1-x86_64-pc-windows-msvc\rg.exe -a -n --no-messages `
  '^\.method|getCKeyWithData' `
  temp/reverse/smali/smali_all\classes15\com\tencent\qqlive\tvkplayer\vinfo\ckey\CKeyFacade.smali
# 1672:.method public static getCKeyWithData(...)...
```

**（C）protobuf 字段号（从 Wire 的 `ProtoAdapter` 反推）**：

```powershell
python tools\proto_dump.py temp/reverse/smali/smali_all\classes28 com/tencent/auth_center/auth_center
# LoginRequest:
#   1: login_token_list (List)   2: from   3: dev_info   4: app_type
#   5: is_user_initiative        6: use_video_server_token
#   7: user_quick_login          9: sign_info
```

> 注：PowerShell 给 `rg.exe` 传参时**双引号会被吞**，所以本文所有 ripgrep 命令的模式里
> 一律不写 `"`，用 `.` 或字符类代替（这是实战踩出来的）。

---

## 3. 后台接口 → 客户端证据 总表（核心）

图例：来源 app 列 —— **手机** = `com.tencent.qqlive`；**TV** = `com.ktcp.csvideo`。
"dex" 列后面的 `(90)` / `(80)` 表示该行号出自 9.04.90 / 9.04.80 的反编译。

### 3.1 登录（Login）

| # | 复刻端路由（方法与路径） | 上游真实接口（host + path） | 来源 app | dex | smali 文件 : 方法 : 行号 | 状态 |
|---|---|---|---|---|---|---|
| 1 | `POST /trpc.video_ucenter.auth_center.AuthCenter/Login`（`routers/auth.py:232`） | `pbaccess.video.qq.com/trpc.video_ucenter.auth_center.AuthCenter/Login` | 手机 | **classes8** | **9.04.90**：`temp/reverse/smali/smali_all/classes8/…/loginservice/LoginRequestModel.smali:22354`（服务名 `trpc.video_ucenter.auth_center.AuthCenter`）、`:22359`（`/trpc.video_ucenter.auth_center.AuthCenter/Login`），所在方法 `d(VBLoginAccountInfo,Map,Function4)I`（`:22030`）。<br>对照 9.04.80：`temp/reverse/dex/_off/classes8` 与 `temp/reverse/smali/smali_all/classes8` 同一份，行号相同 | 静态还原 + 实测（复刻端 PB 同构） |
| 2 | `POST /trpc.anywhere_door.account.Account/Login`（`routers/auth.py:233`） | `pbaccess.video.qq.com/trpc.anywhere_door.account.Account/Login` | 手机 | **classes8** | **9.04.90**：`temp/reverse/smali/smali_all/classes8/…/loginservice/LoginPBRequest.smali:91`（`/trpc.anywhere_door.account.Account/Login`）；同文件 `:37`（`com.tencent.spp_rpc.bazel.RpcLogin`）、`:69`（`/GetTicket`）。<br>对照 9.04.80：`temp/reverse/smali/smali7/…/LoginPBRequest.smali:91`（**行号相同**） | 静态还原 + 实测（`docs/22` 实测 1107025/100005） |
| 3 | `POST /trpc.video_ucenter.auth_center.AuthCenter/Logout`（`routers/auth.py:368`） | 同路径 | 手机 | **classes8** | **9.04.90**：`LoginRequestModel.smali:21755`（服务名）、`:21760`（`/Logout`），所在方法 `b(VBLoginAccountInfo,LogoutType,Function3)I`（`:21674`）。<br>对照 9.04.80：`temp/reverse/dex/_off/classes8/…:21755/21760`（同一份文件） | 静态还原 |
| 4 | `POST /trpc.anywhere_door.account.Account/Logout`（`routers/auth.py:369`） | 同路径 | 手机 | **classes8** | **9.04.90**：`LoginPBRequest.smali:109`（`/trpc.anywhere_door.account.Account/Logout`）。<br>对照 9.04.80：`temp/reverse/smali/smali7/…:109`（相同） | 静态还原 |
| 5 | `POST /api/v1/auth/qq/login`（`routers/auth.py:280`） | `openmobile.qq.com/oauth2.0/m_authorize` → `code` → 接口 #1/#2 | 手机 | **classes28** / classes14 / classes33 | **9.04.90**：`temp/reverse/smali/smali_all/classes28/com/tencent/connect/auth/AuthAgent.smali:1390`（`https://openmobile.qq.com/oauth2.0/m_authorize?`）；appid 字面量 `101795054` 在 `classes14.dex`、`classes33.dex`（dex 级，`pstr`） | 实测（扫码出码 + 换令牌，`docs/21`） |
| 6 | `POST /api/v1/auth/wx/login`（`routers/auth.py:302`） | 微信开放平台 `SendAuth.Resp.code` → 接口 #1/#2 | 手机 | 未定位 | `WXFastLogin` 相关类本轮未定位到具体文件 | 未确认（需 appsecret / 需真机微信 SDK） |
| 7 | `POST /api/v1/auth/phone/sms`（`routers/auth.py:327`） | `vip.video.qq.com/fcgi-bin/comm_cgi?name=spp_hlw_phone_login&cmd=25460&otype=xjson` | 手机 | **classes8** | **9.04.90**：`temp/reverse/smali/smali_all/classes8/com/tencent/qqlive/modules/vb/loginservice/x3.smali:1569`（所在方法 `y(...)` `:1557`）；另一处 `temp/reverse/smali/smali_all/classes8/com/tencent/qqlive/modules/vblogin/common/g.smali:1433`。<br>对照 9.04.80：`docs/02` §3 记为 classes10（**dex 归属变了**） | 静态还原 |
| 8 | `POST /api/v1/auth/phone/login`（`routers/auth.py:339`） | 同 #1，`LoginToken.token_key_type = 34 (PHONE_VERIFY_CODE)` / `35 (PHONE_ONE_CLICK)` | 手机 | classes28 | **9.04.90**：`temp/reverse/smali/smali_all/classes28/…/TokenKeyType.smali:563`（`PHONE_VERIFY_CODE`，`<init>(…,0x11,0x22)` → value=34）、`:593`（`PHONE_ONE_CLICK` → 35） | 静态还原 + 实测（复刻端自洽） |
| 9 | `GET /api/v1/auth/me`（`routers/auth.py:389`） | 无上游（本地令牌表） | — | — | `replica/server/security.py:147 token_bundle()` | 实测 |
| 10 | `POST /api/v1/auth/refresh`（`routers/keepalive.py:143`） | 同 #1 的 `RefreshToken` 族 | 手机 | **classes8** | 见 §3.2 #1（`:20360` / `:21961` / `:23197` 三处 RefreshToken） | 静态还原 |

登录请求体字段号（9.04.90 侧，`proto_dump` 实测，**与 `replica/server/proto.py:230` 完全一致**）：

```text
LoginRequest:  1 login_token_list / 2 from / 3 dev_info / 4 app_type
               5 is_user_initiative / 6 use_video_server_token / 7 user_quick_login / 9 sign_info
LoginToken:    1 token_key_type / 2 token_appid / 3 token_uin / 4 tokenid
               5 token_value / 6 token_code / 7 refresh_value / 8 third_appid
DevInfo:       1 plat_type / 2 push_token / 3 guid / 4 devid / 5 from_info / 6 qimei36
LoginResponse: 1 inner_token / 2 wxuser_token_info / 3 qquser_token_info / 4 hwencrypt_info
               5 bnew_user / 6 next_logintype / 7 extend_data(map) / 8 vuserver_token
               9 user_token_info / 10 tel_bind_info / 11 fvip_info
```

> **注意**：`replica/server/proto.py:264-265` 里的 `code:100 / msg:101` 是**复刻端自造的**
> （上游 `LoginResponse` 只有 1..11，见上面的 dump）。这是"同构 + 自洽"的一部分，不是还原结果。

### 3.2 账号保活（Keepalive）

| # | 复刻端路由 | 上游真实接口 | 来源 app | dex | smali 文件 : 方法 : 行号 | 状态 |
|---|---|---|---|---|---|---|
| 1 | `POST /trpc.video_ucenter.auth_center.AuthCenter/RefreshToken`（`routers/keepalive.py:103`） | 同路径（`pbaccess.video.qq.com`） | 手机 | **classes8** | **9.04.90**：`LoginRequestModel.smali:20360`（服务名 `:20355`，方法 `W(RefreshTokenRequest,…)I` `:20329`）；另两处同族调用 `:21961`、`:23197` | 静态还原 |
| 2 | `POST /trpc.anywhere_door.account.Account/Refresh`（`routers/keepalive.py:104`） | 同路径 | 手机 | **classes8** | **9.04.90**：`LoginPBRequest.smali:100`（`/trpc.anywhere_door.account.Account/Refresh`）。对照 9.04.80：`temp/reverse/smali/smali7/…:100`（相同） | 静态还原 + 实测（`docs/15` §5：空参 → `1100006 登录态异常，请重新登录`） |
| 3 | `GET /trpc.kt_st_login.authrefresh.Authrefresh/CheckAndGetToken`（`routers/keepalive.py:152`） | `…Authrefresh/CheckAndGetToken?source_sence=cast&guid=` | 手机 | **classes23 / classes30** | **9.04.90**：`temp/reverse/smali/smali_all/classes23/com/ktcp/projection/login/request/LoginAuthRefreshRequest.smali:109`（`https://%s/trpc.kt_st_login.authrefresh.Authrefresh/CheckAndGetToken?source_sence=cast&guid=`）；另有 `temp/reverse/smali/smali_all/classes30/ig0/a.smali:939`（同 path、无 host） | 静态还原（**更正 `docs/03` §4 的 "classes7/classes10"**） |
| 4 | `POST /api/v1/auth/autologin`（`routers/keepalive.py:174`） | 等价于 `RefreshToken` + `user_quick_login=true` | 手机 | classes28 | **9.04.90**：`temp/reverse/smali/smali_all/classes28/…/RefreshSource.smali:78`（`SOURCE_QUICK_LOGIN`，`:81` `<init>(…,0x1,0x1)` → value=1） | 静态还原 |
| 5 | `POST /api/v1/auth/heartbeat`（`routers/keepalive.py:192`） | 无单一上游：等价于 Alarm 探针 | 手机 | **classes8** | **9.04.90**：`temp/reverse/smali/smali_all/classes8/…/loginservice/h1.smali:6427`（日志 `alarmNotifiy AUTO_REFRESH_TOKEN:`），所在方法 `j(ILoginRequestHandler)V`（`:6394`）。对照 9.04.80：`temp/reverse/smali/smali7/…/h1.smali:7308` | 静态还原 |
| 6 | `GET /api/v1/auth/token/state`（`routers/keepalive.py:217`） | `RefreshSource = SOURCE_CHECK_TOKEN_STATE(2)` | 手机 | classes28 | **9.04.90**：`RefreshSource.smali:99`（`const/4 v6, 0x2`）、`:102`（`<init>(…,0x2,0x2)`） | 静态还原 |
| 7 | 续期时刻公式（`accounts.ensure_token`，`replica/server/accounts.py:544`） | 无（客户端本地算） | 手机 | **classes8** | **9.04.90**：`h1.smali:1640`（日志 `scheduleRefresh, type :`，所在方法 `E(IZI)J` `:1619`）、`:1846`（`scheduleRefresh failed, account is null or not login or overdue`）、`:6427`（Alarm 到点回调）。`calcRefreshTime/getNextRefreshTime` 的具体实现本轮**未逐行反编译对齐**（旧公式见 `docs/03` §2） | 静态还原（公式部分 `未确认`） |

> **本轮同时更正一条旧结论**：`docs/03` §1 说 `LoginDaemonImpl` 的方法是
> `scheduleRefresh / cancelScheduleRefresh / s(int)`，那是 **9.04.80 的名字**；
> 9.04.90 里这些方法已被混淆成 `E(IZI)J` / `j(ILoginRequestHandler)V` 等，
> **日志字符串没变**（这是仍然能定位它们的原因）。

**保活节奏（`docs/03` §2）的公式**（复刻端等价实现见 `replica/server/config.py:91-93`）：

```text
nextRefresh = videoCreateTime + min(accessTokenExpireTime, videoExpireTime) - clockOffset
RefreshSource: 0 SOURCE_NORMAL(Alarm 定时) / 1 SOURCE_QUICK_LOGIN(冷启) / 2 SOURCE_CHECK_TOKEN_STATE(自检)
```

`RefreshSource` 三个值的**数值本轮已逐条核对**（`temp/reverse/smali/smali_all/classes28/…/RefreshSource.smali`）：

| 名称 | 值 | 行号（常量 → 构造） |
|---|---|---|
| `SOURCE_NORMAL` | 0 | `:57`(`const/4 v2,0x0`) → `:60` |
| `SOURCE_QUICK_LOGIN` | 1 | `:78`(`const/4 v4,0x1`) → `:81` |
| `SOURCE_CHECK_TOKEN_STATE` | 2 | `:99`(`const/4 v6,0x2`) → `:102` |

### 3.3 视频播放（Playback）

| # | 复刻端路由 | 上游真实接口 | 来源 app | dex | smali 文件 : 方法 : 行号 | 状态 |
|---|---|---|---|---|---|---|
| 1 | `GET/POST /getvinfo`（`routers/play.py:110-111`） | `vv.video.qq.com/getvinfo`（`vv6` / `bkvv6` / `testvv` / `prevv`） | 手机 | classes15 | `tools/config/g.smali:194`（vv）、`:346`（vv6）、`:235`（bkvv6）、`:201`（testvv）、`:208`（prevv） | 静态还原 + 实测（`s=o em=0 exem=0`，`docs/20`） |
| 2 | `GET/POST /checktime`（`routers/play.py:178-179`） | `vv.video.qq.com/checktime`（+`vv6`/`bkvv6`/`vtrain`） | 手机 | classes15 | `tools/config/g.smali:383`、`:422`、`:459`、`:496` | 静态还原 |
| 3 | `GET/POST /batchvinfo`（`routers/play.py:192-193`） | `vv.video.qq.com/batchvinfo` | 手机 | classes15 | `tools/config/g.smali:913`、`:954`（bkvv6） | 静态还原 |
| 4 | `GET/POST /getvmind`（`routers/play.py:211-212`） | `vv.video.qq.com/getvmind`、`vv6.video.qq.com/diffvmind` | 手机 | **classes13**（不是 classes15） | **更正 `docs/04` §1**：9.04.90 的 `classes15` 里**没有** `getvmind` 字面量（`rg` 0 命中）；只在广告配置类里出现 —— `temp/reverse/smali/smali_all/classes13/com/tencent/qqlive/qadconfig/adinfo/QAdServerInfoConfig.smali:29`（`https://vv.video.qq.com/getvmind?otype=xml&`）。播放器侧的 `getvmind` 端点**未确认**（可能已动态拼装或移除） | 未确认 |
| 5 | `GET/POST /api/v1/play/vkey`（`routers/play.py:230-231`） | 客户端本地拼接 `url?vkey=&br=&fmt=&sdtfrom=` | 手机 | classes15 | `vinfo/d/f.smali:118`（`?vkey=`）、`:126`（`&br=`）、`:138`（`&fmt=`）、`:146`（`&sdtfrom=`）；`:57` 另一处 `&sdtfrom=` | 静态还原 + 实测（`docs/34` vkey 与直链关系） |
| 6 | `POST /admin/api/ckey`（`routers/admin.py:386`） | 客户端 `CKeyFacade.genCKey`（JNI） | 手机 | classes15 | `vinfo/common/f.smali:161`（调 `getCKeyWithData`）；`vinfo/ckey/CKeyFacade.smali:1672`（入口）、`:1130`（`native genCKey` 声明） | 实测（2.0 腿 240 字符被服务端接受） |
| 7 | `GET/POST /api/v1/play/definitions`（`routers/play.py:258`） | 响应侧 `fl.fi[]` 档位表 | 手机 | classes15 | `vinfo_phone._defn_list()` 解析上游；上游字段见 `docs/20` §4 | 实测 |
| 8 | `GET /getvinfo`（TV 格式） | TV 走 `otype=xml` + `…/vinfo/vod/` 解析器 | **TV** | smalitv3 | `temp/reverse/smali/smalitv3/…/tvkplayer/vinfo/vod/b.smali`（`otype`=`xml`，`docs/35` §1.1）；`TVKCGIVideoInfoBuilder.smali`（XML 节点） | 静态还原 |
| 9 | 网关 TV XML 渲染（`replica/server/tvxml.py`） | — | TV | smalitv3 | 同上 + `temp/reverse/smali/smalitv3/wd/i.smali` 的 `?vkey=` | 实测（`replica/test_new_features.py` 8 项） |

`getvinfo` 参数装配点（**本轮逐行读过，9.04.90 = 9.04.80 同行号**）：
`temp/reverse/smali/smali_all/classes15/com/tencent/qqlive/tvkplayer/vinfo/d/j.smali`，方法
`public a(Z)Ljava/util/Map;`（`:2085`）。

### 3.4 视频解析（Parse）

| # | 复刻端路由 | 上游真实行为 | 来源 app | dex | smali 文件 : 方法 : 行号 | 状态 |
|---|---|---|---|---|---|---|
| 1 | `POST /api/v1/parse/link`（`routers/parse.py:282`） | 深链 `txvideo://v.qq.com/VideoDetailActivity?cid=&vid=` | 手机 | **classes7**（9.04.90） | **9.04.90**：`clsfind` 命中 `classes7 Lcom/tencent/qqlive/module/videoreport/scheme/SchemeRouterActivity;`；intent-filter 见 `temp/apk/_apk/AndroidManifest.decoded.xml`（`docs/05:18-32` 记录的是 9.04.80 的 `classes10/classes5`） | 静态还原 + 实测 |
| 2 | `POST /api/v1/parse/clipboard`（`routers/parse.py:299`） | 剪贴板识别（`clipboard_str` / `clip_rule`） | 手机 | **更正归属** | **本轮更正**：`pstr 'clip_rule'` 命中的 `classes12` 其实是 **SVG 库**的 `com.caverock.androidsvg.SVGParser$SVGAttr.clip_rule`（`temp/reverse/smali/smali_all/classes12/com/caverock/androidsvg/SVGParser$SVGAttr.smali:48`、`:316`），与剪贴板无关；`clipboard_str` 则属于广告 PB —— `temp/reverse/smali/smali_all/classes13/y95/e.smali:146`、`classes13/nc5/b.smali:3332`（`AdOpenAppAction.clipboard_str`）。**真正的剪贴板识别类在 9.04.90 未定位** | 未确认（`docs/05` §4 的 `clip_rule/clipboard_str` 结论对 9.04.90 不成立） |
| 3 | `GET /api/v1/parse/playsource`（`routers/parse.py:362`） | `pbaccess.video.qq.com/trpc.videosearch.search_cgi.http/load_playsource_list_info?origin=1` | 手机 | **classes19** | **9.04.90**：`temp/reverse/smali/smali_all/classes19/com/tencent/video/search/business/model/ChapterEpisodeModelKt.smali:524`（整条 URL 字面量） | 静态还原 |
| 4 | `POST /api/v1/parse/batch`（`routers/parse.py:312`） | 无独立上游（循环 #1/#3） | — | — | `routers/parse.py:312` | 实测 |
| 5 | `GET /api/v1/parse/history`（`routers/parse.py:339`） | 无上游（`parse_tasks` 表） | — | — | `replica/server/db.py` | 实测 |
| 6 | 网页嗅探（`NetworkSniffResultActivity`） | WebView 被动抓流 | 手机 | classes10 / classes5 | `docs/05` §5 | 未实现（不打算做） |

### 3.5 扫码登录（QR）

| # | 复刻端路由 | 上游真实接口 | 来源 app | dex | smali 文件 : 方法 : 行号 | 状态 |
|---|---|---|---|---|---|---|
| 1 | `POST /admin/api/qr/create`（`routers/qrlogin.py:34`） | 本机确认页（演示模式）/ `graph.qq.com/oauth2.0/authorize`（真模式，`oauth.py:26`） | — | — | `replica/server/qrsvc.py` | 实测（自洽） |
| 2 | `GET /scan/{qr_id}`（`routers/qrlogin.py:174`）、`/api/v1/qr/*`（`:185-235`） | 无上游 | — | — | `routers/qrlogin.py` | 实测 |
| 3 | `POST /admin/api/accounts/login/qqcode`（`routers/qrlogin.py:511`） | `m_authorize`（`response_type=code`）→ `code` → `AuthCenter/Login` | 手机 | classes28 / **classes30** | 出码 URL：`temp/reverse/smali/smali_all/classes28/com/tencent/connect/auth/AuthAgent.smali:1390`；**`sign` 实现（9.04.90）**：`temp/reverse/smali/smali_all/classes30/com/tencent/open/utils/n.smali:1314`（方法 `b(Context,String)String`）→ `:1330` `getPackageName()`、`:1347` `signatures[]`、`:1349` `"MD5"`、`:1441` `-->signEncryped: `；复刻端 `qq_code_login.qq_sign()`（`replica/server/qq_code_login.py:113`）。对照 9.04.80：`temp/reverse/smali/smali29/…/n.smali:1315-1456`（`docs/15` §6，行号几乎相同） | 实测（`QQ_HULIAN(10)`/`QQ_CODE(11)` 换到视频侧会话） |
| 4 | `POST /admin/api/tvlogin/start`（`routers/tvlogin.py:242`） | `tv.video.qq.com/trpc.kt_st_multiscreen.uuid.UUID/GenerateWSID?guid=&batch_size=3` | **TV** | smalitv1 | `temp/reverse/smali/smalitv1/nb/a.smali:3620`（`U1` 常量，`docs/10` §2.1）；URL 拼装 `temp/reverse/smali/smalitv2/…/activity/login/h.smali:175-207` | 实测（出码成功，`docs/10` §8.1） |
| 5 | TV 出码 `GET /i-tvbin/login/qrencode?size=150&url=&time=` | 同左 | **TV** | smalitv2 | `temp/reverse/smali/smalitv2/…/activity/login/h.smali:36-207`；`docs/10` §2.3 | 实测 |
| 6 | TV 收货：WSS `wss://connect.play.ott.video.qq.com/tv/web-channel/web-set/connect` + 长轮询 `…/multiscreen/polling/pull` | 同左 | **TV** | smalitv5 | `temp/reverse/smali/smalitv5/…/pay/WebSocketIdProvider.smali:105-139,181-213`（`docs/10` §1） | 实测（WSS 端到端，`docs/10` §8.8） |
| 7 | `replica/server/ilink_qr.py`（ilink 扫码） | 走 mars 长连接，非 HTTP | 手机 | **classes28**（9.04.90）/ `smali27`（9.04.80） | **9.04.90**：`temp/reverse/smali/smali_all/classes28/com/tencent/ilink/AuthManager.smali:72`（`const-string/jumbo p2, "ilink2"`）→ `:77` `ZidlLibraryLoader->loadLibrary("ilink2","ilink2")`；`classes28` 内含 `com/tencent/ilink` 的**文件 176 个**。<br>**对照 9.04.80**：`temp/reverse/smali/smali27/`（旧样本目录）内 `com/tencent/ilink` 209 处引用（`docs/22` ④ 记的就是这个目录，**不是** `temp/reverse/smali/smali_all/classes27`） | ❌ 不可行（缺 `libilink2.so`；两个 APK 的 `lib/**` 都没有） |

### 3.6 客户端网关 + 账号池（Gateway / Pool）

| # | 复刻端路由 | 上游真实接口 | 来源 app | dex | 证据 | 状态 |
|---|---|---|---|---|---|---|
| 1 | `POST /api/v1/gateway/vinfo`（`routers/gateway.py:305`） | 手机端 `getvinfo`（form body） | 手机 | classes15 | `gateway._live_getinfo()`（`replica/server/gateway.py:333`）→ `vinfo_phone.getvinfo_phone()` | 实测 |
| 2 | `POST /api/v1/gateway/parse`（`routers/gateway.py:368`） | `load_playsource_list_info` + `getvinfo` | 手机 | classes19 / classes15 | `pstr`（classes19）+ `docs/05` §3 | 实测 |
| 3 | `POST /api/v1/gateway/batch`（`routers/gateway.py:452`） | 同 #1（≤20） | 手机 | classes15 | `gateway.call_vinfo()`（`gateway.py:644`） | 实测 |
| 4 | `POST /api/v1/gateway/route`（`routers/gateway.py:254`） | 无（免费/VIP 分流决策） | — | — | `gateway.decide()`（`gateway.py:63`） | 实测 |
| 5 | `GET /api/v1/gateway/health`（`routers/gateway.py:528`） | 无 | — | — | `accounts.stats()`（`accounts.py:95`） | 实测 |
| 6 | `POST /admin/api/accounts/{id}/refresh`（`routers/qrlogin.py:285`） | `RefreshToken` | 手机 | classes8 | `accounts.refresh_real()`（`accounts.py:470`，PB 解析 `_pb_parse` `:435`） | 实测 |
| 7 | `POST /admin/api/accounts/{id}/test`（`routers/qrlogin.py:301`） | `getvinfo` 真跑一次 | 手机 | classes15 | `accounts.ensure_token()`（`accounts.py:544`） | 实测 |
| 8 | `POST /admin/api/accounts/import`（`routers/qrlogin.py:333`） | 无（导入真机令牌） | — | — | `accounts.register_external()`（`accounts.py:190`）、`security.adopt_tokens()`（`security.py:98`） | 实测 |
| 9 | `GET /admin/api/accounts`（`routers/qrlogin.py:244`） | 无 | — | — | `accounts.list_accounts()`（`accounts.py:76`） | 实测 |
| 10 | `GET/POST/DELETE /admin/api/apikeys*`（`routers/qrlogin.py:686-726`） | 无（复刻端新增） | — | — | `gateway.read_api_key()`（`gateway.py:1009`） | 实测 |
| 11 | `GET /admin/api/gateway/logs`（`routers/qrlogin.py:737`） | 无 | — | — | `gateway._log()`（`gateway.py:968`） | 实测 |

### 3.7 解析缓存（Cache）

| # | 复刻端路由 | 上游 | 来源 app | 证据 | 状态 |
|---|---|---|---|---|---|
| 1 | `GET /admin/api/parse-cache`（`routers/admin.py:294`） | 无（`parse_cache` 表） | — | `replica/server/cache.py:236 list_cache()` | 实测 |
| 2 | `DELETE /admin/api/parse-cache/{vid}`（`routers/admin.py:307`） | 无 | — | `cache.py:153 delete()` | 实测 |
| 3 | `POST /admin/api/parse-cache/purge`（`routers/admin.py:320`） | 无 | — | `cache.py:170 purge()` | 实测 |
| 4 | 缓存 TTL 决策 | **上游 `vi.ct` = 21600s**（实测） | 手机 | `cache._expire_ttl()`（`cache.py:62`）、`config.py:158 STREAM_URL_TTL` | 实测（`docs/34` §5） |

### 3.8 服务用户 / 设备授权（App Users & Devices）

| # | 复刻端路由 | 上游 | 来源 app | 证据 | 状态 |
|---|---|---|---|---|---|
| 1 | `POST /api/v1/app/register`（`routers/appusers.py:143`） | 无（复刻端新增） | — | `appusers.register()`（`appusers.py:96`） | 实测 |
| 2 | `POST /api/v1/app/login`（`routers/appusers.py:182`） | 无 | — | `appusers.login()`（`appusers.py:275`）、`issue_session()`（`:236`） | 实测 |
| 3 | `GET /api/v1/app/me`、`PATCH`（`routers/appusers.py:223,231`） | 无 | — | `appusers.public()`（`:43`） | 实测 |
| 4 | `GET/POST /api/v1/app/devices`、`DELETE /{ref}`（`routers/appusers.py:276,323,389`） | 无 | — | `appusers.ensure_device()`（`:368`）、`authorize_device()`（`:394`） | 实测 |
| 5 | `POST /api/v1/app/match`、`/match/poll`、`/bind`（`routers/appusers.py:294,314,303`） | 无（配对码） | — | `authorization.create_match()`（`authorization.py:54`）、`bind_match()`（`:73`）、`poll_match()`（`:92`） | 实测（`docs/33`） |
| 6 | 设备默认清晰度/上限（`PATCH /admin/api/app-devices/{id}`，`routers/appusers.py:590`） | 上游 `fl.fi` 的 `sb=1` 判定实际档位 | 手机 | `gateway._picked_tier()`（`gateway.py:443`）、`_served_defn()`（`:457`） | 实测（`docs/39`） |
| 7 | `GET /admin/api/app-users`、`/app-devices`、`/app-stats`（`routers/appusers.py:417,575,633`） | 无 | — | `appusers.list_users()`（`:209`） | 实测 |

### 3.9 管理后台（Admin，复刻端新增，上游无对应）

| 复刻端路由 | 复刻实现 | 说明 |
|---|---|---|
| `POST /admin/api/login`（`routers/admin.py:69`） | — | 管理员登录（`admin`/`admin888`，`config.py:36-37`） |
| `GET /admin/api/overview`（`:91`） | — | 概览统计 + 复刻配置 |
| `GET /admin/api/users`、`PATCH /{id}`、`POST /{id}/revoke`（`:168,205,223`） | — | 账号管理 |
| `GET /admin/api/tokens`、`POST /{id}/revoke`（`:234,256`） | `security.revoke()`（`security.py:193`） | 令牌管理 |
| `GET /admin/api/parse/tasks`、`/plays`、`/devices`（`:267,334,348`） | — | 任务/播放/设备 |
| `GET /admin/api/logs`（`:355`） | — | 请求日志 |
| `GET /admin/api/catalog`（`:369`） | `catalog.py` | 片库 |
| `POST /admin/api/ckey`（`:386`） | `security.make_ckey()`（`security.py:227`） | 联调 ckey（**同构替代**，见 §5） |
| `GET /admin/api/endpoints`（`:405`） | — | 接口清单页数据源 |
| `GET /admin/api/schemas`（`:556`） | `proto.py` | protobuf 字段表（与 `proto_dump` 结果一致） |
| `POST /admin/api/debug/call`（`:511`） | — | 进程内 ASGI 直连调试 |
| `GET /admin/api/storage`、`POST`（`routers/settings.py:20,28`） | — | 存储设置 |
| `GET /admin/api/login/payloads`（`routers/tvlogin.py:213`） | — | 登录报文模板 |
| `POST /admin/api/accounts/import-web`（`routers/tvlogin.py:140`） | `tvlogin.py` | 导入网页端令牌 |

### 3.10 总表行数与小计

| 分组 | 行数 |
|---|---|
| 3.1 登录 | 10 |
| 3.2 保活 | 7（含公式 1 行） |
| 3.3 播放 | 9 |
| 3.4 解析 | 6 |
| 3.5 扫码 | 7 |
| 3.6 网关/账号池 | 11 |
| 3.7 缓存 | 4 |
| 3.8 服务用户/设备 | 7 |
| 3.9 管理后台 | 14 |
| **合计** | **75** |

> 其中"上游真实接口"一栏指向**腾讯外部域名**的行，集中在 3.1 / 3.2 / 3.3 / 3.5 / 3.6 五组；
> 3.7 / 3.8 / 3.9 基本上是复刻端新增能力（无上游），3.4 只有 `load_playsource_list_info` 一条是真 HTTP 接口
> （其余是深链/剪贴板/本地表）。

---

## 4. 参数来源与算法

### 4.0 先记住一件事：`getvinfo` 的一半参数**静态读不出来**

`j.smali` 的 `a(Z)` 里，`platform / sdtfrom / guid / qimei / devicemodel / osver / manufacturer`
全部来自 **播放器 SDK 的宿主注入**（`TVKCommParams` / `tools/baseinfo/a`），SDK 内**没有这些值**。

```text
j.smali:2291  const-string/jumbo p1, "platform"
j.smali:2294  invoke-static {}, Lcom/tencent/qqlive/tvkplayer/tools/baseinfo/a;->f()Ljava/lang/String;
j.smali:2300  const-string/jumbo p1, "sdtfrom"
j.smali:2303  invoke-static {}, Lcom/tencent/qqlive/tvkplayer/tools/baseinfo/a;->h()Ljava/lang/String;
```

再往下追一层，`baseinfo/a.smali:691`（`f()`）→ `:695` `invoke-static {}, Lcom/tencent/qqlive/tvkplayer/tools/a/a;->c()`
→ `:711` 判断空 → `:715` 返回字面量 `"0"`。

**结论**：`10303`、`v5000` 这类值只能**实测**得到（`docs/18`/`docs/20` 的真机抓包），
静态阅读永远读不到。本文对这类参数一律标 `实测`，并在"代码出处"一栏写清"取值来源是宿主注入"。

---

### 4.1 设备身份族

| 参数 | 客户端怎么来（smali 出处） | 复刻端怎么来（文件:函数） | 格式 / 长度 | 随机? | 落库复用? | 状态 |
|---|---|---|---|---|---|---|
| `guid` | 手机：`j.smali:2497` 键 + `:2500` `TVKCommParams.getStaGuid()`；TV：`temp/reverse/smali/smalitv1/com/ktcp/local/DeviceIdentity.smali:42-54`（`UUID.randomUUID().toString().replace("-","")`，`docs/10` §1） | `identity.new_guid()`（`identity.py:51-53`）= `md5(16 随机字节)` | 32 位小写 hex | 生成一次 | 是（`device_identities.guid`） | 静态还原 + 实测 |
| `devid` | `DevInfo.devid` 是 protobuf 字段 4（`proto_dump` 实测：`DevInfo: 4 devid (String)`）；**取值来源未定位** | `identity.devid_for(guid)`（`identity.py:61-62`）= `"dev_" + guid[:12]` | `dev_` + 12 hex | 随 guid | 是 | 未确认（客户端侧生成规则） |
| `qimei36` | `j.smali:2506` 键 `qimei` + `getQimei36()`；SDK：`temp/reverse/smali/smali_all/classes31/com/tencent/qimei/av/a.smali:63`（键 `"2"`）、`:84`（键 `"3"`）→ `getQimei36()` 读 `"3"` | `qimei_gen.acquire()`（`qimei_gen.py:71`）→ `qimei_reg.register()`（`qimei_reg.py:219`） | **36 位 hex** | 服务端签发 | 是（一账号一次） | 实测（`docs/30`） |
| `qimei16` | 同上，读键 `"2"`；截断逻辑 `temp/reverse/smali/smali_all/classes31/com/tencent/qimei/t/a.smali:6 a(String)` → `:20 const/16 0x10` → `:41 substring(II)` | `qimei_gen.make_qimei()`（`qimei_gen.py:47-51`）`raw16.hex()[:16]` 且 `rjust(16,"0")` | **恒 16 字符** | 同上 | 是 | 静态还原 + 实测 |
| `model` | `j.smali:2515` 键 `devicemodel` ← `al.d()`（宿主注入） | `identity.DEFAULT_MODEL`（`identity.py:34`）= `"Replica Device"` | 字符串 | 固定 | 是 | 实测（不绑定，见 `docs/26`） |
| `platform` | `j.smali:2291/2294`（`baseinfo/a.f()`）；真机手机 = `10303` | `config.py:79 PLATFORM_ANDROID="10201"`；手机取流用 `gateway.PHONE_PLATFORM`（`gateway.py:381`） | 数字串 | 固定 | 是 | 实测（`docs/20`：`10303` 才是手机端；`10201` → `85.-12`） |
| `sdtfrom` | `j.smali:2300/2303`（`baseinfo/a.h()`）；真机 = `v5000` | `config.py:81 SDTFROM_ANDROID="v1010"`；手机取流用 `PHONE_SDTFROM`（`gateway.py:382`） | 字符串 | 固定 | 是 | 实测 |
| `appVer` | `j.smali:2381` ← `al.b(ctx)` | `config.py:74 APP_VERSION_NAME="9.04.80.32490"`（历史值） | `x.y.z.build` | 固定 | 是 | 实测（不绑定） |
| `osver` | `j.smali:2524` ← `al.i()` | `identity.DEFAULT_OS`（`identity.py:35`）= `"Android 14"` | 字符串 | 固定 | 是 | 实测（不绑定） |
| `manufacturer` | `j.smali:2533` ← `al.e()` | 同 model 策略 | 字符串 | 固定 | 是 | 实测（不绑定） |
| `screeninfo` | `j.smali:2481` 键 + `:2462` 字面量 `"*"`（= `宽*高`） | `vinfo_phone.build_params()`（`vinfo_phone.py:189`）= `"1080*1920"`；网关 `"1080*2340"`（`gateway.py:313`） | `W*H` | 固定 | 否 | 实测（不绑定） |

**设备身份唯一化**（`docs/38` 的落地）：`identity.ensure()`（`identity.py:198`）保证
"同一 owner / 同一 guid 永远得到同一组"，并把 `qimei_source` 记成
`explicit / ola / local / legacy`（`identity.py:178,183,332`）；
老账号回填走 `identity.backfill_accounts()`（`identity.py:342`，**不发网络**）。

### 4.2 `cKey` / `encryptVer` / `cipher`

#### 4.2.1 `encryptVer` 的决定链（静态，已逐行读）

```text
vinfo/d/j.smali:2410   "encryptVer"  ← vinfo/common/f.smali 的 a()
vinfo/common/f.smali:284  .method public static a()Ljava/lang/String;
vinfo/common/f.smali:288  sget TVKMediaPlayerConfig$PlayerConfig;->encrypt_ver:I
vinfo/common/f.smali:290-294  0x41(65) → "4.1"
vinfo/common/f.smali:299-303  0x42(66) → "4.2"
vinfo/common/f.smali:307-308  其它     → "5.1"
```

#### 4.2.2 两条腿（这是全文最关键的工程结论）

| `encryptVer` | cKey 产出者 | 长度 / 形态 | 复刻端 | 服务端实测 |
|---|---|---|---|---|
| `4.1` / `4.2` / `5.1` | `libqimei.so` → `com.tencent.qqlive.tvkplayer.vinfo.ckey.CKeyFacade` | 1130 字符、`--01` + base64url(844B) | `replica/server/ckey_qimei.py`（Unicorn 模拟）→ **恒返回 `-1`** | `85.-12` / `85.-4` |
| **`2.0` / `1.0`** | `libckeygenerator.so` → `GenCKey` | **240 字符、无前缀** | `replica/server/ckey_native.py`（Unicorn 直跑 arm64 库） | **`85.-3` / `em=0` / `s=o`** ✅ |

出处（本轮读到的）：

* 两个 `CKeyFacade` 是两个不同的门面 —— `replica/server/ckey_qimei.py:6-10` 的注释已写清：
  `vinfo.ckey.CKeyFacade`（`libqimei.so` 注册）才是 vinfo 的 cKey 来源；
  `com.tencent.qqlive.ck.CKeyFacade`（`libckeygenerator.so`）是**埋点上报用**，属干扰项。
* 手机库入口（arm64）：`ckey_native.py:1184 PHONE_GEN_CKEY_ADDR = 0x1472C`、
  `:1185 PHONE_GET_VERSION_ADDR = 0x14C88`、`:1558` 版本串自报 `ckey.5104.5.1.002`。
* libqimei 入口（arm64）：`ckey_qimei.py:75 JNI_ONLOAD_ADDR=0x4E328`、`:76 CKEY_MODULE_INIT_ADDR=0x1033BC`、
  `:77 GEN_CKEY_ADDR=0x1035D4`。
* 4.2 腿的卡点：`ckey_qimei.py:173 GEN_CORE_ADDR=0x11BA54`、`:185 MAKE_MINUS1_ADDR=0x124710`、
  `:197-198` 关卡要求"hex 解码后长度 = 4+8k 且 ≥20"，而 QIMEI36（36 hex→18B）形状不对。

#### 4.2.3 native 返回布局：`4字节hex长度 + 4字节hex长度 + cipher + ckey`

**本轮逐行读到的静态证据**（`temp/reverse/smali/smali_all/classes15/…/vinfo/ckey/CKeyFacade.smali`，方法
`getCKeyWithData`，`:1672`）：

```text
:1676  invoke-static getCKey(...)[B            ← 调 native，拿到原始字节
:1694  array-length p2, p0                     ← 总长
:1697  const/4 p3, 0x4                         ← 长度域 = 4 字节
:1719  arraycopy(p0, 0, p4, 0, 4)              ← buf[0..3]
:1737  arraycopy(p0, 4, p6, 0, 4)              ← buf[4..7]
:1747  const/16 p3, 0x10                       ← radix 16
:1751  Integer.parseInt(p2, 16)                ← cipherLen
:1759  Integer.parseInt(p4, 16)                ← ckeyLen
:1767  new-array p4, cipherLen
:1771  const/16 p6, 0x8
:1775  arraycopy(p0, 8, p4, 0, cipherLen)      ← cipher 从第 9 字节开始
```

复刻端两个对应实现：

| 文件 | 函数 | 用途 |
|---|---|---|
| `replica/server/ckey_native.py:1158` | `split_ckey_buffer()` | 按上面规则切分（**注释明确：TV 版 armeabi 库直接返回明文，不带头**，`ckey_native.py:1166-1167`） |
| `replica/server/ckey_qimei.py:2711` | `parse_envelope()` | 同一规则，用于 libqimei 的返回 |

`cipher` 的语义（`ckey_qimei.py:2704` 注释 + `docs/19` §4）：
`cipher = base64url(p10)`，`p10 = null` 时长度为 0；**它不是校验数据，而是"附加数据回显"**。
真机上 `getCKeyWithData` 只把 `ckey` 塞进 `getvinfo`，`cipher` 不参与请求（`docs/04` §4.1）。

#### 4.2.4 `ckSignature` / `ckBuildSignStr`

| 项 | 客户端 | 复刻端 | 状态 |
|---|---|---|---|
| `ckBuildSignStr(Map)` | `CKeyFacade.smali:226`（声明）→ `:522`（调用处） | **未实现** | 未确认 |
| `ckSignature(String,long)` | `CKeyFacade.smali:382` → `:530` 调 `native getSignature`（`:2434` 声明） | **未实现** | 未确认 |
| `ckTaskEncrypt(...)` | `CKeyFacade.smali:730` | **未实现**（埋点用，与 vinfo 无关） | 不需要 |

> 这三项属于 `libckeygenerator.so` 的**另一组** JNI（埋点上报链路），`getvinfo` 不依赖它们，
> 所以复刻端没做。写在这里是为了防止后来者误以为"ckey 只做了一半"。

### 4.3 QIMEI（`libqimei.so` 注册）

#### 4.3.1 客户端侧

| 事实 | 证据 |
|---|---|
| QIMEI SDK 在 **classes31**（9.04.90）| `python temp/reverse/scripts/tools\clsfind.py 'Lcom/tencent/qimei/'` → 全部 `classes31` |
| 注册域名 | `temp/reverse/smali/smali_all/classes31/com/tencent/qimei/z/e.smali` 含 `https://snowflake.qq.com/ola/v2`（`rg -l` 命中） |
| qimei16/qimei36 的键 | `com/tencent/qimei/av/a.smali:63`（`"2"`）、`:84`（`"3"`） |
| 16 位截断 | `com/tencent/qimei/t/a.smali:6 a(String)`、`:20 const/16 0x10`、`:41 substring(II)` |

> **更正 `replica/server/qimei_gen.py:4-5` 的注释**：那里写"QIMEI SDK 在 `classes30.dex`"，
> 那是 **9.04.80** 的位置；9.04.90 在 **classes31**。

#### 4.3.2 复刻侧的注册协议（`replica/server/qimei_reg.py`）

| 环节 | 实现 | 依据 |
|---|---|---|
| 信封生成 | native `uin/U.r(Z=1, sdkInt, cmd=1, body, maxBody=0x12, String[15], "")` | `qimei_reg.py:90-92`；**`Z` 必须为 1**（`:9-10` 注释，`docs/30` §10） |
| 常量 | `APP_KEY="00000VAFHI3U915P"`（`:29`）、`SDK_INT=33`（`:30`）、`CMD_REGISTER=1`（`:31`）、`MAX_BODY=0x12`（`:32`） |
| 传输 | `POST https://snowflake.qq.com/ola/v2`，`Content-Type: application/json`，**body 原样发、无签名头** | `qimei_reg.py:34`、`:230-231` |
| 响应 | `{"code":0,"data":"<base64 80B>"}` | `qimei_reg.py:242-249` |
| 解密 | native `U.a(mode=2, key, iv=key, data)`，key = 全零 16 字节 | `qimei_reg.py:14`、`:33 ZERO_KEY`、`:139` |
| 明文 | protobuf，取值为 36 位 hex | `qimei_reg.py:203-213 parse_qimei()` |
| 隔离 | 信封生成 / 解密各起**子进程**（避免 Unicorn 污染全局 JNI handler） | `qimei_reg.py:17-18`、`:104-123`、`:149-166` |

`36 位 vs 16 位`：

* **36 位**是服务端签发的真值（`parse_qimei()` 只接受长度 36 且全 hex 的字段，`qimei_reg.py:205-209`）；
* **16 位**不是独立签发，而是**同一个值的前 16 位**（`identity.py:177` `supplied_q36[:16]`、
  `qimei_gen.py:101` `q36[:16]`），与客户端 `substring(0,16)` 的行为一致（`t/a.smali:41`）；
* 复刻端**禁止** `guid[:36]` 这类兜底（`docs/38` §2、`identity.py:7-13` 的模块注释）。

### 4.4 `dsextinfo`

| 项 | 内容 |
|---|---|
| 客户端调用点 | `j.smali:2486` `const/16 p1, 0xb`（=11）→ `:2489` `TPDataTransportMgr->getGlobalAccessibleNativeInfo(I)` → `:2493` 键 `dsextinfo` |
| 桥接类 | `Lcom/tencent/thumbplayer/core/datatransport/api/TPDataTransportMgr;`，dex = **classes17**（`clsfind` 实测） |
| native 实体 | `libDownloadProxy.so`（`docs/28` §1-3，地址链 `0x403784 → 0x4036cc → 0x404ac0 → 0x3bc4f4 → 0x3fd150`） |
| 内容 | **不是设备指纹**，是 P2P/下载策略运行时状态（`docs/28` §6） |
| 复刻端 | `replica/server/dsext.py`：`build_dsextinfo()`（`:95`）按 `GetDownloadStrategyExtinfo` 的拼接顺序产出；`resolve_dsextinfo()`（`:148`）**默认返回 `None`（不注入）** |
| 开关 | `REPLICA_DSEXTINFO` = 空/off → 不注入；`empty` → `""`；`model`/`1`/`on` → 模型串（`dsext.py:138-145`） |
| 为什么默认关 | 实测**对 `s/em/br/fl.fi` 无任何影响**（`temp/reverse/scripts/tools/dsext_baseline.py`，`docs/28` §8） |
| 状态 | 静态还原 + 实测（无影响） |

拼接顺序（`dsext.py:108-117`，逐条对应 `0x3fd1b0…0x3fd52c`）：

```text
sourcetype=<S>&abtest=<A><P2P 子串>&seed_num=<N>&nat_type=<T>&uin=<U>&ip_type=<I>&punch_ability=<P>
P2P 子串 = &p2p=<mode>[&ps=][&punch=][&speed=]      # map 字典序 ps < punch < speed
```

### 4.5 `vkey` / 直链 / `fvkey` / `fn` / `ct` / `td` / `preview`

| 项 | 来源 | 证据 | 复刻端 |
|---|---|---|---|
| `fn` | 上游 `getvinfo` 响应的 `vl.vi[].fn` | `docs/04` §3 | 透传（`catalog.py` / `pipeline.render()`） |
| `fvkey` | 上游 `vl.vi[].fvkey`（**服务端签发**，不是客户端算的） | `docs/36` §3.1；`f.smali:118` 只负责拼 | `security.make_vkey()`（`security.py:265`）——**仅 mock/复刻用** |
| 直链拼接 | `url + "?vkey=" + fvkey + "&br=" + br + "&fmt=" + fmt + "&sdtfrom=" + sdtfrom` | `vinfo/d/f.smali:118`（`?vkey=`）、`:126`（`&br=`）、`:138`（`&fmt=`）、`:146`（`&sdtfrom=`） | `routers/play.py:230`、`pipeline.render()` |
| `ct` | 上游 `vl.vi[].ct` = **21600s（6h）** | `docs/34` §5 实测（4.25h 仍 206、6.02h 已 403） | `config.py:158 STREAM_URL_TTL = 6*3600` |
| `td` | 上游分片/总时长（秒，带小数） | `docs/20` §5 与 mp4 `mvhd` 对齐 | 透传 |
| `preview` | `>0` = 只给前 N 秒；手机端对会员内容 `preview == td`（全长），web 端只给 180s | `docs/20` §6 | 透传 + 判定 |
| `vkey` 鉴权边界 | 无/错 vkey → 403；**同 `fn` 下多个有效 vkey 可互换**；换 `fn`/伪造 → 403；`br/fmt/sdtfrom` **不参与**鉴权 | `docs/34` §2-4 | 无（属上游行为） |

### 4.6 `sign`（QQ 互联）与 `time`

```text
sign = md5hex( pkgName + "_" + md5hex(certDER) + "_" + time )
```

| 环节 | 证据 |
|---|---|
| 算法来源（**9.04.90**） | `temp/reverse/smali/smali_all/classes30/com/tencent/open/utils/n.smali`，方法 `b(Landroid/content/Context;Ljava/lang/String;)Ljava/lang/String;`（`:1314`）：`:1319` 日志 `OpenUi, getSignValidString`、`:1330` `Context.getPackageName()`、`:1347` `PackageInfo.signatures[]`、`:1349` `"MD5"`、`:1441` `-->signEncryped: ` |
| 算法来源（9.04.80 对照） | `temp/reverse/smali/smali29/…/n.smali`：`:1331` 取包名、`:1343` `getPackageInfo(...,0x40)`、`:1362` `signatures[0].toByteArray()`、`:1366` `md5.update(cert)`、`:1373` hex、`:1398` 拼 `pkg_hex_time`、`:1419` `md5.update`、`:1430` 输出 hex（`docs/15` §6） |
| 使用点 | `temp/reverse/smali/smali_all/classes28/com/tencent/connect/auth/AuthAgent.smali:1243`（`const-string "sign"`）塞进 `m_authorize`；出码 URL 本体在 `:1390`（**两版行号相同**） |
| 复刻端 | `qq_code_login.qq_sign()`（`qq_code_login.py:113-115`）、`applogin.qq_sign()`（`applogin.py:602`） |
| 状态 | 算法 `实测`（`docs/21` 扫码打通）；**但本仓库 APK 是 TESTKEY 签名**，用测试证书算出的 sign 对真实 appid 无效（`docs/15` §6 结尾） |

### 4.7 TRPC 帧与 `trans_info`

帧结构（**9.04.90 逐行核对 `temp/reverse/smali/smali_all/classes5/…/impl/internal/l0.smali`**，与 `replica/server/trpc_frame.py` 一致）：

```text
:103  const/16 v1, 0x10                 ← 头部 16 字节
:135  const-string/jumbo v3, "930"      ← magic 字符串
:140  invoke-static Short.parseShort("930", 16)   ← = 0x0930 (2352)
:148  writeShort(magic)                 ← +0
:166  writeInt(totalLen)                ← +4  = payloadLen + 16
:171  writeShort(payloadLen)            ← +8  = RequestProtocol 长度
:176  writeShort(0)                     ← +10
:181  writeInt(0)                       ← +12
```

> **对照 9.04.80**（`temp/reverse/smali/smali5/…/l0.smali`）：`102 / 134 / 139 / 147 / 165 / 170 / 175 / 180`
> —— 即 9.04.90 每个锚点 **+1**。`docs/15` 记的是旧值。

`RequestProtocol` / `ResponseProtocol` 字段号（**9.04.90：`temp/reverse/smali/smali_all/classes33`**；
`docs/15` §1.3 用的是旧样本 `smali18`，两版字段号完全一致）：

```text
$ python tools\proto_dump.py temp/reverse/smali/smali_all\classes33 com/tencent/trpc/proto/standard/common
RequestProtocol : 1 version / 2 call_type / 3 request_id / 4 timeout / 5 caller / 6 callee
                  7 func / 8 message_type / 9 trans_info(map<string,bytes>) / 10 content_type / 11 content_encoding
ResponseProtocol: 1 version / 2 call_type / 3 request_id / 4 ret / 5 func_ret / 6 error_msg
                  7 message_type / 8 trans_info / 9 content_type / 10 content_encoding
```

`trans_info` **是 protobuf map，不是 `k=v;` 拼接**（这是 `docs/15` §2 的核心更正）：

```python
# replica/server/trpc_frame.py:150-154
for k, v in (trans_info or {}).items():
    raw = bytes(v) if isinstance(v, (bytes, bytearray)) else str(v).encode()
    entry = _f_bytes(1, k.encode()) + _f_bytes(2, raw)     # map entry: 1=key(string) 2=value(bytes)
    proto += _f_bytes(9, entry)                            # 请求侧 tag 9
```

已知 key（`trpc_frame.py:72-83`；下表**已升级为 9.04.90 行号**，括号内为 9.04.80 对照）：

| key | 方向 | 9.04.90 证据（`temp/reverse/smali/smali_all/classesN`） | 9.04.80 对照 |
|---|---|---|---|
| `qqlive_head` | 请求（**关键**） | `classes5/…/internal/r0.smali:112` | `temp/reverse/smali/smali5new/…/r0.smali:112`（相同行） |
| `qqlive_rsp_head` | 响应 | `classes5/…/internal/r0.smali:121` | `r0.smali:121`（相同行） |
| `trpc-canary` | 请求 | `classes5/…/internal/r0.smali:3800` | `r0.smali:3702`（**漂移**） |
| `user_area_code` | 响应 | `classes5/…/internal/VBPBTask.smali:9684` | `VBPBTask.smali:10538`（**漂移**） |
| `user_ip` | 响应 | 实测（`docs/15` §3） | — |
| `video_platform` | 请求 | `classes8/q74/b.smali:864`；元信息串写法 `classes8/…/vblogin/h.smali:1464`（`"video_platform="`） | `temp/reverse/smali/smali7/…/loginservice/y3.smali:725` |
| `captcha_ticket` | 请求 | `classes8/…/loginservice/y3.smali:1046`（`"captcha_ticket="`）；另有 `classes8/…/securityverification/b.smali:308`、`:481` | `temp/reverse/smali/smali7/…/y3.smali:668` |
| `app_ver` / `video_appid` / `vdevice_qimei36` / `captcha_code` | 请求 | 同在 `classes8/…/loginservice/y3.smali`（`vdevice_qimei36`、`captcha_code` 等，本轮未逐条记行号） | `temp/reverse/smali/smali7/…/y3.smali:668-780` |
| `platform` | 请求 | `classes8`（`platform` 键散落多处） | `z0.smali:629` |

**为什么必须走 `qqlive_head`**：`docs/22` §① 的实测阶梯证明，`platform` 只能从
`RequestHead pb → RequestProtocol.trans_info["qqlive_head"] → HTTP 头 trpc-trans-info` 这条通道进去；
其它 17 种 HTTP 头 / query 注入方式全部 `unknown platform: 0`（`docs/15` §4）。

### 4.8 protobuf 请求体字段号是怎么来的

统一方法：**读 Square Wire 生成的 `ProtoAdapter` 的 `encodeWithTag/encodedSizeWithTag` 调用，
把"字段名 → tag 常量"配出来**（`tools/proto_dump.py:15 ENC`、`:38-40`）。

| 消息 | 命令 | 本轮结果 |
|---|---|---|
| `LoginRequest / LoginToken / DevInfo / SignInfo / LoginResponse / RefreshTokenRequest / RefreshTokenResponse / LogoutRequest` | `python tools\proto_dump.py temp/reverse/smali/smali_all\classes28 com/tencent/auth_center/auth_center` | 见 §3.1 的表格（**9.04.90 已实测复核**） |
| `RequestProtocol / ResponseProtocol` | `python tools\proto_dump.py temp/reverse/smali/smali_all\classes33 com/tencent/trpc/proto/standard/common` | 见 §4.7（**9.04.90 已实测复核**；旧命令是 `smali18`） |
| `qqlive.protocol.pb.*`（大量业务 PB） | 已预生成大表 `tools/_pb_page.txt`（classes25 整个 `com/tencent/qqlive/protocol/pb`） | 直接查表，不必重跑 |

`replica/server/proto.py:155-290` 的 schema 与 dump 结果**逐字段一致**（除 `code/msg` 是复刻端自加，§3.1 已说明）。

### 4.9 扫码登录的票据链 + `TokenKeyType`

```text
① 出码      openmobile.qq.com/oauth2.0/m_authorize?client_id=101795054&...&sign=&time=&style=qr
             （pstr：URL 在 classes28.dex；appid 101795054 在 classes14/classes33.dex）
② 手机扫码   → 回调 auth://tauth.qq.com/?code=XXXX&state=...      （code 一次性、约 10 分钟）
③ 换令牌    code → AuthCenter/Login（LoginToken{token_key_type=10 QQ_HULIAN 或 11 QQ_CODE}）
④ 落库       vqq_access_token / vqq_refresh_token / vqq_openid / vqq_vuserid / vqq_sdtfrom
```

复刻端：`qq_code_login.start()`（`qq_code_login.py:118`）→ `exchange_auth_center()`
（`qq_code_login.py:167`）/ `exchange_anywhere_door()`（`:205`）→ `complete()`（`:269`）；
`refresh()`（`:342`）对应保活。

#### `TokenKeyType`：**43 个枚举值**（更正 README 的"45 个"）

* `sput-object` 形式的**枚举常量共 43 个**（另有 `$VALUES`、`ADAPTER` 两行，容易被数成 45）；
* 旁证：`temp/reverse/smali/smali_all/classes28/com/tencent/auth_center/auth_center/TokenKeyType.smali:1326-1330`
  `const/16 v2, 0x2b` → `new-array v2, 0x2b`，即 **0x2b = 43**。

本轮**人工核对过**的取值（`<init>(name, ordinal, value)` 的第三参才是 enum 值）：

| 名称 | value | 行号（`const` → `<init>`） |
|---|---|---|
| `QQ_STRONG` | 1 | `:158` → `:161` |
| `QQ_WEAK` | 7 | `:179(0x2)`+`:182(0x7)` → `:185` |
| `QQ_VASKEY` | 8 | `:203(0x3)`+`:206(0x8)` → 同块 |
| `QQ_HULIAN` | 10 | `:253(0x5)`+`:256(0xa)` → `:260` |
| `QQ_CODE` | 11 | `:278(0x6)`+`:281(0xb)` → `:285` |
| `PHONE_VERIFY_CODE` | 34 | `:563(0x11,0x22)` → 同块 |
| `WX_TOKEN` | 100 | `:730(0x17)`+`:734(0x64)` → `:747` |
| `SELF_CHECKING_TOKEN` | 120 | `:1300(0x2a)`+`:1304(0x78)` → `:1317` |

> **警告（未确认项）**：`docs/02` §2.5 那张 43 行表里的"值"列早期是**按 ordinal 误读**的
> （`docs/19` 已就 `QQ_CODE/WX_CODE` 做过一次纠正）。本轮只核对了上表 8 个；
> 其余 35 个的 `value` **未逐条核对**，用前请用同一方法（取 `<init>` 第三参）重算。

### 4.10 保活续期时刻公式与 `RefreshSource`

见 §3.2（公式 + 三个枚举值的行号）。补充两点：

1. **提前量来自服务端时间轴**：`clock_offset` 由服务端下发，客户端只做减法（`docs/03` §2 要点 1）；
2. 续期**只轮换 access_token**，refresh_token 不变、不延期（`docs/03` §3.2；复刻端
   `security.refresh_token()`，`security.py:176-190` 的 SQL 只更新 `access_token/expire_at`）。

---

## 5. 算法实现状态表

四类标记：

* ✅ **纯 Python 完整实现**（无 native 依赖，离线可跑）
* 🟡 **部分实现 / 同构替代**（协议形状一致，算法不同；只在复刻服务内自洽）
* 🔵 **调用 .so / 模拟执行 .so**（Unicorn 指令级模拟或 ctypes；写明走到哪一步、卡在哪）
* ❌ **未实现 / 不可行**（写明缺什么）

### 5.1 ✅ 纯 Python 完整实现

> 本节是"本来就不依赖 native"的那些；**从 .so 迁移过来的 6 项（cKey 手机腿 / cKey 校验 /
> QIMEI 解密 / 信封字段 / `ky` / `pms`）见 §5.3**，那里有算法参数与逐字节验证证据。

| 算法 / 参数 | 复刻端实现 | 验证脚本 / 证据 | 结论 |
|---|---|---|---|
| protobuf wire 编解码（varint/len/64/32 位、repeated、嵌套） | `replica/server/proto.py:73 encode()` / `:98 decode()` | `python -m server.identity`、`replica/selftest.py`（登录 PB 往返） | 完整；字段号与 `proto_dump` 一致 |
| TRPC 帧打包/解包（16B 头 + RequestProtocol/ResponseProtocol + map trans_info） | `trpc_frame.py:131 pack_request()` / `:227 unpack()` | 用真网关响应解包（`docs/15` §3，hex `0930…`） | 完整；`unpack` 能解 `qqlive_rsp_head/user_ip/user_area_code` |
| 登录/续期令牌状态机（签发、续期、吊销、状态判定） | `security.py:64 issue_tokens()`、`:176 refresh_token()`、`:217 token_alive()` | `replica/selftest.py`、`tools/fullchain.py` | 完整（**复刻语义**，不是腾讯算法） |
| 设备身份唯一化（一账号一机、冲突拒绝、老数据回填） | `identity.py:198 ensure()`、`:342 backfill_accounts()` | `cd replica; python test_identity.py`（35 项） | 完整 |
| qimei 本地派生（同 seed 同值） | `qimei_gen.py:33 make_qimei()`、`:58 valid_qimei36()` | `python -m server.qimei_gen`（含 4 组校验样例） | 完整（**仅 `TVK_QIMEI_LOCAL=1` 时使用**） |
| QQ `sign` = `md5(pkg_md5cert_ts)` | `qq_code_login.py:113 qq_sign()`、`applogin.py:602 qq_sign()` | `python tools\verify_sign.py`（该脚本存在，**本轮未运行**） | 完整（算法层面无黑盒） |
| QQ OAuth 出码/换 token/取 openid | `oauth.py:50 authorize_url()`、`:79 exchange_code()` | `docs/21` 实测记录 | 完整（需自备 appid+secret） |
| 账号 PB 响应解析（续期返回的 vuid/vusession/vurefresh） | `accounts.py:424 _read_varint()` / `:435 _pb_parse()` | `tools/refresh_probe*.py` 系列 | 完整 |
| 解析缓存（TTL、命中、清理、统计） | `cache.py:62 _expire_ttl()`、`:106 put()`、`:170 purge()` | `replica/test_new_features.py` | 完整 |
| TV XML 渲染（`root/vl/vi/ul/ui/url`） | `tvxml.py`；`pipeline.render()` | `replica/test_new_features.py`（8 项 TV 用例） | 完整 |
| 四端格式归一化（android/ios/tv/web/raw） | `pipeline.py:54 detect_client()`、`:155 render()` | `tools/staged_test.py`、`tools/fullchain.py` | 完整 |
| 设备授权 / 配对码 / 配额 | `authorization.py:54 create_match()`、`:73 bind_match()`、`:92 poll_match()` | `replica/test_quota_pairing.py` | 完整 |
| 直链拼接 `url?vkey=&br=&fmt=&sdtfrom=` | `routers/play.py:230`、`pipeline.render()` | `tools/verify_playable.py`（4 项） | 完整（规则与 `f.smali:118-146` 一致） |
| TV 扫码出码 URL 逐参拼装 | `tvqr.py:366 build_scan_url()`、`:460 build_qrencode_url()` | `docs/10` §8.1 实测（返回 256×256 PNG） | 完整 |

### 5.2 🟡 部分实现 / 同构替代

| 算法 / 参数 | 复刻端实现 | 与真实算法的差别 | 验证结论 |
|---|---|---|---|
| `cKey`（复刻端自造版） | `security.py:227 make_ckey()` = `base64url({"v":CKEY_VERSION,"g":guid,"u":uin,"p":platform,"t":ts,"n":nonce,"s":HMAC_SHA256(salt,…)[:16]})` | 真机是"内置密钥的分组加密 + 自定义 base64url + lrand48 nonce"（`docs/11` §0）；这里用 **HMAC + JSON 明文载荷** | 只在复刻服务内有效（`/getvinfo` 自校验）。**绝不能拿去请求腾讯**（→ `85.-12`） |
| `vkey`（mock 链路） | `security.py:265 make_vkey()` = `base64url("<expire>|<hmac24>")` | 上游 vkey 由服务端按 `fn` 签发（`docs/36` §3.1），客户端算不出来也不需要算 | 只在 mock provider 下自洽；live 模式用上游 `fvkey` 透传 |
| 接口防篡改 `sign` | `security.py:281 sign_params()` | 腾讯业务接口**没有**这层统一签名（`docs/18` 结论：getvinfo 唯一的签名就是 cKey） | 复刻端自用 |
| `dsextinfo` | `dsext.py:95 build_dsextinfo()` | 结构对（拼接顺序 = `0x3fd1b0…0x3fd52c`），**取值是静态默认值**，真机取的是实时 P2P 会话状态 | 默认不注入；实测对结果无影响（`docs/28` §8） |
| `cipher`（native 返回体第二段） | `ckey_native.py:1158 split_ckey_buffer()`、`ckey_qimei.py:2711 parse_envelope()` | 只解析、不生成（真机 cipher = `base64url(p10)`） | 解析正确；`getvinfo` 不用它，无影响 |
| 清晰度上限判定 | `gateway.py:443 _picked_tier()`、`:457 _served_defn()`（依据上游 `fl.fi` 的 `sb=1`） | 复刻端不"猜"上限，完全依赖上游档位表 | 正确（`docs/39`） |
| `guid` 生成 | `identity.py:51 new_guid()` = `md5(随机16B)` | 真机是 `UUID.randomUUID()` 去减号（同样 32 hex，分布不同但不可区分） | 可用 |
| `TokenKeyType` 常量表 | `proto.py` 只当 int32 传；未内置 43 值枚举 | 复刻端不校验枚举含义 | 可接受 |

### 5.3 ✅ 原生算法 → **纯 Python 完整实现**（本轮改造）

> **这一节是本轮最大的变化。** 此前 `libckeygenerator.so` / `libqimei.so` 的算法是"用 Unicorn
> 指令级模拟"，现在核心算法已经在 **纯 Python** 里重实现，并逐字节对齐 native。

#### 5.3.1 改造前后对照

| 算法 / 参数 | 改造前 | 改造后（纯 Python） | 验证 | 状态 |
|---|---|---|---|---|
| **cKey（手机腿，`libckeygenerator.so:GenCKey`）** | Unicorn 模拟 arm64 | `server/ckey_pure.py` | 51 条 native 基准向量 + 现场随机对拍 40/40 + 洁净度断言；合计 **572/572** | ✅ **等价** |
| cKey 校验（复刻服务端侧） | 只有 HMAC-JSON 假值 | `ckey_pure.verify_ckey()`：9 道关卡（base64→记录切分→混淆块自反→反推流→明文定位→填充→record hash→明文结构→时间窗） | 篡改 1 字符 / 截断 / 过期 → 全拒；native 产物 20/20 可解回原参数 | ✅ **等价** |
| **QIMEI 响应解密（`libqimei.so:U.a` mode=2）** | Unicorn 模拟 arm64 | `qimei_pure.aes_cbc_decrypt()` | 真实样本 + 合成密文 **55/55** 逐字节一致 | ✅ **等价** |
| QIMEI 信封文本/字段（`cpt/ext/nn/tm`） | 由 native `U.r` 现场生成 | `envelope_fields()` / `assemble_envelope()` | **52/52** byte-exact（含 `\/` 转义、键序） | ✅ **等价** |
| **QIMEI `ky`（RSA-2048 / PKCS#1 v1.5）** | native 内 RSA | `qimei_pure.rsa_encrypt_ky()` | 模数从运行时上下文 dump 后用 `pow(m,e,n)==c` 反证（2048 位等式） | ✅ **等价（数学自校验）** |
| **QIMEI `pms`（双层 AES-128-CBC）** | native 内 AES | `qimei_pure.build_pms()` | 复算与 native **逐字节相同**；单独替换成纯 Python 后服务端回 `{"code":0}` | ✅ **等价** |
| **QIMEI `sn`（34B，MD5 + 白化）** | native 内 MD5 | `qimei_pure.build_sn()` / `pack_sn()` | 结构 + **MD5 输入消息（24 字节）已还原**；纯 Python `sn` 被服务端接受（`code:0`，4/4 native 样本） | ✅ **等价（`V`/`K16` 派生见 §5.4）** |
| TV 腿 cKey（arm32 `libckeygenerator.so`） | Unicorn 模拟 arm32（**当前环境恒崩**） | 未实现（显式 `NotImplementedError`） | 密码层已还原，记录层/外层拼装未打通 | ❌ **未完成** |
| **QIMEI 注册（端到端）** | native 子进程 + Unicorn | `qimei_reg.build_envelope()` 默认走 `qimei_pure`（信封 + `ky/pms/sn` + 解密全部纯 Python） | 实测向 `snowflake.qq.com/ola/v2` 注册成功，拿到真实 36 位 qimei36 | ✅ **等价（端到端）** |
| **cKey 4.2 腿（`libqimei.so:genCKey`）** | Unicorn 模拟（曾恒 `-1`） | `server/ckey_qimei_pure.py` + `ckey_payload.py` + `vskey.py`（纯 Python；密钥链见 §5.3.5） | 生成后**服务端 `s=o em=0`**（4.2 是 APK 默认，两个平台号都通过）；`verify_ckey` 可反解校验 | ✅ **等价（端到端）** |

**验收入口（三条命令，全部离线）**：

```powershell
python tools\verify_pure_algorithms.py     # 一键跑下面全部（含洁净度断言）
python tools\verify_ckey_pure.py --purity  # cKey：基准向量 + 洁净度
python tools\qimei_pure_verify.py          # QIMEI：解密/信封 vs native
```

洁净度断言的做法：用 `sys.meta_path` 屏蔽 `unicorn / capstone / elftools`，并劫持 `open()`
禁止打开任何 `.so`，然后调用纯 Python 实现 —— 仍能产出正确结果，才算"真的没靠 .so"。

更强的一条：**整机洁净启动**——在同样的封锁下把 `server.main:app`（135 条路由）导起来，
并现场生成 + 校验一个 cKey，全部成功（`APP PURITY OK routes=135 ckey=198B backend=python`）。
这说明"默认路径不碰 .so"不是局部现象，而是整个服务的默认行为。

#### 5.3.2 cKey 算法（`libckeygenerator.so` 手机 arm64 腿）——完整参数

| 项 | 值 | 出处 |
|---|---|---|
| 分组密码 | **TEA**（Tiny Encryption Algorithm），**16 轮** | `GenCKey` 核心循环 |
| `delta` | `0x9E3779B9`，`sum` 从 `delta` 起每轮累加 | 同上 |
| 字序 | **大端** 32 位字 | 同上 |
| 密钥（手机） | `89bc47092cdd9671454bc11e4dc15360`（`.rodata:0x44271`） | 静态读出 |
| 密钥（TV arm32） | `.rodata:0x1EA84` 处 16 字节 | 静态读出 |
| 输出编码 | **自定义 base64**：字母表 `A-Za-z0-9` + `-`(=62) + `_`(=63)（与 base64url 的 `_`/`-` 顺序相反），**无填充** | `.rodata:0x442ba` |
| 校验标签 | `hash131`：`h = h*131 + b`，末尾 `& 0x7FFFFFFF` | 核心循环 |
| record hash | 种子 `(明文长-2)>>8`，遍历 `明文[1:]` | 同上 |
| 记录长度公式 | `8*ceil((明文+pad+3)/8)`，整条记录 = `8 + 密文 + 4` | 实测 176/187/198/208/230 五种长度 |
| 闸门 | `ts <= 0` → 直接返回空串（不生成） | 实测 + 反汇编 |
| `encryptVer` 影响 | **不影响输出**：`1.0/2.0/4.2/5.1` 产出的字符串完全相同 | 51 条向量实测 |

> 所以"240 字符 / 1130 字符 / `--01` 前缀"这些旧说法要分开看：`libckeygenerator` 的产物长度
> **随入参变化**（实测 176~230），`--01` 前缀属于 `libqimei` 的 4.x 腿。

#### 5.3.3 QIMEI 算法（`libqimei.so`）——已全部还原

| 环节 | 算法 | 关键常量 / 结构 |
|---|---|---|
| 响应解密 | **AES-128-CBC**，`key = IV = 16×0x00`，PKCS#5，标准 base64（`Base64.decode(s,2)`） | 明文是 protobuf，field 里 36 位 hex = `qimei36` |
| 信封 JSON | 手写序列化：键序 `cpt, ext, ky, nn, pms, sn, tm`，`/` 写成 `\/`，无空格 | `cpt=f(cmd)`：cmd∈{1,2}→`"1"`（带 `ky`），其余→`"2"`；`nn`=16×`'0'`；`tm`=unix 毫秒 |
| `ky` | **RSAES-PKCS#1 v1.5**，RSA-2048，`e=65537`，明文 = **32 个 `0x00`** | 模数**不在 `.so` 文件里**（运行时构造），但跨进程稳定；从 `ctx+0x41c` dump 后反证 |
| `pms` | **双层 AES-128-CBC**：`proto(743B)+0x0a×9 → 752B` 经 `AES128CBC(K1,I1)` 得 payload；`"0300000001"+payload` → PKCS#5 → 再 `AES128CBC(key=IV=0)` | `K1=ff802003f67f55be8b535a97b01b459d`、`I1=b8221969c27a8019d533b139ade71bcc` |
| `sn` | 34 字节：`4c438510 ‖ V(2B) ‖ 00000000 ‖ (MD5^K8×2^K16) ‖ 00×8`；MD5 输入 = 24 字节：`6DB57908 3FFB211C 7C8D 9174 94FC4561`（`.so` 内 `0xc1188..0xc1288` 用 `out[i]=(i+1)^0x22^in[i]^0x20` 就地解出的硬编码串 hex）+ `K8` | `K16=11006d6b000000003636531578563412`；`V`/`K16` 由 libc++ string 混淆派生（见 §5.4） |

服务端错误码语义（实测）：`ky` 错 → `{"code":-4}`；`pms` 错 → `-11`；`sn` 错 → `-17`；
且 **`sn` 与 `ky` 绑定**（拿上一次的 `ky` 配这一次的 `sn` 也回 `-17`）。

端到端实测（5 次匿名请求，无登录）：

| 组合 | 服务端回显 | qimei36 |
|---|---|---|
| native `ky+pms+sn` | `{"code":0}` 108B | ✅ |
| **纯 Python `sn`** + native `ky/pms` | `{"code":0}` 108B | ✅ |
| **纯 Python `sn+pms`** + native `ky` | `{"code":0}` 108B | ✅ |
| 全动（新造 `ky`）+ 纯 Python | `{"code":-17}` | ❌（`V`/`K16` 与 `ky` 配套，见 §5.4） |
| `qimei_pure.frozen_parts()` 全纯 Python | `{"code":0}` 108B | ✅ **完全脱离 .so** |

> 复刻服务默认就走最后这条：`python -m server.qimei_reg` 实测返回
> `qimei36=264273e38f11805bacca43e010001591ab1d`（`ok=true`），全程未加载 unicorn / 未打开 `.so`。

#### 5.3.4 开关

| 环境变量 | 取值 | 含义 |
|---|---|---|
| `TVK_CKEY_IMPL`（兼容 `TVK_CKEY_MODE`） | `python`（默认） / `native` / `replica` / `auto` | cKey 走哪条实现；`python` = 纯 Python，`native` = Unicorn 模拟 .so，`replica` = 同构假值 |
| `TVK_QIMEI_IMPL` | `python`（默认） / `native` / `auto` | QIMEI **信封生成 + 响应解密**走哪条实现；默认 `python` = 全纯 Python，失败才回退 native（并记录 backend） |
| `TVK_CKEY_ENCRYPT_VER` | `4.2`（默认） / `2.0` / `1.0` / `5.1` | 向上游 `getvinfo` 用哪条腿。4.2 = APK 默认；2.0 也可用；**5.1 会显式报错** |
| `TVK_CKEY_APP_VER` | `9.04.90.32548`（默认） | 写进 cKey 载荷的 `ckey_version`（= APK versionName），与取流参数 `appVer` 解耦 |
| `TVK_CKEY42_CONTEXT` | JSON | 4.2 生成所需的"环境上下文"（`{"startup_ts":…,"startup_suffix":…}`）；默认用已验证可被接受的那一组 |
| `TVK_VSAPPKEY_10303` / `_10503`、`TVK_VSAPPKEY_FILE` | base64 / 文件 | 覆盖内置 `vsAppkey`（便于换版本或从发行物中剥离）；`TVK_VSKEY_DISABLE=1` 可整体禁用 |

`replica/server/ckey.py` 是唯一门面，`gateway._ckey_for()`、`vinfo_phone._ckey_for()`、
`/admin/api/ckey` 都走它；`/admin/api/ckey` 现在返回**真算法** ckey（不再是 `eyJ...` 的 JSON 假值）。

#### 5.3.5 cKey 4.x 的**解密说明**（`--01` 容器逐层拆开）

手机上 `encryptVer=4.2` 用的是 `libqimei.so:genCKey` 产出的 cKey：外形是
`--01` + **base64url**（`-`=62、`_`=63，无填充），长度随入参变化（实测 959~1023 字符）。

**三层密钥链**（最容易搞错的地方，别拿错钥匙）：

| 层 | 输入 | 算法 / 密钥 | 产物 |
|---|---|---|---|
| ① `vsAppkey` | APK 常量（`"vvAppkey\|vsAppkey"` 的第二段，384 字节） | **RSA-3072 公钥解封**（`bb/c.smali` 内联公钥，`e=65537`） | `Properties` 文本 → `vskey=…` |
| ② `vskey` | 136 hex（68 字节） | 它自己也是一个 `--01` 容器；用**固定 TEA 密钥** `1f51d36b8cc8dc9f0842880c7486bab5` 解 | 一串"长度前缀记录"：`[platform, package, 16B key, …]` |
| ③ `cKey` 主体 | `--01` 之后的 base64url | 用 ② 解出来的**第三条记录（16 字节）**当 TEA 密钥 | 载荷明文 + 4B `hash131` 标签 |

**容器与载荷结构**（`replica/server/ckey_payload.py` 已实现，纯标准库）：

```text
cKey = "--01" + base64url( 随机头 + QQ-TEA(明文, key=②的第三条记录) + BE32(hash131) )

载荷明文 = 有序字段序列（长度前缀 + 字节串）：
    head : magic=0x4215(16917) / format=21 / sdk_id=4567 / platform / int_arg / ts
    then : ckey_version(=APK versionName) / vid / guid / int_mask /
           environment…（8 个 env_* 槽）/ sdk_version / json_str / inner_q36 / …
打包长度：raw_len = align8(len(明文) + 10) + 4
校验：hash131（h = h*131 + b）与容器尾部 4 字节比对
```

> `0x4215` 是**载荷头**常量，不随 encryptVer 变；而 `st18`（另一套库里的 encrypt_ver 槽）
> 服务端**并不检查**（§5.4 实测）。

**一行命令验/解**：

```python
from server import vskey
from server.ckey_payload import decrypt_ckey, parse_payload

blob = decrypt_ckey(ckey_text, vskey.vskey_for("10303"))
for f in parse_payload(blob["plaintext"]):
    print(f["name"], f["value"])
# magic 16917 / format 21 / sdk_id 4567 / platform 10303 / ts … / vid … / guid …
```

`server/ckey.py: verify_ckey()` 就是靠这条链路校验：解不开 → `None`；解开但 `ts` 超窗 →
返回带 `expired=True`；两者都对才算合法。

### 5.4 ❌ 仍然不可行 / 不可得（结论已更新）

| 项 | 为什么不行 | 证据 |
|---|---|---|
| **cKey 5.1 腿** | **需要第三种 cKey 变体**：实测"每个 `encryptVer` 只对应一种 cKey 族"——`2.0↔libckeygenerator`、`4.2↔libqimei` 各自唯一；5.1 用这两种族分别是 `85.-12` / `85.-4`。本 APK 的 `encrypt_ver` 静态默认 `0x42`(=4.2) 且**没有任何 sput 写入点** ⇒ 运行时到不了 5.1；换平台号、换 `st18`、改 `ckey_version/int[]/mode/ss` 全部无效 | `TVKMediaPlayerConfig$PlayerConfig.smali:403`、`vinfo/common/f.smali:284-308`；样本见 `D:\NET\ai\tv-demo\data\samples\` |
| TV 腿 cKey（arm32） | native 引擎在本环境 24/24 报 `UC_ERR_WRITE_UNMAPPED`；密码层（TEA/密钥/字序）已还原，**记录层 + `--01` 之后 108 字节的真实构成未打通** ⇒ 显式 `NotImplementedError`，不返回近似值 | `docs/_drafts/C_ckey_pure.md` §7 |
| QIMEI `V`(2B) / `K16`(16B) 的**派生公式** | 二者与本次 `ky` 配套（同 body/tm、只换 ky 就变），由 `0xc0b90..0xc1084` 的 libc++ `std::string` 拼接+异或混淆产生，尚未化简成公式 ⇒ 换新 `ky` 时必须注入 `(V,K16)`；**用 `qimei_pure.frozen_parts()` 可全纯 Python 完成注册（服务端 `code:0`），代价是 `ky/tm/pms` 冻结** | `docs/_drafts/G_qimei_sn.md` §7 |
| 微信扫码 / `WX_TOKEN` | 需 appsecret；`qrconnect` 5 个 appid 全 `-11 signature mismatch` | `docs/22` ② |
| ilink 扫码 | `libilink2.so` 在两个 APK 里都不存在 | `docs/22` ④ |
| `qq_wtlogin` / TV `tvskey` | 需真实 `skey` / JNI `libtv-ticket-tool.so` | `docs/17`、`docs/10` §11 |
| iOS 侧参数/算法 | 无 iOS 样本 | — |

### 5.5 状态汇总（本轮更新）

| 类别 | 条目数 | 代表 |
|---|---|---|
| ✅ 纯 Python 完整（含本轮从 .so 迁来的 8 项） | **22** | protobuf、TRPC 帧、令牌、身份、缓存、TV XML、**cKey 手机腿、cKey 4.2 腿、cKey 校验、QIMEI 解密、信封字段、`ky`、`pms`、`sn`** |
| 🟡 同构替代 / 部分 | 6 | 自造 vkey、`sign_params`、`dsextinfo` 取值、**QIMEI `V`/`K16` 派生（可冻结绕过）** |
| 🔵 仍需 .so（仅作对照，默认不启用） | 1 | TV 腿 cKey（arm32，引擎本身崩；后端不需要） |
| ❌ 不可行 / 不可得 | 6 | 微信 appsecret、ilink、skey、tvskey、iOS、cKey 4.x 的 vskey、TV 记录层 |

> **一句话**：真正"能用纯 Python 算出来"的原生算法（cKey 手机腿 + QIMEI 解密/信封/`ky`/`pms`）
> 已经全部纯 Python 化并与 native 逐字节对齐；剩下的三项**都不是"代码没写"，而是缺输入**
> （服务端 `vskey`、TV 记录层格式、`sn` 的 MD5 消息）。

## 6. 未能复刻清单与原因

| # | 被排除的路径 | 实测现象 | 出处 |
|---|---|---|---|
| 1 | TV `get_channel_index`（`/i-tvbin/qtv_video/get_channel_index?tv_cgi_ver=2.0&`） | 常量只有赋值、**没有业务调用点**；`channel_id=100113&page=0` → HTTP 200 但 body 是 jce 二进制、**无 vid** | `docs/13` §6.1；本轮复核：常量在 `temp/reverse/smali/smalitv1/nb/a.smali:831`、赋值在 `:839`。**更正 `docs/13` 的"零个读取点"**：`temp/reverse/smali/smalitv4/com/tencent/qqlivetv/model/open/OpenJumpAction.smali:3737` 有唯一一处 `sget-object Lnb/a;->u`，但它只是拼 `…&pid=<channelCode>&sub_pid=<…>` 的**跳转 URL**，不是列表接口（`:3737-3764`） |
| 2 | `PageService/getPage` | `POST .../trpc.vector_layout.page_view.PageService/getPage` → `{"ret":0,"msg":""}`（**空**） | `docs/13` §6.3（`:332`）；路径常量 `pstr` 命中 `classes2.dex` / `classes3.dex` |
| 3 | `PageServer/GetPageData`、`ChannelRouter/getChannelPage` | `{"ret":400,"msg":"server err"}` / `{"ret":10401,"msg":"unknow error."}` | `docs/13` §6.3（`:330-331`） |
| 4 | `s.video.qq.com/get_playsource`、`list.video.qq.com/fcgi-bin/list_common_cgi` | **直接 RST**（`WinError 10054`） | `docs/13` §6.4（`:338-339`） |
| 5 | `pbaccess` 上的 `anywhere_door.Account` TRPC 网关 | 8 个候选 host 全排除：`acc.rec.qq.com` → 10406「interface config not exist」；`page-acc`/`live-acc` → 10401；`a/i.video.qq.com` → 404；`acc/iacc/film` → 400；`pbaccess` → 200 但 0 字节 | `docs/15` §3.1、§4 |
| 6 | `platform` 的注入通道（除 `qqlive_head` 外） | 17 种 HTTP 头 + query 全失败，始终 `unknown platform: 0` | `docs/15` §4、`docs/22` ① |
| 7 | `spwm` / `spip` / `spsrt` / `spadseg` 当请求签名 | 它们**不是请求参数**：`spip/spsrt` 是响应字段，`spwm/spadseg` 是水印/贴片开关 | `docs/18` §2.2 |
| 8 | 网页端频道页抓 vid | `v.qq.com/channel/*` 均 200，但 HTML 内 `"vid":"…"` 正则 **0 命中**（JS 异步注入） | `docs/13` §6.2 |
| 9 | `libqimei` 4.2 腿 | 见 §5.3（`-1` 关卡） | `docs/19`、`docs/22` ③ |
| 10 | 微信扫码 | 见 §5.4 | `docs/22` ② |
| 11 | ilink 扫码 | 见 §5.4 | `docs/22` ④ |
| 12 | 直播 `getliveinfo` / 弹幕 `dm.video.qq.com` / 超分 `playproxy` / 内核配置 `appcfg` | 已定位但**未复刻**（与四类目标无关） | `docs/06` §3 第 7-11 行 |
| 13 | 上报/统计类（`otheve.beacon`、`galileotelemetry`、`h.trace.qq.com`…） | 只记录不复刻 | `docs/06` §6 |
| 14 | 国际版 `ivapi.video.qq.com/auth/get_auth_code`、`/user/refresh_token` | 已定位未复刻（无国际版账号） | `docs/06` §1 #10、§2 #8 |

---

## 7. 如何验证

### 7.1 验收脚本一览

| 脚本 | 覆盖点 | 声明项数 | 静态断言点数（本轮 `rg -c` 统计） | 备注 |
|---|---|---|---|---|
| `tools/acceptance.py` | 串行跑下面 6 个套件并汇总 | 6 个套件 | — | `acceptance.py:13-20 SUITES`；用临时文件重定向（沙箱禁管道） |
| `tools/final_audit.py` | A 算法（encryptVer/ckey 长度/字符集/vid 与 guid 参与/确定性）+ B 参数差分 + C 端到端取流 | **16** | 15 × `ck()` | **打真实上游**（`docstring`：不依赖网关） |
| `tools/verify_playable.py` | 直链可播性：Range 206 / `ftypmp42` / 时长自洽 | **4** | `CASES` 列表 | 需要能出流 |
| `tools/mp4_duration.py` | 下载 mp4 头解析 `moov/mvhd` 真实时长，与 `td` 比对 | 3 个样本 | — | `docs/20` §6 有输出样例 |
| `tools/staged_test.py` | 网关分阶段（鉴权→选号→ckey→上游→归一化） | **19** | 17 × `ck()` | mock provider 即可 |
| `tools/fullchain.py` | 全链路（登录→解析→取流→续期→缓存） | **22** | 20 × `ck()` | 需要账号池有号 |
| `tools/smoke_routes.py` | 全路由冒烟 | **83** | 动态遍历路由 | README 记 83；`smoke_routes.py:86` 打印 `通过/失败/跳过` |
| `replica/selftest.py` | 原四类接口 + 网关回归 | **72** | 64 × `check()` | 部分在循环内 → 运行项多于静态点数 |
| `replica/test_new_features.py` | 缓存 / 服务用户 / 设备授权 / TV XML | **44** | 46 × `check()` | 声明 44 |
| `replica/test_identity.py` | 设备身份统一 | **35** | 39 × `check()` | **离线**：`TVK_QIMEI_LOCAL=1` |
| `replica/test_device_defn.py` | 设备默认清晰度 / 上限 | **33** | 36 × `check()` | — |
| `replica/test_quota_pairing.py` | 配额 + 配对码 | 未在 README 记 | — | 备用 |

**本轮新增的"纯 Python 算法"专项验收**（都不需要 .so，除 `--oracle` 外也不需要 unicorn）：

| 脚本 | 覆盖点 | 结果 |
|---|---|---|
| `tools/verify_pure_algorithms.py` | 一键跑下面三条 + 整机洁净启动（135 路由） | 全绿 |
| `tools/verify_ckey_pure.py` | cKey 纯 Python vs native 基准向量（51 条）+ 现场对拍 + **洁净度断言** | `基准向量 ok=51 bad=0`、`现场对拍 40/40`、`PURITY OK` |
| `tools/qimei_pure_verify.py` | QIMEI 解密 / AES 往返 / 信封序列化 vs native | 解密 55/55、信封 52/52 |
| `tools/gen_ckey_vectors.py` | 用 native 造 cKey 基准向量（`tools/_ckey_vectors.json`） | 51 条，可离线回归 |

> "声明项数"取自 README §四；"静态断言点数"是本轮用
> `rg -c '\bck\(|\bcheck\(' <脚本>` 数出的**调用点**个数。两者不等是因为部分断言在
> 循环里（例如 `final_audit.py` 的差分循环）。**以运行时的打印为准**，本文不替脚本打包票。

### 7.2 跑法

```powershell
cd D:\NET\ai\media-service
$env:PYTHONIOENCODING = "utf-8"

# 一键全跑（6 个套件）
python tools\acceptance.py

# 单个套件
python tools\final_audit.py        # 需 live 上游
python tools\staged_test.py
python tools\fullchain.py
python tools\smoke_routes.py

# 复刻服务自身回归（需先启动服务或由脚本内起 ASGI）
cd replica
python selftest.py
python test_new_features.py
$env:TVK_QIMEI_LOCAL = "1"; python test_identity.py
python test_device_defn.py
```

### 7.3 native 专项验证

```powershell
# cKey 2.0 腿（libckeygenerator.so / arm64）：应输出 240 字符
python -c "import sys;sys.path.insert(0,'replica');from server.ckey_native import make_ckey_phone,ck_version_phone;print(ck_version_phone());print(len(make_ckey_phone('8f2c'*8,'mzc00200x9k2q7f','10303')))"

# cKey 4.x 腿（libqimei.so）：预期失败，用于确认"卡在哪"
python -m server.ckey_qimei --onload      # 打印 RegisterNatives 表
python -m server.ckey_qimei --gate        # 报告 -1 关卡（ckey_qimei.py:2825 gate_report）
python tools\ckey_oracle.py --self-test   # 用 getinfo 当 cKey 判定器（docs/18 §5）

# QIMEI 真实注册（需联网）
python -m server.qimei_reg
```

---

## 8. 证据索引

### 8.1 smali / manifest 证据（本轮逐行读到的）

| # | 文件 : 行号 | 证明什么 |
|---|---|---|
| 1 | `temp/apk/_apk/AndroidManifest.decoded.xml:1` | 手机样本 `package=com.tencent.qqlive versionName=9.04.90.32548 versionCode=32548` |
| 2 | `temp/apk/_tv/AndroidManifest.xml`（`tools/axml.py` 解析首行） | TV 样本 `package=com.ktcp.csvideo versionName=17.9.0.2013` |
| 3 | `temp/reverse/smali/smali_all/classes10/com/tencent/qqlive/ona/launch/task/launch/monitor/ApmServiceInitTask.smali:231` | 手机 dex 自报 `9.04.90.32548` |
| 4 | `temp/reverse/smali/smali_all/classes10/ko4/d.smali:1546` | 同上 |
| 5 | `tools/decompile_all.ps1:11` | `$have = @('classes3','classes5','classes7','classes8','classes18','classes21','classes27','classes29')` —— 这 8 个 dex 曾被跳过；**v2 修订后已补进 `smali_all`（33/33 齐全）**，`smaliN` 仅作 9.04.80 对照 |
| 6 | `temp/reverse/smali/smali_all/classes15/…/vinfo/d/j.smali:2085` | `getvinfo` 参数装配方法 `public a(Z)Ljava/util/Map;` 起点 |
| 7 | `j.smali:2113` | `cKey` |
| 8 | `j.smali:2244` / `:2246` | `otype` / `xml` |
| 9 | `j.smali:2269` | `vid` |
| 10 | `j.smali:2291` + `:2294` | `platform` ← `baseinfo/a.f()` |
| 11 | `j.smali:2300` + `:2303` | `sdtfrom` ← `baseinfo/a.h()` |
| 12 | `j.smali:2410` | `encryptVer` |
| 13 | `j.smali:2462` / `:2481` | `"*"` / `screeninfo` |
| 14 | `j.smali:2486` / `:2489` / `:2493` | `const 0xb` → `TPDataTransportMgr.getGlobalAccessibleNativeInfo(I)` → `dsextinfo` |
| 15 | `j.smali:2497` / `:2500` | `guid` ← `TVKCommParams.getStaGuid()` |
| 16 | `j.smali:2506` / `:2515` / `:2524` / `:2533` | `qimei` / `devicemodel` / `osver` / `manufacturer` |
| 17 | `temp/reverse/smali/smali_all/classes15/…/tools/baseinfo/a.smali:691` / `:695` / `:715` | `f()` → `tools/a/a.c()`，空则 `"0"`（证明 platform 是宿主注入） |
| 18 | `vinfo/common/f.smali:284` / `:294` / `:303` / `:308` | `encryptVer` = 0x41→4.1 / 0x42→4.2 / 其它→5.1 |
| 19 | `vinfo/common/f.smali:161` | 调 `CKeyFacade.getCKeyWithData` |
| 20 | `vinfo/ckey/CKeyFacade.smali:1672` / `:1697` / `:1719` / `:1737` / `:1747` / `:1751` / `:1759` / `:1771` / `:1775` | native 返回体 `4B hex len + 4B hex len + cipher + ckey` 的解析全过程 |
| 21 | `CKeyFacade.smali:1130` | `native genCKey(J I S S S S S S [I I S S S S [B)[B` 声明 |
| 22 | `CKeyFacade.smali:226` / `:382` / `:522` / `:530` | `ckBuildSignStr` / `ckSignature` / 调用点 / `getSignature` |
| 23 | `vinfo/d/f.smali:118` / `:126` / `:138` / `:146` | 直链拼接 `?vkey=` `&br=` `&fmt=` `&sdtfrom=` |
| 24 | `tools/config/g.smali:194` / `:346` / `:235` / `:201` / `:208` / `:383` / `:913` / `:607` | getvinfo / checktime / batchvinfo 的全部端点 + `appcfg` |
| 25 | `temp/reverse/smali/smali_all/classes5/…/impl/internal/l0.smali:103` / `:135` / `:140` / `:148` / `:166` / `:171` / `:176` / `:181` | TRPC 16 字节头逐字段（**9.04.90**；旧样本 `smali5` 为 `102/134/139/147/165/170/175/180`，整体 +1） |
| 26 | `temp/reverse/smali/smali_all/classes8/…/loginservice/LoginPBRequest.smali:37` / `:69` / `:91` / `:100` / `:109` | `RpcLogin` / `GetTicket` / `anywhere_door` 的 Login·Refresh·Logout（**9.04.90**；旧样本 `temp/reverse/smali/smali7/…` 行号相同） |
| 27 | `temp/reverse/smali/smali_all/classes8/…/loginservice/h1.smali:1640` / `:6427` | `scheduleRefresh, type :` / `alarmNotifiy AUTO_REFRESH_TOKEN:`（**9.04.90**；旧样本 `temp/reverse/smali/smali7/…` 为 `:2210` / `:7308`） |
| 28 | `temp/reverse/smali/smali_all/classes8/…/loginservice/LoginRequestModel.smali:20355` / `:20360` / `:21755` / `:21760` / `:22354` / `:22359` | `AuthCenter` 服务名 + `RefreshToken` / `Logout` / **`Login`** 路径（**9.04.90**；`temp/reverse/dex/_off/classes8` 与之字节相同） |
| 29 | `temp/reverse/smali/smali_all/classes28/…/TokenKeyType.smali:158-161` | `QQ_STRONG = 1` |
| 30 | `…/TokenKeyType.smali:179-185` | `QQ_WEAK = 7`（ordinal 2） |
| 31 | `…/TokenKeyType.smali:253-260` | `QQ_HULIAN = 10`（ordinal 5） |
| 32 | `…/TokenKeyType.smali:278-285` | `QQ_CODE = 11`（ordinal 6） |
| 33 | `…/TokenKeyType.smali:730-747` | `WX_TOKEN = 100`（ordinal 23） |
| 34 | `…/TokenKeyType.smali:1300-1317` | `SELF_CHECKING_TOKEN = 120`（ordinal 42） |
| 35 | `…/TokenKeyType.smali:1326-1330` | `new-array 0x2b` → **43 个枚举值** |
| 36 | `temp/reverse/smali/smali_all/classes28/…/RefreshSource.smali:57-60` / `:78-81` / `:99-102` | `NORMAL=0 / QUICK_LOGIN=1 / CHECK_TOKEN_STATE=2` |
| 37 | `temp/reverse/smali/smali_all/classes31/com/tencent/qimei/av/a.smali:63` / `:84` | qimei16 ← 键 `"2"`、qimei36 ← 键 `"3"` |
| 38 | `temp/reverse/smali/smali_all/classes31/com/tencent/qimei/t/a.smali:6` / `:20` / `:41` | `a(String)`：`const/16 0x10` + `substring(0,16)` → qimei16 恒 16 位 |
| 39 | `temp/reverse/smali/smali_all/classes31/com/tencent/qimei/z/e.smali`（rg 命中） | `https://snowflake.qq.com/ola/v2` |
| 40 | `temp/reverse/smali/smalitv1/nb/a.smali:831` / `:839` | TV `get_channel_index` 常量 + 唯一赋值点 |
| 41 | `temp/reverse/smali/smalitv4/com/tencent/qqlivetv/model/open/OpenJumpAction.smali:3737` | **`Lnb/a;->u` 的唯一读取点**（拼跳转 URL，`pid/sub_pid`）→ 更正 `docs/13` |

**v2 新增（9.04.90 文件级，本轮逐个打开确认）**

| # | 文件 : 行号 | 证明什么 |
|---|---|---|
| 42 | `temp/reverse/smali/smali_all/classes8/com/tencent/qqlive/modules/vb/loginservice/x3.smali:1569` | 短信下发 URL `…name=spp_hlw_phone_login&cmd=25460…`（所在方法 `y(...)` `:1557`） |
| 43 | `temp/reverse/smali/smali_all/classes8/com/tencent/qqlive/modules/vblogin/common/g.smali:1433` | 同一短信 URL 的第二处引用 |
| 44 | `temp/reverse/smali/smali_all/classes23/com/ktcp/projection/login/request/LoginAuthRefreshRequest.smali:109` | `CheckAndGetToken?source_sence=cast&guid=`（投屏保活，**dex 归属变了**） |
| 45 | `temp/reverse/smali/smali_all/classes30/ig0/a.smali:939` | `CheckAndGetToken?source_sence=cast`（path-only 版本） |
| 46 | `temp/reverse/smali/smali_all/classes28/com/tencent/ilink/AuthManager.smali:72` / `:77` | `"ilink2"` + `ZidlLibraryLoader->loadLibrary(...)` → 缺 `libilink2.so` |
| 47 | `temp/reverse/smali/smali_all/classes28/com/tencent/connect/auth/AuthAgent.smali:1243` / `:1390` | `"sign"` 参数 + `m_authorize` URL |
| 48 | `temp/reverse/smali/smali_all/classes30/com/tencent/open/utils/n.smali:1314` / `:1330` / `:1347` / `:1349` / `:1441` | QQ `sign` 的生成（方法 `b(Context,String)String`） |
| 49 | `temp/reverse/smali/smali_all/classes13/com/tencent/qqlive/qadconfig/adinfo/QAdServerInfoConfig.smali:29` | `getvmind` 字面量只出现在广告配置里（**播放器侧未确认**） |
| 50 | `temp/reverse/smali/smali_all/classes19/com/tencent/video/search/business/model/ChapterEpisodeModelKt.smali:524` | `load_playsource_list_info?origin=1` 整条 URL |
| 51 | `temp/reverse/smali/smali_all/classes7/rb3/b.smali:205` / `:210` | `CoverInfoQueryApp/AppQuery`（仅 9.04.90 有，§2.3 的版本差异样例） |
| 52 | `temp/reverse/smali/smali_all/classes5/…/internal/r0.smali:112` / `:121` / `:3800` | `qqlive_head` / `qqlive_rsp_head` / `trpc-canary`（trans_info key） |
| 53 | `temp/reverse/smali/smali_all/classes5/…/internal/VBPBTask.smali:9684` | `user_area_code`（响应侧 trans_info） |
| 54 | `temp/reverse/smali/smali_all/classes8/…/loginservice/y3.smali:1046` | `captcha_ticket=`（登录 trans_info 元信息串） |
| 55 | `temp/reverse/smali/smali_all/classes8/q74/b.smali:864` | `video_platform`（trans_info key） |
| 56 | `temp/reverse/smali/smali_all/classes12/com/caverock/androidsvg/SVGParser$SVGAttr.smali:48` / `:316` | **反例**：`clip_rule` 是 SVG 属性，与剪贴板识别无关（更正 §3.4 #2） |
| 57 | `temp/reverse/smali/smali_all/classes13/y95/e.smali:146`、`classes13/nc5/b.smali:3332` | **反例**：`clipboard_str` 是广告 PB `AdOpenAppAction` 的字段 |

### 8.2 dex 级证据（`temp/reverse/scripts/tools/pstr.py` / `temp/reverse/scripts/tools/clsfind.py` 输出）

> v2 修订后大部分已升级为文件级（见 §8.1 的 42–57 行）；本表保留**dex 归属**信息，
> 因为"哪个 dex"本身就是 9.04.90 与 9.04.80 的差异点。

| 字符串 / 类 | 9.04.90 命中 dex | 9.04.80 命中 dex（旧样本） |
|---|---|---|
| `/trpc.video_ucenter.auth_center.AuthCenter/{Login,Logout,RefreshToken}` | `classes8` | `classes7` |
| `spp_hlw_phone_login`（短信下发） | `classes8` | `classes10`（`docs/02`） |
| `…Authrefresh/CheckAndGetToken` | `classes23`、`classes30` | `classes7`/`classes10`（`docs/03`） |
| `Lcom/tencent/qqlive/modules/vb/loginservice/h1;` | `classes8` | `classes7` |
| `com/tencent/ilink/**` | `classes28`（176 个文件） | `classes27`（209 处引用） |
| `trpc/proto/standard/common/vbpb/RequestProtocol` | `classes33` | `classes18` |
| `https://pbaccess.video.qq.com/…/load_playsource_list_info?origin=1` | `classes19` | `classes19` |
| `/com.tencent.qqlive.protocol.pb.PageService/getPage` | `classes2`、`classes3` | 同 |
| `https://openmobile.qq.com/oauth2.0/m_authorize?` | `classes28` | `classes28` |
| `101795054`（QQ 互联 appid） | `classes14`、`classes33` | 同 |
| `https://snowflake.qq.com/ola/v2` | `classes31` | `classes31`（`qimei_gen.py` 注释写的 "classes30" 有误，见 §4.3） |
| `Lcom/tencent/qimei/**` | `classes31` | `classes30`/`classes31`（未逐版核对） |
| `Lcom/tencent/thumbplayer/core/datatransport/api/TPDataTransportMgr;` | `classes17` | 同 |
| `getvmind`（播放器侧） | **`classes15` 0 命中**；仅 `classes13` 广告配置有 | `classes15`（`docs/04`） |
| `get_channel_index` | 手机 33 dex **0 命中**（只在 TV 包） | 同 |

### 8.3 复刻端代码索引

| 文件 : 行号 | 作用 |
|---|---|
| `replica/server/proto.py:73` / `:98` | PB 编解码 |
| `replica/server/proto.py:155-290` | 全部 schema（字段号 = `proto_dump` 结果） |
| `replica/server/trpc_frame.py:59` / `:131` / `:150-154` / `:227` | magic / 打包 / trans_info map / 解包 |
| `replica/server/security.py:64` / `:176` / `:227` / `:265` / `:281` | 令牌签发 / 续期 / 自造 ckey / 自造 vkey / 参数签名 |
| `replica/server/identity.py:51` / `:61` / `:198` / `:279` / `:342` | guid / devid / ensure / for_account / backfill |
| `replica/server/qimei_gen.py:33` / `:58` / `:71` | 本地 qimei / 校验 / acquire |
| `replica/server/qimei_reg.py:47` / `:104` / `:129` / `:203` / `:219` | 信封 / 子进程 / 解密 / pb 解析 / register |
| `replica/server/dsext.py:95` / `:138` / `:148` | 模型串 / 开关 / 注入入口 |
| `replica/server/ckey_native.py:1184` / `:1158` / `:1609` | 手机库入口 / 切分 / `make_ckey_phone` |
| `replica/server/ckey_qimei.py:75-77` / `:173-198` / `:2711` / `:2728` | libqimei 入口 / `-1` 关卡 / 切分 / `gen_ckey_raw` |
| `replica/server/gateway.py:258` / `:287` / `:333` / `:443` | ckey 选择 / 上游参数 / live 取流 / 实际档位 |
| `replica/server/oauth.py:50` / `:79` | 出码 / 换 token |
| `replica/server/qq_code_login.py:113` / `:118` / `:167` / `:205` / `:269` | sign / 出码 / 两个换令牌入口 / 完整链路 |
| `replica/server/applogin.py:309` / `:323` / `:328` | RequestHead pb / `trpc-trans-info` 头 / Account/Login |
| `replica/server/tvqr.py:344` / `:366` / `:460` / `:817` | GenerateWSID / scan URL / qrencode / poll |
| `replica/server/accounts.py:435` / `:470` / `:544` / `:628` | PB 解析 / 续期 / 令牌保障 / 选号 |
| `replica/server/cache.py:62` / `:71` / `:106` / `:170` | TTL / 命中 / 写入 / 清理 |
| `replica/server/pipeline.py:54` / `:111` / `:155` | 客户端识别 / 身份选择 / 渲染 |
| `replica/server/config.py:74-86` / `:158` | 版本与常量 / `STREAM_URL_TTL` |

---

## 9. 仍标 `未确认` 的项（诚实清单）

| # | 项 | 缺什么 | 影响 |
|---|---|---|---|
| 1 | `DevInfo.devid` 的客户端生成规则 | 只确认它是 protobuf 字段 4，**没找到赋值点** | 复刻端用 `dev_+guid[:12]` 自造；上游不校验（实测） |
| 2 | `TokenKeyType` 其余 35 个枚举值 | 需按 `<init>` 第三参重算（本轮只核了 8 个） | 用错会 1107xxx |
| 3 | 剪贴板识别的真实实现类（9.04.90） | `clip_rule` / `clipboard_str` 两个字符串在 9.04.90 都属于别的子系统（SVG / 广告 PB，见 §8.1 #56/#57），真正的 clipboard 识别类未定位 | §3.4 #2 只能标 `未确认`；复刻端的 `extract()` 是自己写的正则 |
| 4 | 播放器侧 `getvmind` 端点的 9.04.90 出处 | `classes15` 内 0 命中，只在 `classes13` 广告配置里出现 | 网关 `/getvmind` 是 mock；不影响取流 |
| 5 | `get_channel_index` 的完整参数集 | 只有 1 个读取点（`OpenJumpAction`，拼 `pid/sub_pid`），没有列表调用方 | TV 片库改走 `load_playsource_list_info`（`docs/13` §7） |
| 6 | `platform=10303` / `sdtfrom=v5000` 的静态出处 | **原理上静态不可得**（宿主注入 `baseinfo/a.f()/h()`），只能实测 | 换端需重新实测 |
| 7 | `sign_info`（`qimei36/h38/original_data/sign`）的算法 | 字段号确认（`proto_dump`），**h38/original_data 的生成未还原** | 复刻端留空；实测不影响取流 |
| 8 | 43 个 `TokenKeyType` 与 `LoginToken` 的语义对应 | 只有部分渠道实测 | 扩展新渠道时要重新试 |
| 9 | 续期时刻公式的 9.04.90 代码级确认 | `h1.smali` 里三处日志已定位（`:1640`/`:1846`/`:6427`），但 `calcRefreshTime/getNextRefreshTime` 被混淆，**未逐行反编译对齐** | 复刻端按 `docs/03` 的公式实现 |
| 10 | 微信 `WXFastLogin` 的类/dex | 本轮未定位到具体文件 | 微信登录整体不可行（`docs/22` ②） |
| 11 | TV `PT`/`CHID` 的真实值 | `docs/10` §11 第 1 条 | 服务端不校验（实测） |

---

## 10. 一句话总结

| 问题 | 答案 |
|---|---|
| 接口从哪儿来的 | 手机版 9.04.90.32548 的**全部 33 个 dex**（`temp/reverse/smali/smali_all/classesN`，v2 已补齐）+ TV 版 `com.ktcp.csvideo` 17.9.0.2013 的 6 个 dex（`smalitv1..6`）；`temp/reverse/smali/smali3/5/7/8/18/21/27/29` 是 9.04.80 旧样本，仅作对照 |
| 参数从哪儿来的 | `vid/defn/...` 是业务值；`platform/sdtfrom/guid/qimei/model/osver/appVer` 是**宿主注入**（`j.smali:2291-2533`，静态读不出值，只能实测）；`cKey` 是 native 现算；`vkey/fn/ct` 是上游下发 |
| 哪些算法真实现了 | PB/TRPC/令牌/身份/缓存/TV XML（纯 Python）；cKey 2.0 腿 + QIMEI 注册（Unicorn 跑 .so） |
| 哪些是"看起来对" | 自造 cKey / 自造 vkey / `sign_params` / dsextinfo 取值 —— 只在复刻服务内自洽 |
| 哪些没做成 | 微信 appsecret、ilink（缺 `libilink2.so`）、QQ skey、libqimei 的 4.2 腿 cKey、iOS、tvskey |

---

> 本文只做溯源与状态记录，不含任何真实凭据；所有域名/路径仅用于协议理解。
> 引用行号若与旧文档冲突，以本文为准，并请在对应旧文档中回填 `（见 A_provenance.md §X）`。


