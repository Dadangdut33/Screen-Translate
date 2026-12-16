"""Tests for 2-row Quick Menu + Row 2 dropdowns and the Sound Feedback system."""

from __future__ import annotations

import wave
from types import SimpleNamespace
from unittest.mock import Mock

from PyQt6.QtCore import QEvent, QThreadPool
from PyQt6.QtWidgets import QApplication

from screen_translate.config import settings as settings_module
from screen_translate.config.settings import SettingsManager
from screen_translate.core import sound
from screen_translate.ui import hotkeys
from screen_translate.ui.controller import AppController
from screen_translate.ui.ocr_controller import OCRController
from screen_translate.ui.overlays.snip_overlay import SnipOverlay
from screen_translate.ui.pages.settings.custom_task_dialog import CustomActionEditorDialog
from screen_translate.ui.pages.settings_page import SettingsPage


def test_quick_menu_defaults_modes_and_legacy_stock_migration(monkeypatch, tmp_path):
    assert [aid for aid, _lbl in hotkeys.SNIP_MODE_ACTIONS] == [
        "lens",
        "grab_ocr",
        "grab_result",
        "translate",
        "ocr_only",
        "translate_only",
    ]
    assert [lbl for _aid, lbl in hotkeys.SNIP_MODE_ACTIONS] == [
        "Overlay",
        "Grab OCR",
        "Grab Translated",
        "OCR and Translate",
        "OCR Only",
        "Translate Only",
    ]

    ocr_only_item = hotkeys.normalize_snip_menu_item(
        {
            "id": "ocr_only",
            "label": "OCR Only",
            "action": "ocr_only",
            "icon": "mdi6.text-recognition",
            "show_text": True,
            "enabled": True,
            "row": 1,
        }
    )
    assert ocr_only_item is not None
    assert "task_settings" not in ocr_only_item

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    settings = SettingsManager()
    legacy_stock = [
        {"id": "translate", "label": "OCR and Translate", "action": "translate", "row": 1},
        {"id": "lens", "label": "Overlay (Lens)", "action": "lens", "row": 1},
        {"id": "grab_result", "label": "Grab Result", "action": "grab_result", "row": 1},
        {"id": "ocr_only", "label": "OCR Only", "action": "ocr_only", "row": 1},
        {"id": "copy_image", "label": "Copy Image", "action": "copy_image", "row": 2},
        {"id": "save_image", "label": "Save Image…", "action": "save_image", "row": 2},
        {"id": "cancel", "label": "Cancel", "action": "cancel", "row": 2},
    ]
    settings.set("snip_menu_items", legacy_stock)
    migrated = hotkeys.load_snip_menu_items(settings)
    assert [it["action"] for it in migrated if it["row"] == 1] == [
        "mode_picker",
        "run_mode",
        "separator",
        "copy_image",
        "save_image",
    ]
    assert [it["action"] for it in migrated if it["row"] == 2] == ["cancel"]

    customized = [
        {"id": "translate", "label": "Custom Label", "action": "translate", "row": 1},
        {"id": "lens", "label": "Overlay (Lens)", "action": "lens", "row": 1},
        {"id": "grab_result", "label": "Grab Result", "action": "grab_result", "row": 1},
        {"id": "ocr_only", "label": "OCR Only", "action": "ocr_only", "row": 1},
    ]
    settings.set("snip_menu_items", customized)
    kept = hotkeys.load_snip_menu_items(settings)
    assert [it["label"] for it in kept] == [
        "Custom Label",
        "Overlay (Lens)",
        "Grab Result",
        "OCR Only",
    ]


