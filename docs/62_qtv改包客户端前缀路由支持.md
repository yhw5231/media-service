# 62 · qtv 改包客户端前缀路由（/txsp/、/gv/、/tencent_video/）

2026-12-22。承接 [docs/52](52_多端解析地址替换为后台地址.md) 与 `temp/domain_patch/reports/`：
改包后的官方客户端把第三方中继域名统一改成了 `qtv.dajingyu.cc.cd`，各端实际请求路径不同。

## 1. 改包客户端实际请求路径

| 端 | 运行期路径 | 来源 |
|---|---|---|
| 手机 APK | `/txsp/getvinfo`、`/txsp/batchvinfo`（表单 → TVK XML） | 注入的 `local.mobile.Relay.url()` 把原 `/getvinfo`、`/batchvinfo` 改写到 `BASE=/txsp/` |
| 手机 APK（native） | `/txsp/gv`（POST/查询，语义同 getvinfo） | `libtvikplayer.so` 六个 env 槽最终构造的 URL |
| 手机 APK（清晰度权益） | `POST /txsp/definitionauth?platform=10503`，gzip + protobuf | 注入的 `DefinitionRelay` 拦截 `DefinitionService/getVideoDefinitionAuthInfo` 与 `VIPFilter` |
| iOS IPA | `/gv`、`/gv/`、`/gv////…`（6 个 env 槽，尾部 `/` 为等长补位） | 原 `tvapp.dctv.uk/gv/...` 环境槽 |
| TV APK | `/qyvide/client/<install_id>/getvinfo`、`/qyvide/client/<id>/i-tvbin/app/playable`、`/tencent_video/{videos,checktime}` | 注入的 `b.smali`、`DefAuthRequest`、`config/d.smali` 调试字段 |
| PC 兼容版 | `http://qtv.dajingyu.cc.cd/qyvide/client/<原始 query>`、`https://qtv.dajingyu.cc.cd/devices` | `libcurl.dll` 转发模板、授权页常量 |

## 2. 后台支持情况（本轮修复后）

### 2.1 新增别名路由（`server/routers/official.py`）

- `/txsp/getvinfo` → `official_vinfo`：POST 表单/query 合并解析，`otype` 缺省 `xml`，支持 `4K/2160p/defnid` 别名。
- `/txsp/gv` → 同 `official_vinfo`（native 槽语义）。
- `/txsp/batchvinfo` → 根 `/batchvinfo` 同一实现；`/txsp/checktime`、`/txsp/getvmind`、`/txsp/getvbkey`、`/txsp/getvkey` 一并提供别名。
- `/gv`、`/gv/{任意子路径}` → `official_vinfo`，兼容 `/gv`、`/gv/`、`/gv////` 与 `/gv/getvinfo`。
- `/tencent_video/checktime`、`/tencent_video/videos` → `checktime` / `official_vinfo`（TV 调试字段）。
- 根路径 `/getvinfo`、`/batchvinfo`、`/checktime`、`/getvbkey`、`/getinfo`、`/qyvide/*` 保持原样。

### 2.2 访问守卫（`server/access.py`）

`OFFICIAL_PREFIXES` 增加 `/txsp/`、`/gv/`、`/tencent_video/`，与 `/qyvide/`、根 `/getvinfo` 同规则：

- `TVK_OFFICIAL_OPEN=1`：整体放行（不计配额、不做设备校验）；
- 默认：按 `guid / cKey.guid / qimei` 找已授权设备（`pending.identity`），未授权回 40102 + 激活码。

改包客户端额外发送的 `X-Local-Device-Id` 目前未纳入 `pending.identity`；手机请求体里的 `guid` 仍可正常识别设备。
如需按该请求头授权，可后续在 `pending._identify_base` 增加 `x-local-device-id`（需同步前端绑定流程）。

### 2.3 尚未支持

| 路径 | 状态 | 说明 |
|---|---|---|
| `/txsp/definitionauth` | 返回 **501** JSON（不伪造成功 protobuf） | 该接口承载 App 内 gRPC/protobuf 的清晰度权益/面板（`getVideoDefinitionAuthInfo`、`VIPFilter`），本仓库没有对应协议实现（docs/50 §5.1）。客户端 `DefinitionRelay` 收到非 200 会走异常回调，不影响 `getvinfo/fl.fi` 主链路；若手机端清晰度面板必须依赖它，需要另接官方 gRPC 转发或逆向响应 schema。 |
| `/devices`（PC 授权页） | 未提供 | 可把 `qtv.dajingyu.cc.cd/devices` 反代/跳转到后台用户中心的设备绑定页面。 |
| `/txsp/gv` 的确切业务语义 | 按 getvinfo 处理 | 原第三方只留下最终 URL `/txsp/gv`，6 个槽原位是 getvinfo 环境地址，故按 getvinfo 别名实现；若真机抓包证明它另有 query 形态，再据此调整。 |

## 3. 线上现状

- `https://v.vwo.ccwu.cc/txsp/*`：**404**（旧部署未含别名路由，需部署本提交后生效）。
- `https://qtv.dajingyu.cc.cd/txsp/*`：**502 Bad Gateway**（Cloudflare 到源站失败，域名尚未指到可用源站）。
  需要把 `qtv.dajingyu.cc.cd` 的源站/隧道指到本服务（可直接指向 media-service，别名路由已就绪；若仍经其他反代，反代需保留 `/txsp/` 前缀转发）。

## 4. 回归

```powershell
cd replica
python -m unittest test_official_prefix_routes -v
python -m unittest test_official_prefix_routes test_official_routes test_quality_4k_pipeline test_quality_7tier test_parse_quality test_gateway_platform test_profile_vip -q
```

`test_official_prefix_routes.py` 离线覆盖：`/txsp/getvinfo`（表单→XML、显式 4K defn 不被改写）、`/txsp/gv`、`/txsp/batchvinfo`、默认 `otype=xml`、`/txsp/definitionauth` 返回 501、未知路径 404、`/gv` 多种斜杠变体、`/tencent_video/*`、以及关闭 `TVK_OFFICIAL_OPEN` 时前缀路径同样返回 40102。
