#!/usr/bin/env bash
# 使用 tmux 管理非 Docker 方式运行的 Python 服务（Linux / macOS）。
#
#   bash deploy/tmux.sh start       # 创建后台会话并启动 replica/run.py
#   bash deploy/tmux.sh status      # 查看会话与 HTTP 健康状态
#   bash deploy/tmux.sh logs -f     # 跟随 replica/server.log
#   bash deploy/tmux.sh attach      # 进入 tmux 会话
#   bash deploy/tmux.sh restart
#   bash deploy/tmux.sh stop
#
# 生产环境仍推荐 Docker Compose。tmux 只负责让裸 Python 进程脱离 SSH，
# 不负责开机启动或异常自动重启；需要这两项能力时请使用 systemd/launchd。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPLICA="$ROOT/replica"
STATE_BASE="${XDG_STATE_HOME:-${HOME:-$ROOT}/.local/state}"
STATE_DIR="$STATE_BASE/media-service"
LOCK_DIR="$STATE_DIR/tmux.lock"
LOCK_HELD=0

COMMAND=""
ENV_FILE_OVERRIDE=""
SESSION_OVERRIDE=""
PYTHON_OVERRIDE=""
LOG_OVERRIDE=""
WAIT_OVERRIDE=""
TAIL_OVERRIDE=""
NO_WAIT=0
FOLLOW=0
ENV_KEYS=""

die() {
  echo "错误：$*" >&2
  exit 1
}

usage() {
  cat <<'EOF'
用法：bash deploy/tmux.sh <命令> [选项]

命令：
  start              在 tmux 后台会话中启动非 Docker Python 服务（幂等）
  stop               停止并删除 tmux 会话（不删除数据库和日志）
  restart            stop 后重新 start
  status             查看 tmux 会话和 /api/health 状态
  logs [-f]          查看最近日志；-f/--follow 持续跟随
  attach             进入 tmux 会话（Ctrl-b d 可脱离）
  help               显示本帮助

选项：
  --env-file PATH    使用指定 dotenv 文件（默认：replica/.env）
  --session NAME     覆盖会话名（默认：media-service）
  --python PATH      覆盖 Python 可执行文件（默认：replica/.venv/bin/python）
  --log PATH         覆盖日志文件；相对路径以 replica/ 为基准
  --wait SECONDS     start 等待健康检查的秒数（默认：30，0 表示不等待）
  --tail N           logs 显示最近 N 行（默认：100）
  --no-wait          start 创建会话后立即返回
  -f, --follow       logs 持续跟随日志

也可以通过环境变量配置：
  TVK_TMUX_SESSION、TVK_TMUX_ENV_FILE、TVK_TMUX_PYTHON、TVK_TMUX_LOG、
  TVK_TMUX_WAIT_SECONDS、TVK_TMUX_HEALTH_HOST、TVK_TMUX_HEALTH_URL、TVK_TMUX_LOG_LINES。

说明：
  若存在 replica/.env，脚本会自动读取其中的 TVK_* 配置，不会执行其中的命令。
  tmux 仅管理裸 Python 进程；已经运行 tvk-replica Docker 容器时，start 会拒绝
  启动以避免 18710 端口冲突。Docker Compose 部署不需要再套 tmux。
EOF
}

