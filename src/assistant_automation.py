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
import ssl
import time
import urllib.parse
import uuid
from datetime import datetime

import httpx

from farm_addons import config
import model_retry

DB_NAME = "assistant_automations.sqlite"
_RUNNING: set[str] = set()
_LIVE: dict[str, dict] = {}


def is_running(job_id: str) -> bool:
    return str(job_id or "") in _RUNNING


def live_state(job_id: str) -> dict:
    jid = str(job_id or "")
    st = _LIVE.get(jid) or {}
    return {
        "job_id": jid,
        "running": jid in _RUNNING,
        "status": "running" if jid in _RUNNING else (st.get("status") or "idle"),
        "output": str(st.get("output") or "")[-200000:],
        "trace": list(st.get("trace") or [])[-400:],
        "error": str(st.get("error") or "")[:4000],
        "started": st.get("started") or 0,
    }


def _live_set(jid: str, **fields) -> None:
    if not jid:
        return
    st = _LIVE.setdefault(jid, {"status": "running", "output": "",
                                "started": time.time()})
    st.update(fields)
    if len(_LIVE) > 200:
        for key in list(_LIVE)[:len(_LIVE) - 200]:
            _LIVE.pop(key, None)


def _live_append(jid: str, text: str) -> None:
    if not jid or not text:
        return
    st = _LIVE.get(jid)
    if st is None:
        st = {"status": "running", "output": "", "started": time.time()}
        _LIVE[jid] = st
    st["output"] = (str(st.get("output") or "") + str(text))[-200000:]
