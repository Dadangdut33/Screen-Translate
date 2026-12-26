"""Qt orchestration for OCR, isolated runtimes and per-engine model status.

Settings are copied before dispatch. Workers never touch QSettings or widgets.
Only one inference/install/download job can run at a time; status probes are small,
independent background jobs. A warm neural worker is reused between captures.
"""

from __future__ import annotations

import logging
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, replace
from typing import Any
from urllib.parse import urlsplit

from PIL.Image import Image
from PyQt6.QtCore import QObject, QRunnable, QThreadPool, pyqtSignal, pyqtSlot

from screen_translate.config.llm_profiles import (
    find_vision_profile,
    is_vision_engine_name,
    vision_profile_names,
    vision_profiles_from_settings,
)
from screen_translate.config.settings import SettingsManager
from screen_translate.core.ocr.base import OCRError, OCRTextBlock
from screen_translate.core.ocr.catalog import (
    DEFAULT_PADDLE_OCR_MODELS,
    NEURAL_ENGINES,
    OCR_ENGINES,
    UNLIMITED_OCR_ENGINE,
    VISION_ENGINE,
    NeuralOCRConfig,
    default_gpu_device,
    device_bucket,
    engine_key,
    format_ocr_model_entry,
    language_codes,
    merge_paddle_models,
    ocr_model_display_label,
    paddle_model_spec,
    paddle_recognition_models,
    parse_ocr_model_entry,
    parse_ocr_model_selection,
    profile_language_codes,
    read_cached_languages,
    read_cached_paddle_models,
    read_cached_versions,
    read_custom_paddle_models,
    resolve_neural_language,
    resolve_ocr_variant_id,
)
from screen_translate.core.ocr.download_progress import DownloadProgress
from screen_translate.core.ocr.language_compat import resolve_tesseract_language_code
from screen_translate.core.ocr.model_catalog import (
    easyocr_recognition_models,
    get_engine_models,
    merge_engine_models,
    read_cached_engine_models,
    read_custom_engine_models,
)
from screen_translate.core.ocr.neural import (
    NeuralOCRBackend,
    check_neural_runtime_update,
    fetch_available_neural_languages,
    fetch_available_neural_versions,
    fetch_easyocr_models,
    fetch_paddle_ocr_models,
    install_runtime,
    installed_neural_runtime_device,
    installed_neural_runtime_version,
    installed_neural_variants,
    runtime_directory,
    runtime_ready,
    uninstall_runtime,
)
from screen_translate.core.ocr.preprocessing import (
    PreprocessedOCRImage,
    load_ocr_preprocessing_config,
    preprocess_ocr_image,
    remap_ocr_blocks,
)
from screen_translate.core.ocr.tesseract import (
    TesseractOCRBackend,
    _get_installed_languages,
    find_tesseract_executable,
)
from screen_translate.core.ocr.tesseract_setup import (
    available_tessdata_languages,
    check_tesseract_update,
    delete_app_tessdata,
    delete_app_tessdata_language,
    download_all_tessdata_languages,
    download_tessdata_language,
    fetch_available_tessdata_languages,
    fetch_available_tesseract_versions,
    has_app_tessdata_cache,
    install_tesseract,
    installed_app_tessdata_languages,
    installed_tesseract_version,
    uninstall_tesseract,
)
from screen_translate.core.ocr.unlimited_ocr import (
    UNLIMITED_OCR_RECOMMENDED_TRANSFORMERS,
    UnlimitedOCRBackend,
    UnlimitedOCRConfig,
    close_unlimited_ocr_worker,
    download_unlimited_ocr_model,
    fetch_available_unlimited_ocr_versions,
    fetch_unlimited_ocr_model_specs,
    install_unlimited_ocr_runtime,
    installed_unlimited_ocr_models,
    read_unlimited_ocr_runtime_info,
    uninstall_unlimited_ocr_runtime,
    unlimited_ocr_runtime_ready,
    warmup_unlimited_ocr_worker,
)
from screen_translate.core.ocr.uv_runtime import configure_uv_runtime, install_uv, uninstall_uv
from screen_translate.core.ocr.vision import (
    DEFAULT_VISION_PROMPT,
    ImageTranslation,
    VisionConfig,
    VisionOverlayResult,
    VisionTranslator,
)
from screen_translate.core.translation.proxy import (
    PROXY_TARGET_OCR_UNLIMITED,
    PROXY_TARGET_OCR_VISION,
    resolve_proxy_for_target,
)

Progress = Callable[[str | DownloadProgress], None]
JobFunction = Callable[[threading.Event, Progress], Any]
logger = logging.getLogger(__name__)


def _safe_url_target(url: str) -> str:
    """Return scheme://host[:port]/path without credentials or query parameters."""
    try:
        parts = urlsplit(url.strip())
        if not parts.scheme or not parts.hostname:
            return "<invalid>"
        host = parts.hostname
        if parts.port is not None:
            host = f"{host}:{parts.port}"
        return f"{parts.scheme}://{host}{parts.path or ''}"
    except ValueError:
        return "<invalid>"


def _check_uocr_ready(custom_directory: str = "", device: str = "") -> bool:
    try:
        return unlimited_ocr_runtime_ready(custom_directory, device)
    except TypeError:
        return unlimited_ocr_runtime_ready(custom_directory)  # type: ignore[call-arg]


def _read_uocr_info(custom_directory: str = "", device: str = "") -> dict[str, str]:
    try:
        return read_unlimited_ocr_runtime_info(custom_directory, device)
    except TypeError:
        return read_unlimited_ocr_runtime_info(custom_directory)  # type: ignore[call-arg]


def _ocr_model_summary(
    engine: str,
    *,
    config: NeuralOCRConfig | None = None,
    unlimited_cfg: UnlimitedOCRConfig | None = None,
    vision_cfg: VisionConfig | None = None,
) -> str:
    """Return a concise non-sensitive model/variant label for log lines."""
    if config is not None:
        return config.variant or "default"
    if unlimited_cfg is not None:
        return unlimited_cfg.model or "default"
    if vision_cfg is not None:
        return vision_cfg.model or "default"
    if engine == "Tesseract":
        return "tessdata"
    return "default"


class _Signals(QObject):
    finished = pyqtSignal(str, str, object, str)
    progress = pyqtSignal(str, str)
    download_progress = pyqtSignal(str, object)


class _Job(QRunnable):
    def __init__(self, engine: str, action: str, fn: JobFunction, cancel: threading.Event) -> None:
        super().__init__()
        self.engine, self.action, self.fn, self.cancel = engine, action, fn, cancel
        self.signals = _Signals()

    @pyqtSlot()
    def run(self) -> None:
        result, error = None, ""
        started = time.perf_counter()
        logger.debug("OCR job started: engine=%s action=%s", self.engine, self.action)
        try:
            if self.cancel.is_set():
                raise OCRError("OCR operation cancelled.")
            result = self.fn(self.cancel, self._report_progress)
        except Exception as exc:
            error = str(exc)
            if not isinstance(exc, OCRError):
                logger.debug(
                    "Unexpected OCR job exception: engine=%s action=%s",
                    self.engine,
                    self.action,
                    exc_info=True,
                )
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        logger.debug(
            "OCR job finished: engine=%s action=%s elapsed=%.0fms error=%s",
            self.engine,
            self.action,
            elapsed_ms,
            error or "none",
        )
        self.signals.finished.emit(self.engine, self.action, result, error)

    def _report_progress(self, update: str | DownloadProgress) -> None:
        if isinstance(update, DownloadProgress):
            self.signals.download_progress.emit(self.engine, update)
        else:
            self.signals.progress.emit(self.engine, update)


