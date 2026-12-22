## 6. 端到端：从零重写一个简单客户端

> 本章是「照着文档能写出东西」的落地部分。参考实现已随仓库提供：
> **`tools/miniclient.py`**（纯标准库，四个子命令，已实测跑通）。

### 6.1 先划清「三档能力」

不是所有接口都要接。按"能不能跑通"分三档，从下往上加：

| 档位 | 能力 | 依赖接口 | 实测状态 |
|---|---|---|---|
| **A 档：能看** | 搜索 → 详情（选集） → 取直链播放 | `MbSearchHttp` + `float_vinfo2` + `getinfo` | ✅ 全链路实测 |
| **B 档：像 App** | 频道/首页瀑布流、分类、卡片布局 | `MVLPageService/getMVLPage` + 卡片注册表 | ⚠ 路由通、业务参数未确认（§2.6/§2.7） |
| **C 档：带账号** | 播放历史、收藏追剧、会员清晰度、预鉴权 | `video_history` / `user_asset_list` / `definition_qualification` / `VideoPreAuth` | ⚠ 需登录态，schema 部分还原 |

**建议路径**：先把 A 档写完整（一个能搜、能选、能播的 App 骨架），
再按 §6.5 的接入点把 B 档的 MVL 换上去，最后按 §6.7 接登录态。

### 6.2 统一数据模型（上层 UI 只认这个）

```jsonc
// 列表项（搜索结果 / 频道卡片 都归一化成它）
{
  "vid":   "q4100dpkd26",          // 单集 id（可直接播放）
  "cid":   "mzc002002kqssyu",      // 专辑 id（有选集时用它取详情）
  "title": "庆余年第二季",
  "cover": "https://vcover-vt-pic.puui.qpic.cn/.../260",
  "desc":  "故事讲述了一个身世神秘的青年范闲...",
  "kind":  "album",               // video | album | live
  "url":   ""                     // 网页播放页（可空）
}

// 专辑详情
{
  "cid": "mzc002002kqssyu",
  "title": "庆余年第二季", "cover": "...", "year": "2024", "desc": "...",
  "episodes": ["q4100dpkd26", "r41009c9bf8", "..."],   // 正片，下标+1 = 集数
  "clips": ["n410376ms2o", "..."],                      // 花絮/预告
  "tags": [["古装","剧情"]], "actors": ["张若昀","李沁"]
}

// 播放信息
{
  "vid": "q4100dpkd26", "defn": "shd",
  "playurl": "http://omex.tc.qq.com/.../xxx.mp4?vkey=...&br=106&fmt=shd&sdtfrom=v1010",
  "br": 106, "size": 299301651, "duration": "2730.22",
  "preview": 180,          // 试看秒数；null = 未给
  "free": false,           // preview >= duration 才是整片免费
  "formats": [{"defn":"hd","br":66,"resolution":"480P","sb":1}, ...]  // sb=1 = 本次实得
}
```

### 6.3 一次完整观看的时序（A 档）

```text
① 搜索              POST pbaccess/.../MbSearchHttp        {"query":"庆余年","page_num":0,"page_size":15}
                    → data.normalList.itemList[].doc.dataType
                      · 2/其它 → doc.id = cid，playSites[0].episodeInfoList[0].id = 首集 vid
                      · 1      → doc.id = vid，videoDoc.cid = cid
② 详情（可选）      GET  node.video.qq.com/x/api/float_vinfo2?cid=<cid>
                    → c.title / c.pic / c.video_ids[]（正片）/ c.clips_ids[]
③ 校时              GET  vv.video.qq.com/checktime?otype=json    → t（服务器秒）
④ 取流              GET  vv.video.qq.com/getinfo?vids=<vid>&platform=101001&sdtfrom=v1010
                         &defnpayver=1&otype=json&defn=shd&guid=<32hex>&tm=<t>&charge=0
                    → s=o / em=0 / vl.vi[0].{fn, fvkey, br, ul.ui[0].url}
⑤ 拼直链            url = ul.ui[0].url + fn + "?vkey=" + fvkey + "&br=" + br + "&fmt=" + defn + "&sdtfrom=v1010"
⑥ 播放              交给播放器（mp4 直链，支持 Range）；403 就回到 ③④ 重取
```

