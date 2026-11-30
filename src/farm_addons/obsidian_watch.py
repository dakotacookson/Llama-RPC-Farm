"""Poll-based Obsidian activity for CIFS/shared vaults.

- Reads: poll .obsidian/workspace.json `lastOpenFiles` (+ active leaf) and
  record newly opened notes.
- Writes: poll .md mtime/size and record created/modified notes.
Works on any filesystem (including SMB/CIFS) where inotify is unavailable.
"""
import json
import os
import threading
import time

_started = False
_lock = threading.Lock()


def _running():
    try:
        from farm_addons import obsidian
        return obsidian.is_running()
    except Exception:
        return False


def _vault():
    try:
        from farm_addons import obsidian
        return obsidian.settings().get("vault_dir") or ""
    except Exception:
        return ""


def _read_workspace(v):
    p = os.path.join(v, ".obsidian", "workspace.json")
    try:
        st = os.stat(p)
        return st.st_mtime_ns, json.load(open(p, encoding="utf-8"))
    except Exception:
        return None, None


def _open_files(d):
    out = []

    def walk(o):
        if isinstance(o, dict):
            if o.get("type") == "leaf" and isinstance(o.get("state"), dict) and o["state"].get("file"):
                out.append(o["state"]["file"])
            for x in o.values():
                walk(x)
        elif isinstance(o, list):
            for x in o:
                walk(x)

    walk(d)
    lof = d.get("lastOpenFiles") if isinstance(d, dict) else None
    if isinstance(lof, list):
        out = list(lof) + out
    seen = []
    for x in out:
        if isinstance(x, str) and x and x not in seen:
            seen.append(x)
    return seen


def _scan_notes(v):
    res = {}
    for root, dirs, files in os.walk(v):
        dirs[:] = [d for d in dirs if d not in (".obsidian", ".trash", ".git")]
        for f in files:
            if f.endswith(".md"):
                p = os.path.join(root, f)
                try:
                    st = os.stat(p)
                    res[os.path.relpath(p, v)] = (st.st_mtime_ns, st.st_size)
                except Exception:
                    pass
    return res


def _loop():
    from farm_addons import activity
    last_ws = None
    last_files = {}
    first = True
    while True:
        v = _vault()
        if not v or not os.path.isdir(v):
            time.sleep(5)
            continue
        if not _running():
            first = True
            time.sleep(4)
            continue
        vault_name = os.path.basename(v.rstrip("/\\")) or "vault"
        try:
            mt, d = _read_workspace(v)
            if d is not None and mt != last_ws:
                last_ws = mt
                if not first:
                    opened = _open_files(d)[:12]
                    if opened:
                        activity.record("obsidian:" + vault_name, opened, "workspace")
            files = _scan_notes(v)
            if first:
                last_files = files
            else:
                changed = [rel for rel, m in files.items()
                           if last_files.get(rel) != m]
                deleted = [rel for rel in last_files if rel not in files]
                last_files = files
                if changed:
                    activity.record("obsidian:" + vault_name, changed[:50], "watch")
                if changed or deleted:
                    activity.bump_data()
            first = False
        except Exception:
            pass
        time.sleep(3)


def start():
    global _started
    if _started:
        return
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return
    if (os.environ.get("FARM_OBSIDIAN_WATCH_DISABLE") or "").lower() in (
            "1", "true", "yes", "on"):
        return
    with _lock:
        if _started:
            return
        threading.Thread(target=_loop, name="obsidian-watch",
                         daemon=True).start()
        _started = True
