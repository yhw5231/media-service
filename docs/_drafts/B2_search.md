# B2 搜索 / 联想 / 热搜 / 推荐信息流 / 短视频流 接口逆向

> **状态**：草稿（可据此重写客户端）｜**目标**：腾讯视频 Android 手机版 **9.04.90.32548**（`com.tencent.qqlive`）｜2026-11-29
>
> **引用源约定（重要）**
> - 本文 smali 引用**唯一**来源是 `temp/reverse/smali/smali_all/classesN/`（= 9.04.90.32548）。
> - `temp/reverse/smali/smali3/ temp/reverse/smali/smali5/ temp/reverse/smali/smali7/ temp/reverse/smali/smali8/ temp/reverse/smali/smali18/ temp/reverse/smali/smali21/ temp/reverse/smali/smali27/ temp/reverse/smali/smali29/` 是**另一版本 9.04.80.32490** 的反编译，
>   类名与行号都不同（例：请求参数模型在 9.04.90 是 `model/v0.smali`，9.04.80 是 `model/e0.smali`）。**本文不引用其行号**。
> - 实测样本：`temp/evidence/_evidence/mbsearch_qyn.json`（庆余年，280122 B）、`temp/evidence/_evidence/mbsearch_news.json`（新闻，298928 B），
>   由 `temp/evidence/_evidence/p1.py` / `p7.py` 用**最小 body** `{"query":…,"page_num":0,"page_size":N}` 抓取 → 属"实测"。
> - protobuf 字段号来自 `python tools\proto_dump.py <smali根> <包片段>`，并对 `encode(ProtoWriter,Msg)` 逐条人工核对。
>   ⚠️ `proto_dump.py` 的正则只认 `iget-object`，**会漏/错 int 字段**；凡涉及 int 的字段号本文一律按人工核对结果写。

---

## 0. 结论速览

| # | 用途 | 方法 | 路径 | 编码 | 鉴权 | 状态 |
|---|---|---|---|---|---|---|
| 1 | **搜索主接口** | POST | `https://pbaccess.video.qq.com/trpc.videosearch.mobile_search.HttpMobileRecall/MbSearchHttp?origin=1` | **JSON** | 无（匿名可，`Origin/Referer` 必带） | **实测** |
| 2 | 结果补充分集/播放源 | POST | `https://pbaccess.video.qq.com/trpc.videosearch.search_cgi.http/load_playsource_list_info?origin=1` | JSON | 无 | 静态还原 |
| 3 | 搜索联想词 | POST | `/trpc.videosearch.smartboxServer.SugRecall/GetSug` | **protobuf** | 无，但需 `auth_info.app_id="3168"` | 静态还原（线上探测被网关拒） |
| 4 | 热搜榜 | POST | `/trpc.videosearch.hot_rank.HotRankServant/HotRank` | **protobuf** | 无 | 静态还原（同上） |
| 5 | 搜索行为上报 | POST | `https://pbaccess.video.qq.com/trpc.videosearch.client_search_report.ClientReportHttp/ReportHttp` | JSON | 无 | 静态还原 |
| 6 | 关注流刷新（追剧卡） | POST | `/trpc.channel.foru.ForUService/RefreshForYouChasing` | **protobuf** | 需登录态（建议） | 静态还原 |
| 7 | 短视频批量信息 | POST | `/trpc.feeds.trpc_short_video_card.BatchShortVideo/batchShortVideoInfo` | **protobuf** | 无 | 静态还原 |
| 8 | 短视频状态查询 | POST | `/trpc.feeds.trpc_short_video_card.BatchShortVideo/batchVideoStatus` | **protobuf** | 无 | 静态还原 |

- 3/4 的 host 是 `pbaccess.video.qq.com`，由 PB 传输层 `PBCall` 统一封装
  （`temp/reverse/smali/smali_all/classes19/com/tencent/video/search/business/model/j0.smali:2114`、`:2266`）。
  直接手搓 body 会得到网关 `10401 未知 cgi` / `func-ret != 0` —— **必须构造正确的 protobuf 消息**。
- 本机实测唯一跑通的是 #1，且它是纯 JSON（不需要 trpc 握手、不需要 ckey/qimei）。

---

## 1. 搜索主接口 `MbSearchHttp`

### 1.1 请求行

| 项 | 值 | 证据（`temp/reverse/smali/smali_all/classes19/…`） |
|---|---|---|
| Method / URL | `POST …/HttpMobileRecall/MbSearchHttp?origin=1` | `video/search/business/model/SearchResultModel.smali:2263` |
| 调用点 | `SearchResultModel.i(v0, Continuation)`（= `requestSearchResultRaw`） | 同文件 `:2247` |
| Content-Type | `application/json` | `:2395` |
| Body | `SearchResultModel.c(v0) → ByteArray`（`JsonObject.toString().encodeToByteArray()`） | `:2400` / 方法体 `:510` |
| headers | `SearchRequestHeadersKt.a(url, query) → Map` | `:2416` |
| 发送 | `PlatformHttp_androidKt.a(url, contentType, body, headers, cont)` | `:2432` |

### 1.2 Headers（9.04.90 实际拼装）

| Header | 值 | 证据（`video/search/business/network/SearchRequestHeadersKt.smali`） |
|---|---|---|
| `Origin` / `Referer` | `https://v.qq.com` | `:43`+`:48` / `:68`（复用同一常量） |
| `Accept` | `application/json` | `:88`+`:93` |
| `origin` | `.qq.com` | `:113`+`:118` |
| `trpc-trans-info` | `{"trpc-env":""}` | `:154`+`:159` |
| `skp_mode` / `is_chase_drama_turn_off` | `0` / 追加开关 | `:176`+`:181` / `:198` |
| `Cookie` | `vdevice_qimei36=<…>` | `:1595`、`:1618` |
| `uk` | 仅当 URL 含 `MbSearchHttp` 且 Cookie 无 `uk`：`uk=UsKey.getUsKey("query="+query)` | `:1764`（判据）、`:1808`、`:1839`、`:1870` |

> **实测**：只要 `Content-Type` + `Origin` + `Referer` 就够；`trpc-trans-info`/`skp_mode`/`uk`/`vdevice_qimei36`
> 在匿名最小请求下可全不发（`temp/evidence/_evidence/p1.py` 未发，仍得 `data.errcode=0`）。

### 1.3 Body —— 客户端实际参数全集（16 个 key，全部静态确认）

`SearchResultModel.c()` 逐个 `put`（行号均指 `SearchResultModel.smali`）：

