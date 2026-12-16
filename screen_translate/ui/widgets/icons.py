"""Theme-aware QtAwesome and local file icon utilities."""

from __future__ import annotations

from collections import OrderedDict
from pathlib import Path
from typing import Any, Literal

import qtawesome as qta
from PyQt6.QtCore import QRect, QSize
from PyQt6.QtGui import QIcon, QIconEngine, QPainter, QPixmap
from qfluentwidgets import isDarkTheme, qconfig, themeColor

_IconColorMode = Literal["auto", "primary", "fixed"]
_MAX_CACHE_ENTRIES = 512
_PIXMAP_CACHE: OrderedDict[tuple[str, str, int, int], QPixmap] = OrderedDict()


def _resolve_icon_color(
    mode: _IconColorMode,
    icon_mode: QIcon.Mode,
    *,
    fixed_color: str | None,
    disabled_color: str | None,
) -> str:
    if icon_mode == QIcon.Mode.Disabled:
        return disabled_color or ("#6f6f6f" if isDarkTheme() else "#9a9a9a")
    if mode == "primary":
        accent = themeColor()
        luminance = 0.299 * accent.red() + 0.587 * accent.green() + 0.114 * accent.blue()
        return "#111111" if luminance >= 145 else "#ffffff"
    if mode == "fixed" and fixed_color:
        return fixed_color
    return "#f4f4f4" if isDarkTheme() else "#1c1c1c"


def _render_qta_pixmap(name: str, fallback: str, color: str, size: QSize) -> QPixmap:
    w = max(1, size.width())
    h = max(1, size.height())
    key = (name, color, w, h)
    cached = _PIXMAP_CACHE.get(key)
    if cached is not None:
        _PIXMAP_CACHE.move_to_end(key)
        return cached

    try:
        pm = qta.icon(name, color=color).pixmap(w, h)
    except Exception:
        pm = qta.icon(fallback, color=color).pixmap(w, h)

    if len(_PIXMAP_CACHE) >= _MAX_CACHE_ENTRIES:
        _PIXMAP_CACHE.popitem(last=False)
    _PIXMAP_CACHE[key] = pm
    return pm


class _ThemeAwareQtaIconEngine(QIconEngine):
    """QIconEngine that resolves dark/light & accent colors dynamically at paint time."""

    def __init__(
        self,
        icon_name: str,
        *,
        color_mode: _IconColorMode = "auto",
        fixed_color: str | None = None,
        disabled_color: str | None = None,
        fallback: str = "mdi6.application-outline",
    ) -> None:
        super().__init__()
        self._icon_name = icon_name
        self._color_mode = color_mode
        self._fixed_color = fixed_color
        self._disabled_color = disabled_color
        self._fallback = fallback

    def actualSize(self, size: QSize, mode: QIcon.Mode, state: QIcon.State) -> QSize:  # type: ignore[override]
        return size

    def pixmap(self, size: QSize, mode: QIcon.Mode, state: QIcon.State) -> QPixmap:  # type: ignore[override]
        if size.isEmpty():
            return QPixmap()
        color = _resolve_icon_color(
            self._color_mode,
            mode,
            fixed_color=self._fixed_color,
            disabled_color=self._disabled_color,
        )
        return _render_qta_pixmap(self._icon_name, self._fallback, color, size)

    def paint(self, painter: QPainter | None, rect: QRect, mode: QIcon.Mode, state: QIcon.State) -> None:  # type: ignore[override]
        if painter is None or rect.isEmpty():
            return
        pm = self.pixmap(rect.size(), mode, state)
        if not pm.isNull():
            painter.drawPixmap(rect, pm)

    def clone(self) -> QIconEngine:  # type: ignore[override]
        return _ThemeAwareQtaIconEngine(
            self._icon_name,
            color_mode=self._color_mode,
            fixed_color=self._fixed_color,
            disabled_color=self._disabled_color,
            fallback=self._fallback,
        )


def _file_icon_if_exists(icon_name: str) -> QIcon | None:
    cleaned = str(icon_name or "").strip()
    if not cleaned:
        return None
    path = Path(cleaned)
    if path.is_file():
        file_icon = QIcon(str(path))
        if not file_icon.isNull():
            return file_icon
    return None


def load_colored_qta_icon(
    icon_name: str,
    color: str,
    *,
    disabled_color: str | None = None,
    fallback: str = "mdi6.application-outline",
) -> QIcon:
    """Create an icon with explicit normal/theme-aware disabled colors (or load local image file)."""
    file_icon = _file_icon_if_exists(icon_name)
    if file_icon is not None:
        return file_icon
    target = str(icon_name or "").strip() or fallback
    return QIcon(
        _ThemeAwareQtaIconEngine(
            target,
            color_mode="fixed",
            fixed_color=color,
            disabled_color=disabled_color,
            fallback=fallback,
        )
    )


def load_qta_icon(icon_name: str, fallback: str = "mdi6.application-outline") -> QIcon:
    """Create a theme-aware icon that adapts automatically on Dark/Light switches."""
    file_icon = _file_icon_if_exists(icon_name)
    if file_icon is not None:
        return file_icon
    target = str(icon_name or "").strip() or fallback
    return QIcon(
        _ThemeAwareQtaIconEngine(
            target,
            color_mode="auto",
            fallback=fallback,
        )
    )


def load_primary_qta_icon(icon_name: str, fallback: str = "mdi6.application-outline") -> QIcon:
    """Create a high-contrast icon suited for Fluent PrimaryPushButton / PrimaryToolButton."""
    file_icon = _file_icon_if_exists(icon_name)
    if file_icon is not None:
        return file_icon
    target = str(icon_name or "").strip() or fallback
    return QIcon(
        _ThemeAwareQtaIconEngine(
            target,
            color_mode="primary",
            fallback=fallback,
        )
    )


def bind_toggle_qta_icon(
    button: Any,
    icon_name: str,
    *,
    checked_icon_name: str | None = None,
    fallback: str = "mdi6.application-outline",
) -> None:
    """Bind checked/unchecked icons on ToggleToolButton/TogglePushButton for high contrast."""
    unchecked = load_qta_icon(icon_name, fallback=fallback)
    checked = load_primary_qta_icon(checked_icon_name or icon_name, fallback=fallback)

    def _sync(*_args: object) -> None:
        try:
            button.setIcon(checked if button.isChecked() else unchecked)
        except RuntimeError:
            pass

    def _cleanup(*_args: object) -> None:
        try:
            qconfig.themeChanged.disconnect(_sync)
        except (RuntimeError, TypeError):
            pass

    button.toggled.connect(_sync)
    qconfig.themeChanged.connect(_sync)
    button.destroyed.connect(_cleanup)
    _sync()
