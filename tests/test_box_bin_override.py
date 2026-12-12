"""Per-box binary override (model llama_bins: {machine: path}): the server binary a model runs on one box.

Pure logic: command building, the agent payload, Cascade's peer binary lookup and the model save keeping a Tune plan.
"""
import rpc_manager
import cascade_tune


WIN = {"name": "winbox", "ip": "192.0.2.12", "os": "windows", "rpc_port": 50052, "llama_bin": "C:\\llama\\bin"}
LIN = {"name": "aibox3", "ip": "192.0.2.13", "os": "linux", "rpc_port": 50052}


def _model(**kw):
    m = {"model_id": "m", "flags": {"ctx-size": 4096}, "base_path": "store://llm-models/x.gguf",
         "llama_bin": "/opt/fork/llama-server"}
    m.update(kw)
    return m


def test_box_bin_reads_the_models_map():
    m = _model(llama_bins={"winbox": " C:\\fork\\llama-server.exe "})
    assert rpc_manager.box_bin(m, WIN) == "C:\\fork\\llama-server.exe"
    assert rpc_manager.box_bin(m, "winbox") == "C:\\fork\\llama-server.exe"
    assert rpc_manager.box_bin(m, LIN) == ""
    assert rpc_manager.box_bin(_model(), WIN) == ""


def test_override_sets_the_server_binary_on_that_box(stub_cfg):
    stub_cfg.update({WIN["name"]: WIN})
    plain = rpc_manager.build_llama_command(_model(), ["winbox"])
    over = rpc_manager.build_llama_command(_model(llama_bins={"winbox": "D:\\fork\\llama-server.exe"}), ["winbox"])
    assert "D:\\fork\\llama-server.exe" not in plain
    assert over.lstrip().startswith("D:\\fork\\llama-server.exe")


def test_no_override_keeps_todays_command(stub_cfg):
    stub_cfg.update({LIN["name"]: LIN})
    other_box = _model(llama_bins={"winbox": "D:\\fork\\llama-server.exe"})
    assert rpc_manager.build_llama_command(other_box, ["aibox3"]) == rpc_manager.build_llama_command(_model(), ["aibox3"])


def test_agent_payload_sends_the_override(stub_cfg):
    stub_cfg.update({WIN["name"]: WIN})
    p = rpc_manager.remote_local_agent_payload(_model(llama_bins={"winbox": "D:\\fork\\llama-server.exe"}), WIN, 51000)
    assert p["llama_bin"] == "D:\\fork\\llama-server.exe"
    assert rpc_manager.remote_local_agent_payload(_model(), WIN, 51000)["llama_bin"] == "C:\\llama\\bin/llama-server.exe"


def test_cascade_peer_binary_tries_the_override_first(monkeypatch):
    import agent_client
    asked = []

    def stat(peer, path, **kw):
        asked.append(path)
        return {"path": path, "exists": path.startswith("D:"), "is_file": path.startswith("D:")}
    monkeypatch.setattr(agent_client, "file_stat", stat)
    m = _model(llama_bin="/opt/c/llama-cascade-server",
               llama_bins={"winbox": "D:\\c\\llama-cascade-server.exe"})
    assert cascade_tune.find_peer_bin(m, WIN) == "D:\\c\\llama-cascade-server.exe"
    assert asked[0] == "D:\\c\\llama-cascade-server.exe"


def test_save_keeps_the_plan_only_while_the_placement_is_unchanged(monkeypatch):
    from routes import models as routes_models
    old = _model(llama_bin="/opt/c/llama-cascade-server", servers=["aibox1", "winbox"],
                 device_order="aibox1-CUDA0,winbox-CUDA0", tensor_split="20,28",
                 cascade_plan={"layout": [[0, 0, 0, 19]]})
    monkeypatch.setattr(routes_models.cfg, "get_model", lambda mid: dict(old))
    same = {k: old[k] for k in ("llama_bin", "servers", "device_order", "tensor_split")}
    data = dict(same)
    routes_models._keep_cascade_plan("m", data)
    assert data["cascade_plan"] == old["cascade_plan"]
    rule = "^blk\\.(20|21)\\.=CPU"
    old["cascade_plan"]["ot_rules"] = [rule]
    flags = {"ctx-size": 65536, "cascade-gpu-layers": "CUDA0=0-19", "cascade-remote": "1=192.0.2.12:51000",
             "override-tensor": f"per_layer_token_embd=CPU,{rule}"}
    for change in ({"device_order": "aibox1-CUDA0"}, {"tensor_split": "24,24"},
                   {"servers": ["aibox1"]}, {"llama_bin": "/opt/llama-server"}):
        data = dict(same, flags=dict(flags), **change)
        routes_models._keep_cascade_plan("m", data)
        assert "cascade_plan" not in data, change
        # the plan's flags go with it; the user's own stay
        assert data["flags"] == {"ctx-size": 65536, "override-tensor": "per_layer_token_embd=CPU"}, change
