"""Shared update-check and cross-OS in-app upgrade helpers."""

from __future__ import annotations

import importlib.metadata
import json
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests
import semver
from platformdirs import user_cache_dir
from PyQt6.QtCore import QObject, QProcess, QRunnable, pyqtSignal, pyqtSlot

from screen_translate import dev_flags

_RELEASES_URL = "https://github.com/Dadangdut33/Screen-Translate/releases"
_LATEST_RELEASE_API = (
    "https://api.github.com/repos/Dadangdut33/Screen-Translate/releases/latest"
)
_DEFAULT_OWNER_REPO = "Dadangdut33/Screen-Translate"
_REPO_GIT_URL = f"https://github.com/{_DEFAULT_OWNER_REPO}.git"
_COMMITS_API_TEMPLATE = "https://api.github.com/repos/{owner_repo}/commits/{ref}"
_HEX40_RE = re.compile(r"^[0-9a-fA-F]{40}$")
_CACHE_KEY_RE = re.compile(r"[^0-9A-Za-z._-]+")
_UPDATE_META_FILENAME = "download_meta.json"
logger = logging.getLogger(__name__)


def update_cache_directory() -> Path:
    """Return the persistent directory used to cache downloaded update installers/archives."""
    return Path(user_cache_dir("screen-translate", "Dadangdut33")) / "updates"


def _sanitize_cache_key(version: str) -> str:
    cleaned = _CACHE_KEY_RE.sub("_", str(version or "").strip()).strip("._")
    return cleaned or "latest"


def version_update_cache_dir(version: str) -> Path:
    """Return the per-version persistent cache/staging folder for *version*."""
    return update_cache_directory() / _sanitize_cache_key(version)


def find_cached_upgrade_asset(
    latest_version: str,
    asset_name: str,
    download_url: str = "",
) -> Path | None:
    """Return a validated cached download for *latest_version* / *asset_name*, if present."""
    if not latest_version or not asset_name:
        return None
    cache_dir = version_update_cache_dir(latest_version)
    meta_path = cache_dir / _UPDATE_META_FILENAME
    archive_path = cache_dir / asset_name
    if not meta_path.is_file() or not archive_path.is_file():
        return None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(meta, dict) or not meta.get("completed"):
        return None
    if str(meta.get("asset_name") or "") != asset_name:
        return None
    saved_url = str(meta.get("download_url") or "")
    if download_url and saved_url and saved_url != download_url:
        return None
    try:
        actual_size = int(archive_path.stat().st_size)
    except OSError:
        return None
    if actual_size <= 0:
        return None
    recorded_size = int(meta.get("actual_size") or 0)
    expected_size = int(meta.get("expected_size") or 0)
    if recorded_size > 0 and actual_size != recorded_size:
        return None
    if expected_size > 0 and actual_size != expected_size:
        return None
    return archive_path


def _walk_dir_stats(root: Path) -> tuple[int, int]:
    """Return ``(total_bytes, file_count)`` for *root* without following symlinks."""
    if not root.exists():
        return (0, 0)
    total_bytes = 0
    file_count = 0
    for dirpath, _dirnames, filenames in os.walk(root, followlinks=False):
        for name in filenames:
            fp = Path(dirpath) / name
            try:
                if fp.is_symlink():
                    continue
                total_bytes += int(fp.stat().st_size)
                file_count += 1
            except OSError:
                continue
    return (total_bytes, file_count)


def _legacy_temp_upgrade_dirs() -> list[Path]:
    """Return any orphaned legacy ``st_upgrade_*`` directories in the system temp folder."""
    tmp_root = Path(tempfile.gettempdir())
    if not tmp_root.is_dir():
        return []
    found: list[Path] = []
    try:
        for entry in tmp_root.iterdir():
            if entry.is_dir() and not entry.is_symlink() and entry.name.startswith("st_upgrade_"):
                found.append(entry)
    except OSError:
        return []
    return found


def update_cache_stats() -> tuple[int, int]:
    """Return ``(total_bytes, file_count)`` across the persistent update cache and legacy temp dirs."""
    total_bytes, file_count = _walk_dir_stats(update_cache_directory())
    for legacy_dir in _legacy_temp_upgrade_dirs():
        b, c = _walk_dir_stats(legacy_dir)
        total_bytes += b
        file_count += c
    return (total_bytes, file_count)


def clear_update_cache() -> tuple[int, int]:
    """Delete all cached update downloads and orphaned staging dirs.

    Returns ``(removed_files, freed_bytes)``.
    """
    removed_files = 0
    freed_bytes = 0
    cache_root = update_cache_directory()
    if cache_root.is_dir():
        for child in list(cache_root.iterdir()):
            if child.is_symlink():
                continue
            if child.is_dir():
                b, c = _walk_dir_stats(child)
                try:
                    shutil.rmtree(child)
                    freed_bytes += b
                    removed_files += c
                except OSError:
                    continue
            elif child.is_file():
                try:
                    size = int(child.stat().st_size)
                    child.unlink()
                    freed_bytes += size
                    removed_files += 1
                except OSError:
                    continue
    for legacy_dir in _legacy_temp_upgrade_dirs():
        b, c = _walk_dir_stats(legacy_dir)
        try:
            shutil.rmtree(legacy_dir)
            freed_bytes += b
            removed_files += c
        except OSError:
            continue
    return (removed_files, freed_bytes)


