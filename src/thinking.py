"""Thinking (reasoning) control for every model the Assistant can call.

One user-facing level per model: ``default`` (send nothing, the model's own
default), ``off``, ``low``, ``medium``, ``high`` or ``max``.

Backends spell this differently, and many reject spellings they do not know
(llama.cpp's Qwen4 template raises "Conflicting thinking settings" when
``enable_thinking:false`` meets the server's default ``reasoning_effort``).
So each backend gets a *ladder*: request patches tried in order, ending with
``{}`` (no thinking fields, i.e. the model default). A request that fails with
a thinking-shaped error moves one rung down and is sent again. The rung that
worked is remembered per (model, level) for this process, so later turns go
straight to it.

Cloud harness agents (ACP) expose their own select option in the
``thought_level`` category (Claude ``effort``, Codex ``reasoning_effort``).
``acp_value`` maps a level onto that option's values; agents without one keep
their default.
"""
from __future__ import annotations

import copy
import re
import threading

LEVELS = ("default", "off", "low", "medium", "high", "max")

# --- level selection -------------------------------------------------------


def normalize(value) -> str:
    """Return a known level, or "" for anything unknown/empty."""
    v = str(value or "").strip().lower()
    aliases = {"none": "off", "nothink": "off", "no": "off", "false": "off",
               "disabled": "off", "on": "high", "true": "high",
               "xhigh": "max", "ultra": "max", "min": "low",
               "minimal": "low", "med": "medium", "auto": "default"}
    v = aliases.get(v, v)
    return v if v in LEVELS else ""


def clean_map(value) -> dict:
    """Sanitize a ``{model_id: level}`` settings map (drops ``default``)."""
    out = {}
    if isinstance(value, dict):
        for k, v in list(value.items())[:400]:
            key = str(k or "").strip()[:200]
            lvl = normalize(v)
            if key and lvl and lvl != "default":
                out[key] = lvl
    return out


def level_for(settings: dict | None, model_id: str, override: str = "") -> str:
    """Effective level: request override, then per-model, then global."""
    lvl = normalize(override)
    if lvl:
        return lvl
    s = settings or {}
    per = s.get("thinking_by_model")
    if isinstance(per, dict):
        mid = str(model_id or "")
        lvl = normalize(per.get(mid))
        if not lvl and ":" in mid:
            # harness:<backend>:<model> also matches harness:<backend>.
            lvl = normalize(per.get(":".join(mid.split(":")[:2])))
        if lvl:
            return lvl
    return normalize(s.get("thinking_level")) or "default"


# --- request ladders -------------------------------------------------------


def _ctk(enable: bool, effort: str | None) -> dict:
    kw: dict = {"enable_thinking": enable, "thinking": enable}
    if effort:
        kw["reasoning_effort"] = effort
    return {"chat_template_kwargs": kw}


_LOCAL_EFFORT = {
    # Qwen4 accepts xhigh/high/low/off; gpt-oss low/medium/high. Unknown
    # values are rejected by strict templates, so the ladder steps through
    # the nearest spellings before dropping the effort entirely.
    "low": ["low"],
    "medium": ["medium", "low"],
    "high": ["high"],
    "max": ["xhigh", "max", "high"],
}

_API_EFFORT = {
    "low": ["low"],
    "medium": ["medium"],
    "high": ["high"],
    "max": ["xhigh", "max", "high"],
}


