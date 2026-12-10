"""Screen-Translate: screen OCR and translation desktop application."""

from __future__ import annotations

import logging
import re
import sys
import tomllib
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

__all__ = ["__version__"]

_logger = logging.getLogger(__name__)
_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+")


def _read_pyproject_version(path: Path) -> str | None:
    """Return ``project.version`` from a ``pyproject.toml`` file if valid."""
    try:
        if not path.is_file():
            return None
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        val = str(data.get("project", {}).get("version", "")).strip()
        return val if val else None
    except Exception:
        return None


def _resolve_version() -> str:
    """Resolve the active application version for frozen and package installs."""
    if getattr(sys, "frozen", False):
        candidates: list[Path] = []
        meipass = str(getattr(sys, "_MEIPASS", "") or "").strip()
        if meipass:
            candidates.append(Path(meipass) / "pyproject.toml")
        exe_dir = Path(sys.executable).resolve().parent
        candidates.append(exe_dir / "_internal" / "pyproject.toml")
        candidates.append(exe_dir / "pyproject.toml")
        for candidate in candidates:
            bundled = _read_pyproject_version(candidate)
            if bundled:
                return bundled

    try:
        return version("screen-translate")
    except PackageNotFoundError:
        repo_pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
        return _read_pyproject_version(repo_pyproject) or "0.0.0+unknown"


__version__: str = _resolve_version()

if not _SEMVER_RE.match(__version__):
    _logger.warning("Non-semver version string detected: %s", __version__)
