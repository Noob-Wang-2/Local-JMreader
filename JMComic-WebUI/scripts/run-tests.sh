#!/bin/zsh
set -e
PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
ROOT_DIR="$(cd "$PROJECT_DIR/.." && pwd)"
cd "$PROJECT_DIR"
PYTHON_BIN="${JM_WEBUI_PYTHON:-$ROOT_DIR/JMComic-Crawler-Python/.venv/bin/python}"
"$PYTHON_BIN" -m unittest discover -s "$PROJECT_DIR/backend/tests" -p 'test_*.py' -v
"$PYTHON_BIN" -m unittest discover -s "$PROJECT_DIR/continuous_comic/tests" -p 'test_*.py' -v
NODE_BIN="${JM_WEBUI_NODE:-}"
if [[ -z "$NODE_BIN" || ! -x "$NODE_BIN" ]]; then
  NODE_BIN="$(command -v node || true)"
fi
if [[ -z "$NODE_BIN" || ! -x "$NODE_BIN" ]]; then
  codex_node="$HOME/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/bin/node"
  [[ -x "$codex_node" ]] && NODE_BIN="$codex_node"
fi
if [[ -z "$NODE_BIN" || ! -x "$NODE_BIN" ]]; then
  echo "找不到 Node.js，无法运行前端测试。" >&2
  exit 2
fi
while IFS= read -r -d '' javascript_file; do
  "$NODE_BIN" --check "$javascript_file"
done < <(find "$PROJECT_DIR/frontend" -type f \( -name '*.js' -o -name '*.mjs' \) -print0)
"$NODE_BIN" "$PROJECT_DIR/frontend/tests/polling.test.mjs"
for shell_file in "$PROJECT_DIR/start.sh" "$PROJECT_DIR/start-lan.sh" "$PROJECT_DIR/scripts/restart-as-lan.sh" "$PROJECT_DIR/scripts/restart-as-local.sh" "$ROOT_DIR/启动WebUI.command" "$ROOT_DIR/jm"; do
  zsh -n "$shell_file"
done
