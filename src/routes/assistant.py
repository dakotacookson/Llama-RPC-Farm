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
import logging
import os
import re
import secrets
import time

import httpx
import pydantic
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from logging.handlers import RotatingFileHandler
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
from farm_addons import qdrant, ingest, config as addon_config, skills, terminal
from farm_addons.manager import manager as mcp_manager
from routes import skills_host


def _require_enabled():
    if not features.assistant_enabled():
        raise HTTPException(status_code=404, detail="not found")


router = APIRouter(dependencies=[Depends(_require_enabled)])

_ASSISTANT_LOG = os.path.join(runtime_paths.data_dir(), "config",
                              "assistant", "assistant.log")
_ALOG = logging.getLogger("llama_farm.assistant")
if not _ALOG.handlers:
    try:
        os.makedirs(os.path.dirname(_ASSISTANT_LOG), exist_ok=True)
        _h = RotatingFileHandler(_ASSISTANT_LOG, maxBytes=2 * 1024 * 1024,
                                 backupCount=2, encoding="utf-8")
        _h.setFormatter(logging.Formatter(
            "%(asctime)s %(levelname)s %(message)s"))
        _ALOG.addHandler(_h)
        _ALOG.setLevel(logging.INFO)
        _ALOG.propagate = False
        try:
            os.chmod(_ASSISTANT_LOG, 0o600)
        except OSError:
            pass
    except OSError:
        pass


def _alog(msg, *args, level=logging.INFO):
    try:
        _ALOG.log(level, msg, *args)
    except Exception:
        pass


_MAX_DOC_BYTES = 8 * 1024 * 1024
_MAX_DOC_CHARS = 2_000_000
_MAX_HISTORY = 400
_MAX_CHATS = 100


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
    "collection", "system_prompt", "temperature",
    "max_tokens", "skills", "mcp_servers", "terminal",
}


_ASSISTANT_KDF_SALT = b"llama-rpc-farm/assistant/store/v1"


def _store_key(request: Request) -> str:
    """The caller's access identity for at-rest encryption.

    Bearer key first, then the web-login cookie's mapped key. The key is used
    only to derive an AES-GCM key for this request and is never persisted.
    """
    try:
        return (access.request_key(request)
                or access.request_token_from_scope(request.scope) or "").strip()
    except Exception:
        return ""


def _fallback_secret() -> bytes:
    """Install-local secret for keyless console history (not for users)."""
    path = os.path.join(os.path.dirname(_history_path("console")), ".secret")
    try:
        with open(path, "rb") as f:
            raw = f.read()
        if len(raw) >= 32:
            return raw[:32]
    except OSError:
        pass
    raw = secrets.token_bytes(32)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
    except OSError:
        pass
    return raw


def _encryption_key(owner: str, key: str = "") -> bytes:
    ikm = (key or "").encode("utf-8") or _fallback_secret()
    return HKDF(algorithm=hashes.SHA256(), length=32,
                salt=_ASSISTANT_KDF_SALT,
                info=("assistant:" + owner).encode("utf-8")).derive(ikm)


def _clean_messages(messages) -> list:
    clean = []
    for m in (messages or [])[:_MAX_HISTORY]:
        if not isinstance(m, dict):
            continue
        item = {"role": str(m.get("role") or "user"),
                "content": str(m.get("content") or "")[:200_000]}
        if item["role"] == "assistant":
            reasoning = m.get("reasoning")
            if reasoning:
                item["reasoning"] = str(reasoning)[:200_000]
        clean.append(item)
    return clean


def _derive_title(messages, fallback: str = "New chat") -> str:
    for m in (messages or []):
        if not isinstance(m, dict) or m.get("role") != "user":
            continue
        text = re.sub(r"\s+", " ", str(m.get("content") or "")).strip()
        if text:
            return text[:60]
    return fallback


def _normalize_store(data: dict) -> dict:
    """Upgrade legacy single-history stores to encrypted chat conversations."""
    if not isinstance(data, dict):
        return {}
    convs = data.get("conversations")
    if not isinstance(convs, list):
        convs = []
        legacy = data.pop("messages", None)
        if isinstance(legacy, list) and legacy:
            cid = secrets.token_hex(8)
            now = time.time()
            convs.append({"id": cid,
                          "title": _derive_title(legacy),
                          "messages": _clean_messages(legacy),
                          "pinned_docs": [],
                          "created": now, "updated": now})
            data["active_chat"] = cid
        data["conversations"] = convs
    clean = []
    for c in convs:
        if not isinstance(c, dict):
            continue
        cid = re.sub(r"[^A-Za-z0-9_-]+", "", str(c.get("id") or ""))[:32]
        if not cid:
            cid = secrets.token_hex(8)
        msgs = _clean_messages(c.get("messages"))
        clean.append({"id": cid,
                      "title": str(c.get("title") or _derive_title(msgs))[:120],
                      "messages": msgs,
                      "pinned_docs": [str(x)[:64] for x in
                                      (c.get("pinned_docs") or [])[:16]],
                      "created": float(c.get("created") or time.time()),
                      "updated": float(c.get("updated") or time.time())})
    clean.sort(key=lambda c: c["updated"], reverse=True)
    data["conversations"] = clean[:_MAX_CHATS]
    ids = [c["id"] for c in data["conversations"]]
    active = str(data.get("active_chat") or "")
    data["active_chat"] = active if active in ids else (ids[0] if ids else None)
    return data


