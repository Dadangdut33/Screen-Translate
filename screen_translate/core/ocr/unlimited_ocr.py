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
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests
from PIL import Image

from screen_translate.core.ocr.base import OCRError, OCRTextBlock
from screen_translate.core.ocr.process import run_command
from screen_translate.core.ocr.uv_runtime import (
    default_runtime_base_directory,
    find_uv,
    install_uv,
    uv_directory,
)

Progress = Callable[[str], None]

UNLIMITED_OCR_MODELS: tuple[str, ...] = (
    "baidu/Unlimited-OCR-2",
    "Unlimited-OCR-2",
    "baidu/Unlimited-OCR",
    "Unlimited-OCR",
)

UNLIMITED_OCR_PACKAGES: tuple[str, ...] = (
    "torch",
    "torchvision",
    "pillow",
    "transformers==4.52.1",
    "huggingface-hub==0.36.0",
    "tokenizers==0.21.4",
    "addict==2.4.0",
    "einops==0.8.2",
    "easydict==1.13",
)

_GROUNDING_RE = re.compile(
    r"<\|ref\|>(.*?)<\|/ref\|>\s*<\|det\|>\s*(\[\[.*?\]\])\s*<\|/det\|>",
    re.DOTALL,
)
_CONTROL_TAG_RE = re.compile(r"<\|/?(?:ref|det|grounding)\|>", re.IGNORECASE)
_PAGE_TAG_RE = re.compile(r"<PAGE>", re.IGNORECASE)


def unlimited_ocr_runtime_directory(custom_directory: str = "") -> Path:
    """Return the isolated virtualenv directory for local Unlimited OCR."""
    cleaned = str(custom_directory or "").strip()
    if cleaned:
        return Path(cleaned).expanduser() / "unlimited_ocr"
    return default_runtime_base_directory() / "unlimited_ocr"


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
        resp = requests.get(
            url,
            params={"author": "baidu", "search": "Unlimited-OCR", "limit": 20},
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
    return result


def _venv_python(root: Path) -> Path:
    if sys.platform == "win32":
        return root / "Scripts" / "python.exe"
    return root / "bin" / "python"


def unlimited_ocr_runtime_ready(custom_directory: str = "") -> bool:
    """Return True when the local uv runtime virtualenv exists with its marker."""
    root = unlimited_ocr_runtime_directory(custom_directory)
    return _venv_python(root).is_file() and (root / ".uocr_ready").is_file()


def install_unlimited_ocr_runtime(
    cancel: threading.Event,
    progress: Progress,
    *,
    custom_directory: str = "",
) -> Path:
    """Create an isolated uv virtualenv and install Unlimited OCR Transformers dependencies."""
    uv = find_uv() or install_uv(cancel, progress)
    if cancel.is_set():
        raise OCRError("Installation cancelled.")
    root = unlimited_ocr_runtime_directory(custom_directory)
    root.parent.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "UV_CACHE_DIR": str(uv_directory() / "cache")}
    kwargs: dict[str, Any] = {"env": env, "capture_output": True, "text": True}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    progress("Creating isolated Python environment for Unlimited OCR…")
    try:
        run_command([uv, "venv", "--python", "3.10", str(root)], cancel, progress, env=env)
    except OCRError:
        if cancel.is_set():
            raise
        progress("Python 3.10 unavailable; falling back to default Python for venv…")
        run_command([uv, "venv", str(root)], cancel, progress, env=env)

    if cancel.is_set():
        raise OCRError("Installation cancelled.")

    py = _venv_python(root)
    progress("Installing PyTorch & Transformers dependencies with uv (this may take several minutes)…")
    run_command([uv, "pip", "install", "--python", str(py), *UNLIMITED_OCR_PACKAGES], cancel, progress, env=env)
    (root / ".uocr_ready").write_text("ready\n", encoding="utf-8")
    progress("Unlimited OCR local runtime installed.")
    return root


