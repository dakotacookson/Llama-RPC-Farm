"""FastAPI app: web UI + JSON API for Llama RPC Farm.

Run: python src/app.py  (or uvicorn app:app --port 8199)
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import atexit
import signal

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))



# Load per-install runtime.env BEFORE access/gateway modules read their
# module-level security constants. Frozen builds use the platform data dir,
# so this also covers packaged/systemd/launchd/scheduled-task installs.
from runtime_paths import load_runtime_env, data_dir
load_runtime_env()

_BOOT_START = time.time()
_BOOT_ID = str(int(_BOOT_START))
_DIAG_DIR = os.path.join(os.path.expanduser("~"), ".llama-rpc-farm")
_RLOG_PATH = os.path.join(_DIAG_DIR, "restart.log")


def _rlog(msg: str) -> None:
    try:
        os.makedirs(os.path.dirname(_RLOG_PATH), exist_ok=True)
        with open(_RLOG_PATH, "a", encoding="utf-8") as f:
            f.write("%s [pid %s] %s\n" % (
                time.strftime("%Y-%m-%dT%H:%M:%S"), os.getpid(), msg))
    except Exception:
        pass


def _parent_cmdline() -> str:
    try:
        with open("/proc/%d/cmdline" % os.getppid(), "rb") as f:
            return f.read().replace(b"\0", b" ").decode(
                "utf-8", "replace").strip()
    except Exception:
        return ""


def _boot_note() -> None:
    path = os.path.join(_DIAG_DIR, "last_boot")
    prev = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                if "=" in line:
                    k, v = line.split("=", 1)
                    prev[k.strip()] = v.strip()
    except Exception:
        prev = {}
    gap = ""
    try:
        if prev.get("start"):
            gap = " gap=%.1fs" % (_BOOT_START - float(prev["start"]))
            if _BOOT_START - float(prev["start"]) < 20:
                gap += " WARNING quick restart"
    except Exception:
        pass
    _rlog("[boot] start pid=%d ppid=%d parent=%r argv=%r cwd=%r boot=%s%s" % (
        os.getpid(), os.getppid(), _parent_cmdline(), sys.argv,
        os.getcwd(), _BOOT_ID, gap))
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write("start=%.3f\nready=0\npid=%d\nboot=%s\n" % (
                _BOOT_START, os.getpid(), _BOOT_ID))
    except Exception:
        pass


_boot_note()
atexit.register(lambda: _rlog("[exit] pid=%d uptime=%.1fs" % (
    os.getpid(), time.time() - _BOOT_START)))

# Server-side Qdrant calls re-enter the PUBLIC proxy endpoint with the
# caller's auth, so app use and external clients share one path/activity.
from local_tls import loopback_base  # after load_runtime_env(): TLS env is set

if "PYTEST_CURRENT_TEST" not in os.environ:
    os.environ.setdefault(
        "FARM_QDRANT_PROXY_URL",
        loopback_base(os.environ.get("FARM_UI_PORT")
                      or os.environ.get("LLAMA_FARM_PORT") or "8199"))

import asyncio

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

import config_loader as cfg
import features
import hf_downloader
import local_node
import reaper
import stats_history
import swap_captures
import swap_manager
import vendor_assets
from machine_tokens import _ensure_farm_agent_token

from runtime_paths import asset_dir, data_dir, ensure_runtime_layout
BASE_DIR = data_dir()
ASSET_DIR = asset_dir()
templates = Jinja2Templates(directory=os.path.join(ASSET_DIR, "ui", "templates"))
templates.env.auto_reload = True  # pick up index.html edits without a restart

app = FastAPI(title="Llama RPC Farm",
              docs_url=None, redoc_url=None, openapi_url=None)

_IMPORT_T0 = time.time()
from routes.auth import router as auth_router
from routes.sso import router as sso_router
from routes.chat import router as chat_router
from routes.flow import router as flow_router
from routes.scanning import router as scanning_router
from routes.files import router as files_router
from routes.hardware import router as hardware_router
from routes.inference import router as inference_router
from routes.launch import router as launch_router
from routes.model_sync import router as model_sync_router
from routes.onboarding import router as onboarding_router
from routes.rpc_security import router as rpc_security_router
from routes.setup import router as setup_router
from routes.machines import router as machines_router
from routes.models import router as models_router
from routes.settings import router as settings_router
from routes.install import router as install_router
from routes.tools import router as tools_router
from routes.tools_install import router as tools_install_router
from routes.views import router as views_router
from routes.hf import router as hf_router
from routes.readiness import router as readiness_router
from swap_client import _swap_api_get
from routes.swap import router as swap_router
from routes.always_loaded import router as always_loaded_router
from routes.ui_state import router as ui_state_router
from routes.addons_mcp import router as addons_mcp_router
from routes.addons_status import router as addons_status_router
from routes.host_deps import router as host_deps_router
from routes.addons_skills import router as addons_skills_router
from routes.addons_prompts import router as addons_prompts_router
from routes.addons_agents import router as addons_agents_router
from routes.addons_item_groups import router as addons_item_groups_router
from routes.agents_host import router as agents_host_router
from routes.prompts_host import router as prompts_host_router
from routes.addons_qdrant import router as addons_qdrant_router
from routes.addons_graph import router as addons_graph_router
from routes.skills_host import router as skills_host_router
from routes.terminal import router as terminal_router
_IMPORT_ASST = time.time()
from routes.assistant import router as assistant_router
from routes.assistant_board import router as assistant_board_router
try:
    _rlog("[boot] assistant route imports %.2fs" % (time.time() - _IMPORT_ASST))
except Exception:
    pass
from routes.endpoints import router as endpoints_router
from routes.addons_terminal import router as addons_terminal_router
try:
    _rlog("[boot] all route imports %.2fs" % (time.time() - _IMPORT_T0))
except Exception:
    pass
from routes.addons_plugins import router as addons_plugins_router

for _router in (flow_router, hf_router, hardware_router, files_router,
                readiness_router, swap_router, ui_state_router,
                chat_router, inference_router, scanning_router,
                install_router, tools_router, views_router,
                tools_install_router, auth_router, machines_router,
                models_router, settings_router, launch_router,
                model_sync_router, setup_router, onboarding_router,
                rpc_security_router, addons_mcp_router,
                addons_status_router, host_deps_router, addons_skills_router,
                addons_prompts_router, addons_agents_router,
                addons_item_groups_router, agents_host_router,
                prompts_host_router,
                addons_qdrant_router, addons_graph_router, skills_host_router,
                terminal_router, assistant_router, assistant_board_router,
                endpoints_router, addons_terminal_router, addons_plugins_router,
                sso_router, always_loaded_router):
    app.include_router(_router)


_GATEWAY_SERVER = None


def _port_open(port):
    try:
        import socket
        s = socket.socket()
        s.settimeout(0.3)
        try:
            return s.connect_ex(("127.0.0.1", int(port))) == 0
        finally:
            s.close()
    except Exception:
        return False


def _port_listener_pids(port):
    """Best-effort PIDs of processes LISTENing on a local TCP port."""
    port = int(port)
    if os.name == "nt":
        cmd = (
            f"(Get-NetTCPConnection -LocalPort {port} -State Listen "
            "-ErrorAction SilentlyContinue | "
            "Select-Object -ExpandProperty OwningProcess -Unique)"
        )
        try:
            out = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command",
                 cmd], capture_output=True, text=True, timeout=8)
            return sorted({int(x) for x in (out.stdout or "").split()
                           if x.strip().isdigit()})
        except Exception:
            return []
    pids = set()
    if shutil.which("lsof"):
        try:
            out = subprocess.run(
                ["lsof", "-nP", "-t", f"-iTCP:{port}", "-sTCP:LISTEN"],
                capture_output=True, text=True, timeout=8)
            pids.update(int(x) for x in (out.stdout or "").split()
                        if x.strip().isdigit())
        except Exception:
            pass
    if not pids and shutil.which("ss"):
        try:
            out = subprocess.run(["ss", "-ltnp"], capture_output=True,
                                 text=True, timeout=8)
            for line in (out.stdout or "").splitlines():
                if re.search(rf":{port}\s", line):
                    pids.update(int(m) for m in re.findall(r"pid=(\d+)", line))
        except Exception:
            pass
    if not pids and shutil.which("fuser"):
        try:
            out = subprocess.run(["fuser", "-n", "tcp", str(port)],
                                 capture_output=True, text=True, timeout=8)
            text = (out.stdout or "") + (out.stderr or "")
            pids.update(int(tok) for tok in re.split(r"\s+", text)
                        if tok.isdigit())
        except Exception:
            pass
    return sorted(pids)


def _pid_cmdline(pid):
    """Command line of a PID, or "" when unavailable."""
    pid = int(pid)
    if os.name == "nt":
        cmd = (f'(Get-CimInstance Win32_Process -Filter "ProcessId={pid}")'
               ".CommandLine")
        try:
            out = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command",
                 cmd], capture_output=True, text=True, timeout=8)
            return (out.stdout or "").strip()
        except Exception:
            return ""
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            return f.read().replace(b"\x00", b" ").decode(
                "utf-8", "replace").strip()
    except OSError:
        pass
    try:
        out = subprocess.run(["ps", "-p", str(pid), "-o", "command="],
                             capture_output=True, text=True, timeout=8)
        return (out.stdout or "").strip()
    except Exception:
        return ""


def _terminate_pid(pid):
    """SIGTERM a PID, escalating to SIGKILL after a short grace period."""
    pid = int(pid)
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                           capture_output=True, timeout=10)
        except Exception:
            pass
        return
    import signal
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return
    deadline = time.time() + 2.0
    while time.time() < deadline:
        try:
            os.kill(pid, 0)
        except OSError:
            return
        time.sleep(0.1)
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass


def _stop_gateway_units():
    """Stop known legacy gateway systemd user units (best-effort)."""
    if os.name == "nt" or not shutil.which("systemctl"):
        return
    for unit in ("swap-gateway.service", "llama-rpc-farm-gateway.service"):
        try:
            res = subprocess.run(
                ["systemctl", "--user", "stop", unit],
                capture_output=True, text=True, timeout=10)
            if res.returncode == 0:
                print(f"[gateway] stopped legacy unit {unit}")
        except Exception:
            pass


def _stop_stale_gateway(port):
    """Stop a stale standalone `swap_gateway.py` so the app can own the port.

    Only processes whose command line is recognizably this project's
    gateway are killed; an unrelated service on the port is left alone
    (and the embedded gateway stays off, exactly as before). Returns True
    once the port is free.
    """
    if not _port_open(port):
        return False
    pids = _port_listener_pids(port)
    if not pids:
        print(f"[gateway] :{port} is answering but its PID could not be "
              "identified — leaving it alone")
        return False
    stopped = False
    for pid in pids:
        cmd = _pid_cmdline(pid)
        low = (cmd or "").lower()
        if "swap_gateway.py" not in low and \
                "llama-rpc-farm-gateway" not in low:
            print(f"[gateway] :{port} held by unrelated process {pid} "
                  f"({cmd[:120] or 'unknown'}) — leaving it alone")
            continue
        print(f"[gateway] stale standalone gateway pid {pid} on :{port} — "
              "stopping it so the embedded gateway can start")
        _stop_gateway_units()
        _terminate_pid(pid)
        stopped = True
    if not stopped:
        return False
    for _ in range(25):
        if not _port_open(port):
            return True
        time.sleep(0.2)
    print(f"[gateway] :{port} still bound after stopping the stale gateway")
    return False


def start_swap_gateway():
    """Run the view/access-key gateway in-process on :8090.

    Packaged builds have no source checkout to launch src/swap_gateway.py
    as a separate service, and every client-facing path (README examples,
    UI Chat/Tests) expects :8090. Embedding it keeps one binary and makes
    the gateway lifecycle follow the app: on startup a stale standalone
    `swap_gateway.py` listener is stopped so it can never outlive the app
    and serve old code. An unrelated service on the port is untouched
    (set FARM_GATEWAY_DISABLE=1 to keep an external gateway deliberately).
    """
    global _GATEWAY_SERVER
    if _GATEWAY_SERVER is not None:
        return
    if (os.environ.get("FARM_GATEWAY_DISABLE") or "").lower() in (
            "1", "true", "yes", "on"):
        return
    # pytest spins the app up repeatedly; never bind a real port there.
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return
    try:
        port = int(os.environ.get("GATEWAY_PORT") or 8090)
    except ValueError:
        port = 8090
    if _port_open(port):
        if not _stop_stale_gateway(port):
            print(f"[gateway] :{port} already answering — using external "
                  "gateway")
            return
    if _port_open(port):
        print(f"[gateway] :{port} still answering — using external gateway")
        return
    try:
        import threading
        import uvicorn
        import swap_gateway
        cfg = uvicorn.Config(
            swap_gateway.app,
            host=(os.environ.get("GATEWAY_HOST") or "0.0.0.0"),
            port=port,
            log_level="warning",
            access_log=False,
        )
        server = uvicorn.Server(cfg)
        thread = threading.Thread(target=server.run, daemon=True,
                                  name="swap-gateway")
        thread.start()
        _GATEWAY_SERVER = server
        print(f"[gateway] embedded swap gateway listening on "
              f"{cfg.host}:{cfg.port}")
    except Exception as e:
        # A gateway failure must never take down the farm UI; clients can
        # still target llama-swap :8080 directly.
        print(f"[gateway] failed to start embedded gateway: {e}")


@app.on_event("shutdown")
def stop_swap_gateway():
    global _GATEWAY_SERVER
    if _GATEWAY_SERVER is not None:
        _GATEWAY_SERVER.should_exit = True
        _GATEWAY_SERVER = None


@app.on_event("startup")
def stop_leftover_tunes():
    """a tune's probes and trial servers outlive the app that started them (a restart, a crash): stop them"""
    import threading

    def _run():
        try:
            import tune_procs
            tune_procs.kill_all(log=lambda m: _rlog("[tune] " + m))
        except Exception as e:
            _rlog("[tune] leftover stop failed: %s" % e)
    threading.Thread(target=_run, daemon=True).start()


