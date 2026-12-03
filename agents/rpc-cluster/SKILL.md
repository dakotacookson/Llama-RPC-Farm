---
name: rpc-cluster
description: The llama.cpp RPC cluster — deterministic per-model RPC ports, the single compute_rpc_map numbering source, generated agent-only start scripts, optional mTLS transport, and the conservative orphan reaper. Load before editing rpc_manager/rpc_tls/reaper/peer_transport/steps or the RPC security & launch routes.
area: cluster/rpc
files:
  - src/rpc_manager.py
  - src/rpc_tls.py
  - src/reaper.py
  - src/peer_transport.py
  - src/steps.py
  - src/routes/rpc_security.py
  - src/routes/launch.py
  - config/rpc_tls/
  - docs/rpc-model.md
  - docs/secure-rpc.md
  - tests/test_render_rpc.py
  - tests/test_port_roll.py
  - tests/test_rpc_ports.py
  - tests/test_rpc_tls.py
---

# RPC cluster — ports, numbering, scripts, mTLS

Peers run `ggml-rpc-server` through their agents; the master runs
`llama-server --rpc host:port,...`. RPC numbering and port allocation are
deliberately deterministic so a re-launch reuses the same port and the
visualizer can attribute `RPC<N>` tokens.

## Ownership map

| File | Owns |
|---|---|
| `src/rpc_manager.py` | Port math (`_model_rpc_port`, `_model_rpc_ports`, `_safe_port`), grouping (`_peer_server_groups`), numbering (`compute_rpc_map`, `_rpc_legend`), `build_llama_command`, `_render_rpc`/`_render_single_node`, launch/stop, port roll. |
| `src/rpc_tls.py` | CA/master/peer certs, `TUNNEL_PORT=5399`, master-side client proxies on `127.0.0.1:<rpc port>`, `refresh_local_proxies`, `status`. |
| `src/reaper.py` | Conservative orphan `ggml-rpc-server` killer (`run_once`, `start`). |
| `src/peer_transport.py` | Transport seam; only `AgentTransport` exists. |
| `src/steps.py` | `run_steps` report scaffold shared by live + swap launches. |
| `src/routes/rpc_security.py` | `GET status`, `POST enable/disable/refresh`. |
| `src/routes/launch.py` | `POST /api/launch`, `/api/launch/stop`, `GET /api/launch/active`. |
| `config/rpc_tls/` | Generated certs/keys (0600, secret — never commit). |

**Single source of truth:** `rpc_manager.compute_rpc_map()` for `RPC<N>`
numbering, mirrored by `_rpc_legend` (`src/rpc_manager.py:1761,1782`). Nothing
else may invent an ordering.

## Invariants & traps

- **Ports are deterministic, not rolled.** `_model_rpc_port(model_id,
  peer_name, group)` hashes into 51000–51499 (`src/rpc_manager.py:91`); the
  same inputs always yield the same port. `_roll_port_if_busy` is for
  llama-swap/llama-server HTTP and remote-local proxy ports only
  (`:1257`; `docs/rpc-model.md` "Ports").
- **One "all" group per peer.** `_peer_server_groups` merges a peer's selected
  accelerators + CPU iff RAM selected into one `"all"` group; a GPU-less peer
  gets `"cpu"` (`:215-250`). Older docs describing separate gpu/cpu groups are
  stale.
- **CPU/RAM-only placements are first-class.** A RAM chip yields a `"cpu"`
  server and `-ngl 0`; do not reintroduce a GPU-only early raise.
- **`_render_rpc` is a bash f-string.** Literal braces for the generated script
  must be `{{`/`}}` (`:2413`, body from `:2545`). Mixing in PowerShell `{ }`
  inside the same string is the classic bug.
- **Windows excludes ranges but 50052 is grandfathered.** `_is_excluded_port`
  exempts the legacy base (`:74-80`); `_safe_port` bumps others (`:82-89`).
- **Agent-only generated scripts.** No SSH; start scripts POST typed
  `/rpc/ensure` per node and use per-port state/log files
  (`src/rpc_manager.py:2413+`; `docs/rpc-model.md` "Generated scripts").
- **mTLS changes only the `--rpc` host, never the port or numbering.**
  Peer tunnel on TCP 5399; master proxy on `127.0.0.1:<existing rpc port>`
  (`src/rpc_tls.py:1-15,26`; `docs/secure-rpc.md`).
- **Enable fails closed.** If any peer cannot install certs/start HTTPS, the
  response leaves security OFF and lists failures
  (`src/routes/rpc_security.py:46-97`). It also clears `agent_tls` on the agent
  to avoid a lockout (`:68-81`).
- **Never blind-kill.** The reaper protects loaded/loading deployments, active
  `--rpc` endpoints, and processes younger than `GRACE` (default 1800s), and
  only calls `stop_rpc(port)` (`src/reaper.py:10-18,114-151`). `FARM_REAPER=0`
  disables; `FARM_REAPER_DRY_RUN=1` logs only.
- **Launch is engine-dispatched.** `POST /api/launch` validates mode/servers,
  applies the strict grant/private gate, and calls `engine.start_model`
  (`src/routes/launch.py:29-90`).
- **Tests pin exact strings.** `test_render_rpc.py` and `test_port_roll.py`
  assert literal bash/PowerShell snippets — update expectations with behavior.

## Recipes

### Add/edit an RPC port rule

1. Change only `_model_rpc_port`/`_model_rpc_ports`; keep 51000–51499 and the
   Windows exclusion.
2. Verify `compute_rpc_map` and `_rpc_legend` stay in lockstep.
3. Update `tests/test_rpc_ports.py` and any port literal in
   `tests/test_render_rpc.py`/`tests/test_port_roll.py`.

### Add a generated-script field

1. Edit `_render_rpc`; escape every literal `{`/`}` as `{{`/`}}`.
2. Keep per-node case-functions (bash 3.2 — no `declare -A`).
3. Bump `tests/test_render_rpc.py` (there is a `test_render_is_valid_bash`).

### Rotate/add a cert or change TLS ports

1. Edit `src/rpc_tls.py`; `tls_port_for` is a legacy helper, live transport is
   one 5399 tunnel per peer.
2. Update `docs/secure-rpc.md` and `tests/test_rpc_tls.py`.

### Remove an RPC capability

1. Remove the handler/route, update `docs/api.md`, and delete/adjust the tests
   that assert it (render/port tests).

## Persistence / config / secrets

- `config/rpc_tls/` holds CA, master, and per-peer certs/keys, mode 0600 — treat
  as secret, git-ignored.
- Generated `start-*/stop-*` scripts live under the swap host's
  `swap/<engine>/` dir and are chmod 0700; agent tokens expand at runtime from
  `swap-secrets.env`, never baked in.
- `rpc_security: off|mtls` lives in `config/settings.yaml`; default `off`.

## Verify

```bash
.venv/bin/python -m py_compile src/rpc_manager.py src/rpc_tls.py src/reaper.py src/peer_transport.py src/steps.py src/routes/rpc_security.py src/routes/launch.py
.venv/bin/python -m pytest tests/test_render_rpc.py tests/test_port_roll.py tests/test_rpc_ports.py tests/test_rpc_tls.py
.venv/bin/python -m pytest tests/test_rpc_security_routes.py tests/test_launch_strict_gate.py
bash -n generated/start-*.sh   # only on real generated output
```

## Sync obligations

User-facing: update `docs/rpc-model.md`, `docs/secure-rpc.md`, `docs/api.md`,
`farmctl` if scriptable, and the sibling `../llama-rpc-farm-site` per AGENTS.md.
