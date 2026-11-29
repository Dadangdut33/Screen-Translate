"""Per-monitor full-screen snip overlay with ShareX-style selection action bar."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from PyQt6.QtCore import QPoint, QRect, Qt
from PyQt6.QtGui import QColor, QKeyEvent, QMouseEvent, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import QApplication, QFrame, QHBoxLayout, QWidget
from qfluentwidgets import PrimaryPushButton, PushButton, ToolButton

from screen_translate.core.ocr_images import new_ocr_run_id
from screen_translate.ui.screen_capture import capture_rect_image, pixmap_to_pil, save_cropped_image
from screen_translate.ui.widgets.icons import load_qta_icon

if TYPE_CHECKING:
    from screen_translate.ui.controller import AppController

logger = logging.getLogger(__name__)


class _SnipActionBar(QFrame):
    """Compact ShareX-style toolbar anchored near the selected snip region."""

    def __init__(self, on_action: object, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("SnipActionBar")
        self.setStyleSheet(
            """
            QFrame#SnipActionBar {
                background-color: rgba(30, 30, 34, 240);
                border: 1px solid rgba(255, 255, 255, 48);
                border-radius: 8px;
            }
            """
        )
        layout = QHBoxLayout(self)
        layout.setContentsMargins(6, 5, 6, 5)
        layout.setSpacing(4)

        self.btn_translate = PrimaryPushButton("OCR & Translate", self)
        self.btn_translate.setObjectName("snip_action_translate")
        self.btn_translate.clicked.connect(lambda: on_action("translate"))  # type: ignore[operator]

        self.btn_lens = PushButton("Overlay (Lens)", self)
        self.btn_lens.setObjectName("snip_action_lens")
        self.btn_lens.setIcon(load_qta_icon("mdi6.google-lens"))
        self.btn_lens.clicked.connect(lambda: on_action("lens"))  # type: ignore[operator]

        self.btn_ocr = PushButton("OCR Only", self)
        self.btn_ocr.setObjectName("snip_action_ocr_only")
        self.btn_ocr.clicked.connect(lambda: on_action("ocr_only"))  # type: ignore[operator]

        self.btn_copy_img = ToolButton(load_qta_icon("mdi6.content-copy"), self)
        self.btn_copy_img.setObjectName("snip_action_copy_image")
        self.btn_copy_img.setToolTip("Copy selected image to clipboard")
        self.btn_copy_img.clicked.connect(lambda: on_action("copy_image"))  # type: ignore[operator]

        self.btn_save_img = ToolButton(load_qta_icon("mdi6.content-save-outline"), self)
        self.btn_save_img.setObjectName("snip_action_save_image")
        self.btn_save_img.setToolTip("Save selected image…")
        self.btn_save_img.clicked.connect(lambda: on_action("save_image"))  # type: ignore[operator]

        self.btn_reselect = ToolButton(load_qta_icon("mdi6.selection-drag"), self)
        self.btn_reselect.setObjectName("snip_action_reselect")
        self.btn_reselect.setToolTip("Reselect area")
        self.btn_reselect.clicked.connect(lambda: on_action("reselect"))  # type: ignore[operator]

        self.btn_cancel = ToolButton(load_qta_icon("mdi6.close"), self)
        self.btn_cancel.setObjectName("snip_action_cancel")
        self.btn_cancel.setToolTip("Cancel (Esc)")
        self.btn_cancel.clicked.connect(lambda: on_action("cancel"))  # type: ignore[operator]

        for widget in (
            self.btn_translate,
            self.btn_lens,
            self.btn_ocr,
            self.btn_copy_img,
            self.btn_save_img,
            self.btn_reselect,
            self.btn_cancel,
        ):
            layout.addWidget(widget)
        self.adjustSize()


class SnipOverlay(QWidget):
    """Full-screen, semi-transparent overlay on a single monitor.

    The user draws a rubber-band rectangle; on mouse release either a ShareX-style
    action bar is shown near the selection or the configured direct action runs.
    Multiple instances are created (one per monitor) and coordinated
    by :class:`~screen_translate.ui.controller.AppController`.
    """

    def __init__(self, controller: AppController, screen_index: int = 0) -> None:
        """Create an overlay for the given screen.

        Args:
            controller: Application controller.
            screen_index: Index into ``QApplication.screens()``.
        """
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool,
        )
        self.controller = controller
        self.screen_index = screen_index
        self._screen_pixmap: QPixmap | None = None
        self._start: QPoint | None = None
        self._current: QPoint | None = None
        self._active = False
        self._selecting = False
        self._mode = "menu"

        self.setWindowTitle(f"Snip Overlay (Screen {screen_index + 1})")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setWindowOpacity(1.0)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )

        self.action_bar = _SnipActionBar(self._on_action_chosen, self)
        self.action_bar.hide()

        # Apply geometry of target screen
        screens = QApplication.screens()
        if screen_index < len(screens):
            self.setGeometry(screens[screen_index].geometry())

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def start_snip(self, *, mode: str = "menu") -> None:
        """Capture the full screen image and display this overlay."""
        screens = QApplication.screens()
        if self.screen_index >= len(screens):
            return

        screen = screens[self.screen_index]
        self._screen_pixmap = screen.grabWindow(0)  # type: ignore[arg-type]
        self._start = None
        self._current = None
        self._selecting = False
        self._active = True
        self._mode = mode
        self.action_bar.hide()

        self.setWindowTitle(f"Snip Overlay (Screen {self.screen_index + 1})")
        self.setGeometry(screen.geometry())
        self.showFullScreen()
        self.raise_()
        self.activateWindow()
        self.setFocus()

    def cancel(self) -> None:
        """Hide the overlay without capturing."""
        self._active = False
        self._selecting = False
        self.action_bar.hide()
        self.hide()

    # ------------------------------------------------------------------
    # Event handlers
    # ------------------------------------------------------------------

    def keyPressEvent(self, event: QKeyEvent) -> None:  # type: ignore[override]
        """Cancel snip on Escape."""
        if event.key() == Qt.Key.Key_Escape:
            self._cancel_all()
        else:
            super().keyPressEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        """Record selection start on left button press."""
        if event.button() == Qt.MouseButton.LeftButton:
            self.action_bar.hide()
            self._selecting = True
            self._start = event.pos()
            self._current = event.pos()
            self.update()
        elif event.button() == Qt.MouseButton.RightButton:
            self._cancel_all()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        """Update selection rectangle during drag."""
        if self._selecting and self._start:
            self._current = event.pos()
            self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        """Finish selection and either show the ShareX action bar or run directly."""
        if event.button() == Qt.MouseButton.LeftButton and self._selecting and self._start:
            self._selecting = False
            self._current = event.pos()
            sel = self._selection_rect()
            if sel.width() < 4 or sel.height() < 4:
                self._cancel_all()
                return
            if self._should_show_action_menu():
                self._position_action_bar(sel)
                self.update()
                return
            default_action = str(self.controller.settings.get("snip_default_action", "translate"))
            chosen = default_action if self._mode == "menu" else self._mode
            self._capture_selection(chosen)

    def _should_show_action_menu(self) -> bool:
        return self._mode == "menu" and bool(self.controller.settings.get("snip_show_action_menu", True))

    def _position_action_bar(self, sel: QRect) -> None:
        self.action_bar.adjustSize()
        bar_w = self.action_bar.width()
        bar_h = self.action_bar.height()
        margin = 8
        bounds = self.rect()

        x = max(margin, min(bounds.width() - bar_w - margin, sel.x()))
        if sel.bottom() + margin + bar_h <= bounds.height():
            y = sel.bottom() + margin
        elif sel.top() - margin - bar_h >= 0:
            y = sel.top() - margin - bar_h
        else:
            y = max(margin, min(bounds.height() - bar_h - margin, sel.bottom() - bar_h - margin))

        self.action_bar.move(x, y)
        self.action_bar.show()
        self.action_bar.raise_()

    def _on_action_chosen(self, action: str) -> None:
        if action == "cancel":
            self._cancel_all()
            return
        if action == "reselect":
            self.action_bar.hide()
            self._start = None
            self._current = None
            self._selecting = False
            self.update()
            return
        self._capture_selection(action)

    def paintEvent(self, event: object) -> None:
        """Draw screenshot background + semi-transparent mask + selection rect."""
        painter = QPainter(self)

        # Draw screenshot
        if self._screen_pixmap:
            painter.drawPixmap(self.rect(), self._screen_pixmap)

        # Dark semi-transparent overlay
        painter.fillRect(self.rect(), QColor(0, 0, 0, 120))

        # Selection rectangle
        if self._start and self._current:
            sel = self._selection_rect()
            # Clear the selection area (show original screenshot)
            if self._screen_pixmap:
                painter.drawPixmap(sel, self._screen_pixmap, sel)
            pen = QPen(QColor(255, 80, 80), 2, Qt.PenStyle.SolidLine)
            painter.setPen(pen)
            painter.drawRect(sel)

        painter.end()

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _selection_rect(self) -> QRect:
        """Return a normalised selection rectangle.

        Returns:
            QRect in widget-local coordinates.
        """
        if not self._start or not self._current:
            return QRect()
        return QRect(self._start, self._current).normalized()

    def _capture_selection(self, action: str = "translate") -> None:
        """Crop the screen pixmap to the selection and run the chosen action."""
        sel = self._selection_rect()
        if sel.width() < 4 or sel.height() < 4:
            self._cancel_all()
            return

        global_top_left = self.mapToGlobal(sel.topLeft())
        capture_rect = QRect(
            global_top_left.x(),
            global_top_left.y(),
            sel.width(),
            sel.height(),
        )

        # Capture pixmap before hiding overlays
        screen = QApplication.screenAt(capture_rect.center()) or QApplication.primaryScreen()
        run_id = new_ocr_run_id()
        pil_image = None
        if self._screen_pixmap is not None and not self._screen_pixmap.isNull():
            dpr = self._screen_pixmap.devicePixelRatio() or 1.0
            crop_rect = (
                QRect(
                    round(sel.x() * dpr),
                    round(sel.y() * dpr),
                    max(1, round(sel.width() * dpr)),
                    max(1, round(sel.height() * dpr)),
                )
                if dpr != 1.0
                else sel
            )
            cropped = self._screen_pixmap.copy(crop_rect)
            pil_image = pixmap_to_pil(cropped)

        self._cancel_all()
        QApplication.processEvents()

        if pil_image is None:
            pil_image = capture_rect_image(
                capture_rect,
                screen,
                keep_full_image=bool(self.controller.settings.get("keep_image", True)),
                backend=str(self.controller.settings.get("capture_backend", "Auto")),
                run_id=run_id,
            )
        if pil_image:
            if bool(self.controller.settings.get("save_cropped_image", False)) and action not in {"copy_image", "save_image"}:
                save_cropped_image(
                    pil_image,
                    prefix="cropped_snip",
                    run_id=run_id,
                    tag="snip_cropped",
                    source="snip-overlay",
                )
            self.controller.execute_snip_action(action, pil_image, anchor_rect=capture_rect, run_id=run_id)
        else:
            logger.error("Snip capture failed for rect %s", capture_rect.getRect())

    def _cancel_all(self) -> None:
        """Hide all overlays managed by the controller."""
        for overlay in self.controller.snip_overlays:
            overlay.cancel()
