"""Baidu Unlimited OCR Works (Unlimited-OCR / Unlimited-OCR-2) backend.

Supports two execution modes:
1. ``server``: OpenAI-compatible SGLang / vLLM / Baidu Cloud serving endpoint
   (default ``http://127.0.0.1:10000``, model ``baidu/Unlimited-OCR-2``).
2. ``local``: Isolated ``uv``-managed Python virtualenv running Hugging Face
   ``transformers`` (``AutoModel`` + ``model.infer``) off-process.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import requests
from PIL import Image

from screen_translate.core.ocr.base import OCRError, OCRTextBlock
from screen_translate.core.ocr.catalog import UNLIMITED_OCR_ENGINE, device_bucket, write_cached_versions
from screen_translate.core.ocr.download_progress import DownloadProgress, DownloadReporter
from screen_translate.core.ocr.model_catalog import (
    OCRModelSpec,
    unlimited_model_specs_from_ids,
    write_cached_engine_models,
)
from screen_translate.core.ocr.process import run_command, venv_inline_command
from screen_translate.core.ocr.uv_runtime import (
    default_runtime_base_directory,
    find_uv,
    install_uv,
    resolve_compatible_python_version,
    uv_directory,
)

Progress = Callable[[str], None]
logger = logging.getLogger(__name__)

UNLIMITED_OCR_MODELS: tuple[str, ...] = (
    "baidu/Unlimited-OCR-2",
    "Unlimited-OCR-2",
    "baidu/Unlimited-OCR",
    "Unlimited-OCR",
)

UNLIMITED_OCR_TORCH_PACKAGES: tuple[str, ...] = (
    "torch",
    "torchvision",
)
UNLIMITED_OCR_CUDA_INDEX_URL = "https://download.pytorch.org/whl/cu126"
UNLIMITED_OCR_RECOMMENDED_TRANSFORMERS = "4.52.1"

UNLIMITED_OCR_PACKAGES: tuple[str, ...] = (
    "pillow",
    f"transformers=={UNLIMITED_OCR_RECOMMENDED_TRANSFORMERS}",
    "huggingface-hub==0.36.0",
    "tokenizers==0.21.4",
    "addict==2.4.0",
    "einops==0.8.2",
    "easydict==1.13",
)


def triton_package_for_platform(platform: str | None = None) -> str | None:
    """Return the platform-appropriate Triton package name required by Unlimited-OCR-2."""
    plat = platform or sys.platform
    if plat == "win32":
        return "triton-windows"
    if plat.startswith("linux"):
        return "triton"
    return None


def unlimited_ocr_packages_for_platform(
    platform: str | None = None,
    *,
    transformers_version: str | None = None,
) -> list[str]:
    """Return non-torch Python packages to install for local Unlimited OCR on *platform*."""
    ver = (transformers_version or UNLIMITED_OCR_RECOMMENDED_TRANSFORMERS).strip()
    if ver == UNLIMITED_OCR_RECOMMENDED_TRANSFORMERS:
        pkgs = list(UNLIMITED_OCR_PACKAGES)
    else:
        pkgs = [
            "pillow",
            f"transformers=={ver}",
            "huggingface-hub>=0.30.0",
            "tokenizers>=0.21.0",
            "addict>=2.4.0",
            "einops>=0.8.0",
            "easydict>=1.13",
        ]
    triton_pkg = triton_package_for_platform(platform)
    if triton_pkg:
        pkgs.append(triton_pkg)
    return pkgs


def _stable_version_key(ver: str) -> tuple[int, ...] | None:
    if not re.fullmatch(r"\d+(?:\.\d+){1,3}", ver.strip()):
        return None
    return tuple(int(p) for p in ver.strip().split("."))


def fetch_available_unlimited_ocr_versions(cancel: threading.Event | None = None) -> list[str]:
    """Fetch recent stable ``transformers`` versions from PyPI for Unlimited OCR runtime."""
    if cancel is not None and cancel.is_set():
        raise OCRError("OCR operation cancelled.")
    try:
        resp = requests.get("https://pypi.org/pypi/transformers/json", timeout=10)
        resp.raise_for_status()
        payload = resp.json()
    except (requests.RequestException, ValueError) as exc:
        raise OCRError(f"Could not check Unlimited OCR runtime versions on PyPI: {exc}") from None

    releases = payload.get("releases", {}) if isinstance(payload, dict) else {}
    versions: list[str] = []
    if isinstance(releases, dict):
        for ver, files_list in releases.items():
            if not isinstance(ver, str):
                continue
            parsed = _stable_version_key(ver)
            if parsed is None or parsed < (4, 45, 0):
                continue
            if isinstance(files_list, list) and files_list and all(
                isinstance(entry, dict) and entry.get("yanked", False) for entry in files_list
            ):
                continue
            versions.append(ver)

    versions.sort(key=lambda v: _stable_version_key(v) or (0,), reverse=True)
    result = versions[:25]
    if UNLIMITED_OCR_RECOMMENDED_TRANSFORMERS not in result:
        result.append(UNLIMITED_OCR_RECOMMENDED_TRANSFORMERS)
    if result:
        write_cached_versions(UNLIMITED_OCR_ENGINE, result, latest_version=result[0])
    return result


def _read_uocr_marker(root: Path) -> dict[str, str]:
    marker = root / ".uocr_ready"
    if not marker.is_file():
        return {}
    try:
        raw = marker.read_text(encoding="utf-8").strip()
        if raw.startswith("{"):
            data = json.loads(raw)
            if isinstance(data, dict):
                return {str(k): str(v) for k, v in data.items()}
    except Exception:
        pass
    return {}


def _uocr_probe_devices(device: str) -> tuple[str, ...]:
    if str(device or "").strip():
        return (str(device).strip(),)
    return ("", "cuda", "cpu")


def read_unlimited_ocr_runtime_info(custom_directory: str = "", device: str = "") -> dict[str, str]:
    """Read installed transformers/python version metadata from the Unlimited OCR marker."""
    for dev in _uocr_probe_devices(device):
        root = _call_uocr_dir(custom_directory, dev)
        if not _venv_python(root).is_file():
            continue
        info = _read_uocr_marker(root)
        if info:
            return info
    return {}

_GROUNDING_RE = re.compile(
    r"<\|ref\|>(.*?)<\|/ref\|>\s*<\|det\|>\s*(\[\[.*?\]\])\s*<\|/det\|>",
    re.DOTALL,
)
_BLOCK_GROUNDING_RE = re.compile(
    r"<BLOCK>[^<\n]*?<LEVEL\d+>\s*\[([^\]]+)\]\s*<FORK>(.*?)(?=<BLOCK>|\Z)",
    re.DOTALL | re.IGNORECASE,
)
_CONTROL_TAG_RE = re.compile(
    r"<\|/?(?:ref|det|grounding)\|>|</?(?:BLOCK|FORK|PAGE|LEVEL\d+)>",
    re.IGNORECASE,
)
_PAGE_TAG_RE = re.compile(r"<PAGE>", re.IGNORECASE)


def _runtime_base(custom_directory: str = "") -> Path:
    cleaned = str(custom_directory or "").strip()
    if cleaned:
        return Path(cleaned).expanduser()
    return default_runtime_base_directory()


def unlimited_ocr_runtime_directory(custom_directory: str = "", device: str = "") -> Path:
    """Return the isolated virtualenv directory for local Unlimited OCR."""
    base = _runtime_base(custom_directory)
    legacy = base / "unlimited_ocr"
    bucket = device_bucket(device)
    if not bucket:
        return legacy
    scoped = base / f"unlimited_ocr-{bucket}"
    if (scoped / ".uocr_ready").is_file() or (scoped / "pyvenv.cfg").is_file():
        return scoped
    if (legacy / ".uocr_ready").is_file():
        info = _read_uocr_marker(legacy)
        legacy_dev = str(info.get("device", "")).strip() or "cuda"
        if device_bucket(legacy_dev) == bucket:
            return legacy
    return scoped


def unlimited_ocr_hf_cache_directory(custom_directory: str = "") -> Path:
    """Return the shared Hugging Face cache directory reused across CPU and GPU runtimes."""
    base = _runtime_base(custom_directory)
    shared = base / "unlimited_ocr_hf_cache"
    legacy_cache = base / "unlimited_ocr" / "hf_cache"
    if not (shared / "hub").is_dir() and (legacy_cache / "hub").is_dir():
        return legacy_cache
    return shared


def _call_uocr_dir(custom_directory: str = "", device: str = "") -> Path:
    try:
        return unlimited_ocr_runtime_directory(custom_directory, device)
    except TypeError:
        return unlimited_ocr_runtime_directory(custom_directory)


def _call_uocr_ready(custom_directory: str = "", device: str = "") -> bool:
    try:
        return unlimited_ocr_runtime_ready(custom_directory, device)
    except TypeError:
        return unlimited_ocr_runtime_ready(custom_directory)


def fetch_unlimited_ocr_models(config: UnlimitedOCRConfig) -> list[str]:
    """Fetch available Unlimited OCR model IDs from the configured server or Hugging Face."""
    proxies: dict[str, str] | None = None
    if config.proxy_enabled:
        proxies = {}
        if config.proxy_http:
            proxies["http"] = config.proxy_http
        if config.proxy_https:
            proxies["https"] = config.proxy_https
        if not proxies:
            proxies = None

    found: list[str] = []
    if config.mode == "server":
        base = config.base_url.strip().rstrip("/")
        if base.endswith("/chat/completions"):
            base = base[: -len("/chat/completions")]
        url = f"{base}/models" if base.endswith("/v1") else f"{base}/v1/models"
        headers: dict[str, str] = {}
        if config.api_key.strip():
            headers["Authorization"] = f"Bearer {config.api_key.strip()}"
        resp = requests.get(url, headers=headers, timeout=15, proxies=proxies)
        resp.raise_for_status()
        data = resp.json()
        for entry in data.get("data") or []:
            if isinstance(entry, dict) and str(entry.get("id", "")).strip():
                found.append(str(entry["id"]).strip())
    else:
        url = "https://huggingface.co/api/models"
        hf_params: dict[str, str | int] = {"author": "baidu", "search": "Unlimited-OCR", "limit": 20}
        resp = requests.get(
            url,
            params=hf_params,
            timeout=15,
            proxies=proxies,
        )
        resp.raise_for_status()
        items = resp.json()
        if isinstance(items, list):
            for entry in items:
                if isinstance(entry, dict) and str(entry.get("id", "")).strip():
                    found.append(str(entry["id"]).strip())

    # Deduplicate while preserving order and keeping known defaults available
    result: list[str] = []
    seen: set[str] = set()
    for mid in [*found, *UNLIMITED_OCR_MODELS]:
        if mid not in seen:
            seen.add(mid)
            result.append(mid)
    docs_base = config.base_url.strip() if config.mode == "server" else ""
    specs = unlimited_model_specs_from_ids(result, docs_base_url=docs_base)
    if specs:
        write_cached_engine_models(UNLIMITED_OCR_ENGINE, specs)
    logger.debug(
        "Fetched Unlimited OCR models: mode=%s discovered=%d total=%d",
        config.mode,
        len(found),
        len(result),
    )
    return result


def fetch_unlimited_ocr_model_specs(config: UnlimitedOCRConfig) -> list[OCRModelSpec]:
    """Fetch Unlimited OCR model IDs, persist the local cache, and return ``OCRModelSpec`` items."""
    ids = fetch_unlimited_ocr_models(config)
    docs_base = config.base_url.strip() if config.mode == "server" else ""
    return unlimited_model_specs_from_ids(ids, docs_base_url=docs_base)


def _venv_python(root: Path) -> Path:
    if sys.platform == "win32":
        return root / "Scripts" / "python.exe"
    return root / "bin" / "python"


def unlimited_ocr_runtime_ready(custom_directory: str = "", device: str = "") -> bool:
    """Return True when the local uv runtime virtualenv exists with its marker."""
    for dev in _uocr_probe_devices(device):
        root = _call_uocr_dir(custom_directory, dev)
        if _venv_python(root).is_file() and (root / ".uocr_ready").is_file():
            return True
    return False


def installed_unlimited_ocr_models(custom_directory: str = "") -> list[str]:
    """Discover downloaded Hugging Face model IDs in the local Unlimited OCR cache."""
    hub_candidates = [
        unlimited_ocr_hf_cache_directory(custom_directory) / "hub",
        _call_uocr_dir(custom_directory) / "hf_cache" / "hub",
        _call_uocr_dir(custom_directory, "cuda") / "hf_cache" / "hub",
        _call_uocr_dir(custom_directory, "cpu") / "hf_cache" / "hub",
    ]
    models: list[str] = []
    seen_hubs: set[Path] = set()
    for hub_dir in hub_candidates:
        resolved_hub = hub_dir.resolve()
        if resolved_hub in seen_hubs or not hub_dir.is_dir():
            continue
        seen_hubs.add(resolved_hub)
        for entry in sorted(hub_dir.glob("models--*")):
            if not entry.is_dir():
                continue
            snapshots = entry / "snapshots"
            try:
                has_snapshot = snapshots.is_dir() and any(snapshots.iterdir())
            except OSError:
                has_snapshot = False
            if not has_snapshot:
                continue
            raw = entry.name.removeprefix("models--")
            if "--" in raw:
                model_id = raw.replace("--", "/")
            else:
                model_id = raw
            if model_id and model_id not in models:
                models.append(model_id)
    return models


def install_unlimited_ocr_runtime(
    cancel: threading.Event,
    progress: Progress,
    *,
    custom_directory: str = "",
    device: str = "cuda",
    version: str = UNLIMITED_OCR_RECOMMENDED_TRANSFORMERS,
) -> Path:
    """Create an isolated uv virtualenv and install Unlimited OCR Transformers dependencies."""
    close_unlimited_ocr_worker()
    uv = find_uv() or install_uv(cancel, progress)
    if cancel.is_set():
        raise OCRError("Installation cancelled.")
    root = unlimited_ocr_runtime_directory(custom_directory, device)
    root.parent.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "UV_CACHE_DIR": str(uv_directory() / "cache")}

    requested = str(version or "").strip() or UNLIMITED_OCR_RECOMMENDED_TRANSFORMERS
    if requested == "latest":
        progress("Resolving latest transformers version from PyPI…")
        try:
            avail = fetch_available_unlimited_ocr_versions(cancel)
            resolved_version = avail[0] if avail else UNLIMITED_OCR_RECOMMENDED_TRANSFORMERS
        except OCRError:
            if cancel.is_set():
                raise
            resolved_version = UNLIMITED_OCR_RECOMMENDED_TRANSFORMERS
    else:
        resolved_version = requested

    logger.info(
        "Installing Unlimited OCR local runtime: transformers==%s device=%s directory=%s",
        resolved_version,
        device,
        root,
    )

    specs: list[tuple[str, str | None]] = [
        ("transformers", resolved_version),
        ("torch", None),
    ]
    if triton_pkg := triton_package_for_platform():
        specs.append((triton_pkg, None))

    progress(f"Checking compatible Python version for Unlimited OCR (transformers {resolved_version})…")
    target_py, py_reason = resolve_compatible_python_version(specs, fallback="3.12")
    progress(f"Creating isolated environment with {py_reason}…")
    try:
        run_command([uv, "venv", "--python", target_py, str(root)], cancel, progress, env=env)
    except OCRError:
        if cancel.is_set():
            raise
        progress(f"Python {target_py} unavailable; falling back to default Python for venv…")
        run_command([uv, "venv", str(root)], cancel, progress, env=env)

    if cancel.is_set():
        raise OCRError("Installation cancelled.")

    py = _venv_python(root)
    use_cuda_wheel = device == "cuda" and sys.platform in {"win32", "linux"}
    if use_cuda_wheel:
        progress("Installing CUDA PyTorch (cu126) with uv (this may take several minutes)…")
        try:
            run_command(
                [
                    uv,
                    "pip",
                    "install",
                    "--python",
                    str(py),
                    "--index-url",
                    UNLIMITED_OCR_CUDA_INDEX_URL,
                    *UNLIMITED_OCR_TORCH_PACKAGES,
                ],
                cancel,
                progress,
                env=env,
            )
        except OCRError:
            if cancel.is_set():
                raise
            progress("CUDA PyTorch index failed; falling back to default PyPI PyTorch…")
            run_command(
                [uv, "pip", "install", "--python", str(py), *UNLIMITED_OCR_TORCH_PACKAGES],
                cancel,
                progress,
                env=env,
            )
    else:
        progress("Installing PyTorch with uv…")
        run_command(
            [uv, "pip", "install", "--python", str(py), *UNLIMITED_OCR_TORCH_PACKAGES],
            cancel,
            progress,
            env=env,
        )

    if cancel.is_set():
        raise OCRError("Installation cancelled.")

    packages = unlimited_ocr_packages_for_platform(transformers_version=resolved_version)
    progress(f"Installing Triton & transformers=={resolved_version} with uv…")
    run_command([uv, "pip", "install", "--python", str(py), *packages], cancel, progress, env=env)
    (root / ".uocr_ready").write_text(
        json.dumps({"version": resolved_version, "python": target_py, "device": device}),
        encoding="utf-8",
    )

    # Report active PyTorch / CUDA status in setup console
    try:
        probe = subprocess.run(
            [
                str(py),
                "-c",
                "import torch; print(f'PyTorch {torch.__version__} | CUDA available: {torch.cuda.is_available()}"
                " | GPU: ' + (torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'CPU only'))",
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=20,
            creationflags=int(getattr(subprocess, "CREATE_NO_WINDOW", 0)) if sys.platform == "win32" else 0,
        )
        if probe.stdout.strip():
            progress(probe.stdout.strip())
    except Exception:
        pass

    progress("Unlimited OCR local runtime installed.")
    return root


def _resolved_uocr_hf_cache(root: Path, custom_directory: str = "") -> Path:
    shared = unlimited_ocr_hf_cache_directory(custom_directory)
    if (shared / "hub").is_dir():
        return shared
    local_cache = root / "hf_cache"
    if (local_cache / "hub").is_dir():
        return local_cache
    return shared


def download_unlimited_ocr_model(
    model_id: str,
    cancel: threading.Event,
    progress: Progress,
    *,
    custom_directory: str = "",
    device: str = "",
    report: DownloadReporter | None = None,
) -> None:
    """Pre-download the Hugging Face model into the Unlimited OCR runtime cache."""
    root: Path | None = None
    for dev in _uocr_probe_devices(device):
        if _call_uocr_ready(custom_directory, dev):
            root = _call_uocr_dir(custom_directory, dev)
            break
    if root is None:
        raise OCRError("Install the Unlimited OCR local runtime with uv first.")
    cleaned_model = str(model_id or "").strip() or "baidu/Unlimited-OCR-2"
    py = _venv_python(root)
    hf_cache = unlimited_ocr_hf_cache_directory(custom_directory)
    hf_cache.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "HF_HOME": str(hf_cache), "PYTHONUNBUFFERED": "1"}
    logger.info("Downloading Unlimited OCR model '%s' into %s", cleaned_model, hf_cache)
    progress(f"Downloading Hugging Face model '{cleaned_model}' into {hf_cache}…")
    prefix = "SCREEN_TRANSLATE_HF_FILES "
    script = f"""\
