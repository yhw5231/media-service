# B1 首页 / 页面框架 / 频道导航（腾讯视频 Android 手机版）逆向草稿

> **证据版本声明（重要）**
> 本文所有 `smali` 行号都来自 **`temp/reverse/smali/smali_all/classesN/`**，该树对应手机版 **9.04.90.32548**
> （含 `kmm/home`、`ona/*`、`tvkplayer`，无 `i-tvbin`）。
> 目录里另有 `temp/reverse/smali/smali3/5/7/8/18/21/27/29/`，是 **9.04.80.32490** 的另一份反编译，
> **类名基本一致但行号不同**，本文**不引用**它的行号。
> 标「实测」的是 lead 在本会话给出的线上探测结论；标「推断」的是我按代码结构推出、
> **没有**线上验证的结论。
>
> **引用写法**：`classesN/.../Foo.smali:12-34` 是 `temp/reverse/smali/smali_all/classesN/com/tencent/qqlive/...` 的省略式，
> 省略段以该类所在包为准；完整路径与行号清单见 §8。

---

## 0. 结论速览

| # | 结论 | 状态 | 关键证据 |
|---|---|---|---|
| 1 | 首页/频道页 = 服务端下发**向量布局 MVL**：`modules → cards → Card.data(Any)`，不是固定模板 | 静态还原 | `classes24/.../pb/CardList.smali:36-44`；`classes25/.../pb/MVLPageResponse.smali:57-77` |
| 2 | 两代页面协议并存，同一频道页二选一：`MVLPageService/getMVLPage` ↔ `PageService/getPage` | 静态还原 | `classes9/.../ChannelUniversalFragment.smali:77705-77731` |
| 3 | 走 MVL 的频道是**写死的 18 个 channel_id 白名单** | 静态还原 | `classes9/ona/adapter/o2.smali:45-151`、`:255-316` |
| 4 | 频道页 `page_type` = **`channel`** | 静态还原 | `classes9/.../ChannelListRequestParamMapHelper.smali:36-46` |
| 5 | 频道页 `page_params.page_id` = **裸 channel_id**（`100113`），**不是** `channel_100113` | 静态还原（强） | `classes15/.../PageModel.smali:16624-16700` |
| 6 | `page_params` 键候选：`page_id`/`page_type`/`ztid`/`pgid`/`load_type`/`is_page_visible`/`data_key`/`insert_data_key`/`page_from`/`new_rank` | 静态还原 | §2.3 |
| 7 | `load_type`：`0`=首屏、`1`=下拉刷新、`2`=带缓存、`3`=上拉翻页 | 静态还原 | `PageModel.smali:21649-21677`、`15777-15805`、`20810-20838` |
| 8 | 首屏**不传** `page_context`；翻页时 = 上一响应的 `page_context` | 静态还原 | `PageModel.smali:15879-16174`、`19657-19675` |
| 9 | 路径与编码都通，缺的是 `page_params` **必填键** | **实测** | §6.1 |
| 10 | 卡片业务数据是 `Any{type_url,value}` ⇒ 通用渲染需**卡片类型注册表**，最大缺口 | 静态还原 | `classes24/.../pb/Any.smali:51-53`；`classes22/.../Card.smali:51` |

---

## 1. 页面框架模型

### 1.1 两代协议，先分清

| | A 代（旧） | B 代（新，MVL） |
|---|---|---|
| callee | `com.tencent.qqlive.protocol.pb.PageService` | `trpc.multi_vector_layout.mvl_controller.MVLPageService` |
| func | `/com.tencent.qqlive.protocol.pb.PageService/getPage` | `/trpc.multi_vector_layout.mvl_controller.MVLPageService/getMVLPage` |
| 请求 | `com.tencent.qqlive.protocol.pb.PageRequest` | `MVLPageRequest`（另有 `...pb.kmm.MVLPageRequest` 镜像） |
| 响应 | `PageResponse`，`modules` 是 **List** | `MVLPageResponse`，`modules` 是 **Map** |
| 证据 | `PageModel.smali:15892`；`PageResponse.smali:46-54` | `MVLPageResponse.smali:57-66` |

