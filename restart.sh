#!/usr/bin/env bash
# restart.sh — one entry point for restarting the farm.
#
#   ./restart.sh            # FULL: stop llama-swap + every farm-managed
#                           #       llama/RPC process on ALL machines, then
#                           #       restart the swap daemon and the web UI.
#   ./restart.sh --full     # same as above (explicit)
#   ./restart.sh --ui       # UI-ONLY: restart just the web app on :8199.
#                           #          Leaves llama-swap and loaded models
#                           #          (and their VRAM) untouched.
#
# `run.sh` remains start-if-not-running (it never restarts anything).
#
# Safe: pkill patterns cannot match this script. Port 8199 is freed with
# fuser and the old daemon is also killed by its `src/app.py` command line.

set -e
# Keep the web app responsive during PCA/layout work: OpenBLAS otherwise
# spawns dozens of threads and starves the event loop.
export OPENBLAS_NUM_THREADS="${OPENBLAS_NUM_THREADS:-1}"
export OMP_NUM_THREADS="${OMP_NUM_THREADS:-1}"
export MKL_NUM_THREADS="${MKL_NUM_THREADS:-1}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Optional per-install environment (reverse-proxy security, gateway bind, ...)
if [ -f "$SCRIPT_DIR/config/runtime.env" ]; then
  set -a
  . "$SCRIPT_DIR/config/runtime.env"
  set +a
fi
PORT=8199
LOG=/tmp/llama-web.log
_T0=$(date +%s)
CONFIG_DIR="$SCRIPT_DIR/config"
DIAG_DIR="${HOME}/.llama-rpc-farm"
mkdir -p "$CONFIG_DIR" "$DIAG_DIR" 2>/dev/null || true
export FARM_DIAG_DIR="$DIAG_DIR"
RLOG="$DIAG_DIR/restart.log"
_rlog() { printf '%s [restart] %s\n' "$(date -Is 2>/dev/null || date)" "$*" >> "$RLOG" 2>/dev/null || true; }
_rlog "invoked args=[$*] mode=${1:-full} caller=$(ps -o args= -p "$PPID" 2>/dev/null | head -c 300)"

# Debounce duplicate restarts (double-click, a second tab, or a retry during the
# ~1 min boot): a restart requested within this window is ignored, so it cannot
# kill the instance the first one just started. FARM_RESTART_FORCE=1 overrides.
RESTART_LOCK=/tmp/llama-web.restart.lock
RESTART_DEBOUNCE=${FARM_RESTART_DEBOUNCE:-120}
_now=$(date +%s)
if [ -f "$RESTART_LOCK" ]; then
  _last=$(cat "$RESTART_LOCK" 2>/dev/null || echo 0)
  case "$_last" in ''|*[!0-9]*) _last=0 ;; esac
  if [ $((_now - _last)) -lt "$RESTART_DEBOUNCE" ] && [ "${FARM_RESTART_FORCE:-0}" != "1" ]; then
    echo "Another restart began $((_now - _last))s ago; ignoring this duplicate (FARM_RESTART_FORCE=1 to force)."
    _rlog "debounced: last restart ${_now}s - ${_last}s = $((_now - _last))s ago"
    exit 0
  fi
fi
printf '%s\n' "$_now" > "$RESTART_LOCK" 2>/dev/null || true

# UI answering? Try /health then the shell page, over HTTPS and HTTP.
_ui_up() {
  curl -sk -m 2 "https://127.0.0.1:$PORT/health" 2>/dev/null | grep -q '"ok"' && return 0
  curl -s  -m 2 "http://127.0.0.1:$PORT/health"  2>/dev/null | grep -q '"ok"' && return 0
  curl -sk -m 2 "https://127.0.0.1:$PORT/" 2>/dev/null | grep -qi "llama-swap\|Llama RPC Farm" && return 0
  curl -s  -m 2 "http://127.0.0.1:$PORT/"  2>/dev/null | grep -qi "llama-swap\|Llama RPC Farm" && return 0
  return 1
}

_ui_base() {
  if curl -sk -m 2 "https://127.0.0.1:$PORT/health" 2>/dev/null | grep -q '"ok"'; then
    echo "https://127.0.0.1:$PORT"
  else
    echo "http://127.0.0.1:$PORT"
  fi
}

