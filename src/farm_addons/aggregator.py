"""MCP aggregator: one Server that proxies many upstreams as ``ns__tool``."""
import base64
import json
from urllib.parse import urlparse

from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.lowlevel.helper_types import ReadResourceContents
from pydantic import AnyUrl

from . import config, item_groups, mcp_compat, scoping

_RES_SCHEME = "farm-resource"


def _encode_resource_uri(namespace: str, uri) -> str:
    token = base64.urlsafe_b64encode(str(uri).encode("utf-8")).decode("ascii")
    return f"{_RES_SCHEME}://{namespace}/{token.rstrip('=')}"


def _decode_resource_uri(uri) -> tuple:
    p = urlparse(str(uri))
    namespace = p.netloc
    token = p.path.lstrip("/")
    if not namespace or not token:
        raise ValueError("not a farm resource uri")
    pad = "=" * (-len(token) % 4)
    original = base64.urlsafe_b64decode(token + pad).decode("utf-8")
    return namespace, original


def _server_allowed(conn, allowed) -> bool:
    return (allowed is None or conn.namespace in allowed or conn.id in allowed)


def _schema(tool):
    s = mcp_compat.field(tool, "inputSchema")
    if not isinstance(s, dict) or not s:
        return {"type": "object", "properties": {}}
    return s


def _text(payload) -> list:
    if isinstance(payload, str):
        body = payload
    else:
        body = json.dumps(payload, indent=2, default=str)
    return [types.TextContent(type="text", text=body)]


def _error(message: str, code: str = "error", **extra) -> "types.CallToolResult":
    """Structured tool error — clients see isError=True, not fake success."""
    payload = {"error": {"code": code, "message": message}}
    if extra:
        payload["error"].update({k: v for k, v in extra.items() if v is not None})
    return types.CallToolResult(
        content=[types.TextContent(type="text",
                                   text=json.dumps(payload, default=str))],
        structuredContent=payload,
        isError=True)


def _glob_match(pattern: str, value: str) -> bool:
    import fnmatch
    return fnmatch.fnmatchcase(value, pattern)


def tool_is_destructive(namespace: str, tool) -> bool:
    """Destructive if the upstream marks destructiveHint, or an admin policy
    pattern matches ``<namespace>__<name>`` / ``<namespace>::<name>``."""
    ann = getattr(tool, "annotations", None)
    if ann is not None and mcp_compat.field(ann, "destructiveHint") is True:
        return True
    name = getattr(tool, "name", str(tool))
    full = f"{namespace}__{name}"
    alt = f"{namespace}::{name}"
    for pat in config.destructive_patterns():
        if _glob_match(pat, full) or _glob_match(pat, alt):
            return True
    return False


def _visible_tools(conn):
    return [t for t in conn.tools
            if scoping.tool_allowed(conn.namespace, getattr(t, "name", ""))]


def _is_harness_caller() -> bool:
    """True for the farm's own terminal/ACP harness.

    External MCP clients (opencode, other hosts) must not see the farm
    native tools; the harness marks itself with these headers."""
    try:
        import access
        h = {str(k).lower() for k in (access.request_auth_headers() or {})}
    except Exception:
        return False
    if "x-farm-harness" not in h and "x-farm-chat" not in h:
        return False
    # A client-settable header alone must never unlock native farm tools.
    # Trust it only from the farm host's own loopback MCP server, or from a
    # remote caller whose key is admin / explicitly granted native_tools.
    peer = None
    try:
        peer = access.request_peer()
    except Exception:
        peer = None
    host = ""
    try:
        host = str((peer or ("", 0))[0] or "")
    except Exception:
        host = str(peer or "")
    if host in ("127.0.0.1", "::1", "localhost", "::ffff:127.0.0.1"):
        return True
    if not host:
        return True  # in-process/console callers carry no ASGI peer
    try:
        rec = access.current_key_record() or {}
    except Exception:
        rec = {}
    return bool(rec.get("admin") or rec.get("native_tools"))


