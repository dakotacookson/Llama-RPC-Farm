"""Signed, versioned, offline-capable local catalog cache (phase 7).

SPEC-COMPANION-STANDALONE-MODE-001 §8/§11: catalogs (MCP Registry, skills,
OpenCode plugins) are cached locally so the Harness can browse them offline;
the cache must be tamper-evident, updates atomic, and rollback possible.

Layout under ``<config_dir>/catalogs/``::

    <name>.<version>.json.gz     payload generations (current + previous)
    <name>.manifest.json         {"current": meta, "previous": meta}

Each ``meta`` is ``{name, version, sha256, bytes, created, source, sig}``.
``sig`` is HMAC-SHA256 over the other fields with a key derived from the
install's vault key (kept outside the data dir), so a payload or manifest
edited by anything other than this install fails verification and is ignored
(the previous generation, then the bundled snapshot, is used instead).

An update writes the new payload file first and then atomically replaces the
manifest, so readers see either the old or the new generation, never a mix.

Bundled snapshots (``<asset_dir>/catalogs/<name>.json.gz`` listed with their
sha256 in ``<asset_dir>/catalogs/manifest.json``) are produced at build time
(phase 10) and make a fresh offline install's catalogs non-empty. Their
integrity rides on the signed installer.
"""
from __future__ import annotations

import gzip
import hashlib
import hmac
import json
import os
import time

NAMES = ("mcp-registry", "skills", "plugins")
_FIELDS = ("name", "version", "sha256", "bytes", "created", "source")


def _dir() -> str:
    try:
        from farm_addons import config
        base = config.config_dir()
    except Exception:  # noqa: BLE001
        base = os.path.join(os.path.expanduser("~"), ".local", "share",
                            "farm_addons")
    d = os.path.join(base, "catalogs")
    os.makedirs(d, exist_ok=True)
    return d


_KEY = None


def _key() -> bytes:
    global _KEY
    if _KEY is None:
        import secrets_vault
        _KEY = hashlib.sha256(b"llama-farm-catalog-cache\0" +
                              secrets_vault._vault_key().encode()).digest()
    return _KEY


def _sign(meta: dict) -> str:
    body = json.dumps({k: meta.get(k) for k in _FIELDS}, sort_keys=True,
                      separators=(",", ":")).encode()
    return hmac.new(_key(), body, hashlib.sha256).hexdigest()


def _manifest_path(name: str) -> str:
    return os.path.join(_dir(), f"{name}.manifest.json")


def _payload_path(name: str, version: int) -> str:
    return os.path.join(_dir(), f"{name}.{int(version)}.json.gz")


def _read_manifest(name: str) -> dict:
    try:
        with open(_manifest_path(name), encoding="utf-8") as f:
            m = json.load(f)
        return m if isinstance(m, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_atomic(path: str, data: bytes) -> None:
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def save(name: str, obj, source: str = "", created: float | None = None) -> dict:
    """Store a new generation; the previous one is kept for rollback."""
    body = gzip.compress(json.dumps(obj, separators=(",", ":"),
                                    default=str).encode(), mtime=0)
    version = int(time.time() * 1000)
    old = _read_manifest(name)
    cur_old = old.get("current") or {}
    if int(cur_old.get("version") or 0) >= version:
        version = int(cur_old["version"]) + 1
    meta = {"name": name, "version": version,
            "sha256": hashlib.sha256(body).hexdigest(), "bytes": len(body),
            "created": float(created or time.time()),
            "source": str(source or "")[:300]}
    meta["sig"] = _sign(meta)
    _write_atomic(_payload_path(name, version), body)
    manifest = {"current": meta}
    if _verify_meta(name, cur_old):
        manifest["previous"] = cur_old
    _write_atomic(_manifest_path(name),
                  json.dumps(manifest, indent=1).encode())
    _prune(name, {meta["version"],
                  int((manifest.get("previous") or {}).get("version") or 0)})
    return status_of(name)


def _prune(name: str, keep: set) -> None:
    prefix = name + "."
    for f in os.listdir(_dir()):
        if not (f.startswith(prefix) and f.endswith(".json.gz")):
            continue
        ver = f[len(prefix):-len(".json.gz")]
        if ver.isdigit() and int(ver) not in keep:
            try:
                os.unlink(os.path.join(_dir(), f))
            except OSError:
                pass


def _verify_meta(name: str, meta: dict) -> bool:
    if not meta or meta.get("name") != name or not meta.get("sig"):
        return False
    return hmac.compare_digest(str(meta["sig"]), _sign(meta))


def _load_payload(name: str, meta: dict):
    if not _verify_meta(name, meta):
        return None
    try:
        with open(_payload_path(name, meta["version"]), "rb") as f:
            body = f.read()
    except OSError:
        return None
    if hashlib.sha256(body).hexdigest() != meta.get("sha256"):
        return None
    try:
        return json.loads(gzip.decompress(body))
    except (OSError, ValueError):
        return None


def _bundled(name: str):
    try:
        from runtime_paths import asset_dir
        base = os.path.join(asset_dir(), "catalogs")
        with open(os.path.join(base, "manifest.json"), encoding="utf-8") as f:
            pinned = (json.load(f).get(name) or {}).get("sha256")
        with open(os.path.join(base, f"{name}.json.gz"), "rb") as f:
            body = f.read()
    except (OSError, ValueError, ImportError):
        return None
    if not pinned or hashlib.sha256(body).hexdigest() != pinned:
        return None
    try:
        return json.loads(gzip.decompress(body))
    except (OSError, ValueError):
        return None


def load(name: str, max_age: float | None = None, allow_stale: bool = False):
    """(payload, info) for the newest verified generation.

    A generation older than ``max_age`` seconds is returned only with
    ``allow_stale`` (offline fallback). Falls back to the previous
    generation, then to the bundled snapshot (allow_stale only)."""
    m = _read_manifest(name)
    now = time.time()
    for gen in ("current", "previous"):
        meta = m.get(gen) or {}
        data = _load_payload(name, meta)
        if data is None:
            continue
        age = now - float(meta.get("created") or 0)
        stale = max_age is not None and age > max_age
        if stale and not allow_stale:
            return None, {"name": name, "generation": gen, "stale": True}
        return data, {"name": name, "generation": gen, "stale": stale,
                      "version": meta["version"], "age": age}
    if allow_stale:
        data = _bundled(name)
        if data is not None:
            return data, {"name": name, "generation": "bundled", "stale": True}
    return None, {"name": name, "generation": None}


def rollback(name: str) -> dict:
    """Make the previous generation current again (re-signed)."""
    m = _read_manifest(name)
    prev = m.get("previous") or {}
    if _load_payload(name, prev) is None:
        raise ValueError(f"no verified previous {name} catalog to roll back to")
    cur = m.get("current") or {}
    manifest = {"current": prev}
    if _load_payload(name, cur) is not None:
        manifest["previous"] = cur
    _write_atomic(_manifest_path(name), json.dumps(manifest, indent=1).encode())
    return status_of(name)


def status_of(name: str) -> dict:
    m = _read_manifest(name)
    cur, prev = m.get("current") or {}, m.get("previous") or {}
    ok = _load_payload(name, cur) is not None
    prev_ok = _load_payload(name, prev) is not None
    state = ("verified" if ok else
             "tampered" if cur else "not cached")
    return {"name": name, "ok": ok, "status": state,
            "version": cur.get("version"), "created": cur.get("created"),
            "source": cur.get("source", ""), "bytes": cur.get("bytes"),
            "can_rollback": prev_ok, "bundled": _bundled(name) is not None}


def status() -> list:
    return [status_of(n) for n in NAMES]
