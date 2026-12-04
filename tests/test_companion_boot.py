"""Companion clients must boot into the Harness without flashing the dashboard."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_template_sets_companion_boot_marker():
    html = (ROOT / "ui" / "templates" / "index.html").read_text(encoding="utf-8")
    assert "__FARM_COMPANION__" in html
    assert "companion-boot" in html
    # The flag comes from the client URL (?companion=1), not emitted by us.
    assert 'q.get("companion")' in html


def test_app_selects_assistant_for_companion_clients():
    js = (ROOT / "ui" / "static" / "app.js").read_text(encoding="utf-8")
    assert "__FARM_COMPANION__" in js
    assert "companion-boot" in js
    assert '? "assistant" : "dashboard"' in js