def ladder(level: str, kind: str = "local", base: str = "") -> list:
    """Request patches to try for ``level`` on a backend, best first.

    ``kind`` is ``local`` (llama.cpp via the farm gateway), ``ollama``
    (Ollama Cloud), ``openai`` (OpenAI-compatible provider) or
    ``anthropic``. The last rung is always ``{}`` (model default).
    """
    lvl = normalize(level) or "default"
    if lvl == "default":
        return [{}]
    kind = str(kind or "local").lower()
    try:
        from urllib.parse import urlparse
        host = (urlparse(str(base or "")).hostname or "").lower()
    except ValueError:
        host = ""
    rungs: list = []
    if kind == "local":
        if lvl == "off":
            rungs += [_ctk(False, "off"), _ctk(False, "none"),
                      _ctk(False, None)]
        else:
            rungs += [_ctk(True, e) for e in _LOCAL_EFFORT[lvl]]
            rungs.append(_ctk(True, None))
    elif kind == "ollama":
        if lvl == "off":
            rungs += [{"reasoning_effort": "none"}, {"think": False}]
        else:
            eff = "high" if lvl == "max" else lvl
            rungs += [{"reasoning_effort": eff}, {"think": True}]
    elif kind == "anthropic":
        budget = {"low": 2048, "medium": 8192, "high": 24576,
                  "max": 63999}.get(lvl, 0)
        if lvl == "off":
            rungs += [{"thinking": {"type": "disabled"}}]
        else:
            rungs += [{"thinking": {"type": "enabled",
                                    "budget_tokens": budget}},
                      {"reasoning_effort": "high" if lvl == "max" else lvl}]
    else:  # openai-compatible
        if host == "openrouter.ai" or host.endswith(".openrouter.ai"):
            if lvl == "off":
                rungs += [{"reasoning": {"enabled": False}},
                          {"reasoning": {"effort": "none"}}]
            else:
                rungs += [{"reasoning": {"effort": e}}
                          for e in _API_EFFORT[lvl]]
        else:
            if lvl == "off":
                rungs += [{"reasoning_effort": "none"},
                          {"reasoning_effort": "minimal"}]
            else:
                rungs += [{"reasoning_effort": e} for e in _API_EFFORT[lvl]]
        # OpenAI-compatible servers in front of llama.cpp/vLLM read the
        # chat template kwargs instead.
        rungs += ([_ctk(False, None)] if lvl == "off"
                  else [_ctk(True, None)])
    rungs.append({})
    return rungs


def apply(payload: dict, patch: dict) -> dict:
    """Return a copy of ``payload`` with ``patch`` merged in.

    Thinking fields from an earlier rung are removed first, and
    ``chat_template_kwargs`` is merged key by key so other kwargs survive.
    """
    out = dict(payload or {})
    for k in ("reasoning_effort", "reasoning", "think", "thinking"):
        out.pop(k, None)
    ctk = out.get("chat_template_kwargs")
    if isinstance(ctk, dict):
        ctk = {k: v for k, v in ctk.items()
               if k not in ("enable_thinking", "thinking",
                            "reasoning_effort")}
        if ctk:
            out["chat_template_kwargs"] = ctk
        else:
            out.pop("chat_template_kwargs", None)
    for k, v in (patch or {}).items():
        if k == "chat_template_kwargs" and isinstance(v, dict):
            merged = dict(out.get("chat_template_kwargs") or {})
            merged.update(copy.deepcopy(v))
            out[k] = merged
        else:
            out[k] = copy.deepcopy(v)
    return out


_ERR_RE = re.compile(
    r"think|reason|effort|template|jinja|chat_template_kwargs|"
    r"unsupported|not supported|unrecognized|unknown (?:field|param|arg)|"
    r"extra inputs|extra_forbidden|invalid (?:param|arg|value)|"
    r"unexpected (?:field|keyword|param)", re.I)


def is_thinking_error(status: int, text: str = "") -> bool:
    """True when a failed request looks like it rejected thinking fields."""
    try:
        status = int(status)
    except Exception:  # noqa: BLE001
        return False
    if status not in (400, 422, 500):
        return False
    return bool(_ERR_RE.search(str(text or "")))