def _read_store(owner: str, key: str = "") -> dict:
    """Read and decrypt one user's store; migrate legacy plaintext on read."""
    try:
        with open(_history_path(owner), "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return {}
    if isinstance(data, list):
        data = {"messages": data}
    if not isinstance(data, dict):
        return {}
    if data.get("v") == 1 and data.get("ct") and data.get("nonce"):
        try:
            nonce = base64.b64decode(data["nonce"])
            ct = base64.b64decode(data["ct"])
            plain = AESGCM(_encryption_key(owner, key)).decrypt(nonce, ct, None)
            decoded = json.loads(plain.decode("utf-8"))
            return _normalize_store(decoded if isinstance(decoded, dict) else {})
        except Exception:
            return {}
    # Legacy plaintext: normalize + encrypt in place after a successful read.
    data = _normalize_store(data)
    try:
        _write_store(owner, data, key)
    except Exception:
        pass
    return data


def _write_store(owner: str, data: dict, key: str = "") -> None:
    path = _history_path(owner)
    d = dict(data or {})
    d["updated"] = time.time()
    try:
        plain = json.dumps(d, separators=(",", ":")).encode("utf-8")
        nonce = secrets.token_bytes(12)
        ct = AESGCM(_encryption_key(owner, key)).encrypt(nonce, plain, None)
        envelope = {"v": 1,
                    "nonce": base64.b64encode(nonce).decode("ascii"),
                    "ct": base64.b64encode(ct).decode("ascii")}
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(envelope, f)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except Exception:
        pass


def _load_history(owner: str, key: str = "") -> list:
    data = _read_store(owner, key)
    convs = data.get("conversations") or []
    active = data.get("active_chat")
    chat = next((c for c in convs if c.get("id") == active),
                convs[0] if convs else None)
    return _clean_messages((chat or {}).get("messages"))


def _save_history(owner: str, messages: list, key: str = "") -> None:
    data = _read_store(owner, key)
    convs = data.get("conversations") or []
    active = data.get("active_chat")
    chat = next((c for c in convs if c.get("id") == active),
                convs[0] if convs else None)
    clean = _clean_messages(messages)
    if chat is None:
        cid = secrets.token_hex(8)
        now = time.time()
        chat = {"id": cid, "title": _derive_title(clean),
                "messages": clean, "pinned_docs": [],
                "created": now, "updated": now}
        convs.insert(0, chat)
        data["active_chat"] = cid
    else:
        chat["messages"] = clean
        if not chat.get("title") or chat.get("title") == "New chat":
            chat["title"] = _derive_title(clean)
        chat["updated"] = time.time()
    data["conversations"] = convs
    _write_store(owner, data, key)


def _load_settings(owner: str, key: str = "") -> dict:
    s = _read_store(owner, key).get("settings")
    return s if isinstance(s, dict) else {}


def _save_settings(owner: str, settings: dict, key: str = "") -> None:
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
        elif k in ("skills", "mcp_servers"):
            vals = v if isinstance(v, list) else []
            clean[k] = [str(x)[:160] for x in vals[:200]]
        elif k == "terminal":
            clean[k] = bool(v)
        elif v is not None:
            clean[k] = str(v)[:200]
    data = _read_store(owner, key)
    data["settings"] = clean
    _write_store(owner, data, key)


def _find_chat(data: dict, chat_id: str):
    for c in (data.get("conversations") or []):
        if c.get("id") == chat_id:
            return c
    return None


def _chat_view(c: dict, active: str = "") -> dict:
    return {"id": c["id"], "title": c.get("title") or "New chat",
            "messages": c.get("messages") or [],
            "pinned_docs": c.get("pinned_docs") or [],
            "created": c.get("created"), "updated": c.get("updated"),
            "active": c["id"] == active}


def _list_chats(owner: str, key: str = "") -> dict:
    data = _read_store(owner, key)
    active = data.get("active_chat") or ""
    chats = []
    for c in data.get("conversations") or []:
        chats.append({"id": c["id"], "title": c.get("title") or "New chat",
                      "message_count": len(c.get("messages") or []),
                      "updated": c.get("updated"),
                      "active": c["id"] == active})
    return {"active": active, "chats": chats}


def _create_chat(owner: str, title: str = "", key: str = "") -> dict:
    data = _read_store(owner, key)
    now = time.time()
    cid = secrets.token_hex(8)
    chat = {"id": cid, "title": (title or "").strip()[:120] or "New chat",
            "messages": [], "pinned_docs": [],
            "created": now, "updated": now}
    data.setdefault("conversations", [])[:0] = [chat]
    data["active_chat"] = cid
    _write_store(owner, data, key)
    return _chat_view(chat, cid)


def _get_chat(owner: str, chat_id: str, key: str = "") -> dict | None:
    data = _read_store(owner, key)
    chat = _find_chat(data, chat_id)
    if chat is None:
        return None
    data["active_chat"] = chat_id
    _write_store(owner, data, key)
    return _chat_view(chat, chat_id)


def _save_chat(owner: str, chat_id: str, messages: list,
               title: str | None = None, pinned_docs: list | None = None,
               key: str = "") -> dict | None:
    data = _read_store(owner, key)
    chat = _find_chat(data, chat_id)
    if chat is None:
        return None
    chat["messages"] = _clean_messages(messages)
    if title is not None:
        chat["title"] = str(title or "").strip()[:120] or "New chat"
    elif not chat.get("title") or chat.get("title") == "New chat":
        chat["title"] = _derive_title(chat["messages"])
    if pinned_docs is not None:
        chat["pinned_docs"] = [str(x)[:64] for x in (pinned_docs or [])[:16]]
    chat["updated"] = time.time()
    data["active_chat"] = chat_id
    _write_store(owner, data, key)
    return _chat_view(chat, chat_id)


def _clear_chat(owner: str, chat_id: str, key: str = "") -> dict | None:
    data = _read_store(owner, key)
    chat = _find_chat(data, chat_id)
    if chat is None:
        return None
    chat["messages"] = []
    chat["pinned_docs"] = []
    chat["title"] = "New chat"
    chat["updated"] = time.time()
    data["active_chat"] = chat_id
    _write_store(owner, data, key)
    return _chat_view(chat, chat_id)


def _delete_chat(owner: str, chat_id: str, key: str = "") -> bool:
    data = _read_store(owner, key)
    convs = data.get("conversations") or []
    kept = [c for c in convs if c.get("id") != chat_id]
    if len(kept) == len(convs):
        return False
    data["conversations"] = kept
    if data.get("active_chat") == chat_id:
        data["active_chat"] = kept[0]["id"] if kept else None
    _write_store(owner, data, key)
    return True


@router.get("/api/assistant/chats")
async def list_chats(request: Request):
    return _list_chats(_owner(request), _store_key(request))


class ChatCreateIn(pydantic.BaseModel):
    title: str = ""


@router.post("/api/assistant/chats")
async def create_chat(k: ChatCreateIn, request: Request):
    return _create_chat(_owner(request), k.title, _store_key(request))


@router.get("/api/assistant/chats/{chat_id}")
async def get_chat(chat_id: str, request: Request):
    chat = _get_chat(_owner(request), chat_id, _store_key(request))
    if chat is None:
        raise HTTPException(404, "chat not found")
    return chat


class ChatSaveIn(pydantic.BaseModel):
    messages: list = []
    title: str | None = None
    pinned_docs: list[str] | None = None


@router.post("/api/assistant/chats/{chat_id}")
async def save_chat(chat_id: str, k: ChatSaveIn, request: Request):
    chat = _save_chat(_owner(request), chat_id, k.messages, k.title,
                      k.pinned_docs, _store_key(request))
    if chat is None:
        raise HTTPException(404, "chat not found")
    return chat


@router.post("/api/assistant/chats/{chat_id}/clear")
async def clear_chat(chat_id: str, request: Request):
    chat = _clear_chat(_owner(request), chat_id, _store_key(request))
    if chat is None:
        raise HTTPException(404, "chat not found")
    return chat


@router.delete("/api/assistant/chats/{chat_id}")
async def delete_chat(chat_id: str, request: Request):
    ok = _delete_chat(_owner(request), chat_id, _store_key(request))
    if not ok:
        raise HTTPException(404, "chat not found")
    return {"ok": True, "chats": _list_chats(_owner(request), _store_key(request))}


@router.get("/api/assistant/history")
async def get_history(request: Request):
    return {"messages": _load_history(_owner(request), _store_key(request))}


class HistoryIn(pydantic.BaseModel):
    messages: list = []


@router.post("/api/assistant/history")
async def put_history(k: HistoryIn, request: Request):
    _save_history(_owner(request), k.messages, _store_key(request))
    return {"ok": True}


@router.delete("/api/assistant/history")
async def clear_history(request: Request):
    _save_history(_owner(request), [], _store_key(request))
    return {"ok": True}


class SettingsIn(pydantic.BaseModel):
    settings: dict = {}


@router.get("/api/assistant/settings")
async def get_assistant_settings(request: Request):
    return {"settings": _load_settings(_owner(request), _store_key(request))}


@router.post("/api/assistant/settings")
async def put_assistant_settings(k: SettingsIn, request: Request):
    _save_settings(_owner(request), k.settings or {}, _store_key(request))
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
                           "description": (getattr(t, "description", "") or "")[:200],
                           "inputSchema": (getattr(t, "inputSchema", None)
                                           or {"type": "object",
                                               "properties": {}})}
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
    terminal_installed = False
    terminal_running = False
    try:
        tst = terminal.status()
        tc = tst.get("container") or {}
        terminal_installed = bool(tc.get("exists"))
        terminal_running = bool(tc.get("running"))
    except Exception:
        pass
    return {"chat": chat, "vision": vision, "audio": audio,
            "embedding": emb, "decision": dec,
            "skills": sk, "mcp": mcp, "collections": colls,
            "collections_granted": granted,
            "user_collection": user_coll,
            "memory_available": mem_available,
            "memory_reason": mem_reason,
            "memory_meta": addon_config.rag_collection_meta(),
            "terminal_installed": terminal_installed,
            "terminal_running": terminal_running}


