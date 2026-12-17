"""Docked Reader tools and shared list visuals."""

from __future__ import annotations

import csv
import random
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QModelIndex, QRect, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFontMetrics, QIcon, QPainter, QPaintEvent, QPixmap
from PyQt6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QListWidgetItem,
    QSizePolicy,
    QStackedWidget,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CaptionLabel,
    CheckBox,
    ComboBox,
    InfoBar,
    LineEdit,
    ListWidget,
    PrimaryPushButton,
    PushButton,
    SegmentedWidget,
    SimpleCardWidget,
    StrongBodyLabel,
    SubtitleLabel,
    TransparentToolButton,
    isDarkTheme,
    themeColor,
)
from qfluentwidgets.components.widgets.list_view import ListItemDelegate

from screen_translate.config.settings import SettingsManager
from screen_translate.core.anki import (
    Flashcard,
    is_card_due,
    load_collection_cards,
    load_local_decks,
    schedule_sm2_review,
    update_collection_card,
)
from screen_translate.core.reader import GlossaryEntry, ReaderStore
from screen_translate.ui.pages.reader_languages import language_name, reader_flag
from screen_translate.ui.widgets.icons import load_primary_qta_icon, load_qta_icon
from screen_translate.ui.widgets.study_card_widget import StudyCardWidget

WORD_COLORS = {"unknown": "#ee8357", "learning": "#579ff2", "mastered": "#40bb88"}


def dot_icon(color: str) -> QIcon:
    pixmap = QPixmap(32, 32)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(color))
    painter.drawEllipse(5, 5, 22, 22)
    painter.end()
    return QIcon(pixmap)


class _EntryDelegate(ListItemDelegate):
    """Paint only visible rows, with elided text and a trailing status badge."""

    def paint(self, painter: QPainter | None, option: QStyleOptionViewItem | None, index: QModelIndex) -> None:
        if not painter or not option:
            return
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = option.rect.adjusted(0, 2, 0, -2)
        selected = index.row() in self.selectedRows
        tint = themeColor() if selected else QColor("#888888")
        tint.setAlpha(40 if selected else 26 if index.row() == self.hoverRow else 12)
        painter.setBrush(tint)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(rect, 7, 7)
        if selected:
            painter.setBrush(themeColor())
            painter.drawRoundedRect(rect.left(), rect.center().y() - 9, 3, 18, 1.5, 1.5)
        title, detail, state = index.data(Qt.ItemDataRole.UserRole)
        fg = QColor("#fafafa" if isDarkTheme() else "#202020")
        area = rect.adjusted(12, 0, -10, 0)
        font = option.font
        font.setPixelSize(12)
        painter.setFont(font)
        if state:
            color = QColor(WORD_COLORS[state])
            badge = QRect(area.right() - 90, area.center().y() - 12, 90, 25)
            color.setAlpha(35)
            painter.setBrush(color)
            painter.drawRoundedRect(badge, 12, 12)
            color.setAlpha(255)
            painter.setBrush(color)
            painter.drawEllipse(badge.x() + 9, badge.y() + 9, 7, 7)
            painter.setPen(fg)
            painter.drawText(badge.adjusted(21, 0, 0, 0), Qt.AlignmentFlag.AlignVCenter, state.title())
            area.adjust(0, 0, -98, 0)
        if detail:
            muted = QColor(fg)
            muted.setAlpha(170)
            painter.setPen(muted)
            line = area.adjusted(0, 22, 0, 0)
            painter.drawText(line, Qt.AlignmentFlag.AlignVCenter,
                             QFontMetrics(font).elidedText(detail, Qt.TextElideMode.ElideRight, line.width()))
            area.adjust(0, 0, 0, -20)
        font.setPixelSize(14)
        font.setWeight(font.Weight.DemiBold)
        painter.setFont(font)
        painter.setPen(fg)
        painter.drawText(area, Qt.AlignmentFlag.AlignVCenter,
                         QFontMetrics(font).elidedText(title, Qt.TextElideMode.ElideRight, area.width()))
        painter.restore()


