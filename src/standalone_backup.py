"""Local data backups for a standalone profile (phase 6, "local data/backups").

A backup is a zip of the standalone data dir without derived or volatile
state (other backups, the runtime file, the lock, logs, Qdrant storage which
is a rebuildable index). Restore is staged: the next sidecar start, holding
the data-dir lock, moves the current data aside into a ``pre-restore-*``
backup and unpacks the chosen one, so a running process never has its files
swapped underneath it and a bad restore is itself reversible.

Secrets in the profile stay encrypted with the vault key, which lives outside
the data dir (``FARM_VAULT_KEY_DIR``); a backup restores on the machine that
made it. Moving a profile between machines is what sync is for.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import shutil
import zipfile

BACKUP_DIR = "backups"
PENDING = "restore-pending.json"
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}\.zip$")
# relative paths (posix) never put in a backup
_SKIP_TOP = {BACKUP_DIR, PENDING, ".restore-tmp", "standalone-runtime.json",
             "standalone.lock", "sidecar.log"}
_SKIP_PREFIX = ("generated/qdrant/",)
_SKIP_SUFFIX = (".log", ".part", ".tmp")


def _data_dir(data_dir: str | None = None) -> str:
    return data_dir or os.environ.get("LLAMA_FARM_DATA_DIR") or ""


def backup_dir(data_dir: str | None = None) -> str:
    return os.path.join(_data_dir(data_dir), BACKUP_DIR)


def _skip(rel: str) -> bool:
    top = rel.split("/", 1)[0]
    return (top in _SKIP_TOP or rel.startswith(_SKIP_PREFIX)
            or rel.endswith(_SKIP_SUFFIX))


def _safe_name(name: str) -> str:
    name = os.path.basename(str(name or ""))
    if not _NAME.match(name):
        raise ValueError("invalid backup name")
    return name


def path_of(name: str, data_dir: str | None = None) -> str:
    p = os.path.join(backup_dir(data_dir), _safe_name(name))
    if not os.path.isfile(p):
        raise FileNotFoundError(name)
    return p


def create(data_dir: str | None = None, label: str = "") -> dict:
    root = _data_dir(data_dir)
    out_dir = backup_dir(root)
    os.makedirs(out_dir, mode=0o700, exist_ok=True)
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    tag = re.sub(r"[^A-Za-z0-9_-]+", "-", label or "")[:40].strip("-")
    name = f"backup-{stamp}{'-' + tag if tag else ''}.zip"
    target = os.path.join(out_dir, name)
    tmp = target + ".part"
    count = 0
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        for base, dirs, files in os.walk(root):
            rel_base = os.path.relpath(base, root).replace(os.sep, "/")
            rel_base = "" if rel_base == "." else rel_base + "/"
            dirs[:] = [d for d in dirs if not _skip(rel_base + d + "/")
                       and not _skip(rel_base + d)]
            for f in files:
                rel = rel_base + f
                if _skip(rel):
                    continue
                full = os.path.join(base, f)
                if os.path.islink(full) or not os.path.isfile(full):
                    continue
                z.write(full, rel)
                count += 1
        z.writestr("BACKUP.json", json.dumps({
            "created": stamp, "label": label or "", "files": count}))
    os.chmod(tmp, 0o600)
    os.replace(tmp, target)
    return info(name, root)


def info(name: str, data_dir: str | None = None) -> dict:
    p = path_of(name, data_dir)
    st = os.stat(p)
    return {"name": name, "bytes": st.st_size,
            "created": _dt.datetime.fromtimestamp(st.st_mtime).isoformat(
                timespec="seconds")}


def list_backups(data_dir: str | None = None) -> list:
    d = backup_dir(data_dir)
    if not os.path.isdir(d):
        return []
    out = []
    for n in os.listdir(d):
        if _NAME.match(n) and os.path.isfile(os.path.join(d, n)):
            out.append(info(n, data_dir))
    return sorted(out, key=lambda b: b["created"], reverse=True)


def delete(name: str, data_dir: str | None = None) -> None:
    os.unlink(path_of(name, data_dir))


def stage_restore(name: str, data_dir: str | None = None) -> dict:
    """Mark a backup to be restored on the next start."""
    p = path_of(name, data_dir)
    with zipfile.ZipFile(p) as z:
        _check_members(z)
    marker = os.path.join(_data_dir(data_dir), PENDING)
    with open(marker, "w", encoding="utf-8") as f:
        json.dump({"backup": os.path.basename(p)}, f)
    return {"ok": True, "backup": os.path.basename(p), "restart_required": True}


def pending(data_dir: str | None = None) -> str:
    try:
        with open(os.path.join(_data_dir(data_dir), PENDING),
                  encoding="utf-8") as f:
            return str(json.load(f).get("backup") or "")
    except (OSError, ValueError):
        return ""


def cancel_restore(data_dir: str | None = None) -> None:
    try:
        os.unlink(os.path.join(_data_dir(data_dir), PENDING))
    except FileNotFoundError:
        pass


def _check_members(z: zipfile.ZipFile) -> None:
    for m in z.namelist():
        norm = os.path.normpath(m).replace(os.sep, "/")
        if norm.startswith(("../", "/")) or norm == ".." or ":" in norm \
                or _skip(norm):
            raise ValueError(f"unsafe entry in backup: {m}")


def apply_pending_restore(data_dir: str | None = None) -> dict | None:
    """Run at startup, before anything opens profile files. Caller must hold
    the data-dir lock. Returns what happened, or None when nothing pending."""
    root = _data_dir(data_dir)
    name = pending(root)
    if not name:
        return None
    try:
        src = path_of(name, root)
    except (ValueError, FileNotFoundError):
        cancel_restore(root)
        return {"ok": False, "error": f"backup {name} is gone"}
    tmp = os.path.join(root, ".restore-tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    try:
        with zipfile.ZipFile(src) as z:
            _check_members(z)
            z.extractall(tmp)
    except Exception as e:  # noqa: BLE001
        shutil.rmtree(tmp, ignore_errors=True)
        cancel_restore(root)
        return {"ok": False, "error": f"backup unreadable: {e}"}
    # keep what is being replaced, as a backup of its own
    keep = create(root, label="pre-restore")["name"]
    for entry in os.listdir(root):
        if entry in _SKIP_TOP:
            continue
        full = os.path.join(root, entry)
        if os.path.isdir(full) and not os.path.islink(full):
            shutil.rmtree(full)
        else:
            os.unlink(full)
    for entry in os.listdir(tmp):
        if entry == "BACKUP.json":
            continue
        shutil.move(os.path.join(tmp, entry), os.path.join(root, entry))
    shutil.rmtree(tmp, ignore_errors=True)
    cancel_restore(root)
    return {"ok": True, "restored": name, "previous": keep}
