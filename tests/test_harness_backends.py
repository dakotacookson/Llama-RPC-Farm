import os
import sys

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import harness_backends as hb


def _backend(definition, auth="signed_in", **extra):
    row = {
        "definition": definition,
        "version": "1.2.3",
        "auth": auth,
        "account": "me@example.com",
        "capabilities": {"models": True, "reasoning": True},
    }
    row.update(extra)
    return row


def _harness(hid, backends=None, connected=True, name=None):
    return {
        "id": hid,
        "name": name or hid,
        "platform": "linux",
        "connected": connected,
        "online": connected,
        "backends": list(backends or []),
    }


def _settings():
    return {
        "harness_backends": {
            "default": "farm",
            "definitions": {
                "claude-code": {
                    "label": "Claude Code",
                    "driver": "acp",
                    "enabled": True,
                    "capabilities": {"models": True, "reasoning": True,
                                     "resume": False},
                    "permission_modes": ["supervised", "full_access"],
                },
                "disabled-backend": {
                    "driver": "acp",
                    "enabled": False,
                },
                "open-backend": {"driver": "acp", "enabled": True},
            },
        },
    }


def test_default_config_ships_farm_plus_known_external_definitions():
    cfg = hb.load_config({})
    assert cfg["default"] == "farm"
    farm = cfg["definitions"]["farm"]
    assert farm["driver"] == "native"
    assert farm["enabled"] is True
    # Known external harnesses ship as definitions; the officially supported
    # ACP agents are enabled and remain unavailable until a host advertises
    # them. opencode stays opt-in.
    for did in ("claude-code", "codex", "cursor", "kiro", "copilot",
                "antigravity"):
        assert did in cfg["definitions"]
        assert cfg["definitions"][did]["enabled"] is True
    assert cfg["definitions"]["opencode"]["enabled"] is False
    assert hb.DEFAULT_SETTINGS["default"] == "farm"
    assert "farm" in hb.DEFAULT_SETTINGS["definitions"]

    # The extracted block shape is accepted directly too.
    assert hb.load_config(hb.DEFAULT_SETTINGS)["default"] == "farm"


def test_malformed_config_is_tolerated():
    assert hb.load_config({"harness_backends": "nope"})["default"] == "farm"
    assert hb.load_config({"harness_backends": {
        "definitions": ["not", "a", "dict"], "default": 7,
    }})["default"] == "farm"

    cfg = hb.load_config({"harness_backends": {
        "default": "gone",
        "definitions": {
            "good": {"driver": "acp"},
            "bad": None,
            "": {"driver": "acp"},
            "off": {"enabled": False},
        },
    }})
    assert cfg["default"] == "farm"
    assert "good" in cfg["definitions"]
    # A well-formed definition defaults to enabled; malformed entries are dropped.
    assert cfg["definitions"]["good"]["enabled"] is True
    assert "bad" not in cfg["definitions"]
    assert "" not in cfg["definitions"]
    assert cfg["definitions"]["off"]["enabled"] is False

    # farm can never be disabled by user config.
    cfg = hb.load_config({"harness_backends": {
        "definitions": {"farm": {"enabled": False, "driver": "acp"}},
    }})
    assert cfg["definitions"]["farm"]["enabled"] is True
    assert cfg["definitions"]["farm"]["driver"] == "native"


def test_enabled_definitions_filters_disabled():
    enabled = hb.enabled_definitions(_settings())
    assert "farm" in enabled
    assert "claude-code" in enabled
    assert "disabled-backend" not in enabled


def test_granted_none_list_and_empty():
    settings = _settings()
    assert hb.granted(None, settings) is None
    assert hb.granted({}, settings) is None
    assert hb.granted({"harness_backends": None}, settings) is None
    assert hb.granted({"harness_backends": "*"}, settings) is None
    assert hb.granted({"harness_backends": ["a", "b"]}, settings) == {"a", "b"}
    assert hb.granted({"harness_backends": "a"}, settings) == {"a"}
    assert hb.granted({"harness_backends": []}, settings) == set()


def test_granted_honors_access_groups():
    settings = _settings()
    settings["access_groups"] = {
        "dev": {"harness_backends": ["claude-code", "open-backend"]},
        "all": {"harness_backends": None},
    }
    assert hb.granted({"groups": ["dev"]}, settings) == {
        "claude-code", "open-backend"}
    assert hb.granted({"groups": ["dev", "all"]}, settings) is None
    # An explicit key field wins over group defaults (including empty = none).
    assert hb.granted(
        {"groups": ["dev"], "harness_backends": []}, settings) == set()


def test_default_definition():
    settings = _settings()
    assert hb.default_definition(None, settings) == "farm"
    assert hb.default_definition(
        {"harness_backend_default": "claude-code"}, settings) == "claude-code"
    # Not granted -> fall back to config default.
    assert hb.default_definition(
        {"harness_backend_default": "claude-code",
         "harness_backends": []}, settings) == "farm"
    # Unknown/disabled -> fall back too.
    assert hb.default_definition(
        {"harness_backend_default": "nope"}, settings) == "farm"
    # A granted custom config default is honored.
    settings["harness_backends"]["default"] = "open-backend"
    assert hb.default_definition(None, settings) == "open-backend"


def test_instances_flatten_and_strip_secrets():
    harnesses = [
        _harness("desk", [_backend(
            "claude-code", token="secret-token", credentials={"x": "y"},
            platform="macos")]),
        _harness("laptop", connected=False, backends=[_backend("open-backend")]),
        _harness("empty", backends=[]),
        {"id": "bad", "backends": "nope"},
    ]
    rows = hb.instances(harnesses)
    assert len(rows) == 2
    desk = rows[0]
    assert desk == {
        "definition": "claude-code",
        "version": "1.2.3",
        "auth": "signed_in",
        "account": "me@example.com",
        "capabilities": {"models": True, "reasoning": True},
        "harness_id": "desk",
        "harness_name": "desk",
        "connected": True,
        "platform": "macos",
    }
    assert "token" not in desk and "credentials" not in desk
    assert rows[1]["connected"] is False
    assert rows[1]["platform"] == "linux"


