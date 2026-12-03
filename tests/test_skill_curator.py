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
