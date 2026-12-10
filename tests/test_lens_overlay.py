"""Tests for Google-Lens overlay rendering, batch translation, and snip action bar."""

from __future__ import annotations

from unittest.mock import Mock

from PIL import Image
from PyQt6.QtCore import QPoint, QPointF, QRect, QSize, Qt
from PyQt6.QtGui import QColor, QEnterEvent, QMouseEvent
from qfluentwidgets import Theme, setTheme

from screen_translate.config import settings as settings_module
from screen_translate.config.settings import SettingsManager
from screen_translate.core.ocr.base import OCRTextBlock
from screen_translate.core.ocr.vision import VisionOverlayResult
from screen_translate.ui import hotkeys
from screen_translate.ui.controller import AppController, translate_blocks_with_backend
from screen_translate.ui.ocr_controller import OCRController
from screen_translate.ui.overlays.snip_overlay import SnipOverlay
from screen_translate.ui.windows.floating_text_window import DetachedWindow
from screen_translate.ui.windows.lens_overlay import (
    LensOverlayWindow,
    TranslatedBlock,
    render_lens_pixmap,
    sample_region_colors,
)


def test_sample_region_colors_and_render_pixmap(app):
    dark_img = Image.new("RGB", (200, 100), (15, 20, 30))
    blk = OCRTextBlock(x=20, y=20, width=120, height=40, text="Test")
    bg, fg = sample_region_colors(dark_img, blk)
    assert bg == (15, 20, 30)
    assert fg == (246, 246, 246)

    light_img = Image.new("RGB", (200, 100), (240, 240, 240))
    bg_l, fg_l = sample_region_colors(light_img, blk)
    assert bg_l == (240, 240, 240)
    assert fg_l == (20, 20, 20)

    pixmap = render_lens_pixmap(light_img, [TranslatedBlock(blk, "Translated sample", bg_l, fg_l)])
    assert not pixmap.isNull()
    assert pixmap.width() == 200 and pixmap.height() == 100


def test_translate_blocks_batches_and_falls_back_on_delimiter_mismatch():
    backend = Mock()
    blocks = [
        OCRTextBlock(0, 0, 50, 20, "One"),
        OCRTextBlock(0, 30, 50, 20, "Two"),
    ]
    backend.translate.return_value = "Uno\n[[ST_BLK]]\nDos"
    assert translate_blocks_with_backend(backend, blocks, "en", "es") == ["Uno", "Dos"]
    assert backend.translate.call_count == 1

    backend.translate.reset_mock()
    backend.translate.side_effect = ["mangled batch response", "Uno", "Dos"]
    assert translate_blocks_with_backend(backend, blocks, "en", "es") == ["Uno", "Dos"]
    assert backend.translate.call_count == 3


def test_lens_overlay_window_toggle_and_copy(app, monkeypatch, tmp_path):
    setTheme(Theme.DARK, save=False)
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda self: None)
    ctrl = AppController(SettingsManager())
    img = Image.new("RGB", (240, 120), (30, 30, 30))
    blk = OCRTextBlock(16, 16, 140, 40, "Original")
    win = LensOverlayWindow(
        ctrl,
        img,
        [TranslatedBlock(blk, "Translated", (30, 30, 30), (246, 246, 246))],
        anchor_rect=QRect(100, 100, 240, 120),
    )
    try:
        win.show()
        app.processEvents()
        assert win.translated_text() == "Translated"
        assert win.original_text() == "Original"
        win._btn_toggle.click()
        assert "translated" in win._btn_toggle.text().lower()
        win._btn_copy.click()
        assert app.clipboard().text() == "Translated"
    finally:
        win.close()
        ctrl.ocr._closed = True
        ctrl.deleteLater()
        app.processEvents()