```smali
# ChannelUniversalFragment.smali:77705-77731 —— 二选一就在这里
invoke-virtual {p1}, Lcom/tencent/qqlive/ona/adapter/n2;->Z()Z     # :77705 n2.Z() = 本频道是否走 MVL
if-eqz p1, :cond_27
const-string/jumbo p1, "trpc.multi_vector_layout.mvl_controller.MVLPageService+/trpc.../getMVLPage"  # :77717
goto :goto_2a
:cond_27
const-string/jumbo p1, "com.tencent.qqlive.protocol.pb.PageService+/.../getPage"                      # :77726
```

`n2.Z()`（`classes9/ona/adapter/n2.smali:1800-1827`）读缓存布尔；判定源头是 `n2.V(channelId)`
（同文件 `:1542-1661`）：AB 开关 `p0.i0()`、白名单 `o2.a(channelId)`、无障碍频道、本地 debug
开关 `debug_mvl_page_channel_ids`（`:1641`）。

> MVL 版**没有** `style_version`。`n2.M/N`（`n2.smali:937-1102`）两代消息互转时只搬
> `page_params/page_context/has_cache/extra_data/request_context` 五个字段（`:1070-1102`），
> `style_version` 被丢弃 —— 与 `MVLPageRequest` 字段表完全吻合。

### 1.2 消息定义（字段号逐条复核）

```protobuf
// com.tencent.qqlive.protocol.pb.MVLPageRequest（classes26 的 kmm 镜像字段号一致）
// 证据：classes26/.../pb/kmm/MVLPageRequest$Companion$ADAPTER$1.smali:717-779
message MVLPageRequest {
  map<string,string> page_params = 1;  map<string,string> page_context = 2;
  int32 has_cache = 3;  ExtraData extra_data = 4;  map<string,string> request_context = 5;
}
// 证据：classes26/.../pb/kmm/MVLPageResponse$Companion$ADAPTER$1.smali:1324-1472
message MVLPageResponse {
  map<string, CardList> modules = 1;      // 键 = 模块 id
  bool has_next_page = 2;                 map<string,string> page_context = 3;
  bool has_pre_page = 4;                  map<string,string> pre_page_context = 5;
  string report_page_id = 6;              map<string,string> report_dict = 7;
  ExtraData extra_data = 8;               map<string,string> fl_trans_data = 9;
  map<string, Layout> modules_position = 10;  map<string,string> request_context = 11;
}
```

A 代两条消息（**别混用**，用错会静默解析成功但字段全乱）：

| 消息 | 字段 | 证据 |
|---|---|---|
| `PageRequest` | `1 page_params` `2 page_context` `3 has_cache(int32)` `4 style_version(string)` `5 extra_data` `6 request_context` | `classes25/.../pb/PageRequest$ProtoAdapter_PageRequest.smali:530-628`（6 个 tag） |
| `PageResponse` | `1 has_next_page(bool)` `2 page_context` `3 modules(List<Module>)` `4 style_collection_check_result` `5 report_page_id` `6 report_dict` `7 extra_data` `8 request_context` `9 has_pre_page(bool)` `10 pre_page_context` `11 special_modules` | `classes25/.../pb/PageResponse.smali:46-54`；`PageResponse$a.smali`（proto_dump 复核 11 字段） |

### 1.3 `modules[]` 的层级

```
MVLPageResponse.modules : map<moduleId, CardList>
  CardList.cards[] : trpc.vector_layout.page_view.Card      # classes24/.../pb/CardList.smali:36-44
    Card.id / type(string) / data_type(DataType) / params / children_list(map<string,CardList>)
    Card.data : Any / operations / flip_infos / info_map / mix_data / static_conf
A 代另有 Module 层（B 代的 map 键就是 Module.id）：
  Module.id / sections[] / report_dict / extra_any_data / merge_id / unique_id / mix_card
    Section.section_id / block_list / section_type / section_layout_type / css_struct / special_blocks
      BlockList.blocks[] / optional_blocks[]
        Block.block_id / block_type / block_style_type / css_struct / data(Any) / operation_map / report_dict
```

证据：`classes25/.../pb/Module.smali:36-65`（`sections:List<Section>` 见 `Module$a.smali:287-303`）、
`classes11/.../pb/Section.smali:42-80`、`classes24/.../pb/Block.smali:40-89`、
`classes24/.../pb/Any.smali:51-53`、`classes22/.../page_view/Card.smali:40-118`。

