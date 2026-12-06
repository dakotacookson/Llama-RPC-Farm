"""Skills registry: install/import Agent Skills and export them as a zip.

A skill is a folder `<slug>/SKILL.md` (+ optional references/, scripts/,
assets/) per the Agent Skills spec. Installed skills live under
``config/farm_addons/skills/`` (git-ignored). The user can install from a URL
(zip / GitHub repo / raw SKILL.md), upload a zip, import a local directory, or
create one by hand — then download everything as one zip to drop into any
client's skills directory.
"""
import asyncio
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import zipfile

import httpx

import catalog_cache
import yaml

from . import builtin_skills

_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")


def _dir() -> str:
    from . import config
    d = config.skills_store_dir()
    os.makedirs(d, exist_ok=True)
    return d


def store_dir() -> str:
    return _dir()


# ---- per-key ownership -------------------------------------------------
# User-uploaded skills are private to the access key that uploaded them.
# Ownership lives in config/farm_addons/skills_owners.yaml (git-ignored,
# mode 0600) as slug -> {owner: <key fingerprint>, name: <key label>}.
# Skills with no entry are shared/global (admin-installed or legacy).

_OWNERS_LOCK = threading.RLock()


def owners_path() -> str:
    from . import config
    return os.path.join(config.config_dir(), "skills_owners.yaml")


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


def owner_id(token: str) -> str:
    """Stable, non-reversible fingerprint for an access key."""
    return hashlib.sha256(("skills:" + (token or "")).encode("utf-8")).hexdigest()[:16]


def owner_of(slug: str):
    with _OWNERS_LOCK:
        return _owners_load().get(slug) or None


def set_owner(slug: str, token: str, name: str = ""):
    with _OWNERS_LOCK:
        data = _owners_load()
        data[slug] = {"owner": owner_id(token), "name": (name or "")[:80]}
        _owners_save(data)


def clear_owner(slug: str):
    with _OWNERS_LOCK:
        data = _owners_load()
        if slug in data:
            data.pop(slug, None)
            _owners_save(data)


def installed_slugs() -> set:
    d = _dir()
    try:
        names = os.listdir(d)
    except Exception:
        return set()
    return {s for s in names
            if os.path.isfile(os.path.join(d, s, "SKILL.md"))}


def global_slugs() -> set:
    """Skills with no owner: shared across every key with Skills access."""
    owners = _owners_load()
    return {s for s in installed_slugs() if s not in owners}


def owned_slugs(oid: str) -> set:
    owners = _owners_load()
    return {s for s in installed_slugs()
            if (owners.get(s) or {}).get("owner") == oid}


def scope_for_record(rec: dict, token: str):
    """Effective allowlist for a normalized access-key record.

    None = every skill (admin/console). A set = shared/global skills plus the
    caller's private uploads, plus any explicitly granted slugs.
    """
    if (rec or {}).get("admin"):
        return None
    owned = owned_slugs(owner_id(token))
    builtin = {e["slug"] for e in builtin_skills.entries()}
    granted = (rec or {}).get("skills")
    if granted is None:
        return global_slugs() | owned | builtin
    return set(granted or []) | owned | builtin


def repo_root():
    """The git repo that contains the skills store, if any.

    Never auto-commit into the app repo (the default ``.skills`` lives there);
    only a dedicated skills repo elsewhere (or a NAS repo) is used.
    """
    from runtime_paths import data_dir
    app_root = os.path.realpath(data_dir())
    p = os.path.realpath(_dir())
    while p and p != "/":
        if os.path.isdir(os.path.join(p, ".git")) and p != app_root:
            return p
        p = os.path.dirname(p)
    return None


def git_snapshot(message: str) -> bool:
    """Best-effort commit so the skills repo keeps a history."""
    root = repo_root()
    if not root:
        return False
    try:
        subprocess.run(["git", "-C", root, "add", "-A"],
                       capture_output=True, timeout=20)
        r = subprocess.run(["git", "-C", root, "commit", "-m", message],
                           capture_output=True, timeout=20)
        return r.returncode == 0
    except Exception:
        return False


def _slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return re.sub(r"-{2,}", "-", s)[:64]


def _simple_frontmatter(block: str) -> dict:
    """Best-effort YAML fallback for common hand-written SKILL.md files."""
    meta = {}
    for line in (block or "").splitlines():
        m = re.match(r"^([A-Za-z0-9_-]+):\s*(.*)$", line)
        if not m:
            continue
        key, val = m.group(1), m.group(2).strip()
        if key not in ("name", "description", "license", "version"):
            continue
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        meta[key] = val
    return meta


