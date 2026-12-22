# B3 视频详情页 / 选集 / 封面媒资 / 相关推荐（腾讯视频手机版 逆向稿）

> 版本：**手机版 `com.tencent.qqlive` 9.04.90.32548**（`temp/apk/_apk/TencentVideo_V9.04.90.32548_20563.apk`，33 dex）。
> 原述的 9.04.80.32490 已被 lead 更正：`temp/reverse/smali/smali3/5/7/8/18/21/27/29/` 是 **9.04.80** 的另一版，`temp/reverse/smali/smali_all/classesN/` 才是 9.04.90。
> 本文**全程静态分析，未发任何线上请求**；唯一「实测」数据引自 `docs/13` §2.1–2.2 及 lead 本轮网关实测。

---

## 0 结论速览

### 0.1 三条最重要的结论

| # | 结论 | 与原假设的关系 |
|---|---|---|
| 1 | **手机版详情页 = 「MVL 页面模型」单接口**：`POST /com.tencent.qqlive.protocol.pb.VideoDetailService/getPage`，请求 `VideoDetailRequest`(pb)，响应 `VideoDetailResponse{modules[]}`；标题/封面/选集/推荐全由 `Module→Section→Block` 下发 | ✅ 确认「MVL + VideoDetailRequest」，不是老式 `getvideoinfo` 大 JSON |
| 2 | **`cover_info_query/AppQuery` 不是详情页媒资**：它是**短视频发布页「选封面」**，请求只有 `cid`，响应 `PublishCoverInfo`，全 APP 唯一调用方是 `CoverPublishPageController` | ❌ 推翻「封面媒资查询」定位（§2） |
| 3 | **`float_vinfo2` 客户端 0 引用**（`float_vinfo` 字符串检索 0 命中），属网页/H5 侧；但它是目前**唯一稳定可落地**的 cid→标题/封面/简介/全部正片 vid 路径 | ⚠️ 定性更正：可落地 ≠ 客户端在用 |

### 0.2 证据路径约定

`temp/reverse/smali/smali_all/` 现在**含全部 33 个 9.04.90 dex 目录**（`classes/` + `classes2/`…`classes33/`），本文所有证据都是仓库内可直接打开的文件，格式统一为：

```
temp/reverse/smali/smali_all/classesN/<真实相对路径>.smali:行号
```

⚠️ 路径是**类的真实包路径，不是业务包名**：Kotlin 侧多数类保留包名（如 `temp/reverse/smali/smali_all/classes5/com/tencent/qqlive/kmm/videodetail/model/r1.smali`），但混淆过的类会落在**顶层单字母目录**（如 `Lwu2/a;` → `temp/reverse/smali/smali_all/classes5/wu2/a.smali`、`Lrb3/b;` → `temp/reverse/smali/smali_all/classes7/rb3/b.smali`）。找不到时先 `Get-ChildItem smali_all -Recurse -Filter <文件名>` 定位（§A1）。

### 0.3 详情相关接口总表

| # | 用途 | 方法/路径 | 编码 | 鉴权 | 状态 |
|---|---|---|---|---|---|
| 1 | **详情页主数据** | `POST /com.tencent.qqlive.protocol.pb.VideoDetailService/getPage` | trpc-pb | 登录态 cookie（游客降级） | ✅ 定位，**未实测** |
| 2 | 区块局部刷新/切 tab | `POST /com.tencent.qqlive.protocol.pb.PageService/changeSection` | trpc-pb | 同上 | ✅ 定位，未实测 |
| 3 | 「查看更多」分块分页 | `POST /com.tencent.qqlive.protocol.pb.VideoDetailService/getBlockList` | trpc-pb | 同上 | ✅ 定位，未实测 |
| 4 | 通用 MVL 页（复用） | `POST /com.tencent.qqlive.protocol.pb.PageService/getPage` | trpc-pb | 同上 | ✅ 定位，未实测 |
| 5 | 扩展数据（简介等） | `POST /trpc.ventry.tools.VideoDetailExtraDataService/GetVideoDetailExtraData` | trpc-pb | 同上 | ✅ 定位，未实测 |
| 6 | 曝光/点击计数 | `POST /trpc.video_detail.counter_server.CounterWriteService/Inc` | trpc-pb | 同上 | ✅ 定位（纯埋点） |
| 7 | 分享签名 / 海报 | `/trpc.video_detail.share_info.ShareInfo/GetShareItemSign`、`/trpc.share.share_poster.SharePoster/GetSharePosterInfo` | trpc-pb | 需登录 | ✅ 定位，未实测 |
| 8 | 详情页直播推荐 | `/trpc.live_main_logic.live_long_video_accompany.LiveLongVideoAccompany/RecommendForVideoPage` | trpc-pb | 同上 | ✅ 定位（装配处已确认，§7.2） |
| 9 | 下载页推荐 | `/trpc.video_detail.download_rec.DRDownloadRecommendService/getRecommend` | trpc-pb | 同上 | ✅ 定位，未实测 |
| 10 | 片单/专辑 | `VideoListService/getAlbumList`、`VideoAlbumListOperationService/getAlbumListDetail`、`.../queryAlbum` | trpc-pb | 同上 | ✅ 仅路径 |
| 11 | 发布页选封面（非详情） | `POST /trpc.video_media.cover_info_query.CoverInfoQueryApp/AppQuery` | trpc-pb | 需登录 | ✅ 已还原；实测 10401 |
| 12 | 封面/分集（**可落地**） | `GET https://node.video.qq.com/x/api/float_vinfo2?cid=` | JSON | 无 | ✅ **实测 200**（§4） |
| 13 | 搜索/剧集壳（补演职员） | `POST https://pbaccess.video.qq.com/trpc.videosearch.mobile_search.HttpMobileRecall/MbSearchHttp` | JSON | 无 | ✅ 已实测（`docs/13` §2.1），pb 底座 §3.1 |
| 14 | 播放信息 | `GET https://vv.video.qq.com/getinfo` | JSON | vkey/ckey | 见 `docs/04/05/18`（不重复） |
| 15 | 深链 | `txvideo://v.qq.com/VideoDetailActivity?cid=&vid=` | - | - | ✅ 字面量已定位 |