_ui_ready() {
  curl -sk -m 2 "https://127.0.0.1:$PORT/health" 2>/dev/null | grep -Eq '"ready"[[:space:]]*:[[:space:]]*true' && return 0
  curl -s  -m 2 "http://127.0.0.1:$PORT/health"  2>/dev/null | grep -Eq '"ready"[[:space:]]*:[[:space:]]*true' && return 0
  return 1
}

wait_ready() {
  local t0=$(date +%s) limit=${FARM_RESTART_WAIT:-180} last=""
  while :; do
    if _ui_ready; then
      _rlog "ready after $(( $(date +%s) - t0 ))s"
      return 0
    fi
    last=$(curl -sk -m 2 "https://127.0.0.1:$PORT/health" 2>/dev/null | head -c 200)
    if [ $(( $(date +%s) - t0 )) -ge "$limit" ]; then
      _rlog "ready TIMEOUT after ${limit}s last=$last"
      echo "WARNING: UI not ready after ${limit}s (last: $last)"
      return 1
    fi
    if [ $(( $(date +%s) - t0 )) -gt 0 ] && [ $(( $(date +%s) - t0 )) % 10 -eq 0 ]; then
      _rlog "waiting ready $(( $(date +%s) - t0 ))s health=$last"
    fi
    sleep 1
  done
}

usage() {
  sed -n '2,12p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

MODE=full
case "${1:-}" in
  ""|--full|full) MODE=full ;;
  --ui|ui)        MODE=ui ;;
  -h|--help|help) usage; exit 0 ;;
  *) echo "unknown option: $1" >&2; usage >&2; exit 2 ;;
esac

if [ -x "$SCRIPT_DIR/.venv/bin/python" ]; then
  PY="$SCRIPT_DIR/.venv/bin/python"
elif [ -x "$SCRIPT_DIR/.venv/Scripts/python.exe" ]; then
  PY="$SCRIPT_DIR/.venv/Scripts/python.exe"
else
  PY="$(command -v python3)"
fi

_port_free() {
  ! (ss -ltn 2>/dev/null || netstat -ltn 2>/dev/null) | grep -q ":$PORT "
}

_wait_port_free() {
  local i=0
  while [ "$i" -lt 50 ]; do
    _port_free && return 0
    sleep 0.1
    i=$((i + 1))
  done
  return 1
}

free_ui_port() {
  # fuser kills the :8199 owner without pkill -f matching this script.
  fuser -k "$PORT"/tcp >/dev/null 2>&1 || echo "port $PORT free"
  _wait_port_free || true
  # belt+braces: fuser can miss (not installed / different netns) and a stale
  # daemon from an old checkout may serve stale UI. This script's own command
  # line ("restart.sh") does not contain "src/app.py", so it cannot self-match.
  pkill -f "src/app.py" 2>/dev/null || true
  if ! _wait_port_free; then
    echo "WARNING: port $PORT still bound after kill — old daemon may serve stale UI"
    fuser -k "$PORT"/tcp >/dev/null 2>&1 || true
    _wait_port_free || true
  fi
}

start_ui() {
  echo "Starting web UI (python: $PY)..."
  # Rotate + APPEND so a crash's final output survives the next start.
  if [ -f "$LOG" ] && [ "$(wc -c < "$LOG" 2>/dev/null || echo 0)" -gt 5242880 ]; then
    mv -f "$LOG" "$LOG.1" 2>/dev/null || true
  fi
  printf '\n=== %s start ===\n' "$(date -Is 2>/dev/null || date)" >> "$LOG"
  # setsid survives terminal close; nohup is the macOS fallback.
  if command -v setsid >/dev/null 2>&1; then
    setsid -f "$PY" "$SCRIPT_DIR/src/app.py" >> "$LOG" 2>&1
  else
    nohup "$PY" "$SCRIPT_DIR/src/app.py" >> "$LOG" 2>&1 &
  fi
  i=0
  while [ "$i" -lt 50 ] && ! _ui_up; do
    sleep 0.1
    i=$((i + 1))
  done
  if _ui_up; then
    echo "Web UI running at $(_ui_base)"
  else
    echo "Web UI starting... check $LOG"
    tail -n 20 "$LOG" 2>/dev/null || true
  fi
  V=$(curl -sk -m 5 "$(_ui_base)/" 2>/dev/null | grep -o 'app\.js?v=[^"]*' | head -1 || true)
  [ -n "$V" ] && echo "Asset: /static/$V"
  echo "Logs: $LOG"
}

