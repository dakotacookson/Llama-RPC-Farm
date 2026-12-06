"""Bundle catalog snapshots into the sidecar build (phase 7/10).

Copies the newest signature-verified generation of each catalog cache
(catalog_cache) into <out>/<name>.json.gz and pins every file's sha256 in
<out>/manifest.json. A fresh offline install then browses these until it
can fetch (catalog_cache.load(..., allow_stale=True) falls back to them).

Run after browsing each catalog once online (or let CI do so):
  python packaging/build_catalogs.py --out build/catalogs [--require]
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "src"))

import catalog_cache  # noqa: E402


def build(out: str) -> dict:
    os.makedirs(out, exist_ok=True)
    manifest = {}
    for name in catalog_cache.NAMES:
        data, info = catalog_cache.load(name, None, allow_stale=False)
        if data is None:
            continue
        body = gzip.compress(json.dumps(data, separators=(",", ":"),
                                        default=str).encode(), mtime=0)
        with open(os.path.join(out, f"{name}.json.gz"), "wb") as f:
            f.write(body)
        manifest[name] = {"sha256": hashlib.sha256(body).hexdigest(),
                          "bytes": len(body), "version": info.get("version")}
    with open(os.path.join(out, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=1)
    return manifest


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join("build", "catalogs"))
    ap.add_argument("--require", action="store_true",
                    help="fail unless every catalog was bundled")
    a = ap.parse_args(argv)
    m = build(a.out)
    missing = [n for n in catalog_cache.NAMES if n not in m]
    print(f"bundled {sorted(m)}" + (f"; missing {missing}" if missing else ""))
    return 1 if (a.require and missing) else 0


if __name__ == "__main__":
    sys.exit(main())
