#!/usr/bin/env bash
# run.sh — start the Llama RPC Farm web UI.
#
# - uses the project .venv (falls back to system python3)
# - frees port 8199 if a stale instance is bound
# - runs detached (setsid, nohup fallback on macOS) so it survives terminal close / logout
# - idempotent: safe to run repeatedly; it just (re)starts the app
#
# stop with:  fuser -k 8199/tcp   (or the dashboard's Restart button)

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Optional per-install environment (reverse-proxy security, gateway bind, ...)
if [ -f "$SCRIPT_DIR/config/runtime.env" ]; then
  set -a
  . "$SCRIPT_DIR/config/runtime.env"
  set +a
fi
PORT=8199
LOG=/tmp/llama-web.log

log() { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }

# Is the UI already answering? The app may serve HTTP or HTTPS; try /health
# (unauthenticated) first, then the shell page, over HTTPS and HTTP.
_ui_up() {
  curl -sk -m 2 "https://127.0.0.1:$PORT/health" 2>/dev/null | grep -q '"ok"' && return 0
  curl -s  -m 2 "http://127.0.0.1:$PORT/health"  2>/dev/null | grep -q '"ok"' && return 0
  curl -sk -m 2 "https://127.0.0.1:$PORT/" 2>/dev/null | grep -qi "llama-swap\|Llama RPC Farm" && return 0
  curl -s  -m 2 "http://127.0.0.1:$PORT/"  2>/dev/null | grep -qi "llama-swap\|Llama RPC Farm" && return 0
  return 1
}

# already running? report and exit
if _ui_up; then
  echo "Already running at https://127.0.0.1:$PORT (restart via dashboard or: fuser -k $PORT/tcp)"
  exit 0
fi

# venv python, then fall back to system python3
if [ -x "$SCRIPT_DIR/.venv/bin/python" ]; then
  PY="$SCRIPT_DIR/.venv/bin/python"
elif [ -x "$SCRIPT_DIR/.venv/Scripts/python.exe" ]; then
  PY="$SCRIPT_DIR/.venv/Scripts/python.exe"
else
  log "No .venv found — run ./install.sh first (falling back to system python3)"
  PY="$(command -v python3)"
fi

# free a stale port without pkill -f self-match issues
fuser -k "$PORT"/tcp >/dev/null 2>&1 || true
sleep 1

log "Starting web UI (python: $PY)"
# Rotate + APPEND so a crash's final output survives the next start (the old
# `>` truncated the log, losing the reason a process died).
if [ -f "$LOG" ] && [ "$(wc -c < "$LOG" 2>/dev/null || echo 0)" -gt 5242880 ]; then
  mv -f "$LOG" "$LOG.1" 2>/dev/null || true
fi
printf '\n=== %s start ===\n' "$(date -Is 2>/dev/null || date)" >> "$LOG"
# setsid (Linux) detaches from this terminal; macOS lacks it -> nohup+disown
if command -v setsid >/dev/null 2>&1; then
  setsid -f "$PY" "$SCRIPT_DIR/src/app.py" >> "$LOG" 2>&1
else
  nohup "$PY" "$SCRIPT_DIR/src/app.py" >> "$LOG" 2>&1 &
  disown
fi

# wait for it to come up (max ~15s)
for _ in $(seq 1 15); do
  sleep 1
  if _ui_up; then
    echo "Web UI running at https://127.0.0.1:$PORT"
    echo "Logs: $LOG"
    exit 0
  fi
done

echo "UI did not answer on :$PORT yet — check $LOG" >&2
tail -n 20 "$LOG" 2>/dev/null || true
exit 1
