"""Launch All via llama-swap: build llama-swap's config.yaml dynamically
from our model configs, push it to the host machine, and manage the
llama-swap daemon (systemd on Linux, detached process on Windows).

llama-swap lazy-loads models (cmd runs on first request), so starting
the daemon is safe -- no VRAM is touched until traffic arrives.
"""
import json
import ntpath
import os
import posixpath
import re as _re
import shutil
import threading
import time
from datetime import datetime

import yaml

import config_loader as cfg
import agent_client
import local_node
import rpc_manager
from steps import run_steps
from public_errors import public_error

SWAP_SETTINGS_FILE = os.path.join(cfg.CONFIG_DIR, "swap.yaml")
# runtime secrets sidecar (vault -> host at push time, 0600, never committed)
SIDECAR_NAME = "swap-secrets.env"
# shell variable carrying the farm's model-server key in the sidecar, and the placeholder an agent
# launch payload holds in its place on disk (the start script fills it in as it sends)
UPSTREAM_KEY_VAR = "FARM_UPSTREAM_KEY"
UPSTREAM_KEY_PLACEHOLDER = "__FARM_UPSTREAM_KEY__"

# Extra daemon flags: --watch-config makes llama-swap reload its routing
# table on config change, so a push-only refresh (no restart) is enough to
# make newly saved models/variants routable. Loaded models keep serving.
SWAP_DAEMON_ARGS = "--watch-config"


class _LiteralStr(str):
    pass


def _swap_representer(dumper, data):
    return dumper.represent_scalar("tag:yaml.org,2002:str", data, style="|")


class _SwapDumper(yaml.SafeDumper):
    pass


_SwapDumper.add_representer(_LiteralStr, _swap_representer)


# ---------------- host + settings ----------------
def get_host(name=None):
    """The machine llama-swap runs on. Explicit name wins (so a Linux
    box like aibox1 can host even when the app runs elsewhere);
    otherwise the local machine (which should be the master node)."""
    if name:
        return cfg.machines.require(name)
    for m in cfg.machines.all():
        if local_node.is_local(m):
            return m
    for m in cfg.machines.all():
        if m.get("role") == "master":
            return m
    raise ValueError("no local or master machine configured")


def default_config_path(host):
    if (host.get("os", "linux")) == "windows":
        return "%USERPROFILE%\\.config\\llama-swap\\config.yaml"
    return "~/.config/llama-swap/config.yaml"


# DEC-03 (AUDIT-T6 §1.6): per-engine swap-config files. The swap DIR is
# shared (one llama-swap daemon, one binary/port); llama.cpp keeps the
# historical config.yaml.
def engine_swap_config_path(engine, config_path=None, host_name=None):
    """The ACTIVE engine's swap-config file for the current host (DEC-03,
    AUDIT-T6 §1.6). Returns (eff_path, fell_back).

    Resolution order: the host machine's `swap_config_path` override
    (config_loader.machine_swap_config_override) wins when set; else the
    explicit config_path param; else the global path (swap.yaml
    `config_path`); else the host-OS default. Raises on unknown engine —
    never a silent fallback (the daemon would point at the wrong file).
    """
    if engine != "llama_cpp":
        raise ValueError(
            f"unknown engine '{engine}' — must be llama_cpp")
    settings = load_settings()
    host = get_host(host_name or settings["host_name"])
    raw = config_path or settings["config_path"]
    eff, fell_back = _effective_config_path(host, raw)
    # per-machine override: a machine may pin its own file, winning over
    # the global per-engine path
    try:
        override = cfg.machine_swap_config_override(host, engine)
    except ValueError as e:
        raise ValueError(f"{host.get('name') or 'host'}: {e}") from e
    if override:
        eff, fell_back = _effective_config_path(host, override)
    return eff, fell_back