_SCHEDULED: set[str] = set()
_TASKS: set[asyncio.Task] = set()
_SEM: asyncio.Semaphore | None = None
_TASK = None
_TICK = 15
MAX_CONCURRENT = 4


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
        state_json TEXT DEFAULT '', max_rounds INTEGER DEFAULT 0,
        max_tokens INTEGER DEFAULT 0, trigger_type TEXT DEFAULT 'cron',
        trigger_event TEXT DEFAULT '',
        base TEXT DEFAULT '', user TEXT DEFAULT '', created REAL DEFAULT 0
    )""")
    for col, decl in (("state_json", "TEXT DEFAULT ''"),
                      ("max_rounds", "INTEGER DEFAULT 0"),
                      ("max_tokens", "INTEGER DEFAULT 0"),
                      ("last_outcome", "TEXT DEFAULT ''"),
                      ("trigger_type", "TEXT DEFAULT 'cron'"),
                      ("trigger_event", "TEXT DEFAULT ''"),
                      ("deliver", "TEXT DEFAULT 'inbox'"),
                      ("chat_id", "TEXT DEFAULT ''"),
                      ("ask_options", "TEXT DEFAULT ''")):
        try: c.execute(f"ALTER TABLE jobs ADD COLUMN {col} {decl}")
        except Exception: pass
    try: c.execute("ALTER TABLE runs ADD COLUMN outcome TEXT DEFAULT ''")
    except Exception: pass
    c.execute("""CREATE TABLE IF NOT EXISTS runs (
        id TEXT PRIMARY KEY, job_id TEXT NOT NULL, owner TEXT NOT NULL,
        started REAL, finished REAL, status TEXT, output TEXT, error TEXT,
        outcome TEXT DEFAULT ''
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
    trigger_type = str(data.get("trigger_type") or "cron").strip()
    trigger_event = str(data.get("trigger_event") or "").strip()
    cron = str(data.get("cron") or "").strip()
    if trigger_type == "cron":
        if not cron:
            raise ValueError("cron/interval schedule is required")
        nr = next_run(cron)
    elif trigger_type == "once":
        if not cron:
            raise ValueError("one-time trigger time is required")
        try:
            nr = datetime.fromisoformat(cron).timestamp()
        except Exception:
            raise ValueError("one-time trigger must be an ISO date/time")
    elif trigger_type == "event":
        if not trigger_event:
            raise ValueError("event trigger is required")
        nr = 0
    else:
        raise ValueError("unsupported trigger type")
    deliver = str(data.get("deliver") or "inbox").strip().lower()
    if deliver not in ("inbox", "chat", "ask"):
        deliver = "inbox"
    raw_opts = data.get("ask_options")
    if isinstance(raw_opts, str):
        ask_json = raw_opts or "[]"
    else:
        try:
            ask_json = json.dumps(raw_opts or [])
        except Exception:
            ask_json = "[]"
    c = _conn()
    try:
        if job_id:
            c.execute("""UPDATE jobs SET name=?,cron=?,kind=?,target=?,command=?,
                prompt=?,model=?,harness_id=?,workspace=?,offline_policy=?,
                timeout=?,enabled=?,next_run=?,max_rounds=?,max_tokens=?,
                trigger_type=?,trigger_event=?,deliver=?,chat_id=?,ask_options=?
                WHERE id=? AND owner=?""", (
                str(data.get("name") or "Automation")[:120], cron,
                str(data.get("kind") or "task"), str(data.get("target") or "sandbox"),
                str(data.get("command") or ""), str(data.get("prompt") or ""),
                str(data.get("model") or ""), str(data.get("harness_id") or ""),
                str(data.get("workspace") or ""), str(data.get("offline_policy") or "skip"),
                max(1, min(3600, int(data.get("timeout") or 60))),
                1 if data.get("enabled", True) else 0, nr,
                max(0, min(100, int(data.get("max_rounds") or 0))),
                max(0, min(200000, int(data.get("max_tokens") or 0))),
                trigger_type, trigger_event, deliver,
                str(data.get("chat_id") or "")[:120], ask_json, jid, owner))
        else:
            c.execute("""INSERT INTO jobs
                (id,owner,key_enc,name,cron,kind,target,command,prompt,model,
                 harness_id,workspace,offline_policy,timeout,enabled,next_run,
                 max_rounds,max_tokens,trigger_type,trigger_event,deliver,chat_id,
                 ask_options,base,user,created)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
                jid, owner, str(data.get("key_enc") or ""),
                str(data.get("name") or "Automation")[:120], cron,
                str(data.get("kind") or "task"), str(data.get("target") or "sandbox"),
                str(data.get("command") or ""), str(data.get("prompt") or ""),
                str(data.get("model") or ""), str(data.get("harness_id") or ""),
                str(data.get("workspace") or ""), str(data.get("offline_policy") or "skip"),
                max(1, min(3600, int(data.get("timeout") or 60))),
                1 if data.get("enabled", True) else 0, nr,
                max(0, min(100, int(data.get("max_rounds") or 0))),
                max(0, min(200000, int(data.get("max_tokens") or 0))),
                trigger_type, trigger_event, deliver,
                str(data.get("chat_id") or "")[:120], ask_json,
                str(data.get("base") or ""), str(data.get("user") or ""), now))
        c.commit()
        return get_job(owner, jid)
    finally:
        c.close()


def list_runs(owner: str, job_id: str, limit: int = 50) -> list:
    c = _conn()
    try:
        return [_row(r) for r in c.execute(
            "SELECT * FROM runs WHERE owner=? AND job_id=? ORDER BY started DESC LIMIT ?",
            (owner, job_id, max(1, min(200, limit))))]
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


def _record(job: dict, started: float, status: str, output: str,
            error: str = "", outcome: str = "", state: dict | None = None):
    c = _conn()
    try:
        c.execute("""INSERT INTO runs
            (id,job_id,owner,started,finished,status,output,error,outcome)
            VALUES (?,?,?,?,?,?,?,?,?)""", (
            uuid.uuid4().hex, job["id"], job["owner"], started, time.time(),
            status, str(output or "")[:50000], str(error or "")[:4000],
            str(outcome or "")[:40]))
        if state is not None:
            c.execute("""UPDATE jobs SET last_run=?,last_status=?,last_output=?,
                last_outcome=?,state_json=?,next_run=? WHERE id=?""", (
                time.time(), status, str(output or "")[:50000], outcome,
                json.dumps(state, separators=(",", ":"))[:100000],
                (next_run(job["cron"]) if job.get("trigger_type", "cron") == "cron" else 0),
                job["id"]))
        else:
            c.execute("""UPDATE jobs SET last_run=?,last_status=?,last_output=?,
                last_outcome=?,next_run=? WHERE id=?""", (
                time.time(), status, str(output or "")[:50000], outcome,
                (next_run(job["cron"]) if job.get("trigger_type", "cron") == "cron" else 0),
                job["id"]))
        if job.get("trigger_type") == "once":
            c.execute("UPDATE jobs SET enabled=0,next_run=0 WHERE id=?", (job["id"],))
        c.commit()
    finally:
        c.close()


def _terminal_output(res: dict) -> str:
    try:
        r = res.get("result") if isinstance(res, dict) else None
        if isinstance(r, dict):
            out = r.get("output")
            if isinstance(out, list):
                text = "".join(str(x.get("data") or "") if isinstance(x, dict)
                               else str(x) for x in out)
                code = r.get("exit_code")
                return (f"[exit {code}]\n" if code is not None else "") + text.strip()
            if isinstance(out, str):
                return out.strip()
        if isinstance(res, dict) and res.get("output"):
            return str(res.get("output")).strip()
    except Exception:
        pass
    return ""


def _heartbeat_prompt(job: dict) -> tuple[str, str]:
    try:
        state = json.loads(job.get("state_json") or "{}")
    except Exception:
        state = {}
    system = (
        "You are a scheduled heartbeat for a Llama RPC Farm automation. "
        "Check only what the user asked for. Return ONLY valid JSON with this "
        "shape: {\"outcome\":\"noop|acted|needs_attention\","
        "\"summary\":\"short\",\"notify\":true|false,\"state\":{}}. "
        "Use noop when nothing changed and no action is needed. Do not invent "
        "work. Do not ask questions."
    )
    prompt = (
        "Heartbeat: " + str(job.get("prompt") or "") +
        "\nPrevious state: " + json.dumps(state, ensure_ascii=False)[:8000]
    )
    return system, prompt


# The farm's own HTTPS listener uses a local CA (see FARM_TLS_CA) that is not
# in the system trust store, so httpx's default verify would fail with
# CERTIFICATE_VERIFY_FAILED. Trust that CA explicitly, and fall back to the
# system store when the farm is served over plain HTTP or the CA is absent.
def _client_verify():
    """Trust the farm's own local CA, which is not in the system store."""
    cafile = (os.environ.get("FARM_TLS_CA") or "").strip()
    if not cafile or not os.path.isfile(cafile):
        return True
    try:
        return ssl.create_default_context(cafile=cafile)
    except (ssl.SSLError, OSError):
        # Unreadable/invalid CA: degrade to the system store instead of
        # taking down every agent job.
        return True


def _local_base() -> str:
    """The farm's own listener, reached over loopback.

    Jobs run inside the farm process, so the stored base is only a record of
    the URL the job was created from. That URL can be a public/Tailscale
    address the local cert does not cover, which fails verification with a
    hostname mismatch. Loopback is always covered (IP 127.0.0.1 is in the
    cert SAN) and never leaves the machine.
    """
    if (os.environ.get("FARM_TLS_CERT") or "").strip():
        return "https://127.0.0.1:" + _farm_port()
    return "http://127.0.0.1:" + _farm_port()


def _farm_port() -> str:
    # Source installs use FARM_UI_PORT (app.py/Qdrant proxy); packaged builds
    # bind LLAMA_FARM_PORT (packaging/app_entry.py). Fall back to the default.
    for name in ("FARM_UI_PORT", "LLAMA_FARM_PORT"):
        val = (os.environ.get(name) or "").strip()
        if val:
            return val
    return "8199"


def _resolve_base(job: dict) -> str:
    """Use the stored base only when it points somewhere other than this farm.

    A stored base aimed at the farm's own port is rewritten to loopback so
    cert-hostname mismatches cannot break self-calls.
    """
    stored = str(job.get("base") or "").strip().rstrip("/")
    if not stored:
        return _local_base()
    try:
        parts = urllib.parse.urlsplit(stored)
        port = str(parts.port or (443 if parts.scheme == "https" else 80))
    except ValueError:
        return _local_base()
    return _local_base() if port == _farm_port() else stored


_AUTOMATION_SYSTEM = (
    "This is a scheduled automation run for the user. The user sees ONLY your "
    "final assistant message as the automation result/alert. Do not narrate "
    "your process or list what you are about to do in the final message. Use "
    "tools as needed, then end with the deliverable itself: a concise, "
    "structured summary (short heading + bullets) unless the automation asks "
    "for a file/artifact or a connected service, in which case produce that "
    "and summarize it. Use as many tool steps as the work needs; aim to finish "
    "within roughly 200 tool rounds, but that is guidance, not a hard limit. "
    "Do not stop early or skip verification to save rounds. If the requested "
    "delivery format or target is unclear, use ask_user instead of guessing."
)


async def _run_agent(job: dict, key: str, agent_id: str = "") -> str:
    import assistant_agents
    heartbeat = job.get("kind") == "heartbeat"
    if heartbeat:
        system, prompt = _heartbeat_prompt(job)
    else:
        system, prompt = _AUTOMATION_SYSTEM, (job.get("prompt") or "")
    # Automations are long-running research jobs; a 1M-context model should not
    # be stopped by an arbitrary tool-round cap (a low cap truncated a digest
    # mid-research and stored only the opening narration). 0 = unlimited in the
    # chat loop; the run can still be stopped from the UI.
    _rounds = 0
    body = {
        "model": job.get("model") or "",
        "messages": [{"role": "user", "content": prompt}],
        "system_prompt": system,
        "chat_id": "",
        "max_rounds": _rounds,
        "max_tokens": int(job.get("max_tokens") or 0),
        # Background work must never inherit Continue mode: it would replay
        # huge histories across providers/harnesses.
        "no_continue": True,
    }
    base = _resolve_base(job)
    jid = str(job.get("id") or "")
    out = []
    trace = []          # ordered live trace: content / reasoning / tool rows
    final_text = ""

    last_card = [0.0]

    def _push_text(kind, text):
        text = str(text or "")
        if not text:
            return
        if trace and trace[-1].get("kind") == kind:
            trace[-1]["text"] = (str(trace[-1].get("text") or "") + text)[-200000:]
        else:
            trace.append({"kind": kind, "text": text[-200000:]})
        if agent_id:
            assistant_agents.append_live(agent_id, text,
                                         reasoning=(kind == "reasoning"))
            now = time.time()
            if now - last_card[0] >= 1.0:
                last_card[0] = now
                assistant_agents.set_status(agent_id, "running")

    def _tool_row(index, tid, name, args=None, output=None):
        row = None
        for t in reversed(trace):
            if t.get("kind") != "tool" or t.get("output") is not None:
                continue
            if (tid and t.get("streamId") == tid) or \
                    (index is not None and t.get("streamIndex") == index) or \
                    (name and t.get("name") == name):
                row = t
                break
        if row is None:
            row = {"kind": "tool", "name": name or "tool", "args": args or "",
                   "output": None, "streamId": tid or "", "streamIndex": index}
            trace.append(row)
        if name:
            row["name"] = name
        if args not in (None, ""):
            row["args"] = args
        if output is not None:
            row["output"] = str(output)
        if agent_id:
            assistant_agents.add_step(
                agent_id, "tool_call" if output is None else "tool_result",
                str(name or "tool"),
                str(args if output is None else output or "")[:1000])
        return row

    _live_set(jid, trace=trace, output="")

    # Agent automations run until the deliverable is done; there is no total
    # timeout. Keepalives flow every few seconds, and the chat loop detects a
    # stuck/repeating tool call and pauses itself. A dead connection still
    # errors via TCP.
    async with httpx.AsyncClient(
            timeout=httpx.Timeout(connect=30.0, read=None, write=60.0, pool=60.0),
            verify=_client_verify()) as c:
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
                if ev.get("final"):
                    final_text = str(ev.get("final") or "")
                for ch in (ev.get("choices") or []):
                    d = ch.get("delta") or {}
                    rd = d.get("reasoning_content") or d.get("reasoning") or ""
                    if rd:
                        _push_text("reasoning", rd)
                    if d.get("content"):
                        chunk = str(d["content"])
                        out.append(chunk)
                        _push_text("content", chunk)
                        _live_set(jid, output=("".join(out))[-200000:])
                tcd = ev.get("tool_call_delta")
                if tcd:
                    _tool_row(tcd.get("index"), tcd.get("id"),
                              tcd.get("name"), tcd.get("arguments"))
                tc = ev.get("tool_call")
                if tc:
                    _tool_row(tc.get("index"), tc.get("id"),
                              tc.get("name"), tc.get("arguments"))
                tr = ev.get("tool_result")
                if tr:
                    _tool_row(None, "", tr.get("name"),
                              output=tr.get("output") or "")
    if not final_text:
        last_tool = max((i for i, t in enumerate(trace)
                         if t.get("kind") == "tool"), default=-1)
        tail = [t.get("text") for t in trace[last_tool + 1:]
                if t.get("kind") == "content"]
        final_text = (tail[-1] if tail else "") or "".join(out)
    return final_text


def _heartbeat_result(job: dict, text: str) -> tuple[str, dict, str]:
    raw = str(text or "").strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        raw = raw[raw.find("{"):] if "{" in raw else raw
    try:
        data = json.loads(raw)
    except Exception:
        low = raw.lower()
        outcome = "noop" if ("no change" in low or "noop" in low or "nothing to do" in low) else "acted"
        return outcome, {}, raw[:1000]
    outcome = str(data.get("outcome") or "acted")
    if outcome not in ("noop", "acted", "needs_attention"):
        outcome = "acted"
    state = data.get("state") if isinstance(data.get("state"), dict) else {}
    summary = str(data.get("summary") or raw)[:2000]
    return outcome, state, summary


async def _notify(job: dict, outcome: str, summary: str, failed: bool = False):
    if not failed and job.get("kind") == "heartbeat" and outcome == "noop":
        return
    try:
        import assistant_events
        import assistant_notifications
        import companion_harness
        note = {
            "type": "notification",
            "notification": {
                "job_id": job.get("id"), "name": job.get("name"),
                "target": job.get("target"), "outcome": outcome,
                "status": "failed" if failed else "succeeded",
                "summary": summary,
            },
        }
        stored = assistant_notifications.add(job["owner"], note["notification"])
        note["notification"] = stored
        assistant_events.publish(job["owner"], note)
        await companion_harness.broadcast_event(job["owner"], note)
    except Exception:
        pass


async def _deliver(job: dict, summary: str, outcome: str = "",
                     failed: bool = False):
    """Route a finished automation to chat or an ask_user question.

    inbox is the default notification (handled by _notify); chat posts into an
    existing chat_id; ask surfaces an ask_user question and waits briefly."""
    mode = str(job.get("deliver") or "inbox").strip().lower()
    if mode not in ("chat", "ask"):
        return
    owner = str(job.get("owner") or "")
    if not owner:
        return
    name = str(job.get("name") or "Automation")
    status = "failed" if failed else "succeeded"
    text = f"**Automation · {name}** · {status}\n\n{summary}"
    if mode == "chat":
        cid = str(job.get("chat_id") or "").strip()
        if not cid:
            return
        try:
            from routes import assistant as A
            import secrets_vault
            import assistant_events
            key = secrets_vault.decrypt_value(job.get("key_enc") or "")
            if A._append_chat_message(owner, key, cid,
                                      {"role": "assistant",
                                       "content": text[:20000]}):
                assistant_events.publish(owner, {
                    "type": "chats", "action": "saved", "chat_id": cid})
        except Exception:
            pass
        return
    try:
        from routes import assistant as A
        import asyncio as _a
        import json as _j
        opts = []
        try:
            raw = job.get("ask_options") or ""
            v = raw if isinstance(raw, list) else _j.loads(raw or "[]")
            if isinstance(v, list):
                opts = [str(x)[:80] for x in v][:6]
        except Exception:
            opts = []
        if not opts:
            opts = ["Acknowledge", "Stop this automation", "Snooze 1h"]
        q = {"questions": [{
            "header": "Automation",
            "question": f"{name}: {str(summary)[:800]}",
            "options": opts, "allow_custom": True}]}
        try:
            ans = await _a.wait_for(
                A._ask_user_via_events(owner, q, "automation"), timeout=900)
        except Exception:
            ans = None
        if ans and "stop" in str(ans).lower():
            try:
                set_enabled(owner, str(job.get("id") or ""), False)
            except Exception:
                pass
    except Exception:
        pass


async def run_job(job: dict) -> dict:
    jid = str(job.get("id") or "")
    if jid in _RUNNING:
        return {"ok": False, "error": "already running"}
    _RUNNING.add(jid)
    started = time.time()
    _live_set(jid, status="running", output="", error="", started=started,
              trace=[])
    try:
        target = job.get("target") or "sandbox"
        if target == "sandbox":
            from farm_addons import terminal
            res = await asyncio.to_thread(
                terminal.exec_command, job.get("user") or "console",
                job.get("command") or "", "", "automation",
                int(job.get("timeout") or 60), 20000)
            text = (_terminal_output(res) or json.dumps(res, default=str))[:20000]
        elif target == "companion":
            import companion_harness
            hid = job.get("harness_id") or None
            policy = job.get("offline_policy") or "skip"
            if not companion_harness.connected(job["owner"], hid):
                if policy == "queue":
                    _live_set(jid, status="running",
                              output="Waiting for the companion to reconnect…\n")
                    if not await companion_harness.wait_connected(
                            job["owner"], hid, 300.0):
                        return {"ok": False,
                                "error": "companion offline (queued; waiting timed out)"}
                else:
                    raise RuntimeError("companion offline")
            res = await companion_harness.enqueue(
                job["owner"], job.get("command") or "",
                job.get("workspace") or "", int(job.get("timeout") or 60),
                harness_id=hid)
            if not res.get("ok") and res.get("retryable") and policy == "queue":
                _live_set(jid, status="running",
                          output="Companion dropped the job; waiting to retry…\n")
                if await companion_harness.wait_connected(job["owner"], hid, 180.0):
                    res = await companion_harness.enqueue(
                        job["owner"], job.get("command") or "",
                        job.get("workspace") or "", int(job.get("timeout") or 60),
                        harness_id=hid)
            if not res.get("executed"):
                raise RuntimeError(str(res.get("error") or "harness failed"))
            if res.get("exit_code") not in (0, None):
                raise RuntimeError(
                    f"command exited {res.get('exit_code')}: "
                    + str(res.get("output") or "")[:2000])
            text = str(res.get("output") or "")
        elif target == "agent":
            import assistant_agents
            key = __import__("secrets_vault").decrypt_value(job["key_enc"])
            agent = assistant_agents.create(
                job["owner"], "", "Automation · " + str(job.get("name") or "task"),
                str(job.get("model") or ""), str(job.get("prompt") or ""),
                parent_chat="")
            agent["automation_id"] = jid
            aid = agent["id"]
            assistant_agents.set_status(aid, "running", started=time.time())
            _last = None
            for _attempt in range(3):
                try:
                    text = await _run_agent(job, key, agent_id=aid)
                    assistant_agents.set_result(aid, text)
                    assistant_agents.set_status(aid, "done", ended=time.time(),
                                                result=text)
                    break
                except Exception as e:  # noqa: BLE001
                    _last = e
                    _steps = 0
                    try:
                        _steps = len((assistant_agents.get(aid) or {}).get(
                            "steps") or [])
                    except Exception:
                        _steps = 1
                    if (_attempt < 2 and _steps == 0
                            and model_retry.is_retryable(str(e))):
                        _live_set(jid, status="running", output=
                                  "Transient error, retrying "
                                  f"({_attempt + 1}/2): {str(e)[:200]}\n")
                        await asyncio.sleep(min(2 ** _attempt, 8))
                        continue
                    assistant_agents.set_status(aid, "error", ended=time.time(),
                                                error=str(e)[:4000])
                    raise
            else:
                raise _last or RuntimeError("agent failed")
        else:
            raise RuntimeError("unsupported target: " + target)
        outcome = ""
        state = None
        summary = text
        if job.get("kind") == "heartbeat":
            outcome, state, summary = _heartbeat_result(job, text)
        _live_set(jid, status="succeeded", output=str(text or "")[-200000:], error="")
        _record(job, started, "succeeded", text, outcome=outcome, state=state)
        await _notify(job, outcome or "acted", summary)
        await _deliver(job, summary, outcome or "acted")
        return {"ok": True, "output": text, "outcome": outcome}
    except Exception as e:
        _live_set(jid, status="failed", error=str(e))
        _record(job, started, "failed", "", str(e))
        await _notify(job, "failed", str(e), failed=True)
        await _deliver(job, str(e), "failed", failed=True)
        return {"ok": False, "error": str(e)}
    finally:
        _RUNNING.discard(jid)


async def run_now(owner: str, job_id: str) -> dict:
    job = get_job(owner, job_id)
    if not job:
        return {"ok": False, "error": "job not found"}
    return await run_job(job)


def start_now(owner: str, job_id: str) -> dict:
    """Start a run as a detached background task.

    A manual/agent-triggered run must NOT be awaited inside the triggering
    chat's request: stopping or deleting that chat would cancel the run.
    Return immediately; progress is visible via live_state()/notifications.
    """
    job = get_job(owner, job_id)
    if not job:
        return {"ok": False, "error": "job not found"}
    jid = str(job.get("id") or "")
    if jid in _RUNNING:
        return {"ok": False, "error": "already running"}

    async def _runner():
        try:
            if _SEM is not None:
                async with _SEM:
                    await run_job(job)
            else:
                await run_job(job)
        except Exception:
            pass

    task = asyncio.create_task(_runner())
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)
    return {"ok": True, "started": True, "job_id": jid, "running": True}


def _schedule(job: dict):
    jid = str(job.get("id") or "")
    if not jid or jid in _SCHEDULED or jid in _RUNNING:
        return
    _SCHEDULED.add(jid)

    async def _wrapped():
        try:
            if _SEM is not None:
                async with _SEM:
                    await run_job(job)
            else:
                await run_job(job)
        finally:
            _SCHEDULED.discard(jid)

    task = asyncio.create_task(_wrapped())
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


async def fire_event(owner: str, event: str, payload: dict | None = None):
    c = _conn()
    try:
        jobs = [_row(r) for r in c.execute(
            "SELECT * FROM jobs WHERE owner=? AND enabled=1 AND trigger_type='event' "
            "AND trigger_event=?", (owner, str(event or "")))]
    finally:
        c.close()
    for job in jobs:
        _schedule(job)


async def _tick():
    c = _conn()
    try:
        due = [_row(r) for r in c.execute(
            "SELECT * FROM jobs WHERE enabled=1 AND next_run>0 AND next_run<=?",
            (time.time(),))]
    finally:
        c.close()
    for job in due:
        _schedule(job)


async def _loop():
    while True:
        try:
            await _tick()
        except Exception:
            pass
        await asyncio.sleep(_TICK)


async def start():
    global _TASK, _SEM
    _conn().close()
    if _SEM is None:
        _SEM = asyncio.Semaphore(MAX_CONCURRENT)
    if _TASK is None or _TASK.done():
        _TASK = asyncio.create_task(_loop())


async def stop():
    global _TASK, _SEM
    if _TASK:
        _TASK.cancel()
        try:
            await _TASK
        except Exception:
            pass
        _TASK = None
    for task in list(_TASKS):
        task.cancel()
    if _TASKS:
        await asyncio.gather(*list(_TASKS), return_exceptions=True)
    _TASKS.clear()
    _SCHEDULED.clear()
    _SEM = None
