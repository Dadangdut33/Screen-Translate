"""Fluent Anki-style flashcard study viewer."""

from __future__ import annotations

import random
from pathlib import Path

from PyQt6.QtCore import (
    QAbstractListModel,
    QEvent,
    QModelIndex,
    QObject,
    QPoint,
    QSize,
    QSortFilterProxyModel,
    Qt,
    pyqtSignal,
)
from PyQt6.QtGui import QColor, QKeyEvent, QMouseEvent, QPixmap
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    ComboBox,
    ListView,
    PrimaryPushButton,
    ProgressBar,
    PushButton,
    SearchLineEdit,
    SimpleCardWidget,
    SmoothScrollArea,
    StrongBodyLabel,
    SubtitleLabel,
    ToggleToolButton,
    ToolButton,
    isDarkTheme,
    qconfig,
    themeColor,
)

from screen_translate.core.anki import CardPreview, Flashcard
from screen_translate.ui.pronunciation_player import get_pronunciation_player
from screen_translate.ui.widgets.icons import load_colored_qta_icon, load_primary_qta_icon, load_qta_icon

_SEARCH_ROLE = Qt.ItemDataRole.UserRole + 1
_DECK_ROLE = Qt.ItemDataRole.UserRole + 2
_ROOT = QModelIndex()


def _contrast_fg(color: QColor | None = None) -> str:
    resolved = color if color is not None else themeColor()
    luminance = 0.299 * resolved.red() + 0.587 * resolved.green() + 0.114 * resolved.blue()
    return "#111111" if luminance >= 145 else "#ffffff"


