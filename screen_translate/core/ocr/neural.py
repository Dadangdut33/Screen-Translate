"""App-managed neural OCR runtimes, model downloads, and warm worker clients."""

from __future__ import annotations

import base64
import io
import json
import os
import shutil
import sys
import threading
from collections.abc import Callable
from dataclasses import asdict
from importlib.resources import files
from pathlib import Path
from typing import Any

from PIL.Image import Image

from .base import OCRBackend, OCRError
from .catalog import (
    RUNTIME_PACKAGES,
    NeuralOCRConfig,
    default_ocr_directory,
    engine_key,
    language_codes,
    paddle_model_names,
)
from .process import ManagedProcess, run_command
from .uv_runtime import find_uv

Progress = Callable[[str], None]
_PREFIX = "SCREEN_TRANSLATE_OCR:"


def runtime_directory(engine: str, custom_directory: str = "") -> Path:
    version = RUNTIME_PACKAGES[engine][0].split("==")[1]
    base = Path(custom_directory).expanduser() if custom_directory.strip() else default_ocr_directory() / "runtimes"
    return base / f"{engine_key(engine)}-{version}"


def runtime_python(engine: str, custom_directory: str = "") -> Path:
    return runtime_directory(engine, custom_directory) / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def runtime_ready(engine: str, custom_directory: str = "") -> bool:
    marker = runtime_directory(engine, custom_directory) / "screen-translate-runtime.json"
    try:
        return (
            runtime_python(engine, custom_directory).is_file()
            and json.loads(marker.read_text()) == list(RUNTIME_PACKAGES[engine])
        )
    except (OSError, ValueError):
        return False


def _worker_script(engine: str, custom_directory: str = "") -> Path:
    """Copy the packaged standalone worker into the managed runtime (also in frozen apps)."""
    target = runtime_directory(engine, custom_directory) / "screen_translate_ocr_worker.py"
    target.write_bytes(files("screen_translate.core.ocr").joinpath("runtime_worker.py").read_bytes())
    return target


def install_runtime(
    engine: str, cancel: threading.Event, progress: Progress, custom_directory: str = ""
) -> None:
    """Install optional frameworks into an isolated Python 3.13 environment."""
    directory = runtime_directory(engine, custom_directory)
    directory.parent.mkdir(parents=True, exist_ok=True)
    marker = directory / "screen-translate-runtime.json"
    marker.unlink(missing_ok=True)
    uv = find_uv()
    repair = runtime_python(engine, custom_directory).is_file()
    if not repair:
        progress("Creating the isolated Python environment…")
        if uv:
            run_command([uv, "venv", "--python", "3.13", "--seed", str(directory)], cancel, progress)
        elif not getattr(sys, "frozen", False) and (3, 12) <= sys.version_info[:2] <= (3, 13):
            run_command([sys.executable, "-m", "venv", str(directory)], cancel, progress)
        else:
            raise OCRError(
                "Use Install / repair runtime in OCR setup and accept the app-local uv installation."
            )
    progress("Installing OCR dependencies. The first installation may take several minutes…")
    python = str(runtime_python(engine, custom_directory))
    packages = list(RUNTIME_PACKAGES[engine])
    if uv:
        command = [uv, "pip", "install", "--python", python, *(["--reinstall"] if repair else []), *packages]
    else:
        command = [
            python, "-m", "pip", "install", "--disable-pip-version-check",
            *(["--force-reinstall"] if repair else []), *packages,
        ]
    run_command(command, cancel, progress)
    progress("Checking OCR runtime imports…")
    run_command([python, str(_worker_script(engine, custom_directory)), "--check", engine], cancel, progress)
    if cancel.is_set():
        raise OCRError("OCR operation cancelled.")
    marker.write_text(json.dumps(packages), encoding="utf-8")


def uninstall_runtime(engine: str, custom_directory: str = "") -> None:
    """Remove only this application's managed OCR runtime environment."""
    directory = runtime_directory(engine, custom_directory).resolve()
    version = RUNTIME_PACKAGES[engine][0].split("==")[1]
    expected_name = f"{engine_key(engine)}-{version}"
    if directory.name != expected_name or directory == Path(directory.anchor):
        raise OCRError("Invalid runtime directory; no files were deleted.")
    if not directory.exists():
        return
    marker = directory / "screen-translate-runtime.json"
    pyvenv_cfg = directory / "pyvenv.cfg"
    if not marker.is_file() and not pyvenv_cfg.is_file():
        raise OCRError("This directory is not an app-managed OCR runtime; no files were deleted.")
    shutil.rmtree(directory)


def model_marker(config: NeuralOCRConfig, language: str) -> Path:
    return config.model_root / "ready" / f"{config.model_id(language)}.json"


def model_ready(config: NeuralOCRConfig, language: str) -> bool:
    """Check both the completion marker and its files; partial downloads are not ready."""
    try:
        paths = json.loads(model_marker(config, language).read_text(encoding="utf-8"))
        root = config.model_root.resolve()
        return (
            bool(paths)
            and isinstance(paths, list)
            and all(
                (root / path).resolve().is_relative_to(root)
                and (root / path).is_file()
                and (root / path).stat().st_size > 0
                for path in paths
                if isinstance(path, str)
            )
            and all(isinstance(path, str) for path in paths)
        )
    except (OSError, ValueError, TypeError):
        return False


