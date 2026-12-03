"""Mermaid diagram rendering in chat.

Mermaid is vendored as a prebuilt browser IIFE (same pattern as highlight.js)
and lazy-loaded only when a message contains a ```mermaid fence. The fenced
block becomes `<pre class="mermaid">`; after a message is final,
`_asstRenderMermaid` runs mermaid to turn it into an SVG.

No JS harness, so pin the greppable contracts.
"""
import os

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _src(rel):
    with open(os.path.join(HERE, rel), encoding="utf-8") as f:
        return f.read()


def test_mermaid_vendored_as_browser_bundle():
    path = os.path.join(HERE, "ui", "static", "vendor", "mermaid", "mermaid.min.js")
    assert os.path.isfile(path), "mermaid browser bundle is not vendored"
    js = _src(os.path.join("ui", "static", "vendor", "mermaid", "mermaid.min.js"))
    assert "Mermaid" in js
    # bundled IIFE, not a CommonJS entry. (`Ib.require("util")` does appear in
    # a guarded Node-util polyfill, so assert the IIFE shape instead.)
    assert "module.exports" not in js
    assert js.lstrip().startswith("/*!") and "(()=>{" in js[:3000]
    assert os.path.getsize(path) > 1_000_000


def test_mermaid_is_lazy_loaded_not_in_template():
    tpl = _src(os.path.join("ui", "templates", "index.html"))
    assert "vendor/mermaid/mermaid.min.js" not in tpl, "must lazy-load, not ship on every page"
    js = _src(os.path.join("ui", "static", "app.js"))
    fn = js.split("function _mermaidEnsure", 1)[1].split("\nfunction ", 1)[0]
    assert "/static/vendor/mermaid/mermaid.min.js" in fn
    assert "document.createElement(\"script\")" in fn


def test_mermaid_fence_becomes_diagram_container():
    js = _src(os.path.join("ui", "static", "app.js"))
    fn = js.split("function chatCodeHtml", 1)[1].split("\nfunction ", 1)[0]
    assert 'l === "mermaid"' in fn
    assert 'class="mermaid"' in fn


def test_mermaid_render_only_after_final_message():
    js = _src(os.path.join("ui", "static", "app.js"))
    assert "async function renderMermaidIn" in js
    assert "mermaid.run({ nodes:" in js
    # called from final stream render + history/chats
    assert "renderMermaidIn(holder)" in js
    assert "renderMermaidIn(div)" in js


def test_mermaid_css_present():
    css = _src(os.path.join("ui", "static", "style.css"))
    assert ".md-block pre.mermaid" in css
    assert ".md-block pre.mermaid svg" in css
