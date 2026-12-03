"""Known service recipes for addon dependencies.

The registry declares env vars and packages, but not external services. This
module encodes common backends so the hub can auto-attach the right service
when a server's env schema/name indicates it, and the UI can offer them as
one-click presets. Anything not covered can still be added as a custom Docker
service in the UI.
"""
import copy


def _dep(**kw):
    base = {
        "kind": "docker",
        "host_port": None,
        "env": {},
        "volumes": [],
        "auto_start": True,
    }
    base.update(kw)
    return base


RECIPES = {
    "searxng": {
        "label": "SearXNG (metasearch)",
        "match_env": ["SEARXNG_URL", "SEARXNG_URLS"],
        "match_names": ["searxng"],
        "dep": _dep(
            id="searxng", image="searxng/searxng:latest",
            container_port=8080,
            healthcheck={"path": "/search?q=test&format=json",
                         "expect": "results"},
            wires=[{"env": "SEARXNG_URL",
                    "value": "http://127.0.0.1:{host_port}"}],
        ),
    },
    "qdrant": {
        "label": "Qdrant (vector DB)",
        "match_env": ["QDRANT_URL", "QDRANT_HOST"],
        "match_names": ["qdrant"],
        "dep": _dep(
            id="qdrant", image="qdrant/qdrant:latest",
            container_port=6333,
            healthcheck={"path": "/collections", "expect": "result"},
            wires=[{"env": "QDRANT_URL",
                    "value": "http://127.0.0.1:{host_port}"}],
        ),
    },
    "ollama": {
        "label": "Ollama (local LLM)",
        "match_env": ["OLLAMA_URL", "OLLAMA_HOST", "OLLAMA_BASE_URL"],
        "match_names": ["ollama"],
        "dep": _dep(
            id="ollama", image="ollama/ollama:latest",
            container_port=11434,
            healthcheck={"path": "/api/tags", "expect": "models"},
            wires=[{"env": "OLLAMA_HOST",
                    "value": "http://127.0.0.1:{host_port}"}],
        ),
    },
    "redis": {
        "label": "Redis (cache/queue) — set URL env manually",
        "match_env": ["REDIS_URL"],
        "match_names": ["redis"],
        "dep": _dep(id="redis", image="redis:7-alpine", container_port=6379,
                    healthcheck={"path": "", "expect": ""}, wires=[]),
    },
    "postgres": {
        "label": "PostgreSQL — set connection URL env manually",
        "match_env": ["POSTGRES_URL", "DATABASE_URL", "POSTGRES_CONNECTION_STRING"],
        "match_names": ["postgres", "postgresql"],
        "dep": _dep(id="postgres", image="postgres:16-alpine",
                    container_port=5432,
                    env={"POSTGRES_PASSWORD": "postgres"},
                    healthcheck={"path": "", "expect": ""}, wires=[]),
    },
    "mongo": {
        "label": "MongoDB — set connection URL env manually",
        "match_env": ["MONGODB_URL", "MONGO_URL", "MONGODB_URI"],
        "match_names": ["mongo", "mongodb"],
        "dep": _dep(id="mongo", image="mongo:7", container_port=27017,
                    healthcheck={"path": "", "expect": ""}, wires=[]),
    },
}


def all_recipes() -> list:
    return [{"id": k, "label": v["label"], "dep": v["dep"],
             "match_env": v["match_env"]}
            for k, v in RECIPES.items()]


def _env_names(server: dict) -> set:
    names = set()
    for sc in (server.get("env_schema") or []):
        if isinstance(sc, dict) and sc.get("name"):
            names.add(str(sc["name"]).upper())
    for k in (server.get("env_enc") or {}):
        names.add(str(k).upper())
    return names


def matching(server: dict) -> list:
    """Return dependency specs for recipes indicated by this server."""
    env = _env_names(server)
    hay = " ".join(str(server.get(k) or "") for k in
                   ("registry_name", "namespace", "display_name",
                    "command")).lower()
    hay += " " + " ".join(str(a).lower() for a in (server.get("args") or []))
    out = []
    for key, rec in RECIPES.items():
        if any(e.upper() in env for e in rec["match_env"]) or \
                any(n in hay for n in rec["match_names"]):
            out.append(copy.deepcopy(rec["dep"]))
    return out
