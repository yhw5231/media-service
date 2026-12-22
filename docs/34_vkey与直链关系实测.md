# 34 · vkey 与直链关系实测

> 结论先行：
> 1. **直链必须带 vkey**：没有 vkey、空 vkey、伪造 vkey，CDN 一律 **403**；
> 2. **vkey 绑定的是 `fn/path` + 有效期，不是一次性 token**：
>    同一个 `fn` 下，多个有效 vkey 可以互换，旧 vkey 不会被新签发的顶掉；
> 3. **换到其他 `fn`/其他视频的 vkey → 403**；
> 4. `br` / `fmt` / `sdtfrom` **不参与 CDN 鉴权**，改这些参数不影响播放；
> 5. 真实 vkey 有效期约 **6 小时**：上游 `vi.ct=21600`；日志里的旧 URL
>    **4.25h 仍 206、6.02h 已 403**。复刻端原先写死的 `7200` 已修正为 `21600`。

---

## 1. 测试环境与样本

| 项 | 值 |
|---|---|
| 服务 | 本机 `tvk-replica`（live provider，Docker，18710） |
| 账号 | 项目内已保存的本人账号（不展示 token） |
| 样本 vid | `l337760t1ka`（免费电影，时长 2485.87s） |
| 直链 host | `ugcyz.gtimg.com` / `omex.tc.qq.com` / `video.dispatch.tc.qq.com` |
| 请求方式 | `GET` + `Range: bytes=0-1023`，不下载整片 |
| 判定 | `206 video/mp4` = 可播；`403` = 鉴权失败；`544` = 畸形 vkey |

复现命令：

```powershell
$env:TVK_API_KEY = "tvk_..."
$env:TVK_API_BASE = "http://127.0.0.1:18710"
python temp/reverse/scripts/tools/vkey_link_probe.py --vid l337760t1ka --defn hd
```

---

## 2. 同一路径下的 vkey 变体

对同一条直链做替换（`fn = gzc_1000035_...f622.mp4`）：

| 变体 | HTTP | 说明 |
|---|---|---|
| 原 URL（正确 vkey） | **206** | `Content-Range: bytes 0-1023/122639295`，`video/mp4` |
| 去掉 `vkey` | **403** | 无鉴权参数 |
| `vkey=` 空 | **403** | 空鉴权 |
| vkey 换成等长随机串 | **403** | 签名不对 |
| vkey 截断为 16 位 | **403** | 签名不完整 |
| vkey 转小写 | **544** | `Error return from script`（CDN 对畸形串的返回） |
| 去掉整个 query | **403** | — |

**结论：vkey 不是可选的“追踪参数”，而是 CDN 鉴权票据。**

---

## 3. 更换 vkey：同一路径 vs 不同路径

### 3.1 同一路径，多次 `getinfo` 得到不同 vkey

连续 3 次 `getinfo`，`fn` 完全相同、`vkey` 三次都不同：

```text
fn  = gzc_1000035_0bc35aabwaaa6qaogoqisfvzl2gddpuaag2a.f622.mp4
vkey1 = 89109575275FF887E8E14C01...
vkey2 = 178F7259960B87F02D039BE2...
vkey3 = A0886404946F104A155658FC...
```

| 请求 | HTTP |
|---|---|
| URL1 + vkey1 | **206** |
| URL2 + vkey2 | **206** |
| URL3 + vkey3 | **206** |
| URL2（同路径）+ vkey1 | **206** |
| URL1（同路径）+ vkey2 | **206** |
| URL1（同路径）+ vkey3 | **206** |

**结论：同一 `fn` 下，vkey 是可互换的有效票据；不是一次性 token，旧 vkey 也不会因为新签发而失效。**

### 3.2 不同 `fn` / 不同清晰度

`l337760t1ka` 的 hd 与 shd 是两个不同文件：

```text
hd  fn = ...f622.mp4   (122,639,295 bytes)
shd fn = ...f632.mp4   (198,094,512 bytes)
```

| 请求 | HTTP |
|---|---|
| hd URL + hd vkey | **206** |
| shd URL + shd vkey | **206** |
| hd URL + shd vkey | **403** |
| shd URL + hd vkey | **403** |

**结论：vkey 与 `fn/path` 绑定；换到其他文件/清晰度的 vkey 必 403。**

### 3.3 不同 CDN host / 不同账号来源

