"""/api/swap-groups/coverage: models outside every serve group and dead
members, shown to admin / unrestricted identities only."""
import asyncio
import types

import access
from routes import machines

MODELS = [
    {"model_id": "mine", "servers": ["aibox1"]},
    {"model_id": "loose", "servers": ["aibox1"]},
    {"model_id": "dad", "servers": ["aibox1"],
     "variants": [{"label": "DAD", "servers": ["aibox3"]}]},
    {"model_id": "lb", "servers": ["aibox1", "aibox2"], "load_balance": True},
]
GROUPS = [{"name": "box1", "members": ["mine", "dad", "gone-model"], "engine": "llama_cpp"}]


def _run(monkeypatch, *, admin, unrestricted):
    monkeypatch.setattr(machines, "cfg", types.SimpleNamespace(
        list_models=lambda: MODELS, swap_groups=types.SimpleNamespace(all=lambda: GROUPS)))
    monkeypatch.setattr(machines, "_engine_groups", lambda c: c.all())
    monkeypatch.setattr(access, "gate_open", lambda: unrestricted)
    monkeypatch.setattr(access, "view_allow", lambda: None if unrestricted else {"mine"})
    monkeypatch.setattr(access, "is_admin", lambda _r=None: admin)
    return asyncio.run(machines.swap_groups_coverage())


def test_admin_sees_ungrouped_and_missing(monkeypatch):
    out = _run(monkeypatch, admin=True, unrestricted=False)
    assert out["ungrouped"] == [
        {"model": "dad--DAD", "servers": ["aibox3"], "auto_group": "auto: aibox3"},
        {"model": "loose", "servers": ["aibox1"], "auto_group": "auto: aibox1"}]
    assert out["missing_members"] == [{"group": "box1", "member": "gone-model"}]


def test_unrestricted_console_sees_it(monkeypatch):
    out = _run(monkeypatch, admin=False, unrestricted=True)
    assert out["ungrouped"] and out["missing_members"]


def test_restricted_user_sees_nothing(monkeypatch):
    assert _run(monkeypatch, admin=False, unrestricted=False) == {
        "ungrouped": [], "missing_members": []}
