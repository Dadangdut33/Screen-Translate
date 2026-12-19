"""Dialogs for customizing hotkey task workflows and the snip quick menu."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QSize
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QApplication,
    QColorDialog,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CheckBox,
    ComboBox,
    LineEdit,
    PrimaryPushButton,
    PushButton,
    SpinBox,
    SubtitleLabel,
    ToolButton,
    isDarkTheme,
    setCustomStyleSheet,
    themeColor,
)

from screen_translate.config.capture_toolbar import (
    CAPTURE_TOOLBAR_MAX_ROWS,
    default_icon_for_toolbar_action,
    default_label_for_toolbar_action,
    normalize_capture_toolbar_item,
    normalize_capture_toolbar_row,
)
from screen_translate.config.capture_toolbar import (
    action_supports_colors as toolbar_action_supports_colors,
)
from screen_translate.config.capture_toolbar import (
    action_supports_expand as toolbar_action_supports_expand,
)
from screen_translate.config.capture_toolbar import (
    action_supports_icon as toolbar_action_supports_icon,
)
from screen_translate.config.capture_toolbar import (
    action_supports_label as toolbar_action_supports_label,
)
from screen_translate.config.capture_toolbar import (
    action_supports_text as toolbar_action_supports_text,
)
from screen_translate.config.capture_toolbar import (
    action_supports_workflow as toolbar_action_supports_workflow,
)
from screen_translate.core.ocr.catalog import OCR_ENGINES
from screen_translate.core.sound import (
    BUILTIN_SOUND_MAP,
    BUILTIN_SOUNDS,
    play_sound_preview,
    sound_display_label,
)
from screen_translate.ui.hotkeys import (
    AFTER_CAPTURE_ACTIONS,
    HOTKEY_ACTION_CLI,
    SNIP_BUTTON_COLOR_PRESETS,
    SNIP_FG_COLOR_PRESETS,
    SNIP_MENU_ACTIONS,
    SNIP_MENU_CONTROL_IDS,
    SNIP_MENU_MAX_ROWS,
    binding_task_settings,
    default_icon_for_action,
    default_task_settings,
    normalize_binding,
    normalize_ipc_name,
    normalize_snip_menu_item,
    normalize_snip_menu_row,
    normalize_task_settings,
    populate_grouped_hotkey_action_combo,
    populate_grouped_snip_action_combo,
    resolve_snip_item_colors,
)
from screen_translate.ui.theme.style_sheet import StyleSheet
from screen_translate.ui.widgets import IconPickerButton, load_colored_qta_icon, load_qta_icon
from screen_translate.ui.widgets.smooth_scroll import attach_wheel_scroller

from .common import confirm_reset_defaults

_TRI_OPTIONS: tuple[tuple[str, str], ...] = (
    ("Use global default", "default"),
    ("Yes (force on)", "yes"),
    ("No (force off)", "no"),
)


def _make_tri_combo(value: str, parent: QWidget | None = None) -> ComboBox:
    combo = ComboBox(parent)
    for label, code in _TRI_OPTIONS:
        combo.addItem(label, userData=code)
    idx = combo.findData(str(value or "default").lower())
    combo.setCurrentIndex(max(0, idx))
    return combo


class HotkeyTaskDialog(QDialog):
    """Task workflow editor for a hotkey, quick-menu item, or Capture Toolbar item."""

    def __init__(
        self,
        controller: Any,
        binding: dict[str, Any],
        *,
        for_menu_item: bool = False,
        for_capture_toolbar: bool = False,
        is_new: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.controller = controller
        self._for_menu_item = for_menu_item
        self._for_capture_toolbar = for_capture_toolbar
        self._is_item_mode = for_menu_item or for_capture_toolbar
        self._is_new = is_new
        self._is_primary_menu_item = bool(binding.get("_is_primary", False))
        self._binding = copy.deepcopy(binding)
        default_act = "capture_translate" if for_capture_toolbar else ("grab_result" if for_menu_item else "snip")
        action = str(self._binding.get("action", default_act))
        self._task_settings = (
            normalize_task_settings(
                self._binding.get("task_settings"),
                "capture" if for_capture_toolbar else "snip",
            )
            if self._is_item_mode
            else binding_task_settings(self._binding)
        )

        title_target = str(
            self._binding.get("description") or self._binding.get("label") or action
        )
        if for_capture_toolbar:
            self.setWindowTitle(
                "Add Capture Toolbar Item" if is_new else f"Capture Toolbar Item — {title_target}"
            )
        elif for_menu_item:
            self.setWindowTitle(
                "Add Quick Menu Item" if is_new else f"Quick Menu Item — {title_target}"
            )
        else:
            self.setWindowTitle(
                "Add Hotkey Task" if is_new else f"Task settings for {title_target}"
            )
        self.resize(740, 560)
        StyleSheet.AUXILIARY_WINDOW.apply(self)

        self._cb_action: ComboBox | None = None
        self._cb_menu_action: ComboBox | None = None
        self._cb_menu_row: ComboBox | None = None
        self._ed_desc: LineEdit | None = None
        self._ed_menu_label: LineEdit | None = None
        self._chk_show_text: CheckBox | None = None
        self._chk_expand: CheckBox | None = None
        self._ed_shortcut: LineEdit | None = None
        self._ed_ipc: LineEdit | None = None
        self._btn_copy_ipc: PushButton | None = None
        self._btn_icon: IconPickerButton | None = None
        self._sp_delay: SpinBox | None = None
        self._chk_quick_menu: CheckBox | None = None
        self._cb_after_action: ComboBox | None = None
        self._button_color = str(self._binding.get("button_color", "auto") or "auto")
        self._icon_color = str(self._binding.get("icon_color", "auto") or "auto")
        self._text_color = str(self._binding.get("text_color", "auto") or "auto")
        self._cb_btn_color: ComboBox | None = None
        self._cb_icon_color: ComboBox | None = None
        self._cb_text_color: ComboBox | None = None
        self._preview_btn: PushButton | None = None
        self._custom_icon_chosen = bool(self._binding.get("icon"))

        self._build_ui()
        self._sync_override_states()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(12)

        body = QHBoxLayout()
        body.setSpacing(12)

        self._nav = QListWidget(self)
        self._nav.setFixedWidth(185)
        self._nav.setSpacing(2)
        attach_wheel_scroller(self._nav)
        self._stack = QStackedWidget(self)

        self._build_task_page()
        if self._is_item_mode:
            self._build_colors_page()
        self._build_visibility_page()
        self._build_language_page()
        self._build_sound_page()

        self._nav.currentRowChanged.connect(self._stack.setCurrentIndex)
        self._nav.setCurrentRow(0)

        body.addWidget(self._nav)
        body.addWidget(self._stack, 1)
        root.addLayout(body, 1)

        footer = QHBoxLayout()
        btn_reset = PushButton("Reset task defaults", self)
        btn_reset.clicked.connect(self._reset_task_defaults)
        btn_cancel = PushButton("Cancel", self)
        btn_cancel.clicked.connect(self.reject)
        btn_ok = PrimaryPushButton("Add" if self._is_new else "Apply", self)
        btn_ok.clicked.connect(self.accept)
        footer.addWidget(btn_reset)
        footer.addStretch(1)
        footer.addWidget(btn_cancel)
        footer.addWidget(btn_ok)
        root.addLayout(footer)

    def _add_page(self, title: str, icon_name: str, widget: QWidget) -> None:
        item = QListWidgetItem(load_qta_icon(icon_name), title)
        self._nav.addItem(item)
        self._stack.addWidget(widget)

    def _build_task_page(self) -> None:
        page = QWidget(self)
        vl = QVBoxLayout(page)
        vl.setContentsMargins(6, 4, 6, 4)
        vl.setSpacing(12)
        vl.addWidget(SubtitleLabel("Task & After-Capture Workflow", page))

        action = str(self._binding.get("action", "snip"))
        if not self._is_item_mode:
            form = QFormLayout()
            form.setSpacing(10)

            self._cb_action = ComboBox(page)
            populate_grouped_hotkey_action_combo(
                self._cb_action, self.controller.settings, action, with_icons=True
            )
            self._cb_action.currentIndexChanged.connect(self._on_action_changed)

            self._ed_desc = LineEdit(page)
            self._ed_desc.setPlaceholderText("Optional custom workflow name…")
            self._ed_desc.setText(str(self._binding.get("description", "")))

            from screen_translate.ui.pages.settings.hotkeys import ShortcutRecorderButton

            shortcut_row = QHBoxLayout()
            shortcut_row.setContentsMargins(0, 0, 0, 0)
            shortcut_row.setSpacing(6)
            self._ed_shortcut = LineEdit(page)
            self._ed_shortcut.setPlaceholderText("Optional global shortcut (e.g. ctrl+alt+g)")
            self._ed_shortcut.setText(str(self._binding.get("shortcut", "")))
            self._shortcut_recorder = ShortcutRecorderButton(page)
            self._shortcut_recorder.setObjectName("dialog_shortcut_recorder")
            self._shortcut_recorder.recorded.connect(self._ed_shortcut.setText)
            btn_clear_sc = ToolButton(load_qta_icon("mdi6.close"), page)
            btn_clear_sc.setFixedSize(32, 32)
            btn_clear_sc.setToolTip("Clear shortcut")
            btn_clear_sc.clicked.connect(self._ed_shortcut.clear)
            shortcut_row.addWidget(self._ed_shortcut, 1)
            shortcut_row.addWidget(self._shortcut_recorder)
            shortcut_row.addWidget(btn_clear_sc)

            ipc_row = QHBoxLayout()
            ipc_row.setContentsMargins(0, 0, 0, 0)
            ipc_row.setSpacing(6)
            self._ed_ipc = LineEdit(page)
            self._ed_ipc.setPlaceholderText("Optional custom IPC name (e.g. ja-lens)")
            self._ed_ipc.setText(str(self._binding.get("ipc_name", "")))
            self._btn_copy_ipc = PushButton("Copy CLI", page)
            self._btn_copy_ipc.setIcon(load_qta_icon("mdi6.content-copy"))
            self._btn_copy_ipc.clicked.connect(self._copy_ipc_command)
            ipc_row.addWidget(self._ed_ipc, 1)
            ipc_row.addWidget(self._btn_copy_ipc)

            default_ico = default_icon_for_action(action)
            self._btn_icon = IconPickerButton(
                str(self._binding.get("icon", "") or default_ico),
                default_icon=default_ico,
                parent=page,
            )

            self._sp_delay = SpinBox(page)
            self._sp_delay.setRange(0, 10000)
            self._sp_delay.setValue(int(self._binding.get("delay_ms", 0)))

            form.addRow("Task:", self._cb_action)
            form.addRow("Description:", self._ed_desc)
            form.addRow("Hotkey:", shortcut_row)
            form.addRow("IPC name:", ipc_row)
            form.addRow("Icon:", self._btn_icon)
            form.addRow("Delay (ms):", self._sp_delay)
            vl.addLayout(form)
        else:
            if self._for_capture_toolbar:
                from .capture_toolbar import populate_capture_toolbar_action_combo

                menu_action = str(self._binding.get("action", "capture_translate"))
                form = QFormLayout()
                form.setSpacing(10)

                self._cb_menu_action = ComboBox(page)
                populate_capture_toolbar_action_combo(
                    self._cb_menu_action,
                    self.controller.settings,
                    menu_action,
                    with_icons=True,
                )
                self._cb_menu_action.currentIndexChanged.connect(self._on_menu_action_changed)

                self._ed_menu_label = LineEdit(page)
                self._ed_menu_label.setPlaceholderText("Button label / tooltip (defaults to action name)")
                self._ed_menu_label.setText(str(self._binding.get("label", "")))
                self._ed_menu_label.textChanged.connect(self._refresh_color_preview)

                default_ico = default_icon_for_toolbar_action(menu_action)
                self._btn_icon = IconPickerButton(
                    str(self._binding.get("icon", "") or default_ico),
                    default_icon=default_ico,
                    parent=page,
                )
                self._btn_icon.icon_changed.connect(self._on_icon_picked)

                self._chk_show_text = CheckBox("Show text label next to icon", page)
                self._chk_show_text.setChecked(bool(self._binding.get("show_text", True)))
                self._chk_show_text.toggled.connect(self._refresh_color_preview)

                self._chk_expand = CheckBox("Expand to fill spare horizontal space", page)
                self._chk_expand.setChecked(bool(self._binding.get("expand", False)))

                self._cb_menu_row = ComboBox(page)
                for r_num in range(1, CAPTURE_TOOLBAR_MAX_ROWS + 1):
                    self._cb_menu_row.addItem(f"Row {r_num}", userData=r_num)
                row_val = normalize_capture_toolbar_row(self._binding.get("row", 1))
                self._cb_menu_row.setCurrentIndex(max(0, self._cb_menu_row.findData(row_val)))

                form.addRow("Control / Action:", self._cb_menu_action)
                form.addRow("Label / Tooltip:", self._ed_menu_label)
                form.addRow("Icon:", self._btn_icon)
                form.addRow("Row:", self._cb_menu_row)
                form.addRow("", self._chk_show_text)
                form.addRow("", self._chk_expand)
                vl.addLayout(form)
            else:
                menu_action = str(self._binding.get("action", "grab_result"))
                form = QFormLayout()
                form.setSpacing(10)

                self._cb_menu_action = ComboBox(page)
                populate_grouped_snip_action_combo(
                    self._cb_menu_action, self.controller.settings, menu_action, with_icons=True
                )
                self._cb_menu_action.currentIndexChanged.connect(self._on_menu_action_changed)

                self._ed_menu_label = LineEdit(page)
                self._ed_menu_label.setPlaceholderText("Button label (defaults to action name)")
                self._ed_menu_label.setText(str(self._binding.get("label", "")))
                self._ed_menu_label.textChanged.connect(self._refresh_color_preview)

                default_ico = default_icon_for_action(menu_action)
                self._btn_icon = IconPickerButton(
                    str(self._binding.get("icon", "") or default_ico),
                    default_icon=default_ico,
                    parent=page,
                )
                self._btn_icon.icon_changed.connect(self._on_icon_picked)

                self._chk_show_text = CheckBox("Show text label next to icon", page)
                self._chk_show_text.setChecked(bool(self._binding.get("show_text", True)))

                self._cb_menu_row = ComboBox(page)
                for r_num in range(1, SNIP_MENU_MAX_ROWS + 1):
                    self._cb_menu_row.addItem(f"Row {r_num}", userData=r_num)
                row_val = normalize_snip_menu_row(self._binding.get("row", 1))
                self._cb_menu_row.setCurrentIndex(max(0, self._cb_menu_row.findData(row_val)))

                form.addRow("Action:", self._cb_menu_action)
                form.addRow("Label:", self._ed_menu_label)
                form.addRow("Icon:", self._btn_icon)
                form.addRow("Row:", self._cb_menu_row)
                form.addRow("", self._chk_show_text)
                vl.addLayout(form)

        self._chk_override_after = CheckBox("Override after-capture tasks", page)
        self._chk_override_after.setChecked(
            bool(self._task_settings.get("override_after_capture", False))
        )
        self._chk_override_after.toggled.connect(self._sync_override_states)
        vl.addWidget(self._chk_override_after)

        self._after_box = QWidget(page)
        after_form = QFormLayout(self._after_box)
        after_form.setContentsMargins(16, 4, 0, 4)
        after_form.setSpacing(8)

        if not self._is_item_mode:
            self._chk_quick_menu = CheckBox(
                "Show quick task menu after capture", self._after_box
            )
            self._chk_quick_menu.setChecked(
                bool(self._task_settings.get("show_quick_menu", False))
            )
            self._chk_quick_menu.toggled.connect(self._sync_override_states)

            self._cb_after_action = ComboBox(self._after_box)
            for act_id, label in AFTER_CAPTURE_ACTIONS:
                self._cb_after_action.addItem(
                    label,
                    icon=load_qta_icon(default_icon_for_action(act_id)),
                    userData=act_id,
                )
            after_idx = self._cb_after_action.findData(
                str(self._task_settings.get("after_capture_action", "translate"))
            )
            self._cb_after_action.setCurrentIndex(max(0, after_idx))

            after_form.addRow(self._chk_quick_menu)
            after_form.addRow("Direct action:", self._cb_after_action)

        self._tri_copy_ocr = _make_tri_combo(
            str(self._task_settings.get("copy_ocr_text", "default")), self._after_box
        )
        self._tri_copy_trans = _make_tri_combo(
            str(self._task_settings.get("copy_translated_text", "default")),
            self._after_box,
        )
        self._tri_copy_img = _make_tri_combo(
            str(self._task_settings.get("copy_image", "default")), self._after_box
        )
        self._tri_save_img = _make_tri_combo(
            str(self._task_settings.get("save_image", "default")), self._after_box
        )
        self._tri_save_hist = _make_tri_combo(
            str(self._task_settings.get("save_history", "default")), self._after_box
        )

        after_form.addRow("Copy OCR text:", self._tri_copy_ocr)
        after_form.addRow("Copy translated result:", self._tri_copy_trans)
        after_form.addRow("Copy image to clipboard:", self._tri_copy_img)
        after_form.addRow("Save captured image:", self._tri_save_img)
        after_form.addRow("Save history entry:", self._tri_save_hist)

        vl.addWidget(self._after_box)
        vl.addStretch(1)
        self._add_page("Item" if self._is_item_mode else "Task", "mdi6.cog-outline", page)

    def _build_colors_page(self) -> None:
        page = QWidget(self)
        vl = QVBoxLayout(page)
        vl.setContentsMargins(6, 4, 6, 4)
        vl.setSpacing(12)
        vl.addWidget(SubtitleLabel("Button, Icon & Text Colors", page))

        hint = BodyLabel(
            "Named presets automatically adapt between Dark and Light themes. You can also pick custom hex colors.",
            page,
        )
        hint.setWordWrap(True)
        vl.addWidget(hint)

        form = QFormLayout()
        form.setSpacing(10)
        self._cb_btn_color, btn_row = self._make_color_row(
            page, SNIP_BUTTON_COLOR_PRESETS, self._button_color, is_background=True
        )
        self._cb_icon_color, icon_row = self._make_color_row(
            page, SNIP_FG_COLOR_PRESETS, self._icon_color, is_background=False
        )
        self._cb_text_color, text_row = self._make_color_row(
            page, SNIP_FG_COLOR_PRESETS, self._text_color, is_background=False
        )
        form.addRow("Button color:", btn_row)
        form.addRow("Icon color:", icon_row)
        form.addRow("Text color:", text_row)
        vl.addLayout(form)

        preview_row = QHBoxLayout()
        preview_row.addWidget(BodyLabel("Live preview:", page))
        self._preview_btn = PushButton(page)
        self._preview_btn.setIconSize(QSize(18, 18))
        preview_row.addWidget(self._preview_btn)
        preview_row.addStretch(1)
        vl.addLayout(preview_row)
        vl.addStretch(1)

        self._refresh_color_preview()
        self._add_page("Colors", "mdi6.palette-outline", page)

    def _make_color_row(
        self,
        parent: QWidget,
        presets: tuple[tuple[str, str, str, str], ...],
        current_value: str,
        *,
        is_background: bool,
    ) -> tuple[ComboBox, QWidget]:
        row = QWidget(parent)
        hl = QHBoxLayout(row)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(6)
        combo = ComboBox(row)
        for pid, label, _dark, _light in presets:
            combo.addItem(label, userData=pid)
        idx = combo.findData(current_value)
        if idx < 0 and current_value.startswith("#"):
            combo.addItem(f"Custom ({current_value.upper()})", userData=current_value)
            idx = combo.count() - 1
        combo.setCurrentIndex(max(0, idx))
        combo.currentIndexChanged.connect(
            lambda _i: self._on_color_combo_changed(combo, is_background=is_background)
        )
        pick_btn = PushButton("Custom…", row)
        pick_btn.clicked.connect(
            lambda _c=False: self._pick_custom_color(combo, is_background=is_background)
        )
        hl.addWidget(combo, 1)
        hl.addWidget(pick_btn)
        return combo, row

    def _on_color_combo_changed(self, combo: ComboBox, *, is_background: bool) -> None:
        val = str(combo.currentData() or "auto")
        if is_background:
            self._button_color = val
        elif combo is self._cb_icon_color:
            self._icon_color = val
        else:
            self._text_color = val
        self._refresh_color_preview()

    def _pick_custom_color(self, combo: ComboBox, *, is_background: bool) -> None:
        initial = QColor("#2563eb" if is_background else "#ffffff")
        chosen = QColorDialog.getColor(initial, self, "Choose Color")
        if not chosen.isValid():
            return
        hex_val = chosen.name().lower()
        existing = combo.findData(hex_val)
        if existing < 0:
            combo.addItem(f"Custom ({hex_val.upper()})", userData=hex_val)
            existing = combo.count() - 1
        combo.setCurrentIndex(existing)
        self._on_color_combo_changed(combo, is_background=is_background)

    def _refresh_color_preview(self) -> None:
        if self._preview_btn is None:
            return
        dark = isDarkTheme()
        accent = themeColor().name()
        action = (
            str(self._cb_menu_action.currentData() or "translate")
            if self._cb_menu_action is not None
            else str(self._binding.get("action", "translate"))
        )
        default_fallback = (
            default_label_for_toolbar_action(action, self.controller.settings)
            if self._for_capture_toolbar
            else dict(SNIP_MENU_ACTIONS).get(action, action)
        )
        label = (
            self._ed_menu_label.text().strip()
            if self._ed_menu_label is not None
            else str(self._binding.get("label", ""))
        ) or default_fallback
        icon_name = (
            self._btn_icon.icon_name()
            if self._btn_icon is not None
            else (
                default_icon_for_toolbar_action(action)
                if self._for_capture_toolbar
                else default_icon_for_action(action)
            )
        )
        is_primary = self._is_primary_menu_item and self._button_color in {"auto", "primary"}
        bg_hex, icon_hex, text_hex = resolve_snip_item_colors(
            {
                "button_color": self._button_color,
                "icon_color": self._icon_color,
                "text_color": self._text_color,
            },
            is_dark=dark,
            is_primary=is_primary,
            accent_hex=accent,
        )
        self._preview_btn.setText(label)
        self._preview_btn.setIcon(load_colored_qta_icon(icon_name, icon_hex))
        eff_bg = bg_hex or (accent if is_primary else "")
        eff_fg = text_hex or ("#111111" if is_primary and dark else ("#ffffff" if is_primary else ""))
        parts: list[str] = []
        if eff_bg:
            parts.append(f"background-color: {eff_bg};")
        if eff_fg:
            parts.append(f"color: {eff_fg};")
        qss = f"PushButton {{ {' '.join(parts)} }}" if parts else ""
        setCustomStyleSheet(self._preview_btn, qss, qss)

    def _on_icon_picked(self, _icon: str) -> None:
        self._custom_icon_chosen = True
        self._refresh_color_preview()

    def _on_menu_action_changed(self) -> None:
        if self._cb_menu_action is None:
            return
        action = str(self._cb_menu_action.currentData() or ("capture_translate" if self._for_capture_toolbar else "translate"))
        if self._btn_icon is not None:
            default_ico = (
                default_icon_for_toolbar_action(action)
                if self._for_capture_toolbar
                else default_icon_for_action(action)
            )
            self._btn_icon.set_default_icon(default_ico)
            if not self._custom_icon_chosen:
                self._btn_icon.set_icon_name(default_ico)
        if self._for_capture_toolbar and self._ed_menu_label is not None and self._is_new:
            self._ed_menu_label.setText(default_label_for_toolbar_action(action, self.controller.settings))
        self._sync_override_states()
        self._refresh_color_preview()

    def _build_visibility_page(self) -> None:
        page = QWidget(self)
        vl = QVBoxLayout(page)
        vl.setContentsMargins(6, 4, 6, 4)
        vl.setSpacing(12)
        vl.addWidget(SubtitleLabel("Window Visibility Flags", page))

        hint = BodyLabel(
            "Control whether Main Window, Query Window, and Result Window hide before capture or open after this task.",
            page,
        )
        hint.setWordWrap(True)
        vl.addWidget(hint)

        self._chk_override_vis = CheckBox("Override window visibility settings", page)
        self._chk_override_vis.setChecked(
            bool(self._task_settings.get("override_visibility", False))
        )
        self._chk_override_vis.toggled.connect(self._sync_override_states)
        vl.addWidget(self._chk_override_vis)

        self._vis_box = QWidget(page)
        form = QFormLayout(self._vis_box)
        form.setContentsMargins(16, 4, 0, 4)
        form.setSpacing(8)

        self._tri_hide_mw = _make_tri_combo(
            str(self._task_settings.get("hide_main_on_capture", "default")),
            self._vis_box,
        )
        self._tri_restore_mw = _make_tri_combo(
            str(self._task_settings.get("restore_main_after", "default")), self._vis_box
        )
        self._tri_hide_qw = _make_tri_combo(
            str(self._task_settings.get("hide_query_on_capture", "default")),
            self._vis_box,
        )
        self._tri_hide_rw = _make_tri_combo(
            str(self._task_settings.get("hide_result_on_capture", "default")),
            self._vis_box,
        )
        self._tri_show_qw = _make_tri_combo(
            str(self._task_settings.get("show_query_after", "default")), self._vis_box
        )
        self._tri_show_rw = _make_tri_combo(
            str(self._task_settings.get("show_result_after", "default")), self._vis_box
        )
        self._tri_update_mw = _make_tri_combo(
            str(self._task_settings.get("update_main_window", "default")), self._vis_box
        )

        form.addRow("Hide main window on capture:", self._tri_hide_mw)
        form.addRow("Restore main window after task:", self._tri_restore_mw)
        form.addRow("Hide query window on capture:", self._tri_hide_qw)
        form.addRow("Hide result window on capture:", self._tri_hide_rw)
        form.addRow("Show query window after task:", self._tri_show_qw)
        form.addRow("Show result window after task:", self._tri_show_rw)
        form.addRow("Update main window text boxes:", self._tri_update_mw)

        vl.addWidget(self._vis_box)
        vl.addStretch(1)
        self._add_page("Window Visibility", "mdi6.eye-outline", page)

    def _build_language_page(self) -> None:
        from screen_translate.ui.windows.quick_translate_popup import _friendly_engine_name

        page = QWidget(self)
        vl = QVBoxLayout(page)
        vl.setContentsMargins(6, 4, 6, 4)
        vl.setSpacing(12)
        vl.addWidget(SubtitleLabel("OCR & Translation Overrides", page))

        hint = BodyLabel(
            "Optionally override the OCR engine, translation engine, or source/target language for this task only.",
            page,
        )
        hint.setWordWrap(True)
        vl.addWidget(hint)

        self._chk_override_lang = CheckBox("Override OCR / translation settings", page)
        self._chk_override_lang.setChecked(
            bool(self._task_settings.get("override_languages", False))
        )
        self._chk_override_lang.toggled.connect(self._sync_override_states)
        vl.addWidget(self._chk_override_lang)

        self._lang_box = QWidget(page)
        form = QFormLayout(self._lang_box)
        form.setContentsMargins(16, 4, 0, 4)
        form.setSpacing(8)

        ocr_ctrl = getattr(self.controller, "ocr", None)
        self._cb_ocr_engine = ComboBox(self._lang_box)
        self._cb_ocr_engine.setMaxVisibleItems(10)
        self._cb_ocr_engine.addItem("Default (current OCR engine)", userData="")
        avail_fn = getattr(self.controller, "available_ocr_backend_names", None)
        ocr_list = list(avail_fn()) if callable(avail_fn) else list(OCR_ENGINES)
        for eng in ocr_list:
            if ocr_ctrl is not None and hasattr(ocr_ctrl, "is_ready") and not ocr_ctrl.is_ready(eng):
                label = f"{eng}  ⚠ (Not ready)"
            else:
                label = eng
            self._cb_ocr_engine.addItem(label, userData=eng)
        ocr_idx = self._cb_ocr_engine.findData(
            str(self._task_settings.get("ocr_engine", ""))
        )
        self._cb_ocr_engine.setCurrentIndex(max(0, ocr_idx))

        self._cb_trans_engine = ComboBox(self._lang_box)
        self._cb_trans_engine.setMaxVisibleItems(10)
        self._cb_trans_engine.addItem(
            "Default (current translation engine)", userData=""
        )
        names = (
            list(self.controller.available_backend_names())
            if hasattr(self.controller, "available_backend_names")
            else ["None"]
        )
        for name in names:
            if name == "None":
                continue
            self._cb_trans_engine.addItem(_friendly_engine_name(name), userData=name)
        self._cb_trans_engine.addItem("OCR Only (No Translation)", userData="None")
        saved_trans = str(self._task_settings.get("translation_engine", ""))
        trans_idx = self._cb_trans_engine.findData(saved_trans)
        if trans_idx < 0 and saved_trans:
            self._cb_trans_engine.addItem(_friendly_engine_name(saved_trans), userData=saved_trans)
            trans_idx = self._cb_trans_engine.count() - 1
        self._cb_trans_engine.setCurrentIndex(max(0, trans_idx))
        self._cb_trans_engine.currentIndexChanged.connect(self._on_override_trans_engine_changed)

        self._cb_source = ComboBox(self._lang_box)
        self._cb_source.setMaxVisibleItems(10)

        self._cb_target = ComboBox(self._lang_box)
        self._cb_target.setMaxVisibleItems(10)

        self._populate_language_override_combos(
            selected_source=str(self._task_settings.get("source_lang", "")),
            selected_target=str(self._task_settings.get("target_lang", "")),
        )

        form.addRow("OCR engine:", self._cb_ocr_engine)
        form.addRow("Translation engine:", self._cb_trans_engine)
        form.addRow("Source language:", self._cb_source)
        form.addRow("Target language:", self._cb_target)

        vl.addWidget(self._lang_box)
        vl.addStretch(1)
        self._add_page("OCR & Translation", "mdi6.translate", page)

    def _build_sound_page(self) -> None:
        page = QWidget(self)
        vl = QVBoxLayout(page)
        vl.setContentsMargins(6, 4, 6, 4)
        vl.setSpacing(12)
        vl.addWidget(SubtitleLabel("Sound Feedback Override", page))

        hint = BodyLabel(
            "Override global sound feedback rules for this task: force sound on, mute it, or pick a custom sound.",
            page,
        )
        hint.setWordWrap(True)
        vl.addWidget(hint)

        self._chk_override_sound = CheckBox("Override global sound feedback settings", page)
        self._chk_override_sound.setChecked(
            bool(self._task_settings.get("override_sound", False))
        )
        self._chk_override_sound.toggled.connect(self._sync_override_states)
        vl.addWidget(self._chk_override_sound)

        self._sound_box = QWidget(page)
        form = QFormLayout(self._sound_box)
        form.setContentsMargins(16, 4, 0, 4)
        form.setSpacing(8)

        self._tri_sound_enabled = _make_tri_combo(
            str(self._task_settings.get("sound_enabled", "default")),
            self._sound_box,
        )

        sound_row = QHBoxLayout()
        sound_row.setContentsMargins(0, 0, 0, 0)
        sound_row.setSpacing(6)
        self._cb_sound_file = ComboBox(self._sound_box)
        self._cb_sound_file.setMaxVisibleItems(10)
        self._cb_sound_file.addItem("Use action default", userData="")
        for sid, slabel, _rel in BUILTIN_SOUNDS:
            self._cb_sound_file.addItem(slabel, userData=sid)
        cur_sound = str(self._task_settings.get("sound_file", "") or "").strip()
        s_idx = self._cb_sound_file.findData(cur_sound)
        if s_idx < 0 and cur_sound:
            self._cb_sound_file.addItem(
                f"Custom: {sound_display_label(cur_sound)}", userData=cur_sound
            )
            s_idx = self._cb_sound_file.count() - 1
        self._cb_sound_file.setCurrentIndex(max(0, s_idx))

        btn_browse = PushButton("Browse…", self._sound_box)
        btn_browse.clicked.connect(self._browse_task_sound)
        btn_test = ToolButton(load_qta_icon("mdi6.play-outline"), self._sound_box)
        btn_test.setToolTip("Preview selected sound")
        btn_test.clicked.connect(self._preview_task_sound)

        sound_row.addWidget(self._cb_sound_file, 1)
        sound_row.addWidget(btn_browse)
        sound_row.addWidget(btn_test)

        form.addRow("Play sound:", self._tri_sound_enabled)
        form.addRow("Sound effect:", sound_row)
        vl.addWidget(self._sound_box)
        vl.addStretch(1)
        self._add_page("Sound", "mdi6.volume-high", page)

    def _browse_task_sound(self) -> None:
        cur = str(self._cb_sound_file.currentData() or "").strip()
        start_dir = str(Path(cur).parent) if cur and cur not in BUILTIN_SOUND_MAP else ""
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            "Choose Sound File (.wav)",
            start_dir,
            "WAV Audio (*.wav)",
        )
        if not chosen:
            return
        idx = self._cb_sound_file.findData(chosen)
        if idx < 0:
            self._cb_sound_file.addItem(
                f"Custom: {sound_display_label(chosen)}", userData=chosen
            )
            idx = self._cb_sound_file.count() - 1
        self._cb_sound_file.setCurrentIndex(max(0, idx))

    def _preview_task_sound(self) -> None:
        spec = str(self._cb_sound_file.currentData() or "").strip() or "soft_chime"
        try:
            vol = int(self.controller.settings.get("sound_feedback_volume", 80))
        except Exception:
            vol = 80
        play_sound_preview(spec, vol)

    def _populate_language_override_combos(
        self,
        *,
        selected_source: str | None = None,
        selected_target: str | None = None,
    ) -> None:
        from screen_translate.ui.pages.main_window import _cached_pycountry_language_name

        cur_src = selected_source if selected_source is not None else str(self._cb_source.currentData() or "")
        cur_tgt = selected_target if selected_target is not None else str(self._cb_target.currentData() or "")

        chosen_eng = str(self._cb_trans_engine.currentData() or "").strip()
        if not chosen_eng or chosen_eng == "None":
            chosen_eng = (
                self.controller.active_backend_name()
                if hasattr(self.controller, "active_backend_name")
                else ""
            )
            if chosen_eng == "None" and hasattr(self.controller, "settings"):
                chosen_eng = str(self.controller.settings.get("last_translation_engine", ""))

        backends = getattr(self.controller, "_backends", {})
        backend = backends.get(chosen_eng) if isinstance(backends, dict) else None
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
                return "Auto Detect (auto)"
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

        self._cb_source.clear()
        self._cb_source.addItem("Default (current app language)", userData="")
        for code in sorted_src:
            self._cb_source.addItem(_lang_label(code), userData=code)
        src_idx = self._cb_source.findData(cur_src)
        if src_idx < 0 and cur_src:
            self._cb_source.addItem(_lang_label(cur_src), userData=cur_src)
            src_idx = self._cb_source.count() - 1
        self._cb_source.setCurrentIndex(max(0, src_idx))

        self._cb_target.clear()
        self._cb_target.addItem("Default (current app language)", userData="")
        for code in sorted_tgt:
            self._cb_target.addItem(_lang_label(code), userData=code)
        tgt_idx = self._cb_target.findData(cur_tgt)
        if tgt_idx < 0 and cur_tgt:
            self._cb_target.addItem(_lang_label(cur_tgt), userData=cur_tgt)
            tgt_idx = self._cb_target.count() - 1
        self._cb_target.setCurrentIndex(max(0, tgt_idx))

    def _on_override_trans_engine_changed(self, _index: int) -> None:
        self._populate_language_override_combos()
        self._sync_override_states()

    def _copy_ipc_command(self) -> None:
        action = str(self._cb_action.currentData() or "snip") if self._cb_action is not None else "snip"
        custom = normalize_ipc_name(self._ed_ipc.text()) if self._ed_ipc is not None else ""
        target = custom or HOTKEY_ACTION_CLI.get(action, action)
        clipboard = QApplication.clipboard()
        if clipboard is not None and target:
            clipboard.setText(f"screen-translate --action {target}")

    def _on_action_changed(self) -> None:
        if self._cb_action is None or self._btn_icon is None:
            return
        action = str(self._cb_action.currentData() or "snip")
        default_ico = default_icon_for_action(action)
        self._btn_icon.set_default_icon(default_ico)
        if not self._binding.get("icon"):
            self._btn_icon.set_icon_name(default_ico)

    def _sync_override_states(self) -> None:
        menu_action = (
            str(self._cb_menu_action.currentData() or ("capture_translate" if self._for_capture_toolbar else "translate"))
            if self._cb_menu_action is not None
            else ""
        )
        if self._for_capture_toolbar:
            if self._ed_menu_label is not None:
                self._ed_menu_label.setEnabled(toolbar_action_supports_label(menu_action))
            if self._btn_icon is not None:
                self._btn_icon.setEnabled(toolbar_action_supports_icon(menu_action))
            if self._chk_show_text is not None:
                self._chk_show_text.setEnabled(toolbar_action_supports_text(menu_action))
                if not toolbar_action_supports_text(menu_action):
                    self._chk_show_text.setChecked(False)
            if self._chk_expand is not None:
                self._chk_expand.setEnabled(toolbar_action_supports_expand(menu_action))
                if not toolbar_action_supports_expand(menu_action):
                    self._chk_expand.setChecked(False)
            supports_colors = toolbar_action_supports_colors(menu_action)
            for combo in (self._cb_btn_color, self._cb_icon_color, self._cb_text_color):
                if combo is not None:
                    combo.setEnabled(supports_colors)
            supports_workflow = toolbar_action_supports_workflow(menu_action)
        else:
            supports_workflow = not (
                self._for_menu_item and menu_action in ({"reselect", "cancel"} | SNIP_MENU_CONTROL_IDS)
            )
        self._chk_override_after.setEnabled(supports_workflow)
        after_on = supports_workflow and self._chk_override_after.isChecked()
        self._after_box.setEnabled(after_on)
        if self._cb_after_action is not None and self._chk_quick_menu is not None:
            self._cb_after_action.setEnabled(
                after_on and not self._chk_quick_menu.isChecked()
            )
        self._chk_override_vis.setEnabled(supports_workflow)
        self._vis_box.setEnabled(supports_workflow and self._chk_override_vis.isChecked())
        self._chk_override_lang.setEnabled(supports_workflow)
        lang_on = supports_workflow and self._chk_override_lang.isChecked()
        self._lang_box.setEnabled(lang_on)
        no_trans_override = str(self._cb_trans_engine.currentData() or "") == "None"
        self._cb_target.setEnabled(lang_on and not no_trans_override)
        self._chk_override_sound.setEnabled(supports_workflow)
        self._sound_box.setEnabled(supports_workflow and self._chk_override_sound.isChecked())

    def _reset_task_defaults(self) -> None:
        if not confirm_reset_defaults(
            self,
            "Reset Task Defaults?",
            "Restore this task's workflow, visibility flags, and overrides to defaults?",
        ):
            return
        action = (
            "snip"
            if self._is_item_mode or self._cb_action is None
            else str(self._cb_action.currentData() or "snip")
        )
        defaults = default_task_settings(action)
        self._chk_override_after.setChecked(False)
        if self._chk_quick_menu is not None:
            self._chk_quick_menu.setChecked(bool(defaults["show_quick_menu"]))
        if self._cb_after_action is not None:
            self._cb_after_action.setCurrentIndex(
                max(0, self._cb_after_action.findData(defaults["after_capture_action"]))
            )
        for combo in (
            self._tri_copy_ocr,
            self._tri_copy_trans,
            self._tri_copy_img,
            self._tri_save_img,
            self._tri_save_hist,
            self._tri_hide_mw,
            self._tri_restore_mw,
            self._tri_hide_qw,
            self._tri_hide_rw,
            self._tri_show_qw,
            self._tri_show_rw,
            self._tri_update_mw,
        ):
            combo.setCurrentIndex(0)
        self._chk_override_vis.setChecked(False)
        self._chk_override_lang.setChecked(False)
        self._chk_override_sound.setChecked(False)
        self._tri_sound_enabled.setCurrentIndex(0)
        self._cb_sound_file.setCurrentIndex(0)
        self._cb_ocr_engine.setCurrentIndex(0)
        self._cb_trans_engine.setCurrentIndex(0)
        self._cb_source.setCurrentIndex(0)
        self._cb_target.setCurrentIndex(0)
        if not self._is_item_mode and self._ed_desc is not None and self._btn_icon is not None:
            self._ed_desc.clear()
            if self._ed_ipc is not None:
                self._ed_ipc.clear()
            self._btn_icon.set_icon_name(default_icon_for_action(action))
        elif self._is_item_mode:
            if self._cb_menu_row is not None:
                self._cb_menu_row.setCurrentIndex(0)
            if self._chk_expand is not None:
                self._chk_expand.setChecked(False)
            self._button_color = "auto"
            self._icon_color = "auto"
            self._text_color = "auto"
            for combo in (self._cb_btn_color, self._cb_icon_color, self._cb_text_color):
                if combo is not None:
                    combo.setCurrentIndex(0)
            self._refresh_color_preview()
        self._sync_override_states()

    def result_task_settings(self) -> dict[str, Any]:
        action = (
            ("capture" if self._for_capture_toolbar else "snip")
            if self._is_item_mode or self._cb_action is None
            else str(self._cb_action.currentData() or "snip")
        )
        return normalize_task_settings(
            {
                "override_after_capture": self._chk_override_after.isChecked(),
                "show_quick_menu": (
                    self._chk_quick_menu.isChecked()
                    if self._chk_quick_menu is not None
                    else False
                ),
                "after_capture_action": (
                    str(self._cb_after_action.currentData() or "translate")
                    if self._cb_after_action is not None
                    else "translate"
                ),
                "copy_ocr_text": str(self._tri_copy_ocr.currentData() or "default"),
                "copy_translated_text": str(
                    self._tri_copy_trans.currentData() or "default"
                ),
                "copy_image": str(self._tri_copy_img.currentData() or "default"),
                "save_image": str(self._tri_save_img.currentData() or "default"),
                "save_history": str(self._tri_save_hist.currentData() or "default"),
                "override_visibility": self._chk_override_vis.isChecked(),
                "hide_main_on_capture": str(
                    self._tri_hide_mw.currentData() or "default"
                ),
                "restore_main_after": str(
                    self._tri_restore_mw.currentData() or "default"
                ),
                "hide_query_on_capture": str(
                    self._tri_hide_qw.currentData() or "default"
                ),
                "hide_result_on_capture": str(
                    self._tri_hide_rw.currentData() or "default"
                ),
                "show_query_after": str(self._tri_show_qw.currentData() or "default"),
                "show_result_after": str(self._tri_show_rw.currentData() or "default"),
                "update_main_window": str(
                    self._tri_update_mw.currentData() or "default"
                ),
                "override_languages": self._chk_override_lang.isChecked(),
                "ocr_engine": str(self._cb_ocr_engine.currentData() or ""),
                "translation_engine": str(self._cb_trans_engine.currentData() or ""),
                "source_lang": str(self._cb_source.currentData() or "").strip(),
                "target_lang": str(self._cb_target.currentData() or "").strip(),
                "override_sound": self._chk_override_sound.isChecked(),
                "sound_enabled": str(self._tri_sound_enabled.currentData() or "default"),
                "sound_file": str(self._cb_sound_file.currentData() or "").strip(),
            },
            action,
        )

    def result_binding(self) -> dict[str, Any]:
        action = str(self._cb_action.currentData() or "snip") if self._cb_action is not None else "snip"
        updated = copy.deepcopy(self._binding)
        updated["action"] = action
        updated["description"] = self._ed_desc.text().strip() if self._ed_desc is not None else ""
        if self._ed_shortcut is not None:
            updated["shortcut"] = self._ed_shortcut.text().strip().lower()
        updated["ipc_name"] = normalize_ipc_name(self._ed_ipc.text()) if self._ed_ipc is not None else ""
        updated["icon"] = (
            self._btn_icon.icon_name()
            if self._btn_icon is not None
            else default_icon_for_action(action)
        )
        updated["delay_ms"] = int(self._sp_delay.value()) if self._sp_delay is not None else 0
        updated["task_settings"] = self.result_task_settings()
        return normalize_binding(updated) or updated

    def result_menu_item(self) -> dict[str, Any]:
        action = (
            str(self._cb_menu_action.currentData() or "translate")
            if self._cb_menu_action is not None
            else str(self._binding.get("action", "translate"))
        )
        raw = {
            "id": str(self._binding.get("id", "") or f"custom_{action}"),
            "label": (
                self._ed_menu_label.text().strip()
                if self._ed_menu_label is not None
                else str(self._binding.get("label", ""))
            ),
            "action": action,
            "icon": (
                self._btn_icon.icon_name()
                if self._btn_icon is not None
                else default_icon_for_action(action)
            ),
            "show_text": (
                self._chk_show_text.isChecked()
                if self._chk_show_text is not None
                else bool(self._binding.get("show_text", True))
            ),
            "row": (
                normalize_snip_menu_row(self._cb_menu_row.currentData())
                if self._cb_menu_row is not None
                else normalize_snip_menu_row(self._binding.get("row", 1))
            ),
            "enabled": bool(self._binding.get("enabled", True)),
            "button_color": self._button_color,
            "icon_color": self._icon_color,
            "text_color": self._text_color,
            "task_settings": self.result_task_settings(),
        }
        return normalize_snip_menu_item(raw) or raw

    def result_capture_toolbar_item(self) -> dict[str, Any]:
        action = (
            str(self._cb_menu_action.currentData() or "capture_translate")
            if self._cb_menu_action is not None
            else str(self._binding.get("action", "capture_translate"))
        )
        raw = {
            "id": str(self._binding.get("id", "") or f"cap_{action}"),
            "label": (
                self._ed_menu_label.text().strip()
                if self._ed_menu_label is not None
                else str(self._binding.get("label", ""))
            ),
            "action": action,
            "icon": (
                self._btn_icon.icon_name()
                if self._btn_icon is not None
                else default_icon_for_toolbar_action(action)
            ),
            "show_text": (
                self._chk_show_text.isChecked()
                if self._chk_show_text is not None
                else bool(self._binding.get("show_text", True))
            ),
            "expand": (
                self._chk_expand.isChecked()
                if self._chk_expand is not None
                else bool(self._binding.get("expand", False))
            ),
            "row": (
                normalize_capture_toolbar_row(self._cb_menu_row.currentData())
                if self._cb_menu_row is not None
                else normalize_capture_toolbar_row(self._binding.get("row", 1))
            ),
            "enabled": bool(self._binding.get("enabled", True)),
            "button_color": self._button_color,
            "icon_color": self._icon_color,
            "text_color": self._text_color,
            "task_settings": self.result_task_settings(),
        }
        return normalize_capture_toolbar_item(raw, settings=self.controller.settings) or raw


class CaptureToolbarItemDialog(HotkeyTaskDialog):
    """Unified Add / Edit dialog for Capture Window toolbar items."""

    def __init__(
        self,
        controller: Any,
        item: dict[str, Any] | None = None,
        *,
        is_new: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        template = item or {
            "id": "cap_custom_translate",
            "label": "Capture & Translate",
            "action": "capture_translate",
            "icon": default_icon_for_toolbar_action("capture_translate"),
            "row": 1,
            "show_text": True,
            "expand": False,
            "enabled": True,
        }
        super().__init__(
            controller,
            template,
            for_capture_toolbar=True,
            is_new=is_new,
            parent=parent,
        )

    def result_item(self) -> dict[str, Any]:
        return self.result_capture_toolbar_item()


class SnipMenuEditorDialog(QDialog):
    """Modal wrapper around SnipMenuEditorWidget for standalone contexts."""

    def __init__(self, controller: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.controller = controller
        self.setWindowTitle("Customize Snip Quick Task Menu")
        self.resize(840, 480)
        StyleSheet.AUXILIARY_WINDOW.apply(self)

        from .snip_menu import SnipMenuEditorWidget

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        self.editor = SnipMenuEditorWidget(controller, self, auto_save=False)
        self.table = self.editor.table
        layout.addWidget(self.editor, 1)

        footer = QHBoxLayout()
        footer.addStretch(1)
        btn_cancel = PushButton("Cancel", self)
        btn_cancel.clicked.connect(self.reject)
        btn_save = PrimaryPushButton("Save", self)
        btn_save.clicked.connect(self._save_and_accept)
        footer.addWidget(btn_cancel)
        footer.addWidget(btn_save)
        layout.addLayout(footer)

    def _add_item(self) -> None:
        self.editor._add_item()

    def _save_and_accept(self) -> None:
        self.editor.save()
        self.accept()

