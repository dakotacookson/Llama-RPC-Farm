"""Farm-owned assistant automations: cron, tasks, and heartbeats.

Jobs are owned by an access-key identity and store only an encrypted key.
Execution happens in the farm process; Open Terminal/companion commands are
routed through their normal APIs. This is deliberately not OS cron.
"""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import time
import uuid
from datetime import datetime

import httpx

from farm_addons import config

DB_NAME = "assistant_automations.sqlite"
_RUNNING: set[str] = set()
_TASK = None
_TICK = 15


def _db_path() -> str:
    return os.path.join(config.config_dir(), DB_NAME)


def _conn():
    p = _db_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    c = sqlite3.connect(p)
    c.row_factory = sqlite3.Row
    c.execute("""CREATE TABLE IF NOT EXISTS jobs (
        id TEXT PRIMARY KEY, owner TEXT NOT NULL, key_enc TEXT NOT NULL,
        name TEXT NOT NULL, cron TEXT NOT NULL, kind TEXT NOT NULL,
        target TEXT NOT NULL, command TEXT DEFAULT '', prompt TEXT DEFAULT '',
        model TEXT DEFAULT '', harness_id TEXT DEFAULT '',
        workspace TEXT DEFAULT '', offline_policy TEXT DEFAULT 'skip',
        timeout INTEGER DEFAULT 60, enabled INTEGER DEFAULT 1,
        next_run REAL DEFAULT 0, last_run REAL DEFAULT 0,
        last_status TEXT DEFAULT '', last_output TEXT DEFAULT '',
        base TEXT DEFAULT '', user TEXT DEFAULT '', created REAL DEFAULT 0
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS runs (
        id TEXT PRIMARY KEY, job_id TEXT NOT NULL, owner TEXT NOT NULL,
        started REAL, finished REAL, status TEXT, output TEXT, error TEXT
    )""")
    c.commit()
    return c


def _row(r):
    return dict(r) if r else None


def next_run(cron: str, after: float | None = None) -> float:
    from croniter import croniter
    base = datetime.fromtimestamp(after or time.time())
    return croniter(str(cron).strip(), base).get_next(datetime).timestamp()


def list_jobs(owner: str) -> list:
    c = _conn()
    try:
        return [_row(r) for r in c.execute(
            "SELECT * FROM jobs WHERE owner=? ORDER BY created DESC", (owner,))]
    finally:
        c.close()


def get_job(owner: str, job_id: str):
    c = _conn()
    try:
        return _row(c.execute("SELECT * FROM jobs WHERE id=? AND owner=?",
                              (job_id, owner)).fetchone())
    finally:
        c.close()