def prune_obsolete_update_cache(current_version: str) -> tuple[int, int]:
    """Remove cached update directories for versions <= *current_version*."""
    cache_root = update_cache_directory()
    if not cache_root.is_dir():
        return (0, 0)
    try:
        cur_ver = semver.Version.parse(str(current_version).lstrip("vV"))
    except ValueError:
        return (0, 0)
    removed_files = 0
    freed_bytes = 0
    for child in list(cache_root.iterdir()):
        if not child.is_dir() or child.is_symlink():
            continue
        ver_str = child.name.lstrip("vV")
        meta_path = child / _UPDATE_META_FILENAME
        if meta_path.is_file():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(meta, dict) and meta.get("version"):
                    ver_str = str(meta["version"]).lstrip("vV")
            except (OSError, ValueError):
                pass
        try:
            cached_ver = semver.Version.parse(ver_str)
        except ValueError:
            continue
        if cached_ver <= cur_ver:
            b, c = _walk_dir_stats(child)
            try:
                shutil.rmtree(child)
                freed_bytes += b
                removed_files += c
            except OSError:
                continue
    return (removed_files, freed_bytes)


def _ps_quote(value: str) -> str:
    """Return a single-quoted PowerShell literal."""
    return "'" + value.replace("'", "''") + "'"


def _windows_updater_creationflags() -> int:
    """Return detached process-group flags compatible with hidden Win32 consoles."""
    return int(getattr(subprocess, "CREATE_NO_WINDOW", 0)) | int(
        getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    )


def _build_windows_updater_scripts(
    *,
    pid: int,
    staging_root: Path,
    wait_label: str,
    ps_action: str,
    bat_action: str,
    done_log: str,
) -> tuple[str, str]:
    """Build synchronized PowerShell and cmd.exe scripts that wait for *pid*, act, and clean up."""
    ps_body = (
        "$ErrorActionPreference = 'Stop'\n"
        "$logFile = Join-Path $env:TEMP 'screen-translate-updater.log'\n"
        "function Write-Log([string]$msg) {\n"
        "    Add-Content -LiteralPath $logFile -Value \"$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $msg\" -Encoding UTF8 -ErrorAction SilentlyContinue\n"
        "}\n"
        "try {\n"
        f"    Write-Log {_ps_quote(f'Waiting for Screen Translate PID {pid} ({wait_label})')}\n"
        "    for ($i = 0; $i -lt 60; $i++) {\n"
        f"        if (-not (Get-Process -Id {pid} -ErrorAction SilentlyContinue)) {{ break }}\n"
        "        Start-Sleep -Milliseconds 500\n"
        "    }\n"
        "    Start-Sleep -Milliseconds 500\n"
        f"{ps_action}"
        f"    Write-Log {_ps_quote(done_log)}\n"
        "} catch {\n"
        "    Write-Log \"ERROR: $_\"\n"
        "} finally {\n"
        "    Set-Location -LiteralPath $env:TEMP\n"
        f"    Remove-Item -LiteralPath {_ps_quote(str(staging_root))} -Recurse -Force -ErrorAction SilentlyContinue\n"
        "}\n"
    )
    bat_body = (
        "@echo off\r\n"
        "set tries=0\r\n"
        ":wait\r\n"
        f"tasklist /FI \"PID eq {pid}\" 2>NUL | find /I \"{pid}\" >NUL\r\n"
        "if errorlevel 1 goto run\r\n"
        "set /a tries+=1\r\n"
        "if %tries% GEQ 60 goto run\r\n"
        "ping -n 2 127.0.0.1 >NUL\r\n"
        "goto wait\r\n"
        ":run\r\n"
        f"{bat_action}"
        "cd /d \"%TEMP%\"\r\n"
        f"rmdir /S /Q \"{staging_root}\"\r\n"
    )
    return ps_body, bat_body


def _launch_windows_updater_script(
    staging_root: Path,
    *,
    ps_body: str,
    bat_body: str,
    stem: str,
) -> tuple[list[str], Path]:
    """Write and spawn the hidden Windows updater helper outside the app directory."""
    ps = shutil.which("powershell.exe") or shutil.which("pwsh.exe")
    if ps:
        script_path = staging_root / f"{stem}.ps1"
        script_path.write_text(ps_body, encoding="utf-8-sig")
        cmd = [
            ps,
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-WindowStyle",
            "Hidden",
            "-File",
            str(script_path),
        ]
    else:
        script_path = staging_root / f"{stem}.bat"
        script_path.write_text(bat_body, encoding="utf-8")
        cmd = ["cmd.exe", "/c", str(script_path)]

    logger.info("Launching Windows updater helper: %s", script_path.name)
    subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        cwd=tempfile.gettempdir(),
        creationflags=_windows_updater_creationflags(),
        close_fds=True,
    )
    return cmd, script_path


INNO_SILENT_UPGRADE_ARGS: tuple[str, ...] = (
    "/SP-",
    "/SILENT",
    "/SUPPRESSMSGBOXES",
    "/NORESTART",
    "/CLOSEAPPLICATIONS",
)


def launch_staged_upgrade(staged: Mapping[str, Any]) -> None:
    """Spawn a previously staged updater script outside the running application directory."""
    if staged.get("platform") == "win32":
        _launch_windows_updater_script(
            Path(staged["staging_root"]),
            ps_body=str(staged["ps_body"]),
            bat_body=str(staged["bat_body"]),
            stem=str(staged["stem"]),
        )
        return
    script_path = Path(staged["script_path"])
    subprocess.Popen(["/bin/sh", str(script_path)], start_new_session=True, close_fds=True)


@dataclass(frozen=True)
class GitInstallInfo:
    """Metadata describing a package installed directly from a git repository."""

    commit_id: str
    repo_url: str
    requested_revision: str = ""

    @property
    def short_sha(self) -> str:
        """Return the abbreviated 7-character commit SHA."""
        return self.commit_id[:7]


