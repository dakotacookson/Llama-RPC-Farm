---
name: ui-assistant
description: Chat Assistant tab (streaming SSE, tool trace, chats sidebar, dictation, artifact pane, settings) plus the standalone Chat/Vision/Audio/Embeddings/Decision test tabs. Load when editing `_asst*`, `asstSend`, `loadAssistant`, chat CRUD, `_asstTranscribeToInput`, settings persistence, or `/api/assistant/*`, `/api/chat`, `/api/{vision,audio,embeddings,decision}`.
area: frontend
files:
  - ui/static/app.js (test-tab loaders 7029-7478 + 7576-7774; assistant 16634-18056: config/tools 16671-16866, messages 16919-16984, chats 17058-17285, loadAssistant 17289-17314, attachment/transcribe 17334-17458, asstSend 17459-17725, docs/ingest 17726-17934, settings 17935-18056)
  - ui/templates/index.html (#tab-assistant 2183-2284; #tab-chat 814-838, #tab-embeddings 839-865, #tab-vision 866-894, #tab-audio 895-961, #tab-decision 962-990)
  - ui/static/style.css (native chat test 2963-3028, assistant 6759-6914)
  - src/routes/assistant.py
  - src/routes/chat.py
  - src/routes/inference.py
---

# Assistant & model test tabs
## What it is

The Assistant is a per-identity multimodal chat (text/vision/audio/docs/memory +
selected Skills/MCP + optional terminal). The Tests sidebar holds separate
single-purpose test tabs (Chat, Vision, Audio, Embeddings, Decision) that hit the
same gateway. The Assistant is streaming and store-backed; the test tabs are
simple request/response.
## Ownership map

| Surface | app.js functions | index.html | CSS | Backend |
|---|---|---|---|---|
| Assistant boot/config | `loadAssistant` 17289-17314, `_asstRenderConfig` 16671-16697, `_asstUpdateFeatureGates` 16710-16739, `_asstRenderTools` 16748-16823 | `#tab-assistant` 2183-2284 | assistant 6759-6914 | `assistant.py` `/api/assistant/config`, `/api/assistant/warm` |
| Streaming chat | `asstSend` 17459-17725, `_asstAddMessage` 16919-16952, `_asstRenderHistory` 16953-16984, `assistantMd` 16642-16651 | `#asst-log`, `#asst-input` 2254, `#asst-send` 2257 | 6759-6914 | `assistant.py` `POST /api/assistant/chat` (SSE) |
| Chats sidebar | `_asstLoadChats` 17187-17205, `_asstSelectChat` 17171-17186, `_asstNewChat` 17206-17220, `_asstClearChat` 17221-17236, `_asstDeleteChat` 17237-17261, `_asstRenderChatList` 17130-17162 | `#asst-chat-list` 2212 | 6759-6914 | `assistant.py` `/api/assistant/chats*` |
| Dictation / attachments | mic handler 17848-17920, `_asstTranscribe` 17426-17430, `_asstInsertTranscript` 17431-17442, `_asstTranscribeToInput` 17443-17458, `_asstRenderAttachments` 17334-17389, `_fileImageDataUrl` 17401-17425 | `#asst-plus-btn` 2252, `#asst-audio-btn` 2255 | 6759-6914 | `inference.py` `POST /api/audio` |
| Docs / memory | `_asstEnsureDocContext` 17726-17752, `_asstIngestDocs` 17753-17934, `_asstEnsureCollection` 17315-17333 | `#asst-collection` 2311 | — | `assistant.py` `/api/assistant/docs/context`, `/api/assistant/ingest`, `/api/assistant/memory/*` |
| Artifacts | `_asstLoadArtifacts` 17058-17090, `_asstDownloadArtifact` 17091-17108, `_asstDeleteArtifact` 17109-17121 | `#asst-side-artifacts` 2234 | 6904-6914 | `addons_terminal.py` `/api/addons/terminal/artifacts*` |
| Settings | `_asstOpenSettings` 17935-17942, `_asstCollectSettings` 17973-17988, `_asstApplySettings` 17989-18012, `_asstDoSaveSettings` 18013-18026, `_asstLoadSettings` 18038-18055 | `#asst-settings-modal` 2276 | 6826-6836 | `assistant.py` `/api/assistant/settings` |
| Chat test | `loadChat` 7579-7582, `loadChatModels` 7583-7609, `sendChat` 7641-7774 | `#tab-chat` 814-838 | native chat 2963-3028 | `chat.py` `/api/chat/models`, `/api/chat` |
| Embeddings | `loadEmbeddingModels` 7029-7088 | `#tab-embeddings` 839-865 | — | `inference.py` `/api/embeddings*` |
| Vision | `loadVisionModels` 7185-7245 | `#tab-vision` 866-894 | — | `inference.py` `/api/vision*` |
| Audio test | `loadAudioModels` 7283-7301, recording 7302-7478 | `#tab-audio` 895-961 | — | `inference.py` `/api/audio*` |
| Decision | `loadDecisionModels` 7090-7109, `parseDecChoiceOpts` 7110-7184 | `#tab-decision` 962-990 | — | `inference.py` `/api/decision/models`; `assistant.py` `/api/assistant/decide` |

## Invariants & traps

- **Assistant chat is SSE, forwarded live.** `asstSend` parses `data:` lines in
  `consumeLine` (`app.js:17638-17676`): content deltas append to `full` and
  render immediately; `reasoning`/`reasoning_content` append to `reasoning`;
  `tool_call`/`tool_result` drive the trace. After `reader.read()` ends it
  **flushes the trailing buffer** (`app.js:17678-17681`) so a last
  no-newline delta is not dropped. Never buffer the whole answer.
- **Tool trace is paired by name.** `tool_call` pushes `{name,args,output:null}`;
  `tool_result` fills the most recent matching row still at `output == null`
  (`app.js:17646-17658`). It is turn-local — never rebuild it from history.
- **Reasoning is display + persisted.** `_asstAddMessage` renders a `Thinking…`
  `<details>` from `opts.reasoning` (16932-16935); the assistant turn is saved
  as `{role:"assistant", content, reasoning}` (`app.js:17692-17694`) and
  re-rendered read-only (`16981`). Do not drop it.
- **Dictation never auto-sends.** The mic records, converts to 16kHz WAV
  (llama.cpp ASR needs WAV/MP3/FLAC), transcribes, and **inserts** into
  `#asst-input` (`_asstInsertTranscript` 17431-17442; toast "edit and send"
  17450-17456). It must not call `asstSend`. `+` queues images/docs as chips;
  Send ingests docs and sends queued images (`17819-17847`, `17580-17600`).
- **Never flush settings before the first GET.** `_asstDoSaveSettings` returns
  early unless `_asst.settingsReady`, set by `_asstLoadSettings` after
  `/api/assistant/settings` resolves (`18013-18018`, `18038-18055`);
  `pagehide`/`visibilitychange` use `keepalive`. Without it an unopened tab
  overwrites the user's model/tool choices with empty selects.
- **Chat CRUD is per-owner.** `GET/POST /api/assistant/chats`, `GET/POST
  /{id}`, `POST /{id}/clear` (keeps the chat), `DELETE /{id}` (permanent); the
  sidebar only shows the caller's chats. `_asstNewChat` resets local history.
- **Page-scoped streaming.** The stream is tied to `_asst.busy`/`_asst.abort`;
  Stop aborts and keeps partial output (`17697-17710`). Start it only from the
  Assistant tab.
- **Artifacts are sandbox-confined.** They come from the terminal addon's
  `~/artifacts` via `/api/addons/terminal/artifacts`; never accept a host path.
  A test tab is independent request/response — its loader is not the Assistant.
- **Bulk selection bars must reset on the empty render.** `_asstRenderChatList`,
  `_asstRenderAgents`, and `_asstLoadArtifacts` each have an early return when
  the list is empty; every branch must clear the selection/visible-id set and
  call its bulk-render function. Otherwise a mass delete that empties the list
  leaves `Delete (N)` frozen on screen even though the backend succeeded.

## Recipes
### Add an SSE event type

1. Backend: emit it from `src/routes/assistant.py` chat stream (keep `: connected`
   + keepalives before slow work).
2. Handle it in `consumeLine` (`app.js:17638-17676`) and include it in `render`.
3. If it must survive reload, also store it on the assistant turn and render it in
   `_asstRenderHistory`.
### Add a composer attachment type

1. Add the accept type to `#asst-plus-file` (`index.html:2253`).
2. Classify it in the `#asst-plus-file` change handler (17819); images →
   `_asst.images`, everything else → `_asst.docs`.
3. Render its chip in `_asstRenderAttachments` (17334).
4. Wire ingest/vision in `asstSend` (17580-17600) — never auto-send on attach.
### Add an Assistant setting

1. Add the control to `#asst-settings-modal` (2276-2345).
2. Read it in `_asstCollectSettings` (17973) and apply in `_asstApplySettings`
   (17989).
3. Add the backend field in `assistant.py` `/api/assistant/settings` + store.
4. Bind a `change`/`input` listener that calls `_asstScheduleSave` (existing
   blocks at 18044-18055). Keep the `settingsReady` guard.
5. Verify `tests/test_assistant.py`.
### Add a test tab (Chat/Vision/Audio/Embeddings/Decision)

1. Nav button + `#tab-*` section + tab-handler branch (`app.js:453-465`,
   `_SWAP_TABS` 357-365).
2. Add a `*Models` loader and a run handler; hit the matching
   `inference.py`/`chat.py` route.
3. If engine-exclusive, add the tab to `ui_manifest.hidden_tabs`.

## Persistence / config / secrets

- Per-identity history + settings live in `config/assistant/<owner>.json` (0600,
  AES-GCM encrypted with a key derived from the caller's access key + owner).
  Owner = `sha256("assistant:"+access_key)[:16]`. Another key/admin cannot read
  it; key rotation makes the old store unreadable. Legacy plaintext is encrypted
  on first authenticated read.
- `conversations[]` + `active_chat` and settings (models, `skills`,
  `mcp_servers`, `terminal`, `collection`, `system_prompt`, compact %) are in
  that file. Chat CRUD is the only write path.
- Feature flag: `features.assistant` + `FARM_ASSISTANT_ENABLED` hides the nav/tab
  and returns 404 from `/api/assistant/*` (template `{% if assistant_enabled %}`).
- Memory retrieval is tool-driven (`search_memory`); never auto-embed/recall on
  every turn. Pinned docs are injected once as a hidden system message.

## Verify

```bash
node --check ui/static/app.js
.venv/bin/python -m py_compile src/routes/assistant.py src/routes/chat.py \
  src/routes/inference.py
.venv/bin/python -m pytest tests/test_assistant.py tests/test_web_server.py
```

Manual: send a streaming message (watch deltas + reasoning + tool trace), reload
and confirm reasoning displays; create/open/clear/delete chats; record dictation
and confirm text lands in the input without sending; queue an image and a doc;
open Artifacts; change settings, reload, confirm they persisted (and that simply
leaving the tab without opening settings does not overwrite them).

## Sync obligations

Assistant changes are user-facing: update `docs/api.md`, assistant/memory docs,
`src/farmctl.py` (`farmctl assistant`) when scriptable, and the sibling
`../llama-rpc-farm-site`. Restart `./restart.sh --ui` after Python edits.

- **Kanban fits by default.** `.kb-col` uses `flex: 1 1 0; min-width: 0` so the
  six columns share the panel width with no horizontal scroll on a normal
  viewport. Fixed-width columns (`min-width: 78vw`) belong only inside the
  `max-width: 720px` mobile breakpoint; don't reintroduce a desktop minimum.

## Local-mode parity (required)

The Harness web UI and its `/api/assistant/*` behavior also ship, offline-first,
as the **local Harness** in the companion app:
`../llama-farm-chat-companion/local/` (a copy of this repo). Any change to the
Harness UI or its assistant endpoints MUST be mirrored there in the same
change, or local mode silently drifts:

- `ui/static/app.js`, `ui/static/style.css`
- `src/routes/assistant.py`, `src/assistant_agents.py`, `src/assistant_board.py`,
  `src/farm_addons/aggregator.py`, `src/harness_local.py`, `src/app.py`

Never add online/farm-only features to local mode; mirror only the shared
Harness behavior.
