"""Per-user Assistant: one chat that routes to chat/vision/audio/embedding/
decision models and uses the user's skills, MCP catalog, and memory.

Identity (access key or login session) scopes everything: model visibility,
skills/MCP grants, Qdrant collections, and the stored conversation.
"""
import asyncio
import base64
import hashlib
import io
import json
import os
import re
import time

import httpx
import pydantic
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse

import access
import config_loader as cfg
import engine_registry
import features
import runtime_paths
import swap_manager
from web_shared import (_access_filter_models, _gateway_headers,
                        _gateway_url, _raw_is_private)
from farm_addons import qdrant, ingest, config as addon_config, skills
from farm_addons.manager import manager as mcp_manager
from routes import skills_host


def _require_enabled():
    if not features.assistant_enabled():
        raise HTTPException(status_code=404, detail="not found")


router = APIRouter(dependencies=[Depends(_require_enabled)])

_MAX_DOC_BYTES = 8 * 1024 * 1024
_MAX_DOC_CHARS = 2_000_000
_MAX_HISTORY = 400


# ---------------- identity / history ----------------
def _owner(request: Request) -> str:
    tok = (access.request_key(request)
           or access.request_token_from_scope(request.scope) or "").strip()
    if tok:
        return hashlib.sha256(("assistant:" + tok).encode()).hexdigest()[:16]
    return "console"


def _login_name(request: Request) -> str:
    """Human identity for the per-user memory collection."""
    name = ""
    try:
        name = (access.session_user() or "").strip()
    except Exception:
        name = ""
    if not name:
        rec = access.current_key_record() or {}
        name = str(rec.get("name") or "").strip()
    if not name:
        tok = (access.request_key(request)
               or access.request_token_from_scope(request.scope) or "").strip()
        name = "console" if not tok else "user"
    return name


def _user_collection(request: Request) -> str:
    base = re.sub(r"[^A-Za-z0-9_-]+", "-", _login_name(request)).strip("-_")
    base = base[:100] or "user"
    return (base + "-assistant-farm")[:128]


def _history_path(owner: str) -> str:
    d = os.path.join(runtime_paths.data_dir(), "config", "assistant")
    os.makedirs(d, exist_ok=True)
    try:
        os.chmod(d, 0o700)
    except Exception:
        pass
    return os.path.join(d, owner + ".json")


_SETTINGS_KEYS = {
    "chat_model", "vision_model", "audio_model", "embedding_model",
    "decision_model", "collection", "system_prompt", "temperature",
    "max_tokens", "use_skills", "use_mcp", "decision_mode",
}