class _CardList(QAbstractListModel):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.cards: list[Flashcard] = []

    def rowCount(self, parent: QModelIndex = _ROOT) -> int:
        return 0 if parent.isValid() else len(self.cards)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> object:
        if not index.isValid() or not 0 <= index.row() < len(self.cards):
            return None
        card = self.cards[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return next(iter(card.front.splitlines()), "")[:180] or f"Card {index.row() + 1}"
        if role == Qt.ItemDataRole.SizeHintRole:
            return QSize(0, 34)
        if role == Qt.ItemDataRole.ToolTipRole:
            return f"{card.deck} — {card.front[:120]}" if card.deck else card.front[:120]
        if role == _SEARCH_ROLE:
            return "\n".join((card.front, card.back, card.sentence, card.deck, *card.tags))
        if role == _DECK_ROLE:
            return card.deck
        return None

    def replace_cards(self, cards: list[Flashcard]) -> None:
        self.beginResetModel()
        self.cards = list(cards)
        self.endResetModel()

    def update_card(self, updated: Flashcard) -> bool:
        for row, card in enumerate(self.cards):
            if card.id == updated.id:
                self.cards[row] = updated
                idx = self.index(row, 0)
                self.dataChanged.emit(idx, idx)
                return True
        return False

    def shuffle(self) -> None:
        if len(self.cards) < 2:
            return
        self.beginResetModel()
        shuffled = list(self.cards)
        random.shuffle(shuffled)
        self.cards = shuffled
        self.endResetModel()


class _CardFilterProxy(QSortFilterProxyModel):
    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self._deck = ""

    def set_deck(self, deck: str) -> None:
        if self._deck != deck:
            self._deck = deck
            self.invalidateFilter()

    def filterAcceptsRow(self, source_row: int, source_parent: QModelIndex) -> bool:
        if self._deck:
            index = self.sourceModel().index(source_row, 0, source_parent)
            deck = str(self.sourceModel().data(index, _DECK_ROLE) or "")
            if deck != self._deck:
                return False
        return super().filterAcceptsRow(source_row, source_parent)


class FlashcardViewer(SimpleCardWidget):
    """Anki-Desktop-inspired card study surface with deck filter, search, and flip controls."""

    save_requested = pyqtSignal(object)
    source_selected = pyqtSignal(object)
    card_window_requested = pyqtSignal()
    open_file_requested = pyqtSignal()
    add_card_requested = pyqtSignal()
    connect_desktop_requested = pyqtSignal()
    review_submitted = pyqtSignal(object, int)

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._answer_visible = False
        self._reviewed_ids: set[str] = set()
        self._again_ids: set[str] = set()
        self._press_pos: QPoint | None = None
        self._tag_pills: list[QLabel] = []
        self._empty_icon: QLabel | None = None

        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(10)

        # Top source & study toolbar
        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        self.source_picker = ComboBox(self)
        self.source_picker.setAccessibleName("Study deck or source")
        self.source_picker.setPlaceholderText("Choose a deck or open a file…")
        self.source_picker.setMinimumWidth(210)
        self.source_picker.setMaximumWidth(360)
        self.source_picker.currentIndexChanged.connect(self._on_source_picked)
        toolbar.addWidget(self.source_picker)

        self.deck_filter = ComboBox(self)
        self.deck_filter.setAccessibleName("Filter deck in package")
        self.deck_filter.setMinimumWidth(150)
        self.deck_filter.setMaximumWidth(240)
        self.deck_filter.currentIndexChanged.connect(self._on_deck_filtered)
        self.deck_filter.hide()
        toolbar.addWidget(self.deck_filter)

        toolbar.addStretch(1)

        self.toggle_browser = ToggleToolButton(load_primary_qta_icon("mdi6.format-list-bulleted"), self)
        self.toggle_browser.setAccessibleName("Toggle card list")
        self.toggle_browser.setToolTip("Show or hide card list")
        self.toggle_browser.setChecked(True)
        self.toggle_browser.toggled.connect(self._toggle_browser)
        toolbar.addWidget(self.toggle_browser)

        self.shuffle_button = ToolButton(load_qta_icon("mdi6.shuffle-variant"), self)
        self.shuffle_button.setAccessibleName("Shuffle cards")
        self.shuffle_button.setToolTip("Shuffle card order")
        self.shuffle_button.clicked.connect(self._shuffle_cards)
        toolbar.addWidget(self.shuffle_button)

        self.popout_button = PushButton(load_qta_icon("mdi6.card-text-outline"), "Card Window", self)
        self.popout_button.setToolTip("Study cards in a standalone floating card window")
        self.popout_button.clicked.connect(self.card_window_requested.emit)
        self.popout_button.setEnabled(False)
        toolbar.addWidget(self.popout_button)

        self.save_to_collection = PushButton(load_qta_icon("mdi6.bookmark-plus-outline"), "Save to Collection", self)
        self.save_to_collection.setToolTip("Save the current card to your local Collection")
        self.save_to_collection.clicked.connect(self._save_to_collection)
        self.save_to_collection.hide()
        toolbar.addWidget(self.save_to_collection)
        layout.addLayout(toolbar)

        # Header & progress strip (visible when cards are open)
        self.header_strip = QWidget(self)
        header_layout = QVBoxLayout(self.header_strip)
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(6)
        info_row = QHBoxLayout()
        info_row.setSpacing(10)
        title_col = QVBoxLayout()
        title_col.setSpacing(1)
        self.title = StrongBodyLabel("Study", self.header_strip)
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        title_col.addWidget(self.title)
        self.description = CaptionLabel("", self.header_strip)
        self.description.setTextFormat(Qt.TextFormat.PlainText)
        self.description.setWordWrap(True)
        title_col.addWidget(self.description)
        info_row.addLayout(title_col, 1)

        self.session_stats = CaptionLabel("", self.header_strip)
        self.session_stats.setTextFormat(Qt.TextFormat.PlainText)
        info_row.addWidget(self.session_stats, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        header_layout.addLayout(info_row)

        self.progress_bar = ProgressBar(self.header_strip)
        self.progress_bar.setFixedHeight(4)
        self.progress_bar.setRange(0, 1)
        self.progress_bar.setValue(0)
        header_layout.addWidget(self.progress_bar)
        self.header_strip.hide()
        layout.addWidget(self.header_strip)

        # Body stack: empty state vs study stage
        self.body_stack = QStackedWidget(self)
        layout.addWidget(self.body_stack, 1)

        # Page 0: Empty state
        self.empty_panel = QWidget(self.body_stack)
        empty_layout = QVBoxLayout(self.empty_panel)
        empty_layout.setContentsMargins(24, 32, 24, 32)
        empty_layout.setSpacing(10)
        empty_layout.addStretch(1)

        self._empty_icon = QLabel(self.empty_panel)
        self._empty_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_layout.addWidget(self._empty_icon)

        self.empty_title = SubtitleLabel("No cards open", self.empty_panel)
        self.empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_layout.addWidget(self.empty_title)

        self.empty_description = BodyLabel(
            "Add cards to your Collection, open an .apkg / .colpkg / CSV / TSV file, or connect to Anki Desktop.",
            self.empty_panel,
        )
        self.empty_description.setWordWrap(True)
        self.empty_description.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_description.setMaximumWidth(520)
        empty_layout.addWidget(self.empty_description, 0, Qt.AlignmentFlag.AlignHCenter)

        empty_actions = QHBoxLayout()
        empty_actions.setSpacing(8)
        empty_actions.addStretch(1)
        self.empty_open_btn = PrimaryPushButton(
            load_primary_qta_icon("mdi6.folder-open-outline"), "Open Deck / Collection…", self.empty_panel,
        )
        self.empty_open_btn.clicked.connect(self.open_file_requested.emit)
        empty_actions.addWidget(self.empty_open_btn)
        self.empty_add_btn = PushButton(load_qta_icon("mdi6.plus"), "Add Card…", self.empty_panel)
        self.empty_add_btn.clicked.connect(self.add_card_requested.emit)
        empty_actions.addWidget(self.empty_add_btn)
        self.empty_desktop_btn = PushButton(load_qta_icon("mdi6.desktop-classic"), "Anki Desktop", self.empty_panel)
        self.empty_desktop_btn.clicked.connect(self.connect_desktop_requested.emit)
        empty_actions.addWidget(self.empty_desktop_btn)
        empty_actions.addStretch(1)
        empty_layout.addLayout(empty_actions)
        empty_layout.addStretch(1)
        self.body_stack.addWidget(self.empty_panel)

        # Page 1: Study stage
        self.card_area = QWidget(self.body_stack)
        study_layout = QVBoxLayout(self.card_area)
        study_layout.setContentsMargins(0, 0, 0, 0)
        study_layout.setSpacing(10)

        self.splitter = QSplitter(Qt.Orientation.Horizontal, self.card_area)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(10)

        # Left card browser drawer
        self.browser_panel = QWidget(self.splitter)
        browser_layout = QVBoxLayout(self.browser_panel)
        browser_layout.setContentsMargins(0, 0, 0, 0)
        browser_layout.setSpacing(8)
        self.search = SearchLineEdit(self.browser_panel)
        self.search.setAccessibleName("Search cards")
        self.search.setPlaceholderText("Search front, back, tags…")
        self.search.setClearButtonEnabled(True)
        browser_layout.addWidget(self.search)

        self.list = ListView(self.browser_panel)
        self.list.setAccessibleName("Cards")
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setUniformItemSizes(True)
        self.list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.list.setMinimumWidth(185)
        self._cards = _CardList(self)
        self._filter = _CardFilterProxy(self)
        self._filter.setSourceModel(self._cards)
        self._filter.setFilterRole(_SEARCH_ROLE)
        self._filter.setFilterCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.list.setModel(self._filter)
        selection = self.list.selectionModel()
        assert selection is not None
        selection.currentChanged.connect(self._select_card)
        self.search.textChanged.connect(self._search)
        browser_layout.addWidget(self.list, 1)
        self.splitter.addWidget(self.browser_panel)

        # Right card study stage
        stage = QWidget(self.splitter)
        stage_layout = QVBoxLayout(stage)
        stage_layout.setContentsMargins(0, 0, 0, 0)
        stage_layout.setSpacing(10)

        self.card_surface = QFrame(stage)
        self.card_surface.setObjectName("FlashcardSurface")
        self.card_surface.setMinimumHeight(250)
        self.card_surface.installEventFilter(self)
        surface_layout = QVBoxLayout(self.card_surface)
        surface_layout.setContentsMargins(20, 14, 20, 14)
        surface_layout.setSpacing(10)

        # Card top bar
        card_top = QHBoxLayout()
        card_top.setSpacing(8)
        self.side_badge = QLabel("FRONT", self.card_surface)
        card_top.addWidget(self.side_badge)
        self.deck_badge = QLabel("", self.card_surface)
        self.deck_badge.hide()
        card_top.addWidget(self.deck_badge)
        self.speak_button = ToolButton(load_qta_icon("mdi6.volume-high"), self.card_surface)
        self.speak_button.setObjectName("ViewerSpeakButton")
        self.speak_button.setAccessibleName("Pronounce card")
        self.speak_button.setFixedSize(26, 26)
        self.speak_button.setToolTip("Pronounce word (R)")
        self.speak_button.clicked.connect(self._speak_current_card)
        card_top.addWidget(self.speak_button)
        card_top.addStretch(1)
        self.shortcut_hint = CaptionLabel("Space to flip  ·  ← → navigate  ·  R audio", self.card_surface)
        card_top.addWidget(self.shortcut_hint)
        surface_layout.addLayout(card_top)

        # Scrollable centered card face (Anki Desktop style: Front -> <hr> -> Back)
        self.card_scroll = SmoothScrollArea(self.card_surface)
        self.card_scroll.setWidgetResizable(True)
        self.card_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.card_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        if scroll_vp := self.card_scroll.viewport():
            scroll_vp.setStyleSheet("background: transparent;")
            scroll_vp.installEventFilter(self)
        self.card_scroll.setStyleSheet("SmoothScrollArea { background: transparent; border: none; }")

        face_host = QWidget(self.card_scroll)
        face_host.setStyleSheet("background: transparent;")
        face_host.installEventFilter(self)
        face_layout = QVBoxLayout(face_host)
        face_layout.setContentsMargins(16, 12, 16, 12)
        face_layout.setSpacing(16)
        face_layout.addStretch(1)

        self.front_label = QLabel("", face_host)
        self.front_label.setAccessibleName("Card front")
        self.front_label.setTextFormat(Qt.TextFormat.PlainText)
        self.front_label.setWordWrap(True)
        self.front_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.front_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.front_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.front_label.installEventFilter(self)
        face_layout.addWidget(self.front_label)

        self.sentence_label = QLabel("", face_host)
        self.sentence_label.setAccessibleName("Card sentence")
        self.sentence_label.setTextFormat(Qt.TextFormat.PlainText)
        self.sentence_label.setWordWrap(True)
        self.sentence_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.sentence_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.sentence_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.sentence_label.installEventFilter(self)
        self.sentence_label.hide()
        face_layout.addWidget(self.sentence_label)

        self.answer_divider = QFrame(face_host)
        self.answer_divider.setFrameShape(QFrame.Shape.HLine)
        self.answer_divider.setFixedHeight(1)
        self.answer_divider.hide()
        face_layout.addWidget(self.answer_divider)

        self.back_label = QLabel("", face_host)
        self.back_label.setAccessibleName("Card back")
        self.back_label.setTextFormat(Qt.TextFormat.PlainText)
        self.back_label.setWordWrap(True)
        self.back_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.back_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.back_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.back_label.installEventFilter(self)
        self.back_label.hide()
        face_layout.addWidget(self.back_label)

        self.image_label = QLabel(face_host)
        self.image_label.setAccessibleName("Card screenshot")
        self.image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image_label.hide()
        face_layout.addWidget(self.image_label)

        face_layout.addStretch(1)
        self.card_scroll.setWidget(face_host)
        surface_layout.addWidget(self.card_scroll, 1)

        # Tags pill row at bottom of card
        self.tags_container = QWidget(self.card_surface)
        self.tags_container.setStyleSheet("background: transparent;")
        self.tags_layout = QHBoxLayout(self.tags_container)
        self.tags_layout.setContentsMargins(0, 0, 0, 0)
        self.tags_layout.setSpacing(6)
        self.tags_layout.addStretch(1)
        self.tags_container.hide()
        surface_layout.addWidget(self.tags_container)

        stage_layout.addWidget(self.card_surface, 1)

        # Bottom study bar
        controls = QHBoxLayout()
        controls.setSpacing(8)
        self.previous = PushButton(load_qta_icon("mdi6.chevron-left"), "Previous", stage)
        self.previous.clicked.connect(lambda: self._step(-1))
        controls.addWidget(self.previous)

        self.position = CaptionLabel(stage)
        self.position.setTextFormat(Qt.TextFormat.PlainText)
        controls.addWidget(self.position)

        self.next = PushButton(load_qta_icon("mdi6.chevron-right"), "Next", stage)
        self.next.clicked.connect(lambda: self._step(1))
        controls.addWidget(self.next)

        controls.addStretch(1)

        self.hide_answer = PushButton(load_qta_icon("mdi6.eye-off-outline"), "Hide Answer", stage)
        self.hide_answer.clicked.connect(self._flip)
        self.hide_answer.hide()
        controls.addWidget(self.hide_answer)

        self.again_button = PushButton(load_qta_icon("mdi6.replay"), "Again", stage)
        self.again_button.setToolTip("Mark card for review again and advance (1)")
        self.again_button.clicked.connect(self._mark_again)
        self.again_button.hide()
        controls.addWidget(self.again_button)

        self.good_button = PrimaryPushButton(load_primary_qta_icon("mdi6.check"), "Good", stage)
        self.good_button.setToolTip("Mark card reviewed and advance (2)")
        self.good_button.clicked.connect(self._mark_good)
        self.good_button.hide()
        controls.addWidget(self.good_button)

        self.flip = PrimaryPushButton(load_primary_qta_icon("mdi6.eye-outline"), "Show Answer", stage)
        self.flip.setMinimumWidth(140)
        self.flip.clicked.connect(self._flip)
        controls.addWidget(self.flip)

        stage_layout.addLayout(controls)
        self.splitter.addWidget(stage)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 3)
        self.splitter.setSizes([220, 620])
        study_layout.addWidget(self.splitter, 1)

        self.body_stack.addWidget(self.card_area)
        self.body_stack.setCurrentWidget(self.empty_panel)

        qconfig.themeChanged.connect(self._apply_theme_styles)
        self.destroyed.connect(self._disconnect_theme)
        self._apply_theme_styles()
        self._render()

    def _disconnect_theme(self) -> None:
        try:
            qconfig.themeChanged.disconnect(self._apply_theme_styles)
        except (RuntimeError, TypeError):
            pass

    def closeEvent(self, event: object) -> None:
        self._disconnect_theme()
        super().closeEvent(event)  # type: ignore[arg-type]

    def eventFilter(self, watched: object, event: object) -> bool:
        if isinstance(event, QMouseEvent) and event.button() == Qt.MouseButton.LeftButton:
            if event.type() == QEvent.Type.MouseButtonPress:
                self._press_pos = event.pos()
            elif event.type() == QEvent.Type.MouseButtonRelease and self._press_pos is not None:
                moved = (event.pos() - self._press_pos).manhattanLength()
                self._press_pos = None
                if moved <= 5 and not (
                    self.front_label.hasSelectedText()
                    or self.back_label.hasSelectedText()
                    or self.sentence_label.hasSelectedText()
                ):
                    if self._current_card() is not None:
                        self._flip()
        return super().eventFilter(watched, event)  # type: ignore[arg-type]

    def keyPressEvent(self, event: QKeyEvent | None) -> None:
        if event is None:
            return
        if self.body_stack.currentWidget() is self.card_area and not self.search.hasFocus():
            key = event.key()
            if key in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
                if (card := self._current_card()) is not None and card.back:
                    self._flip()
                    event.accept()
                    return
            if key == Qt.Key.Key_Left:
                self._step(-1)
                event.accept()
                return
            if key == Qt.Key.Key_Right:
                self._step(1)
                event.accept()
                return
            if key == Qt.Key.Key_1 and self._answer_visible:
                self._mark_again()
                event.accept()
                return
            if key == Qt.Key.Key_2 and self._answer_visible:
                self._mark_good()
                event.accept()
                return
            if key == Qt.Key.Key_R:
                self._speak_current_card()
                event.accept()
                return
        super().keyPressEvent(event)

    def set_sources(self, sources: list[tuple[str, object]], current_key: object = None) -> None:
        """Populate the viewer's source/deck selector without triggering a reload signal."""
        self.source_picker.blockSignals(True)
        self.source_picker.clear()
        for label, key in sources:
            self.source_picker.addItem(label, userData=key)
        index = next(
            (i for i in range(self.source_picker.count()) if current_key is not None and self.source_picker.itemData(i) == current_key),
            -1,
        )
        self.source_picker.setCurrentIndex(index if index >= 0 else (-1 if not sources else 0))
        self.source_picker.setEnabled(bool(sources))
        self.source_picker.blockSignals(False)

    def _on_source_picked(self) -> None:
        data = self.source_picker.currentData()
        if data is not None:
            self.source_selected.emit(data)

    def show_cards(
        self,
        title: str,
        preview: CardPreview,
        description: str,
        *,
        selected_id: str = "",
        allow_copy: bool = False,
        empty_title: str = "No cards open",
        empty_description: str = "",
    ) -> None:
        self.title.setText(title)
        if not preview.cards:
            description = empty_description or "There are no readable text cards in this source."
        if preview.omitted:
            description += f" {preview.omitted:,} more could not be shown in this preview."
        self.description.setText(description)
        self.empty_title.setText(empty_title)
        self.empty_description.setText(
            empty_description
            or "Add cards to your Collection, open an .apkg / .colpkg / CSV / TSV file, or connect to Anki Desktop."
        )

        self._reviewed_ids.clear()
        self._again_ids.clear()

        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        self._filter.setFilterFixedString("")

        decks = list(preview.decks)
        if not decks:
            decks = list(dict.fromkeys(card.deck for card in preview.cards if card.deck))
        self.deck_filter.blockSignals(True)
        self.deck_filter.clear()
        self._filter.set_deck("")
        if len(decks) > 1:
            self.deck_filter.addItem(f"All decks ({len(preview.cards):,})", userData="")
            for deck in decks:
                self.deck_filter.addItem(deck, userData=deck)
            self.deck_filter.setCurrentIndex(0)
            self.deck_filter.show()
        else:
            self.deck_filter.hide()
        self.deck_filter.blockSignals(False)

        self._cards.replace_cards(preview.cards)
        has_cards = bool(preview.cards)
        self.header_strip.setVisible(has_cards)
        self.body_stack.setCurrentWidget(self.card_area if has_cards else self.empty_panel)
        self.shuffle_button.setEnabled(len(preview.cards) > 1)
        self.popout_button.setEnabled(has_cards)
        self.toggle_browser.setEnabled(has_cards)
        self.save_to_collection.setVisible(allow_copy and has_cards)

        if has_cards:
            row = next((i for i, card in enumerate(preview.cards) if card.id == selected_id), 0)
            self.list.setCurrentIndex(self._filter.index(row, 0))
        self._select_card()

    def clear_cards(self, *, empty_title: str = "No cards open", empty_description: str = "") -> None:
        self.show_cards(
            "Study",
            CardPreview([]),
            "",
            empty_title=empty_title,
            empty_description=empty_description,
        )

    def update_card(self, updated: Flashcard) -> bool:
        changed = self._cards.update_card(updated)
        if changed and (cur := self._current_card()) is not None and cur.id == updated.id:
            self._render()
        return changed

    def _on_deck_filtered(self) -> None:
        deck = str(self.deck_filter.currentData() or "")
        self._filter.set_deck(deck)
        if self._filter.rowCount() > 0:
            self.list.setCurrentIndex(self._filter.index(0, 0))
        self._select_card()

    def _toggle_browser(self, checked: bool) -> None:
        self.browser_panel.setVisible(checked)
        icon_fn = load_primary_qta_icon if checked else load_qta_icon
        self.toggle_browser.setIcon(icon_fn("mdi6.format-list-bulleted"))

    def _shuffle_cards(self) -> None:
        self._cards.shuffle()
        if self._filter.rowCount() > 0:
            index = self._filter.index(0, 0)
            self.list.setCurrentIndex(index)
            self.list.scrollTo(index)
        self._select_card()

    def _search(self, text: str) -> None:
        self._filter.setFilterFixedString(text.strip())
        if self._filter.rowCount() > 0:
            self.list.setCurrentIndex(self._filter.index(0, 0))
        self._select_card()

    def _select_card(self) -> None:
        self._answer_visible = False
        self._render()

    def _step(self, offset: int) -> None:
        index = self._filter.index(self.list.currentIndex().row() + offset, 0)
        if index.isValid():
            self.list.setCurrentIndex(index)
            self.list.scrollTo(index)

    def _flip(self) -> None:
        if (card := self._current_card()) is None or not card.back:
            return
        self._answer_visible = not self._answer_visible
        self._render()

    def _mark_again(self) -> None:
        if (card := self._current_card()) is not None:
            self._again_ids.add(card.id)
            self._reviewed_ids.discard(card.id)
            self.review_submitted.emit(card, 1)
        self._advance_after_rating()

    def _mark_good(self) -> None:
        if (card := self._current_card()) is not None:
            self._reviewed_ids.add(card.id)
            self._again_ids.discard(card.id)
            self.review_submitted.emit(card, 3)
        self._advance_after_rating()

    def _advance_after_rating(self) -> None:
        current = self.list.currentIndex()
        count = self._filter.rowCount()
        if current.isValid() and current.row() + 1 < count:
            self._step(1)
        else:
            self._answer_visible = False
            self._render()

    def _current_card(self) -> Flashcard | None:
        source = self._filter.mapToSource(self.list.currentIndex())
        return self._cards.cards[source.row()] if source.isValid() else None

    def _speak_current_card(self) -> None:
        card = self._current_card()
        if card is None or not card.front.strip():
            return
        spoken = next((line.strip() for line in card.front.splitlines() if line.strip()), "")
        if spoken:
            get_pronunciation_player().speak(spoken, language="auto", audio_path=card.audio_path)

    def _save_to_collection(self) -> None:
        if (card := self._current_card()) and card.front and card.back:
            self.save_requested.emit(card)

    def _update_tag_pills(self, tags: tuple[str, ...]) -> None:
        while self._tag_pills:
            pill = self._tag_pills.pop()
            self.tags_layout.removeWidget(pill)
            pill.hide()
            pill.deleteLater()
        visible_tags = list(tags[:6])
        if len(tags) > 6:
            visible_tags.append(f"+{len(tags) - 6} more")
        for tag in visible_tags:
            label_text = tag if tag.startswith("+") else f"#{tag}"
            pill = QLabel(label_text, self.tags_container)
            pill.setTextFormat(Qt.TextFormat.PlainText)
            pill.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            self.tags_layout.insertWidget(len(self._tag_pills), pill)
            self._tag_pills.append(pill)
        self._style_tag_pills()
        self.tags_container.setToolTip(", ".join(tags) if tags else "")
        self.tags_container.setVisible(bool(tags))

    def _style_tag_pills(self) -> None:
        dark = isDarkTheme()
        pill_bg = "rgba(255, 255, 255, 0.08)" if dark else "rgba(0, 0, 0, 0.06)"
        pill_fg = "rgba(244, 244, 244, 0.85)" if dark else "rgba(28, 28, 28, 0.80)"
        pill_qss = (
            f"background-color: {pill_bg}; color: {pill_fg}; "
            "border-radius: 10px; padding: 3px 9px; font-size: 11px; font-weight: 500;"
        )
        for pill in self._tag_pills:
            pill.setStyleSheet(pill_qss)

    def _apply_face_typography(self, front: str, back: str) -> None:
        front_len = len(front)
        front_px = 26 if front_len <= 28 else (20 if front_len <= 120 else 16)
        front_font = self.front_label.font()
        front_font.setPixelSize(front_px)
        front_font.setWeight(600 if front_len <= 80 else 500)
        self.front_label.setFont(front_font)

        back_len = len(back)
        back_px = 20 if back_len <= 80 else 16
        back_font = self.back_label.font()
        back_font.setPixelSize(back_px)
        back_font.setWeight(400)
        self.back_label.setFont(back_font)

    def _apply_theme_styles(self) -> None:
        dark = isDarkTheme()
        accent = themeColor()
        accent_hex = accent.name()
        accent_fg = _contrast_fg(accent)

        if self._empty_icon is not None:
            icon_color = "rgba(244, 244, 244, 0.45)" if dark else "rgba(28, 28, 28, 0.40)"
            self._empty_icon.setPixmap(load_colored_qta_icon("mdi6.cards-outline", icon_color).pixmap(44, 44))
        icon_fn = load_primary_qta_icon if self.toggle_browser.isChecked() else load_qta_icon
        self.toggle_browser.setIcon(icon_fn("mdi6.format-list-bulleted"))

        surface_bg = "rgba(255, 255, 255, 0.055)" if dark else "rgba(255, 255, 255, 0.96)"
        surface_border = "rgba(255, 255, 255, 0.11)" if dark else "rgba(0, 0, 0, 0.10)"
        self.card_surface.setStyleSheet(
            f"QFrame#FlashcardSurface {{ background-color: {surface_bg}; "
            f"border: 1px solid {surface_border}; border-radius: 14px; }}"
        )

        divider_color = "rgba(255, 255, 255, 0.12)" if dark else "rgba(0, 0, 0, 0.10)"
        self.answer_divider.setStyleSheet(f"background-color: {divider_color}; border: none; margin: 0 36px;")

        if self._answer_visible:
            badge_bg = accent_hex
            badge_fg = accent_fg
            badge_border = "transparent"
        else:
            badge_bg = f"rgba({accent.red()}, {accent.green()}, {accent.blue()}, 32)"
            badge_fg = accent.lighter(130).name() if dark else accent.darker(120).name()
            badge_border = f"rgba({accent.red()}, {accent.green()}, {accent.blue()}, 95)"
        self.side_badge.setStyleSheet(
            f"background-color: {badge_bg}; color: {badge_fg}; border: 1px solid {badge_border}; "
            "border-radius: 9px; padding: 2px 10px; font-size: 11px; font-weight: 700; letter-spacing: 0.5px;"
        )

        deck_bg = "rgba(255, 255, 255, 0.08)" if dark else "rgba(0, 0, 0, 0.06)"
        deck_fg = "rgba(244, 244, 244, 0.80)" if dark else "rgba(28, 28, 28, 0.72)"
        self.deck_badge.setStyleSheet(
            f"background-color: {deck_bg}; color: {deck_fg}; "
            "border-radius: 9px; padding: 2px 9px; font-size: 11px; font-weight: 600;"
        )

        front_fg = "#f4f4f4" if dark else "#18181b"
        back_fg = "#e4e4e7" if dark else "#27272a"
        muted_fg = "rgba(244, 244, 244, 0.55)" if dark else "rgba(28, 28, 28, 0.55)"
        self.front_label.setStyleSheet(f"color: {front_fg}; background: transparent;")
        self.back_label.setStyleSheet(f"color: {back_fg}; background: transparent;")
        sentence_bg = "rgba(255, 255, 255, 0.05)" if dark else "rgba(0, 0, 0, 0.04)"
        sentence_border = "rgba(255, 255, 255, 0.08)" if dark else "rgba(0, 0, 0, 0.08)"
        self.sentence_label.setStyleSheet(
            f"color: {back_fg}; background-color: {sentence_bg}; border: 1px solid {sentence_border}; "
            "border-radius: 10px; padding: 8px 12px; font-size: 13px;"
        )
        self.shortcut_hint.setStyleSheet(f"color: {muted_fg}; background: transparent;")

        self._style_tag_pills()

    def _render(self) -> None:
        current = self.list.currentIndex()
        card = self._current_card()
        count = self._filter.rowCount()
        has_back = card is not None and bool(card.back)

        self.previous.setEnabled(current.isValid() and current.row() > 0)
        self.next.setEnabled(current.isValid() and current.row() + 1 < count)
        self.save_to_collection.setEnabled(card is not None and bool(card.front and card.back))
        self.speak_button.setEnabled(card is not None and bool(card.front.strip()))

        if card is not None:
            pos_index = current.row() + 1
            self.position.setText(f"{pos_index:,} of {count:,}")
            self.progress_bar.setRange(0, max(1, count))
            self.progress_bar.setValue(pos_index)
        else:
            self.position.setText("No matches" if self.search.text() else "No cards open")
            self.progress_bar.setRange(0, 1)
            self.progress_bar.setValue(0)

        stats_parts: list[str] = []
        if self._reviewed_ids:
            stats_parts.append(f"Reviewed {len(self._reviewed_ids)}")
        if self._again_ids:
            stats_parts.append(f"Again {len(self._again_ids)}")
        self.session_stats.setText("  ·  ".join(stats_parts))

        show_answer = self._answer_visible and has_back
        self.flip.setVisible(not show_answer)
        self.flip.setEnabled(has_back)
        self.hide_answer.setVisible(show_answer)
        self.again_button.setVisible(show_answer)
        self.good_button.setVisible(show_answer)

        self.side_badge.setText("FRONT · ANSWER" if show_answer else "FRONT")
        if card is not None:
            self.deck_badge.setText(card.deck)
            self.deck_badge.setVisible(bool(card.deck))
            self._apply_face_typography(card.front, card.back)
            self.front_label.setText(card.front)
            self.sentence_label.setText(card.sentence)
            self.sentence_label.setVisible(bool(card.sentence))
            self.answer_divider.setVisible(show_answer)
            self.back_label.setText(card.back)
            self.back_label.setVisible(show_answer)
            show_img = False
            if show_answer and card.image_path and Path(card.image_path).is_file():
                pm = QPixmap(card.image_path)
                if not pm.isNull():
                    scaled = pm.scaled(
                        340,
                        170,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                    self.image_label.setPixmap(scaled)
                    show_img = True
            if not show_img:
                self.image_label.clear()
            self.image_label.setVisible(show_img)
            self._update_tag_pills(card.tags)
        else:
            self.deck_badge.hide()
            self.front_label.setText("No matching cards" if self.search.text() else "")
            self.sentence_label.clear()
            self.sentence_label.hide()
            self.answer_divider.hide()
            self.back_label.clear()
            self.back_label.hide()
            self.image_label.clear()
            self.image_label.hide()
            self._update_tag_pills(())

        self._apply_theme_styles()
