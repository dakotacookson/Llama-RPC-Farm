"""Bounded file operations for the agent.

Only paths under configured roots (home + model roots + file roots) are
reachable. No shell, no glob, no symlink escape.
"""
import os
import shutil
import tempfile
import time
from pathlib import Path

from . import winuser
from .config import AgentConfig


class AgentFileError(RuntimeError):
    pass


STORE_ROOTS_FILE = "store_roots.json"
MAX_STORE_ROOTS = 32


def _store_roots_path(config: AgentConfig) -> Path:
    base = (Path(config.state_dir).expanduser() if config.state_dir
            else Path.home() / ".cache" / "llama-wrapper")
    return base / STORE_ROOTS_FILE


def store_roots(config: AgentConfig) -> list[str]:
    """the model store folders the farm sent (its Settings model store / NAS mount and this machine's model
    folder, resolved for this machine), kept across restarts"""
    import json
    try:
        data = json.loads(_store_roots_path(config).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [str(p) for p in (data.get("roots") or []) if isinstance(p, str) and p.strip()]


def _is_drive_or_fs_root(p) -> bool:
    return bool(p.anchor) and str(p) == p.anchor


def set_store_roots(config: AgentConfig, roots) -> dict:
    """replace the farm's model store folders. Each must be an absolute folder below a drive or share, never a
    filesystem root (that would open the whole disk)"""
    import json
    if not isinstance(roots, list) or len(roots) > MAX_STORE_ROOTS:
        raise AgentFileError(f"roots must be a list of at most {MAX_STORE_ROOTS} paths")
    out = []
    for raw in roots:
        if not isinstance(raw, str) or not raw.strip() or "\x00" in raw:
            raise AgentFileError("each root must be a non-empty path")
        # validated as text only (no ~ expansion, no filesystem access): an absolute folder, not a disk root
        from pathlib import PurePath
        p = PurePath(os.path.normpath(raw.strip()))
        if not p.is_absolute():
            raise AgentFileError(f"root must be absolute: {raw}")
        if _is_drive_or_fs_root(p):
            raise AgentFileError(f"root cannot be a filesystem root: {raw}")
        if str(p) not in out:
            out.append(str(p))
    f = _store_roots_path(config)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"roots": out}), encoding="utf-8")
    return {"roots": out}


def _roots(config: AgentConfig) -> list[Path]:
    roots = [Path.home()] + [Path(p).expanduser() for p in config.model_roots]
    roots += [Path(p) for p in store_roots(config)]
    home = winuser.user_home(config)
    if home != Path.home():
        roots.append(home)
    roots += [Path(p).expanduser() for p in config.file_roots]
    out = []
    for root in roots:
        try:
            out.append(root.resolve(strict=False))
        except OSError:
            continue
    return out


def _path(config: AgentConfig, raw, write=False) -> Path:
    if not isinstance(raw, str) or not raw.strip():
        raise AgentFileError("path is required")
    if "\x00" in raw:
        raise AgentFileError("invalid path")
    home = winuser.user_home(config)
    expanded = (raw.replace("%USERPROFILE%", str(home))
                .replace("$env:USERPROFILE", str(home)))
    if expanded == "~" or expanded.startswith(("~/", "~\\")):
        expanded = str(home) + expanded[1:]
    p = Path(os.path.expandvars(expanded)).expanduser()
    if not p.is_absolute():
        p = home / p
    try:
        p = p.resolve(strict=False)
    except OSError as e:
        raise AgentFileError(f"cannot resolve path: {e}") from e
    # normcase first: Windows paths compare case-insensitively, as Path did
    real = os.path.realpath(os.path.normcase(str(p)))
    for root in _roots(config):
        base = os.path.realpath(os.path.normcase(str(root)))
        if real.startswith(base.rstrip(os.sep) + os.sep):
            return Path(real)
        if real == base:
            return Path(base)
    raise AgentFileError("path outside allowed roots")


def _backup_name(path: Path, stamp=None) -> Path:
    stamp = stamp or time.strftime("%Y%m%d-%H%M%S")
    return path.with_name(path.name + f".bak-{stamp}")


