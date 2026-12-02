---
name: fleet-machines
description: Machine inventory, identity (agent_id/MAC, never IP), discovery and IP healing, hardware detection/merge, groups, and peer-agent readiness/connections. Load when editing config/machines.yaml, local_node.py, discovery.py, agent_discovery.py, agent_client.py, machine_conn.py, routes/machines.py, hardware.py, or readiness.py.
area: backend/fleet
files:
  - config/machines.yaml
  - config/groups.yaml
  - src/config_loader.py
  - src/local_node.py
  - src/discovery.py
  - src/agent_discovery.py
  - src/agent_client.py
  - src/machine_conn.py
  - src/machine_tokens.py
  - src/routes/machines.py
  - src/routes/hardware.py
  - src/routes/readiness.py
  - docs/peer-agent.md
  - docs/setup.md
---

# Fleet & machines — identity, discovery, detection

The master is whichever machine runs the app (`local_node.is_local()`); every
other configured entry is a peer reached **only** through its peer agent. A
machine's stable identity is its persistent `agent_id`, then NIC MAC — **never
IP**. Discovery/ARP healing rewrites IP/MAC/agent_id when the same agent answers
elsewhere; duplicate IPs are infrastructure conflicts, not healable.

## Ownership map

| File | Owns |
|---|---|
| `src/local_node.py` | `local_ip(s)`, `local_hostname`, `local_os`, `primary_mac`, `ensure_local_master`, `is_local`. |
| `src/discovery.py` | UDP agent discovery wrapper, ARP/MAC helpers, `reconcile_machine_ips` (heals config + repushes swap). |
| `src/agent_discovery.py` | Raw UDP probe/reply parsing (`LLAMA_FARM_DISCOVER_V1`, port 8199). |
| `src/agent_client.py` | All typed peer-agent HTTP calls; token/TLS/port resolution. |
| `src/machine_conn.py` | One-machine local/agent/none connection probe. |
| `src/config_loader.py` | `machines`/`groups` collections, defaults, secret-stripping write boundary, rename cascade, hardware sync. |
| `src/routes/machines.py` | Machine CRUD, agent-check, rotate, detect, probe, detect-all, groups + swap groups. |
| `src/routes/hardware.py` | 120 s background hardware watcher and manual re-check; RPC start/stop helpers. |
| `src/routes/readiness.py` | Per-machine setup checklist (agent, llama.cpp, RPC, llama-swap). |
| `config/machines.yaml` / `groups.yaml` | Machine records and machine-group definitions. |

Single sources of truth: **`local_node.is_local`** for master/peer;
**`agent_client`** for peer transport; **`config_loader.machines`** for CRUD and
the single machine-secret write boundary.

## Invariants & traps

- **Identity = `agent_id` then MAC, never IP.** `reconcile_machine_ips`
  matches by `agent_id` first, then stored MAC (`src/discovery.py:186-221`),
  updates the config, and repushes swap wrappers when an IP changed (`224-233`).
  Code that targets peers must tolerate a stale config IP.
- **Only machines with a stored MAC/agent_id are healed;** the local master is
  skipped (`src/discovery.py:186-198`). Duplicate IPs (two MACs answering one
  address) are not healable — investigate the network, not the config.
- **`detected` must be MERGED, never replaced.** Hardware detect
  (`src/routes/machines.py:519-543`), probe (`660-688`), detect-all (`755-778`),
  and the 120 s watcher (`src/routes/hardware.py:73-100`) all
  `dict(existing["detected"])` then `update(...)`. Stats do not carry
  `arch`/`board`/`driver_version`; replacing dropped a Pi's identity.
- **Use `stats_collector.ram_gb()` for RAM.** Sub-GB boards (Pi Zero ~0.4 GB)
  must not floor to 0 (`src/stats_collector.py:17-25`).
- **`id` and `name` can diverge.** Historical rename (id `aibox2`, name
  `aibox3`) means nearly all code keys on `name` (`docs/configuration.md:44-46`).
  Do not assume equality; a rename must cascade (`cfg.rename_machine_references`,
  called from `src/routes/machines.py:398-402`).