`Card.data` 与 `Block.data` 都是 `Any`（`type_url` + `value`，形如 `type.googleapis.com/<proto 全名>`，
`PageModel.smali:16965` 就是拼该前缀的地方）⇒ **不实现卡片注册表就拿不到 vid/标题/封面**。
`DataType` 枚举（`classes22/.../page_view/DataType.smali:30-90`，24 值）给出卡片语义：
`DATA_TYPE_POSTER`、`DATA_TYPE_CAROUSEL`、`DATA_TYPE_GRID_CONTAINER`、`DATA_TYPE_STAGGERED_CONTAINER`、
`DATA_TYPE_HOME_CHANNEL`、`DATA_TYPE_TITLE`、`DATA_TYPE_SV_KING_KONG_RECOMMEND` 等。

### 1.4 卡片 → 视频条目字段

| 想要 | 字段 | 落点 | 状态 |
|---|---|---|---|
| 标题 | `Poster.title` / `sub_title` / `third_title` | `classes11/.../pb/Poster.smali:56`/`:52`/`:54` | 静态还原 |
| 封面 | `Poster.image_url` / `image_url_16_9` / `image_url_3_4` | `Poster.smali:42`/`:44`/`:46` | 静态还原 |
| vid / cid | `Operation.params`（字段 1 = `params`，`classes22/.../page_view/Operation$ProtoAdapter_Operation.smali`） | `classes22/.../page_view/Operation` | **键名未确认** |
| 点击行为 | `Operation.type` + `un_operation`（字段 4/5） | 同上 | 静态还原 |
| 埋点 | `Card.report_infos` / `Module.report_dict` / `Block.report_dict` | §1.3 | 静态还原 |

> **我读到的**：图片/标题在 `Poster`，跳转在 `Operation.params`。
> **我推断的**：`vid`/`cid` 就在 `Operation.params`（历史深链一律 `?cid=..&vid=..`，
> 见 `classes11/.../vrouter/preload/c.smali:324`），但**没找到**读取该键的调用点，故标「键名未确认」。

---

## 2. `page_id` / `page_type` / `page_context`

### 2.1 `page_type`

| 取值 | 场景 | 证据 |
|---|---|---|
| `channel` | 频道页（首页也是一频道） | `classes9/.../ChannelListRequestParamMapHelper.smali:36-46` |
| `operation` | 运营页深链 | `classes11/.../vrouter/preload/c.smali:324`（`page_id=reserve_second_page&page_type=operation`） |
| `detail_operation` | 二级运营页 | `classes2/e02/a.smali:175`（`pageId=immersive_album_second_page&pageType=detail_operation`） |
| `firstpage` | 首页（**静态未见字面量，仅实测猜测**） | 实测：`page_id=default`+`page_type=firstpage` → `118999031` |
| `1` | **不是请求参数**：频道页错误上报 map 里的 `page_type` | `classes9/.../ChannelUniversalFragment.smali:28619-28635` |

> `page_type=1` 只出现在 `Ie(int)` 的上报 map（同函数还有 `ztid`/`pgid`/`error_code`/`scene_id`），
> **不要**当请求参数用。

### 2.2 `page_id`

| 形态 | 例子 | 证据 |
|---|---|---|
| **频道页 = channel_id 纯数字** | `100113` | `PageModel.smali:16624-16700`（把 `page_params["page_id"]` 当日志里的 `channelId` 打） |
| 页面动画/埋点键 `channel_<cid>` | `channel_100101` | `classes9/.../ChannelUniversalFragment.smali:76882-76923`；`classes9/.../tmmpageanimation/f3.smali:368` |
| 二级页 | `reserve_second_page`、`channel_list_second_page`、`immersive_album_second_page`、`short_video_continue_watch_second_page`、`topic_float_second_page` | §2.1 及 `classes10/.../ona/utils/z0.smali:406` |
| 兜底 | `default` | 实测 |

> **最容易搞错的一点**：`channel_100113` 是**页面动画 / 埋点 key**，`page_params.page_id` 传**裸 channel_id**。
> 实测用 `channel_100113` 得 `118999020`，与「参数非法」一致 ⇒ 建议改 `page_id=100113` 重试。

走 MVL 的 18 个 channel_id（`classes9/ona/adapter/o2.smali:45-151`）：
`100101, 100113, 100109, 100119, 100150, 100173, 100105, 110749, 120180, 110861,`
`120178, 110303, 110507, 100176, 100103, 110617, 100301, 100302`

