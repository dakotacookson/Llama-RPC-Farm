# Live tests

These are skipped unless explicitly enabled.

```bash
FARM_LIVE_TESTS=1 \
FARM_LIVE_GATEWAY=http://127.0.0.1:8080 \
FARM_LIVE_APP=http://127.0.0.1:8199 \
FARM_LIVE_KEY='<farm key>' \
FARM_LIVE_SMALL_MODEL=qwen3-0-6b-demo \
.venv/bin/python -m pytest -q tests/live
```

Defaults use `qwen3-5-4b-q4-0`, `nomic-embed-text-v1-5-f16`,
`laya-q8-0`, and `qwen3-asr-1-7b-bf16`. Override with
`FARM_LIVE_CHAT_MODEL`, `FARM_LIVE_EMBED_MODEL`,
`FARM_LIVE_DECISION_MODEL`, and `FARM_LIVE_AUDIO_MODEL`.

A real tune is opt-in separately with `FARM_LIVE_TUNE=1` (it restarts peers and can take minutes):

```bash
FARM_LIVE_TESTS=1 FARM_LIVE_TUNE=1 FARM_LIVE_KEY='<farm key>' \
.venv/bin/python -m pytest -q tests/live/test_live_farmctl.py
```
