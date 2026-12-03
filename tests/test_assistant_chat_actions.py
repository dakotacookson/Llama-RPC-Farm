"""Assistant chat-history actions must not be gated on native confirm().

Firefox's "prevent this page from creating additional dialogs" checkbox makes
window.confirm() return false forever until reload, silently disabling every
confirm-gated button. The chat delete (button + per-row X) and clear actions
are intentionally immediate: a click performs the action.

No JS harness, so pin the greppable contract in app.js.
"""
import os

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _fn(js, name):
    body = js.split(f"async function {name}", 1)[1]
    return body.split("\nasync function ", 1)[0].split("\nfunction ", 1)[0]


def test_chat_delete_is_immediate():
    js = open(os.path.join(HERE, "ui", "static", "app.js"), encoding="utf-8").read()
    body = _fn(js, "_asstDeleteChat")
    assert "confirm(" not in body, "chat delete must not wait on native confirm()"
    assert "/api/assistant/chats/" in body
    assert '"DELETE"' in body


def test_chat_clear_is_immediate():
    js = open(os.path.join(HERE, "ui", "static", "app.js"), encoding="utf-8").read()
    body = _fn(js, "_asstClearChat")
    assert "confirm(" not in body, "chat clear must not wait on native confirm()"
    assert "/clear" in body


def test_first_message_save_does_not_clear_history():
    js = open(os.path.join(HERE, "ui", "static", "app.js"), encoding="utf-8").read()
    body = _fn(js, "_asstSaveHistory")
    assert "_asstNewChat" not in body, "saving must not clear the message being sent"
    assert '"/api/assistant/chats"' in body
