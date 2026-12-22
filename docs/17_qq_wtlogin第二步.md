# 17. 第二步 `qq_wtlogin` 到底要什么

> 本文只回答一个问题：`AuthCenter/Login` 第一次返回 `next_logintype = "qq_wtlogin"` 之后，
> **第二步要发什么**、票据从哪来、能不能纯服务端补齐。
>
> 所有"实测"都只用已有那张票（`tools/_qq_token.json`，用户本人 QQ 扫码所得），
> 不登录任何他人账号；静态结论全部给出 `文件:行`。
>
> 复现脚本：`tools/_wtprobe.py`（原始字段树 / 变体矩阵）、`tools/_wthdrs.py`（trpc 头诊断）、
> `tools/_wtdec3.py`（`extend_data.im_token` 解码）、`tools/_wtvip.py`（会话权益探针）。

---

## 0. 结论速览

| 问题 | 结论 | 强度 |
|---|---|---|
| `qq_wtlogin` 在官方包里被谁处理？ | **没有任何代码处理**。33 个 dex 的字符串表里 `qq_wtlogin`、`wtlogin` 均为 **0 命中** | 硬证据 |
| `next_logintype` 谁在读？ | 只有 protobuf adapter（序列化/`toString`）。业务成功回调 `LoginRequestModel.B()` 完全没读 | 硬证据 |
| 第二步要的票据是什么？ | `QQ_STRONG(1)`（`QQ_WEAK(7)` 同一校验路径）= **真实 QQ 号 + skey** | 强（服务端错误串） |
| 票据从哪来？ | 只能来自 **ptlogin2（qq.com）会话 cookie**；APK 内无 `libwtlogin*.so`/`libmsf*.so`/`liboicq*`，QQ SDK 只产 `access_token` | 硬证据 |
| 纯服务端能补齐吗？ | **不能**（缺 uin、缺 skey，二者都不由 OAuth 票派生） | 判定 |
| 现有 HULIAN 会话可用吗？ | 可用：`vuser + vsession + im_token` 已下发，`getinfo` 的 `br` 由 127→197（会话被识别）；会员位为空 → 会员片仍 180s 试看 | 实测 |

一句话：**`qq_wtlogin` 不是"再发一个特殊请求"，而是"去拿 QQ 客户端的强票（uin+skey）再来一次 Login"；
而这条 APK 自己都做不到（它同样只有 `access_token`），所以该字段对 App 只是信息字段。**

---

## 1. 全 33 dex 字符串扫描（为什么可以断定"没人处理"）

dex 的字符串区是 MUTF-8 明文，直接按字节扫即可（脚本 `tools/_wtscan.py` / `_wtscan2.py`）：

```
classes11.dex  next_logintype, QQ_HULIAN
classes26.dex  next_logintype
classes27.dex  QQ_HULIAN
classes28.dex  next_logintype, QQ_HULIAN
classes6.dex   QQ_HULIAN
classes8.dex   QQ_HULIAN

qq_wtlogin / wtlogin / wt_login / p_skey / skey / QQ_STRONG(仅枚举名)
   → 全 33 dex：qq_wtlogin=0、wtlogin=0、p_skey=0、skey=0
```

> 注：`skey` 的 10 次命中全部是 `containsKey`（`ConcurrentHashMap.containsKey`），不是 cookie 的 skey。

原生库清单（`lib/arm64-v8a/`，60 个 `.so`）里**没有**
`libwtlogin.so`、`libmsf.so`、`liboicq.so`、`libtpns*`，
只有一个 14 KB 的 `libqq_la.so`（QQ 登录辅助壳）。也就是说：
**这台客户端根本没有 QQ 私聊协议（msf/wtlogin）能力**，它拿不到 A2/skey。

---

## 2. `next_logintype` 处理链（file:line）

### 2.1 字段定义（三份 protobuf 拷贝）

| 位置 | 内容 |
|---|---|
| `temp/reverse/dex/_off28\classes28\com\tencent\auth_center\auth_center\LoginResponse.smali:83-88` | `next_logintype` **tag = 0x6**（新版 Wire 生成，`com.tencent.auth_center`） |
| `temp/reverse/dex/_off28\classes28\...\auth_center\kmm\LoginResponse.smali:90` | `jsonName = "nextLogintype"`（KMM 版） |
| `temp/reverse/dex/_tk\classes11\com\tencent\qqlive\protocol\pb\RefreshTokenResponseV2.smali:55` | 旧协议副本的同名字段 |
| `temp/reverse/dex/_off26\classes26\com\tencent\qqlive\protocol\pb\kmm\RefreshTokenResponseV2.smali` | 同上（KMM） |

### 2.2 消费者：**空的**

