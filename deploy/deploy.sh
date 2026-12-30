#!/usr/bin/env bash
# Deploy current project to https://ny.gorbarov.ru (GRBRV) without Docker.
set -euo pipefail

TAG="${1:-v$(date +%Y%m%d-%H%M)}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TMP_TGZ="/tmp/nyadj-${TAG}.tgz"

echo ">>> Packing release ${TAG}..."
COPYFILE_DISABLE=1 tar --no-xattrs \
  --exclude='.git' --exclude='.venv' --exclude='.venv_cal' --exclude='__pycache__' \
  --exclude='data/media' --exclude='data/lyrics' --exclude='data/library.json' \
  --exclude='data/runtime_state.json' --exclude='data/review_votes.json' \
  -czf "${TMP_TGZ}" -C "${ROOT}" .

echo ">>> Uploading to grbrv..."
scp -q "${TMP_TGZ}" "grbrv:/tmp/nyadj-${TAG}.tgz"
rm -f "${TMP_TGZ}"

echo ">>> Activating release ${TAG} on GRBRV..."
ssh grbrv "
set -euo pipefail
REL_DIR=/opt/nyadj/releases/${TAG}
mkdir -p \"\${REL_DIR}\"
tar -xzf \"/tmp/nyadj-${TAG}.tgz\" -C \"\${REL_DIR}\"
echo \"${TAG}\" > \"\${REL_DIR}/VERSION\"
touch \"\${REL_DIR}\"
rm -f \"/tmp/nyadj-${TAG}.tgz\"
chown -R nyadj:nyadj \"\${REL_DIR}\"
su - nyadj -c \"
  set -euo pipefail
  export XDG_RUNTIME_DIR=/run/user/\\\$(id -u)
  /opt/nyadj/venv/bin/pip install -q -r /opt/nyadj/releases/${TAG}/requirements.txt
  ln -sfn /opt/nyadj/releases/${TAG} /opt/nyadj/current
  cp /opt/nyadj/current/deploy/nyadj.service ~/.config/systemd/user/nyadj.service
  systemctl --user daemon-reload
  systemctl --user enable nyadj.service
  systemctl --user restart nyadj.service
\"
cp /opt/nyadj/current/deploy/ny.gorbarov.ru.conf /tmp/ny_check.conf
# Keep SSL certbot lines intact; only ensure streaming location exists if needed
rm -f /tmp/ny_check.conf
sleep 2
curl -fsS http://127.0.0.1:4061/api/state >/dev/null
ls -1dt /opt/nyadj/releases/* | tail -n +6 | xargs -r rm -rf
echo '>>> Local check OK!'
"

echo ">>> Public HTTPS check..."
curl -fsS https://ny.gorbarov.ru/api/state | head -c 240
echo ""
echo ">>> Deployed ${TAG} -> https://ny.gorbarov.ru"