@app.on_event("startup")
def seed_local_master():
    """The machine running this app is the default master node."""
    _seed_t0 = time.time()
    _seed_last = [_seed_t0]

    def _seed_step(name):
        now = time.time()
        _rlog("[seed] %s %.2fs" % (name, now - _seed_last[0]))
        _seed_last[0] = now
    # Frozen/portable builds start with an empty data dir: create config/,
    # generated/, model/usage dirs and minimal defaults before anything
    # reads them. Best-effort, never blocks boot.
    ensure_runtime_layout()
    try:
        import settings_store
        import settings_persister
        settings_persister.ensure_private(settings_store.SETTINGS_FILE)
    except Exception:
        pass
    _seed_step("layout")
    # Agent tokens/passwords belong in the vault, never in machines.yaml.
    # Trigger the write boundary BEFORE any startup write so a legacy value
    # is vaulted rather than dropped by an unrelated rewrite.
    try:
        cfg.migrate_machine_secrets()
    except Exception:
        pass
    _seed_step("migrate_machine_secrets")
    # SSH-era machine logins are never used; remove them from the vault.
    try:
        import secrets_vault as _sv
        _sv.purge_legacy_machine_passwords()
    except Exception:
        pass
    _seed_step("purge_legacy_passwords")
    local_node.ensure_local_master()
    _seed_step("ensure_local_master")
    try:
        from machine_tokens import (
            _ensure_farm_agent_token, migrate_missing_agent_tokens,
        )
        _ensure_farm_agent_token()
        migrate_missing_agent_tokens()
        # Default ON: fresh installs with no legacy farm-token peers are a
        # no-op, while upgraded installs automatically replace shared tokens
        # as soon as their agents support /token/rotate. Set 0 to opt out.
        if str(os.environ.get("FARM_ROTATE_SHARED_AGENT_TOKENS")
               or "1").lower() not in ("0", "false", "no", "off"):
            import threading
            from machine_tokens import rotate_shared_tokens

            def _rotate_bg():
                time.sleep(3)
                res = rotate_shared_tokens()
                if res.get("failed"):
                    print(f"[agent-tokens] rotation failures: "
                          f"{res['failed']}")
                if res.get("rotated"):
                    try:
                        import swap_manager
                        swap_manager.push_scripts()
                    except Exception as e:
                        print(f"[agent-tokens] script refresh failed: {e}")
            threading.Thread(target=_rotate_bg, daemon=True).start()
    except Exception:
        pass
    _seed_step("agent_tokens")
    # Peer-credential self-heal. Machines are added/removed/re-paired live;
    # the launch scripts read tokens from the on-disk sidecar (not the
    # vault), so keep the two in sync and classify each agent token. A stale
    # sidecar heals when the vault itself is correct; a genuinely rejected
    # vault token is reported instead of failing later as a model that
    # "exited prematurely" (401 -> start script aborts).
    try:
        import threading as _peer_threading
        import time as _peer_time

        def _peer_heal_bg():
            _peer_time.sleep(8)
            while True:
                try:
                    from machine_tokens import reconcile_peer_secrets
                    states = reconcile_peer_secrets(push=True)
                    bad = {k: v for k, v in states.items()
                           if v in ("stale", "unpaired")}
                    if bad:
                        print(f"[peer-heal] needs attention: {bad}")
                except Exception as e:
                    print(f"[peer-heal] reconcile failed: {e}")
                try:
                    interval = float(
                        os.environ.get("FARM_PEER_HEAL_INTERVAL") or 300)
                except Exception:
                    interval = 300.0
                _peer_time.sleep(max(30.0, interval))

        _peer_threading.Thread(target=_peer_heal_bg, daemon=True).start()
    except Exception as e:
        print(f"[peer-heal] disabled: {e}")
    _seed_step("peer_heal_thread")
    start_swap_gateway()
    _seed_step("start_swap_gateway")
    # Secure RPC: start master-side mTLS client proxies for configured
    # endpoints. Off by default; when rpc_security=off this stops any
    # stale proxies. Runs before the swap reconcile so the first model
    # load already has its localhost proxy listeners.
    def _secure_rpc_refresh():
        try:
            import rpc_tls
            res = rpc_tls.refresh_local_proxies()
            if res.get("error"):
                print(f"[rpc-tls] refresh skipped: {res['error']}")
            elif res.get("enabled"):
                print(f"[rpc-tls] {len(res.get('proxies', []))} client "
                      "proxy endpoint(s)")
        except Exception as e:
            print(f"[rpc-tls] refresh skipped: {e}")
    try:
        import threading as _rpc_threading
        _rpc_threading.Thread(target=_secure_rpc_refresh, daemon=True,
                              name="rpc-tls-refresh").start()
    except Exception:
        pass
    _seed_step("secure_rpc_refresh_started")
    # DEC-17: one-time stamp of `engine` on legacy group entries (both
    # collections) so existing groups keep rendering under their engine.
    # Best-effort: a locked/read-only config dir never blocks boot.
    try:
        cfg.migrate_group_engines()
    except Exception:
        pass
    _seed_step("migrate_group_engines")
    _seed_step("pre_engine_reconcile")
    # Engine reconcile at boot: whatever engine settings.yaml names is the
    # source of truth, so the swap host's config file (per-engine, DEC-03)
    # must be regenerated from the CURRENT model configs before anyone
    # points a client at :8080 — otherwise a daemon left over from a
    # previous run keeps serving its stale entries until a manual Launch
    # All. Best-effort + backgrounded: agent/config trouble must never
    # block boot (same policy as migrate_group_engines above).
    import threading as _thr

    def _reconcile_swap():
        import swap_manager as _sm
        # access.py: background housekeeping is always trusted, so the
        # reconcile sees every model (including `private: true` ones)
        # and keeps their swap entries pushed while the HTTP gate is
        # what actually hides them from foreign viewers.
        import access as _access
        with _access.trust_current_thread():
            try:
                _sm.sync_service_unit()
                report = _sm.push_scripts()
                if report.get("error"):
                    print(f"[boot-reconcile] push failed: {report['error']}")
                    return
                # Only a daemon that is ALREADY running needs the reload; a
                # stopped one picks the fresh config up at its next launch
                # (do_stop_swap/do_start in launch()). reload_daemon_async
                # skips when a reload is already in progress.
                # Bail out when the push wrote nothing: an unchanged push on
                # every boot used to bounce llama-swap a few seconds after the
                # app came up, stopping the models (the "goes down again"
                # symptom).
                # "written" lists every target even when it was byte-identical
                # (and skipped), so it was always non-empty and every UI
                # restart still bounced llama-swap. "changed" only holds the
                # files that were really rewritten.
                if report.get("changed") and _sm.status().get("running"):
                    try:
                        from farm_addons import memory_code
                        _indexing = memory_code.is_indexing()
                    except Exception:
                        _indexing = False
                    if _indexing:
                        print("[boot-reconcile] reload skipped: code index "
                              "is running")
                    else:
                        res = _sm.reload_daemon_async()
                        if res.get("error"):
                            print(f"[boot-reconcile] daemon reload failed: "
                                  f"{res['error']}")
                print("[boot-reconcile] swap config pushed for active engine")
            except Exception as e:
                print(f"[boot-reconcile] skipped: {e}")

    _thr.Thread(target=_reconcile_swap, daemon=True,
                name="boot-swap-reconcile").start()

    def _cleanup_hf_cache():
        try:
            res = hf_downloader.cleanup_stale_cache()
            if (res.get("removed_incomplete")
                    or res.get("removed_locks")):
                print(
                    "[cache-cleanup] removed "
                    f"{res['removed_incomplete']} incomplete, "
                    f"{res['removed_locks']} lock file(s), "
                    f"{res['removed_bytes'] / 1e9:.1f} GB; "
                    f"skipped {res.get('skipped_active', 0)} active")
            for err in (res.get("errors") or [])[:5]:
                print(f"[cache-cleanup] {err}")
        except Exception as e:
            print(f"[cache-cleanup] skipped: {e}")

    _thr.Thread(target=_cleanup_hf_cache, daemon=True,
                name="boot-cache-cleanup").start()

    # Conservative orphan RPC-server reaper (per-port kills only, protects
    # loaded/loading models + active --rpc endpoints + young processes).
    try:
        reaper.start()
    except Exception as e:
        print(f"[reaper] start skipped: {e}")

    # Rolling per-machine hardware history for the Performance tab
    # (FARM_STATS_HISTORY_SEC, 0 disables).
    try:
        stats_history.start()
    except Exception as e:
        print(f"[stats-history] start skipped: {e}")

    # Keep llama-swap's short-lived captures of failed requests so the
    # Activity tab can show why they failed.
    try:
        swap_captures.start(swap_manager.status, _swap_api_get)
    except Exception as e:
        print(f"[swap-captures] start skipped: {e}")


