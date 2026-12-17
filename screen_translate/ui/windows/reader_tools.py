"""Secondary tools for the document reader."""
from __future__ import annotations

from PyQt6.QtWidgets import QDialog, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import CaptionLabel, ComboBox, PrimaryPushButton, PushButton, SubtitleLabel, TextEdit

from screen_translate.core.reader import TranslatedUnit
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
