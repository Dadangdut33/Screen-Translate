"""Standalone floating flashcard window modeled after Anki Desktop's study card."""

from __future__ import annotations

import random

from PyQt6.QtCore import QEvent, QPoint, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QKeyEvent, QMouseEvent
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizeGrip,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    ComboBox,
    PrimaryPushButton,
    ProgressBar,
    PushButton,
    SmoothScrollArea,
    StrongBodyLabel,
    SubtitleLabel,
    ToggleToolButton,
    ToolButton,
    TransparentToolButton,
    isDarkTheme,
    qconfig,
    themeColor,
)

from screen_translate.core.anki import CardPreview, Flashcard
from screen_translate.ui.widgets.icons import load_colored_qta_icon, load_primary_qta_icon, load_qta_icon


def _contrast_fg(color: QColor) -> str:
    luminance = 0.299 * color.red() + 0.587 * color.green() + 0.114 * color.blue()
    return "#111111" if luminance >= 145 else "#ffffff"


class AnkiCardWindow(QWidget):
    """Frameless, draggable, pinnable flashcard study window."""

    save_requested = pyqtSignal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(
            parent,
            Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint,
        )
        self.setObjectName("AnkiCardWindow")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMinimumSize(420, 320)
        self.resize(580, 460)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self._all_cards: list[Flashcard] = []
        self._deck_cards: list[Flashcard] = []
        self._study_cards: list[Flashcard] = []
        self._index = 0
        self._answer_visible = False
        self._allow_copy = False
        self._reviewed_ids: set[str] = set()
        self._again_ids: set[str] = set()
        self._drag_pos: QPoint | None = None
        self._press_pos: QPoint | None = None
        self._tag_pills: list[QLabel] = []

        self._build_ui()
        qconfig.themeChanged.connect(self._apply_theme_styles)
        self.destroyed.connect(self._disconnect_theme)
        self._apply_theme_styles()
        self._render()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)
        outer.setSpacing(0)

        self._shell = QFrame(self)
        self._shell.setObjectName("AnkiCardShell")
        outer.addWidget(self._shell)

        shell_layout = QVBoxLayout(self._shell)
        shell_layout.setContentsMargins(0, 0, 0, 0)
        shell_layout.setSpacing(0)

        # Draggable header bar
        self._header = QWidget(self._shell)
        self._header.setFixedHeight(46)
        header_layout = QHBoxLayout(self._header)
        header_layout.setContentsMargins(16, 8, 10, 8)
        header_layout.setSpacing(8)

        self.title_label = StrongBodyLabel("Study Card", self._header)
        self.title_label.setTextFormat(Qt.TextFormat.PlainText)
        header_layout.addWidget(self.title_label)

        self.position_pill = QLabel("0 / 0", self._header)
        self.position_pill.setTextFormat(Qt.TextFormat.PlainText)
        header_layout.addWidget(self.position_pill)

        self.deck_filter = ComboBox(self._header)
        self.deck_filter.setAccessibleName("Filter deck")
        self.deck_filter.setMaximumWidth(185)
        self.deck_filter.currentIndexChanged.connect(self._on_deck_filtered)
        self.deck_filter.hide()
        header_layout.addWidget(self.deck_filter)

        header_layout.addStretch(1)

        self.shuffle_button = ToolButton(load_qta_icon("mdi6.shuffle-variant"), self._header)
        self.shuffle_button.setFixedSize(30, 30)
        self.shuffle_button.setToolTip("Shuffle cards")
        self.shuffle_button.clicked.connect(self._shuffle_cards)
        header_layout.addWidget(self.shuffle_button)

        self.save_button = ToolButton(load_qta_icon("mdi6.bookmark-plus-outline"), self._header)
        self.save_button.setFixedSize(30, 30)
        self.save_button.setToolTip("Save card to Collection")
        self.save_button.clicked.connect(self._save_current)
        self.save_button.hide()
        header_layout.addWidget(self.save_button)

        self.pin_button = ToggleToolButton(load_qta_icon("mdi6.pin-outline"), self._header)
        self.pin_button.setFixedSize(30, 30)
        self.pin_button.setToolTip("Keep card window on top")
        self.pin_button.toggled.connect(self._on_pin_toggled)
        header_layout.addWidget(self.pin_button)

        self.close_button = TransparentToolButton(load_qta_icon("mdi6.close"), self._header)
        self.close_button.setFixedSize(30, 30)
        self.close_button.setToolTip("Close (Esc)")
        self.close_button.clicked.connect(self.close)
        header_layout.addWidget(self.close_button)
        shell_layout.addWidget(self._header)

        self.progress_bar = ProgressBar(self._shell)
        self.progress_bar.setFixedHeight(3)
        self.progress_bar.setRange(0, 1)
        self.progress_bar.setValue(0)
        shell_layout.addWidget(self.progress_bar)

        # Center stack: active study card vs session complete
        self.body_stack = QStackedWidget(self._shell)
        shell_layout.addWidget(self.body_stack, 1)

        # Page 0: Study card
        self.study_page = QWidget(self.body_stack)
        study_layout = QVBoxLayout(self.study_page)
        study_layout.setContentsMargins(20, 12, 20, 8)
        study_layout.setSpacing(8)

        meta_row = QHBoxLayout()
        meta_row.setSpacing(8)
        self.side_badge = QLabel("FRONT", self.study_page)
        meta_row.addWidget(self.side_badge)
        self.deck_badge = QLabel("", self.study_page)
        self.deck_badge.hide()
        meta_row.addWidget(self.deck_badge)
        meta_row.addStretch(1)
        self.shortcut_hint = CaptionLabel("Click card or Space to flip", self.study_page)
        meta_row.addWidget(self.shortcut_hint)
        study_layout.addLayout(meta_row)

        self.card_scroll = SmoothScrollArea(self.study_page)
        self.card_scroll.setWidgetResizable(True)
        self.card_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.card_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.card_scroll.setStyleSheet("SmoothScrollArea { background: transparent; border: none; }")
        if vp := self.card_scroll.viewport():
            vp.setStyleSheet("background: transparent;")
            vp.installEventFilter(self)

        face_host = QWidget(self.card_scroll)
        face_host.setStyleSheet("background: transparent;")
        face_host.installEventFilter(self)
        face_layout = QVBoxLayout(face_host)
        face_layout.setContentsMargins(12, 12, 12, 12)
        face_layout.setSpacing(18)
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

        face_layout.addStretch(1)
        self.card_scroll.setWidget(face_host)
        study_layout.addWidget(self.card_scroll, 1)

        self.tags_container = QWidget(self.study_page)
        self.tags_container.setStyleSheet("background: transparent;")
        self.tags_layout = QHBoxLayout(self.tags_container)
        self.tags_layout.setContentsMargins(0, 0, 0, 0)
        self.tags_layout.setSpacing(6)
        self.tags_layout.addStretch(1)
        self.tags_container.hide()
        study_layout.addWidget(self.tags_container)

        self.body_stack.addWidget(self.study_page)

        # Page 1: Session complete
        self.complete_page = QWidget(self.body_stack)
        complete_layout = QVBoxLayout(self.complete_page)
        complete_layout.setContentsMargins(24, 24, 24, 24)
        complete_layout.setSpacing(10)
        complete_layout.addStretch(1)
        self._complete_icon = QLabel(self.complete_page)
        self._complete_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        complete_layout.addWidget(self._complete_icon)
        complete_title = SubtitleLabel("Session Complete", self.complete_page)
        complete_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        complete_layout.addWidget(complete_title)
        self.complete_summary = BodyLabel("", self.complete_page)
        self.complete_summary.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.complete_summary.setWordWrap(True)
        complete_layout.addWidget(self.complete_summary)

        complete_actions = QHBoxLayout()
        complete_actions.setSpacing(8)
        complete_actions.addStretch(1)
        self.review_again_btn = PushButton(load_qta_icon("mdi6.refresh"), "Review 'Again' Cards", self.complete_page)
        self.review_again_btn.clicked.connect(self._review_again_cards)
        complete_actions.addWidget(self.review_again_btn)
        self.study_again_btn = PrimaryPushButton(load_primary_qta_icon("mdi6.replay"), "Study Again", self.complete_page)
        self.study_again_btn.clicked.connect(self._study_again)
        complete_actions.addWidget(self.study_again_btn)
        complete_actions.addStretch(1)
        complete_layout.addLayout(complete_actions)
        complete_layout.addStretch(1)
        self.body_stack.addWidget(self.complete_page)

        # Footer action bar
        self._footer_sep = QFrame(self._shell)
        self._footer_sep.setFixedHeight(1)
        shell_layout.addWidget(self._footer_sep)

        footer = QWidget(self._shell)
        footer.setFixedHeight(54)
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(16, 8, 6, 8)
        footer_layout.setSpacing(8)

        self.previous = ToolButton(load_qta_icon("mdi6.chevron-left"), footer)
        self.previous.setFixedSize(34, 34)
        self.previous.setToolTip("Previous card (←)")
        self.previous.clicked.connect(lambda: self._step(-1))
        footer_layout.addWidget(self.previous)

        self.position = CaptionLabel("0 of 0", footer)
        self.position.setTextFormat(Qt.TextFormat.PlainText)
        footer_layout.addWidget(self.position)

        footer_layout.addStretch(1)

        self.flip = PrimaryPushButton(load_primary_qta_icon("mdi6.eye-outline"), "Show Answer", footer)
        self.flip.setMinimumWidth(168)
        self.flip.setFixedHeight(36)
        self.flip.clicked.connect(self._flip)
        footer_layout.addWidget(self.flip)

        self.hide_answer = PushButton(load_qta_icon("mdi6.eye-off-outline"), "Hide", footer)
        self.hide_answer.setFixedHeight(36)
        self.hide_answer.clicked.connect(self._flip)
        self.hide_answer.hide()
        footer_layout.addWidget(self.hide_answer)

        self.again_button = PushButton(load_qta_icon("mdi6.replay"), "Again", footer)
        self.again_button.setFixedHeight(36)
        self.again_button.setToolTip("Review again later (1)")
        self.again_button.clicked.connect(self._mark_again)
        self.again_button.hide()
        footer_layout.addWidget(self.again_button)

        self.good_button = PrimaryPushButton(load_primary_qta_icon("mdi6.check"), "Good", footer)
        self.good_button.setMinimumWidth(110)
        self.good_button.setFixedHeight(36)
        self.good_button.setToolTip("Mark reviewed and continue (2)")
        self.good_button.clicked.connect(self._mark_good)
        self.good_button.hide()
        footer_layout.addWidget(self.good_button)

        footer_layout.addStretch(1)

        self.next = ToolButton(load_qta_icon("mdi6.chevron-right"), footer)
        self.next.setFixedSize(34, 34)
        self.next.setToolTip("Next card (→)")
        self.next.clicked.connect(lambda: self._step(1))
        footer_layout.addWidget(self.next)

        self._size_grip = QSizeGrip(footer)
        self._size_grip.setFixedSize(14, 14)
        footer_layout.addWidget(self._size_grip, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom)

        shell_layout.addWidget(footer)

    def _disconnect_theme(self) -> None:
        try:
            qconfig.themeChanged.disconnect(self._apply_theme_styles)
        except (RuntimeError, TypeError):
            pass

    def closeEvent(self, event: object) -> None:
        self._disconnect_theme()
        super().closeEvent(event)  # type: ignore[arg-type]

    def load_cards(
        self,
        title: str,
        preview: CardPreview,
        *,
        selected_id: str = "",
        allow_copy: bool = False,
    ) -> None:
        self.title_label.setText(title or "Study Card")
        self.setWindowTitle(f"{title or 'Study Card'} — Anki Card")
        self._all_cards = list(preview.cards)
        self._allow_copy = allow_copy
        self.save_button.setVisible(allow_copy and bool(self._all_cards))

        decks = list(preview.decks) or list(dict.fromkeys(card.deck for card in self._all_cards if card.deck))
        self.deck_filter.blockSignals(True)
        self.deck_filter.clear()
        if len(decks) > 1:
            self.deck_filter.addItem(f"All decks ({len(self._all_cards)})", userData="")
            for deck in decks:
                self.deck_filter.addItem(deck, userData=deck)
            self.deck_filter.setCurrentIndex(0)
            self.deck_filter.show()
        else:
            self.deck_filter.hide()
        self.deck_filter.blockSignals(False)

        self._apply_deck_filter("", selected_id=selected_id)

    def _apply_deck_filter(self, deck: str, *, selected_id: str = "") -> None:
        self._deck_cards = [card for card in self._all_cards if not deck or card.deck == deck]
        self._study_cards = list(self._deck_cards)
        self._reviewed_ids.clear()
        self._again_ids.clear()
        self._index = next((i for i, card in enumerate(self._study_cards) if card.id == selected_id), 0)
        self._answer_visible = False
        self.body_stack.setCurrentWidget(self.study_page)
        self._render()

    def _on_deck_filtered(self) -> None:
        deck = str(self.deck_filter.currentData() or "")
        self._apply_deck_filter(deck)

    def _shuffle_cards(self) -> None:
        if len(self._study_cards) < 2:
            return
        random.shuffle(self._study_cards)
        self._index = 0
        self._answer_visible = False
        self.body_stack.setCurrentWidget(self.study_page)
        self._render()

    def _study_again(self) -> None:
        self._study_cards = list(self._deck_cards)
        self._reviewed_ids.clear()
        self._again_ids.clear()
        self._index = 0
        self._answer_visible = False
        self.body_stack.setCurrentWidget(self.study_page)
        self._render()

    def _review_again_cards(self) -> None:
        cards = [card for card in self._deck_cards if card.id in self._again_ids]
        if not cards:
            return
        self._study_cards = cards
        self._again_ids.clear()
        self._index = 0
        self._answer_visible = False
        self.body_stack.setCurrentWidget(self.study_page)
        self._render()

    def _current_card(self) -> Flashcard | None:
        if 0 <= self._index < len(self._study_cards):
            return self._study_cards[self._index]
        return None

    def _step(self, offset: int) -> None:
        if self.body_stack.currentWidget() is self.complete_page and offset < 0 and self._study_cards:
            self._index = len(self._study_cards) - 1
            self._answer_visible = False
            self.body_stack.setCurrentWidget(self.study_page)
            self._render()
            return
        target = self._index + offset
        if 0 <= target < len(self._study_cards):
            self._index = target
            self._answer_visible = False
            self._render()

    def _flip(self) -> None:
        if self.body_stack.currentWidget() is not self.study_page:
            return
        card = self._current_card()
        if card is None or not card.back:
            return
        self._answer_visible = not self._answer_visible
        self._render()

    def _mark_again(self) -> None:
        if card := self._current_card():
            self._again_ids.add(card.id)
            self._reviewed_ids.discard(card.id)
        self._advance_or_complete()

    def _mark_good(self) -> None:
        if card := self._current_card():
            self._reviewed_ids.add(card.id)
            self._again_ids.discard(card.id)
        self._advance_or_complete()

    def _advance_or_complete(self) -> None:
        if self._index + 1 < len(self._study_cards):
            self._index += 1
            self._answer_visible = False
            self._render()
        else:
            self._answer_visible = False
            self.body_stack.setCurrentWidget(self.complete_page)
            self.complete_summary.setText(
                f"Reviewed {len(self._reviewed_ids)} card(s)"
                + (f"  ·  {len(self._again_ids)} marked Again." if self._again_ids else ".")
            )
            self.review_again_btn.setVisible(bool(self._again_ids))
            self._render()

    def _save_current(self) -> None:
        if (card := self._current_card()) and card.front and card.back:
            self.save_requested.emit(card)

    def _on_pin_toggled(self, checked: bool) -> None:
        was_visible = self.isVisible()
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, checked)
        if was_visible:
            self.show()
            self.raise_()
        self._refresh_pin_icon()

    def _refresh_pin_icon(self) -> None:
        checked = self.pin_button.isChecked()
        if checked:
            self.pin_button.setIcon(load_primary_qta_icon("mdi6.pin"))
        else:
            self.pin_button.setIcon(load_qta_icon("mdi6.pin-outline"))

    def eventFilter(self, watched: object, event: object) -> bool:
        if isinstance(event, QMouseEvent) and event.button() == Qt.MouseButton.LeftButton:
            if event.type() == QEvent.Type.MouseButtonPress:
                self._press_pos = event.pos()
            elif event.type() == QEvent.Type.MouseButtonRelease and self._press_pos is not None:
                moved = (event.pos() - self._press_pos).manhattanLength()
                self._press_pos = None
                if moved <= 5 and not (self.front_label.hasSelectedText() or self.back_label.hasSelectedText()):
                    self._flip()
        return super().eventFilter(watched, event)  # type: ignore[arg-type]

    def mousePressEvent(self, event: QMouseEvent | None) -> None:
        if event is not None and event.button() == Qt.MouseButton.LeftButton:
            if self._header.geometry().contains(self._shell.mapFrom(self, event.position().toPoint())):
                self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent | None) -> None:
        if event is not None and self._drag_pos is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent | None) -> None:
        self._drag_pos = None
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event: QKeyEvent | None) -> None:
        if event is None:
            return
        key = event.key()
        if key == Qt.Key.Key_Escape:
            self.close()
            event.accept()
            return
        if self.body_stack.currentWidget() is self.study_page:
            if key == Qt.Key.Key_Space:
                self._flip()
                event.accept()
                return
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                if self._answer_visible:
                    self._mark_good()
                else:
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
        super().keyPressEvent(event)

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
        front_px = 34 if front_len <= 18 else (26 if front_len <= 60 else (20 if front_len <= 140 else 16))
        front_font = self.front_label.font()
        front_font.setPixelSize(front_px)
        front_font.setWeight(600 if front_len <= 80 else 500)
        self.front_label.setFont(front_font)

        back_len = len(back)
        back_px = 22 if back_len <= 60 else 17
        back_font = self.back_label.font()
        back_font.setPixelSize(back_px)
        back_font.setWeight(400)
        self.back_label.setFont(back_font)

    def _apply_theme_styles(self) -> None:
        dark = isDarkTheme()
        accent = themeColor()
        accent_hex = accent.name()
        accent_fg = _contrast_fg(accent)

        shell_bg = "#1e1e20" if dark else "#ffffff"
        shell_border = "rgba(255, 255, 255, 0.13)" if dark else "rgba(0, 0, 0, 0.12)"
        self._shell.setStyleSheet(
            f"QFrame#AnkiCardShell {{ background-color: {shell_bg}; "
            f"border: 1px solid {shell_border}; border-radius: 16px; }}"
        )

        divider_color = "rgba(255, 255, 255, 0.12)" if dark else "rgba(0, 0, 0, 0.10)"
        self.answer_divider.setStyleSheet(f"background-color: {divider_color}; border: none; margin: 0 36px;")
        self._footer_sep.setStyleSheet(f"background-color: {divider_color}; border: none;")

        pill_bg = "rgba(255, 255, 255, 0.08)" if dark else "rgba(0, 0, 0, 0.06)"
        pill_fg = "rgba(244, 244, 244, 0.80)" if dark else "rgba(28, 28, 28, 0.72)"
        self.position_pill.setStyleSheet(
            f"background-color: {pill_bg}; color: {pill_fg}; "
            "border-radius: 9px; padding: 2px 9px; font-size: 11px; font-weight: 600;"
        )
        self.deck_badge.setStyleSheet(
            f"background-color: {pill_bg}; color: {pill_fg}; "
            "border-radius: 9px; padding: 2px 9px; font-size: 11px; font-weight: 600;"
        )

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

        front_fg = "#f4f4f4" if dark else "#18181b"
        back_fg = "#e4e4e7" if dark else "#27272a"
        muted_fg = "rgba(244, 244, 244, 0.55)" if dark else "rgba(28, 28, 28, 0.55)"
        self.front_label.setStyleSheet(f"color: {front_fg}; background: transparent;")
        self.back_label.setStyleSheet(f"color: {back_fg}; background: transparent;")
        self.shortcut_hint.setStyleSheet(f"color: {muted_fg}; background: transparent;")
        self._complete_icon.setPixmap(load_colored_qta_icon("mdi6.check-decagram-outline", accent_hex).pixmap(48, 48))

        self._style_tag_pills()
        self._refresh_pin_icon()

    def _render(self) -> None:
        total = len(self._study_cards)
        in_complete = self.body_stack.currentWidget() is self.complete_page
        card = self._current_card() if not in_complete else None
        has_back = card is not None and bool(card.back)

        self.shuffle_button.setEnabled(total > 1)
        self.save_button.setEnabled(card is not None and bool(card.front and card.back))

        if in_complete:
            self.position_pill.setText(f"{total:,} / {total:,}")
            self.position.setText("Done")
            self.progress_bar.setRange(0, max(1, total))
            self.progress_bar.setValue(total)
            self.previous.setEnabled(total > 0)
            self.next.setEnabled(False)
            self.flip.hide()
            self.hide_answer.hide()
            self.again_button.hide()
            self.good_button.hide()
            self._apply_theme_styles()
            return

        if card is not None:
            pos = self._index + 1
            self.position_pill.setText(f"{pos:,} / {total:,}")
            self.position.setText(f"{pos:,} of {total:,}")
            self.progress_bar.setRange(0, max(1, total))
            self.progress_bar.setValue(pos)
            self.previous.setEnabled(self._index > 0)
            self.next.setEnabled(self._index + 1 < total)
        else:
            self.position_pill.setText("0 / 0")
            self.position.setText("No cards")
            self.progress_bar.setRange(0, 1)
            self.progress_bar.setValue(0)
            self.previous.setEnabled(False)
            self.next.setEnabled(False)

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
            self.answer_divider.setVisible(show_answer)
            self.back_label.setText(card.back)
            self.back_label.setVisible(show_answer)
            self._update_tag_pills(card.tags)
        else:
            self.deck_badge.hide()
            self.front_label.setText("No cards available")
            self.answer_divider.hide()
            self.back_label.clear()
            self.back_label.hide()
            self._update_tag_pills(())

        self._apply_theme_styles()
