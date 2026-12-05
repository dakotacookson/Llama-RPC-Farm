"""Shared retry policy for upstream model calls.

Both the assistant tool loop and the model warm-up path used to carry their
own ad-hoc ``for attempt in range(3)`` / fixed-delay logic. Keeping one policy
here means a transient provider blip (429, 5xx, timeout, dropped connection)
is handled the same way everywhere, with bounded exponential backoff, jitter,
and an honored-but-capped ``Retry-After``.
"""
from __future__ import annotations

import random
import re

# Total attempts (first try + retries).
MAX_ATTEMPTS = 5
BASE_DELAY = 0.5
MAX_DELAY = 15.0

# Substrings that mark a transport/provider error as worth retrying. Kept
# intentionally broad and lowercase-matched.
RETRYABLE_MARKERS = (
    "parse tool call", "parse_error", "invalid string", "failed to parse",
    "(429", " 429", "(500", " 500", "(502", " 502", "(503", " 503",
    "(504", " 504", "timeout", "timed out", "connection", "connect",
    "temporarily", "overloaded", "rate limit", "unavailable", "reset by peer",
)

_RETRY_AFTER_HDR = re.compile(r"retry-after\s*[:=]\s*(\d+(?:\.\d+)?)", re.I)
_RETRY_AFTER_JSON = re.compile(r'"retry_after"\s*:\s*(\d+(?:\.\d+)?)', re.I)


def is_retryable(msg: str) -> bool:
    m = str(msg).lower()
    return any(s in m for s in RETRYABLE_MARKERS)


def parse_retry_after(msg: str) -> float | None:
    """Return a server-requested delay in seconds, if the error carries one."""
    text = str(msg or "").strip()
    try:
        bare = float(text)
        return bare if bare > 0 else None
    except (TypeError, ValueError):
        pass
    for rx in (_RETRY_AFTER_HDR, _RETRY_AFTER_JSON):
        mo = rx.search(text)
        if mo:
            try:
                val = float(mo.group(1))
            except (TypeError, ValueError):
                continue
            if val > 0:
                return val
    return None


def backoff_delay(attempt: int, retry_after: float | None = None) -> float:
    """Jittered exponential backoff for a zero-based attempt index."""
    if retry_after is not None and retry_after > 0:
        return min(float(retry_after), MAX_DELAY)
    attempt = max(0, int(attempt))
    delay = min(MAX_DELAY, BASE_DELAY * (2 ** attempt))
    # Full jitter keeps a farm of clients from retrying in lockstep.
    return delay + random.uniform(0, delay / 2)
