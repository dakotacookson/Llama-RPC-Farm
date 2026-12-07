"""Embeddings, ASR/audio, decision, and vision smoke tests."""
import os
import re
import threading
import time

import pydantic
from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool

import access
import config_loader as cfg
import engine_registry
import local_node
import model_parser
import model_sync
import path_resolver
import swap_manager
from web_shared import (_access_filter_models, _gateway_headers,
                        _gateway_url)

router = APIRouter()

# /api/scan walks the model store (recursive). The UI auto-refreshes, so
# cache the directory walk briefly: a slow/large store must not be re-walked
# on every poll. Dirty refreshes pass refresh=1 to bypass this.
_SCAN_CACHE = {}
_SCAN_CACHE_TTL = 60.0
_SCAN_CACHE_LOCK = threading.Lock()


def _scan_cache_get(key, refresh):
    if refresh:
        return None
    now = time.time()
    with _SCAN_CACHE_LOCK:
        hit = _SCAN_CACHE.get(key)
    if hit and now - hit[0] < _SCAN_CACHE_TTL:
        return hit[1], hit[2]
    return None


def _scan_cache_put(key, models, projectors):
    with _SCAN_CACHE_LOCK:
        _SCAN_CACHE[key] = (time.time(), models, projectors)


# ---------------- embeddings test ----------------
@router.get("/api/embeddings/models")
async def list_embedding_models():
    # capability detection is the engine adapter's vocabulary (G-6):
    # llama.cpp keeps the "embed"-substring heuristic.
    engine = engine_registry.get_engine()
    return _access_filter_models(
        engine.filter_embedding_models(cfg.list_models()))


class EmbedIn(pydantic.BaseModel):
    model: str
    input: str | list[str]
    # optional second input for similarity UI, handled client-side


def _open_retry(req, timeout=7200):
    """Open a gateway request, retrying transient 429/5xx and connection
    errors with the shared model_retry backoff (same policy as the Harness).
    On a final HTTP error the body is preserved for the caller's handler."""
    import io
    import urllib.error
    import urllib.request
    import model_retry
    for attempt in range(model_retry.MAX_ATTEMPTS):
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            try:
                body = e.read().decode("utf-8", "replace")
            except Exception:
                body = ""
            if (e.code in (429, 500, 502, 503, 504)
                    and attempt < model_retry.MAX_ATTEMPTS - 1):
                time.sleep(model_retry.backoff_delay(
                    attempt, model_retry.parse_retry_after(body)))
                continue
            raise urllib.error.HTTPError(
                e.url, e.code, e.msg, e.hdrs,
                io.BytesIO(body.encode("utf-8")))
        except urllib.error.URLError as e:
            if (attempt < model_retry.MAX_ATTEMPTS - 1
                    and model_retry.is_retryable(str(e))):
                time.sleep(model_retry.backoff_delay(attempt))
                continue
            raise
        except OSError as e:
            if (attempt < model_retry.MAX_ATTEMPTS - 1
                    and model_retry.is_retryable(str(e))):
                time.sleep(model_retry.backoff_delay(attempt))
                continue
            raise


@router.post("/api/embeddings")
async def create_embeddings(e: EmbedIn, request: Request):
    st = swap_manager.status()
    if not st.get("running"):
        raise HTTPException(status_code=503, detail="swap not running — Launch All first")
    host = cfg.machines.require(st["host"])
    is_local = local_node.is_local(host)
    url = _gateway_url("/v1/embeddings")  # GATEWAY: key-auth + usage tracking for ALL farm-proxied generate paths
    def do():
        import urllib.request, json as _json, urllib.error
        payload = _json.dumps({"model": e.model, "input": e.input}).encode()
        req = urllib.request.Request(url, data=payload,
                                     headers=_gateway_headers(request),
                                     method="POST")
        try:
            with _open_retry(req) as r:
                body = r.read().decode()
                return _json.loads(body)
        except urllib.error.HTTPError as he:
            b = he.read().decode()[:2000]
            try:
                j = _json.loads(b)
                raise HTTPException(status_code=he.code, detail=j.get("error", {}).get("message", b))
            except HTTPException:
                raise
            except Exception:
                raise HTTPException(status_code=he.code, detail=b)
        except Exception as ex:
            raise HTTPException(status_code=500, detail=str(ex))
    return await run_in_threadpool(do)




