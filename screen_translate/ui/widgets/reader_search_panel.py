"""Compact and expandable scoped document search bar & grouped results list for ReaderWindow."""

from __future__ import annotations

from collections.abc import Sequence

from PyQt6.QtCore import QEvent, QModelIndex, QObject, QRect, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFontMetrics, QKeyEvent, QPainter, QPalette
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CaptionLabel,
    ComboBox,
    LineEdit,
    PillPushButton,
    StrongBodyLabel,
    ToggleToolButton,
    ToolButton,
    TreeWidget,
    isDarkTheme,
    themeColor,
)

from screen_translate.core.reader.models import BookSearchMatch, BookSearchResult, TOCEntry
from screen_translate.ui.widgets import bind_toggle_qta_icon, load_qta_icon

_ROLE_MATCH = Qt.ItemDataRole.UserRole
_ROLE_INDEX = Qt.ItemDataRole.UserRole + 1


class _SearchMatchDelegate(QStyledItemDelegate):
    """Paints grouped search match rows with a pane badge and plain-text match emphasis."""

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        match = index.data(_ROLE_MATCH)
        if isinstance(match, BookSearchMatch):
            return QSize(max(180, option.rect.width()), 28)
        return super().sizeHint(option, index)

    def paint(self, painter: QPainter | None, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        if painter is None:
            return
        match = index.data(_ROLE_MATCH)
        if not isinstance(match, BookSearchMatch):
            super().paint(painter, option, index)
            return

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = option.rect.adjusted(2, 2, -2, -2)
        dark = isDarkTheme()
        accent = themeColor()

        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        if selected:
            bg = QColor(accent)
            bg.setAlpha(48 if dark else 34)
            painter.setBrush(bg)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(rect, 5, 5)
        elif hovered:
            bg = QColor(255, 255, 255, 18) if dark else QColor(0, 0, 0, 14)
            painter.setBrush(bg)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(rect, 5, 5)

        badge_text = "Orig" if match.pane == "original" else (f"Tr·{match.target_lang}" if match.target_lang else "Tr")
        badge_w = 54 if len(badge_text) > 4 else 42
        badge_rect = QRect(rect.left() + 4, rect.top() + (rect.height() - 18) // 2, badge_w, 18)
        badge_bg = QColor("#2563EB") if match.pane == "original" else QColor("#059669")
        badge_bg.setAlpha(45 if dark else 28)
        painter.setBrush(badge_bg)
        painter.setPen(QColor("#60A5FA") if match.pane == "original" else QColor("#34D399"))
        painter.drawRoundedRect(badge_rect, 4, 4)

        badge_font = painter.font()
        badge_font.setPointSize(max(7, badge_font.pointSize() - 2))
        badge_font.setBold(True)
        painter.setFont(badge_font)
        badge_fg = QColor("#DBEAFE") if (dark and match.pane == "original") else (
            QColor("#D1FAE5") if dark else (QColor("#1D4ED8") if match.pane == "original" else QColor("#047857"))
        )
        painter.setPen(badge_fg)
        painter.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, badge_text)

        text_rect = QRect(badge_rect.right() + 8, rect.top(), max(20, rect.right() - badge_rect.right() - 12), rect.height())
        base_font = option.font
        painter.setFont(base_font)
        fm = QFontMetrics(base_font)

        snippet = match.snippet
        ms = max(0, min(len(snippet), match.snippet_match_start))
        me = max(ms, min(len(snippet), match.snippet_match_end))
        normal_col = option.palette.color(QPalette.ColorRole.Text)
        if not normal_col.isValid():
            normal_col = QColor("#ECECEC" if dark else "#18181B")

        if me > ms:
            pre = snippet[:ms]
            hit = snippet[ms:me]
            post = snippet[me:]
            x = text_rect.left()
            baseline = text_rect.top() + (text_rect.height() + fm.ascent() - fm.descent()) // 2

            painter.setPen(normal_col)
            if pre:
                painter.drawText(x, baseline, pre)
                x += fm.horizontalAdvance(pre)

            bold_font = base_font
            bold_font.setBold(True)
            fm_b = QFontMetrics(bold_font)
            hit_w = fm_b.horizontalAdvance(hit)
            hit_bg = QColor(accent)
            hit_bg.setAlpha(72 if dark else 54)
            painter.fillRect(QRect(x - 1, text_rect.top() + 3, hit_w + 2, text_rect.height() - 6), hit_bg)
            painter.setFont(bold_font)
            painter.setPen(accent.lighter(135) if dark else accent.darker(125))
            painter.drawText(x, baseline, hit)
            x += hit_w

            painter.setFont(base_font)
            painter.setPen(normal_col)
            if post and x < text_rect.right():
                elided_post = fm.elidedText(post, Qt.TextElideMode.ElideRight, max(10, text_rect.right() - x))
                painter.drawText(x, baseline, elided_post)
        else:
            painter.setPen(normal_col)
            elided = fm.elidedText(snippet, Qt.TextElideMode.ElideRight, text_rect.width())
            painter.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided)

        painter.restore()