其中 `100101` 在 `ChannelUniversalFragment.smali:26383` 被拿来判定 **home**
（`:26404` 日志写死 `"needHideRootLayout : not home"`）⇒ **100101 = 首页 tab**；
而 `docs/13_真实节目列表与免费节目验证.md:370` 把 100101 记作「新闻」，**此处以 smali 为准**。

### 2.3 `page_params` 键（静态可证）

| 键 | 值来源 | 证据 |
|---|---|---|
| `page_id` | §2.2 | `PageModel.smali:16637`（读）、`:12333`（`setPageId`）、`:7833`（`getPageRequestInsertDataKey`） |
| `page_type` | `channel` 等 | `ChannelListRequestParamMapHelper.smali:36` |
| `ztid` | 频道页 = channel_id | `MVLChannelPageNetUnit.smali:5341`；`ChannelUniversalFragment.smali:28573-28582` |
| `pgid` | 频道子页（如 `rankMain`） | `ChannelUniversalFragment.smali:28587-28596` |
| `load_type` | `0/1/2/3` | §2.4 |
| `is_page_visible` | `1`/`0` | `PageModel.smali:15948-15953` |
| `data_key` / `insert_data_key` / `page_from` | extraDataKey / 插入位 / 来源页 | `PageModel.smali:8140-8145`、`:8151-8160`、`:8165-8174` |
| `new_rank` | KMM 频道新榜（`"1"`） | `MVLChannelPageNetUnit.smali:2144-2178` |

KMM 侧同一套键的另一个出口（拼缓存键 `page_id-page_type-ztid`）：

```smali
# MVLChannelPageNetUnit.smali:5283-5363  H0(Map<String,String>) → 缓存键
const-string/jumbo v1, "page_id"      # :5283   取 page_params["page_id"]
... append('-') ...
const-string/jumbo v2, "page_type"    # :5314   取 page_params["page_type"]
... append('-') ...
const-string/jumbo v1, "ztid"         # :5341   取 page_params["ztid"]
```

### 2.4 `page_context` 与 `load_type`

游标是服务端下发的**不透明 map**，客户端不解释、只回传（`PageModel.smali:19657-19675`，
`:19672` 直接 `iget-object PageResponse->page_context`）。

```smali
# PageModel.smali:21649-21677  sendGetNextPageRequest()：上拉加载更多
iget-object v0, p0, ...PageModel;->n:Ljava/util/Map;                    # n = page_params
const-string/jumbo v1, "load_type"     # :21657
const-string/jumbo v2, "3"             # :21662  ← 翻页固定 "3"
invoke-interface {v0, v1, v2}, Ljava/util/Map;->put(...)
iget-object v0, p0, ...PbPreGetNextPageModel;->k:Ljava/util/Map;         # :21672 上次响应 page_context
invoke-virtual {p0, v0}, ...PageModel;->sendRequest(Ljava/util/Map;)I    # :21676
```

| `load_type` | 触发 | 证据 |
|---|---|---|
| `0` | `loadData(true)` 首屏；`refresh(false)` | `PageModel.smali:20816-20819`、`:15785-15794` |
| `1` | `refresh(true)` 用户下拉 | `PageModel.smali:15785` |
| `2` | `loadData(false)` | `PageModel.smali:20823` |
| `3` | 上拉翻页 | `PageModel.smali:21662` |

首屏**不带** `page_context`：`loadData()` → `sendRequest()` → `sendRequest(null)`（`:21940`），
而 `sendRequest(Map)` 里 `if-eqz p1 :cond_63` 才 `iput page_context`（`:16086-16090`）
⇒ 传 `null` 时整条字段不出现。回退用 `pre_page_context`（`:13173`）。

---

## 3. 逐个接口

### 3.1 `MVLPageService/getMVLPage` —— 首页 / 频道页主力

| 项 | 值 |
|---|---|
| host / path | `https://pbaccess.video.qq.com` + `/trpc.multi_vector_layout.mvl_controller.MVLPageService/getMVLPage` |
| 方法 / 编码 | `POST`；**明文 protobuf** `Content-Type: application/pb`（实测 JSON 也能被正确解码） |
| 请求 / 响应 | `MVLPageRequest` / `MVLPageResponse`（§1.2） |
| 鉴权 | **匿名可用**（实测 200）；登录态只影响内容 |
| 状态 | 路径与编码**实测通**；必填 `page_params` **未确认** |