同一 `fn`，匿名 web `getinfo` 返回 `omex.tc.qq.com` + 256 位 vkey；
账号手机端 `getvinfo` 返回 `ugcyz.gtimg.com` + 336 位 vkey。

| 请求 | HTTP |
|---|---|
| 匿名 URL + 匿名 vkey | **206** |
| 账号 URL + 账号 vkey | **206** |
| 账号的 host/path + 匿名 vkey | **206** |
| 匿名的 host/path + 账号 vkey | **206** |

**结论（至少免费内容）：vkey 不绑定 CDN host，也不绑定账号身份；决定因素是 `fn/path` 与有效期。**
> 会员内容是否跨账号/跨 host 仍可互换，未做跨号实验（只有一个会员号），不要外推。

---

## 4. 其他参数是否影响鉴权

在正确 vkey 不变的前提下：

| 改动 | HTTP |
|---|---|
| `br=1` | **206** |
| `fmt=sd` | **206** |
| `sdtfrom=v9999` | **206** |
| `User-Agent` 换成 iPhone | **206** |
| 加 `Referer: https://v.qq.com/` | **206** |

**结论：`br/fmt/sdtfrom` 是播放器/业务参数，CDN 鉴权只看 path + vkey。**
> IP/地域绑定没有做严格实验；如果换网络后 403，优先怀疑 CDN 的 IP/防盗链策略。

---

## 5. 有效期：约 6 小时

### 5.1 上游字段

`getinfo` 的 `vl.vi[].ct` 在多个样本中都是：

```text
vi.ct = 21600
```

`docs/13` 早已记录 `expire = 21600s`；`catalog_live.py` 也把 `ct` 映射为 `expire_sec`。
本轮进一步用历史 URL 验证。

### 5.2 历史 URL 实测

从 `gateway_logs` / `request_logs` 里捞出带 vkey 的旧 URL，按年龄重放：

| 年龄 | HTTP | 说明 |
|---|---|---|
| 2.91h | **206** | 仍可播 |
| 2.93h | **206** | 仍可播 |
| 3.47h | **206** | 仍可播 |
| 3.48h | **206** | 仍可播 |
| 3.59h | **206** | 仍可播 |
| 4.24h | **206** | 仍可播 |
| 4.25h | **206** | 仍可播 |
| 6.00h | **403** | 已过期 |
| 6.02h | **403** | 已过期 |
| 6.25h | **403** | 已过期 |
| 17h / 22h | **403** | 已过期 |

**TTL 落在 (4.25h, 6.00h]；与 `vi.ct=21600s`（6h）一致。**

> 未等到 6h 边界逐分钟采样，所以不能断言“精确 6h00m00s”；但“约 6 小时、4 小时缓存安全”这个结论是可靠的。

---

## 6. 对缓存实现的影响

之前复刻端把 `STREAM_URL_TTL` 写成 `7200`（2h），是**保守但错误的假设**。现已修正：

| 项 | 旧 | 新 |
|---|---|---|
| `STREAM_URL_TTL` | 7200 | **21600** |
| `security.make_vkey` 默认 TTL | 7200 | **21600** |
| `normalize` / `play/vkey` 的 `expire_in` | 7200 | **上游 `vi.ct`，回退 21600** |
| 解析缓存上限 | 14400（4h） | 14400（4h，不变） |
| 缓存实际到期 | ~1h58m | **4h**（4h 上限 < 6h 链接有效期） |

也就是说：**你要的 4 小时缓存现在是安全的**，不需要再强制 `TVK_PARSE_CACHE_RESPECT_LINK_TTL=0`。
如果以后某条内容/账号的 `vi.ct` 更短，缓存会按 `min(4h, vi.ct - 120s)` 自动缩短。

---

## 7. 复现脚本

[temp/reverse/scripts/tools/vkey_link_probe.py](../tools/vkey_link_probe.py)

```powershell
# 现取一条直链并跑全部变体
$env:TVK_API_KEY = "tvk_..."
python temp/reverse/scripts/tools/vkey_link_probe.py --vid l337760t1ka --defn hd

# 直接测一条已有直链
python temp/reverse/scripts/tools/vkey_link_probe.py --url "http://.../xxx.mp4?vkey=..."

# 交叉替换另一条直链的 vkey
python temp/reverse/scripts/tools/vkey_link_probe.py --url "$u1" --other-url "$u2"
```

脚本只发 `Range: bytes=0-1023`，不会下载整片。
