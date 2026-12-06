"""Entry of the bundled local Harness sidecar (spec §10, phase 10).

The companion ships this as resources/sidecar/llama-farm[.exe]. It always
runs standalone: a copy started by hand can never turn into a farm server
listening on the LAN. Everything else is app_entry's standalone path.
"""
import os

os.environ["FARM_MODE"] = "standalone"

from app_entry import main  # noqa: E402

if __name__ == "__main__":
    main()
