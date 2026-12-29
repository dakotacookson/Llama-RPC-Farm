"""Harness memory-management helpers (moved from routes/assistant.py).

routes.assistant re-exports every name here; import from there or from this module."""
import json
import pydantic
import subprocess
from farm_addons import qdrant
from fastapi import HTTPException
from fastapi.concurrency import run_in_threadpool


class MemoryNameIn(pydantic.BaseModel):
    name: str


class MemoryCreateIn(pydantic.BaseModel):
    name: str
    model: str = ""


def _scroll_point_ids(name: str) -> list:
    ids, offset = [], None
    while True:
        body = {"limit": 1000, "with_payload": False, "with_vector": False}
        if offset is not None:
            body["offset"] = offset
        st, data = qdrant.request(
            "POST", f"/collections/{name}/points/scroll", body)
        if st != 200 or not isinstance(data, dict):
            raise RuntimeError(f"scroll failed: {data}")
        result = data.get("result") or {}
        pts = result.get("points") or []
        ids.extend(p.get("id") for p in pts if p.get("id") is not None)
        offset = result.get("next_page_offset")
        if not pts or offset is None:
            break
    return ids


def _clear_points(name: str) -> int:
    ids = _scroll_point_ids(name)
    for i in range(0, len(ids), 1000):
        st, body = qdrant.request(
            "POST", f"/collections/{name}/points/delete?wait=true",
            {"points": ids[i:i + 1000]})
        if st not in (200, 201):
            raise RuntimeError(f"delete failed: {body}")
    return len(ids)


class DocumentIn(pydantic.BaseModel):
    collection: str
    doc_id: str


class ChiefDirectiveIn(pydantic.BaseModel):
    text: str
    title: str = ""


class DecisionAnswerIn(pydantic.BaseModel):
    choice: str = ""


class BrainSyncIn(pydantic.BaseModel):
    collection: str = ""
    model: str = ""
    scopes: list[str] | None = None
    limit: int = 2000


class BrainImportIn(pydantic.BaseModel):
    collection: str
    limit: int = 5000


class CodeIndexIn(pydantic.BaseModel):
    workspace: str
    collection: str = ""
    model: str = ""


class BudgetIn(pydantic.BaseModel):
    limit: int = 0
    model: str = ""


_AUTO_INDEX_LAST: dict = {}


def _safe_repo_path(path: str) -> str:
    p = str(path or "").strip()
    if not p:
        return ""
    if p.startswith(("/", "\\")) or ".." in p.replace("\\", "/").split("/"):
        raise HTTPException(400, "path must stay inside the workspace")
    return p


def _git_run(ws: str, args: list) -> dict:
    try:
        r = subprocess.run(["git", "-C", ws] + args, capture_output=True,
                           text=True, timeout=25)
        return {"ok": r.returncode == 0,
                "output": (r.stdout or r.stderr or "")[:40000]}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "output": "git failed: " + str(e)[:300]}


class RepoIndexIn(pydantic.BaseModel):
    chat_id: str = ""
    collection: str = ""


class RepoAutoIn(pydantic.BaseModel):
    enabled: bool = False
    chat_id: str = ""


_BROWSE_SKIP = {".git", "node_modules", "__pycache__", ".venv", "venv",
                "dist", "build", ".next", "target"}


_SANDBOX_BROWSE = r"""
import os,base64,json
p=base64.b64decode(os.environ.get("FARM_BROWSE_PATH","")).decode() or "."
p=os.path.abspath(os.path.expanduser(p))
if os.path.isdir(p):
    items=[]
    try:
        names=sorted(os.listdir(p))
    except Exception as e:
        print(json.dumps({"error":str(e)})); raise SystemExit
    for n in names[:500]:
        f=os.path.join(p,n)
        try: st=os.stat(f)
        except Exception: continue
        items.append({"name":n,"path":f,"abs":f,
                      "type":"dir" if os.path.isdir(f) else "file",
                      "size":st.st_size})
    out={"type":"dir","abs":p,"entries":items}
elif os.path.isfile(p):
    try:
        size=os.path.getsize(p)
        data=open(p,"rb").read(200000)
        try: text=data.decode("utf-8")
        except Exception: text=data.decode("latin-1")
        out={"type":"file","abs":p,"size":size,"content":text}
    except Exception as e:
        out={"error":str(e)}
else:
    out={"error":"not found"}
print(json.dumps(out))
"""


async def _sandbox_repo_files(user: str, path: str) -> dict:
    import base64 as _b64
    from farm_addons import terminal
    p = _b64.b64encode(str(path or ".").encode()).decode()
    cmd = "FARM_BROWSE_PATH=" + p + " python3 -c '" + _SANDBOX_BROWSE + "'"
    res = await run_in_threadpool(
        terminal.exec_command, user, cmd, "", "assistant", 30)
    r = res.get("result") if isinstance(res, dict) else {}
    lines = []
    if isinstance(r, dict):
        for item in (r.get("output") or []):
            if isinstance(item, dict):
                lines.append(str(item.get("data") or item.get("text") or ""))
            else:
                lines.append(str(item))
    body = "".join(lines)
    data = {}
    for line in reversed(body.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                data = json.loads(line)
                break
            except Exception:
                continue
    if not data:
        raise HTTPException(400, "Open Terminal is unavailable or returned no listing")
    if data.get("error"):
        raise HTTPException(400, str(data["error"]))
    data.setdefault("workspace", "")
    data["workspace_set"] = False
    data["backend"] = "sandbox"
    return data


class RerankDownloadIn(pydantic.BaseModel):
    force: bool = False
