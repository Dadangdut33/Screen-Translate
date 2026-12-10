"""Developer helper to bump the project version, lockfile, and changelog."""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tomllib
from pathlib import Path

_SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
_PYPROJECT_VERSION_RE = re.compile(r'(?m)^(version\s*=\s*")[^"]+(")')
_ISS_VERSION_RE = re.compile(r'(?m)^(\s*#define\s+AppVersion\s+")[^"]+(")')
_LATEST_HEADER_RE = re.compile(r"(?m)^Latest\s+V[^\r\n]+$")
_FIRST_ENTRY_RE = re.compile(r"(?m)^\[V[^\]]+\]")


def read_current_version(repo_root: Path) -> str:
    """Read the current project version from pyproject.toml."""
    data = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    version = str(data.get("project", {}).get("version", "")).strip()
    if not _SEMVER_RE.match(version):
        raise ValueError(f"Unsupported version format in pyproject.toml: {version!r}")
    return version


def resolve_next_version(current: str, target: str) -> str:
    """Compute the next MAJOR.MINOR.PATCH version from a bump keyword or explicit version."""
    match = _SEMVER_RE.match(current.strip())
    if not match:
        raise ValueError(f"Current version is not MAJOR.MINOR.PATCH: {current!r}")
    major, minor, patch = (int(part) for part in match.groups())

    cleaned = target.strip()
    lowered = cleaned.lower()
    if lowered == "patch":
        return f"{major}.{minor}.{patch + 1}"
    if lowered == "minor":
        return f"{major}.{minor + 1}.0"
    if lowered == "major":
        return f"{major + 1}.0.0"

    explicit = cleaned.removeprefix("v").removeprefix("V")
    if not _SEMVER_RE.match(explicit):
        raise ValueError(
            f"Invalid target {target!r}. Expected patch, minor, major, or X.Y.Z."
        )
    return explicit


def _replace_once(text: str, pattern: re.Pattern[str], replacement: str, label: str) -> str:
    updated, count = pattern.subn(replacement, text, count=1)
    if count != 1:
        raise ValueError(f"Could not locate version pattern in {label}.")
    return updated


def collect_notes_since_last_tag(repo_root: Path) -> list[str]:
    """Collect commit subjects since the latest v* tag, or return a placeholder bullet."""
    tag_res = subprocess.run(
        ["git", "describe", "--tags", "--abbrev=0", "--match", "v[0-9]*"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    rev_range = f"{tag_res.stdout.strip()}..HEAD" if tag_res.returncode == 0 and tag_res.stdout.strip() else "HEAD"
    log_res = subprocess.run(
        ["git", "log", rev_range, "--no-merges", "--pretty=format:%s"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if log_res.returncode != 0:
        return ["Describe changes here"]
    notes = [
        line.strip()
        for line in log_res.stdout.splitlines()
        if line.strip() and not line.strip().lower().startswith("chore(release):")
    ]
    return notes or ["Describe changes here"]


def format_changelog(existing: str, version: str, title: str, notes: list[str]) -> str:
    """Insert a new changelog section at the top of screen_translate/assets/Changelog.txt."""
    updated = _replace_once(
        existing,
        _LATEST_HEADER_RE,
        f"Latest V{version}",
        "screen_translate/assets/Changelog.txt",
    )
    clean_notes = [note.lstrip("- ").strip() for note in notes if note.strip()] or [
        "Describe changes here"
    ]
    bullets = "\n".join(f"- {note}" for note in clean_notes)
    section = f"[V{version} {title.strip() or 'Release'}]\n{bullets}\n\n"
    match = _FIRST_ENTRY_RE.search(updated)
    if match is None:
        sep = "\n\n" if not updated.endswith("\n\n") else ""
        return f"{updated.rstrip()}{sep}{section}"
    return f"{updated[: match.start()]}{section}{updated[match.start() :]}"


def bump_version(
    repo_root: Path,
    target: str,
    *,
    title: str = "Release",
    notes: list[str] | None = None,
    update_changelog: bool = True,
    run_lock: bool = True,
    dry_run: bool = False,
) -> str:
    """Update version files, optionally update Changelog.txt and uv.lock, and return the new version."""
    current = read_current_version(repo_root)
    next_version = resolve_next_version(current, target)

    pyproject_path = repo_root / "pyproject.toml"
    pyproject_text = _replace_once(
        pyproject_path.read_text(encoding="utf-8"),
        _PYPROJECT_VERSION_RE,
        rf"\g<1>{next_version}\g<2>",
        "pyproject.toml",
    )

    iss_path = repo_root / "packaging" / "windows" / "screen_translate.iss"
    iss_text = _replace_once(
        iss_path.read_text(encoding="utf-8"),
        _ISS_VERSION_RE,
        rf"\g<1>{next_version}\g<2>",
        "packaging/windows/screen_translate.iss",
    )

    changelog_path = repo_root / "screen_translate" / "assets" / "Changelog.txt"
    changelog_text: str | None = None
    resolved_notes = notes if notes is not None else collect_notes_since_last_tag(repo_root)
    if update_changelog and changelog_path.is_file():
        changelog_text = format_changelog(
            changelog_path.read_text(encoding="utf-8"),
            next_version,
            title,
            resolved_notes,
        )

    if dry_run:
        print(f"Would bump version: {current} -> {next_version}")
        if changelog_text is not None:
            preview = "\n".join(changelog_text.splitlines()[: 6 + len(resolved_notes)])
            print(f"\nChangelog preview:\n{preview}")
        return next_version

    pyproject_path.write_text(pyproject_text, encoding="utf-8")
    (repo_root / "version.txt").write_text(next_version, encoding="utf-8")
    iss_path.write_text(iss_text, encoding="utf-8")
    if changelog_text is not None:
        changelog_path.write_text(changelog_text, encoding="utf-8")

    if run_lock:
        subprocess.run(["uv", "lock"], cwd=repo_root, check=True)

    return next_version


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for bumping version files."""
    parser = argparse.ArgumentParser(
        description="Bump Screen Translate version across project files, uv.lock, and Changelog.txt."
    )
    parser.add_argument(
        "target",
        help="Bump kind (patch, minor, major) or explicit version (e.g. 3.1.0 or v3.1.0).",
    )
    parser.add_argument(
        "--title",
        default="Release",
        help="Short title for the new Changelog.txt heading (default: 'Release').",
    )
    parser.add_argument(
        "--note",
        action="append",
        dest="notes",
        help="Changelog bullet line (repeatable). Defaults to git commits since the latest v* tag.",
    )
    parser.add_argument(
        "--no-changelog",
        action="store_true",
        help="Skip updating screen_translate/assets/Changelog.txt.",
    )
    parser.add_argument(
        "--no-lock",
        action="store_true",
        help="Skip running 'uv lock'.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview the version bump without writing files or running uv lock.",
    )
    args = parser.parse_args(argv)

    repo_root = Path(__file__).resolve().parent.parent
    next_version = bump_version(
        repo_root,
        args.target,
        title=args.title,
        notes=args.notes,
        update_changelog=not args.no_changelog,
        run_lock=not args.no_lock,
        dry_run=args.dry_run,
    )
    if not args.dry_run:
        print(f"Bumped version to {next_version}")
        print(f"Next: review git diff, commit, and tag v{next_version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
