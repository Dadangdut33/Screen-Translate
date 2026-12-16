"""Detached floating text windows (query / result display)."""

from __future__ import annotations

import ctypes
import logging
import os
import sys
from typing import TYPE_CHECKING, Literal

from PyQt6.QtCore import QEvent, QObject, QPoint, QRect, QRectF, QSize, Qt, QTimer
from PyQt6.QtGui import (
    QCloseEvent,
    QColor,
    QContextMenuEvent,
    QCursor,
    QFont,
    QGuiApplication,
    QHideEvent,
    QIcon,
    QKeyEvent,
    QMouseEvent,
    QMoveEvent,
    QPainter,
    QPalette,
    QPen,
    QPixmap,
    QResizeEvent,
    QShowEvent,
    QTextCharFormat,
    QTextCursor,
)
from PyQt6.QtWidgets import (
    QApplication,
    QColorDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QSizeGrip,
    QSizePolicy,
    QTextEdit,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)
from qfluentwidgets import (
    BodyLabel,
    PushButton,
    Slider,
    ToggleToolButton,
    TransparentToolButton,
    isDarkTheme,
    qconfig,
    themeColor,
)

from screen_translate.core.dictionary import join_selected_words
from screen_translate.ui.theme.style_sheet import StyleSheet
from screen_translate.ui.theme.utils import load_icon
from screen_translate.ui.widgets.dictionary_text_edit import DictionaryTextEdit
from screen_translate.ui.widgets.icons import load_primary_qta_icon, load_qta_icon

if TYPE_CHECKING:
    from screen_translate.ui.controller import AppController

logger = logging.getLogger(__name__)

WindowRole = Literal["q", "res"]


def _swatch_icon(color_hex: str) -> QIcon:
    """Build a small rounded color-swatch icon for toolbar color pickers."""
    pm = QPixmap(16, 16)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor(128, 128, 128, 180), 1.0))
    painter.setBrush(QColor(color_hex))
    painter.drawRoundedRect(1, 1, 14, 14, 3, 3)
    painter.end()
    return QIcon(pm)


def _win32_raise_topmost(widget: QWidget, *, activate: bool = False) -> None:
    """Place *widget* at the front of the topmost z-order band on Windows."""
    if sys.platform != "win32":
        return
    if QGuiApplication.platformName() in {"offscreen", "minimal"}:
        return
    try:
        hwnd = int(widget.winId())
        if not hwnd:
            return
        flags = 0x0001 | 0x0002 | (0 if activate else 0x0010)
        ctypes.windll.user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, flags)
    except Exception:
        pass


