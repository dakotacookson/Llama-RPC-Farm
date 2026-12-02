"""Farm Addons → Terminals: Docker-managed Open Terminal sandbox."""
import pydantic
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from fastapi.concurrency import run_in_threadpool

import access
import assistant_events
from farm_addons import terminal

router = APIRouter()


def _require_admin():
    if access.is_admin(None) or access.first_run():
        return
    raise HTTPException(404, "not found")


def _user_id(request: Request) -> str:
    name = ""
    try:
        name = access.session_user() or ""
    except Exception:
        name = ""
    if not name:
        rec = access.current_key_record() or {}
        name = str(rec.get("name") or "")
    return name or "console"


@router.get("/api/addons/terminal/status")
async def terminal_status():
    return await run_in_threadpool(terminal.status)


class ConfigIn(pydantic.BaseModel):
    container: str | None = None
    image: str | None = None
    port: int | None = None
    bind_host: str | None = None
    storage_dir: str | None = None
    restart: str | None = None
    memory: str | None = None
    cpus: str | None = None
    pids_limit: int | None = None
    allowed_domains: list[str] | str | None = None
    api_key: str | None = None
    extra_args: list[str] | str | None = None


@router.get("/api/addons/terminal/config")
async def terminal_config(request: Request):
    _require_admin()
    s = dict(terminal.settings())
    s["api_key_set"] = bool(s.pop("api_key", ""))
    return s


@router.patch("/api/addons/terminal/config")
async def terminal_set_config(k: ConfigIn, request: Request):
    _require_admin()
    return terminal.save_settings(k.model_dump(exclude_none=True))


@router.post("/api/addons/terminal/install")
async def terminal_install(request: Request):
    _require_admin()
    return await run_in_threadpool(terminal.install)


@router.post("/api/addons/terminal/start")
async def terminal_start(request: Request):
    _require_admin()
    return await run_in_threadpool(terminal.start)


@router.post("/api/addons/terminal/stop")
async def terminal_stop(request: Request):
    _require_admin()
    return await run_in_threadpool(terminal.stop)


@router.post("/api/addons/terminal/restart")
async def terminal_restart(request: Request):
    _require_admin()
    return await run_in_threadpool(terminal.restart)


@router.post("/api/addons/terminal/recreate")
async def terminal_recreate(request: Request):
    _require_admin()
    removed = await run_in_threadpool(terminal.remove, False)
    if not removed.get("ok"):
        return {"ok": False, "removed": removed,
                "error": removed.get("error") or "container remove failed"}
    return await run_in_threadpool(terminal.install)


@router.post("/api/addons/terminal/uninstall")
async def terminal_uninstall(request: Request, purge: bool = False):
    _require_admin()
    return await run_in_threadpool(terminal.remove, purge)


@router.get("/api/addons/terminal/logs")
async def terminal_logs(request: Request, tail: int = 200):
    _require_admin()
    return await run_in_threadpool(terminal.logs, tail)


class ExecIn(pydantic.BaseModel):
    command: str
    cwd: str = ""
    session_id: str = "assistant"
    timeout: int = 30


@router.post("/api/addons/terminal/exec")
async def terminal_exec(k: ExecIn, request: Request):
    cmd = str(k.command or "").strip()
    if not cmd:
        raise HTTPException(400, "command is required")
    if len(cmd) > 8000:
        raise HTTPException(400, "command too long")
    out = await run_in_threadpool(
        terminal.exec_command, _user_id(request), cmd, k.cwd,
        k.session_id, k.timeout)
    assistant_events.publish(assistant_events.owner_for_request(request),
                             {"type": "artifacts", "action": "changed"})
    return {"user": _user_id(request), **out}


class InputIn(pydantic.BaseModel):
    input: str = ""
    session_id: str = "assistant"


@router.get("/api/addons/terminal/user/output")
async def terminal_user_output(request: Request, session_id: str = ""):
    return await run_in_threadpool(
        terminal.user_output, _user_id(request), session_id)


@router.post("/api/addons/terminal/user/input")
async def terminal_user_input(k: InputIn, request: Request):
    return await run_in_threadpool(
        terminal.user_input, _user_id(request), k.input, k.session_id)


@router.get("/api/addons/terminal/artifacts")
async def terminal_artifacts(request: Request):
    rows = await run_in_threadpool(terminal.artifacts_list, _user_id(request))
    return {"artifacts": rows}


@router.get("/api/addons/terminal/artifacts/download")
async def terminal_artifact_download(request: Request, path: str):
    try:
        data = await run_in_threadpool(
            terminal.artifact_download, _user_id(request), path)
    except ValueError as e:
        raise HTTPException(400 if "invalid" in str(e) else 404, str(e))
    import os as _os
    import re as _re
    name = _re.sub(r"[^A-Za-z0-9._ -]+", "_", _os.path.basename(path)) or "artifact"
    return Response(content=data, media_type="application/octet-stream",
                    headers={"Content-Disposition":
                             f'attachment; filename="{name}"'})


class ArtifactZipIn(pydantic.BaseModel):
    paths: list[str] = []


@router.post("/api/addons/terminal/artifacts/zip")
async def terminal_artifacts_zip(body: ArtifactZipIn, request: Request):
    try:
        data = await run_in_threadpool(
            terminal.artifacts_zip, _user_id(request), body.paths)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return Response(content=data, media_type="application/zip",
                    headers={"Content-Disposition":
                             'attachment; filename="artifacts.zip"'})


@router.delete("/api/addons/terminal/artifacts")
async def terminal_artifact_delete(request: Request, path: str):
    try:
        out = await run_in_threadpool(
            terminal.artifact_delete, _user_id(request), path)
    except ValueError as e:
        raise HTTPException(400, str(e))
    assistant_events.publish(assistant_events.owner_for_request(request),
                             {"type": "artifacts", "action": "changed"})
    return out


@router.get("/api/addons/terminal/client-config")
async def terminal_client_config():
    return {"text": terminal.client_config()}