# ---------------- audio (ASR) test ----------------
@router.get("/api/audio/models")
async def list_audio_models():
    # capability detection is the engine adapter's vocabulary (G-8)
    engine = engine_registry.get_engine()
    return _access_filter_models(
        engine.filter_audio_models(cfg.list_models()))


@router.get("/api/decision/models")
async def list_decision_models():
    """TypeSafe decision models (llama.cpp /v1/systemone). Detected from
    the GGUF's <arch>.decision.type — the same gate llama.cpp uses —
    via the engine adapter, so a future engine just filters its own
    vocabulary."""
    engine = engine_registry.get_engine()
    return _access_filter_models(
        engine.filter_decision_models(cfg.list_models()))


class DecisionIn(pydantic.BaseModel):
    model: str
    state: str = ""
    questions: dict = {}


@router.post("/api/decision")
async def decision_test(v: DecisionIn, request: Request):
    """Call the TypeSafe /v1/systemone model through the :8090 gateway
    (key scoping + usage). The Decision test tab uses this same-origin route
    instead of a direct browser fetch to :8090, which an HTTPS page blocks as
    mixed content."""
    st = swap_manager.status()
    if not st.get("running"):
        raise HTTPException(status_code=503,
                            detail="swap not running — Launch All first")
    url = _gateway_url("/v1/systemone")
    def do():
        import urllib.request, json as _json, urllib.error
        payload = _json.dumps({"model": v.model, "state": v.state,
                               "questions": v.questions}).encode()
        req = urllib.request.Request(url, data=payload,
                                     headers=_gateway_headers(request),
                                     method="POST")
        try:
            with _open_retry(req) as r:
                return _json.loads(r.read().decode())
        except urllib.error.HTTPError as he:
            b = he.read().decode("utf-8", "replace")[:2000]
            try:
                j = _json.loads(b)
                raise HTTPException(status_code=he.code,
                                    detail=j.get("error", {}).get("message", b))
            except HTTPException:
                raise
            except Exception:
                raise HTTPException(status_code=he.code, detail=b)
        except Exception as ex:
            raise HTTPException(status_code=500, detail=str(ex))
    return await run_in_threadpool(do)


class AudioIn(pydantic.BaseModel):
    model: str
    audio: str  # data URI (data:audio/wav;base64,...) from browser MediaRecorder
    language: str = "English"  # force ASR language ("None" = auto-detect)


# llama.cpp's miniaudio-based decoder reads WAV/MP3/FLAC only. Map the data
# URI subtype to the OpenAI `format`; anything else is rejected up front so
# the UI never gets a confusing "Failed to load image or audio file".
_AUDIO_DATA_FORMATS = {
    "wav": "wav", "x-wav": "wav", "wave": "wav",
    "mpeg": "mp3", "mp3": "mp3", "flac": "flac",
}


def _audio_data_uri_format(data_uri):
    m = re.match(r"^data:audio/([^;,\s]+)", str(data_uri or ""), re.I)
    sub = (m.group(1) if m else "").lower()
    fmt = _AUDIO_DATA_FORMATS.get(sub)
    if not fmt:
        raise HTTPException(
            status_code=400,
            detail=(f"unsupported audio container '{sub or 'unknown'}': "
                    "llama.cpp's ASR decoder accepts WAV, MP3, or FLAC — "
                    "convert the recording to WAV before sending"))
    return fmt