def _read_store(owner: str) -> dict:
    try:
        with open(_history_path(owner), "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
        if isinstance(data, list):
            return {"messages": data}
    except Exception:
        pass
    return {}


def _write_store(owner: str, data: dict) -> None:
    path = _history_path(owner)
    d = dict(data or {})
    d["updated"] = time.time()
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(d, f)
        os.chmod(path, 0o600)
    except Exception:
        pass


def _load_history(owner: str) -> list:
    msgs = _read_store(owner).get("messages")
    return msgs if isinstance(msgs, list) else []


def _save_history(owner: str, messages: list) -> None:
    clean = []
    for m in (messages or [])[:_MAX_HISTORY]:
        if not isinstance(m, dict):
            continue
        clean.append({"role": str(m.get("role") or "user"),
                      "content": str(m.get("content") or "")[:200_000]})
    data = _read_store(owner)
    data["messages"] = clean
    _write_store(owner, data)


def _load_settings(owner: str) -> dict:
    s = _read_store(owner).get("settings")
    return s if isinstance(s, dict) else {}


def _save_settings(owner: str, settings: dict) -> None:
    clean = {}
    for k in _SETTINGS_KEYS:
        if k not in (settings or {}):
            continue
        v = settings[k]
        if k == "system_prompt":
            clean[k] = str(v or "")[:8000]
        elif k in ("temperature", "max_tokens"):
            try:
                clean[k] = float(v) if k == "temperature" else int(v)
            except Exception:
                pass
        elif k in ("use_skills", "use_mcp", "decision_mode"):
            clean[k] = bool(v)
        elif v is not None:
            clean[k] = str(v)[:200]
    data = _read_store(owner)
    data["settings"] = clean
    _write_store(owner, data)


@router.get("/api/assistant/history")
async def get_history(request: Request):
    return {"messages": _load_history(_owner(request))}


class HistoryIn(pydantic.BaseModel):
    messages: list = []


@router.post("/api/assistant/history")
async def put_history(k: HistoryIn, request: Request):
    _save_history(_owner(request), k.messages)
    return {"ok": True}


@router.delete("/api/assistant/history")
async def clear_history(request: Request):
    _save_history(_owner(request), [])
    return {"ok": True}


class SettingsIn(pydantic.BaseModel):
    settings: dict = {}


@router.get("/api/assistant/settings")
async def get_assistant_settings(request: Request):
    return {"settings": _load_settings(_owner(request))}


@router.post("/api/assistant/settings")
async def put_assistant_settings(k: SettingsIn, request: Request):
    _save_settings(_owner(request), k.settings or {})
    return {"ok": True}


# ---------------- capability config / context ----------------
def _ids(models) -> list:
    return [m.get("model_id") for m in (models or [])
            if isinstance(m, dict) and m.get("model_id")]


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
        return False, str(e)[:200]


def _context(request: Request) -> dict:
    try:
        engine = engine_registry.get_engine()
        models = cfg.list_models()
        chat = _ids(_access_filter_models(engine.filter_models(models)))
        vision = _ids(_access_filter_models(engine.filter_vision_models(models)))
        audio = _ids(_access_filter_models(engine.filter_audio_models(models)))
        emb = _ids(_access_filter_models(engine.filter_embedding_models(models)))
        try:
            dec = _ids(_access_filter_models(engine.filter_decision_models(models)))
        except Exception:
            dec = []
    except Exception:
        chat = vision = audio = emb = dec = []
    exclude = set(audio) | set(emb) | set(dec)
    chat = [m for m in chat if m not in exclude]
    # Vision models are also chat-capable (text in, text out), so the Chat
    # picker must offer them too — but never an audio/embedding/decision model
    # that merely carries a projector.
    for vid in vision:
        if vid not in exclude and vid not in chat:
            chat.append(vid)

    allow = None
    try:
        allow = skills_host.allowed_for_request(request)
    except Exception:
        # keyless console: admins see all skills; anonymous keys see none
        allow = None if access.is_admin(None) else set()
    sk = []
    for s in skills.list_skills():
        slug = s.get("slug")
        if allow is not None and slug not in allow:
            continue
        sk.append({"slug": slug, "name": s.get("name") or slug,
                   "description": (s.get("description") or "")[:300]})

    mcp = []
    try:
        for c in mcp_manager.connections_allowed():
            mcp.append({
                "namespace": c.namespace,
                "status": c.status,
                "tools": [{"name": getattr(t, "name", ""),
                           "description": (getattr(t, "description", "") or "")[:200]}
                          for t in (c.tools or [])],
            })
    except Exception:
        pass

    qallow = access.request_qdrant_allow(request)
    mem_available, mem_reason = _memory_state()
    user_coll = _user_collection(request)
    try:
        colls = qdrant.collections() if mem_available else []
    except Exception:
        colls = []
    if qallow is not None:
        colls = [c for c in colls if c in qallow or c == user_coll]
        granted = sorted(set(qallow) | {user_coll})
    else:
        granted = sorted(set(colls) | {user_coll})
    return {"chat": chat, "vision": vision, "audio": audio,
            "embedding": emb, "decision": dec,
            "skills": sk, "mcp": mcp, "collections": colls,
            "collections_granted": granted,
            "user_collection": user_coll,
            "memory_available": mem_available,
            "memory_reason": mem_reason,
            "memory_meta": addon_config.rag_collection_meta()}


@router.get("/api/assistant/config")
async def assistant_config(request: Request):
    return await run_in_threadpool(_context, request)


def _context_prompt(ctx: dict, use_skills: bool, use_mcp: bool) -> str:
    lines = []
    if use_skills and ctx.get("skills"):
        lines.append("Available skills (Agent Skills you may follow):")
        for s in ctx["skills"]:
            lines.append(f"- {s['name']}: {s['description']}")
    if use_mcp and ctx.get("mcp"):
        lines.append("Available MCP tools hosted by this farm "
                     "(namespaced server__tool):")
        for s in ctx["mcp"]:
            for t in s["tools"][:60]:
                desc = f" — {t['description']}" if t.get("description") else ""
                lines.append(f"- {s['namespace']}__{t['name']}{desc}")
    return "\n".join(lines)


async def _recall(collection: str, model: str, query: str, k: int) -> list:
    if not (collection and model and query):
        return []
    vectors = await ingest.embed_texts(model, [query])
    if not vectors or not vectors[0]:
        return []
    st, body = qdrant.request(
        "POST", f"/collections/{collection}/points/search",
        {"vector": vectors[0], "limit": max(1, min(int(k or 4), 12)),
         "with_payload": True})
    if st != 200 or not isinstance(body, dict):
        return []
    hits = []
    for p in (body.get("result") or []):
        payload = p.get("payload") or {}
        text = payload.get("text") or ""
        if text:
            hits.append({
                "source": payload.get("source") or "",
                "doc_id": payload.get("doc_id") or "",
                "title": payload.get("title") or "",
                "chunk_index": payload.get("chunk_index"),
                "chunk_count": payload.get("chunk_count"),
                "headings": payload.get("headings") or [],
                "text": text,
                "context": payload.get("context") or text,
                "score": p.get("score"),
            })
    return hits


# ---------------- chat (streaming) ----------------
class Msg(pydantic.BaseModel):
    role: str
    content: str


class ChatIn(pydantic.BaseModel):
    model: str
    capability: str = "chat"
    messages: list[Msg] = []
    system_prompt: str = ""
    temperature: float | None = None
    max_tokens: int | None = None
    image: str = ""
    use_skills: bool = True
    use_mcp: bool = True
    collection: str = ""
    embedding_model: str = ""
    memory_k: int = 4
    pinned_docs: list[str] = []


def _check_model(mid: str) -> None:
    if not mid:
        raise HTTPException(400, "model is required")
    if access.gate_open():
        return
    base_mid = mid.split("--")[0]
    if _raw_is_private(base_mid):
        raise HTTPException(404, f"model '{mid}' not found")
    allow = access.view_allow()
    if allow is not None and mid not in allow:
        raise HTTPException(404, f"model '{mid}' not found")


@router.post("/api/assistant/chat")
async def assistant_chat(c: ChatIn, request: Request):
    _check_model(c.model)
    st = swap_manager.status()
    if not st.get("running"):
        raise HTTPException(503, "swap not running — Launch All first")

    ctx = await run_in_threadpool(_context, request)
    system = (c.system_prompt or "").strip()
    extra = _context_prompt(ctx, c.use_skills, c.use_mcp)

    last_user = next((m.content for m in reversed(c.messages)
                      if m.role == "user"), "")
    hits = []
    if c.collection and c.embedding_model and last_user:
        try:
            hits = await _recall(c.collection, c.embedding_model, last_user,
                                 c.memory_k)
        except Exception:
            hits = []
        if hits:
            def _fmt(i, h):
                where = h.get("source") or "?"
                if h.get("chunk_index") is not None:
                    where += f" chunk {int(h['chunk_index']) + 1}/{h.get('chunk_count') or '?'}"
                body = (h.get("context") or h.get("text") or "")[:2000]
                if h.get("context"):
                    body += "\n(source document available as doc_id " + \
                        str(h.get("doc_id") or "") + ")"
                return f"- [{where}] {body}"
            mem = "\n".join(_fmt(i, h) for i, h in enumerate(hits))
            extra = (extra + "\n\n" if extra else "") + \
                "Relevant memory from collection " + c.collection + ":\n" + mem
    if c.pinned_docs and c.collection:
        budget = 40000
        parts = []
        for did in list(dict.fromkeys(c.pinned_docs))[:4]:
            try:
                doc = await ingest.reconstruct(c.collection, str(did))
            except Exception:
                doc = None
            if not doc or not doc.get("text"):
                continue
            title = doc.get("title") or doc.get("source") or did
            text = doc["text"]
            if budget <= 0:
                break
            snippet = text[:budget]
            budget -= len(snippet)
            note = "" if len(snippet) == len(text) else \
                f"\n[truncated: {len(text) - len(snippet)} more chars]"
            parts.append(f"=== {title} (doc_id {did}) ===\n{snippet}{note}")
        if parts:
            extra = (extra + "\n\n" if extra else "") + \
                "Documents the user uploaded in this conversation. Use them " \
                "to answer (e.g. summaries):\n" + "\n\n".join(parts)

    if extra:
        system = (system + "\n\n" if system else "") + extra

    msgs = ([{"role": "system", "content": system}] if system else [])
    for m in c.messages:
        msgs.append({"role": m.role, "content": m.content})
    if c.image:
        if msgs and msgs[-1].get("role") == "user":
            msgs[-1] = {"role": "user", "content": [
                {"type": "text", "text": msgs[-1].get("content") or ""},
                {"type": "image_url", "image_url": {"url": c.image}}]}
        else:
            msgs.append({"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": c.image}}]})

    # Temperature / max tokens are intentionally NOT sent: each model's own
    # launch config (its flags) defines them. Sending values here would
    # override per-model selections.
    payload = {"model": c.model, "messages": msgs, "stream": True}
    if c.temperature is not None:
        payload["temperature"] = c.temperature
    if c.max_tokens is not None:
        payload["max_tokens"] = c.max_tokens
    fwd = {}
    sid = request.cookies.get("farm_session") if request else ""
    if sid:
        fwd["cookie"] = f"farm_session={sid}"
    tok = access.request_key(request) if request else ""
    if tok:
        fwd["authorization"] = f"Bearer {tok}"

    base = _gateway_url("")

    async def gen():
        q: asyncio.Queue = asyncio.Queue(maxsize=256)

        async def pump():
            timeout = httpx.Timeout(connect=10.0, read=None, write=60.0,
                                    pool=60.0)
            try:
                async with httpx.AsyncClient(timeout=timeout) as client:
                    async with client.stream(
                            "POST", f"{base}/v1/chat/completions",
                            json=payload, headers=fwd) as up:
                        if up.status_code != 200:
                            body = (await up.aread()).decode()[:2000]
                            try:
                                detail = json.loads(body).get(
                                    "error", {}).get("message", body)
                            except Exception:
                                detail = body or f"upstream {up.status_code}"
                            await q.put(("error", detail))
                            return
                        async for line in up.aiter_lines():
                            if line.strip():
                                await q.put(("line", line))
                await q.put(("done", None))
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                await q.put(("error", f"swap error: {e}"))

        task = asyncio.create_task(pump())
        try:
            yield ": connected\n\n"
            if hits:
                yield "data: " + json.dumps({"memory": hits}) + "\n\n"
            while True:
                try:
                    kind, value = await asyncio.wait_for(q.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if kind == "line":
                    yield value + "\n"
                elif kind == "error":
                    yield f"data: {json.dumps({'error': value})}\n\n"
                    break
                else:
                    break
        finally:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


# ---------------- decision proxy ----------------
class DecisionIn(pydantic.BaseModel):
    model: str
    state: str
    questions: dict


@router.post("/api/assistant/decision")
async def assistant_decision(d: DecisionIn, request: Request):
    _check_model(d.model)
    fwd = _gateway_headers(request)
    try:
        async with httpx.AsyncClient(timeout=7200) as client:
            r = await client.post(_gateway_url("/v1/systemone"),
                                  json={"model": d.model, "state": d.state,
                                        "questions": d.questions},
                                  headers=fwd)
            if r.status_code != 200:
                try:
                    msg = (r.json().get("error") or {}).get("message")
                except Exception:
                    msg = r.text[:400]
                raise HTTPException(r.status_code, msg or "decision failed")
            return r.json()
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, str(e))


