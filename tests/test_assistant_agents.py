"""Sub-agents: capacity/context math, registry, tool scoping, UI contract."""
import asyncio
import os
import types

import assistant_agents as aa
from routes import assistant

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _src(rel):
    with open(os.path.join(HERE, rel), encoding="utf-8") as f:
        return f.read()


def test_capacity_and_context_math(monkeypatch):
    monkeypatch.setattr(aa, "_models", lambda: {
        "one": {"flags": {"parallel": 1, "ctx-size": 32768}},
        "two": {"flags": {"parallel": 2, "ctx-size": 32768}},
        "lb": {"model_id": "lb", "load_balance": True, "lb_max_inflight": 5,
               "flags": {"parallel": 5, "ctx-size": 131072},
               "device_order": "m1-CUDA0,m2-CUDA0"},
    })
    assert aa.capacity_for_model("one") == 1
    assert aa.subagent_capacity("one") == 0          # main reserves the only slot
    assert aa.capacity_for_model("two") == 2
    assert aa.subagent_capacity("two") == 1
    # LB to 2 machines x 5 slots = 10 -> 9 sub-agents, 128k/5 per slot
    assert aa.capacity_for_model("lb") == 10
    assert aa.subagent_capacity("lb") == 9
    assert aa.context_per_slot("two") == 16384
    assert aa.context_per_slot("lb") == 131072 // 5
    snap = aa.capacity_snapshot("lb")
    assert snap["context_per_slot"] == 131072 // 5
    assert snap["context_total"] == 131072
    assert snap["parallel"] == 5
    assert snap["replicas"] == 2


def test_registry_spawn_runs_and_reports(monkeypatch):
    monkeypatch.setattr(aa, "_models", lambda: {
        "m": {"flags": {"parallel": 2, "ctx-size": 32768}}})
    aa.purge_owner("owner-test")
    a = aa.create("owner-test", "key", "probe", "m", "do the thing")

    async def runner(agent):
        aa.add_step(agent["id"], "tool_call", "x", "")
        aa.set_result(agent["id"], "report")

    async def run():
        aa.spawn(a, runner)
        await asyncio.wait_for(a["done_event"].wait(), 3)

    asyncio.run(run())
    assert a["status"] == "done"
    assert a["result"] == "report"
    assert aa.list_for("owner-test")[0]["id"] == a["id"]
    aa.purge_owner("owner-test")


def test_subagent_tools_exclude_spawn_but_can_ask():
    c = types.SimpleNamespace(terminal_enabled=False, collection="",
                              embedding_model="", mcp_servers=[])
    ctx = {"terminal_installed": False, "mcp": []}
    main_tools, _ = assistant._assistant_tool_specs(ctx, c)
    sub_tools, _ = assistant._assistant_tool_specs(
        ctx, c, allow_agents=False, for_subagent=True)
    main = {t["function"]["name"] for t in main_tools}
    sub = {t["function"]["name"] for t in sub_tools}
    assert "ask_user" in main and "spawn_agents" in main
    assert "ask_user" in sub and "spawn_agents" not in sub


def test_agents_routes_registered():
    paths = [getattr(r, "path", "") for r in assistant.router.routes]
    assert "/api/assistant/agents" in paths
    assert "/api/assistant/agents/stream" in paths
    assert "/api/assistant/agents/{agent_id}" in paths
    assert "/api/assistant/agents/{agent_id}/cancel" in paths


def test_frontend_agents_ui_contract():
    js = _src(os.path.join("ui", "static", "app.js"))
    for s in ("_asstOpenAgent", "_asstRenderAgents", "_asstLoadAgents",
              "_asstPagerHtml", "_asstWirePager", "_asstFmtTokens",
              "_asstUpdateContextBudget", "_asstPatchAgentCard",
              "/api/assistant/agents/stream", "spawn_agents"):
        assert s in js
    tpl = _src(os.path.join("ui", "templates", "index.html"))
    assert 'id="asst-side-agents"' in tpl
    css = _src(os.path.join("ui", "static", "style.css"))
    assert ".asst-agent-status" in css
    assert ".agent-modal" in css
    assert ".asst-pager" in css
    assert ".asst-agent-ctxbar" in css
    assert ".asst-ctx-budget" in css


