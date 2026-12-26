"""App-managed neural OCR runtimes, model downloads, and warm worker clients."""

from __future__ import annotations

import base64
import io
import json
import logging
import os
import re
import shutil
import stat
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import asdict
from functools import cache
from importlib.resources import files
from pathlib import Path
from typing import Any

import requests
from PIL.Image import Image, Resampling

from .base import OCRBackend, OCRError, OCRTextBlock
from .catalog import (
    DEFAULT_PADDLE_OCR_MODELS,
    EASYOCR_CONFIG_RAW_URL,
    EASYOCR_READER_RAW_URL,
    PADDLE_HF_API_URL,
    PADDLE_LANGS_RAW_URL,
    PADDLE_OCR_PIPELINE_RAW_URL,
    RUNTIME_PACKAGES,
    NeuralOCRConfig,
    PaddleModelSpec,
    default_gpu_device,
    device_bucket,
    engine_key,
    get_paddle_ocr_models,
    language_codes,
    paddle_model_names,
    paddle_model_spec,
    paddle_recognition_models,
    parse_easyocr_language_groups,
    parse_easyocr_standard_recognizers,
    parse_paddle_hf_models,
    parse_paddle_upstream_catalog,
    profile_language_codes,
    read_all_custom_profile_languages,
    write_cached_languages,
    write_cached_paddle_models,
    write_cached_versions,
)
from .download_progress import DownloadProgress, DownloadReporter
from .model_catalog import (
    OCRModelSpec,
    easyocr_model_names,
    easyocr_recognition_models,
    get_engine_models,
    parse_easyocr_config_models,
    write_cached_engine_models,
)
from .process import ManagedProcess, run_command, venv_worker_command
from .uv_runtime import (
    default_runtime_base_directory,
    find_uv,
    resolve_compatible_python_version,
)

Progress = Callable[[str], None]
logger = logging.getLogger(__name__)
_PREFIX = "SCREEN_TRANSLATE_OCR:"
_EASYOCR_ARCHIVE_PROGRESS = re.compile(r"^Progress:\s*\|[^|]*\|\s*(\d+(?:\.\d+)?)%")
_STABLE_VERSION_RE = re.compile(r"^\d+(?:\.\d+)*$")
_PYPI_PACKAGES = {"PaddleOCR": "paddleocr", "EasyOCR": "easyocr"}
PADDLE_CUDA_INDEX_URL = "https://www.paddlepaddle.org.cn/packages/stable/cu126/"
EASYOCR_CUDA_INDEX_URL = "https://download.pytorch.org/whl/cu126"


def is_gpu_device(device: str) -> bool:
    """Return True when *device* selects GPU acceleration rather than CPU."""
    return device.strip().lower() not in {"", "cpu"}


def _stable_version_tuple(version: str) -> tuple[int, ...] | None:
    cleaned = version.strip().lstrip("vV")
    if not _STABLE_VERSION_RE.match(cleaned):
        return None
    return tuple(int(part) for part in cleaned.split("."))


def _compare_versions(left: str, right: str) -> int:
    lt = _stable_version_tuple(left)
    rt = _stable_version_tuple(right)
    if lt is None or rt is None:
        return 0 if left.strip() == right.strip() else -1
    max_len = max(len(lt), len(rt))
    lt_pad = lt + (0,) * (max_len - len(lt))
    rt_pad = rt + (0,) * (max_len - len(rt))
    return -1 if lt_pad < rt_pad else (1 if lt_pad > rt_pad else 0)


def _baseline_version(engine: str) -> str:
    return RUNTIME_PACKAGES[engine][0].split("==")[1]


def _legacy_runtime_device(engine: str, legacy_dir: Path) -> str:
    marker = legacy_dir / "screen-translate-runtime.json"
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    if isinstance(data, list) and data == list(RUNTIME_PACKAGES[engine]):
        return "cpu"
    if isinstance(data, dict) and data.get("engine") == engine:
        return str(data.get("device", "")).strip() or "cpu"
    return ""


def runtime_directory(engine: str, custom_directory: str = "", device: str = "") -> Path:
    version = _baseline_version(engine)
    base = (
        Path(custom_directory).expanduser()
        if custom_directory.strip()
        else default_runtime_base_directory()
    )
    legacy = base / f"{engine_key(engine)}-{version}"
    bucket = device_bucket(device)
    if not bucket:
        return legacy
    scoped = base / f"{engine_key(engine)}-{version}-{bucket}"
    if (scoped / "screen-translate-runtime.json").is_file() or (scoped / "pyvenv.cfg").is_file():
        return scoped
    if (legacy / "screen-translate-runtime.json").is_file():
        legacy_dev = _legacy_runtime_device(engine, legacy)
        if device_bucket(legacy_dev or "cpu") == bucket:
            return legacy
    return scoped


def runtime_python(engine: str, custom_directory: str = "", device: str = "") -> Path:
    return runtime_directory(engine, custom_directory, device) / (
        "Scripts/python.exe" if os.name == "nt" else "bin/python"
    )


def _read_runtime_marker_at(engine: str, directory: Path) -> tuple[str, list[str]] | None:
    marker = directory / "screen-translate-runtime.json"
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if isinstance(data, list) and data == list(RUNTIME_PACKAGES[engine]):
        return _baseline_version(engine), list(data)
    if (
        isinstance(data, dict)
        and data.get("engine") == engine
        and isinstance(data.get("version"), str)
        and data["version"].strip()
        and isinstance(data.get("packages"), list)
    ):
        return data["version"].strip(), [str(p) for p in data["packages"]]
    return None


