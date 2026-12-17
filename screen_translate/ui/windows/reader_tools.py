"""Secondary tools for the document reader."""
from __future__ import annotations

from PyQt6.QtWidgets import QDialog, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import CaptionLabel, ComboBox, PrimaryPushButton, PushButton, SubtitleLabel, TextEdit

from screen_translate.core.reader import ReaderStore, TranslatedUnit
from screen_translate.ui.theme.style_sheet import StyleSheet
from screen_translate.ui.theme.utils import load_icon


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
        self.body.addWidget(CaptionLabel("Select a word in any book and right-click to track it.", self))
        language = ComboBox(self)
        for code in languages:
            language.addItem(language_name(code), userData=code)
        self.body.addWidget(language)
        self.body.addWidget(CaptionLabel("Underlines   ·   Orange  Unknown     Blue  Learning     Green  Mastered", self))
        search = LineEdit(self)
        search.setPlaceholderText("Filter by word or status")
        self.body.addWidget(search)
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


class StatisticsDialog(ReaderToolDialog):
    def __init__(
        self, parent: QWidget, seconds: int, sessions: int, fraction: float, remaining: int | None,
        streak: int, mastered: int, tracked: int,
    ) -> None:
        from qfluentwidgets import ProgressBar, SimpleCardWidget, StrongBodyLabel

        super().__init__("Reading stats", parent)
        self.resize(460, 420)
        self.body.addWidget(CaptionLabel(f"This book  ·  {fraction:.0%} through", self))
        progress = ProgressBar(self)
        progress.setValue(round(100 * fraction))
        self.body.addWidget(progress)

        def duration(value: int) -> str:
            if value < 60:
                return f"{value} sec"
            hours, minutes = divmod(value // 60, 60)
            return f"{hours} h {minutes} min" if hours else f"{minutes} min"

        for label, value in (
            ("Reading time", duration(seconds)),
            ("Sessions", str(sessions)),
            ("Estimated time left", duration(remaining) if remaining is not None else "Learning your pace"),
            ("Library streak", f"{streak} day" if streak == 1 else f"{streak} days"),
            ("Mastered in source language", f"{mastered} of {tracked} words"),
        ):
            card = SimpleCardWidget(self)
            row = QHBoxLayout(card)
            row.addWidget(CaptionLabel(label, card))
            row.addStretch()
            row.addWidget(StrongBodyLabel(value, card))
            self.body.addWidget(card)
        hint = CaptionLabel("Estimate based on time spent per page or chapter, including this session.", self)
        hint.setWordWrap(True)
        self.body.addWidget(hint)
        self.body.addLayout(self.actions)
