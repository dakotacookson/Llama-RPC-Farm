"""Private custom agents (farm addon, no catalog).

Built-in team roles live as read-only Markdown in ``agents/team/``. User-created
agents are ``<slug>.md`` files under ``config/farm_addons/agents/`` with the same
frontmatter format, owned by the access key that created them. Admins may see
and edit all custom agents; normal keys only see their own. Nothing here is
catalogued or shared unless an admin creates it.
"""
from __future__ import annotations

import hashlib
import io
import os
import re
import shutil
import threading
import zipfile
from pathlib import Path

import yaml

from . import config

_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_OWNERS_LOCK = threading.RLock()


def store_dir() -> str:
    d = os.path.join(config.config_dir(), "agents")
    os.makedirs(d, exist_ok=True)
    return d


def _agent_file(slug: str) -> str:
    """Path of an agent's .md file, guaranteed to sit inside the store.

    Callers check the slug against _SLUG_RE first; this is the second guard
    (and the one static analysis can see): the resolved path must stay under
    the resolved store directory."""
    root = os.path.realpath(store_dir())
    path = os.path.realpath(os.path.join(root, str(slug) + ".md"))
    if not path.startswith(root + os.sep):
        raise ValueError("invalid agent id")
    return path


def owners_path() -> str:
    return os.path.join(config.config_dir(), "agent_owners.yaml")


def meta_path() -> str:
    return os.path.join(config.config_dir(), "agent_meta.yaml")


def _meta_load() -> dict:
    try:
        with open(meta_path(), encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _meta_save(data: dict):
    path = meta_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, sort_keys=True)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def isolation(slug: str) -> bool:
    """Whether this agent gets its own memory partition. Default: isolated."""
    with _OWNERS_LOCK:
        rec = _meta_load().get(str(slug or "")) or {}
    return bool(rec.get("isolated", True))


def prompt_sections(slug: str) -> dict:
    """Per-agent prompt-section switches. Missing means enabled."""
    with _OWNERS_LOCK:
        rec = _meta_load().get(str(slug or "")) or {}
    val = rec.get("prompt_sections")
    return val if isinstance(val, dict) else {}


CAPABILITIES = ("board", "kanban", "automations", "subagents",
                "memory", "terminal", "mcp", "code", "docs",
                "skills", "machines")

# Off for a sub-agent unless its own agent file (`capabilities:` in the
# frontmatter), one of its groups, or its Tool access toggle turns it on.
# The main chat keeps these tools; the switch only covers sub-agents.
OPT_IN_CAPABILITIES = ("kanban",)


def default_capabilities() -> dict:
    return {k: k not in OPT_IN_CAPABILITIES for k in CAPABILITIES}


def file_capabilities(meta) -> dict:
    """`capabilities:` from an agent file's frontmatter: a list (or comma
    string) of names to turn on, or a name: true/false map."""
    raw = (meta or {}).get("capabilities") if isinstance(meta, dict) else None
    if isinstance(raw, str):
        raw = [x for x in re.split(r"[,\s\[\]]+", raw) if x]
    out = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            k = str(k).strip()
            if k in CAPABILITIES:
                out[k] = (str(v).strip().lower() in ("1", "true", "yes", "on", "allow")
                          if isinstance(v, str) else bool(v))
    elif isinstance(raw, (list, tuple)):
        for k in raw:
            k = str(k).strip()
            if k in CAPABILITIES:
                out[k] = True
    return out


def file_capabilities_for(slug: str) -> dict:
    """The capabilities an agent's own file grants: custom store file first,
    then the built-in team role file."""
    slug = str(slug or "").strip()
    if not _SLUG_RE.match(slug):
        return {}
    root = os.path.realpath(store_dir())
    path = os.path.realpath(os.path.join(root, slug + ".md"))
    # Belt and braces next to the slug check: never read outside the store.
    if path.startswith(root + os.sep):
        try:
            with open(path, encoding="utf-8") as f:
                return file_capabilities(_frontmatter(f.read())[0])
        except OSError:
            pass
    try:
        import assistant_team
        prof = assistant_team.team_profile(slug) or {}
        return dict(prof.get("file_capabilities") or {})
    except Exception:  # noqa: BLE001
        return {}

