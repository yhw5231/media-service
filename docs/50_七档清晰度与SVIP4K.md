# 50 · 七档清晰度与 SVIP 4K 取流

> **2026-12-22 勘误（见 [docs/61](61_SVIP4K仍1080P根因与修复.md)）**：本文 §3 的参数矩阵只测了
> 基础参数和上一轮猜测的字段，没有覆盖官方 VOD feature 追加的 `defnpayver/playctrl/sphls/spvideo`
> 等能力声明，且当时没有可用的真实 SVIP 账号。后续反编译与在线对照证明：缺 `defnpayver=1` 时上游
> 不启用付费清晰度分支；账号权益仍是最终开关，但「4K 与请求参数无关」的结论不成立。实现与验证以
> docs/61 为准，下面保留原始调研记录。

> 结论先说：
>
> 1. 腾讯视频的清晰度标识**不止 5 档**。官方手机 APK 的枚举是
>    `msd/sd/hd/shd/fhd/fhd10m/fhd_hfps/hdr/hdr10/dolby/uhd/suhd`，
>    网页播放器 `hevcDefinitionSettings` 给出的常规阶梯是
>    **`sd/hd/shd/fhd/hdr10/uhd/suhd` 七档**。
> 2. 其中 **`uhd`（超清SDR 4K）和 `suhd`（臻彩MAX 4K）是两档 SVIP 4K**，
>    `hdr10` 是 HDR 臻彩视界（1080P HDR，VIP 档）。
> 3. `getvinfo` 的 `fl.fi` 是「**当前账号登录态可见**」的档位表：VIP 号看不到 SVIP 的 4K 档，
>    所以 `fl.fi` 里只有 2~4 档，看起来像"这部片只有两档"（docs/23 §8.5 同样结论）。
> 4. 4K **不是参数问题**：`defn=uhd/suhd` + `hdr10enh/4k_flag/drm/viptype/charge/defnswitch`
>    全矩阵实测都不能把 4K 档变出来（§3）。4K 的开关是**账号的 SVIP 权益**。
> 5. 本仓库现在会：**始终把 7 档全部列给客户端**（每档带 `available/requires/url/reason`），
>    并**主动逐档请求**（包括没被 `fl.fi` 声明的付费档），拿到 4K 就返回 4K 直链，
>    拿不到就如实回"该档需要 SVIP"——不再把低档地址冒充高档。

---

## 1. 七档口径（证据）

### 1.1 官方 APK 的清晰度枚举

`temp/dumps/tools/phone_strings.txt`（手机 APK 字符串 dump）里有一条完整枚举说明：

```
清晰度的标识，枚举如下：流畅 180P为msd，流畅 270P为sd，标清 480P为hd，准高清 720P为shd，
高清SDR 1080P为fhd，高清SDR 1080P 高码率为fhd10m，高清SDR 1080P 高帧率为fhd_hfps，
HDR为hdr，HDR臻彩视界为hdr10，杜比视界为dolby，超清SDR 4K 为uhd，臻彩MAX 4K为suhd。
相关状态：available_definitions、current_definition
```

对应 `replica/server/quality.py` 的 `DEFN_ORDER / DEFN_LEVEL`。

### 1.2 网页播放器的档位表

`https://v.qq.com/x/cover/<cid>.html` 的 `playerConfig` 里有：

```json
"hevcDefinitionSettings": [
  {"definition":"sd","frameRates":[30],"enableHdr":false},
  {"definition":"hd","frameRates":[30],"enableHdr":false},
  {"definition":"shd","frameRates":[30],"enableHdr":false},
  {"definition":"fhd","frameRates":[30],"enableHdr":false},
  {"definition":"uhd","frameRates":[30,60],"enableHdr":false},
  {"definition":"hdr10","frameRates":[30],"enableHdr":true},
  {"definition":"suhd","frameRates":[30,60],"enableHdr":true}
]
```

以及硬件解码黑名单里的同一组档位：

```
["sd","hd","shd","fhd","hdr10","uhd","suhd"]
```

### 1.3 smali 里的"臻彩"判定

`classes15/.../tvkplayer/api/vinfo/TVKNetVideoInfo.smali` 的
`isZhenCaiShiTingDefinition()` 只把 `hdr10` 和 `suhd` 判为"臻彩视听"：

```smali
const-string/jumbo v2, "hdr10"
const-string/jumbo v2, "suhd"
```

即：**7 档里有两档是"臻彩/4K"级**（`uhd` 4K SDR、`suhd` 4K HDR），与用户口径一致。

---

## 2. 以《尚公主》为例的实测

`cid=mzc002001w361jz`，EP1 `vid=n3371za9efh`（搜索接口 `MbSearchHttp` 取到，85 集）。

