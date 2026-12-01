"""Google-Lens-style anchored overlay rendering translated text over a captured area."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import TYPE_CHECKING

from PIL import Image
from PyQt6.QtCore import QEvent, QObject, QPoint, QRect, QSize, Qt, QTimer
from PyQt6.QtGui import (
    QCloseEvent,
    QColor,
    QContextMenuEvent,
    QCursor,
    QEnterEvent,
    QFont,
    QFontMetrics,
    QImage,
    QKeyEvent,
    QMouseEvent,
    QMoveEvent,
    QPainter,
    QPen,
    QPixmap,
    QScreen,
)
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import PushButton, ToolButton, isDarkTheme

from screen_translate.core.ocr.base import OCRTextBlock
from screen_translate.ui.widgets.icons import load_qta_icon

if TYPE_CHECKING:
    from screen_translate.ui.controller import AppController

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class TranslatedBlock:
    """An OCR block paired with its translated text and sampled colors."""

    block: OCRTextBlock
    translated_text: str
    bg_rgb: tuple[int, int, int]
    fg_rgb: tuple[int, int, int]


def sample_region_colors(image: Image.Image, block: OCRTextBlock) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    """Sample dominant border background RGB around *block* and choose contrasting text RGB."""
    import numpy as np

    rgb = image.convert("RGB")
    arr = np.asarray(rgb)
    img_h, img_w = arr.shape[:2]

    x1 = max(0, block.x)
    y1 = max(0, block.y)
    x2 = min(img_w, block.x + max(1, block.width))
    y2 = min(img_h, block.y + max(1, block.height))

    pad = 3
    ox1 = max(0, x1 - pad)
    oy1 = max(0, y1 - pad)
    ox2 = min(img_w, x2 + pad)
    oy2 = min(img_h, y2 + pad)

    samples: list[np.ndarray] = []
    if oy1 < y1:
        samples.append(arr[oy1:y1, ox1:ox2].reshape(-1, 3))
    if y2 < oy2:
        samples.append(arr[y2:oy2, ox1:ox2].reshape(-1, 3))
    if ox1 < x1:
        samples.append(arr[y1:y2, ox1:x1].reshape(-1, 3))
    if x2 < ox2:
        samples.append(arr[y1:y2, x2:ox2].reshape(-1, 3))

    if samples:
        border = np.concatenate(samples, axis=0)
    else:
        border = arr[y1:y2, x1:x2].reshape(-1, 3)

    if border.size == 0:
        bg_rgb = (24, 24, 24)
    else:
        med = np.median(border, axis=0)
        bg_rgb = (int(med[0]), int(med[1]), int(med[2]))

    luminance = 0.299 * bg_rgb[0] + 0.587 * bg_rgb[1] + 0.114 * bg_rgb[2]
    fg_rgb = (20, 20, 20) if luminance > 140 else (246, 246, 246)
    return bg_rgb, fg_rgb


def pil_to_qpixmap(image: Image.Image) -> QPixmap:
    """Convert a Pillow Image into a QPixmap safely."""
    rgb = image.convert("RGB")
    raw = rgb.tobytes("raw", "RGB")
    qimg = QImage(raw, rgb.width, rgb.height, rgb.width * 3, QImage.Format.Format_RGB888)
    return QPixmap.fromImage(qimg.copy())


def _fit_font_size(text: str, rect: QRect, family: str) -> QFont:
    """Choose the largest readable font pixel size fitting inside *rect*."""
    max_px = max(10, min(42, int(rect.height() * 0.72)))
    min_px = 9
    flags = int(Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    for size in range(max_px, min_px - 1, -1):
        font = QFont(family)
        font.setPixelSize(size)
        metrics = QFontMetrics(font)
        bounds = metrics.boundingRect(QRect(0, 0, max(12, rect.width()), max(12, rect.height() * 2)), flags, text)
        if bounds.width() <= rect.width() + 2 and bounds.height() <= rect.height() + 2:
            return font
    font = QFont(family)
    font.setPixelSize(min_px)
    return font


def render_lens_pixmap(
    source_image: Image.Image,
    blocks: list[TranslatedBlock],
    *,
    font_family: str = "",
) -> QPixmap:
    """Render original image with translated text blocks painted over detected text regions."""
    pixmap = pil_to_qpixmap(source_image)
    if pixmap.isNull() or not blocks:
        return pixmap

    family = font_family or QFont().family()
    painter = QPainter(pixmap)
    painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
    flags = int(Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

    for item in blocks:
        blk = item.block
        text = item.translated_text.strip()
        if not text:
            continue
        rect = QRect(
            max(0, blk.x - 2),
            max(0, blk.y - 2),
            min(pixmap.width() - max(0, blk.x - 2), blk.width + 4),
            min(pixmap.height() - max(0, blk.y - 2), blk.height + 4),
        )
        font = _fit_font_size(text, rect.adjusted(3, 2, -3, -2), family)
        painter.setFont(font)
        metrics = QFontMetrics(font)
        needed = metrics.boundingRect(QRect(0, 0, max(20, rect.width() - 6), 2000), flags, text)
        draw_rect = QRect(rect)
        if needed.height() + 4 > draw_rect.height():
            draw_rect.setHeight(min(pixmap.height() - draw_rect.y(), needed.height() + 6))

        bg = QColor(*item.bg_rgb, 240)
        border = QColor(*item.fg_rgb, 45)
        painter.setBrush(bg)
        painter.setPen(QPen(border, 1))
        painter.drawRoundedRect(draw_rect, 4, 4)

        painter.setPen(QColor(*item.fg_rgb))
        painter.drawText(draw_rect.adjusted(3, 2, -3, -2), flags, text)

    painter.end()
    return pixmap


class _LensImageLabel(QLabel):
    """Image canvas that remains borderless at rest and paints a crisp frame on hover."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._hovered = False

    def set_hovered(self, hovered: bool) -> None:
        if self._hovered != hovered:
            self._hovered = hovered
            self.update()

    def paintEvent(self, event: object) -> None:
        super().paintEvent(event)  # type: ignore[arg-type]
        if self._hovered and self.width() > 2 and self.height() > 2:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            painter.setPen(QPen(QColor(45, 226, 255, 220), 2))
            painter.drawRect(self.rect().adjusted(1, 1, -1, -1))
            painter.end()


