"""OS keychain for the standalone vault key (spec §5, §11: "OS keychain for
secrets"; phase 10).

The vault key encrypts every secret the local Harness keeps (provider keys,
the paired farm key, automation keys). On a farm it lives in a 0600 file
outside the data dir; a standalone install keeps it in the OS keychain when
one is usable:

* macOS: login Keychain via /usr/bin/security
* Linux: Secret Service via secret-tool (libsecret), when installed and a
  session keyring answers
* Windows: the key file is wrapped with DPAPI (CryptProtectData), so it only
  decrypts for this Windows user

Otherwise the 0600 file is used, as on a farm. An existing file key is moved
into the keychain only after it reads back identically, then the file is
removed (Windows rewrites it DPAPI-wrapped instead).
"""
from __future__ import annotations

import base64
import os
import shutil
import subprocess
import sys

SERVICE = "llama-farm-standalone"
_TIMEOUT = 10


class Backend:
    name = "file"

    def get(self, account: str) -> str:
        raise NotImplementedError

    def set(self, account: str, secret: str) -> None:
        raise NotImplementedError


class MacKeychain(Backend):
    name = "macos-keychain"
    tool = "/usr/bin/security"

    def get(self, account):
        r = subprocess.run([self.tool, "find-generic-password", "-s", SERVICE,
                            "-a", account, "-w"], capture_output=True, text=True,
                           timeout=_TIMEOUT)
        return r.stdout.strip() if r.returncode == 0 else ""

    def set(self, account, secret):
        # -U updates in place; the secret is passed on argv only to the
        # system tool (no shell), as Apple's own docs do
        r = subprocess.run([self.tool, "add-generic-password", "-U", "-s", SERVICE,
                            "-a", account, "-w", secret], capture_output=True,
                           text=True, timeout=_TIMEOUT)
        if r.returncode != 0:
            raise OSError(r.stderr.strip() or "security add-generic-password failed")


class SecretService(Backend):
    name = "secret-service"

    def __init__(self, tool: str):
        self.tool = tool

    def get(self, account):
        r = subprocess.run([self.tool, "lookup", "service", SERVICE,
                            "account", account], capture_output=True, text=True,
                           timeout=_TIMEOUT)
        return r.stdout.strip() if r.returncode == 0 else ""

    def set(self, account, secret):
        r = subprocess.run([self.tool, "store", "--label", "Llama Farm local Harness",
                            "service", SERVICE, "account", account],
                           input=secret, capture_output=True, text=True,
                           timeout=_TIMEOUT)
        if r.returncode != 0:
            raise OSError(r.stderr.strip() or "secret-tool store failed")


def detect() -> Backend | None:
    if os.environ.get("FARM_VAULT_KEYCHAIN", "").strip().lower() in ("0", "off", "file"):
        return None
    if sys.platform == "darwin" and os.path.exists(MacKeychain.tool):
        return MacKeychain()
    if sys.platform.startswith("linux"):
        tool = shutil.which("secret-tool")
        if tool and (os.environ.get("DBUS_SESSION_BUS_ADDRESS")
                     or os.environ.get("XDG_RUNTIME_DIR")):
            return SecretService(tool)
    return None


# ------------------------------------------------------------------ DPAPI

DPAPI_PREFIX = "dpapi:"


def _dpapi(data: bytes, protect: bool) -> bytes:  # pragma: no cover - Windows
    import ctypes
    from ctypes import wintypes

    class BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD),
                    ("pbData", ctypes.POINTER(ctypes.c_char))]
    buf = ctypes.create_string_buffer(data, len(data))
    src = BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out = BLOB()
    fn = (ctypes.windll.crypt32.CryptProtectData if protect
          else ctypes.windll.crypt32.CryptUnprotectData)
    ok = (fn(ctypes.byref(src), None, None, None, None, 0, ctypes.byref(out))
          if protect else
          fn(ctypes.byref(src), None, None, None, None, 0, ctypes.byref(out)))
    if not ok:
        raise OSError("DPAPI call failed")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def wrap_file_value(key: str) -> str:
    if os.name != "nt":
        return key
    return DPAPI_PREFIX + base64.b64encode(_dpapi(key.encode(), True)).decode()


def unwrap_file_value(value: str) -> str:
    if value.startswith(DPAPI_PREFIX):
        return _dpapi(base64.b64decode(value[len(DPAPI_PREFIX):]), False).decode()
    return value


# ------------------------------------------------------------------ policy

def resolve(account: str, read_file, write_file, remove_file, generate,
            backend: Backend | None = None) -> tuple[str, str]:
    """(key, where). Keychain first; migrate a file key into it once."""
    kc = backend if backend is not None else detect()
    file_key = ""
    raw = read_file()
    if raw:
        try:
            file_key = unwrap_file_value(raw)
        except OSError:
            file_key = ""
    if kc is not None:
        try:
            key = kc.get(account)
            if key:
                if file_key and file_key != key:
                    # never discard a different key silently
                    return file_key, "file (keychain differs)"
                if file_key:
                    remove_file()
                return key, kc.name
            key = file_key or generate()
            kc.set(account, key)
            if kc.get(account) == key:
                if file_key:
                    remove_file()
                return key, kc.name
        except (OSError, subprocess.SubprocessError):
            pass
    key = file_key or generate()
    if not raw or (os.name == "nt" and not raw.startswith(DPAPI_PREFIX)):
        write_file(wrap_file_value(key))
    return key, "dpapi-file" if os.name == "nt" else "file"
