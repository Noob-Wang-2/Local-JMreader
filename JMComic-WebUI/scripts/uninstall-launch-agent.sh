#!/bin/zsh
set -euo pipefail

LABEL="local.jmcomic.webui"
PLIST_PATH="$HOME/Library/LaunchAgents/$LABEL.plist"
USER_ID="$(/usr/bin/id -u)"

/bin/launchctl bootout "gui/$USER_ID/$LABEL" >/dev/null 2>&1 || true
if [[ -f "$PLIST_PATH" ]]; then
  /bin/mv "$PLIST_PATH" "$PLIST_PATH.disabled"
  echo "已停止登录项；原配置保留为：$PLIST_PATH.disabled"
else
  echo "未找到已安装的登录项。"
fi
