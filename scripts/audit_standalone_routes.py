#!/usr/bin/env python3
"""Audit Harness client API paths against standalone capability masks.

Run from the repo root:
    python scripts/audit_standalone_routes.py [--json]

It extracts /api paths used by ui/static/app.js + ui/templates/index.html,
classifies each against standalone.CAPABILITIES, and prints disabled paths so
local equivalents or explicit hiding can be reviewed.
"""
from __future__ import annotations

import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
import standalone  # noqa: E402


def client_paths() -> list[str]:
    text = ""
    for rel in ("ui/static/app.js", "ui/templates/index.html"):
        with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
            text += "\n" + f.read()
    out = set()
    for raw in re.findall(r"/api/[A-Za-z0-9_./?&=$:{}\-]+", text):
        raw = re.sub(r"\$\{[^}]*\}", "*", raw)
        out.add(raw.split("?", 1)[0])
    return sorted(out)


def disabled_by(path: str) -> str:
    for cid, spec in standalone.CAPABILITIES.items():
        if any(path.startswith(p) for p in spec.get("prefixes", ())) or \
                path in spec.get("exact", ()):
            if not any(path.startswith(a) for a in spec.get("allow", ())):
                return cid
    return ""


def main() -> int:
    rows = []
    for path in client_paths():
        cap = disabled_by(path)
        rows.append({"path": path, "standalone": "disabled" if cap else "ok",
                     "capability": cap})
    if "--json" in sys.argv:
        print(json.dumps(rows, indent=2))
        return 0
    print(f"{len(rows)} client API paths")
    print("\nDISABLED IN STANDALONE")
    for row in rows:
        if row["capability"]:
            print(f"  {row['capability']:14} {row['path']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
