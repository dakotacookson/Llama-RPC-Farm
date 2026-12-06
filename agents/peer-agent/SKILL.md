---
name: peer-agent
description: The peer agent — the only remote transport for every configured peer. Load when editing peer_agent/llama_peer_agent/*, peer-agent packaging, the agent TLS tunnel/HTTPS listener, typed peer endpoints, discovery, agent install/update, or tests/test_peer_agent*.py and tests/test_agent_client_tls.py.
area: infra
files:
  - peer_agent/llama_peer_agent/server.py
  - peer_agent/llama_peer_agent/processes.py
  - peer_agent/llama_peer_agent/files.py
  - peer_agent/llama_peer_agent/tls.py
  - peer_agent/llama_peer_agent/discovery.py
  - peer_agent/llama_peer_agent/service.py
  - peer_agent/llama_peer_agent/install.py
  - peer_agent/llama_peer_agent/build.py
  - peer_agent/llama_peer_agent/system.py
  - peer_agent/llama_peer_agent/metrics.py
  - peer_agent/llama_peer_agent/netinfo.py
  - peer_agent/llama_peer_agent/platform_info.py
  - peer_agent/llama_peer_agent/config.py
  - peer_agent/llama_peer_agent/custom.py
  - peer_agent/llama_peer_agent/selfservice.py
  - packaging/agent_entry.py
  - packaging/agent.iss
  - docs/peer-agent.md
  - docs/secure-rpc.md
  - tests/test_peer_agent.py
  - tests/test_peer_agent_units.py
  - tests/test_peer_agent_tls.py
  - tests/test_agent_client_tls.py
---

# Peer agent
## What it is

One small, dependency-free HTTP(S) process per peer, reachable only through
**typed endpoints** — no SSH/sshpass/paramiko/shell (`AGENTS.md:383-386`); the
contract is what `src/agent_client.py` and generated scripts depend on.

## Ownership map

| File | Owns |
|---|---|
| `server.py` | HTTP handler, typed dispatch table, bearer auth, pairing/rotation, HTTPS listener lifecycle, streaming file/speedtest. |
| `processes.py` | RPC/llama process start/stop/status, per-port kills, state files, log tails, `/info`. |
| `files.py` | Root-confined file ops + atomic writes + streaming read/write. |
| `tls.py` | Peer mTLS tunnel (5399), HTTPS/mTLS listener (8197), cert install/status. |
| `discovery.py` | UDP responder (`LLAMA_FARM_DISCOVER_V1`, 8199). |
| `service.py` | Typed llama-swap systemd/detached control + validate. |
| `install.py` | Typed GitHub-release artifact install/extract/verify. |
| `build.py` | llama.cpp source probe/update/bootstrap (compiler/cmake gates). |
| `custom.py` | Typed custom-runtime start/stop scripts. |
| `system.py`, `metrics.py`, `netinfo.py`, `platform_info.py` | Detail/RDMA, metrics, link/MAC, board/Tegra rules. |
| `config.py` | Env/CLI config, token digest persistence, persistent `agent_id`. |
| `selfservice.py` | Login service + Windows firewall, register-only. |
| `packaging/agent_entry.py`, `packaging/agent.iss` | Frozen entry + Windows installer. |

Single sources of truth: dispatch in `server.py:154-490` is the endpoint
contract; `validate_llama_start`/`validate_ensure` are the validators
(`processes.py:394`, `530`).

## Invariants & traps

- **Typed endpoints only.** Add a validated GET/POST branch in
  `_dispatch_get`/`_dispatch_post`; never add a generic exec/shell endpoint.
- **Token is a digest.** `_authorized` uses
  `hmac.compare_digest(token_digest(got), config.token_hash)`
  (`server.py:114-128`); `save_token` persists only the SHA-256 in 0600 and
  migrates legacy plaintext (`config.py:37-97`). Never write the token.
- **Pairing is a short window.** Unpaired agents open
  `PEER_AGENT_PAIRING_WINDOW` (default 600s); only `/health`, `/version`, and
  open-window `/pair` skip auth. `/pair` also needs the one-time code
  (`check_pairing_code`; log + `pairing_code_file()`, 0600). Missing codes are
  not counted; 5 wrong codes close the window. Never return the code over
  the network (`/health` only reports `pairing`).
- **Files are root-confined, symlink-safe, and streamed safely.** Paths
  resolve under home/`model_roots`/`file_roots` (`files.py:19-48`); writes are
  temp+replace (`files.py:56-88`); uploads enforce Content-Length
  (`files.py:167-219`).
- **mTLS is ONE tunnel port per peer, 5399**, routing only to `50052`,
  `51000–51499`, or `52000–52499` (`tls.py:18`, `136-189`). HTTPS is 8197;
  legacy HTTP binds loopback only after an explicit `/tls/https/start` marker
  (`server.py:740-756`, `tls.py:46-66`, `92-96`).
- **macOS has no pgrep/pkill/setsid**; use `ps -axo pid=,etime=,command=` and
  `os.kill`/`killall` (`processes.py:215-217`). Port matching is anchored so
  `5109` never matches `51096` (`processes.py:21`).
- **Stop is port-scoped first**; `/llama/stop-all` only touches known names
  (`processes.py:312-391`, `650-688`).
- **Self-update is release-driven.** `/agent/update` installs a verified
  wheel via `python -m pip` (`server.py:507-542`); `/agent/update-binary`
  replaces a standalone exe with size/SHA checks (`server.py:544-596`). A
  pip-less venv breaks the wheel path — installers use `uv venv --seed`.
- **Installs allow only GitHub HTTPS hosts/allowlisted binaries**
  (`install.py:16-32`, `263-268`); `replace=True` stages and verifies first
  (`install.py:189-257`).
- **Source builds need g++ ≥ 8 and cmake ≥ 3.14** (`build.py:42-150`);
  Windows source bootstrap is refused (`build.py:416-421`); legacy Jetson is
  CPU-only (`platform_info.py:63`).
- **Windows firewall/task:** TCP 8198 + UDP 8199 and ONLOGON
  `LlamaPeerAgent` (`selfservice.py:17-18`, `121-148`); Linux enables linger
  (`selfservice.py:73-76`).

## Recipes

### Add a typed endpoint

1. Add the branch in `_dispatch_get` (`server.py:154-267`) or
   `_dispatch_post` (`server.py:269-490`); validate in the owning module and
   raise its typed error (handler maps it to 400).
2. Wire the master side in `src/agent_client.py`; lifecycle ops also go
   through `src/peer_transport.py`.
3. Add a test in `tests/test_peer_agent.py` and/or
   `tests/test_peer_agent_units.py`.

### Edit file/service/process safety

Keep `files._path` (`files.py:31`), anchored ports + state-key sanitisation
(`processes.py:21`, `343-348`), and never broaden `service._ALLOWED`/
`install._ALLOWED_BINARIES` (`service.py:14-16`, `install.py:18-20`).

### Update the agent version/protocol

Bump `peer_agent/pyproject.toml` + `__version__`/`PROTOCOL_VERSION`
(`__init__.py:3-4`) via `scripts/stamp_version.py`; update
`docs/peer-agent.md`/`docs/secure-rpc.md`, then run the tests above.

## Persistence / config / secrets

- Config from env/CLI (`config.py:126`); token digest + `agent_id` under
  `PEER_AGENT_STATE_DIR` (default `~/.cache/llama-wrapper`, `config.py:187-212`).
- Env file `~/.config/llama-peer-agent/agent.env`, 0600, digest only
  (`config.py:14-62`); certs/marker under `<state>/tls/` (`tls.py:26-31`).
- Process state/logs: `rpc.state.<port>`, `swap.port.<key>`,
  `rpc-server*.log`, `llama-server-*.log` (`processes.py:82-102`).

## Verify

```bash
.venv/bin/python -m py_compile peer_agent/llama_peer_agent/*.py
.venv/bin/python -m pytest tests/test_peer_agent.py tests/test_peer_agent_units.py tests/test_peer_agent_install_clean.py tests/test_peer_agent_tls.py tests/test_agent_client_tls.py tests/test_rpc_tls.py -q
```
## Sync obligations

Endpoint/lifecycle changes are user-facing: update `docs/peer-agent.md`,
`docs/secure-rpc.md`, and `docs/api.md` if master routes change, plus the site.