import sys
from huggingface_hub import snapshot_download
from huggingface_hub.utils import tqdm

class FileProgress(tqdm):
    def display(self, *args, **kwargs):
        if self.total:
            print(f"{prefix}{{self.n}} {{self.total}}", flush=True)

path = snapshot_download(repo_id=sys.argv[1], tqdm_class=FileProgress)
print(f'Model cached at: {{path}}', flush=True)
"""

    def on_output(line: str) -> None:
        if report is not None and line.startswith(prefix):
            parts = line.removeprefix(prefix).split()
            if len(parts) == 2 and all(value.isdecimal() for value in parts):
                completed, total = map(int, parts)
                report(DownloadProgress(cleaned_model, completed, total, "files"))
                return
        progress(line)

    run_command([str(py), "-c", script, cleaned_model], cancel, on_output, env=env)
    progress(f"Model '{cleaned_model}' downloaded and ready.")


def uninstall_unlimited_ocr_runtime(custom_directory: str = "", device: str = "") -> None:
    """Remove the isolated Unlimited OCR virtualenv."""
    close_unlimited_ocr_worker()
    for dev in _uocr_probe_devices(device):
        root = _call_uocr_dir(custom_directory, dev)
        if root.exists():
            logger.info("Uninstalling Unlimited OCR local runtime at %s", root)
            shutil.rmtree(root, ignore_errors=True)
        if device.strip():
            break


def parse_unlimited_ocr_output(
    raw_text: str,
    image_width: int,
    image_height: int,
) -> tuple[str, list[OCRTextBlock]]:
    """Parse Unlimited OCR output into clean plain text and optional pixel OCRTextBlocks."""
    cleaned_raw = _PAGE_TAG_RE.sub("", str(raw_text or "")).strip()
    if not cleaned_raw:
        return "", []

    blocks: list[OCRTextBlock] = []

    # 1. Unlimited-OCR-2 native format:
    #    <BLOCK>title<LEVEL1>[x1, y1, x2, y2]<FORK>Actual text
    block_matches = list(_BLOCK_GROUNDING_RE.finditer(cleaned_raw))
    if block_matches:
        plain_parts: list[str] = []
        for match in block_matches:
            coords_raw = match.group(1)
            body = _CONTROL_TAG_RE.sub("", match.group(2)).strip()
            if not body:
                continue
            plain_parts.append(body)
            parts = [p.strip() for p in coords_raw.split(",") if p.strip()]
            if len(parts) == 4:
                try:
                    x1, y1, x2, y2 = [float(v) for v in parts]
                    px = max(0, round(x1 * image_width / 999.0))
                    py = max(0, round(y1 * image_height / 999.0))
                    pw = max(1, round((x2 - x1) * image_width / 999.0))
                    ph = max(1, round((y2 - y1) * image_height / 999.0))
                    blocks.append(
                        OCRTextBlock(x=px, y=py, width=pw, height=ph, text=body, confidence=1.0)
                    )
                except (TypeError, ValueError):
                    pass
        plain = "\n".join(plain_parts).strip()
        if not blocks and plain:
            blocks = [
                OCRTextBlock(
                    x=4,
                    y=4,
                    width=max(1, image_width - 8),
                    height=max(1, image_height - 8),
                    text=plain,
                    confidence=1.0,
                )
            ]
        return plain, blocks

    # 2. Legacy <|ref|>...<|/ref|><|det|>[[x1, y1, x2, y2]]<|/det|> format
    for match in _GROUNDING_RE.finditer(cleaned_raw):
        ref_text = _CONTROL_TAG_RE.sub("", match.group(1)).strip()
        if not ref_text:
            continue
        try:
            coords_list = json.loads(match.group(2))
        except Exception:
            continue
        if not isinstance(coords_list, list):
            continue
        for box in coords_list:
            if not isinstance(box, list) or len(box) != 4:
                continue
            try:
                x1, y1, x2, y2 = [float(v) for v in box]
            except (TypeError, ValueError):
                continue
            # Unlimited-OCR / DeepSeek-OCR grounding boxes use 0..999 normalized coordinates
            px = max(0, round(x1 * image_width / 999.0))
            py = max(0, round(y1 * image_height / 999.0))
            pw = max(1, round((x2 - x1) * image_width / 999.0))
            ph = max(1, round((y2 - y1) * image_height / 999.0))
            blocks.append(OCRTextBlock(x=px, y=py, width=pw, height=ph, text=ref_text, confidence=1.0))

    # Strip grounding annotations for clean plain text
    plain = _GROUNDING_RE.sub(lambda m: m.group(1).strip(), cleaned_raw)
    plain = _CONTROL_TAG_RE.sub("", plain).strip()
    if not blocks and plain:
        blocks = [
            OCRTextBlock(
                x=4,
                y=4,
                width=max(1, image_width - 8),
                height=max(1, image_height - 8),
                text=plain,
                confidence=1.0,
            )
        ]
    return plain, blocks


@dataclass(frozen=True, slots=True)
class UnlimitedOCRConfig:
    """Configuration for Baidu Unlimited OCR Works."""

    mode: str = "server"  # "server" | "local"
    base_url: str = "http://127.0.0.1:10000"
    api_key: str = ""
    model: str = "baidu/Unlimited-OCR-2"
    crop_mode: bool = True
    max_tokens: int = 8000
    timeout: int = 120
    device: str = "cuda"
    runtime_directory: str = ""
    proxy_enabled: bool = False
    proxy_http: str = ""
    proxy_https: str = ""

    def normalized_endpoint(self) -> str:
        url = self.base_url.strip().rstrip("/")
        if url.endswith("/chat/completions"):
            return url
        if url.endswith("/v1"):
            return f"{url}/chat/completions"
        return f"{url}/v1/chat/completions"

    def validation_error(self) -> str:
        if self.mode not in {"server", "local"}:
            return "Choose Server or Local mode for Unlimited OCR."
        if not self.model.strip():
            return "Enter an Unlimited OCR model ID (e.g. baidu/Unlimited-OCR-2)."
        if self.mode == "server":
            url = self.base_url.strip()
            if not (url.startswith("http://") or url.startswith("https://")):
                return "Enter a valid Unlimited OCR server URL starting with http:// or https://."
        return ""

    def fingerprint(self) -> str:
        payload = json.dumps(
            {
                "mode": self.mode,
                "base_url": self.base_url.strip().rstrip("/"),
                "model": self.model.strip(),
                "crop_mode": self.crop_mode,
                "device": self.device,
                "has_key": bool(self.api_key.strip()),
            },
            sort_keys=True,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


_LOCAL_WORKER_SCRIPT = r"""
import contextlib
import json
import sys
import traceback
import torch
from transformers import AutoModel, AutoTokenizer

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

