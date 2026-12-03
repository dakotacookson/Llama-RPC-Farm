"""RAG vector-store provider registry.

The RAG addon is provider-agnostic: the UI lists available vector stores
and opens the one you pick. Qdrant is the only provider today; adding
another means appending an entry here (with its own status hook) and a
matching panel id in the UI.
"""
from farm_addons import qdrant


def _qdrant_status() -> dict:
    try:
        s = qdrant.status()
        return {"available": s["docker"]["available"],
                "installed": s["container"]["exists"],
                "running": s["container"]["running"],
                "detail": s["container"]["status"]}
    except Exception as e:
        return {"available": False, "installed": False, "running": False,
                "detail": str(e)}


_PROVIDERS = [
    {
        "id": "qdrant",
        "name": "Qdrant",
        "kind": "vector",
        "description": "Docker-managed Qdrant vector database with "
                       "collection-scoped API keys.",
        "module": "farm_addons.qdrant",
        "status": _qdrant_status,
    },
]


def providers() -> dict:
    out = []
    for p in _PROVIDERS:
        st = p["status"]()
        out.append({"id": p["id"], "name": p["name"], "kind": p["kind"],
                    "description": p["description"],
                    "installed": bool(st.get("installed")), **st})
    return {"providers": out}


def get_provider(pid: str):
    for p in _PROVIDERS:
        if p["id"] == pid:
            return p
    return None
