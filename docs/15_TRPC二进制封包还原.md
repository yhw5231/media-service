# 15 · TRPC 二进制封包还原（腾讯视频手机版）

> 目标：`com.tencent.qqlive` **9.04.80.32490**（`F:\浏览器下载\APK\腾讯视频-手机.apk`）
> 反汇编：`smali5new`(classes5) `smali18`(classes18) `smali7`(classes7) `smali29`(classes29)
> 实现：`replica/server/trpc_frame.py`（`pack_request` / `pack_response` / `unpack`）
> 约束：只读分析 + 匿名探针（空票/假票），**未登录任何账号、未使用任何真实票据**。

---

## 0. 结论先行

| 问题 | 结论 | 证据 |
|---|---|---|
| TRPC 帧结构是否还原 | **是，逐字节确认**（16 字节头 + pb payload，大端） | `l0.smali:94-198 / 306-314 / 507-687 / 875+` |
| Python framer 是否可用 | **可用**：生成的帧被 `acc.rec.qq.com` / `page-acc` / `live-acc` 正常解析，并回 `ResponseProtocol` | §4 实测 |
| trans-info 编码 | **protobuf map<string,bytes>**（`RequestProtocol.trans_info` tag 9 / `ResponseProtocol` tag 8），**不是** `k=v;` 拼接 | `proto_dump` + §4 |
| `unknown platform: 0` 是否消失 | **没有**。platform 不在 HTTP 头/query/trans-info 头里；pbaccess 的透明网关会重建 trpc 包并丢掉客户端 trans-info | §5 穷举 |
| 路由到 `anywhere_door` 的 TRPC 网关 | **未找到**（8 个候选域名全试）：`acc.rec`→10406「interface config not exist」；`page-acc`/`live-acc`→10401；`a/i.video.qq.com`→404；`acc/iacc/film`→400 | §4.3 |
| QQ `sign` 是否可算 | **算法已完全还原（纯 Java，无 native）**：`md5hex(pkg + "_" + md5hex(certDER) + "_" + time)`；但本 APK 用 **TESTKEY** 签名，算出的 sign 对真实 appid 无效 | §6 |

**一句话**：帧本身已经打通（网关认我们的包、并回包），卡在「哪个网关服务 `anywhere_door`」+「platform 从哪来」这两件**配置侧**的事，不再是协议侧。

---

## 1. 帧结构（16 字节头 + payload）

打包/解包都在 Java 层：`com/tencent/qqlive/kmm/vbpbservice/impl/internal/l0.smali`
（类内日志 tag `NXNetwork_PBFramePackage`，`package/unpackage pb frame`）。

### 1.1 头（大端，固定 16 字节）

| 偏移 | 长度 | 字段 | 取值 | smali |
|---|---|---|---|---|
| +0 | 2 | `magic` | `0x0930`(2352) — `parseShort("930", 16)` | `l0.smali:134-147` |
| +2 | 1 | `version` | 0 | `l0.smali:152-155` |
| +3 | 1 | `type` | 0 | `l0.smali:157-160` |
| +4 | 4 | `totalLen` | payloadLen + 16 | `l0.smali:165`、`b(I)`:310 |
| +8 | 2 | `payloadLen` | = `RequestProtocol` 的长度（见 §1.3） | `l0.smali:170` |
| +10 | 2 | reserved | 0 | `l0.smali:175` |
| +12 | 4 | reserved | 0（响应侧偶尔非 0，例如 acc.rec 的 `0x00000100`） | `l0.smali:180` |

```smali
# l0.smali:94-198  a(S payloadLen, I totalLen)[B
writeShort(Short.parseShort("930", 16))   # +0 magic
writeByte(0)                              # +2
writeByte(0)                              # +3
writeInt(totalLen)                        # +4
writeShort(payloadLen)                    # +8
writeShort(0)                             # +10
writeInt(0)                               # +12
```

### 1.2 正文 = `payloadLen` 字节的 protobuf + 业务 body

