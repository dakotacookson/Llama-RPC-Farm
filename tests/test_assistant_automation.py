def test_automation_cron_lifecycle(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_ADDONS_CONFIG_DIR", str(tmp_path))
    import assistant_automation as a
    j = a.save_job("owner-a", {
        "name": "nightly", "cron": "0 3 * * *", "target": "sandbox",
        "command": "echo ok", "timeout": 30,
    })
    assert j["name"] == "nightly"
    assert j["next_run"] > 0
    assert [x["id"] for x in a.list_jobs("owner-a")] == [j["id"]]
    assert a.list_jobs("owner-b") == []
    assert a.delete_job("owner-b", j["id"]) is False
    assert a.delete_job("owner-a", j["id"]) is True
