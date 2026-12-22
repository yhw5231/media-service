# B4 · 播放 / 弹幕 / 播放历史 / 收藏追剧 / 直播 接口还原（草稿）

> 目标客户端：腾讯视频 Android 手机版 `com.tencent.qqlive`。
> **版本事实（重要，先说清）**：
> * `temp/reverse/smali/smali_all/classesN/` = **9.04.90.32548**（本轮新增证据全部用它，行号以它为准；**33 个 dex 已全部反编译齐全**）。
> * `temp/reverse/smali/smali3/ temp/reverse/smali/smali5/ temp/reverse/smali/smali7/ temp/reverse/smali/smali8/ temp/reverse/smali/smali18/ temp/reverse/smali/smali21/ temp/reverse/smali/smali27/ temp/reverse/smali/smali29/` = **9.04.80.32490**（`docs/01..39` 的引用属于这一版）。
> * 用户点名要的 9.04.80 落在缺号 dex 上的部分（如播放历史 `classes8`），只能用 `temp/reverse/smali/smali8/`（9.04.80），文中已逐处标注。
> * 两版在 `tvkplayer/vinfo/d/j`、`vinfo/common/f`、`vinfo/ckey/CKeyFacade`、`vinfo/d/f`、`tvkplayer/tools/config/g` 上**行号一致**（已抽样核对），可互相引用。
> 本文只做静态分析 + 汇总已有实测文档，**不发请求**。

---

## 0. 结论速览

状态图例：✅ 结构已还原且可照写；⚠ 结构与调用点清楚、字段级未逐个核对；✖ 只知道路径/服务名，未还原 schema。

| # | 用途 | 方法 | 路径 / 主机 | 编码 | 鉴权 | 状态 |
|---|---|---|---|---|---|---|
| 1 | 点播播放信息 | POST（form） | `https://vv.video.qq.com/getvinfo` | `application/x-www-form-urlencoded` | `cKey`+`encryptVer`（+登录 Cookie） | ✅ |
| 2 | 同上备用入口 | 同上 | `vv6` / `bkvv6` / `testvv` / `prevv.video.qq.com/getvinfo` | 同上 | 同上 | ✅（协议同构，响应实测同值） |
| 3 | 校时 | GET | `https://vv.video.qq.com/checktime` | query（`otype=json`） | 无 | ✅ |
| 4 | 批量播放信息 | POST | `https://vv.video.qq.com/batchvinfo` | form | `cKey` | ⚠ |
| 5 | **广告**调度（旧文档误记为 CDN 调度） | GET | `https://vv.video.qq.com/getvmind?otype=xml&` | query | 无 | ⚠ |
| 6 | 广告 diff 调度 | GET | `https://vv6.video.qq.com/diffvmind` | query | 无 | ✖ |
| 7 | 专线（高轨） | GET | `https://vtrain.video.qq.com/tencent_video/videos`、`.../checktime` | query | 同 getvinfo | ✖ |
| 8 | 播前预鉴权（VOD/直播/伪直播） | TRPC | `/trpc.pre_auth.pre_auth_new.VideoPreAuthService/VideoPreAuth` | protobuf | 登录态 | ✅ 结构 |
| 9 | 预鉴权（另实现） | TRPC | `/trpc.pre_auth.hlw_pre_auth.PreAuthService/GetVideoPreAuth` | protobuf | 登录态 | ✖ |
| 10 | 付费权益（会员/配音/字幕/过滤） | TRPC | `/trpc.vipvideo.tpay_access.AuthAccess/{Auth,Dubbing,Subtitle,VIPFilter,KidsLearnEnglishEntrance}` | protobuf | 登录态 | ✖ |
| 11 | 会员清晰度资格 / 试用 | TRPC | `/trpc.definition_qualification.definition_qualification_send.DefinitionQualificationSend/{GetVipDefinitionInfo,GetVipDefinitionTryUse,GetVipDefinitionTryUseQuery,GetVipDefinitionTryUseConsume}` | protobuf | 登录态 | ✖ |
| 12 | 播放器附加数据 | TRPC | `/trpc.universal_backend_service.player_extra.PlayerExtraService/PlayerExtra` | protobuf | 登录态 | ✖（schema 未定位） |
| 13 | 弹幕总表（基础） | GET | `https://dm.video.qq.com/barrage/app/base/{vid}` | **gzip + protobuf** | 无 | ✅ |
| 14 | 弹幕分片 | GET | `https://dm.video.qq.com/barrage/app/segment/{vid}/{segmentName}` | gzip + protobuf | 无 | ✅ |
| 15 | 弹幕分片（TRPC 新版） | TRPC | `/trpc.msg_center.barrage_view_access.BarrageViewAccess/{GetDMSegmentInfo,GetLightDMSegmentInfo,GetOperationAccountDM}` | protobuf | 登录态（可选匿名） | ✅ 结构 |
| 16 | 弹幕配置/特效/互动 | TRPC | `/trpc.barrage.custom_barrage.CustomBarrage/{GetDMStartUpConfig,GetDMEffectConfig,GetInteract,GetUGCDMInfo,VoteAndGetVoteInfo}` | protobuf | 登录态 | ✖ |
| 17 | 弹幕屏蔽词 | TRPC | `/trpc.barrage.word_shield.WordShield/{GetWordShield,UpdateWordShield}` | protobuf | 登录态 | ✅ 结构 |
| 18 | 弹幕富媒体/表情 | TRPC | `/trpc.message.danmu_richdata.Richdata/{GetRichData,GetPublishInfo,CheckEmojiAuth}` | protobuf | 登录态 | ✖ |
| 19 | 单视频弹幕开关 | TRPC | `/trpc.danmu.danmu_switch_comm.DanmuSwitch/getVideoDanmuSwitch` | protobuf | 登录态 | ⚠ |
| 20 | 播放历史 | TRPC | `/trpc.video_history.interface_server.InterfaceService/{GetList,AddOrUpdate,Del,DelAll,GetBatch,GetUI,GetGuessFollow,DelGuessFollow}` | protobuf | 登录态 | ⚠ 路径齐、字段级缺 |
| 21 | 收藏 / 追剧资产 | TRPC | `/trpc.universal_backend_service.user_asset_list.UserAssetListService/{GetAssetList,AddAsset,DelAsset,UpdateAsset,BatchGetAsset}` | protobuf | 登录态 | ✅ 结构 |
| 22 | 追剧通知（关注） | TRPC | `/trpc.universal_backend_service.video_attent.AttentService/GetAttentList` | protobuf | 登录态 | ✖ |
| 23 | 融合关注（新） | TRPC | `/trpc.video_snsinfra.fusion_follow_read.FusionFollowReadClient/{QueryFollowList,CheckFollow}`；写：`...fusion_follow_write.../Follow` | protobuf | 登录态 | ✖ |
| 24 | 直播信息 | GET | `https://info.zb.video.qq.com/cgi-bin/getliveinfo`（`infozb6` / `bkinfozb6` / `test.zb`） | query（`otype`） | 部分需登录 | ✖ 参数未还原 |
| 25 | 进房 / 刷新直播数据 | TRPC | `/trpc.live_main_logic.live_enter_server.LiveEnterServer/{EnterLive,GetLiveConfig}`；`/trpc.ten_video_live.trpc_live_poll.LiveInfoService/refreshLiveData`；`/trpc.ten_video_live.trpc_live_poll.LiveDetailService/authenticate` | protobuf | 登录态 | ✖ |
| 26 | 离线缓存 | TRPC | `/trpc.universal_backend_service.cache_list.CacheListService/GetCacheListV2`、`.../GetPreDownloadCidList`；`/trpc.universal_backend_service.cache_right_check.DownloadRightCheckService/GetDownloadPlayStatus`；`.../CheckDownloadCopyrightService/checkDownloadCopyrightList` | protobuf | 登录态 | ✖ |

