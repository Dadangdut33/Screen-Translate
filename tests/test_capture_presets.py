from PIL import Image
from PyQt6.QtCore import QRect, QSize
from qfluentwidgets import ComboBox, PushButton, StrongBodyLabel, Theme, ToggleToolButton, setTheme

from screen_translate.config import settings as settings_module
from screen_translate.config.capture_presets import (
    CAPTURE_PRESET_ACTION,
    CapturePreset,
    load_capture_presets,
    save_capture_presets,
)
from screen_translate.config.capture_toolbar import (
    default_capture_toolbar_items,
    load_capture_toolbar_items,
    normalize_capture_toolbar_item,
    normalize_capture_toolbar_row,
    save_capture_toolbar_items,
)
from screen_translate.config.settings import SettingsManager
from screen_translate.core.ocr.base import OCRTextBlock
from screen_translate.ui.controller import AppController
from screen_translate.ui.hotkeys import normalize_binding, populate_grouped_hotkey_action_combo
from screen_translate.ui.ocr_controller import OCRController
from screen_translate.ui.pages.main_window import MainWindow
from screen_translate.ui.pages.settings.capture import CapturePresetsSection
from screen_translate.ui.pages.settings.capture_toolbar import CaptureToolbarEditorWidget
from screen_translate.ui.pages.settings_page import SettingsPage
from screen_translate.ui.pages.tools_page import ToolsPage
from screen_translate.ui.widgets.capture_preset_dialog import (
    CapturePresetNameDialog,
    format_preset_languages,
    format_preset_summary,
)
from screen_translate.ui.windows.capture_window import CaptureWindow
from screen_translate.ui.windows.lens_overlay import TranslatedBlock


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
        assert window.active_preset_id() == preset.id
    finally:
        window.hide()
        window.deleteLater()
        controller.deleteLater()
        app.processEvents()


def test_capture_window_allows_very_small_size_and_tiny_preset(app, monkeypatch, tmp_path):
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda _self: None)
    monkeypatch.setattr(OCRController, "is_ready", lambda *_args: True)
    monkeypatch.setattr(OCRController, "warmup_active_engine", lambda _self: None)
    settings = SettingsManager()
    controller = AppController(settings)
    window = CaptureWindow(controller)
    controller.capture_window = window
    changes: list[int] = []
    controller.capture_presets_changed.connect(lambda: changes.append(1))
    try:
        if not window._is_wayland:
            assert window.minimumWidth() <= 32
            assert window.minimumHeight() <= 24
            window.resize(36, 26)
            app.processEvents()
            assert window.size() == QSize(36, 26)

            tiny = CapturePreset(
                "tiny",
                "Item Name",
                (40, 50, 36, 26),
                "Floating Window",
                "Tesseract",
                "None",
                "ja",
                "en",
                "lens",
            )
            save_capture_presets(settings, [tiny])
            assert window.apply_capture_preset(tiny)
            assert window.geometry().size() == QSize(36, 26)
            assert window.active_preset_id() == "tiny"
            assert len(changes) >= 1
    finally:
        window.hide()
        window.deleteLater()
        controller.deleteLater()
        app.processEvents()


def test_capture_presets_live_in_capture_settings_and_tray(app, monkeypatch, tmp_path):
    setTheme(Theme.DARK, save=False)
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda _self: None)
    monkeypatch.setattr(OCRController, "is_ready", lambda *_args: True)
    monkeypatch.setattr(OCRController, "warmup_active_engine", lambda _self: None)
    monkeypatch.setattr(MainWindow, "_restore_state", lambda self: None)

    settings = SettingsManager()
    settings.set("ocr_onboarding_completed", True)
    preset = CapturePreset(
        "hud",
        "HUD Label",
        (10, 20, 48, 30),
        "Floating Window",
        "Tesseract",
        "None",
        "ja",
        "en",
        "lens",
    )
    save_capture_presets(settings, [preset])
    settings.set(
        "hotkey_bindings",
        [{"action": f"{CAPTURE_PRESET_ACTION}{preset.id}", "shortcut": "ctrl+alt+1", "enabled": True}],
    )

    controller = AppController(settings)
    cap = CaptureWindow(controller)
    controller.capture_window = cap
    main_win = MainWindow(controller)
    controller.main_window = main_win
    settings_page = SettingsPage(controller)
    controller.settings_page = settings_page
    try:
        tools = main_win.findChild(ToolsPage)
        assert tools is not None
        assert tools.findChild(CapturePresetsSection) is None

        settings_page.open_page("Capture")
        app.processEvents()
        presets_section = settings_page.findChild(CapturePresetsSection)
        assert presets_section is not None
        labels = [lbl.text() for lbl in presets_section.findChildren(StrongBodyLabel)]
        assert "Capture Presets" in labels
        assert "HUD Label" in labels
        assert "48x30" in format_preset_summary(preset)
        assert format_preset_languages("ja", "en", "ocr_only") == "JA (OCR only)"

        main_win._populate_tray_presets_menu()
        tray_texts = [act.text() for act in main_win._tray_presets_menu.actions()]
        assert any("HUD Label" in text for text in tray_texts)
        assert "Manage Presets…" in tray_texts
    finally:
        settings_page.close()
        settings_page.deleteLater()
        cap.hide()
        cap.deleteLater()
        main_win._is_quitting = True
        main_win.close()
        main_win.deleteLater()
        controller.deleteLater()
        app.processEvents()