class NoCacheStaticFiles(StaticFiles):
    """Versioned app assets are immutable; other static files get a short cache.

    app.js/style.css carry ?v=<mtime>-<boot>, so their URL changes whenever
    either file or the daemon changes. Re-downloading ~1.3 MB of JS/CSS on every
    page load was the biggest perceived-slowness source.
    """
    def file_response(self, *args, **kwargs):
        resp = super().file_response(*args, **kwargs)
        path = kwargs.get("path") or (args[0] if args else "")
        name = os.path.basename(str(path)).lower()
        if name in ("app.js", "style.css"):
            resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            resp.headers["Cache-Control"] = "public, max-age=3600"
        return resp

def _vendor_asset_route(rel: str):
    """Serve a pinned third-party binary that is not kept in git (see
    vendor_assets). Registered before the /static mount so it wins."""
    async def _serve():
        try:
            path = await asyncio.to_thread(
                vendor_assets.locate, rel, os.path.join(ASSET_DIR, "ui", "static"),
                os.path.join(data_dir(), "cache"))
        except vendor_assets.AssetError as e:
            print(f"[vendor] {e}")
            return JSONResponse({"error": "asset unavailable"}, status_code=503)
        media = "application/wasm" if rel.endswith(".wasm") else None
        return FileResponse(path, media_type=media, headers={"Cache-Control": "public, max-age=86400"})
    app.add_api_route("/static/" + rel, _serve, methods=["GET"], include_in_schema=False)


