"""Assistant tool traces / reasoning render expanded by default.

Terminal file creation and other tool calls stream as a tool trace plus a
"Thinking…" reasoning block. Users need to see what is happening live, so
these `<details>` open by default instead of starting collapsed.

No JS harness, so pin the greppable markup contract in app.js.
"""
import os

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _appjs():
    with open(os.path.join(HERE, "ui", "static", "app.js"), encoding="utf-8") as f:
        return f.read()


def test_tool_trace_opens_by_default():
    assert '<details class="asst-tool-trace" open>' in _appjs()


def test_assistant_reasoning_opens_by_default():
    js = _appjs()
    assert '<details class="chat-reasoning" open>' in js
    # the only collapsed reasoning block left is the chat test tab's hidden
    # placeholder; Assistant blocks must all carry `open`.
    assert '<details class="chat-reasoning"><summary>' not in js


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
