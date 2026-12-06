#!/usr/bin/env python3
"""farmctl — command-line client for the Llama RPC Farm HTTP API.

This is part of the main app (no separate daemon, no direct config access).
Every command talks to the running app at :8199 over HTTP, so it sees the
same in-memory state the UI sees and can reach every clustered machine the
app manages.

Commands:
    status                 cluster + llama-swap status (all machines)
    models                 configured models + variants
    start                  start the llama-swap daemon (no model warmup)
    stop                   stop the llama-swap daemon
    launch --model ID      load/warm ONE model through llama-swap
    unload ID              unload one model (free its VRAM/RAM)
    doctor                 setup/readiness checklist; nonzero on issues
    snapshot               write a redacted JSON snapshot for support
    tune ID                estimate/defaults/start/status/cancel/seed/drift
    assistant              config/chats/history/settings/warm/memory
    board ACTION           boards/cards/comments/attachments/workspace
    ask TEXT --model ID    stream one Assistant reply
    terminal               Open Terminal status/install/exec/artifacts
    addons                 Addons status/compatibility/MCP lifecycle
    deps [--install ID]    host dependency status / OS-aware install
    machine ACTION         list/delete/detect machines
    groups ACTION          list/delete machine groups
    sync ACTION            standalone sync status/now/conflicts/unpair

`start` and `launch` are deliberately separate: llama-swap loads models on
demand, so starting the daemon does not load every configured model. Use
`launch --model` for the model you actually want warm.

Auth: loopback is trusted by the app. From another host pass --key or set
FARMCTL_KEY / FARM_API_KEY. Base URL: --url or FARMCTL_URL (defaults to https when
FARM_TLS_CERT is set, otherwise http://127.0.0.1:8199).

Examples:
    ./farmctl status
    ./farmctl --json status | jq .swap
    ./farmctl models
    ./farmctl start
    ./farmctl launch --model qwen3-8-27b-uncensored-q4-k-m-128k
    ./farmctl unload qwen3-8-27b-uncensored-q4-k-m-128k
    ./farmctl stop
    ./farmctl doctor
    ./farmctl snapshot --out /tmp/farm.json
"""
import argparse
import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from secret_fields import is_secret_key

DEFAULT_URL = ("https://127.0.0.1:8199"
               if os.environ.get("FARM_TLS_CERT")
               else "http://127.0.0.1:8199")
_ENV_URLS = ("FARMCTL_URL", "FARM_URL", "LLAMA_FARM_URL")
_ENV_KEYS = ("FARMCTL_KEY", "FARM_API_KEY", "FARM_ACCESS_KEY")


def _opener():
    """Fresh opener per request: no shared mutable opener across threads."""
    handlers = [urllib.request.ProxyHandler({})]
    cafile = _first_env(("FARMCTL_CA", "FARM_TLS_CA"))
    insecure = bool(_first_env(("FARMCTL_INSECURE", "FARM_TLS_INSECURE")))
    if insecure:
        ctx = ssl._create_unverified_context()
        handlers.append(urllib.request.HTTPSHandler(context=ctx))
    elif cafile:
        ctx = ssl.create_default_context(cafile=cafile)
        handlers.append(urllib.request.HTTPSHandler(context=ctx))
    return urllib.request.build_opener(*handlers)


class FarmError(RuntimeError):
    """The app could not be reached or returned an unexpected response."""


class FarmHTTPError(FarmError):
    """The app answered with a non-2xx status. `.body` is decoded JSON/text."""

    def __init__(self, code, body, url):
        self.code = code
        self.body = body
        detail = body.get("detail") if isinstance(body, dict) else body
        super().__init__(f"HTTP {code} from {url}: {detail or 'request failed'}")


def _first_env(names, default=""):
    for name in names:
        value = (os.environ.get(name) or "").strip()
        if value:
            return value
    return default


def _decode(raw, content_type=""):
    if not raw:
        return {}
    text = raw.decode("utf-8", "replace")
    if "json" in (content_type or "") or text.lstrip().startswith(("{", "[")):
        try:
            return json.loads(text)
        except ValueError:
            pass
    return text


class Client:
    def __init__(self, base, key="", timeout=60.0):
        self.base = (base or DEFAULT_URL).rstrip("/")
        self.key = (key or "").strip()
        self.timeout = float(timeout)

    def request(self, method, path, body=None, timeout=None):
        url = self.base + path
        data = None
        headers = {"Accept": "application/json",
                   "User-Agent": "farmctl/1"}
        if self.key:
            headers["Authorization"] = f"Bearer {self.key}"
        if body is not None:
            data = json.dumps(body, separators=(",", ":")).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, method=method,
                                     headers=headers)
        try:
            with _opener().open(req, timeout=timeout or self.timeout) as resp:
                return _decode(resp.read(8 * 1024 * 1024),
                               resp.headers.get("Content-Type", ""))
        except urllib.error.HTTPError as exc:
            raw = b""
            try:
                raw = exc.read(1024 * 1024)
            except Exception:
                pass
            body_out = _decode(raw, exc.headers.get("Content-Type", "")
                               if exc.headers else "")
            raise FarmHTTPError(exc.code, body_out, url) from exc
        except (urllib.error.URLError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise FarmError(
                f"cannot reach {self.base} ({reason}) — is the farm app "
                f"running? start it with ./run.sh") from exc

    def get(self, path, **kw):
        return self.request("GET", path, **kw)

    def post(self, path, body=None, **kw):
        return self.request("POST", path, {} if body is None else body, **kw)

    def delete(self, path, **kw):
        return self.request("DELETE", path, **kw)

    def request_raw(self, method, path, body=None, timeout=None):
        """Raw bytes response (artifact downloads / logs)."""
        url = self.base + path
        data = None
        headers = {"Accept": "*/*", "User-Agent": "farmctl/1"}
        if self.key:
            headers["Authorization"] = f"Bearer {self.key}"
        if body is not None:
            data = json.dumps(body, separators=(",", ":")).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, method=method,
                                     headers=headers)
        try:
            with _opener().open(req, timeout=timeout or self.timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            raise FarmHTTPError(exc.code, exc.read(4096), url) from exc
        except (urllib.error.URLError, OSError) as exc:
            raise FarmError(f"cannot reach {self.base}: {exc}") from exc

    def upload(self, path, filename, data, content_type="application/octet-stream", timeout=None):
        url = self.base + path
        boundary = "----farmctl" + str(time.time_ns())
        safe_name = os.path.basename(filename or "attachment").replace('"', "")
        body = (b"--" + boundary.encode() + b"\r\n"
                b"Content-Disposition: form-data; name=\"file\"; filename=\"" +
                safe_name.encode() + b"\"\r\n"
                b"Content-Type: " + (content_type or "application/octet-stream").encode() +
                b"\r\n\r\n" + bytes(data) + b"\r\n" +
                b"--" + boundary.encode() + b"--\r\n")
        headers = {"Accept": "application/json", "User-Agent": "farmctl/1",
                   "Content-Type": "multipart/form-data; boundary=" + boundary}
        if self.key:
            headers["Authorization"] = f"Bearer {self.key}"
        req = urllib.request.Request(url, data=body, method="POST", headers=headers)
        try:
            with _opener().open(req, timeout=timeout or self.timeout) as resp:
                return _decode(resp.read(8 * 1024 * 1024),
                               resp.headers.get("Content-Type", ""))
        except urllib.error.HTTPError as exc:
            raise FarmHTTPError(exc.code, exc.read(4096), url) from exc
        except (urllib.error.URLError, OSError) as exc:
            raise FarmError(f"cannot reach {self.base}: {exc}") from exc

    def stream(self, method, path, body=None, timeout=None):
        """Open a streaming response; caller closes it."""
        url = self.base + path
        data = None
        headers = {"Accept": "text/event-stream", "User-Agent": "farmctl/1"}
        if self.key:
            headers["Authorization"] = f"Bearer {self.key}"
        if body is not None:
            data = json.dumps(body, separators=(",", ":")).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, method=method,
                                     headers=headers)
        try:
            return _opener().open(req, timeout=timeout or self.timeout)
        except urllib.error.HTTPError as exc:
            raise FarmHTTPError(exc.code, exc.read(4096), url) from exc
        except (urllib.error.URLError, OSError) as exc:
            raise FarmError(f"cannot reach {self.base}: {exc}") from exc