```smali
# r0.smali:2226-2276  k(RequestProtocol p, byte[] body)[B
protoBytes = p.encode()          # RequestProtocol
this.g = protoBytes.length       # :2259  iput -> 头部 +8 就是它
frame    = n0.j(protoBytes, body)# 两段直接拼接
# l0.smali:507-617  f(header, body, totalLen) = writeBytes(header); writeBytes(body)
```

`l0.smali:875+`（unpack）读法：
`readShort()==2352` → `readByte()`×2 → `readInt()`(totalLen) → `readShort()`(payloadLen)
→ `readShort()`/`readInt()`(丢弃) → `position(16)` → `readByteArray(totalLen-16)`。

### 1.3 消息定义（wire 生成，classes18.dex）

```protobuf
message RequestProtocol {          // com.tencent.trpc.proto.standard.common.vbpb.RequestProtocol
  int32 version = 1;  int32 call_type = 2;  uint32 request_id = 3;  uint32 timeout = 4;
  bytes caller = 5;   bytes callee = 6;     bytes func = 7;         int32 message_type = 8;
  map<string, bytes> trans_info = 9;        int32 content_type = 10; int32 content_encoding = 11;
}
message ResponseProtocol {         // 同目录 ResponseProtocol
  int32 version = 1;  int32 call_type = 2;  uint32 request_id = 3;
  int32 ret = 4;      int32 func_ret = 5;   bytes error_msg = 6;  int32 message_type = 7;
  map<string, bytes> trans_info = 8;        int32 content_type = 9; int32 content_encoding = 10;
}
```

字段号来自 `tools/proto_dump.py smali18 com/tencent/trpc/proto/standard/common`
（`RequestProtocol$ProtoAdapter_RequestProtocol.smali` 的 `encodeWithTag` 调用）。

### 1.4 枚举（`.../standard/common/*.smali` `<clinit>`）

| 枚举 | 取值 |
|---|---|
| `TrpcProtoVersion` | `TRPC_PROTO_V1 = 0` |
| `TrpcCallType` | `UNARY=0, ONEWAY=1, CLIENT_STREAM=2, SERVER_STREAM=3, BIDI=4` |
| `TrpcMessageType` | `DEFAULT=0, DYEING=1, TRACE=2, MULTI_ENV=4` |
| `TrpcContentEncodeType` | `PROTO=0, JCE=1, JSON=2, FLATBUFFER=3, NOOP=4` |
| `TrpcCompressType` | `DEFAULT=0, GZIP=1, SNAPPY=2` |
| `TrpcRetCode` | `SUCCESS=0, SERVER_DECODE_ERR=1, SERVER_ENCODE_ERR=2, SERVER_NOSERVICE_ERR=3, SERVER_NOFUNC_ERR=4, …` |
| `TrpcDataFrameType` | `UNARY_FRAME=0, STREAM_FRAME=1` |

**没有 CRC / 没有加密**：`l0` 全文只有 magic/length 校验和 3 个错误码
（`-0x354` magic 错、`-0x35e` 长度越界、另一处解析错），**没有任何 checksum/加密调用**。

---

## 2. trans-info：protobuf map，不是 `k=v` 拼接

* 编码：`map<string, bytes>` → 每条 `0x42(tag8) + len + [0x0a len key][0x12 len value]`。
* 实测：真网关回包就是这种结构，`unpack()` 已能解析：

```text
42 23 0a 0f "qqlive_rsp_head" 12 10 4a 0e 18 .. .. .. .. 20 .. .. .. ..
42 12 0a 0e "user_area_code" 12 00
42 19 0a 07 "user_ip"        12 0e "27.217.162.246"
```

### 2.1 已知 key 表

