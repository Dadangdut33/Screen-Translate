"""Optional, user-approved uv bootstrap in the application's writable data directory."""

from __future__ import annotations

import logging
import os
import platform
import re
import shutil
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path

import requests

from .base import OCRError
from .catalog import default_ocr_directory
from .process import run_command

_UV_MODE: str = "app_only"  # "auto" | "app_only" | "system"
_UV_CUSTOM_DIR: str = ""
logger = logging.getLogger(__name__)


def configure_uv_runtime(*, mode: str | None = None, custom_directory: str | None = None) -> None:
    """Apply user-configured uv resolution mode and custom directory."""
    global _UV_MODE, _UV_CUSTOM_DIR
    if mode is not None:
        cleaned_mode = str(mode).strip().lower()
        _UV_MODE = cleaned_mode if cleaned_mode in {"auto", "app_only", "system"} else "app_only"
    if custom_directory is not None:
        _UV_CUSTOM_DIR = str(custom_directory).strip()


def uv_directory(custom_directory: str | None = None) -> Path:
    raw = _UV_CUSTOM_DIR if custom_directory is None else str(custom_directory).strip()
    if raw:
        return Path(raw).expanduser()
    return default_ocr_directory() / "tools" / "uv"


def configured_uv_directory() -> Path | None:
    """Custom root shared by app-managed runtimes and models, if configured."""
    return Path(_UV_CUSTOM_DIR).expanduser() if _UV_CUSTOM_DIR else None


def default_runtime_base_directory() -> Path:
    """Return default parent folder for OCR runtimes, following custom app-managed uv_directory when set."""
    if _UV_CUSTOM_DIR:
        return Path(_UV_CUSTOM_DIR).expanduser() / "runtimes"
    return default_ocr_directory() / "runtimes"


def default_model_base_directory() -> Path:
    """Return default parent folder for OCR models, following custom app-managed uv_directory when set."""
    if _UV_CUSTOM_DIR:
        return Path(_UV_CUSTOM_DIR).expanduser() / "models"
    return default_ocr_directory() / "models"


_PY_SPEC_RE = re.compile(r"^\s*(==|!=|<=|>=|<|>|~=)\s*(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:\.\*)?\s*$")
_CP_TAG_RE = re.compile(r"cp3(\d{1,2})")


def _parse_minor(version_str: str) -> tuple[int, int]:
    parts = version_str.split(".")
    return (int(parts[0]), int(parts[1]))


def _satisfies_requires_python(candidate: str, requires_python: str) -> bool:
    """Evaluate a PEP 440 requires_python expression against a candidate '3.X' minor."""
    expr = str(requires_python or "").strip()
    if not expr:
        return True
    cand_maj, cand_min = _parse_minor(candidate)
    cand = (cand_maj, cand_min, 0)
    for clause in expr.split(","):
        clause = clause.strip()
        if not clause:
            continue
        m = _PY_SPEC_RE.match(clause)
        if not m:
            continue
        op, maj_s, min_s, pat_s = m.groups()
        maj = int(maj_s)
        minor = int(min_s) if min_s is not None else 0
        patch = int(pat_s) if pat_s is not None else 0
        target = (maj, minor, patch)
        if op == ">=" and not (cand >= (maj, minor, 0)):
            return False
        if op == ">" and not (cand > (maj, minor, 99)):
            return False
        if op == "<=" and not (cand <= (maj, minor, 99)):
            return False
        if op == "<":
            # e.g. <3.14 excludes 3.14; <3.14.0 excludes 3.14
            if (cand_maj, cand_min) >= (maj, minor):
                return False
        if op == "==" and (cand_maj, cand_min) != (maj, minor):
            return False
        if op == "!=" and (cand_maj, cand_min) == (maj, minor) and patch == 0:
            return False
        if op == "~=":
            if cand_maj != maj or cand_min < minor:
                return False
        _ = target
    return True


def _platform_wheel_tokens(platform_name: str | None = None) -> tuple[str, ...]:
    plat = platform_name or sys.platform
    if plat == "win32":
        return ("win_amd64", "win_arm64", "win32")
    if plat == "darwin":
        return ("macosx",)
    return ("manylinux", "musllinux", "linux_")


