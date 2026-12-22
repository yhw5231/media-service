#!/usr/bin/env bash
# 一键部署（Linux / macOS）—— 应用容器自身端口直连
#
#   ./deploy/deploy.sh              # 构建 + 启动 + 等健康
#   ./deploy/deploy.sh --no-build   # 只重启
set -euo pipefail

FLAG="${1:-}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPLICA="$ROOT/replica"
COMPOSE="docker-compose.yml"
ENV_PATH="$REPLICA/.env"

env_get() { # env_get KEY DEFAULT
  local key="$1" def="${2:-}"
  if [ -f "$ENV_PATH" ]; then
    local value
    value="$(grep -E "^${key}=" "$ENV_PATH" | tail -1 | cut -d= -f2- | tr -d '"'"'" | xargs || true)"
    [ -n "$value" ] && { echo "$value"; return; }
  fi
  echo "$def"
}

echo "== 腾讯视频接口复刻服务 · 部署 =="
echo "   仓库目录 : $ROOT"

# 1) 前置检查
docker version --format '{{.Server.Version}}' >/dev/null 2>&1 || { echo "Docker 未运行或未安装" >&2; exit 1; }
docker compose version >/dev/null 2>&1 || { echo "缺少 Docker Compose v2" >&2; exit 1; }

# 2) 配置
if [ ! -f "$ENV_PATH" ]; then
  cp "$REPLICA/.env.example" "$ENV_PATH"
  echo
  echo "已生成配置：$ENV_PATH"
  echo "  ⚠ 请先编辑 TVK_PUBLIC_BASE / TVK_ADMIN_USER / TVK_ADMIN_PASS，再重新执行本脚本"
  echo
fi
PORT="$(env_get TVK_HOST_PORT 18710)"
PUBLIC_BASE="$(env_get TVK_PUBLIC_BASE "http://localhost:$PORT")"
echo "   对外端口 : $PORT"
echo "   扫码地址 : $PUBLIC_BASE"

# 3) 构建并启动
echo && echo "== 启动容器 =="
cd "$REPLICA"
if [ "$FLAG" = "--no-build" ]; then
  docker compose --env-file "$ENV_PATH" -f "$COMPOSE" up -d
else
  docker compose --env-file "$ENV_PATH" -f "$COMPOSE" up -d --build
fi

# 4) 等健康
echo && echo "== 等待健康检查 =="
for _ in $(seq 1 40); do
  status="$(docker inspect tvk-replica --format '{{.State.Health.Status}}' 2>/dev/null || echo unknown)"
  case "$status" in
    healthy)
      echo "   容器状态：healthy"
      echo && echo "== 部署完成 =="
      echo "   管理后台 : $PUBLIC_BASE/"
      echo "   本机自检 : http://127.0.0.1:$PORT/api/health"
      echo "   真实 IP  : http://127.0.0.1:$PORT/api/client-ip"
      exit 0 ;;
    unhealthy)
      echo "   容器状态：unhealthy" >&2
      echo "   排查：docker compose -f replica/$COMPOSE logs --tail 80 tvk-replica" >&2
      exit 1 ;;
  esac
  sleep 3
done
echo "   等待超时" >&2
docker compose -f "$COMPOSE" logs --tail 80 tvk-replica >&2 || true
exit 1