def _read_runtime_marker(engine: str, custom_directory: str = "", device: str = "") -> tuple[str, list[str]] | None:
    return _read_runtime_marker_at(engine, runtime_directory(engine, custom_directory, device))


def _probe_devices(engine: str, device: str) -> tuple[str, ...]:
    if device.strip():
        return (device.strip(),)
    return ("", default_gpu_device(engine), "cpu")


def installed_neural_runtime_version(engine: str, custom_directory: str = "", device: str = "") -> str:
    """Return the installed package version recorded for an app-managed neural runtime."""
    for dev in _probe_devices(engine, device):
        if not runtime_python(engine, custom_directory, dev).is_file():
            continue
        parsed = _read_runtime_marker(engine, custom_directory, dev)
        if parsed is not None:
            return parsed[0]
    return ""


def installed_neural_runtime_device(engine: str, custom_directory: str = "", device: str = "") -> str:
    """Return the compute device recorded for an installed neural runtime ('cpu' for legacy markers)."""
    for dev in _probe_devices(engine, device):
        if not runtime_python(engine, custom_directory, dev).is_file():
            continue
        marker_dir = runtime_directory(engine, custom_directory, dev)
        marker = marker_dir / "screen-translate-runtime.json"
        try:
            data = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("engine") == engine:
            recorded = str(data.get("device", "")).strip()
            return recorded or "cpu"
        if _read_runtime_marker_at(engine, marker_dir) is not None:
            return "cpu"
    return ""


def runtime_ready(engine: str, custom_directory: str = "", device: str = "") -> bool:
    for dev in _probe_devices(engine, device):
        if runtime_python(engine, custom_directory, dev).is_file() and (
            _read_runtime_marker(engine, custom_directory, dev) is not None
        ):
            return True
    return False


def _worker_script(engine: str, custom_directory: str = "", device: str = "") -> Path:
    """Copy the packaged standalone worker into the managed runtime (also in frozen apps)."""
    target = runtime_directory(engine, custom_directory, device) / "screen_translate_ocr_worker.py"
    data = files("screen_translate.core.ocr").joinpath("runtime_worker.py").read_bytes()
    if not target.is_file() or target.read_bytes() != data:
        target.write_bytes(data)
    return target


def fetch_available_neural_versions(engine: str, cancel: threading.Event | None = None) -> list[str]:
    """Fetch stable release versions for *engine* from PyPI (newest first)."""
    pkg = _PYPI_PACKAGES.get(engine)
    if not pkg:
        raise OCRError(f"Unsupported neural OCR engine: {engine}")
    if cancel is not None and cancel.is_set():
        raise OCRError("OCR operation cancelled.")
    try:
        response = requests.get(f"https://pypi.org/pypi/{pkg}/json", timeout=10)
        response.raise_for_status()
        payload = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise OCRError(f"Could not check {engine} versions on PyPI: {exc}") from None

    if cancel is not None and cancel.is_set():
        raise OCRError("OCR operation cancelled.")

    releases = payload.get("releases", {}) if isinstance(payload, dict) else {}
    versions: list[str] = []
    if isinstance(releases, dict):
        for ver, files_list in releases.items():
            if not isinstance(ver, str) or _stable_version_tuple(ver) is None:
                continue
            if isinstance(files_list, list) and files_list and all(
                isinstance(entry, dict) and entry.get("yanked", False) for entry in files_list
            ):
                continue
            if not isinstance(files_list, list) or not files_list:
                continue
            versions.append(ver)

    info_version = str(payload.get("info", {}).get("version", "")).strip() if isinstance(payload, dict) else ""
    if info_version and _stable_version_tuple(info_version) is not None and info_version not in versions:
        versions.append(info_version)

    baseline = _baseline_version(engine)
    if baseline not in versions:
        versions.append(baseline)

    versions.sort(key=lambda v: _stable_version_tuple(v) or (0,), reverse=True)
    result = versions[:25]
    write_cached_versions(engine, result, result[0] if result else baseline)
    logger.debug("Fetched %d %s versions from PyPI (latest=%s)", len(result), engine, result[0] if result else baseline)
    return result


def fetch_paddle_ocr_models(cancel: threading.Event | None = None) -> list[PaddleModelSpec]:
    """Fetch available official PaddleOCR model profiles from Hugging Face and update the local cache."""
    if cancel is not None and cancel.is_set():
        raise OCRError("OCR operation cancelled.")
    try:
        response = requests.get(
            PADDLE_HF_API_URL,
            timeout=10,
            headers={"User-Agent": "Screen-Translate"},
        )
        response.raise_for_status()
        payload = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise OCRError(f"Could not fetch PaddleOCR models from Hugging Face: {exc}") from None

    if cancel is not None and cancel.is_set():
        raise OCRError("OCR operation cancelled.")

    repo_ids = [
        str(item.get("id", ""))
        for item in payload
        if isinstance(item, dict) and item.get("id")
    ] if isinstance(payload, list) else []
    models = parse_paddle_hf_models(repo_ids)
    if models:
        write_cached_paddle_models(models)
        logger.debug("Fetched %d PaddleOCR models from Hugging Face", len(models))
        return models
    logger.debug("Using fallback default PaddleOCR models (%d entries)", len(DEFAULT_PADDLE_OCR_MODELS))
    return list(DEFAULT_PADDLE_OCR_MODELS)


