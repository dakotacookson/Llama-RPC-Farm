"""Always Loaded: scheduled jobs that load chosen models (default 02:00 daily).

Only unrestricted admins can see or change jobs (routes/always_loaded.py
enforces it). A job runs with the access key of the admin who saved it: the
key is stored encrypted in the secrets vault, and before every run it is
re-checked, so a key that was deleted, disabled, demoted or made strict stops
the job instead of loading anything.

Serve groups are respected, both when saving and when running:
- a job may not hold two members of one swap (take-turns) group, and may not
  mix a member of an exclusive group with models from other groups, because
  those models could never all stay loaded together;
- a run never unloads anything: a model whose load would push out another
  loaded model (same swap group, or an exclusive group clearing other
  groups) is skipped and the reason is recorded.
Models that are already loaded are skipped. Loads go through the gateway like
any client request, one queue per box: models on different machines load in
parallel, models sharing a machine or serve group load one after another.
"""
from __future__ import annotations

import asyncio
import json
import os
import threading
import time
import uuid
from datetime import datetime

import config_loader as cfg

STORE = os.path.join(cfg.CONFIG_DIR, "always_loaded.json")
TICK_S = 30
# A run that was due while the app was down is only made up if it is at most
# this late; older misses move on to the next time instead of loading models
# at a surprising hour.
CATCH_UP_S = 3600
DAY_NAMES = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]  # cron numbering

_LOCK = threading.RLock()
_TASK: asyncio.Task | None = None
_RUNNING: set[str] = set()


# ---------------- storage ----------------
def _read() -> list[dict]:
    try:
        with open(STORE, "r", encoding="utf-8") as f:
            data = json.load(f)
        jobs = data.get("jobs") if isinstance(data, dict) else None
        return [j for j in (jobs or []) if isinstance(j, dict) and j.get("id")]
    except (OSError, ValueError):
        return []


def _write(jobs: list[dict]) -> None:
    os.makedirs(os.path.dirname(STORE), exist_ok=True)
    tmp = STORE + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"jobs": jobs}, f, indent=2)
    os.replace(tmp, STORE)


def public(job: dict) -> dict:
    """Job as the UI sees it: never the encrypted key."""
    out = {k: v for k, v in job.items() if k != "key_enc"}
    out["cron"] = cron_of(job)
    out["key_set"] = bool(job.get("key_enc"))
    return out


def list_jobs() -> list[dict]:
    with _LOCK:
        return _read()


def get_job(job_id: str) -> dict | None:
    return next((j for j in list_jobs() if j["id"] == job_id), None)


# ---------------- schedule ----------------
def _clean_days(days) -> list[int]:
    out = sorted({int(d) for d in (days or []) if str(d).strip().lstrip("-").isdigit()
                  and 0 <= int(d) <= 6})
    return out


def cron_of(job: dict) -> str:
    days = _clean_days(job.get("days"))
    dow = "*" if not days or len(days) == 7 else ",".join(str(d) for d in days)
    return f"{int(job.get('minute', 0))} {int(job.get('hour', 2))} * * {dow}"


def _tz(job: dict):
    """The job's time zone (the saving browser's IANA zone); None = server local."""
    name = str(job.get("tz") or "").strip()
    if not name:
        return None
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:
        return None


def valid_tz(name: str) -> str:
    name = str(name or "").strip()
    if not name:
        return ""
    try:
        from zoneinfo import ZoneInfo
        ZoneInfo(name)
        return name
    except Exception:
        raise ValueError(f"unknown time zone '{name}'") from None


def next_run(job: dict, after: float | None = None) -> float:
    """Next fire time. hour:minute are wall-clock time in the job's zone (the
    browser that saved it), so "2:00 AM" means 2:00 AM for that admin even
    when the farm host runs on UTC."""
    from croniter import croniter
    ts = after if after is not None else time.time()
    tz = _tz(job)
    base = datetime.fromtimestamp(ts, tz) if tz else datetime.fromtimestamp(ts)
    return croniter(cron_of(job), base).get_next(datetime).timestamp()


# ---------------- serve groups ----------------
def serve_groups() -> dict:
    """Effective llama-swap groups {name: {swap, exclusive, persistent,
    members}}, read from the config llama-swap is running (it includes the
    farm's automatic and load-balance groups); falls back to generating it."""
    import yaml
    import swap_manager
    doc = None
    try:
        st = swap_manager.load_settings()
        host = swap_manager.get_host(st["host_name"])
        eff, _ = swap_manager._effective_config_path(host, st["config_path"])
        path = swap_manager._host_config_path(host, eff)
        with open(path, "r", encoding="utf-8") as f:
            doc = yaml.safe_load(f) or {}
    except Exception:
        doc = None
    if not isinstance(doc, dict) or not doc.get("groups"):
        try:
            st = swap_manager.load_settings()
            gen = swap_manager.launch_plan(st["config_path"], st["host_name"])
            doc = yaml.safe_load(gen.get("yaml") or "") or {}
        except Exception:
            doc = {}
    out = {}
    for name, g in (doc.get("groups") or {}).items():
        if not isinstance(g, dict):
            continue
        out[str(name)] = {
            "swap": bool(g.get("swap", True)),
            "exclusive": bool(g.get("exclusive", True)),
            "persistent": bool(g.get("persistent", False)),
            "members": [str(m) for m in (g.get("members") or [])],
        }
    return out


