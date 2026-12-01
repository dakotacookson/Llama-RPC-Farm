# Chat assistant: one per-user chat for every model type

The **Chat assistant** tab (under **User**) is a single chat that combines the farm's model
capabilities with the user's Farm Addons context. Everything is scoped to the
caller's access key / login session: model visibility, Skills and MCP grants,
Qdrant collections, the terminal sandbox identity, and the stored conversation.

- UI: `ui/templates/index.html` (`#tab-assistant`), `ui/static/app.js`
- API: `src/routes/assistant.py`
- Markdown: vendored `marked` + `DOMPurify` (sanitized)
- Feature flag: `features.assistant` in `settings.yaml` (or
  `FARM_ASSISTANT_ENABLED`). Off hides the tab and returns 404 from the
  Assistant APIs.

## Capabilities

| Piece | How it works |
|-------|--------------|
| **Chat** | Streams `/v1/chat/completions` through the farm gateway (`:8090`), so per-key grants + usage accounting apply. |
| **Vision** | Attach an image with the composer `+` button; the turn goes to the selected **vision** model as an `image_url` content part. |
| **Audio (dictation)** | The **mic** button records, re-encodes to 16 kHz mono WAV in-browser, transcribes with the selected **audio** model, and inserts the text into the message box. It does **not** auto-send; edit, then press Enter. |
| **Artifacts** | Files written by the terminal tool under `artifacts/` are listed in the side panel's **Artifacts** tab, with download and delete. |
| **Memory (embeddings)** | Upload documents with `+` (txt, md, csv, json, html/xml, pdf, docx, xlsx, code, …); they are extracted, embedded, upserted into the selected Qdrant collection, and pinned to the current chat's context. Each message recalls matching chunks. |
| **Tools** | Selected **Skills**, selected **MCP server tools**, and the optional **Terminal sandbox** are exposed as native model tools/context. Only checked entries are offered. |
| **Terminal** | When enabled, the model gets a `run_terminal` tool that runs commands in the user's Docker sandbox. The addon auto-installs on first use. |

## Tool loop and transparency

- Skills are selected in the right-hand **Tools** sidebar. Toggle groups are
  accordions with All/None; selections persist per user.
- MCP servers are also selected there. Their tools are exposed natively as
  `mcp__<namespace>__<tool>` and executed through the Farm Addons MCP manager —
  the model decides when to call them.
- The terminal tool runs through the Terminals addon with a stable
  `X-User-Id` (the farm user) and `X-Session-Id` (the conversation).
- Tool calls and outputs stream to the UI as SSE `tool_call` / `tool_result`
  events and render in a collapsible trace above the answer.
- Side tabs are gated by configured addons: **Artifacts** (and the terminal
  tool) only when Open Terminal is installed, **Tools** only when Skills or
  MCP servers are available, and **Memory** settings only when Qdrant is
  available.
- The system prompt is rebuilt per request from the live/selected
  capabilities: only selected Skills/MCP, enabled memory, terminal, and the
  user's custom instructions are described. Toggling any Skill, MCP server,
  or the terminal updates the next message immediately; the Tools panel shows
  the active context summary and, when terminal is on, the artifact path
  (`~/artifacts`).

## Composer

- **Left `+`**: one picker for images (vision) or documents (memory ingest).
  Multiple images and multiple documents can be queued together (mixed is
  fine); they show as chips and nothing is ingested/uploaded until you press
  Send.
- **Center**: message box; Enter sends, Shift+Enter adds a newline.
- **Right**: mic (dictation into the box) and send.
- **Send** processes the queue first: queued documents are extracted, embedded
  and pinned to the conversation; a queued image is sent to the vision model
  and rendered in the chat message (all queued images). Documents-only sends
  use a short “please review the attached document(s)” message.
- The composer auto-grows up to a cap; the message column is capped at a
  readable width.
- A **Stop** button replaces Send while generating; stopping keeps any partial
  answer. Assistant replies have a hover **Copy** action.
- The message log sticks to the bottom only when already near it, so scrolling
  up to read doesn't get yanked back.
- Chats can be searched by title; an empty chat shows starter suggestions.
- The old separate Image / Document / Speech buttons and the integrated
  Decision mode are removed. The standalone **Decision** test tab remains.

## Per-user context and persistence

Multiple chats are kept per user in the left side panel's **Chats** tab:
open, start a new one, clear messages, or delete. The same side panel has a
**Tools** tab for terminal/Skills/MCP selection and an **Artifacts** tab for sandbox files (download/delete). Collapse the panel from its
chevron or the header toggle to give the chat the full width; the active tab
and collapsed state are remembered. The active chat is restored on open;
titles come from the first user message. Everything remains scoped to the
caller.

