#!/usr/bin/env bash
set -euo pipefail

# Starts local backend + web servers in detached screen sessions.
#
# Usage:
#   ./scripts/start_local.sh
#   ./scripts/start_local.sh start
#   ./scripts/start_local.sh restart
#   ./scripts/start_local.sh stop
#   ./scripts/start_local.sh status
#
# Optional env overrides:
#   API_PORT=8000
#   WEB_PORT=49999
#   API_HOST=0.0.0.0
#   GOOGLE_CALENDAR_SERVICE_ACCOUNT_JSON_PATH=/abs/path/key.json
#   GOOGLE_CALENDAR_DEFAULT_CALENDAR_ID=...
#   GOOGLE_CALENDAR_TIMEZONE=Europe/Istanbul

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

BACKEND_DIR="${PROJECT_ROOT}/backend"
WEB_DIR="${PROJECT_ROOT}/mobile/build/web"

API_HOST="${API_HOST:-0.0.0.0}"
API_PORT="${API_PORT:-8000}"
WEB_PORT="${WEB_PORT:-49999}"

SESSION_BACKEND="takvim_backend"
SESSION_WEB="takvim_web"

LOG_BACKEND="/tmp/takvim-backend.log"
LOG_WEB="/tmp/takvim-web.log"

GOOGLE_CALENDAR_SERVICE_ACCOUNT_JSON_PATH="${GOOGLE_CALENDAR_SERVICE_ACCOUNT_JSON_PATH:-/Users/idrisbeyazkilinc/Downloads/takvim-488213-079fd758cd5e.json}"
GOOGLE_CALENDAR_DEFAULT_CALENDAR_ID="${GOOGLE_CALENDAR_DEFAULT_CALENDAR_ID:-83qlaqviquekf68l16cnaant68@group.calendar.google.com}"
GOOGLE_CALENDAR_TIMEZONE="${GOOGLE_CALENDAR_TIMEZONE:-Europe/Istanbul}"

require_cmd() {
  command -v "$1" >/dev/null 2>&1 || {
    echo "Missing command: $1"
    exit 1
  }
}

get_lan_ip() {
  local default_if
  default_if="$(route -n get default 2>/dev/null | awk '/interface:/{print $2}' | head -n1 || true)"
  if [[ -n "${default_if}" ]]; then
    ipconfig getifaddr "${default_if}" 2>/dev/null && return 0 || true
  fi
  ipconfig getifaddr en0 2>/dev/null || \
    ipconfig getifaddr en1 2>/dev/null || \
    ipconfig getifaddr en26 2>/dev/null || true
}

stop_sessions() {
  screen -S "${SESSION_BACKEND}" -X quit >/dev/null 2>&1 || true
  screen -S "${SESSION_WEB}" -X quit >/dev/null 2>&1 || true
}

start_sessions() {
  if [[ ! -f "${WEB_DIR}/index.html" ]]; then
    echo "Web build not found: ${WEB_DIR}/index.html"
    echo "Run: cd \"${PROJECT_ROOT}/mobile\" && flutter build web"
    exit 1
  fi

  screen -dmS "${SESSION_BACKEND}" bash -lc "
    cd \"${BACKEND_DIR}\" &&
    export GOOGLE_CALENDAR_SERVICE_ACCOUNT_JSON_PATH=\"${GOOGLE_CALENDAR_SERVICE_ACCOUNT_JSON_PATH}\" &&
    export GOOGLE_CALENDAR_DEFAULT_CALENDAR_ID=\"${GOOGLE_CALENDAR_DEFAULT_CALENDAR_ID}\" &&
    export GOOGLE_CALENDAR_TIMEZONE=\"${GOOGLE_CALENDAR_TIMEZONE}\" &&
    python3 -m uvicorn app.main:app --host \"${API_HOST}\" --port \"${API_PORT}\" >> \"${LOG_BACKEND}\" 2>&1
  "

  screen -dmS "${SESSION_WEB}" bash -lc "
    cd \"${WEB_DIR}\" &&
    python3 -m http.server \"${WEB_PORT}\" --bind 0.0.0.0 >> \"${LOG_WEB}\" 2>&1
  "
}

print_status() {
  local lan_ip
  lan_ip="$(get_lan_ip)"

  echo "=== Screen Sessions ==="
  screen -ls | grep -E "${SESSION_BACKEND}|${SESSION_WEB}" || true
  echo

  echo "=== Ports ==="
  lsof -nP -iTCP:"${API_PORT}" -sTCP:LISTEN || true
  lsof -nP -iTCP:"${WEB_PORT}" -sTCP:LISTEN || true
  echo

  echo "=== Health ==="
  curl -sS --max-time 4 "http://127.0.0.1:${API_PORT}/health" || true
  echo
  curl -I --max-time 4 "http://127.0.0.1:${WEB_PORT}" || true
  echo

  echo "=== URLs ==="
  echo "Web (local): http://127.0.0.1:${WEB_PORT}"
  echo "API (local): http://127.0.0.1:${API_PORT}"
  if [[ -n "${lan_ip}" ]]; then
    echo "Web (LAN):   http://${lan_ip}:${WEB_PORT}"
    echo "API (LAN):   http://${lan_ip}:${API_PORT}"
  fi
}

tail_logs() {
  echo "--- ${LOG_BACKEND} ---"
  tail -n 80 "${LOG_BACKEND}" || true
  echo "--- ${LOG_WEB} ---"
  tail -n 80 "${LOG_WEB}" || true
}

wait_ready_or_fail() {
  local retries=15
  local ok=0
  for _ in $(seq 1 "${retries}"); do
    if curl -fsS --max-time 2 "http://127.0.0.1:${API_PORT}/health" >/dev/null 2>&1 \
      && curl -fsS --max-time 2 "http://127.0.0.1:${WEB_PORT}" >/dev/null 2>&1; then
      ok=1
      break
    fi
    sleep 1
  done

  if [[ "${ok}" != "1" ]]; then
    echo "Local services did not become ready."
    tail_logs
    exit 1
  fi
}

main() {
  require_cmd screen
  require_cmd python3
  require_cmd curl
  require_cmd lsof

  local action="${1:-start}"

  case "${action}" in
    start)
      stop_sessions
      start_sessions
      wait_ready_or_fail
      print_status
      ;;
    restart)
      stop_sessions
      start_sessions
      wait_ready_or_fail
      print_status
      ;;
    stop)
      stop_sessions
      echo "Stopped: ${SESSION_BACKEND}, ${SESSION_WEB}"
      ;;
    status)
      print_status
      ;;
    *)
      echo "Unknown action: ${action}"
      echo "Usage: $0 [start|restart|stop|status]"
      exit 1
      ;;
  esac
}

main "${1:-start}"