def test_snip_overlay_shows_action_bar_by_default_and_respects_direct_mode(app, monkeypatch, tmp_path):
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda self: None)
    ctrl = AppController(SettingsManager())
    ctrl.execute_snip_action = Mock()

    overlay = SnipOverlay(ctrl, screen_index=0)
    ctrl.snip_overlays = [overlay]
    try:
        overlay.start_snip(mode="menu")
        assert overlay._should_show_action_menu() is True
        overlay._start = QPoint(10, 10)
        overlay._current = QPoint(120, 80)
        overlay._selecting = True
        release = QMouseEvent(
            QMouseEvent.Type.MouseButtonRelease,
            QPointF(120, 80),
            QPointF(overlay.mapToGlobal(QPoint(120, 80))),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        overlay.mouseReleaseEvent(release)
        assert not overlay.action_bar.isHidden()
        ctrl.execute_snip_action.assert_not_called()

        # Clicking Lens action button in the quick action bar dispatches "lens".
        overlay.action_bar.btn_lens.click()
        ctrl.execute_snip_action.assert_called_once()
        assert ctrl.execute_snip_action.call_args.args[0] == "lens"

        # Direct mode ("lens") bypasses the action menu immediately.
        ctrl.execute_snip_action.reset_mock()
        overlay.start_snip(mode="lens")
        assert overlay._should_show_action_menu() is False
        overlay._start = QPoint(10, 10)
        overlay._current = QPoint(100, 60)
        overlay._selecting = True
        overlay.mouseReleaseEvent(release)
        ctrl.execute_snip_action.assert_called_once()
        assert ctrl.execute_snip_action.call_args.args[0] == "lens"
    finally:
        overlay.cancel()
        overlay.deleteLater()
        ctrl.ocr._closed = True
        ctrl.deleteLater()
        app.processEvents()


def test_lens_overlay_exact_position_and_hover_only_toolbar(app, monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_SESSION_TYPE", "")
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda self: None)
    ctrl = AppController(SettingsManager())
    img = Image.new("RGB", (240, 120), (30, 30, 30))
    blk = OCRTextBlock(16, 16, 140, 40, "Original")
    anchor = QRect(180, 260, 240, 120)
    win = LensOverlayWindow(
        ctrl,
        img,
        [TranslatedBlock(blk, "Translated", (30, 30, 30), (246, 246, 246))],
        anchor_rect=anchor,
    )
    try:
        win.show()
        app.processEvents()
        assert win.pos() == QPoint(180, 260)
        assert win.size() == QSize(240, 120)
        assert win._hovered is False
        assert win._toolbar.isVisible() is False

        win.enterEvent(QEnterEvent(QPointF(10, 10), QPointF(190, 270), QPointF(190, 270)))
        app.processEvents()
        assert win._hovered is True
        assert win._toolbar.isVisible() is True

        win._set_hovered(False)
        app.processEvents()
        assert win._hovered is False
        assert win._toolbar.isVisible() is False
    finally:
        win.close()
        ctrl.ocr._closed = True
        ctrl.deleteLater()
        app.processEvents()


def test_lens_mode_does_not_show_query_or_result_windows(app, monkeypatch, tmp_path):
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda self: None)
    settings = SettingsManager()
    settings.set("save_history", False)
    settings.set("show_query_window_after_capture", True)
    settings.set("show_result_window_after_capture", True)
    ctrl = AppController(settings)

    qw = DetachedWindow(ctrl, "q")
    rw = DetachedWindow(ctrl, "res")
    ctrl.query_window = qw
    ctrl.result_window = rw
    qw.hide()
    rw.hide()

    ocr_signals: list[str] = []
    trans_signals: list[str] = []
    lens_signals: list[tuple[str, str]] = []
    ctrl.ocr_completed.connect(ocr_signals.append)
    ctrl.translation_completed.connect(trans_signals.append)
    ctrl.lens_completed.connect(lambda o, t: lens_signals.append((o, t)))

    try:
        img = Image.new("RGB", (200, 80), (20, 20, 20))
        blk = OCRTextBlock(10, 10, 100, 24, "Bonjour")
        ctrl._pending_lens_image = img
        ctrl._pending_lens_rect = QRect(100, 200, 200, 80)
        ctrl._pending_lens_blocks = [blk]
        ctrl._on_lens_blocks_translated(["Hello"])
        app.processEvents()

        assert ocr_signals == []
        assert trans_signals == []
        assert lens_signals == [("Bonjour", "Hello")]
        assert qw.isVisible() is False
        assert rw.isVisible() is False

        ctrl._pending_lens_image = img
        ctrl._pending_lens_rect = QRect(100, 200, 200, 80)
        ctrl._on_lens_vision_translated(
            VisionOverlayResult(
                blocks=[(blk, "Hola")],
                full_text="Hola",
                model="test-model",
                source_language="es",
                target_language="en",
                run_id="run-1",
            )
        )
        app.processEvents()
        assert ocr_signals == []
        assert trans_signals == []
        assert qw.isVisible() is False
        assert rw.isVisible() is False
    finally:
        for overlay in list(ctrl._lens_overlays):
            overlay.close()
        qw.close()
        rw.close()
        ctrl.ocr._closed = True
        ctrl.deleteLater()
        app.processEvents()