def _frontmatter(text: str):
    raw = str(text or "").lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    m = re.match(r"^---\n(.*?)\n---(?:\n|$)", raw, re.S)
    if not m:
        return {}, raw
    try:
        meta = yaml.safe_load(m.group(1)) or {}
        if not isinstance(meta, dict):
            meta = {}
    except Exception:
        meta = _simple_frontmatter(m.group(1))
    return meta, raw[m.end():]


def validate(text: str):
    """Return (meta, errors) against the Agent Skills spec."""
    meta, _ = _frontmatter(text)
    errors = []
    name = str(meta.get("name") or "")
    desc = str(meta.get("description") or "").strip()
    if not _NAME_RE.match(name) or len(name) > 64:
        errors.append("name must be lowercase a-z0-9 with hyphens, <=64")
    if not desc:
        errors.append("description is required")
    return meta, errors


def list_skills() -> list:
    d = _dir()
    out = []
    for slug in sorted(os.listdir(d)):
        base = os.path.join(d, slug)
        path = os.path.join(base, "SKILL.md")
        if not os.path.isfile(path):
            continue
        try:
            text = open(path, encoding="utf-8").read()
        except Exception:
            continue
        meta, _ = _frontmatter(text)
        files = []
        for root, _dirs, fs in os.walk(base):
            for f in fs:
                files.append(os.path.relpath(os.path.join(root, f), base))
        out.append({
            "slug": slug,
            "name": str(meta.get("name") or slug),
            "description": str(meta.get("description") or ""),
            "files": len(files),
            "size": sum(os.path.getsize(os.path.join(base, f)) for f in files),
            "updated": os.path.getmtime(path),
        })
    return out


def get_skill(slug: str):
    if not _SLUG_RE.match(slug or ""):
        return None
    base = os.path.join(_dir(), slug)
    path = os.path.join(base, "SKILL.md")
    if not os.path.isfile(path):
        return None
    text = open(path, encoding="utf-8").read()
    meta, _ = _frontmatter(text)
    files = []
    for root, _dirs, fs in os.walk(base):
        for f in fs:
            files.append(os.path.relpath(os.path.join(root, f), base))
    return {"slug": slug, "content": text, "meta": meta,
            "files": sorted(files)}


def delete_skill(slug: str) -> bool:
    if not _SLUG_RE.match(slug or ""):
        return False
    base = os.path.join(_dir(), slug)
    if not os.path.isdir(base):
        return False
    shutil.rmtree(base)
    clear_owner(slug)
    git_snapshot(f"chore: remove skill {slug}")
    return True


def save_skill(slug: str, content: str):
    if not _SLUG_RE.match(slug or ""):
        raise ValueError("invalid slug")
    if builtin_skills.is_builtin(slug):
        raise ValueError("built-in skill is read-only")
    meta, errors = validate(content)
    if errors:
        raise ValueError("; ".join(errors))
    base = os.path.join(_dir(), slug)
    os.makedirs(base, exist_ok=True)
    with open(os.path.join(base, "SKILL.md"), "w", encoding="utf-8") as f:
        f.write(content)
    git_snapshot(f"chore: save skill {slug}")
    return slug


def create_skill(name: str, description: str, body: str, license: str = "",
                 guard=None):
    slug = _slug(name)
    if builtin_skills.is_builtin(slug):
        raise ValueError("built-in skill is read-only")
    desc = (description or "").strip()
    if not _NAME_RE.match(slug):
        raise ValueError("name must produce a valid slug")
    if not desc:
        raise ValueError("description is required")
    if guard:
        err = guard(slug)
        if err:
            raise ValueError(err)
    lines = ["---", f"name: {slug}",
             "description: " + json.dumps(desc)]
    if license:
        lines.append("license: " + json.dumps(license))
    lines += ["---", "", (body or "").strip(), ""]
    return save_skill(slug, "\n".join(lines))