| # | key | 类型 | 取值链 | 默认 | 行号 |
|---|---|---|---|---|---|
| 1 | `query` | String | `v0.e()`→字段 `a` | 调用方 | `:531` |
| 2 | `pagenum` | int | `v0.b()`→`b` | **0** | `:557` |
| 3 | `pagesize` | int | `v0.c()`→`c` | **15** | `:583` |
| 4 | `queryFrom` | int | `v0.f()`→`d` | **0** | `:609` |
| 5 | `filterValue` | String | `v0.a()`→`e` | **`""`** | `:619` |
| 6 | `sceneId` | int | `v0.g()`→`f` | **0** | `:653` |
| 7 | `searchDatakey` | String | `v0.h()`→`g` | **`""`** | `:663` |
| 8 | `preQid` | String | `v0.d()`→`h` | **`""`** | `:681` |
| 9 | `isneedQc` | bool | 硬编码 `TRUE` | `true` | `:699` |
| 10 | `version` | String | 硬编码 | **`"26022601"`** | `:713`+`:718` |
| 11 | `clientType` | int | 硬编码 | `0` | `:739` |
| 12 | `uuid` | String | `this.a`（实例字段） | 可 `""` | `:749` |
| 13 | `retry` / `serverTimeout` | int | 硬编码 | `0` / `0` | `:763` / `:773` |
| 14 | `featureList` | String[] | `u0.e()`→`u0.a`；`SearchResultModel.d(JsonArrayBuilder)` | 见下 | `:792` / `:248` |
| 15 | `extraInfo` | Object | `{"appVersion": u0.c()}`；`SearchResultModel.e(JsonObjectBuilder)` | 版本名 | `:811` / `:374` |

> 标量 1–13（`retry`+`serverTimeout` 同格），复合 14–15 → 合计 **16 个 key**。

- `featureList` 默认 10 项（硬编码，`video/search/business/model/u0.smali:24`~`:69`）：
  `DEFAULT_FEFEATURE, PC_SHORT_VIDEOS_WATERFALL, PC_WANT_EPISODE_V2, PC_WANT_EPISODE, WARMING_UP_PLAY_VIEW,
  ECO_PLAY, KIDS_KNOWLEDGE_ENTRY, ENABLE_MINI_PROGRAM_YOUKU_IOS, VIP_GOODS_CARD, RECOMMEND_AI_QUERY`
- `extraInfo.appVersion`：`SearchResultModel.smali:463` 调 `u0.c()`；`u0.smali:18714` 是该 getter，`:24081` 落到 `getVersionName()`。
- 参数模型 `video/search/business/model/v0.smali`：字段 `:12`~`:28`（`a`…`i`，`i`=`transInfo:[B`，**不进 body**）；
  缺省值 `:97`~`:183`（pagenum=0、**pagesize=15**（`:113` `const/16 v3, 0xf`）、queryFrom=0、filterValue=`""`(`:135`)、
  sceneId=0、searchDatakey=`""`、preQid=`""`）；`toString()` 标签 `:1024`~`:1176`。

**客户端真实 JSON（还原）**

```json
{"query":"庆余年","pagenum":0,"pagesize":15,"queryFrom":0,"filterValue":"","sceneId":0,
 "searchDatakey":"","preQid":"","isneedQc":true,"version":"26022601","clientType":0,"uuid":"",
 "retry":0,"serverTimeout":0,
 "featureList":["DEFAULT_FEFEATURE","PC_SHORT_VIDEOS_WATERFALL","PC_WANT_EPISODE_V2","PC_WANT_EPISODE",
   "WARMING_UP_PLAY_VIEW","ECO_PLAY","KIDS_KNOWLEDGE_ENTRY","ENABLE_MINI_PROGRAM_YOUKU_IOS",
   "VIP_GOODS_CARD","RECOMMEND_AI_QUERY"],
 "extraInfo":{"appVersion":"9.04.90.32548"}}
```

**服务端对 key 名的容忍度（实测 + 回显证据）**

| 请求 body | 结果 |
|---|---|
| `{"query":"新闻","page_num":0,"page_size":10}` | HTTP 200 / 298928 B / `data.errcode=0`（`temp/evidence/_evidence/p1.py`） |
| `{"query":"庆余年","page_num":0,"page_size":10}` | HTTP 200 / 280122 B / `data.errcode=0`（`temp/evidence/_evidence/p7.py`） |

即 `page_num/page_size`（下划线）与客户端 `pagenum/pagesize` **都能识别**，服务端会归一化。
证据：响应 `data.normalList.itemList[4].videoInfo.dataKey` 内嵌服务端回显的 `vnReq`（URL 解码）：

```
vnReq={"query":"庆余年","filterValue":"","pageNum":0,"queryFrom":102,"sceneId":0,"searchDataKey":"",
       "preQid":"","isNeedQc":true,"version":"26022601","pageSize":15,
       "adRequestInfo":"","sdkRequestInfo":""}
```

→ 回显用**驼峰** `pageNum/pageSize`，多出 `adRequestInfo`/`sdkRequestInfo`（客户端不发），
且 `queryFrom=102`（客户端默认 0）——**说明服务端补默认值**，最小 body 也能拿到完整结构；
`queryFrom` 语义与 102 的来源 **未确认**。

### 1.4 响应顶层 `data`（`temp/evidence/_evidence/mbsearch_qyn.json` 全字段）

| 路径 | 类型 | 样本值 / 说明 |
|---|---|---|
| `ret` / `msg` | int / str | `0` / `""` ← **外层 trpc 信封**，非业务码 |
| `data.errcode` / `data.errmsg` | int / str | `0` / `""` ← 业务码 |
| `data.normalList` | obj | 主结果盒（§1.5） |
| `data.areaBoxList[]` | arr | 附加盒；`doc.areaBoxIndex` 指向其下标（§1.6） |
| `data.qid` = `data.sessionId` | str | `tdMaaAOIVlX6ivndtn43UGMcgonuhSZF3bvforoxs4sAEgw2BoUX9A`（54 字符，**两者相同**） |
| `data.qcQuery` / `highlightQcQuery` / `uuid` / `mainCid` / `adContextInfo` | str | 均 `""`（`uuid` 回显请求值，空表示匿名可） |
| `data.env` / `userFlowType` / `timecost` / `retryLimitTime` | str / int | `formal-11.160.133.232` / `3` / `0` / `0` |
| `data.reportData` | obj | `{complex,direct,around,pageReport{…}}`；`pageReport` 缓存键**含 base64(query)**（`5bqG5L2Z5bm0`=base64("庆余年")） |
| `data.abtest` | obj | `{serverAbtestId:"113063811#113063410", frontTest:{holdoutexp_FE_…:{params:{FRONT:"mainneed_block_style",_name:"main_need_default_filter",switch:"1"}}}}` |
| `data.cardSearchAiInfo` | obj | `{enableAiSearchCard:false, sceneType:0, metadata:null, aiPassthrough:{}}` |
| `data.transInfo` / `panSearchAiInfo` / `aiTouchPoint` / `backendExtraInfo` | null / obj | 本样本为 `null` / 空 |

