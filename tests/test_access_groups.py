import os
import sys

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import yaml

import access


def _settings(tmp_path, data):
    p = tmp_path / "settings.yaml"
    p.write_text(yaml.safe_dump(data), encoding="utf-8")
    return str(p)


def test_group_grants_merge_without_narrowing_unrestricted_key(tmp_path, monkeypatch):
    path = _settings(tmp_path, {
        "access_groups": {
            "family": {"name": "Family", "skills": ["deep-research"],
                       "agents": ["qe"],
                       "prompts": ["code-review"], "plugins": ["demo"]},
            "dev": {"prompts": ["release-notes"], "models": ["qwen"]},
        },
        "access_keys": {
            "sk-open": {"name": "Open", "groups": ["family"]},
            "sk-scoped": {"name": "Scoped", "models": ["qwen"],
                          "groups": ["dev"]},
        },
    })
    monkeypatch.setenv("FARM_SETTINGS_FILE", path)
    keys = access.access_keys()
    assert keys["sk-open"]["models"] == set()
    assert keys["sk-open"]["skills"] == {"deep-research"}
    assert keys["sk-open"]["prompts"] == {"code-review"}
    assert keys["sk-open"]["plugins"] == {"demo"}
    assert keys["sk-open"]["agents"] == {"qe"}
    assert keys["sk-scoped"]["prompts"] == {"release-notes"}


def test_group_wildcard_and_admin(tmp_path, monkeypatch):
    path = _settings(tmp_path, {
        "access_groups": {
            "all": {"name": "All", "models": ["*"], "skills": ["*"],
                    "prompts": ["*"], "memory_pools": ["*"], "admin": True},
        },
        "access_keys": {
            "sk-a": {"name": "A", "models": ["qwen"],
                     "skills": ["one"], "groups": ["all"]},
        },
    })
    monkeypatch.setenv("FARM_SETTINGS_FILE", path)
    rec = access.key_record("sk-a")
    assert rec["models"] == {"qwen"}
    assert rec["skills"] == {"one"}
    assert rec["prompts"] is None
    assert rec["memory_all"] is False  # memory is per person: no pools
    assert rec["admin"] is True
    assert rec["groups"] == ["all"]


def test_prompts_allow_uses_group_scope(tmp_path, monkeypatch):
    path = _settings(tmp_path, {
        "access_groups": {"g": {"prompts": ["one", "two"]}},
        "access_keys": {"sk-p": {"name": "P", "groups": ["g"]}},
    })
    monkeypatch.setenv("FARM_SETTINGS_FILE", path)
    rec = access.key_record("sk-p")
    assert rec["prompts"] == {"one", "two"}


def test_feature_and_catalog_gates(tmp_path, monkeypatch):
    path = _settings(tmp_path, {
        "access_keys": {
            "sk-gated": {"name": "Gated", "assistant": False,
                         "addons": ["skills", "agents"], "catalogs": []},
            "sk-open": {"name": "Open"},
        },
    })
    monkeypatch.setenv("FARM_SETTINGS_FILE", path)
    rec = access.key_record("sk-gated")
    f = access.features_for_record(rec)
    assert f["assistant"] is False
    assert f["addons"]["skills"] is True
    assert f["addons"]["mcp"] is False
    assert f["addons"]["agents"] is True
    assert f["catalogs"]["skills"] is False
    assert access.feature_denial_for_path("/api/assistant/chat", rec) == "assistant"
    assert access.feature_denial_for_path("/api/addons/skills", rec) == ""
    assert access.feature_denial_for_path("/api/addons/agents", rec) == ""
    assert access.feature_denial_for_path("/api/addons/skills/catalog", rec) == "catalog:skills"
    assert access.feature_denial_for_path("/api/addons/mcp", rec) == "mcp"
    open_rec = access.key_record("sk-open")
    assert access.features_for_record(open_rec)["assistant"] is True


def test_operation_surface_gates(tmp_path, monkeypatch):
    path = _settings(tmp_path, {
        "access_keys": {
            "sk-ops": {"name": "Ops", "surfaces": ["tests", "logs", "machines"]},
            "sk-all": {"name": "All", "surfaces": "*", "addons": ["*"]},
            "sk-none": {"name": "Never granted"},
            "sk-nomachines": {"name": "No machines", "surfaces": ["tests"]},
        },
    })
    monkeypatch.setenv("FARM_SETTINGS_FILE", path)
    rec = access.key_record("sk-ops")
    f = access.features_for_record(rec)
    assert f["surfaces"]["tests"] is True
    assert f["surfaces"]["serve"] is False
    assert access.feature_denial_for_path("/api/swap/launch", rec) == "serve"
    assert access.feature_denial_for_path("/api/statistics", rec) == ""
    assert access.feature_denial_for_path("/ws/logs/stream", rec) == ""
    assert access.feature_denial_for_path("/api/machines", rec) == ""
    assert access.feature_denial_for_path("/api/machines", rec, "GET") == ""
    no_m = access.key_record("sk-nomachines")
    assert access.feature_denial_for_path("/api/machines", no_m, "GET") == ""
    assert access.feature_denial_for_path("/api/machines", no_m, "POST") == "machines"
    assert access.feature_denial_for_path("/api/groups", rec) == "groups"
    assert access.feature_denial_for_path("/ws/terminal", rec) == "code_terminals"
    assert access.features_for_record(access.key_record("sk-all"))["surfaces"]["serve"] is True
    assert access.features_for_record(access.key_record("sk-all"))["addons"]["memory"] is True
    # a non-admin key never given features has none: they are granted, not assumed
    none = access.key_record("sk-none")
    assert not any(access.features_for_record(none)["surfaces"].values())
    assert not any(access.features_for_record(none)["addons"].values())
    assert access.feature_denial_for_path("/api/swap/launch", none) == "serve"
    assert access.feature_denial_for_path("/ws/terminal", none) == "code_terminals"
