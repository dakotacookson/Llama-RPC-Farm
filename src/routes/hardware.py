"""Background hardware watcher + hardware-change reporting."""
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from fastapi import APIRouter, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

import config_loader as cfg
import gpu_vendor
import rpc_manager
import stats_collector
import swap_manager
from public_errors import public_error

router = APIRouter()


# ---------------- background hardware watcher ----------------
# Polls every machine's full stats on a slow timer and REPORTS hardware that
# differs from machines.yaml (GPU count/names, VRAM, RAM). It never writes
# machines.yaml or any model config: a box that comes back before its GPU
# driver loads reports 0 GPUs, and the old auto-sync then stripped that box's
# cards from every model (device_order emptied -> launch with -ngl 0 -> OOM
# loop, 2027-01-01). Applying a hardware change is a user action: the
# Machines page "Detect Hardware" buttons (routes/machines.py) do that.
_hw_watcher_state = {"running": False, "last": {}, "pending": {}}
HW_WATCH_INTERVAL_S = 120  # low frequency: agent round-trip per machine


def _hw_fingerprint(machine):
    d = machine.get("detected") or {}
    return (
        ",".join(d.get("gpu_names") or []),
        d.get("vram_total_gb"),
        d.get("ram_total_gb"),
        d.get("cores"),
    )


def hw_watch_once():
    """One watcher pass: collect full stats from all online machines and
    report any hardware delta against machines.yaml. Read-only: nothing is
    written. Returns {"changed": [...], "synced_models": [], "applied": False,
    "pending": {machine: {"saved": fp, "detected": fp, "update": upd}}}."""
    try:
        import discovery as _disc
        _disc.reconcile_machine_ips()
    except Exception:
        pass
    machines = cfg.machines.all()
    changed = []
    pending = {}

    def probe(m):
        try:
            import rpc_manager as _rpc
            import rpc_tls as _tls
            m = _rpc._sync_machine_ip(m)
            _tls.ensure_peer_cert(m)
        except Exception:
            pass
        try:
            return m["name"], stats_collector.machine_stats(m)
        except Exception:
            return m["name"], None

    with ThreadPoolExecutor(max_workers=len(machines) or 1) as pool:
        results = list(pool.map(probe, machines))
    for name, stats in results:
        if not stats or stats.get("status") != "online":
            continue
        cur = cfg.machines.get(name)
        if not cur:
            continue
        try:
            # MERGE, don't replace: `detected` also carries identity fields
            # (arch, board, driver_version) that this stats-based pass does
            # not collect. Replacing it wiped a Pi's board/arch every pass.
            detected = dict(cur.get("detected") or {})
            detected.update({
                "gpu_names": [g["name"] for g in stats["gpus"]],
                "compute_cap": [g.get("compute_cap") for g in stats["gpus"]],
                "gpu_uuids": [g.get("uuid") for g in stats["gpus"]],
                "vram_total_gb": round(sum(g["mem_total_gb"] for g in stats["gpus"]), 1),
                "cores": stats["cores"],
                "ram_total_gb": stats_collector.ram_gb(
                    stats["ram_total_gb"]),
            })
            net = stats.get("network")
            if isinstance(net, dict) and net:
                detected["network"] = net
                if net.get("type"):
                    detected["link_type"] = net.get("type")
            arch = stats.get("arch") or detected.get("arch") or ""
            board = stats.get("board") or detected.get("board") or ""
            if arch:
                detected["arch"] = arch
            if board:
                detected["board"] = board
            upd = {
                "gpu": ",".join(gpu_vendor.gpu_token(cur, g["index"])
                                for g in stats["gpus"]),
                "detected": detected,
            }
            if stats["ram_total_gb"]:
                upd["ram_total_gb"] = stats_collector.ram_gb(
                    stats["ram_total_gb"])
        except (ValueError, KeyError, TypeError):
            continue
        saved_fp, new_fp = _hw_fingerprint(cur), _hw_fingerprint(upd)
        if saved_fp != new_fp:
            changed.append(name)
            pending[name] = {"saved": list(saved_fp), "detected": list(new_fp),
                             "update": upd}
    return {"changed": changed, "synced_models": [], "applied": False,
            "pending": pending}


