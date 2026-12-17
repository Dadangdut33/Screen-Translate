"""Compact Fluent Anki study card widget reusable inside the Reader sidebar."""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QEvent, QPoint, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QKeySequence, QMouseEvent, QPixmap, QShortcut
from PyQt6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QSizePolicy,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    Action,
    CaptionLabel,
    FlowLayout,
    PrimaryPushButton,
    PushButton,
    RoundMenu,
    SmoothScrollArea,
    ToggleToolButton,
    TransparentToolButton,
    isDarkTheme,
    qconfig,
    themeColor,
)

from screen_translate.core.anki import Flashcard, is_card_due, next_interval_label
from screen_translate.ui.pronunciation_player import get_pronunciation_player
from screen_translate.ui.widgets import bind_toggle_qta_icon, load_primary_qta_icon, load_qta_icon


def _contrast_fg(color: QColor) -> str:
    luma = 0.299 * color.red() + 0.587 * color.green() + 0.114 * color.blue()
    return "#111111" if luma > 155 else "#FFFFFF"


class StudyCardWidget(QWidget):
    """Compact single-card Anki study widget with reveal gate, SM-2 labels, media, and scoped shortcuts."""

    prev_requested = pyqtSignal()
    next_requested = pyqtSignal()
    rating_submitted = pyqtSignal(str)  # "again" | "good"
    shuffle_requested = pyqtSignal()
    due_filter_toggled = pyqtSignal(bool)
    edit_requested = pyqtSignal(object)  # Flashcard
    toggle_link_requested = pyqtSignal(object)  # Flashcard
    source_jump_requested = pyqtSignal(int)
    open_anki_page_requested = pyqtSignal()
    expand_window_requested = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setStyleSheet("background: transparent;")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self._card: Flashcard | None = None
        self._linked = False
        self._source_unit: int | None = None
        self._unit_label = "Chapter"
        self._index = 0
        self._total = 0
        self._answer_visible = False
        self._is_speaking = False
        self._press_pos: QPoint | None = None
        self._tag_pills: list[QLabel] = []
        self._signals_connected = False

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        # Card container takes most of the vertical space
        self.card_surface = QFrame(self)
        self.card_surface.setObjectName("ReaderStudyCardSurface")
        surf = QVBoxLayout(self.card_surface)
        surf.setContentsMargins(10, 8, 10, 8)
        surf.setSpacing(6)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)
        self.status_pill = CaptionLabel("New", self.card_surface)
        top.addWidget(self.status_pill)
        self.deck_lbl = CaptionLabel("", self.card_surface)
        self.deck_lbl.setWordWrap(False)
        top.addWidget(self.deck_lbl, 1)

        self.audio_btn = TransparentToolButton(load_qta_icon("mdi6.volume-high"), self.card_surface)
        self.audio_btn.setFixedSize(26, 26)
        self.audio_btn.setToolTip("Speak front word (R)")
        self.audio_btn.setAccessibleName("Speak flashcard")
        self.audio_btn.clicked.connect(self.speak_current_card)
        top.addWidget(self.audio_btn)

        self.more_btn = TransparentToolButton(load_qta_icon("mdi6.dots-horizontal"), self.card_surface)
        self.more_btn.setFixedSize(26, 26)
        self.more_btn.setToolTip("Card actions…")
        self.more_btn.setAccessibleName("Card actions")
        self.more_btn.clicked.connect(self._show_actions_menu)
        top.addWidget(self.more_btn)
        surf.addLayout(top)

        self.card_scroll = SmoothScrollArea(self.card_surface)
        self.card_scroll.enableTransparentBackground()
        self.card_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.card_scroll.setWidgetResizable(True)
        self.card_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        if vp := self.card_scroll.viewport():
            vp.setStyleSheet("background: transparent;")
            vp.installEventFilter(self)

        face_host = QWidget(self.card_scroll)
        face_host.setStyleSheet("background: transparent;")
        face_host.installEventFilter(self)
        face_lay = QVBoxLayout(face_host)
        face_lay.setContentsMargins(6, 8, 6, 8)
        face_lay.setSpacing(10)
        face_lay.addStretch(1)

        self.front_label = QLabel("", face_host)
        self.front_label.setAccessibleName("Study card front")
        self.front_label.setTextFormat(Qt.TextFormat.PlainText)
        self.front_label.setWordWrap(True)
        self.front_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.front_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.front_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.front_label.installEventFilter(self)
        face_lay.addWidget(self.front_label)

        self.sentence_label = QLabel("", face_host)
        self.sentence_label.setAccessibleName("Study card context sentence")
        self.sentence_label.setTextFormat(Qt.TextFormat.PlainText)
        self.sentence_label.setWordWrap(True)
        self.sentence_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.sentence_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.sentence_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.sentence_label.installEventFilter(self)
        self.sentence_label.hide()
        face_lay.addWidget(self.sentence_label)

        self.answer_divider = QFrame(face_host)
        self.answer_divider.setFrameShape(QFrame.Shape.HLine)
        self.answer_divider.setFixedHeight(1)
        self.answer_divider.hide()
        face_lay.addWidget(self.answer_divider)

        self.back_label = QLabel("", face_host)
        self.back_label.setAccessibleName("Study card back")
        self.back_label.setTextFormat(Qt.TextFormat.PlainText)
        self.back_label.setWordWrap(True)
        self.back_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.back_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.back_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.back_label.installEventFilter(self)
        self.back_label.hide()
        face_lay.addWidget(self.back_label)

        self.image_label = QLabel(face_host)
        self.image_label.setAccessibleName("Study card image")
        self.image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image_label.hide()
        face_lay.addWidget(self.image_label)

        self.media_fallback_lbl = CaptionLabel("", face_host)
        self.media_fallback_lbl.setWordWrap(True)
        self.media_fallback_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.media_fallback_lbl.hide()
        face_lay.addWidget(self.media_fallback_lbl)

        face_lay.addStretch(1)
        self.card_scroll.setWidget(face_host)
        surf.addWidget(self.card_scroll, 1)

        self.tags_host = QWidget(self.card_surface)
        self.tags_host.setStyleSheet("background: transparent;")
        self.tags_flow = FlowLayout(self.tags_host, needAni=False)
        self.tags_flow.setContentsMargins(0, 0, 0, 0)
        self.tags_flow.setHorizontalSpacing(4)
        self.tags_flow.setVerticalSpacing(4)
        self.tags_host.hide()
        surf.addWidget(self.tags_host)

        root.addWidget(self.card_surface, 1)

        # Reveal button + SM-2 rating controls
        self.reveal_btn = PrimaryPushButton(load_primary_qta_icon("mdi6.eye-outline"), "Show answer", self)
        self.reveal_btn.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.reveal_btn.setMinimumWidth(100)
        self.reveal_btn.setAccessibleName("Show flashcard answer")
        self.reveal_btn.clicked.connect(self.toggle_answer)
        root.addWidget(self.reveal_btn)

        rate_row = QHBoxLayout()
        rate_row.setContentsMargins(0, 0, 0, 0)
        rate_row.setSpacing(6)
        self.again_btn = PushButton("Again", self)
        self.again_btn.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.again_btn.setMinimumWidth(68)
        self.again_btn.setToolTip("Mark card to review again soon (1)")
        self.again_btn.setAccessibleName("Rate card Again")
        self.again_btn.clicked.connect(lambda _c=False: self.rating_submitted.emit("again"))
        rate_row.addWidget(self.again_btn, 1)

        self.good_btn = PushButton("Good", self)
        self.good_btn.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.good_btn.setMinimumWidth(68)
        self.good_btn.setToolTip("Schedule next interval with Good rating (2)")
        self.good_btn.setAccessibleName("Rate card Good")
        self.good_btn.clicked.connect(lambda _c=False: self.rating_submitted.emit("good"))
        rate_row.addWidget(self.good_btn, 1)
        root.addLayout(rate_row)

        # Navigation, due filter, shuffle, expand controls
        nav_row = QHBoxLayout()
        nav_row.setContentsMargins(0, 0, 0, 0)
        nav_row.setSpacing(4)
        self.due_btn = ToggleToolButton(self)
        bind_toggle_qta_icon(self.due_btn, "mdi6.clock-alert-outline")
        self.due_btn.setToolTip("Show due cards only")
        self.due_btn.setAccessibleName("Filter due cards only")
        self.due_btn.toggled.connect(self.due_filter_toggled.emit)
        nav_row.addWidget(self.due_btn)

        self.shuffle_btn = TransparentToolButton(load_qta_icon("mdi6.shuffle-variant"), self)
        self.shuffle_btn.setToolTip("Shuffle study deck")
        self.shuffle_btn.setAccessibleName("Shuffle cards")
        self.shuffle_btn.clicked.connect(self.shuffle_requested.emit)
        nav_row.addWidget(self.shuffle_btn)

        nav_row.addStretch(1)

        self.prev_btn = TransparentToolButton(load_qta_icon("mdi6.chevron-left"), self)
        self.prev_btn.setToolTip("Previous card (Left arrow)")
        self.prev_btn.setAccessibleName("Previous study card")
        self.prev_btn.clicked.connect(self.prev_requested.emit)
        nav_row.addWidget(self.prev_btn)

        self.progress_lbl = CaptionLabel("0 / 0", self)
        self.progress_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        nav_row.addWidget(self.progress_lbl)

        self.next_btn = TransparentToolButton(load_qta_icon("mdi6.chevron-right"), self)
        self.next_btn.setToolTip("Next card (Right arrow)")
        self.next_btn.setAccessibleName("Next study card")
        self.next_btn.clicked.connect(self.next_requested.emit)
        nav_row.addWidget(self.next_btn)

        nav_row.addStretch(1)

        self.expand_btn = TransparentToolButton(load_qta_icon("mdi6.arrow-expand"), self)
        self.expand_btn.setToolTip("Expand into Card Window")
        self.expand_btn.setAccessibleName("Expand Card Window")
        self.expand_btn.clicked.connect(self.expand_window_requested.emit)
        nav_row.addWidget(self.expand_btn)
        root.addLayout(nav_row)

        self.source_btn = TransparentToolButton(load_qta_icon("mdi6.book-open-page-variant-outline"), self)
        self.source_btn.setVisible(False)
        self.source_btn.setToolTip("Jump to book passage where card was saved")
        self.source_btn.setAccessibleName("Go to source passage")
        self.source_btn.clicked.connect(
            lambda _c=False: self.source_jump_requested.emit(self._source_unit)
            if self._source_unit is not None
            else None
        )

        src_row = QHBoxLayout()
        src_row.setContentsMargins(0, 0, 0, 0)
        src_row.setSpacing(6)
        src_row.addWidget(self.source_btn)
        self.source_lbl = CaptionLabel("", self)
        src_row.addWidget(self.source_lbl, 1)
        root.addLayout(src_row)

        self._shortcuts: list[QShortcut] = []
        self._bind_scoped_shortcuts()
        self._connect_runtime_signals()
        self.destroyed.connect(self._disconnect_signals)
        self._apply_theme_styles()
        self._render()

    def _bind_scoped_shortcuts(self) -> None:
        bindings = (
            ("Space", self._on_space_shortcut),
            ("Left", self._on_prev_shortcut),
            ("Right", self._on_next_shortcut),
            ("1", lambda: self._on_rate_shortcut("again")),
            ("2", lambda: self._on_rate_shortcut("good")),
            ("R", self._on_speak_shortcut),
        )
        for key, fn in bindings:
            sc = QShortcut(QKeySequence(key), self)
            sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            sc.activated.connect(fn)
            self._shortcuts.append(sc)

    @staticmethod
    def _text_input_has_focus() -> bool:
        fw = QApplication.focusWidget()
        return isinstance(fw, (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox))

    def _on_space_shortcut(self) -> None:
        if self.isVisible() and self._card is not None and not self._text_input_has_focus():
            self.toggle_answer()

    def _on_prev_shortcut(self) -> None:
        if self.isVisible() and self._card is not None and not self._text_input_has_focus():
            self.prev_requested.emit()

    def _on_next_shortcut(self) -> None:
        if self.isVisible() and self._card is not None and not self._text_input_has_focus():
            self.next_requested.emit()

    def _on_rate_shortcut(self, rating: str) -> None:
        if self.isVisible() and self._card is not None and self._answer_visible and not self._text_input_has_focus():
            self.rating_submitted.emit(rating)

    def _on_speak_shortcut(self) -> None:
        if self.isVisible() and self._card is not None and not self._text_input_has_focus():
            self.speak_current_card()

    def _connect_runtime_signals(self) -> None:
        if self._signals_connected:
            return
        qconfig.themeChanged.connect(self._apply_theme_styles)
        player = get_pronunciation_player()
        player.playback_started.connect(self._on_playback_started)
        player.playback_finished.connect(self._on_playback_finished)
        player.playback_failed.connect(self._on_playback_finished)
        self._signals_connected = True

    def _disconnect_signals(self) -> None:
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
        self._signals_connected = False

    def set_card(
        self,
        card: Flashcard | None,
        *,
        index: int = 0,
        total: int = 0,
        linked: bool = False,
        source_unit: int | None = None,
        unit_label: str = "Chapter",
        reset_answer: bool = True,
    ) -> None:
        prev_id = self._card.id if self._card else ""
        self._card = card
        self._index = index
        self._total = total
        self._linked = linked
        self._source_unit = source_unit
        self._unit_label = unit_label
        if reset_answer or (card is not None and card.id != prev_id):
            self._answer_visible = False
        self._render()

    def toggle_answer(self) -> None:
        if self._card is None:
            return
        self._answer_visible = not self._answer_visible
        self._render()

    def speak_current_card(self) -> None:
        if self._card is None:
            return
        spoken = next((line.strip() for line in self._card.front.splitlines() if line.strip()), "")
        audio = self._card.audio_path if (self._card.audio_path and Path(self._card.audio_path).is_file()) else ""
        if spoken or audio:
            get_pronunciation_player().speak(spoken, language="auto", audio_path=audio)

    def _on_playback_started(self, _text: str) -> None:
        self._is_speaking = True
        self.audio_btn.setEnabled(False)

    def _on_playback_finished(self, _arg: object = None) -> None:
        self._is_speaking = False
        self.audio_btn.setEnabled(self._card is not None and bool(self._card.front.strip() or self._card.audio_path))

    def _show_actions_menu(self) -> None:
        if self._card is None:
            return
        card = self._card
        menu = RoundMenu(parent=self)
        menu.addAction(
            Action(
                load_qta_icon("mdi6.pencil-outline"),
                "Edit card…",
                menu,
                triggered=lambda _c=False, c=card: self.edit_requested.emit(c),
            )
        )
        menu.addAction(
            Action(
                load_qta_icon("mdi6.link-variant-off" if self._linked else "mdi6.link-variant"),
                "Unlink from book" if self._linked else "Link to book",
                menu,
                triggered=lambda _c=False, c=card: self.toggle_link_requested.emit(c),
            )
        )
        if self._source_unit is not None:
            u = self._source_unit
            menu.addAction(
                Action(
                    load_qta_icon("mdi6.book-open-page-variant-outline"),
                    f"Go to {self._unit_label} {u + 1}",
                    menu,
                    triggered=lambda _c=False, unit=u: self.source_jump_requested.emit(unit),
                )
            )
        menu.addSeparator()
        menu.addAction(
            Action(
                load_qta_icon("mdi6.arrow-expand"),
                "Expand in Card Window",
                menu,
                triggered=lambda _c=False: self.expand_window_requested.emit(),
            )
        )
        menu.addAction(
            Action(
                load_qta_icon("mdi6.cards-outline"),
                "Open Anki page",
                menu,
                triggered=lambda _c=False: self.open_anki_page_requested.emit(),
            )
        )
        menu.exec(self.more_btn.mapToGlobal(QPoint(0, self.more_btn.height())))
        menu.deleteLater()

    def _rebuild_tags(self, tags: tuple[str, ...]) -> None:
        for pill in self._tag_pills:
            self.tags_flow.removeWidget(pill)
            pill.deleteLater()
        self._tag_pills.clear()
        for tag in tags:
            lbl = QLabel(f"#{tag}", self.tags_host)
            self._tag_pills.append(lbl)
            self.tags_flow.addWidget(lbl)
        self.tags_host.setVisible(bool(tags))
        self._apply_tag_styles()

    def _apply_tag_styles(self) -> None:
        dark = isDarkTheme()
        bg = "rgba(255, 255, 255, 0.08)" if dark else "rgba(0, 0, 0, 0.06)"
        fg = "rgba(244, 244, 244, 0.85)" if dark else "rgba(28, 28, 28, 0.82)"
        qss = f"background-color: {bg}; color: {fg}; border-radius: 8px; padding: 2px 7px; font-size: 11px;"
        for pill in self._tag_pills:
            pill.setStyleSheet(qss)

    def _apply_theme_styles(self) -> None:
        dark = isDarkTheme()
        accent = themeColor()
        accent_fg = _contrast_fg(accent)
        surf_bg = "rgba(255, 255, 255, 0.05)" if dark else "rgba(255, 255, 255, 0.96)"
        surf_bd = "rgba(255, 255, 255, 0.11)" if dark else "rgba(0, 0, 0, 0.10)"
        self.card_surface.setStyleSheet(
            f"QFrame#ReaderStudyCardSurface {{ background-color: {surf_bg}; "
            f"border: 1px solid {surf_bd}; border-radius: 10px; }}"
        )
        divider_c = "rgba(255, 255, 255, 0.12)" if dark else "rgba(0, 0, 0, 0.10)"
        self.answer_divider.setStyleSheet(f"background-color: {divider_c}; border: none; margin: 0 18px;")

        fg = "#F4F4F5" if dark else "#18181B"
        muted = "rgba(244, 244, 245, 0.72)" if dark else "rgba(24, 24, 27, 0.72)"
        self.front_label.setStyleSheet(f"color: {fg}; background: transparent; font-size: 18px; font-weight: 600;")
        self.sentence_label.setStyleSheet(f"color: {muted}; background: transparent; font-size: 13px;")
        self.back_label.setStyleSheet(f"color: {fg}; background: transparent; font-size: 16px; font-weight: 500;")
        if self._card and self._card.study_status != "known" and is_card_due(self._card):
            p_bg = accent.name()
            p_fg = accent_fg
        else:
            p_bg = "rgba(255, 255, 255, 0.09)" if dark else "rgba(0, 0, 0, 0.06)"
            p_fg = fg
        self.status_pill.setStyleSheet(
            f"background-color: {p_bg}; color: {p_fg}; border-radius: 8px; padding: 2px 8px; font-weight: 600;"
        )
        self._apply_tag_styles()

    def _render(self) -> None:
        card = self._card
        has_card = card is not None
        self.more_btn.setEnabled(has_card)
        self.expand_btn.setEnabled(has_card)
        self.reveal_btn.setEnabled(has_card)
        self.prev_btn.setEnabled(has_card and self._total > 1)
        self.next_btn.setEnabled(has_card and self._total > 1)
        self.shuffle_btn.setEnabled(self._total > 1)
        self.progress_lbl.setText(f"{self._index + 1} / {self._total}" if has_card and self._total > 0 else "0 / 0")

        if card is None:
            self.status_pill.setText("Empty")
            self.deck_lbl.clear()
            self.front_label.setText("No cards available")
            self.sentence_label.hide()
            self.answer_divider.hide()
            self.back_label.hide()
            self.image_label.hide()
            self.media_fallback_lbl.hide()
            self._rebuild_tags(())
            self.audio_btn.setEnabled(False)
            self.again_btn.setText("Again")
            self.good_btn.setText("Good")
            self.again_btn.setEnabled(False)
            self.good_btn.setEnabled(False)
            self.source_btn.setVisible(False)
            self.source_lbl.clear()
            return

        status_text = card.study_status.title()
        if is_card_due(card) and card.study_status != "known":
            status_text += " · Due"
        elif card.interval_days > 0:
            status_text += f" · {card.interval_days}d"
        self.status_pill.setText(status_text)
        self.deck_lbl.setText(card.deck)

        self.front_label.setText(card.front or "(Empty front)")
        self.sentence_label.setText(card.sentence)
        self.sentence_label.setVisible(bool(card.sentence))

        show_ans = self._answer_visible
        self.answer_divider.setVisible(show_ans)
        self.back_label.setText(card.back or "(No back text)")
        self.back_label.setVisible(show_ans)

        self.image_label.hide()
        self.media_fallback_lbl.hide()
        if show_ans and card.image_path:
            img_path = Path(card.image_path)
            if img_path.is_file():
                pm = QPixmap(str(img_path))
                if not pm.isNull():
                    self.image_label.setPixmap(
                        pm.scaled(220, 140, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
                    )
                    self.image_label.show()
                else:
                    self.media_fallback_lbl.setText("Image preview unavailable")
                    self.media_fallback_lbl.show()
            else:
                self.media_fallback_lbl.setText("Attached screenshot not found")
                self.media_fallback_lbl.show()

        self._rebuild_tags(card.tags)
        audio_missing = bool(card.audio_path and not Path(card.audio_path).is_file())
        self.audio_btn.setEnabled((not self._is_speaking) and bool(card.front.strip() or card.audio_path))
        self.audio_btn.setToolTip(
            "Saved audio file missing — using speech fallback (R)" if audio_missing else "Speak card front (R)"
        )

        self.reveal_btn.setText("Hide answer" if show_ans else "Show answer")
        self.again_btn.setText(f"Again ({next_interval_label(card, 'again')})")
        self.good_btn.setText(f"Good ({next_interval_label(card, 'good')})")
        self.again_btn.setEnabled(show_ans)
        self.good_btn.setEnabled(show_ans)

        if self._source_unit is not None:
            self.source_btn.setVisible(True)
            self.source_lbl.setText(f"{self._unit_label} {self._source_unit + 1} · Go to source")
        else:
            self.source_btn.setVisible(False)
            self.source_lbl.clear()

        self._apply_theme_styles()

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
                    self.toggle_answer()
        return super().eventFilter(watched, event)  # type: ignore[arg-type]