@router.get("/api/assistant/config")
async def assistant_config(request: Request):
    return await run_in_threadpool(_context, request)


def _context_prompt(ctx: dict, use_skills: bool, use_mcp: bool,
                    skills_sel=None, mcp_sel=None) -> str:
    lines = []
    if use_skills and ctx.get("skills"):
        sel = set(skills_sel) if skills_sel is not None else None
        picked = [s for s in ctx["skills"]
                  if sel is None or s.get("slug") in sel]
        if picked:
            lines.append("Available skills (Agent Skills you may follow):")
            for s in picked:
                lines.append(f"- {s['name']}: {s['description']}")
    if use_mcp and ctx.get("mcp"):
        sel = set(mcp_sel) if mcp_sel is not None else None
        picked = [s for s in ctx["mcp"]
                  if sel is None or s.get("namespace") in sel]
        if picked:
            lines.append("Available MCP tools hosted by this farm "
                         "(namespaced server__tool):")
            for s in picked:
                for t in s["tools"][:60]:
                    desc = (f" — {t['description']}"
                            if t.get("description") else "")
                    lines.append(f"- {s['namespace']}__{t['name']}{desc}")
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


@router.post("/api/assistant/docs/context")
async def assistant_doc_context(k: DocContextIn, request: Request):
    """Reconstruct uploaded docs once for insertion into chat history."""
    _require_collection(request, k.collection)
    ids = list(dict.fromkeys(str(x)[:64] for x in (k.doc_ids or []) if x))[:8]
    budget = 40000
    parts = []
    used = []
    for did in ids:
        try:
            doc = await ingest.reconstruct(k.collection, did)
        except Exception:
            doc = None
        if not doc or not doc.get("text"):
            continue
        text = str(doc["text"])
        if budget <= 0:
            break
        snippet = text[:budget]
        budget -= len(snippet)
        title = doc.get("title") or doc.get("source") or did
        note = "" if len(snippet) == len(text) else \
            f"\n[truncated: {len(text) - len(snippet)} more chars]"
        parts.append(f"=== {title} (doc_id {did}) ===\n{snippet}{note}")
        used.append(did)
    return {"text": "\n\n".join(parts), "doc_ids": used,
            "marker": DOC_CONTEXT_MARKER}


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


