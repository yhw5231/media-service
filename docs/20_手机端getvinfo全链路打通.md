# 20 · 手机端 getvinfo 全链路打通（cKey 2.0 腿）

> 状态：**已打通**。手机端 `getvinfo` 可稳定出流，`s=o`、`em=0`、直链可下载。
> 本文记录最终可用的算法、参数、绑定关系与验收证据。

---

## 1. 一句话结论

```
GET/POST https://vv.video.qq.com/getvinfo
    otype=json & vid=<vid> & defn=<sd|hd|shd|fhd> & defnswitch=1 & charge=0
    platform=10303 & sdtfrom=v5000 & device=33 & appVer=9.04.80.32490
    guid=<32hex> & qimei=<36hex> & abuserid=<同 qimei>
    screeninfo=1080x1920 & devicemodel=ONEPLUS A5000 & osver=9 & manufacturer=OnePlus
    viptype=0
    encryptVer=2.0                              ← 必须 2.0（或 1.0）
    cKey=<libckeygenerator.so:GenCKey 产出，240 字符>
→ {"s":"o","em":0,"exem":0,"vl":{"vi":[{"ul":{"ui":[{"url":"http://…"}]},"fn":"…","fvkey":"…"}]}}
播放地址 = ul.ui[0].url + fn + "?vkey=" + fvkey
```

## 2. 为什么是 2.0 而不是 4.2

`libqimei.so:genCKey`（1130 字符、`--01` 前缀）是 4.x 协议用的，Unicorn 复刻卡在
`0x11ba54` 恒返回 `-1`（见 docs/19）。但服务端**同时接受旧协议**：

| encryptVer | cKey 来源 | 长度 | 服务端结果 |
|---|---|---|---|
| 4.2 / 5.1 | `libqimei.so:genCKey` | 1130、`--01` | 我们复刻不出 → `85.-12` |
| **2.0 / 1.0** | **`libckeygenerator.so:GenCKey`** | **240、无前缀** | **`85.-3` / `em=0` / `s=o`** ✅ |
| 4.1 | — | — | `85.-5` |
| 3.0 | — | — | `93.2` |

`libckeygenerator.so` 的 Unicorn 模拟早已跑通（docs/11），所以 2.0 腿可以直接用。

## 3. cKey 绑定关系（实测，协议 2.0）

| 参数 | 是否绑定 | 证据 |
|---|---|---|
| **cKey 内容完整性** | ✅ **强绑定** | 末位改 1 字符 / 中间改 / 截断到 200 / 截断到 100 / 全 A 240 → 全部 `85.-12` |
| **encryptVer** | ✅ 强绑定 | 必须 `2.0`（或 `1.0`）；`4.2`→`-4`，缺失→`-100` |
| **platform（请求侧）** | ✅ 绑定 | 请求 `10201`/`101001` 而 ckey 是 10303 → `93.2` |
| vid | ❌ 不绑定 | 用 vid=A 的 ckey 请求 vid=B，仍 `s=o`（返回内容随请求 vid 变化） |
| guid | ❌ 不绑定 | ckey 用别的 guid，仍 `s=o` |
| qimei | ❌ 不绑定 | ckey/请求 qimei 互换，仍 `s=o` |
| appVer | ❌ 不绑定 | 请求 appVer 改成 9.04.90，仍 `s=o` |

> 结论：2.0 协议的 ckey 是「**自包含的签名块**」——服务端解密后只校验
> 内部一致性与 encryptVer，不逐字段比对请求参数。这与 4.2 协议（强绑 platform）
> 不同，也是 4.2 腿更难的原因之一。

## 4. 关键发现：`getvinfo` 每次只回单档

```
defn=sd  → vi=1, br=36
defn=hd  → vi=1, br=79
defn=shd → vi=1, br=127
```
**但 `fl.fi` 里有完整档位表**：
```json
"fl": {"cnt": 3, "fi": [
  {"name":"sd","br":36,"cname":"标清;(270P)"},
  {"name":"hd","br":79,"cname":"高清;(480P)"},
  {"name":"shd","br":127,"cname":"超清;(720P)"}
]}
```
所以「多档地址」要按档位分别请求，或直接把 `fl.fi` 透给客户端让客户端自己选。
代码里 `vinfo_phone._defn_list()` 已提取该表，网关 `data.defn_list` 透出。