端点常量出处：`temp/reverse/smali/smali_all/classes15/com/tencent/qqlive/tvkplayer/tools/config/g.smali:194`（vv getvinfo）、`:346`（vv6）、`:235`（bkvv6）、`:201/:208`（test/pre）、`:272`（vtrain videos）、`:383/:422/:459/:496`（checktime）、`:913/:993`（batchvinfo）、`:644/:651/:683/:720`（getliveinfo 四入口）。
`getvmind` 的真实身份见 §8 备注：它挂在**广告**配置里（`temp/reverse/smali/smali_all/classes13/com/tencent/qqlive/qadconfig/adinfo/QAdServerInfoConfig.smali:29`，key = `aqad_common_media_server`），不是播放器 CDN 调度。

---

## 1. 一次完整观看的时序（`vid` → 出画面）

以「手机端 + 已登录 + 点播正片」为准。「必需」= 没有它就拿不到可播直链；「可省」= 重写客户端可以删。

| 步 | 请求 | 关键参数 | 必需? | 说明 / 证据 |
|---|---|---|---|---|
| ① | `GET /checktime?otype=json` | `otype=json` | **必需** | 只为了拿服务器时间校准 `cKey` 时间戳。响应形如 `QZOutputJson={"s":"o","t":1795907286,...}`（实测，见 §3.4）。客户端自己也用响应里的时间回写时钟：`temp/reverse/smali/smali_all/classes15/.../vinfo/d/h$a.smali`（9.04.80 为 `_off15` 同名文件，docs/18 §3.1 引 `:451/:466`） |
| ② | **本地**生成 `cKey` | `guid / vid / platform / sdtfrom / appVer / encryptVer / ts / int[3]` | **必需** | 不是网络请求。`encryptVer=2.0` 腿已复刻（`replica` 的 `ckey_native.py`），见 §4 |
| ③ | `GET/POST https://vv.video.qq.com/getvinfo` | 见 §3 参数总表 | **必需** | 唯一出流的接口。POST + form body（`h.smali:2750` 方法、`:2766` body 编码），头部只有 4 个（`j.smali:3036/3058/3069/3094`） |
| ④ | 拼直链 | `url + fn + "?vkey=" + fvkey` | **必需** | 见 §5.1；`br/fmt/sdtfrom` 可带可不带（CDN 不校验，`docs/34` §4） |
| ⑤ | CDN `GET`（Range 探测） | `Range: bytes=0-1023` | **必需** | 200/206 = 可播，403 = vkey 过期/不匹配（`docs/34` §2） |
| ⑥ | 弹幕 `GET https://dm.video.qq.com/barrage/app/base/{vid}` | 头 `Accept-Encoding: gzip` | 可省（无弹幕也能播） | `classes30/jl0/c.smali:487/513` |
| ⑦ | 弹幕 `GET .../barrage/app/segment/{vid}/{segmentName}` | 分片名来自 ⑥ 的 `segment_index` | 可省 | `classes30/jl0/d.smali:888/918` |
| ⑧ | `POST /trpc...video_history.interface_server.InterfaceService/AddOrUpdate` | 见 §7 | 可省 | 只影响「继续观看」列表 |
| ⑨ | `POST /trpc.video_history.../GetList` 或 `user_asset_list.../GetAssetList` | 见 §7 | 可省 | 首页/我的页数据 |
| ⑩ | 预鉴权 `VideoPreAuth` | 见 §6 表 | 可省（但对**付费片**是拿到试看/购买钩子的前置） | 不改变 `getvinfo` 是否能出流；付费判定最终仍由 `getvinfo` 的 `preview/td` 体现 |
| ⑪ | 播中 `getvmind` / 心跳上报 / `batchvinfo` 预取 | — | 可省 | 纯调度/埋点；`getvmind` 是广告侧接口（§0 备注） |
| ⑫ | vkey 过期重取 | 回到 ③（`retry=1`） | 需要时才做 | vkey ≈ 6h；403 时重取即可（`docs/34` §5） |

**最小可播集合 = ①②③④⑤**；其余全是体验/数据类，可后置。

---

## 2. `getvinfo` 参数总表（合并 docs/04 §2、docs/18 §2、docs/20、docs/26 §1）

行号取 `temp/reverse/smali/smali_all/classes15/com/tencent/qqlive/tvkplayer/vinfo/d/j.smali`（9.04.90），与 9.04.80 的 `_off15` 同号。

