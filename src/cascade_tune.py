"""Tune for models that run the Cascade engine (llama-cascade-server).

Cascade ships its own probe (`--cascade-probe`) and planner (`cascade-plan.py`, next to the binary). When a model's
`llama_bin` is that binary, the Tune button runs them instead of the staged llama-server search:

1. probe every selected machine at once, each with only the cards ticked for it: the swap host locally with the
   command it serves the model with, every peer through its agent (a probe script on the stage port, report read
   back with /files/read);
2. plan one layout over all the reports (`cascade-plan.py --json --scripts`): which machine runs which layers on
   which card, which experts stay in RAM, the draft settings. The swap host is the main machine;
3. save the plan into the model: the main machine's flags, the chips in plan order with their layer counts
   (device_order / tensor_split, shown in the form) and `cascade_plan` with each peer's stage script;
4. push the swap scripts: a Cascade model's start script launches the peers' stage scripts through their agents,
   then the main server (cascade_launch.py).

Each machine's probe report is cached under a key made of its command, model file, binary and cards, so a re-tune
re-probes only what changed (`force_probe` re-probes anyway). Cascade works without the farm: this module only calls
its documented interfaces (the probe report and `cascade-plan.py --json`).
"""

import hashlib
import json
import ntpath
import os
import posixpath
import shlex
import signal
import subprocess
import sys
import threading
import time

import config_loader as cfg

CASCADE_BINS = ("llama-cascade-server", "llama-cascade-server.exe")
PLANNER = "cascade-plan.py"
# flags a plan writes: dropped before probing (an old layout must not shape the probe) and before merging a new plan
PLAN_FLAGS = ("cascade-gpu-layers", "cascade-split", "cascade-remote", "cascade-skip-tensors", "cascade-draft-vocab",
              "cascade-mtp", "cascade-mtp-cache")
PROBE_TIMEOUT_S = 3 * 3600
STAGE_GROUP = "cascade"
PEER_DIR = ".cache/llama-farm-cascade"


class CascadeTuneError(RuntimeError):
    pass


def cache_dir():
    """probe reports and probe logs, in the farm's per-user data dir (LLAMA_CASCADE_CACHE overrides)"""
    from runtime_paths import data_dir
    return os.environ.get("LLAMA_CASCADE_CACHE") or os.path.join(data_dir(), "cascade-probe")


def is_cascade_bin(path):
    """True when a model's llama_bin names the Cascade server (the file name decides, any folder, any OS)."""
    if not path:
        return False
    name = str(path).strip().replace("\\", "/").rsplit("/", 1)[-1].lower()
    return name in CASCADE_BINS


def is_cascade_model(model):
    return bool(model) and is_cascade_bin(model.get("llama_bin"))


def planner_for(bin_path):
    """cascade-plan.py shipped next to the binary (release archives carry it); CASCADE_PLAN overrides."""
    env = os.environ.get("CASCADE_PLAN")
    if env:
        return os.path.expanduser(env)
    here = os.path.dirname(os.path.expanduser(str(bin_path).strip()))
    beside = os.path.join(here, PLANNER)
    # a source build (build/bin/llama-cascade-server) keeps it in the tree: cascade/tools/cascade-plan.py
    tree = os.path.join(here, os.pardir, os.pardir, "cascade", "tools", PLANNER)
    return beside if os.path.isfile(beside) or not os.path.isfile(tree) else os.path.normpath(tree)


def stage_port(model_id, machine_name):
    """the port a machine's Cascade stage listens on: the farm's deterministic per-model RPC range (51000-51499), so
    the same model always uses the same port and mTLS tunnels can route it"""
    import rpc_manager
    return rpc_manager._model_rpc_port(model_id, machine_name, STAGE_GROUP)


def _norm(k):
    return str(k).lstrip("-").replace("_", "-")


def strip_plan_flags(flags, plan_rules=()):
    """flags without the ones a previous plan wrote (stored keys may carry dashes or underscores); override-tensor
    rules that plan added (plan_rules) are dropped too, the user's own stay"""
    out = {}
    drop = set(plan_rules or ())
    for k, v in (flags or {}).items():
        n = _norm(k)
        if n in PLAN_FLAGS:
            continue
        if n == "override-tensor" and drop and isinstance(v, str):
            v = ",".join(r for r in v.split(",") if r and r not in drop)
            if not v:
                continue
        out[k] = v
    return out


def plan_args_to_flags(args):
    """['--cascade-gpu-layers', 'CUDA0=0-23', '-ot', 'x=CPU', ...] -> ordered (key, value) pairs, -ot as override-tensor"""
    out, i = [], 0
    while i < len(args):
        a = args[i]
        if not a.startswith("-"):
            raise ValueError(f"unexpected plan argument {a!r}")
        key = "override-tensor" if a in ("-ot", "--override-tensor") else _norm(a)
        if i + 1 < len(args) and not args[i + 1].startswith("--"):
            out.append((key, args[i + 1]))
            i += 2
        else:
            out.append((key, True))
            i += 1
    return out


def merge_plan(flags, plan_args, plan_rules=()):
    """the model's flags with the plan applied: old plan flags dropped, new ones set, override-tensor rules appended to
    the model's own"""
    merged = strip_plan_flags(flags, plan_rules)
    for key, val in plan_args_to_flags(plan_args):
        if key == "override-tensor":
            have = next((k for k in merged if _norm(k) == "override-tensor"), None)
            if have and merged[have]:
                rules = [r for r in str(merged[have]).split(",") if r]
                if val not in rules:
                    merged[have] = ",".join(rules + [val])
                continue
            merged["override-tensor"] = val
        else:
            merged[key] = val
    return merged