```
rg 'getNext_logintype' 覆盖 temp/reverse/dex/_off/_off2/_off14/_off16/_off26/_off28/_off29/_off32/_off33/_off9/_tk/
                        + temp/reverse/smali/smali3/5/7/8/18/21/27/29/smalitv1..6
→ 命中全部落在 $Companion$ADAPTER$1（编解码）和 getter 自身，没有任何业务调用点。
rg -i 'nextlog' temp/reverse/dex/_off\classes8（登录业务模块所在 dex）→ 0 命中。
```

### 2.3 客户端真正的"登录成功"判定（不看你这个字段）

`temp/reverse/dex/_off\classes8\com\tencent\qqlive\modules\vb\loginservice\LoginRequestModel.smali`

| 行 | 行为 |
|---|---|
| `11281` | `B(ILoginResponse;ILjava/lang/String;Function4;)V` —— `onLoginSuccess` 主回调 |
| `11453` / `11500` | 读 `tel_bind_info`（决定是否要绑手机） |
| `11635` | 读 `inner_token` |
| `11643` | 读 `vuserver_token` |
| `11651` / `11659` / `11667` | 读 `wxuser_token_info` / `qquser_token_info` / `user_token_info` |
| `11675` / `11683` | 读 `fvip_info` / `extend_data` |
| `11713` | 全部塞进 `M(...)` 组装 `VBLoginAccountInfo` → 登录成功 |

**全程没有 `getNext_logintype()`。** 也就是说：官方 App 收到 `next_logintype="qq_wtlogin"`
和收到空串，行为完全一样 —— 它只是把这个字符串当日志/透传。

### 2.4 客户端怎么造第一条 Login（和我们做的完全一致）

`temp/reverse/dex/_off\classes8\...\loginservice\u2.smali`

```smali
# u2.smali:2895   QQ 登录票据
sget-object v3, .../kmm/TokenKeyType;->QQ_HULIAN:...      # 10
# v4 = appId（空则用 IVBQQLoginConfig.getLoginAppID()，u2.smali:2873）
# v5 = token_uin = 0            (const-wide/16 v5, 0x0)
# v7 = tokenid  = getOpenId()
# v8 = token_value = getAccessToken()      (u2.smali:2907)
# v10= refresh_value = getRefreshToken()   (u2.smali:2915)
# token_code / third_appid / token_byte = null
```

其它票据构造点：`u2.smali:2335`(VUID 9)、`2469`(PHONE_TOKEN 117)、`2741`(FVIP_SUB_TOKEN 118)、
`3407`(WX_TOKEN 100)。请求发往 `LoginRequestModel.smali:22359`
`/trpc.video_ucenter.auth_center.AuthCenter/Login`。
QQ 票据来自 `QQOpenLogin.smali:281`（`Tencent.createInstance(appid, ctx)`）+
`QQOpenLogin.smali:680`（`Tencent.loginServerSide(...)`）+ `:1795`（只读 `expires_in`）。

---

## 3. 实测：服务端到底在校验什么

环境：`POST https://pbaccess.video.qq.com/trpc.video_ucenter.auth_center.AuthCenter/Login`
必带头 `Origin: https://v.qq.com` / `Referer: https://v.qq.com/` / `Content-Type: application/x-protobuf`
（缺了返回 `{"ret":20607}`），另加 `trpc-trans-info: {"platform":"10201"}`。

### 3.1 基线（QQ_HULIAN）—— 稳定复现

```
LoginRequest{
  1: LoginToken{1:10, 2:"101795054", 3:1, 4:"6D25…", 5:"04E1…"},
  3: DevInfo{1:10201, 3:guid, 4:devid, 6:qimei36},
  4: 1000, 5:true, 6:true
}
→ HTTP 200, 583~587 B
  #1 inner_token{vuser=160134033, vsession_key="Aj6rYrlr…", expire_time≈5275}
  #3 qquser_token_info{1:"。", 2:"https://tvpic…/160", 4:openid, 5:access_token}
  #6 "qq_wtlogin"
  #7 extend_data{ "im_token" -> 一段 base64(zlib) 的腾讯 IM userSig }
  #11 fvip_info {}          ← 空
  （没有 #9 user_token_info ← 空）
```

### 3.2 变体矩阵（`tools/_wthdrs.py`，同一张真票）