def test_detached_window_context_menu_actions(app, monkeypatch, tmp_path):
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda self: None)
    ctrl = AppController(SettingsManager())
    win = DetachedWindow(ctrl, "res")
    win.set_text("Sample translation")
    try:
        assert win._label.contextMenuPolicy() == Qt.ContextMenuPolicy.NoContextMenu
        menu = win._build_context_menu()
        labels = [act.text() for act in menu.actions() if act.text()]
        assert "Copy" in labels
        assert "Pinned (Frameless)" in labels
        assert "Always on Top" in labels
        assert any(label.startswith("Opacity") for label in labels)
        assert "Change Background Color…" in labels
        assert "Change Text Color…" in labels
        assert "Close" in labels

        pin_act = next(act for act in menu.actions() if act.text() == "Pinned (Frameless)")
        pin_act.trigger()
        assert win.is_pinned() is False

        top_act = next(act for act in menu.actions() if act.text() == "Always on Top")
        top_act.trigger()
        assert win.is_always_on_top() is False

        win.set_overlay_opacity(0.6)
        assert abs(win.overlay_opacity() - 0.6) < 1e-6

        win.set_background_color("#112233")
        assert win.background_color() == "#112233"
        win.set_font_color("#AABBCC")
        assert QColor(win.font_color()).name().lower() == "#aabbcc"
    finally:
        win.close()
        ctrl.ocr._closed = True
        ctrl.deleteLater()
        app.processEvents()


def test_custom_snip_menu_items_and_grab_result_visibility_workflow(app, monkeypatch, tmp_path):
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda self: None)
    settings = SettingsManager()
    settings.set("save_history", False)

    # Customize the Snip quick menu: keep only Grab Result (renamed) and Cancel
    hotkeys.save_snip_menu_items(
        settings,
        [
            {
                "id": "custom_grab",
                "label": "Grab Translation",
                "action": "grab_result",
                "icon": "mdi6.star-outline",
                "show_text": True,
                "enabled": True,
            },
            {
                "id": "cancel",
                "label": "Dismiss",
                "action": "cancel",
                "icon": "mdi6.close",
                "show_text": False,
                "enabled": True,
            },
        ],
    )

    ctrl = AppController(settings)
    overlay = SnipOverlay(ctrl, screen_index=0)
    ctrl.snip_overlays = [overlay]
    qw = DetachedWindow(ctrl, "q")
    rw = DetachedWindow(ctrl, "res")
    ctrl.query_window = qw
    ctrl.result_window = rw
    qw.hide()
    rw.hide()

    try:
        overlay.action_bar.rebuild_actions()
        assert overlay.action_bar.btn_grab_result is not None
        assert overlay.action_bar.btn_grab_result.text() == "Grab Translation"  # type: ignore[attr-defined]
        assert overlay.action_bar.btn_translate is None

        # Grab Result copies translated text to clipboard without showing query/result windows by default
        ctrl._pending_ocr_grab_result = True
        ctrl._pending_history_query = "Bonjour"
        ctrl._active_task_context = None
        ctrl._on_translation_done("Hello clipped")
        app.processEvents()
        assert ctrl.grab_latest_result_to_clipboard() == "Hello clipped"
        assert qw.isVisible() is False
        assert rw.isVisible() is False

        # Custom workflow overriding visibility to show ONLY Result Window and hide Query Window
        ctrl._pending_ocr_grab_result = True
        ctrl._pending_history_query = "Bonjour"
        ctrl._active_task_context = {
            "override_visibility": True,
            "show_query_after": "no",
            "show_result_after": "yes",
        }
        ctrl._on_translation_done("Visible result")
        app.processEvents()
        assert qw.isVisible() is False
        assert rw.isVisible() is True
    finally:
        overlay.cancel()
        overlay.deleteLater()
        qw.close()
        rw.close()
        ctrl.ocr._closed = True
        ctrl.deleteLater()
        app.processEvents()