调用点：`classes2/.../units/page/MVLChannelPageNetUnit.smali:2831-2836`（KMM 频道单元）、
`classes9/.../ChannelUniversalFragment.smali:77717`、`classes2/j52/j.smali:1561-1566`、
`classes32/na1/j.smali:701-706`、`classes4/ho2/j.smali:411`/`:435`。

请求体示例（手写，可直接 curl）：

```text
# page_params{page_id:"100113", page_type:"channel"} 的 MVLPageRequest，共 40 字节
0a 10                                   # tag1(page_params) len=16
   0a 06 70 61 67 65 5f 69 64            #   key "page_id"
   12 06 31 30 30 31 31 33               #   val "100113"
0a 14                                   # tag1(page_params) len=20
   0a 09 70 61 67 65 5f 74 79 70 65      #   key "page_type"
   12 07 63 68 61 6e 6e 65 6c            #   val "channel"
```

（map 是 repeated entry，没有外层长度前缀；键序无关。）

### 3.2 ~ 3.9 其余接口

| # | 接口 | 关键信息 | 状态 |
|---|---|---|---|
| 3.2 | `MVLPageService/getMVLCard` | 卡片翻面；`MVLCardsFlipRequest{1 flip_info,2 page_params,3 page_context}` / `MVLCardsFlipResponse{1..4 cards,5 pre_page_context}`；`classes15/.../FlipInfoModel.smali:578-583`、`classes25/.../pb/MVLCardsFlipRequest$ProtoAdapter_MVLCardsFlipRequest.smali` | 静态还原 |
| 3.3 | `MVLSecondPageService/getMVLPage` | 二级页，载荷同 3.1；`classes2/.../pagemodel/SecondPageMVLPageModel.smali:91-96`、`.../MVLSecondPageNetUnit.smali:825`、`classes10/.../PadHistoryMVLPageModel.smali:3306-3311`、`classes9/.../PBAlbumSecondaryFragment$c.smali:377-382` | 静态还原 |
| 3.4 | `MVLPersonalService/getMVLPage` | 个人中心；`classes32/pc1/g.smali:1124` | 静态还原 |
| 3.5 | `MVLNavigationService/getNaviPage` | 生成类 `trpc.channel.app_nav_go.AppNavCommon*`：请求 `1 oper_type(int32)` `2 oper_timestamp(int32)` `3 value(string)`；响应 `1 oper_timestamp` `2 msg(string)`（`AppNavCommonResponse.smali:103-106`）。**`msg` 语义未确认**，可能装 JSON | 字段号还原 |
| 3.6 | `AppNav/GetChannelList` | **未确认**：`smali_all` 内零命中（`app_nav` 只命中 `app_nav_go` 生成类） | 缺口 |
| 3.7 | `HighFidelity/GetPage` | `trpc.channel.high_fidelity.HighFidelity` + `/…/GetPage`；`classes4/sr2/u.smali:123`/`:128` | 静态还原（载荷未展开） |
| 3.8 | 玲珑/主题动态页（H5） | `https://pbaccess.video.qq.com/trpc.linglong.theme_builder.HTTPService/page`；测试域 `tpbaccess…TestHTTPService/page`；`classes11/gh6/b.smali:403`/`:416` | 静态还原 |
| 3.9 | 卡片包 `VlCardModule/GetFullCardPackage`、`GetUpdatedCardPackageByCardName`、`GetUpdatedCardPackageByResourceVersion` | **未确认**：`smali_all` 内零命中。离线渲染 MVL 的卡片注册表大概率来自这里，必须补 | 缺口 |

---

## 4. 完整请求构造伪代码

