#!/usr/bin/env bash
# 仅更新代码（强制同步远程代码 + 修复脚本执行权限；不构建、不重启、不自动部署）—— Linux / macOS
#
#   ./deploy/update.sh               # 覆盖已跟踪文件的本地改动并同步上游，不部署
#   ./deploy/update.sh --skip-pull   # 不联网，仅修复脚本执行权限并显示当前版本
#   ./deploy/update.sh --force       # 兼容旧用法，默认已强制更新
set -euo pipefail

usage() {
  cat <<'EOF'
用法：bash deploy/update.sh [--skip-pull] [--force]

默认从当前分支的上游执行 git fetch + git reset --hard，只更新代码，不自动部署。
--skip-pull   跳过网络同步，仅修复脚本执行权限并显示当前版本
--force       兼容旧用法；默认已是强制同步
EOF
}

# 先完整解析函数，再执行更新，避免同步覆盖本脚本时影响后续命令读取。
main() {
  local SKIP_PULL=0 ARG
  for ARG in "$@"; do
    case "$ARG" in
      --skip-pull) SKIP_PULL=1 ;;
      --force) ;;
      -h|--help) usage; exit 0 ;;
      *) echo "未知参数：$ARG（支持 --skip-pull / --force / --help）" >&2; exit 1 ;;
    esac
  done

  local ROOT
  ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
  cd "$ROOT"

  if [ "$SKIP_PULL" -eq 0 ]; then
    echo "== 同步远程代码（仅更新，不部署）=="
    local UPSTREAM BEFORE AFTER
    if ! UPSTREAM="$(git rev-parse --symbolic-full-name '@{upstream}')"; then
      echo "当前分支未配置上游，请先配置跟踪的远程分支后重试" >&2
      exit 1
    fi
    git fetch --prune || {
      echo "git fetch 失败：请检查网络及仓库凭据（PAT / deploy key）" >&2
      exit 1
    }
    BEFORE="$(git rev-parse HEAD)"
    # 不执行 git clean，保留未跟踪的 .env、数据目录等部署文件。
    git reset --hard "$UPSTREAM" || {
      echo "强制同步失败，请检查远程分支及文件权限" >&2
      exit 1
    }
    AFTER="$(git rev-parse HEAD)"
    if [ "$BEFORE" = "$AFTER" ]; then
      echo "   已是上游最新版本，无需更新"
    else
      echo "   代码已更新：${BEFORE:0:8} -> ${AFTER:0:8}"
    fi
  else
    echo "== 已跳过代码同步（仅修复权限，不部署）=="
  fi

  # Git 已跟踪 .sh 的可执行位；这里再显式 chmod，兼容 core.filemode=false、
  # 挂载盘或旧版本更新后工作区权限未随 reset 恢复的情况。
  local SCRIPTS=() SCRIPT
  shopt -s nullglob
  SCRIPTS=("$ROOT"/deploy/*.sh "$ROOT"/replica/relay_agent/*.sh)
  shopt -u nullglob
  for SCRIPT in "${SCRIPTS[@]}"; do
    chmod a+x "$SCRIPT" || {
      echo "恢复脚本执行权限失败：$SCRIPT" >&2
      exit 1
    }
  done
  echo "   已恢复脚本执行权限（deploy/*.sh、replica/relay_agent/*.sh）"
  echo "   当前版本：$(git log --oneline -1)"

  echo
  echo "== 代码更新完成（未自动部署）=="
  echo "需要上线时请另行执行部署命令："
  echo "   Docker Compose : bash deploy/deploy.sh"
  echo "   tmux 裸 Python : bash deploy/tmux.sh restart"
  echo "   Windows        : .\\deploy\\deploy.ps1"
}

main "$@"