# --------------------------------------------------------------------------
# formatting helpers
# --------------------------------------------------------------------------

def _safe_get(client, path, timeout=None):
    try:
        return client.get(path, timeout=timeout)
    except FarmError as exc:
        return {"error": str(exc)}


def _num(value, digits=1):
    try:
        return f"{float(value):.{digits}f}"
    except (TypeError, ValueError):
        return "-"


def _short_gpu(name):
    name = str(name or "GPU")
    for prefix in ("NVIDIA GeForce ", "NVIDIA ", "AMD ", "Intel "):
        if name.startswith(prefix):
            name = name[len(prefix):]
            break
    return name


def _print_table(headers, rows):
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(str(cell)))
    line = "  ".join(h.ljust(widths[i]) for i, h in enumerate(headers))
    print(line)
    print("  ".join("-" * widths[i] for i in range(len(headers))))
    for row in rows:
        print("  ".join(str(cell).ljust(widths[i])
                        for i, cell in enumerate(row)))


def _print_json(data):
    print(json.dumps(data, indent=2, sort_keys=False, default=str))


def _swap_summary(swap, loaded):
    if not isinstance(swap, dict) or not swap.get("running"):
        err = swap.get("error") if isinstance(swap, dict) else None
        return f"llama-swap: DOWN{(' — ' + str(err)) if err else ''}"
    host = swap.get("host") or "?"
    port = swap.get("port") or "?"
    ids = []
    if isinstance(loaded, dict):
        ids = loaded.get("loaded") or []
    text = f"llama-swap: UP  {host}:{port}"
    if ids:
        text += f"  loaded: {', '.join(str(i) for i in ids)}"
    else:
        text += "  loaded: (none)"
    if isinstance(loaded, dict) and loaded.get("error"):
        text += f"  [loaded query: {loaded['error']}]"
    return text


def _machine_conf_map(machines):
    if isinstance(machines, list):
        return {m.get("name"): m for m in machines if isinstance(m, dict)}
    return {}


# --------------------------------------------------------------------------
# commands
# --------------------------------------------------------------------------

def cmd_status(args, client):
    with ThreadPoolExecutor(max_workers=4) as pool:
        f_machines = pool.submit(client.get, "/api/machines",
                                 timeout=args.timeout)
        f_stats = pool.submit(client.get, "/api/stats",
                              timeout=args.timeout)
        f_swap = pool.submit(_safe_get, client, "/api/swap/status", 15)
        f_loaded = pool.submit(_safe_get, client, "/api/swap/loaded", 15)
        machines = f_machines.result()
        stats = f_stats.result()
        swap = f_swap.result()
        loaded = f_loaded.result()
    conf = _machine_conf_map(machines)
    stats_rows = (stats or {}).get("data") or []
    by_name = {s.get("name"): s for s in stats_rows if isinstance(s, dict)}

    if args.json:
        _print_json({
            "url": client.base,
            "machines": machines,
            "stats": stats,
            "swap": swap,
            "loaded": loaded,
        })
        return 0

    print(f"Llama RPC Farm  {client.base}")
    print(_swap_summary(swap, loaded))
    print()

    headers = ["MACHINE", "ROLE", "OS", "STATE", "RPC", "GPU",
               "VRAM GiB", "TEMP", "RAM GiB", "CPU"]
    rows = []
    ordered = list(conf.values()) or stats_rows
    for m in ordered:
        name = m.get("name") or "?"
        s = by_name.get(name) or {}
        state = s.get("status") or "unknown"
        gpus = s.get("gpus") or []
        vram_used = sum(float(g.get("mem_used_gb") or 0) for g in gpus)
        vram_total = sum(float(g.get("mem_total_gb") or 0) for g in gpus)
        temps = [float(g.get("temp") or 0) for g in gpus
                 if float(g.get("temp") or 0) > 0]
        rows.append([
            name,
            m.get("role") or s.get("role") or "-",
            m.get("os") or s.get("os") or "-",
            state,
            "yes" if s.get("rpc_running") else "no",
            len(gpus),
            f"{vram_used:.1f}/{vram_total:.1f}" if gpus else "-",
            f"{max(temps):.0f}C" if temps else "-",
            f"{_num(s.get('ram_used_gb'), 0)}/{_num(s.get('ram_total_gb'), 0)}",
            f"{_num(s.get('cpu_pct'), 0)}%",
        ])
    _print_table(headers, rows)

    # Per-GPU detail keeps the main table narrow while still surfacing the
    # exact card that is hot/busy.
    for m in ordered:
        name = m.get("name") or "?"
        s = by_name.get(name) or {}
        gpus = s.get("gpus") or []
        if not gpus:
            continue
        print()
        print(f"{name}:")
        for g in gpus:
            print(f"  {str(g.get('index', '?')):>2} {_short_gpu(g.get('name')):<24} "
                  f"util {_num(g.get('util'), 0):>3}%  "
                  f"mem {_num(g.get('mem_used_gb'))}/{_num(g.get('mem_total_gb'))} GiB  "
                  f"{_num(g.get('temp'), 0):>3}C")

    totals = (stats or {}).get("totals") or {}
    if totals:
        vram = totals.get("vram") or {}
        ram = totals.get("ram") or {}
        cpu = totals.get("cpu") or {}
        print()
        print(f"Totals: VRAM {_num(vram.get('used'))}/{_num(vram.get('total'))} GiB "
              f"({_num(vram.get('pct'))}%)  "
              f"RAM {_num(ram.get('used'))}/{_num(ram.get('total'))} GiB  "
              f"CPU {_num(cpu.get('pct'))}%")
    return 0