| key | 方向 | 出处 |
|---|---|---|
| `qqlive_rsp_head` | 响应 | `r0.smali:121` |
| `user_area_code` | 响应（实测值 `156037370600`） | `VBPBTask.smali:10538` |
| `user_ip` | 响应（实测 `27.217.162.246`） | 实测 |
| `access_report` | 响应，值是一段 JSON/`service_name` | 实测 |
| `platform` / `video_platform` | 请求 | `z0.smali:629`（`"platform"`）；`temp/reverse/smali/smali7/.../loginservice/y3.smali:725`（`";video_platform="`） |
| `app_ver` / `video_appid` / `vdevice_qimei36` / `captcha_ticket` / `captcha_code` | 请求 | `temp/reverse/smali/smali7/.../loginservice/y3.smali:668-780`（App 把这些拼成 `k=v;` 串，逐项对应 trans-info 条目） |
| `trpc-canary` | 请求 | `r0.smali:3702`（`"transInfo trpc-canary: "`） |

> `y3.smali:655-790` 里那段 `captcha_ticket=..;captcha_code=..;vdevice_qimei36=..;video_platform=..;app_ver=..;video_appid=..`
> 是 **App 侧拼给自己的元信息串**，对应 trans-info 的 6 个 key，不是 TRPC 协议本身的编码格式。

---

## 3. 实测一：帧被网关正常解析（**framer 打通**）

```text
POST https://acc.rec.qq.com/trpc.anywhere_door.account.Account/Login
Origin: https://v.qq.com   Referer: https://v.qq.com/   Content-Type: application/pb

req(帧) hex: 0930 0000 000000d2 009a 0000 00000000
             0800 1000 18c3a1d5b5 20b817 2a15747270632e…   ← RequestProtocol
resp hex   : 0930 0000 000000e2 00c6 0000 00000000
             2886 05 32a2 01 "get request config err||type:framework, code:10406,
                               msg:interface config not exist" 4216 …(trans_info)
```

`unpack()` 解出：

```json
{"ret": 10406,
 "error_msg": "get request config err||type:framework, code:10406, msg:interface config not exist",
 "trans_info": {"user_ip": "27.217.162.246", "user_area_code": "156037370600",
                "platform": "10201", "video_platform": "10201",
                "qqlive_rsp_head": "...", "access_report": "{\"service_name\":\"trpc.access..."}}
```

**关键点：网关把我们发的 `platform`/`video_platform` 原样回显了** ⇒ 帧结构、trans-info 编码、magic、
长度都正确；10406 是**网关的路由配置**说「这个接口不在这台机器上」，不是协议错误。

对照（同一帧、同一 host，之前用明文 pb 时）：

```text
明文 pb → ret=1, error_msg="service codec Decode: read framer head magic 2050 != 2352,
          not match for the first two bytes of the TRPC packet …"
```

### 3.1 各 host × 接口 实测矩阵

| host | `anywhere_door.Account/Login`（TRPC 帧） | `RpcLogin/GetTicket`（TRPC 帧） |
|---|---|---|
| `acc.rec.qq.com` | **200** `ret=10406 interface config not exist` | **200** `ret=10406` |
| `page-acc.video.qq.com` | 200 `ret=10401`（无 error_msg） | 200 `ret=10401` |
| `live-acc.video.qq.com` | 200 `ret=10401` | 200 `ret=10401` |
| `a.video.qq.com` | 404 `stgw` | 404 |
| `i.video.qq.com` | 404 `stgw` | 404 |
| `acc.qq.com` / `iacc.qq.com` / `film.video.qq.com` | **400，0 字节** | 400 |
| `pbaccess.video.qq.com` | 200 **0 字节**（它只吃明文 pb） | 同 |

path 与 callee 的写法（`/trpc.x.y/Z`、`/x.y/Z`、`/Login`、`/`；callee 带/不带 `trpc.` 前缀）
**全部同结果** ⇒ 这两个网关不按 path/callee 找 `anywhere_door`。

---

## 4. 实测二：`unknown platform: 0` 到底缺什么（穷举完了）

`pbaccess` 是**透明网关**（`trpc-trans-info` 里 `service_name=trpc.access.video_access_http.http_transparent`），
它把明文 pb 包成 trpc 包转发给真实服务。真实服务回 `1100006 unknown platform: 0`。

