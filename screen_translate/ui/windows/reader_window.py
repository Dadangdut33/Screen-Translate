"""Dedicated fluent Reader Window with Kodoo-style continuous scrolling, Split Sync, Lens overlay, Notes, and Dictionary."""

from __future__ import annotations

import re
import sys
import threading
import time
from bisect import bisect_left
from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from PyQt6.QtCore import (
    QEasingCurve,
    QEvent,
    QObject,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QRunnable,
    QSize,
    Qt,
    QThreadPool,
    QTimer,
    QUrl,
    QVariantAnimation,
    pyqtSignal,
    pyqtSlot,
)
from PyQt6.QtGui import (
    QCloseEvent,
    QColor,
    QContextMenuEvent,
    QCursor,
    QFont,
    QFontMetricsF,
    QImage,
    QKeyEvent,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPen,
    QPixmap,
    QPolygonF,
    QResizeEvent,
    QShortcut,
    QShowEvent,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
    QTextFrameFormat,
    QTextImageFormat,
    QWheelEvent,
)
from PyQt6.QtWidgets import (
    QAbstractScrollArea,
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QListWidgetItem,
    QMenu,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTextBrowser,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    ComboBox,
    CompactSpinBox,
    FluentWidget,
    FluentWidgetTitleBar,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    ListWidget,
    PrimaryPushButton,
    PushButton,
    SegmentedWidget,
    SimpleCardWidget,
    StrongBodyLabel,
    SubtitleLabel,
    TextEdit,
    ToggleToolButton,
    ToolButton,
    TransparentToolButton,
    isDarkTheme,
    qconfig,
    themeColor,
)

from screen_translate.core.ocr.base import OCRTextBlock
from screen_translate.core.reader import (
    HIGHLIGHT_COLORS,
    BookSearchMatch,
    BookSearchResult,
    DocumentReader,
    ReaderBlock,
    ReaderBookmark,
    ReaderHighlight,
    ReaderLogger,
    ReaderNote,
    ReaderSession,
    ReaderStore,
    TOCEntry,
    TranslatedBlockItem,
    TranslatedUnit,
    apply_spacing_mode,
    export_notes_document,
    retranslate_block_sentences,
    sanitize_error,
    search_book,
    split_sentences,
    translate_unit_blocks,
    utc_now_iso,
)
from screen_translate.core.reader.models import toc_title_keys
from screen_translate.ui.pages.reader_dialogs import (
    ParagraphEditDialog,
    RefineTranslationDialog,
    edit_toc_titles,
)
from screen_translate.ui.pages.reader_languages import TARGET_CODES, ReaderLanguageCombo
from screen_translate.ui.theme.style_sheet import StyleSheet
from screen_translate.ui.theme.utils import load_icon
from screen_translate.ui.widgets import (
    bind_toggle_qta_icon,
    load_colored_qta_icon,
    load_primary_qta_icon,
    load_qta_icon,
)
from screen_translate.ui.widgets.dictionary_text_edit import DictionaryTextEdit
from screen_translate.ui.widgets.reader_marks_panel import MarksPanel
from screen_translate.ui.widgets.reader_panels import WORD_COLORS, AnkiPanel, GlossaryPanel, VocabularyPanel, dot_icon
from screen_translate.ui.widgets.reader_search_panel import ReaderSearchPanel
from screen_translate.ui.widgets.smooth_scroll import WheelScroller, attach_wheel_scroller, frame_interval_ms
from screen_translate.ui.window_geometry import fit_window, restore_state, save_window
from screen_translate.ui.windows.lens_overlay import (
    LensStyle,
    TranslatedBlock,
    render_lens_pixmap,
    sample_region_colors,
)

_HIGHLIGHT_RGBA: dict[str, QColor] = {
    "yellow": QColor(250, 204, 21, 95),
    "green": QColor(74, 222, 128, 88),
    "blue": QColor(56, 189, 248, 88),
    "pink": QColor(244, 114, 182, 88),
}


def _apply_fluent_menu_style(menu: QMenu) -> None:
    """Apply consistent theme-aware Fluent styling to a native QMenu popup."""
    bg, fg = ("#292929", "#fafafa") if isDarkTheme() else ("#ffffff", "#202020")
    accent = themeColor()
    accent.setAlpha(64)
    menu.setStyleSheet(
        f"QMenu {{ background: {bg}; color: {fg}; padding: 4px; border: 1px solid #888888; }}"
        "QMenu::item { padding: 6px 28px 6px 12px; border-radius: 4px; }"
        f"QMenu::item:selected {{ background: {accent.name(QColor.NameFormat.HexArgb)}; color: {fg}; }}"
        "QMenu::item:disabled { color: #888888; }"
        "QMenu::separator { height: 1px; background: #888888; margin: 4px 8px; }"
    )