History and settings are stored per user under
`config/assistant/<owner>.json` (mode 0600), where `<owner>` is
`sha256("assistant:" + access_key)[:16]`; a web-login cookie resolves to its
mapped key. The file is **AES-GCM encrypted at rest**, with the key derived
via HKDF from the caller's access key and owner. There is no admin override
and no cross-user read path: another key resolves to a different owner file
and cannot decrypt this one. Rotating a user's access key makes the old store
unreadable. Legacy plaintext files are encrypted in place on their first
authenticated read. Keyless console history uses a separate install-local
0600 secret.

Settings include selected chat/vision/audio/embedding models, memory
collection, system prompt, temperature, max tokens, `skills` (slugs),
`mcp_servers` (namespaces), and `terminal` (bool). They are saved on change
and restored on open; the settings flush is guarded so an unopened/empty
Assistant page can never overwrite saved preferences.

The Assistant never shares conversations, settings, collections, or sandbox
workspaces across keys.

## Endpoints

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/api/assistant/config` | Model groups, allowed Skills, MCP servers/tools, collections, memory state |
| GET | `/api/assistant/chats` | Chat list + active chat |
| POST | `/api/assistant/chats` | Create a chat |
| GET/POST/DELETE | `/api/assistant/chats/{id}` | Open/save/delete one chat |
| POST | `/api/assistant/chats/{id}/clear` | Clear a chat's messages |
| GET/POST/DELETE | `/api/assistant/history` | Legacy active-chat alias |
| GET/POST | `/api/assistant/settings` | Per-owner Assistant settings (including tool selections) |
| POST | `/api/assistant/chat` | Streaming chat (SSE; `memory`, `tool_call`, `tool_result` events) |
| POST | `/api/assistant/ingest` | Extract + embed uploaded documents |
| POST | `/api/assistant/memory/create` / `clear` / `delete` | Manage a granted collection |
| POST | `/api/assistant/memory/document` | Reconstruct a document from its chunks (by doc_id) |
| POST | `/api/assistant/decide`, `/api/assistant/decision` | Legacy/standalone decision helpers; not part of the Assistant composer |

Conversations are capped and stored server-side; history is never put in
browser localStorage.

## Notes

- **Document context is attached once:** uploaded/pinned docs are
  reconstructed once into a hidden `[farm-doc-context]` system message in
  that chat's history. Later turns reuse that history entry instead of
  re-reading and re-injecting the whole document set. Large documents are
  better served by `search_memory`; pinned context is capped at 40k chars.
- **Agentic memory:** the assistant does not auto-recall or pre-warm the
  embedding model for chat. When memory is enabled, the model gets a
  `search_memory` tool and decides when to query the RAG collection; only
  that tool call starts the embedding model and retrieves chunks.
- **Thinking history:** assistant messages persist `reasoning` alongside
  `content`, so reloading a chat shows the previous thinking in a collapsed
  block. Reasoning is display-only; it is not re-sent as assistant context.
- **Streaming:** both direct chat and the tool-calling loop stream content
  deltas as they arrive; tool calls/results are emitted as separate SSE
  events before the final answer.
- **Model preflight:** before a send, the UI calls `POST /api/assistant/warm`
  for every model that turn needs (audio, embedding, chat/vision) and waits
  for all to be ready before audio transcription, ingest, recall, or chat.
  Warm calls go through the gateway, so cold starts stay serialized by the
  gateway lock and use the 2-hour read timeout.
- **Document extraction:** prefers MarkItDown (`markitdown[all]`) for
  PDF/DOCX/PPTX/XLSX/CSV/TSV/HTML/XML/JSON/EPUB/RTF/ODT/ODS/ODP/EML/IPYNB/
  ZIP; without it, pypdf/python-docx/openpyxl and a stdlib CSV/TSV →
  Markdown table fallback cover the older formats.
- **Per-user collection:** when a logged-in user opens the Assistant and
  Qdrant is running, `<login>-assistant-farm` is created automatically and
  selected by default.
- **Temperature and max tokens are not sent by the Assistant.** Each model's
  own launch flags define them; the Assistant never overrides per-model
  sampling.
- The **Chat** list includes vision-capable models (they handle text too);
  Audio/embedding models are excluded from Chat.
- Vision, audio, memory, MCP, and terminal controls are disabled or hidden
  when the capability/addon is unavailable; the reason is shown.
- Audio must be WAV/MP3/FLAC for llama.cpp's decoder; the browser converts it
  before transcription.
- Uploaded documents are embedded immediately and pinned to the chat for
  `summarize this` style questions; **New chat** clears pins (vectors remain
  in the collection).