def test_candidates_filters_and_prefers():
    harnesses = [
        _harness("a", [_backend("claude-code")]),
        _harness("b", [_backend("claude-code")]),
        _harness("c", [_backend("claude-code", auth="signed_out")]),
        _harness("d", connected=False, backends=[_backend("claude-code")]),
        _harness("e", [_backend("open-backend")]),
    ]
    ready = hb.candidates("claude-code", harnesses)
    assert [i["harness_id"] for i in ready] == ["a", "b"]
    preferred = hb.candidates("claude-code", harnesses, prefer_harness="b")
    assert [i["harness_id"] for i in preferred] == ["b", "a"]
    # Unknown preference keeps the default order.
    assert [i["harness_id"] for i in hb.candidates(
        "claude-code", harnesses, prefer_harness="zzz")] == ["a", "b"]


def test_resolve_farm_is_always_ok():
    res = hb.resolve("farm", [], rec=None, settings=_settings())
    assert res["ok"] is True
    assert res["code"] == ""
    assert res["definition"] == "farm"
    assert res["instance"]["definition"] == "farm"


def test_resolve_unknown_and_disabled_are_unavailable():
    harnesses = [_harness("h", [_backend("disabled-backend")])]
    unknown = hb.resolve("nope", harnesses, settings=_settings())
    assert unknown["ok"] is False
    assert unknown["code"] == "backend_unavailable"
    assert unknown["instance"] is None

    disabled = hb.resolve("disabled-backend", harnesses, settings=_settings())
    assert disabled["code"] == "backend_unavailable"


def test_resolve_not_granted():
    harnesses = [_harness("h", [_backend("claude-code")])]
    res = hb.resolve("claude-code", harnesses, rec={
        "harness_backends": ["open-backend"],
    }, settings=_settings())
    assert res["ok"] is False
    assert res["code"] == "backend_not_granted"
    assert res["instance"] is None

    empty = hb.resolve("claude-code", harnesses, rec={
        "harness_backends": [],
    }, settings=_settings())
    assert empty["code"] == "backend_not_granted"


def test_resolve_offline_refuses_without_fallback():
    # Only offline host advertises the pinned definition -> harness_offline,
    # never a substitution with another definition or the native farm loop.
    harnesses = [_harness("h", [_backend("claude-code")], connected=False)]
    res = hb.resolve("claude-code", harnesses, settings=_settings(),
                     prefer_harness="h")
    assert res["ok"] is False
    assert res["code"] == "harness_offline"
    assert res["definition"] == "claude-code"
    assert res["harness_id"] == "h"
    assert res["instance"] is None


def test_resolve_auth_required():
    harnesses = [_harness("h", [_backend("claude-code", auth="signed_out")])]
    res = hb.resolve("claude-code", harnesses, settings=_settings())
    assert res["ok"] is False
    assert res["code"] == "backend_auth_required"
    assert res["harness_id"] == "h"
    assert res["instance"] is None


def test_resolve_no_host_advertises_is_unavailable():
    harnesses = [_harness("h", [_backend("open-backend")])]
    res = hb.resolve("claude-code", harnesses, settings=_settings())
    assert res["ok"] is False
    assert res["code"] == "backend_unavailable"


def test_resolve_ok_and_prefer_harness():
    harnesses = [
        _harness("a", [_backend("claude-code")]),
        _harness("b", [_backend("claude-code")]),
        _harness("c", [_backend("claude-code", auth="signed_out")]),
    ]
    res = hb.resolve("claude-code", harnesses, settings=_settings())
    assert res["ok"] is True
    assert res["code"] == ""
    assert res["instance"]["harness_id"] == "a"

    preferred = hb.resolve("claude-code", harnesses, settings=_settings(),
                           prefer_harness="b")
    assert preferred["instance"]["harness_id"] == "b"

    # A preference that is not ready falls back to any ready host of the
    # SAME definition (never another definition).
    fallback = hb.resolve("claude-code", harnesses, settings=_settings(),
                          prefer_harness="c")
    assert fallback["ok"] is True
    assert fallback["instance"]["definition"] == "claude-code"
    assert fallback["instance"]["harness_id"] in ("a", "b")


def test_refusal_helper_capability_missing():
    res = hb.refusal("capability_missing", definition="claude-code",
                     harness_id="h", detail="resume")
    assert res == {
        "ok": False,
        "code": "capability_missing",
        "definition": "claude-code",
        "harness_id": "h",
        "detail": "resume",
    }
    assert hb.refusal("backend_unavailable") == {
        "ok": False, "code": "backend_unavailable"}


def test_permission_modes():
    settings = _settings()
    assert hb.permission_modes(settings, "claude-code") == [
        "supervised", "full_access"]
    assert hb.permission_modes(settings, "farm") == [
        "supervised", "full_access"]
    assert hb.permission_modes(settings, "unknown") == []


def test_required_capabilities_ok():
    inst = {"capabilities": {"models": True, "resume": False}}
    assert hb.required_capabilities_ok(inst, []) is True
    assert hb.required_capabilities_ok(inst, ["models"]) is True
    assert hb.required_capabilities_ok(inst, ["models", "resume"]) is False
    assert hb.required_capabilities_ok(inst, ["missing"]) is False
    assert hb.required_capabilities_ok({}, ["models"]) is False
    assert hb.required_capabilities_ok(None, ["models"]) is False
