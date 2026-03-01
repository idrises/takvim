#!/usr/bin/env bash
set -euo pipefail

# One-command live deploy:
# 1) Build Flutter web
# 2) Deploy web files
# 3) Deploy backend app files
# 4) Restart API service
# 5) Validate health and sync endpoint
#
# Usage:
#   ./scripts/deploy_live.sh
#
# Optional env overrides:
#   SSH_USER=root
#   SSH_HOST=185.87.252.6
#   SSH_PORT=22666
#   REMOTE_WEB_ROOT=/home/plastik/takvim.plastikcerrahiportal.net
#   REMOTE_BACKEND_APP_DIR=/home/plastik/takvim-api/backend/app
#   API_BASE_URL=https://takvim-api.plastikcerrahiportal.net
#   FLUTTER_BIN=flutter
#   SKIP_WEB=0
#   SKIP_BACKEND=0

SSH_USER="${SSH_USER:-root}"
SSH_HOST="${SSH_HOST:-185.87.252.6}"
SSH_PORT="${SSH_PORT:-22666}"
SSH_TARGET="${SSH_USER}@${SSH_HOST}"

REMOTE_WEB_ROOT="${REMOTE_WEB_ROOT:-/home/plastik/takvim.plastikcerrahiportal.net}"
REMOTE_BACKEND_APP_DIR="${REMOTE_BACKEND_APP_DIR:-/home/plastik/takvim-api/backend/app}"
REMOTE_API_HEALTH_URL="${REMOTE_API_HEALTH_URL:-http://127.0.0.1:8011/health}"
API_BASE_URL="${API_BASE_URL:-https://takvim-api.plastikcerrahiportal.net}"
FLUTTER_BIN="${FLUTTER_BIN:-flutter}"

SKIP_WEB="${SKIP_WEB:-0}"
SKIP_BACKEND="${SKIP_BACKEND:-0}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
MOBILE_DIR="${PROJECT_ROOT}/mobile"
BACKEND_APP_DIR="${PROJECT_ROOT}/backend/app"

echo "== Live Deploy =="
echo "Target: ${SSH_TARGET}:${SSH_PORT}"
echo "Web root: ${REMOTE_WEB_ROOT}"
echo "Backend app root: ${REMOTE_BACKEND_APP_DIR}"
echo

if [[ "${SKIP_WEB}" != "1" ]]; then
  echo "[1/6] Building Flutter web (API_BASE_URL=${API_BASE_URL})"
  cd "${MOBILE_DIR}"
  "${FLUTTER_BIN}" build web --release --dart-define="API_BASE_URL=${API_BASE_URL}"

  echo "[2/6] Deploying web build -> ${REMOTE_WEB_ROOT}"
  rsync -av --delete \
    -e "ssh -p ${SSH_PORT}" \
    "${MOBILE_DIR}/build/web/" \
    "${SSH_TARGET}:${REMOTE_WEB_ROOT}/"
else
  echo "[1-2/6] SKIP_WEB=1, web deploy skipped."
fi

if [[ "${SKIP_BACKEND}" != "1" ]]; then
  echo "[3/6] Deploying backend app -> ${REMOTE_BACKEND_APP_DIR}"
  rsync -av --delete \
    -e "ssh -p ${SSH_PORT}" \
    "${BACKEND_APP_DIR}/" \
    "${SSH_TARGET}:${REMOTE_BACKEND_APP_DIR}/"
else
  echo "[3/6] SKIP_BACKEND=1, backend deploy skipped."
fi

echo "[4/6] Fixing ownership + restarting API service"
ssh -p "${SSH_PORT}" "${SSH_TARGET}" "
  chown -R plastik:plastik '${REMOTE_WEB_ROOT}' '${REMOTE_BACKEND_APP_DIR}' &&
  systemctl restart takvim-api
"

echo "[5/6] Checking API health"
ssh -p "${SSH_PORT}" "${SSH_TARGET}" "
  curl -fsS '${REMOTE_API_HEALTH_URL}' >/tmp/takvim_api_health.json &&
  echo HEALTH_OK &&
  cat /tmp/takvim_api_health.json
"

echo "[6/6] Checking '/clinic/google-calendar/sync' endpoint in OpenAPI"
ssh -p "${SSH_PORT}" "${SSH_TARGET}" '
  curl -fsS http://127.0.0.1:8011/openapi.json | python3 - <<'"'"'PY'"'"'
import json, sys
d = json.load(sys.stdin)
paths = d.get("paths", {})
ok = "/clinic/google-calendar/sync" in paths
print("SYNC_ENDPOINT_OK" if ok else "SYNC_ENDPOINT_MISSING")
if not ok:
    raise SystemExit(1)
PY
'

echo
echo "Deploy finished successfully."
