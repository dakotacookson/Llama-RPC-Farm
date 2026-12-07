"""Farm-hosted ACP backends.

The machine running the farm app (the master) can host an external agent
harness itself, so Claude Code is usable without a desktop companion. This
module detects local ACP agents and runs one over stdio with a strict
environment allowlist.

Anti-ban: detection is passive (`--version` only); we never sign in, read
credentials, or share a subscription. The agent uses its own local login.
"""
from __future__ import annotations

import asyncio
import json
import os
import platform
import shutil
import subprocess
import sys
import time

LOCAL_ID = "farm-host"
LOCAL_NAME = "Farm host"

# Known ACP agents we can host on the master. Only ones found on disk are
# advertised. `command` is the argv used to launch the adapter.
DEFINITIONS = {
    "claude-code": {
        "label": "Claude Code",
        "command": ["claude-agent-acp"],
        "requires": "claude",
        "capabilities": {"models": True, "reasoning": True, "compaction": True,
                         "mcp": True, "resume": True, "steering": False},
    },
    "codex": {
        "label": "Codex",
        "command": ["codex-acp"],
        "requires": "codex",
        "capabilities": {"models": True, "reasoning": True, "compaction": True,
                         "mcp": True, "resume": True},
    },
    "cursor": {
        "label": "Cursor",
        "command": ["agent", "acp"],
        "capabilities": {"models": True, "reasoning": True, "compaction": True,
                         "mcp": True, "resume": True},
    },
    "kiro": {
        "label": "Kiro",
        "command": ["kiro-cli", "acp"],
        "capabilities": {"models": True, "reasoning": True, "compaction": True,
                         "mcp": True, "resume": True},
    },
    "copilot": {
        "label": "GitHub Copilot",
        "command": ["copilot", "--acp", "--stdio"],
        "capabilities": {"models": True, "reasoning": True, "compaction": True,
                         "mcp": True, "resume": True},
    },
    "antigravity": {
        "label": "Antigravity",
        "command": ["agy", "acp"],
        "capabilities": {"models": True, "reasoning": True, "compaction": True,
                         "mcp": True, "resume": True},
    },
    "opencode": {
        "label": "OpenCode",
        "command": ["opencode", "acp"],
        "capabilities": {"models": True, "reasoning": True, "compaction": True,
                         "mcp": True, "resume": True},
    },
}

_ENV_ALLOW = {"PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LANGUAGE",
              "TMPDIR", "TERM", "TZ"}
_ENV_PREFIX = ("LC_", "XDG_")
# Windows needs these to run anything (Node included) and for an agent to
# find its own login (Claude Code: %USERPROFILE%\.claude). The Linux list
# alone started claude-agent-acp with almost no environment on Windows, and
# it failed with a bare "Internal error (-32603)". None of these are secrets.
_ENV_ALLOW_WIN = {"SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATHEXT",
                  "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA",
                  "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES",
                  "PROGRAMFILES(X86)", "PROGRAMW6432", "COMMONPROGRAMFILES",
                  "COMMONPROGRAMFILES(X86)", "TEMP", "TMP", "USERNAME",
                  "USERDOMAIN", "COMPUTERNAME", "OS", "NUMBER_OF_PROCESSORS",
                  "PROCESSOR_ARCHITECTURE", "PROCESSOR_IDENTIFIER", "PUBLIC",
                  "ALLUSERSPROFILE"}


def _extra_bins() -> list[str]:
    home = os.path.expanduser("~")
    out = [os.path.join(home, ".local", "bin"),
           os.path.join(home, ".npm-global", "bin"),
           os.path.join(home, ".volta", "bin"),
           os.path.join(home, ".bun", "bin")]
    if sys.platform == "win32":
        # npm/pnpm/volta/scoop global bins on Windows
        appdata = os.environ.get("APPDATA") or os.path.join(home, "AppData", "Roaming")
        local = os.environ.get("LOCALAPPDATA") or os.path.join(home, "AppData", "Local")
        out += [os.path.join(appdata, "npm"), os.path.join(local, "pnpm"),
                os.path.join(local, "Volta", "bin"), os.path.join(home, "scoop", "shims"),
                os.path.join(os.environ.get("PROGRAMFILES", r"C:\Program Files"), "nodejs")]
    try:
        nvm = os.path.join(home, ".nvm", "versions", "node")
        for v in os.listdir(nvm):
            out.append(os.path.join(nvm, v, "bin"))
    except OSError:
        pass
    return out


def _search_path() -> str:
    parts = [p for p in (os.environ.get("PATH") or "").split(os.pathsep) if p]
    parts += _extra_bins()
    seen, out = set(), []
    for p in parts:
        if p and p not in seen:
            seen.add(p)
            out.append(p)
    return os.pathsep.join(out)


def _which(name: str) -> str:
    return shutil.which(name, path=_search_path()) or ""


def _version(exe: str) -> str:
    try:
        r = subprocess.run([exe, "--version"], capture_output=True, text=True,
                           timeout=5)
        return (r.stdout or r.stderr or "").strip().splitlines()[0][:60]
    except Exception:
        return ""