| 变体 | `trpc-func-ret` | `trpc-error-msg` | 解读 |
|---|---|---|---|
| `10` HULIAN（基线） | — | — | vuser+vsession+im_token，`next=qq_wtlogin` |
| `10` + `token_code=pfkey` | — | — | 结果与基线**完全一致**（字段被忽略） |
| `10` + `third_appid` | — | — | 同上 |
| `10` + 第二条 `7` | — | — | 同上（多票不改变） |
| `10` + `use_video_server_token=false` / `from=1` | — | — | 同上 |
| `1` QQ_STRONG，`token_value=access_token` | **-500004** | `call qq fail##Verify fail, 114:invalid uin` | 先校验 **uin**，不是先校验 skey |
| `1` QQ_STRONG，`token_value=@bogusSkey123` | -500004 | `…114:invalid uin` | 同上 |
| `7` QQ_WEAK | -500004 | `…114:invalid uin` | 与同 1 同一校验路径 |
| `112` UIN_OPENID | **1002** | `login type 112 invalid` | 该端不开放 |
| `113` UIN_WT_OPENID | **1002** | `login type 113 invalid` | 该端不开放（不是"差字段"，是拒收） |
| `11` QQ_CODE，`token_value=access_token` | **1112** | `qq QQCodeLogin GetToken err..: qq api error code:100068,msg:invalid code, decode fail` | QQ_CODE 要的是 **OAuth 授权码**，不是 access_token |
| `11` QQ_CODE，`token_code=pfkey` | **1002** | `qq code input error` | 码放在 `token_value` 位，不在 `token_code` |

配套 `docs/15_TRPC二进制封包还原.md:212` 早前还看到过另一条子错误：
`Verify fail, 101:pt intf illegal skey` —— **101=skey 非法，114=uin 非法**，
两者都出自 QQ 的 ptlogin 校验接口（`pt intf`）。

结论：
1. `QQ_STRONG/QQ_WEAK` 的语义 = `token_uin` 放**真实 QQ 号**、`token_value` 放**skey**，
   服务端拿这对 (uin, skey) 去调 ptlogin 校验；
2. 我们现在**两样都没有**（OAuth implicit 票不含 uin，也不含 skey），所以连 skey 那一步都走不到；
3. `112/113` 被 `login type invalid` 直接拒收 —— 想靠"换个 token_key_type"绕过是死路。

---

## 4. 第二步请求样例（必须 skey 时就这样发）

```http
POST https://pbaccess.video.qq.com/trpc.video_ucenter.auth_center.AuthCenter/Login HTTP/1.1
Host: pbaccess.video.qq.com
Origin: https://v.qq.com
Referer: https://v.qq.com/
Content-Type: application/x-protobuf
Accept: application/x-protobuf
trpc-trans-info: {"platform":"10201"}
q-guid: <32hex>
qimei36: <36>

<LoginRequest{
  1: LoginToken{
       1: 1                    // token_key_type = QQ_STRONG
       3: 123456789            // token_uin  = 真实 QQ 号（int64）
       4: "123456789"          // tokenid    = QQ 号字符串（客户端不用此路径，取值待验）
       5: "@AbCdEfGh"          // token_value= skey（ptlogin2 cookie 的 skey / p_skey）
     }
  3: DevInfo{1:10201, 3:guid, 4:devid, 6:qimei36}
  4: 1000
  5: true
  6: true
}>
```

对应 python（现成函数）：

```python
tok = tvlogin.make_token(1, skey, uin=123456789, tokenid="123456789")
body  = tvlogin.build_login_request([tok], dev)
# headers = tvlogin.build_headers(dev) + trpc-trans-info
```

成功时应返回 `#9 user_token_info{access_token, open_id, nick_name, user_type}` 与 `#11 fvip_info`；
失败则是 `trpc-func-ret: -500004` + `Verify fail, 10x:…`（10x 精确指出是 uin 还是 skey 不对）。

---

## 5. 字段表（官方包最新 schema，逐字段 dump）

来源：`temp/reverse/dex/_off28\classes28\...\auth_center\*.smali` 的 `@WireField(tag=0x..)`；
`temp/reverse/dex/_tk\classes11`、`temp/reverse/dex/_off26\classes26` 为旧协议副本。**与我们 `replica/server/proto.py` 对比：LoginRequest / LoginToken 完全一致，没有新增字段。**

### 5.1 `LoginRequest`（tag 1,2,3,4,5,6,7,9 —— **没有 8**）

| tag | 字段 | 类型 | 备注 |
|---|---|---|---|
| 1 | `login_token_list` | repeated LoginToken | 票据列表，可多条 |
| 2 | `from` | int32 | 场景来源 |
| 3 | `dev_info` | DevInfo | plat_type/guid/devid/qimei36 |
| 4 | `app_type` | int32 | 手机腾讯视频 = 1000 |
| 5 | `is_user_initiative` | bool | |
| 6 | `use_video_server_token` | bool | |
| 7 | `user_quick_login` | bool | |
| 9 | `sign_info` | SignInfo | **官方 App 这条 Login 传 null**（`u2.smali:22345` 的默认位掩码构造），所以签名不是本次的门槛 |

