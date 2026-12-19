"""QTextEdit subclass with hover-underline and hold-to-lookup dictionary support."""

from __future__ import annotations

import time

from PyQt6.QtCore import QEvent, QPoint, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QContextMenuEvent,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QTextCharFormat,
    QTextCursor,
    QWheelEvent,
)
from PyQt6.QtWidgets import QApplication, QTextEdit, QWidget
from qfluentwidgets import themeColor

from screen_translate.core.dictionary import clean_lookup_word, segment_word_at_index
from screen_translate.ui.widgets.smooth_scroll import WheelScroller


class DictionaryTextEdit(QTextEdit):
    """Editable QTextEdit that underlines words on hover and emits ``word_clicked`` after click-and-hold.

    Behavior:
    - When ``dictionary_hover_mode`` is ON: hovering underlines the word under the cursor;
      clicking and holding fills the target text with a smooth progress highlight and emits
      ``word_clicked`` once held (~380 ms). Quick clicks allow normal cursor/selection work.
    - Blocked/highlighted text override: highlight any substring (or single CJK compound)
      and click-and-hold anywhere inside that selection to look up the highlighted text
      verbatim instead of the auto-segmented word.
    - When ``dictionary_hover_mode`` is OFF: normal editing works undisturbed, and holding
      ``Ctrl`` + hovering/click-and-holding triggers dictionary lookup anytime.
    - Right-clicking always includes a "Look up in Dictionary" action.
    """

    word_clicked = pyqtSignal(str, QPoint)
    anki_card_requested = pyqtSignal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._wheel_scroller = WheelScroller(self)
        self._hover_mode = True
        self._hover_span: tuple[int, int] | None = None
        self._press_pos: QPoint | None = None
        self._press_word: str = ""
        self._press_had_ctrl = False

        self._hold_duration_ms: int = 380
        self._hold_tick_ms: int = 16
        self._hold_started_at: float = 0.0
        self._hold_progress: float = 0.0
        self._hold_span: tuple[int, int] | None = None
        self._hold_rects: list[QRectF] = []
        self._hold_word: str = ""
        self._hold_global_pos: QPoint = QPoint()
        self._hold_triggered: bool = False
        self._hold_preserved_selection: bool = False

        self._hold_timer = QTimer(self)
        self._hold_timer.setInterval(self._hold_tick_ms)
        self._hold_timer.timeout.connect(self._on_hold_tick)

        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.textChanged.connect(self._on_text_changed)

    def dictionary_hover_mode(self) -> bool:
        """Return True when hover-and-hold dictionary mode is active."""
        return self._hover_mode

    def set_dictionary_hover_mode(self, enabled: bool) -> None:
        """Enable or disable hover-and-hold dictionary mode."""
        self._hover_mode = bool(enabled)
        if not self._hover_mode:
            self._cancel_hold()
            self._clear_hover()

    def wheelEvent(self, event: QWheelEvent | None) -> None:  # type: ignore[override]
        if event is not None and not (event.modifiers() & Qt.KeyboardModifier.ControlModifier):
            if self._wheel_scroller.scroll(event):
                return
        super().wheelEvent(event)

    def _on_text_changed(self) -> None:
        self._cancel_hold()
        self._clear_hover()

    def _is_trigger_active(self, modifiers: Qt.KeyboardModifier | None = None) -> bool:
        if self._hover_mode:
            return True
        mods = modifiers if modifiers is not None else QApplication.keyboardModifiers()
        return bool(mods & Qt.KeyboardModifier.ControlModifier)

    def _word_at_viewport_pos(self, pos: QPoint) -> tuple[str, int, int] | None:
        """Return ``(cleaned_word, start_pos, end_pos)`` under viewport coordinate *pos*."""
        cursor = self.cursorForPosition(pos)
        if cursor.isNull():
            return None
        # Ensure the pointer is actually over text rather than empty trailing space.
        rect = self.cursorRect(cursor)
        if abs(pos.y() - rect.center().y()) > max(20, rect.height() + 6):
            return None
        if pos.x() > rect.right() + 28:
            return None

        doc = self.document()
        if doc is None or doc.isEmpty():
            return None

        block = cursor.block()
        block_text = block.text()
        if not block_text.strip():
            return None

        local_index = cursor.positionInBlock()
        seg = segment_word_at_index(block_text, local_index, allow_load=False)
        if seg is None:
            return None
        cleaned, local_start, local_end = seg
        block_start = block.position()
        return cleaned, block_start + local_start, block_start + local_end

    def _selected_hit_at_viewport_pos(self, pos: QPoint) -> tuple[str, int, int] | None:
        """If *pos* falls inside an existing text selection, return its cleaned text & span."""
        cur = self.textCursor()
        if not cur.hasSelection():
            return None
        sel_start = cur.selectionStart()
        sel_end = cur.selectionEnd()
        if sel_end <= sel_start:
            return None
        click_cur = self.cursorForPosition(pos)
        if click_cur.isNull():
            return None
        rect = self.cursorRect(click_cur)
        if abs(pos.y() - rect.center().y()) > max(20, rect.height() + 6):
            return None
        click_idx = click_cur.position()
        if not (sel_start <= click_idx <= sel_end):
            return None
        selected_word = clean_lookup_word(cur.selectedText().replace("\u2029", " "))
        if not selected_word:
            return None
        return selected_word, sel_start, sel_end

    def _start_hold(
        self,
        *,
        word: str,
        start: int,
        end: int,
        local_pos: QPoint,
        global_pos: QPoint,
        had_ctrl: bool,
        preserved_selection: bool,
    ) -> None:
        self._press_pos = local_pos
        self._press_word = word
        self._press_had_ctrl = had_ctrl
        self._hold_started_at = time.monotonic()
        self._hold_progress = 0.0
        self._hold_span = (start, end)
        self._hold_rects = self._span_line_rects(start, end)
        self._hold_word = word
        self._hold_global_pos = global_pos
        self._hold_triggered = False
        self._hold_preserved_selection = preserved_selection
        self._hold_timer.start()
        self.viewport().update()

    def _cancel_hold(self) -> None:
        was_active = self._hold_span is not None or self._hold_progress > 0.0
        if self._hold_timer.isActive():
            self._hold_timer.stop()
        self._press_pos = None
        self._press_word = ""
        self._hold_started_at = 0.0
        self._hold_progress = 0.0
        self._hold_span = None
        self._hold_rects = []
        self._hold_word = ""
        self._hold_triggered = False
        self._hold_preserved_selection = False
        if was_active:
            self.viewport().update()

    def _on_hold_tick(self) -> None:
        if self._hold_span is None or not self._hold_word:
            self._cancel_hold()
            return
        elapsed_ms = (time.monotonic() - self._hold_started_at) * 1000.0
        self._hold_progress = min(1.0, elapsed_ms / max(1, self._hold_duration_ms))
        self.viewport().update()
        if self._hold_progress >= 1.0:
            word = self._hold_word
            global_pos = self._hold_global_pos
            self._hold_timer.stop()
            self._hold_triggered = True
            self._hold_started_at = 0.0
            self._hold_progress = 0.0
            self._hold_span = None
            self._hold_rects = []
            self._hold_word = ""
            self._press_pos = None
            self._press_word = ""
            self.viewport().update()
            self.word_clicked.emit(word, global_pos)

    def _span_line_rects(self, start: int, end: int) -> list[QRectF]:
        """Compute viewport rectangles per visual line covering document range [start, end)."""
        doc = self.document()
        if doc is None or end <= start:
            return []
        cur_start = QTextCursor(doc)
        cur_start.setPosition(start)
        cur_end = QTextCursor(doc)
        cur_end.setPosition(end)
        r_start = self.cursorRect(cur_start)
        r_end = self.cursorRect(cur_end)

        if abs(r_start.top() - r_end.top()) <= 2 and r_end.left() >= r_start.left():
            w = float(max(2, r_end.left() - r_start.left()))
            return [QRectF(float(r_start.left()), float(r_start.top()), w, float(max(1, r_start.height())))]

        rects: list[QRectF] = []
        line_top: float | None = None
        line_bottom: float = 0.0
        line_left: float = 0.0
        line_right: float = 0.0
        for pos in range(start, end):
            ch = doc.characterAt(pos)
            if ch in ("\n", "\r", "\u2029"):
                continue
            c1 = QTextCursor(doc)
            c1.setPosition(pos)
            c2 = QTextCursor(doc)
            c2.setPosition(pos + 1)
            r1 = self.cursorRect(c1)
            r2 = self.cursorRect(c2)
            if abs(r1.top() - r2.top()) > 2 or r2.left() < r1.left():
                c_eol = QTextCursor(c1)
                c_eol.movePosition(QTextCursor.MoveOperation.EndOfLine)
                r2 = self.cursorRect(c_eol)
            seg_left = float(min(r1.left(), r2.left()))
            seg_right = float(max(r1.right(), r2.right()))
            seg_top = float(r1.top())
            seg_bottom = float(max(r1.bottom(), r2.bottom()))
            if line_top is not None and abs(seg_top - line_top) <= 2.0:
                line_left = min(line_left, seg_left)
                line_right = max(line_right, seg_right)
                line_bottom = max(line_bottom, seg_bottom)
            else:
                if line_top is not None and line_right > line_left:
                    rects.append(
                        QRectF(line_left, line_top, line_right - line_left, max(1.0, line_bottom - line_top))
                    )
                line_top = seg_top
                line_bottom = seg_bottom
                line_left = seg_left
                line_right = seg_right
        if line_top is not None and line_right > line_left:
            rects.append(
                QRectF(line_left, line_top, line_right - line_left, max(1.0, line_bottom - line_top))
            )
        return rects

    def _apply_hover(self, start: int, end: int) -> None:
        if self._hover_span == (start, end):
            return
        self._hover_span = (start, end)
        doc = self.document()
        if doc is None:
            return
        sel = QTextEdit.ExtraSelection()
        cursor = QTextCursor(doc)
        cursor.setPosition(start)
        cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
        fmt = QTextCharFormat()
        fmt.setFontUnderline(True)
        fmt.setUnderlineStyle(QTextCharFormat.UnderlineStyle.SingleUnderline)
        fmt.setUnderlineColor(themeColor())
        sel.cursor = cursor
        sel.format = fmt
        self.setExtraSelections([sel])
        self.viewport().setCursor(Qt.CursorShape.PointingHandCursor)

    def _clear_hover(self) -> None:
        if self._hover_span is not None:
            self._hover_span = None
            self.setExtraSelections([])
        self.viewport().setCursor(Qt.CursorShape.IBeamCursor)

    def paintEvent(self, event: QPaintEvent) -> None:  # type: ignore[override]
        super().paintEvent(event)
        if self._hold_span is None or self._hold_progress <= 0.0:
            return
        rects = self._hold_rects or self._span_line_rects(*self._hold_span)
        if not rects:
            return

        total_width = sum(r.width() for r in rects)
        if total_width <= 0.0:
            return

        accent = QColor(themeColor())
        track_color = QColor(accent)
        track_color.setAlpha(38)
        fill_color = QColor(accent)
        fill_color.setAlpha(115)
        bar_color = QColor(accent)
        bar_color.setAlpha(235)

        painter = QPainter(self.viewport())
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)

        remaining = total_width * self._hold_progress
        for rect in rects:
            painter.setBrush(track_color)
            painter.drawRoundedRect(rect, 3.0, 3.0)
            if remaining > 0.0:
                seg_w = min(rect.width(), remaining)
                fill_rect = QRectF(rect.left(), rect.top(), seg_w, rect.height())
                painter.setBrush(fill_color)
                painter.drawRoundedRect(fill_rect, 3.0, 3.0)
                bar_rect = QRectF(rect.left(), rect.bottom() - 2.0, seg_w, 2.0)
                painter.setBrush(bar_color)
                painter.drawRect(bar_rect)
                remaining -= seg_w
        painter.end()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if self._hold_span is not None and self._press_pos is not None:
            if (event.position().toPoint() - self._press_pos).manhattanLength() > 5:
                preserved = self._hold_preserved_selection
                self._cancel_hold()
                if preserved:
                    super().mouseMoveEvent(event)
                    return

        if event.buttons() == Qt.MouseButton.NoButton and self._is_trigger_active(event.modifiers()):
            sel_hit = self._selected_hit_at_viewport_pos(event.position().toPoint())
            hit = sel_hit or self._word_at_viewport_pos(event.position().toPoint())
            if hit is not None:
                _word, start, end = hit
                self._apply_hover(start, end)
            else:
                self._clear_hover()
        else:
            if self._hover_span is not None:
                self._clear_hover()
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        self._cancel_hold()
        if event.button() == Qt.MouseButton.LeftButton and self._is_trigger_active(event.modifiers()):
            pos = event.position().toPoint()
            sel_hit = self._selected_hit_at_viewport_pos(pos)
            if sel_hit is not None:
                word, start, end = sel_hit
                self._start_hold(
                    word=word,
                    start=start,
                    end=end,
                    local_pos=pos,
                    global_pos=event.globalPosition().toPoint(),
                    had_ctrl=bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier),
                    preserved_selection=True,
                )
                event.accept()
                return
            hit = self._word_at_viewport_pos(pos)
            if hit is not None:
                word, start, end = hit
                self._start_hold(
                    word=word,
                    start=start,
                    end=end,
                    local_pos=pos,
                    global_pos=event.globalPosition().toPoint(),
                    had_ctrl=bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier),
                    preserved_selection=False,
                )
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            if self._hold_triggered:
                preserved = self._hold_preserved_selection
                self._cancel_hold()
                if preserved:
                    event.accept()
                    return
                super().mouseReleaseEvent(event)
                return
            if self._hold_preserved_selection:
                click_cur = self.cursorForPosition(event.position().toPoint())
                if not click_cur.isNull():
                    self.setTextCursor(click_cur)
                self._cancel_hold()
                event.accept()
                return
            self._cancel_hold()
        super().mouseReleaseEvent(event)

    def keyReleaseEvent(self, event: QKeyEvent) -> None:  # type: ignore[override]
        if not self._hover_mode and event.key() == Qt.Key.Key_Control:
            self._cancel_hold()
            self._clear_hover()
        super().keyReleaseEvent(event)

    def leaveEvent(self, event: QEvent) -> None:  # type: ignore[override]
        self._cancel_hold()
        self._clear_hover()
        super().leaveEvent(event)

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:  # type: ignore[override]
        self._cancel_hold()
        menu = self.createStandardContextMenu()
        if menu is None:
            return
        if self.property("allowAnkiCards"):
            if card_text := self.textCursor().selectedText().replace("\u2029", "\n").strip():
                anki_action = menu.addAction("Make Anki flashcard…")
                anki_action.triggered.connect(lambda: self.anki_card_requested.emit(card_text))
        selected = clean_lookup_word(self.textCursor().selectedText())
        if not selected:
            hit = self._word_at_viewport_pos(event.pos())
            if hit is not None:
                selected = hit[0]
        if selected:
            display = selected if len(selected) <= 28 else f"{selected[:25]}…"
            first_action = menu.actions()[0] if menu.actions() else None
            lookup_act = menu.addAction(f"Look up '{display}' in Dictionary")
            if lookup_act is not None:
                global_pos = event.globalPos()
                lookup_act.triggered.connect(
                    lambda _checked=False, w=selected, p=global_pos: self.word_clicked.emit(w, p)
                )
                if first_action is not None:
                    menu.removeAction(lookup_act)
                    menu.insertAction(first_action, lookup_act)
                    menu.insertSeparator(first_action)
        menu.exec(event.globalPos())
        menu.deleteLater()