def _group_of(groups: dict) -> dict:
    return {m: name for name, g in groups.items() for m in g["members"]}


def conflicts(models: list[str], groups: dict | None = None) -> list[str]:
    """Why these models can never all stay loaded together (empty = fine)."""
    groups = serve_groups() if groups is None else groups
    gof = _group_of(groups)
    msgs = []
    by_group: dict[str, list[str]] = {}
    for m in models:
        by_group.setdefault(gof.get(m, ""), []).append(m)
    for name, ms in by_group.items():
        if name and len(ms) > 1 and groups[name]["swap"]:
            msgs.append(f"{', '.join(ms)} are in serve group '{name}', which "
                        f"takes turns: only one of them can be loaded at a time.")
    for name, ms in by_group.items():
        if not name or not groups[name]["exclusive"]:
            continue
        others = [m for m in models if gof.get(m, "") != name
                  and not groups.get(gof.get(m, ""), {}).get("persistent")]
        if others:
            msgs.append(f"{', '.join(ms)} is in exclusive serve group '{name}': "
                        f"loading it unloads {', '.join(others)}.")
    return msgs


def plan(models: list[str], loaded: set[str], groups: dict) -> list[dict]:
    """Decide per model: already loaded, load, or skip (would unload another
    model). `loaded` is updated as planned loads are assumed to succeed."""
    gof = _group_of(groups)
    loaded = set(loaded)
    steps = []
    for m in models:
        if m in loaded:
            steps.append({"model": m, "action": "skip", "reason": "already loaded"})
            continue
        gname = gof.get(m, "")
        g = groups.get(gname)
        victims = []
        if g:
            if g["swap"]:
                victims += [x for x in loaded if x != m and gof.get(x) == gname]
            if g["exclusive"]:
                victims += [x for x in loaded if gof.get(x, "") != gname
                            and not groups.get(gof.get(x, ""), {}).get("persistent")]
        if victims:
            steps.append({"model": m, "action": "skip", "reason":
                          f"loading it would unload {', '.join(sorted(set(victims)))} "
                          f"(serve group '{gname}')"})
            continue
        steps.append({"model": m, "action": "load"})
        loaded.add(m)
    return steps


# ---------------- runtime checks ----------------
def loaded_models() -> set[str]:
    """Deployment labels llama-swap reports as loaded (replicas collapsed)."""
    import urllib.request
    import swap_manager
    import load_balance
    st = swap_manager.status()
    if not st.get("running"):
        raise RuntimeError("llama-swap is not running")
    with urllib.request.urlopen(f"http://127.0.0.1:{st['port']}/v1/models",
                                timeout=10) as r:
        data = json.load(r)
    return set(load_balance.collapse([
        m["id"] for m in data.get("data", [])
        if (m.get("status") or {}).get("value") == "loaded"]))


def key_still_allowed(key: str) -> bool:
    """The saving admin's key must still exist, be enabled, be admin and be
    unrestricted at run time."""
    import access
    if not key:
        return False
    rec = access.key_record(key)
    if not rec or not rec.get("admin"):
        return False
    return bool(rec.get("unrestricted", rec.get("admin_unrestricted", True)))


# ---------------- model renames / deletes ----------------
def deployments() -> set[str]:
    """Every loadable deployment label right now (model, model--variant)."""
    out = set()
    for m in cfg.list_models() or []:
        mid = str(m.get("model_id") or "")
        if not mid:
            continue
        out.add(mid)
        for v in m.get("variants") or []:
            if v.get("label"):
                out.add(f"{mid}--{v['label']}")
    return out


def _remap(ids: list[str], old: str, new: str | None,
           labels: set[str] | None = None) -> list[str]:
    """Apply one model change to a list of deployment labels.
    old -> new (rename; new=None = deleted). labels = the model's variant
    labels after the change: old--L survives as new--L only if L is still a
    variant. Labels of other models are left alone. Order kept, no dups."""
    out = []
    for x in ids:
        base, sep, var = x.partition("--")
        if base == old or (new and base == new):
            if new is None:
                continue                      # model deleted
            if sep:
                if labels is not None and var not in labels:
                    continue                  # variant removed
                x = f"{new}--{var}"
            else:
                x = new
        if x not in out:
            out.append(x)
    return out


