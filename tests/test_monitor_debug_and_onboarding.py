"""Tests for onboarding 1-click OCR flow, keybinds step, redo triggers, dynamic monitors, and Monitor Debug page."""

from __future__ import annotations

import pytest
from PIL import Image
from PyQt6.QtCore import QEvent, QRect
from PyQt6.QtGui import QColor, QGuiApplication, QPixmap
from PyQt6.QtWidgets import QApplication
from qfluentwidgets import PushButton, Theme, setTheme

from screen_translate.config import settings as settings_module
from screen_translate.config.settings import SettingsManager
from screen_translate.ui import screen_capture
from screen_translate.ui.controller import AppController
from screen_translate.ui.ocr_controller import OCRController
from screen_translate.ui.pages.main_window import MainWindow
from screen_translate.ui.pages.settings.monitor_debug import MonitorDebugWidget
from screen_translate.ui.pages.settings_page import SettingsPage
from screen_translate.ui.windows.ocr_onboarding import OCROnboardingWindow


@pytest.fixture
def controller(app, monkeypatch, tmp_path):
    monkeypatch.setattr(
        settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini")
    )
    monkeypatch.setattr(
        "screen_translate.core.ocr.catalog.version_cache_path",
        lambda: tmp_path / "ocr_versions_cache.json",
    )
    monkeypatch.setattr(OCRController, "refresh_all", lambda self: None)
    monkeypatch.setattr(OCRController, "refresh", lambda self, engine: None)
    monkeypatch.setattr(
        OCRController, "ensure_versions_loaded", lambda self, engine, force=False: None
    )
    ctrl = AppController(SettingsManager())
    yield ctrl
    ctrl.ocr._closed = True
    for overlay in list(ctrl.snip_overlays) + list(ctrl.capture_region_overlays):
        overlay.close()
        overlay.deleteLater()
    ctrl.snip_overlays.clear()
    ctrl.capture_region_overlays.clear()
    ctrl.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


@pytest.mark.parametrize("theme", [Theme.LIGHT, Theme.DARK])
def test_onboarding_reader_and_performance(controller, app, theme):
    from qfluentwidgets import qconfig

    from screen_translate.ui.pages.settings.performance import PerformancePolicyGroup

    previous = qconfig.theme
    setTheme(theme, save=False, lazy=False)
    onboarding = OCROnboardingWindow(controller)
    try:
        onboarding.show()
        app.processEvents()
        assert any("PDF or EPUB" in label.text() for label in onboarding._card_body_labels)
        assert not onboarding.grab().isNull()
        onboarding._open_ready_page()
        app.processEvents()
        policy = onboarding._ready_page.findChild(PerformancePolicyGroup)
        assert policy.timeout.value() == 60
        assert not policy.grab().isNull()
        policy.timeout.setValue(25)
        assert controller.performance.idle_timeout_seconds() == 1500
        policy.auto_card.setChecked(False)
        assert not policy.timeout.isEnabled()
        assert not controller.settings.get("perf_auto_unload_enabled")
        onboarding._show_welcome()
        controller.settings.set("perf_idle_timeout_minutes", 10)
        onboarding._open_ready_page()
        assert policy.timeout.value() == 10
    finally:
        onboarding.close()
        onboarding.deleteLater()
        app.processEvents()
        setTheme(previous, save=False, lazy=False)


def test_onboarding_card_click_goes_directly_to_setup_and_keybinds_step(
    controller, app
):
    onboarding = OCROnboardingWindow(controller)
    try:
        # Step 1: Welcome
        assert onboarding.pages.currentIndex() == 0
        assert onboarding.stepper._current_step == 0
        assert not hasattr(onboarding.stepper, "step_clicked")

        # Get Started -> Step 2: Choose OCR
        onboarding.get_started_button.click()
        app.processEvents()
        assert onboarding.pages.currentWidget() is onboarding._choose_ocr_page
        assert onboarding.stepper._current_step == 1

        # 1-click on engine card immediately opens that engine's setup page (Step 3)
        onboarding.engine_cards["Tesseract"].clicked.emit()
        app.processEvents()
        assert onboarding.engine.currentText() == "Tesseract"
        assert onboarding.pages.currentWidget().widget().engine == "Tesseract"
        assert onboarding.stepper._current_step == 2

        # Inside Step 3, user can switch directly to set up another OCR engine
        onboarding._select_and_open_setup("EasyOCR")
        app.processEvents()
        assert onboarding.engine.currentText() == "EasyOCR"
        assert onboarding.pages.currentWidget().widget().engine == "EasyOCR"
        assert onboarding.stepper._current_step == 2

        # Next: OS & Capture opens Step 4 with OS-specific capture guidance
        onboarding.next_capture_button.click()
        app.processEvents()
        assert onboarding._os_capture_page is not None
        assert onboarding.pages.currentWidget() is onboarding._os_capture_page
        assert onboarding.stepper._current_step == 3
        assert onboarding._os_guide_body.text()

        # Next: Keybinds opens inline HotkeyBindingsEditor (Step 5)
        onboarding.next_keybinds_button.click()
        app.processEvents()
        assert onboarding._shortcuts_page is not None
        assert onboarding.pages.currentWidget() is onboarding._shortcuts_page
        assert hasattr(onboarding, "shortcut_editor")
        assert onboarding.stepper._current_step == 4

        # Next: Reader TTS (Optional) (Step 6) -> Next: Review (Step 7)
        onboarding.next_tts_button.click()
        app.processEvents()
        assert onboarding._tts_page is not None
        assert onboarding.pages.currentWidget() is onboarding._tts_page
        assert onboarding.stepper._current_step == 5

        onboarding.next_ready_button.click()
        app.processEvents()
        assert onboarding._ready_page is not None
        assert onboarding.pages.currentWidget() is onboarding._ready_page
        assert onboarding.stepper._current_step == 6
        assert "EasyOCR" in onboarding._summary_ocr_lbl.text()

        # Back steps cleanly: Ready (6) -> Reader TTS (5) -> Keybinds (4) -> OS & Capture (3) -> Setup (2) -> Choose OCR (1) -> Welcome (0)
        onboarding.back_button.click()
        app.processEvents()
        assert onboarding.pages.currentWidget() is onboarding._tts_page
        onboarding.back_button.click()
        app.processEvents()
        assert onboarding.pages.currentWidget() is onboarding._shortcuts_page
        onboarding.back_button.click()
        app.processEvents()
        assert onboarding.pages.currentWidget() is onboarding._os_capture_page
        onboarding.back_button.click()
        app.processEvents()
        assert onboarding.pages.currentWidget() is onboarding._setup_pages["EasyOCR"]
        onboarding.back_button.click()
        app.processEvents()
        assert onboarding.pages.currentWidget() is onboarding._choose_ocr_page
        onboarding.back_button.click()
        app.processEvents()
        assert onboarding.pages.currentIndex() == 0
        assert onboarding.stepper._current_step == 0
    finally:
        onboarding.close()
        onboarding.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_redo_onboarding_resets_flag_and_starts_at_step_one(
    controller, app, monkeypatch
):
    for method in ("_build_tray", "_connect_signals", "_restore_state"):
        monkeypatch.setattr(MainWindow, method, lambda self: None)

    window = MainWindow(controller)
    controller.main_window = window
    settings_page = SettingsPage(controller)
    try:
        controller.settings.set("ocr_onboarding_completed", True)
        window.open_onboarding(reset_to_start=False)
        assert window._ocr_onboarding is not None
        window._ocr_onboarding.engine_cards["EasyOCR"].clicked.emit()
        assert window._ocr_onboarding.pages.currentIndex() != 0

        # Redo button in General settings resets completion flag and reopens at Step 1
        redo_btn = settings_page.findChild(PushButton, "btn_redo_onboarding_general")
        assert redo_btn is not None
        redo_btn.click()
        app.processEvents()
        assert controller.settings.get("ocr_onboarding_completed") is False
        assert window._ocr_onboarding.pages.currentIndex() == 0
        assert window._ocr_onboarding.isVisible()
    finally:
        if settings_page._nav_refresh_timer.isActive():
            settings_page._nav_refresh_timer.stop()
        settings_page.close()
        settings_page.deleteLater()
        if window._ocr_onboarding is not None:
            window._ocr_onboarding.close()
            window._ocr_onboarding.deleteLater()
        window._is_quitting = True
        window.close()
        window.deleteLater()
        controller.main_window = None
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def _make_fake_screen(name: str, rect: QRect, color: QColor):
    class _FakeScreen:
        def __init__(self) -> None:
            self.calls: list[tuple[int, int, int, int, int]] = []

        def name(self) -> str:
            return name

        def geometry(self) -> QRect:
            return QRect(rect)

        def availableGeometry(self) -> QRect:
            return QRect(rect)

        def devicePixelRatio(self) -> float:
            return 1.0

        def logicalDotsPerInchX(self) -> float:
            return 96.0

        def logicalDotsPerInchY(self) -> float:
            return 96.0

        def refreshRate(self) -> float:
            return 60.0

        def grabWindow(
            self, wid: int, x: int = 0, y: int = 0, w: int = -1, h: int = -1
        ) -> QPixmap:
            self.calls.append((wid, x, y, w, h))
            pw = rect.width() if w < 0 else w
            ph = rect.height() if h < 0 else h
            pm = QPixmap(max(1, pw), max(1, ph))
            pm.fill(color)
            return pm

    return _FakeScreen()