> 之前怀疑的"第 8 号未知字段"：官方 schema 里 **LoginRequest 根本没有 8**，
> 8 只在 `LoginResponse`（`vuserver_token`）和 `LoginToken`（`third_appid`）里出现。
>
> `LoginResponse` 我们旧 schema 缺 **4 `hwencrypt_info`** 与 **7 `extend_data`**，
> 已在 `replica/server/proto.py` 补齐（`HW_USER_TOKEN_INFO` / `EXTEND_DATA_ENTRY`，纯增量，不影响既有编码）。

### 5.2 `LoginToken`（1..8）

| tag | 字段 | 类型 | QQ_HULIAN 实际取值 | QQ_STRONG 应取 |
|---|---|---|---|---|
| 1 | `token_key_type` | TokenKeyType(enum) | 10 | 1（或 7） |
| 2 | `token_appid` | string | `101795054`（QQ 登录 appid） | 空 |
| 3 | `token_uin` | int64 | **0** | **真实 QQ 号** |
| 4 | `tokenid` | string | openid | QQ 号字符串（待验） |
| 5 | `token_value` | string | QQ access_token | **skey** |
| 6 | `token_code` | string | 空（实测填 pfkey 被忽略 / QQ_CODE 时才是码位） | 空 |
| 7 | `refresh_value` | string | refresh_token（本票为空） | 空 |
| 8 | `third_appid` | string | 空 | 空 |

### 5.3 `LoginResponse`（1..11，比我们旧 schema 多 4 和 7）

| tag | 字段 | 说明 |
|---|---|---|
| 1 | `inner_token` | `{vuser, vsession_key, expire_time}` ← 已拿到 |
| 2 | `wxuser_token_info` | |
| 3 | `qquser_token_info` | `{nick, face, qq_uin(3), openid(4), access_token(5), refresh_token(6), expiretime(7)}` |
| 4 | `hwencrypt_info` (HWUserTokenInfo) | 华为通道，**新发现** |
| 5 | `bnew_user` | |
| 6 | `next_logintype` | `"qq_wtlogin"` |
| 7 | `extend_data` (map<string, …>) | **新发现**：实测含 `im_token` |
| 8 | `vuserver_token` | `{vuser, vsession_key, expire_time}` |
| 9 | `user_token_info` | `{nick(1), face(2), open_id(3), access_token(4), user_type(5)}` ← 本次为空 |
| 10 | `tel_bind_info` | `{is_bind, bind_type, bind_vuid, …}` |
| 11 | `fvip_info` | `{role, p_vuid}` ← 本次为空 |

### 5.4 `TokenKeyType` 全量（classes28 权威版，45 个；比旧表多 26 个）

| 值 | 名 | 值 | 名 | 值 | 名 |
|---|---|---|---|---|---|
| 0 | UNSPECIFIED | 30 | APPLE_TOKEN | 106 | OM_TOKEN |
| 1 | **QQ_STRONG** | 31 | CHANGE_NEW_TOKEN | 107 | BROWSER_TOKEN |
| 2* | —（ordinal 2，值是 7） | 32 | THIRD_APP_QQ | 108 | HUAWEI_TOKEN |
| 7 | QQ_WEAK | 33 | THIRD_APP_WX | 109 | RTX_TOKEN |
| 8 | QQ_VASKEY | 34 | PHONE_VERIFY_CODE | 110 | VIDEO_PHONE |
| 9 | VUID | 35 | PHONE_ONE_CLICK | 111 | VIDEO_SAFE |
| 10 | **QQ_HULIAN** | 36 | WX_APPLET | 112 | UIN_OPENID（实测拒收） |
| 11 | QQ_CODE | 37 | WX_CODE_BIND | 113 | **UIN_WT_OPENID**（实测拒收） |
| 12 | QQTINY | 38 | QQ_CODE_BIND | 114 | WX_CODE_CAR |
| 13 | QQ_APPLET | 39 | FVIP_SUB_ROLE | 115 | VIDEO_SERVER_TOKEN |
| 21 | QQ_FAKE_STRONG | 100 | WX_TOKEN | 116 | SIG_TOKEN |
| 27 | QQ_FAKE_WEAK | 101 | WX_CODE | 117 | PHONE_TOKEN |
| 28 | FB_TOKEN | 102 | TV_TOKEN（实测无响应） | 118 | FVIP_SUB_TOKEN |
| 29 | GOOGLE_TOKEN | 103 | OPEN_TOKEN | 120 | SELF_CHECKING_TOKEN |
| | | 104 | TEL_PHONE | | |
| | | 105 | WX_OTHER_TOKEN | | |

（`temp/reverse/dex/_tk\classes11` 的旧副本只有 19 个值，也就是你手上那份；classes28 是 45 个。）

