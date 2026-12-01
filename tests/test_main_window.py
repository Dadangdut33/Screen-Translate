"""Regression coverage for resize events during FluentWindow construction."""

from __future__ import annotations

import sys
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import QCoreApplication, QPoint, QSize
from PyQt6.QtGui import QResizeEvent
from qfluentwidgets import FluentWindow, Theme, setTheme

from screen_translate.ui.pages.main_window import MainWindow


@pytest.mark.parametrize("theme", [Theme.DARK, Theme.LIGHT])
@pytest.mark.parametrize("saved_size", ["", "1100,700"])
def test_resize_during_construction_preserves_settings(app, monkeypatch, theme, saved_size):
    setTheme(theme, save=False)
    values = {"main_window_size": saved_size, "ocr_onboarding_completed": True}
    settings = Mock()
    settings.get.side_effect = lambda key, default=None: values.get(key, default)
    controller = Mock(
        settings=settings, capture_window=None, query_window=None,
        result_window=None, mask_window=None,
    )
    errors = []
    monkeypatch.setattr(sys, "excepthook", lambda *error: errors.append(error))

    base_init = FluentWindow.__init__

    def init_with_resize(self):
        base_init(self)
        # Deterministically exercise the early callback on every platform.
        assert not hasattr(self, "controller")
        QCoreApplication.sendEvent(self, QResizeEvent(self.size(), QSize()))

    monkeypatch.setattr(FluentWindow, "__init__", init_with_resize)
    # Build the actual UI, but avoid tray integration and live provider requests.
    for method in ("_build_tray", "_connect_signals", "_restore_state"):
        monkeypatch.setattr(MainWindow, method, lambda self: None)

    window = MainWindow(controller)
    try:
        assert not errors
        settings.set.assert_not_called()
        assert window.size() == (QSize(1100, 700) if saved_size else QSize(950, 600))
        # Native startup/page attachment may resize a still-hidden window.
        # This must not replace the user's requested size before first show.
        window.resize(700, 300)
        app.processEvents()
        settings.set.assert_not_called()
        window.show()
        app.processEvents()
        assert window.size() == (QSize(1100, 700) if saved_size else QSize(950, 600))
        settings.set.reset_mock()
        window.resize(1200, 800)
        app.processEvents()
        assert not errors
        settings.set.assert_called_with("main_window_size", "1200x800")

        settings.set.reset_mock()
        values["save_main_window_size"] = False
        window.resize(1250, 850)
        app.processEvents()
        settings.set.assert_not_called()
        assert not errors
    finally:
        window._is_quitting = True
        window.close()
        window.deleteLater()
        app.processEvents()


@pytest.mark.parametrize("theme", [Theme.DARK, Theme.LIGHT])
def test_ocr_chooser_and_onboarding_preserve_typed_translation(app, monkeypatch, theme):
    from PyQt6.QtWidgets import QLabel

    setTheme(theme, save=False)
    settings = Mock()
    settings.get.side_effect = lambda key, default=None: True if key == "ocr_onboarding_completed" else default
    controller = Mock(settings=settings)
    controller.ocr.ready_engines.return_value = []
    controller.ocr.busy = False
    controller.active_ocr_backend_name.return_value = "Tesseract"
    controller.capture_unavailable_reason.return_value = "Set up OCR first."
    for method in ("_build_tray", "_connect_signals", "_restore_state"):
        monkeypatch.setattr(MainWindow, method, lambda self: None)
    window = MainWindow(controller)
    try:
        window.cb_source.addItem("English", userData="en")
        controller.resolve_ocr_language_for_backend.return_value = None
        window.refresh_ocr_engines()
        window._add_navigation_items()
        window.refresh_ocr_compatibility_state()
        assert window.cb_ocr.count() == 0
        assert not window.cb_ocr.isEnabled()
        assert not window.btn_capture.isEnabled()
        assert not window.btn_snip.isEnabled()
        assert "⚠" in window.cb_source.itemText(0)
        assert window.btn_translate.isEnabled()
        assert not window.navigationInterface.widget("snip").isEnabled()
        window.tb_query.setPlainText("Typed text")
        window._on_translate_clicked()
        controller.translate_text.assert_called_once_with("Typed text")

        controller.ocr.ready_engines.return_value = ["EasyOCR"]
        controller.active_ocr_backend_name.return_value = "EasyOCR"
        controller.capture_unavailable_reason.return_value = ""
        controller.resolve_ocr_language_for_backend.return_value = "en"
        window.refresh_ocr_engines()
        window.refresh_ocr_compatibility_state()
        assert window.cb_ocr.count() == 1
        assert window.cb_ocr.currentText() == "EasyOCR"
        assert window.btn_capture.isEnabled()
        assert window.btn_snip.isEnabled()
        assert window.cb_source.itemText(0) == "English"

        assert window.findChild(QLabel, "ocr_setup_hint") is None
        assert window.btn_ocr_setup.accessibleName() == "Set up OCR"
        assert window.btn_ocr_setup.width() == 32
        window.show()
        app.processEvents()
        for width in (950, 700):
            window.resize(width, 600)
            app.processEvents()
            viewport = window._workspace_page.viewport()
            for control in (window.btn_clear, window.cb_engine, window.cb_target, window.btn_language_help):
                right = control.mapTo(viewport, QPoint(control.width(), 0)).x()
                assert right <= viewport.width(), f"Control is clipped at window width {width}"
    finally:
        window._is_quitting = True
        window.close()
        window.deleteLater()
        app.processEvents()
