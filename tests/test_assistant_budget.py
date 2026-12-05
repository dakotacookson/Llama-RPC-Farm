"""Daily token ledger and the sub-agent spawn gate."""
import asyncio

import assistant_agents as aa
import assistant_budget as bud


def test_budget_ledger_and_limit(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    assert bud.allows("o") is True
    bud.set_limit("o", 100)
    bud.record("o", prompt=40, completion=10)
    usage = bud.usage("o")
    assert usage["used"] == 50 and usage["limit"] == 100
    assert bud.allows("o", 50) is True
    assert bud.allows("o", 51) is False
    bud.record("o", prompt=100, completion=0)
    assert bud.allows("o") is False


def test_agent_spawn_blocked_by_budget(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    bud.set_limit("bo", 10)
    bud.record("bo", prompt=11)
    monkeypatch.setattr(aa, "subagent_capacity", lambda model: 1)
    aa.purge_owner("bo")
    agent = aa.create("bo", "k", "n", "m", "t")

    async def runner(ag):
        aa.set_result(ag["id"], "ran")

    async def run():
        aa.spawn(agent, runner)
        await asyncio.wait_for(agent["done_event"].wait(), 3)

    asyncio.run(run())
    assert agent["status"] == "error"
    assert "budget" in (agent.get("error") or "")
    aa.purge_owner("bo")


def test_agent_finish_records_usage(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    monkeypatch.setattr(aa, "subagent_capacity", lambda model: 1)
    aa.purge_owner("bu")
    agent = aa.create("bu", "k", "n", "m", "t")

    async def runner(ag):
        aa.add_message(ag["id"], "assistant", "x" * 400)
        aa.set_result(ag["id"], "done")

    async def run():
        aa.spawn(agent, runner)
        await asyncio.wait_for(agent["done_event"].wait(), 3)

    asyncio.run(run())
    assert bud.usage("bu")["used"] > 0
    aa.purge_owner("bu")


def test_per_model_budget(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_MEMORY_DIR", str(tmp_path / "mem"))
    bud.set_limit("o", 100)
    bud.set_limit("o", 40, model="a")
    bud.record("o", prompt=30, completion=0, model="a")
    bud.record("o", prompt=20, completion=0, model="b")
    usage = bud.usage("o")
    assert usage["models"]["a"]["used"] == 30
    assert usage["models"]["b"]["used"] == 20
    assert bud.allows("o", 5, model="a") is True
    assert bud.allows("o", 15, model="a") is False
    assert bud.allows("o", 15, model="b") is True
    assert bud.allows("o", 60, model="b") is False
