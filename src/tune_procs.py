"""Processes a tune started, so a restart (or an app that died mid-tune) can stop them all.

A tune's probes and trial servers run in their own process groups and outlive the app that started them. Every one
is recorded here while it runs: a local process group, or a peer probe (machine name + port). kill_all() stops
everything recorded: restart.sh calls it, and the app calls it at start-up, when no tune of its own can be running.
"""
import json
import os
import signal
import threading
import time

from runtime_paths import data_dir

_LOCK = threading.Lock()


def _path():
    return os.environ.get("LLAMA_TUNE_PROCS") or os.path.join(data_dir(), "tune-procs.json")


def _load():
    try:
        with open(_path(), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _save(items):
    p = _path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(items, f)
    os.replace(tmp, p)


def _key(e):
    return (e.get("kind"), e.get("pid"), e.get("machine"), e.get("port"))


def track_local(model_id, pid):
    """a local process group (the Popen of a start_new_session child) a tune started"""
    _add({"kind": "local", "model_id": model_id, "pid": int(pid), "since": time.time()})


def track_peer(model_id, machine, port, match):
    """a process a tune started on a peer through its agent (/custom/start on port; match: its command line)"""
    _add({"kind": "peer", "model_id": model_id, "machine": machine, "port": int(port), "match": match,
          "since": time.time()})


def untrack_local(pid):
    _drop(("local", int(pid), None, None))


def untrack_peer(machine, port):
    _drop(("peer", None, machine, int(port)))


def _add(e):
    with _LOCK:
        items = [x for x in _load() if _key(x) != _key(e)]
        items.append(e)
        _save(items)


def _drop(key):
    with _LOCK:
        items = _load()
        keep = [x for x in items if _key(x) != key]
        if len(keep) != len(items):
            _save(keep)


def _cmdline(pid):
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            return f.read().replace(b"\0", b" ").decode("utf-8", "replace")
    except OSError:
        return ""


def _kill_local(pid):
    """stop a recorded process group; only while its leader still looks like ours (a reused pid is left alone)"""
    cmd = _cmdline(pid)
    if not cmd:
        return False  # gone already
    if "llama" not in cmd and "bash" not in cmd:
        return False  # the pid now belongs to something else
    try:
        pgid = os.getpgid(pid)
    except OSError:
        return False
    if pgid != pid:
        return False  # not the group leader we started
    for sig, wait in ((signal.SIGTERM, 10), (signal.SIGKILL, 5)):
        try:
            os.killpg(pgid, sig)
        except OSError:
            return True
        t0 = time.time()
        while time.time() - t0 < wait:
            if not _cmdline(pid):
                return True
            time.sleep(0.25)
    return True


def kill_all(log=print):
    """stop every process a tune started (local and on peers) and clear the record; returns what was stopped"""
    with _LOCK:
        items = _load()
        _save([])
    out = []
    for e in items:
        try:
            if e.get("kind") == "local":
                stopped = _kill_local(e["pid"])
                out.append({**e, "stopped": stopped})
            elif e.get("kind") == "peer":
                import config_loader as cfg
                import cascade_launch
                peer = next((m for m in cfg.machines.all() if m.get("name") == e.get("machine")), None)
                if not peer:
                    out.append({**e, "error": "machine not configured"})
                    continue
                r = cascade_launch.stop_on_peer(peer, e["port"], e.get("model_id") or "", e.get("match") or "")
                out.append({**e, "stopped": "error" not in r, **({"error": r["error"]} if "error" in r else {})})
        except Exception as ex:
            out.append({**e, "error": str(ex)})
    for r in out:
        where = f"pid {r.get('pid')}" if r.get("kind") == "local" else f"{r.get('machine')}:{r.get('port')}"
        log(f"tune {r.get('model_id')}: {where} " + ("stopped" if r.get("stopped") else (r.get("error") or "not running")))
    return out


def cancel_running_tunes():
    """in the app: flag every running tune cancelled (their threads stop), then stop their processes"""
    import tuner
    with tuner._JOB_LOCK:
        running = [mid for mid, j in tuner._JOBS.items() if j.get("state") == "running"]
    for mid in running:
        try:
            tuner.cancel_tune(mid)
        except Exception:
            pass
    return running
