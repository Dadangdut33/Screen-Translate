"""Central application controller - coordinates all windows and workers."""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

import pyperclip
from PyQt6.QtCore import (
    QObject,
    QProcess,
    QProcessEnvironment,
    QRect,
    QRunnable,
    QThreadPool,
    QTimer,
    pyqtSignal,
    pyqtSlot,
)
from PyQt6.QtWidgets import QApplication, QMessageBox

from screen_translate.config.llm_profiles import (
    normalize_argos_profiles,
    normalize_deepl_profiles,
    normalize_libre_profiles,
    normalize_openai_compatible_profiles,
    normalize_openrouter_profiles,
    unique_profile_name,
)
from screen_translate.config.settings import SettingsManager
from screen_translate.core.history import append_history
from screen_translate.core.ocr.base import OCRTextBlock
from screen_translate.core.ocr.catalog import (
    NEURAL_ENGINES,
    OCR_ENGINES,
    UNLIMITED_OCR_ENGINE,
    VISION_ENGINE,
    parse_ocr_model_entry,
    parse_ocr_model_selection,
    resolve_neural_language,
    resolve_ocr_variant_id,
)
from screen_translate.core.ocr.language_compat import (
    resolve_tesseract_language_code,
)
from screen_translate.core.ocr.vision import ImageTranslation, VisionOverlayResult
from screen_translate.core.ocr_images import (
    link_history_to_ocr_run,
    list_ocr_images_for_run,
    new_ocr_run_id,
)
from screen_translate.core.sound import play_action_sound
from screen_translate.core.translation.argos_backend import (
    argos_package_dir_from_setting,
    load_argos_backend,
)
from screen_translate.core.translation.base import TranslationBackend, TranslationError
from screen_translate.core.translation.deepl_official_backend import (
    DeepLPooledBackend,
    load_deepl_official_backend,
)
from screen_translate.core.translation.libretranslate_backend import (
    LibreTranslateBackend,
    load_libretranslate_backend,
)
from screen_translate.core.translation.libretranslate_local import (
    inspect_local_libretranslate,
    local_libretranslate_dir_from_setting,
    local_libretranslate_server_command,
)
from screen_translate.core.translation.openai_compatible_backend import (
    DEFAULT_BASE_URL,
    DEFAULT_SYSTEM_PROMPT,
    OpenAICompatibleBackend,
    OpenAICompatibleConfig,
)
from screen_translate.core.translation.openrouter_backend import (
    load_openrouter_backend,
)
from screen_translate.core.translation.proxy import (
    PROXY_TARGET_TRANSLATION_DEEPL,
    PROXY_TARGET_TRANSLATION_LIBRE,
    PROXY_TARGET_TRANSLATION_OPENAI_COMPATIBLE,
    PROXY_TARGET_TRANSLATION_OPENROUTER,
    PROXY_TARGET_TRANSLATION_TRANSLATORS,
    resolve_proxy_for_target,
    resolve_proxy_spec_for_target,
)
from screen_translate.core.translation.translators_backend import (
    get_all_translators_backends,
)
from screen_translate.ui.ocr_controller import OCRController
from screen_translate.ui.screen_capture import (
    CaptureCancelledError,
    capture_filename,
    capture_interactive_region_image,
    captured_dir,
    preferred_interactive_snip_backend,
    save_cropped_image,
)
from screen_translate.ui.tts_controller import TTSController

if TYPE_CHECKING:
    from screen_translate.ui.overlays.capture_region_overlay import (
        CaptureRegionOverlay,
    )
    from screen_translate.ui.overlays.snip_overlay import SnipOverlay
    from screen_translate.ui.pages.about_page import AboutPage
    from screen_translate.ui.pages.history_page import HistoryPage
    from screen_translate.ui.pages.log_page import LogPage
    from screen_translate.ui.pages.main_window import MainWindow
    from screen_translate.ui.pages.ocr_images_page import OCRImagesPage
    from screen_translate.ui.pages.settings_page import SettingsPage
    from screen_translate.ui.windows.capture_window import CaptureWindow
    from screen_translate.ui.windows.dictionary_popup import DictionaryPopup
    from screen_translate.ui.windows.floating_text_window import FloatingTextWindow
    from screen_translate.ui.windows.lens_overlay import (
        LensLoadingOverlay,
        LensOverlayWindow,
    )
    from screen_translate.ui.windows.mask_window import MaskWindow
    from screen_translate.ui.windows.quick_translate_popup import QuickTranslatePopup

logger = logging.getLogger(__name__)


def _describe_translation_backend(backend: TranslationBackend) -> str:
    """Return a concise non-sensitive description of *backend* for logs."""
    cfg = getattr(backend, "_config", None)
    if cfg is not None:
        model = str(getattr(cfg, "model", "") or "").strip()
        if model:
            return f"{backend.name} (model={model})"
        if hasattr(cfg, "use_local"):
            mode = "local" if bool(getattr(cfg, "use_local", False)) else "remote"
            return f"{backend.name} ({mode})"
    return backend.name


@dataclass(slots=True)
class _TranslationRequest:
    """Validated translation request."""

    backend: TranslationBackend
    text: str
    source_lang: str
    target_lang: str


@dataclass(slots=True)
class _SnipCaptureOptions:
    """Settings that affect native snip capture behavior."""

    keep_full_image: bool
    save_cropped_image: bool


# ---------------------------------------------------------------------------
# Worker signals (QObject wrapper so QRunnable can emit signals)
# ---------------------------------------------------------------------------


class _WorkerSignals(QObject):
    """Signals emitted by background workers."""

    finished: pyqtSignal = pyqtSignal(str)
    error: pyqtSignal = pyqtSignal(str)


class _BackendDiscoverySignals(QObject):
    """Signals emitted by the background backend discovery worker."""

    finished: pyqtSignal = pyqtSignal(object)
    error: pyqtSignal = pyqtSignal(str)


class _LensTranslationSignals(QObject):
    """Signals emitted when Lens block translation finishes."""

    finished: pyqtSignal = pyqtSignal(object)
    error: pyqtSignal = pyqtSignal(str)


class _LensBlockTranslationWorker(QRunnable):
    """Translate detected OCR text blocks off the UI thread."""

    def __init__(
        self,
        backend: TranslationBackend,
        blocks: list[OCRTextBlock],
        source_lang: str,
        target_lang: str,
    ) -> None:
        super().__init__()
        self.backend = backend
        self.blocks = blocks
        self.source_lang = source_lang
        self.target_lang = target_lang
        self.signals = _LensTranslationSignals()
        self.setAutoDelete(True)

    @pyqtSlot()
    def run(self) -> None:
        desc = _describe_translation_backend(self.backend)
        total_chars = sum(len(b.text) for b in self.blocks)
        started = time.perf_counter()
        logger.info(
            "Translating Lens blocks: backend=%s languages=%s->%s blocks=%d chars=%d",
            desc,
            self.source_lang,
            self.target_lang,
            len(self.blocks),
            total_chars,
        )
        try:
            translations = translate_blocks_with_backend(
                self.backend, self.blocks, self.source_lang, self.target_lang
            )
            out_chars = sum(len(t) for t in translations)
            logger.info(
                "Lens block translation completed: backend=%s languages=%s->%s blocks=%d output_chars=%d elapsed=%.0fms",
                desc,
                self.source_lang,
                self.target_lang,
                len(translations),
                out_chars,
                (time.perf_counter() - started) * 1000.0,
            )
            self.signals.finished.emit(translations)
        except Exception as exc:
            self.signals.error.emit(str(exc))


def translate_blocks_with_backend(
    backend: TranslationBackend,
    blocks: list[OCRTextBlock],
    source_lang: str,
    target_lang: str,
) -> list[str]:
    """Translate *blocks* in one batched request when delimiter alignment holds, else per-block."""
    if not blocks:
        return []

    def translate(text: str) -> str:
        return str(backend.translate(text, source_lang, target_lang)).strip()

    if len(blocks) == 1:
        return [translate(blocks[0].text)]

    marker = "[[ST_BLK]]"
    joined = f"\n{marker}\n".join(b.text for b in blocks)
    try:
        batched = translate(joined)
        parts = [part.strip() for part in batched.split(marker)]
        if len(parts) == len(blocks) and all(parts):
            logger.debug("Lens blocks translated in 1 batched request (blocks=%d)", len(blocks))
            return parts
        logger.debug(
            "Lens batched delimiter count mismatch (%d vs %d); falling back to per-block translation",
            len(parts),
            len(blocks),
        )
    except Exception as exc:
        logger.debug("Lens batched translation failed (%s); falling back to per-block translation", exc)

    return [translate(b.text) for b in blocks]


class _TranslationWorker(QRunnable):
    """Runs translation in a thread-pool thread and emits the result."""

    def __init__(
        self,
        backend: TranslationBackend,
        text: str,
        source_lang: str,
        target_lang: str,
    ) -> None:
        """Initialise the worker.

        Args:
            backend: TranslationBackend instance.
            text: Text to translate.
            source_lang: Source language display name.
            target_lang: Target language display name.
        """
        super().__init__()
        self.backend = backend
        self.text = text
        self.source_lang = source_lang
        self.target_lang = target_lang
        self.signals = _WorkerSignals()
        self.setAutoDelete(True)

    @pyqtSlot()
    def run(self) -> None:
        """Execute translation and emit result or error signal."""
        desc = _describe_translation_backend(self.backend)
        started = time.perf_counter()
        logger.info(
            "Translating text: backend=%s languages=%s->%s chars=%d",
            desc,
            self.source_lang,
            self.target_lang,
            len(self.text),
        )
        try:
            result = self.backend.translate(self.text, self.source_lang, self.target_lang)
            logger.info(
                "Translation completed: backend=%s languages=%s->%s input_chars=%d output_chars=%d elapsed=%.0fms",
                desc,
                self.source_lang,
                self.target_lang,
                len(self.text),
                len(result),
                (time.perf_counter() - started) * 1000.0,
            )
            self.signals.finished.emit(result)
        except (TranslationError, Exception) as exc:
            self.signals.error.emit(str(exc))


class _BackendDiscoveryWorker(QRunnable):
    """Discover translation backends off the UI thread."""

    def __init__(
        self,
        settings_snapshot: dict[str, object],
        cached_translators_key: tuple[object, ...] | None = None,
        cached_translators: list[TranslationBackend] | None = None,
    ) -> None:
        super().__init__()
        self.settings_snapshot = settings_snapshot
        self.cached_translators_key = cached_translators_key
        self.cached_translators = cached_translators
        self.signals = _BackendDiscoverySignals()
        self.setAutoDelete(True)

    @pyqtSlot()
    def run(self) -> None:
        """Discover translation backends and emit them back to the UI thread."""
        try:
            backends = AppController.discover_translation_backends_from_snapshot(
                self.settings_snapshot,
                cached_translators_key=self.cached_translators_key,
                cached_translators=self.cached_translators,
            )
            self.signals.finished.emit(backends)
        except Exception as exc:
            self.signals.error.emit(str(exc))


# ---------------------------------------------------------------------------
# AppController
# ---------------------------------------------------------------------------


