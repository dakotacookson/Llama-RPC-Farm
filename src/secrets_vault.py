"""Secrets vault: single-.env encrypted storage for sensitive values.

Design (per user request):
- ONE git-ignored `.env` at the project root holds everything sensitive:
  FARM_SALT, HF_TOKEN_ENC, MACHINE_<ID>_AGENT_TOKEN_ENC (vault key: vault_key_path()).
- YAML configs keep only non-secret fields. Machine `password` and
  `settings.yaml:hf_token` are migrated to the vault and cleared.
- At rest nothing sensitive is plaintext: values in `.env` are Fernet
  tokens (AES-128-CBC + HMAC-SHA256). They are decrypted on the fly only
  at the moment of use (remote credential, HF API call, script).
- SHA-256 + salt is used two ways:
  1. `hash_password` / `verify_password` for any future app-login secret
     (one-way fingerprint: SHA-256(salt || password), compare_digest).
  2. Fernet itself authenticates with HMAC-SHA256 under the hood.

Security note: the Fernet key lives in the same `.env` (git-ignored, file
mode 0600). Anyone with read access to `.env` can decrypt — this protects
against accidental leaks (git, logs, screenshots, YAML sharing), not
against a full host compromise. A master-password prompt (key derived via
PBKDF2-HMAC-SHA256, never stored) can be added later for stronger at-rest
protection.
"""
import base64
import hashlib
import hmac
import os
import re
import secrets
import functools
import tempfile
import threading

from runtime_paths import data_dir
BASE_DIR = data_dir()
ENV_PATH = os.path.join(BASE_DIR, ".env")

try:
    from dotenv import load_dotenv as _load_dotenv
    _load_dotenv(ENV_PATH, override=False)