```python
import urllib.request
PBACC = "https://pbaccess.video.qq.com"
PATH = "/trpc.multi_vector_layout.mvl_controller.MVLPageService/getMVLPage"

def varint(n):
    out = b""
    while True:
        b = n & 0x7F; n >>= 7
        out += bytes([b | (0x80 if n else 0)])
        if not n: return out

def pb_map(f, k, v):                                    # map<string,string> 的一条 entry
    e = varint((1 << 3) | 2) + varint(len(k)) + k.encode() + varint((2 << 3) | 2) + varint(len(v)) + v.encode()
    return varint((f << 3) | 2) + varint(len(e)) + e

def build_req(page_params, page_context=None, has_cache=0):
    """MVLPageRequest: 1 page_params / 2 page_context / 3 has_cache / 5 request_context"""
    out = b"".join(pb_map(1, k, v) for k, v in page_params.items())
    if page_context:                                    # 首屏不传（§2.4）
        out += b"".join(pb_map(2, k, v) for k, v in page_context.items())
    if has_cache:                                       # 0 时省略，与 App 一致（PageModel.smali:16120）
        out += varint((3 << 3) | 0) + varint(has_cache)
    return out

def read_len(b, i):
    n = shift = 0
    while True:
        c = b[i]; i += 1; n |= (c & 0x7F) << shift; shift += 7
        if not c & 0x80: return n, i

def fields(b):                                          # 极简 wire 扫描器
    i = 0
    while i < len(b):
        key, i = read_len(b, i); f, wt = key >> 3, key & 7
        if wt == 0:   v, i = read_len(b, i)
        elif wt == 2: ln, i = read_len(b, i); v = b[i:i+ln]; i += ln
        elif wt == 5: v = b[i:i+4]; i += 4
        elif wt == 1: v = b[i:i+8]; i += 8
        else: raise ValueError(f"wire {wt}")
        yield f, wt, v

def post(body):
    req = urllib.request.Request(PBACC + PATH, data=body, method="POST", headers={
        "Origin": "https://v.qq.com",                   # 缺 Origin/Referer → 20607（docs/15:205）
        "Referer": "https://v.qq.com/",
        "Content-Type": "application/pb",
        "User-Agent": "Mozilla/5.0 (Linux; Android 13) qqlive/9.04.90"})
    with urllib.request.urlopen(req, timeout=10) as r:
        ret = r.headers.get("trpc-func-ret")            # ← 业务错误码在这里，不在 body
        raw, info = r.read(), r.headers.get("trpc-trans-info")
        if ret and ret != "0":
            raise RuntimeError(f"trpc-func-ret={ret} body={raw[:200]!r} info={info}")
        return raw

def parse_resp(b):
    mods, ctx, nxt = {}, {}, False
    for f, wt, v in fields(b):
        if f == 1 and wt == 2:                          # modules entry = map<string,CardList>
            k = val = None
            for f2, _, v2 in fields(v):
                if f2 == 1: k = v2.decode()
                elif f2 == 2: val = v2                  # CardList 原始字节
            mods[k] = val
        elif f == 2 and wt == 0: nxt = bool(v)           # has_next_page
        elif f == 3 and wt == 2:                         # page_context
            k = val = None
            for f2, _, v2 in fields(v):
                if f2 == 1: k = v2.decode()
                elif f2 == 2: val = v2.decode()
            if k: ctx[k] = val
    return mods, ctx, nxt

def parse_card(cb):
    """Card: 1 id / 2 type / 13 data_type / 15 data(Any{1 type_url,2 value})"""
    o = {}
    for f, wt, v in fields(cb):
        if f == 1: o["id"] = v.decode()
        elif f == 2: o["type"] = v.decode()
        elif f == 13 and wt == 0: o["data_type"] = v
        elif f == 15 and wt == 2: o["any"] = v
    return o

# ── 主流程 ───────────────────────────────────────────────────────────────
CH = "100113"                                        # 电影；首页 tab = 100101
params = {"page_id": CH,                             # ← 裸 channel_id，不是 channel_100113
          "page_type": "channel",
          "ztid": CH,                               # 频道页 = channel_id（MVLChannelPageNetUnit:5341）
          "load_type": "0",                         # 首屏
          "is_page_visible": "1"}
mods, ctx, nxt = parse_resp(post(build_req(params)))  # 首屏不传 page_context
for mid, cl in mods.items():
    for card in [parse_card(v) for f, wt, v in fields(cl) if f == 1]:
        # card["any"] = Any{type_url, value}；按 type_url 解出业务卡后，
        # 再按 §1.4 取 Poster.title / Poster.image_url / Operation.params[vid|cid]
        print(mid, card)

while nxt:                                           # ── 翻页 ──
    params["load_type"] = "3"                        # PageModel.smali:21662
    mods, ctx, nxt = parse_resp(post(build_req(params, page_context=ctx)))
```

**翻页要点**

