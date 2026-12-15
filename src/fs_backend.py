"""Backend-neutral file operations for companion, farm-native, and sandbox."""
from __future__ import annotations

import base64
import fnmatch
import glob as globlib
import json
import os
import re
import shutil
import time

MAX_READ = 200000
# Searches stop after this long and say so, instead of walking a huge tree
# (models, NAS mounts) for minutes.
GLOB_BUDGET_S = 20.0
GREP_BUDGET_S = 30.0
# grep skips files bigger than this, and binary files: a multi-GB model file
# has almost no newlines, so reading it "line by line" loads gigabytes.
GREP_MAX_FILE = 4 * 1024 * 1024
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "dist", "build",
             "target", ".next", ".cache"}


def _root() -> str:
    return os.path.expanduser("~")


def _resolve(path: str, root: str | None = None) -> str:
    root = root or _root()
    p = os.path.expanduser(str(path or ""))
    if os.path.isabs(p):
        return os.path.normpath(p)
    cand = os.path.normpath(os.path.join(root, p))
    if os.path.exists(cand):
        return cand
    # Fall back to the app's working directory so repo-relative paths like
    # "src/routes/app.py" resolve when the tool root is the user's home dir.
    alt = os.path.normpath(os.path.join(os.getcwd(), p))
    if os.path.exists(alt):
        return alt
    return cand


def _rel(path: str, root: str | None = None) -> str:
    root = os.path.abspath(root or _root())
    path = os.path.abspath(path)
    try:
        if os.path.commonpath([root, path]) == root:
            return os.path.relpath(path, root).replace(os.sep, "/")
    except Exception:
        pass
    return path.replace(os.sep, "/")


def _safe_companion(owner: str, op: str, args: dict, hid: str = "") -> dict:
    from companion_harness import enqueue_job  # local import avoids cycles
    return enqueue_job(owner, {"kind": "fs", "op": op, "args": args}, 90,
                       harness_id=hid or None)


MAX_LINES = 2000
# A single line longer than this is cut (minified JSON, logs, model files).
MAX_LINE_CHARS = 4000


def _read_lines(p: str, root: str, args: dict) -> dict:
    """Stream a line range: never loads the file, so it works on any size.

    start_line is 1-based. The result carries next_line while more lines
    remain, so an agent can walk a huge file chunk by chunk.
    """
    start = max(1, int(args.get("start_line") or 1))
    count = max(1, min(int(args.get("max_lines") or 500), MAX_LINES))
    budget = max(1, min(int(args.get("max_bytes") or MAX_READ), MAX_READ))
    with open(p, "rb") as fb:
        if b"\0" in fb.read(8192):
            raise ValueError("binary file: use read with offset/max_bytes")
    lines, used, more, last = [], 0, False, start - 1
    with open(p, "r", encoding="utf-8", errors="replace") as f:
        for i, line in enumerate(f, 1):
            if i < start:
                continue
            if len(lines) >= count or used >= budget:
                more = True
                break
            text = line.rstrip("\n")
            if len(text) > MAX_LINE_CHARS:
                text = (text[:MAX_LINE_CHARS]
                        + f" …[line cut, {len(text)} chars]")
            lines.append(f"{i}\t{text}")
            used += len(text) + 1
            last = i
    out = {"path": _rel(p, root), "size": os.path.getsize(p),
           "start_line": start, "end_line": last,
           "content": "\n".join(lines), "truncated": more}
    if more:
        out["next_line"] = last + 1
    return out


