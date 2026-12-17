"""Persist normal dimensions independently of maximized and full-screen state."""

from __future__ import annotations

from PyQt6.QtCore import QSize, Qt
from PyQt6.QtWidgets import QWidget

from screen_translate.config.settings import SettingsManager


def fit_window(window: QWidget, requested: QSize) -> None:
    screen = window.screen()
    if screen is None:
        window.resize(requested)
        return
    available = screen.availableGeometry()
    # Leave room for the native title bar, frame and a draggable edge.
    limit = available.size() - QSize(32, 64)
    window.resize(requested.boundedTo(limit.expandedTo(window.minimumSize())))
    if not available.contains(window.frameGeometry()):
        window.move(available.center() - window.rect().center())


def restore_state(window: QWidget, state: str) -> None:
    if state == "maximized":
        window.setWindowState(Qt.WindowState.WindowMaximized)
    elif state == "fullscreen":
        window.setWindowState(Qt.WindowState.WindowFullScreen)


def save_window(window: QWidget, settings: SettingsManager, prefix: str) -> None:
    if window.isMinimized() or not window.isVisible():
        return
    state = "fullscreen" if window.isFullScreen() else "maximized" if window.isMaximized() else "normal"
    if settings.get(f"{prefix}_state", "normal") != state:
        settings.set(f"{prefix}_state", state)
    if state == "normal" or prefix == "reader_window":
        # Reader windows persist only on close, which may happen while maximized.
        normal = window.normalGeometry() if state != "normal" else window.geometry()
        if not normal.isValid():
            return
        size = f"{normal.width()}x{normal.height()}"
        if settings.get(f"{prefix}_size", "") != size:
            settings.set(f"{prefix}_size", size)