@router.post("/api/audio")
async def audio_test(v: AudioIn, request: Request):
    """Transcribe browser-captured audio via OpenAI-style input_audio
    (base64 data URI) in a chat completion. Audio never touches disk."""
    st = swap_manager.status()
    if not st.get("running"):
        raise HTTPException(status_code=503, detail="swap not running — Launch All first")
    host = cfg.machines.require(st["host"])
    is_local = local_node.is_local(host)
    audio_format = _audio_data_uri_format(v.audio)
    url = _gateway_url("/v1/chat/completions")  # GATEWAY: key-auth + usage tracking for ALL farm-proxied generate paths
    def do():
        import urllib.request, json as _json, urllib.error
        msgs = []
        # Language forcing is engine vocabulary (G-8): the llama.cpp adapter
        # emits the Qwen3-ASR "language X<asr_text>" system message (matches
        # qwen-asr's force_language; as a system message it lands right
        # before the generation prompt — verified equivalent in
        # llama-server). Other engines return None — sending the prefix
        # there would be a no-op or leak into the transcript.
        sys_msg = engine_registry.get_engine().asr_language_system_message(
            v.language, v.model)
        user_parts = []
        is_lfm = "lfm" in str(v.model or "").lower()
        if sys_msg and not is_lfm:
            msgs.append({"role": "system", "content": sys_msg})
        # LFM3-Omni takes the ASR instruction ("Perform ASR in English.")
        # in the USER turn alongside the audio, per Liquid's multimodal card;
        # as a system message its chat template can ignore it and auto-detect.
        if sys_msg and is_lfm:
            user_parts.append({"type": "text", "text": sys_msg})
        user_parts.append({"type": "input_audio",
                           "input_audio": {"data": v.audio,
                                           "format": audio_format}})
        msgs.append({"role": "user", "content": user_parts})
        payload = _json.dumps({"model": v.model, "messages": msgs}).encode()
        req = urllib.request.Request(url, data=payload,
                                     headers=_gateway_headers(request),
                                     method="POST")
        try:
            with _open_retry(req) as r:
                resp = _json.loads(r.read().decode())
        except urllib.error.HTTPError as he:
            b = he.read().decode()[:2000]
            try:
                j = _json.loads(b)
                raise HTTPException(status_code=he.code, detail=j.get("error", {}).get("message", b))
            except HTTPException:
                raise
            except Exception:
                raise HTTPException(status_code=he.code, detail=b)
        except Exception as ex:
            raise HTTPException(status_code=500, detail=str(ex))
        # Qwen3-ASR emits "language <X><asr_text>" before the transcript —
        # strip it, keep the detected language as a side field.
        try:
            msg = resp["choices"][0]["message"]
            raw = msg.get("content") or ""
            m = re.match(r"^\s*language\s+([A-Za-z]+)\s*<asr_text>\s*", raw)
            if m:
                msg["content"] = raw[m.end():]
                msg["language"] = m.group(1)
        except Exception:
            pass
        return resp
    return await run_in_threadpool(do)


# ---------------- text-to-speech (TTS) test ----------------
@router.get("/api/tts/models")
async def list_tts_models():
    # Speech GENERATION, not recognition: the engine adapter filters on
    # GGUF metadata (projector clip.has_gen_audio_encoder or the base
    # model's `tts` chat template) — the same gate llama.cpp applies to
    # /v1/audio/speech.
    engine = engine_registry.get_engine()
    return _access_filter_models(
        engine.filter_tts_models(cfg.list_models()))


class TtsIn(pydantic.BaseModel):
    model: str
    input: str                       # text to speak
    lang: str = "en"                 # ISO code or language name (--tts-lang)
    voice: str = ""                  # "" = server default; LFM3: female|male