def plan_ot_rules(plan_args):
    return [v for k, v in plan_args_to_flags(plan_args) if k == "override-tensor"]


def probe_script(start_script, report_path):
    """the swap start script turned into a probe run: --cascade-probe right after the binary (Cascade reads the mode
    from the first argument) and the report path at the end"""
    lines = start_script.rstrip("\n").split("\n")
    at = next((i for i, l in enumerate(lines) if l.startswith("exec ")), None)
    if at is None:
        raise ValueError("start script has no exec line")
    head, sep, rest = lines[at][len("exec "):].partition(" ")
    lines[at] = f"exec {head} --cascade-probe{sep}{rest}"
    lines[-1] = f"{lines[-1]} \\\n  --cascade-probe-out {shlex.quote(report_path)}"
    return "\n".join(lines) + "\n"


def gpu_inventory():
    """card names, memory, UUIDs and driver: a probe report holds only for the cards it measured"""
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=uuid,name,memory.total,driver_version",
                            "--format=csv,noheader"], capture_output=True, text=True, timeout=30)
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _file_id(path):
    try:
        st = os.stat(os.path.expanduser(path))
        return f"{os.path.abspath(os.path.expanduser(path))}:{st.st_size}:{int(st.st_mtime)}"
    except OSError:
        return str(path)


def cache_key(script, model_file, bin_path, gpus):
    """same command, model file, binary and cards -> same report; the port line is left out (each tune picks one)"""
    lines = [l for l in script.split("\n") if not l.startswith("PORT=")]
    h = hashlib.sha256()
    for part in ("\n".join(lines), _file_id(model_file), _file_id(bin_path), gpus):
        h.update(part.encode("utf-8", "replace"))
        h.update(b"\0")
    return h.hexdigest()[:24]


def _model_file(model, master):
    import path_resolver
    return path_resolver.resolve_local(model.get("base_path") or model.get("path", ""), master.get("os", "linux"))


def _bin_of(script):
    line = next(l for l in script.split("\n") if l.startswith("exec "))
    return os.path.expandvars(shlex.split(line[len("exec "):].split(" \\", 1)[0])[0])


# ---------------- hardware selection ----------------

def selection(model, machine):
    """(cards, ram) the user ticked for one machine: the model's expose entry, else its device_order chips, else every
    card the machine has. ram: the machine's RAM chip is ticked (layer weights may live in its RAM)."""
    name = machine.get("name")
    order = [t.strip() for t in str(model.get("device_order") or "").split(",") if t.strip()]
    mine = [t[len(name) + 1:] for t in order if t.startswith(f"{name}-")]
    exp = (model.get("expose") or {}).get(name) or {}
    gpus = exp.get("gpus")
    if gpus is None:
        gpus = [t for t in mine if t != "RAM"]
        if not gpus and exp.get("mode") != "ram":
            gpus = [g.strip() for g in str(machine.get("gpu") or "").split(",") if g.strip()]
    if isinstance(gpus, str):
        gpus = [g.strip() for g in gpus.split(",") if g.strip()]
    ram = "RAM" in mine or exp.get("mode") == "ram" or bool(exp.get("ram"))
    return list(gpus), ram


def missing_model_files(model, machines):
    """one line per machine that definitely has no model file at the path it would read (checked before anything is
    unloaded or probed). Only a clear "not there" counts: an agent that will not stat the path (a NAS mount outside
    its allowed roots) or cannot be reached is left to the probe, which reads the file itself and reports it"""
    import agent_client
    import local_node
    import model_sync
    base = str(model.get("base_path") or model.get("path") or "")
    if not base:
        return []
    out = []
    for m in machines:
        path = model_sync.resolve_model_path(m, base)
        try:
            st = model_sync._local_stat(path) if local_node.is_local(m) else agent_client.file_stat(m, path)
        except Exception:
            continue
        if not st.get("is_file"):
            out.append(f"{m['name']} has no model file at {path}: copy the model there, or set this config's "
                       f"model file to a copy {m['name']} can read (e.g. store://llm-models/...)")
    return out


def _probe_model(model, plan_rules):
    """the model as the probe sees it: no old plan flags, placement left to the probe"""
    m = dict(model, flags=strip_plan_flags(model.get("flags"), plan_rules))
    m.pop("cascade_plan", None)  # the probe runs every ticked card, not the old plan's layout
    m["tensor_split_mode"] = "auto"
    m["tensor_split"] = ""
    return m


# ---------------- peer side (agent only) ----------------

def _peer_os(peer):
    return "windows" if peer.get("os", "linux") == "windows" else "posix"


def _peer_path(peer, *parts):
    mod = ntpath if _peer_os(peer) == "windows" else posixpath
    return mod.join(*parts)


def _cmd_quote(a):
    """one argument for a .cmd file: double quotes around anything cmd or the C runtime would split or read"""
    a = str(a).replace("%", "%%")
    if a and not any(ch in a for ch in ' \t"&|<>^(),;=!'):
        return a
    return '"' + a.replace('"', '\\"') + '"'


PROBE_OUT = "probe.out"
PROBE_CONSOLE_OUT = "probe.console.out"


