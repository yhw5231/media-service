# 14 · 腾讯视频**手机版**登录链路还原（QQ 扫码 / 微信扫码 / App 账号 RPC / ilink）

> 目标：`com.tencent.qqlive` **9.04.80.32490**（`F:\浏览器下载\APK\腾讯视频-手机.apk`，33 个 dex）
> 反汇编：`smali3`(classes3) `smali5new`(classes5) `smali7`(classes7) `smali8`(classes8)
> `smali18`(classes18) `smali27`(classes27) `smali29`(classes29) `_x`（原始 dex）
> 复刻代码：`replica/server/applogin.py`（QQ / 微信 / App RPC）、`replica/server/ilink_qr.py`（ilink）
> 可信度约定：每条结论都标 `文件:方法:行号`；坐实不了的进「未确认项」，**不臆造 URL/字段**。

**本文结构（第二轮已重排）**

| 章节 | 内容 | 一句话结论 |
|---|---|---|
| **§17** | App 域账号 RPC（`anywhere_door` / `spp_rpc`） | 传输+codec 全通，卡在 trpc 元数据 `platform`；`GetTicket` 需 TRPC 二进制封包 |
| **§18** | 微信扫码 `WXQRCode` | 官方那条 **需要 appsecret/signature**（实测 `errcode -11 signature mismatch`） |
| **§19** | QQ 扫码（QQ 互联 `style=qr`） | 拿 `access_token`+`openid`，**不需要 appsecret**，但出码要 `sign`（包名+签名） |
| **§20** | 三通道可行性总结 | 唯一公共咽喉 = TRPC 封包 + platform |
| **§1–§16** | ilink 统一登录 SDK | **死路**：native `libilink2.so` 不在任何交付包里，已可证伪 |

> 第一轮的 ilink 结论（§1–§16）保留原样作为证据存档，**不要再去碰它**。

---

## 0. 结论先行

**任务假设需要修正一句：ilink 的协议层不在 Java 里，它的传输层 native 库也没打进这个 APK。**
因此「ilink 的服务地址 / 签名算法 / 封包格式」**无法**从这三个安装包里还原 —— 这不是没找到，
是可以证明的「不存在于交付物中」。而 ilink 的**应用层**（消息、字段号、状态机、回调）已经 100% 还原。

| # | 问题 | 结论 | 置信度 |
|---|---|---|---|
| 1 | 服务地址（host + path） | **查不到**。Java 层 0 个 URL/域名常量；由 native `libilink2.so` 决定，而该 .so **不在 APK 里** | 已证伪（见 §2 §3） |
| 2 | 传输格式 | **protobuf**（mmpb + net.jarlehansen 手写 pb，wire 格式兼容 Google pb）；**载体是 ilsink mars 长连接，不是 HTTP/trpc** | 高（§3 §5） |
| 3 | 鉴权/签名 | Java 层**没有** appid / ckey / timestamp / 签名参数。设备身份 = `ilink_sn/ilink_id/ilink_token` + `device_signature`（三项全在 native 侧生成） | 高（§7） |
| 4 | 二维码内容 | `IlinkGetLoginQrCodeResponse.path`（**string**，二维码内容串），**不是** base64 png，**没有** uuid 字段 | 高（§8） |
| 5 | 状态轮询 | `checkLoginQrCodeAsync()` **无入参**；状态 = 5 值枚举 `NoScan/Scanned/Confirmed/Canceled/Expired`；间隔由业务层定，DEX 无定时器 | 状态高、间隔未确认（§9） |
| 6 | 一次扫码返回的全部字段 | 见 §12 清单（共 7 个消息、26 个字段）；**access_token/openid/vip 等 ilink 根本不产出** | 高 |

**最关键的三个新发现（会改变后续路线）：**

1. `com.tencent.ilink.*` 只存在于 `classes27.dex`，**没有任何其它 dex 引用它** → 本包里是**死代码**；
   `AndroidManifest.xml` 里声明的 `com.tencent.ilinkservice.IlinkService` 等类**在 DEX 里不存在** → 残留声明。
2. 手机版**真正的**扫码登录是 `com.tencent.qqlive.modules.vb.loginservice.WXQRCodeActivity`（微信扫码），
   走 `GetWXTicketModel` + PB，状态回调 `onWXQRCodeLogin{Start,Scanned,Finish,Cancel,GetQRCode}` —— 与 ilink 枚举语义 1:1。
3. 手机版真正的账号 RPC 是 **`trpc.anywhere_door.account.Account/{Login,Refresh,Logout}`** +
   **`/com.tencent.spp_rpc.bazel.RpcLogin/GetTicket`**（`LoginPBRequest.smali:37-114`）——
   比 `pbaccess…/AuthCenter/Login` 更接近「App 域票据」。详见 §13。

---

## 1. ilink 是什么（先对齐概念）

`com.tencent.ilink.*` 是腾讯 **ilink 统一登录 SDK**（内部代号 `ilink2`），由 **ZIDL**（WeChat 的 IDL 代码生成器）
生成 Java 壳 + JNI，实际逻辑在 native。特征非常明确：

* 所有请求对象都是 `com.tencent.mm.protobuf.BaseProtoBuf` 子类，序列化入口统一是 `toByteArrayOrNull()[B]`；
* 所有调用都变成 `ZIDL_AbazQF26K->ZIDL_xx(long nativeHandle, Object callback, byte[] req)`；
* 枚举名带 `kIlink*` / `kLoginQrCodeStatus_*` 前缀（与 C++ 侧常量名一一对应）；
* 错误码是 `ILINK_ERROR_MARS` / `ILINK_ERROR_SOCKET_READ` / `ILINK_ERROR_UNPACK_MXPKG` → **MARS 网络栈**。

它与 TV 的 `kt_st_multiscreen`（`smalitv*` 那套）**完全无关**：不是同一套 SDK、不是同一套传输、不是同一套服务端。

---

## 2. ilink 在这个 APK 里的真实状态（证据矩阵）

### 2.1 Java 层：完整存在，且只在 classes27.dex

```powershell
# 全 33 个 dex 的字符串池扫描（脚本 temp/reverse/scripts/_re/scan_ilink.py）
classes19.dex ilink2=1                      # 仅字符串 "ilink2"（wemagic 的 ILinkJNI）
classes27.dex com/tencent/ilink=209         # ← ilink 全部类
              getLoginQrCodeAsync=1
              CheckLoginQrCode=4
classes29.dex ilink2=2                      # 小程序容器 manifest 服务名残留
```

* `temp/reverse/smali/smali27/com/tencent/ilink/**` 共 **176 个 smali 文件**，含
  `AuthManager`、`AppSession/DeviceSession/CloudSession/SingletonSession`、`NetworkManager`、
  `auth/*`（24 个消息）、`network/*`（30+ 消息）、`base/IlinkAuthConfig`、8 个 `ZIDL_*` 桥。
* **除 classes27 外，没有任何 dex 出现 `com/tencent/ilink`** → `AuthManager` 在本包里**没有任何调用方**。

### 2.2 native 层：`libilink2.so` 不存在（决定性）

```text
temp/reverse/smali/smali27/com/tencent/ilink/AuthManager.smali:72-77
    const-string/jumbo p2, "ilink2"
    invoke-virtual {p1, p2, p2}, Lcom/tencent/wechat/zidl2/ZidlLibraryLoader;->loadLibrary(Ljava/lang/String;Ljava/lang/String;)V
```

即 `System.loadLibrary("libilink2.so")`。而：

| APK | `lib/**` 的 .so 数 | 含 ilink 的 |
|---|---|---|
| 腾讯视频-手机.apk | **53** | **0** |
| 腾讯视频-TV-.apk | 27 | 0 |

（手机版 53 个 .so 全列举：`libBugly-idasc/libBugly_Native/libDownloadProxy/libHotFixHelper/libKcsdk-2.0.9/libMMANDKSignature/libTPCore-tvideo/libavif-jni/libbsdiff/libbugly_dumper/libbuglybacktrace/libc++_shared/libckeygenerator/libcommonimgdec/libdt_player_jni/libentryexpro/libepub/libffavc/libfg/libgifimage/libgroup_PreLoad*/libhippy/libimage_processing_util_jni/libimagepipeline/libmarsxlog/libmmkv/libmonet/libnative-filters/libqimei/libqq_la/librdefense/librelax/librmonitor_base/librmonitor_memory/libstatic-webp/libstlport_shared/libtpag/libtquic_static/libturingbase/libtvkplayer/libun7zip/libutility/libvbhook/libvideowatch/libvlQuickjs/libvlyoga/libweibosdkcore/libwind/libx5linker/libyoga/libzstd-jni-1.5.4-1.so`）

**推论**：`new AuthManager(...)` 会在构造时抛 `UnsatisfiedLinkError`（或 `ZidlLibraryLoader` 里被吞掉后 JNI 调用失败），
所以这条链路**在本包里根本跑不起来** —— 这也是它能被无引用保留的原因。

### 2.3 Manifest：服务声明残留，类不存在

