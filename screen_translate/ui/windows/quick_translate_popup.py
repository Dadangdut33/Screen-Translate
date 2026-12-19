"""QTranslate-style floating popup window for instant selected-text translation."""

from __future__ import annotations

import logging
import math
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
    pyqtSignal,
    pyqtSlot,
)
from PyQt6.QtGui import QCursor, QKeyEvent, QMouseEvent, QResizeEvent, QShowEvent
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizeGrip,
    QSizePolicy,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    ComboBox,
    TransparentPushButton,
    TransparentToolButton,
    isDarkTheme,
    qconfig,
)

from screen_translate.core.history import append_history
from screen_translate.core.translation.base import TranslationBackend
from screen_translate.ui.widgets.dictionary_text_edit import DictionaryTextEdit
from screen_translate.ui.widgets.icons import load_qta_icon
from screen_translate.ui.widgets.language_flags import language_flag_icon
from screen_translate.ui.widgets.smooth_scroll import attach_wheel_scroller
from screen_translate.ui.widgets.suggestion_combo import SuggestionComboBox

if TYPE_CHECKING:
    from screen_translate.ui.controller import AppController

logger = logging.getLogger(__name__)


def _friendly_engine_name(backend_name: str) -> str:
    """Return a clean display name for a translation backend key."""
    if backend_name == "None":
        return "None (No Translation)"
    if backend_name.startswith("translators-"):
        provider = backend_name.removeprefix("translators-").replace("_", " ").strip()
        special = {
            "google": "Google Translate",
            "bing": "Bing Translator",
            "deepl": "DeepL",
            "yandex": "Yandex Translate",
            "baidu": "Baidu Translate",
            "papago": "Papago",
            "alibaba": "Alibaba Translate",
            "caiyun": "Caiyun",
            "sogou": "Sogou",
            "tencent": "Tencent",
            "youdao": "Youdao",
            "iciba": "iCIBA",
            "reverso": "Reverso",
            "lingvanex": "LingvaNex",
            "argos": "Argos",
            "mymemory": "MyMemory",
            "modernmt": "ModernMT",
        }
        return special.get(provider.lower(), provider.title())
    return backend_name


class _QuickTranslateSignals(QObject):
    finished = pyqtSignal(int, str)
    error = pyqtSignal(int, str)


class _QuickTranslateWorker(QRunnable):
    """Translate text off the GUI thread for the Quick Translate popup."""

    def __init__(
        self,
        request_id: int,
        backend: TranslationBackend,
        text: str,
        source_lang: str,
        target_lang: str,
    ) -> None:
        super().__init__()
        self.request_id = request_id
        self.backend = backend
        self.text = text
        self.source_lang = source_lang
        self.target_lang = target_lang
        self.signals = _QuickTranslateSignals()
        self.setAutoDelete(True)

    @pyqtSlot()
    def run(self) -> None:
        try:
            result = self.backend.translate(
                self.text,
                self.source_lang,
                self.target_lang,
            )
            self.signals.finished.emit(self.request_id, str(result))
        except Exception as exc:
            self.signals.error.emit(self.request_id, str(exc))