def save_job(owner: str, data: dict, job_id: str = "") -> dict:
    now = time.time()
    jid = job_id or uuid.uuid4().hex
    cron = str(data.get("cron") or "").strip()
    if not cron:
        raise ValueError("cron/interval schedule is required")
    nr = next_run(cron)
    c = _conn()
    try:
        if job_id:
            c.execute("""UPDATE jobs SET name=?,cron=?,kind=?,target=?,command=?,
                prompt=?,model=?,harness_id=?,workspace=?,offline_policy=?,
                timeout=?,enabled=?,next_run=? WHERE id=? AND owner=?""", (
                str(data.get("name") or "Automation")[:120], cron,
                str(data.get("kind") or "task"), str(data.get("target") or "sandbox"),
                str(data.get("command") or ""), str(data.get("prompt") or ""),
                str(data.get("model") or ""), str(data.get("harness_id") or ""),
                str(data.get("workspace") or ""), str(data.get("offline_policy") or "skip"),
                max(1, min(3600, int(data.get("timeout") or 60))),
                1 if data.get("enabled", True) else 0, nr, jid, owner))
        else:
            c.execute("""INSERT INTO jobs
                (id,owner,key_enc,name,cron,kind,target,command,prompt,model,
                 harness_id,workspace,offline_policy,timeout,enabled,next_run,
                 base,user,created)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
                jid, owner, str(data.get("key_enc") or ""),
                str(data.get("name") or "Automation")[:120], cron,
                str(data.get("kind") or "task"), str(data.get("target") or "sandbox"),
                str(data.get("command") or ""), str(data.get("prompt") or ""),
                str(data.get("model") or ""), str(data.get("harness_id") or ""),
                str(data.get("workspace") or ""), str(data.get("offline_policy") or "skip"),
                max(1, min(3600, int(data.get("timeout") or 60))),
                1 if data.get("enabled", True) else 0, nr,
                str(data.get("base") or ""), str(data.get("user") or ""), now))
        c.commit()
        return get_job(owner, jid)
    finally:
        c.close()


def delete_job(owner: str, job_id: str) -> bool:
    c = _conn()
    try:
        c.execute("DELETE FROM jobs WHERE id=? AND owner=?", (job_id, owner))
        c.commit()
        return c.total_changes > 0
    finally:
        c.close()


def set_enabled(owner: str, job_id: str, enabled: bool) -> dict | None:
    c = _conn()
    try:
        c.execute("UPDATE jobs SET enabled=? WHERE id=? AND owner=?",
                  (1 if enabled else 0, job_id, owner))
        c.commit()
        return get_job(owner, job_id)
    finally:
        c.close()


def _record(job: dict, started: float, status: str, output: str, error: str = ""):
    c = _conn()
    try:
        c.execute("""INSERT INTO runs
            (id,job_id,owner,started,finished,status,output,error)
            VALUES (?,?,?,?,?,?,?,?)""", (
            uuid.uuid4().hex, job["id"], job["owner"], started, time.time(),
            status, str(output or "")[:50000], str(error or "")[:4000]))
        c.execute("""UPDATE jobs SET last_run=?,last_status=?,last_output=?,
            next_run=? WHERE id=?""", (
            time.time(), status, str(output or "")[:50000],
            next_run(job["cron"]), job["id"]))
        c.commit()
    finally:
        c.close()


async def _run_agent(job: dict, key: str) -> str:
    body = {
        "model": job.get("model") or "",
        "messages": [{"role": "user", "content": job.get("prompt") or ""}],
        "chat_id": "",
    }
    base = (job.get("base") or "http://127.0.0.1:8199").rstrip("/")
    out = []
    async with httpx.AsyncClient(timeout=httpx.Timeout(60, read=1800)) as c:
        async with c.stream("POST", base + "/api/assistant/chat",
                            json=body, headers={"Authorization": "Bearer " + key}) as r:
            if r.status_code >= 400:
                text = (await r.aread()).decode("utf-8", "replace")
                raise RuntimeError(f"assistant HTTP {r.status_code}: {text[:500]}")
            async for line in r.aiter_lines():
                t = (line or "").strip()
                if not t.startswith("data:"):
                    continue
                try:
                    ev = json.loads(t[5:].strip())
                except Exception:
                    continue
                for ch in (ev.get("choices") or []):
                    d = ch.get("delta") or {}
                    if d.get("content"):
                        out.append(str(d["content"]))
    return "".join(out)


async def run_job(job: dict) -> dict:
    if job["id"] in _RUNNING:
        return {"ok": False, "error": "already running"}
    _RUNNING.add(job["id"])
    started = time.time()
    try:
        target = job.get("target") or "sandbox"
        if target == "sandbox":
            from farm_addons import terminal
            res = await asyncio.to_thread(
                terminal.exec_command, job.get("user") or "console",
                job.get("command") or "", "", "automation",
                int(job.get("timeout") or 60), 20000)
            text = json.dumps(res, default=str)[:20000]
        elif target == "companion":
            import companion_harness
            if not companion_harness.connected(job["owner"],
                                               job.get("harness_id") or None):
                if (job.get("offline_policy") or "skip") == "queue":
                    return {"ok": False, "error": "companion offline (queued)"}
                raise RuntimeError("companion offline")
            res = await companion_harness.enqueue(
                job["owner"], job.get("command") or "",
                job.get("workspace") or "", int(job.get("timeout") or 60),
                harness_id=job.get("harness_id") or None)
            if not res.get("ok"):
                raise RuntimeError(str(res.get("error") or "harness failed"))
            text = str(res.get("output") or "")
        elif target == "agent":
            key = __import__("secrets_vault").decrypt_value(job["key_enc"])
            text = await _run_agent(job, key)
        else:
            raise RuntimeError("unsupported target: " + target)
        _record(job, started, "succeeded", text)
        return {"ok": True, "output": text}
    except Exception as e:
        _record(job, started, "failed", "", str(e))
        return {"ok": False, "error": str(e)}
    finally:
        _RUNNING.discard(job["id"])


async def run_now(owner: str, job_id: str) -> dict:
    job = get_job(owner, job_id)
    if not job:
        return {"ok": False, "error": "job not found"}
    return await run_job(job)


async def _tick():
    c = _conn()
    try:
        due = [_row(r) for r in c.execute(
            "SELECT * FROM jobs WHERE enabled=1 AND next_run>0 AND next_run<=?",
            (time.time(),))]
    finally:
        c.close()
    for job in due:
        await run_job(job)


async def _loop():
    while True:
        try:
            await _tick()
        except Exception:
            pass
        await asyncio.sleep(_TICK)


async def start():
    global _TASK
    _conn().close()
    if _TASK is None or _TASK.done():
        _TASK = asyncio.create_task(_loop())


async def stop():
    global _TASK
    if _TASK:
        _TASK.cancel()
        try:
            await _TASK
        except Exception:
            pass
        _TASK = None