def test_capture_rect_image_uses_screen_local_coords_on_negative_secondary_monitor(
    app, monkeypatch
):
    primary = _make_fake_screen("Primary", QRect(0, 0, 1920, 1080), QColor(20, 40, 60))
    secondary = _make_fake_screen(
        "LeftMon", QRect(-1920, 0, 1920, 1080), QColor(200, 100, 50)
    )
    monkeypatch.setattr(
        QGuiApplication, "screens", staticmethod(lambda: [primary, secondary])
    )
    monkeypatch.setattr(QGuiApplication, "primaryScreen", staticmethod(lambda: primary))

    # Capture rect entirely on the left secondary monitor at (-1820, 100, 300, 200)
    img = screen_capture.capture_rect_image(
        QRect(-1820, 100, 300, 200),
        secondary,
        keep_full_image=False,
        backend="Auto",
    )
    assert isinstance(img, Image.Image)
    assert img.size == (300, 200)
    # Must pass local coords (100, 100), NOT global (-1820, 100)
    assert secondary.calls == [(0, 100, 100, 300, 200)]


def test_capture_rect_image_stitches_across_multiple_monitors(app, monkeypatch):
    primary = _make_fake_screen("Primary", QRect(0, 0, 100, 100), QColor(0, 0, 255))
    secondary = _make_fake_screen(
        "LeftMon", QRect(-100, 0, 100, 100), QColor(255, 0, 0)
    )
    monkeypatch.setattr(
        QGuiApplication, "screens", staticmethod(lambda: [primary, secondary])
    )
    monkeypatch.setattr(QGuiApplication, "primaryScreen", staticmethod(lambda: primary))

    img = screen_capture.capture_rect_image(
        QRect(-50, 0, 100, 50),
        primary,
        keep_full_image=False,
        backend="Auto",
    )
    assert isinstance(img, Image.Image)
    assert img.size == (100, 50)
    # Left half came from secondary (red), right half came from primary (blue)
    assert img.getpixel((10, 10)) == (255, 0, 0)
    assert img.getpixel((90, 10)) == (0, 0, 255)


def test_sync_screen_overlays_adapts_dynamically_to_monitor_changes(
    controller, app, monkeypatch
):
    s1 = _make_fake_screen("Disp1", QRect(0, 0, 1920, 1080), QColor(10, 10, 10))
    s2 = _make_fake_screen("Disp2", QRect(1920, 0, 1280, 720), QColor(20, 20, 20))

    monkeypatch.setattr(QApplication, "screens", staticmethod(lambda: [s1]))
    controller.sync_screen_overlays()
    assert len(controller.snip_overlays) == 1
    assert len(controller.capture_region_overlays) == 1

    # Hot-plug a second monitor
    monkeypatch.setattr(QApplication, "screens", staticmethod(lambda: [s1, s2]))
    controller.sync_screen_overlays()
    assert len(controller.snip_overlays) == 2
    assert len(controller.capture_region_overlays) == 2
    assert controller.snip_overlays[1].geometry() == QRect(1920, 0, 1280, 720)

    # Unplug the second monitor
    monkeypatch.setattr(QApplication, "screens", staticmethod(lambda: [s1]))
    controller.sync_screen_overlays()
    assert len(controller.snip_overlays) == 1
    assert len(controller.capture_region_overlays) == 1