def test_variant_capacity_and_context(monkeypatch):
    monkeypatch.setattr(aa, "_models", lambda: {
        "base": {"model_id": "base", "flags": {"parallel": 1, "ctx-size": 8192}},
        "base--fast": {"model_id": "base--fast", "load_balance": True,
                       "lb_max_inflight": 2,
                       "flags": {"parallel": 2, "ctx-size": 131072},
                       "device_order": "m1-CUDA0,m2-CUDA0"},
    })
    assert aa.capacity_for_model("base--fast") == 4
    assert aa.subagent_capacity("base--fast") == 3
    assert aa.context_per_slot("base--fast") == 65536
    assert aa.model_config("base--fast")["load_balance"] is True


def test_lb_catalog_includes_variants(monkeypatch):
    import config_loader as cfg
    import load_balance as lb
    monkeypatch.setattr(cfg, "list_models", lambda: [{
        "model_id": "base",
        "flags": {"parallel": 1, "ctx-size": 8192},
        "variants": [
            {"label": "fast", "load_balance": True,
             "device_order": "m1-CUDA0,m2-CUDA0", "lb_max_inflight": 3,
             "flags": {"parallel": 3}},
            {"label": "plain", "load_balance": False,
             "device_order": "m1-CUDA0"},
        ],
    }])
    lb.invalidate()
    assert lb.replica_keys("base--fast") == ["base--fast__lb-m1",
                                             "base--fast__lb-m2"]
    # LB is opt-in per variant, never inherited
    assert lb.replica_keys("base--plain") == []


def test_variant_in_accepts_lb_fields():
    from routes.models import VariantIn
    v = VariantIn(label="x", load_balance=True, lb_strategy="round_robin",
                  lb_keep_warm=False, lb_max_inflight=4)
    assert v.load_balance is True
    assert v.lb_strategy == "round_robin"
    assert v.lb_keep_warm is False
    assert v.lb_max_inflight == 4


def test_variant_lb_ui_contract():
    tpl = _src(os.path.join("ui", "templates", "index.html"))
    for s in ("v-lb", "v-lb-strategy", "v-lb-max", "v-chip-lb"):
        assert s in tpl
    js = _src(os.path.join("ui", "static", "app.js"))
    assert "load_balance: vLb" in js
    assert "lb_max_inflight: vLb" in js


def test_agent_public_includes_todo_counts(monkeypatch):
    monkeypatch.setattr(aa, "_models", lambda: {
        "m": {"flags": {"parallel": 2, "ctx-size": 32768}}})
    aa.purge_owner("todo-owner")
    a = aa.create("todo-owner", "k", "t", "m", "task")
    aa.set_todos(a["id"], [
        {"content": "a", "status": "completed"},
        {"content": "b", "status": "pending"},
    ])
    summary = aa.list_for("todo-owner")[0]
    assert summary["todo_total"] == 2
    assert summary["todo_done"] == 1
    assert len(aa.detail(a)["todos"]) == 2
    aa.purge_owner("todo-owner")


def test_todo_ui_contract():
    js = _src(os.path.join("ui", "static", "app.js"))
    for s in ("_asstRenderTodos", "_asstLoadTodos", "update_todos",
              "asst-todos", 'if (name === "tasks") _asstLoadTodos();',
              '"/api/assistant/todos?chat_id="',
              'if (cid !== (_asst.chatId || "")) return;'):
        assert s in js
    tpl = _src(os.path.join("ui", "templates", "index.html"))
    assert 'id="asst-todos"' in tpl
    assert 'data-asst-side="tasks"' in tpl
    assert 'id="asst-side-tasks"' in tpl
    assert tpl.count('id="asst-todos"') == 1
    css = _src(os.path.join("ui", "static", "style.css"))
    assert ".asst-todo.completed" in css
    assert ".agent-todos" in css
    assert "#asst-side-tasks .asst-todos" in css


def test_purge_chat_removes_only_that_chats_agents(monkeypatch):
    monkeypatch.setattr(aa, "_models", lambda: {
        "m": {"flags": {"parallel": 2}}})
    aa.purge_owner("purge-owner")
    a = aa.create("purge-owner", "k", "t", "m", "task", parent_chat="chat1")
    b = aa.create("purge-owner", "k", "t2", "m", "task", parent_chat="chat2")
    removed = aa.purge_chat("purge-owner", "chat1")
    assert a["id"] in removed
    assert aa.get(a["id"]) is None
    assert aa.get(b["id"]) is not None
    aa.purge_owner("purge-owner")


def test_agent_parent_chat_in_summary(monkeypatch):
    monkeypatch.setattr(aa, "_models", lambda: {
        "m": {"flags": {"parallel": 2}}})
    aa.purge_owner("chat-owner")
    a = aa.create("chat-owner", "k", "t", "m", "task", parent_chat="c9")
    assert aa.list_for("chat-owner")[0]["parent_chat"] == "c9"
    aa.purge_owner("chat-owner")