@dataclass(frozen=True)
class ReleaseMetadata:
    """Full metadata fetched for the latest GitHub release or commit."""

    version: str
    url: str
    title: str
    body: str = ""
    published_at: str = ""
    assets: tuple[dict[str, Any], ...] = ()
    is_commit: bool = False


def _github_owner_repo(repo_url: str) -> str:
    """Extract ``owner/repo`` from a GitHub HTTPS or SSH URL."""
    cleaned = repo_url.strip().rstrip("/")
    if cleaned.endswith(".git"):
        cleaned = cleaned[:-4]
    m = re.search(r"github\.com[:/]([^/]+/[^/]+)$", cleaned, re.IGNORECASE)
    return m.group(1) if m else _DEFAULT_OWNER_REPO


def _git_install_target(git_info: GitInstallInfo) -> str:
    """Return the pip/pipx/uv ``git+...`` target string for *git_info*."""
    base = git_info.repo_url.strip() or _REPO_GIT_URL
    if not base.startswith("git+"):
        base = f"git+{base}"
    rev = git_info.requested_revision.strip()
    if rev and not _HEX40_RE.match(rev):
        return f"{base}@{rev}"
    return base


def detect_git_install_info() -> GitInstallInfo | None:
    """Return PEP 610 git VCS metadata when installed from git (e.g. pipx/uvx)."""
    if getattr(sys, "frozen", False):
        return None
    try:
        dist = importlib.metadata.distribution("screen-translate")
        raw_direct = dist.read_text("direct_url.json")
    except Exception:
        return None
    if not raw_direct:
        return None
    try:
        data = json.loads(raw_direct)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    vcs_info = data.get("vcs_info")
    if not isinstance(vcs_info, dict):
        return None
    if str(vcs_info.get("vcs", "")).lower() != "git":
        return None
    commit_id = str(vcs_info.get("commit_id", "") or "").strip()
    if not commit_id:
        return None
    repo_url = str(data.get("url", "") or _REPO_GIT_URL).strip()
    requested_rev = str(vcs_info.get("requested_revision", "") or "").strip()
    return GitInstallInfo(
        commit_id=commit_id,
        repo_url=repo_url,
        requested_revision=requested_rev,
    )


class UpdateCheckSignals(QObject):
    """Signals emitted by the update-check worker."""

    finished = pyqtSignal(str, str, str)  # version, url, release title
    finished_with_assets = pyqtSignal(str, str, str, object)  # version, url, title, assets list
    finished_with_metadata = pyqtSignal(object)  # ReleaseMetadata
    error = pyqtSignal(str)


class UpdateCheckWorker(QRunnable):
    """Fetch the latest GitHub release (or commit for git installs) in a background thread."""

    def __init__(self, *, git_info: GitInstallInfo | None = None) -> None:
        super().__init__()
        self._git_info = git_info
        self.signals = UpdateCheckSignals()
        self.setAutoDelete(True)

    @staticmethod
    def _fetch_json(url: str) -> dict[str, Any]:
        request = urllib.request.Request(
            url,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": "screen-translate",
            },
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            payload = json.loads(response.read().decode("utf-8"))
        if not isinstance(payload, dict):
            raise RuntimeError("GitHub returned an unexpected response format.")
        return payload

    def _run_commit_check(self, git_info: GitInstallInfo) -> None:
        owner_repo = _github_owner_repo(git_info.repo_url)
        rev = git_info.requested_revision.strip()
        ref = rev if rev and not _HEX40_RE.match(rev) else "master"
        try:
            payload = self._fetch_json(
                _COMMITS_API_TEMPLATE.format(owner_repo=owner_repo, ref=ref)
            )
        except urllib.error.HTTPError as exc:
            if exc.code == 404 and ref == "master":
                ref = "main"
                payload = self._fetch_json(
                    _COMMITS_API_TEMPLATE.format(owner_repo=owner_repo, ref=ref)
                )
            else:
                raise

        sha = str(payload.get("sha", "")).strip()
        url = str(payload.get("html_url", "")).strip() or f"https://github.com/{owner_repo}/commits/{ref}"
        commit_obj = payload.get("commit")
        raw_msg = str(commit_obj.get("message", "")) if isinstance(commit_obj, dict) else ""
        summary = raw_msg.splitlines()[0].strip() if raw_msg.strip() else sha[:7]
        published_at = ""
        if isinstance(commit_obj, dict):
            committer = commit_obj.get("committer")
            author = commit_obj.get("author")
            if isinstance(committer, dict) and committer.get("date"):
                published_at = str(committer.get("date", "")).strip()
            elif isinstance(author, dict) and author.get("date"):
                published_at = str(author.get("date", "")).strip()
        if not sha:
            raise RuntimeError("Latest commit metadata was incomplete.")

        version = f"commit-{sha[:7]}"
        git_target = _git_install_target(git_info)
        assets: list[dict[str, str]] = [
            {
                "name": git_target,
                "download_url": git_target,
                "kind": "git_commit",
                "commit_sha": sha,
                "installed_sha": git_info.commit_id,
                "branch": ref,
            }
        ]
        meta = ReleaseMetadata(
            version=version,
            url=url,
            title=summary,
            body=raw_msg.strip(),
            published_at=published_at,
            assets=tuple(dict(a) for a in assets),
            is_commit=True,
        )
        self.signals.finished.emit(version, url, summary)
        self.signals.finished_with_assets.emit(version, url, summary, assets)
        self.signals.finished_with_metadata.emit(meta)

    @pyqtSlot()
    def run(self) -> None:
        try:
            git_info = self._git_info if self._git_info is not None else detect_git_install_info()
            if git_info is not None:
                self._run_commit_check(git_info)
                return

            payload = self._fetch_json(_LATEST_RELEASE_API)
            version = str(payload.get("tag_name", "")).strip()
            url = str(payload.get("html_url", "")).strip()
            title = str(payload.get("name", "") or version).strip()
            body = str(payload.get("body", "") or "").strip()
            published_at = str(payload.get("published_at", "") or "").strip()
            if not version or not url:
                raise RuntimeError("Latest release metadata was incomplete.")

            assets: list[dict[str, str]] = []
            for item in payload.get("assets") or []:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name", "")).strip()
                dl = str(item.get("browser_download_url", "")).strip()
                if name and dl:
                    assets.append({"name": name, "download_url": dl})

            meta = ReleaseMetadata(
                version=version,
                url=url,
                title=title,
                body=body,
                published_at=published_at,
                assets=tuple(dict(a) for a in assets),
                is_commit=False,
            )
            self.signals.finished.emit(version, url, title)
            self.signals.finished_with_assets.emit(version, url, title, assets)
            self.signals.finished_with_metadata.emit(meta)
        except urllib.error.URLError as exc:
            self.signals.error.emit(f"Could not reach GitHub: {exc.reason}")
        except Exception as exc:
            self.signals.error.emit(str(exc))


