"""Docked Reader tools and shared list visuals."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QModelIndex, QRect, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFontMetrics, QIcon, QPainter, QPaintEvent, QPixmap
from PyQt6.QtWidgets import QFileDialog, QHBoxLayout, QListWidgetItem, QStyleOptionViewItem, QVBoxLayout, QWidget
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
    TextEdit,
    TransparentToolButton,
    isDarkTheme,
    themeColor,
)
from qfluentwidgets.components.widgets.list_view import ListItemDelegate

from screen_translate.config.settings import SettingsManager
from screen_translate.core.anki import Flashcard, load_collection_cards
from screen_translate.core.reader import GlossaryEntry, ReaderStore
from screen_translate.ui.pages.reader_languages import language_name, reader_flag
from screen_translate.ui.widgets.icons import load_qta_icon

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
        self.links: dict[str, int | None] = {}
        self.page = 0
        self.collection = False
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
        controls = QHBoxLayout()
        self.count = CaptionLabel(self)
        controls.addWidget(self.count, 1)
        self.prev = TransparentToolButton(load_qta_icon("mdi6.chevron-left"), self)
        self.next = TransparentToolButton(load_qta_icon("mdi6.chevron-right"), self)
        self.prev.clicked.connect(lambda: self._page(self.page - 1))
        self.next.clicked.connect(lambda: self._page(self.page + 1))
        controls.addWidget(self.prev)
        controls.addWidget(self.next)
        self.body.addLayout(controls)
        self.rows = EntryList(self)
        self.body.addWidget(self.rows, 1)
        self.empty = CaptionLabel(self)
        self.empty.setWordWrap(True)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.body.addWidget(self.empty, 1)
        self.preview = TextEdit(self)
        self.preview.setReadOnly(True)
        self.preview.setMinimumHeight(70)
        self.preview.setMaximumHeight(126)
        self.preview.setPlaceholderText("Select a card to preview it")
        self.body.addWidget(self.preview)
        actions = QHBoxLayout()
        self.jump = PushButton(self)
        self.jump.clicked.connect(self._jump)
        actions.addWidget(self.jump)
        self.link = PushButton("Link to book", self)
        self.link.clicked.connect(self._toggle_link)
        actions.addWidget(self.link, 1)
        self.body.addLayout(actions)
        self.create_btn = PrimaryPushButton("Make card from selection…", self)
        self.create_btn.clicked.connect(self.create_requested)
        self.body.addWidget(self.create_btn)
        self.search.textChanged.connect(self._filter)
        self.deck.currentIndexChanged.connect(self._filter)
        self.rows.currentRowChanged.connect(self._preview)

    def refresh(self, focus_id: str = "") -> None:
        old = self._current()
        self.cards = load_collection_cards(self.settings)
        self.links = self.store.book_cards(self.book_id)
        deck = self.deck.currentData()
        self.deck.blockSignals(True)
        self.deck.clear()
        self.deck.addItem("All decks", userData="")
        for name in sorted({c.deck for c in self.cards}, key=str.casefold):
            self.deck.addItem(name, userData=name)
        self.deck.setCurrentIndex(max(0, self.deck.findData(deck)))
        self.deck.blockSignals(False)
        self._filter()
        target = focus_id or (old.id if old else "")
        for i, card in enumerate(self.matches):
            if card.id == target:
                self._page(i // self.PAGE_SIZE)
                self.rows.setCurrentRow(i % self.PAGE_SIZE)
                break

    def browse(self, collection: bool, query: str = "") -> None:
        self.collection = collection
        self.tabs.setCurrentItem("all" if collection else "book")
        self.deck.setVisible(collection)
        self.deck.setCurrentIndex(0)
        self.search.setText(query)
        self._filter()

    def _filter(self) -> None:
        query = self.search.text().strip().casefold()
        deck = self.deck.currentData() if self.collection else ""
        self.matches = [
            c for c in self.cards if (self.collection or c.id in self.links) and (not deck or c.deck == deck)
            and (not query or query in " ".join((c.front, c.back, c.sentence, *c.tags)).casefold())
        ]
        self._page(0)

    def _page(self, number: int) -> None:
        self.page = number
        self.rows.clear()
        start = number * self.PAGE_SIZE
        total = len(self.matches)
        for card in self.matches[start:start + self.PAGE_SIZE]:
            detail = " ".join(card.back.split())
            if self.collection and card.id in self.links:
                detail = "Linked  ·  " + detail
            self.rows.add_entry(" ".join(card.front.split()), detail)
        self.prev.setVisible(total > self.PAGE_SIZE)
        self.next.setVisible(total > self.PAGE_SIZE)
        self.prev.setEnabled(number > 0)
        self.next.setEnabled(start + self.PAGE_SIZE < total)
        self.count.setText(f"{start + 1}-{start + self.rows.count()} of {total}" if total > self.PAGE_SIZE else
                           f"{total} {'card' if total == 1 else 'cards'}  ·  " +
                           ("Local collection" if self.collection else "Linked to this book"))
        self.empty.setVisible(not total)
        self.empty.setText("Select text in the reader to make a card, or link an existing card from Collection."
                           if not self.collection and not self.links else "No matching cards")
        for widget in (self.rows, self.link, self.preview):
            widget.setVisible(bool(total))
        self.rows.setCurrentRow(0 if total else -1)
        self._preview()

    def _current(self) -> Flashcard | None:
        row = self.rows.currentRow()
        index = self.page * self.PAGE_SIZE + row
        return self.matches[index] if row >= 0 and index < len(self.matches) else None

    def _preview(self) -> None:
        card = self._current()
        unit = self.links.get(card.id) if card else None
        self.jump.setVisible(unit is not None)
        if unit is not None:
            self.jump.setText(f"{self.unit_name} {unit + 1}")
        if not card:
            self.preview.clear()
            return
        self.preview.setPlainText("\n".join(filter(None, (
            f"{card.deck}  ·  {card.study_status.title()}", card.front, card.back, card.sentence,
            "  ".join(f"#{tag}" for tag in card.tags),
        ))))
        linked = card.id in self.links
        self.link.setText("Unlink from book" if linked else "Link to book")
        self.link.setToolTip("Keep the card in Collection" if linked else "Show in This book without copying the card")

    def _toggle_link(self) -> None:
        if card := self._current():
            if card.id in self.links:
                self.store.unlink_card(self.book_id, card.id)
            else:
                self.store.link_card(self.book_id, card.id)
            self.refresh()

    def _jump(self) -> None:
        card = self._current()
        if card and (unit := self.links.get(card.id)) is not None:
            self.jump_requested.emit(unit)