### 1.5 `data.normalList` 逐层结构

**① 盒级 `MbSearchAreaBoxResponse`（17 个 tag，人工核对）**

| 字段 | 类型 | 样本 | tag |
|---|---|---|---|
| `errcode` / `errmsg` | int / str | `0` / `""` | 1 / 2 |
| `moreBtn` / `boxTitle` | obj·null | `null` / `null` | 3 / 4 |
| `filters` | obj | §3 | 5 |
| `easterEggs` | null | `null` | 6 |
| `boxId` / `boxUuid` / `boxShowName` | str | `""` | 7 / 8 / 9 |
| `totalNum` | int | **`400`**（两样本都是 400，疑为封顶） | 10 |
| `boxViewType` / `boxViewExtInfo` | int / null | `0` / `null` | 11 / 12 |
| `itemList[]` | arr | 20 条（qyn）/ 19 条（news） | **13** |
| `doubleColumnStream` | obj | `{switch:1,pos:4,filters:null,searchAds:[]}` | 14 |
| `itemAnchor` / `subtitle` / `pcUpayInfo` | int / str / null | `0` / `""` / `null` | 15 / 16 / 17 |

> tag 来源：`temp/reverse/smali/smali_all/classes13/com/tencent/qqlive/protocol/pb/kmm/search/MbSearchAreaBoxResponse$Companion$ADAPTER$1.smali` 的 `encode()`。
> ⚠️ 另有更简的 `AreaBoxResponse`（1 `box_id`、10 `total_num`、50 `item_list`），是 `SugRecallRsp.result_list` 的类型，**字段号不同，勿混用**。

**② `itemList[i]`（`MbSearchDocInfo`）** —— 多态容器，同层并列 29 个可选字段：

`doc`(1) `videoInfo`(2) `live`(3) `staticRelateSearchWord`(4) `starCard`(5) `dokiPost`(6) `cpResult`(7) `banner`(8) `around`(9)
`adBanner`(10) `adImageTextPoster`(11) `adVideoPoster`(12) `topic`(13) `matchInfo`(14) `teamInfo`(15) `playerInfo`(16)
`olympicMedalRank`(17) `adPoster`(18) `filterInfo`(19) `docReportInfo`(20) `highlightInfo`(21) `heatStem`(22) `foldBar`(23)
`nestedDocs`(25) `nestedBoxes`(26) `richDocs`(27) `upayInfo`(28) `vmallItemList`(29)。
**只有 `doc` 必然存在**；其余为 null 说明该 item 是别的形态（§2）。

**③ `itemList[i].doc`（`MbSearchBasicDoc`）**：`dataType`(1, **int**) `md`(3, 19~20 位物料 id) `id`(4, **vid/cid/常量**)
`areaBoxIndex`(9, int[]) `aggregatedBoxes`(10, arr)。

**④ `videoInfo`（`MbSearchVideoBase`，45+ 字段）**：`title`(8) `imgUrl`(23) `typeName`(7) `descrip`(18) `dataKey`(26)
`videoDoc`(1) `coverDoc`(2) `columnDoc`(3) `subjectDoc`(4) `episodeSites`(16) `playSites`(17) `playInfos`(39)
`playTarget`(33) `playCover`(35) `extraFields`(24) `ipRichInfo`(25) `highlightSubTitle`(66) `imgTag`(11) `year`(9)
`area`(12) `viewType`(5) `videoType`(6) `status`(20) `checkupTime`(10) `episodeUpdated`(60) `views`(19) `seriesTitle`(21)
`subTitle`(28) `dynamicImgUrl`(31) `playFlag`(32) `upayInfo`(50) `detailFlag`(51) `headLines`(55) `playright`(58)
`pcUpayInfo`(64) `mvideoDoc`(40) `kidsKnowledgeEntry`(69) `panSearchAiInfo`(65) `aiPivUrl`(67)。
· `videoDoc`（`MbSearchVideoExtra`）：`timeLong`(1) `uploader`(2) `vplusImg`(3) `cid`(4) `aspect`(5, 宽高比) `dataKey`(6)
`url`(7) `isInterImmers`(8) `positiveContentId`(9) `headUrl`(10) `tags`(11) `payStatus`(12)。
· `coverDoc`（`MbSearchCoverExtra`）：`timeLong`(1) `byName`(2) `englishName`(3) `tvStation`(4) `presenters`(5) `stars`(6)
`tutors`(7) `tags`(8) `richTags`(9) `chaseNum`(10, "在追"数带"万")；`richTags[]`=`{text,type,uiType,icon,iconDark,backgroundColorLight/Dark,fontColorLight/Dark,iconColorLight/Dark}`。

**⑤ `playSites[]` / `episodeSites[]`（`OnePlaySource`）**

| 字段 | tag | 样本 | 说明 |
|---|---|---|---|
| `uiType` | 1 | `1` / `2` | 展示样式 |
| `showName` / `enName` | 2 / 3 | `腾讯视频` / `qq` | `enName` 即 `load_playsource_list_info` 的 `site` |
| `iconUrl` | 4 | `puui.qpic.cn/vupload/0/…png/0` | |
| `playsourceType` | 5 | `0` / `1` | **0=预告/花絮源，1=正片源**（`playSites` 常 0，`episodeSites` 为 1） |
| `isDanger` / `totalEpisode` | 6 / 7 | `0` / `1·25·37·46` | |
| `episodeInfoList[]` | 8 | 见 ⑥ | 分集/预告 |
| `miniProgramInfo` / `chapterInfo` | 9 / 10 | 空 | |
| `playsourcePayType` | 11 | `1` / `2` | 付费类型 |
| `wantEpisodeInfoList` / `wantEpisodeTabTitle` | 12 / 13 | 空 | 预约集 |
| `currentPageNum` | 14 | `0` | 集表页码（本版本无 `hasPrePageEpisodes`） |

**⑥ `episodeInfoList[k]`（`EpisodeInfo`，16 字段）**：`id`(1, **vid**) `dataType`(2) `url`(3) `title`(4, 常为 `"1"/"2"…`
或 `"立即播放"`/`"彩蛋"`/`"..."`) `markLabel`(5, 角标 JSON 串) `displayType`(6) `checkUpTime`(7) `miniProgramUrl`(9)
`imgUrl`(10) `duration`(11, **秒·字符串**) `rawTags`(21) `mvideoLiveUrl`(22) `videoAspectRatio`(23) `titleSuffix`(24)
`payStatus`(26)；另有仅存在于 JSON 的 `checkUpTimeStamp`/`selected`/`isOnSite`。

