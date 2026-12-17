"""Generate draft GitHub release notes, SHA256SUMS, and staged assets for CI."""

from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

_COMMIT_RE = re.compile(
    r"^(feat|fix|refactor|docs|perf|test|build|chore)(?:\([^)]*\))?!?:\s*(.*)$",
    re.IGNORECASE,
)
_COMMIT_LABELS: dict[str, str] = {
    "feat": "Feature",
    "fix": "Fix",
    "refactor": "Refactor",
    "docs": "Docs",
    "perf": "Performance",
    "test": "Test",
    "build": "Build",
    "chore": "Maintenance",
}

_GROUP_ORDER: tuple[str, ...] = (
    "windows",
    "macos",
    "linux",
    "python",
    "other",
)
_GROUP_HEADINGS: dict[str, str] = {
    "windows": "### Windows",
    "macos": "### macOS",
    "linux": "### Linux",
    "python": "### Python Package (pipx / uvx / pip)",
    "other": "### Additional Downloads",
}


def _git(*args: str) -> str:
    res = subprocess.run(["git", *args], capture_output=True, text=True, check=False)
    return res.stdout.strip() if res.returncode == 0 else ""


def _previous_tag(tag: str) -> str:
    prev = _git("describe", "--tags", "--abbrev=0", "--match", "v[0-9]*", f"{tag}^")
    if prev:
        return prev
    return _git("describe", "--tags", "--abbrev=0", "--match", "v[0-9]*")


def _human_size(num_bytes: int) -> str:
    if num_bytes >= 1_000_000:
        return f"{num_bytes / 1_000_000:.2f} MB"
    if num_bytes >= 1_000:
        return f"{num_bytes / 1_000:.1f} KB"
    return f"{num_bytes} B"


def _sha256(file_path: Path) -> str:
    digest = hashlib.sha256()
    with file_path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _classify_asset(file_path: Path) -> str:
    low = file_path.name.lower()
    if low.endswith(".whl") or low.startswith("screen_translate-"):
        return "python"
    if "windows" in low or low.endswith(".exe"):
        return "windows"
    if "macos" in low or "darwin" in low or low.endswith(".dmg"):
        return "macos"
    if "linux" in low or low.endswith(".deb") or low.endswith(".appimage"):
        return "linux"
    return "other"


def _commit_bullet(subject: str) -> str:
    m = _COMMIT_RE.match(subject.strip())
    if not m:
        return f"- {subject.strip()}"
    label = _COMMIT_LABELS.get(m.group(1).lower(), "Change")
    summary = m.group(2).strip()
    if summary:
        summary = summary[0].upper() + summary[1:]
    return f"- **{label}**: {summary}"


_CHANGELOG_SECTION_RE = re.compile(
    r"(?m)^\[V(?P<version>\d+\.\d+\.\d+)(?:\s+(?P<title>[^\]]*))?\]\s*$",
    re.IGNORECASE,
)
_BUMP_COMMIT_RE = re.compile(
    r"^(?:chore\(release\):\s*)?bump version to\s",
    re.IGNORECASE,
)


def _extract_whats_new(
    tag: str,
    changelog_path: Path | None = None,
) -> tuple[str, list[str]]:
    """Extract the release title and bullet points for *tag* from Changelog.txt."""
    path = (
        changelog_path
        if changelog_path is not None
        else Path(__file__).resolve().parent.parent
        / "screen_translate"
        / "assets"
        / "Changelog.txt"
    )
    if not path.is_file():
        return "", []

    target_version = tag.strip().lstrip("vV")
    text = path.read_text(encoding="utf-8")
    matches = list(_CHANGELOG_SECTION_RE.finditer(text))
    for idx, match in enumerate(matches):
        if match.group("version").strip() != target_version:
            continue
        title = (match.group("title") or "").strip()
        start = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        bullets: list[str] = []
        for raw_line in text[start:end].splitlines():
            line = raw_line.strip()
            if not line:
                continue
            bullets.append(line if line.startswith("- ") else f"- {line.lstrip('- ').strip()}")
        return title, bullets
    return "", []


def _format_whats_new(
    tag: str,
    commits: list[str],
    changelog_path: Path | None = None,
) -> list[str]:
    """Build the `# What's New` markdown block from Changelog.txt or fallback commit highlights."""
    title, bullets = _extract_whats_new(tag, changelog_path=changelog_path)
    section: list[str] = ["# What's New", ""]
    if bullets:
        if title and title.lower() != "release":
            section.extend([f"### {title}", ""])
        section.extend(bullets)
        section.append("")
        return section

    highlights: list[str] = []
    for subject in commits:
        m = _COMMIT_RE.match(subject.strip())
        if m and m.group(1).lower() in {"feat", "fix"}:
            highlights.append(_commit_bullet(subject))
    if highlights:
        section.extend(highlights)
    else:
        section.append("- Maintenance and stability improvements.")
    section.append("")
    return section