@router.post("/api/tts")
async def tts_test(v: TtsIn, request: Request):
    """Synthesize speech via llama.cpp's OpenAI-compatible
    /v1/audio/speech and hand the WAV back as a data URI.

    llama.cpp answers with raw WAV bytes (not JSON), so the gateway must
    pass the body through untouched — it does, because the binary branch
    short-circuits before the SSE usage counter."""
    st = swap_manager.status()
    if not st.get("running"):
        raise HTTPException(status_code=503, detail="swap not running — Launch All first")
    url = _gateway_url("/v1/audio/speech")
    def do():
        import urllib.request, json as _json, urllib.error, base64
        body = {"model": v.model, "input": v.input,
                "response_format": "wav"}
        # Omit empty values rather than sending "": llama.cpp falls back
        # to its own --tts-lang/--tts-voice defaults, which is what an
        # unset UI field should mean.
        if v.lang:
            body["lang"] = v.lang
        if v.voice:
            body["voice"] = v.voice
        payload = _json.dumps(body).encode()
        req = urllib.request.Request(url, data=payload,
                                     headers=_gateway_headers(request),
                                     method="POST")
        try:
            with _open_retry(req) as r:
                data = r.read()
                ctype = (r.headers.get("content-type") or "audio/wav")
        except urllib.error.HTTPError as he:
            b = he.read().decode("utf-8", "replace")[:2000]
            try:
                j = _json.loads(b)
                raise HTTPException(status_code=he.code,
                                    detail=j.get("error", {}).get("message", b))
            except HTTPException:
                raise
            except Exception:
                raise HTTPException(status_code=he.code, detail=b)
        except Exception as ex:
            raise HTTPException(status_code=500, detail=str(ex))
        mime = ctype.split(";")[0].strip() or "audio/wav"
        return {"audio": "data:" + mime + ";base64,"
                         + base64.b64encode(data).decode(),
                "bytes": len(data), "mime": mime}
    return await run_in_threadpool(do)


# ---------------- vision test ----------------
@router.get("/api/vision/models")
async def list_vision_models():
    # capability detection is the engine adapter's vocabulary (G-9):
    # llama.cpp filters by the mmproj projector flag.
    engine = engine_registry.get_engine()
    return _access_filter_models(
        engine.filter_vision_models(cfg.list_models()))


class VisionIn(pydantic.BaseModel):
    model: str
    prompt: str
    image: str  # data URI (data:image/png;base64,...) built client-side


@router.post("/api/vision")
async def vision_test(v: VisionIn, request: Request):
    st = swap_manager.status()
    if not st.get("running"):
        raise HTTPException(status_code=503, detail="swap not running — Launch All first")
    host = cfg.machines.require(st["host"])
    is_local = local_node.is_local(host)
    url = _gateway_url("/v1/chat/completions")  # GATEWAY: key-auth + usage tracking for ALL farm-proxied generate paths
    def do():
        import urllib.request, json as _json, urllib.error
        payload = _json.dumps({
            "model": v.model,
            "messages": [{"role": "user", "content": [
                {"type": "text", "text": v.prompt},
                {"type": "image_url", "image_url": {"url": v.image}},
            ]}],
        }).encode()
        req = urllib.request.Request(url, data=payload,
                                     headers=_gateway_headers(request),
                                     method="POST")
        try:
            with _open_retry(req) as r:
                resp = _json.loads(r.read().decode())
        except urllib.error.HTTPError as he:
            b = he.read().decode()[:2000]
            try:
                j = _json.loads(b)
                raise HTTPException(status_code=he.code, detail=j.get("error", {}).get("message", b))
            except HTTPException:
                raise
            except Exception:
                raise HTTPException(status_code=he.code, detail=b)
        except Exception as ex:
            raise HTTPException(status_code=500, detail=str(ex))
        # Qwen3-ASR emits "language <X><asr_text>" before the transcript —
        # strip it, keep the detected language as a side field.
        try:
            msg = resp["choices"][0]["message"]
            raw = msg.get("content") or ""
            m = re.match(r"^\s*language\s+([A-Za-z]+)\s*<asr_text>\s*", raw)
            if m:
                msg["content"] = raw[m.end():]
                msg["language"] = m.group(1)
        except Exception:
            pass
        return resp
    return await run_in_threadpool(do)


