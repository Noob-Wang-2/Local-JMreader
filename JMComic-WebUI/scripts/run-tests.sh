#!/bin/zsh
set -e
PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
ROOT_DIR="$(cd "$PROJECT_DIR/.." && pwd)"
cd "$PROJECT_DIR"
PYTHON_BIN="${JM_WEBUI_PYTHON:-$ROOT_DIR/JMComic-Crawler-Python/.venv/bin/python}"
"$PYTHON_BIN" -m unittest discover -s "$PROJECT_DIR/backend/tests" -p 'test_*.py' -v
"$PYTHON_BIN" -m unittest discover -s "$PROJECT_DIR/continuous_comic/tests" -p 'test_*.py' -v