class _QuickDictionaryView(DictionaryTextEdit):
    """Read-only transparent DictionaryTextEdit sized to its content inside QuickTranslatePopup."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setReadOnly(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.viewport().setAutoFillBackground(False)
        self.document().setDocumentMargin(0)
        doc_layout = self.document().documentLayout()
        if doc_layout is not None:
            doc_layout.documentSizeChanged.connect(lambda _sz: self._sync_document_height())
        self._sync_document_height()

    def text(self) -> str:
        """Return plain text content (QLabel-compatible helper)."""
        return self.toPlainText()

    def setText(self, text: str) -> None:
        """Set plain text content and refit height (QLabel-compatible helper)."""
        self.setPlainText(text)
        self._sync_document_height()

    def selectedText(self) -> str:
        """Return currently selected text (QLabel-compatible helper)."""
        return self.textCursor().selectedText()

    def wordWrap(self) -> bool:
        """Return True when lines wrap to widget width."""
        return self.lineWrapMode() != QTextEdit.LineWrapMode.NoWrap

    def setWordWrap(self, enabled: bool) -> None:
        """Switch between WidgetWidth wrapping and NoWrap."""
        target = QTextEdit.LineWrapMode.WidgetWidth if enabled else QTextEdit.LineWrapMode.NoWrap
        if self.lineWrapMode() != target:
            self.setLineWrapMode(target)
        self._sync_document_height()

    def _sync_document_height(self) -> None:
        doc = self.document()
        if doc is None:
            return
        if self.lineWrapMode() == QTextEdit.LineWrapMode.WidgetWidth:
            vw = self.viewport().width()
            if vw > 0:
                doc.setTextWidth(float(vw))
            target_min_w = 0
        else:
            doc.setTextWidth(-1)
            target_min_w = max(0, math.ceil(doc.idealWidth()) + 8)
        if self.minimumWidth() != target_min_w:
            self.setMinimumWidth(target_min_w)

        margins = self.contentsMargins()
        doc_h = math.ceil(doc.size().height())
        line_h = self.fontMetrics().lineSpacing()
        target_h = max(line_h + margins.top() + margins.bottom() + 2, doc_h + margins.top() + margins.bottom() + 4)
        if self.minimumHeight() != target_h or self.maximumHeight() != target_h:
            self.setMinimumHeight(target_h)
            self.setMaximumHeight(target_h)

    def resizeEvent(self, event: QResizeEvent | None) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        self._sync_document_height()


class QuickTranslatePopup(QWidget):
    """Compact, frameless QTranslate-style popup for translating selected text.

    Features:
    - Top bar with source/target language dropdowns, swap, pin, send-to-main,
      copy, and close controls.
    - Draggable header bar and bottom-right resize grip.
    - Engine selector dropdown inside the result card for instant re-translation.
    - Auto-dismisses when clicking outside unless pinned.
    """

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
        self._source_text = ""
        self._translated_text = ""
        self._last_cached_key: tuple[str, str, str, str] | None = None
        self._request_cache_key: tuple[str, str, str, str] | None = None
        self._last_cached_source: str = ""
        self._last_cached_result: str = ""
        self._request_id = 0
        self._lang_request_id = 0
        self._engines_dirty = False
        self._syncing_combos = False
        self._last_lang_pair: tuple[str, str] = ("", "")
        self._show_original = False
        self._wrap_text = (
            bool(self.controller.settings.get("quick_translate_wrap_text", True))
            if hasattr(self.controller, "settings")
            else True
        )

        self.setObjectName("QuickTranslatePopup")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMinimumSize(380, 155)
        self.resize(520, 210)

        self._build_ui()
        self._apply_theme_styles()
        qconfig.themeChanged.connect(self._apply_theme_styles)
        if hasattr(self.controller, "translation_backends_reloaded"):
            self.controller.translation_backends_reloaded.connect(
                self._on_translation_backends_reloaded
            )

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)
        outer.setSpacing(0)

        self._card = QFrame(self)
        self._card.setObjectName("QuickTranslateCard")
        outer.addWidget(self._card)

        card_layout = QVBoxLayout(self._card)
        card_layout.setContentsMargins(0, 0, 0, 0)
        card_layout.setSpacing(0)

        # --- Top Header Bar (draggable) ---
        self._header = QWidget(self._card)
        self._header.setObjectName("QuickTranslateHeader")
        header_layout = QHBoxLayout(self._header)
        header_layout.setContentsMargins(10, 8, 8, 8)
        header_layout.setSpacing(6)

        self.cb_source = SuggestionComboBox(self._header)
        self.cb_source.set_compact_mode(True)
        self.cb_source.setMinimumWidth(80)
        self.cb_source.setMaximumWidth(108)
        self.cb_source.setFixedHeight(30)
        self.cb_source.setMaxVisibleItems(10)
        self.cb_source.setPlaceholderText("Source")
        self.cb_source.setToolTip("Source language (type to search)")
        self.cb_source.currentIndexChanged.connect(self._on_language_changed)
        self.cb_source.committed.connect(self._on_language_changed)

        self.btn_swap = TransparentToolButton(self._header)
        self.btn_swap.setFixedSize(28, 28)
        self.btn_swap.setIconSize(QSize(15, 15))
        self.btn_swap.setToolTip("Swap source and target languages")
        self.btn_swap.clicked.connect(self._swap_languages)

        self.cb_target = SuggestionComboBox(self._header)
        self.cb_target.set_compact_mode(True)
        self.cb_target.setMinimumWidth(80)
        self.cb_target.setMaximumWidth(108)
        self.cb_target.setFixedHeight(30)
        self.cb_target.setMaxVisibleItems(10)
        self.cb_target.setPlaceholderText("Target")
        self.cb_target.setToolTip("Target language (type to search)")
        self.cb_target.currentIndexChanged.connect(self._on_language_changed)
        self.cb_target.committed.connect(self._on_language_changed)

        self.btn_define = TransparentToolButton(self._header)
        self.btn_define.setFixedSize(28, 28)
        self.btn_define.setIconSize(QSize(15, 15))
        self.btn_define.setToolTip("Look up in Dictionary")
        self.btn_define.clicked.connect(self._open_dictionary)

        self.btn_wrap = TransparentToolButton(self._header)
        self.btn_wrap.setCheckable(True)
        self.btn_wrap.setFixedSize(28, 28)
        self.btn_wrap.setIconSize(QSize(15, 15))
        self.btn_wrap.setChecked(self._wrap_text)
        self.btn_wrap.toggled.connect(self._on_wrap_toggled)

        self.btn_pin = TransparentToolButton(self._header)
        self.btn_pin.setCheckable(True)
        self.btn_pin.setFixedSize(28, 28)
        self.btn_pin.setIconSize(QSize(15, 15))
        self.btn_pin.setToolTip("Pin popup (keep open when clicking outside)")
        self.btn_pin.toggled.connect(self._on_pin_toggled)

        self.btn_send_main = TransparentToolButton(self._header)
        self.btn_send_main.setFixedSize(28, 28)
        self.btn_send_main.setIconSize(QSize(15, 15))
        self.btn_send_main.setToolTip("Open in Main Window")
        self.btn_send_main.clicked.connect(self._send_to_main_window)

        self.btn_copy = TransparentToolButton(self._header)
        self.btn_copy.setFixedSize(28, 28)
        self.btn_copy.setIconSize(QSize(15, 15))
        self.btn_copy.setToolTip("Copy translation")
        self.btn_copy.clicked.connect(self._copy_translation)

        self._vsep = QFrame(self._header)
        self._vsep.setObjectName("QuickTranslateVSep")
        self._vsep.setFixedSize(1, 18)

        self.btn_close = TransparentToolButton(self._header)
        self.btn_close.setFixedSize(28, 28)
        self.btn_close.setIconSize(QSize(15, 15))
        self.btn_close.setToolTip("Close (Esc)")
        self.btn_close.clicked.connect(self.hide)

        header_layout.addWidget(self.cb_source)
        header_layout.addWidget(self.btn_swap)
        header_layout.addWidget(self.cb_target)
        header_layout.addStretch(1)
        header_layout.addWidget(self.btn_define)
        header_layout.addWidget(self.btn_wrap)
        header_layout.addWidget(self.btn_pin)
        header_layout.addWidget(self.btn_send_main)
        header_layout.addWidget(self.btn_copy)
        header_layout.addWidget(self._vsep)
        header_layout.addWidget(self.btn_close)

        card_layout.addWidget(self._header)

        # --- Horizontal Divider ---
        self._hsep = QFrame(self._card)
        self._hsep.setObjectName("QuickTranslateHSep")
        self._hsep.setFixedHeight(1)
        card_layout.addWidget(self._hsep)

        # --- Scrollable Body ---
        self._scroll = QScrollArea(self._card)
        self._scroll.setObjectName("QuickTranslateScroll")
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        attach_wheel_scroller(self._scroll)

        body_container = QWidget(self._scroll)
        body_container.setObjectName("QuickTranslateBody")
        body_outer = QHBoxLayout(body_container)
        body_outer.setContentsMargins(12, 12, 12, 12)
        body_outer.setSpacing(12)

        # Left accent vertical bar (QTranslate style)
        self._accent_bar = QFrame(body_container)
        self._accent_bar.setObjectName("QuickTranslateAccentBar")
        self._accent_bar.setFixedWidth(3)
        self._accent_bar.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding
        )
        body_outer.addWidget(self._accent_bar)

        content_col = QVBoxLayout()
        content_col.setContentsMargins(0, 0, 0, 0)
        content_col.setSpacing(8)

        # Engine selector row
        engine_row = QHBoxLayout()
        engine_row.setContentsMargins(0, 0, 0, 0)
        engine_row.setSpacing(8)

        self._lbl_engine = QLabel("Engine", body_container)
        self._lbl_engine.setObjectName("QuickTranslateFieldLabel")

        self.cb_engine = ComboBox(body_container)
        self.cb_engine.setMinimumWidth(160)
        self.cb_engine.setMaximumWidth(260)
        self.cb_engine.setFixedHeight(28)
        self.cb_engine.setMaxVisibleItems(10)
        self.cb_engine.setToolTip("Switch translation engine and re-translate")
        self.cb_engine.currentIndexChanged.connect(self._on_engine_changed)

        self.lbl_status = QLabel("", body_container)
        self.lbl_status.setObjectName("QuickTranslateBadge")
        self.lbl_status.hide()

        self.btn_toggle_original = TransparentPushButton("Show Original", body_container)
        self.btn_toggle_original.setFixedHeight(26)
        self.btn_toggle_original.setIconSize(QSize(14, 14))
        self.btn_toggle_original.setToolTip("Show original selected text")
        self.btn_toggle_original.clicked.connect(self._toggle_original_preview)

        self.btn_save = TransparentPushButton("Make card…", body_container)
        self.btn_save.setFixedHeight(26)
        self.btn_save.setToolTip("Make an Anki card from this translation")
        self.btn_save.setEnabled(False)
        self.btn_save.clicked.connect(self._show_review_menu)

        engine_row.addWidget(self._lbl_engine)
        engine_row.addWidget(self.cb_engine)
        engine_row.addWidget(self.lbl_status)
        engine_row.addStretch(1)
        engine_row.addWidget(self.btn_toggle_original)
        engine_row.addWidget(self.btn_save)
        content_col.addLayout(engine_row)

        # Translated text output
        self.lbl_result = _QuickDictionaryView(body_container)
        self.lbl_result.setObjectName("QuickTranslateResult")
        self.lbl_result.setWordWrap(True)
        self.lbl_result.word_clicked.connect(self._on_result_word_clicked)
        content_col.addWidget(self.lbl_result)

        # Optional collapsible original text preview
        self.lbl_original = _QuickDictionaryView(body_container)
        self.lbl_original.setObjectName("QuickTranslateOriginal")
        self.lbl_original.setWordWrap(True)
        self.lbl_original.word_clicked.connect(self._on_original_word_clicked)
        self.lbl_original.hide()
        content_col.addWidget(self.lbl_original)
        content_col.addStretch(1)

        dict_on = (
            self.controller.dictionary_hover_mode()
            if hasattr(self.controller, "dictionary_hover_mode")
            else (
                bool(self.controller.settings.get("dictionary_hover_mode", True))
                if hasattr(self.controller, "settings")
                else True
            )
        )
        self.sync_dictionary_hover_mode(dict_on)

        body_outer.addLayout(content_col, 1)
        self._scroll.setWidget(body_container)
        card_layout.addWidget(self._scroll, 1)

        # Bottom-right resize grip
        grip_row = QHBoxLayout()
        grip_row.setContentsMargins(0, 0, 2, 2)
        grip_row.addStretch(1)
        self._size_grip = QSizeGrip(self._card)
        self._size_grip.setFixedSize(14, 14)
        grip_row.addWidget(self._size_grip)
        card_layout.addLayout(grip_row)

        self._apply_wrap_mode()
        self._refresh_icons()

    def _apply_wrap_mode(self) -> None:
        self.lbl_result.setWordWrap(self._wrap_text)
        self.lbl_original.setWordWrap(self._wrap_text)
        self._scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
            if self._wrap_text
            else Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )

    def _refresh_icons(self) -> None:
        self.btn_swap.setIcon(load_qta_icon("mdi6.swap-horizontal"))
        self.btn_define.setIcon(load_qta_icon("mdi6.book-open-page-variant-outline"))
        self.btn_wrap.setIcon(
            load_qta_icon("mdi6.wrap" if self._wrap_text else "mdi6.wrap-disabled")
        )
        self.btn_wrap.setToolTip("Wrap text (On)" if self._wrap_text else "Wrap text (Off)")
        self.btn_pin.setIcon(
            load_qta_icon("mdi6.pin" if self._pinned else "mdi6.pin-outline")
        )
        self.btn_send_main.setIcon(load_qta_icon("mdi6.open-in-new"))
        self.btn_copy.setIcon(load_qta_icon("mdi6.content-copy"))
        self.btn_close.setIcon(load_qta_icon("mdi6.close"))
        self.btn_toggle_original.setText(
            "Hide Original" if self._show_original else "Show Original"
        )
        self.btn_toggle_original.setToolTip(
            "Hide original selected text"
            if self._show_original
            else "Show original selected text"
        )
        self.btn_toggle_original.setIcon(
            load_qta_icon("mdi6.chevron-up" if self._show_original else "mdi6.chevron-down")
        )

    def _apply_theme_styles(self) -> None:
        dark = isDarkTheme()
        if dark:
            card_bg = "#141414"
            card_border = "#2e2e2e"
            sep_color = "#262626"
            accent_bar = "#c9a24b"
            result_fg = "#e8e4dc"
            muted_fg = "#8f8a82"
            scroll_handle = "#444444"
        else:
            card_bg = "#fbfbfb"
            card_border = "#d6d6d6"
            sep_color = "#e4e4e4"
            accent_bar = "#b5892b"
            result_fg = "#1c1c1c"
            muted_fg = "#6b6b6b"
            scroll_handle = "#c4c4c4"

        self.setStyleSheet(
            f"""
            QFrame#QuickTranslateCard {{
                background-color: {card_bg};
                border: 1px solid {card_border};
                border-radius: 10px;
            }}
            QFrame#QuickTranslateHSep, QFrame#QuickTranslateVSep {{
                background-color: {sep_color};
                border: none;
            }}
            QFrame#QuickTranslateAccentBar {{
                background-color: {accent_bar};
                border-radius: 1px;
            }}
            QScrollArea#QuickTranslateScroll, QWidget#QuickTranslateBody {{
                background: transparent;
                border: none;
            }}
            QTextEdit#QuickTranslateResult {{
                color: {result_fg};
                font-size: 14px;
                background: transparent;
                border: none;
                padding: 0px;
            }}
            QLabel#QuickTranslateBadge, QLabel#QuickTranslateFieldLabel {{
                color: {muted_fg};
                font-size: 12px;
                background: transparent;
            }}
            QTextEdit#QuickTranslateOriginal {{
                color: {muted_fg};
                font-size: 12px;
                padding-top: 6px;
                border: none;
                border-top: 1px solid {sep_color};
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
            QScrollBar:horizontal {{
                background: transparent;
                height: 6px;
                margin: 0 4px 2px 4px;
            }}
            QScrollBar::handle:horizontal {{
                background: {scroll_handle};
                border-radius: 3px;
                min-width: 24px;
            }}
            QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
                width: 0px;
            }}
            """
        )
        self._refresh_icons()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def _translation_cache_key(self) -> tuple[str, str, str, str]:
        engine_name = str(
            self.cb_engine.currentData() or self.controller.active_backend_name()
        )
        src_code = str(self.cb_source.currentData() or "auto")
        tgt_code = str(self.cb_target.currentData() or "en")
        return (self._source_text, engine_name, src_code, tgt_code)

    def show_for_text(
        self,
        text: str,
        *,
        anchor_pos: QPoint | None = None,
        source_lang: str | None = None,
        target_lang: str | None = None,
        engine: str | None = None,
        fallback_to_previous: bool = False,
    ) -> None:
        """Display the popup near *anchor_pos* and translate *text* asynchronously."""
        cleaned = text.strip()
        if not cleaned and fallback_to_previous and self._last_cached_source:
            cleaned = self._last_cached_source
        self._source_text = cleaned
        self._translated_text = ""
        self.btn_save.setEnabled(bool(cleaned))
        self._engines_dirty = False
        self._refresh_engines_and_languages(
            preferred_engine=engine,
            preferred_source=source_lang,
            preferred_target=target_lang,
            prefer_settings=not fallback_to_previous,
        )
        self._update_original_label()
        self._position_near(anchor_pos or QCursor.pos())
        self.show()
        self.raise_()
        self.activateWindow()

        if not self._source_text:
            self._set_status("No Selection")
            self.lbl_result.setText(
                "No selected text was captured. Highlight text in any application and press the shortcut again."
            )
            return

        if (
            self._last_cached_result
            and self._last_cached_key == self._translation_cache_key()
        ):
            self._request_id += 1
            self._translated_text = self._last_cached_result
            self._set_status("")
            self.lbl_result.setText(self._translated_text)
            return

        self._trigger_translation()

    def show_empty_hint(self, message: str, *, anchor_pos: QPoint | None = None) -> None:
        """Show the popup with a short informational message."""
        self._request_id += 1
        self._source_text = ""
        self._translated_text = ""
        self.btn_save.setEnabled(False)
        self._refresh_engines_and_languages()
        self._update_original_label()
        self._set_status("Info")
        self.lbl_result.setText(message)
        self._position_near(anchor_pos or QCursor.pos())
        self.show()
        self.raise_()
        self.activateWindow()

    def _set_status(self, text: str) -> None:
        cleaned = text.strip()
        self.lbl_status.setText(cleaned)
        self.lbl_status.setVisible(bool(cleaned))

    # ------------------------------------------------------------------
    # Engine & Language Population
    # ------------------------------------------------------------------

    def _resolve_controller_engine(self) -> str:
        """Return the active engine, or remembered engine when OCR-only mode is enabled."""
        if hasattr(self.controller, "preferred_translation_backend_name"):
            resolved = str(self.controller.preferred_translation_backend_name() or "").strip()
            if resolved and resolved != "None":
                return resolved
        active = str(self.controller.active_backend_name() or "").strip()
        if active and active != "None":
            return active
        remembered = str(self.controller.settings.get("last_translation_engine", "")).strip()
        if remembered and remembered != "None":
            return remembered
        for name in self.controller.available_backend_names():
            if name and name != "None":
                return name
        return ""

    def _refresh_engines_and_languages(
        self,
        *,
        preferred_engine: str | None = None,
        preferred_source: str | None = None,
        preferred_target: str | None = None,
        prefer_settings: bool = False,
    ) -> None:
        self._syncing_combos = True
        try:
            active_engine = (
                preferred_engine
                if preferred_engine and preferred_engine != "None"
                else self._resolve_controller_engine()
            )
            backend_names = [
                name
                for name in self.controller.available_backend_names()
                if name != "None"
            ]
            if not backend_names and active_engine and active_engine != "None":
                backend_names = [active_engine]

            self.cb_engine.clear()
            for name in backend_names:
                self.cb_engine.addItem(
                    _friendly_engine_name(name),
                    icon=load_qta_icon("mdi6.translate"),
                    userData=name,
                )
            eng_idx = self.cb_engine.findData(active_engine)
            if eng_idx < 0 and self.cb_engine.count() > 0:
                eng_idx = 0
            if eng_idx >= 0:
                self.cb_engine.setCurrentIndex(eng_idx)

            self._populate_languages_for_current_engine(
                preferred_source=preferred_source,
                preferred_target=preferred_target,
                prefer_settings=prefer_settings,
            )
        finally:
            self._syncing_combos = False

    def showEvent(self, event: QShowEvent | None) -> None:  # type: ignore[override]
        super().showEvent(event)
        if self._engines_dirty:
            self._engines_dirty = False
            self._refresh_engines_and_languages()

    @pyqtSlot()
    def _on_translation_backends_reloaded(self) -> None:
        if not self.isVisible():
            self._engines_dirty = True
            return
        self._engines_dirty = False
        self._refresh_engines_and_languages()

    def _populate_languages_for_current_engine(
        self,
        *,
        preferred_source: str | None = None,
        preferred_target: str | None = None,
        prefer_settings: bool = False,
    ) -> None:
        engine_name = str(self.cb_engine.currentData() or self._resolve_controller_engine())
        backend = self.controller._backends.get(engine_name)
        if prefer_settings:
            src_code = (
                preferred_source
                or str(self.controller.settings.get("sourceLang", "") or "")
                or str(self.cb_source.currentData() or "auto")
            )
            tgt_code = (
                preferred_target
                or str(self.controller.settings.get("targetLang", "") or "")
                or str(self.cb_target.currentData() or "en")
            )
        else:
            src_code = (
                preferred_source
                or str(self.cb_source.currentData() or "")
                or str(self.controller.settings.get("sourceLang", "auto"))
            )
            tgt_code = (
                preferred_target
                or str(self.cb_target.currentData() or "")
                or str(self.controller.settings.get("targetLang", "en"))
            )

        fallback_langs = ["auto", "en", "es", "fr", "de", "ja", "ko", "zh-CN", "id"]
        has_cached_fn = getattr(backend, "has_cached_languages", None)
        if backend is not None and callable(has_cached_fn) and not has_cached_fn():
            self._apply_language_lists(
                fallback_langs,
                [c for c in fallback_langs if c != "auto"],
                backend=backend,
                src_code=src_code,
                tgt_code=tgt_code,
            )
            self._lang_request_id += 1
            req_id = self._lang_request_id
            from screen_translate.ui.pages.main_window import _LanguageLoadWorker

            worker = _LanguageLoadWorker(req_id, backend, src_code or "auto")
            worker.signals.finished.connect(self._on_async_languages_loaded)
            pool = QThreadPool.globalInstance()
            if pool is not None:
                pool.start(worker)
            return

        langs: list[str] = []
        if backend is not None and hasattr(backend, "available_languages"):
            try:
                langs = list(backend.available_languages())
            except Exception:
                langs = []
        if not langs:
            langs = fallback_langs

        targets = [code for code in langs if code.lower() != "auto"] or list(langs)
        self._apply_language_lists(
            langs,
            targets,
            backend=backend,
            src_code=src_code,
            tgt_code=tgt_code,
        )

    @pyqtSlot(int, object, object, bool)
    def _on_async_languages_loaded(
        self, request_id: int, langs_obj: object, targets_obj: object, _target_only: bool
    ) -> None:
        if request_id != self._lang_request_id:
            return
        langs = list(langs_obj) if isinstance(langs_obj, list) else []
        targets = list(targets_obj) if isinstance(targets_obj, list) else []
        if not langs:
            return
        engine_name = str(self.cb_engine.currentData() or self._resolve_controller_engine())
        backend = self.controller._backends.get(engine_name)
        src_code = str(self.cb_source.currentData() or self.controller.settings.get("sourceLang", "auto"))
        tgt_code = str(self.cb_target.currentData() or self.controller.settings.get("targetLang", "en"))
        self._apply_language_lists(
            langs,
            targets or [c for c in langs if c.lower() != "auto"] or list(langs),
            backend=backend,
            src_code=src_code,
            tgt_code=tgt_code,
        )

    def _apply_language_lists(
        self,
        langs: list[str],
        targets: list[str],
        *,
        backend: object,
        src_code: str,
        tgt_code: str,
    ) -> None:
        from screen_translate.ui.pages.main_window import (
            format_language_label,
            sort_language_codes,
        )

        has_settings = hasattr(self.controller, "settings")
        show_flags = (
            True
            if not has_settings
            else bool(self.controller.settings.get("show_language_flags", True))
        )
        show_codes = (
            True
            if not has_settings
            else bool(self.controller.settings.get("show_source_language_codes", True))
        )

        self.cb_source.clear()
        for code in sort_language_codes(langs, backend=backend, keep_auto_first=True):
            label = format_language_label(code, backend=backend, prefix_code=show_codes)
            self.cb_source.addItem(
                label,
                icon=language_flag_icon(code) if show_flags else None,
                userData=code,
            )
        self.cb_source.refresh_completer()
        src_idx = self._find_lang_index(self.cb_source, src_code)
        if src_idx < 0 and self.cb_source.count() > 0:
            src_idx = 0
        if src_idx >= 0:
            self.cb_source.setCurrentIndex(src_idx)

        self.cb_target.clear()
        for code in sort_language_codes(targets, backend=backend, keep_auto_first=False):
            label = format_language_label(code, backend=backend, prefix_code=show_codes)
            self.cb_target.addItem(
                label,
                icon=language_flag_icon(code) if show_flags else None,
                userData=code,
            )
        self.cb_target.refresh_completer()
        tgt_idx = self._find_lang_index(self.cb_target, tgt_code)
        if tgt_idx < 0 and self.cb_target.count() > 0:
            tgt_idx = 0
        if tgt_idx >= 0:
            self.cb_target.setCurrentIndex(tgt_idx)
        self._last_lang_pair = (
            str(self.cb_source.currentData() or ""),
            str(self.cb_target.currentData() or ""),
        )

    @staticmethod
    def _find_lang_index(combo: ComboBox | SuggestionComboBox, code: str) -> int:
        idx = combo.findData(code)
        if idx >= 0:
            return idx
        lowered = code.strip().lower()
        for i in range(combo.count()):
            data = str(combo.itemData(i) or "").strip().lower()
            if data == lowered:
                return i
        return -1

    # ------------------------------------------------------------------
    # Translation Execution
    # ------------------------------------------------------------------

    def _trigger_translation(self) -> None:
        if not self._source_text:
            return
        self._request_id += 1
        req_id = self._request_id
        self._translated_text = ""
        engine_name = str(self.cb_engine.currentData() or self._resolve_controller_engine())
        backend = self.controller._backends.get(engine_name)
        if backend is None:
            self._set_status("Unavailable")
            self.lbl_result.setText(
                f"Translation engine '{_friendly_engine_name(engine_name)}' is not ready yet."
            )
            return

        src_raw = str(self.cb_source.currentData() or "auto")
        tgt_raw = str(self.cb_target.currentData() or "en")
        src = self.controller.normalize_backend_language_code(engine_name, src_raw)
        tgt = self.controller.normalize_backend_language_code(engine_name, tgt_raw)

        self._set_status("Translating…")
        self.lbl_result.setText("Translating selected text…")

        self._request_cache_key = self._translation_cache_key()
        worker = _QuickTranslateWorker(req_id, backend, self._source_text, src, tgt)
        worker.signals.finished.connect(self._on_translation_finished)
        worker.signals.error.connect(self._on_translation_error)
        QThreadPool.globalInstance().start(worker)

    @pyqtSlot(int, str)
    def _on_translation_finished(self, request_id: int, translated: str) -> None:
        if request_id != self._request_id:
            return
        self._translated_text = translated.strip()
        self._set_status("")
        self.lbl_result.setText(self._translated_text or "(Empty translation)")

        if self._translated_text:
            self._last_cached_key = self._request_cache_key
            self._last_cached_source = self._source_text
            self._last_cached_result = self._translated_text
            self.controller._last_translated_text = self._translated_text
            if bool(self.controller.settings.get("auto_copy_translated", False)):
                try:
                    pyperclip.copy(self._translated_text)
                except Exception:
                    pass
            if bool(self.controller.settings.get("save_history", True)):
                try:
                    append_history(
                        {
                            "from": str(self.cb_source.currentData() or "auto"),
                            "to": str(self.cb_target.currentData() or "en"),
                            "query": self._source_text,
                            "result": self._translated_text,
                            "engine": str(self.cb_engine.currentData() or ""),
                        }
                    )
                    if self.controller.history_window is not None:
                        self.controller.history_window._load()
                except Exception:
                    logger.debug("Could not append quick translate history", exc_info=True)

    @pyqtSlot(int, str)
    def _on_translation_error(self, request_id: int, error: str) -> None:
        if request_id != self._request_id:
            return
        self._set_status("Error")
        self.lbl_result.setText(f"Translation failed: {error}")

    def _show_review_menu(self) -> None:
        main = self.controller.main_window
        if main is None or not self._source_text:
            return
        source, target = self._source_text, self._translated_text
        languages = (str(self.cb_source.currentData() or "auto"), str(self.cb_target.currentData() or "en"))
        main.save_translation_for_review(self, source, target, as_card=True, languages=languages)

    # ------------------------------------------------------------------
    # Actions & Signals
    # ------------------------------------------------------------------

    def _sync_other_windows(self) -> None:
        mw = getattr(self.controller, "main_window", None)
        if mw is not None and hasattr(mw, "_restore_state"):
            mw._restore_state()
        cw = getattr(self.controller, "capture_window", None)
        if cw is not None and hasattr(cw, "refresh_appearance"):
            cw.refresh_appearance()

    def _persist_language_selection(self, *, sync_windows: bool = True) -> None:
        src = str(self.cb_source.currentData() or "").strip()
        tgt = str(self.cb_target.currentData() or "").strip()
        if src:
            self.controller.settings.set("sourceLang", src)
        if tgt:
            self.controller.settings.set("targetLang", tgt)
        if sync_windows:
            self._sync_other_windows()

    def _on_language_changed(self, _index: int) -> None:
        if self._syncing_combos:
            return
        pair = (
            str(self.cb_source.currentData() or ""),
            str(self.cb_target.currentData() or ""),
        )
        if pair == self._last_lang_pair:
            return
        self._last_lang_pair = pair
        self._persist_language_selection()
        self.activateWindow()
        if self._source_text:
            self._trigger_translation()

    def _on_engine_changed(self, _index: int) -> None:
        if self._syncing_combos:
            return
        self.activateWindow()
        self._syncing_combos = True
        try:
            self._populate_languages_for_current_engine()
        finally:
            self._syncing_combos = False
        eng = str(self.cb_engine.currentData() or "").strip()
        if eng and eng != "None":
            self.controller.settings.set("last_translation_engine", eng)
            is_disabled = (
                self.controller.is_translation_disabled()
                if hasattr(self.controller, "is_translation_disabled")
                else (self.controller.active_backend_name() == "None")
            )
            if not is_disabled and hasattr(self.controller, "set_active_backend"):
                self.controller.set_active_backend(eng)
        self._persist_language_selection()
        if self._source_text:
            self._trigger_translation()

    def _swap_languages(self) -> None:
        src = str(self.cb_source.currentData() or "")
        tgt = str(self.cb_target.currentData() or "")
        if not tgt:
            return
        self._syncing_combos = True
        try:
            new_src_idx = self._find_lang_index(self.cb_source, tgt)
            if new_src_idx >= 0:
                self.cb_source.setCurrentIndex(new_src_idx)
            if src and src.lower() != "auto":
                new_tgt_idx = self._find_lang_index(self.cb_target, src)
                if new_tgt_idx >= 0:
                    self.cb_target.setCurrentIndex(new_tgt_idx)
        finally:
            self._syncing_combos = False
        self._persist_language_selection()
        if self._source_text:
            self._trigger_translation()

    def sync_dictionary_hover_mode(self, enabled: bool) -> None:
        """Keep result and original views synced with global dictionary hover mode."""
        flag = bool(enabled)
        self.lbl_result.set_dictionary_hover_mode(flag)
        self.lbl_original.set_dictionary_hover_mode(flag)

    def _on_result_word_clicked(self, word: str, global_pos: QPoint) -> None:
        if word and hasattr(self.controller, "lookup_dictionary_word"):
            lang = str(self.cb_target.currentData() or "auto")
            self.controller.lookup_dictionary_word(
                word,
                language=lang,
                anchor_pos=global_pos,
                sentence=self._translated_text,
            )

    def _on_original_word_clicked(self, word: str, global_pos: QPoint) -> None:
        cleaned = word.strip()
        if cleaned.startswith("Original:"):
            cleaned = cleaned.removeprefix("Original:").strip()
        if cleaned and hasattr(self.controller, "lookup_dictionary_word"):
            lang = str(self.cb_source.currentData() or "auto")
            self.controller.lookup_dictionary_word(
                cleaned,
                language=lang,
                anchor_pos=global_pos,
                sentence=self._source_text,
            )

    def _open_dictionary(self) -> None:
        selected = self.lbl_result.selectedText().strip()
        if selected:
            word = selected
            lang = str(self.cb_target.currentData() or "auto")
            sentence = self._translated_text
        else:
            word = self._source_text.strip() or self._translated_text.strip()
            lang = str(self.cb_source.currentData() or "auto")
            sentence = self._source_text or self._translated_text
        if word and hasattr(self.controller, "lookup_dictionary_word"):
            anchor = self.mapToGlobal(QPoint(16, self.height()))
            self.controller.lookup_dictionary_word(
                word,
                language=lang,
                anchor_pos=anchor,
                sentence=sentence,
            )

    def _on_pin_toggled(self, checked: bool) -> None:
        self._pinned = bool(checked)
        self._refresh_icons()

    def _on_wrap_toggled(self, checked: bool) -> None:
        self._wrap_text = bool(checked)
        if hasattr(self.controller, "settings"):
            self.controller.settings.set("quick_translate_wrap_text", self._wrap_text)
        self._apply_wrap_mode()
        self._refresh_icons()

    def _copy_translation(self) -> None:
        text = self._translated_text or self._source_text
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

    def _send_to_main_window(self) -> None:
        source_text = self._source_text
        translated_text = self._translated_text
        src_lang = str(self.cb_source.currentData() or "").strip() or None
        tgt_lang = str(self.cb_target.currentData() or "").strip() or None
        engine = str(self.cb_engine.currentData() or "").strip() or None
        self.hide()
        if hasattr(self.controller, "open_translation_in_main_window"):
            self.controller.open_translation_in_main_window(
                source_text,
                translated_text,
                source_lang=src_lang,
                target_lang=tgt_lang,
                engine=engine,
            )
            return
        if self.controller.main_window is not None:
            if hasattr(self.controller.main_window, "show_translate_page"):
                self.controller.main_window.show_translate_page()
            else:
                self.controller.main_window.show_and_raise()

    def _toggle_original_preview(self) -> None:
        self._show_original = not self._show_original
        self._refresh_icons()
        self._update_original_label()

    def _update_original_label(self) -> None:
        if self._show_original and self._source_text:
            self.lbl_original.setText(f"Original: {self._source_text}")
            self.lbl_original.show()
        else:
            self.lbl_original.hide()

    # ------------------------------------------------------------------
    # Positioning, Dragging, & Auto-Dismiss
    # ------------------------------------------------------------------

    def _position_near(self, pos: QPoint) -> None:
        screen = QApplication.screenAt(pos) or QApplication.primaryScreen()
        target_x = pos.x() + 14
        target_y = pos.y() + 18
        if screen is not None:
            avail = screen.availableGeometry()
            w = self.width()
            h = self.height()
            if target_x + w > avail.right() - 8:
                target_x = max(avail.left() + 8, pos.x() - w - 14)
            if target_y + h > avail.bottom() - 8:
                target_y = max(avail.top() + 8, pos.y() - h - 18)
            target_x = max(avail.left() + 8, min(target_x, avail.right() - w - 8))
            target_y = max(avail.top() + 8, min(target_y, avail.bottom() - h - 8))
        self.move(target_x, target_y)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            # Allow dragging from the header bar area.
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
        if self._drag_pos is not None and (
            event.buttons() & Qt.MouseButton.LeftButton
        ):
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

    def _has_open_combo_menu(self) -> bool:
        for cb in (self.cb_source, self.cb_target, self.cb_engine):
            menu = getattr(cb, "dropMenu", None)
            if menu is not None and menu.isVisible():
                return True
            comp = cb.completer() if hasattr(cb, "completer") else None
            comp_popup = comp.popup() if comp is not None else None
            if comp_popup is not None and comp_popup.isVisible():
                return True
        return False

    def changeEvent(self, event: QEvent) -> None:  # type: ignore[override]
        super().changeEvent(event)
        if event.type() == QEvent.Type.ActivationChange and not self.isActiveWindow():
            if not self._pinned and self.isVisible():
                # Do not auto-hide while one of our own ComboBox dropdown menus is open.
                QTimer.singleShot(140, self._maybe_auto_hide)

    def _maybe_auto_hide(self) -> None:
        if self._pinned or not self.isVisible() or self.isActiveWindow():
            return
        if QApplication.activePopupWidget() is not None or self._has_open_combo_menu():
            return
        dict_popup = getattr(self.controller, "dictionary_popup", None)
        active_win = QApplication.activeWindow()
        if dict_popup is not None and dict_popup.isVisible():
            if (
                active_win is dict_popup
                or (active_win is not None and dict_popup.isAncestorOf(active_win))
                or getattr(dict_popup, "has_open_menu", lambda: False)()
            ):
                return
        if active_win is not None and (
            active_win is self or self.isAncestorOf(active_win)
        ):
            return
        self.hide()