## 5. 验收证据（tools/final_audit.py，16/16）

```
A. cKey 算法
  ✓ encryptVer 工作值 = 2.0
  ✓ ckey 长度 240
  ✓ ckey 字符集合法（base64url）
  ✓ vid 参与 ckey 生成（不同 vid → 不同值）
  ✓ guid 参与 ckey 生成（不同 guid → 不同值）
  ✓ 同输入两次一致（确定性）

B. 参数正确性（逐项差分）
  ✓ 基线通过（s=o, vi=1）
  ✓ 缺 cKey 必失败（85.-12）
  ✓ cKey 篡改必失败（85.-12）
  ✓ encryptVer 必须 2.0（4.2 → 85.-4）
  ✓ 缺 encryptVer 必失败（85.-100）
  ✓ vid 不绑定 ckey（协议 2.0 实测）
  ✓ cKey 截断必失败（85.-12）
  ✓ cKey 内容必须正确（全 A → 85.-12）

C. 端到端取流
  ✓ 会员 庆余年EP1  preview=2687 td=2687.13 br=36  defn_list=[(sd,36),(hd,79),(shd,127)]
  ✓ 免费整片        preview=2485 td=2485.87 br=47  defn_list=[(hd,47),(shd,77)]
  ✓ 长视频          preview=1188 td=1188.38 br=104 defn_list=[(hd,104),(shd,165)]
```

## 6. 可播性硬证据（tools/mp4_duration.py）

解析 mp4 的 `moov/mvhd` 得到**真实时长**，与 `td` 比对：

```
庆余年EP1 sd : mvhd 2687.13s == td 2687.13s  比值 1.0000  文件 96.5 MB  实际码率 36.8 KB/s（vinfo 36）
庆余年EP1 fhd: mvhd 2687.13s == td 2687.13s  比值 1.0000  文件 335.8 MB 实际码率 128.0 KB/s（vinfo 127）
免费整片  sd : mvhd 2485.87s == td 2485.87s  比值 1.0000  文件 117.0 MB 实际码率 48.2 KB/s（vinfo 47）
```

`Range` 请求返回 `206` + `ftypmp42`，`Content-Type: video/mp4`。

**重要**：手机端对会员内容给 `preview = td`（全长），而 web 端 `getinfo` 只给
`preview=180`（试看）。所以「会员内容能否全长播放」取决于**走哪个接口**，
而不是账号是否有会员——这也是为什么手机端链路必须打通。

## 7. 网关接入

```python
# gateway.py
PHONE_PLATFORM = "10303"
PHONE_SDTFROM  = "v5000"

async def _live_getinfo(account, vid, defn):
    # 默认纯手机端；TVK_UPSTREAM=web 可切回 web getinfo（仅对照）
    res = await getvinfo_phone(vid, defn, account=acc,
                               platform=PHONE_PLATFORM, sdtfrom=PHONE_SDTFROM,
                               raw_response=True)
```

路由判定 `_live_meta()` 也改用手机端探测（原来用 web 端，
`preview` 语义不同会导致 VIP 判定误判）。

## 8. 剩余未打通项（如实记录）

| 项 | 状态 |
|---|---|
| `libqimei.so:genCKey`（4.2 协议，1130 字符） | ❌ Unicorn 恒返回 `-1`，卡在 `0x11ba54`；不影响 2.0 腿 |
| `qq_wtlogin`（QQ 强登录第二步） | ❌ 需真实 skey，纯服务端不可行 |
| 微信扫码 | ❌ 需 appsecret |
| ilink 扫码 | ❌ 依赖缺失的 `libilink2.so` |

## 9. 复现命令

```bash
python tools/final_audit.py       # 算法+参数+取流 16 项
python tools/verify_playable.py   # Range/魔数/自洽性
python tools/mp4_duration.py      # mp4 真实时长
python tools/ckey_binding.py      # ckey 绑定关系矩阵
python tools/staged_test.py       # 网关分阶段 19 项
python tools/fullchain.py         # 全链路 22 项
```
