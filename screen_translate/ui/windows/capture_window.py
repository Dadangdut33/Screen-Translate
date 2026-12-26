"""Transparent, draggable/resizable capture overlay window."""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import time
from collections.abc import Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from PyQt6.QtCore import (
    QEvent,
    QObject,
    QPoint,
    QRect,
    QRectF,
    QSize,
    Qt,
    QThreadPool,
    QTimer,
    pyqtSlot,
)
from PyQt6.QtGui import (
    QCloseEvent,
    QColor,
    QContextMenuEvent,
    QCursor,
    QFont,
    QFontMetricsF,
    QGuiApplication,
    QHideEvent,
    QKeyEvent,
    QMouseEvent,
    QMoveEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRegion,
    QShowEvent,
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
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)
from qfluentwidgets import (
    Action,
    ComboBox,
    PushButton,
    RoundMenu,
    Slider,
    TogglePushButton,
    ToggleToolButton,
    ToolButton,
    TransparentTogglePushButton,
    TransparentToolButton,
    isDarkTheme,
    qconfig,
    setCustomStyleSheet,
    themeColor,
)

from screen_translate.config.capture_presets import (
    CapturePreset,
    delete_capture_preset_cascade,
    load_capture_presets,
    new_preset_id,
    save_capture_presets,
)
from screen_translate.config.capture_toolbar import (
    CAPTURE_TOOLBAR_MAX_ROWS,
    action_supports_colors,
    load_capture_toolbar_items,
)
from screen_translate.core.dictionary import join_selected_words
from screen_translate.core.ocr_images import new_ocr_run_id
from screen_translate.ui.hotkeys import resolve_snip_item_colors
from screen_translate.ui.screen_capture import (
    capture_rect_image,
    compute_frame_signature,
    frame_changed_percent,
    frame_has_content,
    save_cropped_image,
)
from screen_translate.ui.theme.style_sheet import StyleSheet
from screen_translate.ui.theme.utils import load_icon
from screen_translate.ui.widgets.capture_preset_dialog import (
    CapturePresetNameDialog,
    confirm_delete_preset,
    format_preset_languages,
    format_preset_output,
    show_preset_notice,
    suggest_preset_name,
)
from screen_translate.ui.widgets.icons import (
    load_colored_qta_icon,
    load_primary_qta_icon,
    load_qta_icon,
)
from screen_translate.ui.widgets.language_flags import language_flag_icon
from screen_translate.ui.widgets.suggestion_combo import SuggestionComboBox
from screen_translate.ui.windows.quick_translate_popup import _friendly_engine_name

if TYPE_CHECKING:
    from screen_translate.ui.controller import AppController

logger = logging.getLogger(__name__)

LIVE_SENSITIVITY_PRESETS: tuple[tuple[str, str, int, int], ...] = (
    ("very_low", "Very Low (Strict — best for games)", 8, 36),
    ("low", "Low (Games / animated BG)", 4, 28),
    ("medium", "Medium (Balanced — Default)", 1, 18),
    ("high", "High (Subtle / small text)", 1, 12),
)

_MIN_CAPTURE_WIDTH = 32
_MIN_CAPTURE_HEIGHT = 24
_WAYLAND_MIN_CAPTURE_WIDTH = 260
_WAYLAND_MIN_CAPTURE_HEIGHT = 110

_WDA_NONE = 0x00000000
_WDA_EXCLUDEFROMCAPTURE = 0x00000011
_GWL_EXSTYLE = -20
_WS_EX_TRANSPARENT = 0x00000020
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOZORDER = 0x0004
_SWP_NOACTIVATE = 0x0010
_SWP_FRAMECHANGED = 0x0020


def _set_win32_click_through(widget: QWidget, enabled: bool) -> bool:
    """Toggle WS_EX_TRANSPARENT on *widget* on Windows without flickering."""
    if sys.platform != "win32":
        return False
    if QGuiApplication.platformName() in {"offscreen", "minimal"}:
        return False
    try:
        hwnd = int(widget.winId())
        if not hwnd:
            return False
        user32 = ctypes.windll.user32
        style = int(user32.GetWindowLongW(hwnd, _GWL_EXSTYLE))
        new_style = (style | _WS_EX_TRANSPARENT) if enabled else (style & ~_WS_EX_TRANSPARENT)
        if new_style != style:
            user32.SetWindowLongW(hwnd, _GWL_EXSTYLE, new_style)
            user32.SetWindowPos(
                hwnd,
                0,
                0,
                0,
                0,
                0,
                _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOZORDER | _SWP_NOACTIVATE | _SWP_FRAMECHANGED,
            )
        return enabled
    except Exception:
        return False