---

## 1 详情页数据从哪来

### 1.1 证据链：深链 → 路由 → PageModel → 请求/响应消息

| 环节 | 证据（smali:行） | 说明 |
|---|---|---|
| 深链字面量 | `temp/reverse/smali/smali_all/classes2/com/tencent/qqlive/kmm/home/card/pad/ui/cell/kidLike/a.smali:1324` `txvideo://v.qq.com/VideoDetailActivity?cid=` | 首页卡片拼链 |
| 深链 vid 分支 | `temp/reverse/smali/smali_all/classes4/com/tencent/qqlive/kmm/push/scene/download/d.smali:1686` `...?vid=` | 推送落地 |
| 路由解析 | `temp/reverse/smali/smali_all/classes4/hg2/s.smali:106` `"VideoDetailActivity"` → `RouterManager.e(String)` | vbrouterkmm |
| PageModel | `temp/reverse/smali/smali_all/classes5/com/tencent/qqlive/kmm/videodetail/model/r1.smali:3015` 方法 `B0(Map,Map)` 返回 `VBPBRequest<VideoDetailRequest,VideoDetailResponse>` | 类型签名即证据 |
| 服务名/路径 | 同文件 `:244-246` | `...pb.VideoDetailService` + `/...VideoDetailService/getPage` |
| 请求装配 | 同文件 `:3061-3098` | `VideoDetailRequest$Builder` → `page_params` / `page_context` / `ad_request_context_info` |
| 响应适配器 | 同文件 `:3138` `VideoDetailResponse;->ADAPTER` | 响应按 pb 解析 |
| 日志标签 | 同文件 `:3168` `"VideoDetailPBPageModel"` | 类语义确证 |

```smali
    # temp/reverse/smali/smali_all/classes5/com/tencent/qqlive/kmm/videodetail/model/r1.smali:244-249（节选 5 行）
    const-string/jumbo v1, "com.tencent.qqlive.protocol.pb.VideoDetailService"
    const-string/jumbo v2, "/com.tencent.qqlive.protocol.pb.VideoDetailService/getPage"
    .line 5
    invoke-virtual {p1}, Lwu2/a;->t0()Ljava/util/Map;   # 页面参数 Map
    move-result-object v3
```

### 1.2 `page_params` 的 16 个键（真实键名，`temp/reverse/smali/smali_all/classes5/wu2/a.smali:14728` 的 `t0()`，类名为 `Lwu2/a;`）

| key（行号） | 含义 / 来源 | key（行号） | 含义 / 来源 |
|---|---|---|---|
| `vid` (14811) | **必需**，深链 vid | `top_vid` (15092) | 置顶 vid |
| `cid` (14840) | **必需**，深链 cid | `insert_vid_list` (15125) | 插播列表 |
| `lid` (14869) | 直播/短剧 id | `insert_position` (15158) | 插播位置 |
| `expansion` (14901) | 深链透传（`jump_from=` 等） | `need_first_episode_info` (15191) | `"0"/"1"`，=1 带回首集（§6.5） |
| `outWebId` (14930) | 外链来源 | `vr_page_id` (15212-15217) | **常量 `"page_detail"` = MVL page_id** |
| `history_vid` (14950) | 续播 vid | `out_launch_channel` (15254) | 拉起渠道 |
| `needReplaceVid` (15003) | `"0"/"1"` | `lead_in_history_vids` (15287) | 由 cid 派生 |
| `history_video_skip_start` (15023) | 续播起播点 | `multi_tab_focus_id` (15059) | 多 tab 定位 |

> **详情页只有 `cid`/`vid` 两个必需入参**，其余是续播/插播/来源埋点。`page_id = page_detail`。

### 1.3 打开 `https://v.qq.com/x/cover/<cid>/<vid>.html` 后的请求顺序

| 序 | 请求 | 说明 | 证据 |
|---|---|---|---|
| 0 | 本地：路由 + 拼 `page_params` | `RouterManager.e("VideoDetailActivity")` | `classes4/hg2/s.smali:106` |
| 1 | **`VideoDetailService/getPage`** | 首屏标题/封面/选集/推荐**全在这一个响应** | `temp/reverse/smali/smali_all/classes5/com/tencent/qqlive/kmm/videodetail/model/r1.smali:244,3015` |
| 2 | 播放信息 `getinfo` | 取播放地址；`em=85` 陷阱见 `docs/18/20` | `docs/04/05/18` |
| 3 | `VideoDetailService/getBlockList` | 下方推荐/更多分块分页 | `temp/reverse/smali/smali_all/classes5/com/tencent/qqlive/kmm/videodetail/celllist/model/a.smali:1440,1467`；`temp/reverse/smali/smali_all/classes5/com/tencent/qqlive/kmm/videodetail/celllist/model/DetailVideoListTabModel.smali:580,607` |
| 4 | `PageService/changeSection` | 切 tab / 区块局部刷新 | `temp/reverse/smali/smali_all/classes5/com/tencent/qqlive/kmm/videodetail/changesection/d.smali:833,860` |
| 5 | `GetVideoDetailExtraData` | 简介/扩展卡按 `scene` 定向拉 | `temp/reverse/smali/smali_all/classes22/mk2/f.smali:1083-1093` |
| 6 | `RecommendForVideoPage`（直播推荐） | 首屏下方直播条 | 消息见 §7.2 |
| 7 | `CounterWriteService/Inc` | 埋点，可丢弃 | `temp/reverse/smali/smali_all/classes10/du4/a.smali:783,788` |
| 8 | `ShareInfo/GetShareItemSign` | 点分享时 | `temp/reverse/smali/smali_all/classes10/com/tencent/qqlive/ona/share/model/QQShareSignModel.smali:557` |