@pytest.mark.parametrize("theme", [Theme.DARK, Theme.LIGHT])
def test_monitor_debug_page_renders_and_runs_capture_diagnostic(controller, app, theme):
    setTheme(theme, save=False)
    settings_page = SettingsPage(controller)
    try:
        settings_page.open_page("Monitor Debug")
        app.processEvents()
        debug_widget = settings_page.findChild(MonitorDebugWidget)
        assert debug_widget is not None
        assert debug_widget.table.rowCount() == len(QGuiApplication.screens())
        assert "orange dashed rectangle" in debug_widget._virtual_overlay_info.text()
        assert "first set Capture mode" in debug_widget._virtual_overlay_info.text()
        controller.settings.set("capture_mode", "Virtual Overlay")
        debug_widget.refresh_layout()
        assert "available only when" in debug_widget._virtual_overlay_info.text()
        assert (
            "Screen Translate Monitor & Capture Diagnostics"
            in debug_widget.build_diagnostic_report()
        )

        # Run capture diagnostic on selected monitor
        debug_widget._test_selected_monitor()
        app.processEvents()
        assert debug_widget._last_diag is not None
        assert debug_widget._last_diag["success"] is True
    finally:
        debug_widget = settings_page.findChild(MonitorDebugWidget)
        if debug_widget is not None:
            debug_widget._cursor_timer.stop()
        if settings_page._nav_refresh_timer.isActive():
            settings_page._nav_refresh_timer.stop()
        settings_page.close()
        settings_page.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_text_only_skips_ocr_setup_and_os_page_mentions_monitor_debug(controller, app):
    onboarding = OCROnboardingWindow(controller)
    try:
        onboarding.get_started_button.click()
        onboarding.text_only_button.click()
        app.processEvents()
        assert onboarding._text_only_mode is True
        assert onboarding.stepper._current_step == 3
        assert onboarding.pages.currentWidget() is onboarding._os_capture_page
        # Verify OS & Capture page informs user about Settings -> Monitor Debug
        os_texts = " ".join(
            lbl.text()
            for lbl in onboarding._os_capture_page.findChildren(type(onboarding.status))
        )
        assert "Monitor Debug" in os_texts or any(
            "Monitor Debug" in getattr(w, "text", lambda: "")()
            for w in onboarding._os_capture_page.findChildren(
                QApplication.desktopSettingsAware and object
            )
            if callable(getattr(w, "text", None))
        )

        # Back from Step 4 in text-only mode returns to Step 2 (Choose OCR, skipping Step 3)
        onboarding.back_button.click()
        app.processEvents()
        assert onboarding.pages.currentWidget() is onboarding._choose_ocr_page

        # Complete text-only flow through Reader TTS (Optional) -> Ready -> Finish
        onboarding.text_only_button.click()
        onboarding.next_keybinds_button.click()
        onboarding.next_tts_button.click()
        onboarding.next_ready_button.click()
        app.processEvents()
        assert onboarding.finish_button.isEnabled()
        assert "Skipped" in onboarding._summary_ocr_lbl.text()
        onboarding.finish_button.click()
        assert controller.settings.get("ocr_onboarding_completed") is True
    finally:
        onboarding.close()
        onboarding.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_onboarding_status_clears_stale_warning_when_any_ocr_is_ready(controller, app):
    onboarding = OCROnboardingWindow(controller)
    try:
        # Mark Tesseract ready, then switch to PaddleOCR tab and advance to OS & Capture
        controller.ocr.status["Tesseract"] = {
            "runtime_ready": True,
            "languages": ["eng"],
            "downloaded": ["eng"],
            "config": controller.ocr._tesseract_options(),
        }
        controller.ocr.changed.emit()
        onboarding.get_started_button.click()
        onboarding._select_and_open_setup("PaddleOCR")
        onboarding.next_capture_button.click()
        app.processEvents()
        assert "Install the PaddleOCR runtime" not in onboarding.status.text()
        assert "Tesseract" in onboarding.status.text()
        assert onboarding.finish_button.isEnabled()
    finally:
        onboarding.close()
        onboarding.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_neural_ocr_install_uv_wording_and_missing_uv_link(
    controller, app, monkeypatch
):
    from types import SimpleNamespace

    from screen_translate.ui.pages.settings import neural_ocr

    monkeypatch.setattr(neural_ocr, "find_uv", lambda: None)
    page = neural_ocr.NeuralOCRSettings(
        SimpleNamespace(controller=controller, s=controller.settings), "PaddleOCR"
    )
    try:
        assert "with uv" in page.install.text().lower()
        assert "install uv" in page.uv_status_label.text().lower()
        assert "docs.astral.sh/uv" in page.uv_help_link.getUrl().toString()
    finally:
        page.close()
        page.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_capture_window_hover_controls_opacity_border_and_context_menu(controller, app):
    from screen_translate.ui.windows.capture_window import CaptureWindow

    win = CaptureWindow(controller)
    try:
        win.show()
        app.processEvents()
        # At rest (not hovered), controls are hidden for a subtle border-only overlay
        win._hovered = False
        win._update_controls_visibility()
        assert not win._controls_bar.isVisible()
        assert win.idle_opacity() == pytest.approx(0.08)
        assert win.hover_opacity() == pytest.approx(0.35)
        assert win.border_opacity() == pytest.approx(0.85)

        # Hover reveals controls when capture_window_show_controls_on_hover is True
        win._hovered = True
        win._update_controls_visibility()
        assert win._controls_bar.isVisible()

        # Disabling hover controls keeps them hidden even while hovered
        win.set_show_controls_on_hover(False)
        assert not win._controls_bar.isVisible()

        # Updating border color & opacities persists to settings
        win.set_border_color("#ff6600")
        win.set_border_opacity(0.6)
        win.set_border_opacity(0.0)
        assert win.border_opacity() == pytest.approx(0.0)
        assert controller.settings.get("capture_window_border_opacity") == pytest.approx(0.0)
        win.set_border_opacity(0.6)
        win.set_idle_opacity(0.12)
        win.set_hover_opacity(0.45)
        assert controller.settings.get("capture_window_border_color") == "#ff6600"
        assert controller.settings.get(
            "capture_window_border_opacity"
        ) == pytest.approx(0.6)
        assert controller.settings.get("capture_window_idle_opacity") == pytest.approx(
            0.12
        )
        assert controller.settings.get("capture_window_hover_opacity") == pytest.approx(
            0.45
        )

        # Full right-click context menu has all expected controls
        menu = win._build_context_menu()
        labels = [act.text() for act in menu.actions() if act.text()]
        assert "Capture & Translate" in labels
        assert "Area Translate Overlay (Lens)" in labels
        assert "Show Controls on Hover" in labels
        assert "Pinned (Frameless)" in labels
        assert "Always on Top" not in labels
        assert any(lbl.startswith("Idle Fill Opacity") for lbl in labels)
        assert any(lbl.startswith("Hover Fill Opacity") for lbl in labels)
        assert any(lbl.startswith("Border Opacity") for lbl in labels)
        assert "Change Border Color…" in labels
        assert "Change Background Color…" in labels
        assert "Close" in labels

        # Ensure paintEvent renders cleanly
        pm = win.grab()
        assert not pm.isNull()

        # Drag control is an icon ToolButton and opacity/mode status labels are removed
        assert hasattr(win, "_btn_drag")
        assert not hasattr(win, "_drag_label")
        assert not hasattr(win, "_lbl_opacity")
        assert not hasattr(win, "_lbl_mode")

        # Narrow width swaps to pixel-centered icon ToolButtons with tooltips
        win._hovered = True
        win.set_show_controls_on_hover(True)
        win.resize(300, 120)
        app.processEvents()
        assert not win._btn_capture_trigger.isVisible()
        assert win._btn_capture_trigger_icon.isVisible()
        assert win._btn_mode_lens.text() == ""
        assert win._btn_mode_capture.text() == ""
        assert win._btn_capture_trigger_icon.toolTip()

        # Wider width restores full text+icon buttons
        win.resize(600, 150)
        app.processEvents()
        assert win._btn_capture_trigger.isVisible()
        assert not win._btn_capture_trigger_icon.isVisible()
        assert win._btn_capture_trigger.text() == "Translate"
        assert win._btn_mode_lens.text() == "Lens"
        assert win._btn_mode_capture.text() == "Capture"
    finally:
        win._hover_leave_timer.stop()
        win.close()
        win.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_hotkey_dialog_has_shortcut_recorder_and_table_checkbox_has_fixed_column(
    controller, app
):
    from screen_translate.ui.pages.settings.hotkey_task_dialog import HotkeyTaskDialog
    from screen_translate.ui.pages.settings.hotkeys import (
        HotkeyBindingsEditor,
        ShortcutRecorderButton,
    )

    editor = HotkeyBindingsEditor(controller)
    dlg = HotkeyTaskDialog(
        controller, {"action": "snip", "shortcut": "ctrl+alt+t"}, is_new=True
    )
    try:
        # Column 0 ("On") is fixed at 48px so checkbox never overlaps Column 1's task icon
        assert editor.table.columnWidth(0) == 48

        # Add/Edit dialog includes ShortcutRecorderButton synced with _ed_shortcut
        recorder = dlg.findChild(ShortcutRecorderButton, "dialog_shortcut_recorder")
        assert recorder is not None
        assert not recorder.autoDefault()
        assert dlg._ed_shortcut.text() == "ctrl+alt+t"
        recorder.recorded.emit("super+shift+s")
        assert dlg.result_binding()["shortcut"] == "super+shift+s"

        # Clicking another field inside the dialog (MouseFocusReason) stops recording even if a pynput listener is active
        from unittest.mock import Mock

        from PyQt6.QtCore import Qt
        from PyQt6.QtGui import QFocusEvent

        fake_listener = Mock()
        recorder._recording = True
        recorder._listener = fake_listener
        recorder.focusOutEvent(
            QFocusEvent(QFocusEvent.Type.FocusOut, Qt.FocusReason.MouseFocusReason)
        )
        assert recorder._recording is False
        assert recorder._listener is None
        fake_listener.stop.assert_called_once()
    finally:
        dlg.close()
        dlg.deleteLater()
        editor.close()
        editor.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_capture_window_specific_hotkey_actions_and_labels(controller, app):
    from unittest.mock import Mock

    from screen_translate.ui.hotkeys import HOTKEY_ACTION_LABELS
    from screen_translate.ui.windows.capture_window import CaptureWindow

    for key in (
        "capture",
        "capture_lens",
        "capture_ocr",
        "capture_grab",
        "capture_toggle",
    ):
        assert key in HOTKEY_ACTION_LABELS
        assert HOTKEY_ACTION_LABELS[key].startswith("Capture Window:")

    win = CaptureWindow(controller)
    controller.capture_window = win
    try:
        spy = Mock()
        win.trigger_capture = spy  # type: ignore[method-assign]
        controller.capture_unavailable_reason = lambda *_a, **_kw: ""  # type: ignore[method-assign]

        assert (
            controller.execute_task_binding({"action": "capture_ocr", "enabled": True})
            is True
        )
        assert spy.call_args.kwargs.get("after_action") == "ocr_only"

        assert (
            controller.execute_task_binding({"action": "capture_grab", "enabled": True})
            is True
        )
        assert spy.call_args.kwargs.get("after_action") == "grab_result"

        assert not win.isVisible()
        assert (
            controller.execute_task_binding(
                {"action": "capture_toggle", "enabled": True}
            )
            is True
        )
        assert win.isVisible()
        assert (
            controller.execute_task_binding(
                {"action": "capture_toggle", "enabled": True}
            )
            is True
        )
        assert not win.isVisible()
    finally:
        win._hover_leave_timer.stop()
        controller.capture_window = None
        win.close()
        win.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_virtual_overlay_region_selection_hides_and_syncs_capture_window(
    controller, app
):
    from screen_translate.ui.windows.capture_window import CaptureWindow

    controller.settings.set("capture_mode", "Virtual Overlay")
    win = CaptureWindow(controller)
    controller.capture_window = win
    try:
        win.show()
        app.processEvents()
        controller.capture_unavailable_reason = lambda *_a, **_kw: ""  # type: ignore[method-assign]
        assert controller.start_capture_region_selection() is True
        assert not win.isVisible()

        chosen = QRect(100, 120, 420, 180)
        controller.set_capture_region(chosen)
        controller.finish_capture_region_selection()
        app.processEvents()
        assert win.isVisible()
        assert win.geometry() == chosen
    finally:
        win._hover_leave_timer.stop()
        controller.capture_window = None
        win.close()
        win.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_grouped_dropdown_and_custom_actions_in_hotkeys_and_quick_menu(controller, app):
    from unittest.mock import Mock

    from qfluentwidgets import ComboBox

    from screen_translate.ui.hotkeys import (
        load_custom_actions,
        populate_grouped_hotkey_action_combo,
        populate_grouped_snip_action_combo,
        save_custom_actions,
    )

    saved = save_custom_actions(
        controller.settings,
        [
            {
                "name": "JA Lens Preset",
                "icon": "mdi6.star-outline",
                "steps": [
                    {"type": "hide_window", "target": "main"},
                    {"type": "capture", "source": "capture_window"},
                    {"type": "ocr", "engine": "", "source_lang": "ja", "lens": True},
                    {
                        "type": "translate",
                        "engine": "",
                        "source_lang": "ja",
                        "target_lang": "en",
                    },
                    {"type": "show_lens"},
                ],
            }
        ],
    )
    assert len(saved) == 1
    custom_id = saved[0]["id"]
    assert custom_id.startswith("custom:")
    loaded = load_custom_actions(controller.settings)
    assert len(loaded) == 1
    assert len(loaded[0]["steps"]) == 5

    # Grouped hotkey combo has disabled section headers and includes Custom Actions
    cb_hk = ComboBox()
    populate_grouped_hotkey_action_combo(cb_hk, controller.settings, custom_id)
    header_items = [it for it in cb_hk.items if not it.isEnabled]
    assert len(header_items) >= 5
    assert cb_hk.currentData() == custom_id

    # Grouped quick menu combo also includes Custom Actions
    cb_qm = ComboBox()
    populate_grouped_snip_action_combo(cb_qm, controller.settings, custom_id)
    assert cb_qm.currentData() == custom_id

    # Executing a binding with a custom task routes to run_custom_task
    spy = Mock(return_value=True)
    controller.run_custom_task = spy  # type: ignore[method-assign]
    assert (
        controller.execute_task_binding({"action": custom_id, "enabled": True}) is True
    )
    spy.assert_called_once()
    assert spy.call_args.args[0]["id"] == custom_id