# ---------------- decision chat (chat model styles input, then decision model) ----
_DECIDE_SYSTEM = """You prepare input for a decision model. Read the conversation and \
return ONLY a JSON object, no prose, no code fences:
{"state": "<concise factual situation>", "questions": {"decision": {"type": "choice", \
"instructions": "<the question to decide>", "criteria": {"<option>": "<short description>"}}}}
Rules: 2-8 short option keys; each option is a possible answer; state summarises the \
situation and any constraints; do not invent facts."""


def _extract_json(text: str) -> dict:
    t = (text or "").strip()
    t = re.sub(r"^```(?:json)?", "", t).strip()
    t = re.sub(r"```$", "", t).strip()
    start, end = t.find("{"), t.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("no JSON object in model output")
    return json.loads(t[start:end + 1])


async def _complete(model: str, messages: list, system: str,
                    request: Request) -> str:
    payload = {"model": model, "temperature": 0.2, "max_tokens": 900,
               "messages": ([{"role": "system", "content": system}]
                            if system else []) + messages}
    timeout = httpx.Timeout(connect=10.0, read=3600.0, write=60.0, pool=60.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        r = await client.post(_gateway_url("/v1/chat/completions"),
                              json=payload,
                              headers=_gateway_headers(request))
        if r.status_code != 200:
            try:
                msg = (r.json().get("error") or {}).get("message")
            except Exception:
                msg = r.text[:400]
            raise HTTPException(r.status_code, msg or "model call failed")
        data = r.json()
    return ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""


async def _prepare_decision(chat_model, messages, system, request) -> dict:
    convo = "\n".join(f"{m.role}: {m.content}" for m in messages[-10:])
    user = ("Conversation so far:\n" + convo +
            "\n\nReturn the decision JSON now.")
    sys_prompt = _DECIDE_SYSTEM + (
        "\n\nExtra instructions:\n" + system if (system or "").strip() else "")
    content = await _complete(chat_model, [{"role": "user", "content": user}],
                              sys_prompt, request)
    try:
        data = _extract_json(content)
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"model did not return valid JSON ({e})")
    state = str(data.get("state") or "").strip()
    questions = data.get("questions")
    if not state:
        raise ValueError("prepared JSON is missing 'state'")
    if not isinstance(questions, dict) or not questions:
        raise ValueError("prepared JSON is missing 'questions'")
    norm = {}
    for qid, q in questions.items():
        if not isinstance(q, dict) or str(q.get("type")) != "choice":
            raise ValueError("only 'choice' questions are supported")
        criteria = q.get("criteria")
        if not isinstance(criteria, dict) or len(criteria) < 2:
            raise ValueError("a choice question needs at least 2 options")
        norm[str(qid)] = {
            "type": "choice",
            "instructions": str(q.get("instructions") or "Choose the best option"),
            "criteria": {str(k): (None if v is None else str(v))
                         for k, v in criteria.items()},
        }
    return {"state": state, "questions": norm}


