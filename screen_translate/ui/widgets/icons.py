"""Utils for icons."""

from __future__ import annotations

from pathlib import Path

import qtawesome as qta
from PyQt6.QtGui import QIcon
from qfluentwidgets import isDarkTheme, themeColor


def load_colored_qta_icon(
    icon_name: str,
    color: str,
    *,
    disabled_color: str | None = None,
    fallback: str = "mdi6.application-outline",
) -> QIcon:
    """Create an icon with explicit normal/disabled colors (or load local image file)."""
    cleaned = str(icon_name or "").strip()
    if cleaned:
        path = Path(cleaned)
        if path.is_file():
            file_icon = QIcon(str(path))
            if not file_icon.isNull():
                return file_icon

    disabled = disabled_color or ("#6f6f6f" if isDarkTheme() else "#9a9a9a")
    target_name = cleaned or fallback
    try:
        normal_icon = qta.icon(target_name, color=color)
        disabled_icon = qta.icon(target_name, color=disabled)
    except Exception:
        normal_icon = qta.icon(fallback, color=color)
        disabled_icon = qta.icon(fallback, color=disabled)

    icon = QIcon()
    for size in (16, 18, 20, 24, 32):
        icon.addPixmap(normal_icon.pixmap(size, size), QIcon.Mode.Normal)
        icon.addPixmap(disabled_icon.pixmap(size, size), QIcon.Mode.Disabled)
    return icon


def load_qta_icon(icon_name: str, fallback: str = "mdi6.application-outline") -> QIcon:
    """Create a theme-aware icon with an explicit disabled-state color."""
    color = "#f4f4f4" if isDarkTheme() else "#1c1c1c"
    return load_colored_qta_icon(icon_name, color, fallback=fallback)


def load_primary_qta_icon(icon_name: str, fallback: str = "mdi6.application-outline") -> QIcon:
    """Create a high-contrast icon suited for Fluent PrimaryPushButton / PrimaryToolButton."""
    accent = themeColor()
    luminance = 0.299 * accent.red() + 0.587 * accent.green() + 0.114 * accent.blue()
    color = "#111111" if luminance >= 145 else "#ffffff"
    return load_colored_qta_icon(icon_name, color, fallback=fallback)