def test_custom_task_pipeline_runner_and_builder_ui(
    controller, app, monkeypatch, tmp_path
):
    from types import SimpleNamespace

    from PyQt6.QtCore import QEventLoop
    from PyQt6.QtWidgets import QWidget

    from screen_translate.core.custom_tasks import CUSTOM_TASK_PRESETS, CustomTaskRunner
    from screen_translate.ui.pages.settings.custom_task_dialog import (
        CustomActionEditorDialog,
        CustomActionsManagerDialog,
    )

    # 1. Verify visual Pipeline Builder dialog starts empty (no starter preset loaded), add step, apply preset, serialize
    dlg = CustomActionEditorDialog(controller)
    mgr = CustomActionsManagerDialog(controller)
    try:
        assert dlg.step_list.count() == 0
        assert dlg._ed_name.text() == ""
        dlg.add_step("delay")
        assert dlg.step_list.count() == 1
        dlg._apply_preset(CUSTOM_TASK_PRESETS[0])
        res = dlg.result_action()
        assert res["name"] == CUSTOM_TASK_PRESETS[0]["name"]
        assert len(res["steps"]) == len(CUSTOM_TASK_PRESETS[0]["steps"])
    finally:
        dlg.close()
        dlg.deleteLater()
        mgr.close()
        mgr.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()

    # 2. Execute a real multi-step pipeline end-to-end (hide -> delay -> save_image -> ocr -> translate -> copy_text -> show)
    fake_main = QWidget()
    fake_main.show()
    fake_cap = QWidget()
    fake_cap.hide()
    controller.main_window = fake_main  # type: ignore[assignment]
    controller.capture_window = fake_cap  # type: ignore[assignment]

    fake_trans_backend = SimpleNamespace(
        translate=lambda text, src, tgt: "Hello",
    )
    monkeypatch.setattr(
        controller.ocr,
        "run_sync_ocr",
        lambda img, sel, ov, run_id, *, ocr_engine=None, lens=False: ("こんにちは", []),
    )
    controller._backends["mock-trans"] = fake_trans_backend  # type: ignore[assignment]
    copied: list[str] = []
    monkeypatch.setattr(
        "screen_translate.core.custom_tasks.pyperclip.copy", copied.append
    )

    task_def = {
        "id": "custom:test-pipeline",
        "name": "Test Pipeline",
        "icon": "mdi6.star-outline",
        "steps": [
            {"type": "hide_window", "target": "main"},
            {"type": "delay", "ms": 10},
            {"type": "save_image", "folder": str(tmp_path)},
            {"type": "copy_image"},
            {"type": "ocr", "engine": "Tesseract", "source_lang": "ja", "lens": False},
            {
                "type": "translate",
                "engine": "mock-trans",
                "source_lang": "ja",
                "target_lang": "en",
            },
            {"type": "copy_text", "which": "translated"},
            {"type": "show_window", "target": "capture"},
        ],
    }

    loop = QEventLoop()
    outcome: list[tuple[bool, str]] = []
    runner = CustomTaskRunner(
        controller,
        task_def,
        initial_image=Image.new("RGB", (120, 60), (40, 50, 60)),
    )
    runner.finished.connect(lambda ok, msg: (outcome.append((ok, msg)), loop.quit()))
    try:
        runner.start()
        loop.exec()
        assert outcome == [(True, "")]
        assert not fake_main.isVisible()
        assert fake_cap.isVisible()
        assert runner.ctx.saved_image_path and tmp_path in list(
            __import__("pathlib").Path(runner.ctx.saved_image_path).parents
        )
        assert runner.ctx.ocr_text == "こんにちは"
        assert runner.ctx.translated_text == "Hello"
        assert copied == ["Hello"]
    finally:
        controller.main_window = None
        controller.capture_window = None
        fake_main.close()
        fake_main.deleteLater()
        fake_cap.close()
        fake_cap.deleteLater()
        runner.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_backup_export_import_selective_categories_and_credentials_guard(
    controller, app
):
    from screen_translate.ui.pages.settings.backup import (
        BackupImportWidget,
        apply_settings_import_payload,
        build_settings_export_payload,
    )

    controller.settings.set("theme", "Light")
    controller.settings.set("openrouter_api_key", "sk-secret-test-key")
    controller.settings.set("capture_window_border_color", "#ff00aa")

    # Export without credentials excludes API keys by default
    payload_safe = build_settings_export_payload(
        controller.settings,
        {"general", "capture", "translation"},
        include_credentials=False,
    )
    assert payload_safe["settings"]["theme"] == "Light"
    assert payload_safe["settings"]["capture_window_border_color"] == "#ff00aa"
    assert "openrouter_api_key" not in payload_safe["settings"]

    # Export with credentials includes API keys when explicitly enabled
    payload_with_creds = build_settings_export_payload(
        controller.settings,
        {"translation"},
        include_credentials=True,
    )
    assert payload_with_creds["settings"]["openrouter_api_key"] == "sk-secret-test-key"

    # Selective import restores only chosen categories
    controller.settings.set("theme", "Dark")
    controller.settings.set("capture_window_border_color", "#111111")
    written = apply_settings_import_payload(
        controller.settings, payload_safe, {"capture"}
    )
    assert written > 0
    assert controller.settings.get("capture_window_border_color") == "#ff00aa"
    assert controller.settings.get("theme") == "Dark"

    # Backup page loads cleanly inside SettingsPage
    settings_page = SettingsPage(controller)
    try:
        settings_page.open_page("Backup & Import")
        app.processEvents()
        backup_widget = settings_page.findChild(BackupImportWidget)
        assert backup_widget is not None
        assert (
            backup_widget.load_import_payload_from_dict(payload_safe, "test.json")
            is True
        )
        assert backup_widget.btn_import.isEnabled()
    finally:
        if settings_page._nav_refresh_timer.isActive():
            settings_page._nav_refresh_timer.stop()
        settings_page.close()
        settings_page.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_main_window_saved_size_round_trips_through_qsettings_ini(
    controller, app, monkeypatch
):
    for method in ("_build_tray", "_connect_signals", "_restore_state"):
        monkeypatch.setattr(MainWindow, method, lambda self: None)

    from types import SimpleNamespace

    from PyQt6.QtCore import QRect

    screen = SimpleNamespace(availableGeometry=lambda: QRect(0, 0, 1920, 1080))
    monkeypatch.setattr(MainWindow, "screen", lambda self: screen)
    controller.settings.set("save_main_window_size", True)
    controller.settings.set("ocr_onboarding_completed", True)

    w1 = MainWindow(controller)
    try:
        w1.show()
        app.processEvents()
        w1._applying_saved_size = False
        w1.resize(1180, 740)
        app.processEvents()
        assert SettingsManager().get("main_window_size") == "1180x740"
    finally:
        w1._is_quitting = True
        w1.close()
        w1.deleteLater()
        app.processEvents()

    # Fresh MainWindow + fresh SettingsManager restores 1180x740 instead of falling back to 950x600
    ctrl2 = AppController(SettingsManager())
    w2 = MainWindow(ctrl2)
    try:
        assert w2.width() == 1180
        assert w2.height() == 740
    finally:
        w2._is_quitting = True
        w2.close()
        w2.deleteLater()
        ctrl2.ocr._closed = True
        ctrl2.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_settings_sidebar_and_tabs_adapt_to_narrow_window(controller, app):
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QScrollArea

    from screen_translate.ui.pages.settings.common import ScrollableSegmentedWidget

    host = QScrollArea()
    host.setWidgetResizable(True)
    page = SettingsPage(controller)
    host.setWidget(page)
    tabs = ScrollableSegmentedWidget()
    for key, text in (
        ("a", "Tesseract"),
        ("b", "PaddleOCR"),
        ("c", "EasyOCR"),
        ("d", "Unlimited OCR"),
        ("e", "LLM vision"),
    ):
        tabs.addItem(key, text)
    try:
        general_row = next(
            i
            for i in range(page._nav_list.count())
            if page._nav_list.item(i).data(Qt.ItemDataRole.UserRole) == "General"
        )
        host.resize(740, 600)
        host.show()
        app.processEvents()
        page._update_responsive_nav()
        app.processEvents()
        assert page._nav_panel.width() == 56
        assert page._nav_list.item(general_row).text() == ""

        host.resize(1100, 600)
        app.processEvents()
        page._update_responsive_nav()
        app.processEvents()
        assert page._nav_panel.width() == 210
        assert page._nav_list.item(general_row).text() == "General"

        # Category headers exist and are non-selectable, including Network -> Proxy
        cat_item = page._nav_list.item(0)
        assert cat_item is not None
        assert bool(cat_item.data(Qt.ItemDataRole.UserRole + 1)) is True
        assert cat_item.flags() == Qt.ItemFlag.NoItemFlags
        network_idx = next(
            i
            for i in range(page._nav_list.count())
            if page._nav_list.item(i).data(Qt.ItemDataRole.UserRole + 3) == "Network"
        )
        assert page._nav_list.item(network_idx + 1).data(Qt.ItemDataRole.UserRole) == "Proxy"

        # On-demand collapse/expand toggle persists mode on wide windows and expands/collapses
        assert page._btn_toggle_nav is not None
        page._btn_toggle_nav.click()
        app.processEvents()
        assert controller.settings.get("settings_sidebar_mode") == "collapsed"
        assert page._nav_panel.width() == 56
        assert page._nav_list.item(general_row).text() == ""

        page._btn_toggle_nav.click()
        app.processEvents()
        assert controller.settings.get("settings_sidebar_mode") == "auto"
        assert page._nav_panel.width() == 210
        assert page._nav_list.item(general_row).text() == "General"

        # Shrinking back to narrow automatically collapses even after clicking toggle while wide
        host.resize(740, 600)
        app.processEvents()
        page._update_responsive_nav()
        app.processEvents()
        assert page._nav_panel.width() == 56

        # Clicking toggle while narrow expands on demand
        page._btn_toggle_nav.click()
        app.processEvents()
        assert page._nav_panel.width() > 56

        tabs.resize(260, 40)
        tabs.show()
        app.processEvents()
        assert tabs._combo.isVisible()
        assert not tabs._inner.isVisible()

        tabs.resize(800, 40)
        app.processEvents()
        assert tabs._inner.isVisible()
        assert not tabs._combo.isVisible()
    finally:
        page._nav_refresh_timer.stop()
        page._nav_resize_timer.stop()
        tabs.close()
        tabs.deleteLater()
        host.close()
        host.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_capture_window_renders_lens_overlay_in_place_and_keybind_supports_capture_lens(
    controller, app
):
    from unittest.mock import Mock

    from screen_translate.core.ocr.base import OCRTextBlock
    from screen_translate.ui.hotkeys import HOTKEY_ACTION_LABELS
    from screen_translate.ui.windows.capture_window import CaptureWindow

    assert "capture_lens" in HOTKEY_ACTION_LABELS

    win = CaptureWindow(controller)
    controller.capture_window = win
    try:
        # Verify capture_lens keybind dispatches to CaptureWindow.trigger_capture(lens=True)
        spy = Mock()
        win.trigger_capture = spy  # type: ignore[method-assign]
        controller.capture_unavailable_reason = lambda *_a, **_kw: ""  # type: ignore[method-assign]
        assert (
            controller.execute_task_binding({"action": "capture_lens", "enabled": True})
            is True
        )
        spy.assert_called_once()
        assert spy.call_args.kwargs.get("lens") is True

        # Verify in_capture_window Lens result renders inside CaptureWindow instead of creating LensOverlayWindow
        img = Image.new("RGB", (300, 120), (30, 30, 30))
        blk = OCRTextBlock(x=10, y=10, width=100, height=30, text="Hello")
        controller._pending_lens_in_capture_window = True
        controller._show_lens_overlay(img, [(blk, "Halo")], "Hello", "Halo")
        app.processEvents()

        assert len(controller._lens_overlays) == 0
        assert win.has_lens_result() is True
        assert win._lens_showing_translated is True
        win.toggle_lens_original()
        assert win._lens_showing_translated is False
        menu_labels = [
            act.text() for act in win._build_context_menu().actions() if act.text()
        ]
        assert "Clear Lens Overlay" in menu_labels
        win.clear_lens_result()
        assert win.has_lens_result() is False
    finally:
        win._hover_leave_timer.stop()
        controller.capture_window = None
        win.close()
        win.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_vision_openrouter_free_preset_confirmation_and_full_window_modal_parent(
    controller, app, monkeypatch
):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from PyQt6.QtWidgets import QWidget

    from screen_translate.ui.pages.settings import common as settings_common
    from screen_translate.ui.pages.settings.vision import VisionSettings

    captured_parents: list[object] = []

    class _FakeBox:
        def __init__(self, title, message, parent):
            captured_parents.append(parent)
            self.yesButton = Mock()
            self.cancelButton = Mock()

        def exec(self):
            return True

    monkeypatch.setattr(settings_common, "MessageBox", _FakeBox)

    top_win = QWidget()
    vision = VisionSettings(
        SimpleNamespace(controller=controller, s=controller.settings)
    )
    vision.setParent(top_win)
    try:
        # "Copy compatible settings" button should no longer exist
        btn_texts = [b.text() for b in vision.findChildren(PushButton)]
        assert "Copy compatible settings" not in btn_texts
        assert "Copy OpenRouter settings" not in btn_texts

        # Clicking the OpenRouter Free preset icon button confirms using the top-level window parent
        vision.openrouter_preset_button.click()
        assert captured_parents == [top_win]
        assert (
            controller.settings.get("vision_base_url") == "https://openrouter.ai/api/v1"
        )
        assert controller.settings.get("vision_model") == "openrouter/free"
    finally:
        top_win.close()
        top_win.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_floating_window_set_region_visible_and_repositions_window(controller, app):
    from screen_translate.ui.windows.capture_window import CaptureWindow

    controller.settings.set("capture_mode", "Floating Window")
    win = CaptureWindow(controller)
    controller.capture_window = win
    try:
        controller.capture_unavailable_reason = lambda *_a, **_kw: ""  # type: ignore[method-assign]
        win.resize(620, 180)
        win.move(50, 60)
        win._hovered = True
        win.show()
        win._update_controls_visibility()
        app.processEvents()

        # Set Region is available even in Floating Window mode (both full and compact)
        assert win._btn_set_region.isVisible()
        assert not win._btn_set_region_icon.isVisible()
        win.resize(300, 120)
        app.processEvents()
        assert not win._btn_set_region.isVisible()
        assert win._btn_set_region_icon.isVisible()

        # Canceling region selection preserves the Floating Window's current geometry
        controller.set_capture_region(QRect(300, 300, 500, 200))
        win.setGeometry(QRect(60, 70, 320, 140))
        assert controller.start_capture_region_selection() is True
        assert not win.isVisible()
        controller.finish_capture_region_selection()
        app.processEvents()
        assert win.isVisible()
        assert win.geometry() == QRect(60, 70, 320, 140)

        # Confirming a new region repositions and resizes Floating Window to that selection
        assert controller.start_capture_region_selection() is True
        chosen = QRect(140, 160, 480, 210)
        controller.set_capture_region(chosen)
        controller.finish_capture_region_selection()
        app.processEvents()
        assert win.geometry() == chosen
        assert win.isVisible()
    finally:
        win._live_timer.stop()
        win._hover_leave_timer.stop()
        controller.capture_window = None
        win.close()
        win.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_capture_window_live_monitoring_toggle_diff_and_dedup(controller, app, monkeypatch):
    from unittest.mock import Mock

    from screen_translate.ui import screen_capture as sc_mod
    from screen_translate.ui.windows import capture_window as cw_mod
    from screen_translate.ui.windows.capture_window import CaptureWindow

    controller.capture_unavailable_reason = lambda *_a, **_kw: ""  # type: ignore[method-assign]
    controller.ocr.busy = False
    win = CaptureWindow(controller)
    controller.capture_window = win
    try:
        win.resize(620, 180)
        win.show()
        win._hovered = True
        win._update_controls_visibility()
        app.processEvents()

        # Live toolbar toggle & unified Lens/Capture segmented toggle exist
        from qfluentwidgets import ToggleToolButton

        assert isinstance(win._btn_live, ToggleToolButton)
        assert win._btn_live.isVisible()
        assert "Live monitoring" in win._btn_live.toolTip()
        row0 = win._controls_bar.layout().itemAt(0).layout()
        assert 0 <= row0.indexOf(win._btn_live) < row0.indexOf(win._btn_dict_mode)
        assert win._btn_presets.isVisible()
        assert win._btn_mode_lens.isVisible()
        assert win._btn_mode_capture.isVisible()
        assert win._btn_mode_capture.isChecked()
        assert not win._btn_mode_lens.isChecked()
        win.resize(400, 180)
        app.processEvents()
        assert not win._mode_switch.isVisible()
        assert win._btn_mode_lens_icon.isVisible()
        assert win._btn_mode_capture_icon.isVisible()
        assert win._btn_mode_lens_icon.isChecked() is False
        assert win._btn_mode_capture_icon.isChecked() is True
        assert not win._btn_mode_lens_icon.icon().isNull()
        assert not win._btn_mode_capture_icon.icon().isNull()
        assert win._btn_mode_lens_icon.iconSize().width() == 18
        assert win._btn_mode_capture_icon.iconSize().width() == 18
        menu = win._build_context_menu()
        labels = [act.text() for act in menu.actions() if act.text()]
        assert "Live Monitoring (Auto Capture)" in labels
        assert "Live Monitoring Options" in labels
        live_opts_menu = next(act.menu() for act in menu.actions() if act.text() == "Live Monitoring Options")
        assert any(act.text() == "Show Live Indicator" for act in live_opts_menu.actions())

        # Switching task mode directly in CaptureWindow persists to settings
        win._btn_mode_lens.click()
        assert controller.settings.get("capture_window_live_output_mode") == "lens"
        assert win._btn_mode_lens.isChecked()
        assert not win._btn_mode_capture.isChecked()
        win._btn_mode_capture.click()
        assert controller.settings.get("capture_window_live_output_mode") == "translate"
        assert win._btn_mode_capture.isChecked()

        # Indicator toggle setting hides/shows the subtle indicator cleanly
        assert win.show_live_indicator() is True
        win.set_show_live_indicator(False)
        assert controller.settings.get("capture_window_live_show_indicator") is False
        win.set_show_live_indicator(True)
        assert controller.settings.get("capture_window_live_show_indicator") is True

        # Frame content & diff helpers catch subtitle text additions while ignoring blank frames,
        # minor grain/jitter, and global brightness/lighting shifts.
        blank = Image.new("RGB", (320, 100), (20, 20, 20))
        with_sub = Image.new("RGB", (320, 100), (20, 20, 20))
        with_sub_jitter = Image.new("RGB", (320, 100), (38, 38, 38))
        with_sub_bright = Image.new("RGB", (320, 100), (65, 65, 65))
        for x in range(40, 280):
            for y in range(40, 72):
                with_sub.putpixel((x, y), (200, 200, 200))
                with_sub_jitter.putpixel((x, y), (208, 208, 208))
                with_sub_bright.putpixel((x, y), (245, 245, 245))
        sig_a = sc_mod.compute_frame_signature(blank)
        sig_b = sc_mod.compute_frame_signature(with_sub)
        sig_b_jitter = sc_mod.compute_frame_signature(with_sub_jitter)
        sig_b_bright = sc_mod.compute_frame_signature(with_sub_bright)
        assert sc_mod.frame_has_content(blank) is False
        assert sc_mod.frame_has_content(with_sub) is True
        assert sc_mod.frame_changed_percent(sig_a, sig_a) == pytest.approx(0.0)
        assert sc_mod.frame_changed_percent(sig_b, sig_b_jitter) == pytest.approx(0.0)
        assert sc_mod.frame_changed_percent(sig_b, sig_b_bright) == pytest.approx(0.0)
        assert sc_mod.frame_changed_percent(sig_a, sig_b) >= 8.0

        # Default sensitivity helpers & right-click Sensitivity presets
        assert win.live_threshold_pct() == pytest.approx(1.0)
        assert win.live_pixel_delta() == 18
        win.set_live_sensitivity(8, 36)
        assert controller.settings.get("capture_window_live_threshold_pct") == 8
        assert controller.settings.get("capture_window_live_pixel_delta") == 36
        win.set_live_sensitivity(1, 18)
        menu = win._build_context_menu()
        live_opts_action = next(
            act for act in menu.actions() if act.text() == "Live Monitoring Options"
        )
        sens_action = next(
            act for act in live_opts_action.menu().actions() if act.text() == "Sensitivity"
        )
        assert any("Very Low" in a.text() for a in sens_action.menu().actions())
        menu.deleteLater()

        # Toggling Live mode ON arms live mode; monitoring starts when Translate is pressed.
        spy_trigger = Mock()
        win.trigger_capture = spy_trigger  # type: ignore[method-assign]
        win._btn_live.click()
        app.processEvents()
        assert win.is_live_armed() is True
        assert win.is_live_monitoring() is False
        assert not win._live_timer.isActive()
        assert spy_trigger.call_count == 0
        win._btn_capture_trigger.click()
        app.processEvents()
        assert win.is_live_monitoring() is True
        assert win._live_timer.isActive()
        assert not win.grab().isNull()
        assert spy_trigger.call_count == 1
        spy_trigger.reset_mock()

        # Simulate idle probe ticks:
        # - blank frames never trigger OCR
        # - a 1-tick transient change [blank -> with_sub -> blank] is debounced and does not trigger
        # - settled content across 2 ticks triggers once, and subsequent jitter/brightness-shifted ticks do not re-trigger
        win._hovered = False
        win._update_controls_visibility()
        win._live_job_in_flight = False
        frames = iter(
            [
                blank,
                blank,
                with_sub,
                blank,
                with_sub,
                with_sub_jitter,
                with_sub_bright,
                with_sub,
                blank,
            ]
        )
        monkeypatch.setattr(cw_mod, "capture_rect_image", lambda *_a, **_kw: next(frames))
        win._on_live_tick()  # Baseline (blank)
        assert spy_trigger.call_count == 0
        win._on_live_tick()  # Blank still ignored
        assert spy_trigger.call_count == 0
        win._on_live_tick()  # 1-tick transient flicker -> pending confirmation only
        assert spy_trigger.call_count == 0
        win._on_live_tick()  # Reverts to blank -> transient ignored
        assert spy_trigger.call_count == 0
        win._on_live_tick()  # Changed to content frame (pending confirmation)
        assert spy_trigger.call_count == 0
        win._on_live_tick()  # 2nd consecutive content frame (with minor jitter) -> settled, triggers once
        assert spy_trigger.call_count == 1
        win._live_job_in_flight = False
        win._on_live_tick()  # Global brightness shift sets baseline cleanly without re-triggering
        assert spy_trigger.call_count == 1
        win._on_live_tick()  # Same text after brightness settles does NOT trigger
        assert spy_trigger.call_count == 1
        win._on_live_tick()  # Fading back to blank does NOT trigger OCR/query
        assert spy_trigger.call_count == 1

        # Direct trigger_capture(live=True) with a blank capture never invokes OCR or Lens
        run_ocr_spy = Mock()
        run_lens_spy = Mock()
        controller.run_ocr = run_ocr_spy  # type: ignore[method-assign]
        controller.run_lens_ocr = run_lens_spy  # type: ignore[method-assign]
        monkeypatch.setattr(cw_mod, "capture_rect_image", lambda *_a, **_kw: blank)
        CaptureWindow.trigger_capture(win, live=True)
        run_ocr_spy.assert_not_called()
        run_lens_spy.assert_not_called()

        # Controller skips duplicate OCR text and suppresses error modals in live context
        run_translation_spy = Mock()
        show_crit_spy = Mock()
        controller.run_translation = run_translation_spy  # type: ignore[method-assign]
        controller._show_critical = show_crit_spy  # type: ignore[method-assign]
        controller._active_task_context = {"live_monitoring": True}
        controller._pending_ocr_translate = True
        controller._on_ocr_done("Hello world")
        assert run_translation_spy.call_count == 1
        controller._active_task_context = {"live_monitoring": True}
        controller._pending_ocr_translate = True
        controller._on_ocr_done("Hello world")
        assert run_translation_spy.call_count == 1
        controller._active_task_context = {"live_monitoring": True}
        controller._on_ocr_error("transient error")
        show_crit_spy.assert_not_called()

        # Toggling OFF stops timer cleanly
        win.set_live_monitoring(False)
        assert not win.is_live_monitoring()
        assert not win._live_timer.isActive()
    finally:
        win.set_live_monitoring(False)
        win._live_timer.stop()
        win._hover_leave_timer.stop()
        controller.capture_window = None
        win.close()
        win.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_capture_settings_live_sensitivity_preset_sync(controller, app):
    from types import SimpleNamespace

    from qfluentwidgets import ComboBox, SpinBox

    from screen_translate.ui.pages.settings.capture import build_capture_page

    page = build_capture_page(SimpleNamespace(controller=controller, s=controller.settings))
    try:
        sens_combo = page.findChild(ComboBox, "capture_window_live_sensitivity")
        delta_spin = page.findChild(SpinBox, "capture_window_live_pixel_delta")
        assert sens_combo is not None
        assert delta_spin is not None
        assert delta_spin.value() == 18

        # Select Very Low preset (8%, 36)
        sens_combo.setCurrentIndex(0)
        assert controller.settings.get("capture_window_live_threshold_pct") == 8
        assert controller.settings.get("capture_window_live_pixel_delta") == 36
        assert delta_spin.value() == 36

        # Manually change pixel tolerance -> switches preset combo to Custom
        delta_spin.setValue(50)
        delta_spin.editingFinished.emit()
        assert controller.settings.get("capture_window_live_pixel_delta") == 50
        assert sens_combo.currentText() == "Custom"
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()


