"""HTTP-level tests for the Kanban board API."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import assistant_board
import features
import routes.assistant
import routes.assistant_board as api


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(features, "assistant_enabled", lambda: True)
    owner = {"v": "owner-a"}

    def fake_ctx(request):
        return owner["v"], "", "tester"

    monkeypatch.setattr(api, "_ctx", fake_ctx)
    app = FastAPI()
    app.include_router(api.router)
    with TestClient(app) as c:
        c.owner = owner  # type: ignore[attr-defined]
        yield c


def _mk(client, **kw):
    body = {"chat_id": "chat1", "title": "Card", "body": "do it",
            "status": "ready"}
    body.update(kw)
    return assistant_board.create_card(
        client.owner["v"], body.pop("chat_id"), body.pop("title"),
        body.pop("body"), **body)


def test_manual_card_creation_is_disabled(client):
    r = client.post("/api/assistant/board/cards",
                    json={"title": "nope", "chat_id": "chat1"})
    assert r.status_code in (404, 405)


def test_create_list_patch_delete(client):
    card = _mk(client)
    r = client.get("/api/assistant/board", params={"chat_id": "chat1"})
    assert r.status_code == 200
    assert any(c["id"] == card["id"] for c in r.json()["cards"])
    r = client.patch(f"/api/assistant/board/cards/{card['id']}",
                     json={"title": "Renamed", "priority": 3})
    assert r.status_code == 200 and r.json()["card"]["title"] == "Renamed"
    r = client.delete(f"/api/assistant/board/cards/{card['id']}")
    assert r.status_code == 200
    r = client.get("/api/assistant/board", params={"chat_id": "chat1"})
    assert all(c["id"] != card["id"] for c in r.json()["cards"])


def test_claim_complete_flow(client):
    card = _mk(client)
    r = client.post(f"/api/assistant/board/cards/{card['id']}/claim",
                    json={"agent_id": "a1"})
    assert r.status_code == 200 and r.json()["card"]["status"] == "in_progress"
    r = client.post(f"/api/assistant/board/cards/{card['id']}/heartbeat",
                    json={"agent_id": "a1"})
    assert r.status_code == 200
    r = client.post(f"/api/assistant/board/cards/{card['id']}/complete",
                    json={"agent_id": "a1", "summary": "done"})
    assert r.status_code == 200 and r.json()["card"]["status"] == "done"
    r = client.get("/api/assistant/board/activity", params={"chat_id": "chat1"})
    assert r.status_code == 200 and r.json()["activity"]


def test_dispatch_spawns_and_claims(client, monkeypatch):
    card = _mk(client)

    async def fake_spawn(card_, request, model=""):
        assistant_board.claim_card("owner-a", card_["id"], agent_id="agent-x")
        return "agent-x"

    monkeypatch.setattr(routes.assistant, "_board_spawn_for_request", fake_spawn)
    r = client.post(f"/api/assistant/board/cards/{card['id']}/dispatch",
                    json={"model": "m1"})
    assert r.status_code == 200, r.text
    assert r.json()["card"]["assignee_agent_id"] == "agent-x"


def test_dispatch_no_capacity(client, monkeypatch):
    card = _mk(client)

    async def fake_spawn(card_, request, model=""):
        raise RuntimeError("no spare sub-agent slots for m1")

    monkeypatch.setattr(routes.assistant, "_board_spawn_for_request", fake_spawn)
    r = client.post(f"/api/assistant/board/cards/{card['id']}/dispatch",
                    json={"model": "m1"})
    assert r.status_code == 409


def test_decompose_and_dependencies(client):
    card = _mk(client, title="Big", body="# A\na\n\n# B\nb\n\n# C\nc")
    r = client.post(f"/api/assistant/board/cards/{card['id']}/decompose",
                    json={"mode": "parallel"})
    assert r.status_code == 200, r.text
    assert len(r.json()["children"]) >= 2
    a = _mk(client, title="A")
    b = _mk(client, title="B", depends_on=[a["id"]], status="backlog")
    r = client.post(f"/api/assistant/board/cards/{a['id']}/claim",
                    json={"agent_id": "x"})
    assert r.status_code == 200
    r = client.post(f"/api/assistant/board/cards/{a['id']}/complete",
                    json={"agent_id": "x", "summary": "ok"})
    assert r.status_code == 200
    r = client.get("/api/assistant/board", params={"chat_id": "chat1"})
    cards = {c["id"]: c for c in r.json()["cards"]}
    assert cards[b["id"]]["status"] == "ready"


def test_owner_isolation(client):
    _mk(client)
    client.owner["v"] = "owner-b"
    r = client.get("/api/assistant/board", params={"chat_id": "chat1"})
    assert r.status_code == 200 and r.json()["cards"] == []


def test_models_endpoint(client):
    r = client.get("/api/assistant/board/models")
    assert r.status_code == 200
    assert isinstance(r.json().get("models"), list)


def test_settings_auto_dispatch(client):
    r = client.get("/api/assistant/board/settings", params={"chat_id": "chat1"})
    assert r.status_code == 200
    r = client.post("/api/assistant/board/settings",
                    json={"chat_id": "chat1", "auto_dispatch": True})
    assert r.status_code == 200 and r.json()["settings"]["auto_dispatch"] is True
    r = client.get("/api/assistant/board", params={"chat_id": "chat1"})
    assert r.json()["settings"]["auto_dispatch"] is True


def test_boards_crud_select_and_isolation(client):
    owner = client.owner["v"]
    r = client.get("/api/assistant/board/boards")
    assert r.status_code == 200
    d = r.json()
    assert d["current"] == "default" and len(d["boards"]) == 1

    r = client.post("/api/assistant/board/boards", json={"name": "Work"})
    assert r.status_code == 200
    work = r.json()["board"]
    r = client.patch(f"/api/assistant/board/boards/{work['id']}",
                     json={"name": "Work 2"})
    assert r.status_code == 200 and r.json()["board"]["name"] == "Work 2"
    r = client.post(f"/api/assistant/board/boards/{work['id']}/select")
    assert r.status_code == 200
    assert client.get("/api/assistant/board/boards").json()["current"] == work["id"]

    a = assistant_board.create_card(owner, "default", "Main card")
    bb = assistant_board.create_card(owner, work["id"], "Work card")
    r = client.get("/api/assistant/board", params={"board_id": "default"})
    ids = [c["id"] for c in r.json()["cards"]]
    assert a["id"] in ids and bb["id"] not in ids
    r = client.get("/api/assistant/board", params={"board_id": work["id"]})
    ids = [c["id"] for c in r.json()["cards"]]
    assert bb["id"] in ids and a["id"] not in ids

    r = client.get("/api/assistant/board/settings", params={"board_id": work["id"]})
    assert r.status_code == 200
    r = client.post("/api/assistant/board/settings",
                    json={"board_id": work["id"], "auto_dispatch": True})
    assert r.status_code == 200 and r.json()["settings"]["auto_dispatch"] is True
    assert client.get("/api/assistant/board/settings",
                      params={"board_id": work["id"]}).json()["settings"][
                          "auto_dispatch"] is True
    client.post("/api/assistant/board/settings",
                json={"board_id": "default", "auto_dispatch": False})
    assert client.get("/api/assistant/board/settings",
                      params={"board_id": "default"}).json()["settings"][
                          "auto_dispatch"] is False

    r = client.delete(f"/api/assistant/board/boards/{work['id']}")
    assert r.status_code == 200
    assert assistant_board.get_card(owner, bb["id"]) == {}
    assert client.get("/api/assistant/board/boards").json()["current"] == "default"


def test_boards_are_owner_scoped(client):
    client.post("/api/assistant/board/boards", json={"name": "Mine"})
    client.owner["v"] = "owner-b"
    r = client.get("/api/assistant/board/boards")
    assert [b["name"] for b in r.json()["boards"]] == ["Main"]


def test_close_board_deletes_main_and_enters_no_board_state(client):
    client.owner["v"] = "owner-close"
    owner = client.owner["v"]
    client.get("/api/assistant/board/boards")
    main_card = assistant_board.create_card(owner, "default", "Main card")
    r = client.post("/api/assistant/board/boards", json={"name": "Work"})
    work = r.json()["board"]
    work_card = assistant_board.create_card(owner, work["id"], "Work card")

    r = client.post("/api/assistant/board/boards/default/close")
    assert r.status_code == 200
    assert r.json()["deleted"] is True and r.json()["cleared"] is False
    assert assistant_board.get_card(owner, main_card["id"]) == {}
    kept = assistant_board.get_card(owner, work_card["id"])
    assert kept["id"] == work_card["id"] and kept["chat_id"] == work["id"]
    boards = client.get("/api/assistant/board/boards").json()
    assert all(b["id"] != "default" for b in boards["boards"])
    assert boards["current"] == work["id"]
    # the deleted board's activity/history is gone
    assert assistant_board.list_activity(owner, "default") == []

    r = client.post(f"/api/assistant/board/boards/{work['id']}/close")
    assert r.status_code == 200
    assert r.json()["deleted"] is True and r.json()["cleared"] is False
    assert assistant_board.get_card(owner, work_card["id"]) == {}
    boards = client.get("/api/assistant/board/boards").json()
    assert boards["boards"] == [] and boards["current"] == ""

    # creating a board after the explicit no-board state works
    r = client.post("/api/assistant/board/boards", json={"name": "Fresh"})
    assert r.status_code == 200
    boards = client.get("/api/assistant/board/boards").json()
    assert [b["name"] for b in boards["boards"]] == ["Fresh"]


def test_card_workspace_comments_attachments(client):
    owner = client.owner["v"]
    card = assistant_board.create_card(owner, "chat1", "Rich card")
    r = client.patch(f"/api/assistant/board/cards/{card['id']}",
                     json={"workspace_type": "dir", "workspace_path": "/tmp/x"})
    assert r.status_code == 200
    assert r.json()["card"]["workspace_type"] == "dir"

    r = client.post(f"/api/assistant/board/cards/{card['id']}/comments",
                    json={"body": "hello **card**"})
    assert r.status_code == 200 and r.json()["comment"]["body"].startswith("hello")
    cid = r.json()["comment"]["id"]
    r = client.get(f"/api/assistant/board/cards/{card['id']}")
    assert r.json()["card"]["workspace_path"] == "/tmp/x"
    assert r.json()["comments"][0]["id"] == cid

    r = client.post(f"/api/assistant/board/cards/{card['id']}/attachments",
                    files={"file": ("note.txt", b"artifact body", "text/plain")})
    assert r.status_code == 200
    aid = r.json()["attachment"]["id"]
    r = client.get(f"/api/assistant/board/attachments/{aid}")
    assert r.status_code == 200 and r.content == b"artifact body"
    r = client.delete(f"/api/assistant/board/attachments/{aid}")
    assert r.status_code == 200
    assert client.get(f"/api/assistant/board/attachments/{aid}").status_code == 404
    assert client.delete(f"/api/assistant/board/comments/{cid}").status_code == 200


def test_bulk_delete_cards_and_children(client):
    a = _mk(client, title="Bulk A")
    b = _mk(client, title="Bulk B")
    child = _mk(client, title="Bulk child", parent_id=a["id"])
    r = client.post("/api/assistant/board/cards/bulk-delete",
                    json={"ids": [a["id"], b["id"]]})
    assert r.status_code == 200
    body = r.json()
    assert set(body["deleted"]) == {a["id"], b["id"]}
    owner = client.owner["v"]
    assert assistant_board.get_card(owner, a["id"]) == {}
    assert assistant_board.get_card(owner, b["id"]) == {}
    assert assistant_board.get_card(owner, child["id"]) == {}
    assert client.post("/api/assistant/board/cards/bulk-delete",
                       json={"ids": []}).status_code == 400


def test_bulk_delete_boards(client):
    owner = client.owner["v"]
    a = assistant_board.create_board(owner, "Bulk A")["id"]
    b = assistant_board.create_board(owner, "Bulk B")["id"]
    r = client.post("/api/assistant/board/boards/bulk-delete",
                    json={"ids": [a, b]})
    assert r.status_code == 200
    assert set(r.json()["deleted"]) == {a, b}
    ids = {x["id"] for x in assistant_board.list_boards(owner)}
    assert not ({a, b} & ids)
    assert client.post("/api/assistant/board/boards/bulk-delete",
                       json={"ids": []}).status_code == 400
