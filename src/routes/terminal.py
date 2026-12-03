"""Local agent terminal: xterm.js <-> real PTY for OpenCode / Hermes.

Security model (this spawns real processes, so be strict):
  - admin-only + the default-deny WS gate (IpGateMiddleware) in front;
  - fixed agent allowlist (no arbitrary command/shell);
  - cwd confined to configured roots (default: $HOME);
  - disabled with FARM_TERMINAL_DISABLE=1.

Sessions persist across browser refreshes: a session id is reused on
reconnect and a bounded ring buffer of recent PTY output is replayed.
"""
import asyncio
import os
import shutil
import struct
import subprocess
import sys
import time
import uuid

from fastapi import APIRouter, HTTPException, WebSocket

import access
import settings_store

try:  # POSIX only
    import fcntl
    import pty
    import termios
    _PTY_OK = True
except Exception:  # pragma: no cover - Windows
    _PTY_OK = False

router = APIRouter()

DEFAULT_AGENTS = {
    # LRF Harness is the farm-native terminal client and should be the
    # default option in Code Terminals. It uses this host's local farm URL
    # and shared login state, so no extra key/URL setup is needed.
    "lfr": ["lrf"],
    "opencode": ["opencode"],
    # bare `hermes` opens the web dashboard; `hermes chat` is the TUI
    "hermes": ["hermes", "chat"],
    # ---- connect-only options (no auto-install; users install these) ----
    "openclaw": ["openclaw"],
    "pi": ["pi"],
    "claude": ["claude"],
    "codex": ["codex"],
    "gemini": ["gemini"],
    "aider": ["aider"],
    "goose": ["goose", "session"],
    "crush": ["crush"],
    "amp": ["amp"],
    "qwen": ["qwen"],
    "cursor-agent": ["cursor-agent"],
}

DEFAULT_LABELS = {
    "lfr": "LRF Harness",
    "opencode": "OpenCode",
    "hermes": "Hermes Agent",
    "openclaw": "OpenClaw",
    "pi": "Pi",
    "claude": "Claude Code",
    "codex": "Codex CLI",
    "gemini": "Gemini CLI",
    "aider": "Aider",
    "goose": "Goose",
    "crush": "Crush",
    "amp": "Amp",
    "qwen": "Qwen Code",
    "cursor-agent": "Cursor Agent",
}

# Installers run ONLY for the entries below that have a `command`; the rest
# are connect-only (a docs link, no Install button). Buttons in the UI run
# these server-side allowlisted commands in a PTY when an agent is missing.
DEFAULT_INSTALL = {
    "opencode": {
        "label": "OpenCode",
        "url": "https://opencode.ai/docs/",
        "hint": "Official curl installer (or: npm i -g opencode-ai@latest)",
        "command": ["bash", "-lc",
                    "curl -fsSL https://opencode.ai/install | bash"],
        "config_dirs": ["~/.config/opencode", "~/.local/share/opencode"],
    },
    "hermes": {
        "label": "Hermes Agent",
        "url": "https://hermes-agent.nousresearch.com/docs/getting-started/installation",
        "hint": "Official CLI installer from Nous Research",
        "command": ["bash", "-lc",
                    "curl -fsSL https://hermes-agent.nousresearch.com/install.sh | bash"],
        "config_dirs": ["~/.hermes"],
    },
    # connect-only: docs links, deliberately NO command (no auto-install)
    "openclaw": {"label": "OpenClaw", "url": "https://docs.openclaw.ai/install",
                 "hint": "Install OpenClaw yourself, then Refresh"},
    "pi": {"label": "Pi", "url": "https://pi.dev/docs/latest/usage",
           "hint": "Install Pi yourself, then Refresh"},
    "claude": {"label": "Claude Code",
               "url": "https://docs.anthropic.com/en/docs/claude-code/setup",
               "hint": "Install Claude Code yourself, then Refresh"},
    "codex": {"label": "Codex CLI", "url": "https://github.com/openai/codex",
              "hint": "Install Codex CLI yourself, then Refresh"},
    "gemini": {"label": "Gemini CLI",
               "url": "https://github.com/google-gemini/gemini-cli",
               "hint": "Install Gemini CLI yourself, then Refresh"},
    "aider": {"label": "Aider", "url": "https://aider.chat/docs/install.html",
              "hint": "Install Aider yourself, then Refresh"},
    "goose": {"label": "Goose",
              "url": "https://block.github.io/goose/docs/getting-started/installation",
              "hint": "Install Goose yourself, then Refresh"},
    "crush": {"label": "Crush", "url": "https://github.com/charmbracelet/crush",
              "hint": "Install Crush yourself, then Refresh"},
    "amp": {"label": "Amp", "url": "https://ampcode.com",
            "hint": "Install Amp yourself, then Refresh"},
    "qwen": {"label": "Qwen Code", "url": "https://github.com/QwenLM/qwen-code",
             "hint": "Install Qwen Code yourself, then Refresh"},
    "cursor-agent": {"label": "Cursor Agent", "url": "https://cursor.com/cli",
                     "hint": "Install Cursor Agent yourself, then Refresh"},
}
_BUFFER_MAX = 256 * 1024
_IDLE_DEFAULT = 3600
_SECRET_KEYS = {
    "FARM_SECRET_KEY", "FARM_SALT", "HF_TOKEN_ENC", "AGENT_TOKEN_ENC",
}


