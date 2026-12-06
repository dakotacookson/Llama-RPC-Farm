"""Farm Addons: MCP server control surface (/api/addons/mcp/*)."""
import json
import os
import re
import time
import uuid

import httpx
import pydantic
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

import access
from farm_addons import config, deps, registry, runtimes, updates
from farm_addons.aggregator import tool_is_destructive
from farm_addons.manager import manager

router = APIRouter()


def _require_admin():
    # Admin = the presented KEY's admin flag (or first-run before any key).
    # Do NOT use gate_open(): it means "visibility unrestricted", so a
    # non-admin key with no model scope would otherwise pass.
    if access.is_admin(None) or access.first_run():
        return
    raise HTTPException(404, "not found")


async def _autoconfig(server, force=False):
    """Provision this server's declared dependencies (Docker services) and
    wire their env vars. No hardcoded probing: the dependency list is
    user-editable in the UI (image, ports, env, health check, wiring)."""
    try:
        if force or deps.needs_setup(server):
            await deps.setup_server(server, force=force)
            server.pop("dep_error", None)
            config.save_server(server)
            return True
    except Exception as e:
        server["dep_error"] = str(e)[:300]
        config.save_server(server)
    return False


def _slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9_-]+", "-", (text or "").lower()).strip("-")
    return s or "server"


def _unique_namespace(ns: str, exclude_id: str | None = None) -> str:
    existing = {s.get("namespace") for s in config.servers()
                if str(s.get("id")) != str(exclude_id)}
    base = _slug(ns)
    out, n = base, 2
    while out in existing:
        out = f"{base}-{n}"
        n += 1
    return out


class ServerIn(pydantic.BaseModel):
    id: str | None = None
    namespace: str | None = None
    display_name: str | None = None
    source: str | None = None
    registry_name: str | None = None
    transport: str | None = None
    runtime: str | None = None
    command: str | None = None
    args: list[str] | None = None
    cwd: str | None = None
    url: str | None = None
    env: dict[str, str] | None = None
    enabled: bool | None = None
    version: str | None = None
    auto_update: bool | None = None
    sandbox: str | None = None
    confirmed: bool | None = None
    dependencies: list | None = None
    env_schema: list | None = None


def _merge_env(existing: dict, incoming: dict) -> dict:
    out = dict(existing or {})
    for k, v in (incoming or {}).items():
        if not k:
            continue
        if v in (None, ""):
            continue  # blank keeps the stored secret
        out[k] = config.encrypt_secret(str(v))
    return out


def _publisher(registry_name: str) -> str:
    """Best-effort publisher id from a registry server name (io.github.x/y)."""
    name = str(registry_name or "").strip()
    if "/" in name:
        return name.split("/", 1)[0]
    return name


def _check_install_allowed(data: dict, confirmed) -> None:
    """Enforce the registry publisher allowlist + confirm-on-install policy."""
    if str(data.get("source") or "").lower() != "registry":
        return
    reg = str(data.get("registry_name") or "")
    allowed = config.allowed_publishers()
    if allowed:
        pub = _publisher(reg)
        if not any(pub == a or pub.startswith(a + ".") or a in reg
                   for a in allowed):
            raise HTTPException(
                403, f"registry publisher '{pub}' is not on the allowlist "
                     "(mcp.allowed_publishers)")
    if config.require_confirm() and not confirmed:
        raise HTTPException(
            428, "installation requires explicit confirmation: resend with "
                 "confirmed=true after reviewing the publisher and package")


@router.get("/api/addons/mcp/servers")
async def list_servers(r: Request):
    out = []
    for s in config.servers():
        pub = config.public_server(s)
        miss = deps.needs_env(s)
        if miss:
            pub["dep_missing"] = miss
        pub["needs_setup"] = deps.needs_setup(s)
        out.append(pub)
    return {"servers": out, "status": manager.status_list()}


