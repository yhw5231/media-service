#!/usr/bin/env bash
# 部署包引导脚本（Linux / macOS）—— 克隆/更新仓库 + 调起部署
#
#   ./bootstrap.sh                 # 默认装到 ~/media-service
#   ./bootstrap.sh /opt/media-service # 自定义目录
set -euo pipefail

TARGET="${1:-$HOME/media-service}"
REPO_URL="${REPO_URL:-https://github.com/yhw5231/media-service.git}"

echo "== 环境检查 =="
command -v git >/dev/null || { echo "未安装 git" >&2; exit 1; }
docker version --format '{{.Server.Version}}' >/dev/null 2>&1 || { echo "Docker 未运行或未安装" >&2; exit 1; }
docker compose version >/dev/null 2>&1 || { echo "缺少 Docker Compose v2" >&2; exit 1; }
echo "   git / docker / compose 均可用"

echo && echo "== 获取仓库 =="
if [ -d "$TARGET/.git" ]; then
  cd "$TARGET" && git pull --ff-only
else
  git clone "$REPO_URL" "$TARGET"
fi

echo && echo "== 开始部署 =="
# 用 bash 显式调用：git clone 出来的 .sh 可能没有可执行位（Windows 上创建的文件）
exec bash "$TARGET/deploy/deploy.sh"