> 第 2 步通道 B3 未定案：全量检索 `vv.video.qq.com/getinfo` **0 命中**，手机端播放地址走 native/其它域名拼装，归 `docs/18`。这不是详情页数据缺口。

### 1.4 响应结构：MVL 三件套 → `VideoItemData`

| 层 | 消息 | 关键字段（号见 §A2 复核） | 位置 |
|---|---|---|---|
| 顶层 | `VideoDetailResponse` | `1 modules`、`2 report_page_id`、`3 report_dict`、`4 extra_data`、`5 has_next_page`、`6 page_context` | classes13 |
| 模块 | `Module` | `1 id`、`2 sections`、`3 report_dict`、`6 merge_id`、`7 unique_id`、`8 mix_card` | classes26 |
| 区块 | `Section` | `1 section_type`、`2 section_layout_type`、`4 section_id`、`5 block_list`、`9 special_blocks`、`12 block_related` | classes26 |
| 卡 | `Block` | `1 block_type`、`3 css_struct`、**`4 data_`(AnyMessage)**、`5 operation_map`、`9 block_id`、`12 related_id` | classes25 |
| 业务对象 | `VideoItemData` | 见 §5.3；由 `Block.data_` 用 `VideoItemData.ADAPTER` 解码 | `temp/reverse/smali/smali_all/classes25` + `temp/reverse/smali/smali_all/classes13` |

`temp/reverse/smali/smali_all/classes5/com/tencent/qqlive/kmm/videodetail/celllist/DetailEpisodeListRepository.smali:1122-1146`：

```smali
    check-cast v4, Lcom/tencent/qqlive/protocol/pb/kmm/Block;
    sget-object v6, .../kmm/VideoItemData;->ADAPTER:Lcom/squareup/wire/kmm/ProtoAdapter;
    iget-object v4, v4, .../kmm/Block;->data_:Lcom/squareup/wire/kmm/AnyMessage;
    invoke-virtual {v5, v6, v4}, Les2/h;->a(...)     # AnyMessage -> VideoItemData
    check-cast v4, .../kmm/VideoItemData;
    iget-object v4, v4, .../kmm/VideoItemData;->right_info:...
```

**重写要点**：MVL 是「服务端下发样式」。要脱离 APP 复刻，只解析 `block_type == VideoItemData` 的块即可，其余（广告/运营位）丢弃。

---

## 2 `cover_info_query.CoverInfoQueryApp/AppQuery`（更正：发布页选封面）

| 环节 | 证据 |
|---|---|
| 服务名/路径 | `temp/reverse/smali/smali_all/classes7/rb3/b.smali:205`（服务名）、`:210`（path） |
| 发送方法 | 同文件 `:166` `sendRequest()` → `:215` `KMMPBProtocolManager.s(Message, cb, service, path)` |
| 请求消息 | 同文件 `:170` `GetCoverRequest$Builder`，`:193` 仅写 `builder.cid`，`:197` `build()` |
| 请求字段 | `temp/reverse/smali/smali_all/classes26/com/tencent/qqlive/protocol/pb/kmm/GetCoverRequest.smali:38` `cid` = 字段号 **1**（**没有 vid/fields/platform**） |
| 响应字段 | `temp/reverse/smali/smali_all/classes26/com/tencent/qqlive/protocol/pb/kmm/GetCoverResponse.smali:38` `cover_info:PublishCoverInfo`(1)、`:40` `cover_suggestion:String`(2) |
| 唯一调用方 | `temp/reverse/smali/smali_all/classes7/com/tencent/qqlive/mediumvideo/publishpage/cover/CoverPublishPageController.smali:3693-3745`：`new rb3/b` → `C(cid)` → `loadData()`；cid 取自 `PublishCoverInfo.cid`(`:3727`) |

```smali
    # temp/reverse/smali/smali_all/classes7/rb3/b.smali:193-215（节选 6 行）
    iput-object v1, v0, .../GetCoverRequest$Builder;->cid:Ljava/lang/String;
    invoke-virtual {v0}, .../GetCoverRequest$Builder;->build()...
    const-string/jumbo v1, "trpc.video_media.cover_info_query.CoverInfoQueryApp"
    const-string/jumbo v2, "/trpc.video_media.cover_info_query.CoverInfoQueryApp/AppQuery"
    invoke-static {v0, p0, v1, v2}, .../KMMPBProtocolManager;->s(...)I
```

| 消息 | 号 | 字段 | 类型 |
|---|---|---|---|
| `GetCoverRequest` | 1 | `cid` | string |
| `GetCoverResponse` | 1 | `cover_info` | `PublishCoverInfo` |
| | 2 | `cover_suggestion` | string |
| `PublishCoverInfo` | 1 | `cid` | string |
| | 2 | `horizon_image_url` | string（横版封面候选） |
| | 3 | `vertical_image_url` | string（竖版封面候选） |
| | 4 | `title` | string |
| | 5 | `cover_desc` | string |

> lead 实测 `pbaccess.video.qq.com` 返回 `{"ret":10401,"msg":"unknow error."}` = **该网关没有这条 cgi 的路由**；客户端走 `KMMPBProtocolManager.s`（KMM 系网关），不是 pbaccess。**结论：未实测/需正确网关，且业务上与本任务无关，别再投入。**

---

## 3 封面/媒资三条候选路径