@router.get("/api/addons/mcp/servers/{server_id}")
async def get_server(server_id: str):
    s = config.get_server(server_id)
    if not s:
        raise HTTPException(404, "not found")
    return config.public_server(s)


@router.post("/api/addons/mcp/servers")
async def create_server(k: ServerIn):
    _require_admin()
    data = k.model_dump(exclude_unset=True)
    _check_install_allowed(data, k.confirmed)
    sid = str(data.get("id") or uuid.uuid4().hex[:12])
    if config.get_server(sid):
        raise HTTPException(409, "server id already exists")
    ns = _unique_namespace(data.get("namespace") or data.get("display_name")
                           or data.get("registry_name") or sid, exclude_id=sid)
    server = {
        "id": sid,
        "namespace": ns,
        "display_name": data.get("display_name") or ns,
        "source": data.get("source") or "manual",
        "registry_name": data.get("registry_name") or "",
        "transport": (data.get("transport") or "stdio").lower(),
        "runtime": (data.get("runtime") or "").lower(),
        "command": data.get("command") or "",
        "args": data.get("args") or [],
        "cwd": data.get("cwd") or "",
        "url": data.get("url") or "",
        "env_enc": _merge_env({}, data.get("env") or {}),
        "enabled": bool(data.get("enabled", True)),
        "version": data.get("version") or "",
        "auto_update": bool(data.get("auto_update", False)),
        "sandbox": str(data.get("sandbox") or "").lower(),
        "dependencies": data.get("dependencies") or [],
        "env_schema": data.get("env_schema") or [],
    }
    config.save_server(server)
    await _autoconfig(server)
    return config.public_server(server)


@router.patch("/api/addons/mcp/servers/{server_id}")
async def update_server(server_id: str, k: ServerIn):
    _require_admin()
    existing = config.get_server(server_id)
    if not existing:
        raise HTTPException(404, "not found")
    data = k.model_dump(exclude_unset=True)
    server = dict(existing)
    for field in ("display_name", "source", "registry_name", "transport",
                  "runtime", "command", "cwd", "url", "version", "sandbox"):
        if field in data and data[field] is not None:
            server[field] = data[field]
    if "namespace" in data and data["namespace"]:
        server["namespace"] = _unique_namespace(data["namespace"],
                                                exclude_id=server_id)
    if "args" in data and data["args"] is not None:
        server["args"] = data["args"]
    if "enabled" in data and data["enabled"] is not None:
        server["enabled"] = bool(data["enabled"])
    if "auto_update" in data and data["auto_update"] is not None:
        server["auto_update"] = bool(data["auto_update"])
    if "env" in data:
        server["env_enc"] = _merge_env(server.get("env_enc") or {},
                                       data["env"] or {})
    if "dependencies" in data and data["dependencies"] is not None:
        server["dependencies"] = data["dependencies"]
        server.pop("dep_state", None)  # re-provision on next setup
    if "env_schema" in data and data["env_schema"] is not None:
        server["env_schema"] = data["env_schema"]
    config.save_server(server)
    await _autoconfig(server)
    return config.public_server(server)


@router.delete("/api/addons/mcp/servers/{server_id}")
async def delete_server(server_id: str):
    _require_admin()
    s = config.get_server(server_id)
    if s:
        try:
            deps.remove_containers(s)
        except Exception:
            pass
    await manager.disconnect(server_id)
    if not config.delete_server(server_id):
        raise HTTPException(404, "not found")
    return {"ok": True}


async def _do_setup(server_id: str):
    s = config.get_server(server_id)
    if not s:
        raise HTTPException(404, "not found")
    ok = await _autoconfig(s, force=True)
    restarted = False
    if ok:
        try:
            await manager.restart(server_id)
            restarted = True
        except Exception:
            pass
    return {"ok": ok, "dep_state": s.get("dep_state") or {},
            "error": s.get("dep_error"), "restarted": restarted}


@router.post("/api/addons/mcp/servers/{server_id}/setup")
async def setup_server(server_id: str):
    _require_admin()
    return await _do_setup(server_id)