用账号池里的 VIP 号（`vip_type=1`）逐档请求 `getvinfo`（platform=10303 / sdtfrom=v5000 /
encryptVer=4.2 / Cookie `vqq_vusession`+`vqq_vuserid`），`fl.fi` 实际返回：

| 请求 defn | 实际下发 | fl.fi 档位表 |
|---|---|---|
| sd / hd | hd(54) | hd(54,lmt0,sb1) / shd(89,lmt0,sb1) / fhd(182,lmt1,sb1) |
| shd | shd(89) | 同上 |
| fhd | fhd(182) | 同上 |
| uhd | **降级 shd(89)** | 同上（**没有 uhd 项**） |
| hdr10 | **降级 shd(89)** | 同上（没有 hdr10 项） |
| suhd | **降级 shd(89)** | 同上（没有 suhd 项） |

同一 vid 换平台结果一致：

| platform / sdtfrom | encryptVer | 结果 |
|---|---|---|
| 10303 / v5000（手机） | 2.0 / 4.2 | `s=o`，档位表同上 |
| 10503 / v6133（TV） | 4.2 | `s=o`，档位表同上 |
| 101001 / v1010（网页） | 2.0 | `s=o`，档位表同上 |

> 注意：`fl.fi` 会随登录态/风控变化。同一账号在 8:05 还能看到 `fhd(182,lmt1,sb1)`，
> 8:23 再请求就只剩 `hd/shd`——所以"这部片有几档"必须以**本次响应**为准，
> 不能用历史结论硬编码。

### 2.1 为什么 `fl.fi` 里没有 4K

`fl.fi` 是"当前登录态可用档位表"（docs/23 §8.5）。VIP 号请求时，SVIP 档会被服务端
**直接裁掉**，而不是标 `lmt=2, sb=0`。于是：

* 匿名/VIP 视角：2~4 档（sd/hd/shd/fhd）；
* SVIP 视角：7 档（多出 hdr10/uhd/suhd）。

---

## 3. 4K 逆向：参数矩阵（全部无效）

为了排除"少传了某个 4K 开关"，对 `uhd/hdr10/suhd` 做了参数矩阵（平台 10303/10503/101001，
ckey 2.0/4.2，带账号 Cookie）：

| 变体 | 结果 |
|---|---|
| 基准 `defn=uhd` | 降级 shd，`fl.fi` 无 uhd |
| `hdr10enh=1` | 无变化 |
| `4k_flag=1` / `4k_flag=1&drm=1` | 无变化 |
| `viptype=3`（谎报 SVIP） | 无变化（服务端认 Cookie 里的账号权益，不认客户端上报） |
| `isvip=1` | 无变化 |
| `charge=1` | 无变化 |
| `defnswitch=0` | 无变化 |
| `encryptVer=4.2`（APK 默认腿） | `s=o`，但档位表仍无 4K |
| TV 平台 10503/v6133 + 4.2 | 无变化 |
| 网页平台 101001/v1010 | 无变化（网页还被 `defnDecoratorControllerConfig` 限制"更高清请移步客户端"） |

**结论：4K 的开关不是参数，是账号的 SVIP 权益。** 换 ckey 协议、换平台、补 flag 都不会
把 `sb=0`/缺失的档变成可播。

> 这与 docs/23 的结论一致：`lmt/sb` 只有在登录态正确时才有意义；而 SVIP 档在 VIP 号上
> 根本不会出现在表里。

---

## 4. 实现：始终返回 7 档

### 4.1 数据模型

`replica/server/quality.py`：

```python
DEFN_ORDER = ("sd", "hd", "shd", "fhd", "hdr10", "uhd", "suhd")
FOUR_K_DEFNS = ("uhd", "suhd")          # 两档 SVIP 4K
DEFN_LEVEL = {"sd":0,"hd":0,"shd":0, "fhd":1,"hdr10":1, "uhd":2,"suhd":2}
```

* `clean()` 支持别名：`4K/2160p → uhd`、`臻彩/臻彩视界/臻彩视听 → hdr10`、
  `臻彩MAX 4K → suhd`、`1080p → fhd`；
* `allow_dynamic=True` 时保留上游的真实标识（`msd/fhd10m/fhd_hfps/hdr/dolby/8k` 等），
  不会被别名折叠成别的档。

### 4.2 档位事实（`quality_ladder.summarize`）

新增字段（每档都带）：

| 字段 | 含义 |
|---|---|
| `declared` | 本次 `fl.fi` 里有没有这一档 |
| `available` | 是否**真的**拿到了这一档的独立直链（`true/false/null`） |
| `requires` | `""` / `vip` / `svip` |
| `level` | 0 免费 / 1 VIP / 2 SVIP |
| `is_4k` | 是否 4K 档 |
| `url` / `fn` / `vkey` | 该档直链（实测拿到才有） |
| `reason` / `reason_code` | 不可用原因（`not_declared` / `downgraded` / `upstream_error`） |

