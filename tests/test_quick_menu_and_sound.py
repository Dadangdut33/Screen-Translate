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


def test_quick_menu_2row_layout_and_row2_dropdown_overrides(app, monkeypatch, tmp_path):
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda self: None)
    settings = SettingsManager()
    settings.set("snip_menu_max_rows", 2)
    settings.set("snip_menu_show_ocr_dropdown", True)
    settings.set("snip_menu_show_source_lang_dropdown", True)
    settings.set("snip_menu_show_target_lang_dropdown", True)

    items = hotkeys.load_snip_menu_items(settings)
    items[1]["row"] = 2  # Place lens on Row 2 alongside dropdowns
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
        assert overlay.action_bar.cb_ocr_engine is not None
        assert overlay.action_bar.cb_source_lang is not None
        assert overlay.action_bar.cb_target_lang is not None
        assert overlay.action_bar.btn_lens is not None
        assert overlay.action_bar.btn_lens.parent() is overlay.action_bar._row2_widget

        # Select specific dropdown values -> merged into task_context when clicking action
        cb_ocr = overlay.action_bar.cb_ocr_engine
        cb_src = overlay.action_bar.cb_source_lang
        cb_tgt = overlay.action_bar.cb_target_lang
        cb_ocr.setCurrentIndex(cb_ocr.findData("PaddleOCR"))
        cb_src.setCurrentIndex(cb_src.findData("ja"))
        cb_tgt.setCurrentIndex(cb_tgt.findData("id"))

        from PyQt6.QtCore import QPoint

        overlay._start = QPoint(10, 10)
        overlay._current = QPoint(120, 80)
        overlay.action_bar.btn_translate.click()
        ctrl.execute_snip_action.assert_called_once()
        ctx = ctrl.execute_snip_action.call_args.kwargs["task_context"]
        assert ctx is not None
        assert ctx["override_languages"] is True
        assert ctx["ocr_engine"] == "PaddleOCR"
        assert ctx["source_lang"] == "ja"
        assert ctx["target_lang"] == "id"

        # Switching to 1 row hides Row 2 widget and dropdowns
        settings.set("snip_menu_max_rows", 1)
        overlay.action_bar.rebuild_actions()
        assert overlay.action_bar._row2_widget.isHidden() is True
        assert overlay.action_bar.cb_ocr_engine is None
        assert overlay.action_bar.btn_lens.parent() is overlay.action_bar._row1_widget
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
