"""Start scripts for Cascade models that the Tune button planned (model["cascade_plan"]).

A Cascade model does not use ggml-rpc-server peers. Its plan holds one stage script per peer (written by Cascade's
planner, .sh or .cmd); the swap start script:

1. writes each stage script to its peer and starts it there through the agent (/files/write, /custom/start on the
   stage's own port);
2. waits until every stage listens;
3. runs the main server here with the model's flags (they carry the plan's --cascade-* flags) on llama-swap's port.

When the main server exits, or llama-swap stops the model, every stage this script started is stopped (/custom/stop
on its port), so the model fails and stops as one, like stock RPC. Models with any other binary never come here.
"""

import json
import ntpath
import posixpath
import shlex

import rpc_manager

PEER_DIR = ".cache/llama-farm-cascade"
STAGE_WAIT_S = 7200


def applies(model):
    """a Cascade binary and a saved plan"""
    import cascade_tune
    return cascade_tune.is_cascade_model(model) and bool((model.get("cascade_plan") or {}).get("layout"))


def needs_tune_script(model_id):
    """the start script of a Cascade model on several machines with no saved plan: it fails at once and says why"""
    return ("#!/bin/bash\n"
            f"echo \"!!! {model_id}: a Cascade model on several machines has no saved layout plan.\" >&2\n"
            "echo \"!!! Press Tune on it in the model list (or Tune and Save in its form), then load it again.\" >&2\n"
            "exit 1\n")


def main_model(model, master):
    """the model as the main server runs it: only this machine's cards, in plan order (the plan's
    --cascade-gpu-layers places the layers; tensor split stays out)"""
    m = dict(model, servers=[master["name"]])
    toks = [t.strip() for t in str(model.get("device_order") or "").split(",") if t.strip()]
    pre = f"{master['name']}-"
    m["device_order"] = ",".join(t for t in toks if t.startswith(pre) and t != pre + "RAM")
    m["tensor_split_mode"] = "auto"
    m["tensor_split"] = ""
    return m


def _stage_file(stage, model_id):
    win = stage.get("os") == "windows"
    home = "%USERPROFILE%" if win else "~"
    mod = ntpath if win else posixpath
    return mod.join(home, *PEER_DIR.split("/"), model_id, f"stage-{stage['port']}{'.cmd' if win else '.sh'}")


def with_log_file(cmd_text, log_name):
    """a Windows .cmd with --log-file added to its command line (the line ending in %*, else the last one): a
    background Cascade process on Windows has no console to write to, so it writes its own log next to the script"""
    if not cmd_text.strip() or "--log-file" in cmd_text:
        return cmd_text
    lines = cmd_text.replace("\r\n", "\n").split("\n")
    arg = f'--log-file "%~dp0{log_name}"'
    idx = next((i for i in range(len(lines) - 1, -1, -1) if lines[i].rstrip().endswith(" %*")), None)
    if idx is not None:
        lines[idx] = lines[idx].rstrip()[:-3] + f" {arg} %*"
    else:
        idx = max(i for i, x in enumerate(lines) if x.strip())
        lines[idx] = lines[idx].rstrip() + f" {arg}"
    return "\r\n".join(lines)


def stage_payload(stage, model_id):
    """the /files/write body that puts a stage script on its peer"""
    text = stage.get("script") or ""
    if stage.get("os") == "windows":
        text = with_log_file(text, f"stage-{int(stage.get('port') or 0)}.log")
    body = {"path": _stage_file(stage, model_id), "text": text, "create_parents": True}
    if stage.get("os") != "windows":
        body["mode"] = 0o755
    return body


def stage_match(port):
    """a command-line piece only the Cascade stage on this port has"""
    return f"--cascade-stage-listen 0.0.0.0:{int(port)}"


PROBE_MATCH = "--cascade-probe-out report.json.tmp"  # every farm probe (run from its model folder) and only those


def noop_stop_payload(os_name, model_id):
    """/files/write body for a stop script that does nothing. /custom/stop is always given it: an agent asked to stop
    without a stop script of its own runs the START script it has on file for the port (agent <= 3.0.37), which
    started a fresh stage or probe on every stop"""
    win = os_name == "windows"
    mod = ntpath if win else posixpath
    path = mod.join("%USERPROFILE%" if win else "~", *PEER_DIR.split("/"), model_id or "farm",
                    "STOP-noop.cmd" if win else "STOP-noop.sh")
    body = {"path": path, "text": "@exit /b 0\r\n" if win else "#!/bin/sh\nexit 0\n", "create_parents": True}
    if not win:
        body["mode"] = 0o755
    return body