class _FloatingDictionaryView(DictionaryTextEdit):
    """Transparent read-only DictionaryTextEdit with window dragging and Ctrl+click multi-word selection."""

    def __init__(self, owner: DetachedWindow) -> None:
        super().__init__(owner)
        self._owner = owner
        self._drag_origin: QPoint | None = None
        self._drag_offset: QPoint | None = None
        self._selected_spans: list[tuple[int, int, str]] = []
        self._press_ctrl_on_word = False
        self._press_toggle_span: tuple[int, int, str] | None = None
        self._press_local_pos: QPoint | None = None
        self._dragged_window = False
        self.setReadOnly(True)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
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

    def selected_words_phrase(self) -> str:
        """Return currently Ctrl+clicked words joined cleanly for dictionary lookup."""
        return join_selected_words([word for _s, _e, word in self._selected_spans])

    def clear_word_selection(self) -> None:
        """Clear Ctrl+clicked multi-word selection highlights."""
        if self._selected_spans:
            self._selected_spans.clear()
            self._refresh_extra_selections()

    def _span_anchor_global_pos(self) -> QPoint:
        if self._selected_spans:
            rects = self._span_line_rects(self._selected_spans[-1][0], self._selected_spans[-1][1])
            if rects:
                return self.viewport().mapToGlobal(rects[-1].center().toPoint())
        return self.viewport().mapToGlobal(self.viewport().rect().center())

    def _refresh_extra_selections(self) -> None:
        doc = self.document()
        if doc is None:
            self.setExtraSelections([])
            return
        selections: list[QTextEdit.ExtraSelection] = []
        accent = QColor(themeColor())
        sel_bg = QColor(accent)
        sel_bg.setAlpha(65)
        for s_start, s_end, _word in self._selected_spans:
            sel = QTextEdit.ExtraSelection()
            cursor = QTextCursor(doc)
            cursor.setPosition(s_start)
            cursor.setPosition(s_end, QTextCursor.MoveMode.KeepAnchor)
            fmt = QTextCharFormat()
            fmt.setBackground(sel_bg)
            fmt.setFontUnderline(True)
            fmt.setUnderlineStyle(QTextCharFormat.UnderlineStyle.SingleUnderline)
            fmt.setUnderlineColor(accent)
            sel.cursor = cursor
            sel.format = fmt
            selections.append(sel)
        if self._hover_span is not None:
            h_start, h_end = self._hover_span
            hover_sel = QTextEdit.ExtraSelection()
            cursor = QTextCursor(doc)
            cursor.setPosition(h_start)
            cursor.setPosition(h_end, QTextCursor.MoveMode.KeepAnchor)
            fmt = QTextCharFormat()
            fmt.setFontUnderline(True)
            fmt.setUnderlineStyle(QTextCharFormat.UnderlineStyle.SingleUnderline)
            fmt.setUnderlineColor(accent)
            hover_sel.cursor = cursor
            hover_sel.format = fmt
            selections.append(hover_sel)
        self.setExtraSelections(selections)

    def _on_text_changed(self) -> None:
        self._selected_spans.clear()
        super()._on_text_changed()
        self._refresh_extra_selections()

    def _apply_hover(self, start: int, end: int) -> None:
        if self._hover_span == (start, end):
            return
        self._hover_span = (start, end)
        self._refresh_extra_selections()
        self.viewport().setCursor(Qt.CursorShape.PointingHandCursor)

    def _clear_hover(self) -> None:
        if self._hover_span is not None:
            self._hover_span = None
            self._refresh_extra_selections()
        self.viewport().setCursor(Qt.CursorShape.IBeamCursor)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        self._press_ctrl_on_word = False
        self._press_toggle_span = None
        self._dragged_window = False
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            self._press_local_pos = pos
            had_ctrl = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
            word_hit = self._word_at_viewport_pos(pos)
            if had_ctrl and word_hit is not None:
                word, w_start, w_end = word_hit
                self._cancel_hold()
                self._drag_origin = None
                self._drag_offset = None
                self._press_ctrl_on_word = True
                self._press_toggle_span = (w_start, w_end, word)
                existing_idx = next(
                    (i for i, (s, e, _w) in enumerate(self._selected_spans) if s == w_start and e == w_end),
                    -1,
                )
                if existing_idx >= 0 and self._selected_spans:
                    target_spans = list(self._selected_spans)
                else:
                    target_spans = sorted(
                        [*self._selected_spans, (w_start, w_end, word)],
                        key=lambda item: (item[0], item[1]),
                    )
                combined_phrase = join_selected_words([w for _s, _e, w in target_spans]) or word
                self._start_hold(
                    word=combined_phrase,
                    start=target_spans[0][0],
                    end=target_spans[-1][1],
                    local_pos=pos,
                    global_pos=event.globalPosition().toPoint(),
                    had_ctrl=True,
                    preserved_selection=True,
                )
                self._hold_rects = [
                    r for s, e, _w in target_spans for r in self._span_line_rects(s, e)
                ]
                self.viewport().update()
                event.accept()
                return

            self._drag_origin = event.globalPosition().toPoint()
            self._drag_offset = self._drag_origin - self._owner.frameGeometry().topLeft()
            if not had_ctrl and word_hit is not None and self._selected_spans:
                _word, w_start, w_end = word_hit
                if any(s <= w_start and w_end <= e for s, e, _w in self._selected_spans):
                    self._cancel_hold()
                    combined_phrase = self.selected_words_phrase()
                    self._start_hold(
                        word=combined_phrase,
                        start=self._selected_spans[0][0],
                        end=self._selected_spans[-1][1],
                        local_pos=pos,
                        global_pos=event.globalPosition().toPoint(),
                        had_ctrl=False,
                        preserved_selection=True,
                    )
                    self._hold_rects = [
                        r for s, e, _w in self._selected_spans for r in self._span_line_rects(s, e)
                    ]
                    self.viewport().update()
                    event.accept()
                    return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if (
            self._drag_offset is not None
            and event.buttons() == Qt.MouseButton.LeftButton
            and self._drag_origin is not None
            and (event.globalPosition().toPoint() - self._drag_origin).manhattanLength() > 4
        ):
            self._dragged_window = True
            self._press_pos = None
            self._press_word = ""
            self._cancel_hold()
            self._owner.move(event.globalPosition().toPoint() - self._drag_offset)
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        triggered = self._hold_triggered
        dragged = self._dragged_window
        moved_dist = (
            (event.position().toPoint() - self._press_local_pos).manhattanLength()
            if self._press_local_pos is not None
            else 0
        )
        ctrl_word = self._press_ctrl_on_word
        toggle_span = self._press_toggle_span
        self._press_ctrl_on_word = False
        self._press_toggle_span = None
        self._press_local_pos = None
        self._dragged_window = False
        self._drag_origin = None
        self._drag_offset = None
        if event.button() == Qt.MouseButton.LeftButton and not triggered and not dragged and moved_dist <= 5:
            if ctrl_word and toggle_span is not None:
                self._cancel_hold()
                existing_idx = next(
                    (
                        i
                        for i, (s, e, _w) in enumerate(self._selected_spans)
                        if s == toggle_span[0] and e == toggle_span[1]
                    ),
                    -1,
                )
                if existing_idx >= 0:
                    self._selected_spans.pop(existing_idx)
                else:
                    self._selected_spans.append(toggle_span)
                    self._selected_spans.sort(key=lambda item: (item[0], item[1]))
                self._refresh_extra_selections()
                event.accept()
                return
            if not ctrl_word and self._selected_spans:
                self.clear_word_selection()
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # type: ignore[override]
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self._selected_spans:
            if phrase := self.selected_words_phrase():
                self.word_clicked.emit(phrase, self._span_anchor_global_pos())
                event.accept()
                return
        if event.key() == Qt.Key.Key_Escape and self._selected_spans:
            self.clear_word_selection()
            event.accept()
            return
        super().keyPressEvent(event)


