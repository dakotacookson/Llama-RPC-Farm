"""Dream: two-tier memory consolidation with batching, retries, and watermarks.

Short-term tier = the brain's bounded core block ``MEMORY`` (current, high-
salience user info/preferences; capped, so old items are forced out into
long-term). Long-term tier = the brain's ``mem`` table + episodes.

Design goals:
- Read **only new** chat messages since the last dream (per-chat watermark),
  so unchanged chats are never re-added.
- Never send one giant prompt: extract candidates from **batches**, then run a
  final consolidation over the candidates.
- Self-heal: retry transient model failures/parse errors, fall back to the
  candidates if the final merge fails, keep the previous short-term block on
  failure, and only advance the watermark on success.
"""
from __future__ import annotations

import json
import logging
import os
import time

import assistant_budget
from . import memory_brain

_log = logging.getLogger("farm.dream")

INTERVAL = float(os.environ.get("FARM_DREAM_SECONDS", "86400") or 86400)
MAX_RECORDS = int(os.environ.get("FARM_DREAM_MAX_RECORDS", "300") or 300)
MIN_RECORDS = int(os.environ.get("FARM_DREAM_MIN_RECORDS", "3") or 3)
MAX_TOKENS = int(os.environ.get("FARM_DREAM_MAX_TOKENS", "0") or 0)
READ_TIMEOUT = float(os.environ.get("FARM_DREAM_READ_TIMEOUT", "0") or 0)
MAX_INDEX_CHARS = int(os.environ.get("FARM_DREAM_INDEX_CHARS", "16000") or 16000)
SHORT_MAX = int(os.environ.get("FARM_DREAM_SHORT_MAX", "4000") or 4000)
SHORT_ITEMS = int(os.environ.get("FARM_DREAM_SHORT_ITEMS", "12") or 12)
CHAT_SESSIONS = int(os.environ.get("FARM_DREAM_CHAT_SESSIONS", "20") or 20)
CHAT_MSGS = int(os.environ.get("FARM_DREAM_CHAT_MSGS", "40") or 40)
BATCH_CHARS = int(os.environ.get("FARM_DREAM_BATCH_CHARS", "12000") or 12000)
BATCH_ITEMS = int(os.environ.get("FARM_DREAM_BATCH_ITEMS", "40") or 40)
MAX_BATCHES = int(os.environ.get("FARM_DREAM_MAX_BATCHES", "8") or 8)
_MAX_RUNTIME = 20 * 60
RETRIES = int(os.environ.get("FARM_DREAM_RETRIES", "3") or 3)
SNAPSHOTS = int(os.environ.get("FARM_DREAM_SNAPSHOTS", "5") or 5)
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


def _chats_new(owner, state, chats=None, scope="main"):
    """Return (text, new_seen, used) for ONLY new messages in this scope.

    Chats tied to an isolated agent scope are excluded from the main dream.
    """
    chats = _chats(owner) if chats is None else chats
    seen = state.get("chats") if isinstance(state.get("chats"), dict) else {}
    live = set()
    out, new_seen, used = [], {}, set()
    for c in (chats or [])[:CHAT_SESSIONS]:
        cid = str(c.get("id") or c.get("chat_id") or "")
        if not cid:
            continue
        if str(c.get("memory_scope") or "main") != str(scope or "main"):
            continue
        live.add(cid)
        msgs = c.get("messages") or []
        prev = seen.get(cid) if isinstance(seen.get(cid), dict) else {}
        try:
            count = int(prev.get("count") or 0)
        except (TypeError, ValueError):
            count = 0
        if count > len(msgs):  # chat was cleared/truncated
            count = 0
        new = msgs[count:]
        if not new:
            new_seen[cid] = {"count": len(msgs)}
            continue
        lines = []
        for m in new[-CHAT_MSGS:]:
            role = str(m.get("role") or "")
            if role not in ("user", "assistant"):
                continue
            txt = " ".join(str(m.get("content") or "").split())
            if txt:
                lines.append(role + ": " + txt[:1200])
        if lines:
            title = str(c.get("title") or cid)[:80]
            out.append("## " + title + "\n" + "\n".join(lines))
            used.add(cid)
        new_seen[cid] = {"count": len(msgs)}
    # drop watermarks for chats that no longer exist
    for cid in list(seen.keys()):
        if cid not in live and cid not in new_seen:
            continue
    return "\n\n".join(out), new_seen, used