`AndroidManifest.xml`（二进制 AXML 解出的字符串）里：

```text
 com.tencent.ilink.ServiceProcess                        （进程名）
%com.tencent.ilinkservice.IlinkService
*com.tencent.ilinkservice.StartIlinkService
>com.tencent.luggage.login.ilink2service.Ilink2KeepAliveService
5com.tencent.luggage.login.ilink2service.Ilink2Service
```

但全 33 个 dex 里 `com/tencent/ilinkservice` 出现 **0 次** → 这些 `<service>` 指向的类不存在，
是 AAR manifest 合并后依赖被裁掉的残留（`ilink2service` 那两个属于微信小程序容器 `com.tencent.luggage`，同样不在包里）。

> 对照：`classes29.dex` 里还有一段「小程序 IPC 服务白名单」字符串，同时列了
> `com.tencent.ilinkservice.IlinkService` 和 `com.tencent.luggage.login.ilink2service.Ilink2Service`
> —— 进一步说明 ilink 在这套包里是**小程序运行时的附属物**，不是手机版账号登录链路。

---

## 3. 为什么它不可能是 HTTP 接口（把「再找找」这条路封死）

1. **整个 ilink 目录里 0 个 URL/域名/路径常量**（`rg` 全目录：`https?://|\.qq\.com|\.weixin\.|\.tencent\.com|/cgi|/trpc` → 0 命中）。
2. 域名只以**枚举**形式存在（`base/IlinkDomainType.smali`）：
   `0 ILINK_DOMAIN_WEIXIN_COM` / `1 ILINK_DOMAIN_IOT_TENCENT_COM` / `2 ILINK_DOMAIN_WECHATPAY_CN`
   —— 也就是「选哪套域名」是 native 侧行为，Java 只传 `IlinkStartConfig.select_domain`。
3. 运行模式枚举（`classes27` 字符串池）：`kIlinkLonglink` / `kIlinkShortlink`；
   `IlinkRunningMode` 通过 `IlinkStartConfig.field5` 传入。
4. 错误码枚举（`base/IlinkErrorCode.smali`，26 个）里，
   `ILINK_ERROR_MARS`、`ILINK_ERROR_LONGPOLLING_TIMEOUT`、`ILINK_ERROR_SOCKET_CREATE/READ/RECV/SHUTDOWN`、
   `ILINK_ERROR_UNPACK_MXPKG`、`ILINK_ERROR_APP_ECDH_DECRYPT`、`ILINK_ERROR_APP_TOO_MANY_IDC_REDIRECT`
   —— 这是 **长连接 + 加密包 + IDC 重定向**，`trpc` HTTP 网关不会产生这些错误。
5. `AuthManager.init(IlinkAuthConfig)` 的入参**只有设备凭据**（`ilink_sn/id/token`），没有 base_url、没有 appid。

> 所以「给个 `/trpc.ilink.../GetLoginQrCode` 路径」这种答案在证据上是不可能存在的，本文不给。

---

## 4. 时序（按 smali 调用点还原）

```text
调用方（业务层，本包内不存在）
   │
   │ (0) IlinkContext 初始化 → NativeManager.start(IlinkStartConfig{file_dir,select_domain,running_mode,...})
   │     temp/reverse/smali/smali27/.../NetworkManager.smali、IlinkContext.smali
   ▼
AuthManager.init(IlinkAuthConfig{ilink_sn,ilink_id,ilink_token,session_type,session_module_type,ios_idfa})
   │     AuthManager.smali:903-938 → ZIDL_A(nativeHandle, pbBytes)
   │     （首次无凭据时先走 deviceLoginAsync 拿这 3 个）
   ▼
deviceLoginAsync(IlinkDeviceLoginRequest{product_id,device_id,device_signature,
                                         device_auth_type,device_signature_version,device_signature_timestamp})
   │     AuthManager.smali:510-568 → ZIDL_FV(...)
   ▼
   ┌──────── IlinkDeviceLoginResponse{ilink_sn, ilink_id, ilink_token, session(bytes)} ┐
   │     auth/IlinkDeviceLoginResponse.smali:769/795/821/847                            │
   └────────────────────────────────────────────────────────────────────────────────────┘
   ▼
getLoginQrCodeAsync(IlinkGetLoginQrCodeRequest{qrcode_verify_scene, confirm_business_info})
   │     AuthManager.smali:750-808 → ZIDL_LV(nativeHandle, cb, pbBytes)
   ▼
   ┌──────── IlinkGetLoginQrCodeResponse{path}  ← 只有 1 个 string 字段
   │     auth/IlinkGetLoginQrCodeResponse.smali:499
   │     业务侧把 path 渲染成二维码显示（本模块提供 render_qr_png）
   └────────────────────────────────────────────────────────────────────
   ▼
   ┌─ 循环：checkLoginQrCodeAsync(CheckLoginQrCodeCallback)   ← 无入参
   │        AuthManager.smali:477-508 → ZIDL_MV(nativeHandle, cb)
   │        IlinkCheckLoginQrCodeResponse{status, uin, nickname, avatar_url,
   │                                      business_confirm_resp_buffer}
   │        status: 0 NoScan → 1 Scanned → 2 Confirmed（或 3 Canceled / 4 Expired）
   └─ Confirmed 时 → loginAsync(IlinkLoginType.kIlinkLoginTypeQrCode, IlinkLoginRequest{...})
                       AuthManager.smali:940-1058 → ZIDL_GV(nativeHandle, cb, loginType, pbBytes)
                     → IlinkLoginResponse{login_type, verify_buffer, detail_ret}
   ▼
userInfo() → IlinkUserInfo{login_status, login_type, uin, username, login_scene}   AuthManager.smali:1250-1291
getSession() → byte[]（IlinkAppGetSessionInfo{real_uin,show_uin,client_session_key,
                                              server_session_key,serverid,cookie,h5_transfer_route_info}）
                                                                                  AuthManager.smali:870-901
（可选）getOAuthCodeAsync(IlinkGetOAuthCodeRequest{ilink_appid}) → oauth_code
                       AuthManager.smali:810-868；auth/IlinkGetOAuthCode{Request,Response}.smali:479
   ▼
业务侧把 oauth_code / session 换成 App 域票据（这一步 ilink 不含，见 §13）
```

---

## 5. 消息字段表（全部来自 `OutputWriter->writeXXX(字段号, ...)`）

> 编码器：`com.tencent.mm.protobuf.BaseProtoBuf` + `net.jarlehansen.protobuf`。
> 反序列化在 `BaseProtoBuf.populateBuilderWithField`，写入在 `op(0, …)` 分支里，
> 字段号就是 `OutputWriter->writeInteger(1, x)` 的第一个参数 —— 与 Google protobuf wire 完全兼容。
> `replica/server/ilink_qr.py` 里已把这些 schema 落成 Python dict，并做了编解码自证（§10.3）。

### 5.1 `IlinkGetLoginQrCodeRequest`（出码请求）

| # | 字段 | 类型 | 说明 | smali |
|---|---|---|---|---|
| 1 | `qrcode_verify_scene` | int32 | 扫码验证场景；业务侧未显式设置时为 0 | `IlinkGetLoginQrCodeRequest.smali:579` |
| 2 | `confirm_business_info` | bytes | 业务透传（二次确认用），不填则不上链 | `…:605` |

文件仅 3 个实例字段（含 `hasSetFields[3]`），**没有 appid、没有 device_id、没有品牌型号、没有 guid/qimei**。
设备身份走 `IlinkAuthConfig`/`IlinkDeviceLoginRequest`，不在这条消息里 —— 这一点与任务里的猜测不同。

### 5.2 `IlinkGetLoginQrCodeResponse`（出码响应）

| # | 字段 | 类型 | 说明 | smali |
|---|---|---|---|---|
| 1 | `path` | string | **二维码内容串**（URL/路径），由客户端自己渲染成码 | `IlinkGetLoginQrCodeResponse.smali:499` |

只有一个字段。没有 `expire_in`、没有 `uuid`、没有 `png/base64`。

### 5.3 `IlinkCheckLoginQrCodeResponse`（轮询响应 / 状态机）

| # | 字段 | 类型 | 说明 | smali |
|---|---|---|---|---|
| 1 | `status` | enum(int) | `IlinkLoginQrCodeStatus`，见 §6 | `IlinkCheckLoginQrCodeResponse.smali:963` |
| 2 | `uin` | int64 | 确认后的账号 uin | `…:985` |
| 3 | `nickname` | string | 昵称 | `…:1011` |
| 4 | `avatar_url` | string | 头像 URL | `…:1037` |
| 5 | `business_confirm_resp_buffer` | bytes | 业务二次确认的业务回包（透传） | `…:1063` |

**没有票据字段**：这条响应里没有任何 token/cookie/session。会话要从 `getSession()` 拿。

### 5.4 `IlinkDeviceLoginRequest` / `Response`（设备注册：无账号登录）