class EntryList(ListWidget):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.delegate = _EntryDelegate(self)
        self.setItemDelegate(self.delegate)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setStyleSheet("QListWidget { background: transparent; border: none; }")

    def add_entry(self, title: str, detail: str = "", state: str = "") -> None:
        row = QListWidgetItem(title)
        row.setData(Qt.ItemDataRole.UserRole, (title, detail, state))
        row.setSizeHint(QSize(1, 60 if detail else 46))
        row.setToolTip("\n".join(filter(None, (title, detail, state.title()))))
        row.setData(Qt.ItemDataRole.AccessibleTextRole, " ".join((title, detail, state)))
        self.addItem(row)


class ToolPanel(SimpleCardWidget):
    close_requested = pyqtSignal()

    def __init__(self, title: str, parent: QWidget) -> None:
        super().__init__(parent)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(14, 12, 14, 14)
        self.body.setSpacing(10)
        header = QHBoxLayout()
        header.addWidget(SubtitleLabel(title, self))
        header.addStretch()
        close = TransparentToolButton(load_qta_icon("mdi6.close"), self)
        close.setToolTip("Close sidebar")
        close.clicked.connect(self.close_requested)
        header.addWidget(close)
        self.body.addLayout(header)


class _WordDistribution(QWidget):
    counts = (0, 0, 0)

    def paintEvent(self, event: QPaintEvent | None) -> None:
        painter = QPainter(self)
        total = sum(self.counts)
        if not total:
            painter.fillRect(self.rect(), QColor(128, 128, 128, 45))
        left = 0
        for count, color in zip(self.counts, WORD_COLORS.values(), strict=True):
            width = round(self.width() * count / max(total, 1))
            painter.fillRect(left, 0, width, self.height(), QColor(color))
            left += width
        painter.end()


class VocabularyPanel(ToolPanel):
    changed = pyqtSignal()

    def __init__(self, store: ReaderStore, settings: Any, parent: QWidget) -> None:
        super().__init__("Vocabulary", parent)
        self.store = store
        self.settings = settings
        self.language = ComboBox(self)
        self.body.addWidget(self.language)
        self.summary = StrongBodyLabel(self)
        self.body.addWidget(self.summary)
        self.distribution = _WordDistribution(self)
        self.distribution.setFixedHeight(5)
        self.body.addWidget(self.distribution)
        self.filters = QHBoxLayout()
        self.buttons = {}
        self.active = ""
        for state, color in WORD_COLORS.items():
            button = PushButton(dot_icon(color), "0", self)
            button.setCheckable(True)
            button.setToolTip(f"Filter by {state}")
            button.clicked.connect(lambda checked, s=state: self._filter(s if checked else ""))
            self.buttons[state] = button
            self.filters.addWidget(button)
        self.body.addLayout(self.filters)
        self.search = LineEdit(self)
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("Search vocabulary")
        self.body.addWidget(self.search)
        self.words = EntryList(self)
        self.body.addWidget(self.words, 1)
        self.empty = CaptionLabel(self)
        self.empty.setWordWrap(True)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.body.addWidget(self.empty, 1)
        self.footer = QHBoxLayout()
        self.status = ComboBox(self)
        for state, color in WORD_COLORS.items():
            self.status.addItem(state.title(), icon=dot_icon(color), userData=state)
        self.status.currentIndexChanged.connect(self._change)
        self.footer.addWidget(self.status, 1)
        self.remove = TransparentToolButton(load_qta_icon("mdi6.trash-can-outline"), self)
        self.remove.setToolTip("Remove word from vocabulary")
        self.remove.clicked.connect(lambda: self._change(-1))
        self.footer.addWidget(self.remove)
        self.body.addLayout(self.footer)
        self.language.currentIndexChanged.connect(self.reload)
        self.search.textChanged.connect(self._list)
        self.words.currentRowChanged.connect(self._select)
        self.entries: dict[str, str] = {}

    def refresh(self, languages: list[str], preferred: str = "") -> None:
        current = preferred or self.language.currentData()
        self.language.blockSignals(True)
        self.language.clear()
        for code in dict.fromkeys(languages + self.store.vocabulary_languages()):
            self.language.addItem(language_name(code), icon=reader_flag(code, self.settings), userData=code)
        self.language.setCurrentIndex(max(0, self.language.findData(current)))
        self.language.blockSignals(False)
        self.reload()

    def reload(self) -> None:
        self.language.setIcon(self.language.itemIcon(self.language.currentIndex()))
        self.entries = self.store.vocabulary(self.language.currentData())
        counts = [*self.entries.values()]
        values = [counts.count(state) for state in WORD_COLORS]
        self.distribution.counts = (values[0], values[1], values[2])
        self.distribution.update()
        for (state, button), count in zip(self.buttons.items(), values, strict=True):
            button.setText(str(count))
            button.setToolTip(f"{state.title()} · {count}  —  Click to filter")
        self.summary.setText(f"{len(counts)} tracked  ·  {values[2]} mastered")
        self._list()

    def _filter(self, state: str) -> None:
        self.active = state
        for key, button in self.buttons.items():
            button.setChecked(key == state)
        self._list()

    def _list(self) -> None:
        old = self.words.currentItem()
        term = old.text() if old else ""
        self.words.clear()
        query = self.search.text().strip().casefold()
        selected = 0
        for word, state in self.entries.items():
            if (not self.active or state == self.active) and query in word.casefold():
                if term == word:
                    selected = self.words.count()
                self.words.add_entry(word, state=state)
        found = self.words.count() > 0
        self.words.setVisible(found)
        self.empty.setVisible(not found)
        self.empty.setText("No matching words" if self.entries else
                           "Select a word in the book, then right-click and choose Vocabulary to track it.")
        self.words.setCurrentRow(selected if found else -1)
        self._select()

    def _select(self) -> None:
        item = self.words.currentItem()
        self.status.setEnabled(bool(item))
        self.remove.setEnabled(bool(item))
        self.status.blockSignals(True)
        self.status.setCurrentIndex(self.status.findData(self.entries.get(item.text())) if item else -1)
        self.status.setIcon(self.status.itemIcon(self.status.currentIndex()) if item else QIcon())
        self.status.blockSignals(False)

    def _change(self, index: int) -> None:
        if item := self.words.currentItem():
            self.store.track_word(self.language.currentData(), item.text(), self.status.currentData() if index >= 0 else "")
            self.reload()
            self.changed.emit()


