#!/bin/zsh
set -euo pipefail

WEBUI_DIR="$(cd "$(dirname "$0")/.." && pwd)"
OLD_PID="${1:-}"
PORT="${JM_WEBUI_PORT:-8765}"
LOG_DIR="$WEBUI_DIR/data/logs"
LOG_FILE="$LOG_DIR/service-switch.log"
MAX_WAIT_SECONDS=30

if [[ ! "$OLD_PID" =~ '^[0-9]+$' ]]; then
  print -u2 "无效的旧服务 PID" >> "$LOG_FILE"
  exit 2
fi

for ((SECOND = 0; SECOND < MAX_WAIT_SECONDS; SECOND++)); do
  if ! /bin/kill -0 "$OLD_PID" 2>/dev/null && ! /usr/sbin/lsof -nP -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1; then
    print -r -- "$(/bin/date '+%Y-%m-%d %H:%M:%S') [local-restart] 旧服务已退出，正在启动本机模式" >> "$LOG_FILE"
    exec "$WEBUI_DIR/start.sh"
  fi
  /bin/sleep 1
done

print -r -- "$(/bin/date '+%Y-%m-%d %H:%M:%S') [local-restart] 等待旧服务超时，未启动第二实例" >> "$LOG_FILE"
exit 3
