"""Language names and flags for Reader views. Only codes cross the storage boundary."""

from __future__ import annotations

import re
from functools import lru_cache
from html import escape
from typing import Any

from PyQt6.QtCore import QBuffer, QIODevice, QSize
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QWidget
from qfluentwidgets import ComboBox

from screen_translate.ui.pages.main_window import format_language_label
from screen_translate.ui.widgets.language_flags import language_flag_icon
from screen_translate.ui.widgets.suggestion_combo import SuggestionComboBox

TARGET_CODES = ("en", "ja", "zh-CN", "zh-TW", "ko", "fr", "de", "es", "id", "ru", "ar")
SOURCE_CODES = ("auto", *TARGET_CODES)
OCR_CODES = ("auto", "en", "ja", "zh", "ko", "fr", "de", "es", "ru", "ar", "id")


def language_name(code: str) -> str:
    return format_language_label(code or "auto", prefix_code=False)


def reader_flag(code: str, settings: Any) -> QIcon:
    return language_flag_icon(code) if settings.get("show_language_flags", True) else QIcon()


@lru_cache(maxsize=256)
def _inline_flag(code: str) -> str:
    """Embed the same flag pixmap in wrapping Qt rich-text labels."""
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    language_flag_icon(code).pixmap(20, 14).save(buffer, "PNG")
    data = bytes(buffer.data().toBase64()).decode("ascii")
    return f'<img src="data:image/png;base64,{data}" width="16" height="11" />&nbsp;'


def language_html(code: str, settings: Any) -> str:
    flag = _inline_flag(code) if settings.get("show_language_flags", True) else ""
    return flag + escape(language_name(code))


def language_pair(source: str, targets: tuple[str, ...], settings: Any) -> str:
    dest = ", ".join(language_html(code, settings) for code in targets) or "Untranslated"
    return f"{language_html(source, settings)} → {dest}"


class ReaderLanguageCombo(ComboBox):
    """Keep compact names on the button and optional code prefixes in the menu."""

    def __init__(
        self, parent: QWidget, settings: Any, codes: tuple[str, ...], *, document_default: bool = False
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self.setIconSize(QSize(16, 12))
        if document_default:
            self.addItem("Use document language", userData="")
        for code in codes:
            self.addItem(language_name(code), userData=code)
        self.refresh_labels()

    def select_code(self, code: str) -> None:
        index = self.findData(code)
        if index < 0:
            self.addItem(language_name(code), userData=code)
            self.refresh_labels()
            index = self.findData(code)
        self.setCurrentIndex(index)

    def refresh_labels(self) -> None:
        prefix = bool(self.settings.get("show_source_language_codes", True))
        for index in range(self.count()):
            code = self.itemData(index)
            if code:
                self.setItemText(index, format_language_label(code, prefix_code=prefix))
                self.setItemIcon(index, reader_flag(code, self.settings))
        self._show_selection()

    def setCurrentIndex(self, index: int) -> None:
        super().setCurrentIndex(index)
        self._show_selection()

    def _show_selection(self) -> None:
        code = self.currentData()
        self.setIcon(self.itemIcon(self.currentIndex()))
        if code:
            self.setText(language_name(code))
        self.setToolTip(self.currentText())


class SourceLanguageField(SuggestionComboBox):
    """Search by name or code while retaining custom language tags from imports."""

    def __init__(self, parent: QWidget, settings: Any) -> None:
        super().__init__(parent, show_leading_icon=True)
        self.settings = settings
        self.setPlaceholderText("Language name or code")
        for code in SOURCE_CODES:
            self._add_code(code)
        self.refresh_completer()

    def _add_code(self, code: str) -> None:
        label = format_language_label(code, prefix_code=bool(self.settings.get("show_source_language_codes", True)))
        self.addItem(label, icon=reader_flag(code, self.settings), userData=code)

    def select_code(self, code: str) -> None:
        code = code.strip() or "auto"
        if self.findData(code) < 0:
            self._add_code(code)
            self.refresh_completer()
        self.setCurrentIndex(self.findData(code))

    def _exact_code_index(self, text: str) -> int:
        index = super()._exact_code_index(text)
        if index >= 0:
            return index
        for i in range(self.count()):
            if language_name(self.itemData(i)).casefold() == text.casefold():
                return i
        if re.fullmatch(r"[A-Za-z]{2,3}(?:[-_][A-Za-z0-9]{2,8})*", text):
            self._add_code(text)
            self.refresh_completer()
            return self.count() - 1
        return -1

    def code(self) -> str:
        if self.currentData():
            return str(self.currentData())
        index = self._exact_code_index(self.text().strip())
        return str(self.itemData(index) or "auto")
