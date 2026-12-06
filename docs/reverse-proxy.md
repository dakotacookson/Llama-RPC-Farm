# Reverse proxy / public access

The farm UI (`:8199`) and gateway (`:8090`) are HTTP services. If they must
be reachable outside a trusted LAN, terminate TLS at nginx (or another
proxy) and keep the raw ports private.

## Required app environment

```bash
FARM_TRUSTED_PROXIES=127.0.0.1   # proxy peer allowed to set forwarded headers
FARM_REQUIRE_AUTH=1              # legacy; strict auth is automatic once any key exists
FARM_GATEWAY_REQUIRE_KEYS=1      # :8090 refuses keyless non-console callers
FARM_COOKIE_SECURE=1             # login cookie Secure even if proto is unclear
```

The UI/API on `:8199` is default-deny as soon as any access key exists, so a
proxy on the same host can no longer make a request "trusted" — but keep
`FARM_TRUSTED_PROXIES` so the real client IP is used for identity, logging,
and per-key visibility. `FARM_GATEWAY_REQUIRE_KEYS` remains the meaningful
control for the `:8090` gateway.

## nginx

A complete sample is in `deploy/nginx/llama-rpc-farm.conf`.

Key rules:

- `proxy_set_header Host $host` (or `X-Forwarded-Host $host`): the farm
  refuses cookie-authenticated writes and WebSockets whose `Origin` does not
  match the forwarded host (cross-site request protection)
- `proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for`
- `proxy_set_header X-Forwarded-Proto $scheme`
- `proxy_buffering off` for the gateway (SSE / long generations)
- `proxy_read_timeout 7200` or higher
- TLS 1.2/1.3 + HSTS

## What is safe to expose

| Port | Exposure |
|---|---|
| `443` (UI/gateway via nginx) | yes, with access keys + login |
| `8199` raw | no |
| `8090` raw | no |
| `8080` raw llama-swap | never — loopback on a local swap host; LAN clients use `:8090` |
| `8198` raw agent HTTP | no — use agent HTTPS/mTLS (`8197`) or VPN |
| `5399` RPC mTLS tunnel | optional, per peer; prefer WireGuard |
| `50052`, `51000–51499` raw RPC | never |
| `52000–52499` remote-local proxy | never |

The peer agent now supports an HTTPS/mTLS listener on `8197` once certs are
installed. The farm switches a machine to HTTPS automatically when RPC
security is enabled; after the agent restarts, its legacy HTTP listener binds
loopback only. Firewall `8198` from untrusted networks.

## First login

Create the first admin account from the local console (loopback/VPN) on a
fresh install — the bootstrap window stays open until any access key exists.
After that the UI/API is default-deny and every request (loopback included)
requires a login or access key.

## RPC

Do not forward raw RPC. Enable `rpc_security: mtls` (Settings → RPC security),
then forward only each peer's TCP `5399` if you insist on TCP exposure. Better:
use WireGuard/Tailscale and forward the VPN port only.