except Exception:
    # lightweight fallback: parse KEY=VALUE lines ourselves
    try:
        if os.path.exists(ENV_PATH):
            with open(ENV_PATH, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    k, v = k.strip(), v.strip().strip('"').strip("'")
                    if k and k not in os.environ:
                        os.environ[k] = v
    except Exception:
        pass

try:
    from cryptography.fernet import Fernet, InvalidToken
except Exception:  # pragma: no cover - import error surfaces at ensure time
    Fernet = None
    InvalidToken = Exception


def _safe_id(machine_id):
    return re.sub(r"[^A-Z0-9]+", "_", str(machine_id or "").upper()).strip("_")


def machine_env_key(machine_id):
    return f"MACHINE_{_safe_id(machine_id)}_PASSWORD_ENC"


def _get_salt_hex():
    s = (os.environ.get("FARM_SALT") or "").strip()
    if not s:
        s = secrets.token_hex(16)
        set_env_value("FARM_SALT", s)
    return s


# ---------------- vault key file ----------------
# The Fernet key used to live in .env next to the ciphertext, so any copy of
# .env (backup, support bundle, synced folder) carried both. It now lives in a
# per-install 0600 file in the user's config directory, outside the project.
# The file name is tied to this vault's path, so several installs for one OS
# user never share or overwrite each other's key. A legacy FARM_SECRET_KEY in
# .env is moved there once (written and read back before .env is touched).
# A real FARM_SECRET_KEY environment variable (not from .env) still wins, for
# deployments that inject the key from a secret manager.

def _config_home():
    override = (os.environ.get("FARM_VAULT_KEY_DIR") or "").strip()
    if override:
        return override
    if os.name == "nt":
        root = os.environ.get("APPDATA") or os.path.expanduser("~")
    elif os.uname().sysname == "Darwin":
        root = os.path.expanduser("~/Library/Application Support")
    else:
        root = (os.environ.get("XDG_CONFIG_HOME")
                or os.path.expanduser("~/.config"))
    return os.path.join(root, "llama-farm")


def vault_key_path():
    tag = hashlib.sha256(
        os.path.abspath(ENV_PATH).encode("utf-8")).hexdigest()[:16]
    return os.path.join(_config_home(), f"vault-{tag}.key")


def _read_key_file(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def _write_key_file(path, key):
    d = os.path.dirname(path)
    os.makedirs(d, mode=0o700, exist_ok=True)
    # Unique temp name: two callers initialising the vault concurrently must
    # not race on one shared "<path>.tmp" (the loser's os.replace then fails
    # with FileNotFoundError). mkstemp + adopt-the-winner makes first use safe.
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".vault-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(key + "\n")
        os.replace(tmp, path)
    except FileNotFoundError:
        # Another initialiser already moved/replaced its temp; keep its key.
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    if not _read_key_file(path):
        raise RuntimeError(f"vault key file did not read back: {path}")


def _env_file_value(name):
    prefix = f"{name}="
    for line in _read_env_lines():
        s = line.strip()
        if s.startswith(prefix):
            return s[len(prefix):].strip().strip('"').strip("'")
    return ""


def _vault_key():
    in_file = _env_file_value("FARM_SECRET_KEY")
    env_key = (os.environ.get("FARM_SECRET_KEY") or "").strip()
    if env_key and env_key != in_file:
        return env_key          # injected by the process environment
    path = vault_key_path()
    file_key = _read_key_file(path)
    if in_file:
        if file_key and file_key != in_file:
            # never overwrite a different key: keep using .env's, loudly
            import logging
            logging.getLogger("secrets_vault").warning(
                "vault key in %s differs from .env; leaving .env key in place",
                path)
            return in_file
        if not file_key:
            _write_key_file(path, in_file)
        delete_env_value("FARM_SECRET_KEY")
        return in_file
    if file_key:
        return file_key
    key = Fernet.generate_key().decode()
    _write_key_file(path, key)
    # Adopt the on-disk key: if a concurrent initialiser won the write race,
    # everyone must agree on ONE key or later decrypts silently fail.
    return _read_key_file(path) or key


_FERNET_CACHE = {}


def _get_fernet():
    if Fernet is None:
        raise RuntimeError("cryptography package is required (pip install -r requirements.txt)")
    # keyed on everything that selects the key, INCLUDING the key file's
    # mtime/size: a rotated/regenerated vault key must invalidate the cache,
    # otherwise a long-running process keeps using the old key and silently
    # writes undecryptable blobs (the legacy-plaintext fallback) into scripts.
    vpath = vault_key_path()
    try:
        st = os.stat(vpath)
        sig = (st.st_mtime_ns, st.st_size)
    except OSError:
        sig = None
    ck = (os.path.abspath(ENV_PATH), os.environ.get("FARM_SECRET_KEY") or "",
          vpath, sig)
    f = _FERNET_CACHE.get(ck)
    if f is None:
        f = Fernet(_vault_key().encode())
        _FERNET_CACHE.clear()
        _FERNET_CACHE[ck] = f
    return f


# ---------------- password hashing (verification only) ----------------
# PBKDF2-HMAC-SHA256 (600k iters, OWASP 2023 guidance level) format:
#   pbkdf2$<iter>$<salt_hex>$<hash_hex>
# Legacy format (plain SHA-256 + farm salt: 'salt$hexdigest') verifies
# transparently — existing logins keep working; the NEXT password save
# upgrades the stored form to PBKDF2 automatically.
_PBKDF2_ITERATIONS = 600_000
_PBKDF2_PREFIX = "pbkdf2"


def hash_password(plain, salt_hex=None):
    """Return 'pbkdf2$<iter>$<salt>$<hash>' (or the legacy
    'salt$hexdigest' shape when a salt is passed explicitly — schema
    callers who pre-compute salts keep their format)."""
    import binascii
    salt_hex = salt_hex or secrets.token_hex(16)
    if salt_hex is not None and salt_hex.__class__ is not str:
        salt_hex = str(salt_hex)
    if salt_hex and _PBKDF2_PREFIX in (salt_hex or ""):
        salt_hex = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", (plain or "").encode(),
        bytes.fromhex(salt_hex), _PBKDF2_ITERATIONS).hex()
    return f"{_PBKDF2_PREFIX}${_PBKDF2_ITERATIONS}${salt_hex}${digest}"


def _hash_legacy(plain, salt_hex):
    """The pre-PBKDF2 scheme: SHA-256(salt || password)."""
    return hashlib.sha256(
        bytes.fromhex(salt_hex) + (plain or "").encode()).hexdigest()


def verify_password(plain, stored):
    import binascii
    import hmac as _hmac
    try:
        stored = (stored or "")
        if stored.startswith("sso$"):
            return False  # single sign-on login: no password exists
        if stored.startswith(f"{_PBKDF2_PREFIX}$"):
            _, iters_s, salt_hex, digest = stored.split("$", 3)
            iters = max(1, min(int(iters_s), 5_000_000))
            expect = hashlib.pbkdf2_hmac(
                "sha256", (plain or "").encode(),
                bytes.fromhex(salt_hex), iters).hex()
            return _hmac.compare_digest(expect, digest)
        # legacy: farm-salt single-pass SHA-256
        salt_hex, digest = stored.split("$", 1)
        expect = _hash_legacy(
            plain, salt_hex or _get_salt_hex())
        return _hmac.compare_digest(expect, digest)
    except Exception:
        return False


# ---------------- reversible Fernet (decrypt-on-the-fly use) ----------------
def encrypt_value(plain):
    if not plain:
        return ""
    return _get_fernet().encrypt(str(plain).encode()).decode()


def decrypt_value(token):
    if not token:
        return ""
    token = token.strip()
    if not token:
        return ""
    try:
        return _get_fernet().decrypt(token.encode()).decode()
    except Exception:
        # legacy plaintext (pre-migration): return as-is so old .env still works
        return token


def _looks_fernet(value):
    """True when a value is still a Fernet blob (i.e. decryption failed and
    the legacy-plaintext fallback returned the ciphertext). Callers must not
    treat a blob as a usable secret — writing it into a launch script yields
    a 401 that looks like the model 'crashing' on startup."""
    return (isinstance(value, str) and value.startswith("gAAAAA")
            and len(value) >= 80)


# ---------------- .env read/write ----------------
def _read_env_lines():
    if not os.path.exists(ENV_PATH):
        return []
    with open(ENV_PATH, "r", encoding="utf-8") as f:
        return f.readlines()


# One writer at a time for .env: logins (sessions), saved API keys and machine
# tokens all rewrite the same file; unlocked, two at once both read the old
# file and the later write drops the earlier change (and they shared a temp
# file). Re-entrant so helpers may nest.
_ENV_LOCK = threading.RLock()


def _locked_env(fn):
    @functools.wraps(fn)
    def wrapper(*a, **k):
        with _ENV_LOCK:
            return fn(*a, **k)
    return wrapper


@_locked_env
def set_env_value(key, value):
    """Upsert KEY=VALUE in the single .env (mode 0600). Updates os.environ."""
    os.environ[key] = value
    lines = _read_env_lines()
    prefix = f"{key}="
    out, found = [], False
    for line in lines:
        if line.strip().startswith(prefix):
            out.append(f"{key}={value}\n")
            found = True
        else:
            out.append(line)
    if not found:
        if out and not out[-1].endswith("\n"):
            out[-1] += "\n"
        out.append(f"{key}={value}\n")
    tmp = ENV_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.writelines(out)
    os.replace(tmp, ENV_PATH)
    try:
        os.chmod(ENV_PATH, 0o600)
    except Exception:
        pass


@_locked_env
def delete_env_value(key):
    os.environ.pop(key, None)
    if not os.path.exists(ENV_PATH):
        return
    prefix = f"{key}="
    out = [l for l in _read_env_lines() if not l.strip().startswith(prefix)]
    tmp = ENV_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.writelines(out)
    os.replace(tmp, ENV_PATH)


# ---------------- machine passwords ----------------
@_locked_env
def purge_legacy_machine_passwords():
    """Delete MACHINE_<ID>_PASSWORD_ENC entries. They held SSH logins for the
    retired shell transport; nothing reads them, so keeping them only keeps
    credentials at rest. Returns the number removed."""
    if not os.path.exists(ENV_PATH):
        return 0
    pat = re.compile(r"^MACHINE_[A-Z0-9_]+_PASSWORD_ENC=")
    lines = _read_env_lines()
    keep = [l for l in lines if not pat.match(l.strip())]
    removed = len(lines) - len(keep)
    if removed:
        tmp = ENV_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.writelines(keep)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, ENV_PATH)
    for k in [k for k in os.environ if re.match(r"^MACHINE_[A-Z0-9_]+_PASSWORD_ENC$", k)]:
        os.environ.pop(k, None)
    return removed