def noop_stop_script(peer, model_id):
    """write the do-nothing stop script on a peer; returns its absolute path. Every /custom/start and /custom/stop
    names it: an agent given no stop script runs the last script started on that port as its stop step, which
    starts a second probe or stage."""
    import agent_client
    nb = noop_stop_payload(peer.get("os", "linux"), model_id)
    w = agent_client.file_write(peer, nb["path"], nb["text"], mode=nb.get("mode"), create_parents=True)
    return w.get("path") or ""


def stop_on_peer(peer, port, model_id, match):
    """stop a Cascade process on a peer through its agent: the process the agent started on this port (its whole
    tree) and every process whose command line contains match. Returns the agent's answer, or {"error": ...}"""
    import agent_client
    try:
        return agent_client.custom_stop(peer, int(port), stop_script=noop_stop_script(peer, model_id),
                                        stop_match=[match])
    except Exception as e:
        return {"error": str(e), "port": int(port)}


def stop_model(model, machines):
    """stop every stage of a planned Cascade model on its peers; machines: name -> machine config"""
    out = []
    mid = model.get("model_id") or ""
    for s in (model.get("cascade_plan") or {}).get("stages") or []:
        peer = machines.get(s.get("machine"))
        if peer:
            out.append({"machine": peer["name"], **stop_on_peer(peer, s["port"], mid, stage_match(s["port"]))})
    return out


def _peers_by_name(peers):
    return {p["name"]: p for p in peers}


