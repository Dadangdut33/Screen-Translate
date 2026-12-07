"""Capture settings page."""

from __future__ import annotations

import sys
from typing import Any

from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QColorDialog, QVBoxLayout, QWidget
from qfluentwidgets import ComboBox, PushButton, SpinBox

from screen_translate.ui.widgets import (
    SettingsCardGroup,
    WidgetSettingCard,
    load_qta_icon,
    make_switch_setting_card,
)

from .common import bind_combo, bind_combo_with_callback
from .hotkey_task_dialog import SnipMenuEditorDialog

_SNIP_ACTION_ITEMS: tuple[tuple[str, str], ...] = (
    ("OCR and Translate", "translate"),
    ("Translate Overlay (Lens)", "lens"),
    ("Grab Result (OCR → Translate → Copy)", "grab_result"),
    ("OCR Only (Copy Text)", "ocr_only"),
    ("Copy Image", "copy_image"),
    ("Save Image…", "save_image"),
)


def refresh_capture_window_ui(dialog: Any) -> None:
    """Apply capture-mode and appearance UI changes immediately to the capture window."""
    if dialog.controller.capture_window:
        dialog.controller.capture_window.refresh_appearance()


def _make_opacity_percent_spin(
    dialog: Any,
    key: str,
    default: float,
    min_pct: int = 0,
    max_pct: int = 100,
) -> SpinBox:
    spin = SpinBox()
    spin.setRange(min_pct, max_pct)
    spin.setSuffix("%")
    spin.setValue(max(min_pct, min(max_pct, round(float(dialog.s.get(key, default)) * 100))))

    def _on_changed(val: int) -> None:
        dialog.s.set(key, round(val / 100.0, 2))
        refresh_capture_window_ui(dialog)

    spin.valueChanged.connect(_on_changed)
    return spin


def _make_color_picker_button(dialog: Any, key: str, default_hex: str, title: str) -> PushButton:
    btn = PushButton(str(dialog.s.get(key, default_hex)))
    btn.setIcon(load_qta_icon("mdi6.palette-outline"))

    def _pick() -> None:
        current = QColor(str(dialog.s.get(key, default_hex)))
        chosen = QColorDialog.getColor(current, btn.window(), title)
        if chosen.isValid():
            hex_val = chosen.name()
            dialog.s.set(key, hex_val)
            btn.setText(hex_val)
            refresh_capture_window_ui(dialog)

    btn.clicked.connect(_pick)
    return btn


def _build_snip_menu_editor_button(dialog: Any) -> PushButton:
    btn = PushButton("Open Quick Menu settings…")
    btn.setIcon(load_qta_icon("mdi6.menu"))

    def _open() -> None:
        if hasattr(dialog, "open_page"):
            dialog.open_page("Quick Menu")
        else:
            SnipMenuEditorDialog(dialog.controller, dialog).exec()

    btn.clicked.connect(_open)
    return btn


def _build_snip_default_action_combo(dialog: Any) -> ComboBox:
    combo = ComboBox()
    for label, action_id in _SNIP_ACTION_ITEMS:
        combo.addItem(label, userData=action_id)
    saved = str(dialog.s.get("snip_default_action", "translate"))
    idx = combo.findData(saved)
    combo.setCurrentIndex(max(0, idx))
    combo.currentIndexChanged.connect(
        lambda _i: dialog.s.set("snip_default_action", str(combo.currentData() or "translate"))
    )
    return combo


