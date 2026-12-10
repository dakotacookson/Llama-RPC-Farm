"""Dream: periodic memory consolidation inside the memory subsystem.

Inspired by Claude Code's auto-dream: on an interval it reasons over the
owner's recent memories and writes inferential insights plus a MEMORY.md
index. Per-owner opt-in (auto_dream_enabled), optional chosen model
(dream_model) and interval (dream_interval_hours), advisory-locked, throttled,
and it never raises: it returns a report dict.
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
        "index_path": _index_path(owner) if owner else "",
    }


def _prompt(records):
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
        "You consolidate the user's long-term memory. Think carefully, then "
        "reply with ONE JSON object and nothing else (no prose, no markdown "
        "fences, no code block). Schema:\n"
        '{"summary":"2-4 sentence synthesis",'
        '"insights":[{"text":"standalone insight","confidence":0.0,'
        '"basis":["<memory id>"]}],'
        '"links":[{"a":"<id>","b":"<id>","why":"relationship"}],'
        '"questions":["open question worth asking the user"],'
        '"index":[{"title":"short","text":"one line"}]}\n'
        "Rules: ground every insight in the memories and cite basis ids; merge "
        "duplicates; flag contradictions; prefer durable, general facts over "
        "chatter; never invent facts or include secrets. Up to 6 insights, 10 "
        "links, 4 questions, 20 index entries. Output valid JSON only.\n\n"
        "Memories:\n" + "\n".join(lines))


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


def _write_index(owner, report, records):
    lines = ["# MEMORY", ""]
    lines.append("_Dream consolidated at " +
                 time.strftime("%Y-%m-%d %H:%M", time.gmtime()) +
                 f" over {len(records)} memories._")
    ins = report.get("insights") or []
    if ins:
        lines += ["", "## Insights"]
        for x in ins[:8]:
            t = x.get("text") if isinstance(x, dict) else x
            if t:
                lines.append("- " + str(t)[:500])
    qs = report.get("questions") or []
    if qs:
        lines += ["", "## Questions"]
        for q in qs[:5]:
            lines.append("- " + str(q)[:500])
    links = report.get("links") or []
    if links:
        lines += ["", "## Links"]
        for l in links[:20]:
            if isinstance(l, dict):
                lines.append(f"- {l.get('a')} <-> {l.get('b')}: "
                             f"{str(l.get('why') or '')[:300]}")
    body = "\n".join(lines)[:MAX_INDEX_CHARS]
    try:
        # MEMORY.md is a brain core block: one file, versioned history, and it
        # is never mirrored into Obsidian or semantically chunked into Qdrant.
        memory_brain.core_set(owner, "MEMORY", body, limit=MAX_INDEX_CHARS)
    except Exception:
        return ""
    try:
        orphan = os.path.join(memory_brain._dirs(owner)["base"], "MEMORY.md")
        if os.path.isfile(orphan):
            os.remove(orphan)
    except OSError:
        pass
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
        if len(records) < MIN_RECORDS:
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
            text = completion(_prompt(records))
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)[:200]}
        report = _parse(text)
        if not report:
            return {"ok": False,
                    "error": "model returned no JSON: " + str(text or "")[:300]}
        written = 0
        for x in (report.get("insights") or [])[:8]:
            t = x.get("text") if isinstance(x, dict) else x
            if not t:
                continue
            try:
                memory_brain.remember(
                    owner, scope="org", kind="fact",
                    text="Dream insight: " + str(t)[:1000],
                    origin="agent", session="consolidation",
                    importance=7, source="dream")
                written += 1
            except Exception:
                continue
        try:
            memory_brain.consolidate(owner)
        except Exception:
            pass
        idx = _write_index(owner, report, records)
        res = {
            "ok": True,
            "insights": len(report.get("insights") or []),
            "links": len(report.get("links") or []),
            "questions": len(report.get("questions") or []),
            "written": written,
            "records": len(records),
            "model": model or "default",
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