def _set_win32_exclude_from_capture(widget: QWidget, exclude: bool = True) -> bool:
    """Toggle OS-level screen-capture exclusion for *widget* on Windows 10 2004+ / 11.

    Returns True when *exclude* is active and successfully applied by DWM.
    """
    if sys.platform != "win32":
        return False
    if QGuiApplication.platformName() in {"offscreen", "minimal"}:
        return False
    try:
        if sys.getwindowsversion().build < 19041:
            return False
        hwnd = int(widget.winId())
        if not hwnd:
            return False
        affinity = _WDA_EXCLUDEFROMCAPTURE if exclude else _WDA_NONE
        ok = bool(ctypes.windll.user32.SetWindowDisplayAffinity(hwnd, affinity))
        return ok if exclude else False
    except Exception:
        return False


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
        self._resize_edges = Qt.Edge(0)
        self._resize_origin: QPoint | None = None
        self._resize_start_geo: QRect | None = None
        self._resize_margin = 6
        self._is_hidden_titlebar = False
        self._hovered = False
        self._menu_open = False
        self._pinned = True
        self._always_on_top = True
        self._syncing_combos = False
        self._is_wayland = os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland"
        self._lens_translated_pixmap: QPixmap | None = None
        self._lens_original_pixmap: QPixmap | None = None
        self._lens_source_image: Any = None
        self._lens_blocks: list[Any] = []
        self._lens_translated_text: str = ""
        self._lens_showing_translated: bool = True
        self._lens_word_hits_translated: list[Any] = []
        self._lens_word_hits_original: list[Any] = []
        self._lens_selected_indices: set[int] = set()
        self._lens_hover_word_rect: QRectF | None = None
        self._press_global_pos: QPoint | None = None
        self._lens_press_ctrl: bool = False
        self._lens_press_hit_idx: int | None = None
        self._lens_hold_duration_ms: int = 380
        self._lens_hold_tick_ms: int = 16
        self._lens_hold_word: str = ""
        self._lens_hold_rect: QRectF | None = None
        self._lens_hold_rects: list[QRectF] = []
        self._lens_hold_global_pos: QPoint | None = None
        self._lens_hold_started_at: float = 0.0
        self._lens_hold_progress: float = 0.0
        self._lens_hold_triggered: bool = False
        self._lens_hold_timer = QTimer(self)
        self._lens_hold_timer.setInterval(self._lens_hold_tick_ms)
        self._lens_hold_timer.timeout.connect(self._on_lens_hold_tick)
        self._lens_auto_clear_timer = QTimer(self)
        self._lens_auto_clear_timer.setSingleShot(True)
        self._lens_auto_clear_timer.timeout.connect(self._on_lens_auto_clear_timeout)
        self._live_monitoring: bool = False
        self._live_armed: bool = False
        self._live_last_probe_sig: bytes | None = None
        self._live_pending_sig: bytes | None = None
        self._live_needs_probe_baseline: bool = False
        self._live_force_capture: bool = False
        self._live_job_in_flight: bool = False
        self._live_job_started_at: float = 0.0
        self._live_cooldown_until: float = 0.0
        self._live_controller_busy: bool = False
        self._capturing_live_hide: bool = False
        self._excluded_from_capture: bool = False
        self._live_timer = QTimer(self)
        self._live_timer.timeout.connect(self._on_live_tick)
        self._live_activity_text: str = ""
        self._live_activity_kind: str = "info"
        self._live_activity_active: bool = False
        self._live_activity_opacity: float = 0.0
        self._live_activity_hold_timer = QTimer(self)
        self._live_activity_hold_timer.setSingleShot(True)
        self._live_activity_hold_timer.timeout.connect(self._start_live_activity_fade)
        self._live_activity_fade_timer = QTimer(self)
        self._live_activity_fade_timer.setInterval(33)
        self._live_activity_fade_timer.timeout.connect(self._on_live_activity_fade_tick)
        self._hover_leave_timer = QTimer(self)
        self._hover_leave_timer.setSingleShot(True)
        self._hover_leave_timer.setInterval(240)
        self._hover_leave_timer.timeout.connect(self._on_hover_leave_timeout)
        self._engines_dirty = False
        self._lang_request_id = 0
        self._last_engine_lang_sig: tuple[object, ...] | None = None
        self._controls_bar_theme_dark: bool | None = None
        self._controls_bar_size_dirty: bool = True
        self._last_compact_key: tuple[object, ...] | None = None
        self._toolbar_layout_revision: int = 0
        self._last_controls_has_lens: bool | None = None
        self._loading_active: bool = False
        self._loading_stage: str = ""
        self._loading_preview_pixmap: QPixmap | None = None
        self._loading_angle: int = 0
        self._loading_timer = QTimer(self)
        self._loading_timer.setInterval(33)
        self._loading_timer.timeout.connect(self._on_loading_tick)
        self._active_preset_id: str | None = None
        self._dynamic_toolbar_widgets: list[QWidget] = []
        self._toolbar_text_clones: dict[str, QWidget] = {}
        self._toolbar_has_flex: bool = False
        self._visible_toolbar_builtins: set[str] = set()
        self._toolbar_builtin_cfg: dict[str, dict[str, Any]] = {}
        StyleSheet.FLOATING_WINDOW.apply(self)

        icon = load_icon()
        if not icon.isNull():
            self.setWindowIcon(icon)

        if self._is_wayland:
            self.setMinimumSize(_WAYLAND_MIN_CAPTURE_WIDTH, _WAYLAND_MIN_CAPTURE_HEIGHT)
        else:
            self.setMinimumSize(_MIN_CAPTURE_WIDTH, _MIN_CAPTURE_HEIGHT)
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
                self._on_translation_backends_reloaded
            )
        if hasattr(self.controller, "status_busy"):
            self.controller.status_busy.connect(self._on_live_pipeline_busy)
        if hasattr(self.controller, "status_idle"):
            self.controller.status_idle.connect(self._on_live_pipeline_idle)
        if hasattr(self.controller, "ocr_started"):
            self.controller.ocr_started.connect(self._on_live_ocr_started)
        if hasattr(self.controller, "ocr_completed"):
            self.controller.ocr_completed.connect(self._on_live_ocr_completed)
        if hasattr(self.controller, "ocr_failed"):
            self.controller.ocr_failed.connect(self._on_live_ocr_failed)
        if hasattr(self.controller, "translation_started"):
            self.controller.translation_started.connect(self._on_live_translation_started)
        if hasattr(self.controller, "translation_completed"):
            self.controller.translation_completed.connect(self._on_live_translation_completed)
        if hasattr(self.controller, "translation_failed"):
            self.controller.translation_failed.connect(self._on_live_translation_failed)
        if hasattr(self.controller, "lens_completed"):
            self.controller.lens_completed.connect(self._on_live_lens_completed)
        if hasattr(self.controller, "capture_toolbar_changed"):
            self.controller.capture_toolbar_changed.connect(self.reload_toolbar_layout)
        gui_app = QGuiApplication.instance()
        if isinstance(gui_app, QGuiApplication):
            gui_app.focusWindowChanged.connect(self._on_app_focus_window_changed)
        self.destroyed.connect(self._disconnect_global_signals)
        ocr_ctrl = getattr(self.controller, "ocr", None)
        if ocr_ctrl is not None and hasattr(ocr_ctrl, "changed"):
            ocr_ctrl.changed.connect(self._on_ocr_changed)
        self.refresh_appearance()
        self.refresh_ocr_readiness()

    def refresh_ocr_readiness(self, *_args: object) -> None:
        """Keep a previously opened overlay in sync with OCR setup and jobs."""
        reason = self.controller.capture_unavailable_reason()
        is_busy_only = bool(
            reason and getattr(getattr(self.controller, "ocr", None), "busy", False)
        )
        for btn in (self._btn_capture_trigger, self._btn_capture_trigger_icon):
            btn.setEnabled(not reason)
        self._btn_live.setEnabled(
            self._live_monitoring or self._live_armed or not reason or is_busy_only
        )
        self._sync_live_buttons()
        for btn in (self._btn_set_region, self._btn_set_region_icon):
            btn.setEnabled(not reason)
        self._sync_mode_ui()

    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        if self._is_wayland:
            layout.setContentsMargins(6, 6, 6, 6)
            layout.setSpacing(4)
        else:
            layout.setContentsMargins(2, 2, 2, 2)
            layout.setSpacing(0)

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
        self._controls_bar.setObjectName("CaptureControlsBar")
        self._controls_bar.setMouseTracking(True)
        self._controls_bar.installEventFilter(self)
        if not self._is_wayland:
            self._controls_bar.setAttribute(
                Qt.WidgetAttribute.WA_TranslucentBackground, False
            )
        self._controls_outer = QVBoxLayout(self._controls_bar)
        self._controls_outer.setContentsMargins(8, 6, 8, 6)
        self._controls_outer.setSpacing(6)

        # Persistent built-in toolbar widgets (rearranged cleanly by reload_toolbar_layout)
        self._btn_drag = TransparentToolButton(
            load_qta_icon("mdi6.drag"), self._controls_bar
        )
        self._btn_drag.setObjectName("capture_drag_button")
        self._btn_drag.setFixedSize(28, 28)
        self._btn_drag.setIconSize(QSize(15, 15))
        self._btn_drag.setToolTip("Drag to move the capture window")
        self._btn_drag.setCursor(Qt.CursorShape.OpenHandCursor)

        # Unified Mode Switch: Lens (in-window overlay) vs Capture (window/text)
        self._mode_switch = QFrame(self._controls_bar)
        self._mode_switch.setObjectName("CaptureModeSwitch")
        self._mode_switch.setFixedHeight(30)
        mode_layout = QHBoxLayout(self._mode_switch)
        mode_layout.setContentsMargins(2, 2, 2, 2)
        mode_layout.setSpacing(2)

        self._btn_mode_lens = TransparentTogglePushButton("Lens", self._mode_switch)
        self._btn_mode_lens.setFixedHeight(26)
        self._btn_mode_lens.setIconSize(QSize(18, 18))
        self._btn_mode_lens.setToolTip(
            "Lens mode: translate & overlay text inside this frame"
        )
        self._btn_mode_lens.clicked.connect(lambda: self.set_live_output_mode("lens"))
        mode_layout.addWidget(self._btn_mode_lens)

        self._btn_mode_capture = TransparentTogglePushButton(
            "Capture", self._mode_switch
        )
        self._btn_mode_capture.setFixedHeight(26)
        self._btn_mode_capture.setIconSize(QSize(18, 18))
        self._btn_mode_capture.setToolTip(
            "Capture mode: send text to Result / Main window"
        )
        self._btn_mode_capture.clicked.connect(
            lambda: self.set_live_output_mode("translate")
        )
        mode_layout.addWidget(self._btn_mode_capture)

        self._btn_mode_lens_icon = ToggleToolButton(self._controls_bar)
        self._btn_mode_lens_icon.setFixedSize(28, 28)
        self._btn_mode_lens_icon.setIconSize(QSize(18, 18))
        self._btn_mode_lens_icon.setToolTip(self._btn_mode_lens.toolTip())
        self._btn_mode_lens_icon.clicked.connect(
            lambda: self.set_live_output_mode("lens")
        )
        self._btn_mode_lens_icon.hide()

        self._btn_mode_capture_icon = ToggleToolButton(self._controls_bar)
        self._btn_mode_capture_icon.setFixedSize(28, 28)
        self._btn_mode_capture_icon.setIconSize(QSize(18, 18))
        self._btn_mode_capture_icon.setToolTip(self._btn_mode_capture.toolTip())
        self._btn_mode_capture_icon.clicked.connect(
            lambda: self.set_live_output_mode("translate")
        )
        self._btn_mode_capture_icon.hide()

        # One-shot action button executing whichever mode is active (or stopping live mode).
        self._btn_capture_trigger = PushButton("Translate", self._controls_bar)
        self._btn_capture_trigger.setFixedHeight(30)
        self._btn_capture_trigger.setIcon(load_qta_icon("mdi6.play-outline"))
        self._btn_capture_trigger.setToolTip("Run selected mode")
        self._btn_capture_trigger.clicked.connect(self._on_capture_trigger_clicked)

        self._btn_capture_trigger_icon = ToolButton(
            load_qta_icon("mdi6.play-outline"), self._controls_bar
        )
        self._btn_capture_trigger_icon.setFixedSize(30, 30)
        self._btn_capture_trigger_icon.setIconSize(QSize(15, 15))
        self._btn_capture_trigger_icon.setToolTip("Run selected mode")
        self._btn_capture_trigger_icon.clicked.connect(self._on_capture_trigger_clicked)
        self._btn_capture_trigger_icon.hide()

        # Keep live monitoring available as a compact toolbar toggle.
        self._btn_live = ToggleToolButton(self._controls_bar)
        self._btn_live.setFixedSize(28, 28)
        self._btn_live.setIconSize(QSize(18, 18))
        self._btn_live.setIcon(
            load_primary_qta_icon("mdi6.radar")
            if self._live_monitoring
            else load_qta_icon("mdi6.radar")
        )
        self._btn_live.setToolTip("Toggle automatic live capture for the selected mode")
        self._btn_live.toggled.connect(self._on_live_button_toggled)

        self._btn_set_region = PushButton("Region", self._controls_bar)
        self._btn_set_region.setFixedHeight(30)
        self._btn_set_region.setIcon(load_qta_icon("mdi6.selection-drag"))
        self._btn_set_region.setToolTip("Select capture region on screen")
        self._btn_set_region.clicked.connect(self._open_virtual_region_selector)

        self._btn_set_region_icon = ToolButton(
            load_qta_icon("mdi6.selection-drag"), self._controls_bar
        )
        self._btn_set_region_icon.setFixedSize(28, 28)
        self._btn_set_region_icon.setIconSize(QSize(15, 15))
        self._btn_set_region_icon.setToolTip("Select capture region on screen")
        self._btn_set_region_icon.clicked.connect(self._open_virtual_region_selector)
        self._btn_set_region_icon.hide()

        # Compact icon-only switch button for Original vs Translation Lens overlay
        self._btn_lens_toggle = ToggleToolButton(self._controls_bar)
        self._btn_lens_toggle.setObjectName("capture_lens_switch_button")
        self._btn_lens_toggle.setFixedSize(28, 28)
        self._btn_lens_toggle.setIconSize(QSize(16, 16))
        self._btn_lens_toggle.setIcon(load_primary_qta_icon("mdi6.toggle-switch-outline"))
        self._btn_lens_toggle.setToolTip("Translation overlay ON — click to switch to original image")
        self._btn_lens_toggle.clicked.connect(self.toggle_lens_original)
        self._btn_lens_toggle.hide()

        self._btn_lens_clear = TransparentToolButton(
            load_qta_icon("mdi6.eraser"), self._controls_bar
        )
        self._btn_lens_clear.setFixedSize(28, 28)
        self._btn_lens_clear.setIconSize(QSize(15, 15))
        self._btn_lens_clear.setToolTip(
            "Clear Lens overlay and return to transparent capture box (Esc)"
        )
        self._btn_lens_clear.clicked.connect(self.clear_lens_result)
        self._btn_lens_clear.hide()

        self._btn_presets = TransparentToolButton(load_qta_icon("mdi6.bookmark-multiple-outline"), self._controls_bar)
        self._btn_presets.setFixedSize(28, 28)
        self._btn_presets.setAccessibleName("Capture presets")
        self._btn_presets.setToolTip("Capture presets\nSave or restore a region, languages, and translation setup.")
        self._btn_presets.clicked.connect(self._show_presets_menu)

        self._btn_dict_mode = ToggleToolButton(self._controls_bar)
        self._btn_dict_mode.setFixedSize(28, 28)
        self._btn_dict_mode.setIconSize(QSize(15, 15))
        dict_on = bool(self.controller.settings.get("dictionary_hover_mode", True))
        self._btn_dict_mode.setChecked(dict_on)
        self._btn_dict_mode.setToolTip(
            "Dictionary hover mode (click words in Lens overlay for definitions)"
        )
        self._btn_dict_mode.toggled.connect(self._on_dict_mode_toggled)

        self._btn_click_through = ToggleToolButton(self._controls_bar)
        self._btn_click_through.setObjectName("capture_click_through_button")
        self._btn_click_through.setFixedSize(28, 28)
        self._btn_click_through.setIconSize(QSize(15, 15))
        self._btn_click_through.setChecked(self.is_click_through())
        self._btn_click_through.toggled.connect(self.set_click_through)

        self._btn_lock = ToggleToolButton(self._controls_bar)
        self._btn_lock.setObjectName("capture_lock_button")
        self._btn_lock.setFixedSize(28, 28)
        self._btn_lock.setIconSize(QSize(15, 15))
        self._btn_lock.setChecked(self.is_locked())
        self._btn_lock.toggled.connect(self.set_locked)

        self._btn_open_main = TransparentToolButton(self._controls_bar)
        self._btn_open_main.setFixedSize(28, 28)
        self._btn_open_main.setIconSize(QSize(15, 15))
        self._btn_open_main.setToolTip("Open Main Window")
        self._btn_open_main.clicked.connect(self._open_main_window)

        self._btn_lens_copy = TransparentToolButton(self._controls_bar)
        self._btn_lens_copy.setFixedSize(28, 28)
        self._btn_lens_copy.setIconSize(QSize(15, 15))
        self._btn_lens_copy.setToolTip("Copy translated text")
        self._btn_lens_copy.clicked.connect(self.copy_lens_text)

        self._btn_close = TransparentToolButton(self._controls_bar)
        self._btn_close.setFixedSize(28, 28)
        self._btn_close.setIconSize(QSize(15, 15))
        self._btn_close.setToolTip("Hide Capture Window")
        self._btn_close.clicked.connect(self.hide)

        self.cb_source = SuggestionComboBox(self._controls_bar)
        self.cb_source.setMinimumWidth(90)
        self.cb_source.setMaximumWidth(168)
        self.cb_source.setFixedHeight(26)
        self.cb_source.setMaxVisibleItems(10)
        self.cb_source.setPlaceholderText("Source")
        self.cb_source.setToolTip("Source language (type to search)")
        self.cb_source.currentIndexChanged.connect(self._on_source_lang_changed)
        self.cb_source.committed.connect(self._on_source_lang_changed)

        self._btn_swap = TransparentToolButton(self._controls_bar)
        self._btn_swap.setFixedSize(26, 26)
        self._btn_swap.setIconSize(QSize(14, 14))
        self._btn_swap.setToolTip("Swap source and target languages")
        self._btn_swap.clicked.connect(self._swap_languages)

        self.cb_target = SuggestionComboBox(self._controls_bar)
        self.cb_target.setMinimumWidth(90)
        self.cb_target.setMaximumWidth(168)
        self.cb_target.setFixedHeight(26)
        self.cb_target.setMaxVisibleItems(10)
        self.cb_target.setPlaceholderText("Target")
        self.cb_target.setToolTip("Target language (type to search)")
        self.cb_target.currentIndexChanged.connect(self._on_target_lang_changed)
        self.cb_target.committed.connect(self._on_target_lang_changed)

        # Compact icon-button dropdown pickers for OCR & Translation engines (keeps bar narrow)
        self._btn_ocr_picker = TransparentToolButton(self._controls_bar)
        self._btn_ocr_picker.setFixedSize(28, 28)
        self._btn_ocr_picker.setIconSize(QSize(15, 15))
        self._btn_ocr_picker.setToolTip("Choose OCR engine")
        self._btn_ocr_picker.clicked.connect(self._show_ocr_picker_menu)

        self._btn_engine_picker = TransparentToolButton(self._controls_bar)
        self._btn_engine_picker.setFixedSize(28, 28)
        self._btn_engine_picker.setIconSize(QSize(15, 15))
        self._btn_engine_picker.setToolTip("Choose translation engine")
        self._btn_engine_picker.clicked.connect(self._show_engine_picker_menu)

        # Hidden backing ComboBoxes kept in sync for state/compatibility
        self.cb_ocr = ComboBox(self._controls_bar)
        self.cb_ocr.setMaxVisibleItems(10)
        self.cb_ocr.currentIndexChanged.connect(self._on_ocr_engine_changed)
        self.cb_ocr.hide()

        self.cb_engine = ComboBox(self._controls_bar)
        self.cb_engine.setMaxVisibleItems(10)
        self.cb_engine.currentIndexChanged.connect(self._on_engine_changed)
        self.cb_engine.hide()

        self.chk_no_translation = ToggleToolButton(self._controls_bar)
        self.chk_no_translation.setFixedSize(28, 28)
        self.chk_no_translation.setIconSize(QSize(15, 15))
        self.chk_no_translation.setToolTip(
            "OCR Only (No Translation): OFF (click to skip translation)"
        )
        self.chk_no_translation.toggled.connect(self._on_no_translation_toggled)

        if self._is_wayland:
            layout.addWidget(self._controls_bar)
        else:
            self._controls_bar.hide()
        layout.addStretch()

        # Size grip in bottom-right corner
        grip_row = QHBoxLayout()
        grip_row.setContentsMargins(0, 0, 0, 0)
        grip_row.addStretch()
        self._size_grip = QSizeGrip(self)
        self._size_grip.setFixedSize(12, 12)
        grip_row.addWidget(self._size_grip)
        layout.addLayout(grip_row)

        # Drag interactions on both the drag icon button and window body
        self._btn_drag.mousePressEvent = self._drag_press  # type: ignore[method-assign]
        self._btn_drag.mouseMoveEvent = self._drag_move  # type: ignore[method-assign]
        self._btn_drag.mouseReleaseEvent = self._drag_release  # type: ignore[method-assign]

        self.reload_toolbar_layout()
        self._refresh_engine_and_languages()

    def has_lens_result(self) -> bool:
        """Return True when a Lens translated overlay is currently displayed inside CaptureWindow."""
        return (
            self._lens_translated_pixmap is not None
            and not self._lens_translated_pixmap.isNull()
        )

    def show_lens_result(
        self,
        image: Any,
        blocks: list[Any],
        original_text: str,
        translated_text: str,
        *,
        anchor_rect: QRect | None = None,
        activate: bool = True,
    ) -> None:
        """Render the Lens translated overlay directly inside this CaptureWindow."""
        from screen_translate.ui.windows.lens_overlay import (
            LensStyle,
            compute_lens_word_hits,
            pil_to_qpixmap,
            render_lens_pixmap,
        )

        self._stop_loading_state()
        if (
            str(self.controller.settings.get("capture_mode", "Floating Window"))
            == "Virtual Overlay"
            and anchor_rect is not None
            and not anchor_rect.isEmpty()
        ):
            self.setGeometry(anchor_rect)
        style = LensStyle.from_settings(self.controller.settings)
        self._lens_source_image = image
        self._lens_blocks = list(blocks)
        self._lens_translated_text = str(translated_text or "")
        self._lens_original_pixmap = pil_to_qpixmap(image)
        self._lens_translated_pixmap = render_lens_pixmap(image, blocks, style=style)
        self._lens_word_hits_translated = compute_lens_word_hits(
            image.width, image.height, blocks, original=False, style=style
        )
        self._lens_word_hits_original = compute_lens_word_hits(
            image.width, image.height, blocks, original=True, style=style
        )
        self._cancel_lens_hold()
        self._lens_selected_indices.clear()
        self._lens_hover_word_rect = None
        self._lens_showing_translated = True
        self._update_controls_visibility()
        self._show_overlay_preserving_focus(activate=activate)
        self._schedule_lens_auto_clear()
        self.update()

    def refresh_lens_style(self) -> None:
        """Re-render the embedded Lens overlay using the latest appearance settings."""
        if self._lens_source_image is None or not self.has_lens_result():
            return
        from screen_translate.ui.windows.lens_overlay import (
            LensStyle,
            compute_lens_word_hits,
            render_lens_pixmap,
        )

        style = LensStyle.from_settings(self.controller.settings)
        self._lens_translated_pixmap = render_lens_pixmap(
            self._lens_source_image, self._lens_blocks, style=style
        )
        self._lens_word_hits_translated = compute_lens_word_hits(
            self._lens_source_image.width,
            self._lens_source_image.height,
            self._lens_blocks,
            original=False,
            style=style,
        )
        self._lens_selected_indices.clear()
        self._lens_hover_word_rect = None
        self.update()

    def _toggle_lens_text_only(self, enabled: bool) -> None:
        self.controller.settings.set("lens_text_only_overlay", bool(enabled))
        self.refresh_lens_style()
        for overlay in getattr(self.controller, "_lens_overlays", []):
            if hasattr(overlay, "refresh_style"):
                overlay.refresh_style()

    def toggle_lens_original(self) -> None:
        """Switch between translated Lens overlay and original captured screenshot."""
        if not self.has_lens_result():
            return
        self._cancel_lens_hold()
        self._lens_selected_indices.clear()
        self._lens_hover_word_rect = None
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
    def _find_lang_index(combo: ComboBox | SuggestionComboBox, code: str) -> int:
        idx = combo.findData(code)
        if idx >= 0:
            return idx
        lowered = code.strip().lower()
        for i in range(combo.count()):
            if str(combo.itemData(i) or "").strip().lower() == lowered:
                return i
        return -1

    def _refresh_ocr_combo(self) -> None:
        """Populate the Capture Window's OCR engine dropdown from ready/selectable OCR engines."""
        ocr_ctrl = getattr(self.controller, "ocr", None)
        active_ocr = (
            self.controller.active_ocr_backend_name()
            if hasattr(self.controller, "active_ocr_backend_name")
            else str(self.controller.settings.get("ocr_backend", "Tesseract"))
        )
        entries: list[tuple[str, str]] = []
        if ocr_ctrl is not None:
            selectable_fn = getattr(ocr_ctrl, "selectable_engines", None)
            raw = selectable_fn() if callable(selectable_fn) else None
            if isinstance(raw, list) and all(
                isinstance(item, tuple) and len(item) == 2 for item in raw
            ):
                entries = raw
            elif hasattr(ocr_ctrl, "ready_engines"):
                entries = [(eng, "") for eng in ocr_ctrl.ready_engines()]

        self.cb_ocr.clear()
        self.cb_ocr.setPlaceholderText("OCR" if entries else "Not ready")
        ocr_ico = load_qta_icon("mdi6.text-recognition")
        for eng, warn in entries:
            label = f"{eng}  \u26a0 ({warn})" if warn else eng
            self.cb_ocr.addItem(label, icon=ocr_ico, userData=eng)
        idx = self.cb_ocr.findData(active_ocr)
        if idx < 0 and self.cb_ocr.count() > 0:
            idx = 0
        if idx >= 0:
            self.cb_ocr.setCurrentIndex(idx)
        busy = bool(getattr(ocr_ctrl, "busy", False)) if ocr_ctrl is not None else False
        self.cb_ocr.setEnabled(bool(entries) and not busy)
        self._btn_ocr_picker.setEnabled(bool(entries) and not busy)
        cur_ocr_label = self.cb_ocr.currentText() or active_ocr or "Not ready"
        self._btn_ocr_picker.setToolTip(f"OCR engine: {cur_ocr_label}")

    def _show_ocr_picker_menu(self) -> None:
        if self.cb_ocr.count() == 0:
            return
        menu = RoundMenu(parent=self._controls_bar)
        menu.setMaxVisibleItems(10)
        current_idx = self.cb_ocr.currentIndex()
        for i in range(self.cb_ocr.count()):
            text = self.cb_ocr.itemText(i)
            act = Action(
                (
                    load_qta_icon("mdi6.check")
                    if i == current_idx
                    else load_qta_icon("mdi6.text-recognition")
                ),
                text,
                menu,
            )
            act.triggered.connect(
                lambda _c=False, idx=i: self.cb_ocr.setCurrentIndex(idx)
            )
            menu.addAction(act)
        self._menu_open = True
        menu.closedSignal.connect(self._on_picker_menu_closed)
        pos = self._btn_ocr_picker.mapToGlobal(QPoint(0, self._btn_ocr_picker.height()))
        menu.exec(pos)

    def _show_engine_picker_menu(self) -> None:
        if self.cb_engine.count() == 0:
            return
        menu = RoundMenu(parent=self._controls_bar)
        menu.setMaxVisibleItems(10)
        current_idx = self.cb_engine.currentIndex()
        for i in range(self.cb_engine.count()):
            text = self.cb_engine.itemText(i)
            act = Action(
                (
                    load_qta_icon("mdi6.check")
                    if i == current_idx
                    else load_qta_icon("mdi6.translate")
                ),
                text,
                menu,
            )
            act.triggered.connect(
                lambda _c=False, idx=i: self.cb_engine.setCurrentIndex(idx)
            )
            menu.addAction(act)
        self._menu_open = True
        menu.closedSignal.connect(self._on_picker_menu_closed)
        pos = self._btn_engine_picker.mapToGlobal(
            QPoint(0, self._btn_engine_picker.height())
        )
        menu.exec(pos)

    def _on_picker_menu_closed(self) -> None:
        self._menu_open = False
        self._hover_leave_timer.start()

    def _on_ocr_engine_changed(self, _index: int) -> None:
        if self._syncing_combos:
            return
        engine = str(self.cb_ocr.currentData() or "").strip()
        self._btn_ocr_picker.setToolTip(
            f"OCR engine: {self.cb_ocr.currentText() or engine}"
        )
        if engine and hasattr(self.controller, "set_active_ocr_backend"):
            self.controller.set_active_ocr_backend(engine)
        self._last_engine_lang_sig = self._engine_language_signature()

    def _engine_language_signature(self) -> tuple[object, ...]:
        """Return a cheap value signature for OCR, translation engine, and language state."""
        s = self.controller.settings
        ocr_name = (
            self.controller.active_ocr_backend_name()
            if hasattr(self.controller, "active_ocr_backend_name")
            else str(s.get("ocr_backend", "Tesseract"))
        )
        return (
            str(ocr_name),
            str(self.controller.active_backend_name()),
            str(s.get("last_translation_engine", "translators-google")),
            bool(s.get("show_language_flags", True)),
            bool(s.get("show_source_language_codes", True)),
            str(s.get("sourceLang", "auto")),
            str(s.get("targetLang", "en")),
        )

    @pyqtSlot()
    def _on_ocr_changed(self) -> None:
        if not self.isVisible():
            self._engines_dirty = True
            return
        self._engines_dirty = False
        self._refresh_engine_and_languages()

    def _sync_engine_and_languages_if_needed(self) -> None:
        """Sync engine/language combos only when underlying controller state has changed."""
        if self._engines_dirty:
            self._engines_dirty = False
            self._refresh_engine_and_languages()
            return
        sig = self._engine_language_signature()
        prev = self._last_engine_lang_sig
        if sig == prev:
            return
        if prev is not None and sig[:5] == prev[:5]:
            # Only sourceLang/targetLang changed: update combo selection in-place without rebuilding items.
            src_code = str(sig[5])
            tgt_code = str(sig[6])
            self._syncing_combos = True
            try:
                src_idx = self._find_lang_index(self.cb_source, src_code)
                if src_idx >= 0:
                    self.cb_source.setCurrentIndex(src_idx)
                tgt_idx = self._find_lang_index(self.cb_target, tgt_code)
                if tgt_idx >= 0:
                    self.cb_target.setCurrentIndex(tgt_idx)
                engine_name = str(
                    self.cb_engine.currentData() or self.controller.active_backend_name()
                )
                self._update_source_language_tooltip(engine_name)
            finally:
                self._syncing_combos = False
            self._last_engine_lang_sig = sig
            return
        self._refresh_engine_and_languages()

    def _refresh_engine_and_languages(self) -> None:
        """Populate the Capture Window's OCR, translation engine, and language combos from controller state."""
        self._syncing_combos = True
        try:
            self._refresh_ocr_combo()
            active_engine = self.controller.active_backend_name()
            no_translation = active_engine == "None"
            display_engine = (
                str(
                    self.controller.settings.get(
                        "last_translation_engine", "translators-google"
                    )
                )
                if no_translation
                else active_engine
            )
            backend_names = [
                name
                for name in self.controller.available_backend_names()
                if name != "None"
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
            self._btn_engine_picker.setToolTip(
                f"Translation engine: {self.cb_engine.currentText() or _friendly_engine_name(display_engine)}"
            )

            self._populate_languages_for_current_engine()
            self._apply_translation_mode_state(no_translation)
            self._last_engine_lang_sig = self._engine_language_signature()
            self._engines_dirty = False
        finally:
            self._syncing_combos = False

    def _refresh_ocr_only_button_icon(self, no_translation: bool) -> None:
        icon_name = self._toolbar_icon_name("ocr_only", "mdi6.translate-off")
        self.chk_no_translation.setIcon(
            load_primary_qta_icon(icon_name)
            if no_translation
            else load_qta_icon(icon_name)
        )
        base_label = self._toolbar_label("ocr_only", "OCR Only (No Translation)")
        self.chk_no_translation.setToolTip(
            f"{base_label}: ON (click to re-enable translation)"
            if no_translation
            else f"{base_label}: OFF (click to skip translation)"
        )
        if hasattr(self, "_btn_capture_trigger"):
            self._sync_live_buttons()

    def _apply_translation_mode_state(self, no_translation: bool) -> None:
        """Disable target language, swap, and engine selection when in OCR-only mode."""
        self.cb_engine.setEnabled(not no_translation)
        self._btn_engine_picker.setEnabled(not no_translation)
        self.cb_target.setEnabled(not no_translation)
        self._btn_swap.setEnabled(not no_translation)
        self._refresh_ocr_only_button_icon(no_translation)

    def _on_no_translation_toggled(self, checked: bool) -> None:
        if self._syncing_combos:
            return
        if hasattr(self.controller, "set_translation_disabled"):
            if checked:
                self.controller.set_translation_disabled(True)
            else:
                selected = str(self.cb_engine.currentData() or "").strip()
                if (
                    selected
                    and selected != "None"
                    and hasattr(self.controller, "set_active_backend")
                ):
                    self.controller.set_active_backend(selected)
                else:
                    self.controller.set_translation_disabled(False)
        elif hasattr(self.controller, "set_active_backend"):
            if checked:
                self.controller.set_active_backend("None")
            else:
                selected = str(
                    self.cb_engine.currentData() or "translators-google"
                ).strip()
                self.controller.set_active_backend(selected or "translators-google")
        self._apply_translation_mode_state(bool(checked))
        self._last_engine_lang_sig = self._engine_language_signature()
        self._sync_main_window_state()

    def _format_language_label(
        self,
        code: str,
        *,
        backend: Any,
        backend_name: str,
        mark_ocr_compat: bool = False,
    ) -> str:
        from screen_translate.ui.pages.main_window import format_language_label

        incompatible = False
        if mark_ocr_compat and hasattr(
            self.controller, "resolve_ocr_language_for_backend"
        ):
            try:
                incompatible = (
                    self.controller.resolve_ocr_language_for_backend(backend_name, code)
                    is None
                )
            except Exception:
                incompatible = False
        return format_language_label(
            code,
            backend=backend,
            prefix_code=bool(
                self.controller.settings.get("show_source_language_codes", True)
            ),
            incompatible=incompatible,
        )

    def _update_source_language_tooltip(self, backend_name: str) -> None:
        code = str(self.cb_source.currentData() or "").strip()
        if (
            code
            and hasattr(self.controller, "resolve_ocr_language_for_backend")
            and self.controller.resolve_ocr_language_for_backend(backend_name, code)
            is None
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

    @pyqtSlot()
    def _on_translation_backends_reloaded(self) -> None:
        if not self.isVisible():
            self._engines_dirty = True
            return
        self._engines_dirty = False
        self._refresh_engine_and_languages()

    def _populate_languages_for_current_engine(self) -> None:
        engine_name = str(
            self.cb_engine.currentData() or self.controller.active_backend_name()
        )
        backends = getattr(self.controller, "_backends", {})
        backend = backends.get(engine_name) if isinstance(backends, dict) else None
        src_code = str(self.controller.settings.get("sourceLang", "auto"))
        tgt_code = str(self.controller.settings.get("targetLang", "en"))

        fallback_langs = ["auto", "en", "es", "fr", "de", "ja", "ko", "zh-CN", "id"]
        has_cached_fn = getattr(backend, "has_cached_languages", None)
        if backend is not None and callable(has_cached_fn) and not has_cached_fn():
            self._apply_language_lists(
                fallback_langs,
                [c for c in fallback_langs if c != "auto"],
                engine_name=engine_name,
                backend=backend,
                src_code=src_code,
                tgt_code=tgt_code,
            )
            self._lang_request_id += 1
            req_id = self._lang_request_id
            from screen_translate.ui.pages.main_window import _LanguageLoadWorker

            worker = _LanguageLoadWorker(req_id, backend, src_code or "auto")
            worker.signals.finished.connect(self._on_async_languages_loaded)
            pool = QThreadPool.globalInstance()
            if pool is not None:
                pool.start(worker)
            return

        langs: list[str] = []
        if backend is not None and hasattr(backend, "available_languages"):
            try:
                langs = list(backend.available_languages())
            except Exception:
                langs = []
        if not langs:
            langs = fallback_langs

        if backend is not None and hasattr(backend, "available_target_languages"):
            try:
                targets = list(backend.available_target_languages(src_code or "auto"))
            except Exception:
                targets = [code for code in langs if code.lower() != "auto"] or list(
                    langs
                )
        else:
            targets = [code for code in langs if code.lower() != "auto"] or list(langs)

        self._apply_language_lists(
            langs,
            targets,
            engine_name=engine_name,
            backend=backend,
            src_code=src_code,
            tgt_code=tgt_code,
        )

    @pyqtSlot(int, object, object, bool)
    def _on_async_languages_loaded(
        self, request_id: int, langs_obj: object, targets_obj: object, _target_only: bool
    ) -> None:
        if request_id != self._lang_request_id:
            return
        langs = list(langs_obj) if isinstance(langs_obj, list) else []
        targets = list(targets_obj) if isinstance(targets_obj, list) else []
        if not langs:
            return
        engine_name = str(
            self.cb_engine.currentData() or self.controller.active_backend_name()
        )
        backends = getattr(self.controller, "_backends", {})
        backend = backends.get(engine_name) if isinstance(backends, dict) else None
        src_code = str(self.controller.settings.get("sourceLang", "auto"))
        tgt_code = str(self.controller.settings.get("targetLang", "en"))
        self._apply_language_lists(
            langs,
            targets or [c for c in langs if c.lower() != "auto"] or list(langs),
            engine_name=engine_name,
            backend=backend,
            src_code=src_code,
            tgt_code=tgt_code,
        )

    def _apply_language_lists(
        self,
        langs: list[str],
        targets: list[str],
        *,
        engine_name: str,
        backend: object,
        src_code: str,
        tgt_code: str,
    ) -> None:
        from screen_translate.ui.pages.main_window import sort_language_codes

        show_flags = bool(self.controller.settings.get("show_language_flags", True))

        self.cb_source.clear()
        for code in sort_language_codes(langs, backend=backend, keep_auto_first=True):
            label = self._format_language_label(
                code, backend=backend, backend_name=engine_name, mark_ocr_compat=True
            )
            self.cb_source.addItem(
                label,
                icon=language_flag_icon(code) if show_flags else None,
                userData=code,
            )
        self.cb_source.refresh_completer()
        src_idx = self._find_lang_index(self.cb_source, src_code)
        if src_idx < 0 and self.cb_source.count() > 0:
            src_idx = 0
        if src_idx >= 0:
            self.cb_source.setCurrentIndex(src_idx)
        self._update_source_language_tooltip(engine_name)

        self.cb_target.clear()
        for code in sort_language_codes(targets, backend=backend, keep_auto_first=False):
            label = self._format_language_label(
                code, backend=backend, backend_name=engine_name, mark_ocr_compat=False
            )
            self.cb_target.addItem(
                label,
                icon=language_flag_icon(code) if show_flags else None,
                userData=code,
            )
        self.cb_target.refresh_completer()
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
            engine_name = str(
                self.cb_engine.currentData() or self.controller.active_backend_name()
            )
            self._update_source_language_tooltip(engine_name)
            self._last_engine_lang_sig = self._engine_language_signature()
            self._sync_main_window_state()

    def _on_target_lang_changed(self, _index: int) -> None:
        if self._syncing_combos:
            return
        code = str(self.cb_target.currentData() or "").strip()
        if code:
            self.controller.settings.set("targetLang", code)
            self._last_engine_lang_sig = self._engine_language_signature()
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
        self._last_engine_lang_sig = self._engine_language_signature()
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
                self.controller.settings.set(
                    "sourceLang", str(self.cb_source.currentData() or tgt)
                )
            if src and src.lower() != "auto":
                new_tgt_idx = self._find_lang_index(self.cb_target, src)
                if new_tgt_idx >= 0:
                    self.cb_target.setCurrentIndex(new_tgt_idx)
                    self.controller.settings.set(
                        "targetLang", str(self.cb_target.currentData() or src)
                    )
        finally:
            self._syncing_combos = False
        self._last_engine_lang_sig = self._engine_language_signature()
        self._sync_main_window_state()

    def clear_lens_result(self) -> None:
        """Clear the embedded Lens overlay and return to transparent capture mode."""
        self._lens_auto_clear_timer.stop()
        self._cancel_lens_hold()
        self._stop_loading_state()
        self._lens_translated_pixmap = None
        self._lens_original_pixmap = None
        self._lens_source_image = None
        self._lens_blocks = []
        self._lens_translated_text = ""
        self._lens_showing_translated = True
        self._lens_word_hits_translated = []
        self._lens_word_hits_original = []
        self._lens_selected_indices.clear()
        self._lens_hover_word_rect = None
        self._update_controls_visibility()
        self.update()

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

    def sync_dictionary_hover_mode(self, enabled: bool) -> None:
        flag = bool(enabled)
        if hasattr(self, "_btn_dict_mode"):
            self._btn_dict_mode.blockSignals(True)
            self._btn_dict_mode.setChecked(flag)
            self._btn_dict_mode.blockSignals(False)
            self._refresh_dict_button_icon(flag)
        if not flag:
            self._cancel_lens_hold()
            if self._lens_hover_word_rect is not None:
                self._lens_hover_word_rect = None
                self.update()

    def _refresh_dict_button_icon(self, enabled: bool) -> None:
        icon_name = self._toolbar_icon_name("dict_mode", "mdi6.book-open-page-variant-outline")
        self._btn_dict_mode.setIcon(
            load_primary_qta_icon(icon_name) if enabled else load_qta_icon(icon_name)
        )

    def _refresh_click_through_button_icon(self, enabled: bool) -> None:
        icon_name = self._toolbar_icon_name("click_through", "mdi6.cursor-default-click-outline")
        self._btn_click_through.setIcon(
            load_primary_qta_icon(icon_name) if enabled else load_qta_icon(icon_name)
        )
        self._btn_click_through.setToolTip(
            "Click-through: ON (clicks pass through the capture frame; toolbar stays clickable)"
            if enabled
            else "Click-through: OFF (click to pass mouse clicks through the capture frame)"
        )

    def _refresh_lock_button_icon(self, locked: bool) -> None:
        custom = self._toolbar_icon_name("lock", "")
        default_icon = "mdi6.lock-outline" if locked else "mdi6.lock-open-variant-outline"
        icon_name = (
            custom
            if custom and custom not in {"mdi6.lock-outline", "mdi6.lock-open-variant-outline"}
            else default_icon
        )
        self._btn_lock.setIcon(
            load_primary_qta_icon(icon_name) if locked else load_qta_icon(icon_name)
        )
        self._btn_lock.setToolTip(
            "Position & size LOCKED (click to unlock moving/resizing)"
            if locked
            else "Lock position & size (prevent accidental moving or resizing)"
        )

    def _active_lens_word_hits(self) -> list[Any]:
        if not self.has_lens_result():
            return []
        return (
            self._lens_word_hits_translated
            if self._lens_showing_translated
            else self._lens_word_hits_original
        )

    def _hit_lens_word_index_at(self, local_pos: QPoint) -> tuple[int, Any] | None:
        if not self.has_lens_result():
            return None
        w = max(1, self.width())
        h = max(1, self.height())
        nx = local_pos.x() / w
        ny = local_pos.y() / h
        for idx, item in enumerate(self._active_lens_word_hits()):
            if item.norm_rect.contains(nx, ny):
                return idx, item
        return None

    def _hit_lens_word_at(self, local_pos: QPoint) -> Any:
        found = self._hit_lens_word_index_at(local_pos)
        return found[1] if found is not None else None

    def _lens_hit_pixel_rect(self, hit: Any) -> QRectF:
        w = max(1, self.width())
        h = max(1, self.height())
        return QRectF(
            hit.norm_rect.x() * w,
            hit.norm_rect.y() * h,
            hit.norm_rect.width() * w,
            hit.norm_rect.height() * h,
        )

    def _selected_lens_indices_sorted(self) -> list[int]:
        hits = self._active_lens_word_hits()
        return sorted(i for i in self._lens_selected_indices if 0 <= i < len(hits))

    def _selected_lens_words_phrase(self) -> str:
        hits = self._active_lens_word_hits()
        return join_selected_words([hits[i].word for i in self._selected_lens_indices_sorted()])

    def _selected_lens_word_rects(self) -> list[QRectF]:
        hits = self._active_lens_word_hits()
        return [self._lens_hit_pixel_rect(hits[i]) for i in self._selected_lens_indices_sorted()]

    def _clear_lens_word_selection(self) -> None:
        if self._lens_selected_indices:
            self._lens_selected_indices.clear()
            self.update()

    def _lookup_lens_word(self, word: str, global_pos: QPoint) -> None:
        lang = (
            str(self.controller.settings.get("targetLang", "en"))
            if self._lens_showing_translated
            else str(self.controller.settings.get("sourceLang", "auto"))
        )
        needle = word.strip().casefold()
        candidates = (
            [b.translated_text for b in self._lens_blocks]
            if self._lens_showing_translated
            else [b.block.text for b in self._lens_blocks]
        )
        sentence = next(
            (txt for txt in candidates if txt.strip() and (not needle or needle in txt.casefold())),
            "",
        ) or "\n".join(txt.strip() for txt in candidates if txt.strip())
        if hasattr(self.controller, "lookup_dictionary_word"):
            self.controller.lookup_dictionary_word(
                word,
                language=lang,
                anchor_pos=global_pos,
                sentence=sentence,
                image=self._lens_source_image,
            )

    def _toolbar_icon_name(self, action: str, default: str) -> str:
        cfg = self._toolbar_builtin_cfg.get(action)
        if cfg is not None:
            icon = str(cfg.get("icon", "") or "").strip()
            if icon:
                return icon
        return default

    def _toolbar_label(self, action: str, default: str) -> str:
        cfg = self._toolbar_builtin_cfg.get(action)
        if cfg is not None:
            label = str(cfg.get("label", "") or "").strip()
            if label:
                return label
        return default

    def _toolbar_show_text(self, action: str, default: bool = True) -> bool:
        cfg = self._toolbar_builtin_cfg.get(action)
        if cfg is not None:
            return bool(cfg.get("show_text", default))
        return default

    def _toolbar_expand(self, action: str, default: bool = False) -> bool:
        cfg = self._toolbar_builtin_cfg.get(action)
        if cfg is not None:
            return bool(cfg.get("expand", default))
        return default

    def _toolbar_task_settings(self, action: str) -> dict[str, Any] | None:
        cfg = self._toolbar_builtin_cfg.get(action)
        if cfg is not None:
            ts = cfg.get("task_settings")
            if isinstance(ts, dict) and ts:
                return ts
        return None

    @staticmethod
    def _has_custom_toolbar_colors(cfg: dict[str, Any] | None) -> bool:
        if not isinstance(cfg, dict):
            return False
        return any(
            str(cfg.get(k, "auto") or "auto") != "auto"
            for k in ("button_color", "icon_color", "text_color")
        )

    def _apply_toolbar_widget_style(
        self,
        widget: QWidget,
        cfg: dict[str, Any] | None,
        icon_name: str,
        *,
        is_checked: bool = False,
        selector: str = "PushButton, TogglePushButton, ToolButton, ToggleToolButton, TransparentToolButton",
        preserve_qss_when_auto: bool = False,
    ) -> None:
        if cfg is None or not action_supports_colors(str(cfg.get("action", ""))):
            if not preserve_qss_when_auto:
                setCustomStyleSheet(widget, "", "")
            return
        if not self._has_custom_toolbar_colors(cfg):
            if not preserve_qss_when_auto:
                setCustomStyleSheet(widget, "", "")
            return
        dark = isDarkTheme()
        accent = themeColor().name()
        bg_hex, icon_hex, text_hex = resolve_snip_item_colors(
            cfg,
            is_dark=dark,
            is_primary=is_checked,
            accent_hex=accent,
        )
        if icon_name and hasattr(widget, "setIcon"):
            widget.setIcon(load_colored_qta_icon(icon_name, icon_hex))  # type: ignore[attr-defined]
        sep_color = "rgba(72, 74, 82, 180)" if dark else "rgba(208, 212, 220, 210)"
        bg_rule = f"background-color: {bg_hex}; " if bg_hex else ""
        fg_rule = f"color: {text_hex}; " if text_hex else ""
        qss = (
            f"{selector} {{ "
            f"{bg_rule}{fg_rule}"
            f"border: 1px solid {sep_color}; border-radius: 6px; padding: 2px 8px; }}"
        )
        setCustomStyleSheet(widget, qss, qss)

    def _clear_controls_outer(self) -> None:
        dynamic_set = set(self._dynamic_toolbar_widgets)
        while self._controls_outer.count():
            item = self._controls_outer.takeAt(0)
            if item is None:
                continue
            sub_layout = item.layout()
            if sub_layout is not None:
                while sub_layout.count():
                    sub_item = sub_layout.takeAt(0)
                    if sub_item is None:
                        continue
                    w = sub_item.widget()
                    if w is not None:
                        w.hide()
                        if w in dynamic_set:
                            w.deleteLater()
                        elif w in {self.cb_source, self.cb_target}:
                            w.setParent(self._controls_bar)
                sub_layout.deleteLater()
                continue
            w = item.widget()
            if w is not None:
                w.hide()
                if w in dynamic_set:
                    w.deleteLater()
        self._dynamic_toolbar_widgets.clear()
        self._toolbar_text_clones.clear()

    def _trigger_custom_toolbar_action(
        self,
        action: str,
        task_settings: dict[str, Any] | None = None,
    ) -> None:
        tctx = task_settings if isinstance(task_settings, dict) and task_settings else None
        if action == "capture_translate":
            self.trigger_capture(lens=False, after_action="translate", task_context=tctx)
        elif action == "capture_lens":
            self.trigger_capture(lens=True, after_action="lens", task_context=tctx)
        elif action == "capture_ocr_only":
            self.trigger_capture(lens=False, after_action="ocr_only", task_context=tctx)
        elif action == "snip":
            self.controller.start_snip_capture(task_context=tctx)
        elif action == "switch_preset":
            self.show_presets_menu(at_cursor=False)
        elif action == "cycle_preset":
            self.cycle_next_preset()
        elif action == "open_settings":
            self._open_manage_presets()
        else:
            self.controller.execute_task_binding(
                {"action": action, "enabled": True, "task_settings": tctx or {}}
            )

    def _make_builtin_text_clone(
        self,
        action: str,
        canonical_btn: PushButton | ToolButton | ToggleToolButton | TransparentToolButton,
        item: dict[str, Any],
        *,
        is_toggle: bool = False,
        default_icon: str = "mdi6.play-outline",
        default_label: str = "",
    ) -> QWidget:
        label = str(item.get("label", "") or default_label or action).strip()
        icon_name = str(item.get("icon", "") or default_icon).strip()
        checked = bool(canonical_btn.isChecked()) if is_toggle else False
        if is_toggle:
            clone: PushButton | TogglePushButton = TogglePushButton(label, self._controls_bar)
            clone.setChecked(checked)
            clone.setIcon(load_primary_qta_icon(icon_name) if checked else load_qta_icon(icon_name))
            clone.toggled.connect(canonical_btn.setChecked)

            def _sync_from_canonical(val: bool, c: TogglePushButton = clone, ico: str = icon_name, cfg: dict[str, Any] = item) -> None:
                c.blockSignals(True)
                c.setChecked(val)
                if self._has_custom_toolbar_colors(cfg):
                    self._apply_toolbar_widget_style(c, cfg, ico, is_checked=val)
                else:
                    c.setIcon(load_primary_qta_icon(ico) if val else load_qta_icon(ico))
                c.blockSignals(False)

            canonical_btn.toggled.connect(_sync_from_canonical)
        else:
            clone = PushButton(label, self._controls_bar)
            clone.setIcon(load_qta_icon(icon_name))
            clone.clicked.connect(canonical_btn.click)

        clone.setFixedHeight(28)
        clone.setIconSize(QSize(14, 14))
        clone.setToolTip(canonical_btn.toolTip() or label)
        clone.setEnabled(canonical_btn.isEnabled())
        clone.setProperty("toolbarItem", item)
        self._apply_toolbar_widget_style(clone, item, icon_name, is_checked=checked)
        self._dynamic_toolbar_widgets.append(clone)
        self._toolbar_text_clones[action] = clone
        return clone

    def reload_toolbar_layout(self) -> None:
        """Rebuild the Capture Window toolbar rows cleanly from persisted toolbar settings."""
        if not hasattr(self, "_controls_outer"):
            return
        self._clear_controls_outer()
        self._visible_toolbar_builtins.clear()
        self._toolbar_builtin_cfg.clear()
        self._toolbar_has_flex = False

        items = load_capture_toolbar_items(self.controller.settings)
        rows: dict[int, list[dict[str, Any]]] = {r: [] for r in range(1, CAPTURE_TOOLBAR_MAX_ROWS + 1)}
        for item in items:
            if bool(item.get("enabled", True)):
                row_num = int(item.get("row", 1))
                rows.setdefault(row_num, []).append(item)

        non_empty_rows = [r for r in range(1, CAPTURE_TOOLBAR_MAX_ROWS + 1) if rows[r]]
        if not non_empty_rows:
            return

        placed_builtins: set[str] = set()
        for idx_row, row_num in enumerate(non_empty_rows):
            if idx_row > 0:
                hsep = QFrame(self._controls_bar)
                hsep.setObjectName("CaptureHSep")
                hsep.setFixedHeight(1)
                self._dynamic_toolbar_widgets.append(hsep)
                self._controls_outer.addWidget(hsep)

            row_layout = QHBoxLayout()
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(5)
            row_has_flex = False

            for item in rows[row_num]:
                action = str(item.get("action", "")).strip()
                if not action:
                    continue
                if action == "spacer":
                    row_has_flex = True
                    self._toolbar_has_flex = True
                    row_layout.addStretch(1)
                    continue
                if action == "separator":
                    vsep = QFrame(self._controls_bar)
                    vsep.setObjectName("CaptureVSep")
                    vsep.setFixedSize(1, 18 if row_num == 1 else 16)
                    self._dynamic_toolbar_widgets.append(vsep)
                    row_layout.addWidget(vsep)
                    continue

                if action in placed_builtins:
                    continue

                expand = bool(item.get("expand", False))
                stretch = 1 if expand else 0
                if expand:
                    row_has_flex = True
                    self._toolbar_has_flex = True

                show_text = bool(item.get("show_text", False))

                if action == "drag":
                    placed_builtins.add(action)
                    self._visible_toolbar_builtins.add(action)
                    self._toolbar_builtin_cfg[action] = item
                    self._btn_drag.setToolTip(self._toolbar_label("drag", "Drag to move the capture window"))
                    if show_text:
                        clone = self._make_builtin_text_clone(
                            action,
                            self._btn_drag,
                            item,
                            default_icon="mdi6.drag",
                            default_label="Drag",
                        )
                        clone.setCursor(Qt.CursorShape.OpenHandCursor)
                        clone.mousePressEvent = self._drag_press  # type: ignore[method-assign]
                        clone.mouseMoveEvent = self._drag_move  # type: ignore[method-assign]
                        clone.mouseReleaseEvent = self._drag_release  # type: ignore[method-assign]
                        row_layout.addWidget(clone, stretch)
                    else:
                        row_layout.addWidget(self._btn_drag, stretch)
                elif action == "mode_switch":
                    placed_builtins.add(action)
                    self._visible_toolbar_builtins.add(action)
                    self._toolbar_builtin_cfg[action] = item
                    row_layout.addWidget(self._mode_switch, stretch)
                    row_layout.addWidget(self._btn_mode_lens_icon, stretch)
                    row_layout.addWidget(self._btn_mode_capture_icon, stretch)
                elif action == "capture_trigger":
                    placed_builtins.add(action)
                    self._visible_toolbar_builtins.add(action)
                    self._toolbar_builtin_cfg[action] = item
                    row_layout.addWidget(self._btn_capture_trigger, stretch)
                    row_layout.addWidget(self._btn_capture_trigger_icon, stretch)
                elif action == "set_region":
                    placed_builtins.add(action)
                    self._visible_toolbar_builtins.add(action)
                    self._toolbar_builtin_cfg[action] = item
                    self._btn_set_region.setText(self._toolbar_label("set_region", "Region"))
                    row_layout.addWidget(self._btn_set_region, stretch)
                    row_layout.addWidget(self._btn_set_region_icon, stretch)
                elif action == "lens_toggle":
                    placed_builtins.add(action)
                    self._visible_toolbar_builtins.add(action)
                    self._toolbar_builtin_cfg[action] = item
                    if show_text:
                        clone = self._make_builtin_text_clone(
                            action,
                            self._btn_lens_toggle,
                            item,
                            is_toggle=True,
                            default_icon="mdi6.toggle-switch-outline",
                            default_label="Switch View",
                        )
                        row_layout.addWidget(clone, stretch)
                    else:
                        row_layout.addWidget(self._btn_lens_toggle, stretch)
                elif action == "lens_clear":
                    placed_builtins.add(action)
                    self._visible_toolbar_builtins.add(action)
                    self._toolbar_builtin_cfg[action] = item
                    self._btn_lens_clear.setToolTip(
                        self._toolbar_label(
                            "lens_clear", "Clear Lens overlay and return to transparent capture box (Esc)"
                        )
                    )
                    if show_text:
                        clone = self._make_builtin_text_clone(
                            action,
                            self._btn_lens_clear,
                            item,
                            default_icon="mdi6.eraser",
                            default_label="Clear Lens",
                        )
                        row_layout.addWidget(clone, stretch)
                    else:
                        row_layout.addWidget(self._btn_lens_clear, stretch)
                elif action == "live":
                    placed_builtins.add(action)
                    self._visible_toolbar_builtins.add(action)
                    self._toolbar_builtin_cfg[action] = item
                    if show_text:
                        clone = self._make_builtin_text_clone(
                            action,
                            self._btn_live,
                            item,
                            is_toggle=True,
                            default_icon="mdi6.radar",
                            default_label="Live",
                        )
                        row_layout.addWidget(clone, stretch)
                    else:
                        row_layout.addWidget(self._btn_live, stretch)
                elif action == "presets":
                    placed_builtins.add(action)
                    self._visible_toolbar_builtins.add(action)
                    self._toolbar_builtin_cfg[action] = item
                    if show_text:
                        clone = self._make_builtin_text_clone(
                            action,
                            self._btn_presets,
                            item,
                            default_icon="mdi6.bookmark-multiple-outline",
                            default_label="Presets",
                        )
                        row_layout.addWidget(clone, stretch)
                    else:
                        row_layout.addWidget(self._btn_presets, stretch)
                elif action == "dict_mode":
                    placed_builtins.add(action)
                    self._visible_toolbar_builtins.add(action)
                    self._toolbar_builtin_cfg[action] = item
                    self._btn_dict_mode.setToolTip(
                        self._toolbar_label(
                            "dict_mode", "Dictionary hover mode (click words in Lens overlay for definitions)"
                        )
                    )
                    if show_text:
                        clone = self._make_builtin_text_clone(
                            action,
                            self._btn_dict_mode,
                            item,
                            is_toggle=True,
                            default_icon="mdi6.book-open-variant",
                            default_label="Dictionary",
                        )
                        row_layout.addWidget(clone, stretch)
                    else:
                        row_layout.addWidget(self._btn_dict_mode, stretch)
                elif action == "click_through":
                    placed_builtins.add(action)
                    self._visible_toolbar_builtins.add(action)
                    self._toolbar_builtin_cfg[action] = item
                    if show_text:
                        clone = self._make_builtin_text_clone(
                            action,
                            self._btn_click_through,
                            item,
                            is_toggle=True,
                            default_icon="mdi6.cursor-default-click-outline",
                            default_label="Click-Through",
                        )
                        row_layout.addWidget(clone, stretch)
                    else:
                        row_layout.addWidget(self._btn_click_through, stretch)
                elif action == "lock":
                    placed_builtins.add(action)
                    self._visible_toolbar_builtins.add(action)
                    self._toolbar_builtin_cfg[action] = item
                    if show_text:
                        clone = self._make_builtin_text_clone(
                            action,
                            self._btn_lock,
                            item,
                            is_toggle=True,
                            default_icon="mdi6.lock-open-variant-outline",
                            default_label="Lock",
                        )
                        row_layout.addWidget(clone, stretch)
                    else:
                        row_layout.addWidget(self._btn_lock, stretch)
                elif action == "open_main":
                    placed_builtins.add(action)
                    self._visible_toolbar_builtins.add(action)
                    self._toolbar_builtin_cfg[action] = item
                    self._btn_open_main.setToolTip(self._toolbar_label("open_main", "Open Main Window"))
                    if show_text:
                        clone = self._make_builtin_text_clone(
                            action,
                            self._btn_open_main,
                            item,
                            default_icon="mdi6.open-in-new",
                            default_label="Main Window",
                        )
                        row_layout.addWidget(clone, stretch)
                    else:
                        row_layout.addWidget(self._btn_open_main, stretch)
                elif action == "copy":
                    placed_builtins.add(action)
                    self._visible_toolbar_builtins.add(action)
                    self._toolbar_builtin_cfg[action] = item
                    self._btn_lens_copy.setToolTip(self._toolbar_label("copy", "Copy translated text"))
                    if show_text:
                        clone = self._make_builtin_text_clone(
                            action,
                            self._btn_lens_copy,
                            item,
                            default_icon="mdi6.content-copy",
                            default_label="Copy",
                        )
                        row_layout.addWidget(clone, stretch)
                    else:
                        row_layout.addWidget(self._btn_lens_copy, stretch)
                elif action == "close":
                    placed_builtins.add(action)
                    self._visible_toolbar_builtins.add(action)
                    self._toolbar_builtin_cfg[action] = item
                    self._btn_close.setToolTip(self._toolbar_label("close", "Hide Capture Window"))
                    if show_text:
                        clone = self._make_builtin_text_clone(
                            action,
                            self._btn_close,
                            item,
                            default_icon="mdi6.close",
                            default_label="Hide",
                        )
                        row_layout.addWidget(clone, stretch)
                    else:
                        row_layout.addWidget(self._btn_close, stretch)
                elif action in {"lang_source", "lang_target"}:
                    placed_builtins.add(action)
                    self._visible_toolbar_builtins.add(action)
                    self._toolbar_builtin_cfg[action] = item
                    cb = self.cb_source if action == "lang_source" else self.cb_target
                    if expand:
                        cb.setMaximumWidth(16777215)
                        cb.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
                    else:
                        cb.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
                    if show_text:
                        lbl_text = self._toolbar_label(
                            action, "Source" if action == "lang_source" else "Target"
                        )
                        wrap = QWidget(self._controls_bar)
                        wl = QHBoxLayout(wrap)
                        wl.setContentsMargins(0, 0, 0, 0)
                        wl.setSpacing(4)
                        lbl_w = QLabel(lbl_text, wrap)
                        lbl_fg = "#d4d4d8" if isDarkTheme() else "#3f3f46"
                        lbl_w.setStyleSheet(f"color: {lbl_fg}; font-size: 11px; font-weight: 600;")
                        wl.addWidget(lbl_w)
                        wl.addWidget(cb, stretch)
                        self._dynamic_toolbar_widgets.append(wrap)
                        self._toolbar_text_clones[action] = wrap
                        row_layout.addWidget(wrap, stretch)
                    else:
                        row_layout.addWidget(cb, stretch)
                elif action == "lang_swap":
                    placed_builtins.add(action)
                    self._visible_toolbar_builtins.add(action)
                    self._toolbar_builtin_cfg[action] = item
                    self._btn_swap.setToolTip(self._toolbar_label("lang_swap", "Swap source and target languages"))
                    if show_text:
                        clone = self._make_builtin_text_clone(
                            action,
                            self._btn_swap,
                            item,
                            default_icon="mdi6.swap-horizontal",
                            default_label="Swap",
                        )
                        row_layout.addWidget(clone, stretch)
                    else:
                        row_layout.addWidget(self._btn_swap, stretch)
                elif action == "ocr_picker":
                    placed_builtins.add(action)
                    self._visible_toolbar_builtins.add(action)
                    self._toolbar_builtin_cfg[action] = item
                    if show_text:
                        clone = self._make_builtin_text_clone(
                            action,
                            self._btn_ocr_picker,
                            item,
                            default_icon="mdi6.text-recognition",
                            default_label="OCR",
                        )
                        row_layout.addWidget(clone, stretch)
                    else:
                        row_layout.addWidget(self._btn_ocr_picker, stretch)
                elif action == "engine_picker":
                    placed_builtins.add(action)
                    self._visible_toolbar_builtins.add(action)
                    self._toolbar_builtin_cfg[action] = item
                    if show_text:
                        clone = self._make_builtin_text_clone(
                            action,
                            self._btn_engine_picker,
                            item,
                            default_icon="mdi6.translate",
                            default_label="Engine",
                        )
                        row_layout.addWidget(clone, stretch)
                    else:
                        row_layout.addWidget(self._btn_engine_picker, stretch)
                elif action == "ocr_only":
                    placed_builtins.add(action)
                    self._visible_toolbar_builtins.add(action)
                    self._toolbar_builtin_cfg[action] = item
                    if show_text:
                        clone = self._make_builtin_text_clone(
                            action,
                            self.chk_no_translation,
                            item,
                            is_toggle=True,
                            default_icon="mdi6.translate-off",
                            default_label="OCR Only",
                        )
                        row_layout.addWidget(clone, stretch)
                    else:
                        row_layout.addWidget(self.chk_no_translation, stretch)
                else:
                    label = str(item.get("label", "") or action).strip()
                    icon_name = str(item.get("icon", "") or "mdi6.play-outline").strip()
                    ts_ov = item.get("task_settings") if isinstance(item.get("task_settings"), dict) else None
                    if show_text:
                        extra_btn: PushButton | ToolButton = PushButton(label, self._controls_bar)
                        extra_btn.setFixedHeight(28)
                    else:
                        extra_btn = ToolButton(self._controls_bar)
                        if expand:
                            extra_btn.setFixedHeight(28)
                            extra_btn.setMinimumWidth(28)
                        else:
                            extra_btn.setFixedSize(28, 28)
                        extra_btn.setIconSize(QSize(15, 15))
                    extra_btn.setIcon(load_qta_icon(icon_name))
                    extra_btn.setToolTip(label)
                    extra_btn.setProperty("toolbarItem", item)
                    self._apply_toolbar_widget_style(extra_btn, item, icon_name)
                    extra_btn.clicked.connect(
                        lambda _c=False, act_id=action, ov=ts_ov: self._trigger_custom_toolbar_action(act_id, ov)
                    )
                    self._dynamic_toolbar_widgets.append(extra_btn)
                    row_layout.addWidget(extra_btn, stretch)

            if not row_has_flex:
                row_layout.addStretch(1)
            self._controls_outer.addLayout(row_layout)

        self._toolbar_layout_revision += 1
        self._last_compact_key = None
        self._controls_bar_size_dirty = True
        self._refresh_button_icons()
        self._apply_controls_bar_stylesheet(force=True)
        self._sync_mode_ui()
        self._update_controls_visibility()

    def _refresh_lens_toggle_button(self) -> None:
        if not hasattr(self, "_btn_lens_toggle"):
            return
        showing_trans = self._lens_showing_translated
        custom_icon = self._toolbar_icon_name("lens_toggle", "")
        default_icon = "mdi6.toggle-switch-outline" if showing_trans else "mdi6.toggle-switch-off-outline"
        icon_name = (
            custom_icon
            if custom_icon and custom_icon not in {"mdi6.toggle-switch-outline", "mdi6.toggle-switch-off-outline"}
            else default_icon
        )
        base_label = self._toolbar_label("lens_toggle", "Switch Original / Translation")
        tip = (
            f"{base_label}: Translation overlay ON (click to show original)"
            if showing_trans
            else f"{base_label}: Showing original image (click to show translation)"
        )
        self._btn_lens_toggle.blockSignals(True)
        self._btn_lens_toggle.setChecked(showing_trans)
        self._btn_lens_toggle.setIcon(
            load_primary_qta_icon(icon_name) if showing_trans else load_qta_icon(icon_name)
        )
        self._btn_lens_toggle.setToolTip(tip)
        self._btn_lens_toggle.blockSignals(False)

    def _refresh_button_icons(self) -> None:
        """Keep primary and standard toolbar icons and custom colors high-contrast for the active theme."""
        self._sync_live_buttons()
        self._btn_drag.setIcon(load_qta_icon(self._toolbar_icon_name("drag", "mdi6.drag")))
        reg_ico = load_qta_icon(self._toolbar_icon_name("set_region", "mdi6.selection-drag"))
        self._btn_set_region.setIcon(reg_ico)
        self._btn_set_region_icon.setIcon(reg_ico)
        self._refresh_lens_toggle_button()
        self._btn_lens_clear.setIcon(load_qta_icon(self._toolbar_icon_name("lens_clear", "mdi6.eraser")))
        self._refresh_dict_button_icon(self._btn_dict_mode.isChecked())
        self._refresh_click_through_button_icon(self.is_click_through())
        self._refresh_lock_button_icon(self.is_locked())
        self._refresh_ocr_only_button_icon(self.chk_no_translation.isChecked())
        self._btn_ocr_picker.setIcon(load_qta_icon(self._toolbar_icon_name("ocr_picker", "mdi6.text-recognition")))
        self._btn_engine_picker.setIcon(load_qta_icon(self._toolbar_icon_name("engine_picker", "mdi6.translate")))
        self._btn_open_main.setIcon(load_qta_icon(self._toolbar_icon_name("open_main", "mdi6.open-in-new")))
        self._btn_lens_copy.setIcon(load_qta_icon(self._toolbar_icon_name("copy", "mdi6.content-copy")))
        self._btn_close.setIcon(load_qta_icon(self._toolbar_icon_name("close", "mdi6.close")))
        self._btn_swap.setIcon(load_qta_icon(self._toolbar_icon_name("lang_swap", "mdi6.swap-horizontal")))
        live_icon_name = self._toolbar_icon_name("live", "mdi6.radar")
        if not self._live_monitoring:
            self._btn_live.setIcon(
                load_primary_qta_icon(live_icon_name)
                if self._live_armed
                else load_qta_icon(live_icon_name)
            )
        self._refresh_presets_button()

        builtin_targets: list[tuple[str, QWidget, str, bool]] = [
            ("drag", self._btn_drag, self._toolbar_icon_name("drag", "mdi6.drag"), False),
            ("set_region", self._btn_set_region, self._toolbar_icon_name("set_region", "mdi6.selection-drag"), False),
            ("set_region", self._btn_set_region_icon, self._toolbar_icon_name("set_region", "mdi6.selection-drag"), False),
            ("lens_toggle", self._btn_lens_toggle, self._toolbar_icon_name("lens_toggle", "mdi6.toggle-switch-outline"), self._lens_showing_translated),
            ("lens_clear", self._btn_lens_clear, self._toolbar_icon_name("lens_clear", "mdi6.eraser"), False),
            ("presets", self._btn_presets, self._toolbar_icon_name("presets", "mdi6.bookmark-multiple-outline"), False),
            ("dict_mode", self._btn_dict_mode, self._toolbar_icon_name("dict_mode", "mdi6.book-open-page-variant-outline"), self._btn_dict_mode.isChecked()),
            ("click_through", self._btn_click_through, self._toolbar_icon_name("click_through", "mdi6.cursor-default-click-outline"), self.is_click_through()),
            ("lock", self._btn_lock, self._toolbar_icon_name("lock", "mdi6.lock-open-variant-outline"), self.is_locked()),
            ("open_main", self._btn_open_main, self._toolbar_icon_name("open_main", "mdi6.open-in-new"), False),
            ("copy", self._btn_lens_copy, self._toolbar_icon_name("copy", "mdi6.content-copy"), False),
            ("close", self._btn_close, self._toolbar_icon_name("close", "mdi6.close"), False),
            ("lang_swap", self._btn_swap, self._toolbar_icon_name("lang_swap", "mdi6.swap-horizontal"), False),
            ("ocr_picker", self._btn_ocr_picker, self._toolbar_icon_name("ocr_picker", "mdi6.text-recognition"), False),
            ("engine_picker", self._btn_engine_picker, self._toolbar_icon_name("engine_picker", "mdi6.translate"), False),
            ("ocr_only", self.chk_no_translation, self._toolbar_icon_name("ocr_only", "mdi6.translate-off"), self.chk_no_translation.isChecked()),
        ]
        for action, target_w, ico_name, checked_flag in builtin_targets:
            self._apply_toolbar_widget_style(
                target_w,
                self._toolbar_builtin_cfg.get(action),
                ico_name,
                is_checked=checked_flag,
            )
        if not self._live_monitoring:
            self._apply_toolbar_widget_style(
                self._btn_live,
                self._toolbar_builtin_cfg.get("live"),
                live_icon_name,
                is_checked=self._live_armed,
                preserve_qss_when_auto=True,
            )
        self._apply_toolbar_widget_style(
            self.cb_source,
            self._toolbar_builtin_cfg.get("lang_source"),
            "",
            selector="ComboBox, EditableComboBox",
        )
        self._apply_toolbar_widget_style(
            self.cb_target,
            self._toolbar_builtin_cfg.get("lang_target"),
            "",
            selector="ComboBox, EditableComboBox",
        )
        self._apply_toolbar_widget_style(
            self._mode_switch,
            self._toolbar_builtin_cfg.get("mode_switch"),
            "",
            selector="QFrame#CaptureModeSwitch",
        )
        for widget in self._dynamic_toolbar_widgets:
            meta = widget.property("toolbarItem")
            if isinstance(meta, dict):
                ico_name = str(meta.get("icon", "mdi6.play-outline"))
                if isinstance(widget, (PushButton, ToolButton, TogglePushButton)):
                    checked_flag = widget.isChecked() if isinstance(widget, TogglePushButton) else False
                    if self._has_custom_toolbar_colors(meta):
                        self._apply_toolbar_widget_style(widget, meta, ico_name, is_checked=checked_flag)
                    else:
                        widget.setIcon(load_primary_qta_icon(ico_name) if checked_flag else load_qta_icon(ico_name))
                        setCustomStyleSheet(widget, "", "")

    def _refresh_presets_button(self) -> None:
        """Update toolbar preset icon and tooltip based on active preset state."""
        active = self._find_active_preset()
        if active is not None:
            self._btn_presets.setIcon(load_qta_icon("mdi6.bookmark-check"))
            self._btn_presets.setToolTip(
                f"Capture presets (Active: {active.name})\nSwitch presets, update, or save the current setup."
            )
        else:
            if self._active_preset_id is not None:
                self._active_preset_id = None
            custom_ico = self._toolbar_icon_name("presets", "mdi6.bookmark-multiple-outline")
            self._btn_presets.setIcon(load_qta_icon(custom_ico))
            self._btn_presets.setToolTip(
                "Capture presets\nSave or restore a region, languages, and translation setup."
            )

    def _on_theme_changed(self) -> None:
        self._last_compact_key = None
        self._refresh_button_icons()
        self._apply_controls_bar_stylesheet(force=True)
        self._update_controls_visibility()

    def _update_compact_buttons(self, *, force: bool = False) -> None:
        """Swap between full text+icon buttons and centered icon ToolButtons based on width."""
        compact = self.width() < 520
        compact_key = (
            compact,
            self.has_lens_result(),
            self._lens_showing_translated,
            self._toolbar_layout_revision,
        )
        if not force and self._last_compact_key == compact_key:
            return
        self._last_compact_key = compact_key
        self._controls_bar_size_dirty = True
        vis = self._visible_toolbar_builtins
        clones = self._toolbar_text_clones

        def _sync_std(action: str, widget: QWidget, *, extra_visible: bool = True) -> None:
            on = extra_visible and (action in vis)
            if action in clones:
                widget.hide()
                clones[action].setVisible(on)
            else:
                widget.setVisible(on)
                if not isinstance(widget, SuggestionComboBox):
                    if self._toolbar_expand(action, False):
                        widget.setMinimumWidth(28)
                        widget.setMaximumWidth(16777215)
                    else:
                        sz = 26 if widget is self._btn_swap else 28
                        widget.setFixedSize(sz, sz)

        _sync_std("drag", self._btn_drag)
        _sync_std("live", self._btn_live)
        _sync_std("presets", self._btn_presets)
        _sync_std("dict_mode", self._btn_dict_mode)
        _sync_std("click_through", self._btn_click_through)
        _sync_std("lock", self._btn_lock)
        _sync_std("open_main", self._btn_open_main)
        _sync_std("copy", self._btn_lens_copy)
        _sync_std("close", self._btn_close)
        _sync_std("lang_swap", self._btn_swap)
        _sync_std("ocr_picker", self._btn_ocr_picker)
        _sync_std("engine_picker", self._btn_engine_picker)
        _sync_std("ocr_only", self.chk_no_translation)

        if "lang_source" in clones:
            clones["lang_source"].setVisible("lang_source" in vis)
        self.cb_source.setVisible("lang_source" in vis)
        if "lang_target" in clones:
            clones["lang_target"].setVisible("lang_target" in vis)
        self.cb_target.setVisible("lang_target" in vis)

        show_mode_switch = "mode_switch" in vis
        use_full_switch = show_mode_switch and not compact and self._toolbar_show_text("mode_switch", True)
        self._btn_mode_lens.setText("" if compact else "Lens")
        self._btn_mode_capture.setText("" if compact else "Capture")
        if not show_mode_switch:
            self._mode_switch.hide()
            self._btn_mode_lens_icon.hide()
            self._btn_mode_capture_icon.hide()
        elif not use_full_switch:
            self._mode_switch.hide()
            self._btn_mode_lens_icon.show()
            self._btn_mode_capture_icon.show()
        else:
            self._mode_switch.show()
            self._btn_mode_lens_icon.hide()
            self._btn_mode_capture_icon.hide()
            self._mode_switch.setMinimumWidth(0)
            self._mode_switch.setMaximumWidth(16777215)
            for seg in (self._btn_mode_lens, self._btn_mode_capture):
                seg.setMinimumWidth(0)
                seg.setMaximumWidth(16777215)
                seg.setFixedHeight(26)
                seg.setIconSize(QSize(18, 18))
                seg.adjustSize()
            self._mode_switch.adjustSize()

        show_trigger = "capture_trigger" in vis
        use_full_trigger = show_trigger and not compact and self._toolbar_show_text("capture_trigger", True)
        self._btn_capture_trigger.setVisible(use_full_trigger)
        self._btn_capture_trigger_icon.setVisible(show_trigger and not use_full_trigger)

        show_region = "set_region" in vis
        use_full_region = show_region and not compact and self._toolbar_show_text("set_region", True)
        self._btn_set_region.setVisible(use_full_region)
        self._btn_set_region_icon.setVisible(show_region and not use_full_region)

        self._refresh_lens_toggle_button()

        for action, cb in (("lang_source", self.cb_source), ("lang_target", self.cb_target)):
            cb.set_compact_mode(compact)
            if self._toolbar_expand(action, False):
                cb.setMinimumWidth(80 if compact else 90)
                cb.setMaximumWidth(16777215)
            elif compact:
                cb.setMinimumWidth(80)
                cb.setMaximumWidth(106)
            else:
                cb.setMinimumWidth(90)
                cb.setMaximumWidth(168)

    def _apply_controls_bar_stylesheet(self, *, force: bool = False) -> None:
        """Apply controls-bar QSS only when theme changes or layout reloads."""
        dark = isDarkTheme()
        if not force and self._controls_bar_theme_dark == dark:
            return
        self._controls_bar_theme_dark = dark
        if dark:
            bar_bg = "rgba(20, 20, 22, 244)"
            bar_border = "rgba(72, 74, 82, 220)"
            sep_color = "rgba(62, 64, 72, 180)"
            switch_bg = "rgba(255, 255, 255, 10)"
        else:
            bar_bg = "rgba(251, 251, 252, 246)"
            bar_border = "rgba(204, 208, 216, 220)"
            sep_color = "rgba(218, 222, 228, 200)"
            switch_bg = "rgba(0, 0, 0, 10)"
        self._controls_bar.setStyleSheet(f"""
            QFrame#CaptureControlsBar {{
                background-color: {bar_bg};
                border: 1px solid {bar_border};
                border-radius: 9px;
            }}
            QFrame#CaptureModeSwitch {{
                background-color: {switch_bg};
                border: 1px solid {sep_color};
                border-radius: 7px;
            }}
            QFrame#CaptureHSep, QFrame#CaptureVSep {{
                background-color: {sep_color};
                border: none;
            }}
            """)

    def _position_controls_bar(self, *, recompute_size: bool = True) -> None:
        """Position the external floating controls bar above (or below) CaptureWindow."""
        if self._is_wayland:
            return
        if recompute_size or self._controls_bar_size_dirty or self._controls_bar.width() <= 0:
            self._controls_bar.adjustSize()
            hint_w = self._controls_bar.sizeHint().width()
            bar_w = max(hint_w, min(self.width(), 520)) if self._toolbar_has_flex else hint_w
            bar_h = self._controls_bar.sizeHint().height()
            self._controls_bar.resize(bar_w, bar_h)
            self._controls_bar_size_dirty = False
        else:
            bar_w = self._controls_bar.width()
            bar_h = self._controls_bar.height()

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
        click_through = self.is_click_through()
        locked = self.is_locked()
        show_controls = self.isVisible() and (
            click_through or (self._hovered and self.show_controls_on_hover())
        )
        self._size_grip.setVisible(show_controls and not click_through and not locked)
        if hasattr(self, "_btn_drag"):
            self._btn_drag.setEnabled(not locked)
            self._btn_drag.setCursor(
                Qt.CursorShape.ForbiddenCursor if locked else Qt.CursorShape.OpenHandCursor
            )
            if "drag" in self._toolbar_text_clones:
                clone_drag = self._toolbar_text_clones["drag"]
                clone_drag.setEnabled(not locked)
                clone_drag.setCursor(
                    Qt.CursorShape.ForbiddenCursor if locked else Qt.CursorShape.OpenHandCursor
                )
        has_lens = self.has_lens_result()
        if has_lens != self._last_controls_has_lens:
            self._last_controls_has_lens = has_lens
            self._controls_bar_size_dirty = True
        vis = self._visible_toolbar_builtins
        clones = self._toolbar_text_clones
        if "lens_toggle" in clones:
            self._btn_lens_toggle.hide()
            clones["lens_toggle"].setVisible(has_lens and "lens_toggle" in vis)
        else:
            self._btn_lens_toggle.setVisible(has_lens and "lens_toggle" in vis)
        if "lens_clear" in clones:
            self._btn_lens_clear.hide()
            clones["lens_clear"].setVisible(has_lens and "lens_clear" in vis)
        else:
            self._btn_lens_clear.setVisible(has_lens and "lens_clear" in vis)
        self._update_compact_buttons()
        self._apply_controls_bar_stylesheet()
        was_visible = self._controls_bar.isVisible()
        if show_controls:
            self._position_controls_bar(recompute_size=self._controls_bar_size_dirty)
            if not was_visible:
                self._controls_bar.show()
                self._controls_bar.raise_()
                if hasattr(self.controller, "raise_detached_windows"):
                    self.controller.raise_detached_windows()
        elif was_visible:
            self._controls_bar.hide()

    def _sync_capture_exclusion(self) -> None:
        """Apply OS-level capture exclusion only while Live Monitoring is active and enabled."""
        want_exclude = bool(
            self._live_monitoring and self.exclude_from_capture_enabled()
        )
        self._excluded_from_capture = _set_win32_exclude_from_capture(
            self, exclude=want_exclude
        )
        if hasattr(self, "_controls_bar") and self._controls_bar.isWindow():
            _set_win32_exclude_from_capture(
                self._controls_bar, exclude=self._excluded_from_capture
            )

    def showEvent(self, event: QShowEvent | None) -> None:  # type: ignore[override]
        super().showEvent(event)
        if self._engines_dirty:
            self._engines_dirty = False
            self._refresh_engine_and_languages()
        self._apply_click_through()
        self._sync_capture_exclusion()
        self._update_controls_visibility()
        if hasattr(self.controller, "raise_detached_windows"):
            self.controller.raise_detached_windows()

    def changeEvent(self, event: QEvent) -> None:  # type: ignore[override]
        super().changeEvent(event)
        if event.type() in (QEvent.Type.PaletteChange, QEvent.Type.StyleChange):
            if hasattr(self, "_btn_capture_trigger"):
                self._refresh_button_icons()

    def resizeEvent(self, event: object) -> None:  # type: ignore[override]
        super().resizeEvent(event)  # type: ignore[arg-type]
        self._update_compact_buttons()
        if hasattr(self, "_controls_bar") and self._controls_bar.isVisible():
            self._position_controls_bar(
                recompute_size=self._controls_bar_size_dirty or self._toolbar_has_flex
            )
        if getattr(self, "_live_monitoring", False) and self._drag_pos is None:
            self._live_last_probe_sig = None
            self._live_pending_sig = None
            self._live_needs_probe_baseline = True

    def moveEvent(self, event: QMoveEvent | None) -> None:  # type: ignore[override]
        super().moveEvent(event)
        if hasattr(self, "_controls_bar") and self._controls_bar.isVisible():
            self._position_controls_bar(recompute_size=False)
        if getattr(self, "_live_monitoring", False) and self._drag_pos is None:
            self._live_last_probe_sig = None
            self._live_pending_sig = None
            self._live_needs_probe_baseline = True

    def hideEvent(self, event: QHideEvent | None) -> None:  # type: ignore[override]
        self._cancel_lens_hold()
        self._lens_auto_clear_timer.stop()
        if not getattr(self, "_capturing_live_hide", False):
            self._loading_timer.stop()
        if hasattr(self, "_controls_bar"):
            self._controls_bar.hide()
        if getattr(self, "_live_monitoring", False) and not getattr(
            self, "_capturing_live_hide", False
        ):
            self.set_live_monitoring(False)
        super().hideEvent(event)

    def closeEvent(self, event: QCloseEvent | None) -> None:  # type: ignore[override]
        self._cancel_lens_hold()
        self._lens_auto_clear_timer.stop()
        self._hover_leave_timer.stop()
        self._stop_loading_state()
        self._disconnect_global_signals()
        if hasattr(self, "_live_timer"):
            self._live_timer.stop()
            self._live_monitoring = False
        self._clear_live_activity()
        if hasattr(self, "_controls_bar"):
            self._controls_bar.hide()
            self._controls_bar.close()
        super().closeEvent(event)

    def _disconnect_global_signals(self, *_args: object) -> None:
        try:
            qconfig.themeChanged.disconnect(self._on_theme_changed)
        except (TypeError, RuntimeError):
            pass
        gui_app = QGuiApplication.instance()
        if isinstance(gui_app, QGuiApplication):
            try:
                gui_app.focusWindowChanged.disconnect(self._on_app_focus_window_changed)
            except (TypeError, RuntimeError):
                pass

    def eventFilter(self, watched: QObject | None, event: QEvent | None) -> bool:
        if watched is getattr(self, "_controls_bar", None) and event is not None:
            if event.type() == QEvent.Type.Enter:
                self._hover_leave_timer.stop()
                self._lens_auto_clear_timer.stop()
                if not self._hovered:
                    self._hovered = True
                    self._update_controls_visibility()
                    self.update()
            elif event.type() == QEvent.Type.Leave:
                if not self._menu_open and self._drag_pos is None:
                    self._hover_leave_timer.start()
        return super().eventFilter(watched, event)

    def refresh_appearance(self) -> None:
        """Sync controls visibility, mode labels, engine/languages, and repaint from current settings."""
        self._sync_mode_ui()
        self._refresh_engine_and_languages()
        self._sync_live_buttons()
        self._sync_capture_exclusion()
        if hasattr(self, "_btn_click_through"):
            ct_enabled = self.is_click_through()
            self._btn_click_through.blockSignals(True)
            self._btn_click_through.setChecked(ct_enabled)
            self._btn_click_through.blockSignals(False)
            self._refresh_click_through_button_icon(ct_enabled)
        if hasattr(self, "_btn_lock"):
            locked = self.is_locked()
            self._btn_lock.blockSignals(True)
            self._btn_lock.setChecked(locked)
            self._btn_lock.blockSignals(False)
            self._refresh_lock_button_icon(locked)
        self._apply_click_through()
        if (
            self._live_monitoring
            and self._live_timer.interval() != self.live_interval_ms()
        ):
            self._live_timer.setInterval(self.live_interval_ms())
        self._update_controls_visibility()
        self.update()

    def _has_open_combo_menu(self) -> bool:
        for cb in (self.cb_source, self.cb_target, self.cb_ocr, self.cb_engine):
            menu = getattr(cb, "dropMenu", None)
            if menu is not None and menu.isVisible():
                return True
            if hasattr(cb, "_is_completer_popup_open") and cb._is_completer_popup_open():
                return True
            if cb.hasFocus() and isinstance(cb, SuggestionComboBox) and getattr(cb, "_editing", False):
                return True
        return False

    # ------------------------------------------------------------------
    # Hover & drag events
    # ------------------------------------------------------------------

    def enterEvent(self, event: QEvent) -> None:  # type: ignore[override]
        self._hover_leave_timer.stop()
        self._lens_auto_clear_timer.stop()
        if not self._hovered:
            self._hovered = True
            self._sync_engine_and_languages_if_needed()
            self._update_controls_visibility()
            self.update()
        super().enterEvent(event)  # type: ignore[arg-type]

    def leaveEvent(self, event: QEvent) -> None:  # type: ignore[override]
        self._cancel_lens_hold()
        if not self._menu_open and self._drag_pos is None and self._resize_edges == Qt.Edge(0):
            self._hover_leave_timer.start()
        super().leaveEvent(event)

    def _on_hover_leave_timeout(self) -> None:
        if self._menu_open or self._drag_pos is not None or self._resize_edges != Qt.Edge(0):
            return
        if QApplication.activePopupWidget() is not None or self._has_open_combo_menu():
            self._hover_leave_timer.start()
            return
        gpos = QCursor.pos()
        over_self = (
            not self.is_click_through()
            and self.rect().contains(self.mapFromGlobal(gpos))
        )
        over_bar = (
            self._controls_bar.isVisible()
            and self._controls_bar.frameGeometry().contains(gpos)
        )
        if over_self or over_bar:
            return
        self._hovered = False
        self._update_controls_visibility()
        self._schedule_lens_auto_clear()
        if self._live_monitoring and not self._excluded_from_capture:
            self._live_pending_sig = None
            self._live_needs_probe_baseline = True
            if QGuiApplication.platformName() not in {"offscreen", "minimal"}:
                self._live_cooldown_until = time.monotonic() + 0.35
        self.update()

    def _lens_auto_clear_seconds(self) -> int:
        raw = self.controller.settings.get("lens_auto_clear_seconds", 0)
        try:
            sec = int(raw)
        except (TypeError, ValueError):
            return 0
        return max(0, min(3600, sec))

    def _dictionary_popup_visible(self) -> bool:
        popup = getattr(self.controller, "dictionary_popup", None)
        return bool(popup is not None and hasattr(popup, "isVisible") and popup.isVisible())

    def _schedule_lens_auto_clear(self) -> None:
        self._lens_auto_clear_timer.stop()
        if not self.has_lens_result() or self._hovered:
            return
        secs = self._lens_auto_clear_seconds()
        if secs > 0:
            self._lens_auto_clear_timer.start(secs * 1000)

    def _on_lens_auto_clear_timeout(self) -> None:
        if not self.has_lens_result():
            return
        if self._hovered or self._menu_open or self._dictionary_popup_visible():
            secs = self._lens_auto_clear_seconds()
            if secs > 0:
                self._lens_auto_clear_timer.start(min(secs * 1000, 1500))
            return
        self.clear_lens_result()

    def _on_app_focus_window_changed(self, focus_win: object) -> None:
        if not self.has_lens_result() or not self.isVisible():
            return
        if not bool(self.controller.settings.get("lens_clear_on_click_outside", False)):
            return
        if (
            self._menu_open
            or self._drag_pos is not None
            or self._resize_edges != Qt.Edge(0)
            or QApplication.activePopupWidget() is not None
        ):
            return
        own_handles = [self.windowHandle()]
        if hasattr(self, "_controls_bar"):
            own_handles.append(self._controls_bar.windowHandle())
        popup = getattr(self.controller, "dictionary_popup", None)
        if popup is not None and hasattr(popup, "windowHandle"):
            own_handles.append(popup.windowHandle())
        if focus_win is not None and focus_win in own_handles:
            return
        if self._hovered:
            return
        self.clear_lens_result()

    def _start_lens_hold(
        self,
        word: str,
        rect: QRectF,
        global_pos: QPoint,
        *,
        rects: Sequence[QRectF] | None = None,
    ) -> None:
        self._lens_hold_word = word
        self._lens_hold_rect = rect
        self._lens_hold_rects = list(rects) if rects else [rect]
        self._lens_hold_global_pos = global_pos
        self._lens_hold_started_at = time.monotonic()
        self._lens_hold_progress = 0.0
        self._lens_hold_triggered = False
        self._lens_hold_timer.start()
        self.update()

    def _cancel_lens_hold(self, *, keep_triggered: bool = False) -> None:
        was_active = self._lens_hold_rect is not None or self._lens_hold_progress > 0.0
        if self._lens_hold_timer.isActive():
            self._lens_hold_timer.stop()
        self._lens_hold_word = ""
        self._lens_hold_rect = None
        self._lens_hold_rects = []
        self._lens_hold_global_pos = None
        self._lens_hold_started_at = 0.0
        self._lens_hold_progress = 0.0
        if not keep_triggered:
            self._lens_hold_triggered = False
        if was_active:
            self.update()

    def _on_lens_hold_tick(self) -> None:
        if not self._lens_hold_word or not self.has_lens_result():
            self._cancel_lens_hold()
            return
        elapsed_ms = (time.monotonic() - self._lens_hold_started_at) * 1000.0
        self._lens_hold_progress = min(
            1.0, elapsed_ms / max(1.0, float(self._lens_hold_duration_ms))
        )
        if self._lens_hold_progress >= 1.0:
            word = self._lens_hold_word
            global_pos = self._lens_hold_global_pos
            self._cancel_lens_hold(keep_triggered=True)
            self._lens_hold_triggered = True
            self._drag_pos = None
            self._btn_drag.setCursor(Qt.CursorShape.OpenHandCursor)
            self._lookup_lens_word(word, global_pos)
            return
        self.update()

    def _hit_test_resize_edges(self, pos: QPoint) -> Qt.Edge:
        if self.is_locked():
            return Qt.Edge(0)
        edges = Qt.Edge(0)
        m = min(self._resize_margin, max(3, min(self.width(), self.height()) // 4))
        if pos.x() <= m:
            edges |= Qt.Edge.LeftEdge
        elif pos.x() >= self.width() - m:
            edges |= Qt.Edge.RightEdge
        if pos.y() <= m:
            edges |= Qt.Edge.TopEdge
        elif pos.y() >= self.height() - m:
            edges |= Qt.Edge.BottomEdge
        return edges

    @staticmethod
    def _cursor_for_edges(edges: Qt.Edge) -> Qt.CursorShape:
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

    def mousePressEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            self._cancel_lens_hold()
            self._press_global_pos = event.globalPosition().toPoint()
            edges = self._hit_test_resize_edges(event.position().toPoint())
            if edges:
                self._resize_edges = edges
                self._resize_origin = self._press_global_pos
                self._resize_start_geo = self.geometry()
                return
            ctrl_down = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
            dict_active = self._dictionary_hover_enabled() or ctrl_down
            found = (
                self._hit_lens_word_index_at(event.position().toPoint())
                if dict_active
                else None
            )
            self._lens_press_ctrl = ctrl_down
            self._lens_press_hit_idx = found[0] if found is not None else None
            if found is not None:
                idx, hit = found
                px_rect = self._lens_hit_pixel_rect(hit)
                if idx in self._lens_selected_indices:
                    hold_rects = self._selected_lens_word_rects() or [px_rect]
                    hold_word = self._selected_lens_words_phrase() or hit.word
                elif ctrl_down and self._lens_selected_indices:
                    hits = self._active_lens_word_hits()
                    combined = sorted(
                        i for i in (*self._lens_selected_indices, idx) if 0 <= i < len(hits)
                    )
                    hold_rects = [self._lens_hit_pixel_rect(hits[i]) for i in combined] or [px_rect]
                    hold_word = join_selected_words([hits[i].word for i in combined]) or hit.word
                else:
                    hold_rects = [px_rect]
                    hold_word = hit.word
                self._start_lens_hold(
                    hold_word,
                    hold_rects[0],
                    self._press_global_pos,
                    rects=hold_rects,
                )
                if ctrl_down:
                    event.accept()
                    return
            if not self.is_locked():
                self._drag_press(event)
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if (
            self._resize_edges != Qt.Edge(0)
            and self._resize_origin is not None
            and self._resize_start_geo is not None
            and event.buttons() == Qt.MouseButton.LeftButton
        ):
            delta = event.globalPosition().toPoint() - self._resize_origin
            geo = QRect(self._resize_start_geo)
            min_w, min_h = max(1, self.minimumWidth()), max(1, self.minimumHeight())
            if self._resize_edges & Qt.Edge.LeftEdge:
                geo.setLeft(min(geo.right() - min_w + 1, geo.left() + delta.x()))
            if self._resize_edges & Qt.Edge.RightEdge:
                geo.setRight(max(geo.left() + min_w - 1, geo.right() + delta.x()))
            if self._resize_edges & Qt.Edge.TopEdge:
                geo.setTop(min(geo.bottom() - min_h + 1, geo.top() + delta.y()))
            if self._resize_edges & Qt.Edge.BottomEdge:
                geo.setBottom(max(geo.top() + min_h - 1, geo.bottom() + delta.y()))
            self.setGeometry(geo)
            return
        if self._drag_pos is not None:
            if (
                self._press_global_pos is None
                or (
                    event.globalPosition().toPoint() - self._press_global_pos
                ).manhattanLength()
                > 4
            ):
                self._cancel_lens_hold()
                if self._lens_hover_word_rect is not None:
                    self._lens_hover_word_rect = None
                    self.update()
                if not self.is_locked():
                    self._drag_move(event)
            return
        edges = self._hit_test_resize_edges(event.position().toPoint())
        if edges != Qt.Edge(0):
            if self._lens_hover_word_rect is not None:
                self._lens_hover_word_rect = None
                self.update()
            self.setCursor(self._cursor_for_edges(edges))
            super().mouseMoveEvent(event)
            return
        if self.has_lens_result():
            dict_active = self._dictionary_hover_enabled() or bool(
                event.modifiers() & Qt.KeyboardModifier.ControlModifier
            )
            hit = (
                self._hit_lens_word_at(event.position().toPoint())
                if dict_active
                else None
            )
            if hit is not None:
                px_rect = QRectF(
                    hit.norm_rect.x() * self.width(),
                    hit.norm_rect.y() * self.height(),
                    hit.norm_rect.width() * self.width(),
                    hit.norm_rect.height() * self.height(),
                )
                if self._lens_hover_word_rect != px_rect:
                    self._lens_hover_word_rect = px_rect
                    self.update()
                self.setCursor(Qt.CursorShape.PointingHandCursor)
            else:
                if self._lens_hover_word_rect is not None:
                    self._lens_hover_word_rect = None
                    self.update()
                self.unsetCursor()
        else:
            self.unsetCursor()
        super().mouseMoveEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # type: ignore[override]
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self._lens_selected_indices:
            if phrase := self._selected_lens_words_phrase():
                rects = self._selected_lens_word_rects()
                anchor_pt = rects[-1].center().toPoint() if rects else self.rect().center()
                self._lookup_lens_word(phrase, self.mapToGlobal(anchor_pt))
                event.accept()
                return
        if event.key() == Qt.Key.Key_Escape and self._lens_selected_indices:
            self._clear_lens_word_selection()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Escape and self.has_lens_result():
            self.clear_lens_result()
            return
        if event.key() == Qt.Key.Key_Space and not event.isAutoRepeat():
            self.trigger_capture()
            event.accept()
            return
        super().keyPressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        triggered = self._lens_hold_triggered
        moved_dist = (
            (event.globalPosition().toPoint() - self._press_global_pos).manhattanLength()
            if self._press_global_pos is not None
            else 0
        )
        press_ctrl = self._lens_press_ctrl
        press_hit_idx = self._lens_press_hit_idx
        self._lens_press_ctrl = False
        self._lens_press_hit_idx = None
        self._cancel_lens_hold()
        self._press_global_pos = None
        if self._resize_edges != Qt.Edge(0):
            self._resize_edges = Qt.Edge(0)
            self._resize_origin = None
            self._resize_start_geo = None
            if self._live_monitoring:
                self.reset_live_baseline(trigger_capture=True)
            event.accept()
            return
        if (
            not triggered
            and moved_dist <= 4
            and self.has_lens_result()
            and event.button() == Qt.MouseButton.LeftButton
        ):
            if press_ctrl and press_hit_idx is not None:
                if press_hit_idx in self._lens_selected_indices:
                    self._lens_selected_indices.discard(press_hit_idx)
                else:
                    self._lens_selected_indices.add(press_hit_idx)
                self._drag_pos = None
                self.update()
                event.accept()
                return
            if not press_ctrl and self._lens_selected_indices:
                self._lens_selected_indices.clear()
                self.update()
        if triggered:
            self._drag_pos = None
            self._btn_drag.setCursor(
                Qt.CursorShape.ForbiddenCursor if self.is_locked() else Qt.CursorShape.OpenHandCursor
            )
            event.accept()
            return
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
            act = sub.addAction(
                f"{pct}%", lambda _checked=False, p=pct: setter(p / 100.0)
            )
            if act is not None:
                act.setCheckable(True)
                act.setChecked(abs(cur_pct - pct) <= 3)

    def active_preset_id(self) -> str | None:
        """Return the ID of the currently active preset, if still present in settings."""
        active = self._find_active_preset()
        return active.id if active is not None else None

    def _find_active_preset(self) -> CapturePreset | None:
        if not self._active_preset_id:
            return None
        for preset in load_capture_presets(self.controller.settings):
            if preset.id == self._active_preset_id:
                return preset
        return None

    def notify_presets_changed(self) -> None:
        """Refresh preset indicator and notify listeners such as ToolsPage."""
        self._refresh_presets_button()
        sig = getattr(self.controller, "capture_presets_changed", None)
        if sig is not None:
            sig.emit()

    def _open_manage_presets(self) -> None:
        mw = getattr(self.controller, "main_window", None)
        if mw is None:
            return
        if hasattr(mw, "_open_capture_presets"):
            mw._open_capture_presets()
        elif hasattr(mw, "_open_settings"):
            mw._open_settings()

    def _open_customize_toolbar(self) -> None:
        mw = getattr(self.controller, "main_window", None)
        if mw is None:
            return
        if hasattr(mw, "_open_capture_toolbar_settings"):
            mw._open_capture_toolbar_settings()
        elif hasattr(mw, "_open_settings"):
            mw._open_settings()

    def _preset_summary_lines(
        self, rect: QRect, mode: str, ocr_name: str, provider: str, source: str, target: str, output: str
    ) -> list[tuple[str, str]]:
        engine_text = "None" if output == "ocr_only" else _friendly_engine_name(provider)
        return [
            ("Region", f"{rect.width()}x{rect.height()} at ({rect.x()}, {rect.y()}) · {mode}"),
            ("Languages", format_preset_languages(source, target, output)),
            ("Mode", f"{format_preset_output(output)} · {ocr_name} · {engine_text}"),
        ]

    def _show_presets_menu(self) -> None:
        self.show_presets_menu(at_cursor=False)

    def show_presets_menu(self, *, at_cursor: bool = False) -> None:
        """Open the Capture Presets RoundMenu either under the toolbar button or at cursor."""
        menu = RoundMenu(parent=self._controls_bar)
        menu.setMaxVisibleItems(12)
        presets = load_capture_presets(self.controller.settings)
        active_preset = self._find_active_preset()

        if presets:
            for preset in presets:
                w, h = preset.region[2], preset.region[3]
                langs = format_preset_languages(preset.source, preset.target, preset.output)
                is_active = active_preset is not None and preset.id == active_preset.id
                act = Action(
                    load_qta_icon("mdi6.check" if is_active else "mdi6.bookmark-outline"),
                    f"{preset.name}  ({w}x{h} · {langs})",
                    menu,
                )
                act.triggered.connect(lambda _c=False, p=preset: self.apply_capture_preset(p))
                menu.addAction(act)
        else:
            empty_act = Action(load_qta_icon("mdi6.bookmark-off-outline"), "No saved presets yet", menu)
            empty_act.setEnabled(False)
            menu.addAction(empty_act)

        menu.addSeparator()
        save_act = Action(load_qta_icon("mdi6.bookmark-plus-outline"), "Save Current Setup…", menu)
        save_act.triggered.connect(lambda: self.save_capture_preset())
        menu.addAction(save_act)

        if active_preset is not None:
            upd_act = Action(
                load_qta_icon("mdi6.content-save-edit-outline"),
                f'Update "{active_preset.name}"',
                menu,
            )
            upd_act.triggered.connect(lambda _c=False, p=active_preset: self.save_capture_preset(p))
            menu.addAction(upd_act)

        manage_act = Action(load_qta_icon("mdi6.tune-variant"), "Manage Presets…", menu)
        manage_act.triggered.connect(self._open_manage_presets)
        menu.addAction(manage_act)

        self._menu_open = True
        menu.closedSignal.connect(self._on_picker_menu_closed)
        anchor = self._toolbar_text_clones.get("presets", self._btn_presets)
        if not at_cursor and anchor.isVisible():
            menu.exec(anchor.mapToGlobal(QPoint(0, anchor.height())))
        else:
            menu.exec(QCursor.pos())

    def _populate_presets_menu(self, menu: QMenu) -> None:
        presets = load_capture_presets(self.controller.settings)
        active_id = self.active_preset_id()
        for preset in presets:
            w, h = preset.region[2], preset.region[3]
            langs = format_preset_languages(preset.source, preset.target, preset.output)
            act = menu.addAction(
                f"{preset.name}  ({w}x{h} · {langs})",
                lambda _checked=False, p=preset: self.apply_capture_preset(p),
            )
            if act is not None and active_id == preset.id:
                act.setCheckable(True)
                act.setChecked(True)
        if not presets:
            if (empty := menu.addAction("No saved presets yet")) is not None:
                empty.setEnabled(False)
        menu.addSeparator()
        menu.addAction("Save Current Setup…", lambda: self.save_capture_preset())
        active_preset = self._find_active_preset()
        if active_preset is not None:
            menu.addAction(
                f'Update "{active_preset.name}"',
                lambda _c=False, p=active_preset: self.save_capture_preset(p),
            )
        menu.addAction("Manage Presets…", self._open_manage_presets)

    def _dialog_host(self, parent: QWidget | None = None) -> QWidget:
        if parent is not None:
            return parent
        return self

    def _preset_name(
        self,
        current: CapturePreset | None = None,
        *,
        parent: QWidget | None = None,
        initial_name: str = "",
        summary_lines: list[tuple[str, str]] | None = None,
    ) -> str:
        presets = load_capture_presets(self.controller.settings)
        existing = {
            p.name for p in presets if current is None or p.id != current.id
        }
        dlg = CapturePresetNameDialog(
            self._dialog_host(parent),
            title="Rename Capture Preset" if current is not None else "Save Capture Preset",
            initial_name=current.name if current is not None else initial_name,
            existing_names=existing,
            summary_lines=summary_lines,
            confirm_label="Rename" if current is not None else "Save",
        )
        if dlg.exec() == int(dlg.DialogCode.Accepted):
            return dlg.preset_name()
        return ""

    def save_capture_preset(
        self, current: CapturePreset | None = None, *, parent: QWidget | None = None
    ) -> CapturePreset | None:
        """Save current CaptureWindow setup as a new preset or update an existing one."""
        host = self._dialog_host(parent)
        settings = self.controller.settings
        mode = str(settings.get("capture_mode", "Floating Window"))
        region = self.controller.get_capture_region() if mode == "Virtual Overlay" else self.geometry()
        if region is None or region.isEmpty():
            show_preset_notice(host, "Select a capture region", "Select a region before saving a preset.")
            return None
        ocr_name = self.controller.active_ocr_backend_name()
        provider = self.controller.active_backend_name()
        source = str(settings.get("sourceLang", "auto"))
        target = str(settings.get("targetLang", "en"))
        output = self.live_output_mode()
        if current is not None:
            name = current.name
            auto_cap = current.auto_capture
            win_match = current.window_match
        else:
            existing = {p.name for p in load_capture_presets(settings)}
            dlg = CapturePresetNameDialog(
                host,
                title="Save Capture Preset",
                initial_name=suggest_preset_name(source, target, region, output),
                existing_names=existing,
                summary_lines=self._preset_summary_lines(region, mode, ocr_name, provider, source, target, output),
                confirm_label="Save",
                show_options=True,
            )
            if dlg.exec() != int(dlg.DialogCode.Accepted):
                return None
            name = dlg.preset_name()
            if not name:
                return None
            auto_cap = dlg.auto_capture()
            win_match = dlg.window_match()
        preset = CapturePreset(
            current.id if current else new_preset_id(),
            name,
            region.getRect(),
            mode,
            ocr_name,
            provider,
            source,
            target,
            output,
            auto_capture=auto_cap,
            window_match=win_match,
        )
        presets = load_capture_presets(settings)
        if current is None:
            presets.append(preset)
        else:
            presets = [preset if p.id == preset.id else p for p in presets]
        save_capture_presets(settings, presets)
        self._active_preset_id = preset.id
        self.notify_presets_changed()
        return preset

    def _save_capture_preset(self, current: CapturePreset | None = None) -> None:
        self.save_capture_preset(current)

    def edit_capture_preset(self, preset: CapturePreset, *, parent: QWidget | None = None) -> bool:
        """Edit an existing Capture Preset's name, auto-capture, and window match rules."""
        settings = self.controller.settings
        presets = load_capture_presets(settings)
        existing = {p.name for p in presets if p.id != preset.id}
        rect = QRect(*preset.region)
        dlg = CapturePresetNameDialog(
            self._dialog_host(parent),
            title="Edit Capture Preset",
            initial_name=preset.name,
            existing_names=existing,
            summary_lines=self._preset_summary_lines(
                rect, preset.mode, preset.ocr, preset.provider, preset.source, preset.target, preset.output
            ),
            confirm_label="Save",
            auto_capture=preset.auto_capture,
            window_match=preset.window_match,
            show_options=True,
        )
        if dlg.exec() != int(dlg.DialogCode.Accepted):
            return False
        name = dlg.preset_name()
        if not name:
            return False
        updated = replace(
            preset,
            name=name,
            auto_capture=dlg.auto_capture(),
            window_match=dlg.window_match(),
        )
        save_capture_presets(settings, [updated if p.id == preset.id else p for p in presets])
        self.notify_presets_changed()
        return True

    def rename_capture_preset(self, preset: CapturePreset, *, parent: QWidget | None = None) -> bool:
        """Rename an existing Capture Preset via a Fluent dialog."""
        if name := self._preset_name(preset, parent=parent):
            settings = self.controller.settings
            save_capture_presets(
                settings,
                [replace(p, name=name) if p.id == preset.id else p for p in load_capture_presets(settings)],
            )
            self.notify_presets_changed()
            return True
        return False

    def _rename_capture_preset(self, preset: CapturePreset) -> None:
        self.rename_capture_preset(preset)

    def delete_capture_preset(self, preset: CapturePreset, *, parent: QWidget | None = None) -> bool:
        """Delete an existing Capture Preset and cascade-clean linked bindings/items."""
        if confirm_delete_preset(self._dialog_host(parent), preset.name):
            settings = self.controller.settings
            summary = delete_capture_preset_cascade(settings, preset.id)
            if self._active_preset_id == preset.id:
                self._active_preset_id = None
            mgr = getattr(self.controller, "hotkey_manager", None)
            if summary.get("hotkeys") and mgr is not None and hasattr(mgr, "reload_from_settings"):
                mgr.reload_from_settings()
            if summary.get("toolbar_items"):
                sig_tb = getattr(self.controller, "capture_toolbar_changed", None)
                if sig_tb is not None:
                    sig_tb.emit()
            self.notify_presets_changed()
            return True
        return False

    def _delete_capture_preset(self, preset: CapturePreset) -> None:
        self.delete_capture_preset(preset)

    def cycle_next_preset(self, *, trigger_capture: bool | None = None) -> bool:
        """Advance cyclically to the next saved Capture Preset and apply it."""
        presets = load_capture_presets(self.controller.settings)
        if not presets:
            return False
        cur_id = self.active_preset_id()
        next_idx = 0
        if cur_id is not None:
            for idx, p in enumerate(presets):
                if p.id == cur_id:
                    next_idx = (idx + 1) % len(presets)
                    break
        return self.apply_capture_preset(presets[next_idx], trigger_capture=trigger_capture)

    def apply_capture_preset(
        self,
        preset: CapturePreset,
        *,
        trigger_capture: bool | None = None,
        preserve_focus: bool = False,
        parent: QWidget | None = None,
    ) -> bool:
        """Restore a saved CapturePreset and optionally trigger capture immediately."""
        host = self._dialog_host(parent)
        controller = self.controller
        if controller.ocr.busy:
            return False
        rect = QRect(*preset.region)
        screens = QRegion()
        for screen in QApplication.screens():
            screens |= QRegion(screen.geometry())
        if not QRegion(rect).subtracted(screens).isEmpty():
            if not preserve_focus:
                show_preset_notice(
                    host, "Capture region is unavailable", "The saved region is outside the current displays."
                )
            return False
        if not controller.ocr.is_ready(preset.ocr) or preset.provider not in controller.available_backend_names():
            if not preserve_focus:
                show_preset_notice(
                    host,
                    "Capture preset is unavailable",
                    "Set up the saved OCR model and translation provider first.",
                )
            return False
        self.set_live_monitoring(False)
        self._live_armed = False
        self.clear_lens_result()
        settings = controller.settings
        settings.set("sourceLang", preset.source)
        settings.set("targetLang", preset.target)
        controller.set_active_backend(preset.provider)
        controller.set_active_ocr_backend(preset.ocr)
        mode = "Virtual Overlay" if self._is_wayland else preset.mode
        settings.set("capture_mode", mode)
        if mode == "Virtual Overlay":
            controller.set_capture_region(rect)
        else:
            self.setGeometry(rect)
        self.set_live_output_mode(preset.output)
        if controller.main_window is not None:
            controller.main_window._restore_state()
        self._active_preset_id = preset.id
        self.refresh_appearance()
        self.notify_presets_changed()
        self._show_overlay_preserving_focus(activate=not preserve_focus)
        should_capture = preset.auto_capture if trigger_capture is None else bool(trigger_capture)
        if should_capture:
            QTimer.singleShot(
                80,
                lambda out=preset.output: self.trigger_capture(lens=(out == "lens"), after_action=out),
            )
        return True

    def _build_context_menu(self) -> QMenu:
        """Build the full right-click popup menu matching Query/Result windows."""
        menu = QMenu(self)
        if self.has_lens_result() and self._lens_selected_indices:
            if phrase := self._selected_lens_words_phrase():
                display = phrase if len(phrase) <= 32 else f"{phrase[:29]}…"
                rects = self._selected_lens_word_rects()
                anchor = self.mapToGlobal(rects[-1].center().toPoint()) if rects else QCursor.pos()
                menu.addAction(
                    f"Look up '{display}' in Dictionary",
                    lambda _c=False, w=phrase, p=anchor: self._lookup_lens_word(w, p),
                )
                menu.addAction("Clear word selection", self._clear_lens_word_selection)
                menu.addSeparator()
        if presets_menu := menu.addMenu("Capture presets"):
            self._populate_presets_menu(presets_menu)
        reason = self.controller.capture_unavailable_reason()

        if (
            act_cap := menu.addAction(
                "Capture & Translate", lambda: self.trigger_capture(lens=False)
            )
        ) is not None:
            act_cap.setEnabled(not reason)
        if (
            act_lens := menu.addAction(
                "Area Translate Overlay (Lens)", lambda: self.trigger_capture(lens=True)
            )
        ) is not None:
            act_lens.setEnabled(not reason)
        if (act_live := menu.addAction("Live Monitoring (Auto Capture)")) is not None:
            act_live.setCheckable(True)
            act_live.setChecked(self._live_monitoring)
            act_live.setEnabled(self._live_monitoring or not reason)
            act_live.triggered.connect(self.set_live_monitoring)
        if (live_menu := menu.addMenu("Live Monitoring Options")) is not None:
            cur_mode = self.live_output_mode()
            for label, mode_id in (
                ("Output: OCR and Translate", "translate"),
                ("Output: Translate Overlay (Lens)", "lens"),
                ("Output: OCR Only", "ocr_only"),
            ):
                if (
                    m_act := live_menu.addAction(
                        label, lambda _c=False, m=mode_id: self.set_live_output_mode(m)
                    )
                ) is not None:
                    m_act.setCheckable(True)
                    m_act.setChecked(cur_mode == mode_id)
            live_menu.addSeparator()
            cur_ms = self.live_interval_ms()
            for ms in (500, 1000, 1500, 2000, 3000):
                sec = f"{ms / 1000:.1f}s" if ms % 1000 else f"{ms // 1000}s"
                if (
                    i_act := live_menu.addAction(
                        f"Check Every {sec}",
                        lambda _c=False, v=ms: self.set_live_interval_ms(v),
                    )
                ) is not None:
                    i_act.setCheckable(True)
                    i_act.setChecked(abs(cur_ms - ms) <= 100)
            live_menu.addSeparator()
            if (sens_menu := live_menu.addMenu("Sensitivity")) is not None:
                cur_pct = round(self.live_threshold_pct())
                cur_delta = self.live_pixel_delta()
                for _key, label, pct, delta in LIVE_SENSITIVITY_PRESETS:
                    if (
                        s_act := sens_menu.addAction(
                            label,
                            lambda _c=False, p=pct, d=delta: self.set_live_sensitivity(p, d),
                        )
                    ) is not None:
                        s_act.setCheckable(True)
                        s_act.setChecked(cur_pct == pct and cur_delta == delta)
            live_menu.addSeparator()
            if (ind_act := live_menu.addAction("Show Live Indicator")) is not None:
                ind_act.setCheckable(True)
                ind_act.setChecked(self.show_live_indicator())
                ind_act.triggered.connect(self.set_show_live_indicator)
            if (act_proc := live_menu.addAction("Show Live Activity Process")) is not None:
                act_proc.setCheckable(True)
                act_proc.setChecked(self.show_live_activity())
                act_proc.triggered.connect(self.set_show_live_activity)
            if sys.platform == "win32":
                if (
                    excl_act := live_menu.addAction(
                        "Exclude from Screen Capture (Flicker-Free)"
                    )
                ) is not None:
                    excl_act.setCheckable(True)
                    excl_act.setChecked(self.exclude_from_capture_enabled())
                    excl_act.triggered.connect(self.set_exclude_from_capture_enabled)
        if (
            act_reg := menu.addAction(
                "Set Capture Region", self._open_virtual_region_selector
            )
        ) is not None:
            act_reg.setEnabled(not reason)
        if self.has_lens_result():
            menu.addSeparator()
            menu.addAction(
                (
                    "Show Original Image"
                    if self._lens_showing_translated
                    else "Show Translated Overlay"
                ),
                self.toggle_lens_original,
            )
            if (act_text_only := menu.addAction("Text-only overlay (hide background)")) is not None:
                act_text_only.setCheckable(True)
                act_text_only.setChecked(bool(self.controller.settings.get("lens_text_only_overlay", False)))
                act_text_only.triggered.connect(self._toggle_lens_text_only)
            if self._lens_translated_text:
                menu.addAction("Copy Lens Text", self.copy_lens_text)
            menu.addAction("Clear Lens Overlay", self.clear_lens_result)
        menu.addSeparator()

        if (act_hover_ctrl := menu.addAction("Show Controls on Hover")) is not None:
            act_hover_ctrl.setCheckable(True)
            act_hover_ctrl.setChecked(self.show_controls_on_hover())
            act_hover_ctrl.triggered.connect(self.set_show_controls_on_hover)

        if (act_click_through := menu.addAction("Click-through (pass clicks through)")) is not None:
            act_click_through.setCheckable(True)
            act_click_through.setChecked(self.is_click_through())
            act_click_through.triggered.connect(self.set_click_through)

        if (act_lock := menu.addAction("Lock Position & Size")) is not None:
            act_lock.setCheckable(True)
            act_lock.setChecked(self.is_locked())
            act_lock.triggered.connect(self.set_locked)

        if (act_dict := menu.addAction("Dictionary Hover Mode")) is not None:
            act_dict.setCheckable(True)
            act_dict.setChecked(self._dictionary_hover_enabled())
            act_dict.triggered.connect(self._on_dict_mode_toggled)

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
            0,
            (100, 85, 60, 40, 20),
            self.set_border_opacity,
        )
        menu.addAction("Change Border Color…", self._pick_border_color)
        menu.addAction("Change Background Color…", self._pick_bg_color)
        menu.addSeparator()

        if self.controller.main_window is not None:
            menu.addAction(
                "Show Main Window", self.controller.main_window.show_and_raise
            )
            menu.addAction("Customize Toolbar…", self._open_customize_toolbar)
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

    def loading_indicator_enabled(self) -> bool:
        """Return whether CaptureWindow shows a loading indicator while OCR/translation runs."""
        return bool(self.controller.settings.get("show_capture_loading_indicator", True))

    def loading_indicator_style(self) -> str:
        """Return the configured loading indicator style ('standard' or 'compact')."""
        raw = str(
            self.controller.settings.get("capture_loading_indicator_style", "standard")
        ).strip().lower()
        return "compact" if raw == "compact" else "standard"

    def is_loading(self) -> bool:
        """Return True while CaptureWindow is displaying an active capture/OCR/translation indicator."""
        return self._loading_active

    def _stop_loading_state(self) -> None:
        self._loading_timer.stop()
        self._loading_active = False
        self._loading_stage = ""
        self._loading_preview_pixmap = None

    def set_loading(
        self,
        active: bool,
        stage: str = "Reading text...",
        *,
        preview_image: Any = None,
    ) -> None:
        """Show or hide the in-frame Fluent loading indicator (with optional new-capture preview)."""
        if not active:
            if not self._loading_active and self._loading_preview_pixmap is None:
                return
            self._stop_loading_state()
            self.update()
            return
        self._loading_active = True
        self._loading_stage = str(stage or "Reading text...")
        if preview_image is not None:
            from screen_translate.ui.windows.lens_overlay import pil_to_qpixmap

            self._loading_preview_pixmap = pil_to_qpixmap(preview_image)
        else:
            self._loading_preview_pixmap = None
        if not self._loading_timer.isActive():
            self._loading_timer.start()
        self.update()

    def update_loading_stage(self, stage: str) -> None:
        """Update the loading indicator label while an async capture task is in flight."""
        cleaned = str(stage or "").strip()
        if not self._loading_active or not cleaned or cleaned == self._loading_stage:
            return
        self._loading_stage = cleaned
        self.update()

    @pyqtSlot()
    def _on_loading_tick(self) -> None:
        if not self._loading_active or not self.isVisible():
            self._loading_timer.stop()
            return
        self._loading_angle = (self._loading_angle + 12) % 360
        self.update()

    def _draw_loading_overlay(
        self, painter: QPainter, outer: QRectF, radius: float
    ) -> None:
        """Paint optional captured-frame preview and a centered Fluent loading pill or subtle badge."""
        from screen_translate.ui.windows.lens_overlay import (
            draw_fluent_loading_pill,
            draw_subtle_loading_badge,
        )

        dark = isDarkTheme()
        if self.loading_indicator_style() == "compact":
            draw_subtle_loading_badge(
                painter,
                outer,
                angle=self._loading_angle,
                dark=dark,
                align_corner=True,
            )
            return

        if (
            self._loading_preview_pixmap is not None
            and not self._loading_preview_pixmap.isNull()
        ):
            painter.save()
            clip_path = QPainterPath()
            clip_path.addRoundedRect(outer, radius, radius)
            painter.setClipPath(clip_path)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            painter.drawPixmap(self.rect(), self._loading_preview_pixmap)
            scrim = QColor(12, 14, 18, 128) if dark else QColor(18, 22, 28, 92)
            painter.fillRect(self.rect(), scrim)
            painter.restore()

        draw_fluent_loading_pill(
            painter,
            QRectF(self.rect()),
            stage=self._loading_stage or "Reading text...",
            angle=self._loading_angle,
            font=self.font(),
            dark=dark,
        )

    def paintEvent(self, event: object) -> None:  # type: ignore[override]
        """Draw a subtle translucent overlay focused on a crisp boundary border."""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        fill_opacity = self.hover_opacity() if self._hovered else self.idle_opacity()
        fill_color = QColor(self.background_color())
        # Keep alpha >= 1 so Qt/OS still delivers hover & right-click hit-testing across the interior.
        fill_alpha = max(1, min(230, round(255 * fill_opacity)))
        fill_color.setAlpha(fill_alpha)

        outer = QRectF(
            1.5, 1.5, max(1.0, self.width() - 3.0), max(1.0, self.height() - 3.0)
        )
        radius = min(6.0, outer.width() / 4.0, outer.height() / 4.0)
        if self.has_lens_result():
            if self._lens_showing_translated and bool(
                self.controller.settings.get("lens_text_only_overlay", False)
            ):
                # Keep alpha >= 1 so Windows/Qt still hit-test the capture frame for hover/drag/dict.
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(0, 0, 0, 1))
                painter.drawRoundedRect(outer, radius, radius)
            active_pm = (
                self._lens_translated_pixmap
                if self._lens_showing_translated
                else self._lens_original_pixmap
            )
            if active_pm is not None and not active_pm.isNull():
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
                painter.drawPixmap(self.rect(), active_pm)
            if self._lens_selected_indices:
                accent_sel = QColor(themeColor())
                sel_fill = QColor(accent_sel)
                sel_fill.setAlpha(55)
                sel_border = QColor(accent_sel)
                sel_border.setAlpha(215)
                painter.setPen(QPen(sel_border, 1.5))
                painter.setBrush(sel_fill)
                for sel_rect in self._selected_lens_word_rects():
                    painter.drawRoundedRect(sel_rect, 3.0, 3.0)
            if self._lens_hover_word_rect is not None:
                y = min(float(self.height() - 2), self._lens_hover_word_rect.bottom())
                painter.setPen(QPen(QColor(56, 189, 248, 235), 2))
                painter.drawLine(
                    int(self._lens_hover_word_rect.left()),
                    int(y),
                    int(self._lens_hover_word_rect.right()),
                    int(y),
                )
            hold_rects = self._lens_hold_rects or (
                [self._lens_hold_rect] if self._lens_hold_rect is not None else []
            )
            if hold_rects and self._lens_hold_progress > 0.0:
                total_w = sum(r.width() for r in hold_rects)
                if total_w > 0.0:
                    accent = QColor(themeColor())
                    track_color = QColor(accent)
                    track_color.setAlpha(38)
                    fill_color = QColor(accent)
                    fill_color.setAlpha(115)
                    bar_color = QColor(accent)
                    bar_color.setAlpha(235)
                    painter.setPen(Qt.PenStyle.NoPen)
                    remaining = total_w * self._lens_hold_progress
                    for hrect in hold_rects:
                        painter.setBrush(track_color)
                        painter.drawRoundedRect(hrect, 3.0, 3.0)
                        if remaining > 0.0:
                            seg_w = min(hrect.width(), remaining)
                            fill_rect = QRectF(
                                hrect.left(),
                                hrect.top(),
                                seg_w,
                                hrect.height(),
                            )
                            painter.setBrush(fill_color)
                            painter.drawRoundedRect(fill_rect, 3.0, 3.0)
                            bar_rect = QRectF(
                                hrect.left(),
                                hrect.bottom() - 2.0,
                                seg_w,
                                2.0,
                            )
                            painter.setBrush(bar_color)
                            painter.drawRect(bar_rect)
                            remaining -= seg_w
        else:
            painter.setBrush(fill_color)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(outer, radius, radius)

        if self._loading_active:
            self._draw_loading_overlay(painter, outer, radius)

        border_opacity = self.border_opacity()
        if self._hovered and border_opacity > 0.0:
            border_opacity = min(1.0, border_opacity + 0.15)
        border_color = QColor(self.border_color())
        border_color.setAlpha(max(0, min(255, round(255 * border_opacity))))
        pen_width = 2.5 if self._hovered else 2.0
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(border_color, pen_width))
        painter.drawRoundedRect(outer, radius, radius)

        # Subtle corner brackets so the exact capture boundary stays unmistakable even at very low fill opacity
        corner_len = min(14.0, outer.width() / 4.0, outer.height() / 4.0)
        if corner_len >= 4.0:
            bracket_pen = QPen(border_color, pen_width + 0.8)
            painter.setPen(bracket_pen)
            left, top, right, bottom = (
                outer.left(),
                outer.top(),
                outer.right(),
                outer.bottom(),
            )
            painter.drawLine(
                QPoint(round(left), round(top)),
                QPoint(round(left + corner_len), round(top)),
            )
            painter.drawLine(
                QPoint(round(left), round(top)),
                QPoint(round(left), round(top + corner_len)),
            )
            painter.drawLine(
                QPoint(round(right), round(top)),
                QPoint(round(right - corner_len), round(top)),
            )
            painter.drawLine(
                QPoint(round(right), round(top)),
                QPoint(round(right), round(top + corner_len)),
            )
            painter.drawLine(
                QPoint(round(left), round(bottom)),
                QPoint(round(left + corner_len), round(bottom)),
            )
            painter.drawLine(
                QPoint(round(left), round(bottom)),
                QPoint(round(left), round(bottom - corner_len)),
            )
            painter.drawLine(
                QPoint(round(right), round(bottom)),
                QPoint(round(right - corner_len), round(bottom)),
            )
            painter.drawLine(
                QPoint(round(right), round(bottom)),
                QPoint(round(right), round(bottom - corner_len)),
            )

        if self._live_monitoring:
            show_live_badge = self.show_live_indicator()
            compact_badges = self.width() < 56 or self.height() < 28
            next_x = 7.0
            if show_live_badge:
                if compact_badges:
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(QColor(18, 22, 26, 120))
                    painter.drawEllipse(QRectF(4.0, 4.0, 10.0, 10.0))
                    painter.setBrush(QColor(34, 197, 94, 210))
                    painter.drawEllipse(QRectF(6.0, 6.0, 6.0, 6.0))
                    next_x = 18.0
                else:
                    pill_rect = QRectF(7.0, 7.0, 42.0, 14.0)
                    painter.setBrush(QColor(18, 22, 26, 72))
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.drawRoundedRect(pill_rect, 7.0, 7.0)
                    painter.setBrush(QColor(34, 197, 94, 48))
                    painter.drawEllipse(QRectF(10.5, 10.5, 7.0, 7.0))
                    painter.setBrush(QColor(34, 197, 94, 175))
                    painter.drawEllipse(QRectF(11.5, 11.5, 5.0, 5.0))
                    painter.setPen(QColor(245, 245, 248, 155))
                    font = QFont(self.font())
                    font.setPointSize(7)
                    font.setWeight(QFont.Weight.DemiBold)
                    painter.setFont(font)
                    painter.drawText(
                        QRectF(19.0, 7.0, 27.0, 14.0), Qt.AlignmentFlag.AlignCenter, "LIVE"
                    )
                    next_x = 54.0

            if (
                self.show_live_activity()
                and self._live_activity_text
                and self._live_activity_opacity > 0.01
                and self.height() >= 24
            ):
                alpha = max(0.0, min(1.0, self._live_activity_opacity))
                max_avail_w = float(self.width()) - next_x - 7.0
                if max_avail_w >= 34.0:
                    dot_rgb = {
                        "working": (56, 189, 248),
                        "info": (245, 158, 11),
                        "success": (34, 197, 94),
                        "error": (239, 68, 68),
                        "muted": (161, 161, 170),
                    }.get(self._live_activity_kind, (56, 189, 248))
                    act_font = QFont(self.font())
                    act_font.setPointSize(7)
                    act_font.setWeight(QFont.Weight.DemiBold)
                    painter.setFont(act_font)
                    fm = QFontMetricsF(act_font)
                    text_pad_left = 15.0
                    text_pad_right = 7.0
                    max_text_w = max(12.0, max_avail_w - text_pad_left - text_pad_right)
                    elided = fm.elidedText(
                        self._live_activity_text,
                        Qt.TextElideMode.ElideRight,
                        max_text_w,
                    )
                    text_w = fm.horizontalAdvance(elided)
                    act_w = min(max_avail_w, text_pad_left + text_w + text_pad_right)
                    act_rect = QRectF(next_x, 7.0, act_w, 14.0)
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(QColor(18, 22, 26, round(96 * alpha)))
                    painter.drawRoundedRect(act_rect, 7.0, 7.0)
                    r, g, b = dot_rgb
                    painter.setBrush(QColor(r, g, b, round(60 * alpha)))
                    painter.drawEllipse(QRectF(next_x + 3.5, 10.5, 7.0, 7.0))
                    painter.setBrush(QColor(r, g, b, round(215 * alpha)))
                    painter.drawEllipse(QRectF(next_x + 4.5, 11.5, 5.0, 5.0))
                    painter.setPen(QColor(245, 245, 248, round(195 * alpha)))
                    painter.drawText(
                        QRectF(
                            next_x + text_pad_left,
                            7.0,
                            max(1.0, act_w - text_pad_left - text_pad_right + 2.0),
                            14.0,
                        ),
                        Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                        elided,
                    )

    def _drag_press(self, event: QMouseEvent) -> None:
        if self.is_locked():
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = (
                event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            )
            self._btn_drag.setCursor(Qt.CursorShape.ClosedHandCursor)

    def _drag_move(self, event: QMouseEvent) -> None:
        if self.is_locked():
            return
        if self._drag_pos and event.buttons() == Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)

    def _drag_release(self, event: QMouseEvent) -> None:
        self._drag_pos = None
        self._btn_drag.setCursor(
            Qt.CursorShape.ForbiddenCursor if self.is_locked() else Qt.CursorShape.OpenHandCursor
        )
        if self._live_monitoring:
            self.reset_live_baseline(trigger_capture=True)

    # ------------------------------------------------------------------
    # Live Monitoring
    # ------------------------------------------------------------------

    def is_live_monitoring(self) -> bool:
        """Return True when automatic live region monitoring is enabled."""
        return self._live_monitoring

    def live_interval_ms(self) -> int:
        """Return live polling interval in milliseconds (300-10000)."""
        try:
            val = int(
                self.controller.settings.get("capture_window_live_interval_ms", 1000)
            )
        except TypeError, ValueError:
            val = 1000
        return max(300, min(10000, val))

    def show_live_indicator(self) -> bool:
        """Return whether the subtle LIVE indicator badge is shown while Live Monitoring is active."""
        return bool(
            self.controller.settings.get("capture_window_live_show_indicator", True)
        )

    def set_show_live_indicator(self, enabled: bool) -> None:
        """Persist and apply whether the subtle LIVE indicator badge is visible."""
        self.controller.settings.set(
            "capture_window_live_show_indicator", bool(enabled)
        )
        self.update()

    def show_live_activity(self) -> bool:
        """Return whether the auto-fading Live activity process pill is enabled."""
        return bool(
            self.controller.settings.get("capture_window_live_show_activity", True)
        )

    def set_show_live_activity(self, enabled: bool) -> None:
        """Persist and apply whether the auto-fading Live activity process pill is shown."""
        flag = bool(enabled)
        self.controller.settings.set("capture_window_live_show_activity", flag)
        if not flag:
            self._clear_live_activity()
        else:
            self.update(QRect(0, 0, self.width(), 30))

    def _set_live_activity(
        self,
        text: str,
        *,
        kind: str = "info",
        active: bool = False,
        hold_ms: int = 2400,
    ) -> None:
        """Show a transient or active live-monitoring status pill that auto-fades when idle."""
        if not self._live_monitoring:
            self._clear_live_activity()
            return
        self._live_activity_hold_timer.stop()
        self._live_activity_fade_timer.stop()
        self._live_activity_text = str(text or "").strip()
        self._live_activity_kind = kind
        self._live_activity_active = bool(active)
        self._live_activity_opacity = 1.0 if self._live_activity_text else 0.0
        if self._live_activity_text and not self._live_activity_active:
            self._live_activity_hold_timer.start(max(200, int(hold_ms)))
        if self.show_live_activity():
            self.update(QRect(0, 0, self.width(), 30))

    def _clear_live_activity(self) -> None:
        """Stop live-activity timers and hide the status pill immediately."""
        if hasattr(self, "_live_activity_hold_timer"):
            self._live_activity_hold_timer.stop()
        if hasattr(self, "_live_activity_fade_timer"):
            self._live_activity_fade_timer.stop()
        had_visible = bool(getattr(self, "_live_activity_opacity", 0.0) > 0.0)
        self._live_activity_text = ""
        self._live_activity_active = False
        self._live_activity_opacity = 0.0
        if had_visible:
            self.update(QRect(0, 0, self.width(), 30))

    def _start_live_activity_fade(self) -> None:
        if not self._live_monitoring or self._live_activity_active or self._live_activity_opacity <= 0.0:
            return
        self._live_activity_fade_timer.start()

    def _on_live_activity_fade_tick(self) -> None:
        if not self._live_monitoring or self._live_activity_active:
            self._live_activity_fade_timer.stop()
            return
        self._live_activity_opacity = max(0.0, self._live_activity_opacity - 0.065)
        if self._live_activity_opacity <= 0.0:
            self._live_activity_text = ""
            self._live_activity_fade_timer.stop()
        if self.show_live_activity():
            self.update(QRect(0, 0, self.width(), 30))

    def is_locked(self) -> bool:
        """Return whether moving and resizing the capture frame is locked."""
        return bool(self.controller.settings.get("capture_window_locked", False))

    def set_locked(self, locked: bool) -> None:
        """Persist and apply position/size lock for the Capture Window frame."""
        flag = bool(locked)
        self.controller.settings.set("capture_window_locked", flag)
        if flag:
            self._drag_pos = None
            self._resize_edges = Qt.Edge(0)
            self._resize_origin = None
            self._resize_start_geo = None
            self.unsetCursor()
        if hasattr(self, "_btn_lock"):
            self._btn_lock.blockSignals(True)
            self._btn_lock.setChecked(flag)
            self._btn_lock.blockSignals(False)
            self._refresh_lock_button_icon(flag)
        self._update_controls_visibility()
        self.update()

    def is_click_through(self) -> bool:
        """Return whether the capture frame passes mouse clicks through to windows behind it."""
        return bool(self.controller.settings.get("capture_window_click_through", False))

    def set_click_through(self, enabled: bool) -> None:
        """Persist and apply mouse click-through for the Capture Window frame."""
        flag = bool(enabled)
        self.controller.settings.set("capture_window_click_through", flag)
        if hasattr(self, "_btn_click_through"):
            self._btn_click_through.blockSignals(True)
            self._btn_click_through.setChecked(flag)
            self._btn_click_through.blockSignals(False)
            self._refresh_click_through_button_icon(flag)
        self._apply_click_through()
        self._update_controls_visibility()
        self.update()

    def _apply_click_through(self) -> None:
        enabled = self.is_click_through()
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, enabled)
        if sys.platform == "win32":
            _set_win32_click_through(self, enabled)
            return
        cur_flag = bool(self.windowFlags() & Qt.WindowType.WindowTransparentForInput)
        if cur_flag != enabled:
            was_visible = self.isVisible()
            self.setWindowFlag(Qt.WindowType.WindowTransparentForInput, enabled)
            if was_visible:
                self.show()

    def exclude_from_capture_enabled(self) -> bool:
        """Return whether Capture Window excludes itself from OS screen captures during live mode."""
        return bool(
            self.controller.settings.get("capture_window_exclude_from_capture", True)
        )

    def set_exclude_from_capture_enabled(self, enabled: bool) -> None:
        """Persist and apply Windows capture-exclusion during Live Monitoring."""
        self.controller.settings.set(
            "capture_window_exclude_from_capture", bool(enabled)
        )
        self._sync_capture_exclusion()

    def set_live_interval_ms(self, interval_ms: int) -> None:
        """Persist and apply a new live polling interval."""
        clamped = max(300, min(10000, int(interval_ms)))
        self.controller.settings.set("capture_window_live_interval_ms", clamped)
        if self._live_monitoring:
            self._live_timer.setInterval(clamped)
        self._sync_live_buttons()

    def live_threshold_pct(self) -> float:
        """Return minimum pixel change percentage (1-50) required to trigger capture."""
        try:
            val = float(
                self.controller.settings.get("capture_window_live_threshold_pct", 1)
            )
        except TypeError, ValueError:
            val = 1.0
        return max(1.0, min(50.0, val))

    def live_pixel_delta(self) -> int:
        """Return per-pixel brightness delta (8-80) required before counting as changed."""
        try:
            val = int(
                self.controller.settings.get("capture_window_live_pixel_delta", 18)
            )
        except TypeError, ValueError:
            val = 18
        return max(8, min(80, val))

    def set_live_sensitivity(self, threshold_pct: int, pixel_delta: int) -> None:
        """Persist live monitoring sensitivity and clear pending confirmation."""
        pct = max(1, min(50, int(threshold_pct)))
        delta = max(8, min(80, int(pixel_delta)))
        self.controller.settings.set("capture_window_live_threshold_pct", pct)
        self.controller.settings.set("capture_window_live_pixel_delta", delta)
        self._live_pending_sig = None
        logger.debug("Live sensitivity updated: threshold=%d%% pixel_delta=%d", pct, delta)

    def live_output_mode(self) -> str:
        """Return the action run on live change: ``translate``, ``lens``, or ``ocr_only``."""
        raw = str(
            self.controller.settings.get("capture_window_live_output_mode", "translate")
        ).strip()
        return raw if raw in {"translate", "lens", "ocr_only"} else "translate"

    def set_live_output_mode(self, mode: str) -> None:
        """Persist a new live monitoring output mode and refresh active baseline."""
        cleaned = mode if mode in {"translate", "lens", "ocr_only"} else "translate"
        self.controller.settings.set("capture_window_live_output_mode", cleaned)
        logger.info("Live monitoring output mode changed to %s", cleaned)
        self._sync_live_buttons()
        if self._live_monitoring:
            if cleaned != "lens" and self.has_lens_result():
                self.clear_lens_result()
            self.reset_live_baseline(trigger_capture=True)

    def reset_live_baseline(self, *, trigger_capture: bool = False) -> None:
        """Reset stored visual/text baselines so the next check starts fresh."""
        self._live_last_probe_sig = None
        self._live_pending_sig = None
        self._live_needs_probe_baseline = not trigger_capture
        self._live_force_capture = trigger_capture
        self._live_cooldown_until = 0.0
        if hasattr(self.controller, "_last_live_ocr_text"):
            self.controller._last_live_ocr_text = ""

    def _wait_for_compositor_hide(self) -> None:
        """Let the OS window compositor finish hiding the overlay before screen grab."""
        QApplication.processEvents()
        if QGuiApplication.platformName() not in {"offscreen", "minimal"}:
            time.sleep(0.04)
            QApplication.processEvents()

    def hide_for_internal_capture(self) -> None:
        """Hide temporarily without stopping active live monitoring."""
        self._capturing_live_hide = True
        try:
            self._controls_bar.hide()
            self.hide()
        finally:
            self._capturing_live_hide = False

    def _show_overlay_preserving_focus(self, *, activate: bool) -> None:
        if not activate:
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.show()
        self.raise_()
        if activate:
            self.activateWindow()
        else:
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, False)
        if hasattr(self.controller, "raise_detached_windows"):
            self.controller.raise_detached_windows()

    def _sync_live_buttons(self) -> None:
        if not hasattr(self, "_btn_live"):
            return
        cur_mode = self.live_output_mode()
        is_lens = cur_mode == "lens"
        ocr_only = (
            hasattr(self, "chk_no_translation") and self.chk_no_translation.isChecked()
        )
        mode_name = "Lens Overlay" if is_lens else "Capture & Translate"

        if hasattr(self, "_btn_mode_lens") and hasattr(self, "_btn_mode_capture"):
            self._btn_mode_lens.blockSignals(True)
            self._btn_mode_lens.setChecked(is_lens)
            self._btn_mode_lens.setIcon(
                load_primary_qta_icon("mdi6.google-lens")
                if is_lens
                else load_qta_icon("mdi6.google-lens")
            )
            self._btn_mode_lens.blockSignals(False)

            self._btn_mode_capture.blockSignals(True)
            self._btn_mode_capture.setChecked(not is_lens)
            self._btn_mode_capture.setIcon(
                load_primary_qta_icon("mdi6.camera-outline")
                if not is_lens
                else load_qta_icon("mdi6.camera-outline")
            )
            self._btn_mode_capture.blockSignals(False)

            self._btn_mode_lens_icon.blockSignals(True)
            self._btn_mode_lens_icon.setChecked(is_lens)
            self._btn_mode_lens_icon.setIcon(
                load_primary_qta_icon("mdi6.google-lens")
                if is_lens
                else load_qta_icon("mdi6.google-lens")
            )
            self._btn_mode_lens_icon.blockSignals(False)

            self._btn_mode_capture_icon.blockSignals(True)
            self._btn_mode_capture_icon.setChecked(not is_lens)
            self._btn_mode_capture_icon.setIcon(
                load_primary_qta_icon("mdi6.camera-outline")
                if not is_lens
                else load_qta_icon("mdi6.camera-outline")
            )
            self._btn_mode_capture_icon.blockSignals(False)

        trigger_live_qss = """
        PushButton {
            border: 1px solid rgba(34, 197, 94, 0.85);
            background-color: rgba(34, 197, 94, 0.22);
            border-radius: 6px;
        }
        """
        tool_live_qss = """
        ToolButton, ToggleToolButton {
            border: 1px solid rgba(34, 197, 94, 0.85);
            background-color: rgba(34, 197, 94, 0.22);
            border-radius: 6px;
        }
        """
        if hasattr(self, "_btn_capture_trigger"):
            reason = self.controller.capture_unavailable_reason()
            if self._live_monitoring:
                action_label = "Live · Stop"
                action_ico = load_colored_qta_icon("mdi6.stop-circle-outline", "#22c55e")
                action_tip = reason or f"Live monitoring is active ({mode_name}) — click to stop"
                setCustomStyleSheet(self._btn_capture_trigger, trigger_live_qss, trigger_live_qss)
                setCustomStyleSheet(self._btn_capture_trigger_icon, tool_live_qss, tool_live_qss)
            else:
                custom_trigger_label = self._toolbar_label("capture_trigger", "Translate")
                if ocr_only and custom_trigger_label == "Translate":
                    action_label = "Read OCR"
                else:
                    action_label = custom_trigger_label
                custom_trigger_ico = self._toolbar_icon_name("capture_trigger", "")
                if custom_trigger_ico and custom_trigger_ico != "mdi6.play-outline":
                    action_ico = load_qta_icon(custom_trigger_ico)
                else:
                    action_ico = load_qta_icon(
                        "mdi6.google-lens" if is_lens else "mdi6.camera-outline"
                    )
                if self._live_armed:
                    action_tip = reason or f"Run {mode_name} and start Live monitoring"
                else:
                    action_tip = reason or f"Run {mode_name} once"
                setCustomStyleSheet(self._btn_capture_trigger, "", "")
                setCustomStyleSheet(self._btn_capture_trigger_icon, "", "")
            self._btn_capture_trigger.setText(action_label)
            self._btn_capture_trigger.setIcon(action_ico)
            self._btn_capture_trigger.setToolTip(action_tip)
            self._btn_capture_trigger.adjustSize()
            self._btn_capture_trigger_icon.setIcon(action_ico)
            self._btn_capture_trigger_icon.setToolTip(action_tip)
            if not self._live_monitoring:
                trig_cfg = self._toolbar_builtin_cfg.get("capture_trigger")
                ico_str = self._toolbar_icon_name(
                    "capture_trigger",
                    "mdi6.google-lens" if is_lens else "mdi6.camera-outline",
                )
                self._apply_toolbar_widget_style(self._btn_capture_trigger, trig_cfg, ico_str)
                self._apply_toolbar_widget_style(self._btn_capture_trigger_icon, trig_cfg, ico_str)

        is_live_checked = self._live_armed or self._live_monitoring
        if self._live_monitoring:
            tip = f"Live monitoring is ON ({mode_name}) — switch off to stop"
            live_ico = load_colored_qta_icon("mdi6.radar", "#22c55e")
        elif self._live_armed:
            tip = f"Live monitoring armed ({mode_name}) — press Translate to start"
            live_ico = load_primary_qta_icon("mdi6.radar")
        else:
            tip = "Live monitoring: click to arm (starts when you press Translate)"
            live_ico = load_qta_icon("mdi6.radar")
        self._btn_live.blockSignals(True)
        self._btn_live.setChecked(is_live_checked)
        self._btn_live.setIcon(live_ico)
        setCustomStyleSheet(
            self._btn_live,
            tool_live_qss if self._live_monitoring else "",
            tool_live_qss if self._live_monitoring else "",
        )
        self._btn_live.setToolTip(tip)
        self._btn_live.blockSignals(False)
        if hasattr(self, "_controls_bar") and self._controls_bar.isVisible():
            self._position_controls_bar()

    def is_live_armed(self) -> bool:
        """Return True when Live mode is armed to start on the next Translate trigger."""
        return self._live_armed

    def _on_capture_trigger_clicked(self) -> None:
        tctx = self._toolbar_task_settings("capture_trigger")
        if self._live_monitoring:
            self.set_live_monitoring(False)
        elif self._live_armed:
            self.set_live_monitoring(True)
            self._live_job_in_flight = True
            self._live_job_started_at = time.monotonic()
            self._set_live_activity("Capturing…", kind="working", active=True)
            self.trigger_capture(task_context=tctx)
        else:
            self.trigger_capture(task_context=tctx)

    def _on_live_button_toggled(self, checked: bool) -> None:
        if checked:
            reason = self.controller.capture_unavailable_reason()
            is_busy_only = bool(
                reason and getattr(getattr(self.controller, "ocr", None), "busy", False)
            )
            if reason and not is_busy_only:
                self._live_armed = False
                self._sync_live_buttons()
                return
            self._live_armed = True
            self._sync_live_buttons()
        else:
            self._live_armed = False
            if self._live_monitoring:
                self.set_live_monitoring(False)
            else:
                self._sync_live_buttons()

    def set_live_monitoring(self, enabled: bool) -> None:
        """Enable or disable live screen-change monitoring for the capture region."""
        flag = bool(enabled)
        if flag == self._live_monitoring:
            self._sync_live_buttons()
            return
        if flag:
            reason = self.controller.capture_unavailable_reason()
            is_busy_only = bool(
                reason and getattr(getattr(self.controller, "ocr", None), "busy", False)
            )
            if reason and not is_busy_only:
                self._live_monitoring = False
                self._sync_live_buttons()
                return
            self._live_monitoring = True
            self._live_armed = True
            self._live_job_in_flight = False
            self._live_controller_busy = False
            self._live_last_probe_sig = None
            self._live_pending_sig = None
            self._live_needs_probe_baseline = True
            self._live_force_capture = False
            self._live_cooldown_until = 0.0
            if hasattr(self.controller, "_last_live_ocr_text"):
                self.controller._last_live_ocr_text = ""
            self._sync_live_buttons()
            self._set_live_activity("Monitoring", kind="success", active=False, hold_ms=2200)
            interval_ms = self.live_interval_ms()
            logger.info(
                "Live monitoring started: mode=%s interval=%dms threshold=%.1f%% pixel_delta=%d",
                self.live_output_mode(),
                interval_ms,
                self.live_threshold_pct(),
                self.live_pixel_delta(),
            )
            self._live_timer.start(interval_ms)
        else:
            self._live_monitoring = False
            self._live_timer.stop()
            self._live_job_in_flight = False
            self._live_controller_busy = False
            self._live_last_probe_sig = None
            self._live_pending_sig = None
            self._live_needs_probe_baseline = False
            self._live_force_capture = False
            self._live_cooldown_until = 0.0
            self._clear_live_activity()
            if hasattr(self.controller, "_last_live_ocr_text"):
                self.controller._last_live_ocr_text = ""
            self._sync_live_buttons()
            logger.info("Live monitoring stopped")
        self._sync_capture_exclusion()
        self.update()

    @pyqtSlot()
    def _on_live_pipeline_busy(self) -> None:
        self._live_controller_busy = True

    @pyqtSlot()
    def _on_live_pipeline_idle(self) -> None:
        self._live_controller_busy = False
        QTimer.singleShot(0, self._finalize_live_cycle)

    @pyqtSlot()
    def _on_live_ocr_started(self) -> None:
        if not self._live_monitoring:
            return
        eff_ocr = (
            self.controller.active_ocr_backend_name()
            if hasattr(self.controller, "active_ocr_backend_name")
            else str(self.controller.settings.get("ocr_backend", "Tesseract"))
        )
        is_vision_fn = getattr(self.controller, "is_vision_ocr_engine", None)
        is_vision = bool(is_vision_fn(eff_ocr)) if callable(is_vision_fn) else False
        self._set_live_activity(
            "Translating…" if is_vision else "Reading text…",
            kind="working",
            active=True,
        )

    @pyqtSlot(str)
    def _on_live_ocr_completed(self, _text: str) -> None:
        if not self._live_monitoring:
            return
        if not getattr(self.controller, "_last_ocr_will_translate", False):
            self._set_live_activity("Updated", kind="success", active=False, hold_ms=2400)

    @pyqtSlot(str)
    def _on_live_ocr_failed(self, _error: str) -> None:
        if self._live_monitoring:
            self._set_live_activity("OCR failed", kind="error", active=False, hold_ms=3200)

    @pyqtSlot()
    def _on_live_translation_started(self) -> None:
        if self._live_monitoring:
            self._set_live_activity("Translating…", kind="working", active=True)

    @pyqtSlot(str)
    def _on_live_translation_completed(self, _text: str) -> None:
        if self._live_monitoring:
            self._set_live_activity("Updated", kind="success", active=False, hold_ms=2400)

    @pyqtSlot(str)
    def _on_live_translation_failed(self, _error: str) -> None:
        if self._live_monitoring:
            self._set_live_activity("Translation failed", kind="error", active=False, hold_ms=3200)

    @pyqtSlot(str, str)
    def _on_live_lens_completed(self, _orig: str, _trans: str) -> None:
        if self._live_monitoring:
            self._set_live_activity("Updated", kind="success", active=False, hold_ms=2400)

    def _finalize_live_cycle(self) -> None:
        if self._live_controller_busy or getattr(
            getattr(self.controller, "ocr", None), "busy", False
        ):
            return
        self._live_job_in_flight = False
        if self._live_monitoring:
            self._live_pending_sig = None
            if self._live_last_probe_sig is None:
                self._live_needs_probe_baseline = True
            if self._live_activity_active:
                self._set_live_activity("No text change", kind="muted", active=False, hold_ms=1800)
            if QGuiApplication.platformName() not in {"offscreen", "minimal"}:
                self._live_cooldown_until = time.monotonic() + 0.35

    def _live_task_context(self, output_mode: str) -> dict[str, Any]:
        show_query = output_mode != "lens" and bool(
            self.controller.settings.get("show_query_window_after_capture", True)
        )
        show_result = (
            output_mode == "translate"
            and not self.controller.is_translation_disabled()
            and bool(
                self.controller.settings.get("show_result_window_after_capture", True)
            )
        )
        return {
            "live_monitoring": True,
            "override_visibility": True,
            "hide_main_on_capture": "no",
            "restore_main_after": "no",
            "hide_query_on_capture": "no",
            "hide_result_on_capture": "no",
            "update_main_window": "yes",
            "show_query_after": "yes" if show_query else "no",
            "show_result_after": "yes" if show_result else "no",
        }

    def _trigger_live_capture(self) -> None:
        mode = self.live_output_mode()
        self._live_job_in_flight = True
        self._live_job_started_at = time.monotonic()
        self._set_live_activity("Capturing…", kind="working", active=True)
        self.trigger_capture(
            lens=(mode == "lens"),
            after_action=mode,
            task_context=self._live_task_context(mode),
            live=True,
        )

    def _is_live_paused_by_interaction(self) -> bool:
        """Return True while the user is actively interacting with the overlay or toolbar."""
        if (
            self._drag_pos is not None
            or self._resize_edges != Qt.Edge(0)
            or self._menu_open
            or self._has_open_combo_menu()
            or self._lens_hold_timer.isActive()
            or getattr(self.controller, "_capture_region_selecting", False)
        ):
            return True
        if (
            self._controls_bar.isVisible()
            and self._controls_bar.frameGeometry().contains(QCursor.pos())
        ):
            return True
        if self._hovered and not self._excluded_from_capture and not self.is_click_through():
            return True
        return False

    def _on_live_tick(self) -> None:
        if not self._live_monitoring or not self.isVisible() or self.isMinimized():
            return
        if self._is_live_paused_by_interaction():
            if not self._excluded_from_capture:
                self._live_needs_probe_baseline = True
            return
        if self._live_job_in_flight:
            if (time.monotonic() - self._live_job_started_at) < 30.0:
                return
            self._live_job_in_flight = False
        if getattr(getattr(self.controller, "ocr", None), "busy", False):
            return
        if time.monotonic() < self._live_cooldown_until:
            return

        reason = self.controller.capture_unavailable_reason()
        if reason:
            self.set_live_monitoring(False)
            return

        if self._live_force_capture:
            self._live_force_capture = False
            self._trigger_live_capture()
            return

        capture_rect = self._compute_capture_rect(allow_selector=False)
        if capture_rect is None or capture_rect.isEmpty():
            return

        is_virtual = (
            str(self.controller.settings.get("capture_mode", "Floating Window"))
            == "Virtual Overlay"
        )
        need_hide = (not self._excluded_from_capture) and (
            self.has_lens_result() or (not is_virtual and self.idle_opacity() >= 0.45)
        )
        probe_rect = capture_rect
        if (
            not self._excluded_from_capture
            and not need_hide
            and not is_virtual
            and probe_rect.width() > 32
            and probe_rect.height() > 32
        ):
            probe_rect = probe_rect.adjusted(4, 4, -4, -4)
        screen = (
            QApplication.screenAt(probe_rect.center()) or QApplication.primaryScreen()
        )
        if screen is None:
            return

        was_visible = self.isVisible()
        if need_hide and was_visible:
            self.hide_for_internal_capture()
            self._wait_for_compositor_hide()
        try:
            probe_img = capture_rect_image(
                probe_rect,
                screen,
                keep_full_image=False,
                backend=str(self.controller.settings.get("capture_backend", "Auto")),
                run_id=None,
            )
        finally:
            if need_hide and was_visible and self._live_monitoring:
                self._show_overlay_preserving_focus(activate=False)

        if probe_img is None:
            return
        sig = compute_frame_signature(probe_img)
        if not frame_has_content(probe_img):
            was_pending = self._live_pending_sig is not None
            self._live_last_probe_sig = sig
            self._live_pending_sig = None
            self._live_needs_probe_baseline = False
            if was_pending and self._live_activity_active:
                self._set_live_activity("Cleared", kind="muted", active=False, hold_ms=1400)
            if self.has_lens_result():
                self.clear_lens_result()
            if hasattr(self.controller, "_last_live_ocr_text"):
                self.controller._last_live_ocr_text = ""
            return
        if self._live_needs_probe_baseline or self._live_last_probe_sig is None:
            self._live_last_probe_sig = sig
            self._live_pending_sig = None
            self._live_needs_probe_baseline = False
            return

        threshold = self.live_threshold_pct()
        pixel_delta = self.live_pixel_delta()
        diff_pct = frame_changed_percent(
            self._live_last_probe_sig,
            sig,
            pixel_delta=pixel_delta,
        )
        if diff_pct < threshold:
            if self._live_pending_sig is not None and self._live_activity_active:
                self._live_activity_active = False
                self._live_activity_hold_timer.start(600)
            self._live_pending_sig = None
            return

        logger.debug(
            "Live probe: diff=%.2f%% (threshold=%.1f%%, pixel_delta=%d, pending=%s)",
            diff_pct,
            threshold,
            pixel_delta,
            self._live_pending_sig is not None,
        )

        # Require 2 consecutive changed ticks to settle before triggering OCR
        if self._live_pending_sig is None:
            self._live_pending_sig = sig
            self._set_live_activity("Change detected", kind="info", active=True)
            return

        pending_diff = frame_changed_percent(
            self._live_pending_sig,
            sig,
            pixel_delta=pixel_delta,
        )
        if pending_diff >= threshold:
            self._live_pending_sig = sig
            self._set_live_activity("Change detected", kind="info", active=True)
            return

        self._live_last_probe_sig = sig
        self._live_pending_sig = None
        self._trigger_live_capture()

    def _compute_capture_rect(self, *, allow_selector: bool = True) -> QRect | None:
        """Compute the global screen capture rectangle using current mode and offsets."""
        geo = self.geometry()
        global_top_left = self.mapToGlobal(QPoint(0, 0))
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
                if allow_selector:
                    logger.info(
                        "No virtual capture region is set yet; opening selector."
                    )
                    self._open_virtual_region_selector()
                return None
            return QRect(
                stored_rect.x() + sx,
                stored_rect.y() + sy,
                max(1, stored_rect.width() + sw),
                max(1, stored_rect.height() + sh),
            )
        return QRect(
            global_top_left.x() + sx,
            global_top_left.y() + sy,
            max(1, geo.width() + sw),
            max(1, geo.height() + sh),
        )

    @pyqtSlot()
    @pyqtSlot(bool)
    def trigger_capture(
        self,
        lens: bool | None = None,
        after_action: str | None = None,
        task_context: dict[str, Any] | None = None,
        live: bool = False,
    ) -> None:
        """Grab the screen region beneath this window and start OCR."""

        use_lens = (self.live_output_mode() == "lens") if lens is None else bool(lens)
        if (
            not (task_context and task_context.get("ocr_engine"))
            and self.controller.capture_unavailable_reason()
        ):
            if live:
                self._live_job_in_flight = False
            return
        self._sync_mode_ui()
        geo = self.geometry()
        global_top_left = self.mapToGlobal(QPoint(0, 0))
        frame_top_left = self.frameGeometry().topLeft()
        was_visible = self.isVisible()
        should_hide = was_visible and not self._excluded_from_capture
        if should_hide:
            self.hide_for_internal_capture()
            self._wait_for_compositor_hide()

        capture_mode = str(
            self.controller.settings.get("capture_mode", "Floating Window")
        )
        capture_rect = self._compute_capture_rect(allow_selector=not live)
        if capture_rect is None:
            if should_hide:
                self._show_overlay_preserving_focus(activate=not live)
            if live:
                self._live_job_in_flight = False
            return
        screen = (
            QApplication.screenAt(capture_rect.center()) or QApplication.primaryScreen()
        )
        save_full_image = (not live) and bool(
            self.controller.settings.get("keep_image", True)
        )
        should_save_cropped_image = (not live) and bool(
            self.controller.settings.get("save_cropped_image", False)
        )
        sx: int = int(self.controller.settings.get("offSetX", 0))
        sy: int = int(self.controller.settings.get("offSetY", 0))
        sw: int = int(self.controller.settings.get("offSetW", 0))
        sh: int = int(self.controller.settings.get("offSetH", 0))
        stored_region = self.controller.get_capture_region()
        logger.debug(
            "Capture trigger: mode=%s live=%s window_geo=%s mapToGlobal=%s frame_top_left=%s stored_region=%s offsets=(%d,%d,%d,%d) capture_rect=%s screen=%s",
            capture_mode,
            live,
            geo.getRect(),
            (global_top_left.x(), global_top_left.y()),
            (frame_top_left.x(), frame_top_left.y()),
            stored_region.getRect() if stored_region is not None else None,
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
                run_id=None if live else run_id,
            )
            if pil_img is not None:
                if self._live_monitoring:
                    self._seed_live_baseline_from_capture(pil_img, capture_mode=capture_mode)
                if live and not frame_has_content(pil_img):
                    self._live_job_in_flight = False
                    self._set_live_activity("No text", kind="muted", active=False, hold_ms=1600)
                    if self.has_lens_result():
                        self.clear_lens_result()
                    if hasattr(self.controller, "_last_live_ocr_text"):
                        self.controller._last_live_ocr_text = ""
                else:
                    if should_save_cropped_image:
                        save_cropped_image(
                            pil_img,
                            run_id=run_id,
                            tag="capture_cropped",
                            source="capture-window",
                        )
                    if use_lens or after_action == "lens":
                        if not live:
                            if self.has_lens_result():
                                self.clear_lens_result()
                            if self.loading_indicator_enabled():
                                ocr_ov = str(task_context.get("ocr_engine") or "") if task_context else ""
                                eff_ocr = ocr_ov or (
                                    self.controller.active_ocr_backend_name()
                                    if hasattr(self.controller, "active_ocr_backend_name")
                                    else str(self.controller.settings.get("ocr_backend", "Tesseract"))
                                )
                                is_vision_fn = getattr(self.controller, "is_vision_ocr_engine", None)
                                is_vision = bool(is_vision_fn(eff_ocr)) if callable(is_vision_fn) else False
                                if hasattr(self.controller, "set_capture_loading_source"):
                                    self.controller.set_capture_loading_source("capture_window")
                                use_compact = self.loading_indicator_style() == "compact"
                                self.set_loading(
                                    True,
                                    "Translating..." if is_vision else "Reading text...",
                                    preview_image=None if use_compact else pil_img,
                                )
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
                            if task_context
                            and task_context.get("override_after_capture")
                            else (after_action or "translate")
                        )
                        if not live:
                            if self.has_lens_result():
                                self.clear_lens_result()
                            if (
                                action in {"translate", "ocr_only", "grab_result"}
                                and self.loading_indicator_enabled()
                            ):
                                ocr_ov = str(task_context.get("ocr_engine") or "") if task_context else ""
                                eff_ocr = ocr_ov or (
                                    self.controller.active_ocr_backend_name()
                                    if hasattr(self.controller, "active_ocr_backend_name")
                                    else str(self.controller.settings.get("ocr_backend", "Tesseract"))
                                )
                                is_vision_fn = getattr(self.controller, "is_vision_ocr_engine", None)
                                is_vision = bool(is_vision_fn(eff_ocr)) if callable(is_vision_fn) else False
                                if hasattr(self.controller, "set_capture_loading_source"):
                                    self.controller.set_capture_loading_source("capture_window")
                                self.set_loading(
                                    True,
                                    "Translating..." if (is_vision and action != "ocr_only") else "Reading text...",
                                )
                        self.controller.execute_snip_action(
                            action,
                            pil_img,
                            anchor_rect=capture_rect,
                            run_id=run_id,
                            task_context=task_context,
                        )
                    if (
                        self._live_job_in_flight
                        and not self._live_controller_busy
                        and not getattr(getattr(self.controller, "ocr", None), "busy", False)
                    ):
                        self._live_job_in_flight = False
                        if self._live_monitoring and self._live_activity_active:
                            self._live_activity_active = False
                            self._live_activity_hold_timer.start(800)
            else:
                if live or self._live_job_in_flight:
                    self._live_job_in_flight = False
                logger.error(
                    "Screen capture failed for rect %s. This can happen on Linux/Wayland when "
                    "the compositor blocks direct screen grabs and no fallback backend succeeds.",
                    capture_rect.getRect(),
                )
        elif live or self._live_job_in_flight:
            self._live_job_in_flight = False

        if should_hide:
            self._show_overlay_preserving_focus(activate=not live)

    def _seed_live_baseline_from_capture(self, pil_img: Any, *, capture_mode: str) -> None:
        """Seed the live change baseline directly from a freshly captured image."""
        is_virtual = capture_mode == "Virtual Overlay"
        need_hide = (not self._excluded_from_capture) and (
            self.has_lens_result() or (not is_virtual and self.idle_opacity() >= 0.45)
        )
        probe_img = pil_img
        if (
            not self._excluded_from_capture
            and not need_hide
            and not is_virtual
            and getattr(pil_img, "width", 0) > 32
            and getattr(pil_img, "height", 0) > 32
        ):
            probe_img = pil_img.crop((4, 4, pil_img.width - 4, pil_img.height - 4))
        self._live_last_probe_sig = compute_frame_signature(probe_img)
        self._live_pending_sig = None
        self._live_needs_probe_baseline = False

    @pyqtSlot(bool)
    def _toggle_topmost(self, checked: bool) -> None:
        self.set_always_on_top(checked)

    def show_controls_on_hover(self) -> bool:
        """Return whether action controls appear when hovering over the capture window."""
        return bool(
            self.controller.settings.get("capture_window_show_controls_on_hover", True)
        )

    def set_show_controls_on_hover(self, enabled: bool) -> None:
        """Persist and apply hover-control visibility."""
        self.controller.settings.set(
            "capture_window_show_controls_on_hover", bool(enabled)
        )
        self._update_controls_visibility()
        self.update()

    def idle_opacity(self) -> float:
        """Return background fill opacity when not hovered (0.0-1.0)."""
        return min(
            1.0,
            max(
                0.0,
                float(
                    self.controller.settings.get("capture_window_idle_opacity", 0.08)
                ),
            ),
        )

    def set_idle_opacity(self, opacity: float) -> None:
        """Persist and apply idle background fill opacity."""
        val = min(1.0, max(0.0, float(opacity)))
        self.controller.settings.set("capture_window_idle_opacity", round(val, 2))
        self._update_controls_visibility()
        self.update()

    def hover_opacity(self) -> float:
        """Return background fill opacity when hovered (0.0-1.0)."""
        return min(
            1.0,
            max(
                0.0,
                float(
                    self.controller.settings.get("capture_window_hover_opacity", 0.35)
                ),
            ),
        )

    def set_hover_opacity(self, opacity: float) -> None:
        """Persist and apply hover background fill opacity."""
        val = min(1.0, max(0.0, float(opacity)))
        self.controller.settings.set("capture_window_hover_opacity", round(val, 2))
        self._update_controls_visibility()
        self.update()

    def border_opacity(self) -> float:
        """Return border opacity (0.0-1.0)."""
        return min(
            1.0,
            max(
                0.0,
                float(
                    self.controller.settings.get("capture_window_border_opacity", 0.85)
                ),
            ),
        )

    def set_border_opacity(self, opacity: float) -> None:
        """Persist and apply border opacity."""
        val = min(1.0, max(0.0, float(opacity)))
        self.controller.settings.set("capture_window_border_opacity", round(val, 2))
        self.update()

    def border_color(self) -> str:
        """Return the configured capture border color."""
        return str(
            self.controller.settings.get("capture_window_border_color", "#38bdf8")
        )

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
        chosen = QColorDialog.getColor(
            current, self, "Choose Capture Window Border Color"
        )
        if chosen.isValid():
            self.set_border_color(chosen.name())

    def _pick_bg_color(self) -> None:
        current = QColor(self.background_color())
        chosen = QColorDialog.getColor(
            current, self, "Choose Capture Window Background Color"
        )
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
        reason = self.controller.capture_unavailable_reason()
        region_tip = reason or (
            "Select persistent virtual capture region"
            if is_virtual
            else "Draw a region on screen to move & resize this capture window"
        )
        self._btn_set_region.setToolTip(region_tip)
        self._btn_set_region_icon.setToolTip(region_tip)

    def _open_virtual_region_selector(self) -> None:
        """Open the persistent virtual region selector."""
        self.controller.start_capture_region_selection()

    def show_and_raise(self) -> None:
        """Show and bring to front."""
        self._sync_mode_ui()
        self.show()
        self.raise_()
        self.activateWindow()
