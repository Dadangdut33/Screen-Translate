"""Tests for semantic versioning of the package."""

from __future__ import annotations

import re


def test_version_is_string() -> None:
    """__version__ must be a non-empty string."""
    from screen_translate import __version__

    assert isinstance(__version__, str)
    assert len(__version__) > 0


def test_version_semver() -> None:
    """__version__ must match a MAJOR.MINOR.PATCH semver pattern."""
    from screen_translate import __version__

    pattern = re.compile(r"^\d+\.\d+\.\d+")
    assert pattern.match(__version__), f"Non-semver version: {__version__!r}"


def test_bump_version_resolve_and_update_files(tmp_path) -> None:
    """scripts/bump_version.py resolves semver bumps and updates all version files."""
    import pytest

    from scripts.bump_version import bump_version, resolve_next_version

    assert resolve_next_version("3.0.1", "patch") == "3.0.2"
    assert resolve_next_version("3.0.1", "minor") == "3.1.0"
    assert resolve_next_version("3.0.1", "major") == "4.0.0"
    assert resolve_next_version("3.0.1", "v3.2.5") == "3.2.5"
    with pytest.raises(ValueError, match="Invalid target"):
        resolve_next_version("3.0.1", "invalid")

    (tmp_path / "pyproject.toml").write_text('[project]\nname = "screen-translate"\nversion = "3.0.1"\n', encoding="utf-8")
    (tmp_path / "version.txt").write_text("3.0.1", encoding="utf-8")
    iss_path = tmp_path / "packaging" / "windows" / "screen_translate.iss"
    iss_path.parent.mkdir(parents=True)
    iss_path.write_text('#ifndef AppVersion\n  #define AppVersion "3.0.1"\n#endif\n', encoding="utf-8")
    changelog_path = tmp_path / "screen_translate" / "assets" / "Changelog.txt"
    changelog_path.parent.mkdir(parents=True)
    changelog_path.write_text(
        "# Changelog\nLatest V3.0.1\n\n[V3.0.1 Old]\n- Old note\n",
        encoding="utf-8",
    )

    assert bump_version(tmp_path, "minor", notes=["New feature"], run_lock=False, dry_run=True) == "3.1.0"
    assert (tmp_path / "version.txt").read_text(encoding="utf-8") == "3.0.1"

    new_ver = bump_version(
        tmp_path,
        "minor",
        title="Minor Release",
        notes=["New feature", "Bug fix"],
        run_lock=False,
    )
    assert new_ver == "3.1.0"
    assert 'version = "3.1.0"' in (tmp_path / "pyproject.toml").read_text(encoding="utf-8")
    assert (tmp_path / "version.txt").read_text(encoding="utf-8") == "3.1.0"
    assert '#define AppVersion "3.1.0"' in iss_path.read_text(encoding="utf-8")
    changelog = changelog_path.read_text(encoding="utf-8")
    assert "Latest V3.1.0" in changelog
    assert "[V3.1.0 Minor Release]\n- New feature\n- Bug fix\n\n[V3.0.1 Old]" in changelog


def test_frozen_version_prefers_bundled_pyproject_over_stale_metadata(monkeypatch, tmp_path) -> None:
    import screen_translate

    meipass = tmp_path / "_internal"
    meipass.mkdir()
    (meipass / "pyproject.toml").write_text(
        '[project]\nname = "screen-translate"\nversion = "3.1.0"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(screen_translate.sys, "frozen", True, raising=False)
    monkeypatch.setattr(screen_translate.sys, "_MEIPASS", str(meipass), raising=False)
    monkeypatch.setattr(screen_translate, "version", lambda _name: "3.0.1")

    assert screen_translate._resolve_version() == "3.1.0"
