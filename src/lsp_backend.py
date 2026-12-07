"""Server-side LSP client for the farm-native backend.

The desktop companion already runs language servers; this lets the GUI/TUI get
real LSP when coding on the *farm host* (no companion). Same tool surface as the
companion: lsp_symbols / lsp_workspace_symbols / lsp_definition /
lsp_references / lsp_hover / lsp_diagnostics.

Language servers are auto-detected by file extension (TypeScript/JS, Python,
Go, Rust, C/C++). Calls are blocking and are executed in a worker thread by
fs_backend. A missing server raises a RuntimeError with an install hint.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time

MAX_IO = 8 * 1024 * 1024


def _hint(command: str) -> str:
    return {
        "typescript-language-server":
            "npm i -g typescript-language-server typescript",
        "pyright-langserver": "npm i -g pyright",
        "gopls": "go install golang.org/x/tools/gopls@latest",
        "rust-analyzer": "rustup component add rust-analyzer",
        "clangd": "install clangd / clang-tools",
    }.get(command, "install " + command)


_LANG = {
    ".ts": "typescript", ".tsx": "typescriptreact", ".js": "javascript",
    ".jsx": "javascriptreact", ".mjs": "javascript", ".cjs": "javascript",
    ".py": "python", ".go": "go", ".rs": "rust",
    ".c": "c", ".h": "c", ".cc": "cpp", ".cpp": "cpp", ".cxx": "cpp",
    ".hpp": "cpp",
}

# (extensions, command, args, root markers)
_DEFAULT_SERVERS = [
    ((".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"),
     "typescript-language-server", ["--stdio"],
     ("tsconfig.json", "jsconfig.json", "package.json")),
    ((".py",), "pyright-langserver", ["--stdio"],
     ("pyproject.toml", "setup.py", "requirements.txt", ".git")),
    ((".go",), "gopls", [], ("go.mod", ".git")),
    ((".rs",), "rust-analyzer", [], ("Cargo.toml", ".git")),
    ((".c", ".h", ".cc", ".cpp", ".cxx", ".hpp"), "clangd", [],
     ("compile_commands.json", ".git")),
]


def _server_for(path: str):
    ext = os.path.splitext(str(path or ""))[1].lower()
    for exts, command, args, roots in _DEFAULT_SERVERS:
        if ext in exts:
            return command, list(args), roots
    return None


def _find_root(path: str, markers) -> str:
    d = os.path.dirname(os.path.abspath(path))
    cur = d
    while True:
        for m in markers:
            if os.path.exists(os.path.join(cur, m)):
                return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            return d
        cur = parent


def _resolve(path: str, root: str) -> str:
    p = os.path.expanduser(str(path or ""))
    if os.path.isabs(p):
        return os.path.normpath(p)
    cand = os.path.normpath(os.path.join(root, p))
    if os.path.exists(cand):
        return cand
    alt = os.path.normpath(os.path.join(os.getcwd(), p))
    return alt if os.path.exists(alt) else cand


def _flatten_symbols(items, out=None):
    out = out if out is not None else []
    for s in items or []:
        if not isinstance(s, dict):
            continue
        r = s.get("range") or (s.get("location") or {}).get("range") or {}
        start = r.get("start") or {}
        out.append({
            "name": str(s.get("name") or ""),
            "kind": int(s.get("kind") or 0),
            "detail": str(s.get("detail") or ""),
            "line": int(start.get("line") or 0) + 1,
            "character": int(start.get("character") or 0) + 1,
            "children": len(s.get("children") or []),
        })
        if s.get("children"):
            _flatten_symbols(s["children"], out)
    return out


def _flatten_locations(result):
    arr = result if isinstance(result, list) else ([result] if result else [])
    out = []
    for it in arr:
        if not isinstance(it, dict):
            continue
        loc = it.get("location") or it
        uri = loc.get("uri") or it.get("targetUri") or ""
        rng = loc.get("range") or it.get("targetSelectionRange") or {}
        start = rng.get("start") or {}
        if not uri:
            continue
        f = uri
        if f.startswith("file://"):
            from urllib.parse import unquote
            f = unquote(f[7:])
        out.append({"path": f, "line": int(start.get("line") or 0) + 1,
                    "character": int(start.get("character") or 0) + 1})
    return out


def _uri(path: str) -> str:
    from pathlib import Path
    return Path(os.path.abspath(path)).as_uri()


class _Client:
    def __init__(self, command, args, root, timeout=30.0):
        self.command = command
        self.args = args
        self.root = root
        self.timeout = timeout
        self.proc = None
        self.seq = 1
        self.lock = threading.Lock()
        self.pending = {}
        self.opened = {}
        self.diags = {}
        self.diag_events = {}
        self.buf = b""
        self.stderr = ""
        self.ready = False
        self._start()

    def _spawn(self):
        path = shutil.which(self.command)
        if not path:
            raise RuntimeError(
                f"LSP server '{self.command}' not installed ({_hint(self.command)})")
        try:
            self.proc = subprocess.Popen(
                [path] + list(self.args), cwd=self.root,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE)
        except OSError as e:
            raise RuntimeError(f"could not start LSP {self.command}: {e}") from None
        threading.Thread(target=self._read_stdout, daemon=True).start()
        threading.Thread(target=self._read_stderr, daemon=True).start()

    def _read_stderr(self):
        try:
            for chunk in iter(lambda: self.proc.stderr.read1(4096), b""):
                self.stderr = (self.stderr + chunk.decode("utf-8", "replace"))[-2000:]
        except Exception:
            pass

    def _read_stdout(self):
        try:
            while True:
                chunk = self.proc.stdout.read1(4096)
                if not chunk:
                    break
                self.buf += chunk
                self._drain()
        except Exception:
            pass
        finally:
            for p in list(self.pending.values()):
                p["event"].set()
            for ev in list(self.diag_events.values()):
                ev.set()

    def _drain(self):
        while True:
            sep = self.buf.find(b"\r\n\r\n")
            if sep < 0:
                return
            head = self.buf[:sep].decode("ascii", "replace")
            length = None
            for line in head.split("\r\n"):
                if line.lower().startswith("content-length:"):
                    try:
                        length = int(line.split(":", 1)[1].strip())
                    except ValueError:
                        length = None
            if length is None:
                self.buf = self.buf[sep + 4:]
                continue
            start = sep + 4
            if len(self.buf) < start + length:
                return
            body = self.buf[start:start + length]
            self.buf = self.buf[start + length:]
            try:
                msg = json.loads(body.decode("utf-8", "replace"))
            except Exception:
                continue
            self._on_message(msg)

    def _on_message(self, msg):
        if msg.get("id") is not None and ("result" in msg or "error" in msg):
            p = self.pending.get(msg.get("id"))
            if p:
                p["result"] = msg
                p["event"].set()
            return
        if msg.get("method") == "textDocument/publishDiagnostics":
            uri = (msg.get("params") or {}).get("uri") or ""
            self.diags[uri] = (msg.get("params") or {}).get("diagnostics") or []
            ev = self.diag_events.get(uri)
            if ev:
                ev.set()

    def _write(self, obj):
        p = self.proc
        if not p or not p.stdin:
            return
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        head = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
        try:
            with self.lock:
                p.stdin.write(head + body)
                p.stdin.flush()
        except Exception:
            pass

    def _request(self, method, params):
        rid = self.seq
        self.seq += 1
        ev = threading.Event()
        self.pending[rid] = {"event": ev, "result": None}
        self._write({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        if not ev.wait(self.timeout):
            self.pending.pop(rid, None)
            raise RuntimeError(f"LSP timeout: {method}")
        entry = self.pending.pop(rid, None) or {}
        resp = entry.get("result") or {}
        if "error" in resp:
            raise RuntimeError(str((resp.get("error") or {}).get("message") or "LSP error"))
        return resp.get("result")

    def _notify(self, method, params):
        self._write({"jsonrpc": "2.0", "method": method, "params": params})

    def _start(self):
        self._spawn()
        init = self._request("initialize", {
            "processId": os.getpid(),
            "rootUri": _uri(self.root),
            "workspaceFolders": [{"uri": _uri(self.root),
                                  "name": os.path.basename(self.root)}],
            "capabilities": {
                "textDocument": {
                    "documentSymbol": {"hierarchicalDocumentSymbolSupport": True},
                    "definition": {}, "references": {}, "hover": {},
                    "diagnostics": {},
                },
                "workspace": {"symbol": {}},
            },
        })
        self._notify("initialized", {})
        self.ready = True
        return init

    def open(self, path):
        if not self.ready:
            self._start()
        abs_path = os.path.abspath(path)
        if abs_path in self.opened:
            return self.opened[abs_path]
        with open(abs_path, "r", encoding="utf-8", errors="replace") as f:
            text = f.read(MAX_IO)
        uri = _uri(abs_path)
        self._notify("textDocument/didOpen", {"textDocument": {
            "uri": uri, "languageId": _LANG.get(
                os.path.splitext(abs_path)[1].lower(), "plaintext"),
            "version": 1, "text": text}})
        self.opened[abs_path] = {"uri": uri, "version": 1}
        return self.opened[abs_path]

    def symbols(self, path):
        d = self.open(path)
        return _flatten_symbols(self._request(
            "textDocument/documentSymbol", {"textDocument": {"uri": d["uri"]}}))

    def workspace_symbols(self, query):
        if not self.ready:
            self._start()
        return _flatten_symbols(self._request(
            "workspace/symbol", {"query": str(query or "")}))

    def _pos(self, line, character):
        return {"line": max(0, int(line) - 1),
                "character": max(0, int(character) - 1)}

    def definition(self, path, line, character):
        d = self.open(path)
        return _flatten_locations(self._request(
            "textDocument/definition",
            {"textDocument": {"uri": d["uri"]},
             "position": self._pos(line, character)}))

    def references(self, path, line, character):
        d = self.open(path)
        return _flatten_locations(self._request(
            "textDocument/references",
            {"textDocument": {"uri": d["uri"]},
             "position": self._pos(line, character),
             "context": {"includeDeclaration": True}}))

    def hover(self, path, line, character):
        d = self.open(path)
        r = self._request("textDocument/hover", {
            "textDocument": {"uri": d["uri"]},
            "position": self._pos(line, character)}) or {}
        contents = r.get("contents")
        if isinstance(contents, list):
            return "\n".join(x if isinstance(x, str) else str(
                (x or {}).get("value") or "") for x in contents)
        if isinstance(contents, str):
            return contents
        return str((contents or {}).get("value") or "")

    def diagnostics(self, path):
        d = self.open(path)
        uri = d["uri"]
        ev = self.diag_events.get(uri)
        if ev is None:
            ev = threading.Event()
            self.diag_events[uri] = ev
        if uri not in self.diags:
            ev.wait(2.5)
        out = []
        for x in (self.diags.get(uri) or []):
            rng = x.get("range") or {}
            start = rng.get("start") or {}
            out.append({
                "line": int(start.get("line") or 0) + 1,
                "character": int(start.get("character") or 0) + 1,
                "severity": int(x.get("severity") or 0),
                "message": str(x.get("message") or ""),
                "source": str(x.get("source") or ""),
            })
        return out

    def stop(self):
        p = self.proc
        self.proc = None
        if not p:
            return
        try:
            if p.stdin:
                p.stdin.close()
        except Exception:
            pass
        try:
            p.kill()
        except Exception:
            pass


_CLIENTS = {}
_CLIENTS_LOCK = threading.Lock()


def _client_for(path):
    spec = _server_for(path)
    if not spec:
        ext = os.path.splitext(path)[1] or "(none)"
        raise RuntimeError("no LSP server configured for " + ext)
    command, args, roots = spec
    root = _find_root(path, roots)
    key = (root, command, tuple(args))
    with _CLIENTS_LOCK:
        c = _CLIENTS.get(key)
        if c is None:
            c = _Client(command, args, root)
            _CLIENTS[key] = c
    return c


def call(op, args, root=None):
    """Dispatch one lsp_* operation. Blocking; runs in a worker thread."""
    args = args if isinstance(args, dict) else {}
    root = root or os.path.expanduser("~")
    path = args.get("path") or ""
    fpath = _resolve(path, root)
    if not path or not os.path.isfile(fpath):
        raise RuntimeError("file not found: " + (path or "(none)"))
    client = _client_for(fpath)
    line = args.get("line")
    char = args.get("character")
    if op == "lsp_symbols":
        return {"symbols": client.symbols(fpath)}
    if op == "lsp_workspace_symbols":
        return {"symbols": client.workspace_symbols(args.get("query") or "")}
    if op == "lsp_definition":
        return {"locations": client.definition(fpath, line or 1, char or 1)}
    if op == "lsp_references":
        return {"locations": client.references(fpath, line or 1, char or 1)}
    if op == "lsp_hover":
        return {"hover": client.hover(fpath, line or 1, char or 1)}
    if op == "lsp_diagnostics":
        return {"diagnostics": client.diagnostics(fpath)}
    raise RuntimeError("unknown LSP operation: " + str(op))