| 请求 # | 字段 | 类型 | smali |
|---|---|---|---|
| 1 | `product_id` | int32 | `IlinkDeviceLoginRequest.smali:1031` |
| 2 | `device_id` | string | `…:1057` |
| 3 | `device_signature` | string | `…:1083` |
| 4 | `device_auth_type` | int32 | `…:1105` |
| 5 | `device_signature_version` | int32 | `…:1127` |
| 6 | `device_signature_timestamp` | int32 | `…:1149` |

| 响应 # | 字段 | 类型 | smali |
|---|---|---|---|
| 1 | `ilink_sn` | string | `IlinkDeviceLoginResponse.smali:769` |
| 2 | `ilink_id` | string | `…:795` |
| 3 | `ilink_token` | string | `…:821` |
| 4 | `session` | bytes | `…:847` |

`device_signature*` 三个字段就是「签名」，但**算法在 native**；Java 侧只负责把结果塞进去。

### 5.5 `IlinkLoginRequest` / `Response`（Confirmed 之后的登录）

| 请求 # | 字段 | 类型 | smali |
|---|---|---|---|
| 1 | `timeout_ms` | int32 | `IlinkLoginRequest.smali:1305` |
| 2 | `retry_count` | int32 | `…:1327` |
| 3 | `auth_code` | bytes | `…:1337` |
| 4 | `vendorid` | bytes | `…:1363` |
| 5 | `lkid` | bytes | `…:1389` |
| 6 | `security_info` | bytes | `…:1415` |
| 7 | `client_info` | string | `…:1441` |
| 8 | `business_req_buffer` | bytes | `…:1467` |
| 9 | `custom_auth_scene` | int32 | `…:1505` |

| 响应 # | 字段 | 类型 | smali |
|---|---|---|---|
| 1 | `login_type` | int32 | `IlinkLoginResponse.smali:663` |
| 2 | `verify_buffer` | bytes | `…:689` |
| 3 | `detail_ret` | int32 | `…:711` |

### 5.6 `IlinkUserInfo`（`AuthManager.userInfo()`）

| # | 字段 | 类型 | smali |
|---|---|---|---|
| 1 | `login_status` | enum(int) | `IlinkUserInfo.smali:957` |
| 2 | `login_type` | int32 | `…:979` |
| 3 | `uin` | int64 | `…:1001` |
| 4 | `username` | string | `…:1027` |
| 5 | `login_scene` | enum(int) | `…:1053` |

### 5.7 其它相关消息（一并落表，避免以后重扫）

| 消息 | 字段 | smali |
|---|---|---|
| `IlinkAuthConfig` | 1 `ilink_sn`:string, 2 `ilink_id`:string, 3 `ilink_token`:string, 4 `session_type`:int32, 5 `session_module_type`:int32, 6 `ios_idfa`:string | `base/IlinkAuthConfig.smali:1047/1073/1099/1121/1143/1169` |
| `IlinkStartConfig` | 1 `file_dir`:string, 2 `debug_net`:int32, 3 `debug_ip`:string, 4 `select_domain`:int32, 5 `running_mode`:enum, 6 `app_version`:int32, 7 `wechat_devicetype`:bytes, 8 *bool（字段名混淆，未确认）*, 9 `group_key`:int32, 10 `short_debug_ip`:string, 11 `short_debug_ip_port`:int32 | `network/IlinkStartConfig.smali:2032/2054/2080/2102/2128/2150/2176/2198/2220/2246/2268` |
| `IlinkGetOAuthCodeRequest` | 1 `ilink_appid`:string | `auth/IlinkGetOAuthCodeRequest.smali:479` |
| `IlinkGetOAuthCodeResponse` | 1 `oauth_code`:bytes | `auth/IlinkGetOAuthCodeResponse.smali:479` |
| `IlinkAppGetSessionInfo` | 1 `real_uin`:int64, 2 `show_uin`:int64, 3 `client_session_key`:bytes, 4 `server_session_key`:bytes, 5 `serverid`:bytes, 6 `cookie`:bytes, 7 `h5_transfer_route_info`:msg | `network/IlinkAppGetSessionInfo.smali:1131/1153/1163/1189/1215/1241/1267` |
| `IlinkAppLoginInfo` | 1 `auth_code`:bytes, 2 `session_type`:int32, 3 `session_module_type`:int32, 4 `client_info`:string | `network/IlinkAppLoginInfo.smali:847/885/907/917` |
| `IlinkCancelOAuthRequest` | 1 `ilink_appid_list`:repeated string（**无 cancel_type 字段**） | `auth/IlinkCancelOAuthRequest.smali:574` |
| `IlinkCancelType` | 0 Unknown / 1 All / 2 FaceRecognizeConfig / 3 FaceRecognize / 4 FaceExtVerify / 5 FaceLogin / 6 GetLoginQrCode / 7 CheckLoginQrCode | `auth/IlinkCancelType.smali`（`<clinit>`） |

---

## 6. 二维码状态机（`IlinkLoginQrCodeStatus`）

`temp/reverse/smali/smali27/com/tencent/ilink/auth/IlinkLoginQrCodeStatus.smali:143-248`（`<clinit>` 里 `const/4 v2, 0xN` + `Enum.<init>(name, ordinal, value)`，
ordinal 与 value 相同）：

| value | 常量 | 语义 | 映射到本模块 `state` |
|---|---|---|---|
| 0 | `kLoginQrCodeStatus_NoScan` | 未扫 | `pending` |
| 1 | `kLoginQrCodeStatus_Scanned` | 已扫，等手机确认 | `scanned` |
| 2 | `kLoginQrCodeStatus_Confirmed` | 已确认（uin/nickname/avatar 有值） | `confirmed` |
| 3 | `kLoginQrCodeStatus_Canceled` | 用户在手机端取消 | `canceled` |
| 4 | `kLoginQrCodeStatus_Expired` | 过期 | `expired` |

回调节奏（`AuthManager$CheckLoginQrCodeCallback`）：`complete(int errCode, IlinkCheckLoginQrCodeResponse)`。
`errCode` 取 `base/IlinkErrorCode`（`ILINK_ERROR_NONE=成功` 一族），
所以「过期」既可能从 `status=4` 体现，也可能从 `errCode=ILINK_ERROR_TASK_TIMEOUT` 体现 —— 后者**未确认**（native 行为）。

相关枚举（同样来自 smali `<clinit>`）：

* `IlinkLoginType`：0 None / 1 Auto / 2 Face / **3 QrCode** / 4 OAuth / 5 ThirdApp / 6 Visitor / 7 IEGGOAuth
* `IlinkLoginScene`：0 None / 1 Face / **2 QrCode** / 5 ThirdApp / 6 OAuth / 7 Visitor
* `IlinkLoginStatus`：0 Unknown / 1 Success / 2 RequireManualLogin / 3 RequireAutoLogin
* `IlinkCancelType`：1 All / 6 GetLoginQrCode / 7 CheckLoginQrCode …
* `IlinkDomainType`：0 weixin.com / 1 iot.tencent.com / 2 wechatpay.cn

---

## 7. 鉴权与签名：Java 层「什么都没有」

任务问「请求头要 appid / 签名 / guid / qimei / ckey / timestamp 吗」，答案是：
**在 Java 层看不到任何一个**，全部在 native 侧按 ilink 私有协议封装（不是 HTTP header 概念）。

| 关注项 | 结论 | 证据 |
|---|---|---|
| appid | 出码消息里**没有**。只出现在：①`IlinkGetOAuthCodeRequest.ilink_appid`（换 oauth_code）；②`AppSession.appId()` / `AppDeviceSession.appId()`（**会话级**，会话建立后才可读）；③`IlinkMsgIotAppMsg.appid`（IoT 下行消息）；④`IlinkPullLogCmd.ilink_appids`（日志上报白名单） | `IlinkGetLoginQrCodeRequest` 仅 2 字段；`auth/IlinkGetOAuthCodeRequest.smali:479`；`AppSession.smali:377`；`AppDeviceSession.smali:377`；`network/IlinkMsgIotAppMsg.smali:12` |
| 签名 | 只有 `IlinkDeviceLoginRequest.device_signature / _version / _timestamp`，算法 native | `auth/IlinkDeviceLoginRequest.smali:1083/1105/1127` |
| guid / qimei | ilink 认证链**没有**；`qimei` 是 qqlive 业务侧的（`proto.py` 的 `DEV_INFO/SIGN_INFO`） | ilink 全目录无 `qimei`/`guid` 字段 |
| ckey / timestamp | **不参与**（ilink 与 `libckeygenerator.so` 无关，ckey 是 TV/PC 的播放接口用的） | ilink 目录无 `ckey` 字样 |
| 设备身份 | `IlinkAuthConfig{ilink_sn, ilink_id, ilink_token, session_type, session_module_type}`，由 `deviceLoginAsync` 换取 | `base/IlinkAuthConfig.smali`；`AuthManager.init` L903-938 |
| 传输加密 | `IlinkCryptoAlgo`（kIlinkNoCrypto/kIlinkEcdh/kIlinkHybridEcdh）+ `ILINK_ERROR_APP_ECDH_DECRYPT` | `network/IlinkCryptoAlgo.smali`；`base/IlinkErrorCode.smali` |