def test_quick_menu_2row_layout_and_row2_dropdown_overrides(app, monkeypatch, tmp_path):
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QKeyEvent
    from qfluentwidgets import (
        PushButton,
        TransparentTogglePushButton,
        TransparentToggleToolButton,
        TransparentToolButton,
    )

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda self: None)
    settings = SettingsManager()
    settings.set("snip_menu_max_rows", 2)

    items = hotkeys.load_snip_menu_items(settings)
    items.append(
        {
            "id": "extra_lens",
            "label": "Overlay",
            "action": "lens",
            "icon": "mdi6.google-lens",
            "show_text": True,
            "enabled": True,
            "row": 2,
        }
    )
    hotkeys.save_snip_menu_items(settings, items)

    ctrl = AppController(settings)
    fake_backend = SimpleNamespace(
        available_languages=lambda: ["auto", "en", "ja", "id"],
        language_display_name=lambda code: {"en": "English", "ja": "Japanese", "id": "Indonesian"}.get(code, code),
    )
    ctrl._backends = {"translators-google": fake_backend}
    ctrl._active_backend_name = "translators-google"
    ctrl.execute_snip_action = Mock()

    overlay = SnipOverlay(ctrl, screen_index=0)
    ctrl.snip_overlays = [overlay]
    try:
        overlay.action_bar.rebuild_actions()
        assert overlay.action_bar._row2_widget.isHidden() is False
        assert overlay.action_bar._hsep.isHidden() is False
        assert overlay.action_bar.mode_switch is not None
        assert overlay.action_bar.btn_run_mode is not None
        assert list(overlay.action_bar.mode_buttons.keys()) == [
            "lens",
            "grab_ocr",
            "grab_result",
            "translate",
            "ocr_only",
            "translate_only",
        ]
        assert overlay.action_bar.selected_mode() == "lens"
        assert isinstance(overlay.action_bar.mode_buttons["lens"], TransparentToggleToolButton)
        assert overlay.action_bar.mode_buttons["lens"].isChecked() is True
        assert overlay.action_bar.btn_run_mode.text() == "Overlay"
        assert overlay.action_bar.cb_ocr_engine is not None
        assert overlay.action_bar.btn_ocr_picker is not None
        assert isinstance(overlay.action_bar.btn_ocr_picker, TransparentToolButton)
        assert overlay.action_bar.cb_source_lang is not None
        assert overlay.action_bar.cb_target_lang is not None
        assert overlay.action_bar.btn_swap_languages is not None
        assert isinstance(overlay.action_bar.btn_swap_languages, TransparentToolButton)
        assert overlay.action_bar.btn_lens is not None
        assert overlay.action_bar.btn_lens.parent() is overlay.action_bar._row2_widget

        # Select mode + Row 2 dropdown values -> Run dispatches chosen mode with merged context
        from screen_translate.ui.widgets.suggestion_combo import SuggestionComboBox

        cb_ocr = overlay.action_bar.cb_ocr_engine
        cb_src = overlay.action_bar.cb_source_lang
        cb_tgt = overlay.action_bar.cb_target_lang
        assert isinstance(cb_src, SuggestionComboBox)
        assert isinstance(cb_tgt, SuggestionComboBox)
        assert cb_src.is_compact_mode() is True
        assert cb_tgt.is_compact_mode() is True
        assert cb_src.completer() is not None and cb_tgt.completer() is not None
        overlay.action_bar.mode_buttons["translate_only"].click()
        assert settings.get("snip_quick_menu_mode") == "translate_only"
        assert overlay.action_bar.mode_buttons["translate_only"].isChecked() is True
        assert overlay.action_bar.mode_buttons["lens"].isChecked() is False
        assert overlay.action_bar.btn_run_mode.text() == "Translate Only"
        cb_ocr.setCurrentIndex(cb_ocr.findData("PaddleOCR"))
        # Typing into the searchable Quick Menu combo commits selection and updates overrides
        cb_src.setText("Japanese")
        cb_src._onReturnPressed()
        assert cb_src.currentData() == "ja"
        assert overlay.action_bar._dropdown_overrides["source_lang"] == "ja"
        cb_tgt.setText("Indonesian")
        cb_tgt._onReturnPressed()
        assert cb_tgt.currentData() == "id"

        # Clicking Swap flips From (ja) and To (id)
        overlay.action_bar.btn_swap_languages.click()
        assert cb_src.currentData() == "id"
        assert cb_tgt.currentData() == "ja"

        from PyQt6.QtCore import QPoint

        overlay._start = QPoint(10, 10)
        overlay._current = QPoint(120, 80)
        overlay.action_bar.show()
        overlay.action_bar.btn_run_mode.click()
        ctrl.execute_snip_action.assert_called_once()
        assert ctrl.execute_snip_action.call_args.args[0] == "translate_only"
        ctx = ctrl.execute_snip_action.call_args.kwargs["task_context"]
        assert ctx is not None
        assert ctx["override_languages"] is True
        assert ctx["ocr_engine"] == "PaddleOCR"
        assert ctx["source_lang"] == "id"
        assert ctx["target_lang"] == "ja"

        # Pressing Enter while action_bar is visible also runs the selected mode
        ctrl.execute_snip_action.reset_mock()
        overlay._start = QPoint(10, 10)
        overlay._current = QPoint(120, 80)
        overlay.show()
        overlay.action_bar.show()
        overlay.action_bar.mode_buttons["grab_ocr"].click()
        assert settings.get("snip_quick_menu_mode") == "grab_ocr"
        assert overlay.action_bar.btn_run_mode.text() == "Grab OCR"
        enter_ev = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier)
        overlay.keyPressEvent(enter_ev)
        ctrl.execute_snip_action.assert_called_once()
        assert ctrl.execute_snip_action.call_args.args[0] == "grab_ocr"

        # Enabling show_text on Row 2 controls switches them to labeled buttons / labeled pickers
        # and enabling show_text on mode_picker switches it to labeled TransparentTogglePushButtons
        custom_items = hotkeys.load_snip_menu_items(settings)
        for entry in custom_items:
            if entry["action"] in {"swap_languages", "ocr_engine_picker", "source_lang_picker"}:
                entry["show_text"] = True
            elif entry["action"] == "mode_picker":
                entry["show_text"] = True
        hotkeys.save_snip_menu_items(settings, custom_items)
        overlay.action_bar.rebuild_actions()
        assert overlay.action_bar.mode_switch is not None
        assert overlay.action_bar.selected_mode() == "grab_ocr"
        assert isinstance(overlay.action_bar.mode_buttons["grab_ocr"], TransparentTogglePushButton)
        assert overlay.action_bar.mode_buttons["grab_ocr"].isChecked() is True
        assert overlay.action_bar.btn_run_mode.text() == "Grab OCR"
        assert overlay.action_bar.cb_source_lang.currentData() == "id"
        assert overlay.action_bar.cb_target_lang.currentData() == "ja"
        assert settings.get("sourceLang") == "auto"
        assert settings.get("targetLang") == "en"
        assert isinstance(overlay.action_bar.btn_swap_languages, PushButton)
        assert isinstance(overlay.action_bar.btn_ocr_picker, PushButton)

        # Assigning an item to Row 7 renders it dynamically in row 7
        row7_items = hotkeys.load_snip_menu_items(settings)
        for entry in row7_items:
            if entry["action"] == "copy_image":
                entry["row"] = 7
        hotkeys.save_snip_menu_items(settings, row7_items)
        overlay.action_bar.rebuild_actions()
        assert overlay.action_bar._row_widgets[7].isHidden() is False
        assert overlay.action_bar._row_widgets[3].isHidden() is True
        assert overlay.action_bar.btn_copy_img is not None
        assert overlay.action_bar.btn_copy_img.parent() is overlay.action_bar._row_widgets[7]

        # Moving all enabled items to Row 1 dynamically collapses extra rows and dividers
        single_row_items = [
            {**entry, "row": 1}
            for entry in hotkeys.load_snip_menu_items(settings)
            if entry["action"] in {"mode_picker", "run_mode", "copy_image", "cancel"}
        ]
        hotkeys.save_snip_menu_items(settings, single_row_items)
        overlay.action_bar.rebuild_actions()
        assert overlay.action_bar._row2_widget.isHidden() is True
        assert overlay.action_bar._hsep.isHidden() is True
        assert overlay.action_bar._row_widgets[7].isHidden() is True
        assert overlay.action_bar.cb_ocr_engine is None
        assert overlay.action_bar.btn_lens is None
    finally:
        overlay.cancel()
        overlay.deleteLater()
        ctrl.ocr._closed = True
        ctrl.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_builtin_sounds_exist_and_are_valid_wavs():
    for sid, _label, _rel in sound.BUILTIN_SOUNDS:
        wav_path = sound.builtin_sound_path(sid)
        assert wav_path is not None and wav_path.is_file(), f"Missing built-in sound: {sid}"
        with wave.open(str(wav_path), "rb") as wf:
            assert wf.getnchannels() >= 1
            assert wf.getframerate() > 0
            assert wf.getnframes() > 0