@router.post("/api/addons/mcp/servers/{server_id}/autoconfig")
async def autoconfig_server(server_id: str):
    _require_admin()
    return await _do_setup(server_id)


@router.post("/api/addons/mcp/servers/{server_id}/start")
async def start_server(server_id: str):
    _require_admin()
    s = config.get_server(server_id)
    if not s:
        raise HTTPException(404, "not found")
    await _autoconfig(s)
    try:
        conn = await manager.connect(s)
    except Exception as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "status": conn.status, "tools": len(conn.tools)}


@router.post("/api/addons/mcp/servers/{server_id}/stop")
async def stop_server(server_id: str):
    _require_admin()
    await manager.disconnect(server_id)
    return {"ok": True}


@router.post("/api/addons/mcp/servers/{server_id}/restart")
async def restart_server(server_id: str):
    _require_admin()
    s = config.get_server(server_id)
    if s:
        await _autoconfig(s)
    try:
        conn = await manager.restart(server_id)
    except KeyError:
        raise HTTPException(404, "not found")
    except Exception as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "status": conn.status, "tools": len(conn.tools)}


@router.get("/api/addons/mcp/servers/{server_id}/tools")
async def server_tools(server_id: str):
    conn = manager.get(server_id)
    if not conn:
        return {"tools": []}
    return {"tools": [{
        "name": t.name,
        "description": (t.description or "")[:500],
        "inputSchema": getattr(t, "inputSchema", {}) or {},
        "destructive": tool_is_destructive(conn.namespace, t),
    } for t in conn.tools]}


@router.get("/api/addons/mcp/servers/{server_id}/logs")
async def server_logs(server_id: str, lines: int = 200):
    safe = re.sub(r"[^A-Za-z0-9_-]", "", server_id)
    path = os.path.join(config.logs_dir(), "mcp", f"{safe}.log")
    if not os.path.exists(path):
        return {"lines": []}
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            data = f.readlines()[-max(1, min(int(lines), 2000)):]
        return {"lines": [ln.rstrip("\n") for ln in data]}
    except Exception as e:
        raise HTTPException(400, str(e))


@router.post("/api/addons/mcp/validate")
async def validate_server(k: ServerIn):
    data = k.model_dump(exclude_unset=True)
    resolved = runtimes.resolve_launch(data)
    return resolved


@router.post("/api/addons/mcp/dryrun")
async def dryrun_server(k: ServerIn):
    data = k.model_dump(exclude_unset=True)
    resolved = runtimes.resolve_launch(data)
    if resolved.get("ok") and resolved.get("command"):
        resolved["preview"] = " ".join([resolved["command"], *resolved.get("args", [])])
    return resolved


_CATALOG_CACHE = {"key": None, "ts": 0.0, "data": None}
_CATALOG_TTL = 600


def _enrich(item):
    options = runtimes.package_options(item.get("packages"))
    # Remote-hosted servers (server.json `remotes`) need no install: the hub
    # connects to their URL and re-exposes them. Synthesize a "remote" option
    # so the UI offers Add (remote) instead of "no launchable package".
    remotes = item.get("remotes") or []
    if isinstance(remotes, dict):
        remotes = [remotes]
    for rm in remotes:
        if not isinstance(rm, dict):
            continue
        url = rm.get("url") or ""
        if not url:
            continue
        t = str(rm.get("type") or "streamable-http").lower()
        transport = "sse" if "sse" in t else "http"
        options.append({
            "runtime": "remote",
            "transport": transport,
            "command": None,
            "args": [],
            "url": url,
            "env": rm.get("environmentVariables") or [],
            "runtime_present": True,
        })
    item["options"] = options
    item["runtimes"] = sorted({o["runtime"] for o in options})
    item["transports"] = sorted({str(o.get("transport") or "stdio").lower()
                                 for o in options})
    item["has_remote"] = any(o["runtime"] == "remote" for o in options)
    item["has_launchable"] = bool(options)
    item["status"] = item.get("status") or "active"
    return item