class GlossaryPanel(ToolPanel):
    def __init__(self, book_id: str, store: ReaderStore, parent: QWidget) -> None:
        super().__init__("Glossary", parent)
        self.book_id = book_id
        self.store = store
        self.entries: list[GlossaryEntry] = []
        hint = CaptionLabel("Keep names and recurring terms consistent when translating this book.", self)
        hint.setWordWrap(True)
        self.body.addWidget(hint)
        header = QHBoxLayout()
        self.search = LineEdit(self)
        self.search.setPlaceholderText("Find a term")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.reload)
        header.addWidget(self.search, 1)
        for icon, label, callback in (
            ("mdi6.import", "Import CSV or TSV", self._import_csv),
            ("mdi6.export-variant", "Export CSV", self._export_csv),
        ):
            button = TransparentToolButton(load_qta_icon(icon), self)
            button.setToolTip(label)
            button.clicked.connect(lambda _checked=False, action=callback: self._transfer(action))
            header.addWidget(button)
        self.body.addLayout(header)
        self.terms = EntryList(self)
        self.body.addWidget(self.terms, 1)
        self.empty = CaptionLabel("No terms yet. Add a term below.", self)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.body.addWidget(self.empty, 1)
        self.terms.currentRowChanged.connect(self._select)
        heading = QHBoxLayout()
        self.heading = StrongBodyLabel("New term", self)
        heading.addWidget(self.heading, 1)
        new = TransparentToolButton(load_qta_icon("mdi6.plus"), self)
        new.setToolTip("New term")
        new.clicked.connect(self.reset)
        heading.addWidget(new)
        self.remove = TransparentToolButton(load_qta_icon("mdi6.trash-can-outline"), self)
        self.remove.setToolTip("Delete selected term")
        self.remove.clicked.connect(self._delete)
        heading.addWidget(self.remove)
        self.body.addLayout(heading)
        self.source_edit = LineEdit(self)
        self.source_edit.setPlaceholderText("Source term")
        self.target_edit = LineEdit(self)
        self.target_edit.setPlaceholderText("Preferred translation")
        self.body.addWidget(self.source_edit)
        self.body.addWidget(self.target_edit)
        footer = QHBoxLayout()
        self.case_chk = CheckBox("Case-sensitive", self)
        footer.addWidget(self.case_chk)
        self.save = PrimaryPushButton("Add term", self)
        self.save.clicked.connect(self._save)
        self.source_edit.textChanged.connect(self._validate)
        self.target_edit.textChanged.connect(self._validate)
        footer.addWidget(self.save)
        self.body.addLayout(footer)
        self.reload()

    def _validate(self) -> None:
        self.save.setEnabled(bool(self.source_edit.text().strip() and self.target_edit.text().strip()))

    def reset(self) -> None:
        self.terms.setCurrentRow(-1)
        self._select(-1)
        self.source_edit.setFocus()

    def reload(self) -> None:
        query = self.search.text().strip().casefold()
        self.terms.clear()
        self.entries = [
            entry for entry in self.store.list_glossary(self.book_id)
            if query in entry.source_term.casefold() or query in entry.target_term.casefold()
        ]
        for entry in self.entries:
            self.terms.add_entry(entry.source_term, entry.target_term + ("  ·  Aa" if entry.case_sensitive else ""))
        self.terms.setVisible(bool(self.entries))
        self.empty.setVisible(not self.entries)
        self.empty.setText("No matching terms" if query else "No terms yet. Add a term below.")
        self._select(-1)

    def _select(self, row: int) -> None:
        entry = self.entries[row] if 0 <= row < len(self.entries) else None
        self.heading.setText("Edit term" if entry else "New term")
        self.source_edit.setText(entry.source_term if entry else "")
        self.source_edit.setReadOnly(bool(entry))
        self.target_edit.setText(entry.target_term if entry else "")
        self.case_chk.setChecked(bool(entry and entry.case_sensitive))
        self.remove.setEnabled(bool(entry))
        self.save.setText("Save" if entry else "Add term")
        self._validate()

    def _save(self) -> None:
        self.store.upsert_glossary_entry(GlossaryEntry.create(
            self.book_id, self.source_edit.text(), self.target_edit.text(), case_sensitive=self.case_chk.isChecked(),
        ))
        self.reload()

    def _delete(self) -> None:
        row = self.terms.currentRow()
        if row >= 0:
            self.store.delete_glossary_entry(self.entries[row].id)
            self.reload()

    def _transfer(self, action: Any) -> None:
        try:
            action()
        except (OSError, UnicodeError, csv.Error):
            self.reload()
            InfoBar.warning("Glossary", "Check the file permissions and CSV encoding.", parent=self.window())

    def _import_csv(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(self, "Import Glossary CSV", "", "CSV/TSV (*.csv *.tsv *.txt)")
        if not filename:
            return
        path = Path(filename)
        delim = "\t" if path.suffix.lower() == ".tsv" else ","
        with path.open(encoding="utf-8-sig", newline="") as handle:
            for row in csv.reader(handle, delimiter=delim):
                if len(row) >= 2 and row[0].strip() and row[1].strip():
                    if row[0].strip().casefold() == "source" and row[1].strip().casefold() in {"target", "translation"}:
                        continue
                    self.store.upsert_glossary_entry(
                        GlossaryEntry.create(self.book_id, row[0].strip(), row[1].strip(),
                            case_sensitive=len(row) >= 3 and row[2].strip().lower() in {"1", "yes", "true"},)
                    )
        self.reload()

    def _export_csv(self) -> None:
        filename, _ = QFileDialog.getSaveFileName(self, "Export Glossary CSV", "glossary.csv", "CSV (*.csv)")
        if not filename:
            return
        with Path(filename).open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["source", "target", "case_sensitive"])
            for entry in self.store.list_glossary(self.book_id):
                writer.writerow([entry.source_term, entry.target_term, "1" if entry.case_sensitive else "0"])