def test_ocr_only_mode_does_not_open_result_window(app, monkeypatch, tmp_path):
    from screen_translate.ui.windows.capture_window import CaptureWindow

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda self: None)
    ctrl = AppController(SettingsManager())
    ctrl.settings.set("show_query_window_after_capture", True)
    ctrl.settings.set("show_result_window_after_capture", True)
    ctrl.set_active_backend("translators-google")

    qw = DetachedWindow(ctrl, "q")
    rw = DetachedWindow(ctrl, "res")
    ctrl.query_window = qw
    ctrl.result_window = rw
    qw.hide()
    rw.hide()

    # Track what MainWindow._on_ocr_result checks when ocr_completed fires
    observed_show_result_on_signal: list[bool] = []
    ctrl.ocr_completed.connect(
        lambda _txt: observed_show_result_on_signal.append(ctrl.should_show_result_after_capture())
    )
    cap = CaptureWindow(ctrl)
    cap._controls_bar.hide()

    try:
        # 1. Explicit OCR-only run (translate=False) with an active translation engine:
        #    Result Window must NOT open.
        ctrl._pending_ocr_translate = False
        ctrl._active_task_context = None
        ctrl._on_ocr_done("Extracted OCR text")
        app.processEvents()
        assert observed_show_result_on_signal[-1] is False
        assert ctrl.should_show_result_after_capture() is False
        assert qw.isVisible() is True
        assert qw._text == "Extracted OCR text"
        assert rw.isVisible() is False

        # 2. Capture & Translate action when Translation Engine is "None" (OCR-only):
        #    Result Window must NOT open, and Live task context sets show_result_after="no".
        qw.hide()
        rw.hide()
        ctrl.set_active_backend("None")
        assert cap._live_task_context("translate")["show_result_after"] == "no"
        ctrl._pending_ocr_translate = True
        ctrl._active_task_context = None
        ctrl._on_ocr_done("Text without translator")
        app.processEvents()
        assert observed_show_result_on_signal[-1] is False
        assert qw.isVisible() is True
        assert rw.isVisible() is False

        # 3. Normal translate run still allows Result Window to show when translation runs.
        ctrl.set_active_backend("translators-google")
        assert cap._live_task_context("translate")["show_result_after"] == "yes"
        monkeypatch.setattr(ctrl, "run_translation", lambda _text: None)
        ctrl._pending_ocr_translate = True
        ctrl._on_ocr_done("Bonjour")
        app.processEvents()
        assert observed_show_result_on_signal[-1] is True
    finally:
        cap.close()
        cap.deleteLater()
        qw.close()
        rw.close()
        ctrl.ocr._closed = True
        ctrl.deleteLater()
        app.processEvents()