_NATIVE_TOOLS = [
    types.Tool(name="farm_skill_list",
               description="List the farm's own Agent Skills (name, slug, description).",
               inputSchema={"type": "object", "properties": {}}),
    types.Tool(name="farm_skill_read",
               description="Read a farm Skill's full SKILL.md by slug.",
               inputSchema={"type": "object", "properties": {
                   "slug": {"type": "string"}}, "required": ["slug"]}),
    types.Tool(name="farm_agent_list",
               description="List the farm's agent roles (built-in team + custom).",
               inputSchema={"type": "object", "properties": {}}),
    types.Tool(name="farm_agent_read",
               description="Read an agent role's full instructions by id.",
               inputSchema={"type": "object", "properties": {
                   "id": {"type": "string"}}, "required": ["id"]}),
    types.Tool(name="farm_prompt_list",
               description="List the farm's reusable prompts.",
               inputSchema={"type": "object", "properties": {}}),
    types.Tool(name="farm_prompt_read",
               description="Read a farm prompt's full text by slug.",
               inputSchema={"type": "object", "properties": {
                   "slug": {"type": "string"}}, "required": ["slug"]}),
    types.Tool(name="farm_group_list",
               description=("List Farm Addons item groups. Groups bundle MCP "
                            "servers, Skills, prompts, or plugins for discovery "
                            "and selection; they do not grant access."),
               inputSchema={"type": "object", "properties": {
                   "kind": {"type": "string",
                            "enum": ["mcp", "skills", "prompts", "plugins"]}},
                   "required": []}),
    types.Tool(name="farm_group_read",
               description=("Read a Farm Addons group and its member items. For "
                            "MCP groups this includes server namespaces and tool "
                            "names; call the normal namespaced tools to use them."),
               inputSchema={"type": "object", "properties": {
                   "kind": {"type": "string",
                            "enum": ["mcp", "skills", "prompts", "plugins"]},
                   "id": {"type": "string"}},
                   "required": ["kind", "id"]}),
    types.Tool(name="farm_spawn_agent",
               description=("PREFERRED delegation tool. Spawn a farm-native "
                            "sub-agent (own context + tool loop) and optionally "
                            "wait for its report. It is mirrored onto a farm "
                            "Kanban card and appears in the farm Agents tab. Use "
                            "this instead of your built-in Agent tool; pick a "
                            "role with `agent` and a board with `board_id`. The sub-agent "
                            "model is the operator's configured agent "
                            "model, never the caller's choice."),
               inputSchema={"type": "object", "properties": {
                   "task": {"type": "string", "description": "Self-contained task"},
                   "name": {"type": "string"},
                   "agent": {"type": "string",
                             "description": "Farm role id (see farm_agent_list)"},
                   "board_id": {"type": "string",
                                "description": "Kanban board to mirror the card on"},
                   "track_on_board": {"type": "boolean"},
                   "wait": {"type": "boolean"},
                   "timeout_seconds": {"type": "integer"}},
                   "required": ["task"]}),
    types.Tool(name="farm_agent_status",
               description="Get a farm sub-agent's status and report by id.",
               inputSchema={"type": "object", "properties": {
                   "id": {"type": "string"}}, "required": ["id"]}),
    types.Tool(name="farm_wait_agent",
               description="Wait for farm sub-agent(s) and return their reports.",
               inputSchema={"type": "object", "properties": {
                   "ids": {"type": "array", "items": {"type": "string"}},
                   "timeout_seconds": {"type": "integer"}}}),
    types.Tool(name="farm_agent_cancel",
               description="Cancel a running farm sub-agent by id.",
               inputSchema={"type": "object", "properties": {
                   "id": {"type": "string"}}, "required": ["id"]}),
    types.Tool(
        name="farm_ask_user",
        description=("Ask the user a clarifying question and wait for their "
                     "answer. Use this instead of asking in prose. Provide "
                     "2-6 concrete options per question; free text is always "
                     "available."),
        inputSchema={
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "questions": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "question": {"type": "string"},
                            "header": {"type": "string"},
                            "options": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "label": {"type": "string"},
                                        "description": {"type": "string"},
                                    },
                                    "required": ["label"],
                                },
                            },
                            "allow_custom": {"type": "boolean"},
                            "multi_select": {"type": "boolean"},
                        },
                        "required": ["question"],
                    },
                },
                "question": {"type": "string"},
                "options": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "label": {"type": "string"},
                            "description": {"type": "string"},
                        },
                        "required": ["label"],
                    },
                },
            },
        },
    ),
    types.Tool(name="farm_automation_list",
               description="List the farm scheduler's automations (cron/heartbeat/event).",
               inputSchema={"type": "object", "properties": {}}),
    types.Tool(name="farm_automation_create",
               description=("Create a farm automation (PREFERRED for anything "
                            "scheduled/recurring/background). target sandbox|"
                            "companion|agent; cron for recurring or an ISO time "
                            "for once; prompt+model for agent runs."),
               inputSchema={"type": "object", "properties": {
                   "name": {"type": "string"},
                   "trigger_type": {"type": "string", "enum": ["cron", "event"]},
                   "trigger_event": {"type": "string"},
                   "cron": {"type": "string"},
                   "kind": {"type": "string", "enum": ["task", "heartbeat"]},
                   "target": {"type": "string", "enum": ["sandbox", "companion", "agent"]},
                   "command": {"type": "string"}, "prompt": {"type": "string"},
                   "model": {"type": "string"}, "harness_id": {"type": "string"},
                   "workspace": {"type": "string"},
                   "offline_policy": {"type": "string", "enum": ["skip", "queue"]},
                   "timeout": {"type": "integer"}, "max_tokens": {"type": "integer"},
                   "enabled": {"type": "boolean"},
                   "deliver": {"type": "string", "enum": ["inbox", "chat", "ask"]},
                   "chat_id": {"type": "string"},
                   "ask_options": {"type": "array", "items": {"type": "string"}}},
                   "required": ["name"]}),
    types.Tool(name="farm_automation_run",
               description="Run a farm automation now.",
               inputSchema={"type": "object", "properties": {
                   "id": {"type": "string"}}, "required": ["id"]}),
    types.Tool(name="farm_automation_toggle",
               description="Pause/resume a farm automation.",
               inputSchema={"type": "object", "properties": {
                   "id": {"type": "string"}}, "required": ["id"]}),
    types.Tool(name="farm_automation_delete",
               description="Delete a farm automation.",
               inputSchema={"type": "object", "properties": {
                   "id": {"type": "string"}}, "required": ["id"]}),
    types.Tool(name="farm_board_list",
               description="List the farm Kanban boards and the current one.",
               inputSchema={"type": "object", "properties": {}}),
    types.Tool(name="farm_board_new",
               description="Create a new farm Kanban board and select it.",
               inputSchema={"type": "object", "properties": {
                   "name": {"type": "string"}}, "required": ["name"]}),
    types.Tool(name="farm_board_create",
               description=("Create a farm Kanban card (use for planning; "
                            "farm_spawn_agent mirrors agents to cards too)."),
               inputSchema={"type": "object", "properties": {
                   "title": {"type": "string"},
                   "body": {"type": "string"},
                   "agent": {"type": "string"},
                   "board_id": {"type": "string"}},
                   "required": ["title"]}),
    types.Tool(name="farm_board_delete",
               description=("Delete a farm Kanban board and all of its cards. "
                            "Use for test cleanup."),
               inputSchema={"type": "object", "properties": {
                   "board_id": {"type": "string"}},
                   "required": ["board_id"]}),
    types.Tool(name="farm_board_verdict",
               description=("Record the final PASS/FAIL review verdict for a "
                            "Kanban card."),
               inputSchema={"type": "object", "properties": {
                   "card_id": {"type": "string"},
                   "verdict": {"type": "string", "enum": ["pass", "fail"]},
                   "text": {"type": "string"}},
                   "required": ["card_id", "verdict", "text"]}),
    types.Tool(name="farm_board_cards",
               description="List cards on a farm Kanban board.",
               inputSchema={"type": "object", "properties": {
                   "board_id": {"type": "string"}}}),
    types.Tool(name="farm_board_update",
               description="Update a farm Kanban card (status/title/body/role).",
               inputSchema={"type": "object", "properties": {
                   "card_id": {"type": "string"},
                   "status": {"type": "string"},
                   "title": {"type": "string"},
                   "body": {"type": "string"},
                   "agent": {"type": "string"}},
                   "required": ["card_id"]}),
    types.Tool(name="farm_machine_list",
               description=("List the backend machines available for tools: the "
                            "Open Terminal sandbox, the farm-native shell, and "
                            "every connected companion, with workspace/platform "
                            "and which is selected."),
               inputSchema={"type": "object", "properties": {}}),
    types.Tool(name="farm_machine_select",
               description=("Switch the active backend. Use 'sandbox' for Open "
                            "Terminal, 'farm' (or 'farm-host'/'native') for the "
                            "farm-native shell when the key is admin, or a "
                            "companion id/name. Optionally switch a companion's "
                            "workspace in the same call."),
               inputSchema={"type": "object", "properties": {
                   "machine": {"type": "string"},
                   "workspace": {"type": "string"}}, "required": ["machine"]}),
    types.Tool(name="farm_machine_workspace",
               description=("Switch the workspace folder on a connected "
                            "companion machine."),
               inputSchema={"type": "object", "properties": {
                   "workspace": {"type": "string"},
                   "machine": {"type": "string"}}, "required": ["workspace"]}),
    types.Tool(name="farm_companion_info",
               description=("The connected companion machine(s) and which one "
                            "is selected, with its workspace path."),
               inputSchema={"type": "object", "properties": {}}),
    types.Tool(name="farm_companion_list",
               description=("List files on the selected companion machine "
                            "(relative to its workspace, e.g. 'Desktop')."),
               inputSchema={"type": "object", "properties": {
                   "machine": {"type": "string", "description": "Target companion id/name (default: selected)"},
                   "path": {"type": "string"}, "limit": {"type": "integer"}}}),
    types.Tool(name="farm_companion_read",
               description="Read a file from the selected companion machine.",
               inputSchema={"type": "object", "properties": {
                   "machine": {"type": "string", "description": "Target companion id/name (default: selected)"},
                   "path": {"type": "string"},
                   "max_bytes": {"type": "integer"}}, "required": ["path"]}),
    types.Tool(name="farm_companion_glob",
               description="Glob files on the selected companion machine.",
               inputSchema={"type": "object", "properties": {
                   "machine": {"type": "string", "description": "Target companion id/name (default: selected)"},
                   "pattern": {"type": "string"},
                   "limit": {"type": "integer"}}, "required": ["pattern"]}),
    types.Tool(name="farm_companion_grep",
               description="Search file contents on the selected companion machine.",
               inputSchema={"type": "object", "properties": {
                   "machine": {"type": "string", "description": "Target companion id/name (default: selected)"},
                   "pattern": {"type": "string"},
                   "path": {"type": "string"},
                   "limit": {"type": "integer"}}, "required": ["pattern"]}),
    types.Tool(name="farm_companion_write",
               description=("Write a file on the selected companion machine "
                            "(confined to its workspace)."),
               inputSchema={"type": "object", "properties": {
                   "machine": {"type": "string", "description": "Target companion id/name (default: selected)"},
                   "path": {"type": "string"},
                   "content": {"type": "string"}},
                   "required": ["path", "content"]}),
    types.Tool(name="farm_companion_edit",
               description=("Replace text in a file on the selected companion "
                            "(confined to its workspace)."),
               inputSchema={"type": "object", "properties": {
                   "machine": {"type": "string", "description": "Target companion id/name (default: selected)"},
                   "path": {"type": "string"},
                   "old_text": {"type": "string"},
                   "new_text": {"type": "string"},
                   "replace_all": {"type": "boolean"}},
                   "required": ["path", "old_text", "new_text"]}),
    types.Tool(name="farm_companion_patch",
               description=("Apply a unified diff to files on the selected "
                            "companion (confined to its workspace)."),
               inputSchema={"type": "object", "properties": {
                   "machine": {"type": "string", "description": "Target companion id/name (default: selected)"},
                   "patch": {"type": "string"}},
                   "required": ["patch"]}),
    types.Tool(name="farm_fs_list",
               description=("List files on the selected backend (companion, "
                            "farm-native, or sandbox). Use machine to override."),
               inputSchema={"type": "object", "properties": {
                   "machine": {"type": "string", "description": "farm, sandbox, or companion id/name"},
                   "path": {"type": "string"}, "limit": {"type": "integer"}}}),
    types.Tool(name="farm_fs_read",
               description="Read a file on the selected backend.",
               inputSchema={"type": "object", "properties": {
                   "machine": {"type": "string"},
                   "path": {"type": "string"},
                   "max_bytes": {"type": "integer"}}, "required": ["path"]}),
    types.Tool(name="farm_fs_glob",
               description="Glob files on the selected backend.",
               inputSchema={"type": "object", "properties": {
                   "machine": {"type": "string"},
                   "pattern": {"type": "string"},
                   "path": {"type": "string"},
                   "limit": {"type": "integer"}}, "required": ["pattern"]}),
    types.Tool(name="farm_fs_grep",
               description="Search file contents on the selected backend.",
               inputSchema={"type": "object", "properties": {
                   "machine": {"type": "string"},
                   "pattern": {"type": "string"},
                   "path": {"type": "string"},
                   "glob": {"type": "string"},
                   "ignore_case": {"type": "boolean"},
                   "limit": {"type": "integer"}}, "required": ["pattern"]}),
    types.Tool(name="farm_fs_write",
               description="Write a file on the selected backend.",
               inputSchema={"type": "object", "properties": {
                   "machine": {"type": "string"},
                   "path": {"type": "string"},
                   "content": {"type": "string"}},
                   "required": ["path", "content"]}),
    types.Tool(name="farm_fs_edit",
               description="Replace text in a file on the selected backend.",
               inputSchema={"type": "object", "properties": {
                   "machine": {"type": "string"},
                   "path": {"type": "string"},
                   "old_text": {"type": "string"},
                   "new_text": {"type": "string"},
                   "replace_all": {"type": "boolean"}},
                   "required": ["path", "old_text", "new_text"]}),
    types.Tool(name="farm_companion_run",
               description=("Run a shell command on the selected companion "
                            "machine (PowerShell on Windows, bash on Linux/macOS). "
                            "Short commands run inline (<=120s). For long work set "
                            "background:true (or timeout_seconds>120): it returns "
                            "a job id; poll with farm_companion_job and stop with "
                            "farm_companion_job_kill."),
               inputSchema={"type": "object", "properties": {
                   "machine": {"type": "string", "description": "Target companion id/name (default: selected)"},
                   "command": {"type": "string"},
                   "cwd": {"type": "string"},
                   "background": {"type": "boolean"},
                   "timeout_seconds": {"type": "integer"}},
                   "required": ["command"]}),
    types.Tool(name="farm_companion_job",
               description=("Status/output tail of a background companion command "
                            "started by farm_companion_run."),
               inputSchema={"type": "object", "properties": {
                   "machine": {"type": "string", "description": "Target companion id/name (default: selected)"},
                   "id": {"type": "string"}}, "required": ["id"]}),
    types.Tool(name="farm_companion_job_kill",
               description="Stop a background companion command.",
               inputSchema={"type": "object", "properties": {
                   "machine": {"type": "string", "description": "Target companion id/name (default: selected)"},
                   "id": {"type": "string"}}, "required": ["id"]}),
    types.Tool(name="farm_companion_job_list",
               description="List background commands on the selected companion.",
               inputSchema={"type": "object", "properties": {
                   "machine": {"type": "string", "description": "Target companion id/name (default: selected)"}}}),
]