model_name, requested_device = sys.argv[1:3]
cuda_available = bool(torch.cuda.is_available())
use_cuda = requested_device == "cuda" and cuda_available
dtype = torch.bfloat16 if use_cuda else torch.float32
torch.set_grad_enabled(False)

def _load_local_first(loader, *args, **kwargs):
    try:
        return loader(*args, local_files_only=True, **kwargs)
    except OSError:
        return loader(*args, **kwargs)

try:
    tok = _load_local_first(AutoTokenizer.from_pretrained, model_name, trust_remote_code=True)
    model = _load_local_first(
        AutoModel.from_pretrained,
        model_name,
        trust_remote_code=True,
        use_safetensors=True,
        torch_dtype=dtype,
        low_cpu_mem_usage=True,
    ).eval()
    # Disable Unlimited-OCR-2's custom Triton SR-SWA kernel on Windows where
    # triton-windows 3.x fails to compile tl.make_block_ptr inside conditional loops
    # (falls back cleanly to Unlimited-OCR-2's native PyTorch CUDA _forward_dense).
    if sys.platform == "win32":
        sp = getattr(getattr(model, "config", None), "sparse_attention_config", None)
        if isinstance(sp, dict):
            sp["dash_use_triton"] = False
        for mod in model.modules():
            if hasattr(mod, "use_triton"):
                mod.use_triton = False
    if use_cuda:
        model = model.cuda()
    print(
        json.dumps(
            {
                "ready": True,
                "cuda_available": cuda_available,
                "using_cuda": use_cuda,
                "torch_version": str(torch.__version__),
            }
        ),
        flush=True,
    )