def cmd_doctor(args, client):
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_readiness = pool.submit(_safe_get, client, "/api/readiness",
                                  args.timeout)
        f_swap = pool.submit(_safe_get, client, "/api/swap/status", 15)
        readiness = f_readiness.result()
        swap = f_swap.result()
    readiness_error = ""
    if isinstance(readiness, dict) and readiness.get("error"):
        readiness_error = str(readiness["error"])
        readiness = {}

    if args.json:
        _print_json({"url": client.base, "readiness": readiness,
                     "readiness_error": readiness_error, "swap": swap})
        return 0 if (readiness.get("ready_all")
                     and isinstance(swap, dict) and swap.get("running")) else 1

    issues = 0
    print(f"Llama RPC Farm doctor  {client.base}")
    print()
    rows = (readiness or {}).get("machines") or {}
    if not rows:
        if readiness_error:
            print(f"FAIL  readiness: {readiness_error}")
        else:
            print("FAIL  readiness endpoint returned no machines")
        issues += 1
    for name, row in rows.items():
        ready = bool(row.get("ready"))
        if not ready:
            issues += 1
        tags = []
        if row.get("local"):
            tags.append("local")
        if row.get("is_swap_host"):
            tags.append("swap-host")
        suffix = f"  ({', '.join(tags)})" if tags else ""
        print(f"{'OK  ' if ready else 'FAIL'}  {name}{suffix}")

        agent = row.get("agent") or {}
        if not agent.get("ok"):
            print(f"        agent: {agent.get('error') or 'unreachable'}")
        else:
            print(f"        agent: ok"
                  f"{' v' + str(agent.get('version')) if agent.get('version') else ''}")

        cpp = row.get("llama_cpp") or {}
        print(f"        llama.cpp: {'ok  ' if cpp.get('installed') else 'MISS'}"
              f"  {cpp.get('version') or ''}"
              f"{'  ' + str(cpp.get('path')) if cpp.get('path') else ''}")
        if not cpp.get("installed") and cpp.get("error"):
            print(f"                   {cpp.get('error')}")

        rpc = row.get("llama_rpc") or {}
        print(f"        rpc:       {'ok  ' if rpc.get('installed') else 'MISS'}"
              f"{'  ' + str(rpc.get('path')) if rpc.get('path') else ''}")
        if not rpc.get("installed") and rpc.get("error"):
            print(f"                   {rpc.get('error')}")

        sw = row.get("llama_swap") or {}
        label = "required" if sw.get("required") else "optional"
        print(f"        llama-swap: {'ok  ' if sw.get('installed') else 'MISS'}"
              f"  ({label}){'  ' + str(sw.get('path')) if sw.get('path') else ''}")

    print()
    if isinstance(swap, dict) and swap.get("running"):
        print(f"OK    llama-swap daemon on {swap.get('host')}:{swap.get('port')}")
    else:
        err = swap.get("error") if isinstance(swap, dict) else None
        print(f"FAIL  llama-swap daemon is not running"
              f"{(' — ' + str(err)) if err else ''}")
        issues += 1

    print()
    print("RESULT: OK" if issues == 0 else f"RESULT: {issues} issue(s)")
    return 0 if issues == 0 else 1


def cmd_launch(args, client):
    """Load/warm exactly one model. Requires --model by construction."""
    path = "/api/swap/load/" + urllib.parse.quote(args.model, safe="")
    result = client.post(path, {}, timeout=args.load_timeout)
    if args.json:
        _print_json(result)
        return 0 if (result or {}).get("ok") else 1
    if isinstance(result, dict) and result.get("ok"):
        print(f"loaded {result.get('model')} in {result.get('elapsed_s')}s")
        preview = (result.get("preview") or "").strip()
        if preview:
            print(f"  preview: {preview}")
        return 0
    print(f"load failed: {result}")
    return 1


def cmd_start(args, client):
    """Start the llama-swap daemon. Models are NOT warmed here — llama-swap
    loads them on demand when a client first asks for one."""
    failed = False
    try:
        result = client.post("/api/swap/launch", {}, timeout=args.timeout)
    except FarmHTTPError as exc:
        # A failed start still returns the step report (HTTP 500).
        if isinstance(exc.body, dict) and exc.body.get("steps"):
            result = exc.body
            failed = True
        else:
            raise
    if args.json:
        _print_json(result)
        return 0 if not (failed or (result or {}).get("failed")) else 1
    if not isinstance(result, dict):
        print(result)
        return 1
    print(f"host: {result.get('host')}  port: {result.get('port')}"
          f"{' (rolled)' if result.get('port_rolled') else ''}")
    for step in result.get("steps") or []:
        name = step.get("step") or "?"
        if step.get("error"):
            print(f"  FAIL  {name}: {step['error']}")
            failed = True
        else:
            print(f"  ok    {name}")
    for warning in result.get("warnings") or []:
        print(f"  WARN  {warning}")
    failed = failed or bool(result.get("failed"))
    print("start: OK" if not failed else "start: FAILED")
    return 0 if not failed else 1


def cmd_stop(args, client):
    result = client.post("/api/swap/stop", {}, timeout=args.timeout)
    if args.json:
        _print_json(result)
        return 0 if (result or {}).get("stopped") else 1
    if not isinstance(result, dict):
        print(result)
        return 1
    stopped = bool(result.get("stopped"))
    print(f"llama-swap on {result.get('host')}: "
          f"{'stopped' if stopped else 'NOT stopped'}")
    if result.get("detail"):
        print(f"  {result['detail']}")
    for row in result.get("machines") or []:
        name = row.get("name") or "?"
        state = "stopped" if (row.get("killed") or row.get("stopped")) \
            else "left running"
        print(f"  {name}: {state}")
    return 0 if stopped else 1


def _model_row(label, flags, servers, split, variant_count):
    return [
        label,
        ",".join(servers or []) or "-",
        flags.get("ctx-size", flags.get("c", "-")),
        split or "auto",
        variant_count,
    ]


