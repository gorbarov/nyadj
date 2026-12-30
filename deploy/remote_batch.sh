#!/usr/bin/env bash
set -euo pipefail
PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
SCRIPT_LOCAL="$1"
scp "${SCRIPT_LOCAL}" "grbrv:/tmp/nyadj_batch.py"
ssh grbrv "sudo -u nyadj NYADJ_DATA_DIR=/var/lib/nyadj /opt/nyadj/venv/bin/python /tmp/nyadj_batch.py && rm -f /tmp/nyadj_batch.py"
