"""Peer-agent token lifecycle: per-machine tokens, pairing, rotation.

Kept out of ``app.py`` so the HTTP layer does not own token policy. All
secret material stays in the vault; callers only pass machine records.

Policy: each peer gets its OWN token. The legacy farm-wide token is only
used to adopt agents paired before per-machine tokens existed, and is
rotated away by ``rotate_shared_tokens`` as soon as agents support
``/token/rotate``.
"""
import secrets

import local_node
import agent_client


def _new_agent_token():
    return secrets.token_urlsafe(32)


def _stored_token(machine):
    """This machine's own vault token (never the farm fallback)."""
    import secrets_vault as _vault
    try:
        return _vault.get_machine_agent_token(machine, allow_farm=False)
    except TypeError:
        try:
            return _vault.get_machine_agent_token(machine)
        except Exception:
            return ""
    except Exception:
        return ""


def _persist_agent_token(machine, token):
    mid = (machine or {}).get("id") or (machine or {}).get("name")
    if not mid or not token:
        return
    try:
        import secrets_vault as _vault
        _vault.set_machine_agent_token(mid, token)
    except Exception:
        pass


def _ensure_farm_agent_token():
    """Legacy farm token, retained only for adoption/migration."""
    import secrets_vault as _vault
    try:
        if not _vault.farm_agent_token_set():
            _vault.set_farm_agent_token(_new_agent_token())
        return _vault.get_farm_agent_token()
    except Exception:
        return ""


def _caps(machine, token=None, timeout=8):
    m = dict(machine)
    if token:
        m["_agent_token"] = token
    return agent_client.capabilities(m, timeout=timeout)


PAIRING_HELP = (
    "the peer agent is waiting to be paired — enter the pairing code shown "
    "on that machine (in the agent log, or the file "
    "llama-peer-agent-pairing-code.txt in its home folder)")


def _pair_error(e) -> str:
    """Map an agent /pair refusal to an actionable message, or ''."""
    msg = str(e)
    low = msg.lower()
    if "already paired" in low:
        return ("agent is already paired with a different token — enter its "
                "token in the machine editor, or reinstall it to re-pair")
    if "too many wrong pairing codes" in low:
        return ("too many wrong pairing codes — restart the peer agent to get "
                "a new code, then try again")
    if "pairing code required" in low:
        return PAIRING_HELP
    if "wrong pairing code" in low:
        return ("wrong pairing code — check the code shown on the peer "
                "(codes are single-use and expire with the pairing window)")
    if "pairing window closed" in low:
        return ("the peer agent's pairing window has closed — restart the "
                "agent and enter the new code")
    if "not allowed from this address" in low:
        return ("the peer agent only accepts pairing from another address "
                "(PEER_AGENT_PAIR_FROM)")
    return ""


def _auto_agent_token(machine, requested="", pairing_code=""):
    """Assign a unique token when a machine is added.

    Explicit token -> validate/enroll it. Existing per-machine token ->
    reuse after verification. A pre-existing farm-token-paired agent is
    adopted temporarily (the startup rotation pass replaces it). A fresh
    agent gets a brand-new unique token; the farm token is never used to
    enroll new peers.
    """
    if local_node.is_local(machine):
        return ""

    requested = (requested or "").strip()
    if requested:
        _ok, err = _ensure_agent_ready(machine, requested,
                                       pairing_code=pairing_code)
        if err:
            raise ValueError(f"peer agent rejected the token: {err}")
        return requested

    existing = _stored_token(machine)
    if existing:
        try:
            _caps(machine, existing)
            return existing
        except Exception:
            pass

    # Adopt an agent already paired with the old shared token. Do not pair
    # a fresh agent with it; rotation will replace this token.
    farm = _ensure_farm_agent_token()
    if farm:
        try:
            _caps(machine, farm)
            _persist_agent_token(machine, farm)
            return farm
        except Exception:
            pass

    tok = _new_agent_token()
    try:
        agent_client.pair(machine, tok, code=pairing_code)
        _caps(machine, tok)
    except Exception as e:
        known = _pair_error(e)
        if known:
            raise ValueError(known) from e
        raise ValueError(
            "could not auto-pair the peer agent — it may already be paired "
            "with another token; enter that token in the machine editor"
        ) from e
    _persist_agent_token(machine, tok)
    return tok