def machine_agent_env_key(machine_id):
    return f"MACHINE_{_safe_id(machine_id)}_AGENT_TOKEN_ENC"


def set_machine_agent_token(machine_id, plain):
    """Encrypt + store this machine's peer-agent token. Empty clears it."""
    key = machine_agent_env_key(machine_id)
    if plain:
        set_env_value(key, encrypt_value(plain))
    else:
        delete_env_value(key)


def get_machine_agent_token(machine, allow_farm=True):
    """Peer-agent token for a machine: per-machine vault entry, then (unless
    allow_farm=False) the legacy farm-wide entry, then env overrides."""
    mid = (machine or {}).get("id") or (machine or {}).get("name") or ""
    enc = (os.environ.get(machine_agent_env_key(mid)) or "").strip()
    if enc:
        try:
            val = decrypt_value(enc)
        except Exception:
            return ""
        return "" if _looks_fernet(val) else val
    env = (os.environ.get("FARM_AGENT_TOKEN")
           or os.environ.get("AGENT_TOKEN") or "").strip()
    if env:
        return env
    if not allow_farm:
        return ""
    enc = (os.environ.get("AGENT_TOKEN_ENC") or "").strip()
    if enc:
        try:
            val = decrypt_value(enc)
        except Exception:
            return ""
        return "" if _looks_fernet(val) else val
    return ""