stop_swap_local() {
  echo "Stopping llama-swap and local llama-server..."
  # A bare pkill is not a true restart: llama-swap exits 0 under systemd
  # (Restart=on-failure), so the unit is bounced explicitly when present.
  if command -v systemctl >/dev/null 2>&1 && \
     systemctl --user list-unit-files 2>/dev/null | grep -q "^llama-swap.service"; then
    local _s0=$(date +%s)
    systemctl --user stop llama-swap 2>/dev/null || true
    _rlog "llama-swap stopped in $(( $(date +%s) - _s0 ))s"
    pkill llama-server 2>/dev/null || echo "llama-server not running"
  elif command -v pkill >/dev/null 2>&1; then
    pkill llama-swap 2>/dev/null || echo "llama-swap not running"
    pkill llama-server 2>/dev/null || echo "llama-server not running"
  else
    killall llama-swap 2>/dev/null || echo "llama-swap not running"
    killall llama-server 2>/dev/null || echo "llama-server not running"
  fi
}

stop_tunes() {
  # a restart ends every running tune: stop what they started (probes, trial servers, here and on peers).
  # The new app does it again at start-up for anything started after this ran.
  [ -n "$PY" ] && [ -f "$SCRIPT_DIR/src/tune_procs.py" ] || return 0
  ( cd "$SCRIPT_DIR/src" && timeout 120 "$PY" -c 'import tune_procs; tune_procs.kill_all(log=lambda m: print("[restart] " + m))' ) || true
}

stop_all_llama() {
  # llama-swap's daemon shutdown does not run each model's cmdStop, so
  # remote-local llama-servers and per-port ggml-rpc-servers outlive it.
  # Stop every farm-managed process on every machine. Poll until processes
  # are actually gone; no per-machine stop cap.
  [ -n "$PY" ] && [ -f "$SCRIPT_DIR/src/app.py" ] || return 0
  echo "Stopping farm llama processes on all machines..."
  ( cd "$SCRIPT_DIR" && "$PY" - <<'PYEOF' ) || true
import os, sys, time, subprocess
sys.path.insert(0, "src")
import config_loader as cfg
import rpc_manager
import swap_manager
import local_node

try:
    import agent_client
except Exception:
    agent_client = None

POLL = float(os.environ.get("FARM_RESTART_STOP_POLL") or 0.5)
PROBE = float(os.environ.get("FARM_RESTART_PROBE_TIMEOUT") or 2.0)
RPC_T = float(os.environ.get("FARM_RESTART_STOP_RPC_TIMEOUT") or 3600.0)
# 0 = poll until gone (no hard cap). Set a value only if you want a safety net.
LIMIT = float(os.environ.get("FARM_RESTART_STOP_TIMEOUT") or 0)
MISSES = int(os.environ.get("FARM_RESTART_STOP_MISSES") or 2)


def rlog(msg):
    try:
        path = os.path.join(os.environ.get("FARM_DIAG_DIR") or
                            os.path.expanduser("~/.llama-rpc-farm"),
                            "restart.log")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write("%s [restart] %s\n" % (time.strftime("%Y-%m-%dT%H:%M:%S"), msg))
    except Exception:
        pass


def remote_count(m):
    try:
        # Lightweight lists only: /processes also runs nvidia-smi for the
        # GPU panel, which made polling slow and timed out on winbox.
        rpc = agent_client.rpc_list(m, timeout=PROBE) or []
        llama = agent_client.llama_list(m, timeout=PROBE) or []
        return len(rpc) + len(llama)
    except Exception:
        return None


def local_count(m):
    try:
        if os.name == "nt":
            out = subprocess.run(
                ["tasklist", "/FO", "CSV", "/NH"],
                capture_output=True, text=True, timeout=5).stdout or ""
            names = out.lower()
            return sum(names.count(n) for n in (
                "llama-swap", "llama-server", "ggml-rpc-server"))
        out = subprocess.run(
            ["pgrep", "-f", "llama-swap|llama-server|ggml-[r]pc-server"],
            capture_output=True, text=True, timeout=5).stdout or ""
        return len([x for x in out.splitlines() if x.strip()])
    except Exception:
        return 0


kicked = {}

def kick(m, name):
    try:
        if local_node.is_local(m):
            rpc_manager.stop_rpc(name)
        elif agent_client is not None:
            agent_client.stop_all(m, timeout=RPC_T)
        kicked[name] = True
    except Exception as e:
        kicked[name] = False
        rlog("stop_rpc %s: error %s" % (name, e))


machines = []
for m in cfg.machines.all():
    name = m.get("name") or m.get("id") or "?"
    if not local_node.is_local(m) and agent_client is not None:
        try:
            agent_client.health(m, timeout=PROBE)
        except Exception:
            rlog("stop_rpc %s: offline/skip" % name)
            continue
    machines.append((m, name))

def _custom_stops():
    try:
        for r in swap_manager.stop_all_model_runtimes():
            msg = ("custom %s: %s" % (
                r.get("model_id"),
                "stopped" if r.get("killed") else
                (r.get("error") or "still running")))
            print("[restart] " + msg)
            rlog(msg)
    except Exception as e:
        rlog("custom runtimes: %s" % e)

t0 = time.time()
import threading
threading.Thread(target=_custom_stops, daemon=True).start()
for m, name in machines:
    threading.Thread(target=kick, args=(m, name), daemon=True).start()

pending = {name: (m, time.time()) for m, name in machines}
misses = {}
while pending:
    for name in list(pending.keys()):
        m, started = pending[name]
        n = local_count(m) if local_node.is_local(m) else remote_count(m)
        if n is None and kicked.get(name):
            # Agent accepted the stop; the process list is unavailable.
            n = 0
        if n is None:
            # Agent is not answering process queries. Re-probe health; a
            # truly unreachable box must not block the restart. Otherwise
            # allow a few polls for the stop request to land, then drop it.
            alive = False
            if agent_client is not None and not local_node.is_local(m):
                try:
                    agent_client.health(m, timeout=PROBE)
                    alive = True
                except Exception:
                    alive = False
            if not alive:
                rlog("stop_rpc %s: unreachable, skipping" % name)
                pending.pop(name, None)
                continue
            misses[name] = misses.get(name, 0) + 1
            if misses[name] >= MISSES:
                rlog("stop_rpc %s: no process data after %d polls, skipping" % (
                    name, misses[name]))
                pending.pop(name, None)
            continue
        misses.pop(name, None)
        if n == 0:
            rlog("stop_rpc %s: ok (%.1fs)" % (name, time.time() - started))
            pending.pop(name, None)
    if not pending:
        break
    if LIMIT > 0 and time.time() - t0 > LIMIT:
        for name, (m, started) in pending.items():
            rlog("stop_rpc %s: still running after %.1fs (giving up)" % (
                name, time.time() - started))
        break
    time.sleep(POLL)

PYEOF
}