| 参数 | 必填 | 客户端取值 | 来源 / 证据 | 实测影响（匿名+手机端 cKey 2.0 腿） |
|---|---|---|---|---|
| `vid` | **是** | 资源 vid | `j.smali:2269` | 去掉 → `em=61`（`docs/18` §3.2） |
| `platform` | **是** | 手机端 `10201`；**打通用的值 `10303`** | `j.smali:2291` → `tools/baseinfo/a.f()` | 平台号本身不做准入（`docs/18` §4.3b 40 点交叉），但**必须与 cKey 内部 platform 一致**（`docs/20` §3：不一致 → `93.2`） |
| `sdtfrom` | **是** | `v1010`；**打通用 `v5000`** | `j.smali:2300` | 同上，与 cKey 同源即可 |
| `encryptVer` | **是** | `4.1`/`4.2`/`5.1`（`common/f.a()`）；**可通必用 `2.0`** | `j.smali:2410`；映射 `vinfo/common/f.smali:288/294/303/308` | 缺失 → `85.-100`；`4.2` → `85.-4`；`2.0/1.0` + 2.0 cKey → `s=o` |
| `cKey` | **是** | `libckeygenerator.so:GenCKey` 算法（**已纯 Python 复刻**，见 `docs/40` §5.3.2；长度随入参 176~230 字符） | `j.smali:2113`（全文件唯一的 `"cKey"` 字面量，紧跟 `Map.put`） | 缺 → `85.-12`；改一个字节 → `85.-12` |
| `defn` | 是（核心） | `sd/hd/shd/fhd/uhd` | `j.smali:2335` | 一次只回**一档** `vi`，全档位表在 `fl.fi`（`docs/20` §4） |
| `defnswitch` | 陪跑 | `1` | `j.smali:2324` | 无影响 |
| `charge` | 陪跑 | `isNeedCharge()?1:0` | `j.smali:2287` | `charge=1` 与 `0` 响应一致（`docs/26` §2） |
| `otype` | 陪跑 | 真机 `xml` | `j.smali:2244` | `json`/`xml` 都正常；缺省也能回 |
| `device` | 陪跑 | `0x21`=33 | `j.smali:2357` | 无影响 |
| `appVer` | 陪跑（文档旧称必需） | `9.04.80.32490` | `j.smali:2381` | 改版本号仍 `s=o`（`docs/20` §3） |
| `guid` | **是**（2.0 腿不校验内容） | 32 hex | `j.smali:2497` | cKey 用别的 guid 仍 `s=o` |
| `qimei` | 陪跑 | 36 hex | `j.smali:2506` | 空/假值无影响（`docs/26` §2、§7） |
| `devicemodel`/`osver`/`manufacturer` | 陪跑 | 机型/系统/厂商 | `j.smali:2515` | 无影响 |
| `screeninfo` | 陪跑 | `宽*高` | `j.smali:2481` | 无影响 |
| `viptype` | 陪跑 | `VipType.ordinal()`（0/1/2/3） | `j.smali:2443` | 写死 0 与 1/3 结果相同（`docs/26` §2） |
| `abuserid` | 陪跑 | AB 实验 id | `j.smali:2419` | 无影响 |
| `dsextinfo` | 陪跑 | native `getGlobalAccessibleNativeInfo(11)` | `j.smali:2493` | 无影响（值是编造串，`docs/26` §7） |
| `ipstack`/`newnettype`/`retry`/`flowid` | 陪跑 | 常量/会话 id | `j.smali:2357` 附近、`docs/18` §2.1 | 无影响 |
| `spgzip`/`dtype`/`clip` | 陪跑 | `1` / `1｜3` / `4` | `j.smali:1312/1333/1428` | 无影响 |
| `openid`/`access_token`/`pf`/`oauth_consumer_key` | 条件 | 有登录态才写 | `j.smali:2405`、`docs/18` §2.1 | 单靠参数不生效 |
| `drm`/`livedrm` | 陪跑 | asset 决定 | `docs/18` §2.1 | — |

### 2.1 手机端最小参数集（可直接复制；docs/20 实测打通）

`POST https://vv.video.qq.com/getvinfo`，`Content-Type: application/x-www-form-urlencoded`：

```text
otype=json&vid=<VID>&defn=<sd|hd|shd|fhd>&defnswitch=1&charge=0
&platform=10303&sdtfrom=v5000&device=33&appVer=9.04.80.32490
&guid=<32hex>&qimei=<36hex>&abuserid=<同 qimei>
&screeninfo=1080x1920&devicemodel=ONEPLUS A5000&osver=9&manufacturer=OnePlus
&viptype=0&encryptVer=2.0&cKey=<GenCKey 产出，长度随入参变化>
```

* 头部只发 4 个：`User-Agent: qqlive`、`Accept-Encoding: gzip`、`Host: vv.video.qq.com`、`Cookie`（有登录态才发）——`j.smali:3036/3058/3069/3094`。
* 成功判据：`{"s":"o","em":0,"exem":0,"vl":{"vi":[{...}]}}`，直链 = `vl.vi[0].ul.ui[0].url + fn + "?vkey=" + fvkey`（`docs/20` §1）。
* 该链路对**会员片给 `preview = td`（全长）**，与 web `getinfo` 只给 180s 试看不同（`docs/20` §6）。

### 2.2 与「网页端匿名 getinfo」并列对照（docs/13 实测可用，本轮未重跑）

| 项 | 手机端 `getvinfo`（docs/20） | 网页端 `getinfo`（docs/13） |
|---|---|---|
| 路径 | `POST /getvinfo` | `GET /getinfo` |
| 参数名 | `vid=`（单数） | **`vids=`（复数，也认单数）** |
| `platform` | `10303`（客户端常量 `10201`） | **`101001`**（`10201` → `em=93`） |
| `sdtfrom` | `v5000`（客户端常量 `v1010`） | `v1010` |
| `encryptVer` | **必须 `2.0`** | **不带**（带 `encryptVer` 会进加密分支，变成 cKey 判定器，docs/18 §4.1） |
| `cKey` | **必须**（真算法产物） | **不需要** |
| 附加参数 | `device/appVer/screeninfo/viptype/qimei/...` | `defnpayver=1`、`guid`、`tm`、`charge=0`、`host=v.qq.com` |
| `otype` | `json`（真机 `xml`） | `json` |
| 登录态 | 决定清晰度上限与是否试看 | 匿名可出 `s=o`（免费内容） |
| 直链 | `ul.ui[0].url + fn + ?vkey=` | `vl.vi[0].url + fn + ?vkey=`（结构同构） |
| 用途定位 | 想要**会员全长/高码率** | 免登录兜底、目录探测 |

```text
GET https://vv.video.qq.com/getinfo?vids=<VID>&platform=101001&sdtfrom=v1010
    &defnpayver=1&otype=json&defn=shd&guid=<32hex>&tm=<ts>&charge=0&host=v.qq.com
```

> 两套参数的**本质差异只有三处**：`platform/sdtfrom`、`encryptVer+cKey`、`vid(s)`。
> 重写客户端时建议两条腿都留：web 腿做匿名兜底，手机腿做会员画质。

---

## 3. ckey 与 vkey 的关系

### 3.1 分工（引用而非抄写）

| 项 | cKey | vkey / fvkey |
|---|---|---|
| 谁生成 | 客户端/网关用设备身份本地生成 | 上游 `getvinfo` 签发 |
| 出现在哪 | **请求参数** | **响应字段** `vl.vi[].fvkey` |
| 谁校验 | 上游 getvinfo | CDN |
| 对播放的影响 | 无 | 决定（无/错 → 403） |

