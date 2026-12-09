"""Helpers for building Fluent setting-card based settings pages."""

from __future__ import annotations

from collections.abc import Callable

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget
from qfluentwidgets import SettingCard, SwitchSettingCard


def _enable_card_text_wrapping(card: SettingCard, *, max_text_width: int = 560) -> None:
    """Allow long title/description text on Fluent setting cards to wrap instead of overflowing."""
    existing = getattr(card, "_text_container", None)
    if existing is not None:
        existing.setMaximumWidth(max_text_width)
        return

    has_content = bool(getattr(card, "contentLabel", None) and card.contentLabel.text())
    card.setMinimumWidth(0)
    card.setMinimumHeight(70 if has_content else 50)
    card.setMaximumHeight(16777215)
    card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

    h_box = getattr(card, "hBoxLayout", None)
    v_box = getattr(card, "vBoxLayout", None)
    if h_box is None or v_box is None:
        return

    h_box.setAlignment(Qt.AlignmentFlag(0))

    vbox_idx = -1
    for i in range(h_box.count()):
        item = h_box.itemAt(i)
        if item is not None and item.layout() is v_box:
            vbox_idx = i
            h_box.takeAt(i)
            break

    for i in range(h_box.count() - 1, -1, -1):
        item = h_box.itemAt(i)
        if item is not None and item.spacerItem() is not None and h_box.stretch(i) > 0:
            h_box.takeAt(i)

    v_box.setAlignment(Qt.AlignmentFlag(0))
    v_box.setContentsMargins(0, 12, 0, 12)
    v_box.setSpacing(2)
    for attr in ("titleLabel", "contentLabel"):
        label = getattr(card, attr, None)
        if isinstance(label, QLabel):
            v_box.setAlignment(label, Qt.AlignmentFlag(0))
            label.setWordWrap(True)
            label.setMaximumWidth(16777215)
            label.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
            )
    v_box.insertStretch(0, 1)
    v_box.addStretch(1)

    text_container = QWidget(card)
    text_container.setStyleSheet("background: transparent;")
    text_container.setLayout(v_box)
    text_container.setMaximumWidth(max_text_width)
    text_container.setSizePolicy(
        QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
    )
    card._text_container = text_container  # type: ignore[attr-defined]

    insert_at = vbox_idx if vbox_idx >= 0 else 2
    h_box.insertWidget(insert_at, text_container, 100)
    h_box.insertStretch(insert_at + 1, 1)

    for i in range(h_box.count()):
        item = h_box.itemAt(i)
        if item is None or item.widget() is None:
            continue
        w = item.widget()
        if w is text_container:
            continue
        if w is getattr(card, "iconLabel", None):
            h_box.setAlignment(w, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        else:
            h_box.setAlignment(w, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)


class WidgetSettingCard(SettingCard):
    """Setting card with a custom trailing widget."""

    def __init__(
        self,
        icon: object,
        title: str,
        content: str | None,
        widget: QWidget,
        parent: QWidget | None = None,
        *,
        stretch: int = 0,
    ) -> None:
        super().__init__(icon, title, content, parent)
        self.controlWidget = widget
        self.hBoxLayout.addWidget(
            widget, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        self.hBoxLayout.addSpacing(16)
        _enable_card_text_wrapping(self)


class SettingsCardGroup(QWidget):
    """Simpler settings-card section that behaves well inside scroll areas."""

    def __init__(self, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.titleLabel = QLabel(title, self)
        self.vBoxLayout = QVBoxLayout(self)
        self.cardsLayout = QVBoxLayout()

        self.vBoxLayout.setContentsMargins(0, 0, 0, 0)
        self.vBoxLayout.setSpacing(10)
        self.cardsLayout.setContentsMargins(0, 0, 0, 0)
        self.cardsLayout.setSpacing(2)

        self.titleLabel.setStyleSheet("font-size: 20px; font-weight: 600;")
        self.vBoxLayout.addWidget(self.titleLabel)
        self.vBoxLayout.addLayout(self.cardsLayout)
        self.vBoxLayout.addStretch(1)

        self.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )

    def addSettingCard(self, card: QWidget) -> None:
        """Add one setting card to the section."""
        card.setParent(self)
        self.cardsLayout.addWidget(card)

    def addSettingCards(self, cards: list[QWidget]) -> None:
        """Add multiple setting cards to the section."""
        for card in cards:
            self.addSettingCard(card)


def make_switch_setting_card(
    *,
    icon: object,
    title: str,
    content: str,
    checked: bool,
    on_changed: Callable[[bool], None],
    parent: QWidget | None = None,
) -> SwitchSettingCard:
    """Build a switch setting card bound to a callback."""
    card = SwitchSettingCard(icon, title, content, parent=parent)
    _enable_card_text_wrapping(card)
    card.setChecked(checked)
    card.checkedChanged.connect(on_changed)
    return card


def make_row_widget(*widgets: QWidget, stretch_first: bool = True) -> QWidget:
    """Create a compact trailing row widget for setting cards."""
    row = QWidget()
    layout = QHBoxLayout(row)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(8)
    if stretch_first:
        layout.addStretch(1)
    for widget in widgets:
        layout.addWidget(widget)
    return row
