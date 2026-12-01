# Assistant: one per-user chat for every model type

The **Assistant** tab is a single chat that combines the farm's model
capabilities and the user's Farm Addons context. Everything is scoped to the
caller's access key / login session: model visibility, skills and MCP grants,
Qdrant collections, and the stored conversation.

- UI: `ui/templates/index.html` (`#tab-assistant`), `ui/static/app.js`
- API: `src/routes/assistant.py`
- Markdown: vendored `marked` + `DOMPurify` (sanitized)

## Capabilities

| Piece | How it works |
|-------|--------------|
| **Chat** | Streams `/v1/chat/completions` through the farm gateway (`:8090`), so per-key grants + usage accounting apply. |
| **Vision** | Attach an image; the turn is sent to the selected **vision** model as an `image_url` content part. |
| **Audio** | Record from the microphone (like the Audio test tab); the clip is re-encoded to 16 kHz mono WAV in-browser, transcribed with the selected **audio** model, then sent as text. |
| **Memory (embeddings)** | Always on. Upload documents with the composer **Document** button (txt, md, csv, json, html/xml, pdf, docx, xlsx, code, …); they are text-extracted, embedded with the selected **embedding** model, and upserted into the selected Qdrant collection. Each message recalls the top matching chunks and shows them. Clear/delete the collection from Settings → Memory. |
| **Decision** | Toggle **Decision** in the composer and ask in plain text: the **chat model structures** the request into the decision model's schema (state + a choice question with 2–8 options), the **decision model** answers, and the **chat model then explains the result** in natural language (streamed), with the probabilities shown above the answer. There is no separate manual decision form. |

## Per-user context

When **Use skills** / **Use MCP catalog** are on, the request's skills (from
`/skills`, already key-scoped) and the MCP tools this key may use are added to
the system prompt, so the model knows what is available. The sidebar lists
them. The Assistant does not open a tool-execution loop; MCP tools are
described for the model and can be called through the keyed `/mcp` endpoint by
a client that supports tools.

## Endpoints

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/api/assistant/config` | Model groups, allowed skills, MCP servers, collections |
| GET/POST/DELETE | `/api/assistant/history` | Per-owner stored conversation |
| POST | `/api/assistant/chat` | Streaming chat (SSE; emits a `memory` event when chunks are recalled) |
| POST | `/api/assistant/decide` | Chat-integrated decision: chat model structures input, decision model answers |
| POST | `/api/assistant/ingest` | Extract + embed uploaded documents into a collection |
| POST | `/api/assistant/decision` | Proxy to `/v1/systemone` |
| POST | `/api/assistant/memory/create` | Create a granted collection (dim probed from the embedding model) |
| POST | `/api/assistant/memory/clear` | Remove all points from a granted collection |
| POST | `/api/assistant/memory/delete` | Drop and recreate a granted collection |
| POST | `/api/assistant/memory/document` | Reconstruct a full document from its chunks (by doc_id) |

Conversations **and settings** are stored per user under
`config/assistant/<owner>.json` (mode 0600), where `<owner>` is a hash of the
access key (or `console` for a keyless local session). Settings include the
selected chat/vision/audio/embedding/decision models, collection, system
prompt, temperature, max tokens, and the skills/MCP context toggles; they are
saved on change and restored when the user opens the Assistant. Neither
conversations nor settings are shared across keys.

## Document extraction

`extract_text()` handles PDF (`pypdf`), DOCX (`python-docx`), XLSX
(`openpyxl`), and plain-text/CSV/JSON/HTML/code with the stdlib. Unknown binary
types are rejected rather than embedded as garbage. Files are limited to 8 MiB
and 2M characters each.

## Notes

- **Per-user collection:** when a logged-in user opens the Assistant and
  Qdrant is running, a personal collection named `<login>-assistant-farm` is
  created automatically (dimension probed from the first available embedding
  model) and selected by default.
- **Temperature and max tokens are not sent by the Assistant.** Each model's
  own config (its launch flags) defines them, so per-model sampling selections
  are never overridden by the chat UI.
- The **Chat** model list includes vision-capable models (they handle text too);
  the **Vision** list is vision-only. Audio/embedding/decision models are
  excluded from Chat.
- The **Image / Audio / Decision** buttons are disabled when no model of that
  capability is available to the key (configure one in Settings → Models).
- **Memory is optional at the deployment level.** If Qdrant isn't installed or
  isn't running, the memory controls are disabled and shown with the reason;
  chat still works.
- Uploading documents requires a collection granted to the key and an
  embedding model. If the collection is granted but missing, ingestion creates
  it (dimension probed from the embedding model).
- Documents you upload are embedded immediately (not tied to Send).
- Uploaded documents are also **pinned to the current chat's context**: the
  Assistant reconstructs the full document text (capped ~40k chars) and sends
  it with each message, so immediate questions like "summarize this" work even
  when the question text does not match the chunks. Pinned docs show as chips
  (× to unpin); **New chat** clears them (the vectors stay in the collection).
- Audio is recorded from the mic and must end up as WAV/MP3/FLAC for
  llama.cpp's decoder; the browser conversion handles that.

