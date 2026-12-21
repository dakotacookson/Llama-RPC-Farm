#!/usr/bin/env python3
"""Download the pinned third-party UI binaries into ui/static before packaging.

Release builds run this so installers work offline. Each file is checked
against the SHA-256 pinned in src/vendor_assets.py. A source checkout does not
need it: the farm fetches the same files on first use.
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import vendor_assets


def main() -> int:
    static = os.path.join(ROOT, "ui", "static")
    for rel in vendor_assets.ASSETS:
        dest = os.path.join(static, *rel.split("/"))
        vendor_assets.fetch(rel, dest)
        print("ok", rel)
    return 0


if __name__ == "__main__":
    sys.exit(main())
