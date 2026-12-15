"""Tests for QTranslate-style Quick Translate popup, selection grabber, and default keybinds."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

from PyQt6.QtCore import QPoint, Qt, QThreadPool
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

    assert by_action["snip_lens"]["shortcut"] == "shift+alt+t"
    assert by_action["snip_lens"]["enabled"] is True

    assert by_action["snip"]["shortcut"] == "shift+alt+s"
    assert by_action["snip"]["enabled"] is True

    assert by_action["quick_translate"]["shortcut"] == "shift+alt+q"
    assert by_action["quick_translate"]["enabled"] is True

    assert by_action["send_selection_to_main"]["shortcut"] == "shift+alt+w"
    assert by_action["send_selection_to_main"]["enabled"] is False

    assert by_action["send_selection_to_dictionary"]["shortcut"] == "shift+alt+d"
    assert by_action["send_selection_to_dictionary"]["enabled"] is False

    assert by_action["capture_toggle"]["shortcut"] == "shift+alt+c"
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
        ctrl.main_window = Mock()
        popup.btn_save.click()
        ctrl.main_window.save_translation_for_review.assert_called_once_with(
            popup, "Hello world", "G[en->es]: Hello world", as_card=True, languages=("en", "es"),
        )
        ctrl.main_window = None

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
    from qfluentwidgets import PushButton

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
        # CaptureWindow is always on top (no pin toggle), has trigger + Lens/Capture mode toggle, and caps dropdown height
        assert not hasattr(win, "_btn_pin")
        assert win.is_always_on_top() is True
        assert isinstance(win._btn_capture_trigger, PushButton)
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
        from PyQt6.QtCore import Qt

        from screen_translate.ui.widgets.suggestion_combo import SuggestionComboBox

        assert isinstance(win.cb_source, SuggestionComboBox)
        assert isinstance(win.cb_target, SuggestionComboBox)
        assert win.cb_source.completer() is not None
        assert win.cb_source.completer().filterMode() == Qt.MatchFlag.MatchContains
        # Searchable typing commits language selection and updates settings
        win.cb_source.setText("Spanish")
        win.cb_source._onReturnPressed()
        assert win.cb_source.currentData() == "es"
        assert settings.get("sourceLang") == "es"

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
    dict_mock = Mock(return_value=True)

    ctrl = SimpleNamespace(
        settings=settings,
        _backends={},
        main_window=None,
        capture_unavailable_reason=lambda: "No OCR engine ready",
        quick_translate_selection=quick_mock,
        send_selection_to_main_window=send_mock,
        send_selection_to_dictionary=dict_mock,
    )

    resp1 = handle_ipc_request(ctrl, {"action": "quick-translate", "text": "Bonjour"})
    resp2 = handle_ipc_request(ctrl, {"action": "send-selection", "text": "Hallo"})
    resp3 = handle_ipc_request(ctrl, {"action": "send-selection-dict", "text": "食べる"})
    assert resp1["ok"] is True
    assert resp2["ok"] is True
    assert resp3["ok"] is True

    app.processEvents()
    quick_mock.assert_called_once_with(text="Bonjour")
    send_mock.assert_called_once_with(text="Hallo")
    dict_mock.assert_called_once_with(text="食べる")


def test_quick_translate_reuses_previous_result_when_triggered_twice(app, monkeypatch, tmp_path):
    from PyQt6.QtTest import QTest

    from screen_translate.ui.controller import AppController
    from screen_translate.ui.ocr_controller import OCRController

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda self: None)
    settings = SettingsManager()
    settings.set("sourceLang", "en")
    settings.set("targetLang", "es")
    settings.set("save_history", False)

    ctrl = AppController(settings)
    google = _StubBackend("translators-google", prefix="G")
    ctrl._backends = {"translators-google": google}
    ctrl.active_backend_name = lambda: "translators-google"  # type: ignore[method-assign]
    ctrl.available_backend_names = lambda: ["translators-google"]  # type: ignore[method-assign]
    ctrl.normalize_backend_language_code = lambda _e, code: code  # type: ignore[method-assign]

    try:
        # Empty input without fallback_to_previous still reports No Selection
        popup = ctrl._ensure_quick_translate_popup()
        popup.show_for_text("", anchor_pos=QPoint(100, 100))
        app.processEvents()
        assert popup.lbl_status.text() == "No Selection"

        # 1st translation caches the key & result
        popup.show_for_text("Hello world", anchor_pos=QPoint(100, 100))
        QThreadPool.globalInstance().waitForDone(3000)
        app.processEvents()
        QTest.qWait(20)
        app.processEvents()
        assert popup.lbl_result.text() == "G[en->es]: Hello world"
        assert len(google.calls) == 1

        # 2nd show_for_text with identical text/engine/languages reuses cached result
        popup.show_for_text("Hello world", anchor_pos=QPoint(120, 120))
        app.processEvents()
        assert popup.lbl_result.text() == "G[en->es]: Hello world"
        assert not popup.lbl_status.isVisible()
        assert len(google.calls) == 1

        # Changing target language invalidates cache and triggers a fresh backend call
        popup.show_for_text("Hello world", anchor_pos=QPoint(120, 120), target_lang="ja")
        QThreadPool.globalInstance().waitForDone(3000)
        app.processEvents()
        QTest.qWait(20)
        app.processEvents()
        assert popup.lbl_result.text() == "G[en->ja]: Hello world"
        assert len(google.calls) == 2

        # 2nd quick_translate_selection while popup is visible hides popup before grabbing
        # and falls back to the cached previous translation if selection grab yields ""
        observed_visible_during_grab: list[bool] = []

        def _fake_grab(callback) -> None:
            observed_visible_during_grab.append(popup.isVisible())
            callback("")

        ctrl._grab_selected_text_async = _fake_grab  # type: ignore[method-assign]
        assert popup.isVisible()
        ctrl.quick_translate_selection(anchor_pos=QPoint(140, 140))
        app.processEvents()
        assert observed_visible_during_grab == [False]
        assert popup.isVisible()
        assert popup.lbl_result.text() == "G[en->ja]: Hello world"
        assert not popup.lbl_status.isVisible()
    finally:
        if ctrl.quick_translate_popup is not None:
            ctrl.quick_translate_popup.close()
        ctrl.ocr._closed = True
        ctrl.deleteLater()
        app.processEvents()


def test_quick_translate_and_send_to_main_ignore_ocr_only_mode_and_persist_changes(
    app, monkeypatch, tmp_path
):
    from PyQt6.QtTest import QTest

    from screen_translate.ui.controller import AppController
    from screen_translate.ui.ocr_controller import OCRController

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda self: None)
    settings = SettingsManager()
    settings.set("sourceLang", "en")
    settings.set("targetLang", "es")
    settings.set("save_history", False)

    ctrl = AppController(settings)
    google = _StubBackend("translators-google", prefix="G")
    deepl = _StubBackend("translators-deepl", prefix="D")
    ctrl._backends = {
        "translators-google": google,
        "translators-deepl": deepl,
    }
    ctrl.normalize_backend_language_code = lambda _e, code: code  # type: ignore[method-assign]
    warnings: list[tuple[str, str]] = []
    ctrl._show_warning = lambda title, msg: warnings.append((title, msg))  # type: ignore[method-assign]

    # Select DeepL first, then enable OCR-only mode
    ctrl.set_active_backend("translators-deepl")
    ctrl.set_translation_disabled(True)
    assert ctrl.is_translation_disabled() is True
    assert ctrl.active_backend_name() == "None"
    assert settings.get("last_translation_engine") == "translators-deepl"
    assert ctrl.preferred_translation_backend_name() == "translators-deepl"

    try:
        # 1. QuickTranslatePopup picks remembered engine (DeepL), not index 0 (Google)
        popup = ctrl._ensure_quick_translate_popup()
        popup.show_for_text("Hello world", anchor_pos=QPoint(100, 100))
        QThreadPool.globalInstance().waitForDone(3000)
        app.processEvents()
        QTest.qWait(20)
        app.processEvents()

        assert popup.cb_engine.currentData() == "translators-deepl"
        assert popup.lbl_result.text() == "D[en->es]: Hello world"
        assert ctrl.is_translation_disabled() is True

        # 2. Language changes and swaps in QuickTranslatePopup persist to settings and stay saved
        ja_tgt_idx = popup.cb_target.findData("ja")
        assert ja_tgt_idx >= 0
        popup.cb_target.setCurrentIndex(ja_tgt_idx)
        QThreadPool.globalInstance().waitForDone(3000)
        app.processEvents()
        QTest.qWait(20)
        app.processEvents()

        assert settings.get("targetLang") == "ja"
        assert popup.lbl_result.text() == "D[en->ja]: Hello world"
        assert ctrl.is_translation_disabled() is True

        popup._swap_languages()
        QThreadPool.globalInstance().waitForDone(3000)
        app.processEvents()
        QTest.qWait(20)
        app.processEvents()

        assert settings.get("sourceLang") == "ja"
        assert settings.get("targetLang") == "en"
        assert popup.lbl_result.text() == "D[ja->en]: Hello world"

        popup.close()
        app.processEvents()

        # Reopening popup without overrides preserves the saved languages
        popup.show_for_text("Good morning", anchor_pos=QPoint(120, 120))
        QThreadPool.globalInstance().waitForDone(3000)
        app.processEvents()
        QTest.qWait(20)
        app.processEvents()
        assert popup.cb_source.currentData() == "ja"
        assert popup.cb_target.currentData() == "en"
        assert popup.lbl_result.text() == "D[ja->en]: Good morning"

        # 3. Switching engine in QuickTranslatePopup updates last_translation_engine without disabling OCR-only mode
        google_idx = popup.cb_engine.findData("translators-google")
        assert google_idx >= 0
        popup.cb_engine.setCurrentIndex(google_idx)
        QThreadPool.globalInstance().waitForDone(3000)
        app.processEvents()
        QTest.qWait(20)
        app.processEvents()

        assert settings.get("last_translation_engine") == "translators-google"
        assert ctrl.is_translation_disabled() is True
        assert ctrl.active_backend_name() == "None"
        assert popup.lbl_result.text() == "G[ja->en]: Good morning"

        # 4. send_selection_to_main_window translates using remembered engine even in OCR-only mode
        ctrl.set_active_backend("translators-deepl")
        ctrl.set_translation_disabled(True)
        ctrl._last_translated_text = ""
        completed: list[str] = []
        ctrl.translation_completed.connect(completed.append)

        assert ctrl.send_selection_to_main_window(text="Send me") is True
        QThreadPool.globalInstance().waitForDone(3000)
        app.processEvents()
        QTest.qWait(20)
        app.processEvents()

        assert warnings == []
        assert completed == ["D[ja->en]: Send me"]
        assert ctrl.is_translation_disabled() is True
        assert ctrl.active_backend_name() == "None"

        # 5. open_translation_in_main_window persists languages & last_translation_engine while preserving OCR-only mode
        ctrl.open_translation_in_main_window(
            "Hello",
            "Hola",
            source_lang="en",
            target_lang="es",
            engine="translators-google",
        )
        assert settings.get("sourceLang") == "en"
        assert settings.get("targetLang") == "es"
        assert settings.get("last_translation_engine") == "translators-google"
        assert ctrl.is_translation_disabled() is True
        assert ctrl.active_backend_name() == "None"
    finally:
        if ctrl.quick_translate_popup is not None:
            ctrl.quick_translate_popup.close()
        ctrl.ocr._closed = True
        ctrl.deleteLater()
        app.processEvents()


def test_quick_translate_popup_wrap_text_toggle_and_persistence(app, monkeypatch, tmp_path):
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    settings = SettingsManager()
    stub = _StubBackend("translators-google", "G")
    ctrl = SimpleNamespace(
        settings=settings,
        _backends={"translators-google": stub},
        active_backend_name=lambda: "translators-google",
        available_backend_names=lambda: ["translators-google"],
        normalize_backend_language_code=lambda _e, code: code,
        main_window=None,
        capture_window=None,
        history_window=None,
        _last_translated_text="",
    )

    popup = QuickTranslatePopup(ctrl)
    try:
        assert settings.get("quick_translate_wrap_text", True) is True
        assert popup.btn_wrap.isChecked() is True
        assert popup.lbl_result.wordWrap() is True
        assert popup.lbl_original.wordWrap() is True
        assert popup._scroll.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff

        popup.btn_wrap.click()
        app.processEvents()
        assert popup.btn_wrap.isChecked() is False
        assert popup.lbl_result.wordWrap() is False
        assert popup.lbl_original.wordWrap() is False
        assert popup._scroll.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAsNeeded
        assert settings.get("quick_translate_wrap_text") is False

        popup2 = QuickTranslatePopup(ctrl)
        try:
            assert popup2.btn_wrap.isChecked() is False
            assert popup2.lbl_result.wordWrap() is False
            assert popup2._scroll.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAsNeeded
        finally:
            popup2.close()
            popup2.deleteLater()
    finally:
        popup.close()
        popup.deleteLater()
        app.processEvents()


def test_send_selection_to_dictionary_detects_language_and_handles_empty(app, monkeypatch, tmp_path):
    from screen_translate.ui.controller import AppController
    from screen_translate.ui.ocr_controller import OCRController

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda self: None)
    monkeypatch.setattr("screen_translate.ui.controller.play_action_sound", lambda *_a, **_kw: None)

    settings = SettingsManager()
    settings.set("sourceLang", "en")
    ctrl = AppController(settings)
    try:
        lookups: list[tuple[str, str, bool]] = []
        monkeypatch.setattr(
            ctrl,
            "lookup_dictionary_word",
            lambda word, language="auto", anchor_pos=None, allow_language_change=False: lookups.append(
                (word, language, allow_language_change)
            )
            or True,
        )

        assert ctrl.send_selection_to_dictionary(text="おはようございます", anchor_pos=QPoint(100, 100)) is True
        assert ctrl.send_selection_to_dictionary(text="안녕하세요", anchor_pos=QPoint(100, 100)) is True
        assert ctrl.send_selection_to_dictionary(text="привет", anchor_pos=QPoint(100, 100)) is True
        assert ctrl.send_selection_to_dictionary(text="hello", anchor_pos=QPoint(100, 100)) is True
        assert ctrl.send_selection_to_dictionary(
            text="漢字",
            anchor_pos=QPoint(100, 100),
            task_context={"override_languages": True, "source_lang": "zh-CN"},
        ) is True

        assert lookups == [
            ("おはようございます", "ja", True),
            ("안녕하세요", "ko", True),
            ("привет", "ru", True),
            ("hello", "auto", True),
            ("漢字", "zh", True),
        ]

        # Empty selection opens DictionaryPopup with a clean hint message
        assert ctrl.send_selection_to_dictionary(text="   ", anchor_pos=QPoint(100, 100)) is True
        app.processEvents()
        assert ctrl.dictionary_popup is not None
        assert ctrl.dictionary_popup.lbl_subtitle.text() == "No Selection"
        assert ctrl.dictionary_popup.isVisible() is True
    finally:
        if ctrl.dictionary_popup is not None:
            ctrl.dictionary_popup.close()
        ctrl.ocr._closed = True
        ctrl.deleteLater()
        app.processEvents()


def test_selection_grabber_cancel_and_empty_clipboard_restore(app):
    from PyQt6.QtTest import QTest

    clipboard = QApplication.clipboard()
    assert clipboard is not None

    # 1. Empty initial clipboard must be cleared (not left polluted with grabbed text)
    clipboard.clear(QClipboard.Mode.Clipboard)
    grabbed_empty_prev: list[str] = []
    grabber1 = SelectionGrabber(
        copy_trigger=lambda: clipboard.setText("dict word", QClipboard.Mode.Clipboard),
        poll_interval_ms=10,
        timeout_ms=200,
    )
    grabber1.captured.connect(grabbed_empty_prev.append)
    grabber1.grab()
    for _ in range(30):
        app.processEvents()
        if grabbed_empty_prev:
            break
        QTest.qWait(15)
    assert grabbed_empty_prev == ["dict word"]
    assert clipboard.text(QClipboard.Mode.Clipboard) == ""

    # 2. Cancelling an active grabber prevents captured emission and preserves original clipboard
    clipboard.setText("original clip", QClipboard.Mode.Clipboard)
    cancelled_out: list[str] = []
    second_out: list[str] = []
    grabber2 = SelectionGrabber(
        copy_trigger=lambda: None,
        poll_interval_ms=20,
        timeout_ms=300,
    )
    grabber2.captured.connect(cancelled_out.append)
    grabber2.grab()
    saved_prev = grabber2.cancel()
    assert saved_prev == "original clip"

    grabber3 = SelectionGrabber(
        copy_trigger=lambda: clipboard.setText("new selection", QClipboard.Mode.Clipboard),
        poll_interval_ms=10,
        timeout_ms=200,
        initial_previous_clipboard=saved_prev,
    )
    grabber3.captured.connect(second_out.append)
    grabber3.grab()
    for _ in range(30):
        app.processEvents()
        if second_out:
            break
        QTest.qWait(15)
    assert cancelled_out == []
    assert second_out == ["new selection"]
    assert clipboard.text(QClipboard.Mode.Clipboard) == "original clip"


def test_quick_translate_and_dictionary_popup_hide_sibling_and_avoid_stale_text(
    app, monkeypatch, tmp_path
):
    from PyQt6.QtTest import QTest

    from screen_translate.ui.controller import AppController
    from screen_translate.ui.ocr_controller import OCRController

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda self: None)
    monkeypatch.setattr("screen_translate.ui.controller.play_action_sound", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        "screen_translate.ui.windows.dictionary_popup.lookup_dictionary",
        lambda *_a, **_kw: [],
    )

    settings = SettingsManager()
    settings.set("sourceLang", "en")
    settings.set("targetLang", "es")
    settings.set("save_history", False)

    ctrl = AppController(settings)
    google = _StubBackend("translators-google", prefix="G")
    ctrl._backends = {"translators-google": google}
    ctrl.set_active_backend("translators-google")
    ctrl.normalize_backend_language_code = lambda _e, code: code  # type: ignore[method-assign]

    try:
        # Step 1: Open dictionary popup with an earlier word
        assert ctrl.send_selection_to_dictionary(text="dictword", anchor_pos=QPoint(100, 100)) is True
        QThreadPool.globalInstance().waitForDone(3000)
        app.processEvents()
        assert ctrl.dictionary_popup is not None and ctrl.dictionary_popup.isVisible()

        # Step 2: Trigger quick_translate_selection -> must hide dictionary_popup before grabbing
        dict_visible_at_grab: list[bool] = []

        def _grab_for_translate(callback) -> None:
            assert ctrl.dictionary_popup is not None
            dict_visible_at_grab.append(ctrl.dictionary_popup.isVisible())
            callback("fresh_translate")

        ctrl._grab_selected_text_async = _grab_for_translate  # type: ignore[method-assign]
        ctrl.quick_translate_selection(anchor_pos=QPoint(120, 120))
        QThreadPool.globalInstance().waitForDone(3000)
        app.processEvents()
        QTest.qWait(20)
        app.processEvents()

        assert dict_visible_at_grab == [False]
        assert not ctrl.dictionary_popup.isVisible()
        assert ctrl.quick_translate_popup is not None and ctrl.quick_translate_popup.isVisible()
        assert ctrl.quick_translate_popup.lbl_result.text() == "G[en->es]: fresh_translate"

        # Step 3: Trigger send_selection_to_dictionary -> must hide quick_translate_popup before grabbing
        qt_visible_at_grab: list[bool] = []

        def _grab_for_dict(callback) -> None:
            assert ctrl.quick_translate_popup is not None
            qt_visible_at_grab.append(ctrl.quick_translate_popup.isVisible())
            callback("fresh_dict")

        ctrl._grab_selected_text_async = _grab_for_dict  # type: ignore[method-assign]
        ctrl.send_selection_to_dictionary(anchor_pos=QPoint(140, 140))
        QThreadPool.globalInstance().waitForDone(3000)
        app.processEvents()

        assert qt_visible_at_grab == [False]
        assert not ctrl.quick_translate_popup.isVisible()
        assert ctrl.dictionary_popup.isVisible()
        assert ctrl.dictionary_popup._current_word == "fresh_dict"
    finally:
        if ctrl.quick_translate_popup is not None:
            ctrl.quick_translate_popup.close()
        if ctrl.dictionary_popup is not None:
            ctrl.dictionary_popup.close()
        ctrl.ocr._closed = True
        ctrl.deleteLater()
        app.processEvents()


def test_quick_translate_popup_hold_click_to_dictionary(app, monkeypatch, tmp_path):
    from PyQt6.QtWidgets import QTextEdit

    from screen_translate.ui.widgets.dictionary_text_edit import DictionaryTextEdit

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    settings = SettingsManager()
    settings.set("sourceLang", "ja")
    settings.set("targetLang", "en")
    stub = _StubBackend("translators-google", "G")
    lookups: list[tuple[str, str, QPoint | None]] = []
    ctrl = SimpleNamespace(
        settings=settings,
        _backends={"translators-google": stub},
        active_backend_name=lambda: "translators-google",
        available_backend_names=lambda: ["translators-google"],
        normalize_backend_language_code=lambda _e, code: code,
        main_window=None,
        capture_window=None,
        history_window=None,
        _last_translated_text="",
        dictionary_hover_mode=lambda: bool(settings.get("dictionary_hover_mode", True)),
        lookup_dictionary_word=lambda word, language="auto", anchor_pos=None: lookups.append(
            (word, language, anchor_pos)
        )
        or True,
    )

    popup = QuickTranslatePopup(ctrl)
    try:
        assert isinstance(popup.lbl_result, DictionaryTextEdit)
        assert isinstance(popup.lbl_original, DictionaryTextEdit)
        assert popup.lbl_result.dictionary_hover_mode() is True
        assert popup.lbl_original.dictionary_hover_mode() is True

        popup.show_for_text("猫", anchor_pos=QPoint(100, 100))
        QThreadPool.globalInstance().waitForDone(3000)
        app.processEvents()

        popup.lbl_result.word_clicked.emit("Cat", QPoint(180, 190))
        popup.lbl_original.word_clicked.emit("Original: 猫", QPoint(185, 210))
        assert lookups == [
            ("Cat", "en", QPoint(180, 190)),
            ("猫", "ja", QPoint(185, 210)),
        ]

        # Wrap toggle updates lineWrapMode alongside wordWrap() compatibility helper
        popup.btn_wrap.click()
        app.processEvents()
        assert popup.lbl_result.lineWrapMode() == QTextEdit.LineWrapMode.NoWrap
        assert popup.lbl_result.wordWrap() is False
        popup.btn_wrap.click()
        app.processEvents()
        assert popup.lbl_result.lineWrapMode() == QTextEdit.LineWrapMode.WidgetWidth
        assert popup.lbl_result.wordWrap() is True

        popup.sync_dictionary_hover_mode(False)
        assert popup.lbl_result.dictionary_hover_mode() is False
        assert popup.lbl_original.dictionary_hover_mode() is False

        # QuickTranslatePopup must NOT auto-hide while DictionaryPopup opened from it is active
        dict_popup = SimpleNamespace(
            isVisible=lambda: True,
            isAncestorOf=lambda _w: False,
            has_open_menu=lambda: False,
        )
        ctrl.dictionary_popup = dict_popup
        popup.show()
        app.processEvents()
        monkeypatch.setattr("PyQt6.QtWidgets.QApplication.activeWindow", lambda: dict_popup)
        monkeypatch.setattr(popup, "isActiveWindow", lambda: False)
        popup._maybe_auto_hide()
        assert popup.isVisible() is True

        # Source & target combos are searchable SuggestionComboBox by both name and code, always compact
        from screen_translate.ui.widgets.suggestion_combo import SuggestionComboBox

        assert isinstance(popup.cb_source, SuggestionComboBox)
        assert isinstance(popup.cb_target, SuggestionComboBox)
        assert popup.cb_source.is_compact_mode() is True
        assert popup.cb_target.is_compact_mode() is True
        assert popup.cb_source.text() == "JA"
        assert popup.cb_target.text() == "EN"
        assert popup.cb_source.completer() is not None
        assert popup.cb_source.completer().filterMode() == Qt.MatchFlag.MatchContains

        calls_before = len(stub.calls)
        popup.cb_target.setText("ja")
        popup.cb_target._onReturnPressed()
        QThreadPool.globalInstance().waitForDone(3000)
        app.processEvents()
        assert popup.cb_target.currentData() == "ja"
        assert popup.cb_target.text() == "JA"
        assert len(stub.calls) == calls_before + 1
    finally:
        popup.close()
        popup.deleteLater()
        app.processEvents()


def test_capture_window_language_combos_compact_mode_responsive(app, monkeypatch, tmp_path):
    from screen_translate.ui.windows.capture_window import CaptureWindow

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    settings = SettingsManager()
    settings.set("sourceLang", "ja")
    settings.set("targetLang", "en")

    google = _StubBackend("translators-google", prefix="G")
    ctrl = SimpleNamespace(
        settings=settings,
        _backends={"translators-google": google},
        main_window=SimpleNamespace(
            _restore_state=lambda: None,
            show_translate_page=lambda: None,
            show_and_raise=lambda: None,
        ),
        active_backend_name=lambda: "translators-google",
        available_backend_names=lambda: ["translators-google"],
        set_active_backend=lambda _name: None,
        active_ocr_backend_name=lambda: "Tesseract",
        resolve_ocr_language_for_backend=lambda _eng, code: code,
        capture_unavailable_reason=lambda: "",
        get_capture_region=lambda: None,
    )

    win = CaptureWindow(ctrl)
    try:
        win.show()
        win.resize(420, 240)
        app.processEvents()
        assert win.cb_source.is_compact_mode() is True
        assert win.cb_target.is_compact_mode() is True
        assert win.cb_source.text() == "JA"
        assert win.cb_target.text() == "EN"

        win.resize(640, 240)
        app.processEvents()
        assert win.cb_source.is_compact_mode() is False
        assert win.cb_target.is_compact_mode() is False
        assert "Japanese" in win.cb_source.text()
        assert "English" in win.cb_target.text()
    finally:
        win.close()
        win.deleteLater()
        app.processEvents()
