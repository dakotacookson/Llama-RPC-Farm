---
name: secrets-vault
description: The Fernet vault (.env) for HF and peer-agent tokens, web-login hashes/sessions, machine-token lifecycle, and shell-injection defenses. Load when touching token storage, permissions, generated-script secrets, secret-field redaction, or tests/test_shell_injection.py / test_script_injection.py.
area: backend/secrets
files:
  - src/secrets_vault.py
  - src/secret_fields.py
  - src/machine_tokens.py
  - scripts/set-agent-token.py
  - docs/secrets.md
  - tests/test_shell_injection.py
  - tests/test_script_injection.py
---

# Secrets vault — where sensitive values live

One git-ignored `.env` at `data_dir()` holds every sensitive value
(`src/secrets_vault.py:30-32`). Reusable secrets (HF token, per-machine agent
tokens, web-login→access-key mapping, web sessions) are Fernet-encrypted at
rest; web-login passwords are one-way PBKDF2 fingerprints. Values decrypt only
in memory at point of use and are never written back to YAML, generated scripts,
or API responses. `machine_tokens.py` owns token policy on top of the vault.

## Ownership map

| File | Owns |
|---|---|
| `src/secrets_vault.py` | `.env` read/write (`set_env_value`), Fernet encrypt/decrypt, password hash/verify, per-machine password + agent token, HF token, web logins/sessions, farm token. |
| `src/secret_fields.py` | The naming rule (`is_secret_key`, `strip_secret_keys`) for passwords/tokens at store/API/snapshot boundaries. |
| `src/machine_tokens.py` | Per-machine token assignment, pairing/adoption, `migrate_missing_agent_tokens`, `rotate_machine_token`, `rotate_shared_tokens`. |
| `scripts/set-agent-token.py` | Operator CLI to set/clear one machine's agent token via the vault. |
| `docs/secrets.md` | Human model + operations (rotate, migrate). |
| `tests/test_shell_injection.py` | Flag/IP values must be quoted in generated commands. |
| `tests/test_script_injection.py` | Password/flag values must be quoted in generated scripts. |

Single sources of truth: **`secrets_vault`** for all secret material; **`machine_tokens`**
for token lifecycle; **`secret_fields`** for which names are secret.

## Invariants & traps

- **Secrets never go in YAML, scripts, URLs, or responses.** Agent/HF tokens
  live only in `.env`; responses expose `agent_token_set` / `hf_token_set`
  booleans (`src/routes/machines.py:227-242`, `src/routes/settings.py:74-81`).
  Generated scripts source `swap-secrets.env` instead of embedding tokens
  (`src/swap_manager.py:1139`, `1180-1187`).
- **`.env` is `0600`.** `set_env_value` writes atomically then chmods
  (`src/secrets_vault.py:167-190`); generated RPC scripts chmod `0700`
  (`src/rpc_manager.py:2118`); the pushed sidecar is `0600`
  (`src/swap_manager.py:1963`, `2184`). Do not loosen any of these.
- **Do not add plaintext secrets to `.env`.** New values must go through
  `encrypt_value`/`set_env_value` with an `*_ENC` key, and be read with
  `decrypt_value`. `decrypt_value` deliberately returns legacy plaintext as-is
  (`src/secrets_vault.py:154-156`) — never rely on that for new data.
- **Vault keys are stable names.** `MACHINE_<ID>_AGENT_TOKEN_ENC` uses
  `_safe_id` (uppercase, non-alnum→`_`, `src/secrets_vault.py:60-65,242-243`);
  `LOGIN_<NAME>_{PASS,KEY,ADMIN}`, `WEB_SESSION_<sid>`, `HF_TOKEN_ENC`,
  `AGENT_TOKEN_ENC`, `FARM_SECRET_KEY`, `FARM_SALT`. Renaming a key orphans data.
- **Per-machine token beats the farm token.** `get_machine_agent_token`
  checks the machine entry first, then env overrides, then the legacy
  `AGENT_TOKEN_ENC` (`src/secrets_vault.py:255-277`). `machine_agent_token_stored`
  ignores the farm fallback on purpose (`280-296`) — use it when deciding
  whether to overwrite.
- **Rotation persists the new token before the network call.** `rotate_machine_token`
  writes the vault first, then rotates, and restores the old token only if
  neither new nor old authenticates (`src/machine_tokens.py:221-249`). This is
  intentional: a lost response must not lose the credential.
- **Password hashing is PBKDF2, not plain SHA-256.** `hash_password`
  (`src/secrets_vault.py:96`) writes `pbkdf2$<iter>$<salt>$<hash>`; legacy
  hashes still verify and upgrade on next login (`src/routes/auth.py:155-161`).
- **Quote every user-controlled string entering a shell command.**
  `shlex.quote` for flag values (`src/rpc_manager.py:1659-1660`), IPs, paths, and
  tokens. The injection tests fail on unquoted metacharacters — never weaken
  them.
- **`set-agent-token.py` is the sanctioned operator path** for a machine token
  (`scripts/set-agent-token.py:49`). It never prints the token; the farm-wide
  token is not settable there.

## Recipes

### Add a new encrypted secret

1. Add `set_/get_<name>` wrappers in `src/secrets_vault.py` using
   `encrypt_value`/`decrypt_value` and `set_env_value`/`delete_env_value`.
2. Add the env key name to `docs/secrets.md` and (if it is a field) the naming
   rule in `src/secret_fields.py`.
3. Expose only a `*_set` boolean in API responses; never echo the value.
4. Add a vault-isolated test (monkeypatch `secrets_vault.ENV_PATH`, as
   `tests/test_auth_bootstrap.py` does).

### Add a per-machine token operation

1. Put policy in `src/machine_tokens.py`, not in a route.
2. Use `_stored_token` / `_persist_agent_token`; keep the farm fallback
   (`allow_farm=True`) only for legacy adoption.
3. Wire the route in `src/routes/machines.py`; return status, not secrets.
4. Tests: `tests/test_machine_secrets.py`, `tests/test_selfservice.py`.

### Rotate / clear a token

- Per machine: `POST /api/machines/<name>/rotate-token`, or
  `.venv/bin/python scripts/set-agent-token.py <machine> [token|--clear]`.
- All legacy shared: `POST /api/machines/rotate-agent-tokens`
  (`src/machine_tokens.py:252`).
- HF: Settings UI or `secrets_vault.set_hf_token("")` to clear.

## Persistence / config / secrets

`.env` (git-ignored, `0600`) is the vault; `.env.example` is a tracked template.
YAML configs keep only non-secret fields plus `*_set` flags. `config/rpc_tls/*`
holds certificates/keys (generated; keep private). `swap-secrets.env` is
host-side generated output. Before publishing the repo, rotate/remove real
credentials and scan history per `AGENTS.md`.

## Verify

```bash
.venv/bin/python -m py_compile src/secrets_vault.py src/secret_fields.py src/machine_tokens.py scripts/set-agent-token.py
.venv/bin/python -m pytest tests/test_shell_injection.py tests/test_script_injection.py tests/test_machine_secrets.py
```

## Sync obligations

Update `docs/secrets.md`, `docs/access.md`/`docs/configuration.md` if a field is
user-visible, `farmctl` when scriptable, and the sibling public site per
`AGENTS.md`.