### 1.6 `data.areaBoxList[]`

| 样本 | `boxId` | `boxShowName` | 条数 | 关联 item |
|---|---|---|---|---|
| qyn | `3505` | 相关影视 | 33 | `itemList[3].doc.areaBoxIndex=[0]` |
| news | `MainNeed` | `""`（15 条正片） | 15 | `itemList[0].doc.areaBoxIndex=[0]` |
| news | `cpEcologicVidList` | TA的短视频 | 15 | `itemList[1].doc.areaBoxIndex=[1]` |
| news | `3001` | 直播 | 4 | `itemList[2].doc.areaBoxIndex=[2]` |

`moreBtn.dataKey` 形如 `boxid%3DMainNeed%26groups%3Dllm_quality%26…%26module%3DMainNeed`（URL 编码的盒子描述串）。

---

## 2. `dataType` 取值表（实测 + 静态）

`MbSearchBasicDoc.data_type` 在 JSON→proto 映射里是 **int**，不是枚举；客户端 `DataType` 枚举只有 4 个值
（`temp/reverse/smali/smali_all/classes13/com/tencent/qqlive/protocol/pb/kmm/search/DataType.smali`：
`DATA_TYPE_UNSPECIFIED=0`(`:166`)、`DATA_TYPE_VIDEO=1`(`:187`)、`DATA_TYPE_COVER=2`(`:208`)、`DATA_TYPE_COLUMN=3`(`:229`)）。
**因此 54/69/3001/5000 是"超出枚举范围的裸 int"**，语义只能按载荷判定：

| dataType | `doc.id` | 载荷位置 | 含义 | 证据 |
|---|---|---|---|---|
| `1` | **vid**（11 位，如 `w00400y30sh`） | `videoInfo` 有值，`playSites`/`episodeSites` 空 | **单视频**（UGC/片段） | qyn `itemList[4..18]`、news `[3..17]` |
| `2` | **cid**（如 `mzc002002kqssyu`） | `videoInfo.playSites[0].episodeInfoList[0].id`=首集/预告 vid | **剧集壳**（影/剧/综/漫） | qyn `itemList[0..3]` |
| `54` | 常量 `rec_query` | `staticRelateSearchWord.relateSearchWordList[].keyword` | **相关搜索词卡** | qyn `[19]`、news `[18]` |
| `5000` | 常量 `MainNeed` | 同下标 `areaBoxList[0]`（15 条正片） | **主需求聚合卡**（富卡片） | news `[0]`；渲染类 `baseun/cell/result/MainNeedRichCardKt.smali` |
| `69` | 账号 id `9000006289` | `cpResult`（`nickName/avatar/attentionNum/videoNum/descrip`） | **CP/账号卡** | news `[1]` |
| `3001` | 常量 `3001` | `areaBoxList[2]`（boxId=`3001`） | **直播卡** | news `[2]` |
| `0` / `3` | — | — | 枚举里有名，**两样本均未出现 → 未确认** | — |

**vid / cid 判定规则（实测）**：①`dataType==1` → `doc.id` 就是 vid，可直接送 `getinfo`；
②`dataType==2` → `doc.id` 是 cid，vid 在 `playSites[].episodeInfoList[0].id`（"立即播放"）或
`episodeSites[].episodeInfoList[k].id`（集表）；③其它 dataType → `doc.id` 是常量/账号 id，**既不是 vid 也不是 cid**；
④最稳的校验：`videoInfo.playSites[0].episodeInfoList[0].url` 形如 `https://v.qq.com/x/cover/<cid>/<vid>.html`，直接切出 `(cid, vid)`。

### 2.1 `<em>` 高亮剥离

| 场景 | 客户端做法 | 证据（`temp/reverse/smali/smali_all/classes19/…/baseun/cell/result/`） |
|---|---|---|
| 列表/富卡片整体去标签 | 正则 `</?em>` / `\u3010/?em\u3011` 全替换 | `…/search/business/page/SearchResultTabContentKt.smali:19740` |
| MainNeed 富卡片保留高亮片段 | 正则 `<em>(.*?)</em>` 取捕获组 | `MainNeedRichCardKt.smali:905`（另 `:125416`、`:125508`） |
| 纯文本格 | 正则 `</?em>` | `i8.smali:8060` |
| 用户卡整串 | `^<em[^>]*>(.*)</em>$` | `SearchResultUserCell.smali:13545`（开闭标签常量 `:13627`/`:13642`） |

**推荐**：`re.sub(r'</?em>|【/?em】','',title)`；需高亮时用 `re.finditer(r'<em>(.*?)</em>')`。

### 2.2 封面 URL 与尺寸后缀

样本中只有两种形态（`rg 'vpic_cover|hz\.jpg|/496' temp/reverse/smali/smali_all\classes19` 命中 **0**，客户端改写代码 **未确认**）：

| 形态 | 例子 | 末尾档位 |
|---|---|---|
| 剧集壳（cid） | `https://vcover-vt-pic.puui.qpic.cn/vcover_vt_pic/0/mzc002002kqssyu1715223183563/260` | `/260` |
| 单视频（vid） | `http://puui.qpic.cn/vpic_cover/w00400y30sh/w00400y30sh_hz.jpg/496` | `/496` |
| `ipRichInfo.richBgUrl` | 同两种图（背景版） | `/260`、`/496` |

**可用改写**：末尾数字是尺寸档位，直接替换（`/260`↔`/496`，缩略可 `/100`）。
其余档位集合 **未确认**；`docs/13…md` §2.1 记录 `/496` 为实测可用值。

### 2.3 最小提取算法 + 真实输出

```
def extract_items(resp):
    data = resp["data"]
    if data.get("errcode") != 0: raise BizError(data["errcode"], data.get("errmsg"))
    out = []
    for it in (data.get("normalList") or {}).get("itemList") or []:
        doc, vi = it.get("doc") or {}, it.get("videoInfo") or {}
        dt, title = doc.get("dataType"), strip_em(vi.get("title",""))
        if dt == 1:
            vid, cid = doc["id"], (vi.get("videoDoc") or {}).get("cid") or None
        elif dt == 2:
            cid, vid = doc["id"], None
            for site in vi.get("playSites") or []:            # ①“立即播放”
                eps = site.get("episodeInfoList") or []
                if eps and eps[0].get("id"): vid = eps[0]["id"]; break
            if not vid:                                        # ②退化到集表首个有效集
                for site in vi.get("episodeSites") or []:
                    for ep in site.get("episodeInfoList") or []:
                        if ep.get("id"): vid = ep["id"]; break
        else:
            continue                                           # 54/69/3001/5000：非视频卡
        if not vid: continue                                   # 只有 cid → §8 float_vinfo2 兜底
        out.append({"vid": vid, "cid": cid, "title": title,
                    "cover": re.sub(r"/\d+$", "/496", vi.get("imgUrl") or ""), "dataType": dt})
    return out
```

