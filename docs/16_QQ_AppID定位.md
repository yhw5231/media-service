# 16 · 腾讯视频 QQ 互联 AppID 定位（静态证据链 + 在线实测）

> 目标：从官方签名 APK 静态读出腾讯视频真实使用的 **QQ 互联 appid**，用于构造 QQ 扫码授权 URL。
> 结论先行：**appid = `101795054`**（QQ 开放平台应用名 `腾讯视频`）。
> 版本：`com.tencent.qqlive` 9.04.90.32548（versionCode 0x7f24 = 32548）
> 证书：`CN=kody,OU=multimedia,O=tx,L=shenzhen`，`md5(certDER)=106409a8f91a970d58beb2263ce7550f`

---

## 1. 结论

| 项 | 值 |
|---|---|
| QQ 互联 appid | **101795054** |
| 平台注册名（`graph.qq.com/oauth2.0/get_app_info` 实查） | 腾讯视频 |
| 应用内 scheme | `tencent101795054`（AndroidManifest 已注册） |
| 登录 PB 里的 `LoginToken.app_id` | `"101795054"`（字面量硬编码，见 §4.2） |
| WX appid（同源配置，非本任务） | `wxca942bbff22e0e51` |

顺带纠正两个先前误判：

* `1103201619`（此前猜测值）→ QQ 侧应用名是 **「待受け＆時計ヴィジェット」**（日本表盘小部件），与腾讯视频无关。
* `100498506` → QQ 侧应用名 **「腾讯视频App」**，是**另一个** QQ 互联应用（另有独立 scheme `tencent100498506` 注册在同一 `AuthActivity` 上），不是当前版本登录实际使用的 appid。
* `100703379` → **「联合测试（MSDKdemo）」**，即 `qwallet100703379`，与视频业务无关。

---

## 2. 完整调用链（classes8 / classes32 / classes29 / classes9）

```
VBLogin.I()                                        classes8  com/tencent/qqlive/modules/vblogin/VBLogin.smali:1234
  └ d$a.F(VBLogin)                                 classes8  com/tencent/qqlive/modules/vblogin/d$a.smali:224
     └ d1.a().b() → IVBQQLoginConfig               classes8  com/tencent/qqlive/modules/vb/loginservice/d1
        └ o$d.getLoginAppID()                      classes8  com/tencent/qqlive/modules/vb/loginbusiness/o$d.smali:30
           └ IVBLoginBusinessConfigService.getQQAppId()J   接口，classes8 .../IVBLoginBusinessConfigService.smali:36
              └ VBLoginBusinessConfigServiceImpl.getQQAppId()J   ★ 唯一实现
                                                   classes32 com/tencent/qqlive/component/login/VBLoginBusinessConfigServiceImpl.smali:1305
                 └ y61.c.k()J                      classes29 y61/c.smali:2854  → iget field j
                    └ field j 赋值               classes9  fe4/b.smali:59   const-wide/32 v10, 0x61144ee (= 101795054)
```

### 2.1 入口：`VBLogin.I()`

`temp/reverse/dex/_off/classes8/com/tencent/qqlive/modules/vblogin/VBLogin.smali:1234`

```smali
.method public I()Ljava/lang/String;
    .registers 2
    .line 1
    invoke-static {p0}, Lcom/tencent/qqlive/modules/vblogin/d$a;->F(Lcom/tencent/qqlive/modules/vblogin/d;)Ljava/lang/String;
    move-result-object v0
    return-object v0
.end method
```

### 2.2 `d$a.F()` 只做「取 raft 配置对象」

`temp/reverse/dex/_off/classes8/com/tencent/qqlive/modules/vblogin/d$a.smali:224`