---

## 6. 票据从哪来（唯一硬门槛）

1. **APK 内没有任何 wtlogin 能力**：无 `libwtlogin*.so` / `libmsf*.so` / `liboicq*`，
   dex 里连 `wtlogin` 这个词都不存在。
2. **QQ SDK 只给 OAuth 票**：`com.tencent.tauth.Tencent.loginServerSide()`（`QQOpenLogin.smali:680`）
   回的是 `access_token / openid / pay_token / pf / pfkey / expires_in` —— 没有 skey，没有 uin。
   `docs/14_手机端扫码登录_ilink.md:871-873` 也已确认"`p_skey`/`ptqrshow` 0 命中，QQ 互联 SDK 不产生 skey"。
3. **skey 只存在于 ptlogin2 域**：登录 `qq.com`（或 `xui.ptlogin2.qq.com` 扫码）后浏览器 cookie 里的
   `uin=o0123456789` / `skey=@xxxx` / `p_skey=xxxx`。这就是 auth_center 拿去调 `pt intf` 校验的东西。

### 6.1 最小抓取步骤（推荐做法，3 分钟）

```text
1) 开一个干净浏览器配置（不要用日常主配置，避免登出你自己的会话）
   访问  https://xui.ptlogin2.qq.com/cgi-bin/xlogin?appid=716027609&daid=383&style=33&hide_title_bar=1&s_url=https%3A%2F%2Fqzone.qq.com
   （appid=716027609 是 QQ空间，稳定支持扫码 + 出 skey）
2) 手机 QQ 扫页面上的二维码 → 手机端点"确认登录"
3) 登录后 F12 → Application/Storage → Cookies → 域 .qq.com，抄三个值：
      uin      = o0123456789        ← 去掉前导 o 就是 QQ 号（token_uin）
      skey     = @AbCdEfGh…         ← token_value
      p_skey   = 1a2b3c…            ← 部分接口用，一并留着
4) 验证有效（任一即可）：
   curl 'https://user.qzone.qq.com/proxy/domain/r.qzone.qq.com/cgi-bin/user/cgi_personal_card?uin=<QQ号>' \
        -H 'Cookie: uin=o<QQ号>; skey=<skey>; p_skey=<p_skey>'
   → 返回 JSON 里有 "uin"/"nickname" 即 skey 有效（返回 -3000/请登录 = skey 无效）
5) 拿 (QQ号, skey) 发第 4 节的 QQ_STRONG 请求
```

> 备选（更省事但要求本机装 QQ 并登录）：从 QQ 客户端目录/内存里取 `A2`，但 **A2 ≠ skey**，
> 且 APK 走的是 `pt intf` 校验，**必须是 skey 形态**，不建议折腾 A2。

---

## 7. 能不能绕过（试过什么、还剩什么）

| 思路 | 结果 |
|---|---|
| 给 `QQ_HULIAN` 补 `token_code`/`third_appid`/`refresh_value` | 服务端**完全忽略**，响应字节级一致（仍 `qq_wtlogin`） |
| 多条票据（HULIAN + WEAK / STRONG） | 只要含 STRONG/WEAK 就 `-500004 invalid uin`；只含 HULIAN 就回到基线 |
| 换 `token_key_type`：112 / 113 / 102(VIDEO_SERVER_TOKEN?) | `1002 login type 112/113 invalid`；102 返空 |
| 用 `QQ_CODE(11)` 把 access_token 当授权码 | `100068 invalid code` —— 说明它真的去 QQ 换 token，码必须是真的 `response_type=code` 的 code |
| 靠 `sign_info`（qimei36/h38/sign）提权 | 官方 App 这条 Login **不传** `sign_info`（`u2.smali:22345` 默认位掩码），签名不是门槛；我们已有可用 `sign`，实测基线也没变化 |
| `use_video_server_token` / `from` / `app_type` 微调 | 无变化 |

**唯一还没堵死的替代线路**（值得下一步试，但不是"补第二步"）：

`/trpc.anywhere_door.account.Account/Login`（新账号中台，`com.tencent.video.login.kmm`，dex classes18）

```text
ThirdLoginRequest{
  1: ThirdLoginType  OAUTH(1)
  2: ThirdOauthLoginInfo{
       1: ThirdType  QQ(1) | WX(2)
       2: app_id      ← 101795054
       3: code        ← QQ OAuth 的 authorization code（不是 access_token）
       4: is_phone_bind_forbidden
     }
}
→ LoginResponse{vuid, vusession, vurefresh, third_info, user_info, fvip_info, extra_info}
```
它由服务端用 `code` 自己换 `access_token`，**不需要 skey**。
代价：要以 `response_type=code` 重新扫一次码（本次票是 implicit 的 `access_token`，当不了 code）。
已实测旁证：把 access_token 当 code 喂给 `QQ_CODE(11)` 被 QQ 判 `invalid code`。
（字段号已按 `classes18` smali 复核修正：**2=app_id、3=code**，详见 §12.4；
同一颗 code 也可以直接喂给 **auth_center 的 `QQ_CODE(11)`**，那条传输已验证可用 —— §12.3。）

