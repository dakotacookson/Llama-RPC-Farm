"""Assistant motion: chat list enter/leave + smoother streaming.

Chat items animate in when created; deletion is local-first so the card and
active chat clear immediately while the server delete runs in the background.
Streaming uses one persistent answer block with RAF-coalesced updates so the
thinking→answer transition and streaming pulse are not reset on every token.

No JS harness, so pin the greppable contracts.
"""
import os

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _src(rel):
    with open(os.path.join(HERE, rel), encoding="utf-8") as f:
        return f.read()


def test_chat_list_animates_in_and_local_first_delete():
    js = _src(os.path.join("ui", "static", "app.js"))
    assert "function _asstAnimateChatOut" in js
    assert "_asst.deletedChatIds.add(cid)" in js
    assert "_asst.chatList = (_asst.chatList || []).filter(c => c.id !== cid)" in js
    assert "asst-chat-item-enter" in js
    assert "_asstKnownChatIds" in js
    css = _src(os.path.join("ui", "static", "style.css"))
    assert ".asst-chat-item-enter" in css
    assert ".asst-chat-item-leave" in css
    assert "@keyframes asstChatIn" in css
    assert "@keyframes asstChatOut" in css


def test_streaming_uses_persistent_block_and_raf():
    js = _src(os.path.join("ui", "static", "app.js"))
    assert "const ensureSkel" in js
    assert "requestAnimationFrame(doRender)" in js
    assert "cancelAnimationFrame(renderRaf)" in js
    assert "asst-streaming" in js
    assert "asst-answer-in" in js
    assert "asst-thinking-host" in js


def test_streaming_and_chat_animation_css():
    css = _src(os.path.join("ui", "static", "style.css"))
    assert ".md-block.asst-streaming" in css
    assert "@keyframes asstStreamPulse" in css
    assert "@keyframes asstAnswerIn" in css
    # reduced-motion users get no motion
    assert ".asst-chat-item-enter, .asst-chat-item-leave" in css
