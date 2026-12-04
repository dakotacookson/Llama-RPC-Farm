"""Local OpenAI-compatible bridge for providers with native APIs.

The farm calls this loopback-only service exactly like an OpenAI provider. The
bridge currently translates Anthropic Messages API traffic through LiteLLM so
users only configure their own Anthropic key; no user-visible LiteLLM setup is
required.
"""
import json
import os
import threading

import httpx
import litellm
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

app = FastAPI(title="Farm provider bridge")
_started = False
_lock = threading.Lock()
PORT = int(os.environ.get("FARM_PROVIDER_BRIDGE_PORT", "8197"))


def _bearer(request: Request) -> str:
    raw = request.headers.get("authorization") or ""
    return raw[7:].strip() if raw.lower().startswith("bearer ") else ""


@app.get("/health")
async def health():
    return {"ok": True}


@app.get("/v1/models")
async def models(request: Request):
    key = _bearer(request)
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            r = await client.get(
                "https://api.anthropic.com/v1/models",
                headers={"x-api-key": key, "anthropic-version": "2023-06-01"},
            )
        if r.status_code >= 400:
            return JSONResponse({"error": r.text}, status_code=r.status_code)
        return r.json()
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": str(e)}, status_code=502)


@app.post("/v1/chat/completions")
async def chat(request: Request):
    body = await request.json()
    key = _bearer(request)
    stream = bool(body.get("stream"))
    model = str(body.pop("model", "") or "")
    body.pop("stream", None)
    if not model:
        return JSONResponse({"error": {"message": "model is required"}}, status_code=400)
    if not key:
        return JSONResponse({"error": {"message": "Anthropic API key is required"}}, status_code=401)
    if not body.get("max_tokens"):
        body["max_tokens"] = 4096
    try:
        resp = await litellm.acompletion(
            model="anthropic/" + model,
            api_key=key,
            stream=stream,
            **body,
        )
        if not stream:
            return JSONResponse(resp.model_dump() if hasattr(resp, "model_dump") else resp)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": {"message": str(e)}}, status_code=502)

    async def gen():
        try:
            async for chunk in resp:
                data = chunk.model_dump() if hasattr(chunk, "model_dump") else chunk
                yield "data: " + json.dumps(data, default=str) + "\n\n"
            yield "data: [DONE]\n\n"
        except Exception as e:  # noqa: BLE001
            yield "data: " + json.dumps({"error": {"message": str(e)}}) + "\n\n"
            yield "data: [DONE]\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache"})


def start():
    global _started
    with _lock:
        if _started:
            return
        _started = True
    def run():
        uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
    threading.Thread(target=run, name="provider-bridge", daemon=True).start()