1. `page_context` **整份原样回传**：不挑键、不排序、不改值。
2. `load_type`：首屏 `0` → 翻页 `3`；下拉刷新 `1` 且清掉 `page_context`。
3. 有无下一页看 `has_next_page`（B 代字段 2；A 代同名语义在字段 1）。
4. 往回滚用 `has_pre_page`（字段 4）+ `pre_page_context`（字段 5）。

---

## 5. 公共请求头 / 公共参数

| 项 | 落点 | 状态 |
|---|---|---|
| `Origin: https://v.qq.com` | HTTP 头，**必须** | 实测：缺则 `{"ret":20607,"msg":"unknow error."}`（`docs/15_TRPC二进制封包还原.md:205`） |
| `Referer: https://v.qq.com/` | HTTP 头，**必须** | 同上 |
| `Content-Type: application/pb` | HTTP 头 | 实测：`application/octet-stream` 被 codec 拒（同上 `:206`） |
| `trpc-func-ret` / `trpc-ret` / `trpc-trans-info` | **响应头**，成败看这里 | 实测：`trpc-trans-info` 回显 `service_name=trpc.access.video_access_http.http_transparent` |
| `trpc-trans-info`（请求侧） | TRPC 帧内的 `map<string,bytes>`，**不是** `k=v;` 串 | `docs/15_TRPC二进制封包还原.md:102-126` |
| `platform` / `video_platform` | 请求侧 trans-info；pbaccess 透明网关**会丢弃**客户端 trans-info | `docs/15_TRPC二进制封包还原.md:186-194` |
| `app_ver` / `video_appid` / `vdevice_qimei36` / `captcha_*` | 同上，trans-info 键 | `docs/15_TRPC二进制封包还原.md:122` |
| `trpc-canary` | 请求侧 trans-info（灰度/降级） | `classes32/.../PBServiceConfig.smali:2046` |
| `sdtfrom`/`appid`/`vid`/`guid`/`qimei` 进 body？ | **未确认** —— `MVLPageRequest` 无这些字段，只可能走 trans-info 或 query | — |

结论：**MVL 链路不要指望用 body 传平台/设备参数**。匿名能拿 200 说明服务端不以此拒绝；
要做到「像真机」需先解决 `docs/15` §4 的「platform 从哪来」（trans-info 被网关吞掉）。

---

## 6. 状态与缺口

### 6.1 实测错误码对照（lead 提供）

| 请求 | 编码 | `trpc-func-ret` | 判读 |
|---|---|---|---|
| `page_type=channel` + `page_id=channel_100113` | pb | `118999020` | 参数非法（`channel_` 前缀错，见 §2.2） |
| `page_id=default` + `page_type=firstpage` | pb | `118999031` | 页面/参数组合不合法 |
| `PageServer/GetPageData` | pb | `-1100001` | 接口或参数不匹配 |
| `PageService/getPage` | JSON | `1040005` | 该代接口不认这套 |

> 以上 HTTP 全是 200、body 全是 `{"ret":0,"msg":""}` ⇒ **body 不可信，必须读 `trpc-func-ret`**。

### 6.2 缺口清单（含「没找到调用点」的）

| # | 缺口 | 说明 |
|---|---|---|
| 1 | `page_params` **必填键集合** | 静态只能列「可能出现的键」（§2.3），无法证明服务端要哪几个；`118999020/118999031` 即缺键信号 |
| 2 | `AppNav/GetChannelList` 调用点 | `smali_all` 内零命中 |
| 3 | 卡片包 3 个 `VlCardModule/*` 接口 | `smali_all` 内零命中 |
| 4 | 卡片业务 proto 注册表（`Any.type_url` → proto） | `Card.data`/`Block.data` 都是 `Any`，未见按 type_url 分发的总表 |
| 5 | 视频条目 `vid`/`cid` 的具体键名 | 推断在 `Operation.params`，未定位读取点 |
| 6 | `AppNavCommonResponse.msg` 语义 | 可能装 JSON，未见解析点 |
| 7 | `platform`/`qimei` 与 MVL 的关系 | 静态无字段、实测 200 ⇒ 非必需，但「真机度」未知 |
| 8 | 首页 tab 与频道页 `page_id` 是否不同 | 100101 被当 home，但 `page_params.page_id` 是否就填 `100101` 未验证 |

---

## 7. 最小可用客户端路径

### 7.1 首选：按静态结论再打一发 MVL

```json
{"page_params": {"page_id": "100113", "page_type": "channel",
                 "ztid": "100113", "load_type": "0", "is_page_visible": "1"}}
```

