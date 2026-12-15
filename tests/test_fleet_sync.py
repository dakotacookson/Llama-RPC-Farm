"""The farm and the peer agents in sync: every llama server a peer runs is either one llama-swap
manages or is reported as running outside it; launches of saved configs go through llama-swap."""
import pytest

import fleet_sync

M3 = {"name": "box-b", "ip": "192.0.2.36", "os": "linux"}
M2 = {"name": "box-c", "ip": "192.0.2.28", "os": "linux"}


@pytest.fixture
def farm(monkeypatch, tmp_path):
    conf = tmp_path / "config.yaml"
    conf.write_text("models:\n"
                    "  m--alt:\n    proxy: http://192.0.2.36:52456\n"
                    "  laya:\n    proxy: http://192.0.2.28:52100\n"
                    "  local-one:\n    cmd: x\n", encoding="utf-8")
    state = {"running": {"m--alt"}, "lists": {"box-b": [], "box-c": []}, "stopped": []}
    monkeypatch.setattr(fleet_sync.swap_manager, "status", lambda: {"running": True})
    monkeypatch.setattr(fleet_sync.swap_manager, "load_settings", lambda: {"config_path": str(conf)})
    monkeypatch.setattr(fleet_sync, "_swap_running", lambda st: set(state["running"]))
    monkeypatch.setattr(fleet_sync, "_peers", lambda: [M3, M2])
    monkeypatch.setattr(fleet_sync.cfg.machines, "require", lambda n: {"box-b": M3, "box-c": M2}[n])

    def llama_list(m, timeout=3.0):
        v = state["lists"][m["name"]]
        if isinstance(v, Exception):
            raise v
        return v
    monkeypatch.setattr(fleet_sync.agent_client, "llama_list", llama_list)
    monkeypatch.setattr(fleet_sync.agent_client, "llama_stop",
                        lambda m, port, **k: state["stopped"].append((m["name"], port)) or {"killed": True})
    fleet_sync._CACHE.update(ts=0.0, data=None)
    return state


def test_a_server_on_an_old_port_is_reported_unmanaged(farm):
    farm["lists"]["box-b"] = [
        {"pid": 1, "port": 52456, "cmd": "/b/llama-cascade-server -m /m/Qwen.gguf"},
        {"pid": 2, "port": 52459, "cmd": "/b/llama-cascade-server -m /m/Qwen.gguf"},
    ]
    inv = fleet_sync.inventory(fresh=True)
    assert [(s["port"], s["managed"]) for s in inv["servers"]] == [(52456, True), (52459, False)]
    u = inv["unmanaged"][0]
    assert u["machine"] == "box-b" and u["swap_key"] is None and u["model_file"] == "Qwen.gguf"


def test_a_configured_server_llama_swap_does_not_run_is_unmanaged(farm):
    farm["lists"]["box-c"] = [{"pid": 3, "port": 52100, "cmd": "llama-server -m /m/laya.gguf"}]
    inv = fleet_sync.inventory(fresh=True)
    assert inv["unmanaged"][0]["swap_key"] == "laya"


def test_an_unreachable_agent_is_listed_not_guessed(farm):
    farm["lists"]["box-c"] = OSError("timed out")
    inv = fleet_sync.inventory(fresh=True)
    assert inv["unreachable"] == ["box-c"] and inv["unmanaged"] == []


def test_unreadable_llama_swap_flags_nothing(farm, monkeypatch):
    monkeypatch.setattr(fleet_sync, "_swap_running", lambda st: None)
    farm["lists"]["box-b"] = [{"pid": 2, "port": 52459, "cmd": "x -m /m/a.gguf"}]
    assert fleet_sync.inventory(fresh=True)["unmanaged"] == []


def test_stop_only_touches_an_unmanaged_server(farm):
    farm["lists"]["box-b"] = [{"pid": 1, "port": 52456, "cmd": "x -m /a"},
                               {"pid": 2, "port": 52459, "cmd": "x -m /a"}]
    with pytest.raises(ValueError):
        fleet_sync.stop_unmanaged("box-b", 52456)        # llama-swap owns it
    fleet_sync.stop_unmanaged("box-b", 52459)
    assert farm["stopped"] == [("box-b", 52459)]


# ---------------- Launch of a saved config goes through llama-swap ----------------