**用 `temp/evidence/_evidence/mbsearch_qyn.json` 跑出的真实结果（前 5 条）**

```
1. vid=t4101rknej1  cid=mzc002001wf6pjn  庆余年第三季      https://vcover-vt-pic.puui.qpic.cn/vcover_vt_pic/0/mzc002001wf6pjn1750641951814/496
2. vid=q4100dpkd26  cid=mzc002002kqssyu  庆余年第二季      https://vcover-vt-pic.puui.qpic.cn/vcover_vt_pic/0/mzc002002kqssyu1715223183563/496
3. vid=i0032qxbi2v  cid=rjae621myqca41h  庆余年            http://puui.qpic.cn/vcover_vt_pic/0/rjae621myqca41h1642080300304/496
4. vid=g4100eu22qm  cid=mzc002004dw1xx2  庆余年第一季 特别版  https://vcover-vt-pic.puui.qpic.cn/vcover_vt_pic/0/mzc002004dw1xx21714456062607/496
5. vid=w00400y30sh  (单视频)              【张若昀纯享】八个字拿下《庆余年》 http://puui.qpic.cn/vpic_cover/w00400y30sh/w00400y30sh_hz.jpg/496
```

共解析 **19 条**（20 条 item 中 1 条是 `rec_query` 词卡）。

> ⚠️ **第 1 条的 vid 是预告片**：`mzc002001wf6pjn`（第三季）截样时处于"预约"，
> `playSites[0].episodeInfoList[0]` 的 title 是"《庆余年第三季》首发概念海报"、`duration=8`。
> 要正片：判 `episodeSites[0].playsourceType==1 && totalEpisode>1`，或对 cid 走 §8 `float_vinfo2`（`c.video_ids[]` 全量正片）。

---

## 3. 分类筛选：响应叫 `firstTabid`，请求要发 `filterValue`

**响应侧（实测）** `data.normalList.filters.firstLine`：

```json
{"showName":"","paramName":"firstTabid",
 "filterValue":[{"name":"全部","paramVal":"0","isSelect":true},{…}]}
```

| 字段 | 说明 |
|---|---|
| `paramName` | **`firstTabid`** —— 服务端声明的维度名 |
| `filterValue[].name` / `.paramVal` | 展示名 / **回传值（字符串）** |
| `filterValue[].isSelect` | 当前选中 |
| `filterValue[].img`/`icon`/`subName`/`selectedTextColor` | 图标·配色（多为 `""`） |
| `filters.higherLines[]` / `filters.secondLine` | 二级筛选行（本样本 `[]` / `null`） |

**`paramVal` 实测取值 —— tab 集合随 query 动态下发**

| 样本 | 全部 | 影视 | 直播 | 110 | 用户 | 讨论 | 小说 | 话题 |
|---|---|---|---|---|---|---|---|---|
| qyn | `0` | `150` | — | `110`＝**好物** | `103` | `104`=**讨论** | `106`=**小说** | `109`=**话题** |
| news | `0` | `150` | **`102`** | `110`＝**好物** | `103` | `104`=**讨论** | `106`=**小说** | `109`=**话题** |

> 线上 9.04.90 里 `110/104/106/109` 实际是 **好物/讨论/小说/话题**，且 news 多了 `102 直播`。
> **不要把 `110` 硬编码成"综艺"、`104` 硬编码成"动漫"**——以响应里的 `name` 为准。

**请求侧（静态，已确认）**：客户端发的是 `filterValue=<选中的 paramVal>`（字符串），**不是** `first_tabid`：
`SearchResultModel.smali:619` 写入 body，取值链 `v0.a()`←字段 `e`，`v0.smali:1100` 的标签为 `, filterValue=`。

**"firstTabid" 语义确实存在，只是走别的协议**：

| 位置 | 证据 |
|---|---|
| 热搜 protobuf 请求真有 `first_tabid` 字段（tag 10），客户端传 `"0"` | `temp/reverse/smali/smali_all/classes19/com/tencent/video/search/business/model/HotRankModel.smali:1022`、`:1027` |
| 点击上报 dataKey 用 `firstTabid=0` | `temp/reverse/smali/smali_all/classes19/com/tencent/video/search/business/model/w0.smali:5843` |

→ **重写建议**：`MbSearchHttp` 用 `filterValue=<paramVal>`；`HotRank` 用 protobuf `first_tabid`；两者同源于 `firstTabid`。

---

## 4. 分页

| 结论 | 值 | 证据 |
|---|---|---|
| 页码从 0 开始 | `pagenum=0` | `v0.smali:97`~`:102`；`SearchResultModel.smali:557` |
| 客户端页大小 | **15**（9.04.90；9.04.80 为 10） | `v0.smali:113`（`const/16 v3, 0xf`） |
| 服务端接受的页大小 | 10 / 15 均可，下划线键名也可 | 实测 `temp/evidence/_evidence/p1.py`、`p7.py` |
| `totalNum` | 两样本均 **400** → 疑为上封顶，≠真实命中数 | `mbsearch_*.json` 的 `data.normalList.totalNum` |
| `itemList` 长度 ≠ `page_size` | qyn 20 条 / news 19 条（含非视频卡） | 同上 |
| `moreBtn` | 两样本均 `null`（无"查看更多"） | 同上 |

**关系与注意点**

1. 理论最大页 ≈ `totalNum / pagesize`（400/15→27 页；400/10→40 页）；超过后是否返回空列表 **未确认**（未做多页实测）。
2. **每页条数不可信**：`itemList` 混入 `rec_query`(54)、`MainNeed`(5000)、CP(69)、`3001`，
   有效视频数 < `page_size`。**翻页计数请用"有效条数"**，别用 `len(itemList)`。
3. **必须去重**：同一 vid 可同时出现在 `playSites`（立即播放）与 `episodeSites`（集表），也会跨页重复；
   去重键 `(dataType, doc.id)`，`dataType==2` 再叠加 `episodeSites[0].episodeInfoList[0].id`。
4. 服务端用 `data.sessionId`/`qid` 做会话跟踪；跨页建议原样带 `searchDatakey`/`preQid`
   （客户端字段，默认 `""`；具体由哪层写入 **未确认**）。

