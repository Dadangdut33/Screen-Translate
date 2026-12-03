"""QTextEdit subclass with hover-underline and click-to-lookup dictionary support."""

from __future__ import annotations

from PyQt6.QtCore import QEvent, QPoint, Qt, pyqtSignal
from PyQt6.QtGui import (
    QContextMenuEvent,
    QKeyEvent,
    QMouseEvent,
    QTextCharFormat,
    QTextCursor,
)
from PyQt6.QtWidgets import QApplication, QTextEdit, QWidget
from qfluentwidgets import themeColor

from screen_translate.core.dictionary import clean_lookup_word, segment_word_at_index


class DictionaryTextEdit(QTextEdit):
    """Editable QTextEdit that underlines words on hover and emits ``word_clicked`` for dictionary lookup.

    Option A behavior:
    - When ``dictionary_hover_mode`` is ON: hovering underlines the word under the cursor
      and a simple left-click (without drag-selecting text) opens the dictionary popup.
    - When ``dictionary_hover_mode`` is OFF: normal editing works undisturbed, and holding
      ``Ctrl`` + hovering/clicking still triggers dictionary lookup anytime.
    - Right-clicking always includes a "Look up in Dictionary" action (supports highlighted
      phrases and CJK compounds as well as single words).
    """

    word_clicked = pyqtSignal(str, QPoint)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._hover_mode = True
        self._hover_span: tuple[int, int] | None = None
        self._press_pos: QPoint | None = None
        self._press_word: str = ""
        self._press_had_ctrl = False

        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.textChanged.connect(self._clear_hover)

    def dictionary_hover_mode(self) -> bool:
        """Return True when single-click hover dictionary mode is active."""
        return self._hover_mode

    def set_dictionary_hover_mode(self, enabled: bool) -> None:
        """Enable or disable single-click hover-underline dictionary mode."""
        self._hover_mode = bool(enabled)
        if not self._hover_mode:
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

        # Check character at cursor position within the current text block
        block = cursor.block()
        block_text = block.text()
        if not block_text.strip():
            return None

        local_index = cursor.positionInBlock()
        seg = segment_word_at_index(block_text, local_index)
        if seg is None:
            return None
        cleaned, local_start, local_end = seg
        block_start = block.position()
        return cleaned, block_start + local_start, block_start + local_end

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

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if event.buttons() == Qt.MouseButton.NoButton and self._is_trigger_active(event.modifiers()):
            hit = self._word_at_viewport_pos(event.position().toPoint())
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
        if event.button() == Qt.MouseButton.LeftButton and self._is_trigger_active(event.modifiers()):
            hit = self._word_at_viewport_pos(event.position().toPoint())
            if hit is not None:
                self._press_pos = event.position().toPoint()
                self._press_word = hit[0]
                self._press_had_ctrl = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
            else:
                self._press_pos = None
                self._press_word = ""
        else:
            self._press_pos = None
            self._press_word = ""
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        super().mouseReleaseEvent(event)
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self._press_pos is not None
            and self._press_word
        ):
            delta = (event.position().toPoint() - self._press_pos).manhattanLength()
            has_drag_selection = self.textCursor().hasSelection()
            if delta <= 4 and not has_drag_selection:
                word = self._press_word
                global_pos = event.globalPosition().toPoint()
                self._press_pos = None
                self._press_word = ""
                self.word_clicked.emit(word, global_pos)
                return
        self._press_pos = None
        self._press_word = ""

    def keyReleaseEvent(self, event: QKeyEvent) -> None:  # type: ignore[override]
        if not self._hover_mode and event.key() == Qt.Key.Key_Control:
            self._clear_hover()
        super().keyReleaseEvent(event)

    def leaveEvent(self, event: QEvent) -> None:  # type: ignore[override]
        self._clear_hover()
        super().leaveEvent(event)

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:  # type: ignore[override]
        menu = self.createStandardContextMenu()
        if menu is None:
            return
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