def test_chat_scoping_frontend_contract():
    js = _src(os.path.join("ui", "static", "app.js"))
    assert "_asstAgentVisible" in js
    assert "chat_id=" in js
    assert "assistant_agents.purge_chat" in _src(os.path.join("src", "routes", "assistant.py"))


def test_agent_bus_delivers_within_scope(monkeypatch):
    monkeypatch.setattr(aa, "_models", lambda: {"m": {"flags": {"parallel": 4}}})
    aa.purge_owner("bus-owner")
    a = aa.create("bus-owner", "k", "A", "m", "task", parent_chat="chat1")
    b = aa.create("bus-owner", "k", "B", "m", "task", parent_chat="chat1")
    a["run_id"] = b["run_id"] = "run1"
    aa.send_message("bus-owner", "run1", a["id"], b["id"], "use api_v2",
                    from_name="A")
    msgs = aa.drain_messages(b)
    assert len(msgs) == 1 and "api_v2" in msgs[0]["text"]
    # delivered once, and never echoed back to the sender
    assert aa.drain_messages(b) == []
    assert aa.drain_messages(a) == []
    aa.purge_owner("bus-owner")


def test_agent_bus_broadcast_and_orchestrator(monkeypatch):
    monkeypatch.setattr(aa, "_models", lambda: {"m": {"flags": {"parallel": 4}}})
    aa.purge_owner("bus-owner2")
    a = aa.create("bus-owner2", "k", "A", "m", "task", parent_chat="chat2")
    b = aa.create("bus-owner2", "k", "B", "m", "task", parent_chat="chat2")
    a["run_id"] = b["run_id"] = "run2"
    aa.send_message("bus-owner2", "run2", a["id"], "*", "shared contract v1")
    assert aa.drain_messages(b) and aa.drain_orchestrator("bus-owner2", "run2")
    # drain_orchestrator does not replay after delivery
    assert aa.drain_orchestrator("bus-owner2", "run2") == []
    aa.purge_owner("bus-owner2")


def test_agent_bus_rejects_cross_run_and_unknown(monkeypatch):
    monkeypatch.setattr(aa, "_models", lambda: {"m": {"flags": {"parallel": 4}}})
    aa.purge_owner("bus-owner3")
    a = aa.create("bus-owner3", "k", "A", "m", "task", parent_chat="c1")
    b = aa.create("bus-owner3", "k", "B", "m", "task", parent_chat="c2")
    a["run_id"], b["run_id"] = "runA", "runB"
    with __import__("pytest").raises(ValueError):
        aa.send_message("bus-owner3", "runA", a["id"], b["id"], "hi")
    with __import__("pytest").raises(ValueError):
        aa.send_message("bus-owner3", "runA", a["id"], "missing", "hi")
    aa.purge_owner("bus-owner3")


def test_agent_bus_tools_are_offered_to_subagents():
    c = types.SimpleNamespace(collection="", embedding_model="",
                              terminal_enabled=False, mcp_servers=[])
    tools, dispatch = assistant._assistant_tool_specs(
        {"terminal_installed": False, "mcp": []}, c,
        allow_agents=False, for_subagent=True)
    names = {t["function"]["name"] for t in tools}
    assert {"message_agents", "read_agent_messages"} <= names
    assert dispatch["message_agents"]["kind"] == "agent_bus"
    # sub-agents still cannot spawn
    assert "spawn_agents" not in names


def test_subagent_gets_search_but_not_save_memory():
    c = types.SimpleNamespace(terminal_enabled=False, collection="farms",
                              embedding_model="nomic", mcp_servers=[])
    ctx = {"terminal_installed": False, "mcp": []}
    main_tools, _ = assistant._assistant_tool_specs(ctx, c)
    sub_tools, sub_disp = assistant._assistant_tool_specs(
        ctx, c, allow_agents=False, for_subagent=True)
    main = {t["function"]["name"] for t in main_tools}
    sub = {t["function"]["name"] for t in sub_tools}
    assert {"search_memory", "save_memory"} <= main
    assert "search_memory" in sub
    assert "save_memory" not in sub
    assert "save_memory" not in sub_disp