_CACHE = {"ts": 0.0, "data": []}
_CACHE_TTL = 60.0


def _auth_hint(definition: str) -> str:
    """Passive signed-in hint without reading credentials.

    Claude Code keeps its login in ``~/.claude.json`` / ``~/.claude`` (or
    ``CLAUDE_CONFIG_DIR``) or accepts an API/OAuth token via env. If none of
    that exists the host is effectively unconfigured, so resolve() can prefer
    a working host instead of sending turns into an auth failure.
    """
    if str(definition) != "claude-code":
        return "unknown"
    if (os.environ.get("ANTHROPIC_API_KEY")
            or os.environ.get("CLAUDE_CODE_OAUTH_TOKEN")
            or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
        return "signed_in"
    candidates = []
    cfg = os.environ.get("CLAUDE_CONFIG_DIR")
    if cfg:
        candidates.append(os.path.expanduser(cfg))
    home = os.path.expanduser("~")
    candidates.append(os.path.join(home, ".claude.json"))
    candidates.append(os.path.join(home, ".claude"))
    for path in candidates:
        try:
            if os.path.exists(path):
                return "signed_in"
        except OSError:
            continue
    return "signed_out"


def detect_backends(force: bool = False) -> list[dict]:
    now = time.time()
    if not force and now - float(_CACHE.get("ts") or 0) < _CACHE_TTL:
        return list(_CACHE.get("data") or [])
    out = []
    for did, d in DEFINITIONS.items():
        exe = _which(d["command"][0])
        if not exe:
            continue
        # Both the ACP adapter and the agent it drives must resolve; an
        # adapter without its CLI is not a usable harness on this host.
        req = d.get("requires")
        if req and not _which(req):
            continue
        argv = [exe] + list(d["command"][1:])
        out.append({
            "definition": did,
            "version": _version(exe),
            "auth": _auth_hint(did),
            "account": "",
            "capabilities": dict(d.get("capabilities") or {}),
            "platform": sys.platform,
            "command": argv,
        })
    _CACHE["ts"] = now
    _CACHE["data"] = out
    return list(out)


def farm_harness() -> dict:
    """Synthetic harness row so the master is a selectable backend host."""
    return {
        "id": LOCAL_ID,
        "name": LOCAL_NAME,
        "platform": sys.platform,
        "arch": platform.machine(),
        "version": "",
        "workspace": os.path.expanduser("~"),
        "connected": True,
        "backends": detect_backends(),
    }


def child_env(exe: str) -> dict:
    """Strict env for the agent: no farm secrets, just the OS basics."""
    env = {}
    win = sys.platform == "win32"
    for k, v in os.environ.items():
        ku = k.upper()
        if k in _ENV_ALLOW or k.startswith(_ENV_PREFIX) or (win and ku in _ENV_ALLOW_WIN):
            env[k] = v
    # Ensure the adapter's own bin dir (and node) is on PATH.
    d = os.path.dirname(exe)
    env["PATH"] = d + os.pathsep + _search_path()
    # Claude Code defaults thinking.display to "omitted" (empty thought
    # chunks). Summarized streams readable reasoning to the Harness.
    env.setdefault("CLAUDE_CODE_THINKING_DISPLAY", "summarized")
    return env


def farm_mcp_server(key: str, port: str = "") -> list:
    """The Farm Addons MCP endpoint as an ACP HTTP MCP server (local only).

    Defaults to the plain addon listener's ACTUAL port: a standalone sidecar
    binds a random one, so a hard-coded 8198 would hand the agent a dead
    (or another farm's) endpoint."""
    key = str(key or "").strip()
    if not key:
        return []
    if not port:
        try:
            from farm_addons import plain_http
            port = str(plain_http.port())
        except Exception:
            port = "8198"
    return [{
        "type": "http",
        "name": "farm",
        "url": f"http://127.0.0.1:{port}/mcp",
        "headers": [{"name": "Authorization", "value": "Bearer " + key}],
    }]


class LocalAcpTransport:
    """Spawn an ACP agent on the master and pump newline-delimited JSON."""

    def __init__(self, argv: list[str], cwd: str = ""):
        self.argv = [str(x) for x in (argv or [])]
        self.cwd = cwd or os.path.expanduser("~")
        self.proc = None
        self._reader = None
        self._closed = False

    async def start(self, on_frame) -> None:
        if not self.argv:
            raise RuntimeError("no ACP command")
        env = child_env(self.argv[0])
        self.proc = await asyncio.create_subprocess_exec(
            *self.argv, cwd=self.cwd, env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL)
        self._reader = asyncio.create_task(self._read(on_frame))

    async def _read(self, on_frame) -> None:
        proc = self.proc
        if proc is None or proc.stdout is None:
            return
        while True:
            line = await proc.stdout.readline()
            if not line:
                break
            try:
                frame = json.loads(line.decode("utf-8", "replace"))
            except Exception:
                continue
            if not isinstance(frame, dict):
                continue
            try:
                out = on_frame(frame)
                if asyncio.iscoroutine(out):
                    await out
            except Exception:
                pass

    async def send(self, frame: dict) -> None:
        if self.proc is None or self.proc.stdin is None:
            raise RuntimeError("ACP transport is not running")
        data = (json.dumps(frame) + "\n").encode("utf-8")
        self.proc.stdin.write(data)
        try:
            await self.proc.stdin.drain()
        except Exception:
            raise RuntimeError("ACP transport closed")

    async def close(self) -> None:
        self._closed = True
        proc = self.proc
        self.proc = None
        if proc is not None:
            try:
                if proc.stdin is not None:
                    proc.stdin.close()
            except Exception:
                pass
            try:
                proc.terminate()
            except Exception:
                pass
            try:
                await asyncio.wait_for(proc.wait(), timeout=5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        if self._reader is not None:
            self._reader.cancel()
            # Cancelling a read raises asyncio.CancelledError (a BaseException),
            # which `except Exception` does not catch — that crashed the model
            # probe under uvloop. Gather with return_exceptions instead.
            try:
                await asyncio.gather(self._reader, return_exceptions=True)
            except BaseException:
                pass


def _model_context_value(obj) -> int:
    if not isinstance(obj, dict):
        return 0
    for src in (obj, obj.get("metadata") or {}, obj.get("_meta") or {}):
        if not isinstance(src, dict):
            continue
        for key in ("contextWindow", "context_window", "contextSize",
                    "context_size", "maxInputTokens", "max_input_tokens",
                    "inputTokens", "input_tokens", "ctx-size", "ctx"):
            try:
                n = int(src.get(key) or 0)
            except (TypeError, ValueError):
                n = 0
            if n > 0:
                return n
    return 0


_MODEL_CACHE = {}
_MODEL_TTL = 300.0


def model_context(definition: str, model_id: str = "") -> int:
    """Context window advertised by an ACP agent for one of its models."""
    did = str(definition or "").strip()
    cached = _MODEL_CACHE.get(did)
    if not cached:
        return 0
    data = cached[1] if isinstance(cached, tuple) and len(cached) > 1 else {}
    contexts = data.get("contexts") if isinstance(data, dict) else None
    if not isinstance(contexts, dict) or not contexts:
        return 0
    mid = str(model_id or "").strip()
    if mid and mid in contexts:
        try:
            return int(contexts[mid])
        except (TypeError, ValueError):
            return 0
    # Auto/default: use the largest advertised context for a safe budget.
    try:
        return max(int(v) for v in contexts.values() if int(v) > 0)
    except (TypeError, ValueError):
        return 0


async def probe_models(definition: str, force: bool = False) -> dict:
    """Read an ACP backend's config options (models) from a short session.

    Only works for backends installed on the farm host. Cached; a probe spawns
    the adapter, opens a session with no MCP servers, reads ``configOptions``,
    and closes. Never prompts or signs in.
    """
    did = str(definition or "").strip()
    now = time.time()
    cached = _MODEL_CACHE.get(did)
    if cached and not force and now - cached[0] < _MODEL_TTL:
        return dict(cached[1])
    out = {"models": [], "current": "", "contexts": {}}
    found = next((b for b in detect_backends()
                  if b.get("definition") == did), None)
    if found:
        import assistant_acp
        transport = LocalAcpTransport(found.get("command") or [],
                                      os.path.expanduser("~"))
        try:
            acp = assistant_acp.AcpSession(transport.send)
            await transport.start(acp.handle_frame)
            await asyncio.wait_for(acp.initialize(), timeout=20)
            res = await asyncio.wait_for(
                acp.new_session_full(os.path.expanduser("~"), mcp_servers=[]),
                timeout=20)
            opts = res.get("configOptions") or []
            for opt in opts:
                if not isinstance(opt, dict):
                    continue
                if str(opt.get("id")) == "model" or str(opt.get("category")) == "model":
                    out["current"] = str(opt.get("currentValue") or "")
                    out["models"] = []
                    for x in (opt.get("options") or []):
                        if not isinstance(x, dict) or not x.get("value"):
                            continue
                        val = str(x.get("value"))
                        out["models"].append({
                            "value": val,
                            "name": str(x.get("name") or val),
                            "description": str(x.get("description") or "")})
                        ctx = _model_context_value(x)
                        if ctx:
                            out["contexts"][val] = ctx
                    break
            if not out["models"]:
                # Legacy ACP agents (Kiro v2) return a `models` object instead
                # of `configOptions`.
                legacy = res.get("models") if isinstance(res, dict) else None
                if isinstance(legacy, dict):
                    out["current"] = str(legacy.get("currentModelId") or "")
                    out["models"] = []
                    for x in (legacy.get("availableModels") or []):
                        if not isinstance(x, dict) or not x.get("modelId"):
                            continue
                        val = str(x.get("modelId"))
                        out["models"].append({
                            "value": val,
                            "name": str(x.get("name") or val),
                            "description": str(x.get("description") or "")})
                        ctx = _model_context_value(x)
                        if ctx:
                            out["contexts"][val] = ctx
        except Exception:
            pass
        finally:
            try:
                await transport.close()
            except Exception:
                pass
    _MODEL_CACHE[did] = (now, out)
    return dict(out)
