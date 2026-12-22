#!/usr/bin/env bash
# 强制更新（同步远程代码 + 重建 + 健康检查 + 失败自动回滚）—— Linux / macOS
#
#   bash deploy/update.sh               # 覆盖已跟踪文件的本地改动，重建
#   bash deploy/update.sh --skip-pull   # 仅重建，保留本地代码
#   bash deploy/update.sh --force       # 兼容旧用法，默认已强制更新
set -euo pipefail

# 先完整解析函数，再执行更新，避免同步覆盖本脚本时影响后续命令读取。
main() {
  local SKIP_PULL=0 ARG
  for ARG in "$@"; do
    case "$ARG" in
      --skip-pull) SKIP_PULL=1 ;;
      --force) ;;
      *) echo "未知参数：$ARG（支持 --skip-pull / --force）" >&2; exit 1 ;;
    esac
  done

  local ROOT REPLICA UPSTREAM
  ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
  REPLICA="$ROOT/replica"
  local COMPOSE="docker-compose.yml"
  local IMAGE_TAG="tvk-replica:9.04.80.32490"
  local ROLLBACK_TAG="tvk-replica:rollback"

  cd "$ROOT"
  if [ "$SKIP_PULL" -eq 0 ]; then
    echo "== 强制同步远程代码 =="
    if ! UPSTREAM="$(git rev-parse --symbolic-full-name '@{upstream}')"; then
      echo "当前分支未配置上游，请先配置跟踪的远程分支后重试" >&2
      exit 1
    fi
    git fetch --prune || {
      echo "git fetch 失败：请检查网络及仓库凭据（PAT / deploy key）" >&2
      exit 1
    }
    # 不执行 git clean，保留未跟踪的 .env、数据目录等部署文件。
    git reset --hard "$UPSTREAM" || {
      echo "强制同步失败，未开始部署，请检查远程分支及文件权限" >&2
      exit 1
    }
    echo "   当前版本：$(git log --oneline -1)"
  else
    echo "== 已跳过代码同步，仅重建当前工作区 =="
  fi

  echo && echo "== 记录回滚点 =="
  local HAS_ROLLBACK=0
  # 用「镜像名:标签」而不是 image ID：containerd/builder 缓存下 ID 重建后可能不可引用
  if docker image inspect "$IMAGE_TAG" >/dev/null 2>&1; then
    if docker tag "$IMAGE_TAG" "$ROLLBACK_TAG"; then
      HAS_ROLLBACK=1
      echo "   已保存：$ROLLBACK_TAG -> $IMAGE_TAG"
    fi
  fi

  echo && echo "== 重建镜像并启动 =="
  local DEPLOY_EXIT
  set +e
  bash "$ROOT/deploy/deploy.sh"
  DEPLOY_EXIT=$?
  set -e

  if [ "$DEPLOY_EXIT" -eq 0 ]; then
    echo && echo "== 更新完成 =="
    exit 0
  fi

  echo && echo "== 更新失败，尝试回滚 =="
  if [ "$HAS_ROLLBACK" -eq 0 ]; then
    echo "没有可用的回滚镜像，请手动排查" >&2
    exit 1
  fi

  docker tag "$ROLLBACK_TAG" "$IMAGE_TAG"
  cd "$REPLICA"
  docker compose -f "$COMPOSE" up -d --force-recreate --no-build
  echo "已回滚到上一个镜像并重启"
  exit 1
}

main "$@"
