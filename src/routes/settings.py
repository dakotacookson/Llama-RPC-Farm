"""Farm settings (comment-preserving) and engine switch orchestration."""
import os
import re
import sys
import tempfile

import pydantic
from fastapi import APIRouter, HTTPException, Request

import access
import config_loader as cfg
import engine_registry
import settings_store
import swap_manager
from settings_store import (_dump_settings_yaml_preserving,
                            _load_settings_yaml_preserving)

router = APIRouter()


# ---------------- app settings ----------------

# ---------------- settings.yaml persister (comment-preserving) --------------
# B9c (DEC-14): the round-trip pair lives in settings_persister.py so
# writers can persist settings.yaml through the SAME comment-preserving
# persister instead of plain yaml.safe_dump.


# settings.yaml blocks that hold identities, grants or secrets: never in a GET /api/settings answer
_PRIVATE_SETTINGS = frozenset({"access_keys", "access_groups", "sso", "views", "admin_ips",
                               "admins_unrestricted", "skills_token_secret"})
_SECRET_NAME = re.compile(r"(secret|password|passwd|_token|api_key|apikey|private_key)$", re.I)

@router.get("/api/settings")
async def get_settings():
    import yaml
    defaults = {"model_dir": "store://llm-models",
                "llama_bin": "~/llama.cpp/build/bin",
                "theme_family": "nord", "theme_mode": "dark",
                "model_sync": {"enabled": False, "default_dir": ""},
                "storage_mode": "shared"}
    if os.path.exists(settings_store.SETTINGS_FILE):
        with open(settings_store.SETTINGS_FILE, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        defaults.update(data)
    defaults["addons_plain_http"] = bool(defaults.get("addons_plain_http", True))
    defaults["performance_mode"] = bool(defaults.get("performance_mode", False))
    defaults["skills_dir"] = str(defaults.get("skills_dir") or "").strip()
    try:
        from farm_addons import config as _addons_cfg
        defaults["skills_dir_effective"] = _addons_cfg.skills_store_dir()
    except Exception:
        defaults["skills_dir_effective"] = ""
    if not defaults.get("storage_mode"):
        _ms = defaults.get("model_sync") or {}
        defaults["storage_mode"] = (
            "sync" if isinstance(_ms, dict) and _ms.get("enabled")
            else "shared")
    # engine schema (ARD §2): inject engine defaults so the frontend never
    # None-checks. A typo in settings.yaml (bad engine) must NOT fall back
    # silently — ValueError -> 400 with the valid values in the detail.
    try:
        engine_registry.cfg.inject_engine_defaults(defaults)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    # Identity-scoped settings: theme state is PER-KEY (access_keys ui:
    # block); engine/model_dir stay farm-wide and are admin-console
    # material. Scoped (non-admin) callers get their ui overlay + no
    # topology write surface (POST refuses engine from them).
    _key_ui = {}
    try:
        rec = access.current_key_record()
        if rec and isinstance(rec.get("ui"), dict):
            _key_ui = rec["ui"]
    except Exception:
        _key_ui = {}
    if _key_ui:
        defaults.update({k: v for k, v in _key_ui.items()
                         if k in ("theme_family", "theme_mode",
                                  "ribbon_mode", "ribbon_random")})
    # Identity and secrets never leave through this endpoint, for ANY caller: every signed-in key can read
    # it, and it once returned the whole access_keys table (every key in full, the admin's included) and
    # the skills-link signing secret. Keys, groups and single sign-on have their own admin-only routes.
    for _k in list(defaults):
        if _k in _PRIVATE_SETTINGS or (_SECRET_NAME.search(_k) and not _k.endswith("_set")):
            defaults.pop(_k, None)
    # never leak the raw token to the browser — expose only set-state.
    # Source of truth is the encrypted vault (.env); legacy YAML read for compat.
    token = str(defaults.pop("hf_token", "") or "")
    try:
        import secrets_vault as _vault
        defaults["hf_token_set"] = _vault.hf_token_set() or bool(token.strip())
        defaults["farm_agent_token_set"] = _vault.farm_agent_token_set()
        defaults["ollama_api_key_set"] = _vault.ollama_api_key_set()
    except Exception:
        defaults["hf_token_set"] = bool(token.strip())
        defaults["farm_agent_token_set"] = False
        defaults["ollama_api_key_set"] = False
    _oc = defaults.get("ollama_models")
    defaults["ollama_models"] = [str(x)[:160] for x in (_oc or [])
                                 if str(x).strip()][:200] \
        if isinstance(_oc, list) else []
    try:
        defaults["ollama_concurrency"] = max(
            1, min(64, int(defaults.get("ollama_concurrency") or 3)))
    except (TypeError, ValueError):
        defaults["ollama_concurrency"] = 3
    # UI field manifest (AUDIT-T6 §1.5, DEC-02) — the complete
    # engine-owned inventory the frontend renders from. The legacy
    # ui_hints view rides along DEPRECATED (its last JS consumer is the
    # flag-presets reader; Card 15 retires the key): ui_manifest() is
    # now the contract, app.js reads appSettings.ui_manifest.
    engine_adapter = engine_registry.get_engine(defaults)
    defaults["ui_manifest"] = engine_adapter.ui_manifest()
    # deprecated shim (retires with the ui_hints key in Card 15): derived
    # from the same manifest so the two views cannot drift
    defaults["ui_hints"] = engine_adapter.ui_hints()
    return defaults


class AppSettingsIn(pydantic.BaseModel):
    model_dir: str = "store://llm-models"
    llama_bin: str = "~/llama.cpp/build/bin"
    theme_family: str = "nord"
    theme_mode: str = "dark"
    ribbon_mode: str | None = None
    ribbon_random: bool | None = None
    hf_token: str | None = None  # only a non-empty value updates the stored token
    clear_hf_token: bool = False
    engine: str | None = None  # llama_cpp — None leaves the stored value
    # Opt-in model replication (farm-wide). Flat in the API, nested in YAML:
    # model_sync: {enabled, default_dir}
    model_sync_enabled: bool | None = None
    model_sync_default_dir: str | None = None
    storage_mode: str | None = None   # shared | sync
    addons_plain_http: bool | None = None  # admin: plain LAN addon listener
    performance_mode: bool | None = None   # admin: llama.cpp debug logging off (perf_mode)
    skills_dir: str | None = None     # central skills store (empty = default .skills)


async def _restart_everything_for_engine(new_engine: str):
    """Engine changed: restart llama-swap (engine-qualified config), kill all
    model servers, and restart this web app so every reader picks up the new
    engine. Same detached-restart machinery as POST /api/restart."""
    import subprocess as _sp
    import shlex as _shlex
    app_path = os.path.abspath(__file__)
    project_root = os.path.dirname(os.path.dirname(app_path))
    py = sys.executable
    # llama-swap settings: engine-qualified config path per DEC-03
    try:
        s = swap_manager.load_settings()
    except Exception:
        s = {}
    sw_port = s.get("listen_port") or 8080
    raw_cfg = s.get("config_path") or "~/.config/llama-swap/config.yaml"
    raw_cfg = os.path.expanduser(raw_cfg)
    cfg_engine = new_engine
    try:
        eff, _ = swap_manager.engine_swap_config_path(cfg_engine, raw_cfg)
    except Exception:
        eff = raw_cfg
    log = os.path.join(tempfile.gettempdir(), "llama-web.log")
    if os.name == "nt":
        ps = (
            "Start-Sleep 1; "
            "Get-Process llama-swap,llama-server -ErrorAction SilentlyContinue | Stop-Process -Force; "
            "$c = Get-NetTCPConnection -LocalPort 8199 -State Listen -ErrorAction SilentlyContinue; "
            "if ($c) { Stop-Process -Id $c.OwningProcess -Force -ErrorAction SilentlyContinue }; "
            "Start-Sleep 1; "
            f"Start-Process -FilePath '{py}' -ArgumentList '\"{app_path}\"' "
            f"-WindowStyle Hidden -RedirectStandardOutput '{log}' -RedirectStandardError '{log}.err'"
        )
        _sp.Popen(["powershell", "-NoProfile", "-Command", ps],
                  start_new_session=True, close_fds=True)
    else:
        q = _shlex.quote
        # 1) Re-provision the daemon the SAME way the app does it: swap_manager
        #    .launch() regenerates the engine-qualified config, rewrites the
        #    systemd unit's ExecStart, and restarts it — beating the unit's
        #    Restart=always properly instead
        #    of racing it with pkill+setsid (which lost the race: systemd
        #    resurrected the OLD-config daemon within 5s).
        # stop FIRST so the old daemon frees the configured port (the
        # launch path rolls to 8081+ when the port is still held by the
        # dying daemon — persisting the wrong port into swap.yaml)
        try:
            swap_manager.stop()
            import time as _tm
            _tm.sleep(2)
        except Exception as e:
            print(f"[engine-flip] swap stop failed: {e}", file=sys.stderr)
        # restore the configured port if a previous flip rolled it
        try:
            st = swap_manager.load_settings()
            st["listen_port"] = 8080
        except Exception:
            pass
        try:
            swap_manager.launch(None, 8080, None, None)
        except Exception as e:
            print(f"[engine-flip] swap relaunch failed: {e}", file=sys.stderr)
        # 2) Kill the old engine's model servers (they serve stale configs).
        # 3) Restart this web app detached so every reader picks up the new
        #    engine (same machinery as POST /api/restart).
        cmd = (
            "sleep 1; "
            "pkill llama-server 2>/dev/null || true; "
            "(fuser -k 8199/tcp > /dev/null 2>&1 || true); "
            "sleep 1; "
            f"setsid -f {q(py)} {q(app_path)} > {q(log)} 2>&1 "
            f"|| nohup {q(py)} {q(app_path)} > {q(log)} 2>&1 &"
        )
        _sp.Popen(["/bin/bash", "-c", cmd], start_new_session=True, close_fds=True)
    return {
        "status": "restarting",
        "message": f"Engine switched to {new_engine} — restarting llama-swap "
                   f"(config: {eff}) and the web app (~3s at http://127.0.0.1:8199)",
    }


class ThemeIn(pydantic.BaseModel):
    theme_family: str = "nord"
    theme_mode: str = "dark"


@router.post("/api/settings/theme")
async def save_theme(t: ThemeIn, r: Request):
    """Small theme-only write path for terminal clients.

    POST /api/settings carries the full AppSettingsIn schema; a TUI should
    not have to send engine/model_dir fields just to change colors. This
    endpoint updates only the per-key UI theme (or farm theme for admins).
    """
    family = str(t.theme_family or "").strip()[:80]
    mode = str(t.theme_mode or "dark").strip().lower()
    if not family:
        raise HTTPException(400, "theme_family is required")
    if mode not in ("dark", "light"):
        raise HTTPException(400, "theme_mode must be dark or light")
    control = (access.gate_open() and access.view_allow() is None) \
        or access.is_admin(None)
    key_name = access.key_display_name()
    with settings_store.SETTINGS_LOCK:  # one writer at a time (load..dump)
        current = _load_settings_yaml_preserving(settings_store.SETTINGS_FILE)
        if not control and key_name:
            keys = current.get(access.KEYS_SETTINGS_KEY)
            if not isinstance(keys, dict):
                keys = {}
            for _t, ent in keys.items():
                if isinstance(ent, dict) and ent.get("name") == key_name:
                    ui = ent.get("ui") or {}
                    ui["theme_family"] = family
                    ui["theme_mode"] = mode
                    ent["ui"] = ui
                    break
            current[access.KEYS_SETTINGS_KEY] = keys
        else:
            current["theme_family"] = family
            current["theme_mode"] = mode
        _dump_settings_yaml_preserving(current, settings_store.SETTINGS_FILE)
    try:
        import assistant_events
        assistant_events.publish(
            assistant_events.owner_for_request(r),
            {"type": "theme", "client_id": assistant_events.client_id(r)})
    except Exception:
        pass
    return {"ok": True, "theme_family": family, "theme_mode": mode}


@router.post("/api/settings")
async def save_settings(s: AppSettingsIn, r: Request):
    # Identity split: THEMES are per-key (any identity sets their own
    # ui); ENGINE/model_dir/llama_bin/hf_token are farm-wide state — only
    # trusted console or an ADMIN key may write those. A scoped non-admin
    # POST carrying engine/etc. is refused 404-shaped.
    _control_identity = (access.gate_open() and access.view_allow() is None) \
        or access.is_admin(None)
    _key_name_for_ui = access.key_display_name()
    if not _control_identity and (
            "model_dir" in s.model_fields_set
            or "llama_bin" in s.model_fields_set
            or s.engine is not None
            or s.hf_token or s.clear_hf_token
            or s.model_sync_enabled is not None
            or s.model_sync_default_dir is not None
            or s.storage_mode is not None
            or s.addons_plain_http is not None
            or s.performance_mode is not None
            or s.skills_dir is not None):
        raise HTTPException(404, "not found")
    # merge over the CURRENT FILE so unknown/future keys survive the write;
    # loaded via the comment-preserving persister (B9c) — a plain
    # yaml.safe_load here is what stripped every comment on theme switches
    with settings_store.SETTINGS_LOCK:  # one writer at a time (load..dump)
        current = _load_settings_yaml_preserving(settings_store.SETTINGS_FILE)
        engine_changed = False
        update = s.model_dump()
        if not _control_identity:
            update.pop("model_dir", None)
            update.pop("llama_bin", None)
        theme_event = any(update.get(k) is not None for k in
                          ("theme_family", "theme_mode", "ribbon_mode",
                           "ribbon_random"))
        ms_enabled = update.pop("model_sync_enabled", None)
        ms_dir = update.pop("model_sync_default_dir", None)
        storage_mode = update.pop("storage_mode", None)
        tok = (update.pop("hf_token", None) or "").strip()
        clear_tok = update.pop("clear_hf_token", False)
        engine = update.pop("engine", None)
        skills_dir = update.pop("skills_dir", None)
        plain_http = update.pop("addons_plain_http", None)
        perf_mode_new = update.pop("performance_mode", None)
        perf_mode_changed = False
        perf_push = None
        # per-key UI state: scoped identities write theme and background
        # choices into THEIR access_keys ui: block instead of the shared
        # file — farm-wide state untouched.
        _ui_fields = ("theme_family", "theme_mode", "ribbon_mode", "ribbon_random")
        if not _control_identity and _key_name_for_ui and \
                any(update.get(k) is not None for k in _ui_fields):
            _want = {k: update[k] for k in _ui_fields
                     if update.get(k) is not None}
            _keys = current.get(access.KEYS_SETTINGS_KEY)
            if not isinstance(_keys, dict):
                _keys = {}
            for _t, _e in _keys.items():
                if isinstance(_e, dict) and _e.get("name") == _key_name_for_ui:
                    ui = _e.get("ui") or {}
                    ui.update(_want)
                    _e["ui"] = ui
                    break
            current[access.KEYS_SETTINGS_KEY] = _keys
            for _k in _ui_fields:
                update.pop(_k, None)
        # optional fields: absent means "leave the stored value alone"
        for _k in ("ribbon_mode", "ribbon_random"):
            if update.get(_k) is None:
                update.pop(_k, None)
        current.update(update)
        if plain_http is not None:
            current["addons_plain_http"] = bool(plain_http)
        if perf_mode_new is not None:
            perf_mode_changed = bool(perf_mode_new) != bool(current.get("performance_mode", False))
            current["performance_mode"] = bool(perf_mode_new)
        if skills_dir is not None:
            sd = str(skills_dir).strip()
            if sd:
                current["skills_dir"] = sd
            else:
                current.pop("skills_dir", None)
        if storage_mode is None and ms_enabled is not None:
            storage_mode = "sync" if ms_enabled else "shared"
        if storage_mode is not None:
            storage_mode = str(storage_mode).strip().lower()
            if storage_mode not in ("shared", "sync"):
                raise HTTPException(400, "storage_mode must be shared or sync")
            current["storage_mode"] = storage_mode
        if ms_enabled is not None or ms_dir is not None or storage_mode is not None:
            ms = current.get("model_sync")
            if not isinstance(ms, dict):
                ms = {}
            if storage_mode is not None:
                ms["enabled"] = storage_mode == "sync"
            elif ms_enabled is not None:
                ms["enabled"] = bool(ms_enabled)
            if ms_dir is not None:
                ms["default_dir"] = str(ms_dir).strip()
            current["model_sync"] = ms
        if engine is not None:
            # enum check with the valid values in the message (never a silent
            # fallback — ARD §2); ValueError -> 400
            try:
                cfg.validate_engine(engine, where="POST /api/settings")
            except ValueError as e:
                raise HTTPException(400, str(e)) from None
            engine_changed = engine != (current.get("engine") or cfg.DEFAULT_ENGINE)
            current["engine"] = engine
        # normalize the merged settings (injects defaults for missing keys) so
        # the file on disk always round-trips through the same schema the
        # loader enforces; failure -> 400, file left untouched
        try:
            cfg.inject_engine_defaults(current)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        # never persist raw token in YAML — source of truth is the encrypted
        # vault (.env), legacy YAML token ignored/removed
        current.pop("hf_token", None)
        import secrets_vault as _vault
        if clear_tok:
            _vault.set_hf_token("")
        elif tok:
            _vault.set_hf_token(tok)
        # don't echo the raw token back; write via the comment-preserving
        # persister (B9c) so unrelated keys, key order, and all comments
        # survive — never a wholesale rewrite from the request dict
        # DEC-15: the _engine_save_warnings channel is retired with the
        # cross-engine save-path translation (DEC-09) — no warning groups
        # remain. Keep the scrub-pop one release long: a pre-DEC-15 build
        # may have persisted the key into settings.yaml, and the persister
        # rewrites the whole file from this dict, so dropping it here
        # scrubs the stale copy from disk.
        current.pop("_engine_save_warnings", None)
        _dump_settings_yaml_preserving(current, settings_store.SETTINGS_FILE)
    if perf_mode_changed:
        # Every generated start script bakes GGML_SCHED_DEBUG/GGML_RPC_DEBUG
        # in; re-render and re-push all of them so the new mode is on disk
        # for the next model load (same push path as a config edit).
        try:
            import swap_apply
            perf_push = await swap_apply.apply_swap_config(reason="performance_mode")
        except Exception as exc:
            perf_push = {"pushed": False}
            print(f"[perf-mode] swap push after settings save failed: {exc}")
    if "addons_plain_http" in s.model_fields_set:
        try:
            from farm_addons import plain_http as _plain
            await _plain.restart()
        except Exception as exc:
            print(f"[farm-addons-http] restart after settings save failed: {exc}")
    if str(current.get("storage_mode") or "shared").lower() == "sync":
        # Turning sync on is an explicit request to fill the gaps now.
        try:
            import model_sync
            model_sync.start_job(None)
        except Exception as exc:
            print(f"[model-sync] start after settings save failed: {exc}")
    out = dict(current)
    out.pop("hf_token", None)  # response-only: never echoed
    out["hf_token_set"] = _vault.hf_token_set()
    out["farm_agent_token_set"] = _vault.farm_agent_token_set()
    out["ollama_api_key_set"] = _vault.ollama_api_key_set()
    if perf_push is not None:
        out["performance_push"] = {
            "pushed": bool(perf_push.get("pushed")),
            "models": len(perf_push.get("models") or []),
            "error": "" if perf_push.get("pushed")
                     else "script push failed; see server log",
            "warnings": list(perf_push.get("warnings") or [])[:20]}
    if theme_event:
        import assistant_events
        assistant_events.publish(
            assistant_events.owner_for_request(r),
            {"type": "theme",
             "client_id": assistant_events.client_id(r)})
    if engine_changed:
        # Engine flip: the running daemons still serve the OLD engine's
        # configs/scripts. Full restart (same as /api/restart) — but the
        # app process restarting itself re-reads settings.yaml on boot,
        # so the new engine takes effect everywhere in one shot.
        resp = await _restart_everything_for_engine(engine)
        # keep the settings echo (engine/hf_token_set) in the
        # same response — the client renders the saved state AND the
        # restart notice; a bare {"status": "restarting"} lost the
        # normalized settings the caller just saved.
        merged = dict(out)
        merged.update(resp)
        return merged
    return out