| 路径 | cid→媒资 | 标题 | 简介 | 封面 | 演职员 | 年份/地区 | 集数→vid | 状态 |
|---|---|---|---|---|---|---|---|---|
| `AppQuery`（§2） | 名义 cid | `PublishCoverInfo.title` | `cover_desc` | `horizon/vertical_image_url` | ❌ | ❌ | ❌ | ❌ 网关不路由 |
| **`float_vinfo2`（§4）** | ✅ 直接 | ✅ | ✅ | ✅ `pic` | 仅名字数组 `nam` | 仅 `year` | ✅ `video_ids` | ✅ 实测 |
| `MbSearchHttp`（§3.1） | ⚠️ 需关键词 | ✅ | ✅ | ✅ | ✅ 结构化 | ✅ | ✅ `episodeInfoList` | ✅ 已实测 |

### 3.1 `MbSearchHttp` 的 pb 底座（本次新还原，补演职员/地区/年份）

`POST https://pbaccess.video.qq.com/trpc.videosearch.mobile_search.HttpMobileRecall/MbSearchHttp`（纯 JSON，参数与响应层级见 `docs/13` §2.1）。其 JSON 即下列 pb 的 JSON 映射：

| 消息 | 关键字段号 |
|---|---|
| `MbSearchVideoBase`（`temp/reverse/smali/smali_all/classes13/com/tencent/qqlive/protocol/pb/kmm/search/MbSearchVideoBase.smali`） | `4 video_doc`、`6 video_type`、`7 type_name`、**`8 title`**、`9 year`、`12 area`、`13 language`、**`14 directors`**、**`15 actors`**、**`17 play_sites`**、**`18 descrip`**、`19 views`、`23 img_url`、`28 sub_title`、`31 dynamic_img_url`、`50 upay_info`、`60 episode_updated` |
| `OnePlaySource` | `1 ui_type`、`2 show_name`、**`7 total_episode`（总集数）**、**`8 episode_info_list`**、`11 playsource_pay_type`、`12 want_episode_info_list`、`15 has_pre_page_episodes` |
| `EpisodeInfo`（`episode_info_list` 元素，`OnePlaySource$Companion$ADAPTER$1.smali:243` 引用 `EpisodeInfo;->ADAPTER`） | **`1 id`（vid）**、`2 data_type`、`3 url`、**`4 title`（"第 12 集"）**、`5 mark_label`、`7/8 check_up_time(_stamp)`、`10 img_url`、`11 duration`、`26 pay_status` |

> ⚠️ `proto_dump.py` 对 `MbSearchVideoBase` 会输出重复名（`8/9: title`、`28/29: sub_title`、`19/20: views`），是 §A2 的寄存器复用误配；上表为 `encode()` 复核后的结果。
> 局限：入参是 `query` 关键词不是 cid —— cid→媒资仍以 `float_vinfo2` 首选，本接口用于补演职员/地区/年份。

---

## 4 `float_vinfo2`（可落地替代，实测可用）

| 项 | 值 |
|---|---|
| URL | `GET https://node.video.qq.com/x/api/float_vinfo2?cid=<cid>` |
| 编码/鉴权 | 明文 JSON / 无（实测 200，1843 bytes） |
| 客户端使用 | **0 处**（`float_vinfo` 字符串检索 0 命中），属网页/H5 侧 |

| 路径 | 类型 | 含义 |
|---|---|---|
| `c.title` | string | 标题（与详情页 `Poster.title` 同源） |
| `c.description` | string | **简介**（getPage 主体不给，这里白拿） |
| `c.pic` | string | 竖版封面 URL |
| **`c.video_ids`** | string[] | **全部正片 vid（样本 49 个），顺序即集数** |
| **`c.clips_ids`** | string[] | **花絮/预告 vid**，与正片分开 |
| `c.year` | string | 年份 |
| `c.type` | int/string | 内容类型 |
| `c.column_id` | int | 栏目 id（`docs/13` 一致） |
| `c.vid` | string | 代表 vid（单视频时=该 vid） |
| `typ` | string[][] | 标签，如 `[["脱口秀"]]` |
| `nam` | string[][] | 演职员/嘉宾名字数组（无角色） |
| `downright` | string[] | 角标文案，语义未确认 |

```python
eps = c["video_ids"]                                   # 正片，顺序即集数
episode = {i + 1: vid for i, vid in enumerate(eps)}     # 第 N 集 -> vid
extras = set(c["clips_ids"])                           # 花絮，别混进选集
```

局限：无评分/地区/角色（用 §3.1 补）、**无付费标记**（用 `getinfo` 的 `preview` vs `td`，`docs/13` §3）、长剧分页未观测。

---

## 5 `VideoDetailRequest` / `VideoDetailResponse` / `VideoItemData` 字段表

> 字段号用 `tools/proto_dump.py` 出，**逐条按 `$Companion$ADAPTER$1.smali` 的 `encode()` 复核**（§A2）。

### 5.1 `VideoDetailRequest`（4 字段）

| 号 | 字段 | 类型 | 说明 |
|---|---|---|---|
| 1 | `page_params` | map | §1.2 的 16 键 |
| 3 | `ad_request_context_info` | `AdRequestContextInfo` | 广告上下文，可空 |
| 4 | `page_context` | map | 翻页/刷新上下文，响应回带 |
| 5 | `extra_data` | `ExtraData` | 透传 |

证据：`temp/reverse/smali/smali_all/classes13/com/tencent/qqlive/protocol/pb/kmm/VideoDetailRequest.smali:201`(page_params)、`:206`(ad)、`:218`(page_context)、`:223`(extra_data)；装配 `temp/reverse/smali/smali_all/classes5/com/tencent/qqlive/kmm/videodetail/model/r1.smali:3061-3098`。

### 5.2 `VideoDetailResponse`

