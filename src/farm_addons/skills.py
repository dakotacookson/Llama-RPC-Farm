"""Skills registry: install/import Agent Skills and export them as a zip.

A skill is a folder `<slug>/SKILL.md` (+ optional references/, scripts/,
assets/) per the Agent Skills spec. Installed skills live under
``config/farm_addons/skills/`` (git-ignored). The user can install from a URL
(zip / GitHub repo / raw SKILL.md), upload a zip, import a local directory, or
create one by hand — then download everything as one zip to drop into any
client's skills directory.
"""
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import zipfile

import httpx
import yaml

_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")


def _dir() -> str:
    from . import config
    d = config.skills_store_dir()
    os.makedirs(d, exist_ok=True)
    return d


def store_dir() -> str:
    return _dir()


def repo_root():
    """The git repo that contains the skills store, if any."""
    p = os.path.realpath(_dir())
    while p and p != "/":
        if os.path.isdir(os.path.join(p, ".git")):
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


def _frontmatter(text: str):
    m = re.match(r"^---\n(.*?)\n---\n?", text or "", re.S)
    if not m:
        return {}, text or ""
    try:
        meta = yaml.safe_load(m.group(1)) or {}
    except Exception:
        meta = {}
    return (meta if isinstance(meta, dict) else {}), (text or "")[m.end():]


def validate(text: str):
    """Return (meta, errors) against the Agent Skills spec."""
    meta, _ = _frontmatter(text)
    errors = []
    name = str(meta.get("name") or "")
    desc = str(meta.get("description") or "").strip()
    if not _NAME_RE.match(name) or len(name) > 64:
        errors.append("name must be lowercase a-z0-9 with hyphens, <=64")
    if not (1 <= len(desc) <= 1024):
        errors.append("description must be 1..1024 characters")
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
    git_snapshot(f"chore: remove skill {slug}")
    return True


def save_skill(slug: str, content: str):
    if not _SLUG_RE.match(slug or ""):
        raise ValueError("invalid slug")
    meta, errors = validate(content)
    if errors:
        raise ValueError("; ".join(errors))
    base = os.path.join(_dir(), slug)
    os.makedirs(base, exist_ok=True)
    with open(os.path.join(base, "SKILL.md"), "w", encoding="utf-8") as f:
        f.write(content)
    git_snapshot(f"chore: save skill {slug}")
    return slug


def create_skill(name: str, description: str, body: str, license: str = ""):
    slug = _slug(name)
    desc = (description or "").strip()
    if not _NAME_RE.match(slug):
        raise ValueError("name must produce a valid slug")
    if not (1 <= len(desc) <= 1024):
        raise ValueError("description must be 1..1024 characters")
    lines = ["---", f"name: {slug}",
             "description: " + json.dumps(desc)]
    if license:
        lines.append("license: " + json.dumps(license))
    lines += ["---", "", (body or "").strip(), ""]
    return save_skill(slug, "\n".join(lines))


def install_single(text: str, fallback: str = "") -> str:
    meta, errors = validate(text)
    if errors:
        raise ValueError("; ".join(errors))
    slug = _slug(meta.get("name") or fallback)
    if not _NAME_RE.match(slug):
        raise ValueError("could not derive a valid skill name")
    base = os.path.join(_dir(), slug)
    os.makedirs(base, exist_ok=True)
    with open(os.path.join(base, "SKILL.md"), "w", encoding="utf-8") as f:
        f.write(text)
    git_snapshot(f"chore: add skill {slug}")
    return slug


def _safe_extract(zf: zipfile.ZipFile, dest: str):
    base = os.path.realpath(dest)
    for n in zf.namelist():
        target = os.path.realpath(os.path.join(dest, n))
        if target != base and not target.startswith(base + os.sep):
            raise ValueError("unsafe zip path: " + n)
    zf.extractall(dest)


def install_zip_bytes(data: bytes, subdir: str = ""):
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


def export_zip() -> bytes:
    d = _dir()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for root, _dirs, files in os.walk(d):
            for f in files:
                full = os.path.join(root, f)
                zf.write(full, os.path.relpath(full, d))
    return buf.getvalue()


async def registry_search(q: str, limit: int = 30) -> list:
    """Search public skill registries. Primary: SkillMD (returns raw_url).
    Fallback: skills.sh (repo-level)."""
    q = (q or "").strip()
    if not q:
        return []
    try:
        async with httpx.AsyncClient(timeout=20,
                                     headers={"User-Agent": "llama-rpc-farm-addons"}) as c:
            r = await c.get("https://api.skillmd.com/v1/search", params={"q": q})
            r.raise_for_status()
            data = r.json()
        out = []
        for it in (data.get("items") or [])[:limit]:
            slug = it.get("slug") or ""
            out.append({
                "source": "skillmd",
                "slug": slug,
                "name": it.get("title") or slug,
                "description": it.get("description") or "",
                "verified": bool(it.get("verified")),
                "agents": it.get("agents") or "",
                "category": it.get("category") or "",
                "raw_url": it.get("raw_url") or "",
                "page_url": f"https://skillmd.com/skills/{slug}" if slug else "",
            })
        if out:
            return out
    except Exception:
        pass
    try:
        async with httpx.AsyncClient(timeout=20,
                                     headers={"User-Agent": "llama-rpc-farm-addons"}) as c:
            r = await c.get("https://skills.sh/api/search", params={"q": q})
            r.raise_for_status()
            data = r.json()
        out = []
        for it in (data.get("skills") or [])[:limit]:
            sid = it.get("id") or ""
            src = it.get("source") or ""
            out.append({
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
        return out
    except Exception:
        return []
