"""Harness capability config and context helpers (moved from routes/assistant.py).

routes.assistant re-exports every name here; import from there or from this module."""
import access
import pydantic
import time
import uuid
from farm_addons import ingest
from farm_addons import qdrant
from farm_addons import scoping
from fastapi import Request
from fastapi.concurrency import run_in_threadpool
from public_errors import public_error


def _ids(models) -> list:
    return [m.get("model_id") for m in (models or [])
            if isinstance(m, dict) and m.get("model_id")]


def _ids_with_variants(models) -> list:
    """Base ids plus every granted `mid--variant` id.

    Assistant dropdowns must offer variants the key is granted; the access
    filter already narrowed the embedded `variants` list to those.
    """
    out = []
    seen = set()
    for m in (models or []):
        if not isinstance(m, dict):
            continue
        mid = str(m.get("model_id") or "").strip()
        if mid and mid not in seen:
            seen.add(mid)
            out.append(mid)
        for v in (m.get("variants") or []):
            if not isinstance(v, dict):
                continue
            lab = str(v.get("label") or "").strip()
            if not lab:
                continue
            vid = f"{mid}--{lab}"
            if vid not in seen:
                seen.add(vid)
                out.append(vid)
    return out


_STATUS_CACHE: dict = {}


def _cached_status(key: str, fn, ttl: float = 8.0):
    now = time.time()
    hit = _STATUS_CACHE.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    val = fn()
    _STATUS_CACHE[key] = (now, val)
    return val


def _memory_state():
    """Whether the memory stack (Qdrant) is usable right now."""
    try:
        s = qdrant.status()
        docker_ok = bool((s.get("docker") or {}).get("available"))
        c = s.get("container") or {}
        if not docker_ok:
            return False, "Docker is not installed"
        if not c.get("exists"):
            return False, "Qdrant is not installed"
        if not c.get("running"):
            return False, "Qdrant is stopped"
        return True, ""
    except Exception as e:  # noqa: BLE001
        return False, public_error(e, "Qdrant check failed")


def _prompts_context(request: Request) -> list:
    try:
        from farm_addons import prompts as prompt_store
        tok = (access.request_key(request)
               or access.request_token_from_scope(request.scope) or "").strip()
        if tok:
            rec = access.key_record(tok)
            allow = (prompt_store.scope_for_record(rec, tok)
                     if rec else set())
        else:
            allow = (None if (access.first_run() or access.is_admin(None))
                     else set())
        return [p for p in prompt_store.list_prompts()
                if allow is None or p.get("slug") in allow]
    except Exception:
        return []


def _context_prompt(ctx: dict, use_skills: bool, use_mcp: bool,
                    skills_sel=None, mcp_sel=None) -> str:
    lines = []
    if use_skills and ctx.get("skills"):
        sel = set(skills_sel) if skills_sel is not None else None
        picked = [s for s in ctx["skills"]
                  if sel is None or s.get("slug") in sel]
        if picked:
            lines.append(
                f"Selected Skills: {len(picked)}. Call `skill_list` to discover "
                "them, then `skill` to load one before applying it.")
    if use_mcp and ctx.get("mcp"):
        sel = set(mcp_sel) if mcp_sel is not None else None
        picked = [s for s in ctx["mcp"]
                  if sel is None or s.get("namespace") in sel]
        rows = []
        for s in picked:
            ns = str(s.get("namespace") or "").strip()
            if not ns:
                continue
            tools = [t for t in (s.get("tools") or [])
                     if t.get("name") and scoping.tool_allowed(
                         ns, str(t.get("name")))]
            if not tools:
                continue
            rows.append(f"- {ns} ({len(tools)} tools)")
        if rows:
            lines.append(
                "Available MCP servers. Their tools are exposed directly as "
                "`mcp__<server>__<tool>`; call them when needed. Use "
                "`mcp_server_instructions` only when you need that server's "
                "specific guidance:")
            lines.extend(rows)
    return "\n".join(lines)


DOC_CONTEXT_MARKER = "[farm-doc-context]"


def _has_doc_context(messages) -> bool:
    return bool(_doc_context_ids(messages))


def _doc_context_ids(messages) -> set:
    ids = set()
    for m in (messages or []):
        text = str(getattr(m, "content", "") or "")
        if not text.startswith(DOC_CONTEXT_MARKER):
            continue
        first = text.split("\n", 1)[0]
        tail = first[len(DOC_CONTEXT_MARKER):].strip()
        ids.update(x.strip() for x in tail.split(",") if x.strip())
    return ids


class DocContextIn(pydantic.BaseModel):
    collection: str
    doc_ids: list[str] = []


