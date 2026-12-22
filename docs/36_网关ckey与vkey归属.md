# 36 · TV 使用网关时 cKey / vkey 的归属

> 直接回答：
> 1. **cKey 默认由网关用账号池的设备身份生成，客户端自己生成的 cKey 默认被忽略**；
> 2. **vkey 由上游（腾讯）根据账号池的请求签发**，网关把它放进直链返回给客户端；
> 3. **客户端播放只需要返回的 vkey，不需要 cKey**；cKey 只用于网关向上游换 vkey；
> 4. **网关不返回 cKey**；返回的 vkey 直接影响播放（无/错 vkey → CDN 403）。
>
> 客户端是否会把返回的 ckey/vkey 与本地值比较？见
> [docs/37](37_客户端是否校验ckey与vkey.md)：标准客户端不做这种相等校验。

---

## 1. 完整链路

```text
TV 客户端
  │  POST /api/v1/gateway/vinfo
  │  X-Client-Type: tv
  │  Authorization: Bearer app_... / X-API-Key: tvk_...
  │  body: {vid, defn, ...}（可不带 cKey）
  ▼
网关
  │  ① 选账号池账号
  │  ② 用账号的 guid/qimei/platform 生成 cKey（或 native .so 模拟）
  │  ③ 带上账号 token + cKey/guid 请求上游 getvinfo
  ▼
腾讯上游
  │  校验账号 + cKey + guid，签发 fvkey（vkey）
  ▼
网关
  │  拼 playurl = ul.ui.url + fn + "?vkey=" + fvkey
  │  返回 data.playurl / urls[].vkey（TV XML 则是 <fvkey>）
  ▼
TV 客户端
  │  用返回的 URL 播放：CDN 只校验 path + vkey
```

---

## 2. cKey：客户端给还是网关给？

### 2.1 默认：网关用账号池生成，客户端 cKey 被忽略

配置项：

```text
TVK_ACCEPT_CLIENT_CKEY=0   # 默认
```

`gateway_vinfo` 即使收到：

```json
{"vid":"...", "cKey":"CLIENT_GENERATED_CKEY"}
```

默认也会：

- 忽略客户端 cKey；
- 用账号池账号的 `guid/qimei/platform` 生成 cKey；
- 请求上游时 cKey 与 guid 同源。

原因：一个账号 = 一台固定设备。客户端 cKey 是按**客户端自己的 guid** 生成的，
如果直接透传给账号池，会出现：

```text
guid = 账号池 guid
cKey = 客户端 guid 生成
→ 上游 cKey 校验失败（em=85 / 85.-12）
```

当前代码位置：`gateway._upstream_params()`。

### 2.2 可选：device_mode=client + 显式开启

只有同时满足：

```text
TVK_ACCEPT_CLIENT_CKEY=1
body.device_mode=client
body.device.guid=<客户端 guid>
body.cKey=<按该 guid 生成的 cKey>
```

网关才把客户端 cKey 透传给上游，并用同一客户端 guid。
这时是“客户端设备身份”而不是“账号池设备身份”，账号风控风险更高，不推荐默认使用。

### 2.3 TV 的 cKey 分支

TV 原版 cKey 是 `4.1/4.2/5.1`（`encryptVer`），网关 live 手机端链路用的是
`encryptVer=2.0` + `libckeygenerator.so` 同构 cKey（`ckey_mode=native`）。

所以：

- **TV 客户端不需要把自己的 4.x cKey 给网关**；
- 网关用账号池的 2.0 cKey 换 vkey；
- 返回的直链与 cKey 无关，客户端可直接播。

---

## 3. vkey：谁签发、谁返回、影响什么

### 3.1 vkey 是上游签发的

`fvkey` 是上游 `getvinfo` 响应里的字段。网关不自己“生成一个给客户端的 vkey”，
而是：

```text
账号池账号 + 账号 cKey + guid → 上游 getvinfo → fvkey
```

网关返回：

```json
{
  "data": {
    "playurl": "https://cdn.../fn?vkey=<fvkey>&br=...",
    "urls": [{"vkey": "<fvkey>", "url": "...", "fn": "..."}],
    "expire_in": 21600
  }
}
```

TV XML：

```xml
<vi>
  <fvkey>...</fvkey>
  <fn>...f622.mp4</fn>
  <ul><ui><url>https://cdn.../</url></ui></ul>
</vi>
```

### 3.2 返回的 vkey 直接影响播放

实测：

| 请求 | 结果 |
|---|---|
| 正确 vkey | 206 `video/mp4` |
| 无 vkey / 空 vkey | 403 |
| 伪造 vkey | 403 |
| 同 `fn` 的另一个有效 vkey | 206 |
| 不同 `fn` 的 vkey | 403 |

所以客户端必须使用网关返回的 `vkey`（或直接使用返回的完整 `playurl`）。

### 3.3 cKey 不影响播放

CDN 播放只校验：

```text
path(fn) + vkey + 有效期
```

不校验 cKey。cKey 只在“向上游请求 vinfo/vkey”时参与鉴权。
网关返回里也没有 cKey 字段，客户端不需要、也不应该拿它去播放。

---

## 4. 客户端自己调 getvkey 会怎样？

TV 原版有 `getvkey` 刷新链路，但它需要**与 cKey 同源的设备身份**。
如果客户端拿自己的 cKey 直接请求上游 `getvkey`：

- 账号 token 是网关的账号池 token，设备身份却是 TV 的；
- 可能被上游判定账号共享/设备不一致而失败；
- 当前网关也没有代理 `/getvkey`。

建议：

1. 直接用网关返回的直链，vkey 约 6 小时；
2. 过期后重新调用网关 `/api/v1/gateway/vinfo`；
3. 不要把网关的账号 token 下发给客户端，也不要在客户端缓存账号 token。

---

## 5. trace 里怎么看

网关成功响应带：

```json
{
  "trace": {
    "ckey_mode": "native",
    "ckey_source": "pool",
    "vkey_source": "upstream",
    "device_mode": "pool",
    "account_id": 11
  }
}
```

| 字段 | 含义 |
|---|---|
| `ckey_mode` | `native`=真机 .so 模拟；`replica`=同构实现 |
| `ckey_source` | `pool`=账号池生成；`client`=显式透传客户端 cKey；`cache`=缓存命中 |
| `vkey_source` | `upstream`=上游签发；`cache`=缓存命中；`free`=免费直连分支 |
| `device_mode` | `pool`=账号池设备；`client`=客户端设备 |

默认 TV 网关请求应看到：

```text
ckey_source=pool
vkey_source=upstream
```

---

## 6. 一句话总结

- **cKey：网关用账号池的，客户端自己的默认不用。**
- **vkey：上游按账号池请求签发，网关原样放进直链返回。**
- **客户端播放只用 vkey，不用 cKey；返回的 vkey 错了/没了就 403。**
- **网关不返回 cKey，也不把账号 token 下发给客户端。**
