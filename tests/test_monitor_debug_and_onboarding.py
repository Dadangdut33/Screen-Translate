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
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(
        "screen_translate.core.ocr.catalog.version_cache_path",
        lambda: tmp_path / "ocr_versions_cache.json",
    )
    monkeypatch.setattr(OCRController, "refresh_all", lambda self: None)
    monkeypatch.setattr(OCRController, "refresh", lambda self, engine: None)
    monkeypatch.setattr(OCRController, "ensure_versions_loaded", lambda self, engine, force=False: None)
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


def test_onboarding_card_click_goes_directly_to_setup_and_keybinds_step(controller, app):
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

        # Next: Review opens Ready & Appearance summary page (Step 6)
        onboarding.next_ready_button.click()
        app.processEvents()
        assert onboarding._ready_page is not None
        assert onboarding.pages.currentWidget() is onboarding._ready_page
        assert onboarding.stepper._current_step == 5
        assert "EasyOCR" in onboarding._summary_ocr_lbl.text()

        # Back steps cleanly: Ready (5) -> Keybinds (4) -> OS & Capture (3) -> Setup (2) -> Choose OCR (1) -> Welcome (0)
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


def test_redo_onboarding_resets_flag_and_starts_at_step_one(controller, app, monkeypatch):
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

        def grabWindow(self, wid: int, x: int = 0, y: int = 0, w: int = -1, h: int = -1) -> QPixmap:
            self.calls.append((wid, x, y, w, h))
            pw = rect.width() if w < 0 else w
            ph = rect.height() if h < 0 else h
            pm = QPixmap(max(1, pw), max(1, ph))
            pm.fill(color)
            return pm

    return _FakeScreen()


def test_capture_rect_image_uses_screen_local_coords_on_negative_secondary_monitor(app, monkeypatch):
    primary = _make_fake_screen("Primary", QRect(0, 0, 1920, 1080), QColor(20, 40, 60))
    secondary = _make_fake_screen("LeftMon", QRect(-1920, 0, 1920, 1080), QColor(200, 100, 50))
    monkeypatch.setattr(QGuiApplication, "screens", staticmethod(lambda: [primary, secondary]))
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
    secondary = _make_fake_screen("LeftMon", QRect(-100, 0, 100, 100), QColor(255, 0, 0))
    monkeypatch.setattr(QGuiApplication, "screens", staticmethod(lambda: [primary, secondary]))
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


def test_sync_screen_overlays_adapts_dynamically_to_monitor_changes(controller, app, monkeypatch):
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
        assert "Screen Translate Monitor & Capture Diagnostics" in debug_widget.build_diagnostic_report()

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
            lbl.text() for lbl in onboarding._os_capture_page.findChildren(type(onboarding.status))
        )
        assert "Monitor Debug" in os_texts or any(
            "Monitor Debug" in getattr(w, "text", lambda: "")()
            for w in onboarding._os_capture_page.findChildren(QApplication.desktopSettingsAware and object)
            if callable(getattr(w, "text", None))
        )

        # Back from Step 4 in text-only mode returns to Step 2 (Choose OCR, skipping Step 3)
        onboarding.back_button.click()
        app.processEvents()
        assert onboarding.pages.currentWidget() is onboarding._choose_ocr_page

        # Complete text-only flow through Ready -> Finish
        onboarding.text_only_button.click()
        onboarding.next_keybinds_button.click()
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