def cmd_models(args, client):
    models = client.get("/api/models", timeout=args.timeout)
    if not isinstance(models, list):
        if args.json:
            _print_json(models)
        else:
            print(models)
        return 1
    if args.json:
        _print_json(models)
        return 0
    rows = []
    for m in models:
        mid = m.get("model_id") or m.get("name") or "?"
        flags = m.get("flags") or {}
        variants = m.get("variants") or []
        rows.append(_model_row(
            mid, flags, m.get("servers"), m.get("tensor_split_mode"),
            len(variants)))
        for var in variants:
            label = (var.get("label") or "").strip()
            if not label:
                continue
            vflags = dict(flags)
            vflags.update(var.get("flags") or {})
            rows.append(_model_row(
                f"  {mid}--{label}", vflags,
                var.get("servers") or m.get("servers"),
                var.get("tensor_split_mode") or m.get("tensor_split_mode"),
                "-"))
    _print_table(["MODEL", "SERVERS", "CTX", "SPLIT", "VARIANTS"], rows)
    return 0


def cmd_unload(args, client):
    path = "/api/swap/evict/" + urllib.parse.quote(args.model, safe="")
    result = client.post(path, {}, timeout=args.timeout)
    ok = isinstance(result, dict) and bool(result.get("ok"))
    if args.json:
        _print_json(result)
        return 0 if ok else 1
    if ok:
        print(f"unloaded {args.model}")
        return 0
    err = result.get("error") if isinstance(result, dict) else result
    print(f"unload failed: {err}")
    return 1


def _redact(value):
    """Drop secret-named fields before a snapshot leaves the machine."""
    if isinstance(value, dict):
        return {key: _redact(item) for key, item in value.items()
                if not is_secret_key(key)}
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


def cmd_snapshot(args, client):
    sections = [
        ("machines", "/api/machines"),
        ("models", "/api/models?full=1"),
        ("rpc_map", "/api/rpc-map"),
        ("swap_settings", "/api/swap/settings"),
        ("swap_status", "/api/swap/status"),
        ("swap_loaded", "/api/swap/loaded"),
        ("stats", "/api/stats"),
        ("settings", "/api/settings"),
        ("readiness", "/api/readiness"),
    ]
    if args.fast:
        sections = [s for s in sections if s[0] != "readiness"]

    def fetch(section):
        name, path = section
        try:
            return name, _redact(client.get(path, timeout=args.timeout)), ""
        except FarmError as exc:
            return name, {"error": str(exc)}, str(exc)

    with ThreadPoolExecutor(max_workers=len(sections) or 1) as pool:
        results = list(pool.map(fetch, sections))
    data = {name: value for name, value, _ in results}
    errors = {name: error for name, _, error in results if error}
    snapshot = {
        "farmctl_snapshot": 1,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "app_url": client.base,
        "data": data,
        "errors": errors,
    }
    text = json.dumps(snapshot, indent=2, sort_keys=False, default=str)
    if args.out == "-":
        print(text)
        return 0
    path = os.path.abspath(os.path.expanduser(
        args.out or time.strftime("farm-snapshot-%Y%m%d-%H%M%S.json")))
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text + "\n")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    if args.json:
        _print_json({"ok": True, "path": path, "errors": errors})
    else:
        print(f"snapshot written: {path}")
        if errors:
            print(f"  {len(errors)} section(s) failed: "
                  f"{', '.join(sorted(errors))}")
    return 0



# --------------------------------------------------------------------------
# recent feature commands
# --------------------------------------------------------------------------

def _quote(value):
    return urllib.parse.quote(str(value), safe="")


def _emit(args, data):
    if args.json:
        _print_json(data)
    elif isinstance(data, (dict, list)):
        _print_json(data)
    else:
        print(data)


def _tune_path(model, action=""):
    base = "/api/models/" + _quote(model) + "/tune"
    return base + (("/" + action) if action else "")


def _tune_status(args, client, model):
    data = client.get(_tune_path(model, "status"), timeout=args.timeout)
    if args.json:
        _print_json(data)
    else:
        state = data.get("state", "?") if isinstance(data, dict) else "?"
        print(f"tune {model}: {state}")
        if isinstance(data, dict):
            if data.get("winner"):
                print(f"  winner: {data['winner']}")
            if data.get("detail"):
                print(f"  {data['detail']}")
    return data


def cmd_tune(args, client):
    model = args.model
    if args.estimate:
        data = client.get(_tune_path(model, "estimate"), timeout=args.timeout)
        _emit(args, data); return 0
    if args.defaults:
        data = client.post(_tune_path(model, "defaults"), {}, timeout=args.timeout)
        _emit(args, data); return 0
    if args.start:
        body = {"try_mtp_off": not args.keep_mtp, "port": args.port}
        if args.target_tps is not None:
            body["target_tps"] = args.target_tps
        data = client.post(_tune_path(model, "start"), body, timeout=args.timeout)
        if args.wait:
            print(f"tune {model}: started", file=sys.stderr)
            deadline = time.time() + args.timeout
            while time.time() < deadline:
                st = _tune_status(args, client, model)
                if not isinstance(st, dict) or st.get("state") not in (
                        "queued", "running", "starting"):
                    return 0 if st.get("ok") else 1
                time.sleep(max(1.0, args.poll))
            print("tune wait timed out", file=sys.stderr); return 1
        _emit(args, data); return 0
    if args.cancel:
        data = client.post(_tune_path(model, "cancel"), {}, timeout=args.timeout)
        _emit(args, data); return 0 if data.get("cancelled") else 1
    if args.seed:
        data = client.post(_tune_path(model, "seed"), {}, timeout=args.timeout)
        _emit(args, data); return 0
    if args.drift:
        data = client.get(_tune_path(model, "drift"), timeout=args.timeout)
        _emit(args, data); return 0
    st = _tune_status(args, client, model)
    return 0 if isinstance(st, dict) and st.get("state") != "failed" else 1


def _assistant_get(args, client):
    if args.config:
        return client.get("/api/assistant/config", timeout=args.timeout)
    if args.chats:
        return client.get("/api/assistant/chats", timeout=args.timeout)
    if args.show_chat:
        return client.get("/api/assistant/chats/" + _quote(args.show_chat),
                          timeout=args.timeout)
    if args.history:
        return client.get("/api/assistant/history", timeout=args.timeout)
    if args.settings:
        return client.get("/api/assistant/settings", timeout=args.timeout)
    return client.get("/api/assistant/config", timeout=args.timeout)


