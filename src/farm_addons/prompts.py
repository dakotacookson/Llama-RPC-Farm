"""Prompt library: catalog-backed reusable prompt templates.

A prompt is a folder ``<slug>/PROMPT.md`` with YAML frontmatter. Prompts can
be installed from a catalog/url/zip, created by a user, and served to remote
clients with the same scoped-token pattern as Skills.
"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import threading
import time
import zipfile

import httpx
import yaml

from . import config
from public_errors import public_error
from safe_paths import under
from owner_ids import owner_id as _owner_id

_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_OWNERS_LOCK = threading.RLock()
_CATALOG = {"ts": 0.0, "items": []}
_MAX_PROMPT = 200_000


def store_dir() -> str:
    d = os.path.join(config.config_dir(), "prompts")
    os.makedirs(d, exist_ok=True)
    return d


def owners_path() -> str:
    return os.path.join(config.config_dir(), "prompt_owners.yaml")


def owner_id(token: str) -> str:
    return _owner_id(token or "", "prompts")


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


def set_owner(slug: str, token: str, name: str = ""):
    with _OWNERS_LOCK:
        data = _owners_load()
        data[slug] = {"owner": owner_id(token), "name": name or "key"}
        _owners_save(data)


def clear_owner(slug: str):
    with _OWNERS_LOCK:
        data = _owners_load()
        if data.pop(slug, None) is not None:
            _owners_save(data)


def owner_of(slug: str):
    return _owners_load().get(slug)


def _simple_frontmatter(block: str) -> dict:
    meta = {}
    for line in (block or "").splitlines():
        m = re.match(r"^([A-Za-z0-9_-]+):(.*)$", line)  # value is stripped below
        if not m:
            continue
        key, val = m.group(1), m.group(2).strip()
        if key not in ("name", "description", "license", "version"):
            continue
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        meta[key] = val
    return meta


def _frontmatter(text: str) -> tuple[dict, str]:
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
        meta = _simple_frontmatter(parts[1])
    return meta, parts[2].lstrip("\n")


def _slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", str(name or "").lower()).strip("-")
    return s[:64]


def _read_meta(base: str, text: str) -> dict:
    meta, _ = _frontmatter(text)
    try:
        with open(os.path.join(base, "meta.json"), encoding="utf-8") as f:
            extra = json.load(f)
        if isinstance(extra, dict):
            meta.update(extra)
    except Exception:
        pass
    return meta


def _write_meta(slug: str, meta: dict):
    base = under(store_dir(), slug)
    os.makedirs(base, exist_ok=True)
    with open(os.path.join(base, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta or {}, f, indent=2, sort_keys=True)


def list_prompts() -> list:
    d = store_dir()
    out = []
    for slug in sorted(os.listdir(d)):
        base = os.path.join(d, slug)
        path = os.path.join(base, "PROMPT.md")
        if not os.path.isfile(path):
            continue
        try:
            text = open(path, encoding="utf-8").read()
        except Exception:
            continue
        meta = _read_meta(base, text)
        out.append({
            "slug": slug,
            "name": str(meta.get("name") or slug),
            "description": str(meta.get("description") or ""),
            "tags": meta.get("tags") if isinstance(meta.get("tags"), list) else [],
            "arguments": meta.get("arguments") if isinstance(meta.get("arguments"), list) else [],
            "model": str(meta.get("model") or ""),
            "agent": str(meta.get("agent") or ""),
            "source": str(meta.get("source") or ""),
            "owner": owner_of(slug),
            "updated": os.path.getmtime(path),
        })
    return out


def get_prompt(slug: str):
    if not _SLUG_RE.match(slug or ""):
        return None
    base = under(store_dir(), slug)
    path = os.path.join(base, "PROMPT.md")
    if not os.path.isfile(path):
        return None
    text = open(path, encoding="utf-8").read()
    meta = _read_meta(base, text)
    return {"slug": slug, "content": text, "meta": meta,
            "body": _frontmatter(text)[1], "owner": owner_of(slug)}


def _normalize(text: str, fallback: str = "") -> tuple[dict, str]:
    meta, body = _frontmatter(text)
    name = str(meta.get("name") or fallback or "").strip()
    if not name:
        first = next((ln.strip("# ").strip() for ln in body.splitlines()
                      if ln.strip()), "")
        name = first[:80] or "prompt"
    slug = _slug(name)
    if not _SLUG_RE.match(slug):
        return {}, ""
    body = body[: _MAX_PROMPT]
    meta = dict(meta)
    meta["name"] = name
    meta["description"] = str(meta.get("description") or "")[:1024]
    if not isinstance(meta.get("tags"), list):
        meta["tags"] = []
    if not isinstance(meta.get("arguments"), list):
        meta["arguments"] = []
    return meta, body


def save_prompt(slug: str, content: str, meta_extra: dict | None = None):
    if not _SLUG_RE.match(slug or ""):
        raise ValueError("invalid slug")
    meta, body = _normalize(content, slug)
    if not meta:
        raise ValueError("invalid prompt")
    lines = ["---", f"name: {json.dumps(meta['name'])}"]
    for key in ("description", "model", "agent", "source"):
        val = str(meta.get(key) or "")
        if val:
            lines.append(f"{key}: {json.dumps(val)}")
    lines.append("tags: " + json.dumps(meta.get("tags") or []))
    lines.append("arguments: " + json.dumps(meta.get("arguments") or []))
    lines += ["---", "", body.strip(), ""]
    base = under(store_dir(), slug)
    os.makedirs(base, exist_ok=True)
    with open(os.path.join(base, "PROMPT.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    if meta_extra:
        _write_meta(slug, {k: v for k, v in meta_extra.items() if v})
    return slug


def create_prompt(name: str, description: str = "", body: str = "",
                  tags=None, model: str = "", agent: str = "",
                  source: str = "", guard=None):
    slug = _slug(name)
    if not _SLUG_RE.match(slug):
        raise ValueError("name must produce a valid slug")
    if guard:
        err = guard(slug)
        if err:
            raise ValueError(err)
    lines = ["---", f"name: {json.dumps(name or slug)}",
             f"description: {json.dumps(description or '')}",
             f"tags: {json.dumps(tags or [])}",
             "arguments: []"]
    if model:
        lines.append(f"model: {json.dumps(model)}")
    if agent:
        lines.append(f"agent: {json.dumps(agent)}")
    if source:
        lines.append(f"source: {json.dumps(source)}")
    lines += ["---", "", body.strip(), ""]
    save_prompt(slug, "\n".join(lines), {"source": source} if source else None)
    return slug


def delete_prompt(slug: str) -> bool:
    if not _SLUG_RE.match(slug or ""):
        return False
    base = under(store_dir(), slug)
    if not os.path.isdir(base):
        return False
    shutil.rmtree(base)
    clear_owner(slug)
    return True


def render_prompt(slug: str, arguments: str = "") -> str:
    p = get_prompt(slug)
    if not p:
        raise ValueError("prompt not found")
    body = p.get("body") or ""
    return body.replace("$ARGUMENTS", str(arguments or ""))


def owned_slugs(token: str) -> set:
    oid = owner_id(token)
    return {p["slug"] for p in list_prompts()
            if (p.get("owner") or {}).get("owner") == oid}


def scope_for_record(rec: dict, token: str):
    """Allowed prompt slugs for a key record.

    None = all. Explicit grants add to shared + the caller's own prompts;
    another user's private prompts stay hidden.
    """
    if (rec or {}).get("admin"):
        return None
    owned = owned_slugs(token)
    allowed = (rec or {}).get("prompts")
    if allowed is None:
        return ({p["slug"] for p in list_prompts()
                 if not p.get("owner")} | owned)
    return set(allowed or []) | owned


def install_text(text: str, fallback: str = "", source: str = "",
                 guard=None):
    meta, body = _normalize(text, fallback)
    if not meta:
        raise ValueError("could not derive a prompt")
    slug = _slug(meta.get("name") or fallback)
    if not _SLUG_RE.match(slug):
        raise ValueError("could not derive a valid prompt slug")
    if guard:
        err = guard(slug)
        if err:
            raise ValueError(err)
    save_prompt(slug, text, {"source": source} if source else None)
    return slug


def install_zip_bytes(data: bytes, guard=None) -> tuple[list, list]:
    installed, errors = [], []
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except Exception as e:
        return [], [public_error(e, "invalid zip")]
    for raw_name in zf.namelist():
        name = raw_name.replace("\\", "/")
        if not name.lower().endswith((".md", ".txt")):
            continue
        try:
            text = zf.read(raw_name).decode("utf-8", "replace")
            meta, _ = _normalize(text, os.path.basename(name))
            slug = _slug(meta.get("name") or name)
            if guard:
                err = guard(slug)
                if err:
                    errors.append(f"{name}: {err}")
                    continue
            installed.append(install_text(text, name, source="upload",
                                          guard=guard))
        except Exception as e:
            errors.append(f"{name}: " + public_error(e, "install failed"))
    return installed, errors


async def install_url(url: str, guard=None) -> tuple[list, list]:
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=True) as c:
            r = await c.get(url)
            r.raise_for_status()
            data = r.content
    except Exception as e:
        return [], [str(e)]
    if url.lower().endswith(".zip"):
        return install_zip_bytes(data, guard=guard)
    text = data.decode("utf-8", "replace")
    try:
        return [install_text(text, os.path.basename(url), source=url,
                             guard=guard)], []
    except Exception as e:
        return [], [str(e)]


BUILTIN_CATALOG = [
    {"id": "code-review", "name": "Code review",
     "description": "Review a diff for correctness, regressions, and missing tests.",
     "tags": ["code", "review"],
     "body": ("Review the following target. Report findings by severity with "
              "file/line references. Focus on correctness, regressions, security, "
              "and missing tests.\n\n$ARGUMENTS")},
    {"id": "explain-code", "name": "Explain code",
     "description": "Explain a file or snippet clearly with examples.",
     "tags": ["code", "explain"],
     "body": "Explain this code clearly. Include inputs, outputs, side effects, and a small example.\n\n$ARGUMENTS"},
    {"id": "release-notes", "name": "Release notes",
     "description": "Turn commits or changes into concise release notes.",
     "tags": ["writing", "release"],
     "body": "Write concise release notes grouped into Features, Fixes, and Other. Do not invent changes.\n\n$ARGUMENTS"},
    {"id": "debug-plan", "name": "Debug plan",
     "description": "Turn a bug report into a focused debugging plan.",
     "tags": ["debug", "plan"],
     "body": "Make a debugging plan for this issue. List hypotheses, the fastest checks, and what evidence would confirm each.\n\n$ARGUMENTS"},
]


PROMPTSMD_BASE = os.environ.get(
    "FARM_PROMPT_CATALOG_SUPABASE",
    "https://osbpkoqnswccxlvppfab.supabase.co").rstrip("/")
PROMPTSMD_KEY = os.environ.get(
    "FARM_PROMPT_CATALOG_KEY",
    "sb_publishable_AI1UXOEvujWdWabpBo7VWQ_tL-671uB")
PROMPTSMD_SELECT = ("id,title,category,industry,usecase,markdown_content,"
                    "source,created_at")


def _catalog_url() -> str:
    """Optional JSON catalog override; PromptMD is the built-in source."""
    return os.environ.get("FARM_PROMPT_CATALOG_URL", "").strip()


async def _fetch_promptmd() -> list:
    items, offset, page = [], 0, 1000
    headers = {"apikey": PROMPTSMD_KEY,
               "Authorization": "Bearer " + PROMPTSMD_KEY}
    async with httpx.AsyncClient(timeout=30, follow_redirects=True) as c:
        for _ in range(10):
            params = {
                "select": PROMPTSMD_SELECT,
                "is_public": "eq.true",
                "status": "eq.approved",
                "order": "created_at.desc",
                "offset": str(offset),
                "limit": str(page),
            }
            r = await c.get(PROMPTSMD_BASE + "/rest/v1/prompts",
                            params=params, headers=headers)
            r.raise_for_status()
            rows = r.json()
            if not isinstance(rows, list) or not rows:
                break
            for row in rows:
                if not isinstance(row, dict):
                    continue
                tags = [str(x) for x in (row.get("category"),
                                         row.get("industry"),
                                         row.get("usecase")) if x]
                items.append({
                    "id": str(row.get("id") or ""),
                    "name": str(row.get("title") or "Prompt"),
                    "description": " · ".join(tags),
                    "body": str(row.get("markdown_content") or ""),
                    "tags": tags,
                    "category": str(row.get("category") or ""),
                    "industry": str(row.get("industry") or ""),
                    "usecase": str(row.get("usecase") or ""),
                    "source": str(row.get("source") or "PromptMD"),
                    "created_at": str(row.get("created_at") or ""),
                })
            if len(rows) < page:
                break
            offset += page
    return items


async def fetch_catalog(force: bool = False) -> list:
    now = time.time()
    if not force and _CATALOG["items"] and now - _CATALOG["ts"] < 300:
        return list(_CATALOG["items"])
    url = _catalog_url()
    items = []
    if url:
        try:
            async with httpx.AsyncClient(timeout=20, follow_redirects=True) as c:
                r = await c.get(url)
                r.raise_for_status()
                data = r.json()
            raw = data.get("prompts") if isinstance(data, dict) else data
            if isinstance(raw, list):
                for item in raw:
                    if not isinstance(item, dict):
                        continue
                    item = dict(item)
                    item.setdefault("id", _slug(item.get("name") or ""))
                    item.setdefault("name", item.get("id") or "Prompt")
                    item.setdefault("body", item.get("prompt") or "")
                    items.append(item)
        except Exception:
            items = []
    if not items:
        try:
            items = await _fetch_promptmd()
        except Exception:
            items = []
    if not items:
        items = list(BUILTIN_CATALOG)
    _CATALOG.update(ts=now, items=items)
    return list(items)


def catalog_page(items: list, q: str = "", page: int = 1, per_page: int = 20,
                 category: str = "", industry: str = "", usecase: str = "",
                 sort: str = "new") -> dict:
    q = str(q or "").strip().lower()
    category = str(category or "").strip()
    industry = str(industry or "").strip()
    usecase = str(usecase or "").strip()
    rows = []
    for it in items:
        if category and str(it.get("category") or "") != category:
            continue
        if industry and str(it.get("industry") or "") != industry:
            continue
        if usecase and str(it.get("usecase") or "") != usecase:
            continue
        if q:
            hay = " ".join(str(it.get(k) or "") for k in
                           ("name", "description", "body", "category",
                            "industry", "usecase", "source")).lower()
            if q not in hay:
                continue
        rows.append(it)
    if sort == "az":
        rows.sort(key=lambda x: str(x.get("name") or "").lower())
    elif sort == "old":
        rows.sort(key=lambda x: str(x.get("created_at") or ""))
    else:
        rows.sort(key=lambda x: str(x.get("created_at") or ""), reverse=True)
    per_page = max(1, min(100, int(per_page or 20)))
    total = len(rows)
    pages = max(1, (total + per_page - 1) // per_page)
    page = max(1, min(pages, int(page or 1)))
    start = (page - 1) * per_page
    return {
        "prompts": rows[start:start + per_page],
        "count": total, "page": page, "pages": pages,
        "per_page": per_page,
        "categories": sorted({str(x.get("category")) for x in items
                              if x.get("category")}),
        "industries": sorted({str(x.get("industry")) for x in items
                              if x.get("industry")}),
        "usecases": sorted({str(x.get("usecase")) for x in items
                            if x.get("usecase")}),
    }


def export_zip(allowed=None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        d = store_dir()
        for slug in sorted(os.listdir(d)):
            if allowed is not None and slug not in allowed:
                continue
            base = os.path.join(d, slug)
            if not os.path.isfile(os.path.join(base, "PROMPT.md")):
                continue
            for root, _dirs, files in os.walk(base):
                for f in files:
                    full = os.path.join(root, f)
                    rel = os.path.relpath(full, d).replace(os.sep, "/")
                    zf.write(full, rel)
    return buf.getvalue()