「一次扫码要带什么」的实际结论：**product_id + device_signature 三件套**（native 计算），
没有账号侧任何东西 —— 这也是「匿名出码」在原理上成立的原因（只是我们发不出去）。

---

## 8. 二维码内容：是「串」，不是图片

* 响应字段就是 `path`（string），见 §5.2。
* 没有 `png`/`base64`/`image` 字段，也没有 `uuid`/`qr_id` 字段 ——
  **二维码句柄由 SDK 内部持有**（这也解释了 `checkLoginQrCodeAsync()` 为什么无入参）。
* `replica/server/ilink_qr.py::render_qr_png(path)` 提供「串 → PNG」的渲染（本地已装 `qrcode`+`Pillow`，已实测可出 PNG 头 `89504e470d0a1a0a`）。

> `path` 里到底是什么串（二维码登录页 URL / 短链 / 自定义 scheme）—— **未确认**，因为在 native 里生成。

---

## 9. 轮询

| 问题 | 结论 | 证据 |
|---|---|---|
| 轮询接口 | `AuthManager.checkLoginQrCodeAsync(callback)`，**不接受任何请求对象** | `AuthManager.smali:477-508`（`ZIDL_MV(nativeHandle, callback)`） |
| 语义 | 每调用一次＝问一次当前二维码状态；状态在 SDK 单例里 | 同上 + `IlinkCheckLoginQrCodeResponse.status` |
| 间隔 | DEX 里**没有**定时器/`postDelayed`/间隔参数 → **由业务层决定，未确认**；本模块默认 2.0s，并标注 `poll_interval_confirmed=False` | `ilink_qr.py: POLL_INTERVAL_*` |
| 结束条件 | `status=2 Confirmed` 或 `3 Canceled` 或 `4 Expired`；超时另见 `ILINK_ERROR_TASK_TIMEOUT` | §6 表 |
| 取消 | `cancelOAuthAsync(IlinkCancelOAuthRequest{type=kIlinkCancelCheckLoginQrCode/GetLoginQrCode})`、`cancelAllTask()` | `AuthManager.smali:417-475 / 386-415` |

---

## 10. 实测（匿名，未登录任何账号）

脚本：`replica/server/ilink_qr.py`（`python ilink_qr.py` 即跑）。
原始结果：`temp/evidence/_evidence/ilink_probe.json`。

### 10.1 候选 host 探测（真实响应）

| host | DNS | `GET /` | `GET /cgi-bin/ilink/getloginqrcode` |
|---|---|---|---|
| `ilink.weixin.qq.com` | NXDOMAIN | — | — |
| `ilink2.weixin.qq.com` | NXDOMAIN | — | — |
| `iot.tencent.com` | NXDOMAIN | — | — |
| `long.weixin.qq.com` | `2408:80f1:21:c127::32` | ConnectError（不是 HTTP 服务） | ConnectError |
| `short.weixin.qq.com` | `2408:80f1:21:3003::1c` | ConnectError | ConnectError |
| **`pbaccess.video.qq.com`（对照）** | `2408:8711:10:1000::13` | 200，空体 | **200 `application/json` `{"ret":10401,"msg":"unknow error."}`** |

> `long/short.weixin.qq.com` 有解析但 443 无 HTTP 服务，正是 **WeChat mars 长连接接入点**的特征，
> 与 §3 的「ilink 走长连接」互相印证。

### 10.2 最接近成功的响应（截断）

```http
GET /cgi-bin/ilink/getloginqrcode HTTP/1.1
Host: pbaccess.video.qq.com
User-Agent: MicroMessenger/8.0.44 (Windows NT 10.0; WOW64)

HTTP/1.1 200 OK
content-type: application/json

{"ret":10401,"msg":"unknow error."}
```

这是**对照组**网关对任意未知路径的兜底（说明请求本身没问题，是「ilink 不在 HTTP 上」）。
`ret:10401` 的含义未确认；它与 `ret:20607`（缺 Origin/Referer）不同，属「未知 cgi」兜底。

### 10.3 编解码自证（证明字段号是对的）

```text
encode_qrcode_request(0)                 -> 0800                              (2B)
encode(CHECK_RESP,{status:2,uin:123456789,nickname:"nick",avatar_url:"http://a/b.jpg"})
                                         -> 0802 10959aef3a 1a046e69636b 220e687474703a2f2f612f622e6a7067
decode_check_response(...)               -> {"status":2,"uin":123456789,"nickname":"nick",
                                             "avatar_url":"http://a/b.jpg","status_name":"Confirmed",
                                             "state":"confirmed"}
```

`08 00` = field1(varint) 0 → `qrcode_verify_scene=0`；`08 02` = field1 varint 2 → `status=Confirmed`；
`10 95 9a ef 3a` = field2 varint → 123456789；`1a 04 6e69636b` = field3 LEN "nick"。
与 §5 的字段号逐个对得上。

### 10.4 出码：**NOT_IMPLEMENTED**（明确列出被排除的东西）

`ilink_qr.start()` 的返回（节选）：

```json
{
  "ok": false,
  "status": "NOT_IMPLEMENTED",
  "blocked_at": "transport:libilink2.so（native mars 长连接）",
  "qr_png_bytes": null, "qr_content": null, "qr_id": null, "expire_in": null,
  "excluded": [
    "ilink 走 mars 长连接 → 没有可 GET 的 HTTP CGI（ILINK_ERROR_MARS / UNPACK_MXPKG）",
    "long/short.weixin.qq.com：DNS 有记录但 443 无 HTTP 服务（实测 ConnectError）",
    "ilink.weixin.qq.com / ilink2.weixin.qq.com / iot.tencent.com：NXDOMAIN",
    "手机版 APK 无 libilink2.so（53 个 .so 全列举）",
    "com.tencent.ilink.* 只在 classes27.dex，且无任何其它 dex 引用（死代码）",
    "manifest 的 com.tencent.ilinkservice.* 服务类在 DEX 中不存在（残留声明）"
  ],
  "request_pb_hex": "0800",
  "codec_selftest": {"ok": true}
}
```

**没有二维码图产出**，因此 `docs/screenshots/ilink-login-qr.png` **未生成**（不伪造）。

---

## 11. 与 TV 版 `kt_st_multiscreen` 的差异

| 维度 | TV 版（`docs/10`） | 手机版 ilink（本文） |
|---|---|---|
| SDK | `com.ktcp.*` / `kt_st_multiscreen` 业务直连 | `com.tencent.ilink.*`（ZIDL+JNI 统一登录 SDK） |
| 传输 | HTTP GET `tv.video.qq.com/i-tvbin/login/qrencode` + WSS 推送 | **mars 长连接**（native），无 HTTP |
| 出码 | 服务端直接回 **PNG（256×256）** | 服务端回 **`path` 字符串**，客户端自己渲染 |
| 路由键 | `wsid`（`GenerateWSID`） | **无对外 id**（SDK 内部句柄） |
| 扫码→确认 | H5 上报 `open_push`，服务端**推送**票据给 TV | 手机只「确认」，TV/设备**轮询** `checkLoginQrCode` |
| 状态机 | `event{1,2,3,…}` + `is_scan_push` | 5 值枚举 `NoScan/Scanned/Confirmed/Canceled/Expired` |
| 票据 | TV 域 `vusession/access_token`（在 web/app 接口判 `isVip:false`） | **不含票据**，只给 `uin/username/session` + `oauth_code` |
| 加密/签名 | `ckey`（`libckeygenerator.so` 已还原，见 `docs/11`） | ECDH/HybridECDH + `device_signature`（native） |
| 能否离线复刻 | **能**（`replica/server/tvqr.py` 已跑通） | **不能**：native 库不在包内 |

---

## 12. 一次扫码会返回的**全部**字段（落库清单）

按阶段顺序，`ilink_qr.scan_result_manifest()` 原样输出：

| 阶段 | 消息 | 字段 |
|---|---|---|
| 0 设备 | `IlinkDeviceLoginResponse` | `ilink_sn`, `ilink_id`, `ilink_token`, `session`(bytes) |
| 1 出码 | `IlinkGetLoginQrCodeResponse` | `path` |
| 2 轮询 | `IlinkCheckLoginQrCodeResponse` | `status`, `uin`, `nickname`, `avatar_url`, `business_confirm_resp_buffer`(bytes) |
| 3 登录 | `IlinkLoginResponse` | `login_type`, `verify_buffer`(bytes), `detail_ret` |
| 4 用户 | `IlinkUserInfo` | `login_status`, `login_type`, `uin`, `username`, `login_scene` |
| 5 会话 | `IlinkAppGetSessionInfo`（`getSession()` 解开） | `real_uin`, `show_uin`, `client_session_key`, `server_session_key`, `serverid`, `cookie`, `h5_transfer_route_info` |
| 6 OAuth | `IlinkGetOAuthCodeResponse` | `oauth_code`(bytes) |