def peer_probe_script(peer, bin_path, args, env, report_name="report.json.tmp", exit_name="probe.exit"):
    """a probe run for a peer, as the agent starts it (/custom/start): exits with the probe, leaving its exit code in
    exit_name and its output in PROBE_OUT next to the script, whatever the agent does with its own log, so the farm
    can tell success from failure and show why"""
    if _peer_os(peer) == "windows":
        # the probe writes its own log: started by an agent it may have no console, and a console Windows opens for
        # it does not take cmd's redirect (the redirect file gets what cmd itself prints)
        lines = ["@echo off", "setlocal", 'cd /d "%~dp0"',
                 f"del /q {exit_name} {report_name} {PROBE_OUT} {PROBE_CONSOLE_OUT} 2>nul"]
        lines += [f'set "{k}={str(v).replace("%", "%%")}"' for k, v in sorted(env.items())]
        lines.append(" ".join(_cmd_quote(x) for x in [bin_path, "--cascade-probe"] + list(args)
                              + ["--cascade-probe-out", report_name, "--log-file", PROBE_OUT])
                     + f" >{PROBE_CONSOLE_OUT} 2>&1")
        lines.append(f">{exit_name} echo %ERRORLEVEL%")
        return "\r\n".join(lines) + "\r\n"
    lines = ["#!/bin/bash", 'cd "$(dirname "$0")" || exit 1', f"rm -f {exit_name} {report_name} {PROBE_OUT}"]
    lines += [f"export {k}={shlex.quote(str(v))}" for k, v in sorted(env.items())]
    lines.append(shlex.join([bin_path, "--cascade-probe"] + list(args) + ["--cascade-probe-out", report_name])
                 + f" >{PROBE_OUT} 2>&1")
    lines.append(f"echo $? > {exit_name}")
    return "\n".join(lines) + "\n"


FAIL_TAIL_LINES = 25


def log_tail(text, lines=FAIL_TAIL_LINES):
    """the last lines of a run's output, for a failure report"""
    out = [x.rstrip() for x in text.replace("\r\n", "\n").split("\n") if x.strip()]
    return out[-lines:]


def _peer_tail(peer, path, keep=65536):
    """the end of a file on a peer, streamed (agents read whole files only); '' if it cannot be read"""
    import agent_client
    try:
        buf = b""
        with agent_client.file_read_stream(peer, path, timeout=120) as r:
            while True:
                chunk = r.read(1 << 20)
                if not chunk:
                    break
                buf = (buf + chunk)[-keep:]
        return buf.decode("utf-8", "replace")
    except Exception:
        return ""


def _local_tail(path, keep=65536):
    try:
        with open(path, "rb") as f:
            f.seek(max(0, os.path.getsize(path) - keep))
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


def _fail(name, what, where, tail_text, log):
    """report a failed run: its last output lines in the tune log, the last one in the error"""
    tail = log_tail(tail_text)
    if tail:
        log(f"{name}: last {len(tail)} lines of {where}:")
        for line in tail:
            log(f"  {name} | {line}")
    last = next((x for x in reversed(tail) if any(w in x.lower() for w in ("error", "fail", "abort", "out of memory",
                                                                          "exception", "cannot", "unable"))),
                tail[-1] if tail else "no output (the run never started or wrote nothing)")
    return CascadeTuneError(f"{name}: {what}: {last.strip()[:300]} (full output: {where})")


def find_peer_bin(model, peer):
    """the Cascade server on a peer: the model's per-box override (llama_bins), the machine's (cascade_bin), the
    model's own llama_bin path (same layout on every Linux box), then the usual build folders and the machine's llama
    bin folder. Returns the absolute path the agent reports."""
    import agent_client
    import rpc_manager
    win = _peer_os(peer) == "windows"
    name = CASCADE_BINS[1] if win else CASCADE_BINS[0]
    sep = "\\" if win else "/"
    home = "%USERPROFILE%" if win else "~"
    cands = [(model.get("llama_bins") or {}).get(peer.get("name")), peer.get("cascade_bin")]
    if not win:
        cands.append(model.get("llama_bin"))
    for d in ("cascade-engine/build/bin", "cascade-engine/bin", "cascade/bin"):
        cands.append(home + sep + d.replace("/", sep) + sep + name)
    try:
        cands.append(rpc_manager._effective_bin_dir(peer).rstrip("/\\") + sep + name)
    except Exception:
        pass
    seen = []
    for c in cands:
        if not c or c in seen:
            continue
        seen.append(c)
        try:
            st = agent_client.file_stat(peer, c)
        except Exception:
            continue
        if st.get("is_file"):
            return st.get("path") or c
    raise CascadeTuneError(f"no {name} on {peer.get('name')} (looked in: {', '.join(seen)}); set its path in "
                           f"the model's binary override for {peer.get('name')}")


def _peer_probe_cmd(model, peer, port):
    """(args, env) of the model served natively on the peer with the ticked cards, host/port left out"""
    import rpc_manager
    gpus, _ = selection(model, peer)
    m = dict(model)
    exp = dict(m.get("expose") or {})
    exp[peer["name"]] = dict(exp.get(peer["name"]) or {}, gpus=gpus)
    m["expose"] = exp
    payload = rpc_manager.remote_local_agent_payload(m, peer, port)
    args = [a for a in payload["args"]]
    # the probe places the layers itself
    out, i = [], 0
    while i < len(args):
        if args[i] in ("--fit", "--fit-target", "--tensor-split", "-ts"):
            i += 2
            continue
        out.append(args[i])
        i += 1
    return out, dict(payload.get("env") or {})


def _peer_key(peer, bin_stat, args, env, gpus):
    h = hashlib.sha256()
    for part in (json.dumps(args), json.dumps(env, sort_keys=True), json.dumps(bin_stat, sort_keys=True),
                 ",".join(gpus), str(peer.get("gpu") or "")):
        h.update(part.encode("utf-8", "replace"))
        h.update(b"\0")
    return h.hexdigest()[:24]


