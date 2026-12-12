"""Fluent Design 2 splash screen shown during application startup."""

from __future__ import annotations

from PyQt6.QtCore import QSize, Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import ProgressBar, isDarkTheme, themeColor

from screen_translate.ui.theme.utils import load_icon


class StartupSplashScreen(QWidget):
    """Frameless Fluent splash card with app identity, live status, and progress bar."""

    def __init__(
        self,
        app_name: str,
        version: str,
        *,
        dark: bool | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(
            parent,
            Qt.WindowType.SplashScreen
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint,
        )
        self._is_dark = isDarkTheme() if dark is None else bool(dark)
        self.setObjectName("StartupSplashScreen")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setFixedSize(464, 246)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 16, 16, 16)
        outer.setSpacing(0)

        self._card = QFrame(self)
        self._card.setObjectName("StartupSplashCard")
        outer.addWidget(self._card)

        shadow = QGraphicsDropShadowEffect(self._card)
        shadow.setBlurRadius(28)
        shadow.setOffset(0, 6)
        shadow.setColor(QColor(0, 0, 0, 125 if self._is_dark else 55))
        self._card.setGraphicsEffect(shadow)

        accent = QColor(themeColor())
        accent_hex = accent.name()
        pill_bg = (
            f"rgba({accent.red()}, {accent.green()}, {accent.blue()}, 44)"
            if self._is_dark
            else f"rgba({accent.red()}, {accent.green()}, {accent.blue()}, 26)"
        )
        pill_border = (
            f"rgba({accent.red()}, {accent.green()}, {accent.blue()}, 115)"
            if self._is_dark
            else f"rgba({accent.red()}, {accent.green()}, {accent.blue()}, 90)"
        )
        pill_fg = accent.lighter(130).name() if self._is_dark else accent.darker(115).name()

        if self._is_dark:
            card_bg = "#202023"
            card_border = "rgba(255, 255, 255, 0.09)"
            tile_bg = "#2a2a2f"
            tile_border = "rgba(255, 255, 255, 0.08)"
            title_fg = "#f4f4f6"
            subtitle_fg = "#a1a1aa"
            status_fg = "#c4c4cc"
            divider_bg = "rgba(255, 255, 255, 0.08)"
        else:
            card_bg = "#fbfbfc"
            card_border = "rgba(0, 0, 0, 0.09)"
            tile_bg = "#ffffff"
            tile_border = "rgba(0, 0, 0, 0.08)"
            title_fg = "#18181b"
            subtitle_fg = "#52525b"
            status_fg = "#52525b"
            divider_bg = "rgba(0, 0, 0, 0.08)"

        self._card.setStyleSheet(
            f"""
            QFrame#StartupSplashCard {{
                background-color: {card_bg};
                border: 1px solid {card_border};
                border-radius: 14px;
            }}
            QFrame#StartupSplashIconTile {{
                background-color: {tile_bg};
                border: 1px solid {tile_border};
                border-radius: 14px;
            }}
            QFrame#StartupSplashDivider {{
                background-color: {divider_bg};
                border: none;
            }}
            """
        )

        card_layout = QVBoxLayout(self._card)
        card_layout.setContentsMargins(24, 22, 24, 20)
        card_layout.setSpacing(14)

        # Header row: icon badge + app title + version pill + tagline
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(16)

        icon_tile = QFrame(self._card)
        icon_tile.setObjectName("StartupSplashIconTile")
        icon_tile.setFixedSize(72, 72)
        tile_layout = QVBoxLayout(icon_tile)
        tile_layout.setContentsMargins(0, 0, 0, 0)
        tile_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        icon_label = QLabel(icon_tile)
        icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon_label.setStyleSheet("background: transparent; border: none;")
        icon = load_icon()
        if not icon.isNull():
            icon_label.setPixmap(icon.pixmap(QSize(52, 52)))
        tile_layout.addWidget(icon_label)
        header.addWidget(icon_tile, 0, Qt.AlignmentFlag.AlignVCenter)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(4)

        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(8)

        self._title_label = QLabel(app_name, self._card)
        self._title_label.setStyleSheet(
            f"color: {title_fg}; font-size: 20px; font-weight: 600; background: transparent;"
        )
        title_row.addWidget(self._title_label)

        cleaned_ver = str(version or "").strip().lstrip("vV")
        self._version_pill = QLabel(f"v{cleaned_ver}" if cleaned_ver else "", self._card)
        self._version_pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._version_pill.setStyleSheet(
            f"""
            color: {pill_fg};
            background-color: {pill_bg};
            border: 1px solid {pill_border};
            border-radius: 6px;
            padding: 2px 8px;
            font-size: 11px;
            font-weight: 600;
            """
        )
        self._version_pill.setVisible(bool(cleaned_ver))
        title_row.addWidget(self._version_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        title_row.addStretch(1)
        text_col.addLayout(title_row)

        self._subtitle_label = QLabel("Desktop Screen OCR & Translation", self._card)
        self._subtitle_label.setStyleSheet(
            f"color: {subtitle_fg}; font-size: 12px; background: transparent;"
        )
        text_col.addWidget(self._subtitle_label)

        header.addLayout(text_col, 1)
        card_layout.addLayout(header)

        divider = QFrame(self._card)
        divider.setObjectName("StartupSplashDivider")
        divider.setFixedHeight(1)
        card_layout.addWidget(divider)

        # Progress section
        footer = QVBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(8)

        status_row = QHBoxLayout()
        status_row.setContentsMargins(0, 0, 0, 0)
        status_row.setSpacing(8)

        self._status_label = QLabel("Starting…", self._card)
        self._status_label.setStyleSheet(
            f"color: {status_fg}; font-size: 12px; background: transparent;"
        )
        status_row.addWidget(self._status_label, 1)

        self._percent_label = QLabel("0%", self._card)
        self._percent_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._percent_label.setStyleSheet(
            f"color: {subtitle_fg}; font-size: 11px; font-weight: 600; background: transparent;"
        )
        status_row.addWidget(self._percent_label, 0)
        footer.addLayout(status_row)

        self._progress = ProgressBar(self._card, useAni=False)
        self._progress.setObjectName("StartupSplashProgress")
        self._progress.setFixedHeight(5)
        self._progress.setRange(0, 100)
        self._progress.setValue(0)
        self._progress.setCustomBarColor(accent_hex, accent_hex)
        footer.addWidget(self._progress)

        card_layout.addLayout(footer)

    def set_status(self, message: str, progress: int | None = None) -> None:
        """Update the startup status message and optional progress percentage (0-100)."""
        if message:
            self._status_label.setText(message)
        if progress is not None:
            clamped = max(0, min(100, int(progress)))
            self._progress.setValue(clamped)
            self._progress.setVal(clamped)
            self._percent_label.setText(f"{clamped}%")
            self._progress.repaint()

    def center_on_screen(self, app: QApplication) -> None:
        """Center the splash card on the primary screen's available geometry."""
        screen = app.primaryScreen()
        if screen is None:
            return
        geometry = screen.availableGeometry()
        self.move(
            geometry.center().x() - self.width() // 2,
            geometry.center().y() - self.height() // 2,
        )

    def finish(self, main_window: QWidget | None = None) -> None:
        """Complete splash progress and close once the main window is ready."""
        self.set_status("Ready", 100)
        self.repaint()
        if main_window is not None:
            main_window.raise_()
        self.close()