absolute_path() {
  case "$1" in
    /*) printf '%s\n' "$1" ;;
    *) printf '%s/%s\n' "$PWD" "$1" ;;
  esac
}

# 读取常见的 KEY=value dotenv 格式，不使用 source/eval，避免把配置内容当作命令执行。
load_env_file() {
  local path="$1" line key value
  while IFS= read -r line || [ -n "$line" ]; do
    # 去掉 UTF-8 BOM、首尾空白和 CRLF 的 CR。
    line="${line#$'\xef\xbb\xbf'}"
    line="${line#"${line%%[![:space:]]*}"}"
    line="${line%"${line##*[![:space:]]}"}"
    [ -z "$line" ] && continue
    case "$line" in
      \#*) continue ;;
    esac
    case "$line" in
      *=*) ;;
      *) continue ;;
    esac
    key="${line%%=*}"
    value="${line#*=}"
    if [[ ! "$key" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]]; then
      continue
    fi
    case "$key" in
      TVK_TMUX_*) continue ;;
      TVK_*|TZ) ;;
      *) continue ;;
    esac
    value="${value#"${value%%[![:space:]]*}"}"
    value="${value%"${value##*[![:space:]]}"}"
    case "$value" in
      \"*\") value="${value:1:${#value}-2}" ;;
      \'*\') value="${value:1:${#value}-2}" ;;
    esac
    export "$key=$value"
    case "$key" in
      TVK_TMUX_*) ;;
      TVK_*|TZ)
        case " $ENV_KEYS " in
          *" $key "*) ;;
          *) ENV_KEYS="${ENV_KEYS}${ENV_KEYS:+ }$key" ;;
        esac
        ;;
    esac
  done < "$path"
}

collect_runtime_env_keys() {
  local key
  # A tmux server may have been started before the current shell loaded .env;
  # explicitly copy application variables into the pane instead of relying on
  # tmux's inherited environment.  Do not copy the script's TVK_TMUX_* controls.
  for key in $(env | sed -n \
    -e 's/^\(TVK_[A-Za-z0-9_]*\)=.*/\1/p' \
    -e 's/^\(TZ\)=.*/\1/p'); do
    case "$key" in
      TVK_TMUX_*) continue ;;
    esac
    case " $ENV_KEYS " in
      *" $key "*) ;;
      *) ENV_KEYS="${ENV_KEYS}${ENV_KEYS:+ }$key" ;;
    esac
  done
}

acquire_lock() {
  mkdir -p "$STATE_DIR"
  chmod 700 "$STATE_DIR" 2>/dev/null || true
  if mkdir "$LOCK_DIR" 2>/dev/null; then
    printf '%s\n' "$$" > "$LOCK_DIR/pid"
    chmod 600 "$LOCK_DIR/pid" 2>/dev/null || true
    LOCK_HELD=1
    trap release_lock EXIT
    trap 'release_lock; exit 130' HUP INT TERM
    return 0
  fi

  local owner=""
  if [ -f "$LOCK_DIR/pid" ]; then
    owner="$(cat "$LOCK_DIR/pid" 2>/dev/null || true)"
  fi
  if [[ "$owner" =~ ^[0-9]+$ ]] && ! kill -0 "$owner" 2>/dev/null; then
    rm -rf "$LOCK_DIR"
    if mkdir "$LOCK_DIR" 2>/dev/null; then
      printf '%s\n' "$$" > "$LOCK_DIR/pid"
      chmod 600 "$LOCK_DIR/pid" 2>/dev/null || true
      LOCK_HELD=1
      trap release_lock EXIT
      trap 'release_lock; exit 130' HUP INT TERM
      return 0
    fi
  fi
  die "已有部署操作正在进行（锁：$LOCK_DIR）"
}

release_lock() {
  if [ "$LOCK_HELD" -eq 1 ]; then
    LOCK_HELD=0
    rm -rf "$LOCK_DIR"
  fi
}

# 先解析命令和 CLI 选项，再加载 dotenv，最后应用 CLI 覆盖值。
while [ "$#" -gt 0 ]; do
  case "$1" in
    start|stop|restart|status|logs|attach|help)
      [ -z "$COMMAND" ] || die "只能指定一个命令"
      COMMAND="$1"
      shift
      ;;
    --env-file)
      [ "$#" -ge 2 ] || die "--env-file 需要路径"
      ENV_FILE_OVERRIDE="$2"
      shift 2
      ;;
    --session)
      [ "$#" -ge 2 ] || die "--session 需要名称"
      SESSION_OVERRIDE="$2"
      shift 2
      ;;
    --python)
      [ "$#" -ge 2 ] || die "--python 需要路径"
      PYTHON_OVERRIDE="$2"
      shift 2
      ;;
    --log)
      [ "$#" -ge 2 ] || die "--log 需要路径"
      LOG_OVERRIDE="$2"
      shift 2
      ;;
    --wait)
      [ "$#" -ge 2 ] || die "--wait 需要秒数"
      WAIT_OVERRIDE="$2"
      shift 2
      ;;
    --tail)
      [ "$#" -ge 2 ] || die "--tail 需要行数"
      TAIL_OVERRIDE="$2"
      shift 2
      ;;
    --no-wait)
      NO_WAIT=1
      shift
      ;;
    -f|--follow)
      FOLLOW=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      die "未知参数：$1（使用 help 查看帮助）"
      ;;
  esac
