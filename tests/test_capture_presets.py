from PyQt6.QtCore import QRect
from qfluentwidgets import ComboBox

from screen_translate.config import settings as settings_module
from screen_translate.config.capture_presets import (
    CAPTURE_PRESET_ACTION,
    CapturePreset,
    load_capture_presets,
    save_capture_presets,
)
from screen_translate.config.settings import SettingsManager
from screen_translate.ui.controller import AppController
from screen_translate.ui.hotkeys import normalize_binding, populate_grouped_hotkey_action_combo
from screen_translate.ui.ocr_controller import OCRController
from screen_translate.ui.windows.capture_window import CaptureWindow


def test_capture_preset_restores_region_and_preferences_from_a_hotkey(app, monkeypatch, tmp_path):
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda _self: None)
    monkeypatch.setattr(OCRController, "is_ready", lambda *_args: True)
    monkeypatch.setattr(OCRController, "warmup_active_engine", lambda _self: None)
    settings = SettingsManager()
    controller = AppController(settings)
    window = CaptureWindow(controller)
    controller.capture_window = window
    preset = CapturePreset("test", "Game", (20, 30, 320, 180), "Virtual Overlay", "Tesseract", "None", "ja", "en", "lens")
    save_capture_presets(settings, [preset])
    action = f"{CAPTURE_PRESET_ACTION}{preset.id}"
    combo = ComboBox()
    try:
        assert load_capture_presets(SettingsManager()) == [preset]
        populate_grouped_hotkey_action_combo(combo, settings, action)
        assert combo.currentData() == action
        assert normalize_binding({"action": action, "shortcut": "ctrl+alt+1"})["action"] == action
        assert controller.execute_task_binding({"action": action})
        assert controller.get_capture_region() == QRect(*preset.region)
        assert settings.get("sourceLang") == "ja"
        assert controller.active_backend_name() == "None"
        assert window.live_output_mode() == "lens"
    finally:
        window.hide()
        window.deleteLater()
        controller.deleteLater()
        app.processEvents()