def _chats_valid(owner, snapshot):
    """True if every chat that contributed text still exists and did not shrink.

    Guards against the user deleting/clearing a chat mid-dream: we abort the
    run before writing so nothing is remembered from a removed conversation.
    """
    if not snapshot:
        return True
    try:
        chats = _chats(owner)
    except Exception:
        return False
    cur = {}
    for c in chats or []:
        cid = str(c.get("id") or c.get("chat_id") or "")
        if cid:
            cur[cid] = len(c.get("messages") or [])
    for cid, n in snapshot.items():
        if cid not in cur or cur[cid] < int(n):
            return False
    return True


def forget_chat(owner, chat_id):
    """Drop a deleted chat's dream watermark and any snapshots containing it."""
    owner = str(owner or "")
    cid = str(chat_id or "").strip()
    if not owner or not cid:
        return 0
    removed = 0
    st = _load(owner)
    chats = st.get("chats")
    if isinstance(chats, dict) and cid in chats:
        chats.pop(cid, None)
        st["chats"] = chats
        _save(owner, st)
        removed += 1
    try:
        import shutil
        root = os.path.join(memory_brain._dirs(owner)["base"],
                            "dream", "snapshots")
        for n in os.listdir(root):
            d = os.path.join(root, n)
            if not os.path.isdir(d):
                continue
            try:
                with open(os.path.join(d, "chats.json"), encoding="utf-8") as f:
                    data = json.load(f)
            except (OSError, ValueError):
                continue
            ids = {str(x.get("id") or x.get("chat_id") or "")
                   for x in (data if isinstance(data, list) else [])}
            if cid in ids:
                shutil.rmtree(d, ignore_errors=True)
                removed += 1
    except OSError:
        pass
    return removed


def _prune_snapshots(owner, keep):
    try:
        root = os.path.join(memory_brain._dirs(owner)["base"],
                            "dream", "snapshots")
        names = sorted(n for n in os.listdir(root)
                       if os.path.isdir(os.path.join(root, n)))
        for n in names[:-max(1, int(keep))]:
            import shutil
            shutil.rmtree(os.path.join(root, n), ignore_errors=True)
    except OSError:
        pass


def _snapshot(owner, run_id, chats, records, prev_short):
    """Copy the dream inputs so a deletion/failure never loses the source."""
    base = os.path.join(memory_brain._dirs(owner)["base"],
                        "dream", "snapshots", run_id)
    try:
        os.makedirs(base, exist_ok=True)
        with open(os.path.join(base, "chats.json"), "w", encoding="utf-8") as f:
            json.dump(chats or [], f, ensure_ascii=False, default=str)
        with open(os.path.join(base, "memories.json"), "w", encoding="utf-8") as f:
            json.dump(records or [], f, ensure_ascii=False, default=str)
        with open(os.path.join(base, "short_term.md"), "w", encoding="utf-8") as f:
            f.write("\n".join("- " + p for p in (prev_short or [])) + "\n")
        with open(os.path.join(base, "meta.json"), "w", encoding="utf-8") as f:
            json.dump({"owner": owner, "started": time.time(),
                       "chats": len(chats or []),
                       "memories": len(records or []),
                       "short_term": len(prev_short or [])},
                      f, ensure_ascii=False)
        _prune_snapshots(owner, SNAPSHOTS)
        return base
    except OSError:
        return ""


def status(owner):
    owner = str(owner or "")
    st = _load(owner)
    try:
        stats = memory_brain.stats(owner)
    except Exception:
        stats = {}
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
        "short_term_chars": len(short or ""),
        "short_term_max": SHORT_MAX,
        "chats_seen": len(st.get("chats") or {}),
        "index_path": _index_path(owner) if owner else "",
    }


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