def fetch_easyocr_models(cancel: threading.Event | None = None) -> list[OCRModelSpec]:
    """Fetch official EasyOCR detection and recognition models from upstream ``config.py`` and cache them."""
    if cancel is not None and cancel.is_set():
        raise OCRError("OCR operation cancelled.")
    try:
        response = requests.get(
            EASYOCR_CONFIG_RAW_URL,
            timeout=10,
            headers={"User-Agent": "Screen-Translate"},
        )
        response.raise_for_status()
        source = response.text
    except requests.RequestException as exc:
        raise OCRError(f"Could not fetch EasyOCR model catalog: {exc}") from None

    if cancel is not None and cancel.is_set():
        raise OCRError("OCR operation cancelled.")

    models = parse_easyocr_config_models(source)
    if not models:
        raise OCRError("No EasyOCR models parsed from upstream config.")
    write_cached_engine_models("EasyOCR", models)
    logger.debug("Fetched %d EasyOCR models from upstream config", len(models))
    return models


def fetch_available_neural_languages(engine: str, cancel: threading.Event | None = None) -> list[str]:
    """Fetch supported language keys for *engine* from its upstream repo and cache them."""
    if cancel is not None and cancel.is_set():
        raise OCRError("OCR operation cancelled.")
    headers = {"User-Agent": "Screen-Translate"}
    if engine == "EasyOCR":
        try:
            response = requests.get(EASYOCR_CONFIG_RAW_URL, timeout=10, headers=headers)
            response.raise_for_status()
            source = response.text
        except requests.RequestException as exc:
            raise OCRError(f"Could not fetch EasyOCR language list: {exc}") from None
        if cancel is not None and cancel.is_set():
            raise OCRError("OCR operation cancelled.")
        groups = parse_easyocr_language_groups(source)
        langs = sorted({code for codes in groups.values() for code in codes})
        if not langs:
            raise OCRError("No languages parsed from upstream EasyOCR config.")
        recognizers: dict[str, str] = {}
        try:
            reader_resp = requests.get(EASYOCR_READER_RAW_URL, timeout=10, headers=headers)
            if reader_resp.ok:
                recognizers = parse_easyocr_standard_recognizers(reader_resp.text, groups)
        except (requests.RequestException, SyntaxError):
            recognizers = {}
        if cancel is not None and cancel.is_set():
            raise OCRError("OCR operation cancelled.")
        write_cached_languages("EasyOCR", langs, groups=groups, recognizers=recognizers or None)
        logger.debug(
            "Fetched %d EasyOCR languages (%d recognizer mappings) from upstream",
            len(langs),
            len(recognizers),
        )
        return langs

    if engine == "PaddleOCR":
        try:
            langs_resp = requests.get(PADDLE_LANGS_RAW_URL, timeout=10, headers=headers)
            langs_resp.raise_for_status()
            langs_source = langs_resp.text
        except requests.RequestException as exc:
            raise OCRError(f"Could not fetch PaddleOCR language list: {exc}") from None
        if cancel is not None and cancel.is_set():
            raise OCRError("OCR operation cancelled.")
        ocr_source = ""
        try:
            ocr_resp = requests.get(PADDLE_OCR_PIPELINE_RAW_URL, timeout=10, headers=headers)
            if ocr_resp.ok:
                ocr_source = ocr_resp.text
        except requests.RequestException:
            ocr_source = ""
        if cancel is not None and cancel.is_set():
            raise OCRError("OCR operation cancelled.")
        langs, groups, version_langs = parse_paddle_upstream_catalog(langs_source, ocr_source)
        if not langs:
            raise OCRError("No languages parsed from upstream PaddleOCR catalog.")
        write_cached_languages("PaddleOCR", langs, groups=groups, version_langs=version_langs or None)
        logger.debug(
            "Fetched %d PaddleOCR languages (%d groups, %d version maps) from upstream",
            len(langs),
            len(groups),
            len(version_langs),
        )
        return langs

    raise OCRError(f"Unsupported neural OCR engine: {engine}")


def check_neural_runtime_update(
    engine: str,
    cancel: threading.Event,
    progress: Progress,
    *,
    custom_directory: str = "",
    target_version: str = "latest",
    device: str = "",
) -> dict[str, object]:
    """Check PyPI for available versions and compare with the installed runtime."""
    progress(f"Checking PyPI for {engine} updates…")
    versions = fetch_available_neural_versions(engine, cancel)
    installed = installed_neural_runtime_version(engine, custom_directory, device)
    latest = versions[0] if versions else _baseline_version(engine)
    requested = target_version.strip() or "latest"
    target = latest if requested == "latest" else requested
    if not installed:
        update_available = False
    elif requested == "latest":
        update_available = _compare_versions(installed, latest) < 0
    else:
        update_available = installed != target
    progress(
        f"{engine}: installed {installed or 'none'}, latest {latest}."
    )
    return {
        "installed_version": installed,
        "latest_version": latest,
        "target_version": target,
        "available_versions": versions,
        "update_available": update_available,
    }


def _packages_for_version(engine: str, resolved_version: str) -> list[str]:
    if resolved_version == _baseline_version(engine):
        return list(RUNTIME_PACKAGES[engine])
    if engine == "PaddleOCR":
        return [f"paddleocr=={resolved_version}", "paddlepaddle>=3.0.0"]
    return [f"easyocr=={resolved_version}"]


def _pip_install_command(
    uv: str | None,
    python: str,
    packages: list[str],
    *,
    repair: bool = False,
    index_url: str = "",
) -> list[str]:
    if uv:
        cmd = [uv, "pip", "install", "--python", python, "--upgrade"]
        if repair:
            cmd.append("--reinstall")
        if index_url:
            cmd.extend(["--index-url", index_url])
        cmd.extend(packages)
        return cmd
    cmd = [python, "-m", "pip", "install", "--disable-pip-version-check", "--upgrade"]
    if repair:
        cmd.append("--force-reinstall")
    if index_url:
        cmd.extend(["--index-url", index_url])
    cmd.extend(packages)
    return cmd


