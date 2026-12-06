# Secure RPC transport (optional mTLS)

llama.cpp RPC has no authentication and no TLS. The farm cannot fix that
inside llama.cpp, so it offers an optional **mutual-TLS TCP wrapper** around
the existing RPC streams.

Off by default:

```yaml
# config/settings.yaml
rpc_security: off      # off | mtls
```

## What changes — and what does not

Unchanged:

- RPC port allocation and hashing
- per-model / per-peer port numbers
- `rpc.state.<port>` device records
- `--rpc` order and `RPC<N>` numbering
- start/stop scripts, `cmdStop`, reaper, co-serve behavior

Changed only when `rpc_security: mtls`:

| Side | Listener | Target |
|---|---|---|
| Peer agent | `0.0.0.0:5399` (one mTLS tunnel, client cert required) | `127.0.0.1:<requested rpc port>` |
| Peer agent API | `0.0.0.0:8197` HTTPS/mTLS (same certs) | agent API |
| Master app | `127.0.0.1:<existing rpc port>` | `<peer-ip>:5399` (mTLS client cert) |

`--rpc` keeps the **same port number** and switches the host from the peer
IP to `127.0.0.1`:

```text
before: --rpc "10.0.0.53:51203"
mtls:   --rpc "127.0.0.1:51203"
```

The master proxy sends the target RPC port inside the TLS connection; the
peer tunnel routes only to `50052`, `51000–51499`, or `52000–52499`.

**Only one port per peer needs forwarding: TCP 5399.** Dynamic per-model
RPC ports are never exposed: with mTLS on, the agent starts `ggml-rpc-server`
with `-H 127.0.0.1`, and a server that was started on `0.0.0.0` before the
switch is restarted on loopback at its next `/rpc/ensure`.

Remote-local models (llama-server running natively on a peer) use the same
tunnel when llama-swap runs on the master: the agent binds llama-server to
`127.0.0.1:<52000–52499 port>` and llama-swap proxies to the master's
`127.0.0.1:<port>`, which the master forwards through 5399. Older agents that
ignore the `secure` flag still bind `0.0.0.0` but are reached through the
tunnel; update them to close the LAN port.

## Enable / disable

UI: **Settings → RPC security**.

API:

```bash
curl -X POST http://127.0.0.1:8199/api/rpc/security/enable \
  -H 'Content-Type: application/json' -d '{"reload": true}'
curl http://127.0.0.1:8199/api/rpc/security/status
curl -X POST http://127.0.0.1:8199/api/rpc/security/disable \
  -H 'Content-Type: application/json' -d '{"reload": true}'
```

Enabling requires every configured peer to be online **and running an agent
build that includes the `/tls/*` endpoints** (agent 2.0.51+ / the current
rolling build). The farm generates a CA, a master client cert, and one
server cert per peer, then installs the peer cert through the agent's typed
`/tls/install` endpoint. If any peer fails, security stays **off**. Update
old agents from the Machines page first.

After enabling/disabling, llama-swap reloads and models must restart to pick
up the new `--rpc` targets. Stop/Launch the model (or restart the farm) if a
currently loaded model was started before the change.

Enabling also installs the same certs on the peer agent and starts its
HTTPS/mTLS listener on `8197`; the farm then talks to that agent over HTTPS.
Restart each agent once after enabling so its legacy HTTP `8198` listener
binds loopback only.

## Security properties

- RPC streams are encrypted with TLS 1.2+.
- The peer requires a client certificate signed by the farm CA.
- The master requires a server certificate signed by the same CA.
- Certificates and keys are written `0600`.
- Hostname verification is disabled because peer IPs can drift; identity is
  the CA + client certificate. On an IP heal the farm reissues/installs the
  peer cert for the new address before retrying HTTPS; a MAC-only change
  updates the stored MAC without touching the cert.
- This protects **RPC transport only**. Keep the UI (`:8199`), gateway
  (`:8090`), and agent (`:8198`) on a trusted LAN/VPN and use farm access
  keys. Never port-forward RPC directly.

## DHCP, IP, and MAC changes

Peer identity is the agent's persistent `agent_id`, then its real NIC MAC —
never the IP. The agent reports both (plus addresses) in `/info` and UDP
discovery. On a failed status probe the farm reconciles:

- `discovery.reconcile_machine_ips()` matches agent UDP by `agent_id` first,
  then MAC, and updates IP, MAC, and agent_id;
- `rpc_manager._sync_machine_ip()` covers the ARP/MAC path and verifies the
  new IP answers on the agent port before adopting it;
- an IP move reissues the peer cert and repushes generated swap scripts.

Duplicate IPs (two different MACs answering the same address) are an
infrastructure conflict, not something the farm can heal — assign a unique
address or DHCP reservation. Older agents that predate `agent_id` still heal
by MAC.

## Limits

- The app process must stay running to keep the master-side client proxies
  alive. If the app is down, already-running model RPC connections may keep
  working, but new connections/reloads will not.
- A peer agent restart drops its TLS listeners until the next `/rpc/ensure`
  (model load) runs.
- One TLS tunnel per peer (port 5399) carries every per-model RPC stream;
  the peer routes to the requested port after mutual authentication.
- There is an extra userspace TLS hop on both sides. Benchmark before using
  it on a bandwidth-sensitive deployment.
- WireGuard/Tailscale remains the recommended choice when possible: one VPN
  port, no per-RPC mapping, kernel-speed encryption.