STYLES = ("general", "engineering", "roleplay", "research", "writing",
          "review")


CAPABILITY_TOOLS = {
    "docs": ["docs_list", "docs_search", "docs_read"],
    "board": ["board_post", "board_read"],
    "kanban": ["contract_set", "software_team", "board_*", "chief_*",
               "learning_*", "brain_*"],
    "automations": ["automation_*", "ask_decision", "prompt_create",
                    "prompt_update", "prompt_delete", "prompt_import",
                    "agent_create", "agent_update", "agent_delete",
                    "agent_import", "search_sessions"],
    "subagents": ["spawn_agents", "wait_agents", "cancel_agent"],
    "memory": ["search_memory", "save_memory", "save_note", "index_codebase"],
    "terminal": ["run_terminal"],
    "mcp": ["mcp__*"],
    "code": ["read", "list_dir", "glob", "grep", "write", "edit", "patch",
             "code_*", "lsp_*", "git_*", "worktree_*", "plugin_*"],
    "skills": ["skill", "skill_list", "skill_create", "skill_update",
               "skill_delete", "skill_import", "skill_curate"],
    "machines": ["machine_list", "machine_select"],
}


def style(slug: str) -> str:
    with _OWNERS_LOCK:
        rec = _meta_load().get(str(slug or "")) or {}
    return str(rec.get("style") or "").strip().lower()


def set_style(slug: str, value: str) -> str:
    slug = str(slug or "").strip()
    if not _SLUG_RE.match(slug):
        raise ValueError("invalid agent id")
    val = str(value or "").strip().lower()
    if val and val not in STYLES:
        raise ValueError("unknown style")
    with _OWNERS_LOCK:
        data = _meta_load()
        rec = data.get(slug) if isinstance(data.get(slug), dict) else {}
        if val:
            rec["style"] = val
        else:
            rec.pop("style", None)
        data[slug] = rec
        _meta_save(data)
    return val


def capabilities(slug: str) -> dict:
    with _OWNERS_LOCK:
        rec = _meta_load().get(str(slug or "")) or {}
    val = rec.get("capabilities")
    return val if isinstance(val, dict) else {}


def set_capabilities(slug: str, values: dict) -> dict:
    slug = str(slug or "").strip()
    if not _SLUG_RE.match(slug):
        raise ValueError("invalid agent id")
    clean = {str(k): bool(v) for k, v in (values or {}).items()
             if str(k).strip()}
    with _OWNERS_LOCK:
        data = _meta_load()
        rec = data.get(slug) if isinstance(data.get(slug), dict) else {}
        rec["capabilities"] = clean
        data[slug] = rec
        _meta_save(data)
    return clean


def deleted_defaults() -> set:
    with _OWNERS_LOCK:
        rec = _meta_load().get("_defaults") or {}
    vals = rec.get("deleted") if isinstance(rec, dict) else []
    return {str(x) for x in (vals or [])}


def set_default_deleted(slug: str, deleted: bool = True) -> bool:
    slug = str(slug or "").strip()
    if not slug:
        raise ValueError("invalid agent id")
    with _OWNERS_LOCK:
        data = _meta_load()
        rec = data.get("_defaults") if isinstance(data.get("_defaults"), dict) else {}
        vals = {str(x) for x in (rec.get("deleted") or []) if str(x).strip()}
        if deleted:
            vals.add(slug)
        else:
            vals.discard(slug)
        rec["deleted"] = sorted(vals)
        data["_defaults"] = rec
        _meta_save(data)
    return bool(deleted)


def set_prompt_sections(slug: str, values: dict) -> dict:
    slug = str(slug or "").strip()
    if not _SLUG_RE.match(slug):
        raise ValueError("invalid agent id")
    clean = {str(k): bool(v) for k, v in (values or {}).items()
             if str(k).strip()}
    with _OWNERS_LOCK:
        data = _meta_load()
        rec = data.get(slug) if isinstance(data.get(slug), dict) else {}
        rec["prompt_sections"] = clean
        data[slug] = rec
        _meta_save(data)
    return clean