（`application/json` 也能被正确解码 ⇒ 先用 JSON 迭代参数，定稿后再上 pb。）
依次尝试：`page_id` 换 `100101`（首页）、`page_type` 换 `firstpage`、补 `data_key` /
`insert_data_key` / `page_from`、补 `new_rank=1`。

### 7.2 降级方案（MVL 短期打不通时）

| 能力 | 接口 | 差异 |
|---|---|---|
| 频道「节目流」 | `POST pbaccess/trpc.videosearch.mobile_search.HttpMobileRecall/MbSearchHttp`，body `{"query":"电影","page_num":0,"page_size":15}`，`application/json` | 真实、可播、带 11 位 `vid`，但**不是**频道页瀑布流原样分页，推荐/榜单/运营卡全丢 |
| 单剧集封面/简介/全部分集 vid | `GET https://node.video.qq.com/x/api/float_vinfo2?cid=<cid>` | 可补 `title/pic/video_ids/clips_ids/year` |
| 能不能播 | `GET https://vv.video.qq.com/getinfo?vids=<vid>&platform=101001&sdtfrom=v1010&defnpayver=1&otype=json&defn=shd&guid=<32hex>&tm=<ts>&charge=0&host=v.qq.com` | `preview >= td` ⇒ 整片免费 |

**降级 vs 原生页面的差异（要写进产品预期）**

1. 顺序：原生是编辑排好的「模块 + 卡片顺序」，降级是关键词召回的结果序。
2. 结构：原生的 TOP/榜单/专题/轮播等非视频模块，降级全无。
3. 分页：原生用 `page_context` 游标，降级用 `page_num` 偏移，条数对不齐。
4. 频道映射：降级用关键词近似（`docs/13_真实节目列表与免费节目验证.md:370` 已承认）。
5. 埋点：原生 `report_dict` / `Card.report_infos` 全丢。

> 契约建议沿用 `docs/13`：`{"vid","cid","title","vip","cover","desc"}`，并加 `"source": "mvl"|"search"`，
> 避免上层误以为拿到了原生页面。

---

## 8. 证据索引（本文实际读到的行）

| 主题 | 路径:行 |
|---|---|
| PageModel 全套（组装/键/load_type/context/page_id） | `temp/reverse/smali/smali_all/classes15/.../universal/model/PageModel.smali:15892-16166`、`:16086-16090`、`:21940`、`:8140`、`:8151`、`:8165`、`:15785`、`:15800`、`:21657-21677`、`:20816-20826`、`:19657-19675`、`:13173`、`:16624-16700`、`:16965`、`:21837-21872`、`:22003-22011` |
| 频道页参数与开关 | `classes9/.../ChannelListRequestParamMapHelper.smali:36-46`、`classes9/.../ChannelUniversalFragment.smali:77681-77731`、`:76882-76923`、`:26383`、`:26404`、`:28573-28635` |
| n2 / o2 | `classes9/com/tencent/qqlive/ona/adapter/n2.smali:1-2`、`:20-32`、`:937-1102`；`o2.smali:45-151`、`:255-316` |
| KMM 频道 MVL | `classes2/.../units/page/MVLChannelPageNetUnit.smali:2091-2184`、`:2743-2963`、`:5260-5371`；`.../pagemodel/ChannelMVLPageModel.smali:13-14`、`:775-781` |
| 消息定义 | `classes26/.../pb/kmm/MVLPageRequest$Companion$ADAPTER$1.smali:717-779`、`MVLPageResponse$Companion$ADAPTER$1.smali:1324-1472`；`classes25/.../pb/MVLPageResponse.smali:57-77`；`classes24/.../pb/CardList.smali:36-44` |
| 卡片结构 | `classes22/.../page_view/Card.smali:40-118`、`classes24/.../pb/Any.smali:51-53`、`classes25/.../pb/Module.smali:36-65`、`classes11/.../pb/Section.smali:42-80`、`classes24/.../pb/Block.smali:40-89`、`classes11/.../pb/Poster.smali:40-56` |
| 其它接口 / canary | `classes11/gh6/b.smali:403,416`、`classes4/sr2/u.smali:123,128`、`classes32/pc1/g.smali:1124`、`classes15/.../FlipInfoModel.smali:578-583`、`classes32/.../PBServiceConfig.smali:2046`、`:4530-4619` |
