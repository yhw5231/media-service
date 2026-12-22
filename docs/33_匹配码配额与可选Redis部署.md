# 33 · 匹配码绑定、解析配额、解析记录与可选 Redis

本次保留 SQLite 作为用户、设备、配额、解析记录的持久库，增加可选 Redis 解析缓存。**没有实现 PostgreSQL 数据后端，也没有将现有数据迁到 PostgreSQL。**

## 数据库选择

当前实现已使用 WAL 和缓存唯一索引。代码检查发现的额外开销是：所有读写曾共用进程锁、命中缓存要写命中次数、缓存统计曾读取全部结果 JSON。本次让普通查询使用独立连接，不再等待进程写锁；统计只读元数据。配额和设备绑定保留事务写锁，并用 BEGIN IMMEDIATE 覆盖跨进程并发。

没有生产流量或部署磁盘的压力测试数据，因此不能承诺某个并发上限。单实例可以先继续使用 SQLite；缓存流量大时可切 Redis。若后续部署多个应用实例或持久化写入持续出现等待，再评估 PostgreSQL 的完整 SQL 兼容与数据迁移。不要把 SQLite 文件放到多个容器共享的网络文件系统上作为扩容方案。

Redis 仅用于解析结果缓存，不作为配额或设备授权的真相来源。Redis 不可用时，本次请求视为缓存未命中并重新解析，额度仍正常扣减；管理页面显示连接错误。不读取旧 SQLite 缓存作为隐式备用，避免删除 Redis 缓存后又返回旧缓存。切换后端不复制缓存，允许自然再生。

## 初始化与部署

在 replica 目录运行：

~~~powershell
python deploy.py --dry-run
python deploy.py
~~~

第二条命令构建并启动 compose 服务，然后检查正在运行的容器。识别依据包括容器名、镜像名、暴露端口以及映射的标准宿主机端口；支持 PostgreSQL/PG、Redis/Valkey/KeyDB 名称或 5432、6379 端口。它把候选数据库容器接入应用的自定义 bridge 网络，并添加容器名别名。已连接的容器会跳过，重复执行不会重复接入。容器被重新创建后需要重新运行部署脚本。

默认网络由 Compose 创建并管理，不依赖固定项目名前缀。脚本先通过 compose 服务 ID 定位应用，再 inspect 实际网络。--dry-run 只读；如果应用还没创建，会列出候选容器。宿主机需要 Python、Docker Compose 及 Docker API 权限。应用容器不需要挂载 Docker socket。

**发现 PostgreSQL 容器只会接入网络，不会启用 PostgreSQL 存储。** 名称或端口匹配是候选发现，不代表该容器一定是数据库；dry-run 可先查看候选。

访问应用的 /setup，用现有管理员账号登录。可选择：

- SQLite：不需要外部服务。
- Redis：填写 redis:// 或 rediss:// URL，服务端先 PING，成功后持久化配置并立即生效。通过容器名和容器内部端口连接，不能使用宿主机映射端口或应用容器里的 localhost。

也可设置环境变量 TVK_REDIS_URL；环境变量优先，并禁用页面覆盖该配置。Redis URL 中密码的特殊字符需要 URL 编码。页面不回传完整连接 URL，日志脱敏密码、令牌、poll_token 和连接串。持久化连接串存于 service_settings，因此数据库备份也包含此配置。

后台首页和侧栏提供 /setup 与 /bind 入口。/setup 还包含用户配额编辑、立即重置本期用量及解析记录筛选/分页。用户创建表单也支持设置解析额度和重置规则。

## 用户配额

app_users 增加 parse_limit、parse_used、quota_reset、quota_period 四列，旧库启动时自动补列。

**新用户默认允许 3 台设备、每个自然日解析 300 次（parse_limit=300、quota_reset=daily）。** 已有用户已经保存的设备数、额度和重置规则保持不变；尚无配额字段的旧库自动补列时，初始额度为 300。管理员可在 /setup 或创建用户时调整。解析额度 0 表示禁止解析；设备数 max_devices 的 0 表示设备数不限。

| 规则 | 周期 | 下次重置 |
|---|---|---|
| daily | 自然日 | 次日 00:00 |
| weekly | ISO 自然周 | 下周一 00:00 |
| monthly | 自然月 | 下月 1 日 00:00 |

时间固定为 Asia/Shanghai（UTC+8），不依赖服务器时区。跨期后第一次读取或扣费时自动清零旧用量，效果等价于到期重置，不需要定时任务。余额不累计。管理员变更规则会开启新周期；调整同规则的额度不清零用量。立即重置接口清零本期用量，保留额度和规则。

每次解析扣一次，包括缓存命中、识别失败、上游报错。未授权请求不解析、不扣额。额度不足在解析之前返回 HTTP 429。批量请求按条数预留额度，余额不足整批拒绝；正常批量会逐条记录结果。网关的 ASGI 内部 getvinfo 调用不会重复扣费。路由决策、健康查询和绑定设备不扣解析额度。

管理员和管理端签发的 API Key 保留内部调试权限，不扣服务用户配额；API Key 自身已有的配额仍独立生效。生产客户端使用 app 用户令牌，不能把管理凭证下发到终端。

## 30 分钟匹配码绑定