---

## 5. 联想词 `GetSug`（静态还原）

| 项 | 值 | 证据（`video/search/business/model/`） |
|---|---|---|
| service | `trpc.videosearch.smartboxServer.SugRecall` | `e1.smali:112` |
| method | `/trpc.videosearch.smartboxServer.SugRecall/GetSug` | `e1.smali:121` |
| 基类 / 传输 | `e1 extends j0`；`j0.i()` → `PBCall`（`PBService.sendRequest`） | `e1.smali:2`；`j0.smali:2114`、`:2266` |
| 编码 | **protobuf**：`SugRecallReq.ADAPTER.encode(...)` | `e1.smali:152`~`:175` |
| 请求构造 | `e1.m()` | `e1.smali:264` |

**请求 `SugRecallReq`（tag 已按 `encode()` 逐条核对：`temp/reverse/smali/smali_all/classes13/…/SugRecallReq$Companion$ADAPTER$1.smali:373`~`:499`）**

| tag | 字段 | 类型 | 客户端值 | 证据 |
|---|---|---|---|---|
| 1 | `query` | string | 用户输入（构造参数 1） | `e1.smali:285` |
| 2 | `plat_version` | int32 | **15** | `e1.smali:289`/`:293` |
| 3 | `page_num` | int32 | **0** | `e1.smali:297`/`:300` |
| 4 | `page_size` | int32 | **10** | `e1.smali:304`/`:308` |
| 5 | `req_id` | string | 构造参数 2 | `e1.smali:316` |
| 6 | `version` | string | **`"1.0.0"`** | `e1.smali:320`/`:325` |
| 7 | `auth_info` | `DocAuthInfo{1 app_id,2 app_key}` | **`app_id="3168"`**，`app_key` 不传 | `e1.smali:350`/`:355`/`:367` |
| 8 | `scene_id` | `Scene` 枚举 | `SCENE_PHONE_SEARCH` | `e1.smali:329`/`:333` |

**响应 `SugRecallRsp`**：1 `err_msg`（`ErrorMsg{1 code,2 msg}`）、2 `result_list`（`AreaBoxResponse`：
1 `box_id`、10 `total_num`、50 `item_list[]`，元素 `MbSearchDocInfo`）。

客户端展平链路（9.04.90）：`SearchSugModel.smali:1642` 调 `h1.m(SugRecallRsp)→List`；
`h1.smali:3510`（方法体）、`:3660` 读 `result_list`、`:3668` 读 `AreaBoxResponse.item_list`、
`:3000` 打印 `"sug raw title=["`（联想词取自条目 title，仍需剥 `<em>`）、`:3592` 打印 `"SugRecall biz error: ["`；
失败日志 `SearchSugModel.smali:1469`（`"SugRecall 请求失败: "`）。

**状态：未实测**（线上简单 body 探测被网关拒：`10401 未知 cgi` / `func-ret != 0`）。
**重写要点**：必须发真 protobuf；`plat_version=15`、`app_id="3168"`、`version="1.0.0"` 是硬约定。

---

## 6. 热搜 `HotRank`（静态还原）

| 项 | 值 | 证据（`video/search/business/model/HotRankModel.smali`） |
|---|---|---|
| service / method | `trpc.videosearch.hot_rank.HotRankServant` / `/…/HotRank` | `:233` / `:238` |
| 请求构造 | `HotRankModel.o()` | `:969` |

**请求 `HotRankRequest`（10 字段，已逐条核对；adaptor：`temp/reverse/smali/smali_all/classes13/…/HotRankRequest$Companion$ADAPTER$1.smali`）**

| tag | 字段 | 类型 | 客户端值 | 行号 |
|---|---|---|---|---|
| 1 | `search_data_key` | repeated string | 实例字段 `d`（本处空列表） | `:1005`、`:1009` |
| 2 | `search_history_key_words` | repeated string | 不填 | — |
| 3 | `page_num` | int32 | **0** | `:993` |
| 4 | `page_size` | int32 | 实例字段 `e`（调用方给出；默认 **未确认**） | `:997`、`:1001` |
| 5 / 6 | `ad_request_info` / `sdk_request_info` | string | 不填 | — |
| 7 | `client_type` | int32 | **0** | `:989` |
| 8 | `tagFilterRequest` | `TagFilterRequest` | 不填 | — |
| 9 | `data_version` | string | **`"26022601"`**（与 MbSearchHttp `version` 同源） | `:1013`、`:1018` |
| 10 | `first_tabid` | string | **`"0"`** | `:1022`、`:1027` |

**响应**：`HotRankResponse`：1 `err_code`(int)、2 `err_msg`、3 `rec_item_list`、4 `nav_item_list`、5 `ad_name_data`、
6 `ad_recommend_data`。`nav_item_list[]` = `NaviTabItem`：1 `tab_name`、2 `tab_id`、3 `tab_data_key`、4~7 亮/暗背景与标题图、
8 `hot_rank_result`、9 `jump_link`。`HotRankResult`：1(int)、2 `rank_item_list`。
条目 `HotRankItem`：`title`、`url`、`img_url`、`site_en_name`、`id`、`lines[]`、`tags[]`、`labels[]`、`query_src_2`、`query_src_str`。
`HotRankRecommendItem`：`title`、`rec_reason`、`report_params`、`query_src_2`。
客户端读取点：`HotRankLoader.smali:786`、`:1691`、`:3101`、`:5487`（读 `NaviTabItem.hot_rank_result`）。
**状态：未实测**（探测同样被网关拒）。

---

## 7. 推荐 / 关注 / 短视频流（静态还原）

### 7.1 `RefreshForYouChasing`（关注流追剧卡刷新）

| 项 | 值 | 证据 |
|---|---|---|
| service / method | `trpc.channel.foru.ForUService` / `/trpc.channel.foru.ForUService/RefreshForYouChasing` | `temp/reverse/smali/smali_all/classes15/com/tencent/qqlive/universal/groupcells/ChasingProgressRefreshHelper$c.smali:132` / `:141` |
| 页面标识 | `pgid="100101"`（构造器默认） | 同上 `:109` |
| 配置构造器 | `c(List initialPosterList, String pgid, boolean enableDeferredRefresh, String callee, String func)` | `:65`、`:85`~`:97` |
| 请求组装 | `ChasingProgressRefreshHelper.m(List) → RefreshForYouChasingRequest` | `ChasingProgressRefreshHelper.smali:5338`、`:5538`、`:5558` |

**请求 `RefreshForYouChasingRequest`**

