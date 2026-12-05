"""Tiny local cross-encoder reranker with a lexical fallback.

Optional ONNX model (no model is vendored). Point `FARM_RERANK_MODEL` at a
directory containing `model.onnx` + `tokenizer.json`, e.g. an exported
`cross-encoder/ms-marco-MiniLM-L-6-v2` (~22M params, ~90 MB). When ONNX Runtime
or the model is absent, a deterministic token-coverage reranker is used, so the
retrieval pipeline still works with zero extra footprint.

`rerank(query, texts)` returns {"order": [indices], "scores": [...], "method"}.
"""
from __future__ import annotations

import os
import re

from . import config

_SESSION = None
_TOKENIZER = None
_STATE = None  # None = unknown, False = unavailable, True = ready


def model_dir() -> str:
    return os.environ.get("FARM_RERANK_MODEL") or os.path.join(
        config.config_dir(), "rerank")


MODEL_URLS = {
    "model.onnx": ("https://huggingface.co/Xenova/ms-marco-MiniLM-L-6-v2/"
                   "resolve/main/onnx/model.onnx"),
    "tokenizer.json": ("https://huggingface.co/Xenova/ms-marco-MiniLM-L-6-v2/"
                       "resolve/main/tokenizer.json"),
}
MAX_BYTES = 300 * 1024 * 1024


def reset() -> None:
    """Forget the loaded model/session (after a download or model change)."""
    global _SESSION, _TOKENIZER, _STATE
    _SESSION = None
    _TOKENIZER = None
    _STATE = None


async def download(force: bool = False):
    """Download the optional ONNX model + tokenizer into model_dir()."""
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
        try:
            async with httpx.AsyncClient(
                    timeout=httpx.Timeout(connect=20.0, read=600.0,
                                          write=60.0, pool=60.0),
                    follow_redirects=True) as client:
                async with client.stream("GET", url) as resp:
                    resp.raise_for_status()
                    total = int(resp.headers.get("content-length") or 0)
                    if total and total > MAX_BYTES:
                        raise RuntimeError("model file too large")
                    size = 0
                    with open(tmp, "wb") as f:
                        async for chunk in resp.aiter_bytes(65536):
                            size += len(chunk)
                            if size > MAX_BYTES:
                                raise RuntimeError("model file too large")
                            f.write(chunk)
            os.replace(tmp, target)
            files[name] = os.path.getsize(target)
        except Exception:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
    reset()
    return {"ok": True, "dir": base, "files": files,
            "available": available()}


def available() -> bool:
    global _STATE
    if _STATE is not None:
        return _STATE
    base = model_dir()
    ok = (os.path.isfile(os.path.join(base, "model.onnx"))
          and os.path.isfile(os.path.join(base, "tokenizer.json")))
    if ok:
        try:
            import onnxruntime  # noqa: F401
            import tokenizers  # noqa: F401
        except Exception:  # noqa: BLE001
            ok = False
    _STATE = ok
    return ok


def _ensure():
    global _SESSION, _TOKENIZER
    if _SESSION is not None and _TOKENIZER is not None:
        return True
    if not available():
        return False
    try:
        import onnxruntime as ort
        from tokenizers import Tokenizer
        base = model_dir()
        _TOKENIZER = Tokenizer.from_file(os.path.join(base, "tokenizer.json"))
        _TOKENIZER.enable_truncation(max_length=512)
        _TOKENIZER.enable_padding(pad_id=0, pad_token="[PAD]")
        _SESSION = ort.InferenceSession(
            os.path.join(base, "model.onnx"),
            providers=["CPUExecutionProvider"])
        return True
    except Exception:  # noqa: BLE001
        _SESSION = None
        _TOKENIZER = None
        return False


def _tokens(text) -> set:
    return {t for t in re.findall(r"[a-z0-9_]+", str(text or "").lower())
            if len(t) >= 2}


def _lexical(query, texts):
    q = _tokens(query)
    scores = []
    for text in texts:
        if not q:
            scores.append(0.0)
            continue
        scores.append(len(q & _tokens(text)) / float(len(q)))
    return scores


def _onnx_scores(query, texts):
    if not _ensure():
        return None
    try:
        import numpy as np
        enc = _TOKENIZER.encode_batch([(query, text) for text in texts])
        ids = np.asarray([e.ids for e in enc], dtype=np.int64)
        mask = np.asarray([e.attention_mask for e in enc], dtype=np.int64)
        feeds = {}
        for inp in _SESSION.get_inputs():
            name = inp.name.lower()
            if "attention" in name:
                feeds[inp.name] = mask
            elif "token_type" in name:
                feeds[inp.name] = np.zeros_like(ids)
            else:
                feeds[inp.name] = ids
        out = np.asarray(_SESSION.run(None, feeds)[0])
        out = out.reshape(len(texts), -1)
        if out.shape[1] == 1:
            logits = out[:, 0]
            return (1.0 / (1.0 + np.exp(-logits))).astype(float).tolist()
        shifted = np.exp(out - out.max(axis=1, keepdims=True))
        probs = shifted / shifted.sum(axis=1, keepdims=True)
        return probs[:, -1].astype(float).tolist()
    except Exception:  # noqa: BLE001
        return None


def rerank(query, texts, *, top_k=None):
    texts = [str(t) for t in (texts or [])]
    if not texts:
        return {"order": [], "scores": [], "method": "none"}
    scores = _onnx_scores(query, texts)
    method = "onnx"
    if scores is None:
        scores = _lexical(query, texts)
        method = "lexical"
    order = sorted(range(len(texts)), key=lambda i: (-scores[i], i))
    if top_k:
        order = order[:max(1, int(top_k))]
    return {"order": order,
            "scores": [round(float(s), 6) for s in scores],
            "method": method}