def test_live_mode_detects_realistic_text_change_and_unblocks_hover_and_click_through(
    controller, app, monkeypatch
):
    from unittest.mock import Mock

    from PIL import Image, ImageDraw
    from PyQt6.QtCore import QPoint

    from screen_translate.ui import screen_capture as sc_mod
    from screen_translate.ui.windows import capture_window as cw_mod
    from screen_translate.ui.windows.capture_window import CaptureWindow

    controller.capture_unavailable_reason = lambda *_a, **_kw: ""  # type: ignore[method-assign]
    controller.ocr.busy = False
    win = CaptureWindow(controller)
    controller.capture_window = win
    try:
        win.resize(620, 180)
        win.show()
        app.processEvents()

        # 1. Realistic text change inside 620x180 box triggers default sensitivity (1%, delta=18)
        def render_text(line: str) -> Image.Image:
            img = Image.new("RGB", (620, 180), (24, 24, 28))
            draw = ImageDraw.Draw(img)
            # Draw bold-ish realistic text bars (~18px tall glyphs)
            for idx, ch in enumerate(line):
                if ch != " ":
                    x = 24 + idx * 12
                    h = 12 + (ord(ch) % 7)
                    draw.rectangle((x, 70, x + 7, 70 + h), fill=(235, 235, 235))
            return img

        frame_1 = render_text("Hello world, testing live recapture")
        frame_2 = render_text("Brand new dialogue line appears now")
        sig_1 = sc_mod.compute_frame_signature(frame_1)
        sig_2 = sc_mod.compute_frame_signature(frame_2)
        assert sc_mod.frame_changed_percent(sig_1, sig_2, pixel_delta=win.live_pixel_delta()) >= win.live_threshold_pct()

        # 2. Click-through hover leave clears _hovered even when cursor passes over self.rect()
        win.set_click_through(True)
        win._hovered = True
        monkeypatch.setattr(cw_mod.QCursor, "pos", lambda: win.mapToGlobal(QPoint(50, 50)))
        win._on_hover_leave_timeout()
        assert win._hovered is False

        # 3. Selecting an item in SuggestionComboBox clears _editing so _has_open_combo_menu is False
        win.cb_source._editing = True
        if win.cb_source.count() > 0:
            win.cb_source._on_item_activated(0)
            assert win.cb_source._editing is False
            assert win._has_open_combo_menu() is False

        # 4. When capture exclusion is active, hovering over the capture area (not controls bar)
        #    does not block live recapture ticks.
        win.set_click_through(False)
        win._excluded_from_capture = True
        win._hovered = True
        win._controls_bar.hide()
        win._live_monitoring = True
        win._live_job_in_flight = False
        win._live_last_probe_sig = sig_1
        win._live_needs_probe_baseline = False
        spy_trigger = Mock()
        win.trigger_capture = spy_trigger  # type: ignore[method-assign]
        frames = iter([frame_2, frame_2])
        monkeypatch.setattr(cw_mod, "capture_rect_image", lambda *_a, **_kw: next(frames))
        win._on_live_tick()  # Pending confirmation
        assert spy_trigger.call_count == 0
        win._on_live_tick()  # Settled -> triggers recapture!
        assert spy_trigger.call_count == 1

        # 5. _finalize_live_cycle preserves existing baseline so changes during OCR are not skipped
        win._live_job_in_flight = True
        win._live_controller_busy = False
        win._live_last_probe_sig = sig_1
        win._live_needs_probe_baseline = False
        win._finalize_live_cycle()
        assert win._live_job_in_flight is False
        assert win._live_needs_probe_baseline is False
        assert win._live_last_probe_sig == sig_1

        # 6. Live activity process pill setting, stages, solo positioning when LIVE badge is off, and fade-out
        assert win.show_live_activity() is True
        menu = win._build_context_menu()
        live_opts = next(act.menu() for act in menu.actions() if act.text() == "Live Monitoring Options")
        assert any(act.text() == "Show Live Activity Process" for act in live_opts.actions())
        menu.deleteLater()

        win._on_live_ocr_started()
        assert win._live_activity_text in {"Reading text…", "Translating…"}
        assert win._live_activity_active is True
        assert win._live_activity_opacity == pytest.approx(1.0)
        assert not win._live_activity_hold_timer.isActive()

        win._on_live_translation_started()
        assert win._live_activity_text == "Translating…"
        assert win._live_activity_active is True

        # Renders cleanly both beside LIVE indicator and alone when LIVE indicator is off
        win.set_show_live_indicator(True)
        assert not win.grab().isNull()
        win.set_show_live_indicator(False)
        assert not win.grab().isNull()
        win.set_show_live_indicator(True)

        # Completion starts auto-fade hold timer; fading brings opacity down to 0 and clears text
        win._on_live_translation_completed("Translated text")
        assert win._live_activity_text == "Updated"
        assert win._live_activity_active is False
        assert win._live_activity_hold_timer.isActive()
        win._start_live_activity_fade()
        assert win._live_activity_fade_timer.isActive()
        for _ in range(25):
            win._on_live_activity_fade_tick()
        assert win._live_activity_opacity == pytest.approx(0.0)
        assert win._live_activity_text == ""
        assert not win._live_activity_fade_timer.isActive()

        # Toggling setting off hides activity immediately and persists
        win._set_live_activity("Change detected", kind="info", active=True)
        win.set_show_live_activity(False)
        assert controller.settings.get("capture_window_live_show_activity") is False
        assert win._live_activity_opacity == pytest.approx(0.0)
    finally:
        win.set_live_monitoring(False)
        win._live_timer.stop()
        win._hover_leave_timer.stop()
        controller.capture_window = None
        win.close()
        win.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_capture_window_excludes_from_capture_without_hide_flicker(controller, app, monkeypatch):
    from unittest.mock import Mock

    from PIL import Image
    from PyQt6.QtGui import QPixmap

    from screen_translate.ui.windows import capture_window as cw_mod
    from screen_translate.ui.windows.capture_window import CaptureWindow

    controller.capture_unavailable_reason = lambda *_a, **_kw: ""  # type: ignore[method-assign]
    win = CaptureWindow(controller)
    controller.capture_window = win
    try:
        win.resize(320, 140)
        win.show()
        app.processEvents()
        win._hovered = False
        win._update_controls_visibility()

        content = Image.new("RGB", (320, 140), (20, 20, 20))
        for x in range(40, 280):
            for y in range(40, 90):
                content.putpixel((x, y), (240, 240, 240))
        monkeypatch.setattr(cw_mod, "capture_rect_image", lambda *_a, **_kw: content)
        monkeypatch.setattr(controller, "run_ocr", Mock())
        monkeypatch.setattr(controller, "run_lens_ocr", Mock())
        monkeypatch.setattr(controller, "execute_snip_action", Mock())

        # Pretend Lens result is currently visible (worst-case hide/show flicker trigger)
        win._lens_translated_pixmap = QPixmap(320, 140)
        assert win.has_lens_result() is True

        hide_spy = Mock()
        show_spy = Mock()
        win.hide_for_internal_capture = hide_spy  # type: ignore[method-assign]
        win._show_overlay_preserving_focus = show_spy  # type: ignore[method-assign]

        # When OS compositor exclusion is active, neither live probes nor captures hide the window
        win._excluded_from_capture = True
        win._live_monitoring = True
        win._on_live_tick()
        CaptureWindow.trigger_capture(win, live=True)
        hide_spy.assert_not_called()
        show_spy.assert_not_called()

        # When exclusion is unavailable (fallback), hide/show still runs cleanly
        win._excluded_from_capture = False
        win._on_live_tick()
        assert hide_spy.call_count == 1
        assert show_spy.call_count == 1
        CaptureWindow.trigger_capture(win, live=True)
        assert hide_spy.call_count == 2
        assert show_spy.call_count == 2
    finally:
        win.set_live_monitoring(False)
        win._live_timer.stop()
        win._hover_leave_timer.stop()
        controller.capture_window = None
        win.close()
        win.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_capture_exclusion_live_only_and_windows_only_setting(controller, app, monkeypatch):
    from types import SimpleNamespace

    from qfluentwidgets import SwitchSettingCard

    from screen_translate.ui.pages.settings import capture as capture_settings_mod
    from screen_translate.ui.windows import capture_window as cw_mod
    from screen_translate.ui.windows.capture_window import CaptureWindow

    controller.capture_unavailable_reason = lambda *_a, **_kw: ""  # type: ignore[method-assign]
    recorded_calls: list[tuple[object, bool]] = []

    def fake_set_exclude(widget, exclude=True):
        recorded_calls.append((widget, exclude))
        return bool(exclude)

    monkeypatch.setattr(cw_mod, "_set_win32_exclude_from_capture", fake_set_exclude)

    win = CaptureWindow(controller)
    controller.capture_window = win
    try:
        win.show()
        app.processEvents()
        # With Live Monitoring OFF, exclusion is NOT active so ShareX/OBS can capture normally
        assert any(w is win and excl is False for w, excl in recorded_calls)
        assert win._excluded_from_capture is False

        # Turning Live Monitoring ON enables capture exclusion when setting is enabled
        recorded_calls.clear()
        win.set_live_monitoring(True)
        assert any(w is win and excl is True for w, excl in recorded_calls)
        assert win._excluded_from_capture is True

        # Turning the setting OFF disables exclusion immediately even while Live Monitoring is ON
        recorded_calls.clear()
        win.set_exclude_from_capture_enabled(False)
        assert controller.settings.get("capture_window_exclude_from_capture") is False
        assert any(w is win and excl is False for w, excl in recorded_calls)
        assert win._excluded_from_capture is False

        # Re-enabling setting re-applies exclusion while Live ON; turning Live OFF clears it
        win.set_exclude_from_capture_enabled(True)
        assert win._excluded_from_capture is True
        win.set_live_monitoring(False)
        assert win._excluded_from_capture is False
    finally:
        win.set_live_monitoring(False)
        win._live_timer.stop()
        win._hover_leave_timer.stop()
        controller.capture_window = None
        win.close()
        win.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()

    # Settings toggle appears on Windows and is omitted on non-Windows platforms
    monkeypatch.setattr(capture_settings_mod.sys, "platform", "win32")
    win_page = capture_settings_mod.build_capture_page(
        SimpleNamespace(controller=controller, s=controller.settings)
    )
    try:
        card = win_page.findChild(SwitchSettingCard, "capture_window_exclude_from_capture")
        assert card is not None
        assert card.isChecked() is True
        card.setChecked(False)
        assert controller.settings.get("capture_window_exclude_from_capture") is False
    finally:
        win_page.close()
        win_page.deleteLater()
        app.processEvents()

    monkeypatch.setattr(capture_settings_mod.sys, "platform", "linux")
    linux_page = capture_settings_mod.build_capture_page(
        SimpleNamespace(controller=controller, s=controller.settings)
    )
    try:
        assert linux_page.findChild(SwitchSettingCard, "capture_window_exclude_from_capture") is None
    finally:
        linux_page.close()
        linux_page.deleteLater()
        app.processEvents()