def _local(op: str, args: dict) -> dict:
    root = _root()
    if op == "list_dir":
        p = _resolve(args.get("path") or "", root)
        if not os.path.isdir(p):
            raise ValueError("no such directory: " + p)
        limit = max(1, min(int(args.get("limit") or 500), 2000))
        rows = []
        for name in os.listdir(p):
            if len(rows) >= limit:
                break
            full = os.path.join(p, name)
            try:
                st = os.lstat(full)
            except OSError:
                continue
            rows.append({"path": _rel(full, root), "name": name,
                         "type": "dir" if os.path.isdir(full) else
                                 ("link" if os.path.islink(full) else "file"),
                         "size": st.st_size if os.path.isfile(full) else 0,
                         "mtime": int(st.st_mtime * 1000)})
        rows.sort(key=lambda r: (r["type"] != "dir", r["name"].lower()))
        return {"entries": rows, "truncated": len(rows) >= limit}
    if op == "read":
        p = _resolve(args.get("path") or "", root)
        if not os.path.isfile(p):
            if os.path.isdir(p):
                raise ValueError("path is a directory, not a file: " + p +
                                 " (use list_dir)")
            raise ValueError("no such file: " + p)
        if args.get("start_line") or args.get("max_lines"):
            return _read_lines(p, root, args)
        limit = max(1, min(int(args.get("max_bytes") or MAX_READ), MAX_READ))
        offset = max(0, int(args.get("offset") or 0))
        with open(p, "rb") as f:
            f.seek(offset)
            buf = f.read(limit)
        binary = b"\0" in buf
        size = os.path.getsize(p)
        end = offset + len(buf)
        out = {"path": _rel(p, root), "size": size, "offset": offset,
               "truncated": size > end,
               "encoding": "base64" if binary else "utf-8",
               "content": base64.b64encode(buf).decode() if binary
               else buf.decode("utf-8", "replace")}
        if size > end:
            out["next_offset"] = end
        return out
    if op == "glob":
        pat = str(args.get("pattern") or "**/*")
        base = _resolve(args.get("path") or "", root)
        if not os.path.isdir(base):
            raise ValueError("no such directory: " + base)
        limit = max(1, min(int(args.get("limit") or 2000), 5000))
        paths = []
        deadline = time.monotonic() + GLOB_BUDGET_S
        timed_out = False
        pat_n = pat.replace("\\", "/")
        if "**" not in pat_n:
            # No recursion: plain glob is bounded by the pattern itself.
            for p in globlib.iglob(os.path.join(base, pat)):
                if len(paths) >= limit:
                    break
                if os.path.isfile(p):
                    paths.append(_rel(p, root))
        else:
            # Walk once, pruning skipped folders before descending (iglob
            # walked into them and only filtered the results afterwards).
            alts = {pat_n}
            if pat_n.startswith("**/"):
                alts.add(pat_n[3:])
            for dirpath, dirnames, filenames in os.walk(base):
                dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
                if time.monotonic() > deadline:
                    timed_out = True
                    break
                for name in filenames:
                    full = os.path.join(dirpath, name)
                    relb = os.path.relpath(full, base).replace(os.sep, "/")
                    if any(fnmatch.fnmatch(relb, a) for a in alts):
                        paths.append(_rel(full, root))
                        if len(paths) >= limit:
                            break
                if len(paths) >= limit:
                    break
        out = {"paths": sorted(paths),
               "truncated": len(paths) >= limit or timed_out}
        if timed_out:
            out["note"] = (f"stopped after {int(GLOB_BUDGET_S)}s: narrow the "
                           "path or pattern")
        return out
    if op == "grep":
        pat = str(args.get("pattern") or "")
        if not pat:
            raise ValueError("pattern is required")
        rx = re.compile(pat, re.I if args.get("ignore_case") else 0)
        file_glob = str(args.get("glob") or "")
        base = _resolve(args.get("path") or "", root)
        limit = max(1, min(int(args.get("limit") or 200), 1000))
        matches = []
        deadline = time.monotonic() + GREP_BUDGET_S
        if os.path.isfile(base):
            scan = iter([(os.path.dirname(base), [], [os.path.basename(base)])])
        elif os.path.isdir(base):
            scan = os.walk(base)
        else:
            raise ValueError("no such path: " + base)
        for dirpath, dirnames, filenames in scan:
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            if time.monotonic() > deadline:
                return {"matches": matches, "truncated": True,
                        "note": f"stopped after {int(GREP_BUDGET_S)}s: "
                                "narrow the path or add a glob"}
            for name in filenames:
                full = os.path.join(dirpath, name)
                rel = _rel(full, root)
                if file_glob and not fnmatch.fnmatch(rel, file_glob):
                    continue
                try:
                    if os.path.getsize(full) > GREP_MAX_FILE:
                        continue
                    with open(full, "rb") as fb:
                        if b"\0" in fb.read(8192):
                            continue  # binary
                    with open(full, "r", encoding="utf-8") as f:
                        for i, line in enumerate(f, 1):
                            if rx.search(line):
                                matches.append({"path": rel, "line": i,
                                                "text": line.rstrip("\n")[:500]})
                                if len(matches) >= limit:
                                    return {"matches": matches, "truncated": True}
                except (OSError, UnicodeError):
                    continue
        return {"matches": matches, "truncated": False}
    if op == "write":
        p = _resolve(args.get("path") or "", root)
        if args.get("mkdir", True) is not False:
            os.makedirs(os.path.dirname(p), exist_ok=True)
        data = str(args.get("content") or "").encode()
        with open(p, "wb") as f:
            f.write(data)
        return {"path": _rel(p, root), "bytes": len(data)}
    if op == "edit":
        p = _resolve(args.get("path") or "", root)
        old = str(args.get("old_text") or "")
        if not old:
            raise ValueError("old_text is required")
        with open(p, "r", encoding="utf-8") as f:
            before = f.read()
        if old not in before:
            raise ValueError("old_text not found")
        all_ = bool(args.get("replace_all"))
        after = before.replace(old, str(args.get("new_text") or ""),
                                -1 if all_ else 1)
        with open(p, "w", encoding="utf-8") as f:
            f.write(after)
        return {"path": _rel(p, root), "replacements": (-1 if all_ else 1),
                "bytes": len(after.encode())}
    raise ValueError(f"{op} is not supported on this backend; use run_terminal")


