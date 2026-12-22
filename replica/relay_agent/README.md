# 专属上游转发程序（Windows / Linux）

本程序只主动连接服务器，不监听入站端口，不安装 HTTP/SOCKS/VPN 代理。
业务请求、账号与解析逻辑仍由服务器处理；程序执行 HTTP/HTTPS 请求及上游 WebSocket 会话。

## 使用

后台「系统设置 → 上游代理」选择「专属程序转发」，生成配对密钥并保存。后台只需配对密钥，节点自动识别。
后台提供独立的「下载 Windows x64 图形版」与「下载 Linux x64 版」按钮，两份程序包均包含运行依赖、当前后台访问域名（协议与端口）及配对密钥；已配置 `upstream_relay_url` / `TVK_UPSTREAM_RELAY_URL` 时优先使用专用地址。
Windows 包只含图形 EXE、配置与使用说明；Linux 包只含 Linux 可执行文件、启动脚本、配置、说明与 systemd 示例。
解压后再运行，不要直接在压缩包里双击 EXE。

- Windows 独立版：双击 `tvk-relay.exe` 自动连接并驻留系统托盘。左键托盘图标或右键选择「打开主界面」查看配置；需要修改时先断开再保存并连接。无需安装 Python。
- 「开机自动运行（登录 Windows 后）」和「启动后自动连接」默认勾选，第一次保存后生效。程序会在当前 Windows 用户登录后最小化启动并连接，不要求管理员权限。保持 EXE 目录不变；移动后重新保存设置以更新启动路径。
- 启动、最小化和关闭窗口（包括 Alt+F4）均隐藏到托盘，保持转发；只有托盘右键菜单「退出」会结束程序。托盘图标可能在隐藏图标区域内，再次双击 EXE 可打开已有界面。取消开机运行后点击「保存设置」移除自动启动。
- Windows 源程序：安装 Python 3.11+（含 Tkinter），双击 `start.bat`，打开同样的图形界面。首次自动安装依赖。
- Linux：独立版运行 `./tvk-relay`，或安装 Python 3.11+、venv/pip 后运行 `sh start.sh`。首次按提示输入服务器地址和密钥，自动保存，以后启动自动连接。修改时运行 `./tvk-relay --configure` 或 `.venv/bin/python agent.py --configure`。
- 独立版包含依赖，源程序安装依赖需要联网。
- 成功后窗口显示连接状态，后台「刷新节点状态」可查看在线状态。
- 一个程序可在「管理多个后台…」添加最多 16 个不同服务器；每个后台单独配对、使用独立节点 ID 与认证，连接/重连和转发任务彼此隔离。编辑后台列表前先断开连接；GUI 汇总显示各后台连接状态。
- 断线自动重连，等待间隔最多约 30 秒。Ctrl+C 退出。

地址只填 `tv.example.com` 或 `tv.example.com:443` 即可，默认使用 WSS/HTTPS 并自动添加 `/upstream-relay` 路径。
IP 地址也支持，但 TLS 证书必须对该 IP 有效；通常使用域名更方便。无 TLS 的独立监听端口可显式输入 `ws://IP:18711` 或 `http://IP:18711`；此时没有 TLS，但业务消息仍强制进行应用层加密。
也接受 `https://域名`、`wss://域名/upstream-relay` 等完整地址。不自动从加密连接降级为明文。
不需要云电脑开放 80/443 或其他入站端口。节点名称自动生成，兼容旧配置文件的 agent_id。
默认优先使用 WSS（始终验证服务器证书），WSS 失败不自动降级。下载程序默认生成 WSS 地址，即使后台网页通过 HTTP 访问也不会自动生成 WS；管理员明确配置的 `upstream_relay_url` 优先，仍可指定 WS。
服务器已有 HTTPS 反代到 18710 时，需另加 `/upstream-relay` → 18711 的 WebSocket 反代。
Nginx/宝塔/Docker 的完整修改步骤见项目 docs/56 或本独立包内「服务器反代说明.md」，后台设置页也可展开查看配置。

heartbeat_interval 默认 15 秒，同时发送应用心跳与 WebSocket Ping，需小于反代/CDN 的空闲超时。
max_connection_age 默认 0（关闭）；大于 0 时到期且无任务或上游 WebSocket 会话才定期重连。
Cloudflare 橙云支持 WebSocket，但空闲超时和边缘更新仍可能断线；程序会自动重连。
经过橙云使用服务器 443 的 WSS 入口，不要直接使用 18711；Nginx 超时配置及官方依据见 docs/56。
首次配对后，服务器为每个客户端生成独立认证密钥。客户端先写入可写目录的 `config.json`，再确认配对；成功后清除配置中的配对密钥。
认证保存在服务器数据库中（只保存哈希），重启仍有效。更换或清空后台配对密钥不影响已配对客户端在线、重连或自动启动；清空后暂停新配对。
后台节点列表可查看在线、离线和已撤销的客户端，并单独「撤销认证」以立即断开和拒绝后续连接。已撤销的客户端支持「删除记录」，删除后旧认证仍无效，须重新配对才能连接。
Windows 重新配对：断开后点击「重新配对」并输入当前配对密钥；Linux 运行 `--configure` 并输入配对密钥，已配对时直接回车则保留认证。
认证绑定服务器地址；改到其他地址需重新配对。每个后台独立保存认证和节点 ID；同一程序同时接入多个服务器时，各后台仍是独立客户端，不要把已配对配置复制给另一台云电脑。
升级时保留原配置，只替换可执行文件。旧版程序需要更新，旧配置 `token` 会自动作为首次配对密钥迁移；旧认证协议不再接受。