```smali
.method public static F(Lcom/tencent/qqlive/modules/vblogin/d;)Ljava/lang/String;
    .registers 1
    sget-object p0, Lcom/tencent/qqlive/modules/vb/loginservice/d1;->a:Lcom/tencent/qqlive/modules/vb/loginservice/d1;
    invoke-virtual {p0}, Lcom/tencent/qqlive/modules/vb/loginservice/d1;->a()Lcom/tencent/qqlive/modules/vb/loginservice/n;
    move-result-object p0
    if-eqz p0, :cond_13
    invoke-interface {p0}, Lcom/tencent/qqlive/modules/vb/loginservice/n;->b()Lcom/tencent/qqlive/modules/vb/loginservice/IVBQQLoginConfig;
    move-result-object p0
    if-eqz p0, :cond_13
    invoke-interface {p0}, Lcom/tencent/qqlive/modules/vb/loginservice/IVBQQLoginConfig;->getLoginAppID()Ljava/lang/String;
    move-result-object p0
    goto :goto_14
```

### 2.3 `IVBQQLoginConfig.getLoginAppID()` 的唯一实现 `o$d`

`o$d` 是 `o.b()` 里的匿名类（smali 的 `o$d` 即 `o$1`/匿名内部类），实现类在 classes8：

`temp/reverse/dex/_off/classes8/com/tencent/qqlive/modules/vb/loginbusiness/o$d.smali:30`

```smali
.method public getLoginAppID()Ljava/lang/String;
    .registers 3
    const-class v0, Lcom/tencent/qqlive/modules/vb/loginbusiness/IVBLoginBusinessConfigService;
    invoke-static {v0}, Lcom/tencent/raft/raftframework/RAFT;->get(Ljava/lang/Class;)Ljava/lang/Object;
    move-result-object v0
    check-cast v0, Lcom/tencent/qqlive/modules/vb/loginbusiness/IVBLoginBusinessConfigService;
    invoke-interface {v0}, Lcom/tencent/qqlive/modules/vb/loginbusiness/IVBLoginBusinessConfigService;->getQQAppId()J
    move-result-wide v0
    invoke-static {v0, v1}, Ljava/lang/String;->valueOf(J)Ljava/lang/String;
    move-result-object v0
    return-object v0
.end method
```

> 注意：接口方法签名是 **`getQQAppId()J`（long）**，不是 `Ljava/lang/String;`。先前按 String 签名检索因此漏掉了实现类。

接口声明：`temp/reverse/dex/_off/classes8/com/tencent/qqlive/modules/vb/loginbusiness/IVBLoginBusinessConfigService.smali:36`

```smali
.method public abstract getQQAppId()J
.end method
```

### 2.4 唯一实现：`VBLoginBusinessConfigServiceImpl`（classes32）

`temp/reverse/dex/_off32/com/tencent/qqlive/component/login/VBLoginBusinessConfigServiceImpl.smali:5,10-14,1305`

```smali
.class public Lcom/tencent/qqlive/component/login/VBLoginBusinessConfigServiceImpl;
.super Ljava/lang/Object;
# interfaces
.implements Lcom/tencent/qqlive/modules/vb/loginbusiness/IVBLoginBusinessConfigService;

.annotation runtime Lcom/tencent/raft/raftannotation/RServiceImpl;
    bindInterface = {
        Lcom/tencent/qqlive/modules/vb/loginbusiness/IVBLoginBusinessConfigService;
    }
.end annotation

.method public getQQAppId()J
    .registers 3
    .line 1
    invoke-static {}, Ly61/b;->a()Ly61/c;      # 全局配置单例
    move-result-object v0
    invoke-virtual {v0}, Ly61/c;->k()J          # ← QQ appid 取值处
    move-result-wide v0
    return-wide v0
.end method
```

* 全 APK 33 个 dex 中 `IVBLoginBusinessConfigService` 只出现在 classes8（接口+调用方）、classes16（raft 服务入口表）、classes32（实现类），**实现唯一**。
* RAFT 注册链：`classes16 com/tencent/raft/transform/RaftServiceEntryMap.smali:2855` 把接口名映射到 `qqlive_modules_vb_loginbusiness_IVBLoginBusinessConfigServiceEntry`。

