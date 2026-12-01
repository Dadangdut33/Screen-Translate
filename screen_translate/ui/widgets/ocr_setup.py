"""Platform-specific setup instructions and live setup console shared by OCR settings and onboarding."""

from __future__ import annotations

import sys
from datetime import datetime

from PyQt6.QtCore import QEvent
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import QApplication, QHBoxLayout, QPlainTextEdit, QVBoxLayout, QWidget
from qfluentwidgets import CaptionLabel, PushButton, ToolButton, isDarkTheme

from .icons import load_qta_icon


class OCRSetupConsole(QWidget):
    """Collapsible monospace terminal output panel showing live OCR setup progress."""

    def __init__(self, title: str = "Setup output", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("OCRSetupConsole")
        self._expanded = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(6)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(6)

        self.toggle_button = PushButton(f"Show {title.lower()}", self)
        self.toggle_button.setIcon(load_qta_icon("mdi6.console"))
        self.toggle_button.clicked.connect(self.toggle_expanded)
        header.addWidget(self.toggle_button)

        self._line_count_label = CaptionLabel("0 lines", self)
        header.addWidget(self._line_count_label)
        header.addStretch(1)

        self.copy_button = ToolButton(load_qta_icon("mdi6.content-copy"), self)
        self.copy_button.setFixedSize(28, 28)
        self.copy_button.setToolTip("Copy console output")
        self.copy_button.clicked.connect(self.copy_output)
        self.copy_button.hide()
        header.addWidget(self.copy_button)

        self.clear_button = ToolButton(load_qta_icon("mdi6.broom"), self)
        self.clear_button.setFixedSize(28, 28)
        self.clear_button.setToolTip("Clear console output")
        self.clear_button.clicked.connect(self.clear)
        self.clear_button.hide()
        header.addWidget(self.clear_button)
        layout.addLayout(header)

        self.output = QPlainTextEdit(self)
        self.output.setObjectName("OCRSetupConsoleOutput")
        self.output.setReadOnly(True)
        self.output.setMaximumBlockCount(400)
        self.output.setMinimumHeight(130)
        self.output.setMaximumHeight(200)
        font = QFont("Consolas" if sys.platform == "win32" else "Monospace")
        font.setStyleHint(QFont.StyleHint.Monospace)
        font.setPointSize(9)
        self.output.setFont(font)
        self.output.hide()
        layout.addWidget(self.output)

        self._title = title
        self._apply_theme()

    def _apply_theme(self) -> None:
        if isDarkTheme():
            bg, fg, border = "#121318", "#e2e6f0", "rgba(255, 255, 255, 32)"
        else:
            bg, fg, border = "#1c1f26", "#e6eaf2", "rgba(0, 0, 0, 42)"
        self.output.setStyleSheet(
            f"QPlainTextEdit#OCRSetupConsoleOutput {{ "
            f"background-color: {bg}; color: {fg}; "
            f"border: 1px solid {border}; border-radius: 8px; padding: 6px; }}"
        )

    def changeEvent(self, event: QEvent) -> None:  # type: ignore[override]
        super().changeEvent(event)
        if event.type() in (QEvent.Type.PaletteChange, QEvent.Type.StyleChange):
            if hasattr(self, "output"):
                self._apply_theme()

    def set_expanded(self, expanded: bool) -> None:
        self._expanded = bool(expanded)
        self.output.setVisible(self._expanded)
        self.copy_button.setVisible(self._expanded)
        self.clear_button.setVisible(self._expanded)
        self.toggle_button.setText(
            f"Hide {self._title.lower()}" if self._expanded else f"Show {self._title.lower()}"
        )

    def toggle_expanded(self) -> None:
        self.set_expanded(not self._expanded)

    def append_line(self, message: str, *, auto_expand: bool = True) -> None:
        """Append one timestamped line, auto-expanding and auto-scrolling to the bottom."""
        cleaned = str(message or "").strip()
        if not cleaned:
            return
        if auto_expand and not self._expanded:
            self.set_expanded(True)
        stamp = datetime.now().strftime("%H:%M:%S")
        for line in cleaned.splitlines():
            line_text = line.strip()
            if line_text:
                self.output.appendPlainText(f"[{stamp}] {line_text}")
        sb = self.output.verticalScrollBar()
        if sb is not None:
            sb.setValue(sb.maximum())
        count = self.output.blockCount() if self.output.toPlainText() else 0
        self._line_count_label.setText(f"{count} line{'s' if count != 1 else ''}")

    def copy_output(self) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self.output.toPlainText())

    def clear(self) -> None:
        self.output.clear()
        self._line_count_label.setText("0 lines")


def tesseract_setup_text() -> str:
    """Return manual setup instructions for the current desktop platform."""
    if sys.platform == "win32":
        install = (
            "Install Tesseract manually via winget:\n"
            "  winget install UB-Mannheim.TesseractOCR\n"
            "Or download the installer from:\n"
            "  https://github.com/UB-Mannheim/tesseract/wiki\n"
            "If it is not on PATH, browse to tesseract.exe below "
            "(usually C:\\Program Files\\Tesseract-OCR\\tesseract.exe)."
        )
    elif sys.platform == "darwin":
        install = (
            "Install Tesseract and language packs manually via Homebrew:\n"
            "  brew install tesseract tesseract-lang"
        )
    else:
        install = (
            "Install Tesseract and language packs manually using your package manager:\n"
            "• Debian / Ubuntu: sudo apt install tesseract-ocr tesseract-ocr-all\n"
            "• Fedora: sudo dnf install tesseract tesseract-langpack-eng\n"
            "• Arch: sudo pacman -S tesseract tesseract-data-eng"
        )
    return install + "\n\nRefresh OCR status after installing manually, or use Download language pack above for extra languages."
