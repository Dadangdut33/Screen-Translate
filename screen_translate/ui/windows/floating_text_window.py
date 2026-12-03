"""Detached floating text windows (query / result display)."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Literal

from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtGui import (
    QColor,
    QContextMenuEvent,
    QFont,
    QMouseEvent,
    QPainter,
    QPalette,
)
from PyQt6.QtWidgets import (
    QApplication,
    QColorDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)
from qfluentwidgets import Slider

from screen_translate.ui.theme.style_sheet import StyleSheet
from screen_translate.ui.widgets.dictionary_text_edit import DictionaryTextEdit

if TYPE_CHECKING:
    from screen_translate.ui.controller import AppController

logger = logging.getLogger(__name__)

WindowRole = Literal["q", "res"]


class _FloatingDictionaryView(DictionaryTextEdit):
    """Transparent read-only DictionaryTextEdit that also lets dragging move the parent window."""

    def __init__(self, owner: DetachedWindow) -> None:
        super().__init__(owner)
        self._owner = owner
        self._drag_origin: QPoint | None = None
        self._drag_offset: QPoint | None = None
        self.setReadOnly(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        self.setAutoFillBackground(False)
        self.viewport().setAutoFillBackground(False)

    # Compatibility shims with QLabel API used across tests/helpers
    def text(self) -> str:
        return self.toPlainText()

    def setText(self, text: str) -> None:
        self.setPlainText(text)

    def hasSelectedText(self) -> bool:
        return self.textCursor().hasSelection()

    def selectedText(self) -> str:
        return self.textCursor().selectedText()

    def setSelection(self, start: int, length: int) -> None:
        cursor = self.textCursor()
        cursor.setPosition(max(0, start))
        cursor.setPosition(max(0, start + length), cursor.MoveMode.KeepAnchor)
        self.setTextCursor(cursor)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_origin = event.globalPosition().toPoint()
            self._drag_offset = self._drag_origin - self._owner.frameGeometry().topLeft()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if (
            self._drag_offset is not None
            and event.buttons() == Qt.MouseButton.LeftButton
            and self._drag_origin is not None
            and (event.globalPosition().toPoint() - self._drag_origin).manhattanLength() > 4
        ):
            self._press_pos = None
            self._press_word = ""
            self._owner.move(event.globalPosition().toPoint() - self._drag_offset)
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        self._drag_origin = None
        self._drag_offset = None
        super().mouseReleaseEvent(event)


class DetachedWindow(QWidget):
    """Floating, frameless overlay that displays OCR/translation text.

    Two instances are created: one for the recognised query text ("q")
    and one for the translated result ("res").  Both support opacity
    control, drag, and a right-click context menu.
    """

    def __init__(
        self,
        controller: AppController,
        role: WindowRole,
        parent: QWidget | None = None,
    ) -> None:
        """Create the detached window.

        Args:
            controller: Application controller.
            role: ``"q"`` for query/OCR text, ``"res"`` for translation result.
            parent: Optional Qt parent.
        """
        super().__init__(
            parent,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint,
        )
        self.controller = controller
        self.role = role
        self._drag_pos: QPoint | None = None
        self._opacity = 1.0
        self._text = ""
        self._pinned = True
        self._always_on_top = True
        self._font_color = QColor("#FFFFFF")
        self._background_color = QColor("#000000")
        StyleSheet.FLOATING_WINDOW.apply(self)

        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.resize(600, 120)
        self._build_ui()
        self._apply_settings()

    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)

        self._label = _FloatingDictionaryView(self)
        self._label.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        dict_on = bool(self.controller.settings.get("dictionary_hover_mode", True))
        self._label.set_dictionary_hover_mode(dict_on)
        self._label.word_clicked.connect(self._on_word_clicked)
        layout.addWidget(self._label)

    def sync_dictionary_hover_mode(self, enabled: bool) -> None:
        """Keep floating window's hover dictionary mode synced with controller."""
        self._label.set_dictionary_hover_mode(bool(enabled))

    def _dictionary_hover_enabled(self) -> bool:
        if hasattr(self.controller, "dictionary_hover_mode"):
            return bool(self.controller.dictionary_hover_mode())
        return bool(self.controller.settings.get("dictionary_hover_mode", True))

    def _on_dict_mode_toggled(self, checked: bool) -> None:
        flag = bool(checked)
        if hasattr(self.controller, "set_dictionary_hover_mode"):
            self.controller.set_dictionary_hover_mode(flag)
        else:
            self.controller.settings.set("dictionary_hover_mode", flag)
            self.sync_dictionary_hover_mode(flag)

    def _on_word_clicked(self, word: str, global_pos: QPoint) -> None:
        lang = (
            str(self.controller.settings.get("sourceLang", "auto"))
            if self.role == "q"
            else str(self.controller.settings.get("targetLang", "en"))
        )
        if hasattr(self.controller, "lookup_dictionary_word"):
            self.controller.lookup_dictionary_word(word, language=lang, anchor_pos=global_pos)

    def _apply_settings(self) -> None:
        """Load font and colour settings from the settings store."""
        s = self.controller.settings
        key = f"tb_ex_{self.role}"
        font_family: str = s.get(f"{key}_font", "")
        font_size: int = s.get(f"{key}_font_size", 12)
        fg: str = s.get(f"{key}_font_color", "#FFFFFF")
        bg: str = s.get(f"{key}_bg_color", "#000000")

        font = QFont(font_family if font_family else QFont().family(), font_size)
        self._label.setFont(font)

        palette = self._label.palette()
        self._font_color = QColor(fg)
        self._background_color = QColor(bg)
        text_color = QColor(self._font_color)
        text_color.setAlpha(max(40, min(255, int(255 * self._opacity))))
        palette.setColor(QPalette.ColorRole.WindowText, text_color)
        palette.setColor(QPalette.ColorRole.Text, text_color)
        palette.setColor(QPalette.ColorRole.Base, Qt.GlobalColor.transparent)
        palette.setColor(QPalette.ColorRole.Window, Qt.GlobalColor.transparent)
        self._label.setPalette(palette)
        self._label.setStyleSheet(
            f"QTextEdit {{ background: transparent; border: none; "
            f"color: rgba({text_color.red()}, {text_color.green()}, {text_color.blue()}, {text_color.alpha()}); }}"
        )
        self._label.setAutoFillBackground(False)
        self.setAutoFillBackground(False)
        self.update()

    def refresh_from_settings(self) -> None:
        """Re-apply appearance settings from persistent storage."""
        self._apply_settings()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def set_text(self, text: str) -> None:
        """Update the displayed text.

        Args:
            text: New text to display.
        """
        self._text = text
        self._label.setText(text)
        # Auto-resize height
        self._label.adjustSize()
        self.adjustSize()

    def show_and_raise(self) -> None:
        """Show and bring to front."""
        self.show()
        self.raise_()

    def overlay_opacity(self) -> float:
        """Return the current window opacity."""
        return self._opacity

    def set_overlay_opacity(self, opacity: float) -> None:
        """Set the current window opacity."""
        self._opacity = min(1.0, max(0.05, opacity))
        self._apply_settings()
        self.update()

    def background_color(self) -> str:
        """Return the configured background color for this floating window."""
        return str(
            self.controller.settings.get(f"tb_ex_{self.role}_bg_color", "#000000")
        )

    def set_background_color(self, color: str) -> None:
        """Persist and apply a new background color."""
        self.controller.settings.set(f"tb_ex_{self.role}_bg_color", color)
        self._apply_settings()

    def font_color(self) -> str:
        """Return the configured font color for this floating window."""
        return str(
            self.controller.settings.get(f"tb_ex_{self.role}_font_color", "#FFFFFF")
        )

    def set_font_color(self, color: str) -> None:
        """Persist and apply a new font color."""
        self.controller.settings.set(f"tb_ex_{self.role}_font_color", color)
        self._apply_settings()

    def is_pinned(self) -> bool:
        """Return whether the window is using the Tool flag."""
        return self._pinned

    def set_pinned(self, pinned: bool) -> None:
        """Toggle the Tool window flag."""
        self._pinned = pinned
        self._apply_window_flags()

    def is_always_on_top(self) -> bool:
        """Return whether the window stays on top."""
        return self._always_on_top

    def set_always_on_top(self, enabled: bool) -> None:
        """Toggle the always-on-top flag."""
        self._always_on_top = enabled
        self._apply_window_flags()

    def _apply_window_flags(self) -> None:
        """Rebuild window flags from pinned/on-top state while preserving geometry."""
        was_visible = self.isVisible()
        geometry = self.geometry()
        flags = Qt.WindowType.Tool if self._pinned else Qt.WindowType.Window
        if self._pinned:
            flags |= Qt.WindowType.FramelessWindowHint
        if self._always_on_top:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        self.setGeometry(geometry)
        if was_visible:
            self.show()
            self.raise_()
        self.update()

    def paintEvent(self, event: object) -> None:  # type: ignore[override]
        """Paint the window background with manual alpha to avoid setWindowOpacity()."""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = QColor(self._background_color)
        color.setAlpha(max(20, min(255, int(255 * self._opacity))))
        painter.fillRect(self.rect(), color)
        super().paintEvent(event)  # type: ignore[arg-type]

    # ------------------------------------------------------------------
    # Context menu
    # ------------------------------------------------------------------

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:  # type: ignore[override]
        """Show full right-click popup menu matching Tools controls."""
        menu = self._build_context_menu()
        menu.exec(event.globalPos())

    def _build_context_menu(self) -> QMenu:
        """Build the right-click popup menu for this floating window."""
        menu = QMenu(self)

        if (act_copy := menu.addAction("Copy", self._copy_text)) is not None:
            act_copy.setEnabled(bool(self._text))

        if (
            act_select_all := menu.addAction(
                "Select All",
                lambda: self._label.setSelection(0, len(self._label.text())),
            )
        ) is not None:
            act_select_all.setEnabled(bool(self._label.text()))
        menu.addSeparator()

        if (act_pin := menu.addAction("Pinned (Frameless)")) is not None:
            act_pin.setCheckable(True)
            act_pin.setChecked(self.is_pinned())
            act_pin.triggered.connect(self.set_pinned)

        if (act_top := menu.addAction("Always on Top")) is not None:
            act_top.setCheckable(True)
            act_top.setChecked(self.is_always_on_top())
            act_top.triggered.connect(self.set_always_on_top)

        if (act_dict := menu.addAction("Dictionary Hover Mode")) is not None:
            act_dict.setCheckable(True)
            act_dict.setChecked(self._dictionary_hover_enabled())
            act_dict.triggered.connect(self._on_dict_mode_toggled)

        if (opacity_menu := menu.addMenu(f"Opacity ({round(self._opacity * 100)}%)")) is not None:
            slider_host = QWidget(opacity_menu)
            slider_layout = QHBoxLayout(slider_host)
            slider_layout.setContentsMargins(10, 6, 10, 6)
            slider_layout.setSpacing(8)
            slider = Slider(Qt.Orientation.Horizontal, slider_host)
            slider.setRange(10, 100)
            slider.setValue(round(self._opacity * 100))
            slider.setMinimumWidth(140)
            pct_lbl = QLabel(f"{slider.value()}%", slider_host)
            pct_lbl.setMinimumWidth(36)

            def _on_slider(val: int) -> None:
                pct_lbl.setText(f"{val}%")
                self.set_overlay_opacity(val / 100.0)

            slider.valueChanged.connect(_on_slider)
            slider_layout.addWidget(slider, 1)
            slider_layout.addWidget(pct_lbl)
            slider_action = QWidgetAction(opacity_menu)
            slider_action.setDefaultWidget(slider_host)
            opacity_menu.addAction(slider_action)
            opacity_menu.addSeparator()
            opacity_menu.addAction("Increase (+10%)", lambda: self._adjust_opacity(0.1))
            opacity_menu.addAction("Decrease (-10%)", lambda: self._adjust_opacity(-0.1))
            opacity_menu.addSeparator()
            current_pct = round(self._opacity * 100)
            for pct in (100, 80, 60, 40, 20):
                preset = opacity_menu.addAction(
                    f"{pct}%", lambda _checked=False, p=pct: self.set_overlay_opacity(p / 100.0)
                )
                if preset is not None:
                    preset.setCheckable(True)
                    preset.setChecked(abs(current_pct - pct) <= 5)

        menu.addAction("Change Background Color…", self._pick_bg_color)
        menu.addAction("Change Text Color…", self._pick_font_color)
        menu.addSeparator()
        if self.controller.main_window is not None:
            menu.addAction("Show Main Window", self.controller.main_window.show_and_raise)
        menu.addAction("Settings…", self._open_settings)
        menu.addSeparator()
        menu.addAction("Close", self.hide)
        return menu

    def _copy_text(self) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is None:
            return
        if self._label.hasSelectedText():
            clipboard.setText(self._label.selectedText())
        else:
            clipboard.setText(self._text)

    def _pick_bg_color(self) -> None:
        color = QColorDialog.getColor(
            QColor(self.background_color()), self, "Choose Background Color"
        )
        if color.isValid():
            self.set_background_color(color.name())

    def _pick_font_color(self) -> None:
        color = QColorDialog.getColor(
            QColor(self.font_color()), self, "Choose Text Color"
        )
        if color.isValid():
            self.set_font_color(color.name())

    def _adjust_opacity(self, delta: float) -> None:
        self.set_overlay_opacity(self._opacity + delta)

    def _open_settings(self) -> None:
        if self.controller.settings_page:
            self.controller.settings_page.show_and_raise()

    # ------------------------------------------------------------------
    # Drag support
    # ------------------------------------------------------------------

    def _drag_press(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = (
                event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            )

    def _drag_move(self, event: QMouseEvent) -> None:
        if self._drag_pos and event.buttons() == Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)

    def _drag_release(self, event: QMouseEvent) -> None:
        self._drag_pos = None


FloatingTextWindow = DetachedWindow
