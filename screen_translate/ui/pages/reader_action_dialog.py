"""Shared document preview, grouped settings and action bar for Reader operations."""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QRectF, QSize, Qt
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPixmap
from PyQt6.QtWidgets import QDialog, QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget
from qfluentwidgets import (
    CaptionLabel,
    PrimaryPushButton,
    PushButton,
    SimpleCardWidget,
    SmoothScrollArea,
    StrongBodyLabel,
    SubtitleLabel,
    isDarkTheme,
    themeColor,
)

from screen_translate.core.reader import ReaderBook
from screen_translate.ui.theme.style_sheet import StyleSheet
from screen_translate.ui.theme.utils import load_icon
from screen_translate.ui.widgets.icons import load_colored_qta_icon, load_primary_qta_icon


def accent_icon(name: str, parent: QWidget, size: int = 18) -> QLabel:
    label = QLabel(parent)
    label.setFixedSize(size, size)
    label.setPixmap(load_colored_qta_icon(name, themeColor().name()).pixmap(size, size))
    return label


def section_heading(title: str, icon: str, parent: QWidget) -> QHBoxLayout:
    row = QHBoxLayout()
    row.setSpacing(8)
    row.addWidget(accent_icon(icon, parent))
    row.addWidget(StrongBodyLabel(title, parent))
    row.addStretch()
    return row


def book_art(book: ReaderBook, size: QSize) -> QPixmap:
    """Fit the entire cover into the preview. Use a book spine and format icon if absent."""
    image = QPixmap(book.cover_path) if book.cover_path and Path(book.cover_path).is_file() else QPixmap()
    if not image.isNull():
        image = image.scaled(size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        size = image.size()
    result = QPixmap(size)
    result.fill(Qt.GlobalColor.transparent)
    painter = QPainter(result)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    clip = QPainterPath()
    clip.addRoundedRect(QRectF(result.rect()), 5, 5)
    painter.setClipPath(clip)
    if image.isNull():
        accent = themeColor()
        tint = QColor(accent)
        tint.setAlpha(28 if isDarkTheme() else 24)
        painter.fillRect(result.rect(), tint)
        painter.fillRect(0, 0, 5, size.height(), accent)
        painter.fillRect(7, 0, 1, size.height(), tint)
        icon = "mdi6.file-pdf-box" if book.format == "pdf" else "mdi6.book-open-page-variant-outline"
        side = size.width() // 2
        symbol = load_colored_qta_icon(icon, accent.name()).pixmap(side, side)
        painter.drawPixmap((size.width() - side) // 2, (size.height() - side) // 2, symbol)
    else:
        painter.drawPixmap(0, 0, image)
    painter.end()
    return result


class ReaderActionDialog(QDialog):
    def __init__(self, title: str, description: str, action: str, icon: str, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setWindowIcon(load_icon())
        StyleSheet.AUXILIARY_WINDOW.apply(self)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        header = QVBoxLayout()
        header.setContentsMargins(24, 18, 24, 14)
        header.setSpacing(4)
        header.addWidget(SubtitleLabel(title, self))
        self.description = CaptionLabel(description, self)
        self.description.setWordWrap(True)
        header.addWidget(self.description)
        outer.addLayout(header)

        scroll = SmoothScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.enableTransparentBackground()
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        host = QWidget(scroll)
        host.setObjectName("readerActionBody")
        host.setStyleSheet("#readerActionBody { background: transparent; }")
        body = QHBoxLayout(host)
        body.setContentsMargins(24, 2, 24, 18)
        body.setSpacing(16)
        scroll.setWidget(host)
        outer.addWidget(scroll, 1)

        self.preview_card = preview = SimpleCardWidget(host)
        preview.setFixedWidth(218)
        self.sidebar = QVBoxLayout(preview)
        self.sidebar.setContentsMargins(12, 16, 12, 16)
        self.sidebar.setSpacing(10)
        self.cover = QLabel(preview)
        self.cover.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.sidebar.addWidget(self.cover)
        self.book_name = StrongBodyLabel("", preview)
        self.book_name.setTextFormat(Qt.TextFormat.PlainText)
        self.book_name.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.book_name.setWordWrap(True)
        self.sidebar.addWidget(self.book_name)
        self.summary = CaptionLabel("", preview)
        self.summary.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.sidebar.addWidget(self.summary)
        body.addWidget(preview)
        self.content = QVBoxLayout()
        self.content.setSpacing(12)
        body.addLayout(self.content, 1)

        footer = QFrame(self)
        footer.setObjectName("readerActionFooter")
        tint = "rgba(0,0,0,30)" if isDarkTheme() else "rgba(0,0,0,8)"
        footer.setStyleSheet(f"#readerActionFooter {{background: {tint}; border-top: 1px solid rgba(128,128,128,45);}}")
        self.actions = buttons = QHBoxLayout(footer)
        buttons.setContentsMargins(24, 14, 24, 14)
        buttons.setSpacing(10)
        self.note = CaptionLabel("", footer)
        self.note.setWordWrap(True)
        buttons.addWidget(self.note, 1)
        cancel = PushButton("Cancel", footer)
        cancel.setMinimumWidth(94)
        cancel.setAutoDefault(False)
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        self.submit = PrimaryPushButton(load_primary_qta_icon(icon), action, footer)
        self.submit.setMinimumWidth(132)
        self.submit.clicked.connect(self.accept)
        buttons.addWidget(self.submit)
        outer.addWidget(footer)

        screen = self.screen()
        target = QSize(816, 650)
        if screen is not None:
            target = target.boundedTo(screen.availableGeometry().size() - QSize(32, 64))
        self.resize(target)

    def preview_book(self, book: ReaderBook, *, compact: bool = False) -> None:
        self.cover.setPixmap(book_art(book, QSize(92, 124) if compact else QSize(158, 214)))
        self.cover.setAccessibleName(f"Cover of {book.display_title}")
        self.set_preview_title(book.display_title)
        unit = "pages" if book.format == "pdf" else "chapters"
        self.summary.setText(f"{book.format.upper()}  ·  {book.total_units} {unit}")

    def set_preview_title(self, name: str) -> None:
        self.book_name.setText(name if len(name) <= 55 else name[:52] + "…")
        self.book_name.setToolTip(name)