def resolve_compatible_python_version(
    package_specs: list[tuple[str, str | None]],
    *,
    candidates: tuple[str, ...] = ("3.14", "3.13", "3.12", "3.11", "3.10"),
    fallback: str = "3.12",
    platform_name: str | None = None,
    timeout: float = 8.0,
) -> tuple[str, str]:
    """Query PyPI metadata for *package_specs* and pick the highest compatible Python minor.

    Checks both ``requires_python`` and published platform binary wheel ``cp3X`` tags so
    selected package versions never get paired with an unsupported Python runtime.
    Returns ``(python_minor, human_reason)``.
    """
    allowed = list(candidates)
    plat_tokens = _platform_wheel_tokens(platform_name)
    checked: list[str] = []

    for pkg_name, pkg_version in package_specs:
        url = (
            f"https://pypi.org/pypi/{pkg_name}/{pkg_version}/json"
            if pkg_version
            else f"https://pypi.org/pypi/{pkg_name}/json"
        )
        try:
            resp = requests.get(url, timeout=timeout)
            if not resp.ok:
                continue
            payload = resp.json()
        except (requests.RequestException, ValueError):
            continue

        info = payload.get("info") if isinstance(payload, dict) else None
        urls = payload.get("urls") if isinstance(payload, dict) else None
        if not isinstance(info, dict):
            continue

        checked.append(f"{pkg_name}=={pkg_version}" if pkg_version else pkg_name)
        req_py = str(info.get("requires_python") or "").strip()
        if req_py:
            allowed = [c for c in allowed if _satisfies_requires_python(c, req_py)]

        if isinstance(urls, list) and urls:
            has_universal_wheel = False
            cp_minors_for_os: set[str] = set()
            has_os_binary_wheel = False
            for entry in urls:
                if not isinstance(entry, dict) or entry.get("packagetype") != "bdist_wheel":
                    continue
                filename = str(entry.get("filename") or "").lower()
                if "none-any.whl" in filename or "-abi3-" in filename:
                    has_universal_wheel = True
                    continue
                if any(tok in filename for tok in plat_tokens):
                    has_os_binary_wheel = True
                    for m in _CP_TAG_RE.finditer(filename):
                        cp_minors_for_os.add(f"3.{int(m.group(1))}")
            if not has_universal_wheel and has_os_binary_wheel and cp_minors_for_os:
                allowed = [c for c in allowed if c in cp_minors_for_os]

    if allowed:
        chosen = allowed[0]
        if checked:
            return chosen, f"Python {chosen} (matched {', '.join(checked)} on PyPI)"
        return chosen, f"Python {chosen} (default)"
    return fallback, f"Python {fallback} (fallback — no common PyPI wheel overlap found)"


def _uv_executable_name() -> str:
    return "uv.exe" if sys.platform == "win32" else "uv"


def find_app_uv(custom_directory: str | None = None) -> str | None:
    """Return the app-managed uv executable path if installed, else None."""
    executable = uv_directory(custom_directory) / _uv_executable_name()
    if executable.is_file() and os.access(executable, os.X_OK):
        return str(executable)
    return None


def find_system_uv() -> str | None:
    """Return the system PATH uv executable if present, else None."""
    return shutil.which("uv")


def find_uv(*, mode: str | None = None, custom_directory: str | None = None) -> str | None:
    """Resolve the active uv executable according to the configured uv_mode."""
    effective_mode = _UV_MODE if mode is None else mode
    if effective_mode == "app_only":
        return find_app_uv(custom_directory)
    if effective_mode == "system":
        return find_system_uv()
    return find_app_uv(custom_directory) or find_system_uv()


def uninstall_uv(custom_directory: str | None = None) -> None:
    """Remove only the app-managed uv executable (never touches a system install)."""
    destination = uv_directory(custom_directory)
    logger.info("Uninstalling app-managed uv at %s", destination)
    exe = destination / _uv_executable_name()
    if exe.is_file():
        exe.unlink()
    uvx = destination / ("uvx.exe" if sys.platform == "win32" else "uvx")
    if uvx.is_file():
        uvx.unlink()


