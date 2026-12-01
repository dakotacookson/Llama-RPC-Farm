"""Per-request authorization: which MCP servers the caller's key may reach."""


def allowed_server_ids():
    """Return the request's allowed server id/namespace set, or None = all.

    Reads the access-key contextvar set by the farm's auth middleware. Absent
    identity (console/loopback) or keys without an ``mcp_servers`` field are
    treated as unrestricted (legacy compatibility).
    """
    try:
        import access
        return access.mcp_allow()
    except Exception:
        return None


def _pattern_matches(pattern: str, namespace: str, tool: str) -> bool:
    pattern = str(pattern or "").strip()
    if not pattern:
        return False
    if "::" in pattern:
        srv, _, name = pattern.partition("::")
        srv_ok = srv in ("*", "", namespace)
        name_ok = name in ("*", "", tool)
        return srv_ok and name_ok
    return pattern in ("*", tool, f"{namespace}::{tool}")


def tool_allowed(namespace: str, tool: str) -> bool:
    """Per-key tool-level grant. Deny wins; no allow-list means all tools
    under an already-allowed server are permitted."""
    try:
        import access
        spec = access.mcp_tool_allow()
    except Exception:
        spec = None
    if not spec:
        return True
    deny = spec.get("deny") or set()
    if any(_pattern_matches(p, namespace, tool) for p in deny):
        return False
    allow = spec.get("allow")
    if allow is None:
        return True
    return any(_pattern_matches(p, namespace, tool) for p in allow)


def destructive_allowed() -> bool:
    """Whether the caller may invoke tools flagged destructive."""
    try:
        import access
        return bool(access.mcp_destructive_allow())
    except Exception:
        return True