def _call(completion, prompt, attempts=RETRIES):
    """Call the model with retries; return a parsed dict or None."""
    last = None
    for i in range(max(1, attempts)):
        try:
            text = completion(prompt)
        except Exception as e:  # noqa: BLE001
            last = e
            _log.warning("dream call failed (attempt %d/%d): %s",
                         i + 1, attempts, str(e)[:200])
            time.sleep(min(2 ** i, 8))
            continue
        rep = _parse(text)
        if rep:
            return rep
        last = ValueError("no JSON")
        _log.warning("dream returned no JSON (attempt %d/%d): %s",
                     i + 1, attempts, str(text or "")[:200])
        time.sleep(min(2 ** i, 8))
    _log.warning("dream call gave up: %s", str(last)[:200])
    return None


def _batches(units):
    out, cur, size = [], [], 0
    for u in units:
        if cur and (size + len(u) > BATCH_CHARS or len(cur) >= BATCH_ITEMS):
            out.append("\n".join(cur))
            cur, size = [], 0
        cur.append(u)
        size += len(u)
    if cur:
        out.append("\n".join(cur))
    return out


_NO_TOOLS = ("You are a text-only JSON producer. Do NOT call tools, "
             "functions, MCP, or harness/agent tools; never emit "
             "tool_calls or tool-use directives. Answer with exactly "
             "one JSON object and nothing else.\n\n")


def _extract_batch(completion, text):
    prompt = (
        _NO_TOOLS + "Extract memory candidates from this batch. Return ONE "
        "JSON object, no prose, no fences:\n"
        '{"items":[{"text":"standalone item","tier":"short|long",'
        '"confidence":0.0,"basis":["<id or chat>"]}]}\n'
        "short = current user preferences/identity/context; long = durable "
        "facts/decisions; skip chatter, narration, secrets, and duplicates.\n\n"
        "Batch:\n" + text)
    rep = _call(completion, prompt)
    if not rep:
        return []
    items = rep.get("items")
    if not isinstance(items, list):
        items = []
        for tier, key in (("short", "short_term"), ("long", "long_term")):
            for t in _items(rep, key):
                items.append({"text": t, "tier": tier})
    out = []
    for x in items:
        if not isinstance(x, dict):
            continue
        t = str(x.get("text") or "").strip()
        if not t:
            continue
        tier = str(x.get("tier") or "long").strip().lower()
        out.append({"text": t[:2000],
                    "tier": "short" if tier == "short" else "long",
                    "confidence": x.get("confidence"),
                    "basis": x.get("basis") or []})
    return out


def _items(report, key):
    out = []
    for x in (report.get(key) or []):
        t = x.get("text") if isinstance(x, dict) else x
        t = str(t or "").strip()
        if t:
            out.append(t)
    return out


def _prev_short(owner):
    text = memory_brain.core_get(owner, "MEMORY")
    items, in_short = [], False
    for line in str(text or "").splitlines():
        low = line.strip().lower()
        if low.startswith("## "):
            in_short = "short" in low
            continue
        if in_short and line.strip().startswith(("- ", "* ")):
            items.append(line.strip()[2:].strip())
    return items


