"""Regression tests for the code-scanning fixes: error text, XSS, path escapes."""
import os

import pytest
from fastapi import HTTPException

import assistant_board as board
import public_errors


def test_public_error_hides_detail_and_keeps_hint(capsys):
    try:
        raise ConnectionError("connect to 10.1.2.3:8080 failed, see /etc/secret")
    except ConnectionError as e:
        msg = public_errors.public_error(e, "upstream call failed")
    assert msg.startswith("upstream call failed: could not connect (log id ")
    assert "10.1.2.3" not in msg and "/etc" not in msg
    ref = msg.rsplit("log id ", 1)[1].rstrip(")")
    logged = capsys.readouterr().err
    assert f"[error {ref}]" in logged and "10.1.2.3" in logged  # full detail goes to the log


def test_public_error_context_hint_feeds_friendly_chat_message():
    from routes.assistant import _model_failure_text
    err = ValueError("request (40000 tokens) exceeds the available context size (32768)")
    text = _model_failure_text(public_errors.public_error(err, "model call failed"), "m")
    assert text.startswith("Prompt too large for m.")


def test_board_attachment_card_id_cannot_escape(tmp_path, monkeypatch):
    monkeypatch.setattr(board, "_attachments_root", lambda: str(tmp_path / "att"))
    for bad in ("../../outside", "..", ""):
        with pytest.raises(board.BoardError):
            board.add_attachment("o", bad, "x.txt", b"data")
    assert not (tmp_path / "outside").exists()


def test_companion_pair_page_never_echoes_unknown_code():
    import asyncio

    from routes import assistant
    evil = '</script><script>alert(1)</script>'
    html = asyncio.run(assistant.companion_pair_page(evil)).body.decode()
    assert "alert(1)" not in html and "</script><script>" not in html
    assistant._PAIR_CODES["abc<def"] = {"pin": "12</script>"}
    try:
        html = asyncio.run(assistant.companion_pair_page("abc<def")).body.decode()
        assert "abc\\u003cdef" in html and "12\\u003c/script\\u003e" in html
    finally:
        assistant._PAIR_CODES.pop("abc<def", None)


def test_swap_preview_only_takes_saved_config_paths(monkeypatch):
    from routes import swap
    monkeypatch.setattr(swap.swap_manager, "load_settings", lambda: {"config_path": "/saved/config.yaml"})
    monkeypatch.setattr(swap.cfg.machines, "all", lambda: [{"name": "m", "swap_config_path": "/m/own.yaml"}])
    assert swap._saved_config_path(None) is None
    assert swap._saved_config_path(" /saved/config.yaml ") == "/saved/config.yaml"
    assert swap._saved_config_path("/m/own.yaml") == "/m/own.yaml"
    with pytest.raises(HTTPException) as ei:
        swap._saved_config_path("/etc/llama-swap.yaml")
    assert ei.value.status_code == 400


def test_skill_zip_entry_cannot_escape(tmp_path):
    import io
    import zipfile

    from farm_addons import skills
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("../evil.txt", "x")
    with zipfile.ZipFile(io.BytesIO(buf.getvalue())) as zf, pytest.raises(ValueError):
        skills._safe_extract(zf, str(tmp_path / "dest"))
    assert not os.path.exists(tmp_path / "evil.txt")
