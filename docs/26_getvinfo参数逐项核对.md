# 26 · getvinfo 参数逐项核对（官方实现 vs 复刻实现）

> 起因：用户指出「这是真会员账号，播不了说明接口使用或者参数有问题」。
> 结果：**用户是对的**。根因是登录态 Cookie 拼错（见 docs/23 §8），
> 本文记录**参数层面**的逐项核对结果，以及几个参数补齐后的实测影响。

---

## 1. 官方参数表（`temp/reverse/dex/_off15/.../vinfo/d/j.smali` 的 `a(Z)`，26 个）

| 参数 | 官方取值来源 | 我们的实现 | 补齐后是否改变结果 |
|---|---|---|---|
| `otype` | 常量（客户端用 xml，我们 json） | `json` | 否 |
| `vid` / `defn` | 资源/清晰度 | ✔ | — |
| `platform` | `TVKCommParams.getPlatform()` | `10303` | — |
| `sdtfrom` | 常量 `v5000` | `v5000` | — |
| `defnswitch` | 常量 `1` | `1` | 否 |
| `device` | 常量 `33` | `33` | — |
| `appVer` | 版本号 | `9.04.80.32490` | 否 |
| `charge` | **`TVKPlayerVideoInfo.isNeedCharge() ? "1" : "0"`** | 写死 `0` | **否**（实测 charge=1 无变化） |
| `encryptVer` | `vinfo/common/f;->a()` | `2.0` | — |
| `openid` | `TVKUserInfo.getWxOpenID()`，**非空才放** | 未带 | **否** |
| `access_token` | `TVKUserInfo.getAccessToken()`（`common/c.smali`） | 未带 | **否**（单靠参数不生效） |
| `pf` / `oauth_consumer_key` | 同上 | 未带 | 否 |
| `abuserid` | `TVKCommParams.getAbUserId()` | 空 | **否** |
| `viptype` | **`VipType.ordinal()`：NONE=0 VIP=1 SUPPLEMENT_CARD=2 VVIP=3** | 写死 `0` | **否**（1 与 3 结果相同） |
| `screeninfo` | `al.c(ctx) + "*" + al.d(ctx)`（宽*高） | `1080*1920` | 否 |
| `dsextinfo` | `TPDataTransportMgr.getGlobalAccessibleNativeInfo(0xb)` | 未带 | **否** |
| `guid` | `TVKCommParams.getStaGuid()` | ✔ | — |
| `qimei` | `TVKCommParams.getQimei36()` | 空 | **否** |
| `devicemodel` | `al.d()` | 空 | 否 |
| `osver` | `al.i()` | 空 | 否 |
| `manufacturer` | `al.e()` | 空 | 否 |
| `cKey` | `libckeygenerator.so:GenCKey` | ✔ 240 字符 | — |
| `newnettype` / `ipstack` / `retry` / `flowid` | 常量 | ✔ | 否 |

## 2. 实测：把缺的参数全部补齐，结果**一个字节都没变**

对 `i0032qxbi2v` 请求 `defn=fhd`（`tools/full_param_matrix.py`）：

```
基线（不带）                        br=197  fl=[(sd,36,1),(hd,79,1),(shd,127,0),(fhd,197,1)]
charge=1                            br=197  同上
qimei=36hex                         br=197  同上
devicemodel/osver/manufacturer      br=197  同上
screeninfo=1080*1920                br=197  同上
abuserid=qimei                      br=197  同上
dsextinfo=...                       br=197  同上
全部（官方全套）                     br=197  同上
全部 + charge=1                     br=197  同上
```

**结论：这些参数对「能不能拿到某档」没有影响。** 真正决定的是登录态 Cookie
（`vqq_vusession` + `vqq_vuserid`，见 docs/23 §8）和账号等级。

## 3. `uhd` 为什么拿不到：不是参数问题

```
i0032qxbi2v  fl=[sd 36/270P, hd 79/480P, shd 127/720P, fhd 197/1080P]  → 4 档，无 uhd
o00469d6jyd  fl=[hd 104/480P, shd 165/720P, fhd 293/1080P]             → 3 档，无 uhd
l337760t1ka  fl=[hd 47/480P, shd 77/720P]                             → 2 档，无 uhd
```

试了 `defn=hdr / 2k / 4k / msd / bd` 全部降级，`fl.fi` 里始终没有 `uhd`。
请求 `defn=uhd` 时服务端回 `br=127`（= shd），即**降级到最高可用档**。

说明：该账号能拿到 `fhd`（`lmt=1, sb=1`，即「会员限定、已订阅」），
但 `uhd`(4K) 需要 SVIP。这是**账号等级差异**，与参数无关。

## 4. 同档位不同内容码率不同（重要）

```
i0032qxbi2v  fhd br=197  → tkhd 1920×1080  文件 545,946,918 B
o00469d6jyd  fhd br=293  → tkhd 1920×1080  文件 357,569,763 B
```

`br` 是相对码率档，不是绝对 kbps。**判断画质要看 `tkhd` 的宽高**，
`tools/verify_highbr.py` 会下载 Range 0-1.2MB 解析 mp4 头部得到真实分辨率。

## 5. 本轮改了什么

### 5.1 `served_defn` / `served_br`（新增字段）

请求 `uhd` 时服务端会**静默降级**，客户端如果不检查就会以为拿到了 4K。
现在响应里明确给出实际服务的档位（依据 `defn_list` 里 `sb=1` 的那一档）：

```
请求=uhd  → served=shd served_br=127        ← 客户端能看出被降级
请求=fhd  → served=fhd served_br=197
请求=fhd  → served=fhd served_br=293        ← o00469d6jyd 的高码率档
```

实现：`gateway._picked_tier()` + `gateway.normalize()` + `pipeline.render()`
（三处都要带，否则渲染时被丢掉——这一点踩过坑）。

### 5.2 `defn_label` 改用上游 `cname`

之前用本地标签表，把 `shd` 标成「超清 1080P」（错，shd 是 720P）。
现在直接用上游 `fl.fi` 里的 `cname`，例如：

```
shd → "准高清;(720P)"
fhd → "高清SDR;(1080P VIP尊享)"
```

## 6. 复现

```powershell
python temp/reverse/scripts/tools\dump_vinfo_params.py   # 从 smali 提取 26 个参数及其来源
python temp/reverse/scripts/tools\dump_key_params.py     # 看关键参数的取值上下文
python tools\full_param_matrix.py   # 逐项补齐参数的对照实验
python temp/reverse/scripts/tools\scan_uhd_vids.py       # 多 vid 扫 uhd 档位
python tools\verify_highbr.py       # 下载并解析 tkhd 验真实分辨率
python tools\verify_served.py       # 验证 served_defn 降级上报
```

## 7. 仍然没验证的

- `dsextinfo` 的真实值来自 thumbplayer native（`getGlobalAccessibleNativeInfo(0xb)`），
  我们填的是编造串。实测无影响，但**如果将来遇到风控**，这里要按 native 实现补。
- `qimei` 库里是空的。我们试了 36 hex 的形态，无影响；但**真机 qimei 与账号绑定**，
  长期使用建议用账号登录时对应的那一个。
- `uhd` 是否只是内容不支持，还是账号非 SVIP —— 目前拿不到 SVIP 账号，无法区分。