def load_settings():
    data = {}
    if os.path.exists(SWAP_SETTINGS_FILE):
        with open(SWAP_SETTINGS_FILE, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    host = get_host(data.get("host_name"))
    return {
        "host": host["name"],
        "host_os": host.get("os", "linux"),
        # LOCAL host reports loopback: llama-swap binds 127.0.0.1:8080
        # (loopback-only since the swap-gateway lockdown), so any
        # consumer dialing st["host_ip"] must get an address that
        # actually answers. Remote hosts keep their config IP.
        "host_ip": "127.0.0.1" if local_node.is_local(host) else host["ip"],
        "host_name": data.get("host_name"),  # None = auto (local master)
        "binary": data.get("binary") or "llama-swap",
        "listen_port": data.get("listen_port") or 8080,
        "config_path": data.get("config_path") or default_config_path(host),
        "launch_config": data.get("launch_config"),  # persisted launch settings
    }


def save_settings(binary=None, listen_port=None, config_path=None,
                  host_name=None, launch_config=None):
    data = {}
    if os.path.exists(SWAP_SETTINGS_FILE):
        with open(SWAP_SETTINGS_FILE, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    if binary is not None:
        data["binary"] = binary
    if listen_port is not None:
        data["listen_port"] = int(listen_port)
    if config_path is not None:
        data["config_path"] = config_path
    if host_name is not None:
        data["host_name"] = host_name or None  # "" clears back to auto
    if launch_config is not None:
        data["launch_config"] = launch_config
    os.makedirs(os.path.dirname(SWAP_SETTINGS_FILE), exist_ok=True)
    with open(SWAP_SETTINGS_FILE, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, default_flow_style=False, sort_keys=False)
    return load_settings()


# ---------------- config generation ----------------
def _swap_key(model, taken):
    """llama-swap model key: stable model_id first (so API `model` param matches),
    fallback to display name. Deduped so two models can never collide silently."""
    base = (model.get("model_id") or "").strip() or (model.get("name") or "").strip() \
        or model.get("_file", "unknown")
    key, i = base, 2
    while key in taken:
        key = f"{base}-{i}"
        i += 1
    if key != base:
        taken_warn = f"{base}: duplicate display name, using '{key}'"
    else:
        taken_warn = None
    taken.add(key)
    return key, taken_warn


def _effective_config_path(host, config_path):
    """config_path, or the host-OS default when the saved path belongs to
    the other OS (e.g. settings saved on Windows, app now on Linux)."""
    import re
    host_os = host.get("os", "linux")
    if config_path:
        is_posix_path = (config_path.startswith("~/")
                         or (config_path.startswith("/")
                             and not config_path.startswith("//")))
        is_win_path = ("\\" in config_path or "%" in config_path
                       or re.match(r"^[A-Za-z]:", config_path))
        if host_os in ("linux", "macos"):
            if is_win_path:
                return default_config_path(host), True
        else:
            if is_posix_path:
                return default_config_path(host), True
        return config_path, False
    return default_config_path(host), False


def _resolve_launch_mode(deploy_model, host_name, peers):
    """Decide rpc | local for a llama.cpp deployment.

    Explicit launch_mode (local/rpc) on the model or variant wins.
    launch_mode=auto (the default) picks from HARDWARE: when every
    device_order chip maps to a single peer machine — no host-local
    chips, no chips spread across boxes — the deployment can only ever
    use that one box's accelerators, so RPC chaining would add network
    hops for nothing. Return "local" there; anything multi-box or
    host-involved stays "rpc". Models with no device_order (or no peers)
    keep the classic path. Single-box verdicts targeting a WINDOWS box
    return "rpc": Windows remotes cannot read model files in remote-launch
    sessions (no SMB credentials), so they only ever serve as RPC peers.
    """
    raw = str(deploy_model.get("launch_mode") or "auto").strip().lower()
    if raw in ("local", "rpc"):
        return raw
    if raw != "auto":
        raw = "auto"
    # MLX runtime never uses RPC peers (single machine only — the
    # generator forces the direct-command path downstream): decide local
    # up-front so every consumer of the heuristic agrees, whatever the
    # chips say.
    if (deploy_model.get("runtime") or "llama") == "mlx":
        return "local"
    if not peers:
        return "rpc"
    # Windows boxes can never be local-execution targets: in remote-launch
    # sessions they may run as network logons with no SMB credentials, so a remotely
    # launched llama-server there cannot read store:// model files
    # (observed: winbox loads die instantly with missing-model). Force
    # the RPC chain instead — the host reads the model, the Windows box
    # only runs ggml-rpc-server (no model file needed). Explicit
    # launch_mode pins still win (operator override).
    if len(peers) == 1 and _is_windows_box(peers[0]):
        return "rpc"
    order = deploy_model.get("device_order") or ""
    import rpc_manager as _rm
    if not order.strip():
        # No explicit chips: a single-peer deployment whose server list
        # EXCLUDES the host is unambiguous — the config deliberately runs
        # only that box (e.g. qwen3-asr on winbox) → local. When the host
        # IS in servers, _auto_device_order includes the HOST's GPUs, so
        # a GPU-less-host deployment spans two boxes and must stay rpc
        # (observed: Q8_0-RPC models lost their aibox1 GPUs otherwise).
        # Only a GPU-less host is unambiguous: the sole peer box is the
        # only accelerator source -> local.
        import local_node as _ln
        master_obj = None
        try:
            master_obj = cfg.machines.require(host_name)
        except Exception:
            pass
        host_gpus = [d.strip() for d in ((master_obj or {}).get("gpu", "")
                                         or "").split(",") if d.strip()]
        return "local" if (len(peers) == 1
                           and (not host_gpus or host_name not in (
                               deploy_model.get("servers") or []))) else "rpc"
    machines_seen = set()
    for tok in order.split(","):
        tok = tok.strip()
        if not tok:
            continue
        mach, resource = _rm._parse_chip(tok)
        if mach and mach != host_name:
            machines_seen.add(mach)
        elif mach in ("", host_name):
            # host chip (bare CUDA token or host-qualified) → RPC path
            return "rpc"
        if resource == "RAM":
            # host RAM is implicit; a peer RAM chip means CPU tensors —
            # llama-server handles host RAM natively but a REMOTE box's
            # RAM is reachable only via RPC, so keep rpc for spreads
            pass
    if len(machines_seen) == 1 and not any(
            tok.strip() and (_rm._parse_chip(tok.strip())[0] in ("", host_name))
            for tok in order.split(",")):
        # Same Windows rule for the explicit-chips path: a single-box
        # verdict targeting a Windows box still means RPC.
        sole = next(iter(machines_seen))
        if _is_windows_box(sole):
            return "rpc"
        return "local"
    return "rpc"


def resolve_deployment(model_id, variant=None):
    """Merged deployment dict for one model deployment.

    Accepts a base model_id with an optional variant label, or a combined
    "base--label" id (the shape Launch-page cards and llama-swap keys use).
    Variant merge mirrors launch_plan()'s inline merge (delegated to
    rpc_manager._resolve_variant so the two can never drift). Returns
    (merged, base_id, label_or_None). Raises ValueError on unknown model
    or variant — callers map it to 4xx, never a silent fallback."""
    base_id, label = (model_id or "").strip(), (variant or "").strip() or None
    if label is None and "--" in base_id:
        cand_base, cand_label = base_id.split("--", 1)
        try:
            if cfg.get_model(cand_base) is not None:
                base_id, label = cand_base, cand_label.strip() or None
        except Exception:
            pass
    model = cfg.get_model(base_id)
    if model is None:
        raise ValueError(f"model '{model_id}' not found")
    if label:
        model = rpc_manager._resolve_variant(model, label)
    return model, base_id, label


def deployment_swap_key(model_id, variant=None):
    """The llama-swap model key for one deployment: base model_id, or
    base + '--' + sanitized variant label (same sanitize rule launch_plan
    uses for variant script/entry names). Matches the generated config's
    `models:` keys barring duplicate-label dedup collisions."""
    _merged, base_id, label = resolve_deployment(model_id, variant)
    if not label:
        return base_id
    safe = "".join(c if c.isalnum() or c in "-_" else "-"
                   for c in label).strip("-") or "variant"
    return f"{base_id}--{safe}"


def deployment_launch_mode(model_id, variant=None, host_name=None):
    """Heuristic launch-mode verdict for one deployment (goal: the
    generator decides rpc vs local from hardware, not the operator).

    Returns {"mode": "local"|"rpc", "box": <single-box machine or None>,
    "peers": [...], "swap_key": ...}. "local" + box = the whole
    deployment runs on that one box (fronted via the local-proxy
    entries); "rpc" = classic multi-box RPC chain on the swap host.
    host defaults to the swap host (same reference launch_plan uses)."""
    settings = load_settings()
    host = get_host(host_name or settings["host_name"])
    host_name = host["name"]
    merged, _base, _label = resolve_deployment(model_id, variant)
    servers = merged.get("servers") or []
    peers = [s for s in servers if s != host_name]
    mode = _resolve_launch_mode(merged, host_name, peers)
    box = None
    if mode == "local" and peers:
        # single remote box owns every chip: it is the only candidate.
        # (peers is normally exactly that box; first wins if several
        # slipped through — mirrors the generator's peer_objs[0].)
        box = peers[0]
    return {"mode": mode, "box": box, "peers": peers,
            "swap_key": deployment_swap_key(model_id, variant)}


def duplicate_swap_claims(groups=None):
    """Deployments claimed by more than one swap:true group of the same
    engine — the generator enforces one-group-per-model (first group
    wins), so the losers silently lose their mutual-exclusion. Returns
    [message] (empty = clean). Same-engine only: groups of different
    engines never share a daemon config, so cross-engine overlap is
    harmless."""
    groups = groups if groups is not None else cfg.swap_groups.all()
    seen = {}   # (engine, member) -> group name
    dupes = []
    for sg in groups or []:
        if not sg.get("swap"):
            continue
        engine = sg.get("engine") or "llama_cpp"
        for mem in (sg.get("members") or []):
            key = (engine, mem)
            if key in seen and seen[key] != sg.get("name"):
                dupes.append(
                    f"'{mem}' is in swap groups '{seen[key]}' and "
                    f"'{sg.get('name')}' — only the first takes effect "
                    f"(one group per model); remove it from one")
            else:
                seen.setdefault(key, sg.get("name"))
    return dupes


def _is_windows_box(machine_name):
    """True when a machine is Windows (best-effort: unknown machines read
    as non-Windows so a stale config never flips a deployment to RPC by
    accident — the generator's own unknown-machine guard reports it)."""
    try:
        return (cfg.machines.require(machine_name) or {}).get(
            "os", "linux") == "windows"
    except Exception:
        return False


# ---------------- runtime: custom (user custom configs) ------------------
# A model with `runtime: custom` + a `custom:` section serves NO gguf from
# the farm — it is the USER's own serving config, passed through to
# llama-swap as an entry. Two kinds:
#   winbox-bat: the farm starts a .bat (e.g. D:\\Strata\\run-iq3_s.bat)
#     on a Windows box through the peer agent (kill-first, wait,
#     stay-alive) and proxies the OpenAI API to it; cmdStop kills the remote processes so
#     a swap restart/evict while loaded tears the server down with it.
#   raw: the user supplies the swap entry itself (cmd/proxy/cmdStop/
#     checkEndpoint/env + an optional script pushed as start-<mid>.sh).
#     The farm only namespaces + validates it — never edits the semantics.
# ISOLATION from machine-made configs (the whole point): swap keys go
# through the same dedup registry as generated models (no silent
# collision); script filenames derive from the unique model_id (one file
# per model — a custom script can never overwrite another model's);
# unknown keys/types fail loudly at save AND plan time, so a bad custom
# config skips with a warning instead of breaking the launch. Custom
# entries are engine-agnostic and emitted in both engine plans.
_CUSTOM_KINDS = ("script", "winbox-bat", "raw")
_CUSTOM_SPEC_KEYS = {"kind", "bat", "port", "stop_match", "stop_names",
                     "start_script", "stop_script", "proxy",
                     "checkEndpoint", "cmd", "cmdStop", "env",
                     "script", "vision"}
_SCRIPT_KEYS = {"kind", "start_script", "stop_script", "bat", "stop_bat",
                "port", "stop_match", "stop_names", "vision"}
_CUSTOM_KIND_KEYS = {
    "script": _SCRIPT_KEYS,
    "winbox-bat": _SCRIPT_KEYS,
    "raw": {"kind", "proxy", "checkEndpoint", "cmd", "cmdStop", "env",
            "script", "vision"},
}
# placeholders a raw cmd/cmdStop may reference: the pushed script path
# and the vault sidecar (swap-secrets.env) path, resolved per plan.
_RAW_SCRIPT_TOKEN = "{SCRIPT}"
_RAW_SECRETS_TOKEN = "{SECRETS}"
_RAW_SCRIPT_LIMIT = 200_000

# stop_match/stop_names substrings land inside a PowerShell single-quoted
# -like pattern: keep them to a safe alphabet so a config typo
# can never break out of the quoting (injection tests cover this shape).
_CUSTOM_MATCH_RE = r"[A-Za-z0-9_.: \\-]+"


def validate_custom_spec(spec, where="custom"):
    """Shared shape validator for runtime: custom model configs.

    Raises ValueError on any bad spec — called at save time (API maps it
    to 400) and at plan time (caller maps it to skipped+warning), so a
    bad custom config can never reach disk silently OR break a launch.
    Server/box checks stay plan-time (they need live machine configs)."""
    if not isinstance(spec, dict):
        raise ValueError(f"{where}: custom: section must be a mapping")
    kind = spec.get("kind")
    if kind not in _CUSTOM_KINDS:
        raise ValueError(
            f"{where}: unknown custom kind '{kind}' — must be one of "
            f"{list(_CUSTOM_KINDS)}")
    # vision marks image-capable external servers (listed for vision
    # tests); pure bool so a typo like "yes" fails loudly
    if "vision" in spec and not isinstance(spec["vision"], bool):
        raise ValueError(f"{where}: custom.vision must be true/false")
    unknown = sorted(set(spec) - _CUSTOM_KIND_KEYS[kind])
    if unknown:
        raise ValueError(
            f"{where}: kind '{kind}' rejects key(s) {unknown} — allowed: "
            f"{sorted(_CUSTOM_KIND_KEYS[kind])}")
    if kind in ("script", "winbox-bat"):
        _validate_script_spec(spec, where)
    else:
        _validate_raw(spec, where)


def _custom_scripts(spec):
    """(start_script, stop_script) with legacy bat/stop_bat aliases."""
    start = (spec.get("start_script") or spec.get("bat") or "").strip()
    stop = (spec.get("stop_script") or spec.get("stop_bat") or "").strip()
    return start, stop


def _is_abs_script(path):
    return bool(ntpath.isabs(path) or posixpath.isabs(path))


def _validate_script_spec(spec, where):
    start, stop = _custom_scripts(spec)
    if not start:
        raise ValueError(
            f"{where}: custom.start_script is required "
            r"(e.g. '/opt/sglang/start.sh' or 'D:\Strata\run-iq3_s.bat')")
    if not _is_abs_script(start):
        raise ValueError(f"{where}: custom.start_script must be an absolute path")
    if stop and not _is_abs_script(stop):
        raise ValueError(f"{where}: custom.stop_script must be an absolute path")
    try:
        port = int(spec.get("port") or 8080)
    except (TypeError, ValueError):
        raise ValueError(
            f"{where}: custom.port '{spec.get('port')}' is not a number")
    if not 1 <= port <= 65535:
        raise ValueError(f"{where}: custom.port {port} out of range 1-65535")
    _custom_stop_predicates(spec, start)


def _validate_raw(spec, where):
    """Shape checks for kind raw (user-supplied swap entry). Types are
    strict; VALUES are the user's business — the farm passes them through
    (after {SCRIPT}/{SECRETS} substitution) without judging semantics."""
    import re as _re
    cmd = spec.get("cmd")
    if not isinstance(cmd, str) or not cmd.strip():
        raise ValueError(f"{where}: kind raw needs a non-empty custom.cmd")
    for k in ("cmdStop", "proxy", "checkEndpoint", "script"):
        v = spec.get(k)
        if v is not None and not isinstance(v, str):
            raise ValueError(f"{where}: custom.{k} must be a string")
    proxy = (spec.get("proxy") or "").strip()
    if proxy and not _re.fullmatch(r"https?://[^/\s]+(:\d+)?(/.*)?", proxy):
        raise ValueError(
            f"{where}: custom.proxy '{proxy}' must be an http(s) URL")
    ep = (spec.get("checkEndpoint") or "").strip()
    if ep and not ep.startswith("/"):
        raise ValueError(
            f"{where}: custom.checkEndpoint '{ep}' must start with '/'")
    if ep and not proxy:
        raise ValueError(
            f"{where}: custom.checkEndpoint needs custom.proxy (llama-swap "
            "only probes proxied upstreams)")
    env = spec.get("env")
    if env is not None:
        if not isinstance(env, dict):
            raise ValueError(f"{where}: custom.env must be a mapping")
        for k, v in env.items():
            if not isinstance(k, str) or not isinstance(v, str):
                raise ValueError(
                    f"{where}: custom.env must map strings to strings")
            if not k.strip() or "=" in k or "\n" in k or "\n" in v:
                raise ValueError(
                    f"{where}: custom.env key '{k}' is not a clean KEY=VALUE")
    script = spec.get("script")
    if script is not None:
        if not script.strip():
            raise ValueError(
                f"{where}: custom.script is empty — omit it instead")
        if len(script) > _RAW_SCRIPT_LIMIT:
            raise ValueError(
                f"{where}: custom.script exceeds {_RAW_SCRIPT_LIMIT} chars")
    if _RAW_SCRIPT_TOKEN in (cmd + (spec.get("cmdStop") or "")) \
            and not script:
        raise ValueError(
            f"{where}: cmd references {_RAW_SCRIPT_TOKEN} but no "
            "custom.script is provided")


def _derive_stop_script(script):
    """Sibling stop script hint for a start script.

    Windows: D:\\Strata\\run-iq3_s.bat -> D:\\Strata\\STOP-iq3_s.bat
    POSIX:   /opt/sglang/start.sh     -> /opt/sglang/stop.sh
    The agent also tries lowercase/uppercase and .sh/.bat alternatives.
    """
    script = str(script or "").strip()
    if not script:
        return ""
    is_win = bool(_re.match(r"^[A-Za-z]:[\\/]", script))
    pm = ntpath if is_win else posixpath
    folder, name = pm.split(script)
    stem, ext = pm.splitext(name)
    core = _re.sub(r"^(run|start|stop)-", "", stem, flags=_re.IGNORECASE) or stem
    if core.lower() in ("run", "start"):
        core = ""
    prefix = "STOP" if is_win else "stop"
    mid = f"-{core}" if core else ""
    suffix = ext or (".bat" if is_win else ".sh")
    return pm.join(folder, f"{prefix}{mid}{suffix}")


def _derive_stop_bat(bat):
    """Backwards-compatible alias."""
    return _derive_stop_script(bat)


def _custom_stop_lists(spec, start):
    """Validated (stop_match substrings, stop_names patterns) for one stack."""
    stem = _re.sub(r".*[\\/]", "", start)
    stem = _re.sub(r"\.[^.]*$", "", stem) or "custom"
    core = _re.sub(r"^(run|start)-", "", stem, flags=_re.IGNORECASE) or stem
    match_subs = list(spec.get("stop_match") or [core])
    name_pats = list(spec.get("stop_names") or [f"{core}*"])
    for s in match_subs:
        if not isinstance(s, str) or not _re.fullmatch(
                r"[A-Za-z0-9_.: \\-]+", s):
            raise ValueError(
                f"custom.stop_match '{s}' must match {_CUSTOM_MATCH_RE}")
    for p in name_pats:
        if not isinstance(p, str) or not _re.fullmatch(
                r"[A-Za-z0-9_.: \\*?+\-]+", p):
            raise ValueError(f"custom.stop_names '{p}' has unsafe characters")
    return match_subs, name_pats


def _custom_stop_predicates(spec, bat):
    """Legacy display predicate string for a winbox-bat stack."""
    match_subs, name_pats = _custom_stop_lists(spec, bat)
    conds = [f"(' ' + $_.CommandLine + ' ') -like '*{s}*'"
             for s in match_subs]
    conds += [f"$_.Name -like '{p}'" for p in name_pats]
    return " -or ".join(conds), match_subs[0]


def _agent_custom_start_script(scripts_dir, machine, script, port,
                                stop_script="", stop_match=None,
                                stop_names=None):
    import shlex
    var = _agent_token_var(machine.get("name"))
    base = _agent_base(machine)
    start_body = json.dumps({
        "script": script, "bat": script, "port": int(port),
        "stop_script": stop_script, "stop_bat": stop_script,
        "stop_match": list(stop_match or []),
        "stop_names": list(stop_names or []),
    }, separators=(",", ":"))
    stop_body = json.dumps({
        "port": int(port), "stop_script": stop_script,
        "stop_bat": stop_script,
        "stop_match": list(stop_match or []),
        "stop_names": list(stop_names or []),
    }, separators=(",", ":"))
    return f"""#!/bin/bash
set -uo pipefail
source "{scripts_dir}/{SIDECAR_NAME}" 2>/dev/null || true
: "${{{var}:?agent token not set for {machine.get('name')}}}"
AGENT="{base}"
{_agent_curl_array(machine)}
PORT="{int(port)}"
START_BODY={shlex.quote(start_body)}
STOP_BODY={shlex.quote(stop_body)}
agent_stop() {{
  "${{AGENT_CURL[@]}}" --max-time 60 -H "Authorization: Bearer ${var}" \
    -H "Content-Type: application/json" --data-binary "$STOP_BODY" \
    "$AGENT/custom/stop" >/dev/null 2>&1 || true
}}
trap agent_stop EXIT
if ! "${{AGENT_CURL[@]}}" --max-time 60 -H "Authorization: Bearer ${var}" \
  -H "Content-Type: application/json" --data-binary "$START_BODY" \
  "$AGENT/custom/start" >/dev/null; then
  echo "!!! agent custom/start failed for {machine.get('name')}:{int(port)}" >&2
  exit 1
fi
_down=0
for _i in $(seq 1 2400); do
  if "${{AGENT_CURL[@]}}" --max-time 5 -H "Authorization: Bearer ${var}" \
      "$AGENT/port/open?port=$PORT" 2>/dev/null | grep -q '"open":true'; then
    _down=0
    echo ">>> {machine.get('name')}:{int(port)} is up"
    while :; do
      if "${{AGENT_CURL[@]}}" --max-time 5 -H "Authorization: Bearer ${var}" \
          "$AGENT/port/open?port=$PORT" 2>/dev/null | grep -q '"open":true'; then
        _down=0
      else
        _down=$((_down + 1))
        [ "$_down" -ge 3 ] && break
      fi
      sleep 5
    done
    echo ">>> {machine.get('name')}:{int(port)} closed — exiting"
    exit 0
  fi
  sleep 2
done
echo "!!! {machine.get('name')}:{int(port)} did not come up" >&2
exit 1
"""


def _agent_custom_stop_script(scripts_dir, machine, port, stop_script="",
                              stop_match=None, stop_names=None):
    var = _agent_token_var(machine.get("name"))
    base = _agent_base(machine)
    body = json.dumps({
        "port": int(port), "stop_script": stop_script,
        "stop_bat": stop_script,
        "stop_match": list(stop_match or []),
        "stop_names": list(stop_names or []),
    }, separators=(",", ":"))
    import shlex
    return f"""#!/bin/bash
set -uo pipefail
source "{scripts_dir}/{SIDECAR_NAME}" 2>/dev/null || true
: "${{{var}:?agent token not set for {machine.get('name')}}}"
{_agent_curl_array(machine)}
"${{AGENT_CURL[@]}}" --max-time 90 -H "Authorization: Bearer ${var}" \
  -H "Content-Type: application/json" --data-binary {shlex.quote(body)} \
  "{base}/custom/stop" >/dev/null 2>&1 || true
"""


def _agent_token_var(machine_name):
    return "AGENT_TOKEN_" + "".join(
        c if c.isalnum() else "_" for c in str(machine_name or "").upper())


def _agent_base(machine):
    ip = (machine.get("ip") or "").strip()
    if (machine or {}).get("agent_tls"):
        return f"https://{ip}:{agent_client.agent_tls_port(machine)}"
    return f"http://{ip}:{agent_client.agent_port(machine)}"


def _agent_curl_prefix(machine, flags="-fsS"):
    """curl prefix for generated scripts; adds master mTLS files."""
    import shlex
    parts = ["curl", flags]
    if (machine or {}).get("agent_tls"):
        try:
            import rpc_tls
            parts += ["--cacert", shlex.quote(rpc_tls.CA_CRT),
                      "--cert", shlex.quote(rpc_tls.MASTER_CRT),
                      "--key", shlex.quote(rpc_tls.MASTER_KEY)]
        except Exception:
            pass
    return " ".join(parts)


def _agent_curl_array(machine, name="AGENT_CURL", flags="-fsS"):
    return f"{name}=({_agent_curl_prefix(machine, flags)})"


def _agent_llama_start_script(scripts_dir, machine, port, payload_name,
                              probe_host=None):
    var = _agent_token_var(machine.get("name"))
    probe_host = probe_host or machine.get("ip")
    base = _agent_base(machine)
    return f"""#!/bin/bash
set -uo pipefail
source "{scripts_dir}/{SIDECAR_NAME}" 2>/dev/null || true
: "${{{var}:?agent token not set for {machine.get('name')}}}"
AGENT="{base}"
{_agent_curl_array(machine)}
{_agent_curl_array(machine, name="AGENT_CURL_S", flags="-sS")}
PORT="{int(port)}"
_payload="{scripts_dir}/{payload_name}"
if grep -q '{UPSTREAM_KEY_PLACEHOLDER}' "$_payload" && [ -z "${{{UPSTREAM_KEY_VAR}:-}}" ]; then
  echo "!!! farm model-server key missing from {SIDECAR_NAME}: push the swap config again" >&2
  exit 1
fi
_resp=$(sed "s|{UPSTREAM_KEY_PLACEHOLDER}|${{{UPSTREAM_KEY_VAR}:-}}|g" "$_payload" | \
  "${{AGENT_CURL_S[@]}}" -H "Authorization: Bearer ${var}" \
  -H "Content-Type: application/json" \
  --data-binary @- \
  "$AGENT/llama/start" 2>&1) || _resp="curl failed: $_resp"
if printf '%s' "$_resp" | grep -q '"error"'; then
  echo "!!! agent llama/start failed for {machine.get('name')}:{int(port)}: $_resp" >&2
  exit 1
fi
_up=0
for _i in $(seq 1 2400); do
  if curl -s -o /dev/null --max-time 2 "http://{probe_host}:{int(port)}/"; then
    _up=1; break
  fi
  if [ $((_i % 20)) -eq 0 ]; then
    "${{AGENT_CURL[@]}}" -H "Authorization: Bearer ${var}" \
      "$AGENT/llama/status?port=$PORT" >/dev/null || {{
      echo "!!! llama-server on {machine.get('name')}:{int(port)} died before opening the port" >&2
      exit 1
    }}
  fi
  sleep 2
done
if [ "$_up" -ne 1 ]; then
  echo "!!! {machine.get('name')}:{int(port)} did not open" >&2
  exit 1
fi
# Hold until the model port actually closes. Do NOT use an HTTP request
# here: llama-server can be busy generating and miss a short curl timeout,
# which previously made this wrapper exit while the server was still alive
# (llama-swap then saw "upstream exited prematurely"). The agent's
# /port/open is a local TCP probe and cannot be starved by generation.
_down=0
while :; do
  if "${{AGENT_CURL[@]}}" -H "Authorization: Bearer ${var}" \
      "$AGENT/port/open?port=$PORT" 2>/dev/null | grep -q '"open":true'; then
    _down=0
  else
    _down=$((_down + 1))
    [ "$_down" -ge 3 ] && break
  fi
  sleep 5
done
echo ">>> {machine.get('name')}:{int(port)} closed — exiting"
exit 0
"""


def _agent_llama_stop_script(scripts_dir, machine, port, state_key):
    var = _agent_token_var(machine.get("name"))
    base = _agent_base(machine)
    body = json.dumps({"port": int(port), "state_key": state_key})
    return f"""#!/bin/bash
set -uo pipefail
source "{scripts_dir}/{SIDECAR_NAME}" 2>/dev/null || true
: "${{{var}:?agent token not set for {machine.get('name')}}}"
{_agent_curl_array(machine)}
"${{AGENT_CURL[@]}}" -H "Authorization: Bearer ${var}" \
  -H "Content-Type: application/json" \
  -d '{body}' \
  "{base}/llama/stop" >/dev/null || true
"""


def _rpc_cmdstop(model_cfg, peers):
    """Explicit stop command for a script-mode RPC deployment.

    The generated start script has an EXIT trap that stops peers it started,
    but a hard kill / daemon shutdown can bypass it. This cmdStop kills only
    THIS model's per-(peer, group) rpc-server ports (the same ports
    build_llama_command puts in --rpc) and clears their state files. Other
    co-served models use different hashed ports and are untouched.
    """
    if not peers:
        return None
    try:
        ports = rpc_manager._model_rpc_ports(model_cfg, peers)
    except Exception:
        return None
    raw_order = model_cfg.get("device_order") or ""
    cmds = []
    for p in peers:
        ip = (p.get("ip") or "").strip()
        if not ip:
            continue
        user = p.get("username") or "root"
        is_win = p.get("os", "linux") == "windows"
        try:
            groups = rpc_manager._peer_server_groups(raw_order, p)
        except Exception:
            continue
        for gname, _devs in groups:
            port = ports.get((p.get("name"), gname))
            if not port:
                continue
            if agent_client.should_use_agent(p):
                var = _agent_token_var(p.get("name"))
                cmds.append(
                    f'{_agent_curl_prefix(p)} --max-time 60 '
                    f'-H "Authorization: Bearer ${{{var}}}" '
                    f'-H "Content-Type: application/json" '
                    f'--data-binary \'{{"port":{port}}}\' '
                    f'"{_agent_base(p)}/rpc/stop" >/dev/null 2>&1 || true')
                continue
    return " ; ".join(cmds) if cmds else None


def _custom_runtime_target(model):
    """(machine, port, stop_script, stop_match, stop_names) for a custom
    script runtime, or None when the deployment is not that shape."""
    if (model.get("runtime") or "") != "custom":
        return None
    spec = model.get("custom") or {}
    kind = spec.get("kind") or "winbox-bat"
    if kind not in ("script", "winbox-bat"):
        return None
    servers = model.get("servers") or []
    if len(servers) != 1:
        return None
    try:
        machine = cfg.machines.require(servers[0])
    except ValueError:
        return None
    if kind == "winbox-bat" and (machine.get("os", "linux")) != "windows":
        return None
    start_script, stop_script = _custom_scripts(spec)
    if not start_script:
        return None
    try:
        port = int(spec.get("port") or 8080)
    except (TypeError, ValueError):
        return None
    stop_script = stop_script or _derive_stop_script(start_script)
    match_subs, name_pats = _custom_stop_lists(spec, start_script)
    return machine, port, stop_script, match_subs, name_pats


def stop_custom_model(model_id):
    """Stop one custom runtime even when llama-swap thinks it is unloaded."""
    try:
        model = cfg.get_model(model_id)
    except Exception:
        model = None
    if model is None:
        return {"model_id": model_id, "machine": "", "killed": False,
                "error": "model not found"}
    target = _custom_runtime_target(model)
    if target is None:
        return {"model_id": model_id, "machine": "", "killed": False,
                "error": "not a custom script runtime"}
    machine, port, stop_script, match_subs, name_pats = target
    try:
        res = agent_client.custom_stop(
            machine, port, stop_script=stop_script,
            stop_match=match_subs, stop_names=name_pats)
        return {"model_id": model_id, "machine": machine.get("name"),
                "port": port, **res}
    except Exception as e:
        return {"model_id": model_id, "machine": machine.get("name"),
                "port": port, "killed": False, "error": str(e)}


def stop_model_runtime(model_id):
    """Stop what one model runs on other machines, whatever its engine:
    a custom runtime's server, a Cascade model's stages (and any of its
    probes), a stock model's per-model rpc-servers. llama-swap's unload
    stops the server it started; this also catches what a hard kill,
    a crash or an older run left behind. Returns a list of results."""
    import rpc_manager
    import cascade_launch
    import cascade_tune
    try:
        model = cfg.get_model(model_id)
    except Exception:
        model = None
    if model is None:
        return [{"model_id": model_id, "killed": False, "error": "model not found"}]
    if (model.get("runtime") or "") == "custom":
        return [stop_custom_model(model_id)]
    machines = {m["name"]: m for m in cfg.machines.all()}
    out = []
    try:
        _master, peers = rpc_manager._split_servers(model.get("servers") or [])
    except Exception:
        peers = [machines[n] for n in (model.get("servers") or []) if n in machines and
                 not local_node.is_local(machines[n])]
    if cascade_tune.is_cascade_model(model):
        for r in cascade_launch.stop_model(model, machines):
            out.append({"model_id": model_id, **r})
        planned = {s.get("machine") for s in (model.get("cascade_plan") or {}).get("stages") or []}
        for p in peers:
            # probes run on the stage port; a planned stage on it was stopped above
            if p["name"] in planned:
                continue
            port = cascade_tune.stage_port(model_id, p["name"])
            out.append({"model_id": model_id, "machine": p["name"],
                        **cascade_launch.stop_on_peer(p, port, model_id, cascade_launch.PROBE_MATCH)})
        return out
    try:
        ports = rpc_manager._model_rpc_ports(model, peers)
    except Exception as e:
        return [{"model_id": model_id, "killed": False, "error": str(e)}]
    for (pname, _group), port in ports.items():
        try:
            res = rpc_manager.stop_rpc(pname, port)
            out.append({"model_id": model_id, "machine": pname, "port": port,
                        **(res if isinstance(res, dict) else {"result": res})})
        except Exception as e:
            out.append({"model_id": model_id, "machine": pname, "port": port,
                        "killed": False, "error": str(e)})
    return out


def stop_all_model_runtimes():
    """stop_model_runtime for every model (Stop all, Evict all, restart):
    every model's processes on other machines, in parallel."""
    from concurrent.futures import ThreadPoolExecutor
    ids = [m.get("model_id") for m in cfg.list_models() if m.get("model_id")]
    out = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        for res in pool.map(stop_model_runtime, ids):
            out.extend(res)
    return out


def stop_custom_runtimes():
    """Best-effort stop of every configured custom runtime."""
    out = []
    for model in cfg.list_models():
        if (model.get("runtime") or "") != "custom":
            continue
        mid = model.get("model_id") or model.get("_file") or ""
        out.append(stop_custom_model(mid))
    return out


def launch_plan(config_path=None, host_name=None):
    """the llama-swap plan from EVERY model and config, whoever's request triggered it: llama-swap's config is
    shared by the whole farm, so a push started from a key that sees only some models must not drop the rest
    (it once removed every config the admin's scoped key could not see). Runs in an empty context, so no
    request's access view applies."""
    import contextvars
    return contextvars.Context().run(_launch_plan_all, config_path, host_name)


def _launch_plan_all(config_path=None, host_name=None):
    """Build the llama-swap launch plan from all model configs.

    DEC-06 (AUDIT-T6 §1.3): this is the planner the adapters expose as
    `launch_plan` — app.py reaches the plan ONLY through
    engine_registry.get_engine().launch_plan(); the function keeps its
    engine-aware entry-emit branch (ARD §3.5).

    The yaml key is the model's display name (set on the Models page),
    falling back to model_id. Master is always the host (which must be
    the master node); peers are the model's other servers.
    Each generate() run starts a fresh local-port registry: ports handed
    out during one plan must not constrain a different later plan.

    Linux host + peers: a per-model start-<id>.sh owns the RPC peers
    (spin up on load via the peer agent, tear down on EXIT -- the proven
    start-rpc-qwen.sh shape) and cmd calls it, exactly like the live
    config. Single-node models and Windows hosts embed the direct
    llama-server command with the ${PORT} placeholder. rpc_manager.
    reset_local_ports() starts a fresh per-plan port registry.

    Returns a plan dict: host info, yaml text, per-model entries, the
    script files to push, and all resolved paths. launch() consumes
    this; it never re-derives anything.
    """
    settings = load_settings()
    # Fresh port plan for THIS push. Without this the module-level
    # registry accumulated across pushes and every model's port drifted
    # +1 per push (orphaning live servers / regenerating the config).
    rpc_manager.reset_local_ports()
    try:
        import rpc_tls
        rpc_tls.reset_http_routes()
    except Exception:
        pass
    # Engine toggle (ARD §2): one read per generate() call. A bad engine
    # value raises here (startup error, never silent fallback); a missing
    # engine_registry module (partial checkout) keeps llama_cpp behavior.
    try:
        from engine_registry import load_settings as _engine_load
        engine_settings = _engine_load()
    except ImportError:
        engine_settings = {}
    engine = engine_settings.get("engine") or "llama_cpp"
    host = get_host(host_name or settings["host_name"])
    host_name = host["name"]
    host_os = host.get("os", "linux")
    # DEC-03 (AUDIT-T6 §1.6): the daemon's config FILE is engine-qualified.
    # Resolution order (engine_swap_config_path): explicit config_path
    # param -> global path (swap.yaml config_path) -> default; per-machine
    # override (machines.yaml swap_config_path) wins over the global;
    # llama.cpp's filename is kept verbatim.
    eff_path, fell_back = engine_swap_config_path(
        engine, config_path, host_name)
    swap_dir = _swap_dir(host, eff_path)
    # DEC-13 (T2-G8): scripts live in a per-engine subdir so one engine's
    # start-*.sh can never overwrite the other's (the config FILE is
    # already engine-qualified from DEC-03; this closes the gap for the
    # script/sidecar side of the push).
    scripts_dir = _scripts_subdir(swap_dir, engine)
    abs_config = _host_config_path(host, eff_path)
    models = {}
    scripts = {}      # fname -> content (host-side, scripts_dir)
    script_mids = set()
    entries = []      # per-model: (key, model_id, mode)
    taken = set()
    warnings = []
    skipped = []
    # deployment label → SERVE GROUP name (e.g. "mid--DAD" → "aibox3-only").
    # Built BEFORE _process_one runs: the remote-local launcher writes its
    # actual-port state under the GROUP name when grouped (group-scoped
    # kills = the swap kick-out semantic) and cmdStop reads the same key
    # — resolution happens here at push time, nothing hard-coded in the
    # generated scripts. Same engine gate as the group block below (DEC-17).
    _label_to_group = {}
    _label_to_exclusive = set()
    for sg in cfg.swap_groups.all():
        if (sg.get("engine") or "llama_cpp") != engine:
            continue
        if sg.get("exclusive"):
            for mem in (sg.get("members") or []):
                _label_to_exclusive.add((mem or "").strip())
        for mem in (sg.get("members") or []):
            _label_to_group.setdefault((mem or "").strip(),
                                       (sg.get("name") or "").strip())
    def _deployment_key(base_mid, variant_label, taken_set):
        """Variant swap key: base + '--' + sanitized label, deduped via taken."""
        safe = "".join(c if c.isalnum() or c in "-_" else "-" for c in (variant_label or "").strip())
        safe = safe.strip("-") or "variant"
        cand = f"{base_mid}--{safe}"
        # Use _swap_key dedup logic via taken
        tmp = {"model_id": cand}
        k, w = _swap_key(tmp, taken_set)
        return k, w

    def _wrap_cmdstop(mid_for_key, cmdstop, force=False):
        """Wrap secret-bearing cmdStop in a pushed script.

        llama-swap expands `${...}` in cmd/cmdStop as macros; an agent token
        placeholder like ${AGENT_TOKEN_WINBOX} made the whole config fail
        with "unknown macro". Run the command from a bash script that sources
        swap-secrets.env instead, so no macro syntax reaches llama-swap.
        """
        if not cmdstop or host_os == "windows":
            return cmdstop
        needs = force or any(tok in cmdstop for tok in (
            "${AGENT_TOKEN_", "$AGENT_TOKEN_"))
        if not needs:
            return cmdstop
        safe = "".join(c if c.isalnum() or c in "-_."
                       else "-" for c in str(mid_for_key or "model"))
        safe = safe.strip("-") or "model"
        fname = f"stop-{safe}.sh"
        scripts[fname] = (
            "#!/bin/bash\n"
            "set -uo pipefail\n"
            f"source \"{scripts_dir}/{SIDECAR_NAME}\" 2>/dev/null || true\n"
            f"{cmdstop}\n"
        )
        return f'/bin/bash \"{scripts_dir}/{fname}\"' 

    def _process_one(deploy_model, mid_for_key, label_for_log, is_variant=False):
        # SERVE-GROUP key for the actual-port state file, by group kind:
        # - exclusive (take-turns) group: the GROUP name — cmdStop kills
        #   every port the group recorded, which IS the swap kick-out.
        # - co-serve group (swap:false, e.g. aibox2) or ungrouped: the
        #   deployment label itself — an explicit evict kills only its
        #   own server. Sharing the file here would let the LAST-launched
        #   member's port shadow the file and turn "evict Laya" into
        #   "kill nomic" (ports overwrite each other).
        # mid_for_key is the deployment label ("mid" / "mid--variant") —
        # resolved at push time, nothing hard-coded.
        _sg_key = _label_to_group.get(mid_for_key) \
            or (deploy_model.get("group") or "") or mid_for_key
        if mid_for_key not in _label_to_exclusive:
            # co-serve/ungrouped: scope the state file to THIS deployment,
            # not the group (see comment above)
            _sg_key = mid_for_key
        servers = deploy_model.get("servers") or []
        if not servers:
            skipped.append(mid_for_key)
            warnings.append(f"{mid_for_key}: no servers configured, skipped")
            return
        missing = []
        for s in servers:
            if s == host_name:
                continue
            try:
                cfg.machines.require(s)
            except ValueError:
                missing.append(s)
        if missing:
            skipped.append(mid_for_key)
            warnings.append(f"{mid_for_key}: unknown machine(s) {missing}, skipped")
            return
        if host_name not in servers:
            warnings.append(
                f"{mid_for_key}: host {host_name} not in servers, added as master")
        peers = [s for s in servers if s != host_name]
        # CUSTOM runtime (e.g. winbox-iq3_s): no GGUF served by the farm —
        # a remote box runs its own server; the farm starts it through the
        # peer agent and proxies the OpenAI API to it. Handled before the
        # llama.cpp branches (and the GGUF gate below) so a missing
        # base_path never reads as HF-format.
        if (deploy_model.get("runtime") or "") == "custom":
            try:
                _process_custom(deploy_model, mid_for_key, host_name,
                                peers, is_variant)
            except (ValueError, KeyError) as e:
                skipped.append(mid_for_key)
                warnings.append(f"{mid_for_key}: " + public_error(e, "invalid config") + ", skipped")
            return
        # LAUNCH-MODE (llama.cpp): rpc | local | auto. AUTO is the default
        # and decides from HARDWARE, not user selection: if every selected
        # device chip belongs to ONE peer box (no host chips, no spread
        # across machines), the whole deployment runs there LOCALLY —
        # llama-server on that box, its own GPUs, zero RPC network hops —
        # and llama-swap fronts it via proxy so the farm keeps one API at
        # the host. Any mixed/multi-box order falls back to RPC chaining.
        # An explicit launch_mode: local / rpc on the model (or variant)
        # overrides the heuristic.
        local_mode = _resolve_launch_mode(deploy_model, host_name, peers)
        # Engine vocabulary mirror (DEC-11 in reverse): a model whose
        # checkpoint is HF-format (safetensors dir, format 'hf' or a
        # base_path not ending .gguf) has no llama.cpp presence —
        # llama-server cannot serve it, and the RPC wrapper the
        # llama.cpp branch would emit is garbage pointing at an HF dir.
        fmt = (deploy_model.get("format") or
               ("gguf" if str(deploy_model.get("base_path") or "")
                .lower().endswith(".gguf") else "hf"))
        if fmt not in ("gguf", None, ""):
            skipped.append(mid_for_key)
            warnings.append(
                f"{mid_for_key}: HF-format checkpoint has no llama.cpp "
                "presence (no GGUF to serve) — skipped")
            return
        # key handling: primary uses original _swap_key on model, variants use deployment_key
        if is_variant:
            key, dup_warn = _deployment_key(mid_for_key.split("--")[0], deploy_model.get("_variant_label",""), taken)
        else:
            key, dup_warn = _swap_key(deploy_model, taken)
        if dup_warn:
            warnings.append(dup_warn)
        try:
            import cascade_tune
            if cascade_tune.is_cascade_bin(deploy_model.get("llama_bin")):
                for why in cascade_tune.plan_stale(deploy_model):
                    warnings.append(f"{mid_for_key}: Cascade plan is out of date: {why}")
        except Exception:  # noqa: BLE001
            pass
        try:
            master, peer_objs = rpc_manager._split_servers(
                [host_name] + peers, host_name)
            cmd = rpc_manager.build_llama_command(
                deploy_model, [host_name] + peers, master_name=host_name)
        except (ValueError, KeyError) as e:
            skipped.append(mid_for_key)
            warnings.append(f"{mid_for_key}: " + public_error(e, "invalid config") + ", skipped")
            return
        # local mode with a REMOTE llama-server box: llama-swap's cmd IS
        # the launcher (asks the peer agent to start/reuse llama-server on
        # that box, waits for the port) and the proxy fronts it. The launcher
        # only waits for TCP — model LOAD takes another 1-3 min, during
        # which llama-server answers /health with 503 "Loading model".
        # checkEndpoint=/health makes llama-swap poll until 200 (bounded
        # by healthCheckTimeout 7200) — the client's first request WAITS
        # for the load instead of surfacing a 502/503.
        if local_mode == "local" and peer_objs:
            peer_m = peer_objs[0]
            # The remote llama-server's port: launch_mode_local_port when
            # pinned; else DETERMINISTIC AUTO-ASSIGN from the same hash
            # mechanism as RPC ports (md5(model_id\0peer) % range, base
            # 52000 — clear of the RPC range 51000-51499 and Windows
            # excluded ranges). Same inputs → same port, so the config
            # and a re-launched model reuse their own port, and N local
            # variants on one box never collide no matter how many there
            # are. The launcher rolls forward when busy, so the value is
            # the probe point, not gospel.
            raw_port = deploy_model.get("launch_mode_local_port")
            if raw_port:
                try:
                    remote_port = int(raw_port)
                except (TypeError, ValueError):
                    remote_port = rpc_manager.LOCAL_PORT_BASE
                rpc_manager.reserve_local_port(remote_port)
            else:
                # auto: deterministic + collision-free within this plan
                remote_port = rpc_manager.local_port_for(
                    mid_for_key, peer_m["name"])
            remote_ip = (peer_m.get("ip") or "").strip()
            remote_os = peer_m.get("os", "linux")
            # Native llama-server start/stop on the peer through the agent.
            # Agent-only: there is no shell transport in the load path.
            if agent_client.should_use_agent(peer_m):
                payload = rpc_manager.remote_local_agent_payload(
                    deploy_model, peer_m, remote_port, state_key=_sg_key)
                # Remote-local llama-server is a plain-HTTP server that the
                # peer binds on 0.0.0.0. Reach it directly at the peer IP.
                # The mTLS tunnel is only created by /rpc/ensure on the peer;
                # /llama/start does NOT open one, so routing the model through
                # the master's 127.0.0.1 proxy made swap's /health check reset
                # forever and the model stayed "starting". RPC servers keep
                # mTLS; remote-local model HTTP goes over the trusted LAN.
                proxy_host = remote_ip
                payload_name = f"agent-{mid_for_key}.json"
                scripts[payload_name] = json.dumps(payload) + "\n"
                script_name = f"start-{mid_for_key}.sh"
                scripts[script_name] = _agent_llama_start_script(
                    scripts_dir, peer_m, remote_port, payload_name,
                    probe_host=proxy_host)
                stop_name = f"stop-{mid_for_key}.sh"
                scripts[stop_name] = _agent_llama_stop_script(
                    scripts_dir, peer_m, remote_port, _sg_key)
                script_mids.add(mid_for_key)
                models[key] = {
                    "cmd": (
                        f"/bin/bash -c 'source \"{scripts_dir}/swap-secrets.env\" "
                        f"2>/dev/null; exec /bin/bash \"{scripts_dir}/{script_name}\"'"),
                    "proxy": f"http://{proxy_host}:{remote_port}",
                    "cmdStop": f'/bin/bash "{scripts_dir}/{stop_name}"',
                    "checkEndpoint": "/health",
                    "ttl": max(0, int(deploy_model.get("ttl") or 0)),
                }
                entries.append({"key": key, "model_id": mid_for_key,
                                "mode": "remote-proxy",
                                "pinned": bool(deploy_model.get("pinned")),
                                "ttl": max(0, int(deploy_model.get("ttl") or 0)),
                                "variant": deploy_model.get("_variant_label") or None,
                                "base_model": mid_for_key.split("--")[0],
                                "rpc_map": {}})
                return
            warnings.append(
                f"{mid_for_key}: peer agent required for remote-local launch")
            return
            entries.append({"key": key, "model_id": mid_for_key,
                            "mode": "remote-proxy",
                            "pinned": bool(deploy_model.get("pinned")),
                            "ttl": max(0, int(deploy_model.get("ttl") or 0)),
                            "variant": deploy_model.get("_variant_label") or None,
                            "base_model": mid_for_key.split("--")[0],
                            "rpc_map": {}})
            return
        # MLX runtime never uses RPC peers: force the direct-command path
        if (deploy_model.get("runtime") or "llama") == "mlx" and peer_objs:
            warnings.append(
                f"{mid_for_key}: MLX runtime ignores RPC peers "
                f"(single machine only)")
            peer_objs = []
        import cascade_launch
        import cascade_tune
        cascade = host_os in ("linux", "macos") and cascade_launch.applies(deploy_model)
        if cascade:
            # a Cascade model planned by Tune: its peers run Cascade stages
            # (the planner's scripts, started through their agents), not
            # ggml-rpc-server; the main server runs here (cascade_launch.py)
            script_name = f"start-{mid_for_key}.sh"
            text, extra = cascade_launch.render(deploy_model, master, peer_objs)
            scripts[script_name] = text
            scripts.update(extra)
            script_mids.add(mid_for_key)
            models[key] = {
                "cmd": f"/bin/bash -c 'source \"{scripts_dir}/swap-secrets.env\" 2>/dev/null; exec /bin/bash \"{scripts_dir}/{script_name}\" \"${{PORT}}\"'"}
            models[key]["cmdStop"] = _wrap_cmdstop(
                mid_for_key, cascade_launch.cmdstop(scripts_dir, script_name), force=True)
        elif host_os in ("linux", "macos") and peer_objs and cascade_tune.is_cascade_model(deploy_model):
            # a Cascade server cannot run ggml-rpc peers: without a saved plan there is no launch, say so
            script_name = f"start-{mid_for_key}.sh"
            scripts[script_name] = cascade_launch.needs_tune_script(mid_for_key)
            script_mids.add(mid_for_key)
            models[key] = {"cmd": f"/bin/bash \"{scripts_dir}/{script_name}\""}
            warnings.append(f"{mid_for_key}: a Cascade model on several machines needs a Tune before it can load")
        elif host_os in ("linux", "macos"):
            script_name = f"start-{mid_for_key}.sh"
            if peer_objs:
                scripts[script_name] = rpc_manager._render_rpc(
                    deploy_model, master, peer_objs, cmd=cmd)
            else:
                scripts[script_name] = rpc_manager._render_single_node(
                    deploy_model, master)
            script_mids.add(mid_for_key)
            # vault-only secrets: multi-node scripts read AGENT_TOKEN_<NAME>
            # at runtime (see _render_rpc). llama-swap launches the cmd
            # directly with no env of ours, so source the pushed sidecar
            # (swap-secrets.env — written from the vault at push time,
            # 0600, never committed). Single-node scripts ignore it
            # harmlessly (source fails silently, they need no agent).
            models[key] = {
                "cmd": f"/bin/bash -c 'source \"{scripts_dir}/swap-secrets.env\" 2>/dev/null; exec /bin/bash \"{scripts_dir}/{script_name}\" \"${{PORT}}\"'"}
            if peer_objs:
                _rpc_stop = _rpc_cmdstop(deploy_model, peer_objs)
                if _rpc_stop:
                    models[key]["cmdStop"] = _wrap_cmdstop(
                        mid_for_key, _rpc_stop, force=True)
        else:
            cmd = cmd.replace('"$PORT"', "${PORT}")
            if host_os == "windows":
                cmd = cmd.replace(" \\\n  ", " ")
                models[key] = {"cmd": cmd}
            else:
                models[key] = {"cmd": _LiteralStr(cmd)}
        # MLX models: mlx_lm.server has no /health endpoint, so point
        # llama-swap's probe at /v1/models instead
        if (deploy_model.get("runtime") or "llama") == "mlx":
            models[key]["checkEndpoint"] = "/v1/models"
        # DEC-13 (T2-G4): wire the model's ttl into the swap entry — the
        # key was previously read, zeroed, and dropped, so per-model
        # auto-unload config silently did nothing. Absent/None = 0
        # (llama-swap default: never unload), same as before; negative
        # values are clamped to 0 so a typo can't mean "unload instantly".
        try:
            ttl = max(0, int(deploy_model.get("ttl") or 0))
        except (TypeError, ValueError):
            ttl = 0
        pinned = bool(deploy_model.get("pinned"))
        models[key]["ttl"] = ttl
        # visualizer RPC map: exact RPC<N> -> (machine, resource) numbering
        rpc_map = rpc_manager.compute_rpc_map(deploy_model, master, peer_objs)
        entries.append({"key": key, "model_id": mid_for_key,
                        "mode": "script" if mid_for_key in script_mids else "direct",
                        "pinned": pinned, "ttl": ttl,
                        "variant": deploy_model.get("_variant_label") or None,
                        "base_model": mid_for_key.split("--")[0] if is_variant else mid_for_key,
                        "rpc_map": rpc_map})

    def _custom_key(deploy_model, mid_for_key, is_variant):
        """Swap key through the shared dedup registry — a custom model can
        never silently collide with a machine-made entry (same rule as
        every generated model)."""
        if is_variant:
            key, dup_warn = _deployment_key(
                mid_for_key.split("--")[0],
                deploy_model.get("_variant_label", ""), taken)
        else:
            key, dup_warn = _swap_key(deploy_model, taken)
        if dup_warn:
            warnings.append(dup_warn)
        return key

    def _custom_ttl_pinned(deploy_model):
        try:
            ttl = max(0, int(deploy_model.get("ttl") or 0))
        except (TypeError, ValueError):
            ttl = 0
        return ttl, bool(deploy_model.get("pinned"))

    def _custom_record(key, mid_for_key, deploy_model, mode, ttl, pinned,
                       is_variant):
        entries.append({"key": key, "model_id": mid_for_key,
                        "mode": mode,
                        "pinned": pinned, "ttl": ttl,
                        "variant": deploy_model.get("_variant_label") or None,
                        "base_model": mid_for_key.split("--")[0]
                        if is_variant else mid_for_key,
                        "rpc_map": {}})

    def _process_custom(deploy_model, mid_for_key, host_name, peers,
                        is_variant=False):
        """llama-swap entry for runtime: custom (user custom configs).

        Raises ValueError on any bad spec — the caller maps it to
        skipped+warning, never a silent fallback (and a bad custom model
        never affects any other model's entry).
        """
        spec = deploy_model.get("custom") or {}
        validate_custom_spec(spec, where=f"model '{mid_for_key}'")
        kind = spec.get("kind") or "winbox-bat"
        if kind == "raw":
            _process_custom_raw(deploy_model, mid_for_key, spec, is_variant)
            return
        start_script, stop_script = _custom_scripts(spec)
        port = int(spec.get("port") or 8080)
        if len(peers) != 1:
            raise ValueError(
                "custom runtime is single-box only — "
                f"servers={deploy_model.get('servers')}")
        peer = cfg.machines.require(peers[0])
        if kind == "winbox-bat" and (peer.get("os", "linux")) != "windows":
            raise ValueError(
                f"custom winbox-bat needs a windows box, '{peers[0]}' "
                f"is {peer.get('os', 'linux')} — use kind: script for "
                "other platforms")
        remote_ip = (peer.get("ip") or "").strip()
        if not remote_ip:
            raise ValueError(f"machine '{peers[0]}' has no ip configured")
        stop_script = stop_script or _derive_stop_script(start_script)
        match_subs, name_pats = _custom_stop_lists(spec, start_script)
        key = _custom_key(deploy_model, mid_for_key, is_variant)
        if agent_client.should_use_agent(peer):
            start_name = f"start-{mid_for_key}.sh"
            stop_name = f"stop-{mid_for_key}.sh"
            scripts[start_name] = _agent_custom_start_script(
                scripts_dir, peer, start_script, port, stop_script,
                match_subs, name_pats)
            scripts[stop_name] = _agent_custom_stop_script(
                scripts_dir, peer, port, stop_script, match_subs, name_pats)
            script_mids.add(mid_for_key)
            models[key] = {
                "cmd": (
                    f"/bin/bash -c 'source \"{scripts_dir}/swap-secrets.env\" "
                    f"2>/dev/null; exec /bin/bash \"{scripts_dir}/{start_name}\"'"),
                "proxy": f"http://{remote_ip}:{port}",
                "checkEndpoint": "/health",
                "cmdStop": f'/bin/bash "{scripts_dir}/{stop_name}"',
            }
            _custom_record(key, mid_for_key, deploy_model, "script",
                           *_custom_ttl_pinned(deploy_model), is_variant)
            return
        return

    def _process_custom_raw(deploy_model, mid_for_key, spec, is_variant=False):
        """Kind raw: the user's own swap entry, passed through verbatim
        (after {SCRIPT}/{SECRETS} substitution). The farm namespaces the
        key + script filename and validates shapes — it never edits the
        entry semantics, so machine-made configs are untouched by
        construction (additive dict entries only)."""
        key = _custom_key(deploy_model, mid_for_key, is_variant)
        script_name = f"start-{mid_for_key}.sh"
        script_body = spec.get("script")
        if script_body is not None:
            text = script_body if script_body.endswith("\n") \
                else script_body + "\n"
            scripts[script_name] = text
            script_mids.add(mid_for_key)

        def _sub(text):
            # placeholder paths resolve per plan (scripts_dir is the
            # per-engine push dir); unknown {TOKENS} pass through untouched
            # so user shell expansions like ${PORT} survive verbatim.
            out = (text or "")
            if script_body is not None:
                out = out.replace(
                    _RAW_SCRIPT_TOKEN, f"{scripts_dir}/{script_name}")
            out = out.replace(
                _RAW_SECRETS_TOKEN, f"{scripts_dir}/{SIDECAR_NAME}")
            return out

        entry = {"cmd": _sub(spec.get("cmd"))}
        if (spec.get("proxy") or "").strip():
            entry["proxy"] = (spec.get("proxy") or "").strip()
        if (spec.get("checkEndpoint") or "").strip():
            entry["checkEndpoint"] = (spec.get("checkEndpoint") or "").strip()
        if spec.get("cmdStop") is not None:
            entry["cmdStop"] = _wrap_cmdstop(
                mid_for_key, _sub(spec.get("cmdStop")))
        if spec.get("env") is not None:
            entry["env"] = [f"{k}={v}"
                            for k, v in (spec.get("env") or {}).items()]
        ttl, pinned = _custom_ttl_pinned(deploy_model)
        entry["ttl"] = ttl
        models[key] = entry
        _custom_record(key, mid_for_key, deploy_model, "custom-raw",
                       ttl, pinned, is_variant)

    for model in cfg.list_models():
        mid = model.get("model_id") or model.get("_file", "unknown")
        # swap_disabled gate: the operator hides a model from the swap
        # entirely (Launch page disable button). Skipped with warning so
        # the omission is visible in the preview; re-enabling drops the
        # flag and the next push serves it again.
        if model.get("swap_disabled"):
            warnings.append(
                f"{mid}: disabled for swap (re-enable on the Launch page), "
                "skipped")
            continue
        # Load-balanced mode: selected devices are grouped by machine and
        # each machine gets a FULL model copy. No RPC split is generated.
        _lb_primary = False
        if model.get("load_balance"):
            import load_balance as _lb
            groups = _lb.groups_for_model(model)
            if not groups:
                warnings.append(
                    f"{mid}: load_balance enabled but no device_order chips "
                    "were selected; falling back to one deployment")
            else:
                for g in groups:
                    merged = dict(model)
                    merged.pop("variants", None)
                    merged["servers"] = [g["machine"]]
                    merged["device_order"] = g["device_order"]
                    merged["launch_mode"] = "local"
                    if merged.get("lb_keep_warm", True):
                        merged["pinned"] = True
                        merged["ttl"] = 0
                    merged["model_id"] = g["key"]
                    merged["name"] = ((model.get("name") or mid)
                                      + f" [{g['machine']}]")
                    _process_one(merged, g["key"],
                                 f"{mid} replica {g['machine']}",
                                 is_variant=False)
                _lb_primary = True
        # primary deployment (skipped when load-balanced replicas were emitted)
        if not _lb_primary:
            _process_one(model, mid, mid, is_variant=False)
        # variant deployments (if any) — each gets its own swap entry, inheriting base_path/name
        import load_balance as _lb
        for var in (model.get("variants") or []):
            label = (var.get("label") or "").strip()
            if not label:
                continue
            # merge: primary base + variant overrides
            merged = dict(model)
            # remove variants to avoid recursion
            merged.pop("variants", None)
            # child overrides — only when variant explicitly provides non-None value
            for k in ("servers", "group", "device_order", "device_order_policy",
                      "tensor_split_mode", "tensor_split", "fit_margin", "fit_ram_allow",
                      "expose", "pinned", "ttl",
                      "launch_mode", "launch_mode_local_port",
                      "lb_strategy", "lb_keep_warm", "lb_max_inflight"):
                if k in var and var[k] is not None:
                    merged[k] = var[k]
            # Load balancing is per-variant: a variant never inherits the
            # primary's load_balance flag — it opts in explicitly.
            merged["load_balance"] = bool(var.get("load_balance"))
            # llama_bin: if variant specifies non-empty, use it, else keep primary
            if var.get("llama_bin") is not None and (var.get("llama_bin") or "").strip():
                merged["llama_bin"] = var["llama_bin"]
            # flags: merge variant flags over primary (partial override keeps primary defaults)
            if var.get("flags") is not None and isinstance(var["flags"], dict) and var["flags"]:
                base_flags = dict(merged.get("flags") or {})
                base_flags.update(var["flags"])
                merged["flags"] = base_flags
            # ensure base fields remain
            merged["model_id"] = mid
            # a config may name its own copy of the model file (another box reads the NAS copy)
            merged["base_path"] = (var.get("base_path") or "").strip() or model.get("base_path")
            merged["name"] = model.get("name") or mid
            merged["_variant_label"] = label
            # the variant's own Cascade plan, or the primary's while it still fits (same rule as
            # rpc_manager._resolve_variant)
            rpc_manager._variant_cascade_plan(model, var, merged)
            var_mid = f"{mid}--{label}"
            # sanitize var_mid for script filename (filesystem safe)
            safe_mid = "".join(c if c.isalnum() or c in "-_." else "-" for c in var_mid)
            if merged["load_balance"]:
                try:
                    cap = max(1, int(merged.get("lb_max_inflight")
                                     or (merged.get("flags") or {}).get("parallel")
                                     or 1))
                except (TypeError, ValueError):
                    cap = 1
                merged.setdefault("flags", {})["parallel"] = cap
                lb_model = dict(merged)
                lb_model["model_id"] = var_mid
                groups = _lb.groups_for_model(lb_model)
                if groups:
                    for g in groups:
                        rep = dict(merged)
                        rep["servers"] = [g["machine"]]
                        rep["device_order"] = g["device_order"]
                        rep["launch_mode"] = "local"
                        if merged.get("lb_keep_warm", True):
                            rep["pinned"] = True
                            rep["ttl"] = 0
                        rep["model_id"] = g["key"]
                        rep["_variant_label"] = label
                        rep["name"] = ((model.get("name") or mid)
                                       + f" [{g['machine']}] {label}")
                        _process_one(
                            rep, g["key"],
                            f"{mid} variant {label} replica {g['machine']}",
                            is_variant=False)
                    continue
                warnings.append(
                    f"{mid} variant {label}: load_balance enabled but no "
                    "device_order chips selected; using one deployment")
            _process_one(merged, safe_mid, f"{mid} variant {label}", is_variant=True)
    doc = {
        "healthCheckTimeout": 7200,
        "env": _swap_env(host_name),
        "models": models,
    }
    # runtime secrets sidecar: pushed next to the scripts (0600) and sourced
    # by the wrapped model cmds above. Agent-only: it carries per-machine
    # AGENT_TOKEN_<NAME> values from the vault. Lives in the per-engine
    # scripts_dir (DEC-13) so each engine has its own copy.
    def _needs_sidecar_text(*texts):
        return any(t and ("AGENT_TOKEN_" in t or SIDECAR_NAME in t) for t in texts)

    if any(_needs_sidecar_text(c) for c in scripts.values()) or any(
            _needs_sidecar_text(e.get("cmd"), e.get("cmdStop"))
            for e in models.values()):
        import shlex as _shlex
        try:
            import secrets_vault as _vault
        except Exception:
            _vault = None
        lines = [
            "# llama-swap runtime secrets — generated at push time from the",
            "# encrypted vault (never committed, never baked into scripts).",
            "# Sourced by model launch commands before start-*.sh runs.",
        ]
        # Preserve tokens we cannot recompute. A process with a transient
        # wrong vault key (test sandbox, rotated key) must NEVER wipe the
        # real sidecar: blanking it makes every peer agent return 401 and
        # surfaces as the model "exiting prematurely" on the next start.
        existing_sidecar = {}
        try:
            _side_path = os.path.join(scripts_dir, SIDECAR_NAME)
            with open(_side_path, "r", encoding="utf-8") as _f:
                for _ln in _f:
                    _ln = _ln.strip()
                    if not _ln.startswith("export ") or "=" not in _ln:
                        continue
                    _k, _v = _ln[len("export "):].split("=", 1)
                    existing_sidecar[_k.strip()] = (
                        _v.strip().strip('"').strip("'"))
        except Exception:
            existing_sidecar = {}
        # Per-machine agent tokens: only the agent-native scripts reference
        # these; 0600 sidecar, generated from the vault at push time.
        for _m in cfg.machines.all():
            _var = _agent_token_var(_m.get("name"))
            _tok = ""
            if _vault is not None:
                try:
                    _tok = _vault.get_machine_agent_token(_m)
                except Exception:
                    _tok = ""
            if not _tok:
                _tok = existing_sidecar.get(_var, "")
            if _tok:
                lines.append(f"export {_var}={_shlex.quote(_tok)}")
        # The farm's model-server key: every llama-server launched here inherits LLAMA_API_KEY, and
        # the agent start scripts put FARM_UPSTREAM_KEY into the peer's launch request, so no model
        # server answers without it. The gateway sends it on every request it forwards.
        _up = ""
        if _vault is not None:
            try:
                _up = _vault.upstream_key()
            except Exception:
                _up = ""
        _up = _up or existing_sidecar.get(UPSTREAM_KEY_VAR, "")
        if _up:
            lines.append(f"export {UPSTREAM_KEY_VAR}={_shlex.quote(_up)}")
            lines.append(f"export LLAMA_API_KEY={_shlex.quote(_up)}")
        scripts[SIDECAR_NAME] = "\n".join(lines) + "\n"
    # skipped with a warning; a deployment claimed twice stays in the
    # first group (llama-swap requires unique membership).
    try:
        label_to_key = {}
        for e in entries:
            for cand in {e["key"], e["model_id"]} | (
                    {f'{e["base_model"]}--{e["variant"]}'}
                    if e.get("variant") else set()):
                label_to_key.setdefault(cand, e["key"])
        # Load-balanced public models are logical group members; expand
        # them to every replica key so a user's serve group still applies
        # to the model as a whole.
        lb_keys = {}
        for m in cfg.list_models():
            publics = []
            if m.get("load_balance"):
                publics.append((m.get("model_id") or "").strip())
            # per-variant load balancing: each opted-in variant is its own
            # logical public model with its own replica key set.
            for var in (m.get("variants") or []):
                label = str(var.get("label") or "").strip()
                if var.get("load_balance") and label:
                    publics.append(f"{m.get('model_id')}--{label}")
            for public in publics:
                if not public:
                    continue
                keys = [e["key"] for e in entries
                        if str(e.get("key") or "").startswith(
                            public + "__lb-")]
                if keys:
                    lb_keys[public] = keys
        claimed = {}
        swap_groups_out = {}
        for sg in cfg.swap_groups.all():
            # DEC-17: only the ACTIVE engine's serve groups participate —
            # the engine read at the top of generate() is the same value
            # /api/swap-groups filters on, so a group never lands in
            # another engine's swap config. A missing `engine` (legacy
            # YAML) reads as llama_cpp.
            if (sg.get("engine") or "llama_cpp") != engine:
                continue
            keys = []
            members = list(sg.get("members") or [])
            group_swap = bool(sg.get("swap"))
            if any(mem in lb_keys for mem in members) and group_swap:
                group_swap = False
                warnings.append(
                    f'serve group {sg.get("name")}: swap:true forced off '
                    "because load-balanced replicas must co-serve")
            for mem in members:
                if mem in lb_keys:
                    for k in lb_keys[mem]:
                        if k in claimed:
                            warnings.append(
                                f"serve group {sg.get('name')}: replica "
                                f"'{k}' already in '{claimed[k]}', skipped")
                            continue
                        claimed[k] = sg.get("name")
                        keys.append(k)
                    continue
                k = label_to_key.get(mem)
                if not k:
                    warnings.append(
                        f'serve group {sg.get("name")}: unknown deployment '
                        f"'{mem}', skipped")
                    continue
                if k in claimed:
                    warnings.append(
                        f"serve group {sg.get('name')}: '{mem}' already in "
                        f"'{claimed[k]}', skipped (one group per model)")
                    continue
                claimed[k] = sg.get("name")
                keys.append(k)
            if not keys:
                warnings.append(
                    f'serve group {sg.get("name")}: no resolvable members, '
                    f"skipped")
                continue
            swap_groups_out[sg["name"]] = {
                "swap": group_swap,
                "exclusive": bool(sg.get("exclusive", False)),
                "persistent": bool(sg.get("persistent", False)),
                "members": keys,
            }
        # Load-balanced replicas must co-serve or llama-swap will swap one
        # copy out when the next is loaded. If the operator did not put the
        # public model in a serve group, create a private co-serve group.
        for public, keys in lb_keys.items():
            free = [k for k in keys if k not in claimed]
            if not free:
                continue
            name = "lb-" + "".join(
                c if c.isalnum() or c in "-_" else "-" for c in public)
            swap_groups_out[name] = {
                "swap": False, "exclusive": False,
                "persistent": True, "members": free,
            }
            for k in free:
                claimed[k] = name
        # Serve groups are the only thing that decides what unloads what.
        # llama-swap puts any model left out of every group into its own
        # built-in "(default)" group, which is swap AND exclusive: using one
        # of those models unloads every other group on every machine (one
        # person's request then stops another person's model on another
        # box). So no model is left out: each ungrouped model joins an
        # automatic group for its machines, which takes turns there and
        # never clears other groups, and the operator is told to place it.
        for name, g in _auto_groups(entries, claimed, set(swap_groups_out)).items():
            swap_groups_out[name] = g
            for k in g["members"]:
                warnings.append(
                    f"'{k}' is not in a serve group: placed in '{name}' "
                    f"(takes turns on those machines, never unloads other "
                    f"groups). Add it to a serve group to choose.")
        if swap_groups_out:
            doc["groups"] = swap_groups_out
    except Exception as e:
        warnings.append(public_error(e, "serve groups skipped"))
    text = yaml.dump(doc, Dumper=_SwapDumper, default_flow_style=False,
                     sort_keys=False, allow_unicode=True)
    return {
        "host": host_name, "host_os": host_os,
        "abs_config": abs_config, "swap_dir": swap_dir,
        "scripts_dir": scripts_dir,
        "yaml": text, "models": sorted(models), "entries": entries,
        "scripts": sorted(scripts), "script_mids": sorted(script_mids),
        "skipped": skipped, "warnings": warnings, "_scripts": scripts,
    }


def _entry_servers(e) -> list:
    """Machines a generated deployment runs on (its variant's servers when
    the variant sets them, else the model's)."""
    try:
        m = cfg.get_model(e.get("base_model") or e.get("model_id")) or {}
    except Exception:
        m = {}
    servers = list(m.get("servers") or [])
    label = e.get("variant")
    if label:
        for v in (m.get("variants") or []):
            if str(v.get("label") or "") == str(label) and v.get("servers"):
                servers = list(v.get("servers"))
                break
    return sorted({str(x).strip() for x in servers if str(x).strip()},
                  key=str.lower)


def _auto_groups(entries, claimed, taken_names) -> dict:
    """Groups for deployments no serve group claimed: one per machine set,
    swap on (models sharing those machines take turns, so they cannot run
    a box out of memory together), exclusive off (never unloads any other
    group), not persistent."""
    by_machines = {}
    for e in entries:
        k = e.get("key")
        if not k or k in claimed:
            continue
        by_machines.setdefault(tuple(_entry_servers(e)), []).append(k)
    out = {}
    for machines, keys in sorted(by_machines.items()):
        base = "auto: " + (" + ".join(machines) if machines else "unplaced")
        name, n = base, 2
        while name in taken_names or name in out:
            name, n = f"{base} ({n})", n + 1
        out[name] = {"swap": True, "exclusive": False,
                     "persistent": False, "members": sorted(keys)}
    return out


def _swap_env(host_name):
    """llama-swap daemon env, per GPU vendor of the host machine.
    CUDA_DEVICE_ORDER is NVIDIA-only; on AMD hosts only P2P is set.
    GGML_SCHED_DEBUG/GGML_RPC_DEBUG are always added: 3 in logged mode
    (ground truth for visualizer), 0 in performance mode (perf_mode)."""
    import gpu_vendor
    host = None
    try:
        host = cfg.machines.require(host_name)
    except Exception:
        pass
    v = gpu_vendor.normalize_vendor((host or {}).get("gpu_vendor"))
    # Generic debug flags apply to every backend/OS. Vendor env only where
    # it means something: Metal/CPU need none; AMD/Intel get their own.
    import perf_mode
    _dbg = perf_mode.debug_level()
    base = {"GGML_SCHED_DEBUG": _dbg, "GGML_RPC_DEBUG": _dbg}
    if v in ("apple", "cpu"):
        return base
    if v == "amd":
        return {**base, "GGML_CUDA_P2P": "1"}
    if v == "intel":
        return {**base, "SYCL_CACHE_PERSISTENT": "1"}
    return {**base, "CUDA_DEVICE_ORDER": "PCI_BUS_ID", "GGML_CUDA_P2P": "1"}


def _swap_dir(host, config_path):
    """Directory the config (and generated scripts) live in, host-side."""
    abs_path = _host_config_path(host, config_path)
    if host.get("os", "linux") == "windows":
        return abs_path.rsplit("\\", 1)[0] if "\\" in abs_path \
            else os.path.dirname(abs_path)
    import posixpath
    return posixpath.dirname(abs_path)


# ---------------- path helpers ----------------
def _host_home(host):
    """Home directory on the host (local, or through the peer agent)."""
    if local_node.is_local(host):
        return os.path.expanduser("~")
    home = agent_client.info(host).get("home")
    if not home:
        raise ValueError(f"{host.get('name')}: agent did not report a home dir")
    return home


def _expand_remote(path, home, os_type="linux"):
    if path.startswith("~/"):
        return home + path[1:]
    if os_type == "windows":
        # expand %USERPROFILE% (cmd) and $env:USERPROFILE (powershell) forms.
        for var in ("%USERPROFILE%", "$env:USERPROFILE"):
            if var.lower() in path.lower():
                return path.lower().replace(var.lower(), home)
    return path


def _expand_local(path, os_type):
    if os_type == "windows":
        return os.path.expandvars(os.path.expanduser(path))
    return os.path.expanduser(path)


def _run(host, cmd, timeout=30):
    """Run a shell command on the LOCAL host.

    Remote host work goes through the peer agent's typed endpoints; a
    remote host reaching this helper is a bug, so it fails loudly instead
    of inventing a shell transport.
    """
    if not local_node.is_local(host):
        return 1, "", "remote shell transport removed; use the peer agent"
    is_win = host.get("os", "linux") == "windows"
    return rpc_manager._run_local(cmd, is_win, timeout)


def _write_host(host, remote_path, text, mode=None):
    """Write text to a file on the host (local or SFTP).

    Returns False when a local file already held exactly `text` (nothing
    written), True otherwise. Remote writes always count as written.

    Local writes are atomic (temp file + os.replace) so a stale
    root-owned file in a user-writable directory gets replaced cleanly
    instead of raising Errno 13. This is the fresh-install-safe path:
    no manual chown required.
    """
    is_local = local_node.is_local(host)
    if is_local:
        # Skip a byte-identical write so llama-swap's --watch-config does not
        # reload (and stop a running model) just because a save re-pushed the
        # same config.
        try:
            with open(remote_path, "r", encoding="utf-8",
                      errors="replace") as f:
                if f.read() == text:
                    if mode is not None:
                        try:
                            os.chmod(remote_path, int(mode))
                        except OSError:
                            pass
                    return False
        except OSError:
            pass
        parent = os.path.dirname(remote_path) or "."
        os.makedirs(parent, exist_ok=True)
        import tempfile
        fd, tmp = tempfile.mkstemp(dir=parent, prefix=".tmp-swap-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
            os.replace(tmp, remote_path)
            if mode is not None:
                os.chmod(remote_path, int(mode))
        except PermissionError as e:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            owner = "unknown"
            try:
                st = os.stat(remote_path)
                # pwd is POSIX-only; resolve the owner name best-effort
                if hasattr(os, "geteuid"):
                    import pwd
                    try:
                        owner = pwd.getpwuid(st.st_uid).pw_name
                    except KeyError:
                        owner = str(st.st_uid)
                else:
                    owner = str(st.st_uid)
            except OSError:
                st = None
            hint = (
                f"Permission denied writing '{remote_path}' "
                f"(owner: {owner}, you: {os.environ.get('USER', os.environ.get('USERNAME', '?'))}). "
                f"Fix: sudo chown $USER '{remote_path}' "
                f"or sudo chown -R $USER '{parent}'"
            )
            raise PermissionError(f"{e}. {hint}") from e
        return True
    agent_client.file_write(host, remote_path, text, mode=mode)
    return True


def _host_config_path(host, config_path):
    """Absolute config path on the host (expands ~ / %USERPROFILE%)."""
    is_local = local_node.is_local(host)
    if is_local:
        return _expand_local(config_path, host.get("os", "linux"))
    os_type = host.get("os", "linux")
    home = _host_home(host)
    return _expand_remote(config_path, home, os_type)


# ---------------- daemon control ----------------
def _port_open(host, port):
    if local_node.is_local(host):
        return rpc_manager._local_port_open(port)
    try:
        return bool(agent_client.port_open(host, port).get("open"))
    except Exception:
        return False


def _process_running(host):
    os_type = host.get("os", "linux")
    if not local_node.is_local(host):
        try:
            return bool(agent_client.service_status(host).get("running"))
        except Exception:
            return False
    if os_type == "windows":
        code, out, _ = _run(
            host, 'powershell -NoProfile -Command "(Get-Process -Name '
            'llama-swap -ErrorAction SilentlyContinue).Count"', timeout=15)
        if code != 0:
            return False
        try:
            return int((out or "0").strip().splitlines()[-1]) > 0
        except (ValueError, IndexError):
            return False
    if os_type == "macos":
        # macOS has no pgrep; fall back to a port probe (llama-swap is
        # always a TCP listener, so this is sufficient)
        try:
            port = int(load_settings().get("listen_port") or 8080)
        except (ValueError, TypeError):
            port = 8080
        return bool(_port_open(host, port))
    code, out, _ = _run(
        host, 'pgrep -f "llama-[s]wap" >/dev/null 2>&1 && echo yes || echo no',
        timeout=15)
    return code == 0 and "yes" in out


def _start_windows_local(binary, config_path, port):
    import subprocess
    log = os.path.join(rpc_manager.GENERATED_DIR, "llama-swap.log")
    os.makedirs(rpc_manager.GENERATED_DIR, exist_ok=True)
    cmd = f'{binary} --config "{config_path}" --listen 127.0.0.1:{port} {SWAP_DAEMON_ARGS}'
    proc = subprocess.Popen(
        cmd, shell=True, stdout=open(log, "w", encoding="utf-8"),
        stderr=subprocess.STDOUT,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP
        | subprocess.DETACHED_PROCESS,
    )
    return proc.pid


def _start_windows_remote(host, binary, config_path, port):
    """Start llama-swap on a remote Windows host through the peer agent."""
    binary = _resolve_binary(host, binary)
    try:
        return agent_client.service_start(
            host, "llama-swap", binary, config_path, port)
    except Exception as e:
        return {"error": f"agent service start failed: {e}"}


def _installer_swap_path(host):
    """Where swap_installer installs llama-swap on this host's OS."""
    import swap_installer
    if host.get("os", "linux") == "windows":
        return os.path.join(os.path.expandvars(swap_installer.DEST_WIN),
                            "llama-swap.exe")
    return os.path.join(os.path.expanduser(swap_installer.DEST_POSIX),
                        "llama-swap")


def _resolve_binary(host, binary):
    """systemd ExecStart needs an absolute path; bare 'llama-swap' is
    rejected as a bad unit setting. A bare 'llama-swap' resolves to where
    swap_installer installs it; otherwise resolve via PATH on the target
    host, falling back to the literal value (setsid fallback still
    works)."""
    import shutil
    if local_node.is_local(host):
        if binary == "llama-swap":
            installed = _installer_swap_path(host)
            if os.path.isfile(installed):
                return installed
        expanded = os.path.expanduser(os.path.expandvars(binary))
        found = shutil.which(expanded)
        if found:
            return found
        if os.path.isabs(expanded):
            return expanded
        found = shutil.which(binary)
        return found or expanded
    try:
        found = agent_client.which(host, binary).get("path")
        return found or binary
    except Exception:
        return binary


def _systemd_unit(binary, config_path, port):
    return (
        "[Unit]\n"
        "Description=llama-swap (managed by Llama RPC Farm)\n"
        "After=network-online.target\n"
        "Wants=network-online.target\n\n"
        "[Service]\n"
        f'ExecStart={binary} --config "{config_path}" --listen 127.0.0.1:{port} {SWAP_DAEMON_ARGS}\n'
        # on-failure (not always): a crash still resurrects the daemon,
        # but an intentional stop/kill stays stopped. With `always` every
        # pkill — including the restart script's and launch's own
        # stop step — was undone 5s later, looking like the daemon
        # "keeps restarting over and over".
        "Restart=on-failure\n"
        "RestartSec=5\n\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )


def _start_linux_service(host, binary, config_path, port):
    """systemd user service; falls back to a detached background process.
    macOS has no systemctl and no setsid — nohup is the portable fallback."""
    is_local = local_node.is_local(host)
    binary = _resolve_binary(host, binary)
    if not is_local:
        try:
            return agent_client.service_start(
                host, "llama-swap", binary, config_path, port)
        except Exception as e:
            return {"error": f"agent service start failed: {e}"}
    unit_path = os.path.expanduser("~/.config/systemd/user/llama-swap.service")
    is_mac = host.get("os", "linux") == "macos"
    if not is_mac:
        _write_host(host, unit_path, _systemd_unit(binary, config_path, port))
        code, out, err = _run(
            host, "systemctl --user daemon-reload && "
            "systemctl --user enable --now llama-swap", timeout=30)
        if code == 0:
            return {"method": "systemd", "pid": None}
    # fallback: plain background process. setsid (util-linux) is missing on
    # macOS; nohup + & is universally available on POSIX.
    detach = "nohup" if is_mac else "setsid"
    log = "$HOME/llama-swap.log" if not is_local \
        else os.path.join(rpc_manager.GENERATED_DIR, "llama-swap.log")
    cmd = (f"{detach} {binary} --config \"{config_path}\" --listen 127.0.0.1:{port} {SWAP_DAEMON_ARGS} "
           f"</dev/null >{log} 2>&1 & echo \"PID=$!\"")
    if is_local:
        import subprocess
        os.makedirs(rpc_manager.GENERATED_DIR, exist_ok=True)
        proc = subprocess.Popen(
            ["bash", "-c", cmd],
            stdout=open(log, "w", encoding="utf-8"),
            stderr=subprocess.STDOUT, start_new_session=True)
        pid = proc.pid
    else:
        code, out, err = _run(host, cmd, timeout=15)
        pid = None
        if code == 0:
            for line in out.splitlines():
                if line.startswith("PID="):
                    pid = line[4:].strip()
    return {"method": f"{detach}-fallback", "pid": pid,
            "systemd_error": "" if is_mac else (err or out or "")[-300:]}


# DEC-06 compat alias: existing tests and external callers still speak
# `generate`; the name retires with the dead-key sweep (Card 15).
generate = launch_plan


def _scripts_subdir(swap_dir, engine):
    """Per-engine script subdir under the config dir (DEC-13, T2-G8):
    swap/<engine>/ — start-*.sh + sidecar for ONE engine never collide
    with the other engine's files, and toggling engines can never
    overwrite the inactive engine's scripts. Only linux hosts get
    scripts (windows embeds direct cmds), so a forward-slash join is
    safe even though swap_dir itself may be windows-styled."""
    return f"{swap_dir}/swap/{engine}"


def _ensure_host_dir(host, path):
    """Create a directory on the host (local or remote) if missing."""
    if local_node.is_local(host):
        try:
            os.makedirs(path, exist_ok=True)
        except OSError:
            pass
        return
    agent_client.file_mkdir(host, path)


_BACKUPS_KEEP = int(os.environ.get("FARM_SWAP_BACKUPS_KEEP", "10"))


def _prune_local_backups(path, keep=None):
    """Keep only the newest `keep` <path>.bak-<stamp> copies (stamps sort
    chronologically). Every push used to add one per file, forever."""
    keep = _BACKUPS_KEEP if keep is None else keep
    d, base = os.path.split(path)
    try:
        olds = sorted(n for n in os.listdir(d or ".")
                      if n.startswith(base + ".bak-"))
    except OSError:
        return
    for n in olds[:-keep] if keep > 0 else olds:
        try:
            os.remove(os.path.join(d, n))
        except OSError:
            pass


def _backup_host_file(host, path, stamp, new_content=None):
    """Copy an existing host-side file to <path>.bak-<stamp> before it is
    overwritten (DEC-13, T2-G4). Returns the backup path, or None when the
    source doesn't exist. Never raises — backup is best-effort, the write
    itself is the hard gate.

    Skips the secrets sidecar (it is regenerated from the vault, and copies
    would only multiply agent tokens on disk) and, locally, files whose
    content is not changing; local backups are pruned to the newest
    FARM_SWAP_BACKUPS_KEEP (default 10)."""
    if os.path.basename(path) == SIDECAR_NAME:
        return None
    if not local_node.is_local(host):
        try:
            res = agent_client.file_backup(host, path, stamp)
            return res.get("backup") if res.get("backed_up") else None
        except Exception:
            return None
    bak = f"{path}.bak-{stamp}"
    if not os.path.exists(path):
        return None
    if new_content is not None:
        try:
            with open(path, "r", encoding="utf-8") as f:
                if f.read() == new_content:
                    return None
        except (OSError, UnicodeDecodeError):
            pass
    import shutil
    try:
        shutil.copy2(path, bak)
    except OSError:
        return None
    _prune_local_backups(path)
    return bak


def push_scripts():
    """Regenerate + write the swap config and per-model scripts from the
    current wrapper model configs, WITHOUT touching peers or the daemon.
    For Tune/callers that just changed a config: makes the winner live
    for the NEXT load (already-loaded instances keep serving until
    evicted).

    DEC-13 (T2-G4): hardened push — validate BEFORE overwrite, and back
    up every existing file we are about to clobber. A plan whose YAML
    does not parse aborts the push with {"error": ...} and nothing is
    written; surviving operator configs/scripts get a .bak-<timestamp>
    copy first.
    Returns {"written": [...], "changed": [...], "backups": [...], "validated": bool,
             "warnings": [...] } (or {"error": ...} on abort)."""
    settings = load_settings()
    gen = launch_plan(settings["config_path"], settings["host_name"])
    # validate BEFORE any overwrite: a plan that cannot parse must never
    # reach the host, or the daemon is left with a dead routing table.
    try:
        import yaml as _yaml
        _yaml.safe_load(gen["yaml"])
    except Exception as ye:
        return {"error": f"generated config does not parse; nothing "
                         f"written: {ye}", "validated": False,
                "warnings": gen.get("warnings", [])}
    host = cfg.machines.require(gen["host"])
    is_local = local_node.is_local(host)
    abs_config = gen["abs_config"]
    scripts_dir = gen.get("scripts_dir") or gen["swap_dir"]
    _ensure_host_dir(host, scripts_dir)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backups = []
    # back up the config + every script we are about to overwrite
    for dest, content in ([(abs_config, gen["yaml"])]
                          + [(f"{scripts_dir}/{fname}", body)
                             for fname, body in gen["_scripts"].items()]):
        bak = _backup_host_file(host, dest, stamp, new_content=content)
        if bak:
            backups.append(bak)
    written = [abs_config]
    changed = [abs_config] if _write_host(host, abs_config, gen["yaml"]) else []
    for fname, content in gen["_scripts"].items():
        dest = scripts_dir + "/" + fname
        if _write_host(host, dest, content,
                       mode=0o600 if fname == SIDECAR_NAME else 0o755):
            changed.append(dest)
        written.append(dest)
    # Secure RPC: keep master-side mTLS client proxies in sync with the
    # deployment endpoints. No-op (and stops stale proxies) when off.
    try:
        import rpc_tls
        sec = rpc_tls.refresh_local_proxies()
        if sec.get("error"):
            gen.setdefault("warnings", []).append(
                f"rpc_security: {sec['error']}")
        elif sec.get("enabled"):
            for p in sec.get("proxies", []):
                if p.get("error"):
                    gen.setdefault("warnings", []).append(
                        f"rpc_security: {p['ip']}:{p['port']}: {p['error']}")
    except Exception as e:
        gen.setdefault("warnings", []).append(
            f"rpc_security: proxy refresh skipped: {e}")
    return {"written": written, "changed": changed, "backups": backups,
            "validated": True,
            "warnings": gen.get("warnings", []),
            "models": gen.get("models", [])}


# Automatic re-push after a peer's IP heals (MAC/ARP or agent discovery).
# One push at a time: repeated heals coalesce into the in-flight push, which
# re-reads machines.yaml at execution time and therefore picks up whatever
# the latest healed IP is.
_IP_REPUSH_LOCK = threading.Lock()
_IP_REPUSH_STATE = {"pending": False, "thread": None}


def _machine_refs(model, names):
    """True if this deployment record (base or variant) uses any machine."""
    if not isinstance(model, dict):
        return False
    for server in (model.get("servers") or []):
        if str(server) in names:
            return True
    # Device tokens are `<machine>-<resource>`; machine names contain
    # hyphens, so split at the LAST dash.
    for token in str(model.get("device_order") or "").split(","):
        token = token.strip()
        if not token:
            continue
        machine, sep, _resource = token.rpartition("-")
        if sep and machine in names:
            return True
    for machine in (model.get("expose") or {}):
        if str(machine) in names:
            return True
    return False


def models_referencing_machines(names):
    """Model ids whose base deployment or any variant touches `names`."""
    names = {str(n) for n in (names or []) if n}
    if not names:
        return []
    try:
        models = cfg.list_models()
    except Exception:
        return []
    out = []
    for model in models:
        mid = model.get("model_id") or model.get("_file") or ""
        if not mid:
            continue
        refs = _machine_refs(model, names)
        if not refs:
            refs = any(_machine_refs(variant, names)
                       for variant in (model.get("variants") or []))
        if refs:
            out.append(mid)
    return out


def repush_for_ip_change(changed_names, reason="ip-heal", background=True):
    """Regenerate + push the swap config/scripts after a peer IP changed.

    The generated `start-*.sh` wrappers and each remote-local model's
    `proxy:` URL bake the peer IP at push time, so healing machines.yaml
    alone leaves them pointing at the old, dead address until the next
    launch. llama-swap runs with --watch-config (SWAP_DAEMON_ARGS), so a
    push — no daemon restart, loaded models keep serving — is enough to
    make the healed IP routable again.

    Best-effort and coalesced: safe to call from synchronous status/heal
    paths. Set FARM_IP_REPUSH_DISABLE=1 to turn the automatic push off.
    """
    if (os.environ.get("FARM_IP_REPUSH_DISABLE") or "").lower() in (
            "1", "true", "yes", "on"):
        return {"scheduled": False, "reason": "disabled"}
    names = [str(n) for n in (changed_names or []) if n]
    if not names:
        return {"scheduled": False, "reason": "no machines"}
    try:
        if not status().get("running"):
            return {"scheduled": False, "reason": "swap not running"}
    except Exception as exc:
        return {"scheduled": False, "error": str(exc)}
    models = models_referencing_machines(names)
    if not models:
        return {"scheduled": False, "reason": "no models use those machines"}

    def _run():
        try:
            res = push_scripts()
            if res.get("error"):
                print(f"[ip-sync] swap repush ({reason}) aborted: "
                      f"{res['error']}")
            else:
                print(f"[ip-sync] swap repush ({reason}) wrote "
                      f"{len(res.get('written') or [])} file(s)")
        except Exception as exc:
            print(f"[ip-sync] swap repush ({reason}) failed: {exc}")
        finally:
            with _IP_REPUSH_LOCK:
                _IP_REPUSH_STATE["pending"] = False

    with _IP_REPUSH_LOCK:
        if _IP_REPUSH_STATE["pending"]:
            return {"scheduled": False, "reason": "push already pending",
                    "machines": names, "models": models}
        _IP_REPUSH_STATE["pending"] = True
    info = {"scheduled": True, "machines": names, "models": models,
            "reason": reason}
    if not background:
        _run()
        return info
    thread = threading.Thread(target=_run, daemon=True, name="ip-repush")
    _IP_REPUSH_STATE["thread"] = thread
    thread.start()
    return info


def launch(binary=None, listen_port=None, config_path=None,
           host_name=None):
    """Full orchestration: generate, backup, write, validate, peers up,
    stop leftovers, start daemon, health-check. Returns a steps report.

    generate() produces the single plan (paths, scripts, modes);
    this function only executes it.
    """
    settings = load_settings()
    if binary:
        settings["binary"] = binary
    if listen_port:
        settings["listen_port"] = int(listen_port)
    if config_path:
        settings["config_path"] = config_path
    if host_name is not None:
        settings["host_name"] = host_name or None
    save_settings(settings["binary"], settings["listen_port"],
                  settings["config_path"], settings["host_name"])

    gen = launch_plan(settings["config_path"], settings["host_name"])
    host = cfg.machines.require(gen["host"])
    is_local = local_node.is_local(host)
    os_type = gen["host_os"]
    if is_local:
        # validate/start run the binary as given; a bare "llama-swap" is
        # not on PATH on Windows (the installer puts it in
        # %USERPROFILE%\llama-swap), so use the resolved path
        settings["binary"] = _resolve_binary(host, settings["binary"])
    # Busy listen port (leftover daemon, unrelated app) must not fail the
    # launch outright: roll forward to the first free port on the host.
    # DEC-14: the roll is per-launch ONLY — never saved. Persisting the
    # rolled port made the default drift permanently (8080 -> 8081 ->
    # 8082...) every time a stale daemon held 8080 during a restart, and
    # every client pointed at the default then broke. The saved setting
    # stays the user's chosen port; a launch-time collision rolls for
    # that launch alone and the next clean restart lands back on the
    # configured port.
    if not gen["models"]:
        return {
            "host": gen["host"], "port": settings["listen_port"],
            "port_rolled": False, "config_path": gen["abs_config"],
            "steps": [{"step": "generate",
                       "error": "no models generated"}],
            "models": gen["models"], "scripts": gen["scripts"],
            "warnings": gen["warnings"], "failed": True,
        }

    port = settings["listen_port"]
    port_rolled = False
    abs_config = gen["abs_config"]
    report = {"host": gen["host"], "port": port,
              "port_rolled": port_rolled,
              "config_path": abs_config, "steps": [],
              "models": gen["models"], "scripts": gen["scripts"],
              "warnings": gen["warnings"]}

    def do_generate():
        return {"models": gen["models"], "scripts": gen["scripts"],
                "skipped": gen["skipped"]}

    def do_backup():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        bak = abs_config + f".bak-{stamp}"
        if not is_local:
            try:
                res = agent_client.file_backup(host, abs_config, stamp)
                if res.get("backed_up"):
                    return {"backed_up": True, "backup": res.get("backup")}
                return {"backed_up": False, "note": "no existing config"}
            except Exception as e:
                return {"error": f"agent backup failed: {e}"}
        if not os.path.exists(abs_config):
            return {"backed_up": False, "note": "no existing config"}
        shutil.copy2(abs_config, bak)
        return {"backed_up": True, "backup": bak}

    def do_write():
        # DEC-13 (T2-G8): scripts go to the per-engine scripts_dir
        # (swap/<engine>/), created on demand.
        _ensure_host_dir(host, gen.get("scripts_dir") or gen["swap_dir"])
        _write_host(host, abs_config, gen["yaml"])
        written = [abs_config]
        for fname, content in gen["_scripts"].items():
            dest = (gen.get("scripts_dir") or gen["swap_dir"]) + "/" + fname
            _write_host(host, dest, content,
                        mode=0o600 if fname == SIDECAR_NAME else 0o755)
            written.append(dest)
        return {"written": True, "files": written}

    def do_validate():
        if not is_local:
            try:
                res = agent_client.service_validate(
                    host, _resolve_binary(host, settings["binary"]),
                    abs_config)
                code = res.get("returncode", 1)
                tail = res.get("output", "")[-800:]
            except Exception as e:
                return {"valid": False, "output": "",
                        "error": f"agent validate failed: {e}"}
        else:
            cmd = f'{settings["binary"]} --config "{abs_config}" --validate'
            code, out, err = _run(host, cmd, timeout=60)
            tail = ((out or "") + (err or ""))[-800:]
        if code == 0:
            return {"valid": True, "output": tail}
        # Older llama-swap builds have no --validate flag. That usage
        # error means "can't validate", not "config invalid" -- fall back
        # to a YAML parse check so launch isn't blocked by binary version.
        if "flag provided but not defined: -validate" in tail:
            try:
                import yaml as _yaml
                _yaml.safe_load(gen["yaml"])
                return {"valid": True, "output": tail,
                        "note": "binary has no --validate; YAML parses OK"}
            except Exception as ye:
                return {"valid": False, "output": tail,
                        "error": f"YAML parse failed: {ye}"}
        return {"valid": False, "output": tail, "error": "config invalid"}

    def do_stop_swap():
        nonlocal port, port_rolled
        # Stop any existing daemon BEFORE choosing the listen port. Otherwise
        # a still-running llama-swap on the configured port forces a
        # launch-only roll (8080 -> 8081), while status/gateway clients stay
        # on 8080. This runs AFTER backup/write/validate so a failed plan
        # never tears down a healthy daemon.
        try:
            res = stop()
        except Exception as e:
            res = {"stopped": False, "note": f"stop failed: {e}"}
        port, port_rolled = rpc_manager._roll_port_if_busy(
            host, settings["listen_port"], is_local)
        report["port"] = port
        report["port_rolled"] = port_rolled
        return {"stopped": res.get("stopped", False),
                **({"note": res["note"]} if res.get("note") else {})}

    # RPC peers up -- but only for direct-cmd models. Script-mode models
    # own their peers inside the .sh (spin up on load, down on exit),
    # so pre-starting them would just be torn down and redone.
    peer_names = []
    # Direct-cmd models point --rpc at their own per-(model, peer, group)
    # port (rpc_manager._model_rpc_ports), not the peer's base port, and
    # nothing else starts those servers. Walk the generated ENTRIES, not
    # base model configs: variants are entries with their own device order
    # and therefore their own RPC ports.
    model_rpc = {}   # (peer_name, port) -> device list
    for entry in gen.get("entries") or []:
        if entry.get("mode") != "direct":
            continue
        base_id = entry.get("base_model") or entry.get("model_id")
        model = cfg.get_model(base_id)
        if model is None:
            continue
        var = (entry.get("variant") or "").strip()
        if var:
            try:
                model = rpc_manager._resolve_variant(model, var)
            except Exception:
                continue
        peers_of = []
        for s in model.get("servers") or []:
            if s == host["name"]:
                continue
            if s not in peer_names:
                peer_names.append(s)
            try:
                peers_of.append(cfg.machines.require(s))
            except Exception:
                pass
        try:
            ports = rpc_manager._model_rpc_ports(model, peers_of)
        except Exception:
            ports = {}
        order = model.get("device_order") or ""
        for peer in peers_of:
            for gname, devs in rpc_manager._peer_server_groups(order, peer):
                port_ = ports.get((peer["name"], gname))
                if port_:
                    model_rpc[(peer["name"], port_)] = list(devs) or None

    def do_start():
        if os_type == "windows":
            if not is_local:
                res = _start_windows_remote(host, settings["binary"], abs_config, port)
                if "error" in res:
                    return {"error": res["error"]}
                return res
            pid = _start_windows_local(
                settings["binary"], abs_config, port)
            return {"method": "detached-process", "pid": pid}
        return _start_linux_service(host, settings["binary"], abs_config,
                                    port)

    steps = [("generate", do_generate)]
    steps.append(("backup", do_backup))
    steps.append(("write", do_write))
    steps.append(("validate", do_validate))
    steps.append(("swap:stop", do_stop_swap))
    steps.append((f"stop:{host['name']}", rpc_manager.stop_rpc,
                   host["name"]))
    # Pre-start a base-port rpc-server on each peer for any DIRECT-cmd
    # model (non-script) that doesn't run ensure_rpc. ensure=True so a
    # running base-port server is reused and we never blanket-kill —
    # per-model rpc-servers (other ports) from co-served scripts survive.
    steps.extend((f"rpc:{p}", rpc_manager.start_rpc, p, None, None, None, True)
                 for p in peer_names)
    steps.extend((f"rpc:{peer}:{port_}", rpc_manager.start_rpc, peer, port_,
                  None, devs, True)
                 for (peer, port_), devs in model_rpc.items())
    steps.append(("swap:start", do_start))
    run_steps(report, steps)
    if report["failed"]:
        return report

    waited, up = 0, False
    while waited < 60:
        if _port_open(host, port):
            up = True
            break
        time.sleep(2)
        waited += 2
    report["steps"].append(
        {"step": "swap:health", "running": up, "port": port,
         **({} if up else {"error": "port never opened"})})
    report["failed"] = not up
    return report


def _swap_descendants():
    """pids of every process under the local llama-swap daemon(s): the servers it started, whatever their binary is
    called. Linux and macOS (ps); [] elsewhere or on error."""
    import subprocess
    try:
        out = subprocess.run(["ps", "-A", "-o", "pid=", "-o", "ppid=", "-o", "comm="],
                             capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    parent, roots = {}, []
    for line in out.splitlines():
        parts = line.split(None, 2)
        if len(parts) < 3 or not parts[0].isdigit() or not parts[1].isdigit():
            continue
        pid, ppid = int(parts[0]), int(parts[1])
        parent[pid] = ppid
        if os.path.basename(parts[2].strip()) == "llama-swap":
            roots.append(pid)
    tree = set(roots)
    grew = True
    while grew:
        grew = False
        for pid, ppid in parent.items():
            if ppid in tree and pid not in tree:
                tree.add(pid)
                grew = True
    return sorted(tree - set(roots))


def _stop_pids(pids, grace_s=5.0):
    """SIGTERM the pids still alive, then SIGKILL what is left after grace_s"""
    import signal
    import time as _t
    alive = []
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
            alive.append(pid)
        except OSError:
            pass
    deadline = _t.time() + grace_s
    while alive and _t.time() < deadline:
        _t.sleep(0.2)
        alive = [p for p in alive if _pid_alive(p)]
    for pid in alive:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def _pid_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def stop():
    """Stop the llama-swap daemon on the host (peers stay up), and every server it started, whatever its binary is
    called: they would otherwise be orphaned with their memory."""
    host = get_host(load_settings()["host_name"])
    os_type = host.get("os", "linux")
    if not local_node.is_local(host):
        try:
            res = agent_client.service_stop(host)
            return {"host": host["name"],
                    "stopped": bool(res.get("killed")),
                    "detail": (res.get("remaining") or "")}
        except Exception as e:
            return {"host": host["name"], "stopped": False,
                    "detail": f"agent error: {e}"}
    if os_type == "windows":
        code, out, err = _run(host, "taskkill /F /T /IM llama-swap.exe",
                              timeout=20)
        killed = _wait_gone(host)
        return {"host": host["name"], "stopped": killed,
                "detail": (out or err or "")[-300:]}
    tree = _swap_descendants()
    if os_type == "macos":
        # no systemctl / pkill on macOS: kill by exact binary name (BSD ps
        # shows the command basename with `ps -axc -o pid,comm`)
        _run(host, 'killall llama-swap 2>/dev/null; '
                   'for p in $(ps -axc -o pid,comm | awk \'$2=="llama-swap"'
                   '{print $1}\'); do kill -9 "$p" 2>/dev/null; done; true',
             timeout=15)
        gone = _wait_gone(host)
        _stop_pids(tree)
        return {"host": host["name"], "stopped": gone}
    _run(host, "systemctl --user stop llama-swap 2>/dev/null; "
               "systemctl --user disable llama-swap 2>/dev/null; true",
         timeout=20)
    _run(host, 'pkill -f "llama-[s]wap"; true', timeout=15)
    gone = _wait_gone(host)
    _stop_pids(tree)
    return {"host": host["name"], "stopped": gone}


# Reload tracking for the save hook (polled by the UI).
reload_state = {"active": False, "started": None, "done": None, "error": None}


def reload_daemon():
    """Stop + start the swap daemon only (peers untouched) so a freshly
    pushed config takes effect immediately. Blocking; ~10-30s."""
    import time as _time
    settings = load_settings()
    host = get_host(settings["host_name"])
    os_type = host.get("os", "linux")
    is_local = local_node.is_local(host)
    stop()
    # roll past a busy port: stop() just freed ours, but something else
    # may still hold it (another daemon, an unrelated app). DEC-14: the
    # roll is per-launch only — never saved (see launch()'s note; the
    # saved port must stay the user's configured one or the default
    # walks 8080->8081->8082 across restarts and every client breaks).
    port, port_rolled = rpc_manager._roll_port_if_busy(
        host, settings["listen_port"], is_local)
    binary = settings["binary"]
    eff_path, _ = _effective_config_path(host, settings["config_path"])
    abs_config = _host_config_path(host, eff_path)
    if os_type == "windows":
        if not is_local:
            res = _start_windows_remote(host, binary, abs_config, port)
        else:
            res = {"pid": _start_windows_local(binary, abs_config, port)}
    else:
        res = _start_linux_service(host, binary, abs_config, port)
    waited, up = 0, False
    while waited < 60:
        if _port_open(host, port):
            up = True
            break
        _time.sleep(2)
        waited += 2
    return {"running": up, "port": port, "port_rolled": port_rolled,
            "start": res,
            **({} if up else {"error": "port never opened"})}


def reload_daemon_async():
    """Background entry for the save hook; skips if one is already running."""
    import time as _time
    if reload_state.get("active"):
        return {"skipped": True, "reason": "reload already in progress"}
    reload_state.update(active=True, started=_time.time(), done=None,
                        error=None)
    try:
        res = reload_daemon()
        reload_state.update(active=False, done=res)
        return res
    except Exception as e:
        reload_state.update(active=False, error=str(e))
        return {"error": str(e)}


def _wait_gone(host, tries=6):
    for _ in range(tries):
        if not _process_running(host):
            return True
        time.sleep(1)
    return not _process_running(host)


def sync_service_unit():
    """Keep the systemd user unit's --listen port in sync with swap.yaml.

    A launch-time port roll can write :8081 into the unit while clients
    still expect the configured :8080; after a reboot that reads as
    "swap FAILED". Rewrite + restart when they disagree.
    """
    import re
    import sys as _sys
    if os.name == "nt" or _sys.platform == "darwin":
        return {"skipped": True}
    s = load_settings()
    host = get_host(s.get("host_name"))
    try:
        import local_node
        if not local_node.is_local(host):
            return {"skipped": True}
    except Exception:
        pass
    unit = os.path.expanduser("~/.config/systemd/user/llama-swap.service")
    if not os.path.exists(unit):
        return {"skipped": True}
    try:
        text = open(unit, encoding="utf-8").read()
    except OSError:
        return {"skipped": True}
    want = int(s.get("listen_port") or 8080)
    m = re.search(r"--listen\s+:(\d+)", text)
    if not m or int(m.group(1)) == want:
        return {"updated": False, "port": want}
    new = re.sub(r"--listen\s+:\d+", f"--listen :{want}", text)
    try:
        with open(unit, "w", encoding="utf-8") as f:
            f.write(new)
        import subprocess
        subprocess.run(["systemctl", "--user", "daemon-reload"],
                       capture_output=True, timeout=20)
        subprocess.run(["systemctl", "--user", "restart", "llama-swap"],
                       capture_output=True, timeout=30)
        print(f"[swap] unit port corrected to :{want}")
        return {"updated": True, "port": want}
    except Exception as e:
        return {"updated": False, "error": str(e)}


def status():
    """Is the swap daemon serving on the host?"""
    try:
        settings = load_settings()
    except ValueError as e:
        return {"running": False, "error": str(e)}
    host = get_host(settings["host_name"])
    port = settings["listen_port"]
    up = _port_open(host, port)
    return {"running": up, "host": host["name"], "port": port,
            # loopback for the local host (see load_settings note) so
            # the visualizer/log-tails reach a 127.0.0.1-bound swap
            "host_ip": "127.0.0.1" if local_node.is_local(host)
                       else host["ip"],
            "config_path": _host_config_path(host, settings["config_path"]),
            "process": _process_running(host) if up else False,
            "binary": settings["binary"]}
