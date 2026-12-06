"""Route ``prov:<provider>:<model>`` ids to their OpenAI-compatible provider.

SPEC-COMPANION-STANDALONE-MODE-001 phase 4. Chat already streams to a
provider; embeddings (memory/ingest), the memory router and internal
completions used to post every model to the llama-swap gateway, which does
not run in standalone. Call sites ask :func:`target` first: a provider model
gets the provider's URL, auth header and bare model name; anything else keeps
the existing gateway path.

Provider records are per user and encrypted with the caller's key, so the
resolver needs an identity. Request handlers bind it (``bind``, done by an
assistant router dependency); background work in standalone falls back to the
local profile, the only identity there.
"""
from __future__ import annotations

import contextvars
import hashlib

_IDENTITY: contextvars.ContextVar = contextvars.ContextVar(
    "provider_identity", default=None)
# fn(owner, key, model_id) -> provider dict | None; set by routes.assistant
_RESOLVER = None


def set_resolver(fn) -> None:
    global _RESOLVER
    _RESOLVER = fn


def bind(owner: str, key: str) -> None:
    _IDENTITY.set((owner, key))


def is_provider_model(model: str) -> bool:
    return str(model or "").startswith("prov:")


def _identity():
    ident = _IDENTITY.get()
    if ident:
        return ident
    try:
        import standalone
        if standalone.enabled():
            key = standalone.profile_key()
            if key:
                return (hashlib.sha256(("assistant:" + key).encode())
                        .hexdigest()[:16], key)
    except Exception:
        pass
    return None


def resolve(model: str):
    """Provider record for a ``prov:`` id, or None."""
    if not is_provider_model(model) or _RESOLVER is None:
        return None
    ident = _identity()
    if not ident:
        return None
    try:
        return _RESOLVER(ident[0], ident[1], model)
    except Exception:
        return None


def _base(base: str) -> str:
    b = str(base or "").strip().rstrip("/")
    if b.endswith("/chat/completions"):
        b = b[:-len("/chat/completions")]
    if b.endswith(("/v1", "/openai", "/v1beta/openai", "/api/v1")):
        return b
    return b + "/v1"


def url_for(prov: dict, path: str) -> str:
    """``path`` is the OpenAI path as the gateway knows it ("/v1/...")."""
    p = str(path or "")
    if p.startswith("/v1/"):
        p = p[3:]
    return _base(prov.get("base_url")) + p


def headers_for(prov: dict) -> dict:
    h = {"content-type": "application/json"}
    key = str(prov.get("api_key") or "")
    if key:
        h["authorization"] = "Bearer " + key
    return h


class ProviderUnavailable(RuntimeError):
    """A ``prov:`` id that no saved provider (or model) matches."""


def target(model: str, path: str):
    """(url, headers, model_name) for a provider model, else None.

    Raises ProviderUnavailable for a ``prov:`` id that is not configured, so
    callers never send it to the gateway.
    """
    if not is_provider_model(model):
        return None
    prov = resolve(model)
    if not prov:
        raise ProviderUnavailable(
            f"model {model} is not available: add or fix its provider in "
            "Harness Settings → Providers")
    return url_for(prov, path), headers_for(prov), str(prov.get("model") or "")


def describe(prov: dict) -> str:
    return f"{prov.get('id') or 'provider'} ({prov.get('base_url') or '?'})"