**ilink 里不存在（不要再去 ilink 里找）**：
`access_token`、`refresh_token`、`openid`、`vuserid`、`vip/免费标记`、`ckey/skey`、
`二维码 png 字节`、`二维码 uuid`、`appid`（出码消息里）。

> 因此「用 ilink 一次扫码换来可用的 App 域 access_token」这个目标，**即使打通 native 也做不到**：
> 必须在拿到 `oauth_code` 或 `session` 之后，再去 qqlive 业务侧换一次（见 §13 的 `GetTicket` / `Account/Login`）。

---

## 13. 手机版真正的登录链路（重要更正，供后续选路）

### 13.1 `doLogin needForceQrLogin=` 不是 ilink

```text
temp/reverse/smali/smali27/com/tencent/connect/auth/AuthAgent.smali:2949
    const-string/jumbo v4, "doLogin needForceQrLogin="
```

它在 **QQ 互联 SDK**（`com.tencent.connect.auth.AuthAgent`）里，与 ilink 同处 classes27 纯属打包巧合。
`KEY_FORCE_QR_LOGIN` 同理：`temp/reverse/smali/smali7/.../loginservice/QQOpenLogin.smali:981`（QQ SDK 的「装不了 QQ 就转扫码/WebView」开关）。

### 13.2 真正的「手机扫码登录」界面：`WXQRCodeActivity`（微信扫码）

```text
temp/reverse/smali/smali7/com/tencent/qqlive/modules/vb/loginservice/WXQRCodeActivity.smali        （65 KB）
    2430: IVBWXLoginConfig->getLoginAppID()      ← 微信 AppID（实现：loginbusiness/o$e.smali:50 → getWXAppId()）
    ...  f.<init>(h) → f.g(appid) → 出码/取 ticket
temp/reverse/smali/smali7/.../loginservice/WXQRCodeActivity$a$a.smali                              ← 状态回调（与 ilink 枚举语义一致）
    onWXQRCodeLoginStart / onWXQRCodeLoginGetQRCode / onWXQRCodeLoginScanned
    onWXQRCodeLoginFinish / onWXQRCodeLoginCancel
temp/reverse/smali/smali7/.../loginservice/f.smali:1065,1313
    const-string "GetWXTicketModel"        ← 取票的 PB Model（class 名动态加载，定义不在 dex7）
    "wx ticket route error" / "requestTicket: " / "onGetTicketSuccess, ticket: " / " expireTime: "
```

即：**手机版的扫码登录 = 微信扫码 + `GetWXTicketModel` 取 ticket**，状态机与 ilink 完全同构，
但**协议是 PB（qqlive 自己的 vbpbservice）**，不是 ilink。`GetWXTicketModel` 的定义类
（多半在 KMM/Kotlin-Native 侧）**本次未定位**，列入 §14。

### 13.3 账号 RPC（比 `AuthCenter/Login` 更接近 App 域票据）

```text
temp/reverse/smali/smali7/com/tencent/qqlive/modules/vb/loginservice/LoginPBRequest.smali
  :37    service = "com.tencent.spp_rpc.bazel.RpcLogin"
  :69    path    = "/com.tencent.spp_rpc.bazel.RpcLogin/GetTicket"
  :91    path    = "/trpc.anywhere_door.account.Account/Login"
  :100   path    = "/trpc.anywhere_door.account.Account/Refresh"
  :109   path    = "/trpc.anywhere_door.account.Account/Logout"
  :146   调用点 → com.tencent.qqlive.kmm.vbpbservice.service.a（PB 通道封装）
```

**建议**：如果 ilink 走不通（本文已证），优先试 **`GetTicket`**（用微信 ticket 换 App 票据），
再退到 `trpc.anywhere_door.account.Account/Login`（这就是 App 自己登录用的 RPC），
最后才是 `pbaccess…/AuthCenter/Login`。**host 未在本次确认**（`vbpbservice.service.a` 在别的 dex，未反）。

---

## 14. 未确认项（不臆造，逐条列出）

| # | 未确认项 | 为什么 | 需要什么才能确认 |
|---|---|---|---|
| 1 | ilink 的 host / URL / CGI 路径 | 只在 `libilink2.so` 里 | 拿到任一含 `libilink2.so` 的 APK（微信/QQ 本体），或抓一次真机流量 |
| 2 | `path`（二维码内容）的真实格式 | native 生成 | 同上（真机抓包 / 真机日志 `IlinkLogManager`） |
| 3 | 轮询间隔 | DEX 无定时器，业务层决定 | 真机抓包时序 |
| 4 | `device_signature` 算法 | native | 同上 |
| 5 | `IlinkStartConfig` 字段 8 的真实名/含义 | 混淆导致与字段 7 同名 | 反 `libilink2.so` 的 JNI 注册表 |
| 6 | `IlinkRequestInfo`（17 字段）完整字段名 | 反编译后 iget 名字丢失（都落在 `url` 上） | 手工按 write 调用逐条核 |
| 7 | `GetWXTicketModel` 的 PB 定义与 RPC 路径 | class 定义不在 dex7 | 反 classes10/13/16 等（`vbpbservice` 所在包） |
| 8 | `vbpbservice.service.a` 用的 host | 同上 | 同上 |
| 9 | `pbaccess` `ret:10401` 语义 | 无文档 | 构造合法 cgi 再对比 |

---

## 15. 复现命令

```powershell
# 1) 反汇编（已做，产物 temp/reverse/smali/smali27/）
java -jar D:\NET\ai\media-service\temp\tools_bin\baksmali.jar d D:/NET/ai/media-service/temp/reverse/dex/_x\classes27.dex -o D:\NET\ai\media-service\smali27

# 2) 校验 ilink 只在 classes27 且无外部引用（脚本 temp/reverse/scripts/_re/scan_ilink.py）
python D:/NET/ai/media-service/temp/reverse/scripts/_re\scan_ilink.py

# 3) 跑本模块：出码尝试 + 匿名探测 + 编解码自证
cd D:\NET\ai\media-service\replica\server
$env:PYTHONIOENCODING="utf-8"
python ilink_qr.py

# 4) 只跑编解码/状态机（不联网）
python -c "import ilink_qr,asyncio,json;print(json.dumps(asyncio.run(ilink_qr.poll('x')),ensure_ascii=False,indent=1))"
```

---

## 16. 一句话交付

* **应用层协议**：已 100% 还原（7 个消息 26 个字段 + 5 值状态机 + 6 个回调 + 全枚举），可直接落库、可直接解码真机返回的 pb。
* **传输层**：不可还原 —— ilink 是 native mars 长连接，`libilink2.so` 不在任何交付包里，
  且该 SDK 在本包内**无调用方（死代码）**。代码里对应位置显式返回 `NOT_IMPLEMENTED` 并附证据。
* **下一步性价比最高的两条**：①反 `classes10/13/16` 里的 `vbpbservice` 找 `GetWXTicketModel` + host；
  ②直接打 `/com.tencent.spp_rpc.bazel.RpcLogin/GetTicket`。

> ⚠️ 上面这句是**第一轮**的结论。第二轮已经把 ①② 都做完了（并推翻了 ② 的方向）——
> 请直接看 **§17 App 域账号 RPC** / **§18 微信扫码** / **§19 QQ 扫码**（本文档现在的正文）。

---
---

# 第二轮：三条链路的最终结论（§17–§19）

| 通道 | 能否纯服务端实现 | 卡点 | 代码 |
|---|---|---|---|
| **§17 App 域账号 RPC**（`anywhere_door.Account/Login`） | 传输已通，业务被 platform 元数据挡住 | trpc 封包的 `platform`（不是 header、不是 body 字段） | `replica/server/applogin.py::account_login` |
| **§17b `RpcLogin/GetTicket`** | ❌ 明文 pb 走不通 | 网关只收 **TRPC 二进制（magic 0x0930）** | `applogin.py::get_ticket` |
| **§18 微信扫码** | ❌ 需要 signature（=需 appsecret，或走服务端 `GetJsSignature`） | `open.weixin.qq.com/connect/sdk/qrconnect` 强制校验 signature | `applogin.py::wx_qr_start / wx_qr_poll` |
| **§19 QQ 扫码** | ⚠️ 拿到的是 `access_token+openid`（**不需要 appsecret**），但出码要 `sign` | `m_authorize` 的 `sign=n.b(ctx,time)` | `applogin.py::qq_authorize_url` |

**直接回答"是否需要 appsecret"**：
* **QQ 扫码：不需要。** `response_type=token`（`AuthAgent.smali:1267`）——授权完成后 `access_token`+`openid`
  直接回 `auth://tauth.qq.com/`，**没有 code→token 的换取环节**，所以不需要 client_secret。
  代价是出码 URL 需要一个 `sign`（`AuthAgent.smali:1243`，`openSDK` 的 `n.b(ctx,time)`），
  这个 sign 依赖 App 签名+包名，属于"设备侧防伪"，不是 appsecret。