def _ensure_agent_ready(machine, token_override="", timeout=4,
                        pairing_code=""):
    """Validate a peer agent's TOKEN, pairing only with a per-machine token.

    /health is deliberately unauthenticated, so it cannot prove the token is
    right. /capabilities requires auth and is the gate here.
    Returns (capabilities_or_None, error_or_None)."""
    m = dict(machine)
    if token_override:
        m["_agent_token"] = token_override
    try:
        out = _caps(m, token_override)
        return out, None
    except Exception as first:
        if token_override:
            # An explicitly supplied token can also enroll a fresh agent.
            try:
                agent_client.pair(m, token_override, code=pairing_code)
            except Exception as pe:
                return None, (_pair_error(pe) or str(first))
            try:
                out = _caps(m, token_override)
                _persist_agent_token(machine, token_override)
                return out, None
            except Exception as e:
                return None, str(e)

    existing = _stored_token(machine)
    if existing:
        try:
            return _caps(machine, existing), None
        except Exception:
            pass

    # Legacy adoption: an agent already paired with the farm token works,
    # but a fresh agent is never enrolled with the shared token.
    farm = _ensure_farm_agent_token()
    if farm:
        try:
            out = _caps(machine, farm)
            _persist_agent_token(machine, farm)
            return out, None
        except Exception:
            pass

    tok = _new_agent_token()
    try:
        agent_client.pair(machine, tok, code=pairing_code)
        out = _caps(machine, tok)
        _persist_agent_token(machine, tok)
        return out, None
    except Exception as e:
        return None, (_pair_error(e) or str(e))


def _agent_guard(machine):
    """Fail fast with an actionable error when a new (non-local) machine's
    peer agent is unreachable. Agent-only: there is no shell preflight."""
    try:
        if local_node.is_local(machine):
            return None
    except Exception:
        pass
    ok, err = _ensure_agent_ready(machine)
    return None if ok else f"peer agent unreachable: {err}"


def migrate_missing_agent_tokens():
    """Copy the legacy farm token into machines that lack their own entry.

    This is a compatibility bridge for installs created before per-machine
    tokens. It keeps them reachable until rotate_shared_tokens runs.
    """
    import secrets_vault as _vault
    import config_loader as cfg
    farm = _vault.get_farm_agent_token()
    if not farm:
        return []
    adopted = []
    for machine in cfg.machines.all():
        try:
            if local_node.is_local(machine):
                continue
            if _vault.machine_agent_token_stored(machine):
                continue
            mid = machine.get("id") or machine.get("name")
            if mid:
                _vault.set_machine_agent_token(mid, farm)
                adopted.append(machine.get("name") or mid)
        except Exception:
            pass
    return adopted


def rotate_machine_token(machine, old_token=None):
    """Rotate one peer to a new unique token; returns a status dict.

    The vault is updated first so a lost response cannot lose the new
    credential; if neither the new token nor the old token works, restore
    the old value.
    """
    import secrets_vault as _vault
    mid = (machine or {}).get("id") or (machine or {}).get("name")
    old = old_token or _stored_token(machine)
    if not old:
        old = _vault.get_machine_agent_token(machine, allow_farm=True)
    if not mid or not old:
        raise ValueError("no existing agent token to rotate")
    new = _new_agent_token()
    _vault.set_machine_agent_token(mid, new)
    try:
        agent_client.rotate_token(machine, old, new)
        _caps(machine, new)
        return {"machine": machine.get("name") or mid, "ok": True}
    except Exception as e:
        # The agent may have persisted the new token before the response
        # was lost. Keep it if it authenticates.
        try:
            _caps(machine, new)
            return {"machine": machine.get("name") or mid, "ok": True}
        except Exception:
            _vault.set_machine_agent_token(mid, old)
            raise ValueError(f"token rotation failed: {e}") from e


def rotate_shared_tokens():
    """Replace every legacy farm token with a unique per-machine token.

    Best-effort: old agents without /token/rotate are left on the shared
    token and reported. Safe to run repeatedly; only shared entries rotate.
    """
    import secrets_vault as _vault
    import config_loader as cfg
    farm = _vault.get_farm_agent_token()
    if not farm:
        return {"rotated": [], "skipped": [], "failed": []}
    rotated, skipped, failed = [], [], []
    for machine in cfg.machines.all():
        name = machine.get("name") or machine.get("id")
        try:
            if local_node.is_local(machine):
                skipped.append({"machine": name, "reason": "local master"})
                continue
            stored = _vault.get_machine_agent_token(
                machine, allow_farm=False)
            if stored != farm:
                skipped.append({"machine": name, "reason": "unique token"})
                continue
            rotate_machine_token(machine, old_token=farm)
            rotated.append(name)
        except Exception as e:
            failed.append({"machine": name, "error": str(e)})
    return {"rotated": rotated, "skipped": skipped, "failed": failed}


