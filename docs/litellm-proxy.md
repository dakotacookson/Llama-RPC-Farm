# LiteLLM cloud gateway (trial)

This branch adds OpenAI-compatible base URL normalization and model discovery for
LiteLLM, OpenRouter, DeepSeek, Qwen/DashScope, Gemini OpenAI mode, and other
OpenAI-compatible providers. Local llama.cpp/llama-swap routing is unchanged.

## Trial proxy

Run LiteLLM separately so its Python dependencies do not overlap with the farm:

```bash
python3.12 -m venv .litellm-venv
.litellm-venv/bin/pip install 'litellm[proxy]'
export LITELLM_MASTER_KEY=sk-litellm-local
export OPENROUTER_API_KEY=...
.litellm-venv/bin/litellm --config scripts/litellm-proxy.example.yaml \
  --host 127.0.0.1 --port 4000
```

Then add a provider in the Harness provider settings:

```json
[{
  "id": "litellm",
  "name": "LiteLLM",
  "base_url": "http://127.0.0.1:4000",
  "api_key": "sk-litellm-local",
  "models": ["openrouter/claude-sonnet", "gemini/gemini-flash"],
  "context": 128000
}]
```

Use `POST /api/assistant/providers/discover` with the same `base_url` and
`api_key` to populate `models` from `/v1/models`.

## Security

The example proxy uses farm-host environment credentials, so it is suitable for
single-user/admin trials only. For multiple farm users, use per-user LiteLLM
virtual keys/deployments or keep LiteLLM in-process with each user's encrypted
upstream key. Do not put multiple users' upstream keys in one shared proxy config.
