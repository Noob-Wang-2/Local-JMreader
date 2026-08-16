#!/bin/zsh
set -euo pipefail

project_dir="${0:A:h}"
port="${JM_WEBUI_PORT:-8765}"
webui_url="http://127.0.0.1:$port"

cd "$project_dir"

if /usr/bin/curl -fsS "$webui_url/api/auth/status" 2>/dev/null | /usr/bin/grep -q 'authenticated'; then
  /usr/bin/open "$webui_url"
  exit 0
fi

(
  for attempt in {1..100}; do
    if /usr/bin/curl -fsS "$webui_url/api/auth/status" 2>/dev/null | /usr/bin/grep -q 'authenticated'; then
      /usr/bin/open "$webui_url"
      exit 0
    fi
    /bin/sleep 0.1
  done
) &

exec "$project_dir/JMComic-WebUI/start.sh"