def test_sound_resolution_global_per_action_and_task_overrides(monkeypatch, tmp_path):
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    settings = SettingsManager()

    # Default capture sound is beep.wav (classic_beep), while shutter_soft remains selectable
    assert sound.DEFAULT_SOUND_BY_ACTION["capture"] == "classic_beep"
    assert "shutter_soft" in sound.BUILTIN_SOUND_MAP
    cap_play, cap_path, _ = sound.resolve_sound_for_action(settings, "capture")
    assert cap_play is True and cap_path is not None and cap_path.name == "beep.wav"
    assert sound.resolve_sound_path("shutter_soft") is not None
    assert sound.resolve_sound_path("shutter_soft").name == "shutter_soft.wav"  # type: ignore[union-attr]

    # Default plays with volume 80
    should_play, path, vol = sound.resolve_sound_for_action(settings, "translate_complete")
    assert should_play is True
    assert path is not None and path.name == "success_chord.wav"
    assert vol == 80

    # Global mute disables sound unless overridden with "yes"
    settings.set("sound_feedback_enabled", False)
    should_play, path, _vol = sound.resolve_sound_for_action(settings, "translate_complete")
    assert should_play is False and path is None

    should_play, path, _vol = sound.resolve_sound_for_action(
        settings,
        "translate_complete",
        task_context={"override_sound": True, "sound_enabled": "yes", "sound_file": "crystal_ping"},
    )
    assert should_play is True
    assert path is not None and path.name == "crystal_ping.wav"

    # Global enabled, per-action disabled, task force-mute "no"
    settings.set("sound_feedback_enabled", True)
    cfg = sound.load_sound_actions_config(settings)
    cfg["copy"]["enabled"] = False
    sound.save_sound_actions_config(settings, cfg)
    assert sound.resolve_sound_for_action(settings, "copy")[0] is False

    custom_wav = tmp_path / "custom.wav"
    custom_wav.write_bytes(sound.builtin_sound_path("subtle_tick").read_bytes())
    ok_cust, path_cust, _ = sound.resolve_sound_for_action(
        settings,
        "copy",
        task_context={"override_sound": True, "sound_enabled": "yes", "sound_file": str(custom_wav)},
    )
    assert ok_cust is True and path_cust == custom_wav

    assert (
        sound.resolve_sound_for_action(
            settings,
            "translate_complete",
            task_context={"override_sound": True, "sound_enabled": "no", "sound_file": ""},
        )[0]
        is False
    )

    # Zero volume suppresses playback
    settings.set("sound_feedback_volume", 0)
    assert sound.resolve_sound_for_action(settings, "translate_complete")[0] is False


