# PyInstaller spec for the Llama RPC Farm web app (source + frozen builds).
import os
import sys
from PyInstaller.utils.hooks import collect_all, collect_submodules

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))

# Bundle the pinned UI binaries that are not kept in git, so installs work offline.
import subprocess
subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "fetch_vendor_assets.py")], check=True)
datas = [
    (os.path.join(ROOT, "ui"), "ui"),
    (os.path.join(ROOT, "docs"), "docs"),
    (os.path.join(ROOT, "agents"), "agents"),
    (os.path.join(ROOT, "config", "settings.example.yaml"), "config"),
]
agent_wheels = os.path.join(ROOT, "agent-wheel")
if os.path.isdir(agent_wheels):
    datas.append((agent_wheels, "agent-wheel"))

binaries = []
hiddenimports = []
for pkg in ("uvicorn", "fastapi", "starlette", "anyio", "pydantic"):
    try:
        hiddenimports += collect_submodules(pkg)
    except Exception:
        pass
# embedded :8090 gateway lives in src/swap_gateway.py; import it eagerly
# so PyInstaller's analysis can never miss the dynamic import chain.
hiddenimports.append("swap_gateway")
# Farm Addons: memory providers are imported dynamically (importlib) and the
# watchers run from package startup; collect the whole package + routes.
for _pkg in ("farm_addons", "routes"):
    try:
        hiddenimports += collect_submodules(_pkg)
    except Exception:
        pass
hiddenimports.append("numpy")
# hf_xet is a native Rust extension imported dynamically by
# huggingface_hub for Xet-backed repos (required for huge GGUF downloads).
try:
    _hx_datas, _hx_binaries, _hx_hidden = collect_all("hf_xet")
    datas += _hx_datas
    binaries += _hx_binaries
    hiddenimports += _hx_hidden
except Exception:
    hiddenimports.append("hf_xet")

_icon = os.path.join(ROOT, "packaging", "icon.ico") if os.name == "nt" else None

a = Analysis(
    [os.path.join(ROOT, "packaging", "app_entry.py")],
    pathex=[os.path.join(ROOT, "src")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, a.binaries, a.datas, [],
    name="llama-rpc-farm",
    icon=_icon,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