def _pip_uninstall_quiet(
    uv: str | None,
    python: str,
    packages: list[str],
    cancel: threading.Event,
    progress: Progress,
) -> None:
    cmd = [uv, "pip", "uninstall", "--python", python, *packages] if uv else [python, "-m", "pip", "uninstall", "-y", *packages]
    try:
        run_command(cmd, cancel, progress)
    except OCRError:
        if cancel.is_set():
            raise


def install_runtime(
    engine: str,
    cancel: threading.Event,
    progress: Progress,
    custom_directory: str = "",
    *,
    version: str = "latest",
    device: str = "cpu",
) -> None:
    """Install optional frameworks into an isolated Python environment matched to version and device."""
    selected_device = device.strip() or "cpu"
    wants_gpu = is_gpu_device(selected_device)
    directory = runtime_directory(engine, custom_directory, selected_device)
    directory.parent.mkdir(parents=True, exist_ok=True)
    marker = directory / "screen-translate-runtime.json"
    marker.unlink(missing_ok=True)
    uv = find_uv()

    requested = version.strip() or "latest"
    if requested == "latest":
        progress(f"Resolving latest {engine} version…")
        try:
            versions = fetch_available_neural_versions(engine, cancel)
            resolved_version = versions[0] if versions else _baseline_version(engine)
        except OCRError:
            if cancel.is_set():
                raise
            resolved_version = _baseline_version(engine)
    else:
        resolved_version = requested

    logger.info(
        "Installing %s runtime: version=%s device=%s directory=%s",
        engine,
        resolved_version,
        selected_device,
        directory,
    )

    repair = runtime_python(engine, custom_directory, selected_device).is_file()
    if not repair:
        if uv:
            specs: list[tuple[str, str | None]] = (
                [("paddleocr", resolved_version), ("paddlepaddle", None)]
                if engine == "PaddleOCR"
                else [("easyocr", resolved_version), ("torch", None)]
            )
            progress(f"Checking compatible Python version for {engine} {resolved_version}…")
            target_py, py_reason = resolve_compatible_python_version(specs, fallback="3.13")
            progress(f"Creating isolated environment with {py_reason}…")
            run_command([uv, "venv", "--python", target_py, "--seed", str(directory)], cancel, progress)
        elif not getattr(sys, "frozen", False) and (3, 12) <= sys.version_info[:2] <= (3, 13):
            progress("Creating the isolated Python environment…")
            run_command([sys.executable, "-m", "venv", str(directory)], cancel, progress)
        else:
            raise OCRError(
                "Use Install / repair runtime in OCR setup and accept the app-local uv installation."
            )

    device_label = "GPU" if wants_gpu else "CPU"
    progress(
        f"Installing {engine} {resolved_version} ({device_label} runtime). "
        "The first installation may take several minutes…"
    )
    python = str(runtime_python(engine, custom_directory, selected_device))

    if engine == "PaddleOCR" and wants_gpu and sys.platform != "darwin":
        if repair:
            _pip_uninstall_quiet(uv, python, ["paddlepaddle"], cancel, progress)
        paddle_gpu_pkg = (
            "paddlepaddle-gpu==3.3.1"
            if resolved_version == _baseline_version(engine)
            else "paddlepaddle-gpu>=3.0.0"
        )
        progress(f"Installing CUDA-enabled {paddle_gpu_pkg} for PaddleOCR GPU…")
        try:
            run_command(
                _pip_install_command(
                    uv,
                    python,
                    [paddle_gpu_pkg],
                    repair=repair,
                    index_url=PADDLE_CUDA_INDEX_URL,
                ),
                cancel,
                progress,
            )
        except OCRError:
            if cancel.is_set():
                raise
            progress("CUDA index wheel failed; trying default PyPI for paddlepaddle-gpu…")
            run_command(
                _pip_install_command(uv, python, [paddle_gpu_pkg], repair=repair),
                cancel,
                progress,
            )
        paddleocr_pkg = f"paddleocr=={resolved_version}"
        run_command(
            _pip_install_command(uv, python, [paddleocr_pkg], repair=False),
            cancel,
            progress,
        )
        packages = [paddleocr_pkg, paddle_gpu_pkg]
    elif engine == "EasyOCR" and selected_device.lower() == "cuda" and sys.platform != "darwin":
        progress("Installing CUDA-enabled PyTorch for EasyOCR GPU…")
        try:
            run_command(
                _pip_install_command(
                    uv,
                    python,
                    ["torch", "torchvision"],
                    repair=repair,
                    index_url=EASYOCR_CUDA_INDEX_URL,
                ),
                cancel,
                progress,
            )
        except OCRError:
            if cancel.is_set():
                raise
            progress("CUDA PyTorch wheel failed; falling back to default PyPI…")
            run_command(
                _pip_install_command(uv, python, ["torch", "torchvision"], repair=repair),
                cancel,
                progress,
            )
        easyocr_pkg = f"easyocr=={resolved_version}"
        run_command(
            _pip_install_command(uv, python, [easyocr_pkg], repair=False),
            cancel,
            progress,
        )
        packages = [easyocr_pkg, "torch+cu126", "torchvision+cu126"]
    else:
        if engine == "PaddleOCR" and repair:
            _pip_uninstall_quiet(uv, python, ["paddlepaddle-gpu"], cancel, progress)
        packages = _packages_for_version(engine, resolved_version)
        run_command(
            _pip_install_command(uv, python, packages, repair=repair),
            cancel,
            progress,
        )

    progress("Checking OCR runtime imports…")
    run_command(
        [python, str(_worker_script(engine, custom_directory, selected_device)), "--check", engine],
        cancel,
        progress,
    )
    if cancel.is_set():
        raise OCRError("OCR operation cancelled.")
    marker.write_text(
        json.dumps(
            {
                "engine": engine,
                "version": resolved_version,
                "device": selected_device,
                "packages": packages,
            }
        ),
        encoding="utf-8",
    )