汇总字段：

```json
{
  "defn_list":      [ ... ],       // 只含"上游声明过 / 实测拿到"的档（给播放器列表用）
  "all_defns":      [ ...7 档... ], // 完整 7 档，含看不到的 SVIP 4K
  "four_k_defns":   ["uhd","suhd"],
  "available_4k":   [],            // 真正拿到直链的 4K 档
  "svip_required":  ["uhd","suhd"],// 需要 SVIP 才能拿到的档
  "max_defn":       "fhd",
  "defn_summary":   "标清(480P)/准高清(720P)/高清SDR(1080P)，最高 高清SDR(1080P)",
  "quality_note":   "请求 臻彩MAX 4K(4K HDR)，当前登录态没有该档权限，上游实际下发 高清SDR(1080P)"
}
```

### 4.3 解析接口：默认按需取流，可选全量探测

`POST /api/v1/parse/link` 默认 `probe_all=false`：先请求指定 `defn`，成功即停止，不可用时才逐级向下回退。响应仍保留上游声明的清晰度列表；客户端选择其他档位时再请求对应直链，未预取直链不会删除高清晰度选项。`probe_all` 是接口请求参数，系统设置中没有该开关。

以下是显式传入 `probe_all=true` 时的全量探测流程；如需忽略已有的单档缓存，同时传入 `force=true`：

1. 先按请求档向下试，找到可播档；
2. 再把 `fl.fi` 里**剩下的档（含比请求档更高的 fhd/hdr10/uhd/suhd）**各请求一次；
3. 付费档（fhd/hdr10/uhd/suhd）**即使 `fl.fi` 没声明也直接试一次**——
   拿得到就是真 4K，拿不到就留下上游的降档原因；
4. 返回 `qualities[]`（7 档，每档 url/available/requires/reason）。

全量探测响应示例（VIP 号请求 `defn=suhd, probe_all=true`）：

```json
{
  "code": 0,
  "requested_defn": "suhd",
  "served_defn": "fhd",
  "available_4k": [],
  "svip_required": ["uhd", "suhd"],
  "qualities": [
    {"defn":"hd",   "available":true,  "requires":"",     "url":"https://.../hd.mp4?vkey=..."},
    {"defn":"shd",  "available":true,  "requires":"",     "url":"https://.../shd.mp4?vkey=..."},
    {"defn":"fhd",  "available":true,  "requires":"vip",  "url":"https://.../fhd.mp4?vkey=..."},
    {"defn":"hdr10","available":false, "requires":"vip",  "reason":"上游实际下发 shd..."},
    {"defn":"uhd",  "available":false, "requires":"svip", "reason":"...（该档需要 SVIP 账号）"},
    {"defn":"suhd", "available":false, "requires":"svip", "reason":"...（该档需要 SVIP 账号）"}
  ]
}
```

### 4.4 网关：`probe_all`

`POST /api/v1/gateway/vinfo` 增加 `probe_all`（或 `all`）开关，打开后同样把 7 档写进
`data.all_defns`；默认关闭以节省上游请求。

---

## 5. 手机端"清晰度选择"的完整列表来自哪里（逆向结果）

`getvinfo` 的 `fl.fi` **不是**面板数据源：它是"当前登录态可见"的裁剪表，VIP 号看不到
SVIP 的 4K 档（实测同一账号 8:05 还有 `fhd(182,lmt1,sb1)`，8:23 只剩 `hd/shd`）。
手机端播放器"清晰度选择"里**没权限也会显示**的那些档，来自专门的清晰度权益接口：

| 项 | 值 |
|---|---|
| service | `trpc.video_definition_auth.app_definition_auth.DefinitionService` |
| method | `/com.tencent.qqlive.protocol.pb.DefinitionService/GetDefinitionsPanel` |
| 配套 | `getVideoDefinitionAuthInfo`（单档鉴权）、`getSuperResolutionAuthInfo`（超分） |
| 请求 | `GetDefinitionsPanelPayInfoRequest { map<string,string> video_info = 1 }` |
| 响应 | `GetDefinitionsPanelPayInfoResponse` |

`video_info` 的 key（`VipDefinitionInfoRequestKMMModel.smali`）：
`cid` / `vid` / `select_def` / `need_def_try` / `videoAuthScene` / `play_platform` /
`newDefinitionPanel` / `play_time`。

响应结构（`classes24/com/tencent/qqlive/protocol/pb/`）：