### 6.4 参考实现（`tools/miniclient.py`，实测可跑）

```powershell
python tools/miniclient.py search 庆余年            # 搜索
python tools/miniclient.py detail mzc002002kqssyu   # cid → 专辑 + 37 个正片 vid
python tools/miniclient.py play   q4100dpkd26       # vid → 直链 + 清晰度阶梯
python tools/miniclient.py home   --channel 100113  # 频道页（MVL，见 §2.7 的拦截结论）
```

实测输出（2026-11-29，匿名）：

```text
$ python tools/miniclient.py search 庆余年
{"total":400,"has_more":false,"items":[
  {"vid":"t4101rknej1","cid":"mzc002001wf6pjn","title":"庆余年第三季","kind":"album"},
  {"vid":"q4100dpkd26","cid":"mzc002002kqssyu","title":"庆余年第二季","kind":"album"},
  {"vid":"i0032qxbi2v","cid":"rjae621myqca41h","title":"庆余年","kind":"album"}, ...]}

$ python tools/miniclient.py detail mzc002002kqssyu
{"cid":"mzc002002kqssyu","title":"庆余年第二季","year":"2024",
 "episodes":["q4100dpkd26","r41009c9bf8","s4100tpjpqt", ...共 37 条],"clips":[...共 450 条]}

$ python tools/miniclient.py play q4100dpkd26
{"vid":"q4100dpkd26","defn":"shd","br":106,"size":299301651,"duration":"2730.22",
 "exem":2,
 "playurl":"http://omex.tc.qq.com/B_3k--xd.../gzc_1000102_0b53eaaaeaaaoyadaxus3ztmaigdaiwaabsa.f10217.mp4?vkey=FC38...&br=106&fmt=shd&sdtfrom=v1010",
 "formats":[{"defn":"hd","br":66,"resolution":"480P","sb":1},{"defn":"shd","br":106,"resolution":"720P","sb":0}]}
```

> 注意 `sb`：**只有 `sb=1` 的档位是本次真正拿到的**。上面这条 `defn=shd` 但 `shd.sb=0`、
> `hd.sb=1` ⇒ 实际给的是 480P（会员内容 + 匿名）。这与 `docs/23`、`docs/39` 的结论一致。

### 6.5 想更像原生：把 MVL 换上去（B 档接入点）

1. 用 §2.3 的 `MVLPageRequest`（5 字段）发 `page_id=<channel_id>&page_type=channel&ztid=<channel_id>&load_type=0`，
   **首屏不带 `page_context`**；
2. 解 `MVLPageResponse.modules`（`map<string, CardList>`）→ `CardList.cards[]`；
3. 每张 `Card.data` 是 `Any{type_url, value}`，按 `type_url`（`type.googleapis.com/<proto 全名>`）
   **注册表分发**到 `Poster` / `CardList` / 业务卡；标题/封面从 `Poster.title`/`Poster.image_url` 取；
4. `vid`/`cid` 在 `Operation.params` 里（键名未确认，见 §2.6 缺口 5）；
5. 翻页：把上一次响应的 `page_context` 原样回传 + `load_type=3`；
6. 下拉刷新：`load_type=1`，且不传 `page_context`。

> 缺口没补齐之前，**B 档用 A 档降级**：`AppNav/GetChannelList` 拿不到就用 §2.2 的 18 个
> 频道号硬编码；`MVL` 拿不到就用 `MbSearchHttp` + 频道关键词（`docs/13` 已有做法），
> 差异是「不是原生瀑布流分页，而是搜索结果列表」。

### 6.6 播放器侧要点（决定"能不能真的播"）

