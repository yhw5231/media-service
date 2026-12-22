# 63 · 客户端统一 `/txsp/` 前缀（根路径暂时保留）

2026-12-22。按新约定：自研 Flutter 客户端与官方改包端统一把后台 API 放在 `/txsp/` 前缀下；
**根路径 `<rest>` 与 `/txsp/<rest>` 等价、暂时同时保留**，后续可在确认旧客户端下线后移除根路径兼容。

## 1. 后台：中间件统一重写（`server/main.py`）

在 `log_requests`（内含 `access.guard`）之前新增最外层 HTTP 中间件 `client_prefix_rewrite`：

```
/txsp/<rest>   →   <rest>
```

- 覆盖**全部**路由：`/api/v1/app/*`（登录/注册/me/设备/兑换码/套餐/钱包/更新检查/历史记录同步 `/api/v1/app/history`、收藏 `/api/v1/app/favorites`）、
  `/api/v1/gateway/*`（取流/路由/批量）、`/api/health`、`/bind`、`/setup`、`/api/v1/parse/*`、`/admin/*`、`/static/*`、`/docs` 等，无需逐个复制路由。
- 中间件先规范化 `scope["path"]`/`raw_path`，再进入 `access.guard`、`pending.identity` 与日志，因此：
  - `/txsp/getvinfo`、`/txsp/batchvinfo`、`/txsp/gv`、`/txsp/getvbkey` 与根路径一样受官方设备授权闸门保护；
  - `/txsp/api/v1/gateway/vinfo` 等与根路径一样要求服务用户/设备授权，不能借前缀绕过；
  - 查询参数、表单/JSON body、请求头、gzip 等原样保留。
- 唯一例外：`/txsp/definitionauth` 不重写，仍由 `official.router` 的显式处理器返回 501（见 docs/62）。
- `/txsp` 与 `/txsp/` 重写为 `/`（管理后台首页）；未知路径在重写后正常 404。
- 旧根路径实现未删除、未改动行为：旧客户端、反代/探测脚本仍可用。

### 与 docs/62 显式别名的关系

docs/62 为手机/iOS/TV 改包端加了 `/txsp/getvinfo`、`/txsp/gv`、`/gv`、`/tencent_video/*` 等显式路由。
加入通用中间件后，`/txsp/getvinfo` 等先被重写为根 `/getvinfo`，由根处理器完成，结果一致；
`/gv`、`/gv/**`、`/tencent_video/*` 不在 `/txsp` 前缀内，仍走 docs/62 的显式路由。
`/txsp/definitionauth` 保留显式路由。

## 2. 客户端：Flutter 全部请求走 `/txsp/`

- `lib/services/session.dart`
  - 新增 `Session.apiPrefix = '/txsp'` 与 `Session.apiBase(String backend)`：在用户配置的后台地址后追加 `/txsp`，若地址已以 `/txsp` 结尾则不重复追加；保留反向代理子路径（如 `https://host/reverse` → `https://host/reverse/txsp`）。
  - `Session.endpoint(path)` 改为 `apiBase(backend) + path`。`request()`、`_publicRequest()`、`PlaybackResolver` 的 `/api/v1/gateway/vinfo`、账户/设备/兑换码、`History`/`Favorites` 的 `/api/v1/app/history|favorites`、`/api/v1/app/auth-config`、`/api/v1/app/update/check`、`/api/v1/app/match*` 等全部自动带前缀。
  - `createBrowserPairing()` 返回的授权页地址带上 API 基地址（`/txsp/bind`）。
- `lib/ui/settings.dart`：「检测连接」的健康检查改为 `${Session.apiBase(address)}/api/health`（即 `/txsp/api/health`）。
- `lib/services/backend_features.dart`：`BrowserPairing` 增加可选 `apiBase`，`url` 使用它拼接，兼容旧构造。
- 所有端（Android 手机/TV、Windows、Linux、iOS）共用同一套 Dart 代码，因此全部改为 `/txsp/` 请求。官方改包端本身已使用 `/txsp/`（手机）或各自兼容前缀（TV `/qyvide/`、iOS `/gv/`、PC `/qyvide/`）。

## 3. 验证

```powershell
# 后台
cd replica
python -m unittest test_txsp_client_prefix test_official_prefix_routes -v
python -m unittest test_txsp_client_prefix test_official_prefix_routes test_official_routes test_quality_4k_pipeline test_quality_7tier test_parse_quality test_gateway_platform test_profile_vip test_watch_history test_cache_quality -q

# 客户端
cd multi_client
tools\flutter_sdk\bin\flutter.bat analyze --no-pub
tools\flutter_sdk\bin\flutter.bat test --no-pub
```

- 后台新增 `test_txsp_client_prefix.py` 8 项：`/txsp/api/health` 与根一致、历史同步路由已重写、公共 API/更新检查、`/txsp/bind` 与 `/txsp/setup`、网关与官方取流前缀不得绕过授权、未知路径 404、`/txsp/definitionauth` 仍为 501、`/gv` 精确路径加入官方闸门。
- 后台相关回归 122 项通过（48 项需真实账号的跳过）。
- 客户端 `flutter analyze` 无问题；更新了 `session_test`/`backend_features_test`/`history_sync_test` 等对路径的断言，并新增「前缀为 `/txsp` 且不重复追加」用例。

## 4. 过渡与后续下线根路径

1. 先部署本后台版本（中间件同时接受 `/txsp/...` 与根路径），客户端升级到带 `/txsp` 前缀的版本即可工作。
2. 过渡期观察访问日志：根路径仍有旧版客户端/管理脚本访问时继续保留。
3. 后续确认旧客户端全部升级后，可在 `main.py` 下线根路径兼容（例如把中间件改为仅接受 `/txsp`，或为根路径返回 410/升级提示）。
   届时需同步调整反代健康检查、管理后台静态资源与外部脚本到 `/txsp/` 路径。
