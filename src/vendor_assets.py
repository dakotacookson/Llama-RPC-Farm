"""Large third-party binaries the UI needs but the repo does not carry.

The browser voice detector runs Silero VAD on onnxruntime-web, which needs an
11 MB WebAssembly runtime. Keeping that compiled blob in git meant nobody could
review it, so it is fetched instead: release builds download it before
packaging (scripts/fetch_vendor_assets.py), and a source checkout downloads it
the first time the UI asks for it. Either way the file must match the SHA-256
pinned here, which is the hash of the file in the official npm release.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
import threading
import urllib.request

# served path under /static -> (sha256, download urls tried in order)
ASSETS: dict[str, tuple[str, tuple[str, ...]]] = {
    "vendor/ort/ort-wasm-simd-threaded.wasm": (
        "71aef04959c5c1b6de461b6538e2058e306610034a85aad2742d0c7fd4533fe4",
        (
            "https://cdn.jsdelivr.net/npm/onnxruntime-web@1.22.0/dist/ort-wasm-simd-threaded.wasm",
            "https://unpkg.com/onnxruntime-web@1.22.0/dist/ort-wasm-simd-threaded.wasm",
        ),
    ),
}

_MAX_BYTES = 64 * 1024 * 1024
_lock = threading.Lock()


class AssetError(RuntimeError):
    pass


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _download(url: str, dest: str, want: str, timeout: float) -> None:
    """Download url to dest atomically; dest only appears if the hash matches."""
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(dest), prefix=".dl-")
    try:
        h = hashlib.sha256()
        total = 0
        req = urllib.request.Request(url, headers={"User-Agent": "llama-rpc-farm"})
        with urllib.request.urlopen(req, timeout=timeout) as resp, os.fdopen(fd, "wb") as out:
            fd = -1
            for chunk in iter(lambda: resp.read(1 << 20), b""):
                total += len(chunk)
                if total > _MAX_BYTES:
                    raise AssetError("download too large")
                h.update(chunk)
                out.write(chunk)
        if h.hexdigest() != want:
            raise AssetError("checksum mismatch")
        os.replace(tmp, dest)
        tmp = ""
    finally:
        if fd >= 0:
            os.close(fd)
        if tmp and os.path.exists(tmp):
            os.unlink(tmp)


def fetch(rel: str, dest: str, *, timeout: float = 120.0) -> str:
    """Make sure dest holds the pinned file for rel; download it if needed."""
    want, urls = ASSETS[rel]
    with _lock:
        if os.path.isfile(dest) and _sha256(dest) == want:
            return dest
        errors = []
        for url in urls:
            try:
                _download(url, dest, want, timeout)
                return dest
            except (OSError, ValueError, AssetError) as e:  # try the next mirror
                errors.append(f"{url.split('/')[2]}: {type(e).__name__}")
        raise AssetError("could not fetch " + rel + " (" + "; ".join(errors) + ")")


def locate(rel: str, static_dir: str, cache_dir: str) -> str:
    """Path to a verified copy: the one bundled with a release build if
    present, else a cached download (fetched now if missing)."""
    bundled = os.path.join(static_dir, *rel.split("/"))
    if os.path.isfile(bundled):
        return bundled
    return fetch(rel, os.path.join(cache_dir, *rel.split("/")))