| 要点 | 规则 | 依据 |
|---|---|---|
| 直链格式 | `url + fn + "?vkey=" + fvkey + "&br=" + br + "&fmt=" + defn + "&sdtfrom=" + sdtfrom` | §5.3 / `docs/04` §5 |
| vkey 有效期 | 约 **6 小时**（`vi.ct=21600`）；实测 4.25h 可播、6.02h 403 | `docs/34` |
| 403 处理 | 重新 `getinfo` 拿新 `fvkey`，不要复用旧 URL | `docs/34` |
| 清晰度上限 | 由**账号资格**决定，不是参数；匿名封顶通常 720P；`fl.fi[].sb=1` 才是实得 | `docs/23`、§5.4 |
| 免费判定 | `preview >= td` → 整片免费；否则只给前 `preview` 秒 | §5.4 |
| 手机端参数集 | `platform=10303` + `sdtfrom=v5000` + `encryptVer=2.0` + GenCKey 产出的 `cKey`（**已纯 Python 实现**：`replica/server/ckey_pure.py`，见 `docs/40` §5.3.2） | §5.2、`docs/20` |
| 网页端参数集 | `platform=101001` + `sdtfrom=v1010` + `defnpayver=1`，**不需要 ckey** | §5.2 |
| 断点续播 | 播放进度上报走 `video_history/AddOrUpdate`（需登录） | §5.7 |

### 6.7 接上登录态后能多做什么

| 能力 | 接口 | 前提 |
|---|---|---|
| "继续观看"列表 | `video_history/GetList`、`AddOrUpdate` | 带 `access_token` |
| 收藏 / 追剧 | `user_asset_list/{GetAssetList,AddAsset,DelAsset}` | 同上 |
| 会员清晰度（1080P/4K） | `definition_qualification/GetVipDefinitionInfo` + 带 `cKey` 的 `getvinfo` | 会员账号 |
| 播前鉴权（付费内容放行） | `pre_auth/VideoPreAuth` | 会员账号 + 正确 `business_id` |
| 个性化首页 | `MVLPersonalService/getMVLPage`、`ForUService/RefreshForYouChasing` | 同上 |

登录协议本身见 `docs/02`；本仓库的 `replica` 已把「账号池 + API Key 网关」做出来了
（客户端只带 `X-API-Key`，令牌与 cKey 都在服务端），这是**不改客户端**就能上登录态的一条路
（`docs/08`、`docs/32`）。

### 6.8 边界（写代码前必须知道）

1. 本文与参考实现只做**协议演示**：不绕过会员/付费/地域限制，`preview` 与 `exem` 该怎么判就怎么判；
2. 直链带 `vkey`，**属于有时效的鉴权 URL**，不要做二次分发或长期缓存；
3. 搜索/详情/取流都是**匿名只读**；一旦要"账号级"能力，请用**自己的账号**登录；
4. 本仓库的 `replica` 默认 `TVK_PROVIDER=mock`（不访问真实上游），联调优先用它。

---

## 7. 实测环境与复现命令

### 7.1 环境

| 项 | 值 |
|---|---|
| 时间 | 2026-11-29（北京时间） |
| 出口 IP | `27.217.162.246`（联通，见 `checktime` 回显） |
| 客户端 | Windows 11 + Python 3.12.7，仅标准库 |
| 请求头 | `Origin: https://v.qq.com`、`Referer: https://v.qq.com/`、桌面 UA（`getinfo`/`checktime` 不需要） |
| 账号 | **无**（全部匿名） |

### 7.2 一键复跑

```powershell
cd D:\NET\ai\media-service
$env:PYTHONIOENCODING="utf-8"

# 参考客户端（A 档全链路）
python tools\miniclient.py search 庆余年
python tools\miniclient.py detail mzc002002kqssyu
python tools\miniclient.py play   q4100dpkd26

# 接口级探针
python temp/reverse/scripts/tools\probe_video_api.py ping checktime search float_vinfo2 getinfo
python temp/reverse/scripts/tools\probe_video_api.py mvl_channel mvl_home navi cover   # §2.7 的拦截结论
python temp/reverse/scripts/tools\probe_listapi.py                                     # MVL / PageServer / PageService 变体对照
python temp/reverse/scripts/tools\probe_mvl8.py                                        # MVLPageRequest 字段与 query 注入对照
```

### 7.3 本次实测记录（可核对）

