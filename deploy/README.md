# 部署包使用说明（支持 Git 强制更新）

本目录是**部署脚本包**：不复制源码，部署脚本负责"生成配置 + 重建容器 + 健康检查"。
`update.ps1` / `update.sh` 只通过 `git fetch` + `git reset --hard` 同步远程最新代码并修复脚本执行位，
**不会自动构建、重启或部署**；需要上线时再单独运行 `deploy.ps1` / `deploy.sh`。

```
deploy/
├── bootstrap.ps1   # 新机器入口：克隆仓库 → 交互生成 .env → 调起部署（Windows）
├── bootstrap.sh    # 同上（Linux / macOS）
├── deploy.ps1      # 部署/重部署（幂等）：构建镜像 + 起容器 + 等健康
├── deploy.sh       # 同上（Linux / macOS）
├── update.ps1      # 仅更新代码：fetch + reset → 修复脚本执行位；不自动部署
├── update.sh       # 同上（Linux / macOS）
├── tmux.sh          # 可选：非 Docker Python 服务的 tmux 后台运行/管理（Linux / macOS）
├── make-package.py # 打部署包（跨平台正确的 zip：`/` 分隔、LF、可执行位）
└── README.md       # 本文件
```

生成部署包：`python deploy/make-package.py`（输出 `build/media-service-deploy.zip`）。

> 仓库已用 Git 可执行位跟踪 `deploy/*.sh` 和 `relay_agent/*.sh`；`update.sh` / `update.ps1`
> 每次更新后还会重新确保该权限。若在特殊挂载盘仍遇到 `Permission denied`，可临时执行
> `chmod +x deploy/*.sh replica/relay_agent/*.sh`，或直接用 `bash deploy/deploy.sh`。

`tmux.sh` 只用于**不用 Docker 的裸 Python 运行方式**；它随完整仓库提供。Docker Compose 已经通过 `up -d`
和 `restart: unless-stopped` 在后台运行，生产部署不需要再套 tmux；Windows 原生环境也不支持
该脚本（WSL 属于 Linux 环境）。

**部署形态**：单个应用容器，直接用自身端口对外（默认宿主机 `18710` → 容器 `18710`），
不额外套 nginx。若前面已有宿主机 nginx / 云负载均衡，配 `TVK_TRUSTED_PROXIES` 即可还原真实 IP
（见 [docs/53](../docs/53_容器部署与反向代理真实IP.md)）。

---

## 1. 前置条件

| 项 | 要求 |
|---|---|
| Docker | 20.10+，Docker Desktop 需已启动 |
| Docker Compose | 2.20.0+（根目录入口使用 `include`；命令为 `docker compose`） |
| git | 任意版本（更新用） |
| tmux | 可选；仅裸 Python 运行方式需要（Ubuntu/Debian：`sudo apt-get install tmux`；macOS：`brew install tmux`） |
| 端口 | 默认 **18710**（改 `.env` 的 `TVK_PORT` / `TVK_HOST_PORT`） |
| 网络 | 首次构建需拉取 Python 依赖（镜像约 324 MB） |

---

## 2. 首次部署

### 方式 1：新机器，用引导脚本（推荐）

把本目录（或整个 `media-service-deploy.zip`）拷到目标机器，执行：

```powershell
# Windows
.\bootstrap.ps1                  # 默认装到 D:\media-service
.\bootstrap.ps1 -Target E:\media-service
```

```bash
# Linux / macOS
./bootstrap.sh                   # 默认装到 ~/media-service
./bootstrap.sh /opt/media-service
```

脚本会：检查 git/docker → `git clone` 到目标目录 → 交互询问**扫码地址 / 管理员账号密码**并写入
`replica/.env` → 构建镜像并启动 → 等健康检查通过。

> 私有仓库需要凭据，二选一：
> * `git config --global credential.helper store`，之后 clone/pull 时用 GitHub **PAT** 作为密码输一次；
> * 或在 GitHub 仓库 Settings → Deploy keys 添加只读部署密钥。

### 方式 2：已有仓库，直接部署

在项目根目录执行即可构建并启动：

```bash
docker compose up -d --build
```

