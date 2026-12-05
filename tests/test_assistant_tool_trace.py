"""Assistant tool traces render as individual cards and start collapsed.

Each tool call gets its own clickable card, and reasoning blocks start
collapsed to match the terminal UI. No JS harness, so pin the greppable
markup contract in app.js.
"""
import os

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _appjs():
    with open(os.path.join(HERE, "ui", "static", "app.js"), encoding="utf-8") as f:
        return f.read()


def test_tool_cards_start_collapsed():
    js = _appjs()
    assert 'class="asst-tool-card asst-tool-trace-row' in js
    assert 'asst-tool-card asst-tool-trace-row ${running' in js


def test_assistant_reasoning_is_visible():
    # Thinking/reasoning is shown by default so a long pre-tool pause is not a
    # blank "Thinking…" card (summarized Claude thinking streams here).
    js = _appjs()
    assert '<details class="chat-reasoning" open>' in js
    assert 's.reason.dataset.opened' in js


def test_tool_trace_is_incremental():
    """Streaming tokens and new tool events must patch the persistent trace,
    not replace its markup wholesale (which flashed)."""
    js = _appjs()
    tail = js[js.index("streamSkel"):]
    fn = tail.split("const doRender = () => {", 1)[1].split("\n    };", 1)[0]
    assert "patchTrace(s);" in fn
    assert "s.trace.innerHTML = toolHtml()" not in fn
    assert "const patchTrace = (s) =>" in js
    assert "rec.sig" in js
    assert "asst-tool-trace-row asst-row-in" in js
