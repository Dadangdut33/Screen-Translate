"""Persist normal dimensions independently of maximized and full-screen state."""

from __future__ import annotations

from PyQt6.QtCore import QSize, Qt
from PyQt6.QtWidgets import QApplication, QWidget

from screen_translate.config.settings import SettingsManager


def fit_window(window: QWidget, requested: QSize) -> None:
    screen = window.screen() or QApplication.primaryScreen()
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


def save_window(
    window: QWidget,
    settings: SettingsManager,
    prefix: str,
    *,
    normal_size: QSize | None = None,
    state_override: str | None = None,
) -> None:
    if window.isMinimized() or not window.isVisible():
        return
    state = (
        state_override
        if state_override is not None
        else ("fullscreen" if window.isFullScreen() else "maximized" if window.isMaximized() else "normal")
    )
    if settings.get(f"{prefix}_state", "normal") != state:
        settings.set(f"{prefix}_state", state)
    if state == "normal":
        normal = window.geometry().size()
    elif normal_size is not None and normal_size.isValid() and normal_size.width() > 0 and normal_size.height() > 0:
        normal = normal_size
    elif prefix == "reader_window":
        geom = window.normalGeometry()
        normal = geom.size() if geom.isValid() and not window.isFullScreen() else QSize()
    else:
        return
    if not normal.isValid() or normal.width() <= 0 or normal.height() <= 0:
        return
    size = f"{normal.width()}x{normal.height()}"
    if settings.get(f"{prefix}_size", "") != size:
        settings.set(f"{prefix}_size", size)
