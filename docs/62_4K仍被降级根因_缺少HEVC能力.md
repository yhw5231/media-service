# 62 · 部署 docs/61 后 SVIP 4K 仍被降级：合成请求漏了官方 HEVC 解码能力

> **2026-12-22 晚更正（见 [docs/63](63_4K请求差异与真实账号复验.md)）**：补 `hevclv=33` 后，
> 用真实导出账号复验仍只得到 `shd`。对照参考仓库与官方 App 可确认：参考仓库是透明中转，
> 4K 请求由官方原生客户端生成，`hevclv` 只是其中一项能力声明；本文把「缺少 hevclv」
> 定为该账号问题的充分根因不成立。以下保留当轮排查过程，结论以 docs/63 为准。
>
> **最终更正（见 [docs/64](64_全量官方参数与4K实测成功.md)）**：docs/63 认为该账号只有
> 1080P 播放权益的结论也不成立——当时合成请求仍只有部分参数、且使用旧 cKey 组合。
> 补齐官方完整参数并改用 4.2 cKey 后，同一账号已实际拿到 `uhd`/`suhd` 2160P 流。

2026-12-22。服务已运行 `cd9bc8b`，视频解析页选择 `uhd`（超清SDR 4K）仍返回
`上游实际下发 shd，本档不可用（该档需要 SVIP 账号）`，但池内有真实 SVIP 账号。

## 1. 结论

`cd9bc8b` 只补了 `TVKVodDefaultFeature` 的付费/HLS 能力与 HDR/高帧率位，漏掉
`TVKVodHevcFeature.buildVodCGIParams` 必带的 HEVC 解码等级：

```text
hevclv=33        # HEVC 解码等级 UHD（33）；<=26 只到 1080P
```

官方同一方法还发送 `sphevcfps`，但它是按设备解码能力算出的位图，不是固定帧率；
本项目不伪造该位图，也不把它当作 4K 的必要条件。

本仓库的取流请求是**合成**的（`vinfo_phone.build_params`），不是中转官方客户端原始表单。
缺少 `hevclv` 时上游按不支持 HEVC UHD 的设备裁剪 `fl.fi`，Cookie 即使是 SVIP 也不会
签发 `uhd/suhd`，只会给较低的 `shd`/`fhd`。抓包里的 `device=33` 是设备类型参数，
不能代替 `hevclv` 解码等级。

## 2. 对照证据

* [txsp-media-relay](https://github.com/zhaoboy9692/txsp-media-relay)
  `internal/adapters/txsp.go` 的 `RewriteBody`：带账号的 App `/getvinfo`、`/batchvinfo`
  表单若 `hevclv` 为低档（1/6/11/16/21/26），改写为 `hevclv=33`，并保留 `cKey` 原值。
  同仓库 `docs/txsp-yst-implementation.md` §八记录 MuMu 上报 `hevclv=26` 隐藏 4K，
  提升到 33 后用真实账号恢复《欢迎来龙餐馆》4K 全片播放。它是透明中转，其余官方
  feature 参数（`spvideo`、`spsfrhdr`、`spvfps` 等）由官方客户端原样带来。
* 官方 9.04.90 反编译 `com.tencent.qqlive.tvkplayer.qqliveasset.feature.vod.TVKVodHevcFeature`
  的 `buildVodCGIParams`：启用 HEVC 时总是追加 `hevclv` 与 `sphevcfps`。此前核对
  `TVKVodDefaultFeature`、HDR feature 时漏掉了这个类。
* `cd9bc8b` 的实际发送参数只有 `defnpayver/playctrl/sphls`，请求 `uhd/suhd` 再加
  `spvideo=1156/spsfrhdr=200/spvfps=120/spuhdsfrhdr=200`，完全没有 `hevclv/sphevcfps`。

## 3. 修复

`replica/server/vinfo_phone.py` 的 `VOD_CAPABILITIES` 增加 `hevclv=33`。
它属于所有 VOD 档位共用的客户端解码能力，不限于 `defn=uhd/suhd`；`extra` 仍可覆盖，
`TVK_VOD_CAPABILITIES=0` 仍可整组关闭。

`test_quality_4k_pipeline.py` 的模拟上游改为只有在 `hevclv=33` 时才返回 `uhd`，并断言
普通档、4K 档、解析/网关端到端请求都携带该字段，避免再次只按 mock 的假设条件通过。

## 4. 验证边界

* 离线：`test_quality_4k_pipeline` 12 项通过；相关质量/解析/网关/权益/官方兼容回归 91 项通过
  （48 项按原测试条件跳过）。
* 真实上游匿名请求：已确认新参数被接受且 `s=o em=0`，返回结构正常；匿名号没有会员权益，
  不能用来证明能签发 4K。
* **尚未用线上真实 SVIP 账号复验**：当前环境没有线上管理员凭据。需部署本修改后在解析页
  强制重新解析 `uhd`，确认响应 `attempted_defns` 对应请求带 `hevclv=33`，且实际签名档为
  `uhd`、返回文件分辨率/码率对应 4K。若此时真实 SVIP 仍只拿 `shd`，应再核对
  账号 Cookie（`vqq_vusession`+`vqq_vuserid`）对应的真实权益与片源是否提供 4K，而不是
  继续补猜测参数。

页面那句「该档需要 SVIP 账号」由 `parse._live_parse` 按请求档位固定拼接，只说明 `uhd`
属于 SVIP 档，不代表上游核实了池内没有 SVIP 账号，也不能作为账号无权益的证据。
