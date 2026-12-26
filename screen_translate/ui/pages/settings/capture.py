"""Capture settings page."""

from __future__ import annotations

import sys
from typing import Any

from PyQt6.QtGui import QColor, QShowEvent
from PyQt6.QtWidgets import QColorDialog, QFrame, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    Action,
    CaptionLabel,
    CheckBox,
    ComboBox,
    PrimaryPushButton,
    PushButton,
    RoundMenu,
    SpinBox,
    StrongBodyLabel,
    ToolButton,
    TransparentToolButton,
    qconfig,
)

from screen_translate.config.capture_presets import (
    CAPTURE_PRESET_ACTION,
    CapturePreset,
    load_capture_presets,
)
from screen_translate.ui.hotkeys import load_hotkey_bindings
from screen_translate.ui.widgets import (
    SettingsCardGroup,
    WidgetSettingCard,
    load_qta_icon,
    make_switch_setting_card,
)
from screen_translate.ui.widgets.capture_preset_dialog import format_preset_summary
from screen_translate.ui.widgets.icons import load_primary_qta_icon
from screen_translate.ui.windows.capture_window import LIVE_SENSITIVITY_PRESETS

from .common import Debouncer, bind_combo, bind_combo_with_callback
from .hotkey_task_dialog import SnipMenuEditorDialog

_SNIP_ACTION_ITEMS: tuple[tuple[str, str], ...] = (
    ("OCR and Translate", "translate"),
    ("Translate Overlay (Lens)", "lens"),
    ("Grab Result (OCR → Translate → Copy)", "grab_result"),
    ("OCR Only (Copy Text)", "ocr_only"),
    ("Copy Image", "copy_image"),
    ("Save Image…", "save_image"),
)


