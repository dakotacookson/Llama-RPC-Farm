# Standalone mode: the local Harness

Spec: `SPEC-COMPANION-STANDALONE-MODE-001` (in the companion repo,
`docs/specs/companion-standalone-mode.md`).

The same app that runs a farm can run as a **local Harness**: a private,
single-user Harness on one computer, with no farm, no login and no model
serving. The desktop companion (*Use locally*) and the terminal Harness
(`lrf --local`) start it. It answers chats through an OpenAI-compatible
provider you configure. It can later **connect and sync** with a farm
account, and keeps working offline.

## How it runs

`FARM_MODE=standalone` (set by the clients; the bundled `llama-farm` binary
always sets it):

- **Network:** it binds `127.0.0.1` on random ports and checks Host headers.
  It never installs a service, and TLS, LAN and service settings in the
  environment are ignored.
- **Identity:** a stable local profile (`local-…` admin key, created once).
  Each launch gets a new token (`FARM_STANDALONE_TOKEN`) that maps onto the
  profile key, so identity and encryption survive restarts.
- **Attach file:** `<data dir>/standalone-runtime.json` (0600) publishes
  `{url, port, token, pid, version}`. Clients attach through it. A second
  sidecar on the same profile exits with code 3, and the client attaches to
  the first one.
- **Capabilities:** server-only areas (machines, groups, models, downloads,
  launch, swap, serve groups, RPC, access, setup) return 404 and their tabs
  and chips are hidden, not disabled.

**Data dir.** Set with `LLAMA_FARM_DATA_DIR`. Defaults:

- Linux: `$XDG_CONFIG_HOME/llama-farm-standalone`
- macOS: `~/Library/Application Support/LlamaFarmStandalone`
- Windows: `%APPDATA%\LlamaFarmStandalone`

**Optional services run separately from any farm on the same machine:**

- Qdrant: `llama-farm-standalone-qdrant` on 6433/6434
- Open Terminal: `llama-farm-standalone-terminal` on 8110

Both are installed only after the user confirms. File memory (FTS5) always
works without them.

## Providers and memory

- **Providers.** Add an OpenAI-compatible provider in Harness Settings →
  Providers. Keyless presets are available for Ollama (`:11434`) and
  LM Studio (`:1234`). Embedding and vision model roles are per provider.
- **On-device embeddings.** All-MiniLM-L6-v2, quantized ONNX,
  sha256-pinned, downloaded on request.

## Harness Settings → Local

- Overview cards: providers, memory, addons, catalogs, permissions, data.
- **Diagnostics.** Provider reachability and key errors, profile folder,
  disk, file memory, embeddings, reranker, Qdrant, and secret storage. Each
  check comes with a fix. *Copy report*, or *Download bundle*: a zip with
  tokens and keys redacted.
- **Catalogs.** MCP Registry, skills and plugins are cached locally. Each
  cache generation is HMAC-signed with a key derived from the vault key and
  verified on every read. A tampered generation is ignored in favour of the
  previous one, then the bundled snapshot. Updates are atomic, and *Roll
  back* swaps current and previous. When offline, the last verified catalog
  is served, marked stale.
- **Backups.** A zip of the profile, without logs, the runtime file or the
  Qdrant index. Restore is staged and applied at the next start while
  holding the profile lock. The replaced data becomes a `pre-restore`
  backup. Keys stay encrypted to this computer.
- **Sync.** Connect form, status, *Sync now*, *Disconnect* and the conflict
  list (see below).

Secrets are encrypted with the vault key. In standalone mode that key lives
in the OS keychain: the macOS Keychain, the Secret Service via `secret-tool`,
or a DPAPI-wrapped file on Windows. Without one, it falls back to a 0600
file. `FARM_VAULT_KEYCHAIN=off` forces the file.

## Sync with a farm

The local profile is the offline copy of a farm user. Signing in from local
mode (companion *Keep working on this computer and sync*, TUI `/login`, or
Settings → Local) pairs the sidecar with the farm account and stays local.

- **First join adopts:** everything local goes up, including saved provider
  keys, and the farm account's records come down.
- **Background sync:** the sidecar's worker pushes and pulls every minute,
  on demand (`/sync`, *Sync now*), and right after pairing. When the farm
  can't be reached it backs off and loses nothing: the outbox is derived
  from the sync index, so edits from any length of disconnect go up on the
  next connection.
- **Conflicts:** the newest change wins for every record, deletes included,
  with ties going to the farm. Timestamps are taken at write time, so an
  offline edit keeps its real age. Clock skew is normalized per round. The
  losing version is kept as an encrypted conflict copy on the side that
  lost.
- **What syncs:**
  - chats (with delete tombstones);
  - settings (per field, except `terminal_target` and `desktop_harness`);
  - providers, agent profiles, commands, permissions and todos;
  - memory (episodes merged by id, owner scope rewritten) and core blocks;
  - boards, cards and comments;
  - automations, plus a 30-day runs ledger.
- **Runs never double:** automation jobs and board cards carry `runs_on`.
  Only that device schedules, dispatches, reclaims or resumes them. Claiming
  a card moves it to the claiming device. Scheduled runs carry an
  idempotency key (job plus due slot), checked against the synced runs
  ledger.
- **TLS:** a self-signed farm is pinned to the fingerprint the user
  confirmed. The pin is checked inside the TLS handshake, before the API key
  is sent. Without a pin, normal CA and hostname verification applies.
- **Leaving:** *Disconnect* keeps everything. Signing in again as the same
  user resumes; a different user or farm re-adopts from scratch.

Not synced yet: card attachments (binary files) and Qdrant/Obsidian
contents (vector indexes are rebuilt per side).

## Packaging

```
python packaging/build_catalogs.py --out build/catalogs
python packaging/license_inventory.py --out build/licenses   # fails on copyleft/unknown
pyinstaller packaging/sidecar.spec                          # -> dist/sidecar/llama-farm
# companion repo, desktop/:
npm run stage:sidecar -- --from ../../Llama-RPC-Farm/dist/sidecar && npm run dist
```

The license inventory covers the `requirements.txt` closure plus the bundled
non-Python components. The current result:

- 120 components: 118 permissive and 2 MPL-2.0 (certifi, tqdm).
- `litellm-enterprise` is proprietary and comes only with `litellm[proxy]`.
  It is excluded from the build.

## Tests

- `tests/test_standalone*.py`: capability registry, sidecar bootstrap,
  providers, memory, Local settings, backups.
- `tests/test_catalog_cache.py`: catalog signing, rollback and offline
  fallback.
- `tests/test_sync.py` and `tests/test_sync_idempotency.py`: sync rules and
  run idempotency, in-process.
- `tests/test_vault_keychain.py` and `tests/test_packaging_standalone.py`:
  keychain, licenses, snapshots, diagnostics bundle.
- `FARM_E2E=1 pytest tests/test_sync_matrix_e2e.py`: the S1–S7 matrix
  against a real sidecar process and a real HTTPS sync endpoint (~25 s).