def model_changed(old: str, new: str | None,
                  labels: set[str] | None = None) -> dict:
    """Keep Always Loaded jobs AND serve groups in step with a model save,
    rename or delete. Called by routes/models.py before the swap config is
    regenerated, so llama-swap reloads once with consistent groups."""
    report = {"jobs": [], "groups": []}
    with _LOCK:
        jobs = _read()
        changed = False
        for j in jobs:
            before = list(j.get("models") or [])
            after = _remap(before, old, new, labels)
            if after != before:
                j["models"] = after
                changed = True
                report["jobs"].append(j.get("name") or j["id"])
                if not after:
                    j["enabled"] = False
                    j["next_run"] = 0
                    j["last_error"] = "all of this job's models were deleted"
        if changed:
            _write(jobs)
    try:
        for g in cfg.swap_groups.all():
            before = list(g.get("members") or [])
            after = _remap(before, old, new, labels)
            if after != before:
                cfg.swap_groups.update(g["name"], {"members": after})
                report["groups"].append(g["name"])
    except Exception as e:  # noqa: BLE001
        report["groups_error"] = str(e)
    if report["jobs"] or report["groups"]:
        print(f"[always-loaded] model change {old} -> {new}: {report}", flush=True)
    return report


# ---------------- per-box queues ----------------
def machines_of(model: str) -> set[str]:
    """Machines a deployment label (model or model--variant) runs on."""
    base, _, variant = model.partition("--")
    m = next((x for x in (cfg.list_models() or [])
              if x.get("model_id") == base), None)
    if not m:
        return set()
    servers = list(m.get("servers") or [])
    if variant:
        v = next((x for x in m.get("variants") or []
                  if x.get("label") == variant), None)
        if v and v.get("servers"):
            servers = list(v["servers"])
    return {str(s) for s in servers if s}


def load_queues(models: list[str], groups: dict,
                machines=None) -> list[list[str]]:
    """Split a job's models into queues that may load in parallel: models
    sharing a machine or a serve group land in the same queue (kept in job
    order), so one box never gets two loads at once and serve-group checks
    stay correct. A model with unknown machines shares a queue with nothing
    but its group."""
    parent = {m: m for m in models}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        parent[find(a)] = find(b)

    machines = machines or machines_of
    gof = _group_of(groups)
    owner: dict[str, str] = {}
    for m in models:
        keys = {"box:" + h for h in machines(m)}
        if gof.get(m):
            keys.add("group:" + gof[m])
        for k in keys:
            if k in owner:
                union(m, owner[k])
            else:
                owner[k] = m
    out: dict[str, list[str]] = {}
    for m in models:
        out.setdefault(find(m), []).append(m)
    return list(out.values())


# ---------------- run ----------------
def _set(job_id: str, **fields) -> dict | None:
    with _LOCK:
        jobs = _read()
        for j in jobs:
            if j["id"] == job_id:
                j.update(fields)
                _write(jobs)
                return j
    return None


def run_job(job_id: str, trigger: str = "schedule") -> dict:
    """Blocking: run one job now. Returns {ok, results, ...}."""
    import secrets_vault
    job = get_job(job_id)
    if not job:
        return {"ok": False, "error": "job not found"}
    if job_id in _RUNNING:
        return {"ok": False, "error": "this job is already running"}
    _RUNNING.add(job_id)
    started = time.time()
    results: list[dict] = []
    try:
        key = ""
        try:
            key = secrets_vault.decrypt_value(job.get("key_enc") or "")
        except Exception:
            key = ""
        if not key_still_allowed(key):
            raise PermissionError(
                "the saving admin's key is gone, disabled, or no longer an "
                "unrestricted admin; open the job and save it again")
        groups = serve_groups()
        loaded = loaded_models()
        headers = {"Content-Type": "application/json",
                   "Accept": "application/json",
                   "Authorization": f"Bearer {key}"}
        from routes.swap import warm_through_gateway
        models = list(job.get("models") or [])
        lock = threading.Lock()
        by_model: dict[str, dict] = {}

        def run_queue(queue: list[str]):
            # one queue per box (see load_queues): sequential inside,
            # queues run in parallel. Re-plan before every load against
            # what is loaded right now.
            for m in queue:
                try:
                    now_loaded = loaded_models()
                except Exception:
                    now_loaded = set(loaded)
                step = plan([m], now_loaded, groups)[0]
                if m not in known:
                    step = {"action": "skip", "reason":
                            "model no longer exists (renamed or deleted)"}
                if step["action"] == "skip":
                    res = {"model": m, "status": "skipped", "reason": step["reason"]}
                else:
                    t0 = time.time()
                    try:
                        warm_through_gateway(m, headers)
                        res = {"model": m, "status": "loaded",
                               "seconds": round(time.time() - t0, 1)}
                    except Exception as e:  # noqa: BLE001
                        res = {"model": m, "status": "failed", "reason": str(e)[:300]}
                with lock:
                    by_model[m] = res

        try:
            known = deployments() or set(models)   # no configs read: don't skip
        except Exception:
            known = set(models)
        queues = load_queues(models, groups)
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=max(1, len(queues))) as pool:
            list(pool.map(run_queue, queues))
        results.extend(by_model[m] for m in models if m in by_model)
        failed = [r for r in results if r["status"] == "failed"]
        status = "failed" if failed and len(failed) == len(results) else (
            "partial" if failed else "ok")
        out = {"ok": not failed, "status": status, "results": results}
    except Exception as e:  # noqa: BLE001
        out = {"ok": False, "status": "failed", "error": str(e)[:300],
               "results": results}
    finally:
        _RUNNING.discard(job_id)
    cur = get_job(job_id) or job
    _set(job_id, last_run=started, last_trigger=trigger,
         last_status=out["status"], last_error=out.get("error", ""),
         last_results=out["results"],
         next_run=next_run(cur) if cur.get("enabled", True) else 0)
    print(f"[always-loaded] {job.get('name') or job_id} ({trigger}): "
          f"{out['status']} {[(r['model'], r['status']) for r in out['results']]}",
          flush=True)
    return out


