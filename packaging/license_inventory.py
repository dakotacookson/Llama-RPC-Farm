"""License inventory for the standalone sidecar (spec §7, §10, phase 10).

Lists every Python distribution installed in the build environment plus the
non-Python components the sidecar ships (local embedding model, reranker,
fonts/UI libraries), classifies each license, and writes:

  <out>/licenses.json            machine-readable inventory
  <out>/THIRD_PARTY_NOTICES.txt  notices + full license texts where the
                                 distribution ships them

Exit status 1 when a component is strong copyleft or has no identifiable
license and is not in ALLOW (reviewed exceptions), so a release build stops
before shipping something it may not.

Usage: python packaging/license_inventory.py [--out build/licenses] [--check]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from importlib import metadata

# Components that are not Python distributions.
STATIC = [
    {"name": "all-MiniLM-L6-v2 (Xenova ONNX export)", "version": "quantized",
     "license": "Apache-2.0", "source": "https://huggingface.co/Xenova/all-MiniLM-L6-v2",
     "use": "on-device embeddings (downloaded on request, sha256-pinned)"},
    {"name": "Font Awesome Free", "version": "6", "license": "CC-BY-4.0 AND OFL-1.1 AND MIT",
     "source": "https://fontawesome.com/license/free", "use": "GUI icons"},
    {"name": "Electron", "version": "31", "license": "MIT",
     "source": "https://github.com/electron/electron", "use": "desktop shell"},
]

PERMISSIVE = ("MIT", "BSD", "Apache", "ISC", "PSF", "Python Software Foundation", "ZPL",
              "Unlicense", "CC0", "Zlib", "HPND", "CC-BY", "OFL", "MPL-2.0 OR",
              "0BSD", "Historical Permission")
WEAK = ("LGPL", "MPL", "EPL", "CDDL")
STRONG = ("AGPL", "GPL", "SSPL", "EUPL", "OSL")

# Reviewed exceptions: name -> reason. Keep this short and justified.
ALLOW: dict = {}


def _license_of(dist) -> str:
    md = dist.metadata
    expr = (md.get("License-Expression") or "").strip()
    if expr:
        return expr
    classifiers = [c.split("::")[-1].strip() for c in md.get_all("Classifier") or []
                   if c.startswith("License ::")]
    classifiers = [c for c in classifiers if c not in ("OSI Approved",)]
    if classifiers:
        return " / ".join(sorted(set(classifiers)))
    lic = (md.get("License") or "").strip()
    if lic and len(lic) < 120 and "\n" not in lic:
        return lic
    if lic:  # full text pasted into the field: recognise the common ones
        for pat, name in ((r"MIT License|Permission is hereby granted", "MIT"),
                          (r"Apache License", "Apache-2.0"),
                          (r"Redistribution and use in source and binary", "BSD")):
            if re.search(pat, lic):
                return name
    return ""


def classify(lic: str) -> str:
    if not lic or lic.upper() in ("UNKNOWN", "OTHER/PROPRIETARY LICENSE"):
        return "unknown"
    u = lic.upper()
    # "X OR Y": the most permissive option decides
    options = [o.strip() for o in re.split(r"\bOR\b|/", lic) if o.strip()]
    if len(options) > 1:
        ranks = [classify(o) for o in options]
        for r in ("permissive", "weak-copyleft", "strong-copyleft", "unknown"):
            if r in ranks:
                return r
    if any(s in u for s in ("LGPL", "LESSER GENERAL")):
        return "weak-copyleft"
    if any(s.upper() in u for s in STRONG) or "GENERAL PUBLIC" in u:
        return "strong-copyleft"
    if any(s.upper() in u for s in WEAK):
        return "weak-copyleft"
    if any(s.upper() in u for s in PERMISSIVE):
        return "permissive"
    return "unknown"


def _license_texts(dist) -> str:
    out = []
    for f in dist.files or []:
        base = os.path.basename(str(f)).upper()
        if base.startswith(("LICENSE", "LICENCE", "COPYING", "NOTICE")):
            try:
                with open(f.locate(), encoding="utf-8", errors="replace") as fh:
                    out.append(f"--- {f}\n" + fh.read())
            except (OSError, ValueError):
                pass
    return "\n".join(out)


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def shipped(requirements: str) -> dict:
    """Distributions that ship: the closure of requirements.txt (markers and
    extras evaluated), not everything installed in the build venv."""
    from packaging.requirements import Requirement
    dists = {_norm(d.metadata.get("Name") or ""): d for d in metadata.distributions()}
    todo = []
    with open(requirements, encoding="utf-8") as f:
        for line in f:
            line = line.split("#", 1)[0].strip()
            if line and not line.startswith("-"):
                todo.append((Requirement(line), ""))
    out = {}
    while todo:
        req, extra = todo.pop()
        if req.marker and not req.marker.evaluate({"extra": extra}):
            continue
        key = _norm(req.name)
        d = dists.get(key)
        if d is None:
            continue
        wanted = set(req.extras)
        done = out.get(key)
        if done is not None and wanted <= done[1]:
            continue
        out[key] = (d, (done[1] if done else set()) | wanted)
        for r in d.requires or []:
            rr = Requirement(r)
            for ex in [""] + sorted(wanted):
                todo.append((rr, ex))
    return {k: v[0] for k, v in out.items()}


def inventory(requirements: str | None = None) -> list:
    rows, seen = [], set()
    pool = (shipped(requirements).values() if requirements
            else metadata.distributions())
    for dist in pool:
        name = dist.metadata.get("Name") or ""
        if not name or name.lower() in seen:
            continue
        seen.add(name.lower())
        lic = _license_of(dist)
        rows.append({"name": name, "version": dist.version, "license": lic,
                     "class": classify(lic), "kind": "python", "_dist": dist})
    for s in STATIC:
        rows.append(dict(s, kind="bundled", **{"class": classify(s["license"])}))
    return sorted(rows, key=lambda r: r["name"].lower())


def problems(rows) -> list:
    return [r for r in rows if r["class"] in ("strong-copyleft", "unknown")
            and r["name"] not in ALLOW]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join("build", "licenses"))
    ap.add_argument("--requirements", default="requirements.txt",
                    help="what ships; '' inventories the whole environment")
    ap.add_argument("--check", action="store_true",
                    help="only report; write nothing")
    a = ap.parse_args(argv)
    rows = inventory(a.requirements or None)
    bad = problems(rows)
    counts = {}
    for r in rows:
        counts[r["class"]] = counts.get(r["class"], 0) + 1
    print(f"{len(rows)} components: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
    for r in bad:
        print(f"  REVIEW {r['class']:16} {r['name']} {r['version']}: {r['license'] or '(none)'}")
    if not a.check:
        os.makedirs(a.out, exist_ok=True)
        with open(os.path.join(a.out, "licenses.json"), "w", encoding="utf-8") as f:
            json.dump([{k: v for k, v in r.items() if not k.startswith("_")} for r in rows],
                      f, indent=1)
        with open(os.path.join(a.out, "THIRD_PARTY_NOTICES.txt"), "w", encoding="utf-8") as f:
            f.write("Third-party components of the Llama Farm local Harness\n\n")
            for r in rows:
                f.write(f"== {r['name']} {r['version']} ({r['license'] or 'license not stated'})\n")
                if r.get("source"):
                    f.write(f"   {r['source']}\n")
                if r.get("_dist") is not None:
                    text = _license_texts(r["_dist"])
                    if text:
                        f.write(text.rstrip() + "\n")
                f.write("\n")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