async def _recall(collection: str, model: str, query: str, k: int) -> list:
    if not (collection and model and query):
        return []
    vectors = await ingest.embed_texts(model, [query])
    if not vectors or not vectors[0]:
        return []
    st, body = await run_in_threadpool(
        qdrant.request,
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
    images: list[str] = []
    skills: list[str] | None = None
    mcp_servers: list[str] | None = None
    terminal_enabled: bool = False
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


def _silent_wav_uri() -> str:
    import wave
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * 1600)
    return "data:audio/wav;base64," + base64.b64encode(b.getvalue()).decode()


def _swap_running_models() -> set:
    try:
        st = swap_manager.status()
        if not st.get("running"):
            return set()
        import urllib.request
        with urllib.request.urlopen(
                f"http://127.0.0.1:{st['port']}/running", timeout=5) as r:
            data = json.loads(r.read() or b"{}")
        return {str(m.get("model")) for m in (data.get("running") or [])
                if m.get("model") and m.get("state") == "ready"}
    except Exception:
        return set()


class WarmIn(pydantic.BaseModel):
    models: list[str] = []


@router.post("/api/assistant/warm")
async def assistant_warm(w: WarmIn, request: Request):
    """Wait for the selected Assistant models to be loaded before the UI
    starts audio transcription, document ingest, memory recall, or chat."""
    st = swap_manager.status()
    if not st.get("running"):
        raise HTTPException(503, "swap not running — Launch All first")
    models = list(dict.fromkeys(str(m) for m in (w.models or []) if m))
    for mid in models:
        _check_model(mid)
    ready = _swap_running_models()
    todo = [m for m in models if m not in ready]
    _alog("warm_start user=%s models=%s ready=%d todo=%d",
          _login_name(request), ",".join(models), len(ready), len(todo))
    if not todo:
        _alog("warm_done models=%s already_ready=1", ",".join(models))
        return {"ok": True, "models": models, "already_ready": models}
    ctx = await run_in_threadpool(_context, request)
    audio = set(ctx.get("audio") or [])
    emb = set(ctx.get("embedding") or [])
    dec = set(ctx.get("decision") or [])

    async def warm_one(mid: str):
        base = mid.split("--")[0]
        if base in emb:
            path = "/v1/embeddings"
            payload = {"model": mid, "input": "warmup"}
        elif base in audio:
            path = "/v1/chat/completions"
            payload = {"model": mid, "max_tokens": 1, "messages": [{
                "role": "user", "content": [{
                    "type": "input_audio",
                    "input_audio": {"data": _silent_wav_uri(), "format": "wav"},
                }],
            }]}
        elif base in dec:
            path = "/v1/systemone"
            payload = {"model": mid, "state": "warmup",
                       "questions": {"route": {"type": "choice",
                                               "instructions": "Pick one",
                                               "criteria": {"yes": 1,
                                                            "no": 2}}}}
        else:
            path = "/v1/chat/completions"
            payload = {"model": mid, "max_tokens": 1,
                       "messages": [{"role": "user", "content": "hi"}]}
        timeout = httpx.Timeout(connect=10.0, read=7200.0, write=60.0,
                                pool=60.0)
        last = ""
        for attempt in range(3):
            try:
                async with httpx.AsyncClient(timeout=timeout) as client:
                    r = await client.post(_gateway_url(path), json=payload,
                                          headers=_gateway_headers(request))
            except Exception as e:  # noqa: BLE001
                last = f"{type(e).__name__}: {e}"
                _alog("warm_retry model=%s attempt=%d error=%s",
                      mid, attempt + 1, last[:300], level=logging.WARNING)
                if attempt < 2:
                    await asyncio.sleep(1.5 * (attempt + 1))
                    continue
                break
            if r.status_code < 400 or mid in _swap_running_models():
                _alog("warm_ready model=%s", mid)
                return mid
            last = f"HTTP {r.status_code} {r.text[:400]}"
            if r.status_code in (500, 502, 503) and attempt < 2:
                _alog("warm_retry model=%s attempt=%d error=%s",
                      mid, attempt + 1, last[:300], level=logging.WARNING)
                await asyncio.sleep(1.5 * (attempt + 1))
                continue
            break
        _alog("warm_error model=%s error=%s", mid, last[:500],
              level=logging.WARNING)
        raise HTTPException(502, f"warm {mid} failed: {last}")

    results = await asyncio.gather(*(warm_one(m) for m in todo),
                                   return_exceptions=True)
    errors = [str(x) for x in results if isinstance(x, Exception)]
    if errors:
        _alog("warm_done errors=%s", "; ".join(errors)[:800],
              level=logging.WARNING)
        raise HTTPException(502, "; ".join(errors))
    _alog("warm_done models=%s warmed=%s", ",".join(models),
          ",".join(todo))
    return {"ok": True, "models": models, "warmed": todo}


