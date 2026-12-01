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
| **Audio** | Attach audio; it is transcribed first via `/api/audio` with the selected **audio** model, and the transcript becomes the message. |
| **Memory (embeddings)** | Upload documents (txt, md, csv, json, html/xml, pdf, docx, xlsx, code, …); they are text-extracted, embedded with the selected **embedding** model, and upserted into the chosen Qdrant collection. When a collection is selected, each message retrieves the top matching chunks and injects them into the prompt ("recall"). |
| **Decision** | The Decision panel calls `/v1/systemone` with a state + choice question and renders option probabilities. |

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
| POST | `/api/assistant/chat` | Streaming chat (SSE) |
| POST | `/api/assistant/ingest` | Extract + embed uploaded documents into a collection |
| POST | `/api/assistant/decision` | Proxy to `/v1/systemone` |

Conversations are stored under `config/assistant/<owner>.json` (mode 0600),
where `<owner>` is a hash of the access key (or `console` for a keyless local
session). They are never shared across keys.

## Document extraction

`extract_text()` handles PDF (`pypdf`), DOCX (`python-docx`), XLSX
(`openpyxl`), and plain-text/CSV/JSON/HTML/code with the stdlib. Unknown binary
types are rejected rather than embedded as garbage. Files are limited to 8 MiB
and 2M characters each.

## Notes

- Ingest requires the collection to exist and be granted to the key (admins may
  create one via the Memory tab). Creating collections stays admin-only.
- Memory recall is skipped if no collection or embedding model is selected.
- Audio must be WAV/MP3/FLAC (llama.cpp's decoder), same rule as the Audio
  test tab.