_SANDBOX_PY = r'''
import base64, fnmatch, glob, json, os, re
MAX_READ=200000
SKIP={".git","node_modules",".venv","venv","dist","build","target",".next",".cache"}
root=os.path.expanduser("~")
def resolve(p):
    p=os.path.expanduser(str(p or ""))
    return os.path.normpath(p if os.path.isabs(p) else os.path.join(root,p))
def rel(p):
    try:
        if os.path.commonpath([os.path.abspath(root),os.path.abspath(p)])==os.path.abspath(root):
            return os.path.relpath(p,root).replace(os.sep,"/")
    except Exception: pass
    return p.replace(os.sep,"/")
def run(req):
    op=req.get("op"); a=req.get("args") or {}
    if op=="list_dir":
        p=resolve(a.get("path")); lim=max(1,min(int(a.get("limit") or 500),2000)); rows=[]
        for n in os.listdir(p):
            if len(rows)>=lim: break
            f=os.path.join(p,n)
            try: st=os.lstat(f)
            except OSError: continue
            rows.append({"path":rel(f),"name":n,"type":"dir" if os.path.isdir(f) else ("link" if os.path.islink(f) else "file"),"size":st.st_size if os.path.isfile(f) else 0,"mtime":int(st.st_mtime*1000)})
        rows.sort(key=lambda r:(r["type"]!="dir",r["name"].lower()))
        return {"entries":rows,"truncated":len(rows)>=lim}
    if op=="read" and (a.get("start_line") or a.get("max_lines")):
        p=resolve(a.get("path")); st=max(1,int(a.get("start_line") or 1)); cnt=max(1,min(int(a.get("max_lines") or 500),2000)); bud=max(1,min(int(a.get("max_bytes") or MAX_READ),MAX_READ))
        with open(p,"rb") as fb:
            if b"\0" in fb.read(8192): raise ValueError("binary file: use read with offset/max_bytes")
        out=[]; used=0; more=False; last=st-1
        with open(p,encoding="utf-8",errors="replace") as f:
            for i,l in enumerate(f,1):
                if i<st: continue
                if len(out)>=cnt or used>=bud: more=True; break
                t=l.rstrip("\n")
                if len(t)>4000: t=t[:4000]+" …[line cut, %d chars]"%len(t)
                out.append("%d\t%s"%(i,t)); used+=len(t)+1; last=i
        r={"path":rel(p),"size":os.path.getsize(p),"start_line":st,"end_line":last,"content":"\n".join(out),"truncated":more}
        if more: r["next_line"]=last+1
        return r
    if op=="read":
        p=resolve(a.get("path")); lim=max(1,min(int(a.get("max_bytes") or MAX_READ),MAX_READ)); off=max(0,int(a.get("offset") or 0))
        with open(p,"rb") as f: f.seek(off); b=f.read(lim)
        sz=os.path.getsize(p); end=off+len(b)
        return {"path":rel(p),"size":sz,"offset":off,"truncated":sz>end,**({"next_offset":end} if sz>end else {}),"encoding":"base64" if b"\0" in b else "utf-8","content":base64.b64encode(b).decode() if b"\0" in b else b.decode("utf-8","replace")}
    if op=="glob":
        base=resolve(a.get("path")); pat=str(a.get("pattern") or "**/*"); lim=max(1,min(int(a.get("limit") or 2000),5000)); out=[]
        for p in glob.iglob(os.path.join(base,pat),recursive=True):
            if len(out)>=lim: break
            if any(x in SKIP for x in os.path.relpath(p,base).split(os.sep)): continue
            if os.path.isfile(p): out.append(rel(p))
        return {"paths":sorted(out),"truncated":len(out)>=lim}
    if op=="grep":
        pat=str(a.get("pattern") or ""); rx=re.compile(pat,re.I if a.get("ignore_case") else 0); fg=str(a.get("glob") or ""); base=resolve(a.get("path")); lim=max(1,min(int(a.get("limit") or 200),1000)); out=[]
        for dp,dn,fn in os.walk(base):
            dn[:]=[d for d in dn if d not in SKIP]
            for n in fn:
                f=os.path.join(dp,n); r=rel(f)
                if fg and not fnmatch.fnmatch(r,fg): continue
                try:
                    if os.path.getsize(f)>4*1024*1024: continue
                    with open(f,"rb") as fb:
                        if b"\0" in fb.read(8192): continue
                    for i,l in enumerate(open(f,encoding="utf-8",errors="ignore"),1):
                        if rx.search(l):
                            out.append({"path":r,"line":i,"text":l.rstrip("\n")[:500]})
                            if len(out)>=lim: return {"matches":out,"truncated":True}
                except OSError: pass
        return {"matches":out,"truncated":False}
    if op=="write":
        p=resolve(a.get("path")); os.makedirs(os.path.dirname(p),exist_ok=True); data=str(a.get("content") or "").encode(); open(p,"wb").write(data); return {"path":rel(p),"bytes":len(data)}
    if op=="edit":
        p=resolve(a.get("path")); old=str(a.get("old_text") or "")
        if not old: raise ValueError("old_text is required")
        before=open(p,encoding="utf-8").read()
        if old not in before: raise ValueError("old_text not found")
        after=before.replace(old,str(a.get("new_text") or ""),-1 if a.get("replace_all") else 1)
        open(p,"w",encoding="utf-8").write(after); return {"path":rel(p),"replacements":-1 if a.get("replace_all") else 1,"bytes":len(after.encode())}
    raise ValueError(op+" is not supported on this backend; use run_terminal")
print(json.dumps(run(json.loads(base64.b64decode(__PAYLOAD__).decode()))))
'''


