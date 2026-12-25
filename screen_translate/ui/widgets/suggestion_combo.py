"""Reusable editable combo box with commit-only selection behavior."""

from __future__ import annotations

from PyQt6.QtCore import QSize, QSortFilterProxyModel, Qt, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QFocusEvent, QResizeEvent, QStandardItem, QStandardItemModel
from PyQt6.QtWidgets import QCompleter, QLabel, QWidget
from qfluentwidgets import EditableComboBox

_SEARCH_KEY_ROLE = Qt.ItemDataRole.UserRole + 10


class _SearchKeyFilterProxy(QSortFilterProxyModel):
    """Filter items against both displayed text and hidden language-code search keys."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._query = ""

    def set_query(self, query: str) -> None:
        cleaned = query.strip().casefold()
        if cleaned != self._query:
            self._query = cleaned
            self.invalidateFilter()

    def filterAcceptsRow(self, source_row: int, source_parent: object) -> bool:
        if not self._query:
            return True
        model = self.sourceModel()
        if model is None:
            return True
        idx = model.index(source_row, 0, source_parent)  # type: ignore[arg-type]
        haystack = str(idx.data(_SEARCH_KEY_ROLE) or idx.data(Qt.ItemDataRole.DisplayRole) or "")
        return self._query in haystack.casefold()


class _SearchKeyCompleter(QCompleter):
    """Completer that delegates filtering to _SearchKeyFilterProxy."""

    def __init__(self, proxy: _SearchKeyFilterProxy, parent: QWidget | None = None) -> None:
        super().__init__(proxy, parent)
        self._proxy = proxy
        self.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.setFilterMode(Qt.MatchFlag.MatchContains)
        self.setMaxVisibleItems(10)
        self.setCompletionMode(QCompleter.CompletionMode.UnfilteredPopupCompletion)

    def splitPath(self, path: str | None) -> list[str]:  # type: ignore[override]
        self._proxy.set_query(str(path or ""))
        return [""]


class SuggestionComboBox(EditableComboBox):
    """Editable combo box that allows search/completion by name or code without adding items."""

    committed = pyqtSignal(int)

    def __init__(self, parent: QWidget | None = None, *, show_leading_icon: bool = False) -> None:
        super().__init__(parent)
        self._show_leading_icon = show_leading_icon
        self._last_valid_index = -1
        self._last_committed_index = -1
        self._editing = False
        self._compact_mode = False
        self._syncing_compact_text = False

        self._leading_icon_label = QLabel(self)
        self._leading_icon_label.setObjectName("SuggestionComboLeadingFlag")
        self._leading_icon_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._leading_icon_label.setFixedSize(16, 12)
        self._leading_icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._leading_icon_label.hide()

        self.setMaxVisibleItems(10)
        self.activated.connect(self._on_item_activated)
        self.editingFinished.connect(self._on_editing_finished)

    def is_compact_mode(self) -> bool:
        """Return whether the combo displays a compact flag + language code."""
        return self._compact_mode

    def set_compact_mode(self, enabled: bool) -> None:
        """Toggle compact display mode (flag + uppercase language code)."""
        enabled_bool = bool(enabled)
        if enabled_bool != self._compact_mode:
            self._compact_mode = enabled_bool
        self._sync_display_for_current_index()

    def _compact_label_for_index(self, index: int) -> str:
        """Return the short uppercase code for compact display at *index*."""
        if 0 <= index < self.count():
            code = str(self.itemData(index) or "").strip()
            return code.upper() if code else self.itemText(index)
        return ""

    def _position_leading_icon(self) -> None:
        """Keep the leading flag icon vertically centered inside the edit field."""
        y = max(0, (self.height() - self._leading_icon_label.height()) // 2)
        self._leading_icon_label.move(8, y)

    def _sync_display_for_current_index(self) -> None:
        """Update the line edit text and leading flag icon to match the active mode."""
        index = self.currentIndex()
        if index < 0 or index >= self.count():
            self._leading_icon_label.hide()
            self.setTextMargins(0, 0, 29, 0)
            return

        target_text = (
            self._compact_label_for_index(index)
            if self._compact_mode
            else self.itemText(index)
        )
        icon = self.itemIcon(index)
        if (self._compact_mode or self._show_leading_icon) and not icon.isNull():
            self._leading_icon_label.setPixmap(icon.pixmap(QSize(16, 12)))
            self._position_leading_icon()
            self._leading_icon_label.show()
            self.setTextMargins(20, 0, 29, 0)
        else:
            self._leading_icon_label.hide()
            self.setTextMargins(0, 0, 29, 0)

        if self.text() != target_text:
            self._syncing_compact_text = True
            prev = self.blockSignals(True)
            try:
                self.setText(target_text)
            finally:
                self.blockSignals(prev)
                self._syncing_compact_text = False

        if not self._editing:
            self.setCursorPosition(0)

    def _onComboTextChanged(self, text: str) -> None:  # type: ignore[override]
        if self._syncing_compact_text:
            return
        self._currentIndex = -1
        self.currentTextChanged.emit(text)

        for i, item in enumerate(self.items):
            if item.text == text:
                self._currentIndex = i
                self.currentIndexChanged.emit(i)
                return

        if self._compact_mode and not self._editing:
            cleaned = text.strip().casefold()
            if cleaned:
                for i in range(self.count()):
                    if self._compact_label_for_index(i).casefold() == cleaned:
                        self._currentIndex = i
                        self.currentIndexChanged.emit(i)
                        return

    def _exact_code_index(self, text: str) -> int:
        """Return item index whose hidden userData matches *text* case-insensitively."""
        cleaned = text.strip().casefold()
        if not cleaned:
            return -1
        for i in range(self.count()):
            data = str(self.itemData(i) or "").strip().casefold()
            if data and data == cleaned:
                return i
        return -1

    def _onReturnPressed(self) -> None:  # type: ignore[override]
        text = self.text().strip()
        if not text:
            self._restore_current_value()
            return
        index = self.findText(text)
        if index < 0:
            index = self._exact_code_index(text)
        if index >= 0 and index != self.currentIndex():
            self.setCurrentIndex(index)
        elif index < 0:
            matched_index = self._single_completion_index(text)
            if matched_index >= 0:
                self.setCurrentIndex(matched_index)
            else:
                self._restore_current_value()
        self._editing = False
        self._sync_display_for_current_index()
        self._emit_commit_if_needed()

    def refresh_completer(self) -> None:
        """Rebuild the completer with both visible labels and item userData search keys."""
        source_model = QStandardItemModel(self)
        for i in range(self.count()):
            label = self.itemText(i)
            if not label.strip():
                continue
            code = str(self.itemData(i) or "").strip()
            item = QStandardItem(label)
            icon = self.itemIcon(i)
            if not icon.isNull():
                item.setIcon(icon)
            search_key = f"{label} {code} {code.replace('-', ' ')} {code.replace('-', '')}".casefold()
            item.setData(search_key, _SEARCH_KEY_ROLE)
            source_model.appendRow(item)

        proxy = _SearchKeyFilterProxy(self)
        proxy.setSourceModel(source_model)
        completer = _SearchKeyCompleter(proxy, self)
        self.setCompleter(completer)

    def focusInEvent(self, event: QFocusEvent) -> None:  # type: ignore[override]
        self._editing = True
        super().focusInEvent(event)
        if self._compact_mode:
            self.selectAll()

    def resizeEvent(self, event: QResizeEvent) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        self._position_leading_icon()

    def clear(self) -> None:  # type: ignore[override]
        super().clear()
        self._leading_icon_label.hide()
        self.setTextMargins(0, 0, 29, 0)

    def focusOutEvent(self, event: QFocusEvent) -> None:  # type: ignore[override]
        if self._is_completer_popup_open() or (
            event.reason() == Qt.FocusReason.PopupFocusReason
        ):
            super().focusOutEvent(event)
            return
        self._editing = False
        self._finalize_text()
        super().focusOutEvent(event)

    def _single_completion_index(self, text: str) -> int:
        """Return the only matching completion index, or -1 if ambiguous/none."""
        completer = self.completer()
        if completer is None:
            return -1
        completer.setCompletionPrefix(text)
        model = completer.completionModel()
        if model.rowCount() != 1:
            return -1
        match_text = str(model.index(0, 0).data() or "").strip()
        return self.findText(match_text)

    def _restore_current_value(self) -> None:
        """Restore the currently selected valid item text."""
        index = self._last_valid_index
        if index >= 0:
            self.setCurrentIndex(index)
        else:
            self.clear()

    def setCurrentIndex(self, index: int) -> None:  # type: ignore[override]
        super().setCurrentIndex(index)
        if index >= 0:
            self._last_valid_index = index
        self._sync_display_for_current_index()

    def _emit_commit_if_needed(self) -> None:
        """Emit a commit signal only when the committed selection actually changed."""
        index = self.currentIndex()
        if index >= 0 and index != self._last_committed_index:
            self._last_committed_index = index
            self.committed.emit(index)

    def _finalize_text(self) -> None:
        """Validate the current editor text and commit only a valid selection."""
        text = self.text().strip()
        if text:
            exact_index = self.findText(text)
            if exact_index < 0:
                exact_index = self._exact_code_index(text)
            if exact_index >= 0:
                self.setCurrentIndex(exact_index)
            else:
                matched_index = self._single_completion_index(text)
                if matched_index >= 0:
                    self.setCurrentIndex(matched_index)
                else:
                    self._restore_current_value()
        else:
            if not self._editing:
                self._restore_current_value()
        self._sync_display_for_current_index()
        self._emit_commit_if_needed()

    def _is_completer_popup_open(self) -> bool:
        """Return whether the completer popup is currently visible."""
        completer = self.completer()
        if completer is None:
            return False
        popup = completer.popup()
        return bool(popup is not None and popup.isVisible())

    @pyqtSlot()
    def _on_editing_finished(self) -> None:
        """Commit the edited text only after real editing is complete."""
        if self._is_completer_popup_open() or self._editing:
            return
        self._finalize_text()

    @pyqtSlot(int)
    def _on_item_activated(self, index: int) -> None:
        """Commit a selection chosen from the popup list."""
        if index < 0:
            return
        self._editing = False
        self._last_valid_index = index
        self._sync_display_for_current_index()
        self._emit_commit_if_needed()
