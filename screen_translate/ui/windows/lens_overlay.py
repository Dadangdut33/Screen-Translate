"""Google-Lens-style anchored overlay rendering translated text over a captured area."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from PIL import Image
from PyQt6.QtCore import QEvent, QObject, QPoint, QRect, QRectF, QSize, Qt, QTimer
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

from screen_translate.core.dictionary import clean_lookup_word, split_text_tokens
from screen_translate.core.ocr.base import OCRTextBlock
from screen_translate.ui.widgets.icons import load_qta_icon

if TYPE_CHECKING:
    from screen_translate.ui.controller import AppController

logger = logging.getLogger(__name__)

_LENS_FONT_SIZE_MODES = {"auto", "fixed"}
_LENS_TEXT_ALIGNS = {"left", "center", "right"}
_LENS_COLOR_MODES = {"auto", "custom"}
_LENS_BORDER_STYLES = {"none", "solid", "dashed", "dotted", "dash_dot"}


def _clean_choice(value: object, choices: set[str], default: str) -> str:
    val = str(value or "").strip().lower()
    return val if val in choices else default


def _clean_hex(value: object, default: str) -> str:
    raw = str(value or "").strip()
    col = QColor(raw)
    return col.name() if col.isValid() else default


def _clamp_int(value: object, lo: int, hi: int, default: int) -> int:
    try:
        return max(lo, min(hi, round(float(str(value)))))
    except (TypeError, ValueError):
        return default


def _clamp_float(value: object, lo: float, hi: float, default: float) -> float:
    try:
        return max(lo, min(hi, float(str(value))))
    except (TypeError, ValueError):
        return default


def _border_pen_style(style_name: str) -> Qt.PenStyle:
    mapping = {
        "none": Qt.PenStyle.NoPen,
        "solid": Qt.PenStyle.SolidLine,
        "dashed": Qt.PenStyle.DashLine,
        "dotted": Qt.PenStyle.DotLine,
        "dash_dot": Qt.PenStyle.DashDotLine,
    }
    return mapping.get(style_name.strip().lower(), Qt.PenStyle.SolidLine)


def _text_align_flag(align: str) -> Qt.AlignmentFlag:
    mapping = {
        "left": Qt.AlignmentFlag.AlignLeft,
        "center": Qt.AlignmentFlag.AlignHCenter,
        "right": Qt.AlignmentFlag.AlignRight,
    }
    return mapping.get(align.strip().lower(), Qt.AlignmentFlag.AlignLeft)


@dataclass(frozen=True, slots=True)
class LensStyle:
    """Visual styling configuration for rendered Lens overlay blocks."""

    text_only_overlay: bool = False
    font_family: str = ""
    font_size_mode: str = "auto"
    font_size: int = 14
    font_bold: bool = False
    font_italic: bool = False
    text_align: str = "left"
    text_color_mode: str = "auto"
    text_color: str = "#f6f6f6"
    bg_color_mode: str = "auto"
    bg_color: str = "#181818"
    bg_opacity: float = 0.94
    border_style: str = "solid"
    border_width: int = 1
    border_color_mode: str = "auto"
    border_color: str = "#38bdf8"
    border_opacity: float = 0.25
    corner_radius: int = 4
    box_padding: int = 3
    text_outline: bool = False
    text_outline_color: str = "#000000"
    text_outline_width: int = 2

    @classmethod
    def from_settings(cls, settings: Any) -> LensStyle:
        """Build a validated ``LensStyle`` from a ``SettingsManager`` or mapping."""
        if settings is None:
            return cls()
        get = settings.get
        return cls(
            text_only_overlay=bool(get("lens_text_only_overlay", False)),
            font_family=str(get("lens_font_family", "") or "").strip(),
            font_size_mode=_clean_choice(get("lens_font_size_mode", "auto"), _LENS_FONT_SIZE_MODES, "auto"),
            font_size=_clamp_int(get("lens_font_size", 14), 8, 72, 14),
            font_bold=bool(get("lens_font_bold", False)),
            font_italic=bool(get("lens_font_italic", False)),
            text_align=_clean_choice(get("lens_text_align", "left"), _LENS_TEXT_ALIGNS, "left"),
            text_color_mode=_clean_choice(get("lens_text_color_mode", "auto"), _LENS_COLOR_MODES, "auto"),
            text_color=_clean_hex(get("lens_text_color", "#f6f6f6"), "#f6f6f6"),
            bg_color_mode=_clean_choice(get("lens_bg_color_mode", "auto"), _LENS_COLOR_MODES, "auto"),
            bg_color=_clean_hex(get("lens_bg_color", "#181818"), "#181818"),
            bg_opacity=_clamp_float(get("lens_bg_opacity", 0.94), 0.0, 1.0, 0.94),
            border_style=_clean_choice(get("lens_border_style", "solid"), _LENS_BORDER_STYLES, "solid"),
            border_width=_clamp_int(get("lens_border_width", 1), 0, 8, 1),
            border_color_mode=_clean_choice(get("lens_border_color_mode", "auto"), _LENS_COLOR_MODES, "auto"),
            border_color=_clean_hex(get("lens_border_color", "#38bdf8"), "#38bdf8"),
            border_opacity=_clamp_float(get("lens_border_opacity", 0.25), 0.0, 1.0, 0.25),
            corner_radius=_clamp_int(get("lens_corner_radius", 4), 0, 24, 4),
            box_padding=_clamp_int(get("lens_box_padding", 3), 0, 20, 3),
            text_outline=bool(get("lens_text_outline", False)),
            text_outline_color=_clean_hex(get("lens_text_outline_color", "#000000"), "#000000"),
            text_outline_width=_clamp_int(get("lens_text_outline_width", 2), 1, 6, 2),
        )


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


def _fit_font_size(
    text: str,
    rect: QRect,
    family: str,
    *,
    bold: bool = False,
    italic: bool = False,
) -> QFont:
    """Choose the largest readable font pixel size fitting inside *rect*."""
    max_px = max(10, min(42, int(rect.height() * 0.72)))
    min_px = 9
    flags = int(Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    for size in range(max_px, min_px - 1, -1):
        font = QFont(family)
        font.setBold(bold)
        font.setItalic(italic)
        font.setPixelSize(size)
        metrics = QFontMetrics(font)
        bounds = metrics.boundingRect(QRect(0, 0, max(12, rect.width()), max(12, rect.height() * 2)), flags, text)
        if bounds.width() <= rect.width() + 2 and bounds.height() <= rect.height() + 2:
            return font
    font = QFont(family)
    font.setBold(bold)
    font.setItalic(italic)
    font.setPixelSize(min_px)
    return font


def _resolve_block_font(text: str, inner: QRect, family: str, style: LensStyle) -> QFont:
    if style.font_size_mode == "fixed":
        font = QFont(family)
        font.setBold(style.font_bold)
        font.setItalic(style.font_italic)
        font.setPixelSize(max(8, min(72, style.font_size)))
        return font
    return _fit_font_size(text, inner, family, bold=style.font_bold, italic=style.font_italic)


def _block_outer_and_inner_rects(
    blk: OCRTextBlock,
    img_w: int,
    img_h: int,
    pad: int,
) -> tuple[QRect, QRect]:
    outer_expand = max(0, pad - 1) if pad > 2 else max(0, pad)
    x = max(0, blk.x - outer_expand)
    y = max(0, blk.y - outer_expand)
    rect = QRect(
        x,
        y,
        max(4, min(img_w - x, blk.width + outer_expand * 2)),
        max(4, min(img_h - y, blk.height + outer_expand * 2)),
    )
    pad_y = max(0, pad - 1) if pad > 1 else max(0, pad)
    inner = rect.adjusted(pad, pad_y, -pad, -pad_y)
    if inner.width() < 4 or inner.height() < 4:
        inner = rect
    return rect, inner


def render_lens_pixmap(
    source_image: Image.Image,
    blocks: list[TranslatedBlock],
    *,
    font_family: str = "",
    style: LensStyle | None = None,
) -> QPixmap:
    """Render translated text blocks either over *source_image* or onto a transparent text-only canvas."""
    resolved_style = style or LensStyle()
    if resolved_style.text_only_overlay:
        pixmap = QPixmap(max(1, source_image.width), max(1, source_image.height))
        pixmap.fill(Qt.GlobalColor.transparent)
    else:
        pixmap = pil_to_qpixmap(source_image)
    if pixmap.isNull() or not blocks:
        return pixmap

    family = font_family or resolved_style.font_family or QFont().family()
    painter = QPainter(pixmap)
    painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
    align_flag = _text_align_flag(resolved_style.text_align)
    flags = int(Qt.TextFlag.TextWordWrap | align_flag | Qt.AlignmentFlag.AlignVCenter)
    pad = resolved_style.box_padding
    pad_y = max(0, pad - 1) if pad > 1 else max(0, pad)

    for item in blocks:
        blk = item.block
        text = item.translated_text.strip()
        if not text:
            continue
        rect, inner = _block_outer_and_inner_rects(blk, pixmap.width(), pixmap.height(), pad)
        font = _resolve_block_font(text, inner, family, resolved_style)
        painter.setFont(font)
        metrics = QFontMetrics(font)
        needed = metrics.boundingRect(QRect(0, 0, max(20, inner.width()), 2000), flags, text)
        draw_rect = QRect(rect)
        if needed.height() + pad_y * 2 > draw_rect.height():
            draw_rect.setHeight(min(pixmap.height() - draw_rect.y(), needed.height() + pad_y * 2 + 2))
        if needed.width() + pad * 2 > draw_rect.width() and resolved_style.font_size_mode == "fixed":
            draw_rect.setWidth(min(pixmap.width() - draw_rect.x(), needed.width() + pad * 2 + 2))
        text_rect = draw_rect.adjusted(pad, pad_y, -pad, -pad_y)
        if text_rect.width() < 4 or text_rect.height() < 4:
            text_rect = draw_rect

        bg_alpha = round(255 * resolved_style.bg_opacity)
        if bg_alpha <= 0:
            if resolved_style.text_only_overlay:
                painter.setBrush(QColor(0, 0, 0, 1))
            else:
                painter.setBrush(Qt.BrushStyle.NoBrush)
        else:
            bg_col = (
                QColor(resolved_style.bg_color)
                if resolved_style.bg_color_mode == "custom"
                else QColor(*item.bg_rgb)
            )
            bg_col.setAlpha(bg_alpha)
            painter.setBrush(bg_col)

        border_alpha = round(255 * resolved_style.border_opacity)
        pen_style = _border_pen_style(resolved_style.border_style)
        if pen_style != Qt.PenStyle.NoPen and resolved_style.border_width > 0 and border_alpha > 0:
            border_col = (
                QColor(resolved_style.border_color)
                if resolved_style.border_color_mode == "custom"
                else QColor(*item.fg_rgb)
            )
            border_col.setAlpha(border_alpha)
            pen = QPen(border_col, resolved_style.border_width, pen_style)
            painter.setPen(pen)
        else:
            painter.setPen(Qt.PenStyle.NoPen)

        painter.drawRoundedRect(draw_rect, resolved_style.corner_radius, resolved_style.corner_radius)

        if resolved_style.text_outline and resolved_style.text_outline_width > 0:
            outline_col = QColor(resolved_style.text_outline_color)
            painter.setPen(outline_col)
            ow = resolved_style.text_outline_width
            for dx, dy in (
                (-ow, 0),
                (ow, 0),
                (0, -ow),
                (0, ow),
                (-ow, -ow),
                (ow, -ow),
                (-ow, ow),
                (ow, ow),
            ):
                painter.drawText(text_rect.translated(dx, dy), flags, text)

        fg_col = (
            QColor(resolved_style.text_color)
            if resolved_style.text_color_mode == "custom"
            else QColor(*item.fg_rgb)
        )
        painter.setPen(fg_col)
        painter.drawText(text_rect, flags, text)

    painter.end()
    return pixmap


@dataclass(slots=True)
class LensWordHit:
    """Clickable word hit-box stored in normalized ``0..1`` image coordinates."""

    word: str
    norm_rect: QRectF


def compute_lens_word_hits(
    image_width: int,
    image_height: int,
    blocks: list[TranslatedBlock],
    *,
    original: bool = False,
    font_family: str = "",
    style: LensStyle | None = None,
) -> list[LensWordHit]:
    """Compute normalized ``0..1`` word hit-boxes for Lens overlay text."""
    if image_width <= 0 or image_height <= 0 or not blocks:
        return []

    resolved_style = style or LensStyle()
    family = font_family or resolved_style.font_family or QFont().family()
    align_flag = _text_align_flag("left" if original else resolved_style.text_align)
    flags = int(Qt.TextFlag.TextWordWrap | align_flag | Qt.AlignmentFlag.AlignVCenter)
    pad = 3 if original else resolved_style.box_padding
    pad_y = max(0, pad - 1) if pad > 1 else max(0, pad)
    hits: list[LensWordHit] = []

    for item in blocks:
        blk = item.block
        text = (blk.text if original else item.translated_text).strip()
        if not text:
            continue

        rect, inner = _block_outer_and_inner_rects(blk, image_width, image_height, pad)
        if inner.width() <= 2 or inner.height() <= 2:
            continue

        font = (
            _fit_font_size(text, inner, family)
            if original
            else _resolve_block_font(text, inner, family, resolved_style)
        )
        metrics = QFontMetrics(font)
        needed = metrics.boundingRect(QRect(0, 0, max(20, inner.width()), 2000), flags, text)
        draw_rect = QRect(rect)
        if not original:
            if needed.height() + pad_y * 2 > draw_rect.height():
                draw_rect.setHeight(min(image_height - draw_rect.y(), needed.height() + pad_y * 2 + 2))
            if needed.width() + pad * 2 > draw_rect.width() and resolved_style.font_size_mode == "fixed":
                draw_rect.setWidth(min(image_width - draw_rect.x(), needed.width() + pad * 2 + 2))
        text_rect = draw_rect.adjusted(pad, pad_y, -pad, -pad_y)
        if text_rect.width() < 4 or text_rect.height() < 4:
            text_rect = draw_rect

        # Lay out wrapped lines identically to drawText(AlignLeft/HCenter/Right | AlignVCenter)
        tokens = split_text_tokens(text)
        lines: list[list[tuple[str, int]]] = []
        current_line: list[tuple[str, int]] = []
        cur_w = 0
        max_w = max(20, text_rect.width())

        for tok in tokens:
            if "\n" in tok:
                if current_line:
                    lines.append(current_line)
                    current_line = []
                    cur_w = 0
                continue
            tok_w = max(1, metrics.horizontalAdvance(tok))
            if current_line and cur_w + tok_w > max_w and not tok.isspace():
                lines.append(current_line)
                current_line = []
                cur_w = 0
            if not current_line and tok.isspace():
                continue
            current_line.append((tok, tok_w))
            cur_w += tok_w
        if current_line:
            lines.append(current_line)

        if not lines:
            continue

        line_h = max(10, metrics.lineSpacing())
        total_h = line_h * len(lines)
        start_y = text_rect.y() + max(0.0, (text_rect.height() - total_h) / 2.0)
        align_mode = "left" if original else resolved_style.text_align

        for row_idx, line_tokens in enumerate(lines):
            line_w = sum(tok_w for _tok, tok_w in line_tokens)
            if align_mode == "center":
                x_cursor = float(text_rect.x()) + max(0.0, (text_rect.width() - line_w) / 2.0)
            elif align_mode == "right":
                x_cursor = float(text_rect.x()) + max(0.0, float(text_rect.width() - line_w))
            else:
                x_cursor = float(text_rect.x())
            y_top = start_y + row_idx * line_h
            for tok, tok_w in line_tokens:
                cleaned = clean_lookup_word(tok)
                if cleaned:
                    nr = QRectF(
                        x_cursor / image_width,
                        y_top / image_height,
                        min(float(tok_w), float(text_rect.right() - x_cursor + 2)) / image_width,
                        float(line_h) / image_height,
                    )
                    if nr.width() > 0 and nr.height() > 0:
                        hits.append(LensWordHit(word=cleaned, norm_rect=nr))
                x_cursor += tok_w
    return hits


class _LensImageLabel(QLabel):
    """Image canvas that remains borderless at rest and paints a crisp frame & word underline on hover."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._hovered = False
        self._word_underline: QRectF | None = None

    def set_hovered(self, hovered: bool) -> None:
        if self._hovered != hovered:
            self._hovered = hovered
            if not hovered:
                self._word_underline = None
            self.update()

    def set_word_underline(self, rect: QRectF | None) -> None:
        if self._word_underline != rect:
            self._word_underline = rect
            self.update()

    def paintEvent(self, event: object) -> None:
        super().paintEvent(event)  # type: ignore[arg-type]
        if self._word_underline is not None:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            y = min(float(self.height() - 2), self._word_underline.bottom())
            painter.setPen(QPen(QColor(56, 189, 248, 235), 2))
            painter.drawLine(
                int(self._word_underline.left()),
                int(y),
                int(self._word_underline.right()),
                int(y),
            )
            painter.end()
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
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMouseTracking(True)

        self._style = LensStyle.from_settings(getattr(self.controller, "settings", None))
        self._original_pixmap = pil_to_qpixmap(self._source_image)
        self._translated_pixmap = render_lens_pixmap(
            self._source_image, self._blocks, style=self._style
        )
        self._word_hits_translated = compute_lens_word_hits(
            self._source_image.width,
            self._source_image.height,
            self._blocks,
            original=False,
            style=self._style,
        )
        self._word_hits_original = compute_lens_word_hits(
            self._source_image.width,
            self._source_image.height,
            self._blocks,
            original=True,
            style=self._style,
        )
        self._press_global_pos: QPoint | None = None
        self._press_word_hit: LensWordHit | None = None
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
        self._image_label.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._image_label.setStyleSheet("background: transparent;")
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

    def refresh_style(self) -> None:
        """Re-render translated overlay pixmap and hit-boxes using updated Lens settings."""
        self._style = LensStyle.from_settings(getattr(self.controller, "settings", None))
        self._translated_pixmap = render_lens_pixmap(
            self._source_image, self._blocks, style=self._style
        )
        dpr = self._original_pixmap.devicePixelRatio()
        if dpr and dpr != 1.0:
            self._translated_pixmap.setDevicePixelRatio(dpr)
        self._word_hits_translated = compute_lens_word_hits(
            self._source_image.width,
            self._source_image.height,
            self._blocks,
            original=False,
            style=self._style,
        )
        self._refresh_canvas()

    def _toggle_text_only_overlay(self, enabled: bool) -> None:
        if getattr(self.controller, "settings", None) is not None:
            self.controller.settings.set("lens_text_only_overlay", bool(enabled))
        for overlay in getattr(self.controller, "_lens_overlays", []):
            if hasattr(overlay, "refresh_style"):
                overlay.refresh_style()
        cw = getattr(self.controller, "capture_window", None)
        if cw is not None and hasattr(cw, "refresh_lens_style"):
            cw.refresh_lens_style()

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
        hit = self._hit_word_at(event.pos())
        if hit is not None:
            gpos = event.globalPos()
            menu.addAction(
                f"Look up '{hit.word}' in Dictionary",
                lambda _c=False, w=hit.word, p=gpos: self._lookup_word(w, p),
            )
            menu.addSeparator()
        menu.addAction(
            "Show translated" if self._show_original else "Show original",
            self._btn_toggle.toggle,
        )
        if (act_text_only := menu.addAction("Text-only overlay (hide background)")) is not None:
            act_text_only.setCheckable(True)
            act_text_only.setChecked(self._style.text_only_overlay)
            act_text_only.triggered.connect(self._toggle_text_only_overlay)
        if (act_dict := menu.addAction("Dictionary Hover Mode")) is not None:
            act_dict.setCheckable(True)
            act_dict.setChecked(self._dictionary_hover_enabled())
            act_dict.triggered.connect(self._set_dictionary_hover_enabled)
        menu.addAction("Copy text", self._copy_all_text)
        menu.addAction("Save image…", self._save_image)
        menu.addAction("Main window", self._send_to_main_window)
        menu.addSeparator()
        menu.addAction("Close", self.close)
        menu.exec(event.globalPos())

    def _dictionary_hover_enabled(self) -> bool:
        if hasattr(self.controller, "dictionary_hover_mode"):
            return bool(self.controller.dictionary_hover_mode())
        return bool(self.controller.settings.get("dictionary_hover_mode", True))

    def _set_dictionary_hover_enabled(self, enabled: bool) -> None:
        if hasattr(self.controller, "set_dictionary_hover_mode"):
            self.controller.set_dictionary_hover_mode(enabled)
        else:
            self.controller.settings.set("dictionary_hover_mode", bool(enabled))
        if not enabled:
            self._image_label.set_word_underline(None)

    def _hit_word_at(self, local_pos: QPoint) -> LensWordHit | None:
        w = max(1, self._image_label.width())
        h = max(1, self._image_label.height())
        nx = local_pos.x() / w
        ny = local_pos.y() / h
        hits = self._word_hits_original if self._show_original else self._word_hits_translated
        for item in hits:
            if item.norm_rect.contains(nx, ny):
                return item
        return None

    def _lookup_word(self, word: str, global_pos: QPoint) -> None:
        lang = (
            str(self.controller.settings.get("sourceLang", "auto"))
            if self._show_original
            else str(self.controller.settings.get("targetLang", "en"))
        )
        if hasattr(self.controller, "lookup_dictionary_word"):
            self.controller.lookup_dictionary_word(word, language=lang, anchor_pos=global_pos)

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
            self._press_global_pos = event.globalPosition().toPoint()
            dict_active = self._dictionary_hover_enabled() or bool(
                event.modifiers() & Qt.KeyboardModifier.ControlModifier
            )
            self._press_word_hit = (
                self._hit_word_at(event.position().toPoint()) if dict_active else None
            )
            self._drag_pos = self._press_global_pos - self.frameGeometry().topLeft()
            self._image_label.setCursor(Qt.CursorShape.ClosedHandCursor)

    def _drag_move(self, event: QMouseEvent | None) -> None:
        if event is None:
            return
        if self._drag_pos and event.buttons() == Qt.MouseButton.LeftButton:
            gpos = event.globalPosition().toPoint()
            if self._press_global_pos is None or (gpos - self._press_global_pos).manhattanLength() > 4:
                self._press_word_hit = None
                self._image_label.set_word_underline(None)
                self.move(gpos - self._drag_pos)
            return

        dict_active = self._dictionary_hover_enabled() or bool(
            event.modifiers() & Qt.KeyboardModifier.ControlModifier
        )
        hit = self._hit_word_at(event.position().toPoint()) if dict_active else None
        if hit is not None:
            w = self._image_label.width()
            h = self._image_label.height()
            px_rect = QRectF(
                hit.norm_rect.x() * w,
                hit.norm_rect.y() * h,
                hit.norm_rect.width() * w,
                hit.norm_rect.height() * h,
            )
            self._image_label.set_word_underline(px_rect)
            self._image_label.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self._image_label.set_word_underline(None)
            self._image_label.setCursor(Qt.CursorShape.OpenHandCursor)

    def _drag_release(self, event: QMouseEvent | None) -> None:
        hit = self._press_word_hit
        start_pos = self._press_global_pos
        self._drag_pos = None
        self._press_global_pos = None
        self._press_word_hit = None
        if (
            event is not None
            and hit is not None
            and start_pos is not None
            and (event.globalPosition().toPoint() - start_pos).manhattanLength() <= 4
        ):
            self._lookup_word(hit.word, event.globalPosition().toPoint())
            self._image_label.setCursor(Qt.CursorShape.PointingHandCursor)
            return
        self._image_label.setCursor(Qt.CursorShape.OpenHandCursor)
        self._leave_timer.start()