详见 `docs/36`（cKey/vkey 归属）与 `docs/37`（客户端不做相等校验）：**客户端不比较 cKey 与 vkey**，`getvinfo` 响应里根本没有 cKey 字段。

### 3.2 什么时候必须带 cKey

* `getvinfo` **永远**要求 `encryptVer` + `cKey` 成对出现：缺 `encryptVer` → `85.-100`；缺 `cKey` → `85.-12`/`93.2`（`docs/18` §4.2）。
* `getinfo`（web 腿）：**不带 `encryptVer` 就不校验 cKey**；一旦带上 `encryptVer` 就进加密分支，等价于 cKey 判定器（`docs/18` §4.1 的 `93.2 / 85.-12 / 85.-4 / 85.-16` 四档）。
* `encryptVer` 版本矩阵（实测，`docs/20` §2）：

| encryptVer | cKey 来源 | 长度 | 结果 |
|---|---|---|---|
| **`4.2`（APK 默认）** | `libqimei.so:genCKey` | `--01` 前缀，长度随实参（959~1023） | **纯 Python 可实现且服务端接受**：`x5`=`vskey`（APK 内置 `vsAppkey` + RSA-3072 公钥本地解出）→ `server/ckey_qimei_pure.py` 生成 → `s=o em=0`（见 `docs/40` §5.3.5 与 §5.4） |
| `5.1` | （第三种变体，本仓库无） | — | ❌ 两种族都被拒（`libqimei→85.-12`、`libckeygenerator→85.-4`）；本 APK `encrypt_ver` 静态 `0x42`，运行时到不了 5.1 |
| **`2.0` / `1.0`** | **`libckeygenerator.so:GenCKey`**（纯 Python 复刻） | 176~230（随入参） | **`s=o / em=0`** ✅ |
| `4.1` | — | — | `85.-5` |
| `3.0` | — | — | `93.2` |

* 2.0 腿的绑定关系（`docs/20` §3）：`encryptVer` 强绑定、**请求侧 `platform` 必须与 cKey 内 platform 一致**；`vid/guid/qimei/appVer` **不绑定**。

### 3.3 vkey 有效期与 403

* `vi.ct = 21600`（6 小时）；实测旧链接 4.25h 仍 206、6.02h 已 403（`docs/34` §5）。
* vkey 与 `fn/path` 绑定，**同 fn 的多个 vkey 可互换**，不是一次性 token；换 fn/清晰度 → 403；`br/fmt/sdtfrom` 不参与鉴权（`docs/34` §2–§4）。
* 处理策略：403 一律**重取 `getvinfo`**（`retry=1`），不要在客户端缓存账号 token。

### 3.4 checktime 实测响应（本轮，lead 提供）

```http
GET https://vv.video.qq.com/checktime?otype=json
→ 200, 106 bytes
QZOutputJson={"s":"o","t":1795907286,"ip":"27.217.162.246","pos":"---","rand":"..."};
```

注意回包是 **JSONP**（`QZOutputJson={...};`），解析前要剥壳。

---

## 4. 响应解析

### 4.1 `vl.vi[]` 必需字段（手机端 JSON）

```json
{"s":"o","em":0,"exem":0,"flowid":"...",
 "vl":{"vi":[{"fn":"gzc_...f622.mp4","fvkey":"...","br":47,"ct":21600,
              "vh":486,"vw":706,"td":2485.87,"defn":"hd",
              "ul":{"ui":[{"url":"http://omex.tc.qq.com/.../svp_50069/"}]}}]},
 "fl":{"cnt":2,"fi":[{"name":"hd","br":47,"cname":"标清;(480P)","sb":1,"lmt":0}, ...]},
 "preview":2485,"td":2485.87}
```

| 字段 | 用途 | 备注 |
|---|---|---|
| `fn` / `fvkey` / `ul.ui[0].url` | 拼直链三件套 | 必须来自**同一次**响应，不能混档（`docs/37` §6） |
| `br` | 相对码率档，不是绝对 kbps | 判断画质要看 `vh/vw` 或 mp4 `tkhd`（`docs/26` §4） |
| `ct` | vkey 有效期（21600） | 缓存用 |
| `td` / `preview` | 总时长 / 可播时长 | `preview>=td` ≈ 全长；`preview=180` ≈ 试看 |
| `fl.fi[]` | **完整清晰度阶梯** | `sb=1` 才是「已订阅可播」；`lmt=1` = 会员限定（`docs/26` §3） |
| `defn`/`cname` | 档位名/中文名 | 中文名直接用上游 `cname`，不要自造（`docs/26` §5.2） |

### 4.2 错误码表（`em` / `exem` / `s`）

| 观测值 | 含义 | 证据 |
|---|---|---|
| `s=o, em=0, exem=0` | 成功 | `docs/20` §5 |
| `s=f, em=85, exem=-3` | cKey 校验失败族；客户端日志写作 **`ckey error, update clock`** | `docs/18` §3.1（`h$a.smali:451`） |
| `85.-12` | cKey 解不开（乱码/长度不对/非本系统产出） | `docs/18` §3.2 |
| `85.-4` | cKey 能解、vid 对得上，但最后一层校验不过（4.2/5.1 腿终点） | `docs/18` §3.2 |
| `85.-16` | cKey 内 vid 与请求 vid 不一致 | `docs/18` §4.2 B5 |
| `85.-5` | cKey 内整型参数越界（如 x6=10201） | `docs/18` §4.5 |
| `85.-100` | 带了 cKey 但**没带** `encryptVer` | `docs/18` §4.3b |
| `93.2` | 给了 `encryptVer` 但**没给** cKey（缺参数） | `docs/18` §4.1 A1 |
| `61.0` / `61.1` / `61.4` | 缺 vid / vid 查不到 / vid 格式非法（**在 cKey 校验之前**） | `docs/18` §4.4 |
| `em=93`（web getinfo，`platform=10201`） | 平台号不对 | `docs/13` §2 |
| HTTP `403` | CDN vkey 缺失/过期/不匹配 | `docs/34` §2 |
| HTTP `544` | CDN 收到畸形 vkey（如转小写） | `docs/34` §2 |

---

## 5. 弹幕（danmu）

### 5.1 URL 模板与请求