def update_description(slug: str, description: str):
    """Replace a skill's frontmatter description (keeps the rest intact)."""
    desc = str(description or "").strip()
    if not desc:
        raise ValueError("description is required")
    rec = get_skill(slug)
    if not rec:
        raise ValueError("skill not found")
    lines = str(rec.get("content") or "").splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError("skill has no frontmatter")
    end = -1
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end = i
            break
    if end < 0:
        raise ValueError("skill frontmatter is not closed")
    body = []
    replaced = False
    for line in lines[1:end]:
        key = line.split(":", 1)[0].strip() if ":" in line else ""
        if key == "description":
            body.append("description: " + json.dumps(desc))
            replaced = True
        else:
            body.append(line)
    if not replaced:
        body.append("description: " + json.dumps(desc))
    return save_skill(slug, "\n".join([lines[0]] + body + lines[end:]) + "\n")


def touch_skill(slug: str):
    """Mark a skill reviewed without changing its content (updates mtime)."""
    if not _SLUG_RE.match(slug or ""):
        raise ValueError("invalid slug")
    path = os.path.join(_dir(), slug, "SKILL.md")
    if not os.path.isfile(path):
        raise ValueError("skill not found")
    os.utime(path, None)
    return slug


def install_single(text: str, fallback: str = "") -> str:
    meta, errors = validate(text)
    if errors:
        raise ValueError("; ".join(errors))
    slug = _slug(meta.get("name") or fallback)
    if not _NAME_RE.match(slug):
        raise ValueError("could not derive a valid skill name")
    if builtin_skills.is_builtin(slug):
        raise ValueError("built-in skill is read-only")
    base = os.path.join(_dir(), slug)
    os.makedirs(base, exist_ok=True)
    with open(os.path.join(base, "SKILL.md"), "w", encoding="utf-8") as f:
        f.write(text)
    git_snapshot(f"chore: add skill {slug}")
    return slug


def _safe_extract(zf: zipfile.ZipFile, dest: str):
    """Extract with Windows-created zip paths normalized to POSIX.

    Compress-Archive and many Windows tools write entries like
    ``skill\\SKILL.md``. On Linux that backslash is a filename character, so
    extractall() creates one flat file and the skill folder is never found.
    """
    base = os.path.realpath(dest)
    for info in zf.infolist():
        name = info.filename.replace("\\", "/").lstrip("/")
        target = os.path.realpath(os.path.join(dest, name))
        if target != base and not target.startswith(base + os.sep):
            raise ValueError("unsafe zip path: " + info.filename)
        if info.is_dir() or name.endswith("/"):
            os.makedirs(target, exist_ok=True)
            continue
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with zf.open(info) as src, open(target, "wb") as out:
            shutil.copyfileobj(src, out)


def install_zip_bytes(data: bytes, subdir: str = "", guard=None):
    installed, errors = [], []
    with tempfile.TemporaryDirectory() as tmp:
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                _safe_extract(zf, tmp)
        except Exception as e:
            return [], [f"invalid zip: {e}"]
        roots = []
        for root, _dirs, fs in os.walk(tmp):
            if "SKILL.md" in fs:
                roots.append(root)
        if subdir:
            sub = subdir.replace(os.sep, "/").strip("/")
            roots = [r for r in roots
                     if sub in os.path.relpath(r, tmp).replace(os.sep, "/")]
        if not roots:
            return [], ["no SKILL.md found in archive"]
        for src in roots:
            try:
                text = open(os.path.join(src, "SKILL.md"),
                            encoding="utf-8").read()
                meta, errs = validate(text)
                if errs:
                    errors.append(f"{os.path.basename(src)}: " + "; ".join(errs))
                    continue
                slug = _slug(meta.get("name") or os.path.basename(src))
                if not _NAME_RE.match(slug):
                    errors.append(f"{os.path.basename(src)}: invalid name")
                    continue
                if builtin_skills.is_builtin(slug):
                    errors.append(f"{slug}: built-in skill is read-only")
                    continue
                if guard:
                    err = guard(slug)
                    if err:
                        errors.append(f"{slug}: {err}")
                        continue
                dest = os.path.join(_dir(), slug)
                if os.path.exists(dest):
                    shutil.rmtree(dest)
                shutil.copytree(src, dest)
                installed.append(slug)
            except Exception as e:
                errors.append(f"{os.path.basename(src)}: {e}")
    if installed:
        git_snapshot("chore: install skills " + ", ".join(installed))
    return installed, errors


async def _get(url: str):
    async with httpx.AsyncClient(timeout=40, follow_redirects=True) as c:
        r = await c.get(url)
        r.raise_for_status()
        return r