## 应用层加密（协议 v3）

程序与服务器使用 X25519 临时密钥交换、HKDF-SHA256 和 AES-256-GCM。首次使用配对密钥认证，后续使用每台设备独立的认证信息；设备 ID、双方随机数和临时公钥均参与会话密钥派生。每次重连重新生成会话密钥，两个方向使用不同的密钥和 nonce 前缀，每条消息使用递增序号，禁止重复、乱序或跨连接重放。
配对密钥和认证密钥不会作为明文认证字段发送；独立认证密钥的下发、配对确认、请求/响应、HTTP 头、Cookie、上游 WebSocket 数据、取消任务及应用心跳全部经过认证加密。收到明文、被篡改或无法通过认证的消息立即断开，绝不回退到旧明文协议。WebSocket Ping/Pong、连接元数据和公开握手不含业务内容，但不隐藏连接时间、设备 ID、消息长度或流量特征。
WSS 可在 Nginx/CDN 终止，但上述业务消息一直到转发程序和服务器应用进程中才解密；中间节点仅凭转发链路抓包无法读取业务明文。应用层加密不能防止已掌握配对/认证秘密的主动攻击、两端主机入侵或配置文件泄漏；下载包包含配对密钥，应通过受信任的渠道传递。数据库内认证密钥的 SHA-256 也参与握手认证，应按凭据保护。
服务端和 Windows/Linux 客户端必须一起升级到 v3；已有独立认证和数据库配对记录可以继续使用，无需重新配对。旧 v1/v2 客户端会被拒绝。

concurrency 为 1–64，默认 16。allowed_hosts 为空表示允许服务器指定任意 HTTP/WS 上游；
可填 `vv.video.qq.com`、`*.qq.com` 等限制目标域名，按实际登录、保活、QIMEI 等接口配置。
多后台配置可使用 `backends` 数组，每项包含 `name`、`server` 和 `pairing_key`，也可在配对后保留该项自动写入的 `agent_id`、`auth_key` 与 `auth_server`。示例见 config.example.json；旧版单后台顶层配置继续兼容。Linux 命令行 `--configure` 可逐项更新已有列表；首次创建多个后台也可直接编辑 JSON，或在 Windows GUI 中添加。
上游 DNS 在云电脑解析；上游看到云电脑的实际出网 IP（可能是共享 NAT 地址）。
服务器现有调用显式关闭上游 TLS 校验时，会将该选项传给程序；程序与服务器间 WSS 始终校验证书。

HTTP 请求/响应原始内容上限各 16 MiB，适合业务 API。客户端的视频 CDN 流量不在此转发链路中。
重定向由服务器 HTTP 客户端处理，Cookie 保存在服务器各自的业务会话中。
WebSocket 会话断开后由业务侧重新建立，不自动重放已发送消息。

## 打包为独立程序

在目标系统运行 build.bat（Windows）或 `sh build.sh`（Linux），构建产物默认写到源码目录之外的用户目录：
Windows 为 `%LOCALAPPDATA%\TVK Relay\build` 和 `%LOCALAPPDATA%\TVK Relay\releases`，Linux 为
`~/.cache/tvk-relay/build` 和 `~/.local/share/tvk-relay/releases`。可用 `TVK_RELAY_BUILD_DIR`、
`TVK_RELAY_RELEASES`（或兼容旧名称 `TVK_RELAY_RELEASE_DIR`）覆盖这些位置。源码目录只保留构建脚本和源码，
不管理 EXE、ZIP 等成品。后台从 `TVK_RELAY_RELEASES` 读取不含密钥的基础发行包；源码更新后只需在部署机重新生成/复制对应 ZIP，
不能把成品提交到 Git。
后台会检查源码版本、二进制 SHA-256 和平台格式，过期、缺失或损坏时返回错误，不改发源码。
Windows EXE 还会检查 GUI 子系统，命令行构建不能作为 Windows 图形版发布。
构建需 Python 与联网安装 PyInstaller；Windows、Linux 和不同 CPU 架构分别在对应环境构建。
Windows 使用无控制台窗口的图形界面构建；首次启动自动配置并保存 config.json，不再需要目标机器安装 Python。
Linux 将 tvk-relay.service 中路径及用户改为实际值后可注册 systemd 服务。
Windows 已内置当前用户登录自动启动。`--no-gui` 可使用已保存配置运行，适合已有任务计划或服务场景。

Linux x64 推荐使用构建容器以保持 glibc 2.31 基线。在仓库根目录执行：

```sh
docker build -f replica/relay_agent/Dockerfile.linux-build \
  --output type=local,dest=../tvk-relay-releases replica/relay_agent
```

Docker 服务默认从 `TVK_RELAY_RELEASES_DIR` 指定的仓库外目录只读挂载到 `/relay-releases`；
默认 Compose 路径与上面的容器构建输出目录相同。Windows 构建脚本或自定义目录生成的 ZIP
需复制到该目录后再启动服务。发行包目录不在 Git 管理的源码树内。

生成的 Linux 独立版支持 glibc 2.31+ 的 x86_64 系统（如 Debian 11+ / Ubuntu 20.04+），不支持 Alpine/musl 或 ARM64。
可用 `--build-arg PYTHON_IMAGE=镜像地址` 指定同一 Python 基础镜像的可用镜像源。

程序包内 config.json 包含配对密钥，配对后包含此客户端认证密钥，请只提供给自己的云电脑。
