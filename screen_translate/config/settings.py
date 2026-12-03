"""Screen-Translate configuration and settings management."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from platformdirs import user_config_dir
from PyQt6.QtCore import QSettings

# ---------------------------------------------------------------------------
# Single canonical location for the settings file
# ---------------------------------------------------------------------------
SETTINGS_PATH: str = str(
    Path(user_config_dir("screen-translate", "Dadangdut33")) / "settings.ini"
)

# ---------------------------------------------------------------------------
DEFAULTS: dict[str, Any] = {
    # App
    "checkUpdateOnStart": True,
    "keep_image": True,
    "save_cropped_image": False,
    "auto_copy_captured": True,
    "auto_copy_translated": False,
    "save_history": True,
    "dictionary_hover_mode": True,
    "supress_no_text_alert": True,
    "run_on_startup": False,
    "theme": "Dark",
    "main_window_initial_width": 950,
    "main_window_initial_height": 600,
    "save_main_window_size": True,
    "main_window_size": "",
    "notify_on_minimize_to_tray": True,
    "run_at_startup": False,
    "start_in_background": False,
    "ocr_onboarding_completed": False,
    "uv_mode": "auto",
    "uv_directory": "",
    "use_fusion_base_style": False,
    # Logging
    "keep_log": True,
    "log_level": "DEBUG",
    "suppress_third_party_loggers": True,
    "max_log_rotation_days": 5,
    "auto_scroll_log": True,
    "auto_refresh_log": True,
    "log_font_family": "Courier New",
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
    "translators_region": "EN",
    "capture_mode": "Floating Window",
    "capture_backend": "Auto",
    "snip_show_action_menu": True,
    "snip_default_action": "translate",
    "snip_menu_items": [
        {
            "id": "translate",
            "label": "OCR and Translate",
            "action": "translate",
            "icon": "mdi6.translate",
            "show_text": True,
            "enabled": True,
        },
        {
            "id": "lens",
            "label": "Overlay (Lens)",
            "action": "lens",
            "icon": "mdi6.google-lens",
            "show_text": True,
            "enabled": True,
        },
        {
            "id": "grab_result",
            "label": "Grab Result",
            "action": "grab_result",
            "icon": "mdi6.clipboard-text-outline",
            "show_text": True,
            "enabled": True,
        },
        {
            "id": "ocr_only",
            "label": "OCR Only",
            "action": "ocr_only",
            "icon": "mdi6.text-recognition",
            "show_text": True,
            "enabled": True,
        },
        {
            "id": "copy_image",
            "label": "Copy Image",
            "action": "copy_image",
            "icon": "mdi6.content-copy",
            "show_text": False,
            "enabled": True,
        },
        {
            "id": "save_image",
            "label": "Save Image…",
            "action": "save_image",
            "icon": "mdi6.content-save-outline",
            "show_text": False,
            "enabled": True,
        },
        {
            "id": "reselect",
            "label": "Reselect",
            "action": "reselect",
            "icon": "mdi6.selection-drag",
            "show_text": False,
            "enabled": True,
        },
        {
            "id": "cancel",
            "label": "Cancel",
            "action": "cancel",
            "icon": "mdi6.close",
            "show_text": False,
            "enabled": True,
        },
    ],
    "suppress_missing_capture_file_errors": True,
    "ocr_backend": "Tesseract",
    "ocr_language_overrides": {},
    "ocr_language_overrides_by_engine": {},
    "ocr_timeout": 120,
    "vision_base_url": "http://127.0.0.1:1234/v1",
    "vision_api_key": "",
    "vision_model": "",
    "vision_timeout": 120,
    "vision_max_image_size": 2048,
    "vision_prompt": "",  # Empty uses the packaged default prompt.
    "vision_verified_config": "",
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
    "paddleocr_confidence": 0.3,
    "paddleocr_variant": "mobile",
    "paddleocr_orientation": False,
    "easyocr_runtime_directory": "",
    "easyocr_runtime_version": "latest",
    "easyocr_model_directory": "",
    "easyocr_language": "en",
    "easyocr_device": "cpu",
    "easyocr_cpu_threads": 2,
    "easyocr_max_image_size": 1600,
    "easyocr_confidence": 0.3,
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
    "capture_window_bg_color": "#000000",
    "capture_window_border_color": "#38bdf8",
    "capture_window_border_opacity": 0.85,
    "capture_window_idle_opacity": 0.08,
    "capture_window_hover_opacity": 0.35,
    "capture_window_show_controls_on_hover": True,
    # LibreTranslate
    "libre_api_key": "",
    "libre_host": "translate.argosopentech.com",
    "libre_port": "",
    "libre_https": True,
    "libre_use_local": False,
    "libre_local_dir": "",
    "libre_local_port": "5000",
    "libre_local_package_dir": "",
    # Argos Translate
    "argos_package_dir": "",
    # DeepL official
    "deepl_api_key": "",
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
    "show_source_language_codes": False,
    # Translation proxy
    "translation_proxy_enabled": False,
    "translation_proxy_http": "",
    "translation_proxy_https": "",
    "translation_proxy_no_proxy": "",
    # Hotkeys
    "hk_cap_window": "",
    "hk_cap_window_delay": 1000,
    "hk_snip_cap": "ctrl+alt+t",
    "hk_snip_cap_delay": 0,
    "custom_actions": [],
    "hotkey_bindings": [
        {
            "action": "snip_lens",
            "shortcut": "ctrl+alt+t",
            "delay_ms": 0,
            "enabled": True,
        },
        {
            "action": "snip",
            "shortcut": "ctrl+alt+s",
            "delay_ms": 0,
            "enabled": True,
        },
        {
            "action": "quick_translate",
            "shortcut": "ctrl+alt+q",
            "delay_ms": 0,
            "enabled": True,
        },
        {
            "action": "send_selection_to_main",
            "shortcut": "ctrl+alt+w",
            "delay_ms": 0,
            "enabled": False,
        },
        {
            "action": "capture_toggle",
            "shortcut": "ctrl+alt+c",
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
    "tb_ex_res_font": "",
    "tb_ex_res_font_size": 12,
    "tb_ex_res_font_color": "#FFFFFF",
    "tb_ex_res_bg_color": "#000000",
    # Capture window geometry (stored as x,y,w,h string)
    "capture_window_geometry": "",
    "capture_region_geometry": "",
    # Query/result window geometries
    "ex_qw_geometry": "",
    "ex_resw_geometry": "",
}


class SettingsManager:
    """Thin wrapper around QSettings providing typed get/set and factory defaults.

    All settings are persisted to an INI file at *SETTINGS_PATH* so that
    every change is saved immediately without an explicit "Save" action.
    """

    def __init__(self) -> None:
        """Create or open the persistent settings store."""
        # Ensure the parent directory exists
        Path(SETTINGS_PATH).parent.mkdir(parents=True, exist_ok=True)
        self._qs = QSettings(SETTINGS_PATH, QSettings.Format.IniFormat)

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
        if isinstance(value, (dict, list)):
            self._qs.setValue(key, json.dumps(value, sort_keys=True))
        else:
            self._qs.setValue(key, value)
        self._qs.sync()

    def restore_defaults(self) -> None:
        """Wipe all stored settings and rewrite defaults."""
        self._qs.clear()
        for key, val in DEFAULTS.items():
            self.set(key, val)

    def all_keys(self) -> list[str]:
        """Return all keys currently stored.

        Returns:
            List of key strings.
        """
        return self._qs.allKeys()  # type: ignore[return-value]

    # Convenience attribute-style access --------------------------------

    def __getitem__(self, key: str) -> Any:
        """Support dict-style read access."""
        return self.get(key)

    def __setitem__(self, key: str, value: Any) -> None:
        """Support dict-style write access."""
        self.set(key, value)
