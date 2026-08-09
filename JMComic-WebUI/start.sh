#!/bin/zsh
set -e

PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
WEBUI_DIR="$PROJECT_DIR/JMComic-WebUI"
PYTHON_BIN="${JM_WEBUI_PYTHON:-$PROJECT_DIR/JMComic-Crawler-Python/.venv/bin/python}"

if [[ ! -x "$PYTHON_BIN" ]]; then
  echo "找不到可用的 JM Python 环境：$PYTHON_BIN" >&2
  echo "可用 JM_WEBUI_PYTHON=/path/to/python 指定运行时。" >&2
  exit 2
fi

cd "$WEBUI_DIR"
exec "$PYTHON_BIN" -m backend.app