def set_isolation(slug: str, isolated: bool) -> bool:
    slug = str(slug or "").strip()
    if not _SLUG_RE.match(slug):
        raise ValueError("invalid agent id")
    with _OWNERS_LOCK:
        data = _meta_load()
        rec = data.get(slug) if isinstance(data.get(slug), dict) else {}
        rec["isolated"] = bool(isolated)
        data[slug] = rec
        _meta_save(data)
    return bool(isolated)


def _builtin_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "agents" / "team"


def builtin_slugs() -> set:
    try:
        return {p.stem for p in _builtin_dir().glob("*.md")
                if p.stem.lower() != "readme"}
    except OSError:
        return set()


def is_builtin(slug: str) -> bool:
    return str(slug or "") in builtin_slugs()


def owner_id(token: str) -> str:
    return hashlib.sha256(("agents:" + (token or "")).encode("utf-8")).hexdigest()[:16]


def _owners_load() -> dict:
    try:
        with open(owners_path(), encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _owners_save(data: dict):
    path = owners_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, sort_keys=True)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def owner_of(slug: str):
    with _OWNERS_LOCK:
        return _owners_load().get(str(slug or "")) or None


def set_owner(slug: str, token: str, name: str = ""):
    with _OWNERS_LOCK:
        data = _owners_load()
        data[str(slug)] = {"owner": owner_id(token),
                           "name": (name or "key")[:80]}
        _owners_save(data)


def clear_owner(slug: str):
    with _OWNERS_LOCK:
        data = _owners_load()
        if data.pop(str(slug), None) is not None:
            _owners_save(data)


def installed_slugs() -> set:
    d = store_dir()
    try:
        return {os.path.splitext(n)[0] for n in os.listdir(d)
                if n.endswith(".md") and os.path.isfile(os.path.join(d, n))}
    except OSError:
        return set()


def owned_slugs(oid: str) -> set:
    owners = _owners_load()
    return {s for s in installed_slugs()
            if (owners.get(s) or {}).get("owner") == oid}


def _frontmatter(text: str):
    raw = str(text or "").lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    if not raw.startswith("---"):
        return {}, raw
    parts = raw.split("---", 2)
    if len(parts) < 3:
        return {}, raw
    try:
        meta = yaml.safe_load(parts[1]) or {}
        if not isinstance(meta, dict):
            meta = {}
    except Exception:
        meta = {}
    return meta, parts[2].lstrip("\n")


def _slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")
    return s[:64]


def _title(slug: str, body: str) -> str:
    for line in (body or "").splitlines():
        if line.startswith("# "):
            return line[2:].split("—", 1)[0].strip() or slug
    return slug.replace("-", " ").title()


def _permissions(meta: dict) -> list:
    raw = meta.get("permission") or {}
    if not isinstance(raw, dict):
        return []
    out = []
    for action, effect in raw.items():
        effect = str(effect or "").lower()
        if effect in ("allow", "deny"):
            act = "shell" if str(action) in ("bash", "shell") else str(action)
            out.append({"action": act, "resource": "*", "effect": effect})
    return out


def memory_for(slug: str, isolated: bool = True) -> dict:
    """Deterministic memory partition derived from the agent id.

    Never read scope/collection/folder names from frontmatter: an AI-written
    agent profile must not be able to point at another agent's memory.
    """
    slug = str(slug or "").strip()
    if not isolated:
        return {
            "mode": "shared",
            "scope": "",
            "collection": "",
            "obsidian_folder": "",
            "read": ["private:*", "org:*", "team:*", "board:*", "run:*"],
            "write": ["org"],
        }
    scope = "agent:" + slug
    return {
        "mode": "isolated",
        "scope": scope,
        "collection": "agent-" + slug,
        "obsidian_folder": "Agents/" + slug,
        "read": [scope, "org:*", "team:*"],
        "write": [scope],
    }


def ensure_memory(slug: str) -> None:
    """Create the agent's Obsidian folder. Brain/Qdrant partitions are lazy."""
    slug = str(slug or "").strip()
    if not slug:
        return
    try:
        from . import obsidian
        vault = str(obsidian.settings().get("vault_dir") or "").strip()
        if vault and os.path.isdir(vault):
            base = os.path.realpath(os.path.join(vault, "Agents"))
            path = os.path.realpath(os.path.join(base, slug))
            if path.startswith(base + os.sep):
                os.makedirs(path, exist_ok=True)
    except Exception:
        pass