1. 客户端携带稳定的 device_id / X-Device-Id 请求解析。未登录、令牌失效或设备未授权时，服务直接返回 HTTP 401、code=40102 和 match，不调用解析或上游。
2. match 包含随机 8 位匹配码 code、有效期 expires_at、设备标识 device_id，以及只供客户端保存的 poll_token。客户端展示匹配码，保存 poll_token。
3. 用户访问 /bind，登录有可用解析额度的账号，输入匹配码。服务检查用户有效、剩余额度、设备数上限及设备归属，在一个事务中完成绑定。绑定不扣解析次数；码只能绑定一次。
4. 客户端调用 POST /api/v1/app/match/poll，提交 code 和 poll_token。未绑定返回 state=pending；绑定后一次性领取 state=bound、token、device_id。随后使用 Authorization: Bearer app_… 和 X-Device-Id 解析。
5. 匹配码在创建后 1800 秒失效，过期需要重新获取。有效匹配码绑定后仍须在同一截止时间前领取令牌；已领取的会话遵循原有会话有效期。

也可调用 POST /api/v1/app/match 显式申请匹配码。继续请求时带上之前的 poll_token，可以复用尚未绑定且未过期的匹配码；不带则重新签发并废止该设备尚未绑定的旧码。缺少设备标识时服务生成 pending_ 开头的安装标识，客户端应保存并继续使用。

用户绑定只需匹配码，不需要看到 poll_token；仅凭设备 ID 或匹配码无法领取客户端会话。设备已属于其他用户时，需要先解绑，不会静默抢绑。客户端撤销或解绑后，旧令牌也无法继续为该设备解析。

旧版使用账号密码登录并传 device_id 的自动绑定路径保留，但同样要求有解析额度、满足设备数上限和设备归属检查。

## 解析记录

所有解析入口共享授权与扣额检查，包括 parse/link、clipboard、batch、gateway/vinfo、parse、batch，以及原始 getvinfo、batchvinfo、getvmind 和 play/vkey。不会通过原始播放接口绕过授权或配额。

parse_records 统一记录：用户 ID、用户名快照、设备 ID、API Key ID、入口、节目 VID/CID、剧集名称、解析出的地址链接、缓存标记、成功/失败、错误内容、扣次标记、耗时、时间。解析开始写 pending，完成后写最终状态；异常写异常类型与消息，网关失败保留上游尝试信息。剧集名称优先使用上游逐集返回的 `vi.ti`（解析接口为 `media.title`，网关为 `data.title`，官方 getvinfo/getinfo 为 `ti`），失败而上游未返回名称时按本地片库补充，无法获取时留空。

解析出的播放地址保存在 `parse_records.links_json`（JSON 数组，每项包含 `defn`/`label`/`url`），只留可用的完整地址并去重：`parse/*` 取 `playurls`/`qualities`，网关取 `data.urls`/`playurl`/`all_defns`，官方入口与 TV XML、`QZOutputJson` 从原始响应还原 `vl.vi` 的 `fn + fvkey`。旧库由 `init_db` 自动补列，历史记录默认为空数组。后台「解析记录」页展示剧集名称、解析出的地址链接（可复制/打开），并支持按剧集名称和链接搜索；`GET /admin/api/parse-records` 与 `GET /api/v1/parse/history` 的每条记录附带结构化 `links` 与纯地址 `urls`。

解析记录默认保留 **30 天**：按 `created_at` 清理超过保留期的记录。保留天数由系统设置 `parse_record_retention_days` 控制（默认 30，范围 1–3650，环境变量 `TVK_PARSE_RECORD_RETENTION_DAYS` 仅作默认值）；启动/升级、写入新解析记录、读取记录列表和修改该设置时都会触发清理，调小后立即删除超期记录。响应中的 `retention_days` 为当前生效值。

旧版 parse_tasks 仅在首次升级时导入统一记录，因为历史没有用户/设备字段，对应用户标为“历史用户未知”，不补扣额度。旧任务表保留，之后统一记录通过 parse_records 管理，不重复导入。

- GET /admin/api/parse-records：管理员分页筛选，可按 user_id、device_id、status、cache_hit、keyword 查询。
- GET /api/v1/parse/history：登录用户只能看自己的记录，管理员可看全部；匿名访问拒绝。
- PATCH /admin/api/app-users/{id}：parse_limit 与 quota_reset。
- POST /admin/api/app-users/{id}/quota-reset：立即清零本期用量。
- GET/POST /admin/api/storage：管理员查看/保存缓存配置。

## 验证

~~~powershell
python -m pip install -r requirements-dev.txt
python test_quota_pairing.py
python test_new_features.py
python selftest.py
~~~

三组脚本使用隔离 SQLite，不修改实际部署库。新增 21 个回归用例覆盖：未授权不解析、码过期/一次性领取/凭证检查、设备上限和归属、缓存命中扣额、失败记录、批量额度、并发扣减、跨周/月重置、历史可见性、Redis TTL 与故障行为、连接串脱敏、旧库升级以及 Docker 候选发现与幂等计划。Redis 用 fakeredis 验证缓存语义，不代表真实 Redis 网络验证。另有 44 项功能验收、72 项原有端到端自检。

当前环境无法访问 Docker API，真实容器网络接入未实测。初始化和绑定页完成只读浏览器检查；管理员浏览器登录被自动审批拒绝，登录后的 UI 交互尚未完成浏览器验收，接口流程已自动测试。
