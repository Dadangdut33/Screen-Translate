"""Per-monitor full-screen snip overlay with customizable quick selection action bar."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from PyQt6.QtCore import QPoint, QRect, Qt
from PyQt6.QtGui import QColor, QKeyEvent, QMouseEvent, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import QApplication, QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget
from qfluentwidgets import (
    ComboBox,
    PrimaryPushButton,
    PushButton,
    ToolButton,
    isDarkTheme,
    setCustomStyleSheet,
    themeColor,
)

from screen_translate.core.ocr.catalog import OCR_ENGINES
from screen_translate.core.ocr_images import new_ocr_run_id
from screen_translate.core.sound import play_action_sound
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
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(6, 5, 6, 5)
        self._layout.setSpacing(4)
        self._row1_widget = QWidget(self)
        self._row1_layout = QHBoxLayout(self._row1_widget)
        self._row1_layout.setContentsMargins(0, 0, 0, 0)
        self._row1_layout.setSpacing(4)
        self._row2_widget = QWidget(self)
        self._row2_layout = QHBoxLayout(self._row2_widget)
        self._row2_layout.setContentsMargins(0, 0, 0, 0)
        self._row2_layout.setSpacing(6)
        self._layout.addWidget(self._row1_widget)
        self._layout.addWidget(self._row2_widget)
        self._action_buttons: dict[str, QWidget] = {}
        self._dropdown_overrides: dict[str, str] = {}
        self.cb_ocr_engine: ComboBox | None = None
        self.cb_source_lang: ComboBox | None = None
        self.cb_target_lang: ComboBox | None = None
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

    @staticmethod
    def _clear_row_layout(layout: QHBoxLayout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.deleteLater()

    def _active_language_backend(self, task_context: dict[str, Any] | None) -> Any:
        backends = getattr(self.controller, "_backends", {})
        if not isinstance(backends, dict):
            return None
        chosen_eng = ""
        if task_context and task_context.get("override_languages"):
            chosen_eng = str(task_context.get("translation_engine", "") or "").strip()
        if not chosen_eng or chosen_eng == "None":
            if hasattr(self.controller, "active_backend_name"):
                chosen_eng = str(self.controller.active_backend_name() or "").strip()
            if chosen_eng == "None":
                chosen_eng = str(self.controller.settings.get("last_translation_engine", "") or "").strip()
        return backends.get(chosen_eng)

    def _populate_row2_dropdowns(self, task_context: dict[str, Any] | None) -> None:
        from screen_translate.ui.pages.main_window import _cached_pycountry_language_name

        settings = self.controller.settings
        show_ocr = bool(settings.get("snip_menu_show_ocr_dropdown", True))
        show_src = bool(settings.get("snip_menu_show_source_lang_dropdown", True))
        show_tgt = bool(settings.get("snip_menu_show_target_lang_dropdown", True))
        if not (show_ocr or show_src or show_tgt):
            return

        dark = isDarkTheme()
        lbl_color = "#d4d4d8" if dark else "#3f3f46"
        lbl_style = f"color: {lbl_color}; font-size: 11px; font-weight: 600;"

        def _make_field(caption: str) -> tuple[QWidget, QHBoxLayout]:
            wrap = QWidget(self._row2_widget)
            hl = QHBoxLayout(wrap)
            hl.setContentsMargins(0, 0, 0, 0)
            hl.setSpacing(4)
            lbl = QLabel(caption, wrap)
            lbl.setStyleSheet(lbl_style)
            hl.addWidget(lbl)
            return wrap, hl

        tctx_lang_on = bool(task_context and task_context.get("override_languages"))

        if show_ocr:
            wrap, hl = _make_field("OCR:")
            cb_ocr = ComboBox(wrap)
            cb_ocr.setObjectName("snip_menu_ocr_combo")
            cb_ocr.setMaxVisibleItems(10)
            cb_ocr.setMinimumWidth(115)
            cb_ocr.setMaximumWidth(160)
            cb_ocr.setToolTip("OCR Engine for this capture")
            ocr_ctrl = getattr(self.controller, "ocr", None)
            for eng in OCR_ENGINES:
                if ocr_ctrl is not None and hasattr(ocr_ctrl, "is_ready") and not ocr_ctrl.is_ready(eng):
                    cb_ocr.addItem(f"{eng} ⚠", userData=eng)
                else:
                    cb_ocr.addItem(eng, userData=eng)
            cur_ocr = (
                str(task_context.get("ocr_engine", "") or "").strip()
                if tctx_lang_on and task_context is not None
                else ""
            )
            if not cur_ocr:
                cur_ocr = (
                    str(self.controller.active_ocr_backend_name() or "").strip()
                    if hasattr(self.controller, "active_ocr_backend_name")
                    else str(settings.get("ocr_backend", "Tesseract") or "Tesseract")
                )
            idx = cb_ocr.findData(cur_ocr)
            cb_ocr.setCurrentIndex(max(0, idx))
            cb_ocr.currentIndexChanged.connect(
                lambda _i, c=cb_ocr: self._dropdown_overrides.__setitem__(
                    "ocr_engine", str(c.currentData() or "").strip()
                )
            )
            hl.addWidget(cb_ocr)
            self._row2_layout.addWidget(wrap)
            self.cb_ocr_engine = cb_ocr

        if show_src or show_tgt:
            backend = self._active_language_backend(task_context)
            langs: list[str] = []
            if backend is not None and hasattr(backend, "available_languages"):
                try:
                    langs = list(backend.available_languages())
                except Exception:
                    langs = []
            if not langs:
                langs = ["auto", "en", "es", "fr", "de", "ja", "ko", "zh-CN", "zh-TW", "id", "ru", "ar", "pt", "it"]

            def _lang_label(code: str) -> str:
                if code.lower() == "auto":
                    return "Auto (auto)"
                name = ""
                fn = getattr(backend, "language_display_name", None)
                if callable(fn):
                    try:
                        name = str(fn(code)).strip()
                    except Exception:
                        name = ""
                if not name:
                    name = _cached_pycountry_language_name(code)
                return f"{name} ({code})" if name and name.lower() != code.lower() else code

            auto_items = [c for c in langs if c.lower() == "auto"]
            other_items = sorted(
                (c for c in langs if c.lower() != "auto"),
                key=lambda c: _lang_label(c).casefold(),
            )
            sorted_src = [*auto_items, *other_items]
            sorted_tgt = list(other_items) or list(sorted_src)

            if show_src:
                wrap, hl = _make_field("From:")
                cb_src = ComboBox(wrap)
                cb_src.setObjectName("snip_menu_source_combo")
                cb_src.setMaxVisibleItems(10)
                cb_src.setMinimumWidth(120)
                cb_src.setMaximumWidth(175)
                cb_src.setToolTip("Source language for this capture")
                for code in sorted_src:
                    cb_src.addItem(_lang_label(code), userData=code)
                cur_src = (
                    str(task_context.get("source_lang", "") or "").strip()
                    if tctx_lang_on and task_context is not None
                    else ""
                ) or str(settings.get("sourceLang", "auto") or "auto")
                idx = cb_src.findData(cur_src)
                if idx < 0 and cur_src:
                    cb_src.addItem(_lang_label(cur_src), userData=cur_src)
                    idx = cb_src.count() - 1
                cb_src.setCurrentIndex(max(0, idx))
                cb_src.currentIndexChanged.connect(
                    lambda _i, c=cb_src: self._dropdown_overrides.__setitem__(
                        "source_lang", str(c.currentData() or "").strip()
                    )
                )
                hl.addWidget(cb_src)
                self._row2_layout.addWidget(wrap)
                self.cb_source_lang = cb_src

            if show_tgt:
                wrap, hl = _make_field("To:")
                cb_tgt = ComboBox(wrap)
                cb_tgt.setObjectName("snip_menu_target_combo")
                cb_tgt.setMaxVisibleItems(10)
                cb_tgt.setMinimumWidth(120)
                cb_tgt.setMaximumWidth(175)
                cb_tgt.setToolTip("Target language for this capture")
                for code in sorted_tgt:
                    cb_tgt.addItem(_lang_label(code), userData=code)
                cur_tgt = (
                    str(task_context.get("target_lang", "") or "").strip()
                    if tctx_lang_on and task_context is not None
                    else ""
                ) or str(settings.get("targetLang", "en") or "en")
                idx = cb_tgt.findData(cur_tgt)
                if idx < 0 and cur_tgt:
                    cb_tgt.addItem(_lang_label(cur_tgt), userData=cur_tgt)
                    idx = cb_tgt.count() - 1
                cb_tgt.setCurrentIndex(max(0, idx))
                cb_tgt.currentIndexChanged.connect(
                    lambda _i, c=cb_tgt: self._dropdown_overrides.__setitem__(
                        "target_lang", str(c.currentData() or "").strip()
                    )
                )
                hl.addWidget(cb_tgt)
                self._row2_layout.addWidget(wrap)
                self.cb_target_lang = cb_tgt

    def current_dropdown_task_context(self) -> dict[str, Any] | None:
        """Return a task_context override dict when the user picked Quick Menu dropdowns."""
        if not self._dropdown_overrides:
            return None
        ctx: dict[str, Any] = {"override_languages": True}
        for k, v in self._dropdown_overrides.items():
            if v:
                ctx[k] = v
        return ctx if len(ctx) > 1 else None

    def _emit_action(self, action: str, item_overrides: dict[str, Any] | None) -> None:
        dd_ctx = self.current_dropdown_task_context()
        if dd_ctx is not None:
            merged_ov = (
                self.controller.merge_task_contexts(item_overrides, dd_ctx)
                if hasattr(self.controller, "merge_task_contexts")
                else {**(item_overrides or {}), **dd_ctx}
            )
        else:
            merged_ov = item_overrides
        self._on_action(action, merged_ov)

    def rebuild_actions(self, task_context: dict[str, Any] | None = None) -> None:
        """Rebuild action bar rows and Row 2 dropdowns from settings."""
        self._apply_bar_theme()
        self._clear_row_layout(self._row1_layout)
        self._clear_row_layout(self._row2_layout)
        self._action_buttons.clear()
        self._dropdown_overrides.clear()
        self.cb_ocr_engine = None
        self.cb_source_lang = None
        self.cb_target_lang = None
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
        max_rows = 2 if int(self.controller.settings.get("snip_menu_max_rows", 2)) >= 2 else 1
        items = [item for item in load_snip_menu_items(self.controller.settings) if item.get("enabled", True)]
        for idx, entry in enumerate(items):
            action = str(entry.get("action", "translate"))
            label = str(entry.get("label", action))
            show_text = bool(entry.get("show_text", True))
            item_row = 2 if (max_rows >= 2 and str(entry.get("row", 1)).strip() == "2") else 1
            row_parent = self._row2_widget if item_row == 2 else self._row1_widget
            row_layout = self._row2_layout if item_row == 2 else self._row1_layout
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
                btn: QWidget = (
                    PrimaryPushButton(label, row_parent) if idx == 0 else PushButton(label, row_parent)
                )
                btn.setIcon(icon)  # type: ignore[attr-defined]
            else:
                btn = ToolButton(icon, row_parent)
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
                lambda _checked=False, act=action, ov=task_overrides: self._emit_action(act, ov)
            )
            row_layout.addWidget(btn)
            self._action_buttons.setdefault(action, btn)

        if max_rows >= 2:
            self._populate_row2_dropdowns(task_context)

        self._row1_widget.setVisible(self._row1_layout.count() > 0)
        has_row2 = max_rows >= 2 and self._row2_layout.count() > 0
        if has_row2:
            self._row2_layout.addStretch(1)
        self._row2_widget.setVisible(has_row2)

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
        self.action_bar.rebuild_actions(task_context=self._task_context)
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
            play_action_sound(self.controller.settings, "capture", task_context=effective_ctx)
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
