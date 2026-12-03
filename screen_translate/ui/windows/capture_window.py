"""Transparent, draggable/resizable capture overlay window."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from PyQt6.QtCore import QEvent, QPoint, QRect, QRectF, QSize, Qt, QTimer, pyqtSlot
from PyQt6.QtGui import (
    QColor,
    QContextMenuEvent,
    QKeyEvent,
    QMouseEvent,
    QPainter,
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
    CheckBox,
    ComboBox,
    PrimaryPushButton,
    PrimaryToolButton,
    PushButton,
    Slider,
    ToolButton,
    TransparentToolButton,
    isDarkTheme,
    qconfig,
)

from screen_translate.core.ocr_images import new_ocr_run_id
from screen_translate.ui.screen_capture import capture_rect_image, save_cropped_image
from screen_translate.ui.theme.style_sheet import StyleSheet
from screen_translate.ui.theme.utils import load_icon
from screen_translate.ui.widgets.icons import load_primary_qta_icon, load_qta_icon
from screen_translate.ui.windows.quick_translate_popup import _friendly_engine_name

if TYPE_CHECKING:
    from screen_translate.ui.controller import AppController

logger = logging.getLogger(__name__)


class CaptureWindow(QWidget):
    """Subtle, border-focused floating capture overlay used for continuous OCR capture.

    At rest, the window renders mostly as a crisp translucent border so the
    underlying content remains readable. Hovering reveals the action toolbar
    (unless disabled in settings or via the right-click menu).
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
        self._hovered = False
        self._menu_open = False
        self._pinned = True
        self._always_on_top = True
        self._syncing_combos = False
        self._lens_translated_pixmap: QPixmap | None = None
        self._lens_original_pixmap: QPixmap | None = None
        self._lens_translated_text: str = ""
        self._lens_showing_translated: bool = True
        self._hover_leave_timer = QTimer(self)
        self._hover_leave_timer.setSingleShot(True)
        self._hover_leave_timer.setInterval(180)
        self._hover_leave_timer.timeout.connect(self._on_hover_leave_timeout)
        StyleSheet.FLOATING_WINDOW.apply(self)

        icon = load_icon()
        if not icon.isNull():
            self.setWindowIcon(icon)

        self.setMinimumSize(260, 110)
        self.resize(620, 180)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )

        self._build_ui()
        qconfig.themeChanged.connect(self._on_theme_changed)
        if hasattr(self.controller, "translation_backends_reloaded"):
            self.controller.translation_backends_reloaded.connect(
                self._refresh_engine_and_languages
            )
        ocr_ctrl = getattr(self.controller, "ocr", None)
        if ocr_ctrl is not None and hasattr(ocr_ctrl, "changed"):
            ocr_ctrl.changed.connect(self._refresh_engine_and_languages)
        self.refresh_appearance()
        self.refresh_ocr_readiness()

    def refresh_ocr_readiness(self, *_args: object) -> None:
        """Keep a previously opened overlay in sync with OCR setup and jobs."""
        reason = self.controller.capture_unavailable_reason()
        for btn in (self._btn_capture, self._btn_capture_icon):
            btn.setEnabled(not reason)
            btn.setToolTip(reason or "Capture and Translate")
        for btn in (self._btn_capture_lens, self._btn_capture_lens_icon):
            btn.setEnabled(not reason)
            btn.setToolTip(reason or "Translate and overlay text directly inside this capture window")
        for btn in (self._btn_set_region, self._btn_set_region_icon):
            btn.setEnabled(not reason)
            btn.setToolTip(reason or "Select persistent virtual capture region")

    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(4)

        self._controls_bar = QFrame(self)
        self._controls_bar.setObjectName("CaptureControlsBar")
        controls_outer = QVBoxLayout(self._controls_bar)
        controls_outer.setContentsMargins(8, 6, 8, 6)
        controls_outer.setSpacing(6)

        # --- Row 1: Primary capture actions + QTranslate-style utility buttons ---
        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(5)

        self._btn_drag = TransparentToolButton(load_qta_icon("mdi6.drag"), self._controls_bar)
        self._btn_drag.setObjectName("capture_drag_button")
        self._btn_drag.setFixedSize(28, 28)
        self._btn_drag.setIconSize(QSize(15, 15))
        self._btn_drag.setToolTip("Drag to move the capture window")
        self._btn_drag.setCursor(Qt.CursorShape.OpenHandCursor)
        top_row.addWidget(self._btn_drag)

        # Lens is prioritized first as the primary action; Capture is secondary
        self._btn_capture_lens = PrimaryPushButton("Lens", self._controls_bar)
        self._btn_capture_lens.setFixedHeight(28)
        self._btn_capture_lens.setIcon(load_primary_qta_icon("mdi6.google-lens"))
        self._btn_capture_lens.setToolTip("Translate and overlay text directly inside this capture window (Space)")
        self._btn_capture_lens.clicked.connect(lambda: self.trigger_capture(lens=True))
        top_row.addWidget(self._btn_capture_lens)

        self._btn_capture_lens_icon = PrimaryToolButton(load_primary_qta_icon("mdi6.google-lens"), self._controls_bar)
        self._btn_capture_lens_icon.setFixedSize(28, 28)
        self._btn_capture_lens_icon.setIconSize(QSize(15, 15))
        self._btn_capture_lens_icon.setToolTip("Translate and overlay text directly inside this capture window (Space)")
        self._btn_capture_lens_icon.clicked.connect(lambda: self.trigger_capture(lens=True))
        self._btn_capture_lens_icon.hide()
        top_row.addWidget(self._btn_capture_lens_icon)

        self._btn_capture = PushButton("Capture", self._controls_bar)
        self._btn_capture.setFixedHeight(28)
        self._btn_capture.setIcon(load_qta_icon("mdi6.camera-outline"))
        self._btn_capture.setToolTip("Capture and Translate")
        self._btn_capture.clicked.connect(lambda: self.trigger_capture(lens=False))
        top_row.addWidget(self._btn_capture)

        self._btn_capture_icon = ToolButton(load_qta_icon("mdi6.camera-outline"), self._controls_bar)
        self._btn_capture_icon.setFixedSize(28, 28)
        self._btn_capture_icon.setIconSize(QSize(15, 15))
        self._btn_capture_icon.setToolTip("Capture and Translate")
        self._btn_capture_icon.clicked.connect(lambda: self.trigger_capture(lens=False))
        self._btn_capture_icon.hide()
        top_row.addWidget(self._btn_capture_icon)

        self._btn_set_region = PushButton("Set Region", self._controls_bar)
        self._btn_set_region.setFixedHeight(28)
        self._btn_set_region.setIcon(load_qta_icon("mdi6.selection-drag"))
        self._btn_set_region.setToolTip("Select persistent virtual capture region")
        self._btn_set_region.clicked.connect(self._open_virtual_region_selector)
        top_row.addWidget(self._btn_set_region)

        self._btn_set_region_icon = ToolButton(load_qta_icon("mdi6.selection-drag"), self._controls_bar)
        self._btn_set_region_icon.setFixedSize(28, 28)
        self._btn_set_region_icon.setIconSize(QSize(15, 15))
        self._btn_set_region_icon.setToolTip("Select persistent virtual capture region")
        self._btn_set_region_icon.clicked.connect(self._open_virtual_region_selector)
        self._btn_set_region_icon.hide()
        top_row.addWidget(self._btn_set_region_icon)

        # Embedded Lens result controls (visible only when a Lens result is displayed inside CaptureWindow)
        self._btn_lens_toggle = PushButton("Show Original", self._controls_bar)
        self._btn_lens_toggle.setFixedHeight(28)
        self._btn_lens_toggle.setIcon(load_qta_icon("mdi6.image-outline"))
        self._btn_lens_toggle.setToolTip("Show original captured screenshot")
        self._btn_lens_toggle.clicked.connect(self.toggle_lens_original)
        self._btn_lens_toggle.hide()
        top_row.addWidget(self._btn_lens_toggle)

        self._btn_lens_toggle_icon = ToolButton(load_qta_icon("mdi6.image-outline"), self._controls_bar)
        self._btn_lens_toggle_icon.setFixedSize(28, 28)
        self._btn_lens_toggle_icon.setIconSize(QSize(15, 15))
        self._btn_lens_toggle_icon.setToolTip("Show original captured screenshot")
        self._btn_lens_toggle_icon.clicked.connect(self.toggle_lens_original)
        self._btn_lens_toggle_icon.hide()
        top_row.addWidget(self._btn_lens_toggle_icon)

        self._btn_lens_clear = TransparentToolButton(load_qta_icon("mdi6.eraser"), self._controls_bar)
        self._btn_lens_clear.setFixedSize(28, 28)
        self._btn_lens_clear.setIconSize(QSize(15, 15))
        self._btn_lens_clear.setToolTip("Clear Lens overlay and return to transparent capture box (Esc)")
        self._btn_lens_clear.clicked.connect(self.clear_lens_result)
        self._btn_lens_clear.hide()
        top_row.addWidget(self._btn_lens_clear)

        top_row.addStretch(1)

        # QTranslate-style utility buttons on the right
        self._btn_open_main = TransparentToolButton(self._controls_bar)
        self._btn_open_main.setFixedSize(28, 28)
        self._btn_open_main.setIconSize(QSize(15, 15))
        self._btn_open_main.setToolTip("Open Main Window")
        self._btn_open_main.clicked.connect(self._open_main_window)
        top_row.addWidget(self._btn_open_main)

        self._btn_lens_copy = TransparentToolButton(self._controls_bar)
        self._btn_lens_copy.setFixedSize(28, 28)
        self._btn_lens_copy.setIconSize(QSize(15, 15))
        self._btn_lens_copy.setToolTip("Copy translated text")
        self._btn_lens_copy.clicked.connect(self.copy_lens_text)
        top_row.addWidget(self._btn_lens_copy)

        self._vsep = QFrame(self._controls_bar)
        self._vsep.setObjectName("CaptureVSep")
        self._vsep.setFixedSize(1, 18)
        top_row.addWidget(self._vsep)

        self._btn_close = TransparentToolButton(self._controls_bar)
        self._btn_close.setFixedSize(28, 28)
        self._btn_close.setIconSize(QSize(15, 15))
        self._btn_close.setToolTip("Hide Capture Window")
        self._btn_close.clicked.connect(self.hide)
        top_row.addWidget(self._btn_close)

        controls_outer.addLayout(top_row)

        # --- Hairline Divider ---
        self._hsep = QFrame(self._controls_bar)
        self._hsep.setObjectName("CaptureHSep")
        self._hsep.setFixedHeight(1)
        controls_outer.addWidget(self._hsep)

        # --- Row 2: Compact Language & Engine Selector Bar ---
        lang_row = QHBoxLayout()
        lang_row.setContentsMargins(0, 0, 0, 0)
        lang_row.setSpacing(5)

        self.cb_source = ComboBox(self._controls_bar)
        self.cb_source.setMinimumWidth(90)
        self.cb_source.setMaximumWidth(155)
        self.cb_source.setFixedHeight(26)
        self.cb_source.setMaxVisibleItems(10)
        self.cb_source.setToolTip("Source language")
        self.cb_source.currentIndexChanged.connect(self._on_source_lang_changed)

        self._btn_swap = TransparentToolButton(self._controls_bar)
        self._btn_swap.setFixedSize(26, 26)
        self._btn_swap.setIconSize(QSize(14, 14))
        self._btn_swap.setToolTip("Swap source and target languages")
        self._btn_swap.clicked.connect(self._swap_languages)

        self.cb_target = ComboBox(self._controls_bar)
        self.cb_target.setMinimumWidth(90)
        self.cb_target.setMaximumWidth(155)
        self.cb_target.setFixedHeight(26)
        self.cb_target.setMaxVisibleItems(10)
        self.cb_target.setToolTip("Target language")
        self.cb_target.currentIndexChanged.connect(self._on_target_lang_changed)

        self._vsep_lang = QFrame(self._controls_bar)
        self._vsep_lang.setObjectName("CaptureVSep")
        self._vsep_lang.setFixedSize(1, 16)

        self.cb_engine = ComboBox(self._controls_bar)
        self.cb_engine.setMinimumWidth(112)
        self.cb_engine.setMaximumWidth(220)
        self.cb_engine.setFixedHeight(26)
        self.cb_engine.setMaxVisibleItems(10)
        self.cb_engine.setToolTip("Translation engine")
        self.cb_engine.currentIndexChanged.connect(self._on_engine_changed)

        self.chk_no_translation = CheckBox("OCR Only", self._controls_bar)
        self.chk_no_translation.setToolTip(
            "Capture and extract text only without translating"
        )
        self.chk_no_translation.toggled.connect(self._on_no_translation_toggled)

        lang_row.addWidget(self.cb_source)
        lang_row.addWidget(self._btn_swap)
        lang_row.addWidget(self.cb_target)
        lang_row.addWidget(self._vsep_lang)
        lang_row.addWidget(self.cb_engine, 1)
        lang_row.addWidget(self.chk_no_translation)
        lang_row.addStretch(1)
        controls_outer.addLayout(lang_row)

        layout.addWidget(self._controls_bar)
        layout.addStretch()

        # Size grip in bottom-right corner
        grip_row = QHBoxLayout()
        grip_row.setContentsMargins(0, 0, 0, 0)
        grip_row.addStretch()
        self._size_grip = QSizeGrip(self)
        grip_row.addWidget(self._size_grip)
        layout.addLayout(grip_row)

        # Drag interactions on both the drag icon button and window body
        self._btn_drag.mousePressEvent = self._drag_press  # type: ignore[method-assign]
        self._btn_drag.mouseMoveEvent = self._drag_move  # type: ignore[method-assign]
        self._btn_drag.mouseReleaseEvent = self._drag_release  # type: ignore[method-assign]

        self._refresh_button_icons()
        self._refresh_engine_and_languages()

    def has_lens_result(self) -> bool:
        """Return True when a Lens translated overlay is currently displayed inside CaptureWindow."""
        return self._lens_translated_pixmap is not None and not self._lens_translated_pixmap.isNull()

    def show_lens_result(
        self,
        image: Any,
        blocks: list[Any],
        original_text: str,
        translated_text: str,
        *,
        anchor_rect: QRect | None = None,
    ) -> None:
        """Render the Lens translated overlay directly inside this CaptureWindow."""
        from screen_translate.ui.windows.lens_overlay import pil_to_qpixmap, render_lens_pixmap

        if (
            str(self.controller.settings.get("capture_mode", "Floating Window")) == "Virtual Overlay"
            and anchor_rect is not None
            and not anchor_rect.isEmpty()
        ):
            self.setGeometry(anchor_rect)
        self._lens_original_pixmap = pil_to_qpixmap(image)
        self._lens_translated_pixmap = render_lens_pixmap(image, blocks)
        self._lens_translated_text = translated_text or original_text
        self._lens_showing_translated = True
        self._update_controls_visibility()
        self.show()
        self.raise_()
        self.update()

    def toggle_lens_original(self) -> None:
        """Switch between translated Lens overlay and original captured screenshot."""
        if not self.has_lens_result():
            return
        self._lens_showing_translated = not self._lens_showing_translated
        self._update_controls_visibility()
        self.update()

    def copy_lens_text(self) -> None:
        """Copy the current embedded Lens translated text (or latest result) to clipboard."""
        text = self._lens_translated_text.strip()
        if not text and hasattr(self.controller, "grab_latest_result_to_clipboard"):
            text = self.controller.grab_latest_result_to_clipboard()
        elif text:
            clipboard = QApplication.clipboard()
            if clipboard is not None:
                clipboard.setText(text)
        if text:
            self._btn_lens_copy.setIcon(load_qta_icon("mdi6.check"))
            QTimer.singleShot(
                1200,
                lambda: self._btn_lens_copy.setIcon(load_qta_icon("mdi6.content-copy")),
            )

    def _open_main_window(self) -> None:
        mw = getattr(self.controller, "main_window", None)
        if mw is None:
            return
        if hasattr(mw, "show_translate_page"):
            mw.show_translate_page()
        else:
            mw.show_and_raise()

    @staticmethod
    def _find_lang_index(combo: ComboBox, code: str) -> int:
        idx = combo.findData(code)
        if idx >= 0:
            return idx
        lowered = code.strip().lower()
        for i in range(combo.count()):
            if str(combo.itemData(i) or "").strip().lower() == lowered:
                return i
        return -1

    def _refresh_engine_and_languages(self) -> None:
        """Populate the Capture Window's engine and language combos from controller state."""
        self._syncing_combos = True
        try:
            active_engine = self.controller.active_backend_name()
            no_translation = active_engine == "None"
            display_engine = (
                str(self.controller.settings.get("last_translation_engine", "translators-google"))
                if no_translation
                else active_engine
            )
            backend_names = [
                name for name in self.controller.available_backend_names() if name != "None"
            ]
            if not backend_names and display_engine != "None":
                backend_names = [display_engine]

            self.chk_no_translation.blockSignals(True)
            self.chk_no_translation.setChecked(no_translation)
            self.chk_no_translation.blockSignals(False)

            self.cb_engine.clear()
            for name in backend_names:
                self.cb_engine.addItem(
                    _friendly_engine_name(name),
                    icon=load_qta_icon("mdi6.translate"),
                    userData=name,
                )
            eng_idx = self.cb_engine.findData(display_engine)
            if eng_idx < 0 and self.cb_engine.count() > 0:
                eng_idx = 0
            if eng_idx >= 0:
                self.cb_engine.setCurrentIndex(eng_idx)

            self._populate_languages_for_current_engine()
            self._apply_translation_mode_state(no_translation)
        finally:
            self._syncing_combos = False

    def _apply_translation_mode_state(self, no_translation: bool) -> None:
        """Disable target language, swap, and engine selection when in OCR-only mode."""
        self.cb_engine.setEnabled(not no_translation)
        self.cb_target.setEnabled(not no_translation)
        self._btn_swap.setEnabled(not no_translation)

    def _on_no_translation_toggled(self, checked: bool) -> None:
        if self._syncing_combos:
            return
        if hasattr(self.controller, "set_translation_disabled"):
            if checked:
                self.controller.set_translation_disabled(True)
            else:
                selected = str(self.cb_engine.currentData() or "").strip()
                if selected and selected != "None" and hasattr(self.controller, "set_active_backend"):
                    self.controller.set_active_backend(selected)
                else:
                    self.controller.set_translation_disabled(False)
        elif hasattr(self.controller, "set_active_backend"):
            if checked:
                self.controller.set_active_backend("None")
            else:
                selected = str(self.cb_engine.currentData() or "translators-google").strip()
                self.controller.set_active_backend(selected or "translators-google")
        self._apply_translation_mode_state(bool(checked))
        self._sync_main_window_state()

    def _format_language_label(
        self,
        code: str,
        *,
        backend: Any,
        backend_name: str,
        mark_ocr_compat: bool = False,
    ) -> str:
        from screen_translate.ui.pages.main_window import (
            _OCR_INCOMPATIBLE_SUFFIX,
            _cached_pycountry_language_name,
        )

        label = ""
        backend_label = getattr(backend, "language_display_name", None)
        if callable(backend_label):
            try:
                label = str(backend_label(code)).strip()
            except Exception:
                label = ""
        if not label:
            label = _cached_pycountry_language_name(code)
        if bool(self.controller.settings.get("show_source_language_codes", False)) and mark_ocr_compat:
            label = f"[{code.upper()}] {label}"
        if mark_ocr_compat and hasattr(self.controller, "resolve_ocr_language_for_backend"):
            try:
                if self.controller.resolve_ocr_language_for_backend(backend_name, code) is None:
                    label += _OCR_INCOMPATIBLE_SUFFIX
            except Exception:
                pass
        return label

    def _update_source_language_tooltip(self, backend_name: str) -> None:
        code = str(self.cb_source.currentData() or "").strip()
        if (
            code
            and hasattr(self.controller, "resolve_ocr_language_for_backend")
            and self.controller.resolve_ocr_language_for_backend(backend_name, code) is None
        ):
            ocr_name = (
                self.controller.active_ocr_backend_name()
                if hasattr(self.controller, "active_ocr_backend_name")
                else "OCR"
            )
            self.cb_source.setToolTip(
                f"Source language '{code}' is not compatible with {ocr_name}. "
                "Install the language pack or add an OCR language override in Settings."
            )
        else:
            self.cb_source.setToolTip("Source language")

    def _populate_languages_for_current_engine(self) -> None:
        engine_name = str(self.cb_engine.currentData() or self.controller.active_backend_name())
        backends = getattr(self.controller, "_backends", {})
        backend = backends.get(engine_name) if isinstance(backends, dict) else None
        src_code = str(self.controller.settings.get("sourceLang", "auto"))
        tgt_code = str(self.controller.settings.get("targetLang", "en"))

        langs: list[str] = []
        if backend is not None and hasattr(backend, "available_languages"):
            try:
                langs = list(backend.available_languages())
            except Exception:
                langs = []
        if not langs:
            langs = ["auto", "en", "es", "fr", "de", "ja", "ko", "zh-CN", "id"]

        if backend is not None and hasattr(backend, "available_target_languages"):
            try:
                targets = list(backend.available_target_languages(src_code or "auto"))
            except Exception:
                targets = [code for code in langs if code.lower() != "auto"] or list(langs)
        else:
            targets = [code for code in langs if code.lower() != "auto"] or list(langs)

        def _sort_codes(codes: list[str], *, keep_auto_first: bool) -> list[str]:
            auto_items = [c for c in codes if c.lower() == "auto"] if keep_auto_first else []
            other_items = [c for c in codes if not (keep_auto_first and c.lower() == "auto")]
            other_items.sort(
                key=lambda c: self._format_language_label(
                    c, backend=backend, backend_name=engine_name, mark_ocr_compat=False
                ).casefold()
            )
            return [*auto_items, *other_items]

        self.cb_source.clear()
        for code in _sort_codes(langs, keep_auto_first=True):
            label = self._format_language_label(
                code, backend=backend, backend_name=engine_name, mark_ocr_compat=True
            )
            self.cb_source.addItem(label, userData=code)
        src_idx = self._find_lang_index(self.cb_source, src_code)
        if src_idx < 0 and self.cb_source.count() > 0:
            src_idx = 0
        if src_idx >= 0:
            self.cb_source.setCurrentIndex(src_idx)
        self._update_source_language_tooltip(engine_name)

        self.cb_target.clear()
        for code in _sort_codes(targets, keep_auto_first=False):
            label = self._format_language_label(
                code, backend=backend, backend_name=engine_name, mark_ocr_compat=False
            )
            self.cb_target.addItem(label, userData=code)
        tgt_idx = self._find_lang_index(self.cb_target, tgt_code)
        if tgt_idx < 0 and self.cb_target.count() > 0:
            tgt_idx = 0
        if tgt_idx >= 0:
            self.cb_target.setCurrentIndex(tgt_idx)

    def _sync_main_window_state(self) -> None:
        mw = getattr(self.controller, "main_window", None)
        if mw is not None and hasattr(mw, "_restore_state"):
            mw._restore_state()

    def _on_source_lang_changed(self, _index: int) -> None:
        if self._syncing_combos:
            return
        code = str(self.cb_source.currentData() or "").strip()
        if code:
            self.controller.settings.set("sourceLang", code)
            engine_name = str(self.cb_engine.currentData() or self.controller.active_backend_name())
            self._update_source_language_tooltip(engine_name)
            self._sync_main_window_state()

    def _on_target_lang_changed(self, _index: int) -> None:
        if self._syncing_combos:
            return
        code = str(self.cb_target.currentData() or "").strip()
        if code:
            self.controller.settings.set("targetLang", code)
            self._sync_main_window_state()

    def _on_engine_changed(self, _index: int) -> None:
        if self._syncing_combos:
            return
        engine_name = str(self.cb_engine.currentData() or "").strip()
        if not engine_name:
            return
        if hasattr(self.controller, "set_active_backend"):
            self.controller.set_active_backend(engine_name)
        self._syncing_combos = True
        try:
            self._populate_languages_for_current_engine()
        finally:
            self._syncing_combos = False
        self._sync_main_window_state()

    def _swap_languages(self) -> None:
        src = str(self.cb_source.currentData() or "")
        tgt = str(self.cb_target.currentData() or "")
        if not tgt:
            return
        self._syncing_combos = True
        try:
            new_src_idx = self._find_lang_index(self.cb_source, tgt)
            if new_src_idx >= 0:
                self.cb_source.setCurrentIndex(new_src_idx)
                self.controller.settings.set("sourceLang", str(self.cb_source.currentData() or tgt))
            if src and src.lower() != "auto":
                new_tgt_idx = self._find_lang_index(self.cb_target, src)
                if new_tgt_idx >= 0:
                    self.cb_target.setCurrentIndex(new_tgt_idx)
                    self.controller.settings.set("targetLang", str(self.cb_target.currentData() or src))
        finally:
            self._syncing_combos = False
        self._sync_main_window_state()

    def clear_lens_result(self) -> None:
        """Clear the embedded Lens overlay and return to transparent capture mode."""
        self._lens_translated_pixmap = None
        self._lens_original_pixmap = None
        self._lens_translated_text = ""
        self._lens_showing_translated = True
        self._update_controls_visibility()
        self.update()

    def _refresh_button_icons(self) -> None:
        """Keep primary and standard toolbar icons high-contrast for the active theme."""
        lens_primary = load_primary_qta_icon("mdi6.google-lens")
        self._btn_capture_lens.setIcon(lens_primary)
        self._btn_capture_lens_icon.setIcon(lens_primary)
        cam_ico = load_qta_icon("mdi6.camera-outline")
        self._btn_capture.setIcon(cam_ico)
        self._btn_capture_icon.setIcon(cam_ico)
        self._btn_drag.setIcon(load_qta_icon("mdi6.drag"))
        reg_ico = load_qta_icon("mdi6.selection-drag")
        self._btn_set_region.setIcon(reg_ico)
        self._btn_set_region_icon.setIcon(reg_ico)
        toggle_ico = load_qta_icon(
            "mdi6.image-outline" if self._lens_showing_translated else "mdi6.translate"
        )
        self._btn_lens_toggle.setIcon(toggle_ico)
        self._btn_lens_toggle_icon.setIcon(toggle_ico)
        self._btn_lens_clear.setIcon(load_qta_icon("mdi6.eraser"))
        self._btn_open_main.setIcon(load_qta_icon("mdi6.open-in-new"))
        self._btn_lens_copy.setIcon(load_qta_icon("mdi6.content-copy"))
        self._btn_close.setIcon(load_qta_icon("mdi6.close"))
        self._btn_swap.setIcon(load_qta_icon("mdi6.swap-horizontal"))

    def _on_theme_changed(self) -> None:
        self._refresh_button_icons()
        self._update_controls_visibility()

    def _update_compact_buttons(self) -> None:
        """Swap between full text+icon buttons and centered icon ToolButtons based on width."""
        compact = self.width() < 460
        is_virtual = str(self.controller.settings.get("capture_mode", "Floating Window")) == "Virtual Overlay"
        has_lens = self.has_lens_result()
        lens_label = "Show Original" if self._lens_showing_translated else "Show Translation"
        lens_tip = (
            "Show original captured screenshot"
            if self._lens_showing_translated
            else "Show translated Lens overlay"
        )
        toggle_ico = load_qta_icon(
            "mdi6.image-outline" if self._lens_showing_translated else "mdi6.translate"
        )

        self._btn_capture.setVisible(not compact)
        self._btn_capture_icon.setVisible(compact)

        self._btn_capture_lens.setVisible(not compact)
        self._btn_capture_lens_icon.setVisible(compact)

        self._btn_set_region.setVisible(is_virtual and not compact)
        self._btn_set_region_icon.setVisible(is_virtual and compact)

        self._btn_lens_toggle.setText(lens_label)
        self._btn_lens_toggle.setIcon(toggle_ico)
        self._btn_lens_toggle.setToolTip(lens_tip)
        self._btn_lens_toggle.setVisible(has_lens and not compact)
        self._btn_lens_toggle_icon.setIcon(toggle_ico)
        self._btn_lens_toggle_icon.setVisible(has_lens and compact)
        self._btn_lens_toggle_icon.setToolTip(lens_tip)

    def _update_controls_visibility(self) -> None:
        show_controls = self._hovered and self.show_controls_on_hover()
        self._controls_bar.setVisible(show_controls)
        self._size_grip.setVisible(show_controls)
        has_lens = self.has_lens_result()
        self._btn_lens_clear.setVisible(has_lens)
        self._update_compact_buttons()
        if isDarkTheme():
            bar_bg = "rgba(20, 20, 22, 238)"
            bar_border = "rgba(72, 74, 82, 210)"
            sep_color = "rgba(62, 64, 72, 180)"
        else:
            bar_bg = "rgba(251, 251, 252, 242)"
            bar_border = "rgba(204, 208, 216, 220)"
            sep_color = "rgba(218, 222, 228, 200)"
        self._controls_bar.setStyleSheet(
            f"""
            QFrame#CaptureControlsBar {{
                background-color: {bar_bg};
                border: 1px solid {bar_border};
                border-radius: 9px;
            }}
            QFrame#CaptureHSep, QFrame#CaptureVSep {{
                background-color: {sep_color};
                border: none;
            }}
            """
        )

    def changeEvent(self, event: QEvent) -> None:  # type: ignore[override]
        super().changeEvent(event)
        if event.type() in (QEvent.Type.PaletteChange, QEvent.Type.StyleChange):
            if hasattr(self, "_btn_capture"):
                self._refresh_button_icons()

    def resizeEvent(self, event: object) -> None:  # type: ignore[override]
        super().resizeEvent(event)  # type: ignore[arg-type]
        self._update_compact_buttons()

    def refresh_appearance(self) -> None:
        """Sync controls visibility, mode labels, engine/languages, and repaint from current settings."""
        self._sync_mode_ui()
        self._refresh_engine_and_languages()
        self._update_controls_visibility()
        self.update()

    def _has_open_combo_menu(self) -> bool:
        for cb in (self.cb_source, self.cb_target, self.cb_engine):
            menu = getattr(cb, "dropMenu", None)
            if menu is not None and menu.isVisible():
                return True
        return False

    # ------------------------------------------------------------------
    # Hover & drag events
    # ------------------------------------------------------------------

    def enterEvent(self, event: QEvent) -> None:  # type: ignore[override]
        self._hover_leave_timer.stop()
        if not self._hovered:
            self._hovered = True
            self._refresh_engine_and_languages()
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
        if QApplication.activePopupWidget() is not None or self._has_open_combo_menu():
            self._hover_leave_timer.start()
            return
        if self.rect().contains(self.mapFromGlobal(self.cursor().pos())):
            return
        self._hovered = False
        self._update_controls_visibility()
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_press(event)
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if self._drag_pos is not None:
            self._drag_move(event)
            return
        super().mouseMoveEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # type: ignore[override]
        if event.key() == Qt.Key.Key_Escape and self.has_lens_result():
            self.clear_lens_result()
            return
        if event.key() == Qt.Key.Key_Space and not event.isAutoRepeat():
            self.trigger_capture(lens=True)
            event.accept()
            return
        super().keyPressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if self._drag_pos is not None:
            self._drag_release(event)
            return
        super().mouseReleaseEvent(event)

    # ------------------------------------------------------------------
    # Right-click context menu (matching Query / Result floating windows)
    # ------------------------------------------------------------------

    def _add_opacity_submenu(
        self,
        parent_menu: QMenu,
        title: str,
        current_val: float,
        min_pct: int,
        presets: tuple[int, ...],
        setter: Any,
    ) -> None:
        cur_pct = round(current_val * 100)
        sub = parent_menu.addMenu(f"{title} ({cur_pct}%)")
        if sub is None:
            return
        slider_host = QWidget(sub)
        slider_layout = QHBoxLayout(slider_host)
        slider_layout.setContentsMargins(10, 6, 10, 6)
        slider_layout.setSpacing(8)
        slider = Slider(Qt.Orientation.Horizontal, slider_host)
        slider.setRange(min_pct, 100)
        slider.setValue(max(min_pct, min(100, cur_pct)))
        slider.setMinimumWidth(140)
        pct_lbl = QLabel(f"{slider.value()}%", slider_host)
        pct_lbl.setMinimumWidth(36)

        def _on_slider(val: int) -> None:
            pct_lbl.setText(f"{val}%")
            setter(val / 100.0)

        slider.valueChanged.connect(_on_slider)
        slider_layout.addWidget(slider, 1)
        slider_layout.addWidget(pct_lbl)
        slider_action = QWidgetAction(sub)
        slider_action.setDefaultWidget(slider_host)
        sub.addAction(slider_action)
        sub.addSeparator()
        for pct in presets:
            act = sub.addAction(f"{pct}%", lambda _checked=False, p=pct: setter(p / 100.0))
            if act is not None:
                act.setCheckable(True)
                act.setChecked(abs(cur_pct - pct) <= 3)

    def _build_context_menu(self) -> QMenu:
        """Build the full right-click popup menu matching Query/Result windows."""
        menu = QMenu(self)
        reason = self.controller.capture_unavailable_reason()

        if (act_cap := menu.addAction("Capture & Translate", lambda: self.trigger_capture(lens=False))) is not None:
            act_cap.setEnabled(not reason)
        if (act_lens := menu.addAction("Area Translate Overlay (Lens)", lambda: self.trigger_capture(lens=True))) is not None:
            act_lens.setEnabled(not reason)
        if (act_reg := menu.addAction("Set Capture Region", self._open_virtual_region_selector)) is not None:
            act_reg.setEnabled(not reason)
        if self.has_lens_result():
            menu.addSeparator()
            menu.addAction(
                "Show Original Image" if self._lens_showing_translated else "Show Translated Overlay",
                self.toggle_lens_original,
            )
            if self._lens_translated_text:
                menu.addAction("Copy Lens Text", self.copy_lens_text)
            menu.addAction("Clear Lens Overlay", self.clear_lens_result)
        menu.addSeparator()

        if (act_hover_ctrl := menu.addAction("Show Controls on Hover")) is not None:
            act_hover_ctrl.setCheckable(True)
            act_hover_ctrl.setChecked(self.show_controls_on_hover())
            act_hover_ctrl.triggered.connect(self.set_show_controls_on_hover)

        if (act_pin := menu.addAction("Pinned (Frameless)")) is not None:
            act_pin.setCheckable(True)
            act_pin.setChecked(self.is_pinned())
            act_pin.triggered.connect(self.set_pinned)

        menu.addSeparator()
        self._add_opacity_submenu(
            menu,
            "Idle Fill Opacity",
            self.idle_opacity(),
            0,
            (0, 8, 20, 40, 60),
            self.set_idle_opacity,
        )
        self._add_opacity_submenu(
            menu,
            "Hover Fill Opacity",
            self.hover_opacity(),
            0,
            (15, 35, 50, 70, 85),
            self.set_hover_opacity,
        )
        self._add_opacity_submenu(
            menu,
            "Border Opacity",
            self.border_opacity(),
            10,
            (100, 85, 60, 40, 20),
            self.set_border_opacity,
        )
        menu.addAction("Change Border Color…", self._pick_border_color)
        menu.addAction("Change Background Color…", self._pick_bg_color)
        menu.addSeparator()

        if self.controller.main_window is not None:
            menu.addAction("Show Main Window", self.controller.main_window.show_and_raise)
            menu.addAction("Settings", self.controller.main_window._open_settings)
        menu.addAction("Close", self.hide)
        return menu

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:  # type: ignore[override]
        """Show the full context menu on right-click."""
        self._menu_open = True
        self._hover_leave_timer.stop()
        try:
            menu = self._build_context_menu()
            menu.exec(event.globalPos())
        finally:
            self._menu_open = False
            if not self.rect().contains(self.mapFromGlobal(self.cursor().pos())):
                self._hover_leave_timer.start()

    def paintEvent(self, event: object) -> None:  # type: ignore[override]
        """Draw a subtle translucent overlay focused on a crisp boundary border."""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        fill_opacity = self.hover_opacity() if self._hovered else self.idle_opacity()
        fill_color = QColor(self.background_color())
        # Keep alpha >= 1 so Qt/OS still delivers hover & right-click hit-testing across the interior.
        fill_alpha = max(1, min(230, round(255 * fill_opacity)))
        fill_color.setAlpha(fill_alpha)

        outer = QRectF(1.5, 1.5, max(1.0, self.width() - 3.0), max(1.0, self.height() - 3.0))
        if self.has_lens_result():
            active_pm = (
                self._lens_translated_pixmap
                if self._lens_showing_translated
                else self._lens_original_pixmap
            )
            if active_pm is not None and not active_pm.isNull():
                painter.drawPixmap(self.rect(), active_pm)
        else:
            painter.setBrush(fill_color)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(outer, 6.0, 6.0)

        border_opacity = min(1.0, self.border_opacity() + (0.15 if self._hovered else 0.0))
        border_color = QColor(self.border_color())
        border_color.setAlpha(max(20, min(255, round(255 * border_opacity))))
        pen_width = 2.5 if self._hovered else 2.0
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(border_color, pen_width))
        painter.drawRoundedRect(outer, 6.0, 6.0)

        # Subtle corner brackets so the exact capture boundary stays unmistakable even at very low fill opacity
        corner_len = min(14.0, outer.width() / 4.0, outer.height() / 4.0)
        if corner_len >= 6.0:
            bracket_pen = QPen(border_color, pen_width + 0.8)
            painter.setPen(bracket_pen)
            left, top, right, bottom = outer.left(), outer.top(), outer.right(), outer.bottom()
            painter.drawLine(QPoint(round(left), round(top)), QPoint(round(left + corner_len), round(top)))
            painter.drawLine(QPoint(round(left), round(top)), QPoint(round(left), round(top + corner_len)))
            painter.drawLine(QPoint(round(right), round(top)), QPoint(round(right - corner_len), round(top)))
            painter.drawLine(QPoint(round(right), round(top)), QPoint(round(right), round(top + corner_len)))
            painter.drawLine(QPoint(round(left), round(bottom)), QPoint(round(left + corner_len), round(bottom)))
            painter.drawLine(QPoint(round(left), round(bottom)), QPoint(round(left), round(bottom - corner_len)))
            painter.drawLine(QPoint(round(right), round(bottom)), QPoint(round(right - corner_len), round(bottom)))
            painter.drawLine(QPoint(round(right), round(bottom)), QPoint(round(right), round(bottom - corner_len)))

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

    @pyqtSlot()
    @pyqtSlot(bool)
    def trigger_capture(
        self,
        lens: bool = False,
        after_action: str | None = None,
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
                if lens or after_action == "lens":
                    self.controller.run_lens_ocr(
                        pil_img,
                        anchor_rect=capture_rect,
                        run_id=run_id,
                        task_context=task_context,
                        in_capture_window=True,
                    )
                else:
                    action = (
                        str(task_context.get("after_capture_action", "translate"))
                        if task_context and task_context.get("override_after_capture")
                        else (after_action or "translate")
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

    def show_controls_on_hover(self) -> bool:
        """Return whether action controls appear when hovering over the capture window."""
        return bool(self.controller.settings.get("capture_window_show_controls_on_hover", True))

    def set_show_controls_on_hover(self, enabled: bool) -> None:
        """Persist and apply hover-control visibility."""
        self.controller.settings.set("capture_window_show_controls_on_hover", bool(enabled))
        self._update_controls_visibility()
        self.update()

    def idle_opacity(self) -> float:
        """Return background fill opacity when not hovered (0.0-1.0)."""
        return min(1.0, max(0.0, float(self.controller.settings.get("capture_window_idle_opacity", 0.08))))

    def set_idle_opacity(self, opacity: float) -> None:
        """Persist and apply idle background fill opacity."""
        val = min(1.0, max(0.0, float(opacity)))
        self.controller.settings.set("capture_window_idle_opacity", round(val, 2))
        self._update_controls_visibility()
        self.update()

    def hover_opacity(self) -> float:
        """Return background fill opacity when hovered (0.0-1.0)."""
        return min(1.0, max(0.0, float(self.controller.settings.get("capture_window_hover_opacity", 0.35))))

    def set_hover_opacity(self, opacity: float) -> None:
        """Persist and apply hover background fill opacity."""
        val = min(1.0, max(0.0, float(opacity)))
        self.controller.settings.set("capture_window_hover_opacity", round(val, 2))
        self._update_controls_visibility()
        self.update()

    def border_opacity(self) -> float:
        """Return border opacity (0.1-1.0)."""
        return min(1.0, max(0.1, float(self.controller.settings.get("capture_window_border_opacity", 0.85))))

    def set_border_opacity(self, opacity: float) -> None:
        """Persist and apply border opacity."""
        val = min(1.0, max(0.1, float(opacity)))
        self.controller.settings.set("capture_window_border_opacity", round(val, 2))
        self.update()

    def border_color(self) -> str:
        """Return the configured capture border color."""
        return str(self.controller.settings.get("capture_window_border_color", "#38bdf8"))

    def set_border_color(self, color: str) -> None:
        """Persist and apply a new capture border color."""
        self.controller.settings.set("capture_window_border_color", color)
        self.update()

    def set_overlay_opacity(self, opacity: float) -> None:
        """Adjust hover fill opacity (legacy alias kept for Tools menu compatibility)."""
        self.set_hover_opacity(opacity)

    def _adjust_opacity(self, delta: float) -> None:
        self.set_hover_opacity(self.hover_opacity() + delta)

    def overlay_opacity(self) -> float:
        """Return the current hover fill opacity."""
        return self.hover_opacity()

    def background_color(self) -> str:
        """Return the configured capture tint color."""
        return str(self.controller.settings.get("capture_window_bg_color", "#000000"))

    def set_background_color(self, color: str) -> None:
        """Persist and apply a new capture tint color."""
        self.controller.settings.set("capture_window_bg_color", color)
        self.update()

    def _pick_border_color(self) -> None:
        current = QColor(self.border_color())
        chosen = QColorDialog.getColor(current, self, "Choose Capture Window Border Color")
        if chosen.isValid():
            self.set_border_color(chosen.name())

    def _pick_bg_color(self) -> None:
        current = QColor(self.background_color())
        chosen = QColorDialog.getColor(current, self, "Choose Capture Window Background Color")
        if chosen.isValid():
            self.set_background_color(chosen.name())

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
        self._update_compact_buttons()
        self._btn_drag.setToolTip(
            "Use Set Region to define the virtual capture area"
            if is_virtual
            else "Drag to move the capture window"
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