class DecideChatIn(pydantic.BaseModel):
    chat_model: str
    decision_model: str
    messages: list[Msg] = []
    system_prompt: str = ""


def _decision_context(prepared, decision):
    lines = ["A TypeSafe/Laya decision model evaluated the user's request."]
    if prepared.get("state"):
        lines.append("Situation: " + str(prepared["state"]))
    for qid, ans in (decision.get("answers") or {}).items():
        if not isinstance(ans, dict) or ans.get("type") != "choice":
            continue
        probs = ans.get("probabilities") or {}
        top = sorted(probs.items(), key=lambda kv: kv[1], reverse=True)[:6]
        lines.append(
            f"Decision '{qid}': {ans.get('choice')} "
            f"(confidence {ans.get('confidence')}). Options: "
            + ", ".join(f"{k}={v:.2f}" for k, v in top))
    lines.append(
        "Answer the user's last message using this decision. Present the "
        "recommendation and brief reasoning naturally; do not dump raw JSON.")
    return "\n".join(lines)


@router.post("/api/assistant/decide")
async def assistant_decide_chat(d: DecideChatIn, request: Request):
    """Chat-integrated decision: the chat model structures the request, the
    decision model answers, then the chat model replies in natural language.
    Streams SSE: a `decision` event first, then chat deltas."""
    _check_model(d.chat_model)
    _check_model(d.decision_model)
    st = swap_manager.status()
    if not st.get("running"):
        raise HTTPException(503, "swap not running — Launch All first")
    try:
        prepared = await _prepare_decision(
            d.chat_model, d.messages, d.system_prompt, request)
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(400, f"could not prepare decision: {e}")
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"decision preparation failed: {e}")
    try:
        async with httpx.AsyncClient(timeout=7200) as client:
            r = await client.post(
                _gateway_url("/v1/systemone"),
                json={"model": d.decision_model, "state": prepared["state"],
                      "questions": prepared["questions"]},
                headers=_gateway_headers(request))
            if r.status_code != 200:
                try:
                    msg = (r.json().get("error") or {}).get("message")
                except Exception:
                    msg = r.text[:400]
                raise HTTPException(r.status_code, msg or "decision failed")
            decision = r.json()
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, str(e))

    system = (d.system_prompt or "").strip()
    context = _decision_context(prepared, decision)
    system = (system + "\n\n" if system else "") + context
    msgs = [{"role": "system", "content": system}] + [
        {"role": m.role, "content": m.content} for m in d.messages]
    payload = {"model": d.chat_model, "messages": msgs, "stream": True}
    fwd = {}
    sid = request.cookies.get("farm_session") if request else ""
    if sid:
        fwd["cookie"] = f"farm_session={sid}"
    tok = access.request_key(request) if request else ""
    if tok:
        fwd["authorization"] = f"Bearer {tok}"

    base = _gateway_url("")
    event = {"decision": {"prepared": prepared,
                          "answers": decision.get("answers") or {},
                          "decision_model": d.decision_model,
                          "chat_model": d.chat_model}}

    async def gen():
        yield "data: " + json.dumps(event) + "\n\n"
        q: asyncio.Queue = asyncio.Queue(maxsize=256)

        async def pump():
            timeout = httpx.Timeout(connect=10.0, read=None, write=60.0,
                                    pool=60.0)
            try:
                async with httpx.AsyncClient(timeout=timeout) as client:
                    async with client.stream(
                            "POST", f"{base}/v1/chat/completions",
                            json=payload, headers=fwd) as up:
                        if up.status_code != 200:
                            body = (await up.aread()).decode()[:2000]
                            await q.put(("error", body))
                            return
                        async for line in up.aiter_lines():
                            if line.strip():
                                await q.put(("line", line))
                await q.put(("done", None))
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                await q.put(("error", f"swap error: {e}"))

        task = asyncio.create_task(pump())
        try:
            yield ": connected\n\n"
            while True:
                try:
                    kind, value = await asyncio.wait_for(q.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if kind == "line":
                    yield value + "\n"
                elif kind == "error":
                    yield f"data: {json.dumps({'error': value})}\n\n"
                    break
                else:
                    break
        finally:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


# ---------------- document ingest ----------------
class DocFile(pydantic.BaseModel):
    filename: str
    data_b64: str


class IngestIn(pydantic.BaseModel):
    collection: str
    model: str
    files: list[DocFile] = []
    chunk_size: int = 900
    overlap: int = 120
    distance: str = "Cosine"


_TEXT_EXT = {"txt", "md", "markdown", "rst", "log", "csv", "tsv", "json",
             "yaml", "yml", "toml", "ini", "cfg", "xml", "html", "htm",
             "py", "js", "ts", "tsx", "jsx", "sh", "css", "sql", "c", "h",
             "cpp", "go", "rs", "java"}


def _strip_html(html: str) -> str:
    html = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", html)
    text = re.sub(r"(?s)<[^>]+>", " ", html)
    for a, b in (("&nbsp;", " "), ("&amp;", "&"), ("&lt;", "<"),
                 ("&gt;", ">"), ("&#39;", "'"), ("&quot;", '"')):
        text = text.replace(a, b)
    return re.sub(r"[ \t]+", " ", text)


def extract_text(filename: str, data: bytes) -> str:
    """Best-effort text extraction for common document types."""
    ext = (filename.rsplit(".", 1)[-1] if "." in filename else "").lower()
    if ext == "pdf":
        try:
            from pypdf import PdfReader
        except Exception:
            raise ValueError("PDF support needs the 'pypdf' package")
        reader = PdfReader(io.BytesIO(data))
        return "\n\n".join((p.extract_text() or "") for p in reader.pages)
    if ext in ("docx", "doc"):
        try:
            import docx
        except Exception:
            raise ValueError("DOCX support needs the 'python-docx' package")
        document = docx.Document(io.BytesIO(data))
        return "\n".join(p.text for p in document.paragraphs)
    if ext in ("xlsx", "xlsm"):
        try:
            import openpyxl
        except Exception:
            raise ValueError("XLSX support needs the 'openpyxl' package")
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True,
                                    data_only=True)
        out = []
        for ws in wb.worksheets:
            out.append(f"# Sheet: {ws.title}")
            for row in ws.iter_rows(values_only=True):
                cells = ["" if c is None else str(c) for c in row]
                if any(cells):
                    out.append("\t".join(cells))
        return "\n".join(out)
    text = data.decode("utf-8", "replace")
    if ext in ("html", "htm", "xml"):
        return _strip_html(text)
    if ext in ("json",):
        try:
            return json.dumps(json.loads(text), indent=2)
        except Exception:
            return text
    if ext in _TEXT_EXT or not ext:
        return text
    # unknown binary type: refuse rather than embed garbage
    raise ValueError(f"unsupported file type '.{ext}'")