def _merge(completion, candidates, prev_short):
    seen, rows = set(), []
    for c in candidates:
        t = str(c.get("text") or "").strip()
        if not t or t.lower() in seen:
            continue
        seen.add(t.lower())
        rows.append("- [" + str(c.get("tier") or "long") + "] " + t[:600])
    if not rows:
        return None
    prompt = (
        _NO_TOOLS + "Consolidate these candidate memories into TWO tiers. "
        "Reply with ONE JSON object, no prose/fences:\n"
        '{"summary":"2-4 sentences","short_term":[{"text":"current preference/'
        'identity"}],"long_term":[{"text":"durable fact"}],'
        '"evict":[{"text":"previous short-term item no longer current"}],'
        '"links":[{"a":"id","b":"id","why":"..."}],"questions":["..."]}\n'
        "Rules: short_term = at most " + str(SHORT_ITEMS) +
        " concise current items about the user; long_term = everything durable; "
        "evict = previous short-term items that are stale/superseded; merge "
        "duplicates; never include secrets.\n\n"
        "Candidates:\n" + "\n".join(rows[:300]) +
        "\n\nPrevious short-term:\n" +
        ("\n".join("- " + p for p in prev_short) or "(none)"))
    rep = _call(completion, prompt)
    if rep:
        return rep
    # Fallback: use the candidates directly so a merge failure still advances.
    short = [c["text"] for c in candidates if c.get("tier") == "short"][:SHORT_ITEMS]
    long = [c["text"] for c in candidates if c.get("tier") != "short"]
    joined = " \n ".join(short).lower()
    evict = [p for p in prev_short if p and p.lower() not in joined]
    _log.warning("dream merge failed; using candidate fallback")
    return {"summary": "", "short_term": short, "long_term": long,
            "evict": evict, "links": [], "questions": []}