def test_launch_of_a_saved_config_is_handed_to_llama_swap(monkeypatch, tmp_path):
    from routes import launch as launch_routes
    from types import SimpleNamespace
    conf = tmp_path / "config.yaml"
    conf.write_text("models:\n  m--alt:\n    proxy: http://192.0.2.36:52456\n", encoding="utf-8")
    sm = launch_routes.swap_manager
    monkeypatch.setattr(sm, "resolve_deployment", lambda mid, v=None: ({"servers": ["box-b"]}, "m", "alt"))
    monkeypatch.setattr(sm, "deployment_swap_key", lambda mid, v=None: "m--alt")
    monkeypatch.setattr(sm, "deployment_launch_mode", lambda mid, v=None: {"mode": "local", "box": "box-b"})
    monkeypatch.setattr(sm, "load_settings", lambda: {"config_path": str(conf), "host_name": "box-a"})
    monkeypatch.setattr(sm, "status", lambda: {"running": True})
    req = lambda **kw: SimpleNamespace(**{"model_id": "m", "variant": "alt", "servers": ["box-b"],
                                         "mode": "auto", **kw})
    assert launch_routes._swap_owned_key(req(), "local", "box-b") == "m--alt"
    # ad-hoc hardware, another run-on box, or another mode: a live launch
    assert launch_routes._swap_owned_key(req(servers=["box-b", "box-a"]), "local", "box-b") is None
    assert launch_routes._swap_owned_key(req(), "local", "box-a") is None
    assert launch_routes._swap_owned_key(req(), "rpc", None) is None
    # llama-swap down: nothing to hand to
    monkeypatch.setattr(sm, "status", lambda: {"running": False})
    assert launch_routes._swap_owned_key(req(), "local", "box-b") is None


def test_a_model_id_cannot_reach_outside_the_models_folder():
    import config_loader
    for bad in ("../settings", "..", "a/b", "a\\b", ""):
        assert config_loader.get_model(bad) is None
        assert config_loader.delete_model(bad) is False


def test_an_admin_with_a_scoped_model_list_sees_unmanaged_servers(monkeypatch):
    import access
    from routes import swap as swap_routes
    import fleet_sync as fs
    monkeypatch.setattr(fs, "inventory", lambda **k: {"unmanaged": [{"machine": "box-b", "port": 1}]})
    monkeypatch.setattr(access, "gate_open", lambda: False)
    monkeypatch.setattr(access, "admin_sees_everything", lambda: False)
    for rec, n in (({"name": "a", "admin": True, "models": {"x"}}, 1), ({"name": "u", "models": {"x"}}, 0)):
        tok = access._raw_key_record.set(rec)
        try:
            assert len(swap_routes._unmanaged_for_caller()) == n
        finally:
            access._raw_key_record.reset(tok)


def test_store_roots_for_a_machine_come_from_settings(monkeypatch):
    import model_sync
    monkeypatch.setattr(model_sync.path_resolver, "_load_stores", lambda: {
        "llm-models": {"linux": "/mnt/nas/llm-models", "windows": "\\\\nas\\models"},
        "other": {"linux": "/srv/models"}})
    monkeypatch.setattr(model_sync, "effective_model_dir", lambda m, s=None: "")
    assert model_sync.store_roots_for({"name": "box-b", "os": "linux"}) == ["/mnt/nas/llm-models", "/srv/models"]
    assert model_sync.store_roots_for({"name": "box-d", "os": "windows"}) == ["\\\\nas\\models"]


def test_an_agent_refusing_a_store_path_is_sent_the_store_and_asked_again(monkeypatch):
    import agent_client
    import model_sync
    sent, calls = [], []
    monkeypatch.setattr(model_sync, "store_roots_for", lambda m, s=None: ["/mnt/nas/llm-models"])
    monkeypatch.setattr(agent_client, "set_store_roots", lambda m, roots, timeout=8.0: sent.append(roots))

    def request(m, method, path, body=None, timeout=6.0, **k):
        calls.append(path)
        if not sent:
            raise agent_client.AgentError('agent HTTP 400: {"error":"path outside allowed roots"}')
        return {"is_file": True}
    monkeypatch.setattr(agent_client, "_request", request)
    assert agent_client.file_stat({"name": "box-b"}, "/mnt/nas/llm-models/m/x.gguf") == {"is_file": True}
    assert sent == [["/mnt/nas/llm-models"]] and len(calls) == 2


def test_the_swap_plan_includes_configs_the_caller_cannot_see(monkeypatch):
    """llama-swap's config is farm-wide: a push from a key scoped to some models keeps every other model's routes"""
    import access
    import swap_manager
    seen = {}

    def plan(config_path=None, host_name=None):
        seen["allow"] = access._view_allow.get()
        seen["restricted"] = access._restricted.get()
        return {"ok": True}
    monkeypatch.setattr(swap_manager, "_launch_plan_all", plan)
    t1 = access._view_allow.set({"only-this"})
    t2 = access._restricted.set(True)
    try:
        swap_manager.launch_plan()
    finally:
        access._view_allow.reset(t1)
        access._restricted.reset(t2)
    assert seen["allow"] == access._view_allow.get() and seen["restricted"] == access._restricted.get()