没有 `.env` 时使用默认配置。需要自定义时，将 `replica/.env.example` 复制为 `replica/.env`
并编辑，再执行上面的命令。根目录的 Compose 入口复用 `replica/docker-compose.yml`，
自动读取 `replica/.env`，继续挂载 `replica/data/`；原来在 `replica/` 中运行 Compose 的方式仍可用。

如果需要脚本自动生成配置并等待健康检查：

```powershell
cd D:\NET\ai\media-service
Copy-Item replica\.env.example replica\.env      # 首次：改 TVK_PUBLIC_BASE 与管理员密码
.\deploy\deploy.ps1
```

```bash
./deploy/deploy.sh
```

`deploy.ps1` / `deploy.sh` 是**幂等**的：反复执行只会重建容器，`.env` 与数据卷不会被覆盖。

---

## 3. tmux 后台运行（可选：非 Docker）

如果服务器不使用 Docker、希望 SSH 断开后仍保留 Python 进程，可以用 `tmux.sh` 管理
`replica/run.py`。先按根目录 README 的步骤创建 `replica/.venv` 并安装依赖；若有自定义配置，
将 `replica/.env.example` 复制为 `replica/.env`。脚本会以安全的 `KEY=value` 方式读取 `.env`，
不会执行配置文件中的命令，也不会把管理员密码写入 tmux 命令行。

```bash
# Ubuntu / Debian
sudo apt-get install -y tmux

# macOS
brew install tmux

# 在项目根目录执行；默认会话名为 media-service，默认日志为 replica/server.log
bash deploy/tmux.sh start
bash deploy/tmux.sh status
bash deploy/tmux.sh logs -f

# Ctrl-b d 脱离但不停止；也可以直接进入/退出会话
bash deploy/tmux.sh attach

# 重启或停止（不会删除 replica/data/）
bash deploy/tmux.sh restart
bash deploy/tmux.sh stop
```

常用覆盖项：`--session NAME`、`--env-file PATH`、`--python PATH`、`--log PATH`、
`--wait SECONDS`、`--no-wait`、`--tail N`。也可设置 `TVK_TMUX_SESSION`、`TVK_TMUX_PYTHON`、
`TVK_TMUX_LOG` 等同名环境变量。`start` 会拒绝在 `tvk-replica` Docker 容器仍运行时启动，
以避免 18710 端口冲突；先执行 `docker compose down` 或停止容器，再选择一种运行方式。

tmux 负责会话脱离 SSH、附着和日志查看，但**不负责开机启动、崩溃自动重启或进程守护**。
需要这些能力时，生产环境请使用 Docker Compose；裸 Python 则应另行配置 systemd（Linux）
或 launchd（macOS）。

---

## 4. 更新（只同步代码，不自动部署）

```powershell
cd D:\NET\ai\media-service
.\deploy\update.ps1              # 强制同步远程代码，只更新，不部署
.\deploy\update.ps1 -SkipPull    # 不拉代码，仅确保脚本可执行位并显示版本
```

```bash
./deploy/update.sh               # Linux / macOS，默认只强制同步代码
./deploy/update.sh --skip-pull   # 不拉代码，仅修复脚本执行权限并显示版本
```

`update.ps1` / `update.sh` 做了什么：

1. 确认当前分支已配置跟踪的上游分支；
2. `git fetch --prune` 后执行 `git reset --hard '@{upstream}'`，将当前分支和已跟踪文件强制同步到上游版本。已跟踪文件的本地修改、删除、暂存改动和未推送提交会被覆盖；拉取失败时停止更新；
3. 恢复 `deploy/*.sh`、`replica/relay_agent/*.sh` 的可执行位；Unix 下会实际 `chmod a+x`，Windows 下会确保 Git 索引仍为 `100755`；
4. 输出更新前后提交号和当前版本后结束。**不会构建镜像、不会重启容器、不会自动部署，也不再自动回滚。**

脚本不执行 `git clean`，保留 `replica/.env`、`replica/data/` 等被 Git 忽略的部署配置和运行数据。`-SkipPull` / `--skip-pull` 跳过同步，只做权限修复和版本显示；`-Force` / `--force` 仍兼容，默认更新已是强制模式。

更新完成后需要另行部署：

```powershell
.\deploy\deploy.ps1                  # Docker Compose（Windows）
.\deploy\deploy.ps1 -NoBuild         # 仅重启当前镜像
```