for _rel in vendor_assets.ASSETS:
    _vendor_asset_route(_rel)

app.mount("/static", NoCacheStaticFiles(directory=os.path.join(ASSET_DIR, "ui", "static")), name="static")

# Farm Addons: one aggregated MCP endpoint (farm access-key auth via
# IpGateMiddleware). Added as exact ASGI routes (not Mount) so clients can
# use /mcp without a trailing-slash 307 redirect.
from farm_addons.asgi import mcp_asgi as _farm_addons_mcp_asgi  # noqa: E402
from starlette.routing import Route as _StarletteRoute  # noqa: E402
for _mpath in ("/mcp", "/mcp/"):
    app.router.routes.append(
        _StarletteRoute(_mpath, endpoint=_farm_addons_mcp_asgi))


@app.on_event("startup")
async def _start_farm_addons():
    global _APP_READY
    import asyncio as _aio

    async def _bg(name, fn):
        import time as _t
        t0 = _t.monotonic()
        try:
            r = fn()
            if _aio.iscoroutine(r):
                await r
            dt = _t.monotonic() - t0
            print(f"[startup] {name} {dt:.1f}s", flush=True)
            _rlog("[startup] %s done %.1fs" % (name, dt))
        except Exception as e:
            print(f"[startup] {name} failed: {e}", flush=True)
            _rlog("[startup] %s failed: %s" % (name, e))

    if not _STARTUP_TASKS:
        def _farm():
            import farm_addons
            return farm_addons.startup()
        def _plain():
            return _plain_cfg.start()
        def _automation():
            import assistant_automation
            return assistant_automation.start()
        def _board():
            import assistant_board_scheduler
            assistant_board_scheduler.start()
        def _chief():
            import assistant_chief
            assistant_chief.start()
        def _always_loaded():
            import always_loaded
            return always_loaded.start()
        def _autoindex():
            from farm_addons import memory_code
            memory_code.start_autoindex_watch(60)
        for name, fn in (("farm-addons", _farm), ("farm-addons-http", _plain),
                         ("automation", _automation),
                         ("board-scheduler", _board), ("chief", _chief),
                         ("autoindex", _autoindex),
                         ("always-loaded", _always_loaded)):
            _STARTUP_TASKS.append(_aio.create_task(_bg(name, fn)))
    _APP_READY = True
    _rlog("[boot] ready after %.2fs" % (time.time() - _BOOT_START))
    try:
        with open(os.path.join(_DIAG_DIR, "last_boot"), "w",
                  encoding="utf-8") as f:
            f.write("start=%.3f\nready=%.3f\npid=%d\nboot=%s\n" % (
                _BOOT_START, time.time(), os.getpid(), _BOOT_ID))
    except Exception:
        pass


