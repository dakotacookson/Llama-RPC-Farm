"""Per-person memory spaces: nothing is shared between people.

Every person has their own memory everywhere:

- brain: <brain root>/<owner>/ (memory_brain, keyed by the owner id)
- Qdrant: their assistant collection, their agents' collections and the code
  collection they indexed
- Obsidian: <vault>/People/<person>/ (notes, diary, research, the brain's
  Memory mirror and Agents/<agent>/)

The owner id is the brain's key: a hash of the caller's access key, so it also
works where there is no request (background jobs only carry the owner).
An admin whose Unrestricted chip is on may browse everyone's memory on the
management pages; their own chats still recall only their own memory.
"""
from __future__ import annotations

import hashlib
import os
import re
import time

import access

_SAFE = re.compile(r"[^A-Za-z0-9_-]+")
PEOPLE_DIR = "People"
_PERSON_TTL = 60.0
_PERSON_CACHE: dict = {}


def safe(value, fallback="user") -> str:
    return _SAFE.sub("-", str(value or "")).strip("-_")[:100] or fallback


def _request_token(request) -> str:
    try:
        return (access.request_key(request)
                or access.request_token_from_scope(request.scope) or "").strip()
    except Exception:
        return ""


def owner_for_token(tok: str) -> str:
    tok = str(tok or "").strip()
    if not tok:
        return "console"
    return hashlib.sha256(("assistant:" + tok).encode()).hexdigest()[:16]


def owner_for_request(request) -> str:
    """The brain owner id of this caller ("console" without a key)."""
    return owner_for_token(_request_token(request))


def _login_for_token(tok: str) -> str:
    try:
        import secrets_vault
        for login in secrets_vault.list_web_logins():
            if ((secrets_vault.get_web_login(login) or {}).get("key") or "") == tok:
                return str(login)
    except Exception:
        pass
    return ""


def person_for_owner(owner: str) -> str:
    """The person an owner id belongs to: the login bound to the key, else the
    key's person name (access._person_for_key, unique per person). Falls back
    to the owner id itself, so an unknown owner still gets a space of its own."""
    owner = str(owner or "").strip()
    if not owner or owner == "console":
        return "console"
    now = time.monotonic()
    hit = _PERSON_CACHE.get(owner)
    if hit and hit[0] > now:
        return hit[1]
    person = ""
    try:
        for tok, ent in access.access_keys().items():
            if owner_for_token(tok) == owner:
                person = (_login_for_token(tok)
                          or access._person_for_key(
                              tok, str((ent or {}).get("name") or "")))
                break
    except Exception:
        person = ""
    person = person or owner
    _PERSON_CACHE[owner] = (now + _PERSON_TTL, person)
    return person


def sees_everything(request=None) -> bool:
    """Management view of everyone's memory: the local console (no key) or an
    admin with the Unrestricted chip on."""
    if request is not None and not _request_token(request):
        return True
    try:
        return bool(access.admin_sees_everything())
    except Exception:
        return False


# ---------------------------------------------------------------- Obsidian

def vault_root() -> str:
    try:
        from farm_addons import obsidian
        value = str(obsidian.settings().get("vault_dir") or "").strip()
    except Exception:
        value = ""
    return value if value and os.path.isdir(value) else ""


def vault_space(owner: str, create: bool = True) -> str:
    """<vault>/People/<person>/ for this owner; "" when there is no vault."""
    root = vault_root()
    if not root:
        return ""
    path = os.path.join(root, PEOPLE_DIR, safe(person_for_owner(owner)))
    if create:
        try:
            os.makedirs(path, exist_ok=True)
        except OSError:
            return ""
    return path


def vault_view(request) -> tuple[str, str]:
    """(root, prefix) a request may browse: the whole vault for the management
    view, else the caller's own space. prefix is the space's path relative to
    the vault ("" for the whole vault)."""
    root = vault_root()
    if not root:
        return "", ""
    if sees_everything(request):
        return root, ""
    space = vault_space(owner_for_request(request))
    if not space:
        return "", ""
    return space, os.path.relpath(space, root).replace(os.sep, "/")


def vault_path_visible(request, rel: str) -> bool:
    """Whether a vault-relative path is inside what this request may see."""
    if sees_everything(request):
        return True
    root = vault_root()
    space = vault_space(owner_for_request(request), create=False)
    if not root or not space:
        return False
    space = os.path.realpath(space)
    target = os.path.realpath(os.path.join(root, str(rel or "")))
    return target == space or target.startswith(space + os.sep)


def vault_prefix(request):
    """None for the management view, else the caller's space path relative to
    the vault ("People/<person>"), for filtering vault-relative paths."""
    if sees_everything(request):
        return None
    root = vault_root()
    space = vault_space(owner_for_request(request), create=False)
    if not root or not space:
        return ""
    return os.path.relpath(space, root).replace(os.sep, "/")


# ---------------------------------------------------------------- Qdrant

def agent_collection(owner: str, slug: str) -> str:
    return (safe(person_for_owner(owner)) + "-agent-" + safe(slug, "agent"))[:128]


def personal_agent_memory(mem: dict, owner: str) -> dict:
    """An agent's memory profile bound to this person: its collection is the
    person's own copy, its Obsidian folder sits inside the person's space."""
    mem = dict(mem or {})
    slug = str(mem.get("scope") or "")
    slug = slug[len("agent:"):] if slug.startswith("agent:") else ""
    if mem.get("collection") and slug:
        mem["collection"] = agent_collection(owner, slug)
    return mem


def owned_collections(request) -> set:
    """Every Qdrant collection that belongs to this caller."""
    owner = owner_for_request(request)
    out = set()
    try:
        from routes.assistant import _user_collection
        out.add(_user_collection(request))
    except Exception:
        pass
    try:
        from farm_addons import memory_code
        coll = str(memory_code.active(owner).get("collection") or "")
        if coll:
            out.add(coll)
    except Exception:
        pass
    try:
        from farm_addons import agents
        for slug in agents.builtin_slugs() | agents.installed_slugs():
            out.add(agent_collection(owner, slug))
    except Exception:
        pass
    return out


def collection_allow(request):
    """None (all) for the management view, else this caller's collections."""
    if sees_everything(request):
        return None
    return owned_collections(request)


def owns_collection(request, name: str) -> bool:
    """Chats and tools: only the caller's own collections, admin or not."""
    name = str(name or "").strip()
    return bool(name) and name in owned_collections(request)