def _dynamic_system_prompt(ctx: dict, c, request: Request) -> str:
    """Build the assistant system prompt from THIS user's live capabilities.

    Only selected skills/MCP servers and enabled tools are described; no
    stale catalog text, no claims about addons that are not available.
    """
    user = _login_name(request)
    parts = [
        f"You are the Llama RPC Farm assistant for {user}.",
        "Be concise, practical, and honest about what you can access. "
        "Use a tool only when it is available and genuinely needed.",
    ]
    catalog = _context_prompt(ctx, True, True, c.skills, c.mcp_servers)
    if catalog:
        parts.append(catalog)
    if c.collection and c.embedding_model:
        parts.append(
            f"Memory is available through the `search_memory` tool for "
            f"collection '{c.collection}'. Call it only when the request "
            "actually needs stored documents or prior context; do not assume "
            "memory contains anything.")
    if c.pinned_docs:
        parts.append(
            "Documents pinned to this conversation are provided below; treat "
            "them as the user's current working context.")
    if c.terminal_enabled and ctx.get("terminal_installed"):
        parts.append(
            "You have a run_terminal tool. It executes shell commands in the "
            "user's sandboxed container (never on the farm host). Prefer "
            "read-only inspection first, avoid destructive commands unless "
            "the user explicitly asks, and summarize the relevant output "
            "instead of dumping huge logs. When you create a file the user "
            "should keep or download, save it under the artifacts/ directory "
            "and tell them the relative path (it appears in the Artifacts tab).")
    if ctx.get("vision"):
        parts.append("An image can be attached to a message; inspect it when "
                     "the user asks about it.")
    if (c.system_prompt or "").strip():
        parts.append("User instructions:\n" + c.system_prompt.strip())
    return "\n\n".join(parts)


_TERMINAL_TOOL = {
    "type": "function",
    "function": {
        "name": "run_terminal",
        "description": (
            "Run a shell command in the user's sandboxed terminal container. "
            "Use this to inspect files, run scripts, install packages, or "
            "gather information. Commands run in the sandbox, never on the "
            "farm host. Save user-facing output files under artifacts/."),
        "parameters": {
            "type": "object",
            "properties": {
                "command": {"type": "string",
                            "description": "Shell command to execute"},
                "cwd": {"type": "string",
                        "description": "Optional working directory"},
            },
            "required": ["command"],
        },
    },
}


_MEMORY_TOOL = {
    "type": "function",
    "function": {
        "name": "search_memory",
        "description": (
            "Search the user's RAG memory collection for relevant stored "
            "documents or prior context. Use only when the user asks about "
            "stored material, history, files, or facts that may be in memory. "
            "Do not call this for ordinary conversation."),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string",
                          "description": "What to search memory for"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 12,
                          "description": "Maximum chunks to return (default 4)"},
            },
            "required": ["query"],
        },
    },
}


def _ensure_terminal_sync():
    try:
        st = terminal.status()
        if (st.get("container") or {}).get("running"):
            return ""
        res = terminal.install()
        if not res.get("ok"):
            return str(res.get("error") or res.get("detail") or "install failed")
        return ""
    except Exception as e:
        return str(e)


def _terminal_text(out: dict) -> str:
    r = out.get("result") if isinstance(out, dict) else out
    if isinstance(r, str):
        return r[:12000]
    if not isinstance(r, dict):
        return str(r)[:12000]
    lines = []
    for item in (r.get("output") or []):
        if isinstance(item, str):
            lines.append(item)
        elif isinstance(item, dict):
            lines.append(str(item.get("data") or item.get("text") or ""))
    body = "".join(lines)
    code = r.get("exit_code")
    status = r.get("status")
    head = f"[exit {code}]" if code is not None else f"[{status}]"
    tail = "\n[output truncated]" if r.get("truncated") else ""
    return (head + "\n" + body + tail)[:12000]