def _hw_watcher_loop():
    while _hw_watcher_state["running"]:
        # hw_watch_once() already runs reconcile_machine_ips() once per pass;
        # doing it twice per pass doubled the repush churn on an IP heal.
        try:
            res = hw_watch_once()
            prev = _hw_watcher_state.get("pending") or {}
            cur = res.get("pending") or {}
            for name, p in cur.items():
                # log once per new difference, not every 120 s pass
                if (prev.get(name) or {}).get("detected") != p["detected"]:
                    print(f"[hw-watcher] hardware on {name} differs from the "
                          f"saved record (saved {p['saved']}, detected "
                          f"{p['detected']}); not applied. Use Detect "
                          f"Hardware on the Machines page to apply it.")
            _hw_watcher_state["pending"] = cur
        except Exception as e:
            print(f"[hw-watcher] pass failed: {e}")
        time.sleep(HW_WATCH_INTERVAL_S)


@router.on_event("startup")
async def start_hw_watcher():
    if (os.environ.get("LLAMA_FARM_NO_HW_WATCH") or "").lower() in (
            "1", "true", "yes", "on"):
        # E2E/CI (or an operator pinning hardware by hand) needs the
        # declared machine record to win over host autodetection.
        return
    if _hw_watcher_state["running"]:
        return
    _hw_watcher_state["running"] = True
    threading.Thread(target=_hw_watcher_loop, daemon=True,
                     name="hw-watcher").start()


@router.get("/api/hardware/changes")
async def hardware_changes():
    """Manual re-check right now (same logic as the background watcher).
    Read-only: reports which machines differ from their saved record; it
    never applies anything (Detect Hardware does that)."""
    return await run_in_threadpool(hw_watch_once)


@router.get("/api/machines/{name}/status")
async def machine_status(name: str):
    try:
        st = await run_in_threadpool(rpc_manager.machine_status, name)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return st


@router.post("/api/machines/{name}/rpc/start")
async def start_rpc(name: str):
    try:
        return await run_in_threadpool(rpc_manager.start_rpc, name)
    except Exception as e:
        return JSONResponse({"error": public_error(e, "could not start RPC")}, status_code=500)


@router.post("/api/machines/{name}/rpc/stop")
async def stop_rpc(name: str):
    try:
        return await run_in_threadpool(rpc_manager.stop_rpc, name)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post("/api/rpc/stop-all")
async def stop_all_rpc():
    """Kill leftover rpc-servers on every machine (both OS types)."""
    names = [m["name"] for m in cfg.machines.all()]
    with ThreadPoolExecutor(max_workers=len(names) or 1) as pool:
        results = list(pool.map(rpc_manager.stop_rpc, names))
    try:
        custom = await run_in_threadpool(swap_manager.stop_all_model_runtimes)
    except Exception as e:
        custom = [{"machine": "custom", "killed": False, "error": str(e)}]
    for r in custom:
        results.append({
            "machine": r.get("machine") or r.get("model_id") or "custom",
            "port": r.get("port"),
            "killed": bool(r.get("killed")),
            "custom": True,
            "model_id": r.get("model_id"),
            **({"error": r.get("error")} if r.get("error") else {}),
        })
    return results


@router.post("/api/start-all")
async def start_all():
    """Start everything: RPC servers on every machine, then the
    llama-swap daemon with saved settings. Always 200 — per-part
    failures live inside the payload so the UI can show details."""
    def run():
        names = [m["name"] for m in cfg.machines.all()]
        with ThreadPoolExecutor(max_workers=len(names) or 1) as pool:
            rpc_results = list(pool.map(rpc_manager.start_rpc, names))
        try:
            swap_report = swap_manager.launch(None, None, None, None)
        except ValueError as e:
            swap_report = {"failed": True, "error": str(e)}
        return {"rpc": rpc_results, "swap": swap_report}
    return await run_in_threadpool(run)