def _profile(slug: str, text: str) -> dict:
    meta, body = _frontmatter(text)
    return {
        "id": slug,
        "name": str(meta.get("name") or _title(slug, body)),
        "mode": "subagent",
        "description": str(meta.get("description") or ""),
        "style": str(meta.get("style") or "").strip().lower(),
        "system": body.strip(),
        "model": "" if str(meta.get("model") or "").lower() in (
            "", "inherit") else str(meta.get("model") or ""),
        "permissions": _permissions(meta),
        "file_capabilities": file_capabilities(meta),
        "memory": memory_for(slug, isolation(slug)),
        "custom": True,
    }


def list_agents(token: str = "", admin: bool = False) -> list:
    oid = owner_id(token) if token else ""
    owners = _owners_load()
    out = []
    for slug in sorted(installed_slugs()):
        own = owners.get(slug) or {}
        if not admin and (not own or own.get("owner") != oid):
            continue
        try:
            text = Path(os.path.join(store_dir(), slug + ".md")).read_text(
                encoding="utf-8")
        except OSError:
            continue
        p = _profile(slug, text)
        p["style"] = style(slug) or p.get("style") or ""
        p["owner_name"] = own.get("name") or ""
        p["isolated"] = isolation(slug)
        out.append(p)
    return out


def get_agent(slug: str, token: str = "", admin: bool = False):
    slug = str(slug or "")
    for p in list_agents(token, admin):
        if p["id"] == slug:
            return p
    return None


def validate(text: str):
    meta, body = _frontmatter(text)
    errors = []
    if not str(meta.get("description") or "").strip():
        errors.append("description is required")
    if not body.strip():
        errors.append("prompt body is required")
    return errors


def _write_agent(slug: str, text: str, guard=None, allow_builtin=False):
    if not _SLUG_RE.match(slug or ""):
        raise ValueError("invalid agent id")
    if is_builtin(slug) and not allow_builtin:
        raise ValueError("built-in agent is read-only")
    errors = validate(text)
    if errors:
        raise ValueError("; ".join(errors))
    if guard:
        err = guard(slug)
        if err:
            raise ValueError(err)
    path = _agent_file(slug)
    tmp = path + f".tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    ensure_memory(slug)
    return slug


def _dump(meta: dict, body: str) -> str:
    head = yaml.safe_dump(meta, sort_keys=False, allow_unicode=True).strip()
    return "---\n" + head + "\n---\n\n" + (body or "").strip() + "\n"


def create_agent(name: str, description: str, body: str, *, model: str = "",
                 edit: str = "ask", terminal: str = "ask", guard=None):
    slug = _slug(name)
    if not _NAME_RE.match(slug):
        raise ValueError("name must produce a valid id")
    desc = str(description or "").strip()
    if not desc:
        raise ValueError("description is required")
    if not str(body or "").strip():
        raise ValueError("prompt body is required")
    edit = str(edit or "ask").lower()
    terminal = str(terminal or "ask").lower()
    if edit not in ("allow", "deny", "ask"):
        raise ValueError("edit must be allow, deny or ask")
    if terminal not in ("allow", "deny", "ask"):
        raise ValueError("terminal must be allow, deny or ask")
    meta = {
        "description": desc,
        "mode": "subagent",
        "model": str(model or "inherit"),
        "permission": {"edit": edit, "bash": terminal},
    }
    text = _dump(meta, f"# {name}\n\n{body}")
    return _write_agent(slug, text, guard=guard)


def save_agent(slug: str, content: str, guard=None, allow_builtin=False):
    return _write_agent(str(slug or ""), str(content or ""), guard=guard,
                        allow_builtin=allow_builtin)


