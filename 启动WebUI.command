#!/bin/zsh
set -euo pipefail

project_dir="${0:A:h}"
webui_url="http://127.0.0.1:8765"

cd "$project_dir"

if /usr/bin/curl -fsS "$webui_url" >/dev/null 2>&1; then
  /usr/bin/open "$webui_url"
  exit 0
fi

(
  for attempt in {1..100}; do
    if /usr/bin/curl -fsS "$webui_url" >/dev/null 2>&1; then
      /usr/bin/open "$webui_url"
      exit 0
    fi
    /bin/sleep 0.1
  done
) &

exec "$project_dir/JMComic-WebUI/start.sh"
