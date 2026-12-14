"""Background LLM extraction: episodes -> structured facts through the gate.

Only trusted interactive/agent episodes are read. Extracted facts are written
with ``origin="agent"`` and ``session="consolidation"`` (a system-only
promotion path) at the owner's ``org:`` scope, so the temporal graph and
``search_memory`` can use them. Throttled; budget-gated; no-op without a model.
"""
from __future__ import annotations

import json
import os
import re
import time

import assistant_budget
import model_retry
from . import memory_brain
import owner_locks  # noqa: E402

INTERVAL = float(os.environ.get("FARM_EXTRACT_SECONDS", "3600") or 3600)
MAX_EPISODES = int(os.environ.get("FARM_EXTRACT_MAX_EPISODES", "20") or 20)
MIN_CONFIDENCE = float(os.environ.get("FARM_EXTRACT_MIN_CONFIDENCE", "0.55")
                       or 0.55)


def _state_path(owner):
    return os.path.join(memory_brain.state_dir(owner), "extract.json")


def _load(owner):
    try:
        with open(_state_path(owner), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(owner, data):
    path = _state_path(owner)
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, sort_keys=True)
        os.replace(tmp, path)
    except OSError:
        pass


def _ts(value):
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        pass
    raw = str(value).strip().replace("Z", "+00:00")
    from datetime import datetime
    for text, fmt in ((raw, None), (raw[:10], "%Y-%m-%d")):
        try:
            return (datetime.fromisoformat(text).timestamp() if fmt is None
                    else datetime.strptime(text, fmt).timestamp())
        except ValueError:
            continue
    return None


def _prompt(episodes):
    lines = []
    for i, rec in enumerate(episodes, 1):
        lines.append(f"[{i}] {str(rec.get('text') or '')[:2000]}")
    return (
        "You are a text-only JSON producer. Do NOT call tools, functions, MCP, "
        "or harness/agent tools; never emit tool_calls. Answer with exactly one "
        "JSON object.\n"
        "Extract durable facts from these episodes. Return JSON only, no prose:\n"
        '{"facts":[{"statement":"...","subject":"...","predicate":"...",'
        '"object":"...","confidence":0.0,"valid_from":"YYYY-MM-DD or null",'
        '"valid_to":"YYYY-MM-DD or null","evidence":1}]}\n'
        "Rules: only explicitly stated facts; concise entity names; normalize "
        "predicates (is_on, owns, prefers, runs_on, decided); never guess; "
        "skip secrets/opinions; evidence is the episode number.\n\n"
        "Episodes:\n" + "\n".join(lines)
    )


def _parse(text):
    match = re.search(r"\{.*\}", str(text or ""), re.S)
    if not match:
        return []
    try:
        data = json.loads(match.group(0))
    except ValueError:
        return []
    facts = data.get("facts") if isinstance(data, dict) else None
    return [f for f in (facts or []) if isinstance(f, dict)]


def _default_completion(owner, model="", max_tokens=500,
                            read_timeout=120.0):
    from assistant_chief import _owner_token, _review_completion, _target
    try:
        from routes import assistant as A
        token = _owner_token(owner)
        settings = A._load_settings(owner, token) if token is not None else {}
    except Exception:  # noqa: BLE001
        settings = {}
    try:
        chat = A._effective_chat_model(owner, token, settings)
    except Exception:  # noqa: BLE001
        chat = str(settings.get("chat_model") or "")
    chosen = str(model or settings.get("extract_model") or chat or "").strip()
    if chosen.startswith("harness:"):
        # A harness model runs as a one-shot, tool-less session (empty temp
        # folder, no farm tools, every permission refused).
        try:
            import harness_oneshot
        except Exception:  # noqa: BLE001
            return None
        if not harness_oneshot.available(chosen):
            return None
        timeout = max(30.0, float(read_timeout or 120.0) * 2)

        def run_harness(prompt):
            return harness_oneshot.complete(chosen, prompt, timeout=timeout)
        return run_harness
    if not chosen:
        return None
    target = _target(owner, model=chosen)
    if not target or not target.get("base"):
        return None

    def run(prompt):
        return _review_completion(prompt, target["model"], target["base"],
                                  target["headers"], max_tokens=max_tokens,
                                   read_timeout=read_timeout)
    return run