* **微信扫码：需要。** `sdk/qrconnect` 直接返回 `{"errcode":-11,"errmsg":"signature mismatch"}`（实测），
  WeChat 的 `signature` 只能由 appsecret 算出；App 自己也不持有 secret，它去问自家服务端
  `com.tencent.spp_rpc.bazel.RpcLogin/GetJsSignature`（`temp/reverse/smali/smali5new/.../spp_rpc/bazel/GetJsSignature{Req,Response}.smali`）
  要签名 —— 所以对我们等价于"需要 appsecret"。

---

## 17. App 域账号 RPC（`anywhere_door` / `spp_rpc`）

### 17.1 host 是怎么定的（回答"常量 / 配置 / GRS / getCGIPrefix"）

**都不是 GRS，是写死的 DNS 候选列表 + 运行时选优。**

```text
temp/reverse/smali/smali5new/com/tencent/qqlive/kmm/vbpbservice/impl/internal/VBDnsManager.smali:54-89
    const-string/jumbo v1, "a.video.qq.com"          <-- 默认（VBPBTask.smali:1373 也用它）
    const-string/jumbo v2, "acc.qq.com"
    const-string/jumbo v3, "i.video.qq.com"
    const-string/jumbo v4, "iacc.qq.com"
    const-string/jumbo v5, "acc.rec.qq.com"
    const-string/jumbo v6, "page-acc.video.qq.com"
    const-string/jumbo v7, "live-acc.video.qq.com"
    const-string/jumbo v8, "film.video.qq.com"
    filled-new-array/range {v1 .. v8} -> CollectionsKt.arrayListOf(...) -> static f
```

* 这 8 个是**候选域名**（`VBDnsManager.f` 是 `ArrayList<String>`），运行时会做 HTTPDNS 选优/重试
  （`x.smali:2005` 用 `https://119.29.29.99/d?dn=` 这个 DNSPod 接口，
   `b0.smali:1224` 用 `https://disp-qryapi.3g.qq.com/v1/dispatch` 做调度）。
* URL 拼装：`AndroidTransportImpl.smali:14940-15006`
  `("https://" | "http://") + VBPBRequestConfig.f()(host)`；path 由调用方给（`LoginPBRequest`）。
* 没有任何 `getCGIPrefix()`；前缀就是空 —— path 直接是 `/com.tencent.spp_rpc...` 或 `/trpc...`。

### 17.2 两条 RPC 的完整形态

| | `GetTicket` | `Account/Login` |
|---|---|---|
| path | `/com.tencent.spp_rpc.bazel.RpcLogin/GetTicket`（`LoginPBRequest.smali:69`） | `/trpc.anywhere_door.account.Account/Login`（`:91`） |
| 封装 | **TRPC 二进制**（magic 0x0930 + 变长头 + pb） | **明文 pb**（`application/pb`） |
| 可用 host | `page-acc.video.qq.com` / `live-acc.video.qq.com` / `acc.rec.qq.com` | `pbaccess.video.qq.com` ✅（`a.video.qq.com` = 404） |
| 实测结果 | 见 17.4 | 见 17.3 |
| body 结构 | `GetTicketRequest{1 user_type(UserType), 2 appId(string)}` | KMM `LoginRequest`（见 17.5） |

**必需的请求头**（缺了直接 `{"ret":20607}`，实测复现 lead 的结论）：

```http
Origin: https://v.qq.com
Referer: https://v.qq.com/
Content-Type: application/pb          <-- 关键！octet-stream 会被 codec 拒
Accept: */*
```

> `Content-Type` 实测对照（同一个 body、同一个 URL）：
> `application/octet-stream` → `trpc-func-ret: 1 / service codec Unmarshal: body type invalid`
> `application/pb`、`application/x-protobuf`、`application/protobuf`、`application/trpc`、`application/grpc`、`text/plain`
> → 全部**通过 codec**，进入业务层（`1100006 unknown platform: 0`）。
> App 自己的 `VBTransportContentType` 里只有 `application/json` 与 `application/octet-stream`，
> 说明 App 走的不是这条透明通道（它走 TRPC 封包，见 17.4）。

### 17.3 `Account/Login` 实测（逐条错误码）

请求（匿名，空 code）：

```http
POST /trpc.anywhere_door.account.Account/Login HTTP/1.1
Host: pbaccess.video.qq.com
Origin: https://v.qq.com
Referer: https://v.qq.com/
Content-Type: application/pb
Accept: */*

body(42B) hex: 0801121c08011218080212127778636139343262626666323265306535311a002a080a0012001a002200
```

body 解出来就是：`login_type=1(THIRD)` + `third_login_request{third_login_type=1(OAUTH),
oauth_request{third_type=2(WX), app_id="wxca942bbff22e0e51", code=""}}` + 空 `sign_info`。

响应（HTTP 200，0 字节 body）：

| 头 | 值 |
|---|---|
| `trpc-func-ret` | `1100006` |
| `trpc-error-msg` | `unknown platform: 0` |
| `trpc-trans-info` | `{"access_report":"<base64: {\"service_name\":\"trpc.access.video_access_http.http_transparent\"}>"}` |

逐条错误码表（同 URL、同头，只改一处）：

| 变量 | `trpc-ret` | `trpc-func-ret` | `trpc-error-msg` | 说明 |
|---|---|---|---|---|
| Content-Type=octet-stream | 1 | 1 | `service codec Unmarshal: body type invalid` | codec 层就拒 |
| Content-Type=application/pb（WX 空 code） | – | 1100006 | `unknown platform: 0` | 业务层，缺 platform |
| Content-Type=application/pb（QQ 空 code） | – | 1100006 | `unknown platform: 0` | 同上，**body 内容无关** |
| 空 body | – | 1100006 | `unknown platform: 0` | 同上 |
| 去掉 Origin/Referer | 20607 | – | – | 返回 `{"ret":20607,"msg":"unknow error."}` |
| `Account/Refresh` 空 body | – | 1100006 | `登录态异常，请重新登录` | **服务确实在**，只是没登录态 |

> 结论：`anywhere_door.Account` 这条链路**从传输到 codec 全对**，唯一缺的是 `platform`。
> 已排除它在 HTTP header 里 —— 穷举 17 个候选头名（`X-Platform` / `x-platform` / `Platform` /
> `platform` / `Q-Plat` / `QQLive-Platform` / `X-QQlive-Platform` / `Trpc-Platform` / `trpc-platform` /
> `X-Video-Platform` / `X-Client-Platform` / `X-Plat-Type` / `X-App-Platform` / `X-Forwarded-Platform` /
> `X-Origin-Platform` / `User-Agent` / `Q-UA`）**报错一字不变** ⇒ platform 在 TRPC 封包的 trans-info map 里。

### 17.4 `GetTicket` 实测：明文 pb 一定失败，网关要 TRPC 二进制

| host | 明文 pb（`application/pb`）结果 |
|---|---|
| `pbaccess.video.qq.com` | 200 `{"ret":10401,"msg":"unknow error."}`，`trpc-ret: 10401`，trans-info 服务名 `trpc.access.video_access_http.http_transparent` ⇒ **该 cgi 不在这台** |
| `a.video.qq.com` / `i.video.qq.com` | 404 `stgw` |
| `acc.qq.com` / `iacc.qq.com` / `film.video.qq.com` | 400（0 字节） |
| **`page-acc.video.qq.com`** | **200，TRPC 二进制回包** |
| **`live-acc.video.qq.com`** | **200，TRPC 二进制回包** |
| **`acc.rec.qq.com`** | **200，TRPC 错误包（原文见下）** |

`page-acc.video.qq.com` 的真实回包（102B，含网关自己塞的 `qqlive_rsp_head`）：

```text
hex: 0930 000000000066 0056 00000000 0000 2001
     4223 0a0f 71716c6976655f7273705f68656164 ("qqlive_rsp_head") 1210 4a0e 18cd90c2e7a134 20cd90c2e7a134
     4212 0a0e 757365725f617265615f636f6465 ("user_area_code") 1200
     4219 0a07 757365725f6970 ("user_ip") 120e "27.217.162.246"
```

`acc.rec.qq.com` 把"你为什么错"直接写出来了（388B，截断）：

```text
0930 ... 2001 32ef02 "service codec Decode: read framer head magic 2050 != 2352,
not match for the first two bytes of the TRPC packet, the expected trpc protocol is not detected;
received bytes are 2050 (hex: 0x802, ASCII: '\x08\x02') ..."
```

`0x0930 = 2352` = **TRPC 协议 magic**；`0x0802 = 2050` 就是我们 protobuf 的首两字节（`08 02` = `user_type=2`）。
⇒ 想拿 ticket，必须实现 TRPC 二进制封包（magic + 头部 + 代码里那套 trans-info），这是下一步唯一的活。

### 17.5 消息字段表（`com.tencent.spp_rpc.bazel.*`，wire ProtoAdapter 直读）

