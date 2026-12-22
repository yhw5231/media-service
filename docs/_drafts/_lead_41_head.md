# 41 · 视频接口全集与客户端重写指南

> **这份文档回答什么**：腾讯视频 Android 客户端里**所有跟"视频"有关的接口**——首页/频道、
> 分类、搜索、详情、选集、播放、弹幕、历史、收藏、直播——分别是什么、怎么请求、字段怎么读，
> 以及**怎么据此从零写一个简单的客户端**（第 6 章给可运行代码）。
>
> 它和 `docs/40`（溯源文档）的关系：40 讲"结论从哪个 smali 文件来"，41 讲"接口怎么用"。
> 两份文档的证据都来自同一批 smali，状态标记一致。

---

## 0. 使用说明

### 0.1 状态标记（与 docs/40 完全一致）

| 标记 | 含义 |
|---|---|
| **实测** | 本文写作时对线上服务真实发过请求，附状态码/字节数/关键回显 |
| **静态还原** | 从 smali 完整读出请求与响应结构，**没有**线上验证 |
| **未确认** | 有关键缺口（缺参数、缺 schema、缺登录态），已写清缺什么 |

行号引用一律指向 **手机版 9.04.90.32548** 的反编译目录 `temp/reverse/smali/smali_all/classesN/`
（该版本口径见 `docs/40` §2；`temp/reverse/smali/smali3/5/7/...` 是旧样本 9.04.80，行号不通用）。

> 约定：文中的 `§x.y` 指**本文**的小节号；引用其它文档时一律写成 `docs/NN §x.y`。

### 0.2 三条"先读这个"

1. **端点是分层的**：客户端里所有数据接口都是 `POST /trpc.<域>.<服务>/<方法>` 打到一个
   **透明网关** `pbaccess.video.qq.com`；真正吃 JSON 的只有少数"http 风格"接口
   （搜索主接口就是）。网关接受 `Content-Type: application/json`、`application/pb`（明文 protobuf）
   两种编码，**不接受** 16 字节 TRPC 帧（帧会得到 `{"ret":400,"msg":"server err"}`，实测）。
2. **匿名能拿到什么**：搜索、专辑详情（`float_vinfo2`）、播放信息（网页端参数集）**全部匿名可用**；
   需要登录态的只有"个性化"接口（历史、收藏、追剧、预鉴权、清晰度资格）。
3. **能重写的最小客户端**：`搜索 → 详情 → 播放` 三段全链路**已实测跑通**（第 6 章参考实现
   `tools/miniclient.py` 可直接运行）。首页 MVL 接口**路径与编码通、业务参数未确认**（§2.6）。

### 0.3 推荐阅读顺序

| 你想做的事 | 读 |
|---|---|
| 只要「搜索 + 播放」 | §3 → §5.2 → §6 |
| 要做首页 / 频道瀑布流 | §2（注意 §2.6 的缺口与降级方案） |
| 要做详情页 / 选集 | §4（`float_vinfo2` 是能落地的路径） |
| 要做播放器（含弹幕） | §5 |
| 要一份"这个接口到底通不通"的清单 | §1 总表 + §8 状态汇总 |

---

## 1. 全景：视频相关接口分组总表

手机版一共引用 **530 条** `trpc.*` RPC 路径与 **120 个**业务 URL（`tools/_endpoints.json`，
全量清单见附录 A）。其中**跟视频内容直接相关**的是下面这些；其余是广告、游戏、活动、上报。

### 1.1 首页 / 页面框架

| 能力 | 接口 | 编码 | 状态 | 详见 |
|---|---|---|---|---|
| 首页 / 频道页数据（主力） | `POST pbaccess/trpc.multi_vector_layout.mvl_controller.MVLPageService/getMVLPage` | 明文 PB（也吃 JSON） | **路径通 / 业务参数未确认** | §2.3 |
| 卡片增量刷新 | `.../MVLPageService/getMVLCard` | 明文 PB | 静态还原 | §2.3 |
| 二级页 | `.../MVLSecondPageService/getMVLPage` | 明文 PB | 静态还原 | §2.2 |
| 个人中心页 | `.../MVLPersonalService/getMVLPage` | 明文 PB | 静态还原 | §2.2 |
| 顶部导航（tab 栏） | `.../MVLNavigationService/getNaviPage` | 明文 PB | 静态还原 | §2.3 |
| 频道清单 | `pbaccess/trpc.navigation.app_nav.AppNav/GetChannelList` | 明文 PB | 静态还原 | §2.2 |
| 高保真页（运营页） | `pbaccess/trpc.channel.high_fidelity.HighFidelity/GetPage` | 明文 PB | 静态还原 | §2.3 |
| 玲珑主题页（H5/动态） | `pbaccess/trpc.linglong.theme_builder.HTTPService/page` | JSON | 静态还原 | §2.3 |
| 卡片包（动态化 UI） | `.../trpc.vector_layout.vl_card_moudle.VlCardModule/GetFullCardPackage` | 明文 PB | 未确认 | §2.6 |

### 1.2 搜索 / 联想 / 榜单

