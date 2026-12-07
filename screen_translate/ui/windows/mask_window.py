"""Solid-colour mask window (overlay background)."""

from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING

from PyQt6.QtCore import QEvent, QObject, QPoint, QRectF, QSize, Qt, QTimer
from PyQt6.QtGui import (
    QCloseEvent,
    QColor,
    QContextMenuEvent,
    QCursor,
    QHideEvent,
    QIcon,
    QMouseEvent,
    QMoveEvent,
    QPainter,
    QPalette,
    QPen,
    QPixmap,
)
from PyQt6.QtWidgets import (
    QApplication,
    QColorDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QSizeGrip,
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
)

from screen_translate.ui.theme.style_sheet import StyleSheet
from screen_translate.ui.theme.utils import load_icon
from screen_translate.ui.widgets.icons import load_primary_qta_icon, load_qta_icon

if TYPE_CHECKING:
    from screen_translate.ui.controller import AppController

logger = logging.getLogger(__name__)


def _swatch_icon(color_hex: str) -> QIcon:
    """Build a small rounded color-swatch icon for the mask color button."""
    pm = QPixmap(16, 16)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor(128, 128, 128, 180), 1.0))
    painter.setBrush(QColor(color_hex))
    painter.drawRoundedRect(1, 1, 14, 14, 3, 3)
    painter.end()
    return QIcon(pm)


