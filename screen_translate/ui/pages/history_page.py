"""Translation history window."""

from __future__ import annotations

import logging
import math
from pathlib import Path
from typing import TYPE_CHECKING

from PyQt6.QtCore import QSize, Qt, pyqtSlot
from PyQt6.QtGui import QShowEvent
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    ComboBox,
    LineEdit,
    MessageBox,
    PushButton,
    TableWidget,
    TransparentToolButton,
    isDarkTheme,
    qconfig,
)

from screen_translate.core.history import (
    HistoryEntry,
    clear_history,
    delete_history_by_ids,
    load_history,
)
from screen_translate.ui.theme.style_sheet import StyleSheet
from screen_translate.ui.widgets.icons import load_qta_icon

if TYPE_CHECKING:
    from screen_translate.ui.controller import AppController

logger = logging.getLogger(__name__)

_COL_ID = 0
_COL_FROM = 1
_COL_TO = 2
_COL_ENGINE = 3
_COL_OCR_TAGS = 4
_COL_QUERY = 5
_COL_RESULT = 6


class HistoryPage(QWidget):
    """Embedded translation history page."""

    def __init__(self, controller: AppController) -> None:
        """Create the history page.

        Args:
            controller: Application controller.
        """
        super().__init__()
        self.controller = controller
        self.setObjectName("HistoryPage")
        StyleSheet.AUXILIARY_WINDOW.apply(self)
        self._all_entries: list[HistoryEntry] = []
        self._filtered_entries: list[HistoryEntry] = []
        self._page_size: int = 25
        self._current_page: int = 1
        self._total_pages: int = 1
        self._build_ui()
        self._refresh_theme_styles()
        qconfig.themeChanged.connect(self._refresh_theme_styles)
        self._load()

    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        vl = QVBoxLayout(self)
        vl.setContentsMargins(16, 14, 16, 14)
        vl.setSpacing(12)

        # Search bar
        hl = QHBoxLayout()
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(8)
        hl.addWidget(QLabel("Search:", self))
        self._search = LineEdit(self)
        self._search.setPlaceholderText("Type to filter…")
        self._search.textChanged.connect(self._filter)
        hl.addWidget(self._search, 1)

        self._btn_refresh = PushButton("Refresh", self)
        self._btn_refresh.clicked.connect(self._load)
        hl.addWidget(self._btn_refresh)

        self._btn_delete = PushButton("Delete Selected", self)
        self._btn_delete.clicked.connect(self._delete_selected)
        self._btn_delete.setEnabled(False)
        hl.addWidget(self._btn_delete)

        self._btn_open_images = PushButton("Open OCR Images", self)
        self._btn_open_images.clicked.connect(self._open_selected_images)
        self._btn_open_images.setEnabled(False)
        hl.addWidget(self._btn_open_images)

        self._btn_clear = PushButton("Clear All", self)
        self._btn_clear.clicked.connect(self._clear_all)
        self._btn_clear.setEnabled(False)
        hl.addWidget(self._btn_clear)

        vl.addLayout(hl)

        # Table
        self._table = TableWidget(self)
        self._table.setBorderVisible(True)
        self._table.setBorderRadius(8)
        self._table.setRowCount(0)
        self._table.setColumnCount(7)
        self._table.setHorizontalHeaderLabels(
            ["ID", "From", "To", "Engine", "OCR Tags", "Query", "Result"]
        )
        self._table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        self._table.horizontalHeader().setStretchLastSection(True)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setAlternatingRowColors(True)
        self._table.itemSelectionChanged.connect(self._update_action_state)
        vl.addWidget(self._table, 1)

        review_actions = QHBoxLayout()
        self._btn_make_card = PushButton("Make Anki card…", self)
        self._btn_make_card.clicked.connect(self._review_selected)
        review_actions.addWidget(self._btn_make_card)
        review_actions.addStretch(1)
        vl.addLayout(review_actions)

        # Pagination footer bar
        self._pagination_bar = QFrame(self)
        self._pagination_bar.setObjectName("HistoryPaginationBar")
        pag_layout = QHBoxLayout(self._pagination_bar)
        pag_layout.setContentsMargins(14, 8, 14, 8)
        pag_layout.setSpacing(10)

        self._lbl_page_summary = CaptionLabel("Showing 0 of 0", self._pagination_bar)
        pag_layout.addWidget(self._lbl_page_summary)

        per_page_lbl = CaptionLabel("Per page:", self._pagination_bar)
        pag_layout.addWidget(per_page_lbl)

        self._cb_page_size = ComboBox(self._pagination_bar)
        for size_val in (15, 25, 50, 100):
            self._cb_page_size.addItem(str(size_val), userData=size_val)
        idx = self._cb_page_size.findData(self._page_size)
        if idx >= 0:
            self._cb_page_size.setCurrentIndex(idx)
        self._cb_page_size.currentIndexChanged.connect(self._on_page_size_changed)
        pag_layout.addWidget(self._cb_page_size)

        pag_layout.addStretch(1)

        self._btn_prev_page = TransparentToolButton(self._pagination_bar)
        self._btn_prev_page.setFixedSize(28, 28)
        self._btn_prev_page.setIconSize(QSize(16, 16))
        self._btn_prev_page.setToolTip("Previous page")
        self._btn_prev_page.clicked.connect(self._prev_page)
        pag_layout.addWidget(self._btn_prev_page)

        self._lbl_page_num = BodyLabel("Page 1 / 1", self._pagination_bar)
        pag_layout.addWidget(self._lbl_page_num)

        self._btn_next_page = TransparentToolButton(self._pagination_bar)
        self._btn_next_page.setFixedSize(28, 28)
        self._btn_next_page.setIconSize(QSize(16, 16))
        self._btn_next_page.setToolTip("Next page")
        self._btn_next_page.clicked.connect(self._next_page)
        pag_layout.addWidget(self._btn_next_page)

        vl.addWidget(self._pagination_bar)

    def _refresh_theme_styles(self) -> None:
        if isDarkTheme():
            card_bg = "rgba(255, 255, 255, 0.04)"
            border = "rgba(255, 255, 255, 0.08)"
            muted = "rgb(161, 161, 170)"
        else:
            card_bg = "rgba(255, 255, 255, 0.88)"
            border = "rgba(0, 0, 0, 0.08)"
            muted = "rgb(100, 100, 110)"

        self._pagination_bar.setStyleSheet(
            f"QFrame#HistoryPaginationBar {{ background-color: {card_bg}; border: 1px solid {border}; border-radius: 10px; }}"
        )
        self._lbl_page_summary.setStyleSheet(f"color: {muted};")
        self._btn_prev_page.setIcon(load_qta_icon("mdi6.chevron-left"))
        self._btn_next_page.setIcon(load_qta_icon("mdi6.chevron-right"))

    # ------------------------------------------------------------------

    def request_refresh(self) -> None:
        """Coalesce background captures until the page is visible."""
        if self.isVisible():
            self._load()
        else:
            self._refresh_pending = True

    def showEvent(self, event: QShowEvent | None) -> None:
        super().showEvent(event)
        if self._refresh_pending:
            self._load()

    def _load(self) -> None:
        """Reload history from disk and repopulate the current page."""
        self._refresh_pending = False
        self._all_entries = load_history()
        self._apply_filter(reset_page=False)

    def _populate(self, entries: list[HistoryEntry]) -> None:
        self._all_entries = list(entries)
        self._apply_filter(reset_page=True)

    def _apply_filter(self, *, reset_page: bool) -> None:
        text_lower = self._search.text().strip().lower()
        if not text_lower:
            self._filtered_entries = list(self._all_entries)
        else:
            self._filtered_entries = [
                entry
                for entry in self._all_entries
                if (
                    text_lower in ", ".join(entry.ocr_image_tags or []).lower()
                    or text_lower in entry.query.lower()
                    or text_lower in entry.result.lower()
                    or text_lower in entry.engine.lower()
                    or text_lower in entry.from_lang.lower()
                    or text_lower in entry.to_lang.lower()
                )
            ]
        if reset_page:
            self._current_page = 1
        self._render_current_page()

    def _render_current_page(self) -> None:
        total = len(self._filtered_entries)
        self._total_pages = max(1, math.ceil(total / self._page_size))
        self._current_page = max(1, min(self._current_page, self._total_pages))

        self._table.setRowCount(0)
        if total == 0:
            self._lbl_page_summary.setText("Showing 0 of 0")
            self._lbl_page_num.setText("Page 1 / 1")
            self._btn_prev_page.setEnabled(False)
            self._btn_next_page.setEnabled(False)
            self._update_action_state()
            return

        start_idx = (self._current_page - 1) * self._page_size
        end_idx = min(total, start_idx + self._page_size)
        page_entries = self._filtered_entries[start_idx:end_idx]

        self._lbl_page_summary.setText(f"Showing {start_idx + 1}-{end_idx} of {total}")
        self._lbl_page_num.setText(f"Page {self._current_page} / {self._total_pages}")
        self._btn_prev_page.setEnabled(self._current_page > 1)
        self._btn_next_page.setEnabled(self._current_page < self._total_pages)

        for entry in page_entries:
            row = self._table.rowCount()
            self._table.insertRow(row)
            for col, val in enumerate(
                [
                    str(entry.id),
                    entry.from_lang,
                    entry.to_lang,
                    entry.engine,
                    ", ".join(entry.ocr_image_tags or []),
                    entry.query,
                    entry.result,
                ]
            ):
                item = QTableWidgetItem(val)
                item.setData(Qt.ItemDataRole.UserRole, entry.id)
                if col == _COL_ID:
                    item.setData(Qt.ItemDataRole.UserRole + 1, entry)
                if col == _COL_OCR_TAGS:
                    item.setData(
                        Qt.ItemDataRole.UserRole + 1,
                        list(entry.ocr_image_paths or []),
                    )
                    item.setData(
                        Qt.ItemDataRole.UserRole + 2,
                        str(entry.ocr_run_id or ""),
                    )
                self._table.setItem(row, col, item)
        self._update_action_state()

    def _on_page_size_changed(self, _index: int) -> None:
        val = self._cb_page_size.currentData()
        if isinstance(val, int) and val > 0:
            self._page_size = val
            self._current_page = 1
            self._render_current_page()

    def _prev_page(self) -> None:
        if self._current_page > 1:
            self._current_page -= 1
            self._render_current_page()

    def _next_page(self) -> None:
        if self._current_page < self._total_pages:
            self._current_page += 1
            self._render_current_page()

    def _has_history_rows(self) -> bool:
        """Return True when history currently contains entries."""
        return bool(self._all_entries)

    def _selected_history_ids(self) -> set[int]:
        """Return ids for the currently selected table rows."""
        selected_rows = {idx.row() for idx in self._table.selectedIndexes()}
        ids: set[int] = set()
        for row in selected_rows:
            item = self._table.item(row, _COL_ID)
            if item:
                ids.add(int(item.text()))
        return ids

    def _selected_image_paths(self) -> list[str]:
        """Return OCR image paths associated with the selected rows."""
        selected_rows = {idx.row() for idx in self._table.selectedIndexes()}
        paths: list[str] = []
        for row in selected_rows:
            item = self._table.item(row, _COL_OCR_TAGS)
            if item is None:
                continue
            raw_paths = item.data(Qt.ItemDataRole.UserRole + 1)
            if isinstance(raw_paths, list):
                paths.extend(str(path) for path in raw_paths if str(path).strip())
        return paths

    def _selected_run_id(self) -> str:
        """Return the OCR run ID for the current selection, if any."""
        selected_rows = {idx.row() for idx in self._table.selectedIndexes()}
        for row in selected_rows:
            item = self._table.item(row, _COL_OCR_TAGS)
            if item is None:
                continue
            run_id = item.data(Qt.ItemDataRole.UserRole + 2)
            if isinstance(run_id, str) and run_id.strip():
                return run_id
        return ""

    @pyqtSlot()
    def _update_action_state(self) -> None:
        """Enable actions for the current table selection."""
        has_history = self._has_history_rows()
        has_selection = bool(self._selected_history_ids())
        has_images = bool(self._selected_image_paths())
        self._btn_clear.setEnabled(has_history)
        self._btn_delete.setEnabled(has_history and has_selection)
        self._btn_open_images.setEnabled(has_history and has_selection and has_images)
        entry = self._selected_entry()
        can_review = entry is not None and bool(entry.query.strip() or entry.result.strip())
        self._btn_make_card.setEnabled(can_review)

    def _selected_entry(self) -> HistoryEntry | None:
        selection = self._table.selectionModel()
        rows = selection.selectedRows(_COL_ID) if selection else []
        if len(rows) == 1:
            entry = rows[0].data(Qt.ItemDataRole.UserRole + 1)
            if isinstance(entry, HistoryEntry):
                return entry
        return None

    def _review_selected(self) -> None:
        main = self.controller.main_window
        if main is not None and (entry := self._selected_entry()):
            img_path = next(
                (p for p in (entry.ocr_image_paths or []) if p and Path(p).is_file()),
                "",
            )
            main.save_translation_for_review(
                self,
                entry.query,
                entry.result,
                as_card=True,
                languages=(entry.from_lang, entry.to_lang),
                sentence=entry.query,
                image_path=img_path,
            )

    @pyqtSlot(str)
    def _filter(self, _text: str) -> None:
        """Filter across all history entries and reset to page 1."""
        self._apply_filter(reset_page=True)

    @pyqtSlot()
    def _delete_selected(self) -> None:
        """Delete selected rows from history."""
        ids = self._selected_history_ids()
        if not ids:
            return
        box = MessageBox(
            "Delete Selected History",
            f"Delete {len(ids)} selected history entr{'y' if len(ids) == 1 else 'ies'}?",
            self.window(),
        )
        box.yesButton.setText("Delete")
        box.cancelButton.setText("Cancel")
        if not box.exec():
            return
        delete_history_by_ids(ids)
        self._load()

    @pyqtSlot()
    def _clear_all(self) -> None:
        """Clear all history after confirmation."""
        box = MessageBox(
            "Clear History",
            "Delete all translation history?",
            self.window(),
        )
        box.yesButton.setText("Delete")
        box.cancelButton.setText("Cancel")
        if box.exec():
            clear_history()
            self._load()

    @pyqtSlot()
    def _open_selected_images(self) -> None:
        """Route to the OCR Images page and focus the selected OCR artifacts."""
        run_id = self._selected_run_id()
        paths = self._selected_image_paths()
        if not run_id and not paths:
            return
        if self.controller.ocr_images_page is not None:
            if run_id:
                self.controller.ocr_images_page.show_run(run_id)
            else:
                self.controller.ocr_images_page.show_image_paths(paths)
        if self.controller.main_window is not None:
            self.controller.main_window._open_ocr_images()


HistoryWindow = HistoryPage
