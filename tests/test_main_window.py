"""Regression coverage for resize events during FluentWindow construction."""

from __future__ import annotations

import sys
from unittest.mock import Mock

import pytest

from PyQt6.QtCore import QCoreApplication, QSize
from PyQt6.QtGui import QResizeEvent
from qfluentwidgets import FluentWindow, Theme, setTheme

from screen_translate.ui.pages.main_window import MainWindow


@pytest.mark.parametrize("theme", [Theme.DARK, Theme.LIGHT])
@pytest.mark.parametrize("saved_size", ["", "1100,700"])
def test_resize_during_construction_preserves_settings(app, monkeypatch, theme, saved_size):
    setTheme(theme, save=False)
    values = {"main_window_size": saved_size}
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
        window.show()
        app.processEvents()
        settings.set.reset_mock()
        window.resize(1200, 800)
        app.processEvents()
        assert not errors
        settings.set.assert_called_with("main_window_size", "1200,800")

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