@app.on_event("shutdown")
async def _stop_farm_addons():
    import asyncio as _aio
    global _APP_READY
    _SHUTDOWN_T0 = time.time()
    _rlog("[shutdown] begin pid=%d" % os.getpid())
    _APP_READY = False
    for t in list(_STARTUP_TASKS):
        try:
            t.cancel()
        except Exception:
            pass
    if _STARTUP_TASKS:
        try:
            await _aio.gather(*_STARTUP_TASKS, return_exceptions=True)
        except Exception:
            pass
    _STARTUP_TASKS.clear()
    try:
        import assistant_board_scheduler
        assistant_board_scheduler.stop()
    except Exception:
        pass
    try:
        import assistant_chief
        assistant_chief.stop()
    except Exception:
        pass
    try:
        from farm_addons import memory_code
        memory_code.stop_autoindex_watch()
    except Exception:
        pass
    try:
        await _aio.wait_for(_plain_cfg.stop(), timeout=8)
    except Exception as e:
        print(f"[farm-addons-http] shutdown failed: {e}")
    try:
        from routes import assistant as _A
        await _aio.wait_for(_A.close_local_acp(), timeout=8)
    except Exception as e:
        print(f"[assistant] ACP shutdown failed: {e}")
    try:
        import farm_addons
        await _aio.wait_for(farm_addons.shutdown(), timeout=8)
    except Exception as e:
        print(f"[farm-addons] shutdown failed: {e}")
    try:
        import assistant_automation
        await _aio.wait_for(assistant_automation.stop(), timeout=8)
    except Exception as e:
        print(f"[automation] shutdown failed: {e}")
    try:
        import always_loaded
        await _aio.wait_for(always_loaded.stop(), timeout=8)
    except Exception as e:
        print(f"[always-loaded] shutdown failed: {e}")


