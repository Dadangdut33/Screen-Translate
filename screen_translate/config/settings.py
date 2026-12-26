"""Screen-Translate configuration and settings management."""

from __future__ import annotations

import json
import logging
import shutil
import sqlite3
from pathlib import Path
from typing import Any

from platformdirs import user_config_dir, user_data_dir
from PyQt6.QtCore import QSettings

from screen_translate.config.database import (
    SCHEMA_VERSION,
    SQLITE_ROUTED_KEYS,
    AppDatabase,
    ProgressCallback,
    StorageUpgradeReport,
    detect_legacy_upgrade_needed,
    open_or_initialize_database,
    resolve_database_path,
)

logger = logging.getLogger(__name__)

_ACTIVE_DB_PATH: Path | None = None
_ACTIVE_STORAGE_MODE: str = "sqlite"
_LEGACY_HISTORY_FILE: Path = Path(user_data_dir("screen-translate", "Dadangdut33")) / "history.json"


def active_database_context() -> tuple[Path | None, str]:
    """Return the active ``(db_path, storage_mode)`` registered by ``SettingsManager``."""
    return _ACTIVE_DB_PATH, _ACTIVE_STORAGE_MODE


def _set_active_database_context(db_path: Path | None, storage_mode: str) -> None:
    global _ACTIVE_DB_PATH, _ACTIVE_STORAGE_MODE
    _ACTIVE_DB_PATH = db_path
    _ACTIVE_STORAGE_MODE = storage_mode

# ---------------------------------------------------------------------------
# Single canonical location for the settings file (with optional custom dir)
# ---------------------------------------------------------------------------
DEFAULT_SETTINGS_DIR: Path = Path(user_config_dir("screen-translate", "Dadangdut33"))
_DEFAULT_SETTINGS_PATH: str = str(DEFAULT_SETTINGS_DIR / "settings.ini")
SETTINGS_LOCATION_FILE: Path = DEFAULT_SETTINGS_DIR / "settings_location.json"

SETTINGS_PATH: str = _DEFAULT_SETTINGS_PATH
_SAVED_IMAGES_CUSTOM_DIR: str = ""
_LOG_CUSTOM_DIR: str = ""