| 能力 | 接口 | 编码 | 状态 | 详见 |
|---|---|---|---|---|
| **搜索（主）** | `POST pbaccess/trpc.videosearch.mobile_search.HttpMobileRecall/MbSearchHttp` | **JSON** | **实测可用** | §3.1 |
| 搜索联想 | `.../trpc.videosearch.smartboxServer.SugRecall/GetSug` | 明文 PB | 静态还原（网关拒手搓 body） | §3.5 |
| 热搜榜 | `.../trpc.videosearch.hot_rank.HotRankServant/HotRank` | 明文 PB | 静态还原 | §3.6 |
| 播放源列表 | `.../trpc.videosearch.search_cgi.http/load_playsource_list_info` | JSON | 静态还原 | §3.7 |
| 搜索上报 | `.../trpc.videosearch.client_search_report.ClientReportHttp/ReportHttp` | JSON | 静态还原（可省） | §3.7 |
| 关注/追剧流 | `.../trpc.channel.foru.ForUService/RefreshForYouChasing` | 明文 PB | 静态还原（需登录） | §3.7 |
| 短视频批量信息 | `.../trpc.feeds.trpc_short_video_card.BatchShortVideo/batchShortVideoInfo` | 明文 PB | 静态还原 | §3.7 |

### 1.3 详情 / 选集 / 媒资

| 能力 | 接口 | 编码 | 状态 | 详见 |
|---|---|---|---|---|
| **专辑详情（可落地）** | `GET node.video.qq.com/x/api/float_vinfo2?cid=` | JSON | **实测可用** | §4.4 |
| 详情页主体（客户端真实用） | `POST .../com.tencent.qqlive.protocol.pb.VideoDetailService/getPage` | 明文 PB | 静态还原（结构完整，未实测） | §4.1/§4.5 |
| 详情扩展数据 | `.../trpc.ventry.tools.VideoDetailExtraDataService/GetVideoDetailExtraData` | 明文 PB | 未确认 | §4.7 |
| 封面查询（**不是**详情） | `.../trpc.video_media.cover_info_query.CoverInfoQueryApp/AppQuery` | 明文 PB | 实测网关无路由 | §4.2 |
| 片单 / 专辑列表 | `.../trpc.universal_backend_service.video_list.VideoListService/getAlbumList` | 明文 PB | 未确认 | §4.7 |
| 分享签名 / 海报 | `.../trpc.video_detail.share_info.ShareInfo/GetShareItemSign`、`SharePoster/GetSharePosterInfo` | 明文 PB | 未确认 | §4.7 |

### 1.4 播放（观看）

| 能力 | 接口 | 编码 | 状态 | 详见 |
|---|---|---|---|---|
| **取播放信息（网页端参数）** | `GET vv.video.qq.com/getinfo` | query | **实测可用** | §5.2 |
| **取播放信息（手机端参数）** | `POST vv.video.qq.com/getvinfo` | form | **实测可用（需 cKey 2.0）** | §5.2 |
| 备份 / 双栈 / 测试入口 | `vv6` / `bkvv6` / `testvv` / `prevv` `.video.qq.com/getvinfo` | 同上 | 同构 | §5.2 |
| 校时 | `GET vv.video.qq.com/checktime?otype=json` | query | **实测可用** | §5.2 |
| 批量 | `POST vv.video.qq.com/batchvinfo` | form | 静态还原 | §5.2 |
| 广告/CDN 调度 | `GET vv.video.qq.com/getvmind`、`vv6/diffvmind` | query | 修订：**广告**调度 | §5.10 |
| 播前预鉴权 | `.../trpc.pre_auth.pre_auth_new.VideoPreAuthService/VideoPreAuth` | 明文 PB | 结构已还原（需登录） | §5.6 |
| 会员清晰度资格 | `.../definition_qualification_.../GetVipDefinitionInfo` | 明文 PB | 未确认 | §5.6 |
| 播放器附加 | `.../player_extra.PlayerExtraService/PlayerExtra` | 明文 PB | 未确认 | §5.6 |

### 1.5 弹幕

| 能力 | 接口 | 编码 | 状态 | 详见 |
|---|---|---|---|---|
| **弹幕总表** | `GET dm.video.qq.com/barrage/app/base/{vid}` | **gzip + protobuf** | 结构已还原 | §5.5 |
| **弹幕分片** | `GET dm.video.qq.com/barrage/app/segment/{vid}/{segment}` | gzip + protobuf | 结构已还原 | §5.5 |
| 弹幕分片（TRPC 新） | `.../BarrageViewAccess/GetDMSegmentInfo` | 明文 PB | 结构已还原 | §5.5 |
| 屏蔽词 | `.../barrage.word_shield.WordShield/GetWordShield` | 明文 PB | 结构已还原 | §5.5 |

### 1.6 历史 / 收藏 / 关注 / 直播 / 下载

| 能力 | 接口 | 状态 | 详见 |
|---|---|---|---|
| 播放历史 | `.../trpc.video_history.interface_server.InterfaceService/{GetList,AddOrUpdate,Del,DelAll,GetBatch,GetUI}` | 路径齐、字段缺 | §5.7 |
| 收藏 / 追剧 | `.../user_asset_list.UserAssetListService/{GetAssetList,AddAsset,DelAsset,UpdateAsset,BatchGetAsset}` | 结构已还原 | §5.7 |
| 融合关注 | `.../fusion_follow_read.FusionFollowReadClient/{QueryFollowList,CheckFollow}` | 未确认 | §5.7 |
| 直播信息 | `GET info.zb.video.qq.com/cgi-bin/getliveinfo` | 参数未还原 | §5.8 |
| 进房 / 刷新直播 | `.../LiveEnterServer/EnterLive`、`LiveInfoService/refreshLiveData` | 未确认 | §5.8 |
| 离线缓存清单 | `.../cache_list.CacheListService/GetCacheListV2` | 未确认 | §5.7 |

> **一句话取舍**：要"能跑"，只依赖 §1.2 的搜索、§1.3 的 `float_vinfo2`、§1.4 的 `getinfo`
> 三件套即可（第 6 章完整实现）；要"像原生 App"，才需要 MVL（§2）和 protobuf 详情页（§4.5），
> 而这两块的业务参数/网关路由仍有缺口。

---