def probe_peer(model_id, model, peer, cdir, force, log, cancelled):
    """probe one peer through its agent; returns (local report path, cached)"""
    import agent_client
    port = stage_port(model_id, peer["name"])
    bin_path = find_peer_bin(model, peer)
    args, env = _peer_probe_cmd(model, peer, port)
    gpus, _ = selection(model, peer)
    try:
        st = agent_client.file_stat(peer, bin_path)
        bin_stat = {"size": st.get("size"), "mtime": st.get("mtime")}
    except Exception:
        bin_stat = {}
    key = _peer_key(peer, bin_stat, args, env, gpus)
    local = os.path.join(cdir, f"{model_id}-{peer['name']}-{key}.json")
    if os.path.isfile(local) and not force and _cached_ok(local, peer["name"], log):
        log(f"{peer['name']}: probe report cached ({os.path.basename(local)})")
        return local, True
    try:
        if agent_client.port_open(peer, port).get("open"):
            raise CascadeTuneError(f"{peer['name']}: port {port} is in use (is this model loaded? unload it first)")
    except agent_client.AgentError:
        pass
    win = _peer_os(peer) == "windows"
    home = "%USERPROFILE%" if win else "~"
    rel = _peer_path(peer, home, *PEER_DIR.split("/"), model_id, "probe.cmd" if win else "probe.sh")
    wr = agent_client.file_write(peer, rel, peer_probe_script(peer, bin_path, args, env), mode=None if win else 0o755,
                                 create_parents=True)
    script = wr.get("path") or rel
    d = (ntpath if win else posixpath).dirname(script)
    exit_path, report_path = _peer_path(peer, d, "probe.exit"), _peer_path(peer, d, "report.json.tmp")
    log_path, out_path = _peer_path(peer, d, "probe.log"), _peer_path(peer, d, PROBE_OUT)
    log(f"{peer['name']}: probing with {bin_path} on {', '.join(gpus) or 'CPU'} (output on the peer: {out_path})")
    import cascade_launch
    import tune_procs
    tune_procs.track_peer(model_id, peer["name"], port, cascade_launch.PROBE_MATCH)
    agent_client.custom_start(peer, script=script, port=port, log=log_path, as_user=True,
                              stop_script=cascade_launch.noop_stop_script(peer, model_id),
                              stop_match=[cascade_launch.PROBE_MATCH])
    t0 = time.time()
    try:
        while True:
            if cancelled():
                raise CascadeTuneError("probe cancelled")
            if time.time() - t0 > PROBE_TIMEOUT_S:
                raise CascadeTuneError(f"{peer['name']}: probe timed out")
            time.sleep(5)
            try:
                if agent_client.file_stat(peer, exit_path).get("is_file"):
                    break
            except agent_client.AgentError:
                continue  # a busy agent answers late; keep waiting
        with agent_client.file_read_stream(peer, exit_path, timeout=60) as r:
            code = r.read().decode("utf-8", "replace").strip()
        if code != "0":
            raise _fail(peer["name"], f"probe failed (exit {code})", f"{out_path} on the peer",
                        "\n".join(t for t in (_peer_tail(peer, out_path),
                                              _peer_tail(peer, _peer_path(peer, d, PROBE_CONSOLE_OUT)) if win else "")
                                   if t) or _peer_tail(peer, log_path), log)
        try:
            with agent_client.file_read_stream(peer, report_path, timeout=300) as r:
                data = r.read()
            json.loads(data)
        except Exception as e:
            raise _fail(peer["name"], f"probe exited 0 but its report is unusable ({e})", f"{out_path} on the peer",
                        _peer_tail(peer, out_path), log) from e
        why = report_problem(json.loads(data))
        if why:
            raise CascadeTuneError(f"{peer['name']}: {why}")
    finally:
        cascade_launch.stop_on_peer(peer, port, model_id, cascade_launch.PROBE_MATCH)
        tune_procs.untrack_peer(peer["name"], port)
    with open(local + ".tmp", "wb") as f:
        f.write(data)
    os.replace(local + ".tmp", local)
    log(f"{peer['name']}: probe done in {time.time() - t0:.0f} s")
    return local, False


# ---------------- swap host (local) ----------------

def report_problem(data):
    """why a probe report is no good to plan from, or None. A report with no layer timings ("costs") comes from a
    probe that could not run any layer, mostly because the cards were already full (a loaded model): never cache it."""
    if data.get("costs"):
        return None
    busy = [f"{d.get('name')} {d.get('idle_used', 0) / 2**30:.1f} of {d.get('total', 0) / 2**30:.1f} GiB"
            for d in data.get("devices") or [] if d.get("total") and d.get("idle_used", 0) > d["total"] / 2]
    if busy:
        return ("the probe could not time any layer: the cards were already in use when it started ("
                + ", ".join(busy) + "): unload what holds them and tune again")
    return "the probe could not time any layer (its report has no layer timings): see the probe log"


def _cached_ok(path, name, log):
    """a cached report that is fine to reuse; a bad one (from before this check) is deleted so the tune probes again"""
    try:
        with open(path) as f:
            why = report_problem(json.load(f))
    except Exception as e:
        why = f"unreadable ({e})"
    if why is None:
        return True
    log(f"{name}: cached probe report is no good ({why}): probing again")
    os.remove(path)
    return False