# ---------------- client-IP view gate ----------------
# access.py decision, wired here: the app stays fully usable from every
# IP — what changes per peer is VISIBILITY of `private: true` configs.
# Raw-ASGI wrapper (not BaseHTTPMiddleware) so one pass covers http +
# websocket scopes. Starlette runs each request in its own asyncio task,
# so the contextvar the wrapper flips is scoped to that request alone —
# concurrent requests and background tasks never see each other's gate.
import access

async def _deny_feature(scope, receive, send, feature: str):
    if scope.get("type") == "websocket":
        await send({"type": "websocket.close", "code": 1008})
        return
    resp = JSONResponse(
        {"detail": f"'{feature}' is not enabled for this access key"},
        status_code=403)
    await resp(scope, receive, send)


def _with_security_headers(send):
    async def wrapped(message):
        if message.get("type") == "http.response.start":
            hdrs = list(message.get("headers") or [])
            have = {k.lower() for k, _ in hdrs}
            for k, v in access.SECURITY_HEADERS:
                if k not in have:
                    hdrs.append((k, v))
            message = {**message, "headers": hdrs}
        await send(message)
    return wrapped


async def _deny_cross_site(scope, receive, send):
    if scope.get("type") == "websocket":
        await send({"type": "websocket.close", "code": 1008})
        return
    resp = JSONResponse(
        {"detail": "cross-site request with a session cookie refused"},
        status_code=403)
    await resp(scope, receive, send)


async def _deny_admin(scope, receive, send):
    if scope.get("type") == "websocket":
        await send({"type": "websocket.close", "code": 1008})
        return
    resp = JSONResponse(
        {"detail": "this action needs an admin access key"}, status_code=403)
    await resp(scope, receive, send)


async def _deny_unauthenticated(scope, receive, send):
    """401 for HTTP, close(1008) for websockets."""
    if scope.get("type") == "websocket":
        await send({"type": "websocket.close", "code": 1008})
        return
    resp = JSONResponse(
        {"detail": "authentication required"}, status_code=401,
        headers={"WWW-Authenticate": "Bearer"})
    await resp(scope, receive, send)


