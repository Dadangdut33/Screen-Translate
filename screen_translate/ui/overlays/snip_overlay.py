"""Per-monitor full-screen snip overlay with customizable quick selection action bar."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from PyQt6.QtCore import QPoint, QRect, Qt
from PyQt6.QtGui import QColor, QKeyEvent, QMouseEvent, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import QApplication, QFrame, QHBoxLayout, QWidget
from qfluentwidgets import PrimaryPushButton, PushButton, ToolButton, isDarkTheme, setCustomStyleSheet, themeColor

from screen_translate.core.ocr_images import new_ocr_run_id
from screen_translate.ui.hotkeys import load_snip_menu_items, resolve_snip_item_colors
from screen_translate.ui.screen_capture import capture_rect_image, pixmap_to_pil, save_cropped_image
from screen_translate.ui.widgets.icons import load_colored_qta_icon

if TYPE_CHECKING:
    from screen_translate.ui.controller import AppController

logger = logging.getLogger(__name__)


class _SnipActionBar(QFrame):
    """Compact quick action toolbar anchored near the selected snip region."""

    def __init__(
        self,
        controller: AppController,
        on_action: Callable[[str, dict[str, Any] | None], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.controller = controller
        self._on_action = on_action
        self.setObjectName("SnipActionBar")
        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(6, 5, 6, 5)
        self._layout.setSpacing(4)
        self._action_buttons: dict[str, QWidget] = {}
        self.btn_translate: QWidget | None = None
        self.btn_lens: QWidget | None = None
        self.btn_ocr: QWidget | None = None
        self.btn_grab_result: QWidget | None = None
        self.btn_copy_img: QWidget | None = None
        self.btn_save_img: QWidget | None = None
        self.btn_reselect: QWidget | None = None
        self.btn_cancel: QWidget | None = None
        self.rebuild_actions()

    def _apply_bar_theme(self) -> None:
        if isDarkTheme():
            self.setStyleSheet(
                """
                QFrame#SnipActionBar {
                    background-color: rgba(30, 30, 34, 240);
                    border: 1px solid rgba(255, 255, 255, 48);
                    border-radius: 8px;
                }
                """
            )
        else:
            self.setStyleSheet(
                """
                QFrame#SnipActionBar {
                    background-color: rgba(248, 248, 250, 242);
                    border: 1px solid rgba(0, 0, 0, 36);
                    border-radius: 8px;
                }
                """
            )

    def rebuild_actions(self) -> None:
        """Rebuild action bar buttons from customizable snip_menu_items settings."""
        self._apply_bar_theme()
        while self._layout.count():
            item = self._layout.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.deleteLater()
        self._action_buttons.clear()
        self.btn_translate = None
        self.btn_lens = None
        self.btn_ocr = None
        self.btn_grab_result = None
        self.btn_copy_img = None
        self.btn_save_img = None
        self.btn_reselect = None
        self.btn_cancel = None

        dark = isDarkTheme()
        accent_hex = themeColor().name()
        items = [item for item in load_snip_menu_items(self.controller.settings) if item.get("enabled", True)]
        for idx, entry in enumerate(items):
            action = str(entry.get("action", "translate"))
            label = str(entry.get("label", action))
            show_text = bool(entry.get("show_text", True))
            task_overrides = entry.get("task_settings") if isinstance(entry.get("task_settings"), dict) else None
            is_primary = idx == 0 and str(entry.get("button_color", "auto")) in {"auto", "primary"}
            bg_hex, icon_hex, text_hex = resolve_snip_item_colors(
                entry,
                is_dark=dark,
                is_primary=is_primary,
                accent_hex=accent_hex,
            )
            icon = load_colored_qta_icon(str(entry.get("icon", "")), icon_hex)

            if show_text:
                btn: QWidget = PrimaryPushButton(label, self) if idx == 0 else PushButton(label, self)
                btn.setIcon(icon)  # type: ignore[attr-defined]
            else:
                btn = ToolButton(icon, self)
                btn.setToolTip(label)
            if idx != 0 or not show_text:
                btn.setToolTip(label)
            if bg_hex is not None or text_hex is not None:
                styles: list[str] = []
                if bg_hex is not None:
                    base_c = QColor(bg_hex)
                    hover_c = base_c.lighter(115).name() if dark else base_c.darker(108).name()
                    pressed_c = base_c.darker(115).name()
                    border_c = "rgba(255, 255, 255, 40)" if dark else "rgba(0, 0, 0, 35)"
                    styles.append(
                        f"background-color: {bg_hex}; border: 1px solid {border_c}; border-radius: 6px;"
                    )
                    if text_hex is not None:
                        styles.append(f"color: {text_hex};")
                    qss = (
                        f"PushButton, PrimaryPushButton, ToolButton {{ {' '.join(styles)} }} "
                        f"PushButton:hover, PrimaryPushButton:hover, ToolButton:hover {{ background-color: {hover_c}; }} "
                        f"PushButton:pressed, PrimaryPushButton:pressed, ToolButton:pressed {{ background-color: {pressed_c}; }}"
                    )
                else:
                    qss = f"PushButton, PrimaryPushButton, ToolButton {{ color: {text_hex}; }}"
                setCustomStyleSheet(btn, qss, qss)
            btn.setObjectName(f"snip_action_{action}")
            btn.clicked.connect(  # type: ignore[attr-defined]
                lambda _checked=False, act=action, ov=task_overrides: self._on_action(act, ov)
            )
            self._layout.addWidget(btn)
            self._action_buttons.setdefault(action, btn)

        self.btn_translate = self._action_buttons.get("translate")
        self.btn_lens = self._action_buttons.get("lens")
        self.btn_ocr = self._action_buttons.get("ocr_only")
        self.btn_grab_result = self._action_buttons.get("grab_result")
        self.btn_copy_img = self._action_buttons.get("copy_image")
        self.btn_save_img = self._action_buttons.get("save_image")
        self.btn_reselect = self._action_buttons.get("reselect")
        self.btn_cancel = self._action_buttons.get("cancel")
        self.adjustSize()


class SnipOverlay(QWidget):
    """Full-screen, semi-transparent overlay on a single monitor.

    The user draws a rubber-band rectangle; on mouse release either a quick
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
        self._task_context: dict[str, Any] | None = None

        self.setWindowTitle(f"Snip Overlay (Screen {screen_index + 1})")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setWindowOpacity(1.0)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )

        self.action_bar = _SnipActionBar(controller, self._on_action_chosen, self)
        self.action_bar.hide()

        # Apply geometry of target screen
        screens = QApplication.screens()
        if screen_index < len(screens):
            self.setGeometry(screens[screen_index].geometry())

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def start_snip(
        self,
        *,
        mode: str = "menu",
        task_context: dict[str, Any] | None = None,
    ) -> None:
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
        self._task_context = dict(task_context) if task_context is not None else None
        self.action_bar.rebuild_actions()
        self.action_bar.hide()

        self.setWindowTitle(f"Snip Overlay (Screen {self.screen_index + 1})")
        self.setGeometry(screen.geometry())
        if self.windowHandle() is not None:
            self.windowHandle().setScreen(screen)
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
        """Finish selection and either show the quick action bar or run directly."""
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
        if self._task_context and self._task_context.get("override_after_capture"):
            return bool(self._task_context.get("show_quick_menu", False))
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

    def _on_action_chosen(
        self,
        action: str,
        item_task_overrides: dict[str, Any] | None = None,
    ) -> None:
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
        merged_ctx = self.controller.merge_task_contexts(self._task_context, item_task_overrides)
        self._capture_selection(action, task_context=merged_ctx)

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

    def _capture_selection(
        self,
        action: str = "translate",
        *,
        task_context: dict[str, Any] | None = None,
    ) -> None:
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

        effective_ctx = task_context if task_context is not None else self._task_context
        self._cancel_all()
        QApplication.processEvents()

        captured_from_pixmap = pil_image is not None
        if pil_image is None:
            pil_image = capture_rect_image(
                capture_rect,
                screen,
                keep_full_image=bool(self.controller.settings.get("keep_image", True)),
                backend=str(self.controller.settings.get("capture_backend", "Auto")),
                run_id=run_id,
            )
        if pil_image:
            if (
                captured_from_pixmap
                and bool(self.controller.settings.get("keep_image", True))
                and action not in {"copy_image", "save_image"}
            ):
                save_cropped_image(
                    pil_image,
                    prefix="snip_capture",
                    run_id=run_id,
                    tag="snip_raw",
                    source="snip-overlay",
                )
            if bool(self.controller.settings.get("save_cropped_image", False)) and action not in {"copy_image", "save_image"}:
                save_cropped_image(
                    pil_image,
                    prefix="cropped_snip",
                    run_id=run_id,
                    tag="snip_cropped",
                    source="snip-overlay",
                )
            self.controller.execute_snip_action(
                action,
                pil_image,
                anchor_rect=capture_rect,
                run_id=run_id,
                task_context=effective_ctx,
            )
        else:
            logger.error("Snip capture failed for rect %s", capture_rect.getRect())

    def _cancel_all(self) -> None:
        """Hide all overlays managed by the controller."""
        for overlay in self.controller.snip_overlays:
            overlay.cancel()
