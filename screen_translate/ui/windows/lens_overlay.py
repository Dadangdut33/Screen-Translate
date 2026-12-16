"""Google-Lens-style anchored overlay rendering translated text over a captured area."""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Sequence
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
    QGuiApplication,
    QImage,
    QKeyEvent,
    QMouseEvent,
    QMoveEvent,
    QPainter,
    QPainterPath,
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
from qfluentwidgets import PushButton, ToolButton, isDarkTheme, themeColor

from screen_translate.core.dictionary import clean_lookup_word, join_selected_words, split_text_tokens
from screen_translate.core.ocr.base import OCRTextBlock
from screen_translate.ui.widgets.icons import load_qta_icon

if TYPE_CHECKING:
    from screen_translate.ui.controller import AppController

logger = logging.getLogger(__name__)

_LENS_FONT_SIZE_MODES = {"auto", "fixed"}
_LENS_TEXT_ALIGNS = {"left", "center", "right"}
_LENS_COLOR_MODES = {"auto", "custom"}
_LENS_BORDER_STYLES = {"none", "solid", "dashed", "dotted", "dash_dot"}
_LENS_RENDER_QUALITIES: dict[str, float] = {
    "standard": 1.0,
    "high": 2.0,
    "ultra": 3.0,
}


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
    render_quality: str = "high"
    min_font_size: int = 12
    expand_boxes: bool = True

    @property
    def render_scale(self) -> float:
        """Return supersampling scale factor for crisp HiDPI text rendering."""
        return _LENS_RENDER_QUALITIES.get(self.render_quality, 2.0)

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
            render_quality=_clean_choice(
                get("lens_render_quality", "high"), set(_LENS_RENDER_QUALITIES), "high"
            ),
            min_font_size=_clamp_int(get("lens_min_font_size", 12), 8, 36, 12),
            expand_boxes=bool(get("lens_expand_boxes", True)),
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


def _configure_lens_font(
    family: str,
    *,
    bold: bool = False,
    italic: bool = False,
    pixel_size: int = 12,
) -> QFont:
    font = QFont(family)
    font.setBold(bold)
    font.setItalic(italic)
    font.setPixelSize(pixel_size)
    font.setStyleStrategy(
        QFont.StyleStrategy.PreferAntialias | QFont.StyleStrategy.PreferQuality
    )
    font.setHintingPreference(QFont.HintingPreference.PreferFullHinting)
    return font


