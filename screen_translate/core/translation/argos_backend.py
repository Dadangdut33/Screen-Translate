"""Offline Argos Translate backend using an isolated Python runtime."""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from importlib.resources import files
from pathlib import Path
from typing import Any

import requests

from screen_translate.core.ocr.base import OCRError
from screen_translate.core.ocr.catalog import write_cached_versions
from screen_translate.core.ocr.neural import _compare_versions, _stable_version_tuple
from screen_translate.core.ocr.process import ManagedProcess, venv_worker_command

from .base import TranslationBackend, TranslationError

logger = logging.getLogger(__name__)
ARGOS_VERSION = "1.11.0"
ARGOS_MIN_COMPATIBLE_VERSION = "1.9.0"
ARGOS_RUNTIME_PACKAGES = (f"argostranslate=={ARGOS_VERSION}",)
ARGOS_CPU_TORCH_INDEX = "https://download.pytorch.org/whl/cpu"
ARGOS_WORKER_PROTOCOL = 1
Progress = Callable[[str], None]


def legacy_argos_package_dir() -> Path:
    """Return the legacy default Argos language-pack directory."""
    from platformdirs import user_data_dir

    return Path(user_data_dir("argos-translate")) / "packages"


def default_argos_package_dir() -> Path:
    """Return the default Argos language-pack directory."""
    from screen_translate.core.ocr.uv_runtime import default_model_base_directory

    return default_model_base_directory() / "argos-translate"


def normalize_argos_package_dir_setting(value: str) -> str:
    """Clear an empty legacy default so Argos follows app-managed paths."""
    raw = value.strip()
    if not raw:
        return ""
    try:
        candidate = Path(raw).expanduser().resolve()
        legacy = legacy_argos_package_dir().expanduser().resolve()
    except OSError:
        return raw
    if candidate == legacy:
        try:
            has_entries = legacy.is_dir() and any(legacy.iterdir())
        except OSError:
            has_entries = False
        if not has_entries:
            return ""
    return raw


def argos_package_dir_from_setting(value: str) -> Path:
    """Return a normalized Argos package directory from settings."""
    normalized = normalize_argos_package_dir_setting(value)
    return Path(normalized).expanduser() if normalized else default_argos_package_dir()