class DetachedWindow(QWidget):
    """Floating, frameless overlay that displays OCR/translation text.

    Two instances are created: one for the recognised query text ("q")
    and one for the translated result ("res"). Both support drag, edge/corner
    resizing, background opacity & border customization, hover controls toolbar,
    and a right-click context menu.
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
        self._prefix = f"tb_ex_{self.role}"
        self._geom_key = "ex_qw_geometry" if self.role == "q" else "ex_resw_geometry"
        self._drag_pos: QPoint | None = None
        self._resize_edges = Qt.Edge(0)
        self._resize_origin: QPoint | None = None
        self._resize_start_geo: QRect | None = None
        self._resize_margin = 6
        self._opacity = self._load_opacity()
        self._text = ""
        self._pinned = True
        self._always_on_top = True
        self._hovered = False
        self._menu_open = False
        self._geometry_ready = False
        self._is_wayland = os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland"
        self._font_color = QColor("#FFFFFF")
        self._background_color = QColor("#000000")
        self._border_color = QColor("#4A90E2")
        self._hover_leave_timer = QTimer(self)
        self._hover_leave_timer.setSingleShot(True)
        self._hover_leave_timer.setInterval(180)
        self._hover_leave_timer.timeout.connect(self._on_hover_leave_timeout)

        StyleSheet.FLOATING_WINDOW.apply(self)
        icon = load_icon()
        if not icon.isNull():
            self.setWindowIcon(icon)

        self.setWindowTitle("Query Window" if self.role == "q" else "Result Window")
        self.setMinimumSize(220, 72)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.resize(600, 120)
        self._restore_geometry()

        self._build_ui()
        qconfig.themeChanged.connect(self._on_theme_changed)
        self._apply_settings()
        self._sync_controls_state()
        self._update_controls_visibility()
        self._geometry_ready = True

    # ------------------------------------------------------------------

    def _load_opacity(self) -> float:
        try:
            val = float(self.controller.settings.get(f"{self._prefix}_bg_opacity", 0.85))
        except (TypeError, ValueError):
            val = 0.85
        return min(1.0, max(0.05, val))

    def _restore_geometry(self) -> None:
        raw = str(self.controller.settings.get(self._geom_key, "") or "").strip()
        if not raw:
            return
        parts = [p.strip() for p in raw.split(",")]
        if len(parts) != 4:
            return
        try:
            x, y, w, h = (int(p) for p in parts)
        except ValueError:
            return
        if w < self.minimumWidth() or h < self.minimumHeight():
            return
        rect = QRect(x, y, w, h)
        screens = QApplication.screens()
        if screens and not any(s.availableGeometry().intersects(rect) for s in screens):
            return
        self.setGeometry(rect)

    def _save_geometry(self) -> None:
        if not getattr(self, "_geometry_ready", False):
            return
        g = self.geometry()
        self.controller.settings.set(
            self._geom_key, f"{g.x()},{g.y()},{g.width()},{g.height()}"
        )

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(4)

        toolbar_flags = (
            Qt.WindowType.Widget
            if self._is_wayland
            else (
                Qt.WindowType.Tool
                | Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.WindowStaysOnTopHint
            )
        )
        self._controls_bar = QFrame(self, toolbar_flags)
        self._controls_bar.setObjectName("DetachedControlsBar")
        self._controls_bar.setMouseTracking(True)
        self._controls_bar.installEventFilter(self)
        if not self._is_wayland:
            self._controls_bar.setAttribute(
                Qt.WidgetAttribute.WA_TranslucentBackground, False
            )

        bar_layout = QHBoxLayout(self._controls_bar)
        bar_layout.setContentsMargins(8, 5, 8, 5)
        bar_layout.setSpacing(5)

        self._btn_drag = TransparentToolButton(
            load_qta_icon("mdi6.drag"), self._controls_bar
        )
        self._btn_drag.setObjectName("detached_drag_button")
        self._btn_drag.setFixedSize(26, 26)
        self._btn_drag.setIconSize(QSize(15, 15))
        self._btn_drag.setToolTip("Drag to move window")
        self._btn_drag.setCursor(Qt.CursorShape.OpenHandCursor)
        bar_layout.addWidget(self._btn_drag)

        self._role_badge = BodyLabel(
            "Query" if self.role == "q" else "Result", self._controls_bar
        )
        self._role_badge.setStyleSheet("font-weight: 600;")
        bar_layout.addWidget(self._role_badge)

        self._btn_bg_color = PushButton("BG", self._controls_bar)
        self._btn_bg_color.setFixedHeight(26)
        self._btn_bg_color.setToolTip("Choose background color")
        self._btn_bg_color.clicked.connect(self._pick_bg_color)
        bar_layout.addWidget(self._btn_bg_color)

        self._btn_font_color = PushButton("Text", self._controls_bar)
        self._btn_font_color.setFixedHeight(26)
        self._btn_font_color.setToolTip("Choose text color")
        self._btn_font_color.clicked.connect(self._pick_font_color)
        bar_layout.addWidget(self._btn_font_color)

        self._btn_border = ToggleToolButton(self._controls_bar)
        self._btn_border.setFixedSize(26, 26)
        self._btn_border.setIconSize(QSize(15, 15))
        self._btn_border.setToolTip("Toggle border (right-click for color/width)")
        self._btn_border.toggled.connect(self.set_show_border)
        bar_layout.addWidget(self._btn_border)

        self._opacity_slider = Slider(Qt.Orientation.Horizontal, self._controls_bar)
        self._opacity_slider.setRange(5, 100)
        self._opacity_slider.setMinimumWidth(80)
        self._opacity_slider.setToolTip("Adjust background opacity")
        self._opacity_slider.valueChanged.connect(self._on_hover_slider_changed)
        bar_layout.addWidget(self._opacity_slider, 1)

        self._opacity_lbl = QLabel("85%", self._controls_bar)
        self._opacity_lbl.setMinimumWidth(34)
        self._opacity_lbl.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        bar_layout.addWidget(self._opacity_lbl)

        self._btn_copy = TransparentToolButton(self._controls_bar)
        self._btn_copy.setFixedSize(26, 26)
        self._btn_copy.setIconSize(QSize(15, 15))
        self._btn_copy.setToolTip("Copy text")
        self._btn_copy.clicked.connect(self._copy_text)
        bar_layout.addWidget(self._btn_copy)

        self._btn_top = ToggleToolButton(self._controls_bar)
        self._btn_top.setFixedSize(26, 26)
        self._btn_top.setIconSize(QSize(15, 15))
        self._btn_top.setChecked(self._always_on_top)
        self._btn_top.setToolTip("Always on Top")
        self._btn_top.toggled.connect(self.set_always_on_top)
        bar_layout.addWidget(self._btn_top)

        self._btn_close = TransparentToolButton(self._controls_bar)
        self._btn_close.setFixedSize(26, 26)
        self._btn_close.setIconSize(QSize(15, 15))
        self._btn_close.setToolTip("Hide window")
        self._btn_close.clicked.connect(self.hide)
        bar_layout.addWidget(self._btn_close)

        if self._is_wayland:
            layout.addWidget(self._controls_bar)
        else:
            self._controls_bar.hide()

        self._label = _FloatingDictionaryView(self)
        self._label.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        self._label.installEventFilter(self)
        self._label.viewport().installEventFilter(self)
        dict_on = bool(self.controller.settings.get("dictionary_hover_mode", True))
        self._label.set_dictionary_hover_mode(dict_on)
        self._label.word_clicked.connect(self._on_word_clicked)
        layout.addWidget(self._label, 1)

        grip_row = QHBoxLayout()
        grip_row.setContentsMargins(0, 0, 0, 0)
        grip_row.addStretch(1)
        self._size_grip = QSizeGrip(self)
        grip_row.addWidget(self._size_grip)
        layout.addLayout(grip_row)

        self._btn_drag.mousePressEvent = self._drag_press  # type: ignore[method-assign]
        self._btn_drag.mouseMoveEvent = self._drag_move  # type: ignore[method-assign]
        self._btn_drag.mouseReleaseEvent = self._drag_release  # type: ignore[method-assign]

        self._refresh_button_icons()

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
            self.controller.lookup_dictionary_word(
                word,
                language=lang,
                anchor_pos=global_pos,
                sentence=self._label.text(),
                image=getattr(self.controller, "last_captured_image", None),
            )

    def _apply_settings(self) -> None:
        """Load font and colour settings from the settings store."""
        s = self.controller.settings
        key = self._prefix
        font_family: str = str(s.get(f"{key}_font", ""))
        font_size: int = int(s.get(f"{key}_font_size", 12))
        fg: str = str(s.get(f"{key}_font_color", "#FFFFFF"))
        bg: str = str(s.get(f"{key}_bg_color", "#000000"))
        border_hex: str = str(s.get(f"{key}_border_color", "#4A90E2"))

        font = QFont(font_family if font_family else QFont().family(), font_size)
        self._label.setFont(font)

        palette = self._label.palette()
        self._font_color = QColor(fg)
        self._background_color = QColor(bg)
        self._border_color = QColor(border_hex)
        # Keep text readable while letting background opacity vary cleanly.
        text_color = QColor(self._font_color)
        text_color.setAlpha(255)
        palette.setColor(QPalette.ColorRole.WindowText, text_color)
        palette.setColor(QPalette.ColorRole.Text, text_color)
        palette.setColor(QPalette.ColorRole.Base, Qt.GlobalColor.transparent)
        palette.setColor(QPalette.ColorRole.Window, Qt.GlobalColor.transparent)
        self._label.setPalette(palette)
        self._label.setStyleSheet(
            f"QTextEdit {{ background: transparent; border: none; "
            f"color: rgba({text_color.red()}, {text_color.green()}, {text_color.blue()}, 255); }}"
        )
        self._label.setAutoFillBackground(False)
        self.setAutoFillBackground(False)
        if hasattr(self, "_btn_bg_color"):
            self._btn_bg_color.setIcon(_swatch_icon(self._background_color.name()))
        if hasattr(self, "_btn_font_color"):
            self._btn_font_color.setIcon(_swatch_icon(self._font_color.name()))
        self.update()

    def refresh_from_settings(self) -> None:
        """Re-apply appearance settings from persistent storage."""
        self._opacity = self._load_opacity()
        self._apply_settings()
        self._sync_controls_state()
        self._update_controls_visibility()

    def _sync_controls_state(self) -> None:
        pct = round(self._opacity * 100)
        if hasattr(self, "_opacity_slider"):
            self._opacity_slider.blockSignals(True)
            self._opacity_slider.setValue(max(5, min(100, pct)))
            self._opacity_slider.blockSignals(False)
        if hasattr(self, "_opacity_lbl"):
            self._opacity_lbl.setText(f"{pct}%")
        if hasattr(self, "_btn_border"):
            show_b = self.show_border()
            self._btn_border.blockSignals(True)
            self._btn_border.setChecked(show_b)
            self._btn_border.blockSignals(False)
            self._refresh_border_icon()
        if hasattr(self, "_btn_top"):
            self._btn_top.blockSignals(True)
            self._btn_top.setChecked(self._always_on_top)
            self._btn_top.blockSignals(False)
            self._refresh_top_icon()

    def _refresh_top_icon(self) -> None:
        if not hasattr(self, "_btn_top"):
            return
        self._btn_top.setIcon(
            load_primary_qta_icon("mdi6.pin")
            if self._always_on_top
            else load_qta_icon("mdi6.pin-outline")
        )

    def _refresh_border_icon(self) -> None:
        if not hasattr(self, "_btn_border"):
            return
        self._btn_border.setIcon(
            load_primary_qta_icon("mdi6.border-all-variant")
            if self.show_border()
            else load_qta_icon("mdi6.border-none-variant")
        )

    def _refresh_button_icons(self) -> None:
        self._btn_drag.setIcon(load_qta_icon("mdi6.drag"))
        self._btn_bg_color.setIcon(_swatch_icon(self._background_color.name()))
        self._btn_font_color.setIcon(_swatch_icon(self._font_color.name()))
        self._refresh_border_icon()
        self._btn_copy.setIcon(load_qta_icon("mdi6.content-copy"))
        self._refresh_top_icon()
        self._btn_close.setIcon(load_qta_icon("mdi6.close"))

    def _on_theme_changed(self) -> None:
        self._refresh_button_icons()
        self._update_controls_visibility()

    def _on_hover_slider_changed(self, val: int) -> None:
        self.set_overlay_opacity(val / 100.0)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def set_text(self, text: str) -> None:
        """Update the displayed text while preserving user-resized window dimensions."""
        self._text = text
        self._label.setText(text)
        self.update()

    def raise_topmost(self, *, activate: bool = False) -> None:
        """Raise this overlay and enforce topmost z-order above CaptureWindow."""
        if not self.isVisible() or not self._always_on_top:
            return
        self.raise_()
        _win32_raise_topmost(self, activate=activate)
        if hasattr(self, "_controls_bar") and self._controls_bar.isVisible():
            self._controls_bar.raise_()
            if self._controls_bar.isWindow():
                _win32_raise_topmost(self._controls_bar, activate=False)

    def show_and_raise(self) -> None:
        """Show and bring to front above CaptureWindow without stealing focus."""
        self.refresh_from_settings()
        self.show()
        self.raise_topmost(activate=False)

    def overlay_opacity(self) -> float:
        """Return the current background opacity."""
        return self._opacity

    def set_overlay_opacity(self, opacity: float) -> None:
        """Persist and apply the current background opacity."""
        self._opacity = min(1.0, max(0.05, float(opacity)))
        self.controller.settings.set(
            f"{self._prefix}_bg_opacity", round(self._opacity, 2)
        )
        self._sync_controls_state()
        self.update()

    def background_color(self) -> str:
        """Return the configured background color for this floating window."""
        return str(self.controller.settings.get(f"{self._prefix}_bg_color", "#000000"))

    def set_background_color(self, color: str) -> None:
        """Persist and apply a new background color."""
        self.controller.settings.set(f"{self._prefix}_bg_color", color)
        self._apply_settings()
        self._sync_controls_state()

    def font_color(self) -> str:
        """Return the configured font color for this floating window."""
        return str(
            self.controller.settings.get(f"{self._prefix}_font_color", "#FFFFFF")
        )

    def set_font_color(self, color: str) -> None:
        """Persist and apply a new font color."""
        self.controller.settings.set(f"{self._prefix}_font_color", color)
        self._apply_settings()
        self._sync_controls_state()

    def show_border(self) -> bool:
        """Return whether the window border is drawn."""
        return bool(self.controller.settings.get(f"{self._prefix}_show_border", True))

    def set_show_border(self, enabled: bool) -> None:
        """Persist and apply border visibility."""
        self.controller.settings.set(f"{self._prefix}_show_border", bool(enabled))
        self._sync_controls_state()
        self.update()

    def border_color(self) -> str:
        """Return the configured border color."""
        return str(
            self.controller.settings.get(f"{self._prefix}_border_color", "#4A90E2")
        )

    def set_border_color(self, color: str) -> None:
        """Persist and apply a new border color."""
        self.controller.settings.set(f"{self._prefix}_border_color", color)
        self._apply_settings()

    def border_width(self) -> int:
        """Return the configured border stroke width (1-6 px)."""
        try:
            val = int(self.controller.settings.get(f"{self._prefix}_border_width", 1))
        except (TypeError, ValueError):
            val = 1
        return max(1, min(6, val))

    def set_border_width(self, width: int) -> None:
        """Persist and apply border stroke width."""
        clamped = max(1, min(6, int(width)))
        self.controller.settings.set(f"{self._prefix}_border_width", clamped)
        self.update()

    def show_controls_on_hover(self) -> bool:
        """Return whether hover controls appear when hovering over this window."""
        return bool(
            self.controller.settings.get(f"{self._prefix}_show_controls_on_hover", True)
        )

    def set_show_controls_on_hover(self, enabled: bool) -> None:
        """Persist and apply hover-control visibility."""
        self.controller.settings.set(
            f"{self._prefix}_show_controls_on_hover", bool(enabled)
        )
        self._update_controls_visibility()
        self.update()

    def is_pinned(self) -> bool:
        """Return whether the window is using the Tool flag."""
        return self._pinned

    def set_pinned(self, pinned: bool) -> None:
        """Toggle the Tool window flag."""
        self._pinned = bool(pinned)
        self._apply_window_flags()

    def is_always_on_top(self) -> bool:
        """Return whether the window stays on top."""
        return self._always_on_top

    def set_always_on_top(self, enabled: bool) -> None:
        """Toggle the always-on-top flag."""
        self._always_on_top = bool(enabled)
        self._sync_controls_state()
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
            self.raise_topmost(activate=False)
        self.update()

    # ------------------------------------------------------------------
    # Floating hover controls bar
    # ------------------------------------------------------------------

    def _position_controls_bar(self) -> None:
        if self._is_wayland:
            return
        self._controls_bar.adjustSize()
        bar_w = max(self._controls_bar.sizeHint().width(), min(self.width(), 440))
        bar_h = self._controls_bar.sizeHint().height()
        self._controls_bar.resize(bar_w, bar_h)

        gap = 4
        screen = (
            QApplication.screenAt(self.frameGeometry().center())
            or QApplication.primaryScreen()
        )
        if screen is None:
            self._controls_bar.move(self.x(), max(0, self.y() - bar_h - gap))
            return
        sg = screen.geometry()
        tx = max(sg.left(), min(max(sg.left(), sg.right() - bar_w + 1), self.x()))
        if self.y() - bar_h - gap >= sg.top():
            ty = self.y() - bar_h - gap
        elif self.y() + self.height() + gap + bar_h <= sg.bottom() + 1:
            ty = self.y() + self.height() + gap
        else:
            ty = max(sg.top(), self.y() + 6)
        self._controls_bar.move(tx, ty)

    def _update_controls_visibility(self) -> None:
        show_controls = (
            self._hovered and self.show_controls_on_hover() and self.isVisible()
        )
        if hasattr(self, "_size_grip"):
            self._size_grip.setVisible(self._hovered and self.isVisible())

        if isDarkTheme():
            bar_bg = "rgba(24, 24, 28, 244)"
            bar_border = "rgba(76, 78, 86, 220)"
            lbl_color = "rgb(240, 240, 240)"
        else:
            bar_bg = "rgba(251, 251, 252, 246)"
            bar_border = "rgba(204, 208, 216, 220)"
            lbl_color = "rgb(28, 28, 28)"
        self._controls_bar.setStyleSheet(
            f"""
            QFrame#DetachedControlsBar {{
                background-color: {bar_bg};
                border: 1px solid {bar_border};
                border-radius: 9px;
            }}
            QFrame#DetachedControlsBar QLabel {{
                color: {lbl_color};
                font-size: 12px;
            }}
            """
        )
        if show_controls:
            self._position_controls_bar()
            self._controls_bar.show()
            self._controls_bar.raise_()
            if self._always_on_top and self._controls_bar.isWindow():
                _win32_raise_topmost(self._controls_bar, activate=False)
        else:
            self._controls_bar.hide()

    # ------------------------------------------------------------------
    # Painting & events
    # ------------------------------------------------------------------

    def paintEvent(self, event: object) -> None:  # type: ignore[override]
        """Paint the window background & border with manual alpha."""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        color = QColor(self._background_color)
        # Keep alpha >= 16 so Qt/OS continues delivering hover & mouse events.
        color.setAlpha(max(16, min(255, int(255 * self._opacity))))
        bw = self.border_width()
        inset = bw / 2.0 if self.show_border() else 0.5
        outer = QRectF(
            inset,
            inset,
            max(1.0, self.width() - inset * 2.0),
            max(1.0, self.height() - inset * 2.0),
        )
        painter.setBrush(color)
        if self.show_border():
            bcol = QColor(self._border_color)
            if self._hovered:
                bcol.setAlpha(245)
            painter.setPen(QPen(bcol, float(bw)))
        elif self._hovered:
            lum = (
                0.299 * self._background_color.red()
                + 0.587 * self._background_color.green()
                + 0.114 * self._background_color.blue()
            )
            hover_pen = (
                QColor(20, 20, 20, 120) if lum >= 145 else QColor(255, 255, 255, 130)
            )
            painter.setPen(QPen(hover_pen, 1.5))
        else:
            painter.setPen(Qt.PenStyle.NoPen)
        if self._pinned:
            painter.drawRoundedRect(outer, 8.0, 8.0)
        else:
            painter.drawRect(outer)
        super().paintEvent(event)  # type: ignore[arg-type]

    def showEvent(self, event: QShowEvent | None) -> None:  # type: ignore[override]
        super().showEvent(event)
        self.raise_topmost(activate=False)

    def changeEvent(self, event: QEvent) -> None:  # type: ignore[override]
        super().changeEvent(event)
        if event.type() in (QEvent.Type.PaletteChange, QEvent.Type.StyleChange):
            if hasattr(self, "_btn_drag"):
                self._refresh_button_icons()
                self._update_controls_visibility()

    def resizeEvent(self, event: QResizeEvent | None) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        if hasattr(self, "_controls_bar") and self._controls_bar.isVisible():
            self._position_controls_bar()
        self._save_geometry()

    def moveEvent(self, event: QMoveEvent | None) -> None:  # type: ignore[override]
        super().moveEvent(event)
        if hasattr(self, "_controls_bar") and self._controls_bar.isVisible():
            self._position_controls_bar()
        self._save_geometry()

    def hideEvent(self, event: QHideEvent | None) -> None:  # type: ignore[override]
        self._hovered = False
        if hasattr(self, "_controls_bar"):
            self._controls_bar.hide()
        super().hideEvent(event)

    def closeEvent(self, event: QCloseEvent | None) -> None:  # type: ignore[override]
        self._hover_leave_timer.stop()
        self._hovered = False
        if hasattr(self, "_controls_bar"):
            self._controls_bar.hide()
            self._controls_bar.close()
        super().closeEvent(event)

    def eventFilter(self, watched: QObject | None, event: QEvent | None) -> bool:
        if event is not None and watched in (
            getattr(self, "_controls_bar", None),
            getattr(self, "_label", None),
            self._label.viewport() if hasattr(self, "_label") else None,
        ):
            if event.type() == QEvent.Type.Enter:
                self._hover_leave_timer.stop()
                if not self._hovered:
                    self._hovered = True
                    self._update_controls_visibility()
                    self.update()
            elif event.type() == QEvent.Type.Leave:
                if (
                    not self._menu_open
                    and self._drag_pos is None
                    and not self._resize_edges
                ):
                    self._hover_leave_timer.start()
        return super().eventFilter(watched, event)

    def enterEvent(self, event: QEvent) -> None:  # type: ignore[override]
        self._hover_leave_timer.stop()
        if not self._hovered:
            self._hovered = True
            self._update_controls_visibility()
            self.update()
        super().enterEvent(event)  # type: ignore[arg-type]

    def leaveEvent(self, event: QEvent) -> None:  # type: ignore[override]
        if not self._menu_open and self._drag_pos is None and not self._resize_edges:
            self._hover_leave_timer.start()
        super().leaveEvent(event)

    def _on_hover_leave_timeout(self) -> None:
        if self._menu_open or self._drag_pos is not None or self._resize_edges:
            return
        if QApplication.activePopupWidget() is not None:
            self._hover_leave_timer.start()
            return
        gpos = QCursor.pos()
        over_self = self.rect().contains(self.mapFromGlobal(gpos))
        over_bar = (
            self._controls_bar.isVisible()
            and self._controls_bar.frameGeometry().contains(gpos)
        )
        if over_self or over_bar:
            return
        self._hovered = False
        self._update_controls_visibility()
        self.update()

    # ------------------------------------------------------------------
    # Context menu
    # ------------------------------------------------------------------

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:  # type: ignore[override]
        """Show full right-click popup menu matching customization controls."""
        self._menu_open = True
        self._hover_leave_timer.stop()
        try:
            menu = self._build_context_menu()
            menu.exec(event.globalPos())
        finally:
            self._menu_open = False
            if not self.rect().contains(self.mapFromGlobal(self.cursor().pos())):
                self._hover_leave_timer.start()

    def _build_context_menu(self) -> QMenu:
        """Build the right-click popup menu for this floating window."""
        menu = QMenu(self)

        if phrase := self._label.selected_words_phrase():
            display = phrase if len(phrase) <= 32 else f"{phrase[:29]}…"
            anchor = self._label._span_anchor_global_pos()
            menu.addAction(
                f"Look up '{display}' in Dictionary",
                lambda _c=False, w=phrase, p=anchor: self._on_word_clicked(w, p),
            )
            menu.addAction("Clear word selection", self._label.clear_word_selection)
            menu.addSeparator()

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

        if (act_hover := menu.addAction("Show Controls on Hover")) is not None:
            act_hover.setCheckable(True)
            act_hover.setChecked(self.show_controls_on_hover())
            act_hover.triggered.connect(self.set_show_controls_on_hover)

        if (act_dict := menu.addAction("Dictionary Hover Mode")) is not None:
            act_dict.setCheckable(True)
            act_dict.setChecked(self._dictionary_hover_enabled())
            act_dict.triggered.connect(self._on_dict_mode_toggled)

        if (
            opacity_menu := menu.addMenu(f"Opacity ({round(self._opacity * 100)}%)")
        ) is not None:
            slider_host = QWidget(opacity_menu)
            slider_layout = QHBoxLayout(slider_host)
            slider_layout.setContentsMargins(10, 6, 10, 6)
            slider_layout.setSpacing(8)
            slider = Slider(Qt.Orientation.Horizontal, slider_host)
            slider.setRange(5, 100)
            slider.setValue(max(5, min(100, round(self._opacity * 100))))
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
            opacity_menu.addAction(
                "Increase (+10%)", lambda: self._adjust_opacity(0.1)
            )
            opacity_menu.addAction(
                "Decrease (-10%)", lambda: self._adjust_opacity(-0.1)
            )
            opacity_menu.addSeparator()
            current_pct = round(self._opacity * 100)
            for pct in (100, 85, 70, 50, 30):
                preset = opacity_menu.addAction(
                    f"{pct}%",
                    lambda _checked=False, p=pct: self.set_overlay_opacity(p / 100.0),
                )
                if preset is not None:
                    preset.setCheckable(True)
                    preset.setChecked(abs(current_pct - pct) <= 5)

        if (border_menu := menu.addMenu("Border")) is not None:
            if (act_border := border_menu.addAction("Show Border")) is not None:
                act_border.setCheckable(True)
                act_border.setChecked(self.show_border())
                act_border.triggered.connect(self.set_show_border)
            border_menu.addAction("Change Border Color…", self._pick_border_color)
            border_menu.addSeparator()
            cur_bw = self.border_width()
            for bw in (1, 2, 3, 4):
                w_act = border_menu.addAction(
                    f"Width: {bw}px",
                    lambda _checked=False, w=bw: self.set_border_width(w),
                )
                if w_act is not None:
                    w_act.setCheckable(True)
                    w_act.setChecked(cur_bw == bw)

        menu.addAction("Change Background Color…", self._pick_bg_color)
        menu.addAction("Change Text Color…", self._pick_font_color)
        menu.addSeparator()
        if self.controller.main_window is not None:
            menu.addAction(
                "Show Main Window", self.controller.main_window.show_and_raise
            )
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
        if hasattr(self, "_btn_copy"):
            self._btn_copy.setIcon(load_qta_icon("mdi6.check"))
            QTimer.singleShot(
                1000,
                lambda: self._btn_copy.setIcon(load_qta_icon("mdi6.content-copy")),
            )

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

    def _pick_border_color(self) -> None:
        color = QColorDialog.getColor(
            QColor(self.border_color()), self, "Choose Border Color"
        )
        if color.isValid():
            self.set_border_color(color.name())

    def _adjust_opacity(self, delta: float) -> None:
        self.set_overlay_opacity(self._opacity + delta)

    def _open_settings(self) -> None:
        mw = self.controller.main_window
        if mw is not None:
            mw.show_and_raise()
            if hasattr(mw, "_open_settings"):
                mw._open_settings()
            if self.controller.settings_page is not None:
                self.controller.settings_page.open_page("Appearance")
        elif self.controller.settings_page is not None:
            self.controller.settings_page.show_and_raise()

    # ------------------------------------------------------------------
    # Drag & edge/corner resize support
    # ------------------------------------------------------------------

    def _hit_test_resize_edges(self, pos: QPoint) -> Qt.Edge:
        edges = Qt.Edge(0)
        m = self._resize_margin
        if pos.x() <= m:
            edges |= Qt.Edge.LeftEdge
        elif pos.x() >= self.width() - m:
            edges |= Qt.Edge.RightEdge
        if pos.y() <= m:
            edges |= Qt.Edge.TopEdge
        elif pos.y() >= self.height() - m:
            edges |= Qt.Edge.BottomEdge
        return edges

    def _cursor_for_edges(self, edges: Qt.Edge) -> Qt.CursorShape:
        if edges in (
            Qt.Edge.LeftEdge | Qt.Edge.TopEdge,
            Qt.Edge.RightEdge | Qt.Edge.BottomEdge,
        ):
            return Qt.CursorShape.SizeFDiagCursor
        if edges in (
            Qt.Edge.RightEdge | Qt.Edge.TopEdge,
            Qt.Edge.LeftEdge | Qt.Edge.BottomEdge,
        ):
            return Qt.CursorShape.SizeBDiagCursor
        if edges & (Qt.Edge.LeftEdge | Qt.Edge.RightEdge):
            return Qt.CursorShape.SizeHorCursor
        if edges & (Qt.Edge.TopEdge | Qt.Edge.BottomEdge):
            return Qt.CursorShape.SizeVerCursor
        return Qt.CursorShape.ArrowCursor

    def _drag_press(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = (
                event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            )
            self._btn_drag.setCursor(Qt.CursorShape.ClosedHandCursor)

    def _drag_move(self, event: QMouseEvent) -> None:
        if self._drag_pos and event.buttons() == Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)

    def _drag_release(self, event: QMouseEvent) -> None:
        self._drag_pos = None
        self._btn_drag.setCursor(Qt.CursorShape.OpenHandCursor)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            edges = self._hit_test_resize_edges(event.position().toPoint())
            if edges:
                self._resize_edges = edges
                self._resize_origin = event.globalPosition().toPoint()
                self._resize_start_geo = self.geometry()
                return
            self._drag_pos = (
                event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            )

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if (
            self._resize_edges
            and self._resize_origin is not None
            and self._resize_start_geo is not None
            and event.buttons() == Qt.MouseButton.LeftButton
        ):
            delta = event.globalPosition().toPoint() - self._resize_origin
            geo = QRect(self._resize_start_geo)
            min_w, min_h = self.minimumWidth(), self.minimumHeight()
            if self._resize_edges & Qt.Edge.LeftEdge:
                new_left = min(geo.right() - min_w + 1, geo.left() + delta.x())
                geo.setLeft(new_left)
            if self._resize_edges & Qt.Edge.RightEdge:
                new_right = max(geo.left() + min_w - 1, geo.right() + delta.x())
                geo.setRight(new_right)
            if self._resize_edges & Qt.Edge.TopEdge:
                new_top = min(geo.bottom() - min_h + 1, geo.top() + delta.y())
                geo.setTop(new_top)
            if self._resize_edges & Qt.Edge.BottomEdge:
                new_bottom = max(geo.top() + min_h - 1, geo.bottom() + delta.y())
                geo.setBottom(new_bottom)
            self.setGeometry(geo)
            return
        if self._drag_pos and event.buttons() == Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            return
        edges = self._hit_test_resize_edges(event.position().toPoint())
        self.setCursor(self._cursor_for_edges(edges))

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        self._drag_pos = None
        self._resize_edges = Qt.Edge(0)
        self._resize_origin = None
        self._resize_start_geo = None


FloatingTextWindow = DetachedWindow