def _tags_by_base_path(models, engine):
    """Same model-type filters as /api/models, keyed by base_path. Used by
    /api/scan so configured source rows inherit mmproj/vision and other
    capabilities the file scan alone cannot know."""
    def _ids(fn):
        try:
            return {m.get("model_id") for m in (fn(models) or [])}
        except Exception:
            return set()
    emb_ids = _ids(engine.filter_embedding_models)
    aud_ids = _ids(engine.filter_audio_models)
    vis_ids = _ids(engine.filter_vision_models)
    dec_ids = _ids(engine.filter_decision_models)
    tts_ids = _ids(engine.filter_tts_models)
    out = {}
    for m in models:
        mid = m.get("model_id") or ""
        base = mid.split("--")[0]
        arch = (m.get("architecture") or "").lower()
        flags = m.get("flags") or {}
        tags = []
        if m.get("decision_type") or base in dec_ids:
            tags.append("decision")
        else:
            # TTS is GENERATION; ASR is input. An omni model both chats
            # and speaks, so it gets `tts` rather than only `speech`.
            if base in tts_ids:
                tags.append("tts")
            is_speech = base in aud_ids
            if is_speech and "tts" not in tags:
                tags.append("speech")
            if not is_speech and (base in vis_ids or "mmproj" in flags):
                tags.append("vision")
            if base in emb_ids or "bert" in arch or "embed" in arch:
                tags.append("embedding")
            # `tts` is additive, not exclusive: an omni model both chats
            # and synthesizes, so keep the chat label alongside it.
            if not tags or tags == ["vision"] or "tts" in tags:
                tags.append("chat")
        out[m.get("base_path")] = tags
    return out


