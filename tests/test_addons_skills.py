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


def test_skills_store_default_and_override(monkeypatch, tmp_path):
    import os
    import yaml
    from farm_addons import config

    monkeypatch.delenv("FARM_ADDONS_SKILLS_DIR", raising=False)
    monkeypatch.setattr(config, "data_dir", lambda: str(tmp_path))
    settings = tmp_path / "config" / "settings.yaml"
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text("{}\n", encoding="utf-8")
    monkeypatch.setenv("FARM_SETTINGS_FILE", str(settings))

    assert config.skills_store_dir() == str(tmp_path / ".skills")

    settings.write_text(yaml.safe_dump({"skills_dir": r"\\10.0.0.75\Skills"}),
                        encoding="utf-8")
    monkeypatch.setattr(config, "_mount_table", lambda: {})
    p = config.skills_store_dir()
    if os.name == "nt":
        assert p == r"\\10.0.0.75\Skills"
    else:
        assert p == "//10.0.0.75/Skills"

    monkeypatch.setenv("FARM_ADDONS_SKILLS_DIR", str(tmp_path / "envskills"))
    assert config.skills_store_dir() == str(tmp_path / "envskills")


def test_network_path_resolves_to_mounted_share(monkeypatch):
    import os
    from farm_addons import config

    monkeypatch.delenv("FARM_ADDONS_SKILLS_DIR", raising=False)
    monkeypatch.setattr(config, "_mount_table",
                        lambda: {"//10.0.0.75/Skills": "/mnt/nas-skills"})
    if os.name == "nt":
        return
    assert config._normalize_path(
        "smb://10.0.0.75/Skills/sub") == "/mnt/nas-skills/sub"
    assert config._normalize_path(r"\\10.0.0.75\Skills") == "/mnt/nas-skills"
    assert config._normalize_path("file:///mnt/nas-skills") == "/mnt/nas-skills"