### 2.5 取值器 `y61.c.k()` → 字段 `j`

`temp/reverse/dex/_off29/y61/c.smali`（Kotlin data class，腾讯侧下发的「OpenSDK/App 配置」载体，共 26 个 final 字段）

```smali
# 字段声明（c.smali:24 / :26）
.field public final j:J
.field public final k:J

# c.smali:2854
.method public final k()J
    .registers 3
    .line 1
    iget-wide v0, p0, Ly61/c;->j:J
    .line 2
    .line 3
    return-wide v0
.end method
```

字段↔getter 全表（`y61/c` 的 22 个 getter，用于反推 §2.6 的构造实参位置）：

| getter | 返回 | 字段 | 构造实参（见 §2.6） |
|---|---|---|---|
| `a()` | String | `m` | `"com.tencent.qqlive"` |
| `b()` | String | `d` | `"release64"` |
| `e()` | String | `e` | `""` |
| `f()` | String | `h` | `"10503"` |
| `g()` | String | `i` | `"10303"` |
| `h()` | String | `f` | base64 大串 #1 |
| `i()` | String | `g` | base64 大串 #2 |
| `j()` | String | `y` | `""` |
| **`k()`** | **J** | **`j`** | **`0x61144ee` = 101795054 ★ QQ appid** |
| `l()` | I | `b` | `0x7f24` = 32548（versionCode） |
| `m()` | String | `c` | `"9.04.90.32548"`（versionName） |
| `n()` | String | `l` | `"wxca942bbff22e0e51"`（WX appid） |
| 其余 `o..v` | Z | `a,p,v,w,o,q,u,t` | 布尔开关 |

> 字段 `k:J`（=`0x2dc8b5` = 3000501）**没有对应 getter**，全 APK 无读取点，属废弃/保留位。

### 2.6 字面量源头：`fe4/b.a(Application)`（classes9）

`temp/reverse/dex/_off9/fe4/b.smali:5`，这是唯一构造 `y61/c` 的地方（全 33 dex 扫描确认，见 §5），构造后立刻通过 `y61/b.e()` 写成单例。

```smali
.method public static a(Landroid/app/Application;)V
    .registers 30
    .line 1
    new-instance v15, Ly61/c;
    ...
    const/4 v1, 0x0                        # a  (boolean)
    const/16 v2, 0x7f24                    # b  (int)    = 32548
    const-string/jumbo v3, "9.04.90.32548" # c  versionName            (:24)
    const-string/jumbo v4, "release64"     # d  buildType
    const-string/jumbo v5, ""              # e
    const-string/jumbo v6, "TTBHiUGQh3+R..."  # f  (base64, appkey 类材料)
    const-string/jumbo v7, "LJjFRSaHxv9dA..." # g  (base64)
    const-string/jumbo v8, "10503"         # h
    const-string/jumbo v9, "10303"         # i
    const-wide/32 v10, 0x61144ee           # j  = 101795054   ★ (:59)
    const-wide/32 v12, 0x2dc8b5            # k  = 3000501     (:64)
    const-string/jumbo v14, "wxca942bbff22e0e51"  # l  WX appid  (:69)
    const-string/jumbo v16, "com.tencent.qqlive"
    move-object/from16 v28, v15            # 暂存单例对象        (:79)
    move-object/from16 v15, v16            # m  包名
    const/16 v16..v25, 0x1/0x0             # n..w 十个布尔
    const-string/jumbo v26, ""             # x
    const-string/jumbo v27, ""             # y
    invoke-direct/range {v0 .. v27}, Ly61/c;-><init>(ZILjava/lang/String;Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;JJLjava/lang/String;Ljava/lang/String;ZZZZZZZZZZLjava/lang/String;Ljava/lang/String;)V   (:137)
    ...
    invoke-static {v0, v1, v2}, Ly61/b;->e(Ly61/a;Landroid/app/Application;Ly61/c;)V   (:168)
.end method
```

