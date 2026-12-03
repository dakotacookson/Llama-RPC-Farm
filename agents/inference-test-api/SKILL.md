---
name: inference-test-api
description: The native test/inference endpoints — streaming Chat tab SSE proxy, embeddings/vision/audio probes, decision model filtering, and the /api/scan wizard source. Load when editing routes/chat.py, routes/inference.py, their payload contracts, or the Tests tab.
area: api/inference-tests
files:
  - src/routes/chat.py
  - src/routes/inference.py
  - docs/api.md
  - docs/testing.md
  - tests/test_chat_streaming.py
  - tests/test_audio_input_format.py
---

# Inference test API — chat/vision/audio/embeddings

The Tests tab is a real client: every probe goes through the `:8090` gateway
(keys + usage) with the caller's identity forwarded. Model lists are filtered by
the active engine adapter and the caller's grants; nothing is a mock.

## Ownership map

| File | Owns |
|---|---|
| `src/routes/chat.py` | `GET /api/chat/models`, streaming `POST /api/chat`. SSE keepalive/pass-through proxy to the gateway. |
| `src/routes/inference.py` | `/api/{embeddings,audio,vision,decision}/models`, `POST /api/{embeddings,audio,vision}`, `GET /api/scan`, capability tag helper. |
| `docs/api.md` | Endpoint list + "Misc" test-tab rows. |
| `docs/testing.md` | Test-bench matrix and live-test invocation. |
| `src/web_shared.py` | `_access_filter_models`, `_gateway_url/headers`, `_raw_is_private` used by these routes. |
| `src/engine_registry.py` | Adapter filters (`filter_*_models`, `asr_language_system_message`). |

**Single source of truth:** model capability filtering = engine adapter
methods; grant filtering = `_access_filter_models`; upstream URL = the `:8090`
gateway via `_gateway_url`.

## Invariants & traps

- **Chat streams verbatim.** `POST /api/chat` forwards OpenAI chunks unchanged;
  the browser relies on `reasoning_content` passing too
  (`tests/test_chat_streaming.py:87-95`). Do not reformat SSE lines.
- **Keepalive before first token.** The route emits `: connected\n\n` then
  `: keepalive\n\n` every `_SSE_KEEPALIVE_SECONDS` (15s) while the upstream is
  silent (`src/routes/chat.py:179-185`). Removing it drops long cold loads.
- **Upstream errors become SSE frames.** Non-200 and exceptions are surfaced as
  `data: {"error": ...}`, never a dropped stream
  (`src/routes/chat.py:189-191`; `tests/test_chat_streaming.py:98-116`).
- **No read deadline on chat.** `httpx.Timeout(connect=10, read=None, ...)`
  because first-load crams can take an hour (`src/routes/chat.py:145-146`).
- **Chat model list merges gateway + config and double-filters privacy.**
  Daemon ids get the private gate and grant check again (defense in depth),
  and embeddings are excluded (`src/routes/chat.py:41-91`).
- **Audio only accepts WAV/MP3/FLAC.** `_audio_data_uri_format` maps the data-URI
  subtype and 400s everything else with a "convert to WAV" message
  (`src/routes/inference.py:127-143`; `tests/test_audio_input_format.py:15-37`).
- **ASR language prefix is engine vocabulary.** The system message comes from
  `engine_registry.get_engine().asr_language_system_message()`; Qwen3-ASR's
  `language X<asr_text>` prefix is stripped from the transcript and surfaced as
  `message.language` (`src/routes/inference.py:166-201`).
- **All probes go through the gateway, not llama-swap directly**
  (`src/routes/inference.py:71,156,229`) so keys/usage apply.
- **`/api/scan` is wizard-owned.** It filters drafts/MTP files, applies the
  engine's downloads formats, aliases back to `store://`, and hides
  already-configured rows from restricted viewers
  (`src/routes/inference.py:307-460`). Do not compare against a view-filtered
  `/api/models` list — it mislabels other configs as unconfigured.

## Recipes

### Add a test-tab model type

1. Add an adapter filter in `src/engine_registry.py` (e.g.
   `filter_<kind>_models`) and expose it in the Protocol.
2. Add `GET /api/<kind>/models` + `POST /api/<kind>` in
   `src/routes/inference.py`, using `_access_filter_models` and `_gateway_url`.
3. Wire the tab in `ui/static/app.js` and `ui/templates/index.html`.
4. Update `docs/api.md` (Misc) and `docs/testing.md` matrix.

### Change the chat payload

1. Extend `ChatIn` in `src/routes/chat.py` and the forwarded `payload`.
2. Keep SSE pass-through and keepalives intact.
3. Update `tests/test_chat_streaming.py` expectations.

### Add an accepted audio container

1. Add the subtype to `_AUDIO_DATA_FORMATS` (`src/routes/inference.py:127`).
2. Only add formats llama.cpp's miniaudio decoder actually reads.
3. Add a param case to `tests/test_audio_input_format.py`.

## Persistence / config / secrets

No state is stored by these routes. Audio/image bytes are inlined as data URIs
and never touch disk. Upstream auth is the caller's cookie/Bearer forwarded to
the gateway; no key is baked anywhere.

## Verify

```bash
.venv/bin/python -m py_compile src/routes/chat.py src/routes/inference.py
.venv/bin/python -m pytest tests/test_chat_streaming.py tests/test_audio_input_format.py
.venv/bin/python -m pytest tests/test_backend_selection.py tests/test_model_discovery.py
node --check ui/static/app.js   # if Tests-tab JS changed
```

Live (opt-in): see `docs/testing.md` (`FARM_LIVE_TESTS=1`, real gateway/model).

## Sync obligations

User-facing test-tab or endpoint changes require `docs/api.md`,
`docs/testing.md`, and the sibling `../llama-rpc-farm-site` docs page per
`AGENTS.md`.