def _require_collection(request: Request, name: str,
                        allow_create: bool = False) -> None:
    available, reason = _memory_state()
    if not available:
        raise HTTPException(503, f"memory is disabled: {reason}")
    if not _granted(request, name):
        raise HTTPException(403,
                            f"collection '{name}' is not granted to this key")
    if name not in qdrant.collections() and not allow_create:
        raise HTTPException(400, f"collection '{name}' does not exist")


@router.post("/api/assistant/ingest")
async def assistant_ingest(k: IngestIn, request: Request):
    if not k.files:
        raise HTTPException(400, "no files")
    _require_collection(request, k.collection, allow_create=True)
    sources = []
    errors = []
    for f in k.files:
        try:
            data = base64.b64decode(f.data_b64 or "")
        except Exception:
            errors.append(f"{f.filename}: invalid base64")
            continue
        if len(data) > _MAX_DOC_BYTES:
            errors.append(f"{f.filename}: too large (>{_MAX_DOC_BYTES} bytes)")
            continue
        try:
            text = extract_text(f.filename, data)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{f.filename}: {e}")
            continue
        text = (text or "").strip()
        if not text:
            errors.append(f"{f.filename}: no text extracted")
            continue
        sources.append({"type": "text", "text": text[:_MAX_DOC_CHARS],
                        "label": f.filename})
    if not sources:
        raise HTTPException(400, "; ".join(errors) or "nothing to ingest")
    try:
        result = await ingest.ingest(k.collection, k.model, sources,
                                     chunk_size=k.chunk_size,
                                     overlap=k.overlap, distance=k.distance)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"ingest failed: {e}")
    result["errors"] = errors
    return result