```text
GetDefinitionsPanelPayInfoResponse
  free_defintion_section : DefinitionInfoSection   // 免费档区块
  pay_definition_section : DefinitionInfoSection   // 付费档区块（没权限也在这里）
  title / title_color / use_new_ui

DefinitionInfoSection
  definitions : List<Definition>
  title / experience_title / pay_button

DefinitionInfoItem            // 旧版面板（GetVipDefinitionInfo）的 item
  definition_key / need_pay / pay_tip_text / pay_tip_text_color / bg_color / select_color

Definition
  value(=defn) / l_name / s_name / need_auth / auth_type / vip_icon / tip / pc_mark
```

即：**免费档 + 付费档两个 section**，付费 section 里的档带 `need_pay` 与
`pay_tip_text`（"SVIP"角标），这就是"没有权限播的也会显示"的来源。

### 5.1 线上调用现状（未打通）

| 目标 | 结果 |
|---|---|
| `POST https://pbaccess.video.qq.com/<service>/<method>`（JSON / PB / TRPC 帧 / `trpc-*` 头） | 一律 `{"ret":10401,"msg":"unknow error."}` |
| `https://a.video.qq.com/<service>/<method>` | `404`（stgw） |
| `https://vd6.l.qq.com/<service>/<method>` | `{"errCode":-7610,"retMsg":"无效的cgi"}` |

说明它走的是 App 内 `IVBPBService`（`VBPBRequestConfig` 的 domain/url + 请求头里的
`qqlive_head` RequestHead / trans-info 签名 + 域名调度），不是 pbaccess 的普通透传。
要 100% 复刻面板，还差 **RequestHead（guid/qimei/登录态/平台/签名）与 PB 域名配置**；
这条链路与 `docs/15` 里"帧已通、路由未找到"是同一个卡点。

### 5.2 当前的替代方案（已实现）

拿不到面板接口时，服务端仍然把 **7 档全量**返回（`all_defns` / `qualities`），
每档带 `declared / available / requires / is_4k / url / reason`：

* 免费/已购档：给真实直链；
* `fhd/hdr10`：标 `requires=vip`；
* `uhd/suhd`：标 `requires=svip`，并在 `reason` 里写"该档需要 SVIP 账号"。

客户端据此就能画出和官方一样的"7 档 + 锁"面板，只是"锁"的依据是本地等级表 +
`fl.fi` 的 `lmt/sb`，而不是面板接口的 `need_pay`。

---

## 6. 真正拿到 4K 需要什么

**一个 SVIP 账号。** 代码路径已经完整：

* 选号：`defn` 等级 ≥ 2 时按 `need_level=2` 优先挑 SVIP 号（`accounts.select`）；
* 请求：`defn=uhd/suhd` + `encryptVer=4.2` + 手机/TV/网页三平台对比取档位最全的响应；
* 判定：只有 `served_defn == 请求档` 才把直链挂到该档，否则记 `downgraded`。

把 SVIP 号加进账号池（管理端「扫码登录」→ 手机 QQ 扫码），再按需请求 `defn=uhd` 或 `defn=suhd` 取得相应 4K 直链。需要一次验证两档 4K 时，显式传入 `probe_all=true, force=true`，两档均成功后可看到 `available_4k: ["uhd","suhd"]`。

> 本项目不提供、也不应该提供绕过会员/付费的能力（README §6）。4K 档拿不到时，
> 服务端会明确回"需要 SVIP"，而不是拿低档地址冒充。

---

## 7. 回归

```powershell
cd replica
python -m unittest test_quality_7tier -v     # 7 档模型、按需取流与 SVIP 4K（离线）
python -m unittest test_parse_quality test_gateway_platform -q
```

`test_quality_7tier` 覆盖：

* `DEFN_ORDER` 是官方 7 档、`uhd/suhd` 需要 SVIP；
* 别名（`4K/臻彩MAX 4K/1080p`）解析；
* HTTP 入口默认只取所选档，仍保留 7 档选项；1080P、HDR 与两种 4K 均可按需请求；
* 上游声明 7 档时，`probe_all` 把 **7 档直链全部返回**；
* 请求 `suhd` 时返回 4K 直链、`available_4k == ["uhd","suhd"]`；
* 上游只有 4 档（VIP 视角）时，4K 两档**标记为 locked + 原因，不产生假直链**。

---

## 8. 复现脚本

```powershell
# 搜《尚公主》拿 cid/vid
python temp\debug\probe_shang3.py

# 逐档看 fl.fi（手机/TV/网页 × 2.0/4.2）
python temp\debug\probe_quality.py
python temp\debug\probe_42.py
python temp\debug\probe_tv.py

# 端到端：解析接口返回 7 档
python temp\debug\e2e.py
```
