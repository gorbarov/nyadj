#!/usr/bin/env bash
set -euo pipefail
PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
rsync -avz --update --rsync-path="sudo rsync" "grbrv:/var/lib/nyadj/media/" "${PROJECT_DIR}/data/media/"
rsync -avz --update --rsync-path="sudo rsync" "grbrv:/var/lib/nyadj/lyrics/" "${PROJECT_DIR}/data/lyrics/"
scp "grbrv:/var/lib/nyadj/library.json" "${PROJECT_DIR}/data/library.json"
