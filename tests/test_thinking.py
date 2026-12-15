"""Thinking control: levels, ladders, fallback and ACP option mapping."""
import asyncio

import thinking


def setup_function(_function):
    thinking.Plan.forget()


def test_normalize_aliases():
    assert thinking.normalize("NoThink") == "off"
    assert thinking.normalize("xhigh") == "max"
    assert thinking.normalize("auto") == "default"
    assert thinking.normalize("bogus") == ""


def test_level_for_precedence():
    s = {"thinking_level": "low",
         "thinking_by_model": {"m1": "off", "harness:claude": "high"}}
    assert thinking.level_for(s, "m1") == "off"
    assert thinking.level_for(s, "m2") == "low"
    assert thinking.level_for(s, "m1", "max") == "max"
    # harness:<backend>:<model> falls back to harness:<backend>
    assert thinking.level_for(s, "harness:claude:opus") == "high"
    assert thinking.level_for({}, "x") == "default"


def test_default_sends_nothing():
    p = thinking.Plan("m", "default", "local")
    assert not p.active
    body = {"model": "m", "messages": []}
    assert p.apply(body) == body


def test_qwen4_off_ladder_matches_working_config():
    rungs = thinking.ladder("off", "local")
    first = rungs[0]["chat_template_kwargs"]
    # The combination Qwen4's template accepts for "no thinking".
    assert first["enable_thinking"] is False
    assert first["reasoning_effort"] == "off"
    assert rungs[-1] == {}


def test_local_fallback_walks_to_default():
    p = thinking.Plan("Qwen4", "off", "local")
    err = ("Jinja Exception: Conflicting thinking settings: "
           "enable_thinking=false with reasoning_effort=low")
    seen = []
    while True:
        seen.append(p.apply({"model": "Qwen4"}))
        if not p.step_down(500, err):
            break
    assert seen[-1] == {"model": "Qwen4"}  # model default reached
    assert len(seen) == len(thinking.ladder("off", "local"))


def test_unrelated_errors_do_not_step_down():
    p = thinking.Plan("m", "high", "local")
    assert not p.step_down(503, "Loading model")
    assert not p.step_down(500, "CUDA out of memory")
    assert not p.step_down(401, "reasoning_effort unauthorized")
    assert p.index == 0


def test_learned_rung_is_reused():
    p = thinking.Plan("m", "off", "openai", "https://api.example.com/v1")
    assert p.step_down(400, "Unrecognized request argument: reasoning_effort")
    q = thinking.Plan("m", "off", "openai", "https://api.example.com/v1")
    assert q.index == p.index == 1


def test_apply_keeps_other_template_kwargs():
    body = {"model": "m", "chat_template_kwargs": {"keep": 1,
                                                   "enable_thinking": True}}
    out = thinking.apply(body, {"chat_template_kwargs": {
        "enable_thinking": False}})
    assert out["chat_template_kwargs"] == {"keep": 1,
                                           "enable_thinking": False}
    # Moving to the default rung strips thinking fields only.
    assert thinking.apply(out, {}) == {"model": "m",
                                       "chat_template_kwargs": {"keep": 1}}
    assert body["chat_template_kwargs"]["enable_thinking"] is True


def test_api_ladders():
    assert thinking.ladder("high", "openai")[0] == {"reasoning_effort": "high"}
    assert thinking.ladder("off", "openai", "https://openrouter.ai/api")[0] \
        == {"reasoning": {"enabled": False}}
    assert thinking.ladder("max", "ollama")[0] == {"reasoning_effort": "high"}
    assert thinking.ladder("off", "anthropic")[0] == {
        "thinking": {"type": "disabled"}}
    for kind in ("local", "ollama", "openai", "anthropic"):
        for lvl in thinking.LEVELS:
            assert thinking.ladder(lvl, kind)[-1] == {}


CLAUDE_OPTS = [
    {"id": "model", "category": "model", "currentValue": "opus",
     "options": [{"value": "opus"}]},
    {"id": "effort", "category": "thought_level", "currentValue": "default",
     "options": [{"value": v} for v in
                 ("default", "low", "medium", "high", "xhigh", "max")]},
]
CODEX_OPTS = [
    {"id": "reasoning_effort", "category": "thought_level",
     "currentValue": "low",
     "options": [{"value": v} for v in
                 ("low", "medium", "high", "xhigh", "max", "ultra")]},
]


def test_acp_value_mapping():
    claude = thinking.acp_option(CLAUDE_OPTS)
    assert claude["id"] == "effort"
    assert thinking.acp_value("max", claude) == "max"
    assert thinking.acp_value("off", claude) == ""  # no off: agent default
    codex = thinking.acp_option(CODEX_OPTS)
    assert thinking.acp_value("medium", codex) == "medium"
    assert thinking.acp_option([{"id": "mode", "category": "mode"}]) == {}
    assert thinking.acp_values(CODEX_OPTS) == ["low", "medium", "high", "max"]


class _FakeAcp:
    def __init__(self):
        self.calls = []

    async def set_config_option(self, sid, oid, value):
        self.calls.append((sid, oid, value))
        return {}


def test_acp_apply_sets_and_restores():
    acp, state = _FakeAcp(), {}
    st = asyncio.run(thinking.acp_apply(acp, "s1", "high", CODEX_OPTS, state))
    assert st == "reasoning_effort=high"
    assert acp.calls == [("s1", "reasoning_effort", "high")]
    # Same high again: nothing to send.
    asyncio.run(thinking.acp_apply(acp, "s1", "high", CODEX_OPTS, state))
    assert len(acp.calls) == 1
    # The stored options are stale (still "low" from session/new); default
    # must still restore the agent's own starting value.
    asyncio.run(thinking.acp_apply(acp, "s1", "default", CODEX_OPTS, state))
    assert acp.calls[-1] == ("s1", "reasoning_effort", "low")


def test_acp_apply_without_option_keeps_default():
    acp = _FakeAcp()
    st = asyncio.run(thinking.acp_apply(acp, "s", "off", [], {}))
    assert "default" in st and acp.calls == []