| tag | 字段 | 类型 | 客户端来源 | 行号 |
|---|---|---|---|---|
| 1 | `items` | repeated `ForYouChasingPoster` | 本地海报列表逐个 `newBuilder()`，`report_dict` 用 `emptyMap()` | `:5409`、`:5417`、`:5436` |
| 2 | `disable_refresh` | Boolean | `h.d()` | `:5457`、`:5542` |
| 3 | `disable_refresh_duration` | Integer | `h.e()`（单位 **未确认**） | `:5465`、`:5550` |

`ForYouChasingPoster`（22 字段，`temp/reverse/smali/smali_all/classes24/…/pb/ForYouChasingPoster$a.smali`）：1 `title`、2 `sub_title`、
3 `third_title`、4 `image_url`、5 `report_dict`、6 `operation`、7 **`cid`**、8 **`vid`**、9 `progress`、
10 `video_duration`、11 `local_vid`、12 `watch_info`、13 `update_tag`、14 `lr_corner_url`、15 `sub_title_in_poster`、
16 `need_refresh`、17 `back_color`、18 `title_image_url`、19 `title_image_scale`、20 `is_show_feedback`、
21 `guide_animation_url`、22 `caizhui`。

**响应 `RefreshForYouChasingResponse`**：1 `items`、2 `disable_refresh`、3 `disable_refresh_duration`
（消费于 `ChasingProgressRefreshHelper.smali:1388`、`:1416`、`:1442`）。
**语义**：把本地"在追"海报（cid/vid/progress）批量上报 → 服务端回新进度/角标；
`disable_refresh=true` 表示要求暂停自动刷新 `disable_refresh_duration`。
另有重载服务 `/trpc.channel.heavy_play.HeavyPlayService/RefreshForYouChasing`（同名方法、不同场景）。
**状态**：静态还原，需登录态（匿名大概率为空）。**未实测**。

### 7.2 `BatchShortVideo`（短视频批量信息 / 状态）

| 项 | 值 | 证据 |
|---|---|---|
| service | `trpc.feeds.trpc_short_video_card.BatchShortVideo` | `temp/reverse/smali/smali_all/classes2/com/tencent/qqlive/kmm/ecologyvideo/ecoimm/repo/ECOIMMBatchRequestModel.smali:182` |
| method A | `/…/BatchShortVideo/batchShortVideoInfo` | 同上 `:187` |
| method B | `/…/BatchShortVideo/batchVideoStatus` | `temp/reverse/smali/smali_all/classes2/com/tencent/qqlive/kmm/ecologyvideo/common/cache/t.smali:272`、`:277` |
| 框架 | `TMMPBRequest → VBPBRequest` | `ECOIMMBatchRequestModel.smali:127` |

**请求 `GetBatchShortVideoInfoRequest`**：1 `request_params`（`map<string,string>`，**键名未确认**，上层透传）、
2 `request_vid_infos`（repeated `ShortVideoInfo` = `{1 vid, 2 extra_info map<string,string>}`）。
**响应 `GetBatchShortVideoInfoResponse`**：1 `modules`（repeated 卡片）、2 `report_page_id`、3 `report_dict`、4 `extra_data`。
**状态**：静态还原；`request_params` 键名与 `modules` 结构 **未确认**（属通用 feed 卡片协议，超出搜索范畴）。

### 7.3 分集补充：`load_playsource_list_info`

| 项 | 值 | 证据（`video/search/business/model/ChapterEpisodeModelKt.smali`） |
|---|---|---|
| URL | `POST https://pbaccess.video.qq.com/trpc.videosearch.search_cgi.http/load_playsource_list_info?origin=1` | `:524` |
| 方法 | `e(String pageContext, String id, String site, int dataType, int pageNum, Continuation)` | `:491` |
| 编码 | JSON（`JsonObjectBuilder`） | `:668` 起 |

| body key | 类型 | 值 | 行号 |
|---|---|---|---|
| `id` | String | 参数 2（cid 或 vid） | `:597`、`:750` |
| `pageNum` | int | 参数 5（集分页页码） | `:668`、`:681` |
| `platform` | int | **3**（硬编码） | `:686`、`:691` |
| `site` | String | 参数 3（`playSites[].enName`，如 `qq`） | `:707`、`:712` |
| `appId` | String | **`"10718"`**（硬编码） | `:717`、`:722` |
| `dataType` | int | 参数 4 | `:732`、`:737` |
| `scene` | int | **6**（硬编码） | `:755`、`:764` |
| `pageContext` | String | 参数 1 | `:781` |
| `features` | String[] | 数组（内容 **未确认**） | `:791` |
| `themeType` | String | **`"0"`** | `:810`、`:815` |

**状态**：静态还原、**未实测**。这是"剧集壳只给首集、要翻更多集"时的正确接口。

### 7.4 搜索上报 `ReportHttp`

| 项 | 值 | 证据（`temp/reverse/smali/smali_all/classes4/com/tencent/qqlive/kmm/search/k0.smali`） |
|---|---|---|
| URL | `https://pbaccess.video.qq.com/trpc.videosearch.client_search_report.ClientReportHttp/ReportHttp` | `:3575` |
| 方法 | `j(List<JsonObject> items, int type, String version, Function1)` | `:3423` |
| Body | `{"version":…,"type":…,"reportRequestData":[…]}` | `:3452`、`:3496`、`:3525` |
| Content-Type / 超时 / 埋点 id | `JSON` / `3000 ms`（`0xbb8`）/ `"Search007"` | `:3617`、`:3600`、`:3590` |

**状态**：静态还原；`version`/`type` 由调用方传入（取值 **未确认**）。重写客户端**可以完全不实现**。

---

## 8. 客户端重写片段（Python / requests）

