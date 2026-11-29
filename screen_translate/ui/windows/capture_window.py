"""Transparent, draggable/resizable capture overlay window."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from PyQt6.QtCore import QPoint, QRect, Qt, pyqtSlot
from PyQt6.QtGui import (
    QAction,
    QColor,
    QContextMenuEvent,
    QMouseEvent,
    QPainter,
)
from PyQt6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QMenu,
    QSizeGrip,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import PrimaryPushButton, PushButton

from screen_translate.core.ocr_images import new_ocr_run_id
from screen_translate.ui.screen_capture import capture_rect_image, save_cropped_image
from screen_translate.ui.theme.style_sheet import StyleSheet
from screen_translate.ui.theme.utils import load_icon

if TYPE_CHECKING:
    from screen_translate.ui.controller import AppController

logger = logging.getLogger(__name__)


class CaptureWindow(QWidget):
    """Floating semi-transparent overlay used for continuous OCR capture.

    The user positions and resizes this window over the region of interest.
    Clicking *Capture & Translate* grabs pixels exactly under the window
    and submits them to the OCR pipeline.
    """

    def __init__(self, controller: AppController) -> None:
        """Create the capture window.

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
        self._is_hidden_titlebar = False
        self._overlay_opacity = 0.8
        self._pinned = True
        self._always_on_top = True
        StyleSheet.FLOATING_WINDOW.apply(self)

        icon = load_icon()
        if not icon.isNull():
            self.setWindowIcon(icon)

        self.setMinimumSize(200, 80)
        self.resize(600, 150)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )

        self._build_ui()
        self._build_context_menu()
        self.refresh_ocr_readiness()

    def refresh_ocr_readiness(self, *_args: object) -> None:
        """Keep a previously opened overlay in sync with OCR setup and jobs."""
        reason = self.controller.capture_unavailable_reason()
        self._btn_capture.setEnabled(not reason)
        self._btn_capture.setToolTip(reason)
        self._btn_capture_lens.setEnabled(not reason)
        self._btn_capture_lens.setToolTip(reason or "Translate and overlay text directly over the capture area")
        self._btn_set_region.setEnabled(not reason)

    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)

        top_row = QHBoxLayout()

        self._drag_label = QLabel("▶ Drag")
        self._drag_label.setToolTip("Drag here to move the window")
        self._drag_label.setCursor(Qt.CursorShape.OpenHandCursor)
        top_row.addWidget(self._drag_label)

        self._btn_capture = PrimaryPushButton("Capture & Translate")
        self._btn_capture.clicked.connect(lambda: self.trigger_capture(lens=False))
        top_row.addWidget(self._btn_capture)

        self._btn_capture_lens = PushButton("Overlay (Lens)")
        self._btn_capture_lens.clicked.connect(lambda: self.trigger_capture(lens=True))
        top_row.addWidget(self._btn_capture_lens)

        self._btn_set_region = PushButton("Set Region")
        self._btn_set_region.clicked.connect(self._open_virtual_region_selector)
        top_row.addWidget(self._btn_set_region)

        top_row.addStretch()

        self._lbl_opacity = QLabel("Opacity 80%")
        top_row.addWidget(self._lbl_opacity)

        self._lbl_mode = QLabel("")
        top_row.addWidget(self._lbl_mode)

        layout.addLayout(top_row)
        layout.addStretch()

        # Size grip in bottom-right corner
        grip_row = QHBoxLayout()
        grip_row.addStretch()
        grip_row.addWidget(QSizeGrip(self))
        layout.addLayout(grip_row)

        # Drag interactions
        self._drag_label.mousePressEvent = self._drag_press  # type: ignore[method-assign]
        self._drag_label.mouseMoveEvent = self._drag_move  # type: ignore[method-assign]
        self._drag_label.mouseReleaseEvent = self._drag_release  # type: ignore[method-assign]

    def _build_context_menu(self) -> None:
        self._ctx_menu = QMenu(self)
        self._act_topmost = QAction("Always on Top", self, checkable=True, checked=True)
        self._act_topmost.triggered.connect(self._toggle_topmost)
        self._ctx_menu.addAction(self._act_topmost)
        self._ctx_menu.addSeparator()
        self._ctx_menu.addAction(
            "Increase Opacity (+10%)", lambda: self._adjust_opacity(0.1)
        )
        self._ctx_menu.addAction(
            "Decrease Opacity (-10%)", lambda: self._adjust_opacity(-0.1)
        )
        self._ctx_menu.addSeparator()
        self._ctx_menu.addAction(
            "Set Capture Region", self._open_virtual_region_selector
        )
        self._ctx_menu.addSeparator()
        self._ctx_menu.addAction("Close", self.hide)

    # ------------------------------------------------------------------
    def contextMenuEvent(self, event: QContextMenuEvent) -> None:  # type: ignore[override]
        """Show the context menu on right-click."""
        self._ctx_menu.exec(event.globalPos())

    def paintEvent(self, event: object) -> None:  # type: ignore[override]
        """Draw a semi-transparent tinted background."""
        painter = QPainter(self)
        alpha = max(20, min(220, int(160 * self._overlay_opacity)))
        color = QColor(
            str(self.controller.settings.get("capture_window_bg_color", "#000000"))
        )
        color.setAlpha(alpha)
        painter.fillRect(self.rect(), color)

    def _drag_press(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = (
                event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            )
            self._drag_label.setCursor(Qt.CursorShape.ClosedHandCursor)

    def _drag_move(self, event: QMouseEvent) -> None:
        if self._drag_pos and event.buttons() == Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)

    def _drag_release(self, event: QMouseEvent) -> None:
        self._drag_pos = None
        self._drag_label.setCursor(Qt.CursorShape.OpenHandCursor)

    @pyqtSlot()
    @pyqtSlot(bool)
    def trigger_capture(
        self,
        lens: bool = False,
        task_context: dict[str, Any] | None = None,
    ) -> None:
        """Grab the screen region beneath this window and start OCR."""

        if not (task_context and task_context.get("ocr_engine")) and self.controller.capture_unavailable_reason():
            return
        self._sync_mode_ui()
        geo = self.geometry()
        global_top_left = self.mapToGlobal(QPoint(0, 0))
        frame_top_left = self.frameGeometry().topLeft()
        was_visible = self.isVisible()
        if was_visible:
            self.hide()
        QApplication.processEvents()

        # Apply user offset from settings
        sx: int = int(self.controller.settings.get("offSetX", 0))
        sy: int = int(self.controller.settings.get("offSetY", 0))
        sw: int = int(self.controller.settings.get("offSetW", 0))
        sh: int = int(self.controller.settings.get("offSetH", 0))

        capture_mode = str(
            self.controller.settings.get("capture_mode", "Floating Window")
        )
        if capture_mode == "Virtual Overlay":
            stored_rect = self.controller.get_capture_region()
            if stored_rect is None:
                logger.info("No virtual capture region is set yet; opening selector.")
                if was_visible:
                    self.show()
                self._open_virtual_region_selector()
                return
            capture_rect = QRect(
                stored_rect.x() + sx,
                stored_rect.y() + sy,
                max(1, stored_rect.width() + sw),
                max(1, stored_rect.height() + sh),
            )
        else:
            capture_rect = QRect(
                global_top_left.x() + sx,
                global_top_left.y() + sy,
                max(1, geo.width() + sw),
                max(1, geo.height() + sh),
            )
        screen = (
            QApplication.screenAt(capture_rect.center()) or QApplication.primaryScreen()
        )
        save_full_image = bool(self.controller.settings.get("keep_image", True))
        should_save_cropped_image = bool(
            self.controller.settings.get("save_cropped_image", False)
        )
        logger.debug(
            "Capture trigger: mode=%s window_geo=%s mapToGlobal=%s frame_top_left=%s stored_region=%s offsets=(%d,%d,%d,%d) capture_rect=%s screen=%s",
            capture_mode,
            geo.getRect(),
            (global_top_left.x(), global_top_left.y()),
            (frame_top_left.x(), frame_top_left.y()),
            (
                self.controller.get_capture_region().getRect()
                if self.controller.get_capture_region() is not None
                else None
            ),
            sx,
            sy,
            sw,
            sh,
            capture_rect.getRect(),
            screen.name() if screen is not None else "None",
        )
        if screen is not None:
            logger.debug(
                "Capture screen geometry=%s virtual_geometry=%s",
                screen.geometry().getRect(),
                screen.virtualGeometry().getRect(),
            )
        if screen:
            run_id = new_ocr_run_id()
            pil_img = capture_rect_image(
                capture_rect,
                screen,
                keep_full_image=save_full_image,
                backend=str(self.controller.settings.get("capture_backend", "Auto")),
                run_id=run_id,
            )
            if pil_img is not None:
                if should_save_cropped_image:
                    save_cropped_image(
                        pil_img,
                        run_id=run_id,
                        tag="capture_cropped",
                        source="capture-window",
                    )
                if lens:
                    self.controller.run_lens_ocr(
                        pil_img,
                        anchor_rect=capture_rect,
                        run_id=run_id,
                        task_context=task_context,
                    )
                else:
                    action = (
                        str(task_context.get("after_capture_action", "translate"))
                        if task_context and task_context.get("override_after_capture")
                        else "translate"
                    )
                    self.controller.execute_snip_action(
                        action,
                        pil_img,
                        anchor_rect=capture_rect,
                        run_id=run_id,
                        task_context=task_context,
                    )
            else:
                logger.error(
                    "Screen capture failed for rect %s. This can happen on Linux/Wayland when "
                    "the compositor blocks direct screen grabs and no fallback backend succeeds.",
                    capture_rect.getRect(),
                )

        if was_visible:
            self.show()
            self.raise_()
            self.activateWindow()

    @pyqtSlot(bool)
    def _toggle_topmost(self, checked: bool) -> None:
        self.set_always_on_top(checked)

    def set_overlay_opacity(self, opacity: float) -> None:
        """Adjust the overlay tint strength without relying on window-manager opacity."""
        self._overlay_opacity = min(1.0, max(0.1, opacity))
        pct = int(self._overlay_opacity * 100)
        self._lbl_opacity.setText(f"Opacity {pct}%")
        self.update()

    def _adjust_opacity(self, delta: float) -> None:
        self.set_overlay_opacity(self._overlay_opacity + delta)

    def overlay_opacity(self) -> float:
        """Return the current overlay opacity."""
        return self._overlay_opacity

    def background_color(self) -> str:
        """Return the configured capture tint color."""
        return str(self.controller.settings.get("capture_window_bg_color", "#000000"))

    def set_background_color(self, color: str) -> None:
        """Persist and apply a new capture tint color."""
        self.controller.settings.set("capture_window_bg_color", color)
        self.update()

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

    def _sync_mode_ui(self) -> None:
        """Update helper controls based on the current capture mode."""
        capture_mode = str(
            self.controller.settings.get("capture_mode", "Floating Window")
        )
        is_virtual = capture_mode == "Virtual Overlay"
        self._btn_set_region.setVisible(is_virtual)
        self._lbl_mode.setText("Virtual Overlay" if is_virtual else "Floating Window")
        self._drag_label.setText("Set with overlay" if is_virtual else "▶ Drag")
        self._drag_label.setToolTip(
            "Use Set Region to define the virtual capture area"
            if is_virtual
            else "Drag here to move the window"
        )

    def _open_virtual_region_selector(self) -> None:
        """Open the persistent virtual region selector."""
        self.controller.start_capture_region_selection()

    def show_and_raise(self) -> None:
        """Show and bring to front."""
        self._sync_mode_ui()
        self.show()
        self.raise_()
        self.activateWindow()