class IpGateMiddleware:
    def __init__(self, asgi_app):
        self.app = asgi_app

    async def __call__(self, scope, receive, send):
        auth_hdrs = {}
        for k, v in (scope.get("headers") or []):
            name = (k.decode("latin-1") if isinstance(k, bytes) else k).lower()
            if name in ("authorization", "x-api-key", "x-farm-session",
                        "x-farm-chat", "x-farm-harness", "cookie", "origin", "host",
                        "x-forwarded-host"):
                auth_hdrs[name] = (v.decode("latin-1")
                                   if isinstance(v, bytes) else v)
        access.set_request_auth({k: v for k, v in auth_hdrs.items()
                                 if k not in ("origin", "host",
                                              "x-forwarded-host")})
        try:
            access.set_request_peer(scope.get("client"))
        except Exception:
            pass
        authed = access.restrict_if_foreign(scope)
        try:
            # Strict auth: every /api and /ws path needs a real credential
            # (Bearer key or a session cookie that resolves to one), except a
            # small pre-login allowlist and the bootstrap window before any
            # key exists. This is the control-plane gate — visibility scoping
            # (restrict_if_foreign) is layered on top of it, not a substitute.
            if (scope.get("type") in ("http", "websocket")
                    and access.path_needs_auth(scope.get("path", ""))
                    and not authed and not access.first_run_open(scope)):
                await _deny_unauthenticated(scope, receive, send)
                return
            # Performance mode closes the visualizer/logs streams for every
            # identity, admins included: the debug logging they read is off.
            import perf_mode
            if perf_mode.stream_blocked(scope.get("path", "")):
                await _deny_feature(scope, receive, send, "performance_mode")
                return
            denied = access.feature_denial_for_path(
                scope.get("path", ""), access.current_key_record() or {},
                scope.get("method", ""))
            if denied:
                await _deny_feature(scope, receive, send, denied)
                return
            if access.admin_denial_for_path(
                    scope.get("path", ""), access.current_key_record() or {},
                    scope.get("method", "")):
                await _deny_admin(scope, receive, send)
                return
            if scope.get("type") in ("http", "websocket") and \
                    access.cross_site_cookie_request(
                        scope.get("method", ""), auth_hdrs,
                        websocket=scope.get("type") == "websocket"):
                await _deny_cross_site(scope, receive, send)
                return
            if scope.get("type") == "http":
                send = _with_security_headers(send)
            await self.app(scope, receive, send)
        finally:
            # request-local hygiene: in production each request is a
            # fresh task (contextvar dies with it), but a reset keeps
            # the gate clean even when callers drive scopes manually
            # (tests, in-process probes).
            access.set_view_allow(None)
            access.set_mcp_allow(None)
            access.set_restricted(False)
            access.reset_request_auth()

app.add_middleware(IpGateMiddleware)

# ---------------------------------------------------------------------------
# Plain-HTTP addon surface (no TLS/CA) for local/LAN MCP, Skills, Prompts and
# Agents clients. The control plane and dashboard stay on the HTTPS app.
# Same IpGateMiddleware + per-key/addon grants apply here.
from farm_addons import plain_http as _plain_cfg  # noqa: E402

plain_addons_app = FastAPI(title="Farm Addons (plain HTTP)",
                           docs_url=None, redoc_url=None, openapi_url=None)
plain_addons_app.add_middleware(IpGateMiddleware)
plain_addons_app.include_router(skills_host_router)
plain_addons_app.include_router(prompts_host_router)
plain_addons_app.include_router(agents_host_router)
for _mpath in ("/mcp", "/mcp/"):
    plain_addons_app.router.routes.append(
        _StarletteRoute(_mpath, endpoint=_farm_addons_mcp_asgi))


@plain_addons_app.get("/health")
async def _plain_health():
    return {"ok": True, "service": "farm-addons-http"}


_plain_cfg.set_app(plain_addons_app)


@app.middleware("http")
async def _no_cache_static(request: Request, call_next):
    """Keep API responses live; static assets use the cache policy from
    NoCacheStaticFiles (versioned app.js/style.css are immutable)."""
    resp = await call_next(request)
    if request.url.path.startswith("/api/"):
        # API responses are live probes (agent/engine versions, jobs,
        # stats). Firefox will otherwise heuristically cache GETs and pin
        # buttons to stale "on latest"/disabled states after a release.
        resp.headers["Cache-Control"] = "no-store, max-age=0"
    return resp


import time as _time_mod
_DAEMON_BOOT = str(int(_time_mod.time()))  # per-boot unique

def _asset_version():
    """Cache buster: file mtimes + daemon boot time. The boot component
    guarantees a fresh URL after every daemon restart, so Firefox can
    never serve a stale cached app.js against a new index.html."""
    try:
        paths = [os.path.join(ASSET_DIR, "ui", "static", f)
                 for f in ("app.js", "style.css", "board.js")]
        paths = [p for p in paths if os.path.exists(p)]
        mt = str(int(max(os.path.getmtime(p) for p in paths))) if paths else "0"
    except OSError:
        mt = "0"
    return f"{mt}-{_DAEMON_BOOT}"


_APP_READY = False
_HEALTH_LAST = None
_STARTUP_TASKS: list = []


@app.post("/client-log")
async def _client_log(request: Request):
    """Collect browser-side reconnect diagnostics (same-origin, size-capped)."""
    try:
        body = await request.body()
        if not body or len(body) > 65536:
            return {"ok": False}
        path = os.path.join(_DIAG_DIR, "client.log")
        try:
            if os.path.getsize(path) > 2_000_000:
                os.replace(path, path + ".1")
        except OSError:
            pass
        ip = ""
        try:
            ip = (request.client.host if request.client else "") or ""
        except Exception:
            pass
        with open(path, "a", encoding="utf-8") as f:
            f.write("%s ip=%s ua=%r %s\n" % (
                time.strftime("%Y-%m-%dT%H:%M:%S"), ip,
                (request.headers.get("user-agent") or "")[:120],
                body.decode("utf-8", "replace")[:60000]))
        return {"ok": True}
    except Exception:
        return {"ok": False}


@app.get("/health")
async def _app_health():
    """Unauthenticated readiness probe (used by the reconnect overlay/SW).

    ``ready`` flips true once the app can serve; heavy services start in the
    background so a restart does not hide the UI behind a long boot.
    """
    global _HEALTH_LAST
    if _HEALTH_LAST != _APP_READY:
        _rlog("[health] ready=%s" % _APP_READY)
        _HEALTH_LAST = _APP_READY
    return JSONResponse({"ok": True, "ready": bool(_APP_READY),
                         "pid": os.getpid(), "boot": _BOOT_ID},
                        status_code=200 if _APP_READY else 503)


