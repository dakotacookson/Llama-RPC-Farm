"""Skills URL tokens are derived HMACs; raw API keys are rejected."""
import pytest

from routes import skills_host


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setattr(skills_host, "_secret", lambda: "s" * 64)
    table = {"key1": {"admin": False, "skills": {"a"}}}
    monkeypatch.setattr(skills_host.access, "access_keys", lambda: table)
    monkeypatch.setattr(
        skills_host.access, "key_record",
        lambda t: table.get(t))
    monkeypatch.setattr(skills_host.skills, "global_slugs", lambda: set())
    monkeypatch.setattr(skills_host.skills, "owned_slugs", lambda oid: set())
    return table


def test_derive_is_stable_and_not_the_key(env):
    tok = skills_host.derive("key1")
    assert len(tok) == 32
    assert tok != "key1"
    assert skills_host.derive("key1") == tok
    assert skills_host.derive("key2") != tok


def test_resolve_accepts_derived_only(env):
    tok = skills_host.derive("key1")
    assert skills_host._resolve_token(tok) == "key1"
    assert skills_host._resolve_token("key1") == ""   # raw key rejected
    assert skills_host._resolve_token("nope") == ""


def test_derived_token_scopes(env):
    tok = skills_host.derive("key1")
    real = skills_host._resolve_token(tok)
    assert skills_host._allowed(real) == {"a", "farm-skills-api"}