def _dedupe(completion, owner):
    """AI pass: read active long-term memories and supersede duplicates."""
    try:
        recs = memory_brain.active_records(owner)[:300]
    except Exception:
        return 0
    if len(recs) < 2:
        return 0
    idmap = {str(r.get("id") or "")[:8]: str(r.get("id") or "") for r in recs}
    lines = [f"[{str(r.get('id') or '')[:8]}] {r.get('kind')}: "
             f"{str(r.get('text') or '')[:500]}" for r in recs]
    prompt = (
        _NO_TOOLS + "Find duplicate or overlapping memories. Return ONE JSON "
        "object, no prose/fences: {\"duplicates\":[{\"keep\":\"<id>\","
        "\"remove\":[\"<id>\"],\"reason\":\"...\"}]}. Only merge items "
        "that state the same fact/preference; keep the clearest/most current; "
        "be conservative; never merge unrelated items.\n\nMemories:\n"
        + "\n".join(lines))
    rep = _call(completion, prompt)
    if not rep:
        return 0
    removed = 0
    for grp in (rep.get("duplicates") or [])[:50]:
        if not isinstance(grp, dict):
            continue
        kid = idmap.get(str(grp.get("keep") or "")[:8])
        if not kid:
            continue
        for rid in (grp.get("remove") or [])[:50]:
            oid = idmap.get(str(rid)[:8])
            if oid and oid != kid:
                try:
                    if memory_brain.supersede(owner, oid, kid):
                        removed += 1
                except Exception:
                    pass
    return removed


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
    _t0 = time.time()
    try:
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

        chats = _chats(owner)
        records = memory_brain.iter_records(
            owner, scopes=["private:*", "org:*", "team:*",
                           "board:*", "run:*"])
        records = sorted(records, key=lambda r: float(r.get("created") or 0),
                         reverse=True)[:MAX_RECORDS]
        prev_short = _prev_short(owner)
        run_id = time.strftime("%Y%m%d-%H%M%S") + "-" + str(os.getpid())
        snap = _snapshot(owner, run_id, chats, records, prev_short)
        chat_text, new_seen, used = _chats_new(owner, st, chats)
        if len(records) < MIN_RECORDS and not chat_text:
            return {"ok": False, "skipped": "few memories"}

        units = []
        for r in records:
            text = str(r.get("text") or "")[:600]
            if text:
                units.append(f"[{str(r.get('id') or '')[:8]}] "
                             f"{r.get('kind')}: {text}")
        if chat_text:
            units.append("Chat transcripts:\n" + chat_text)
        batches = _batches(units)

        candidates, used_batches, failed_batches = [], 0, 0
        timed_out = False
        for b in batches[:max(1, MAX_BATCHES)]:
            if time.time() - _t0 > _MAX_RUNTIME:
                timed_out = True
                _log.warning("dream runtime cap hit after %.0fs",
                             time.time() - _t0)
                break
            try:
                if not assistant_budget.allows(owner):
                    break
            except Exception:
                pass
            items = _extract_batch(completion, b)
            used_batches += 1
            if items:
                candidates += items
            else:
                failed_batches += 1
        if not candidates:
            _save(owner, {**st, "attempt": now,
                          "report": {"ok": False,
                                     "error": "no candidates extracted",
                                     "batches": used_batches,
                                     "failed_batches": failed_batches}})
            return {"ok": False, "error": "no candidates extracted",
                    "batches": used_batches,
                    "failed_batches": failed_batches,
                    "timed_out": timed_out}

        report = _merge(completion, candidates, prev_short)
        if not report:
            return {"ok": False, "error": "merge failed"}
        # A chat may have been deleted/cleared while we were thinking.
        used_counts = {cid: (new_seen.get(cid) or {}).get("count")
                       for cid in used}
        if not _chats_valid(owner, used_counts):
            _log.warning("dream aborted: a used chat changed/deleted mid-dream")
            return {"ok": False,
                    "skipped": "chats changed during dream; will retry"}

        short_items = _items(report, "short_term")
        joined = " \n ".join(short_items).lower()
        evicted = [t for t in prev_short if t and t.lower() not in joined]
        evicted += _items(report, "evict")
        long_items = _items(report, "long_term")

        used_ids = ",".join(sorted(used))
        def _remember(text, source, importance, chat_id=""):
            try:
                memory_brain.remember(
                    owner, scope="org", kind="fact",
                    text=str(text)[:2000], origin="agent",
                    session="consolidation", importance=importance,
                    source=source, chat_id=chat_id)
                return 1
            except Exception:
                return 0

        written_long = sum(_remember("Dream: " + t, "dream", 6, used_ids)
                           for t in long_items)
        written_evict = sum(_remember("Dream archived: " + t,
                                      "dream-evicted", 5, used_ids)
                            for t in evicted)
        idx = _write_short(owner, report)
        try:
            memory_brain.consolidate(owner)
        except Exception:
            pass
        deduped = 0
        try:
            deduped = _dedupe(completion, owner)
        except Exception:
            deduped = 0
        res = {
            "ok": True,
            "short_term": len(short_items[:SHORT_ITEMS]),
            "short_chars": len(memory_brain.core_get(owner, "MEMORY") or ""),
            "long_term": len(long_items),
            "long_written": written_long,
            "evicted": written_evict,
            "deduped": deduped,
            "chats_seen": len(new_seen),
            "chat_text": bool(chat_text),
            "records": len(records),
            "batches": used_batches,
            "failed_batches": failed_batches,
            "links": len(report.get("links") or []),
            "questions": len(report.get("questions") or []),
            "index_path": idx,
            "snapshot": snap,
            "summary": str(report.get("summary") or "")[:2000],
        }
        _save(owner, {"last": now, "chats": new_seen, "report": res})
        return res
    finally:
        _unlock(lock)


def reset(owner, snapshots: bool = True) -> dict:
    """Reset dream-derived memory: supersede dream facts, clear short-term,
    and drop the dream state/snapshots so the next dream starts clean."""
    owner = str(owner or "")
    if not owner:
        return {"ok": False, "error": "no owner"}
    n = 0
    try:
        n = memory_brain.reset_sources(owner, ("dream", "dream-evicted"))
    except Exception:
        n = 0
    short = False
    try:
        memory_brain.core_set(owner, "MEMORY", "", limit=SHORT_MAX)
        short = True
    except Exception:
        short = False
    snaps = 0
    if snapshots:
        try:
            import shutil
            root = os.path.join(memory_brain._dirs(owner)["base"],
                                "dream", "snapshots")
            if os.path.isdir(root):
                snaps = len([n for n in os.listdir(root)
                             if os.path.isdir(os.path.join(root, n))])
                shutil.rmtree(root, ignore_errors=True)
        except OSError:
            snaps = 0
    try:
        p = _state_path(owner)
        if os.path.exists(p):
            os.remove(p)
    except OSError:
        pass
    return {"ok": True, "reset_memories": n, "short_cleared": short,
            "snapshots_removed": snaps}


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