done

COMMAND="${COMMAND:-help}"
if [ "$COMMAND" = "help" ]; then
  usage
  exit 0
fi

if [ "$FOLLOW" -eq 1 ] && [ "$COMMAND" != "logs" ]; then
  die "-f/--follow 只能用于 logs"
fi
if [ -n "$TAIL_OVERRIDE" ] && [ "$COMMAND" != "logs" ]; then
  die "--tail 只能用于 logs"
fi
if [ "$NO_WAIT" -eq 1 ] && [ "$COMMAND" != "start" ] && [ "$COMMAND" != "restart" ]; then
  die "--no-wait 只能用于 start 或 restart"
fi
if [ -n "$WAIT_OVERRIDE" ] && [ "$COMMAND" != "start" ] && [ "$COMMAND" != "restart" ]; then
  die "--wait 只能用于 start 或 restart"
fi

ENV_PATH="${ENV_FILE_OVERRIDE:-${TVK_TMUX_ENV_FILE:-$REPLICA/.env}}"
ENV_PATH="$(absolute_path "$ENV_PATH")"
if [ -f "$ENV_PATH" ]; then
  load_env_file "$ENV_PATH"
elif [ -n "$ENV_FILE_OVERRIDE" ] || [ -n "${TVK_TMUX_ENV_FILE:-}" ]; then
  die "指定的 dotenv 文件不存在：$ENV_PATH"
fi
collect_runtime_env_keys

SESSION="${SESSION_OVERRIDE:-${TVK_TMUX_SESSION:-media-service}}"
PYTHON="${PYTHON_OVERRIDE:-${TVK_TMUX_PYTHON:-$REPLICA/.venv/bin/python}}"
LOG_PATH="${LOG_OVERRIDE:-${TVK_TMUX_LOG:-$REPLICA/server.log}}"
WAIT_SECONDS="${WAIT_OVERRIDE:-${TVK_TMUX_WAIT_SECONDS:-30}}"
HEALTH_HOST="${TVK_TMUX_HEALTH_HOST:-127.0.0.1}"
PORT="${TVK_PORT:-18710}"
LOG_LINES="${TAIL_OVERRIDE:-${TVK_TMUX_LOG_LINES:-100}}"

case "$SESSION" in
  ''|*[!A-Za-z0-9_.-]*) die "会话名只能包含字母、数字、点、下划线和短横线：$SESSION" ;;
esac
[ "${#SESSION}" -le 64 ] || die "会话名不能超过 64 个字符"

[[ "$WAIT_SECONDS" =~ ^[0-9]+$ ]] || die "等待秒数必须是非负整数：$WAIT_SECONDS"
[[ "$PORT" =~ ^[0-9]+$ ]] || die "TVK_PORT 必须是端口数字：$PORT"
(( PORT >= 1 && PORT <= 65535 )) || die "TVK_PORT 超出范围：$PORT"
[[ "$LOG_LINES" =~ ^[0-9]+$ ]] || die "日志行数必须是非负整数：$LOG_LINES"

if [ -z "${TVK_TMUX_HEALTH_URL:-}" ]; then
  HEALTH_URL="http://${HEALTH_HOST}:${PORT}/api/health"
else
  HEALTH_URL="$TVK_TMUX_HEALTH_URL"
fi