# ---------------- memory management (per granted collection) ----------------
class MemoryNameIn(pydantic.BaseModel):
    name: str


class MemoryCreateIn(pydantic.BaseModel):
    name: str
    model: str = ""


def _scroll_point_ids(name: str) -> list:
    ids, offset = [], None
    while True:
        body = {"limit": 1000, "with_payload": False, "with_vector": False}
        if offset is not None:
            body["offset"] = offset
        st, data = qdrant.request(
            "POST", f"/collections/{name}/points/scroll", body)
        if st != 200 or not isinstance(data, dict):
            raise RuntimeError(f"scroll failed: {data}")
        result = data.get("result") or {}
        pts = result.get("points") or []
        ids.extend(p.get("id") for p in pts if p.get("id") is not None)
        offset = result.get("next_page_offset")
        if not pts or offset is None:
            break
    return ids


def _clear_points(name: str) -> int:
    ids = _scroll_point_ids(name)
    for i in range(0, len(ids), 1000):
        st, body = qdrant.request(
            "POST", f"/collections/{name}/points/delete?wait=true",
            {"points": ids[i:i + 1000]})
        if st not in (200, 201):
            raise RuntimeError(f"delete failed: {body}")
    return len(ids)


def _granted(request: Request, name: str) -> bool:
    allow = access.request_qdrant_allow(request)
    return (allow is None or name in allow
            or name == _user_collection(request))