def _settings() -> dict:
    try:
        import yaml
        with open(settings_store.SETTINGS_FILE, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _merge_install(t: dict) -> dict:
    out = {}
    configured = t.get("install") if isinstance(t.get("install"), dict) else {}
    for name, base in DEFAULT_INSTALL.items():
        entry = dict(base)
        extra = configured.get(name)
        if isinstance(extra, dict):
            for key in ("label", "url", "hint", "config_dirs"):
                if extra.get(key) is not None:
                    entry[key] = extra[key]
            cmd = extra.get("command")
            if cmd:
                entry["command"] = [cmd] if isinstance(cmd, str) else list(cmd)
        out[name] = entry
    return out


def _find_exe(name: str):
    """PATH first, then the usual per-user install locations."""
    found = shutil.which(name)
    if found:
        return found
    for d in ("~/.opencode/bin", "~/.local/bin", "~/.bun/bin",
              "~/.cargo/bin", "~/.hermes/hermes-agent/.hermes/bin"):
        cand = os.path.expanduser(os.path.join(d, name))
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def _agent_info(agent: str, cfg: dict) -> dict:
    argv = cfg["agents"][agent]
    exe = _find_exe(argv[0])
    inst = (cfg.get("install") or {}).get(agent) or {}
    dirs = inst.get("config_dirs") or []
    configured = any(os.path.isdir(os.path.expanduser(str(d))) for d in dirs)
    return {
        "id": agent,
        "label": inst.get("label") or DEFAULT_LABELS.get(agent) or agent,
        "installed": bool(exe),
        "path": exe or "",
        "configured": configured,
        "argv": argv,
        "install": {
            "url": inst.get("url", ""),
            "hint": inst.get("hint", ""),
            "preview": " ".join(str(x) for x in (inst.get("command") or [])),
            "available": bool(inst.get("command")),
        },
    }


def _config() -> dict:
    t = _settings().get("terminal") or {}
    if not isinstance(t, dict):
        t = {}
    enabled = bool(t.get("enabled", True))
    if str(os.environ.get("FARM_TERMINAL_DISABLE") or "").lower() in (
            "1", "true", "yes", "on"):
        enabled = False
    agents = t.get("agents") if isinstance(t.get("agents"), dict) else {}
    merged = {}
    for name, spec in {**DEFAULT_AGENTS, **agents}.items():
        if isinstance(spec, str):
            spec = [spec]
        if isinstance(spec, list) and spec:
            merged[str(name)] = [str(x) for x in spec]
    roots = t.get("roots")
    if not isinstance(roots, list) or not roots:
        env = os.environ.get("FARM_TERMINAL_ROOTS") or ""
        roots = [p for p in env.split(os.pathsep) if p] or ["~"]
    roots = [os.path.realpath(os.path.expanduser(str(r))) for r in roots]
    try:
        idle = int(t.get("idle_seconds") or _IDLE_DEFAULT)
    except Exception:
        idle = _IDLE_DEFAULT
    return {"enabled": enabled, "agents": merged, "roots": roots,
            "idle": max(60, idle), "install": _merge_install(t)}


def _resolve_cwd(path: str, roots: list) -> str:
    if not path:
        path = roots[0]
    p = os.path.realpath(os.path.expanduser(str(path)))
    for root in roots:
        if p == root or p.startswith(root + os.sep):
            if os.path.isdir(p):
                return p
            raise ValueError(f"not a directory: {p}")
    raise ValueError("cwd is outside the allowed terminal roots")


def _spawn_env() -> dict:
    env = {}
    for k, v in os.environ.items():
        if k in _SECRET_KEYS or (k.startswith("MACHINE_") and k.endswith("_ENC")):
            continue
        env[k] = v
    env["TERM"] = "xterm-256color"
    env["COLORTERM"] = "truecolor"
    return env


def _winsize(fd, cols, rows):
    fcntl.ioctl(fd, termios.TIOCSWINSZ,
                struct.pack("HHHH", max(1, rows), max(1, cols), 0, 0))


class PtySession:
    def __init__(self, argv, cwd, cols=120, rows=32, agent="", installed=False):
        self.id = uuid.uuid4().hex
        self.argv = list(argv)
        self.cwd = cwd
        self.agent = agent
        self.installed = installed
        self.ws = None
        self.buffer = bytearray()
        self.last_active = time.time()
        self.exited = False
        self.master, slave = pty.openpty()
        try:
            _winsize(slave, cols, rows)
            os.set_blocking(self.master, False)
            self.proc = subprocess.Popen(
                argv, cwd=cwd, stdin=slave, stdout=slave, stderr=slave,
                env=_spawn_env(), start_new_session=True, close_fds=True)
        finally:
            os.close(slave)
        self.loop = asyncio.get_running_loop()
        self.loop.add_reader(self.master, self._on_readable)

    def _on_readable(self):
        try:
            data = os.read(self.master, 65536)
        except (BlockingIOError, InterruptedError):
            return
        except OSError:
            data = b""
        if not data:
            self._close()
            return
        self.buffer.extend(data)
        if len(self.buffer) > _BUFFER_MAX:
            del self.buffer[:len(self.buffer) - _BUFFER_MAX]
        if self.ws is not None:
            assert self.loop is not None
            self.loop.create_task(self._send(data))

    async def _send(self, data: bytes):
        ws = self.ws
        if ws is None:
            return
        try:
            await ws.send_bytes(data)
        except Exception:
            self.ws = None

    async def _notify_exit(self):
        ws = self.ws
        if ws is None:
            return
        try:
            await ws.send_json({"type": "exited"})
        except Exception:
            pass

    async def attach(self, ws):
        self.ws = ws
        self.last_active = time.time()
        if self.buffer:
            try:
                await ws.send_bytes(bytes(self.buffer))
            except Exception:
                self.ws = None

    def detach(self):
        self.ws = None
        self.last_active = time.time()

    def write(self, data: bytes):
        if self.exited:
            return
        self.last_active = time.time()
        try:
            os.write(self.master, data)
        except OSError:
            self._close()

    def resize(self, cols, rows):
        try:
            _winsize(self.master, int(cols), int(rows))
        except Exception:
            pass

    def _close(self):
        if self.exited:
            return
        self.exited = True
        try:
            self.loop.remove_reader(self.master)
        except Exception:
            pass
        try:
            os.close(self.master)
        except Exception:
            pass
        if self.ws is not None:
            try:
                self.loop.create_task(self._notify_exit())
            except Exception:
                pass

    def kill(self):
        self._close()
        try:
            os.killpg(os.getpgid(self.proc.pid), 15)  # SIGTERM
        except Exception:
            try:
                self.proc.terminate()
            except Exception:
                pass


_SESSIONS: dict[str, PtySession] = {}


def _sweep(idle: int):
    now = time.time()
    for sid, s in list(_SESSIONS.items()):
        if s.ws is None and (s.exited or (now - s.last_active) > idle):
            s.kill()
            _SESSIONS.pop(sid, None)


def _spawn_session(session_id, agent, argv, cwd, cols, rows,
                   require_exe=True, installed=False):
    if session_id and session_id in _SESSIONS:
        s = _SESSIONS[session_id]
        if not s.exited and s.cwd == cwd:
            return s, True
        s.kill()
        _SESSIONS.pop(session_id, None)
    argv = list(argv)
    if require_exe:
        exe = _find_exe(argv[0])
        if not exe:
            raise ValueError(f"'{argv[0]}' is not installed / not found")
        argv = [exe, *argv[1:]]
    s = PtySession(argv, cwd, cols, rows, agent=agent, installed=installed)
    _SESSIONS[s.id] = s
    return s, False


def _status_payload() -> dict:
    cfg = _config()
    agents = [_agent_info(a, cfg) for a in cfg["agents"]]
    sessions = [{
        "id": s.id, "agent": s.agent, "cwd": s.cwd,
        "alive": not s.exited, "attached": s.ws is not None,
        "installer": bool(getattr(s, "installed", False)),
    } for s in _SESSIONS.values()]
    platform = ("windows" if os.name == "nt" else
                ("macos" if sys.platform == "darwin" else "linux"))
    reason = ""
    if not _PTY_OK:
        reason = ("Agent PTY terminals require POSIX PTYs and are not "
                  "supported on Windows. Use the Docker-backed Open Terminal "
                  "addon instead.")
    return {"enabled": cfg["enabled"] and _PTY_OK, "pty": _PTY_OK,
            "platform": platform, "reason": reason,
            "roots": cfg["roots"], "agents": agents, "sessions": sessions}


@router.get("/api/terminal/status")
async def terminal_status():
    if not access.is_admin(None) and not access.first_run():
        raise HTTPException(404, "not found")
    return _status_payload()


@router.delete("/api/terminal/sessions/{sid}")
async def terminal_kill(sid: str):
    if not access.is_admin(None) and not access.first_run():
        raise HTTPException(404, "not found")
    s = _SESSIONS.pop(sid, None)
    if s is not None:
        s.kill()
    return {"ok": True, "killed": bool(s)}


@router.websocket("/ws/terminal")
async def terminal_ws(ws: WebSocket):
    if not access.is_admin(None) and not access.first_run():
        await ws.close(code=1008)
        return
    cfg = _config()
    if not cfg["enabled"] or not _PTY_OK:
        await ws.accept()
        await ws.send_json({"type": "error",
                            "message": "terminal support is disabled or "
                                       "unavailable on this platform"})
        await ws.close(code=1008)
        return

    q = ws.query_params
    agent = (q.get("agent") or "opencode").strip()
    if agent not in cfg["agents"]:
        await ws.accept()
        await ws.send_json({"type": "error",
                            "message": f"unknown agent '{agent}'"})
        await ws.close(code=1008)
        return
    try:
        cwd = _resolve_cwd(q.get("cwd") or "", cfg["roots"])
    except ValueError as e:
        await ws.accept()
        await ws.send_json({"type": "error", "message": str(e)})
        await ws.close(code=1008)
        return

    _sweep(cfg["idle"])
    session_id = (q.get("session") or "").strip()
    install = str(q.get("install") or "").lower() in ("1", "true", "yes", "on")
    try:
        cols = int(q.get("cols") or 120)
        rows = int(q.get("rows") or 32)
    except Exception:
        cols, rows = 120, 32

    await ws.accept()
    try:
        if install:
            spec = (cfg.get("install") or {}).get(agent) or {}
            argv = spec.get("command")
            if not argv:
                raise ValueError(
                    f"no official installer configured for '{agent}'")
            session, reused = _spawn_session(
                session_id, f"install:{agent}", argv, cwd, cols, rows,
                installed=True)
            agent_out = f"install:{agent}"
        else:
            argv = cfg["agents"][agent]
            session, reused = _spawn_session(
                session_id, agent, argv, cwd, cols, rows)
            agent_out = agent
    except Exception as e:
        await ws.send_json({"type": "error", "message": str(e)})
        await ws.close(code=1008)
        return

    await ws.send_json({"type": "hello", "session": session.id,
                        "agent": agent_out, "cwd": cwd, "reused": reused,
                        "installer": install, "exited": session.exited})
    await session.attach(ws)

    try:
        while True:
            msg = await ws.receive()
            if msg.get("type") == "websocket.disconnect":
                break
            data = msg.get("bytes")
            if data:
                session.write(data)
                continue
            text = msg.get("text")
            if not text:
                continue
            try:
                import json
                ctrl = json.loads(text)
            except Exception:
                ctrl = {}
            kind = (ctrl or {}).get("type")
            if kind == "resize":
                session.resize(ctrl.get("cols"), ctrl.get("rows"))
            elif kind == "kill":
                session.kill()
                _SESSIONS.pop(session.id, None)
                await ws.send_json({"type": "exited"})
                break
            elif kind == "ping":
                await ws.send_json({"type": "pong"})
    finally:
        session.detach()