- **Add/update preserve identity fields deliberately.** `add_machine` stores
  MAC + `agent_id` from `/info` when missing (`src/routes/machines.py:334-344`);
  `update_machine` pops `mac`/`agent_id` when `None` so an edit does not wipe
  them (`370-373`). Passing empty strings intentionally clears.
- **All machine writes go through the secret boundary.** `_strip_machine_secret`
  vaults a legacy token/password then strips it (`src/config_loader.py:304-355`);
  `_read_safe_machine` strips on read (`287-302`). Never write a raw token to
  `machines.yaml`.
- **Every peer operation is a typed agent call.** There is no SSH/remote shell
  (`src/agent_client.py`). Do not add shell/paramiko paths.
- **Readiness verifies a real token, not `/health`.** `_ensure_agent_ready`
  gates on `/capabilities` (`src/machine_tokens.py:120-179`); `/health` is
  unauthenticated and cannot prove the token.
- **Discovery never auto-enrolls.** `pair_agents` is a deliberate no-op
  (`src/discovery.py:237-244`); enrollment is a trust decision via
  `_auto_agent_token`.
- **Agent port default 8198, TLS 8197.** `agent_tls` switches the farm to the
  HTTPS/mTLS listener; an IP heal reissues the peer cert but a MAC-only change
  does not (`AGENTS.md` secure-RPC section).

## Recipes

### Add a machine field

1. Add it to `MACHINE_DEFAULTS` (`src/config_loader.py:195`) and to
   `MachineIn` in `src/routes/machines.py`.
2. Decide preserve-on-`None` vs clear in `update_machine`.
3. If it is secret, name it `*_token`/`password` so `secret_fields` strips it,
   and add vault handling like `agent_token`.
4. Update `docs/configuration.md` and `docs/peer-agent.md` if agent-facing.

### Add a hardware detection field

1. Compute it in `stats_collector` / the probe, then merge it into the existing
   `detected` dict in every writer (detect, probe, detect-all, watcher).
2. Keep `detected` keys stable; placement/model sync read them.
3. Add a test that a partial stats payload does NOT drop `arch`/`board`.

### Rename a machine

1. Use the Machines API `PUT /api/machines/{name}` with a new `name`; it calls
   `rename_machine_references` to rewrite model configs/groups/layout.
2. Do not hand-edit only `machines.yaml` — references orphan deployments.
3. Re-check `docs/configuration.md` warning if the id/name divergence changes.

### Add a machine-group constraint

1. Groups live in `config/groups.yaml` (`GROUP_DEFAULTS`,
   `src/config_loader.py:229-238`); serve groups are separate
   (`swap_groups.yaml`) — do not confuse machine groups with model groups.
2. Route changes go in `src/routes/machines.py` (`/api/groups`), with the
   engine stamping guards (`_stamp_group_engine`, `_reject_cross_engine`).

## Persistence / config / secrets

`config/machines.yaml` and `config/groups.yaml` are per-install, git-ignored
user data. Machine `detected`/`gpu`/`ram_total_gb` are written by detection, not
by hand. Agent tokens/passwords live only in the vault via `machine_tokens` /
`secrets_vault`; `machines.yaml` keeps `*_set` flags only. Do not commit real IPs/MACs (see
`AGENTS.md` pre-publication scan).

## Verify

```bash
.venv/bin/python -m py_compile src/local_node.py src/discovery.py src/agent_discovery.py src/agent_client.py src/machine_conn.py src/machine_tokens.py src/routes/machines.py src/routes/hardware.py src/routes/readiness.py
.venv/bin/python -m pytest tests/test_mac_identity.py tests/test_agent_discovery.py tests/test_ip_heal_repush.py tests/test_machine_rename.py tests/test_readiness.py tests/test_machine_secrets.py
```
## Sync obligations

Update `docs/setup.md`, `docs/peer-agent.md`, `docs/configuration.md`,
`docs/api.md` for machine endpoints/fields, `farmctl machine`/`groups`, and the
sibling public site per `AGENTS.md`.
