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
