# PyInstaller spec for the local Harness sidecar shipped inside the desktop
# companion (SPEC-COMPANION-STANDALONE-MODE-001 §10). One folder, so the
# companion's extraResources copies it as resources/sidecar/.
#
#   python packaging/build_catalogs.py --out build/catalogs
#   python packaging/license_inventory.py --out build/licenses
#   pyinstaller packaging/sidecar.spec
#
# Not shipped: llama.cpp, model weights, the agent wheel, hf_xet (model
# downloads are a farm feature).
import os
from PyInstaller.utils.hooks import collect_all, collect_submodules

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
datas = [
    (os.path.join(ROOT, "ui"), "ui"),
    (os.path.join(ROOT, "docs"), "docs"),
    (os.path.join(ROOT, "config", "settings.example.yaml"), "config"),
    (os.path.join(ROOT, "VERSION"), "."),
]
for extra, dest in (("build/catalogs", "catalogs"), ("build/licenses", "licenses")):
    path = os.path.join(ROOT, extra)
    if os.path.isdir(path):
        datas.append((path, dest))
    else:
        print(f"[sidecar.spec] warning: {extra} missing; run its builder first")

hiddenimports = ["swap_gateway", "numpy", "onnxruntime", "tokenizers"]
for pkg in ("uvicorn", "fastapi", "starlette", "anyio", "pydantic",
            "farm_addons", "routes"):
    try:
        hiddenimports += collect_submodules(pkg)
    except Exception:
        pass

# The provider bridge (local chat providers) is litellm. It imports most of
# itself lazily (rust_bridge.host, llms.*, its native _native module) and
# reads bundled JSON data, so static analysis misses it and the packaged
# sidecar logs "provider bridge unavailable". Ship it whole, plus tiktoken's
# encoding plugins.
binaries = []
for pkg in ("litellm", "tiktoken", "tiktoken_ext"):
    try:
        _d, _b, _h = collect_all(pkg)
        datas += _d
        binaries += _b
        hiddenimports += _h
    except Exception as _err:
        print(f"[sidecar.spec] warning: could not collect {pkg}: {_err}")

a = Analysis(
    [os.path.join(ROOT, "packaging", "sidecar_entry.py")],
    pathex=[os.path.join(ROOT, "src"), os.path.join(ROOT, "packaging")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["hf_xet", "litellm_enterprise", "tkinter", "PyInstaller"],
    noarchive=False,
)
# Windows: do not ship an older VC++ runtime collected from a wheel. Mixing
# PyInstaller's MSVCP140 (14.29) with newer native modules crashes with
# 0xC0000005 when numpy/onnxruntime loads. Use the build host's system copies.
if os.name == "nt":
    _sys32 = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")
    _vc = {"msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll",
           "vcruntime140.dll", "vcruntime140_1.dll"}
    _fixed = []
    for _dest, _src, _typ in a.binaries:
        _name = os.path.basename(_dest).lower()
        _sysdll = os.path.join(_sys32, os.path.basename(_dest))
        if _name in _vc and os.path.exists(_sysdll):
            _fixed.append((_dest, _sysdll, _typ))
        else:
            _fixed.append((_dest, _src, _typ))
    a.binaries = _fixed

pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="llama-farm",
          console=True, icon=os.path.join(ROOT, "packaging", "icon.ico")
          if os.name == "nt" else None,
          codesign_identity=os.environ.get("APPLE_SIGN_IDENTITY") or None,
          entitlements_file=os.path.join(ROOT, "packaging", "entitlements.plist")
          if os.environ.get("APPLE_SIGN_IDENTITY") else None)
coll = COLLECT(exe, a.binaries, a.datas, name="sidecar")