@router.get("/api/addons/mcp/registry/stream")
async def registry_stream(q: str = "", refresh: bool = False):
    """Stream the registry catalog page-by-page as NDJSON with progress.

    The registry has 20k+ entries, so a single request is a long opaque wait.
    This emits one JSON line per page: {"event":"page","pages":N,"fetched":X,
    "items":[...]}, then {"event":"done",...}. The client appends items and
    shows live progress.
    """
    def emit(obj):
        return json.dumps(obj, default=str) + "\n"

    async def gen():
        now = time.time()
        key = (q.strip().lower(), 0)
        if not refresh:
            cached = _CATALOG_CACHE
            if (cached.get("key") == key
                    and (now - cached.get("ts", 0)) < _CATALOG_TTL
                    and cached.get("data")):
                data = cached["data"]
                yield emit({"event": "page", "pages": 1,
                            "fetched": len(data["results"]),
                            "items": data["results"],
                            "more": bool(data.get("next_cursor")),
                            "cached": True})
                yield emit({"event": "done", "fetched": len(data["results"]),
                            "next_cursor": data.get("next_cursor") or "",
                            "cached": True})
                return
            disk = registry.load_disk_catalog()
            if disk:
                res = disk.get("results") or []
                nxt = disk.get("next_cursor") or ""
                _CATALOG_CACHE.update({
                    "key": key, "ts": time.time(),
                    "data": {"results": res, "next_cursor": nxt}})
                for i in range(0, len(res), 2000):
                    chunk = res[i:i + 2000]
                    yield emit({"event": "page",
                                "pages": i // 2000 + 1,
                                "fetched": min(i + 2000, len(res)),
                                "items": chunk,
                                "more": i + 2000 < len(res),
                                "cached": True})
                yield emit({"event": "done", "fetched": len(res),
                            "next_cursor": nxt, "cached": True})
                return

        results = []
        cur = None
        pages = 0
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                while True:
                    used = cur
                    page = await registry.search(q, 100, used, client=client)
                    pages += 1
                    items = page["results"]
                    for it in items:
                        _enrich(it)
                    results.extend(items)
                    cur = page.get("next_cursor") or ""
                    yield emit({"event": "page", "pages": pages,
                                "fetched": len(results), "items": items,
                                "more": bool(cur)})
                    # stop on end, a non-advancing cursor, or the 20k safety guard
                    if not cur or cur == used or len(results) >= registry._catalog_max():
                        break
            registry.save_disk_catalog({"ts": time.time(),
                                        "next_cursor": cur,
                                        "results": results})
            _CATALOG_CACHE.update({
                "key": key, "ts": time.time(),
                "data": {"results": results, "next_cursor": cur}})
            yield emit({"event": "done", "fetched": len(results),
                        "next_cursor": cur})
        except Exception as e:
            # offline: serve the last verified (or bundled) catalog
            disk = None if results else registry.load_disk_catalog(
                allow_stale=True)
            if not disk:
                yield emit({"event": "error", "error": str(e)})
                return
            res = disk.get("results") or []
            for i in range(0, len(res), 2000):
                yield emit({"event": "page", "pages": i // 2000 + 1,
                            "fetched": min(i + 2000, len(res)),
                            "items": res[i:i + 2000],
                            "more": i + 2000 < len(res),
                            "cached": True, "stale": True})
            yield emit({"event": "done", "fetched": len(res),
                        "next_cursor": disk.get("next_cursor") or "",
                        "cached": True, "stale": True})

    return StreamingResponse(gen(), media_type="application/x-ndjson")


