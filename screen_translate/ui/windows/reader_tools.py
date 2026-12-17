"""Secondary tools for the document reader."""
from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING

from PyQt6.QtCore import QLocale, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QTextCursor
from PyQt6.QtWidgets import QDialog, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import CaptionLabel, ComboBox, PrimaryPushButton, PushButton, SubtitleLabel, TextEdit

from screen_translate.core.reader import ReaderStore, TranslatedUnit
from screen_translate.ui.theme.style_sheet import StyleSheet
from screen_translate.ui.theme.utils import load_icon

if TYPE_CHECKING:
    from PyQt6.QtTextToSpeech import QTextToSpeech

    from .reader_window import _ReaderTextPane


class ReaderToolDialog(QDialog):
    def __init__(self, title: str, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setWindowIcon(load_icon())
        StyleSheet.AUXILIARY_WINDOW.apply(self)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(22, 20, 22, 20)
        self.body.setSpacing(12)
        self.body.addWidget(SubtitleLabel(title, self))
        self.actions = QHBoxLayout()
        self.actions.addStretch()
        close = PushButton("Close", self)
        close.clicked.connect(self.reject)
        self.actions.addWidget(close)


class RevisionDialog(ReaderToolDialog):
    def __init__(self, current: TranslatedUnit, versions: list[TranslatedUnit], parent: QWidget) -> None:
        super().__init__("Translation history", parent)
        self.resize(860, 520)
        self.version = ComboBox(self)
        for i, unit in enumerate(versions, 1):
            self.version.addItem(f"{i}  ·  {unit.updated_at}  ·  {unit.engine}")
        self.body.addWidget(self.version)
        columns = QHBoxLayout()
        self.body.addLayout(columns, 1)
        for title in ("Earlier version", "Current translation"):
            column = QVBoxLayout()
            columns.addLayout(column)
            column.addWidget(CaptionLabel(title, self))
            editor = TextEdit(self)
            editor.setReadOnly(True)
            column.addWidget(editor)
            if title == "Earlier version":
                self.preview = editor
            else:
                editor.setPlainText("\n\n".join(b.text for b in current.translated_blocks))

        def compare(index: int) -> None:
            self.preview.setPlainText("\n\n".join(b.text for b in versions[index].translated_blocks))

        compare(0)
        self.version.currentIndexChanged.connect(compare)
        self.body.addWidget(CaptionLabel("Restoring saves the current version in history.", self))
        restore = PrimaryPushButton("Restore version", self)
        restore.clicked.connect(self.accept)
        self.actions.addWidget(restore)
        self.body.addLayout(self.actions)


class VocabularyDialog(ReaderToolDialog):
    def __init__(self, store: ReaderStore, languages: list[str], parent: QWidget) -> None:
        from qfluentwidgets import LineEdit, ListWidget

        from screen_translate.ui.pages.reader_languages import language_name

        super().__init__("Vocabulary", parent)
        self.resize(530, 480)
        guide = CaptionLabel("Right-click a word in a book to track it. Its underline follows you across books "
                             "in the same language. Select a word below to change its status.", self)
        guide.setWordWrap(True)
        self.body.addWidget(guide)
        language = ComboBox(self)
        for code in languages:
            language.addItem(language_name(code), userData=code)
        self.body.addWidget(language)
        self.body.addWidget(CaptionLabel("Underlines   ·   Orange  Unknown     Blue  Learning     Green  Mastered", self))
        search = LineEdit(self)
        search.setPlaceholderText("Filter by word or status")
        self.body.addWidget(search)
        count = CaptionLabel(self)
        self.body.addWidget(count)
        words = ListWidget(self)
        self.body.addWidget(words, 1)
        terms: list[str] = []

        def refresh() -> None:
            terms.clear()
            words.clear()
            for term, state in store.vocabulary(language.currentData()).items():
                label = f"{term}    ·    {state.title()}"
                if search.text().lower() in label.lower():
                    terms.append(term)
                    words.addItem(label)
            count.setText(f"{len(terms)} matching words" if terms else "No words found for this language and filter.")

        def change(state: str) -> None:
            if words.currentRow() >= 0:
                store.track_word(language.currentData(), terms[words.currentRow()], state)
                refresh()

        row = QHBoxLayout()
        for label in ("Unknown", "Learning", "Mastered", "Remove"):
            button = PushButton(label, self)
            state = "" if label == "Remove" else label.lower()
            button.clicked.connect(lambda _c=False, s=state: change(s))
            row.addWidget(button)
        self.body.addLayout(row)
        self.body.addLayout(self.actions)
        search.textChanged.connect(refresh)
        language.currentIndexChanged.connect(refresh)
        refresh()


class ReadingStats(QWidget):
    """Compact seven-day chart for the Reader sidebar."""

    def __init__(self, parent: QWidget) -> None:
        from qfluentwidgets import ProgressBar

        super().__init__(parent)
        body = QVBoxLayout(self)
        body.setContentsMargins(4, 0, 4, 0)
        body.setSpacing(4)
        self.summary = CaptionLabel(self)
        self.progress = ProgressBar(self)
        body.addWidget(self.summary)
        body.addWidget(self.progress)
        self.week = CaptionLabel(self)
        body.addWidget(self.week)
        bars = QHBoxLayout()
        bars.setSpacing(4)
        self.days: list[tuple[QWidget, CaptionLabel]] = []
        for _ in range(7):
            column = QVBoxLayout()
            column.setSpacing(2)
            column.addStretch()
            bar = QWidget(self)
            column.addWidget(bar)
            label = CaptionLabel(self)
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            column.addWidget(label)
            self.days.append((bar, label))
            bars.addLayout(column, 1)
        body.addLayout(bars)
        self.details = CaptionLabel(self)
        body.addWidget(self.details)

    def refresh(
        self, seconds: int, sessions: int, fraction: float, remaining: int | None,
        streak: int, mastered: int, tracked: int, week: list[tuple[date, int]],
    ) -> None:
        from qfluentwidgets import themeColor

        def duration(value: int) -> str:
            if value < 60:
                return f"{value}s"
            hours, minutes = divmod(value // 60, 60)
            return f"{hours}h {minutes}m" if hours else f"{minutes}m"

        visits = "session" if sessions == 1 else "sessions"
        self.summary.setText(f"{fraction:.0%} read  ·  {duration(seconds)}  ·  {sessions} {visits}")
        self.progress.setValue(round(100 * fraction))
        self.week.setText(f"Last 7 days  ·  {duration(sum(n for _, n in week))}")
        peak = max(1, max(n for _, n in week))
        for (bar, label), (day, value) in zip(self.days, week, strict=True):
            bar.setFixedHeight(max(3, round(46 * value / peak)))
            color = themeColor().name() if value else "rgba(128,128,128,80)"
            bar.setStyleSheet(f"background-color: {color}; border-radius: 2px;")
            label.setText(day.strftime("%a")[:2])
            for widget in (bar, label):
                widget.setToolTip(f"{day:%a, %d %b} · {duration(value)}")
        estimate = duration(remaining) if remaining is not None else "Learning pace"
        days = "day" if streak == 1 else "days"
        self.details.setText(
            f"Time left   {estimate}\nLibrary streak   {streak} {days}\nMastered   {mastered} / {tracked} words"
        )


class ReadAloudBar(QWidget):
    requested = pyqtSignal(bool)

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.speaker: QTextToSpeech | None = None
        self.pane: _ReaderTextPane | None = None
        self.queue: list[QTextCursor] = []
        self.index = 0
        self.advance = QTimer(self)
        self.advance.setSingleShot(True)
        self.advance.timeout.connect(self._speak)
        row = QHBoxLayout(self)
        row.setContentsMargins(4, 2, 4, 2)
        self.side = ComboBox(self)
        self.side.addItems(["Original", "Translation"])
        row.addWidget(self.side)
        self.play = PrimaryPushButton("Read aloud", self)
        self.play.clicked.connect(lambda: self.requested.emit(self.side.currentIndex() == 1))
        row.addWidget(self.play)
        self.stop_btn = PushButton("Stop", self)
        self.stop_btn.clicked.connect(self.stop)
        self.stop_btn.setEnabled(False)
        row.addWidget(self.stop_btn)
        self.speed = ComboBox(self)
        for name, rate in (("Slower", -0.5), ("Slow", -0.25), ("Normal", 0.0), ("Fast", 0.25), ("Faster", 0.5)):
            self.speed.addItem(name, userData=rate)
        self.speed.setCurrentIndex(2)
        self.speed.setToolTip("Reading speed from the next sentence")
        row.addWidget(self.speed)
        self.status = CaptionLabel("Current page, chapter or selection", self)
        row.addWidget(self.status, 1)

    def _engine(self) -> QTextToSpeech | None:
        try:
            from PyQt6.QtTextToSpeech import QTextToSpeech
        except ImportError:
            return None
        if self.speaker is None:
            for name in QTextToSpeech.availableEngines():
                if name == "mock":
                    continue
                engine = QTextToSpeech(name, self)
                if engine.state() == engine.State.Ready and engine.availableVoices():
                    self.speaker = engine
                    engine.stateChanged.connect(self._state_changed)
                    break
                engine.deleteLater()
        return self.speaker

    def start(self, pane: _ReaderTextPane, unit: int, language: str) -> None:
        self.stop()
        selected = pane.textCursor()
        for u, block, start, _ in pane._block_spans:
            if not selected.hasSelection() and u != unit:
                continue
            for left, right, _ in pane.sentences(u, block, start):
                if selected.hasSelection():
                    left = max(left, selected.selectionStart())
                    right = min(right, selected.selectionEnd())
                if left < right:
                    cursor = QTextCursor(pane.document())
                    cursor.setPosition(left)
                    cursor.setPosition(right, QTextCursor.MoveMode.KeepAnchor)
                    if cursor.selectedText().strip():
                        self.queue.append(cursor)
        if not self.queue:
            self._warn("No readable text here. Scanned pages may need OCR.")
            return
        engine = self._engine()
        if engine is None:
            self._warn("Install a system speech engine and voice to read aloud.")
            return
        if language and language != "auto":
            target = QLocale(language)
            locales = [loc for loc in engine.availableLocales() if loc.language() == target.language()]
            if not locales:
                self._warn("Install a system voice for this language to read aloud.")
                return
            engine.setLocale(target if target in locales else locales[0])
        elif QLocale.system() in engine.availableLocales():
            engine.setLocale(QLocale.system())
        self.pane = pane
        self.stop_btn.setEnabled(True)
        self.play.setEnabled(False)
        self.side.setEnabled(False)
        self._speak()

    def _speak(self) -> None:
        if not self.pane or not self.speaker or self.index >= len(self.queue):
            self.stop()
            return
        cursor = self.queue[self.index]
        self.pane.mark_range("speech", cursor.selectionStart(), cursor.selectionEnd())
        rect = self.pane.cursorRect(cursor)
        if not self.pane.viewport().rect().contains(rect):
            bar = self.pane.verticalScrollBar()
            bar.setValue(bar.value() + rect.top() - self.pane.viewport().height() // 2)
        self.status.setText(f"Sentence {self.index + 1} of {len(self.queue)}")
        self.speaker.setRate(float(self.speed.currentData()))
        self.speaker.say(cursor.selectedText())

    def _state_changed(self, state: QTextToSpeech.State) -> None:
        if not self.pane or not self.speaker:
            return
        if state == self.speaker.State.Ready:
            self.index += 1
            self.advance.start(0)
        elif state == self.speaker.State.Error:
            self._warn("The system voice could not read this passage.")

    def _warn(self, message: str) -> None:
        from qfluentwidgets import InfoBar

        self.stop()
        InfoBar.warning("Read aloud", message, parent=self.window(), isClosable=True)

    def stop(self) -> None:
        self.advance.stop()
        if self.pane:
            self.pane.set_layer("speech", [])
            self.pane = None
            if self.speaker:
                self.speaker.stop()
        self.queue.clear()
        self.index = 0
        self.status.setText("Current page, chapter or selection")
        self.stop_btn.setEnabled(False)
        self.play.setEnabled(True)
        self.side.setEnabled(True)