```python
import json, re, requests
BASE = "https://pbaccess.video.qq.com"
HDRS = {"Content-Type": "application/json", "Origin": "https://v.qq.com",
        "Referer": "https://v.qq.com/", "Accept": "application/json"}
EM = re.compile(r"</?em>|【/?em】")

class BizError(Exception):
    def __init__(self, code, msg=""): super().__init__(f"errcode={code} msg={msg}"); self.code = code

def search(query, page=0, page_size=15, first_tabid="", timeout=15):
    body = {"query": query, "pagenum": page, "pagesize": page_size, "queryFrom": 0,
            "filterValue": str(first_tabid or ""),            # ← 分类筛选发这里
            "sceneId": 0, "searchDatakey": "", "preQid": "", "isneedQc": True,
            "version": "26022601", "clientType": 0, "uuid": "", "retry": 0, "serverTimeout": 0,
            "featureList": ["DEFAULT_FEFEATURE", "PC_SHORT_VIDEOS_WATERFALL", "PC_WANT_EPISODE_V2",
                            "PC_WANT_EPISODE", "WARMING_UP_PLAY_VIEW", "ECO_PLAY",
                            "KIDS_KNOWLEDGE_ENTRY", "ENABLE_MINI_PROGRAM_YOUKU_IOS",
                            "VIP_GOODS_CARD", "RECOMMEND_AI_QUERY"],
            "extraInfo": {"appVersion": "9.04.90.32548"}}
    r = requests.post(f"{BASE}/trpc.videosearch.mobile_search.HttpMobileRecall/MbSearchHttp?origin=1",
                      data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                      headers=HDRS, timeout=timeout)
    r.raise_for_status()
    js = r.json()
    if js.get("ret") not in (0, None):                 raise BizError(js.get("ret"), js.get("msg"))
    data = js.get("data") or {}
    if data.get("errcode") != 0:                       raise BizError(data.get("errcode"), data.get("errmsg"))
    return data

def pick_first_playable(data):
    items = ((data.get("normalList") or {}).get("itemList")) or []
    if not items: raise BizError(-1001, "itemList empty")
    for it in items:
        doc, vi = it.get("doc") or {}, it.get("videoInfo") or {}
        dt, title = doc.get("dataType"), EM.sub("", vi.get("title") or "")
        cover = re.sub(r"/\d+$", "/496", vi.get("imgUrl") or "")
        if dt == 1 and doc.get("id"):
            return doc["id"], (vi.get("videoDoc") or {}).get("cid"), title, cover
        if dt == 2 and doc.get("id"):
            for site in vi.get("playSites") or []:
                eps = site.get("episodeInfoList") or []
                if eps and eps[0].get("id"): return eps[0]["id"], doc["id"], title, cover
            return None, doc["id"], title, cover          # 只有 cid → float_vinfo 兜底
    raise BizError(-1002, "no video item (all cards)")

def float_vinfo(cid, timeout=15):
    """按 cid 取全量分集 vid（doc13 §2.2 实测可用）"""
    r = requests.get("https://node.video.qq.com/x/api/float_vinfo2", params={"cid": cid},
                     headers={"Referer": "https://v.qq.com/"}, timeout=timeout)
    r.raise_for_status()
    c = (r.json() or {}).get("c") or {}
    if not (c.get("video_ids") or []): raise BizError(-1003, f"cid {cid} has no video_ids")
    return c["video_ids"][0], c.get("title"), c.get("pic")

def detail_and_play(vid, cid=None):
    if not vid: vid, _t, _p = float_vinfo(cid)
    r = requests.get("https://vv.video.qq.com/getinfo", params={
        "vids": vid, "platform": "101001", "sdtfrom": "v1010", "defnpayver": "1", "otype": "json",
        "defn": "shd", "charge": "0", "host": "v.qq.com",
        "guid": "0123456789abcdef0123456789abcdef", "tm": "1795775511"},
        headers={"Referer": "https://v.qq.com/"}, timeout=15)
    js = json.loads(re.sub(r"^\s*QZOutputJson\s*=\s*", "", r.text).strip().rstrip(";"))
    if js.get("s") != "o" or not (js.get("vl") or {}).get("vi"):
        raise BizError(js.get("em", -1), js.get("msg", "getinfo failed"))
    return js

# data = search("庆余年", first_tabid="")            # 150=影视 / 103=用户 / 106=小说 …
# vid, cid, title, cover = pick_first_playable(data)
# info = detail_and_play(vid, cid)
```

**错误处理清单**

| 情况 | 判据 | 处置 |
|---|---|---|
| 外层失败 | `ret != 0` | 抛错；`msg` 常带网关信息 |
| 业务失败 | `data.errcode != 0` | 抛错并记录 `errmsg` |
| 无结果 | `normalList.itemList` 为空 | 视为"无结果"，可回落热搜/联想词 |
| 全是非视频卡 | 所有 `dataType ∉ {1,2}` | 同上；别把 `doc.id` 当 vid |
| 只有 cid 没有 vid | `dataType==2` 且集表为空 | `float_vinfo2?cid=` 取 `c.video_ids[0]` |
| 首集是预告 | `duration` 很小 / title 含"预告·海报·花絮" | 改用 `episodeSites[0]`（`playsourceType==1`）或 `float_vinfo2` |
| `getinfo` 失败 | `s != "o"`（`em=85/93/61`） | `platform` 必须 `101001`；`em=61` 才是 vid 失效 |
| 空响应/频控 | HTTP 200 但 `data` 缺失 | 降速重试，勿高并发（`userFlowType`/`abtest` 会被记录） |

---

## 9. 状态与缺口

| 接口 | 状态 | 已确认 | 缺口 |
|---|---|---|---|
| `MbSearchHttp` | **实测**（2 样本）+ 静态全参 | URL/方法/头/16 个 body 键+默认值/响应完整字段树/dataType 语义 | `uuid` 生成规则；`searchDatakey`/`preQid` 谁写入；多页行为 |
| `load_playsource_list_info` | 静态还原 | URL/10 个 body 键/`appId=10718`/`platform=3`/`scene=6` | `features[]` 内容；响应结构；未实测 |
| `GetSug` | 静态还原 | 8 个 protobuf 字段+取值 | 响应→联想词展平细节；未实测（网关拒） |
| `HotRank` | 静态还原 | 10 个字段+取值；响应消息树 | `page_size` 默认值；未实测（网关拒） |
| `ReportHttp` | 静态还原 | URL/3 个 body 键/超时/埋点 id | `version`、`type` 取值 |
| `RefreshForYouChasing` | 静态还原 | service/method/`pgid=100101`/3 个请求字段/22 字段 Poster | 登录态要求；`disable_refresh_duration` 单位 |
| `batchShortVideoInfo` / `batchVideoStatus` | 静态还原 | service/method/请求消息骨架 | `request_params` 键名与 `modules` 结构 |
| `dataType=0/3` | **未确认** | 枚举有名字（UNSPECIFIED/COLUMN） | 两样本均未出现，无语义证据 |
| 封面尺寸档位 | 部分 | 实测 `/260`、`/496` 可用 | 客户端改写代码未找到（`classes19` 无 `vpic_cover`/`/496` 字面量） |

**证据索引**：`temp/evidence/_evidence/mbsearch_qyn.json`（20 条 item、`totalNum=400`、`dataType∈{1,2,54}`、1 个附加盒）·
`temp/evidence/_evidence/mbsearch_news.json`（19 条、`dataType∈{1,54,69,3001,5000}`、3 个附加盒）·
`temp/evidence/_evidence/p1.py`/`p7.py`（抓取脚本）· `docs/13_真实节目列表与免费节目验证.md` §2.1–2.2（首次实测 + `float_vinfo2`）。