class MaskWindow(QWidget):
    """Solid-colour frameless overlay used as a visual mask.

    The user can pick any background colour and adjust opacity via either
    the hover controls toolbar or the right-click context menu.
    """

    def __init__(self, controller: AppController) -> None:
        """Create the mask window.

        Args:
            controller: Application controller.
        """
        super().__init__(
            None,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint,
        )
        self.controller = controller
        self._drag_pos: QPoint | None = None
        self._opacity = self._load_opacity()
        self._pinned = True
        self._always_on_top = True
        self._hovered = False
        self._menu_open = False
        self._is_wayland = os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland"
        self._background_color = QColor("#555555")
        self._hover_leave_timer = QTimer(self)
        self._hover_leave_timer.setSingleShot(True)
        self._hover_leave_timer.setInterval(180)
        self._hover_leave_timer.timeout.connect(self._on_hover_leave_timeout)

        StyleSheet.FLOATING_WINDOW.apply(self)
        icon = load_icon()
        if not icon.isNull():
            self.setWindowIcon(icon)

        self.setMinimumSize(160, 80)
        self.resize(400, 300)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setWindowTitle("Mask Window")

        self._build_ui()
        qconfig.themeChanged.connect(self._on_theme_changed)
        self._apply_color()
        self._sync_controls_state()
        self._update_controls_visibility()

    # ------------------------------------------------------------------

    def _load_opacity(self) -> float:
        try:
            val = float(self.controller.settings.get("mask_window_opacity", 1.0))
        except (TypeError, ValueError):
            val = 1.0
        return min(1.0, max(0.05, val))

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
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
        self._controls_bar.setObjectName("MaskControlsBar")
        self._controls_bar.setMouseTracking(True)
        self._controls_bar.installEventFilter(self)
        if not self._is_wayland:
            self._controls_bar.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)

        bar_layout = QHBoxLayout(self._controls_bar)
        bar_layout.setContentsMargins(8, 6, 8, 6)
        bar_layout.setSpacing(6)

        self._btn_drag = TransparentToolButton(load_qta_icon("mdi6.drag"), self._controls_bar)
        self._btn_drag.setObjectName("mask_drag_button")
        self._btn_drag.setFixedSize(26, 26)
        self._btn_drag.setIconSize(QSize(15, 15))
        self._btn_drag.setToolTip("Drag to move the mask window")
        self._btn_drag.setCursor(Qt.CursorShape.OpenHandCursor)
        bar_layout.addWidget(self._btn_drag)

        self._btn_color = PushButton("Color", self._controls_bar)
        self._btn_color.setFixedHeight(26)
        self._btn_color.setToolTip("Choose mask background color")
        self._btn_color.clicked.connect(self._pick_color)
        bar_layout.addWidget(self._btn_color)

        self._opacity_slider = Slider(Qt.Orientation.Horizontal, self._controls_bar)
        self._opacity_slider.setRange(5, 100)
        self._opacity_slider.setMinimumWidth(85)
        self._opacity_slider.setToolTip("Adjust mask opacity")
        self._opacity_slider.valueChanged.connect(self._on_hover_slider_changed)
        bar_layout.addWidget(self._opacity_slider, 1)

        self._opacity_lbl = QLabel("100%", self._controls_bar)
        self._opacity_lbl.setMinimumWidth(34)
        self._opacity_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        bar_layout.addWidget(self._opacity_lbl)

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
        self._btn_close.setToolTip("Hide Mask Window")
        self._btn_close.clicked.connect(self.hide)
        bar_layout.addWidget(self._btn_close)

        if self._is_wayland:
            layout.addWidget(self._controls_bar)
        else:
            self._controls_bar.hide()

        layout.addStretch(1)

        self._hint = BodyLabel("Drag to move · Right-click for options", self)
        self._hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._hint)

        layout.addStretch(1)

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

    def _apply_color(self) -> None:
        color_str = self.background_color()
        self._background_color = QColor(color_str)
        pal = self.palette()
        pal.setColor(QPalette.ColorRole.Window, Qt.GlobalColor.transparent)
        self.setPalette(pal)
        self.setAutoFillBackground(False)
        if hasattr(self, "_btn_color"):
            self._btn_color.setIcon(_swatch_icon(self._background_color.name()))
        self._update_hint_style()
        self.update()

    def _update_hint_style(self) -> None:
        if not hasattr(self, "_hint"):
            return
        lum = (
            0.299 * self._background_color.red()
            + 0.587 * self._background_color.green()
            + 0.114 * self._background_color.blue()
        )
        fg = "rgba(24, 24, 24, 175)" if lum >= 145 else "rgba(240, 240, 240, 175)"
        self._hint.setStyleSheet(f"color: {fg}; font-size: 11px;")

    def _sync_controls_state(self) -> None:
        pct = round(self._opacity * 100)
        if hasattr(self, "_opacity_slider"):
            self._opacity_slider.blockSignals(True)
            self._opacity_slider.setValue(max(5, min(100, pct)))
            self._opacity_slider.blockSignals(False)
        if hasattr(self, "_opacity_lbl"):
            self._opacity_lbl.setText(f"{pct}%")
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

    def _refresh_button_icons(self) -> None:
        self._btn_drag.setIcon(load_qta_icon("mdi6.drag"))
        self._btn_color.setIcon(_swatch_icon(self._background_color.name()))
        self._refresh_top_icon()
        self._btn_close.setIcon(load_qta_icon("mdi6.close"))

    def _on_theme_changed(self) -> None:
        self._refresh_button_icons()
        self._update_controls_visibility()

    def _on_hover_slider_changed(self, val: int) -> None:
        self.set_overlay_opacity(val / 100.0)

    def refresh_from_settings(self) -> None:
        """Re-apply appearance settings from persistent storage."""
        self._opacity = self._load_opacity()
        self._apply_color()
        self._sync_controls_state()
        self._update_controls_visibility()

    # ------------------------------------------------------------------
    # Floating hover controls bar
    # ------------------------------------------------------------------

    def _position_controls_bar(self) -> None:
        if self._is_wayland:
            return
        self._controls_bar.adjustSize()
        bar_w = max(self._controls_bar.sizeHint().width(), min(self.width(), 340))
        bar_h = self._controls_bar.sizeHint().height()
        self._controls_bar.resize(bar_w, bar_h)

        gap = 4
        screen = QApplication.screenAt(self.frameGeometry().center()) or QApplication.primaryScreen()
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
        show_controls = self._hovered and self.show_controls_on_hover() and self.isVisible()
        self._size_grip.setVisible(self._hovered and self.isVisible())
        self._hint.setVisible(self._hovered and self.isVisible())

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
            QFrame#MaskControlsBar {{
                background-color: {bar_bg};
                border: 1px solid {bar_border};
                border-radius: 9px;
            }}
            QFrame#MaskControlsBar QLabel {{
                color: {lbl_color};
                font-size: 12px;
            }}
            """
        )
        if show_controls:
            self._position_controls_bar()
            self._controls_bar.show()
            self._controls_bar.raise_()
        else:
            self._controls_bar.hide()

    def show_controls_on_hover(self) -> bool:
        """Return whether hover controls appear when hovering over the mask window."""
        return bool(self.controller.settings.get("mask_window_show_controls_on_hover", True))

    def set_show_controls_on_hover(self, enabled: bool) -> None:
        """Persist and apply hover-control visibility."""
        self.controller.settings.set("mask_window_show_controls_on_hover", bool(enabled))
        self._update_controls_visibility()
        self.update()

    # ------------------------------------------------------------------
    # Right-click context menu
    # ------------------------------------------------------------------

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:  # type: ignore[override]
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
        """Build the full right-click popup menu for MaskWindow."""
        menu = QMenu(self)
        color_str = self.background_color()
        if (act_hdr := menu.addAction(f"Mask Color: {color_str}")) is not None:
            act_hdr.setEnabled(False)
        menu.addAction("Change Color…", self._pick_color)

        if (opacity_menu := menu.addMenu(f"Opacity ({round(self._opacity * 100)}%)")) is not None:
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

        menu.addSeparator()
        if (act_hover := menu.addAction("Show Controls on Hover")) is not None:
            act_hover.setCheckable(True)
            act_hover.setChecked(self.show_controls_on_hover())
            act_hover.triggered.connect(self.set_show_controls_on_hover)

        if (act_pin := menu.addAction("Pinned (Frameless)")) is not None:
            act_pin.setCheckable(True)
            act_pin.setChecked(self.is_pinned())
            act_pin.triggered.connect(self.set_pinned)

        if (act_top := menu.addAction("Always on Top")) is not None:
            act_top.setCheckable(True)
            act_top.setChecked(self.is_always_on_top())
            act_top.triggered.connect(self.set_always_on_top)

        menu.addSeparator()
        if self.controller.main_window is not None:
            menu.addAction("Show Main Window", self.controller.main_window.show_and_raise)
            menu.addAction("Settings…", self._open_settings)
        menu.addSeparator()
        menu.addAction("Close", self.hide)
        return menu

    def _open_settings(self) -> None:
        mw = self.controller.main_window
        if mw is not None:
            mw.show_and_raise()
            mw._open_settings()
            if self.controller.settings_page is not None:
                self.controller.settings_page.open_page("Appearance")
        elif self.controller.settings_page is not None:
            self.controller.settings_page.show_and_raise()

    def _adjust_opacity(self, delta: float) -> None:
        self.set_overlay_opacity(self._opacity + delta)

    def _pick_color(self) -> None:
        current = self.background_color()
        color = QColorDialog.getColor(QColor(current), self, "Choose Mask Color")
        if color.isValid():
            self.set_background_color(color.name())

    # ------------------------------------------------------------------
    # Properties & persistence
    # ------------------------------------------------------------------

    def overlay_opacity(self) -> float:
        """Return the current window opacity."""
        return self._opacity

    def set_overlay_opacity(self, opacity: float) -> None:
        """Persist and apply the current window opacity."""
        self._opacity = min(1.0, max(0.05, float(opacity)))
        self.controller.settings.set("mask_window_opacity", round(self._opacity, 2))
        self._sync_controls_state()
        self.update()

    def background_color(self) -> str:
        """Return the configured mask color."""
        return str(self.controller.settings.get("mask_window_bg_color", "#555555"))

    def set_background_color(self, color: str) -> None:
        """Persist and apply a new mask color."""
        self.controller.settings.set("mask_window_bg_color", color)
        self._apply_color()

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
            self.raise_()
        self.update()

    # ------------------------------------------------------------------
    # Events & painting
    # ------------------------------------------------------------------

    def changeEvent(self, event: QEvent) -> None:  # type: ignore[override]
        super().changeEvent(event)
        if event.type() in (QEvent.Type.PaletteChange, QEvent.Type.StyleChange):
            if hasattr(self, "_btn_drag"):
                self._refresh_button_icons()
                self._update_controls_visibility()

    def resizeEvent(self, event: object) -> None:  # type: ignore[override]
        super().resizeEvent(event)  # type: ignore[arg-type]
        if hasattr(self, "_controls_bar") and self._controls_bar.isVisible():
            self._position_controls_bar()

    def moveEvent(self, event: QMoveEvent | None) -> None:  # type: ignore[override]
        super().moveEvent(event)
        if hasattr(self, "_controls_bar") and self._controls_bar.isVisible():
            self._position_controls_bar()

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
        if watched is getattr(self, "_controls_bar", None) and event is not None:
            if event.type() == QEvent.Type.Enter:
                self._hover_leave_timer.stop()
                if not self._hovered:
                    self._hovered = True
                    self._update_controls_visibility()
                    self.update()
            elif event.type() == QEvent.Type.Leave:
                if not self._menu_open and self._drag_pos is None:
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
        if not self._menu_open and self._drag_pos is None:
            self._hover_leave_timer.start()
        super().leaveEvent(event)

    def _on_hover_leave_timeout(self) -> None:
        if self._menu_open or self._drag_pos is not None:
            return
        if QApplication.activePopupWidget() is not None:
            self._hover_leave_timer.start()
            return
        gpos = QCursor.pos()
        over_self = self.rect().contains(self.mapFromGlobal(gpos))
        over_bar = self._controls_bar.isVisible() and self._controls_bar.frameGeometry().contains(gpos)
        if over_self or over_bar:
            return
        self._hovered = False
        self._update_controls_visibility()
        self.update()

    def paintEvent(self, event: object) -> None:  # type: ignore[override]
        """Paint the mask color with manual alpha to avoid setWindowOpacity()."""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        color = QColor(self._background_color)
        # Keep alpha >= 12 so Qt/OS continues delivering hover & right-click events.
        color.setAlpha(max(12, min(255, int(255 * self._opacity))))
        outer = QRectF(0.5, 0.5, max(1.0, self.width() - 1.0), max(1.0, self.height() - 1.0))
        painter.setBrush(color)
        if self._hovered:
            lum = (
                0.299 * self._background_color.red()
                + 0.587 * self._background_color.green()
                + 0.114 * self._background_color.blue()
            )
            border_color = QColor(20, 20, 20, 120) if lum >= 145 else QColor(255, 255, 255, 130)
            painter.setPen(QPen(border_color, 1.5))
        else:
            painter.setPen(Qt.PenStyle.NoPen)
        if self._pinned:
            painter.drawRoundedRect(outer, 6.0, 6.0)
        else:
            painter.drawRect(outer)
        super().paintEvent(event)  # type: ignore[arg-type]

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
            self._drag_pos = (
                event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            )

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if self._drag_pos and event.buttons() == Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        self._drag_pos = None

    def show_and_raise(self) -> None:
        """Show and bring to front."""
        self.refresh_from_settings()
        self.show()
        self.raise_()