def _read_custom_settings_dir() -> Path | None:
    """Return user-configured custom settings directory from bootstrap pointer, if any."""
    try:
        if not SETTINGS_LOCATION_FILE.is_file():
            return None
        data = json.loads(SETTINGS_LOCATION_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            raw = str(data.get("settings_dir", "") or "").strip()
            if raw:
                return Path(raw).expanduser()
    except Exception:
        pass
    return None


def _write_custom_settings_dir(directory: Path | None) -> None:
    """Persist or clear the custom settings directory bootstrap pointer."""
    if directory is None:
        SETTINGS_LOCATION_FILE.unlink(missing_ok=True)
        return
    try:
        if directory.resolve() == DEFAULT_SETTINGS_DIR.resolve():
            SETTINGS_LOCATION_FILE.unlink(missing_ok=True)
            return
    except OSError:
        pass
    DEFAULT_SETTINGS_DIR.mkdir(parents=True, exist_ok=True)
    SETTINGS_LOCATION_FILE.write_text(
        json.dumps({"settings_dir": str(directory)}, indent=2),
        encoding="utf-8",
    )


def resolve_settings_directory() -> Path:
    """Return the active directory containing ``settings.ini``."""
    # Respect test monkeypatches of SETTINGS_PATH.
    if SETTINGS_PATH != _DEFAULT_SETTINGS_PATH:
        return Path(SETTINGS_PATH).parent
    custom = _read_custom_settings_dir()
    if custom is not None:
        return custom
    return DEFAULT_SETTINGS_DIR


def active_settings_path() -> Path:
    """Return the active ``settings.ini`` file path."""
    if SETTINGS_PATH != _DEFAULT_SETTINGS_PATH:
        return Path(SETTINGS_PATH)
    return resolve_settings_directory() / "settings.ini"


def set_saved_images_directory_override(directory: str) -> None:
    """Update the in-process cached custom saved-images directory."""
    global _SAVED_IMAGES_CUSTOM_DIR
    _SAVED_IMAGES_CUSTOM_DIR = str(directory or "").strip()


def resolve_saved_images_directory(custom_directory: str | None = None) -> Path:
    """Return the directory for saved captured images (defaults to ``<settings_dir>/captured``)."""
    raw = (
        _SAVED_IMAGES_CUSTOM_DIR
        if custom_directory is None
        else str(custom_directory).strip()
    )
    if raw:
        return Path(raw).expanduser()
    return resolve_settings_directory() / "captured"


def set_log_directory_override(directory: str) -> None:
    """Update the in-process cached custom log directory."""
    global _LOG_CUSTOM_DIR
    _LOG_CUSTOM_DIR = str(directory or "").strip()


def resolve_log_directory(custom_directory: str | None = None) -> Path:
    """Return the directory for application log files (defaults to ``<settings_dir>/logs``)."""
    raw = _LOG_CUSTOM_DIR if custom_directory is None else str(custom_directory).strip()
    if raw:
        return Path(raw).expanduser()
    return resolve_settings_directory() / "logs"


# ---------------------------------------------------------------------------
DEFAULT_IDLE_TIMEOUT_MINUTES = 60

DEFAULTS: dict[str, Any] = {
    # App
    "checkUpdateOnStart": True,
    "keep_image": True,
    "save_cropped_image": False,
    "auto_copy_captured": True,
    "auto_copy_translated": False,
    "save_history": True,
    "dictionary_hover_mode": True,
    "dictionary_definition_lang": "native",
    "dictionary_translate_target": "",
    "supress_no_text_alert": True,
    "notify_on_ocr_not_ready": True,
    "run_on_startup": False,
    "theme": "Dark",
    "main_window_initial_width": 950,
    "main_window_initial_height": 600,
    "save_main_window_size": True,
    "main_window_size": "",
    "main_window_state": "normal",
    "reader_window_size": "",
    "reader_left_width": 220,
    "reader_right_width": 340,
    "reader_window_state": "normal",
    "notify_on_minimize_to_tray": True,
    "run_at_startup": False,
    "windows_always_run_as_admin": False,
    "windows_elevated_startup": False,
    "windows_warn_elevated_apps": True,
    "start_in_background": False,
    "ocr_onboarding_completed": False,
    "last_seen_changelog_version": "",
    "uv_mode": "app_only",
    "uv_directory": "",
    "saved_images_directory": "",
    "use_fusion_base_style": False,
    # Performance & Resource Management
    "perf_auto_unload_enabled": True,
    "perf_idle_timeout_minutes": DEFAULT_IDLE_TIMEOUT_MINUTES,
    "perf_auto_unload_ocr": True,
    "perf_auto_unload_translation": True,
    "perf_auto_unload_tts": True,
    "perf_preload_on_startup": True,
    "perf_trim_memory_on_idle": False,
    # Sound feedback
    "sound_feedback_enabled": True,
    "sound_feedback_volume": 80,
    "sound_feedback_actions": {},
    # Logging
    "keep_log": True,
    "log_directory": "",
    "log_level": "INFO",
    "suppress_third_party_loggers": True,
    "max_log_rotation_days": 5,
    "auto_scroll_log": True,
    "auto_refresh_log": True,
    "log_word_wrap": True,
    "log_font_family": "Courier New",
    "settings_sidebar_mode": "auto",
    "reader_settings_sidebar_mode": "auto",
    # Capture window offsets
    "offSetX": 0,
    "offSetY": 0,
    "offSetW": 0,
    "offSetH": 0,
    # Runtime option
    "engine": "translators-google",
    "last_translation_engine": "translators-google",
    "sourceLang": "auto",
    "targetLang": "en",
    "anki_drafts": [],
    "anki_decks": ["Default"],
    "anki_destination": {},
    # Reader settings
    "reader_library_dir": "",
    "reader_default_import_mode": "ask",
    "reader_font_family": "",
    "reader_font_size": 15,
    "reader_line_height": 1.65,
    "reader_max_width": 780,
    "reader_paper_theme": "auto",
    "reader_mica_effect": False,
    "reader_status_bar_visible": True,
    "reader_collapsible_toolbar_row2": False,
    "reader_search_scope": "both",
    "reader_search_range": "document",
    "reader_search_case": False,
    "reader_search_whole_word": False,
    "reader_search_regex": False,
    "reader_default_view_mode": "original",
    "reader_hub_view_mode": "grid",
    "reader_sync_scroll": True,
    "reader_sentence_hover": True,
    "reader_speech_service": "",
    "reader_speech_voice": "",
    "reader_speech_pitch": 1,
    "reader_speech_speed": 2,
    "reader_speech_volume": 100,
    "reader_speech_cache_enabled": True,
    "reader_speech_timeout": 60,
    "reader_speech_kokoro_voice": "af_heart",
    "reader_speech_kokoro_lang": "auto",
    "reader_speech_kokoro_model": "kokoro-v1.0.onnx",
    "reader_speech_kokoro_speed": 1.0,
    "reader_speech_kokoro_device": "cpu",
    "reader_speech_kokoro_runtime_directory": "",
    "reader_speech_kokoro_runtime_version": "latest",
    "reader_speech_kokoro_model_directory": "",
    "reader_speech_piper_voice": "",
    "reader_speech_piper_length_scale": 1.0,
    "reader_speech_piper_noise_scale": 0.667,
    "reader_speech_piper_noise_w": 0.8,
    "reader_speech_piper_sentence_silence": 0.2,
    "reader_speech_piper_volume": 1.0,
    "reader_speech_piper_speaker_id": 0,
    "reader_speech_piper_device": "cpu",
    "reader_speech_piper_runtime_directory": "",
    "reader_speech_piper_runtime_version": "latest",
    "reader_speech_piper_model_directory": "",
    "reader_dict_enabled": True,
    "reader_reflow_mode": "auto",
    "reader_strip_headers_footers": True,
    "reader_cross_page_merge": False,
    "reader_ocr_dpi": 200,
    "reader_ocr_skip_selectable": True,
    "reader_auto_prompt_translate": True,
    "translators_region": "EN",
    "translators_http_client": "",
    "translators_timeout": 0.0,
    "translators_sleep_seconds": 0.0,
    "translators_if_use_preacceleration": False,
    "translators_if_ignore_limit_of_length": False,
    "translators_limit_of_length": 20000,
    "translators_update_session_after_freq": 1000,
    "translators_update_session_after_seconds": 1500,
    "translators_provider_options": {},
    "capture_mode": "Floating Window",
    "capture_backend": "Auto",
    "snip_show_action_menu": True,
    "snip_default_action": "translate",
    "snip_quick_menu_mode": "lens",
    "snip_menu_max_rows": 2,
    "snip_menu_show_ocr_dropdown": True,
    "snip_menu_show_source_lang_dropdown": True,
    "snip_menu_show_target_lang_dropdown": True,
    "snip_menu_items": [
        {
            "id": "mode_picker",
            "label": "Mode",
            "action": "mode_picker",
            "icon": "mdi6.google-lens",
            "show_text": False,
            "enabled": True,
            "row": 1,
        },
        {
            "id": "run_mode",
            "label": "Run",
            "action": "run_mode",
            "icon": "mdi6.play-outline",
            "show_text": True,
            "enabled": True,
            "row": 1,
        },
        {
            "id": "row1_separator",
            "label": "Divider Line",
            "action": "separator",
            "icon": "mdi6.minus",
            "show_text": False,
            "enabled": True,
            "row": 1,
        },
        {
            "id": "copy_image",
            "label": "Copy Image",
            "action": "copy_image",
            "icon": "mdi6.content-copy",
            "show_text": False,
            "enabled": True,
            "row": 1,
        },
        {
            "id": "save_image",
            "label": "Save Image…",
            "action": "save_image",
            "icon": "mdi6.content-save-outline",
            "show_text": False,
            "enabled": True,
            "row": 1,
        },
        {
            "id": "ocr_engine_picker",
            "label": "OCR Engine",
            "action": "ocr_engine_picker",
            "icon": "mdi6.text-recognition",
            "show_text": False,
            "enabled": True,
            "row": 2,
        },
        {
            "id": "source_lang_picker",
            "label": "From",
            "action": "source_lang_picker",
            "icon": "mdi6.translate",
            "show_text": False,
            "enabled": True,
            "row": 2,
        },
        {
            "id": "swap_languages",
            "label": "Switch Languages",
            "action": "swap_languages",
            "icon": "mdi6.swap-horizontal",
            "show_text": False,
            "enabled": True,
            "row": 2,
        },
        {
            "id": "target_lang_picker",
            "label": "To",
            "action": "target_lang_picker",
            "icon": "mdi6.translate",
            "show_text": False,
            "enabled": True,
            "row": 2,
        },
        {
            "id": "reselect",
            "label": "Reselect",
            "action": "reselect",
            "icon": "mdi6.selection-drag",
            "show_text": False,
            "enabled": True,
            "row": 2,
        },
        {
            "id": "cancel",
            "label": "Cancel",
            "action": "cancel",
            "icon": "mdi6.close",
            "show_text": False,
            "enabled": True,
            "row": 2,
        },
    ],
    "suppress_missing_capture_file_errors": True,
    "ocr_backend": "Tesseract",
    "ocr_language_overrides": {},
    "ocr_language_overrides_by_engine": {},
    "ocr_language_overrides_by_profile": {},
    "ocr_preprocessing_by_engine": {},
    "ocr_timeout": 120,
    "vision_base_url": "http://127.0.0.1:1234/v1",
    "vision_api_key": "",
    "vision_model": "",
    "vision_timeout": 120,
    "vision_max_image_size": 2048,
    "vision_resize_large_images": True,
    "vision_prompt": "",  # Empty uses the packaged default prompt.
    "vision_verified_config": "",
    "vision_profiles": [],
    "unlimited_ocr_mode": "server",
    "unlimited_ocr_base_url": "http://127.0.0.1:10000",
    "unlimited_ocr_api_key": "",
    "unlimited_ocr_model": "baidu/Unlimited-OCR-2",
    "unlimited_ocr_crop_mode": True,
    "unlimited_ocr_max_tokens": 8000,
    "unlimited_ocr_timeout": 120,
    "unlimited_ocr_device": "cuda",
    "unlimited_ocr_runtime_directory": "",
    "unlimited_ocr_runtime_version": "4.52.1",
    "unlimited_ocr_verified_config": "",
    "paddleocr_runtime_directory": "",
    "paddleocr_runtime_version": "latest",
    "paddleocr_model_directory": "",
    "paddleocr_language": "en",
    "paddleocr_device": "cpu",
    "paddleocr_cpu_threads": 2,
    "paddleocr_max_image_size": 1600,
    "paddleocr_resize_large_images": True,
    "paddleocr_confidence": 0.3,
    "paddleocr_variant": "mobile",
    "paddleocr_allow_other_recognizers": {},
    "paddleocr_orientation": False,
    "easyocr_runtime_directory": "",
    "easyocr_runtime_version": "latest",
    "easyocr_model_directory": "",
    "easyocr_language": "en",
    "easyocr_device": "cpu",
    "easyocr_cpu_threads": 2,
    "easyocr_max_image_size": 1600,
    "easyocr_resize_large_images": True,
    "easyocr_confidence": 0.3,
    "easyocr_variant": "craft_standard",
    "easyocr_allow_other_recognizers": {},
    "easyocr_orientation": False,
    # OCR / Tesseract
    "tesseract_loc": "",
    "tesseract_install_dir": "",
    "tesseract_version": "latest",
    "tesseract_tessdata_dir": "",
    "tesseract_config": "",
    "tesseract_language": "eng",
    "tesseract_psm5_vertical": True,
    "replaceNewLine": True,
    "replaceNewLineWith": " ",
    "enhance_with_cv2_contour": False,
    "save_cv2_contour_image": False,
    # Capture enhancement
    "enhance_background": "Auto-Detect",
    "enhance_with_grayscale": True,
    # Window hide on capture
    "hide_mw_on_cap": False,
    "hide_ex_qw_on_cap": True,
    "hide_ex_resw_on_cap": True,
    "show_query_window_after_capture": True,
    "show_result_window_after_capture": True,
    # Mask window
    "mask_window_bg_color": "#555555",
    "mask_window_opacity": 1.0,
    "mask_window_show_controls_on_hover": True,
    "capture_window_bg_color": "#000000",
    "capture_window_border_color": "#38bdf8",
    "capture_window_border_opacity": 0.85,
    "capture_window_idle_opacity": 0.08,
    "capture_window_hover_opacity": 0.35,
    "capture_window_show_controls_on_hover": True,
    "capture_window_live_interval_ms": 1000,
    "capture_window_live_threshold_pct": 1,
    "capture_window_live_pixel_delta": 18,
    "capture_window_live_output_mode": "translate",
    "capture_window_live_show_indicator": True,
    "capture_window_live_show_activity": True,
    "capture_window_exclude_from_capture": True,
    "capture_window_click_through": False,
    "show_capture_loading_indicator": True,
    "capture_loading_indicator_style": "standard",
    # LibreTranslate
    "libre_api_key": "",
    "libre_host": "translate.argosopentech.com",
    "libre_port": "",
    "libre_https": True,
    "libre_use_local": False,
    "libre_local_dir": "",
    "libre_local_port": "5000",
    "libre_local_package_dir": "",
    "libre_profiles": [],
    # Argos Translate
    "argos_package_dir": "",
    "argos_runtime_directory": "",
    "argos_runtime_version": "latest",
    "argos_profiles": [],
    # DeepL official
    "deepl_api_key": "",
    "deepl_profiles": [],
    "deepl_account_mode": "single",
    "deepl_auto_switch_quota": True,
    # OpenRouter
    "openrouter_api_key": "",
    "openrouter_base_url": "https://openrouter.ai/api/v1",
    "openrouter_model": "openrouter/free",
    "openrouter_timeout": 60,
    "openrouter_debug_logging": False,
    "openrouter_system_prompt_template": (
        "You are a precise translation engine.\n"
        "Translate from {{source_language}} to {{target_language}}.\n"
        "Return only the translated text.\n\n"
    ),
    "openrouter_user_prompt_template": "{{text}}",
    "openrouter_custom_languages": [],
    "openrouter_profiles": [],
    # Generic OpenAI-compatible servers and provider connectors
    "openai_compatible_base_url": "http://127.0.0.1:1234/v1",
    "openai_compatible_api_key": "",
    "openai_compatible_model": "",
    "openai_compatible_timeout": 60,
    "openai_compatible_system_prompt_template": (
        "You are a precise translation engine.\n"
        "Translate from {{source_language}} to {{target_language}}.\n"
        "If the source language is Auto Detect, detect it from the input.\n"
        "Return only the translated text."
    ),
    "openai_compatible_user_prompt_template": "{{text}}",
    "openai_compatible_profiles": [],
    "show_source_language_codes": True,
    "show_language_flags": True,
    # Translation / OCR proxy collections & routing
    "translation_proxy_enabled": False,
    "translation_proxy_http": "",
    "translation_proxy_https": "",
    "translation_proxy_no_proxy": "",
    "proxy_collections": [],
    "proxy_assignments": {
        "translation_default": "default",
        "translation_translators": "inherit",
        "translation_deepl": "inherit",
        "translation_libre": "inherit",
        "translation_openrouter": "inherit",
        "translation_openai_compatible": "inherit",
        "ocr_default": "default",
        "ocr_vision": "inherit",
        "ocr_unlimited": "inherit",
    },
    # Hotkeys
    "hk_cap_window": "",
    "hk_cap_window_delay": 1000,
    "hk_snip_cap": "shift+alt+t",
    "hk_snip_cap_delay": 0,
    "custom_actions": [],
    "hotkey_bindings": [
        {
            "action": "snip_lens",
            "shortcut": "shift+alt+t",
            "delay_ms": 0,
            "enabled": True,
        },
        {
            "action": "snip",
            "shortcut": "shift+alt+s",
            "delay_ms": 0,
            "enabled": True,
        },
        {
            "action": "quick_translate",
            "shortcut": "shift+alt+q",
            "delay_ms": 0,
            "enabled": True,
        },
        {
            "action": "send_selection_to_main",
            "shortcut": "shift+alt+w",
            "delay_ms": 0,
            "enabled": False,
        },
        {
            "action": "send_selection_to_dictionary",
            "shortcut": "shift+alt+d",
            "delay_ms": 0,
            "enabled": False,
        },
        {
            "action": "capture_toggle",
            "shortcut": "shift+alt+c",
            "delay_ms": 0,
            "enabled": True,
        },
        {
            "action": "capture_lens",
            "title": "VN Mode: Capture Window Lens",
            "shortcut": "space",
            "delay_ms": 500,
            "enabled": False,
        },
        {
            "action": "capture_live_toggle",
            "shortcut": "shift+alt+l",
            "delay_ms": 0,
            "enabled": False,
        },
        {
            "action": "mask_toggle",
            "shortcut": "shift+alt+m",
            "delay_ms": 0,
            "enabled": False,
        },
    ],
    # Detached / floating window appearance
    "tb_mw_q_font": "",
    "tb_mw_q_font_size": 10,
    "tb_mw_res_font": "",
    "tb_mw_res_font_size": 10,
    "tb_ex_q_font": "",
    "tb_ex_q_font_size": 12,
    "tb_ex_q_font_color": "#FFFFFF",
    "tb_ex_q_bg_color": "#000000",
    "tb_ex_q_bg_opacity": 0.85,
    "tb_ex_q_show_border": True,
    "tb_ex_q_border_color": "#4A90E2",
    "tb_ex_q_border_width": 1,
    "tb_ex_q_show_controls_on_hover": True,
    "tb_ex_res_font": "",
    "tb_ex_res_font_size": 12,
    "tb_ex_res_font_color": "#FFFFFF",
    "tb_ex_res_bg_color": "#000000",
    "tb_ex_res_bg_opacity": 0.85,
    "tb_ex_res_show_border": True,
    "tb_ex_res_border_color": "#4A90E2",
    "tb_ex_res_border_width": 1,
    "tb_ex_res_show_controls_on_hover": True,
    # Capture window geometry (stored as x,y,w,h string)
    "capture_window_geometry": "",
    "capture_region_geometry": "",
    "capture_presets": [],
    "capture_window_toolbar_items": [],
    "capture_window_locked": False,
    "capture_preset_auto_switch": False,
    # Query/result window geometries
    "ex_qw_geometry": "",
    "ex_resw_geometry": "",
    "quick_translate_wrap_text": True,
    # Lens overlay appearance
    "lens_text_only_overlay": True,
    "lens_auto_clear_seconds": 0,
    "lens_clear_on_click_outside": False,
    "lens_font_family": "",
    "lens_font_size_mode": "auto",
    "lens_font_size": 14,
    "lens_font_bold": False,
    "lens_font_italic": False,
    "lens_text_align": "left",
    "lens_text_color_mode": "auto",
    "lens_text_color": "#f6f6f6",
    "lens_bg_color_mode": "auto",
    "lens_bg_color": "#181818",
    "lens_bg_opacity": 0.94,
    "lens_border_style": "solid",
    "lens_border_width": 1,
    "lens_border_color_mode": "auto",
    "lens_border_color": "#38bdf8",
    "lens_border_opacity": 0.25,
    "lens_corner_radius": 4,
    "lens_box_padding": 3,
    "lens_text_outline": False,
    "lens_text_outline_color": "#000000",
    "lens_text_outline_width": 2,
    "lens_render_quality": "high",
    "lens_min_font_size": 12,
    "lens_expand_boxes": True,
    "lens_block_grouping": "paragraph",
    "hide_capture_window_on_snip": True,
    "hide_lens_overlay_on_snip": True,
}


class SettingsManager:
    """Persistent settings store with hybrid SQLite storage for relational data and history.

    Scalar preferences stay in ``settings.ini`` via QSettings while relational
    entities (presets, custom actions, hotkeys, toolbars, Anki drafts/decks,
    provider profiles, and history) live in a paired SQLite database when active,
    falling back transparently to legacy INI/JSON if an upgrade fails.
    """

    def __init__(self, *, auto_upgrade: bool = True) -> None:
        """Create or open the persistent settings store."""
        self._path: Path = active_settings_path()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._qs = QSettings(str(self._path), QSettings.Format.IniFormat)
        self._db_path: Path = resolve_database_path(self._path)
        self._db: AppDatabase | None = None
        self._storage_mode: str = "legacy_fallback"
        self._upgrade_report: StorageUpgradeReport | None = None
        set_saved_images_directory_override(str(self.get("saved_images_directory", "")))
        set_log_directory_override(str(self.get("log_directory", "")))
        if auto_upgrade:
            self.ensure_storage_ready()

    def _legacy_history_candidate(self) -> Path | None:
        """Only auto-import global legacy history.json when not running against an isolated test INI."""
        if SETTINGS_PATH == _DEFAULT_SETTINGS_PATH:
            return _LEGACY_HISTORY_FILE
        candidate = self._path.parent / "history.json"
        return candidate if candidate.is_file() else None

    @property
    def db(self) -> AppDatabase | None:
        """Return the active ``AppDatabase`` handle when in SQLite mode, else ``None``."""
        return self._db if self._storage_mode == "sqlite" else None

    @property
    def database_path(self) -> Path:
        """Return the paired SQLite database path."""
        return self._db_path

    @property
    def storage_mode(self) -> str:
        """Return ``'sqlite'`` or ``'legacy_fallback'``."""
        return self._storage_mode

    @property
    def storage_upgrade_report(self) -> StorageUpgradeReport | None:
        """Return the latest initialization/upgrade report, if any."""
        return self._upgrade_report

    def needs_storage_upgrade(self) -> bool:
        """Return True when legacy INI/JSON structured data has not yet been upgraded to SQLite."""
        return detect_legacy_upgrade_needed(
            self._path,
            self._db_path,
            self._legacy_history_candidate(),
        )

    def ensure_storage_ready(
        self,
        progress_callback: ProgressCallback | None = None,
    ) -> StorageUpgradeReport:
        """Initialize or upgrade SQLite storage, degrading cleanly to ``legacy_fallback`` on error."""
        self._qs.sync()
        db, report = open_or_initialize_database(
            self._path,
            self._db_path,
            legacy_history_path=self._legacy_history_candidate(),
            progress_callback=progress_callback,
        )
        self._upgrade_report = report
        if db is not None and not report.fallback_active:
            self._db = db
            self._storage_mode = "sqlite"
            _set_active_database_context(self._db_path, "sqlite")
        else:
            self._db = None
            self._storage_mode = "legacy_fallback"
            _set_active_database_context(None, "legacy_fallback")
        return report

    def retry_storage_upgrade(
        self,
        progress_callback: ProgressCallback | None = None,
    ) -> StorageUpgradeReport:
        """Retry initializing/upgrading SQLite storage after a prior fallback."""
        return self.ensure_storage_ready(progress_callback=progress_callback)

    def activate_legacy_fallback(self, error: str = "") -> StorageUpgradeReport:
        """Explicitly switch to ``legacy_fallback`` mode without altering legacy files."""
        self._db = None
        self._storage_mode = "legacy_fallback"
        _set_active_database_context(None, "legacy_fallback")
        report = StorageUpgradeReport(
            ok=False,
            upgraded=False,
            fallback_active=True,
            schema_version=SCHEMA_VERSION,
            db_path=str(self._db_path),
            error=error,
        )
        self._upgrade_report = report
        return report

    @property
    def settings_file_path(self) -> Path:
        """Return the currently active settings.ini path."""
        return self._path

    @property
    def settings_directory(self) -> Path:
        """Return the currently active settings directory."""
        return self._path.parent

    def relocate_settings_directory(
        self,
        new_directory: str | Path | None,
        *,
        move_existing: bool = True,
    ) -> Path:
        """Move or switch the active settings directory and persist the pointer."""
        global SETTINGS_PATH
        cleaned = str(new_directory or "").strip()
        target_dir = Path(cleaned).expanduser() if cleaned else DEFAULT_SETTINGS_DIR
        target_dir.mkdir(parents=True, exist_ok=True)
        target_ini = target_dir / "settings.ini"

        old_ini = self._path
        old_db = self._db_path
        target_db = resolve_database_path(target_ini)
        self._qs.sync()
        if self._db is not None:
            try:
                self._db.checkpoint_wal()
            except sqlite3.Error:
                pass

        try:
            same_file = old_ini.resolve() == target_ini.resolve()
        except OSError:
            same_file = str(old_ini) == str(target_ini)

        if not same_file:
            if move_existing and old_ini.is_file():
                shutil.copy2(old_ini, target_ini)
                try:
                    old_ini.unlink()
                except OSError:
                    pass
            elif not target_ini.is_file() and old_ini.is_file():
                shutil.copy2(old_ini, target_ini)

            if old_db.is_file():
                if move_existing or not target_db.is_file():
                    shutil.copy2(old_db, target_db)
                if move_existing:
                    for candidate in (
                        old_db,
                        Path(f"{old_db}-wal"),
                        Path(f"{old_db}-shm"),
                    ):
                        try:
                            candidate.unlink(missing_ok=True)
                        except OSError:
                            pass

        _write_custom_settings_dir(target_dir if cleaned else None)
        self._path = target_ini
        SETTINGS_PATH = str(target_ini) if cleaned else _DEFAULT_SETTINGS_PATH
        self._qs = QSettings(str(self._path), QSettings.Format.IniFormat)
        self._db_path = target_db
        self.ensure_storage_ready()
        set_saved_images_directory_override(str(self.get("saved_images_directory", "")))
        set_log_directory_override(str(self.get("log_directory", "")))
        return target_dir

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def get(self, key: str, default: Any = None) -> Any:
        """Return the stored value for *key*, falling back to *DEFAULTS* then *default*.

        Args:
            key: Settings key name.
            default: Fallback when the key is absent from both the store and DEFAULTS.

        Returns:
            The stored or default value, cast to the type of the default.
        """
        fallback: Any = DEFAULTS.get(key, default)
        if self._storage_mode == "sqlite" and self._db is not None and key in SQLITE_ROUTED_KEYS:
            try:
                db_val = self._db.get_setting(key)
                if db_val is not None:
                    return db_val
            except sqlite3.Error as exc:
                logger.warning("SQLite read failed for %s; falling back to INI: %s", key, exc)

        raw = self._qs.value(key, fallback)

        # QSettings reads everything as strings; coerce back to bool/int/float
        if isinstance(fallback, bool):
            if isinstance(raw, str):
                return raw.lower() in ("true", "1", "yes")
            return bool(raw)
        if isinstance(fallback, int):
            try:
                return int(raw)  # type: ignore[arg-type]
            except TypeError, ValueError:
                return fallback
        if isinstance(fallback, float):
            try:
                return float(raw)  # type: ignore[arg-type]
            except TypeError, ValueError:
                return fallback
        if isinstance(fallback, dict):
            if isinstance(raw, str):
                try:
                    parsed = json.loads(raw)
                    if isinstance(parsed, dict):
                        return parsed
                except json.JSONDecodeError:
                    return fallback
            if isinstance(raw, dict):
                return raw
            return fallback
        if isinstance(fallback, list):
            if isinstance(raw, str):
                try:
                    parsed = json.loads(raw)
                    if isinstance(parsed, list):
                        return parsed
                except json.JSONDecodeError:
                    return fallback
            if isinstance(raw, list):
                return raw
            return fallback
        return raw

    def set(self, key: str, value: Any) -> None:
        """Persist *value* for *key* immediately to disk.

        Args:
            key: Settings key name.
            value: New value to persist.
        """
        if self._storage_mode == "sqlite" and self._db is not None and key in SQLITE_ROUTED_KEYS:
            try:
                self._db.set_setting(key, value)
                return
            except sqlite3.Error as exc:
                logger.warning("SQLite write failed for %s; mirroring to INI fallback: %s", key, exc)

        if isinstance(value, (dict, list)):
            self._qs.setValue(key, json.dumps(value, sort_keys=True))
        else:
            self._qs.setValue(key, value)
        self._qs.sync()
        if key == "saved_images_directory":
            set_saved_images_directory_override(str(value or ""))
        elif key == "log_directory":
            set_log_directory_override(str(value or ""))

    def restore_defaults(self) -> None:
        """Wipe all stored settings and rewrite defaults (preserving translation history)."""
        self._qs.clear()
        if self._storage_mode == "sqlite" and self._db is not None:
            try:
                self._db.clear_config_tables()
            except sqlite3.Error as exc:
                logger.warning("Failed to clear SQLite config tables during reset: %s", exc)
        for key, val in DEFAULTS.items():
            self.set(key, val)

    def all_keys(self) -> list[str]:
        """Return all keys currently stored.

        Returns:
            List of key strings.
        """
        keys = {str(k) for k in self._qs.allKeys()}
        if self._storage_mode == "sqlite" and self._db is not None:
            try:
                keys.update(self._db.seeded_keys())
            except sqlite3.Error:
                pass
        return sorted(keys)

    # Convenience attribute-style access --------------------------------

    def __getitem__(self, key: str) -> Any:
        """Support dict-style read access."""
        return self.get(key)

    def __setitem__(self, key: str, value: Any) -> None:
        """Support dict-style write access."""
        self.set(key, value)