def _mcp_identity() -> str:
    """The caller's access key for MCP-native farm tools.

    Uses the request's auth headers (the MCP client sends its key); falls back
    to an admin key for the trusted single-owner farm.
    """
    try:
        import access
        h = access.request_auth_headers() or {}
        tok = str(h.get("authorization") or h.get("x-api-key") or "").strip()
        if tok.lower().startswith("bearer "):
            tok = tok[7:].strip()
        if tok and access.key_record(tok):
            return tok
    except Exception:
        pass
    try:
        import access
        keys = access.access_keys()
        for tok, rec in keys.items():
            if rec.get("admin"):
                return tok
        return next(iter(keys), "")
    except Exception:
        return ""


_ACTIVE_CHAT: dict = {}


def set_active_chat(owner: str, chat_id: str) -> None:
    owner = str(owner or "")
    cid = str(chat_id or "").strip()[:120]
    if owner and cid:
        _ACTIVE_CHAT[owner] = cid


def clear_active_chat(owner: str, chat_id: str = "") -> None:
    owner = str(owner or "")
    if not owner:
        return
    if chat_id and _ACTIVE_CHAT.get(owner) != str(chat_id):
        return
    _ACTIVE_CHAT.pop(owner, None)


def _mcp_chat() -> str:
    """Chat id the calling ACP/agent session belongs to.

    Prefer the X-Farm-Chat header; fall back to the owner's active chat (set
    while an ACP chat turn runs) so a session that does not forward the header
    still tags its boards/agents to the chat they came from."""
    try:
        import access
        h = access.request_auth_headers() or {}
        for k, v in h.items():
            if str(k).lower() == "x-farm-chat" and v:
                return str(v).strip()[:120]
    except Exception:
        pass
    try:
        import hashlib
        who = _mcp_identity()
        if who:
            owner = hashlib.sha256(("assistant:" + who).encode()).hexdigest()[:16]
            v = _ACTIVE_CHAT.get(owner)
            if v:
                return str(v)[:120]
    except Exception:
        pass
    return ""


_NATIVE_CATALOG: dict = {}


def _mcp_request(tok: str):
    from starlette.requests import Request
    headers = []
    if tok:
        headers.append((b"authorization", ("Bearer " + tok).encode()))
    return Request({
        "type": "http", "method": "POST", "path": "/mcp",
        "query_string": b"", "scheme": "https", "headers": headers,
        "server": ("127.0.0.1", 8198), "client": ("127.0.0.1", 1),
    })


def _native_covered() -> set:
    return {
        "ask_user", "automation_list", "automation_create",
        "automation_run", "automation_toggle", "automation_delete",
        "spawn_agents", "wait_agents", "cancel_agent",
        "skill_list", "skill",
        "board_list", "board_new", "board_create", "board_update",
        "board_cards",
    }