def render(model_cfg, master, peers):
    """(start script text, {extra file name: text}) for llama-swap"""
    plan = model_cfg.get("cascade_plan") or {}
    mid = model_cfg.get("model_id", "model")
    by_name = _peers_by_name(peers)
    stages = [s for s in plan.get("stages") or []]
    missing = [s["machine"] for s in stages if s["machine"] not in by_name]
    if missing:
        raise ValueError(f"{mid}: the Cascade plan has stages on {', '.join(missing)}, which are not among the "
                         f"model's machines: re-run Tune")
    files = {}
    cases = {"base": [], "tls": [], "token": [], "port": [], "file": [], "noop": []}
    for i, s in enumerate(stages):
        p = by_name[s["machine"]]
        fname = f"cascade-{mid}-stage-{i}.json"
        files[fname] = json.dumps(stage_payload(s, mid))
        cases["base"].append((str(i), rpc_manager._agent_base_url(p)))
        cases["tls"].append((str(i), "1" if p.get("agent_tls") else "0"))
        cases["token"].append((str(i), "${" + rpc_manager._agent_token_var(p["name"]) + ":-}"))
        cases["port"].append((str(i), str(int(s["port"]))))
        cases["file"].append((str(i), fname))
        nfile = f"cascade-{mid}-stop-noop-{i}.json"
        files[nfile] = json.dumps(noop_stop_payload(p.get("os", "linux"), mid))
        cases["noop"].append((str(i), nfile))

    def case_fn(name, pairs):
        lines = [f'{name}() {{ case "$1" in']
        for k, v in pairs:
            lines.append(f'        "{k}") echo "{v}" ;;')
        lines.append('        *) echo "" ;;')
        lines.append("    esac; }")
        return "\n".join(lines)

    tls = rpc_manager._agent_tls_paths()
    env = "\n".join(f"export {k}={shlex.quote(str(v))}" for k, v in sorted((plan.get("main_env") or {}).items()))
    cmd = rpc_manager.build_llama_command(main_model(model_cfg, master), [master["name"]])
    desc = ", ".join(f"{s['machine']} layers {s['layers'][0]}-{s['layers'][1] - 1}" for s in stages) or "none"
    script = f"""#!/bin/bash
# Cascade model {mid}: stages on {desc}; main server here. Written by the farm from the Tune plan
# ({plan.get('tuned', '?')}, {plan.get('ms', 0):.1f} ms per step).
set -uo pipefail
PORT="${{1:-8080}}"
HERE="$(cd "$(dirname "$0")" && pwd)"
N_STAGES={len(stages)}
{case_fn("agent_base_of", cases["base"])}
{case_fn("agent_tls_of", cases["tls"])}
{case_fn("agent_token_of", cases["token"])}
{case_fn("stage_port_of", cases["port"])}
{case_fn("stage_file_of", cases["file"])}
{case_fn("stop_noop_of", cases["noop"])}
AGENT_CA={tls["ca"]}
AGENT_CERT={tls["cert"]}
AGENT_KEY={tls["key"]}
STARTED=()
agent_curl() {{
  local i="$1"; shift
  local path="$1"; shift
  local base; base="$(agent_base_of "$i")"
  local token; token="$(agent_token_of "$i")"
  if [[ "$(agent_tls_of "$i")" == "1" ]]; then
    curl -fsS --cacert "$AGENT_CA" --cert "$AGENT_CERT" --key "$AGENT_KEY" \\
      -H "Authorization: Bearer $token" "$@" "$base$path"
  else
    curl -fsS -H "Authorization: Bearer $token" "$@" "$base$path"
  fi
}}
json_path() {{ grep -o '"path": *"[^"]*"' | head -1 | sed 's/^"path": *"//; s/"$//'; }}
stage_stop() {{
  # a do-nothing stop script is always named: without one the agent reruns the stage's start script
  local port; port="$(stage_port_of "$1")"
  local noop; noop="$(agent_curl "$1" "/files/write" --max-time 30 -H "Content-Type: application/json" \\
    --data-binary @"$HERE/$(stop_noop_of "$1")" 2>/dev/null | json_path)"
  agent_curl "$1" "/custom/stop" --max-time 60 -H "Content-Type: application/json" \\
    --data-binary '{{"port":'"$port"',"stop_script":"'"$noop"'","stop_match":["--cascade-stage-listen 0.0.0.0:'"$port"'"]}}' \\
    >/dev/null 2>&1 || true
}}
stop_stages() {{
  local i
  for i in "${{STARTED[@]:-}}"; do
    [[ -n "$i" ]] && stage_stop "$i"
  done
  STARTED=()
}}
if [[ "${{1:-}}" == "--stop" ]]; then
  # llama-swap's cmdStop and the farm's stop buttons: every stage of this model, started by this run or not
  for (( i=0; i<N_STAGES; i++ )); do stage_stop "$i"; done
  exit 0
fi
trap stop_stages EXIT
for (( i=0; i<N_STAGES; i++ )); do
  port="$(stage_port_of "$i")"
  if agent_curl "$i" "/port/open?port=$port" --max-time 8 2>/dev/null | grep -q '"open": *true'; then
    echo "!!! stage port $port is already in use on $(agent_base_of "$i")" >&2
    exit 1
  fi
  out="$(agent_curl "$i" "/files/write" --max-time 60 -H "Content-Type: application/json" \\
    --data-binary @"$HERE/$(stage_file_of "$i")")" || {{ echo "!!! could not write the stage script ($(agent_base_of "$i"))" >&2; exit 1; }}
  path="$(printf '%s' "$out" | json_path)"
  # the agent runs a stop script before it starts one: name the do-nothing one, or it reruns the stage script
  noop="$(agent_curl "$i" "/files/write" --max-time 30 -H "Content-Type: application/json" \\
    --data-binary @"$HERE/$(stop_noop_of "$i")" | json_path)" || {{ echo "!!! could not write the stop script ($(agent_base_of "$i"))" >&2; exit 1; }}
  echo ">>> starting Cascade stage $i on $(agent_base_of "$i") port $port"
  agent_curl "$i" "/custom/start" --max-time 90 -H "Content-Type: application/json" \\
    --data-binary '{{"script":"'"$path"'","port":'"$port"',"as_user":true,"stop_script":"'"$noop"'","stop_match":["--cascade-stage-listen 0.0.0.0:'"$port"'"]}}' >/dev/null || {{ echo "!!! stage $i did not start" >&2; exit 1; }}
  STARTED+=("$i")
done
for (( i=0; i<N_STAGES; i++ )); do
  port="$(stage_port_of "$i")"
  ok=0
  for (( t=0; t<{STAGE_WAIT_S // 5}; t++ )); do
    if agent_curl "$i" "/port/open?port=$port" --max-time 8 2>/dev/null | grep -q '"open": *true'; then ok=1; break; fi
    sleep 5
  done
  if [[ "$ok" != "1" ]]; then
    echo "!!! Cascade stage $i never listened on port $port" >&2
    exit 1
  fi
  echo ">>> stage $i listening on $port"
done
{rpc_manager._device_env_exports(master)}
{env}
{cmd} &
CHILD=$!
trap 'kill -TERM "$CHILD" 2>/dev/null' TERM INT
wait "$CHILD"
STATUS=$?
wait "$CHILD" 2>/dev/null
exit $STATUS
"""
    return script, files


def cmdstop(scripts_dir, script_name):
    """llama-swap's cmdStop: the start script's --stop mode stops every stage of the model (a hard kill can skip the
    start script's own EXIT trap)"""
    return f'/bin/bash "{scripts_dir}/{script_name}" --stop'