def uninstall_runtime(engine: str, custom_directory: str = "", device: str = "") -> None:
    """Remove only this application's managed OCR runtime environment."""
    directory = runtime_directory(engine, custom_directory, device).resolve()
    version = RUNTIME_PACKAGES[engine][0].split("==")[1]
    base_name = f"{engine_key(engine)}-{version}"
    allowed_names = {base_name, f"{base_name}-cpu", f"{base_name}-gpu"}
    if directory.name not in allowed_names or directory == Path(directory.anchor):
        raise OCRError("Invalid runtime directory; no files were deleted.")
    if not directory.exists():
        return
    marker = directory / "screen-translate-runtime.json"
    pyvenv_cfg = directory / "pyvenv.cfg"
    if not marker.is_file() and not pyvenv_cfg.is_file():
        raise OCRError("This directory is not an app-managed OCR runtime; no files were deleted.")
    logger.info("Uninstalling %s runtime at %s", engine, directory)
    shutil.rmtree(directory)


def model_marker(config: NeuralOCRConfig, language: str) -> Path:
    return config.model_root / "ready" / f"{config.model_id(language)}.json"


def _is_ignorable_manifest_path(relative: str) -> bool:
    """Return True for transient HuggingFace/cache lock entries stored in legacy manifests."""
    rel = Path(relative)
    if any(part.startswith(".") for part in rel.parts):
        return True
    return rel.suffix.lower() in {".lock", ".tmp", ".part"}


def _model_file_ready(root: Path, path: str) -> bool:
    try:
        resolved = (root / path).resolve()
        if not resolved.is_relative_to(root):
            return False
        info = resolved.stat()
        return stat.S_ISREG(info.st_mode) and info.st_size > 0
    except (OSError, ValueError, RuntimeError):
        return False


def _marker_files_ready_at(
    root: Path,
    marker_path: Path,
    recognizer: str = "",
    *,
    file_ready: Callable[[Path, str], bool] = _model_file_ready,
) -> bool:
    try:
        paths = json.loads(marker_path.read_text(encoding="utf-8"))
        if not paths or not isinstance(paths, list) or not all(isinstance(path, str) for path in paths):
            return False
        required_files = [path for path in paths if not _is_ignorable_manifest_path(path)]
        if not required_files:
            return False
        if recognizer:
            # A catalog refresh can change which recognizer a language uses.
            model_root = Path("paddlex", "official_models")
            saved_models = {
                relative.parts[2] for path in required_files
                if (relative := Path(path)).is_relative_to(model_root) and len(relative.parts) > 3
            }
            if saved_models and recognizer not in saved_models:
                return False
        return all(file_ready(root, path) for path in required_files)
    except (OSError, ValueError, TypeError):
        return False


def _matching_paddle_markers(config: NeuralOCRConfig, language: str) -> list[Path]:
    """Find markers for languages that share a recognizer in this profile and device."""
    ready_dir = config.model_root / "ready"
    if not ready_dir.is_dir():
        return []
    device_tok = config.device.replace(":", "_")
    ori_tok = "rotated" if config.orientation else "plain"
    suffix = f"-{config.variant}-{ori_tok}-{device_tok}"
    recognizers = paddle_recognition_models(
        profile_language_codes("PaddleOCR", config.variant), paddle_model_spec(config.variant)
    )
    target_model = recognizers.get(language)
    if target_model is None:
        return []
    matched: list[Path] = []
    for marker_file in sorted(ready_dir.glob("*.json")):
        stem = marker_file.stem
        if not stem.endswith(suffix):
            continue
        lang = stem[: -len(suffix)]
        if recognizers.get(lang) == target_model:
            matched.append(marker_file)
    return matched


def _matching_easyocr_markers(config: NeuralOCRConfig, language: str) -> list[Path]:
    """Find markers for EasyOCR languages that share a recognizer in this profile and device."""
    ready_dir = config.model_root / "ready"
    if not ready_dir.is_dir():
        return []
    device_tok = config.device.replace(":", "_")
    uses_bare_markers = config.variant in {"", "mobile", "craft_standard"}
    suffixes = (
        (f"-{device_tok}", f"-{config.variant}-{device_tok}")
        if uses_bare_markers and config.variant
        else (f"-{device_tok}",) if uses_bare_markers else (f"-{config.variant}-{device_tok}",)
    )
    recognizers = easyocr_recognition_models(profile_language_codes("EasyOCR", config.variant), config.variant)
    target_model = recognizers.get(language)
    if target_model is None:
        return []
    matched: list[Path] = []
    for marker_file in sorted(ready_dir.glob("*.json")):
        stem = marker_file.stem
        for suffix in suffixes:
            if not stem.endswith(suffix):
                continue
            lang = stem[: -len(suffix)]
            if recognizers.get(lang) == target_model:
                matched.append(marker_file)
                break
    return matched