def _assistant_tool_specs(ctx, c):
    tools, dispatch = [], {}
    if c.terminal_enabled and ctx.get("terminal_installed"):
        tools.append(_TERMINAL_TOOL)
        dispatch["run_terminal"] = {"kind": "terminal"}
    if c.collection and c.embedding_model:
        tools.append(_MEMORY_TOOL)
        dispatch["search_memory"] = {
            "kind": "memory",
            "collection": c.collection,
            "model": c.embedding_model,
        }
    sel = set(c.mcp_servers) if c.mcp_servers is not None else None
    for row in (ctx.get("mcp") or []):
        ns = str(row.get("namespace") or "")
        if not ns or (sel is not None and ns not in sel):
            continue
        conn = mcp_manager.get_by_namespace(ns)
        if conn is None or getattr(conn, "status", "") != "connected":
            continue
        for t in (row.get("tools") or []):
            tname = str(t.get("name") or "")
            if not tname:
                continue
            fname = f"mcp__{ns}__{tname}"
            schema = t.get("inputSchema")
            if not isinstance(schema, dict):
                schema = {"type": "object", "properties": {}}
            tools.append({"type": "function", "function": {
                "name": fname,
                "description": (t.get("description")
                                or f"{ns} tool {tname}")[:500],
                "parameters": schema}})
            dispatch[fname] = {"kind": "mcp", "server_id": conn.id,
                               "tool": tname}
    return tools, dispatch


def _mcp_result_text(result) -> str:
    if result is None:
        return "[no result]"
    content = getattr(result, "content", None)
    if content is None and isinstance(result, dict):
        content = result.get("content")
    if content is None:
        try:
            return json.dumps(result, default=str)[:12000]
        except Exception:
            return str(result)[:12000]
    parts = []
    for item in content:
        if isinstance(item, dict):
            text = item.get("text")
        else:
            text = getattr(item, "text", None)
        if text:
            parts.append(str(text))
        else:
            try:
                parts.append(json.dumps(item, default=str))
            except Exception:
                parts.append(str(item))
    return "\n".join(parts)[:12000]