class OCRController(QObject):
    changed = pyqtSignal()
    busy_changed = pyqtSignal(bool)
    progress = pyqtSignal(str, str)
    download_progress = pyqtSignal(str, object)
    operation_finished = pyqtSignal(str, str, str)
    update_checked = pyqtSignal(str, object)
    versions_loaded = pyqtSignal(str, object)
    models_catalog_loaded = pyqtSignal(str, object)
    languages_catalog_loaded = pyqtSignal(str, object)
    recognized = pyqtSignal(str)
    blocks_recognized = pyqtSignal(object)
    image_translated = pyqtSignal(object)
    lens_image_translated = pyqtSignal(object)
    image_translation_failed = pyqtSignal(str)
    recognition_failed = pyqtSignal(str)

    def __init__(self, settings: SettingsManager, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(1)
        self.busy = False
        self.active_engine = ""
        self.active_action = ""
        self.cancel_event = threading.Event()
        self._backend: NeuralOCRBackend | None = None
        self._jobs: dict[tuple[str, str], _Job] = {}
        self.status: dict[str, dict[str, Any]] = {}
        self.update_info: dict[str, dict[str, Any]] = {}
        self._probe_again: set[str] = set()
        self._closed = False
        self.warmup_language: Callable[[str], str | None] | None = None
        self._warmup_cancel = threading.Event()
        self._warmup_key: tuple[str, str] | None = None
        self._testing_vision_profile: str | None = None
        self._active_vision_profile: str | None = None
        self.sync_uv_settings()

    def sync_uv_settings(self) -> None:
        """Apply persisted uv_mode and uv_directory settings to uv_runtime."""
        configure_uv_runtime(
            mode=str(self.settings.get("uv_mode", "app_only")),
            custom_directory=str(self.settings.get("uv_directory", "")),
        )

    def install_app_uv(self) -> bool:
        """Install an isolated app-only uv binary into the configured uv_directory."""
        self.sync_uv_settings()
        custom_dir = str(self.settings.get("uv_directory", ""))
        logger.info("Installing app-managed uv runtime (directory=%s)", custom_dir or "<default>")
        return self._start(
            "uv",
            "install_uv",
            lambda cancel, progress: install_uv(
                cancel, progress, custom_directory=custom_dir, force_app_only=True
            ),
        )

    def uninstall_app_uv(self) -> bool:
        """Remove the app-managed uv binary (never touches system uv)."""
        self.sync_uv_settings()
        custom_dir = str(self.settings.get("uv_directory", ""))
        logger.info("Removing app-managed uv runtime (directory=%s)", custom_dir or "<default>")

        def remove(_cancel: threading.Event, progress: Progress) -> None:
            progress("Removing app-managed uv…")
            uninstall_uv(custom_directory=custom_dir)

        return self._start("uv", "uninstall_uv", remove)

    def config(self, engine: str, *, profile: str | None = None) -> NeuralOCRConfig:
        base, model_part, dev_bucket = parse_ocr_model_selection(engine)
        key = engine_key(base)
        variant = (
            str(self.settings.get("paddleocr_variant", "mobile"))
            if base == "PaddleOCR"
            else (
                str(self.settings.get("easyocr_variant", "craft_standard"))
                if base == "EasyOCR"
                else "mobile"
            )
        )
        if profile and str(profile).strip():
            variant = resolve_ocr_variant_id(base, str(profile).strip())
        elif model_part:
            variant = resolve_ocr_variant_id(base, model_part)
        other_recognizers = self.settings.get(f"{key}_allow_other_recognizers", {})
        device = str(self.settings.get(f"{key}_device", "cpu"))
        if dev_bucket == "cpu":
            device = "cpu"
        elif dev_bucket == "gpu":
            device = default_gpu_device(base)
        return NeuralOCRConfig(
            engine=base,
            model_directory=str(self.settings.get(f"{key}_model_directory", "")),
            language=str(self.settings.get(f"{key}_language", "en")),
            device=device,
            cpu_threads=int(self.settings.get(f"{key}_cpu_threads", 2)),
            max_image_size=int(self.settings.get(f"{key}_max_image_size", 1600)),
            resize_large_images=bool(self.settings.get(f"{key}_resize_large_images", True)),
            confidence=float(self.settings.get(f"{key}_confidence", 0.3)),
            variant=variant,
            orientation=bool(self.settings.get(f"{key}_orientation", False)),
            timeout=int(self.settings.get("ocr_timeout", 120)),
            runtime_directory=str(self.settings.get(f"{key}_runtime_directory", "")),
            allow_other_recognizers=(
                isinstance(other_recognizers, dict) and other_recognizers.get(variant) is True
            ),
        )

    def _tesseract_options(self) -> dict[str, Any]:
        return {
            "tesseract_path": str(self.settings.get("tesseract_loc", "")),
            "install_dir": str(self.settings.get("tesseract_install_dir", "")) if sys.platform == "win32" else "",
            "tessdata_dir": str(self.settings.get("tesseract_tessdata_dir", "")),
            "extra_config": str(self.settings.get("tesseract_config", "")),
            "grayscale": bool(self.settings.get("enhance_with_grayscale", True)),
            "use_cv2_contour": bool(self.settings.get("enhance_with_cv2_contour", False)),
            "save_cv2_contour_image": bool(self.settings.get("save_cv2_contour_image", False)),
            "background_mode": str(self.settings.get("enhance_background", "Auto-Detect")),
        }

    def is_vision_engine(self, engine: str | None = None) -> bool:
        """Return True when *engine* (or active engine) refers to LLM Vision or a Vision profile."""
        target = str(engine if engine is not None else self.settings.get("ocr_backend", "Tesseract")).strip()
        # Local model entries already identify their engine. Avoid a SQLite
        # profile lookup for each language, button and capture readiness check.
        base, _ = parse_ocr_model_entry(target)
        if base in OCR_ENGINES:
            return base == VISION_ENGINE
        return is_vision_engine_name(self.settings, target)

    def available_engines(self) -> list[str]:
        """Return selectable OCR engine names, expanding installed models, compute devices, and Vision profiles."""
        engines: list[str] = ["Tesseract"]
        for eng in NEURAL_ENGINES:
            state = self.status.get(eng, {})
            runtimes = state.get("runtimes")
            if isinstance(runtimes, dict) and any(isinstance(runtimes.get(b), dict) for b in ("gpu", "cpu")):
                emitted = 0
                for bucket in ("gpu", "cpu"):
                    b_state = runtimes.get(bucket)
                    if not isinstance(b_state, dict) or not b_state.get("runtime_ready"):
                        continue
                    variants_map = b_state.get("installed_variants")
                    if isinstance(variants_map, dict) and variants_map:
                        for variant_id in variants_map:
                            engines.append(
                                format_ocr_model_entry(
                                    eng, ocr_model_display_label(eng, str(variant_id)), bucket
                                )
                            )
                            emitted += 1
                if emitted == 0:
                    engines.append(eng)
            else:
                variants_map = state.get("installed_variants")
                installed_dev = str(state.get("installed_device", "")).strip()
                if isinstance(variants_map, dict) and variants_map:
                    for variant_id in variants_map:
                        engines.append(
                            format_ocr_model_entry(
                                eng, ocr_model_display_label(eng, str(variant_id)), installed_dev
                            )
                        )
                else:
                    engines.append(eng)

        uconfig = self.unlimited_ocr_config()
        if uconfig.mode == "local":
            u_state = self.status.get(UNLIMITED_OCR_ENGINE, {})
            cached_models = u_state.get("installed_models")
            u_runtimes = u_state.get("runtimes")
            if isinstance(cached_models, list) and cached_models:
                if isinstance(u_runtimes, dict) and any(
                    isinstance(u_runtimes.get(b), dict) for b in ("gpu", "cpu")
                ):
                    added = 0
                    for bucket in ("gpu", "cpu"):
                        b_state = u_runtimes.get(bucket)
                        if not isinstance(b_state, dict) or not b_state.get("runtime_ready"):
                            continue
                        for model_id in cached_models:
                            engines.append(
                                format_ocr_model_entry(UNLIMITED_OCR_ENGINE, str(model_id), bucket)
                            )
                            added += 1
                    if added == 0:
                        engines.append(UNLIMITED_OCR_ENGINE)
                else:
                    for model_id in cached_models:
                        engines.append(format_ocr_model_entry(UNLIMITED_OCR_ENGINE, str(model_id)))
            else:
                engines.append(UNLIMITED_OCR_ENGINE)
        else:
            if (
                self.settings.get("unlimited_ocr_verified_config", "") == uconfig.fingerprint()
                and uconfig.model.strip()
            ):
                engines.append(format_ocr_model_entry(UNLIMITED_OCR_ENGINE, uconfig.model.strip()))
            else:
                engines.append(UNLIMITED_OCR_ENGINE)

        v_names = vision_profile_names(self.settings)
        if v_names:
            engines.extend(v_names)
        else:
            engines.append(VISION_ENGINE)
        return engines

    def _resolved_vision_profile(self, profile_name: str | None = None) -> dict[str, Any] | None:
        target = str(profile_name if profile_name is not None else self.settings.get("ocr_backend", "")).strip()
        return find_vision_profile(self.settings, target)

    def _vision_verified_fingerprint(self, profile_name: str | None = None) -> str:
        profile = self._resolved_vision_profile(profile_name)
        if profile is not None:
            return str(profile.get("verified_config", ""))
        return str(self.settings.get("vision_verified_config", ""))

    def _set_vision_verified_fingerprint(self, profile_name: str | None, fingerprint: str) -> None:
        profile = self._resolved_vision_profile(profile_name)
        if profile is not None:
            profiles = vision_profiles_from_settings(self.settings)
            updated = []
            target_id = str(profile.get("id", ""))
            for row in profiles:
                if row.get("id") == target_id or row.get("name") == profile.get("name"):
                    row = {**row, "verified_config": fingerprint}
                updated.append(row)
            self.settings.set("vision_profiles", updated)
            return
        self.settings.set("vision_verified_config", fingerprint)

    def vision_config(self, profile_name: str | None = None) -> VisionConfig:
        # Keep readiness deterministic when proxy collection has multiple entries.
        proxies, no_proxy = resolve_proxy_for_target(
            self.settings, PROXY_TARGET_OCR_VISION, deterministic=True
        )
        profile = self._resolved_vision_profile(profile_name)
        if profile is not None:
            return VisionConfig(
                base_url=str(profile.get("base_url", "http://127.0.0.1:1234/v1")),
                api_key=str(profile.get("api_key", "")),
                model=str(profile.get("model", "")),
                timeout=int(profile.get("timeout", 120)),
                max_image_size=int(profile.get("max_image_size", 2048)),
                resize_large_images=bool(profile.get("resize_large_images", True)),
                prompt=str(profile.get("prompt", "")) or DEFAULT_VISION_PROMPT,
                proxy_http=proxies.get("http", ""),
                proxy_https=proxies.get("https", ""),
                no_proxy=no_proxy,
            )
        return VisionConfig(
            base_url=str(self.settings.get("vision_base_url", "http://127.0.0.1:1234/v1")),
            api_key=str(self.settings.get("vision_api_key", "")),
            model=str(self.settings.get("vision_model", "")),
            timeout=int(self.settings.get("vision_timeout", 120)),
            max_image_size=int(self.settings.get("vision_max_image_size", 2048)),
            resize_large_images=bool(self.settings.get("vision_resize_large_images", True)),
            prompt=str(self.settings.get("vision_prompt", "")) or DEFAULT_VISION_PROMPT,
            proxy_http=proxies.get("http", ""),
            proxy_https=proxies.get("https", ""),
            no_proxy=no_proxy,
        )

    def unlimited_ocr_config(self, engine: str | None = None) -> UnlimitedOCRConfig:
        base, model_part, dev_bucket = parse_ocr_model_selection(engine or "")
        selected_model = (
            model_part
            if base == UNLIMITED_OCR_ENGINE and model_part
            else str(self.settings.get("unlimited_ocr_model", "baidu/Unlimited-OCR-2"))
        )
        device = str(self.settings.get("unlimited_ocr_device", "cuda"))
        if base == UNLIMITED_OCR_ENGINE:
            if dev_bucket == "cpu":
                device = "cpu"
            elif dev_bucket == "gpu":
                device = default_gpu_device(UNLIMITED_OCR_ENGINE)
        proxies, _ = resolve_proxy_for_target(
            self.settings, PROXY_TARGET_OCR_UNLIMITED, deterministic=True
        )
        return UnlimitedOCRConfig(
            mode=str(self.settings.get("unlimited_ocr_mode", "server")),
            base_url=str(self.settings.get("unlimited_ocr_base_url", "http://127.0.0.1:10000")),
            api_key=str(self.settings.get("unlimited_ocr_api_key", "")),
            model=selected_model,
            crop_mode=bool(self.settings.get("unlimited_ocr_crop_mode", True)),
            max_tokens=int(self.settings.get("unlimited_ocr_max_tokens", 8000)),
            timeout=int(self.settings.get("unlimited_ocr_timeout", 120)),
            device=device,
            runtime_directory=str(self.settings.get("unlimited_ocr_runtime_directory", "")),
            proxy_enabled=bool(proxies),
            proxy_http=proxies.get("http", ""),
            proxy_https=proxies.get("https", ""),
        )

    def _config_snapshot(self, engine: str) -> dict[str, Any]:
        if self.is_vision_engine(engine):
            return asdict(self.vision_config(engine))
        base, _ = parse_ocr_model_entry(engine)
        if base == UNLIMITED_OCR_ENGINE:
            return asdict(self.unlimited_ocr_config(engine))
        return asdict(self.config(engine)) if base in NEURAL_ENGINES else self._tesseract_options()

    def languages(self, engine: str, *, profile: str | None = None) -> list[str]:
        base, _ = parse_ocr_model_entry(engine)
        if base in NEURAL_ENGINES:
            return self.config(engine, profile=profile).supported_languages()
        return list(self.status.get(base, {}).get("languages", []))

    def readiness_reason(self, engine: str, language: str | None = None) -> str:
        """An empty reason means the selected runtime and model are ready for use."""
        base, model_part, dev_bucket = parse_ocr_model_selection(engine)
        if base not in OCR_ENGINES and engine not in self.available_engines():
            return "Choose a ready OCR engine, or use Set up OCR."
        if self.is_vision_engine(engine):
            config = self.vision_config(engine)
            if error := config.validation_error():
                return error
            if self._vision_verified_fingerprint(engine) != config.fingerprint():
                return "Test the image connection in LLM vision settings before capturing."
            return ""
        if base == UNLIMITED_OCR_ENGINE:
            uconfig = self.unlimited_ocr_config(engine)
            if error := uconfig.validation_error():
                return error
            if uconfig.mode == "local":
                if not _check_uocr_ready(uconfig.runtime_directory, uconfig.device):
                    return "Install the Unlimited OCR local runtime with uv in OCR settings."
                return ""
            if self.settings.get("unlimited_ocr_verified_config", "") != uconfig.fingerprint():
                return "Test the Unlimited OCR server connection in OCR settings before capturing."
            return ""
        state = self.status.get(base)
        if state is None:
            return f"Checking {base} readiness…"
        expected = self._config_snapshot(engine)
        recorded = state.get("config")
        if isinstance(recorded, dict):
            # The preference controls which downloaded models can be used.
            # The status probe inventories all downloads for every profile.
            expected["allow_other_recognizers"] = recorded.get("allow_other_recognizers", False)
            if model_part is not None:
                expected = {**expected, "variant": recorded.get("variant")}
            if dev_bucket is not None:
                expected = {**expected, "device": recorded.get("device")}
        if isinstance(recorded, dict):
            recorded = {"allow_other_recognizers": False, **recorded}
        if recorded != expected:
            return f"Checking the updated {base} settings…"
        runtimes = state.get("runtimes")
        target_state: dict[str, Any] = state
        if base in NEURAL_ENGINES and isinstance(runtimes, dict):
            lookup_bucket = dev_bucket or device_bucket(self.config(engine).device) or "cpu"
            bucket_state = runtimes.get(lookup_bucket)
            if isinstance(bucket_state, dict):
                target_state = bucket_state
        if not target_state.get("runtime_ready"):
            return str(target_state.get("error") or state.get("error") or f"Install the {base} runtime in OCR settings.")
        if base == "Tesseract":
            if not state.get("languages"):
                return "Download or install at least one Tesseract language pack, then refresh OCR status."
            if language is not None and language not in state["languages"]:
                return f"The Tesseract language pack '{language}' is not installed."
        else:
            cfg = self.config(engine)
            variants_map = target_state.get("installed_variants")
            if model_part is not None and isinstance(variants_map, dict):
                downloaded_langs = variants_map.get(cfg.variant, [])
            else:
                downloaded_langs = target_state.get("downloaded", [])
            supported = cfg.supported_languages()
            if language is None:
                if any(code in supported for code in downloaded_langs):
                    return ""
                return f"Download a language for the selected {base} profile in OCR settings."
            if language not in supported:
                return self.recognizer_notice(cfg, language) or (
                    f"The selected {base} profile does not support '{language}'."
                )
            if language not in downloaded_langs:
                return f"Download {base} models for '{language}' in OCR settings."
        return ""

    def recognizer_notice(self, config: NeuralOCRConfig, language: str) -> str:
        """Explain the profile's policy when the source needs another recognizer."""
        recognizer = config.alternate_recognizer(language)
        if not recognizer:
            return ""
        if config.allow_other_recognizers:
            return f"{config.engine} will read '{language}' with {recognizer}."
        return (
            f"'{language}' requires {recognizer}. In {config.engine} settings, enable "
            "“Allow other recognition models” for this profile or choose another profile."
        )

    def _resolve_capture_language(
        self, config: NeuralOCRConfig, selected: str, overrides: dict[str, str]
    ) -> str:
        language = resolve_neural_language(config.engine, selected, config.language, overrides)
        if language and language in config.supported_languages():
            return language
        if language:
            if notice := self.recognizer_notice(config, language):
                raise OCRError(notice)
        raise OCRError(f"Source language '{selected}' is incompatible with {config.engine}. Set an OCR Key Override.")

    def is_ready(self, engine: str, language: str | None = None) -> bool:
        return not self.readiness_reason(engine, language)

    def has_runtime_without_models(self, engine: str) -> bool:
        """Return True when *engine*'s runtime is installed but no language models are downloaded yet."""
        base, model_part, dev_bucket = parse_ocr_model_selection(engine)
        if self.is_vision_engine(engine) or base == UNLIMITED_OCR_ENGINE:
            return False
        state = self.status.get(base, {})
        if not state:
            return False
        if base == "Tesseract":
            return bool(state.get("runtime_ready", False)) and not bool(state.get("languages"))
        if base in NEURAL_ENGINES:
            cfg = self.config(engine)
            runtimes = state.get("runtimes")
            target_state: dict[str, Any] = state
            if isinstance(runtimes, dict):
                lookup_bucket = dev_bucket or device_bucket(cfg.device) or "cpu"
                bucket_state = runtimes.get(lookup_bucket)
                if isinstance(bucket_state, dict):
                    target_state = bucket_state
            variants_map = target_state.get("installed_variants")
            downloaded = (
                variants_map.get(cfg.variant, [])
                if model_part is not None and isinstance(variants_map, dict)
                else target_state.get("downloaded", [])
            )
            return bool(target_state.get("runtime_ready")) and not set(downloaded).intersection(
                cfg.supported_languages()
            )
        return False

    def selectable_engines(self) -> list[tuple[str, str]]:
        """Return ``(engine_name, warning_or_empty)`` for ready engines and runtime-only engines."""
        items: list[tuple[str, str]] = []
        for engine in self.available_engines():
            if self.is_ready(engine):
                items.append((engine, ""))
            elif self.has_runtime_without_models(engine):
                items.append((engine, "No models"))
        return items

    def ready_engines(self) -> list[str]:
        return [engine for engine in self.available_engines() if self.is_ready(engine)]

    def _neural(self, config: NeuralOCRConfig) -> NeuralOCRBackend:
        """Called exclusively from the serial OCR pool."""
        if self._backend is None or self._backend.config != config:
            if self._backend is not None:
                self._backend.close()
            self._backend = NeuralOCRBackend(config)
        return self._backend

    def busy_notice_for(self, engine: str) -> str:
        """Return a human-readable notice when another OCR engine is currently busy."""
        if not self.busy or not self.active_engine or self.active_engine == engine:
            return ""
        action_labels = {
            "install": "installing runtime",
            "uninstall": "uninstalling runtime",
            "download": "downloading model",
            "download_all": "downloading all models",
            "delete": "deleting models",
            "test": "testing connection",
            "recognize": "running OCR",
            "recognize_blocks": "running Lens OCR",
            "translate_image": "translating image",
            "translate_image_blocks": "running Lens translation",
        }
        action_text = action_labels.get(self.active_action, self.active_action or "running setup")
        return f"Currently setting up {self.active_engine} ({action_text})… Controls are paused until this finishes."

    def _start(self, engine: str, action: str, fn: JobFunction) -> bool:
        if self.busy or self._closed:
            return False
        self.busy = True
        self.active_engine = engine
        self.active_action = action
        self.cancel_event = threading.Event()
        job = _Job(engine, action, fn, self.cancel_event)
        job.signals.finished.connect(self._finished)
        job.signals.progress.connect(self.progress)
        job.signals.download_progress.connect(self.download_progress)
        self._jobs[(engine, action)] = job
        if action in {"install", "uninstall", "download", "download_all", "download_selected", "delete", "delete_language", "test"}:
            self.status.pop(engine, None)
            self.changed.emit()
        self.busy_changed.emit(True)
        self.pool.start(job)
        return True

    @pyqtSlot(str, str, object, str)
    def _finished(self, engine: str, action: str, result: Any, error: str) -> None:
        self._jobs.pop((engine, action), None)
        if self._closed:
            return
        if action == "versions":
            if not error and isinstance(result, dict):
                versions_list = result.get("versions", [])
                count = len(versions_list) if isinstance(versions_list, list) else 0
                logger.info("Loaded %s versions catalog: count=%d latest=%s", engine, count, result.get("latest", ""))
                self.versions_loaded.emit(engine, result)
            else:
                logger.warning("Failed to refresh %s versions catalog: %s", engine, error or "unknown error")
            return
        if action in {"paddle_models", "models"}:
            if not error and isinstance(result, dict):
                raw_models = result.get("models", [])
                model_list = raw_models if isinstance(raw_models, list) else []
                if engine == "PaddleOCR":
                    merged: list[Any] = merge_paddle_models(model_list, read_custom_paddle_models())
                else:
                    merged = merge_engine_models(model_list, read_custom_engine_models(engine))
                logger.info(
                    "Loaded %s models catalog: source=%s count=%d",
                    engine,
                    result.get("source", "live"),
                    len(merged),
                )
                self.models_catalog_loaded.emit(engine, {**result, "models": merged})
            else:
                logger.warning("Failed to refresh %s models catalog: %s", engine, error or "unknown error")
                self.models_catalog_loaded.emit(
                    engine,
                    {
                        "models": list(get_engine_models(engine)),
                        "source": "error",
                        "error": error or "Could not refresh models.",
                        "refreshing": False,
                    },
                )
            return
        if action == "languages":
            fallback = available_tessdata_languages() if engine == "Tesseract" else language_codes(engine)
            if not error and isinstance(result, dict):
                langs = result.get("languages", [])
                count = len(langs) if isinstance(langs, list) else 0
                logger.info(
                    "Loaded %s languages catalog: source=%s count=%d",
                    engine,
                    result.get("source", "live"),
                    count,
                )
                self.languages_catalog_loaded.emit(engine, result)
                if engine == "PaddleOCR":
                    self.refresh(engine)
            else:
                logger.warning("Failed to refresh %s languages catalog: %s", engine, error or "unknown error")
                self.languages_catalog_loaded.emit(
                    engine,
                    {
                        "languages": fallback,
                        "source": "error",
                        "error": error or "Could not refresh languages.",
                        "refreshing": False,
                    },
                )
            return
        if action == "status":
            if engine in self._probe_again:
                self._probe_again.discard(engine)
                self.refresh(engine)
                return
            self.status[engine] = result or {
                "error": error, "languages": [], "runtime_ready": False, "downloaded": [],
                "config": self._config_snapshot(engine),
            }
            logger.debug(
                "OCR status updated: engine=%s ready=%s downloaded=%d error=%s",
                engine,
                bool(self.status[engine].get("runtime_ready", False)),
                len(self.status[engine].get("downloaded", []) or []),
                self.status[engine].get("error") or "none",
            )
            self.changed.emit()
            active_base, _ = parse_ocr_model_entry(str(self.settings.get("ocr_backend", "Tesseract")))
            if engine == active_base:
                self.warmup_active_engine()
            return
        if self.cancel_event.is_set() and not error:
            error = "OCR operation cancelled."
        if action == "check_update" and not error and isinstance(result, dict):
            self.update_info[engine] = result
            self.update_checked.emit(engine, result)
        if action == "test" and not error:
            if engine == UNLIMITED_OCR_ENGINE:
                if result == self.unlimited_ocr_config().fingerprint():
                    self.settings.set("unlimited_ocr_verified_config", result)
                else:
                    error = "Settings changed during the test. Test the current Unlimited OCR configuration again."
            elif result == self.vision_config(self._testing_vision_profile).fingerprint():
                self._set_vision_verified_fingerprint(self._testing_vision_profile, str(result))
            else:
                error = "Settings changed during the image test. Test the current configuration again."
        if action == "uninstall" and engine == "Tesseract" and not error:
            loc = str(self.settings.get("tesseract_loc", "")).strip()
            if loc and find_tesseract_executable(loc) is None:
                self.settings.set("tesseract_loc", "")
        if action == "translate_image" and error and not self.cancel_event.is_set():
            self._set_vision_verified_fingerprint(self._active_vision_profile if hasattr(self, "_active_vision_profile") else None, "")
        self.busy = False
        self.active_engine = ""
        self.active_action = ""
        self.busy_changed.emit(False)
        if action in {"recognize", "recognize_blocks", "translate_image", "translate_image_blocks"}:
            if error:
                if action in {"translate_image", "translate_image_blocks"}:
                    self.image_translation_failed.emit(error)
                else:
                    self.recognition_failed.emit(error)
                self.refresh(engine)
            elif action == "translate_image":
                self.image_translated.emit(result)
            elif action == "translate_image_blocks":
                self.lens_image_translated.emit(result)
            elif action == "recognize_blocks":
                self.blocks_recognized.emit(result)
            else:
                self.recognized.emit(str(result))
        else:
            if error:
                logger.warning("OCR maintenance action failed: engine=%s action=%s error=%s", engine, action, error)
            elif action in {"install", "uninstall", "download", "download_all", "download_selected", "delete", "delete_language", "test", "install_uv", "uninstall_uv", "check_update"}:
                logger.info("OCR maintenance action completed: engine=%s action=%s", engine, action)
            self.operation_finished.emit(engine, action, error)
            if engine == "uv":
                self.changed.emit()
            else:
                self.refresh(engine)

    def refresh(self, engine: str) -> None:
        """Probe filesystem/runtime status without importing ML packages in the app."""
        if self._closed:
            return
        if self.is_vision_engine(engine):
            self.changed.emit()
            return
        base, _ = parse_ocr_model_entry(engine)
        if base == UNLIMITED_OCR_ENGINE:
            uconfig = self.unlimited_ocr_config()
            u_runtimes = {
                "gpu": {
                    "runtime_ready": _check_uocr_ready(uconfig.runtime_directory, "cuda"),
                    "info": _read_uocr_info(uconfig.runtime_directory, "cuda"),
                },
                "cpu": {
                    "runtime_ready": _check_uocr_ready(uconfig.runtime_directory, "cpu"),
                    "info": _read_uocr_info(uconfig.runtime_directory, "cpu"),
                },
            }
            self.status[UNLIMITED_OCR_ENGINE] = {
                "installed_models": installed_unlimited_ocr_models(uconfig.runtime_directory),
                "runtimes": u_runtimes,
            }
            self.changed.emit()
            active_base, _ = parse_ocr_model_entry(str(self.settings.get("ocr_backend", "Tesseract")))
            if active_base == UNLIMITED_OCR_ENGINE:
                self.warmup_active_engine()
            return
        engine = base
        if (engine, "status") in self._jobs:
            self._probe_again.add(engine)
            return
        self.status.pop(engine, None)
        self.changed.emit()
        if engine == "Tesseract":
            options = self._tesseract_options()

            def inspect(_cancel: threading.Event, _progress: Progress) -> dict[str, Any]:
                _get_installed_languages.cache_clear()
                custom_path = str(options.get("tesseract_path", "")).strip()
                install_dir = str(options.get("install_dir", "")).strip()
                tessdata_dir = str(options.get("tessdata_dir", "")).strip()
                resolved = find_tesseract_executable(custom_path, install_dir)
                app_languages = installed_app_tessdata_languages(tessdata_dir)
                tessdata_exists = has_app_tessdata_cache(tessdata_dir) or bool(app_languages)
                if resolved is None:
                    error = (
                        f"Tesseract executable not found at '{custom_path}'."
                        if custom_path
                        else "Tesseract is not installed. Use Install Tesseract or Alternative manual setup."
                    )
                    return {
                        "languages": [],
                        "app_languages": app_languages,
                        "runtime_ready": False,
                        "downloaded": app_languages,
                        "tessdata_exists": tessdata_exists,
                        "executable_path": "",
                        "error": error,
                        "config": options,
                    }
                backend = TesseractOCRBackend(**options)
                return {
                    "languages": backend.detect_languages(),
                    "app_languages": app_languages,
                    "runtime_ready": True,
                    "downloaded": app_languages,
                    "tessdata_exists": tessdata_exists,
                    "executable_path": backend.executable_path,
                    "installed_version": installed_tesseract_version(custom_path, install_dir),
                    "config": options,
                }
        else:
            config = self.config(engine)

            def inspect(_cancel: threading.Event, _progress: Progress) -> dict[str, Any]:
                langs = language_codes(engine)
                gpu_dev = default_gpu_device(engine)

                def _probe_bucket(dev: str) -> dict[str, Any]:
                    dev_cfg = replace(config, device=dev)
                    rt_dir = runtime_directory(engine, config.runtime_directory, dev)
                    rt_exists = (rt_dir / "screen-translate-runtime.json").is_file() or (rt_dir / "pyvenv.cfg").is_file()
                    ready = runtime_ready(engine, config.runtime_directory, dev)
                    installed_variants = installed_neural_variants(dev_cfg)
                    return {
                        "runtime_ready": ready,
                        "runtime_exists": rt_exists,
                        "installed_version": installed_neural_runtime_version(engine, config.runtime_directory, dev),
                        "installed_device": (
                            installed_neural_runtime_device(engine, config.runtime_directory, dev) or dev
                        )
                        if ready
                        else "",
                        "downloaded": list(installed_variants.get(dev_cfg.variant, [])),
                        "installed_variants": installed_variants,
                        "runtime_dir": str(rt_dir),
                    }

                runtimes = {
                    "cpu": _probe_bucket("cpu"),
                    "gpu": _probe_bucket(gpu_dev),
                }
                active_bucket = device_bucket(config.device) or "cpu"
                active = runtimes.get(active_bucket, runtimes["cpu"])
                return {
                    "languages": langs,
                    "runtime_ready": active["runtime_ready"],
                    "runtime_exists": active["runtime_exists"],
                    "installed_version": active["installed_version"],
                    "installed_device": active["installed_device"],
                    "downloaded": active["downloaded"],
                    "installed_variants": active["installed_variants"],
                    "runtimes": runtimes,
                    "model_cache_exists": (config.model_root / ".screen-translate-models").is_file(),
                    "config": asdict(config),
                }

        job = _Job(engine, "status", inspect, threading.Event())
        job.signals.finished.connect(self._finished)
        self._jobs[(engine, "status")] = job
        pool = QThreadPool.globalInstance()
        assert pool is not None
        pool.start(job)

    def refresh_all(self) -> None:
        for engine in OCR_ENGINES:
            self.refresh(engine)

    def ensure_versions_loaded(self, engine: str, *, force: bool = False) -> None:
        """Load cached OCR versions immediately and refresh stale/missing entries in the background."""
        if self._closed or engine not in {"Tesseract", *NEURAL_ENGINES}:
            return
        versions, latest, is_fresh = read_cached_versions(engine)
        if versions:
            logger.debug("Using cached %s versions (count=%d fresh=%s)", engine, len(versions), is_fresh)
            self.versions_loaded.emit(engine, {"versions": versions, "latest": latest})
        if (is_fresh and not force) or (engine, "versions") in self._jobs:
            return
        logger.debug("Refreshing %s versions catalog in background (force=%s)", engine, force)

        def fetch(cancel: threading.Event, _progress: Progress) -> dict[str, object]:
            fetched = (
                fetch_available_tesseract_versions(cancel)
                if engine == "Tesseract"
                else fetch_available_neural_versions(engine, cancel)
            )
            return {"versions": fetched, "latest": fetched[0] if fetched else ""}

        job = _Job(engine, "versions", fetch, threading.Event())
        job.signals.finished.connect(self._finished)
        self._jobs[(engine, "versions")] = job
        pool = QThreadPool.globalInstance()
        assert pool is not None
        pool.start(job)

    def ensure_paddle_models_loaded(self, *, force: bool = False) -> None:
        """Backward-compatible wrapper around ``ensure_models_loaded('PaddleOCR')``."""
        self.ensure_models_loaded("PaddleOCR", force=force)

    def ensure_models_loaded(self, engine: str, *, force: bool = False) -> None:
        """Emit cached/seed models merged with custom models, then refresh in background."""
        if self._closed or engine not in {"PaddleOCR", "EasyOCR", UNLIMITED_OCR_ENGINE}:
            return
        if engine == "PaddleOCR":
            p_cached, is_fresh, fetched_at = read_cached_paddle_models()
            should_fetch = (not is_fresh) or force
            merged: list[Any] = merge_paddle_models(
                p_cached or list(DEFAULT_PADDLE_OCR_MODELS),
                read_custom_paddle_models(),
            )
            self.models_catalog_loaded.emit(
                "PaddleOCR",
                {
                    "models": merged,
                    "source": "cache" if p_cached else "builtin",
                    "fetched_at": fetched_at,
                    "refreshing": should_fetch,
                },
            )
            if not should_fetch or ("PaddleOCR", "models") in self._jobs:
                logger.debug("Using cached/builtin PaddleOCR models catalog (count=%d fresh=%s)", len(merged), is_fresh)
                return
            logger.debug("Refreshing PaddleOCR models catalog in background (force=%s)", force)

            def fetch_paddle(cancel: threading.Event, _progress: Progress) -> dict[str, object]:
                fetched = fetch_paddle_ocr_models(cancel)
                return {"models": fetched, "source": "live", "fetched_at": time.time(), "refreshing": False}

            job = _Job("PaddleOCR", "models", fetch_paddle, threading.Event())
        else:
            e_cached, is_fresh, fetched_at = read_cached_engine_models(engine)
            should_fetch = (not is_fresh) or force
            fallback = list(get_engine_models(engine))
            merged = merge_engine_models(
                e_cached or [m for m in fallback if not m.custom],
                read_custom_engine_models(engine),
            )
            self.models_catalog_loaded.emit(
                engine,
                {
                    "models": merged,
                    "source": "cache" if e_cached else "builtin",
                    "fetched_at": fetched_at,
                    "refreshing": should_fetch,
                },
            )
            if not should_fetch or (engine, "models") in self._jobs:
                logger.debug("Using cached/builtin %s models catalog (count=%d fresh=%s)", engine, len(merged), is_fresh)
                return
            logger.debug("Refreshing %s models catalog in background (force=%s)", engine, force)

            if engine == "EasyOCR":
                def fetch_other(cancel: threading.Event, _progress: Progress) -> dict[str, object]:
                    fetched = fetch_easyocr_models(cancel)
                    return {"models": fetched, "source": "live", "fetched_at": time.time(), "refreshing": False}
            else:
                u_config = self.unlimited_ocr_config()

                def fetch_other(cancel: threading.Event, _progress: Progress) -> dict[str, object]:
                    if cancel.is_set():
                        raise OCRError("OCR operation cancelled.")
                    fetched = fetch_unlimited_ocr_model_specs(u_config)
                    return {"models": fetched, "source": "live", "fetched_at": time.time(), "refreshing": False}

            job = _Job(engine, "models", fetch_other, threading.Event())

        job.signals.finished.connect(self._finished)
        self._jobs[(engine, "models")] = job
        pool = QThreadPool.globalInstance()
        assert pool is not None
        pool.start(job)

    def ensure_languages_loaded(self, engine: str, *, force: bool = False) -> None:
        """Emit cached/seed OCR languages immediately and refresh from upstream in background."""
        if self._closed or engine not in {"Tesseract", *NEURAL_ENGINES}:
            return
        cached, _groups, is_fresh = read_cached_languages(engine)
        fallback = available_tessdata_languages() if engine == "Tesseract" else language_codes(engine)
        should_fetch = (not is_fresh) or force
        self.languages_catalog_loaded.emit(
            engine,
            {
                "languages": cached or fallback,
                "source": "cache" if cached else "builtin",
                "refreshing": should_fetch,
            },
        )
        if not should_fetch or (engine, "languages") in self._jobs:
            logger.debug(
                "Using cached/builtin %s languages catalog (count=%d fresh=%s)",
                engine,
                len(cached or fallback),
                is_fresh,
            )
            return
        logger.debug("Refreshing %s languages catalog in background (force=%s)", engine, force)

        def fetch(cancel: threading.Event, _progress: Progress) -> dict[str, object]:
            fetched = (
                fetch_available_tessdata_languages(cancel)
                if engine == "Tesseract"
                else fetch_available_neural_languages(engine, cancel)
            )
            return {
                "languages": fetched,
                "source": "live",
                "refreshing": False,
            }

        job = _Job(engine, "languages", fetch, threading.Event())
        job.signals.finished.connect(self._finished)
        self._jobs[(engine, "languages")] = job
        pool = QThreadPool.globalInstance()
        assert pool is not None
        pool.start(job)

    def close_worker(self) -> None:
        """Stop any warm neural OCR worker before moving or removing files."""
        self._warmup_cancel.set()
        self._warmup_key = None
        if self._backend is not None:
            self._backend.close()
            self._backend = None

    def warmup_active_engine(self) -> None:
        """Silently pre-load the active ready uv-based OCR worker in a background thread."""
        if self._closed or self.busy:
            return
        if not bool(self.settings.get("perf_preload_on_startup", True)):
            return
        engine = str(self.settings.get("ocr_backend", "Tesseract"))
        if not self.is_ready(engine):
            return
        base, _ = parse_ocr_model_entry(engine)

        if base in NEURAL_ENGINES:
            cfg = self.config(engine)
            # Warm the recognizer the next capture will use, including language overrides.
            lang = self.warmup_language(engine) if self.warmup_language else cfg.language
            if not lang or lang not in cfg.supported_languages():
                return
            key = (base, f"{cfg.runtime_root}:{cfg.model_root}:{cfg.device}:{cfg.variant}:{lang}")
            if self._warmup_key == key:
                return
            self._warmup_cancel.set()
            cancel = threading.Event()
            self._warmup_cancel = cancel
            self._warmup_key = key

            def _warm_neural() -> None:
                started = time.perf_counter()
                logger.debug("Warming up %s worker (model=%s, language=%s, device=%s)", base, cfg.variant, lang, cfg.device)
                try:
                    self._neural(cfg).warmup(lang, cancel)
                    logger.info(
                        "OCR worker warmed up: engine=%s model=%s language=%s device=%s elapsed=%.0fms",
                        base,
                        cfg.variant,
                        lang,
                        cfg.device,
                        (time.perf_counter() - started) * 1000.0,
                    )
                except Exception:
                    logger.debug("Background OCR warmup skipped for %s", base, exc_info=True)

            threading.Thread(target=_warm_neural, daemon=True, name=f"ocr-warmup-{base}").start()
            return

        if base == UNLIMITED_OCR_ENGINE:
            u_cfg = self.unlimited_ocr_config(engine)
            if u_cfg.mode != "local":
                return
            key = (base, u_cfg.fingerprint())
            if self._warmup_key == key:
                return
            self._warmup_cancel.set()
            cancel = threading.Event()
            self._warmup_cancel = cancel
            self._warmup_key = key

            def _warm_unlimited() -> None:
                started = time.perf_counter()
                logger.debug("Warming up %s local worker (model=%s, device=%s)", engine, u_cfg.model, u_cfg.device)
                try:
                    warmup_unlimited_ocr_worker(u_cfg, cancel)
                    logger.info(
                        "OCR worker warmed up: engine=%s model=%s device=%s elapsed=%.0fms",
                        engine,
                        u_cfg.model,
                        u_cfg.device,
                        (time.perf_counter() - started) * 1000.0,
                    )
                except Exception:
                    logger.debug("Background OCR warmup skipped for %s", engine, exc_info=True)

            threading.Thread(target=_warm_unlimited, daemon=True, name="ocr-warmup-unlimited").start()

    def check_updates(self, engine: str) -> bool:
        logger.info("Checking for OCR updates: engine=%s", engine)
        if engine == "Tesseract":
            custom_path = str(self.settings.get("tesseract_loc", ""))
            install_dir = str(self.settings.get("tesseract_install_dir", "")) if sys.platform == "win32" else ""
            target_version = str(self.settings.get("tesseract_version", "latest"))
            return self._start(
                engine,
                "check_update",
                lambda cancel, progress: check_tesseract_update(
                    cancel,
                    progress,
                    custom_path=custom_path,
                    install_dir=install_dir,
                    target_version=target_version,
                ),
            )
        if engine == UNLIMITED_OCR_ENGINE:
            uocr_runtime_dir = str(self.settings.get("unlimited_ocr_runtime_directory", ""))
            uocr_device = str(self.settings.get("unlimited_ocr_device", "cuda"))

            def check_uocr(cancel: threading.Event, progress: Progress) -> dict[str, Any]:
                progress("Checking transformers versions on PyPI…")
                versions = fetch_available_unlimited_ocr_versions(cancel)
                info = _read_uocr_info(uocr_runtime_dir, uocr_device)
                installed = info.get("version", "")
                latest = versions[0] if versions else UNLIMITED_OCR_RECOMMENDED_TRANSFORMERS
                return {
                    "engine": UNLIMITED_OCR_ENGINE,
                    "installed_version": installed,
                    "latest_version": latest,
                    "available_versions": versions,
                    "update_available": bool(installed and installed != latest),
                }

            return self._start(engine, "check_update", check_uocr)
        if engine in NEURAL_ENGINES:
            key = engine_key(engine)
            cfg = self.config(engine)
            runtime_dir = cfg.runtime_directory
            target_version = str(self.settings.get(f"{key}_runtime_version", "latest"))
            return self._start(
                engine,
                "check_update",
                lambda cancel, progress: check_neural_runtime_update(
                    engine,
                    cancel,
                    progress,
                    custom_directory=runtime_dir,
                    target_version=target_version,
                    device=cfg.device,
                ),
            )
        return False

    def install(self, engine: str, *, allow_uv_install: bool = False, version: str | None = None) -> bool:
        if engine == "Tesseract":
            install_dir = str(self.settings.get("tesseract_install_dir", "")) if sys.platform == "win32" else ""
            tessdata_dir = str(self.settings.get("tesseract_tessdata_dir", ""))
            selected_version = (version if version is not None else str(self.settings.get("tesseract_version", "latest"))) or "latest"
            logger.info("Installing OCR runtime: engine=Tesseract version=%s", selected_version)

            def install_tess(cancel: threading.Event, progress: Progress) -> None:
                _get_installed_languages.cache_clear()
                install_tesseract(
                    cancel,
                    progress,
                    install_dir=install_dir,
                    tessdata_dir=tessdata_dir,
                    version=selected_version,
                )

            return self._start(engine, "install", install_tess)

        if engine == UNLIMITED_OCR_ENGINE:
            uocr_runtime_dir = str(self.settings.get("unlimited_ocr_runtime_directory", ""))
            uocr_device = str(self.settings.get("unlimited_ocr_device", "cuda"))
            uocr_version = (
                version
                if version is not None
                else str(
                    self.settings.get(
                        "unlimited_ocr_runtime_version",
                        UNLIMITED_OCR_RECOMMENDED_TRANSFORMERS,
                    )
                )
            ) or UNLIMITED_OCR_RECOMMENDED_TRANSFORMERS
            logger.info(
                "Installing OCR runtime: engine=%s version=%s device=%s",
                engine,
                uocr_version,
                uocr_device,
            )
            return self._start(
                engine,
                "install",
                lambda cancel, progress: install_unlimited_ocr_runtime(
                    cancel,
                    progress,
                    custom_directory=uocr_runtime_dir,
                    device=uocr_device,
                    version=uocr_version,
                ),
            )

        runtime_cfg = self.config(engine)
        runtime_dir = runtime_cfg.runtime_directory
        selected_device = runtime_cfg.device.strip() or "cpu"
        selected_version = (
            version
            if version is not None
            else str(self.settings.get(f"{engine_key(engine)}_runtime_version", "latest"))
        ) or "latest"
        logger.info(
            "Installing OCR runtime: engine=%s version=%s device=%s allow_uv=%s",
            engine,
            selected_version,
            selected_device,
            allow_uv_install,
        )

        def install(cancel: threading.Event, progress: Progress) -> None:
            self.close_worker()
            if allow_uv_install:
                install_uv(cancel, progress)
            kwargs: dict[str, Any] = {}
            if runtime_dir:
                kwargs["custom_directory"] = runtime_dir
            if selected_version != "latest":
                kwargs["version"] = selected_version
            if selected_device != "cpu":
                kwargs["device"] = selected_device
            install_runtime(engine, cancel, progress, **kwargs)

        return self._start(engine, "install", install)

    def uninstall(self, engine: str) -> bool:
        logger.info("Uninstalling OCR runtime: engine=%s", engine)
        if engine == "Tesseract":
            custom_path = str(self.settings.get("tesseract_loc", ""))
            install_dir = str(self.settings.get("tesseract_install_dir", ""))

            def uninstall_tess(cancel: threading.Event, progress: Progress) -> None:
                _get_installed_languages.cache_clear()
                uninstall_tesseract(cancel, progress, custom_path=custom_path, install_dir=install_dir)

            return self._start(engine, "uninstall", uninstall_tess)

        if engine == UNLIMITED_OCR_ENGINE:
            uocr_runtime_dir = str(self.settings.get("unlimited_ocr_runtime_directory", ""))
            uocr_device = str(self.settings.get("unlimited_ocr_device", "cuda"))

            def remove_uocr(_cancel: threading.Event, progress: Progress) -> None:
                progress(f"Removing Unlimited OCR ({uocr_device.upper()}) runtime…")
                uninstall_unlimited_ocr_runtime(custom_directory=uocr_runtime_dir, device=uocr_device)

            return self._start(engine, "uninstall", remove_uocr)

        runtime_cfg = self.config(engine)
        runtime_dir = runtime_cfg.runtime_directory

        def remove(_cancel: threading.Event, progress: Progress) -> None:
            self.close_worker()
            progress(f"Removing {engine} runtime…")
            uninstall_runtime(engine, custom_directory=runtime_dir, device=runtime_cfg.device)

        return self._start(engine, "uninstall", remove)

    def download_unlimited_ocr_model(self) -> bool:
        """Pre-download the configured Unlimited OCR model into the local runtime cache."""
        uocr_runtime_dir = str(self.settings.get("unlimited_ocr_runtime_directory", ""))
        uocr_device = str(self.settings.get("unlimited_ocr_device", "cuda"))
        model_id = str(self.settings.get("unlimited_ocr_model", "baidu/Unlimited-OCR-2")).strip()
        logger.info("Downloading Unlimited OCR model: model=%s", model_id)
        return self._start(
            UNLIMITED_OCR_ENGINE,
            "download",
            lambda cancel, progress: download_unlimited_ocr_model(
                model_id,
                cancel,
                progress,
                custom_directory=uocr_runtime_dir,
                device=uocr_device,
                report=progress,
            ),
        )

    def test_unlimited_ocr(self) -> bool:
        if self.busy or self._closed:
            return False
        config = self.unlimited_ocr_config()
        logger.info(
            "Testing Unlimited OCR connection: mode=%s model=%s endpoint=%s",
            config.mode,
            config.model,
            _safe_url_target(config.base_url) if config.mode == "server" else "local",
        )
        self.settings.set("unlimited_ocr_verified_config", "")

        def test(cancel: threading.Event, progress: Progress) -> str:
            progress("Testing Unlimited OCR connection…")
            return UnlimitedOCRBackend(config).test_connection(cancel)

        return self._start(UNLIMITED_OCR_ENGINE, "test", test)

    def test_vision(self, profile_name: str | None = None) -> bool:
        if self.busy or self._closed:
            return False
        self._testing_vision_profile = profile_name
        config = self.vision_config(profile_name)
        logger.info(
            "Testing Vision LLM connection: model=%s endpoint=%s",
            config.model or "<unset>",
            _safe_url_target(config.base_url),
        )
        self._set_vision_verified_fingerprint(profile_name, "")

        def test(cancel: threading.Event, progress: Progress) -> str:
            progress("Testing image input with a generated sample…")
            return VisionTranslator(config).test_connection(cancel)

        return self._start(VISION_ENGINE, "test", test)

    def _preprocess_for_engine(
        self,
        engine: str,
        image: Image,
        *,
        run_id: str | None = None,
        allow_contour_crop: bool = True,
    ) -> PreprocessedOCRImage:
        cfg = load_ocr_preprocessing_config(self.settings, engine)
        if not cfg.enabled:
            return PreprocessedOCRImage(image=image, scale=1.0, offset_x=0, offset_y=0, applied=False)
        if engine == "Tesseract":
            if not cfg.binarize and cfg.scale <= 1.01:
                return PreprocessedOCRImage(image=image, scale=1.0, offset_x=0, offset_y=0, applied=False)
            return preprocess_ocr_image(
                image,
                cfg,
                engine=engine,
                run_id=run_id,
                allow_contour_crop=False,
            )
        return preprocess_ocr_image(
            image,
            cfg,
            engine=engine,
            run_id=run_id,
            allow_contour_crop=allow_contour_crop,
        )

    def translate_image(
        self,
        image: Image,
        source: str,
        target: str,
        run_id: str,
        *,
        profile_name: str | None = None,
    ) -> bool:
        self._active_vision_profile = profile_name
        config = self.vision_config(profile_name)
        save_image = bool(self.settings.get("save_cropped_image", False))

        def translate(cancel: threading.Event, progress: Progress) -> ImageTranslation:
            started = time.perf_counter()
            model_name = _ocr_model_summary(VISION_ENGINE, vision_cfg=config)
            logger.info(
                "Running Vision LLM image translation: model=%s languages=%s->%s mode=standard image=%dx%d run_id=%s",
                model_name,
                source,
                target,
                image.width,
                image.height,
                run_id,
            )
            if save_image:
                from screen_translate.ui.screen_capture import save_cropped_image

                save_cropped_image(image, prefix="ocr_input", run_id=run_id, tag="ocr_input", source="vision")
            progress("Translating the screenshot with the vision model…")
            prep = self._preprocess_for_engine(VISION_ENGINE, image, run_id=run_id)
            result = VisionTranslator(config).translate(prep.image, source, target, cancel)
            logger.info(
                "Vision LLM image translation completed: model=%s languages=%s->%s mode=standard chars=%d elapsed=%.0fms run_id=%s",
                model_name,
                source,
                target,
                len(result),
                (time.perf_counter() - started) * 1000.0,
                run_id,
            )
            return ImageTranslation(result, source, target, config.model, run_id)

        return self._start(VISION_ENGINE, "translate_image", translate)

    def translate_image_blocks(
        self,
        image: Image,
        source: str,
        target: str,
        run_id: str,
        *,
        profile_name: str | None = None,
    ) -> bool:
        self._active_vision_profile = profile_name
        config = self.vision_config(profile_name)
        save_image = bool(self.settings.get("save_cropped_image", False))

        def translate(cancel: threading.Event, progress: Progress) -> VisionOverlayResult:
            started = time.perf_counter()
            model_name = _ocr_model_summary(VISION_ENGINE, vision_cfg=config)
            logger.info(
                "Running Vision LLM image translation: model=%s languages=%s->%s mode=lens image=%dx%d run_id=%s",
                model_name,
                source,
                target,
                image.width,
                image.height,
                run_id,
            )
            if save_image:
                from screen_translate.ui.screen_capture import save_cropped_image

                save_cropped_image(image, prefix="ocr_input", run_id=run_id, tag="ocr_input", source="vision-lens")
            progress("Translating regions in the screenshot with the vision model…")
            prep = self._preprocess_for_engine(VISION_ENGINE, image, run_id=run_id)
            raw_pairs = VisionTranslator(config).translate_blocks(prep.image, source, target, cancel)
            if prep.applied and raw_pairs:
                remapped = remap_ocr_blocks([blk for blk, _ in raw_pairs], prep, image.width, image.height)
                blocks = [(new_blk, tr) for new_blk, (_old, tr) in zip(remapped, raw_pairs, strict=True)]
            else:
                blocks = raw_pairs
            full_text = "\n".join(translated for _blk, translated in blocks).strip()
            logger.info(
                "Vision LLM image translation completed: model=%s languages=%s->%s mode=lens blocks=%d chars=%d elapsed=%.0fms run_id=%s",
                model_name,
                source,
                target,
                len(blocks),
                len(full_text),
                (time.perf_counter() - started) * 1000.0,
                run_id,
            )
            return VisionOverlayResult(blocks, full_text, source, target, config.model, run_id)

        return self._start(VISION_ENGINE, "translate_image_blocks", translate)

    def download(self, engine: str, language: str) -> bool:
        logger.info("Downloading OCR language pack/model: engine=%s language=%s", engine, language)
        if engine == "Tesseract":
            tessdata_dir = str(self.settings.get("tesseract_tessdata_dir", ""))
            return self._start(
                engine,
                "download",
                lambda cancel, progress: download_tessdata_language(
                    language, cancel, progress, tessdata_dir, report=progress
                ),
            )
        config = self.config(engine)
        return self._start(
            engine, "download", lambda cancel, progress: self._neural(config).prepare(
                language, cancel, progress, report=progress
            )
        )

    def download_all(self, engine: str) -> bool:
        logger.info("Downloading all OCR language packs/models: engine=%s", engine)
        if engine == "Tesseract":
            tessdata_dir = str(self.settings.get("tesseract_tessdata_dir", ""))
            return self._start(
                engine,
                "download_all",
                lambda cancel, progress: download_all_tessdata_languages(cancel, progress, tessdata_dir, report=progress),
            )
        config = self.config(engine)
        return self._start(
            engine, "download_all", lambda cancel, progress: self._neural(config).prepare_all(
                cancel, progress, report=progress
            )
        )

    def download_languages(self, engine: str, languages: list[str]) -> bool:
        """Download selected OCR language packs/models in one serial job."""
        config = self.config(engine) if engine in NEURAL_ENGINES else None
        if engine == "Tesseract":
            supported = set(available_tessdata_languages())
        elif config is not None:
            supported = set(config.supported_languages())
        else:
            raise ValueError(f"Selected language downloads are not supported for {engine}.")
        selected = list(dict.fromkeys(languages))
        if not selected or any(language not in supported for language in selected):
            raise ValueError("Select one or more supported languages to download.")
        logger.info(
            "Downloading selected OCR language packs/models: engine=%s count=%d languages=%s",
            engine,
            len(selected),
            ",".join(selected),
        )
        if engine == "Tesseract":
            tessdata_dir = str(self.settings.get("tesseract_tessdata_dir", ""))

            def prepare_tesseract(cancel: threading.Event, progress: Progress) -> None:
                total = len(selected)
                for index, language in enumerate(selected, start=1):
                    if cancel.is_set():
                        raise OCRError("OCR operation cancelled.")
                    progress(f"[{index}/{total}] Downloading Tesseract language pack '{language}'…")
                    download_tessdata_language(language, cancel, progress, tessdata_dir, report=progress)

            return self._start(engine, "download_selected", prepare_tesseract)
        assert config is not None

        def prepare_selected(cancel: threading.Event, progress: Progress) -> None:
            backend = self._neural(config)
            if engine == "PaddleOCR":
                rec_map = paddle_recognition_models(selected, paddle_model_spec(config.variant))
            else:
                rec_map = easyocr_recognition_models(selected, config.variant)
            # Deduplicate languages that share the same recognition model pack so we
            # download each checkpoint once and report accurate model counts.
            packs: list[tuple[str, str]] = []
            seen_models: set[str] = set()
            for language in selected:
                model_name = rec_map.get(language, language)
                if model_name in seen_models:
                    continue
                seen_models.add(model_name)
                packs.append((language, model_name))
            total = len(packs)
            failures: list[str] = []
            for index, (language, model_name) in enumerate(packs, start=1):
                if cancel.is_set():
                    raise OCRError("OCR operation cancelled.")
                if total > 1:
                    progress(DownloadProgress(f"Downloading model '{model_name}'…", index - 1, total, "models"))
                progress(f"[{index}/{total}] Downloading {engine} model '{model_name}'…")
                try:
                    backend.prepare(language, cancel, progress, report=progress if total == 1 else None)
                except Exception as exc:
                    if cancel.is_set():
                        raise OCRError("OCR operation cancelled.") from None
                    failures.append(f"{model_name}: {exc}")
                    progress(f"Failed to download '{model_name}': {exc}")
            if failures:
                raise OCRError(
                    f"Failed to download {len(failures)} of {total} {engine} model(s):\n"
                    + "\n".join(failures)
                )

        return self._start(engine, "download_selected", prepare_selected)

    def delete_models(self, engine: str) -> bool:
        logger.info("Deleting downloaded OCR models: engine=%s", engine)
        if engine == "Tesseract":
            tessdata_dir = str(self.settings.get("tesseract_tessdata_dir", ""))
            return self._start(engine, "delete", lambda _cancel, _progress: delete_app_tessdata(tessdata_dir))
        config = self.config(engine)
        return self._start(engine, "delete", lambda _cancel, _progress: self._neural(config).delete_models())

    def delete_language(self, engine: str, language: str) -> bool:
        """Delete one app-managed OCR language pack/model."""
        logger.info("Deleting OCR language pack/model: engine=%s language=%s", engine, language)
        if engine == "Tesseract":
            tessdata_dir = str(self.settings.get("tesseract_tessdata_dir", ""))
            return self._start(
                engine,
                "delete_language",
                lambda _cancel, _progress: delete_app_tessdata_language(language, tessdata_dir),
            )
        if engine not in NEURAL_ENGINES:
            raise ValueError(f"Per-language deletion is not supported for {engine}.")
        config = self.config(engine)
        if language not in profile_language_codes(engine, config.variant):
            raise ValueError(f"Unsupported {engine} language: {language}")
        return self._start(
            engine,
            "delete_language",
            lambda _cancel, _progress: self._neural(config).delete_language(language),
        )

    def cancel(self) -> None:
        self.cancel_event.set()

    def recognize(
        self,
        image: Image,
        selected: str,
        overrides: dict[str, str],
        run_id: str | None,
        *,
        ocr_engine: str | None = None,
    ) -> bool:
        engine = ocr_engine or str(self.settings.get("ocr_backend", "Tesseract"))
        base, _ = parse_ocr_model_entry(engine)
        psm5 = bool(self.settings.get("tesseract_psm5_vertical", True))
        options = self._tesseract_options()
        config = self.config(engine) if base in NEURAL_ENGINES else None
        save_image = bool(self.settings.get("save_cropped_image", False))

        def extract(cancel: threading.Event, progress: Progress) -> str:
            started = time.perf_counter()
            if save_image:
                from screen_translate.ui.screen_capture import save_cropped_image

                save_cropped_image(image, prefix="ocr_input", run_id=run_id, tag="ocr_input", source="ocr")
            if base == UNLIMITED_OCR_ENGINE:
                u_cfg = self.unlimited_ocr_config(engine)
                model_name = _ocr_model_summary(base, unlimited_cfg=u_cfg)
                logger.info(
                    "Running OCR: engine=%s model=%s device=%s mode=standard image=%dx%d run_id=%s",
                    engine,
                    model_name,
                    u_cfg.device if u_cfg.mode == "local" else "server",
                    image.width,
                    image.height,
                    run_id or "-",
                )
                logger.debug(
                    "Unlimited OCR config: mode=%s endpoint=%s crop_mode=%s max_tokens=%d",
                    u_cfg.mode,
                    _safe_url_target(u_cfg.base_url) if u_cfg.mode == "server" else "local",
                    u_cfg.crop_mode,
                    u_cfg.max_tokens,
                )
                progress("Recognizing text with Baidu Unlimited OCR…")
                prep = self._preprocess_for_engine(UNLIMITED_OCR_ENGINE, image, run_id=run_id)
                text = UnlimitedOCRBackend(u_cfg).recognize(prep.image, cancel)
                logger.info(
                    "OCR completed: engine=%s model=%s mode=standard chars=%d elapsed=%.0fms run_id=%s",
                    engine,
                    model_name,
                    len(text),
                    (time.perf_counter() - started) * 1000.0,
                    run_id or "-",
                )
                return text
            if config is not None:
                neural_language = self._resolve_capture_language(config, selected, overrides)
                model_name = _ocr_model_summary(base, config=config)
                logger.info(
                    "Running OCR: engine=%s model=%s device=%s language=%s (selected=%s) mode=standard image=%dx%d run_id=%s",
                    base,
                    model_name,
                    config.device,
                    neural_language,
                    selected,
                    image.width,
                    image.height,
                    run_id or "-",
                )
                logger.debug(
                    "%s options: cpu_threads=%d resize_large_images=%s max_image_size=%d confidence=%.2f orientation=%s",
                    base,
                    config.cpu_threads,
                    config.resize_large_images,
                    config.max_image_size,
                    config.confidence,
                    config.orientation,
                )
                progress(f"Recognizing text with {base}…")
                prep = self._preprocess_for_engine(base, image, run_id=run_id)
                text = self._neural(config).recognize(prep.image, neural_language, cancel)
                logger.info(
                    "OCR completed: engine=%s model=%s language=%s mode=standard chars=%d elapsed=%.0fms run_id=%s",
                    base,
                    model_name,
                    neural_language,
                    len(text),
                    (time.perf_counter() - started) * 1000.0,
                    run_id or "-",
                )
                return text
            if base != "Tesseract":
                raise OCRError(f"Unknown OCR engine: {engine}")
            if self._backend is not None:
                self._backend.close()
                self._backend = None
            backend = TesseractOCRBackend(**options)
            language = resolve_tesseract_language_code(selected, backend.detect_languages(), overrides)
            if language is None:
                raise OCRError(
                    f"Source language '{selected}' has no installed Tesseract language. Set an OCR Key Override."
                )
            logger.info(
                "Running OCR: engine=Tesseract model=tessdata language=%s (selected=%s) mode=standard image=%dx%d run_id=%s",
                language,
                selected,
                image.width,
                image.height,
                run_id or "-",
            )
            logger.debug(
                "Tesseract options: psm5_vertical=%s grayscale=%s contour=%s background=%s",
                psm5,
                options.get("grayscale"),
                options.get("use_cv2_contour"),
                options.get("background_mode"),
            )
            prep = self._preprocess_for_engine("Tesseract", image, run_id=run_id, allow_contour_crop=False)
            text = backend.extract_text_with_lang(prep.image, language, psm5_vertical=psm5, run_id=run_id)
            logger.info(
                "OCR completed: engine=Tesseract model=tessdata language=%s mode=standard chars=%d elapsed=%.0fms run_id=%s",
                language,
                len(text),
                (time.perf_counter() - started) * 1000.0,
                run_id or "-",
            )
            return text

        return self._start(base, "recognize", extract)

    def recognize_blocks(
        self,
        image: Image,
        selected: str,
        overrides: dict[str, str],
        run_id: str | None,
        *,
        ocr_engine: str | None = None,
    ) -> bool:
        engine = ocr_engine or str(self.settings.get("ocr_backend", "Tesseract"))
        base, _ = parse_ocr_model_entry(engine)
        psm5 = bool(self.settings.get("tesseract_psm5_vertical", True))
        options = self._tesseract_options()
        config = self.config(engine) if base in NEURAL_ENGINES else None
        save_image = bool(self.settings.get("save_cropped_image", False))
        block_grouping = str(self.settings.get("lens_block_grouping", "paragraph") or "paragraph")

        def extract(cancel: threading.Event, progress: Progress) -> list[OCRTextBlock]:
            started = time.perf_counter()
            if save_image:
                from screen_translate.ui.screen_capture import save_cropped_image

                save_cropped_image(image, prefix="ocr_input", run_id=run_id, tag="ocr_input", source="ocr-lens")
            if base == UNLIMITED_OCR_ENGINE:
                u_cfg = self.unlimited_ocr_config(engine)
                model_name = _ocr_model_summary(base, unlimited_cfg=u_cfg)
                logger.info(
                    "Running OCR: engine=%s model=%s device=%s mode=lens image=%dx%d run_id=%s",
                    engine,
                    model_name,
                    u_cfg.device if u_cfg.mode == "local" else "server",
                    image.width,
                    image.height,
                    run_id or "-",
                )
                logger.debug(
                    "Unlimited OCR config: mode=%s endpoint=%s crop_mode=%s max_tokens=%d",
                    u_cfg.mode,
                    _safe_url_target(u_cfg.base_url) if u_cfg.mode == "server" else "local",
                    u_cfg.crop_mode,
                    u_cfg.max_tokens,
                )
                progress("Recognizing regions with Baidu Unlimited OCR…")
                prep = self._preprocess_for_engine(UNLIMITED_OCR_ENGINE, image, run_id=run_id)
                _text, blocks = UnlimitedOCRBackend(u_cfg).recognize_with_blocks(prep.image, cancel)
                blocks = remap_ocr_blocks(blocks, prep, image.width, image.height)
                logger.info(
                    "OCR completed: engine=%s model=%s mode=lens blocks=%d elapsed=%.0fms run_id=%s",
                    engine,
                    model_name,
                    len(blocks),
                    (time.perf_counter() - started) * 1000.0,
                    run_id or "-",
                )
                return blocks
            if config is not None:
                neural_language = self._resolve_capture_language(config, selected, overrides)
                model_name = _ocr_model_summary(base, config=config)
                logger.info(
                    "Running OCR: engine=%s model=%s device=%s language=%s (selected=%s) mode=lens image=%dx%d run_id=%s",
                    base,
                    model_name,
                    config.device,
                    neural_language,
                    selected,
                    image.width,
                    image.height,
                    run_id or "-",
                )
                logger.debug(
                    "%s options: cpu_threads=%d resize_large_images=%s max_image_size=%d confidence=%.2f orientation=%s",
                    base,
                    config.cpu_threads,
                    config.resize_large_images,
                    config.max_image_size,
                    config.confidence,
                    config.orientation,
                )
                progress(f"Detecting text blocks with {base}…")
                prep = self._preprocess_for_engine(base, image, run_id=run_id)
                blocks = self._neural(config).recognize_blocks(
                    prep.image, neural_language, cancel, block_grouping=block_grouping
                )
                blocks = remap_ocr_blocks(blocks, prep, image.width, image.height)
                logger.info(
                    "OCR completed: engine=%s model=%s language=%s mode=lens blocks=%d elapsed=%.0fms run_id=%s",
                    base,
                    model_name,
                    neural_language,
                    len(blocks),
                    (time.perf_counter() - started) * 1000.0,
                    run_id or "-",
                )
                return blocks
            if base != "Tesseract":
                raise OCRError(f"Unknown OCR engine: {engine}")
            self.close_worker()
            backend = TesseractOCRBackend(**options)
            language = resolve_tesseract_language_code(selected, backend.detect_languages(), overrides)
            if language is None:
                raise OCRError(
                    f"Source language '{selected}' has no installed Tesseract language. Set an OCR Key Override."
                )
            logger.info(
                "Running OCR: engine=Tesseract model=tessdata language=%s (selected=%s) mode=lens image=%dx%d run_id=%s",
                language,
                selected,
                image.width,
                image.height,
                run_id or "-",
            )
            logger.debug(
                "Tesseract options: psm5_vertical=%s grayscale=%s contour=%s background=%s",
                psm5,
                options.get("grayscale"),
                options.get("use_cv2_contour"),
                options.get("background_mode"),
            )
            prep = self._preprocess_for_engine("Tesseract", image, run_id=run_id, allow_contour_crop=False)
            blocks = backend.extract_blocks_with_lang(
                prep.image,
                language,
                psm5_vertical=psm5,
                run_id=run_id,
                block_grouping=block_grouping,
            )
            blocks = remap_ocr_blocks(blocks, prep, image.width, image.height)
            logger.info(
                "OCR completed: engine=Tesseract model=tessdata language=%s mode=lens blocks=%d elapsed=%.0fms run_id=%s",
                language,
                len(blocks),
                (time.perf_counter() - started) * 1000.0,
                run_id or "-",
            )
            return blocks

        return self._start(base, "recognize_blocks", extract)

    def run_sync_ocr(
        self,
        image: Image,
        selected: str,
        overrides: dict[str, str],
        run_id: str | None,
        *,
        ocr_engine: str | None = None,
        lens: bool = False,
        cancel: threading.Event | None = None,
    ) -> tuple[str, list[OCRTextBlock]]:
        """Run OCR synchronously (intended to be called from a background QRunnable)."""
        engine = ocr_engine or str(self.settings.get("ocr_backend", "Tesseract"))
        base, _ = parse_ocr_model_entry(engine)
        cancel_ev = cancel if cancel is not None else threading.Event()
        started = time.perf_counter()
        mode_label = "sync-lens" if lens else "sync-standard"
        if base == UNLIMITED_OCR_ENGINE:
            u_cfg = self.unlimited_ocr_config(engine)
            model_name = _ocr_model_summary(base, unlimited_cfg=u_cfg)
            logger.info(
                "Running OCR: engine=%s model=%s device=%s mode=%s image=%dx%d run_id=%s",
                engine,
                model_name,
                u_cfg.device if u_cfg.mode == "local" else "server",
                mode_label,
                image.width,
                image.height,
                run_id or "-",
            )
            prep = self._preprocess_for_engine(UNLIMITED_OCR_ENGINE, image, run_id=run_id)
            text, blocks = UnlimitedOCRBackend(u_cfg).recognize_with_blocks(prep.image, cancel_ev)
            blocks = remap_ocr_blocks(blocks, prep, image.width, image.height)
            logger.info(
                "OCR completed: engine=%s model=%s mode=%s chars=%d blocks=%d elapsed=%.0fms run_id=%s",
                engine,
                model_name,
                mode_label,
                len(text),
                len(blocks),
                (time.perf_counter() - started) * 1000.0,
                run_id or "-",
            )
            return text, blocks
        if self.is_vision_engine(engine):
            target = str(self.settings.get("targetLang", "en"))
            vision_cfg = self.vision_config(engine)
            model_name = _ocr_model_summary(engine, vision_cfg=vision_cfg)
            logger.info(
                "Running Vision LLM image translation: model=%s languages=%s->%s mode=%s image=%dx%d run_id=%s",
                model_name,
                selected,
                target,
                mode_label,
                image.width,
                image.height,
                run_id or "-",
            )
            if lens:
                prep = self._preprocess_for_engine(VISION_ENGINE, image, run_id=run_id)
                pairs = VisionTranslator(vision_cfg).translate_blocks(prep.image, selected, target, cancel_ev)
                blocks = remap_ocr_blocks([blk for blk, _tr in pairs], prep, image.width, image.height)
                text = "\n".join(tr for _blk, tr in pairs if tr.strip()).strip()
                logger.info(
                    "Vision LLM image translation completed: model=%s languages=%s->%s mode=%s blocks=%d chars=%d elapsed=%.0fms run_id=%s",
                    model_name,
                    selected,
                    target,
                    mode_label,
                    len(blocks),
                    len(text),
                    (time.perf_counter() - started) * 1000.0,
                    run_id or "-",
                )
                return text, blocks
            prep = self._preprocess_for_engine(VISION_ENGINE, image, run_id=run_id)
            text = VisionTranslator(vision_cfg).translate(prep.image, selected, target, cancel_ev)
            cleaned_text = str(text or "").strip()
            logger.info(
                "Vision LLM image translation completed: model=%s languages=%s->%s mode=%s chars=%d elapsed=%.0fms run_id=%s",
                model_name,
                selected,
                target,
                mode_label,
                len(cleaned_text),
                (time.perf_counter() - started) * 1000.0,
                run_id or "-",
            )
            return cleaned_text, []

        if base in NEURAL_ENGINES:
            neural_cfg = self.config(engine)
            neural_language = self._resolve_capture_language(neural_cfg, selected, overrides)
            model_name = _ocr_model_summary(base, config=neural_cfg)
            logger.info(
                "Running OCR: engine=%s model=%s device=%s language=%s (selected=%s) mode=%s image=%dx%d run_id=%s",
                engine,
                model_name,
                neural_cfg.device,
                neural_language,
                selected,
                mode_label,
                image.width,
                image.height,
                run_id or "-",
            )
            if lens:
                block_grouping = str(self.settings.get("lens_block_grouping", "paragraph") or "paragraph")
                prep = self._preprocess_for_engine(base, image, run_id=run_id)
                blocks = self._neural(neural_cfg).recognize_blocks(
                    prep.image, neural_language, cancel_ev, block_grouping=block_grouping
                )
                blocks = remap_ocr_blocks(blocks, prep, image.width, image.height)
                text = "\n".join(b.text for b in blocks if b.text.strip()).strip()
                logger.info(
                    "OCR completed: engine=%s model=%s language=%s mode=%s blocks=%d chars=%d elapsed=%.0fms run_id=%s",
                    engine,
                    model_name,
                    neural_language,
                    mode_label,
                    len(blocks),
                    len(text),
                    (time.perf_counter() - started) * 1000.0,
                    run_id or "-",
                )
                return text, list(blocks)
            prep = self._preprocess_for_engine(base, image, run_id=run_id)
            text = self._neural(neural_cfg).recognize(prep.image, neural_language, cancel_ev)
            cleaned_text = str(text or "").strip()
            logger.info(
                "OCR completed: engine=%s model=%s language=%s mode=%s chars=%d elapsed=%.0fms run_id=%s",
                engine,
                model_name,
                neural_language,
                mode_label,
                len(cleaned_text),
                (time.perf_counter() - started) * 1000.0,
                run_id or "-",
            )
            return cleaned_text, []

        if engine != "Tesseract":
            raise OCRError(f"Unknown OCR engine: {engine}")
        psm5 = bool(self.settings.get("tesseract_psm5_vertical", True))
        backend = TesseractOCRBackend(**self._tesseract_options())
        language = resolve_tesseract_language_code(selected, backend.detect_languages(), overrides)
        if language is None:
            raise OCRError(
                f"Source language '{selected}' has no installed Tesseract language. Set an OCR Key Override."
            )
        logger.info(
            "Running OCR: engine=Tesseract model=tessdata language=%s (selected=%s) mode=%s image=%dx%d run_id=%s",
            language,
            selected,
            mode_label,
            image.width,
            image.height,
            run_id or "-",
        )
        if lens:
            block_grouping = str(self.settings.get("lens_block_grouping", "paragraph") or "paragraph")
            prep = self._preprocess_for_engine("Tesseract", image, run_id=run_id, allow_contour_crop=False)
            blocks = backend.extract_blocks_with_lang(
                prep.image,
                language,
                psm5_vertical=psm5,
                run_id=run_id,
                block_grouping=block_grouping,
            )
            blocks = remap_ocr_blocks(blocks, prep, image.width, image.height)
            text = "\n".join(b.text for b in blocks if b.text.strip()).strip()
            logger.info(
                "OCR completed: engine=Tesseract model=tessdata language=%s mode=%s blocks=%d chars=%d elapsed=%.0fms run_id=%s",
                language,
                mode_label,
                len(blocks),
                len(text),
                (time.perf_counter() - started) * 1000.0,
                run_id or "-",
            )
            return text, list(blocks)
        prep = self._preprocess_for_engine("Tesseract", image, run_id=run_id, allow_contour_crop=False)
        text = backend.extract_text_with_lang(prep.image, language, psm5_vertical=psm5, run_id=run_id)
        cleaned_text = str(text or "").strip()
        logger.info(
            "OCR completed: engine=Tesseract model=tessdata language=%s mode=%s chars=%d elapsed=%.0fms run_id=%s",
            language,
            mode_label,
            len(cleaned_text),
            (time.perf_counter() - started) * 1000.0,
            run_id or "-",
        )
        return cleaned_text, []

    def recognize_blocks_sync(
        self,
        image: Image,
        selected: str,
        *,
        ocr_engine: str | None = None,
        overrides: dict[str, str] | None = None,
        cancel: threading.Event | None = None,
    ) -> list[OCRTextBlock]:
        """Run block-level OCR synchronously from a worker thread."""
        _text, blocks = self.run_sync_ocr(
            image,
            selected,
            overrides or {},
            None,
            ocr_engine=ocr_engine,
            lens=True,
            cancel=cancel,
        )
        return list(blocks)

    def tesseract_searchable_pdf_page(
        self,
        image: Image,
        selected: str,
        *,
        overrides: dict[str, str] | None = None,
    ) -> bytes | None:
        """Return native Tesseract searchable-PDF bytes for *image*, or ``None`` if unavailable."""
        backend = TesseractOCRBackend(**self._tesseract_options())
        language = resolve_tesseract_language_code(selected, backend.detect_languages(), overrides or {})
        if language is None:
            return None
        psm5 = bool(self.settings.get("tesseract_psm5_vertical", True))
        return backend.extract_searchable_pdf_with_lang(image, language, psm5_vertical=psm5)

    def shutdown(self) -> None:
        self._closed = True
        self._warmup_cancel.set()
        self.cancel()
        for job in list(self._jobs.values()):
            job.cancel.set()

        # Do not wait for subprocess teardown on the GUI thread.
        def release() -> None:
            self.pool.waitForDone()
            if self._backend is not None:
                self._backend.close()
            close_unlimited_ocr_worker()

        threading.Thread(target=release, daemon=True).start()
