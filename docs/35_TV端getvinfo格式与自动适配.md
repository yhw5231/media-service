# 35 · TV 端 getvinfo 格式与自动适配

> 结论：
> 1. **TV 端和手机端格式确实不同**：手机端 `otype=json` 解析 `data.vl.vi[]`；TV 端固定 `otype=xml`，解析 `<root><vl><vi><ul><ui><url>`。
> 2. **当前网关已支持自动适配**：按 `X-Client-Type` / `client_type` / UA 识别客户端；TV 默认返回 TV 风格 JSON，带 `otype=xml`（或 `format=xml` / `Accept: application/xml`）返回 TV APK 原生 XML。
> 3. TV UA（`qqlive4Android`、`AndroidTV`、`leanback`、`tvbox`）已加入识别规则，不依赖显式头也能识别。

---

## 1. TV APK 的播放格式

样本：
* `F:\浏览器下载\APK\tv_video_20.5.0.1015_android_15000.apk`
* `F:\浏览器下载\APK\腾讯视频-TV-.apk`

两个 APK 的 dex 都包含 `getvinfo` / `getvkey` / `fvkey` / `sdtfrom` / `qqlive4Android`；
新 APK 的 `classes3.dex` 也包含 `TVKCGIVideoInfoBuilder`，TV 播放器同源。
已反编译的 TV 协议目录为 `smalitv1..6`，播放器在 `smalitv3`。

### 1.1 请求：固定 `otype=xml`

`temp/reverse/smali/smalitv3/com/tencent/qqlive/tvkplayer/vinfo/vod/b.smali`：

```text
const-string p1, "otype"
const-string v6, "xml"
invoke-interface {v0, p1, v6}, Ljava/util/Map;->put(...)
```

同一请求还带：

```text
vid, defn, platform, sdtfrom, charge, appVer, device,
encryptVer (4.1/4.2/5.1), cKey, drm, newnettype, guid...
```

### 1.2 响应：按 XML 节点解析

TV 播放器不是 `JSONObject`，而是 `DocumentBuilder` + `TVKCGIVideoInfoBuilder`：

```text
temp/reverse/smali/smalitv3/.../vinfo/vod/a.smali       DocumentBuilder.parse(InputSource)
temp/reverse/smali/smalitv3/.../vinfo/vod/TVKCGIVideoInfoBuilder.smali
```

解析的关键节点（均来自真实 `getinfo?otype=xml` 响应）：

```xml
<root>
  <s>o</s><em>0</em><exem>0</exem><preview>2485</preview>
  <fl>
    <fi>
      <id>2</id><name>hd</name><formatdefn>hd</formatdefn>
      <cname>标清;(480P)</cname><br>47</br><lmt>0</lmt><sb>1</sb>
      <drm>0</drm><vh>486</vh><width>706</width><height>486</height>
    </fi>
  </fl>
  <vl>
    <vi>
      <fn>gzc_...f622.mp4</fn>
      <fvkey>77B5F7...</fvkey>
      <br>47</br><ct>21600</ct>
      <vh>486</vh><vw>706</vw><td>2485.87</td>
      <ul><ui><url>http://omex.tc.qq.com/.../svp_50069/</url></ui></ul>
    </vi>
  </vl>
</root>
```

TV 播放器最终用：

```text
ul.ui.url + fn + "?vkey=" + fvkey
```

拼播放地址；`wd/i.smali:852` 可见 `"?&vkey="`。

### 1.3 手机端对比

手机端（`docs/04`、`docs/20`）用 `otype=json`：

```json
{
  "s": "o",
  "vl": {"vi": [{"fn": "...", "fvkey": "...", "url": "...", "br": 47}]}
}
```

所以 **TV 端不是“手机 JSON 换个字段名”**，而是 XML 树；只把 JSON 的 `vl.vi` 塞给 TV 解析器是无效的。

---

## 2. 当前网关的自动适配

`replica/server/pipeline.py::detect_client`：

```text
显式 X-Client-Type / body.client_type 优先
否则按 UA：
  androidtv / leanback / tvbox / qqlive4android / qqlivetv / ott → tv
  iphone/ipad/ios → ios
  mozilla 且非 mobile → web
  其余 → android
```

`replica/server/routers/gateway.py`：

```text
POST /api/v1/gateway/vinfo
  X-Client-Type: tv          → TV 风格 JSON（兼容自研 TV JSON 客户端）
  X-Client-Type: tv + ?otype=xml
  X-Client-Type: tv + ?format=xml
  X-Client-Type: tv + Accept: application/xml
                             → TV APK 原生 XML（application/xml）
  X-Client-Type: android     → data.vl.vi[] JSON（手机端）
  X-Client-Type: web         → data.url + alternatives（web）
  X-Client-Type: raw         → 内部归一化结构
```

### 2.1 TV XML 示例

