"""Graph provider registry.

Mirrors the RAG provider model: the Graph tab lists installed graph
backends and opens the selected one. None are installed yet; appending
to ``_PROVIDERS`` is all a new backend needs.
"""


from farm_addons import obsidian


def _obsidian_status():
    try:
        st = obsidian.status()
        return {"installed": st["installed"], "running": st["running"],
                "detail": "running" if st["running"] else
                          ("installed" if st["installed"] else "not installed")}
    except Exception as e:
        return {"installed": False, "running": False, "detail": str(e)}


_PROVIDERS = [{
    "id": "obsidian",
    "name": "Obsidian",
    "kind": "graph",
    "description": "Obsidian vault via its Local REST API (headless desktop app).",
    "module": "farm_addons.obsidian",
    "status": _obsidian_status,
}]


def providers() -> dict:
    out = []
    for p in _PROVIDERS:
        st = p["status"]()
        out.append({"id": p["id"], "name": p["name"],
                    "kind": p.get("kind", "graph"),
                    "description": p.get("description", ""), **st})
    return {"providers": out}


def get_provider(pid: str):
    for p in _PROVIDERS:
        if p["id"] == pid:
            return p
    return None