@app.get("/sw.js")
async def _service_worker():
    """Service worker at root scope so it can cover navigation to any path."""
    path = os.path.join(ASSET_DIR, "ui", "static", "sw.js")
    try:
        with open(path, "r", encoding="utf-8") as f:
            body = f.read()
    except OSError:
        body = "/* service worker unavailable */\n"
    return Response(
        content=body, media_type="application/javascript",
        headers={"Service-Worker-Allowed": "/",
                 "Cache-Control": "no-cache, max-age=0"})


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    # Never cache the shell page: a stale cached index.html with mismatched
    # element IDs used to silently break every button below the mismatch.
    # (app.js itself is versioned via ?v=mtime.)
    companion = (request.cookies.get("farm_companion") or "").strip() == "1"
    resp = templates.TemplateResponse(
        request, "index.html", {"asset_v": _asset_version(),
                                "assistant_enabled": features.assistant_enabled(),
                                "companion": companion})
    resp.headers["Cache-Control"] = "no-store, max-age=0"
    return resp


# ---------------- cluster ops ----------------

def _ensure_stdio():
    """Give a missing sys.stdout / sys.stderr a sink.

    A detached start (Restart App on Windows, pythonw, a service) can run
    with no standard streams; uvicorn's log formatter calls
    sys.stdout.isatty() and the app died with "'NoneType' object has no
    attribute 'isatty'" / "Unable to configure formatter 'default'".
    Missing streams append to the same llama-web.log the restart paths
    use, falling back to os.devnull."""
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is not None:
            continue
        try:
            stream = open(os.path.join(tempfile.gettempdir(), "llama-web.log"),
                          "a", encoding="utf-8", buffering=1)
        except OSError:
            stream = open(os.devnull, "w", encoding="utf-8")
        setattr(sys, name, stream)


if __name__ == "__main__":
    _ensure_stdio()
    # SINGLETON GUARD: every restart path (/api/restart, engine save) spawns
    # this module detached while the old process was supposed to die — and
    # sometimes it doesn't (observed: 4 Oct-1 orphans lived for 3 days next
    # to the live instance). An orphan is not idle: its boot-reconcile
    # re-pushes a stale swap config BEHIND the live app's back, silently
    # un-deploying variants the operator saved (observed live: --dad
    # vanished from llama-swap between two pushes). Guard: any instance
    # that fails to BIND :8199 kills its own swap-write capability and
    # exits — only the port owner ever survives. The pre-import sys.path
    # setup above is shared, so this block is intentionally at the bottom
    # (after all definitions) yet still before uvicorn starts.
    import socket as _socket
    # Short bind-wait first: /api/restart kills the old port owner THEN
    # spawns us — the dying process may still hold the socket for a
    # moment. Retrying up to ~10s keeps the legal restart path working;
    # a process STILL holding :8199 after that is a long-lived orphan,
    # and that exact shape is what must never boot.
    # TIME_WAIT does not block a REUSEADDR bind; only a live listener does.
    # A live listener means another instance — fail fast instead of waiting 10s.
    _deadline = time.time() + 4.0
    _probe_t0 = time.time()
    _bound = False
    while True:
        _probe = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
        # SO_REUSEADDR: after fuser -k the old app's CLOSED connections sit
        # in TIME_WAIT up to 60s (observed: bind blocked 20s+, /proc/net/tcp
        # full of state-06 :2007 rows) — plain bind() fails the whole wait.
        # uvicorn's own bind (config.py) sets REUSEADDR and succeeds, so the
        # guard must probe the same way or it self-aborts on healthy boots.
        # A LIVE listener still conflicts even with REUSEADDR (same-addr
        # rebinding of an active LISTEN socket is EADDRINUSE), so the
        # orphan-detection semantics are unchanged.
        _probe.setsockopt(_socket.SOL_SOCKET, _socket.SO_REUSEADDR, 1)
        try:
            _probe.bind(("0.0.0.0", 8199))
            _bound = True
        except OSError:
            _probe.close()
            if time.time() >= _deadline:
                break
            time.sleep(0.5)
            continue
        _probe.close()
        break
    if not _bound:
        print("[singleton] :8199 already owned by another instance — "
              "exiting (no orphan reconciles, no stale swap pushes)",
              file=sys.stderr, flush=True)
        _rlog("[boot] abort: port 8199 owned by another instance")
        raise SystemExit(2)
    try:
        _wait = time.time() - _probe_t0
        if _wait > 1.0:
            _rlog("[boot] port 8199 bind waited %.1fs" % _wait)
    except Exception:
        pass
    try:
        import provider_bridge
        provider_bridge.start()
        print("[farm] provider bridge on 127.0.0.1:%d" % provider_bridge.PORT)
    except Exception as _bridge_err:
        print("[farm] provider bridge unavailable: %s" % _bridge_err,
              file=sys.stderr, flush=True)
    import uvicorn
    tls_cert = os.environ.get("FARM_TLS_CERT", "").strip()
    tls_key = os.environ.get("FARM_TLS_KEY", "").strip()
    tls_kwargs = {}
    if tls_cert and tls_key:
        tls_kwargs = {"ssl_certfile": tls_cert, "ssl_keyfile": tls_key}
        print("[farm] HTTPS enabled")
    uvicorn.run(app, host=(os.environ.get("FARM_UI_HOST") or "0.0.0.0"),
                port=8199, reload=False, **tls_kwargs)