def test_sound_settings_page_and_custom_task_override(app, monkeypatch, tmp_path):
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda self: None)
    monkeypatch.setattr(OCRController, "refresh", lambda self, _eng: None)
    monkeypatch.setattr(OCRController, "ensure_versions_loaded", lambda self, _eng: None)
    settings = SettingsManager()
    ctrl = AppController(settings)
    page = SettingsPage(ctrl)
    try:
        page.open_page("Sound")
        app.processEvents()
        w = page._sound_settings_widget
        assert w.table.rowCount() == len(sound.SOUND_ACTIONS)

        w.slider_volume.setValue(45)
        w._volume_debouncer.flush()
        assert settings.get("sound_feedback_volume") == 45

        w.chk_global_enabled.setChecked(False)
        assert settings.get("sound_feedback_enabled") is False
        assert w.table.isEnabled() is False

        w.chk_global_enabled.setChecked(True)
        chk_capture, cb_capture = w._action_rows["capture"]
        chk_capture.setChecked(False)
        cb_capture.setCurrentIndex(cb_capture.findData("crystal_ping"))
        loaded = sound.load_sound_actions_config(settings)
        assert loaded["capture"]["enabled"] is False
        assert loaded["capture"]["sound"] == "crystal_ping"

        dlg = CustomActionEditorDialog(ctrl, None)
        try:
            dlg._ed_name.setText("Quiet Custom")
            dlg._cb_sound_mode.setCurrentIndex(dlg._cb_sound_mode.findData("no"))
            custom_def = dlg.result_action()
            assert custom_def["sound_override"]["override_sound"] is True
            assert custom_def["sound_override"]["sound_enabled"] == "no"
        finally:
            dlg.close()
            dlg.deleteLater()
    finally:
        QThreadPool.globalInstance().waitForDone(3000)
        page.close()
        page.deleteLater()
        ctrl.ocr._closed = True
        ctrl.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_controller_plays_sound_on_actions_and_respects_live_suppression(app, monkeypatch, tmp_path):
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda self: None)
    settings = SettingsManager()
    ctrl = AppController(settings)

    played: list[tuple[str, int]] = []
    monkeypatch.setattr(
        sound,
        "_play_wav_backend",
        lambda path, vol: played.append((path.name, vol)) or True,
    )

    try:
        ctrl._last_translated_text = "Bonjour"
        ctrl.grab_latest_result_to_clipboard()
        assert played[-1][0] == "subtle_tick.wav"

        played.clear()
        ctrl._active_task_context = {"override_sound": True, "sound_enabled": "yes", "sound_file": "crystal_ping"}
        ctrl._on_translation_done("Translated")
        assert played == [("crystal_ping.wav", 80)]
        assert ctrl._active_task_context is None

        # Live monitoring ticks must NOT trigger sound spam
        played.clear()
        ctrl._active_task_context = {"live_monitoring": True}
        ctrl._on_ocr_done("Live tick text")
        assert played == []
    finally:
        ctrl.ocr._closed = True
        ctrl.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_changelog_modal_once_after_update_and_general_button(app, monkeypatch, tmp_path):
    from screen_translate import __version__
    from screen_translate.ui.pages.settings import general as general_settings
    from screen_translate.ui.widgets import (
        ChangelogDialog,
        load_changelog_text,
        mark_changelog_seen,
        parse_changelog_sections,
        should_show_update_changelog,
    )

    raw_text = load_changelog_text()
    sections = parse_changelog_sections(raw_text)
    assert sections and sections[0][0].startswith(f"V{__version__}")

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    settings = SettingsManager()

    # Fresh install -> silently records current version without competing with onboarding
    assert should_show_update_changelog(settings, "3.0.1") is False
    assert settings.get("last_seen_changelog_version") == "3.0.1"

    # Existing user upgrading (seen version differs or empty with onboarding already completed)
    settings.set("ocr_onboarding_completed", True)
    settings.set("last_seen_changelog_version", "3.0.0")
    assert should_show_update_changelog(settings, "3.0.1") is True
    mark_changelog_seen(settings, "3.0.1")
    assert should_show_update_changelog(settings, "3.0.1") is False

    # Upgraded legacy install (empty last_seen, onboarding done) -> shows once
    settings.set("last_seen_changelog_version", "")
    assert should_show_update_changelog(settings, "3.0.1") is True
    mark_changelog_seen(settings, "3.0.1")
    assert should_show_update_changelog(settings, "3.0.1") is False

    from qfluentwidgets import BodyLabel, Theme, setTheme

    for theme in (Theme.DARK, Theme.LIGHT):
        setTheme(theme, save=False)
        dlg = ChangelogDialog(updated_mode=True, current_version="3.0.1")
        try:
            assert "3.0.1" in dlg.windowTitle()
            assert len(dlg.timeline_cards) == len(sections)
            assert "V3.0.1" in dlg.plain_text()
            body_labels = dlg.findChildren(BodyLabel)
            assert body_labels
            assert any("<code " in lbl.text() for lbl in body_labels)
            assert all("`" not in lbl.text() for lbl in body_labels)
        finally:
            dlg.close()
            dlg.deleteLater()
            app.processEvents()

    mock_dialog = Mock()
    monkeypatch.setattr(general_settings, "ChangelogDialog", lambda *a, **kw: mock_dialog)
    dialog_ns = SimpleNamespace(
        s=settings,
        controller=SimpleNamespace(settings=settings, main_window=None, reopen_onboarding=Mock()),
    )
    gen_page = general_settings.build_general_page(dialog_ns)
    try:
        from qfluentwidgets import PushButton

        btn = gen_page.findChild(PushButton, "btn_view_changelog_general")
        assert btn is not None
        btn.click()
        mock_dialog.exec.assert_called_once()
    finally:
        gen_page.deleteLater()
        app.processEvents()