def write(config: AgentConfig, path, text, mode=None, backup=False,
          create_parents=False) -> dict:
    p = _path(config, path, write=True)
    if not isinstance(text, str):
        raise AgentFileError("text must be a string")
    if create_parents:
        p.parent.mkdir(parents=True, exist_ok=True)
    if not p.parent.is_dir():
        raise AgentFileError(f"parent directory does not exist: {p.parent}")
    backup_path = None
    if backup and p.is_file():
        backup_path = _backup_name(p)
        shutil.copy2(p, backup_path)
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".tmp-agent-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        if mode is not None:
            os.chmod(tmp, int(mode))
        os.replace(tmp, p)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    if mode is not None:
        try:
            os.chmod(p, int(mode))
        except OSError:
            pass
    return {"path": str(p), "bytes": len(text.encode("utf-8")),
            "backup": str(backup_path) if backup_path else None}


def mkdir(config: AgentConfig, path) -> dict:
    p = _path(config, path, write=True)
    p.mkdir(parents=True, exist_ok=True)
    return {"path": str(p), "is_dir": p.is_dir()}


def chmod(config: AgentConfig, path, mode) -> dict:
    p = _path(config, path, write=True)
    if not p.exists():
        raise AgentFileError("path does not exist")
    os.chmod(p, int(mode))
    return {"path": str(p), "mode": int(mode)}


def backup(config: AgentConfig, path, stamp=None) -> dict:
    p = _path(config, path)
    if not p.is_file():
        return {"path": str(p), "backed_up": False,
                "note": "no existing file"}
    dest = _backup_name(p, stamp)
    shutil.copy2(p, dest)
    return {"path": str(p), "backup": str(dest), "backed_up": True}


def stat(config: AgentConfig, path) -> dict:
    p = _path(config, path)
    try:
        st = p.stat()
    except OSError:
        return {"path": str(p), "exists": False, "is_file": False,
                "is_dir": False}
    return {"path": str(p), "exists": True, "is_file": p.is_file(),
            "is_dir": p.is_dir(), "size": st.st_size,
            "mtime": st.st_mtime}


def list_dir(config: AgentConfig, path, hidden=False) -> dict:
    p = _path(config, path)
    if not p.is_dir():
        raise AgentFileError("not a directory")
    rows = []
    for entry in sorted(p.iterdir(), key=lambda e: e.name.lower()):
        if not hidden and entry.name.startswith("."):
            continue
        try:
            rows.append({"name": entry.name, "is_dir": entry.is_dir(),
                         "is_file": entry.is_file()})
        except OSError:
            continue
    return {"path": str(p), "entries": rows}


def read_info(config: AgentConfig, path):
    """(resolved Path, size) for a readable file."""
    p = _path(config, path)
    if not p.is_file():
        raise AgentFileError("not a file")
    try:
        size = p.stat().st_size
    except OSError as e:
        raise AgentFileError(f"cannot stat file: {e}") from e
    return p, size


def read_chunks(config: AgentConfig, path, chunk_size=1024 * 1024):
    """Yield file bytes in bounded chunks (never loads the whole model)."""
    p, _ = read_info(config, path)
    chunk_size = max(64 * 1024, min(int(chunk_size or 0), 16 * 1024 * 1024))
    with open(p, "rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            yield chunk


def write_stream(config: AgentConfig, path, reader, length, mode=None,
                 create_parents=False) -> dict:
    """Atomically write exactly `length` bytes from a readable stream.

    Used by the master's model-copy job to push a GGUF/artifact without
    base64 or holding the whole file in memory."""
    p = _path(config, path, write=True)
    try:
        length = int(length)
    except (TypeError, ValueError) as e:
        raise AgentFileError("valid Content-Length required") from e
    if length < 0:
        raise AgentFileError("negative Content-Length")
    if create_parents:
        p.parent.mkdir(parents=True, exist_ok=True)
    if not p.parent.is_dir():
        raise AgentFileError(f"parent directory does not exist: {p.parent}")
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".tmp-agent-")
    written = 0
    try:
        with os.fdopen(fd, "wb") as f:
            while written < length:
                want = min(1024 * 1024, length - written)
                chunk = reader.read(want)
                if not chunk:
                    break
                if isinstance(chunk, str):
                    chunk = chunk.encode()
                f.write(chunk)
                written += len(chunk)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        if written != length:
            raise AgentFileError(
                f"short upload: received {written} of {length} bytes")
        if mode is not None:
            os.chmod(tmp, int(mode))
        os.replace(tmp, p)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    if mode is not None:
        try:
            os.chmod(p, int(mode))
        except OSError:
            pass
    return {"path": str(p), "bytes": written}
