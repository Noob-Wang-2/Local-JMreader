#!/bin/zsh
set -euo pipefail

WEBUI_DIR="$(cd "$(dirname "$0")/.." && pwd)"
OLD_PID="${1:-}"
PORT="${JM_WEBUI_PORT:-8765}"
LOG_DIR="$WEBUI_DIR/data/logs"
LOG_FILE="$LOG_DIR/lan-service.log"
MAX_WAIT_SECONDS=30

mkdir -p "$LOG_DIR"

log_message() {
  print -r -- "$(/bin/date '+%Y-%m-%d %H:%M:%S') [lan-restart] $1" >> "$LOG_FILE"
}

if [[ ! "$OLD_PID" =~ '^[0-9]+$' ]]; then
  log_message "拒绝无效的旧服务 PID"
  exit 2
fi

for ((SECOND = 0; SECOND < MAX_WAIT_SECONDS; SECOND++)); do
  if ! /bin/kill -0 "$OLD_PID" 2>/dev/null && ! /usr/sbin/lsof -nP -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1; then
    log_message "旧服务已退出，端口 $PORT 已释放，正在启动局域网模式"
    exec "$WEBUI_DIR/start-lan.sh" --launch-agent
  fi
  /bin/sleep 1
done

log_message "等待旧 PID $OLD_PID 退出或端口 $PORT 释放超时，未启动第二实例"
exit 3