case "$PYTHON" in
  */*) PYTHON="$(absolute_path "$PYTHON")" ;;
  *) PYTHON="$(command -v "$PYTHON" 2>/dev/null || printf '%s' "$PYTHON")" ;;
esac
case "$LOG_PATH" in
  /*) ;;
  *) LOG_PATH="$REPLICA/$LOG_PATH" ;;
esac

require_tmux() {
  command -v tmux >/dev/null 2>&1 || die "未找到 tmux。Ubuntu/Debian 可执行：sudo apt-get install tmux；macOS 可执行：brew install tmux"
}

require_python() {
  [ -x "$PYTHON" ] || die "找不到可执行的 Python：$PYTHON。请先在 replica/ 创建 .venv，或使用 --python 指定路径"
  [ -f "$REPLICA/run.py" ] || die "找不到 Python 入口：$REPLICA/run.py"
}

has_session() {
  tmux has-session -t "=$SESSION" >/dev/null 2>&1
}

owns_session() {
  local owner=""
  owner="$(tmux show-options -t "=$SESSION" -v @media_service_root 2>/dev/null || true)"
  [ "$owner" = "$ROOT" ]
}

require_owned_session() {
  has_session || die "tmux 会话不存在：$SESSION"
  owns_session || die "tmux 会话已存在但不属于本部署脚本：$SESSION；请换 --session 名称，绝不覆盖该会话"
}

check_docker_conflict() {
  local state=""
  if command -v docker >/dev/null 2>&1; then
    state="$(docker inspect tvk-replica --format '{{.State.Running}}' 2>/dev/null || true)"
    [ "$state" = "true" ] && die "Docker 容器 tvk-replica 正在运行；请先停止它，避免与裸 Python 服务争用端口"
  fi
  return 0
}

shell_quote() {
  # POSIX shell quoting; tmux uses the user's login shell to run pane commands.
  local value="$1"
  value="${value//\'/\'\\\'\'}"
  printf "'%s'" "$value"
}

write_runtime_env() {
  local path="$1" key value
  [ -n "$ENV_KEYS" ] || return 1
  umask 077
  path="${path}.env.$$"
  : > "$path"
  for key in $ENV_KEYS; do
    value="${!key}"
    printf 'export %s=%s\n' "$key" "$(shell_quote "$value")" >> "$path"
  done
  chmod 600 "$path" 2>/dev/null || true
  printf '%s\n' "$path"
}

health_check() {
  if command -v curl >/dev/null 2>&1; then
    curl -fsS --max-time 3 "$HEALTH_URL" >/dev/null 2>&1
    return $?
  fi
  if [ -x "$PYTHON" ]; then
    "$PYTHON" - "$HEALTH_URL" >/dev/null 2>&1 <<'PY'
import sys
import urllib.request

try:
    with urllib.request.urlopen(sys.argv[1], timeout=2) as response:
        raise SystemExit(0 if 200 <= response.status < 400 else 1)
except Exception:
    raise SystemExit(1)
PY
    return $?
  fi
  return 2
}

print_status() {
  if ! has_session; then
    echo "tmux 会话：已停止（$SESSION）"
    return 1
  fi
  if ! owns_session; then
    echo "tmux 会话：存在但不属于本部署脚本（$SESSION）" >&2
    return 2
  fi
  echo "tmux 会话：运行中（$SESSION）"
  local health_code=0
  if health_check; then
    echo "HTTP 健康：healthy（$HEALTH_URL）"
    return 0
  else
    health_code=$?
  fi
  if [ "$health_code" -eq 2 ]; then
    echo "HTTP 健康：未检查（缺少 curl，且 Python 不可用）"
    return 0
  fi
  echo "HTTP 健康：未响应（$HEALTH_URL）"
  return 1
}

show_recent_log() {
  if [ -f "$LOG_PATH" ]; then
    echo "--- 最近日志（$LOG_PATH） ---" >&2
    tail -n 80 "$LOG_PATH" >&2 || true
  fi
}

wait_for_health() {
  local deadline health_code
  deadline=$((SECONDS + WAIT_SECONDS))
  while :; do
    if health_check; then
      echo "HTTP 健康检查通过：$HEALTH_URL"
      return 0
    else
      health_code=$?
    fi
    if [ "$health_code" -eq 2 ]; then
      echo "未找到 curl，且 Python 健康检查不可用；已创建 tmux 会话，不等待健康检查" >&2
      return 0
    fi
    if ! has_session; then
      echo "服务进程已退出，tmux 会话不存在" >&2
      show_recent_log
      return 1
    fi
    [ "$SECONDS" -lt "$deadline" ] || break
    sleep 1
  done
  echo "等待健康检查超时（${WAIT_SECONDS}s）：$HEALTH_URL" >&2
  show_recent_log
  return 1
}

start_service() {
  require_tmux
  require_python
  check_docker_conflict
  if has_session; then
    owns_session || die "tmux 会话已存在但不属于本部署脚本：$SESSION；请换 --session 名称，绝不覆盖该会话"
    echo "tmux 会话已存在，不重复启动：$SESSION"
    print_status
    return $?
  fi

  umask 077
  mkdir -p "$(dirname "$LOG_PATH")"
  touch "$LOG_PATH"
  chmod 600 "$LOG_PATH" 2>/dev/null || true

  local python_q log_q command runtime_env runtime_q
  python_q="$(shell_quote "$PYTHON")"
  log_q="$(shell_quote "$LOG_PATH")"
  runtime_env=""
  mkdir -p "$STATE_DIR"
  chmod 700 "$STATE_DIR" 2>/dev/null || true
  if runtime_env="$(write_runtime_env "$STATE_DIR/tmux-runtime")"; then
    runtime_q="$(shell_quote "$runtime_env")"
    # Use a private, short-lived dotenv file so a pre-existing tmux server also
    # receives values from replica/.env without putting secrets in argv/history.
    command="set -a; . $runtime_q; set +a; rm -f $runtime_q; exec $python_q run.py --no-browser >> $log_q 2>&1"
  else
    command="exec $python_q run.py --no-browser >> $log_q 2>&1"
  fi
  if ! tmux new-session -d -s "$SESSION" -c "$REPLICA" "$command"; then
    [ -z "$runtime_env" ] || rm -f "$runtime_env"
    die "创建 tmux 会话失败：$SESSION"
  fi
  if ! tmux set-option -t "=$SESSION" @media_service_root "$ROOT" \
      || ! tmux set-option -t "=$SESSION" @media_service_kind "python"; then
    tmux kill-session -t "=$SESSION" >/dev/null 2>&1 || true
    [ -z "$runtime_env" ] || rm -f "$runtime_env"
    die "无法写入 tmux 会话归属标记：$SESSION"
  fi
  echo "已启动 tmux 会话：$SESSION"
  echo "日志文件：$LOG_PATH"
  if [ "$NO_WAIT" -eq 0 ] && [ "$WAIT_SECONDS" -gt 0 ]; then
    wait_for_health
  fi
}

stop_service() {
  require_tmux
  if ! has_session; then
    echo "tmux 会话不存在，视为已停止：$SESSION"
    return 0
  fi
  require_owned_session
  tmux kill-session -t "=$SESSION"
  echo "已停止 tmux 会话：$SESSION"
}

case "$COMMAND" in
  start)
    acquire_lock
    start_service
    ;;
  stop)
    acquire_lock
    stop_service
    ;;
  restart)
    acquire_lock
    stop_service
    start_service
    ;;
  status)
    require_tmux
    print_status
    ;;
  logs)
    if [ ! -f "$LOG_PATH" ]; then
      die "日志文件不存在：$LOG_PATH"
    fi
    if [ "$FOLLOW" -eq 1 ]; then
      exec tail -n "$LOG_LINES" -f "$LOG_PATH"
    fi
    exec tail -n "$LOG_LINES" "$LOG_PATH"
    ;;
  attach)
    require_tmux
    require_owned_session
    exec tmux attach-session -t "=$SESSION"
    ;;
  *)
    usage
    exit 1
    ;;
esac