def test_neural_ocr_install_uv_wording_and_missing_uv_link(controller, app, monkeypatch):
    from types import SimpleNamespace

    from screen_translate.ui.pages.settings import neural_ocr

    monkeypatch.setattr(neural_ocr, "find_uv", lambda: None)
    page = neural_ocr.NeuralOCRSettings(SimpleNamespace(controller=controller, s=controller.settings), "PaddleOCR")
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
        win.set_idle_opacity(0.12)
        win.set_hover_opacity(0.45)
        assert controller.settings.get("capture_window_border_color") == "#ff6600"
        assert controller.settings.get("capture_window_border_opacity") == pytest.approx(0.6)
        assert controller.settings.get("capture_window_idle_opacity") == pytest.approx(0.12)
        assert controller.settings.get("capture_window_hover_opacity") == pytest.approx(0.45)

        # Full right-click context menu has all expected controls
        menu = win._build_context_menu()
        labels = [act.text() for act in menu.actions() if act.text()]
        assert "Capture & Translate" in labels
        assert "Area Translate Overlay (Lens)" in labels
        assert "Show Controls on Hover" in labels
        assert "Pinned (Frameless)" in labels
        assert "Always on Top" in labels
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
        assert not win._btn_capture.isVisible()
        assert win._btn_capture_icon.isVisible()
        assert not win._btn_capture_lens.isVisible()
        assert win._btn_capture_lens_icon.isVisible()
        assert win._btn_capture_icon.toolTip()
        assert win._btn_capture_lens_icon.toolTip()

        # Wider width restores full text+icon buttons
        win.resize(600, 150)
        app.processEvents()
        assert win._btn_capture.isVisible()
        assert not win._btn_capture_icon.isVisible()
        assert win._btn_capture.text() == "Capture and Translate"
        assert win._btn_capture_lens.text() == "Overlay (Lens)"
    finally:
        win._hover_leave_timer.stop()
        win.close()
        win.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_hotkey_dialog_has_shortcut_recorder_and_table_checkbox_has_fixed_column(controller, app):
    from screen_translate.ui.pages.settings.hotkey_task_dialog import HotkeyTaskDialog
    from screen_translate.ui.pages.settings.hotkeys import HotkeyBindingsEditor, ShortcutRecorderButton

    editor = HotkeyBindingsEditor(controller)
    dlg = HotkeyTaskDialog(controller, {"action": "snip", "shortcut": "ctrl+alt+t"}, is_new=True)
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
        recorder.focusOutEvent(QFocusEvent(QFocusEvent.Type.FocusOut, Qt.FocusReason.MouseFocusReason))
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

    for key in ("capture", "capture_lens", "capture_ocr", "capture_grab", "capture_toggle"):
        assert key in HOTKEY_ACTION_LABELS
        assert HOTKEY_ACTION_LABELS[key].startswith("Capture Window:")

    win = CaptureWindow(controller)
    controller.capture_window = win
    try:
        spy = Mock()
        win.trigger_capture = spy  # type: ignore[method-assign]
        controller.capture_unavailable_reason = lambda *_a, **_kw: ""  # type: ignore[method-assign]

        assert controller.execute_task_binding({"action": "capture_ocr", "enabled": True}) is True
        assert spy.call_args.kwargs.get("after_action") == "ocr_only"

        assert controller.execute_task_binding({"action": "capture_grab", "enabled": True}) is True
        assert spy.call_args.kwargs.get("after_action") == "grab_result"

        assert not win.isVisible()
        assert controller.execute_task_binding({"action": "capture_toggle", "enabled": True}) is True
        assert win.isVisible()
        assert controller.execute_task_binding({"action": "capture_toggle", "enabled": True}) is True
        assert not win.isVisible()
    finally:
        win._hover_leave_timer.stop()
        controller.capture_window = None
        win.close()
        win.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_capture_window_renders_lens_overlay_in_place_and_keybind_supports_capture_lens(controller, app):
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
        assert controller.execute_task_binding({"action": "capture_lens", "enabled": True}) is True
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
        menu_labels = [act.text() for act in win._build_context_menu().actions() if act.text()]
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


def test_vision_openrouter_free_preset_confirmation_and_full_window_modal_parent(controller, app, monkeypatch):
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
    vision = VisionSettings(SimpleNamespace(controller=controller, s=controller.settings))
    vision.setParent(top_win)
    try:
        # "Copy compatible settings" button should no longer exist
        btn_texts = [b.text() for b in vision.findChildren(PushButton)]
        assert "Copy compatible settings" not in btn_texts
        assert "Copy OpenRouter settings" not in btn_texts

        # Clicking the OpenRouter Free preset icon button confirms using the top-level window parent
        vision.openrouter_preset_button.click()
        assert captured_parents == [top_win]
        assert controller.settings.get("vision_base_url") == "https://openrouter.ai/api/v1"
        assert controller.settings.get("vision_model") == "openrouter/free"
    finally:
        top_win.close()
        top_win.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