def releases_url() -> str:
    """Return the GitHub releases page URL."""
    return _RELEASES_URL


def parse_semver(value: str) -> semver.Version:
    """Parse a version string into a semver.Version object.

    A leading ``v`` is tolerated because GitHub tags often include it.
    """
    normalized = value.strip().lstrip("vV")
    return semver.Version.parse(normalized)


def is_newer_version(candidate: str, current: str) -> bool:
    """Return True when *candidate* is newer than *current*."""
    try:
        return parse_semver(candidate) > parse_semver(current)
    except ValueError:
        return False


def is_update_available(
    candidate: str,
    current: str,
    *,
    installed_commit: str | None = None,
    assets: Sequence[Mapping[str, Any]] | None = None,
) -> bool:
    """Return True when *candidate* represents a newer release version or commit."""
    if dev_flags.is_update_version_check_bypassed() and candidate.strip():
        logger.warning(
            "DEV_BYPASS_UPDATE_VERSION_CHECK (%s) is active; bypassing update check for %r vs %r",
            dev_flags.__name__,
            candidate,
            current,
        )
        return True
    if assets:
        for item in assets:
            if item.get("kind") == "git_commit":
                latest_sha = str(item.get("commit_sha", "") or "").strip().lower()
                cur_sha = (installed_commit or str(item.get("installed_sha", "") or "")).strip().lower()
                if not latest_sha:
                    return False
                if not cur_sha:
                    return True
                return not (latest_sha.startswith(cur_sha) or cur_sha.startswith(latest_sha))

    cleaned = candidate.strip()
    if cleaned.startswith("commit-"):
        remote_short = cleaned.removeprefix("commit-").strip().lower()
        cur_sha = (installed_commit or "").strip().lower()
        if not cur_sha:
            git_info = detect_git_install_info()
            cur_sha = git_info.commit_id.lower() if git_info is not None else ""
        if not remote_short or not cur_sha:
            return False
        return not (cur_sha.startswith(remote_short) or remote_short.startswith(cur_sha))

    return is_newer_version(candidate, current)


def detect_install_method() -> str:
    """Infer how the app was installed."""
    if getattr(sys, "frozen", False):
        return "Frozen executable"

    executable = Path(sys.executable)
    executable_text = str(executable).lower().replace("\\", "/")
    if "/uv/tools/" in executable_text or "/uv/archive-v0/" in executable_text:
        return "uv tool-managed package"
    if "pipx" in executable_text:
        return "pipx-managed package"

    repo_root = Path(__file__).resolve().parents[2]
    if (repo_root / ".git").exists() and (repo_root / "pyproject.toml").exists():
        return "Source checkout / editable install"

    return "Installed Python package"


def detect_run_method() -> str:
    """Infer how the current process was launched."""
    if getattr(sys, "frozen", False):
        return f"Executable: {Path(sys.executable).name}"

    argv0 = Path(sys.argv[0]).name if sys.argv else ""
    if argv0 == "screen-translate":
        return "Console script: screen-translate"
    if sys.argv and sys.argv[0].endswith("__main__.py"):
        return "Module: python -m screen_translate"
    return f"Python entrypoint: {argv0 or Path(sys.executable).name}"


def update_instructions(git_info: GitInstallInfo | None = None) -> str:
    """Return a short update guide based on the current install method."""
    method = detect_install_method()
    resolved_git = git_info if git_info is not None else detect_git_install_info()
    if resolved_git is not None:
        target = _git_install_target(resolved_git)
        if method == "uv tool-managed package":
            return f"Click Upgrade Now or run `uv tool install --force --reinstall \"{target}\"`."
        if method == "pipx-managed package":
            return f"Click Upgrade Now or run `pipx install --force \"{target}\"`."
        return f"Click Upgrade Now or run `pip install --upgrade --force-reinstall \"{target}\"`."
    if method == "Frozen executable":
        return (
            "Click Upgrade Now to download and replace your current app build automatically, "
            "or download the latest release archive from GitHub."
        )
    if method == "uv tool-managed package":
        return "Click Upgrade Now or run `uv tool install --force <RELEASE_WHEEL_URL>`."
    if method == "pipx-managed package":
        return "Click Upgrade Now or run `pipx install --force <RELEASE_WHEEL_URL>`."
    if method == "Source checkout / editable install":
        return "Click Upgrade Now (requires a clean git tree) or run `git pull && uv sync`."
    return "Click Upgrade Now or run `pip install -U <RELEASE_WHEEL_URL>` in the same Python environment."