async def _native_catalog() -> dict:
    import time
    import hashlib
    import types as pytypes
    import routes.assistant as A
    tok = _mcp_identity()
    now = time.time()
    cached = _NATIVE_CATALOG.get(tok)
    if cached and now - float(cached.get("ts") or 0) < 30:
        return cached
    owner = (hashlib.sha256(("assistant:" + tok).encode()).hexdigest()[:16]
             if tok else "console")
    req = _mcp_request(tok)
    try:
        settings = A._load_settings(owner, tok)
    except Exception:
        settings = {}
    try:
        ctx = await A._context(req)
    except Exception:
        ctx = {}
    ctx["terminal_installed"] = True
    ctx["desktop_agent_connected"] = True
    ctx.setdefault("desktop_agent_workspace", "workspace")
    try:
        plugin_cat = await A._desktop_plugin_catalog(owner)
        ctx["desktop_plugin_tools"] = plugin_cat.get("tools") or []
    except Exception:
        pass
    c = pytypes.SimpleNamespace(
        chat_id="", model=str(A._effective_chat_model(owner, tok, settings) or ""),
        decision_model=str(settings.get("decision_model") or ""),
        embedding_model=str(settings.get("embedding_model") or ""),
        collection=str(settings.get("collection") or ""),
        terminal_enabled=True, plugin_tools=None, skills=None,
        prompts=None, mcp_servers=None, image="", images=[],
    )
    try:
        connected = bool(ctx.get("desktop_agent_connected"))
    except Exception:
        connected = False
    try:
        tools, dispatch = A._assistant_tool_specs(
            ctx, c, companion=connected)
    except Exception:
        tools, dispatch = [], {}
    covered = _native_covered()
    existing = {t.name for t in _NATIVE_TOOLS}
    mcp_tools, name_map = [], {}
    for item in tools:
        if not isinstance(item, dict):
            continue
        fn = item.get("function") or {}
        native = str(fn.get("name") or "").strip()
        if (not native or native in covered or native.startswith("mcp_")
                or native.startswith("mcp__")):
            continue
        mcp_name = "farm_" + native
        if mcp_name in existing or mcp_name in name_map:
            continue
        schema = fn.get("parameters")
        if not isinstance(schema, dict):
            schema = {"type": "object", "properties": {}}
        mcp_tools.append(types.Tool(
            name=mcp_name,
            description=str(fn.get("description") or native)[:1024],
            inputSchema=schema,
        ))
        name_map[mcp_name] = native
    data = {
        "ts": now, "tools": mcp_tools, "map": name_map,
        "dispatch": dispatch, "request": req, "owner": owner,
        "key": tok, "user": str((A.access.key_record(tok) or {}).get("name")
                                or "user") if tok else "user",
        "ctx": ctx, "c": c, "companion": connected,
    }
    _NATIVE_CATALOG[tok] = data
    return data


async def _execute_native_mcp(cat: dict, native: str, arguments: dict):
    import asyncio
    import assistant_events
    import routes.assistant as A
    spec = (cat.get("dispatch") or {}).get(native) or {}
    if not spec:
        return _error("unknown native farm tool " + native, "unknown_tool")
    q: asyncio.Queue = asyncio.Queue()
    owner = cat.get("owner") or ""

    async def relay():
        while True:
            kind, payload = await q.get()
            if kind == "event" and isinstance(payload, dict):
                assistant_events.publish(owner, {"type": "ask_user", **payload})

    task = asyncio.create_task(relay())
    try:
        result = await A._execute_dispatch_tool(
            native, arguments or {}, spec,
            request=cat.get("request"), owner=owner,
            key=cat.get("key") or "", user=cat.get("user") or "user",
            session="mcp", ctx=cat.get("ctx") or {}, c=cat.get("c"),
            fwd={}, q=q, companion=bool(cat.get("companion")),
        )
        # Native dispatch returns plain text for tools like update_todos and
        # ask_user. MCP requires CallToolResult.content to be a list of
        # content blocks; a bare string is split into one block per character
        # by some clients.
        if isinstance(result, str):
            return _text(result)
        if isinstance(result, (dict, list)):
            return _text(result)
        return result
    except Exception as e:  # noqa: BLE001
        return _error("farm native tool failed: " + str(e), "farm_error")
    finally:
        task.cancel()


async def _farm_board_verdict(arguments: dict):
    import hashlib
    import assistant_board
    import assistant_events
    tok = _mcp_identity()
    owner = (hashlib.sha256(("assistant:" + tok).encode()).hexdigest()[:16]
             if tok else "console")
    cid = str(arguments.get("card_id") or "").strip()
    verdict = str(arguments.get("verdict") or "").strip().lower()
    text = str(arguments.get("text") or "")
    if not cid or verdict not in ("pass", "fail", "passed", "failed"):
        return _error("card_id and verdict pass|fail are required",
                      "bad_request")
    try:
        card = assistant_board.apply_verdict(
            owner, cid, verdict, text=text, actor="mcp")
    except Exception as e:  # noqa: BLE001
        return _error("board verdict failed: " + str(e), "farm_error")
    try:
        assistant_events.publish(owner, {
            "type": "board", "chat_id": card.get("chat_id") or "",
            "card_id": cid, "action": "review_verdict"})
    except Exception:
        pass
    return _text({"ok": True, "card_id": cid,
                  "verdict": card.get("review_verdict"),
                  "status": card.get("status")})


async def _farm_ask_tool(arguments: dict):
    import asyncio, hashlib
    import assistant_events
    import routes.assistant as A
    tok = _mcp_identity()
    owner = (hashlib.sha256(("assistant:" + tok).encode()).hexdigest()[:16]
             if tok else "console")
    q: asyncio.Queue = asyncio.Queue()
    task = asyncio.create_task(A._ask_user(arguments or {}, "", q))
    try:
        _, payload = await q.get()
        assistant_events.publish(owner, {
            "type": "ask_user", **payload})
        # MCP wants content blocks: a bare string was validated character by
        # character and cloud harnesses got ~300 errors instead of the answer
        return _text(await task)
    except Exception as e:  # noqa: BLE001
        return _error("ask_user failed: " + str(e), "farm_error")
    finally:
        if not task.done():
            task.cancel()