def probe_master(model_id, model, master, port, cdir, force, log, cancelled_check):
    import rpc_manager
    gpus, _ = selection(model, master)
    m = dict(model, servers=[master["name"]])
    m["device_order"] = ",".join(f"{master['name']}-{g}" for g in gpus)
    start_script = rpc_manager._render_single_node(m, master)
    bin_path = _bin_of(start_script)
    key = cache_key(start_script, _model_file(model, master), bin_path, gpu_inventory())
    report = os.path.join(cdir, f"{model_id}-{master['name']}-{key}.json")
    if os.path.isfile(report) and not force and _cached_ok(report, master["name"], log):
        log(f"{master['name']}: probe report cached ({os.path.basename(report)})")
        return report, True, bin_path
    script_path = os.path.join(cdir, f"{model_id}-probe.sh")
    fd = os.open(script_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o700)
    with os.fdopen(fd, "w") as f:
        f.write(probe_script(start_script, report + ".tmp"))
    os.chmod(script_path, 0o700)
    log(f"{master['name']}: probing with {bin_path} on {', '.join(gpus) or 'CPU'} (log "
        f"{os.path.basename(script_path)[:-3]}.log)")
    t0 = time.time()
    code = _run_logged(["bash", script_path, str(port)], model_id, PROBE_TIMEOUT_S, script_path[:-3] + ".log",
                       cancelled_check)
    if code is None:
        raise CascadeTuneError("probe cancelled" if cancelled_check() else f"{master['name']}: probe timed out")
    if code != 0 or not os.path.isfile(report + ".tmp"):
        what = f"probe failed (exit {code})" if code != 0 else "probe exited 0 without a report"
        raise _fail(master["name"], what, script_path[:-3] + ".log", _local_tail(script_path[:-3] + ".log"), log)
    with open(report + ".tmp") as f:
        why = report_problem(json.load(f))
    if why:
        os.remove(report + ".tmp")
        raise CascadeTuneError(f"{master['name']}: {why}")
    os.replace(report + ".tmp", report)
    log(f"{master['name']}: probe done in {time.time() - t0:.0f} s")
    return report, False, bin_path


def _run_logged(cmd, model_id, timeout_s, log_path, cancelled):
    """run a command in its own process group with its output in log_path; stopped on cancel or timeout.
    Returns the exit code, or None when stopped."""
    with open(log_path, "w") as out:
        p = subprocess.Popen(cmd, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
        import tune_procs
        tune_procs.track_local(model_id, p.pid)
        try:
            return _wait_logged(p, timeout_s, cancelled)
        finally:
            tune_procs.untrack_local(p.pid)


def _wait_logged(p, timeout_s, cancelled):
    t0 = time.time()
    while p.poll() is None:
        if cancelled() or time.time() - t0 > timeout_s:
            os.killpg(p.pid, signal.SIGTERM)
            try:
                p.wait(timeout=20)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)
                p.wait()
            return None
        time.sleep(2)
    return p.returncode


# ---------------- plan ----------------

def side_files(model):
    """the draft model (-md) and mmproj a model loads besides itself, as paths this machine can read: the planner
    budgets them on the main machine's last card. Missing files are left out."""
    flags = (model or {}).get("flags") or {}
    out = {}
    for key, names in (("draft_model", ("model-draft", "spec-draft-model", "md")), ("mmproj", ("mmproj",))):
        raw = next((flags.get(n) or flags.get("--" + n) for n in names if flags.get(n) or flags.get("--" + n)), "")
        path = _local_path(raw)
        if path and os.path.isfile(path):
            out[key] = path
    return out


def _local_path(raw):
    """a flag's file as this machine reads it: store:// paths resolve to the model store"""
    if not raw or raw is True:
        return ""
    raw = str(raw)
    try:
        import path_resolver
        if raw.startswith(path_resolver.PREFIX):
            raw = path_resolver.resolve_local(raw)
    except Exception:
        pass
    return os.path.expanduser(raw)


def side_names(model):
    """the side files a model's flags name (draft model, mmproj), as written: what a plan records and compares"""
    flags = (model or {}).get("flags") or {}
    out = {}
    for key, names in (("draft_model", ("model-draft", "spec-draft-model", "md")), ("mmproj", ("mmproj",))):
        raw = next((flags.get(n) or flags.get("--" + n) for n in names if flags.get(n) or flags.get("--" + n)), "")
        if raw and raw is not True and not (key == "mmproj" and flags.get("no-mmproj")):
            out[key] = str(raw)
    return out


def plan_stale(model, plan=None):
    """why a Cascade plan no longer budgets what the model loads: a draft model or mmproj added, removed or
    changed after the tune. [] when the plan still fits. Plans from before side files were recorded count as
    planned without any."""
    plan = plan if plan is not None else (model or {}).get("cascade_plan")
    if not plan:
        return []
    want = ((plan.get("placement") or {}).get("side")) or {}
    have = side_names(model)
    out = []
    for key, label in (("mmproj", "vision file (mmproj)"), ("draft_model", "draft model")):
        a, b = want.get(key, ""), have.get(key, "")
        if a == b:
            continue
        if b and not a:
            out.append(f"the {label} was added after the tune: re-tune so the plan makes room for it")
        elif a and not b:
            out.append(f"the {label} was removed after the tune: re-tune to use the room it had")
        else:
            out.append(f"the {label} changed after the tune: re-tune")
    return out


def planner_args(model_id, reports, ctx=None, ram=None, use_all=False, side=None):
    """reports: [(machine, report path)] with the main machine first. Every report is labelled with the address its
    stage would listen on; machines whose RAM chip is not ticked keep layer weights out of RAM. side: side_files()."""
    args = []
    labels = {}
    for m, rep in reports:
        label = f"{m.get('ip') or m['name']}:{stage_port(model_id, m['name'])}"
        labels[m["name"]] = label
        args.append(f"{rep}={label}")
    args += ["--main", "first", "--json"]
    if ctx:
        args += ["--ctx-size", str(int(ctx))]
    if use_all:
        args.append("--use-all")
    off = [f"{labels[n]}=0" for n, ok in (ram or {}).items() if not ok and n in labels]
    if off:
        args += ["--ram", ",".join(off)]
    for key, opt in (("draft_model", "--draft-model"), ("mmproj", "--mmproj")):
        if (side or {}).get(key):
            args += [opt, side[key]]
    return args, labels


