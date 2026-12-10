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
    return os.path.join(memory_brain._dirs(owner)["base"], "MEMORY.md")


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
        "You are the farm's memory consolidator ('dream'). Reason over the "
        "memories below and return JSON only:\n"
        '{"summary":"...","insights":[{"text":"...","confidence":0.0,'
        '"basis":["id"]}],"links":[{"a":"id","b":"id","why":"..."}],'
        '"questions":["..."],"index":[{"title":"...","text":"..."}]}\n'
        "Rules: infer only from the memories; merge duplicates; surface "
        "contradictions; at most 8 insights, 20 links, 5 questions, 40 index "
        "entries. Never invent facts or secrets. Short, standalone statements.\n\n"
        "Memories:\n" + "\n".join(lines))


def _parse(text):
    s = str(text or "")
    i, j = s.find("{"), s.rfind("}")
    if i < 0 or j <= i:
        return {}
    try:
        d = json.loads(s[i:j + 1])
        return d if isinstance(d, dict) else {}
    except ValueError:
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
    body = "\n".join(lines)[:64 * 1024]
    try:
        with open(_index_path(owner), "w", encoding="utf-8") as f:
            f.write(body + "\n")
    except OSError:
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
        if len(records) < MIN_RECORDS:
            return {"ok": False, "skipped": "few memories"}
        if completion is None:
            try:
                from . import memory_extract as _ex
                completion = _ex._default_completion(owner, model=model)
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
            return {"ok": False, "error": "model returned no JSON"}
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