def update_agent(slug: str, *, name: str | None = None,
                 description: str | None = None, body: str | None = None,
                 edit: str | None = None, terminal: str | None = None,
                 isolated: bool | None = None, guard=None,
                 allow_builtin: bool = False, base: dict | None = None) -> bool:
    slug = str(slug or "").strip()
    if not _SLUG_RE.match(slug) or (is_builtin(slug) and not allow_builtin):
        raise ValueError("invalid or read-only agent id")
    path = _agent_file(slug)
    try:
        text = Path(path).read_text(encoding="utf-8")
        meta, old_body = _frontmatter(text)
    except OSError:
        if base is None:
            raise ValueError("agent not found")
        meta = {
            "name": base.get("name") or slug,
            "description": base.get("description") or "",
            "mode": base.get("mode") or "subagent",
            "model": base.get("model") or "inherit",
            "permission": {
                "edit": "deny" if any(x.get("action") == "edit" and x.get("effect") == "deny" for x in (base.get("permissions") or [])) else "allow",
                "bash": "deny" if any(x.get("action") == "shell" and x.get("effect") == "deny" for x in (base.get("permissions") or [])) else "allow",
            },
        }
        old_body = str(base.get("system") or "")
    if name is not None:
        meta["name"] = str(name).strip()[:120]
    if description is not None:
        meta["description"] = str(description).strip()[:2000]
    if edit is not None:
        perm = meta.get("permission") if isinstance(meta.get("permission"), dict) else {}
        perm["edit"] = str(edit).lower()
        meta["permission"] = perm
    if terminal is not None:
        perm = meta.get("permission") if isinstance(meta.get("permission"), dict) else {}
        perm["bash"] = str(terminal).lower()
        meta["permission"] = perm
    new_body = old_body if body is None else str(body)
    errors = validate(_dump(meta, new_body))
    if errors:
        raise ValueError("; ".join(errors))
    _write_agent(slug, _dump(meta, new_body), guard=guard,
                 allow_builtin=allow_builtin)
    set_default_deleted(slug, False)
    if isolated is not None:
        set_isolation(slug, bool(isolated))
    return True


def delete_agent(slug: str, allow_builtin: bool = False) -> bool:
    slug = str(slug or "")
    if is_builtin(slug) and not allow_builtin:
        return False
    if not _SLUG_RE.match(slug):
        return False
    path = _agent_file(slug)
    if not os.path.isfile(path):
        if allow_builtin:
            set_default_deleted(slug, True)
            return True
        return False
    os.remove(path)
    clear_owner(slug)
    if allow_builtin:
        set_default_deleted(slug, True)
    return True


def _safe_extract(zf: zipfile.ZipFile, dest: str):
    for name in zf.namelist():
        clean = name.replace("\\", "/").lstrip("/")
        if not clean or clean.startswith("../") or "/../" in clean:
            continue
        target = os.path.realpath(os.path.join(dest, clean))
        if not target.startswith(os.path.realpath(dest) + os.sep):
            continue
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with zf.open(name) as src, open(target, "wb") as dst:
            shutil.copyfileobj(src, dst)


def install_zip_bytes(data: bytes, guard=None):
    installed, errors = [], []
    with __import__("tempfile").TemporaryDirectory() as tmp:
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                _safe_extract(zf, tmp)
        except Exception as e:
            return [], [f"invalid zip: {e}"]
        for root, _dirs, files in os.walk(tmp):
            for fn in files:
                if not fn.lower().endswith(".md") or fn.lower() == "readme.md":
                    continue
                path = os.path.join(root, fn)
                try:
                    text = Path(path).read_text(encoding="utf-8")
                    errors.extend(validate(text))
                    if validate(text):
                        continue
                    meta, body = _frontmatter(text)
                    slug = _slug(meta.get("name") or Path(fn).stem)
                    if not _SLUG_RE.match(slug):
                        errors.append(f"{fn}: invalid agent id")
                        continue
                    if is_builtin(slug):
                        errors.append(f"{slug}: built-in agent is read-only")
                        continue
                    if guard:
                        err = guard(slug)
                        if err:
                            errors.append(f"{slug}: {err}")
                            continue
                    if not body.strip():
                        continue
                    _write_agent(slug, text, guard=None)
                    installed.append(slug)
                except Exception as e:
                    errors.append(f"{fn}: {e}")
    return installed, errors