def test_capture_live_button_indicator_settings_wrap_and_save_ocr_images(
    controller, app, monkeypatch, tmp_path
):
    from pathlib import Path
    from unittest.mock import Mock

    from PIL import Image
    from PyQt6.QtCore import QPoint, QRect
    from PyQt6.QtGui import QIcon
    from qfluentwidgets import PushButton

    from screen_translate.core import ocr_images as ocr_img_mod
    from screen_translate.ui import screen_capture as sc_mod
    from screen_translate.ui.widgets import (
        SettingsCardGroup,
        WidgetSettingCard,
        make_switch_setting_card,
    )
    from screen_translate.ui.windows.capture_window import CaptureWindow

    # 1. CaptureWindow trigger button preserves Fluent QSS and arms -> "Live · Stop" -> stops
    controller.capture_unavailable_reason = lambda *_a, **_kw: ""  # type: ignore[method-assign]
    win = CaptureWindow(controller)
    controller.capture_window = win
    try:
        assert win._btn_capture_trigger.text() == "Translate"
        assert len(win._btn_capture_trigger.styleSheet()) > 1000
        win._btn_live.click()
        app.processEvents()
        assert win.is_live_armed() is True
        assert win.is_live_monitoring() is False
        assert win._btn_capture_trigger.text() == "Translate"
        win.set_live_monitoring(True)
        assert win._btn_capture_trigger.text() == "Live · Stop"
        assert len(win._btn_capture_trigger.styleSheet()) > 1000
        assert "#22c55e" in win._btn_capture_trigger.styleSheet() or "34, 197, 94" in win._btn_capture_trigger.styleSheet()
        win._btn_capture_trigger.click()
        assert win.is_live_monitoring() is False
        assert win._btn_capture_trigger.text() == "Translate"
        assert len(win._btn_capture_trigger.styleSheet()) > 1000
    finally:
        win.set_live_monitoring(False)
        win._live_timer.stop()
        win._hover_leave_timer.stop()
        controller.capture_window = None
        win.close()
        win.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()

    # 2. Setting cards wrap long descriptions without squeezing titles, centering text, or clipping vertically
    group = SettingsCardGroup("App")
    sw_card = make_switch_setting_card(
        icon=QIcon(),
        title="Check for updates on startup",
        content="This is a very long setting description " * 6,
        checked=True,
        on_changed=lambda _v: None,
        parent=group,
    )
    w_card = WidgetSettingCard(
        QIcon(),
        "Widget setting",
        "Another very long description that should wrap cleanly inside the card " * 4,
        PushButton("Action"),
        parent=group,
    )
    group.addSettingCards([sw_card, w_card])
    group.resize(640, 400)
    group.show()
    app.processEvents()
    try:
        for card in (sw_card, w_card):
            assert card.contentLabel.wordWrap() is True
            assert card._text_container.maximumWidth() <= 560
            assert card.maximumHeight() > 70
            assert card.width() <= 640
            assert (
                card.titleLabel.width()
                >= card.titleLabel.fontMetrics().horizontalAdvance(card.titleLabel.text())
            )
            assert card.contentLabel.height() >= card.contentLabel.heightForWidth(
                card.contentLabel.width()
            )
            assert (
                card.height()
                >= card.titleLabel.height() + card.contentLabel.height() + 16
            )
            assert card.titleLabel.mapTo(card, QPoint(0, 0)).x() == 48
            assert card.contentLabel.mapTo(card, QPoint(0, 0)).x() == 48
        assert sw_card.switchButton.geometry().right() <= sw_card.width()

        # Verify flush-left alignment and max text width on wide (1000px) cards too
        group.resize(1000, 400)
        app.processEvents()
        for card in (sw_card, w_card):
            assert card.titleLabel.mapTo(card, QPoint(0, 0)).x() == 48
            assert card.contentLabel.mapTo(card, QPoint(0, 0)).x() == 48
            assert card.contentLabel.width() <= 560
        assert sw_card.switchButton.geometry().right() <= sw_card.width()
    finally:
        group.close()
        group.deleteLater()
        app.processEvents()

    # 3. capture_rect_image honors keep_full_image=True on Qt grabs
    monkeypatch.setattr(ocr_img_mod, "OCR_IMAGE_MANIFEST_PATH", tmp_path / "ocr_images.json")
    monkeypatch.setattr(sc_mod, "captured_dir", lambda: tmp_path / "captured")
    fake_screen = Mock()
    fake_screen.geometry.return_value = QRect(0, 0, 800, 600)
    monkeypatch.setattr(sc_mod.QGuiApplication, "screens", lambda: [fake_screen])
    monkeypatch.setattr(
        sc_mod,
        "_grab_single_screen_rect",
        lambda _scr, _rect: Image.new("RGB", (120, 60), (40, 80, 120)),
    )

    img_off = sc_mod.capture_rect_image(
        QRect(0, 0, 120, 60), fake_screen, keep_full_image=False, backend="Auto", run_id="run_off"
    )
    assert img_off is not None
    assert ocr_img_mod.load_ocr_image_manifest() == []

    img_on = sc_mod.capture_rect_image(
        QRect(0, 0, 120, 60), fake_screen, keep_full_image=True, backend="Auto", run_id="run_on"
    )
    assert img_on is not None
    records = ocr_img_mod.load_ocr_image_manifest()
    assert len(records) == 1
    assert records[0].run_id == "run_on"
    assert records[0].tag == "capture_raw"
    assert Path(records[0].path).is_file()