```bash
bash deploy/deploy.sh                # Docker Compose（Linux / macOS）
bash deploy/deploy.sh --no-build     # 仅重启当前镜像
bash deploy/tmux.sh restart          # 裸 Python + tmux
```

手动等价操作（在仓库根目录执行）：

```powershell
git fetch --prune
git reset --hard '@{upstream}'
git update-index --chmod=+x -- deploy/bootstrap.sh deploy/deploy.sh deploy/tmux.sh deploy/update.sh replica/relay_agent/build.sh replica/relay_agent/start.sh
# 需要上线时再单独运行：.\deploy\deploy.ps1
```

---

## 5. 端口

| 变量 | 默认 | 说明 |
|---|---|---|
| `TVK_PORT` | 18710 | 容器内监听端口 |
| `TVK_HOST_PORT` | 18710 | 宿主机映射端口（对外访问用这个） |

改端口只改 `replica/.env`，然后在项目根目录重跑 `docker compose up -d --build` 或 `deploy.ps1`。先确认端口没被占用：

```powershell
netstat -ano | findstr :18710
```

---

## 6. 数据与备份

* 数据在 `replica/data/`（挂载到容器 `/data`，SQLite `replica.db`），**重建/更新不丢**。
* 备份（先停服保证一致）：

```powershell
docker compose stop tvk-replica
docker cp tvk-replica:/data/replica.db ".\backup\replica-$(Get-Date -Format yyyyMMdd-HHmmss).db"
docker compose start tvk-replica
```

* 恢复：停服 → 用备份覆盖 `replica\data\replica.db` → 起服。

---

## 7. 验证部署是否正常

```powershell
docker ps --filter name=tvk-replica                       # Up (healthy)
curl.exe http://127.0.0.1:18710/api/health                # {"code":0,"msg":"ok",...}
curl.exe http://127.0.0.1:18710/api/client-ip             # 直连模式 source=peer 即正常
```

管理后台：`http://<宿主机IP>:<端口>/`；接口文档 `/docs`；请求日志页有 **IP** 列。

---

## 8. 常见问题

| 现象 | 处理 |
|---|---|
| `git pull` 报 `Authentication failed` | 私有仓库凭据失效 → 重新配置 PAT / 部署密钥 |
| `git pull` 报 `Not possible to fast-forward` | 本地有提交或远程被改写 → `git fetch && git status` 后手工处理 |
| 旧版 `update.sh` 因 ` D docs/...` 拒绝更新 | 在仓库根目录手动执行上面的强制同步命令；新版默认强制同步且只更新代码，不部署 |
| 更新脚本提示当前分支未配置上游 | 用 `git branch --set-upstream-to=远程名/分支名` 配置跟踪分支后重试 |
| `port is already allocated` | 端口被占 → 改 `.env` 的 `TVK_HOST_PORT` |
| 容器 `unhealthy` | 在项目根目录运行 `docker compose logs --tail 80 tvk-replica`；缺原生资产时为 `degraded`（纯 Python 仍可用） |
| 更新后想回退代码 | `git reset --hard <更新前提交>`，再按需执行 `deploy.ps1` / `deploy.sh`；更新脚本不再自动保存镜像回滚点 |
| 想多套实例并存 | 必须换 compose 项目名：`docker compose -p tvk-test ...`，否则会命中同名容器 |

---

## 9. 与 docs/ 的关系

* 上游代理：后台只需密钥，并分别提供 Windows x64 图形 EXE 包、Linux x64 独立程序包，均无需安装 Python，密钥已预填。程序文件随仓库和镜像分发。Windows 支持开机登录自动运行及自动连接。已有 HTTPS 反代需新增 `/upstream-relay` → 18711。详细配置见 [docs/56](../docs/56_上游代理策略与专属云电脑转发.md)；部署压缩包内附 `upstream-relay.md` 和 `nginx-upstream-relay.conf`。

* 部署细节、真实 IP 原理、宿主机反代 / HTTPS、安全边界 → [docs/53](../docs/53_容器部署与反向代理真实IP.md)
* 部署自检与"缺原生资产必须报错" → [docs/31](../docs/31_部署自检与严格报错.md)
* 数据库初始化 / 可选 Redis → [docs/33](../docs/33_匹配码配额与可选Redis部署.md)
