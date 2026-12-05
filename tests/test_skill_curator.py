import os
import sys

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from farm_addons import skill_curator, skills


def test_curator_proposes_duplicates_and_metadata(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_ADDONS_CONFIG_DIR", str(tmp_path))
    skills.create_skill("Code Review Alpha", "Review code for bugs and regressions",
                        "Review code")
    skills.create_skill("Code Review Beta", "Review code for bugs and regressions",
                        "Review code")
    skills.create_skill("X", "x", "body")
    data = skill_curator.scan(stale_days=3650)
    kinds = {p["kind"] for p in data["proposals"]}
    assert "duplicate" in kinds
    assert "metadata" in kinds
    assert data["count"] == len(data["proposals"])


def test_curator_includes_suggested_actions(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_ADDONS_CONFIG_DIR", str(tmp_path))
    skills.create_skill("Code Review Alpha", "Review code for bugs and regressions",
                        "Review code")
    skills.create_skill("Code Review Beta", "Review code for bugs and regressions",
                        "Review code")
    skills.create_skill("X", "x", "body")
    data = skill_curator.scan(stale_days=3650)
    dup = next(p for p in data["proposals"] if p["kind"] == "duplicate")
    assert dup["suggested"]["keep"] in dup["slugs"]
    assert dup["suggested"]["archive"] in dup["slugs"]
    meta = next(p for p in data["proposals"] if p["kind"] == "metadata")
    assert meta["suggested"]["description"]
    assert len(meta["suggested"]["description"]) >= 10


def test_curator_stale_suggests_touch(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_ADDONS_CONFIG_DIR", str(tmp_path))
    slug = skills.create_skill("Old Skill", "An old workflow", "# Old")
    import os
    store = os.environ["FARM_ADDONS_SKILLS_DIR"]
    path = os.path.join(store, slug, "SKILL.md")
    os.utime(path, (1000000000, 1000000000))
    data = skill_curator.scan(stale_days=1)
    stale = next(p for p in data["proposals"]
                 if p["kind"] == "stale" and p["slugs"] == [slug])
    assert stale["suggested"]["touch"] is True


def test_update_description_and_touch(monkeypatch, tmp_path):
    monkeypatch.setenv("我的ADDONS_SKILLS_DIR", str(tmp_path / "skills"))
    monkeypatch.setenv("FARM_ADDONS_SKILLS_DIR", str(tmp_path / "skills"))
    slug = skills.create_skill("Desc Skill", "short",
                               "# Body\n\nThe useful workflow.")
    text = "A much clearer description of the reusable workflow."
    assert skills.update_description(slug, text) == slug
    rec = skills.get_skill(slug)
    assert rec["meta"]["description"] == text
    assert "The useful workflow." in rec["content"]
    import os
    import time
    path = os.path.join(os.environ["FARM_ADDONS_SKILLS_DIR"], slug, "SKILL.md")
    before = os.path.getmtime(path)
    time.sleep(0.01)
    assert skills.touch_skill(slug) == slug
    assert os.path.getmtime(path) >= before


def test_curator_ui_has_actions():
    import os
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, "ui", "static", "app.js"),
              encoding="utf-8") as f:
        js = f.read()
    for marker in ("data-curator-act", "/description", "/touch",
                   "runCuratorScan", "archive-select"):
        assert marker in js