_LOADING_STYLE_ITEMS: tuple[tuple[str, str], ...] = (
    ("Standard (Pill & preview)", "standard"),
    ("Compact (Subtle corner spinner)", "compact"),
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
    spin.setValue(
        max(min_pct, min(max_pct, round(float(dialog.s.get(key, default)) * 100)))
    )

    def _apply_pct() -> None:
        dialog.s.set(key, round(int(spin.value()) / 100.0, 2))
        refresh_capture_window_ui(dialog)

    debouncer = Debouncer(spin, 200, _apply_pct)
    spin.valueChanged.connect(debouncer.trigger)
    spin.editingFinished.connect(debouncer.flush)
    return spin


def _make_color_picker_button(
    dialog: Any, key: str, default_hex: str, title: str
) -> PushButton:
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


def _build_lens_appearance_button(dialog: Any) -> PushButton:
    btn = PushButton("Customize Lens style…")
    btn.setIcon(load_qta_icon("mdi6.palette-outline"))
    btn.clicked.connect(
        lambda: dialog.open_page("Appearance") if hasattr(dialog, "open_page") else None
    )
    return btn


def _build_lens_auto_clear_spin(dialog: Any) -> SpinBox:
    spin = SpinBox()
    spin.setRange(0, 300)
    spin.setSingleStep(5)
    spin.setSpecialValueText("Off")
    spin.setSuffix(" s")
    try:
        saved = max(0, min(300, int(dialog.s.get("lens_auto_clear_seconds", 0))))
    except (TypeError, ValueError):
        saved = 0
    spin.setValue(saved)

    def _apply() -> None:
        dialog.s.set("lens_auto_clear_seconds", int(spin.value()))

    debouncer = Debouncer(spin, 200, _apply)
    spin.valueChanged.connect(debouncer.trigger)
    spin.editingFinished.connect(debouncer.flush)
    return spin


def _build_loading_style_combo(dialog: Any) -> ComboBox:
    combo = ComboBox()
    combo.setObjectName("capture_loading_indicator_style")
    for label, style_id in _LOADING_STYLE_ITEMS:
        combo.addItem(label, userData=style_id)
    saved = str(dialog.s.get("capture_loading_indicator_style", "standard")).strip().lower()
    idx = combo.findData(saved if saved in {"standard", "compact"} else "standard")
    combo.setCurrentIndex(max(0, idx))

    def _on_changed(_idx: int) -> None:
        dialog.s.set(
            "capture_loading_indicator_style",
            str(combo.currentData() or "standard"),
        )
        refresh_capture_window_ui(dialog)

    combo.currentIndexChanged.connect(_on_changed)
    return combo


def _build_capture_toolbar_button(dialog: Any) -> PushButton:
    btn = PushButton("Open Capture Toolbar settings…")
    btn.setIcon(load_qta_icon("mdi6.dock-top"))
    btn.clicked.connect(
        lambda: dialog.open_page("Capture Toolbar") if hasattr(dialog, "open_page") else None
    )
    return btn


def _build_snip_default_action_combo(dialog: Any) -> ComboBox:
    combo = ComboBox()
    for label, action_id in _SNIP_ACTION_ITEMS:
        combo.addItem(label, userData=action_id)
    saved = str(dialog.s.get("snip_default_action", "translate"))
    idx = combo.findData(saved)
    combo.setCurrentIndex(max(0, idx))
    combo.currentIndexChanged.connect(
        lambda _i: dialog.s.set(
            "snip_default_action", str(combo.currentData() or "translate")
        )
    )
    return combo


class CapturePresetsSection(QFrame):
    """Fluent card embedded inside Settings -> Capture to save, launch, and manage presets."""

    def __init__(self, dialog: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._dialog = dialog
        self.controller = dialog.controller
        self.setObjectName("CapturePresetsCard")

        card_layout = QVBoxLayout(self)
        card_layout.setContentsMargins(16, 16, 16, 16)
        card_layout.setSpacing(12)

        header = QHBoxLayout()
        header.setSpacing(10)
        title_col = QVBoxLayout()
        title_col.setContentsMargins(0, 0, 0, 0)
        title_col.setSpacing(2)
        title_col.addWidget(StrongBodyLabel("Capture Presets", self))
        subtitle = CaptionLabel(
            "Save Capture Window size, position, languages, and mode to switch setups in one click.",
            self,
        )
        subtitle.setObjectName("PresetSubtitle")
        subtitle.setWordWrap(True)
        title_col.addWidget(subtitle)
        header.addLayout(title_col, 1)

        self._btn_hotkeys = PushButton("Hotkeys…", self)
        self._btn_hotkeys.setIcon(load_qta_icon("mdi6.keyboard-outline"))
        self._btn_hotkeys.setToolTip("Assign keyboard shortcuts to presets in Settings → Hotkeys")
        self._btn_hotkeys.clicked.connect(self._open_hotkeys_settings)
        header.addWidget(self._btn_hotkeys)

        self._btn_save = PrimaryPushButton("Save Current…", self)
        self._btn_save.setIcon(load_primary_qta_icon("mdi6.bookmark-plus-outline"))
        self._btn_save.setToolTip("Save current Capture Window geometry, languages, OCR, and output mode")
        self._btn_save.clicked.connect(self._save_current_preset)
        header.addWidget(self._btn_save)
        card_layout.addLayout(header)

        auto_row = QHBoxLayout()
        auto_row.setContentsMargins(0, 0, 0, 0)
        auto_row.setSpacing(8)
        self._chk_auto_switch = CheckBox(
            "Auto-switch preset when active window matches (Windows)", self
        )
        self._chk_auto_switch.setChecked(
            bool(self.controller.settings.get("capture_preset_auto_switch", False))
        )
        if sys.platform != "win32":
            self._chk_auto_switch.setEnabled(False)
            self._chk_auto_switch.setToolTip(
                "Automatic foreground window switching is currently supported on Windows."
            )
        else:
            self._chk_auto_switch.setToolTip(
                "Automatically apply the first matching preset whenever its target window/game becomes active."
            )
        self._chk_auto_switch.toggled.connect(self._on_auto_switch_toggled)
        auto_row.addWidget(self._chk_auto_switch)
        auto_row.addStretch(1)
        card_layout.addLayout(auto_row)

        rows_host = QWidget(self)
        self._rows_layout = QVBoxLayout(rows_host)
        self._rows_layout.setContentsMargins(0, 0, 0, 0)
        self._rows_layout.setSpacing(8)
        card_layout.addWidget(rows_host)

        sig = getattr(self.controller, "capture_presets_changed", None)
        if sig is not None:
            sig.connect(self.refresh_presets)
        qconfig.themeChanged.connect(self._on_theme_changed)
        self.destroyed.connect(self._disconnect_signals)
        self.refresh_presets()

    def _disconnect_signals(self, *_args: object) -> None:
        try:
            qconfig.themeChanged.disconnect(self._on_theme_changed)
        except (TypeError, RuntimeError):
            pass

    def _on_theme_changed(self, *_args: object) -> None:
        self._btn_save.setIcon(load_primary_qta_icon("mdi6.bookmark-plus-outline"))
        self._btn_hotkeys.setIcon(load_qta_icon("mdi6.keyboard-outline"))
        self.refresh_presets()

    def showEvent(self, event: QShowEvent | None) -> None:  # type: ignore[override]
        super().showEvent(event)
        self.refresh_presets()

    def _clear_rows(self) -> None:
        while self._rows_layout.count():
            item = self._rows_layout.takeAt(0)
            if item is None:
                continue
            child = item.widget()
            if child is not None:
                child.hide()
                child.deleteLater()

    def refresh_presets(self) -> None:
        """Rebuild preset rows from settings and active hotkey bindings."""
        self._clear_rows()
        presets = load_capture_presets(self.controller.settings)
        cap_win = getattr(self.controller, "capture_window", None)
        active_id = cap_win.active_preset_id() if cap_win is not None and hasattr(cap_win, "active_preset_id") else None

        hotkey_map: dict[str, str] = {}
        for binding in load_hotkey_bindings(self.controller.settings):
            action = str(binding.get("action", "")).strip()
            shortcut = str(binding.get("shortcut", "")).strip()
            if binding.get("enabled", True) and action.startswith(CAPTURE_PRESET_ACTION) and shortcut:
                hotkey_map[action] = "+".join(part.capitalize() for part in shortcut.split("+") if part)

        if not presets:
            empty_card = QFrame(self)
            empty_card.setObjectName("PresetEmptyCard")
            empty_layout = QHBoxLayout(empty_card)
            empty_layout.setContentsMargins(14, 12, 14, 12)
            empty_layout.setSpacing(12)
            empty_text = CaptionLabel(
                "No presets yet. Open Capture Window, frame a region, and click Save Current….",
                empty_card,
            )
            empty_text.setObjectName("PresetSubtitle")
            empty_text.setWordWrap(True)
            empty_layout.addWidget(empty_text, 1)
            open_cap_btn = PushButton("Open Capture Window", empty_card)
            open_cap_btn.setIcon(load_qta_icon("mdi6.open-in-app"))
            open_cap_btn.clicked.connect(self._open_capture_window)
            empty_layout.addWidget(open_cap_btn)
            self._rows_layout.addWidget(empty_card)
            return

        for preset in presets:
            row = QFrame(self)
            row.setObjectName("PresetRowCard")
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(12, 10, 12, 10)
            row_layout.setSpacing(10)

            info_col = QVBoxLayout()
            info_col.setContentsMargins(0, 0, 0, 0)
            info_col.setSpacing(3)

            top_meta = QHBoxLayout()
            top_meta.setContentsMargins(0, 0, 0, 0)
            top_meta.setSpacing(8)
            top_meta.addWidget(StrongBodyLabel(preset.name, row))
            if active_id == preset.id:
                active_badge = CaptionLabel("Active", row)
                active_badge.setObjectName("PresetActiveBadge")
                top_meta.addWidget(active_badge)
            hotkey_str = hotkey_map.get(f"{CAPTURE_PRESET_ACTION}{preset.id}")
            if hotkey_str:
                hk_badge = CaptionLabel(hotkey_str, row)
                hk_badge.setObjectName("PresetHotkeyBadge")
                top_meta.addWidget(hk_badge)
            if preset.auto_capture:
                ac_badge = CaptionLabel("Auto-capture", row)
                ac_badge.setObjectName("PresetFeatureBadge")
                top_meta.addWidget(ac_badge)
            if preset.window_match.strip():
                wm_text = preset.window_match.strip()
                if len(wm_text) > 28:
                    wm_text = f"{wm_text[:25]}..."
                wm_badge = CaptionLabel(f"Window: {wm_text}", row)
                wm_badge.setObjectName("PresetHotkeyBadge")
                wm_badge.setToolTip(f"Auto-switches when active window matches: {preset.window_match}")
                top_meta.addWidget(wm_badge)
            top_meta.addStretch(1)
            info_col.addLayout(top_meta)

            px, py, _pw, _ph = preset.region
            meta_lbl = CaptionLabel(f"{format_preset_summary(preset)} · ({px}, {py})", row)
            meta_lbl.setObjectName("PresetSubtitle")
            meta_lbl.setWordWrap(True)
            info_col.addWidget(meta_lbl)
            row_layout.addLayout(info_col, 1)

            apply_btn = PushButton("Apply", row)
            apply_btn.setIcon(load_qta_icon("mdi6.play-outline"))
            apply_btn.setToolTip("Restore Capture Window position, size, languages, and mode")
            apply_btn.clicked.connect(lambda _c=False, p=preset: self._apply_preset(p))
            row_layout.addWidget(apply_btn)

            capture_btn = ToolButton(load_qta_icon("mdi6.camera-outline"), row)
            capture_btn.setFixedSize(32, 32)
            capture_btn.setToolTip("Apply preset and capture immediately")
            capture_btn.clicked.connect(lambda _c=False, p=preset: self._apply_preset(p, trigger_capture=True))
            row_layout.addWidget(capture_btn)

            more_btn = TransparentToolButton(load_qta_icon("mdi6.dots-horizontal"), row)
            more_btn.setFixedSize(32, 32)
            more_btn.setToolTip("Update, rename, or delete preset")
            more_btn.clicked.connect(lambda _c=False, p=preset, b=more_btn: self._show_row_menu(p, b))
            row_layout.addWidget(more_btn)

            self._rows_layout.addWidget(row)

    def _show_row_menu(self, preset: CapturePreset, anchor: QWidget) -> None:
        menu = RoundMenu(parent=self)
        edit_act = Action(load_qta_icon("mdi6.pencil-outline"), "Edit Name & Rules…", menu)
        edit_act.triggered.connect(lambda _c=False, p=preset: self._edit_preset(p))
        menu.addAction(edit_act)

        upd_act = Action(load_qta_icon("mdi6.content-save-edit-outline"), "Update from Current Setup", menu)
        upd_act.triggered.connect(lambda _c=False, p=preset: self._update_preset(p))
        menu.addAction(upd_act)

        menu.addSeparator()
        del_act = Action(load_qta_icon("mdi6.trash-can-outline"), "Delete", menu)
        del_act.triggered.connect(lambda _c=False, p=preset: self._delete_preset(p))
        menu.addAction(del_act)

        menu.exec(anchor.mapToGlobal(anchor.rect().bottomLeft()))

    def _on_auto_switch_toggled(self, checked: bool) -> None:
        self.controller.settings.set("capture_preset_auto_switch", bool(checked))
        sync_fn = getattr(self.controller, "sync_preset_auto_switch", None)
        if callable(sync_fn):
            sync_fn()

    def _edit_preset(self, preset: CapturePreset) -> None:
        cap_win = getattr(self.controller, "capture_window", None)
        if cap_win is not None and hasattr(cap_win, "edit_capture_preset"):
            cap_win.edit_capture_preset(preset, parent=self)
        elif cap_win is not None and hasattr(cap_win, "rename_capture_preset"):
            cap_win.rename_capture_preset(preset, parent=self)

    def _open_capture_window(self) -> None:
        cap_win = getattr(self.controller, "capture_window", None)
        if cap_win is not None and hasattr(cap_win, "show_and_raise"):
            cap_win.show_and_raise()

    def _save_current_preset(self) -> None:
        cap_win = getattr(self.controller, "capture_window", None)
        if cap_win is not None and hasattr(cap_win, "save_capture_preset"):
            cap_win.save_capture_preset(parent=self)

    def _apply_preset(self, preset: CapturePreset, *, trigger_capture: bool = False) -> None:
        cap_win = getattr(self.controller, "capture_window", None)
        if cap_win is not None and hasattr(cap_win, "apply_capture_preset"):
            cap_win.apply_capture_preset(preset, trigger_capture=trigger_capture, parent=self)

    def _update_preset(self, preset: CapturePreset) -> None:
        cap_win = getattr(self.controller, "capture_window", None)
        if cap_win is not None and hasattr(cap_win, "save_capture_preset"):
            cap_win.save_capture_preset(preset, parent=self)

    def _rename_preset(self, preset: CapturePreset) -> None:
        cap_win = getattr(self.controller, "capture_window", None)
        if cap_win is not None and hasattr(cap_win, "rename_capture_preset"):
            cap_win.rename_capture_preset(preset, parent=self)

    def _delete_preset(self, preset: CapturePreset) -> None:
        cap_win = getattr(self.controller, "capture_window", None)
        if cap_win is not None and hasattr(cap_win, "delete_capture_preset"):
            cap_win.delete_capture_preset(preset, parent=self)

    def _open_hotkeys_settings(self) -> None:
        if hasattr(self._dialog, "open_page"):
            self._dialog.open_page("Hotkeys")


def build_capture_page(dialog: Any) -> QWidget:
    """Build the Capture settings page."""
    w = QWidget()
    vl = QVBoxLayout(w)
    vl.setContentsMargins(0, 0, 0, 0)
    vl.setSpacing(20)

    presets_section = CapturePresetsSection(dialog, w)
    dialog._capture_presets_section = presets_section
    vl.addWidget(presets_section)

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
        lambda: (
            dialog.open_page("Monitor Debug") if hasattr(dialog, "open_page") else None
        )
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
    loading_enabled = bool(dialog.s.get("show_capture_loading_indicator", True))
    loading_style_combo = _build_loading_style_combo(dialog)
    loading_style_card = WidgetSettingCard(
        load_qta_icon("mdi6.progress-helper"),
        "Loading indicator style",
        "Choose between a centered status pill with preview or a subtle corner spinner.",
        loading_style_combo,
        grp_mode,
    )
    loading_style_card.setEnabled(loading_enabled)
    loading_style_combo.setEnabled(loading_enabled)

    def _on_loading_toggle_changed(enabled: bool) -> None:
        flag = bool(enabled)
        dialog.s.set("show_capture_loading_indicator", flag)
        loading_style_card.setEnabled(flag)
        loading_style_combo.setEnabled(flag)
        if not flag and hasattr(dialog.controller, "clear_capture_loading"):
            dialog.controller.clear_capture_loading()
        refresh_capture_window_ui(dialog)

    loading_toggle_card = make_switch_setting_card(
        icon=load_qta_icon("mdi6.loading"),
        title="Show loading indicator",
        content="Display a loading indicator while OCR and translation run after a capture or snip.",
        checked=loading_enabled,
        on_changed=_on_loading_toggle_changed,
        parent=grp_mode,
    )
    loading_toggle_card.setObjectName("show_capture_loading_indicator")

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
            loading_toggle_card,
            loading_style_card,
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

    def _set_capture_bool(dlg: Any, key: str, value: bool) -> None:
        dlg.s.set(key, value)
        refresh_capture_window_ui(dlg)

    grp_overlay = SettingsCardGroup("Capture Window Appearance", w)
    grp_overlay.addSettingCards(
        [
            make_switch_setting_card(
                icon=load_qta_icon("mdi6.cursor-default-click-outline"),
                title="Show capture window buttons on hover",
                content="Reveal the action toolbar and resize handle when hovering. Turn off to keep the overlay minimal and use right-click instead.",
                checked=bool(
                    dialog.s.get("capture_window_show_controls_on_hover", True)
                ),
                on_changed=lambda value: _set_capture_bool(
                    dialog, "capture_window_show_controls_on_hover", value
                ),
                parent=grp_overlay,
            ),
            make_switch_setting_card(
                icon=load_qta_icon("mdi6.mouse-off"),
                title="Click-through (pass clicks through)",
                content="Pass mouse clicks through the capture frame to windows underneath while keeping the floating action bar clickable.",
                checked=bool(dialog.s.get("capture_window_click_through", False)),
                on_changed=lambda value: _set_capture_bool(
                    dialog, "capture_window_click_through", value
                ),
                parent=grp_overlay,
            ),
            make_switch_setting_card(
                icon=load_qta_icon("mdi6.lock-outline"),
                title="Lock capture window position & size",
                content="Prevent accidentally dragging or resizing the capture frame while clicking words inside it.",
                checked=bool(dialog.s.get("capture_window_locked", False)),
                on_changed=lambda value: _set_capture_bool(
                    dialog, "capture_window_locked", value
                ),
                parent=grp_overlay,
            ),
            WidgetSettingCard(
                load_qta_icon("mdi6.opacity"),
                "Idle fill opacity",
                "Subtle background opacity when the mouse is not over the capture window.",
                _make_opacity_percent_spin(
                    dialog, "capture_window_idle_opacity", 0.08, 0, 100
                ),
                grp_overlay,
            ),
            WidgetSettingCard(
                load_qta_icon("mdi6.brightness-6"),
                "Hover fill opacity",
                "Background opacity while hovering over the capture window.",
                _make_opacity_percent_spin(
                    dialog, "capture_window_hover_opacity", 0.35, 0, 100
                ),
                grp_overlay,
            ),
            WidgetSettingCard(
                load_qta_icon("mdi6.border-all-variant"),
                "Border opacity",
                "Visibility of the capture boundary border so you can always see the exact capture region.",
                _make_opacity_percent_spin(
                    dialog, "capture_window_border_opacity", 0.85, 0, 100
                ),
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
            WidgetSettingCard(
                load_qta_icon("mdi6.google-lens"),
                "Lens overlay appearance",
                "Enable text-only mode and customize Lens translated text fonts, colors, borders, and outlines.",
                _build_lens_appearance_button(dialog),
                grp_overlay,
            ),
            WidgetSettingCard(
                load_qta_icon("mdi6.timer-sand"),
                "Auto-clear Lens overlay after",
                "Automatically clear Lens overlays after this many seconds when not hovered or inspecting a word.",
                _build_lens_auto_clear_spin(dialog),
                grp_overlay,
            ),
            make_switch_setting_card(
                icon=load_qta_icon("mdi6.cursor-default-click-outline"),
                title="Clear Lens overlay when clicking outside",
                content="Automatically clear the active Lens overlay when focus moves to another window or app.",
                checked=bool(dialog.s.get("lens_clear_on_click_outside", False)),
                on_changed=lambda value: dialog.s.set("lens_clear_on_click_outside", bool(value)),
                parent=grp_overlay,
            ),
            WidgetSettingCard(
                load_qta_icon("mdi6.dock-top"),
                "Customize capture window toolbar",
                "Reorder buttons, toggle visibility, edit icons and labels, organize rows, or add quick actions and presets.",
                _build_capture_toolbar_button(dialog),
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

    def _apply_live_interval() -> None:
        dialog.s.set("capture_window_live_interval_ms", int(live_interval_spin.value()))
        refresh_capture_window_ui(dialog)

    _live_interval_debouncer = Debouncer(live_interval_spin, 250, _apply_live_interval)
    live_interval_spin.valueChanged.connect(_live_interval_debouncer.trigger)
    live_interval_spin.editingFinished.connect(_live_interval_debouncer.flush)

    live_output_combo = ComboBox()
    for label, mode_id in (
        ("Capture (Window)", "translate"),
        ("Lens (Overlay)", "lens"),
    ):
        live_output_combo.addItem(label, userData=mode_id)
    saved_live_mode = str(dialog.s.get("capture_window_live_output_mode", "translate"))
    live_output_combo.setCurrentIndex(
        max(0, live_output_combo.findData(saved_live_mode))
    )
    def _on_live_output_changed(_idx: int) -> None:
        dialog.s.set(
            "capture_window_live_output_mode",
            str(live_output_combo.currentData() or "translate"),
        )
        refresh_capture_window_ui(dialog)

    live_output_combo.currentIndexChanged.connect(_on_live_output_changed)

    saved_threshold = max(
        1, min(50, int(dialog.s.get("capture_window_live_threshold_pct", 1)))
    )
    saved_pixel_delta = max(
        8, min(80, int(dialog.s.get("capture_window_live_pixel_delta", 18)))
    )

    live_sensitivity_combo = ComboBox()
    live_sensitivity_combo.setObjectName("capture_window_live_sensitivity")
    for key, label, pct, delta in LIVE_SENSITIVITY_PRESETS:
        live_sensitivity_combo.addItem(label, userData=(key, pct, delta))
    live_sensitivity_combo.addItem("Custom", userData=("custom", 0, 0))

    live_threshold_spin = SpinBox()
    live_threshold_spin.setRange(1, 50)
    live_threshold_spin.setSuffix("%")
    live_threshold_spin.setValue(saved_threshold)

    live_pixel_delta_spin = SpinBox()
    live_pixel_delta_spin.setObjectName("capture_window_live_pixel_delta")
    live_pixel_delta_spin.setRange(8, 80)
    live_pixel_delta_spin.setValue(saved_pixel_delta)

    def _sync_sensitivity_combo() -> None:
        cur_pct = live_threshold_spin.value()
        cur_delta = live_pixel_delta_spin.value()
        target_idx = live_sensitivity_combo.count() - 1
        for idx in range(live_sensitivity_combo.count()):
            data = live_sensitivity_combo.itemData(idx)
            if (
                isinstance(data, tuple)
                and data[0] != "custom"
                and data[1] == cur_pct
                and data[2] == cur_delta
            ):
                target_idx = idx
                break
        live_sensitivity_combo.blockSignals(True)
        live_sensitivity_combo.setCurrentIndex(target_idx)
        live_sensitivity_combo.blockSignals(False)

    def _on_sensitivity_preset_changed(_idx: int) -> None:
        data = live_sensitivity_combo.currentData()
        if not isinstance(data, tuple) or data[0] == "custom":
            return
        pct, delta = int(data[1]), int(data[2])
        for spin, val in ((live_threshold_spin, pct), (live_pixel_delta_spin, delta)):
            spin.blockSignals(True)
            spin.setValue(val)
            spin.blockSignals(False)
        dialog.s.set("capture_window_live_threshold_pct", pct)
        dialog.s.set("capture_window_live_pixel_delta", delta)

    _live_thresh_debouncer = Debouncer(
        live_threshold_spin,
        200,
        lambda: dialog.s.set("capture_window_live_threshold_pct", int(live_threshold_spin.value())),
    )
    _live_delta_debouncer = Debouncer(
        live_pixel_delta_spin,
        200,
        lambda: dialog.s.set("capture_window_live_pixel_delta", int(live_pixel_delta_spin.value())),
    )

    def _on_live_threshold_changed(_val: int) -> None:
        _sync_sensitivity_combo()
        _live_thresh_debouncer.trigger()

    def _on_live_pixel_delta_changed(_val: int) -> None:
        _sync_sensitivity_combo()
        _live_delta_debouncer.trigger()

    _sync_sensitivity_combo()
    live_sensitivity_combo.currentIndexChanged.connect(_on_sensitivity_preset_changed)
    live_threshold_spin.valueChanged.connect(_on_live_threshold_changed)
    live_threshold_spin.editingFinished.connect(_live_thresh_debouncer.flush)
    live_pixel_delta_spin.valueChanged.connect(_on_live_pixel_delta_changed)
    live_pixel_delta_spin.editingFinished.connect(_live_delta_debouncer.flush)

    live_activity_card = make_switch_setting_card(
        icon=load_qta_icon("mdi6.pulse"),
        title="Show live activity process",
        content="Display a status pill beside the live indicator showing when changes are detected, captured, or translated. Automatically fades out when idle.",
        checked=bool(dialog.s.get("capture_window_live_show_activity", True)),
        on_changed=lambda value: _set_capture_bool(
            dialog, "capture_window_live_show_activity", value
        ),
        parent=grp_live,
    )
    live_activity_card.setObjectName("capture_window_live_show_activity")

    live_cards: list[QWidget] = [
        make_switch_setting_card(
            icon=load_qta_icon("mdi6.circle-slice-8"),
            title="Show live indicator",
            content="Display a subtle dot indicator inside the capture window while Live Monitoring is active.",
            checked=bool(dialog.s.get("capture_window_live_show_indicator", True)),
            on_changed=lambda value: _set_capture_bool(
                dialog, "capture_window_live_show_indicator", value
            ),
            parent=grp_live,
        ),
        live_activity_card,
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
            load_qta_icon("mdi6.tune"),
            "Live sensitivity",
            "Quick sensitivity preset balancing noise/grain immunity against subtle text changes.",
            live_sensitivity_combo,
            grp_live,
        ),
        WidgetSettingCard(
            load_qta_icon("mdi6.tune-variant"),
            "Change threshold",
            "Minimum percentage of changed pixels required to trigger a new OCR & translation pass.",
            live_threshold_spin,
            grp_live,
        ),
        WidgetSettingCard(
            load_qta_icon("mdi6.blur"),
            "Pixel noise tolerance",
            "Minimum brightness change per pixel (0-255) before a pixel counts as changed. Higher values ignore game grain, bloom, and shimmer.",
            live_pixel_delta_spin,
            grp_live,
        ),
    ]
    if sys.platform == "win32":
        exclude_card = make_switch_setting_card(
            icon=load_qta_icon("mdi6.eye-off-outline"),
            title="Exclude capture window from screen capture",
            content=(
                "Prevents flicker during Live Monitoring on Windows 10/11. "
                "Turn off to let ShareX, OBS Studio, or other recorders capture the overlay while Live Monitoring is active. Turning this off may cause flicker or visual artifacts in the capture window while Live Monitoring is active."
            ),
            checked=bool(dialog.s.get("capture_window_exclude_from_capture", True)),
            on_changed=lambda value: _set_capture_bool(
                dialog, "capture_window_exclude_from_capture", value
            ),
            parent=grp_live,
        )
        exclude_card.setObjectName("capture_window_exclude_from_capture")
        live_cards.append(exclude_card)
    grp_live.addSettingCards(live_cards)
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
            make_switch_setting_card(
                icon=load_qta_icon("mdi6.dock-window"),
                title="Hide capture window during snip",
                content="Hide the floating capture window when starting snip capture (Ctrl+Alt+S / Ctrl+Alt+T).",
                checked=bool(dialog.s.get("hide_capture_window_on_snip", True)),
                on_changed=lambda value: dialog.s.set("hide_capture_window_on_snip", bool(value)),
                parent=grp_visibility,
            ),
            make_switch_setting_card(
                icon=load_qta_icon("mdi6.google-lens"),
                title="Hide Lens overlay during snip",
                content="Hide open Lens overlay windows when starting a new snip capture so they do not cover the target region.",
                checked=bool(dialog.s.get("hide_lens_overlay_on_snip", True)),
                on_changed=lambda value: dialog.s.set("hide_lens_overlay_on_snip", bool(value)),
                parent=grp_visibility,
            ),
        ]
    )
    vl.addWidget(grp_visibility)
    vl.addStretch()
    return w
