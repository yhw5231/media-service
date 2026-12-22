# 01 · APK 概览与逆向工程说明

> 样本：`F:\浏览器下载\APK\腾讯视频-手机.apk`
> 包名：`com.tencent.qqlive`　版本：`9.04.80.32490`（versionCode 32490）
> SHA 之外的元信息均来自 `AndroidManifest.xml` 与 DEX 反汇编结果。

---

## 1. 样本基本信息

| 项 | 值 |
|---|---|
| 文件大小 | 173,619,349 字节（≈165.6 MiB） |
| ZIP 条目 | 13,120 |
| DEX 数量 | 33（`classes.dex` ~ `classes33.dex`） |
| 类总数 | ≈ 33.5 万（含 Kotlin/Compose 生成类） |
| 原生库 ABI | 仅 `arm64-v8a`（53 个 `.so`） |
| minSdk / targetSdk / compileSdk | 21 / 33 / 34 |
| 加固 | 未见整体加壳（DEX 可直接反编译），依赖 `librdefense.so`、`libvbhook.so` 做运行时防护 |
| 资源 | `resources.arsc` + `r/` 前缀的 11,420 个资源文件（资源路径混淆） |

关键原生库：

| 库 | 大小 | 作用 |
|---|---|---|
| `libtvkplayer.so` | 22.9 MB | 自研播放器 TVKPlayer（JNI 层） |
| `libhippy.so` | 15.6 MB | Hippy 跨端框架（部分页面为 JS 渲染） |
| `libTPCore-tvideo.so` | 13.0 MB | 腾讯 ThumbPlayer 播放核心 |
| `libDownloadProxy.so` | 7.1 MB | 离线下载代理 |
| `libmonet.so` | 5.9 MB | 商业化/广告投放引擎 |
| `libtquic_static.so` | 3.0 MB | 自研 QUIC 协议栈（播放/上报加速） |
| `libckeygenerator.so` | 0.31 MB | **播放鉴权 ckey 生成器**（见 docs/04） |
| `librdefense.so` / `libvbhook.so` | 0.37 / 0.96 MB | 反调试/反注入 |
| `libmarsxlog.so` | 0.52 MB | 微信 XLog 日志 |

> `libckeygenerator.so` 中可见源码路径 `video_security/cvkey_project/ckey5_task_encrypt/...`，
> 并暴露 JNI 符号 `Java_com_tencent_qqlive_ck_CKeyFacade_GenCKey / getCKeyVersion / getencSS /
> taskEncrypt / getSignature`，版本串常量：`ckey.5104.5.1.002`。

---

## 2. 逆向工作流（可复现）

```text
1) 解包                : python zipfile extractall
2) Manifest 解析        : tools/axml.py（自写 AXML 解析器，无需 aapt）
3) 字符串全量导出        : tools/dumpstr.py（手工解析 DEX string_ids / MUTF-8）
4) 反汇编               : baksmali 2.5.2 → 33 个 smali 目录，34 万个 .smali
5) 类-DEX 归属索引       : tools/classmap.py
6) protobuf 字段还原     : tools/proto_dump.py（解析 Square Wire 生成的 ProtoAdapter）
7) 枚举值还原            : tools/enumdump.py
```

工具在 `tools/` 目录，均可在 Windows + JDK21 + Python 3.12 下直接运行（`_extract/` 与 `smali/`
体积过大未随仓库保留，按下面第 1、2 步可随时重建；本节引用的原始 smali 已挑选备份到 `temp/evidence/_evidence/`）：

```powershell
# 0) 解包（约 170MB → 441MB）
python -c "import zipfile;zipfile.ZipFile(r'F:\浏览器下载\APK\腾讯视频-手机.apk').extractall(r'_extract')"

# 1) 反汇编某一个 dex（全量 33 个约 10 分钟）
java -jar temp\tools_bin\baksmali.jar d _extract\classes15.dex -o smali\classes15

# 2) 还原某个包下的 protobuf 字段编号
python tools\proto_dump.py smali\classes27\com\tencent auth_center schema.txt

# 3) 全文检索（ripgrep 封装，避免 PowerShell 引号地狱）
.\tools\rgs.ps1 -Pattern 'getvinfo' -Path smali\classes15 -Context 3
```

> 注：jadx 1.5.1 在本机处理该样本时因磁盘 code cache 反复重建而极慢（单个 4 类的 dex 也要 5 分钟），
> 因此改用 baksmali（全量 33 dex 约 10 分钟）+ 自写脚本还原 schema。分析结论全部基于 smali 逐条核对。

---

## 3. 与本次任务相关的四大模块定位

| 模块 | 关键类 / 包 | 所在 DEX |
|---|---|---|
| **登录** | `com.tencent.qqlive.modules.vb.loginservice.*`（`LoginRequestModel`、`LoginPBRequest`、`QQ/WX/Phone LoginRequestHandler`）<br>`com.tencent.auth_center.auth_center.*`（protobuf 消息）<br>`com.tencent.qqlive.ona.usercenter.activity.LoginActivity` | classes7 / classes27 / classes10 / classes18（KMM） |
| **账号保活** | `com.tencent.qqlive.modules.vb.loginservice.h1`（`LoginDaemonImpl`）<br>`LoginRequestHandler.scheduleRefresh / calcRefreshTime / getNextRefreshTime`<br>`com.tencent.auth_center.auth_center.RefreshTokenRequest` | classes7 / classes27 |
| **视频播放** | `com.tencent.qqlive.tvkplayer.vinfo.d.j`（`TVKVodRequestBuilder`）<br>`vinfo.common.f`（`TVKCKeyGenerator`）、`vinfo.ckey.CKeyFacade`<br>`vinfo.d.f`（`TVKVodInfoPlayUrlBuilder`）<br>`tvkplayer.tools.config.g`（端点配置） | classes15 |
| **视频解析** | `SchemeRouterActivity`（深链路由）、`VideoDetailActivity`、`load_playsource_list_info`、`NetworkSniffResultActivity` | classes10 / classes5 |

---

## 4. 网络栈特征（影响复刻时的协议选择）

* **协议**：业务接口以 HTTP/HTTPS + protobuf（Square Wire，gRPC-Web 风格 `/trpc.<service>/<Method>`）为主；
  播放/上报类老接口仍是 `GET/POST + JSON|XML`（`otype=json|xml`）。
* **加速**：`libtquic_static.so` + `connect6.play.ott.video.qq.com`，QUIC 与 TCP 双栈（请求参数里的
  `ipstack`、`vinfo_cgi_dualstack_host` 就是双栈调度开关）。
* **鉴权三件套**：
  1. 账号令牌 `access_token / refresh_token / openid / vuserid`（业务 PB 请求头）；
  2. 播放票据 **ckey**（`libckeygenerator.so` 生成，服务端据此下发 `vkey`）；
  3. 请求签名 `sign`（`SignInfo.sign`、`ckSignature`）。
* **上报**：`otheve.beacon.qq.com`、`galileotelemetry.tencent.com`、`h.trace.qq.com` 等 Beacon 体系。

---

## 5. 合规与边界声明

* 本次分析**仅做静态逆向**（解包、反汇编、常量与协议结构还原），未对线上服务发起任何业务请求，
  未绕过任何加密（`libckeygenerator.so` 的算法未求逆，仅在复刻端用等价结构替代，见 docs/04 §5）。
* `replica/` 是**接口同构的复刻服务**：默认 `provider=mock`，数据全部来自内置片库，不会访问腾讯真实服务。
* 文档中的域名、路径、字段名用于理解协议与联调自有系统；请勿用于绕过版权/会员/地域限制等用途。