async def _farm_agent_tool(name: str, arguments: dict):
    import hashlib
    import access
    import assistant_agents
    from starlette.requests import Request
    from fastapi.concurrency import run_in_threadpool
    import routes.assistant as A

    if name == "farm_agent_cancel":
        aid = str(arguments.get("id") or "").strip()
        ok = assistant_agents.cancel(aid)
        return _text({"cancelled": bool(ok), "id": aid})

    if name == "farm_agent_status":
        aid = str(arguments.get("id") or "").strip()
        a = assistant_agents.get(aid)
        if not a:
            return _error("agent not found", "not_found", id=aid)
        return _text(A._agent_report(a))

    if name == "farm_wait_agent":
        ids = arguments.get("ids")
        owner_tok = _mcp_identity()
        owner = (hashlib.sha256(("assistant:" + owner_tok).encode())
                 .hexdigest()[:16] if owner_tok else "")
        if not isinstance(ids, list) or not ids:
            ids = assistant_agents.active_ids(owner)
        ids = [str(x) for x in ids][:32]
        try:
            timeout = float(arguments.get("timeout_seconds") or 300)
        except Exception:
            timeout = 300.0
        res = await assistant_agents.wait(ids, max(1.0, min(timeout, 3600)))
        return _text("\n\n".join(A._agent_report(a) for a in res) or "no agents")

    # farm_spawn_agent
    task = str(arguments.get("task") or "").strip()
    if not task:
        return _error("task is required", "invalid")
    tok = _mcp_identity()
    if not tok:
        return _error("no farm identity available for spawning", "no_identity")
    owner = hashlib.sha256(("assistant:" + tok).encode()).hexdigest()[:16]
    rec = access.key_record(tok) or {}
    user = str(rec.get("name") or "user")
    headers = {}
    headers["authorization"] = "Bearer " + tok
    scope = {"type": "http", "headers": [
        (b"authorization", ("Bearer " + tok).encode())],
        "method": "POST", "path": "/mcp", "query_string": b"",
        "scheme": "https", "server": ("127.0.0.1", 8199),
        "client": ("127.0.0.1", 1)}
    req = Request(scope)
    ctx = await run_in_threadpool(A._context, req)
    settings = A._load_settings(owner, tok)
    role = str(arguments.get("agent") or "")
    assigned = str((settings.get("agent_models") or {}).get(role) or "").strip()
    prof = A._agent_profile(owner, tok, role, include_team=True)
    # Configured model only; the calling agent cannot choose its own model.
    override = assigned or str((prof or {}).get("model") or "").strip()
    model = override
    if not model:
        if role:
            return _error(
                "No agent model is configured for role '%s'. Set it in "
                "Harness -> Settings -> Agent models (or the TUI /agent-model)."
                % role, "agent_model_required")
        am = settings.get("agent_models") or {}
        # Unlabeled agents inherit the user's SELECTED CHAT MODEL, not another
        # role's model. A configured `default` is only a last resort.
        model = str(A._effective_chat_model(owner, tok, settings)
                    or am.get("default") or "").strip()
        override = model
    if not model:
        return _error(
            "No agent model is configured. Set Harness -> Settings -> Agent "
            "models (or the TUI /agent-model), or pass an `agent` role.",
            "agent_model_required")
    # Pick a model that actually has a spare sub-agent slot; otherwise a
    # single-slot model reserves its only slot for the main chat.
    def _has_slot(m):
        try:
            return assistant_agents.subagent_capacity(m) > 0
        except Exception:
            return False
    if not _has_slot(model):
        if override:
            return _error(
                "the configured sub-agent model '%s' has no spare slot; "
                "raise --parallel or use a load-balanced model" % model,
                "no_capacity")
        alt = next((m for m in (ctx.get("chat") or []) if _has_slot(m)), None)
        if alt is None:
            return _error(
                "no farm model has a spare sub-agent slot; raise --parallel or "
                "use a load-balanced model", "no_capacity")
        model = alt
    c = A.ChatIn(
        model=model, capability="chat", messages=[],
        terminal_enabled=bool(settings.get("terminal")),
        mcp_servers=settings.get("mcp_servers"),
        skills=settings.get("skills"),
        collection=str(settings.get("collection") or ""),
        embedding_model=str(settings.get("embedding_model") or ""),
        chat_id="")
    a = assistant_agents.create(owner, tok,
                                str(arguments.get("name") or task)[:80],
                                model, task, parent_chat=_mcp_chat())
    a["auto_continue"] = bool(arguments.get("auto_continue", True))
    try:
        a["max_rounds"] = A._dynamic_round_budget(model, task)
    except Exception:
        pass
    if prof:
        a["agent_profile"] = prof.get("id") or ""
        a["profile_system"] = str(prof.get("system") or "")
        a["agent_rules"] = prof.get("permissions") or []
    # Mirror farm sub-agents onto the Kanban board (the farm system), unless
    # explicitly opted out.
    if arguments.get("track_on_board", True) is not False:
        try:
            import assistant_board
            board = (str(arguments.get("board_id") or "").strip()
                     or assistant_board.current_board(owner))
            card = assistant_board.create_card(
                owner, board, str(arguments.get("name") or task)[:120], task,
                priority=1, model=model,
                agent_profile=str((prof or {}).get("id") or ""),
                status="ready", created_by_type="agent",
                created_by="farm_spawn_agent")
            assistant_board.claim_card(owner, card["id"], agent_id=a["id"])
            a["board_card_id"] = card["id"]
        except Exception:
            pass
    _runner = (A._run_harness_agent
               if str(a.get("model") or "").startswith("harness:")
               else (A._run_board_card_agent if a.get("board_card_id")
                     else A._run_subagent))
    assistant_agents.spawn(
        a, lambda ag: _runner(
            ag, ctx, c, headers, user, "assistant-" + owner[:16], False))
    if arguments.get("wait"):
        try:
            timeout = float(arguments.get("timeout_seconds") or 300)
        except Exception:
            timeout = 300.0
        res = await assistant_agents.wait([a["id"]],
                                          max(1.0, min(timeout, 3600)))
        return _text("\n\n".join(A._agent_report(x) for x in res))
    return _text({"id": a["id"], "status": "started",
                  "hint": "call farm_wait_agent or farm_agent_status"})


async def _farm_automation_tool(name: str, arguments: dict):
    import hashlib
    import access
    from starlette.requests import Request
    import routes.assistant as A
    tok = _mcp_identity()
    if not tok:
        return _error("no farm identity available", "no_identity")
    owner = hashlib.sha256(("assistant:" + tok).encode()).hexdigest()[:16]
    scope = {"type": "http", "headers": [
        (b"authorization", ("Bearer " + tok).encode())],
        "method": "POST", "path": "/mcp", "query_string": b"",
        "scheme": "https", "server": ("127.0.0.1", 8199),
        "client": ("127.0.0.1", 1)}
    req = Request(scope)
    tool = name[len("farm_"):]
    args = dict(arguments or {})
    current_model = str(args.get("model")
                        or A._effective_chat_model(owner, tok) or "")
    try:
        out = await A._handle_automation_tool(tool, args, req,
                                              current_model=current_model)
    except Exception as e:
        return _error(str(e), "automation_error")
    return _text(out)


async def _farm_board_tool(name: str, arguments: dict):
    import hashlib
    import assistant_board
    tok = _mcp_identity()
    if not tok:
        return _error("no farm identity available", "no_identity")
    owner = hashlib.sha256(("assistant:" + tok).encode()).hexdigest()[:16]
    if name == "farm_board_list":
        return _text({"current": assistant_board.current_board(owner),
                      "boards": assistant_board.list_boards(owner)})
    if name == "farm_board_new":
        nm = str(arguments.get("name") or "").strip()
        if not nm:
            return _error("name is required", "invalid")
        b = assistant_board.create_board(owner, nm)
        try:
            assistant_board.set_current_board(owner, b["id"])
        except Exception:
            pass
        try:
            assistant_board.set_board_chat(owner, b["id"], _mcp_chat())
        except Exception:
            pass
        return _text(b)
    if name == "farm_board_delete":
        bid = str(arguments.get("board_id") or "").strip()
        if not bid:
            return _error("board_id is required", "invalid")
        return _text({"id": bid,
                      "deleted": assistant_board.delete_board(owner, bid)})
    board = (str(arguments.get("board_id") or "").strip()
             or assistant_board.current_board(owner))
    if name == "farm_board_create":
        title = str(arguments.get("title") or "").strip()
        if not title:
            return _error("title is required", "invalid")
        card = assistant_board.create_card(
            owner, board, title[:300], str(arguments.get("body") or "")[:20000],
            agent_profile=str(arguments.get("agent") or ""), status="ready",
            created_by_type="agent", created_by="farm_board_create")
        return _text(card)
    if name == "farm_board_cards":
        return _text(assistant_board.get_board(owner, board))
    if name == "farm_board_update":
        cid = str(arguments.get("card_id") or "").strip()
        if not cid:
            return _error("card_id is required", "invalid")
        fields = {}
        for k in ("status", "title", "body"):
            if arguments.get(k) is not None:
                fields[k] = arguments[k]
        if arguments.get("agent") is not None:
            fields["agent_profile"] = arguments["agent"]
        try:
            return _text(assistant_board.update_card(owner, cid, **fields))
        except Exception as e:
            return _error(str(e), "board_error")
    return _error("unknown board tool " + name, "unknown_tool")