class ReaderSearchPanel(QWidget):
    """Scoped search bar with optional collapsible grouped occurrence list."""

    search_changed = pyqtSignal()
    next_requested = pyqtSignal()
    prev_requested = pyqtSignal()
    match_selected = pyqtSignal(int)
    close_requested = pyqtSignal()
    options_changed = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setStyleSheet("background: transparent;")
        self._is_pdf = False
        self._item_by_match_idx: dict[int, QTreeWidgetItem] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        bar = QHBoxLayout()
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(6)

        self.search_edit = LineEdit(self)
        self.search_edit.setPlaceholderText("Search original, translated, or both…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setAccessibleName("Search document")
        self.search_edit.installEventFilter(self)
        self.search_edit.textChanged.connect(lambda _t: self.search_changed.emit())
        bar.addWidget(self.search_edit, 1)

        self.scope_combo = ComboBox(self)
        self.scope_combo.addItem("Original", userData="original")
        self.scope_combo.addItem("Translated", userData="translated")
        self.scope_combo.addItem("Both", userData="both")
        self.scope_combo.setCurrentIndex(2)
        self.scope_combo.setFixedWidth(116)
        self.scope_combo.setToolTip("Search original pane, saved translations, or both")
        self.scope_combo.setAccessibleName("Search scope")
        self.scope_combo.currentIndexChanged.connect(lambda _i: self._emit_option_search())
        bar.addWidget(self.scope_combo)

        self.range_combo = ComboBox(self)
        self.range_combo.addItem("Entire book", userData="document")
        self.range_combo.addItem("Current chapter", userData="current")
        self.range_combo.setFixedWidth(138)
        self.range_combo.setToolTip("Search the entire document or only the current unit")
        self.range_combo.setAccessibleName("Search range")
        self.range_combo.currentIndexChanged.connect(lambda _i: self._emit_option_search())
        bar.addWidget(self.range_combo)

        self.case_btn = PillPushButton(self)
        self.case_btn.setText("Aa")
        self.case_btn.setCheckable(True)
        self.case_btn.setFixedSize(40, 30)
        self.case_btn.setToolTip("Match case")
        self.case_btn.setAccessibleName("Match case")
        self.case_btn.toggled.connect(lambda _c: self._emit_option_search())
        bar.addWidget(self.case_btn)

        self.word_btn = PillPushButton(self)
        self.word_btn.setText("Word")
        self.word_btn.setCheckable(True)
        self.word_btn.setFixedSize(56, 30)
        self.word_btn.setToolTip("Match whole words")
        self.word_btn.setAccessibleName("Whole word")
        self.word_btn.toggled.connect(lambda _c: self._emit_option_search())
        bar.addWidget(self.word_btn)

        self.regex_btn = PillPushButton(self)
        self.regex_btn.setText(".*")
        self.regex_btn.setCheckable(True)
        self.regex_btn.setFixedSize(40, 30)
        self.regex_btn.setToolTip("Use safe regular expression")
        self.regex_btn.setAccessibleName("Regular expression")
        self.regex_btn.toggled.connect(lambda _c: self._emit_option_search())
        bar.addWidget(self.regex_btn)

        self.count_lbl = CaptionLabel("", self)
        self.count_lbl.setMinimumWidth(68)
        self.count_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        bar.addWidget(self.count_lbl)

        self.prev_btn = ToolButton(load_qta_icon("mdi6.chevron-up"), self)
        self.prev_btn.setToolTip("Previous occurrence (Shift+Enter)")
        self.prev_btn.setAccessibleName("Previous match")
        self.prev_btn.clicked.connect(self.prev_requested.emit)
        bar.addWidget(self.prev_btn)

        self.next_btn = ToolButton(load_qta_icon("mdi6.chevron-down"), self)
        self.next_btn.setToolTip("Next occurrence (Enter)")
        self.next_btn.setAccessibleName("Next match")
        self.next_btn.clicked.connect(self.next_requested.emit)
        bar.addWidget(self.next_btn)

        self.expand_btn = ToggleToolButton(self)
        bind_toggle_qta_icon(self.expand_btn, "mdi6.format-list-bulleted")
        self.expand_btn.setToolTip("Expand occurrence list (Ctrl+Shift+F)")
        self.expand_btn.setAccessibleName("Expand search results")
        self.expand_btn.toggled.connect(self.set_expanded)
        bar.addWidget(self.expand_btn)

        self.close_btn = ToolButton(load_qta_icon("mdi6.close"), self)
        self.close_btn.setToolTip("Close search (Escape)")
        self.close_btn.setAccessibleName("Close search")
        self.close_btn.clicked.connect(self.close_requested.emit)
        bar.addWidget(self.close_btn)

        root.addLayout(bar)

        self.results_container = QWidget(self)
        self.results_container.setStyleSheet("background: transparent;")
        r_lay = QVBoxLayout(self.results_container)
        r_lay.setContentsMargins(0, 2, 0, 0)
        r_lay.setSpacing(4)

        summary_row = QHBoxLayout()
        summary_row.setContentsMargins(2, 0, 2, 0)
        summary_row.setSpacing(8)
        self.summary_lbl = StrongBodyLabel("", self.results_container)
        summary_row.addWidget(self.summary_lbl)
        self.notice_lbl = CaptionLabel("", self.results_container)
        self.notice_lbl.setWordWrap(True)
        self.notice_lbl.hide()
        summary_row.addWidget(self.notice_lbl, 1)
        r_lay.addLayout(summary_row)

        self.results_tree = TreeWidget(self.results_container)
        self.results_tree.setHeaderHidden(True)
        self.results_tree.setIndentation(14)
        self.results_tree.setAnimated(False)
        self.results_tree.setMaximumHeight(210)
        self.results_tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.results_tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.results_tree.setStyleSheet("QTreeWidget { background: transparent; border: none; }")
        self._delegate = _SearchMatchDelegate(self.results_tree)
        self.results_tree.setItemDelegate(self._delegate)
        self.results_tree.itemClicked.connect(self._on_tree_clicked)
        self.results_tree.itemActivated.connect(self._on_tree_clicked)
        r_lay.addWidget(self.results_tree)

        self.results_container.hide()
        root.addWidget(self.results_container)

    def configure(
        self,
        *,
        is_pdf: bool,
        scope: str,
        search_range: str,
        case_sensitive: bool,
        whole_word: bool,
        use_regex: bool,
    ) -> None:
        self._is_pdf = bool(is_pdf)
        cur_idx = self.range_combo.findData("current")
        if cur_idx >= 0:
            self.range_combo.setItemText(cur_idx, "Current page" if is_pdf else "Current chapter")

        for combo, val in ((self.scope_combo, scope), (self.range_combo, search_range)):
            idx = combo.findData(val)
            if idx >= 0:
                combo.blockSignals(True)
                combo.setCurrentIndex(idx)
                combo.blockSignals(False)

        for btn, enabled in (
            (self.case_btn, case_sensitive),
            (self.word_btn, whole_word),
            (self.regex_btn, use_regex),
        ):
            btn.blockSignals(True)
            btn.setChecked(bool(enabled))
            btn.blockSignals(False)

    def scope(self) -> str:
        return str(self.scope_combo.currentData() or "both")

    def search_range(self) -> str:
        return str(self.range_combo.currentData() or "document")

    def case_sensitive(self) -> bool:
        return self.case_btn.isChecked()

    def whole_word(self) -> bool:
        return self.word_btn.isChecked()

    def use_regex(self) -> bool:
        return self.regex_btn.isChecked()

    def is_expanded(self) -> bool:
        return self.expand_btn.isChecked()

    def set_expanded(self, expanded: bool) -> None:
        exp = bool(expanded)
        self.expand_btn.blockSignals(True)
        self.expand_btn.setChecked(exp)
        self.expand_btn.blockSignals(False)
        self.results_container.setVisible(exp)

    def set_results(
        self,
        result: BookSearchResult | None,
        *,
        toc_entries: Sequence[TOCEntry] = (),
        active_index: int = -1,
    ) -> None:
        self._item_by_match_idx.clear()
        self.results_tree.blockSignals(True)
        self.results_tree.clear()

        if result is None:
            self.results_tree.blockSignals(False)
            self.count_lbl.setText("")
            self.summary_lbl.setText("")
            self.notice_lbl.clear()
            self.notice_lbl.hide()
            return

        if result.error:
            self.results_tree.blockSignals(False)
            self.count_lbl.setText("Error")
            self.summary_lbl.setText(result.error)
            self.notice_lbl.clear()
            self.notice_lbl.hide()
            return

        matches = result.matches
        unit_name = "page" if self._is_pdf else "chapter"
        units_noun = "pages" if self._is_pdf else "chapters"
        unit_count = len({m.unit_index for m in matches})
        match_noun = "match" if len(matches) == 1 else "matches"
        loc_noun = unit_name if unit_count == 1 else units_noun
        if matches:
            self.summary_lbl.setText(f"{len(matches)} {match_noun} across {unit_count} {loc_noun}")
        else:
            self.summary_lbl.setText("0 matches")

        notices: list[str] = []
        if result.truncated:
            notices.append(f"Showing first {len(matches)} matches")
        if self.scope() in {"translated", "both"} and result.untranslated_units > 0:
            if result.untranslated_units == result.units_scanned and result.units_scanned > 0:
                notices.append("No saved translations yet (searches cached translations only)")
            else:
                notices.append(f"{result.untranslated_units} untranslated {unit_name}(s) skipped")
        if self.scope() in {"original", "both"} and result.empty_source_units > 0 and self._is_pdf:
            notices.append(f"{result.empty_source_units} page(s) have no extracted/OCR text")

        if notices:
            self.notice_lbl.setText(" · ".join(notices))
            self.notice_lbl.show()
        else:
            self.notice_lbl.clear()
            self.notice_lbl.hide()

        toc_by_unit: dict[int, str] = {}
        for entry in toc_entries:
            if entry.title.strip():
                toc_by_unit[entry.unit_index] = entry.title.strip()

        grouped: dict[int, list[tuple[int, BookSearchMatch]]] = {}
        for idx, match in enumerate(matches):
            grouped.setdefault(match.unit_index, []).append((idx, match))

        for unit_idx, pairs in grouped.items():
            if self._is_pdf:
                glabel = f"Page {unit_idx + 1}"
            else:
                title = ""
                for u, t in sorted(toc_by_unit.items()):
                    if u <= unit_idx:
                        title = t
                    else:
                        break
                glabel = f"Chapter {unit_idx + 1} — {title}" if title else f"Chapter {unit_idx + 1}"

            g_item = QTreeWidgetItem(self.results_tree)
            g_item.setText(0, f"{glabel} ({len(pairs)})")
            g_item.setData(0, _ROLE_INDEX, -1)
            f = g_item.font(0)
            f.setBold(True)
            g_item.setFont(0, f)

            for idx, match in pairs:
                c_item = QTreeWidgetItem(g_item)
                c_item.setData(0, _ROLE_MATCH, match)
                c_item.setData(0, _ROLE_INDEX, idx)
                c_item.setToolTip(0, match.snippet)
                self._item_by_match_idx[idx] = c_item
            g_item.setExpanded(True)

        self.results_tree.blockSignals(False)
        self.set_active_index(active_index, total=len(matches))

    def set_active_index(self, active_index: int, *, total: int | None = None) -> None:
        n = len(self._item_by_match_idx) if total is None else total
        if n <= 0 or active_index < 0 or active_index >= n:
            if not self.count_lbl.text() == "Error":
                self.count_lbl.setText(f"0 {('matches' if n == 0 else '')}".strip() if n == 0 else f"- / {n}")
            return
        self.count_lbl.setText(f"{active_index + 1} / {n}")
        item = self._item_by_match_idx.get(active_index)
        if item is not None:
            self.results_tree.blockSignals(True)
            if parent := item.parent():
                parent.setExpanded(True)
            self.results_tree.setCurrentItem(item)
            self.results_tree.scrollToItem(item)
            self.results_tree.blockSignals(False)

    def _emit_option_search(self) -> None:
        self.options_changed.emit()
        if self.search_edit.text().strip():
            self.search_changed.emit()

    def _on_tree_clicked(self, item: QTreeWidgetItem, _column: int) -> None:
        idx = item.data(0, _ROLE_INDEX)
        if isinstance(idx, int) and idx >= 0:
            self.match_selected.emit(idx)
        elif item.childCount() > 0:
            item.setExpanded(not item.isExpanded())

    def eventFilter(self, watched: QObject | None, event: QEvent | None) -> bool:
        if watched is self.search_edit and isinstance(event, QKeyEvent) and event.type() == QEvent.Type.KeyPress:
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                    self.prev_requested.emit()
                else:
                    self.next_requested.emit()
                event.accept()
                return True
            if event.key() == Qt.Key.Key_Escape:
                self.close_requested.emit()
                event.accept()
                return True
        return super().eventFilter(watched, event)

    def keyPressEvent(self, event: QKeyEvent | None) -> None:
        if event is not None and event.key() == Qt.Key.Key_Escape:
            self.close_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)
