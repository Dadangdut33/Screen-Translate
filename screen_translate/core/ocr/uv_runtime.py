"""Optional, user-approved uv bootstrap in the application's writable data directory."""

from __future__ import annotations

import os
import platform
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

_UV_MODE: str = "auto"  # "auto" | "app_only" | "system"
_UV_CUSTOM_DIR: str = ""


def configure_uv_runtime(*, mode: str | None = None, custom_directory: str | None = None) -> None:
    """Apply user-configured uv resolution mode and custom directory."""
    global _UV_MODE, _UV_CUSTOM_DIR
    if mode is not None:
        cleaned_mode = str(mode).strip().lower()
        _UV_MODE = cleaned_mode if cleaned_mode in {"auto", "app_only", "system"} else "auto"
    if custom_directory is not None:
        _UV_CUSTOM_DIR = str(custom_directory).strip()


def uv_directory(custom_directory: str | None = None) -> Path:
    raw = _UV_CUSTOM_DIR if custom_directory is None else str(custom_directory).strip()
    if raw:
        return Path(raw).expanduser()
    return default_ocr_directory() / "tools" / "uv"


def default_runtime_base_directory() -> Path:
    """Return default parent folder for OCR runtimes, following custom app-managed uv_directory when set."""
    if _UV_CUSTOM_DIR:
        return Path(_UV_CUSTOM_DIR).expanduser() / "runtimes"
    return default_ocr_directory() / "runtimes"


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
