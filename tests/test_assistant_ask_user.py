"""Model-initiated questions (ask_user tool + browser modal).

The model calls `ask_user`, the SSE stream emits a `ask_user` event, the UI
shows a modal with option cards + free text, and the answer is posted back to
resolve the waiting tool call. These pin the backend tool/registry/route and
the frontend contract (no JS harness).
"""
import asyncio
import os

from routes import assistant

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _src(rel):
    with open(os.path.join(HERE, rel), encoding="utf-8") as f:
        return f.read()


def test_tool_specs_always_include_ask_user():
    import types
    c = types.SimpleNamespace(terminal_enabled=False, collection="",
                              embedding_model="", mcp_servers=[])
    tools, dispatch = assistant._assistant_tool_specs(
        {"terminal_installed": False, "mcp": []}, c)
    names = {t["function"]["name"] for t in tools}
    assert "ask_user" in names
    assert dispatch["ask_user"]["kind"] == "ask_user"


def test_ask_user_waits_for_answer(monkeypatch):
    monkeypatch.setattr(assistant, "_alog", lambda *a, **k: None)

    async def run():
        q = asyncio.Queue()
        task = asyncio.create_task(assistant._ask_user(
            {"question": "Pick one", "header": "Choice",
             "options": ["A", "B"], "allow_custom": True},
            "tester", q))
        kind, payload = await asyncio.wait_for(q.get(), timeout=2)
        assert kind == "event" and "ask_user" in payload
        info = payload["ask_user"]
        assert len(info["questions"]) == 1
        first = info["questions"][0]
        assert first["question"] == "Pick one"
        assert [o["label"] for o in first["options"]] == ["A", "B"]
        assert first["allow_custom"] is True
        pending = assistant._ASK_PENDING[info["id"]]
        pending["future"].set_result(
            {"answers": [{"selected": ["A"], "custom": "more"}]})
        text = await asyncio.wait_for(task, timeout=2)
        assert "A" in text and "more" in text

    asyncio.run(run())


def test_ask_user_multiple_questions_in_one_call(monkeypatch):
    monkeypatch.setattr(assistant, "_alog", lambda *a, **k: None)

    async def run():
        q = asyncio.Queue()
        task = asyncio.create_task(assistant._ask_user({
            "title": "Design brief",
            "questions": [
                {"header": "Style", "question": "Which style?",
                 "options": ["Minimal", "Bold"]},
                {"header": "Areas", "question": "Which areas?",
                 "multi_select": True, "options": ["Home", "Blog", "Docs"]},
            ],
        }, "tester", q))
        _, payload = await asyncio.wait_for(q.get(), timeout=2)
        info = payload["ask_user"]
        assert info["title"] == "Design brief"
        assert len(info["questions"]) == 2
        assert info["questions"][1]["multi_select"] is True
        assistant._ASK_PENDING[info["id"]]["future"].set_result({"answers": [
            {"selected": ["Minimal"], "custom": ""},
            {"selected": ["Home", "Docs"], "custom": ""},
        ]})
        text = await asyncio.wait_for(task, timeout=2)
        assert "Q1:" in text and "Q2:" in text
        assert "Minimal" in text and "Home, Docs" in text

    asyncio.run(run())


def test_ask_user_cleanup_after_answer(monkeypatch):
    monkeypatch.setattr(assistant, "_alog", lambda *a, **k: None)

    async def run():
        q = asyncio.Queue()
        task = asyncio.create_task(assistant._ask_user(
            {"question": "Q"}, "u", q))
        _, payload = await asyncio.wait_for(q.get(), timeout=2)
        qid = payload["ask_user"]["id"]
        assistant._ASK_PENDING[qid]["future"].set_result({"selected": []})
        await asyncio.wait_for(task, timeout=2)
        assert qid not in assistant._ASK_PENDING

    asyncio.run(run())


def test_answer_route_registered():
    src = _src(os.path.join("src", "routes", "assistant.py"))
    assert '/api/assistant/answer' in src
    assert "fut.set_result" in src
    assert "_ASK_PENDING" in src


def test_frontend_ask_modal_contract():
    js = _src(os.path.join("ui", "static", "app.js"))
    assert "function _asstShowQuestion" in js
    assert "ev.ask_user" in js
    assert "/api/assistant/answer" in js
    assert "function _asstAskClose" in js
    # multi-question form support
    assert "q.questions" in js
    assert "answers," in js
    # one question at a time (pagination)
    assert "ask-progress" in js
    assert "function showStep" in js
    assert "showStep(cur + 1)" in js
    css = _src(os.path.join("ui", "static", "style.css"))
    assert ".ask-modal" in css
    assert ".ask-option.active" in css
    assert ".ask-item" in css
    assert ".ask-progress-fill" in css