* 构造函数形参序 = 字段声明序：`Z a, I b, String c..i(7个), J j, J k, String l, String m, Z n..w(10个), String x, String y`；
  `v10` 是第 10 个实参（第一个 `J`）→ 落 `field j` → `k()` 返回它 → `getQQAppId()` 返回 `101795054`。
* 配置单例写入点：`temp/reverse/dex/_off29/y61/b.smali:12`（`field public static d:Ly61/c;`）、`:162`（`e(...)`）、`:177`（`sput-object p2, Ly61/b;->d:Ly61/c;`）；`y61/b.a()`/`b()` 即返回该字段。

### 2.7 闭环：这个 appid 最终确实交给官方 QQ SDK

`temp/reverse/dex/_off/classes8/com/tencent/qqlive/modules/vb/loginservice/QQOpenLogin.smali:239,281`

```smali
iget-object v0, p0, ...QQOpenLogin;->a:Lcom/tencent/qqlive/modules/vb/loginservice/IVBQQLoginConfig;
invoke-interface {v0}, ...IVBQQLoginConfig;->getLoginAppID()Ljava/lang/String;   # = "101795054"
move-result-object v0
...
invoke-static {v0, v2}, Lcom/tencent/tauth/Tencent;->createInstance(Ljava/lang/String;Landroid/content/Context;)Lcom/tencent/tauth/Tencent;
```

另一条同源路径（服务化封装，值相同）：
`VBLoginBusinessService.getQQAppId()J`（classes8 `.../loginbusiness/VBLoginBusinessService.smali:2331`）
→ `VBLogin.b.I()` → 上面 §2.1~2.6 → `loginservice/v2.f(String)`（`Long.parseLong`，`v2.smali:952`）→ 101795054。

---

## 3. 静态「同值复用」交叉验证

同一个值在其它模块被硬编码，全部一致指向 `101795054`（这些点互不依赖上面的 config 链）：

| 位置 | 片段 | 用途 |
|---|---|---|
| `temp/reverse/dex/_off32/pc1/j.smali:6294,6312` | `const-wide/32 v6, 0x61144ee` → `String.valueOf` → `iput-object v4, LoginToken$Builder;->app_id:Ljava/lang/String;` | 登录 PB 的 `app_id` 字段 |
| `temp/reverse/dex/_off32/oc1/f.smali:5308` | `const-wide/32 v3, 0x61144ee` → `String.valueOf` | 同上（另一条 jce/pb 组装） |
| `temp/reverse/dex/_off32/com/tencent/qqlive/component/yuewen/TencentVideoReaderHost.smali:1756` | `const-wide/32 v9, 0x61144ee` | 读小说宿主登录态 |
| `temp/reverse/dex/_off14/com/tencent/qqlive/qqvideocmd/FakeLoginHandler.smali:408` | `const-string/jumbo p1, "101795054"` | 命令行/调试登录 |
| `temp/reverse/dex/_off14/kn5/a.smali:2876` | `const-string/jumbo v1, "101795054"` | 同上（另一处） |
| `temp/reverse/dex/_off33/i15/d0.smali:362` | `const-string/jumbo v4, "101795054L"` → `TVKUserInfo.setOpenApi(openId, accessToken, "101795054L", "qzone")` | 播放器 openapi 身份 |

---

## 4. 与 AndroidManifest / 资源的关系

### 4.1 Manifest 里的 `tencent<appid>` scheme

`AndroidManifest.xml` 解出（`tools/axml.py`，见 §6）：

```
  4113  <activity name="com.tencent.tauth.AuthActivity" exported launchMode=2 noHistory>
  4114    <intent-filter>  ACTION_VIEW + DEFAULT + BROWSABLE
  4121      <data scheme="tencent100498506">    ← 老/另一个 QQ 互联应用「腾讯视频App」
  4124    </intent-filter>
  4125    <intent-filter>  ACTION_VIEW + DEFAULT + BROWSABLE
  4131      <data scheme="tencent101795054">    ← ★ 与静态 appid 一致
  4134    </intent-filter>
  4136  </activity>
```

