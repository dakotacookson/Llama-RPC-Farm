"""Developer software-team registry loaded from ``agents/team/*.md``.

These files are plain opencode-style agent files (frontmatter + prompt body).
The Harness uses them as runtime sub-agent profiles when the caller is the
project developer/control identity. No code is generated from the files; the
prompt body becomes the role system prompt and ``model`` (optional) is the
role's preferred model (empty/``inherit`` = use the chat model).
"""
from __future__ import annotations

import os
from pathlib import Path

ALIASES = {
    "project_manager": "project-manager",
    "pm": "project-manager",
    "project-manager": "project-manager",
    "software_engineer": "developer",
    "engineer": "developer",
    "software-engineer": "developer",
    "developer": "developer",
    "tester": "qe",
    "qe": "qe",
    "quality": "qe",
    "quality-engineer": "qe",
    "quality_engineer": "qe",
    "qa": "qe",
    "qa_engineer": "qe",
    "qa-engineer": "qe",
    "security": "secops",
    "security_expert": "secops",
    "security-expert": "secops",
    "security-reviewer": "secops",
    "secops": "secops",
    "sec-ops": "secops",
    "security_ops": "secops",
    "devops": "devops",
    "dev-ops": "devops",
    "dev_ops": "devops",
    "devops-release": "devops",
    "docs": "docs-site-writer",
    "writer": "docs-site-writer",
    "document-writer": "docs-site-writer",
    "document_writer": "docs-site-writer",
    "docs-site-writer": "docs-site-writer",
    "webdesigner": "web-designer",
    "web_designer": "web-designer",
    "web-designer": "web-designer",
    "reviewer": "code-reviewer",
    "code_reviewer": "code-reviewer",
    "code-reviewer": "code-reviewer",
}

PIPELINE = ["project-manager", "developer", "qe", "secops",
            "project-manager"]

_CACHE = {"key": None, "profiles": []}


def _team_dir() -> Path:
    env = str(os.environ.get("FARM_AGENT_TEAM_DIR") or "").strip()
    if env:
        return Path(env)
    return Path(__file__).resolve().parent.parent / "agents" / "team"


def _clean(v) -> str:
    s = str(v or "").strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ('"', "'"):
        s = s[1:-1]
    return s


def _parse(text: str) -> tuple[dict, str]:
    meta: dict = {}
    body = text
    if not text.startswith("---"):
        return meta, body.strip()
    lines = text.splitlines()
    end = -1
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end = i
            break
    if end < 0:
        return meta, body.strip()
    body = "\n".join(lines[end + 1:]).strip()
    current = ""
    for raw in lines[1:end]:
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        indented = raw[:1].isspace()
        if ":" not in raw:
            continue
        key, val = raw.strip().split(":", 1)
        key, val = key.strip(), _clean(val)
        if indented and current == "permission":
            meta.setdefault("permission", {})[key] = val
            continue
        if indented and current == "capabilities":
            if isinstance(meta.get("capabilities"), dict):
                meta["capabilities"][key] = val
            continue
        current = key
        if key == "permission" and not val:
            meta[key] = {}
        elif key == "capabilities":
            # `capabilities: [kanban, board]` or an indented name: true map
            meta[key] = val if val else {}
        elif key in ("description", "model", "mode", "temperature"):
            meta[key] = val
    return meta, body


def _title(body: str, fallback: str) -> str:
    for line in body.splitlines():
        if line.startswith("# "):
            title = line[2:].split("—", 1)[0].strip()
            if title:
                return title
    return fallback.replace("-", " ").replace("_", " ").title()


def _permissions(meta: dict) -> list:
    raw = meta.get("permission") or {}
    if not isinstance(raw, dict):
        return []
    rules = []
    for action, effect in raw.items():
        e = str(effect or "").strip().lower()
        if e not in ("allow", "deny"):
            continue
        act = "shell" if str(action) in ("bash", "shell") else str(action)
        rules.append({"action": act, "resource": "*", "effect": e})
    return rules


def _file_caps(meta: dict) -> dict:
    try:
        from farm_addons import agents
        return agents.file_capabilities(meta)
    except Exception:  # noqa: BLE001
        return {}


def _key() -> tuple:
    d = _team_dir()
    try:
        files = sorted(d.glob("*.md"))
        return tuple((str(p), p.stat().st_mtime_ns) for p in files)
    except OSError:
        return ()


def team_profiles() -> list:
    key = _key()
    if key == _CACHE["key"]:
        return list(_CACHE["profiles"])
    out = []
    for path, _mtime in key:
        try:
            text = Path(path).read_text(encoding="utf-8")
        except OSError:
            continue
        meta, body = _parse(text)
        if not body or not meta.get("mode"):
            continue
        pid = Path(path).stem
        out.append({
            "id": pid,
            "name": _title(body, pid),
            "mode": "subagent",
            "description": str(meta.get("description") or ""),
            "system": body,
            "model": "" if str(meta.get("model") or "").lower() in (
                "", "inherit") else str(meta.get("model") or ""),
            "permissions": _permissions(meta),
            "file_capabilities": _file_caps(meta),
            "team": True,
        })
    out.sort(key=lambda p: p["id"])
    _CACHE.update(key=key, profiles=out)
    return list(out)


def team_profile(agent_id: str):
    aid = str(agent_id or "").strip()
    if not aid:
        return None
    aid = ALIASES.get(aid, ALIASES.get(aid.lower(), aid))
    for p in team_profiles():
        if p["id"] == aid:
            return dict(p)
    return None


def pipeline_roles() -> list:
    return [r for r in (team_profile(x) for x in PIPELINE) if r]


def tool_description() -> str:
    names = ", ".join(f"{p['id']} ({p['name']})" for p in pipeline_roles())
    return ("Developer-only software team pipeline. Creates a staged board: "
            "project manager plan/acceptance -> software engineer -> tester -> "
            "security reviewer -> project manager acceptance, then starts the "
            "first stage. Roles: " + (names or "none loaded"))