def installer_command(script: Path) -> list[str]:
    """Astral's installers detect CPU architecture, including Apple Silicon and ARM."""
    if sys.platform == "win32":
        shell = shutil.which("powershell.exe") or shutil.which("pwsh.exe")
        if not shell:
            raise OCRError("PowerShell is required to install uv. Install uv manually, then retry setup.")
        return [shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script)]
    if sys.platform not in {"linux", "darwin"}:
        raise OCRError("Automatic uv installation supports Windows, macOS and Linux. Install uv manually on this OS.")
    shell = shutil.which("sh")
    if not shell:
        raise OCRError("A POSIX shell is required to install uv. Install uv manually, then retry setup.")
    return [shell, str(script)]


def _uv_release_asset_name() -> str | None:
    """Return the official Astral GitHub release archive filename for this OS/arch."""
    machine = platform.machine().lower()
    if sys.platform == "win32":
        if machine in {"arm64", "aarch64"}:
            return "uv-aarch64-pc-windows-msvc.zip"
        if machine in {"x86", "i386", "i686"}:
            return "uv-i686-pc-windows-msvc.zip"
        return "uv-x86_64-pc-windows-msvc.zip"
    if sys.platform == "darwin":
        if machine in {"arm64", "aarch64"}:
            return "uv-aarch64-apple-darwin.tar.gz"
        return "uv-x86_64-apple-darwin.tar.gz"
    if sys.platform.startswith("linux"):
        if machine in {"arm64", "aarch64"}:
            return "uv-aarch64-unknown-linux-gnu.tar.gz"
        if machine in {"amd64", "x86_64"}:
            return "uv-x86_64-unknown-linux-gnu.tar.gz"
    return None


def _install_uv_from_release_archive(
    asset_name: str,
    destination: Path,
    cancel: threading.Event,
    progress: Callable[[str], None],
) -> str:
    """Download and extract the official standalone uv archive directly without PowerShell/sh."""
    url = f"https://github.com/astral-sh/uv/releases/latest/download/{asset_name}"
    logger.debug("Downloading uv release archive from %s into %s", url, destination)
    exe_name = _uv_executable_name()
    uvx_name = "uvx.exe" if sys.platform == "win32" else "uvx"

    with tempfile.TemporaryDirectory(prefix="setup-", dir=destination) as temporary:
        staging = Path(temporary)
        archive_path = staging / asset_name
        progress(f"Downloading {asset_name}…")
        deadline = time.monotonic() + 300
        try:
            with requests.get(url, stream=True, timeout=(15, 30), allow_redirects=True) as response:
                response.raise_for_status()
                total = int(response.headers.get("content-length") or 0)
                downloaded = 0
                last_report = 0.0
                with archive_path.open("wb") as output:
                    for chunk in response.iter_content(256 * 1024):
                        if cancel.is_set():
                            raise OCRError("uv installation cancelled.")
                        if time.monotonic() > deadline:
                            raise OCRError("uv download timed out. Please retry.")
                        output.write(chunk)
                        downloaded += len(chunk)
                        now = time.monotonic()
                        if now - last_report >= 0.35:
                            last_report = now
                            if total > 0:
                                pct = min(100, round(downloaded * 100 / total))
                                progress(
                                    f"Downloading uv… {downloaded / (1024 * 1024):.1f} / "
                                    f"{total / (1024 * 1024):.1f} MB ({pct}%)"
                                )
                            else:
                                progress(f"Downloading uv… {downloaded / (1024 * 1024):.1f} MB")
        except requests.RequestException as exc:
            raise OCRError(f"Could not download uv from GitHub Releases: {exc}") from None

        if cancel.is_set():
            raise OCRError("uv installation cancelled.")

        progress("Extracting uv binary…")
        extract_dir = staging / "extracted"
        extract_dir.mkdir(parents=True, exist_ok=True)
        if asset_name.endswith(".zip"):
            import zipfile

            with zipfile.ZipFile(archive_path, "r") as zf:
                zf.extractall(extract_dir)
        else:
            import tarfile

            with tarfile.open(archive_path, "r:gz") as tf:
                tf.extractall(extract_dir, filter="data")

        found_uv = next((p for p in extract_dir.rglob(exe_name) if p.is_file()), None)
        if found_uv is None:
            raise OCRError(f"Downloaded archive did not contain {exe_name}.")
        if sys.platform != "win32":
            found_uv.chmod(0o755)

        progress("Verifying uv executable…")
        run_command([str(found_uv), "--version"], cancel, progress)
        if cancel.is_set():
            raise OCRError("uv installation cancelled.")

        target_uv = destination / exe_name
        shutil.copy2(found_uv, target_uv)
        if sys.platform != "win32":
            target_uv.chmod(0o755)

        found_uvx = next((p for p in extract_dir.rglob(uvx_name) if p.is_file()), None)
        if found_uvx is not None:
            target_uvx = destination / uvx_name
            shutil.copy2(found_uvx, target_uvx)
            if sys.platform != "win32":
                target_uvx.chmod(0o755)

    progress("App-managed uv is ready.")
    return str(destination / exe_name)