def read_scripts(out_dir):
    """the planner's launch scripts by name, with their text"""
    out = {}
    for name in sorted(os.listdir(out_dir)):
        if name.endswith((".sh", ".cmd")):
            with open(os.path.join(out_dir, name), encoding="utf-8") as f:
                out[name] = f.read()
    return out


def script_env(text):
    """the environment a planner script sets (export K=V / set "K=V" lines)"""
    env = {}
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("export ") and "=" in line:
            k, _, v = line[len("export "):].partition("=")
            try:
                v = shlex.split(v)[0] if v else ""
            except ValueError:
                pass
            env[k] = v
        elif line.lower().startswith('set "') and line.endswith('"') and "=" in line:
            k, _, v = line[5:-1].partition("=")
            env[k] = v.replace("%%", "%")
    return env


# --mmproj is not listed: Cascade builds with media input serve it, older ones answer image requests with a 400
_UNSERVED = (("embeddings", "embeddings"), ("embedding", "embeddings"),
             ("reranking", "reranking"), ("rerank", "reranking"), ("pooling", "embeddings (pooling)"))


def unserved_features(model):
    """what a model asks for that the Cascade server does not serve (README: Known gaps): [] when none"""
    flags = (model or {}).get("flags") or {}
    out = []
    for key, what in _UNSERVED:
        v = flags.get(key, flags.get("--" + key))
        if v not in (None, False, "", "none") and what not in out:
            out.append(what)
    return out


def check_servable(model):
    """raise ValueError when a Cascade model asks for what Cascade does not serve"""
    if not is_cascade_bin((model or {}).get("llama_bin")):
        return
    missing = unserved_features(model)
    if missing:
        raise ValueError(f"the Cascade server does not serve {', '.join(missing)}: remove those flags, or use a stock "
                         f"llama-server binary for this model")


APPLY_FIELDS = ("servers", "device_order", "tensor_split", "tensor_split_mode", "flags", "cascade_plan")


def placement_of(model):
    """the parts of a model a Cascade plan depends on"""
    return {"llama_bin": str(model.get("llama_bin") or ""), "servers": sorted(model.get("servers") or []),
            "device_order": str(model.get("device_order") or ""), "tensor_split": str(model.get("tensor_split") or ""),
            "ctx": context_size(model), "side": side_names(model)}


def apply_plan(model, plan, machines, labels, scripts):
    """the model with the plan saved into it: flags, chips in plan order with their layer counts, cascade_plan.
    machines: the planner's machine order (main first)."""
    old_rules = ((model.get("cascade_plan") or {}).get("ot_rules")) or []
    main_args = plan["main"]["args"]
    model = dict(model)
    model["flags"] = merge_plan(model.get("flags"), main_args, old_rules)
    # threads and pinning for the main machine, not the box the config inherited them from
    import tuner
    model["flags"] = tuner.fit_cpu_flags(model["flags"], machines[0])
    order, counts, layout = [], [], []
    for mi, card, a, b in sorted(plan["layout"], key=lambda r: r[2]):
        m = machines[mi]
        chip = f"{m['name']}-{'RAM' if card == 'CPU' else card}"
        layout.append({"machine": m["name"], "card": card, "first": a, "last": b})
        if chip in order:
            counts[order.index(chip)] += b - a + 1
        else:
            order.append(chip)
            counts.append(b - a + 1)
    model["device_order"] = ",".join(order)
    model["tensor_split"] = ",".join(str(c) for c in counts)
    model["tensor_split_mode"] = "split"
    by_label = {v: k for k, v in labels.items()}
    stages = []
    for st in plan.get("stages", []):
        name = by_label.get(st["host"])
        m = next(x for x in machines if x["name"] == name)
        win = m.get("os", "linux") == "windows"
        fname = f"stage-{st['host'].replace(':', '-')}{'.cmd' if win else '.sh'}"
        stages.append({"machine": name, "os": m.get("os", "linux"), "host": st["host"],
                       "port": int(st["host"].rpartition(":")[2]), "layers": list(st["layers"]),
                       "script": scripts.get(fname, "")})
    main_name = "main.cmd" if machines[0].get("os") == "windows" else "main.sh"
    used = sorted({x["machine"] for x in layout}, key=lambda n: [m["name"] for m in machines].index(n))
    model["cascade_plan"] = {
        "tuned": time.strftime("%Y-%m-%dT%H:%M:%S"), "ms": plan["ms"], "at": plan.get("at"),
        "main": machines[0]["name"], "main_env": script_env(scripts.get(main_name, "")),
        "ot_rules": plan_ot_rules(main_args), "layout": layout, "stages": stages,
        "experts_in_ram": plan.get("experts_in_ram") or {}, "reads_from_storage": plan.get("reads_from_storage") or [],
    }
    model["servers"] = used
    # what the plan was made for: a save keeps the plan only while the form still says this
    model["cascade_plan"]["placement"] = placement_of(model)
    return model


# ---------------- the tune job ----------------

def context_size(model):
    """the context size the user set for the model (flags ctx-size / c), or 0"""
    flags = (model or {}).get("flags") or {}
    for k in ("ctx-size", "--ctx-size", "c", "-c"):
        try:
            v = int(str(flags.get(k) or 0).strip())
        except ValueError:
            continue
        if v > 0:
            return v
    return 0


