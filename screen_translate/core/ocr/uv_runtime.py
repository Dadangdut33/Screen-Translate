"""Optional, user-approved uv bootstrap in the application's writable data directory."""

from __future__ import annotations

import os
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


def uv_directory() -> Path:
    return default_ocr_directory() / "tools" / "uv"


def find_uv() -> str | None:
    executable = uv_directory() / ("uv.exe" if sys.platform == "win32" else "uv")
    if executable.is_file() and os.access(executable, os.X_OK):
        return str(executable)
    return shutil.which("uv")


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


def install_uv(cancel: threading.Event, progress: Callable[[str], None]) -> str:
    """Run only after UI consent; never modify PATH, shell profiles or a system install.

    Use the official OS-specific installer for architecture/libc detection. Stage
    and verify the executable before publishing it so cancellation is retryable.
    All network and subprocess work belongs on the OCR worker thread.
    """
    if existing := find_uv():
        return existing
    destination = uv_directory()
    destination.mkdir(parents=True, exist_ok=True)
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
