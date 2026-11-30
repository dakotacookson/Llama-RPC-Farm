"""Farm Addons — MCP server hosting (Phase 1).

Phase 1 exposes one aggregated MCP endpoint at ``/mcp`` (auth: farm access
keys) and a control surface under ``/api/addons/mcp/*``.
"""


async def startup():
    from . import asgi, manager
    await manager.manager.startup()
    await asgi.start()
    try:
        from . import obsidian_watch
        obsidian_watch.start()
    except Exception:
        pass
    try:
        from . import qdrant_logwatch
        qdrant_logwatch.start()
    except Exception:
        pass


async def shutdown():
    from . import asgi, manager
    await asgi.stop()
    await manager.manager.shutdown()