def cmd_assistant(args, client):
    if args.new_chat is not None:
        data = client.post("/api/assistant/chats",
                           {"title": args.new_chat}, timeout=args.timeout)
    elif args.clear_history:
        data = client.delete("/api/assistant/history", timeout=args.timeout)
    elif args.warm:
        data = client.post("/api/assistant/warm", {"models": args.warm},
                           timeout=args.timeout)
    elif args.memory:
        action = args.memory
        name = args.name or ""
        if action == "ensure":
            data = client.post("/api/assistant/memory/ensure", {},
                               timeout=args.timeout)
        elif action == "create":
            data = client.post("/api/assistant/memory/create",
                               {"name": name, "model": args.model},
                               timeout=args.timeout)
        elif action == "clear":
            data = client.post("/api/assistant/memory/clear",
                               {"name": name}, timeout=args.timeout)
        elif action == "delete":
            data = client.post("/api/assistant/memory/delete",
                               {"name": name}, timeout=args.timeout)
        else:
            raise FarmError(f"unknown memory action '{action}'")
    else:
        data = _assistant_get(args, client)
    _emit(args, data)
    return 0


def cmd_ask(args, client):
    """Stream one Assistant reply and print deltas."""
    body = {"model": args.model, "capability": "chat",
            "messages": [{"role": "user", "content": args.message}],
            "collection": args.collection,
            "embedding_model": args.embedding_model}
    resp = client.stream("POST", "/api/assistant/chat", body,
                         timeout=args.timeout)
    try:
        for raw in resp:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if not payload or payload == "[DONE]":
                continue
            try:
                ev = json.loads(payload)
            except ValueError:
                continue
            if ev.get("error"):
                print(f"\nfarmctl: {ev['error']}", file=sys.stderr)
                return 1
            d = ((ev.get("choices") or [{}])[0].get("delta") or {})
            if d.get("reasoning_content"):
                print(d["reasoning_content"], end="", file=sys.stderr, flush=True)
            if d.get("content"):
                print(d["content"], end="", flush=True)
        print()
        return 0
    finally:
        try: resp.close()
        except Exception: pass


def cmd_terminal(args, client):
    if args.install:
        data = client.post("/api/addons/terminal/install", {}, timeout=args.timeout)
    elif args.start:
        data = client.post("/api/addons/terminal/start", {}, timeout=args.timeout)
    elif args.stop:
        data = client.post("/api/addons/terminal/stop", {}, timeout=args.timeout)
    elif args.restart:
        data = client.post("/api/addons/terminal/restart", {}, timeout=args.timeout)
    elif args.uninstall:
        path = "/api/addons/terminal/uninstall"
        if args.purge:
            path += "?purge=true"
        data = client.post(path, {}, timeout=args.timeout)
    elif args.exec_cmd:
        data = client.post("/api/addons/terminal/exec",
                           {"command": args.exec_cmd, "cwd": args.cwd,
                            "session_id": args.session,
                            "timeout": args.exec_timeout},
                           timeout=args.timeout)
    elif args.artifacts:
        data = client.get("/api/addons/terminal/artifacts", timeout=args.timeout)
    elif args.download:
        raw = client.request_raw(
            "GET", "/api/addons/terminal/artifacts/download?path=" +
            urllib.parse.quote(args.download, safe=""), timeout=args.timeout)
        out = args.out or os.path.basename(args.download) or "artifact.bin"
        with open(os.path.abspath(os.path.expanduser(out)), "wb") as f:
            f.write(raw)
        if args.json:
            _print_json({"ok": True, "path": os.path.abspath(os.path.expanduser(out)),
                         "bytes": len(raw)})
        else:
            print(f"downloaded {len(raw)} bytes to {out}")
        return 0
    elif args.delete:
        data = client.request(
            "DELETE", "/api/addons/terminal/artifacts?path=" +
            urllib.parse.quote(args.delete, safe=""), timeout=args.timeout)
    elif args.logs:
        data = client.get("/api/addons/terminal/logs?tail=" + str(args.tail),
                          timeout=args.timeout)
    else:
        data = client.get("/api/addons/terminal/status", timeout=args.timeout)
    _emit(args, data)
    return 0


def cmd_addons(args, client):
    if args.mcp_start:
        action, sid = "start", args.mcp_start
    elif args.mcp_stop:
        action, sid = "stop", args.mcp_stop
    elif args.mcp_restart:
        action, sid = "restart", args.mcp_restart
    elif args.mcp_setup:
        action, sid = "setup", args.mcp_setup
    else:
        action = sid = None
    if action:
        data = client.post("/api/addons/mcp/servers/" + _quote(sid) + "/" + action,
                           {}, timeout=args.timeout)
    elif args.compatibility:
        data = client.get("/api/addons/compatibility", timeout=args.timeout)
    else:
        data = client.get("/api/addons/status", timeout=args.timeout)
    _emit(args, data)
    return 0


def cmd_deps(args, client):
    """Host dependency status, or install one with --install ID."""
    if args.install:
        dep = args.install
        stream = client.stream(
            "POST", "/api/host-deps/" + _quote(dep) + "/install",
            {"dry_run": bool(args.dry_run)}, timeout=args.timeout)
        ok = False
        try:
            for raw in stream:
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    print(line)
                    continue
                if ev.get("event") == "log":
                    print(ev.get("message", ""))
                elif ev.get("event") == "done":
                    ok = bool(ev.get("ok"))
                    if args.json:
                        _print_json(ev)
                    else:
                        if ev.get("dry_run"):
                            print("dry-run: no changes made")
                        print(f"{dep}: {'OK' if ok else 'FAILED'}")
        finally:
            stream.close()
        return 0 if ok else 1

    data = client.get("/api/host-deps", timeout=args.timeout)
    if args.json:
        _print_json(data)
        return 0
    print(f"host: {data.get('platform')}/{data.get('distro')}/"
          f"{data.get('arch')}")
    for d in data.get("deps") or []:
        mark = "ok" if d.get("satisfied") else "MISSING"
        print(f"  {str(d.get('id')):8} {mark:8} {d.get('version') or ''}".rstrip())
        if not d.get("satisfied"):
            if d.get("reason"):
                print(f"           {d['reason']}")
            if d.get("install_command"):
                print(f"           install: {d['install_command']}")
    return 0


def cmd_machine(args, client):
    action = args.action
    if action == "list":
        data = client.get("/api/machines", timeout=args.timeout)
    elif action == "delete":
        if not args.name:
            raise FarmError("machine delete requires --name NAME")
        data = client.request("DELETE", "/api/machines/" + _quote(args.name),
                              timeout=args.timeout)
    elif action == "detect":
        if not args.name:
            raise FarmError("machine detect requires --name NAME")
        data = client.post("/api/machines/" + _quote(args.name) + "/detect",
                           {}, timeout=args.timeout)
    else:
        raise FarmError(f"unknown machine action '{action}'")
    _emit(args, data)
    return 0


def cmd_groups(args, client):
    if args.action == "list":
        data = client.get("/api/groups", timeout=args.timeout)
    elif args.action == "delete":
        if not args.name:
            raise FarmError("groups delete requires --name NAME")
        data = client.request("DELETE", "/api/groups/" + _quote(args.name),
                              timeout=args.timeout)
    else:
        raise FarmError(f"unknown groups action '{args.action}'")
    _emit(args, data)
    return 0

