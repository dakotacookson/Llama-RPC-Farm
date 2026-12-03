"""Full SkillMD skill index built from sitemaps.

The registry's JSON list/search endpoints cap at ~1,100 items, but it publishes
sitemaps covering all ~1.7M skills. We stream those sitemaps into a local
SQLite database and serve paginated/search results from it, so the UI can show
everything without shipping millions of rows to the browser.
"""
import gzip
import json
import os
import re
import sqlite3
import threading
import time
from urllib.parse import unquote

import httpx

SITEMAP_INDEX = "https://skillmd.com/sitemap.xml"
_LOCK = threading.Lock()
_BUILD = {"building": False, "error": None, "done_files": 0, "total_files": 0}


def db_path() -> str:
    from . import config
    return os.path.join(config.config_dir(), "skills_index.db")


def _conn() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(db_path()), exist_ok=True)
    c = sqlite3.connect(db_path(), timeout=30)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA synchronous=NORMAL")
    c.execute("PRAGMA busy_timeout=30000")
    c.execute("""CREATE TABLE IF NOT EXISTS skills (
        slug TEXT PRIMARY KEY,
        name TEXT,
        owner TEXT,
        skill TEXT,
        rank INTEGER,
        verified INTEGER DEFAULT 0,
        category TEXT,
        description TEXT,
        raw_url TEXT,
        page_url TEXT
    )""")
    c.execute("CREATE INDEX IF NOT EXISTS idx_skills_rank ON skills(rank)")
    c.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
    c.commit()
    return c


def _meta(c) -> dict:
    try:
        return dict(c.execute("SELECT key, value FROM meta").fetchall())
    except Exception:
        return {}


def _set_meta(c, key, value):
    c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)",
              (key, str(value)))


def status() -> dict:
    c = _conn()
    try:
        count = c.execute("SELECT count(*) FROM skills").fetchone()[0]
        meta = _meta(c)
    finally:
        c.close()
    return {
        "count": count,
        "building": _BUILD["building"],
        "done_files": int(meta.get("done_files") or _BUILD["done_files"] or 0),
        "total_files": int(meta.get("total_files") or _BUILD["total_files"] or 0),
        "built_at": float(meta["built_at"]) if meta.get("built_at") else None,
        "error": _BUILD["error"] or meta.get("error"),
    }


def categories() -> list:
    c = _conn()
    try:
        rows = c.execute(
            "SELECT DISTINCT category FROM skills "
            "WHERE category IS NOT NULL AND category != '' "
            "ORDER BY category").fetchall()
    finally:
        c.close()
    return [r[0] for r in rows]


def build(force: bool = False) -> dict:
    with _LOCK:
        if _BUILD["building"]:
            return status()
        _BUILD.update({"building": True, "error": None})
    threading.Thread(target=_run_build, args=(force,), daemon=True).start()
    return status()


def _parse_skill_url(url: str):
    m = re.match(r"https?://skillmd\.com/skills/([^/]+)/([^/?#]+)", url)
    if not m:
        return None
    owner = unquote(m.group(1))
    skill = unquote(m.group(2))
    if skill.endswith(".md"):
        skill = skill[:-3]
    if not owner or not skill:
        return None
    return owner, skill


def _run_build(force: bool):
    c = None
    try:
        c = _conn()
        meta = _meta(c)
        if force:
            c.execute("DELETE FROM skills")
            c.execute("DELETE FROM meta")
            c.commit()
            done_files, rank = 0, 0
        else:
            done_files = int(meta.get("done_files") or 0)
            rank = int(meta.get("rank") or 0)
        with httpx.Client(timeout=90, follow_redirects=True,
                          headers={"User-Agent": "llama-rpc-farm-addons"}) as http:
            idx = http.get(SITEMAP_INDEX)
            idx.raise_for_status()
            locs = re.findall(r"<loc>(.*?)</loc>", idx.text)
            files = [u for u in locs if "/sitemaps/priority-" in u]
            _BUILD["total_files"] = len(files)
            _set_meta(c, "total_files", len(files))
            c.commit()
            for i, url in enumerate(files[done_files:], start=done_files):
                try:
                    r = http.get(url)
                    r.raise_for_status()
                except Exception:
                    done_files = i + 1
                    _set_meta(c, "done_files", done_files)
                    c.commit()
                    continue
                rows = []
                for loc in re.findall(r"<loc>(.*?)</loc>", r.text):
                    parsed = _parse_skill_url(loc)
                    if not parsed:
                        continue
                    owner, skill = parsed
                    slug = f"{owner}/{skill}"
                    rows.append((
                        slug, skill, owner, skill, rank,
                        f"https://api.skillmd.com/api/skills/"
                        f"{owner}/{skill}/raw",
                        f"https://skillmd.com/skills/{owner}/{skill}",
                    ))
                    rank += 1
                if rows:
                    c.executemany(
                        "INSERT OR IGNORE INTO skills"
                        "(slug, name, owner, skill, rank, raw_url, page_url) "
                        "VALUES(?,?,?,?,?,?,?)", rows)
                done_files = i + 1
                _set_meta(c, "done_files", done_files)
                _set_meta(c, "rank", rank)
                c.commit()
                _BUILD["done_files"] = done_files
                _BUILD["total_files"] = len(files)
        _set_meta(c, "built_at", time.time())
        c.commit()
        _enrich_from_catalog(c)
    except Exception as e:
        _BUILD["error"] = str(e)[:500]
        try:
            _set_meta(c, "error", _BUILD["error"])
            c.commit()
        except Exception:
            pass
    finally:
        if c is not None:
            c.close()
        _BUILD["building"] = False


def _enrich_from_catalog(c):
    """Seed descriptions/verified/category from the cached SkillMD listing."""
    from . import config
    path = os.path.join(config.config_dir(), "skills_catalog.json.gz")
    try:
        with gzip.open(path, "rt", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return
    items = data.get("items") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return
    for it in items:
        slug = (it or {}).get("slug")
        if not slug:
            continue
        c.execute(
            "UPDATE skills SET description=?, verified=?, category=?, name=? "
            "WHERE slug=?",
            ((it.get("description") or ""), 1 if it.get("verified") else 0,
             (it.get("category") or ""), (it.get("name") or ""), slug))
    c.commit()


def query(q: str = "", page: int = 1, per_page: int = 20,
          verified: bool = False, category: str = "") -> dict:
    page = max(1, int(page or 1))
    per_page = max(1, min(int(per_page or 20), 100))
    where, params = [], []
    if q:
        like = "%" + q.lower() + "%"
        where.append("(lower(slug) LIKE ? OR lower(name) LIKE ? "
                     "OR lower(description) LIKE ?)")
        params += [like, like, like]
    if verified:
        where.append("verified=1")
    if category:
        where.append("category=?")
        params.append(category)
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    c = _conn()
    try:
        total = c.execute("SELECT count(*) FROM skills" + clause,
                          params).fetchone()[0]
        rows = c.execute(
            "SELECT slug, name, owner, skill, verified, category, description, "
            "raw_url, page_url FROM skills" + clause +
            " ORDER BY rank LIMIT ? OFFSET ?",
            params + [per_page, (page - 1) * per_page]).fetchall()
    finally:
        c.close()
    items = [{
        "source": "skillmd",
        "slug": r[0],
        "name": r[1] or r[3],
        "owner": r[2],
        "description": r[6] or "",
        "verified": bool(r[4]),
        "category": r[5] or "",
        "raw_url": r[7],
        "page_url": r[8],
    } for r in rows]
    return {"items": items, "total": total, "page": page,
            "per_page": per_page}