| 号 | 字段 | 类型 | UI 对应 |
|---|---|---|---|
| 1 | `modules` | `Module[]` | 整页所有区块 |
| 2 | `report_page_id` | string | 埋点页 id |
| 3 | `report_dict` | map | 埋点参数 |
| 4 | `extra_data` | `ExtraData` | 透传 |
| 5 | `has_next_page` | bool | 是否还有 `getBlockList` 分页 |
| 6 | `page_context` | map | 回传 |

### 5.3 `VideoItemData`（选集/推荐的最小单元）

| 号 | 字段 | 类型 | UI |
|---|---|---|---|
| 1 | `base_info` | `VideoItemBaseInfo` | vid/cid/时长/播放类型（§5.4） |
| 2 | `ui_info` | `VideoItemUIInfo` | 封面标题：`1 poster`、`2 player_ui_info`、`3 offline_cache_info`、`4 float_ui_info`、`5 show_attent_progress`、`6 switch_ui_infos`、`7 video_creation_info` |
| 3 | `right_info` | `VideoRightInfo` | 付费/试看（§5.6） |
| 4 | `sequent_play_info` | `VideoSequentPlayInfo` | 下集浮层：`1 poster`、`3 operation`、`4 count_down_duration`、`5 ui_type` |
| 5 | `transfer_info` | `VideoItemTransferInfo` | 互转 |
| 6 | `share_item` | `ShareItem` | 分享 |
| 7 | `key_list` | `VideoItemKeyList` | `1 video_end_recommend_key`、`2 promotion_app_key` |
| 8 | `all_languages` | list | 多语言 |
| 9 | `ads_info` | `VideoItemAdsInfo` | 广告 |
| 10 | `businessInfo` | `VideoItemBusinessInfo` | `1 sub_title_list`、`2 language_info`、`3 video_category` |

### 5.4 `VideoItemBaseInfo`（32 号 / 31 字段，前 25）

| 号 | 字段 | 类型 | 号 | 字段 | 类型 |
|---|---|---|---|---|---|
| 1 | `vid` | string | 14 | `forbid_video_interact` | bool |
| 2 | `cid` | string | 15 | `forbid_interact_play` | bool |
| 3 | `skip_start` | int | 16 | `is_interact_play` | bool |
| 4 | `skip_end` | int | 17 | `interact_info` | `VideoDetailInteractInfo` |
| 5 | `is_traitor` | bool | 18 | `is_vr` | bool |
| 6 | `video_type` | int | 19 | `is_ai_interact_play` | bool |
| 7 | `is_video_overview` | bool | 20 | `is_prize_video` | bool |
| 8 | `stream_ratio` | float | 21 | `is_hidden_voice_subtitle` | bool |
| 9 | `cast_policy` | `VideoCastPolicy` | 22 | `upload_time` | long |
| 10 | `is_no_store_watch_history` | bool | 23 | `upload_ip_area` | string |
| 11 | `video_file_size` | long | 24 | `play_type` | `VideoPlayType` |
| 12 | `audio_file_size` | long | 25 | `video_duration` | int |
| 13 | —（缺号） | — | 26–32 | `cast_policy_map`、`segment_start`、`segment_end`、`highlight_starting_time`、`switch_config`、`skip_start_info`、`skip_end_info` | map/int/`VideoSkipInfo` |

```smali
    # VideoItemBaseInfo$Companion$ADAPTER$1.smali:1106-1112（vid = tag 1）
    sget-object v0, Lcom/squareup/wire/kmm/ProtoAdapter;->STRING:...
    const/4 v2, 0x1                       # tag
    iget-object v3, p2, .../VideoItemBaseInfo;->vid:Ljava/lang/String;
    invoke-virtual {v0, p1, v2, v3}, .../ProtoAdapter;->encodeWithTag(...)V
```

证据：`temp/reverse/smali/smali_all/classes13/com/tencent/qqlive/protocol/pb/kmm/VideoItemBaseInfo$Companion$ADAPTER$1.smali:1108-1112`(vid=1)、`:1126-1130`(cid=2)、`:1134`(skip_start=3)、`:1198`(is_video_overview=7)；名称集合见同目录 `VideoItemBaseInfo.smali:4413`(`"vid="`)、`:5773`(`"VideoItemBaseInfo{"`)。

### 5.5 `Poster`（标题/副标题/封面）

| 号 | 字段 | 号 | 字段 |
|---|---|---|---|
| 1 | `title`（主标题=节目名） | 5 | `picture_ratio`(float) |
| 2 | `sub_title`（"更新至第12集"/选集按钮集数） | 6 | `face_point`(人脸焦点) |
| 3 | `third_title`（评分/标签行常见） | 7 | `image_url_16_9` |
| 4 | `image_url`（**封面**） | 8 | `image_url_3_4` |
| | | 9 | `is_vertical_image`(bool) |

### 5.6 `VideoRightInfo`（付费/试看权威位）

| 号 | 字段 | 号 | 字段 |
|---|---|---|---|
| 1 | `pay_type`（付费类型，枚举未确认） | 8 | `is_pugc_knowledge` |
| 2 | `copy_right` | 10 | `cid_pay_type`（整专辑付费） |
| 3 | **`preview_play_time`（试看秒数）** | 11 | `vid_encrypt` |
| 4 | `preview_button_title` | 12 | `cloud_res` |
| 5 | `show_state`（上架/下架） | 13 | `right_extra_params`(map) |
| 6 | `web_play_url` | 14 | `is_audio_play_mode` |
| 7 | `error_info`（不可播原因） | | |

### 5.7 字段 → UI 对照