def test_onboarding_ready_page_includes_sound_feedback_switch(app, monkeypatch, tmp_path):
    from screen_translate.ui.windows.ocr_onboarding import OCROnboardingWindow

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda self: None)
    ctrl = AppController(SettingsManager())
    win = OCROnboardingWindow(ctrl)
    try:
        win._open_ready_page()
        app.processEvents()
        assert win._sw_sound_feedback.isChecked() is True
        win._sw_sound_feedback.setChecked(False)
        assert ctrl.settings.get("sound_feedback_enabled") is False
        win._sw_sound_feedback.setChecked(True)
        assert ctrl.settings.get("sound_feedback_enabled") is True
    finally:
        win.close()
        win.deleteLater()
        ctrl.ocr._closed = True
        ctrl.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_default_quick_menu_row2_order_and_capture_click_through_and_table_hover(app, monkeypatch, tmp_path):
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QHBoxLayout, QWidget
    from qfluentwidgets import LineEdit, TableWidget

    from screen_translate.ui.theme.utils import install_table_cell_hover_fix
    from screen_translate.ui.windows.capture_window import CaptureWindow

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda self: None)
    settings = SettingsManager()

    # 1. Verify default Quick Menu Row 1 & Row 2 item placement and order
    defaults = hotkeys.load_snip_menu_items(settings)
    row1 = [e["action"] for e in defaults if e["row"] == 1]
    row2 = [e["action"] for e in defaults if e["row"] == 2]
    assert row1 == ["mode_picker", "run_mode", "separator", "copy_image", "save_image"]
    assert row2 == [
        "ocr_engine_picker",
        "source_lang_picker",
        "swap_languages",
        "target_lang_picker",
        "reselect",
        "cancel",
    ]

    # 2. Verify CaptureWindow click-through toggle and floating controls bar visibility
    ctrl = AppController(settings)
    cap = CaptureWindow(ctrl)
    try:
        cap.show()
        app.processEvents()
        assert cap.is_click_through() is False
        assert cap.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents) is False

        cap.set_click_through(True)
        app.processEvents()
        assert settings.get("capture_window_click_through") is True
        assert cap.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents) is True
        assert cap._btn_click_through.isChecked() is True
        assert cap._controls_bar.isHidden() is False
        assert cap._size_grip.isHidden() is True

        cap.set_click_through(False)
        app.processEvents()
        assert settings.get("capture_window_click_through") is False
        assert cap.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents) is False
    finally:
        cap.close()
        cap.deleteLater()
        ctrl.ocr._closed = True
        ctrl.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()

    # 3. Verify install_table_cell_hover_fix sets hoverRow when hovering an embedded LineEdit
    install_table_cell_hover_fix()
    tbl = TableWidget()
    try:
        tbl.setRowCount(2)
        tbl.setColumnCount(1)
        tbl.setRowHeight(0, 40)
        tbl.setRowHeight(1, 40)
        wrap = QWidget(tbl)
        hl = QHBoxLayout(wrap)
        hl.setContentsMargins(2, 2, 2, 2)
        edit = LineEdit(wrap)
        hl.addWidget(edit)
        tbl.setCellWidget(1, 0, wrap)
        tbl.resize(300, 140)
        tbl.show()
        app.processEvents()

        QApplication.sendEvent(edit, QEvent(QEvent.Type.Enter))
        assert tbl.delegate.hoverRow == 1
    finally:
        tbl.close()
        tbl.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_dynamic_icons_and_live_theme_switch_without_restart(app, monkeypatch, tmp_path):
    from qfluentwidgets import Theme, qconfig, setTheme

    from screen_translate.ui.pages.settings import appearance as appearance_settings
    from screen_translate.ui.widgets.icons import load_qta_icon

    def _avg_opaque_luminance(icon_obj) -> float:
        img = icon_obj.pixmap(24, 24).toImage()
        vals: list[float] = []
        for y in range(img.height()):
            for x in range(img.width()):
                c = img.pixelColor(x, y)
                if c.alpha() >= 180:
                    vals.append(0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue())
        assert vals, "Expected opaque pixels in rendered QtAwesome icon"
        return sum(vals) / len(vals)

    # 1. Single load_qta_icon instance adapts dynamically between Dark and Light themes
    setTheme(Theme.DARK, save=False)
    terminal_icon = load_qta_icon("mdi6.console")
    dark_lum = _avg_opaque_luminance(terminal_icon)
    assert dark_lum > 180.0

    setTheme(Theme.LIGHT, save=False)
    light_lum = _avg_opaque_luminance(terminal_icon)
    assert light_lum < 80.0

    # 2. Appearance Settings applies theme live without showing Restart Required
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda self: None)
    monkeypatch.setattr(OCRController, "refresh", lambda self, _eng: None)
    monkeypatch.setattr(OCRController, "ensure_versions_loaded", lambda self, _eng: None)
    setTheme(Theme.DARK, save=False)
    settings = SettingsManager()
    settings.set("theme", "Dark")
    settings.set("use_fusion_base_style", False)
    app.setProperty("useFusionBaseStyle", False)

    ctrl = AppController(settings)
    page = SettingsPage(ctrl)
    try:
        page.open_page("Appearance")
        app.processEvents()
        assert page._theme_restart_notice.isHidden() is True

        idx_light = page._cb_theme.findText("Light")
        assert idx_light >= 0
        page._cb_theme.setCurrentIndex(idx_light)
        app.processEvents()

        assert settings.get("theme") == "Light"
        assert qconfig.theme == Theme.LIGHT
        assert appearance_settings._needs_restart(page, "Light") is False
        assert page._theme_restart_notice.isHidden() is True

        # Only toggling Fusion base style triggers the restart notice
        appearance_settings.on_fusion_base_style_changed(page, True)
        assert appearance_settings._needs_restart(page, "Light") is True
        assert page._theme_restart_notice.isHidden() is False
    finally:
        setTheme(Theme.DARK, save=False)
        QThreadPool.globalInstance().waitForDone(3000)
        page.close()
        page.deleteLater()
        ctrl.ocr._closed = True
        ctrl.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_quick_menu_modes_visibility_and_grab_behavior(app, monkeypatch, tmp_path):
    from PIL import Image

    from screen_translate.ui import controller as controller_module
    from screen_translate.ui.pages.main_window import MainWindow
    from screen_translate.ui.windows.floating_text_window import FloatingTextWindow

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda self: None)
    copied: list[str] = []
    monkeypatch.setattr(controller_module.pyperclip, "copy", copied.append)

    settings = SettingsManager()
    settings.set("save_history", False)
    settings.set("auto_copy_captured", False)
    settings.set("auto_copy_translated", False)
    settings.set("show_query_window_after_capture", True)
    settings.set("show_result_window_after_capture", True)

    ctrl = AppController(settings)
    mw = MainWindow(ctrl)
    qw = FloatingTextWindow(ctrl, role="q")
    rw = FloatingTextWindow(ctrl, role="res")
    ctrl.main_window = mw
    ctrl.query_window = qw
    ctrl.result_window = rw
    mw.show()

    recorded_runs: list[tuple[bool, bool]] = []

    def fake_run_ocr(
        _img,
        *,
        run_id=None,
        translate=True,
        grab_result=False,
        task_context=None,
    ):
        _ = run_id
        ctrl._active_task_context = dict(task_context) if task_context is not None else None
        ctrl._pending_ocr_translate = translate
        ctrl._pending_ocr_grab_result = grab_result
        recorded_runs.append((translate, grab_result))
        return True

    ctrl.run_ocr = fake_run_ocr  # type: ignore[method-assign]
    ctrl.run_translation = Mock(side_effect=lambda txt: ctrl._on_translation_done(f"TR:{txt}"))  # type: ignore[method-assign]

    img = Image.new("RGB", (20, 20), (10, 10, 10))
    try:
        # 1. grab_ocr -> OCR without translation, copies OCR text, keeps windows hidden
        qw.hide()
        rw.hide()
        copied.clear()
        ctrl.execute_snip_action("grab_ocr", img)
        assert recorded_runs[-1] == (False, True)
        ctrl._on_ocr_done("Hello OCR")
        app.processEvents()
        assert copied == ["Hello OCR"]
        assert qw.isVisible() is False
        assert rw.isVisible() is False

        # 2. grab_result (Grab Translated) -> OCR + translation, copies translated text, keeps windows hidden
        copied.clear()
        ctrl.execute_snip_action("grab_result", img)
        assert recorded_runs[-1] == (True, True)
        ctrl._on_ocr_done("Bonjour")
        app.processEvents()
        assert copied == ["TR:Bonjour"]
        assert qw.isVisible() is False
        assert rw.isVisible() is False

        # 3. ocr_only -> shows Query/OCR window ONLY and hides Result window
        rw.show()
        qw.hide()
        copied.clear()
        ctrl.execute_snip_action("ocr_only", img)
        assert recorded_runs[-1] == (False, False)
        assert rw.isVisible() is False
        ctrl._on_ocr_done("Only Source")
        app.processEvents()
        assert qw.isVisible() is True
        assert rw.isVisible() is False
        assert copied == []

        # 4. translate_only -> shows Result/Translate window ONLY and hides Query window
        qw.show()
        rw.hide()
        ctrl.execute_snip_action("translate_only", img)
        assert recorded_runs[-1] == (True, False)
        assert qw.isVisible() is False
        ctrl._on_ocr_done("Only Dest")
        app.processEvents()
        assert qw.isVisible() is False
        assert rw.isVisible() is True
    finally:
        qw.close()
        qw.deleteLater()
        rw.close()
        rw.deleteLater()
        mw.close()
        mw.deleteLater()
        ctrl.ocr._closed = True
        ctrl.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_snip_overlay_first_draw_quick_menu_geometry_divider_and_copy_icon_contrast(
    app, monkeypatch, tmp_path
):
    from PyQt6.QtCore import QPoint, QPointF, Qt
    from PyQt6.QtGui import QMouseEvent, QPixmap, QScreen
    from PyQt6.QtWidgets import QFrame
    from qfluentwidgets import Theme, setTheme

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda self: None)
    monkeypatch.setattr(QScreen, "grabWindow", lambda _self, *_a: QPixmap(800, 600))

    settings = SettingsManager()
    ctrl = AppController(settings)
    ctrl._backends = {
        "translators-google": SimpleNamespace(
            available_languages=lambda: ["auto", "en", "ja"],
            language_display_name=lambda code: {"en": "English", "ja": "Japanese"}.get(code, code),
        )
    }
    ctrl._active_backend_name = "translators-google"

    def _avg_icon_lum(icon) -> float:
        img = icon.pixmap(24, 24).toImage()
        vals = [
            0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue()
            for y in range(img.height())
            for x in range(img.width())
            if (c := img.pixelColor(x, y)).alpha() >= 180
        ]
        assert vals
        return sum(vals) / len(vals)

    setTheme(Theme.DARK, save=False)
    overlay = SnipOverlay(ctrl, screen_index=0)
    ctrl.snip_overlays = [overlay]
    try:
        overlay.start_snip(mode="menu")
        p1 = QPoint(40, 40)
        p2 = QPoint(260, 140)
        gp1 = overlay.mapToGlobal(p1)
        gp2 = overlay.mapToGlobal(p2)
        overlay.mousePressEvent(
            QMouseEvent(
                QMouseEvent.Type.MouseButtonPress,
                QPointF(p1),
                QPointF(gp1),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        overlay.mouseMoveEvent(
            QMouseEvent(
                QMouseEvent.Type.MouseMove,
                QPointF(p2),
                QPointF(gp2),
                Qt.MouseButton.NoButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        overlay.mouseReleaseEvent(
            QMouseEvent(
                QMouseEvent.Type.MouseButtonRelease,
                QPointF(p2),
                QPointF(gp2),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        app.processEvents()

        bar = overlay.action_bar
        assert bar.isVisible() is True
        assert bar.height() >= 64
        assert bar.width() >= 300
        assert bar.mode_switch is not None and bar.btn_run_mode is not None
        assert bar.mode_switch.height() == 30
        assert bar.btn_run_mode.height() == 30
        assert bar.mode_switch.geometry().right() < bar.btn_run_mode.geometry().left()

        row1 = bar._row_widgets[1]
        vseps = row1.findChildren(QFrame, "SnipActionBarVSep")
        assert len(vseps) == 1
        assert bar.btn_copy_img is not None and bar.btn_copy_img.parent() is row1
        assert bar.btn_save_img is not None and bar.btn_save_img.parent() is row1
        assert bar.btn_run_mode.geometry().right() < vseps[0].geometry().left()
        assert vseps[0].geometry().right() < bar.btn_copy_img.geometry().left()
        assert bar.btn_copy_img.geometry().right() < bar.btn_save_img.geometry().left()

        assert _avg_icon_lum(bar.btn_copy_img.icon()) > 180.0

        # Consecutive snip reuses cached controls via ensure_ready without teardown
        cached_switch = bar.mode_switch
        cached_src_combo = bar.cb_source_lang
        rebuild_spy = Mock(wraps=bar.rebuild_actions)
        bar.rebuild_actions = rebuild_spy  # type: ignore[method-assign]
        overlay.cancel()
        settings.set("snip_quick_menu_mode", "ocr_only")
        overlay.start_snip(mode="menu")
        app.processEvents()
        assert overlay._action_bar_dirty is False
        overlay.mousePressEvent(
            QMouseEvent(
                QMouseEvent.Type.MouseButtonPress,
                QPointF(p1),
                QPointF(gp1),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        overlay.mouseMoveEvent(
            QMouseEvent(
                QMouseEvent.Type.MouseMove,
                QPointF(p2),
                QPointF(gp2),
                Qt.MouseButton.NoButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        overlay.mouseReleaseEvent(
            QMouseEvent(
                QMouseEvent.Type.MouseButtonRelease,
                QPointF(p2),
                QPointF(gp2),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        assert rebuild_spy.call_count == 0
        assert bar.mode_switch is cached_switch
        assert bar.cb_source_lang is cached_src_combo
        assert bar.selected_mode() == "ocr_only"
        assert bar.btn_run_mode.text() == "OCR Only"

        # Changing theme triggers a clean rebuild through ensure_ready
        setTheme(Theme.LIGHT, save=False)
        bar.ensure_ready()
        app.processEvents()
        assert rebuild_spy.call_count == 1
        assert _avg_icon_lum(bar.btn_copy_img.icon()) < 80.0
    finally:
        setTheme(Theme.DARK, save=False)
        overlay.cancel()
        overlay.deleteLater()
        ctrl.ocr._closed = True
        ctrl.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()