def test_detached_window_customization_resize_and_topmost_above_capture(
    controller, app
):
    from unittest.mock import Mock

    from PyQt6.QtCore import QEvent

    from screen_translate.ui.windows.capture_window import CaptureWindow
    from screen_translate.ui.windows.floating_text_window import DetachedWindow

    qw = DetachedWindow(controller, "q")
    rw = DetachedWindow(controller, "res")
    controller.query_window = qw
    controller.result_window = rw
    cap = CaptureWindow(controller)
    controller.capture_window = cap
    try:
        # 1. Resize + set_text preserves user dimensions and persists geometry
        rw.show()
        qw.show()
        app.processEvents()
        rw.resize(480, 210)
        app.processEvents()
        rw.set_text("Short line")
        app.processEvents()
        assert rw.width() == 480
        assert rw.height() == 210
        assert controller.settings.get("ex_resw_geometry", "").endswith(",480,210")

        # 2. Hover controls bar + size grip + border/opacity customization
        rw._hovered = True
        rw._update_controls_visibility()
        app.processEvents()
        assert rw._controls_bar.isVisible()
        assert rw._size_grip.isVisible()

        rw.set_overlay_opacity(0.45)
        assert abs(rw.overlay_opacity() - 0.45) < 1e-6
        assert abs(float(controller.settings.get("tb_ex_res_bg_opacity")) - 0.45) < 1e-6

        rw.set_show_border(False)
        assert rw.show_border() is False
        rw.set_show_border(True)
        rw.set_border_color("#FF5500")
        rw.set_border_width(3)
        assert rw.border_color() == "#FF5500"
        assert rw.border_width() == 3
        rw.set_show_controls_on_hover(False)
        assert rw.show_controls_on_hover() is False
        assert not rw._controls_bar.isVisible()

        # Context menu contains new Border and hover controls options
        menu = qw._build_context_menu()
        labels = [a.text() for a in menu.actions() if a.text()]
        assert "Border" in labels
        assert "Show Controls on Hover" in labels
        menu.deleteLater()

        # 3. Paint succeeds cleanly with border on/off and custom opacity
        assert not rw.grab().isNull()

        # 4. Showing/raising CaptureWindow re-raises visible DetachedWindows above it
        rw.raise_topmost = Mock()  # type: ignore[method-assign]
        qw.raise_topmost = Mock()  # type: ignore[method-assign]
        cap._show_overlay_preserving_focus(activate=False)
        app.processEvents()
        assert rw.raise_topmost.called
        assert qw.raise_topmost.called
    finally:
        cap._live_timer.stop()
        cap._hover_leave_timer.stop()
        cap.close()
        cap.deleteLater()
        qw.close()
        qw.deleteLater()
        rw.close()
        rw.deleteLater()
        controller.capture_window = None
        controller.query_window = None
        controller.result_window = None
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