`qwallet100703379`（`AndroidManifest` 3831 行）是 QQ 钱包支付回调域，属另一体系。

### 4.2 没有走 `resources.arsc`

appid 既不是 `R.string` 也不是 `assets` 配置：全 33 dex 中 `"101795054"` 作为字符串常量只出现在 classes14（1 个池条目，被 `qqvideocmd/FakeLoginHandler.smali:408` 与 `kn5/a.smali:2876` 两处引用）与 classes33（`"101795054L"`，`i15/d0.smali:362`）；作为 `const-wide/32` 立即数出现在 classes9（配置构造）、classes10/32/33。资源表未参与，故无需 `resources.arsc` 解析。

---

## 5. 全量 dex 扫描（确保没有第二个 appid 来源）

* 类型定义定位（自写 dex 头解析 `tools/_findclass.py`）：`Ly61/b;`、`Ly61/c;` **只在 classes29.dex** 定义。
* `new-instance ..., Ly61/c;` 全量检索：仅 `classes9/fe4/b`（另 5 个已反汇编 dex 中 0 命中）。
* 立即数字节扫描（`const-wide/32` 的 4 字节小端 `EE 44 11 06` = 101795054）：
  `classes9(1) classes10(2) classes32(3) classes33(2)`；值均为同一 appid，无其它候选。
* 接口实现唯一性：`IVBLoginBusinessConfigService` 为 classes8(接口)/classes16(raft entry)/classes32(实现)，`getQQAppId` 实现仅 classes32 一处。

---

## 6. 在线实测（匿名 GET，未登录任何账号）

### 6.1 生成授权 URL

```python
sign = md5("com.tencent.qqlive" + "_" + "106409a8f91a970d58beb2263ce7550f" + "_" + str(int(time.time())))
url = ("https://openmobile.qq.com/oauth2.0/m_authorize?client_id=101795054&pf=openmobile_android"
       f"&sign={sign}&time={ts}&display=mobile&response_type=token"
       "&redirect_uri=auth%3A%2F%2Ftauth.qq.com%2F&cancel_display=1&switch=1&compat_v=1&style=qr")
```

HTTP 200，返回一个带 `var src = "..."`（`\x3F`/`\x3D` 转义）的跳转页，解转义后：

```
https://xui.ptlogin2.qq.com/cgi-bin/xlogin?appid=716027609&pt_3rd_aid=101795054&daid=381
  &pt_skey_valid=0&style=35&force_qr=1&autorefresh=1&s_url=http%3A%2F%2Fconnect.qq.com
  &refer_cgi=m_authorize&ucheck=1&fall_to_wv=1&redirect_uri=auth%3A%2F%2Ftauth.qq.com%2F
  &client_id=101795054&pf=openmobile_android&response_type=token&sign=<sign>&switch=1
  &time=<ts>&h5sig=<服务端追加>&loginty=7
```

`appid=716027609` 是 QQ 互联 PTLogin 的固定前端 appid（与业务 appid 无关），业务 appid 走 `pt_3rd_aid`。

### 6.2 无头浏览器（Edge `--headless=new` + CDP，移动 UA 430×900）

`tools/_qq_qr_shot.py` 打开上面的 URL，等页面跳转后读 DOM：

```
href   : https://xui.ptlogin2.qq.com/cgi-bin/xlogin?...&pt_3rd_aid=101795054&...
iframe : https://openmobile.qq.com/oauth2.0/m_authlist?...&pt_3rd_aid=101795054&...
         https://xui.ptlogin2.qq.com/cgi-bin/xlogin?...&pt_3rd_aid=101795054&...
img    : https://xui.ptlogin2.qq.com/ssl/ptqrshow?s=8&e=0&appid=716027609&type=0&t=0.789...
         &u1=http%3A%2F%2Fconnect.qq.com&daid=381&pt_3rd_aid=101795054    ← ★
截图   : docs/screenshots/qq-login-qr.png  (860×1800, 70 KB)
```