class Plan:
    """Walks one request's ladder; shares the learned rung per model."""

    _learned: dict = {}
    _lock = threading.Lock()

    def __init__(self, model_id: str, level: str, kind: str = "local",
                 base: str = ""):
        self.model_id = str(model_id or "")
        self.level = normalize(level) or "default"
        self.kind = str(kind or "local")
        self.rungs = ladder(self.level, self.kind, base)
        self._key = (self.kind, str(base or ""), self.model_id, self.level)
        with self._lock:
            start = int(self._learned.get(self._key, 0))
        self.index = min(max(start, 0), len(self.rungs) - 1)

    @property
    def active(self) -> bool:
        return self.level != "default"

    @property
    def patch(self) -> dict:
        return self.rungs[self.index]

    @property
    def at_default(self) -> bool:
        return not self.rungs[self.index]

    def apply(self, payload: dict) -> dict:
        return apply(payload, self.patch) if self.active else payload

    def step_down(self, status: int, text: str = "") -> bool:
        """Move to the next rung after a thinking-shaped failure.

        Returns True when the caller should resend (a new rung exists).
        """
        if (not self.active or self.at_default
                or not is_thinking_error(status, text)):
            return False
        self.index += 1
        with self._lock:
            self._learned[self._key] = self.index
        return True

    def describe(self) -> str:
        if not self.active:
            return "default"
        if self.at_default:
            return f"{self.level} unsupported, using the model default"
        return f"{self.level} via {self.patch}"

    @classmethod
    def forget(cls) -> None:
        with cls._lock:
            cls._learned.clear()


# --- ACP harness agents ----------------------------------------------------

_ACP_IDS = ("effort", "reasoning_effort", "thought_level", "thinking",
            "reasoning", "thinking_level")

_ACP_PREF = {
    "off": ["off", "none", "disabled", "nothink", "no_think"],
    "low": ["low", "minimal"],
    "medium": ["medium", "default"],
    "high": ["high"],
    "max": ["max", "xhigh", "ultra", "high"],
}


def acp_option(config_options) -> dict:
    """The agent's thinking select option from ``configOptions``, or {}."""
    opts = [o for o in (config_options or []) if isinstance(o, dict)]
    for o in opts:
        if str(o.get("category") or "") == "thought_level":
            return o
    for o in opts:
        if str(o.get("id") or "").lower() in _ACP_IDS:
            return o
    return {}


def _option_values(opt: dict) -> list:
    vals = []
    for v in opt.get("options") or []:
        if isinstance(v, dict):
            val = v.get("value", v.get("id"))
            if val is not None:
                vals.append(str(val))
        elif v is not None:
            vals.append(str(v))
    return vals


def acp_value(level: str, opt: dict) -> str:
    """The option value for ``level``, or "" when the agent has no match."""
    lvl = normalize(level) or "default"
    if not opt or lvl == "default":
        return ""
    vals = _option_values(opt)
    low = {v.lower(): v for v in vals}
    for want in _ACP_PREF.get(lvl, []):
        if want in low:
            return low[want]
    return ""


def acp_values(config_options) -> list:
    """Levels a harness agent can honour (for the UI); [] = default only."""
    opt = acp_option(config_options)
    if not opt:
        return []
    return [lvl for lvl in LEVELS[1:] if acp_value(lvl, opt)]


async def acp_apply(acp, session_id: str, level: str, config_options,
                    state: dict | None = None) -> str:
    """Set a harness agent's thinking option for ``level``.

    ``config_options`` is the latest ``configOptions`` list (from
    ``session/new`` or a ``set_config_option`` result). ``state`` is a dict
    kept with a reused session: it remembers the agent's own starting value
    so choosing ``default`` again restores it. Returns a short status for
    logs; never raises.
    """
    state = state if isinstance(state, dict) else {}
    opt = acp_option(config_options)
    if not opt:
        return "agent has no thinking option, using its default"
    oid = str(opt.get("id") or "")
    # The stored option list is from session/new: track what we set since,
    # or a reused session would look unchanged and never be restored.
    state.setdefault("thinking_initial", str(opt.get("currentValue") or ""))
    current = str(state.get("thinking_current",
                            state.get("thinking_initial") or ""))
    lvl = normalize(level) or "default"
    target = (state.get("thinking_initial") or "" if lvl == "default"
              else acp_value(lvl, opt))
    if not target:
        return (f"{lvl} not offered by the agent ({oid}), using its default"
                if lvl != "default" else "default")
    if target == current:
        return f"{oid}={target}"
    try:
        await acp.set_config_option(session_id, oid, target)
    except Exception as e:  # noqa: BLE001
        return f"{oid}={target} failed ({e}), using the agent default"
    state["thinking_current"] = target
    return f"{oid}={target}"