| 注入方式 | 试过的值 | 结果 |
|---|---|---|
| HTTP 头 `X-Platform` / `x-platform` / `Platform` / `platform` / `Q-Plat` / `QQLive-Platform` / `Trpc-Platform` / `X-Video-Platform` / `X-Client-Platform` / `X-Plat-Type` / `X-App-Platform` / `X-Forwarded-Platform` / `X-Origin-Platform` / `User-Agent` / `Q-UA` | 1 | 全部 `unknown platform: 0`（17 个） |
| HTTP 头 `trpc-trans-info: {"platform":"10201"}` 等 JSON | 0/1/2/10201/101001/video_platform | 不变 |
| query `?platform=` / `?video_platform=` / `?plat=` | 1/2/10201/101001 | 不变 |
| body 换成 `spp_rpc.LoginRequest{login_token:[CurLoginToken{token_key_type=101,…}]}` | 101/100/1/9 | `trpc-ret:1  service codec Unmarshal: proto: cannot parse invalid wire-format data`（说明服务期望的是 **KMM `LoginRequest`**，不是 spp 那个） |
| body = KMM `LoginRequest`（42B，WX 空 code） | — | `unknown platform: 0` |

⇒ `platform` **既不在 HTTP 头、也不在 query、也不在 body**。它只能来自 **trpc 包里的 trans-info**，
而 `pbaccess` 的透明通路会把客户端 trans-info 丢掉（响应里只剩它自己塞的 `access_report`）。

**因此路线只有一条**：找到真正服务 `anywhere_door.Account` 的 **TRPC 网关**（现在 8 个候选里没有），
用 `trpc_frame.pack_request(..., trans_info={"platform": "<值>"})` 直连。帧已经就绪，只缺目标地址 + platform 取值。

---

## 5. 错误码对照表（全部实测）

| 现象 | 来源 | 含义 |
|---|---|---|
| `{"ret":20607,"msg":"unknow error."}` | 缺 `Origin`/`Referer` | 网关反爬/来源校验，**必须有** `Origin: https://v.qq.com` + `Referer: https://v.qq.com/` |
| `trpc-func-ret: 1` + `service codec Unmarshal: body type invalid` | `Content-Type: application/octet-stream` | codec 只认 `application/pb`（或 x-protobuf/protobuf/trpc/grpc/text-plain） |
| `trpc-ret: 10401` + `{"ret":10401}` | pbaccess 上不存在的 cgi | 「未知 cgi」；`trpc-trans-info` 会暴露实际命中哪个网关 |
| `ret: 10406` + `interface config not exist` | 帧正确、但网关没配这个接口 | 路由问题（不是协议问题） |
| `trpc-func-ret: 1100006` + `unknown platform: 0` | 直达服务、缺 trpc trans-info 的 platform | 业务侧平台校验 |
| `trpc-func-ret: 1100006` + `登录态异常，请重新登录` | `Account/Refresh` 空参 | 服务在，只是没登录态 |
| `trpc-func-ret: 1100006` + `service codec Unmarshal: proto: cannot parse invalid wire-format data` | body 用了错的 message 定义 | 该接口吃 KMM `LoginRequest`，不吃 `spp_rpc.LoginRequest` |
| `trpc-func-ret: -500004 / Verify fail, 101:pt intf illegal skey` | `AuthCenter/Login` | （前一轮结论）封装正确、缺真 skey |
| `ret: 1` + `service codec Decode: read framer head magic 2050 != 2352` | 明文 pb 打到 TRPC 网关 | 必须用 §1 的 16 字节头 |

---

## 6. QQ 互联 `sign`：算法完全还原（**纯 Java，可算**）

出处：`temp/reverse/smali/smali29/com/tencent/open/utils/n.smali:1315-1456`（`getSignValidString`）