| 用途 | 模板 | 证据 |
|---|---|---|
| 弹幕总表 | `https://dm.video.qq.com/barrage/app/base/{vid}` | `temp/reverse/smali/smali_all/classes30/jl0/c.smali:487`（`String.format` → `:492`） |
| 弹幕分片 | `https://dm.video.qq.com/barrage/app/segment/{vid}/{segmentName}` | `temp/reverse/smali/smali_all/classes30/jl0/d.smali:888`（`String.format` → `:893`） |
| 测试/静态前缀（共 4 个常量） | `dm.video.qq.com/barrage/app/`、`dm.video.qq.com/test/barrage/app/`、`static.dm.video.qq.com/barrage/app/`、`static.dm.video.qq.com/test/barrage/app/` | `temp/reverse/smali/smali_all/classes22/com/tencent/qqlive/kmm/qmtpluginkitkmm/plugin/danmaku/dataprovider/QMTDanmuRequestUtil.smali:80 / 89 / 98 / 107` |

请求特征：
* **GET**，头部只有一个 `Accept-Encoding: gzip`：

```smali
# temp/reverse/smali/smali_all/classes30/jl0/c.smali:457-467
const-string/jumbo v2, "Accept-Encoding"
const-string/jumbo v3, "gzip"
invoke-interface {v1, v2, v3}, Ljava/util/Map;->put(...)Ljava/lang/Object;
```
* 调用：`HttpInterface->C6(url, headers, callback)`（`c.smali:513`；分片版 `d.smali:918`），**无参数、无鉴权、无签名**。
* 分片名不是「第几片」而是**服务端下发的 `segmentName` 字符串**：客户端先请求 base，用回包里的 `segment_index`（`Map<Long, DMSegmentIndex>`）逐个构造分片请求（`temp/reverse/smali/smali_all/classes30/jl0/c.smali:1036-1158`，其中 `getSegmentSpan()` → 段长、`DMSegmentIndex.getSegmentStart()/getSegmentName()` → 分片）。

### 5.2 返回体如何解码（关键结论）

**不是自有加密格式，而是 `gzip + protobuf`**。两步：

```smali
# temp/reverse/smali/smali_all/classes30/jl0/c$a.smali:92-100
invoke-static {p2}, Lcom/tencent/falco/utils/l;->b([B)[B                    # ① gunzip
invoke-static {p2}, Ltrpc/msg_center/platform/barrage_calculate/view/VideoDanmaku$DMCommentListResponse;->parseFrom([B)... # ② protobuf
```

① `com/tencent/falco/utils/l.b(byte[])` = GZIP 解压（`temp/reverse/smali/smali_all/classes28/com/tencent/falco/utils/l.smali:105-127`，内部 `a()` 用 `GZIPInputStream.read`，见同文件 `:38`）。
② 解压后直接喂 protobuf 生成的 `parseFrom`。

所以用 Python 复刻只需：

```python
raw   = requests.get(url, headers={"Accept-Encoding": "gzip"}).content
body  = gzip.decompress(raw)          # 若服务端已解压则直接用
rsp   = DMCommentListResponse.parse(body)   # 用 §5.3 的表建 .proto
```

### 5.3 弹幕消息字段（wire 生成，可直接写成 .proto）

`DMSegmentRequest`（TRPC `GetDMSegmentInfo` 的请求体，`temp/reverse/smali/smali_all/classes25/com/tencent/qqlive/protocol/pb/kmm/DMSegmentRequest$Companion$ADAPTER$1.smali:304-408`）：

| tag | 字段 | 类型 | 来源 |
|---|---|---|---|
| 1 | `vid` | string | 视频 id |
| 2 | `cid` | string | 专辑 id |
| 3 | `start_time` | int64 | 分片起点（秒） |
| 4 | `strategy` | string | `QMTDanmuRequestManager.M()` |
| 5 | `segment_name` | string | 分片名 |
| 6 | `error_report` | ErrorReport | 客户端错误上报 |

请求组装点（原始 smali，可直接照抄字段顺序）`temp/reverse/smali/smali_all/classes22/com/tencent/qqlive/kmm/qmtpluginkitkmm/plugin/danmaku/dataprovider/QMTDanmuSegProtectRequestModel.smali:8541-8589`：

```smali
iput-object v8, v3, ...DMSegmentRequest$Builder;->vid:Ljava/lang/String;
iput-object v10, v3, ...->cid:Ljava/lang/String;
iput-object v0, v3, ...->segment_name:Ljava/lang/String;
iput-wide v1, v3, ...->start_time:J
...->strategy / ...->error_report
```
服务名/方法名在同文件 `:82`、`:91`。

`DMComment`（单条弹幕，`temp/reverse/smali/smali_all/classes25/com/tencent/qqlive/protocol/pb/kmm/DMComment$Companion$ADAPTER$1.smali`，括号内为 adapter 行号）：

| tag | 字段 | 说明 |
|---|---|---|
| 1 | `ddw_comment_id` (1393) | 弹幕 id |
| 2 | `ddw_target_id` (1413) | 目标 id（=视频/话题 id） |
| 3 | `s_content` (1437) | **文本内容** |
| 4 | `ddw_uin` (1453) | 用户 uin |
| 5/6/7 | `dw_is_friend` / `dw_is_op` / `dw_is_self` (1469/1485/1501) | 关系标记 |
| **8** | **`dw_time_point`** (1517) | **出现时间点（秒）** |
| 9 | `dw_up_count` (1535) | 点赞数 |
| 10 | `ddw_post_time` (1553) | 发送时间 |
| 11/12/13 | `str_nick_name` / `str_head_url` / `str_qqhead_url` (1575/1595/1615) | 昵称/头像 |
| 15 | `dw_first_tag` (1651) | 首条标记 |
| **16** | **`highlight_color`** (1673) | 高亮色（`#RRGGBB`） |
| 17/18 | `str_hlw_level_pic` / `str_bubble_id` (1693/1713) | 等级图/气泡 |
| 19/20/21 | `str_danmu_back_pic` / `str_danmu_back_color` / `str_danmu_back_head_pic` (1733/1753/1773) | 背景图/背景色 |
| **22** | **`dw_hold_time`** (1789) | **停留时长** |
| 23 | `st_gift_info` (1807) | 礼物弹幕 |
| 25/26 | `vec_voice_data` / `vec_image_data` (1832/1845) | 语音/图片弹幕 |
| 27/28 | `dw_danmu_content_type` / `dw_priority` (1858/1876) | 内容类型/优先级 |
| 29/30 | `parent_comment` / `action_info` (1892/1904) | 回复/操作条 |
| 31 | `str_color_info_json` (1920) | 渐变/多色信息 |
| 39/40 | `data_key` / `vuid` (2066/2084) | 上报键/用户 id |
| 43 | `track_type` (2150) | 轨道类型（**滚动/顶部/底部**语义） |
| 51 | `reply_info` (2275) | 回复 |
| **53** | **`colors`** (2298) | `DanmakuColors`（文字/背景/描边，见下） |
| 54/55 | `barrage_quality` / `dm_affix` (2310/2322) | 质量/前后缀（如「xxx 赞了」） |