def start(model_id, port, force_probe=False, use_all=False, ctx=None, model=None, variant=None):
    """ctx: the context size to plan for (the page's Context field); else the model's own ctx-size.
    model: the form as it is on the page; the tune then saves nothing and puts the result in winner["apply"]
    for the form. Without it the saved model is tuned and the result saved (scripts, the API).
    variant: {"base", "prev", "label"} when `model` is an additional config resolved over the form's base model:
    the result handed back is that config's entry (overrides of the base), for the form's config card."""
    import tuner
    check_servable(model if model is not None else cfg.get_model(model_id))
    try:
        ctx = int(ctx or 0)
    except (TypeError, ValueError):
        ctx = 0
    ctx = ctx if ctx > 0 else context_size(model if model is not None else cfg.get_model(model_id))
    if not ctx:
        raise ValueError("Cascade Tune plans for the context size you choose: fill in Context (Common flags), "
                         "then press Tune")
    with tuner._JOB_LOCK:
        if tuner._JOBS.get(model_id, {}).get("state") == "running":
            return tuner.job_status(model_id)
        port = tuner._pick_port(port)
        tuner._JOBS[model_id] = {"model_id": model_id, "state": "running", "engine": "cascade", "log": [],
                                 "progress": {"pct": 1, "step": "starting", "items": {}},
                                 "port": port, "started": time.time(),
                                 # the page's unsaved form: a reloaded page puts the result back in it
                                 "form": (variant or {}).get("base", model)}
        if variant:
            tuner._JOBS[model_id].update(variant=variant["label"], base_model=variant["base"].get("model_id"),
                                         title=f"{variant['base'].get('model_id')} ({variant['label']})")
    t = threading.Thread(target=_worker, args=(model_id, port, force_probe, use_all, ctx, model, variant),
                         daemon=True)
    with tuner._JOB_LOCK:
        tuner._JOBS[model_id]["thread"] = t
    t.start()
    return tuner.job_status(model_id)


def with_context(model, ctx):
    """the model with its context size set to ctx (any spelling of the flag replaced)"""
    if not ctx:
        return model
    model = dict(model)
    flags = {k: v for k, v in (model.get("flags") or {}).items() if k not in ("ctx-size", "--ctx-size", "c", "-c")}
    flags["ctx-size"] = int(ctx)
    model["flags"] = flags
    return model