def build_capture_page(dialog: Any) -> QWidget:
    """Build the Capture settings page."""
    w = QWidget()
    vl = QVBoxLayout(w)
    vl.setContentsMargins(0, 0, 0, 0)
    vl.setSpacing(20)

    grp_mode = SettingsCardGroup("Capture Backend", w)
    grp_mode.addSettingCard(
        WidgetSettingCard(
            load_qta_icon("mdi6.monitor-screenshot"),
            "Capture mode for capture window",
            "Choose whether the capture window uses a floating tool or a virtual overlay.",
            bind_combo_with_callback(
                "capture_mode",
                ["Floating Window", "Virtual Overlay"],
                dialog.s,
                lambda: refresh_capture_window_ui(dialog),
            ),
            grp_mode,
        )
    )
    open_monitor_debug = PushButton("Open Monitor Debug…")
    open_monitor_debug.setIcon(load_qta_icon("mdi6.monitor-dashboard"))
    open_monitor_debug.clicked.connect(
        lambda: dialog.open_page("Monitor Debug") if hasattr(dialog, "open_page") else None
    )
    grp_mode.addSettingCard(
        WidgetSettingCard(
            load_qta_icon("mdi6.monitor-dashboard"),
            "Monitor layout & capture diagnostics",
            "Inspect connected displays, DPI scaling, virtual desktop bounds, and test capture modes.",
            open_monitor_debug,
            grp_mode,
        )
    )
    if sys.platform.startswith("linux"):
        grp_mode.addSettingCard(
            WidgetSettingCard(
                load_qta_icon("mdi6.linux"),
                "Capture backend",
                "Select which Linux capture tool integration should be used.",
                bind_combo(
                    "capture_backend",
                    ["Auto", "Spectacle", "GNOME Shell", "grim"],
                    dialog.s,
                ),
                grp_mode,
            )
        )
    grp_mode.addSettingCards(
        [
            make_switch_setting_card(
                icon=load_qta_icon("mdi6.menu"),
                title="Show action menu after snip selection",
                content="Display a quick toolbar to choose OCR and Translate, Lens Overlay, Grab Result, OCR Only, Copy, or Save.",
                checked=bool(dialog.s.get("snip_show_action_menu", True)),
                on_changed=lambda value: dialog.s.set("snip_show_action_menu", value),
                parent=grp_mode,
            ),
            WidgetSettingCard(
                load_qta_icon("mdi6.palette-swatch-outline"),
                "Customize snip quick menu",
                "Reorder buttons, rename labels, customize icons, or add workflow overrides to the post-snip toolbar.",
                _build_snip_menu_editor_button(dialog),
                grp_mode,
            ),
            WidgetSettingCard(
                load_qta_icon("mdi6.gesture-tap-button"),
                "Direct snip action",
                "Action used immediately when the snip action menu is disabled.",
                _build_snip_default_action_combo(dialog),
                grp_mode,
            ),
            make_switch_setting_card(
                icon=load_qta_icon("mdi6.content-save-outline"),
                title="Save captured images to disk",
                content="Keep raw capture images in the saved capture directory.",
                checked=bool(dialog.s.get("keep_image", False)),
                on_changed=lambda value: dialog.s.set("keep_image", value),
                parent=grp_mode,
            ),
            make_switch_setting_card(
                icon=load_qta_icon("mdi6.crop"),
                title="Also save the final cropped capture",
                content="Store the image after crop/selection as an additional file.",
                checked=bool(dialog.s.get("save_cropped_image", False)),
                on_changed=lambda value: dialog.s.set("save_cropped_image", value),
                parent=grp_mode,
            ),
            make_switch_setting_card(
                icon=load_qta_icon("mdi6.alert-circle-outline"),
                title="Suppress missing-file errors",
                content="Hide errors from external capture tools when no image file is returned.",
                checked=bool(
                    dialog.s.get("suppress_missing_capture_file_errors", False)
                ),
                on_changed=lambda value: dialog.s.set(
                    "suppress_missing_capture_file_errors", value
                ),
                parent=grp_mode,
            ),
        ]
    )
    vl.addWidget(grp_mode)

    grp_overlay = SettingsCardGroup("Capture Window Appearance", w)
    grp_overlay.addSettingCards(
        [
            make_switch_setting_card(
                icon=load_qta_icon("mdi6.cursor-default-click-outline"),
                title="Show capture window buttons on hover",
                content="Reveal the action toolbar and resize handle when hovering. Turn off to keep the overlay minimal and use right-click instead.",
                checked=bool(dialog.s.get("capture_window_show_controls_on_hover", True)),
                on_changed=lambda value: (
                    dialog.s.set("capture_window_show_controls_on_hover", value),
                    refresh_capture_window_ui(dialog),
                ),
                parent=grp_overlay,
            ),
            WidgetSettingCard(
                load_qta_icon("mdi6.opacity"),
                "Idle fill opacity",
                "Subtle background opacity when the mouse is not over the capture window.",
                _make_opacity_percent_spin(dialog, "capture_window_idle_opacity", 0.08, 0, 100),
                grp_overlay,
            ),
            WidgetSettingCard(
                load_qta_icon("mdi6.brightness-6"),
                "Hover fill opacity",
                "Background opacity while hovering over the capture window.",
                _make_opacity_percent_spin(dialog, "capture_window_hover_opacity", 0.35, 0, 100),
                grp_overlay,
            ),
            WidgetSettingCard(
                load_qta_icon("mdi6.border-all-variant"),
                "Border opacity",
                "Visibility of the capture boundary border so you can always see the exact capture region.",
                _make_opacity_percent_spin(dialog, "capture_window_border_opacity", 0.85, 0, 100),
                grp_overlay,
            ),
            WidgetSettingCard(
                load_qta_icon("mdi6.border-color"),
                "Border color",
                "Color of the capture window outline and corner brackets.",
                _make_color_picker_button(
                    dialog,
                    "capture_window_border_color",
                    "#38bdf8",
                    "Choose Capture Window Border Color",
                ),
                grp_overlay,
            ),
            WidgetSettingCard(
                load_qta_icon("mdi6.format-color-fill"),
                "Background tint color",
                "Subtle tint color used inside the capture window.",
                _make_color_picker_button(
                    dialog,
                    "capture_window_bg_color",
                    "#000000",
                    "Choose Capture Window Background Color",
                ),
                grp_overlay,
            ),
        ]
    )
    vl.addWidget(grp_overlay)

    grp_live = SettingsCardGroup("Live Monitoring", w)
    live_interval_spin = SpinBox()
    live_interval_spin.setRange(300, 10000)
    live_interval_spin.setSingleStep(100)
    live_interval_spin.setSuffix(" ms")
    live_interval_spin.setValue(
        max(300, min(10000, int(dialog.s.get("capture_window_live_interval_ms", 1000))))
    )

    def _on_live_interval_changed(val: int) -> None:
        dialog.s.set("capture_window_live_interval_ms", int(val))
        refresh_capture_window_ui(dialog)

    live_interval_spin.valueChanged.connect(_on_live_interval_changed)

    live_output_combo = ComboBox()
    for label, mode_id in (
        ("Capture (Window)", "translate"),
        ("Lens (Overlay)", "lens"),
    ):
        live_output_combo.addItem(label, userData=mode_id)
    saved_live_mode = str(dialog.s.get("capture_window_live_output_mode", "translate"))
    live_output_combo.setCurrentIndex(max(0, live_output_combo.findData(saved_live_mode)))
    live_output_combo.currentIndexChanged.connect(
        lambda _i: (
            dialog.s.set(
                "capture_window_live_output_mode",
                str(live_output_combo.currentData() or "translate"),
            ),
            refresh_capture_window_ui(dialog),
        )
    )

    live_threshold_spin = SpinBox()
    live_threshold_spin.setRange(1, 30)
    live_threshold_spin.setSuffix("%")
    live_threshold_spin.setValue(
        max(1, min(30, int(dialog.s.get("capture_window_live_threshold_pct", 3))))
    )
    live_threshold_spin.valueChanged.connect(
        lambda val: dialog.s.set("capture_window_live_threshold_pct", int(val))
    )

    grp_live.addSettingCards(
        [
            make_switch_setting_card(
                icon=load_qta_icon("mdi6.circle-slice-8"),
                title="Show live indicator",
                content="Display a subtle dot indicator inside the capture window while Live Monitoring is active.",
                checked=bool(dialog.s.get("capture_window_live_show_indicator", True)),
                on_changed=lambda value: (
                    dialog.s.set("capture_window_live_show_indicator", value),
                    refresh_capture_window_ui(dialog),
                ),
                parent=grp_live,
            ),
            WidgetSettingCard(
                load_qta_icon("mdi6.radar"),
                "Live output action",
                "Choose whether Live Monitoring translates into windows, overlays Lens inside the capture frame, or copies OCR text only.",
                live_output_combo,
                grp_live,
            ),
            WidgetSettingCard(
                load_qta_icon("mdi6.timer-outline"),
                "Check interval",
                "How frequently Live Monitoring inspects the capture region for visual changes.",
                live_interval_spin,
                grp_live,
            ),
            WidgetSettingCard(
                load_qta_icon("mdi6.tune-variant"),
                "Change threshold",
                "Minimum percentage of changed pixels required to trigger a new OCR & translation pass.",
                live_threshold_spin,
                grp_live,
            ),
        ]
    )
    vl.addWidget(grp_live)

    grp_visibility = SettingsCardGroup("Window Visibility", w)
    grp_visibility.addSettingCards(
        [
            make_switch_setting_card(
                icon=load_qta_icon("mdi6.monitor-off"),
                title="Hide main window during capture",
                content="Temporarily hide the main window while capturing.",
                checked=bool(dialog.s.get("hide_mw_on_cap", False)),
                on_changed=lambda value: dialog.s.set("hide_mw_on_cap", value),
                parent=grp_visibility,
            ),
            make_switch_setting_card(
                icon=load_qta_icon("mdi6.form-textbox-password"),
                title="Hide query window during capture",
                content="Hide the OCR query floating window while capturing.",
                checked=bool(dialog.s.get("hide_ex_qw_on_cap", False)),
                on_changed=lambda value: dialog.s.set("hide_ex_qw_on_cap", value),
                parent=grp_visibility,
            ),
            make_switch_setting_card(
                icon=load_qta_icon("mdi6.message-text-outline"),
                title="Hide result window during capture",
                content="Hide the translation result floating window while capturing.",
                checked=bool(dialog.s.get("hide_ex_resw_on_cap", False)),
                on_changed=lambda value: dialog.s.set("hide_ex_resw_on_cap", value),
                parent=grp_visibility,
            ),
            make_switch_setting_card(
                icon=load_qta_icon("mdi6.eye-outline"),
                title="Show query window after capture",
                content="Reopen the query floating window after a capture completes.",
                checked=bool(dialog.s.get("show_query_window_after_capture", False)),
                on_changed=lambda value: dialog.s.set(
                    "show_query_window_after_capture", value
                ),
                parent=grp_visibility,
            ),
            make_switch_setting_card(
                icon=load_qta_icon("mdi6.eye-plus-outline"),
                title="Show result window after capture",
                content="Reopen the result floating window after a capture completes.",
                checked=bool(dialog.s.get("show_result_window_after_capture", False)),
                on_changed=lambda value: dialog.s.set(
                    "show_result_window_after_capture", value
                ),
                parent=grp_visibility,
            ),
        ]
    )
    vl.addWidget(grp_visibility)
    vl.addStretch()
    return w