@router.post("/api/assistant/memory/create")
async def memory_create(k: MemoryCreateIn, request: Request):
    available, reason = _memory_state()
    if not available:
        raise HTTPException(503, f"memory is disabled: {reason}")
    try:
        name = ingest._valid_name(k.name)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not _granted(request, name):
        raise HTTPException(403, f"collection '{name}' is not granted to this key")
    if name in qdrant.collections():
        return {"ok": True, "created": False}
    if not (k.model or "").strip():
        raise HTTPException(400, "embedding model is required to create a collection")
    try:
        vectors = await ingest.embed_texts(k.model, ["hello"])
        dim = len(vectors[0]) if vectors and vectors[0] else 0
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"embedding failed: {e}")
    if not dim:
        raise HTTPException(502, "embedding model returned no vector")
    st, body = qdrant.create_collection(name, dim, "Cosine")
    if st not in (200, 201):
        raise HTTPException(502, f"create failed: {body}")
    addon_config.set_rag_collection_meta(name, {
        "dim": dim, "distance": "Cosine", "model": k.model, "count": 0})
    return {"ok": True, "created": True, "dim": dim}


@router.post("/api/assistant/memory/clear")
async def memory_clear(k: MemoryNameIn, request: Request):
    _require_collection(request, k.name)
    try:
        deleted = await run_in_threadpool(_clear_points, k.name)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"clear failed: {e}")
    return {"ok": True, "deleted": deleted}


