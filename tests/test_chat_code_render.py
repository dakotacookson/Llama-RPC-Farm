"""Chat/Assistant fenced-code rendering contracts.

Both chat surfaces render Markdown, but marked's default `<pre>` lost the
farm's `.chat-code` styling and no syntax highlighter was loaded. These
tests pin the fix so a future refactor cannot silently regress to an
unstyled escaped wall of code:

* highlight.js is vendored as a browser UMD bundle (no CommonJS `require`).
* app.js lazy-loads it after first paint (it is not on the critical path).
* `chatCodeHtml` is the single fenced-code renderer and drives `hljs`.
* `chatMd` and the marked renderer used by `assistantMd` both call it.
* style.css maps `.hljs-*` tokens onto the active theme variables.
"""
import os

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _src(rel):
    with open(os.path.join(HERE, rel), encoding="utf-8") as f:
        return f.read()


def test_highlightjs_vendored_as_browser_bundle():
    path = os.path.join(HERE, "ui", "static", "vendor", "highlight", "highlight.min.js")
    assert os.path.isfile(path), "highlight.js browser bundle is not vendored"
    js = _src(os.path.join("ui", "static", "vendor", "highlight", "highlight.min.js"))
    assert "Highlight.js" in js
    assert "require(" not in js, "must be the browser bundle, not the CJS lib/common wrapper"
    # full language set, not the ~40-language "common" build
    assert "FULL language set" in js
    assert os.path.getsize(path) > 600_000, "expected the full multi-language bundle"


def test_highlighter_is_lazy_loaded():
    tpl = _src(os.path.join("ui", "templates", "index.html"))
    js = _src(os.path.join("ui", "static", "app.js"))
    assert "/static/vendor/highlight/highlight.min.js" not in tpl, (
        "highlight.js is heavy and must not block first paint")
    assert 'highlight: [["hljs", "/static/vendor/highlight/highlight.min.js"]]' in js
    assert 'setTimeout(() => loadVendor("highlight")' in js


def test_chat_code_uses_hljs():
    js = _src(os.path.join("ui", "static", "app.js"))
    fn = js.split("function chatCodeHtml", 1)[1].split("\nfunction ", 1)[0]
    assert "hl.getLanguage(l)" in fn
    assert "hl.highlight(" in fn
    assert 'class="chat-code"' in fn
    assert 'class="hljs' in fn


def test_chatmd_and_assistantmd_share_fenced_renderer():
    js = _src(os.path.join("ui", "static", "app.js"))
    chatmd = js.split("function chatMd", 1)[1].split("\nfunction ", 1)[0]
    assert "chatCodeHtml(code, info)" in chatmd

    md = js.split("function renderMarkdown(src)", 1)[1].split("\nfunction ", 1)[0]
    renderer = js.split("function _assistantMarkedRendererGet", 1)[1].split("\nfunction ", 1)[0]
    assert "chatCodeHtml(code, info)" in renderer, "marked renderer.code must use the shared renderer"
    assert "opts.renderer = renderer" in md, "renderMarkdown must pass the code renderer to marked"


def test_style_maps_hljs_tokens_to_theme():
    css = _src(os.path.join("ui", "static", "style.css"))
    for token in (".hljs-keyword", ".hljs-string", ".hljs-comment", ".hljs-title"):
        assert token in css, f"{token} is not themed"
    assert ".md-block pre.chat-code code" in css, "inline code padding must be reset inside fenced blocks"


def test_plain_chat_tab_uses_full_markdown():
    """The native Chat tab renders assistant replies through marked too, not
    the minimal chatMd fallback (headings/lists/tables must work there)."""
    js = _src(os.path.join("ui", "static", "app.js"))
    fn = js.split("function chatAdd", 1)[1].split("\nfunction ", 1)[0]
    assert "mdBlockHtml(text)" in fn
    assert "chatMd(text)" not in fn


def test_chat_tab_streams_without_rebuilding_innerhtml():
    """The Chat tab patches a persistent .md-block via RAF; it must not rebuild
    the whole answer element on every token (that caused flicker)."""
    js = _src(os.path.join("ui", "static", "app.js"))
    fn = js.split("async function sendChat", 1)[1].split('on("#chat-send"', 1)[0]
    assert "requestAnimationFrame(doRender)" in fn
    assert "aMd.innerHTML = renderMarkdown(full)" in fn
    assert "rMd.innerHTML = renderMarkdown(reasoning)" in fn
    assert "aBox.innerHTML = mdBlockHtml(full)" not in fn