| UI 位置 | 数据来源 |
|---|---|
| 大标题 | `ui_info.poster.title` |
| 副文案（更新至/评分/标签） | `poster.sub_title`、`poster.third_title`、`businessInfo.sub_title_list` |
| 封面 | `poster.image_url` / `image_url_16_9` / `image_url_3_4` |
| 分类/地区行 | `businessInfo.video_category` + `VideoDetailCategoryInfo`(`4 first_category`、`5 second_category`、`6 third_category`) |
| 简介 | **不在 getPage**：`GetVideoDetailExtraData`（§7.5）或 `float_vinfo2.c.description` |
| 演职员 | getPage 是运营块（未还原）；用 `MbSearchHttp` 的 `directors`(14)/`actors`(15) 兜底（§3.1） |
| 集数/更新 | `poster.sub_title` 文本 + `EpisodeCountInfo{1 title,2 sub_title,3 count_text}` |
| 选集格 | 选集 `Section.block_list` → `Block.data_` → `VideoItemData`（§6.1） |
| 付费/试看角标 | `right_info.pay_type` / `preview_play_time` / `preview_button_title` |
| 下集预告浮层 | `sequent_play_info` |
| 相关推荐 | 同响应内的推荐 `Module`（§7.1） |

---

## 6 选集 / 分集列表

### 6.1 应用内路径（权威）

1. `VideoDetailResponse.modules[]` → `Module.sections[]`；
2. 选集区块的 `Section.block_list`（`BlockList`）内每个 `Block`；
3. `Block.data_`(AnyMessage) 用 `VideoItemData.ADAPTER` 解码 → `VideoItemData`；
4. `VideoItemData.base_info.vid` = 该集 vid，`base_info.cid` = 专辑；
5. 顺序即服务端下发顺序（`DetailEpisodeListRepository` 只过滤不排序：`temp/reverse/smali/smali_all/classes5/com/tencent/qqlive/kmm/videodetail/celllist/DetailEpisodeListRepository.smali:1110-1184`，不可播则跳过 `:1158`）。

```python
for m in resp.modules:
    for s in m.sections:
        if not is_episode_section(s):        # section_type 取值未确认
            continue
        for b in s.block_list.blocks:
            it = decode(b.data_, VideoItemData)          # AnyMessage
            if it:
                yield (it.ui_info.poster.sub_title, it.base_info.vid)
```

### 6.2 「第 N 集 → vid」三种取法

| 取法 | 可靠性 | 说明 |
|---|---|---|
| **`float_vinfo2.video_ids` 下标 +1** | ✅ 推荐（实测可用） | 顺序即集数；无付费标记 |
| `MbSearchHttp` 的 `playSites[].episodeInfoList[]` | ✅ 可用 | `EpisodeInfo.id`(1)=vid、`title`(4)="第12集"、`total_episode`(7)=总集数 |
| getPage 的选集 blocks 顺序 | ⚠️ 需自测 | 顺序可信，但"哪个 Section 是选集"判据**未确认**，且可能分页（`getBlockList`） |

> 无独立 `episode_no` 字段：集数只能取 `poster.sub_title` 文本或 `EpisodeInfo.title`。

### 6.3 正片 / 花絮 / 预告区分

| 通道 | 判据 |
|---|---|
| `float_vinfo2` | `video_ids`=正片、`clips_ids`=花絮/预告（容器级，最干净） |
| getPage | `base_info.video_type`(6)、`base_info.is_traitor`(5=预告)；**枚举取值未确认**，建议用文本兜底 |
| `MbSearchHttp` | `EpisodeInfo.mark_label`(5)、`pay_status`(26) |

### 6.4 首集快速通道

`page_params.need_first_episode_info="1"`（`temp/reverse/smali/smali_all/classes5/wu2/a.smali:15191`）时服务端带回首集 `FirstEpisodeInfo`：`1 vid`、`2 cid`、`3 image_url`、`4 action_url`、`5 action_title`。重写时可只取首集+首屏，避免一次拉全量选集。

---

## 7 相关推荐 / 直播 / 下载 / 计数 / 分享 / 片单

### 7.1 详情页内相关推荐

**无独立接口**：就是 `getPage` 的 `modules[]` 里 id 不同的推荐 `Module`（猜你喜欢/看了又看），卡内仍是 `Block.data_`→`VideoItemData`。片尾推荐位字段：`VideoItemKeyList.video_end_recommend_key`(1)、`promotion_app_key`(2)。

### 7.2 直播推荐（本轮补齐：请求装配已定位）

| 项 | 值 |
|---|---|
| 路径 | `/trpc.live_main_logic.live_long_video_accompany.LiveLongVideoAccompany/RecommendForVideoPage` |
| 装配处 | `temp/reverse/smali/smali_all/classes5/com/tencent/qqlive/kmm/videodetail/livependant/model/LiveAccompanyWatchModel.smali:1023-1033`：`new VBPBRequest(req, ADAPTER, "…LiveLongVideoAccompany", "/…/RecommendForVideoPage")` |
| 请求构造 | 同文件 `:1003` 调 `d(VideoIdSet)` → 返回 `VideoPageLiveRecRequest`（`:584` 方法签名 `d(Lcom/…/VideoIdSet;)Lcom/…/VideoPageLiveRecRequest;`），即**入参是 `VideoIdSet{1 vid,2 cid,3 lid}`** |
| 请求字段 | `VideoPageLiveRecRequest`：`1 page_params`、`2 page_context`、`3 from_promotion(bool)` |
| 响应字段 | `VideoPageLiveRecResponse`：`1 rec_live_info`、`2 start_live_info`、`3 interval(long)`、`4 page_context`；`rec_live_info.rec_item[]`=`LiveRecItem{1 user_info,2 title,3 operation,4 bg_color,5 report_dict}` |
| 另一调用点 | `temp/reverse/smali/smali_all/classes3/com/tencent/qqlive/kmm/newprfloat/handler/business/livependant/LivePendantPollModel.smali:235`（浮窗轮询复用同一路径） |

