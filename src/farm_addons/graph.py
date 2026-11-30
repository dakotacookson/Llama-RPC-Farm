"""Graph provider registry.

Mirrors the RAG provider model: the Graph tab lists installed graph
backends and opens the selected one. None are installed yet; appending
to ``_PROVIDERS`` is all a new backend needs.
"""


_PROVIDERS = []


def providers() -> dict:
    return {"providers": [
        {"id": p["id"], "name": p["name"], "kind": p.get("kind", "graph"),
         "description": p.get("description", "")}
        for p in _PROVIDERS
    ]}