`DanmakuColors`（`tools/proto_dump.py` 输出，字段名为 adapter 里的真实字段名）：`1 text_outline`、`2 background`、`3 background_alpha`、`4 background_outline`、`5 text_colors[]`。

响应容器（adapter 行号）：

| 消息 | 字段 |
|---|---|
| `DMCommentListResponse`（`.../DMCommentListResponse$Companion$ADAPTER$1.smali`） | `1 comment_list[]`(556)、`3 emoji_animate_list[]`(580)、`4 lead_dm`(591)、`5 total`(607)、`6 count_to_display`(625)、**`8 segment_span`**(656)、**`9 segment_start`**(676)、`10 check_up_time`(696)；`7 segment_index` 为 map（legacy 版同名字段见 `temp/reverse/smali/smali_all/classes22/trpc/msg_center/platform/barrage_calculate/view/VideoDanmaku$DMCommentListResponse.smali:3890` 的 `segmentIndex_`） |
| `DMSegment`（`.../DMSegment$Companion$ADAPTER$1.smali`） | `1 comment_list[]`(233) |
| `DMSegmentIndex`（`.../DMSegmentIndex$Companion$ADAPTER$1.smali`） | `1 segment_start`(252)、`2 segment_name`(276) |
| `DMSegmentResponse`（`.../DMSegmentResponse$Companion$ADAPTER$1.smali`） | `1 segment`(287)、`2 response_type`(302)、`3 next_request_time`(318) ← 客户端据此排下一次拉取 |

### 5.4 弹幕开关 / 屏蔽词

| 功能 | 路径 | 请求/响应 |
|---|---|---|
| 单视频弹幕开关 | `/trpc.danmu.danmu_switch_comm.DanmuSwitch/getVideoDanmuSwitch` | `VideoDanmuSwitchRequest/Response`（`temp/reverse/smali/smali_all/classes22/.../danmaku/walls/DanmakuSwitchRequestHelper$ResponseHandler.smali:22/23`；路径在同目录 `DanmakuSwitchRequestHelper.smali:2886`） |
| 读屏蔽词 | `/trpc.barrage.word_shield.WordShield/GetWordShield` | 请求体**空**，响应 `1 word_shield_list (WordShieldList)`（`temp/reverse/smali/smali_all/classes22/.../danmaku/setting/filterkeywords/k.smali:2265/2270`） |
| 写屏蔽词 | `/trpc.barrage.word_shield.WordShield/UpdateWordShield` | `1 word_shield_list` → 响应 `1 code 2 err_msg`（同文件 `:468/473`） |
| 通用 TRPC 调用形态 | `new VBPBRequest(reqMsg, rspAdapter, serviceName, methodPath)` | `temp/reverse/smali/smali_all/classes22/.../filterkeywords/k.smali:2275` —— **重写客户端只需这一种调用封装** |

---

## 6. 预鉴权（付费/清晰度，可选链路）

| 服务 | 方法 | 请求字段（proto_dump） | 响应要点 |
|---|---|---|---|
| `trpc.pre_auth.pre_auth_new.VideoPreAuthService` | `VideoPreAuth` | `1 business_id`、`2 player_platform`、`3 video_info (Map)`、`4 extend_info (Map)` | `1 video_pay_status`、`2 old_vod_data`、`3 old_live_data`、`4 video_data`（内含 `player_pay_data_list`、`reward_info`、`reason_code`、`alert_info`） |

调用点：`temp/reverse/smali/smali_all/classes4/com/tencent/qqlive/kmm/player/plugin/kid/languagecardlist/auth/request/LanguageAuthKMMRequestModel.smali:611`（服务名）、`:616`（方法路径）。
`business_id` 的取值散落在 `docs` 之外，`app_vod_pre_auth / app_live_pre_auth / app_pseudo_live_pre_auth`（`tools/phone_strings.txt` 中的字符串常量）即三个业务位；**具体数值需真机抓包确认**（缺口 G3）。
另有一份并行的预鉴权实现 `trpc.pre_auth.hlw_pre_auth.PreAuthService/GetVideoPreAuth`（`tools/phone_strings.txt:274816`），用途相同，未还原。

---

## 7. 播放历史与收藏

### 7.1 播放历史（`trpc.video_history.interface_server.InterfaceService`）

`RequestType → 方法` 的映射是一张硬编码表（9.04.80，`temp/reverse/smali/smali8/com/tencent/qqlive/modules/vb/watchhistory/impl/y.smali:25/38/64/90/116/142`）：

| 枚举 | 路径 |
|---|---|
| `FETCH` | `/trpc.video_history.interface_server.InterfaceService/GetList` (`:38`) |
| `UPLOAD` | `.../AddOrUpdate` (`:64`) |
| `DELETE` | `.../Del` (`:90`) |
| `DELETE_ALL` | `.../DelAll` (`:116`) |
| `GET_UI` | `.../GetUI` (`:142`) |

服务名常量在 `:25`。另有 `GetBatch`（`temp/reverse/smali/smali8/.../watchhistory/impl/j.smali:1241/1246`）与 `GetGuessFollow/DelGuessFollow`（`classes29`，`tools/phone_strings.txt`）。

**能重写「继续观看」的最小信息**：
1. 拉列表：`GetList`（首页/分页）或 `GetBatch`（按 vid 批量补详情）；
2. 上报：`AddOrUpdate`（进入播放/退出/每 N 秒），字段至少要有 `vid`、`cid`、`播放进度秒`、`总时长`、`时间戳`；
3. 删除：`Del`（单条）/`DelAll`（清空）。

> ⚠ 本版 APK 的请求/响应 message 未定位到可解析的 proto 类（`proto_dump` 在 `smali8`/`smali29` 上命中 0 条），故 **`AddOrUpdate` 的字段编号仍是缺口 G1**。可行替代：先按 trpc 通用封包（`docs/15`）用「tag 猜测 + 真机抓包」标定；或直接以 `user_asset_list` 的资产接口承担「追剧」语义（见 7.2）。

### 7.2 收藏 / 追剧（`trpc.universal_backend_service.user_asset_list.UserAssetListService`）

请求/响应字段（wire 生成，均已在 adapter 中核对）：

