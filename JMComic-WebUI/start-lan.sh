#!/bin/zsh
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
WEBUI_DIR="$PROJECT_DIR/JMComic-WebUI"
PYTHON_BIN="${JM_WEBUI_PYTHON:-$PROJECT_DIR/JMComic-Crawler-Python/.venv/bin/python}"
PORT="${JM_WEBUI_PORT:-8765}"
LOG_DIR="$WEBUI_DIR/data/logs"
LAUNCH_AGENT_MODE="${1:-}"

if [[ ! -x "$PYTHON_BIN" ]]; then
  echo "找不到可用的 JM Python 环境：$PYTHON_BIN" >&2
  exit 2
fi

if /usr/sbin/lsof -nP -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1; then
  echo "端口 $PORT 已被占用；请先关闭已有服务，避免启动两个实例。" >&2
  exit 3
fi

LAN_INTERFACE="$(/sbin/route -n get default 2>/dev/null | /usr/bin/awk '/interface:/{print $2; exit}')"
LAN_IP="${JM_WEBUI_LAN_IP:-}"
if [[ -z "$LAN_IP" && -n "$LAN_INTERFACE" ]]; then
  LAN_IP="$(/usr/sbin/ipconfig getifaddr "$LAN_INTERFACE" 2>/dev/null || true)"
fi

is_private_ipv4() {
  local ADDRESS="$1"
  local FIRST SECOND REST
  IFS=. read -r FIRST SECOND REST <<< "$ADDRESS"
  [[ "$FIRST" == "10" || ("$FIRST" == "192" && "$SECOND" == "168") || ("$FIRST" == "172" && "$SECOND" -ge 16 && "$SECOND" -le 31) ]]
}

# VPN clients commonly make a utun interface the default route. In that case,
# fall back to an active physical en* interface with an RFC1918 address.
if [[ -n "$LAN_IP" ]] && ! is_private_ipv4 "$LAN_IP"; then
  LAN_IP=""
fi
if [[ -z "$LAN_IP" ]]; then
  for CANDIDATE_INTERFACE in en0 en1 en2 en3 en4 en5 en6 en7 en8 en9; do
    CANDIDATE_IP="$(/usr/sbin/ipconfig getifaddr "$CANDIDATE_INTERFACE" 2>/dev/null || true)"
    if [[ -n "$CANDIDATE_IP" ]] && is_private_ipv4 "$CANDIDATE_IP"; then
      LAN_INTERFACE="$CANDIDATE_INTERFACE"
      LAN_IP="$CANDIDATE_IP"
      break
    fi
  done
fi
if [[ -z "$LAN_IP" ]]; then
  echo "没有找到当前局域网 IPv4 地址。请连接家庭 Wi-Fi 后重试，或设置 JM_WEBUI_LAN_IP。" >&2
  exit 4
fi

if [[ -z "${JM_WEBUI_ALLOWED_NETWORKS:-}" ]]; then
  IFS=. read -r OCTET1 OCTET2 OCTET3 OCTET4 <<< "$LAN_IP"
  if [[ -z "$OCTET1" || -z "$OCTET2" || -z "$OCTET3" || -z "$OCTET4" ]]; then
    echo "无法从 $LAN_IP 推导家庭网段，请手动设置 JM_WEBUI_ALLOWED_NETWORKS。" >&2
    exit 5
  fi
  export JM_WEBUI_ALLOWED_NETWORKS="127.0.0.0/8,::1/128,$OCTET1.$OCTET2.$OCTET3.0/24"
fi

export JM_WEBUI_HOST="0.0.0.0"
export JM_WEBUI_PORT="$PORT"
export PYTHONUNBUFFERED=1
mkdir -p "$LOG_DIR"
chmod 700 "$WEBUI_DIR/data/auth" 2>/dev/null || true

# Keep ten previous service logs so a LaunchAgent cannot grow them forever.
LOG_FILE="$LOG_DIR/lan-service.log"
if [[ -f "$LOG_FILE" && $(/usr/bin/stat -f%z "$LOG_FILE") -ge 5242880 ]]; then
  for INDEX in {9..1}; do
    [[ -f "$LOG_FILE.$INDEX" ]] && /bin/mv -f "$LOG_FILE.$INDEX" "$LOG_FILE.$((INDEX + 1))"
  done
  /bin/mv -f "$LOG_FILE" "$LOG_FILE.1"
fi

echo "Mac 本机：http://127.0.0.1:$PORT"
echo "移动设备：http://$LAN_IP:$PORT"
echo "局域网接口：$LAN_INTERFACE"
echo "允许网段：$JM_WEBUI_ALLOWED_NETWORKS"
echo "请勿配置路由器端口转发或在公共 Wi-Fi 使用 HTTP 模式。"

cd "$WEBUI_DIR"
if [[ "$LAUNCH_AGENT_MODE" == "--launch-agent" ]]; then
  exec "$PYTHON_BIN" -m backend.app >> "$LOG_FILE" 2>&1
fi
"$PYTHON_BIN" -m backend.app 2>&1 | /usr/bin/tee -a "$LOG_FILE"
exit ${pipestatus[1]}