def cmd_sso(args, client):
    """Single sign-on status/test/toggle (admin key). Provider settings and
    client secrets are edited in Access -> Single sign-on; password logins
    are never affected by these actions."""
    action = args.action
    if action == "test":
        if not args.provider:
            raise FarmError("sso test requires --provider ID")
        data = client.post("/api/auth/sso/" + _quote(args.provider)
                           + "/test", {}, timeout=args.timeout)
    elif action in ("status", "enable", "disable"):
        data = client.get("/api/auth/sso/config", timeout=args.timeout)
        if action != "status":
            body = {"enabled": action == "enable",
                    "public_url": data.get("public_url") or "",
                    "providers": [{k: v for k, v in p.items()
                                   if k != "client_secret_set"}
                                  for p in data.get("providers") or []]}
            if args.provider:
                hit = [p for p in body["providers"]
                       if p.get("id") == args.provider]
                if not hit:
                    raise FarmError(f"no SSO provider '{args.provider}'")
                hit[0]["enabled"] = action == "enable"
                body["enabled"] = bool(data.get("enabled")) or \
                    action == "enable"
            data = client.post("/api/auth/sso/config", body,
                               timeout=args.timeout)
    else:
        raise FarmError(f"unknown sso action '{action}'")
    if getattr(args, "json", False) or action == "test":
        _emit(args, data)
        return 0 if data.get("ok", True) else 1
    print(f"single sign-on: {'on' if data.get('enabled') else 'off'}"
          " (password login always on)")
    for p in data.get("providers") or []:
        print(f"  {p.get('id'):<14} {p.get('type'):<7} "
              f"{'on ' if p.get('enabled') else 'off'} "
              f"secret={'set' if p.get('client_secret_set') else 'unset'} "
              f"{p.get('issuer') or ''}")
    return 0


def _board_card_path(card_id, suffix=""):
    return ("/api/assistant/board/cards/" + _quote(card_id) + suffix)


def cmd_board(args, client):
    a = args.action
    card = args.card or ""
    board_id = args.board_id or ""
    if a == "boards":
        data = client.get("/api/assistant/board/boards", timeout=args.timeout)
    elif a == "new-board":
        if not args.name:
            raise FarmError("board new-board requires --name NAME")
        data = client.post("/api/assistant/board/boards", {"name": args.name},
                           timeout=args.timeout)
    elif a in ("rename-board", "delete-board", "select-board", "close-board"):
        if not board_id:
            raise FarmError(f"board {a} requires --board ID")
        path = "/api/assistant/board/boards/" + _quote(board_id)
        if a == "rename-board":
            if not args.name:
                raise FarmError("board rename-board requires --name NAME")
            data = client.request("PATCH", path, {"name": args.name},
                                  timeout=args.timeout)
        elif a == "delete-board":
            data = client.delete(path, timeout=args.timeout)
        else:
            data = client.post(path + ("/select" if a == "select-board" else "/close"),
                               {}, timeout=args.timeout)
    elif a == "list":
        q = "?board_id=" + urllib.parse.quote(board_id) if board_id else ""
        data = client.get("/api/assistant/board" + q, timeout=args.timeout)
    elif a == "show":
        if not card:
            raise FarmError("board show requires a card id")
        data = client.get(_board_card_path(card), timeout=args.timeout)
    elif a == "update":
        if not card:
            raise FarmError("board update requires a card id")
        fields = {}
        for key, val in (("title", args.title), ("body", args.body),
                         ("status", args.status), ("priority", args.priority),
                         ("model", args.model), ("agent", args.agent),
                         ("workspace_type", args.workspace_type),
                         ("workspace_path", args.workspace_path)):
            if val not in (None, ""):
                fields[key] = val
        data = client.request("PATCH", _board_card_path(card), fields,
                              timeout=args.timeout)
    elif a == "delete":
        if not card:
            raise FarmError("board delete requires a card id")
        data = client.delete(_board_card_path(card), timeout=args.timeout)
    elif a == "workspace":
        if not card:
            raise FarmError("board workspace requires a card id")
        if not args.workspace_type:
            raise FarmError("board workspace requires --workspace-type")
        data = client.request("PATCH", _board_card_path(card), {
            "workspace_type": args.workspace_type,
            "workspace_path": args.workspace_path or "",
        }, timeout=args.timeout)
    elif a in ("comment", "comments"):
        if not card:
            raise FarmError(f"board {a} requires a card id")
        if a == "comment":
            if not args.text:
                raise FarmError("board comment requires --text TEXT")
            data = client.post(_board_card_path(card, "/comments"),
                               {"body": args.text}, timeout=args.timeout)
        else:
            data = client.get(_board_card_path(card, "/comments"),
                              timeout=args.timeout)
    elif a == "comment-delete":
        if not args.id:
            raise FarmError("board comment-delete requires --id ID")
        data = client.delete("/api/assistant/board/comments/" + _quote(args.id),
                             timeout=args.timeout)
    elif a in ("attachments", "upload"):
        if not card:
            raise FarmError(f"board {a} requires a card id")
        if a == "attachments":
            data = client.get(_board_card_path(card, "/attachments"),
                              timeout=args.timeout)
        else:
            if not args.file:
                raise FarmError("board upload requires --file PATH")
            with open(args.file, "rb") as f:
                raw = f.read()
            data = client.upload(_board_card_path(card, "/attachments"),
                                 os.path.basename(args.file), raw,
                                 timeout=args.timeout)
    elif a == "download-attachment":
        if not args.id:
            raise FarmError("board download-attachment requires --id ID")
        raw = client.request_raw("GET",
                                 "/api/assistant/board/attachments/" + _quote(args.id),
                                 timeout=args.timeout)
        out = args.out or args.id
        with open(out, "wb") as f:
            f.write(raw)
        data = {"ok": True, "out": out, "bytes": len(raw)}
    elif a == "attachment-delete":
        if not args.id:
            raise FarmError("board attachment-delete requires --id ID")
        data = client.delete("/api/assistant/board/attachments/" + _quote(args.id),
                             timeout=args.timeout)
    elif a in ("dispatch", "retry", "land", "decompose"):
        if not card:
            raise FarmError(f"board {a} requires a card id")
        body = {}
        if a == "dispatch":
            body["model"] = args.model or ""
        if a == "decompose":
            body["mode"] = args.mode or "parallel"
        data = client.post(_board_card_path(card, "/" + a), body,
                            timeout=args.timeout)
    elif a == "activity":
        q = "?board_id=" + urllib.parse.quote(board_id) if board_id else ""
        data = client.get("/api/assistant/board/activity" + q,
                          timeout=args.timeout)
    elif a == "models":
        data = client.get("/api/assistant/board/models", timeout=args.timeout)
    elif a == "settings":
        q = "?board_id=" + urllib.parse.quote(board_id) if board_id else ""
        data = client.get("/api/assistant/board/settings" + q, timeout=args.timeout)
    elif a == "set-setting":
        if not args.setting or not args.value:
            raise FarmError("board set-setting requires --setting KEY --value VALUE")
        try:
            value = json.loads(args.value)
        except Exception:
            value = args.value
        body = {"board_id": board_id, args.setting: value}
        data = client.post("/api/assistant/board/settings", body,
                           timeout=args.timeout)
    elif a in ("claim", "heartbeat", "release", "complete", "fail"):
        if not card:
            raise FarmError(f"board {a} requires a card id")
        body = {}
        if a in ("claim", "heartbeat", "release", "complete", "fail"):
            if not args.agent:
                raise FarmError(f"board {a} requires --agent ID")
            body["agent_id" if a == "claim" else "agent"] = args.agent
        if a == "complete":
            body["summary"] = args.text or ""
        if a == "fail":
            body["error"] = args.error or args.text or "failed"
        if a == "release":
            body["reason"] = args.text or ""
        data = client.post(_board_card_path(card, "/" + a), body,
                           timeout=args.timeout)
    else:
        raise FarmError(f"unknown board action '{a}'")
    _emit(args, data)
    return 0