| 消息 | 字段 | 证据 |
|---|---|---|
| `GetAssetListRequest` | `1 page`、`2 size`、`3 asset_type_filter[]`、`4 action_type_filter (AlbumSceneType)` | `temp/reverse/smali/smali_all/classes24/com/tencent/qqlive/protocol/pb/GetAssetListRequest$ProtoAdapter_GetAssetListRequest.smali:391 / 412 / 433-440 / 457-460` |
| `GetAssetListResponse` | `1 asset_list[]`、`2 has_next` | proto_dump（同上包） |
| `AddAssetRequest` | `1 asset_info[]`、`2 component_info` | proto_dump |
| `DelAssetRequest` / `UpdateAssetRequest` | `1 asset_list[] / asset_info[]`、`2 component_info` | proto_dump |
| `AssetInfo` | `1 base_info (AssetBaseInfo)`、`2 status (AssetStatus)` | proto_dump |
| `AssetBaseInfo` | `1 asset_id`、`2 asset_type (AssetType)`、`3 extra_info (Map)`、`4 ctime`、`5 own_count` | proto_dump |

`AssetType` 取值（`temp/reverse/smali/smali_all/classes24/com/tencent/qqlive/protocol/pb/AssetType.smali`，常量顺序 `:265` 起，数值逐条核对）：

| 值 | 枚举 | 含义 |
|---|---|---|
| 0 | `ASSET_TYPE_HOLDER` | 占位 |
| 1 | `ASSET_TYPE_VIDEO` | **单个视频（追剧常按集收藏时用）** |
| 2 | `ASSET_TYPE_COVER` | 封面/通用资源 |
| 3 | `ASSET_TYPE_COLUMN` | 栏目 |
| 4 | `ASSET_TYPE_LIVE` | 直播间 |
| 5 | `ASSET_TYPE_WX` | 微信侧 |
| 6 | `ASSET_TYPE_STAR` | 明星 |
| 7 | `ASSET_TYPE_TEAM` | 球队 |
| 8 | `ASSET_TYPE_PIDSET` | 剧集集合 |
| 9 | `ASSET_TYPE_FILM` | 电影 |
| 10 | `ASSET_TYPE_ALBUM` | **专辑/剧（追剧主用）** |
| 11 | `ASSET_TYPE_TOPIC` | 话题 |
| 12 | `ASSET_TYPE_EMOTION` | 情绪/表情 |

> 追剧（`asset_type=10` 专辑 + `action_type_filter`=追剧场景）配合 `GetAssetList(page,size)` 即可实现「我的追剧」列表；`own_count`/`ctime` 用来排序与显示「更新到第 N 集」。

### 7.3 关注类（追剧提醒）

| 服务 | 方法 | 状态 |
|---|---|---|
| `trpc.universal_backend_service.video_attent.AttentService` | `GetAttentList` | ✖ 未还原 |
| `trpc.video_snsinfra.fusion_follow_read.FusionFollowReadClient` | `QueryFollowList`、`CheckFollow` | ✖ 未还原 |
| `trpc.video_snsinfra.fusion_follow_write.FusionFollowWriteClient` | `Follow` | ✖ 未还原 |

这三者是「订阅/追剧提醒」的新旧两代实现，**与 `user_asset_list` 的收藏不是同一套数据**：收藏在本机账号维度，关注在社交维度。

---

## 8. 直播

| 接口 | 作用 | 状态 |
|---|---|---|
| `GET https://info.zb.video.qq.com/cgi-bin/getliveinfo`（`infozb6` / `bkinfozb6` / `test.zb`） | 拉直播流信息（对应点播的 `getvinfo`） | ✖ 参数未还原 |
| `/trpc.live_main_logic.live_enter_server.LiveEnterServer/EnterLive` | 进房：拿房间态、拉流地址、权限 | ✖ |
| `...LiveEnterServer/GetLiveConfig` | 进房配置 | ✖ |
| `/trpc.ten_video_live.trpc_live_poll.LiveInfoService/refreshLiveData` | 轮询刷新直播数据（在线人数/状态/带货等） | ✖ |
| `/trpc.ten_video_live.trpc_live_poll.LiveDetailService/authenticate` | 直播鉴权（付费/权限） | ✖ |

可用信息：`LiveInfoRequest = {1 live_identify}`、`LiveInfoResponse = {1 live_info}`（proto_dump，`protocol/pb` 包）。
`getliveinfo` 的 4 个 host 常量在 `temp/reverse/smali/smali_all/classes15/.../tools/config/g.smali:644/651/683/720`；与 `getvinfo` 同一套 `f$a` 构建器（`ipv4` / `dualstack` / `bk` / `test` 四槽），说明**参数族与 `getvinfo` 同构**（`otype`、`platform`、`sdtfrom`、`appVer`、`guid`），但本版 APK 的 `tvkplayer/vinfo` 下**没有 `live` 子包**（只有 `a/b/c/ckey/common/d/e`），直播请求已迁到 TRPC。

**备注（纠错）**：`docs/04` §6 把 `getvmind` 记为「CDN 调度」。本版证据显示它是**广告侧**接口：
`temp/reverse/smali/smali_all/classes13/com/tencent/qqlive/qadconfig/adinfo/QAdServerInfoConfig.smali:29` 把 `aqad_common_media_server` 指向 `https://vv.video.qq.com/getvmind?otype=xml&`（同文件 `:24` 是 key）。播放器侧 CDN 调度应以 `getvinfo` 响应里的 `ul.ui[]` 多 host 列表为准。

---

## 9. 客户端重写片段（Python 伪代码）

