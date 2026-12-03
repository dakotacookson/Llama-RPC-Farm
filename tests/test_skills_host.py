import pytest
from fastapi import HTTPException

from access import path_needs_auth
from routes import skills_host


def test_manifest_and_resolve(tmp_path, monkeypatch):
    monkeypatch.setenv("FARM_ADDONS_SKILLS_DIR", str(tmp_path))
    base = tmp_path / "demo-skill"
    (base / "references").mkdir(parents=True)
    (base / "SKILL.md").write_text(
        "---\nname: demo-skill\ndescription: demo\n"
        "metadata:\n  version: 1.2.3\n---\nbody\n"
    )
    (base / "references" / "a.md").write_text("x\n")
    m = skills_host.build_manifest()
    assert [s["name"] for s in m["skills"]] == ["demo-skill", "farm-skills-api"]
    assert m["skills"][0]["version"] == "1.2.3"
    assert "SKILL.md" in m["skills"][0]["files"]
    assert "references/a.md" in m["skills"][0]["files"]
    assert skills_host._resolve("demo-skill/SKILL.md").endswith("SKILL.md")
    with pytest.raises(HTTPException):
        skills_host._resolve("../etc/passwd")
    with pytest.raises(HTTPException):
        skills_host._resolve("demo-skill/.git/config")


def test_skills_endpoint_is_public():
    assert not path_needs_auth("/skills")
    assert not path_needs_auth("/skills/index.json")
    assert not path_needs_auth("/skills/demo-skill/SKILL.md")
    assert not path_needs_auth("/.well-known/skills/index.json")


def test_manifest_filters_by_allowed(tmp_path, monkeypatch):
    monkeypatch.setenv("FARM_ADDONS_SKILLS_DIR", str(tmp_path))
    for slug in ("alpha-skill", "beta-skill"):
        d = tmp_path / slug
        d.mkdir()
        (d / "SKILL.md").write_text(
            f"---\nname: {slug}\ndescription: d\n---\nbody\n")
    names = lambda allowed: {s["name"] for s in
                             skills_host.build_manifest(allowed)["skills"]}
    # built-ins are always visible
    assert names(None) == {"alpha-skill", "beta-skill", "farm-skills-api"}
    assert names({"alpha-skill"}) == {"alpha-skill", "farm-skills-api"}
    assert names(set()) == {"farm-skills-api"}


def test_allowed_scoping(monkeypatch):
    monkeypatch.setattr(skills_host.access, "first_run", lambda: False)
    monkeypatch.setattr(skills_host.skills, "global_slugs", lambda: {"g"})
    monkeypatch.setattr(skills_host.skills, "owned_slugs", lambda oid: set())
    monkeypatch.setattr(skills_host.skills, "owner_id", lambda t: "oid")
    recs = {
        "admin-key": {"admin": True, "skills": {"a"}},
        "scoped-key": {"admin": False, "skills": {"a"}},
        "legacy-key": {"admin": False, "skills": None},
    }
    monkeypatch.setattr(skills_host.access, "key_record",
                        lambda t: recs.get(t))
    assert skills_host._allowed("admin-key") is None
    assert skills_host._allowed("scoped-key") == {"a", "farm-skills-api"}
    assert skills_host._allowed("legacy-key") == {"g", "farm-skills-api"}
    for bad in ("", "unknown"):
        with pytest.raises(HTTPException) as e:
            skills_host._allowed(bad)
        assert e.value.status_code == 401


def test_zip_filters_allowed(tmp_path, monkeypatch):
    import io
    import zipfile
    monkeypatch.setenv("FARM_ADDONS_SKILLS_DIR", str(tmp_path))
    for slug in ("alpha-skill", "beta-skill"):
        d = tmp_path / slug
        d.mkdir()
        (d / "SKILL.md").write_text(
            f"---\nname: {slug}\ndescription: d\n---\nbody\n")
    z = skills_host._zip_bytes({"alpha-skill"})
    names = zipfile.ZipFile(io.BytesIO(z)).namelist()
    assert "alpha-skill/SKILL.md" in names
    assert all(n.startswith("alpha-skill/") for n in names)
    assert zipfile.ZipFile(io.BytesIO(skills_host._zip_bytes(set()))).namelist() == []
