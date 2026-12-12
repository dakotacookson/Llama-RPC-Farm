"""Agent configuration (env + CLI)."""
from dataclasses import dataclass, field
import hashlib
import os
import shutil
import uuid
import sys
from pathlib import Path

DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 8198
DEFAULT_DISCOVERY_PORT = 8199


def env_file_path() -> Path:
    """Where the agent token digest lives.

    Windows uses a machine-wide path (ProgramData) so a boot-start SYSTEM
    task and an interactive logon see the SAME digest. Per-user APPDATA made
    a reboot come up unpaired (401) once the task ran as another account.
    """
    override = str(os.environ.get("PEER_AGENT_ENV_FILE") or "").strip()
    if override:
        return Path(override).expanduser()
    if os.name == "nt":
        base = os.environ.get("PROGRAMDATA") or r"C:\ProgramData"
        return Path(base) / "llama-peer-agent" / "agent.env"
    base = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    return base / "llama-peer-agent" / "agent.env"


def _legacy_env_paths() -> list:
    """Old per-user locations to migrate from (APPDATA / home / exe dir)."""
    cands = []
    if os.name == "nt":
        for base in (os.environ.get("APPDATA"),
                     os.environ.get("LOCALAPPDATA"),
                     os.environ.get("USERPROFILE")):
            if base:
                cands.append(Path(base) / "llama-peer-agent" / "agent.env")
        if getattr(sys, "frozen", False):
            try:
                cands.append(Path(sys.executable).resolve().parent
                             / "agent.env")
            except OSError:
                pass
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME")
                    or (Path.home() / ".config"))
        cands.append(base / "llama-peer-agent" / "agent.env")
    return cands


def _ensure_env_file() -> Path:
    """Return the token file, copying a legacy per-user digest if needed."""
    p = env_file_path()
    try:
        if p.exists():
            return p
    except OSError:
        return p
    for old in _legacy_env_paths():
        try:
            if old == p or not old.exists():
                continue
            p.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(old, p)
            try:
                os.chmod(p, 0o600)
            except OSError:
                pass
            return p
        except OSError:
            continue
    return p


def load_env_file() -> None:
    """Load PEER_AGENT_* values written by pairing/install; real env wins."""
    try:
        for line in _ensure_env_file().read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v
    except OSError:
        pass


def token_digest(token: str) -> str:
    return hashlib.sha256((token or "").encode("utf-8")).hexdigest()


def save_token(token: str) -> None:
    """Persist a one-way token digest for services (agent.env, 0600).

    The agent only needs to verify the bearer token, so the reusable
    plaintext secret is never kept on the peer after enrollment/rotation.
    """
    p = _ensure_env_file()
    p.parent.mkdir(parents=True, exist_ok=True)
    lines = []
    try:
        for line in p.read_text(encoding="utf-8").splitlines():
            if not line.strip().startswith(("PEER_AGENT_TOKEN=",
                                             "PEER_AGENT_TOKEN_SHA256=")):
                lines.append(line)
    except OSError:
        pass
    lines.append(f"PEER_AGENT_TOKEN_SHA256={token_digest(token)}")
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass


def migrate_plaintext_env_file() -> str:
    """Move a legacy agent.env plaintext token to a digest in place.

    Returns the plaintext token so a running config can authenticate this
    boot; the value is not written back to disk.
    """
    p = _ensure_env_file()
    try:
        lines = p.read_text(encoding="utf-8").splitlines()
    except OSError:
        return ""
    token = ""
    out = []
    changed = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("PEER_AGENT_TOKEN="):
            token = stripped.split("=", 1)[1].strip().strip('"').strip("'")
            changed = True
        elif stripped.startswith("PEER_AGENT_TOKEN_SHA256="):
            continue
        else:
            out.append(line)
    if not changed:
        return ""
    if token:
        out.append(f"PEER_AGENT_TOKEN_SHA256={token_digest(token)}")
    try:
        p.write_text("\n".join(out).rstrip() + "\n", encoding="utf-8")
        os.chmod(p, 0o600)
    except OSError:
        pass
    return token


def _int_env(name, default):
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as e:
        raise ValueError(f"{name} must be an integer, got {raw!r}") from e