```java
// :1331  String pkg = ctx.getPackageName();
// :1343  PackageInfo pi = pm.getPackageInfo(pkg, 0x40 /*GET_SIGNATURES*/);
// :1362  byte[] cert = pi.signatures[0].toByteArray();
// :1353  MessageDigest md5 = MessageDigest.getInstance("MD5");
// :1366  md5.update(cert);  :1373 hex = p.a(md5.digest());   // 小写 hex
// :1398  String s = pkg + "_" + hex + "_" + time;            // time = 秒级时间戳(:1216-1232)
// :1419  md5.update(p.j(s))                                  // UTF-8 bytes
// :1430  sign = p.a(md5.digest());                           // 小写 hex
```

即：

```
sign = md5hex( pkgName + "_" + md5hex(certDER) + "_" + time )
```

`AuthAgent.smali:1243` 把它塞进 `m_authorize` 的 `sign` 参数。

**可算但不可用**：本 APK 的签名是 **`META-INF/TESTKEY.RSA`**（Android 测试证书，非腾讯真实签名），
而 `graph.qq.com` 用 `pkg + cert` 与 appid 的白名单做校验 ⇒ 用测试证书算出的 sign 对真实 appid 必然被拒。
要真正用上，需要：①官方签名的 APK（取真实 certDER）；②真实 QQ appid（见 §7）。

> 注：`n.b()` 里没有 native 调用，全部是 Java 的 `MessageDigest`+`PackageManager`，
> 所以**算法层面没有黑盒**，缺的只是「真实证书」这个输入。

---

## 7. 未确认项

| # | 未确认 | 说明 |
|---|---|---|
| 1 | 服务 `anywhere_door.Account` 的真实 TRPC 网关 | 8 个候选全排除；可能需要 GRS 调度结果（`disp-qryapi.3g.qq.com/v1/dispatch`）或 `iacc` 的另一端口 |
| 2 | `platform` 的 key 名与取值 | 帧里已经能带任意 trans-info，但目标网关未找到，无法验证；`y3.smali` 的 `video_platform` 是强候选 |
| 3 | `acc.qq.com` / `iacc.qq.com` 的 400 0B 含义 | 可能是「缺 header / 需要 quic」，未确认 |
| 4 | `r0.smali` 里 `platform` 之外的必填 trans-info | 未逐项验证（缺目标网关） |
| 5 | QQ 真实 appid | §19（`VBLogin.I()` → provider 实现在未反的 dex） |
| 6 | `TESTKEY.RSA` 的证书 DER | 本机无 openssl，未解出（且它是测试证书，解出也没用） |

---

## 8. 复现

```powershell
cd D:\NET\ai\media-service
$env:PYTHONIOENCODING="utf-8"

# 帧自测（用真抓到的网关响应验证 unpack）
python -c "import sys;sys.path.insert(0,'replica/server');import trpc_frame as tf,json;print(json.dumps(tf.unpack(bytes.fromhex('09300000000000660056000000000000200142230a0f71...')),ensure_ascii=False))"

# 全量矩阵（host × platform、GetTicket、Refresh）
python temp/reverse/scripts/_re\probe_trpc.py
python temp/reverse/scripts/_re\probe_trpc_hosts.py     # 8 个候选 host × 2 接口
python temp/reverse/scripts/_re\probe_trpc_route.py     # path × callee 组合
python temp/reverse/scripts/_re\probe_transinfo_header.py   # trpc-trans-info 头注入
python temp/reverse/scripts/_re\probe_spp_body.py       # spp_rpc.LoginRequest vs KMM LoginRequest
python temp/reverse/scripts/_re\probe_platform_qs.py    # query/header 平台注入穷举
python temp/reverse/scripts/_re\probe_qq_sign.py        # QQ sign 复算
```

证据：`temp/evidence/_evidence/trpc_probe.json`、`trpc_hosts.json`、`trpc_route_matrix.json`、
`trpc_transinfo_header.json`、`spp_login_body.json`、`platform_qs.json`、`qq_sign.json`。