| 消息 | 字段 |
|---|---|
| `GetTicketRequest` | 1 `user_type`(UserType), 2 `appId`(string) |
| `GetTicketResponse` | 1 `err_code`, 2 `err_msg`, 3 `ticket`, 4 `ticket_expire_time` |
| `LoginRequest` | 1 `is_user_initiative`(bool), 2 `login_token`(repeated CurLoginToken), 3 `use_video_server_token`, 4 `user_quick_login`, 5 `sign_info`(SignInfo) |
| `LoginResponse` | 1 `err_code`, 2 `err_msg`, 3 `user_info`, 4 `token_info`, 5 `video_token`, 6 `extend_data`(map), 7 `vu_server_token` |
| `CurLoginToken` | 1 `token_key_type`(TokenKeyType), 2 `token_appid`, 3 `token_uin`, 4 `tokenid`, 5 `token_value`, 6 `token_code`, 7 `refresh_value` |
| `TokenInfo` | 1 `openid`, 2 `access_token`, 3 `refresh_token`, 4 `access_token_expire_time` |
| `VideoToken` | 1 `video_userid`(int64), 2 `video_sessionkey`, 3 `expire_time` |
| `SignInfo` | 1 `q36`, 2 `h38`, 3 `original_data`, 4 `sign` |
| `GetJsSignatureReq` | 1 `otype`, 2 `appid`, 3 `url`, 4 `callback_func` |
| `GetJsSignatureResponse` | 1 `err_code`, 2 `err_msg`, 3 `ramdon_str`, 4 `signature`, 5 `timestamp` |
| `UserType` | 0 UNSPECIFIED / 1 QQ / 2 WECHAT |
| `RefreshSource` | 0 NORMAL / 1 QUICK_LOGIN / 2 CHECK_TOKEN_STATE |

KMM 侧（`com.tencent.video.login.kmm.*`，classes18，wire-kmm）：

| 消息 | 字段 |
|---|---|
| `LoginRequest` | 1 `login_type`(LoginType), 2 `third_login_request`, 3 `phone_login_request`, 4 `fvip_login_request`, 5 `sign_info`, 6 `extra_info` |
| `ThirdLoginRequest` | 1 `third_login_type`(ThirdLoginType), 2 `oauth_request` |
| `ThirdOauthLoginInfo` | 1 `third_type`(ThirdType), 2 `app_id`, 3 `code` ← **扫码拿到的东西放这里** |
| `LoginResponse` | 1 `vuid`(int64), 2 `vusession`, 3 `vusession_expire_timestamp`, 4 `vurefresh`, 5 `third_info`, 6 `user_info`, 7 `fvip_info`, 8 `extra_info` |
| `ThirdInfo` | 1 `third_type`, 2 `app_id`, 3 `open_id`, 4 `access_token`, 5 `refresh_token` |
| `PhoneLoginExtraInfo` | 1 `qq_app_id`, 2 `wx_app_id` ← 两个 appid 的落点 |
| 枚举 | `LoginType{0 UNDEFINED,1 THIRD,2 PHONE,3 FVIP}`、`ThirdLoginType{0,1 OAUTH}`、`ThirdType{1 QQ,2 WX}` |

**重要更正**：任务里说的 `token_key_type=24 WX_CODE` 是错的。`TokenKeyType` 实测（`spp_rpc/bazel/TokenKeyType.smali` `<clinit>` 逐条）：

```text
0 UNSPECIFIED, 1 QQ_STRONG, 7 QQ_WEAK, 8 QQ_VASKEY, 9 VUID, 10 QQ_HULIAN, 11 QQ_CODE,
12 QQTINY, 13 QQ_APPLET, 21 QQ_FAKE_STRONG, 27 QQ_FAKE_WEAK, 34 PHONE_CODE, 35 PHONE_NUMBER,
50 321KEY, 100 WX_TOKEN, 101 WX_CODE, 102 TV_TOKEN, 103 OPEN_TOKEN, 104 TEL_PHONE,
105 WX_OTHER_TOKEN, 106 OM_TOKEN, 107 BROWSER_TOKEN, 108 HUAWEI_TOKEN, 109 RTX_TOKEN,
110 VIDEO_PHONE, 111 VIDEO_SAFE, 112 UIN_OPENID, 113 UIN_WT_OPENID, 114 WX_CODE_CAR,
115 VIDEO_SERVER_TOKEN, 116 SIG_TOKEN, 117 PHONE_REFRESH_TOKEN, 120 SELF_CHECKING_TOKEN
```

⇒ **`WX_CODE = 101`**、`QQ_CODE = 11`、`WX_TOKEN = 100`、`OPEN_TOKEN = 103`。

---

## 18. 微信扫码（WXQRCode）

### 18.1 两条都在包里，先分清

| 实现 | 位置 | 出码方式 | 是否需要 signature |
|---|---|---|---|
| **A. App 自己的扫码登录页** | `temp/reverse/smali/smali7/.../loginservice/WXQRCodeActivity.smali` | 服务端 PB 出票（`GetWXTicketModel`） | 不需要（走自家 RPC） |
| **B. 微信 OpenSDK 的"无微信设备扫码"** | `temp/reverse/smali/smali29/com/tencent/mm/opensdk/diffdev/a/{a,b,c}.smali` | `open.weixin.qq.com/connect/sdk/qrconnect` | **需要** |

### 18.2 A：App 自己的扫码页（`WXQRCodeActivity`）

* appid 来源：`WXQRCodeActivity.smali:2430 → IVBWXLoginConfig.getLoginAppID()`
  → 实现 `loginbusiness/o$e.smali:50 → IVBLoginBusinessConfigService.getWXAppId()`
  → 该接口的实现类**不在已反的 6 个 dex 里**（未确认到那 1 行），
  但全 App 唯一的微信 appid 明文是 **`wxca942bbff22e0e51`**
  （`temp/reverse/smali/smali8/.../nowlive/LiveSDKInfoProviderImpl.smali:1901`，且出现在 10 个 dex 的字符串池）。
* 取票：`temp/reverse/smali/smali7/.../loginservice/f.smali:1065,1313 → "GetWXTicketModel"`（PB Model 类名动态加载，
  定义不在 dex7；日志串 `requestTicket:` / `onGetTicketSuccess, ticket: ` / ` expireTime:` /
  `wx ticket route error` 都在 `f.smali`）。
* 状态回调（`WXQRCodeActivity$a$a.smali`）：`onWXQRCodeLoginStart` /
  `onWXQRCodeLoginGetQRCode` / `onWXQRCodeLoginScanned` / `onWXQRCodeLoginFinish` / `onWXQRCodeLoginCancel`。
* 扫码成功后进 `LoginRequestHandler` → `LoginPBRequest` 的
  `Account/Login`（body 就是 17.3 那个结构，`third_type=2`、`code=`微信 code`）。

### 18.3 B：微信官方扫码（可实测，已实测到签名墙）

```text
出码：GET https://open.weixin.qq.com/connect/sdk/qrconnect
          ?appid=%s&noncestr=%s&timestamp=%s&scope=%s&signature=%s
      temp/reverse/smali/smali29/.../diffdev/a/b.smali（模板 + 5 个入参，成功时回调 qrcode 图片 buffer + uuid）

轮询：GET https://long.open.weixin.qq.com/connect/l/qrconnect?f=json&uuid=%s[&last=%s]
      temp/reverse/smali/smali29/.../diffdev/a/c.smali（解析 wx_errcode / wx_code）