async def _install_from_index(base: str, idx: dict):
    """Install every skill listed in an opencode-compatible catalog
    (``{skills:[{name, files:[...]}]}``). ``files`` are skill-dir-relative
    (e.g. ``SKILL.md``); legacy root-relative lists (``<name>/SKILL.md``)
    are accepted too. Files are fetched from ``<base>/<name>/<file>``."""
    store = _dir()
    installed, errors = [], []
    for sk in idx.get("skills") or []:
        if not isinstance(sk, dict):
            continue
        name = str(sk.get("name") or sk.get("slug") or "").strip()
        if not name or "/" in name or "\\" in name or name in (".", ".."):
            errors.append(f"{name or '?'}: invalid skill name")
            continue
        if builtin_skills.is_builtin(name):
            errors.append(f"{name}: built-in skill is read-only")
            continue
        files = [str(f) for f in (sk.get("files") or [])]
        # normalize legacy root-relative file lists to skill-relative
        root_rel = any(f == f"{name}/SKILL.md" for f in files)
        if root_rel:
            files = [f[len(name) + 1:] if f.startswith(name + "/") else f
                     for f in files]
        if "SKILL.md" not in files:
            errors.append(f"{name}: missing SKILL.md")
            continue
        try:
            for rel in files:
                parts = rel.replace("\\", "/").split("/")
                if rel.startswith("/") or ".." in parts:
                    raise ValueError(f"unsafe path '{rel}'")
                r = await _get(f"{base}/{name}/{rel}")
                dst = os.path.join(store, name, rel)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                with open(dst, "wb") as fh:
                    fh.write(r.content)
            installed.append(name)
        except Exception as e:
            errors.append(f"{name}: {e}")
    return installed, errors


async def install_url(url: str):
    url = (url or "").strip()
    if not url:
        raise ValueError("url required")
    gh = re.match(
        r"https?://github\.com/([^/]+)/([^/#?]+)(?:/tree/([^/]+)/(.+))?", url)
    if gh:
        owner, repo, branch, sub = gh.groups()
        repo = repo[:-4] if repo.endswith(".git") else repo
        branches = [branch] if branch else ["main", "master"]
        last_err = None
        for br in branches:
            zurl = (f"https://github.com/{owner}/{repo}/archive/refs/heads/"
                    f"{br}.zip")
            try:
                r = await _get(zurl)
                return install_zip_bytes(r.content, sub or "")
            except Exception as e:
                last_err = e
        raise ValueError(f"could not download repo: {last_err}")
    if url.lower().endswith(".zip") or "/archive/refs/" in url:
        r = await _get(url)
        return install_zip_bytes(r.content)
    # Remote opencode-compatible catalog (base URL serving index.json with
    # {skills:[{name, files:[...]}]}). Accepts the base URL or index.json.
    _cat_base = (url[:-len("/index.json")]
                 if url.rstrip("/").endswith("/index.json") else url.rstrip("/"))
    try:
        _idx = (await _get(_cat_base + "/index.json")).json()
    except Exception:
        _idx = None
    if isinstance(_idx, dict) and isinstance(_idx.get("skills"), list):
        return await _install_from_index(_cat_base, _idx)
    r = await _get(url)
    ctype = (r.headers.get("content-type") or "").lower()
    body = r.content
    if "zip" in ctype or body[:2] == b"PK":
        return install_zip_bytes(body)
    try:
        text = body.decode("utf-8")
    except Exception:
        raise ValueError("unsupported response (not zip or text)")
    if text.lstrip().startswith("---"):
        base = os.path.basename(url.split("?")[0])
        return [install_single(text, os.path.splitext(base)[0])], []
    raise ValueError("URL is neither a skill zip nor a SKILL.md")


def install_path(path: str):
    path = os.path.expanduser((path or "").strip())
    if not os.path.isdir(path):
        raise ValueError("not a directory")
    roots = []
    if os.path.isfile(os.path.join(path, "SKILL.md")):
        roots = [path]
    else:
        for root, _dirs, fs in os.walk(path):
            if "SKILL.md" in fs:
                roots.append(root)
    installed, errors = [], []
    for src in roots:
        try:
            text = open(os.path.join(src, "SKILL.md"), encoding="utf-8").read()
            meta, errs = validate(text)
            if errs:
                errors.append(f"{os.path.basename(src)}: " + "; ".join(errs))
                continue
            slug = _slug(meta.get("name") or os.path.basename(src))
            if not _NAME_RE.match(slug):
                errors.append(f"{os.path.basename(src)}: invalid name")
                continue
            dest = os.path.join(_dir(), slug)
            if os.path.exists(dest):
                shutil.rmtree(dest)
            shutil.copytree(src, dest)
            installed.append(slug)
        except Exception as e:
            errors.append(f"{os.path.basename(src)}: {e}")
    if installed:
        git_snapshot("chore: install skills " + ", ".join(installed))
    return installed, errors


