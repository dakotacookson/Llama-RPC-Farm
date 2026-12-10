"""Dream: two-tier memory consolidation inside the memory subsystem.

Short-term tier = the brain's bounded core block ``MEMORY`` (current, high-
salience user info/preferences; strictly capped, so old items are forced out
into long-term). Long-term tier = the brain's ``mem`` table + episodes.

On an interval (opt-in) it reasons over recent chat sessions AND the brain,
decides what is still current (short-term), what is durable (long-term), and
which previous short-term items to evict into long-term. It never raises:
it returns a report dict.
"""
from __future__ import annotations

import json
import os
import time

import assistant_budget
from . import memory_brain

INTERVAL = float(os.environ.get("FARM_DREAM_SECONDS", "86400") or 86400)
MAX_RECORDS = int(os.environ.get("FARM_DREAM_MAX_RECORDS", "300") or 300)
MAX_CHARS = int(os.environ.get("FARM_DREAM_MAX_CHARS", "60000") or 60000)
MIN_RECORDS = int(os.environ.get("FARM_DREAM_MIN_RECORDS", "3") or 3)
MAX_TOKENS = int(os.environ.get("FARM_DREAM_MAX_TOKENS", "0") or 0)
READ_TIMEOUT = float(os.environ.get("FARM_DREAM_READ_TIMEOUT", "0") or 0)
MAX_INDEX_CHARS = int(os.environ.get("FARM_DREAM_INDEX_CHARS", "16000") or 16000)
# Short-term tier is deliberately small so it forces eviction to long-term.
SHORT_MAX = int(os.environ.get("FARM_DREAM_SHORT_MAX", "4000") or 4000)
SHORT_ITEMS = int(os.environ.get("FARM_DREAM_SHORT_ITEMS", "12") or 12)
CHAT_SESSIONS = int(os.environ.get("FARM_DREAM_CHAT_SESSIONS", "20") or 20)
CHAT_MSGS = int(os.environ.get("FARM_DREAM_CHAT_MSGS", "40") or 40)
CHAT_CHARS = int(os.environ.get("FARM_DREAM_CHAT_CHARS", "40000") or 40000)
LOCK_TTL = 3600.0


def _settings(owner):
    try:
        import assistant_chief
        from routes import assistant as A
        tok = assistant_chief._owner_token(str(owner))
        if tok is not None:
            return A._load_settings(str(owner), tok) or {}
    except Exception:
        pass
    return {}