def model_ready(config: NeuralOCRConfig, language: str) -> bool:
    """Check both the completion marker and its files; partial downloads are not ready."""
    try:
        root = config.model_root.resolve()
        marker = model_marker(config, language)
        if config.engine != "PaddleOCR":
            if _marker_files_ready_at(root, marker):
                return True
            return any(
                sibling != marker and _marker_files_ready_at(root, sibling)
                for sibling in _matching_easyocr_markers(config, language)
            )
        recognizer = paddle_model_names(language, config.variant)["text_recognition"]
        if _marker_files_ready_at(root, marker, recognizer):
            return True
        return any(
            sibling != marker and _marker_files_ready_at(root, sibling, recognizer)
            for sibling in _matching_paddle_markers(config, language)
        )
    except (OSError, ValueError, TypeError):
        return False


def installed_neural_variants(config: NeuralOCRConfig) -> dict[str, list[str]]:
    """Discover all installed model variants for *config.engine* at its active device/orientation."""
    ready_dir = config.model_root / "ready"
    if not ready_dir.is_dir():
        return {}

    candidates: list[str] = []
    if config.variant.strip():
        candidates.append(config.variant.strip())

    if config.engine == "PaddleOCR":
        for p_spec in get_paddle_ocr_models():
            if p_spec.id not in candidates:
                candidates.append(p_spec.id)
    elif config.engine == "EasyOCR":
        for e_spec in get_engine_models("EasyOCR"):
            if e_spec.id not in candidates:
                candidates.append(e_spec.id)
        for default_id in ("craft_standard", "mobile"):
            if default_id not in candidates:
                candidates.append(default_id)

    langs = language_codes(config.engine)
    custom_by_variant = read_all_custom_profile_languages(config.engine)
    all_known_langs = set(langs)
    for entries in custom_by_variant.values():
        all_known_langs.update(entry.key for entry in entries)
    langs_set = all_known_langs
    langs_by_len = sorted(all_known_langs, key=len, reverse=True)
    device_tok = config.device.replace(":", "_")
    if device_tok not in {"cpu", "cuda", "mps", "gpu_0"}:
        return {}
    orientation = "rotated" if config.orientation else "plain"
    marker_suffix = f"-{orientation}-{device_tok}" if config.engine == "PaddleOCR" else f"-{device_tok}"

    variant_to_langs: dict[str, set[str]] = {}
    bare_easyocr_langs: set[str] = set()
    for marker_file in sorted(ready_dir.glob("*.json")):
        stem = marker_file.stem
        if not stem.endswith(marker_suffix):
            continue
        head = stem[: -len(marker_suffix)]
        if config.engine == "EasyOCR" and head in langs_set:
            bare_easyocr_langs.add(head)
            continue
        for lang in langs_by_len:
            if head.startswith(f"{lang}-"):
                variant = head[len(lang) + 1 :].strip()
                if variant:
                    variant_to_langs.setdefault(variant, set()).add(lang)
                    if variant not in candidates:
                        candidates.append(variant)
                break

    installed: dict[str, list[str]] = {}
    root = config.model_root.resolve()
    file_ready = cache(_model_file_ready)

    @cache
    def marker_ready(marker: Path, recognizer: str = "") -> bool:
        return _marker_files_ready_at(root, marker, recognizer, file_ready=file_ready)

    for variant in candidates:
        uses_bare_markers = config.engine == "EasyOCR" and variant in {"", "mobile", "craft_standard"}
        if uses_bare_markers:
            matched_langs = bare_easyocr_langs | variant_to_langs.get(variant, set())
        else:
            matched_langs = variant_to_langs.get(variant, set())
        if not matched_langs:
            continue
        variant_suffix = marker_suffix if uses_bare_markers else f"-{variant}{marker_suffix}"
        variant_langs = profile_language_codes(config.engine, variant)
        if config.engine == "PaddleOCR":
            try:
                spec = paddle_model_spec(variant)
            except ValueError:
                continue
            recognizers = paddle_recognition_models(variant_langs, spec)
            ready_models = {
                recognizers[lang] for lang in matched_langs
                if lang in recognizers and marker_ready(ready_dir / f"{lang}{variant_suffix}.json", recognizers[lang])
            }
            ready_langs = [lang for lang, model in recognizers.items() if model in ready_models]
        else:
            recognizers = easyocr_recognition_models(variant_langs, variant)
            ready_models = set()
            for lang in matched_langs:
                if lang not in recognizers:
                    continue
                marker_candidates = (
                    (ready_dir / f"{lang}{marker_suffix}.json", ready_dir / f"{lang}-{variant}{marker_suffix}.json")
                    if uses_bare_markers and variant
                    else (ready_dir / f"{lang}{variant_suffix}.json",)
                )
                if any(marker_ready(candidate) for candidate in marker_candidates):
                    ready_models.add(recognizers[lang])
            ready_langs = [lang for lang in variant_langs if recognizers.get(lang) in ready_models]
        if ready_langs:
            installed[variant] = ready_langs
    return installed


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

    def _runtime_ready(self) -> bool:
        try:
            return runtime_ready(self.name, self.config.runtime_directory, self.config.device)
        except TypeError:
            try:
                return runtime_ready(self.name, self.config.runtime_directory)
            except TypeError:
                return runtime_ready(self.name)  # type: ignore[call-arg]

    def _request(
        self,
        operation: str,
        language: str,
        cancel: threading.Event,
        progress: Progress,
        image: Image | None = None,
        *,
        block_grouping: str = "paragraph",
        report: DownloadReporter | None = None,
    ) -> dict[str, Any]:
        if language not in self.config.supported_languages():
            raise OCRError(f"Language '{language}' is incompatible with the selected {self.name} model.")
        if not self._runtime_ready():
            raise OCRError(f"{self.name} runtime is not installed. Use Settings > OCR > {self.name} > Install runtime.")
        if operation in {"ocr", "ocr_blocks"} and not model_ready(self.config, language):
            raise OCRError(
                f"{self.name} models for '{language}' are not downloaded. Download them in Settings > OCR > {self.name}."
            )
        config = asdict(self.config)
        config["language"] = language
        config["block_grouping"] = block_grouping
        config["model_root"] = str(self.config.model_root.resolve())
        config["paddle_models"] = (
            paddle_model_names(language, self.config.variant, self.config.orientation)
            if self.name == "PaddleOCR"
            else {}
        )
        config["easyocr_models"] = (
            easyocr_model_names(self.config.variant)
            if self.name == "EasyOCR"
            else {}
        )
        if self.name == "EasyOCR" and self.config.allow_other_recognizers and self.config.alternate_recognizer(language):
            config["easyocr_models"]["recog_network"] = "standard"
        request: dict[str, Any] = {"operation": operation, "config": config}
        show_archive_progress = self.name == "EasyOCR" and operation == "prepare" and report is not None
        if show_archive_progress:
            request["report_download"] = True
        if image is not None:
            encode_start = time.perf_counter()
            # Keep the caller's capture intact for history, previews and Lens.
            # Converting to RGB drops alpha that OCR engines discard anyway.
            prepared = image if image.mode == "RGB" else image.convert("RGB")
            limit = self.config.max_image_size
            resized = False
            if self.config.resize_large_images and limit > 0 and max(prepared.size) > limit:
                if prepared is image:
                    prepared = prepared.copy()
                prepared.thumbnail((limit, limit), Resampling.LANCZOS)
                resized = True
            buffer = io.BytesIO()
            prepared.save(buffer, format="PNG", compress_level=1)
            request["image"] = base64.b64encode(buffer.getbuffer()).decode("ascii")
            request["original_size"] = image.size
            logger.debug(
                "%s worker input: orig=%dx%d size=%dx%d resized=%s png_bytes=%d encode=%.1fms",
                self.name,
                image.width,
                image.height,
                prepared.width,
                prepared.height,
                resized,
                buffer.tell(),
                (time.perf_counter() - encode_start) * 1000,
            )
        if self._child is None or self._child.process.poll() is not None:
            self.close()
            logger.info(
                "Starting %s worker process (device=%s, model=%s)",
                self.name,
                self.config.device,
                self.config.variant,
            )
            worker_cmd, worker_env = venv_worker_command(
                runtime_python(self.name, self.config.runtime_directory, self.config.device),
                _worker_script(self.name, self.config.runtime_directory, self.config.device),
            )
            self._child = ManagedProcess(
                worker_cmd,
                env=worker_env,
                label=self.name,
            )
        started = time.perf_counter()
        logger.debug(
            "%s worker IPC request: op=%s lang=%s image=%s models=%s",
            self.name,
            operation,
            language,
            f"{image.width}x{image.height}" if image is not None else "none",
            config["paddle_models"] or config["easyocr_models"] or self.config.variant,
        )
        try:
            self._child.send(json.dumps(request))
            output_tail: list[str] = []
            last_update = 0.0
            last_percent = -1
            for line in self._child.receive(cancel, 900 if operation == "prepare" else self.config.timeout):
                if not line.startswith(_PREFIX):
                    cleaned = line.strip()
                    if show_archive_progress and report is not None and (archive := _EASYOCR_ARCHIVE_PROGRESS.match(cleaned)):
                        percent = min(100, round(float(archive[1])))
                        now = time.monotonic()
                        if percent != last_percent and (
                            now - last_update >= 0.3 or percent < last_percent or percent == 100
                        ):
                            report(DownloadProgress(f"Current model archive for '{language}'", percent, 100, "%"))
                            last_update, last_percent = now, percent
                        continue
                    if cleaned:
                        output_tail.append(cleaned)
                        if len(output_tail) > 8:
                            output_tail.pop(0)
                        if operation == "prepare":
                            progress(cleaned)
                    continue
                response = json.loads(line[len(_PREFIX) :])
                if not isinstance(response, dict):
                    raise OCRError("Invalid response from the OCR worker.")
                if not response.get("ok"):
                    raise OCRError(f"{self.name}: {response.get('error', 'OCR worker failed')}")
                logger.debug(
                    "%s worker IPC response: op=%s lang=%s elapsed=%.0fms stages=%s",
                    self.name,
                    operation,
                    language,
                    (time.perf_counter() - started) * 1000.0,
                    response.get("timings_ms", {}),
                )
                return response
            code = self._child.process.poll()
            code_info = f" (exit code {code})" if code is not None else ""
            detail = f" Last output: {' | '.join(output_tail[-3:])}" if output_tail else ""
            raise OCRError(
                f"{self.name} worker exited unexpectedly{code_info}. Check runtime installation and device settings.{detail}"
            )
        except Exception:
            self.close()
            raise

    def _prepare_one(
        self, language: str, cancel: threading.Event, progress: Progress, *, report: DownloadReporter | None = None
    ) -> None:
        if language not in self.config.supported_languages():
            raise OCRError(f"Language '{language}' is incompatible with the selected {self.name} model.")
        marker = model_marker(self.config, language)
        marker.parent.mkdir(parents=True, exist_ok=True)
        (self.config.model_root / ".screen-translate-models").touch()
        marker.unlink(missing_ok=True)
        result = self._request("prepare", language, cancel, progress, report=report)
        if cancel.is_set():
            raise OCRError("OCR operation cancelled.")
        temporary = marker.with_suffix(".tmp")
        temporary.write_text(json.dumps(result["files"]), encoding="utf-8")
        temporary.replace(marker)

    def prepare(
        self, language: str, cancel: threading.Event, progress: Progress, *, report: DownloadReporter | None = None
    ) -> None:
        """Download models and record the worker-reported files for later readiness checks."""
        with self._lock:
            if cancel.is_set():
                raise OCRError("OCR operation cancelled.")
            if self.name == "PaddleOCR" and model_ready(self.config, language):
                return
            progress(f"Downloading {self.name} models for {language}…")
            self._prepare_one(language, cancel, progress, report=report)

    def prepare_all(self, cancel: threading.Event, progress: Progress, *, report: DownloadReporter | None = None) -> None:
        """Download all supported recognition model packs that are not already ready."""
        with self._lock:
            languages = self.config.supported_languages()
            if self.name == "PaddleOCR":
                rec_map = paddle_recognition_models(languages, paddle_model_spec(self.config.variant))
            else:
                rec_map = easyocr_recognition_models(languages, self.config.variant)
            packs: list[tuple[str, str]] = []
            seen_models: set[str] = set()
            for language in languages:
                model_name = rec_map.get(language, language)
                if model_name in seen_models:
                    continue
                seen_models.add(model_name)
                if not model_ready(self.config, language):
                    packs.append((language, model_name))
            total = len(packs)
            for idx, (language, model_name) in enumerate(packs, start=1):
                if cancel.is_set():
                    raise OCRError("OCR operation cancelled.")
                if model_ready(self.config, language):
                    continue
                if report is not None and total > 1:
                    report(DownloadProgress(f"Downloading model '{model_name}'…", idx - 1, total, "models"))
                progress(f"[{idx}/{total}] Downloading {self.name} model '{model_name}'…")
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

    def delete_language(self, language: str) -> None:
        """Delete one validated language model and its files from the managed cache."""
        if language not in profile_language_codes(self.name, self.config.variant):
            raise OCRError(f"Unsupported {self.name} language: {language}")
        with self._lock:
            self.close()
            root = self.config.model_root.resolve()
            marker_root = root / ".screen-translate-models"
            if not marker_root.is_file() or root.name != engine_key(self.name) or root == Path(root.anchor):
                raise OCRError("This directory is not an app-managed model cache; no files were deleted.")
            target_markers = (
                _matching_paddle_markers(self.config, language)
                if self.name == "PaddleOCR"
                else _matching_easyocr_markers(self.config, language)
            )
            target_markers = [marker for marker in target_markers if marker.is_file()]
            if not target_markers:
                raise OCRError(f"No valid downloaded model was found for '{language}'.")
            collected_paths: set[Path] = set()
            for marker in target_markers:
                try:
                    raw_paths = json.loads(marker.read_text(encoding="utf-8"))
                except (OSError, ValueError) as exc:
                    raise OCRError(f"No valid downloaded model was found for '{language}'.") from exc
                if not isinstance(raw_paths, list) or not all(isinstance(path, str) for path in raw_paths):
                    raise OCRError(f"The model manifest for '{language}' is invalid; no files were deleted.")
                for relative in raw_paths:
                    model_file = (root / relative).resolve()
                    if not model_file.is_relative_to(root):
                        raise OCRError("Model manifest contains an unsafe path; no files were deleted.")
                    if not _is_ignorable_manifest_path(relative):
                        collected_paths.add(model_file)
            for marker in target_markers:
                marker.unlink()

            referenced_elsewhere: set[Path] = set()
            for other_marker in (root / "ready").glob("*.json"):
                try:
                    other_paths = json.loads(other_marker.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if isinstance(other_paths, list):
                    referenced_elsewhere.update(
                        (root / item).resolve()
                        for item in other_paths
                        if isinstance(item, str)
                    )
            for model_file in collected_paths - referenced_elsewhere:
                model_file.unlink(missing_ok=True)

    def extract_text(self, image: Image) -> str:
        return self.recognize(image, self.config.language, threading.Event())

    def warmup(self, language: str, cancel: threading.Event) -> None:
        """Pre-start the worker and load *language* into memory when already downloaded."""
        if not model_ready(self.config, language):
            return
        with self._lock:
            self._request("warmup", language, cancel, lambda _message: None)

    def recognize(self, image: Image, language: str, cancel: threading.Event) -> str:
        with self._lock:
            result = self._request("ocr", language, cancel, lambda _message: None, image)
            return str(result["text"])

    def recognize_blocks(
        self,
        image: Image,
        language: str,
        cancel: threading.Event,
        *,
        block_grouping: str = "paragraph",
    ) -> list[OCRTextBlock]:
        with self._lock:
            result = self._request(
                "ocr_blocks",
                language,
                cancel,
                lambda _message: None,
                image,
                block_grouping=block_grouping,
            )
            blocks: list[OCRTextBlock] = []
            for item in result.get("blocks", []):
                if not isinstance(item, dict):
                    continue
                text = str(item.get("text", "")).strip()
                if not text:
                    continue
                blocks.append(
                    OCRTextBlock(
                        x=max(0, int(item.get("x", 0))),
                        y=max(0, int(item.get("y", 0))),
                        width=max(1, int(item.get("width", 1))),
                        height=max(1, int(item.get("height", 1))),
                        text=text,
                        confidence=float(item.get("confidence", 1.0)),
                    )
                )
            return blocks