# ---------------- create / update / delete ----------------
def save_job(data: dict, key: str, by: str, job_id: str | None = None) -> dict:
    """Create or update. `key` is the saving admin's access key; it replaces
    the stored one so the job always runs as whoever saved it last."""
    import secrets_vault
    models = []
    for m in data.get("models") or []:
        m = str(m).strip()
        if m and m not in models:
            models.append(m)
    if not models:
        raise ValueError("pick at least one model")
    bad = conflicts(models)
    if bad:
        raise ValueError(" ".join(bad))
    hour, minute = int(data.get("hour", 2)), int(data.get("minute", 0))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError("time must be between 00:00 and 23:59")
    if not key:
        raise ValueError("Always Loaded jobs run with your access key; sign in "
                         "with an admin key (not the keyless console) to save one")
    fields = {
        "name": (str(data.get("name") or "").strip() or "Always loaded")[:80],
        "models": models, "hour": hour, "minute": minute,
        "days": _clean_days(data.get("days")),
        "tz": valid_tz(data.get("tz") or ""),
        "enabled": bool(data.get("enabled", True)),
        "key_enc": secrets_vault.encrypt_value(key),
        "saved_by": str(by or "")[:80], "saved_at": time.time(),
    }
    fields["next_run"] = next_run(fields) if fields["enabled"] else 0
    with _LOCK:
        jobs = _read()
        if job_id:
            for j in jobs:
                if j["id"] == job_id:
                    j.update(fields)
                    _write(jobs)
                    return j
            raise KeyError(job_id)
        job = {"id": uuid.uuid4().hex[:12], "created": time.time(),
               "last_run": 0, "last_status": "", "last_results": [], **fields}
        jobs.append(job)
        _write(jobs)
        return job


def delete_job(job_id: str) -> bool:
    with _LOCK:
        jobs = _read()
        keep = [j for j in jobs if j["id"] != job_id]
        if len(keep) == len(jobs):
            return False
        _write(keep)
        return True


def set_enabled(job_id: str, enabled: bool) -> dict | None:
    job = get_job(job_id)
    if not job:
        return None
    job["enabled"] = bool(enabled)
    return _set(job_id, enabled=bool(enabled),
                next_run=next_run(job) if enabled else 0)


# ---------------- scheduler ----------------
def due_jobs(now: float | None = None) -> list[dict]:
    now = time.time() if now is None else now
    return [j for j in list_jobs() if j.get("enabled", True)
            and 0 < float(j.get("next_run") or 0) <= now]


async def _tick():
    now = time.time()
    for job in due_jobs(now):
        if now - float(job["next_run"]) > CATCH_UP_S:
            _set(job["id"], next_run=next_run(job, now))   # missed long ago
            continue
        if job["id"] in _RUNNING:
            continue
        # move next_run first so a slow run is never started twice
        _set(job["id"], next_run=next_run(job, now))
        await asyncio.to_thread(run_job, job["id"], "schedule")


async def _loop():
    while True:
        try:
            await _tick()
        except Exception as e:  # noqa: BLE001
            print(f"[always-loaded] tick failed: {e}", flush=True)
        await asyncio.sleep(TICK_S)


async def start():
    global _TASK
    if _TASK is None or _TASK.done():
        _TASK = asyncio.create_task(_loop())


async def stop():
    global _TASK
    if _TASK:
        _TASK.cancel()
        try:
            await _TASK
        except BaseException:
            pass
        _TASK = None