async def _assistant_tool_chat(msgs, c, request, fwd, hits, tools,
                               dispatch, terminal_enabled):
    user = _login_name(request)
    session = "assistant-" + _owner(request)[:16]
    base = _gateway_url("")
    convo = list(msgs)

    async def _run(q):
        final = ""
        content_streamed = False
        terminal_err = ""
        if terminal_enabled:
            terminal_err = await run_in_threadpool(_ensure_terminal_sync)
        timeout = httpx.Timeout(connect=10.0, read=7200.0, write=60.0,
                                pool=60.0)
        async with httpx.AsyncClient(timeout=timeout) as client:
            for _round in range(6):
                payload = {"model": c.model, "messages": convo,
                           "tools": tools, "tool_choice": "auto",
                           "stream": True}
                # Leave temperature/max_tokens to the model's own
                # llama-server launch flags. Assistant never overrides them.
                content_parts = []
                calls: dict = {}
                async def absorb(src):
                    rc = src.get("reasoning_content")
                    if rc:
                        await q.put(("delta", {"reasoning_content": str(rc)}))
                    cc = src.get("content")
                    if isinstance(cc, list):
                        cc = "".join(
                            str(x.get("text") or "")
                            if isinstance(x, dict) else str(x)
                            for x in cc)
                    if cc:
                        content_parts.append(str(cc))
                        nonlocal content_streamed
                        content_streamed = True
                        await q.put(("delta", {"content": str(cc)}))
                    for tc in (src.get("tool_calls") or []):
                        idx = tc.get("index", 0)
                        slot = calls.setdefault(
                            idx, {"id": "", "name": "", "arguments": ""})
                        if tc.get("id"):
                            slot["id"] = str(tc["id"])
                        fn = tc.get("function") or {}
                        if fn.get("name"):
                            slot["name"] += str(fn["name"])
                        if fn.get("arguments"):
                            slot["arguments"] += str(fn["arguments"])

                async with client.stream(
                        "POST", base + "/v1/chat/completions",
                        json=payload, headers=fwd) as r:
                    if r.status_code != 200:
                        body = (await r.aread()).decode("utf-8", "replace")
                        try:
                            detail = (json.loads(body).get("error") or {}).get(
                                "message") or body[:500]
                        except Exception:
                            detail = body[:500] or str(r.status_code)
                        final = f"Model call failed: {detail}"
                        break
                    ctype = (r.headers.get("content-type") or "").lower()
                    if "text/event-stream" not in ctype:
                        # Correct fallback only for a server that ignored
                        # stream:true and returned one JSON completion.
                        body = await r.aread()
                        try:
                            ev = json.loads(body)
                            choice = (ev.get("choices") or [{}])[0]
                            await absorb(choice.get("message") or {})
                        except Exception as e:  # noqa: BLE001
                            final = f"Bad non-stream response: {e}"
                            break
                    else:
                        # OpenAI/llama.cpp SSE contract: final text is
                        # accumulated from choices[0].delta; the terminal
                        # finish chunk has an empty delta, then [DONE].
                        async for line in r.aiter_lines():
                            t = (line or "").strip()
                            if not t.startswith("data:"):
                                continue
                            data = t[5:].strip()
                            if data == "[DONE]":
                                break
                            try:
                                ev = json.loads(data)
                            except Exception:
                                continue
                            choices = ev.get("choices") or []
                            if choices:
                                await absorb(choices[0].get("delta") or {})
                if not calls:
                    final = "".join(content_parts)
                    break
                ordered = []
                for idx in sorted(calls):
                    slot = calls[idx]
                    ordered.append({
                        "id": slot.get("id") or f"call_{idx}",
                        "type": "function",
                        "function": {"name": slot.get("name") or "",
                                     "arguments": slot.get("arguments") or "{}"},
                    })
                convo.append({"role": "assistant",
                              "content": "".join(content_parts),
                              "tool_calls": ordered})
                for tc in ordered:
                    fn = tc.get("function") or {}
                    name = str(fn.get("name") or "")
                    raw = fn.get("arguments") or "{}"
                    try:
                        args = json.loads(raw) if isinstance(raw, str) else raw
                    except Exception:
                        args = {}
                    if not isinstance(args, dict):
                        args = {}
                    await q.put(("event", {"tool_call": {
                        "name": name, "arguments": args}}))
                    _alog("tool_call name=%s arg_keys=%s", name,
                          ",".join(sorted(args.keys()))[:200])
                    spec = dispatch.get(name) or {}
                    if spec.get("kind") == "terminal":
                        if terminal_err:
                            text = f"[error] terminal unavailable: {terminal_err}"
                        else:
                            cmd = str(args.get("command") or "").strip()
                            if not cmd:
                                text = "[error] missing command"
                            else:
                                out = await run_in_threadpool(
                                    terminal.exec_command, user, cmd,
                                    str(args.get("cwd") or ""), session, 60)
                                text = _terminal_text(out)
                    elif spec.get("kind") == "memory":
                        query = str(args.get("query") or "").strip()
                        try:
                            n = int(args.get("limit") or 4)
                        except Exception:
                            n = 4
                        n = max(1, min(n, 12))
                        if not query:
                            text = "[error] missing memory query"
                        else:
                            try:
                                mh = await _recall(spec["collection"],
                                                   spec["model"], query, n)
                                text = _format_memory_hits(mh)
                                _alog("memory_tool collection=%s hits=%d",
                                      spec["collection"], len(mh))
                            except Exception as e:  # noqa: BLE001
                                text = f"[error] memory search failed: {e}"
                    elif spec.get("kind") == "mcp":
                        try:
                            out = await mcp_manager.call_tool(
                                spec["server_id"], spec["tool"], args)
                            text = _mcp_result_text(out)
                        except Exception as e:  # noqa: BLE001
                            text = f"[error] {e}"
                    else:
                        text = f"[error] unknown tool: {name}"
                    _alog("tool_result name=%s chars=%d",
                          name, len(text or ""))
                    await q.put(("event", {"tool_result": {
                        "name": name, "output": text[:6000]}}))
                    convo.append({"role": "tool",
                                  "tool_call_id": tc.get("id") or "call",
                                  "content": text})
            else:
                final = "Stopped after 6 tool rounds."
        await q.put(("done", (final, content_streamed)))

    async def _stream():
        yield ": connected\n\n"
        q: asyncio.Queue = asyncio.Queue()
        task = asyncio.create_task(_run(q))
        final = ""
        content_streamed = False
        while True:
            try:
                kind, payload = await asyncio.wait_for(q.get(), timeout=10.0)
            except asyncio.TimeoutError:
                if task.done() and q.empty():
                    break
                yield ": keepalive\n\n"
                continue
            if kind == "delta":
                yield "data: " + json.dumps(
                    {"choices": [{"delta": payload}]}) + "\n\n"
                continue
            if kind == "event":
                yield "data: " + json.dumps(payload) + "\n\n"
                continue
            if kind == "done":
                if isinstance(payload, tuple):
                    final, content_streamed = payload[0], bool(payload[1])
                else:
                    final = payload or ""
                break
        if task.done():
            try:
                task.result()
            except Exception as e:  # noqa: BLE001
                final = f"Tool loop failed: {e}"
                content_streamed = False
        if hits:
            yield "data: " + json.dumps({"memory": hits}) + "\n\n"
        if final and not content_streamed:
            yield "data: " + json.dumps(
                {"choices": [{"delta": {"content": final}}]}) + "\n\n"
        yield "data: [DONE]\n\n"
        _alog("chat_done model=%s mode=tools chars=%d", c.model, len(final or ""))

    return StreamingResponse(_stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


async def _assistant_chat_impl(c: ChatIn, request: Request):
    _check_model(c.model)
    st = swap_manager.status()
    if not st.get("running"):
        raise HTTPException(503, "swap not running — Launch All first")

    _alog("chat_start user=%s model=%s capability=%s msgs=%d images=%d "
          "skills=%d mcp=%d terminal=%s collection=%s",
          _login_name(request), c.model, c.capability, len(c.messages),
          len(c.images or []), len(c.skills or []), len(c.mcp_servers or []),
          bool(c.terminal_enabled), c.collection)
    _t_prepare = time.monotonic()
    ctx = await run_in_threadpool(_context, request)
    system = _dynamic_system_prompt(ctx, c, request)
    extra = ""

    last_user = next((m.content for m in reversed(c.messages)
                      if m.role == "user"), "")
    # Memory is agentic: no automatic embedding/recall. The model calls the
    # search_memory tool only when it decides stored context is needed.
    hits = []
    context_ids = _doc_context_ids(c.messages)
    missing_docs = [d for d in c.pinned_docs if str(d) not in context_ids]
    if c.pinned_docs and c.collection and missing_docs:
        budget = 40000
        parts = []
        for did in list(dict.fromkeys(missing_docs))[:4]:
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

    if c.pinned_docs and c.collection:
        _alog("pinned_docs collection=%s docs=%d chars=%d",
              c.collection, len(parts), sum(len(x) for x in parts))
    if extra:
        system = (system + "\n\n" if system else "") + extra

    msgs = ([{"role": "system", "content": system}] if system else [])
    for m in c.messages:
        if m.role == "assistant" and not str(m.content or "").strip():
            continue
        msgs.append({"role": m.role, "content": m.content})
    all_images = [str(x) for x in (c.images or []) if str(x).strip()]
    if c.image and c.image not in all_images:
        all_images.insert(0, c.image)
    if all_images:
        parts = ([{"type": "text", "text": msgs[-1].get("content") or ""}]
                 if msgs and msgs[-1].get("role") == "user" else [])
        parts += [{"type": "image_url", "image_url": {"url": url}}
                  for url in all_images]
        if msgs and msgs[-1].get("role") == "user":
            msgs[-1] = {"role": "user", "content": parts}
        else:
            msgs.append({"role": "user", "content": parts})

    # Temperature / max tokens are intentionally NOT sent: each model's own
    # launch config (its flags) defines them. Sending values here would
    # override per-model selections.
    # Temperature/max_tokens come from the model's launch config, never
    # from the Assistant request.
    payload = {"model": c.model, "messages": msgs, "stream": True}
    fwd = {}
    sid = request.cookies.get("farm_session") if request else ""
    if sid:
        fwd["cookie"] = f"farm_session={sid}"
    tok = access.request_key(request) if request else ""
    if tok:
        fwd["authorization"] = f"Bearer {tok}"

    tools, dispatch = _assistant_tool_specs(ctx, c)
    _alog("chat_prepared model=%s tools=%d prepare_ms=%d",
          c.model, len(tools),
          int((time.monotonic() - _t_prepare) * 1000))
    if tools:
        return await _assistant_tool_chat(
            msgs, c, request, fwd, hits, tools, dispatch,
            c.terminal_enabled)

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
            _alog("chat_done model=%s mode=stream", c.model)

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
             "toml", "ini", "cfg",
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


def _csv_to_text(text: str, delimiter: str) -> str:
    """Stdlib CSV/TSV -> Markdown table; capped so huge files stay sane."""
    import csv
    import io as _io
    try:
        rows = []
        for i, row in enumerate(csv.reader(_io.StringIO(text),
                                           delimiter=delimiter)):
            if i >= 5000:
                rows.append(["... truncated ..."])
                break
            cells = []
            for c in row[:100]:
                c = str(c or "").replace("|", "\\|").replace("\n", " ")
                cells.append(c[:500])
            rows.append(cells)
    except Exception:
        return text
    if not rows:
        return text
    def line(cells):
        return "| " + " | ".join(cells) + " |"
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    out = [line(rows[0]), "| " + " | ".join(["---"] * width) + " |"]
    out += [line(r) for r in rows[1:]]
    return "\n".join(out)


def _markitdown_text(data: bytes, ext: str):
    try:
        from markitdown import MarkItDown
        res = MarkItDown().convert_stream(
            io.BytesIO(data), file_extension="." + ext)
        text = str(getattr(res, "text_content", "") or "")
        return text if text.strip() else None
    except Exception:
        return None


def extract_text(filename: str, data: bytes) -> str:
    """Best-effort text extraction for common document types."""
    ext = (filename.rsplit(".", 1)[-1] if "." in filename else "").lower()
    if ext in ("pdf", "docx", "pptx", "xlsx", "xlsm", "csv", "tsv",
               "html", "htm", "xml", "json", "epub", "rtf", "odt",
               "ods", "odp", "eml", "msg", "ipynb", "zip"):
        converted = _markitdown_text(data, ext)
        if converted:
            return converted
    if ext in ("csv", "tsv"):
        text = data.decode("utf-8", "replace")
        return _csv_to_text(text, "\t" if ext == "tsv" else ",")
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


@router.post("/api/assistant/chat")
async def assistant_chat(c: ChatIn, request: Request):
    """Stream headers immediately; prepare memory/tools with keepalives.

    The preamble can be slow (cold embedding model, Qdrant recall, pinned
    document reconstruction). Buffering it before the first byte caused
    browser fetch NetworkError. The inner implementation still returns the
    normal/tool SSE stream; this wrapper just fronts it.
    """
    async def _stream():
        yield ": connected\n\n"
        task = asyncio.create_task(_assistant_chat_impl(c, request))
        resp = None
        try:
            while True:
                try:
                    resp = await asyncio.wait_for(
                        asyncio.shield(task), timeout=10.0)
                    break
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
            async for chunk in resp.body_iterator:
                yield chunk
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            yield "data: " + json.dumps({"error": str(e)}) + "\n\n"
            yield "data: [DONE]\n\n"
        finally:
            if not task.done():
                task.cancel()
    return StreamingResponse(_stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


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
    _alog("ingest_request user=%s collection=%s model=%s files=%d errors=%d",
          _login_name(request), k.collection, k.model, len(sources),
          len(errors))
    _t_ingest = time.monotonic()
    try:
        result = await ingest.ingest(k.collection, k.model, sources,
                                     chunk_size=k.chunk_size,
                                     overlap=k.overlap, distance=k.distance)
    except ValueError as e:
        _alog("ingest_rejected collection=%s error=%s", k.collection,
              str(e)[:400], level=logging.WARNING)
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        _alog("ingest_error collection=%s error=%s", k.collection,
              str(e)[:400], level=logging.ERROR)
        raise HTTPException(502, f"ingest failed: {e}")
    _alog("ingest_response collection=%s chunks=%s upserted=%s ms=%d",
          k.collection, result.get("chunks"), result.get("upserted"),
          int((time.monotonic() - _t_ingest) * 1000))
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