### 7.3 下载页推荐

`/trpc.video_detail.download_rec.DRDownloadRecommendService/getRecommend`（`temp/reverse/smali/smali_all/classes6/com/tencent/qqlive/kmm/videodownload/downloadpage/common/recommend/c.smali:181,190`）。

| 消息 | 字段号 |
|---|---|
| `DRDownloadRecommendRequest` | `1 cids(list)`、`2 from(int)`、`3 page_context(string)`、`4 ad_request_data(Any)`；声明见 `temp/reverse/smali/smali_all/classes24/com/tencent/qqlive/protocol/pb/DRDownloadRecommendRequest.smali:38,40,50,52` |
| `DRDownloadRecommendResponse` | `1 ishave_next_page`、`2 err_code`、`3 page_context`、`4 ui_data(list)`、`5 ad_rsp_data(Any)`；声明见 `temp/reverse/smali/smali_all/classes24/com/tencent/qqlive/protocol/pb/DRDownloadRecommendResponse.smali:42,44,46,48` |

### 7.4 计数（纯埋点，可忽略）

`/trpc.video_detail.counter_server.CounterWriteService/Inc`：`temp/reverse/smali/smali_all/classes10/du4/a.smali:783,788`；另一处 `temp/reverse/smali/smali_all/classes2/wy1/e.smali:1350,1355`。

### 7.5 扩展数据（简介等的来源）

| 项 | 值 |
|---|---|
| 服务/路径 | `trpc.ventry.tools.VideoDetailExtraDataService` + `/...GetVideoDetailExtraData`（`temp/reverse/smali/smali_all/classes22/mk2/f.smali:1083-1093`） |
| 请求 | `VideoExtraDataListRequest`：`1 cid`、`2 vid`、`3 request_items(List<VideoExtraDataItem{1 scene, 2 extra_params}>)` |
| 响应 | `VideoExtraDataListResponse`：`1 response_params(Map)` —— **键名未还原**（按 scene 回填，客户端按 key 取） |

### 7.6 分享 / 7.7 片单

| 用途 | 路径 | 证据 |
|---|---|---|
| 分享签名 | `/trpc.video_detail.share_info.ShareInfo/GetShareItemSign` | `temp/reverse/smali/smali_all/classes10/com/tencent/qqlive/ona/share/model/QQShareSignModel.smali:557` |
| 分享海报 | `/trpc.share.share_poster.SharePoster/GetSharePosterInfo` | `temp/reverse/smali/smali_all/classes32/zi1/d.smali:336,341` |
| 专辑列表/详情 | `VideoListService/getAlbumList`（classes10）、`VideoAlbumListOperationService/getAlbumListDetail`（classes9）、`queryAlbum` / `queryAlbumList` / `CreateAlbum` / `updateAlbum` / `batchQueryAlbumState`（classes8） | 字符串表 |
| 列表消息 | `VideoListRequest{1 page_params,3 page_context}` → `VideoListResponse{1 modules,2 has_next_page,3 page_context,4 report_page_id,5 report_dict,6 extra_data,7 extra_transmission_params}` | classes13 |

---

## 8 客户端重写片段

### 8.1 Python：cid → 标题/封面/简介/全部选集 vid（只用可落地接口）

```python
# -*- coding: utf-8 -*-
import json, re, urllib.parse, urllib.request

FLOAT = "https://node.video.qq.com/x/api/float_vinfo2?cid="
UA = "Mozilla/5.0 (Linux; Android 12) AppleWebKit/537.36 Chrome/120 Mobile Safari/537.36"

def _get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=10) as r:
        body = r.read().decode("utf-8", "replace")
    m = re.match(r"^\s*[\w$.]+\s*\(\s*(\{.*\})\s*\)\s*;?\s*$", body, re.S)  # JSONP 兜底
    return json.loads(m.group(1) if m else body)

def _flat(v):
    out = []
    for x in v or []:
        s = x[0] if isinstance(x, list) and x else x
        if isinstance(s, str) and s and s not in out:
            out.append(s)
    return out

def resolve(cid, vid=None):
    d = _get_json(FLOAT + urllib.parse.quote(cid))
    c = d.get("c") or {}
    vids = [v for v in (c.get("video_ids") or []) if v]
    return {
        "cid": cid,
        "title": c.get("title") or "",
        "description": c.get("description") or "",
        "cover": c.get("pic") or "",
        "year": c.get("year") or "",
        "type": c.get("type"),
        "column_id": c.get("column_id"),
        "tags": _flat(d.get("typ")),
        "people": _flat(d.get("nam")),
        "positive_vids": vids,
        "clips_vids": [v for v in (c.get("clips_ids") or []) if v],
        "episodes": {str(i + 1): v for i, v in enumerate(vids)},   # 第 N 集 -> vid
        "play_vid": vid or (vids[0] if vids else c.get("vid")),
        "source": "float_vinfo2",
    }
```

要付费/时长：对 `play_vid` 调 `getinfo`（`docs/18` 参数），`preview >= td` 判免费（`docs/13` §3）。

### 8.2 规范化结构（JSON Schema 风格）

