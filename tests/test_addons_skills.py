"""Farm Addons skills store tests (no network, isolated store)."""
import io
import zipfile

import pytest

from farm_addons import skills

SKILL = "---\nname: demo-skill\ndescription: Use for demo purposes.\n---\n\n# Demo\n"


@pytest.fixture
def store(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_ADDONS_SKILLS_DIR", str(tmp_path / "skills"))
    return tmp_path


def _zip(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return buf.getvalue()


def test_create_list_export_delete(store):
    slug = skills.create_skill("Demo Skill", "Use for demo purposes.", "# Demo")
    assert slug == "demo-skill"
    assert any(s["slug"] == "demo-skill" for s in skills.list_skills())
    with zipfile.ZipFile(io.BytesIO(skills.export_zip())) as zf:
        assert "demo-skill/SKILL.md" in zf.namelist()
    assert skills.delete_skill("demo-skill") is True
    assert skills.get_skill("demo-skill") is None


def test_install_zip_and_files(store):
    data = _zip({"demo/SKILL.md": SKILL, "demo/references/a.md": "x"})
    installed, errors = skills.install_zip_bytes(data)
    assert installed == ["demo-skill"] and errors == []
    got = skills.get_skill("demo-skill")
    assert got and "Demo" in got["content"]
    assert "references/a.md" in got["files"]


def test_install_zip_rejects_invalid(store):
    data = _zip({"bad/SKILL.md": "---\nname: Bad Name\ndescription: \n---\n"})
    installed, errors = skills.install_zip_bytes(data)
    assert installed == [] and errors


def test_zip_slip_blocked(store):
    data = _zip({"../evil/SKILL.md": SKILL})
    installed, errors = skills.install_zip_bytes(data)
    assert installed == [] and errors


def test_save_skill_validates(store):
    with pytest.raises(ValueError):
        skills.save_skill("bad slug", SKILL)
    with pytest.raises(ValueError):
        skills.save_skill("demo-skill", "---\nname: demo-skill\n---\n")
