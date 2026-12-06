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
from PyInstaller.utils.hooks import collect_submodules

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

a = Analysis(
    [os.path.join(ROOT, "packaging", "sidecar_entry.py")],
    pathex=[os.path.join(ROOT, "src"), os.path.join(ROOT, "packaging")],
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["hf_xet", "litellm_enterprise", "tkinter", "PyInstaller"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="llama-farm",
          console=True, icon=os.path.join(ROOT, "packaging", "icon.ico")
          if os.name == "nt" else None,
          codesign_identity=os.environ.get("APPLE_SIGN_IDENTITY") or None,
          entitlements_file=os.path.join(ROOT, "packaging", "entitlements.plist")
          if os.environ.get("APPLE_SIGN_IDENTITY") else None)
coll = COLLECT(exe, a.binaries, a.datas, name="sidecar")