def machine_agent_token_stored(machine):
    """True only when this machine has its OWN readable vault token.

    Unlike ``machine_agent_token_set``/``get_machine_agent_token`` this does
    not fall back to the farm token. Callers that must not overwrite a
    legacy per-machine token use this to distinguish "stored" from
    "authenticatable via the farm token". A corrupt/unreadable entry counts
    as not stored so a legacy value can replace it.
    """
    mid = (machine or {}).get("id") or (machine or {}).get("name") or ""
    enc = (os.environ.get(machine_agent_env_key(mid)) or "").strip()
    if not enc:
        return False
    try:
        val = decrypt_value(enc)
    except Exception:
        return False
    return bool(val) and not _looks_fernet(val)


def machine_agent_token_set(machine):
    return bool(get_machine_agent_token(machine))


# ---------------- HF token ----------------
def get_hf_token():
    for k in ("HF_TOKEN", "HUGGING_FACE_HUB_TOKEN", "HF_API_TOKEN"):
        v = (os.environ.get(k) or "").strip()
        if v and not v.startswith("gAAAAA"):
            return v  # operator-provided plaintext env wins
    enc = (os.environ.get("HF_TOKEN_ENC") or "").strip()
    if enc:
        return decrypt_value(enc)
    return ""


def set_hf_token(plain):
    if plain and plain.strip():
        set_env_value("HF_TOKEN_ENC", encrypt_value(plain.strip()))
    else:
        delete_env_value("HF_TOKEN_ENC")


def hf_token_set():
    return bool(get_hf_token().strip())


# ---------------- Farm upstream key (model servers) ----------------
# Every llama-server the farm launches requires this key (LLAMA_API_KEY), and the gateway sends it on
# each request it forwards. Without it a model server listening on the LAN answers anyone who can
# reach its port, past every access key, grant and quota. Generated once, kept in the vault.

UPSTREAM_KEY_ENV = "FARM_UPSTREAM_KEY_ENC"
_UPSTREAM_KEY = None


def upstream_key(create=True):
    """The farm's own model-server key; created on first use. '' when the vault cannot be read."""
    global _UPSTREAM_KEY
    if _UPSTREAM_KEY:
        return _UPSTREAM_KEY
    plain = (os.environ.get("FARM_UPSTREAM_KEY") or "").strip()
    if not plain:
        enc = (_env_file_value(UPSTREAM_KEY_ENV) or os.environ.get(UPSTREAM_KEY_ENV) or "").strip()
        if enc:
            try:
                plain = decrypt_value(enc)
            except Exception:
                plain = ""
            if not plain or plain == enc or _looks_fernet(plain):
                return ""  # a vault we cannot read must not mint a second key
        elif create:
            import secrets as _secrets
            plain = "sk-farm-up-" + _secrets.token_urlsafe(32)
            set_env_value(UPSTREAM_KEY_ENV, encrypt_value(plain))
            os.environ[UPSTREAM_KEY_ENV] = encrypt_value(plain)
    _UPSTREAM_KEY = plain or None
    return plain or ""


# ---------------- Ollama Cloud (Assistant-only provider) ----------------
def _ollama_user_env(owner):
    safe = re.sub(r"[^A-Z0-9]+", "_", str(owner or "").upper()).strip("_")
    return f"OLLAMA_USER_{safe}_API_KEY_ENC"


def get_ollama_api_key(owner=""):
    if owner:
        enc = (os.environ.get(_ollama_user_env(owner)) or "").strip()
        return decrypt_value(enc) if enc else ""
    v = (os.environ.get("OLLAMA_API_KEY") or "").strip()
    if v and not v.startswith("gAAAAA"):
        return v  # operator-provided plaintext env wins
    enc = (os.environ.get("OLLAMA_API_KEY_ENC") or "").strip()
    if enc:
        return decrypt_value(enc)
    return ""


