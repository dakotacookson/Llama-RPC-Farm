def test_notifications_are_owner_scoped_and_deletable(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_ADDONS_CONFIG_DIR", str(tmp_path))
    import assistant_notifications as n
    a = n.add("alice", {"name": "A", "summary": "hello"})
    b = n.add("bob", {"name": "B", "summary": "world"})
    assert a["id"]
    assert [x["name"] for x in n.list_for("alice")] == ["A"]
    assert [x["name"] for x in n.list_for("bob")] == ["B"]
    assert n.remove("bob", a["id"]) is False
    assert n.remove("alice", a["id"]) is True
    assert n.list_for("alice") == []
    n.clear("bob")
    assert n.list_for("bob") == []
