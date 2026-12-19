"""Regression tests for capture hover/move responsiveness, snip latency, and loading overlays."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

from PIL import Image, ImageDraw
from PyQt6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PyQt6.QtGui import QEnterEvent, QMouseEvent, QPixmap
from qfluentwidgets import ComboBox, SwitchButton, Theme, setTheme

from screen_translate.config import settings as settings_module
from screen_translate.config.settings import SettingsManager
from screen_translate.core.ocr.base import OCRTextBlock
from screen_translate.ui.controller import AppController
from screen_translate.ui.ocr_controller import OCRController
from screen_translate.ui.overlays.snip_overlay import SnipOverlay
from screen_translate.ui.windows.capture_window import CaptureWindow
from screen_translate.ui.windows.lens_overlay import (
    LensLoadingOverlay,
    LensOverlayWindow,
    TranslatedBlock,
)


def _left_mouse_event(etype: QEvent.Type, local_pos: QPoint, global_pos: QPoint) -> QMouseEvent:
    btn = Qt.MouseButton.LeftButton
    buttons = Qt.MouseButton.NoButton if etype == QEvent.Type.MouseButtonRelease else btn
    return QMouseEvent(
        etype,
        QPointF(local_pos),
        QPointF(global_pos),
        btn,
        buttons,
        Qt.KeyboardModifier.NoModifier,
    )


def _make_controller(monkeypatch, tmp_path) -> AppController:
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda _self: None)
    monkeypatch.setattr(OCRController, "is_ready", lambda *_args: True)
    monkeypatch.setattr(OCRController, "warmup_active_engine", lambda _self: None)
    settings = SettingsManager()
    return AppController(settings)


def test_selection_damage_includes_moving_borders_and_excludes_unchanged_interior() -> None:
    from screen_translate.ui.overlays.capture_region_overlay import selection_damage

    old = QRect(30, 30, 500, 400)
    new = QRect(30, 30, 520, 370)
    damage = selection_damage(old, new)
    for rect in (old, new):
        assert damage.contains(rect.bottomRight())
        assert damage.contains(rect.topLeft())
    assert damage.contains(QPoint(540, 200))
    assert damage.contains(QPoint(100, 410))
    assert not damage.contains(QPoint(100, 100))
    assert not damage.contains(QPoint(0, 0))


def test_capture_window_hover_and_move_skip_expensive_rebuilds(app, monkeypatch, tmp_path) -> None:
    controller = _make_controller(monkeypatch, tmp_path)
    win = CaptureWindow(controller)
    controller.capture_window = win
    try:
        win.resize(580, 180)
        win.move(80, 80)
        win.show()
        app.processEvents()

        refresh_spy = Mock(wraps=win._refresh_engine_and_languages)
        monkeypatch.setattr(win, "_refresh_engine_and_languages", refresh_spy)
        qss_spy = Mock(wraps=win._controls_bar.setStyleSheet)
        monkeypatch.setattr(win._controls_bar, "setStyleSheet", qss_spy)
        adjust_spy = Mock(wraps=win._controls_bar.adjustSize)
        monkeypatch.setattr(win._controls_bar, "adjustSize", adjust_spy)
        move_spy = Mock(wraps=win._controls_bar.move)
        monkeypatch.setattr(win._controls_bar, "move", move_spy)

        # Hovering when state has not changed must NOT rebuild engines/languages or re-apply QSS.
        win._hovered = False
        win.enterEvent(QEnterEvent(QPointF(10, 10), QPointF(10, 10), QPointF(90, 90)))
        app.processEvents()
        assert win._hovered is True
        assert win._controls_bar.isVisible() is True
        assert refresh_spy.call_count == 0
        assert qss_spy.call_count == 0

        # Moving the CaptureWindow while the bar is visible must reposition only, without adjustSize().
        adjust_spy.reset_mock()
        move_spy.reset_mock()
        win.move(140, 120)
        app.processEvents()
        assert move_spy.call_count >= 1
        assert adjust_spy.call_count == 0

        # Leaving and re-entering after external language change updates indices without full rebuild.
        win._hovered = False
        win._controls_bar.hide()
        controller.settings.set("targetLang", "ja")
        win.enterEvent(QEnterEvent(QPointF(10, 10), QPointF(10, 10), QPointF(150, 130)))
        assert refresh_spy.call_count == 0
        assert win.cb_target.currentData() == "ja"

        # Marking engines dirty forces full refresh on next enterEvent.
        win._hovered = False
        win._controls_bar.hide()
        win._engines_dirty = True
        win.enterEvent(QEnterEvent(QPointF(10, 10), QPointF(10, 10), QPointF(150, 130)))
        assert refresh_spy.call_count == 1
        assert win._engines_dirty is False
    finally:
        win.close()
        win.deleteLater()
        controller.capture_window = None


def test_capture_window_clears_stale_lens_and_shows_loading_on_non_live_capture(app, monkeypatch, tmp_path) -> None:
    controller = _make_controller(monkeypatch, tmp_path)
    monkeypatch.setattr(controller, "capture_unavailable_reason", lambda *_args, **_kwargs: "")
    controller.run_lens_ocr = Mock()  # type: ignore[method-assign]

    win = CaptureWindow(controller)
    controller.capture_window = win
    try:
        win.setGeometry(40, 40, 260, 120)
        win.show()
        app.processEvents()

        # Populate a previous Lens result first.
        old_img = Image.new("RGB", (260, 120), (15, 25, 45))
        blk = OCRTextBlock(x=10, y=10, width=100, height=30, text="Old", confidence=0.95)
        win.show_lens_result(
            old_img,
            [TranslatedBlock(blk, "Previous capture", (20, 20, 20), (245, 245, 245))],
            "Old",
            "Previous capture",
            activate=False,
        )
        assert win.has_lens_result() is True
        assert win.is_loading() is False

        # Triggering a new non-live capture must clear stale Lens immediately and start loading.
        new_img = Image.new("RGB", (260, 120), (30, 45, 70))
        ImageDraw.Draw(new_img).rectangle((20, 20, 220, 100), fill=(220, 220, 235), outline=(60, 140, 230))
        monkeypatch.setattr("screen_translate.ui.windows.capture_window.capture_rect_image", lambda *_a, **_k: new_img)
        monkeypatch.setattr(win, "_wait_for_compositor_hide", lambda: None)
        win.trigger_capture(lens=True, live=False)

        assert win.has_lens_result() is False
        assert win.is_loading() is True
        assert win._loading_preview_pixmap is not None
        assert not win._loading_preview_pixmap.isNull()
        assert win._loading_stage == "Reading text..."
        assert not win.grab().isNull()

        # Transitioning to translation updates the loading stage.
        controller._update_capture_loading_stage("Translating...")
        assert win._loading_stage == "Translating..."
        assert not win.grab().isNull()

        # Showing new Lens result clears loading automatically.
        win.show_lens_result(
            new_img,
            [TranslatedBlock(blk, "Fresh capture", (20, 20, 20), (245, 245, 245))],
            "New",
            "Fresh capture",
            activate=False,
        )
        assert win.has_lens_result() is True
        assert win.is_loading() is False

        # Live monitoring capture must NOT clear existing Lens overlay or show loading pill.
        win.trigger_capture(lens=True, live=True)
        assert win.has_lens_result() is True
        assert win.is_loading() is False
    finally:
        win.close()
        win.deleteLater()
        controller.capture_window = None


def test_snip_overlay_lazy_action_bar_and_clears_pixmap_on_cancel(app, monkeypatch, tmp_path) -> None:
    controller = _make_controller(monkeypatch, tmp_path)
    controller.execute_snip_action = Mock()  # type: ignore[method-assign]
    overlay = SnipOverlay(controller, screen_index=0)
    controller.snip_overlays = [overlay]
    ready_spy = Mock(wraps=overlay.action_bar.ensure_ready)
    monkeypatch.setattr(overlay.action_bar, "ensure_ready", ready_spy)
    rebuild_spy = Mock(wraps=overlay.action_bar.rebuild_actions)
    monkeypatch.setattr(overlay.action_bar, "rebuild_actions", rebuild_spy)
    try:
        # start_snip must NOT rebuild action_bar eagerly.
        overlay.start_snip(mode="menu")
        assert rebuild_spy.call_count == 0
        assert overlay._screen_pixmap is not None

        # Cancelling must clear cached screenshot & selection coordinates.
        overlay._start = QPoint(10, 10)
        overlay._current = QPoint(80, 60)
        overlay.cancel()
        assert overlay._screen_pixmap is None
        assert overlay._start is None
        assert overlay._current is None

        # Direct capture mode must NEVER rebuild action_bar.
        overlay.start_snip(mode="lens")
        overlay._screen_pixmap = QPixmap(320, 200)
        overlay._screen_pixmap.fill(Qt.GlobalColor.darkGray)
        overlay.mousePressEvent(_left_mouse_event(QEvent.Type.MouseButtonPress, QPoint(10, 10), QPoint(10, 10)))
        overlay.mouseReleaseEvent(_left_mouse_event(QEvent.Type.MouseButtonRelease, QPoint(100, 80), QPoint(100, 80)))
        assert rebuild_spy.call_count == 0
        assert controller.execute_snip_action.call_count == 1
        assert overlay._screen_pixmap is None

        # Quick Menu reuses the unchanged action bar built by its constructor.
        overlay.start_snip(mode="menu")
        assert rebuild_spy.call_count == 0
        overlay.mousePressEvent(_left_mouse_event(QEvent.Type.MouseButtonPress, QPoint(15, 15), QPoint(15, 15)))
        overlay.mouseReleaseEvent(_left_mouse_event(QEvent.Type.MouseButtonRelease, QPoint(140, 90), QPoint(140, 90)))
        ready_spy.assert_called_once()
        rebuild_spy.assert_not_called()
        assert overlay.action_bar.isVisible() is True
    finally:
        overlay.cancel()
        overlay.close()
        overlay.deleteLater()
        controller.snip_overlays = []


def test_standalone_snip_lens_closes_stale_overlays_and_manages_loading_overlay(app, monkeypatch, tmp_path) -> None:
    controller = _make_controller(monkeypatch, tmp_path)
    monkeypatch.setattr(controller, "capture_unavailable_reason", lambda *_args, **_kwargs: "")
    monkeypatch.setattr(controller.ocr, "recognize_blocks", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(controller, "is_vision_ocr_engine", lambda *_args: False)

    old_img = Image.new("RGB", (180, 90), (25, 35, 55))
    blk = OCRTextBlock(x=10, y=10, width=80, height=24, text="Old", confidence=0.9)
    old_overlay = LensOverlayWindow(
        controller,
        old_img,
        [TranslatedBlock(blk, "Old Overlay", (20, 20, 20), (245, 245, 245))],
        anchor_rect=QRect(20, 20, 180, 90),
    )
    controller._lens_overlays.append(old_overlay)
    try:
        new_img = Image.new("RGB", (200, 100), (60, 120, 160))
        controller.run_lens_ocr(
            new_img,
            anchor_rect=QRect(40, 40, 200, 100),
            run_id="run-1",
            in_capture_window=False,
        )
        app.processEvents()

        # Existing stale overlay closes immediately, and loading overlay opens with preview.
        assert controller._lens_overlays == []
        loading = controller._loading_overlay
        assert isinstance(loading, LensLoadingOverlay)
        assert loading.isVisible() is True
        assert loading.stage() == "Reading text..."
        assert not loading.grab().isNull()

        # Light theme compact pill paints cleanly too.
        setTheme(Theme.LIGHT)
        loading.set_stage("Translating...")
        assert loading.stage() == "Translating..."
        assert not loading.grab().isNull()

        # OCR error must dismiss the loading overlay cleanly.
        monkeypatch.setattr(controller, "_show_critical", lambda *_a, **_k: None)
        controller._on_ocr_error("boom")
        app.processEvents()
        assert controller._loading_overlay is None

        # Compact pill mode for direct snip -> translate paints cleanly.
        controller._show_snip_loading_overlay(
            QRect(60, 60, 180, 80),
            stage="Reading text...",
            compact_pill=True,
        )
        assert isinstance(controller._loading_overlay, LensLoadingOverlay)
        assert not controller._loading_overlay.grab().isNull()
        controller.clear_capture_loading()
        app.processEvents()
        assert controller._loading_overlay is None
    finally:
        setTheme(Theme.DARK)
        controller.clear_capture_loading()
        controller._close_existing_lens_overlays()


def test_loading_indicator_toggle_and_compact_style_settings(app, monkeypatch, tmp_path) -> None:
    controller = _make_controller(monkeypatch, tmp_path)
    monkeypatch.setattr(controller, "capture_unavailable_reason", lambda *_args, **_kwargs: "")
    monkeypatch.setattr(controller.ocr, "recognize_blocks", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(controller, "is_vision_ocr_engine", lambda *_args: False)

    # Defaults: enabled + standard style.
    assert controller.settings.get("show_capture_loading_indicator") is True
    assert controller.settings.get("capture_loading_indicator_style") == "standard"

    win = CaptureWindow(controller)
    controller.capture_window = win
    try:
        win.setGeometry(40, 40, 260, 120)
        win.show()
        app.processEvents()

        old_img = Image.new("RGB", (260, 120), (20, 30, 50))
        ImageDraw.Draw(old_img).rectangle((16, 16, 220, 96), fill=(210, 220, 235))
        blk = OCRTextBlock(x=10, y=10, width=90, height=28, text="Old", confidence=0.95)
        monkeypatch.setattr("screen_translate.ui.windows.capture_window.capture_rect_image", lambda *_a, **_k: old_img)
        monkeypatch.setattr(win, "_wait_for_compositor_hide", lambda: None)

        # 1. Compact style on CaptureWindow: loading activates without preview scrim/pixmap.
        controller.settings.set("capture_loading_indicator_style", "compact")
        assert win.loading_indicator_style() == "compact"
        win.trigger_capture(lens=True, live=False)
        assert win.is_loading() is True
        assert win._loading_preview_pixmap is None
        assert not win.grab().isNull()

        setTheme(Theme.LIGHT)
        assert not win.grab().isNull()
        setTheme(Theme.DARK)
        controller.clear_capture_loading()

        # 2. Compact style on standalone Snip Lens uses 28x28 subtle corner badge without preview.
        controller.run_lens_ocr(
            old_img,
            anchor_rect=QRect(50, 50, 200, 90),
            run_id="run-compact",
            in_capture_window=False,
        )
        app.processEvents()
        loading = controller._loading_overlay
        assert isinstance(loading, LensLoadingOverlay)
        assert loading._subtle_compact is True
        assert loading._preview_pixmap is None
        assert loading.width() == 28 and loading.height() == 28
        assert not loading.grab().isNull()
        controller.clear_capture_loading()

        # 3. Toggling indicator OFF disables loading UI while STILL clearing stale Lens results.
        controller.settings.set("show_capture_loading_indicator", False)
        win.show_lens_result(
            old_img,
            [TranslatedBlock(blk, "Stale", (20, 20, 20), (245, 245, 245))],
            "Old",
            "Stale",
            activate=False,
        )
        assert win.has_lens_result() is True
        win.trigger_capture(lens=True, live=False)
        assert win.has_lens_result() is False
        assert win.is_loading() is False

        stale_overlay = LensOverlayWindow(
            controller,
            old_img,
            [TranslatedBlock(blk, "Stale", (20, 20, 20), (245, 245, 245))],
            anchor_rect=QRect(20, 20, 180, 90),
        )
        controller._lens_overlays.append(stale_overlay)
        controller.run_lens_ocr(
            old_img,
            anchor_rect=QRect(50, 50, 200, 90),
            run_id="run-disabled",
            in_capture_window=False,
        )
        assert controller._lens_overlays == []
        assert controller._loading_overlay is None

        # 4. Settings -> Capture page wires both controls and disables style combo when switched off.
        from screen_translate.ui.pages.settings.capture import build_capture_page

        controller.settings.set("show_capture_loading_indicator", True)
        page = build_capture_page(SimpleNamespace(controller=controller, s=controller.settings))
        toggle_card = page.findChild(object, "show_capture_loading_indicator")
        style_combo = page.findChild(ComboBox, "capture_loading_indicator_style")
        assert toggle_card is not None
        assert style_combo is not None
        switch = toggle_card.findChild(SwitchButton)
        assert switch is not None
        assert switch.isChecked() is True
        assert style_combo.isEnabled() is True
        assert style_combo.currentData() == "compact"

        style_combo.setCurrentIndex(style_combo.findData("standard"))
        assert controller.settings.get("capture_loading_indicator_style") == "standard"

        switch.setChecked(False)
        assert controller.settings.get("show_capture_loading_indicator") is False
        assert style_combo.isEnabled() is False
    finally:
        setTheme(Theme.DARK)
        controller.clear_capture_loading()
        controller._close_existing_lens_overlays()
        win.close()
        win.deleteLater()
        controller.capture_window = None
