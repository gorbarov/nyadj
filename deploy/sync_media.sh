#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"

echo ">>> Syncing only missing MP3 media to grbrv..."
rsync -avz --ignore-existing --rsync-path="sudo rsync" --exclude='*.raw.*' --exclude='*.tmp.*' \
  "${PROJECT_DIR}/data/media/" "grbrv:/var/lib/nyadj/media/"

echo ">>> Syncing only missing lyrics to grbrv..."
rsync -avz --ignore-existing --rsync-path="sudo rsync" \
  "${PROJECT_DIR}/data/lyrics/" "grbrv:/var/lib/nyadj/lyrics/"

echo ">>> Uploading library.json..."
scp "${PROJECT_DIR}/data/library.json" "grbrv:/tmp/nyadj_library_sync.json"

echo ">>> Applying permissions & restarting service on grbrv..."
ssh grbrv 'sudo cp /tmp/nyadj_library_sync.json /var/lib/nyadj/library.json && \
  sudo chown -R nyadj:nyadj /var/lib/nyadj/media /var/lib/nyadj/lyrics /var/lib/nyadj/library.json && \
  rm -rf /tmp/nyadj_media_sync /tmp/nyadj_lyrics_sync /tmp/nyadj_library_sync.json && \
  sudo -u nyadj XDG_RUNTIME_DIR=/run/user/$(id -u nyadj) systemctl --user restart nyadj.service && \
  sleep 2 && curl -sf http://127.0.0.1:4061/api/state | python3 -c "import sys,json; d=json.load(sys.stdin); print(\"LIVE LIBRARY:\", d[\"library_count\"], \"MOODS:\", list(d[\"mood_presets\"].keys()))"'

echo ">>> Media sync complete!"
