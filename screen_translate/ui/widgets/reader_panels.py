"""Docked Reader tools and shared list visuals."""

from __future__ import annotations

from typing import Any

from PyQt6.QtCore import QModelIndex, QRect, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFontMetrics, QIcon, QPainter, QPaintEvent, QPixmap
from PyQt6.QtWidgets import QHBoxLayout, QListWidgetItem, QStyleOptionViewItem, QVBoxLayout, QWidget
from qfluentwidgets import (
    CaptionLabel,
    ComboBox,
    LineEdit,
    ListWidget,
    PushButton,
    SimpleCardWidget,
    StrongBodyLabel,
    SubtitleLabel,
    TransparentToolButton,
    isDarkTheme,
    themeColor,
)
from qfluentwidgets.components.widgets.list_view import ListItemDelegate

from screen_translate.core.reader import ReaderStore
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