@router.post("/api/assistant/memory/delete")
async def memory_delete(k: MemoryNameIn, request: Request):
    available, reason = _memory_state()
    if not available:
        raise HTTPException(503, f"memory is disabled: {reason}")
    name = (k.name or "").strip()
    if not name:
        raise HTTPException(400, "collection name required")
    if not _granted(request, name):
        raise HTTPException(403, f"collection '{name}' is not granted to this key")
    meta = addon_config.rag_collection_meta().get(name) or {}

    def _do():
        st, body = qdrant.delete_collection(name)
        if st not in (200, 201, 202, 204):
            raise RuntimeError(f"delete failed: {body}")
        recreated = False
        if meta.get("dim"):
            s2, b2 = qdrant.create_collection(
                name, int(meta["dim"]), meta.get("distance") or "Cosine")
            recreated = s2 in (200, 201)
        return recreated

    try:
        recreated = await run_in_threadpool(_do)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"delete failed: {e}")
    return {"ok": True, "deleted": True, "recreated": recreated}


@router.post("/api/assistant/memory/ensure")
async def memory_ensure(request: Request):
    """Create this user's own memory collection (<login>-assistant-farm) the
    first time they open the Assistant, when Qdrant is available."""
    name = _user_collection(request)
    available, reason = _memory_state()
    if not available:
        return {"collection": name, "created": False, "available": False,
                "reason": reason}
    try:
        if name in qdrant.collections():
            return {"collection": name, "created": False, "available": True}
    except Exception:
        pass
    ctx = await run_in_threadpool(_context, request)
    emb = ctx.get("embedding") or []
    if not emb:
        return {"collection": name, "created": False, "available": True,
                "reason": "no embedding model available"}
    model = emb[0]
    try:
        vectors = await ingest.embed_texts(model, ["hello"])
        dim = len(vectors[0]) if vectors and vectors[0] else 0
    except Exception as e:  # noqa: BLE001
        return {"collection": name, "created": False, "available": True,
                "reason": f"embedding failed: {e}"}
    if not dim:
        return {"collection": name, "created": False, "available": True,
                "reason": "embedding model returned no vector"}
    st, body = qdrant.create_collection(name, dim, "Cosine")
    if st not in (200, 201):
        return {"collection": name, "created": False, "available": True,
                "reason": f"create failed: {body}"}
    addon_config.set_rag_collection_meta(name, {
        "dim": dim, "distance": "Cosine", "model": model, "count": 0})
    return {"collection": name, "created": True, "dim": dim, "available": True}


class DocumentIn(pydantic.BaseModel):
    collection: str
    doc_id: str


@router.post("/api/assistant/memory/document")
async def memory_document(k: DocumentIn, request: Request):
    """Reconstruct a full document from its stored chunks (by doc_id)."""
    _require_collection(request, k.collection)
    try:
        doc = await ingest.reconstruct(k.collection, k.doc_id)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not doc:
        raise HTTPException(404, "document not found")
    return doc