def export_zip(allowed=None, extras=None) -> bytes:
    """Zip the skills store. `allowed` = None for every skill, or a set of
    slugs to include (key-scoped export). `extras` adds rendered built-ins."""
    d = _dir()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, text in (extras or []):
            zf.writestr(f"{name}/SKILL.md", text)
        for slug in sorted(os.listdir(d)):
            if allowed is not None and slug not in allowed:
                continue
            base = os.path.join(d, slug)
            if not os.path.isdir(base) or not os.path.isfile(
                    os.path.join(base, "SKILL.md")):
                continue
            for root, _dirs, files in os.walk(base):
                for f in files:
                    full = os.path.join(root, f)
                    zf.write(full, os.path.relpath(full, d).replace(os.sep, "/"))
    return buf.getvalue()


_SEARCH_CACHE = {}
_SEARCH_TTL = 600


async def registry_search(q: str, limit: int = 0) -> list:
    """Search SkillMD, paging every match for the query (the API caps at
    ~1100), paced for rate limits. Falls back to skills.sh."""
    q = (q or "").strip()
    if not q:
        return []
    now = time.time()
    hit = _SEARCH_CACHE.get(q)
    if hit and (now - hit[0]) < _SEARCH_TTL:
        return hit[1]
    want = limit if limit and limit > 0 else 1100
    out, seen = [], set()
    try:
        async with httpx.AsyncClient(timeout=20,
                                     headers={"User-Agent": "llama-rpc-farm-addons"}) as c:
            off = 0
            while len(out) < want:
                data = None
                ended = False
                for attempt in range(3):
                    r = await c.get("https://api.skillmd.com/v1/search",
                                    params={"q": q, "limit": 100, "offset": off})
                    if r.status_code == 429:
                        await asyncio.sleep(min(3 * (attempt + 1), 15))
                        continue
                    if r.status_code == 400 and off > 0:
                        ended = True
                        break
                    r.raise_for_status()
                    data = r.json()
                    break
                if ended or data is None:
                    break
                items = data.get("items") or []
                if not items:
                    break
                for it in items:
                    n = _norm_item(it)
                    if n["slug"] and n["slug"] not in seen:
                        seen.add(n["slug"])
                        out.append(n)
                off += len(items)
                if len(items) < 100 or len(out) >= want:
                    break
                await asyncio.sleep(0.5)
    except Exception:
        pass
    if out:
        out = out[:want]
        _SEARCH_CACHE[q] = (time.time(), out)
        return out
    try:
        async with httpx.AsyncClient(timeout=20,
                                     headers={"User-Agent": "llama-rpc-farm-addons"}) as c:
            r = await c.get("https://skills.sh/api/search", params={"q": q})
            r.raise_for_status()
            data = r.json()
        res = []
        for it in (data.get("skills") or [])[:(want if want else 50)]:
            sid = it.get("id") or ""
            src = it.get("source") or ""
            res.append({
                "source": "skills.sh",
                "slug": sid,
                "name": it.get("name") or it.get("skillId") or sid,
                "description": f"GitHub repo: {src}",
                "verified": False,
                "agents": "",
                "category": "",
                "raw_url": "",
                "repo_url": f"https://github.com/{src}" if src else "",
                "installs": it.get("installs"),
                "page_url": f"https://skills.sh/{sid}" if sid else "",
            })
        _SEARCH_CACHE[q] = (time.time(), res)
        return res
    except Exception:
        return []


# ---------------- full registry catalog (cached, resumable) ----------------
_CATALOG = {"ts": 0.0, "items": None, "offset": 0, "complete": False}


def _catalog_ttl() -> int:
    try:
        return int(os.environ.get("FARM_ADDONS_SKILLS_CATALOG_TTL") or 86400)
    except Exception:
        return 86400


def _catalog_path() -> str:
    from . import config
    return os.path.join(config.config_dir(), "skills_catalog.json.gz")