async def _farm_companion_tool(name: str, arguments: dict):
    import hashlib
    import companion_harness
    tok = _mcp_identity()
    if not tok:
        return _error("no farm identity available", "no_identity")
    owner = hashlib.sha256(("assistant:" + tok).encode()).hexdigest()[:16]
    harnesses = companion_harness.harnesses(owner, include_offline=True)
    selected = companion_harness.selected(owner) or ""
    if name == "farm_machine_list":
        # Reuse the native machine list (sandbox + farm-native + companions)
        # so this surface and the native Harness advertise the same ids. The
        # old duplicate "farm-host" pseudo-row could be listed but never
        # selected (it is not a companion harness).
        try:
            cat = await _native_catalog()
            return await _execute_native_mcp(cat, "machine_list", {})
        except Exception:  # noqa: BLE001
            pass
        rows = [
            {"id": "sandbox", "name": "Open Terminal",
             "platform": "linux", "connected": True, "selected": False},
            {"id": "farm", "name": "Farm native",
             "platform": "linux", "connected": True, "selected": False},
        ]
        for h in harnesses:
            rows.append({"id": h.get("id"), "name": h.get("name"),
                         "platform": h.get("platform") or "",
                         "workspace": h.get("workspace") or "",
                         "connected": bool(h.get("connected")),
                         "selected": h.get("id") == selected})
        return _text({"selected": selected, "machines": rows})
    if name == "farm_companion_info":
        return _text({"selected": selected, "harnesses": harnesses})
    if name in ("farm_machine_select", "farm_machine_workspace"):
        want = str(arguments.get("machine") or "").strip()
        workspace = str(arguments.get("workspace") or "").strip()
        # farm / farm-host / sandbox are not companion harnesses; delegate to
        # the native machine switch so every surface accepts the same ids.
        if want.lower() in (
                "farm", "farm-host", "farm_host", "farm-native",
                "farm_native", "farm host", "native",
                "sandbox", "open-terminal", "open_terminal", "open terminal"):
            try:
                cat = await _native_catalog()
                return await _execute_native_mcp(
                    cat, "machine_select",
                    {"machine": want, "workspace": workspace})
            except Exception as e:  # noqa: BLE001
                return _error("machine switch failed: " + str(e),
                              "machine_error")
        match = None
        if want:
            match = next((h for h in harnesses
                          if h.get("id") == want or h.get("name") == want), None)
            if match is None:
                return _error("unknown machine " + want, "unknown_machine")
            if not match.get("connected"):
                return _error("machine is offline", "harness_offline",
                              harness=match.get("id"))
        else:
            match = next((h for h in harnesses
                          if h.get("id") == selected), None)
            if match is None:
                match = next((h for h in harnesses if h.get("connected")), None)
        if match is None:
            return _error("no companion device is selected or connected",
                          "no_companion")
        hid = str(match.get("id") or "")
        if name == "farm_machine_select":
            companion_harness.select(owner, hid)
        if workspace:
            res = await companion_harness.enqueue_job(
                owner, {"kind": "fs", "op": "set_workspace",
                        "args": {"path": workspace}}, 15, harness_id=hid)
            if not res.get("ok"):
                return _error(str(res.get("error") or "workspace switch failed"),
                              "companion_error", harness=hid)
            data = res.get("data") or {}
            workspace = str(data.get("workspace") or workspace)
            companion_harness.set_workspace(owner, workspace, hid, lock=True)
        try:
            import assistant_events
            assistant_events.publish(owner, {"type": "desktop_harnesses"})
        except Exception:
            pass
        return _text({"selected": companion_harness.selected(owner) or hid,
                      "name": match.get("name"),
                      "workspace": companion_harness.workspace(owner, hid)})
    want = str(arguments.get("machine") or "").strip()
    if want:
        match = next((h for h in harnesses
                      if h.get("id") == want or h.get("name") == want), None)
        if match is None:
            return _error("unknown machine " + want, "unknown_machine")
        if not match.get("connected"):
            return _error("machine is offline", "harness_offline",
                          harness=match.get("id"))
        hid = str(match.get("id"))
    else:
        hid = selected
    if not hid:
        hid = next((h.get("id") for h in harnesses if h.get("connected")),
                   "")
    if not hid:
        return _error("no companion device is selected or connected",
                      "no_companion",
                      hint="call farm_machine_list / farm_machine_select")
    if not companion_harness.connected(owner, hid):
        return _error("the selected companion is offline", "harness_offline",
                      harness=hid)
    if name in ("farm_companion_job", "farm_companion_job_kill",
                "farm_companion_job_list"):
        jid = str(arguments.get("id") or "").strip()
        kind = {"farm_companion_job": "terminal_status",
                "farm_companion_job_kill": "terminal_kill",
                "farm_companion_job_list": "terminal_list"}[name]
        payload = {"kind": kind}
        if jid:
            payload["id"] = jid
        res = await companion_harness.enqueue_job(owner, payload, 40,
                                                  harness_id=hid)
        if not res.get("ok"):
            return _error(str(res.get("error") or "companion job failed"),
                          "companion_error", harness=hid)
        return _text(res.get("data") or res.get("output") or {})
    if name == "farm_companion_run":
        cmd = str(arguments.get("command") or "").strip()
        if not cmd:
            return _error("command is required", "invalid")
        try:
            timeout = int(arguments.get("timeout_seconds") or 120)
        except Exception:
            timeout = 120
        cwd = str(arguments.get("cwd") or "")
        if arguments.get("background") or timeout > 120:
            res = await companion_harness.enqueue_job(
                owner, {"kind": "terminal_start", "command": cmd,
                        "cwd": cwd, "timeout": max(60, timeout)}, 60,
                harness_id=hid)
            if not res.get("ok"):
                return _error(str(res.get("error") or "companion start failed"),
                              "companion_error", harness=hid)
            data = res.get("data") or {}
            return _text({"job_id": data.get("id") or res.get("output"),
                          "pid": data.get("pid"),
                          "hint": "poll farm_companion_job with this id; "
                                  "stop with farm_companion_job_kill"})
        res = await companion_harness.enqueue(owner, cmd, cwd, timeout,
                                              harness_id=hid)
        if not res.get("executed"):
            return _error(str(res.get("error") or "companion did not run the command"),
                          "companion_error", harness=hid)
        # A non-zero exit is the command's result, not a harness failure;
        # always return the exit code and output so the caller can see why.
        return _text({"exit_code": res.get("exit_code"),
                      "success": bool(res.get("success")),
                      "output": str(res.get("output") or "")[:12000]})
    ops = {
        "farm_companion_list": ("list_dir", ("path", "limit")),
        "farm_companion_read": ("read", ("path", "max_bytes")),
        "farm_companion_glob": ("glob", ("pattern", "limit")),
        "farm_companion_grep": ("grep", ("pattern", "path", "limit")),
        "farm_companion_write": ("write", ("path", "content")),
        "farm_companion_edit": ("edit", ("path", "old_text", "new_text",
                                          "replace_all")),
        "farm_companion_patch": ("patch", ("patch",)),
    }
    op, keys = ops.get(name, ("", ()))
    if not op:
        return _error("unknown companion tool " + name, "unknown_tool")
    args = {k: arguments.get(k) for k in keys if arguments.get(k) is not None}
    res = await companion_harness.enqueue_job(
        owner, {"kind": "fs", "op": op, "args": args}, 90, harness_id=hid)
    if not res.get("executed"):
        return _error(str(res.get("error") or "companion file job failed"),
                      "companion_error", harness=hid)
    data = res.get("data")
    if isinstance(data, dict) and data.get("error"):
        return _error(str(data.get("error")), "companion_error", harness=hid)
    return _text(data)