async def _sandbox(op: str, args: dict, user: str, session: str) -> dict:
    from farm_addons import terminal
    payload = base64.b64encode(json.dumps({"op": op, "args": args}).encode()).decode()
    script = _SANDBOX_PY.replace("__PAYLOAD__", repr(payload))
    enc = base64.b64encode(script.encode()).decode()
    cmd = f"python3 -c \"import base64;exec(base64.b64decode('{enc}').decode())\""
    res = await __import__("asyncio").to_thread(
        terminal.exec_command, user, cmd, "", session, 60)
    out = terminal._output_data(res).strip()
    try:
        return json.loads(out.splitlines()[-1])
    except Exception as e:
        raise RuntimeError((out or str(e))[:2000])


async def fs_call(op: str, args: dict, *, target: str, owner: str = "",
                  hid: str = "", user: str = "", session: str = "") -> dict:
    if target == "companion":
        res = await _safe_companion(owner, op, args, hid)
        if not res.get("ok"):
            raise RuntimeError(str(res.get("error") or "companion file job failed"))
        data = res.get("data")
        if isinstance(data, dict) and data.get("error"):
            raise RuntimeError(str(data["error"]))
        return data if isinstance(data, dict) else {"data": data}
    if target == "farm":
        # LSP runs on the farm host in a worker thread (blocking stdio client).
        if str(op).startswith("lsp_"):
            import asyncio
            from lsp_backend import call as lsp_call
            return await asyncio.to_thread(lsp_call, op, args, _root())
        # File work runs in a worker thread: done inline, a slow glob/grep
        # froze the whole server (other tool calls, every live stream, health
        # checks -> the UI's reconnect overlay) until it finished.
        import asyncio
        return await asyncio.to_thread(_local, op, args)
    if target == "sandbox":
        return await _sandbox(op, args, user or "assistant", session or "assistant")
    raise RuntimeError("unknown fs backend: " + str(target))