```powershell
curl -X POST "http://127.0.0.1:18710/api/v1/gateway/vinfo?otype=xml" ^
  -H "X-Client-Type: tv" ^
  -H "X-API-Key: tvk_..." ^
  -H "Content-Type: application/json" ^
  -d "{\"vid\":\"i0032qxbi2v\",\"defn\":\"shd\"}"
```

返回：

```http
Content-Type: application/xml; charset=utf-8
X-Format: xml
```

```xml
<?xml version="1.0" encoding="utf-8" standalone="no" ?>
<root>
  <s>o</s><em>0</em><exem>0</exem><preview>0</preview>
  <tm>1795862674</tm><vid>i0032qxbi2v</vid><td>0</td>
  <fl><cnt>5</cnt><fi>...</fi></fl>
  <vl><cnt>1</cnt><vi>
    <ct>21600</ct><fvkey>...</fvkey>
    <fn>i0032qxbi2v.p4.pdl.m3u8</fn>
    <br>2000</br><vh>1080</vh><vw>1920</vw>
    <defn>shd</defn><cname>超清 1080P</cname>
    <ul><ui><url>https://cdn-shd-2.replica.local/</url></ui></ul>
  </vi></vl>
</root>
```

`ul.ui.url` 以 `/` 结尾，TV 端可直接拼接 `fn + "?vkey=" + fvkey`。

> 原有 `GET/POST /getvinfo?otype=xml` 也已补齐 `ul/ui/url`、`fl/fi`、`ct`，
> TV 解析器同样可以直接读取。

### 2.2 TV JSON（默认）

不加 `otype` / `format` / `Accept: xml` 时，`X-Client-Type: tv` 返回：

```json
{
  "code": 0,
  "data": {
    "vid": "...",
    "defn": "shd",
    "vkey": "...",
    "playurl": "https://cdn.../fn?vkey=...&br=2000&fmt=shd",
    "urls": [
      {"defn": "sd", "br": 500, "vh": 480, "fn": "...", "vkey": "...", "url": "..."}
    ],
    "exptime": 21600,
    "expire_in": 21600
  }
}
```

适合**自研 TV JSON 客户端**；原版 TV APK 的 XML 解析器请用 `otype=xml`。
如果希望 `X-Client-Type: tv` 默认就返回 XML，可把默认策略改成 XML；
当前保留 JSON 是为了兼容已有的自研 TV JSON 客户端，避免二次改造。

---

## 3. 与 TV APK 的边界

1. **原版 TV APK 直连的是 `vv.video.qq.com/getvinfo`**，不是本网关；只有把它的 base URL 改到本服务，或改客户端解析逻辑，才会走这里。
2. 原版 TV APK 还有 `getvkey` 刷新链路（`f.smali`、`f$a.smali`）；当前网关没有代理 `/getvkey`。  
   如果 TV 播放器在播放中调用 `getvkey`，需要把该请求也指到网关，或让客户端直接用返回的 6 小时 vkey。
3. TV 端的 ckey 分支是 `4.1/4.2/5.1`（`b->g`），网关服务端目前用手机端 `2.0` 腿生成 ckey；  
   这影响的是**网关请求上游**，不影响 TV 客户端解析 XML。若要求网关完全模拟 TV 端上游请求，需要另加 TV ckey 参数矩阵。
4. XML 只覆盖 `getvinfo` 的播放信息；TV 端的 `getvkey`、`getvmind`、直播 `getvinfo`（`live`）是不同响应，本模块不处理。
   批量接口 `/api/v1/gateway/batch` 目前仍返回 JSON（每条 item 的结构按 `client_type` 渲染）。

---

## 4. 验收

`replica/test_new_features.py` 新增 8 项：

```text
TV 默认返回 TV JSON
TV JSON 带 vkey
TV otype=xml 返回 XML
XML 含 vl/vi
XML 含 ul/ui/url
XML 含 fn/fvkey/ct
TV base 以 / 结尾
TV UA 自动识别为 tv
```

运行：

```powershell
cd replica
python test_new_features.py
# 44 项 ALL PASSED
```

`python selftest.py` 的 72 项原回归也保持通过。

---

## 5. 文件

| 文件 | 作用 |
|---|---|
| `server/tvxml.py` | 归一化结构 → TV XML |
| `server/catalog.py` | mock `getvinfo` 补充 `ul/ui/url`、`fl/fi`、`ct`，让 `/getvinfo?otype=xml` 也可被 TV 解析 |
| `server/routers/gateway.py` | `otype=xml` / `format=xml` / `Accept` 内容协商 |
| `server/pipeline.py` | TV UA 识别 + TV JSON 渲染 |
| `temp/reverse/smali/smalitv3/.../vinfo/vod/b.smali` | TV 请求 `otype=xml` 证据 |
| `temp/reverse/smali/smalitv3/.../vinfo/vod/TVKCGIVideoInfoBuilder.smali` | TV XML 节点解析证据 |
| `temp/reverse/smali/smalitv3/wd/i.smali` | `?vkey=` 直链拼接证据 |