def enabled(owner="") -> bool:
    env = os.environ.get("FARM_AUTO_DREAM")
    if env is not None and str(env).strip() != "":
        return str(env).strip().lower() in ("1", "true", "yes", "on")
    if owner:
        s = _settings(str(owner))
        if "auto_dream_enabled" in s:
            return bool(s.get("auto_dream_enabled"))
    try:
        import yaml
        import settings_store
        with open(settings_store.SETTINGS_FILE, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        return bool(data.get("auto_dream_enabled", False))
    except Exception:
        return False


def _interval(owner="") -> float:
    if owner:
        s = _settings(str(owner))
        try:
            hours = float(s.get("dream_interval_hours") or 0)
            if hours > 0:
                return max(3600.0, min(168.0 * 3600.0, hours * 3600.0))
        except (TypeError, ValueError):
            pass
    return INTERVAL


def _model(owner="") -> str:
    if not owner:
        return ""
    try:
        return str(_settings(str(owner)).get("dream_model") or "").strip()
    except Exception:
        return ""


def _state_path(owner):
    return os.path.join(memory_brain.state_dir(owner), "dream.json")


def _load(owner):
    try:
        with open(_state_path(owner), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(owner, data):
    try:
        p = _state_path(owner)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, sort_keys=True)
        os.replace(tmp, p)
    except OSError:
        pass


def _index_path(owner):
    return os.path.join(memory_brain._dirs(owner)["core"], "MEMORY.md")


def _lock(owner):
    path = os.path.join(memory_brain.state_dir(owner), "dream.lock")
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        try:
            age = time.time() - os.path.getmtime(path)
        except OSError:
            age = LOCK_TTL + 1
        if age <= LOCK_TTL:
            return None
        try:
            os.unlink(path)
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except OSError:
            return None
    except OSError:
        return None
    try:
        os.write(fd, str(os.getpid()).encode())
    finally:
        os.close(fd)
    return path


def _unlock(path):
    if path:
        try:
            os.unlink(path)
        except OSError:
            pass


def _chats(owner):
    """Decrypted chat sessions for an owner (best effort)."""
    try:
        import assistant_chief
        from routes import assistant as A
        tok = assistant_chief._owner_token(str(owner))
        if tok is None:
            return []
        data = A._read_store(str(owner), tok) or {}
        chats = data.get("conversations")
        if not chats:
            chats = data.get("chats")
        if isinstance(chats, dict):
            chats = list(chats.values())
        return chats if isinstance(chats, list) else []
    except Exception:
        return []


def _chat_text(chats):
    out, used = [], 0
    for c in (chats or [])[:CHAT_SESSIONS]:
        title = str(c.get("title") or c.get("id") or "chat")[:80]
        msgs = (c.get("messages") or [])[-CHAT_MSGS:]
        block = [f"## {title}"]
        for m in msgs:
            role = str(m.get("role") or "")
            if role not in ("user", "assistant"):
                continue
            txt = " ".join(str(m.get("content") or "").split())
            if not txt:
                continue
            block.append(f"{role}: {txt[:1200]}")
        text = "\n".join(block)
        if used + len(text) > CHAT_CHARS:
            break
        out.append(text)
        used += len(text)
    return "\n\n".join(out)


def status(owner):
    owner = str(owner or "")
    st = _load(owner)
    try:
        stats = memory_brain.stats(owner)
    except Exception:
        stats = {}
    try:
        from . import memory_extract as _ex
        ex = _ex.status(owner)
    except Exception:
        ex = {}
    try:
        short = memory_brain.core_get(owner, "MEMORY")
    except Exception:
        short = ""
    last = float(st.get("last") or 0)
    iv = _interval(owner)
    return {
        "enabled": enabled(owner),
        "model": _model(owner),
        "interval": iv,
        "last_dream_at": last,
        "last_report": st.get("report") or {},
        "next_due": (last + iv) if last else 0,
        "memories": stats.get("active"),
        "episodes": stats.get("episodes"),
        "pending_episodes": ex.get("pending"),
        "short_term_chars": len(short or ""),
        "short_term_max": SHORT_MAX,
        "index_path": _index_path(owner) if owner else "",
    }


def _prompt(records, chat_text):
    lines, used = [], 0
    for r in records:
        text = str(r.get("text") or "")[:600]
        if not text:
            continue
        line = f"[{str(r.get('id') or '')[:8]}] {r.get('kind')}: {text}"
        if used + len(line) > MAX_CHARS:
            break
        lines.append(line)
        used += len(line)
    return (
        "You consolidate the user's memory. Maintain TWO tiers:\n"
        "- SHORT-TERM: current, high-salience preferences and facts about the "
        "user. Strictly limited; keep only what is truly current/relevant.\n"
        "- LONG-TERM: durable archive for everything else.\n"
        "Review the memory records and recent chat transcripts. Decide what is "
        "still current (short_term), what is durable (long_term), and which "
        "PREVIOUS short-term items are no longer current (evict -> long_term).\n"
        "Reply with ONE JSON object and nothing else (no prose, no fences):\n"
        '{"summary":"2-4 sentences",'
        '"short_term":[{"text":"current preference/fact","confidence":0.0,'
        '"basis":["<id or chat>"]}],'
        '"long_term":[{"text":"durable fact","confidence":0.0,'
        '"basis":["<id>"]}],'
        '"evict":[{"text":"old short-term item no longer current"}],'
        '"links":[{"a":"<id>","b":"<id>","why":"..."}],'
        '"questions":["..."]}\n'
        f"Rules: short_term <= {SHORT_ITEMS} concise standalone items; prefer "
        "current, general user preferences/identity over chatter; long_term = "
        "durable facts; evict = previous short-term items that are stale or "
        "superseded (they are preserved in long_term); ground in the inputs; "
        "never include secrets; no chatter. Output valid JSON only.\n\n"
        "Memory records:\n" + "\n".join(lines) +
        ("\n\nRecent chat transcripts:\n" + chat_text
         if chat_text else "\n\nRecent chat transcripts: (none)"))


def _parse(text):
    s = str(text or "").strip()
    if not s:
        return {}
    import re as _re
    fence = _re.search(r"```(?:json)?\s*(\{.*?\})\s*```", s, _re.S)
    candidates = []
    if fence:
        candidates.append(fence.group(1))
    i = s.find("{")
    if i >= 0:
        depth = 0
        for j in range(i, len(s)):
            ch = s[j]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    candidates.append(s[i:j + 1])
                    break
        if depth != 0:
            candidates.append(s[i:])
    candidates.append(s[s.find("{"):s.rfind("}") + 1] if "{" in s else "")
    for cand in candidates:
        if not cand:
            continue
        try:
            v = json.loads(cand)
            if isinstance(v, dict):
                return v
        except ValueError:
            continue
    return {}


def _items(report, key):
    out = []
    for x in (report.get(key) or []):
        t = x.get("text") if isinstance(x, dict) else x
        t = str(t or "").strip()
        if t:
            out.append(t)
    return out


def _prev_short(owner):
    """Bullet items from the previous short-term core block."""
    text = memory_brain.core_get(owner, "MEMORY")
    items = []
    in_short = False
    for line in str(text or "").splitlines():
        low = line.strip().lower()
        if low.startswith("## "):
            in_short = "short" in low
            continue
        if in_short and line.strip().startswith(("- ", "* ")):
            items.append(line.strip()[2:].strip())
    return items


def _write_short(owner, report):
    items = _items(report, "short_term")[:SHORT_ITEMS]
    if not items:
        return ""
    summary = str(report.get("summary") or "").strip()
    lines = ["# MEMORY", "", "## Short-term (current)"]
    if summary:
        lines += ["", summary]
    for t in items:
        lines.append("- " + t[:500])
    body = "\n".join(lines)[:SHORT_MAX]
    try:
        memory_brain.core_set(owner, "MEMORY", body, limit=SHORT_MAX)
    except Exception:
        return ""
    return _index_path(owner)


def run(owner, completion=None, force=False, now=None):
    owner = str(owner or "")
    if not owner:
        return {"ok": False, "skipped": "no owner"}
    if not force and not enabled(owner):
        return {"ok": False, "skipped": "disabled"}
    now = float(now or time.time())
    iv = _interval(owner)
    st = _load(owner)
    if not force and now - float(st.get("last") or 0) < iv:
        return {"ok": False, "skipped": "throttled"}
    model = _model(owner)
    if str(model).startswith("harness:"):
        return {"ok": False,
                "skipped": "harness model not supported for dream; "
                           "pick a farm/cloud model"}
    lock = _lock(owner)
    if lock is None:
        return {"ok": False, "skipped": "locked"}
    try:
        records = memory_brain.iter_records(owner)
        records = sorted(records, key=lambda r: float(r.get("created") or 0),
                         reverse=True)[:MAX_RECORDS]
        chats = _chats(owner)
        chat_text = _chat_text(chats)
        if len(records) < MIN_RECORDS and not chat_text:
            return {"ok": False, "skipped": "few memories"}
        if completion is None:
            try:
                from . import memory_extract as _ex
                completion = _ex._default_completion(
                    owner, model=model, max_tokens=MAX_TOKENS,
                    read_timeout=READ_TIMEOUT)
            except Exception:
                completion = None
        if completion is None:
            return {"ok": False, "skipped": "no model"}
        try:
            if not assistant_budget.allows(owner):
                return {"ok": False, "skipped": "budget"}
        except Exception:
            pass
        try:
            text = completion(_prompt(records, chat_text))
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)[:200]}
        report = _parse(text)
        if not report:
            return {"ok": False,
                    "error": "model returned no JSON: " + str(text or "")[:300]}

        # Evict previous short-term items that the model no longer keeps.
        short_items = _items(report, "short_term")
        short_norm = " \n ".join(short_items).lower()
        evicted = [t for t in _prev_short(owner)
                   if t and t.lower() not in short_norm]
        evicted += _items(report, "evict")
        long_items = _items(report, "long_term")

        def _remember(text, source, importance):
            try:
                memory_brain.remember(
                    owner, scope="org", kind="fact",
                    text=str(text)[:2000], origin="agent",
                    session="consolidation", importance=importance,
                    source=source)
                return 1
            except Exception:
                return 0

        written_long = 0
        for t in long_items:
            written_long += _remember("Dream: " + t, "dream", 6)
        written_evict = 0
        for t in evicted:
            written_evict += _remember("Dream archived: " + t,
                                       "dream-evicted", 5)
        idx = _write_short(owner, report)
        try:
            memory_brain.consolidate(owner)
        except Exception:
            pass
        res = {
            "ok": True,
            "short_term": len(short_items[:SHORT_ITEMS]),
            "short_chars": len(memory_brain.core_get(owner, "MEMORY") or ""),
            "long_term": len(long_items),
            "long_written": written_long,
            "evicted": written_evict,
            "chats": len(chats),
            "records": len(records),
            "links": len(report.get("links") or []),
            "questions": len(report.get("questions") or []),
            "index_path": idx,
            "summary": str(report.get("summary") or "")[:2000],
        }
        _save(owner, {"last": now, "report": res})
        return res
    finally:
        _unlock(lock)


def sweep_all():
    try:
        import assistant_learning
        owners = assistant_learning.assistant_owners()
    except Exception:
        owners = []
    out = {}
    for owner in owners:
        try:
            out[owner] = run(owner)
        except Exception as e:  # noqa: BLE001
            out[owner] = {"ok": False, "error": str(e)[:200]}
    return out
