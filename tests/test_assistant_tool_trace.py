"""Assistant tool traces group consecutive calls into one compact dropdown.

The collapsed group shows the call count and repeated-name counts; expanding
it shows one line per call. No JS harness, so pin the greppable markup contract
in app.js.
"""
import os

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _appjs():
    with open(os.path.join(HERE, "ui", "static", "app.js"), encoding="utf-8") as f:
        return f.read()


def _css():
    with open(os.path.join(HERE, "ui", "static", "style.css"), encoding="utf-8") as f:
        return f.read()


def test_tool_calls_group_into_one_dropdown():
    js = _appjs()
    assert 'class="asst-tool-batch ' in js
    assert 'asst-tool-batch-title' in js
    assert 'asst-tool-batch-names' in js
    assert 'className = "asst-tool-line asst-row-in asst-live-row"' in js
    assert ' ×${n}' in js
    assert 'tool call${metas.length === 1 ? "" : "s"}' in js
    assert 'asst-trace-in' in js
    assert 'asst-row-in' in js
    assert 'asst-batch-done' in js
    assert 'asst-line-done' in js
    assert 'asst-live-row' in js
    assert 'status: "queued"' in js
    assert 'row.status = "running"' in js
    assert 'row.status = "completed"' in js
    assert 't?.output == null' in js
    assert 'const refreshToolRow' in js
    assert 'if (live.body)' in js
    assert 'm.segments' in js


def test_assistant_reasoning_is_visible():
    # Thinking/reasoning is shown by default so a long pre-tool pause is not a
    # blank "Thinking…" card (summarized Claude thinking streams here).
    js = _appjs()
    assert 'el.open = false;' in js
    assert 'startReason()' in js
    assert 'live.reasonEntry.text' in js


def test_tool_trace_is_incremental():
    """Streaming tokens and new tool events must patch the persistent trace,
    not replace its markup wholesale (which flashed)."""
    js = _appjs()
    tail = js[js.index("const live = {"):]
    fn = tail.split("const doRender = () => {", 1)[1].split("\n    };", 1)[0]
    # Streaming appends plain text (never a whole-block re-render); the
    # highlighted markdown render happens once on completion.
    assert "entry.md.appendChild(" in fn
    assert "document.createTextNode(txt.slice(entry.plainLen || 0))" in fn
    assert "s.trace.innerHTML = toolHtml()" not in fn
    assert "const addToolRow" in js
    assert "const updateToolRow" in js
    assert "live.rowRec.set(row, rec)" in js
    assert "rec.sig" in js
    assert "asst-tool-line asst-row-in" in js

def test_tool_group_has_compact_polish():
    css = _css()
    assert "asstBatchSweep" in css
    assert "asstBatchPulse" in css
    assert "asstBatchDone" in css
    assert "asstCheckPop" in css
    assert ".asst-tool-line.asst-row-in" in css
    assert "animation-delay:calc(var(--i, 0) * 22ms)" in css
    assert "animation-delay:calc(var(--i, 0) * 70ms)" in css