class _ReaderTitleBar(FluentWidgetTitleBar):
    """Fluent title bar with elided title and a compact Reader menu button."""

    def __init__(self, parent: QWidget) -> None:
        self._full_title = ""
        super().__init__(parent)
        self.setObjectName("ReaderTitleBar")
        self.settings_btn = TransparentToolButton(load_qta_icon("mdi6.cog-outline"), self)
        self.settings_btn.setFixedSize(36, 32)
        self.settings_btn.setToolTip("Reader menu & diagnostics")
        self.settings_btn.setAccessibleName("Reader menu")
        idx = self.hBoxLayout.indexOf(self.vBoxLayout)
        if idx >= 0:
            self.hBoxLayout.insertWidget(
                idx, self.settings_btn, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
        else:
            self.hBoxLayout.addWidget(
                self.settings_btn, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
        self._elide_title()

    def setTitle(self, title: str) -> None:
        self._full_title = str(title or "")
        self._elide_title()

    def resizeEvent(self, a0: QResizeEvent | None) -> None:
        super().resizeEvent(a0)
        self._elide_title()

    def _elide_title(self) -> None:
        if not hasattr(self, "titleLabel"):
            return
        if sys.platform == "darwin":
            self.titleLabel.setText(self._full_title)
            return
        controls_w = self.settings_btn.width() if hasattr(self, "settings_btn") else 0
        for btn in (self.minBtn, self.maxBtn, self.closeBtn):
            if btn.isVisible():
                controls_w += btn.width()
        avail = max(60, self.width() - controls_w - 54)
        elided = self.titleLabel.fontMetrics().elidedText(
            self._full_title, Qt.TextElideMode.ElideRight, avail
        )
        self.titleLabel.setText(elided)
        self.titleLabel.adjustSize()

    def _isDragRegion(self, pos: QPoint) -> bool:
        if not super()._isDragRegion(pos):
            return False
        child = self.childAt(pos)
        return child in (None, self.iconLabel, self.titleLabel)


class _AutoScrollAnchorOverlay(QWidget):
    """Translucent directional badge centered at the middle-click auto-scroll anchor."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setFixedSize(28, 28)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._allow_x = False
        self.hide()

    def set_directions(self, allow_x: bool) -> None:
        if self._allow_x != allow_x:
            self._allow_x = allow_x
            self.update()

    def paintEvent(self, event: QPaintEvent | None) -> None:
        del event
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        dark = isDarkTheme()
        bg = QColor(28, 30, 36, 222) if dark else QColor(250, 250, 252, 232)
        border = QColor(255, 255, 255, 85) if dark else QColor(0, 0, 0, 75)
        fg = QColor(242, 244, 248) if dark else QColor(36, 40, 48)

        cx = self.width() / 2.0
        cy = self.height() / 2.0
        p.setBrush(bg)
        p.setPen(QPen(border, 1.2))
        p.drawEllipse(QPointF(cx, cy), 12.5, 12.5)

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(fg)
        p.drawEllipse(QPointF(cx, cy), 2.1, 2.1)

        # Up / Down triangles
        p.drawPolygon(QPolygonF([QPointF(cx, cy - 9.0), QPointF(cx - 3.0, cy - 5.2), QPointF(cx + 3.0, cy - 5.2)]))
        p.drawPolygon(QPolygonF([QPointF(cx, cy + 9.0), QPointF(cx - 3.0, cy + 5.2), QPointF(cx + 3.0, cy + 5.2)]))

        if self._allow_x:
            p.drawPolygon(QPolygonF([QPointF(cx - 9.0, cy), QPointF(cx - 5.2, cy - 3.0), QPointF(cx - 5.2, cy + 3.0)]))
            p.drawPolygon(QPolygonF([QPointF(cx + 9.0, cy), QPointF(cx + 5.2, cy - 3.0), QPointF(cx + 5.2, cy + 3.0)]))


class _AutoScrollController(QObject):
    """Browser-style middle-click continuous pan / auto-scroll controller for QAbstractScrollArea."""

    _DEADZONE_PX = 12
    _CLICK_HOLD_SEC = 0.26
    _CLICK_MOVE_PX = 10

    def __init__(
        self,
        area: QAbstractScrollArea,
        *,
        near_top_cb: Callable[[], None] | None = None,
        near_bottom_cb: Callable[[], None] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent or area)
        self._area = area
        vp = area.viewport()
        assert vp is not None
        self._vp = vp
        self._near_top_cb = near_top_cb
        self._near_bottom_cb = near_bottom_cb

        self._overlay = _AutoScrollAnchorOverlay(self._vp)
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._tick)

        self._active = False
        self._anchor_vp = QPoint()
        self._cur_vp = QPoint()
        self._last_global_cursor = QPoint()
        self._started_at = 0.0
        self._accum_x = 0.0
        self._accum_y = 0.0
        self._top_window: QWidget | None = None
        self._last_cursor_shape: Qt.CursorShape | None = None

        self._vp.installEventFilter(self)
        self._area.installEventFilter(self)

    def is_active(self) -> bool:
        return self._active

    def start(self, pos_vp: QPoint) -> None:
        if self._active:
            self.stop()
        hsb = self._area.horizontalScrollBar()
        allow_x = hsb is not None and hsb.maximum() > 0

        self._active = True
        self._anchor_vp = QPoint(pos_vp)
        self._cur_vp = QPoint(pos_vp)
        self._last_global_cursor = QCursor.pos()
        self._started_at = self._last_tick = time.monotonic()
        self._accum_x = 0.0
        self._accum_y = 0.0

        self._overlay.set_directions(allow_x)
        self._overlay.move(
            self._anchor_vp.x() - self._overlay.width() // 2,
            self._anchor_vp.y() - self._overlay.height() // 2,
        )
        self._overlay.show()
        self._overlay.raise_()

        shape = Qt.CursorShape.SizeAllCursor if allow_x else Qt.CursorShape.SizeVerCursor
        self._last_cursor_shape = shape
        self._vp.setCursor(shape)

        win = self._area.window()
        if win is not None and win is not self._area and win is not self._vp:
            self._top_window = win
            win.installEventFilter(self)

        self._timer.start(frame_interval_ms(self._area))

    def stop(self) -> None:
        if not self._active:
            return
        self._active = False
        self._timer.stop()
        self._overlay.hide()
        self._accum_x = 0.0
        self._accum_y = 0.0
        self._last_cursor_shape = None
        self._vp.unsetCursor()
        if self._top_window is not None:
            try:
                self._top_window.removeEventFilter(self)
            except RuntimeError:
                pass
            self._top_window = None

    def eventFilter(self, a0: QObject | None, a1: QEvent | None) -> bool:
        if a0 is None or a1 is None:
            return super().eventFilter(a0, a1)
        et = a1.type()

        if et == QEvent.Type.MouseButtonPress and isinstance(a1, QMouseEvent):
            if a1.button() == Qt.MouseButton.MiddleButton:
                if a0 is self._vp:
                    if self._active:
                        self.stop()
                    else:
                        self.start(a1.position().toPoint())
                    return True
                if self._active:
                    self.stop()
                    return True
            elif self._active:
                self.stop()
                return True

        elif self._active:
            if et == QEvent.Type.MouseButtonRelease and isinstance(a1, QMouseEvent):
                if a1.button() == Qt.MouseButton.MiddleButton:
                    if a0 is self._vp:
                        dist = (a1.position().toPoint() - self._anchor_vp).manhattanLength()
                    else:
                        dist = (self._cur_vp - self._anchor_vp).manhattanLength()
                    if dist > self._CLICK_MOVE_PX or (time.monotonic() - self._started_at) >= self._CLICK_HOLD_SEC:
                        self.stop()
                    return True
            elif et == QEvent.Type.MouseMove and isinstance(a1, QMouseEvent):
                if a0 is self._vp:
                    self._cur_vp = a1.position().toPoint()
                    self._last_global_cursor = QCursor.pos()
                    return True
            elif et == QEvent.Type.KeyPress and isinstance(a1, QKeyEvent):
                if a1.key() == Qt.Key.Key_Escape:
                    self.stop()
                    return True
            elif et in {QEvent.Type.Hide, QEvent.Type.FocusOut, QEvent.Type.WindowDeactivate}:
                if a0 in {self._vp, self._area, self._top_window}:
                    self.stop()

        return super().eventFilter(a0, a1)

    @classmethod
    def _velocity_for_delta(cls, delta: int) -> float:
        mag = abs(delta) - cls._DEADZONE_PX
        if mag <= 0:
            return 0.0
        speed = min(55.0, (mag**1.35) * 0.085)
        return speed if delta > 0 else -speed

    def _tick(self) -> None:
        if not self._active:
            return
        gpos = QCursor.pos()
        if gpos != self._last_global_cursor:
            self._last_global_cursor = gpos
            self._cur_vp = self._vp.mapFromGlobal(gpos)

        dx = self._cur_vp.x() - self._anchor_vp.x()
        dy = self._cur_vp.y() - self._anchor_vp.y()

        hsb = self._area.horizontalScrollBar()
        vsb = self._area.verticalScrollBar()
        allow_x = hsb is not None and hsb.maximum() > 0

        # Velocities are calibrated for a 16 ms frame. Bound jumps after stalls.
        now = time.monotonic()
        frames = min(3.0, (now - self._last_tick) / 0.016)
        self._last_tick = now
        vx = self._velocity_for_delta(dx) * frames if allow_x else 0.0
        vy = self._velocity_for_delta(dy) * frames

        if vx != 0.0 and vy != 0.0:
            shape = Qt.CursorShape.SizeAllCursor
        elif vx != 0.0:
            shape = Qt.CursorShape.SizeHorCursor
        elif vy != 0.0:
            shape = Qt.CursorShape.SizeVerCursor
        else:
            shape = Qt.CursorShape.SizeAllCursor if allow_x else Qt.CursorShape.SizeVerCursor
        if shape != self._last_cursor_shape:
            self._last_cursor_shape = shape
            self._vp.setCursor(shape)

        if hsb is not None and vx != 0.0:
            self._accum_x += vx
            step_x = int(self._accum_x)
            if step_x != 0:
                self._accum_x -= step_x
                hsb.setValue(hsb.value() + step_x)
        else:
            self._accum_x = 0.0

        if vsb is not None and vy != 0.0:
            self._accum_y += vy
            step_y = int(self._accum_y)
            if step_y != 0:
                self._accum_y -= step_y
                vsb.setValue(vsb.value() + step_y)
            if vy > 0 and self._near_bottom_cb is not None:
                if vsb.maximum() == 0 or vsb.value() >= vsb.maximum() - 180:
                    self._near_bottom_cb()
            elif vy < 0 and self._near_top_cb is not None and vsb.value() <= 120:
                self._near_top_cb()
        else:
            self._accum_y = 0.0


class _ReaderTaskSignals(QObject):
    finished = pyqtSignal(object, str)


class _ReaderTask(QRunnable):
    def __init__(self, work: Callable[[], Any]) -> None:
        super().__init__()
        self.work = work
        self.signals = _ReaderTaskSignals()
        self.error_exc: BaseException | None = None
        self.setAutoDelete(False)

    @pyqtSlot()
    def run(self) -> None:
        try:
            res = self.work()
        except Exception as exc:
            self.error_exc = exc
            self.signals.finished.emit(None, str(exc) or type(exc).__name__)
        else:
            self.signals.finished.emit(res, "")


class _VirtualPdfView(QAbstractScrollArea):
    """High-performance virtualized continuous multi-page PDF viewer with async rasterization & LRU cache."""

    current_page_changed = pyqtSignal(int)
    zoom_requested = pyqtSignal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._wheel_scroller = WheelScroller(self)
        self._page_sizes: list[tuple[float, float]] = []
        self._page_rects: list[tuple[int, int, int, int]] = []  # (y_top, x_off, w, h)
        self._page_bottoms: list[int] = []
        self._total_height = 0
        self._zoom = 1.0
        self._lens_mode = False
        self._current_page = 0
        self._last_vp_width = 0
        self._updating_scroll = False
        self._disposed = False
        self._generation = 0

        self._render_worker_fn: Callable[[int, int, bool], tuple[QImage, Any, list[TranslatedBlock]] | None] | None = None
        self._cache: OrderedDict[tuple[int, bool, int], QPixmap] = OrderedDict()
        self._in_flight: set[tuple[int, bool, int]] = set()
        self._active_tasks: set[_ReaderTask] = set()
        self._rlog: ReaderLogger | None = None

        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.viewport().setStyleSheet("background: transparent;")
        if vsb := self.verticalScrollBar():
            vsb.valueChanged.connect(self._on_scroll_value_changed)

    def set_logger(self, rlog: ReaderLogger | None) -> None:
        self._rlog = rlog

    def dispose(self) -> None:
        self._disposed = True
        self._generation += 1
        self._cache.clear()
        self._in_flight.clear()

    def set_document(
        self,
        page_sizes: list[tuple[float, float]],
        render_worker_fn: Callable[[int, int, bool], tuple[QImage, Any, list[TranslatedBlock]] | None],
        *,
        lens_mode: bool = False,
        zoom: float = 1.0,
        jump_to: int | None = None,
    ) -> None:
        self._generation += 1
        self._page_sizes = page_sizes
        self._render_worker_fn = render_worker_fn
        self._lens_mode = lens_mode
        self._zoom = max(0.10, min(2.5, float(zoom)))
        self._cache.clear()
        self._in_flight.clear()
        self._recompute_layout(preserve_page=False)
        if jump_to is not None:
            self.scroll_to_page(jump_to)
        else:
            self.viewport().update()

    def set_lens_mode(self, lens_mode: bool) -> None:
        if self._lens_mode == lens_mode:
            return
        self._lens_mode = lens_mode
        self._generation += 1
        self._in_flight.clear()
        self.viewport().update()

    def set_zoom(self, zoom: float) -> None:
        clamped = max(0.10, min(2.5, float(zoom)))
        if abs(clamped - self._zoom) < 0.01:
            return
        cur = self._current_page
        self._zoom = clamped
        self._generation += 1
        self._cache.clear()
        self._in_flight.clear()
        self._recompute_layout(preserve_page=False)
        self.scroll_to_page(cur)

    def invalidate_all(self) -> None:
        self._generation += 1
        self._cache.clear()
        self._in_flight.clear()
        self.viewport().update()

    def invalidate_page(self, page_index: int) -> None:
        self._generation += 1
        for k in [key for key in self._cache if key[0] == page_index]:
            self._cache.pop(k, None)
        self._in_flight = {key for key in self._in_flight if key[0] != page_index}
        self.viewport().update()

    def scroll_to_page(self, page_index: int) -> None:
        if not self._page_rects:
            return
        clamped = max(0, min(len(self._page_rects) - 1, int(page_index)))
        self._current_page = clamped
        y_top = self._page_rects[clamped][0]
        if vsb := self.verticalScrollBar():
            self._updating_scroll = True
            try:
                vsb.setValue(max(0, y_top - 10))
            finally:
                self._updating_scroll = False
        self.viewport().update()

    def _recompute_layout(self, *, preserve_page: bool = True) -> None:
        vp = self.viewport()
        vp_w = max(320, vp.width() if vp is not None else 700)
        vp_h = max(200, vp.height() if vp is not None else 600)
        self._last_vp_width = vp_w

        saved_page = self._current_page
        base_fit_w = max(280, vp_w - 40)
        target_w = max(80, round(base_fit_w * self._zoom))
        spacing = max(6, round(16 * min(1.0, self._zoom)))
        y = 14
        rects: list[tuple[int, int, int, int]] = []
        bottoms: list[int] = []
        max_w = target_w
        for pw, ph in self._page_sizes:
            ratio = (ph / pw) if pw > 0 else 1.414
            slot_h = max(60, round(target_w * ratio))
            x_off = max(12, (vp_w - target_w) // 2)
            rects.append((y, x_off, target_w, slot_h))
            bottom = y + slot_h
            bottoms.append(bottom)
            y = bottom + spacing
            max_w = max(max_w, target_w + 24)

        self._page_rects = rects
        self._page_bottoms = bottoms
        self._total_height = y + 12

        if vsb := self.verticalScrollBar():
            self._updating_scroll = True
            try:
                vsb.setRange(0, max(0, self._total_height - vp_h))
                vsb.setPageStep(vp_h)
                vsb.setSingleStep(52)
                if preserve_page and rects and 0 <= saved_page < len(rects):
                    vsb.setValue(max(0, rects[saved_page][0] - 10))
            finally:
                self._updating_scroll = False
        if hsb := self.horizontalScrollBar():
            hsb.setRange(0, max(0, max_w - vp_w))
            hsb.setPageStep(vp_w)
            hsb.setSingleStep(36)

    def resizeEvent(self, e: QResizeEvent | None) -> None:
        super().resizeEvent(e)
        vp = self.viewport()
        if vp is not None and abs(vp.width() - self._last_vp_width) > 4:
            self._cache.clear()
            self._in_flight.clear()
            self._generation += 1
            self._recompute_layout(preserve_page=True)
        elif vp is not None:
            if vsb := self.verticalScrollBar():
                vsb.setRange(0, max(0, self._total_height - vp.height()))
                vsb.setPageStep(vp.height())

    def wheelEvent(self, e: QWheelEvent | None) -> None:  # type: ignore[override]
        if e is None:
            return
        dy = e.angleDelta().y() or e.pixelDelta().y()
        if e.modifiers() & Qt.KeyboardModifier.ControlModifier:
            if dy != 0:
                self.zoom_requested.emit(1 if dy > 0 else -1)
            e.accept()
            return
        vsb = self.verticalScrollBar()
        if vsb is not None and self._wheel_scroller.scroll(e, max(48, vsb.singleStep() * 2)):
            return
        super().wheelEvent(e)

    def _on_scroll_value_changed(self, _value: int = 0) -> None:
        self.viewport().update()
        if self._updating_scroll or not self._page_bottoms:
            return
        vsb = self.verticalScrollBar()
        vp = self.viewport()
        if vsb is None or vp is None:
            return
        probe_y = vsb.value() + min(120, max(28, vp.height() // 4))
        idx = min(len(self._page_rects) - 1, max(0, bisect_left(self._page_bottoms, probe_y)))
        if idx != self._current_page:
            self._current_page = idx
            self.current_page_changed.emit(idx)

    def _schedule_page_render(self, page_idx: int, width_px: int) -> None:
        if self._disposed or self._render_worker_fn is None:
            return
        lens_flag = self._lens_mode
        cache_key = (page_idx, lens_flag, width_px)
        if cache_key in self._cache or cache_key in self._in_flight:
            return
        self._in_flight.add(cache_key)
        gen = self._generation
        worker_fn = self._render_worker_fn
        started_at = time.monotonic()

        task = _ReaderTask(lambda: worker_fn(page_idx, width_px, lens_flag))

        def done(res: object, err: str) -> None:
            self._active_tasks.discard(task)
            self._in_flight.discard(cache_key)
            if self._disposed or gen != self._generation:
                return
            if err or not isinstance(res, tuple) or len(res) != 3:
                if self._rlog is not None:
                    self._rlog.error(
                        "Reader.Render",
                        f"failed unit={page_idx} error={sanitize_error(task.error_exc or err or 'RenderError')}",
                        exc=task.error_exc,
                    )
                return
            qimg, pil_img, lens_blocks = res
            if not isinstance(qimg, QImage) or qimg.isNull():
                if self._rlog is not None:
                    self._rlog.error("Reader.Render", f"failed unit={page_idx} error=NullImageError")
                return
            if lens_flag and lens_blocks and pil_img is not None:
                pm = render_lens_pixmap(
                    pil_img,
                    lens_blocks,
                    style=LensStyle(render_quality="standard"),
                )
            else:
                pm = QPixmap.fromImage(qimg)
            if pm.isNull():
                if self._rlog is not None:
                    self._rlog.error("Reader.Render", f"failed unit={page_idx} error=NullPixmapError")
                return
            if pm.width() != width_px:
                pm = pm.scaledToWidth(width_px, Qt.TransformationMode.SmoothTransformation)
            self._cache[cache_key] = pm
            while len(self._cache) > 12:
                self._cache.popitem(last=False)
            elapsed_ms = int((time.monotonic() - started_at) * 1000)
            if self._rlog is not None and elapsed_ms >= 1500:
                self._rlog.warning("Reader.Render", f"slow pdf_page unit={page_idx} elapsed_ms={elapsed_ms}")
            self.viewport().update()

        task.signals.finished.connect(done)
        self._active_tasks.add(task)
        pool = QThreadPool.globalInstance()
        if pool is not None:
            pool.start(task)
        else:
            task.run()

    def paintEvent(self, event: QPaintEvent | None) -> None:  # type: ignore[override]
        vp = self.viewport()
        if vp is None:
            return
        painter = QPainter(vp)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        if not self._page_rects:
            painter.end()
            return

        vsb = self.verticalScrollBar()
        hsb = self.horizontalScrollBar()
        scroll_y = vsb.value() if vsb is not None else 0
        scroll_x = hsb.value() if hsb is not None else 0
        vp_h = vp.height()

        first_idx = max(0, bisect_left(self._page_bottoms, scroll_y - 20))
        dark = isDarkTheme()
        card_bg = QColor("#23252a" if dark else "#f4f4f6")
        border_col = QColor(255, 255, 255, 28) if dark else QColor(0, 0, 0, 32)
        text_col = QColor("#a1a1aa" if dark else "#52525b")

        visible_indices: list[int] = []
        for idx in range(first_idx, len(self._page_rects)):
            y_top, x_off, w, h = self._page_rects[idx]
            if y_top > scroll_y + vp_h + 20:
                break
            visible_indices.append(idx)
            draw_rect = QRect(x_off - scroll_x, y_top - scroll_y, w, h)
            cache_key = (idx, self._lens_mode, w)
            if pm := self._cache.get(cache_key):
                self._cache.move_to_end(cache_key)
                painter.drawPixmap(draw_rect.topLeft(), pm)
            else:
                painter.fillRect(draw_rect, card_bg)
                painter.setPen(text_col)
                painter.drawText(draw_rect, Qt.AlignmentFlag.AlignCenter, f"Page {idx + 1}\nRendering…")
                self._schedule_page_render(idx, w)
            painter.setPen(border_col)
            painter.drawRect(draw_rect)

        if visible_indices:
            nxt = visible_indices[-1] + 1
            if nxt < len(self._page_rects):
                self._schedule_page_render(nxt, self._page_rects[nxt][2])
            prv = visible_indices[0] - 1
            if prv >= 0:
                self._schedule_page_render(prv, self._page_rects[prv][2])

        painter.end()


class _ReaderTextPane(DictionaryTextEdit):
    """Read-only dictionary-enabled continuous text pane with centered max width, highlights, and edit hooks."""

    highlight_requested = pyqtSignal(str, int, int, int, int, str)  # color, unit_idx, block_idx, start, end, text
    vocabulary_requested = pyqtSignal(str, str)
    blocks_changed = pyqtSignal(object)
    read_requested = pyqtSignal()
    card_requested = pyqtSignal(str, int)
    card_search_requested = pyqtSignal(str)
    quote_note_requested = pyqtSignal(str, int)
    edit_paragraph_requested = pyqtSignal(int, int)  # unit_idx, block_idx
    retranslate_paragraph_requested = pyqtSignal(int, int, str)  # unit_idx, block_idx, engine
    refine_retranslate_requested = pyqtSignal(int, object, object)  # unit, blocks, sentence indices
    near_top = pyqtSignal()
    near_bottom = pyqtSignal()
    zoom_requested = pyqtSignal(int)

    def __init__(
        self,
        *,
        is_translated_pane: bool = False,
        engine_names_fn: Callable[[], list[str]] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._is_translated_pane = is_translated_pane
        self.highlight_language = ""
        self._engine_names_fn = engine_names_fn
        self._max_col_width = 780
        self._loaded_units: list[int] = []
        self._unit_spans: list[tuple[int, int, int]] = []  # (unit_idx, doc_start, doc_end)
        self._block_spans: list[tuple[int, int, int, int]] = []  # (unit_idx, block_idx, start, end)
        self._block_texts: dict[tuple[int, int], str] = {}
        self._layers: dict[str, list[QTextEdit.ExtraSelection]] = {}
        self._sentences: dict[tuple[int, int], list[tuple[int, int, str]]] = {}
        self._custom_highlight_entries: list[tuple[str, QTextEdit.ExtraSelection]] = []
        self._custom_highlights: list[QTextEdit.ExtraSelection] = []
        self._last_read_target: tuple[int, int] | None = None
        self._last_read_opacity: float = 0.0
        self._last_read_hold_timer = QTimer(self)
        self._last_read_hold_timer.setSingleShot(True)
        self._last_read_hold_timer.timeout.connect(self._start_last_read_fade)
        self._last_read_anim = QVariantAnimation(self)
        self._last_read_anim.setDuration(850)
        self._last_read_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._last_read_anim.valueChanged.connect(self._on_last_read_opacity)
        self._last_read_anim.finished.connect(self._on_last_read_fade_done)

        self.setReadOnly(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setViewportMargins(0, 0, 0, 0)
        if sb := self.verticalScrollBar():
            sb.valueChanged.connect(self._check_scroll_edges)

    def set_max_column_width(self, width: int) -> None:
        self._max_col_width = max(140, int(width))
        self._update_centered_margins()

    def _update_centered_margins(self) -> None:
        doc = self.document()
        vp = self.viewport()
        if doc is None or vp is None or vp.width() < 40:
            return
        avail = max(320, vp.width())
        side = float(max(20, (avail - self._max_col_width) // 2))
        root = doc.rootFrame()
        fmt: QTextFrameFormat = root.frameFormat()
        if (
            abs(fmt.leftMargin() - side) > 0.5
            or abs(fmt.rightMargin() - side) > 0.5
            or abs(fmt.topMargin() - 14.0) > 0.5
            or abs(fmt.bottomMargin() - 40.0) > 0.5
        ):
            fmt.setLeftMargin(side)
            fmt.setRightMargin(side)
            fmt.setTopMargin(14.0)
            fmt.setBottomMargin(40.0)
            root.setFrameFormat(fmt)

    def resizeEvent(self, e: QResizeEvent | None) -> None:
        super().resizeEvent(e)
        self._update_centered_margins()

    def wheelEvent(self, e: QWheelEvent | None) -> None:  # type: ignore[override]
        self._cancel_hold()
        if e is None:
            return
        dy = e.angleDelta().y() or e.pixelDelta().y()
        if e.modifiers() & Qt.KeyboardModifier.ControlModifier:
            if dy != 0:
                self.zoom_requested.emit(1 if dy > 0 else -1)
            e.accept()
            return
        sb = self.verticalScrollBar()
        if dy < 0 and (sb is None or sb.maximum() == 0 or sb.value() >= sb.maximum() - 4):
            self.near_bottom.emit()
        elif dy > 0 and (sb is None or sb.value() <= 4):
            self.near_top.emit()
        if sb is not None and self._wheel_scroller.scroll(e, sb.singleStep() * QApplication.wheelScrollLines()):
            return
        super().wheelEvent(e)

    def _check_scroll_edges(self, value: int) -> None:
        sb = self.verticalScrollBar()
        if sb is None or sb.maximum() <= 0:
            return
        if value >= sb.maximum() - 180:
            self.near_bottom.emit()
        elif value <= 120:
            self.near_top.emit()

    def set_blocks(
        self,
        unit_index: int,
        blocks: list[tuple[int, str, str]],
        *,
        highlights: Sequence[ReaderHighlight] = (),
        images: Sequence[tuple[str, bytes]] = (),
        font_family: str = "",
        font_size: int = 15,
        line_height: float = 1.65,
        max_col_width: int = 780,
    ) -> None:
        """Reset the continuous stream cleanly starting at *unit_index*."""
        self.clear_last_read_marker()
        self._loaded_units.clear()
        self._unit_spans.clear()
        self._block_spans.clear()
        self._block_texts.clear()
        self._custom_highlight_entries.clear()
        self._custom_highlights.clear()
        self._layers.clear()
        self._sentences.clear()
        self._max_col_width = max(140, int(max_col_width))

        self.blockSignals(True)
        self.clear()
        if font_family:
            f = self.font()
            f.setFamily(font_family)
            self.setFont(f)
        f = self.font()
        f.setPointSize(max(4, int(font_size)))
        self.setFont(f)
        self.blockSignals(False)
        self._update_centered_margins()

        self.append_unit(
            unit_index,
            blocks,
            highlights=highlights,
            images=images,
            separator_label="",
            font_size=font_size,
            line_height=line_height,
        )

    def _insert_unit_content(
        self,
        cursor: QTextCursor,
        unit_index: int,
        blocks: list[tuple[int, str, str]],
        *,
        images: Sequence[tuple[str, bytes]],
        font_size: int,
        line_height: float,
    ) -> tuple[int, int, list[tuple[int, int, int, int]]]:
        doc = self.document()
        unit_start = cursor.position()
        inserted_blocks: list[tuple[int, int, int, int]] = []
        has_any = False

        if images and doc is not None:
            target_w = max(80, min(self._max_col_width, self.viewport().width() - 60))
            for img_key, img_bytes in images:
                qimg = QImage.fromData(img_bytes)
                if qimg.isNull():
                    continue
                if qimg.width() > target_w:
                    qimg = qimg.scaledToWidth(target_w, Qt.TransformationMode.SmoothTransformation)
                doc.addResource(QTextDocument.ResourceType.ImageResource, QUrl(img_key), qimg)
                if has_any:
                    cursor.insertBlock()
                bf_img = cursor.blockFormat()
                bf_img.setAlignment(Qt.AlignmentFlag.AlignCenter)
                bf_img.setTopMargin(6.0)
                bf_img.setBottomMargin(10.0)
                cursor.setBlockFormat(bf_img)
                img_fmt = QTextImageFormat()
                img_fmt.setName(img_key)
                img_fmt.setWidth(float(qimg.width()))
                img_fmt.setHeight(float(qimg.height()))
                cursor.insertImage(img_fmt)
                has_any = True

        for block_index, text, tag in blocks:
            if has_any:
                cursor.insertBlock()
            bf = cursor.blockFormat()
            bf.setAlignment(Qt.AlignmentFlag.AlignLeft)
            bf.setTopMargin(0.0)
            bf.setLineHeight(max(100.0, float(line_height) * 100.0), 1)
            bf.setBottomMargin(10.0)
            cursor.setBlockFormat(bf)

            cf = QTextCharFormat()
            if tag.startswith("h"):
                cf.setFontWeight(700)
                cf.setFontPointSize(max(5.0, float(font_size) + (4.0 if tag == "h1" else 2.0)))
            else:
                cf.setFontWeight(400)
                cf.setFontPointSize(max(4.0, float(font_size)))
            start_pos = cursor.position()
            cursor.insertText(text, cf)
            end_pos = cursor.position()
            inserted_blocks.append((unit_index, block_index, start_pos, end_pos))
            self._block_texts[(unit_index, block_index)] = text
            has_any = True

        unit_end = cursor.position()
        return unit_start, unit_end, inserted_blocks

    def _add_unit_highlights(self, unit_start: int, highlights: Sequence[ReaderHighlight]) -> None:
        doc = self.document()
        if doc is None or not highlights:
            return
        existing_ids = {hid for hid, _ in self._custom_highlight_entries}
        for hl in highlights:
            if hl.id in existing_ids or hl.target_lang not in ("*", self.highlight_language):
                continue
            abs_start = unit_start + hl.start_offset
            abs_end = unit_start + hl.end_offset
            if hl.start_offset >= 0 and abs_end > abs_start and abs_end <= doc.characterCount():
                sel = QTextEdit.ExtraSelection()
                sel.cursor = QTextCursor(doc)
                sel.cursor.setPosition(abs_start)
                sel.cursor.setPosition(abs_end, QTextCursor.MoveMode.KeepAnchor)
                if sel.cursor.selectedText().replace("\u2029", "\n").strip() != hl.selected_text:
                    # A revised translation can move the quote. Only relocate an unambiguous match.
                    text = self._block_texts.get((hl.unit_index, hl.block_index), "")
                    if not hl.selected_text or text.count(hl.selected_text) != 1:
                        continue
                    start = next(s for u, b, s, _ in self._block_spans if (u, b) == (hl.unit_index, hl.block_index))
                    start += len(text[:text.index(hl.selected_text)].encode("utf-16-le")) // 2
                    sel.cursor.setPosition(start)
                    sel.cursor.setPosition(start + len(hl.selected_text.encode("utf-16-le")) // 2,
                                           QTextCursor.MoveMode.KeepAnchor)
                sel.format.setBackground(_HIGHLIGHT_RGBA.get(hl.color, _HIGHLIGHT_RGBA["yellow"]))
                self._custom_highlight_entries.append((hl.id, sel))
                existing_ids.add(hl.id)
        self._custom_highlights = [sel for _, sel in self._custom_highlight_entries]

    def append_unit(
        self,
        unit_index: int,
        blocks: list[tuple[int, str, str]],
        *,
        highlights: Sequence[ReaderHighlight] = (),
        images: Sequence[tuple[str, bytes]] = (),
        separator_label: str = "",
        font_size: int = 15,
        line_height: float = 1.65,
    ) -> None:
        """Append *unit_index* cleanly into the continuous stream without resetting scroll."""
        if unit_index in self._loaded_units:
            return
        sb = self.verticalScrollBar()
        prev_scroll = sb.value() if sb is not None and self._loaded_units else 0

        doc = self.document()
        if doc is None:
            return
        cursor = QTextCursor(doc)
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.beginEditBlock()

        if self._loaded_units:
            cursor.insertBlock()
            if separator_label:
                sep_bf = cursor.blockFormat()
                sep_bf.setAlignment(Qt.AlignmentFlag.AlignCenter)
                sep_bf.setTopMargin(14.0)
                sep_bf.setBottomMargin(14.0)
                cursor.setBlockFormat(sep_bf)
                sep_cf = QTextCharFormat()
                sep_cf.setFontPointSize(max(9.0, float(font_size) - 3.0))
                sep_cf.setForeground(QColor("#888888"))
                cursor.insertText(f"———  {separator_label}  ———", sep_cf)
                cursor.insertBlock()

        unit_start, unit_end, new_spans = self._insert_unit_content(
            cursor,
            unit_index,
            blocks,
            images=images,
            font_size=font_size,
            line_height=line_height,
        )
        cursor.endEditBlock()
        self._update_centered_margins()

        self._loaded_units.append(unit_index)
        self._unit_spans.append((unit_index, unit_start, unit_end))
        self._block_spans.extend(new_spans)
        self._add_unit_highlights(unit_start, highlights)

        self.blocks_changed.emit(new_spans)
        self.setExtraSelections([])
        if sb is not None and len(self._loaded_units) > 1:
            sb.setValue(prev_scroll)

    def prepend_unit(
        self,
        unit_index: int,
        blocks: list[tuple[int, str, str]],
        *,
        highlights: Sequence[ReaderHighlight] = (),
        images: Sequence[tuple[str, bytes]] = (),
        separator_label: str = "",
        font_size: int = 15,
        line_height: float = 1.65,
    ) -> None:
        """Prepend an earlier *unit_index* smoothly above existing units without jumping the view."""
        if unit_index in self._loaded_units:
            return
        doc = self.document()
        if doc is None:
            return
        sb = self.verticalScrollBar()
        prev_scroll = sb.value() if sb is not None else 0
        old_chars = doc.characterCount()
        old_height = doc.size().height()

        cursor = QTextCursor(doc)
        cursor.setPosition(0)
        cursor.beginEditBlock()
        unit_start, unit_end, new_spans = self._insert_unit_content(
            cursor,
            unit_index,
            blocks,
            images=images,
            font_size=font_size,
            line_height=line_height,
        )
        if self._loaded_units:
            cursor.insertBlock()
            if separator_label:
                sep_bf = cursor.blockFormat()
                sep_bf.setAlignment(Qt.AlignmentFlag.AlignCenter)
                sep_bf.setTopMargin(14.0)
                sep_bf.setBottomMargin(14.0)
                cursor.setBlockFormat(sep_bf)
                sep_cf = QTextCharFormat()
                sep_cf.setFontPointSize(max(9.0, float(font_size) - 3.0))
                sep_cf.setForeground(QColor("#888888"))
                cursor.insertText(f"———  {separator_label}  ———", sep_cf)
                cursor.insertBlock()
        cursor.endEditBlock()
        self._update_centered_margins()

        delta_chars = doc.characterCount() - old_chars
        self._loaded_units.insert(0, unit_index)
        self._unit_spans = [
            (unit_index, unit_start, unit_end),
            *((u, s + delta_chars, e + delta_chars) for u, s, e in self._unit_spans),
        ]
        self._block_spans = [
            *new_spans,
            *((u, b, s + delta_chars, e + delta_chars) for u, b, s, e in self._block_spans),
        ]
        self._add_unit_highlights(unit_start, highlights)
        self.blocks_changed.emit(new_spans)
        self.setExtraSelections([])

        if sb is not None:
            added_h = max(0, round(doc.size().height() - old_height))
            sb.setValue(prev_scroll + added_h)

    def show_last_read_marker(self, unit_idx: int, block_idx: int, *, hold_ms: int = 3000) -> None:
        """Display a refined bookmark band and 'Last read' ribbon anchored to *(unit_idx, block_idx)*."""
        self._last_read_hold_timer.stop()
        self._last_read_anim.stop()
        self._last_read_target = (int(unit_idx), int(block_idx))
        self._last_read_opacity = 1.0
        if vp := self.viewport():
            vp.update()
        self._last_read_hold_timer.start(max(400, int(hold_ms)))

    def clear_last_read_marker(self) -> None:
        self._last_read_hold_timer.stop()
        self._last_read_anim.stop()
        had = self._last_read_target is not None or self._last_read_opacity > 0.0
        self._last_read_target = None
        self._last_read_opacity = 0.0
        if had and (vp := self.viewport()) is not None:
            vp.update()

    def _start_last_read_fade(self) -> None:
        if self._last_read_target is None:
            return
        self._last_read_anim.stop()
        self._last_read_anim.setStartValue(1.0)
        self._last_read_anim.setEndValue(0.0)
        self._last_read_anim.start()

    def _on_last_read_opacity(self, value: object) -> None:
        try:
            self._last_read_opacity = max(0.0, min(1.0, float(value)))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            self._last_read_opacity = 0.0
        if vp := self.viewport():
            vp.update()

    def _on_last_read_fade_done(self) -> None:
        if self._last_read_opacity <= 0.01:
            self._last_read_target = None
            self._last_read_opacity = 0.0
            if vp := self.viewport():
                vp.update()

    def paintEvent(self, event: QPaintEvent | None) -> None:
        super().paintEvent(event)
        if self._last_read_target is None or self._last_read_opacity <= 0.01:
            return
        doc = self.document()
        vp = self.viewport()
        if doc is None or vp is None:
            return
        span = next(
            ((s, e) for u, b, s, e in self._block_spans if (u, b) == self._last_read_target),
            None,
        )
        if span is None:
            return
        max_pos = max(0, doc.characterCount() - 1)
        cur_s = QTextCursor(doc)
        cur_s.setPosition(max(0, min(max_pos, span[0])))
        cur_e = QTextCursor(doc)
        cur_e.setPosition(max(0, min(max_pos, max(span[0], span[1] - 1))))
        r_start = self.cursorRect(cur_s)
        r_end = self.cursorRect(cur_e)
        top_y = float(min(r_start.top(), r_end.top()))
        bot_y = float(max(r_start.bottom(), r_end.bottom()))
        if bot_y < -20.0 or top_y > vp.height() + 20.0:
            return

        root_fmt = doc.rootFrame().frameFormat()
        left_margin = float(root_fmt.leftMargin())
        right_margin = float(root_fmt.rightMargin())
        band_left = max(8.0, left_margin - 14.0)
        band_right = min(float(vp.width()) - 8.0, float(vp.width()) - right_margin + 14.0)
        if band_right <= band_left + 40.0:
            band_left = 8.0
            band_right = float(vp.width()) - 8.0

        band_top = max(2.0, top_y - 6.0)
        band_bottom = bot_y + 6.0
        band_rect = QRectF(band_left, band_top, band_right - band_left, max(20.0, band_bottom - band_top))

        accent = themeColor()
        alpha_scale = self._last_read_opacity
        dark = isDarkTheme()

        painter = QPainter(vp)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # 1. Soft rounded reading band wash + crisp hairline border
        fill_col = QColor(accent)
        fill_col.setAlpha(round((28 if dark else 18) * alpha_scale))
        border_col = QColor(accent)
        border_col.setAlpha(round((80 if dark else 65) * alpha_scale))
        painter.setBrush(fill_col)
        painter.setPen(QPen(border_col, 1.0))
        painter.drawRoundedRect(band_rect, 8.0, 8.0)

        # 2. Solid left bookmark rail
        rail_col = QColor(accent)
        rail_col.setAlpha(round(235 * alpha_scale))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(rail_col)
        rail_rect = QRectF(band_rect.left() + 1.0, band_rect.top() + 4.0, 3.5, max(12.0, band_rect.height() - 8.0))
        painter.drawRoundedRect(rail_rect, 1.75, 1.75)

        # 3. Floating 'Last read' ribbon pill tucked on the top-right border (or bottom-right if flush at top)
        pill_font = QFont(self.font())
        pill_font.setPointSizeF(8.5)
        pill_font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(pill_font)
        fm = QFontMetricsF(pill_font)
        label = "Last read"
        pill_h = 18.0
        pill_w = fm.horizontalAdvance(label) + 22.0
        pill_x = max(band_rect.left() + 12.0, band_rect.right() - pill_w - 10.0)
        if band_rect.top() >= pill_h + 4.0:
            pill_y = band_rect.top() - (pill_h * 0.5)
        else:
            pill_y = min(float(vp.height()) - pill_h - 4.0, band_rect.bottom() - (pill_h * 0.5))
        pill_rect = QRectF(pill_x, pill_y, pill_w, pill_h)

        pill_bg = QColor(accent)
        pill_bg.setAlpha(round(235 * alpha_scale))
        painter.setBrush(pill_bg)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(pill_rect, pill_h * 0.5, pill_h * 0.5)

        lum = 0.299 * accent.red() + 0.587 * accent.green() + 0.114 * accent.blue()
        text_col = QColor("#111111" if lum > 150 else "#ffffff")
        text_col.setAlpha(round(255 * alpha_scale))
        # Tiny bookmark dot inside the pill
        painter.setBrush(text_col)
        painter.drawEllipse(QRectF(pill_rect.left() + 7.5, pill_rect.center().y() - 2.25, 4.5, 4.5))
        painter.setPen(text_col)
        text_rect = QRectF(pill_rect.left() + 15.0, pill_rect.top(), pill_rect.width() - 19.0, pill_rect.height())
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, label)

        painter.end()

    def setExtraSelections(self, selections: list[QTextEdit.ExtraSelection]) -> None:  # type: ignore[override]
        self.set_layer("dictionary", selections)

    def set_layer(self, name: str, selections: list[QTextEdit.ExtraSelection]) -> None:
        self._layers[name] = selections
        super().setExtraSelections(self._custom_highlights + [s for layer in self._layers.values() for s in layer])

    def mark_range(self, layer: str, start: int, end: int) -> None:
        mark = QTextEdit.ExtraSelection()
        mark.cursor = QTextCursor(self.document())
        mark.cursor.setPosition(start)
        mark.cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
        color = themeColor()
        color.setAlpha(60)
        mark.format.setBackground(color)
        self.set_layer(layer, [mark])

    def _reapply_all_selections(self) -> None:
        self._custom_highlights = [sel for _, sel in self._custom_highlight_entries]
        super().setExtraSelections(self._custom_highlights + [s for layer in self._layers.values() for s in layer])

    def recolor_highlight(self, highlight_id: str, color: str) -> bool:
        updated = False
        rgba = _HIGHLIGHT_RGBA.get(color, _HIGHLIGHT_RGBA["yellow"])
        for hid, sel in self._custom_highlight_entries:
            if hid == highlight_id:
                sel.format.setBackground(rgba)
                updated = True
        if updated:
            self._reapply_all_selections()
        return updated

    def remove_highlight(self, highlight_id: str) -> bool:
        kept = [(hid, sel) for hid, sel in self._custom_highlight_entries if hid != highlight_id]
        if len(kept) == len(self._custom_highlight_entries):
            return False
        self._custom_highlight_entries = kept
        self._reapply_all_selections()
        return True

    def find_highlight_span(self, hl: ReaderHighlight) -> tuple[int, int] | None:
        doc = self.document()
        span = next((s for s in self._unit_spans if s[0] == hl.unit_index), None)
        if doc is None or span is None:
            return None
        _u, unit_start, _unit_end = span
        abs_start = unit_start + hl.start_offset
        abs_end = unit_start + hl.end_offset
        if hl.start_offset >= 0 and abs_end > abs_start and abs_end <= doc.characterCount():
            cur = QTextCursor(doc)
            cur.setPosition(abs_start)
            cur.setPosition(abs_end, QTextCursor.MoveMode.KeepAnchor)
            if cur.selectedText().replace("\u2029", "\n").strip() == hl.selected_text:
                return (abs_start, abs_end)

        needle = hl.selected_text.strip()
        if not needle:
            return None
        block_text = self._block_texts.get((hl.unit_index, hl.block_index), "")
        if block_text.count(needle) == 1:
            b_start = next(
                (s for u, b, s, _ in self._block_spans if (u, b) == (hl.unit_index, hl.block_index)),
                None,
            )
            if b_start is not None:
                rel = len(block_text[: block_text.index(needle)].encode("utf-16-le")) // 2
                nlen = len(needle.encode("utf-16-le")) // 2
                return (b_start + rel, b_start + rel + nlen)

        unit_hits: list[tuple[int, int]] = []
        for u, b, b_start, _ in self._block_spans:
            if u != hl.unit_index:
                continue
            bt = self._block_texts.get((u, b), "")
            if needle in bt:
                if bt.count(needle) > 1:
                    return None
                rel = len(bt[: bt.index(needle)].encode("utf-16-le")) // 2
                nlen = len(needle.encode("utf-16-le")) // 2
                unit_hits.append((b_start + rel, b_start + rel + nlen))
        return unit_hits[0] if len(unit_hits) == 1 else None

    def sentences(self, unit: int, block: int, start: int) -> list[tuple[int, int, str]]:
        """Return absolute QTextCursor offsets, even for supplementary characters."""
        key = (unit, block)
        if key not in self._sentences:
            text = self._block_texts[key]
            spans = []
            pos = offset = 0
            for left, right, sentence in split_sentences(text):
                offset += len(text[pos:left].encode("utf-16-le")) // 2
                end = offset + len(text[left:right].encode("utf-16-le")) // 2
                spans.append((offset, end, sentence))
                pos, offset = right, end
            self._sentences[key] = spans
        return [(start + a, start + b, text) for a, b, text in self._sentences[key]]

    def highlight_words(
        self, words: dict[str, str], added: list[tuple[int, int, int, int]] | None = None,
    ) -> None:
        marks = list(self._layers.get("words", [])) if added is not None else []
        if words:
            # Require word boundaries only for scripts that normally separate words.
            terms = []
            for term in sorted(words, key=len, reverse=True):
                escaped = re.escape(term)
                if re.search(r"[\u3040-\u30ff\u3400-\u9fff\u0e00-\u0e7f]", term):
                    terms.append(escaped)
                else:
                    terms.append(r"(?<!\w)" + escaped + r"(?!\w)")
            pattern = re.compile("|".join(terms), re.IGNORECASE)
            for unit, block, start, _ in (self._block_spans if added is None else added):
                text = self._block_texts[unit, block]
                offset = start
                last = 0
                for match in pattern.finditer(text):
                    state = words.get(match.group().lower())
                    if not state:
                        continue
                    offset += len(text[last:match.start()].encode("utf-16-le")) // 2
                    mark = QTextEdit.ExtraSelection()
                    mark.cursor = QTextCursor(self.document())
                    mark.cursor.setPosition(offset)
                    offset += len(match.group().encode("utf-16-le")) // 2
                    last = match.end()
                    mark.cursor.setPosition(offset, QTextCursor.MoveMode.KeepAnchor)
                    mark.format.setUnderlineStyle(QTextCharFormat.UnderlineStyle.SingleUnderline)
                    mark.format.setUnderlineColor(QColor(WORD_COLORS[state]))
                    marks.append(mark)
        self.set_layer("words", marks)

    def match_sentence(self, pos: int, other: _ReaderTextPane) -> None:
        other.set_layer("match", [])
        for unit, block, start, end in self._block_spans:
            if not start <= pos < end:
                continue
            spans = self.sentences(unit, block, start)
            index = next((i for i, (a, b, _) in enumerate(spans) if a <= pos < b), None)
            if index is None:
                return
            for u, k, left, right in other._block_spans:
                if (u, k) == (unit, block):
                    targets = other.sentences(u, k, left)
                    if len(targets) == len(spans):
                        left, right, _ = targets[index]
                    other.mark_range("match", left, right)
                    return
            return

    def unit_and_block_at_pos(self, pos: int) -> tuple[int, int]:
        for unit_idx, blk_idx, start, end in self._block_spans:
            if start <= pos <= end:
                return (unit_idx, blk_idx)
        for unit_idx, u_start, u_end in self._unit_spans:
            if u_start <= pos <= u_end:
                return (unit_idx, 0)
        if self._block_spans:
            return (self._block_spans[-1][0], self._block_spans[-1][1])
        return (self._loaded_units[0] if self._loaded_units else 0, 0)

    def unit_local_offsets(self, unit_index: int, doc_start: int, doc_end: int) -> tuple[int, int]:
        for u_idx, u_start, _u_end in self._unit_spans:
            if u_idx == unit_index:
                return (max(0, doc_start - u_start), max(0, doc_end - u_start))
        return (doc_start, doc_end)

    def sentence_for_word(self, pos: int) -> str:
        key = self.unit_and_block_at_pos(pos)
        return self._block_texts.get(key, "")

    def visible_block_indices(self, unit_index: int) -> list[int]:
        """Return block indices in *unit_index* currently intersecting the viewport."""
        doc = self.document()
        vp = self.viewport()
        if doc is None or vp is None or not self._block_spans:
            return []
        vp_h = max(1, vp.height())
        max_pos = max(0, doc.characterCount() - 1)
        visible: list[int] = []
        for u_idx, b_idx, start, end in self._block_spans:
            if u_idx != unit_index:
                continue
            cur_s = QTextCursor(doc)
            cur_s.setPosition(min(start, max_pos))
            cur_e = QTextCursor(doc)
            cur_e.setPosition(min(end, max_pos))
            r_top = self.cursorRect(cur_s).top()
            r_bot = self.cursorRect(cur_e).bottom()
            if r_bot >= 0 and r_top <= vp_h:
                visible.append(b_idx)
        return visible

    def selected_unit_and_blocks(self) -> tuple[int, list[int], dict[int, set[int]]] | None:
        """Map selection offsets to sentence positions, even when text repeats."""
        cur = self.textCursor()
        if not cur.hasSelection():
            return None
        unit = None
        selected: dict[int, set[int]] = {}
        for u, block, start, end in self._block_spans:
            if start >= cur.selectionEnd() or end <= cur.selectionStart():
                continue
            if unit is not None and u != unit:
                return None
            text = self._block_texts[(u, block)]
            # QTextCursor counts UTF-16 code units, Python counts code points.
            encoded = text.encode("utf-16-le")
            left = len(encoded[:2 * max(0, cur.selectionStart() - start)].decode("utf-16-le", "ignore"))
            right = len(encoded[:2 * (cur.selectionEnd() - start)].decode("utf-16-le", "ignore"))
            hits = {i for i, (a, b, _) in enumerate(split_sentences(text)) if a < right and b > left}
            if hits:
                unit = u
                selected[block] = hits
        return (unit, list(selected), selected) if unit is not None else None

    def top_anchor(self) -> tuple[int, int, float]:
        """Return ``(unit_index, block_index, fraction)`` at the top reading line of the viewport."""
        doc = self.document()
        if doc is None or not self._unit_spans:
            return (self._loaded_units[0] if self._loaded_units else 0, 0, 0.0)
        max_pos = max(0, doc.characterCount() - 1)
        active_unit = self._unit_spans[0][0]
        for unit_idx, u_start, _u_end in self._unit_spans:
            cur = QTextCursor(doc)
            cur.setPosition(min(u_start, max_pos))
            if self.cursorRect(cur).top() <= 56:
                active_unit = unit_idx
            else:
                break

        active_block = 0
        frac = 0.0
        for unit_idx, blk_idx, start, end in self._block_spans:
            if unit_idx != active_unit:
                continue
            cur = QTextCursor(doc)
            cur.setPosition(min(start, max_pos))
            r_top = self.cursorRect(cur).top()
            if r_top <= 56:
                active_block = blk_idx
                cur_end = QTextCursor(doc)
                cur_end.setPosition(min(end, max_pos))
                h = max(1, self.cursorRect(cur_end).bottom() - r_top)
                frac = max(0.0, min(1.0, (24 - r_top) / h))
            else:
                break
        return (active_unit, active_block, frac)

    def scroll_to_anchor(self, unit_index: int, block_index: int, frac: float = 0.0) -> bool:
        target_span = next(
            (s for s in self._block_spans if s[0] == unit_index and s[1] == block_index),
            None,
        )
        if target_span is None and block_index == 0:
            target_span = next((s for s in self._block_spans if s[0] == unit_index), None)
        if target_span is None:
            return False
        _uid, _bid, start, end = target_span
        pos = min(end, start + round((end - start) * max(0.0, min(1.0, frac))))
        doc = self.document()
        if doc is None:
            return False
        cursor = QTextCursor(doc)
        cursor.setPosition(pos)
        rect = self.cursorRect(cursor)
        if sb := self.verticalScrollBar():
            sb.setValue(max(0, sb.value() + rect.top() - 12))
        return True

    def unit_scroll_fraction(self, unit_index: int) -> float:
        """Return the ``0.0 .. 1.0`` reading fraction scrolled inside *unit_index*."""
        doc = self.document()
        span = next((s for s in self._unit_spans if s[0] == unit_index), None)
        if doc is None or span is None:
            return 0.0
        _u, u_start, u_end = span
        max_pos = max(0, doc.characterCount() - 1)
        cur_s = QTextCursor(doc)
        cur_s.setPosition(min(u_start, max_pos))
        cur_e = QTextCursor(doc)
        cur_e.setPosition(min(u_end, max_pos))
        top_y = self.cursorRect(cur_s).top()
        bot_y = self.cursorRect(cur_e).bottom()
        span_h = max(1, bot_y - top_y)
        vp = self.viewport()
        vp_h = max(80, (vp.height() - 24) if vp is not None else 400)
        scrollable = span_h - vp_h
        if scrollable <= 0:
            return 0.0
        scrolled = max(0, 14 - top_y)
        return max(0.0, min(1.0, scrolled / scrollable))

    def scroll_to_unit_fraction(self, unit_index: int, fraction: float) -> bool:
        """Scroll so *unit_index* starts at intra-chapter *fraction* (``0.0 .. 1.0``)."""
        doc = self.document()
        span = next((s for s in self._unit_spans if s[0] == unit_index), None)
        if doc is None or span is None:
            return False
        _u, u_start, u_end = span
        max_pos = max(0, doc.characterCount() - 1)
        cur_s = QTextCursor(doc)
        cur_s.setPosition(min(u_start, max_pos))
        cur_e = QTextCursor(doc)
        cur_e.setPosition(min(u_end, max_pos))
        top_y = self.cursorRect(cur_s).top()
        bot_y = self.cursorRect(cur_e).bottom()
        span_h = max(1, bot_y - top_y)
        vp = self.viewport()
        vp_h = max(80, (vp.height() - 24) if vp is not None else 400)
        scrollable = max(0, span_h - vp_h)
        target_top = 14 - round(max(0.0, min(1.0, float(fraction))) * scrollable)
        if sb := self.verticalScrollBar():
            sb.setValue(max(0, sb.value() + top_y - target_top))
        return True

    def contextMenuEvent(self, event: QContextMenuEvent | None) -> None:
        if event is None:
            return
        menu = self.createStandardContextMenu()
        assert menu is not None

        cur = self.textCursor()
        click_cursor = self.cursorForPosition(event.pos())
        unit_idx, block_idx = self.unit_and_block_at_pos(click_cursor.position())

        if cur.hasSelection():
            selected = cur.selectedText().replace("\u2029", "\n").strip()
            if selected:
                menu.addSeparator()
                if len(selected) <= 100 and "\n" not in selected:
                    vocab = menu.addMenu("Vocabulary")
                    if vocab:
                        for label in ("Unknown", "Learning", "Mastered", "Remove"):
                            icon = dot_icon(WORD_COLORS[label.lower()]) if label != "Remove" else load_qta_icon("mdi6.close")
                            action = vocab.addAction(icon, label)
                            if action:
                                action.setIconVisibleInMenu(True)
                                state = "" if label == "Remove" else label.lower()
                                action.triggered.connect(
                                    lambda _c=False, s=state: self.vocabulary_requested.emit(selected, s)
                                )
                read = menu.addAction("Read selection aloud")
                if read:
                    read.triggered.connect(lambda: self.read_requested.emit())
                card = menu.addAction("Make Anki card…")
                if card:
                    card.triggered.connect(lambda: self.card_requested.emit(selected, cur.selectionStart()))
                find_card = menu.addAction("Find in Anki collection…")
                if find_card:
                    find_card.triggered.connect(lambda: self.card_search_requested.emit(selected))
                sel_info = self.selected_unit_and_blocks()
                hl_menu = menu.addMenu("Highlight")
                if hl_menu is not None:
                    start_u, start_block = self.unit_and_block_at_pos(cur.selectionStart())
                    hl_menu.setEnabled(start_u == self.unit_and_block_at_pos(cur.selectionEnd() - 1)[0])
                    rel_start, rel_end = self.unit_local_offsets(start_u, cur.selectionStart(), cur.selectionEnd())
                    for color in HIGHLIGHT_COLORS:
                        act = hl_menu.addAction(dot_icon(_HIGHLIGHT_RGBA[color].name()), color.title())
                        if act is not None:
                            act.setIconVisibleInMenu(True)
                            act.triggered.connect(
                                lambda _c=False, col=color, ui=start_u, bi=start_block, so=rel_start, eo=rel_end, st=selected: (
                                    self.highlight_requested.emit(col, ui, bi, so, eo, st)
                                )
                            )
                quote_act = menu.addAction("Add Note with Quote")
                if quote_act is not None:
                    quote_act.triggered.connect(lambda: self.quote_note_requested.emit(selected, unit_idx))
                if sel_info is not None:
                    su, sb, st = sel_info
                    re_sel_act = menu.addAction("Re-translate Selection…")
                    if re_sel_act is not None:
                        re_sel_act.triggered.connect(
                            lambda _c=False, u=su, b=sb, t=st: self.refine_retranslate_requested.emit(u, b, t)
                        )

        if self._is_translated_pane and (unit_idx, block_idx) in self._block_texts:
            menu.addSeparator()
            refine_act = menu.addAction("Refine / Re-translate Paragraph…")
            if refine_act is not None:
                refine_act.triggered.connect(
                    lambda _c=False, ui=unit_idx, bi=block_idx: self.refine_retranslate_requested.emit(ui, [bi], {})
                )
            edit_act = menu.addAction("Edit Paragraph Translation…")
            if edit_act is not None:
                edit_act.triggered.connect(
                    lambda _c=False, ui=unit_idx, bi=block_idx: self.edit_paragraph_requested.emit(ui, bi)
                )
            if self._engine_names_fn is not None:
                engines = [e for e in self._engine_names_fn() if e and e != "None"]
                if engines:
                    ret_menu = menu.addMenu("Re-translate Paragraph With")
                    if ret_menu is not None:
                        for eng in engines:
                            act = ret_menu.addAction(eng)
                            if act is not None:
                                act.triggered.connect(
                                    lambda _c=False, ui=unit_idx, bi=block_idx, en=eng: (
                                        self.retranslate_paragraph_requested.emit(ui, bi, en)
                                    )
                                )

        _apply_fluent_menu_style(menu)
        menu.exec(event.globalPos())
        menu.deleteLater()


class ReaderWindow(FluentWidget):
    """Dedicated fluent PDF/EPUB reading window with Continuous Scroll, Split Sync, Lens Overlay, Notes, and Dictionary."""

    progress_saved = pyqtSignal(str)
    book_data_changed = pyqtSignal(str)
    sentence_hover_changed = pyqtSignal(bool)
    status_bar_changed = pyqtSignal(bool)
    collapsible_row2_changed = pyqtSignal(bool)
    anki_collection_changed = pyqtSignal()
    queue_whole_book_requested = pyqtSignal(str, str)
    window_closed = pyqtSignal(str)

    def __init__(
        self,
        book_id: str,
        controller: Any,
        store: ReaderStore,
        parent: QWidget | None = None,
    ) -> None:
        del parent
        super().__init__(parent=None)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setObjectName("ReaderWindow")
        self._reader_title_bar = _ReaderTitleBar(self)
        self.setTitleBar(self._reader_title_bar)
        self._reader_title_bar.settings_btn.clicked.connect(self._show_title_menu)
        self.setCustomBackgroundColor(QColor(249, 249, 249), QColor(32, 32, 32))
        self.book_id = book_id
        self.controller = controller
        self.setMicaEffectEnabled(bool(controller.settings.get("reader_mica_effect", False)))
        self.store = store
        self._book = store.get_book(book_id)
        if self._book is None:
            raise ValueError(f"Book not found: {book_id}")
        self._rlog = ReaderLogger()

        try:
            self._doc: DocumentReader | None = DocumentReader(self._book)
        except Exception as exc:
            self._rlog.error("Reader", f"open failed format={self._book.format}", exc=exc)
            raise
        self._is_epub = self._book.format == "epub"
        self._epub_page_offsets, self._epub_total_pages = (
            self._doc.epub_virtual_page_map() if self._is_epub else ([], 0)
        )
        self._current_unit = max(0, min(self._book.current_unit, max(0, self._doc.unit_count() - 1)))
        self._current_unit_ratio = max(0.0, min(1.0, float(self._book.scroll_ratio or 0.0)))
        self._pending_initial_ratio = self._current_unit_ratio
        self._pending_restore_pos: tuple[int, int | None, float, float] | None = None
        self._restore_seq: int = 0
        self._pending_resume_indicator = self._current_unit > 0 or self._current_unit_ratio > 0.01
        self._resume_info_bar: InfoBar | None = None
        self._current_vpage = (
            self._epub_virtual_page_for(self._current_unit, self._current_unit_ratio)
            if self._is_epub
            else self._current_unit
        )
        self._source_blocks: list[ReaderBlock] = []
        self._translated_unit: TranslatedUnit | None = None
        saved_book_mode = str(
            self.controller.settings.get(f"reader_books/{self.book_id}/view_mode", "") or ""
        ).strip()
        default_view_mode = str(self.controller.settings.get("reader_default_view_mode", "original") or "original")
        self._view_mode = saved_book_mode or default_view_mode
        if self._view_mode not in {"original", "translated", "side_by_side", "lens"}:
            self._view_mode = "original"
        if self._view_mode == "lens" and self._book.format != "pdf":
            self._view_mode = "side_by_side"
        self._pdf_show_page_image = self._book.format == "pdf"
        self._syncing_scroll = False
        self._font_size = int(self.controller.settings.get("reader_font_size", 15))
        self._zoom = 1.0
        self._max_col_width = int(self.controller.settings.get("reader_max_width", 780))
        self._paper_theme = str(self.controller.settings.get("reader_paper_theme", "auto") or "auto")
        cached_langs = self.store.list_book_target_langs(self.book_id)
        self._target_lang = (
            self._book.target_langs[0]
            if self._book.target_langs
            else (
                cached_langs[0]
                if cached_langs
                else str(self.controller.settings.get("targetLang", "en") or "en")
            )
        )
        self._toc_entries: list[TOCEntry] = []
        self._tasks: set[_ReaderTask] = set()
        self._notes: list[ReaderNote] = []
        self._active_note_id: str = ""
        self._search_matches: list[BookSearchMatch] = []
        self._search_cursor: int = -1
        self._search_token: int = 0
        self._search_job_id: int | None = None
        self._search_cancel_event = threading.Event()
        self._search_dirty: bool = False
        self._session_started = time.monotonic()
        self._units_visited: set[int] = {self._current_unit}
        self._loading_prev_unit = False
        self._loading_next_unit = False
        self._retranslate_applicable = False
        self._overflowed_controls: list[str] = []
        self._translating_count = 0
        self._status_bar_visible = bool(self.controller.settings.get("reader_status_bar_visible", True))
        self._collapsible_row2 = bool(self.controller.settings.get("reader_collapsible_toolbar_row2", False))
        self._row2_expanded = not self._collapsible_row2
        self._local_card_window: Any = None
        self._focus_mode: bool = False
        self._focus_snapshot: dict[str, Any] | None = None

        self._rlog.info("Reader", f"open format={self._book.format} units={self._doc.unit_count()}")
        self._rlog.debug(
            "Reader",
            (
                f"restore unit={self._current_unit} ratio={self._current_unit_ratio:.2f} "
                f"view={self._view_mode} target_lang={self._target_lang or 'none'}"
            ),
        )

        self._note_save_timer = QTimer(self)
        self._note_save_timer.setSingleShot(True)
        self._note_save_timer.setInterval(450)
        self._note_save_timer.timeout.connect(self._flush_active_note)

        self._progress_save_timer = QTimer(self)
        self._progress_save_timer.setSingleShot(True)
        self._progress_save_timer.setInterval(500)
        self._progress_save_timer.timeout.connect(self._persist_current_progress)

        self._emphasis_timer = QTimer(self)
        self._emphasis_timer.setSingleShot(True)
        self._emphasis_timer.setInterval(1600)
        self._emphasis_timer.timeout.connect(self._clear_emphasis_layers)

        self._search_debounce_timer = QTimer(self)
        self._search_debounce_timer.setSingleShot(True)
        self._search_debounce_timer.setInterval(220)
        self._search_debounce_timer.timeout.connect(self._run_search)

        self._row2_collapse_timer = QTimer(self)
        self._row2_collapse_timer.setSingleShot(True)
        self._row2_collapse_timer.setInterval(260)
        self._row2_collapse_timer.timeout.connect(self._maybe_collapse_toolbar_row2)

        self.setWindowTitle(f"{self._book.display_title} — Screen Translate Reader")
        if not (icon := load_icon()).isNull():
            self.setWindowIcon(icon)
        saved_size = str(controller.settings.get("reader_window_size", ""))
        try:
            width, height = map(int, saved_size.split("x"))
        except ValueError:
            width, height = 1160, 780
        fit_window(self, QSize(width, height))
        self._last_normal_size = QSize(self.size())
        restore_state(self, str(controller.settings.get("reader_window_state", "normal")))
        self.setMinimumSize(540, 440)
        StyleSheet.AUXILIARY_WINDOW.apply(self)

        self.toc_panel: SimpleCardWidget
        self.notes_panel: SimpleCardWidget
        self._build_ui()
        self._sync_title_bar_margins()
        qconfig.themeChanged.connect(self._apply_reader_styles)
        self.destroyed.connect(self._disconnect_theme)
        self._load_notes()
        self._load_toc_and_sidebar()
        self._apply_reader_styles()
        self._apply_view_mode(self._view_mode, persist=False)
        self._relayout_toolbar()
        self._update_status_bar()
        QTimer.singleShot(0, self._relayout_toolbar)
        if self._pending_initial_ratio > 0.0:
            QTimer.singleShot(40, self._apply_initial_scroll_ratio)

    def _epub_chapter_pages(self, unit_idx: int) -> int:
        if not self._epub_page_offsets or unit_idx < 0 or unit_idx >= len(self._epub_page_offsets):
            return 1
        start = self._epub_page_offsets[unit_idx]
        end = (
            self._epub_page_offsets[unit_idx + 1]
            if unit_idx + 1 < len(self._epub_page_offsets)
            else self._epub_total_pages
        )
        return max(1, end - start)

    def _epub_unit_page_range(self, unit_idx: int) -> tuple[int, int]:
        if not self._epub_page_offsets or unit_idx < 0 or unit_idx >= len(self._epub_page_offsets):
            return (unit_idx + 1, unit_idx + 1)
        p_start = self._epub_page_offsets[unit_idx] + 1
        p_end = max(p_start, p_start + self._epub_chapter_pages(unit_idx) - 1)
        return (p_start, p_end)

    def _epub_virtual_page_for(self, unit_idx: int, ratio: float) -> int:
        if not self._epub_page_offsets or self._epub_total_pages <= 0:
            return max(0, unit_idx)
        clamped_u = max(0, min(len(self._epub_page_offsets) - 1, unit_idx))
        base = self._epub_page_offsets[clamped_u]
        ch_pages = self._epub_chapter_pages(clamped_u)
        offset = min(ch_pages - 1, round(max(0.0, min(1.0, ratio)) * max(0, ch_pages - 1)))
        return max(0, min(self._epub_total_pages - 1, base + offset))

    def _epub_unit_and_ratio_for_page(self, vpage: int) -> tuple[int, float]:
        if not self._epub_page_offsets or self._epub_total_pages <= 0:
            return (max(0, vpage), 0.0)
        clamped_vp = max(0, min(self._epub_total_pages - 1, int(vpage)))
        unit_idx = max(0, bisect_left(self._epub_page_offsets, clamped_vp + 1) - 1)
        base = self._epub_page_offsets[unit_idx]
        ch_pages = self._epub_chapter_pages(unit_idx)
        if ch_pages <= 1:
            return (unit_idx, 0.0)
        ratio = max(0.0, min(1.0, (clamped_vp - base) / (ch_pages - 1)))
        return (unit_idx, ratio)

    def _active_text_pane(self) -> _ReaderTextPane | None:
        """Return the currently active scrollable text pane for reading position tracking."""
        if self._view_mode == "translated":
            if self.translated_stack.currentWidget() is self.translated_pane:
                return self.translated_pane
            return None
        if self.original_stack.currentWidget() is self.original_pane:
            return self.original_pane
        if self._view_mode == "side_by_side" and self.translated_stack.currentWidget() is self.translated_pane:
            return self.translated_pane
        return None

    def _apply_initial_scroll_ratio(self) -> None:
        ratio = self._pending_initial_ratio
        if ratio <= 0.0:
            return
        if not self.isVisible():
            return
        pane = self._active_text_pane()
        if pane is None:
            self._pending_initial_ratio = 0.0
            return
        self._pending_initial_ratio = 0.0
        unit_idx = self._current_unit
        seq = self._restore_seq
        self._apply_unit_ratio(unit_idx, ratio)
        self._show_last_read_indicator()
        # Re-apply once after deferred layout/stream fill completes so viewport height is final.
        QTimer.singleShot(
            60, lambda u=unit_idx, r=ratio, s=seq: self._reapply_initial_ratio_if_unchanged(u, r, s)
        )

    def _reapply_initial_ratio_if_unchanged(self, unit_idx: int, ratio: float, seq: int | None = None) -> None:
        if seq is not None and seq != self._restore_seq:
            return
        if self._pending_restore_pos is not None:
            return
        if self._current_unit == unit_idx and abs(self._current_unit_ratio - ratio) < 0.02:
            self._apply_unit_ratio(unit_idx, ratio)
            self._highlight_last_read_block()

    def _highlight_last_read_block(self) -> None:
        pane = self._active_text_pane()
        if pane is None:
            return
        top_u, blk_idx, _frac = pane.top_anchor()
        other = self.translated_pane if pane is self.original_pane else self.original_pane
        other.clear_last_read_marker()
        pane.show_last_read_marker(top_u, blk_idx)

    def _show_last_read_indicator(self) -> None:
        if not self._pending_resume_indicator or not self.isVisible() or self._doc is None:
            return
        self._pending_resume_indicator = False
        self._highlight_last_read_block()
        mode_labels = {
            "original": "Original",
            "translated": "Translated",
            "side_by_side": "Side by Side",
            "lens": "Lens Overlay",
        }
        unit_label = (
            f"Chapter {self._current_unit + 1}" if self._is_epub else f"Page {self._current_unit + 1}"
        )
        parts = [unit_label]
        pct = round(self._current_unit_ratio * 100)
        if pct > 0:
            parts.append(f"{pct}%")
        parts.append(mode_labels.get(self._view_mode, "Original"))
        self._resume_info_bar = InfoBar.info(
            title="Resumed where you left off",
            content=" · ".join(parts),
            orient=Qt.Orientation.Horizontal,
            isClosable=True,
            position=InfoBarPosition.TOP_RIGHT,
            duration=4000,
            parent=self,
        )

    def _capture_reading_position(self) -> tuple[int, int | None, float, float]:
        """Snapshot the current (unit, block_idx, block_frac, unit_ratio) safely before layout changes."""
        if self._pending_restore_pos is not None:
            return self._pending_restore_pos
        if self._pending_initial_ratio > 0.0:
            return (self._current_unit, None, 0.0, self._pending_initial_ratio)
        if pane := self._active_text_pane():
            vp = pane.viewport()
            sb = pane.verticalScrollBar()
            if not pane.isVisible() or vp is None or vp.width() < 40:
                return (self._current_unit, None, 0.0, self._current_unit_ratio)
            top_u, blk_idx, blk_frac = pane.top_anchor()
            ratio = pane.unit_scroll_fraction(top_u)
            if (
                sb is not None
                and sb.maximum() <= 0
                and ratio <= 0.0
                and blk_idx == 0
                and top_u == self._current_unit
                and self._current_unit_ratio > 0.0
            ):
                return (self._current_unit, None, 0.0, self._current_unit_ratio)
            self._current_unit = top_u
            self._current_unit_ratio = ratio
            if self._is_epub:
                self._current_vpage = self._epub_virtual_page_for(top_u, ratio)
            return (top_u, blk_idx, blk_frac, ratio)
        return (self._current_unit, None, 0.0, self._current_unit_ratio)

    def _apply_reading_position(self, pos: tuple[int, int | None, float, float]) -> None:
        unit_idx, blk_idx, blk_frac, ratio = pos
        self._current_unit = unit_idx
        self._current_unit_ratio = max(0.0, min(1.0, float(ratio)))
        self._syncing_scroll = True
        try:
            panes: list[_ReaderTextPane] = []
            if self.original_card.isVisible() and self.original_stack.currentWidget() is self.original_pane:
                panes.append(self.original_pane)
            if self.translated_card.isVisible() and self.translated_stack.currentWidget() is self.translated_pane:
                panes.append(self.translated_pane)
            for pane in panes:
                vp = pane.viewport()
                if vp is None or vp.width() < 40:
                    continue
                pane._update_centered_margins()
                anchored = False
                if blk_idx is not None and (blk_idx > 0 or blk_frac > 0.0):
                    anchored = pane.scroll_to_anchor(unit_idx, blk_idx, blk_frac)
                if not anchored:
                    pane.scroll_to_unit_fraction(unit_idx, self._current_unit_ratio)
        finally:
            self._syncing_scroll = False

    def _schedule_position_restore(self, pos: tuple[int, int | None, float, float]) -> None:
        """Hold scroll-sync guards while newly-shown panes finish laying out, then settle position."""
        self._pending_restore_pos = pos
        self._restore_seq += 1
        seq = self._restore_seq
        self._apply_reading_position(pos)

        def _reapply(finalize: bool) -> None:
            if seq != self._restore_seq or self._doc is None:
                return
            try:
                self._apply_reading_position(pos)
                if finalize:
                    self._pending_restore_pos = None
                    if pane := self._active_text_pane():
                        self._current_unit_ratio = pane.unit_scroll_fraction(self._current_unit)
                        if self._is_epub:
                            self._current_vpage = self._epub_virtual_page_for(
                                self._current_unit, self._current_unit_ratio
                            )
                    self._sync_unit_controls()
                    self._ensure_scrollable_fill()
            except RuntimeError:
                return

        QTimer.singleShot(0, lambda: _reapply(False))
        QTimer.singleShot(60, lambda: _reapply(False))
        QTimer.singleShot(160, lambda: _reapply(True))

    def _apply_unit_ratio(self, unit_idx: int, ratio: float) -> None:
        self._current_unit_ratio = max(0.0, min(1.0, float(ratio)))
        self._syncing_scroll = True
        try:
            if self.original_card.isVisible() and self.original_stack.currentWidget() is self.original_pane:
                self.original_pane._update_centered_margins()
                self.original_pane.scroll_to_unit_fraction(unit_idx, self._current_unit_ratio)
            if self.translated_card.isVisible() and self.translated_stack.currentWidget() is self.translated_pane:
                self.translated_pane._update_centered_margins()
                self.translated_pane.scroll_to_unit_fraction(unit_idx, self._current_unit_ratio)
        finally:
            self._syncing_scroll = False

    def _build_ui(self) -> None:
        assert self._book is not None and self._doc is not None
        outer = QVBoxLayout(self)
        self._outer_layout = outer
        outer.setContentsMargins(10, 8, 10, 8)
        outer.setSpacing(6)

        # Responsive grouped two-row toolbar with priority-based overflow menu
        self.toolbar_host = QWidget(self)
        self.toolbar_host.setStyleSheet("background: transparent;")
        self.toolbar_host.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.toolbar_layout = QVBoxLayout(self.toolbar_host)
        self.toolbar_layout.setContentsMargins(0, 0, 0, 0)
        self.toolbar_layout.setSpacing(4)

        self.toolbar_row1_widget = QWidget(self.toolbar_host)
        self.toolbar_row1_widget.setStyleSheet("background: transparent;")
        self.toolbar_row1 = QHBoxLayout(self.toolbar_row1_widget)
        self.toolbar_row1.setContentsMargins(0, 0, 0, 0)
        self.toolbar_row1.setSpacing(6)

        self.toolbar_row2_widget = QWidget(self.toolbar_host)
        self.toolbar_row2_widget.setStyleSheet("background: transparent;")
        self.toolbar_row2 = QHBoxLayout(self.toolbar_row2_widget)
        self.toolbar_row2.setContentsMargins(0, 0, 0, 0)
        self.toolbar_row2.setSpacing(6)

        self.nav_grp = QWidget(self.toolbar_host)
        self.nav_grp.setStyleSheet("background: transparent;")
        nav_lay = QHBoxLayout(self.nav_grp)
        nav_lay.setContentsMargins(0, 0, 0, 0)
        nav_lay.setSpacing(4)
        self.toc_btn = ToggleToolButton(load_qta_icon("mdi6.format-list-bulleted"), self.nav_grp)
        self.toc_btn.setToolTip("Toggle Contents & Marks sidebar")
        self.toc_btn.setAccessibleName("Toggle Contents and Marks sidebar")
        self.toc_btn.setChecked(True)
        bind_toggle_qta_icon(self.toc_btn, "mdi6.format-list-bulleted")
        self.toc_btn.toggled.connect(lambda c: self.toc_panel.setVisible(c))
        nav_lay.addWidget(self.toc_btn)

        self.prev_btn = ToolButton(load_qta_icon("mdi6.chevron-left"), self.nav_grp)
        self.prev_btn.setToolTip("Previous page")
        self.prev_btn.setAccessibleName("Previous page")
        self.prev_btn.clicked.connect(lambda _c=False: self._step_page(-1))
        nav_lay.addWidget(self.prev_btn)

        total_pages = (
            max(1, self._epub_total_pages) if self._is_epub else max(1, self._doc.unit_count())
        )
        initial_page = (self._current_vpage + 1) if self._is_epub else (self._current_unit + 1)
        self.unit_spin = CompactSpinBox(self.nav_grp)
        self.unit_spin.setRange(1, total_pages)
        self.unit_spin.setValue(min(total_pages, initial_page))
        self.unit_spin.setMinimumWidth(78)
        self.unit_spin.setMaximumWidth(104)
        self.unit_spin.setToolTip("Current page number")
        self.unit_spin.setAccessibleName("Current page")
        self.unit_spin.valueChanged.connect(lambda val: self._jump_to_page_spinner(val - 1))
        nav_lay.addWidget(self.unit_spin)

        self.unit_total_lbl = CaptionLabel(f"/ {total_pages}", self.nav_grp)
        nav_lay.addWidget(self.unit_total_lbl)

        self.chapter_badge_lbl = CaptionLabel("", self.nav_grp)
        if self._is_epub:
            self.chapter_badge_lbl.setText(f"Ch {self._current_unit + 1}/{self._doc.unit_count()}")
        else:
            self.chapter_badge_lbl.hide()
        nav_lay.addWidget(self.chapter_badge_lbl)

        self.next_btn = ToolButton(load_qta_icon("mdi6.chevron-right"), self.nav_grp)
        self.next_btn.setToolTip("Next page")
        self.next_btn.setAccessibleName("Next page")
        self.next_btn.clicked.connect(lambda _c=False: self._step_page(1))
        nav_lay.addWidget(self.next_btn)
        self.toolbar_row1.addWidget(self.nav_grp)

        self.view_mode_seg = SegmentedWidget(self.toolbar_host)
        self.view_mode_seg.setAccessibleName("Reading view mode")
        self.view_mode_seg.setToolTip("Switch between Original, Translated, Side by Side, and Lens views")
        self.view_mode_seg.addItem("original", "Original", lambda: self._apply_view_mode("original"))
        self.view_mode_seg.addItem("translated", "Translated", lambda: self._apply_view_mode("translated"))
        self.view_mode_seg.addItem("side_by_side", "Side by Side", lambda: self._apply_view_mode("side_by_side"))
        if self._book.format == "pdf":
            self.view_mode_seg.addItem("lens", "Lens Overlay", lambda: self._apply_view_mode("lens"))
        self.toolbar_row1.addWidget(self.view_mode_seg)

        self.view_mode_combo = ComboBox(self.toolbar_host)
        self.view_mode_combo.setAccessibleName("Compact reading view mode")
        self.view_mode_combo.setToolTip("Switch reading view mode")
        self.view_mode_combo.setMaximumWidth(132)
        for key, label in (("original", "Original"), ("translated", "Translated"), ("side_by_side", "Side by Side")):
            self.view_mode_combo.addItem(label, userData=key)
        if self._book.format == "pdf":
            self.view_mode_combo.addItem("Lens Overlay", userData="lens")
        self.view_mode_combo.currentIndexChanged.connect(
            lambda _i: self._apply_view_mode(str(self.view_mode_combo.currentData() or "original"))
        )
        self.view_mode_combo.hide()
        self.toolbar_row1.addWidget(self.view_mode_combo)

        self.sync_scroll_btn = ToggleToolButton(load_qta_icon("mdi6.sync"), self.toolbar_host)
        self.sync_scroll_btn.setToolTip("Sync scrolling between Original and Translated")
        self.sync_scroll_btn.setAccessibleName("Sync scrolling")
        self.sync_scroll_btn.setChecked(bool(self.controller.settings.get("reader_sync_scroll", True)))
        bind_toggle_qta_icon(self.sync_scroll_btn, "mdi6.sync-off", checked_icon_name="mdi6.sync")
        self.toolbar_row1.addWidget(self.sync_scroll_btn)

        self.retranslate_page_btn = PushButton(load_qta_icon("mdi6.refresh"), "Re-translate…", self.toolbar_host)
        self.retranslate_page_btn.setToolTip("Choose a page, paragraph, or sentences to re-translate")
        self.retranslate_page_btn.setAccessibleName("Re-translate")
        self.retranslate_page_btn.clicked.connect(lambda _c=False: self._open_retranslate_dialog())
        self.retranslate_page_btn.hide()
        self.toolbar_row1.addWidget(self.retranslate_page_btn)

        if self._book.format == "pdf":
            self.pdf_canvas_btn = PushButton("Page View", self.toolbar_host)
            self.pdf_canvas_btn.setCheckable(True)
            self.pdf_canvas_btn.setChecked(True)
            self.pdf_canvas_btn.setToolTip("Toggle PDF pane between Rendered Pages and Reflowed Text")
            self.pdf_canvas_btn.setAccessibleName("PDF Page View")
            self.pdf_canvas_btn.toggled.connect(self._toggle_pdf_canvas)
            self.toolbar_row1.addWidget(self.pdf_canvas_btn)

        self.toolbar_row1.addStretch(1)

        self.toolbar_overflow_btn = ToolButton(load_qta_icon("mdi6.dots-horizontal"), self.toolbar_host)
        self.toolbar_overflow_btn.setToolTip("More reader actions")
        self.toolbar_overflow_btn.setAccessibleName("More reader actions")
        self.toolbar_overflow_btn.clicked.connect(self._show_toolbar_overflow_menu)
        self.toolbar_row1.addWidget(self.toolbar_overflow_btn)

        self.font_dec_btn = ToolButton(load_qta_icon("mdi6.format-font-size-decrease"), self.toolbar_host)
        self.font_dec_btn.setToolTip("Decrease base font size")
        self.font_dec_btn.setAccessibleName("Decrease font size")
        self.font_dec_btn.clicked.connect(lambda _c=False: self._adjust_font_size(-1))
        self.toolbar_row2.addWidget(self.font_dec_btn)

        self.font_inc_btn = ToolButton(load_qta_icon("mdi6.format-font-size-increase"), self.toolbar_host)
        self.font_inc_btn.setToolTip("Increase base font size")
        self.font_inc_btn.setAccessibleName("Increase font size")
        self.font_inc_btn.clicked.connect(lambda _c=False: self._adjust_font_size(1))
        self.toolbar_row2.addWidget(self.font_inc_btn)

        self.zoom_out_btn = ToolButton(load_qta_icon("mdi6.magnify-minus-outline"), self.toolbar_host)
        self.zoom_out_btn.setToolTip("Zoom out (Ctrl+- or Ctrl+Wheel)")
        self.zoom_out_btn.setAccessibleName("Zoom out")
        self.zoom_out_btn.clicked.connect(lambda _c=False: self._adjust_zoom(-1))
        self.toolbar_row2.addWidget(self.zoom_out_btn)

        self.zoom_reset_btn = PushButton("100%", self.toolbar_host)
        self.zoom_reset_btn.setFixedWidth(56)
        self.zoom_reset_btn.setToolTip("Reset zoom to 100% (Ctrl+0)")
        self.zoom_reset_btn.setAccessibleName("Reset zoom")
        self.zoom_reset_btn.clicked.connect(lambda _c=False: self._set_zoom(1.0))
        self.toolbar_row2.addWidget(self.zoom_reset_btn)

        self.zoom_in_btn = ToolButton(load_qta_icon("mdi6.magnify-plus-outline"), self.toolbar_host)
        self.zoom_in_btn.setToolTip("Zoom in (Ctrl++ or Ctrl+Wheel)")
        self.zoom_in_btn.setAccessibleName("Zoom in")
        self.zoom_in_btn.clicked.connect(lambda _c=False: self._adjust_zoom(1))
        self.toolbar_row2.addWidget(self.zoom_in_btn)

        self.paper_combo = ComboBox(self.toolbar_host)
        for label, key in (("App Theme", "auto"), ("Light", "light"), ("Sepia", "sepia"), ("Dark", "dark")):
            self.paper_combo.addItem(label, userData=key)
        self.paper_combo.setCurrentIndex(max(0, self.paper_combo.findData(self._paper_theme)))
        self.paper_combo.setMaximumWidth(115)
        self.paper_combo.setToolTip("Reading paper color palette")
        self.paper_combo.setAccessibleName("Paper theme")
        self.paper_combo.currentIndexChanged.connect(self._on_paper_changed)
        self.toolbar_row2.addWidget(self.paper_combo)

        self.toolbar_row2.addStretch(1)

        self.speech_btn = ToggleToolButton(self.toolbar_host)
        bind_toggle_qta_icon(self.speech_btn, "mdi6.volume-high")
        self.speech_btn.setToolTip("Read aloud")
        self.speech_btn.setAccessibleName("Read aloud")
        self.toolbar_row2.addWidget(self.speech_btn)

        self.search_btn = ToggleToolButton(load_qta_icon("mdi6.magnify"), self.toolbar_host)
        self.search_btn.setToolTip("Search book (Ctrl+F)")
        self.search_btn.setAccessibleName("Search book")
        bind_toggle_qta_icon(self.search_btn, "mdi6.magnify")
        self.search_btn.toggled.connect(self._toggle_search_bar)
        self.toolbar_row2.addWidget(self.search_btn)

        self.bookmark_btn = ToolButton(load_qta_icon("mdi6.bookmark-outline"), self.toolbar_host)
        self.bookmark_btn.setToolTip("Toggle bookmark on this page")
        self.bookmark_btn.setAccessibleName("Toggle bookmark")
        self.bookmark_btn.clicked.connect(lambda _c=False: self._toggle_bookmark())
        self.toolbar_row2.addWidget(self.bookmark_btn)

        self.match_btn = ToggleToolButton(self.toolbar_host)
        bind_toggle_qta_icon(self.match_btn, "mdi6.text-search")
        self.match_btn.setToolTip("Highlight matching sentences on hover")
        self.match_btn.setAccessibleName("Match sentences on hover")
        self.match_btn.setChecked(bool(self.controller.settings.get("reader_sentence_hover", True)))
        self.match_btn.toggled.connect(self._toggle_sentence_hover)
        self.toolbar_row2.addWidget(self.match_btn)

        self.history_btn = ToolButton(load_qta_icon("mdi6.history"), self.toolbar_host)
        self.history_btn.setToolTip("Translation history for this page or chapter")
        self.history_btn.setAccessibleName("Translation history")
        self.history_btn.clicked.connect(self._show_history)
        self.toolbar_row2.addWidget(self.history_btn)

        self.cards_btn = ToggleToolButton(self.toolbar_host)
        bind_toggle_qta_icon(self.cards_btn, "mdi6.cards-outline")
        self.cards_btn.setToolTip("Anki cards · This book and Collection")
        self.cards_btn.setAccessibleName("Anki cards")
        self.toolbar_row2.addWidget(self.cards_btn)

        self.vocab_btn = ToggleToolButton(self.toolbar_host)
        bind_toggle_qta_icon(self.vocab_btn, "mdi6.format-list-bulleted-square")
        self.vocab_btn.setToolTip("Vocabulary across books")
        self.vocab_btn.setAccessibleName("Vocabulary")
        self.toolbar_row2.addWidget(self.vocab_btn)

        self.glossary_btn = ToggleToolButton(self.toolbar_host)
        bind_toggle_qta_icon(self.glossary_btn, "mdi6.book-alphabet")
        self.glossary_btn.setToolTip("Per-book Glossary")
        self.glossary_btn.setAccessibleName("Glossary")
        self.toolbar_row2.addWidget(self.glossary_btn)

        self.notes_btn = ToggleToolButton(load_qta_icon("mdi6.note-text-outline"), self.toolbar_host)
        self.notes_btn.setToolTip("Toggle Book Markdown Notes")
        self.notes_btn.setAccessibleName("Notes")
        bind_toggle_qta_icon(self.notes_btn, "mdi6.note-text-outline")
        self.toolbar_row2.addWidget(self.notes_btn)

        self.dict_btn = ToggleToolButton(load_qta_icon("mdi6.book-search-outline"), self.toolbar_host)
        self.dict_btn.setToolTip("Enable / Disable Dictionary Word Lookup")
        self.dict_btn.setAccessibleName("Dictionary lookup")
        self.dict_btn.setChecked(bool(self.controller.settings.get("reader_dict_enabled", True)))
        bind_toggle_qta_icon(self.dict_btn, "mdi6.book-search-outline")
        self.dict_btn.toggled.connect(self._on_dict_toggled)
        self.toolbar_row2.addWidget(self.dict_btn)

        self.row2_pin_btn = TransparentToolButton(load_qta_icon("mdi6.pin-outline"), self.toolbar_host)
        self.row2_pin_btn.setFixedSize(28, 28)
        self.row2_pin_btn.setAccessibleName("Auto-collapse secondary toolbar")
        self.row2_pin_btn.clicked.connect(lambda _c=False: self.set_collapsible_toolbar_row2(not self._collapsible_row2))
        self.toolbar_row2.addWidget(self.row2_pin_btn)

        self.toolbar_layout.addWidget(self.toolbar_row1_widget)
        self.toolbar_layout.addWidget(self.toolbar_row2_widget)

        self.toolbar_ribbon_hint = QFrame(self.toolbar_host)
        self.toolbar_ribbon_hint.setObjectName("ReaderRibbonHandle")
        self.toolbar_ribbon_hint.setFixedHeight(8)
        self.toolbar_ribbon_hint.setCursor(Qt.CursorShape.PointingHandCursor)
        self.toolbar_ribbon_hint.setToolTip("Hover or click to expand secondary toolbar")
        self.toolbar_ribbon_hint.setAccessibleName("Expand secondary toolbar")
        hint_lay = QHBoxLayout(self.toolbar_ribbon_hint)
        hint_lay.setContentsMargins(0, 2, 0, 2)
        hint_pill = QFrame(self.toolbar_ribbon_hint)
        hint_pill.setObjectName("ReaderRibbonPill")
        hint_pill.setFixedSize(44, 4)
        hint_lay.addStretch(1)
        hint_lay.addWidget(hint_pill)
        hint_lay.addStretch(1)
        self.toolbar_layout.addWidget(self.toolbar_ribbon_hint)

        self.toolbar_host.setMouseTracking(True)
        self.toolbar_host.installEventFilter(self)
        self.toolbar_ribbon_hint.setMouseTracking(True)
        self.toolbar_ribbon_hint.installEventFilter(self)
        self._sync_row2_visibility()
        outer.addWidget(self.toolbar_host)

        # Collapsible Ctrl+F Search bar
        from .reader_tools import ReadAloudBar

        self.speech_bar = ReadAloudBar(self, self.controller.settings)
        self.speech_bar.set_logger(self._rlog)
        self.speech_bar.hide()
        self.speech_btn.toggled.connect(self._toggle_speech)
        self.speech_bar.requested.connect(self._read_aloud)
        outer.addWidget(self.speech_bar)
        self.search_panel = ReaderSearchPanel(self)
        self.search_panel.configure(
            is_pdf=not self._is_epub,
            scope=str(self.controller.settings.get("reader_search_scope", "both") or "both"),
            search_range=str(self.controller.settings.get("reader_search_range", "document") or "document"),
            case_sensitive=bool(self.controller.settings.get("reader_search_case", False)),
            whole_word=bool(self.controller.settings.get("reader_search_whole_word", False)),
            use_regex=bool(self.controller.settings.get("reader_search_regex", False)),
        )
        self.search_edit = self.search_panel.search_edit
        self.search_count_lbl = self.search_panel.count_lbl
        self.search_panel.search_changed.connect(self._on_search_query_or_options_changed)
        self.search_panel.options_changed.connect(self._persist_search_options)
        self.search_panel.next_requested.connect(lambda: self._on_search_step_or_run(1))
        self.search_panel.prev_requested.connect(lambda: self._on_search_step_or_run(-1))
        self.search_panel.match_selected.connect(self._on_search_match_selected)
        self.search_panel.close_requested.connect(lambda: self.search_btn.setChecked(False))
        self.search_panel.hide()
        outer.addWidget(self.search_panel)

        self._search_shortcut = QShortcut(QKeySequence("Ctrl+F"), self)
        self._search_shortcut.activated.connect(lambda: self._focus_search(expand=False))
        self._search_expand_shortcut = QShortcut(QKeySequence("Ctrl+Shift+F"), self)
        self._search_expand_shortcut.activated.connect(lambda: self._focus_search(expand=True))
        self._escape_shortcut = QShortcut(QKeySequence("Escape"), self)
        self._escape_shortcut.activated.connect(self._handle_escape_shortcut)
        self._focus_shortcut = QShortcut(QKeySequence("F11"), self)
        self._focus_shortcut.activated.connect(self.toggle_focus_mode)
        self._zoom_in_shortcut = QShortcut(QKeySequence("Ctrl+="), self)
        self._zoom_in_shortcut.activated.connect(lambda: self._adjust_zoom(1))
        self._zoom_out_shortcut = QShortcut(QKeySequence("Ctrl+-"), self)
        self._zoom_out_shortcut.activated.connect(lambda: self._adjust_zoom(-1))
        self._zoom_reset_shortcut = QShortcut(QKeySequence("Ctrl+0"), self)
        self._zoom_reset_shortcut.activated.connect(lambda: self._set_zoom(1.0))

        # Main workspace row: [TOC Panel] | [Distraction-Free Split Reading Surface] | [Notes Panel]
        self.workspace = body = QSplitter(Qt.Orientation.Horizontal, self)
        body.setChildrenCollapsible(False)
        body.setHandleWidth(8)
        body.setStyleSheet("QSplitter::handle:hover { background: rgba(128,128,128,65); border-radius: 4px; }")

        # Left TOC / Bookmarks / Highlights drawer
        self.toc_panel = SimpleCardWidget(self)
        self.toc_panel.setMinimumWidth(140)
        toc_layout = QVBoxLayout(self.toc_panel)
        toc_layout.setContentsMargins(10, 10, 10, 10)
        toc_layout.setSpacing(6)
        self.toc_tabs = SegmentedWidget(self.toc_panel)
        self.toc_stack = QStackedWidget(self.toc_panel)
        self.toc_tabs.addItem("toc", "TOC", lambda: self.toc_stack.setCurrentIndex(0))
        self.toc_tabs.addItem("marks", "Marks", lambda: self.toc_stack.setCurrentIndex(1))
        self.toc_tabs.setCurrentItem("toc")
        toc_layout.addWidget(self.toc_tabs)

        self.toc_list = ListWidget(self.toc_panel)
        self.toc_list.setStyleSheet("QListWidget { background: transparent; }")
        self.toc_list.setToolTip("Right-click a chapter to edit or translate the table of contents.")
        self.toc_list.setWordWrap(True)
        self.toc_list.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.toc_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.toc_list.setUniformItemSizes(False)
        self.toc_list.itemClicked.connect(self._on_toc_clicked)
        self.toc_stack.addWidget(self.toc_list)
        self.toc_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.toc_list.customContextMenuRequested.connect(self._edit_toc_at)

        self.marks_panel = MarksPanel(self.toc_panel)
        self.marks_panel.bookmark_jump_requested.connect(self._jump_to_bookmark)
        self.marks_panel.bookmark_rename_requested.connect(self._rename_bookmark)
        self.marks_panel.bookmark_delete_requested.connect(self._delete_bookmark)
        self.marks_panel.highlight_jump_requested.connect(self._jump_to_highlight)
        self.marks_panel.highlight_recolor_requested.connect(self._recolor_highlight)
        self.marks_panel.highlight_delete_requested.connect(self._delete_highlight)
        self.marks_panel.highlight_link_note_requested.connect(self._link_note_for_highlight)
        self.marks_panel.note_open_requested.connect(self._open_mark_note)
        self.marks_panel.note_jump_requested.connect(self._jump_to_mark_note)
        self.marks_panel.note_delete_requested.connect(self._delete_mark_note)
        self.marks_panel.export_requested.connect(self._export_filtered_marks)
        self.toc_stack.addWidget(self.marks_panel)
        toc_layout.addWidget(self.toc_stack, 1)
        from .reader_tools import ReadingStats

        self.anki_btn = PushButton(load_qta_icon("mdi6.cards-outline"), "Make Anki card…", self.toc_panel)
        self.anki_btn.setToolTip("Select text in either pane. For PDFs, turn off Page View first.")
        self.anki_btn.clicked.connect(self._card_from_selection)
        toc_layout.addWidget(self.anki_btn)
        self.stats_btn = PushButton(load_qta_icon("mdi6.chart-bar"), "Reading stats  ⌄", self.toc_panel)
        self.stats_btn.setCheckable(True)
        self.stats_btn.toggled.connect(self._show_stats)
        toc_layout.addWidget(self.stats_btn)
        self.stats_panel = ReadingStats(self.toc_panel)
        self.stats_panel.hide()
        toc_layout.addWidget(self.stats_panel)
        self.stats_timer = QTimer(self)
        self.stats_timer.setInterval(30000)
        self.stats_timer.timeout.connect(self._refresh_stats)
        body.addWidget(self.toc_panel)

        # Center reading splitter (no distracting "Original"/"Translated" headers)
        self.splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(8)

        # Original card
        self.original_card = SimpleCardWidget(self.splitter)
        orig_layout = QVBoxLayout(self.original_card)
        orig_layout.setContentsMargins(8, 8, 8, 8)
        orig_layout.setSpacing(6)

        self.scanned_lens_banner = QWidget(self.original_card)
        sl_row = QHBoxLayout(self.scanned_lens_banner)
        sl_row.setContentsMargins(6, 4, 6, 4)
        sl_row.setSpacing(8)
        self.lens_banner_lbl = CaptionLabel(
            "This page hasn't been translated for Lens Overlay yet.",
            self.scanned_lens_banner,
        )
        sl_row.addWidget(self.lens_banner_lbl, 1)
        self.lens_tr_btn = PrimaryPushButton(
            load_primary_qta_icon("mdi6.translate"),
            "Translate Page (Lens)",
            self.scanned_lens_banner,
        )
        self.lens_tr_btn.clicked.connect(lambda _c=False: self._translate_current_page())
        sl_row.addWidget(self.lens_tr_btn)
        self.ocr_lens_btn = PrimaryPushButton(
            load_primary_qta_icon("mdi6.text-recognition"),
            "Run OCR & Translate Page",
            self.scanned_lens_banner,
        )
        self.ocr_lens_btn.clicked.connect(self._ocr_and_translate_lens_page)
        sl_row.addWidget(self.ocr_lens_btn)
        self.scanned_lens_banner.hide()
        orig_layout.addWidget(self.scanned_lens_banner)

        self.original_stack = QStackedWidget(self.original_card)
        self.original_pane = _ReaderTextPane(is_translated_pane=False, parent=self.original_stack)
        self._selected_pane = self.original_pane
        self.original_pane.set_dictionary_hover_mode(self.dict_btn.isChecked())
        self.original_pane.word_clicked.connect(lambda w, p: self._on_word_lookup(self.original_pane, w, p, is_orig=True))
        self.original_pane.highlight_requested.connect(self._on_highlight_requested)
        self.original_pane.quote_note_requested.connect(self._add_note_with_quote)
        self.original_pane.near_top.connect(self._maybe_load_prev_unit)
        self.original_pane.near_bottom.connect(self._maybe_load_next_unit)
        self.original_pane.zoom_requested.connect(self._adjust_zoom)
        self.original_pane.refine_retranslate_requested.connect(
            lambda u, b, t: self._open_retranslate_dialog(preset_unit=u, preset_blocks=b, preset_sentences=t)
        )
        self.original_stack.addWidget(self.original_pane)

        # High-performance Virtualized Multi-Page PDF Viewer (Page View & Lens Overlay)
        self.pdf_canvas_scroll = _VirtualPdfView(self.original_stack)
        self.pdf_canvas_scroll.set_logger(self._rlog)
        self.pdf_canvas_scroll.current_page_changed.connect(self._on_virtual_pdf_page_changed)
        self.pdf_canvas_scroll.zoom_requested.connect(self._adjust_zoom)
        self.original_stack.addWidget(self.pdf_canvas_scroll)

        orig_layout.addWidget(self.original_stack, 1)
        self.splitter.addWidget(self.original_card)

        # Translated card (no distracting header)
        self.translated_card = SimpleCardWidget(self.splitter)
        tr_layout = QVBoxLayout(self.translated_card)
        tr_layout.setContentsMargins(8, 8, 8, 8)
        tr_layout.setSpacing(6)

        self.translated_stack = QStackedWidget(self.translated_card)
        # Stack 0: Untranslated prompt card
        self.untranslated_panel = QWidget(self.translated_stack)
        u_lay = QVBoxLayout(self.untranslated_panel)
        u_lay.setContentsMargins(24, 32, 24, 32)
        u_lay.setSpacing(10)
        u_lay.addStretch(1)
        self.prompt_title = SubtitleLabel("This page hasn't been translated yet", self.untranslated_panel)
        self.prompt_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        u_lay.addWidget(self.prompt_title)
        prompt_desc = BodyLabel(
            "Translate just this page right now, or queue the entire book in Batch Processing.",
            self.untranslated_panel,
        )
        prompt_desc.setWordWrap(True)
        prompt_desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        u_lay.addWidget(prompt_desc)

        opt_row = QHBoxLayout()
        opt_row.addStretch(1)
        self.prompt_target_combo = ReaderLanguageCombo(self.untranslated_panel, self.controller.settings, TARGET_CODES)
        self.prompt_target_combo.select_code(self._target_lang)
        self.prompt_target_combo.currentIndexChanged.connect(self._on_target_lang_changed)
        opt_row.addWidget(self.prompt_target_combo)

        self.prompt_engine_combo = ComboBox(self.untranslated_panel)
        for name in self.controller.available_backend_names():
            if name != "None":
                self.prompt_engine_combo.addItem(name, userData=name)
        pref_eng = self.controller.preferred_translation_backend_name()
        idx_e = self.prompt_engine_combo.findText(pref_eng)
        if idx_e >= 0:
            self.prompt_engine_combo.setCurrentIndex(idx_e)
        opt_row.addWidget(self.prompt_engine_combo)
        opt_row.addStretch(1)
        u_lay.addLayout(opt_row)

        act_row = QHBoxLayout()
        act_row.addStretch(1)
        self.translate_page_btn = PrimaryPushButton(
            load_primary_qta_icon("mdi6.translate"),
            "Translate This Page",
            self.untranslated_panel,
        )
        self.translate_page_btn.clicked.connect(lambda _c=False: self._translate_current_page())
        act_row.addWidget(self.translate_page_btn)
        self.translate_book_btn = PushButton(
            load_qta_icon("mdi6.book-play-outline"),
            "Translate Whole Book…",
            self.untranslated_panel,
        )
        self.translate_book_btn.clicked.connect(self._request_whole_book_translation)
        act_row.addWidget(self.translate_book_btn)
        act_row.addStretch(1)
        u_lay.addLayout(act_row)
        u_lay.addStretch(1)
        self.translated_stack.addWidget(self.untranslated_panel)

        # Stack 1: Translated text pane
        self.translated_pane = _ReaderTextPane(
            is_translated_pane=True,
            engine_names_fn=self.controller.available_backend_names,
            parent=self.translated_stack,
        )
        self.translated_pane.set_dictionary_hover_mode(self.dict_btn.isChecked())
        self.translated_pane.word_clicked.connect(
            lambda w, p: self._on_word_lookup(self.translated_pane, w, p, is_orig=False)
        )
        self.translated_pane.highlight_requested.connect(self._on_highlight_requested)
        for pane in (self.original_pane, self.translated_pane):
            pane.selectionChanged.connect(lambda p=pane: self._remember_selection(p))
            pane.read_requested.connect(lambda p=pane: self._read_aloud(p is self.translated_pane))
            pane.vocabulary_requested.connect(lambda term, state, p=pane: self._track_word(p, term, state))
            pane.blocks_changed.connect(lambda spans, p=pane: self._refresh_words(p, spans))
            pane.viewport().installEventFilter(self)
            pane.card_search_requested.connect(self._find_card)
            pane.card_requested.connect(lambda text, pos, p=pane: self._make_card(p, text, pos))
        self.translated_pane.quote_note_requested.connect(self._add_note_with_quote)
        self.translated_pane.edit_paragraph_requested.connect(self._edit_translated_paragraph)
        self.translated_pane.retranslate_paragraph_requested.connect(self._retranslate_single_paragraph)
        self.translated_pane.near_top.connect(self._maybe_load_prev_unit)
        self.translated_pane.near_bottom.connect(self._maybe_load_next_unit)
        self.translated_pane.zoom_requested.connect(self._adjust_zoom)
        self.translated_pane.refine_retranslate_requested.connect(
            lambda u, b, t: self._open_retranslate_dialog(preset_unit=u, preset_blocks=b, preset_sentences=t)
        )
        self.translated_stack.addWidget(self.translated_pane)

        tr_layout.addWidget(self.translated_stack, 1)
        self.splitter.addWidget(self.translated_card)
        self.splitter.setSizes([520, 520])
        body.addWidget(self.splitter)

        # Synchronized scrollbars + continuous unit position tracking
        if sb_orig := self.original_pane.verticalScrollBar():
            sb_orig.valueChanged.connect(lambda _v: self._on_pane_scrolled(source_is_orig=True))
        if sb_tr := self.translated_pane.verticalScrollBar():
            sb_tr.valueChanged.connect(lambda _v: self._on_pane_scrolled(source_is_orig=False))

        # Browser-style middle-click continuous auto-scroll across reading panes
        self._orig_autoscroll = _AutoScrollController(
            self.original_pane,
            near_top_cb=self._maybe_load_prev_unit,
            near_bottom_cb=self._maybe_load_next_unit,
            parent=self,
        )
        self._pdf_autoscroll = _AutoScrollController(self.pdf_canvas_scroll, parent=self)
        self._tr_autoscroll = _AutoScrollController(
            self.translated_pane,
            near_top_cb=self._maybe_load_prev_unit,
            near_bottom_cb=self._maybe_load_next_unit,
            parent=self,
        )

        # Right docked Markdown Notes panel
        self.notes_panel = SimpleCardWidget(self)
        self.notes_panel.setMinimumWidth(190)
        n_lay = QVBoxLayout(self.notes_panel)
        n_lay.setContentsMargins(10, 10, 10, 10)
        n_lay.setSpacing(6)

        n_hdr = QHBoxLayout()
        n_hdr.addWidget(StrongBodyLabel("Book Notes", self.notes_panel))
        n_hdr.addStretch(1)
        quote_btn = ToolButton(load_qta_icon("mdi6.format-quote-close"), self.notes_panel)
        quote_btn.setToolTip("Insert selected quote + Page/Chapter reference")
        quote_btn.clicked.connect(self._insert_quote_at_cursor)
        n_hdr.addWidget(quote_btn)
        new_note_btn = ToolButton(load_qta_icon("mdi6.plus"), self.notes_panel)
        new_note_btn.setToolTip("New Markdown note")
        new_note_btn.clicked.connect(self._create_new_note)
        n_hdr.addWidget(new_note_btn)
        del_note_btn = ToolButton(load_qta_icon("mdi6.delete-outline"), self.notes_panel)
        del_note_btn.setToolTip("Delete active note")
        del_note_btn.clicked.connect(self._delete_active_note)
        n_hdr.addWidget(del_note_btn)
        export_note_btn = ToolButton(load_qta_icon("mdi6.export-variant"), self.notes_panel)
        export_note_btn.setToolTip("Export book notes as Markdown…")
        export_note_btn.clicked.connect(self._export_book_notes)
        n_hdr.addWidget(export_note_btn)
        n_lay.addLayout(n_hdr)

        self.note_combo = ComboBox(self.notes_panel)
        self.note_combo.currentIndexChanged.connect(self._on_note_selected)
        n_lay.addWidget(self.note_combo)

        self.note_title_edit = LineEdit(self.notes_panel)
        self.note_title_edit.setPlaceholderText("Note title…")
        self.note_title_edit.textChanged.connect(lambda: self._note_save_timer.start())
        n_lay.addWidget(self.note_title_edit)

        self.note_mode_seg = SegmentedWidget(self.notes_panel)
        self.note_stack = QStackedWidget(self.notes_panel)
        self.note_mode_seg.addItem("edit", "Markdown", lambda: self.note_stack.setCurrentIndex(0))
        self.note_mode_seg.addItem("preview", "Preview", self._show_note_preview)
        self.note_mode_seg.setCurrentItem("edit")
        n_lay.addWidget(self.note_mode_seg)

        self.note_editor = TextEdit(self.notes_panel)
        self.note_editor.setAcceptRichText(False)
        self.note_editor.setPlaceholderText("Write Markdown study notes for this book…")
        self.note_editor.textChanged.connect(lambda: self._note_save_timer.start())
        self.note_stack.addWidget(self.note_editor)

        self.note_preview = QTextBrowser(self.notes_panel)
        attach_wheel_scroller(self.note_preview)
        self.note_stack.addWidget(self.note_preview)
        n_lay.addWidget(self.note_stack, 1)

        self.tools_stack = QStackedWidget(self)
        self.tools_stack.setMinimumWidth(180)
        self.side_tools: dict[ToggleToolButton, QWidget] = {}
        self._register_side_tool(self.notes_btn, self.notes_panel)
        self.vocab_panel = VocabularyPanel(self.store, self.controller.settings, self)
        self._register_side_tool(self.vocab_btn, self.vocab_panel)
        self.vocab_btn.toggled.connect(lambda on: self._show_words() if on else None)
        self.vocab_panel.close_requested.connect(self.vocab_btn.click)
        self.vocab_panel.changed.connect(self._words_changed)
        self.glossary_panel = GlossaryPanel(self.book_id, self.store, self)
        self._register_side_tool(self.glossary_btn, self.glossary_panel)
        self.glossary_panel.close_requested.connect(self.glossary_btn.click)
        self.cards_panel = AnkiPanel(self.book_id, self.store, self.controller.settings, self._is_epub, self)
        self._register_side_tool(self.cards_btn, self.cards_panel)
        self.cards_btn.toggled.connect(lambda on: self.cards_panel.refresh() if on else None)
        self.cards_panel.close_requested.connect(self.cards_btn.click)
        self.cards_panel.create_requested.connect(self._card_from_selection)
        self.cards_panel.jump_requested.connect(self._go_unit)
        self.cards_panel.open_anki_page_requested.connect(self._open_anki_page)
        self.cards_panel.expand_card_window_requested.connect(self._expand_anki_card_window)
        self.cards_panel.collection_changed.connect(self.anki_collection_changed.emit)
        body.addWidget(self.tools_stack)
        body.setStretchFactor(1, 1)
        self.tools_stack.hide()
        self._left_width = int(self.controller.settings.get("reader_left_width", 220))
        self._right_width = int(self.controller.settings.get("reader_right_width", 340))
        body.splitterMoved.connect(self._remember_widths)
        self.toc_btn.toggled.connect(self._restore_widths)
        outer.addWidget(body, 1)

        # Optional bottom status bar
        self.status_bar = QFrame(self)
        self.status_bar.setObjectName("ReaderStatusBar")
        self.status_bar.setFixedHeight(26)
        sb_lay = QHBoxLayout(self.status_bar)
        sb_lay.setContentsMargins(6, 2, 6, 0)
        sb_lay.setSpacing(14)

        self.status_location_lbl = CaptionLabel("", self.status_bar)
        self.status_location_lbl.setMinimumWidth(60)
        self.status_progress_lbl = CaptionLabel("", self.status_bar)
        self.status_translation_lbl = CaptionLabel("", self.status_bar)
        self.status_eta_lbl = CaptionLabel("", self.status_bar)

        sb_lay.addWidget(self.status_location_lbl, 1)
        sb_lay.addWidget(self.status_progress_lbl)
        sb_lay.addWidget(self.status_translation_lbl)
        sb_lay.addWidget(self.status_eta_lbl)
        outer.addWidget(self.status_bar)

        self._status_timer = QTimer(self)
        self._status_timer.setInterval(30000)
        self._status_timer.timeout.connect(self._update_status_bar)
        self.status_bar.setVisible(self._status_bar_visible)
        if self._status_bar_visible:
            self._status_timer.start()

        # Floating Focus Mode (F11) hover top bar & minimal progress pill
        self.focus_top_bar = QFrame(self)
        self.focus_top_bar.setObjectName("ReaderFocusTopBar")
        self.focus_top_bar.setFixedHeight(40)
        ft_lay = QHBoxLayout(self.focus_top_bar)
        ft_lay.setContentsMargins(14, 4, 10, 4)
        ft_lay.setSpacing(10)
        self.focus_title_lbl = StrongBodyLabel(self._book.display_title if self._book else "", self.focus_top_bar)
        ft_lay.addWidget(self.focus_title_lbl, 1)
        self.focus_unit_lbl = CaptionLabel("", self.focus_top_bar)
        ft_lay.addWidget(self.focus_unit_lbl)
        self.focus_exit_btn = PushButton(
            load_qta_icon("mdi6.fullscreen-exit"),
            "Exit Focus Mode (F11)",
            self.focus_top_bar,
        )
        self.focus_exit_btn.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.focus_exit_btn.setAccessibleName("Exit Focus Mode")
        self.focus_exit_btn.clicked.connect(self.exit_focus_mode)
        ft_lay.addWidget(self.focus_exit_btn)
        self.focus_top_bar.hide()

        self.focus_progress_pill = QFrame(self)
        self.focus_progress_pill.setObjectName("ReaderFocusPill")
        fp_lay = QHBoxLayout(self.focus_progress_pill)
        fp_lay.setContentsMargins(10, 4, 10, 4)
        fp_lay.setSpacing(6)
        self.focus_pill_lbl = CaptionLabel("", self.focus_progress_pill)
        fp_lay.addWidget(self.focus_pill_lbl)
        self.focus_progress_pill.hide()

        self.setMouseTracking(True)
        self.installEventFilter(self)
        self.focus_top_bar.installEventFilter(self)
        self.focus_top_bar.setMouseTracking(True)
        self.pdf_canvas_scroll.setMouseTracking(True)
        self.pdf_canvas_scroll.installEventFilter(self)
        if p_vp := self.pdf_canvas_scroll.viewport():
            p_vp.setMouseTracking(True)
            p_vp.installEventFilter(self)

        self._restore_widths()

    def _remember_widths(self, _pos: int, _index: int) -> None:
        left, _, right = self.workspace.sizes()
        if left:
            self._left_width = left
        if right:
            self._right_width = right

    def _restore_widths(self) -> None:
        if getattr(self, "_focus_mode", False):
            self.workspace.setSizes([0, max(180, self.width() - 20), 0])
            return
        avail = max(320, self.width() - 38)
        left = self._left_width if self.toc_btn.isChecked() else 0
        right = 0 if self.tools_stack.isHidden() else self._right_width
        min_center = 180
        if left + right > avail - min_center and left + right > 0:
            budget = max(120, avail - min_center)
            scale = budget / (left + right)
            if left and right:
                left = max(140, min(budget - 160, round(left * scale)))
                right = max(160, budget - left)
            elif left:
                left = max(140, budget)
            elif right:
                right = max(160, budget)
        center = max(min_center, avail - left - right)
        self.workspace.setSizes([left, center, right])

    def _set_retranslate_applicable(self, applicable: bool) -> None:
        self._retranslate_applicable = bool(applicable)
        self._relayout_toolbar()

    def _toolbar_collapsible_entries(self) -> list[tuple[str, QWidget]]:
        row1: list[tuple[str, QWidget]] = [("sync_scroll", self.sync_scroll_btn)]
        if hasattr(self, "pdf_canvas_btn"):
            row1.append(("pdf_canvas", self.pdf_canvas_btn))
        row1.append(("retranslate", self.retranslate_page_btn))
        row2: list[tuple[str, QWidget]] = [
            ("dict", self.dict_btn),
            ("history", self.history_btn),
            ("match", self.match_btn),
            ("speech", self.speech_btn),
            ("paper", self.paper_combo),
            ("font_inc", self.font_inc_btn),
            ("font_dec", self.font_dec_btn),
            ("zoom_in", self.zoom_in_btn),
            ("zoom_reset", self.zoom_reset_btn),
            ("zoom_out", self.zoom_out_btn),
            ("glossary", self.glossary_btn),
            ("vocab", self.vocab_btn),
            ("notes", self.notes_btn),
            ("cards", self.cards_btn),
            ("bookmark", self.bookmark_btn),
            ("search", self.search_btn),
        ]
        return row1 + row2

    def _relayout_toolbar(self) -> None:
        if not hasattr(self, "toolbar_host"):
            return
        avail = self.toolbar_host.width()
        if avail <= 0:
            avail = max(320, self.width() - 20)
        if self._is_epub:
            self.chapter_badge_lbl.setVisible(avail >= 700)
        else:
            self.chapter_badge_lbl.hide()

        def _req_width(widget: QWidget) -> int:
            hint = widget.sizeHint().width()
            if widget is self.paper_combo:
                hint = max(hint, 108)
            return max(hint, widget.minimumWidth())

        # Swap segmented view switch for compact combo when narrow so controls never clip
        use_compact_view = avail < 860
        self.view_mode_seg.setVisible(not use_compact_view)
        self.view_mode_combo.setVisible(use_compact_view)
        active_view_widget = self.view_mode_combo if use_compact_view else self.view_mode_seg

        spacing1 = self.toolbar_row1.spacing()
        core1: list[QWidget] = [self.nav_grp, active_view_widget, self.toolbar_overflow_btn]
        used1 = sum(_req_width(w) for w in core1) + spacing1 * (len(core1) - 1)

        row1_entries: list[tuple[str, QWidget]] = [("sync_scroll", self.sync_scroll_btn)]
        if hasattr(self, "pdf_canvas_btn"):
            row1_entries.append(("pdf_canvas", self.pdf_canvas_btn))
        if self._retranslate_applicable:
            row1_entries.append(("retranslate", self.retranslate_page_btn))
        else:
            self.retranslate_page_btn.hide()

        row2_entries: list[tuple[str, QWidget]] = [
            ("dict", self.dict_btn),
            ("history", self.history_btn),
            ("match", self.match_btn),
            ("speech", self.speech_btn),
            ("paper", self.paper_combo),
            ("font_inc", self.font_inc_btn),
            ("font_dec", self.font_dec_btn),
            ("zoom_in", self.zoom_in_btn),
            ("zoom_reset", self.zoom_reset_btn),
            ("zoom_out", self.zoom_out_btn),
            ("glossary", self.glossary_btn),
            ("vocab", self.vocab_btn),
            ("notes", self.notes_btn),
            ("cards", self.cards_btn),
            ("bookmark", self.bookmark_btn),
            ("search", self.search_btn),
        ]

        def _fit_row(
            entries: list[tuple[str, QWidget]], base_used: int, spacing: int
        ) -> tuple[set[QWidget], list[str]]:
            costs = [(k, w, _req_width(w) + spacing) for k, w in entries]
            total = base_used + sum(c for _, _, c in costs)
            hidden: set[QWidget] = set()
            overflow: list[str] = []
            for k, w, cost in costs:
                if total <= avail:
                    break
                hidden.add(w)
                overflow.append(k)
                total -= cost
            return hidden, overflow

        # Drop retranslate first on Row 1 before pdf_canvas / sync_scroll if cramped
        row1_drop_order = list(reversed(row1_entries))
        hidden1, over1 = _fit_row(row1_drop_order, used1, spacing1)
        for _k, w in row1_entries:
            w.setVisible(w not in hidden1)

        spacing2 = self.toolbar_row2.spacing()
        base2 = (_req_width(self.row2_pin_btn) + spacing2) if hasattr(self, "row2_pin_btn") else 0
        hidden2, over2 = _fit_row(row2_entries, base2, spacing2)
        for _k, w in row2_entries:
            w.setVisible(w not in hidden2)

        self._overflowed_controls = over1 + over2
        self.toolbar_host.updateGeometry()

    def _add_checkable_menu_action(
        self,
        menu: QMenu,
        label: str,
        checked: bool,
        unchecked_icon: str,
        *,
        checked_icon: str = "mdi6.check-circle",
        enabled: bool = True,
    ) -> Any:
        """Add a checkable QMenu action with an unmistakable accent icon when active.

        Qt hides the native QMenu checkmark whenever an action has an icon, so swapping
        to an accent-colored active icon keeps enabled toggles immediately readable.
        """
        icon = (
            load_colored_qta_icon(checked_icon, themeColor().name())
            if checked
            else load_qta_icon(unchecked_icon)
        )
        act = menu.addAction(icon, label)
        if act is not None:
            act.setCheckable(True)
            act.setChecked(checked)
            act.setEnabled(enabled)
        return act

    def _show_toolbar_overflow_menu(self) -> None:
        menu = QMenu(self)
        overflow = set(self._overflowed_controls)

        def _add_toggle_action(label: str, icon_name: str, btn: Any) -> None:
            act = self._add_checkable_menu_action(
                menu,
                label,
                bool(btn.isChecked()),
                icon_name,
                enabled=bool(btn.isEnabled()),
            )
            if act is not None:
                act.triggered.connect(btn.click)

        def _add_click_action(label: str, icon_name: str, btn: Any) -> None:
            act = menu.addAction(load_qta_icon(icon_name), label)
            if act is not None:
                act.setEnabled(bool(btn.isEnabled()))
                act.triggered.connect(btn.click)

        if "search" in overflow:
            _add_toggle_action("Search book (Ctrl+F)", "mdi6.magnify", self.search_btn)
        if "bookmark" in overflow:
            _add_click_action("Toggle bookmark", "mdi6.bookmark-outline", self.bookmark_btn)
        if "cards" in overflow:
            _add_toggle_action("Anki cards", "mdi6.cards-outline", self.cards_btn)
        if "notes" in overflow:
            _add_toggle_action("Book notes", "mdi6.note-text-outline", self.notes_btn)
        if "vocab" in overflow:
            _add_toggle_action("Vocabulary", "mdi6.format-list-bulleted-square", self.vocab_btn)
        if "glossary" in overflow:
            _add_toggle_action("Glossary", "mdi6.book-alphabet", self.glossary_btn)
        if "retranslate" in overflow and self._retranslate_applicable:
            _add_click_action("Re-translate…", "mdi6.refresh", self.retranslate_page_btn)
        if "pdf_canvas" in overflow and hasattr(self, "pdf_canvas_btn"):
            _add_toggle_action("PDF Page View", "mdi6.file-pdf-box", self.pdf_canvas_btn)
        if "sync_scroll" in overflow:
            _add_toggle_action("Sync side-by-side scroll", "mdi6.sync", self.sync_scroll_btn)

        if overflow & {"zoom_out", "zoom_reset", "zoom_in"}:
            zoom_menu = menu.addMenu(load_qta_icon("mdi6.magnify-plus-outline"), f"Zoom ({round(self._zoom * 100)}%)")
            if zoom_menu is not None:
                if act := zoom_menu.addAction("Zoom in (Ctrl++)"):
                    act.triggered.connect(lambda: self._adjust_zoom(1))
                if act := zoom_menu.addAction("Reset 100% (Ctrl+0)"):
                    act.triggered.connect(lambda: self._set_zoom(1.0))
                if act := zoom_menu.addAction("Zoom out (Ctrl+-)"):
                    act.triggered.connect(lambda: self._adjust_zoom(-1))

        if overflow & {"font_dec", "font_inc"}:
            font_menu = menu.addMenu(load_qta_icon("mdi6.format-size"), f"Font size ({self._font_size}pt)")
            if font_menu is not None:
                if act := font_menu.addAction("Increase font size"):
                    act.triggered.connect(lambda: self._adjust_font_size(1))
                if act := font_menu.addAction("Decrease font size"):
                    act.triggered.connect(lambda: self._adjust_font_size(-1))

        if "paper" in overflow:
            paper_menu = menu.addMenu(load_qta_icon("mdi6.palette-outline"), "Paper theme")
            if paper_menu is not None:
                for label, key in (("App Theme", "auto"), ("Light", "light"), ("Sepia", "sepia"), ("Dark", "dark")):
                    if act := paper_menu.addAction(label):
                        act.setCheckable(True)
                        act.setChecked(self._paper_theme == key)
                        act.triggered.connect(
                            lambda _c=False, k=key: self.paper_combo.setCurrentIndex(
                                max(0, self.paper_combo.findData(k))
                            )
                        )

        if "speech" in overflow:
            _add_toggle_action("Read aloud", "mdi6.volume-high", self.speech_btn)
        if "match" in overflow:
            _add_toggle_action("Match sentences on hover", "mdi6.text-search", self.match_btn)
        if "history" in overflow:
            _add_click_action("Translation history", "mdi6.history", self.history_btn)
        if "dict" in overflow:
            _add_toggle_action("Dictionary lookup", "mdi6.book-search-outline", self.dict_btn)

        if menu.actions():
            menu.addSeparator()

        status_act = self._add_checkable_menu_action(
            menu, "Show status bar", self._status_bar_visible, "mdi6.dock-bottom"
        )
        if status_act is not None:
            status_act.triggered.connect(lambda checked: self.set_status_bar_visible(bool(checked)))
        ribbon_act = self._add_checkable_menu_action(
            menu,
            "Auto-collapse secondary toolbar",
            self._collapsible_row2,
            "mdi6.pin-outline",
            checked_icon="mdi6.pin-off",
        )
        if ribbon_act is not None:
            ribbon_act.triggered.connect(lambda checked: self.set_collapsible_toolbar_row2(bool(checked)))
        focus_act = self._add_checkable_menu_action(
            menu, "Focus Mode (F11)", self._focus_mode, "mdi6.fullscreen"
        )
        if focus_act is not None:
            focus_act.triggered.connect(lambda _checked: self.toggle_focus_mode())
        settings_act = menu.addAction(load_qta_icon("mdi6.cog-outline"), "Open Reader Settings…")
        if settings_act is not None:
            settings_act.setEnabled(getattr(self.controller, "main_window", None) is not None)
            settings_act.triggered.connect(self._open_reader_settings)

        _apply_fluent_menu_style(menu)
        btn = self.toolbar_overflow_btn
        menu.exec(btn.mapToGlobal(QPoint(max(0, btn.width() - menu.sizeHint().width()), btn.height())))
        menu.deleteLater()

    def set_status_bar_visible(self, visible: bool) -> None:
        new_visible = bool(visible)
        changed = new_visible != self._status_bar_visible
        self._status_bar_visible = new_visible
        self.controller.settings.set("reader_status_bar_visible", self._status_bar_visible)
        if hasattr(self, "status_bar"):
            self.status_bar.setVisible(self._status_bar_visible)
        if hasattr(self, "_status_timer"):
            if self._status_bar_visible:
                self._update_status_bar()
                self._status_timer.start()
            else:
                self._status_timer.stop()
        if changed:
            self.status_bar_changed.emit(self._status_bar_visible)

    def set_collapsible_toolbar_row2(self, enabled: bool) -> None:
        new_val = bool(enabled)
        changed = new_val != self._collapsible_row2
        self._collapsible_row2 = new_val
        self.controller.settings.set("reader_collapsible_toolbar_row2", self._collapsible_row2)
        self._row2_collapse_timer.stop()
        self._row2_expanded = not self._collapsible_row2
        self._sync_row2_visibility()
        if changed:
            self.collapsible_row2_changed.emit(self._collapsible_row2)

    def _sync_row2_pin_indicator(self) -> None:
        if not hasattr(self, "row2_pin_btn"):
            return
        if self._collapsible_row2:
            self.row2_pin_btn.setIcon(load_colored_qta_icon("mdi6.pin-off", themeColor().name()))
            self.row2_pin_btn.setToolTip("Pin secondary toolbar open (auto-collapse is ON)")
        else:
            self.row2_pin_btn.setIcon(load_qta_icon("mdi6.pin-outline"))
            self.row2_pin_btn.setToolTip("Auto-collapse secondary toolbar (hover to expand)")

    def _sync_row2_visibility(self) -> None:
        if not hasattr(self, "toolbar_row2_widget"):
            return
        self._sync_row2_pin_indicator()
        if getattr(self, "_focus_mode", False):
            self.toolbar_row2_widget.hide()
            self.toolbar_ribbon_hint.hide()
            return
        if not self._collapsible_row2:
            self.toolbar_row2_widget.show()
            self.toolbar_ribbon_hint.hide()
        else:
            self.toolbar_row2_widget.setVisible(self._row2_expanded)
            self.toolbar_ribbon_hint.setVisible(not self._row2_expanded)
        if self.toolbar_row2_widget.isVisible():
            self._relayout_toolbar()

    def expand_toolbar_row2(self) -> None:
        if not self._collapsible_row2 or getattr(self, "_focus_mode", False):
            return
        self._row2_collapse_timer.stop()
        if not self._row2_expanded:
            self._row2_expanded = True
            self._sync_row2_visibility()

    def collapse_toolbar_row2(self) -> None:
        if not self._collapsible_row2:
            return
        self._row2_collapse_timer.stop()
        if self._row2_expanded:
            self._row2_expanded = False
            self._sync_row2_visibility()

    def _maybe_collapse_toolbar_row2(self) -> None:
        if not self._collapsible_row2 or not self._row2_expanded:
            return
        if QApplication.activePopupWidget() is not None:
            self._row2_collapse_timer.start()
            return
        if hasattr(self, "toolbar_host"):
            local_pos = self.toolbar_host.mapFromGlobal(QCursor.pos())
            if self.toolbar_host.rect().contains(local_pos):
                return
        self.collapse_toolbar_row2()

    def _active_toc_title(self) -> str:
        if not self._toc_entries:
            return ""
        toc_map = self.store.load_translated_toc(self.book_id, self._target_lang)
        chosen: TOCEntry | None = None
        for entry in self._toc_entries:
            if entry.unit_index <= self._current_unit:
                chosen = entry
            else:
                break
        if chosen is None:
            return ""
        keys = toc_title_keys(self._toc_entries)
        idx = self._toc_entries.index(chosen)
        key = keys[idx]
        return (toc_map.get(key, toc_map.get(chosen.title, "")) or chosen.title).strip()

    def _update_status_bar(self) -> None:
        if not hasattr(self, "status_bar") or self._doc is None:
            return
        total_units = max(1, self._doc.unit_count())
        toc_title = self._active_toc_title()
        if self._is_epub:
            base = f"Ch {self._current_unit + 1}/{total_units}"
            full_loc = f"{toc_title} ({base})" if toc_title else f"Chapter {self._current_unit + 1} / {total_units}"
        else:
            base = f"Page {self._current_unit + 1} / {total_units}"
            full_loc = (
                f"{base} · {toc_title}"
                if toc_title and toc_title.casefold() != f"page {self._current_unit + 1}"
                else base
            )
        avail_loc = max(120, self.status_location_lbl.width() if self.status_location_lbl.width() > 20 else 280)
        elided_loc = self.status_location_lbl.fontMetrics().elidedText(
            full_loc, Qt.TextElideMode.ElideRight, avail_loc
        )
        self.status_location_lbl.setText(elided_loc)
        self.status_location_lbl.setToolTip(full_loc)

        position = min(float(total_units), self._current_unit + self._current_unit_ratio)
        pct = max(0, min(100, round(100.0 * position / total_units)))
        self.status_progress_lbl.setText(f"{pct}%")
        if hasattr(self, "focus_pill_lbl"):
            self.focus_pill_lbl.setText(f"{base} · {pct}%")
            self.focus_unit_lbl.setText(elided_loc)
            self._reposition_focus_chrome()

        if self._translating_count > 0:
            tr_state = "Translating…"
        elif self._translated_unit is not None and self._translated_unit.translated_blocks:
            lang_code = self._target_lang.upper() if self._target_lang else ""
            tr_state = f"Translated ({lang_code})" if lang_code else "Translated"
        elif self._book is not None and self._book.format == "pdf" and not any(
            b.bbox is not None for b in self._source_blocks
        ):
            tr_state = "OCR needed"
        else:
            tr_state = "Untranslated"
        self.status_translation_lbl.setText(tr_state)

        from .reader_tools import format_duration

        elapsed = max(0, int(time.monotonic() - self._session_started))
        pace = self.store.reading_pace(self.book_id, elapsed, len(self._units_visited))
        if pace > 0.0:
            remaining_sec = max(0, int(pace * max(0.0, total_units - position)))
            self.status_eta_lbl.setText(f"{format_duration(remaining_sec)} left")
            self.status_eta_lbl.setToolTip(
                f"Estimated time remaining based on your pace ({format_duration(round(pace))} per unit)"
            )
        else:
            self.status_eta_lbl.setText("Estimating time left…")
            self.status_eta_lbl.setToolTip("Read a little longer to gather enough pace data for a time estimate.")

    def _register_side_tool(self, button: ToggleToolButton, panel: QWidget) -> None:
        self.tools_stack.addWidget(panel)
        self.side_tools[button] = panel
        button.toggled.connect(lambda checked: self._toggle_side_tool(button, checked))

    def _toggle_side_tool(self, button: ToggleToolButton, checked: bool) -> None:
        if not checked:
            if self.tools_stack.currentWidget() is self.side_tools[button]:
                self.tools_stack.hide()
            return
        self.tools_stack.setCurrentWidget(self.side_tools[button])
        for other in self.side_tools:
            if other is not button:
                other.setChecked(False)
        self.tools_stack.show()
        self._restore_widths()

    def _sync_title_bar_margins(self) -> None:
        if not hasattr(self, "_outer_layout"):
            return
        if getattr(self, "_focus_mode", False):
            self._outer_layout.setContentsMargins(10, 10, 10, 10)
            return
        tb_h = self.titleBar.height() if self.titleBar.isVisible() else 0
        self._outer_layout.setContentsMargins(10, tb_h + 4 if tb_h else 6, 10, 8)
        if self.titleBar.isVisible():
            self.titleBar.raise_()

    def _open_reader_settings(self) -> None:
        main = getattr(self.controller, "main_window", None)
        if main is None:
            return
        if hasattr(main, "open_reader") and hasattr(main, "_reader_content"):
            main.open_reader()
            page = main._reader_content()
            if hasattr(page, "_show_section"):
                page._show_section("settings")
            main.show()
            main.raise_()
            main.activateWindow()

    def _open_tts_settings(self) -> None:
        main = getattr(self.controller, "main_window", None)
        if main is None:
            return
        if hasattr(main, "open_reader") and hasattr(main, "_reader_content"):
            main.open_reader()
            page = main._reader_content()
            if hasattr(page, "open_settings_section"):
                page.open_settings_section("tts")
            elif hasattr(page, "_show_section"):
                page._show_section("settings")
            main.show()
            main.raise_()
            main.activateWindow()

    def _show_title_menu(self) -> None:
        menu = QMenu(self)
        focus_act = self._add_checkable_menu_action(
            menu, "Focus Mode (F11)", self._focus_mode, "mdi6.fullscreen"
        )
        status_act = self._add_checkable_menu_action(
            menu, "Show status bar", self._status_bar_visible, "mdi6.dock-bottom"
        )
        ribbon_act = self._add_checkable_menu_action(
            menu,
            "Auto-collapse secondary toolbar",
            self._collapsible_row2,
            "mdi6.pin-outline",
            checked_icon="mdi6.pin-off",
        )
        settings_act = menu.addAction(load_qta_icon("mdi6.cog-outline"), "Open Reader Settings…")
        if settings_act is not None:
            settings_act.setEnabled(getattr(self.controller, "main_window", None) is not None)
        _apply_fluent_menu_style(menu)
        btn = self._reader_title_bar.settings_btn
        chosen = menu.exec(btn.mapToGlobal(QPoint(0, btn.height())))
        menu.deleteLater()
        if chosen is focus_act:
            self.toggle_focus_mode()
        elif chosen is status_act:
            self.set_status_bar_visible(not self._status_bar_visible)
        elif chosen is ribbon_act:
            self.set_collapsible_toolbar_row2(not self._collapsible_row2)
        elif chosen is settings_act:
            self._open_reader_settings()

    def _disconnect_theme(self) -> None:
        for sig, slot in (
            (qconfig.themeChanged, self._apply_reader_styles),
            (qconfig.themeChanged, getattr(self, "_updateBackgroundColor", None)),
            (qconfig.themeChangedFinished, getattr(self, "_onThemeChangedFinished", None)),
        ):
            if slot is None:
                continue
            try:
                sig.disconnect(slot)
            except (RuntimeError, TypeError):
                pass

    def event(self, a0: QEvent | None) -> bool:
        if (
            a0 is not None
            and a0.type() == QEvent.Type.WindowStateChange
            and QApplication.platformName() == "offscreen"
        ):
            return QWidget.event(self, a0)
        return super().event(a0)

    def showEvent(self, a0: QShowEvent | None) -> None:
        super().showEvent(a0)
        if not hasattr(self, "controller"):
            return
        self._sync_title_bar_margins()
        self._relayout_toolbar()
        self._update_status_bar()
        if self._pending_initial_ratio > 0.0:
            QTimer.singleShot(0, self._apply_initial_scroll_ratio)
        elif self._pending_resume_indicator:
            QTimer.singleShot(40, self._show_last_read_indicator)

    def resizeEvent(self, a0: QResizeEvent | None) -> None:
        super().resizeEvent(a0)
        if not hasattr(self, "controller"):
            return
        if self.titleBar.isVisible():
            self.titleBar.raise_()
        if self.isVisible() and not self.isMaximized() and not self.isFullScreen() and not self._focus_mode:
            self._last_normal_size = QSize(self.size())
        if hasattr(self, "toolbar_host") and not self._focus_mode:
            self._relayout_toolbar()
        if hasattr(self, "workspace"):
            self._restore_widths()
        if hasattr(self, "status_bar") and self.status_bar.isVisible():
            self._update_status_bar()
        if hasattr(self, "focus_top_bar") and self._focus_mode:
            self._reposition_focus_chrome()

    def closeEvent(self, event: QCloseEvent | None) -> None:
        if self._focus_mode and self._focus_snapshot is not None:
            pre_normal = self._focus_snapshot.get("normal_size")
            normal_size = pre_normal if isinstance(pre_normal, QSize) and pre_normal.isValid() else self._last_normal_size
            pre_state = "maximized" if self._focus_snapshot.get("was_maximized") else "normal"
            save_window(
                self,
                self.controller.settings,
                "reader_window",
                normal_size=normal_size,
                state_override=pre_state,
            )
            self.controller.settings.set("reader_left_width", int(self._focus_snapshot.get("left_width", self._left_width)))
            self.controller.settings.set(
                "reader_right_width", int(self._focus_snapshot.get("right_width", self._right_width))
            )
        else:
            save_window(self, self.controller.settings, "reader_window", normal_size=self._last_normal_size)
            self.controller.settings.set("reader_left_width", self._left_width)
            self.controller.settings.set("reader_right_width", self._right_width)
        elapsed = max(0, int(time.monotonic() - self._session_started))
        self._rlog.info(
            "Reader",
            f"close elapsed_s={elapsed} units_visited={len(self._units_visited)} unit={self._current_unit}",
        )
        self.speech_bar.stop()
        self._orig_autoscroll.stop()
        self._pdf_autoscroll.stop()
        self._tr_autoscroll.stop()
        self.stats_timer.stop()
        if hasattr(self, "_status_timer"):
            self._status_timer.stop()
        self._note_save_timer.stop()
        self._progress_save_timer.stop()
        self._emphasis_timer.stop()
        self._restore_seq += 1
        self.original_pane.clear_last_read_marker()
        self.translated_pane.clear_last_read_marker()
        self._search_debounce_timer.stop()
        self._row2_collapse_timer.stop()
        self._search_cancel_event.set()
        self._search_token += 1
        if self._local_card_window is not None:
            self._local_card_window.close()
            self._local_card_window = None
        self.pdf_canvas_scroll.dispose()
        self._flush_active_note()
        self._persist_current_progress()
        if self._book is not None:
            self.store.record_session(ReaderSession.create(self.book_id, elapsed, len(self._units_visited)))
        if self._doc is not None:
            self._doc.close()
            self._doc = None
        self._disconnect_theme()
        self.window_closed.emit(self.book_id)
        QWidget.closeEvent(self, event)

    def _persist_current_progress(self) -> None:
        if self._book is None:
            return
        if self._pending_restore_pos is not None:
            unit_idx = self._pending_restore_pos[0]
            ratio = self._pending_restore_pos[3]
            self.store.update_book_progress(self.book_id, unit_idx, ratio, mark_opened=True)
            self.progress_saved.emit(self.book_id)
            return
        if self._pending_initial_ratio > 0.0:
            ratio = self._pending_initial_ratio
        elif (pane := self._active_text_pane()) is not None:
            ratio = pane.unit_scroll_fraction(self._current_unit)
            self._current_unit_ratio = ratio
        elif self._is_epub:
            ratio = self._current_unit_ratio
        else:
            ratio = 0.0
        self.store.update_book_progress(self.book_id, self._current_unit, ratio, mark_opened=True)
        self.progress_saved.emit(self.book_id)

    def reload_from_store(self) -> None:
        """Refresh book metadata & current page view after a background batch job finishes."""
        latest = self.store.get_book(self.book_id)
        if latest is None:
            return
        reopen = latest.effective_read_path != (self._book.effective_read_path if self._book else None)
        self._book = latest
        self.setWindowTitle(f"{self._book.display_title} — Screen Translate Reader")
        if reopen:
            if self._doc is not None:
                self._doc.close()
            self._doc = DocumentReader(self._book)
            self._is_epub = self._book.format == "epub"
            if self._is_epub:
                self._epub_page_offsets, self._epub_total_pages = self._doc.epub_virtual_page_map()
        if self._book.format == "pdf" and self._doc is not None:
            self.pdf_canvas_scroll.set_document(
                self._doc.all_pdf_page_sizes(),
                self._pdf_page_worker,
                lens_mode=self._view_mode == "lens",
                zoom=self._zoom,
                jump_to=self._current_unit,
            )
        self._load_toc_and_sidebar()
        saved_ratio = self._current_unit_ratio
        self._render_stream_from(self._current_unit)
        if self._is_epub and saved_ratio > 0.0:
            QTimer.singleShot(25, lambda u=self._current_unit, r=saved_ratio: self._apply_unit_ratio(u, r))

    def on_external_translation_updated(self, *, target_lang: str = "", completed: bool = False) -> None:
        """Live-update an open ReaderWindow as batch translation progresses or completes."""
        if self._doc is None or self._book is None:
            return
        latest = self.store.get_book(self.book_id)
        if latest is None:
            return
        self._book = latest
        self.setWindowTitle(f"{self._book.display_title} — Screen Translate Reader")

        lang_cleaned = target_lang.strip()
        lang_switched = False
        if lang_cleaned and lang_cleaned != self._target_lang and (completed or self._translated_unit is None):
            self._target_lang = lang_cleaned
            self.prompt_target_combo.blockSignals(True)
            self.prompt_target_combo.select_code(lang_cleaned)
            self.prompt_target_combo.blockSignals(False)
            lang_switched = True

        self._load_toc_and_sidebar()
        if self._book.format == "pdf":
            if completed:
                self.pdf_canvas_scroll.invalidate_all()
            else:
                self.pdf_canvas_scroll.invalidate_page(self._current_unit)

        new_tr = self.store.load_translation(self.book_id, self._current_unit, self._target_lang)
        needs_rerender = completed or lang_switched or (self._translated_unit is None and new_tr is not None)
        if needs_rerender:
            saved_u = self._current_unit
            saved_ratio = self._current_unit_ratio
            self._render_stream_from(saved_u)
            if self._is_epub and saved_ratio > 0.0:
                QTimer.singleShot(25, lambda u=saved_u, r=saved_ratio: self._apply_unit_ratio(u, r))

        if completed:
            InfoBar.success(
                title="Translation ready",
                content="Translated book & TOC loaded into the Reader.",
                orient=Qt.Orientation.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=5000,
                parent=self,
            )

    def _load_toc_and_sidebar(self) -> None:
        assert self._doc is not None
        if self.speech_bar.isVisible():
            self.speech_bar.sync_book()
        toc_map = self.store.load_translated_toc(self.book_id, self._target_lang)
        self._toc_entries = self._doc.toc()
        self.toc_list.blockSignals(True)
        self.toc_list.clear()
        for key, entry in zip(toc_title_keys(self._toc_entries), self._toc_entries, strict=True):
            indent = "  " * min(3, entry.level)
            display_title = toc_map.get(key, toc_map.get(entry.title, "")).strip() or entry.title
            it = QListWidgetItem(f"{indent}{display_title}")
            if display_title != entry.title:
                it.setToolTip(f"{display_title}\nOriginal: {entry.title}")
            it.setData(Qt.ItemDataRole.UserRole, entry.unit_index)
            self.toc_list.addItem(it)
        self.toc_list.blockSignals(False)

        self._refresh_marks_sidebar()
        self._sync_active_toc_row()
        self._update_status_bar()

    def _refresh_marks_sidebar(self) -> None:
        if not hasattr(self, "marks_panel"):
            return
        self.marks_panel.set_data(
            bookmarks=self.store.list_bookmarks(self.book_id),
            highlights=self.store.list_highlights(self.book_id),
            notes=self.store.list_notes(self.book_id),
            toc_entries=self._toc_entries,
            is_pdf=bool(self._book and self._book.format == "pdf"),
            target_lang=self._target_lang,
        )
        self._update_status_bar()

    def _edit_toc_at(self, pos: QPoint) -> None:
        if item := self.toc_list.itemAt(pos):
            menu = QMenu(self.toc_list)
            edit = menu.addAction(load_qta_icon("mdi6.playlist-edit"), "Edit contents…")
            if menu.exec(self.toc_list.viewport().mapToGlobal(pos)) is edit:
                self._edit_toc(self.toc_list.row(item))
            menu.deleteLater()

    def _edit_toc(self, row: int) -> None:
        if self._book is not None and edit_toc_titles(
            self._book, self._toc_entries, self.store, self.controller, self._target_lang, self, row
        ):
            self._load_toc_and_sidebar()
            self.book_data_changed.emit(self.book_id)

    def _on_toc_clicked(self, item: QListWidgetItem) -> None:
        idx = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(idx, int):
            self._jump_to_unit(idx)

    def _jump_to_bookmark(self, bm: ReaderBookmark) -> None:
        self._jump_to_unit(bm.unit_index)
        ratio = max(0.0, min(1.0, float(bm.scroll_ratio)))
        if ratio > 0.0 and self.original_stack.currentWidget() is not self.pdf_canvas_scroll:
            self._apply_unit_ratio(bm.unit_index, ratio)
            QTimer.singleShot(25, lambda u=bm.unit_index, r=ratio: self._apply_unit_ratio(u, r))

    def _rename_bookmark(self, bookmark_id: str, new_label: str) -> None:
        self.store.update_bookmark_label(bookmark_id, new_label)
        self._refresh_marks_sidebar()
        self.book_data_changed.emit(self.book_id)

    def _delete_bookmark(self, bookmark_id: str) -> None:
        self.store.delete_bookmark(bookmark_id)
        self._refresh_marks_sidebar()
        self._sync_unit_controls()
        self.book_data_changed.emit(self.book_id)

    def _clear_emphasis_layers(self) -> None:
        if hasattr(self, "original_pane"):
            self.original_pane.set_layer("emphasis", [])
        if hasattr(self, "translated_pane"):
            self.translated_pane.set_layer("emphasis", [])

    def _emphasize_pane_range(self, pane: _ReaderTextPane, abs_start: int, abs_end: int) -> None:
        doc = pane.document()
        if doc is None:
            return
        max_pos = max(0, doc.characterCount() - 1)
        s = max(0, min(max_pos, abs_start))
        e = max(s, min(max_pos, abs_end))
        cur = QTextCursor(doc)
        cur.setPosition(s)
        self._syncing_scroll = True
        try:
            pane.setTextCursor(cur)
            pane.ensureCursorVisible()
            if (vp := pane.viewport()) is not None and (sb := pane.verticalScrollBar()) is not None:
                rect = pane.cursorRect(cur)
                delta = rect.center().y() - (vp.height() // 2)
                sb.setValue(max(sb.minimum(), min(sb.maximum(), sb.value() + delta)))
        finally:
            self._syncing_scroll = False

        mark = QTextEdit.ExtraSelection()
        mark.cursor = QTextCursor(doc)
        mark.cursor.setPosition(s)
        mark.cursor.setPosition(e, QTextCursor.MoveMode.KeepAnchor)
        col = themeColor()
        col.setAlpha(115)
        mark.format.setBackground(col)
        other = self.translated_pane if pane is self.original_pane else self.original_pane
        other.set_layer("emphasis", [])
        pane.set_layer("emphasis", [mark])
        self._emphasis_timer.stop()
        self._emphasis_timer.start()

    def _jump_to_highlight(self, hl: ReaderHighlight) -> None:
        is_orig = hl.target_lang == ""
        is_legacy = hl.target_lang == "*"
        needs_rerender = False
        if not is_orig and not is_legacy:
            if hl.target_lang and hl.target_lang != self._target_lang:
                self.prompt_target_combo.blockSignals(True)
                self.prompt_target_combo.select_code(hl.target_lang)
                self.prompt_target_combo.blockSignals(False)
                self._target_lang = hl.target_lang
                needs_rerender = True
            if self._view_mode in {"original", "lens"}:
                self._apply_view_mode("side_by_side")
                needs_rerender = False
        elif is_orig:
            if not self._is_epub and self._pdf_show_page_image:
                self.pdf_canvas_btn.setChecked(False)
            if self._view_mode == "lens":
                has_tr = self.store.load_translation(self.book_id, hl.unit_index, self._target_lang) is not None
                self._apply_view_mode("side_by_side" if has_tr else "original")
                needs_rerender = False
            elif self._view_mode == "translated":
                self._apply_view_mode("side_by_side")
                needs_rerender = False

        if is_legacy:
            panes: tuple[_ReaderTextPane, ...] = (self.translated_pane, self.original_pane)
        else:
            panes = (self.original_pane,) if is_orig else (self.translated_pane,)

        if self._current_unit != hl.unit_index:
            self._jump_to_unit(hl.unit_index)
        elif needs_rerender or hl.unit_index not in panes[0]._loaded_units:
            self._render_stream_from(hl.unit_index)

        for pane in panes:
            if pane is self.translated_pane and self.translated_stack.currentWidget() is not self.translated_pane:
                continue
            span = pane.find_highlight_span(hl)
            if span is not None:
                self._emphasize_pane_range(pane, span[0], span[1])
                return

        if not is_orig and not is_legacy and self.translated_stack.currentWidget() is not self.translated_pane:
            InfoBar.warning(
                "Translation unavailable",
                "Translate this page first to view highlights in the translated pane.",
                duration=4000,
                parent=self,
            )
            return
        InfoBar.warning(
            "Highlight passage changed",
            "The passage moved or changed since this highlight was created.",
            duration=4000,
            parent=self,
        )

    def _recolor_highlight(self, highlight_id: str, color: str) -> None:
        self.store.update_highlight(highlight_id, color=color)
        self.original_pane.recolor_highlight(highlight_id, color)
        self.translated_pane.recolor_highlight(highlight_id, color)
        self._refresh_marks_sidebar()
        self.book_data_changed.emit(self.book_id)

    def _delete_highlight(self, highlight_id: str) -> None:
        self.store.delete_highlight(highlight_id)
        self.original_pane.remove_highlight(highlight_id)
        self.translated_pane.remove_highlight(highlight_id)
        self._refresh_marks_sidebar()
        self.book_data_changed.emit(self.book_id)

    def _link_note_for_highlight(self, hl: ReaderHighlight) -> None:
        self._flush_active_note()
        if hl.note_id and (existing := self.store.get_note(hl.note_id)):
            self._open_mark_note(existing)
            return
        prefix = "Page" if (self._book and self._book.format == "pdf") else "Chapter"
        created = self.store.save_note(
            ReaderNote.create(
                self.book_id,
                f"{prefix} {hl.unit_index + 1} Highlight Note",
                f"> {hl.selected_text}\n\n",
                unit_index=hl.unit_index,
                quote_text=hl.selected_text,
            )
        )
        self.store.update_highlight(hl.id, note_id=created.id)
        self._load_notes(select_id=created.id)
        self.notes_btn.setChecked(True)
        self.note_editor.setFocus()
        self._refresh_marks_sidebar()
        self.book_data_changed.emit(self.book_id)

    def _open_mark_note(self, note: ReaderNote) -> None:
        self._flush_active_note()
        latest = self.store.get_note(note.id) or note
        self._load_notes(select_id=latest.id)
        self.notes_btn.setChecked(True)
        if latest.unit_index >= 0 and latest.unit_index != self._current_unit:
            self._jump_to_unit(latest.unit_index)
        self.note_editor.setFocus()

    def _jump_to_mark_note(self, note: ReaderNote) -> None:
        if note.unit_index >= 0:
            self._jump_to_unit(note.unit_index)
        self._open_mark_note(note)

    def _delete_mark_note(self, note_id: str) -> None:
        for hl in self.store.list_highlights(self.book_id):
            if hl.note_id == note_id:
                self.store.update_highlight(hl.id, clear_note=True)
        self.store.delete_note(note_id)
        if self._active_note_id == note_id:
            self._active_note_id = ""
        self._load_notes()
        self._refresh_marks_sidebar()
        self.book_data_changed.emit(self.book_id)

    def _export_filtered_marks(self) -> None:
        self._flush_active_note()
        if self._book is None:
            return
        bms, hls, notes = self.marks_panel.filtered_marks()
        if not (bms or hls or notes):
            InfoBar.info("Export Marks", "No marks match the current filters.", duration=3000, parent=self)
            return
        safe_name = "".join(c if c.isalnum() or c in {"-", "_"} else "_" for c in self._book.title).strip("_") or "marks"
        filename, _ = QFileDialog.getSaveFileName(
            self,
            "Export Filtered Marks",
            f"{safe_name}_marks.md",
            "Markdown (*.md);;Plain text (*.txt);;JSON (*.json)",
        )
        if not filename:
            return
        path = Path(filename)
        fmt = path.suffix.lstrip(".").lower() or "md"
        export_notes_document(
            path,
            books={self._book.id: self._book},
            notes=notes,
            highlights=hls,
            bookmarks=bms,
            fmt=fmt,
        )
        InfoBar.success("Exported Marks", f"Saved filtered marks to {path.name}.", duration=3000, parent=self)

    def _go_unit(self, unit_index: int) -> None:
        self._jump_to_unit(unit_index)

    def _step_page(self, delta: int) -> None:
        if not self._is_epub:
            self._jump_to_unit(self._current_unit + delta)
            return
        self._jump_to_page_spinner(self._current_vpage + delta)

    def _jump_to_page_spinner(self, spin_idx: int) -> None:
        if not self._is_epub:
            self._jump_to_unit(spin_idx)
            return
        if self._epub_total_pages <= 0:
            self._jump_to_unit(spin_idx)
            return
        clamped_vp = max(0, min(self._epub_total_pages - 1, int(spin_idx)))
        target_u, target_ratio = self._epub_unit_and_ratio_for_page(clamped_vp)
        self._pending_initial_ratio = 0.0
        self._pending_restore_pos = None
        self._restore_seq += 1
        self._current_vpage = clamped_vp
        self._current_unit_ratio = target_ratio
        if (
            target_u == self._current_unit
            and target_u in self.original_pane._loaded_units
            and self.original_stack.currentWidget() is self.original_pane
        ):
            self._current_unit = target_u
            self._units_visited.add(target_u)
            self._apply_unit_ratio(target_u, target_ratio)
            self._sync_unit_controls()
            self._persist_current_progress()
            return
        self._current_unit = target_u
        self._units_visited.add(target_u)
        self._render_stream_from(target_u)
        self._persist_current_progress()
        if target_ratio > 0.0:
            QTimer.singleShot(25, lambda u=target_u, r=target_ratio: self._apply_unit_ratio(u, r))

    def _jump_to_unit(self, unit_index: int) -> None:
        if self._doc is None:
            return
        total = max(1, self._doc.unit_count())
        clamped = max(0, min(total - 1, int(unit_index)))
        if clamped == self._current_unit and (
            (not self._is_epub and self.original_pane._loaded_units)
            or self.original_stack.currentWidget() is self.pdf_canvas_scroll
        ):
            return
        self._pending_initial_ratio = 0.0
        self._pending_restore_pos = None
        self._restore_seq += 1
        self._current_unit = clamped
        self._current_unit_ratio = 0.0
        self._current_vpage = self._epub_virtual_page_for(clamped, 0.0) if self._is_epub else clamped
        self._units_visited.add(clamped)
        self._sync_unit_controls()
        self._persist_current_progress()
        if self.original_stack.currentWidget() is self.pdf_canvas_scroll:
            self._source_blocks = self._extract_unit_blocks(clamped)
            self.pdf_canvas_scroll.scroll_to_page(clamped)
            self._sync_pdf_translated_pane(clamped)
            self._update_lens_banner()
            return
        self._render_stream_from(clamped)

    def _sync_active_toc_row(self) -> None:
        if not self._toc_entries or self.toc_list.count() != len(self._toc_entries):
            return
        active_row = -1
        for i, entry in enumerate(self._toc_entries):
            if entry.unit_index <= self._current_unit:
                active_row = i
            else:
                break
        if active_row >= 0 and self.toc_list.currentRow() != active_row:
            self.toc_list.blockSignals(True)
            self.toc_list.setCurrentRow(active_row)
            if item := self.toc_list.item(active_row):
                self.toc_list.scrollToItem(item)
            self.toc_list.blockSignals(False)

    def _sync_unit_controls(self) -> None:
        if self._doc is None:
            return
        if self._is_epub:
            total_pages = max(1, self._epub_total_pages)
            val = max(1, min(total_pages, self._current_vpage + 1))
            self.unit_spin.blockSignals(True)
            self.unit_spin.setRange(1, total_pages)
            self.unit_spin.setValue(val)
            self.unit_spin.blockSignals(False)
            self.unit_total_lbl.setText(f"/ {total_pages}")
            self.chapter_badge_lbl.setText(f"Ch {self._current_unit + 1}/{self._doc.unit_count()}")
            self.prev_btn.setEnabled(self._current_vpage > 0)
            self.next_btn.setEnabled(self._current_vpage + 1 < total_pages)
        else:
            total = max(1, self._doc.unit_count())
            self.unit_spin.blockSignals(True)
            self.unit_spin.setRange(1, total)
            self.unit_spin.setValue(self._current_unit + 1)
            self.unit_spin.blockSignals(False)
            self.unit_total_lbl.setText(f"/ {total}")
            self.prev_btn.setEnabled(self._current_unit > 0)
            self.next_btn.setEnabled(self._current_unit + 1 < total)
        is_bookmarked = any(bm.unit_index == self._current_unit for bm in self.store.list_bookmarks(self.book_id))
        self.bookmark_btn.setIcon(
            load_colored_qta_icon("mdi6.bookmark", themeColor().name())
            if is_bookmarked
            else load_qta_icon("mdi6.bookmark-outline")
        )
        self._sync_active_toc_row()
        self._update_status_bar()

    def _extract_unit_blocks(self, unit_index: int) -> list[ReaderBlock]:
        if self._doc is None:
            return []
        reflow_mode = str(self.controller.settings.get("reader_reflow_mode", "auto") or "auto")
        strip_hf = bool(self.controller.settings.get("reader_strip_headers_footers", True))
        cross_merge = bool(self.controller.settings.get("reader_cross_page_merge", False))
        return self._doc.extract_unit_blocks(
            unit_index,
            reflow_mode=reflow_mode,
            strip_headers_footers=strip_hf,
            cross_page_merge=cross_merge,
        )

    def _render_stream_from(self, start_unit: int) -> None:
        self.speech_bar.stop()
        if self._doc is None or self._book is None:
            return
        started_at = time.monotonic()
        self.translated_pane.highlight_language = self._target_lang
        self._sync_unit_controls()
        self._source_blocks = self._extract_unit_blocks(start_unit)

        highlights = self.store.list_highlights(self.book_id, start_unit)
        images = self._doc.extract_epub_chapter_images(start_unit) if self._book.format == "epub" else []
        font_family = str(self.controller.settings.get("reader_font_family", "") or "")
        line_h = float(self.controller.settings.get("reader_line_height", 1.65))
        base_width = int(self.controller.settings.get("reader_max_width", self._max_col_width))
        self._max_col_width = base_width
        eff_font_size = max(4, round(self._font_size * self._zoom))
        eff_col_width = max(140, round(base_width * self._zoom))

        use_virtual_pdf = self._book.format == "pdf" and (self._view_mode == "lens" or self._pdf_show_page_image)
        if use_virtual_pdf:
            self.original_stack.setCurrentWidget(self.pdf_canvas_scroll)
            if not self.pdf_canvas_scroll._page_sizes:
                self.pdf_canvas_scroll.set_document(
                    self._doc.all_pdf_page_sizes(),
                    self._pdf_page_worker,
                    lens_mode=self._view_mode == "lens",
                    zoom=self._zoom,
                    jump_to=start_unit,
                )
            else:
                self.pdf_canvas_scroll.set_lens_mode(self._view_mode == "lens")
                self.pdf_canvas_scroll.scroll_to_page(start_unit)
            self._sync_pdf_translated_pane(start_unit)
            self._update_lens_banner()
            elapsed_ms = int((time.monotonic() - started_at) * 1000)
            if elapsed_ms >= 1200:
                self._rlog.warning("Reader.Render", f"slow stream unit={start_unit} surface=virtual_pdf elapsed_ms={elapsed_ms}")
            return

        self._translated_unit = self.store.load_translation(self.book_id, start_unit, self._target_lang)
        orig_tuples = [(b.index, b.text, b.tag) for b in self._source_blocks]
        self._syncing_scroll = True
        try:
            self.original_pane.set_blocks(
                start_unit,
                orig_tuples,
                highlights=highlights,
                images=images,
                font_family=font_family,
                font_size=eff_font_size,
                line_height=line_h,
                max_col_width=eff_col_width,
            )

            # Render translated stack OR untranslated prompt
            has_translated_blocks = bool(
                self._translated_unit is not None and self._translated_unit.translated_blocks
            )
            is_image_only_chapter = (
                not self._source_blocks
                and bool(images)
                and (
                    self._translated_unit is not None
                    or (self._target_lang in (self._book.target_langs or ()))
                )
            )
            if has_translated_blocks or is_image_only_chapter:
                tag_by_idx = {b.index: b.tag for b in self._source_blocks}
                tr_tuples = (
                    [
                        (tb.index, tb.text, tag_by_idx.get(tb.index, "p"))
                        for tb in self._translated_unit.translated_blocks
                    ]
                    if self._translated_unit is not None
                    else []
                )
                self.translated_pane.set_blocks(
                    start_unit,
                    tr_tuples,
                    highlights=highlights,
                    images=images,
                    font_family=font_family,
                    font_size=eff_font_size,
                    line_height=line_h,
                    max_col_width=eff_col_width,
                )
                self.translated_stack.setCurrentWidget(self.translated_pane)
                self._set_retranslate_applicable(
                    self._view_mode in {"translated", "side_by_side"} and bool(self._source_blocks)
                )
            else:
                if self._is_epub:
                    p_s, p_e = self._epub_unit_page_range(start_unit)
                    self.prompt_title.setText(
                        f"Chapter {start_unit + 1} (Pages {p_s}-{p_e} / {self._epub_total_pages}) hasn't been translated yet"
                    )
                else:
                    self.prompt_title.setText(f"This page ({start_unit + 1}) hasn't been translated yet")
                self.translated_stack.setCurrentWidget(self.untranslated_panel)
                self._set_retranslate_applicable(False)
        finally:
            self._syncing_scroll = False

        self.scanned_lens_banner.hide()
        self.original_stack.setCurrentWidget(self.original_pane)
        self._relayout_toolbar()
        self._update_status_bar()
        self._apply_search_highlights()
        elapsed_ms = int((time.monotonic() - started_at) * 1000)
        if elapsed_ms >= 1200:
            self._rlog.warning(
                "Reader.Render",
                f"slow stream unit={start_unit} blocks={len(self._source_blocks)} elapsed_ms={elapsed_ms}",
            )
        QTimer.singleShot(0, self._ensure_scrollable_fill)

    def _sync_pdf_translated_pane(self, page_idx: int) -> None:
        """Keep ``translated_pane`` and toolbar state synced to *page_idx* in Virtual PDF Page View."""
        self.speech_bar.stop()
        if self._doc is None or self._book is None:
            return
        self._translated_unit = self.store.load_translation(self.book_id, page_idx, self._target_lang)
        font_family = str(self.controller.settings.get("reader_font_family", "") or "")
        line_h = float(self.controller.settings.get("reader_line_height", 1.65))
        eff_font_size = max(4, round(self._font_size * self._zoom))
        eff_col_width = max(140, round(self._max_col_width * self._zoom))

        if self._translated_unit is not None and self._translated_unit.translated_blocks:
            src_for_tags = self._translated_unit.source_blocks or self._source_blocks
            tag_by_idx = {b.index: b.tag for b in src_for_tags}
            tr_tuples = [
                (tb.index, tb.text, tag_by_idx.get(tb.index, "p"))
                for tb in self._translated_unit.translated_blocks
            ]
            self.translated_pane.set_blocks(
                page_idx,
                tr_tuples,
                highlights=self.store.list_highlights(self.book_id, page_idx),
                images=[],
                font_family=font_family,
                font_size=eff_font_size,
                line_height=line_h,
                max_col_width=eff_col_width,
            )
            self.translated_stack.setCurrentWidget(self.translated_pane)
            self._set_retranslate_applicable(self._view_mode in {"translated", "side_by_side"})
        else:
            self.prompt_title.setText(f"This page ({page_idx + 1}) hasn't been translated yet")
            self.translated_stack.setCurrentWidget(self.untranslated_panel)
            self._set_retranslate_applicable(False)
        self._relayout_toolbar()
        self._update_status_bar()

    def _ensure_scrollable_fill(self) -> None:
        """Pre-append upcoming chapters/pages until the continuous stream fills the viewport."""
        if self._doc is None or self._book is None or not self.original_pane._loaded_units:
            return
        if self._pending_restore_pos is not None:
            return
        if self.original_stack.currentWidget() is not self.original_pane:
            return
        active_pane = self._active_text_pane()
        if active_pane is None or not active_pane.isVisible():
            return
        vp = active_pane.viewport()
        if vp is None or vp.width() < 40:
            return
        sb = active_pane.verticalScrollBar()
        if sb is None:
            return
        min_runway = max(240, vp.height())
        appended = 0
        while sb.maximum() < min_runway and appended < 6:
            last_unit = self.original_pane._loaded_units[-1]
            if last_unit + 1 >= self._doc.unit_count():
                break
            self._maybe_load_next_unit()
            appended += 1

    def _maybe_load_next_unit(self) -> None:
        """Append the next page/chapter into the continuous reading stream (Kodoo style)."""
        if self._syncing_scroll or self._loading_next_unit or self._doc is None or self._book is None or not self.original_pane._loaded_units:
            return
        if self.original_stack.currentWidget() is not self.original_pane:
            return
        next_unit = self.original_pane._loaded_units[-1] + 1
        if next_unit >= self._doc.unit_count():
            return

        self._loading_next_unit = True
        self._syncing_scroll = True
        started_at = time.monotonic()
        try:
            font_size = max(4, round(self._font_size * self._zoom))
            line_h = float(self.controller.settings.get("reader_line_height", 1.65))
            blocks = self._extract_unit_blocks(next_unit)
            images = self._doc.extract_epub_chapter_images(next_unit) if self._book.format == "epub" else []
            sep = self._doc.unit_label(next_unit)
            hls = self.store.list_highlights(self.book_id, next_unit)
            self.original_pane.append_unit(
                next_unit,
                [(b.index, b.text, b.tag) for b in blocks],
                highlights=hls,
                images=images,
                separator_label=sep,
                font_size=font_size,
                line_height=line_h,
            )

            if self.translated_stack.currentWidget() is self.translated_pane:
                tr_unit = self.store.load_translation(self.book_id, next_unit, self._target_lang)
                if tr_unit is not None and tr_unit.translated_blocks:
                    tag_by_idx = {b.index: b.tag for b in blocks}
                    tr_tuples = [(tb.index, tb.text, tag_by_idx.get(tb.index, "p")) for tb in tr_unit.translated_blocks]
                elif images and not blocks:
                    tr_tuples = []
                else:
                    tr_tuples = [(0, f"[{sep} is not translated yet — click 'Translate' or jump here to translate]", "p")]
                self.translated_pane.append_unit(
                    next_unit,
                    tr_tuples,
                    highlights=hls,
                    images=images,
                    separator_label=sep,
                    font_size=font_size,
                    line_height=line_h,
                )
        finally:
            self._syncing_scroll = False
            self._loading_next_unit = False
        self._apply_search_highlights()
        elapsed_ms = int((time.monotonic() - started_at) * 1000)
        if elapsed_ms >= 1200:
            self._rlog.warning("Reader.Render", f"slow append unit={next_unit} elapsed_ms={elapsed_ms}")

    def _maybe_load_prev_unit(self) -> None:
        """Prepend the previous page/chapter smoothly when scrolling up to the top."""
        if self._syncing_scroll or self._loading_prev_unit or self._doc is None or self._book is None or not self.original_pane._loaded_units:
            return
        if self.original_stack.currentWidget() is not self.original_pane:
            return
        prev_unit = self.original_pane._loaded_units[0] - 1
        if prev_unit < 0:
            return

        self._loading_prev_unit = True
        self._syncing_scroll = True
        started_at = time.monotonic()
        try:
            font_size = max(4, round(self._font_size * self._zoom))
            line_h = float(self.controller.settings.get("reader_line_height", 1.65))
            blocks = self._extract_unit_blocks(prev_unit)
            images = self._doc.extract_epub_chapter_images(prev_unit) if self._book.format == "epub" else []
            sep = self._doc.unit_label(self.original_pane._loaded_units[0])
            hls = self.store.list_highlights(self.book_id, prev_unit)
            self.original_pane.prepend_unit(
                prev_unit,
                [(b.index, b.text, b.tag) for b in blocks],
                highlights=hls,
                images=images,
                separator_label=sep,
                font_size=font_size,
                line_height=line_h,
            )

            if self.translated_stack.currentWidget() is self.translated_pane:
                tr_unit = self.store.load_translation(self.book_id, prev_unit, self._target_lang)
                if tr_unit is not None and tr_unit.translated_blocks:
                    tag_by_idx = {b.index: b.tag for b in blocks}
                    tr_tuples = [(tb.index, tb.text, tag_by_idx.get(tb.index, "p")) for tb in tr_unit.translated_blocks]
                elif images and not blocks:
                    tr_tuples = []
                else:
                    p_sep = self._doc.unit_label(prev_unit)
                    tr_tuples = [
                        (0, f"[{p_sep} is not translated yet — click 'Translate' or jump here to translate]", "p")
                    ]
                self.translated_pane.prepend_unit(
                    prev_unit,
                    tr_tuples,
                    highlights=hls,
                    images=images,
                    separator_label=sep,
                    font_size=font_size,
                    line_height=line_h,
                )
        finally:
            self._syncing_scroll = False
            self._loading_prev_unit = False
        self._apply_search_highlights()
        elapsed_ms = int((time.monotonic() - started_at) * 1000)
        if elapsed_ms >= 1200:
            self._rlog.warning("Reader.Render", f"slow prepend unit={prev_unit} elapsed_ms={elapsed_ms}")

    def _on_pane_scrolled(self, *, source_is_orig: bool) -> None:
        if self._syncing_scroll or self._pending_initial_ratio > 0.0 or self._pending_restore_pos is not None:
            return
        if source_is_orig and (not self.original_card.isVisible() or self.original_stack.currentWidget() is self.pdf_canvas_scroll):
            return
        if not source_is_orig and not self.translated_card.isVisible():
            return
        src_pane = self.original_pane if source_is_orig else self.translated_pane
        top_u, blk_idx, frac = src_pane.top_anchor()
        ratio = src_pane.unit_scroll_fraction(top_u)
        vpage = self._epub_virtual_page_for(top_u, ratio) if self._is_epub else top_u
        prev_unit = self._current_unit
        if (
            top_u != self._current_unit
            or vpage != self._current_vpage
            or abs(ratio - self._current_unit_ratio) >= 0.04
            or (ratio <= 0.0 < self._current_unit_ratio)
            or (ratio >= 1.0 > self._current_unit_ratio)
        ):
            self._current_unit = top_u
            self._current_unit_ratio = ratio
            self._current_vpage = vpage
            self._units_visited.add(top_u)
            if top_u != prev_unit:
                self._translated_unit = self.store.load_translation(self.book_id, top_u, self._target_lang)
                if (
                    self._view_mode in {"translated", "side_by_side"}
                    and self.translated_stack.currentWidget() is self.untranslated_panel
                    and self._translated_unit is not None
                    and self._translated_unit.translated_blocks
                ):
                    self._render_stream_from(top_u)
                    if self._is_epub and ratio > 0.0:
                        QTimer.singleShot(25, lambda u=top_u, r=ratio: self._apply_unit_ratio(u, r))
                    return
                self._set_retranslate_applicable(
                    self._view_mode in {"translated", "side_by_side"}
                    and self._translated_unit is not None
                    and bool(self._translated_unit.translated_blocks)
                )
            self._sync_unit_controls()
            self._progress_save_timer.start()

        if self._view_mode != "side_by_side" or not self.sync_scroll_btn.isChecked():
            return
        dst_pane = self.translated_pane if source_is_orig else self.original_pane
        if self.translated_stack.currentWidget() is not self.translated_pane:
            return
        self._syncing_scroll = True
        try:
            if not dst_pane.scroll_to_anchor(top_u, blk_idx, frac):
                src_sb, dst_sb = src_pane.verticalScrollBar(), dst_pane.verticalScrollBar()
                if src_sb and dst_sb and src_sb.maximum() > 0:
                    dst_sb.setValue(round((src_sb.value() / src_sb.maximum()) * dst_sb.maximum()))
        finally:
            self._syncing_scroll = False

    def _on_virtual_pdf_page_changed(self, page_idx: int) -> None:
        if (
            self._doc is None or page_idx == self._current_unit
            or self.original_stack.currentWidget() is not self.pdf_canvas_scroll
        ):
            return
        self._current_unit = page_idx
        self._current_vpage = page_idx
        self._units_visited.add(page_idx)
        self._source_blocks = self._extract_unit_blocks(page_idx)
        self._sync_unit_controls()
        self._sync_pdf_translated_pane(page_idx)
        self._update_lens_banner()
        self._progress_save_timer.start()
        if (
            self._view_mode == "side_by_side"
            and self.sync_scroll_btn.isChecked()
            and self.translated_stack.currentWidget() is self.translated_pane
        ):
            self._syncing_scroll = True
            try:
                self.translated_pane.scroll_to_anchor(page_idx, 0, 0.0)
            finally:
                self._syncing_scroll = False

    def _update_lens_banner(self) -> None:
        if self._book is None or self._book.format != "pdf" or self._view_mode != "lens":
            self.scanned_lens_banner.hide()
            return
        has_boxes = any(b.bbox is not None for b in self._source_blocks)
        if self._translated_unit is not None and has_boxes:
            self.scanned_lens_banner.hide()
            return
        self.scanned_lens_banner.show()
        if not has_boxes:
            self.lens_banner_lbl.setText(
                f"Page {self._current_unit + 1} is a scanned image with no selectable text blocks yet."
            )
            self.lens_tr_btn.hide()
            self.ocr_lens_btn.show()
        else:
            self.lens_banner_lbl.setText(
                f"Page {self._current_unit + 1} isn't translated yet. Translate it to render Lens Overlay."
            )
            self.lens_tr_btn.show()
            self.ocr_lens_btn.hide()

    def _pdf_page_worker(
        self, page_idx: int, target_w: int, lens_mode: bool
    ) -> tuple[QImage, Any, list[TranslatedBlock]] | None:
        if self._doc is None or self._book is None:
            return None
        rendered = self._doc.render_pdf_page_rgb(page_idx, target_width=target_w)
        if rendered is None:
            return None
        rgb_bytes, rw, rh, stride = rendered
        qimg = QImage(rgb_bytes, rw, rh, stride, QImage.Format.Format_RGB888).copy()
        if not lens_mode:
            return (qimg, None, [])

        tr_unit = self.store.load_translation(self.book_id, page_idx, self._target_lang)
        blocks = self._extract_unit_blocks(page_idx)
        has_boxes = any(b.bbox is not None for b in blocks)
        if tr_unit is None or not tr_unit.translated_blocks or not has_boxes:
            return (qimg, None, [])

        page_size = self._doc.pdf_page_size(page_idx)
        sx = (rw / page_size[0]) if page_size and page_size[0] > 0 else 1.0
        sy = (rh / page_size[1]) if page_size and page_size[1] > 0 else 1.0
        trans_by_idx = {tb.index: tb.text for tb in tr_unit.translated_blocks}

        from PIL import Image

        pil_img = Image.frombytes("RGB", (rw, rh), rgb_bytes, "raw", "RGB", stride)
        lens_blocks: list[TranslatedBlock] = []
        for b in blocks:
            t_txt = trans_by_idx.get(b.index, "").strip()
            if b.bbox is None or not t_txt:
                continue
            bx = round(b.bbox[0] * sx)
            by = round(b.bbox[1] * sy)
            bw = max(12, round((b.bbox[2] - b.bbox[0]) * sx))
            bh = max(12, round((b.bbox[3] - b.bbox[1]) * sy))
            ocr_blk = OCRTextBlock(x=bx, y=by, width=bw, height=bh, text=b.text)
            bg_rgb, fg_rgb = sample_region_colors(pil_img, ocr_blk)
            lens_blocks.append(
                TranslatedBlock(block=ocr_blk, translated_text=t_txt, bg_rgb=bg_rgb, fg_rgb=fg_rgb)
            )
        return (qimg, pil_img, lens_blocks)

    def _ocr_and_translate_lens_page(self) -> None:
        if self._doc is None or self._book is None or self._book.format != "pdf":
            return
        unit_idx = self._current_unit
        engine_name = self.prompt_engine_combo.currentText() or self.controller.preferred_translation_backend_name()
        backend = self.controller._backends.get(engine_name)
        if backend is None:
            return
        self.controller.ensure_backend_ready(backend.name)

        ocr_engine = self.controller.active_ocr_backend_name()
        overrides = self.controller.ocr_language_overrides(ocr_engine)
        src_lang = self._book.source_lang or "auto"
        dst_lang = self._target_lang
        glossary = self.store.list_glossary(self.book_id)
        dpi = int(self.controller.settings.get("reader_ocr_dpi", 200))

        self.ocr_lens_btn.setEnabled(False)
        self.ocr_lens_btn.setText("Running OCR & Translation…")
        self._translating_count += 1
        self._update_status_bar()
        job_id = self._rlog.start_op(
            "Reader.OCR",
            f"lens_ocr unit={unit_idx} lang={dst_lang} engine={backend.name} ocr={ocr_engine} dpi={dpi}",
        )

        def work() -> TranslatedUnit | None:
            if self._doc is None:
                return None
            pil_img = self._doc.render_pdf_page(unit_idx, dpi=dpi)
            page_size = self._doc.pdf_page_size(unit_idx)
            if pil_img is None or page_size is None:
                return None
            ocr_blocks = self.controller.ocr.recognize_blocks_sync(
                pil_img, src_lang, ocr_engine=ocr_engine, overrides=overrides
            )
            sx = page_size[0] / max(1, pil_img.width)
            sy = page_size[1] / max(1, pil_img.height)
            r_blocks = [
                ReaderBlock(
                    index=i,
                    text=ob.text,
                    bbox=(ob.x * sx, ob.y * sy, (ob.x + ob.width) * sx, (ob.y + ob.height) * sy),
                )
                for i, ob in enumerate(ocr_blocks)
                if ob.text.strip()
            ]
            items = translate_unit_blocks(
                r_blocks,
                translate_fn=lambda txt, s, d: str(backend.translate(txt, s, d) or ""),
                source_lang=src_lang,
                target_lang=dst_lang,
                glossary=glossary,
                engine_name=backend.name,
            )
            unit = TranslatedUnit(
                book_id=self.book_id,
                unit_index=unit_idx,
                target_lang=dst_lang,
                engine=backend.name,
                source_blocks=tuple(r_blocks),
                translated_blocks=tuple(items),
                updated_at=utc_now_iso(),
            )
            self.store.save_translation(unit)
            latest = self.store.get_book(self.book_id)
            if latest is not None and dst_lang not in latest.target_langs:
                self.store.upsert_book(replace(latest, target_langs=(*latest.target_langs, dst_lang)))
            return unit

        task = _ReaderTask(work)

        def done(res: object, err: str) -> None:
            self._tasks.discard(task)
            self._translating_count = max(0, self._translating_count - 1)
            self.ocr_lens_btn.setEnabled(True)
            self.ocr_lens_btn.setText("Run OCR & Translate Page")
            if err:
                self._rlog.fail_op("Reader.OCR", job_id, task.error_exc or err, f"lens_ocr unit={unit_idx}")
                self._update_status_bar()
                return
            if isinstance(res, TranslatedUnit) and res.source_blocks:
                self._rlog.complete_op(
                    "Reader.OCR",
                    job_id,
                    f"lens_ocr unit={unit_idx} blocks={len(res.source_blocks)}",
                    slow_ms=20000,
                )
                self._source_blocks = list(res.source_blocks)
                self._translated_unit = res
                self._book = self.store.get_book(self.book_id)
                self.pdf_canvas_scroll.invalidate_page(unit_idx)
                self._update_lens_banner()
                self.book_data_changed.emit(self.book_id)
            else:
                self._rlog.complete_op("Reader.OCR", job_id, f"lens_ocr unit={unit_idx} blocks=0", slow_ms=20000)
            self._update_status_bar()

        task.signals.finished.connect(done)
        self._tasks.add(task)
        pool = QThreadPool.globalInstance()
        if pool is not None:
            pool.start(task)
        else:
            task.run()

    def _apply_view_mode(self, mode: str, *, persist: bool = True) -> None:
        if mode == "lens" and self._book is not None and self._book.format != "pdf":
            mode = "side_by_side"
        old_mode = self._view_mode
        if persist and old_mode == mode:
            return
        saved_pos: tuple[int, int | None, float, float] | None = None
        if persist:
            saved_pos = self._capture_reading_position()
            self._pending_initial_ratio = 0.0
            self._restore_seq += 1
        self._view_mode = mode
        if old_mode != mode:
            self._rlog.debug("Reader", f"view {old_mode} -> {mode}")
        if persist and self._book is not None:
            self.controller.settings.set(f"reader_books/{self.book_id}/view_mode", mode)
        self.view_mode_seg.blockSignals(True)
        self.view_mode_seg.setCurrentItem(mode)
        self.view_mode_seg.blockSignals(False)
        if hasattr(self, "view_mode_combo"):
            self.view_mode_combo.blockSignals(True)
            self.view_mode_combo.setCurrentIndex(max(0, self.view_mode_combo.findData(mode)))
            self.view_mode_combo.blockSignals(False)

        target_unit = saved_pos[0] if saved_pos is not None else self._current_unit
        if persist and saved_pos is not None:
            self._pending_restore_pos = saved_pos

        # Guard visibility changes so newly-shown hidden panes cannot emit spurious
        # scroll events that corrupt _current_unit before _render_stream_from runs.
        self._syncing_scroll = True
        try:
            if mode == "original":
                self.original_card.show()
                self.translated_card.hide()
                self.sync_scroll_btn.setEnabled(False)
            elif mode == "translated":
                self.original_card.hide()
                self.translated_card.show()
                self.sync_scroll_btn.setEnabled(False)
            elif mode == "lens":
                self.original_card.show()
                self.translated_card.hide()
                self.sync_scroll_btn.setEnabled(False)
            else:
                self.original_card.show()
                self.translated_card.show()
                self.sync_scroll_btn.setEnabled(True)
        finally:
            self._syncing_scroll = False

        self._current_unit = target_unit
        self._render_stream_from(target_unit)
        if persist and saved_pos is not None:
            self._schedule_position_restore(saved_pos)

    def _toggle_pdf_canvas(self, checked: bool) -> None:
        self._pdf_show_page_image = checked
        self._render_stream_from(self._current_unit)

    def _adjust_font_size(self, delta: int) -> None:
        self._font_size = max(10, min(28, self._font_size + delta))
        self.controller.settings.set("reader_font_size", self._font_size)
        if self.original_stack.currentWidget() is self.original_pane or self.translated_card.isVisible():
            self._render_stream_from(self._current_unit)

    def _adjust_zoom(self, delta: int) -> None:
        step = 0.10 if delta > 0 else -0.10
        self._set_zoom(self._zoom + step)

    def _set_zoom(self, value: float) -> None:
        clamped = round(max(0.10, min(2.5, float(value))), 2)
        if abs(clamped - self._zoom) < 0.01:
            return
        self._zoom = clamped
        self.zoom_reset_btn.setText(f"{round(self._zoom * 100)}%")
        if self.original_stack.currentWidget() is self.pdf_canvas_scroll:
            self.pdf_canvas_scroll.set_zoom(self._zoom)
        if self.original_stack.currentWidget() is self.original_pane or self.translated_card.isVisible():
            saved_ratio = self._current_unit_ratio
            self._render_stream_from(self._current_unit)
            if self._is_epub and saved_ratio > 0.0:
                QTimer.singleShot(25, lambda u=self._current_unit, r=saved_ratio: self._apply_unit_ratio(u, r))

    def _on_paper_changed(self) -> None:
        self._paper_theme = str(self.paper_combo.currentData() or "auto")
        self.controller.settings.set("reader_paper_theme", self._paper_theme)
        self._apply_reader_styles()

    def _apply_reader_styles(self) -> None:
        if hasattr(self, "_isMicaEnabled"):
            self.setBackgroundColor(self._normalBackgroundColor())
        mode = self._paper_theme
        dark = isDarkTheme() if mode == "auto" else (mode == "dark")
        if mode == "sepia":
            bg, fg = "#f6eed9", "#3b2f1e"
        elif dark:
            bg, fg = "#1b1c1f", "#ececec"
        else:
            bg, fg = "#ffffff", "#18181b"
        qss = f"QTextEdit {{ background-color: {bg}; color: {fg}; border: none; }}"
        self.original_pane.setStyleSheet(qss)
        self.translated_pane.setStyleSheet(qss)
        if hasattr(self, "status_bar"):
            app_dark = isDarkTheme()
            border_c = "rgba(255, 255, 255, 0.08)" if app_dark else "rgba(0, 0, 0, 0.08)"
            fg_c = "rgba(244, 244, 244, 0.72)" if app_dark else "rgba(32, 32, 32, 0.72)"
            self.status_bar.setStyleSheet(
                f"QFrame#ReaderStatusBar {{ border-top: 1px solid {border_c}; background: transparent; }}"
                f"QFrame#ReaderStatusBar QLabel {{ color: {fg_c}; }}"
            )
        if hasattr(self, "focus_top_bar"):
            app_dark = isDarkTheme()
            bar_bg = "rgba(32, 32, 36, 232)" if app_dark else "rgba(250, 250, 252, 238)"
            bar_bd = "rgba(255, 255, 255, 0.14)" if app_dark else "rgba(0, 0, 0, 0.12)"
            pill_bg = "rgba(28, 28, 32, 215)" if app_dark else "rgba(245, 245, 248, 224)"
            text_c = "#F4F4F5" if app_dark else "#18181B"
            self.focus_top_bar.setStyleSheet(
                f"QFrame#ReaderFocusTopBar {{ background-color: {bar_bg}; border: 1px solid {bar_bd}; border-radius: 8px; }}"
                f"QFrame#ReaderFocusTopBar QLabel {{ color: {text_c}; background: transparent; }}"
            )
            self.focus_progress_pill.setStyleSheet(
                f"QFrame#ReaderFocusPill {{ background-color: {pill_bg}; border: 1px solid {bar_bd}; border-radius: 12px; }}"
                f"QFrame#ReaderFocusPill QLabel {{ color: {text_c}; background: transparent; }}"
            )
        if hasattr(self, "toolbar_ribbon_hint"):
            app_dark = isDarkTheme()
            pill_c = "rgba(255, 255, 255, 0.28)" if app_dark else "rgba(0, 0, 0, 0.22)"
            hover_c = themeColor().name()
            self.toolbar_ribbon_hint.setStyleSheet(
                "QFrame#ReaderRibbonHandle { background: transparent; border: none; }"
                f"QFrame#ReaderRibbonPill {{ background-color: {pill_c}; border-radius: 2px; border: none; }}"
                f"QFrame#ReaderRibbonHandle:hover QFrame#ReaderRibbonPill {{ background-color: {hover_c}; }}"
            )
        self._sync_row2_pin_indicator()
        self._sync_unit_controls()
        if hasattr(self, "_reader_title_bar"):
            self._reader_title_bar._elide_title()

    def _on_dict_toggled(self, enabled: bool) -> None:
        self.original_pane.set_dictionary_hover_mode(enabled)
        self.translated_pane.set_dictionary_hover_mode(enabled)
        self.controller.settings.set("reader_dict_enabled", enabled)

    def _toggle_sentence_hover(self, enabled: bool) -> None:
        self.controller.settings.set("reader_sentence_hover", enabled)
        self.sentence_hover_changed.emit(enabled)
        if not enabled:
            for pane in (self.original_pane, self.translated_pane):
                pane.set_layer("match", [])

    def _remember_selection(self, pane: _ReaderTextPane) -> None:
        if pane.textCursor().hasSelection():
            self._selected_pane = pane

    def _card_from_selection(self) -> None:
        for pane in (self._selected_pane, self.original_pane, self.translated_pane):
            cursor = pane.textCursor()
            text = cursor.selectedText().replace("\u2029", "\n").strip()
            if pane.isVisible() and text:
                self._make_card(pane, text, cursor.selectionStart())
                return
        help_text = "Select a word or sentence in either text pane first."
        if not self._is_epub and self._pdf_show_page_image:
            help_text += " Turn off Page View to select original PDF text."
        InfoBar.info("Make Anki card", help_text, parent=self, isClosable=True)

    def _find_card(self, text: str) -> None:
        self.cards_btn.setChecked(True)
        self.cards_panel.set_study_mode(False)
        self.cards_panel.browse(True, text)
        self.cards_panel.search.setFocus()

    def _link_saved_card(self, card_id: str, unit: int) -> None:
        self._rlog.debug("Reader.Anki", f"link_card unit={unit}")
        self.store.link_card(self.book_id, card_id, unit)
        self.cards_btn.setChecked(True)
        self.cards_panel.browse(False)
        self.cards_panel.refresh(card_id)
        self.anki_collection_changed.emit()

    def refresh_anki_panel(self) -> None:
        if hasattr(self, "cards_panel"):
            self.cards_panel.refresh()

    def _open_anki_page(self) -> None:
        main = self.controller.main_window
        if main is not None:
            main.open_anki()
            main.show()
            main.raise_()
            main.activateWindow()

    def _expand_anki_card_window(self, title: str, cards: object, selected_id: str) -> None:
        card_list = list(cards) if isinstance(cards, (list, tuple)) else []
        if not card_list:
            return
        main = self.controller.main_window
        if main is not None and hasattr(main, "_anki_content"):
            anki_page = main._anki_content()
            anki_page.open_card_window_for_cards(title, card_list, selected_id=selected_id)
            return

        from screen_translate.core.anki import CardPreview, Flashcard, load_collection_cards, update_collection_card
        from screen_translate.ui.windows.anki_card_window import AnkiCardWindow

        if self._local_card_window is None:
            self._local_card_window = AnkiCardWindow()

            def _on_local_progress(updated: Flashcard) -> None:
                if any(c.id == updated.id for c in load_collection_cards(self.controller.settings)):
                    if update_collection_card(self.controller.settings, updated):
                        self.cards_panel.refresh(updated.id)
                        self.anki_collection_changed.emit()

            self._local_card_window.study_progress_changed.connect(_on_local_progress)
        decks = tuple(dict.fromkeys(c.deck for c in card_list if c.deck))
        self._local_card_window.load_cards(
            title, CardPreview(card_list, decks=decks), selected_id=selected_id, allow_copy=False
        )
        self._local_card_window.show()
        self._local_card_window.raise_()
        self._local_card_window.activateWindow()

    def _make_card(self, pane: _ReaderTextPane, text: str, pos: int) -> None:
        from screen_translate.core.anki import extract_sentence_context

        main = self.controller.main_window
        if main is None or not self._book:
            return
        unit, block = pane.unit_and_block_at_pos(pos)
        location = "chapter" if self._is_epub else "page"
        title = re.sub(r"[^\w-]+", "_", self._book.title).strip("_")
        sentence = extract_sentence_context(pane.sentence_for_word(pos), text)
        src, dst = self._book.source_lang or "auto", self._target_lang
        if pane is self.translated_pane:
            src, dst = dst, src
        name = self.prompt_engine_combo.currentText() or self.controller.preferred_translation_backend_name()
        backend = self.controller._backends.get(name)

        def review(answer: str) -> None:
            if self._doc is not None:
                main.save_translation_for_review(
                    self, text, answer, sentence=sentence, tags=f"{title} {location}_{unit + 1}", audio_language=src,
                    on_card_saved=lambda card_id: self._link_saved_card(card_id, unit),
                )

        # Prefer the reviewed text, including corrections, when the selection is already aligned.
        cached = self.store.load_translation(self.book_id, unit, self._target_lang)
        if cached:
            original = next((b.text for b in cached.source_blocks if b.index == block), "")
            translated = next((b.text for b in cached.translated_blocks if b.index == block), "")
            if pane is self.translated_pane:
                original, translated = translated, original
            if original == pane.sentence_for_word(pos) and translated:
                if original.strip() == text:
                    review(translated)
                    return
                sentences = split_sentences(original)
                answers = split_sentences(translated)
                matches = [i for i, (_, _, part) in enumerate(sentences) if part == text]
                if len(sentences) == len(answers) and len(matches) == 1:
                    review(answers[matches[0]][2])
                    return

        if not backend or not dst or dst == "auto" or src == dst:
            review("")
            return
        job_id = self._rlog.start_op("Reader.Anki", f"card_translate unit={unit} lang={dst} engine={backend.name}")
        task = _ReaderTask(lambda: backend.translate(text, src, dst))

        def done(result: object, error: str) -> None:
            self._tasks.discard(task)
            if error:
                self._rlog.fail_op("Reader.Anki", job_id, task.error_exc or error, f"card_translate unit={unit}")
            else:
                self._rlog.complete_op("Reader.Anki", job_id, f"card_translate unit={unit}", slow_ms=8000)
            review(str(result or "") if not error else "")

        task.signals.finished.connect(done)
        self._tasks.add(task)
        QThreadPool.globalInstance().start(task)

    def _on_word_lookup(self, pane: _ReaderTextPane, word: str, global_pos: QPoint, *, is_orig: bool) -> None:
        if not self.dict_btn.isChecked() or not word.strip():
            return
        local_pos = pane.viewport().mapFromGlobal(global_pos)
        doc_pos = pane.cursorForPosition(local_pos).position()
        sentence = pane.sentence_for_word(doc_pos)
        unit_idx, _blk = pane.unit_and_block_at_pos(doc_pos)
        lang = (
            (self._book.source_lang if self._book else "auto")
            if is_orig
            else (self._target_lang or "auto")
        )
        pdf_img = (
            self._doc.render_pdf_page(unit_idx, dpi=110)
            if (self._doc is not None and self._book is not None and self._book.format == "pdf")
            else None
        )
        book_tag = ""
        if self._book is not None and self._book.title.strip():
            book_tag = re.sub(r"[^\w-]+", "_", self._book.title.strip()).strip("_")[:40]
        if hasattr(self.controller, "lookup_dictionary_word"):
            self.controller.lookup_dictionary_word(
                word,
                language=lang or "auto",
                anchor_pos=global_pos,
                sentence=sentence,
                image=pdf_img,
                tags=book_tag,
            )

    def _on_target_lang_changed(self) -> None:
        self._target_lang = str(self.prompt_target_combo.currentData() or "en")
        self._rlog.debug("Reader", f"target_lang={self._target_lang}")
        self._load_toc_and_sidebar()
        self.pdf_canvas_scroll.invalidate_page(self._current_unit)
        self._render_stream_from(self._current_unit)
        if hasattr(self, "search_panel") and self.search_panel.isVisible():
            if self.search_panel.scope() in {"translated", "both"} and self.search_edit.text().strip():
                self._run_search()

    def _open_retranslate_dialog(
        self,
        *,
        preset_unit: int | None = None,
        preset_blocks: Sequence[int] = (),
        preset_sentences: dict[int, set[int]] | None = None,
    ) -> None:
        if self._book is None or self._doc is None:
            return

        if not self.retranslate_page_btn.isEnabled():
            return
        unit_idx = self._current_unit if preset_unit is None else preset_unit
        eff_preset_blocks = list(preset_blocks)
        selected_sentences = preset_sentences
        if not eff_preset_blocks and not selected_sentences:
            sel_orig = self.original_pane.selected_unit_and_blocks() if self.original_pane.isVisible() else None
            sel_tr = self.translated_pane.selected_unit_and_blocks() if self.translated_pane.isVisible() else None
            chosen_sel = sel_orig or sel_tr
            if chosen_sel is not None:
                unit_idx, eff_preset_blocks, selected_sentences = chosen_sel

        cached_tr = self.store.load_translation(self.book_id, unit_idx, self._target_lang)
        if cached_tr is None or not cached_tr.translated_blocks:
            InfoBar.warning(
                title="No translation to refine",
                content="Translate this page or chapter first, then select the text you want to change.",
                parent=self,
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=4000,
            )
            return
        if cached_tr.source_blocks:
            source_blocks = list(cached_tr.source_blocks)
        else:
            source_blocks = self._extract_unit_blocks(unit_idx)
        translated_blocks = list(cached_tr.translated_blocks)

        if self._is_epub:
            visible_blocks = (
                self.original_pane.visible_block_indices(unit_idx)
                if self.original_pane.isVisible()
                else self.translated_pane.visible_block_indices(unit_idx)
            )
            p_s, p_e = self._epub_unit_page_range(unit_idx)
            pg_str = f"Page {p_s}" if p_s >= p_e else f"Pages {p_s}-{p_e}"
            unit_lbl = f"Chapter {unit_idx + 1} ({pg_str})"
            page_lbl = "Visible Page"
        else:
            visible_blocks = [b.index for b in source_blocks]
            unit_lbl = f"Page {unit_idx + 1}"
            page_lbl = f"Page {unit_idx + 1}"

        dlg = RefineTranslationDialog(
            self._book,
            unit_lbl,
            controller=self.controller,
            current_target_lang=self._target_lang,
            store=self.store,
            source_blocks=source_blocks,
            translated_blocks=translated_blocks,
            visible_block_indices=visible_blocks,
            preset_block_indices=eff_preset_blocks,
            preset_sentences=selected_sentences,
            page_label=page_lbl,
            parent=self,
        )
        try:
            if not dlg.exec():
                return
            if dlg.manual_changes:
                self._save_manual_changes(cached_tr, dlg.manual_changes)
                return
            opts = dlg.options()
        finally:
            dlg.deleteLater()
        scope = str(opts.get("scope") or "page")
        if scope == "chapter" or (not self._is_epub and scope == "page"):
            self._translate_current_page(options=opts, unit_index=unit_idx)
        else:
            self._execute_partial_retranslate(unit_idx=unit_idx, options=opts)

    def _save_manual_changes(self, original: TranslatedUnit, changes: dict[int, str]) -> None:
        latest = self.store.load_translation(self.book_id, original.unit_index, original.target_lang)
        previous = {item.index: item for item in original.translated_blocks}
        current = {item.index: item for item in latest.translated_blocks} if latest else {}
        if latest is None or any(current.get(idx) != previous.get(idx) for idx in changes):
            InfoBar.warning(
                title="Translation changed", content="Another job updated this text. Reopen it to review the new version.",
                parent=self, isClosable=True, position=InfoBarPosition.TOP_RIGHT, duration=5000,
            )
            return
        updated = tuple(
            replace(item, text=changes[item.index], edited=True) if item.index in changes else item
            for item in latest.translated_blocks
        )
        self.store.save_translation(replace(latest, translated_blocks=updated, updated_at=utc_now_iso()))
        self._rlog.debug(
            "Reader.Translate",
            f"manual_edit unit={original.unit_index} blocks={len(changes)} lang={original.target_lang}",
        )
        self.pdf_canvas_scroll.invalidate_page(original.unit_index)
        ratio = self._current_unit_ratio
        self._render_stream_from(self._current_unit)
        if self._is_epub and ratio > 0.0:
            QTimer.singleShot(25, lambda u=self._current_unit, r=ratio: self._apply_unit_ratio(u, r))
        self.book_data_changed.emit(self.book_id)

    def _apply_successful_target_lang(self, dst_lang: str) -> None:
        if dst_lang and dst_lang != self._target_lang:
            self._target_lang = dst_lang
            self.prompt_target_combo.blockSignals(True)
            self.prompt_target_combo.select_code(dst_lang)
            self.prompt_target_combo.blockSignals(False)
            self._load_toc_and_sidebar()

    def _translate_current_page(
        self, *, options: dict[str, object] | None = None, unit_index: int | None = None
    ) -> None:
        if self._book is None or self._doc is None:
            return
        opts = options or {}
        engine_name = (
            str(opts.get("engine") or "").strip()
            or self.prompt_engine_combo.currentText()
            or self.controller.preferred_translation_backend_name()
        )
        backend = self.controller._backends.get(engine_name)
        if backend is None:
            InfoBar.warning(
                title="No engine ready",
                content="Select an active translation engine in Settings before translating.",
                orient=Qt.Orientation.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=4500,
                parent=self,
            )
            return
        self.controller.ensure_backend_ready(backend.name)

        src_lang = str(opts.get("source_lang") or self._book.source_lang or "auto")
        dst_lang = str(opts.get("target_lang") or self._target_lang or "en")
        reflow_mode = str(
            opts.get("reflow_mode") or self.controller.settings.get("reader_reflow_mode", "auto") or "auto"
        )
        extract_reflow = "auto" if reflow_mode == "join" else reflow_mode
        strip_hf = bool(
            opts.get(
                "strip_headers_footers",
                self.controller.settings.get("reader_strip_headers_footers", True),
            )
        )
        cross_merge = bool(
            opts.get(
                "cross_page_merge",
                self.controller.settings.get("reader_cross_page_merge", False),
            )
        )
        use_glossary = bool(opts.get("use_glossary", True))
        preserve_edited = bool(opts.get("preserve_edited", False))
        unit_idx = self._current_unit if unit_index is None else unit_index

        blocks = self._doc.extract_unit_blocks(
            unit_idx,
            reflow_mode=extract_reflow,
            strip_headers_footers=strip_hf,
            cross_page_merge=cross_merge,
        )
        if reflow_mode == "join":
            blocks = [replace(b, text=apply_spacing_mode(b.text, "join")) for b in blocks]
        if not blocks:
            InfoBar.warning(
                title="Nothing to translate",
                content="This page/chapter contains no extracted text (for scanned PDFs, use Lens Overlay OCR).",
                orient=Qt.Orientation.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=4500,
                parent=self,
            )
            return

        glossary = self.store.list_glossary(self.book_id) if use_glossary else []
        existing_edited: dict[int, TranslatedBlockItem] = {}
        if preserve_edited:
            prev_unit = self.store.load_translation(self.book_id, unit_idx, dst_lang)
            if prev_unit is not None:
                existing_edited = {tb.index: tb for tb in prev_unit.translated_blocks if tb.edited and tb.text.strip()}

        self.translate_page_btn.setEnabled(False)
        self.retranslate_page_btn.setEnabled(False)
        self.retranslate_page_btn.setText("Re-translating…")
        if self._is_epub:
            p_s, p_e = self._epub_unit_page_range(unit_idx)
            pg_msg = f"Pg {p_s}" if p_s >= p_e else f"Pg {p_s}-{p_e}"
            self.translate_page_btn.setText(f"Translating Ch {unit_idx + 1} ({pg_msg})…")
        else:
            self.translate_page_btn.setText("Translating…")
        self.lens_tr_btn.setEnabled(False)
        self.lens_tr_btn.setText("Translating…")
        self._translating_count += 1
        self._update_status_bar()
        job_id = self._rlog.start_op(
            "Reader.Translate",
            f"unit={unit_idx} blocks={len(blocks)} lang={dst_lang} engine={backend.name}",
        )

        def work() -> TranslatedUnit:
            pending = [block for block in blocks if block.index not in existing_edited]
            translated = translate_unit_blocks(
                pending,
                translate_fn=lambda txt, s, d: str(backend.translate(txt, s, d) or ""),
                source_lang=src_lang,
                target_lang=dst_lang,
                glossary=glossary,
                engine_name=backend.name,
            )
            by_index = {**existing_edited, **{item.index: item for item in translated}}
            items = [by_index[block.index] for block in blocks]
            if any(block.text.strip() and not item.text.strip() for block, item in zip(blocks, items, strict=True)):
                raise ValueError("The translator returned an empty paragraph.")
            unit = TranslatedUnit(
                book_id=self.book_id,
                unit_index=unit_idx,
                target_lang=dst_lang,
                engine=backend.name,
                source_blocks=tuple(blocks),
                translated_blocks=tuple(items),
                updated_at=utc_now_iso(),
            )
            self.store.save_translation(unit)
            latest = self.store.get_book(self.book_id)
            if latest is not None and dst_lang not in latest.target_langs:
                self.store.upsert_book(replace(latest, target_langs=(*latest.target_langs, dst_lang)))
            return unit

        task = _ReaderTask(work)
        is_refine = options is not None

        def done(_res: object, err: str) -> None:
            self._tasks.discard(task)
            self._translating_count = max(0, self._translating_count - 1)
            self.translate_page_btn.setEnabled(True)
            self.translate_page_btn.setText("Translate This Page")
            self.retranslate_page_btn.setEnabled(True)
            self.retranslate_page_btn.setText("Re-translate…")
            self.lens_tr_btn.setEnabled(True)
            self.lens_tr_btn.setText("Translate Page (Lens)")
            if err:
                self._rlog.fail_op("Reader.Translate", job_id, task.error_exc or err, f"unit={unit_idx}")
                self._update_status_bar()
                InfoBar.warning(
                    title="Translation failed",
                    content=err,
                    orient=Qt.Orientation.Horizontal,
                    isClosable=True,
                    position=InfoBarPosition.TOP_RIGHT,
                    duration=5000,
                    parent=self,
                )
                return
            self._rlog.complete_op(
                "Reader.Translate",
                job_id,
                f"unit={unit_idx} blocks={len(blocks)} lang={dst_lang}",
                slow_ms=15000,
            )
            self._apply_successful_target_lang(dst_lang)
            self._book = self.store.get_book(self.book_id)
            self.pdf_canvas_scroll.invalidate_page(unit_idx)
            saved_ratio = self._current_unit_ratio
            self._render_stream_from(self._current_unit)
            if self._is_epub and saved_ratio > 0.0:
                QTimer.singleShot(25, lambda u=self._current_unit, r=saved_ratio: self._apply_unit_ratio(u, r))
            self.book_data_changed.emit(self.book_id)
            self._update_status_bar()
            if is_refine:
                InfoBar.success(
                    title="Re-translated",
                    content="Updated translation with refined settings.",
                    orient=Qt.Orientation.Horizontal,
                    isClosable=True,
                    position=InfoBarPosition.TOP_RIGHT,
                    duration=3500,
                    parent=self,
                )

        task.signals.finished.connect(done)
        self._tasks.add(task)
        pool = QThreadPool.globalInstance()
        if pool is not None:
            pool.start(task)
        else:
            task.run()

    def _execute_partial_retranslate(self, *, unit_idx: int, options: dict[str, object]) -> None:
        if self._book is None or self._doc is None:
            return
        engine_name = (
            str(options.get("engine") or "").strip()
            or self.prompt_engine_combo.currentText()
            or self.controller.preferred_translation_backend_name()
        )
        backend = self.controller._backends.get(engine_name)
        if backend is None:
            InfoBar.warning(
                title="No engine ready",
                content="Select an active translation engine in Settings before translating.",
                orient=Qt.Orientation.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=4500,
                parent=self,
            )
            return
        self.controller.ensure_backend_ready(backend.name)

        scope = str(options.get("scope") or "paragraphs")
        raw_blocks = options.get("block_indices")
        block_indices = [int(i) for i in raw_blocks] if isinstance(raw_blocks, (list, tuple, set)) else []
        raw_smap = options.get("sentence_map")
        sentence_map: dict[int, list[int]] = (
            {int(k): [int(si) for si in v] for k, v in raw_smap.items() if isinstance(v, (list, tuple, set))}
            if isinstance(raw_smap, dict)
            else {}
        )
        src_lang = str(options.get("source_lang") or self._book.source_lang or "auto")
        dst_lang = str(options.get("target_lang") or self._target_lang or "en")
        reflow_mode = str(options.get("reflow_mode") or "auto")
        use_glossary = bool(options.get("use_glossary", True))
        preserve_edited = bool(options.get("preserve_edited", False))
        group_context = bool(options.get("group_context", True))

        existing_dst = self.store.load_translation(self.book_id, unit_idx, dst_lang)
        if existing_dst is not None and existing_dst.source_blocks:
            base_blocks = list(existing_dst.source_blocks)
        else:
            base_blocks = self._extract_unit_blocks(unit_idx)
        if not base_blocks:
            InfoBar.warning(
                title="Nothing to translate",
                content="This page/chapter contains no extracted text.",
                orient=Qt.Orientation.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=4500,
                parent=self,
            )
            return

        glossary = self.store.list_glossary(self.book_id) if use_glossary else []
        block_by_idx = {b.index: b for b in base_blocks}
        existing_map: dict[int, TranslatedBlockItem] = (
            {tb.index: tb for tb in existing_dst.translated_blocks} if existing_dst is not None else {}
        )

        self.retranslate_page_btn.setEnabled(False)
        self.retranslate_page_btn.setText("Re-translating…")
        self._translating_count += 1
        self._update_status_bar()
        job_id = self._rlog.start_op(
            "Reader.Translate",
            f"partial scope={scope} unit={unit_idx} lang={dst_lang} engine={backend.name}",
        )

        def work() -> int:
            updated_count = 0
            if scope == "sentences":
                for blk_idx, sent_indices in sentence_map.items():
                    src_blk = block_by_idx.get(blk_idx)
                    if src_blk is None or not src_blk.text.strip() or not sent_indices:
                        continue
                    cur_tr = existing_map[blk_idx].text if blk_idx in existing_map else ""
                    new_tr = retranslate_block_sentences(
                        src_blk.text,
                        cur_tr,
                        sent_indices,
                        translate_fn=lambda txt, s, d: str(backend.translate(txt, s, d) or ""),
                        source_lang=src_lang,
                        target_lang=dst_lang,
                        glossary=glossary,
                        spacing_mode=reflow_mode,
                        group_context=group_context,
                    )
                    existing_map[blk_idx] = TranslatedBlockItem(
                        index=blk_idx,
                        text=new_tr,
                        edited=blk_idx in existing_map and existing_map[blk_idx].edited,
                        engine=backend.name,
                    )
                    updated_count += len(sent_indices)
            else:
                target_set = set(block_indices)
                prepared: list[ReaderBlock] = []
                for b in base_blocks:
                    if b.index not in target_set or not b.text.strip():
                        continue
                    if scope == "page" and preserve_edited and (ex := existing_map.get(b.index)) and ex.edited:
                        continue
                    prepared.append(replace(b, text=apply_spacing_mode(b.text, reflow_mode) or b.text))
                if prepared:
                    tr_items = translate_unit_blocks(
                        prepared,
                        translate_fn=lambda txt, s, d: str(backend.translate(txt, s, d) or ""),
                        source_lang=src_lang,
                        target_lang=dst_lang,
                        glossary=glossary,
                        engine_name=backend.name,
                        chunk_char_limit=2800 if group_context else 1,
                    )
                    for item in tr_items:
                        if not item.text.strip():
                            raise ValueError("The translator returned an empty paragraph.")
                        existing_map[item.index] = item
                        updated_count += 1

            if not updated_count:
                return 0
            if self.store.load_translation(self.book_id, unit_idx, dst_lang) != existing_dst:
                raise ValueError("The translation changed while you were working. Please select the text again.")
            merged_items = [
                existing_map.get(
                    b.index,
                    TranslatedBlockItem(index=b.index, text="", edited=False, engine=""),
                )
                for b in base_blocks
            ]
            unit = TranslatedUnit(
                book_id=self.book_id,
                unit_index=unit_idx,
                target_lang=dst_lang,
                engine=backend.name,
                source_blocks=tuple(base_blocks),
                translated_blocks=tuple(merged_items),
                updated_at=utc_now_iso(),
            )
            self.store.save_translation(unit)
            latest = self.store.get_book(self.book_id)
            if latest is not None and dst_lang not in latest.target_langs:
                self.store.upsert_book(replace(latest, target_langs=(*latest.target_langs, dst_lang)))
            return updated_count

        task = _ReaderTask(work)

        def done(res: object, err: str) -> None:
            self._tasks.discard(task)
            self._translating_count = max(0, self._translating_count - 1)
            self.retranslate_page_btn.setEnabled(True)
            self.retranslate_page_btn.setText("Re-translate…")
            if err:
                self._rlog.fail_op(
                    "Reader.Translate",
                    job_id,
                    task.error_exc or err,
                    f"partial scope={scope} unit={unit_idx}",
                )
                self._update_status_bar()
                InfoBar.warning(
                    title="Translation failed",
                    content=err,
                    orient=Qt.Orientation.Horizontal,
                    isClosable=True,
                    position=InfoBarPosition.TOP_RIGHT,
                    duration=5000,
                    parent=self,
                )
                return
            count = int(res) if isinstance(res, int) else 0
            self._rlog.complete_op(
                "Reader.Translate",
                job_id,
                f"partial scope={scope} unit={unit_idx} updated={count}",
                slow_ms=15000,
            )
            self._apply_successful_target_lang(dst_lang)
            self._book = self.store.get_book(self.book_id)
            self.pdf_canvas_scroll.invalidate_page(unit_idx)
            saved_ratio = self._current_unit_ratio
            self._render_stream_from(self._current_unit)
            if self._is_epub and saved_ratio > 0.0:
                QTimer.singleShot(25, lambda u=self._current_unit, r=saved_ratio: self._apply_unit_ratio(u, r))
            self.book_data_changed.emit(self.book_id)
            self._update_status_bar()
            noun = "sentence" if scope == "sentences" else "paragraph"
            if count != 1:
                noun += "s"
            InfoBar.success(
                title="Re-translated",
                content=f"Updated {count} {noun}.",
                orient=Qt.Orientation.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3500,
                parent=self,
            )

        task.signals.finished.connect(done)
        self._tasks.add(task)
        pool = QThreadPool.globalInstance()
        if pool is not None:
            pool.start(task)
        else:
            task.run()

    def _request_whole_book_translation(self) -> None:
        self.queue_whole_book_requested.emit(self.book_id, self._target_lang)

    def _edit_translated_paragraph(self, unit_index: int, block_index: int) -> None:
        unit = self.store.load_translation(self.book_id, unit_index, self._target_lang)
        if unit is None:
            return
        src_text = next((b.text for b in unit.source_blocks if b.index == block_index), "")
        cur_text = next((tb.text for tb in unit.translated_blocks if tb.index == block_index), "")
        dlg = ParagraphEditDialog(src_text, cur_text, self)
        if not dlg.exec():
            return
        new_text = dlg.edited_text()
        if new_text and self.store.update_single_translated_block(
            self.book_id,
            unit_index,
            self._target_lang,
            block_index,
            new_text,
            edited=True,
        ):
            self.pdf_canvas_scroll.invalidate_page(unit_index)
            self._render_stream_from(self._current_unit)
            self.book_data_changed.emit(self.book_id)

    def _retranslate_single_paragraph(self, unit_index: int, block_index: int, engine_name: str) -> None:
        backend = self.controller._backends.get(engine_name)
        unit = self.store.load_translation(self.book_id, unit_index, self._target_lang)
        src_block = next((b for b in unit.source_blocks if b.index == block_index), None) if unit else None
        if backend is None or src_block is None or self._book is None:
            return
        glossary = self.store.list_glossary(self.book_id)
        src_lang = self._book.source_lang or "auto"
        dst_lang = self._target_lang
        self._translating_count += 1
        self._update_status_bar()
        job_id = self._rlog.start_op(
            "Reader.Translate",
            f"paragraph unit={unit_index} block={block_index} lang={dst_lang} engine={backend.name}",
        )

        def work() -> str:
            items = translate_unit_blocks(
                [src_block],
                translate_fn=lambda t, s, d: str(backend.translate(t, s, d) or ""),
                source_lang=src_lang,
                target_lang=dst_lang,
                glossary=glossary,
                engine_name=backend.name,
            )
            return items[0].text if items else ""

        task = _ReaderTask(work)

        def done(res: object, err: str) -> None:
            self._tasks.discard(task)
            self._translating_count = max(0, self._translating_count - 1)
            if err:
                self._rlog.fail_op(
                    "Reader.Translate",
                    job_id,
                    task.error_exc or err,
                    f"paragraph unit={unit_index} block={block_index}",
                )
                self._update_status_bar()
                return
            if isinstance(res, str) and res.strip():
                self._rlog.complete_op(
                    "Reader.Translate",
                    job_id,
                    f"paragraph unit={unit_index} block={block_index}",
                    slow_ms=8000,
                )
                self.store.update_single_translated_block(
                    self.book_id,
                    unit_index,
                    dst_lang,
                    block_index,
                    res.strip(),
                    engine=backend.name,
                    edited=False,
                )
                self.pdf_canvas_scroll.invalidate_page(unit_index)
                self._render_stream_from(self._current_unit)
                self.book_data_changed.emit(self.book_id)
            else:
                self._rlog.complete_op(
                    "Reader.Translate",
                    job_id,
                    f"paragraph unit={unit_index} block={block_index} empty=true",
                    slow_ms=8000,
                )
            self._update_status_bar()

        task.signals.finished.connect(done)
        self._tasks.add(task)
        pool = QThreadPool.globalInstance()
        if pool is not None:
            pool.start(task)
        else:
            task.run()

    def _on_highlight_requested(
        self, color: str, unit_idx: int, block_idx: int, start_off: int, end_off: int, selected: str
    ) -> None:
        pane = self.translated_pane if self.sender() is self.translated_pane else self.original_pane
        hl = ReaderHighlight.create(
            self.book_id,
            unit_idx,
            selected,
            block_index=block_idx,
            start_offset=start_off,
            end_offset=end_off,
            color=color,
            target_lang=pane.highlight_language,
        )
        self.store.add_highlight(hl)
        for unit, start, _ in pane._unit_spans:
            if unit == unit_idx:
                pane._add_unit_highlights(start, [hl])
                pane.set_layer("dictionary", [])
                cursor = pane.textCursor()
                position = pane.verticalScrollBar().value()
                cursor.clearSelection()
                pane.setTextCursor(cursor)
                pane.verticalScrollBar().setValue(position)
                break
        self._load_toc_and_sidebar()
        self.book_data_changed.emit(self.book_id)

    def _toggle_bookmark(self) -> None:
        existing = [bm for bm in self.store.list_bookmarks(self.book_id) if bm.unit_index == self._current_unit]
        if existing:
            for bm in existing:
                self.store.delete_bookmark(bm.id)
        else:
            ratio = (
                self._current_unit_ratio
                if self._is_epub
                else (
                    0.0
                    if self.original_stack.currentWidget() is self.pdf_canvas_scroll
                    else self.original_pane.unit_scroll_fraction(self._current_unit)
                )
            )
            self.store.add_bookmark(
                ReaderBookmark.create(self.book_id, self._current_unit, scroll_ratio=max(0.0, min(1.0, float(ratio))))
            )
        self._refresh_marks_sidebar()
        self._sync_unit_controls()
        self.book_data_changed.emit(self.book_id)

    def _toggle_speech(self, visible: bool) -> None:
        self.speech_bar.setVisible(visible)
        if visible:
            self.speech_bar.side.setCurrentIndex(int(self._view_mode == "translated"))
        else:
            self.speech_bar.stop()

    def _read_aloud(self, translated: bool) -> None:
        self.speech_btn.setChecked(True)
        self.speech_bar.side.setCurrentIndex(int(translated))
        pane = self.translated_pane if translated else self.original_pane
        if self._view_mode == "lens" or (translated and self._view_mode == "original"):
            self._apply_view_mode("translated" if translated else "original")
        elif not translated and self._view_mode == "translated":
            self._apply_view_mode("original")
        if not translated and not self._is_epub and self._pdf_show_page_image:
            self.pdf_canvas_btn.setChecked(False)
        if not pane.isVisible():
            InfoBar.warning("Read aloud", "Translate this page first.", parent=self)
            return
        self.speech_bar.sync_book()
        self.speech_bar.start(pane, self._current_unit, self._pane_language(pane))

    def _pane_language(self, pane: _ReaderTextPane) -> str:
        if pane is self.original_pane:
            return (self._book.source_lang if self._book else "") or "auto"
        return self._target_lang

    def _refresh_words(
        self, pane: _ReaderTextPane, added: list[tuple[int, int, int, int]] | None = None,
    ) -> None:
        pane.highlight_words(self.store.vocabulary(self._pane_language(pane)), added)

    def _track_word(self, pane: _ReaderTextPane, term: str, state: str) -> None:
        lang = self._pane_language(pane)
        self.store.track_word(lang, term, state)
        self._show_words(lang)
        self._words_changed()

    def _words_changed(self) -> None:
        for view in (self.original_pane, self.translated_pane):
            self._refresh_words(view)
        if self.stats_btn.isChecked():
            self._refresh_stats()

    def _show_stats(self, expanded: bool) -> None:
        self.stats_btn.setText("Reading stats  ⌃" if expanded else "Reading stats  ⌄")
        self.stats_panel.setVisible(expanded)
        if expanded:
            self._refresh_stats()
            self.stats_timer.start()
        else:
            self.stats_timer.stop()

    def _refresh_stats(self) -> None:
        if not self._doc:
            return
        elapsed = max(0, int(time.monotonic() - self._session_started))
        seconds, sessions = self.store.get_book_reading_stats(self.book_id)
        pace = self.store.reading_pace(self.book_id, elapsed, len(self._units_visited))
        total = max(1, self._doc.unit_count())
        position = min(total, self._current_unit + self._current_unit_ratio)
        words = self.store.vocabulary(self._pane_language(self.original_pane))
        self.stats_panel.refresh(
            seconds + elapsed, sessions + 1, position / total,
            int(pace * (total - position)) if pace else None,
            self.store.reading_streak(active_today=elapsed > 0),
            sum(state == "mastered" for state in words.values()), len(words),
            self.store.reading_week(self.book_id, elapsed),
        )

    def _show_words(self, preferred: str = "") -> None:
        if self.vocab_btn.isChecked():
            languages = [self._pane_language(p) for p in (self.original_pane, self.translated_pane)]
            self.vocab_panel.refresh(languages, preferred)

    def changeEvent(self, event: QEvent | None) -> None:
        super().changeEvent(event)
        if (event and event.type() == QEvent.Type.ActivationChange and self.isActiveWindow()
                and hasattr(self, "translated_pane")):
            self.match_btn.setChecked(bool(self.controller.settings.get("reader_sentence_hover", True)))
            self._show_words()
            if self.cards_btn.isChecked():
                self.cards_panel.refresh()
            for pane in (self.original_pane, self.translated_pane):
                self._refresh_words(pane)

    def _show_history(self) -> None:
        from .reader_tools import RevisionDialog

        key = (self.book_id, self._current_unit, self._target_lang)
        current = self.store.load_translation(*key)
        versions = self.store.revisions(*key)
        if not current or not versions:
            InfoBar.info("Translation history", "No earlier translations here yet.", parent=self)
            return
        dialog = RevisionDialog(current, versions, self)
        if dialog.exec():
            if self.store.load_translation(*key) != current:
                InfoBar.warning("Translation changed", "Reopen history to review the latest version.", parent=self)
                return
            self.store.save_translation(replace(versions[dialog.version.currentIndex()], updated_at=utc_now_iso()))
            self.pdf_canvas_scroll.invalidate_page(key[1])
            self._render_stream_from(self._current_unit)
            self.book_data_changed.emit(self.book_id)

    # ------------------------------------------------------------------
    # Scoped Search (Ctrl+F / Ctrl+Shift+F) — Background Worker
    # ------------------------------------------------------------------

    def _focus_search(self, *, expand: bool = False) -> None:
        self.search_btn.setChecked(True)
        if expand:
            self.search_panel.set_expanded(True)
        self.search_edit.setFocus()
        self.search_edit.selectAll()

    def _toggle_search_bar(self, visible: bool) -> None:
        self.search_panel.setVisible(visible)
        if visible:
            self.search_edit.setFocus()
        else:
            self._search_debounce_timer.stop()
            self._search_cancel_event.set()
            self._search_token += 1
            if self._search_job_id is not None:
                self._rlog.cancel_op("Reader.Search", self._search_job_id, "closed")
                self._search_job_id = None
            self._clear_search_layers()

    def _handle_escape_shortcut(self) -> None:
        if hasattr(self, "search_panel") and self.search_panel.isVisible():
            self.search_btn.setChecked(False)
            self._focus_reading_surface()
        elif self._focus_mode:
            self.exit_focus_mode()

    def _reposition_focus_chrome(self) -> None:
        if not hasattr(self, "focus_top_bar"):
            return
        w = max(280, self.width())
        self.focus_top_bar.setGeometry(12, 8, max(240, w - 24), 40)
        self.focus_top_bar.raise_()
        pill_sz = self.focus_progress_pill.sizeHint()
        pw = max(90, pill_sz.width())
        ph = max(24, pill_sz.height())
        self.focus_progress_pill.setGeometry(max(8, w - pw - 14), max(8, self.height() - ph - 12), pw, ph)
        self.focus_progress_pill.raise_()

    def reveal_focus_bar(self) -> None:
        if self._focus_mode and hasattr(self, "focus_top_bar"):
            self._reposition_focus_chrome()
            self.focus_top_bar.show()
            self.focus_top_bar.raise_()

    def hide_focus_bar(self) -> None:
        if hasattr(self, "focus_top_bar") and self.focus_top_bar.isVisible():
            self.focus_top_bar.hide()

    def toggle_focus_mode(self) -> None:
        if self._focus_mode:
            self.exit_focus_mode()
        else:
            self.enter_focus_mode()

    def enter_focus_mode(self) -> None:
        if self._focus_mode:
            return
        was_maximized = bool(self.isMaximized())
        was_fullscreen = bool(self.isFullScreen())
        normal_size = (
            QSize(self.size())
            if (self.isVisible() and not was_maximized and not was_fullscreen)
            else QSize(self._last_normal_size)
        )
        active_tool = next((btn for btn in self.side_tools if btn.isChecked()), None)
        scroll_ratio = (
            self._current_unit_ratio
            if self._is_epub
            else (
                0.0
                if self.original_stack.currentWidget() is self.pdf_canvas_scroll
                else self.original_pane.unit_scroll_fraction(self._current_unit)
            )
        )
        self._focus_snapshot = {
            "was_maximized": was_maximized,
            "was_fullscreen": was_fullscreen,
            "normal_size": normal_size,
            "toc_visible": bool(self.toc_btn.isChecked()),
            "active_tool": active_tool,
            "left_width": self._left_width,
            "right_width": self._right_width,
            "workspace_sizes": list(self.workspace.sizes()),
            "status_visible": bool(self._status_bar_visible),
            "search_visible": bool(self.search_panel.isVisible()),
            "zoom": float(self._zoom),
            "current_unit": int(self._current_unit),
            "scroll_ratio": float(scroll_ratio),
        }
        self._focus_mode = True

        self.titleBar.hide()
        self.toolbar_host.hide()
        self.search_panel.hide()
        self.toc_panel.hide()
        self.tools_stack.hide()
        self.status_bar.hide()

        self._sync_title_bar_margins()
        if not was_fullscreen:
            self.showFullScreen()
        self._update_status_bar()
        self.focus_top_bar.hide()
        self.focus_progress_pill.show()
        self._reposition_focus_chrome()
        if scroll_ratio > 0.0 and self.original_stack.currentWidget() is not self.pdf_canvas_scroll:
            u = int(self._current_unit)
            self._apply_unit_ratio(u, scroll_ratio)
            QTimer.singleShot(25, lambda unit=u, ratio=scroll_ratio: self._apply_unit_ratio(unit, ratio))

    def exit_focus_mode(self) -> None:
        if not self._focus_mode:
            return
        cur_unit = int(self._current_unit)
        cur_ratio = (
            self._current_unit_ratio
            if self._is_epub
            else (
                0.0
                if self.original_stack.currentWidget() is self.pdf_canvas_scroll
                else self.original_pane.unit_scroll_fraction(cur_unit)
            )
        )
        snap = self._focus_snapshot or {}
        self._focus_mode = False
        self._focus_snapshot = None

        self.focus_top_bar.hide()
        self.focus_progress_pill.hide()

        was_maximized = bool(snap.get("was_maximized", False))
        was_fullscreen = bool(snap.get("was_fullscreen", False))
        normal_size = snap.get("normal_size")
        if was_maximized:
            self.showMaximized()
        elif not was_fullscreen:
            self.showNormal()
            if isinstance(normal_size, QSize) and normal_size.isValid():
                self._last_normal_size = QSize(normal_size)
                self.resize(normal_size)

        self.titleBar.show()
        self.toolbar_host.show()
        self._sync_row2_visibility()

        toc_visible = bool(snap.get("toc_visible", True))
        self.toc_btn.blockSignals(True)
        self.toc_btn.setChecked(toc_visible)
        self.toc_btn.blockSignals(False)
        self.toc_panel.setVisible(toc_visible)

        active_tool = snap.get("active_tool")
        for btn, panel in self.side_tools.items():
            is_act = btn is active_tool
            btn.blockSignals(True)
            btn.setChecked(is_act)
            btn.blockSignals(False)
            if is_act:
                self.tools_stack.setCurrentWidget(panel)
        self.tools_stack.setVisible(active_tool is not None)

        if "left_width" in snap:
            self._left_width = int(snap["left_width"])
        if "right_width" in snap:
            self._right_width = int(snap["right_width"])
        if isinstance(ws := snap.get("workspace_sizes"), list) and len(ws) == 3:
            self.workspace.setSizes([int(x) for x in ws])
        else:
            self._restore_widths()

        self.status_bar.setVisible(self._status_bar_visible)
        self.search_panel.setVisible(bool(snap.get("search_visible", False)))

        if cur_ratio > 0.0 and self.original_stack.currentWidget() is not self.pdf_canvas_scroll:
            self._apply_unit_ratio(cur_unit, cur_ratio)
            QTimer.singleShot(25, lambda unit=cur_unit, ratio=cur_ratio: self._apply_unit_ratio(unit, ratio))

        self._sync_title_bar_margins()
        self._relayout_toolbar()
        self._update_status_bar()
        self._focus_reading_surface()

    def _focus_reading_surface(self) -> None:
        if self.original_stack.currentWidget() is self.original_pane and self.original_pane.isVisible():
            self.original_pane.setFocus()
        elif self.translated_stack.currentWidget() is self.translated_pane and self.translated_pane.isVisible():
            self.translated_pane.setFocus()
        else:
            self.setFocus()

    def _persist_search_options(self) -> None:
        s = self.controller.settings
        s.set("reader_search_scope", self.search_panel.scope())
        s.set("reader_search_range", self.search_panel.search_range())
        s.set("reader_search_case", self.search_panel.case_sensitive())
        s.set("reader_search_whole_word", self.search_panel.whole_word())
        s.set("reader_search_regex", self.search_panel.use_regex())

    def _on_search_query_or_options_changed(self) -> None:
        self._search_dirty = True
        raw = self.search_edit.text()
        if not (raw if self.search_panel.use_regex() else raw.strip()):
            self._search_debounce_timer.stop()
            self._run_search()
            return
        self._search_debounce_timer.start()

    def _on_search_step_or_run(self, delta: int) -> None:
        if self._search_debounce_timer.isActive() or self._search_dirty:
            self._search_debounce_timer.stop()
            self._run_search()
            return
        self._step_search(delta)

    def _clear_search_layers(self) -> None:
        if hasattr(self, "original_pane"):
            self.original_pane.set_layer("search", [])
            self.original_pane.set_layer("search_active", [])
        if hasattr(self, "translated_pane"):
            self.translated_pane.set_layer("search", [])
            self.translated_pane.set_layer("search_active", [])

    @staticmethod
    def _utf16_match_range(pane: _ReaderTextPane, match: BookSearchMatch) -> tuple[int, int] | None:
        doc = pane.document()
        if doc is None:
            return None
        b_start = next(
            (s for u, b, s, _ in pane._block_spans if (u, b) == (match.unit_index, match.block_index)),
            None,
        )
        if b_start is None:
            return None
        text = pane._block_texts.get((match.unit_index, match.block_index), "")
        if not (0 <= match.char_start < match.char_end <= len(text)):
            return None
        u16_s = b_start + len(text[: match.char_start].encode("utf-16-le")) // 2
        u16_e = b_start + len(text[: match.char_end].encode("utf-16-le")) // 2
        max_pos = max(0, doc.characterCount() - 1)
        u16_s = max(0, min(max_pos, u16_s))
        u16_e = max(u16_s, min(max_pos, u16_e))
        return (u16_s, u16_e) if u16_e > u16_s else None

    def _apply_search_highlights(self) -> None:
        if not self._search_matches or (hasattr(self, "search_panel") and not self.search_panel.isVisible()):
            self._clear_search_layers()
            return
        dark = isDarkTheme()
        passive_bg = QColor(250, 204, 21, 58 if dark else 78)
        active_bg = themeColor()
        active_bg.setAlpha(145)

        pane_hits: dict[_ReaderTextPane, list[QTextEdit.ExtraSelection]] = {
            self.original_pane: [],
            self.translated_pane: [],
        }
        pane_active: dict[_ReaderTextPane, list[QTextEdit.ExtraSelection]] = {
            self.original_pane: [],
            self.translated_pane: [],
        }
        loaded_orig = set(self.original_pane._loaded_units)
        loaded_tr = set(self.translated_pane._loaded_units)

        for idx, match in enumerate(self._search_matches):
            if match.pane == "original":
                if match.unit_index not in loaded_orig:
                    continue
                pane = self.original_pane
            else:
                if match.unit_index not in loaded_tr:
                    continue
                pane = self.translated_pane
            span = self._utf16_match_range(pane, match)
            if span is None:
                continue
            doc = pane.document()
            if doc is None:
                continue
            sel = QTextEdit.ExtraSelection()
            sel.cursor = QTextCursor(doc)
            sel.cursor.setPosition(span[0])
            sel.cursor.setPosition(span[1], QTextCursor.MoveMode.KeepAnchor)
            if idx == self._search_cursor:
                sel.format.setBackground(active_bg)
                pane_active[pane].append(sel)
            else:
                sel.format.setBackground(passive_bg)
                pane_hits[pane].append(sel)

        for pane in (self.original_pane, self.translated_pane):
            pane.set_layer("search", pane_hits[pane])
            pane.set_layer("search_active", pane_active[pane])

    def _run_search(self) -> None:
        self._search_dirty = False
        raw = self.search_edit.text()
        use_regex = self.search_panel.use_regex()
        query = raw if use_regex else raw.strip()
        if not query or self._book is None:
            self._search_cancel_event.set()
            self._search_token += 1
            if self._search_job_id is not None:
                self._rlog.cancel_op("Reader.Search", self._search_job_id, "cleared")
                self._search_job_id = None
            self._search_matches = []
            self._search_cursor = -1
            self.search_panel.set_results(None)
            self._clear_search_layers()
            return

        self._search_cancel_event.set()
        cancel_ev = threading.Event()
        self._search_cancel_event = cancel_ev
        self._search_token += 1
        token = self._search_token
        dst_lang = self._target_lang
        scope = self.search_panel.scope()
        search_range = self.search_panel.search_range()
        case_sensitive = self.search_panel.case_sensitive()
        whole_word = self.search_panel.whole_word()
        cur_unit = self._current_unit
        reflow_mode = str(self.controller.settings.get("reader_reflow_mode", "auto") or "auto")
        strip_hf = bool(self.controller.settings.get("reader_strip_headers_footers", True))
        cross_merge = bool(self.controller.settings.get("reader_cross_page_merge", False))

        if self._search_job_id is not None:
            self._rlog.cancel_op("Reader.Search", self._search_job_id, "superseded")
            self._search_job_id = None
        job_id = self._rlog.start_op(
            "Reader.Search",
            f"scope={scope} range={search_range} qlen={len(query)} lang={dst_lang or 'none'}",
        )
        self._search_job_id = job_id
        self.search_count_lbl.setText("Searching…")
        book = self._book

        def work() -> BookSearchResult:
            return search_book(
                book,
                self.store,
                query,
                scope=scope,
                search_range=search_range,
                current_unit=cur_unit,
                target_lang=dst_lang,
                case_sensitive=case_sensitive,
                whole_word=whole_word,
                use_regex=use_regex,
                reflow_mode=reflow_mode,
                strip_headers_footers=strip_hf,
                cross_page_merge=cross_merge,
                cancel_event=cancel_ev,
            )

        task = _ReaderTask(work)

        def done(res: object, err: str) -> None:
            self._tasks.discard(task)
            if token != self._search_token or cancel_ev.is_set():
                if self._search_job_id == job_id:
                    self._search_job_id = None
                self._rlog.cancel_op("Reader.Search", job_id, "stale")
                return
            if self._search_job_id == job_id:
                self._search_job_id = None
            if err or not isinstance(res, BookSearchResult):
                self._rlog.fail_op("Reader.Search", job_id, task.error_exc or err or "invalid_result")
                self._search_matches = []
                self._search_cursor = -1
                self.search_panel.set_results(BookSearchResult(matches=[], error=err or "Search failed."))
                self._clear_search_layers()
                return
            if res.cancelled:
                self._rlog.cancel_op("Reader.Search", job_id, "cancelled")
                return
            self._rlog.complete_op(
                "Reader.Search",
                job_id,
                f"matches={len(res.matches)} units={res.units_scanned}",
                slow_ms=2500,
            )
            self._search_matches = list(res.matches)
            if res.error or not res.matches:
                self._search_cursor = -1
                self.search_panel.set_results(res, toc_entries=self._toc_entries, active_index=-1)
                self._clear_search_layers()
                return
            self._search_cursor = 0
            self.search_panel.set_results(res, toc_entries=self._toc_entries, active_index=0)
            self._jump_to_search_match()

        task.signals.finished.connect(done)
        self._tasks.add(task)
        pool = QThreadPool.globalInstance()
        if pool is not None:
            pool.start(task)
        else:
            task.run()

    def _on_search_match_selected(self, index: int) -> None:
        if 0 <= index < len(self._search_matches):
            self._search_cursor = index
            self._jump_to_search_match()

    def _step_search(self, delta: int) -> None:
        if not self._search_matches:
            return
        self._search_cursor = (self._search_cursor + delta) % len(self._search_matches)
        self._jump_to_search_match()

    def _jump_to_search_match(self) -> None:
        if not (0 <= self._search_cursor < len(self._search_matches)):
            return
        match = self._search_matches[self._search_cursor]
        self.search_panel.set_active_index(self._search_cursor, total=len(self._search_matches))

        if match.pane == "translated":
            if self._view_mode in {"original", "lens"}:
                self._apply_view_mode("side_by_side")
        else:
            if not self._is_epub and self._pdf_show_page_image:
                self.pdf_canvas_btn.setChecked(False)
            if self._view_mode == "lens":
                has_tr = self.store.load_translation(self.book_id, match.unit_index, self._target_lang) is not None
                self._apply_view_mode("side_by_side" if has_tr else "original")
            elif self._view_mode == "translated":
                self._apply_view_mode("side_by_side")

        target_pane = self.original_pane if match.pane == "original" else self.translated_pane
        if self._current_unit != match.unit_index or match.unit_index not in target_pane._loaded_units:
            self._jump_to_unit(match.unit_index)

        span = self._utf16_match_range(target_pane, match)
        doc = target_pane.document()
        if span is not None and doc is not None:
            cur = QTextCursor(doc)
            cur.setPosition(span[0])
            self._syncing_scroll = True
            try:
                target_pane.setTextCursor(cur)
                target_pane.ensureCursorVisible()
                if (vp := target_pane.viewport()) is not None and (sb := target_pane.verticalScrollBar()) is not None:
                    rect = target_pane.cursorRect(cur)
                    delta = rect.center().y() - (vp.height() // 2)
                    sb.setValue(max(sb.minimum(), min(sb.maximum(), sb.value() + delta)))
            finally:
                self._syncing_scroll = False
        else:
            target_pane.scroll_to_anchor(match.unit_index, match.block_index, 0.0)
        self._apply_search_highlights()

    # ------------------------------------------------------------------
    # Book Markdown Notes
    # ------------------------------------------------------------------

    def _load_notes(self, *, select_id: str = "") -> None:
        self._notes = self.store.list_notes(self.book_id)
        if not self._notes:
            prefix = "Page" if (self._book and self._book.format == "pdf") else "Chapter"
            created = self.store.save_note(
                ReaderNote.create(self.book_id, f"{prefix} {self._current_unit + 1} Notes", "")
            )
            self._notes = [created]

        self.note_combo.blockSignals(True)
        self.note_combo.clear()
        for note in self._notes:
            label = note.title or (f"Unit {note.unit_index + 1}" if note.unit_index >= 0 else "General Note")
            self.note_combo.addItem(label, userData=note.id)
        target_id = select_id or self._active_note_id or self._notes[0].id
        idx = self.note_combo.findData(target_id)
        self.note_combo.setCurrentIndex(max(0, idx))
        self.note_combo.blockSignals(False)
        self._display_active_note()

    def _display_active_note(self) -> None:
        nid = str(self.note_combo.currentData() or "")
        self._active_note_id = nid
        note = next((n for n in self._notes if n.id == nid), None)
        if note is None:
            return
        self.note_title_edit.blockSignals(True)
        self.note_editor.blockSignals(True)
        self.note_title_edit.setText(note.title)
        self.note_editor.setPlainText(note.content_md)
        self.note_title_edit.blockSignals(False)
        self.note_editor.blockSignals(False)
        if self.note_stack.currentIndex() == 1:
            self._show_note_preview()

    def _on_note_selected(self) -> None:
        self._flush_active_note()
        self._display_active_note()

    def _flush_active_note(self) -> None:
        if self._note_save_timer.isActive():
            self._note_save_timer.stop()
        note = next((n for n in self._notes if n.id == self._active_note_id), None)
        if note is None:
            return
        new_title = self.note_title_edit.text().strip()
        new_md = self.note_editor.toPlainText()
        if new_title == note.title and new_md == note.content_md:
            return
        saved = self.store.save_note(
            replace(note, title=new_title, content_md=new_md, updated_at=utc_now_iso())
        )
        self._notes = [saved if n.id == saved.id else n for n in self._notes]
        idx = self.note_combo.findData(saved.id)
        if idx >= 0:
            self.note_combo.setItemText(idx, saved.title or "Book Note")
        self._refresh_marks_sidebar()
        self.book_data_changed.emit(self.book_id)

    def _insert_quote_at_cursor(self) -> None:
        prefix = "Page" if (self._book and self._book.format == "pdf") else "Chapter"
        ref = f"{prefix} {self._current_unit + 1}"
        selected = ""
        for pane in (self.original_pane, self.translated_pane):
            if pane.textCursor().hasSelection():
                selected = pane.textCursor().selectedText().replace("\u2029", "\n").strip()
                if selected:
                    break
        snippet = f"> {selected}\n> — *{ref}*\n\n" if selected else f"### {ref}\n\n"
        self.note_editor.insertPlainText(snippet)
        self.note_editor.setFocus()

    def _create_new_note(self) -> None:
        self._flush_active_note()
        prefix = "Page" if (self._book and self._book.format == "pdf") else "Chapter"
        note = self.store.save_note(
            ReaderNote.create(
                self.book_id,
                f"{prefix} {self._current_unit + 1} Note",
                "",
                unit_index=self._current_unit,
            )
        )
        self._load_notes(select_id=note.id)
        self._refresh_marks_sidebar()
        self.book_data_changed.emit(self.book_id)

    def _delete_active_note(self) -> None:
        if not self._active_note_id:
            return
        deleted_id = self._active_note_id
        for hl in self.store.list_highlights(self.book_id):
            if hl.note_id == deleted_id:
                self.store.update_highlight(hl.id, clear_note=True)
        self.store.delete_note(deleted_id)
        self._active_note_id = ""
        self._load_notes()
        self._refresh_marks_sidebar()
        self.book_data_changed.emit(self.book_id)

    def _add_note_with_quote(self, quote: str, unit_idx: int | None = None) -> None:
        self._flush_active_note()
        resolved_unit = self._current_unit if unit_idx is None else int(unit_idx)
        prefix = "Page" if (self._book and self._book.format == "pdf") else "Chapter"
        note = self.store.save_note(
            ReaderNote.create(
                self.book_id,
                f"{prefix} {resolved_unit + 1} Quote",
                f"> {quote}\n\n",
                unit_index=resolved_unit,
                quote_text=quote,
            )
        )
        self._load_notes(select_id=note.id)
        self.notes_btn.setChecked(True)
        self.note_editor.setFocus()
        self._refresh_marks_sidebar()
        self.book_data_changed.emit(self.book_id)

    def _show_note_preview(self) -> None:
        self._flush_active_note()
        self.note_preview.setMarkdown(self.note_editor.toPlainText())
        self.note_stack.setCurrentIndex(1)

    def _export_book_notes(self) -> None:
        self._flush_active_note()
        if self._book is None:
            return
        safe_name = "".join(c if c.isalnum() or c in {"-", "_"} else "_" for c in self._book.title).strip("_") or "notes"
        filename, _ = QFileDialog.getSaveFileName(
            self,
            "Export Book Notes",
            f"{safe_name}_notes.md",
            "Markdown (*.md);;Plain text (*.txt);;JSON (*.json)",
        )
        if not filename:
            return
        path = Path(filename)
        fmt = path.suffix.lstrip(".").lower() or "md"
        export_notes_document(
            path,
            books={self._book.id: self._book},
            notes=self.store.list_notes(self.book_id),
            highlights=self.store.list_highlights(self.book_id),
            fmt=fmt,
        )

    def eventFilter(self, watched: object, event: QEvent | None) -> bool:
        if event is not None and getattr(self, "_collapsible_row2", False) and not getattr(self, "_focus_mode", False):
            if watched is getattr(self, "toolbar_host", None) or watched is getattr(self, "toolbar_ribbon_hint", None):
                if event.type() == QEvent.Type.Enter:
                    self.expand_toolbar_row2()
                elif event.type() == QEvent.Type.Leave and watched is self.toolbar_host:
                    self._row2_collapse_timer.start()
                elif (
                    event.type() == QEvent.Type.MouseButtonRelease
                    and watched is self.toolbar_ribbon_hint
                    and isinstance(event, QMouseEvent)
                    and event.button() == Qt.MouseButton.LeftButton
                ):
                    self.expand_toolbar_row2()
                    return True
        if event is not None and getattr(self, "_focus_mode", False):
            if event.type() == QEvent.Type.MouseMove and isinstance(event, QMouseEvent):
                local_y = self.mapFromGlobal(event.globalPosition().toPoint()).y()
                if local_y <= 36:
                    self.reveal_focus_bar()
                elif local_y > 54 and not self.focus_exit_btn.hasFocus():
                    self.hide_focus_bar()
            elif event.type() == QEvent.Type.Leave and watched is getattr(self, "focus_top_bar", None):
                if not self.focus_exit_btn.hasFocus():
                    self.hide_focus_bar()
        if hasattr(self, "original_pane") and event and event.type() in (QEvent.Type.MouseMove, QEvent.Type.Leave):
            for pane, peer in ((self.original_pane, self.translated_pane), (self.translated_pane, self.original_pane)):
                if watched is pane.viewport():
                    if (isinstance(event, QMouseEvent) and not event.buttons() and peer.isVisible()
                            and self.controller.settings.get("reader_sentence_hover", True)):
                        pane.match_sentence(pane.cursorForPosition(event.pos()).position(), peer)
                    elif peer._layers.get("match"):
                        peer.set_layer("match", [])
                    break
        return super().eventFilter(watched, event)  # type: ignore[arg-type]
