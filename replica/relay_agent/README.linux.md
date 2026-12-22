# Linux x64 专属上游转发程序

适用于采用 glibc 2.31 或更新版本的 x86_64 Linux（如 Debian 11+、Ubuntu 20.04+）。
包含独立可执行程序，无需安装 Python；不适用于 ARM64 或 Alpine/musl。

1. 解压 ZIP，在解压目录运行 `sh start.sh`。
2. 后台下载的 `config.json` 已带当前访问域名（含协议、端口）和配对密钥，启动后自动连接。若服务端配置了专用转发地址，则使用专用地址。手动配置时运行 `./tvk-relay --configure`，回车保留已有设置。
3. 看到 Connected 表示已连接。以后启动直接使用保存的设置，断线自动重连。

首次连接下发客户端独立认证密钥，自动保存到 `config.json` 并清除配对密钥。后台更换或清空配对密钥不影响已有客户端。
重启和重连使用保存的认证，请保留此配置且保证程序目录可写。升级只替换可执行文件。
也可运行 `chmod +x tvk-relay && ./tvk-relay`。修改配置：`./tvk-relay --configure`，已配对时回车保留认证；输入配对密钥会建立新配对。
更换服务器地址需要重新配对，旧认证不会发送给新服务器。后台可单独撤销客户端。
地址只填 `tv.example.com` 默认使用 WSS/443，自动添加 `/upstream-relay`。
下载配置默认 WSS，WSS 失败不自动降级；仍可明确填写 `ws://IP:18711` 或 `http://IP:18711` 使用无 TLS 的独立监听。
双向业务消息始终使用 AES-256-GCM 加密，配对、认证、HTTP 头/Cookie、请求响应与扫码数据都受保护。会话密钥随设备及每次重连变化，拒绝篡改和重放。
本版使用加密协议 v3，服务端须一起升级，已有认证可以保留；旧版客户端不再接受。
服务器须将此路径反代到 18711，可与后台共用域名，也可使用专用域名。

此版本使用终端配置，不含 Windows 图形界面。Windows 请从后台下载 Windows x64 图形版。

需要开机运行时，将整个目录放到 `/opt/tvk-relay`，创建用于运行程序的 `tvk-relay` 用户，
并让该用户可读取和修改目录内的配置文件。将包内 `tvk-relay.service` 中用户与目录改为实际值后：

```sh
sudo cp tvk-relay.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now tvk-relay
sudo systemctl status tvk-relay
```

须先完成一次交互式配置并成功连接，再设置 systemd 服务。
`config.json` 含配对或认证密钥，请只提供给自己的云电脑，勿复制给其他客户端。