@dataclass
class AgentConfig:
    token: str
    token_hash: str = ""
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    rpc_bin: str = ""
    llama_bin: str = ""
    log_dir: str = ""
    state_dir: str = ""
    model_roots: list[str] = field(default_factory=list)
    file_roots: list[str] = field(default_factory=list)
    discovery: bool = True
    discovery_host: str = DEFAULT_HOST
    discovery_port: int = DEFAULT_DISCOVERY_PORT
    user_home: str = ""

    @classmethod
    def from_env(cls, token=None, host=None, port=None, rpc_bin=None,
                 llama_bin=None, log_dir=None, state_dir=None,
                 model_roots=None, discovery=None, discovery_host=None,
                 discovery_port=None, file_roots=None, user_home=None):
        roots = list(model_roots or [])
        if not roots:
            roots = [p for p in (os.environ.get("PEER_AGENT_MODEL_ROOTS") or "")
                     .split(os.pathsep) if p]
        raw_token = (token if token is not None
                     else (os.environ.get("PEER_AGENT_TOKEN")
                           or os.environ.get("AGENT_TOKEN") or ""))
        digest = (os.environ.get("PEER_AGENT_TOKEN_SHA256") or "").strip()
        return cls(
            token=raw_token,
            token_hash=digest or (token_digest(raw_token) if raw_token else ""),
            host=(host if host is not None
                  else os.environ.get("PEER_AGENT_HOST") or DEFAULT_HOST),
            port=(int(port) if port is not None
                  else _int_env("PEER_AGENT_PORT", DEFAULT_PORT)),
            rpc_bin=(rpc_bin if rpc_bin is not None
                     else os.environ.get("PEER_AGENT_RPC_BIN") or ""),
            llama_bin=(llama_bin if llama_bin is not None
                       else os.environ.get("PEER_AGENT_LLAMA_BIN") or ""),
            log_dir=(log_dir if log_dir is not None
                     else os.environ.get("PEER_AGENT_LOG_DIR") or ""),
            state_dir=(state_dir if state_dir is not None
                       else os.environ.get("PEER_AGENT_STATE_DIR") or ""),
            model_roots=roots,
            file_roots=list(file_roots or [
                p for p in (os.environ.get("PEER_AGENT_FILE_ROOTS") or "")
                .split(os.pathsep) if p]),
            discovery=(bool(discovery) if discovery is not None else
                       (os.environ.get("PEER_AGENT_DISCOVERY") or "1").lower()
                       not in ("0", "false", "no", "off")),
            discovery_host=(discovery_host if discovery_host is not None
                            else os.environ.get("PEER_AGENT_DISCOVERY_HOST")
                            or DEFAULT_HOST),
            discovery_port=(int(discovery_port) if discovery_port is not None
                            else _int_env("PEER_AGENT_DISCOVERY_PORT",
                                          DEFAULT_DISCOVERY_PORT)),
            user_home=(user_home if user_home is not None
                       else os.environ.get("PEER_AGENT_USER_HOME") or ""),
        )


def ensure_dirs(config: "AgentConfig") -> None:
    """Create the log/state dirs the agent writes into on first use.

    A freshly installed standalone agent starts with no ~/.cache tree;
    the writers already mkdir lazily, but doing it at startup makes the
    install self-contained and surfaces permission problems early.
    """
    log_dir = Path(config.log_dir).expanduser() if config.log_dir else Path.home()
    state_dir = (Path(config.state_dir).expanduser() if config.state_dir
                 else Path.home() / ".cache" / "llama-wrapper")
    for path in (log_dir, state_dir):
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass


def agent_id(config: "AgentConfig") -> str:
    """Stable per-install identity that survives IP/MAC changes.

    Persisted under the agent state dir; generated once. This is the
    identity discovery/healing matches on when a NIC MAC changes.
    """
    base = (Path(config.state_dir).expanduser() if config.state_dir
            else Path.home() / ".cache" / "llama-wrapper")
    try:
        base.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    p = base / "agent.id"
    try:
        val = p.read_text(encoding="utf-8").strip()
        if len(val) >= 16:
            return val
    except OSError:
        pass
    val = uuid.uuid4().hex
    try:
        p.write_text(val + "\n", encoding="utf-8")
        os.chmod(p, 0o600)
    except OSError:
        pass
    return val