def set_ollama_api_key(plain, owner=""):
    key = _ollama_user_env(owner) if owner else "OLLAMA_API_KEY_ENC"
    if plain and plain.strip():
        set_env_value(key, encrypt_value(plain.strip()))
    else:
        delete_env_value(key)


def ollama_api_key_set(owner=""):
    return bool(get_ollama_api_key(owner).strip())


# ---------------- farm web logins (users -> api key identity) -------------
# LOGIN_<NAME>_PASS     salted SHA-256 hash (hash_password) of the web
#                       login password for farm user <NAME>
# LOGIN_<NAME>_KEY      the Fernet-ENCRYPTED access key token that this
#                       login maps to (the same token clients can also
#                       use directly as Bearer on :8090)
# LOGIN_<NAME>_ADMIN    "1" if an admin identity
# WEB_SESSION_<hex>     encrypted "{user}|{expiry_iso}" session records —
#                       survive daemon restarts (nothing in memory)

def _login_env_key(name):
    n = re.sub(r"[^A-Z0-9]+", "_", str(name or "").upper()).strip("_")
    return f"LOGIN_{n}"

def set_web_login(name, password, access_key_token, admin=False):
    """Create/update a farm web login: salted-hash the password
    (never stored plaintext), encrypt the access-key mapping."""
    k = _login_env_key(name)
    if password:
        set_env_value(f"{k}_PASS", hash_password(password))
    if access_key_token:
        set_env_value(f"{k}_KEY", encrypt_value(access_key_token))
    set_env_value(f"{k}_ADMIN", "1" if admin else "0")

def get_web_login(name):
    """{hash, key, admin} for a login name or None if not set up."""
    reload_env()
    k = _login_env_key(name)
    h = os.environ.get(f"{k}_PASS") or ""
    key = decrypt_value(os.environ.get(f"{k}_KEY") or "")
    admin = (os.environ.get(f"{k}_ADMIN") or "0") == "1"
    if not h:
        return None
    return {"hash": h, "key": key, "admin": admin}

def web_login_exists(name):
    return bool(os.environ.get(f"{_login_env_key(name)}_PASS"))

def list_web_logins():
    out = []
    seen = set()
    for k in os.environ:
        if k.startswith("LOGIN_") and k.endswith("_PASS"):
            out.append(k[len("LOGIN_"):-len("_PASS")].lower())
            seen.add(k)
    return sorted(out)

_SESSION_MAX_AGE = 30 * 24 * 3600
_SESSION_HASH_PREFIX = "WEB_SESSION_H"


def _session_env_key(sid):
    """Vault entry name for a session id. The raw sid is the bearer
    credential, so it is never stored: only SHA-256(sid). (Earlier builds
    used WEB_SESSION_<raw sid>; anyone who could list the vault's variable
    names could replay those cookies. Such entries no longer resolve and are
    removed by purge_web_sessions.)"""
    digest = hashlib.sha256(str(sid or "").encode()).hexdigest()[:48]
    return f"{_SESSION_HASH_PREFIX}{digest}"


def purge_web_sessions():
    """Drop legacy raw-sid session entries and expired hashed ones in one
    vault rewrite. Returns the number removed."""
    import datetime as _dt
    if not os.path.exists(ENV_PATH):
        return 0
    keep, removed = [], []
    now = _dt.datetime.now()
    for line in _read_env_lines():
        s = line.strip()
        key = s.split("=", 1)[0] if "=" in s else ""
        if not key.startswith("WEB_SESSION_"):
            keep.append(line)
            continue
        drop = not key.startswith(_SESSION_HASH_PREFIX)
        if not drop:
            val = decrypt_value(s.split("=", 1)[1].strip().strip('"\''))
            try:
                created = _dt.datetime.fromisoformat(val.split("|", 1)[1])
                drop = (now - created).total_seconds() > _SESSION_MAX_AGE
            except Exception:
                drop = True
        if drop:
            removed.append(key)
        else:
            keep.append(line)
    if removed:
        tmp = ENV_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.writelines(keep)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, ENV_PATH)
        for k in removed:
            os.environ.pop(k, None)
    return len(removed)