```

**实测（匿名，`appid=wxca942bbff22e0e51`、signature 留空）：**

| 变量 | 响应 |
|---|---|
| `scope=snsapi_login` | `{"errcode":-2,"errmsg":"invalid scope or bad scope"}` |
| **`scope=snsapi_userinfo`** | **`{"errcode":-11,"errmsg":"signature mismatch"}`** ← 正确的 scope + 签名墙 |
| `scope=snsapi_base` | `{"errcode":-2,"errmsg":"invalid scope or bad scope"}` |
| 轮询假 uuid（带/不带 `last`） | HTTP 400，0 字节 ⇒ 必须有真实 uuid 才会返回 `wx_errcode` |

**状态映射**（`c.smali:993-999` 的 packed-switch，基址 `0x192=402`）：

| wx_errcode | SDK 语义 | 本项目 state | 与 App 回调对应 |
|---|---|---|---|
| 408 (0x198) | OK，继续轮询（未扫） | `pending` | `onWXQRCodeLoginGetQRCode` 之后仍在等 |
| 404 (0x194) | OK，继续轮询（已扫） | `scanned` | `onWXQRCodeLoginScanned` |
| **405 (0x195)** | **OK + 读 `wx_code`** | **`confirmed`** | `onWXQRCodeLoginFinish` |
| 403 (0x193) | Cancel | `canceled` | `onWXQRCodeLoginCancel` |
| 402 (0x192) | Timeout | `expired` | （超时） |
| 500 (0x1f4) | NormalErr | `error` | — |

**是否需要 appsecret**：**需要**。`signature = f(appid, noncestr, timestamp, scope, appsecret)`，
本地无法自算；App 自己也没有 secret —— 它调自家服务端
`RpcLogin/GetJsSignature`（`GetJsSignatureReq{otype,appid,url,callback_func}` →
`GetJsSignatureResponse{err_code,err_msg,ramdon_str,signature,timestamp}`）拿签名。
⇒ 纯服务端复刻这条路，必须先打通 §17（因为 `GetJsSignature` 也在 `RpcLogin` 服务里，同样吃 TRPC 封包）。

---

## 19. QQ 扫码（QQ 互联 open SDK）

### 19.1 触发点与 appid

* `KEY_FORCE_QR_LOGIN`：`temp/reverse/smali/smali7/.../loginservice/QQOpenLogin.smali:981`（业务侧塞 extra）。
* 消费点：`temp/reverse/smali/smali27/com/tencent/connect/auth/AuthAgent.smali:2884`
  `needForceQrLogin = intent.getBooleanExtra("KEY_FORCE_QR_LOGIN", false)`；
  `:2927` 还有 `toWebLogin = C_LoginWeb` 开关；`:2992` 二者任一为真 → 走 WebView/扫码分支。
* appid 链：`QQOpenLogin` → `IVBQQLoginConfig.getLoginAppID()`
  → `loginbusiness/o$d.smali:50 → IVBLoginBusinessConfigService.getQQAppId():J`
  → `loginbusiness/VBLoginBusinessService.smali:2333 → VBLogin.I()`
  → `vblogin/VBLogin.smali:2218 → vblogin/d$a.F() → loginservice/d1.a().b().getLoginAppID()`
  → 该 provider 由 App 侧注册，**实现类未定位** ⇒ **QQ appid 未确认**。
  字符串池里唯一形似 `110xxxxxxx` 且同包的候选是 `1104466820`，
  但它只出现在 `temp/reverse/smali/smali3/.../kmm/newprfloat/debug/l1.smali:3194,3517`（debug 面板）→ 只能算**弱证据**。

### 19.2 授权 URL 模板（就是 QR 分支）

```text
https://openmobile.qq.com/oauth2.0/m_authorize?
    client_id=<QQ appid>          (AuthAgent.smali:1152)
    pf=openmobile_android         (:1205；OEM 时是 desktop_m_qq-<channel>-android-...)
    sign=<n.b(context, time)>     (:1243 / :1226)
    time=<秒级时间戳>              (:1248)
    display=mobile                (:1253)
    response_type=token           (:1267)   <-- 直接要 token
    redirect_uri=auth://tauth.qq.com/  (:1274)
    cancel_display=1, switch=1, compat_v=1 (:1281-1291)
    style=qr                      (:1298，needForceQrLogin 为真时)  <-- 扫码样式
    show_download_ui=<bool>       (:1350)
    [uin=<已有账号>]               (:1339)
```

**不是** `graph.qq.com/oauth2.0/show?...`，**也不是** `ptlogin2/ptqrshow`（这两个串在全 APK 里 0 次）。

### 19.3 扫码后拿到什么票

* `onComplete` 里解析的字段（`temp/reverse/smali/smali7/.../QQOpenLogin.smali` 的字符串）：
  **`access_token` / `expires_in` / `openid`**。
* 为什么能拿到 token 而不是 code：`response_type=token`。
* 全 APK 搜 `oauth2.0/token` —— **0 命中**（只有 `oauth2.0/m_me`、`oauth2.0/me`、`oauth2.0/m_authorize`、
  `oauth2.0/m_jump_by_version`）；搜 `client_secret` 只有 1 处，是 Dropbox SDK 的 `/client/client_secret` 路径，
  与登录无关；`p_skey` / `ptqrshow` / `oauth2.0/show` 全部 0 命中
  ⇒ **App 从不做 code→token 换取，因此不需要 appsecret**。
* 也没有 `skey/p_skey`：`skey` 是网页域的东西，QQ 互联 SDK 这条路不产生它。

### 19.4 拿到票之后往哪打

```
access_token + openid
   → KMM LoginRequest{ login_type=1(THIRD),
                        third_login_request{ third_login_type=1(OAUTH),
                          oauth_request{ third_type=1(QQ), app_id=<QQ appid>, code=<access_token> } } }
   → POST https://pbaccess.video.qq.com/trpc.anywhere_door.account.Account/Login
   → LoginResponse{ vuid, vusession, vusession_expire_timestamp, vurefresh,
                    third_info{open_id, access_token, refresh_token}, user_info, fvip_info }
```

> 注意：`ThirdOauthLoginInfo.code` 这个字段对微信是 code、对 QQ 是 access_token ——
> 字段名虽叫 code，语义由 `third_type` 决定（实测 QQ 分支同样进 `Account/Login`）。

### 19.5 实测（无 sign）

`GET <上面的 m_authorize URL，sign 留空>` → **HTTP 200，2362 字节 HTML**，但那只是一个
**iframe 外壳**（body 内 `svg/iframe`，无 `qrcode` / `二维码` / `img` 字样，`login` 出现 3 次）。
真正的二维码由壳里 JS 去拉（URL 不在静态 HTML 里）→ **出码内容未确认**。
`display=pc&style=qr` 变体同样只返回 2311 字节外壳。

⇒ QQ 扫码当前卡点：`sign = com.tencent.open.utils.n.b(Context, time)`（`AuthAgent.smali:1239`），
它依赖 **App 包名 + 签名证书**（QQ 开放平台的白名单校验）。

**第三轮已把 sign 算法完全还原（纯 Java，非 native）**，见 `docs/15` §6：

```text
sign = md5hex( pkgName + "_" + md5hex(certDER) + "_" + time )
       certDER = PackageManager.getPackageInfo(pkg,0x40).signatures[0].toByteArray()
       temp/reverse/smali/smali29/com/tencent/open/utils/n.smali:1315-1456（getSignValidString）
```

代码：`replica/server/applogin.py::qq_sign()`。
**但本 APK 的签名是 `META-INF/TESTKEY.RSA`（Android 测试证书）**，
算出的 sign 过不了 graph.qq.com 对真实 appid 的「包名+证书」校验 ⇒ 需要官方签名 APK 才能用。

---

## 20. 三个通道的"能不能纯服务端做"总结

| | 出码 | 扫码→票据 | 换视频侧票据 | appsecret | 结论 |
|---|---|---|---|---|---|
| QQ 扫码 | 需 `sign`（包名+签名） | 直接给 `access_token`+`openid` | `Account/Login`（卡 platform） | **不需要** | 差 `sign` 与 platform |
| 微信扫码（官方） | 需 `signature`（appsecret 或 `GetJsSignature`） | 给 `code` | `Account/Login`（卡 platform） | **需要** | 差 signature 与 platform |
| 微信扫码（App 内 `GetWXTicketModel`） | 自家 PB（未定位 Model 定义） | 给 ticket | `GetTicket`（卡 TRPC 封包） | 不需要 | 差 TRPC 封包 |
| ilink（§1–§16） | native | — | — | — | **死路**（无 .so） |

**唯一的公共咽喉 = TRPC 二进制封包 + `platform` 元数据**。把 §17.4 那个 `0x0930` 包实现出来，
`GetTicket` / `GetJsSignature` / `Account/Login` 会一起通 —— 这是下一步唯一值得做的事。

> **第三轮进展：这个包已经实现了** → `replica/server/trpc_frame.py` + **`docs/15_TRPC二进制封包还原.md`**。
> 帧结构已逐字节对齐（`acc.rec` 能解析并回 `ResponseProtocol`，还回显了我们发的 `platform`），
> 现在的卡点变成两件「配置侧」的事：①`anywhere_door.Account` 到底挂在哪个 TRPC 网关（8 个候选已排除）；
> ②`platform` 的取值（`video_platform` 是强候选）。协议侧不再是阻碍。

---

## 21. 复现命令（第二轮）

```powershell
cd D:\NET\ai\media-service\replica\server
$env:PYTHONIOENCODING="utf-8"

# 全量：GetTicket / Account Login(QQ+WX) / Refresh / 微信出码 / 微信轮询 / QQ URL
python applogin.py

# 单独跑某一路
python -c "import asyncio,applogin,json;print(json.dumps(asyncio.run(applogin.account_login()),ensure_ascii=False,indent=1))"

# 原始探测矩阵（含 13 个用例的完整请求头/body hex/响应头）
python D:/NET/ai/media-service/temp/reverse/scripts/_re\probe_rpc2.py
python D:/NET/ai/media-service/temp/reverse/scripts/_re\probe_rpc3.py      # Content-Type 与 host 的对照
python D:/NET/ai/media-service/temp/reverse/scripts/_re\probe_platform.py  # 17 个 platform header 穷举
```

证据 JSON：`temp/evidence/_evidence/rpc_probe.json`、`temp/evidence/_evidence/rpc_probe3.json`、
`temp/evidence/_evidence/rpc_platform_fuzz.json`、`temp/evidence/_evidence/ticket_gateways.json`。