async def _farm_fs_tool(name: str, arguments: dict):
    import access, hashlib
    import companion_harness
    tok = _mcp_identity()
    if not tok:
        return _error("no farm identity available", "no_identity")
    owner = hashlib.sha256(("assistant:" + tok).encode()).hexdigest()[:16]
    rec = access.key_record(tok) or {}
    want = str(arguments.get("machine") or "").strip()
    target, hid = "", ""
    if want.lower() in ("farm", "farm-host", "native"):
        if not rec.get("admin"):
            return _error("farm-native file access is admin-only", "forbidden")
        target = "farm"
    elif want.lower() == "sandbox":
        target = "sandbox"
    elif want:
        hs = companion_harness.harnesses(owner, include_offline=True)
        match = next((h for h in hs
                      if h.get("id") == want or h.get("name") == want), None)
        if not match:
            return _error("unknown machine " + want, "unknown_machine")
        if not match.get("connected"):
            return _error("companion " + want + " is offline", "offline")
        target, hid = "companion", str(match.get("id") or "")
    else:
        if companion_harness.connected(owner):
            target, hid = "companion", companion_harness.selected(owner)
        elif rec.get("admin"):
            target = "farm"
        else:
            target = "sandbox"
    ops = {
        "farm_fs_list": ("list_dir", ("path", "limit")),
        "farm_fs_read": ("read", ("path", "max_bytes")),
        "farm_fs_glob": ("glob", ("pattern", "path", "limit")),
        "farm_fs_grep": ("grep", ("pattern", "path", "glob",
                                  "ignore_case", "limit")),
        "farm_fs_write": ("write", ("path", "content", "mkdir")),
        "farm_fs_edit": ("edit", ("path", "old_text", "new_text",
                                  "replace_all")),
    }
    op, keys = ops.get(name, ("", ()))
    if not op:
        return _error("unknown fs tool " + name, "unknown_tool")
    args = {k: arguments.get(k) for k in keys
            if arguments.get(k) is not None}
    try:
        from fs_backend import fs_call
        data = await fs_call(op, args, target=target, owner=owner, hid=hid,
                             user=owner[:20], session="mcp")
        return _text(data)
    except Exception as e:  # noqa: BLE001
        return _error(str(e), "fs_error", backend=target)


async def _native_call(name: str, arguments: dict):
    from . import skills as skills_store, prompts as prompts_store, agents as agent_store
    try:
        if name == "farm_skill_list":
            return _text([{"slug": x.get("slug"), "name": x.get("name"),
                           "description": x.get("description") or ""}
                          for x in skills_store.list_skills()])
        if name == "farm_skill_read":
            slug = str(arguments.get("slug") or "").strip()
            item = skills_store.get_skill(slug)
            if not item:
                return _error("skill not found", "not_found", slug=slug)
            return _text({"slug": slug, "content": item.get("content") or ""})
        if name == "farm_agent_list":
            import assistant_team
            rows = [{"id": p.get("id"), "name": p.get("name"),
                     "description": p.get("description") or "",
                     "builtin": True} for p in assistant_team.team_profiles()]
            rows += [{"id": p.get("id"), "name": p.get("name"),
                      "description": p.get("description") or "",
                      "builtin": False}
                     for p in agent_store.list_agents("", admin=True)]
            return _text(rows)
        if name == "farm_agent_read":
            aid = str(arguments.get("id") or "").strip()
            import assistant_team
            p = assistant_team.team_profile(aid)
            if p:
                return _text({"id": aid, "content": p.get("system") or ""})
            p = agent_store.get_agent(aid, "", admin=True)
            if p:
                return _text({"id": aid,
                              "content": p.get("system") or p.get("body") or ""})
            return _error("agent not found", "not_found", id=aid)
        if name == "farm_prompt_list":
            return _text([{"slug": x.get("slug"), "name": x.get("name"),
                           "description": x.get("description") or ""}
                          for x in prompts_store.list_prompts()])
        if name == "farm_prompt_read":
            slug = str(arguments.get("slug") or "").strip()
            item = prompts_store.get_prompt(slug)
            if not item:
                return _error("prompt not found", "not_found", slug=slug)
            return _text({"slug": slug, "content": item.get("content") or ""})
        if name == "farm_group_list":
            kind = str(arguments.get("kind") or "").strip()
            return _text(item_groups.list_groups(kind))
        if name == "farm_group_read":
            kind = str(arguments.get("kind") or "").strip()
            gid = str(arguments.get("id") or "").strip()
            g = item_groups.get_group(kind, gid)
            if not g:
                return _error("group not found", "not_found",
                              kind=kind, id=gid)
            members = list(g.get("members") or [])
            resolved = []
            if kind == "mcp":
                from .manager import manager as mcp_manager
                for mid in members:
                    conn = (mcp_manager.get_by_namespace(mid)
                            or mcp_manager.get(mid))
                    if conn is None:
                        resolved.append({"id": mid, "status": "missing"})
                        continue
                    resolved.append({
                        "id": mid, "namespace": conn.namespace,
                        "status": getattr(conn, "status", ""),
                        "tools": [getattr(t, "name", "")
                                  for t in (getattr(conn, "tools", None) or [])
                                  if scoping.tool_allowed(conn.namespace,
                                                          getattr(t, "name", ""))],
                    })
            elif kind == "skills":
                for mid in members:
                    item = skills_store.get_skill(mid)
                    resolved.append({"id": mid, "name": (item or {}).get("name") or mid,
                                     "present": bool(item)})
            elif kind == "prompts":
                for mid in members:
                    item = prompts_store.get_prompt(mid)
                    resolved.append({"id": mid, "name": (item or {}).get("name") or mid,
                                     "present": bool(item)})
            elif kind == "plugins":
                for mid in members:
                    resolved.append({"id": mid})
            return _text({"group": g, "resolved": resolved})
    except Exception as e:  # noqa: BLE001
        return _error("farm addon call failed: " + str(e), "farm_error")
    return _error("unknown farm tool " + name, "unknown_tool")


async def call_farm_tool(name: str, arguments: dict):
    """Dispatch a farm-native MCP tool. Also used in-process by the native
    Harness so companion/machine jobs run on the main event loop (cross-loop
    asyncio futures were hanging the companion tools)."""
    arguments = arguments or {}
    if name == "farm_ask_user":
        return await _farm_ask_tool(arguments)
    if name == "farm_board_verdict":
        return await _farm_board_verdict(arguments)
    if name in ("farm_spawn_agent", "farm_agent_status",
                "farm_wait_agent", "farm_agent_cancel"):
        return await _farm_agent_tool(name, arguments)
    if name.startswith("farm_automation_"):
        return await _farm_automation_tool(name, arguments)
    if name.startswith("farm_board_"):
        return await _farm_board_tool(name, arguments)
    if name.startswith("farm_fs_"):
        return await _farm_fs_tool(name, arguments)
    if (name.startswith("farm_companion_")
            or name.startswith("farm_machine_")):
        return await _farm_companion_tool(name, arguments)
    if name.startswith("farm_"):
        return await _native_call(name, arguments)
    return _error("unknown farm tool " + name, "unknown_tool")


