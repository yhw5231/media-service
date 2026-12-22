## Linux 服务器部署（推荐）

### 1. 安装 Docker 与 Compose

以下命令适用于 Ubuntu / Debian。其他发行版请按 [Docker Engine 官方安装指南](https://docs.docker.com/engine/install/)安装 Docker Engine 和 Compose 插件。

```bash
sudo apt-get update
sudo apt-get install -y git ca-certificates curl
curl -fsSL https://get.docker.com -o /tmp/get-docker.sh
sudo sh /tmp/get-docker.sh
sudo systemctl enable --now docker
sudo docker compose version  # 根目录 Compose 入口要求 2.20.0+
```

### 2. 获取项目并配置

```bash
git clone https://github.com/yhw5231/media-service.git
cd media-service
cp replica/.env.example replica/.env
nano replica/.env
```

至少修改 `TVK_PUBLIC_BASE` 和 `TVK_ADMIN_PASS`：前者填写手机/用户能访问到的服务地址（例如 `http://服务器公网IP:18710`，或配置好的 HTTPS 域名），后者设置强管理员密码。编辑器可用 `nano` 或 `vi`。

如启用了 UFW 且需要从公网直连服务，可放行应用端口：

```bash
sudo ufw allow 18710/tcp
```

只有需要专属上游转发程序直接连接服务器时才需另外考虑 18711 端口；普通管理后台和 API 访问使用 18710。若使用反向代理或云防火墙，请按实际入口配置规则。

### 3. 构建并启动

在仓库根目录执行：

```bash
sudo docker compose up -d --build
sudo docker compose ps
curl -fsS http://127.0.0.1:18710/api/health
```

健康接口返回 `code: 0` 即表示服务已启动。管理后台地址为 `http://服务器地址:18710/`，接口文档为 `/docs`。首次启动后请先在后台完成账号池等初始化配置。

后台侧栏、顶栏和概览显示的“版本”是当前运行代码的 **GitHub 提交号**（Compose 只读挂载仓库 `.git` 自动读取，无 `.git` 时可用 `TVK_CODE_VERSION` 注入）。模拟的App 版本是另一项参数，在「系统设置 → 应用版本」中修改或恢复默认值，用于 cKey、取流、登录等协议参数，详见 [代码版本与应用版本分离](docs/59_代码版本与应用版本分离.md)。

### 4. Linux 后台运行与开机启动

`docker compose up -d` 中的 `-d` 表示容器脱离当前终端在后台运行；退出 SSH 或关闭终端不会停止服务。Compose 服务已设置 `restart: unless-stopped`，并且上面已启用 Docker systemd 服务，因此机器重启后容器会自动启动（前提是没有手动停止/删除容器）。不需要额外用 `nohup` 或另写 systemd 应用服务。

```bash
# 查看容器状态
sudo docker compose ps

# 实时查看最近日志；Ctrl+C 只退出日志查看，不会停止服务
sudo docker compose logs -f --tail 100 tvk-replica

# 重新启动
sudo docker compose restart tvk-replica

# 停止服务（数据保留）
sudo docker compose down

# 再次启动
sudo docker compose up -d
```

部署数据保存在 `replica/data/`，容器重建不会删除它。拉取代码后在仓库根目录运行 `sudo docker compose up -d --build` 可更新并重建服务；首次部署前请先备份数据。

### 可选：不用 Docker，以 Python 在后台运行

生产环境优先使用上面的 Docker Compose（自带重启策略和开机恢复）。需要直接运行 Python 时，Ubuntu / Debian 可先准备 Python 与虚拟环境：

```bash
sudo apt-get update
sudo apt-get install -y python3 python3-venv python3-pip
cd /path/to/media-service/replica  # 替换为刚才克隆的实际路径
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
mkdir -p data
```

设置对外扫码地址及管理员凭据后，推荐用仓库自带的 tmux 管理脚本脱离终端运行：

```bash
# Ubuntu / Debian
sudo apt-get install -y tmux
# macOS 则执行：brew install tmux

# 回到项目根目录执行
bash deploy/tmux.sh start
bash deploy/tmux.sh status
bash deploy/tmux.sh logs -f
```

`start` 默认创建名为 `media-service` 的 tmux 会话，读取 `replica/.env`，并把日志写入
`replica/server.log`。用 `bash deploy/tmux.sh attach` 进入会话，按 `Ctrl-b d` 脱离而不停止；
`restart`、`stop` 分别重启和停止服务。可用 `--session`、`--env-file`、`--python`、`--log`
和 `--wait` 覆盖默认值。脚本会拒绝在 `tvk-replica` Docker 容器运行时启动裸 Python 服务，
避免 18710 端口冲突。

tmux 只负责 SSH 断开后的会话保留、附着和日志查看，不负责开机启动或异常自动重启；生产环境
仍优先使用上面的 Docker Compose，裸 Python 需要开机/故障恢复时请另行配置 systemd 或 launchd。

如果没有 tmux，也可以用下面的 `nohup` 备用方式（把示例地址和密码替换为自己的值）：

```bash
export TVK_HOST=0.0.0.0
export TVK_PORT=18710
export TVK_DB="$(pwd)/data/replica.db"
export TVK_PUBLIC_BASE="http://YOUR_SERVER_IP:18710"
export TVK_ADMIN_USER=admin
read -r -s -p '管理员密码: ' TVK_ADMIN_PASS; echo
export TVK_ADMIN_PASS

nohup .venv/bin/python run.py --no-browser > server.log 2>&1 < /dev/null &
echo $! > server.pid
curl -fsS http://127.0.0.1:18710/api/health
```

`nohup` 方式下，SSH 断开或退出终端不会结束服务；日志写入 `replica/server.log`，数据库写入 `replica/data/replica.db`。查看日志可运行 `tail -f server.log`，停止进程可运行 `kill "$(cat server.pid)"`（在 `replica/` 目录下执行）。此方式本身不负责异常重启或系统重启后自动启动；需要这些能力时使用 Docker Compose，或自行配置 systemd。若此前已启动 Docker 容器，请先停止它，避免 18710 端口冲突。tmux 脚本的完整命令和参数见 [deploy/README.md](deploy/README.md#3-tmux-后台运行可选非-docker)。

## Windows 部署

安装并启动 Docker Desktop（Docker Compose v2.20.0 或更新版本），在 PowerShell 执行：

```powershell
git clone https://github.com/yhw5231/media-service.git
cd media-service
Copy-Item replica\.env.example replica\.env
# 编辑 replica\.env：设置 TVK_PUBLIC_BASE 和强 TVK_ADMIN_PASS
docker compose up -d --build
docker compose ps
curl.exe http://127.0.0.1:18710/api/health
```

Docker Desktop 需保持运行。Windows 上同样使用 `docker compose logs -f --tail 100 tvk-replica` 查看日志，使用 `docker compose down` 停止服务；数据仍保存在 `replica/data/`。

## 其他常用操作

以下命令均在项目根目录运行：

| 操作 | Linux | Windows PowerShell |
|---|---|---|
| 查看日志 | `sudo docker compose logs -f --tail 100 tvk-replica` | `docker compose logs -f --tail 100 tvk-replica` |
| 更新并重建 | `sudo docker compose up -d --build` | `docker compose up -d --build` |
| 停止服务（保留数据） | `sudo docker compose down` | `docker compose down` |
| 备份前暂停容器 | `sudo docker compose stop tvk-replica` | `docker compose stop tvk-replica` |
| 备份后恢复运行 | `sudo docker compose start tvk-replica` | `docker compose start tvk-replica` |

部署脚本、仅更新脚本、脚本执行权限、端口和备份说明见 [deploy/README.md](deploy/README.md)。