# Last reconcile result per machine, for the machines API to surface.
_PEER_STATE = {}


def peer_token_states():
    """Last reconcile result per machine: {name: {state, detail, at}}."""
    return {k: dict(v) for k, v in _PEER_STATE.items()}


def _is_auth_error(exc):
    msg = str(exc).lower()
    return any(s in msg for s in (
        "http 401", "http 403", "401", "403", "unauthorized", "forbidden",
        "invalid token", "bad token", "token is not configured"))


def _sidecar_tokens():
    """Read AGENT_TOKEN_<NAME> values from every on-disk swap sidecar.

    Returns {} when none are found, in which case drift detection is skipped
    (callers still heal on add/remove/re-pair via apply_swap_config)."""
    import glob
    import os
    out = {}
    root = os.path.expanduser("~/.config/llama-swap")
    try:
        paths = glob.glob(os.path.join(root, "**", "swap-secrets.env"),
                          recursive=True)
    except Exception:
        paths = []
    for p in paths:
        try:
            with open(p, "r", encoding="utf-8") as f:
                for ln in f:
                    ln = ln.strip()
                    if not ln.startswith("export ") or "=" not in ln:
                        continue
                    k, v = ln[len("export "):].split("=", 1)
                    out[k.strip()] = v.strip().strip('"').strip("'")
        except OSError:
            continue
    return out


def _try_caps(machine, token, timeout):
    try:
        _caps(machine, token, timeout=timeout)
        return True
    except Exception:
        return False


def reconcile_peer_secrets(push=True, timeout=6, verify=True):
    """Self-heal peer agent credentials after add/remove/re-pair/reinstall.

    The launch scripts read tokens from the swap sidecar, NOT the vault, so a
    sidecar left stale by a change made while the daemon was down later shows
    up as a 401 and a model that "exited prematurely". This compares each
    peer's vault token to the on-disk sidecar and re-pushes from the vault
    when they diverge, then (optionally) validates the token against the
    auth-required /capabilities endpoint, recording a state for the UI:

    ok | adopted | stale | unpaired | unreachable | local | remote

    Returns {name: state}; also cached for peer_token_states(). Safe and
    idempotent: push_scripts skips byte-identical writes, so a consistent
    farm produces no file churn and no llama-swap reload.
    """
    import time as _time
    import config_loader as cfg
    import agent_client
    import local_node
    import swap_manager

    global _PEER_STATE

    try:
        sidecar = _sidecar_tokens()
    except Exception:
        sidecar = {}
    states, detail, needs_push = {}, {}, False
    for m in cfg.machines.all():
        name = m.get("name") or m.get("id") or "?"
        try:
            if local_node.is_local(m):
                states[name] = "local"
                continue
        except Exception:
            pass
        try:
            uses_agent = agent_client.should_use_agent(m)
        except Exception:
            uses_agent = False
        if not uses_agent:
            states[name] = "remote"
            continue

        tok = _stored_token(m)
        if not tok:
            states[name] = "unpaired"
            continue

        # The launch script reads the sidecar, not the vault. Heal drift.
        try:
            var = swap_manager._agent_token_var(m.get("name") or name)
        except Exception:
            var = ""
        if var and sidecar and sidecar.get(var) != tok:
            needs_push = True
            detail[name] = "sidecar out of sync with vault"

        if not verify:
            states[name] = "ok"
            continue
        try:
            _caps(m, tok, timeout=timeout)
            states[name] = "ok"
            continue
        except Exception as e:
            if not _is_auth_error(e):
                states[name] = "unreachable"
                detail[name] = str(e)
                continue
        # Token rejected: adopt the legacy farm token if it still works.
        farm = _ensure_farm_agent_token()
        if farm and farm != tok and _try_caps(m, farm, timeout):
            _persist_agent_token(m, farm)
            if var:
                sidecar[var] = farm
            states[name] = "adopted"
            needs_push = True
            detail[name] = "legacy farm token adopted"
            continue
        states[name] = "stale"
        detail[name] = "agent rejected the stored token; re-pair needed"

    _PEER_STATE = {
        k: {"state": v, "detail": detail.get(k, ""), "at": _time.time()}
        for k, v in states.items()
    }

    if push and needs_push:
        try:
            swap_manager.push_scripts()
        except Exception:
            pass
    return states
