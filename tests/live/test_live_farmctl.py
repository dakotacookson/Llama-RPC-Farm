"""Opt-in live farmctl tests against the running app.

The small 0.6B model is used for tune-side checks by default. A real tune
can restart peers and take minutes, so it is gated behind FARM_LIVE_TUNE=1.
"""
import os

import pytest

import farmctl

pytestmark = pytest.mark.skipif(
    os.environ.get("FARM_LIVE_TESTS") != "1",
    reason="set FARM_LIVE_TESTS=1 to run live farmctl tests")

APP = os.environ.get("FARM_LIVE_APP", "http://127.0.0.1:8199")
KEY = os.environ.get("FARM_LIVE_KEY", "")
SMALL = os.environ.get("FARM_LIVE_SMALL_MODEL", "qwen3-0-6b-demo")


def _base(*extra):
    args = ["--url", APP, "--timeout", "30"]
    if KEY:
        args += ["--key", KEY]
    return args + list(extra)


def _model_ids():
    client = farmctl.Client(APP, KEY, 30)
    try:
        models = client.get("/api/models")
    except farmctl.FarmError as e:
        pytest.skip(f"live app unavailable: {e}")
    if not isinstance(models, list):
        pytest.skip("live app returned no model list")
    return {m.get("model_id") or m.get("id") for m in models if isinstance(m, dict)}


def _require_small():
    ids = _model_ids()
    if SMALL not in ids:
        pytest.skip(f"small test model '{SMALL}' is not configured")


def test_live_farmctl_small_model_math_and_status():
    _require_small()
    assert farmctl.main(_base("tune", SMALL, "--estimate")) == 0
    assert farmctl.main(_base("tune", SMALL, "--status")) == 0
    assert farmctl.main(_base("tune", SMALL, "--drift")) == 0
    assert farmctl.main(_base("models", "--json")) == 0


def test_live_farmctl_assistant_config_and_chats():
    try:
        client = farmctl.Client(APP, KEY, 30)
        client.get("/api/assistant/config")
    except farmctl.FarmError as e:
        pytest.skip(f"assistant/app unavailable: {e}")
    assert farmctl.main(_base("assistant", "--config")) == 0
    assert farmctl.main(_base("assistant", "--chats")) == 0


def test_live_farmctl_terminal_status():
    try:
        client = farmctl.Client(APP, KEY, 30)
        client.get("/api/addons/terminal/status")
    except farmctl.FarmError as e:
        pytest.skip(f"terminal addon unavailable: {e}")
    assert farmctl.main(_base("terminal")) == 0


@pytest.mark.skipif(os.environ.get("FARM_LIVE_TUNE") != "1",
                    reason="set FARM_LIVE_TUNE=1 for a real live tune")
def test_live_farmctl_small_model_tune_start_wait():
    _require_small()
    rc = farmctl.main(_base(
        "tune", SMALL, "--start", "--wait", "--poll", "3",
        "--target-tps", "1", "--timeout", "600"))
    assert rc == 0