---

## 8. 判定

1. **`qq_wtlogin` = 要求 QQ 强票（真实 QQ 号 + skey），不是"另一个特殊接口"。**
   它没有对应的客户端实现，官方 APK 收到后也只是透传 —— 对 App 而言不阻塞登录。
2. **纯服务端不可行**：`access_token + openid` 里既推不出 uin，也推不出 skey，
   而服务端先校验 uin（`114`）再校验 skey（`101`），两步都要真值。
3. **现有 HULIAN 会话是"可用但非会员"**（`tools/_wtvip.py` 实测）：

   | 请求 | VIP 片 `i0032qxbi2v` | 免费片 `l337760t1ka` |
   |---|---|---|
   | 匿名 | `br=127`, `preview=180` | `br=77`, `preview=2485`（全长） |
   | `vqq_vusession + vqq_vuserid` | **`br=197`**, `preview=180` | `br=77`, `preview=2485` |
   | 只带 `vqq_vusession` | `br=127`, `preview=180` | 同上 |

   → 会话**确实被识别**（码率档 127→197），但 `fvip_info`/`user_token_info` 为空，
   会员片仍走 180s 试看。**这是"非会员"的结果，不是"登录没完成"的结果**；
   补第二步（若真能补）也不会凭空给会员。

4. 若目标是"拿到能播会员内容的号"：**换一个会员 QQ 号**，与登录强弱无关；
   若目标是"研究 `user_token_info`/`fvip_info` 何时非空"：先按 §6.1 取 skey 再发 `QQ_STRONG(1)`，
   失败时读 `trpc-func-ret=-500004` 后面的 `10x` 子码定位（101=skey、114=uin）。

---

## 9. 附录 A：`extend_data.im_token` 解码

`LoginResponse.extend_data` 是 `map<string, …>`，实测只有一个键 `im_token`：

```
#7 extend_data{ "im_token" -> bytes }
bytes = base64url(zlib(JSON))      # base64 的 '+' 被写成 '*'
解码后:
{"TLS.expire":17352000,
 "TLS.identifier":"160134033",     ← 就是 vuser
 "TLS.sdkappid":1400501168,
 "TLS.sig":"qInh3qKnqrmSm7kyET6e2xLXt30AQSt7bkI1zwFlFIg=",
 "TLS.time":1795792511,
 "TLS.ver":"2.0"}
```

即**腾讯 IM（直播聊天/弹幕）的 userSig**，服务端已经按 vuser 给它签发了 ——
这是"会话真实生效"的旁证；也意味着直播互动可以只用 HULIAN 票跑通。
（解码脚本：`tools/_wtdec3.py`。）

## 10. 附录 B：复现命令

```powershell
$env:PYTHONIOENCODING="utf-8"
cd D:\NET\ai\media-service
python tools\_wtprobe.py dump      # 原始字段树（含 #6/#7/#11）
python tools\_wtprobe.py matrix    # 8 个变体（是否改变 next_logintype）
python tools\_wthdrs.py            # 每种票据的 trpc-func-ret / trpc-error-msg
python tools\_wtvip.py             # 会话权益对照（br/preview）
```

## 12. `code` 流程（**唯一能绕开 skey 的路**）

### 12.1 为什么它能绕

`response_type=token` 拿的是 access_token → 只能发 `QQ_HULIAN(10)` → 恒得 `qq_wtlogin`。
`response_type=code` 拿的是**一次性授权码**，服务端有 appsecret，可以**自己**去 QQ 换 token
（证据：把假码喂给 `QQ_CODE(11)`，服务端真的去调了 QQ 并回传 QQ 的错误号 → 见 12.3）。
换出来的东西里就带 `refresh_token` 和完整 `user_token_info`，不需要我们碰 skey。

### 12.2 出码：`start()`（已实测 URL 可用）

`replica/server/qq_code_login.py::start()`：

```text
https://openmobile.qq.com/oauth2.0/m_authorize?
  client_id=101795054 & pf=openmobile_android & display=mobile
  & sign=md5("com.tencent.qqlive_106409a8f91a970d58beb2263ce7550f_<time>")
  & time=<秒> & response_type=code & redirect_uri=auth://tauth.qq.com/
  & cancel_display=1 & switch=1 & compat_v=1 & style=qr & show_download_ui=false
```

