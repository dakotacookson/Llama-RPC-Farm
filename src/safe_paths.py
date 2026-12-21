"""Build file paths from request input without leaving the intended folder.

Every path that comes from a request (a slug, a file name, a relative path, a
folder an admin typed) goes through one of these before it touches the disk.
Each resolves the path (symlinks and '..' included) and returns it only if it
is still inside the allowed folder, so a crafted name can never reach another
part of the filesystem. Callers get ValueError otherwise.
"""

from __future__ import annotations

import os
from collections.abc import Iterable


class UnsafePath(ValueError):
    """The requested path is outside the folder it must stay in."""


def under(base: str, *parts: str) -> str:
    """Resolve base/parts and return it if it stays inside base.

    under(store, slug) and under(store, slug, "SKILL.md") both refuse a
    slug like '../../etc'. base itself is returned for an empty relative path.
    """
    root = os.path.realpath(base)
    path = os.path.realpath(os.path.join(root, *[str(p) for p in parts]))
    if path.startswith(root + os.sep):
        return path
    if path == root:
        return root
    raise UnsafePath("path is outside its folder")


def within(path: str, roots: Iterable[str]) -> str:
    """Resolve an absolute (or ~) path and return it if it is inside one of roots."""
    path = os.path.realpath(os.path.expanduser(str(path)))
    for r in roots:
        if not r:
            continue
        root = os.path.realpath(os.path.expanduser(str(r)))
        if path.startswith(root + os.sep):
            return path
        if path == root:
            return root
    raise UnsafePath("path is outside the allowed folders")


def local_import_roots() -> list[str]:
    """Folders an admin may import skills/prompts/plugins from on the farm host:
    their home folder, the farm's data folder and the model store roots."""
    roots = [os.path.expanduser("~")]
    try:
        from runtime_paths import data_dir
        roots.append(data_dir())
    except Exception:  # noqa: BLE001
        pass
    try:
        import path_resolver
        for name in (path_resolver._load_stores() or {}):
            roots.append(path_resolver.resolve_local(path_resolver.PREFIX + str(name)))
    except Exception:  # noqa: BLE001
        pass
    return [r for r in roots if r]


def model_roots() -> list[str]:
    """Folders model files may be read from on this host: the import roots
    plus every local machine's own model folder (sync mode) and the farm's
    models directory."""
    roots = local_import_roots()
    try:
        import config_loader as cfg
        import local_node
        import model_sync
        for m in cfg.machines.all():
            if local_node.is_local(m):
                roots.extend(model_sync.store_roots_for(m))
        roots.append(cfg.MODELS_DIR)
    except Exception:  # noqa: BLE001
        pass
    return [r for r in roots if r]