def uninstall_unlimited_ocr_runtime(custom_directory: str = "") -> None:
    """Remove the isolated Unlimited OCR virtualenv."""
    root = unlimited_ocr_runtime_directory(custom_directory)
    if root.exists():
        shutil.rmtree(root, ignore_errors=True)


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


class UnlimitedOCRBackend:
    """Run Baidu Unlimited OCR via SGLang/vLLM API server or local uv Transformers runtime."""

    def __init__(self, config: UnlimitedOCRConfig) -> None:
        self.config = config

    def _encode_image_data_uri(self, image: Image.Image) -> str:
        buf = io.BytesIO()
        image.convert("RGB").save(buf, format="PNG")
        encoded = base64.b64encode(buf.getvalue()).decode("ascii")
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
            resp = requests.post(
                self.config.normalized_endpoint(),
                headers=headers,
                json=payload,
                timeout=max(10, int(self.config.timeout)),
                proxies=proxies,
            )
            resp.raise_for_status()
            data = resp.json()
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
        if not unlimited_ocr_runtime_ready(self.config.runtime_directory):
            raise OCRError("Install the Unlimited OCR local runtime with uv in OCR settings first.")
        if cancel.is_set():
            raise OCRError("OCR cancelled.")

        root = unlimited_ocr_runtime_directory(self.config.runtime_directory)
        py = _venv_python(root)
        with tempfile.TemporaryDirectory(prefix="uocr_") as tmp:
            img_path = Path(tmp) / "input.png"
            out_dir = Path(tmp) / "out"
            out_dir.mkdir(parents=True, exist_ok=True)
            image.convert("RGB").save(img_path, format="PNG")

            script = (
                "import json, sys, torch\n"
                "from transformers import AutoModel, AutoTokenizer\n"
                "model_name, img_file, out_dir, device = sys.argv[1:5]\n"
                "tok = AutoTokenizer.from_pretrained(model_name, trust_remote_code=True)\n"
                "dtype = torch.bfloat16 if (device == 'cuda' and torch.cuda.is_available()) else torch.float32\n"
                "model = AutoModel.from_pretrained(model_name, trust_remote_code=True, use_safetensors=True, torch_dtype=dtype).eval()\n"
                "if device == 'cuda' and torch.cuda.is_available():\n"
                "    model = model.cuda()\n"
                "text = model.infer(tok, image_file=img_file, output_path=out_dir, save_results=False)\n"
                "print(json.dumps({'text': str(text or '')}))\n"
            )
            hf_cache = root / "hf_cache"
            hf_cache.mkdir(parents=True, exist_ok=True)
            env = {**os.environ, "HF_HOME": str(hf_cache)}
            kwargs: dict[str, Any] = {
                "env": env,
                "capture_output": True,
                "text": True,
                "timeout": max(30, int(self.config.timeout)),
            }
            if sys.platform == "win32":
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            res = subprocess.run(
                [str(py), "-c", script, self.config.model.strip(), str(img_path), str(out_dir), self.config.device],
                check=False,
                **kwargs,
            )
            if res.returncode != 0:
                raise OCRError(f"Unlimited OCR local inference failed: {res.stderr.strip() or res.stdout.strip()}")
            lines = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
            if not lines:
                return ""
            try:
                parsed = json.loads(lines[-1])
                return str(parsed.get("text", ""))
            except ValueError:
                return lines[-1]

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
        return parse_unlimited_ocr_output(raw, image.width, image.height)

    def recognize(self, image: Image.Image, cancel: threading.Event) -> str:
        text, _blocks = self.recognize_with_blocks(image, cancel)
        return text

    def test_connection(self, cancel: threading.Event) -> str:
        """Verify server reachability or local runtime availability and return config fingerprint."""
        if err := self.config.validation_error():
            raise OCRError(err)
        if self.config.mode == "local":
            if not unlimited_ocr_runtime_ready(self.config.runtime_directory):
                raise OCRError("Install the Unlimited OCR local runtime with uv first.")
            return self.config.fingerprint()
        sample = Image.new("RGB", (64, 32), (255, 255, 255))
        self._infer_via_server(sample, cancel)
        return self.config.fingerprint()