`m_authorize` 只是一个 JS 转发壳（实测 2403 B），它按参数拼出真正的扫码页并 302：

```text
https://xui.ptlogin2.qq.com/cgi-bin/xlogin?
  appid=716027609 & pt_3rd_aid=101795054 & daid=381 & pt_skey_valid=0
  & style=35 & force_qr=1 & autorefresh=1 & s_url=http%3A%2F%2Fconnect.qq.com
  & refer_cgi=m_authorize & ucheck=1 & fall_to_wv=1
  & redirect_uri=auth%3A%2F%2Ftauth.qq.com%2F & client_id=101795054
  & pf=openmobile_android & response_type=code      ← 服务端把 code 透传下来了
  & sign=<我们的 sign> & switch=1 & time=<ts> & show_download_ui=false
  & h5sig=<服务端补的签名> & loginty=7
```

→ **`response_type=code` 被 m_authorize 接受并透传**，所以直接用 `start()["url"]` 渲染二维码即可。
回调形如 `auth://tauth.qq.com/?code=<CODE>&state=…`；`code` 一次性、约 10 分钟过期，
**每次出码必须重新 start()**（time/sign 也随之为新）。

### 12.3 换票：两个落点（同一个 code）

| 落点 | 请求 | 假码实测 | 状态 |
|---|---|---|---|
| **A. auth_center**（与 HULIAN 同传输） | `POST /trpc.video_ucenter.auth_center.AuthCenter/Login`，`LoginToken{1:11(QQ_CODE), 2:101795054, 5:<code>}` | `1112 qq QQCodeLogin GetToken err..: qq api error code:100005,msg:param code is wrong or lost` | ✅ 通路易用，只等真码 |
| **B. anywhere_door**（新账号中台） | `POST /trpc.anywhere_door.account.Account/Login`，`LoginRequest{1:1(THIRD), 2:{1:1(OAUTH), 2:{1:1(QQ), 2:appid, 3:code}}}` | `1100006 unknown platform: 0` | ⚠️ 服务已路由到，卡 trpc 元数据 platform |

> 码必须放 **`token_value`**（放 `token_code` 会 `1002 qq code input error`）；
> 用 access_token 冒充码 → `100068 invalid code`。三条都实测过。

B 的 transport 排障记录（全部实测，含 `tools/_code_platform.py` / `_code_frame.py` / `_code_ti.py`）：

| 尝试 | 结果 |
|---|---|
| 明文 pb + `trpc-trans-info:{"platform":"10201"}` | `1100006 unknown platform: 0`（网关不转发该头） |
| 明文 pb + `{"platform":10201}` / `video_platform` / `trpc_platform` / 带 appid+qua / `trpc-platform:` 头 / `?platform=10201` | 全是 `unknown platform: 0`（6 种） |
| 真 TRPC 帧 → `pbaccess`（content_type 0/1/2/3/4 全试） | 网关能拆帧：`trpc-ret=1 service codec Unmarshal: body type invalid` |
| 真 TRPC 帧 + trans_info 里塞 `content-type`/`serialization`/`encode`/`qua` | 同上 `body type invalid` |
| 真 TRPC 帧 → `page-acc.video.qq.com` | `ret=10401` |
| 真 TRPC 帧 → `acc.rec.qq.com` | `ret=10406 interface config not exist` |

→ 所以 A 是当前唯一能立刻出结果的落点；B 需要 platform 元数据的正确通道
（真客户端是 `VBPBRequest` 里挂 `RequestHead` 再落到 `RequestProtocol.trans_info`，
`temp/reverse/smali/smali5/.../vbpbservice/export/VBPBRequest.smali` 字段 `f: RequestHead`、`m: Map<String,y>`）。

### 12.4 anywhere_door 字段表（`classes18` · `com/tencent/video/login/kmm`，全部 smali 复核）

与 auth_center 那套**完全不同**，别混用：

