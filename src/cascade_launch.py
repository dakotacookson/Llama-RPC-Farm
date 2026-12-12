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


def stage_payload(stage, model_id):
    """the /files/write body that puts a stage script on its peer"""
    body = {"path": _stage_file(stage, model_id), "text": stage.get("script") or "", "create_parents": True}
    if stage.get("os") != "windows":
        body["mode"] = 0o755
    return body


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
    cases = {"base": [], "tls": [], "token": [], "port": [], "file": []}
    for i, s in enumerate(stages):
        p = by_name[s["machine"]]
        fname = f"cascade-{mid}-stage-{i}.json"
        files[fname] = json.dumps(stage_payload(s, mid))
        cases["base"].append((str(i), rpc_manager._agent_base_url(p)))
        cases["tls"].append((str(i), "1" if p.get("agent_tls") else "0"))
        cases["token"].append((str(i), "${" + rpc_manager._agent_token_var(p["name"]) + ":-}"))
        cases["port"].append((str(i), str(int(s["port"]))))
        cases["file"].append((str(i), fname))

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
stage_stop() {{
  agent_curl "$1" "/custom/stop" --max-time 60 -H "Content-Type: application/json" \\
    --data-binary '{{"port":'"$(stage_port_of "$1")"'}}' >/dev/null 2>&1 || true
}}
stop_stages() {{
  local i
  for i in "${{STARTED[@]:-}}"; do
    [[ -n "$i" ]] && stage_stop "$i"
  done
  STARTED=()
}}
trap stop_stages EXIT
for (( i=0; i<N_STAGES; i++ )); do
  port="$(stage_port_of "$i")"
  if agent_curl "$i" "/port/open?port=$port" --max-time 8 2>/dev/null | grep -q '"open": *true'; then
    echo "!!! stage port $port is already in use on $(agent_base_of "$i")" >&2
    exit 1
  fi
  out="$(agent_curl "$i" "/files/write" --max-time 60 -H "Content-Type: application/json" \\
    --data-binary @"$HERE/$(stage_file_of "$i")")" || {{ echo "!!! could not write the stage script ($(agent_base_of "$i"))" >&2; exit 1; }}
  path="$(printf '%s' "$out" | grep -o '"path": *"[^"]*"' | head -1 | sed 's/^"path": *"//; s/"$//')"
  echo ">>> starting Cascade stage $i on $(agent_base_of "$i") port $port"
  agent_curl "$i" "/custom/start" --max-time 90 -H "Content-Type: application/json" \\
    --data-binary '{{"script":"'"$path"'","port":'"$port"',"as_user":true}}' >/dev/null || {{ echo "!!! stage $i did not start" >&2; exit 1; }}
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


def cmdstop(model_cfg, peers, curl_prefix, agent_base, token_var):
    """llama-swap's cmdStop: stop this model's stages by port (a hard kill can skip the start script's trap)"""
    by_name = _peers_by_name(peers)
    cmds = []
    for s in (model_cfg.get("cascade_plan") or {}).get("stages") or []:
        p = by_name.get(s["machine"])
        if not p:
            continue
        cmds.append(f'{curl_prefix(p)} --max-time 60 -H "Authorization: Bearer ${{{token_var(p["name"])}}}" '
                    f'-H "Content-Type: application/json" --data-binary \'{{"port":{int(s["port"])}}}\' '
                    f'"{agent_base(p)}/custom/stop" >/dev/null 2>&1 || true')
    return " ; ".join(cmds) if cmds else None
