"""Tiny local sentence embedder for standalone memory.

SPEC-COMPANION-STANDALONE-MODE-001 phase 5 ("local embedding"). No model is
vendored: ``download()`` fetches the quantized ONNX export of
``sentence-transformers/all-MiniLM-L6-v2`` (Xenova, Apache-2.0, ~23 MB) and its
tokenizer into ``model_dir()``. Embeddings are mean-pooled over the attention
mask and L2-normalized (384 dims), matching sentence-transformers.

Exposed to the Harness as the embedding model id :data:`MODEL_ID`;
``ingest.embed_texts`` routes that id here, so document memory works with no
llama-swap and no provider.
"""
from __future__ import annotations

import hashlib
import os
import threading

from . import config

MODEL_ID = "local:all-minilm-l6-v2"
DIM = 384
_REPO = "https://huggingface.co/Xenova/all-MiniLM-L6-v2/resolve/main/"
MODEL_URLS = {
    "model.onnx": _REPO + "onnx/model_quantized.onnx",
    "tokenizer.json": _REPO + "tokenizer.json",
}
# Pinned: a changed upstream file is refused rather than silently loaded.
SHA256 = {
    "model.onnx": "afdb6f1a0e45b715d0bb9b11772f032c399babd23bfc31fed1c170afc848bdb1",
    "tokenizer.json": "da0e79933b9ed51798a3ae27893d3c5fa4a201126cef75586296df9b4d2c62a0",
}
MAX_BYTES = 200 * 1024 * 1024

_LOCK = threading.Lock()
_SESSION = None
_TOKENIZER = None


def model_dir() -> str:
    return os.environ.get("FARM_EMBED_MODEL") or os.path.join(
        config.config_dir(), "embed")


def available() -> bool:
    base = model_dir()
    if not all(os.path.isfile(os.path.join(base, n)) for n in MODEL_URLS):
        return False
    try:
        import onnxruntime  # noqa: F401
        import tokenizers  # noqa: F401
    except Exception:  # noqa: BLE001
        return False
    return True


def reset() -> None:
    global _SESSION, _TOKENIZER
    with _LOCK:
        _SESSION = None
        _TOKENIZER = None


def _ensure():
    global _SESSION, _TOKENIZER
    with _LOCK:
        if _SESSION is not None:
            return _SESSION, _TOKENIZER
        if not available():
            raise RuntimeError(
                "local embedding model is not downloaded (Harness Settings → "
                "Memory → Download local embedding model)")
        import onnxruntime as ort
        from tokenizers import Tokenizer
        base = model_dir()
        tok = Tokenizer.from_file(os.path.join(base, "tokenizer.json"))
        tok.enable_truncation(max_length=256)
        tok.enable_padding(pad_id=0, pad_token="[PAD]")
        _SESSION = ort.InferenceSession(os.path.join(base, "model.onnx"),
                                        providers=["CPUExecutionProvider"])
        _TOKENIZER = tok
        return _SESSION, _TOKENIZER


def embed(texts: list) -> list:
    """Embed texts synchronously (call via a thread from async code)."""
    import numpy as np
    texts = [str(t or "") for t in (texts or [])]
    if not texts:
        return []
    session, tok = _ensure()
    enc = tok.encode_batch(texts)
    ids = np.array([e.ids for e in enc], dtype=np.int64)
    mask = np.array([e.attention_mask for e in enc], dtype=np.int64)
    feeds = {"input_ids": ids, "attention_mask": mask}
    names = {i.name for i in session.get_inputs()}
    if "token_type_ids" in names:
        feeds["token_type_ids"] = np.zeros_like(ids)
    hidden = session.run(None, feeds)[0]  # [batch, seq, dim]
    m = mask[..., None].astype(np.float32)
    pooled = (hidden * m).sum(axis=1) / np.clip(m.sum(axis=1), 1e-9, None)
    norm = np.linalg.norm(pooled, axis=1, keepdims=True)
    pooled = pooled / np.clip(norm, 1e-12, None)
    return pooled.astype(float).tolist()


async def download(force: bool = False) -> dict:
    """Download the ONNX model + tokenizer into model_dir()."""
    import httpx
    base = model_dir()
    os.makedirs(base, exist_ok=True)
    files = {}
    for name, url in MODEL_URLS.items():
        target = os.path.join(base, name)
        if os.path.exists(target) and not force:
            files[name] = os.path.getsize(target)
            continue
        tmp = target + ".part"
        sha = hashlib.sha256()
        size = 0
        async with httpx.AsyncClient(
                timeout=httpx.Timeout(connect=20.0, read=600.0,
                                      write=60.0, pool=60.0),
                follow_redirects=True) as client:
            async with client.stream("GET", url) as resp:
                resp.raise_for_status()
                with open(tmp, "wb") as f:
                    async for chunk in resp.aiter_bytes():
                        size += len(chunk)
                        if size > MAX_BYTES:
                            raise RuntimeError(f"{name} is larger than expected")
                        sha.update(chunk)
                        f.write(chunk)
        if sha.hexdigest() != SHA256[name]:
            os.unlink(tmp)
            raise RuntimeError(f"{name} failed its integrity check")
        os.replace(tmp, target)
        files[name] = size
    reset()
    return {"ok": True, "available": available(), "dir": base,
            "model": MODEL_ID, "files": files}


def status() -> dict:
    return {"model": MODEL_ID, "available": available(), "dir": model_dir(),
            "dim": DIM}
