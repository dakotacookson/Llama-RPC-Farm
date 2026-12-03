import os
import sys

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import routes.assistant as assistant


def test_session_search_finds_message_text(monkeypatch, tmp_path):
    monkeypatch.setattr(assistant, "_history_path",
                        lambda owner: str(tmp_path / (owner + ".json")))
    owner = "o"
    data = {"active_chat": "c1", "conversations": [{
        "id": "c1", "title": "Deploy notes", "updated": 2,
        "messages": [{"role": "user", "content": "remember the blue deployment window"}],
    }]}
    assistant._write_store(owner, data, "")
    hits = assistant._search_sessions(owner, "", "blue deployment")
    assert hits and hits[0]["chat_id"] == "c1"
    assert "blue" in hits[0]["matches"][0]["text"].lower()
