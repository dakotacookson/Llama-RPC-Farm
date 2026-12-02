"""Reusable markdown/mermaid blocks, not just chat bubbles.

Markdown and Mermaid now render in any element through `renderMarkdownBlock`
(and `renderMarkdown` for HTML). Chat messages carry `.md-block`; the Skills
view renders SKILL.md as a standalone markdown block with Mermaid support.

No JS harness, so pin the greppable contracts.
"""
import os

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _src(rel):
    with open(os.path.join(HERE, rel), encoding="utf-8") as f:
        return f.read()


def test_render_markdown_block_is_generic_and_handles_mermaid():
    js = _src(os.path.join("ui", "static", "app.js"))
    assert "function renderMarkdown(src)" in js
    assert "function renderMarkdownBlock(el, src)" in js
    fn = js.split("function renderMarkdownBlock", 1)[1].split("\nfunction ", 1)[0]
    assert 'el.classList.add("md-block")' in fn
    assert "renderMermaidIn(el)" in fn
    assert "window.renderMarkdownBlock = renderMarkdownBlock" in js


def test_chat_messages_are_md_blocks():
    js = _src(os.path.join("ui", "static", "app.js"))
    # assistant replies are wrapped in their own markdown block
    assert "function mdBlockHtml" in js
    assert "mdBlockHtml(text)" in js


def test_skill_view_uses_markdown_block():
    js = _src(os.path.join("ui", "static", "app.js"))
    assert 'renderMarkdownBlock($("#addons-skill-view-out"), _addonsSkillViewText)' in js


def test_md_block_css_is_shared_and_includes_mermaid():
    css = _src(os.path.join("ui", "static", "style.css"))
    for sel in (
        ".md-block h1",
        ".md-block table",
        ".md-block pre.chat-code",
        ".md-block code",
        ".md-block pre.mermaid",
        ".md-block .hljs-keyword",
    ):
        assert sel in css, f"{sel} missing from shared markdown CSS"
