"""Performance mode: one farm-wide switch for llama.cpp debug logging.

Logged mode (default) launches every llama-server / ggml-rpc-server with
GGML_SCHED_DEBUG=3 and GGML_RPC_DEBUG=3. Those per-node scheduler lines are
the data the Flow visualizer animates and the Live Logs tab shows, but
llama.cpp prints them on every compute graph, which costs real decode speed
(measured: 84.2 -> 69.5 t/s at a 249K context, ~350 MB of log per 10 min).

Logged mode also starts llama-server with -v (rpc_manager), which writes
every request and reply in full to the server's log file; performance mode
leaves -v off.

Performance mode writes both variables as 0 (llama.cpp: unset or 0 = off).
An explicit 0 also wins over the peer agent's setdefault("3"), so older
agents need no update. The visualizer and logs streams are closed while it
is on, because they would have nothing to show.

Changing the setting re-renders and re-pushes every swap script
(routes/settings.py); a model already loaded keeps its old environment until
it is reloaded.
"""
import settings_store

SETTING_KEY = "performance_mode"
# WebSocket streams that only carry debug-log data (visualizer + Live Logs)
STREAM_PREFIXES = ("/ws/flow", "/ws/logs")


def enabled() -> bool:
    try:
        data = settings_store._load_settings_yaml_preserving(
            settings_store.SETTINGS_FILE)
    except Exception:
        return False
    return bool((data or {}).get(SETTING_KEY, False))


def debug_level() -> str:
    """Value for GGML_SCHED_DEBUG / GGML_RPC_DEBUG in every launch path."""
    return "0" if enabled() else "3"


def stream_blocked(path: str) -> bool:
    p = str(path or "")
    return enabled() and any(p.startswith(x) for x in STREAM_PREFIXES)