def install_uv(
    cancel: threading.Event,
    progress: Callable[[str], None],
    *,
    custom_directory: str | None = None,
    force_app_only: bool = False,
) -> str:
    """Install a private, app-managed uv executable without modifying PATH or system installs.

    Downloads the official standalone Astral GitHub Release archive directly (no PowerShell/sh
    execution-policy dependency), falling back to Astral's shell installer only on uncommon
    architectures. All network and subprocess work belongs on the OCR worker thread.
    """
    if force_app_only:
        if existing := find_app_uv(custom_directory):
            return existing
    elif existing := find_uv(custom_directory=custom_directory):
        return existing
    destination = uv_directory(custom_directory)
    destination.mkdir(parents=True, exist_ok=True)
    logger.info("Installing app-managed uv into %s", destination)

    asset_name = _uv_release_asset_name()
    if asset_name is not None:
        return _install_uv_from_release_archive(asset_name, destination, cancel, progress)

    suffix = "ps1" if sys.platform == "win32" else "sh"
    executable = "uv.exe" if sys.platform == "win32" else "uv"
    with tempfile.TemporaryDirectory(prefix="setup-", dir=destination) as temporary:
        staging = Path(temporary)
        script = staging / f"install.{suffix}"
        command = installer_command(script)
        progress("Downloading the official uv installer…")
        deadline = time.monotonic() + 120
        try:
            with requests.get(f"https://astral.sh/uv/install.{suffix}", stream=True, timeout=(10, 15)) as response:
                response.raise_for_status()
                size = 0
                with script.open("wb") as output:
                    for chunk in response.iter_content(64 * 1024):
                        if cancel.is_set():
                            raise OCRError("uv installation cancelled.")
                        size += len(chunk)
                        if size > 4 * 1024 * 1024 or time.monotonic() > deadline:
                            raise OCRError("uv installer download exceeded its size or time limit. Retry setup.")
                        output.write(chunk)
        except requests.RequestException:
            raise OCRError("Could not download uv. Check your connection to astral.sh and GitHub, then retry.") from None
        if cancel.is_set():
            raise OCRError("uv installation cancelled.")
        environment = os.environ.copy()
        environment.update({"UV_UNMANAGED_INSTALL": str(staging / "bin"), "UV_NO_MODIFY_PATH": "1"})
        progress("Installing uv for this application…")
        run_command(command, cancel, progress, env=environment)
        candidate = staging / "bin" / executable
        if not candidate.is_file():
            raise OCRError("The uv installer did not create an executable. Retry or install uv manually.")
        run_command([str(candidate), "--version"], cancel, progress)
        if cancel.is_set():
            raise OCRError("uv installation cancelled.")
        candidate.replace(destination / executable)
    progress("uv is ready. Continuing OCR setup…")
    return str(destination / executable)