class AppController(QObject):
    """Central coordinator that owns all windows and manages workers.

    The controller holds references to every window and exposes Qt signals
    so that components can communicate without tight coupling.
    """

    # OCR pipeline
    ocr_started: pyqtSignal = pyqtSignal()
    ocr_completed: pyqtSignal = pyqtSignal(str)  # recognised text
    ocr_failed: pyqtSignal = pyqtSignal(str)  # error message

    # Translation pipeline
    translation_started: pyqtSignal = pyqtSignal()
    translation_completed: pyqtSignal = pyqtSignal(str)  # translated text
    translation_failed: pyqtSignal = pyqtSignal(str)  # error message
    lens_completed: pyqtSignal = pyqtSignal(str, str)  # (original_text, translated_text)

    # Generic status
    status_busy: pyqtSignal = pyqtSignal()
    status_idle: pyqtSignal = pyqtSignal()
    ocr_unavailable_notified: pyqtSignal = pyqtSignal(str, str)  # (title, reason)
    translation_backends_loading: pyqtSignal = pyqtSignal(bool)
    translation_backends_reloaded: pyqtSignal = pyqtSignal()
    capture_presets_changed: pyqtSignal = pyqtSignal()
    capture_toolbar_changed: pyqtSignal = pyqtSignal()

    def __init__(
        self, settings: SettingsManager, parent: QObject | None = None
    ) -> None:
        """Create the controller.

        Args:
            settings: Application settings store.
            parent: Optional Qt parent.
        """
        super().__init__(parent)
        self.settings = settings
        self._pool = QThreadPool.globalInstance()

        # Window references (populated by the UI layer)
        self.main_window: MainWindow | None = None
        self.capture_window: CaptureWindow | None = None
        self.capture_region_overlays: list[CaptureRegionOverlay] = []
        self.snip_overlays: list[SnipOverlay] = []
        self.query_window: FloatingTextWindow | None = None
        self.result_window: FloatingTextWindow | None = None
        self.mask_window: MaskWindow | None = None
        self.quick_translate_popup: QuickTranslatePopup | None = None
        self.dictionary_popup: DictionaryPopup | None = None
        self._selection_grabber: Any = None
        self._pending_grab_delay_ms: int = 0
        self.history_window: HistoryPage | None = None
        self.log_window: LogPage | None = None
        self.ocr_images_page: OCRImagesPage | None = None
        self.settings_page: SettingsPage | None = None
        self.about_page: AboutPage | None = None

        self.ocr = OCRController(settings, self)
        self.ocr.warmup_language = self._warmup_language
        self.tts = TTSController(settings, self)
        self.ocr.recognized.connect(self._on_ocr_done)
        self.ocr.blocks_recognized.connect(self._on_lens_blocks_recognized)
        self.ocr.image_translated.connect(self._on_image_translated)
        self.ocr.lens_image_translated.connect(self._on_lens_vision_translated)
        self.ocr.image_translation_failed.connect(self._report_ocr_error)
        self.ocr.recognition_failed.connect(self._on_ocr_error)
        self.ocr.changed.connect(self._on_ocr_settings_changed)
        self.ocr.busy_changed.connect(self._on_ocr_busy_changed)
        QTimer.singleShot(0, self.ocr.refresh_all)
        self._capture_region_rect: QRect | None = self._load_capture_region_rect()
        self._pending_history_query: str = ""
        self._pending_ocr_run_id: str = ""
        self._pending_ocr_translate: bool = True
        self._last_ocr_will_translate: bool = False
        self._pending_ocr_grab_result: bool = False
        self._pending_ocr_mode: str = "translate"
        self._active_task_context: dict[str, Any] | None = None
        self._task_hid_main_window: bool = False
        self._last_translated_text: str = ""
        self._pending_lens_image: Any = None
        self._pending_lens_rect: QRect | None = None
        self._pending_lens_blocks: list[OCRTextBlock] = []
        self._pending_lens_in_capture_window: bool = False
        self._last_captured_image: Any = None
        self._recent_captures: list[tuple[str, Any]] = []
        self._capture_window_was_visible_before_region: bool = False
        self._capture_region_selecting: bool = False
        self._capture_region_updated: bool = False
        self._last_live_ocr_text: str = ""
        self._last_unavail_notice: tuple[str, float] = ("", 0.0)
        self._active_custom_runners: list[Any] = []
        self._lens_overlays: list[LensOverlayWindow] = []
        self._capture_loading_source: str | None = None
        self._loading_overlay: LensLoadingOverlay | None = None
        self._snip_hidden_capture_window: bool = False
        self._snip_hidden_main_window: bool = False
        self._snip_hidden_query_window: bool = False
        self._snip_hidden_result_window: bool = False
        self._snip_launch_token: int = 0
        self.snip_language_preferences: dict[str, dict[str, str]] = {}
        self._snip_hidden_lens_overlays: list[LensOverlayWindow] = []
        self._libre_server_process: QProcess | None = None
        self._libre_server_port: str = ""
        self._libre_server_started_at: float = 0.0
        self._libre_server_last_used_at: float = 0.0

        # Translation backends
        self._backends: dict[str, TranslationBackend] = {}
        self._active_backend_name: str = settings.get("engine", "translators-google")
        self._backend_load_in_progress = False
        self._backend_reload_pending = False
        self._translators_cache_key: tuple[object, ...] | None = None
        self._translators_cache: list[TranslationBackend] = []
        self._pending_translators_key: tuple[object, ...] | None = None
        self._translation_warmup_key: tuple[str, int, str, str] | None = None
        self._backend_reload_timer = QTimer(self)
        self._backend_reload_timer.setSingleShot(True)
        self._backend_reload_timer.setInterval(450)
        self._backend_reload_timer.timeout.connect(self._execute_reload_translation_backends)

        self._last_auto_switch_sig: tuple[int, str, str] | None = None
        self._preset_watch_timer = QTimer(self)
        self._preset_watch_timer.setInterval(900)
        self._preset_watch_timer.timeout.connect(self._on_preset_watch_tick)
        self.capture_presets_changed.connect(self.sync_preset_auto_switch)
        QTimer.singleShot(400, self.sync_preset_auto_switch)

        from screen_translate.core.performance import PerformanceManager

        self.performance = PerformanceManager(self, parent=self)

    # ------------------------------------------------------------------
    # Backend management
    # ------------------------------------------------------------------

    def _load_backends(self) -> None:
        """Load all available translation backends (skips missing ones)."""
        backends = self._discover_translation_backends()
        self._backends = {b.name: b for b in backends}
        logger.info("Loaded translation backends: %s", list(self._backends))

    def _discover_translation_backends(self) -> list[TranslationBackend]:
        """Discover all configured translation backends."""
        return self.discover_translation_backends_from_snapshot(
            self._translation_backend_settings_snapshot()
        )

    @staticmethod
    def _translators_options_from_snapshot(
        snapshot: dict[str, object],
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        global_opts: dict[str, Any] = {
            "http_client": str(snapshot.get("translators_http_client", "") or "").strip(),
            "timeout": snapshot.get("translators_timeout", 0.0),
            "sleep_seconds": snapshot.get("translators_sleep_seconds", 0.0),
            "if_use_preacceleration": bool(snapshot.get("translators_if_use_preacceleration", False)),
            "if_ignore_limit_of_length": bool(snapshot.get("translators_if_ignore_limit_of_length", False)),
            "limit_of_length": snapshot.get("translators_limit_of_length", 20000),
            "update_session_after_freq": snapshot.get("translators_update_session_after_freq", 1000),
            "update_session_after_seconds": snapshot.get("translators_update_session_after_seconds", 1500),
        }
        raw_prov = snapshot.get("translators_provider_options", {})
        provider_opts = dict(raw_prov) if isinstance(raw_prov, dict) else {}
        return global_opts, provider_opts

    @staticmethod
    def _translators_key_from_snapshot(snapshot: dict[str, object]) -> tuple[object, ...]:
        class _SnapshotSettings:
            def __init__(self, values: dict[str, object]) -> None:
                self._values = values

            def get(self, key: str, default: object = None) -> object:
                return self._values.get(key, default)

        global_opts, provider_opts = AppController._translators_options_from_snapshot(snapshot)
        return (
            resolve_proxy_spec_for_target(
                _SnapshotSettings(snapshot),
                PROXY_TARGET_TRANSLATION_TRANSLATORS,
            ),
            str(snapshot.get("translators_region", "")),
            json.dumps(global_opts, sort_keys=True, default=str),
            json.dumps(provider_opts, sort_keys=True, default=str),
        )

    @staticmethod
    def discover_translation_backends_from_snapshot(
        snapshot: dict[str, object],
        *,
        cached_translators_key: tuple[object, ...] | None = None,
        cached_translators: list[TranslationBackend] | None = None,
    ) -> list[TranslationBackend]:
        """Discover translation backends from a plain settings snapshot."""
        class _SettingsProxy:
            def __init__(self, values: dict[str, object]) -> None:
                self._values = values

            def get(self, key: str, default: object = None) -> object:
                return self._values.get(key, default)

        settings = _SettingsProxy(snapshot)
        translators_proxies, _ = resolve_proxy_for_target(
            settings, PROXY_TARGET_TRANSLATION_TRANSLATORS
        )
        libre_proxies, _ = resolve_proxy_for_target(
            settings, PROXY_TARGET_TRANSLATION_LIBRE
        )
        openrouter_proxies, _ = resolve_proxy_for_target(
            settings, PROXY_TARGET_TRANSLATION_OPENROUTER
        )
        openai_proxies, openai_no_proxy = resolve_proxy_for_target(
            settings, PROXY_TARGET_TRANSLATION_OPENAI_COMPATIBLE
        )
        deepl_proxies, deepl_no_proxy = resolve_proxy_for_target(
            settings, PROXY_TARGET_TRANSLATION_DEEPL
        )
        key = AppController._translators_key_from_snapshot(snapshot)
        if cached_translators and cached_translators_key == key:
            backends: list[TranslationBackend] = list(cached_translators)
        else:
            global_opts, provider_opts = AppController._translators_options_from_snapshot(snapshot)
            try:
                backends = get_all_translators_backends(
                    proxies=translators_proxies,
                    global_options=global_opts,
                    provider_options=provider_opts,
                )
            except TypeError:
                backends = get_all_translators_backends(proxies=translators_proxies)

        used_names = {b.name for b in backends}

        argos_profiles = normalize_argos_profiles(settings.get("argos_profiles", []))
        if argos_profiles:
            for profile in argos_profiles:
                profile_name = unique_profile_name(
                    str(profile.get("name", "Argos Translate")),
                    [{"name": n} for n in used_names],
                )
                argos = load_argos_backend(
                    package_dir=str(profile.get("package_dir", "")),
                    custom_directory=str(profile.get("runtime_directory", "")),
                    name=profile_name,
                )
                if argos:
                    backends.append(argos)
                    used_names.add(profile_name)
        else:
            argos = load_argos_backend(
                package_dir=str(settings.get("argos_package_dir", "")),
                custom_directory=str(settings.get("argos_runtime_directory", "")),
            )
            if argos:
                backends.append(argos)
                used_names.add(argos.name)

        libre_profiles = normalize_libre_profiles(settings.get("libre_profiles", []))
        if libre_profiles:
            for profile in libre_profiles:
                profile_name = unique_profile_name(
                    str(profile.get("name", "LibreTranslate")),
                    [{"name": n} for n in used_names],
                )
                used_names.add(profile_name)
                backends.append(
                    load_libretranslate_backend(
                        name=profile_name,
                        use_local=bool(profile.get("use_local", False)),
                        local_port=str(profile.get("local_port", "5000")),
                        host=str(profile.get("host", "translate.argosopentech.com")),
                        port=str(profile.get("port", "")),
                        use_https=bool(profile.get("use_https", True)),
                        api_key=str(profile.get("api_key", "")),
                        proxies=libre_proxies,
                    )
                )
        else:
            libre = load_libretranslate_backend(
                use_local=bool(settings.get("libre_use_local", False)),
                local_port=str(settings.get("libre_local_port", "5000")),
                host=str(settings.get("libre_host", "translate.argosopentech.com")),
                port=str(settings.get("libre_port", "")),
                use_https=bool(settings.get("libre_https", True)),
                api_key=str(settings.get("libre_api_key", "")),
                proxies=libre_proxies,
            )
            backends.append(libre)
            used_names.add(libre.name)

        timeout_raw = settings.get("openrouter_timeout", 60)
        timeout_val = (
            float(timeout_raw) if isinstance(timeout_raw, int | float | str) else 60.0
        )
        raw_custom_languages = settings.get("openrouter_custom_languages", {})
        custom_languages_val = (
            raw_custom_languages
            if isinstance(raw_custom_languages, dict | list | str)
            else {}
        )
        or_profiles = normalize_openrouter_profiles(settings.get("openrouter_profiles", []))
        if or_profiles:
            for profile in or_profiles:
                profile_name = unique_profile_name(
                    str(profile.get("name", "OpenRouter")),
                    [{"name": n} for n in used_names],
                )
                used_names.add(profile_name)
                backends.append(
                    load_openrouter_backend(
                        name=profile_name,
                        api_key=str(profile.get("api_key", "")),
                        base_url=str(profile.get("base_url", "https://openrouter.ai/api/v1")),
                        model=str(profile.get("model", "openrouter/free")),
                        timeout=float(profile.get("timeout", 60)),
                        debug_logging=bool(profile.get("debug_logging", False)),
                        system_prompt_template=str(profile.get("system_prompt_template", "")),
                        user_prompt_template=str(profile.get("user_prompt_template", "{{text}}")),
                        custom_languages=custom_languages_val,
                        proxies=openrouter_proxies,
                    )
                )
        else:
            openrouter_backend = load_openrouter_backend(
                api_key=str(settings.get("openrouter_api_key", "")),
                base_url=str(settings.get("openrouter_base_url", "https://openrouter.ai/api/v1")),
                model=str(settings.get("openrouter_model", "openrouter/free")),
                timeout=timeout_val,
                debug_logging=bool(settings.get("openrouter_debug_logging", False)),
                system_prompt_template=str(
                    settings.get("openrouter_system_prompt_template", "")
                ),
                user_prompt_template=str(settings.get("openrouter_user_prompt_template", "{{text}}")),
                custom_languages=custom_languages_val,
                proxies=openrouter_proxies,
            )
            backends.append(openrouter_backend)
            used_names.add(openrouter_backend.name)

        oai_profiles = normalize_openai_compatible_profiles(
            settings.get("openai_compatible_profiles", [])
        )
        if oai_profiles:
            for profile in oai_profiles:
                profile_name = unique_profile_name(
                    str(profile.get("name", "OpenAI-compatible")),
                    [{"name": n} for n in used_names],
                )
                used_names.add(profile_name)
                backends.append(
                    OpenAICompatibleBackend(
                        OpenAICompatibleConfig(
                            name=profile_name,
                            base_url=str(profile.get("base_url", DEFAULT_BASE_URL)),
                            api_key=str(profile.get("api_key", "")),
                            model=str(profile.get("model", "")),
                            timeout=str(profile.get("timeout", 60)),
                            system_prompt_template=str(
                                profile.get("system_prompt_template", DEFAULT_SYSTEM_PROMPT)
                            ),
                            user_prompt_template=str(profile.get("user_prompt_template", "{{text}}")),
                            proxies=openai_proxies,
                            no_proxy=openai_no_proxy,
                        )
                    )
                )
        else:
            openai_compatible_backend = OpenAICompatibleBackend(OpenAICompatibleConfig(
                base_url=str(settings.get("openai_compatible_base_url", DEFAULT_BASE_URL)),
                api_key=str(settings.get("openai_compatible_api_key", "")),
                model=str(settings.get("openai_compatible_model", "")),
                timeout=str(settings.get("openai_compatible_timeout", 60)),
                system_prompt_template=str(settings.get("openai_compatible_system_prompt_template", DEFAULT_SYSTEM_PROMPT)),
                user_prompt_template=str(settings.get("openai_compatible_user_prompt_template", "{{text}}")),
                proxies=openai_proxies,
                no_proxy=openai_no_proxy,
            ))
            backends.append(openai_compatible_backend)

        deepl_profiles = normalize_deepl_profiles(settings.get("deepl_profiles", []))
        deepl_mode = str(settings.get("deepl_account_mode", "single")).strip().lower()
        deepl_auto_switch = bool(settings.get("deepl_auto_switch_quota", True))
        if deepl_profiles:
            enabled_accounts: list[tuple[str, str]] = [
                (str(p.get("name", "DeepL")), str(p.get("api_key", "")).strip())
                for p in deepl_profiles
                if bool(p.get("enabled", True)) and str(p.get("api_key", "")).strip()
            ]
            if deepl_mode in {"chain", "random"} and enabled_accounts:
                try:
                    pooled = DeepLPooledBackend(
                        enabled_accounts,
                        mode=deepl_mode,
                        auto_switch_quota=deepl_auto_switch,
                        proxies=deepl_proxies,
                        no_proxy=deepl_no_proxy,
                    )
                    backends.append(pooled)
                    used_names.add(pooled.name)
                except TranslationError as exc:
                    logger.debug("DeepL pooled backend not loaded: %s", exc)
            for profile in deepl_profiles:
                profile_name = unique_profile_name(
                    str(profile.get("name", "DeepL (official)")),
                    [{"name": n} for n in used_names],
                )
                p_key = str(profile.get("api_key", "")).strip()
                fallbacks = (
                    [(n, k) for n, k in enabled_accounts if k != p_key]
                    if (deepl_auto_switch and bool(profile.get("enabled", True)))
                    else None
                )
                deepl_official = load_deepl_official_backend(
                    api_key=p_key,
                    proxies=deepl_proxies,
                    no_proxy=deepl_no_proxy,
                    name=profile_name,
                    fallback_accounts=fallbacks,
                    auto_switch_quota=deepl_auto_switch,
                )
                if deepl_official:
                    backends.append(deepl_official)
                    used_names.add(profile_name)
        else:
            deepl_key = str(settings.get("deepl_api_key", ""))
            deepl_official = load_deepl_official_backend(
                api_key=deepl_key,
                proxies=deepl_proxies,
                no_proxy=deepl_no_proxy,
            )
            if deepl_official:
                backends.append(deepl_official)

        return backends

    def _translation_backend_settings_snapshot(self) -> dict[str, object]:
        """Capture backend-related settings for worker-thread discovery."""
        keys = [
            "translation_proxy_enabled",
            "translation_proxy_http",
            "translation_proxy_https",
            "translation_proxy_no_proxy",
            "proxy_collections",
            "proxy_assignments",
            "argos_package_dir",
            "argos_runtime_directory",
            "argos_profiles",
            "libre_use_local",
            "libre_local_port",
            "libre_host",
            "libre_port",
            "libre_https",
            "libre_api_key",
            "libre_profiles",
            "deepl_api_key",
            "deepl_profiles",
            "deepl_account_mode",
            "deepl_auto_switch_quota",
            "openrouter_api_key",
            "openrouter_base_url",
            "openrouter_model",
            "openrouter_timeout",
            "openrouter_debug_logging",
            "openrouter_system_prompt_template",
            "openrouter_user_prompt_template",
            "openrouter_custom_languages",
            "openrouter_profiles",
            "openai_compatible_base_url",
            "openai_compatible_api_key",
            "openai_compatible_model",
            "openai_compatible_timeout",
            "openai_compatible_system_prompt_template",
            "openai_compatible_user_prompt_template",
            "openai_compatible_profiles",
            "translators_region",
            "translators_http_client",
            "translators_timeout",
            "translators_sleep_seconds",
            "translators_if_use_preacceleration",
            "translators_if_ignore_limit_of_length",
            "translators_limit_of_length",
            "translators_update_session_after_freq",
            "translators_update_session_after_seconds",
            "translators_provider_options",
        ]
        return {key: self.settings.get(key, "") for key in keys}

    def start_async_translation_backends_load(self, *, queue_if_busy: bool = False) -> None:
        """Load translation backends in the background for smoother startup."""
        if self._backend_load_in_progress:
            if queue_if_busy:
                self._backend_reload_pending = True
            return
        self._backend_load_in_progress = True
        self._backend_reload_pending = False
        snapshot = self._translation_backend_settings_snapshot()
        self._pending_translators_key = self._translators_key_from_snapshot(snapshot)
        self.translation_backends_loading.emit(True)
        worker = _BackendDiscoveryWorker(
            snapshot,
            cached_translators_key=self._translators_cache_key,
            cached_translators=list(self._translators_cache),
        )
        worker.signals.finished.connect(self._on_async_backends_loaded)
        worker.signals.error.connect(self._on_async_backends_error)
        self._pool.start(worker)

    @pyqtSlot(object)
    def _on_async_backends_loaded(self, backends: object) -> None:
        """Apply asynchronously discovered translation backends."""
        self._backend_load_in_progress = False
        self.translation_backends_loading.emit(False)
        if not isinstance(backends, list):
            logger.warning("Async backend discovery returned unexpected result")
            return
        new_backends = {b.name: b for b in backends if hasattr(b, "name")}
        stale_backends = [
            old_backend
            for name, old_backend in self._backends.items()
            if new_backends.get(name) is not old_backend and callable(getattr(old_backend, "close", None))
        ]
        if stale_backends:
            def _close_stale(items: list[TranslationBackend] = stale_backends) -> None:
                for backend in items:
                    try:
                        backend.close()  # type: ignore[attr-defined]
                    except Exception:
                        pass

            threading.Thread(
                target=_close_stale,
                name="st-close-stale-backends",
                daemon=True,
            ).start()
        self._backends = new_backends
        self._translators_cache_key = self._pending_translators_key
        self._translators_cache = [
            b for b in backends if hasattr(b, "name") and str(b.name).startswith("translators-")
        ]
        logger.info("Loaded translation backends: %s", list(self._backends))
        if (
            self._active_backend_name != "None"
            and self._active_backend_name not in self._backends
            and self._backends
        ):
            self._active_backend_name = next(iter(self._backends))
            self.settings.set("engine", self._active_backend_name)
        self.translation_backends_reloaded.emit()
        self.warmup_active_translation_backend()
        if self._backend_reload_pending:
            self._backend_reload_pending = False
            self.start_async_translation_backends_load()

    @pyqtSlot(str)
    def _on_async_backends_error(self, error: str) -> None:
        """Handle background backend discovery failure."""
        self._backend_load_in_progress = False
        self.translation_backends_loading.emit(False)
        logger.warning("Async translation backend discovery failed: %s", error)
        if self._backend_reload_pending:
            self._backend_reload_pending = False
            self.start_async_translation_backends_load()

    def reload_translation_backends(self, *, immediate: bool = False) -> None:
        """Reload translation backends asynchronously after settings changes (debounced by default)."""
        if immediate:
            self._backend_reload_timer.stop()
            self._execute_reload_translation_backends()
            return
        self._backend_reload_timer.start()

    def _execute_reload_translation_backends(self) -> None:
        self._reconcile_local_libretranslate_server()
        self.start_async_translation_backends_load(queue_if_busy=True)

    def invalidate_translation_backend_languages(self, backend_name: str) -> None:
        """Clear cached language data for a specific backend, if supported."""
        backend = self._backends.get(backend_name)
        if backend is None:
            return
        invalidate = getattr(backend, "invalidate_languages_cache", None)
        if callable(invalidate):
            invalidate()

    def _local_libre_port(self) -> str:
        """Return the configured local LibreTranslate port."""
        return str(self.settings.get("libre_local_port", "5000")).strip() or "5000"

    def _local_libre_package_dir(self) -> str:
        """Return the package/model directory used by managed local LibreTranslate."""
        raw = str(self.settings.get("libre_local_package_dir", "")).strip()
        if raw:
            return str(argos_package_dir_from_setting(raw))
        return str(
            argos_package_dir_from_setting(
                str(self.settings.get("argos_package_dir", ""))
            )
        )

    def local_libretranslate_enabled(self) -> bool:
        """Return True when the local managed LibreTranslate mode is enabled."""
        return bool(self.settings.get("libre_use_local", False))

    def local_libretranslate_endpoint(self) -> str:
        """Return the configured local LibreTranslate endpoint."""
        return f"http://127.0.0.1:{self._local_libre_port()}"

    def is_local_libretranslate_running(self, timeout: float = 1.5) -> bool:
        """Return True if a local LibreTranslate server responds on the configured port."""
        import requests

        try:
            response = requests.get(
                f"{self.local_libretranslate_endpoint().rstrip('/')}/languages",
                timeout=timeout,
            )
            return bool(response.ok)
        except Exception:
            return False

    def _reconcile_local_libretranslate_server(self) -> None:
        """Stop the managed local LibreTranslate server when settings no longer match."""
        if not self.local_libretranslate_enabled():
            self.stop_local_libretranslate_server()
            return

        configured_port = self._local_libre_port()
        if (
            self._libre_server_process is not None
            and self._libre_server_process.state() != QProcess.ProcessState.NotRunning
            and self._libre_server_port != configured_port
        ):
            self.stop_local_libretranslate_server()

    def ensure_local_libretranslate_server_started(self, timeout: float = 20.0) -> bool:
        """Start the managed local LibreTranslate server if needed and wait until ready."""
        if not self.local_libretranslate_enabled():
            return False
        if self.is_local_libretranslate_running():
            self._libre_server_last_used_at = time.monotonic()
            return True

        install_dir = local_libretranslate_dir_from_setting(
            str(self.settings.get("libre_local_dir", ""))
        )
        info = inspect_local_libretranslate(install_dir)
        if not info.command_executable.exists():
            logger.warning("Managed local LibreTranslate command not found at %s", info.command_executable)
            return False

        port = self._local_libre_port()
        process = self._libre_server_process
        if process is None or process.state() == QProcess.ProcessState.NotRunning:
            process = QProcess(self)
            process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
            env = QProcessEnvironment.systemEnvironment()
            argos_dir = self._local_libre_package_dir()
            env.insert("ARGOS_PACKAGES_DIR", argos_dir)
            env.insert("ARGOS_PACKAGE_DIR", argos_dir)
            env.insert("ARGOS_TRANSLATE_PACKAGE_DIR", argos_dir)
            process.setProcessEnvironment(env)
            process.readyReadStandardOutput.connect(
                lambda proc=process: self._log_libre_server_output(proc)
            )
            self._libre_server_process = process
            command = local_libretranslate_server_command(install_dir, port)
            logger.info("Starting managed local LibreTranslate server: %s", command)
            process.start(command[0], command[1:])
            if not process.waitForStarted(5000):
                logger.warning("Managed local LibreTranslate server failed to start")
                return False
            now = time.monotonic()
            self._libre_server_started_at = now
            self._libre_server_last_used_at = now
        self._libre_server_port = port

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.is_local_libretranslate_running(timeout=1.0):
                return True
            if (
                self._libre_server_process is not None
                and self._libre_server_process.state() == QProcess.ProcessState.NotRunning
            ):
                break
            time.sleep(0.25)
        logger.warning("Managed local LibreTranslate server did not become reachable in time")
        return False

    def stop_local_libretranslate_server(self) -> None:
        """Stop the managed local LibreTranslate server if this app started it."""
        process = self._libre_server_process
        if process is None:
            return
        if process.state() != QProcess.ProcessState.NotRunning:
            logger.info("Stopping managed local LibreTranslate server")
            process.terminate()
            if not process.waitForFinished(4000):
                process.kill()
                process.waitForFinished(2000)
        process.deleteLater()
        self._libre_server_process = None
        self._libre_server_port = ""

    def _log_libre_server_output(self, process: QProcess) -> None:
        """Log managed LibreTranslate server output safely."""
        try:
            output = bytes(process.readAllStandardOutput()).decode(errors="replace").strip()
        except RuntimeError:
            return
        if output:
            logger.debug("LibreTranslate local server: %s", output)

    def ensure_backend_ready(self, backend_name: str) -> bool:
        """Prepare a backend for use if it requires runtime setup."""
        backend = self._backends.get(backend_name)
        is_local_libre = (
            isinstance(backend, LibreTranslateBackend) and bool(backend._config.use_local)
        ) or (backend_name == "LibreTranslate" and self.local_libretranslate_enabled())
        if is_local_libre:
            ready = self.ensure_local_libretranslate_server_started()
            if ready:
                self.invalidate_translation_backend_languages(backend_name)
            return ready
        return True

    def available_backend_names(self) -> list[str]:
        """Return the names of all loaded backends plus 'None' (OCR-only mode).

        Returns:
            List of backend name strings.
        """
        return [*list(self._backends.keys()), "None"]

    def translation_backends_ready(self) -> bool:
        """Return True when translation backends have finished loading."""
        return bool(self._backends) and not self._backend_load_in_progress

    def active_backend_name(self) -> str:
        """Return the name of the currently active backend.

        Returns:
            Backend name string.
        """
        return self._active_backend_name

    def set_active_backend(self, name: str) -> None:
        """Switch to a different backend and persist the choice.

        Args:
            name: Backend display name, or ``"None"`` to disable translation.
        """
        self._active_backend_name = name
        self.settings.set("engine", name)
        if name and name != "None":
            self.settings.set("last_translation_engine", name)
        logger.debug("Active backend → %s", name)
        self.warmup_active_translation_backend()

    def warmup_active_translation_backend(self) -> None:
        """Silently pre-load the active isolated translation runtime in the background."""
        if not bool(self.settings.get("perf_preload_on_startup", True)):
            return
        backend = self._backends.get(self._active_backend_name)
        warmup = getattr(backend, "warmup", None)
        if backend is None or not callable(warmup):
            return
        source_lang = str(self.settings.get("sourceLang", "")).strip()
        target_lang = str(self.settings.get("targetLang", "")).strip()
        key = (backend.name, id(backend), source_lang, target_lang)
        if self._translation_warmup_key == key:
            return
        self._translation_warmup_key = key

        def _warm() -> None:
            try:
                warmup(source_lang, target_lang)
            except Exception:
                logger.debug(
                    "Background translation warmup skipped for %s",
                    backend.name,
                    exc_info=True,
                )

        threading.Thread(
            target=_warm,
            daemon=True,
            name="translation-warmup",
        ).start()

    def is_translation_disabled(self) -> bool:
        """Return True when translation is disabled (OCR-only mode)."""
        return self._active_backend_name == "None"

    def preferred_translation_backend_name(self) -> str:
        """Return the active translation engine, or the remembered engine when OCR-only mode is enabled."""
        if self._active_backend_name and self._active_backend_name != "None":
            return self._active_backend_name
        remembered = str(self.settings.get("last_translation_engine", "")).strip()
        if remembered and remembered != "None" and (not self._backends or remembered in self._backends):
            return remembered
        for name in self._backends:
            if name != "None":
                return name
        return ""

    def set_translation_disabled(self, disabled: bool) -> None:
        """Toggle OCR-only (no translation) mode while remembering the last engine."""
        if disabled:
            if self._active_backend_name and self._active_backend_name != "None":
                self.settings.set("last_translation_engine", self._active_backend_name)
            self.set_active_backend("None")
            return
        remembered = str(self.settings.get("last_translation_engine", "")).strip()
        if remembered and remembered != "None" and remembered in self._backends:
            self.set_active_backend(remembered)
            return
        if self._backends:
            self.set_active_backend(next(iter(self._backends)))
            return
        self.set_active_backend(remembered or "translators-google")

    def available_ocr_backend_names(self) -> list[str]:
        if hasattr(self.ocr, "available_engines"):
            return list(self.ocr.available_engines())
        return list(OCR_ENGINES)

    def is_vision_ocr_engine(self, engine: str | None = None) -> bool:
        target = engine if engine is not None else self.active_ocr_backend_name()
        if hasattr(self.ocr, "is_vision_engine"):
            return bool(self.ocr.is_vision_engine(target))
        return str(target).strip() == VISION_ENGINE

    def active_ocr_backend_name(self) -> str:
        return str(self.settings.get("ocr_backend", "Tesseract"))

    def set_active_ocr_backend(self, name: str) -> None:
        base, _ = parse_ocr_model_entry(name)
        if name not in self.available_ocr_backend_names() and base not in OCR_ENGINES:
            raise ValueError(f"Unknown OCR engine: {name}")
        has_partial = (
            hasattr(self.ocr, "has_runtime_without_models")
            and self.ocr.has_runtime_without_models(name)
        )
        if not self.ocr.is_ready(name) and not has_partial:
            return
        self.settings.set("ocr_backend", name)
        self.ocr.changed.emit()
        if hasattr(self.ocr, "warmup_active_engine"):
            self.ocr.warmup_active_engine()

    def installed_ocr_languages(
        self,
        ocr_engine: str | None = None,
        *,
        profile: str | None = None,
    ) -> list[str]:
        """Cached Tesseract languages or supported neural model keys; never probes on the GUI thread."""
        return self.ocr.languages(ocr_engine or self.active_ocr_backend_name(), profile=profile)

    @pyqtSlot(bool)
    def _on_ocr_busy_changed(self, busy: bool) -> None:
        # A capture changes availability, not the model catalog or supported languages.
        if self.main_window is not None:
            self.main_window.set_ocr_busy(busy)
        elif self.capture_window is not None:
            self.capture_window.refresh_ocr_readiness()

    @pyqtSlot()
    def _on_ocr_settings_changed(self) -> None:
        if self.main_window is not None:
            self.main_window.refresh_ocr_engines()
            self.main_window.refresh_ocr_compatibility_state()
        elif self.capture_window is not None:
            self.capture_window.refresh_ocr_readiness()

    def capture_unavailable_reason(self, selected: str | None = None) -> str:
        """One gate for buttons, hotkeys, IPC, snipping and continuous capture."""
        engine = self.active_ocr_backend_name()
        reason = self.ocr.readiness_reason(engine)
        if reason:
            return reason
        if self.ocr.busy:
            return "OCR is busy. Wait for the current operation or cancel it in OCR settings."
        if self.is_vision_ocr_engine(engine):
            target = str(self.settings.get("targetLang", "en")).strip()
            return "Choose a target language for image translation." if not target or target.lower() == "auto" else ""
        selected = selected or str(self.settings.get("sourceLang", "auto"))
        language = self.resolve_ocr_language_for_backend(self.active_backend_name(), selected)
        if language is None:
            if notice := self.ocr_source_model_notice(selected):
                return notice
            return f"The source language is incompatible with {engine}. Choose another language or set an OCR Key Override."
        return self.ocr.readiness_reason(engine, language)

    def ocr_source_model_notice(self, selected: str) -> str:
        engine = self.active_ocr_backend_name()
        if parse_ocr_model_entry(engine)[0] not in NEURAL_ENGINES:
            return ""
        language = self.resolve_ocr_language_for_backend(
            self.active_backend_name(), selected, engine, check_profile=False
        )
        return self.ocr.recognizer_notice(self.ocr.config(engine), language) if language else ""

    def _resolve_ocr_override_scope(
        self,
        ocr_engine: str | None = None,
        profile: str | None = None,
    ) -> tuple[str, str]:
        """Resolve *(ocr_engine, profile)* into ``(base_engine, canonical_profile_id)``."""
        raw_engine = str(ocr_engine or self.active_ocr_backend_name()).strip()
        base, model_part, _bucket = parse_ocr_model_selection(raw_engine)
        if base not in NEURAL_ENGINES:
            return base, ""
        if profile and str(profile).strip():
            variant = resolve_ocr_variant_id(base, str(profile).strip())
        elif model_part:
            variant = resolve_ocr_variant_id(base, model_part)
        else:
            variant = self.ocr.config(base).variant
        return base, variant

    @staticmethod
    def _normalize_override_mapping(raw: object) -> dict[str, dict[str, str]]:
        if not isinstance(raw, dict):
            return {}
        normalized: dict[str, dict[str, str]] = {}
        for backend_name, mapping in raw.items():
            if not isinstance(backend_name, str) or not isinstance(mapping, dict):
                continue
            cleaned = {
                str(lang_code): str(ocr_code)
                for lang_code, ocr_code in mapping.items()
                if str(lang_code).strip() and str(ocr_code).strip()
            }
            if cleaned:
                normalized[backend_name] = cleaned
        return normalized

    def ocr_language_overrides(
        self,
        ocr_engine: str | None = None,
        *,
        profile: str | None = None,
    ) -> dict[str, dict[str, str]]:
        """Return configured per-backend OCR language overrides scoped by engine and model profile."""
        engine, variant = self._resolve_ocr_override_scope(ocr_engine, profile)
        if engine == "Tesseract":
            return self._normalize_override_mapping(self.settings.get("ocr_language_overrides", {}))
        if engine in NEURAL_ENGINES and variant:
            all_profiles = self.settings.get("ocr_language_overrides_by_profile", {})
            if isinstance(all_profiles, dict):
                eng_profiles = all_profiles.get(engine)
                if isinstance(eng_profiles, dict) and variant in eng_profiles:
                    return self._normalize_override_mapping(eng_profiles.get(variant))
        all_engines = self.settings.get("ocr_language_overrides_by_engine", {})
        raw = all_engines.get(engine, {}) if isinstance(all_engines, dict) else {}
        return self._normalize_override_mapping(raw)

    def backend_ocr_overrides(
        self,
        backend_name: str,
        ocr_engine: str | None = None,
        *,
        profile: str | None = None,
    ) -> dict[str, str]:
        """Return OCR language overrides for a specific translation backend and OCR profile."""
        return dict(self.ocr_language_overrides(ocr_engine, profile=profile).get(backend_name, {}))

    def normalize_backend_language_code(
        self,
        backend_name: str,
        language_code: str,
    ) -> str:
        """Return the canonical backend language code for a UI selection key."""
        backend = self._backends.get(backend_name)
        resolver = getattr(backend, "resolve_language_code", None)
        if callable(resolver):
            try:
                resolved = str(resolver(language_code)).strip()
                if resolved:
                    return resolved
            except Exception:
                pass
        return language_code

    def set_backend_ocr_override(
        self,
        backend_name: str,
        language_code: str,
        tesseract_code: str,
        ocr_engine: str | None = None,
        *,
        profile: str | None = None,
    ) -> None:
        """Persist an override scoped to OCR engine, model profile, and translation provider."""
        engine, variant = self._resolve_ocr_override_scope(ocr_engine, profile)
        overrides = self.ocr_language_overrides(engine, profile=variant or None)
        backend_overrides = dict(overrides.get(backend_name, {}))
        normalized_lang = language_code.strip()
        normalized_tesseract = tesseract_code.strip()
        if normalized_tesseract:
            backend_overrides[normalized_lang] = normalized_tesseract
        else:
            backend_overrides.pop(normalized_lang, None)

        if backend_overrides:
            overrides[backend_name] = backend_overrides
        else:
            overrides.pop(backend_name, None)
        if engine == "Tesseract":
            self.settings.set("ocr_language_overrides", overrides)
        elif engine in NEURAL_ENGINES and variant:
            existing_profiles = self.settings.get("ocr_language_overrides_by_profile", {})
            by_profile = dict(existing_profiles) if isinstance(existing_profiles, dict) else {}
            eng_map_raw = by_profile.get(engine)
            eng_map = dict(eng_map_raw) if isinstance(eng_map_raw, dict) else {}
            # Keep an explicit empty dict when legacy engine-level overrides exist so
            # clearing a profile override does not resurrect legacy engine defaults.
            legacy_engines = self.settings.get("ocr_language_overrides_by_engine", {})
            has_legacy = isinstance(legacy_engines, dict) and bool(legacy_engines.get(engine))
            if overrides or has_legacy:
                eng_map[variant] = overrides
            else:
                eng_map.pop(variant, None)
            if eng_map:
                by_profile[engine] = eng_map
            else:
                by_profile.pop(engine, None)
            self.settings.set("ocr_language_overrides_by_profile", by_profile)
        else:
            existing = self.settings.get("ocr_language_overrides_by_engine", {})
            by_engine = dict(existing) if isinstance(existing, dict) else {}
            by_engine[engine] = overrides
            self.settings.set("ocr_language_overrides_by_engine", by_engine)
        self.ocr.changed.emit()

    def _warmup_language(self, engine: str) -> str | None:
        selected = str(self.settings.get("sourceLang", "auto"))
        return self.resolve_ocr_language_for_backend(self.active_backend_name(), selected, engine)

    def resolve_ocr_language_for_backend(
        self, backend_name: str, selected: str, ocr_engine: str | None = None, *, check_profile: bool = True
    ) -> str | None:
        """Apply the exact selection override before normalizing translation aliases."""
        raw_engine = ocr_engine or self.active_ocr_backend_name()
        engine, _ = parse_ocr_model_entry(raw_engine)
        if self.is_vision_ocr_engine(raw_engine) or engine == UNLIMITED_OCR_ENGINE:
            return selected  # Vision and Unlimited OCR are multilingual and need no OCR pack keys.
        normalized = self.normalize_backend_language_code(backend_name, selected)
        overrides = self.backend_ocr_overrides(backend_name, raw_engine)
        if selected in overrides:
            overrides[normalized] = overrides[selected]
        if engine in NEURAL_ENGINES:
            config = self.ocr.config(raw_engine)
            return resolve_neural_language(
                engine, normalized, config.language, overrides,
                supported=config.supported_languages() if check_profile else None,
            )
        return resolve_tesseract_language_code(normalized, self.installed_ocr_languages(engine), overrides)

    def incompatible_languages_for_backend(self, backend_name: str) -> list[tuple[str, str | None]]:
        backend = self._backends.get(backend_name)
        if backend is None:
            return []
        return [(code, None) for code in backend.available_languages()
                if self.resolve_ocr_language_for_backend(backend_name, code) is None]

    def reset_ocr_backend(self) -> None:
        """Refresh Tesseract after edits to its settings, even when another engine is active."""
        self.ocr.refresh("Tesseract")
        self.ocr.changed.emit()

    def _load_capture_region_rect(self) -> QRect | None:
        raw = str(self.settings.get("capture_region_geometry", "")).strip()
        if not raw:
            return None
        try:
            x_str, y_str, w_str, h_str = raw.split(",")
            return QRect(int(x_str), int(y_str), max(1, int(w_str)), max(1, int(h_str)))
        except ValueError:
            logger.warning("Invalid capture_region_geometry setting: %r", raw)
            return None

    def get_capture_region(self) -> QRect | None:
        """Return the stored capture region for virtual overlay mode."""
        return (
            QRect(self._capture_region_rect)
            if self._capture_region_rect is not None
            else None
        )

    def set_capture_region(self, rect: QRect) -> None:
        """Persist the capture region selected by the virtual overlay."""
        normalized = rect.normalized()
        self._capture_region_rect = QRect(normalized)
        self._capture_region_updated = True
        self._last_live_ocr_text = ""
        self.settings.set(
            "capture_region_geometry",
            f"{normalized.x()},{normalized.y()},{normalized.width()},{normalized.height()}",
        )

    def sync_screen_overlays(self, *_args: object) -> None:
        """Keep SnipOverlay and CaptureRegionOverlay lists in sync with live QApplication.screens()."""
        from screen_translate.ui.overlays.capture_region_overlay import CaptureRegionOverlay
        from screen_translate.ui.overlays.snip_overlay import SnipOverlay

        screens = list(QApplication.screens())
        count = len(screens)

        # Trim stale overlays for disconnected monitors.
        while len(self.snip_overlays) > count:
            old = self.snip_overlays.pop()
            old.cancel()
            old.close()
            old.deleteLater()
        while len(self.capture_region_overlays) > count:
            old_reg = self.capture_region_overlays.pop()
            old_reg.cancel()
            old_reg.close()
            old_reg.deleteLater()

        # Add overlays for newly attached monitors.
        for idx in range(len(self.snip_overlays), count):
            self.snip_overlays.append(SnipOverlay(self, screen_index=idx))
        for idx in range(len(self.capture_region_overlays), count):
            self.capture_region_overlays.append(CaptureRegionOverlay(self, screen_index=idx))

        # Refresh geometry and screen indices in case monitor arrangement/resolution changed.
        for idx, screen in enumerate(screens):
            geo = screen.geometry()
            snip = self.snip_overlays[idx]
            snip.screen_index = idx
            if not snip.isVisible():
                snip.setGeometry(geo)
            reg = self.capture_region_overlays[idx]
            reg.screen_index = idx
            if not reg.isVisible():
                reg.setGeometry(geo)

    def reopen_onboarding(self, *, reset_completed: bool = False) -> None:
        """Open (or reopen) the guided OCR & shortcuts onboarding wizard."""
        if reset_completed:
            self.settings.set("ocr_onboarding_completed", False)
        if self.main_window is not None:
            self.main_window.open_onboarding(reset_to_start=True)

    def notify_capture_unavailable(
        self,
        reason: str,
        *,
        title: str = "OCR Not Ready",
    ) -> None:
        """Show a non-blocking explanation when a keybind or capture cannot start."""
        cleaned = str(reason or "").strip()
        if not cleaned or not bool(self.settings.get("notify_on_ocr_not_ready", True)):
            return
        now = time.monotonic()
        prev_reason, prev_ts = self._last_unavail_notice
        if cleaned == prev_reason and (now - prev_ts) < 1.5:
            return
        self._last_unavail_notice = (cleaned, now)
        logger.warning("%s: %s", title, cleaned)
        play_action_sound(self.settings, "error", task_context=self._active_task_context)
        self.ocr_unavailable_notified.emit(title, cleaned)

        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QSystemTrayIcon
        from qfluentwidgets import InfoBar, InfoBarPosition

        mw = self.main_window
        shown_in_window = False
        if mw is not None and mw.isVisible() and not mw.isMinimized():
            InfoBar.warning(
                title=title,
                content=cleaned,
                orient=Qt.Orientation.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=6000,
                parent=mw,
            )
            shown_in_window = True

        tray = getattr(mw, "_tray", None) if mw is not None else None
        if mw is None or not mw.isActiveWindow():
            if tray is not None and tray.isVisible() and QSystemTrayIcon.supportsMessages():
                tray.showMessage(
                    title,
                    cleaned,
                    QSystemTrayIcon.MessageIcon.Warning,
                    6000,
                )
            elif (
                not shown_in_window
                and self.capture_window is not None
                and self.capture_window.isVisible()
            ):
                InfoBar.warning(
                    title=title,
                    content=cleaned,
                    orient=Qt.Orientation.Horizontal,
                    isClosable=True,
                    position=InfoBarPosition.TOP_RIGHT,
                    duration=6000,
                    parent=self.capture_window,
                )

    def start_capture_region_selection(self) -> bool:
        """Launch the persistent capture-region selector across all screens."""
        if reason := self.capture_unavailable_reason():
            self.notify_capture_unavailable(reason)
            return False
        self.sync_screen_overlays()
        if not self.capture_region_overlays:
            logger.warning("No capture region overlays available")
            return False
        self._capture_region_selecting = True
        self._capture_region_updated = False
        self._capture_window_was_visible_before_region = bool(
            self.capture_window is not None and self.capture_window.isVisible()
        )
        if self._capture_window_was_visible_before_region and self.capture_window is not None:
            if hasattr(self.capture_window, "hide_for_internal_capture"):
                self.capture_window.hide_for_internal_capture()
            else:
                self.capture_window.hide()
        for overlay in self.capture_region_overlays:
            overlay.start_selection()
        return True

    def finish_capture_region_selection(self) -> None:
        """Restore CaptureWindow after region selection and sync it to the chosen region."""
        was_visible = self._capture_window_was_visible_before_region
        self._capture_window_was_visible_before_region = False
        self._capture_region_selecting = False
        region_updated = self._capture_region_updated
        self._capture_region_updated = False
        if self.capture_window is None:
            return
        is_virtual = str(self.settings.get("capture_mode", "Floating Window")) == "Virtual Overlay"
        if (
            (is_virtual or region_updated)
            and self._capture_region_rect is not None
            and not self._capture_region_rect.isEmpty()
        ):
            self.capture_window.setGeometry(self._capture_region_rect)
        self.capture_window.refresh_appearance()
        if was_visible:
            self.capture_window.show()
            self.capture_window.raise_()
        if (
            region_updated
            and hasattr(self.capture_window, "is_live_monitoring")
            and self.capture_window.is_live_monitoring()
        ):
            self.capture_window.reset_live_baseline(trigger_capture=True)

    def is_selected_source_ocr_compatible(self, selected_lang: str | None = None, backend_name: str | None = None) -> bool:
        selected = selected_lang or str(self.settings.get("sourceLang", "auto"))
        return self.resolve_ocr_language_for_backend(backend_name or self.active_backend_name(), selected) is not None

    # ------------------------------------------------------------------
    # Capture / Snip loading state & stale overlay cleanup
    # ------------------------------------------------------------------

    def set_capture_loading_source(self, source: str | None) -> None:
        """Record which capture flow owns the active loading indicator."""
        self._capture_loading_source = source

    def _close_existing_lens_overlays(self) -> None:
        """Close all open standalone Lens overlays immediately."""
        overlays = list(self._lens_overlays)
        self._lens_overlays.clear()
        for existing in overlays:
            existing.close()

    def _show_snip_loading_overlay(
        self,
        anchor_rect: QRect | None,
        *,
        stage: str,
        preview_image: Any = None,
        compact_pill: bool = False,
    ) -> None:
        """Display a non-blocking Fluent loading indicator for an active snip operation."""
        if not bool(self.settings.get("show_capture_loading_indicator", True)):
            return

        from screen_translate.ui.windows.lens_overlay import LensLoadingOverlay

        if self._loading_overlay is not None:
            try:
                self._loading_overlay.close()
            except RuntimeError:
                pass
            self._loading_overlay = None

        style = str(
            self.settings.get("capture_loading_indicator_style", "standard")
        ).strip().lower()
        subtle_compact = style == "compact"
        overlay = LensLoadingOverlay(
            anchor_rect=anchor_rect,
            preview_image=None if subtle_compact else preview_image,
            stage=stage,
            compact_pill=compact_pill,
            subtle_compact=subtle_compact,
        )
        overlay.destroyed.connect(
            lambda _obj=None, w=overlay: self._on_loading_overlay_destroyed(w)
        )
        self._loading_overlay = overlay
        self._capture_loading_source = "snip"
        overlay.show()
        overlay.raise_()

    def _on_loading_overlay_destroyed(self, overlay: LensLoadingOverlay) -> None:
        if self._loading_overlay is overlay:
            self._loading_overlay = None

    def _update_capture_loading_stage(self, stage: str) -> None:
        """Advance the active Capture Window or Snip loading indicator label."""
        if self._loading_overlay is not None:
            try:
                self._loading_overlay.set_stage(stage)
            except RuntimeError:
                self._loading_overlay = None
        if (
            self._capture_loading_source == "capture_window"
            and self.capture_window is not None
        ):
            self.capture_window.update_loading_stage(stage)

    def clear_capture_loading(self) -> None:
        """Dismiss any active Capture Window or Snip loading indicator."""
        overlay = self._loading_overlay
        self._loading_overlay = None
        if overlay is not None:
            try:
                overlay.close()
            except RuntimeError:
                pass
        if (
            self.capture_window is not None
            and hasattr(self.capture_window, "is_loading")
            and self.capture_window.is_loading()
        ):
            self.capture_window.set_loading(False)
        self._capture_loading_source = None

    # ------------------------------------------------------------------
    # Async OCR
    # ------------------------------------------------------------------

    def run_ocr(
        self,
        pil_image: Any,
        run_id: str | None = None,
        *,
        translate: bool = True,
        grab_result: bool = False,
        task_context: dict[str, Any] | None = None,
    ) -> bool:
        """Run OCR asynchronously on *pil_image*.

        Emits :attr:`ocr_started`, then either :attr:`ocr_completed` (text)
        or :attr:`ocr_failed` (error message).

        Args:
            pil_image: Pillow Image to process.

        Returns:
            True if an asynchronous OCR/vision job was started.
        """
        ctx = task_context if task_context is not None else self._active_task_context
        ocr_override = self._task_ocr_engine(ctx)
        if not ocr_override and self.capture_unavailable_reason():
            return False  # Continuous capture must not queue stale images behind a slow model.
        self._active_task_context = dict(ctx) if ctx is not None else None
        if pil_image is not None:
            self.record_captured_image(pil_image, label="OCR capture")
        self._pending_ocr_translate = translate
        self._pending_ocr_grab_result = grab_result
        selected = self._task_source_lang(ctx)
        backend_name = self._task_translation_engine(ctx)
        effective_ocr = ocr_override or self.active_ocr_backend_name()
        if self.is_vision_ocr_engine(effective_ocr) and translate:
            source = self.normalize_backend_language_code(backend_name, selected)
            target = self.normalize_backend_language_code(backend_name, self._task_target_lang(ctx))
            started = (
                self.ocr.translate_image(
                    pil_image, source, target, run_id or new_ocr_run_id(), profile_name=effective_ocr
                )
                if effective_ocr != VISION_ENGINE
                else self.ocr.translate_image(pil_image, source, target, run_id or new_ocr_run_id())
            )
            if started:
                self.ocr_started.emit()
                self.status_busy.emit()
            return bool(started)
        normalized = self.normalize_backend_language_code(backend_name, selected)
        overrides = self.backend_ocr_overrides(backend_name, effective_ocr)
        if selected in overrides:
            overrides[normalized] = overrides[selected]
        effective_run_id = run_id or new_ocr_run_id()
        if self.ocr.recognize(pil_image, normalized, overrides, effective_run_id, ocr_engine=effective_ocr):
            self._pending_ocr_run_id = effective_run_id
            self.ocr_started.emit()
            self.status_busy.emit()
            return True
        return False

    def run_lens_ocr(
        self,
        pil_image: Any,
        anchor_rect: QRect | None = None,
        run_id: str | None = None,
        *,
        task_context: dict[str, Any] | None = None,
        in_capture_window: bool = False,
    ) -> None:
        """Run bounding-box OCR + translation and display results overlaid on the captured image."""
        ctx = task_context if task_context is not None else self._active_task_context
        ocr_override = self._task_ocr_engine(ctx)
        if not ocr_override and self.capture_unavailable_reason():
            self.clear_capture_loading()
            return
        self._active_task_context = dict(ctx) if ctx is not None else None
        selected = self._task_source_lang(ctx)
        backend_name = self._task_translation_engine(ctx)
        effective_ocr = ocr_override or self.active_ocr_backend_name()
        effective_run_id = run_id or new_ocr_run_id()
        if pil_image is not None:
            self.record_captured_image(
                pil_image,
                label="Capture window" if in_capture_window else "Lens capture",
            )
        self._pending_lens_image = pil_image
        self._pending_lens_rect = QRect(anchor_rect) if anchor_rect is not None else None
        self._pending_lens_blocks = []
        self._pending_lens_in_capture_window = bool(in_capture_window)
        is_live = self._is_live_context()

        if not in_capture_window and not is_live:
            self._close_existing_lens_overlays()

        if self.is_vision_ocr_engine(effective_ocr):
            source = self.normalize_backend_language_code(backend_name, selected)
            target = self.normalize_backend_language_code(backend_name, self._task_target_lang(ctx))
            started = (
                self.ocr.translate_image_blocks(
                    pil_image, source, target, effective_run_id, profile_name=effective_ocr
                )
                if effective_ocr != VISION_ENGINE
                else self.ocr.translate_image_blocks(pil_image, source, target, effective_run_id)
            )
            if started:
                self._pending_ocr_run_id = effective_run_id
                self.ocr_started.emit()
                self.status_busy.emit()
                if not in_capture_window and not is_live:
                    self._show_snip_loading_overlay(
                        anchor_rect,
                        stage="Translating...",
                        preview_image=pil_image,
                        compact_pill=False,
                    )
            else:
                self.clear_capture_loading()
            return

        normalized = self.normalize_backend_language_code(backend_name, selected)
        overrides = self.backend_ocr_overrides(backend_name, effective_ocr)
        if selected in overrides:
            overrides[normalized] = overrides[selected]
        if self.ocr.recognize_blocks(pil_image, normalized, overrides, effective_run_id, ocr_engine=effective_ocr):
            self._pending_ocr_run_id = effective_run_id
            self.ocr_started.emit()
            self.status_busy.emit()
            if not in_capture_window and not is_live:
                self._show_snip_loading_overlay(
                    anchor_rect,
                    stage="Reading text...",
                    preview_image=pil_image,
                    compact_pill=False,
                )
        else:
            self.clear_capture_loading()

    def _is_live_context(self) -> bool:
        """Return True when the active OCR/translation task originated from live monitoring."""
        return bool(self._active_task_context and self._active_task_context.get("live_monitoring"))

    @pyqtSlot(object)
    def _on_lens_blocks_recognized(self, blocks_obj: object) -> None:
        blocks = list(blocks_obj) if isinstance(blocks_obj, list) else []
        image = self._pending_lens_image
        is_live = self._is_live_context()
        if image is None:
            self.clear_capture_loading()
            self.status_idle.emit()
            return
        if not blocks:
            logger.debug("Lens OCR found 0 text blocks (live=%s)", is_live)
            in_capture_win = self._pending_lens_in_capture_window
            self._pending_lens_image = None
            self._pending_lens_rect = None
            self._pending_ocr_run_id = ""
            self._pending_lens_in_capture_window = False
            self.clear_capture_loading()
            if is_live:
                self._last_live_ocr_text = ""
                self._active_task_context = None
                self._task_hid_main_window = False
                if in_capture_win and self.capture_window is not None:
                    self.capture_window.clear_lens_result()
            elif not self.settings.get("supress_no_text_alert", True):
                self._show_info("No Text Detected", "No text was found in the selected region.")
            self.status_idle.emit()
            return

        original_text = "\n".join(b.text for b in blocks).strip()
        if (
            is_live
            and original_text
            and original_text == self._last_live_ocr_text
            and self._pending_lens_in_capture_window
            and self.capture_window is not None
            and self.capture_window.has_lens_result()
        ):
            logger.debug("Live Lens skipped unchanged OCR text (%d chars)", len(original_text))
            self._pending_lens_image = None
            self._pending_lens_rect = None
            self._pending_ocr_run_id = ""
            self._pending_lens_in_capture_window = False
            self._active_task_context = None
            self._task_hid_main_window = False
            self.status_idle.emit()
            return
        if is_live:
            self._last_live_ocr_text = original_text
        if self._resolve_after_flag("copy_ocr_text", bool(self.settings.get("auto_copy_captured", False))) and original_text:
            pyperclip.copy(original_text)

        backend_name = self._task_translation_engine(self._active_task_context)
        if backend_name == "None":
            self._last_translated_text = ""
            self._show_lens_overlay(image, [(blk, blk.text) for blk in blocks], original_text, original_text)
            self.lens_completed.emit(original_text, "")
            self._finalize_post_task_visibility(kind="lens", original_text=original_text, translated_text="")
            self.status_idle.emit()
            return

        request = self._build_translation_request(original_text)
        if request is None:
            self._active_task_context = None
            self.clear_capture_loading()
            self.status_idle.emit()
            return

        self._pending_lens_blocks = blocks
        self._pending_history_query = original_text
        worker = _LensBlockTranslationWorker(
            request.backend,
            blocks,
            request.source_lang,
            request.target_lang,
        )
        worker.signals.finished.connect(self._on_lens_blocks_translated)
        worker.signals.error.connect(self._on_translation_error)
        self.translation_started.emit()
        self._update_capture_loading_stage("Translating...")
        self._pool.start(worker)

    @pyqtSlot(object)
    def _on_lens_blocks_translated(self, translations_obj: object) -> None:
        is_live = self._is_live_context()
        translations = list(translations_obj) if isinstance(translations_obj, list) else []
        image = self._pending_lens_image
        blocks = self._pending_lens_blocks
        if image is None or not blocks:
            self.clear_capture_loading()
            self.status_idle.emit()
            return
        pairs = list(zip(blocks, [str(t) for t in translations], strict=False))
        full_translated = "\n".join(t for _b, t in pairs if t.strip()).strip()
        full_original = "\n".join(b.text for b in blocks if b.text.strip()).strip()
        self._show_lens_overlay(image, pairs, full_original, full_translated)
        if full_translated:
            self._last_translated_text = full_translated

        if self._resolve_after_flag("copy_translated_text", bool(self.settings.get("auto_copy_translated", False))) and full_translated:
            pyperclip.copy(full_translated)
        if self._resolve_after_flag("save_history", bool(self.settings.get("save_history", True))) and full_translated:
            run_id = self._pending_ocr_run_id
            ocr_records = list_ocr_images_for_run(run_id) if run_id else []
            entry = append_history(
                {
                    "from": self._task_source_lang(self._active_task_context),
                    "to": self._task_target_lang(self._active_task_context),
                    "query": full_original,
                    "result": full_translated,
                    "engine": self._task_translation_engine(self._active_task_context),
                    "ocr_run_id": run_id,
                    "ocr_image_tags": [record.tag for record in ocr_records],
                    "ocr_image_paths": [record.path for record in ocr_records],
                }
            )
            if run_id:
                link_history_to_ocr_run(run_id, entry.id)
            if self.history_window is not None:
                self.history_window.request_refresh()
            if self.ocr_images_page is not None:
                self.ocr_images_page.request_refresh()

        self._pending_history_query = ""
        self._pending_ocr_run_id = ""
        if not is_live:
            play_action_sound(self.settings, "lens_complete", task_context=self._active_task_context)
        self.lens_completed.emit(full_original, full_translated)
        self._finalize_post_task_visibility(kind="lens", original_text=full_original, translated_text=full_translated)
        self.status_idle.emit()

    @pyqtSlot(object)
    def _on_lens_vision_translated(self, result: VisionOverlayResult) -> None:
        is_live = self._is_live_context()
        image = self._pending_lens_image
        cleaned = result.full_text.strip()
        if is_live and (not result.blocks and not cleaned):
            logger.debug("Live Vision Lens skipped (no readable blocks)")
            in_capture_win = self._pending_lens_in_capture_window
            self._pending_lens_image = None
            self._pending_lens_rect = None
            self._pending_ocr_run_id = ""
            self._pending_lens_in_capture_window = False
            self._last_live_ocr_text = ""
            self._active_task_context = None
            self._task_hid_main_window = False
            self.clear_capture_loading()
            if in_capture_win and self.capture_window is not None:
                self.capture_window.clear_lens_result()
            self.status_idle.emit()
            return
        if is_live:
            self._last_live_ocr_text = cleaned
        if image is not None:
            self._show_lens_overlay(image, result.blocks, "", result.full_text)
        else:
            self.clear_capture_loading()
        if result.full_text:
            self._last_translated_text = result.full_text
        if self._resolve_after_flag("copy_translated_text", bool(self.settings.get("auto_copy_translated", False))) and result.full_text:
            pyperclip.copy(result.full_text)
        if self._resolve_after_flag("save_history", bool(self.settings.get("save_history", True))) and result.full_text:
            records = list_ocr_images_for_run(result.run_id)
            entry = append_history(
                {
                    "from": result.source_language,
                    "to": result.target_language,
                    "query": "",
                    "result": result.full_text,
                    "engine": f"{VISION_ENGINE}: {result.model}",
                    "ocr_run_id": result.run_id,
                    "ocr_image_tags": [record.tag for record in records],
                    "ocr_image_paths": [record.path for record in records],
                }
            )
            link_history_to_ocr_run(result.run_id, entry.id)
            if self.history_window is not None:
                self.history_window.request_refresh()
        if self.ocr_images_page is not None:
            self.ocr_images_page.request_refresh()
        self._pending_ocr_run_id = ""
        if not is_live:
            play_action_sound(self.settings, "lens_complete", task_context=self._active_task_context)
        self.lens_completed.emit("", result.full_text)
        self._finalize_post_task_visibility(kind="lens", original_text="", translated_text=result.full_text)
        self.status_idle.emit()

    def _show_lens_overlay(
        self,
        image: Any,
        pairs: list[tuple[OCRTextBlock, str]],
        original_text: str,
        translated_text: str,
    ) -> None:
        from screen_translate.ui.windows.lens_overlay import (
            LensOverlayWindow,
            TranslatedBlock,
            sample_region_colors,
        )

        anchor_rect = self._pending_lens_rect
        in_capture_window = self._pending_lens_in_capture_window
        self._pending_lens_image = None
        self._pending_lens_rect = None
        self._pending_lens_blocks = []
        self._pending_lens_in_capture_window = False

        blocks: list[TranslatedBlock] = []
        for blk, translated in pairs:
            bg_rgb, fg_rgb = sample_region_colors(image, blk)
            blocks.append(TranslatedBlock(blk, translated, bg_rgb, fg_rgb))

        if in_capture_window and self.capture_window is not None:
            self.capture_window.show_lens_result(
                image,
                blocks,
                original_text,
                translated_text,
                anchor_rect=anchor_rect,
                activate=not self._is_live_context(),
            )
            self.clear_capture_loading()
            return

        self._close_existing_lens_overlays()

        overlay = LensOverlayWindow(self, image, blocks, anchor_rect=anchor_rect)
        overlay.destroyed.connect(lambda _obj=None, w=overlay: self._remove_lens_overlay(w))
        self._lens_overlays.append(overlay)
        overlay.show()
        overlay.raise_()
        overlay.activateWindow()
        self.clear_capture_loading()

    def _remove_lens_overlay(self, overlay: LensOverlayWindow) -> None:
        if overlay in self._lens_overlays:
            self._lens_overlays.remove(overlay)

    @pyqtSlot(object)
    def _on_image_translated(self, result: ImageTranslation) -> None:
        """Complete one image request without sending the result through text translation.

        Its immutable context keeps history accurate if the user changes languages
        or translates typed text while the image request is running.
        """
        is_live = self._is_live_context()
        cleaned = result.text.strip()
        if is_live:
            if not cleaned or cleaned == self._last_live_ocr_text:
                logger.debug(
                    "Live Vision translation skipped (%s, chars=%d)",
                    "empty" if not cleaned else "unchanged",
                    len(cleaned),
                )
                self._active_task_context = None
                self._task_hid_main_window = False
                self.clear_capture_loading()
                self.status_idle.emit()
                return
            self._last_live_ocr_text = cleaned
        if self.settings.get("auto_copy_translated", False):
            pyperclip.copy(result.text)
        if self.settings.get("save_history", True):
            records = list_ocr_images_for_run(result.run_id)
            entry = append_history({
                "from": result.source_language, "to": result.target_language, "query": "",
                "result": result.text, "engine": f"{VISION_ENGINE}: {result.model}",
                "ocr_run_id": result.run_id,
                "ocr_image_tags": [record.tag for record in records],
                "ocr_image_paths": [record.path for record in records],
            })
            link_history_to_ocr_run(result.run_id, entry.id)
            if self.history_window is not None:
                self.history_window.request_refresh()
        if self.ocr_images_page is not None:
            self.ocr_images_page.request_refresh()
        if not is_live:
            play_action_sound(self.settings, "translate_complete", task_context=self._active_task_context)
        self._last_ocr_will_translate = True
        self.ocr_completed.emit("")  # There is no separate transcription in direct-image mode.
        self._last_ocr_will_translate = False
        self.translation_completed.emit(result.text)
        if is_live:
            self._active_task_context = None
            self._task_hid_main_window = False
        self.clear_capture_loading()
        self.status_idle.emit()

    @pyqtSlot(str)
    def _on_ocr_done(self, text: str) -> None:
        """Handle successful OCR result.

        Args:
            text: Recognised text.
        """
        is_live = self._is_live_context()

        replace_nl: bool = self.settings.get("replaceNewLine", True)
        replacer: str = self.settings.get("replaceNewLineWith", " ")
        if replace_nl and replacer != "\n":
            text = text.replace("\n", replacer)

        cleaned = text.strip()
        if is_live:
            if not cleaned or cleaned == self._last_live_ocr_text:
                logger.debug(
                    "Live OCR skipped (%s, chars=%d)",
                    "empty" if not cleaned else "unchanged",
                    len(cleaned),
                )
                self._pending_ocr_translate = True
                self._pending_ocr_grab_result = False
                self._pending_ocr_mode = "translate"
                self._pending_ocr_run_id = ""
                self._active_task_context = None
                self._task_hid_main_window = False
                self.clear_capture_loading()
                self.status_idle.emit()
                return
            self._last_live_ocr_text = cleaned

        if self._resolve_after_flag("copy_ocr_text", bool(self.settings.get("auto_copy_captured", False))):
            pyperclip.copy(text)

        alert: bool = (not is_live) and (not self.settings.get("supress_no_text_alert", True))
        if alert and not cleaned:
            self._show_info(
                "No Text Detected", "No text was found in the selected region."
            )

        was_ocr_only = not self._pending_ocr_translate
        effective_backend = self._task_translation_engine(self._active_task_context)
        should_translate = (not was_ocr_only) and effective_backend != "None"
        is_grab_result = self._pending_ocr_grab_result
        self._pending_ocr_translate = True
        self._last_ocr_will_translate = bool(should_translate and cleaned)
        logger.debug(
            "OCR post-processing: chars=%d should_translate=%s grab_result=%s ocr_only=%s live=%s",
            len(text),
            should_translate,
            is_grab_result,
            was_ocr_only,
            is_live,
        )

        if not is_live:
            play_action_sound(self.settings, "ocr_complete", task_context=self._active_task_context)

        if not is_grab_result:
            self.ocr_completed.emit(text)
        self.status_idle.emit()
        if self.ocr_images_page is not None:
            self.ocr_images_page.request_refresh()

        # Auto-translate if not in OCR-only mode
        if should_translate and text.strip():
            self._pending_history_query = text
            self.run_translation(text)
        else:
            pending_mode = self._pending_ocr_mode
            self._pending_ocr_mode = "translate"
            if is_grab_result and text.strip():
                pyperclip.copy(text)
                if not is_live:
                    play_action_sound(
                        self.settings,
                        "copy",
                        task_context=self._active_task_context,
                    )
            self._finalize_post_task_visibility(
                kind=(
                    "grab_ocr"
                    if pending_mode == "grab_ocr"
                    else ("grab_result" if is_grab_result else "ocr_only")
                ),
                original_text=text,
                translated_text="",
            )
            self._pending_ocr_grab_result = False
            self._pending_ocr_run_id = ""
            self.clear_capture_loading()

    @pyqtSlot(str)
    def _on_ocr_error(self, error: str) -> None:
        is_live = self._is_live_context()
        if not is_live:
            play_action_sound(self.settings, "error", task_context=self._active_task_context)
        self._pending_ocr_run_id = ""
        self._pending_ocr_translate = True
        self._last_ocr_will_translate = False
        self._pending_ocr_grab_result = False
        self._pending_ocr_mode = "translate"
        self._active_task_context = None
        self._task_hid_main_window = False
        self._pending_lens_image = None
        self._pending_lens_rect = None
        self._pending_lens_blocks = []
        self._pending_lens_in_capture_window = False
        self.clear_capture_loading()
        self._report_ocr_error(error, suppress_modal=is_live)

    @pyqtSlot(str)
    def _report_ocr_error(self, error: str, *, suppress_modal: bool = False) -> None:
        """Handle OCR failure.

        Args:
            error: Error message string.
            suppress_modal: If True (e.g. live monitoring), emit failure without modal alerts.
        """
        logger.error("OCR failed: %s", error)
        self.ocr_failed.emit(error)
        self.status_idle.emit()
        if self.ocr_images_page is not None:
            self.ocr_images_page.request_refresh()
        if suppress_modal:
            return
        if "Tesseract is not installed" in error or "Tesseract is not in your PATH" in error:
            from screen_translate.core.ocr.tesseract import (
                _platform_install_instructions,
            )

            self._show_critical("Tesseract Not Found", _platform_install_instructions())
        else:
            self._show_critical("OCR Error", error)

    # ------------------------------------------------------------------
    # Async translation
    # ------------------------------------------------------------------

    def run_translation(self, text: str) -> None:
        """Translate *text* asynchronously using the active backend.

        Args:
            text: Text to translate.
        """
        request = self._build_translation_request(text)
        if request is None:
            self.clear_capture_loading()
            return

        worker = _TranslationWorker(
            request.backend,
            request.text,
            request.source_lang,
            request.target_lang,
        )
        worker.signals.finished.connect(self._on_translation_done)
        worker.signals.error.connect(self._on_translation_error)
        self.translation_started.emit()
        self._update_capture_loading_stage("Translating...")
        self.status_busy.emit()
        self._pool.start(worker)

    def _build_translation_request(self, text: str) -> _TranslationRequest | None:
        """Validate the current translation request against backend capabilities."""
        backend_name = self._task_translation_engine(self._active_task_context)
        backend = self._backends.get(backend_name)
        if backend is None:
            logger.warning("No translation backend active (%s)", backend_name)
            return None
        if not self.ensure_backend_ready(backend_name):
            self._show_warning(
                "LibreTranslate Unavailable",
                "The managed local LibreTranslate server could not be started. "
                "Please run setup again or review the local install settings.",
            )
            return None

        supported_languages = backend.available_languages()
        if not supported_languages:
            self._show_warning(
                "Languages Unavailable",
                f"{backend_name} could not load its supported languages.",
            )
            return None

        source_lang: str = self._task_source_lang(self._active_task_context)
        target_lang: str = self._task_target_lang(self._active_task_context)

        if source_lang and source_lang not in supported_languages:
            adjusted_source = (
                "auto" if "auto" in supported_languages else supported_languages[0]
            )
            logger.debug(
                "Adjusted unsupported source language for %s: %s -> %s",
                backend_name,
                source_lang,
                adjusted_source,
            )
            source_lang = adjusted_source
            if not (self._active_task_context and self._active_task_context.get("override_languages")):
                self.settings.set("sourceLang", source_lang)

        target_candidates = [
            lang for lang in supported_languages if lang not in {"auto", "Auto"}
        ]
        if target_lang not in target_candidates:
            if not target_candidates:
                self._show_warning(
                    "No Target Language",
                    f"{backend_name} did not provide any target languages.",
                )
                return None
            adjusted_target = target_candidates[0]
            logger.debug(
                "Adjusted unsupported target language for %s: %s -> %s",
                backend_name,
                target_lang,
                adjusted_target,
            )
            target_lang = adjusted_target
            if not (self._active_task_context and self._active_task_context.get("override_languages")):
                self.settings.set("targetLang", target_lang)

        return _TranslationRequest(
            backend=backend,
            text=text,
            source_lang=source_lang,
            target_lang=target_lang,
        )

    @pyqtSlot(str)
    def _on_translation_done(self, result: str) -> None:
        """Handle successful translation result.

        Args:
            result: Translated text.
        """
        is_grab_result = self._pending_ocr_grab_result
        self._pending_ocr_grab_result = False
        self._last_translated_text = result

        copy_default = True if is_grab_result else bool(self.settings.get("auto_copy_translated", False))
        copied = self._resolve_after_flag("copy_translated_text", copy_default)
        if copied:
            pyperclip.copy(result)

        saved_history = self._resolve_after_flag("save_history", bool(self.settings.get("save_history", True)))
        logger.debug(
            "Translation post-processing: output_chars=%d grab_result=%s copied=%s save_history=%s",
            len(result),
            is_grab_result,
            copied,
            saved_history,
        )
        if saved_history:
            run_id = self._pending_ocr_run_id
            ocr_records = list_ocr_images_for_run(run_id) if run_id else []
            entry = append_history(
                {
                    "from": self._task_source_lang(self._active_task_context),
                    "to": self._task_target_lang(self._active_task_context),
                    "query": self._pending_history_query,
                    "result": result,
                    "engine": self._task_translation_engine(self._active_task_context),
                    "ocr_run_id": run_id,
                    "ocr_image_tags": [record.tag for record in ocr_records],
                    "ocr_image_paths": [record.path for record in ocr_records],
                }
            )
            if run_id:
                link_history_to_ocr_run(run_id, entry.id)
            if self.history_window is not None:
                self.history_window.request_refresh()
            if self.ocr_images_page is not None:
                self.ocr_images_page.request_refresh()
        query_text = self._pending_history_query
        self._pending_history_query = ""
        self._pending_ocr_run_id = ""

        if not self._is_live_context():
            play_action_sound(self.settings, "translate_complete", task_context=self._active_task_context)

        pending_mode = self._pending_ocr_mode
        self._pending_ocr_mode = "translate"
        if is_grab_result:
            self._finalize_post_task_visibility(kind="grab_result", original_text=query_text, translated_text=result)
        else:
            self.translation_completed.emit(result)
            if (
                pending_mode == "translate_only"
                and self.result_window is not None
                and self.should_show_result_after_capture()
                and result.strip()
            ):
                self.result_window.setVisible(True)
                self.raise_detached_windows()
            self._active_task_context = None
            self._task_hid_main_window = False
        self.clear_capture_loading()
        self.status_idle.emit()

    @pyqtSlot(str)
    def _on_translation_error(self, error: str) -> None:
        """Handle translation failure.

        Args:
            error: Error message string.
        """
        is_live = self._is_live_context()
        logger.error("Translation failed: %s", error)
        if not is_live:
            play_action_sound(self.settings, "error", task_context=self._active_task_context)
        self.translation_failed.emit(error)
        self.clear_capture_loading()
        self.status_idle.emit()
        self._pending_history_query = ""
        self._pending_ocr_run_id = ""
        self._pending_ocr_grab_result = False
        self._pending_ocr_mode = "translate"
        self._active_task_context = None
        self._task_hid_main_window = False
        if not is_live:
            self._show_critical("Translation Error", error)

    # ------------------------------------------------------------------
    # Text-only translation (no OCR)
    # ------------------------------------------------------------------

    def translate_text(
        self, text: str, *, allow_ocr_only_fallback: bool = False
    ) -> None:
        """Translate typed text (no OCR) using the active backend.

        Args:
            text: Text entered by the user.
            allow_ocr_only_fallback: When True and OCR-only mode (``"None"``) is
                enabled, translate using :meth:`preferred_translation_backend_name`
                without disabling OCR-only mode.
        """
        if not text.strip():
            return
        logger.debug("Manual text translation requested (chars=%d, active_backend=%s)", len(text), self._active_backend_name)
        if self._active_backend_name == "None":
            if not allow_ocr_only_fallback:
                self._show_warning(
                    "No Engine Selected", "Please select a translation engine first."
                )
                return
            fallback_engine = self.preferred_translation_backend_name()
            if not fallback_engine:
                self._show_warning(
                    "No Engine Selected", "Please select a translation engine first."
                )
                return
            ctx = dict(self._active_task_context) if self._active_task_context else {}
            if not (ctx.get("override_languages") and str(ctx.get("translation_engine", "")).strip()):
                ctx["override_languages"] = True
                ctx["translation_engine"] = fallback_engine
                self._active_task_context = ctx
        self._pending_history_query = text
        self.run_translation(text)

    def _task_source_lang(self, ctx: dict[str, Any] | None) -> str:
        if ctx and ctx.get("override_languages") and str(ctx.get("source_lang", "")).strip():
            return str(ctx["source_lang"]).strip()
        return str(self.settings.get("sourceLang", "auto"))

    def _task_target_lang(self, ctx: dict[str, Any] | None) -> str:
        if ctx and ctx.get("override_languages") and str(ctx.get("target_lang", "")).strip():
            return str(ctx["target_lang"]).strip()
        return str(self.settings.get("targetLang", "en"))

    def _task_translation_engine(self, ctx: dict[str, Any] | None) -> str:
        if ctx and ctx.get("override_languages") and str(ctx.get("translation_engine", "")).strip():
            return str(ctx["translation_engine"]).strip()
        return self._active_backend_name

    def _task_ocr_engine(self, ctx: dict[str, Any] | None) -> str:
        if ctx and ctx.get("override_languages") and str(ctx.get("ocr_engine", "")).strip():
            return str(ctx["ocr_engine"]).strip()
        return ""

    def _resolve_after_flag(
        self,
        key: str,
        default_val: bool,
        *,
        task_context: dict[str, Any] | None = None,
    ) -> bool:
        ctx = task_context if task_context is not None else self._active_task_context
        if ctx and ctx.get("override_after_capture"):
            val = str(ctx.get(key, "default")).lower()
            if val == "yes":
                return True
            if val == "no":
                return False
        return default_val

    def _resolve_visibility_flag(
        self,
        key: str,
        default_val: bool,
        *,
        task_context: dict[str, Any] | None = None,
    ) -> bool:
        ctx = task_context if task_context is not None else self._active_task_context
        if ctx and ctx.get("override_visibility"):
            val = str(ctx.get(key, "default")).lower()
            if val == "yes":
                return True
            if val == "no":
                return False
        return default_val

    def should_update_main_window(self) -> bool:
        return self._resolve_visibility_flag("update_main_window", True)

    def should_restore_main_after_capture(self) -> bool:
        return self._resolve_visibility_flag(
            "restore_main_after",
            bool(self.settings.get("hide_mw_on_cap", False)) and self._task_hid_main_window,
        )

    def should_show_query_after_capture(self) -> bool:
        return self._resolve_visibility_flag(
            "show_query_after",
            bool(self.settings.get("show_query_window_after_capture", True)),
        )

    def should_show_result_after_capture(self) -> bool:
        return self._resolve_visibility_flag(
            "show_result_after",
            self._last_ocr_will_translate
            and bool(self.settings.get("show_result_window_after_capture", True)),
        )

    def _apply_pre_capture_visibility(self, task_context: dict[str, Any] | None = None) -> None:
        self._task_hid_main_window = False
        self._snip_hidden_main_window = False
        self._snip_hidden_query_window = False
        self._snip_hidden_result_window = False
        hide_mw = self._resolve_visibility_flag(
            "hide_main_on_capture",
            bool(self.settings.get("hide_mw_on_cap", False)),
            task_context=task_context,
        )
        if hide_mw and self.main_window is not None and self.main_window.isVisible():
            self._task_hid_main_window = True
            self._snip_hidden_main_window = True
            self.main_window.hide()

        hide_qw = self._resolve_visibility_flag(
            "hide_query_on_capture",
            bool(self.settings.get("hide_ex_qw_on_cap", True)),
            task_context=task_context,
        )
        if hide_qw and self.query_window is not None and self.query_window.isVisible():
            self._snip_hidden_query_window = True
            self.query_window.setVisible(False)
            if (qw_bar := getattr(self.query_window, "_controls_bar", None)) is not None:
                qw_bar.hide()

        hide_rw = self._resolve_visibility_flag(
            "hide_result_on_capture",
            bool(self.settings.get("hide_ex_resw_on_cap", True)),
            task_context=task_context,
        )
        if hide_rw and self.result_window is not None and self.result_window.isVisible():
            self._snip_hidden_result_window = True
            self.result_window.setVisible(False)
            if (rw_bar := getattr(self.result_window, "_controls_bar", None)) is not None:
                rw_bar.hide()

    def _finalize_post_task_visibility(
        self,
        *,
        kind: str,
        original_text: str,
        translated_text: str,
    ) -> None:
        ctx = self._active_task_context
        try:
            if self._resolve_visibility_flag("update_main_window", True, task_context=ctx):
                if self.main_window is not None:
                    if original_text:
                        self.main_window.tb_query.setPlainText(original_text)
                    if translated_text:
                        self.main_window.tb_result.setPlainText(translated_text)
                if self.query_window is not None and original_text:
                    self.query_window.set_text(original_text)
                if self.result_window is not None and translated_text:
                    self.result_window.set_text(translated_text)

            default_show = kind not in {
                "lens",
                "grab_ocr",
                "grab_result",
                "copy_image",
                "save_image",
            }
            default_show_query = default_show and kind != "translate_only"
            default_show_result = default_show and kind != "ocr_only"
            if self._resolve_visibility_flag(
                "restore_main_after",
                default_show and self._task_hid_main_window,
                task_context=ctx,
            ):
                if self.main_window is not None:
                    self.main_window.show_and_raise()

            if self.query_window is not None and self._resolve_visibility_flag(
                "show_query_after",
                True
                if kind == "ocr_only"
                else (
                    default_show_query
                    and bool(self.settings.get("show_query_window_after_capture", True))
                ),
                task_context=ctx,
            ):
                self.query_window.setVisible(bool(original_text.strip()))

            if self.result_window is not None and self._resolve_visibility_flag(
                "show_result_after",
                True
                if kind == "translate_only"
                else (
                    default_show_result
                    and bool(self.settings.get("show_result_window_after_capture", True))
                ),
                task_context=ctx,
            ):
                self.result_window.setVisible(bool(translated_text.strip()) or default_show_result)
            self.raise_detached_windows()
        finally:
            self._active_task_context = None
            self._task_hid_main_window = False
            self._last_ocr_will_translate = False

    def raise_detached_windows(self) -> None:
        """Keep visible Query and Result windows stacked above the Capture window."""
        for win in (self.query_window, self.result_window):
            if win is None:
                continue
            try:
                if win.isVisible() and (
                    not hasattr(win, "is_always_on_top") or win.is_always_on_top()
                ):
                    if hasattr(win, "raise_topmost"):
                        win.raise_topmost(activate=False)
                    else:
                        win.raise_()
            except RuntimeError:
                pass

    def grab_latest_result_to_clipboard(self) -> str:
        """Copy the latest translated result to the clipboard without running OCR."""
        text = self._last_translated_text.strip()
        if not text and self.main_window is not None:
            text = self.main_window.tb_result.toPlainText().strip()
        if not text and self.result_window is not None:
            text = self.result_window._text.strip()
        if text:
            pyperclip.copy(text)
            play_action_sound(self.settings, "copy", task_context=self._active_task_context)
        return text

    def _ensure_quick_translate_popup(self) -> QuickTranslatePopup:
        """Lazily create the QTranslate-style floating popup window."""
        if self.quick_translate_popup is None:
            from screen_translate.ui.windows.quick_translate_popup import (
                QuickTranslatePopup,
            )

            self.quick_translate_popup = QuickTranslatePopup(self)
        return self.quick_translate_popup

    def _ensure_dictionary_popup(self) -> DictionaryPopup:
        """Lazily create the floating Dictionary popover window."""
        if self.dictionary_popup is None:
            from screen_translate.ui.windows.dictionary_popup import DictionaryPopup

            self.dictionary_popup = DictionaryPopup(self)
        return self.dictionary_popup

    def record_captured_image(self, pil_image: Any, *, label: str = "Capture") -> None:
        """Remember the latest captured image and keep a bounded session gallery list."""
        if pil_image is None:
            return
        self._last_captured_image = pil_image
        if self._recent_captures and self._recent_captures[0][1] is pil_image:
            return
        stamp = datetime.now().strftime("%H:%M:%S")
        self._recent_captures.insert(0, (f"{label} ({stamp})", pil_image))
        if len(self._recent_captures) > 8:
            del self._recent_captures[8:]

    @property
    def last_captured_image(self) -> Any:
        """Return the most recently captured PIL image from OCR or Lens flows."""
        return self._last_captured_image

    @property
    def recent_captures(self) -> list[tuple[str, Any]]:
        """Return recent ``(label, pil_image)`` captures from this session, newest first."""
        return list(self._recent_captures)

    def _prewarm_dictionary_popup(self) -> None:
        try:
            self._ensure_dictionary_popup().prewarm_surface()
        except Exception:
            logger.debug("Dictionary popup prewarm failed", exc_info=True)

    def warmup_dictionary(self) -> None:
        """Warm the DictionaryPopup surface first, then preload dictionary tokenizers off-thread."""
        if not bool(self.settings.get("perf_preload_on_startup", True)):
            return
        from screen_translate.core.dictionary import warmup_dictionary_tokenizers

        class _WarmupJob(QRunnable):
            def run(self) -> None:
                try:
                    warmup_dictionary_tokenizers()
                except Exception:
                    logger.debug("Dictionary tokenizer warmup failed", exc_info=True)

        QTimer.singleShot(80, self._prewarm_dictionary_popup)
        QTimer.singleShot(300, lambda: self._pool.start(_WarmupJob()))

    def dictionary_hover_mode(self) -> bool:
        """Return whether hover-underline single-click dictionary mode is enabled."""
        return bool(self.settings.get("dictionary_hover_mode", True))

    def set_dictionary_hover_mode(self, enabled: bool) -> None:
        """Persist and synchronize dictionary hover mode across all open windows."""
        flag = bool(enabled)
        self.settings.set("dictionary_hover_mode", flag)
        if self.main_window is not None and hasattr(self.main_window, "sync_dictionary_hover_mode"):
            self.main_window.sync_dictionary_hover_mode(flag)
        if self.capture_window is not None and hasattr(self.capture_window, "sync_dictionary_hover_mode"):
            self.capture_window.sync_dictionary_hover_mode(flag)
        for win in (self.query_window, self.result_window, self.quick_translate_popup):
            if win is not None and hasattr(win, "sync_dictionary_hover_mode"):
                win.sync_dictionary_hover_mode(flag)

    def lookup_dictionary_word(
        self,
        word: str,
        *,
        language: str = "auto",
        anchor_pos: Any = None,
        allow_language_change: bool = False,
        sentence: str = "",
        image: Any = None,
        image_path: str = "",
        tags: str = "",
    ) -> bool:
        """Open the floating Dictionary popup for *word*."""
        cleaned = word.strip()
        if not cleaned:
            return False
        popup = self._ensure_dictionary_popup()
        popup.lookup(
            cleaned,
            language=language,
            anchor_pos=anchor_pos,
            allow_language_change=allow_language_change,
            sentence=sentence,
            image=image,
            image_path=image_path,
            tags=tags,
        )
        return True

    def _hide_selection_popups_for_grab(self) -> bool:
        """Hide visible selection popups before grabbing text so focus returns to the target app."""
        hid_any = False
        for popup in (self.quick_translate_popup, self.dictionary_popup):
            if popup is not None and popup.isVisible():
                popup.hide()
                hid_any = True
        if hid_any:
            QApplication.processEvents()
        return hid_any

    def _grab_selected_text_async(self, callback: Any) -> None:
        """Capture currently selected text from the active app and invoke *callback(text)*."""
        from screen_translate.core.selection_grab import SelectionGrabber

        delay_ms = max(0, int(getattr(self, "_pending_grab_delay_ms", 0)))
        self._pending_grab_delay_ms = 0

        prev_clip: str | None = None
        if self._selection_grabber is not None:
            prev_grabber = self._selection_grabber
            self._selection_grabber = None
            if hasattr(prev_grabber, "cancel"):
                prev_clip = prev_grabber.cancel()
            prev_grabber.deleteLater()

        grabber = SelectionGrabber(self, initial_previous_clipboard=prev_clip)
        self._selection_grabber = grabber

        def _on_captured(captured_text: str) -> None:
            if self._selection_grabber is not grabber:
                grabber.deleteLater()
                return
            self._selection_grabber = None
            grabber.deleteLater()
            callback(captured_text)

        grabber.captured.connect(_on_captured)
        if delay_ms > 0:
            QTimer.singleShot(
                delay_ms,
                lambda g=grabber: g.grab() if self._selection_grabber is g else None,
            )
        else:
            grabber.grab()

    def quick_translate_selection(
        self,
        *,
        text: str | None = None,
        anchor_pos: Any = None,
        task_context: dict[str, Any] | None = None,
    ) -> bool:
        """Grab selected text (or use *text*) and translate it in the floating QTranslate popup."""
        from PyQt6.QtGui import QCursor

        logger.info("Triggering Quick Translate selection (has_inline_text=%s)", text is not None)
        pos = anchor_pos if anchor_pos is not None else QCursor.pos()
        src_override = (
            str(task_context.get("source_lang", "")).strip() or None
            if task_context and task_context.get("override_languages")
            else None
        )
        tgt_override = (
            str(task_context.get("target_lang", "")).strip() or None
            if task_context and task_context.get("override_languages")
            else None
        )
        eng_override = (
            str(task_context.get("translation_engine", "")).strip() or None
            if task_context and task_context.get("override_languages")
            else None
        )

        was_popup_visible = bool(
            self.quick_translate_popup is not None
            and self.quick_translate_popup.isVisible()
        )

        def _show(captured: str) -> None:
            if (
                self.dictionary_popup is not None
                and self.dictionary_popup.isVisible()
                and not getattr(self.dictionary_popup, "_pinned", False)
            ):
                self.dictionary_popup.hide()
            popup = self._ensure_quick_translate_popup()
            popup.show_for_text(
                captured,
                anchor_pos=pos,
                source_lang=src_override,
                target_lang=tgt_override,
                engine=eng_override,
                fallback_to_previous=was_popup_visible,
            )
            play_action_sound(self.settings, "quick_translate", task_context=task_context)

        if text is not None:
            _show(text)
            return True

        hid_any = self._hide_selection_popups_for_grab()
        self._pending_grab_delay_ms = 40 if hid_any else 0
        self._grab_selected_text_async(_show)
        return True

    def send_selection_to_main_window(
        self,
        *,
        text: str | None = None,
        task_context: dict[str, Any] | None = None,
    ) -> bool:
        """Grab selected text (or use *text*), populate the Main Window, and translate it."""
        logger.info("Sending selected text to Main Window (has_inline_text=%s)", text is not None)

        def _deliver(captured: str) -> None:
            if (
                self.quick_translate_popup is not None
                and self.quick_translate_popup.isVisible()
                and not getattr(self.quick_translate_popup, "_pinned", False)
            ):
                self.quick_translate_popup.hide()
            cleaned = captured.strip()
            if self.main_window is not None:
                if hasattr(self.main_window, "show_translate_page"):
                    self.main_window.show_translate_page()
                else:
                    self.main_window.show_and_raise()
                if cleaned:
                    self.main_window.tb_query.setPlainText(cleaned)
            if cleaned:
                if task_context and task_context.get("override_languages"):
                    self._active_task_context = dict(task_context)
                self.translate_text(cleaned, allow_ocr_only_fallback=True)

        if text is not None:
            _deliver(text)
            return True

        hid_any = self._hide_selection_popups_for_grab()
        self._pending_grab_delay_ms = 40 if hid_any else 0
        self._grab_selected_text_async(_deliver)
        return True

    def send_selection_to_dictionary(
        self,
        *,
        text: str | None = None,
        anchor_pos: Any = None,
        task_context: dict[str, Any] | None = None,
    ) -> bool:
        """Grab selected text (or use *text*), detect its language, and open Dictionary popup."""
        from PyQt6.QtGui import QCursor

        from screen_translate.core.dictionary import detect_word_language, normalize_dict_lang

        logger.info("Sending selected text to Dictionary (has_inline_text=%s)", text is not None)
        pos = anchor_pos if anchor_pos is not None else QCursor.pos()
        src_override = (
            str(task_context.get("source_lang", "")).strip()
            if task_context and task_context.get("override_languages")
            else ""
        )

        def _deliver(captured: str) -> None:
            if (
                self.quick_translate_popup is not None
                and self.quick_translate_popup.isVisible()
                and not getattr(self.quick_translate_popup, "_pinned", False)
            ):
                self.quick_translate_popup.hide()
            cleaned = captured.strip()
            if not cleaned:
                self._ensure_dictionary_popup().show_empty_hint(
                    "No selected text was captured. Highlight a word in any application and press the shortcut again.",
                    anchor_pos=pos,
                )
                return

            preferred_lang = str(self.settings.get("sourceLang", "") or "")
            if src_override and normalize_dict_lang(src_override) != "auto":
                lang = normalize_dict_lang(src_override)
            else:
                lang = detect_word_language(cleaned, preferred_lang=preferred_lang)
            logger.debug(
                "Detected dictionary language for selection: lang=%s override=%r pref=%r",
                lang,
                src_override,
                preferred_lang,
            )
            self.lookup_dictionary_word(
                cleaned,
                language=lang,
                anchor_pos=pos,
                allow_language_change=True,
            )
            play_action_sound(self.settings, "quick_translate", task_context=task_context)

        if text is not None:
            _deliver(text)
            return True

        hid_any = self._hide_selection_popups_for_grab()
        self._pending_grab_delay_ms = 40 if hid_any else 0
        self._grab_selected_text_async(_deliver)
        return True

    def open_translation_in_main_window(
        self,
        source_text: str,
        translated_text: str,
        *,
        source_lang: str | None = None,
        target_lang: str | None = None,
        engine: str | None = None,
    ) -> None:
        """Transfer an already-translated pair into Main Window's Translate page without re-querying."""
        src_clean = source_text.strip()
        res_clean = translated_text.strip()

        state_changed = False
        if source_lang:
            self.settings.set("sourceLang", source_lang)
            state_changed = True
        if target_lang:
            self.settings.set("targetLang", target_lang)
            state_changed = True
        if engine and (engine == "None" or engine in self._backends):
            if engine != "None" and self.is_translation_disabled():
                self.settings.set("last_translation_engine", engine)
            else:
                self.set_active_backend(engine)
            state_changed = True

        mw = self.main_window
        if mw is not None:
            if state_changed and hasattr(mw, "_restore_state"):
                mw._restore_state()
            if hasattr(mw, "show_translate_page"):
                mw.show_translate_page()
            else:
                mw.show_and_raise()
            if src_clean:
                mw.tb_query.setPlainText(src_clean)
            if res_clean:
                mw.tb_result.setPlainText(res_clean)

        if res_clean:
            self._last_translated_text = res_clean
        elif src_clean:
            # Only trigger a translation if we don't already have a result.
            self.translate_text(src_clean, allow_ocr_only_fallback=True)

    def run_custom_task(
        self,
        task_def: dict[str, Any],
        *,
        initial_image: Any = None,
        anchor_rect: QRect | None = None,
        task_context: dict[str, Any] | None = None,
    ) -> bool:
        """Execute a multi-step Custom Task pipeline asynchronously."""
        from screen_translate.core.custom_tasks import CustomTaskRunner

        runner = CustomTaskRunner(
            self,
            task_def,
            initial_image=initial_image,
            anchor_rect=anchor_rect,
            task_context=task_context,
            parent=self,
        )
        self._active_custom_runners.append(runner)

        def _cleanup(_ok: bool, _msg: str, r: Any = runner) -> None:
            if r in self._active_custom_runners:
                self._active_custom_runners.remove(r)
            r.deleteLater()

        runner.finished.connect(_cleanup)
        runner.start()
        return True

    def sync_preset_auto_switch(self) -> None:
        """Start or stop background foreground-window polling for Capture Preset auto-switching."""
        from PyQt6.QtGui import QGuiApplication

        from screen_translate.config.capture_presets import load_capture_presets

        self._last_auto_switch_sig = None
        enabled = bool(self.settings.get("capture_preset_auto_switch", False))
        has_rules = any(p.window_match.strip() for p in load_capture_presets(self.settings))
        is_desktop = sys.platform == "win32" and QGuiApplication.platformName() not in {"offscreen", "minimal"}
        if enabled and has_rules and is_desktop:
            if not self._preset_watch_timer.isActive():
                self._preset_watch_timer.start()
        else:
            self._preset_watch_timer.stop()

    def _on_preset_watch_tick(self) -> None:
        self._check_foreground_window_preset()

    def _check_foreground_window_preset(self, info: Any = None) -> bool:
        """Switch active Capture Preset if the foreground window matches a saved rule."""
        from screen_translate.config.capture_presets import load_capture_presets, preset_matches_window
        from screen_translate.core.window_watcher import get_foreground_window_info

        if not bool(self.settings.get("capture_preset_auto_switch", False)):
            return False
        if self.capture_window is None or self.ocr.busy:
            return False
        fg = info if info is not None else get_foreground_window_info()
        if fg is None or int(getattr(fg, "pid", 0)) == os.getpid():
            return False
        title = str(getattr(fg, "title", "") or "")
        proc = str(getattr(fg, "process_name", "") or "")
        presets = [p for p in load_capture_presets(self.settings) if p.window_match.strip()]
        if not presets:
            return False
        match = next((p for p in presets if preset_matches_window(p, title, proc)), None)
        if match is None:
            return False
        if match.id == self.capture_window.active_preset_id():
            return False
        sig = (int(getattr(fg, "pid", 0)), title, match.id)
        if sig == self._last_auto_switch_sig:
            return False
        self._last_auto_switch_sig = sig
        return bool(self.capture_window.apply_capture_preset(match, preserve_focus=True))

    def execute_task_binding(self, binding: dict[str, Any]) -> bool:
        """Execute a hotkey task binding with its custom workflow overrides."""
        from screen_translate.config.capture_presets import CAPTURE_PRESET_ACTION, load_capture_presets
        from screen_translate.ui.hotkeys import (
            binding_task_settings,
            find_custom_action,
            is_custom_action_id,
        )

        action = str(binding.get("action", "snip")).strip()
        task_settings = binding_task_settings(binding)
        logger.info("Executing task binding: action=%s", action)

        if action.startswith(CAPTURE_PRESET_ACTION):
            ident = action.removeprefix(CAPTURE_PRESET_ACTION)
            preset = next((p for p in load_capture_presets(self.settings) if p.id == ident), None)
            return bool(preset and self.capture_window is not None and self.capture_window.apply_capture_preset(preset))

        if action == "capture_preset_switch":
            if self.capture_window is not None and hasattr(self.capture_window, "show_presets_menu"):
                self.capture_window.show_presets_menu(at_cursor=True)
                return True
            return False

        if action == "capture_preset_cycle":
            if self.capture_window is not None and hasattr(self.capture_window, "cycle_next_preset"):
                return bool(self.capture_window.cycle_next_preset())
            return False

        if is_custom_action_id(action):
            custom = find_custom_action(self.settings, action)
            if custom is None:
                return False
            return self.run_custom_task(custom)

        if action == "show_main":
            if self.main_window is not None:
                self.main_window.show_and_raise()
                play_action_sound(self.settings, "window_toggle", task_context=task_settings)
                return True
            return False

        if action == "toggle_main":
            if self.main_window is not None:
                if self.main_window.isVisible() and not self.main_window.isMinimized():
                    self.main_window.hide()
                else:
                    self.main_window.show_and_raise()
                play_action_sound(self.settings, "window_toggle", task_context=task_settings)
                return True
            return False

        if action == "capture_toggle":
            if self.capture_window is not None:
                if self.capture_window.isVisible():
                    self.capture_window.hide()
                else:
                    self.capture_window.refresh_appearance()
                    self.capture_window.show()
                    self.capture_window.raise_()
                play_action_sound(self.settings, "window_toggle", task_context=task_settings)
                return True
            return False

        if action in {"capture_live_toggle", "capture_live_capture", "capture_live_lens"}:
            if self.capture_window is None:
                return False
            requested_mode: str | None = None
            if action == "capture_live_capture":
                requested_mode = "translate"
            elif action == "capture_live_lens":
                requested_mode = "lens"
            elif task_settings.get("override_after_capture"):
                override_act = str(task_settings.get("after_capture_action", "")).strip()
                if override_act in {"translate", "lens", "ocr_only"}:
                    requested_mode = override_act

            if self.capture_window.is_live_monitoring():
                if requested_mode is not None and self.capture_window.live_output_mode() != requested_mode:
                    self.capture_window.set_live_output_mode(requested_mode)
                    play_action_sound(self.settings, "window_toggle", task_context=task_settings)
                    return True
                self.capture_window.set_live_monitoring(False)
                play_action_sound(self.settings, "window_toggle", task_context=task_settings)
                return True

            if reason := self.capture_unavailable_reason():
                self.notify_capture_unavailable(reason)
                return False
            if requested_mode is not None:
                self.capture_window.set_live_output_mode(requested_mode)
            if not self.capture_window.isVisible():
                self.capture_window.refresh_appearance()
                self.capture_window.show()
                self.capture_window.raise_()
            self.capture_window.set_live_monitoring(True)
            if self.capture_window.is_live_monitoring():
                play_action_sound(self.settings, "window_toggle", task_context=task_settings)
            return self.capture_window.is_live_monitoring()

        if action == "capture_live_mode_toggle":
            current = str(self.settings.get("capture_window_live_output_mode", "translate")).strip()
            next_mode = "lens" if current != "lens" else "translate"
            if self.capture_window is not None:
                self.capture_window.set_live_output_mode(next_mode)
            else:
                self.settings.set("capture_window_live_output_mode", next_mode)
            play_action_sound(self.settings, "window_toggle", task_context=task_settings)
            return True

        if action == "mask_toggle":
            if self.mask_window is not None:
                if self.mask_window.isVisible() and not self.mask_window.isMinimized():
                    self.mask_window.hide()
                else:
                    self.mask_window.refresh_from_settings()
                    self.mask_window.show_and_raise()
                play_action_sound(self.settings, "window_toggle", task_context=task_settings)
                return True
            return False

        if action == "grab_result":
            copied = self.grab_latest_result_to_clipboard()
            if task_settings.get("override_visibility"):
                self._active_task_context = task_settings
                self._finalize_post_task_visibility(kind="grab_result", original_text="", translated_text=copied)
            return bool(copied)

        if action == "quick_translate":
            return self.quick_translate_selection(task_context=task_settings)

        if action == "send_selection_to_main":
            return self.send_selection_to_main_window(task_context=task_settings)

        if action == "send_selection_to_dictionary":
            return self.send_selection_to_dictionary(task_context=task_settings)

        if task_settings.get("override_after_capture"):
            direct_mode = "menu" if task_settings.get("show_quick_menu", False) else str(
                task_settings.get("after_capture_action", "translate")
            )
        else:
            direct_mode = {
                "snip": "menu",
                "snip_translate": "translate",
                "snip_lens": "lens",
                "snip_ocr": "ocr_only",
                "capture": "translate",
                "capture_lens": "lens",
                "capture_ocr": "ocr_only",
                "capture_grab": "grab_result",
            }.get(action, str(task_settings.get("after_capture_action", "translate")))

        if action in {"snip", "snip_translate", "snip_lens", "snip_ocr"}:
            if direct_mode != "copy_image" and not task_settings.get("ocr_engine"):
                if reason := self.capture_unavailable_reason(self._task_source_lang(task_settings)):
                    self.notify_capture_unavailable(reason)
                    return False
            self._apply_pre_capture_visibility(task_settings)
            return self.start_snip_capture(mode=direct_mode, task_context=task_settings)

        if action in {"capture", "capture_lens", "capture_ocr", "capture_grab"}:
            if not task_settings.get("ocr_engine"):
                if reason := self.capture_unavailable_reason(self._task_source_lang(task_settings)):
                    self.notify_capture_unavailable(reason)
                    return False
            self._apply_pre_capture_visibility(task_settings)
            return self.start_capture_window_ocr(
                lens=(direct_mode == "lens"),
                after_action=direct_mode,
                task_context=task_settings,
            )

        if action in {"capture_screen", "capture_monitor", "capture_region"}:
            return self._capture_rect_workflow(action, direct_mode=direct_mode, task_context=task_settings)

        return False

    def _capture_rect_workflow(
        self,
        trigger_action: str,
        *,
        direct_mode: str,
        task_context: dict[str, Any],
    ) -> bool:
        """Capture full screen, active monitor, or saved virtual region and run after-capture tasks."""
        from PyQt6.QtGui import QCursor

        from screen_translate.ui.screen_capture import capture_rect_image, virtual_desktop_geometry

        if direct_mode != "copy_image":
            if reason := self.capture_unavailable_reason(self._task_source_lang(task_context)):
                self.notify_capture_unavailable(reason)
                return False

        screen = QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()
        if trigger_action == "capture_region":
            stored = self.get_capture_region()
            if stored is None:
                return self.start_capture_region_selection()
            rect = stored
            screen = QApplication.screenAt(rect.center()) or screen
        elif trigger_action == "capture_monitor":
            if screen is None:
                return False
            rect = screen.geometry()
        else:
            if screen is None:
                return False
            rect = virtual_desktop_geometry()
            if rect.isNull():
                rect = screen.geometry()

        self._apply_pre_capture_visibility(task_context)
        QApplication.processEvents()
        run_id = new_ocr_run_id()
        logger.info(
            "Capturing rect region: trigger=%s mode=%s rect=%dx%d run_id=%s",
            trigger_action,
            direct_mode,
            rect.width(),
            rect.height(),
            run_id,
        )
        pil_image = capture_rect_image(
            rect,
            screen,
            keep_full_image=bool(self.settings.get("keep_image", True)),
            backend=str(self.settings.get("capture_backend", "Auto")),
            run_id=run_id,
        )
        if pil_image is None:
            self._active_task_context = None
            self._task_hid_main_window = False
            return False

        play_action_sound(self.settings, "capture", task_context=task_context)

        if direct_mode == "menu":
            self._show_native_snip_action_menu(pil_image, run_id, anchor_rect=rect, task_context=task_context)
        else:
            self.execute_snip_action(direct_mode, pil_image, anchor_rect=rect, run_id=run_id, task_context=task_context)
        return True

    def _hide_overlays_for_snip(self, task_context: dict[str, Any] | None = None) -> bool:
        """Hide Capture, Lens, and configured floating/main windows during snip capture."""
        self._snip_hidden_capture_window = False
        self._snip_hidden_lens_overlays.clear()
        hid_any = False

        if (
            bool(self.settings.get("hide_capture_window_on_snip", True))
            and self.capture_window is not None
            and self.capture_window.isVisible()
        ):
            self._snip_hidden_capture_window = True
            self.capture_window.hide()
            controls_bar = getattr(self.capture_window, "_controls_bar", None)
            if controls_bar is not None:
                controls_bar.hide()
            hid_any = True

        if bool(self.settings.get("hide_lens_overlay_on_snip", True)):
            for overlay in list(self._lens_overlays):
                if overlay.isVisible():
                    overlay.hide()
                    toolbar = getattr(overlay, "_toolbar", None)
                    if toolbar is not None:
                        toolbar.hide()
                    self._snip_hidden_lens_overlays.append(overlay)
                    hid_any = True

        resolver = getattr(self, "_resolve_visibility_flag", None)
        def _flag(key: str, default: bool) -> bool:
            if callable(resolver):
                return bool(resolver(key, default, task_context=task_context))
            return bool(default)

        main_win = getattr(self, "main_window", None)
        if _flag("hide_main_on_capture", bool(self.settings.get("hide_mw_on_cap", False))):
            if main_win is not None and main_win.isVisible():
                self._task_hid_main_window = True
                self._snip_hidden_main_window = True
                main_win.hide()
                hid_any = True

        query_win = getattr(self, "query_window", None)
        if _flag("hide_query_on_capture", bool(self.settings.get("hide_ex_qw_on_cap", True))):
            if query_win is not None and query_win.isVisible():
                self._snip_hidden_query_window = True
                query_win.setVisible(False)
                if (qw_bar := getattr(query_win, "_controls_bar", None)) is not None:
                    qw_bar.hide()
                hid_any = True

        result_win = getattr(self, "result_window", None)
        if _flag("hide_result_on_capture", bool(self.settings.get("hide_ex_resw_on_cap", True))):
            if result_win is not None and result_win.isVisible():
                self._snip_hidden_result_window = True
                result_win.setVisible(False)
                if (rw_bar := getattr(result_win, "_controls_bar", None)) is not None:
                    rw_bar.hide()
                hid_any = True

        return hid_any

    def on_snip_cancelled(self) -> None:
        """Restore Capture, Lens, and floating/main windows hidden when snip started."""
        self._snip_launch_token = getattr(self, "_snip_launch_token", 0) + 1
        if self._snip_hidden_capture_window and self.capture_window is not None:
            self.capture_window.show()
        self._snip_hidden_capture_window = False
        for overlay in list(self._snip_hidden_lens_overlays):
            if overlay in self._lens_overlays:
                overlay.show()
        self._snip_hidden_lens_overlays.clear()

        query_win = getattr(self, "query_window", None)
        result_win = getattr(self, "result_window", None)
        main_win = getattr(self, "main_window", None)
        restored_detached = False
        if getattr(self, "_snip_hidden_query_window", False) and query_win is not None:
            query_win.setVisible(True)
            restored_detached = True
        if getattr(self, "_snip_hidden_result_window", False) and result_win is not None:
            result_win.setVisible(True)
            restored_detached = True
        if restored_detached and callable(raise_fn := getattr(self, "raise_detached_windows", None)):
            raise_fn()
        if getattr(self, "_snip_hidden_main_window", False) and main_win is not None:
            main_win.show_and_raise()

        self._snip_hidden_query_window = False
        self._snip_hidden_result_window = False
        self._snip_hidden_main_window = False
        self._task_hid_main_window = False
        self._active_task_context = None

    def on_snip_completed(self) -> None:
        """Finalize hidden overlay state after a snip capture completes."""
        self._snip_launch_token = getattr(self, "_snip_launch_token", 0) + 1
        self._snip_hidden_capture_window = False
        self._snip_hidden_query_window = False
        self._snip_hidden_result_window = False
        self._snip_hidden_main_window = False
        for overlay in list(self._snip_hidden_lens_overlays):
            if overlay in self._lens_overlays:
                overlay.close()
        self._snip_hidden_lens_overlays.clear()

    def start_snip_capture(
        self,
        *,
        mode: str = "menu",
        task_context: dict[str, Any] | None = None,
    ) -> bool:
        """Start snip capture, using external region tools when needed on Wayland."""
        self.clear_capture_loading()
        if mode != "copy_image" and not (task_context and task_context.get("ocr_engine")):
            if reason := self.capture_unavailable_reason(self._task_source_lang(task_context)):
                self.notify_capture_unavailable(reason)
                return False
        self._active_task_context = dict(task_context) if task_context is not None else None
        native_backend = preferred_interactive_snip_backend()
        logger.info(
            "Starting snip capture: mode=%s backend=%s",
            mode,
            native_backend or "qt-overlay",
        )
        hid_any = self._hide_overlays_for_snip(task_context=task_context)
        launch_token = getattr(self, "_snip_launch_token", 0) + 1
        self._snip_launch_token = launch_token

        def _launch() -> bool:
            if getattr(self, "_snip_launch_token", 0) != launch_token:
                return False
            if native_backend is not None:
                started = self._start_native_snip_capture(
                    native_backend, mode=mode, task_context=task_context
                )
                if not started:
                    self.on_snip_cancelled()
                return started
            self.sync_screen_overlays()
            for overlay in self.snip_overlays:
                overlay.start_snip(mode=mode, task_context=task_context)
            return True

        if hid_any:
            QApplication.processEvents()
            QTimer.singleShot(60, _launch)
            return True
        return _launch()

    def start_capture_window_ocr(
        self,
        *,
        lens: bool = False,
        after_action: str | None = None,
        task_context: dict[str, Any] | None = None,
    ) -> bool:
        """Trigger the capture window workflow (standard, Lens overlay, OCR-only, or Grab Result)."""
        if not (task_context and task_context.get("ocr_engine")):
            if reason := self.capture_unavailable_reason(self._task_source_lang(task_context)):
                self.notify_capture_unavailable(reason)
                return False
        if self.capture_window is not None:
            is_live = bool(task_context and task_context.get("live_monitoring"))
            if not is_live:
                logger.info(
                    "Triggering Capture Window OCR: mode=%s",
                    after_action or ("lens" if lens else "translate"),
                )
                play_action_sound(self.settings, "capture", task_context=task_context)
            self.capture_window.trigger_capture(
                lens=lens,
                after_action=after_action,
                task_context=task_context,
            )
            return True
        return False

    def execute_snip_action(
        self,
        action: str,
        pil_image: Any,
        anchor_rect: QRect | None = None,
        run_id: str | None = None,
        task_context: dict[str, Any] | None = None,
    ) -> None:
        """Dispatch a chosen quick-menu action for a captured snip region."""
        from screen_translate.ui.hotkeys import find_custom_action, is_custom_action_id

        self.on_snip_completed()

        ctx = dict(task_context) if task_context is not None else (
            dict(self._active_task_context) if self._active_task_context is not None else None
        )
        logger.info(
            "Dispatching snip action: action=%s image=%dx%d run_id=%s",
            action,
            pil_image.width,
            pil_image.height,
            run_id or "-",
        )
        if is_custom_action_id(action):
            custom = find_custom_action(self.settings, action)
            if custom is None:
                return
            self.run_custom_task(custom, initial_image=pil_image, anchor_rect=anchor_rect, task_context=ctx)
            return
        self._active_task_context = ctx

        if self._resolve_after_flag("copy_image", False, task_context=ctx) and action != "copy_image":
            self.copy_image_to_clipboard(pil_image)
        if self._resolve_after_flag("save_image", False, task_context=ctx) and action != "save_image":
            save_cropped_image(
                pil_image,
                prefix="cropped_snip",
                run_id=run_id or new_ocr_run_id(),
                tag="snip_cropped",
                source="task-workflow",
            )

        is_capture_window_source = self._capture_loading_source == "capture_window"
        if action == "lens":
            self.run_lens_ocr(pil_image, anchor_rect=anchor_rect, run_id=run_id, task_context=ctx)
        elif action == "copy_image":
            self.clear_capture_loading()
            self.copy_image_to_clipboard(pil_image)
            play_action_sound(self.settings, "copy", task_context=ctx)
            self._finalize_post_task_visibility(kind="copy_image", original_text="", translated_text="")
        elif action == "save_image":
            self.clear_capture_loading()
            self.save_snip_image_dialog(pil_image)
            self._finalize_post_task_visibility(kind="save_image", original_text="", translated_text="")
        else:
            if action == "grab_ocr":
                self._pending_ocr_mode = "grab_ocr"
                translate_flag = False
                grab_flag = True
            elif action == "grab_result":
                self._pending_ocr_mode = "grab_result"
                translate_flag = True
                grab_flag = True
            elif action == "ocr_only":
                self._pending_ocr_mode = "ocr_only"
                translate_flag = False
                grab_flag = False
                if not (ctx and ctx.get("override_visibility")):
                    ctx = {
                        **(ctx or {}),
                        "override_visibility": True,
                        "show_query_after": "yes",
                        "show_result_after": "no",
                    }
                    self._active_task_context = ctx
                if self.result_window is not None and self.result_window.isVisible():
                    self.result_window.hide()
            elif action == "translate_only":
                self._pending_ocr_mode = "translate_only"
                translate_flag = True
                grab_flag = False
                if not (ctx and ctx.get("override_visibility")):
                    ctx = {
                        **(ctx or {}),
                        "override_visibility": True,
                        "show_query_after": "no",
                        "show_result_after": "yes",
                    }
                    self._active_task_context = ctx
                if self.query_window is not None and self.query_window.isVisible():
                    self.query_window.hide()
            else:
                self._pending_ocr_mode = "translate"
                translate_flag = True
                grab_flag = False
            started = self.run_ocr(
                pil_image,
                run_id=run_id,
                translate=translate_flag,
                grab_result=grab_flag,
                task_context=ctx,
            )
            if not started:
                self.clear_capture_loading()
            elif (
                not is_capture_window_source
                and anchor_rect is not None
                and not self._is_live_context()
            ):
                eff_ocr = self._task_ocr_engine(ctx) or self.active_ocr_backend_name()
                stage = (
                    "Translating..."
                    if (self.is_vision_ocr_engine(eff_ocr) and translate_flag)
                    else "Reading text..."
                )
                self._show_snip_loading_overlay(
                    anchor_rect,
                    stage=stage,
                    compact_pill=True,
                )

    def copy_image_to_clipboard(self, pil_image: Any) -> None:
        """Copy a Pillow image to the system clipboard."""
        from screen_translate.ui.windows.lens_overlay import pil_to_qpixmap

        pixmap = pil_to_qpixmap(pil_image)
        clipboard = QApplication.clipboard()
        if clipboard is not None and not pixmap.isNull():
            clipboard.setPixmap(pixmap)

    def save_snip_image_dialog(self, pil_image: Any) -> None:
        """Prompt the user to save a snipped Pillow image to disk."""
        from PyQt6.QtWidgets import QFileDialog

        path, _ = QFileDialog.getSaveFileName(
            self.main_window,
            "Save Snipped Image",
            capture_filename("snip"),
            "PNG Image (*.png);;JPEG Image (*.jpg *.jpeg)",
        )
        if path:
            pil_image.save(path)
            play_action_sound(self.settings, "save_image", task_context=self._active_task_context)

    @staticmethod
    def merge_task_contexts(
        base_ctx: dict[str, Any] | None,
        item_ctx: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        """Merge menu-item task overrides on top of a trigger task context."""
        if not base_ctx and not item_ctx:
            return None
        merged = dict(base_ctx or {})
        if item_ctx:
            if item_ctx.get("override_after_capture"):
                for k in ("override_after_capture", "copy_ocr_text", "copy_translated_text", "copy_image", "save_image", "save_history"):
                    merged[k] = item_ctx.get(k, merged.get(k))
            if item_ctx.get("override_visibility"):
                for k in (
                    "override_visibility",
                    "hide_main_on_capture",
                    "restore_main_after",
                    "hide_query_on_capture",
                    "hide_result_on_capture",
                    "show_query_after",
                    "show_result_after",
                    "update_main_window",
                ):
                    merged[k] = item_ctx.get(k, merged.get(k))
            if item_ctx.get("override_languages"):
                merged["override_languages"] = True
                for k in ("source_lang", "target_lang", "translation_engine", "ocr_engine"):
                    val = str(item_ctx.get(k, "") or "").strip()
                    if val:
                        merged[k] = val
                    elif k not in merged:
                        merged[k] = ""
            if item_ctx.get("override_sound"):
                merged["override_sound"] = True
                mode = str(item_ctx.get("sound_enabled", "default") or "default").strip().lower()
                if mode != "default" or "sound_enabled" not in merged:
                    merged["sound_enabled"] = mode
                sf = str(item_ctx.get("sound_file", "") or "").strip()
                if sf or "sound_file" not in merged:
                    merged["sound_file"] = sf
        return merged

    def _show_native_snip_action_menu(
        self,
        pil_image: Any,
        run_id: str,
        *,
        anchor_rect: QRect | None = None,
        task_context: dict[str, Any] | None = None,
    ) -> None:
        """Show the customizable quick action popup after Wayland/region selection."""
        from PyQt6.QtGui import QCursor
        from PyQt6.QtWidgets import QMenu
        from qfluentwidgets import isDarkTheme, themeColor

        from screen_translate.ui.hotkeys import load_snip_menu_items, resolve_snip_item_colors
        from screen_translate.ui.widgets.icons import load_colored_qta_icon

        menu = QMenu(self.main_window)
        dark = isDarkTheme()
        accent_hex = themeColor().name()
        items = [item for item in load_snip_menu_items(self.settings) if item.get("enabled", True)]
        for item in items:
            action_id = str(item.get("action", "translate"))
            if action_id == "reselect":
                continue
            label = str(item.get("label", action_id))
            _bg, icon_hex, _fg = resolve_snip_item_colors(
                item,
                is_dark=dark,
                is_primary=False,
                accent_hex=accent_hex,
            )
            icon = load_colored_qta_icon(str(item.get("icon", "")), icon_hex)
            if action_id == "cancel":
                menu.addSeparator()
                menu.addAction(icon, label)
                continue
            merged_ctx = self.merge_task_contexts(task_context, item.get("task_settings"))
            menu.addAction(
                icon,
                label,
                lambda _checked=False, act=action_id, c=merged_ctx: self.execute_snip_action(
                    act, pil_image, anchor_rect, run_id, task_context=c
                ),
            )
        menu.exec(QCursor.pos())

    def _start_native_snip_capture(
        self,
        backend: str,
        *,
        mode: str = "menu",
        task_context: dict[str, Any] | None = None,
    ) -> bool:
        """Use a desktop-native interactive region picker and screenshot backend."""
        output_dir = captured_dir()
        output_dir.mkdir(parents=True, exist_ok=True)
        options = self._snip_capture_options()

        try:
            run_id = new_ocr_run_id()
            pil_image = capture_interactive_region_image(
                keep_full_image=options.keep_full_image,
                backend=backend,
                run_id=run_id,
            )
            if pil_image is None:
                self._show_critical(
                    "Snip Capture Failed",
                    f"{backend} failed to capture the selected region.",
                )
                return False

            if options.save_cropped_image:
                save_cropped_image(
                    pil_image,
                    prefix="cropped_snip",
                    run_id=run_id,
                    tag="snip_cropped",
                    source=backend.lower().replace(" ", "-"),
                )

            if options.keep_full_image and backend not in {"Spectacle", "GNOME Shell"}:
                normalized_path = output_dir / capture_filename(prefix="snip_capture")
                save_fn = getattr(pil_image, "save", None)
                if callable(save_fn):
                    save_fn(normalized_path)
                logger.info("Saved snip capture to %s", normalized_path)
            if mode == "menu" and bool(self.settings.get("snip_show_action_menu", True)):
                self._show_native_snip_action_menu(pil_image, run_id, task_context=task_context)
            else:
                effective = (
                    str(self.settings.get("snip_default_action", "translate"))
                    if mode == "menu"
                    else mode
                )
                self.execute_snip_action(effective, pil_image, None, run_id, task_context=task_context)
            return True
        except CaptureCancelledError:
            logger.info("%s snip capture canceled by user", backend)
            return False
        except FileNotFoundError as exc:
            if bool(self.settings.get("suppress_missing_capture_file_errors", True)):
                logger.info(
                    "%s snip capture ended without an output file: %s",
                    backend,
                    exc,
                )
                return False
            logger.exception("%s snip capture file missing: %s", backend, exc)
            self._show_critical("Snip Capture Failed", str(exc))
            return False
        except Exception as exc:
            logger.exception("%s snip capture failed: %s", backend, exc)
            self._show_critical("Snip Capture Failed", str(exc))
            return False

    def _snip_capture_options(self) -> _SnipCaptureOptions:
        """Return the current settings for native snip capture."""
        return _SnipCaptureOptions(
            keep_full_image=bool(self.settings.get("keep_image", True)),
            save_cropped_image=bool(self.settings.get("save_cropped_image", False)),
        )

    def show_test_dialog(self) -> None:
        """Show a test dialog for verifying controller-owned message boxes."""
        self._show_info(
            "Controller Dialog Test",
            "This is a test dialog opened from the controller using a styled QMessageBox.",
        )

    def _show_info(self, title: str, message: str) -> None:
        """Show an informational message box."""
        self._exec_message_box(QMessageBox.Icon.Information, title, message)

    def _show_warning(self, title: str, message: str) -> None:
        """Show a warning message box."""
        self._exec_message_box(QMessageBox.Icon.Warning, title, message)

    def _show_critical(self, title: str, message: str) -> None:
        """Show an error message box."""
        self._exec_message_box(QMessageBox.Icon.Critical, title, message)

    def _exec_message_box(
        self,
        icon: QMessageBox.Icon,
        title: str,
        message: str,
    ) -> None:
        """Show a palette-aware QMessageBox for controller-level alerts."""
        palette = QApplication.palette()
        window_color = palette.window().color()
        text_color = palette.windowText().color()
        button_color = palette.button().color()
        button_text_color = palette.buttonText().color()
        border_color = palette.mid().color()
        highlight_color = palette.highlight().color()

        box = QMessageBox(self.main_window)
        box.setIcon(icon)
        box.setWindowTitle(title)
        box.setText(message)
        box.setStandardButtons(QMessageBox.StandardButton.Ok)
        box.setDefaultButton(QMessageBox.StandardButton.Ok)
        box.setStyleSheet(
            f"""
            QMessageBox {{
                background-color: {window_color.name()};
            }}
            QMessageBox QLabel {{
                color: {text_color.name()};
            }}
            QMessageBox QPushButton {{
                background-color: {button_color.name()};
                color: {button_text_color.name()};
                border: 1px solid {border_color.name()};
                border-radius: 6px;
                padding: 6px 14px;
            }}
            QMessageBox QPushButton:hover {{
                border-color: {highlight_color.name()};
            }}
            """
        )
        box.exec()

    def shutdown(self) -> None:
        """Release managed runtime processes owned by the controller."""
        self._snip_launch_token = getattr(self, "_snip_launch_token", 0) + 1
        self._translation_warmup_key = None
        for backend in self._backends.values():
            close = getattr(backend, "close", None)
            if callable(close):
                close()
        self.clear_capture_loading()
        for overlay in list(self._lens_overlays):
            overlay.close()
        if self.quick_translate_popup is not None:
            self.quick_translate_popup.close()
        if self.dictionary_popup is not None:
            self.dictionary_popup.close()
        hotkey_mgr = getattr(self, "hotkey_manager", None)
        if hotkey_mgr is not None and hasattr(hotkey_mgr, "stop"):
            hotkey_mgr.stop()
        if hasattr(self, "performance"):
            self.performance.shutdown()
        self.ocr.shutdown()
        self.tts.shutdown()
        self.stop_local_libretranslate_server()