```json
{
  "type": "object",
  "required": ["cid", "title", "episodes", "source"],
  "properties": {
    "cid": {"type": "string"},
    "title": {"type": "string"},
    "subtitle": {"type": ["string", "null"], "description": "更新状态/评分文本"},
    "description": {"type": ["string", "null"]},
    "cover": {"type": "string", "format": "uri"},
    "year": {"type": ["string", "null"]},
    "region": {"type": ["string", "null"], "description": "float_vinfo2 无 → null，用 MbSearchHttp 补"},
    "rating": {"type": ["number", "null"], "description": "未确认来源 → null"},
    "tags": {"type": "array", "items": {"type": "string"}},
    "people": {"type": "array", "items": {"type": "string"}},
    "episode_total": {"type": ["integer", "null"]},
    "episodes": {"type": "object", "description": "第 N 集(1 基) -> vid",
                 "additionalProperties": {"type": "string"}},
    "clips": {"type": "array", "items": {"type": "string"}, "description": "花絮/预告 vid"},
    "play_vid": {"type": "string"},
    "pay": {"type": ["object", "null"], "description": "仅 getinfo 后可填",
            "properties": {"free": {"type": "boolean"}, "preview_seconds": {"type": "integer"},
                           "duration": {"type": "integer"}}},
    "source": {"type": "string", "enum": ["float_vinfo2", "mvl_getPage", "mock"]}
  }
}
```

---

## 9 状态与缺口

| 项 | 状态 | 说明 |
|---|---|---|
| 详情页主链路（MVL + `VideoDetailRequest`） | ✅ 定案 | 服务名/路径/装配/响应适配器均有行号 |
| `page_params` 16 键 + `page_id=page_detail` | ✅ 定案 | `temp/reverse/smali/smali_all/classes5/wu2/a.smali:14728` |
| pb 字段号（Request 4 / Response 6 / VideoItemData 10 / BaseInfo 32 / Poster 9 / RightInfo 14 / Section / Block / Module / EpisodeInfo 等） | ✅ 还原 | §A2 可复现 |
| `cover_info_query/AppQuery` | ✅ 还原 + ❌ 定性更正 | 发布页选封面；pbaccess 10401=不路由 |
| `float_vinfo2` | ✅ 实测可用 | 客户端 0 引用 |
| `GetVideoDetailExtraData.response_params` 键名 | ❌ 未还原 | 按 `scene` 回填，需抓包或逐 scene 试探 |
| 选集 `section_type`/`section_id` 取值 | ❌ 未确认 | 无法静态判定"哪个 Section 是选集" |
| `VideoPlayType`/`VideoItemShowState`/`VideoCastPolicy` 枚举值 | ❌ 未确认 | 只知字段位置，不知数值语义 |
| 演职员、年份、地区 | ⚠️ 部分 | getPage 是运营块；`MbSearchHttp` 可补；**评分仍未确认** |
| 直播推荐 ↔ `VideoPageLiveRecRequest` 绑定 | ✅ 定案（本轮补齐） | 装配处 `temp/reverse/smali/smali_all/classes5/com/tencent/qqlive/kmm/videodetail/livependant/model/LiveAccompanyWatchModel.smali:1003,1023-1033` |
| 播放地址通道 | ➡️ 不在 B3 | 字符串 `vv.video.qq.com/getinfo` 0 命中，见 `docs/18/20` |
| 线上实测 | ❌ 无 | getPage 系列一次未打；trpc 帧格式见 `docs/15` |

---

## 附录 A 复现命令

### A1 定位一个类的真实 smali 路径（33 个 dex 已全量在 `temp/reverse/smali/smali_all/`）

```powershell
cd D:\NET\ai\media-service
# 按文件名找（混淆类常落在顶层单字母目录）
Get-ChildItem smali_all -Recurse -Filter 'b.smali' | Where-Object FullName -match 'classes7\\rb3\\'
Get-ChildItem smali_all -Recurse -Filter 'wu2' -Directory
# 按内容找（服务名/path 字面量）
tools\rg\ripgrep-14.1.1-x86_64-pc-windows-msvc\rg.exe -a -n --no-messages 'cover_info_query' temp/reverse/smali/smali_all\classes7
```

### A2 字段号复核（`encode()` 逐字段配对）

```powershell
python tools\proto_dump.py temp/reverse/smali/smali_all\classes13 com/tencent/qqlive/protocol/pb/kmm tmp_proto13.txt   # 粗表
# 再按 encode() 复核（复核脚本为自建分析脚本，不属仓库文件，可放在任意工作目录）：
python <你的脚本目录>\adb.py 'temp/reverse/smali/smali_all\classes13\com\tencent\qqlive\protocol\pb\kmm' VideoItemBaseInfo VideoItemData
python <你的脚本目录>\adb.py 'temp/reverse/smali/smali_all\classes26\com\tencent\qqlive\protocol\pb\kmm' Poster Module Section
```

复核思路（wire 生成的 `encode()` 每字段必是 `iget` → `const tag` → `encodeWithTag(writer, tag, value)` 三段式）：

```python
IGET  = re.compile(r'^\s*iget\S*\s+(\w+),\s*(?:p\d|\w+),\s*L[\w/$]+;->(\w+):')
CONST = re.compile(r'^\s*const(?:/4|/16)?\s+(\w+),\s*(0x[0-9a-fA-F]+|-?\d+)')
# encodeWithTag 命中时：静态调用 regs[1]=tag, regs[2]=value；虚调用 regs[2]=tag, regs[3]=value
```

> **踩坑**：`proto_dump.py` 把 `decode()` 与 `encode()` 的寄存器混在一张表，导致 `VideoItemBaseInfo` 出现 8 个 `cid`（tag 号码配错字段名）。**字段号可信，字段名必须按 `encode()` 复核** —— 本文全部按此出表。

### A3 trpc 封包

`VBPBRequest(Message, ProtoAdapter, serviceName, path)`（`temp/reverse/smali/smali_all/classes22/mk2/f.smali:1093`、`temp/reverse/smali/smali_all/classes5/com/tencent/qqlive/kmm/videodetail/model/r1.smali:3159`）最终包成 `com.tencent.trpc.proto.standard.common.vbpb.RequestProtocol`（classes8），帧格式见 `docs/15_TRPC二进制封包还原.md`。