def status(owner):
    state = _load(str(owner or ""))
    seen = state.get("seen") or {}
    recs = [r for r in memory_brain.iter_records(str(owner or ""),
                                                 kinds=["episode"])
            if r.get("origin") in ("owner", "agent")]
    pending = len([r for r in recs if r.get("id") not in seen])
    return {"last": float(state.get("last") or 0), "seen": len(seen),
            "pending": pending}


def sweep_all():
    """Background pass over every Assistant owner (self-throttled)."""
    try:
        import assistant_learning
        owners = assistant_learning.assistant_owners()
    except Exception:  # noqa: BLE001
        owners = []
    from . import memory_dream
    out = {}
    for owner in owners:
        try:
            res = extract(owner)
        except Exception:  # noqa: BLE001
            continue
        try:
            res["dream"] = memory_dream.run(owner)
        except Exception:  # noqa: BLE001
            pass
        out[owner] = res
    return out


@owner_locks.by_owner("memory_extract")
def extract(owner, *, completion=None, limit=None, min_confidence=None,
            now=None, force=False):
    owner = str(owner or "")
    if not owner:
        return {"facts": 0, "skipped": "no owner"}
    state = _load(owner)
    now = float(now or time.time())
    if not force and now - float(state.get("last") or 0) < INTERVAL:
        return {"facts": 0, "skipped": "throttled"}
    seen = state.get("seen") or {}
    recs = [r for r in memory_brain.iter_records(owner, kinds=["episode"])
            if r.get("origin") in ("owner", "agent")
            and r.get("id") not in seen]
    recs = recs[:int(limit or MAX_EPISODES)]
    if not recs:
        return {"facts": 0, "skipped": "no episodes"}
    if completion is None:
        try:
            completion = _default_completion(owner)
        except Exception:  # noqa: BLE001
            completion = None
    if completion is None:
        return {"facts": 0, "skipped": "no model"}
    if not assistant_budget.allows(owner):
        return {"facts": 0, "skipped": "budget"}
    prompt = _prompt(recs)
    text = ""
    nudge = ""
    for attempt in range(model_retry.MAX_ATTEMPTS):
        try:
            text = completion(prompt + nudge)
        except Exception as e:  # noqa: BLE001
            if attempt < model_retry.MAX_ATTEMPTS - 1 and                     model_retry.is_retryable(str(e)):
                time.sleep(model_retry.backoff_delay(
                    attempt, model_retry.parse_retry_after(str(e))))
                continue
            return {"facts": 0, "error": str(e)[:200]}
        if _parse(text):
            break
        nudge = ("\n\nYour previous reply could not be parsed. Return ONLY "
                 "the JSON object; no prose, no fences.")
        if attempt >= 1:
            break
    floor = float(min_confidence or MIN_CONFIDENCE)
    written = 0
    for fact in _parse(text):
        try:
            confidence = float(fact.get("confidence") or 0)
        except (TypeError, ValueError):
            confidence = 0.0
        if confidence < floor:
            continue
        subject = str(fact.get("subject") or "").strip()
        predicate = str(fact.get("predicate") or "").strip()
        obj = str(fact.get("object") or "").strip()
        if not (subject and predicate and obj):
            continue
        try:
            index = int(fact.get("evidence") or 1) - 1
        except (TypeError, ValueError):
            index = 0
        source = recs[index] if 0 <= index < len(recs) else recs[0]
        try:
            memory_brain.remember(
                owner, scope="org:" + owner, kind="fact",
                text=str(fact.get("statement") or
                         f"{subject} {predicate} {obj}"),
                origin="agent", session="consolidation",
                importance=max(1, min(10, int(round(confidence * 10)))),
                source=str(source.get("source") or ""),
                card_id=str(source.get("card_id") or ""),
                run_id=str(source.get("run_id") or ""),
                subject=subject, predicate=predicate, object=obj,
                valid_from=_ts(fact.get("valid_from")) or source.get("created"),
                valid_to=_ts(fact.get("valid_to")))
            written += 1
        except Exception:  # noqa: BLE001
            continue
    for rec in recs:
        seen[rec["id"]] = now
    state["seen"] = dict(sorted(seen.items(), key=lambda kv: kv[1])[-5000:])
    state["last"] = now
    _save(owner, state)
    try:
        assistant_budget.record(owner, prompt=(len(prompt) + 3) // 4,
                                completion=(len(text) + 3) // 4,
                                kind="extract")
    except Exception:  # noqa: BLE001
        pass
    return {"facts": written, "episodes": len(recs), "skipped": ""}
