#!/bin/zsh
set -euo pipefail

WEBUI_DIR="$(cd "$(dirname "$0")/.." && pwd)"
PLIST_DIR="$HOME/Library/LaunchAgents"
PLIST_PATH="$PLIST_DIR/local.jmcomic.webui.plist"
LABEL="local.jmcomic.webui"
USER_ID="$(/usr/bin/id -u)"

mkdir -p "$PLIST_DIR" "$WEBUI_DIR/data/logs"
if [[ -e "$PLIST_PATH" ]]; then
  /bin/cp -p "$PLIST_PATH" "$PLIST_PATH.backup"
fi

/usr/bin/python3 - "$PLIST_PATH" "$WEBUI_DIR" <<'PY'
import plistlib
import sys
from pathlib import Path

target = Path(sys.argv[1])
webui = Path(sys.argv[2])
payload = {
    "Label": "local.jmcomic.webui",
    "ProgramArguments": [str(webui / "start-lan.sh"), "--launch-agent"],
    "WorkingDirectory": str(webui),
    "RunAtLoad": True,
    "KeepAlive": {"SuccessfulExit": False},
    "ThrottleInterval": 15,
    "StandardOutPath": str(webui / "data/logs/launch-agent.out.log"),
    "StandardErrorPath": str(webui / "data/logs/launch-agent.err.log"),
}
target.write_bytes(plistlib.dumps(payload, fmt=plistlib.FMT_XML, sort_keys=True))
PY

/bin/chmod 600 "$PLIST_PATH"
/bin/launchctl bootout "gui/$USER_ID/$LABEL" >/dev/null 2>&1 || true
/bin/launchctl bootstrap "gui/$USER_ID" "$PLIST_PATH"
/bin/launchctl enable "gui/$USER_ID/$LABEL"
echo "已安装并启动登录项：$LABEL"
echo "日志目录：$WEBUI_DIR/data/logs"