# --------------------------------------------------------------------------
# argument parsing / entry point
# --------------------------------------------------------------------------

def _common_parser():
    # SUPPRESS keeps a flag accepted both before and after the subcommand
    # without the subparser overwriting a value already set by the parent.
    # Help text therefore must not interpolate %(default)s here: argparse
    # drops the default from the formatting params when it is SUPPRESS.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--url", default=argparse.SUPPRESS,
                        help="farm app base URL (FARMCTL_URL/FARM_URL)")
    common.add_argument("--key", default=argparse.SUPPRESS,
                        help="access key (or FARMCTL_KEY)")
    common.add_argument("--json", action="store_true",
                        default=argparse.SUPPRESS,
                        help="machine-readable JSON output")
    common.add_argument("--timeout", type=float, default=argparse.SUPPRESS,
                        help="request timeout in seconds (default: 120)")
    return common


def cmd_sync(args, client):
    """Standalone sync worker status and controls."""
    action = args.action
    if action == "status":
        data = client.get("/api/standalone/sync", timeout=args.timeout)
    elif action == "now":
        data = client.post("/api/standalone/sync/now", {}, timeout=args.timeout)
    elif action == "conflicts":
        data = client.get("/api/standalone/sync/conflicts", timeout=args.timeout)
    elif action == "unpair":
        data = client.delete("/api/standalone/sync", timeout=args.timeout)
    else:
        raise FarmError(f"unknown sync action '{action}'")
    if args.json:
        _emit(args, data)
        return 0
    if action == "unpair":
        print("standalone sync: unpaired")
        return 0
    if action == "conflicts":
        rows = data.get("conflicts") or []
        print(f"sync conflicts: {len(rows)}")
        for c in rows[:50]:
            print(f"  {c.get('domain','?')}/{c.get('k','?')}  "
                  f"{c.get('reason','')}")
        return 0
    st = data.get("status") or data
    if not st.get("paired"):
        print("standalone sync: not paired")
        return 0
    print(f"standalone sync: {st.get('farm') or st.get('farm_url')}")
    print(f"  pending: {st.get('pending', '?')}")
    print(f"  running: {bool(st.get('running'))}")
    if st.get("last"):
        print(f"  last: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(float(st['last'])))}")
    if st.get("last_error"):
        print(f"  error: {st['last_error']}")
    return 0


