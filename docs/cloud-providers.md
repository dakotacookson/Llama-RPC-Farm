# Cloud providers (Harness)

Harness → Settings → **Cloud** is a per-user provider catalog. Users configure
only their own credentials; providers and models are scoped to their access key.

## Provider cards

| Provider | Mode | Notes |
|---|---|---|
| Ollama Cloud | farm-managed/admin key | key in the secrets vault; models granted per user |
| OpenRouter | OpenAI-compatible | one key for many vendor models |
| OpenAI | OpenAI-compatible | direct API |
| DeepSeek | OpenAI-compatible | direct API |
| Qwen / DashScope | OpenAI-compatible | international compatible endpoint |
| Google Gemini | OpenAI-compatible (OpenAI mode) | uses Gemini's `/v1beta/openai` endpoint |
| OpenCode Cloud | OpenAI-compatible | `/inference/v1` |
| Anthropic Claude | farm-managed bridge | native Messages API translated through a loopback OpenAI bridge |

Each card opens a modal for API key, models, verify/discover, save, and clear.
Fixed IDs and internal bridge URLs are hidden. New providers require an API key;
existing ones keep the saved key when the field is blank. Provider modals also
show a usage line and cards for the currently loaded models.

## Usage and remaining

`GET /api/assistant/usage/summary` aggregates usage for the Harness at a glance:
farm day/week/month request windows, today's Harness token budget, Ollama Cloud
(admin), and provider balances where the provider exposes them. The response is
cached for 60 seconds; `?refresh=1` bypasses the cache.

| Provider | What is available | Auth |
|---|---|---|
| Ollama Cloud | included + purchased balance, 24h spend/requests/tokens | farm-managed admin key |
| OpenRouter | per-key `limit_remaining`, limit, usage | normal provider key |
| DeepSeek | total, granted, topped-up balance | normal provider key |
| OpenAI | usage/cost reports | organization **Admin** API key only |
| Anthropic | usage/cost reports | **Admin** API key only |
| Gemini | no remaining-quota API | — |
| Qwen / DashScope | no simple balance on the DashScope key | — |
| OpenCode Cloud | no public usage API | — |

Unsupported providers still get an explicit `not_exposed` row rather than being
silently omitted. The Harness shows the selected provider's usage inline and
Client config shows a compact Usage card; Ollama is only returned to admins.

## Discovery and contexts

`POST /api/assistant/providers/discover` verifies the base URL/key and returns
model IDs plus `model_details` where the provider exposes context metadata.
Contexts are stored per model in `model_contexts`; there is no user-entered
global context. Models without metadata use an internal fallback.

## Storage and routing

Provider records live in the encrypted per-user assistant store. Provider model
IDs are `prov:<provider-id>:<model>` and appear grouped by provider in Chat,
Vision, Audio, Embedding, and Decision pickers. Local llama.cpp/llama-swap
models are unchanged; only cloud inference uses provider routing.

## Anthropic bridge

Claude's API shape differs from OpenAI, so the farm starts a loopback-only
OpenAI-compatible bridge (`127.0.0.1:8197` by default). The provider record points
there internally; users never configure LiteLLM. Streaming, tools, and history
use the normal OpenAI-compatible path. The bridge requires the `litellm` Python
package included in `requirements.txt`.

Configuration: `FARM_PROVIDER_BRIDGE_PORT`, `FARM_PROVIDER_BRIDGE_URL`.

## Related endpoints

- `GET  /api/assistant/providers`
- `GET  /api/assistant/providers/catalog`
- `PUT  /api/assistant/providers`
- `POST /api/assistant/providers/discover`
- `POST /api/assistant/cloud/models` (admin Ollama key)
- `DELETE /api/assistant/cloud/models`
- `GET  /api/assistant/cloud/status`
- `GET  /api/assistant/usage/summary`

## Security

- Provider credentials are per user and never shown to other users.
- Admins do not need to expose LiteLLM; the bridge is internal.
- Use HTTPS between clients and the farm. Self-signed farms use TOFU + pinning
  in the TUI/companion.