def _fit_font_size(
    text: str,
    rect: QRect,
    family: str,
    *,
    bold: bool = False,
    italic: bool = False,
    min_px: int = 12,
) -> QFont:
    """Choose the largest crisp font pixel size fitting inside *rect* above *min_px*."""
    floor_px = max(8, min(36, int(min_px)))
    max_px = max(floor_px, min(48, round(rect.height() * 0.82)))
    flags = int(Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    for size in range(max_px, floor_px - 1, -1):
        font = _configure_lens_font(family, bold=bold, italic=italic, pixel_size=size)
        metrics = QFontMetrics(font)
        bounds = metrics.boundingRect(QRect(0, 0, max(12, rect.width()), max(12, rect.height() * 2)), flags, text)
        if bounds.width() <= rect.width() + 2 and bounds.height() <= rect.height() + 2:
            return font
    return _configure_lens_font(family, bold=bold, italic=italic, pixel_size=floor_px)


def _resolve_block_font(text: str, inner: QRect, family: str, style: LensStyle) -> QFont:
    if style.font_size_mode == "fixed":
        return _configure_lens_font(
            family,
            bold=style.font_bold,
            italic=style.font_italic,
            pixel_size=max(8, min(72, style.font_size)),
        )
    return _fit_font_size(
        text,
        inner,
        family,
        bold=style.font_bold,
        italic=style.font_italic,
        min_px=style.min_font_size,
    )


def _block_outer_and_inner_rects(
    blk: OCRTextBlock,
    img_w: int,
    img_h: int,
    pad: int,
) -> tuple[QRect, QRect]:
    expand_x = min(2, max(0, pad))
    expand_y = min(1, max(0, pad))
    x = max(0, blk.x - expand_x)
    y = max(0, blk.y - expand_y)
    rect = QRect(
        x,
        y,
        max(4, min(img_w - x, blk.width + expand_x * 2)),
        max(4, min(img_h - y, blk.height + expand_y * 2)),
    )
    pad_y = max(0, pad - 1) if pad > 1 else max(0, pad)
    inner = rect.adjusted(pad, pad_y, -pad, -pad_y)
    if inner.width() < 4 or inner.height() < 4:
        inner = rect
    return rect, inner


def _layout_lens_block(
    blk: OCRTextBlock,
    text: str,
    img_w: int,
    img_h: int,
    family: str,
    style: LensStyle,
    flags: int,
    *,
    original: bool = False,
) -> tuple[QRect, QRect, QFont]:
    """Compute final ``(draw_rect, text_rect, font)`` consistently across paint and hit-testing."""
    pad = 3 if original else style.box_padding
    pad_y = max(0, pad - 1) if pad > 1 else max(0, pad)
    rect, inner = _block_outer_and_inner_rects(blk, img_w, img_h, pad)
    font = (
        _fit_font_size(text, inner, family, min_px=9)
        if original
        else _resolve_block_font(text, inner, family, style)
    )
    metrics = QFontMetrics(font)
    draw_rect = QRect(rect)

    if not original and (style.expand_boxes or style.font_size_mode == "fixed"):
        needed = metrics.boundingRect(QRect(0, 0, max(20, inner.width()), 2000), flags, text)
        if "\n" not in text:
            single_w = metrics.horizontalAdvance(text) + pad * 2 + 6
            wraps_excessively = needed.height() > max(draw_rect.height() - pad_y * 2, metrics.lineSpacing() * 1.45)
            if wraps_excessively and single_w > draw_rect.width() and single_w <= img_w:
                new_w = min(img_w, single_w)
                if draw_rect.x() + new_w > img_w:
                    draw_rect.moveLeft(max(0, img_w - new_w))
                draw_rect.setWidth(min(img_w - draw_rect.x(), new_w))
                needed = metrics.boundingRect(
                    QRect(0, 0, max(20, draw_rect.width() - pad * 2), 2000), flags, text
                )
        if needed.width() + pad * 2 > draw_rect.width():
            new_w = min(img_w, needed.width() + pad * 2 + 4)
            if draw_rect.x() + new_w > img_w:
                draw_rect.moveLeft(max(0, img_w - new_w))
            draw_rect.setWidth(min(img_w - draw_rect.x(), new_w))
            needed = metrics.boundingRect(
                QRect(0, 0, max(20, draw_rect.width() - pad * 2), 2000), flags, text
            )
        if needed.height() + pad_y * 2 > draw_rect.height():
            new_h = min(img_h, needed.height() + pad_y * 2 + 1)
            if draw_rect.y() + new_h > img_h:
                draw_rect.moveTop(max(0, img_h - new_h))
            draw_rect.setHeight(min(img_h - draw_rect.y(), new_h))

    text_rect = draw_rect.adjusted(pad, pad_y, -pad, -pad_y)
    if text_rect.width() < 4 or text_rect.height() < 4:
        text_rect = draw_rect
    return draw_rect, text_rect, font


def _layout_all_lens_blocks(
    blocks: list[TranslatedBlock],
    img_w: int,
    img_h: int,
    family: str,
    style: LensStyle,
    flags: int,
    *,
    original: bool = False,
) -> list[tuple[TranslatedBlock, str, QRect, QRect, QFont]]:
    """Lay out all non-empty Lens blocks and resolve vertical overlaps between stacked lines."""
    entries: list[tuple[TranslatedBlock, str, QRect, QRect, QFont]] = []
    for item in blocks:
        blk = item.block
        text = (blk.text if original else item.translated_text).strip()
        if not text:
            continue
        draw_rect, text_rect, font = _layout_lens_block(
            blk,
            text,
            img_w,
            img_h,
            family,
            style,
            flags,
            original=original,
        )
        entries.append((item, text, draw_rect, text_rect, font))

    if original or len(entries) <= 1:
        return entries

    entries.sort(key=lambda e: (e[2].top(), e[2].left()))
    min_gap = max(2, style.border_width + 1)

    placed: list[tuple[TranslatedBlock, str, QRect, QRect, QFont]] = []
    for item, text, draw_rect, text_rect, font in entries:
        cur_draw = QRect(draw_rect)
        cur_text = QRect(text_rect)
        for _p_item, _p_text, prev_draw, _p_tr, _p_font in placed:
            horiz_overlap = min(prev_draw.right(), cur_draw.right()) >= max(prev_draw.left(), cur_draw.left()) - 2
            min_allowed_top = prev_draw.bottom() + 1 + min_gap
            if horiz_overlap and cur_draw.top() < min_allowed_top:
                delta = min_allowed_top - cur_draw.top()
                cur_draw.translate(0, delta)
                cur_text.translate(0, delta)
        placed.append((item, text, cur_draw, cur_text, font))

    max_bottom = max(e[2].bottom() for e in placed)
    if max_bottom >= img_h:
        min_top = min(e[2].top() for e in placed)
        shift_up = min(max_bottom - (img_h - 1), max(0, min_top))
        if shift_up > 0:
            for _item, _text, cur_draw, cur_text, _font in placed:
                cur_draw.translate(0, -shift_up)
                cur_text.translate(0, -shift_up)

    # Bottom-to-top final clamp: keep every box within [0, img_h) while preserving separation
    for idx in range(len(placed) - 1, -1, -1):
        _item, _text, cur_draw, cur_text, _font = placed[idx]
        if cur_draw.bottom() >= img_h:
            excess = cur_draw.bottom() - (img_h - 1)
            min_safe_top = 0
            for prev_idx in range(idx):
                prev_draw = placed[prev_idx][2]
                if min(prev_draw.right(), cur_draw.right()) >= max(prev_draw.left(), cur_draw.left()) - 2:
                    min_safe_top = max(min_safe_top, prev_draw.bottom() + 1 + min_gap)
            shift = min(excess, max(0, cur_draw.top() - min_safe_top))
            if shift > 0:
                cur_draw.translate(0, -shift)
                cur_text.translate(0, -shift)
            if cur_draw.bottom() >= img_h:
                max_h = max(4, img_h - cur_draw.top())
                cur_draw.setHeight(max_h)
                cur_text.setBottom(min(cur_draw.bottom(), cur_text.bottom()))

    return placed


def render_lens_pixmap(
    source_image: Image.Image,
    blocks: list[TranslatedBlock],
    *,
    font_family: str = "",
    style: LensStyle | None = None,
) -> QPixmap:
    """Render translated text blocks at supersampled resolution over *source_image* or transparently."""
    resolved_style = style or LensStyle()
    logical_w = max(1, source_image.width)
    logical_h = max(1, source_image.height)
    scale = resolved_style.render_scale

    pixmap = QPixmap(max(1, round(logical_w * scale)), max(1, round(logical_h * scale)))
    pixmap.setDevicePixelRatio(scale)
    pixmap.fill(Qt.GlobalColor.transparent)
    if pixmap.isNull():
        return pixmap

    painter = QPainter(pixmap)
    painter.setRenderHints(
        QPainter.RenderHint.Antialiasing
        | QPainter.RenderHint.TextAntialiasing
        | QPainter.RenderHint.SmoothPixmapTransform
    )

    if not resolved_style.text_only_overlay:
        bg_pm = pil_to_qpixmap(source_image)
        if not bg_pm.isNull():
            painter.drawPixmap(QRect(0, 0, logical_w, logical_h), bg_pm)

    if not blocks:
        painter.end()
        return pixmap

    family = font_family or resolved_style.font_family or QFont().family()
    align_flag = _text_align_flag(resolved_style.text_align)
    flags = int(Qt.TextFlag.TextWordWrap | align_flag | Qt.AlignmentFlag.AlignVCenter)

    for item, text, draw_rect, text_rect, font in _layout_all_lens_blocks(
        blocks,
        logical_w,
        logical_h,
        family,
        resolved_style,
        flags,
        original=False,
    ):
        painter.setFont(font)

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

        painter.drawRoundedRect(
            QRectF(draw_rect),
            float(resolved_style.corner_radius),
            float(resolved_style.corner_radius),
        )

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
    hits: list[LensWordHit] = []

    for _item, text, _draw_rect, text_rect, font in _layout_all_lens_blocks(
        blocks,
        image_width,
        image_height,
        family,
        resolved_style,
        flags,
        original=original,
    ):
        if text_rect.width() <= 2 or text_rect.height() <= 2:
            continue
        metrics = QFontMetrics(font)

        # Lay out wrapped lines identically to drawText(AlignLeft/HCenter/Right | AlignVCenter)
        tokens = split_text_tokens(text, allow_load=False)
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


def draw_fluent_loading_pill(
    painter: QPainter,
    bounds: QRectF,
    *,
    stage: str,
    angle: int,
    font: QFont,
    dark: bool | None = None,
    accent_color: QColor | None = None,
) -> None:
    """Paint a centered frosted Fluent loading pill with an animated spinner arc."""
    w = bounds.width()
    h = bounds.height()
    if w < 18.0 or h < 18.0:
        return

    is_dark = isDarkTheme() if dark is None else dark
    accent = accent_color or QColor(themeColor())
    pill_bg = QColor(24, 24, 28, 234) if is_dark else QColor(250, 251, 253, 240)
    pill_border = QColor(78, 82, 92, 220) if is_dark else QColor(196, 202, 212, 225)
    text_color = QColor(244, 244, 248) if is_dark else QColor(24, 26, 32)
    track_color = QColor(255, 255, 255, 42) if is_dark else QColor(0, 0, 0, 28)

    label = stage or "Reading text..."
    pill_font = QFont(font)
    pill_font.setPointSize(9)
    pill_font.setWeight(QFont.Weight.DemiBold)
    fm = QFontMetrics(pill_font)
    text_w = fm.horizontalAdvance(label)

    compact_only = w < max(124.0, float(text_w) + 54.0) or h < 36.0
    spinner_sz = 14.0
    cx = bounds.center().x()
    cy = bounds.center().y()
    if compact_only:
        badge_sz = min(28.0, max(16.0, min(w, h) - 6.0))
        pill_rect = QRectF(
            cx - badge_sz / 2.0,
            cy - badge_sz / 2.0,
            badge_sz,
            badge_sz,
        )
        painter.setPen(QPen(pill_border, 1.0))
        painter.setBrush(pill_bg)
        painter.drawEllipse(pill_rect)
        spin_d = min(13.0, badge_sz - 8.0)
        spin_rect = QRectF(
            cx - spin_d / 2.0,
            cy - spin_d / 2.0,
            spin_d,
            spin_d,
        )
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(track_color, 2.0))
        painter.drawEllipse(spin_rect)
        painter.setPen(QPen(accent, 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawArc(spin_rect, -angle * 16, -240 * 16)
        return

    pill_h = 30.0
    pill_w = min(w - 16.0, float(text_w) + 48.0)
    pill_x = cx - pill_w / 2.0
    pill_y = cy - pill_h / 2.0
    pill_rect = QRectF(pill_x, pill_y, pill_w, pill_h)

    painter.setPen(QPen(pill_border, 1.0))
    painter.setBrush(pill_bg)
    painter.drawRoundedRect(pill_rect, pill_h / 2.0, pill_h / 2.0)

    spin_x = pill_x + 12.0
    spin_y = pill_y + (pill_h - spinner_sz) / 2.0
    spin_rect = QRectF(spin_x, spin_y, spinner_sz, spinner_sz)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(track_color, 2.0))
    painter.drawEllipse(spin_rect)
    painter.setPen(QPen(accent, 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    painter.drawArc(spin_rect, -angle * 16, -240 * 16)

    text_rect = QRectF(
        spin_x + spinner_sz + 8.0,
        pill_y,
        max(10.0, pill_w - (spinner_sz + 34.0)),
        pill_h,
    )
    painter.setFont(pill_font)
    painter.setPen(text_color)
    elided = fm.elidedText(label, Qt.TextElideMode.ElideRight, round(text_rect.width()))
    painter.drawText(
        text_rect,
        Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
        elided,
    )


def draw_subtle_loading_badge(
    painter: QPainter,
    bounds: QRectF,
    *,
    angle: int,
    dark: bool | None = None,
    accent_color: QColor | None = None,
    align_corner: bool = True,
) -> None:
    """Paint a minimal low-profile circular spinner badge with no text or scrim."""
    w = bounds.width()
    h = bounds.height()
    if w < 14.0 or h < 14.0:
        return

    is_dark = isDarkTheme() if dark is None else dark
    accent = accent_color or QColor(themeColor())
    badge_bg = QColor(24, 24, 28, 198) if is_dark else QColor(250, 251, 253, 212)
    badge_border = QColor(86, 90, 102, 165) if is_dark else QColor(186, 192, 204, 185)
    track_color = QColor(255, 255, 255, 44) if is_dark else QColor(0, 0, 0, 30)

    badge_sz = min(22.0, max(14.0, min(w, h) - 6.0))
    if align_corner and w >= badge_sz + 14.0 and h >= badge_sz + 14.0:
        bx = bounds.left() + 7.0
        by = bounds.top() + 7.0
    else:
        bx = bounds.center().x() - badge_sz / 2.0
        by = bounds.center().y() - badge_sz / 2.0

    badge_rect = QRectF(bx, by, badge_sz, badge_sz)
    painter.setPen(QPen(badge_border, 1.0))
    painter.setBrush(badge_bg)
    painter.drawEllipse(badge_rect)

    spin_d = max(8.0, badge_sz - 10.0)
    spin_rect = QRectF(
        badge_rect.center().x() - spin_d / 2.0,
        badge_rect.center().y() - spin_d / 2.0,
        spin_d,
        spin_d,
    )
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(track_color, 1.8))
    painter.drawEllipse(spin_rect)
    painter.setPen(QPen(accent, 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    painter.drawArc(spin_rect, -angle * 16, -240 * 16)


class LensLoadingOverlay(QWidget):
    """Frameless floating Fluent loading indicator shown while snip OCR/translation runs."""

    def __init__(
        self,
        *,
        anchor_rect: QRect | None = None,
        preview_image: Image.Image | None = None,
        stage: str = "Reading text...",
        compact_pill: bool = False,
        subtle_compact: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(
            parent,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool,
        )
        self.setObjectName("LensLoadingOverlay")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)

        self._stage = str(stage or "Reading text...")
        self._subtle_compact = bool(subtle_compact)
        self._compact_pill = bool(compact_pill or preview_image is None or self._subtle_compact)
        self._preview_pixmap: QPixmap | None = (
            pil_to_qpixmap(preview_image.convert("RGB"))
            if (preview_image is not None and not self._compact_pill and not self._subtle_compact)
            else None
        )
        self._anchor_rect = QRect(anchor_rect) if anchor_rect is not None else None
        self._angle = 0
        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self._on_tick)

        self._apply_geometry()

    def stage(self) -> str:
        """Return the current loading status label."""
        return self._stage

    def set_stage(self, stage: str) -> None:
        """Update the loading status label and repaint."""
        cleaned = str(stage or "").strip()
        if not cleaned or cleaned == self._stage:
            return
        self._stage = cleaned
        if self._subtle_compact:
            self.setToolTip(self._stage)
            return
        if self._compact_pill:
            self._apply_geometry()
        self.update()

    def _apply_geometry(self) -> None:
        ref_point = (
            self._anchor_rect.center()
            if (self._anchor_rect is not None and not self._anchor_rect.isEmpty())
            else QCursor.pos()
        )
        screen = QApplication.screenAt(ref_point) or QApplication.primaryScreen()
        sg = screen.availableGeometry() if screen is not None else QRect(0, 0, 1920, 1080)

        if self._subtle_compact:
            size = 28
            if self._anchor_rect is not None and not self._anchor_rect.isEmpty():
                target_x = self._anchor_rect.x() + 6
                target_y = self._anchor_rect.y() + 6
            else:
                target_x = ref_point.x() - size // 2
                target_y = ref_point.y() - size // 2
            x = max(sg.left(), min(sg.right() - size + 1, target_x))
            y = max(sg.top(), min(sg.bottom() - size + 1, target_y))
            self.setGeometry(x, y, size, size)
            self.setToolTip(self._stage)
            return

        if (
            not self._compact_pill
            and self._anchor_rect is not None
            and not self._anchor_rect.isEmpty()
        ):
            w = max(36, min(sg.width(), self._anchor_rect.width()))
            h = max(28, min(sg.height(), self._anchor_rect.height()))
            x = max(sg.left(), min(sg.right() - w + 1, self._anchor_rect.x()))
            y = max(sg.top(), min(sg.bottom() - h + 1, self._anchor_rect.y()))
            self.setGeometry(x, y, w, h)
            return

        pill_font = QFont(self.font())
        pill_font.setPointSize(9)
        pill_font.setWeight(QFont.Weight.DemiBold)
        fm = QFontMetrics(pill_font)
        w = max(144, fm.horizontalAdvance(self._stage) + 64)
        h = 36
        cx = ref_point.x() if (self._anchor_rect is not None and not self._anchor_rect.isEmpty()) else sg.center().x()
        cy = ref_point.y() if (self._anchor_rect is not None and not self._anchor_rect.isEmpty()) else sg.center().y()
        x = max(sg.left(), min(sg.right() - w + 1, cx - w // 2))
        y = max(sg.top(), min(sg.bottom() - h + 1, cy - h // 2))
        self.setGeometry(x, y, w, h)

    def _on_tick(self) -> None:
        if not self.isVisible():
            self._timer.stop()
            return
        self._angle = (self._angle + 12) % 360
        self.update()

    def showEvent(self, event: object) -> None:  # type: ignore[override]
        super().showEvent(event)  # type: ignore[arg-type]
        if not self._timer.isActive():
            self._timer.start()

    def hideEvent(self, event: object) -> None:  # type: ignore[override]
        self._timer.stop()
        super().hideEvent(event)  # type: ignore[arg-type]

    def closeEvent(self, event: QCloseEvent) -> None:  # type: ignore[override]
        self._timer.stop()
        super().closeEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # type: ignore[override]
        if event.key() == Qt.Key.Key_Escape:
            self.close()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.RightButton:
            self.close()
            return
        super().mousePressEvent(event)

    def paintEvent(self, event: object) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        dark = isDarkTheme()
        accent = QColor(themeColor())

        if self._subtle_compact:
            draw_subtle_loading_badge(
                painter,
                QRectF(self.rect()),
                angle=self._angle,
                dark=dark,
                accent_color=accent,
                align_corner=False,
            )
            painter.end()
            return

        if (
            not self._compact_pill
            and self._preview_pixmap is not None
            and not self._preview_pixmap.isNull()
        ):
            outer = QRectF(1.0, 1.0, max(1.0, self.width() - 2.0), max(1.0, self.height() - 2.0))
            radius = min(6.0, outer.width() / 4.0, outer.height() / 4.0)
            painter.save()
            clip_path = QPainterPath()
            clip_path.addRoundedRect(outer, radius, radius)
            painter.setClipPath(clip_path)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            painter.drawPixmap(self.rect(), self._preview_pixmap)
            painter.fillRect(self.rect(), QColor(12, 14, 18, 128) if dark else QColor(18, 22, 28, 92))
            painter.restore()

            border_col = QColor(accent)
            border_col.setAlpha(185)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(border_col, 1.5))
            painter.drawRoundedRect(outer, radius, radius)

        draw_fluent_loading_pill(
            painter,
            QRectF(self.rect()),
            stage=self._stage,
            angle=self._angle,
            font=self.font(),
            dark=dark,
            accent_color=accent,
        )
        painter.end()


class _LensImageLabel(QLabel):
    """Image canvas that remains borderless at rest and paints a crisp frame & word underline on hover."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._hovered = False
        self._selected_rects: list[QRectF] = []
        self._word_underline: QRectF | None = None
        self._hold_rect: QRectF | None = None
        self._hold_rects: list[QRectF] = []
        self._hold_progress: float = 0.0

    def set_hovered(self, hovered: bool) -> None:
        if self._hovered != hovered:
            self._hovered = hovered
            if not hovered:
                self._word_underline = None
            self.update()

    def set_selected_rects(self, rects: Sequence[QRectF]) -> None:
        next_rects = list(rects)
        if self._selected_rects != next_rects:
            self._selected_rects = next_rects
            self.update()

    def set_word_underline(self, rect: QRectF | None) -> None:
        if self._word_underline != rect:
            self._word_underline = rect
            self.update()

    def set_hold_progress(
        self, rect: QRectF | Sequence[QRectF] | None, progress: float
    ) -> None:
        clamped = max(0.0, min(1.0, float(progress)))
        if rect is None:
            rects: list[QRectF] = []
            primary: QRectF | None = None
        elif isinstance(rect, QRectF):
            rects = [rect]
            primary = rect
        else:
            rects = list(rect)
            primary = rects[0] if rects else None
        if (
            self._hold_rect != primary
            or self._hold_rects != rects
            or abs(self._hold_progress - clamped) > 1e-4
        ):
            self._hold_rect = primary
            self._hold_rects = rects
            self._hold_progress = clamped
            self.update()

    def paintEvent(self, event: object) -> None:
        super().paintEvent(event)  # type: ignore[arg-type]
        if self._selected_rects:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            accent = QColor(themeColor())
            sel_fill = QColor(accent)
            sel_fill.setAlpha(55)
            sel_border = QColor(accent)
            sel_border.setAlpha(215)
            painter.setPen(QPen(sel_border, 1.5))
            painter.setBrush(sel_fill)
            for sel_rect in self._selected_rects:
                painter.drawRoundedRect(sel_rect, 3.0, 3.0)
            painter.end()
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
        hold_rects = self._hold_rects or (
            [self._hold_rect] if self._hold_rect is not None else []
        )
        if hold_rects and self._hold_progress > 0.0:
            total_w = sum(r.width() for r in hold_rects)
            if total_w > 0.0:
                painter = QPainter(self)
                painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                accent = QColor(themeColor())
                track_color = QColor(accent)
                track_color.setAlpha(38)
                fill_color = QColor(accent)
                fill_color.setAlpha(115)
                bar_color = QColor(accent)
                bar_color.setAlpha(235)
                painter.setPen(Qt.PenStyle.NoPen)
                remaining = total_w * self._hold_progress
                for hrect in hold_rects:
                    painter.setBrush(track_color)
                    painter.drawRoundedRect(hrect, 3.0, 3.0)
                    if remaining > 0.0:
                        seg_w = min(hrect.width(), remaining)
                        fill_rect = QRectF(
                            hrect.left(),
                            hrect.top(),
                            seg_w,
                            hrect.height(),
                        )
                        painter.setBrush(fill_color)
                        painter.drawRoundedRect(fill_rect, 3.0, 3.0)
                        bar_rect = QRectF(
                            hrect.left(),
                            hrect.bottom() - 2.0,
                            seg_w,
                            2.0,
                        )
                        painter.setBrush(bar_color)
                        painter.drawRect(bar_rect)
                        remaining -= seg_w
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
        self._press_ctrl: bool = False
        self._press_hit_idx: int | None = None
        self._selected_word_indices: set[int] = set()
        self._hold_duration_ms: int = 380
        self._hold_tick_ms: int = 16
        self._hold_word: str = ""
        self._hold_rect: QRectF | None = None
        self._hold_rects: list[QRectF] = []
        self._hold_global_pos: QPoint | None = None
        self._hold_started_at: float = 0.0
        self._hold_progress: float = 0.0
        self._hold_triggered: bool = False
        self._hold_timer = QTimer(self)
        self._hold_timer.setInterval(self._hold_tick_ms)
        self._hold_timer.timeout.connect(self._on_hold_tick)
        self._display_size = self._resolve_display_size()

        self._leave_timer = QTimer(self)
        self._leave_timer.setSingleShot(True)
        self._leave_timer.setInterval(150)
        self._leave_timer.timeout.connect(self._check_hover_leave)

        self._auto_clear_timer = QTimer(self)
        self._auto_clear_timer.setSingleShot(True)
        self._auto_clear_timer.timeout.connect(self._on_auto_clear_timeout)

        self._build_ui()
        self._refresh_canvas()
        self._position_overlay()
        gui_app = QGuiApplication.instance()
        if isinstance(gui_app, QGuiApplication):
            gui_app.focusWindowChanged.connect(self._on_app_focus_window_changed)
        self.destroyed.connect(self._disconnect_global_signals)
        self._schedule_auto_clear()

    def _resolve_display_size(self) -> QSize:
        if self._anchor_rect is not None and self._anchor_rect.width() > 0 and self._anchor_rect.height() > 0:
            pw = self._original_pixmap.width()
            ph = self._original_pixmap.height()
            if pw > self._anchor_rect.width():
                rx = pw / self._anchor_rect.width()
                ry = ph / self._anchor_rect.height()
                if abs(rx - ry) < 0.05:
                    self._original_pixmap.setDevicePixelRatio(rx)
                    self._translated_pixmap.setDevicePixelRatio(rx * self._style.render_scale)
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
        self._cancel_hold()
        self._style = LensStyle.from_settings(getattr(self.controller, "settings", None))
        self._translated_pixmap = render_lens_pixmap(
            self._source_image, self._blocks, style=self._style
        )
        base_dpr = self._original_pixmap.devicePixelRatio() or 1.0
        self._translated_pixmap.setDevicePixelRatio(base_dpr * self._style.render_scale)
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
            self._schedule_auto_clear()

    def eventFilter(self, watched: QObject | None, event: QEvent | None) -> bool:
        if watched is self._toolbar and event is not None:
            if event.type() == QEvent.Type.Enter:
                self._leave_timer.stop()
                self._auto_clear_timer.stop()
                self._set_hovered(True)
            elif event.type() == QEvent.Type.Leave:
                self._leave_timer.start()
        return super().eventFilter(watched, event)

    def enterEvent(self, event: QEnterEvent | None) -> None:
        self._leave_timer.stop()
        self._auto_clear_timer.stop()
        self._set_hovered(True)
        super().enterEvent(event)

    def leaveEvent(self, event: QEvent | None) -> None:
        self._cancel_hold()
        self._leave_timer.start()
        super().leaveEvent(event)

    def moveEvent(self, event: QMoveEvent | None) -> None:
        super().moveEvent(event)
        if hasattr(self, "_toolbar") and self._toolbar.isVisible():
            self._position_toolbar()

    def _auto_clear_seconds(self) -> int:
        settings = getattr(self.controller, "settings", None)
        if settings is None:
            return 0
        try:
            sec = int(settings.get("lens_auto_clear_seconds", 0))
        except (TypeError, ValueError):
            return 0
        return max(0, min(3600, sec))

    def _dictionary_popup_visible(self) -> bool:
        popup = getattr(self.controller, "dictionary_popup", None)
        return bool(popup is not None and hasattr(popup, "isVisible") and popup.isVisible())

    def _schedule_auto_clear(self) -> None:
        self._auto_clear_timer.stop()
        if self._hovered:
            return
        secs = self._auto_clear_seconds()
        if secs > 0:
            self._auto_clear_timer.start(secs * 1000)

    def _on_auto_clear_timeout(self) -> None:
        if not self.isVisible():
            return
        if self._hovered or self._dictionary_popup_visible():
            secs = self._auto_clear_seconds()
            if secs > 0:
                self._auto_clear_timer.start(min(secs * 1000, 1500))
            return
        self.close()

    def _on_app_focus_window_changed(self, focus_win: object) -> None:
        if not self.isVisible():
            return
        settings = getattr(self.controller, "settings", None)
        if settings is None or not bool(settings.get("lens_clear_on_click_outside", False)):
            return
        if self._drag_pos is not None or self._hovered or QApplication.activePopupWidget() is not None:
            return
        own_handles = [self.windowHandle(), self._toolbar.windowHandle()]
        popup = getattr(self.controller, "dictionary_popup", None)
        if popup is not None and hasattr(popup, "windowHandle"):
            own_handles.append(popup.windowHandle())
        if focus_win is not None and focus_win in own_handles:
            return
        self.close()

    def _disconnect_global_signals(self, *_args: object) -> None:
        gui_app = QGuiApplication.instance()
        if isinstance(gui_app, QGuiApplication):
            try:
                gui_app.focusWindowChanged.disconnect(self._on_app_focus_window_changed)
            except (TypeError, RuntimeError):
                pass

    def closeEvent(self, event: QCloseEvent | None) -> None:
        self._cancel_hold()
        self._leave_timer.stop()
        self._auto_clear_timer.stop()
        self._disconnect_global_signals()
        if hasattr(self, "_toolbar"):
            self._toolbar.hide()
            self._toolbar.close()
        super().closeEvent(event)

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:  # type: ignore[override]
        menu = QMenu(self)
        gpos = event.globalPos()
        if self._selected_word_indices and (phrase := self._selected_words_phrase()):
            display = phrase if len(phrase) <= 32 else f"{phrase[:29]}…"
            menu.addAction(
                f"Look up '{display}' in Dictionary",
                lambda _c=False, w=phrase, p=gpos: self._lookup_word(w, p),
            )
            menu.addAction("Clear word selection", self._clear_word_selection)
            menu.addSeparator()
        elif (hit := self._hit_word_at(event.pos())) is not None:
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
            self._cancel_hold()
            self._image_label.set_word_underline(None)

    def _active_word_hits(self) -> list[LensWordHit]:
        return self._word_hits_original if self._show_original else self._word_hits_translated

    def _hit_word_index_at(self, local_pos: QPoint) -> tuple[int, LensWordHit] | None:
        w = max(1, self._image_label.width())
        h = max(1, self._image_label.height())
        nx = local_pos.x() / w
        ny = local_pos.y() / h
        for idx, item in enumerate(self._active_word_hits()):
            if item.norm_rect.contains(nx, ny):
                return idx, item
        return None

    def _hit_word_at(self, local_pos: QPoint) -> LensWordHit | None:
        found = self._hit_word_index_at(local_pos)
        return found[1] if found is not None else None

    def _hit_pixel_rect(self, hit: LensWordHit) -> QRectF:
        w = max(1, self._image_label.width())
        h = max(1, self._image_label.height())
        return QRectF(
            hit.norm_rect.x() * w,
            hit.norm_rect.y() * h,
            hit.norm_rect.width() * w,
            hit.norm_rect.height() * h,
        )

    def _selected_word_indices_sorted(self) -> list[int]:
        hits = self._active_word_hits()
        return sorted(i for i in self._selected_word_indices if 0 <= i < len(hits))

    def _selected_words_phrase(self) -> str:
        hits = self._active_word_hits()
        return join_selected_words([hits[i].word for i in self._selected_word_indices_sorted()])

    def _selected_word_rects(self) -> list[QRectF]:
        hits = self._active_word_hits()
        return [self._hit_pixel_rect(hits[i]) for i in self._selected_word_indices_sorted()]

    def _sync_selected_rects(self) -> None:
        if hasattr(self, "_image_label"):
            self._image_label.set_selected_rects(self._selected_word_rects())

    def _clear_word_selection(self) -> None:
        if self._selected_word_indices:
            self._selected_word_indices.clear()
            self._sync_selected_rects()

    def _lookup_word(self, word: str, global_pos: QPoint) -> None:
        lang = (
            str(self.controller.settings.get("sourceLang", "auto"))
            if self._show_original
            else str(self.controller.settings.get("targetLang", "en"))
        )
        needle = word.strip().casefold()
        candidates = (
            [b.block.text for b in self._blocks]
            if self._show_original
            else [b.translated_text for b in self._blocks]
        )
        sentence = next(
            (txt for txt in candidates if txt.strip() and (not needle or needle in txt.casefold())),
            "",
        ) or (self.original_text() if self._show_original else self.translated_text())
        if hasattr(self.controller, "lookup_dictionary_word"):
            self.controller.lookup_dictionary_word(
                word,
                language=lang,
                anchor_pos=global_pos,
                sentence=sentence,
                image=self._source_image,
            )

    def _on_toggle_original(self, checked: bool) -> None:
        self._cancel_hold()
        self._clear_word_selection()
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
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self._selected_word_indices:
            if phrase := self._selected_words_phrase():
                rects = self._selected_word_rects()
                anchor_pt = rects[-1].center().toPoint() if rects else self._image_label.rect().center()
                self._lookup_word(phrase, self._image_label.mapToGlobal(anchor_pt))
                event.accept()
                return
        if event.key() == Qt.Key.Key_Escape and self._selected_word_indices:
            self._clear_word_selection()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(event)

    def _start_hold(
        self,
        word: str,
        rect: QRectF,
        global_pos: QPoint,
        *,
        rects: Sequence[QRectF] | None = None,
    ) -> None:
        self._hold_word = word
        self._hold_rect = rect
        self._hold_rects = list(rects) if rects else [rect]
        self._hold_global_pos = global_pos
        self._hold_started_at = time.monotonic()
        self._hold_progress = 0.0
        self._hold_triggered = False
        self._hold_timer.start()
        if hasattr(self, "_image_label"):
            self._image_label.set_hold_progress(self._hold_rects, 0.0)

    def _cancel_hold(self, *, keep_triggered: bool = False) -> None:
        if self._hold_timer.isActive():
            self._hold_timer.stop()
        self._hold_word = ""
        self._hold_rect = None
        self._hold_rects = []
        self._hold_global_pos = None
        self._hold_started_at = 0.0
        self._hold_progress = 0.0
        if not keep_triggered:
            self._hold_triggered = False
        if hasattr(self, "_image_label"):
            self._image_label.set_hold_progress(None, 0.0)

    def _on_hold_tick(self) -> None:
        if not self._hold_word:
            self._cancel_hold()
            return
        elapsed_ms = (time.monotonic() - self._hold_started_at) * 1000.0
        self._hold_progress = min(
            1.0, elapsed_ms / max(1.0, float(self._hold_duration_ms))
        )
        if self._hold_progress >= 1.0:
            word = self._hold_word
            global_pos = self._hold_global_pos or QCursor.pos()
            self._cancel_hold(keep_triggered=True)
            self._hold_triggered = True
            self._drag_pos = None
            self._press_word_hit = None
            self._image_label.setCursor(Qt.CursorShape.OpenHandCursor)
            self._lookup_word(word, global_pos)
            return
        if hasattr(self, "_image_label"):
            self._image_label.set_hold_progress(
                self._hold_rects or self._hold_rect, self._hold_progress
            )

    def _drag_press(self, event: QMouseEvent | None) -> None:
        if event is not None and event.button() == Qt.MouseButton.LeftButton:
            self._cancel_hold()
            self._press_global_pos = event.globalPosition().toPoint()
            ctrl_down = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
            dict_active = self._dictionary_hover_enabled() or ctrl_down
            found = (
                self._hit_word_index_at(event.position().toPoint()) if dict_active else None
            )
            self._press_ctrl = ctrl_down
            self._press_hit_idx = found[0] if found is not None else None
            hit = found[1] if found is not None else None
            self._press_word_hit = hit
            if found is not None and hit is not None:
                idx = found[0]
                px_rect = self._hit_pixel_rect(hit)
                if idx in self._selected_word_indices:
                    hold_rects = self._selected_word_rects() or [px_rect]
                    hold_word = self._selected_words_phrase() or hit.word
                elif ctrl_down and self._selected_word_indices:
                    hits = self._active_word_hits()
                    combined = sorted(
                        i for i in (*self._selected_word_indices, idx) if 0 <= i < len(hits)
                    )
                    hold_rects = [self._hit_pixel_rect(hits[i]) for i in combined] or [px_rect]
                    hold_word = join_selected_words([hits[i].word for i in combined]) or hit.word
                else:
                    hold_rects = [px_rect]
                    hold_word = hit.word
                self._start_hold(hold_word, hold_rects[0], self._press_global_pos, rects=hold_rects)
            if ctrl_down and hit is not None:
                self._drag_pos = None
                self._image_label.setCursor(Qt.CursorShape.PointingHandCursor)
                return
            self._drag_pos = self._press_global_pos - self.frameGeometry().topLeft()
            self._image_label.setCursor(
                Qt.CursorShape.PointingHandCursor
                if hit is not None
                else Qt.CursorShape.ClosedHandCursor
            )

    def _drag_move(self, event: QMouseEvent | None) -> None:
        if event is None:
            return
        if self._drag_pos and event.buttons() == Qt.MouseButton.LeftButton:
            gpos = event.globalPosition().toPoint()
            if self._press_global_pos is None or (gpos - self._press_global_pos).manhattanLength() > 4:
                self._cancel_hold()
                self._press_word_hit = None
                self._press_hit_idx = None
                self._image_label.set_word_underline(None)
                self._image_label.setCursor(Qt.CursorShape.ClosedHandCursor)
                self.move(gpos - self._drag_pos)
            return

        dict_active = self._dictionary_hover_enabled() or bool(
            event.modifiers() & Qt.KeyboardModifier.ControlModifier
        )
        hit = self._hit_word_at(event.position().toPoint()) if dict_active else None
        if hit is not None:
            self._image_label.set_word_underline(self._hit_pixel_rect(hit))
            self._image_label.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self._image_label.set_word_underline(None)
            self._image_label.setCursor(Qt.CursorShape.OpenHandCursor)

    def _drag_release(self, event: QMouseEvent | None) -> None:
        triggered = self._hold_triggered
        moved_dist = (
            (event.globalPosition().toPoint() - self._press_global_pos).manhattanLength()
            if event is not None and self._press_global_pos is not None
            else 0
        )
        press_ctrl = self._press_ctrl
        press_hit_idx = self._press_hit_idx
        self._press_ctrl = False
        self._press_hit_idx = None
        self._cancel_hold()
        self._drag_pos = None
        self._press_global_pos = None
        self._press_word_hit = None
        if not triggered and moved_dist <= 4:
            if press_ctrl and press_hit_idx is not None:
                if press_hit_idx in self._selected_word_indices:
                    self._selected_word_indices.discard(press_hit_idx)
                else:
                    self._selected_word_indices.add(press_hit_idx)
                self._sync_selected_rects()
                self._image_label.setCursor(Qt.CursorShape.PointingHandCursor)
                self._leave_timer.start()
                return
            if not press_ctrl and self._selected_word_indices:
                self._clear_word_selection()
        if triggered:
            self._image_label.setCursor(Qt.CursorShape.OpenHandCursor)
            self._leave_timer.start()
            return
        self._image_label.setCursor(Qt.CursorShape.OpenHandCursor)
        self._leave_timer.start()