def configure_argos_package_dir(package_dir: str) -> Path:
    """Return and create the configured Argos package directory."""
    target_dir = argos_package_dir_from_setting(package_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    return target_dir


def argos_package_dir_size(package_dir: str) -> int:
    """Return total size in bytes for the configured Argos package directory."""
    total = 0
    target_dir = argos_package_dir_from_setting(package_dir)
    for child in target_dir.rglob("*"):
        if child.is_file():
            try:
                total += child.stat().st_size
            except OSError:
                continue
    return total


def argos_runtime_directory(custom_directory: str = "") -> Path:
    """Return the isolated Argos runtime directory."""
    from screen_translate.core.ocr.uv_runtime import default_runtime_base_directory

    base = (
        Path(custom_directory).expanduser()
        if custom_directory.strip()
        else default_runtime_base_directory()
    )
    return base / f"argos-translate-{ARGOS_VERSION}"


def argos_runtime_python(custom_directory: str = "") -> Path:
    """Return the managed Argos Python executable path."""
    runtime = argos_runtime_directory(custom_directory)
    return runtime / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def installed_argos_runtime_version(custom_directory: str = "") -> str:
    """Return the installed argostranslate version recorded for the managed runtime."""
    if not argos_runtime_python(custom_directory).is_file():
        return ""
    marker = argos_runtime_directory(custom_directory) / "screen-translate-runtime.json"
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    if not isinstance(data, dict) or data.get("worker_protocol") != ARGOS_WORKER_PROTOCOL:
        return ""
    pkg = str(data.get("package", "")).strip()
    if not pkg.startswith("argostranslate=="):
        return ""
    return str(data.get("version", "")).strip() or pkg.removeprefix("argostranslate==").strip()


def argos_runtime_ready(custom_directory: str = "") -> bool:
    """Return whether the isolated Argos runtime is installed and import-checked."""
    return bool(installed_argos_runtime_version(custom_directory))


def fetch_available_argos_versions(cancel: threading.Event | None = None) -> list[str]:
    """Fetch compatible stable argostranslate versions from PyPI (newest first)."""
    if cancel is not None and cancel.is_set():
        raise TranslationError("Argos version check canceled.")
    try:
        response = requests.get("https://pypi.org/pypi/argostranslate/json", timeout=10)
        response.raise_for_status()
        payload = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise TranslationError(f"Could not check Argos Translate versions on PyPI: {exc}") from None

    if cancel is not None and cancel.is_set():
        raise TranslationError("Argos version check canceled.")

    releases = payload.get("releases", {}) if isinstance(payload, dict) else {}
    versions: list[str] = []
    if isinstance(releases, dict):
        for ver, files_list in releases.items():
            if not isinstance(ver, str) or _stable_version_tuple(ver) is None:
                continue
            if _compare_versions(ver, ARGOS_MIN_COMPATIBLE_VERSION) < 0:
                continue
            if not isinstance(files_list, list) or not files_list:
                continue
            if all(isinstance(entry, dict) and entry.get("yanked", False) for entry in files_list):
                continue
            versions.append(ver)

    info_version = str(payload.get("info", {}).get("version", "")).strip() if isinstance(payload, dict) else ""
    if (
        info_version
        and _stable_version_tuple(info_version) is not None
        and _compare_versions(info_version, ARGOS_MIN_COMPATIBLE_VERSION) >= 0
        and info_version not in versions
    ):
        versions.append(info_version)

    if ARGOS_VERSION not in versions:
        versions.append(ARGOS_VERSION)

    versions.sort(key=lambda v: _stable_version_tuple(v) or (0,), reverse=True)
    result = versions[:25]
    write_cached_versions("Argos Translate", result, result[0] if result else ARGOS_VERSION)
    return result


def check_argos_runtime_update(
    cancel: threading.Event,
    progress: Progress,
    *,
    custom_directory: str = "",
    target_version: str = "latest",
) -> dict[str, object]:
    """Check PyPI for compatible Argos Translate versions and compare with installed."""
    progress("Checking PyPI for Argos Translate updates…")
    versions = fetch_available_argos_versions(cancel)
    installed = installed_argos_runtime_version(custom_directory)
    latest = versions[0] if versions else ARGOS_VERSION
    requested = target_version.strip() or "latest"
    target = latest if requested == "latest" else requested
    if not installed:
        update_available = False
    elif requested == "latest":
        update_available = _compare_versions(installed, latest) < 0
    else:
        update_available = installed != target
    progress(f"Argos Translate: installed {installed or 'none'}, latest {latest}.")
    return {
        "installed_version": installed,
        "latest_version": latest,
        "target_version": target,
        "available_versions": versions,
        "update_available": update_available,
    }


def _argos_worker_script(custom_directory: str = "") -> Path:
    """Copy the Argos worker into the managed runtime."""
    return _write_argos_worker(
        argos_runtime_directory(custom_directory) / "screen_translate_argos_worker.py"
    )


def _write_argos_worker(target: Path) -> Path:
    """Copy the standalone worker to a directory accessible to its runtime."""
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(
        files("screen_translate.core.translation")
        .joinpath("argos_worker.py")
        .read_bytes()
    )
    return target


def _run_argos_worker(
    python_executable: Path,
    worker_script: Path,
    request: dict[str, Any],
    timeout: float,
) -> dict[str, Any]:
    """Run one JSON request using a selected Python runtime."""
    worker_cmd, worker_env = venv_worker_command(
        python_executable,
        worker_script,
        json.dumps(request),
    )
    try:
        completed = subprocess.run(
            worker_cmd,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
            env=worker_env,
            creationflags=(
                int(getattr(subprocess, "CREATE_NO_WINDOW", 0)) if os.name == "nt" else 0
            ),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise TranslationError(f"Argos runtime operation failed: {exc}") from exc
    for line in reversed(completed.stdout.splitlines()):
        if line.startswith("RESULT:"):
            try:
                result = json.loads(line.removeprefix("RESULT:"))
            except json.JSONDecodeError as exc:
                raise TranslationError("Argos runtime returned invalid JSON.") from exc
            if not isinstance(result, dict):
                raise TranslationError("Argos runtime returned an invalid response.")
            if error := result.get("error"):
                raise TranslationError(str(error))
            if completed.returncode != 0:
                raise TranslationError(
                    completed.stderr.strip()
                    or f"Argos runtime exited with code {completed.returncode}."
                )
            return result
    if completed.returncode != 0:
        details = completed.stderr.strip() or completed.stdout.strip() or f"exit code {completed.returncode}"
        raise TranslationError(f"Argos runtime operation failed: {details}")
    raise TranslationError("Argos runtime returned an invalid response.")


def run_argos_operation(
    action: str,
    *,
    package_dir: str = "",
    custom_directory: str = "",
    payload: dict[str, Any] | None = None,
    timeout: float = 300,
) -> dict[str, Any]:
    """Run one operation in the isolated Argos runtime."""
    if not argos_runtime_ready(custom_directory):
        raise TranslationError("Argos runtime is not installed. Install it in Settings → Translation → Argos.")
    request = {
        "action": action,
        "package_dir": str(argos_package_dir_from_setting(package_dir)),
        **(payload or {}),
    }
    return _run_argos_worker(
        argos_runtime_python(custom_directory),
        _argos_worker_script(custom_directory),
        request,
        timeout,
    )


def run_argos_operation_with_python(
    action: str,
    *,
    python_executable: str | Path,
    worker_directory: str | Path,
    package_dir: str = "",
    timeout: float = 300,
) -> dict[str, Any]:
    """Run Argos metadata operations in another managed Python environment."""
    python = Path(python_executable)
    if not python.is_file():
        raise TranslationError(f"The Python runtime for Argos is not installed: {python}")
    request = {
        "action": action,
        "package_dir": str(argos_package_dir_from_setting(package_dir)),
    }
    worker = _write_argos_worker(Path(worker_directory) / "screen_translate_argos_worker.py")
    return _run_argos_worker(python, worker, request, timeout)


def install_argos_runtime(
    cancel: threading.Event,
    progress: Progress,
    custom_directory: str = "",
    *,
    version: str = "latest",
    uv_mode: str = "app_only",
    uv_directory: str = "",
) -> None:
    """Install Argos and CPU-only PyTorch in a private uv environment."""
    from screen_translate.core.ocr.process import run_command
    from screen_translate.core.ocr.uv_runtime import (
        configure_uv_runtime,
        find_uv,
        install_uv,
        resolve_compatible_python_version,
    )

    configure_uv_runtime(mode=uv_mode, custom_directory=uv_directory)
    requested = version.strip() or "latest"
    if requested == "latest":
        progress("Resolving latest Argos Translate version…")
        try:
            versions = fetch_available_argos_versions(cancel)
            resolved_version = versions[0] if versions else ARGOS_VERSION
        except TranslationError:
            if cancel.is_set():
                raise
            resolved_version = ARGOS_VERSION
    else:
        if (
            _stable_version_tuple(requested) is None
            or _compare_versions(requested, ARGOS_MIN_COMPATIBLE_VERSION) < 0
        ):
            raise TranslationError(
                f"Argos Translate version {requested!r} is not compatible "
                f"(requires >= {ARGOS_MIN_COMPATIBLE_VERSION})."
            )
        resolved_version = requested

    runtime = argos_runtime_directory(custom_directory)
    logger.info(
        "Installing Argos Translate runtime: version=%s directory=%s",
        resolved_version,
        runtime,
    )
    runtime.mkdir(parents=True, exist_ok=True)
    marker = runtime / "screen-translate-runtime.json"
    marker.unlink(missing_ok=True)
    package_spec = f"argostranslate=={resolved_version}"
    try:
        uv = find_uv(mode=uv_mode, custom_directory=uv_directory)
        if uv is None:
            if uv_mode.strip().lower() == "system":
                raise TranslationError(
                    "System uv was not found on PATH. Install uv or switch uv mode in Settings → OCR."
                )
            uv = install_uv(cancel, progress, custom_directory=uv_directory)
        python = argos_runtime_python(custom_directory)
        if not python.is_file():
            py_version, reason = resolve_compatible_python_version(
                [("argostranslate", resolved_version), ("torch", None)], fallback="3.12"
            )
            progress(f"Creating isolated runtime with {reason}…")
            run_command(
                [uv, "venv", "--python", py_version, "--seed", str(runtime)],
                cancel,
                progress,
                watch_dir=runtime,
                label="Argos",
            )

        if sys.platform != "darwin":
            progress("Installing CPU-only PyTorch for Argos Translate…")
            try:
                run_command(
                    [
                        uv,
                        "pip",
                        "install",
                        "--python",
                        str(python),
                        "--upgrade",
                        "--reinstall-package",
                        "torch",
                        "--index-url",
                        ARGOS_CPU_TORCH_INDEX,
                        "torch",
                    ],
                    cancel,
                    progress,
                    watch_dir=runtime,
                    label="Argos",
                )
            except OCRError:
                if cancel.is_set():
                    raise
                progress("CPU PyTorch index failed; falling back to PyPI…")
                run_command(
                    [uv, "pip", "install", "--python", str(python), "--upgrade", "torch"],
                    cancel,
                    progress,
                    watch_dir=runtime,
                    label="Argos",
                )

        progress(f"Installing Argos Translate {resolved_version}…")
        run_command(
            [
                uv,
                "pip",
                "install",
                "--python",
                str(python),
                package_spec,
            ],
            cancel,
            progress,
            watch_dir=runtime,
            label="Argos",
        )
        worker = _argos_worker_script(custom_directory)
        progress("Verifying Argos runtime…")
        run_command(
            [str(python), str(worker), json.dumps({"action": "check"})],
            cancel,
            progress,
            watch_dir=runtime,
            label="Argos",
        )
    except OCRError as exc:
        raise TranslationError(str(exc)) from exc
    if cancel.is_set():
        raise TranslationError("Argos runtime installation was canceled.")
    marker.write_text(
        json.dumps(
            {
                "version": resolved_version,
                "package": package_spec,
                "worker_protocol": ARGOS_WORKER_PROTOCOL,
            }
        ),
        encoding="utf-8",
    )


def uninstall_argos_runtime(custom_directory: str = "") -> None:
    """Remove only the app-managed Argos runtime directory."""
    runtime = argos_runtime_directory(custom_directory)
    if runtime.exists():
        logger.info("Uninstalling Argos Translate runtime at %s", runtime)
        shutil.rmtree(runtime)


def installed_argos_packages(package_dir: str = "", custom_directory: str = "") -> list[dict[str, str]]:
    """Return installed package metadata from the isolated runtime."""
    result = run_argos_operation("info", package_dir=package_dir, custom_directory=custom_directory)
    packages = result.get("packages", [])
    return [item for item in packages if isinstance(item, dict)] if isinstance(packages, list) else []


def argos_worker_script(custom_directory: str = "") -> Path:
    """Ensure the standalone worker is staged and return its path."""
    return _argos_worker_script(custom_directory)


class ArgosTranslateBackend(TranslationBackend):
    """Offline neural translation via language packs in the isolated Argos runtime."""

    def __init__(
        self,
        package_dir: str = "",
        custom_directory: str = "",
        name: str = "Argos Translate",
    ) -> None:
        self.package_dir = package_dir
        self.custom_directory = custom_directory
        self._name = str(name or "").strip() or "Argos Translate"
        self._child: ManagedProcess | None = None
        self._lock = threading.Lock()
        self._language_info: dict[str, Any] | None = None

    @property
    def name(self) -> str:
        """Return backend name."""
        return self._name

    def has_cached_languages(self) -> bool:
        """Return True when installed Argos language metadata is already cached."""
        return self._language_info is not None

    def available_languages(self) -> list[str]:
        """Return language codes from installed Argos packs."""
        try:
            result = self._installed_language_info()
            return sorted({str(code) for code in result.get("languages", []) if str(code).strip()})
        except TranslationError as exc:
            logger.debug("Argos runtime unavailable: %s", exc)
            return []

    def invalidate_languages_cache(self) -> None:
        """Clear cached installed-language metadata after package changes."""
        self._language_info = None
        self.close()

    def available_target_languages(self, source_lang: str) -> list[str]:
        """Return installed target languages available from *source_lang*."""
        try:
            result = self._installed_language_info()
            pairs = result.get("pairs", [])
            return sorted(
                {
                    str(pair[1])
                    for pair in pairs
                    if isinstance(pair, list)
                    and len(pair) == 2
                    and pair[0] == source_lang
                }
            )
        except TranslationError as exc:
            logger.debug("Argos runtime unavailable: %s", exc)
            return []

    def _installed_language_info(self) -> dict[str, Any]:
        """Load installed language metadata once per backend instance."""
        if self._language_info is None:
            self._language_info = run_argos_operation(
                "info", package_dir=self.package_dir, custom_directory=self.custom_directory
            )
        return self._language_info

    def _ensure_worker_started(self) -> ManagedProcess:
        if self._child is None or self._child.process.poll() is not None:
            self.close()
            logger.info("Starting isolated Argos Translate worker process")
            worker_cmd, worker_env = venv_worker_command(
                argos_runtime_python(self.custom_directory),
                Path(str(_argos_worker_script(self.custom_directory))),
            )
            self._child = ManagedProcess(
                worker_cmd,
                env=worker_env,
                label="Argos",
            )
        return self._child

    def _send_worker_request(self, request: dict[str, Any], *, timeout: float) -> dict[str, Any]:
        try:
            if not argos_runtime_ready(self.custom_directory):
                raise TranslationError(
                    "Argos runtime is not installed. Install it in Settings → Translation → Argos."
                )
            child = self._ensure_worker_started()
            child.send(json.dumps(request))
            for line in child.receive(threading.Event(), timeout):
                if not line.startswith("RESULT:"):
                    continue
                result = json.loads(line.removeprefix("RESULT:"))
                if not isinstance(result, dict):
                    self.close()
                    raise TranslationError("Argos runtime returned an invalid response.")
                if error := result.get("error"):
                    raise TranslationError(str(error))
                return result
            self.close()
            raise TranslationError("Argos runtime stopped without returning a response.")
        except OCRError as exc:
            self.close()
            raise TranslationError(str(exc)) from exc
        except (OSError, ValueError) as exc:
            self.close()
            raise TranslationError(f"Argos runtime operation failed: {exc}") from exc

    def warmup(self, source_lang: str = "", target_lang: str = "") -> None:
        """Pre-start the isolated worker and preload Argos translation modules/models."""
        if not argos_runtime_ready(self.custom_directory):
            return
        started = time.perf_counter()
        logger.info("Warming up Argos Translate worker (pair=%s->%s)", source_lang or "-", target_lang or "-")
        with self._lock:
            self._send_worker_request(
                {
                    "action": "warmup",
                    "package_dir": str(argos_package_dir_from_setting(self.package_dir)),
                    "source": source_lang,
                    "target": target_lang,
                },
                timeout=180,
            )
        logger.info("Argos Translate worker warmed up (elapsed=%.0fms)", (time.perf_counter() - started) * 1000.0)

    def translate(self, text: str, source_lang: str, target_lang: str) -> str:
        """Translate text using installed packs."""
        pkg_dir = str(argos_package_dir_from_setting(self.package_dir))
        started = time.perf_counter()
        logger.debug(
            "Argos worker translate request: languages=%s->%s chars=%d package_dir=%s",
            source_lang,
            target_lang,
            len(text),
            pkg_dir,
        )
        with self._lock:
            result = self._send_worker_request(
                {
                    "action": "translate",
                    "package_dir": pkg_dir,
                    "text": text,
                    "source": source_lang,
                    "target": target_lang,
                },
                timeout=900,
            )
            translated = str(result.get("text", ""))
        logger.debug(
            "Argos worker translate completed: languages=%s->%s output_chars=%d elapsed=%.0fms",
            source_lang,
            target_lang,
            len(translated),
            (time.perf_counter() - started) * 1000.0,
        )
        return translated

    def close(self) -> None:
        """Stop the persistent isolated Argos worker."""
        if self._child is not None:
            logger.info("Stopping isolated Argos Translate worker process")
            self._child.stop()
            self._child = None


def load_argos_backend(
    package_dir: str = "",
    custom_directory: str = "",
    *,
    name: str = "Argos Translate",
) -> ArgosTranslateBackend | None:
    """Return the Argos backend only when the managed runtime is installed."""
    if not argos_runtime_ready(custom_directory):
        return None
    return ArgosTranslateBackend(package_dir, custom_directory, name=name)


def run_argos_install_cli(
    package_dir: str,
    pairs: list[tuple[str, str]],
    custom_directory: str = "",
) -> None:
    """Install selected Argos language packs in the isolated runtime."""
    if not argos_runtime_ready(custom_directory):
        raise TranslationError("Argos runtime is not installed. Install it in Settings → Translation → Argos.")
    logger.info("Installing %d Argos language pack(s): %s", len(pairs), ", ".join(f"{s}->{t}" for s, t in pairs))
    run_argos_operation(
        "install",
        package_dir=package_dir,
        custom_directory=custom_directory,
        payload={"pairs": [[src, tgt] for src, tgt in pairs]},
        timeout=1800,
    )


def uninstall_argos_packages(
    pairs: list[tuple[str, str]] | None = None,
    *,
    remove_all: bool = False,
    package_dir: str = "",
    custom_directory: str = "",
) -> int:
    """Uninstall selected or all Argos language packs via the isolated runtime."""
    if not argos_runtime_ready(custom_directory):
        raise TranslationError("Argos runtime is not installed. Install it in Settings → Translation → Argos.")
    logger.info(
        "Uninstalling Argos language packs (all=%s, count=%d)",
        remove_all,
        len(pairs or []),
    )
    payload: dict[str, Any] = {
        "all": bool(remove_all),
        "pairs": [[src, tgt] for src, tgt in (pairs or [])],
    }
    result = run_argos_operation(
        "uninstall",
        package_dir=package_dir,
        custom_directory=custom_directory,
        payload=payload,
        timeout=300,
    )
    removed = result.get("removed", 0)
    return int(removed) if isinstance(removed, int | float | str) else 0