def _legacy_catalog():
    """A pre-signing cache file, adopted once into catalog_cache."""
    path = _catalog_path()
    try:
        mtime = os.stat(path).st_mtime
        with gzip.open(path, "rt", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return
    if isinstance(data, list):
        data = {"ts": 0.0, "items": data, "offset": len(data),
                "complete": True}
    if isinstance(data, dict) and isinstance(data.get("items"), list):
        try:
            catalog_cache.save("skills", data, "skills.sh", created=mtime)
        except Exception:
            return
    try:
        os.remove(path)
    except Exception:
        pass


def load_disk_catalog(allow_stale=True):
    if os.path.exists(_catalog_path()):
        _legacy_catalog()
    data, _info = catalog_cache.load("skills", None, allow_stale)
    if isinstance(data, dict) and isinstance(data.get("items"), list):
        return data
    return None


def save_disk_catalog(items, offset, complete):
    try:
        catalog_cache.save("skills", {"ts": time.time(), "items": items,
                                      "offset": offset, "complete": complete},
                           "skills.sh")
        return True
    except Exception:
        return False


def catalog_complete() -> bool:
    return bool(_CATALOG.get("complete"))


def _norm_item(it: dict) -> dict:
    slug = it.get("slug") or ""
    return {
        "source": "skillmd",
        "slug": slug,
        "name": it.get("title") or slug,
        "description": it.get("description") or "",
        "verified": bool(it.get("verified")),
        "agents": it.get("agents") or "",
        "category": it.get("category") or "",
        "type": it.get("type") or "",
        "rating": it.get("avg_rating") or 0,
        "rating_count": it.get("rating_count") or 0,
        "raw_url": it.get("raw_url") or "",
        "page_url": f"https://skillmd.com/skills/{slug}" if slug else "",
    }


async def iter_catalog(force: bool = False):
    """Yield pages of the SkillMD catalog, cached in memory + on disk.

    Resumable: a partial fetch is persisted after each page and continued on
    the next call. Rate limits (HTTP 429) are retried with backoff; if they
    persist, we return the partial catalog instead of failing.
    """
    now = time.time()
    items, off, complete = [], 0, False
    if not force:
        if _CATALOG["items"] is not None:
            items = list(_CATALOG["items"])
            off = _CATALOG.get("offset") or 0
            complete = bool(_CATALOG.get("complete"))
        else:
            disk = load_disk_catalog()
            if disk is not None:
                items = list(disk.get("items") or [])
                off = disk.get("offset") or 0
                complete = bool(disk.get("complete"))
                _CATALOG.update({"ts": now, "items": items, "offset": off,
                                 "complete": complete})
        if complete and (now - _CATALOG["ts"]) < _catalog_ttl():
            for i in range(0, len(items), 1000):
                yield items[i:i + 1000]
            return
        # Stream whatever we already have (partial) before resuming.
        for i in range(0, len(items), 1000):
            yield items[i:i + 1000]
    else:
        items, off, complete = [], 0, False
        _CATALOG.update({"ts": now, "items": [], "offset": 0, "complete": False})

    async with httpx.AsyncClient(timeout=30,
                                 headers={"User-Agent": "llama-rpc-farm-addons"}) as c:
        while len(items) < 20000:
            page = None
            ended = False
            for attempt in range(4):
                r = await c.get("https://api.skillmd.com/v1/skills",
                                params={"limit": 100, "offset": off})
                if r.status_code == 429:
                    ra = r.headers.get("retry-after")
                    try:
                        wait = float(ra) if ra else min(5 * (attempt + 1), 30)
                    except Exception:
                        wait = min(5 * (attempt + 1), 30)
                    await asyncio.sleep(wait)
                    continue
                if r.status_code == 400 and off > 0:
                    ended = True   # offset past the end of the catalog
                    break
                r.raise_for_status()
                page = (r.json() or {}).get("items") or []
                break
            if ended:
                complete = True
                break
            if page is None:
                # still rate-limited: keep the partial catalog, stop here
                break
            if not page:
                complete = True
                break
            norm = [_norm_item(x) for x in page if isinstance(x, dict)]
            items.extend(norm)
            off += len(page)
            yield norm
            _CATALOG.update({"ts": time.time(), "items": items, "offset": off,
                             "complete": False})
            save_disk_catalog(items, off, False)
            if len(page) < 100:
                complete = True
                break
            await asyncio.sleep(1.5)
    _CATALOG.update({"ts": time.time(), "items": items, "offset": off,
                     "complete": complete})
    save_disk_catalog(items, off, complete)


async def fetch_catalog(force: bool = False) -> list:
    out = []
    async for chunk in iter_catalog(force=force):
        out.extend(chunk)
    return out