@router.get("/api/addons/mcp/registry/search")
async def registry_search(q: str = "", limit: int = 50, cursor: str = "",
                          all: bool = False, max_items: int = 0,
                          refresh: bool = False):
    try:
        if all:
            cap = None if int(max_items) <= 0 else int(max_items)
            key = (q.strip().lower(), cap or 0)
            now = time.time()
            cached = _CATALOG_CACHE
            if (not refresh and cached["key"] == key
                    and (now - cached["ts"]) < _CATALOG_TTL
                    and cached["data"] is not None):
                page = cached["data"]
            else:
                page = None
                if cap is None and not refresh and not cursor:
                    disk = registry.load_disk_catalog()
                    if disk:
                        page = {"results": disk.get("results") or [],
                                "next_cursor": disk.get("next_cursor") or ""}
                        _CATALOG_CACHE.update(
                            {"key": key, "ts": now, "data": page})
                if page is None:
                    try:
                        page = await registry.browse_all(
                            q, max_items=cap, cursor=cursor or None)
                    except Exception:
                        disk = (registry.load_disk_catalog(allow_stale=True)
                                if cap is None and not cursor else None)
                        if not disk:
                            raise
                        # offline: last verified (or bundled) catalog
                        return {"results": [_enrich(i) or i for i in
                                            disk.get("results") or []],
                                "next_cursor": disk.get("next_cursor") or "",
                                "stale": True}
                    if cap is None and not cursor:
                        registry.save_disk_catalog({
                            "ts": time.time(),
                            "next_cursor": page.get("next_cursor") or "",
                            "results": page["results"]})
                    _CATALOG_CACHE.update(
                        {"key": key, "ts": now, "data": page})
        else:
            page = await registry.search(q, limit, cursor or None)
    except Exception as e:
        raise HTTPException(502, f"registry unavailable: {e}")
    for item in page["results"]:
        _enrich(item)
    return {"results": page["results"], "next_cursor": page.get("next_cursor") or "",
            "cached": bool(all and not refresh)}


@router.get("/api/addons/mcp/registry/servers/{name:path}")
async def registry_detail(name: str):
    try:
        item = await registry.latest(name)
    except Exception as e:
        raise HTTPException(502, f"registry unavailable: {e}")
    if not item:
        raise HTTPException(404, "not found")
    item["options"] = runtimes.package_options(item.get("packages"))
    return item


@router.get("/api/addons/mcp/registry/popularity")
async def registry_popularity(refresh: bool = False):
    """Download-based popularity for the cached catalog (npm/PyPI only)."""
    data = _CATALOG_CACHE.get("data")
    if not data or not data.get("results"):
        raise HTTPException(409, "load the registry catalog first")
    from farm_addons import popularity
    try:
        scores, stats = await popularity.compute_downloads(
            data["results"], force=refresh)
    except Exception as e:
        raise HTTPException(502, f"popularity lookup failed: {e}")
    return {"scores": scores, "stats": stats}


@router.get("/api/addons/mcp/runtimes")
async def get_runtimes():
    return runtimes.detect()


@router.get("/api/addons/mcp/updates")
async def list_updates():
    return {"pending": updates.cached()}


@router.post("/api/addons/mcp/updates/check")
async def check_updates():
    _require_admin()
    return {"pending": await updates.check(force=True)}


@router.post("/api/addons/mcp/updates/apply")
async def apply_update(k: ServerIn):
    _require_admin()
    sid = str(k.id or "")
    s = config.get_server(sid)
    if not s:
        raise HTTPException(404, "not found for this machine")
    name = s.get("registry_name")
    if not name:
        raise HTTPException(400, "not a registry-managed server")
    latest = await registry.latest(name)
    if not latest:
        raise HTTPException(404, "server not found in registry")
    options = runtimes.package_options(latest.get("packages"))
    runtime = (s.get("runtime") or "").lower()
    chosen = next((o for o in options if o["runtime"] == runtime),
                  options[0] if options else None)
    if not chosen:
        raise HTTPException(400, "no launchable package in latest version")
    s["version"] = latest.get("version") or s.get("version")
    s["command"] = chosen["command"]
    s["args"] = chosen["args"]
    s["runtime"] = chosen["runtime"]
    config.save_server(s)
    try:
        await manager.restart(sid)
    except Exception:
        pass
    return {"ok": True, "version": s["version"]}
