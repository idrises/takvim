#!/usr/bin/env bash
set -euo pipefail

# One-command deploy for Flutter web output to the live server.
# You can override defaults with environment variables:
#   REMOTE_HOST, REMOTE_WEB_ROOT, API_BASE_URL, FLUTTER_BIN

REMOTE_HOST="${REMOTE_HOST:-root@185.87.252.6}"
REMOTE_WEB_ROOT="${REMOTE_WEB_ROOT:-/home/plastik/takvim.plastikcerrahiportal.net}"
API_BASE_URL="${API_BASE_URL:-https://takvim-api.plastikcerrahiportal.net}"
FLUTTER_BIN="${FLUTTER_BIN:-flutter}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"

echo "[1/3] Building web (API_BASE_URL=${API_BASE_URL})"
cd "${PROJECT_DIR}"
"${FLUTTER_BIN}" build web --release --dart-define="API_BASE_URL=${API_BASE_URL}"

echo "[2/3] Syncing build/web -> ${REMOTE_HOST}:${REMOTE_WEB_ROOT}"
rsync -av --delete "${PROJECT_DIR}/build/web/" "${REMOTE_HOST}:${REMOTE_WEB_ROOT}/"

echo "[3/3] Fixing ownership on server"
ssh "${REMOTE_HOST}" "chown -R plastik:plastik '${REMOTE_WEB_ROOT}'"

echo "Done."