def _format_memory_hits(hits: list) -> str:
    if not hits:
        return "No relevant memory chunks found."
    lines = []
    for h in hits:
        where = str(h.get("source") or "?")
        if h.get("chunk_index") is not None:
            where += f" chunk {int(h['chunk_index']) + 1}/{h.get('chunk_count') or '?'}"
        body = str(h.get("context") or h.get("text") or "")[:2000]
        line = f"- [{where}] {body}"
        if h.get("doc_id"):
            line += f"\n  (doc_id {h['doc_id']})"
        lines.append(line)
    return "\n".join(lines)[:12000]


def _memory_ts(value):
    """Parse an epoch or ISO date/time into a float, else None."""
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        pass
    raw = str(value).strip().replace("Z", "+00:00")
    try:
        from datetime import datetime
        return datetime.fromisoformat(raw).timestamp()
    except ValueError:
        pass
    try:
        from datetime import datetime
        return datetime.strptime(raw[:10], "%Y-%m-%d").timestamp()
    except ValueError:
        return None


async def _save_memory(collection: str, model: str, content: str,
                      title: str = "", owner: str = "",
                      subject: str = "", predicate: str = "", object: str = "",
                      valid_from=None, valid_to=None, api_key: str = "",
                      scope: str = "") -> str:
    text = str(content or "").strip()
    if not text:
        return "[error] memory content is empty"
    text = text[:12000]
    # File-first brain: an explicit user-requested memory is durable and
    # private to this identity. Callers without an owner keep the legacy
    # Qdrant path (tests/scripts) and the old collection stays readable.
    if owner:
        try:
            from farm_addons import memory_brain
            body = ((title.strip() + "\n" + text) if title.strip() else text)
            res = memory_brain.remember(
                owner, scope=(str(scope or "").strip() or
                              ("private:" + str(owner))), kind="fact",
                text=body, origin="owner", session="interactive",
                importance=7, source="assistant-memory",
                subject=str(subject or ""), predicate=str(predicate or ""),
                object=str(object or ""),
                valid_from=_memory_ts(valid_from),
                valid_to=_memory_ts(valid_to))
            if res.get("stored"):
                note = " (duplicate)" if res.get("duplicate") else ""
                return f"Saved memory ({res['id']}){note} to the brain."
            return ("[error] memory not stored: "
                    + str(res.get("reason") or "ineligible"))
        except Exception as e:  # noqa: BLE001
            return f"[error] memory save failed: {e}"
    vectors = await ingest.embed_texts(model, [text], api_key=api_key)
    if not vectors or not vectors[0]:
        return "[error] embedding model returned no vector"
    pid = uuid.uuid4().hex
    payload = {
        "text": text, "context": text,
        "source": "assistant-memory",
        "title": (title or text[:80]).strip()[:120],
        "doc_id": pid, "chunk_index": 0, "chunk_count": 1,
        "created": time.time(),
    }
    # Qdrant upsert is PUT /points (POST is parsed as a delete request that
    # requires an `ids` field). ingest.py already uses PUT for the same write.
    st, body = await run_in_threadpool(
        qdrant.request, "PUT",
        f"/collections/{collection}/points?wait=true",
        {"points": [{"id": pid, "vector": vectors[0], "payload": payload}]})
    if st not in (200, 201, 202):
        return f"[error] memory save failed: {body}"
    return f"Saved memory ({pid}) to collection '{collection}'."


def _scope_allowed(scope, allowed) -> bool:
    """True when a memory scope satisfies the key's allowlist.

    ``None``/``"*"`` means unrestricted; a pattern ending in ``*`` is a prefix
    grant (for example ``board:*``). Default-deny otherwise.
    """
    if allowed is None:
        return True
    if "*" in allowed:
        return True
    scope = str(scope or "")
    for pattern in allowed or ():
        pat = str(pattern or "")
        if pat == scope:
            return True
        if pat.endswith("*") and scope.startswith(pat[:-1]):
            return True
    return False


def _rrf(lists, k=60):
    """Reciprocal Rank Fusion across recall lanes (no score calibration)."""
    scores, items = {}, {}
    for rows in lists:
        for rank, row in enumerate(rows):
            key = row.get("doc_id") or row.get("id") or id(row)
            scores[key] = scores.get(key, 0.0) + 1.0 / (k + rank + 1)
            items.setdefault(key, row)
    return [items[key] for key in sorted(scores, key=lambda x: -scores[x])]


def _may_index_into(request, collection) -> bool:
    """A code index may go into a new collection or one the caller owns,
    never into (and so rebuild) another person's."""
    coll = str(collection or "").strip()
    if not coll:
        return True
    import memory_spaces
    try:
        exists = coll in qdrant.collections()
    except Exception:  # noqa: BLE001
        exists = True
    return not exists or memory_spaces.owns_collection(request, coll)


def _qdrant_lane_ok(collection, request) -> bool:
    """A vector lane reads only the caller's own collections, admin or not:
    chats never recall another person's memory (memory_spaces)."""
    import memory_spaces
    try:
        return memory_spaces.owns_collection(request, collection)
    except Exception:
        return False
