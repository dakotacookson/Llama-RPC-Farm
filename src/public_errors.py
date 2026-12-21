"""Turn an exception into a message that is safe to send to a browser or API client.

Exception text can carry file paths, hostnames, upstream response bodies or
internal state. Responses get a short message instead: what failed, a fixed
hint when the cause is a common one (timeout, refused connection, prompt too
large, ...), and an id. The full exception and traceback go to the farm log
under that id, so "upstream call failed: could not connect (log id 3f2a9c1e)"
can be looked up in the log. Hints are fixed strings picked by matching the
exception; no exception text is ever copied into the response.
"""

from __future__ import annotations

import secrets
import sys
import traceback

# (substrings matched case-insensitively against the exception, fixed hint)
_HINTS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("exceed_context_size", "exceeds the available context", "context size",
      "context window", "n_ctx", "prompt is too long", "too many tokens",
      "maximum context", "max context", "requested tokens exceed"),
     "the prompt is larger than the model's context window"),
    (("does not support image", "image input", "images are not supported",
      "image_url is not supported", "mmproj", "multimodal"),
     "this model does not accept images"),
    (("401", "unauthorized", "invalid api key", "invalid x-api-key",
      "authentication", "invalid_api_key"),
     "the credentials were rejected"),
    (("403", "forbidden", "permission denied", "access is denied"),
     "permission denied"),
    (("429", "rate limit", "rate_limit", "overloaded", "too many requests"),
     "the service is busy or rate limited"),
    (("loading model", "model is loading", "503", "service unavailable"),
     "the model or service is not ready yet"),
    (("timed out", "timeout", "deadline exceeded"),
     "the request timed out"),
    (("connection refused", "connecterror", "connect error", "cannot connect",
      "name or service not known", "nodename nor servname", "no route to host",
      "network is unreachable", "connection reset", "remote end closed",
      "remoteprotocolerror", "server disconnected"),
     "could not connect"),
    (("404", "not found", "no such file"),
     "not found"),
    (("no space left", "disk full"),
     "the disk is full"),
    (("badzipfile", "not a zip file", "zip file"),
     "not a valid zip file"),
    (("docker",),
     "Docker reported an error"),
)

_TYPE_HINTS: tuple[tuple[type, str], ...] = (
    (TimeoutError, "the request timed out"),
    (ConnectionError, "could not connect"),
    (FileNotFoundError, "not found"),
    (PermissionError, "permission denied"),
)


def log_id(exc: BaseException, where: str = "") -> str:
    """Log exc with its traceback; return the id it was logged under."""
    ref = secrets.token_hex(4)
    head = f"[error {ref}]" + (f" {where}:" if where else "")
    try:
        detail = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        print(f"{head} {detail.rstrip()}", file=sys.stderr, flush=True)
    except Exception:  # noqa: BLE001 - logging must never raise into a request
        pass
    return ref


def hint(exc: BaseException) -> str:
    """A fixed description of a common cause, or '' when none matches."""
    for typ, text in _TYPE_HINTS:
        if isinstance(exc, typ):
            return text
    try:
        low = (type(exc).__name__ + " " + str(exc)).lower()
    except Exception:  # noqa: BLE001
        return ""
    for markers, text in _HINTS:
        if any(m in low for m in markers):
            return text
    return ""


def public_error(exc: BaseException, what: str = "request failed", where: str = "") -> str:
    """Log exc; return '<what>[: <hint>] (log id <id>)' for the response."""
    ref = log_id(exc, where or what)
    h = hint(exc)
    return f"{what}{': ' + h if h else ''} (log id {ref})"