def _worker(model_id, port, force_probe, use_all=False, ctx_override=None, form_model=None, variant=None):
    import local_node
    import rpc_manager
    import tuner

    log = lambda m: tuner._log(model_id, m)
    cancelled = lambda: tuner._cancelled(model_id)

    def finish(state, **kw):
        with tuner._JOB_LOCK:
            tuner._JOBS[model_id].update({"state": state, **kw})
            tuner._JOBS[model_id].setdefault("progress", {"items": {}}).update(pct=100, step=state)

    progress = lambda pct=None, step=None, items=None: tuner.set_progress(model_id, pct, step, items)

    if not tuner._TUNE_SERIAL.acquire(blocking=False):
        finish("done", ok=False, detail="another Tune is already running: try again after it finishes")
        return
    try:
        model = dict(form_model, model_id=model_id) if form_model is not None else cfg.get_model(model_id)
        if model is None:
            finish("done", ok=False, detail=f"model '{model_id}' not found")
            return
        model = with_context(model, ctx_override)
        master, peers = rpc_manager._split_servers(model.get("servers"))
        # the main machine is the first of the model's machines (its hardware picks): the swap host runs it
        # here; any other box runs it through its agent, which the farm can do for a model on that box alone
        remote_main = not local_node.is_local(master)
        if remote_main and peers:
            finish("done", ok=False, detail=f"a Cascade model whose main machine ('{master['name']}') is not the swap "
                                            f"host can run on that machine alone for now: pick only "
                                            f"{master['name']}'s hardware, or put the swap host first")
            return
        if not remote_main and master.get("os", "linux") == "windows":
            finish("done", ok=False, detail=f"'{master['name']}' is the swap host but runs Windows: a local Cascade "
                                            f"main needs Linux")
            return
        missing = missing_model_files(model, [master] + list(peers))
        if missing:
            finish("done", ok=False, detail="; ".join(missing))
            return
        # the probe needs the cards: a model the farm already has loaded on them would leave it no VRAM
        # (every layer then fails "cannot run alone" with a cudaMalloc out of memory). Only models on the
        # machines this tune uses are unloaded.
        try:
            import swap_client
            freed = swap_client.unload_all_running(log, machines={master["name"]} | {p["name"] for p in peers})
            if freed:
                log(f"unloaded {len(freed)} model(s) before probing: {', '.join(freed)}")
        except Exception as e:
            finish("done", ok=False, detail=f"could not unload the loaded models before probing: {e}")
            return
        old_rules = ((model.get("cascade_plan") or {}).get("ot_rules")) or []
        pmodel = _probe_model(model, old_rules)
        cdir = cache_dir()
        os.makedirs(cdir, exist_ok=True)
        results, errors = {}, []

        names = [master["name"]] + [p["name"] for p in peers]
        finished = []
        # one machine failing fails the tune: the others stop at once rather than probe on for minutes
        failed = threading.Event()
        stop = lambda: cancelled() or failed.is_set()

        def run(fn, m, *a):
            progress(items={m["name"]: "probing"})
            try:
                results[m["name"]] = fn(*a)
                progress(items={m["name"]: "probe reused" if results[m["name"]][1] else "probed"})
            except Exception as e:
                if failed.is_set() and not cancelled() and "probe cancelled" in str(e):
                    progress(items={m["name"]: "stopped"})  # stopped because another machine failed
                else:
                    errors.append(str(e))
                    log(f"FAILED {e}")
                    if not cancelled():
                        log("stopping the other machines' probes: the tune needs every machine")
                    failed.set()
                    progress(items={m["name"]: "failed"})
            finished.append(m["name"])
            progress(5 + 70 * len(finished) // len(names),
                     f"probing: {len(finished)} of {len(names)} machines done")

        if remote_main:
            # probed through its agent like a stage machine; the planner runs here, from this host's install
            local_bin = os.path.expanduser(str(model.get("llama_bin") or ""))

            def probe_remote_main():
                path, cached = probe_peer(model_id, pmodel, master, cdir, force_probe, log, stop)
                return path, cached, local_bin
            threads = [threading.Thread(target=run, args=(probe_remote_main, master), daemon=True)]
        else:
            threads = [threading.Thread(target=run, args=(probe_master, master, model_id, pmodel, master, port, cdir,
                                                          force_probe, log, stop), daemon=True)]
        for p in peers:
            threads.append(threading.Thread(target=run, args=(probe_peer, p, model_id, pmodel, p, cdir, force_probe,
                                                              log, stop), daemon=True))
        log(f"probing {len(threads)} machine(s) at once: {', '.join(names)}")
        progress(5, f"probing {len(names)} machines at once (minutes per machine on the first run)")
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        if errors:
            finish("done", ok=False, detail="; ".join(errors))
            return
        report, _, bin_path = results[master["name"]]
        planner = planner_for(bin_path)
        if not os.path.isfile(planner):
            finish("done", ok=False, detail=f"{PLANNER} not found next to {bin_path} (release archives carry it; "
                                            f"or set CASCADE_PLAN)")
            return
        machines = [master] + peers
        reports = [(master, report)] + [(p, results[p["name"]][0]) for p in peers]
        ram = {m["name"]: selection(model, m)[1] for m in machines}
        ctx = (model.get("flags") or {}).get("ctx-size")
        out_dir = os.path.join(cdir, f"{model_id}-plan")
        if os.path.isdir(out_dir):
            for n in os.listdir(out_dir):
                os.remove(os.path.join(out_dir, n))
        side = side_files(model)
        with open(planner, encoding="utf-8", errors="replace") as f:
            if "--draft-model" not in f.read():
                side = {}  # an older planner: it cannot budget them
        args, labels = planner_args(model_id, reports, ctx, ram, use_all, side)
        if side:
            log("budgeting on the main machine's last card: " + ", ".join(f"{k} {v}" for k, v in side.items()))
        log(f"planning over {len(machines)} machine(s)")
        progress(80, f"planning the layout over {len(machines)} machines")
        pr = subprocess.run([sys.executable, planner] + args + ["--scripts", out_dir], capture_output=True, text=True,
                            timeout=1800)
        if pr.returncode != 0:
            # reports the planner could not use are not reusable probes: drop them so the next tune probes again
            for _, path in reports:
                try:
                    os.remove(path)
                except OSError:
                    pass
            log("planner failed: dropped these probe reports from the cache, the next tune probes again")
            finish("done", ok=False, detail=f"planner failed: {(pr.stderr or pr.stdout).strip()[-400:]}")
            return
        plan = json.loads(pr.stdout.strip().splitlines()[-1])
        if form_model is None:
            model = cfg.get_model(model_id)
            if model is None:
                finish("done", ok=False, detail=f"model '{model_id}' was deleted during the tune")
                return
            model = with_context(model, ctx_override)
        model = apply_plan(model, plan, machines, labels, read_scripts(out_dir))
        if form_model is None:
            progress(90, "saving the plan into the model")
            cfg.save_model(model_id, model)
        cp = model["cascade_plan"]
        layout = ", ".join(f"{x['machine']}:{x['card']} {x['first']}-{x['last']}" for x in cp["layout"])
        summary = (f"layers {layout}, predicted {plan['ms']:.1f} ms per step at {plan.get('at') or ctx} tokens"
                   + (f"; {', '.join(s['machine'] for s in cp['stages'])} run stages" if cp["stages"] else ""))
        if cp["reads_from_storage"]:
            summary += "; WARNING: some weights are read from storage (does not fit in VRAM + RAM)"
        winner = {"engine": "cascade", "summary": summary, "ms": plan["ms"],
                  "layout": cp["layout"], "servers": model["servers"],
                  "device_order": model["device_order"], "tensor_split": model["tensor_split"],
                  "probe_cached": all(r[1] for r in results.values()),
                  "ctx-size": (model.get("flags") or {}).get("ctx-size")}
        if form_model is not None:
            # the form gets the result; the user saves it (nothing saved, no swap push)
            winner["apply"] = {k: model.get(k) for k in APPLY_FIELDS}
            if variant:
                # the config's entry: what differs from the base model, the rest inherited
                winner["apply"] = tuner.variant_override(variant["base"], model, variant["prev"], APPLY_FIELDS)
                winner["variant"] = variant["label"]
                if variant.get("save"):
                    progress(90, f"saving the plan into config '{variant['label']}'")
                    tuner.save_variant_entry(variant["base"]["model_id"], variant["label"], winner.pop("apply"))
                    log(f"plan: {summary}; saved into config '{variant['label']}'")
                    try:
                        import swap_manager
                        pushed = swap_manager.push_scripts()
                        log(f"swap scripts pushed ({len(pushed.get('written', []))} files): the next load serves the plan")
                    except Exception as e:
                        log(f"swap push failed: {e}: relaunch swap from the UI to pick up the plan")
                    finish("done", ok=True, winner=winner)
                    return
            log(f"plan: {summary}; in the form: review it and Save")
            finish("done", ok=True, winner=winner)
            return
        log(f"plan: {summary}; saved")
        try:
            import swap_manager
            progress(95, "pushing the swap scripts")
            pushed = swap_manager.push_scripts()
            log(f"swap scripts pushed ({len(pushed.get('written', []))} files): the next load serves the plan")
        except Exception as e:
            log(f"swap push failed: {e}: relaunch swap from the UI to pick up the plan")
        finish("done", ok=True, winner=winner)
    except Exception as e:
        finish("done", ok=False, detail=f"cascade tune failed: {e}")
    finally:
        tuner._TUNE_SERIAL.release()
