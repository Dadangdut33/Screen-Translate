"""Tests for QTranslate-style Quick Translate popup, selection grabber, and default keybinds."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

from PyQt6.QtCore import QPoint, QThreadPool
from PyQt6.QtGui import QClipboard
from PyQt6.QtWidgets import QApplication

from screen_translate.config import settings as settings_module
from screen_translate.config.settings import SettingsManager
from screen_translate.core.selection_grab import SelectionGrabber
from screen_translate.ipc import handle_ipc_request
from screen_translate.ui import hotkeys
from screen_translate.ui.windows.quick_translate_popup import (
    QuickTranslatePopup,
    _friendly_engine_name,
)


class _StubBackend:
    def __init__(self, name: str, prefix: str = "TR") -> None:
        self.name = name
        self._prefix = prefix
        self.calls: list[tuple[str, str, str]] = []

    def available_languages(self) -> list[str]:
        return ["auto", "en", "es", "ja"]

    def translate(self, text: str, source: str, target: str) -> str:
        self.calls.append((text, source, target))
        return f"{self._prefix}[{source}->{target}]: {text}"


def test_default_hotkey_bindings_prioritize_lens_qtranslate_and_vn_mode():
    defaults = hotkeys.default_hotkey_bindings()
    by_action = {b["action"]: b for b in defaults}

    assert by_action["snip_lens"]["shortcut"] == "ctrl+alt+t"
    assert by_action["snip_lens"]["enabled"] is True

    assert by_action["snip"]["shortcut"] == "ctrl+alt+s"
    assert by_action["snip"]["enabled"] is True

    assert by_action["quick_translate"]["shortcut"] == "ctrl+alt+q"
    assert by_action["quick_translate"]["enabled"] is True

    assert by_action["send_selection_to_main"]["shortcut"] == "ctrl+alt+w"
    assert by_action["send_selection_to_main"]["enabled"] is False

    assert by_action["capture_toggle"]["shortcut"] == "ctrl+alt+c"
    assert by_action["capture_toggle"]["enabled"] is True

    vn = by_action["capture_lens"]
    assert vn["shortcut"] == "space"
    assert vn["delay_ms"] == 500
    assert vn["enabled"] is False
    assert hotkeys.format_pynput_hotkey(vn["shortcut"]) == "<space>"


def test_selection_grabber_captures_and_restores_clipboard(app):
    clipboard = QApplication.clipboard()
    assert clipboard is not None
    clipboard.setText("existing-clipboard-value", QClipboard.Mode.Clipboard)

    results: list[str] = []

    def fake_copy() -> None:
        clipboard.setText("selected phrase", QClipboard.Mode.Clipboard)

    grabber = SelectionGrabber(copy_trigger=fake_copy, poll_interval_ms=10, timeout_ms=120)
    grabber.captured.connect(results.append)
    grabber.grab()

    for _ in range(30):
        app.processEvents()
        if results:
            break
        QApplication.processEvents()
        from PyQt6.QtTest import QTest

        QTest.qWait(15)

    assert results == ["selected phrase"]
    assert clipboard.text(QClipboard.Mode.Clipboard) == "existing-clipboard-value"
    grabber.deleteLater()


def test_quick_translate_popup_translates_switches_engine_and_sends_to_main(app, monkeypatch, tmp_path):
    from PyQt6.QtTest import QTest

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    settings = SettingsManager()
    settings.set("sourceLang", "en")
    settings.set("targetLang", "es")
    settings.set("save_history", False)

    google = _StubBackend("translators-google", prefix="G")
    deepl = _StubBackend("translators-deepl", prefix="D")
    opened_in_main: list[tuple[str, str, str | None, str | None, str | None]] = []

    ctrl = SimpleNamespace(
        settings=settings,
        _backends={"translators-google": google, "translators-deepl": deepl},
        _last_translated_text="",
        history_window=None,
        main_window=None,
        active_backend_name=lambda: "translators-google",
        available_backend_names=lambda: ["translators-google", "translators-deepl"],
        normalize_backend_language_code=lambda _engine, code: code,
        open_translation_in_main_window=lambda src, res, *, source_lang=None, target_lang=None, engine=None: (
            opened_in_main.append((src, res, source_lang, target_lang, engine))
        ),
    )

    assert _friendly_engine_name("translators-google") == "Google Translate"
    assert _friendly_engine_name("translators-deepl") == "DeepL"

    popup = QuickTranslatePopup(ctrl)
    try:
        popup.show_for_text("Hello world", anchor_pos=QPoint(100, 100))
        QThreadPool.globalInstance().waitForDone(3000)
        app.processEvents()
        QTest.qWait(20)
        app.processEvents()

        assert popup.lbl_result.text() == "G[en->es]: Hello world"
        assert ctrl._last_translated_text == "G[en->es]: Hello world"
        assert not popup.lbl_status.isVisible()

        # Toggle original preview (clear Show Original / Hide Original button)
        assert popup.btn_toggle_original.text() == "Show Original"
        popup.btn_toggle_original.click()
        assert popup.lbl_original.isVisible()
        assert popup.btn_toggle_original.text() == "Hide Original"
        assert "Hello world" in popup.lbl_original.text()
        assert popup.cb_engine.maxVisibleItems() == 10
        assert popup.cb_source.maxVisibleItems() == 10
        assert popup.cb_target.maxVisibleItems() == 10

        # Switch engine to DeepL and verify immediate re-translation
        deepl_idx = popup.cb_engine.findData("translators-deepl")
        assert deepl_idx >= 0
        popup.cb_engine.setCurrentIndex(deepl_idx)
        QThreadPool.globalInstance().waitForDone(3000)
        app.processEvents()
        QTest.qWait(20)
        app.processEvents()

        assert popup.lbl_result.text() == "D[en->es]: Hello world"

        # Swap languages (en <-> es)
        popup._swap_languages()
        QThreadPool.globalInstance().waitForDone(3000)
        app.processEvents()
        QTest.qWait(20)
        app.processEvents()

        assert popup.lbl_result.text() == "D[es->en]: Hello world"

        # Pin toggle
        popup.btn_pin.setChecked(True)
        assert popup._pinned is True

        # Open in Main Window transfers existing translation without re-querying
        calls_before = len(deepl.calls)
        popup.btn_send_main.click()
        assert len(deepl.calls) == calls_before
        assert opened_in_main == [("Hello world", "D[es->en]: Hello world", "es", "en", "translators-deepl")]
        assert not popup.isVisible()
    finally:
        popup.close()
        popup.deleteLater()
        app.processEvents()


def test_capture_window_inline_engine_language_and_util_buttons(app, monkeypatch, tmp_path):
    from qfluentwidgets import PrimaryPushButton

    from screen_translate.ui.windows.capture_window import CaptureWindow

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    settings = SettingsManager()
    settings.set("sourceLang", "en")
    settings.set("targetLang", "es")

    google = _StubBackend("translators-google")
    deepl = _StubBackend("translators-deepl")
    active = {"name": "translators-google"}
    restore_mock = Mock()
    show_translate_mock = Mock()

    ctrl = SimpleNamespace(
        settings=settings,
        _backends={"translators-google": google, "translators-deepl": deepl},
        main_window=SimpleNamespace(
            _restore_state=restore_mock,
            show_translate_page=show_translate_mock,
            show_and_raise=Mock(),
        ),
        active_backend_name=lambda: active["name"],
        available_backend_names=lambda: ["translators-google", "translators-deepl", "None"],
        set_active_backend=lambda name: active.__setitem__("name", name),
        active_ocr_backend_name=lambda: "Tesseract",
        resolve_ocr_language_for_backend=lambda _eng, code: None if code == "ja" else code,
        capture_unavailable_reason=lambda: "",
        get_capture_region=lambda: None,
    )

    win = CaptureWindow(ctrl)
    try:
        # CaptureWindow is always on top (no pin toggle), uses PrimaryPushButton for trigger, and caps dropdown height
        assert not hasattr(win, "_btn_pin")
        assert win.is_always_on_top() is True
        assert isinstance(win._btn_capture_trigger, PrimaryPushButton)
        assert win._btn_mode_lens.isCheckable() and win._btn_mode_capture.isCheckable()
        assert win.cb_engine.maxVisibleItems() == 10
        assert win.cb_source.maxVisibleItems() == 10
        assert win.cb_target.maxVisibleItems() == 10
        # "None" is not in the engine dropdown; it is represented by chk_no_translation
        assert win.cb_engine.findData("None") == -1

        # Language list mirrors MainWindow: friendly names + ⚠ marker for OCR-incompatible source languages
        ja_idx = win.cb_source.findData("ja")
        en_idx = win.cb_source.findData("en")
        assert ja_idx >= 0 and en_idx >= 0
        assert "Japanese" in win.cb_source.itemText(ja_idx)
        assert "\u26a0" in win.cb_source.itemText(ja_idx)
        assert win.cb_source.itemText(en_idx) == "English"

        # Change engine from CaptureWindow toolbar
        deepl_idx = win.cb_engine.findData("translators-deepl")
        assert deepl_idx >= 0
        win.cb_engine.setCurrentIndex(deepl_idx)
        assert active["name"] == "translators-deepl"
        assert restore_mock.called

        # Swap languages from CaptureWindow toolbar
        win._swap_languages()
        assert settings.get("sourceLang") == "es"
        assert settings.get("targetLang") == "en"

        # Toggle OCR Only mode: disables target language, swap, and engine while keeping source enabled
        win.chk_no_translation.setChecked(True)
        assert active["name"] == "None"
        assert not win.cb_target.isEnabled()
        assert not win._btn_swap.isEnabled()
        assert not win.cb_engine.isEnabled()
        assert win.cb_source.isEnabled()

        # Uncheck OCR Only mode: restores selected engine and re-enables target language
        win.chk_no_translation.setChecked(False)
        assert active["name"] == "translators-deepl"
        assert win.cb_target.isEnabled()
        assert win._btn_swap.isEnabled()
        assert win.cb_engine.isEnabled()

        # Open Main Window utility button routes to Translate page
        win._btn_open_main.click()
        show_translate_mock.assert_called_once()
    finally:
        win.close()
        win.deleteLater()
        app.processEvents()


def test_ipc_quick_translate_and_send_selection_do_not_require_ocr(app, monkeypatch, tmp_path):
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    settings = SettingsManager()
    quick_mock = Mock(return_value=True)
    send_mock = Mock(return_value=True)

    ctrl = SimpleNamespace(
        settings=settings,
        _backends={},
        main_window=None,
        capture_unavailable_reason=lambda: "No OCR engine ready",
        quick_translate_selection=quick_mock,
        send_selection_to_main_window=send_mock,
    )

    resp1 = handle_ipc_request(ctrl, {"action": "quick-translate", "text": "Bonjour"})
    resp2 = handle_ipc_request(ctrl, {"action": "send-selection", "text": "Hallo"})
    assert resp1["ok"] is True
    assert resp2["ok"] is True

    app.processEvents()
    quick_mock.assert_called_once_with(text="Bonjour")
    send_mock.assert_called_once_with(text="Hallo")