@router.get("/api/scan")
async def scan_models(path: str, recursive: bool = False,
                      refresh: bool = False):
    if not path:
        raise HTTPException(status_code=400, detail="path query param required")
    # Resolve the scan root for the app host. shared mode: the NAS/CIFS
    # mount. sync mode: this machine's model_dir/default space.
    requested_alias = (path if str(path).startswith(path_resolver.PREFIX)
                       else "")
    if requested_alias:
        local = model_sync.resolve_store_root(path)
    else:
        local = path_resolver.resolve(path)
    key = (local, bool(recursive))
    cached = _scan_cache_get(key, refresh)
    if cached is None:
        models, projectors = await run_in_threadpool(
            model_parser.scan_directory, local, recursive
        )
        _scan_cache_put(key, models, projectors)
    else:
        models, projectors = cached
    # Configured-ness comes from the FULL config set — BEFORE the view
    # filter. A restricted viewer's /api/models only lists their view's
    # models, so comparing against it would show every other config's
    # GGUF as "unconfigured" (and offer to double-configure it). The
    # wizard rule instead: a config existing ANYWHERE on this farm means
    # configured — hidden from the model source for restricted viewers
    # (they never needed it; it's not theirs to touch). The exception is
    # a freshly downloaded GGUF with NO config at all: those stay
    # visible + configurable so the restricted user can wire them up.
    all_base_paths = set()
    import yaml as _yaml
    for fname in os.listdir(cfg.MODELS_DIR):
        if not fname.endswith(".yaml"):
            continue
        if "__tune_tmp" in fname or "__ab_single" in fname:
            continue
        try:
            with open(os.path.join(cfg.MODELS_DIR, fname), "r",
                      encoding="utf-8") as f:
                d = _yaml.safe_load(f) or {}
        except (OSError, _yaml.YAMLError):
            continue
        if d.get("base_path"):
            all_base_paths.add(d["base_path"])
        for v in (d.get("variants") or []):
            if isinstance(v, dict) and v.get("base_path"):
                all_base_paths.add(v["base_path"])
    # Collect draft paths from model configs (as store:// strings); reuse
    # this same list for capability tags below instead of re-reading YAML.
    configured_models = cfg.list_models()
    draft_paths = set()
    for m in configured_models:
        flags = m.get("flags") or {}
        model_draft = flags.get("model-draft")
        if model_draft and model_draft.lower().endswith('.gguf'):
            draft_paths.add(model_draft)
        for variant in m.get("variants", []):
            if not isinstance(variant, dict):
                continue
            v_flags = variant.get("flags") or {}
            v_model_draft = v_flags.get("model-draft")
            if v_model_draft and v_model_draft.lower().endswith('.gguf'):
                draft_paths.add(v_model_draft)
    # Filter out models that are either referenced as a draft or have MTP in their filename
    filtered_models = []
    for model in models:
        base_path = model["base_path"]
        if base_path and base_path.lower().endswith('.gguf'):
            # Extract the filename (the last component of the path)
            # For store://llm-models/file.gguf, we want 'file.gguf'
            filename = base_path.split('/')[-1]
            if base_path in draft_paths or 'mtp' in filename.lower():
                # Skip this model because it is either referenced as a draft or has MTP in the filename
                continue
        filtered_models.append(model)
    # Engine-gate (DEC-07): /api/scan is the wizard's model source list —
    # only models in the ACTIVE engine's downloads vocabulary are
    # offered. llama.cpp serves GGUF (hf entries hidden). Projectors are
    # editor chrome, not engine-qualified model sources.
    engine = engine_registry.get_engine()
    allowed = engine.ui_manifest().get("downloads", {}).get("formats", [])
    filtered_models = [
        m for m in filtered_models
        if m.get("format", "gguf") in allowed
    ]
    # report paths back in store-alias form so configs stay portable
    # (configured-ness below compares AFTER aliasing — configs store
    # store:// paths, scan rows are absolute until here). In sync mode the
    # scan root is a local model dir, so map it back to the requested alias
    # before falling back to the shared-store roots.
    def _alias(p):
        if p and requested_alias:
            a = model_sync.alias_under(p, local, requested_alias)
            if a != p:
                return a
        return path_resolver.to_alias(p)
    for m in filtered_models:
        m["base_path"] = _alias(m["base_path"])
        for f in m["files"].values():
            f["path"] = _alias(f["path"])
    # Wizard source rule (per-IP): a config existing ANYWHERE on this
    # farm = configured. For restricted viewers those rows leave the
    # source list entirely (not theirs to re-configure — and their own
    # view-filtered /api/models would have mislabeled them anyway);
    # trusted operators keep the row, stamped configured=True so the UI
    # shows state without re-deriving it against a view-filtered list.
    kept = []
    for model in filtered_models:
        is_cfgd = model.get("base_path") in all_base_paths
        if is_cfgd and not access.gate_open():
            continue
        model["configured"] = is_cfgd
        kept.append(model)
    filtered_models = kept
    for p in projectors:
        p["base_path"] = _alias(p["base_path"])
    # attach architecture for grouping in the wizard source list
    # Configured source rows inherit the SAME capability tags as the model
    # list (mmproj -> vision, embed -> embedding, etc.). File-scan heuristics
    # alone cannot see mmproj because projectors are scanned separately.
    try:
        configured_tags = _tags_by_base_path(
            engine.filter_models(configured_models), engine)
    except Exception:
        configured_tags = {}
    # Same cold-start cost as /api/models: warm headers concurrently.
    cfg._bulk_model_meta([m.get("base_path") for m in filtered_models])
    for m in filtered_models:
        m["architecture"] = cfg._get_model_architecture(m["base_path"])
        # TypeSafe decision models surface in the wizard the same way
        m["decision_type"] = cfg._get_decision_type(m["base_path"])
        if m["base_path"] in configured_tags:
            m["model_tags"] = configured_tags[m["base_path"]]
            continue
        mid = (m.get("model_id") or m.get("base_path") or "").lower()
        arch = (m.get("architecture") or "").lower()
        tags = []
        if m["decision_type"]:
            tags.append("decision")
        else:
            is_speech = "asr" in mid or "whisper" in mid or "audio" in mid
            if is_speech:
                tags.append("speech")
            if "embed" in mid or "bert" in arch:
                tags.append("embedding")
            if not is_speech and ("vision" in mid or "vl" in arch
                                  or "-vl" in mid):
                tags.append("vision")
            if not tags or tags == ["vision"]:
                tags.append("chat")
        m["model_tags"] = tags
    return {"models": filtered_models, "projectors": projectors}
