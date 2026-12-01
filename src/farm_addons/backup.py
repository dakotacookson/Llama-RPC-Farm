"""Per-user backup/restore of Farm Addons state.

A backup bundle is scoped to the calling access key:

- ``skills.zip`` — the skills that key is allowed to see (admin: all)
- ``memory/<collection>.jsonl`` — points from Qdrant collections it may use
  (admin: every collection)
- ``manifest.json`` — what is inside, who it belongs to, counts
- ``addons.yaml`` — admin only (MCP/skill/rag config; stored secrets stay
  Fernet-encrypted)

Restore is deliberately conservative: skills are imported under the caller's
ownership (guarded like a normal upload) and memory points are only re-upserted
when ``restore_memory`` is explicitly requested.
"""
import datetime
import io
import json
import zipfile

import access
from . import builtin_skills, config, qdrant, skills

_SCROLL_LIMIT = 1000
_MAX_POINTS_PER_COLLECTION = 50000


def _actor(request):
    tok = (access.request_key(request)
           or access.request_token_from_scope(request.scope) or "")
    rec = access.key_record(tok) if tok else None
    admin = bool(rec and rec.get("admin")) or (
        not tok and (access.first_run() or access.is_admin(None)))
    return tok, rec, admin


def _allowed_skills(token, rec, admin):
    if admin or not rec:
        return None
    return skills.scope_for_record(rec, token)


def _allowed_collections(request, admin):
    if admin:
        return None
    return access.request_qdrant_allow(request)


def _scroll_points(name: str) -> list:
    points, offset = [], None
    while len(points) < _MAX_POINTS_PER_COLLECTION:
        body = {"limit": _SCROLL_LIMIT, "with_payload": True,
                "with_vector": True}
        if offset is not None:
            body["offset"] = offset
        status, data = qdrant.request(
            "POST", f"/collections/{name}/points/scroll", body)
        if status != 200 or not isinstance(data, dict):
            break
        result = data.get("result") or {}
        batch = result.get("points") or []
        points.extend(batch)
        offset = result.get("next_page_offset")
        if not batch or offset is None:
            break
    return points


def build(request) -> bytes:
    token, rec, admin = _actor(request)
    allowed_skills = _allowed_skills(token, rec, admin)
    skills_zip = skills.export_zip(allowed=allowed_skills)

    allowed_colls = _allowed_collections(request, admin)
    try:
        all_colls = qdrant.collections()
    except Exception:
        all_colls = []
    if allowed_colls is not None:
        all_colls = [c for c in all_colls if c in allowed_colls]

    memory = {}
    for name in all_colls:
        try:
            pts = _scroll_points(name)
        except Exception:
            pts = []
        if pts:
            memory[name] = pts

    manifest = {
        "kind": "farm-addons-backup",
        "version": 1,
        "created": datetime.datetime.now(datetime.timezone.utc)
                     .isoformat(timespec="seconds"),
        "key_name": (rec or {}).get("name") or ("console" if admin else ""),
        "admin": bool(admin),
        "skills": "skills.zip",
        "collections": sorted(memory),
        "points": {n: len(p) for n, p in memory.items()},
    }

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, indent=2))
        zf.writestr("skills.zip", skills_zip)
        for name, pts in memory.items():
            lines = "\n".join(json.dumps(p, default=str) for p in pts)
            zf.writestr(f"memory/{name}.jsonl", lines)
        if admin:
            try:
                with open(config.config_path(), "r", encoding="utf-8") as f:
                    zf.writestr("addons.yaml", f.read())
            except Exception:
                pass
    return buf.getvalue()


def _guard(token, admin):
    oid = skills.owner_id(token) if token else ""

    def check(slug):
        if builtin_skills.is_builtin(slug):
            return "built-in skill is read-only"
        if admin:
            return None
        if slug not in skills.installed_slugs():
            return None
        owner = skills.owner_of(slug)
        if owner and owner.get("owner") == oid:
            return None
        if not owner:
            return "slug already exists as a shared skill"
        return "slug is owned by another user"
    return check


def restore(request, data: bytes, restore_memory: bool = False,
            restore_config: bool = False) -> dict:
    token, rec, admin = _actor(request)
    result = {"skills": [], "errors": [], "memory": {}, "config": False}
    try:
        outer = zipfile.ZipFile(io.BytesIO(data))
    except Exception as e:
        raise ValueError(f"invalid backup zip: {e}")

    names = set(outer.namelist())
    if "skills.zip" in names:
        inner = outer.read("skills.zip")
        installed, errors = skills.install_zip_bytes(inner,
                                                     guard=_guard(token, admin))
        result["skills"] = installed
        result["errors"].extend(errors)
        if not admin:
            for slug in installed:
                try:
                    skills.set_owner(slug, token, (rec or {}).get("name") or "")
                except Exception:
                    pass

    allowed_colls = _allowed_collections(request, admin)
    for name in names:
        if not name.startswith("memory/") or not name.endswith(".jsonl"):
            continue
        coll = name[len("memory/"):-len(".jsonl")]
        if allowed_colls is not None and coll not in allowed_colls:
            result["errors"].append(f"memory '{coll}': not permitted for this key")
            continue
        if not restore_memory:
            continue
        try:
            pts = [json.loads(ln) for ln in outer.read(name).decode(
                "utf-8", "replace").splitlines() if ln.strip()]
        except Exception as e:
            result["errors"].append(f"memory '{coll}': {e}")
            continue
        ok = 0
        for i in range(0, len(pts), 64):
            st, _body = qdrant.request(
                "PUT", f"/collections/{coll}/points?wait=true",
                {"points": pts[i:i + 64]})
            if st in (200, 201):
                ok += min(64, len(pts) - i)
            else:
                result["errors"].append(f"memory '{coll}': upsert failed")
                break
        result["memory"][coll] = ok

    if restore_config and admin and "addons.yaml" in names:
        import yaml
        try:
            text = outer.read("addons.yaml").decode("utf-8")
            parsed = yaml.safe_load(text)
            if not isinstance(parsed, dict):
                raise ValueError("addons.yaml is not a mapping")
            config.save(parsed)
            result["config"] = True
        except Exception as e:
            result["errors"].append(f"config restore: {e}")

    return result
