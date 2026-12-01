"""Shared update-check and cross-OS in-app upgrade helpers."""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import requests
import semver
from PyQt6.QtCore import QObject, QProcess, QRunnable, pyqtSignal, pyqtSlot

_RELEASES_URL = "https://github.com/Dadangdut33/Screen-Translate/releases"
_LATEST_RELEASE_API = (
    "https://api.github.com/repos/Dadangdut33/Screen-Translate/releases/latest"
)


class UpdateCheckSignals(QObject):
    """Signals emitted by the update-check worker."""

    finished = pyqtSignal(str, str, str)  # version, url, release title
    finished_with_assets = pyqtSignal(str, str, str, object)  # version, url, title, assets list
    error = pyqtSignal(str)


class UpdateCheckWorker(QRunnable):
    """Fetch the latest GitHub release metadata and assets in a background thread."""

    def __init__(self) -> None:
        super().__init__()
        self.signals = UpdateCheckSignals()
        self.setAutoDelete(True)

    @pyqtSlot()
    def run(self) -> None:
        try:
            request = urllib.request.Request(
                _LATEST_RELEASE_API,
                headers={
                    "Accept": "application/vnd.github+json",
                    "User-Agent": "screen-translate",
                },
            )
            with urllib.request.urlopen(request, timeout=10) as response:
                payload = json.loads(response.read().decode("utf-8"))

            version = str(payload.get("tag_name", "")).strip()
            url = str(payload.get("html_url", "")).strip()
            title = str(payload.get("name", "") or version).strip()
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

            self.signals.finished.emit(version, url, title)
            self.signals.finished_with_assets.emit(version, url, title, assets)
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


def update_instructions() -> str:
    """Return a short update guide based on the current install method."""
    method = detect_install_method()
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


def select_release_asset(
    assets: list[dict[str, str]],
    install_method: str,
    *,
    platform_name: str | None = None,
    machine: str | None = None,
) -> tuple[str, str] | None:
    """Pick the matching GitHub release asset ``(name, download_url)`` for *install_method*."""
    if not assets:
        return None

    if install_method in {"pipx-managed package", "uv tool-managed package", "Installed Python package"}:
        for asset in assets:
            if asset["name"].lower().endswith(".whl"):
                return asset["name"], asset["download_url"]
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
        candidates = [a for a in assets if os_token in a["name"].lower()]
        for asset in candidates:
            low = asset["name"].lower()
            if any(tok in low for tok in arch_tokens):
                return asset["name"], asset["download_url"]
        if candidates:
            return candidates[0]["name"], candidates[0]["download_url"]
    return None


def describe_upgrade_action(
    install_method: str,
    latest_version: str,
    asset: tuple[str, str] | None,
) -> str:
    """Return a clear confirmation description of what Upgrade Now will execute."""
    if install_method == "Frozen executable":
        asset_name = asset[0] if asset else "platform archive"
        return (
            f"Download {asset_name} ({latest_version}), stage the new build, close Screen Translate, "
            "replace the current app bundle, and relaunch automatically."
        )
    if install_method == "uv tool-managed package":
        target = asset[0] if asset else "screen-translate"
        return f"Upgrade your uv tool installation to {latest_version} using {target}."
    if install_method == "pipx-managed package":
        target = asset[0] if asset else "screen-translate"
        return f"Upgrade your pipx installation to {latest_version} using {target}."
    if install_method == "Source checkout / editable install":
        return (
            f"Pull the latest changes (`git pull --ff-only`) into this repository and sync dependencies "
            f"for {latest_version}. (Requires a clean working tree.)"
        )
    target = asset[0] if asset else "screen-translate"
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
    finished = pyqtSignal(bool, str, bool)  # ok, message, needs_exit_to_apply