def set_web_session(sid, user, ttl_hours=24*30):
    """Store an encrypted session record. Long-lived (30d) so browser
    restarts keep their identity; revocable by deleting the record."""
    import datetime as _dt
    try:
        purge_web_sessions()
    except Exception:
        pass
    blob = f"{user}|{(_dt.datetime.now().isoformat())}"
    enc = encrypt_value(blob)
    set_env_value(_session_env_key(sid), enc)
    _ = ttl_hours  # expiry is enforced by record age via verify below

def reload_env():
    """Re-read .env into os.environ. The gateway is a long-lived process
    while the farm app keeps WRITING the vault (new logins, sessions,
    rotated keys) — env was snapshotted at import, so session/cookie
    resolution silently went stale until restart (401s with valid
    grants). override=False: real env vars still win."""
    try:
        from dotenv import load_dotenv as _load_dotenv
        _load_dotenv(ENV_PATH, override=False)
    except Exception:
        try:
            if os.path.exists(ENV_PATH):
                with open(ENV_PATH, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line or line.startswith("#") or "=" not in line:
                            continue
                        k, v = line.split("=", 1)
                        k, v = k.strip(), v.strip().strip('"').strip("'")
                        if k and k not in os.environ:
                            os.environ[k] = v
        except Exception:
            pass


def get_web_session(sid):
    """Resolve sid -> user name; None for unknown/garbage."""
    import datetime as _dt, json as _json
    reload_env()
    if not sid:
        return None
    key = _session_env_key(sid)
    val = decrypt_value(os.environ.get(key) or "")
    if not val or "|" not in val:
        return None
    user, created = val.split("|", 1)
    try:
        age = _dt.datetime.now() - _dt.datetime.fromisoformat(created)
        if age.total_seconds() > _SESSION_MAX_AGE:
            delete_env_value(key)
            return None
    except Exception:
        pass
    return user.strip()

def delete_web_session(sid):
    if sid:
        delete_env_value(_session_env_key(sid))


@_locked_env
def end_web_sessions(users):
    """Sign these logins out everywhere: drop every session record that belongs to one of them (names
    compared the way the vault spells them). Returns how many sessions ended."""
    want = {_login_env_key(u) for u in (users or ()) if u}
    if not want or not os.path.exists(ENV_PATH):
        return 0
    keep, removed = [], []
    for line in _read_env_lines():
        s = line.strip()
        key = s.split("=", 1)[0] if "=" in s else ""
        if key.startswith("WEB_SESSION_"):
            val = decrypt_value(s.split("=", 1)[1].strip().strip('"\''))
            if val and "|" in val and _login_env_key(val.split("|", 1)[0].strip()) in want:
                removed.append(key)
                continue
        keep.append(line)
    if removed:
        tmp = ENV_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.writelines(keep)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, ENV_PATH)
        for k in removed:
            os.environ.pop(k, None)
    return len(removed)


@_locked_env
def delete_web_login(name):
    """Remove a login row (its password hash, key mapping and admin flag)."""
    k = _login_env_key(name)
    for suffix in ("_PASS", "_KEY", "_ADMIN"):
        delete_env_value(k + suffix)


# ---------------- farm-wide agent token (one token for all agents) ---------
def auto_index_env_key(owner):
    return f"AUTO_INDEX_{_safe_id(owner)}_KEY_ENC"


def set_auto_index_key(owner, plain):
    """Store the caller's access key for background auto-reindex."""
    key = auto_index_env_key(owner)
    if plain:
        set_env_value(key, encrypt_value(plain))
    else:
        delete_env_value(key)


def get_auto_index_key(owner):
    enc = (os.environ.get(auto_index_env_key(owner)) or "").strip()
    if not enc:
        return ""
    try:
        val = decrypt_value(enc)
    except Exception:
        return ""
    return "" if _looks_fernet(val) else val


def set_farm_agent_token(plain):
    """Shared token used by every agent when no per-machine token is set."""
    if plain and plain.strip():
        set_env_value("AGENT_TOKEN_ENC", encrypt_value(plain.strip()))
    else:
        delete_env_value("AGENT_TOKEN_ENC")


def farm_agent_token_set():
    return bool((os.environ.get("AGENT_TOKEN_ENC") or "").strip())


def get_farm_agent_token():
    enc = (os.environ.get("AGENT_TOKEN_ENC") or "").strip()
    if not enc:
        return ""
    val = decrypt_value(enc)
    return "" if _looks_fernet(val) else val