def build_parser():
    common = _common_parser()
    parser = argparse.ArgumentParser(
        prog="farmctl",
        description="Command-line client for the Llama RPC Farm API",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__.split("Examples:", 1)[-1].strip())
    parser.add_argument("--url", default=_first_env(_ENV_URLS, DEFAULT_URL),
                        help="farm app base URL (default: %(default)s)")
    parser.add_argument("--key", default=_first_env(_ENV_KEYS, ""),
                        help="access key (default: FARMCTL_KEY/FARM_API_KEY)")
    parser.add_argument("--json", action="store_true",
                        help="machine-readable JSON output")
    parser.add_argument("--timeout", type=float, default=120.0,
                        help="request timeout in seconds (default: %(default)s)")
    parser.add_argument("--version", action="version",
                        version="farmctl 1")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("status", parents=[common],
                       help="cluster + llama-swap status")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("start", parents=[common],
                       help="start the llama-swap daemon (no model warmup)")
    p.set_defaults(func=cmd_start)

    p = sub.add_parser("stop", parents=[common],
                       help="stop the llama-swap daemon")
    p.set_defaults(func=cmd_stop)

    p = sub.add_parser("launch", parents=[common],
                       help="load/warm ONE model through llama-swap")
    p.add_argument("--model", required=True, metavar="ID",
                   help="model id (or model--variant) to load")
    p.add_argument("--load-timeout", type=float, default=900.0,
                   help="timeout for the load in seconds (default: 900)")
    p.set_defaults(func=cmd_launch)

    p = sub.add_parser("unload", parents=[common],
                       help="unload one model (free its VRAM/RAM)")
    p.add_argument("model", metavar="ID",
                   help="model id (or model--variant) to unload")
    p.set_defaults(func=cmd_unload)

    p = sub.add_parser("models", parents=[common],
                       help="list configured models and variants")
    p.set_defaults(func=cmd_models)

    p = sub.add_parser("doctor", parents=[common],
                       help="setup/readiness checklist")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("snapshot", parents=[common],
                       help="write a redacted JSON support snapshot")
    p.add_argument("--out", default="", metavar="PATH",
                   help="output path ('-' = stdout; default: farm-snapshot-*.json)")
    p.add_argument("--fast", action="store_true",
                   help="skip the readiness probe (faster)")
    p.set_defaults(func=cmd_snapshot)

    # --- tune ---
    p = sub.add_parser("tune", parents=[common],
                       help="auto-tune a model (status by default)")
    p.add_argument("model", metavar="ID", help="model id (or model--variant)")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--estimate", action="store_true", help="math-only estimate")
    g.add_argument("--defaults", action="store_true", help="apply safe defaults")
    g.add_argument("--start", action="store_true", help="start a live tune")
    g.add_argument("--cancel", action="store_true", help="cancel a tune")
    g.add_argument("--seed", action="store_true", help="freeze current config as seed")
    g.add_argument("--drift", action="store_true", help="seed-vs-live drift check")
    p.add_argument("--target-tps", type=float, default=None)
    p.add_argument("--port", type=int, default=18399)
    p.add_argument("--keep-mtp", action="store_true", help="do not try MTP off")
    p.add_argument("--wait", action="store_true", help="poll until the tune finishes")
    p.add_argument("--poll", type=float, default=3.0, help="seconds between polls")
    p.set_defaults(func=cmd_tune)

    # --- board ---
    p = sub.add_parser("board", parents=[common],
                       help="Kanban boards/cards/comments/attachments/workspace")
    p.add_argument("action", choices=[
        "boards", "new-board", "rename-board", "delete-board", "select-board",
        "close-board", "list", "show", "update", "delete", "workspace",
        "comment", "comments", "comment-delete", "attachments", "upload",
        "download-attachment", "attachment-delete", "dispatch", "retry",
        "land", "decompose", "activity", "models", "settings", "set-setting",
        "claim",
        "heartbeat", "release", "complete", "fail",
    ])
    p.add_argument("card", nargs="?", default="", help="card id")
    p.add_argument("--board", dest="board_id", default="", help="board id")
    p.add_argument("--name", default="")
    p.add_argument("--title", default=None)
    p.add_argument("--body", default=None)
    p.add_argument("--status", default=None)
    p.add_argument("--priority", type=int, default=None)
    p.add_argument("--model", default=None)
    p.add_argument("--agent", default=None)
    p.add_argument("--workspace-type", choices=["scratch", "dir", "worktree"],
                   default=None)
    p.add_argument("--workspace-path", default=None)
    p.add_argument("--text", default="")
    p.add_argument("--error", default="")
    p.add_argument("--id", default="")
    p.add_argument("--file", default="")
    p.add_argument("--out", default="")
    p.add_argument("--mode", default="parallel")
    p.add_argument("--setting", default="")
    p.add_argument("--value", default="")
    p.set_defaults(func=cmd_board)

    # --- assistant ---
    p = sub.add_parser("assistant", parents=[common],
                       help="assistant config/chats/history/settings/warm/memory")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--config", action="store_true", help="capability/model config")
    g.add_argument("--chats", action="store_true", help="list chats")
    g.add_argument("--show-chat", metavar="ID", help="show one chat")
    g.add_argument("--new-chat", nargs="?", const="", metavar="TITLE",
                   help="create a chat")
    g.add_argument("--history", action="store_true", help="legacy active history")
    g.add_argument("--settings", action="store_true", help="assistant settings")
    g.add_argument("--clear-history", action="store_true")
    g.add_argument("--warm", action="append", metavar="MODEL",
                   help="warm one model (repeatable)")
    g.add_argument("--memory", choices=["ensure", "create", "clear", "delete"])
    p.add_argument("--name", default="", help="memory collection name")
    p.add_argument("--model", default="", help="embedding model for memory create")
    p.set_defaults(func=cmd_assistant)

    # --- ask ---
    p = sub.add_parser("ask", parents=[common],
                       help="stream one Assistant chat reply")
    p.add_argument("message", metavar="TEXT")
    p.add_argument("--model", required=True, metavar="ID")
    p.add_argument("--collection", default="")
    p.add_argument("--embedding-model", default="")
    p.set_defaults(func=cmd_ask)

    # --- terminal ---
    p = sub.add_parser("terminal", parents=[common],
                       help="Open Terminal addon status/exec/artifacts")
    g = p.add_mutually_exclusive_group()
    for flag, helptext in (("--install", "install/start"),
                           ("--start", "start container"),
                           ("--stop", "stop container"),
                           ("--restart", "restart container"),
                           ("--uninstall", "remove container"),
                           ("--artifacts", "list artifacts")):
        g.add_argument(flag, action="store_true", help=helptext)
    g.add_argument("--exec", dest="exec_cmd", metavar="CMD", help="run a command")
    g.add_argument("--download", metavar="PATH", help="download artifact")
    g.add_argument("--delete", metavar="PATH", help="delete artifact")
    g.add_argument("--logs", action="store_true", help="container logs")
    p.add_argument("--purge", action="store_true", help="purge data on uninstall")
    p.add_argument("--cwd", default="")
    p.add_argument("--session", default="farmctl")
    p.add_argument("--exec-timeout", type=int, default=30)
    p.add_argument("--out", default="", help="download output path")
    p.add_argument("--tail", type=int, default=200)
    p.set_defaults(func=cmd_terminal)

    # --- addons ---
    p = sub.add_parser("addons", parents=[common],
                       help="Farm Addons status/compatibility/MCP lifecycle")
    p.add_argument("--compatibility", action="store_true",
                   help="platform/arch compatibility matrix")
    p.add_argument("--mcp-start", metavar="ID")
    p.add_argument("--mcp-stop", metavar="ID")
    p.add_argument("--mcp-restart", metavar="ID")
    p.add_argument("--mcp-setup", metavar="ID")
    p.set_defaults(func=cmd_addons)

    # --- host dependencies ---
    p = sub.add_parser("deps", parents=[common],
                       help="host dependency status / OS-aware install")
    p.add_argument("--install", metavar="ID", default="",
                   help="install one host dependency (docker, node, uv, pipx, git)")
    p.add_argument("--dry-run", action="store_true",
                   help="print the install command without running it")
    p.set_defaults(func=cmd_deps)

    # --- machine/group ---
    p = sub.add_parser("machine", parents=[common],
                       help="machine list/delete/detect")
    p.add_argument("action", choices=["list", "delete", "detect"])
    p.add_argument("--name", default="")
    p.set_defaults(func=cmd_machine)

    p = sub.add_parser("groups", parents=[common],
                       help="machine group list/delete")
    p.add_argument("action", choices=["list", "delete"])
    p.add_argument("--name", default="")
    p.set_defaults(func=cmd_groups)

    p = sub.add_parser("sso", parents=[common],
                       help="single sign-on status/test/enable/disable "
                            "(admin key)")
    p.add_argument("action", choices=["status", "test", "enable", "disable"])
    p.add_argument("--provider", default="",
                   help="provider id (test; or toggle just one provider)")
    p.set_defaults(func=cmd_sso)

    p = sub.add_parser("sync", parents=[common],
                       help="standalone sync status/now/conflicts/unpair")
    p.add_argument("action", nargs="?", default="status",
                   choices=["status", "now", "conflicts", "unpair"])
    p.set_defaults(func=cmd_sync)
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    client = Client(args.url, getattr(args, "key", ""),
                    getattr(args, "timeout", 120.0))
    try:
        return int(args.func(args, client) or 0)
    except FarmHTTPError as exc:
        print(f"farmctl: {exc}", file=sys.stderr)
        return 1
    except FarmError as exc:
        print(f"farmctl: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
