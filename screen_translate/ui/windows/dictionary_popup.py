"""Floating Dictionary popover window for instant word definitions."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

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
from PyQt6.QtGui import QCursor, QDesktopServices, QKeyEvent, QMouseEvent
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizeGrip,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    ComboBox,
    HyperlinkLabel,
    ToggleToolButton,
    TransparentToolButton,
    isDarkTheme,
    qconfig,
)

from screen_translate.core.dictionary import (
    DictionaryEntry,
    DictionarySense,
    lookup_dictionary,
    wiktionary_search_url,
)
from screen_translate.core.translation.base import TranslationBackend
from screen_translate.core.translation.proxy import build_translation_proxies
from screen_translate.ui.widgets.icons import load_primary_qta_icon, load_qta_icon

if TYPE_CHECKING:
    from screen_translate.ui.controller import AppController

logger = logging.getLogger(__name__)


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
                        senses=new_senses,
                        synonyms=list(entry.synonyms),
                        source_name=entry.source_name,
                        source_url=entry.source_url,
                    )
                )
            self.signals.finished.emit(self.request_id, cloned)
        except Exception as exc:
            self.signals.error.emit(self.request_id, str(exc))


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
        self._entries: list[DictionaryEntry] = []
        self._translated_entries: list[DictionaryEntry] | None = None
        self._showing_translated = False
        self._syncing_lang_combo = False
        self._last_setting_target: str | None = None

        self.setObjectName("DictionaryPopup")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMinimumSize(400, 170)
        self.resize(500, 320)

        self._build_ui()
        self._apply_theme_styles()
        qconfig.themeChanged.connect(self._apply_theme_styles)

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
        title_row.addWidget(self.lbl_word)
        title_row.addWidget(self.lbl_phonetic)
        title_row.addStretch(1)

        self.lbl_subtitle = QLabel("", self._header)
        self.lbl_subtitle.setObjectName("DictPopupSubtitle")
        title_col.addLayout(title_row)
        title_col.addWidget(self.lbl_subtitle)

        self.cb_translate_lang = ComboBox(self._header)
        self.cb_translate_lang.setFixedHeight(28)
        self.cb_translate_lang.setMinimumWidth(78)
        self.cb_translate_lang.setMaximumWidth(96)
        self.cb_translate_lang.setMaxVisibleItems(10)
        self.cb_translate_lang.setToolTip("Target language for translating definitions")
        self.cb_translate_lang.currentIndexChanged.connect(
            self._on_translate_lang_changed
        )

        self.btn_translate = ToggleToolButton(self._header)
        self.btn_translate.setFixedSize(28, 28)
        self.btn_translate.setIconSize(QSize(15, 15))
        self.btn_translate.setToolTip("Translate definitions into your target language")
        self.btn_translate.setEnabled(False)
        self.btn_translate.clicked.connect(self._on_translate_clicked)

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

        self._vsep = QFrame(self._header)
        self._vsep.setObjectName("DictPopupVSep")
        self._vsep.setFixedSize(1, 18)

        self.btn_close = TransparentToolButton(self._header)
        self.btn_close.setFixedSize(28, 28)
        self.btn_close.setIconSize(QSize(15, 15))
        self.btn_close.setToolTip("Close (Esc)")
        self.btn_close.clicked.connect(self.hide)

        header_layout.addLayout(title_col, 1)
        header_layout.addWidget(self.cb_translate_lang)
        header_layout.addWidget(self.btn_translate)
        header_layout.addWidget(self.btn_pin)
        header_layout.addWidget(self.btn_open_web)
        header_layout.addWidget(self.btn_copy)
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

        self._populate_translate_languages()
        self._refresh_icons()

    def _refresh_icons(self) -> None:
        if hasattr(self, "btn_translate"):
            self.btn_translate.setIcon(
                load_primary_qta_icon("mdi6.translate")
                if self._showing_translated
                else load_qta_icon("mdi6.translate")
            )
        self.btn_pin.setIcon(load_qta_icon("mdi6.pin" if self._pinned else "mdi6.pin-outline"))
        self.btn_open_web.setIcon(load_qta_icon("mdi6.open-in-new"))
        self.btn_copy.setIcon(load_qta_icon("mdi6.content-copy"))
        self.btn_close.setIcon(load_qta_icon("mdi6.close"))

    def _apply_theme_styles(self) -> None:
        dark = isDarkTheme()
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
    ) -> None:
        """Show the popup near *anchor_pos* and look up *word* off the GUI thread."""
        cleaned = word.strip()
        if not cleaned:
            return
        self._current_word = cleaned
        self._current_lang = language
        def_lang = "english"
        if hasattr(self.controller, "settings"):
            def_lang = str(
                self.controller.settings.get("dictionary_definition_lang", "native")
                or "native"
            )
        self._current_url = wiktionary_search_url(
            cleaned, language if def_lang == "native" else "en"
        )
        self._entries = []
        self._translated_entries = None
        self._showing_translated = False
        self._translate_req_id += 1
        self.btn_translate.blockSignals(True)
        self.btn_translate.setChecked(False)
        self.btn_translate.setEnabled(False)
        self.btn_translate.blockSignals(False)
        self._populate_translate_languages()
        self._refresh_icons()

        self.lbl_word.setText(cleaned)
        self.lbl_phonetic.hide()
        lang_hint = language.upper() if language and language != "auto" else "Auto"
        self.lbl_subtitle.setText(f"Looking up ({lang_hint})…")

        self._clear_body()
        loading_lbl = QLabel(f"Looking up “{cleaned}”…", self._body)
        loading_lbl.setObjectName("DictDefText")
        self._body_layout.addWidget(loading_lbl)
        self._body_layout.addStretch(1)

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
            language,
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
        self._entries = []
        self._translated_entries = None
        self._showing_translated = False

        self.lbl_word.setText("Dictionary")
        self.lbl_phonetic.hide()
        self.lbl_subtitle.setText("No Selection")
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
        base_sub = (
            f"{first.language} · {first.source_name}" if first.source_name else first.language
        )
        self.lbl_subtitle.setText(f"{base_sub}{subtitle_suffix}")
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

    def _populate_translate_languages(self) -> None:
        default_tgt = self._default_translate_target()
        prev_choice = (
            str(self.cb_translate_lang.currentData() or "").strip()
            if self.cb_translate_lang.count() > 0
            and self._last_setting_target == default_tgt
            else default_tgt
        )
        self._last_setting_target = default_tgt

        langs: list[str] = []
        info = self._resolve_translation_backend()
        if info is not None and hasattr(info[1], "available_languages"):
            try:
                langs = [
                    str(c).strip()
                    for c in info[1].available_languages()
                    if str(c).strip() and str(c).strip().lower() != "auto"
                ]
            except Exception:
                langs = []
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

        self._syncing_lang_combo = True
        try:
            self.cb_translate_lang.clear()
            for code in langs:
                self.cb_translate_lang.addItem(code.upper(), userData=code)
            idx = self.cb_translate_lang.findData(target_code)
            if idx < 0:
                lower = target_code.lower()
                for i in range(self.cb_translate_lang.count()):
                    if str(self.cb_translate_lang.itemData(i) or "").lower() == lower:
                        idx = i
                        break
            if idx >= 0:
                self.cb_translate_lang.setCurrentIndex(idx)
            self.cb_translate_lang.setEnabled(info is not None)
        finally:
            self._syncing_lang_combo = False

    def _on_translate_lang_changed(self, _index: int) -> None:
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
            str(self.cb_translate_lang.currentData() or "").strip()
            if hasattr(self, "cb_translate_lang")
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
        QTimer.singleShot(
            1200,
            lambda: self.btn_copy.setIcon(load_qta_icon("mdi6.content-copy")),
        )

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

    def _maybe_auto_hide(self) -> None:
        if self._pinned or not self.isVisible() or self.isActiveWindow():
            return
        if QApplication.activePopupWidget() is not None:
            return
        active_win = QApplication.activeWindow()
        if active_win is not None and (
            active_win is self or self.isAncestorOf(active_win)
        ):
            return
        self.hide()