```python
import gzip, json, time, requests

VV = "https://vv.video.qq.com"

def checktime() -> int:
    """返回服务器时间（秒）。响应是 JSONP，必须剥壳。"""
    r = requests.get(f"{VV}/checktime?otype=json", timeout=5)
    txt = r.text.strip()
    if txt.startswith("QZOutputJson="):
        txt = txt[len("QZOutputJson="):].rstrip(";")
    return int(json.loads(txt)["t"])

def build_ckey(vid: str, guid: str, ts: int, encrypt_ver="2.0") -> str:
    """encryptVer=2.0 腿：libckeygenerator.so GenCKey 的算法实现。
    见 docs/11（算法还原）、docs/20 §1/§3（可用参数与绑定关系）、
    replica/server/ckey_pure.py（TEA-16 + 自定义 base64url，与 native 逐字节一致）。"""
    ...

def getvinfo(vid: str, guid: str, qimei: str, defn="fhd", *,
             platform="10303", sdtfrom="v5000", cookie=None, retry=0):
    ts = checktime()
    form = {                       # ← docs/20 实测打通的最小集
        "otype": "json", "vid": vid, "defn": defn, "defnswitch": "1",
        "charge": "0", "platform": platform, "sdtfrom": sdtfrom,
        "device": "33", "appVer": "9.04.80.32490",
        "guid": guid, "qimei": qimei, "abuserid": qimei,
        "screeninfo": "1080x1920", "devicemodel": "ONEPLUS A5000",
        "osver": "9", "manufacturer": "OnePlus", "viptype": "0",
        "encryptVer": "2.0", "cKey": build_ckey(vid, guid, ts),
        "retry": str(retry),
    }
    headers = {"User-Agent": "qqlive", "Accept-Encoding": "gzip"}
    if cookie:
        headers["Cookie"] = cookie
    r = requests.post(f"{VV}/getvinfo", data=form, headers=headers, timeout=10)
    return json.loads(r.content.decode("utf-8"))

def pick_playurl(resp, want_defn=None):
    """vi 只回请求的那一档；要别的档位就重新请求一次。"""
    assert resp.get("s") == "o", f"fail: em={resp.get('em')} exem={resp.get('exem')}"
    vi = resp["vl"]["vi"][0]
    url = vi["ul"]["ui"][0]["url"]          # 以 / 结尾
    return url + vi["fn"] + "?vkey=" + vi["fvkey"], vi["br"], resp.get("preview"), vi.get("td")

def play(vid, guid, qimei, defn="fhd", cookie=None):
    resp = getvinfo(vid, guid, qimei, defn, cookie=cookie)
    playurl, br, preview, td = pick_playurl(resp)
    # 403 = vkey 过期/不匹配 → 重取（vkey ≈ 6h，docs/34 §5）
    for attempt in range(2):
        r = requests.get(playurl, headers={"Range": "bytes=0-1023"}, timeout=10)
        if r.status_code in (200, 206):
            return playurl
        resp = getvinfo(vid, guid, qimei, defn, cookie=cookie, retry=1)
        playurl, *_ = pick_playurl(resp)
    raise RuntimeError("403 after re-fetch vinfo")
```

要点清单：
1. `checktime` → `cKey` 的 `ts` 必须用服务器时间（`docs/18` §3.1 客户端自己也在 `85.-3` 时回拨时钟）。
2. `platform/sdtfrom` 必须与 **cKey 内部**一致（`docs/20` §3）。
3. 一档一次请求；要 `sd/hd/shd/fhd` 就请求 4 次，或直接用 `fl.fi` 给用户选。
4. 只信 `s=o`；`s=f` 时看 `em.exem` 定位（§4.2 表）。
5. 弹幕可后置：`base` 拿 `segment_index`，再按 `segmentName` 拉分片，`gzip.decompress` + protobuf 解析（§5）。

---

## 10. 状态与缺口

### 10.1 本轮新增/更正的结论

| 项 | 结论 | 证据 |
|---|---|---|
| 弹幕不是私有加密格式 | **gzip + protobuf**，两步解码 | `classes30/jl0/c$a.smali:92/100`；`classes28/falco/utils/l.smali:105-127` |
| 弹幕分片名来源 | 服务端 base 响应里的 `segment_index[].segmentName`，不是序号 | `classes30/jl0/c.smali:1036-1158` |
| 弹幕有 TRPC 新版 | `BarrageViewAccess/GetDMSegmentInfo`，请求 6 个字段已还原 | `QMTDanmuSegProtectRequestModel.smali:82/91/8541-8589`；`DMSegmentRequest$...ADAPTER$1.smali:304-408` |
| `getvmind` 是广告接口 | key = `aqad_common_media_server`（更正 docs/04 §6） | `classes13/qadconfig/adinfo/QAdServerInfoConfig.smali:24/29` |
| 收藏 `asset_type` | 0..12 全部取值已定，专辑=10、视频=1 | `classes24/.../AssetType.smali:265-535` |
| `GetAssetList` 分页协议 | `page/size/asset_type_filter/action_type_filter` | `GetAssetListRequest$ProtoAdapter_...smali:391/412/433/457` |
| 直播已迁 TRPC | `tvkplayer/vinfo` 无 `live` 子包，只剩 `getliveinfo` host 常量 | `temp/reverse/smali/smali_all/classes15/.../vinfo/` 目录列表；`config/g.smali:644-720` |

### 10.2 缺口（按重写优先级）

| # | 缺口 | 影响 | 建议下一步 |
|---|---|---|---|
| G1 | 播放历史 `GetList/AddOrUpdate/GetBatch` 的**字段编号**未还原 | 「继续观看」无法精确重写（只能猜 tag） | 用 `docs/15` 的 trpc framer 抓一次真机包，或对 `temp/reverse/smali/smali8/.../watchhistory/impl/*` 做字段级人工读（`y.smali` 只给了路径表） |
| G2 | 直播 `getliveinfo` 参数表 / `EnterLive` schema | 直播链路基本空白 | 优先解 `EnterLive`（TRPC 比 CGI 好逆）；`getliveinfo` 按 `getvinfo` 参数族猜，再真机对照 |
| G3 | `VideoPreAuth.business_id` 的具体取值 | 付费/试看钩子接不上 | 真机抓 `business_id`，或从 `app_vod_pre_auth` 常量所在类反查 |
| G4 | `PlayerExtra`、`CacheListService`、`DownloadRightCheckService` 的 schema | 离线下载/播放器附加数据缺失 | 这些服务的 request 类不在 `protocol/pb` 命名空间，需先按服务名定位 proto 包 |
| G5 | `exem=-4` 的确切校验项（4.2/5.1 腿） | 只能用 2.0 腿，无法用官方 `encryptVer` | 见 `docs/18` §6.3/§8，需要真机成功样本做字节级对照 |
| G6 | 弹幕 `track_type` / `dw_danmu_content_type` 的枚举值 | 弹幕位置（滚动/顶部/底部）只能按 tag 43 猜语义 | 读 `TrackType` 枚举类并核对渲染侧用法 |
| G7 | `qimei` 真值（当前库为空/假值） | 实测无影响，但长期使用有风控风险 | 按 `docs/27`/`docs/30` 用账号注册的真 QIMEI |

### 10.3 复用已有文档的边界

* 播放参数与 ckey/vkey：`docs/04`、`docs/18`、`docs/20`、`docs/26`、`docs/34`、`docs/36`、`docs/37`（本文只做合并与更正，未重测）。
* ckey 算法：`docs/11`（arm64 反汇编）、`docs/19`（`libqimei` 复刻卡点）、`replica/server/ckey_native.py`。
* TV 端 XML 形态与自动适配：`docs/35`。
* 本文新增：弹幕完整链路（URL/解码/proto）、TRPC 服务清单与字段级证据、`asset_type` 表。