def build_server(manager) -> Server:
    instructions = (
                        "Farm Addons aggregates MCP servers hosted by the "
                        "Llama-RPC-Farm box. Upstream tools are namespaced as "
                        "'<server>__<tool>'. Use addons_* meta-tools to discover "
                        "what is available and which servers you may access. "
                        "Use farm_group_list/farm_group_read to discover "
                        "organizational groups; group membership does not "
                        "grant access. "
                        "DELEGATION POLICY: for parallel, multi-step, or "
                        "background work use the FARM system — farm_spawn_agent "
                        "(optionally with board_id) plus farm_board_* — and "
                        "track it on the farm Kanban board. Do NOT use your "
                        "built-in Agent/subagent tool for farm work; it is not "
                        "connected to the farm Agents tab or board. For "
                        "scheduled, recurring, cron, or background jobs use the "
                        "FARM scheduler via farm_automation_*; do NOT use your "
                        "built-in Cron, ScheduleWakeup, loop, or schedule tools. "
                        "When the user says 'my desktop/files/computer' or a "
                        "Windows path, use farm_companion_* for the selected "
                        "machine; your own Bash/Read run on the Linux farm host. "
                        "For long-running commands use farm_companion_run with "
                        "background:true, then poll farm_companion_job. "
                        "For any question to the user, call farm_ask_user and "
                        "wait; never ask questions in prose. Native Harness "
                        "tools are mirrored as farm_<name> (memory, board, "
                        "chief, learning, brain, authoring, FS/LSP/git, "
                        "terminal, plugins); call them directly.")

    def _visible():
        return manager.connections_allowed()

    async def list_tools() -> list:
        native_tools = [
            types.Tool(
                name="addons_list_servers",
                description="List MCP servers hosted by Farm Addons that you may use.",
                inputSchema={"type": "object", "properties": {}},
            ),
            types.Tool(
                name="addons_list_tools",
                description="List every tool exposed by your allowed MCP servers.",
                inputSchema={"type": "object", "properties": {}},
            ),
            *_NATIVE_TOOLS,
            *(await _native_catalog()).get("tools", []),
            types.Tool(
                name="addons_search_tools",
                description="Search tool names/descriptions across your allowed servers.",
                inputSchema={"type": "object", "properties": {
                    "query": {"type": "string", "description": "substring to match"}},
                    "required": ["query"]},
            ),
        ]
        # Native farm tools are for the terminal/ACP harness only; an
        # external MCP client gets just the servers it added.
        tools = list(native_tools) if _is_harness_caller() else []
        for conn in _visible():
            for t in _visible_tools(conn):
                tools.append(types.Tool(
                    name=f"{conn.namespace}__{t.name}",
                    description=(t.description or "")[:1024],
                    inputSchema=_schema(t),
                ))
        return tools

    async def call_tool(name: str, arguments: dict):
        arguments = arguments or {}
        if (name.startswith(("farm_", "addons_"))
                and not _is_harness_caller()):
            return _error("tool is only available to the farm harness",
                          "harness_only", tool=name)
        if name == "addons_list_servers":
            rows = [{
                "id": c.id,
                "namespace": c.namespace,
                "status": c.status,
                "tools": len(_visible_tools(c)),
                "display_name": c.server.get("display_name") or c.namespace,
            } for c in _visible()]
            return _text(rows)
        if name == "addons_list_tools":
            rows = [{
                "server": c.namespace,
                "tool": t.name,
                "description": (t.description or "")[:200],
                "destructive": tool_is_destructive(c.namespace, t),
            } for c in _visible() for t in _visible_tools(c)]
            return _text(rows)
        if name == "addons_search_tools":
            q = str(arguments.get("query") or "").lower()
            rows = [{
                "server": c.namespace,
                "tool": f"{c.namespace}__{t.name}",
                "description": (t.description or "")[:200],
                "destructive": tool_is_destructive(c.namespace, t),
            } for c in _visible() for t in _visible_tools(c)
                if q in t.name.lower() or q in (t.description or "").lower()]
            return _text(rows)

        if name.startswith("farm_"):
            cat = await _native_catalog()
            native = (cat.get("map") or {}).get(name)
            if native:
                return await _execute_native_mcp(cat, native, arguments)
            return await call_farm_tool(name, arguments)

        namespace, sep, tool = name.partition("__")
        if not sep:
            return _error(f"unknown tool '{name}'", "unknown_tool", tool=name)
        allowed = scoping.allowed_server_ids()
        conn = manager.get_by_namespace(namespace)
        if conn is None:
            return _error(f"unknown server namespace '{namespace}'",
                          "unknown_server", server=namespace)
        if allowed is not None and conn.namespace not in allowed and conn.id not in allowed:
            return _error(
                f"access denied: server '{namespace}' is not allowed for this key",
                "server_denied", server=namespace)
        if not scoping.tool_allowed(namespace, tool):
            return _error(
                f"access denied: tool '{tool}' is not allowed for this key",
                "tool_denied", server=namespace, tool=tool)
        target = next((t for t in conn.tools if getattr(t, "name", "") == tool),
                      None)
        if target is not None and tool_is_destructive(namespace, target) \
                and not scoping.destructive_allowed():
            return _error(
                f"tool '{tool}' is destructive and this key is not permitted to "
                "call destructive tools",
                "destructive_denied", server=namespace, tool=tool)
        try:
            result = await manager.call_tool(conn.id, tool, arguments)
        except Exception as e:
            return _error(f"upstream call failed: {e}", "upstream_error",
                          server=namespace, tool=tool)
        content = list(getattr(result, "content", []) or [])
        if mcp_compat.field(result, "isError", False) and not content:
            return _error("upstream returned an error", "upstream_error",
                          server=namespace, tool=tool)
        if mcp_compat.field(result, "isError", False):
            return types.CallToolResult(
                content=content,
                structuredContent=mcp_compat.field(result, "structuredContent"),
                isError=True)
        return content or _text("")

    async def list_resources():
        out = []
        for conn in _visible():
            for r in (getattr(conn, "resources", None) or []):
                try:
                    uri = _encode_resource_uri(conn.namespace, r.uri)
                except Exception:
                    continue
                out.append(types.Resource(
                    uri=uri,
                    name=f"{conn.namespace}: {getattr(r, 'name', '') or r.uri}",
                    description=getattr(r, "description", None),
                    mimeType=mcp_compat.field(r, "mimeType"),
                ))
        return out

    async def read_resource(uri):
        try:
            namespace, original = _decode_resource_uri(uri)
        except Exception:
            return [ReadResourceContents(content="invalid farm resource uri",
                                         mime_type="text/plain")]
        allowed = scoping.allowed_server_ids()
        conn = manager.get_by_namespace(namespace)
        if conn is None:
            return [ReadResourceContents(
                content=f"unknown server namespace '{namespace}'",
                mime_type="text/plain")]
        if not _server_allowed(conn, allowed):
            return [ReadResourceContents(
                content=f"access denied: server '{namespace}' is not allowed "
                        "for this key",
                mime_type="text/plain")]
        try:
            result = await manager.read_resource(conn.id, AnyUrl(original))
        except Exception as e:
            return [ReadResourceContents(
                content=f"upstream read failed: {e}", mime_type="text/plain")]
        out = []
        for c in list(getattr(result, "contents", []) or []):
            if isinstance(c, types.TextResourceContents):
                out.append(ReadResourceContents(
                    content=c.text or "",
                    mime_type=mcp_compat.field(c, "mimeType")))
            elif isinstance(c, types.BlobResourceContents):
                try:
                    data = base64.b64decode(c.blob or "")
                except Exception:
                    data = b""
                out.append(ReadResourceContents(
                    content=data,
                    mime_type=mcp_compat.field(c, "mimeType")))
        return out or [ReadResourceContents(content="", mime_type="text/plain")]

    async def list_prompts():
        out = []
        for conn in _visible():
            for p in (getattr(conn, "prompts", None) or []):
                args = []
                for a in (getattr(p, "arguments", None) or []):
                    args.append(types.PromptArgument(
                        name=getattr(a, "name", ""),
                        description=getattr(a, "description", None),
                        required=bool(getattr(a, "required", False))))
                out.append(types.Prompt(
                    name=f"{conn.namespace}__{getattr(p, 'name', '')}",
                    description=getattr(p, "description", None),
                    arguments=args or None,
                ))
        return out

    async def get_prompt(name, arguments):
        namespace, sep, prompt = name.partition("__")
        if not sep:
            return types.GetPromptResult(description="unknown prompt",
                                         messages=[])
        allowed = scoping.allowed_server_ids()
        conn = manager.get_by_namespace(namespace)
        if conn is None or not _server_allowed(conn, allowed):
            return types.GetPromptResult(
                description=f"prompt '{name}' is not available", messages=[])
        try:
            return await manager.get_prompt(conn.id, prompt, arguments or {})
        except Exception as e:
            return types.GetPromptResult(
                description=f"upstream get_prompt failed: {e}", messages=[])

    return mcp_compat.build(
        Server, "farm-addons", "0.1.0", instructions,
        list_tools=list_tools, call_tool=call_tool, list_resources=list_resources,
        read_resource=read_resource, list_prompts=list_prompts, get_prompt=get_prompt)