def test_agent_compaction_keeps_tool_turns_whole():
    convo = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "t" * 4000},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c1", "type": "function",
             "function": {"name": "x", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "ok"},
        {"role": "assistant", "content": "done"},
    ]
    out, dropped, _pct = assistant._compact_agent_messages(convo, 1, 90)
    assert out[0]["role"] == "system"
    assert "context compacted" in out[0]["content"]
    for i, m in enumerate(out):
        if m.get("role") == "tool":
            assert i > 0 and out[i - 1].get("role") in ("assistant", "tool")
    assert assistant._compact_agent_messages(convo, 10 ** 9, 90)[1] == []


def test_flush_agent_context_records_episode(monkeypatch):
    import farm_addons
    seen = {}

    class Fake:
        @staticmethod
        def redact(s):
            return s

        @staticmethod
        def remember(owner, **kw):
            seen.update(owner=owner, **kw)

    monkeypatch.setattr(farm_addons, "memory_brain", Fake, raising=False)
    agent = {"id": "a1", "owner": "o", "run_id": "r1", "board_card_id": "c"}
    assistant._flush_agent_context(
        agent, [{"role": "assistant", "content": "hi"}])
    assert seen["kind"] == "episode"
    assert seen["session"] == "run"
    assert seen["scope"] == "run:r1"
    assert seen["owner"] == "o"
    assert "hi" in agent["context_summary"]


def test_flush_agent_context_never_raises(monkeypatch):
    import farm_addons

    class Boom:
        @staticmethod
        def redact(s):
            return s

        @staticmethod
        def remember(*a, **k):
            raise RuntimeError("memory down")

    monkeypatch.setattr(farm_addons, "memory_brain", Boom, raising=False)
    assistant._flush_agent_context(
        {"id": "a", "owner": "o"}, [{"role": "user", "content": "x"}])


def test_agent_transcript_cap():
    aa.purge_owner("cap-test")
    a = aa.create("cap-test", "k", "n", "m", "t")
    for i in range(aa.MAX_AGENT_MESSAGES + 5):
        aa.add_message(a["id"], "user", f"m{i}")
    assert len(a["messages"]) == aa.MAX_AGENT_MESSAGES
    assert a["messages"][-1]["content"] == f"m{aa.MAX_AGENT_MESSAGES + 4}"
    aa.add_message(a["id"], "user", "x" * (aa.MAX_AGENT_CONTENT_CHARS + 10))
    assert a["messages"][-1]["content"].endswith("[truncated]")
    aa.purge_owner("cap-test")


def test_agent_profile_memory_scope_parsing():
    from farm_addons import agents as agent_store
    p = agent_store._profile(
        "roleplay",
        "---\ndescription: Roleplay\nmemory:\n  mode: isolated\n  scope: agent:someone-else\n  collection: stolen\n  obsidian_folder: Elsewhere\n  read: [private:*]\n  write: [private:*]\n---\n\nStay in character.")
    mem = p["memory"]
    assert mem["mode"] == "isolated"
    assert mem["scope"] == "agent:roleplay"
    assert mem["read"] == ["agent:roleplay", "org:*", "team:*"]
    assert mem["write"] == ["agent:roleplay"]
    assert mem["collection"] == "agent-roleplay"
    assert mem["obsidian_folder"] == "Agents/roleplay"


def test_each_capability_off_removes_its_tools():
    c = types.SimpleNamespace(
        collection="farms", embedding_model="nomic", mcp_servers=[],
        terminal_enabled=True, decision_model="dec", skills=None,
        plugin_tools=None, agent_memory={},
        agent_capabilities={k: False for k in (
            "docs", "board", "kanban", "automations", "subagents",
            "memory", "terminal", "mcp", "code", "skills", "machines")})
    ctx = {"terminal_installed": True, "desktop_agent_connected": True,
           "desktop_agent_workspace": "/tmp", "desktop_plugin_tools": [],
           "skills": [{"slug": "s1", "name": "S", "description": "d"}],
           "mcp": [{"namespace": "ns", "status": "connected",
                    "tools": [{"name": "t"}], "instructions": "x"}]}
    tools, dispatch = assistant._assistant_tool_specs(ctx, c)
    names = {t["function"]["name"] for t in tools}
    assert not ({"docs_list", "board_post", "board_create", "contract_set",
                 "spawn_agents", "search_memory", "save_memory",
                 "run_terminal", "read", "write", "skill", "skill_list",
                 "skill_create", "skill_curate", "machine_list"} & names)
    assert "mcp_list_resources" not in names
    assert not any(n.startswith("mcp__") for n in names)
    # Universal tools stay available.
    assert {"update_todos", "ask_user", "read_tool_output"} <= names