def _is_windows_installer_install() -> bool:
    """Return True when running from an installed Windows build (e.g. Inno Setup)."""
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return False
    try:
        app_dir = Path(sys.executable).resolve().parent
        return any(app_dir.glob("unins*.exe"))
    except OSError:
        return False


def _is_archive_asset(name: str) -> bool:
    low = name.lower()
    return low.endswith((".zip", ".tar.gz", ".tgz", ".tar.xz", ".tar.bz2", ".tar"))


def _is_windows_installer_asset(name: str) -> bool:
    low = name.lower()
    return low.endswith((".exe", ".msi"))


def select_release_asset(
    assets: Sequence[Mapping[str, Any]],
    install_method: str,
    *,
    platform_name: str | None = None,
    machine: str | None = None,
    prefer_installer: bool | None = None,
) -> tuple[str, str] | None:
    """Pick the matching GitHub release asset ``(name, download_url)`` for *install_method*."""
    if not assets:
        return None

    if install_method in {"pipx-managed package", "uv tool-managed package", "Installed Python package"}:
        for asset in assets:
            if asset.get("kind") == "git_commit":
                return str(asset["name"]), str(asset["download_url"])
        for asset in assets:
            if str(asset["name"]).lower().endswith(".whl"):
                return str(asset["name"]), str(asset["download_url"])
        return None

    if install_method == "Frozen executable":
        plat = (platform_name or sys.platform).lower()
        arch = (machine or platform.machine()).lower()
        os_token = "windows" if plat == "win32" else ("macos" if plat == "darwin" else "linux")
        arch_tokens = (
            ("arm64", "aarch64")
            if arch in {"arm64", "aarch64"}
            else ("x64", "amd64", "x86_64")
        )
        candidates = [a for a in assets if os_token in str(a["name"]).lower()]
        if not candidates:
            return None
        arch_matches = [
            a for a in candidates if any(tok in str(a["name"]).lower() for tok in arch_tokens)
        ]
        pool = arch_matches or candidates

        if plat == "win32":
            want_installer = (
                prefer_installer
                if prefer_installer is not None
                else _is_windows_installer_install()
            )
            installers = [a for a in pool if _is_windows_installer_asset(str(a["name"]))]
            archives = [a for a in pool if str(a["name"]).lower().endswith(".zip")]
            ordered = (installers + archives) if want_installer else (archives + installers)
            chosen = ordered[0] if ordered else pool[0]
            return str(chosen["name"]), str(chosen["download_url"])

        archives = [a for a in pool if _is_archive_asset(str(a["name"]))]
        chosen = archives[0] if archives else pool[0]
        return str(chosen["name"]), str(chosen["download_url"])
    return None


def describe_upgrade_action(
    install_method: str,
    latest_version: str,
    asset: tuple[str, str] | None,
) -> str:
    """Return a clear confirmation description of what Upgrade Now will execute."""
    if install_method == "Frozen executable":
        asset_name = asset[0] if asset else "platform archive"
        cached = (
            find_cached_upgrade_asset(latest_version, asset[0], asset[1])
            if asset is not None
            else None
        )
        if cached is not None:
            size_mb = cached.stat().st_size / (1024 * 1024)
            if _is_windows_installer_asset(asset_name):
                return (
                    f"Use cached {asset_name} ({latest_version}, {size_mb:.1f} MB — already downloaded), "
                    "close Screen Translate, and launch the installer automatically."
                )
            return (
                f"Use cached {asset_name} ({latest_version}, {size_mb:.1f} MB — already downloaded), "
                "stage the new build, close Screen Translate, replace the current app bundle, "
                "and relaunch automatically."
            )
        if _is_windows_installer_asset(asset_name):
            return (
                f"Download {asset_name} ({latest_version}), close Screen Translate, "
                "and launch the installer automatically."
            )
        return (
            f"Download {asset_name} ({latest_version}), stage the new build, close Screen Translate, "
            "replace the current app bundle, and relaunch automatically."
        )
    is_git_target = bool(asset and str(asset[1]).startswith("git+"))
    if install_method == "uv tool-managed package":
        target = asset[0] if asset else "screen-translate"
        if is_git_target:
            return f"Reinstall your uv tool package from latest commit ({latest_version}) via {target}."
        return f"Upgrade your uv tool installation to {latest_version} using {target}."
    if install_method == "pipx-managed package":
        target = asset[0] if asset else "screen-translate"
        if is_git_target:
            return f"Reinstall your pipx package from latest commit ({latest_version}) via {target}."
        return f"Upgrade your pipx installation to {latest_version} using {target}."
    if install_method == "Source checkout / editable install":
        return (
            f"Pull the latest changes (`git pull --ff-only`) into this repository and sync dependencies "
            f"for {latest_version}. (Requires a clean working tree.)"
        )
    target = asset[0] if asset else "screen-translate"
    if is_git_target:
        return f"Reinstall the Python package from latest commit ({latest_version}) via pip ({target})."
    return f"Upgrade the installed Python package to {latest_version} via pip ({target})."


def restart_application() -> bool:
    """Spawn a detached copy of the current application so the caller can quit cleanly."""
    if getattr(sys, "frozen", False):
        return bool(QProcess.startDetached(sys.executable, sys.argv[1:]))
    args = ["-m", "screen_translate", *sys.argv[1:]]
    return bool(QProcess.startDetached(sys.executable, args))


class AppUpgradeSignals(QObject):
    """Signals emitted by AppUpgradeWorker."""

    progress = pyqtSignal(str)
    download_progress = pyqtSignal(str, int, int, float)  # stage, downloaded_bytes, total_bytes, speed_bps
    finished = pyqtSignal(bool, str, bool)  # ok, message, needs_exit_to_apply