class AppUpgradeWorker(QRunnable):
    """Perform an OS- and install-method-aware in-app upgrade off the GUI thread."""

    def __init__(
        self,
        latest_version: str,
        assets: list[dict[str, str]],
        *,
        install_method: str | None = None,
    ) -> None:
        super().__init__()
        self.latest_version = latest_version
        self.assets = list(assets)
        self.install_method = install_method or detect_install_method()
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

    def _upgrade_frozen(self) -> None:
        asset = select_release_asset(self.assets, "Frozen executable")
        if asset is None:
            raise RuntimeError(
                "No prebuilt release archive matching this OS/architecture was found in the latest GitHub release."
            )
        asset_name, download_url = asset
        staging_root = Path(tempfile.mkdtemp(prefix="st_upgrade_"))
        archive_path = staging_root / asset_name
        extract_dir = staging_root / "extracted"
        extract_dir.mkdir(parents=True, exist_ok=True)

        self.signals.progress.emit(f"Downloading {asset_name}…")
        with requests.get(download_url, stream=True, timeout=(15, 60), allow_redirects=True) as resp:
            resp.raise_for_status()
            total = int(resp.headers.get("content-length") or 0)
            downloaded = 0
            last_report = 0.0
            with archive_path.open("wb") as out:
                for chunk in resp.iter_content(256 * 1024):
                    out.write(chunk)
                    downloaded += len(chunk)
                    now = time.monotonic()
                    if now - last_report >= 0.35:
                        last_report = now
                        if total > 0:
                            pct = min(100, round(downloaded * 100 / total))
                            self.signals.progress.emit(
                                f"Downloading {asset_name}… {downloaded / (1024 * 1024):.1f} / "
                                f"{total / (1024 * 1024):.1f} MB ({pct}%)"
                            )
                        else:
                            self.signals.progress.emit(f"Downloading {asset_name}… {downloaded / (1024 * 1024):.1f} MB")

        self.signals.progress.emit("Extracting release archive…")
        if asset_name.lower().endswith(".zip"):
            import zipfile

            with zipfile.ZipFile(archive_path, "r") as zf:
                zf.extractall(extract_dir)
        else:
            import tarfile

            with tarfile.open(archive_path, "r:*") as tf:
                tf.extractall(extract_dir, filter="data")

        current_exe = Path(sys.executable).resolve()
        pid = os.getpid()

        if sys.platform == "win32":
            # Support both --onedir (screen-translate/screen-translate.exe) and legacy --onefile
            new_exe = next((p for p in extract_dir.rglob("screen-translate.exe") if p.is_file()), None)
            if new_exe is None:
                raise RuntimeError("Extracted archive did not contain screen-translate.exe.")
            is_onedir_new = (new_exe.parent / "_internal").is_dir()
            is_onedir_cur = (current_exe.parent / "_internal").is_dir()
            script_path = staging_root / "apply_update.bat"
            if is_onedir_new and is_onedir_cur:
                src_dir = new_exe.parent
                dst_dir = current_exe.parent
                relaunch = dst_dir / "screen-translate.exe"
                script = (
                    "@echo off\r\n"
                    f":wait\r\n"
                    f"tasklist /FI \"PID eq {pid}\" 2>NUL | find /I \"{pid}\" >NUL\r\n"
                    f"if not errorlevel 1 (timeout /t 1 /nobreak >NUL & goto wait)\r\n"
                    f"robocopy \"{src_dir}\" \"{dst_dir}\" /E /MIR /NFL /NDL /NJH /NJS /NC /NS >NUL\r\n"
                    f"start \"\" \"{relaunch}\"\r\n"
                    f"rmdir /S /Q \"{staging_root}\"\r\n"
                )
            else:
                script = (
                    "@echo off\r\n"
                    f":wait\r\n"
                    f"tasklist /FI \"PID eq {pid}\" 2>NUL | find /I \"{pid}\" >NUL\r\n"
                    f"if not errorlevel 1 (timeout /t 1 /nobreak >NUL & goto wait)\r\n"
                    f"copy /Y \"{new_exe}\" \"{current_exe}\" >NUL\r\n"
                    f"start \"\" \"{current_exe}\"\r\n"
                    f"rmdir /S /Q \"{staging_root}\"\r\n"
                )
            script_path.write_text(script, encoding="utf-8")
            self.signals.progress.emit("Launching updater script and closing app to apply update…")
            subprocess.Popen(
                ["cmd.exe", "/c", str(script_path)],
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
                | getattr(subprocess, "DETACHED_PROCESS", 0),
                close_fds=True,
            )
            return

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
        self.signals.progress.emit("Launching updater script and closing app to apply update…")
        subprocess.Popen(["/bin/sh", str(script_path)], start_new_session=True, close_fds=True)

    @pyqtSlot()
    def run(self) -> None:
        try:
            method = self.install_method
            if method == "Frozen executable":
                self._upgrade_frozen()
                self.signals.finished.emit(
                    True,
                    f"Update {self.latest_version} staged. Screen Translate will close and relaunch automatically.",
                    True,
                )
                return

            if method == "Source checkout / editable install":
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

            if method == "uv tool-managed package":
                from screen_translate.core.ocr.uv_runtime import find_uv

                uv = find_uv() or shutil.which("uv")
                if not uv:
                    raise RuntimeError("uv was not found on PATH.")
                cmd = [uv, "tool", "install", "--force", wheel_url] if wheel_url else [uv, "tool", "upgrade", "screen-translate"]
                self._run_streaming(cmd)
            elif method == "pipx-managed package":
                pipx = shutil.which("pipx")
                if not pipx:
                    raise RuntimeError("pipx was not found on PATH.")
                cmd = [pipx, "install", "--force", wheel_url] if wheel_url else [pipx, "upgrade", "screen-translate"]
                self._run_streaming(cmd)
            else:
                target = wheel_url or "screen-translate"
                self._run_streaming([sys.executable, "-m", "pip", "install", "--upgrade", target])

            self.signals.finished.emit(
                True,
                f"Upgraded to {self.latest_version}. Click Restart Now to launch the new version.",
                False,
            )
        except Exception as exc:
            self.signals.finished.emit(False, str(exc), False)