def test_lens_toggle_is_compact_icon_switch_button(app, monkeypatch, tmp_path):
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda _self: None)
    monkeypatch.setattr(OCRController, "is_ready", lambda *_args: True)
    monkeypatch.setattr(OCRController, "warmup_active_engine", lambda _self: None)

    settings = SettingsManager()
    controller = AppController(settings)
    win = CaptureWindow(controller)
    controller.capture_window = win
    try:
        assert isinstance(win._btn_lens_toggle, ToggleToolButton)
        assert win._btn_lens_toggle.width() == 28
        assert win._btn_lens_toggle.height() == 28
        assert not hasattr(win, "_btn_lens_toggle_icon")

        img = Image.new("RGB", (200, 80), (30, 30, 30))
        blk = OCRTextBlock(x=10, y=10, width=80, height=24, text="Orig")
        win.show_lens_result(img, [TranslatedBlock(blk, "Trans", (24, 24, 24), (245, 245, 245))], "Orig", "Trans", activate=False)
        app.processEvents()

        assert win._lens_showing_translated is True
        assert win._btn_lens_toggle.isChecked() is True
        assert "Translation overlay ON" in win._btn_lens_toggle.toolTip()

        win._btn_lens_toggle.click()
        app.processEvents()
        assert win._lens_showing_translated is False
        assert win._btn_lens_toggle.isChecked() is False
        assert "Showing original image" in win._btn_lens_toggle.toolTip()
    finally:
        win.hide()
        win.deleteLater()
        controller.deleteLater()
        app.processEvents()


def test_capture_toolbar_customization_reorder_visibility_and_extra_actions(app, monkeypatch, tmp_path):
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda _self: None)
    monkeypatch.setattr(OCRController, "is_ready", lambda *_args: True)
    monkeypatch.setattr(OCRController, "warmup_active_engine", lambda _self: None)

    settings = SettingsManager()
    save_capture_presets(
        settings,
        [CapturePreset("boss", "Boss Bar", (20, 20, 120, 40), "Floating Window", "Tesseract", "None", "ja", "en", "lens")],
    )
    controller = AppController(settings)
    win = CaptureWindow(controller)
    controller.capture_window = win
    settings_page = SettingsPage(controller)
    controller.settings_page = settings_page
    try:
        defaults = load_capture_toolbar_items(settings)
        assert defaults == default_capture_toolbar_items()
        assert normalize_capture_toolbar_row(7) == 7
        assert normalize_capture_toolbar_row(9) == 7
        assert normalize_capture_toolbar_item({"action": "unknown_thing"}) is None

        settings_page.open_page("Capture Toolbar")
        app.processEvents()
        editor = settings_page.findChild(CaptureToolbarEditorWidget)
        assert editor is not None

        # Reorder row 0 and row 1
        first_action = editor._items[0]["action"]
        second_action = editor._items[1]["action"]
        assert editor.move_row(0, 1)
        assert editor._items[0]["action"] == second_action
        assert editor._items[1]["action"] == first_action

        # Hide dict_mode, keep capture_trigger & add a preset action in Row 3, then save and verify live update
        custom_items = load_capture_toolbar_items(settings)
        for item in custom_items:
            if item["action"] == "dict_mode":
                item["enabled"] = False
            elif item["action"] == "capture_trigger":
                item["label"] = "Go!"
        custom_items.append(
            {
                "id": "extra_preset",
                "action": f"{CAPTURE_PRESET_ACTION}boss",
                "enabled": True,
                "icon": "mdi6.bookmark-outline",
                "label": "Boss Bar",
                "row": 7,
                "show_text": True,
            }
        )
        save_capture_toolbar_items(settings, custom_items)
        controller.capture_toolbar_changed.emit()
        app.processEvents()

        assert "dict_mode" not in win._visible_toolbar_builtins
        assert win._btn_dict_mode.isHidden()
        assert win._btn_capture_trigger.text() == "Go!"
        assert any(
            isinstance(w, PushButton) and w.text() == "Boss Bar"
            for w in win._dynamic_toolbar_widgets
        )
    finally:
        settings_page.close()
        settings_page.deleteLater()
        win.hide()
        win.deleteLater()
        controller.deleteLater()
        app.processEvents()


def test_preset_name_dialog_rejects_empty_and_duplicate_names(app):
    setTheme(Theme.LIGHT, save=False)
    dlg = CapturePresetNameDialog(
        None,
        title="Save Capture Preset",
        initial_name="Existing",
        existing_names={"existing"},
        summary_lines=[("Region", "48x30 at (10, 20)")],
    )
    try:
        dlg._name_edit.setText("   ")
        dlg._on_confirm()
        assert not dlg._error_label.isHidden()
        assert dlg.result() == 0

        dlg._name_edit.setText("Existing")
        dlg._on_confirm()
        assert not dlg._error_label.isHidden()
        assert dlg.result() == 0

        dlg._name_edit.setText("New Preset")
        dlg._on_confirm()
        assert dlg.preset_name() == "New Preset"
    finally:
        dlg.close()
        dlg.deleteLater()
        app.processEvents()