class AppUpgradeWorker(QRunnable):
    """Perform an OS- and install-method-aware in-app upgrade off the GUI thread."""

    def __init__(
        self,
        latest_version: str,
        assets: Sequence[Mapping[str, Any]],
        *,
        install_method: str | None = None,
        defer_launch: bool = False,
    ) -> None:
        super().__init__()
        self.latest_version = latest_version
        self.assets: list[dict[str, Any]] = [dict(a) for a in assets]
        self.install_method = install_method or detect_install_method()
        self.defer_launch = bool(defer_launch)
        self.staged_upgrade: dict[str, Any] | None = None
        self.signals = AppUpgradeSignals()
        self.setAutoDelete(True)

    def _run_streaming(self, cmd: list[str], *, cwd: Path | None = None) -> None:
        self.signals.progress.emit(f"$ {' '.join(cmd)}")
        kwargs: dict[str, Any] = {
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
        }
        if cwd is not None:
            kwargs["cwd"] = str(cwd)
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen(cmd, **kwargs)
        assert proc.stdout is not None
        tail: list[str] = []
        for raw_line in proc.stdout:
            line = raw_line.strip()
            if line:
                tail.append(line)
                if len(tail) > 12:
                    tail.pop(0)
                self.signals.progress.emit(line)
        rc = proc.wait()
        if rc != 0:
            raise RuntimeError("\n".join(tail[-5:]) or f"Command exited with status {rc}.")

    def _upgrade_frozen(self) -> str:
        asset = select_release_asset(self.assets, "Frozen executable")
        if asset is None:
            raise RuntimeError(
                "No prebuilt release archive matching this OS/architecture was found in the latest GitHub release."
            )
        asset_name, download_url = asset
        staging_root = version_update_cache_dir(self.latest_version)
        staging_root.mkdir(parents=True, exist_ok=True)
        archive_path = staging_root / asset_name
        meta_path = staging_root / _UPDATE_META_FILENAME
        extract_dir = staging_root / "extracted"

        cached_path = find_cached_upgrade_asset(self.latest_version, asset_name, download_url)
        if cached_path is not None:
            final_size = int(cached_path.stat().st_size)
            self.signals.download_progress.emit("downloading", final_size, final_size, 0.0)
            self.signals.progress.emit(
                f"Using cached download {asset_name} ({final_size / (1024 * 1024):.1f} MB)."
            )
            logger.info("Reusing cached release asset %s (%d bytes)", asset_name, final_size)
        else:
            logger.info("Downloading release asset for upgrade: %s", asset_name)
            self.signals.progress.emit(f"Downloading {asset_name}…")
            self.signals.download_progress.emit("downloading", 0, 0, 0.0)
            dl_started = time.monotonic()
            part_path = staging_root / f"{asset_name}.part"
            try:
                with requests.get(download_url, stream=True, timeout=(15, 60), allow_redirects=True) as resp:
                    resp.raise_for_status()
                    total = int(resp.headers.get("content-length") or 0)
                    downloaded = 0
                    last_report = 0.0
                    with part_path.open("wb") as out:
                        for chunk in resp.iter_content(256 * 1024):
                            if not chunk:
                                continue
                            out.write(chunk)
                            downloaded += len(chunk)
                            now = time.monotonic()
                            if now - last_report >= 0.15:
                                last_report = now
                                elapsed = max(0.05, now - dl_started)
                                speed_bps = downloaded / elapsed
                                self.signals.download_progress.emit("downloading", downloaded, total, speed_bps)

                if not part_path.is_file() or part_path.stat().st_size == 0:
                    raise RuntimeError(f"Downloaded asset '{asset_name}' is empty. Please retry.")
                final_size = int(part_path.stat().st_size)
                if total > 0 and final_size != total:
                    raise RuntimeError(
                        f"Downloaded asset '{asset_name}' is incomplete ({final_size} of {total} bytes). Please retry."
                    )
                part_path.replace(archive_path)
                meta_payload = {
                    "version": self.latest_version,
                    "asset_name": asset_name,
                    "download_url": download_url,
                    "expected_size": total or final_size,
                    "actual_size": final_size,
                    "completed": True,
                }
                meta_path.write_text(json.dumps(meta_payload, indent=2), encoding="utf-8")
            except Exception:
                part_path.unlink(missing_ok=True)
                raise

            elapsed_total = max(0.05, time.monotonic() - dl_started)
            self.signals.download_progress.emit(
                "downloading",
                final_size,
                total or final_size,
                final_size / elapsed_total,
            )
            self.signals.progress.emit(f"Downloaded {asset_name} ({final_size / (1024 * 1024):.1f} MB).")
            logger.info(
                "Downloaded release asset %s (%d bytes)",
                asset_name,
                final_size,
            )

        if extract_dir.exists():
            shutil.rmtree(extract_dir, ignore_errors=True)
        extract_dir.mkdir(parents=True, exist_ok=True)

        current_exe = Path(sys.executable).resolve()
        pid = os.getpid()

        if sys.platform == "win32" and asset_name.lower().endswith(".exe"):
            args_ps = ", ".join(_ps_quote(arg) for arg in INNO_SILENT_UPGRADE_ARGS)
            args_bat = " ".join(INNO_SILENT_UPGRADE_ARGS)
            ps_action = (
                f"    Write-Log {_ps_quote(f'Launching silent installer: {archive_path.name}')}\n"
                f"    $inst = Start-Process -FilePath {_ps_quote(str(archive_path))} "
                f"-ArgumentList {args_ps} -WorkingDirectory {_ps_quote(str(staging_root))} -Wait -PassThru\n"
                "    Write-Log \"Installer exit code: $($inst.ExitCode)\"\n"
                "    if ($inst.ExitCode -eq 0) {\n"
                f"        Start-Process -FilePath {_ps_quote(str(current_exe))} -WorkingDirectory {_ps_quote(str(current_exe.parent))}\n"
                "    }\n"
            )
            bat_action = (
                f"start /wait \"\" \"{archive_path}\" {args_bat}\r\n"
                f"if not errorlevel 1 start \"\" \"{current_exe}\"\r\n"
            )
            ps_body, bat_body = _build_windows_updater_scripts(
                pid=pid,
                staging_root=staging_root,
                wait_label=archive_path.name,
                ps_action=ps_action,
                bat_action=bat_action,
                done_log="Installer process finished.",
            )
            self.staged_upgrade = {
                "kind": "installer",
                "platform": "win32",
                "staging_root": staging_root,
                "ps_body": ps_body,
                "bat_body": bat_body,
                "stem": "run_installer",
            }
            self.signals.download_progress.emit("staging", 0, 0, 0.0)
            if self.defer_launch:
                self.signals.progress.emit(
                    f"Installer {asset_name} downloaded and ready. Click Upgrade Now to install."
                )
            else:
                self.signals.progress.emit(f"Launching installer {asset_name} and closing app…")
                launch_staged_upgrade(self.staged_upgrade)
            return "installer"

        self.signals.download_progress.emit("extracting", 0, 0, 0.0)
        self.signals.progress.emit("Extracting release archive…")
        lower_asset = asset_name.lower()
        if lower_asset.endswith(".zip"):
            import zipfile

            with zipfile.ZipFile(archive_path, "r") as zf:
                zf.extractall(extract_dir)
        elif lower_asset.endswith((".tar.gz", ".tgz", ".tar.xz", ".tar.bz2", ".tar")):
            import tarfile

            with tarfile.open(archive_path, "r:*") as tf:
                tf.extractall(extract_dir, filter="data")
        else:
            raise RuntimeError(f"Unsupported release asset format: {asset_name}")

        if sys.platform == "win32":
            # Support both --onedir (screen-translate/screen-translate.exe) and legacy --onefile
            new_exe = next((p for p in extract_dir.rglob("screen-translate.exe") if p.is_file()), None)
            if new_exe is None:
                raise RuntimeError("Extracted archive did not contain screen-translate.exe.")
            is_onedir_new = (new_exe.parent / "_internal").is_dir()
            is_onedir_cur = (current_exe.parent / "_internal").is_dir()
            if is_onedir_new and is_onedir_cur:
                src_dir = new_exe.parent
                dst_dir = current_exe.parent
                relaunch = dst_dir / "screen-translate.exe"
                ps_apply = (
                    f"    & robocopy {_ps_quote(str(src_dir))} {_ps_quote(str(dst_dir))} /E /MIR /R:5 /W:1 /NFL /NDL /NJH /NJS /NC /NS | Out-Null\n"
                    "    if ($LASTEXITCODE -ge 8) { throw \"robocopy failed with exit code $LASTEXITCODE\" }\n"
                    f"    Start-Process -FilePath {_ps_quote(str(relaunch))} -WorkingDirectory {_ps_quote(str(dst_dir))}\n"
                )
                bat_apply = (
                    f"robocopy \"{src_dir}\" \"{dst_dir}\" /E /MIR /R:5 /W:1 /NFL /NDL /NJH /NJS /NC /NS >NUL\r\n"
                    f"start \"\" \"{relaunch}\"\r\n"
                )
            else:
                ps_apply = (
                    "    for ($r = 0; $r -lt 5; $r++) {\n"
                    "        try {\n"
                    f"            Copy-Item -LiteralPath {_ps_quote(str(new_exe))} -Destination {_ps_quote(str(current_exe))} -Force\n"
                    "            break\n"
                    "        } catch {\n"
                    "            if ($r -eq 4) { throw }\n"
                    "            Start-Sleep -Milliseconds 500\n"
                    "        }\n"
                    "    }\n"
                    f"    Start-Process -FilePath {_ps_quote(str(current_exe))} -WorkingDirectory {_ps_quote(str(current_exe.parent))}\n"
                )
                bat_apply = (
                    f"copy /Y \"{new_exe}\" \"{current_exe}\" >NUL\r\n"
                    f"start \"\" \"{current_exe}\"\r\n"
                )

            ps_body, bat_body = _build_windows_updater_scripts(
                pid=pid,
                staging_root=staging_root,
                wait_label="portable update",
                ps_action=ps_apply,
                bat_action=bat_apply,
                done_log="Portable update applied and relaunched.",
            )
            self.staged_upgrade = {
                "kind": "archive",
                "platform": "win32",
                "staging_root": staging_root,
                "ps_body": ps_body,
                "bat_body": bat_body,
                "stem": "apply_update",
            }
            self.signals.download_progress.emit("staging", 0, 0, 0.0)
            if self.defer_launch:
                self.signals.progress.emit(
                    "Update extracted and ready. Click Upgrade Now to close app and apply update."
                )
            else:
                self.signals.progress.emit("Launching updater script and closing app to apply update…")
                launch_staged_upgrade(self.staged_upgrade)
            return "archive"

        # macOS (.app bundle) or Linux (--onedir / --onefile)
        if sys.platform == "darwin":
            new_app = next((p for p in extract_dir.rglob("*.app") if p.is_dir()), None)
            if new_app is None:
                raise RuntimeError("Extracted archive did not contain screen-translate.app.")
            cur_app = next((p for p in current_exe.parents if p.suffix == ".app"), None)
            if cur_app is None:
                raise RuntimeError("Could not locate running .app bundle to replace.")
            script_path = staging_root / "apply_update.sh"
            script = (
                "#!/bin/sh\n"
                f"while kill -0 {pid} 2>/dev/null; do sleep 0.5; done\n"
                f"rm -rf '{cur_app}' && cp -R '{new_app}' '{cur_app}'\n"
                f"open '{cur_app}'\n"
                f"rm -rf '{staging_root}'\n"
            )
        else:
            new_bin = next((p for p in extract_dir.rglob("screen-translate") if p.is_file()), None)
            if new_bin is None:
                raise RuntimeError("Extracted archive did not contain screen-translate binary.")
            new_bin.chmod(0o755)
            is_onedir_new = (new_bin.parent / "_internal").is_dir()
            is_onedir_cur = (current_exe.parent / "_internal").is_dir()
            script_path = staging_root / "apply_update.sh"
            if is_onedir_new and is_onedir_cur:
                src_dir = new_bin.parent
                dst_dir = current_exe.parent
                relaunch = dst_dir / "screen-translate"
                script = (
                    "#!/bin/sh\n"
                    f"while kill -0 {pid} 2>/dev/null; do sleep 0.5; done\n"
                    f"cp -Rf '{src_dir}/.' '{dst_dir}/'\n"
                    f"chmod +x '{relaunch}'\n"
                    f"nohup '{relaunch}' >/dev/null 2>&1 &\n"
                    f"rm -rf '{staging_root}'\n"
                )
            else:
                script = (
                    "#!/bin/sh\n"
                    f"while kill -0 {pid} 2>/dev/null; do sleep 0.5; done\n"
                    f"cp -f '{new_bin}' '{current_exe}' && chmod +x '{current_exe}'\n"
                    f"nohup '{current_exe}' >/dev/null 2>&1 &\n"
                    f"rm -rf '{staging_root}'\n"
                )
        script_path.write_text(script, encoding="utf-8")
        script_path.chmod(0o755)
        self.staged_upgrade = {
            "kind": "archive",
            "platform": sys.platform,
            "staging_root": staging_root,
            "script_path": script_path,
        }
        self.signals.download_progress.emit("staging", 0, 0, 0.0)
        if self.defer_launch:
            self.signals.progress.emit(
                "Update extracted and ready. Click Upgrade Now to close app and apply update."
            )
        else:
            self.signals.progress.emit("Launching updater script and closing app to apply update…")
            launch_staged_upgrade(self.staged_upgrade)
        return "archive"

    @pyqtSlot()
    def run(self) -> None:
        try:
            method = self.install_method
            if method == "Frozen executable":
                kind = self._upgrade_frozen()
                if self.defer_launch:
                    msg = (
                        f"Installer for {self.latest_version} is ready. Click Upgrade Now to close Screen Translate and install."
                        if kind == "installer"
                        else f"Update {self.latest_version} is ready. Click Upgrade Now to close and relaunch."
                    )
                else:
                    msg = (
                        f"Installer for {self.latest_version} is launching. Screen Translate will close now."
                        if kind == "installer"
                        else f"Update {self.latest_version} staged. Screen Translate will close and relaunch automatically."
                    )
                self.signals.finished.emit(True, msg, True)
                return

            if method == "Source checkout / editable install":
                self.signals.download_progress.emit("installing", 0, 0, 0.0)
                repo_root = Path(__file__).resolve().parents[2]
                git = shutil.which("git")
                if not git:
                    raise RuntimeError("git is required to upgrade a source checkout.")
                status = subprocess.run(
                    [git, "status", "--porcelain"],
                    cwd=str(repo_root),
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if status.stdout.strip():
                    raise RuntimeError(
                        "Your git working tree has uncommitted changes. Commit or stash them before upgrading."
                    )
                self._run_streaming([git, "pull", "--ff-only"], cwd=repo_root)
                uv = shutil.which("uv")
                if uv:
                    self._run_streaming([uv, "sync"], cwd=repo_root)
                else:
                    self._run_streaming([sys.executable, "-m", "pip", "install", "-e", "."], cwd=repo_root)
                self.signals.finished.emit(
                    True,
                    f"Source checkout updated to {self.latest_version}. Restart Screen Translate to apply changes.",
                    False,
                )
                return

            asset = select_release_asset(self.assets, method)
            wheel_url = asset[1] if asset else None
            is_git_target = bool(wheel_url and wheel_url.startswith("git+"))
            self.signals.download_progress.emit("installing", 0, 0, 0.0)

            if method == "uv tool-managed package":
                from screen_translate.core.ocr.uv_runtime import find_uv

                uv = find_uv() or shutil.which("uv")
                if not uv:
                    raise RuntimeError("uv was not found on PATH.")
                if is_git_target and wheel_url is not None:
                    cmd = [uv, "tool", "install", "--force", "--reinstall", wheel_url]
                elif wheel_url:
                    cmd = [uv, "tool", "install", "--force", wheel_url]
                else:
                    cmd = [uv, "tool", "upgrade", "screen-translate"]
                self._run_streaming(cmd)
            elif method == "pipx-managed package":
                pipx = shutil.which("pipx")
                if not pipx:
                    raise RuntimeError("pipx was not found on PATH.")
                cmd = [pipx, "install", "--force", wheel_url] if wheel_url else [pipx, "upgrade", "screen-translate"]
                self._run_streaming(cmd)
            else:
                if is_git_target and wheel_url is not None:
                    cmd = [sys.executable, "-m", "pip", "install", "--upgrade", "--force-reinstall", wheel_url]
                else:
                    target = wheel_url or "screen-translate"
                    cmd = [sys.executable, "-m", "pip", "install", "--upgrade", target]
                self._run_streaming(cmd)

            self.signals.finished.emit(
                True,
                f"Upgraded to {self.latest_version}. Click Restart Now to launch the new version.",
                False,
            )
        except Exception as exc:
            self.signals.finished.emit(False, str(exc), False)