def generate_release_notes(
    tag: str,
    repository: str,
    artifacts_dir: Path,
    output_dir: Path,
    *,
    changelog_path: Path | None = None,
) -> Path:
    """Stage release assets, write SHA256SUMS, and generate markdown release notes."""
    artifacts_root = artifacts_dir.resolve()
    output_root = output_dir.resolve()
    assets_root = output_root / "assets"
    notes_path = output_root / "release-notes.md"

    if output_root.exists():
        shutil.rmtree(output_root)
    assets_root.mkdir(parents=True, exist_ok=True)

    files = sorted(p for p in artifacts_root.rglob("*") if p.is_file())
    if not files:
        raise RuntimeError(f"No release assets found in {artifacts_root}")

    staged: list[dict[str, object]] = []
    seen_names: dict[str, str] = {}
    wheel_name: str | None = None

    for file_path in files:
        digest = _sha256(file_path)
        name = file_path.name
        if seen_names.get(name) == digest:
            continue
        if name in seen_names:
            stem = file_path.stem
            suffix = file_path.suffix
            idx = 2
            while f"{stem}-{idx}{suffix}" in seen_names:
                idx += 1
            name = f"{stem}-{idx}{suffix}"
        dest = assets_root / name
        shutil.copy2(file_path, dest)
        seen_names[name] = digest
        group = _classify_asset(dest)
        if name.endswith(".whl") and wheel_name is None:
            wheel_name = name
        staged.append(
            {
                "name": name,
                "group": group,
                "size": dest.stat().st_size,
                "sha256": digest,
            }
        )

    sums_lines = [f"{item['sha256']}  {item['name']}" for item in staged]
    (assets_root / "SHA256SUMS").write_text(
        "\n".join(sums_lines) + "\n", encoding="utf-8"
    )

    prev_tag = _previous_tag(tag)
    commit_range = (
        f"{prev_tag}..{tag}" if prev_tag and prev_tag != tag else "HEAD~20..HEAD"
    )
    raw_commits = _git("log", "--no-merges", "--format=%s", commit_range)
    commits = [
        ln
        for ln in raw_commits.splitlines()
        if ln.strip() and not _BUMP_COMMIT_RE.match(ln.strip())
    ]
    changelog = (
        "\n".join(_commit_bullet(c) for c in commits)
        if commits
        else "- No changelog entries were found."
    )

    lines: list[str] = [
        *_format_whats_new(tag, commits, changelog_path=changelog_path),
        "## Changelog",
        "",
        changelog,
        "",
        f"## Downloads — {tag}",
        "",
        f"> Built automatically via [GitHub Actions](https://github.com/{repository}/blob/master/.github/workflows/build.yml).",
        "",
        "[![Download Screen Translate](https://a.fsdn.com/con/app/sf-download-button)](https://sourceforge.net/projects/screen-translate/files/latest/download)",
        "",
    ]

    if wheel_name:
        whl_url = f"https://github.com/{repository}/releases/download/{quote(tag)}/{quote(wheel_name)}"
        lines.extend(
            [
                "### Quick Install (pipx / uvx — Python 3.14)",
                "",
                "```bash",
                f'pipx install --python 3.14 "{whl_url}"',
                "# or with uv:",
                f'uv tool install --python 3.14 "{whl_url}"',
                "```",
                "",
            ]
        )

    git_repo_url = f"git+https://github.com/{repository}.git"
    lines.extend(
        [
            "### Latest commit (pipx / uvx)",
            "",
            "Install or run directly from the latest commit (in-app update checker will track new commits on `master` instead of tagged releases):",
            "",
            "```bash",
            f'pipx install --python 3.14 "{git_repo_url}"',
            "# or run/install with uv:",
            f'uvx --python 3.14 --from "{git_repo_url}" screen-translate',
            f'uv tool install --python 3.14 "{git_repo_url}"',
            "```",
            "",
        ]
    )

    grouped: dict[str, list[dict[str, object]]] = {}
    for item in staged:
        grouped.setdefault(str(item["group"]), []).append(item)

    for group in _GROUP_ORDER:
        items = grouped.get(group)
        if not items:
            continue
        lines.extend(
            [
                _GROUP_HEADINGS.get(group, "### Additional Downloads"),
                "",
                "| File | Size | SHA256 |",
                "|------|------|--------|",
            ]
        )
        for item in sorted(items, key=lambda x: str(x["name"])):
            fname = str(item["name"])
            dl_url = f"https://github.com/{repository}/releases/download/{quote(tag)}/{quote(fname)}"
            lines.append(
                f"| [{fname}]({dl_url}) | {_human_size(int(item['size']))} | `{item['sha256']}` |"
            )
        lines.append("")

    if prev_tag and prev_tag != tag:
        lines.append(
            f"**Full Changelog**: https://github.com/{repository}/compare/{prev_tag}...{tag}"
        )
        lines.append("")

    notes_path.write_text("\n".join(lines), encoding="utf-8")
    return notes_path


def main(argv: list[str]) -> int:
    if len(argv) != 5:
        print(
            "Usage: python scripts/generate_release_notes.py <tag> <owner/repo> <artifacts-dir> <output-dir>",
            file=sys.stderr,
        )
        return 1
    _, tag, repository, artifacts_dir, output_dir = argv
    notes_path = generate_release_notes(
        tag, repository, Path(artifacts_dir), Path(output_dir)
    )
    print(f"Generated draft release notes at {notes_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