start_swap() {
  if command -v systemctl >/dev/null 2>&1 && \
     systemctl --user list-unit-files 2>/dev/null | grep -q "^llama-swap.service"; then
    echo "Relaunching llama-swap via systemd..."
    local t0=$(date +%s) i=0
    systemctl --user start llama-swap 2>/dev/null || true
    while ! systemctl --user is-active --quiet llama-swap 2>/dev/null; do
      sleep 0.1
      i=$((i + 1))
      if [ "$i" -ge 300 ]; then
        echo "WARNING: llama-swap did not become active"
        _rlog "llama-swap not active after 30s"
        break
      fi
    done
    _rlog "llama-swap active after $(( $(date +%s) - t0 ))s"
  fi
}

if [ "$MODE" = "ui" ]; then
  echo "Restarting web UI only (llama-swap and models left running)..."
  _rlog "UI-only restart: stopping tunes"
  stop_tunes
  _rlog "UI-only restart: freeing port"
  free_ui_port
  _rlog "UI-only restart: starting UI"
  start_ui
  wait_ready || true
  rm -f "$RESTART_LOCK" 2>/dev/null || true
  _rlog "UI-only restart done in $(( $(date +%s) - _T0 ))s"
  echo "Serving checkout: $SCRIPT_DIR"
  echo "Done (UI-only)."
  exit 0
fi

echo "Full restart: stopping daemons/models on all machines..."
_rlog "full restart: stop swap"
stop_swap_local
_rlog "full restart: stop tunes"
stop_tunes
_rlog "full restart: stop all llama"
stop_all_llama
_rlog "full restart: free port"
free_ui_port
_rlog "full restart: start swap"
start_swap
_rlog "full restart: start UI"
start_ui
wait_ready || true
rm -f "$RESTART_LOCK" 2>/dev/null || true
_rlog "full restart done in $(( $(date +%s) - _T0 ))s"
echo "Serving checkout: $SCRIPT_DIR"
echo "Done (full)."