class AnkiPanel(ToolPanel):
    create_requested = pyqtSignal()
    jump_requested = pyqtSignal(int)
    open_anki_page_requested = pyqtSignal()
    expand_card_window_requested = pyqtSignal(str, object, str)  # title, cards, selected_id
    collection_changed = pyqtSignal()
    PAGE_SIZE = 80

    def __init__(
        self, book_id: str, store: ReaderStore, settings: SettingsManager, is_epub: bool, parent: QWidget,
    ) -> None:
        super().__init__("Anki cards", parent)
        self.settings = settings
        self.store = store
        self.book_id = book_id
        self.unit_name = "Chapter" if is_epub else "Page"
        self.cards: list[Flashcard] = []
        self.matches: list[Flashcard] = []
        self.study_cards: list[Flashcard] = []
        self.links: dict[str, int | None] = {}
        self.page = 0
        self.collection = False
        self.study_mode = False
        self.due_only = False
        self._active_card_id: str = ""
        self._study_order: list[str] = []

        self.tabs = SegmentedWidget(self)
        self.tabs.addItem("book", "This book", lambda: self.browse(False))
        self.tabs.addItem("all", "Collection", lambda: self.browse(True))
        self.tabs.setCurrentItem("book")
        self.body.addWidget(self.tabs)

        self.search = LineEdit(self)
        self.search.setPlaceholderText("Search cards, examples and tags")
        self.search.setClearButtonEnabled(True)
        self.body.addWidget(self.search)

        self.deck = ComboBox(self)
        self.deck.setVisible(False)
        self.body.addWidget(self.deck)

        mode_row = QHBoxLayout()
        mode_row.setContentsMargins(0, 0, 0, 0)
        mode_row.setSpacing(4)
        self.mode_tabs = SegmentedWidget(self)
        self.mode_tabs.addItem("browse", "Browse", lambda: self.set_study_mode(False))
        self.mode_tabs.addItem("study", "Study", lambda: self.set_study_mode(True))
        self.mode_tabs.setCurrentItem("browse")
        self.mode_tabs.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.mode_tabs.setMinimumWidth(120)
        mode_row.addWidget(self.mode_tabs, 1)

        self.open_anki_btn = TransparentToolButton(load_qta_icon("mdi6.open-in-new"), self)
        self.open_anki_btn.setFixedSize(28, 28)
        self.open_anki_btn.setToolTip("Open full Anki page")
        self.open_anki_btn.setAccessibleName("Open Anki page")
        self.open_anki_btn.clicked.connect(self.open_anki_page_requested.emit)
        mode_row.addWidget(self.open_anki_btn)
        self.body.addLayout(mode_row)

        self.mode_stack = QStackedWidget(self)

        # Mode 0: Compact Browser
        browse_page = QWidget(self.mode_stack)
        b_lay = QVBoxLayout(browse_page)
        b_lay.setContentsMargins(0, 0, 0, 0)
        b_lay.setSpacing(6)

        controls = QHBoxLayout()
        self.count = CaptionLabel(browse_page)
        controls.addWidget(self.count, 1)
        self.prev = TransparentToolButton(load_qta_icon("mdi6.chevron-left"), browse_page)
        self.next = TransparentToolButton(load_qta_icon("mdi6.chevron-right"), browse_page)
        self.prev.clicked.connect(lambda: self._page(self.page - 1))
        self.next.clicked.connect(lambda: self._page(self.page + 1))
        controls.addWidget(self.prev)
        controls.addWidget(self.next)
        b_lay.addLayout(controls)

        self.rows = EntryList(browse_page)
        b_lay.addWidget(self.rows, 1)

        self.empty = CaptionLabel(browse_page)
        self.empty.setWordWrap(True)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        b_lay.addWidget(self.empty, 1)

        actions = QHBoxLayout()
        actions.setSpacing(4)
        self.jump = PushButton(browse_page)
        self.jump.clicked.connect(self._jump)
        actions.addWidget(self.jump)
        self.link = PushButton("Link to book", browse_page)
        self.link.clicked.connect(self._toggle_link)
        actions.addWidget(self.link, 1)
        self.edit_btn = TransparentToolButton(load_qta_icon("mdi6.pencil-outline"), browse_page)
        self.edit_btn.setToolTip("Edit selected card…")
        self.edit_btn.setAccessibleName("Edit card")
        self.edit_btn.clicked.connect(self._edit_current_browse_card)
        actions.addWidget(self.edit_btn)
        self.study_btn = TransparentToolButton(load_qta_icon("mdi6.play-outline"), browse_page)
        self.study_btn.setToolTip("Study selected card")
        self.study_btn.setAccessibleName("Study card")
        self.study_btn.clicked.connect(lambda: self.set_study_mode(True))
        actions.addWidget(self.study_btn)
        b_lay.addLayout(actions)
        self.mode_stack.addWidget(browse_page)

        # Mode 1: Full Study Surface
        study_page = QWidget(self.mode_stack)
        s_lay = QVBoxLayout(study_page)
        s_lay.setContentsMargins(0, 0, 0, 0)
        s_lay.setSpacing(6)
        self.study_card = StudyCardWidget(study_page)
        self.study_card.prev_requested.connect(lambda: self._step_study(-1))
        self.study_card.next_requested.connect(lambda: self._step_study(1))
        self.study_card.rating_submitted.connect(self._on_study_rated)
        self.study_card.shuffle_requested.connect(self._shuffle_study)
        self.study_card.due_filter_toggled.connect(self._set_due_only)
        self.study_card.edit_requested.connect(self._edit_card)
        self.study_card.toggle_link_requested.connect(self._toggle_link_for)
        self.study_card.source_jump_requested.connect(self.jump_requested.emit)
        self.study_card.open_anki_page_requested.connect(self.open_anki_page_requested.emit)
        self.study_card.expand_window_requested.connect(self._expand_card_window)
        s_lay.addWidget(self.study_card, 1)
        self.mode_stack.addWidget(study_page)

        self.body.addWidget(self.mode_stack, 1)

        self.create_btn = PrimaryPushButton(
            load_primary_qta_icon("mdi6.cards-outline"),
            "Make card from selection…",
            self,
        )
        self.create_btn.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.create_btn.setMinimumWidth(140)
        self.create_btn.clicked.connect(self.create_requested)
        self.body.addWidget(self.create_btn)

        self.search.textChanged.connect(self._filter)
        self.deck.currentIndexChanged.connect(self._filter)
        self.rows.currentRowChanged.connect(self._preview)
        self.rows.itemDoubleClicked.connect(lambda _item: self.set_study_mode(True))

    def set_study_mode(self, study: bool) -> None:
        cur = self._current()
        if cur is not None:
            self._active_card_id = cur.id
        self.study_mode = bool(study)
        self.mode_tabs.blockSignals(True)
        self.mode_tabs.setCurrentItem("study" if self.study_mode else "browse")
        self.mode_tabs.blockSignals(False)
        self.mode_stack.setCurrentIndex(1 if self.study_mode else 0)
        if self.study_mode:
            self._rebuild_study_queue(focus_id=self._active_card_id)
        else:
            self._select_browse_card_id(self._active_card_id)

    def refresh(self, focus_id: str = "") -> None:
        cur = self._current()
        target_id = focus_id or (cur.id if cur is not None else self._active_card_id)
        self.cards = load_collection_cards(self.settings)
        self.links = self.store.book_cards(self.book_id)

        deck = self.deck.currentData()
        self.deck.blockSignals(True)
        self.deck.clear()
        self.deck.addItem("All decks", userData="")
        for name in sorted({c.deck for c in self.cards}, key=str.casefold):
            self.deck.addItem(name, userData=name)
        idx = self.deck.findData(deck)
        self.deck.setCurrentIndex(max(0, idx))
        self.deck.blockSignals(False)

        self._filter(focus_id=target_id)

    def browse(self, collection: bool, query: str = "") -> None:
        self.collection = bool(collection)
        self.tabs.blockSignals(True)
        self.tabs.setCurrentItem("all" if self.collection else "book")
        self.tabs.blockSignals(False)

        self.deck.blockSignals(True)
        self.deck.setVisible(self.collection)
        self.deck.setCurrentIndex(0)
        self.deck.blockSignals(False)

        self.search.blockSignals(True)
        self.search.setText(query)
        self.search.blockSignals(False)

        self.refresh(focus_id=self._active_card_id)

    def _filter(self, _unused: object = None, *, focus_id: str = "") -> None:
        query = self.search.text().strip().casefold()
        deck = self.deck.currentData() if self.collection else ""
        self.matches = [
            c for c in self.cards
            if (self.collection or c.id in self.links)
            and (not deck or c.deck == deck)
            and (not query or query in " ".join((c.front, c.back, c.sentence, c.deck, *c.tags)).casefold())
        ]
        target = focus_id or self._active_card_id
        self._page(0)
        if target:
            self._select_browse_card_id(target)
        self._rebuild_study_queue(focus_id=target)

    def _select_browse_card_id(self, card_id: str) -> None:
        if not card_id:
            return
        for i, card in enumerate(self.matches):
            if card.id == card_id:
                self._page(i // self.PAGE_SIZE)
                self.rows.setCurrentRow(i % self.PAGE_SIZE)
                return

    def _page(self, number: int) -> None:
        self.page = max(0, number)
        self.rows.clear()
        start = self.page * self.PAGE_SIZE
        total = len(self.matches)
        for card in self.matches[start:start + self.PAGE_SIZE]:
            detail = " ".join(card.back.split())
            if self.collection and card.id in self.links:
                detail = "Linked  ·  " + detail
            self.rows.add_entry(" ".join(card.front.split()), detail)
        self.prev.setVisible(total > self.PAGE_SIZE)
        self.next.setVisible(total > self.PAGE_SIZE)
        self.prev.setEnabled(self.page > 0)
        self.next.setEnabled(start + self.PAGE_SIZE < total)
        self.count.setText(
            f"{start + 1}-{start + self.rows.count()} of {total}"
            if total > self.PAGE_SIZE
            else f"{total} {'card' if total == 1 else 'cards'}  ·  "
            + ("Local collection" if self.collection else "Linked to this book")
        )
        self.empty.setVisible(not total)
        self.empty.setText(
            "Select text in the reader to make a card, or link an existing card from Collection."
            if not self.collection and not self.links
            else "No matching cards"
        )
        for widget in (self.rows, self.link, self.edit_btn, self.study_btn):
            widget.setVisible(bool(total))
        self.rows.setCurrentRow(0 if total else -1)
        self._preview()

    def _current(self) -> Flashcard | None:
        if self.study_mode:
            if self._active_card_id:
                for c in self.study_cards:
                    if c.id == self._active_card_id:
                        return c
            return self.study_cards[0] if self.study_cards else None
        row = self.rows.currentRow()
        index = self.page * self.PAGE_SIZE + row
        return self.matches[index] if row >= 0 and index < len(self.matches) else None

    def _preview(self) -> None:
        row = self.rows.currentRow()
        index = self.page * self.PAGE_SIZE + row
        card = self.matches[index] if row >= 0 and index < len(self.matches) else None
        if card is not None and not self.study_mode:
            self._active_card_id = card.id
        unit = self.links.get(card.id) if card else None
        self.jump.setVisible(unit is not None)
        if unit is not None:
            self.jump.setText(f"{self.unit_name} {unit + 1}")
        if not card:
            return
        linked = card.id in self.links
        self.link.setText("Unlink" if linked else "Link")
        self.link.setToolTip("Keep the card in Collection" if linked else "Show in This book without copying the card")

    def _rebuild_study_queue(self, *, focus_id: str = "", reset_answer: bool = True) -> None:
        pool = [c for c in self.matches if is_card_due(c)] if self.due_only else list(self.matches)
        if self._study_order:
            order_idx = {cid: pos for pos, cid in enumerate(self._study_order)}
            pool.sort(key=lambda c: order_idx.get(c.id, len(order_idx)))
        self.study_cards = pool

        if not self.study_cards:
            self.study_card.set_card(None, index=0, total=0, unit_label=self.unit_name)
            return

        target = focus_id or self._active_card_id
        idx = next((i for i, c in enumerate(self.study_cards) if c.id == target), 0)
        card = self.study_cards[idx]
        self._active_card_id = card.id
        self.study_card.set_card(
            card,
            index=idx,
            total=len(self.study_cards),
            linked=card.id in self.links,
            source_unit=self.links.get(card.id),
            unit_label=self.unit_name,
            reset_answer=reset_answer,
        )

    def _step_study(self, delta: int) -> None:
        if not self.study_cards:
            return
        cur_idx = next((i for i, c in enumerate(self.study_cards) if c.id == self._active_card_id), 0)
        new_idx = (cur_idx + delta) % len(self.study_cards)
        card = self.study_cards[new_idx]
        self._active_card_id = card.id
        self.study_card.set_card(
            card,
            index=new_idx,
            total=len(self.study_cards),
            linked=card.id in self.links,
            source_unit=self.links.get(card.id),
            unit_label=self.unit_name,
            reset_answer=True,
        )

    def _shuffle_study(self) -> None:
        if len(self.study_cards) < 2:
            return
        ids = [c.id for c in self.study_cards]
        random.shuffle(ids)
        self._study_order = ids
        self._rebuild_study_queue(focus_id=ids[0], reset_answer=True)

    def _set_due_only(self, enabled: bool) -> None:
        self.due_only = bool(enabled)
        self._rebuild_study_queue(focus_id=self._active_card_id, reset_answer=True)

    def _on_study_rated(self, rating: str) -> None:
        card = self._current()
        if card is None:
            return
        cur_idx = next((i for i, c in enumerate(self.study_cards) if c.id == card.id), 0)
        next_candidate = ""
        if len(self.study_cards) > 1:
            next_candidate = self.study_cards[(cur_idx + 1) % len(self.study_cards)].id

        # Never recreate a card if deleted externally before rating.
        latest = load_collection_cards(self.settings)
        fresh = next((c for c in latest if c.id == card.id), None)
        if fresh is None:
            InfoBar.info("Card removed", "That card was deleted from the collection.", duration=3000, parent=self)
            self._active_card_id = next_candidate
            self.refresh(focus_id=next_candidate)
            return

        updated = schedule_sm2_review(fresh, rating)
        if not update_collection_card(self.settings, updated):
            self._active_card_id = next_candidate
            self.refresh(focus_id=next_candidate)
            return
        self._active_card_id = next_candidate or updated.id
        self.refresh(focus_id=self._active_card_id)
        self.collection_changed.emit()

    def _edit_current_browse_card(self) -> None:
        if card := self._current():
            self._edit_card(card)

    def _edit_card(self, card: Flashcard) -> None:
        latest = load_collection_cards(self.settings)
        fresh = next((c for c in latest if c.id == card.id), None)
        if fresh is None:
            InfoBar.info("Card removed", "That card was deleted from the collection.", duration=3000, parent=self)
            self.refresh()
            return
        from screen_translate.ui.pages.anki_page import edit_flashcard

        edited = edit_flashcard(self, fresh, decks=load_local_decks(self.settings))
        if edited is None:
            return
        # Re-check existence after modal edit so an external delete cannot be overwritten.
        current_cards = load_collection_cards(self.settings)
        if not any(c.id == fresh.id for c in current_cards):
            InfoBar.info("Card removed", "That card was deleted while editing.", duration=3000, parent=self)
            self.refresh()
            return
        if update_collection_card(self.settings, edited):
            self._active_card_id = edited.id
            self.refresh(focus_id=edited.id)
            self.collection_changed.emit()

    def _toggle_link(self) -> None:
        if card := self._current():
            self._toggle_link_for(card)

    def _toggle_link_for(self, card: Flashcard) -> None:
        cur_idx = next((i for i, c in enumerate(self.study_cards) if c.id == card.id), 0)
        fallback = (
            self.study_cards[(cur_idx + 1) % len(self.study_cards)].id
            if len(self.study_cards) > 1
            else ""
        )
        if card.id in self.links:
            self.store.unlink_card(self.book_id, card.id)
            next_id = fallback if not self.collection else card.id
        else:
            self.store.link_card(self.book_id, card.id)
            next_id = card.id
        self._active_card_id = next_id
        self.refresh(focus_id=next_id)

    def _jump(self) -> None:
        card = self._current()
        if card and (unit := self.links.get(card.id)) is not None:
            self.jump_requested.emit(unit)

    def _expand_card_window(self) -> None:
        cards = self.study_cards if self.study_cards else self.matches
        if not cards:
            return
        title = "Collection Study" if self.collection else f"This Book ({self.unit_name} Study)"
        self.expand_card_window_requested.emit(title, list(cards), self._active_card_id)
