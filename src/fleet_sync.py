"""What the peer agents actually run, matched against what llama-swap manages.

llama-swap only knows the servers it started and still tracks. A server
can outlive that record: the config moved its port, a start raced
another, a script died while the server kept loading. The farm must
never lose sight of those: they hold VRAM, and a new start of the same
model runs out of memory next to them.

inventory() asks every peer agent for its llama servers (/llama/list)
and labels each one:
- managed:   llama-swap runs that deployment on this box and port
- unmanaged: anything else (no config entry on that port, or one
             llama-swap does not list as running/starting)
"""
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

import agent_client
import config_loader as cfg
import local_node
import swap_manager

CACHE_S = 10
_CACHE = {"ts": 0.0, "data": None}
_LOCK = threading.Lock()


def _proxy_map(config_path):
    """(ip, port) -> llama-swap model key, from the generated config's proxy URLs"""
    import yaml
    try:
        with open(os.path.expanduser(config_path), encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    except Exception:
        return {}
    out = {}
    for key, entry in (data.get("models") or {}).items():
        proxy = (entry or {}).get("proxy") if isinstance(entry, dict) else None
        if not proxy:
            continue
        u = urlparse(str(proxy))
        if u.hostname and u.port:
            out[(u.hostname, int(u.port))] = key
    return out


def _swap_running(st):
    """llama-swap keys that are running or starting; None when llama-swap cannot be read"""
    import swap_client
    try:
        rows = swap_client._swap_api_get(st, "/running").get("running") or []
    except Exception:
        return None
    return {r.get("model") for r in rows if r.get("model")}


def _model_file(cmd):
    parts = str(cmd or "").split()
    for i, a in enumerate(parts[:-1]):
        if a in ("-m", "--model"):
            return os.path.basename(parts[i + 1])
    return ""


def _peers():
    return [m for m in cfg.machines.all() if not local_node.is_local(m) and (m.get("ip") or "").strip()]


def _list_one(m, timeout):
    try:
        return m, agent_client.llama_list(m, timeout=timeout), None
    except Exception as e:
        return m, [], str(e)


def inventory(timeout=3.0, fresh=False):
    """{"servers": [...], "unmanaged": [...], "unreachable": [machine names]}; cached CACHE_S seconds.
    Each server: machine, ip, port, pid, model_file, swap_key (config entry on that box+port, or None),
    managed (bool)."""
    now = time.time()
    with _LOCK:
        if not fresh and _CACHE["data"] is not None and now - _CACHE["ts"] < CACHE_S:
            return _CACHE["data"]
    st = swap_manager.status()
    settings = swap_manager.load_settings()
    proxies = _proxy_map(settings.get("config_path") or "")
    running = _swap_running(st) if st.get("running") else set()
    peers = _peers()
    servers, unreachable = [], []
    if peers:
        with ThreadPoolExecutor(max_workers=min(8, len(peers))) as pool:
            for m, procs, err in pool.map(lambda x: _list_one(x, timeout), peers):
                if err is not None:
                    unreachable.append(m["name"])
                    continue
                for p in procs:
                    port = p.get("port")
                    if not port:
                        continue
                    key = proxies.get((m["ip"], int(port)))
                    # llama-swap unreadable: claim nothing is unmanaged rather than flag everything
                    managed = running is None or bool(key and key in running)
                    servers.append({"machine": m["name"], "ip": m["ip"], "port": int(port),
                                    "pid": p.get("pid"), "model_file": _model_file(p.get("cmd")),
                                    "swap_key": key, "managed": managed})
    data = {"servers": servers, "unmanaged": [s for s in servers if not s["managed"]],
            "unreachable": unreachable}
    with _LOCK:
        _CACHE.update(ts=time.time(), data=data)
    return data


def stop_unmanaged(machine_name, port):
    """stop one server the inventory lists as unmanaged (never a managed one: llama-swap owns those)"""
    inv = inventory(fresh=True)
    hit = next((s for s in inv["unmanaged"] if s["machine"] == machine_name and s["port"] == int(port)), None)
    if hit is None:
        raise ValueError(f"no unmanaged llama server on {machine_name}:{port}")
    m = cfg.machines.require(machine_name)
    res = agent_client.llama_stop(m, int(port))
    with _LOCK:
        _CACHE.update(ts=0.0, data=None)
    return {"machine": machine_name, "port": int(port), **(res or {})}