class LensOverlayWindow(QWidget):
    """Floating frameless overlay displaying translated text directly over a captured region."""

    def __init__(
        self,
        controller: AppController,
        source_image: Image.Image,
        blocks: list[TranslatedBlock],
        anchor_rect: QRect | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(
            parent,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool,
        )
        self.controller = controller
        self._source_image = source_image.convert("RGB")
        self._blocks = list(blocks)
        self._anchor_rect = QRect(anchor_rect) if anchor_rect is not None else None
        self._show_original = False
        self._hovered = False
        self._drag_pos: QPoint | None = None
        self._is_wayland = os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland"

        self.setObjectName("LensOverlayWindow")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setMouseTracking(True)

        self._original_pixmap = pil_to_qpixmap(self._source_image)
        self._translated_pixmap = render_lens_pixmap(self._source_image, self._blocks)
        self._display_size = self._resolve_display_size()

        self._leave_timer = QTimer(self)
        self._leave_timer.setSingleShot(True)
        self._leave_timer.setInterval(150)
        self._leave_timer.timeout.connect(self._check_hover_leave)

        self._build_ui()
        self._refresh_canvas()
        self._position_overlay()

    def _resolve_display_size(self) -> QSize:
        if self._anchor_rect is not None and self._anchor_rect.width() > 0 and self._anchor_rect.height() > 0:
            pw = self._original_pixmap.width()
            ph = self._original_pixmap.height()
            if pw > self._anchor_rect.width():
                rx = pw / self._anchor_rect.width()
                ry = ph / self._anchor_rect.height()
                if abs(rx - ry) < 0.05:
                    self._original_pixmap.setDevicePixelRatio(rx)
                    self._translated_pixmap.setDevicePixelRatio(rx)
                    return self._anchor_rect.size()
        return self._original_pixmap.size()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._image_label = _LensImageLabel(self)
        self._image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._image_label.setMouseTracking(True)
        self._image_label.setCursor(Qt.CursorShape.OpenHandCursor)
        self._image_label.mousePressEvent = self._drag_press  # type: ignore[assignment]
        self._image_label.mouseMoveEvent = self._drag_move  # type: ignore[assignment]
        self._image_label.mouseReleaseEvent = self._drag_release  # type: ignore[assignment]
        layout.addWidget(self._image_label)

        toolbar_flags = (
            Qt.WindowType.Widget
            if self._is_wayland
            else (
                Qt.WindowType.Tool
                | Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.WindowStaysOnTopHint
            )
        )
        toolbar = QFrame(self, toolbar_flags)
        toolbar.setObjectName("LensOverlayToolbar")
        toolbar.setMouseTracking(True)
        if isDarkTheme():
            toolbar.setStyleSheet(
                """
                QFrame#LensOverlayToolbar {
                    background-color: rgba(30, 30, 34, 238);
                    border: 1px solid rgba(255, 255, 255, 52);
                    border-radius: 8px;
                }
                """
            )
        else:
            toolbar.setStyleSheet(
                """
                QFrame#LensOverlayToolbar {
                    background-color: rgba(248, 248, 250, 242);
                    border: 1px solid rgba(0, 0, 0, 36);
                    border-radius: 8px;
                }
                """
            )
        toolbar.installEventFilter(self)
        self._toolbar = toolbar

        bar_layout = QHBoxLayout(toolbar)
        bar_layout.setContentsMargins(6, 4, 6, 4)
        bar_layout.setSpacing(6)

        self._btn_toggle = PushButton("Show original", toolbar)
        self._btn_toggle.setCheckable(True)
        self._btn_toggle.toggled.connect(self._on_toggle_original)

        self._btn_copy = PushButton("Copy text", toolbar)
        self._btn_copy.clicked.connect(self._copy_all_text)

        self._btn_save = PushButton("Save image…", toolbar)
        self._btn_save.clicked.connect(self._save_image)

        self._btn_open_main = PushButton("Main window", toolbar)
        self._btn_open_main.clicked.connect(self._send_to_main_window)

        self._btn_close = ToolButton(load_qta_icon("mdi6.close"), toolbar)
        self._btn_close.setToolTip("Close overlay (Esc)")
        self._btn_close.clicked.connect(self.close)

        bar_layout.addWidget(self._btn_toggle)
        bar_layout.addWidget(self._btn_copy)
        bar_layout.addWidget(self._btn_save)
        bar_layout.addWidget(self._btn_open_main)
        bar_layout.addStretch(1)
        bar_layout.addWidget(self._btn_close)
        toolbar.adjustSize()
        toolbar.hide()

    def _refresh_canvas(self) -> None:
        pixmap = self._original_pixmap if self._show_original else self._translated_pixmap
        self._image_label.setPixmap(pixmap)
        self._image_label.setFixedSize(self._display_size)
        self.setFixedSize(self._display_size)

    def _target_screen(self) -> QScreen | None:
        return (
            (QApplication.screenAt(self._anchor_rect.center()) if self._anchor_rect is not None else None)
            or QApplication.screenAt(self.frameGeometry().center())
            or QApplication.primaryScreen()
        )

    def _position_overlay(self) -> None:
        screen = self._target_screen()
        if screen is None:
            return
        if self._is_wayland or self._anchor_rect is None:
            avail = screen.availableGeometry()
            self.move(
                avail.center().x() - self.width() // 2,
                avail.center().y() - self.height() // 2,
            )
            return

        screen_geo = screen.geometry()
        max_x = max(screen_geo.left(), screen_geo.right() - self.width() + 1)
        max_y = max(screen_geo.top(), screen_geo.bottom() - self.height() + 1)
        clamped_x = max(screen_geo.left(), min(max_x, self._anchor_rect.x()))
        clamped_y = max(screen_geo.top(), min(max_y, self._anchor_rect.y()))
        self.move(clamped_x, clamped_y)

    def _position_toolbar(self) -> None:
        self._toolbar.adjustSize()
        if self._is_wayland:
            self._toolbar.move(6, 6)
            self._toolbar.raise_()
            return
        screen = self._target_screen()
        tb_w = self._toolbar.width()
        tb_h = self._toolbar.height()
        gap = 4
        if screen is None:
            self._toolbar.move(self.x(), max(0, self.y() - tb_h - gap))
            return
        screen_geo = screen.geometry()
        tx = max(screen_geo.left(), min(max(screen_geo.left(), screen_geo.right() - tb_w + 1), self.x()))
        if self.y() - tb_h - gap >= screen_geo.top():
            ty = self.y() - tb_h - gap
        elif self.y() + self.height() + gap + tb_h <= screen_geo.bottom() + 1:
            ty = self.y() + self.height() + gap
        else:
            ty = max(screen_geo.top(), self.y() + 6)
        self._toolbar.move(tx, ty)

    def _set_hovered(self, hovered: bool) -> None:
        self._hovered = hovered
        self._image_label.set_hovered(hovered)
        if hovered:
            self._position_toolbar()
            self._toolbar.show()
            self._toolbar.raise_()
        else:
            self._toolbar.hide()

    def _check_hover_leave(self) -> None:
        if self._drag_pos is not None:
            return
        cursor = QCursor.pos()
        over_self = self.underMouse() or self.frameGeometry().contains(cursor)
        over_bar = self._toolbar.isVisible() and (
            self._toolbar.underMouse() or self._toolbar.frameGeometry().contains(cursor)
        )
        if not over_self and not over_bar:
            self._set_hovered(False)

    def eventFilter(self, watched: QObject | None, event: QEvent | None) -> bool:
        if watched is self._toolbar and event is not None:
            if event.type() == QEvent.Type.Enter:
                self._leave_timer.stop()
                self._set_hovered(True)
            elif event.type() == QEvent.Type.Leave:
                self._leave_timer.start()
        return super().eventFilter(watched, event)

    def enterEvent(self, event: QEnterEvent | None) -> None:
        self._leave_timer.stop()
        self._set_hovered(True)
        super().enterEvent(event)

    def leaveEvent(self, event: QEvent | None) -> None:
        self._leave_timer.start()
        super().leaveEvent(event)

    def moveEvent(self, event: QMoveEvent | None) -> None:
        super().moveEvent(event)
        if hasattr(self, "_toolbar") and self._toolbar.isVisible():
            self._position_toolbar()

    def closeEvent(self, event: QCloseEvent | None) -> None:
        self._leave_timer.stop()
        if hasattr(self, "_toolbar"):
            self._toolbar.hide()
            self._toolbar.close()
        super().closeEvent(event)

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:  # type: ignore[override]
        menu = QMenu(self)
        menu.addAction(
            "Show translated" if self._show_original else "Show original",
            self._btn_toggle.toggle,
        )
        menu.addAction("Copy text", self._copy_all_text)
        menu.addAction("Save image…", self._save_image)
        menu.addAction("Main window", self._send_to_main_window)
        menu.addSeparator()
        menu.addAction("Close", self.close)
        menu.exec(event.globalPos())

    def _on_toggle_original(self, checked: bool) -> None:
        self._show_original = checked
        self._btn_toggle.setText("Show translated" if checked else "Show original")
        self._refresh_canvas()

    def translated_text(self) -> str:
        return "\n".join(b.translated_text for b in self._blocks if b.translated_text.strip()).strip()

    def original_text(self) -> str:
        return "\n".join(b.block.text for b in self._blocks if b.block.text.strip()).strip()

    def _copy_all_text(self) -> None:
        text = self.translated_text()
        if text:
            clipboard = QApplication.clipboard()
            if clipboard is not None:
                clipboard.setText(text)

    def _save_image(self) -> None:
        pixmap = self._original_pixmap if self._show_original else self._translated_pixmap
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Save Translated Image",
            "translated_capture.png",
            "PNG Image (*.png);;JPEG Image (*.jpg *.jpeg)",
        )
        if path:
            pixmap.save(path)

    def _send_to_main_window(self) -> None:
        if self.controller.main_window is not None:
            mw = self.controller.main_window
            if self.original_text():
                mw.tb_query.setPlainText(self.original_text())
            if self.translated_text():
                mw.tb_result.setPlainText(self.translated_text())
            mw.show_and_raise()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # type: ignore[override]
        if event.key() == Qt.Key.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(event)

    def _drag_press(self, event: QMouseEvent | None) -> None:
        if event is not None and event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self._image_label.setCursor(Qt.CursorShape.ClosedHandCursor)

    def _drag_move(self, event: QMouseEvent | None) -> None:
        if event is not None and self._drag_pos and event.buttons() == Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)

    def _drag_release(self, event: QMouseEvent | None) -> None:
        self._drag_pos = None
        self._image_label.setCursor(Qt.CursorShape.OpenHandCursor)
        self._leave_timer.start()
