"""Entry of the bundled local Harness sidecar (spec §10, phase 10).

The companion ships this as resources/sidecar/llama-farm[.exe]. It always
runs standalone: a copy started by hand can never turn into a farm server
listening on the LAN. Everything else is app_entry's standalone path.

``llama-farm --selftest`` imports the modules a packaged build tends to lose
(lazy imports, native extensions) and exits non-zero if any fails, so the
build can refuse to package a broken sidecar.
"""
import os
import sys

os.environ["FARM_MODE"] = "standalone"

SELFTEST_MODULES = (
    "app_entry", "standalone", "provider_bridge", "host_deps",
    "farm_addons.local_engine", "farm_addons.local_omni", "farm_addons.local_laya",
    "litellm", "litellm.rust_bridge.host", "tiktoken",
    "numpy", "onnxruntime", "tokenizers", "uvicorn", "fastapi",
)


def selftest():
    import importlib
    import tempfile
    import traceback
    # importing the app prepares its data dir: keep that out of the profile
    os.environ.setdefault("LLAMA_FARM_DATA_DIR",
                          tempfile.mkdtemp(prefix="llama-farm-selftest-"))
    failed = 0
    for name in SELFTEST_MODULES:
        try:
            importlib.import_module(name)
            print(f"ok   {name}", flush=True)
        except BaseException:  # noqa: BLE001 - report everything, incl. SystemExit
            failed += 1
            print(f"FAIL {name}", flush=True)
            traceback.print_exc()
    try:
        import litellm
        enc = litellm.encode(model="gpt-4o", text="hello")
        print(f"ok   litellm.encode ({len(enc)} tokens)", flush=True)
    except BaseException:  # noqa: BLE001
        failed += 1
        print("FAIL litellm.encode", flush=True)
        traceback.print_exc()
    print("SELFTEST " + ("PASSED" if not failed else f"FAILED ({failed})"),
          flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    if "--selftest" in sys.argv[1:]:
        sys.exit(selftest())
    if "--engine-probe" in sys.argv[1:]:
        # what local llama.cpp detection sees from inside the packaged app
        import json
        from farm_addons import local_engine
        print(json.dumps({"candidates": local_engine._candidates(),
                          "found": local_engine.find(fresh=True),
                          "scan": local_engine._scan_now(budget=60)}, indent=1, default=str))
        sys.exit(0)
    from app_entry import main
    main()
