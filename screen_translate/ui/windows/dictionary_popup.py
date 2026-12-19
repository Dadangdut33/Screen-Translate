"""Floating Dictionary popover window for instant word definitions."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

import pyperclip
from PyQt6.QtCore import (
    QEvent,
    QObject,
    QPoint,
    QRunnable,
    QSize,
    Qt,
    QThreadPool,
    QTimer,
    QUrl,
    pyqtSignal,
    pyqtSlot,
)
from PyQt6.QtGui import (
    QCursor,
    QDesktopServices,
    QGuiApplication,
    QIcon,
    QKeyEvent,
    QMouseEvent,
    QPixmap,
)
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidgetItem,
    QScrollArea,
    QSizeGrip,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    HyperlinkLabel,
    LineEdit,
    ListWidget,
    ToggleToolButton,
    TransparentToolButton,
    isDarkTheme,
    qconfig,
    themeColor,
)

from screen_translate.core.anki import extract_sentence_context
from screen_translate.core.dictionary import (
    DictionaryEntry,
    DictionarySense,
    detect_word_language,
    lookup_dictionary,
    normalize_dict_lang,
    wiktionary_search_url,
)
from screen_translate.core.translation.base import TranslationBackend
from screen_translate.core.translation.proxy import build_translation_proxies
from screen_translate.ui.pronunciation_player import get_pronunciation_player
from screen_translate.ui.widgets.icons import load_primary_qta_icon, load_qta_icon
from screen_translate.ui.widgets.language_flags import language_flag_icon
from screen_translate.ui.widgets.smooth_scroll import attach_wheel_scroller

if TYPE_CHECKING:
    from screen_translate.ui.controller import AppController

logger = logging.getLogger(__name__)

_LOOKUP_LANGUAGE_CODES: tuple[str, ...] = (
    "auto",
    "en",
    "ja",
    "zh",
    "ko",
    "id",
    "es",
    "fr",
    "de",
    "it",
    "pt",
    "ru",
    "uk",
    "ar",
    "fa",
    "he",
    "el",
    "hi",
    "th",
    "vi",
    "nl",
    "pl",
    "tr",
)


class _SearchableLangMenu(QFrame):
    """Fluent popup menu with an inline search input and capped scrollable list."""

    choice_selected = pyqtSignal(int)
    closed = pyqtSignal()

    def __init__(
        self,
        choices: Sequence[tuple[str, str, str, QIcon]],
        current_index: int,
        *,
        show_icons: bool,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(
            parent,
            Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint,
        )
        self._choices = list(choices)
        self._current_index = current_index
        self._show_icons = show_icons
        self.setObjectName("DictLangSearchMenu")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(6)

        self.search_edit = LineEdit(self)
        self.search_edit.setObjectName("DictLangSearchEdit")
        self.search_edit.setPlaceholderText("Search language or code…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setFixedHeight(28)
        self.search_edit.textChanged.connect(self._apply_filter)
        self.search_edit.installEventFilter(self)
        layout.addWidget(self.search_edit)

        self.list_widget = ListWidget(self)
        self.list_widget.setObjectName("DictLangSearchList")
        self.list_widget.setIconSize(QSize(16, 12))
        self.list_widget.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_widget.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.list_widget.itemClicked.connect(self._on_item_clicked)
        layout.addWidget(self.list_widget, 1)

        self._populate_items()
        self._apply_theme()

    def _populate_items(self) -> None:
        check_icon = load_qta_icon("mdi6.check")
        blank_pm = QPixmap(16, 16)
        blank_pm.fill(Qt.GlobalColor.transparent)
        blank_icon = QIcon(blank_pm)

        self.list_widget.clear()
        for idx, (code, _chip_label, menu_label, item_icon) in enumerate(self._choices):
            if self._show_icons and not item_icon.isNull():
                icon = item_icon
                label_text = f"{menu_label}  ✓" if idx == self._current_index else menu_label
            else:
                icon = check_icon if idx == self._current_index else blank_icon
                label_text = menu_label
            item = QListWidgetItem(icon, label_text)
            item.setData(Qt.ItemDataRole.UserRole, idx)
            search_key = (
                f"{menu_label} {code} {code.replace('-', ' ')} {code.replace('-', '')}".casefold()
            )
            item.setData(Qt.ItemDataRole.UserRole + 1, search_key)
            item.setSizeHint(QSize(0, 30))
            self.list_widget.addItem(item)

        if 0 <= self._current_index < self.list_widget.count():
            self.list_widget.setCurrentRow(self._current_index)

    def _apply_theme(self) -> None:
        dark = isDarkTheme()
        bg = "#202020" if dark else "#f9f9f9"
        border = "#383838" if dark else "#d8d8d8"
        self.setStyleSheet(
            f"""
            QFrame#DictLangSearchMenu {{
                background-color: {bg};
                border: 1px solid {border};
                border-radius: 10px;
            }}
            QListWidget#DictLangSearchList {{
                background: transparent;
                border: none;
                outline: none;
            }}
            """
        )

    def _apply_filter(self, query: str) -> None:
        q = query.strip().casefold()
        first_visible_row = -1
        for row in range(self.list_widget.count()):
            item = self.list_widget.item(row)
            if item is None:
                continue
            search_key = str(item.data(Qt.ItemDataRole.UserRole + 1) or "")
            matched = not q or q in search_key
            item.setHidden(not matched)
            if matched and first_visible_row < 0:
                first_visible_row = row
        cur = self.list_widget.currentRow()
        cur_item = self.list_widget.item(cur) if cur >= 0 else None
        if cur_item is None or cur_item.isHidden():
            self.list_widget.setCurrentRow(first_visible_row)

    def _move_selection(self, step: int) -> None:
        count = self.list_widget.count()
        visible_rows = [
            r
            for r in range(count)
            if (it := self.list_widget.item(r)) is not None and not it.isHidden()
        ]
        if not visible_rows:
            return
        cur = self.list_widget.currentRow()
        if cur in visible_rows:
            pos = visible_rows.index(cur)
            nxt = visible_rows[(pos + step) % len(visible_rows)]
        else:
            nxt = visible_rows[0] if step >= 0 else visible_rows[-1]
        self.list_widget.setCurrentRow(nxt)
        self.list_widget.scrollToItem(self.list_widget.item(nxt))

    def _activate_current_or_first(self) -> None:
        cur = self.list_widget.currentItem()
        if cur is None or cur.isHidden():
            for row in range(self.list_widget.count()):
                cand = self.list_widget.item(row)
                if cand is not None and not cand.isHidden():
                    cur = cand
                    break
        if cur is not None:
            self._on_item_clicked(cur)

    def _on_item_clicked(self, item: QListWidgetItem) -> None:
        raw_idx = item.data(Qt.ItemDataRole.UserRole)
        if raw_idx is not None:
            self.choice_selected.emit(int(raw_idx))
        self.close()

    def eventFilter(self, watched: object, event: QEvent | None) -> bool:  # type: ignore[override]
        if watched is self.search_edit and event is not None and event.type() == QEvent.Type.KeyPress:
            key = event.key()  # type: ignore[attr-defined]
            if key == Qt.Key.Key_Down:
                self._move_selection(1)
                return True
            if key == Qt.Key.Key_Up:
                self._move_selection(-1)
                return True
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._activate_current_or_first()
                return True
            if key == Qt.Key.Key_Escape:
                self.close()
                return True
        return super().eventFilter(watched, event)  # type: ignore[arg-type]

    def popup_at(self, anchor_global: QPoint, chip_height: int) -> None:
        visible_count = min(10, max(1, self.list_widget.count()))
        list_h = visible_count * 30 + 6
        self.list_widget.setFixedHeight(list_h)
        w = max(235, min(320, self.list_widget.sizeHintForColumn(0) + 48))
        h = list_h + 28 + 18
        self.resize(w, h)

        target_x = anchor_global.x()
        target_y = anchor_global.y() + chip_height + 6
        screen = QApplication.screenAt(anchor_global) or QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            if target_y + h > avail.bottom() - 8 and anchor_global.y() - h - 6 >= avail.top() + 8:
                target_y = anchor_global.y() - h - 6
            target_x = max(avail.left() + 8, min(target_x, avail.right() - w - 8))
            target_y = max(avail.top() + 8, min(target_y, avail.bottom() - h - 8))
        self.move(target_x, target_y)
        self.show()
        self.search_edit.setFocus(Qt.FocusReason.PopupFocusReason)

    def closeEvent(self, event: object) -> None:  # type: ignore[override]
        self.closed.emit()
        super().closeEvent(event)  # type: ignore[arg-type]


class _InlineLangChip(QToolButton):
    """Compact clickable language chip that opens an in-popup searchable menu."""

    selection_changed = pyqtSignal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._choices: list[tuple[str, str, str, QIcon]] = []
        self._current_index: int = -1
        self._active_menu: _SearchableLangMenu | None = None
        self._show_icons = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAutoRaise(True)
        self.setIconSize(QSize(16, 12))
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.clicked.connect(self._open_menu)

    def set_choices(
        self,
        choices: Sequence[tuple[str, str, str] | tuple[str, str, str, QIcon]],
        *,
        show_icons: bool = False,
    ) -> None:
        normalized: list[tuple[str, str, str, QIcon]] = []
        for entry in choices:
            if len(entry) == 4:
                normalized.append((entry[0], entry[1], entry[2], entry[3]))
            else:
                normalized.append((entry[0], entry[1], entry[2], QIcon()))
        self._choices = normalized
        self._show_icons = bool(show_icons)
        self.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon
            if self._show_icons
            else Qt.ToolButtonStyle.ToolButtonTextOnly
        )
        if not self._choices:
            self._current_index = -1
            self.setText("")
            self.setIcon(QIcon())
        elif self._current_index >= len(self._choices):
            self._current_index = 0
            self._apply_current_display()

    def _apply_current_display(self) -> None:
        if not (0 <= self._current_index < len(self._choices)):
            self.setText("")
            self.setIcon(QIcon())
            return
        _code, chip_label, _menu_label, icon = self._choices[self._current_index]
        self.setText(f"{chip_label} ▾")
        self.setIcon(icon if self._show_icons and not icon.isNull() else QIcon())

    def count(self) -> int:
        return len(self._choices)

    def itemData(self, index: int) -> str:
        if 0 <= index < len(self._choices):
            return self._choices[index][0]
        return ""

    def currentData(self) -> str:
        if 0 <= self._current_index < len(self._choices):
            return self._choices[self._current_index][0]
        return ""

    def findData(self, code: str) -> int:
        for i, (item_code, _chip, _menu, _icon) in enumerate(self._choices):
            if item_code == code:
                return i
        lower = code.strip().lower()
        for i, (item_code, _chip, _menu, _icon) in enumerate(self._choices):
            if item_code.strip().lower() == lower:
                return i
        return -1

    def setCurrentIndex(self, index: int) -> None:
        if not (0 <= index < len(self._choices)):
            return
        changed = index != self._current_index
        self._current_index = index
        self._apply_current_display()
        if changed and not self.signalsBlocked():
            self.selection_changed.emit(self._choices[index][0])

    def has_open_menu(self) -> bool:
        return self._active_menu is not None and self._active_menu.isVisible()

    def _clear_menu(self) -> None:
        self._active_menu = None

    def _open_menu(self) -> None:
        if not self._choices or not self.isEnabled():
            return
        if self._active_menu is not None:
            try:
                self._active_menu.close()
            except RuntimeError:
                pass
            self._active_menu = None

        menu = _SearchableLangMenu(
            self._choices,
            self._current_index,
            show_icons=self._show_icons,
            parent=self,
        )
        menu.choice_selected.connect(self.setCurrentIndex)
        menu.closed.connect(self._clear_menu)
        self._active_menu = menu
        menu.popup_at(self.mapToGlobal(QPoint(0, 0)), self.height())


class _DictLookupSignals(QObject):
    finished = pyqtSignal(int, object)
    error = pyqtSignal(int, str)


class _DictLookupWorker(QRunnable):
    """Run dictionary API lookup off the GUI thread."""

    def __init__(
        self,
        request_id: int,
        word: str,
        language: str,
        *,
        definition_lang: str = "native",
        proxies: dict[str, str] | None = None,
    ) -> None:
        super().__init__()
        self.request_id = request_id
        self.word = word
        self.language = language
        self.definition_lang = definition_lang
        self.proxies = proxies
        self.signals = _DictLookupSignals()
        self.setAutoDelete(True)

    @pyqtSlot()
    def run(self) -> None:
        try:
            entries = lookup_dictionary(
                self.word,
                self.language,
                definition_lang=self.definition_lang,
                proxies=self.proxies,
            )
            self.signals.finished.emit(self.request_id, entries)
        except Exception as exc:
            self.signals.error.emit(self.request_id, str(exc))


class _DictTranslateSignals(QObject):
    finished = pyqtSignal(int, object)
    error = pyqtSignal(int, str)


class _DictTranslateWorker(QRunnable):
    """Translate displayed dictionary sense definitions off the GUI thread."""

    def __init__(
        self,
        request_id: int,
        backend: TranslationBackend,
        entries: list[DictionaryEntry],
        source_lang: str,
        target_lang: str,
    ) -> None:
        super().__init__()
        self.request_id = request_id
        self.backend = backend
        self.entries = entries
        self.source_lang = source_lang
        self.target_lang = target_lang
        self.signals = _DictTranslateSignals()
        self.setAutoDelete(True)

    @pyqtSlot()
    def run(self) -> None:
        try:
            defs = [s.definition for entry in self.entries for s in entry.senses]
            if not defs:
                self.signals.finished.emit(self.request_id, list(self.entries))
                return

            translated_defs: list[str] = []
            if len(defs) == 1:
                res = str(
                    self.backend.translate(defs[0], self.source_lang, self.target_lang)
                ).strip()
                translated_defs = [res or defs[0]]
            else:
                batch_raw = str(
                    self.backend.translate(
                        "\n".join(defs), self.source_lang, self.target_lang
                    )
                )
                lines = [ln.strip() for ln in batch_raw.split("\n")]
                if len(lines) == len(defs) and all(lines):
                    translated_defs = lines
                else:
                    for item in defs:
                        one = str(
                            self.backend.translate(
                                item, self.source_lang, self.target_lang
                            )
                        ).strip()
                        translated_defs.append(one or item)

            it = iter(translated_defs)
            cloned: list[DictionaryEntry] = []
            for entry in self.entries:
                new_senses = [
                    DictionarySense(
                        definition=next(it, s.definition),
                        examples=list(s.examples),
                        synonyms=list(s.synonyms),
                    )
                    for s in entry.senses
                ]
                cloned.append(
                    DictionaryEntry(
                        word=entry.word,
                        language=entry.language,
                        part_of_speech=entry.part_of_speech,
                        phonetic=entry.phonetic,
                        audio_url=entry.audio_url,
                        senses=new_senses,
                        synonyms=list(entry.synonyms),
                        source_name=entry.source_name,
                        source_url=entry.source_url,
                    )
                )
            self.signals.finished.emit(self.request_id, cloned)
        except Exception as exc:
            self.signals.error.emit(self.request_id, str(exc))


class _DictBackendLangsSignals(QObject):
    finished = pyqtSignal(str, object)


class _DictBackendLangsWorker(QRunnable):
    """Fetch backend supported language codes off the GUI thread."""

    def __init__(self, backend_name: str, backend: TranslationBackend) -> None:
        super().__init__()
        self.backend_name = backend_name
        self.backend = backend
        self.signals = _DictBackendLangsSignals()
        self.setAutoDelete(True)

    @pyqtSlot()
    def run(self) -> None:
        langs: list[str] = []
        try:
            langs = [
                str(c).strip()
                for c in self.backend.available_languages()
                if str(c).strip() and str(c).strip().lower() != "auto"
            ]
        except Exception:
            langs = []
        self.signals.finished.emit(self.backend_name, langs)


def _backend_languages_cached(backend: Any) -> bool:
    """Return True when *backend* can return supported languages without network/process I/O."""
    if backend is None:
        return True
    checker = getattr(backend, "has_cached_languages", None)
    if callable(checker):
        return bool(checker())
    if hasattr(backend, "_langs_loaded"):
        return bool(backend._langs_loaded)
    if hasattr(backend, "_language_info"):
        return backend._language_info is not None
    return True


class DictionaryPopup(QWidget):
    """Sleek, frameless floating dictionary popover matching QuickTranslatePopup."""

    def __init__(
        self,
        controller: AppController,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(
            parent,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint,
        )
        self.controller = controller
        self._drag_pos: QPoint | None = None
        self._pinned = False
        self._request_id = 0
        self._translate_req_id = 0
        self._current_word = ""
        self._current_lang = "auto"
        self._current_url = ""
        self._current_audio_url = ""
        self._context_sentence = ""
        self._context_image: Any = None
        self._context_image_path = ""
        self._context_tags = ""
        self._entries: list[DictionaryEntry] = []
        self._translated_entries: list[DictionaryEntry] | None = None
        self._showing_translated = False
        self._syncing_lang_combo = False
        self._syncing_lookup_lang = False
        self._allow_language_change = False
        self._last_setting_target: str | None = None
        self._is_speaking = False
        self._langs_fetch_in_flight: set[str] = set()
        self._lookup_choices_sig: tuple[object, ...] | None = None
        self._translate_choices_sig: tuple[object, ...] | None = None

        self.setObjectName("DictionaryPopup")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMinimumSize(400, 170)
        self.resize(500, 320)

        self._build_ui()
        self._apply_theme_styles()
        qconfig.themeChanged.connect(self._apply_theme_styles)
        player = get_pronunciation_player()
        player.playback_started.connect(self._on_playback_started)
        player.playback_finished.connect(self._on_playback_finished)
        player.playback_failed.connect(self._on_playback_finished)
        self.destroyed.connect(self._disconnect_theme)

    def _disconnect_theme(self) -> None:
        try:
            qconfig.themeChanged.disconnect(self._apply_theme_styles)
        except (RuntimeError, TypeError):
            pass
        player = get_pronunciation_player()
        for sig, slot in (
            (player.playback_started, self._on_playback_started),
            (player.playback_finished, self._on_playback_finished),
            (player.playback_failed, self._on_playback_finished),
        ):
            try:
                sig.disconnect(slot)
            except (RuntimeError, TypeError):
                pass

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)
        outer.setSpacing(0)

        self._card = QFrame(self)
        self._card.setObjectName("DictPopupCard")
        outer.addWidget(self._card)

        card_layout = QVBoxLayout(self._card)
        card_layout.setContentsMargins(0, 0, 0, 0)
        card_layout.setSpacing(0)

        # --- Top Header Bar (draggable) ---
        self._header = QWidget(self._card)
        self._header.setObjectName("DictPopupHeader")
        header_layout = QHBoxLayout(self._header)
        header_layout.setContentsMargins(12, 8, 8, 8)
        header_layout.setSpacing(6)

        title_col = QVBoxLayout()
        title_col.setContentsMargins(0, 0, 0, 0)
        title_col.setSpacing(1)

        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(8)
        self.lbl_word = QLabel("Dictionary", self._header)
        self.lbl_word.setObjectName("DictPopupWord")
        self.lbl_word.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.lbl_phonetic = QLabel("", self._header)
        self.lbl_phonetic.setObjectName("DictPopupPhonetic")
        self.lbl_phonetic.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.lbl_phonetic.hide()
        self.btn_speak = TransparentToolButton(self._header)
        self.btn_speak.setObjectName("DictSpeakButton")
        self.btn_speak.setFixedSize(24, 24)
        self.btn_speak.setIconSize(QSize(15, 15))
        self.btn_speak.setAccessibleName("Pronounce word")
        self.btn_speak.setToolTip("Pronounce word (Alt+S)")
        self.btn_speak.setShortcut("Alt+S")
        self.btn_speak.clicked.connect(self._speak_word)
        self.btn_speak.setEnabled(False)
        title_row.addWidget(self.lbl_word)
        title_row.addWidget(self.lbl_phonetic)
        title_row.addWidget(self.btn_speak)
        title_row.addStretch(1)

        subtitle_row = QHBoxLayout()
        subtitle_row.setContentsMargins(0, 0, 0, 0)
        subtitle_row.setSpacing(6)

        self.btn_lookup_lang = _InlineLangChip(self._header)
        self.btn_lookup_lang.setObjectName("DictLangChip")
        self.btn_lookup_lang.setFixedHeight(21)
        self.btn_lookup_lang.setToolTip("Detected language — click to change and re-look up")
        self.btn_lookup_lang.selection_changed.connect(self._on_lookup_lang_changed)
        self.btn_lookup_lang.hide()

        self.lbl_subtitle = QLabel("", self._header)
        self.lbl_subtitle.setObjectName("DictPopupSubtitle")

        subtitle_row.addWidget(self.btn_lookup_lang)
        subtitle_row.addWidget(self.lbl_subtitle, 1)

        title_col.addLayout(title_row)
        title_col.addLayout(subtitle_row)

        self._translate_pill = QFrame(self._header)
        self._translate_pill.setObjectName("DictTranslatePill")
        self._translate_pill.setFixedHeight(28)
        pill_layout = QHBoxLayout(self._translate_pill)
        pill_layout.setContentsMargins(2, 2, 2, 2)
        pill_layout.setSpacing(0)

        self.btn_translate = ToggleToolButton(self._translate_pill)
        self.btn_translate.setObjectName("DictTranslateToggle")
        self.btn_translate.setFixedSize(24, 24)
        self.btn_translate.setIconSize(QSize(14, 14))
        self.btn_translate.setToolTip("Translate definitions into your target language")
        self.btn_translate.setEnabled(False)
        self.btn_translate.clicked.connect(self._on_translate_clicked)

        self._translate_pill_sep = QFrame(self._translate_pill)
        self._translate_pill_sep.setObjectName("DictTranslatePillSep")
        self._translate_pill_sep.setFixedSize(1, 14)

        self.btn_translate_lang = _InlineLangChip(self._translate_pill)
        self.btn_translate_lang.setObjectName("DictTranslateLangChip")
        self.btn_translate_lang.setFixedHeight(24)
        self.btn_translate_lang.setToolTip("Target language for translating definitions")
        self.btn_translate_lang.selection_changed.connect(self._on_translate_lang_changed)

        pill_layout.addWidget(self.btn_translate)
        pill_layout.addWidget(self._translate_pill_sep)
        pill_layout.addWidget(self.btn_translate_lang)

        self.btn_pin = TransparentToolButton(self._header)
        self.btn_pin.setCheckable(True)
        self.btn_pin.setFixedSize(28, 28)
        self.btn_pin.setIconSize(QSize(15, 15))
        self.btn_pin.setToolTip("Pin popup (keep open when clicking outside)")
        self.btn_pin.toggled.connect(self._on_pin_toggled)

        self.btn_open_web = TransparentToolButton(self._header)
        self.btn_open_web.setFixedSize(28, 28)
        self.btn_open_web.setIconSize(QSize(15, 15))
        self.btn_open_web.setToolTip("Open full entry in browser")
        self.btn_open_web.clicked.connect(self._open_source_url)

        self.btn_copy = TransparentToolButton(self._header)
        self.btn_copy.setFixedSize(28, 28)
        self.btn_copy.setIconSize(QSize(15, 15))
        self.btn_copy.setToolTip("Copy definitions")
        self.btn_copy.clicked.connect(self._copy_definitions)

        self.btn_make_card = TransparentToolButton(self._header)
        self.btn_make_card.setFixedSize(28, 28)
        self.btn_make_card.setIconSize(QSize(15, 15))
        self.btn_make_card.setAccessibleName("Make Anki card")
        self.btn_make_card.setToolTip("Make an Anki card from this word and definition")
        self.btn_make_card.clicked.connect(self._make_anki_card)
        self.btn_make_card.setEnabled(False)

        self._vsep = QFrame(self._header)
        self._vsep.setObjectName("DictPopupVSep")
        self._vsep.setFixedSize(1, 18)

        self.btn_close = TransparentToolButton(self._header)
        self.btn_close.setFixedSize(28, 28)
        self.btn_close.setIconSize(QSize(15, 15))
        self.btn_close.setToolTip("Close (Esc)")
        self.btn_close.clicked.connect(self.hide)

        header_layout.addLayout(title_col, 1)
        header_layout.addWidget(self._translate_pill)
        header_layout.addWidget(self.btn_pin)
        header_layout.addWidget(self.btn_open_web)
        header_layout.addWidget(self.btn_copy)
        header_layout.addWidget(self.btn_make_card)
        header_layout.addWidget(self._vsep)
        header_layout.addWidget(self.btn_close)
        card_layout.addWidget(self._header)

        # --- Horizontal Divider ---
        self._hsep = QFrame(self._card)
        self._hsep.setObjectName("DictPopupHSep")
        self._hsep.setFixedHeight(1)
        card_layout.addWidget(self._hsep)

        # --- Scrollable Definitions Area ---
        self._scroll = QScrollArea(self._card)
        self._scroll.setObjectName("DictPopupScroll")
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        attach_wheel_scroller(self._scroll)

        self._body = QWidget(self._scroll)
        self._body.setObjectName("DictPopupBody")
        self._body_layout = QVBoxLayout(self._body)
        self._body_layout.setContentsMargins(14, 12, 14, 10)
        self._body_layout.setSpacing(10)
        self._scroll.setWidget(self._body)
        card_layout.addWidget(self._scroll, 1)

        # Bottom-right resize grip
        grip_row = QHBoxLayout()
        grip_row.setContentsMargins(0, 0, 2, 2)
        grip_row.addStretch(1)
        self._size_grip = QSizeGrip(self._card)
        self._size_grip.setFixedSize(14, 14)
        grip_row.addWidget(self._size_grip)
        card_layout.addLayout(grip_row)

        self._populate_lookup_languages("auto")
        self._populate_translate_languages()
        self._refresh_icons()

    def _refresh_icons(self) -> None:
        if hasattr(self, "btn_translate"):
            self.btn_translate.setIcon(
                load_primary_qta_icon("mdi6.translate")
                if self._showing_translated
                else load_qta_icon("mdi6.translate")
            )
        if hasattr(self, "btn_speak"):
            self.btn_speak.setIcon(
                load_primary_qta_icon("mdi6.volume-high")
                if self._is_speaking
                else load_qta_icon("mdi6.volume-high")
            )
        self.btn_pin.setIcon(load_qta_icon("mdi6.pin" if self._pinned else "mdi6.pin-outline"))
        self.btn_open_web.setIcon(load_qta_icon("mdi6.open-in-new"))
        self.btn_copy.setIcon(load_qta_icon("mdi6.content-copy"))
        self.btn_make_card.setIcon(load_qta_icon("mdi6.cards-outline"))
        self.btn_close.setIcon(load_qta_icon("mdi6.close"))

    def _apply_theme_styles(self) -> None:
        dark = isDarkTheme()
        accent = themeColor()
        accent_rgba_bg = f"rgba({accent.red()}, {accent.green()}, {accent.blue()}, 36)"
        accent_rgba_border = f"rgba({accent.red()}, {accent.green()}, {accent.blue()}, 125)"
        if dark:
            card_bg = "#141414"
            card_border = "#2e2e2e"
            sep_color = "#262626"
            word_fg = "#f4f4f5"
            muted_fg = "#a1a1aa"
            body_fg = "#e4e4e7"
            accent_bar = "#38bdf8"
            pos_bg = "rgba(56, 189, 248, 28)"
            pos_fg = "#7dd3fc"
            chip_bg = "rgba(255, 255, 255, 0.06)"
            chip_hover = "rgba(255, 255, 255, 0.12)"
            chip_border = "rgba(255, 255, 255, 0.10)"
            scroll_handle = "#444444"
        else:
            card_bg = "#fbfbfb"
            card_border = "#d6d6d6"
            sep_color = "#e4e4e4"
            word_fg = "#18181b"
            muted_fg = "#52525b"
            body_fg = "#27272a"
            accent_bar = "#0284c7"
            pos_bg = "rgba(2, 132, 199, 20)"
            pos_fg = "#0369a1"
            chip_bg = "rgba(0, 0, 0, 0.04)"
            chip_hover = "rgba(0, 0, 0, 0.08)"
            chip_border = "rgba(0, 0, 0, 0.09)"
            scroll_handle = "#c4c4c4"

        self.setStyleSheet(
            f"""
            QFrame#DictPopupCard {{
                background-color: {card_bg};
                border: 1px solid {card_border};
                border-radius: 10px;
            }}
            QFrame#DictPopupHSep, QFrame#DictPopupVSep {{
                background-color: {sep_color};
                border: none;
            }}
            QScrollArea#DictPopupScroll, QWidget#DictPopupBody {{
                background: transparent;
                border: none;
            }}
            QLabel#DictPopupWord {{
                color: {word_fg};
                font-size: 16px;
                font-weight: 700;
                background: transparent;
            }}
            QLabel#DictPopupPhonetic {{
                color: {muted_fg};
                font-size: 13px;
                background: transparent;
            }}
            QLabel#DictPopupSubtitle {{
                color: {muted_fg};
                font-size: 11px;
                background: transparent;
            }}
            QToolButton#DictLangChip {{
                color: {pos_fg};
                background-color: {pos_bg};
                border: 1px solid transparent;
                border-radius: 5px;
                padding: 1px 7px;
                font-size: 11px;
                font-weight: 600;
            }}
            QToolButton#DictLangChip:hover {{
                background-color: {chip_hover};
                border-color: {chip_border};
            }}
            QFrame#DictTranslatePill {{
                background-color: {chip_bg};
                border: 1px solid {chip_border};
                border-radius: 7px;
            }}
            QFrame#DictTranslatePillSep {{
                background-color: {chip_border};
                border: none;
            }}
            QToolButton#DictTranslateToggle {{
                border: none;
                border-radius: 5px;
                background: transparent;
            }}
            QToolButton#DictTranslateToggle:hover {{
                background-color: {chip_hover};
            }}
            QToolButton#DictTranslateToggle:checked {{
                background-color: {accent_rgba_bg};
                border: 1px solid {accent_rgba_border};
            }}
            QToolButton#DictTranslateLangChip {{
                color: {body_fg};
                background: transparent;
                border: none;
                border-radius: 5px;
                padding: 0 7px;
                font-size: 11px;
                font-weight: 600;
            }}
            QToolButton#DictTranslateLangChip:hover {{
                background-color: {chip_hover};
            }}
            QToolButton#DictTranslateLangChip:disabled {{
                color: {muted_fg};
            }}
            QFrame#DictEntryAccent {{
                background-color: {accent_bar};
                border-radius: 1px;
            }}
            QLabel#DictPosBadge {{
                color: {pos_fg};
                background-color: {pos_bg};
                border-radius: 4px;
                padding: 2px 7px;
                font-size: 11px;
                font-weight: 600;
            }}
            QLabel#DictDefText {{
                color: {body_fg};
                font-size: 13px;
                background: transparent;
            }}
            QLabel#DictExampleText, QLabel#DictSynText {{
                color: {muted_fg};
                font-size: 12px;
                background: transparent;
            }}
            QScrollBar:vertical {{
                background: transparent;
                width: 6px;
                margin: 4px 2px 4px 0;
            }}
            QScrollBar::handle:vertical {{
                background: {scroll_handle};
                border-radius: 3px;
                min-height: 24px;
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
                height: 0px;
            }}
            """
        )
        self._refresh_icons()

    # ------------------------------------------------------------------
    # Public Lookup API
    # ------------------------------------------------------------------

    def lookup(
        self,
        word: str,
        *,
        language: str = "auto",
        anchor_pos: QPoint | None = None,
        keep_position: bool = False,
        allow_language_change: bool = False,
        sentence: str = "",
        image: Any = None,
        image_path: str = "",
        tags: str = "",
        preserve_context: bool = False,
    ) -> None:
        """Show the popup near *anchor_pos* and look up *word* off the GUI thread."""
        cleaned = word.strip()
        if not cleaned:
            return
        effective_lang = normalize_dict_lang(language)
        if effective_lang == "auto":
            detected = detect_word_language(cleaned)
            if detected != "auto":
                effective_lang = detected
        self._current_word = cleaned
        self._current_lang = effective_lang
        self._current_audio_url = ""
        self._is_speaking = False
        if not preserve_context:
            self._context_sentence = str(sentence or "").strip()
            self._context_image = image
            self._context_image_path = str(image_path or "").strip()
            self._context_tags = str(tags or "").strip()
        self._allow_language_change = bool(allow_language_change)
        def_lang = "english"
        if hasattr(self.controller, "settings"):
            def_lang = str(
                self.controller.settings.get("dictionary_definition_lang", "native")
                or "native"
            )
        self._current_url = wiktionary_search_url(
            cleaned, effective_lang if def_lang == "native" else "en"
        )
        self._entries = []
        self._translated_entries = None
        self._showing_translated = False
        self._translate_req_id += 1
        self.btn_translate.blockSignals(True)
        self.btn_translate.setChecked(False)
        self.btn_translate.setEnabled(False)
        self.btn_translate.blockSignals(False)
        self.btn_speak.setEnabled(True)
        self._populate_lookup_languages(effective_lang)
        self.btn_lookup_lang.setVisible(self._allow_language_change)
        self._populate_translate_languages()
        self._refresh_icons()

        self.lbl_word.setText(cleaned)
        self.lbl_phonetic.hide()
        if self._allow_language_change:
            self.lbl_subtitle.setText("Looking up…")
        else:
            lang_hint = effective_lang.upper() if effective_lang != "auto" else "Auto"
            self.lbl_subtitle.setText(f"Looking up ({lang_hint})…")

        self._clear_body()
        loading_lbl = QLabel(f"Looking up “{cleaned}”…", self._body)
        loading_lbl.setObjectName("DictDefText")
        self._body_layout.addWidget(loading_lbl)
        self._body_layout.addStretch(1)

        if not keep_position:
            self._position_near(anchor_pos or QCursor.pos())
        self.show()
        self.raise_()
        self.activateWindow()

        proxies = None
        if hasattr(self.controller, "settings"):
            proxies = build_translation_proxies(self.controller.settings) or None

        self._request_id += 1
        worker = _DictLookupWorker(
            self._request_id,
            cleaned,
            effective_lang,
            definition_lang=def_lang,
            proxies=proxies,
        )
        worker.signals.finished.connect(self._on_lookup_finished)
        worker.signals.error.connect(self._on_lookup_error)
        QThreadPool.globalInstance().start(worker)

    def show_empty_hint(self, message: str, *, anchor_pos: QPoint | None = None) -> None:
        """Show the popup with a short informational message when nothing was selected."""
        self._request_id += 1
        self._translate_req_id += 1
        self._current_word = ""
        self._current_lang = "auto"
        self._current_audio_url = ""
        self._context_sentence = ""
        self._context_image = None
        self._context_image_path = ""
        self._context_tags = ""
        self._is_speaking = False
        self._allow_language_change = False
        self._entries = []
        self._translated_entries = None
        self._showing_translated = False
        self.btn_speak.setEnabled(False)

        self.lbl_word.setText("Dictionary")
        self.lbl_phonetic.hide()
        self.btn_lookup_lang.hide()
        self.lbl_subtitle.setText("No Selection")
        self._populate_lookup_languages("auto")
        self.btn_translate.blockSignals(True)
        self.btn_translate.setChecked(False)
        self.btn_translate.setEnabled(False)
        self.btn_translate.blockSignals(False)
        self._refresh_icons()

        self._clear_body()
        msg_lbl = QLabel(message, self._body)
        msg_lbl.setObjectName("DictDefText")
        msg_lbl.setWordWrap(True)
        self._body_layout.addWidget(msg_lbl)
        self._body_layout.addStretch(1)

        self._position_near(anchor_pos or QCursor.pos())
        self.show()
        self.raise_()
        self.activateWindow()

    def _clear_body(self) -> None:
        self.btn_make_card.setEnabled(False)
        while self._body_layout.count():
            item = self._body_layout.takeAt(0)
            if item is None:
                continue
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

    @pyqtSlot(int, object)
    def _on_lookup_finished(self, request_id: int, entries_obj: object) -> None:
        if request_id != self._request_id:
            return
        entries: list[DictionaryEntry] = (
            [e for e in entries_obj if isinstance(e, DictionaryEntry)]
            if isinstance(entries_obj, list)
            else []
        )
        self._entries = entries
        self._translated_entries = None
        self._showing_translated = False
        self._render_entries(entries)

        backend_info = self._resolve_translation_backend()
        can_translate = bool(entries and backend_info is not None)
        self.btn_translate.blockSignals(True)
        self.btn_translate.setChecked(False)
        self.btn_translate.setEnabled(can_translate)
        if can_translate and backend_info is not None:
            _name, _backend, tgt = backend_info
            self.btn_translate.setToolTip(
                f"Translate definitions into {tgt.upper()}"
            )
        else:
            self.btn_translate.setToolTip("Translate definitions into target language")
        self.btn_translate.blockSignals(False)
        self._refresh_icons()

    def _render_entries(
        self,
        entries: list[DictionaryEntry],
        *,
        subtitle_suffix: str = "",
    ) -> None:
        self._clear_body()
        self.btn_make_card.setEnabled(bool(entries or self._current_word))
        self.btn_speak.setEnabled(bool(self._current_word))
        self._current_audio_url = next(
            (e.audio_url for e in entries if e.audio_url), ""
        )

        if not entries:
            self.lbl_subtitle.setText("No dictionary entry found")
            msg = QLabel(
                f"No definition found for “{self._current_word}”. "
                "Try highlighting the base word or check Wiktionary directly:",
                self._body,
            )
            msg.setObjectName("DictDefText")
            msg.setWordWrap(True)
            link = HyperlinkLabel(f"Search “{self._current_word}” on Wiktionary", self._body)
            link.setUrl(self._current_url)
            self._body_layout.addWidget(msg)
            self._body_layout.addWidget(link)
            self._body_layout.addStretch(1)
            return

        first = entries[0]
        self.lbl_word.setText(first.word or self._current_word)
        if first.phonetic:
            self.lbl_phonetic.setText(first.phonetic)
            self.lbl_phonetic.show()
        else:
            self.lbl_phonetic.hide()
        if self._allow_language_change:
            base_sub = f"· {first.source_name}" if first.source_name else ""
        else:
            base_sub = (
                f"{first.language} · {first.source_name}" if first.source_name else first.language
            )
        self.lbl_subtitle.setText(f"{base_sub}{subtitle_suffix}".lstrip())
        if first.source_url:
            self._current_url = first.source_url

        for entry in entries:
            block = QWidget(self._body)
            row = QHBoxLayout(block)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(10)

            accent = QFrame(block)
            accent.setObjectName("DictEntryAccent")
            accent.setFixedWidth(3)
            accent.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
            row.addWidget(accent)

            col = QVBoxLayout()
            col.setContentsMargins(0, 0, 0, 0)
            col.setSpacing(4)

            if entry.part_of_speech or entry.language != first.language:
                badge_row = QHBoxLayout()
                badge_row.setContentsMargins(0, 0, 0, 0)
                badge_row.setSpacing(6)
                badge_text = entry.part_of_speech or entry.language
                if entry.language != first.language and entry.part_of_speech:
                    badge_text = f"{entry.language} · {entry.part_of_speech}"
                badge = QLabel(badge_text, block)
                badge.setObjectName("DictPosBadge")
                badge_row.addWidget(badge)
                if entry.phonetic and entry is not first:
                    ph = QLabel(entry.phonetic, block)
                    ph.setObjectName("DictPopupPhonetic")
                    badge_row.addWidget(ph)
                badge_row.addStretch(1)
                col.addLayout(badge_row)

            for idx, sense in enumerate(entry.senses, start=1):
                def_lbl = QLabel(f"{idx}. {sense.definition}", block)
                def_lbl.setObjectName("DictDefText")
                def_lbl.setWordWrap(True)
                def_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                col.addWidget(def_lbl)

                for ex in sense.examples[:2]:
                    ex_lbl = QLabel(f"    “{ex}”", block)
                    ex_lbl.setObjectName("DictExampleText")
                    ex_lbl.setWordWrap(True)
                    ex_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                    col.addWidget(ex_lbl)

            all_syns: list[str] = []
            for s in entry.senses:
                for syn in s.synonyms:
                    if syn not in all_syns:
                        all_syns.append(syn)
            for syn in entry.synonyms:
                if syn not in all_syns:
                    all_syns.append(syn)
            if all_syns:
                syn_lbl = QLabel(f"Synonyms: {', '.join(all_syns[:8])}", block)
                syn_lbl.setObjectName("DictSynText")
                syn_lbl.setWordWrap(True)
                col.addWidget(syn_lbl)

            row.addLayout(col, 1)
            self._body_layout.addWidget(block)

        self._body_layout.addStretch(1)

    def _show_flags_enabled(self) -> bool:
        if not hasattr(self.controller, "settings"):
            return True
        val = self.controller.settings.get("show_language_flags", True)
        return True if val is None else bool(val)

    def _show_codes_enabled(self) -> bool:
        if not hasattr(self.controller, "settings"):
            return True
        val = self.controller.settings.get("show_source_language_codes", True)
        return True if val is None else bool(val)

    def prewarm_surface(self) -> None:
        """Prepare widget styles, layout, and native handle offscreen so first show is instant."""
        self.ensurePolished()
        if (layout := self.layout()) is not None:
            layout.activate()
        if QGuiApplication.platformName() not in {"offscreen", "minimal"}:
            self.winId()

    def _populate_lookup_languages(self, active_lang: str) -> None:
        from screen_translate.ui.pages.main_window import (
            format_language_label,
            language_base_label,
            sort_language_codes,
        )

        norm = normalize_dict_lang(active_lang)
        raw_codes = list(_LOOKUP_LANGUAGE_CODES)
        extra_code = ""
        if norm and norm != "auto" and not any(normalize_dict_lang(c) == norm for c in raw_codes):
            raw_codes.append(norm)
            extra_code = norm

        show_flags = self._show_flags_enabled()
        show_codes = self._show_codes_enabled()
        sig: tuple[object, ...] = (extra_code, show_flags, show_codes)

        self._syncing_lookup_lang = True
        try:
            if sig != self._lookup_choices_sig:
                ordered = sort_language_codes(raw_codes, keep_auto_first=True)
                choices: list[tuple[str, str, str, QIcon]] = []
                for code in ordered:
                    base = language_base_label(code)
                    chip_label = "Auto" if code == "auto" else base
                    menu_label = format_language_label(code, prefix_code=show_codes)
                    icon = language_flag_icon(code) if show_flags else QIcon()
                    choices.append((code, chip_label, menu_label, icon))
                self.btn_lookup_lang.set_choices(choices, show_icons=show_flags)
                self._lookup_choices_sig = sig
            idx = self.btn_lookup_lang.findData(norm)
            if idx < 0:
                idx = 0
            self.btn_lookup_lang.setCurrentIndex(idx)
        finally:
            self._syncing_lookup_lang = False

    def _on_lookup_lang_changed(self, chosen: str) -> None:
        if self._syncing_lookup_lang or not self._current_word:
            return
        if chosen and chosen != self._current_lang:
            self.lookup(
                self._current_word,
                language=chosen,
                keep_position=True,
                allow_language_change=self._allow_language_change,
                preserve_context=True,
            )

    def _default_translate_target(self) -> str:
        if hasattr(self.controller, "settings"):
            explicit = str(
                self.controller.settings.get("dictionary_translate_target", "") or ""
            ).strip()
            if explicit:
                return explicit
            tgt = str(self.controller.settings.get("targetLang", "en") or "").strip()
            if tgt:
                return tgt
        return "en"

    def _schedule_backend_langs_fetch(self, eng_name: str, backend_obj: TranslationBackend) -> None:
        if not eng_name or eng_name in self._langs_fetch_in_flight:
            return
        self._langs_fetch_in_flight.add(eng_name)
        worker = _DictBackendLangsWorker(eng_name, backend_obj)
        worker.signals.finished.connect(self._on_backend_langs_loaded)
        pool = QThreadPool.globalInstance()
        if pool is not None:
            pool.start(worker)
        else:
            worker.run()

    @pyqtSlot(str, object)
    def _on_backend_langs_loaded(self, backend_name: str, _langs_obj: object) -> None:
        self._langs_fetch_in_flight.discard(backend_name)
        info = self._resolve_translation_backend()
        if info is not None and info[0] == backend_name:
            self._translate_choices_sig = None
            self._populate_translate_languages()

    def _populate_translate_languages(self) -> None:
        from screen_translate.ui.pages.main_window import (
            format_language_label,
            sort_language_codes,
        )

        default_tgt = self._default_translate_target()
        prev_choice = (
            str(self.btn_translate_lang.currentData() or "").strip()
            if self.btn_translate_lang.count() > 0
            and self._last_setting_target == default_tgt
            else default_tgt
        )
        self._last_setting_target = default_tgt

        langs: list[str] = []
        info = self._resolve_translation_backend()
        eng_name = info[0] if info is not None else ""
        backend_obj = info[1] if info is not None else None
        if backend_obj is not None and hasattr(backend_obj, "available_languages"):
            if _backend_languages_cached(backend_obj):
                try:
                    langs = [
                        str(c).strip()
                        for c in backend_obj.available_languages()
                        if str(c).strip() and str(c).strip().lower() != "auto"
                    ]
                except Exception:
                    langs = []
            else:
                self._schedule_backend_langs_fetch(eng_name, backend_obj)
        if not langs:
            langs = [
                "en",
                "id",
                "ja",
                "zh-CN",
                "zh-TW",
                "ko",
                "es",
                "fr",
                "de",
                "ru",
                "pt",
                "it",
                "nl",
                "ar",
                "th",
                "vi",
                "tr",
                "pl",
            ]
        target_code = prev_choice or default_tgt or "en"
        if not any(code.lower() == target_code.lower() for code in langs):
            langs.insert(0, target_code)

        show_flags = self._show_flags_enabled()
        show_codes = self._show_codes_enabled()
        sig: tuple[object, ...] = (eng_name, tuple(langs), show_flags, show_codes)

        self._syncing_lang_combo = True
        try:
            if sig != self._translate_choices_sig:
                ordered = sort_language_codes(langs, backend=backend_obj, keep_auto_first=False)
                choices = [
                    (
                        code,
                        code.upper(),
                        format_language_label(code, backend=backend_obj, prefix_code=show_codes),
                        language_flag_icon(code) if show_flags else QIcon(),
                    )
                    for code in ordered
                ]
                self.btn_translate_lang.set_choices(choices, show_icons=show_flags)
                self._translate_choices_sig = sig
            idx = self.btn_translate_lang.findData(target_code)
            if idx < 0:
                idx = 0
            self.btn_translate_lang.setCurrentIndex(idx)
            self.btn_translate_lang.setEnabled(info is not None)
        finally:
            self._syncing_lang_combo = False

    def _on_translate_lang_changed(self, _chosen: str) -> None:
        if self._syncing_lang_combo:
            return
        self._translated_entries = None
        info = self._resolve_translation_backend()
        if info is not None:
            self.btn_translate.setToolTip(
                f"Translate definitions into {info[2].upper()}"
            )
        if self._showing_translated and self._entries:
            self._showing_translated = False
            self._on_translate_clicked()

    def _resolve_translation_backend(
        self,
    ) -> tuple[str, TranslationBackend, str] | None:
        backends = getattr(self.controller, "_backends", None)
        if not isinstance(backends, dict) or not backends:
            return None
        active = (
            self.controller.active_backend_name()
            if hasattr(self.controller, "active_backend_name")
            else str(self.controller.settings.get("engine", ""))
        )
        backend = backends.get(active)
        eng_name = active
        if backend is None or eng_name == "None":
            for k, b in backends.items():
                if k != "None" and b is not None:
                    eng_name, backend = k, b
                    break
        if backend is None:
            return None
        combo_tgt = (
            str(self.btn_translate_lang.currentData() or "").strip()
            if hasattr(self, "btn_translate_lang")
            else ""
        )
        tgt_raw = combo_tgt or self._default_translate_target()
        return (eng_name, backend, tgt_raw)

    def _on_translate_clicked(self) -> None:
        if not self._entries:
            self.btn_translate.setChecked(False)
            return

        if self._showing_translated:
            self._showing_translated = False
            self.btn_translate.blockSignals(True)
            self.btn_translate.setChecked(False)
            self.btn_translate.blockSignals(False)
            self._refresh_icons()
            self._render_entries(self._entries)
            return

        info = self._resolve_translation_backend()
        if info is None:
            self.btn_translate.setChecked(False)
            return
        eng_name, backend, tgt_raw = info

        if self._translated_entries is not None:
            self._showing_translated = True
            self.btn_translate.blockSignals(True)
            self.btn_translate.setChecked(True)
            self.btn_translate.blockSignals(False)
            self._refresh_icons()
            self._render_entries(
                self._translated_entries,
                subtitle_suffix=f" · Translated → {tgt_raw.upper()}",
            )
            return

        src_norm = (
            self.controller.normalize_backend_language_code(eng_name, "auto")
            if hasattr(self.controller, "normalize_backend_language_code")
            else "auto"
        )
        tgt_norm = (
            self.controller.normalize_backend_language_code(eng_name, tgt_raw)
            if hasattr(self.controller, "normalize_backend_language_code")
            else tgt_raw
        )

        self._translate_req_id += 1
        req_id = self._translate_req_id
        self.btn_translate.setEnabled(False)
        self.lbl_subtitle.setText(f"Translating definitions to {tgt_raw.upper()}…")
        worker = _DictTranslateWorker(
            req_id,
            backend,
            list(self._entries),
            src_norm,
            tgt_norm,
        )
        worker.signals.finished.connect(self._on_translate_finished)
        worker.signals.error.connect(self._on_translate_error)
        QThreadPool.globalInstance().start(worker)

    @pyqtSlot(int, object)
    def _on_translate_finished(self, request_id: int, entries_obj: object) -> None:
        if request_id != self._translate_req_id:
            return
        self.btn_translate.setEnabled(True)
        translated: list[DictionaryEntry] = (
            [e for e in entries_obj if isinstance(e, DictionaryEntry)]
            if isinstance(entries_obj, list)
            else []
        )
        if not translated:
            self.btn_translate.setChecked(False)
            self._showing_translated = False
            self._refresh_icons()
            self._render_entries(self._entries)
            return

        self._translated_entries = translated
        self._showing_translated = True
        self.btn_translate.blockSignals(True)
        self.btn_translate.setChecked(True)
        self.btn_translate.blockSignals(False)
        self._refresh_icons()
        info = self._resolve_translation_backend()
        tgt_label = info[2].upper() if info is not None else "TARGET"
        self._render_entries(
            translated,
            subtitle_suffix=f" · Translated → {tgt_label}",
        )

    @pyqtSlot(int, str)
    def _on_translate_error(self, request_id: int, _error: str) -> None:
        if request_id != self._translate_req_id:
            return
        self.btn_translate.setEnabled(True)
        self.btn_translate.setChecked(False)
        self._showing_translated = False
        self._refresh_icons()
        self._render_entries(self._entries, subtitle_suffix=" · Translation failed")

    @pyqtSlot(int, str)
    def _on_lookup_error(self, request_id: int, error: str) -> None:
        if request_id != self._request_id:
            return
        self._clear_body()
        self.lbl_subtitle.setText("Lookup failed")
        lbl = QLabel(f"Could not fetch definition: {error}", self._body)
        lbl.setObjectName("DictDefText")
        lbl.setWordWrap(True)
        self._body_layout.addWidget(lbl)
        self._body_layout.addStretch(1)

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------

    def _on_pin_toggled(self, checked: bool) -> None:
        self._pinned = bool(checked)
        self._refresh_icons()

    def _open_source_url(self) -> None:
        if self._current_url:
            QDesktopServices.openUrl(QUrl(self._current_url))

    def _copy_definitions(self) -> None:
        displayed = (
            self._translated_entries
            if self._showing_translated and self._translated_entries
            else self._entries
        )
        if not displayed:
            text = self._current_word
        else:
            lines: list[str] = []
            for entry in displayed:
                header = entry.word
                if entry.phonetic:
                    header += f" ({entry.phonetic})"
                if entry.part_of_speech:
                    header += f" [{entry.part_of_speech}]"
                lines.append(header)
                for idx, sense in enumerate(entry.senses, start=1):
                    lines.append(f"  {idx}. {sense.definition}")
            text = "\n".join(lines)
        if not text:
            return
        try:
            pyperclip.copy(text)
        except Exception:
            cb = QApplication.clipboard()
            if cb is not None:
                cb.setText(text)
        self.btn_copy.setIcon(load_qta_icon("mdi6.check"))
        QTimer.singleShot(1200, self._reset_copy_icon)

    @pyqtSlot()
    def _reset_copy_icon(self) -> None:
        self.btn_copy.setIcon(load_qta_icon("mdi6.content-copy"))

    def _speak_word(self) -> None:
        word = self._current_word.strip()
        if not word:
            return
        settings = getattr(self.controller, "settings", None)
        get_pronunciation_player().speak(
            word,
            language=self._current_lang or "auto",
            audio_url=self._current_audio_url,
            settings=settings,
        )

    @pyqtSlot(str)
    def _on_playback_started(self, text: str) -> None:
        if self.isVisible() and text == self._current_word.strip():
            self._is_speaking = True
            self._refresh_icons()

    @pyqtSlot()
    @pyqtSlot(str)
    def _on_playback_finished(self, *_args: object) -> None:
        if self._is_speaking:
            self._is_speaking = False
            self._refresh_icons()

    def _make_anki_card(self) -> None:
        main = self.controller.main_window
        entries = self._translated_entries if self._showing_translated and self._translated_entries else self._entries
        word = self._current_word.strip()
        definition = ""
        if entries:
            entry = entries[0]
            word = (entry.word or word).strip()
            definition = next((sense.definition for sense in entry.senses if sense.definition.strip()), "")
        sentence = (
            extract_sentence_context(self._context_sentence, word)
            if self._context_sentence
            else ""
        )
        if main is not None and word:
            extra_kwargs: dict[str, Any] = {}
            if sentence:
                extra_kwargs["sentence"] = sentence
            if self._context_image is not None:
                extra_kwargs["image"] = self._context_image
            if self._context_image_path:
                extra_kwargs["image_path"] = self._context_image_path
            if self._context_tags:
                extra_kwargs["tags"] = self._context_tags
            if self._current_audio_url:
                extra_kwargs["audio_url"] = self._current_audio_url
            extra_kwargs["audio_language"] = self._current_lang or "auto"
            if main.save_translation_for_review(
                self,
                word,
                definition,
                as_card=True,
                **extra_kwargs,
            ):
                self.btn_make_card.setIcon(load_qta_icon("mdi6.check"))
                QTimer.singleShot(1200, self._reset_make_card_icon)

    @pyqtSlot()
    def _reset_make_card_icon(self) -> None:
        self.btn_make_card.setIcon(load_qta_icon("mdi6.cards-outline"))

    # ------------------------------------------------------------------
    # Positioning, Dragging, & Auto-Dismiss
    # ------------------------------------------------------------------

    def _position_near(self, pos: QPoint) -> None:
        screen = QApplication.screenAt(pos) or QApplication.primaryScreen()
        target_x = pos.x() + 12
        target_y = pos.y() + 18
        if screen is not None:
            avail = screen.availableGeometry()
            w = self.width()
            h = self.height()
            if target_x + w > avail.right() - 8:
                target_x = max(avail.left() + 8, pos.x() - w - 12)
            if target_y + h > avail.bottom() - 8:
                target_y = max(avail.top() + 8, pos.y() - h - 18)
            target_x = max(avail.left() + 8, min(target_x, avail.right() - w - 8))
            target_y = max(avail.top() + 8, min(target_y, avail.bottom() - h - 8))
        self.move(target_x, target_y)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            if self._header.geometry().contains(
                self._card.mapFrom(self, event.position().toPoint())
            ):
                self._drag_pos = (
                    event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                )
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if self._drag_pos is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        self._drag_pos = None
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # type: ignore[override]
        if event.key() == Qt.Key.Key_Escape:
            self.hide()
            event.accept()
            return
        super().keyPressEvent(event)

    def changeEvent(self, event: QEvent) -> None:  # type: ignore[override]
        super().changeEvent(event)
        if event.type() == QEvent.Type.ActivationChange and not self.isActiveWindow():
            if not self._pinned and self.isVisible():
                QTimer.singleShot(120, self._maybe_auto_hide)

    def has_open_menu(self) -> bool:
        """Return True while either inline language menu is open."""
        return self.btn_lookup_lang.has_open_menu() or self.btn_translate_lang.has_open_menu()

    def _maybe_auto_hide(self) -> None:
        if self._pinned or not self.isVisible() or self.isActiveWindow():
            return
        if self.has_open_menu():
            return
        if QApplication.activePopupWidget() is not None:
            return
        active_win = QApplication.activeWindow()
        if active_win is not None and (
            active_win is self or self.isAncestorOf(active_win)
        ):
            return
        self.hide()
