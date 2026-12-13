"""Reuse parsed OCR catalogs until their backing files change."""

import json
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=32)
def _parse_revision[Catalog](
    path: Path, revision: tuple[int, int, int, int], parse: Callable[[object, str], Catalog], engine: str
) -> Catalog:
    return parse(json.loads(path.read_text(encoding="utf-8")), engine)


def read_catalog[Catalog](path: Path, parse: Callable[[object, str], Catalog], engine: str = "") -> Catalog | None:
    """Read a parsed snapshot, detecting atomic replacements and external edits."""
    try:
        stat = path.stat()
        revision = (stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        return _parse_revision(path, revision, parse, engine)
    except (OSError, ValueError):
        return None