### 6.3 ⚠️ 关于 `pt_3rd_aid` 这条"实测"的可信度（重要）

`pt_3rd_aid` 是**回显**参数，不是独立校验：把 `client_id` 换成任意值，服务端都原样回显（实测 `1103201619` → `pt_3rd_aid=1103201619`；`100498506` → `100498506`；签名故意写错成 32 个 0 也照旧返回 200 并回显）。所以它只能证明"URL 拼对了、模板可用"，**不能**证明 appid 归属。

真正的独立在线校验用 QQ 开放平台的应用信息接口：

```
GET https://graph.qq.com/oauth2.0/get_app_info?appid=<id>
```

| appid | 返回 |
|---|---|
| **101795054** | `{"ret":0,"msg":"","name":"腾讯视频"}` ★ |
| 100498506 | `{"ret":0,"msg":"","name":"腾讯视频App"}` |
| 1103201619 | `{"ret":0,"msg":"","name":"待受け＆時計ヴィジェット"}`（先前误判值） |
| 100703379 | `{"ret":0,"msg":"","name":"联合测试（MSDKdemo）"}`（qwallet 域） |
| 1109999999 | `{"ret":100008,"msg":"client id is illegal"}` |

即：静态链给出的 `101795054` 在腾讯侧登记名恰为 **腾讯视频**，与 APK 主体一致 → 判定成立。

---

## 7. 复现命令

```powershell
# 1) 从 APK 抽 dex（33 个）
python tools\_extract_dex.py

# 2) 反汇编关键 dex（每个 20-40s）
java -Xmx3g -jar temp\tools_bin\baksmali.jar d temp/apk/_apk\dex\classes32.dex -o _off32
java -Xmx3g -jar temp\tools_bin\baksmali.jar d temp/apk/_apk\dex\classes29.dex -o _off29
java -Xmx3g -jar temp\tools_bin\baksmali.jar d temp/apk/_apk\dex\classes9.dex  -o _off9

# 3) 取证 grep
.\tools\rgs.ps1 -Pattern 'getQQAppId' -Path '_off32' -Context 6
.\tools\rgs.ps1 -Pattern 'const-wide/32 v10, 0x61144ee' -Path 'temp/reverse/dex/_off9\fe4\b.smali'

# 4) 解 Manifest（AXML）
python tools\_decman.py          # → temp/apk/_apk\AndroidManifest.decoded.xml

# 5) 出码 + 无头截图 + 抓 pt_3rd_aid
python tools\_qq_qr_shot.py      # → docs\screenshots\qq-login-qr.png

# 6) 应用名交叉验证
python tools\_qq_appinfo2.py     # graph.qq.com/oauth2.0/get_app_info
```

证据文件已归档到 `temp/evidence/_evidence/login/qqappid/`：
`classes9_fe4_b.smali`（字面量）、`classes32_VBLoginBusinessConfigServiceImpl.smali`（唯一实现）、
`classes29_y61_c.smali` / `classes29_y61_b.smali`（配置载体与单例）、`classes8_o_d.smali`、
`classes8_IVBLoginBusinessConfigService.smali`、`classes8_QQOpenLogin.smali`、`live_m_authorize.html`。

---

## 8. 一句话备查

> `client_id=101795054`，`pt_3rd_aid=101795054`，签名 `md5("com.tencent.qqlive_" + "106409a8f91a970d58beb2263ce7550f" + "_" + ts)`，
> 值来自 `classes9 fe4/b.smali:59` 的 `const-wide/32 v10, 0x61144ee`，经 `classes32 VBLoginBusinessConfigServiceImpl.getQQAppId()` 与
> `classes29 y61/c.k()` 两条 smali 落到 `VBLogin.I()`；`graph.qq.com` 侧登记名 = 腾讯视频。