| 探针 | 结果 |
|---|---|
| `checktime` | 200，106 B，`{"s":"o","t":1795907286,"ip":"27.217.162.246",...}` |
| `MbSearchHttp` | 200，295,127 B，`errcode=0`，`totalNum=400` |
| `float_vinfo2?cid=mzc002002kqssyu` | 200，8,187 B，`c.video_ids` 37 条、`c.clips_ids` 450 条 |
| `getinfo?vids=q4100dpkd26&platform=101001…` | 200，4,832 B，`em=0 exem=2`，`fl.fi` 3 档 |
| `getMVLPage`（明文 PB / JSON） | 200，body `{"ret":0,"msg":""}`，**`trpc-func-ret=118999020`** |
| `getMVLPage`（16 字节 TRPC 帧） | 200，`{"ret":400,"msg":"server err"}` ⇒ 网关不认帧 |
| `CoverInfoQueryApp/AppQuery` | 200，`{"ret":10401,"msg":"unknow error."}` ⇒ pbaccess 无此路由 |

---

## 8. 状态汇总与缺口

### 8.1 按状态统计（本文件覆盖的接口）

| 状态 | 条数 | 代表 |
|---|---|---|
| **实测可用** | 4 | `MbSearchHttp`、`float_vinfo2`、`getinfo`（网页端参数）、`checktime` |
| **实测结构通、业务未通** | 1 | `MVLPageService/getMVLPage`（`118999020/118999031`） |
| **实测不可用** | 2 | `CoverInfoQueryApp/AppQuery`（10401）、`PageService/getPage`（1040005） |
| 静态还原（可照写） | ~20 | `getvinfo` 手机端参数集、弹幕 `barrage/app/*`、`UserAssetList`、`VideoPreAuth`、`VideoDetailService/getPage` |
| 未确认（缺 schema / 缺登录态） | ~15 | `getliveinfo`、`PlayerExtra`、`CacheListV2`、`VideoDetailExtraData`、`VlCardModule/*` |

### 8.2 仍需补齐的 6 件事（按价值排序）

| # | 缺口 | 影响 | 怎么补 |
|---|---|---|---|
| 1 | `MVLPageRequest.page_params` 必填键 + 服务端业务码 `118999020` 的含义 | 首页/频道页无法复刻 | 抓真机包（mitm + 证书固定绕过），或找到非透明网关直连并带 `trans-info.platform` |
| 2 | 卡片 `Any.type_url` → proto 注册表 | 拿到 MVL 也解析不出视频条目 | 用 `type.googleapis.com/` 字面量反查 `PageModel.smali:16965` 附近的分发逻辑 |
| 3 | `Operation.params` 里 `vid`/`cid` 的键名 | 同上 | 同上 |
| 4 | 详情页 `VideoDetailService/getPage` 未实测 | 只能走 `float_vinfo2` 的简化详情 | 用 §4.5 的字段表构造请求试一次（`vr_page_id="page_detail"`） |
| 5 | 历史/收藏的字段号 | "继续观看"做不了 | `proto_dump` 在 classes13 的 `watchhistory` 包（`GetListRequest` 已有字段表） |
| 6 | 直播 `getliveinfo` 参数 | 直播页做不了 | 从 `tvkplayer/tools/config/g.smali:644-720` 反推参数拼装点 |

### 8.3 与其它文档的对应关系

| 本文件章节 | 深入阅读 |
|---|---|
| §2 首页/MVL | `docs/13` §6（被排除的旧路径）、`docs/15`（TRPC 帧与透明网关） |
| §3 搜索 | `docs/13` §2.1（首次实测）、`docs/05`（解析链路） |
| §4 详情/选集 | `docs/13` §2.2（`float_vinfo2`）、`docs/05`（深链路由） |
| §5 播放 | `docs/04`、`docs/18`、`docs/20`、`docs/26`、`docs/34`、`docs/36`、`docs/37` |
| §5.2 cKey | `docs/11`、`docs/19`、`docs/22` |
| §6 重写客户端 | `docs/08`（账号池网关：客户端只带 API Key 的另一种架构） |
| 溯源（谁在哪个 smali 文件） | **`docs/40`** |

---