except Exception as exc:
    print(
        json.dumps({"ready": False, "error": f"{exc}\n{traceback.format_exc()}"}),
        flush=True,
    )
    sys.exit(1)

for raw_line in sys.stdin:
    line = raw_line.strip()
    if not line:
        continue
    try:
        req = json.loads(line)
        if req.get("cmd") == "quit":
            break
        if req.get("cmd") == "ping":
            print(json.dumps({"ok": True, "text": ""}), flush=True)
            continue
        with torch.inference_mode(), contextlib.redirect_stdout(sys.stderr):
            try:
                text = model.infer(
                    tok,
                    image_file=req["image_path"],
                    output_path=req["output_dir"],
                    save_results=False,
                )
            except Exception as infer_exc:
                # If Triton kernel compilation fails on any platform, disable Triton and retry once.
                if "triton" in str(infer_exc).lower() or "make_block_ptr" in str(infer_exc):
                    for mod in model.modules():
                        if hasattr(mod, "use_triton"):
                            mod.use_triton = False
                    text = model.infer(
                        tok,
                        image_file=req["image_path"],
                        output_path=req["output_dir"],
                        save_results=False,
                    )
                else:
                    raise
        print(json.dumps({"ok": True, "text": str(text or "")}, ensure_ascii=False), flush=True)
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), flush=True)
"""


class _UnlimitedLocalWorker:
    """Persistent local subprocess that keeps Unlimited-OCR-2 warm in VRAM."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._key: tuple[str, str, str] | None = None
        self._using_cuda: bool = False
        self._cuda_available: bool = False
        self.started_at: float = 0.0
        self.last_used_at: float = 0.0
        self.in_use: bool = False

    def close(self) -> None:
        with self._lock:
            self._terminate_locked()

    def _terminate_locked(self) -> None:
        proc = self._proc
        self._proc = None
        self._key = None
        if proc is None:
            return
        try:
            if proc.poll() is None and proc.stdin is not None:
                proc.stdin.write(json.dumps({"cmd": "quit"}) + "\n")
                proc.stdin.flush()
                proc.wait(timeout=2)
        except Exception:
            pass
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    @staticmethod
    def _readline_with_timeout(
        proc: subprocess.Popen[str],
        timeout_s: float,
        cancel: threading.Event,
    ) -> str | None:
        """Read one JSON line from proc.stdout while honoring timeout and cancel."""
        result: list[str] = []

        def _reader() -> None:
            assert proc.stdout is not None
            for line in proc.stdout:
                stripped = line.strip()
                if stripped.startswith("{") and stripped.endswith("}"):
                    result.append(stripped)
                    return

        t = threading.Thread(target=_reader, daemon=True)
        t.start()
        deadline = threading.Event()
        elapsed = 0.0
        step = 0.2
        while t.is_alive() and elapsed < timeout_s:
            if cancel.is_set():
                return None
            if proc.poll() is not None and not t.is_alive():
                break
            t.join(timeout=step)
            elapsed += step
        deadline.set()
        if result:
            return result[0]
        return None

    def _ensure_started_locked(
        self,
        config: UnlimitedOCRConfig,
        cancel: threading.Event,
    ) -> subprocess.Popen[str]:
        root = _call_uocr_dir(config.runtime_directory, config.device)
        py = _venv_python(root)
        key = (str(py), config.model.strip(), config.device)
        if self._proc is not None and self._proc.poll() is None and self._key == key:
            return self._proc

        self._terminate_locked()
        hf_cache = _resolved_uocr_hf_cache(root, config.runtime_directory)
        hf_cache.mkdir(parents=True, exist_ok=True)
        env = {
            **os.environ,
            "HF_HOME": str(hf_cache),
            "PYTHONUNBUFFERED": "1",
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
        }
        worker_cmd, worker_env = venv_inline_command(
            py,
            _LOCAL_WORKER_SCRIPT,
            config.model.strip(),
            config.device,
            base_env=env,
        )
        kwargs: dict[str, Any] = {
            "env": worker_env,
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "bufsize": 1,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        logger.info(
            "Starting Unlimited OCR local worker (model=%s, device=%s)",
            config.model.strip(),
            config.device,
        )
        proc = subprocess.Popen(worker_cmd, **kwargs)
        # Allow generous time for initial model load (especially first load from disk/cache).
        startup_timeout = max(180.0, float(config.timeout))
        line = self._readline_with_timeout(proc, startup_timeout, cancel)
        if cancel.is_set():
            self._proc = proc
            self._terminate_locked()
            raise OCRError("OCR cancelled.")

        if not line:
            stderr_tail = ""
            if proc.poll() is not None and proc.stderr is not None:
                try:
                    stderr_tail = proc.stderr.read().strip()
                except Exception:
                    stderr_tail = ""
            self._proc = proc
            self._terminate_locked()
            if "No module named 'triton'" in stderr_tail:
                raise OCRError(
                    "Missing 'triton' module in the Unlimited OCR runtime. "
                    "In Settings → OCR → Unlimited OCR, click 'Uninstall runtime' and then "
                    "'Install runtime with uv' to install Python 3.12 + CUDA PyTorch + Triton."
                )
            if stderr_tail:
                raise OCRError(f"Unlimited OCR worker failed to start:\n{stderr_tail[-1200:]}")
            raise OCRError(
                f"Unlimited OCR model load timed out after {int(startup_timeout)}s. "
                "If this is your first run, click 'Download model' in Settings → OCR → Unlimited OCR "
                "so the weights are downloaded before capturing."
            )

        try:
            ready_msg = json.loads(line)
        except ValueError as exc:
            self._proc = proc
            self._terminate_locked()
            raise OCRError(f"Unlimited OCR worker returned invalid startup response: {exc}") from exc

        if not ready_msg.get("ready"):
            err = str(ready_msg.get("error", "Unknown model load error"))
            self._proc = proc
            self._terminate_locked()
            if "No module named 'triton'" in err:
                raise OCRError(
                    "Missing 'triton' module in the Unlimited OCR runtime. "
                    "Click 'Uninstall runtime' and 'Install runtime with uv' in Settings → OCR → Unlimited OCR."
                )
            raise OCRError(f"Unlimited OCR model failed to load: {err[-1200:]}")

        self._proc = proc
        self._key = key
        self._cuda_available = bool(ready_msg.get("cuda_available"))
        self._using_cuda = bool(ready_msg.get("using_cuda"))
        now = time.monotonic()
        self.started_at = now
        self.last_used_at = now
        return proc

    def infer(
        self,
        config: UnlimitedOCRConfig,
        image: Image.Image,
        cancel: threading.Event,
    ) -> str:
        with self._lock:
            self.in_use = True
            self.last_used_at = time.monotonic()
            try:
                proc = self._ensure_started_locked(config, cancel)
                if config.device == "cuda" and not self._cuda_available:
                    # Fail fast with a clear remediation instead of hanging for minutes on CPU float32!
                    self._terminate_locked()
                    raise OCRError(
                        "PyTorch in the Unlimited OCR runtime has no CUDA GPU support (CPU-only wheel installed), "
                        "which makes Unlimited-OCR-2 extremely slow and time out.\n\n"
                        "Fix: Open Settings → OCR → Unlimited OCR, click 'Uninstall runtime', then click "
                        "'Install runtime with uv' to install CUDA PyTorch (cu126) + Triton — or switch Device to 'cpu' "
                        "if you do not have an NVIDIA GPU."
                    )

                with tempfile.TemporaryDirectory(prefix="uocr_") as tmp:
                    img_path = Path(tmp) / "input.png"
                    out_dir = Path(tmp) / "out"
                    out_dir.mkdir(parents=True, exist_ok=True)
                    encode_start = time.perf_counter()
                    prepared = image if image.mode == "RGB" else image.convert("RGB")
                    prepared.save(img_path, format="PNG", compress_level=1)
                    encode_ms = (time.perf_counter() - encode_start) * 1000.0
                    infer_start = time.perf_counter()

                    assert proc.stdin is not None
                    proc.stdin.write(
                        json.dumps({"image_path": str(img_path), "output_dir": str(out_dir)}) + "\n"
                    )
                    proc.stdin.flush()

                    timeout_s = max(30.0, float(config.timeout))
                    line = self._readline_with_timeout(proc, timeout_s, cancel)
                    if cancel.is_set():
                        self._terminate_locked()
                        raise OCRError("OCR cancelled.")
                    if not line:
                        self._terminate_locked()
                        raise OCRError(
                            f"Unlimited OCR inference timed out after {int(timeout_s)}s. "
                            "Try increasing the Timeout in Settings → OCR → Unlimited OCR, or use an SGLang/vLLM API server."
                        )
                    try:
                        resp = json.loads(line)
                    except ValueError as exc:
                        self._terminate_locked()
                        raise OCRError(f"Unlimited OCR returned invalid JSON: {exc}") from exc
                    if not resp.get("ok"):
                        raise OCRError(f"Unlimited OCR local inference failed: {resp.get('error', 'Unknown error')}")
                    self.last_used_at = time.monotonic()
                    logger.debug(
                        "Unlimited OCR local finished: image=%dx%d encode=%.1fms infer=%.1fms",
                        prepared.width,
                        prepared.height,
                        encode_ms,
                        (time.perf_counter() - infer_start) * 1000.0,
                    )
                    return str(resp.get("text", ""))
            finally:
                self.in_use = False


_LOCAL_WORKER = _UnlimitedLocalWorker()


def close_unlimited_ocr_worker() -> None:
    """Stop the persistent Unlimited OCR local worker if running."""
    _LOCAL_WORKER.close()


def warmup_unlimited_ocr_worker(config: UnlimitedOCRConfig, cancel: threading.Event) -> None:
    """Pre-load the local Unlimited OCR model into VRAM only when already cached on disk."""
    if config.mode != "local" or not _call_uocr_ready(config.runtime_directory, config.device):
        return
    root = _call_uocr_dir(config.runtime_directory, config.device)
    hf_cache = _resolved_uocr_hf_cache(root, config.runtime_directory)
    if not hf_cache.is_dir() or not any(hf_cache.iterdir()):
        return
    with _LOCAL_WORKER._lock:
        _LOCAL_WORKER._ensure_started_locked(config, cancel)


class UnlimitedOCRBackend:
    """Run Baidu Unlimited OCR via SGLang/vLLM API server or local uv Transformers runtime."""

    def __init__(self, config: UnlimitedOCRConfig) -> None:
        self.config = config

    def _encode_image_data_uri(self, image: Image.Image) -> str:
        encode_start = time.perf_counter()
        prepared = image if image.mode == "RGB" else image.convert("RGB")
        buf = io.BytesIO()
        prepared.save(buf, format="PNG", compress_level=1)
        encoded = base64.b64encode(buf.getbuffer()).decode("ascii")
        logger.debug(
            "Unlimited OCR image encoded: size=%dx%d png_bytes=%d encode=%.1fms",
            prepared.width,
            prepared.height,
            buf.tell(),
            (time.perf_counter() - encode_start) * 1000.0,
        )
        return f"data:image/png;base64,{encoded}"

    def _infer_via_server(self, image: Image.Image, cancel: threading.Event) -> str:
        if err := self.config.validation_error():
            raise OCRError(err)
        if cancel.is_set():
            raise OCRError("OCR cancelled.")

        data_uri = self._encode_image_data_uri(image)
        payload: dict[str, Any] = {
            "model": self.config.model.strip(),
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": data_uri}},
                        {"type": "text", "text": "<PAGE><image>Multi page parsing."},
                    ],
                }
            ],
            "max_tokens": max(256, int(self.config.max_tokens)),
            "temperature": 0,
            "skip_special_tokens": False,
            "images_config": {"crop_mode": bool(self.config.crop_mode)},
            "stream": False,
        }
        headers = {"Content-Type": "application/json"}
        if self.config.api_key.strip():
            headers["Authorization"] = f"Bearer {self.config.api_key.strip()}"

        proxies: dict[str, str] | None = None
        if self.config.proxy_enabled:
            proxies = {}
            if self.config.proxy_http:
                proxies["http"] = self.config.proxy_http
            if self.config.proxy_https:
                proxies["https"] = self.config.proxy_https
            if not proxies:
                proxies = None
        try:
            started = time.perf_counter()
            endpoint = self.config.normalized_endpoint()
            ep_parts = urlsplit(endpoint)
            safe_endpoint = f"{ep_parts.scheme}://{ep_parts.hostname}{f':{ep_parts.port}' if ep_parts.port else ''}{ep_parts.path}"
            logger.debug(
                "Unlimited OCR server request: endpoint=%s model=%s crop_mode=%s max_tokens=%d proxy=%s",
                safe_endpoint,
                self.config.model.strip(),
                bool(self.config.crop_mode),
                max(256, int(self.config.max_tokens)),
                bool(proxies),
            )
            resp = requests.post(
                endpoint,
                headers=headers,
                json=payload,
                timeout=max(10, int(self.config.timeout)),
                proxies=proxies,
            )
            resp.raise_for_status()
            data = resp.json()
            logger.debug(
                "Unlimited OCR server response: status=%s elapsed=%.0fms",
                resp.status_code,
                (time.perf_counter() - started) * 1000.0,
            )
        except requests.RequestException as exc:
            raise OCRError(f"Unlimited OCR server request failed: {exc}") from exc
        except ValueError as exc:
            raise OCRError(f"Unlimited OCR server returned invalid JSON: {exc}") from exc

        choices = data.get("choices") or []
        if not choices:
            raise OCRError("Unlimited OCR server returned no choices.")
        message = choices[0].get("message") or {}
        content = message.get("content") or ""
        return str(content)

    def _infer_via_local(self, image: Image.Image, cancel: threading.Event) -> str:
        if not _call_uocr_ready(self.config.runtime_directory, self.config.device):
            raise OCRError("Install the Unlimited OCR local runtime with uv in OCR settings first.")
        if cancel.is_set():
            raise OCRError("OCR cancelled.")
        started = time.perf_counter()
        text = _LOCAL_WORKER.infer(self.config, image, cancel)
        logger.debug(
            "Unlimited OCR local inference completed: model=%s device=%s chars=%d elapsed=%.0fms",
            self.config.model,
            self.config.device,
            len(text),
            (time.perf_counter() - started) * 1000.0,
        )
        return text

    def recognize_with_blocks(
        self,
        image: Image.Image,
        cancel: threading.Event,
    ) -> tuple[str, list[OCRTextBlock]]:
        """Run Unlimited OCR and return ``(plain_text, ocr_blocks)``."""
        raw = (
            self._infer_via_server(image, cancel)
            if self.config.mode == "server"
            else self._infer_via_local(image, cancel)
        )
        text, blocks = parse_unlimited_ocr_output(raw, image.width, image.height)
        logger.debug("Unlimited OCR parsed output: chars=%d blocks=%d", len(text), len(blocks))
        return text, blocks

    def recognize(self, image: Image.Image, cancel: threading.Event) -> str:
        text, _blocks = self.recognize_with_blocks(image, cancel)
        return text

    def test_connection(self, cancel: threading.Event) -> str:
        """Verify server reachability or local runtime availability and return config fingerprint."""
        if err := self.config.validation_error():
            raise OCRError(err)
        if self.config.mode == "local":
            if not _call_uocr_ready(self.config.runtime_directory, self.config.device):
                raise OCRError("Install the Unlimited OCR local runtime with uv first.")
            return self.config.fingerprint()
        sample = Image.new("RGB", (64, 32), (255, 255, 255))
        self._infer_via_server(sample, cancel)
        return self.config.fingerprint()