| 消息 | 字段（tag: 名） |
|---|---|
| `LoginRequest` | 1:login_type(LoginType) · 2:third_login_request · 3:phone_login_request · 4:fvip_login_request · 5:sign_info · 6:extra_info(ExtraLoginReqInfo{hw_authcode}) |
| `ThirdLoginRequest` | 1:third_login_type(ThirdLoginType) · 2:oauth_request |
| **`ThirdOauthLoginInfo`** | 1:third_type(ThirdType) · **2:app_id** · **3:code** · 4:is_phone_bind_forbidden |
| `PhoneLoginRequest` | 1:phone_login_type · 2:code_login_info{phone_number,verification_code,area_code} · 3:one_click_info{token} · 7:extra_info{qq_app_id,wx_app_id} |
| `RefreshRequest` | 1:vuid · 2:vusession · 3:vurefresh · 4:third_info · 5:sign_info |
| `LoginResponse`/`RefreshResponse` | 1:vuid · 2:vusession · 3:vusession_expire_timestamp · 4:vurefresh · 5:third_info{third_type,app_id,open_id,access_token,refresh_token} · 6:user_info{user_nick,user_head} · 7:fvip_info{role,parent_vuid,granted_vuid} · 8:extra_info |
| `ExtraInfo`（响应侧） | 1:is_bind · 2:has_property · 3:is_allow_bind · **4:im_token** · 5:hw_str_info · 6:hw_encrypt_info |
| `SignInfo` | 1:qimei36 · 2:h38 · 3:original_data · 4:sign |
| 枚举 | `LoginType`{0 UNDEFINED,1 THIRD,2 PHONE,3 FVIP} · `ThirdLoginType`{0 UNDEFINED,1 OAUTH} · `ThirdType`{0 UNDEFINED,**1 QQ**,2 WX} · `PhoneLoginType`{0 UNDEFINED,1 ONE_CLICK,2 CODE} |

dump 命令（可复现）：

```powershell
python temp/reverse/scripts/tools\kmm_dump.py 'D:/NET/ai/media-service/temp/reverse/smali/smali18\com\tencent\video\login\kmm' 'D:\NET\ai\media-service\docs\_anywhere_door_fields.txt'
```

### 12.5 拿到 `user_token_info`（含 refresh_token）之后怎么入池

```python
res = await qq_code_login.complete(code)          # 落点 A 成功时：
#   res["ok"]=True, res["sink"]="auth_center",
#   res["inner_token"]={"vuser":…, "vsession_key":…},
#   res["response"]["qquser_token_info"]["refresh_token"], res["response"]["user_token_info"]
accounts.register_external(
    login_type=1, ident=str(res["inner_token"]["vuser"]),
    nick=res["response"]["user_token_info"].get("nick_name") or "QQ扫码",
    avatar=res["response"]["user_token_info"].get("faceimage_url") or "",
    access_token=res["inner_token"]["vsession_key"],          # 视频侧会话
    refresh_token=res["response"]["qquser_token_info"].get("refresh_token") or "",
    expire_at=int(res["inner_token"].get("expire_time") or 0),
    source="qq-code", remark="QQ 授权码 → AuthCenter/Login(QQ_CODE=11)",
)
```

保活：`tvlogin.refresh(refresh_token, dev)`（auth_center，已有实现）；
若 B 打通则用 `qq_code_login.refresh(vuid, vusession, vurefresh)`（anywhere_door）。

### 12.6 自测（无码）

```powershell
python tools\_codetest.py     # start() + complete(假码)
```

实测输出摘要：

```text
start(): url=https://openmobile.qq.com/oauth2.0/m_authorize?...&response_type=code&...
complete("FAKECODE_…") → ok=False, blocked_at="code_invalid"
  A. auth_center : trpc-func-ret=1112  qq QQCodeLogin GetToken err..: 100005 param code is wrong or lost
  B. anywhere_door: trpc-func-ret=1100006 unknown platform: 0
```

---

## 11. 附录 C：模块用法（`replica/server/qq_wtlogin.py`）

```python
import asyncio, json, sys
sys.path.insert(0, r"D:\NET\ai\media-service\replica")
from server import qq_wtlogin
tok = json.load(open(r"D:\NET\ai\media-service\tools\_qq_token.json", encoding="utf-8"))

res = asyncio.run(qq_wtlogin.complete(tok["access_token"], tok["openid"]))
res["ok"]              # False
res["blocked_at"]      # "qq_wtlogin"
res["vuser"] / res["vsession_key"]   # 到手就有，可直接当 vsession 用
res["excluded"]        # 7 条已排除方案，每条带服务端原始错误码
res["closest_response"]# 请求摘要 + trpc 头 + 完整 LoginResponse
res["hint"]            # 要 (真实 QQ 号, skey)

# 若调用方自己有 skey（docs/17 §6.1 的抓取步骤）：
res = asyncio.run(qq_wtlogin.complete(at, openid, uin=123456789, skey="@AbCdEfGh"))
# 成功 → ok=True 且 user_token_info / fvip_info 非空；
# 失败 → blocked_at="strong_verify"，excluded 末尾两条给出 trpc-error-msg（10x 子码定责）

asyncio.run(qq_wtlogin.probe(tok["access_token"], tok["openid"]))   # 4 次只读探测，复盘矩阵
```

实测输出（本次，无 skey）：`ok=False, blocked_at="qq_wtlogin", vuser=160134033,
excluded 7 条；probe 四条分别复现 baseline 587B / strong -500004 / 112 1002 / 113 1002`。