class NeuralOCRBackend(OCRBackend):
    """Lightweight proxy; all model imports, downloads and inference run in a child."""

    def __init__(self, config: NeuralOCRConfig) -> None:
        self.config = config
        self._child: ManagedProcess | None = None
        self._lock = threading.Lock()

    @property
    def name(self) -> str:
        return self.config.engine

    def detect_languages(self) -> list[str]:
        return language_codes(self.name)

    def close(self) -> None:
        if self._child is not None:
            self._child.stop()
            self._child = None

    def _request(
        self, operation: str, language: str, cancel: threading.Event, progress: Progress, image: Image | None = None
    ) -> dict[str, Any]:
        ready = (
            runtime_ready(self.name, self.config.runtime_directory)
            if self.config.runtime_directory
            else runtime_ready(self.name)
        )
        if not ready:
            raise OCRError(f"{self.name} runtime is not installed. Use Settings > OCR > {self.name} > Install runtime.")
        if operation == "ocr" and not model_ready(self.config, language):
            raise OCRError(
                f"{self.name} models for '{language}' are not downloaded. Download them in Settings > OCR > {self.name}."
            )
        config = asdict(self.config)
        config["language"] = language
        config["model_root"] = str(self.config.model_root.resolve())
        config["paddle_models"] = (
            paddle_model_names(language, self.config.variant, self.config.orientation)
            if self.name == "PaddleOCR"
            else {}
        )
        request = {"operation": operation, "config": config}
        if image is not None:
            buffer = io.BytesIO()
            image.save(buffer, format="PNG")
            request["image"] = base64.b64encode(buffer.getvalue()).decode("ascii")
        if self._child is None or self._child.process.poll() is not None:
            self.close()
            self._child = ManagedProcess(
                [
                    str(runtime_python(self.name, self.config.runtime_directory)),
                    "-u",
                    str(_worker_script(self.name, self.config.runtime_directory)),
                ]
            )
        try:
            self._child.send(json.dumps(request))
            for line in self._child.receive(cancel, 900 if operation == "prepare" else self.config.timeout):
                if not line.startswith(_PREFIX):
                    continue
                response = json.loads(line[len(_PREFIX) :])
                if not isinstance(response, dict):
                    raise OCRError("Invalid response from the OCR worker.")
                if not response.get("ok"):
                    raise OCRError(f"{self.name}: {response.get('error', 'OCR worker failed')}")
                return response
            raise OCRError(f"{self.name} worker exited unexpectedly. Check runtime installation and device settings.")
        except Exception:
            self.close()
            raise

    def _prepare_one(self, language: str, cancel: threading.Event, progress: Progress) -> None:
        marker = model_marker(self.config, language)
        marker.parent.mkdir(parents=True, exist_ok=True)
        (self.config.model_root / ".screen-translate-models").touch()
        marker.unlink(missing_ok=True)
        result = self._request("prepare", language, cancel, progress)
        if cancel.is_set():
            raise OCRError("OCR operation cancelled.")
        temporary = marker.with_suffix(".tmp")
        temporary.write_text(json.dumps(result["files"]), encoding="utf-8")
        temporary.replace(marker)
        if not model_ready(self.config, language):
            marker.unlink(missing_ok=True)
            raise OCRError("Model files could not be verified. Please retry the download.")

    def prepare(self, language: str, cancel: threading.Event, progress: Progress) -> None:
        """Download and validate models, marking them ready only after successful loading."""
        with self._lock:
            self.close()
            progress(f"Downloading and loading {self.name} models for {language}…")
            self._prepare_one(language, cancel, progress)

    def prepare_all(self, cancel: threading.Event, progress: Progress) -> None:
        """Download and validate all supported language models for this engine."""
        with self._lock:
            self.close()
            languages = language_codes(self.name)
            total = len(languages)
            for idx, language in enumerate(languages, start=1):
                if cancel.is_set():
                    raise OCRError("OCR operation cancelled.")
                if model_ready(self.config, language):
                    continue
                progress(f"[{idx}/{total}] Downloading and validating {self.name} models for '{language}'…")
                self._prepare_one(language, cancel, progress)

    def delete_models(self) -> None:
        """Remove only this application's marked model cache, never an arbitrary folder."""
        with self._lock:
            self.close()
            root = self.config.model_root.resolve()
            if not (root / ".screen-translate-models").is_file():
                raise OCRError("This directory is not an app-managed model cache; no files were deleted.")
            if root.name != engine_key(self.name) or root == Path(root.anchor):
                raise OCRError("Invalid model cache directory; no files were deleted.")
            shutil.rmtree(root)

    def extract_text(self, image: Image) -> str:
        return self.recognize(image, self.config.language, threading.Event())

    def recognize(self, image: Image, language: str, cancel: threading.Event) -> str:
        with self._lock:
            result = self._request("ocr", language, cancel, lambda _message: None, image)
            return str(result["text"])
