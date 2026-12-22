# 37 · 客户端是否校验 ckey / vkey 与本地值相同

> 结论：
> **标准 TV/手机客户端不会把服务端返回的 ckey/vkey 与本地 ckey/vkey 做“相等校验”。**
>
> * **ckey** 是客户端请求 `getvinfo` 前自己生成的**请求侧凭证**，`getvinfo` 响应里没有 ckey；
>   客户端没有“本地 ckey 与返回 ckey 比较”这个动作。
> * **vkey** 是服务端 `getvinfo` 响应下发的**播放票据**，客户端在收到响应前没有本地 vkey；
>   它只把 `fvkey` 填进播放 URL，不会和 ckey 比较。
> * TV 端的 `getvkey` 刷新请求，**显式参数表里没有 cKey**，只带 `vid / filename / idx / platform / sdtfrom / format` 等，并走账号 Cookie/会话。
> * **播放只认 vkey**：CDN 校验 `path(fn) + vkey + 有效期`；ckey 不参与播放。
> * 服务端**不需要把 ckey 返回给客户端**；返回 vkey（或完整 playurl）就够了。

---

## 1. ckey 和 vkey 不是同一种东西

| 项 | ckey | vkey / fvkey |
|---|---|---|
| 谁生成 | 客户端 / 网关用设备身份生成 | 腾讯上游签发 |
| 何时用 | 请求 `getvinfo` 时作为请求参数 | 播放时作为 URL query |
| 是否出现在 getvinfo 响应 | **否** | **是**（`vl.vi[].fvkey`） |
| 长度/格式 | 240 / 1130 字符等 | 256 / 336 字符等（不同接口不同） |
| 校验方 | 上游 `getvinfo` 侧 | CDN |
| 对播放的影响 | **无**（播放器不校验） | **决定**（无/错 → 403） |

因为它们不是同一个值，也不在同一个响应里，客户端不存在“比较两者是否相等”的逻辑。

---

## 2. TV 端代码证据

### 2.1 `getvinfo` 响应只设置 fvkey

`TVKCGIVideoInfoBuilder.smali`：

```text
const-string v5, "fvkey"
...
invoke-virtual {v3, v2}, TVKCGIVideoInfo;->setFvkey(Ljava/lang/String;)V
```

它把 `<fvkey>` 存进 `TVKCGIVideoInfo.fvkey`，播放器随后用：

```text
ul.ui.url + fn + "?vkey=" + fvkey
```

拼播放地址。没有把 ckey 读出来做比较。

### 2.2 `getvkey` 请求不带 cKey

`temp/reverse/smali/smalitv3/.../vinfo/vod/f.smali` 的 `e()` 组包参数包括：

```text
vid, vt, idx / filename, platform, appVer, sdtfrom,
format, path, spip, spport, newnettype, qqlog, openid...
```

**没有 `cKey`**（显式参数表）。`getvkey` 走的是账号 Cookie / 会话，不是 cKey。
所以 TV 端刷新 vkey 时也不会出现“本地 ckey 与 vkey 比较”。

### 2.3 `getvkey` 响应只是替换 vkey

`f$a.smali` 解析 XML 后调用：

```text
f.g(xml) → a.e()/a.f() → 回调 sd.b.b(..., document)
```

`TVKCGIVideoInfoVkeyInfo` 只有：

```text
a()/b()/c() 读字段
d()/e()/f() 写字段
```

没有“与旧 vkey / 本地 vkey 比较”的方法。新 vkey 用于重建 URL。

---

## 3. 手机端同样不比较

手机端 `getvinfo` 是 JSON：

```json
{"vl":{"vi":[{"fn":"...","fvkey":"...","url":"..."}]}}
```

播放器用 `fvkey` 拼 URL；ckey 只存在于请求侧，响应里没有 ckey 字段。
所以也没有可比较的对象。

---

## 4. 服务端返回 ckey 会怎样？

标准 TV/手机客户端**不会读** `getvinfo` 响应里的 `ckey` 字段（解析器没有这个 tag/字段）。
如果自定义客户端读了并用于下一次上游请求：

- ckey 必须与请求的 `guid / platform / vid / 时间戳` 同源；
- 如果服务端返回的是“账号池设备”的 ckey，而客户端下一次用“自己的 guid”发请求，
  上游会判 ckey 校验失败（`em=85` / `85.-12`）；
- 但这只影响**下一次上游请求**，不影响用已返回 vkey 播放直链。

因此：**网关不需要返回 ckey；返回了也可能被忽略，甚至可能被误用。**

---

## 5. 服务端返回 vkey 会怎样？

- 客户端用返回的 `fvkey` 拼 URL；
- 只要 `fn/path` 与 vkey 匹配且在有效期内，CDN 返回 206；
- 换成不同 `fn` 的 vkey → 403；
- 重新请求 `getvkey` 得到的新 vkey 与旧 vkey 可以同时有效（不是一次性），
  客户端不会因为“新 vkey 与旧 vkey 不同”而拒绝播放。

实测（真实上游）：

| 请求 | 结果 |
|---|---|
| 正确 vkey | 206 `video/mp4` |
| 无 / 空 / 伪造 vkey | 403 |
| 同 `fn` 的另一个有效 vkey | 206 |
| 不同 `fn` 的 vkey | 403 |

---

## 6. 对网关的建议

1. **只返回 vkey / playurl，不返回 ckey。**
2. 返回的 `fn`、`base(ul.ui.url)`、`fvkey` 必须来自**同一次上游响应**，不能混用不同清晰度/视频的字段。
3. TV XML 返回 `<fvkey>`、`<fn>`、`<ul><ui><url>`；TV JSON 返回 `data.vkey`、`data.urls[].vkey`、`data.playurl`。
4. 客户端用返回的完整 `playurl` 最稳；自己拼时严格使用同一组 `base/fn/fvkey`。
5. vkey 过期（约 6 小时）后让客户端重新调用网关；不要在客户端缓存账号 token，也不要把网关 ckey 下发给客户端。
6. 如果客户端自己调 `getvkey`，网关目前不代理；它需要账号 Cookie/会话，而不是 ckey。

---

## 7. 一句话回答

**不会做“本地 ckey/vkey 与返回 ckey/vkey 相等”的校验。**

- **ckey**：客户端请求侧凭证，getvinfo 响应里没有，播放也不校验；
- **vkey**：服务端下发的播放票据，客户端直接使用，缺失/错误/路径不匹配才会 403；
- **网关返回 vkey 就够了，不要返回 ckey。**
