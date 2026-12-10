"""Snip Quick Menu settings page and reusable editor widget."""

from __future__ import annotations

import copy
from typing import Any

from PyQt6.QtCore import QEvent, QObject, QSize, Qt
from PyQt6.QtGui import QColor, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QColorDialog,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CardWidget,
    CheckBox,
    ComboBox,
    LineEdit,
    PrimaryPushButton,
    PushButton,
    StrongBodyLabel,
    TableWidget,
    ToolButton,
    isDarkTheme,
    setCustomStyleSheet,
    themeColor,
)

from screen_translate.config.settings import DEFAULTS
from screen_translate.ui.hotkeys import (
    SNIP_BUTTON_COLOR_PRESETS,
    SNIP_FG_COLOR_PRESETS,
    color_choice_label,
    default_icon_for_action,
    default_snip_menu_items,
    load_snip_menu_items,
    normalize_snip_menu_item,
    populate_grouped_snip_action_combo,
    resolve_snip_item_colors,
    save_snip_menu_items,
)
from screen_translate.ui.theme.style_sheet import StyleSheet
from screen_translate.ui.widgets import (
    IconPickerToolButton,
    load_colored_qta_icon,
    load_qta_icon,
)

from .common import confirm_action, confirm_reset_defaults
from .custom_task_dialog import CustomActionsManagerDialog
from .hotkey_task_dialog import HotkeyTaskDialog


def _make_color_swatch_icon(bg_hex: str | None, fg_hex: str) -> QIcon:
    """Paint a compact dual-tone swatch showing button fill and foreground color."""
    pix = QPixmap(16, 16)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    fill = QColor(bg_hex) if bg_hex else QColor(128, 128, 136, 90)
    painter.setBrush(fill)
    painter.setPen(QColor(160, 160, 168, 140))
    painter.drawRoundedRect(1, 1, 14, 14, 4, 4)
    painter.setBrush(QColor(fg_hex))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawEllipse(5, 5, 6, 6)
    painter.end()
    return QIcon(pix)


class SnipItemStyleDialog(QDialog):
    """Dialog for picking adaptive Dark/Light presets or custom colors for a snip button."""

    def __init__(
        self,
        entry: dict[str, Any],
        *,
        is_primary: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._entry = copy.deepcopy(entry)
        self._is_primary = is_primary
        self.setWindowTitle(f"Button Colors — {entry.get('label') or entry.get('action')}")
        self.resize(480, 320)
        StyleSheet.AUXILIARY_WINDOW.apply(self)

        self._button_color = str(entry.get("button_color", "auto") or "auto")
        self._icon_color = str(entry.get("icon_color", "auto") or "auto")
        self._text_color = str(entry.get("text_color", "auto") or "auto")

        self._build_ui()
        self._refresh_preview()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        hint = BodyLabel(
            "Named presets automatically adapt between Dark and Light themes. You can also pick a custom hex color.",
            self,
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)

        form = QFormLayout()
        form.setSpacing(10)

        self._cb_btn, btn_row = self._make_color_row(
            SNIP_BUTTON_COLOR_PRESETS,
            self._button_color,
            is_background=True,
        )
        self._cb_icon, icon_row = self._make_color_row(
            SNIP_FG_COLOR_PRESETS,
            self._icon_color,
            is_background=False,
        )
        self._cb_text, text_row = self._make_color_row(
            SNIP_FG_COLOR_PRESETS,
            self._text_color,
            is_background=False,
        )

        form.addRow("Button color:", btn_row)
        form.addRow("Icon color:", icon_row)
        form.addRow("Text color:", text_row)
        layout.addLayout(form)

        preview_row = QHBoxLayout()
        preview_row.addWidget(BodyLabel("Live preview:", self))
        self._preview_btn = PushButton(self)
        self._preview_btn.setText(str(self._entry.get("label") or self._entry.get("action")))
        self._preview_btn.setIconSize(QSize(18, 18))
        preview_row.addWidget(self._preview_btn)
        preview_row.addStretch(1)
        layout.addLayout(preview_row)

        layout.addStretch(1)

        footer = QHBoxLayout()
        btn_reset = PushButton("Reset colors", self)
        btn_reset.clicked.connect(self._reset_colors)
        btn_cancel = PushButton("Cancel", self)
        btn_cancel.clicked.connect(self.reject)
        btn_apply = PrimaryPushButton("Apply", self)
        btn_apply.clicked.connect(self.accept)
        footer.addWidget(btn_reset)
        footer.addStretch(1)
        footer.addWidget(btn_cancel)
        footer.addWidget(btn_apply)
        layout.addLayout(footer)

    def _make_color_row(
        self,
        presets: tuple[tuple[str, str, str, str], ...],
        current_value: str,
        *,
        is_background: bool,
    ) -> tuple[ComboBox, QWidget]:
        row = QWidget(self)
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
        combo.currentIndexChanged.connect(lambda _i: self._on_combo_changed(combo, is_background=is_background))

        pick_btn = PushButton("Custom…", row)
        pick_btn.clicked.connect(lambda _c=False: self._pick_custom_color(combo, is_background=is_background))

        hl.addWidget(combo, 1)
        hl.addWidget(pick_btn)
        return combo, row

    def _on_combo_changed(self, combo: ComboBox, *, is_background: bool) -> None:
        val = str(combo.currentData() or "auto")
        if is_background:
            self._button_color = val
        elif combo is self._cb_icon:
            self._icon_color = val
        else:
            self._text_color = val
        self._refresh_preview()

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
        self._on_combo_changed(combo, is_background=is_background)

    def _reset_colors(self) -> None:
        self._button_color = "auto"
        self._icon_color = "auto"
        self._text_color = "auto"
        for combo in (self._cb_btn, self._cb_icon, self._cb_text):
            combo.setCurrentIndex(0)
        self._refresh_preview()

    def _refresh_preview(self) -> None:
        dark = isDarkTheme()
        accent = themeColor().name()
        preview_entry = {
            **self._entry,
            "button_color": self._button_color,
            "icon_color": self._icon_color,
            "text_color": self._text_color,
        }
        is_primary = self._is_primary and self._button_color in {"auto", "primary"}
        bg_hex, icon_hex, text_hex = resolve_snip_item_colors(
            preview_entry,
            is_dark=dark,
            is_primary=is_primary,
            accent_hex=accent,
        )
        icon_name = str(self._entry.get("icon") or default_icon_for_action(str(self._entry.get("action", "translate"))))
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

    def result_colors(self) -> tuple[str, str, str]:
        return self._button_color, self._icon_color, self._text_color


class SnipMenuItemAddDialog(HotkeyTaskDialog):
    """Unified add dialog for Quick Menu items (same layout as Hotkey Task dialog)."""

    def __init__(self, controller: Any, parent: QWidget | None = None) -> None:
        template = {
            "id": "custom_grab_result",
            "label": "Grab Result",
            "action": "grab_result",
            "icon": default_icon_for_action("grab_result"),
            "show_text": True,
            "enabled": True,
        }
        super().__init__(
            controller,
            template,
            for_menu_item=True,
            is_new=True,
            parent=parent,
        )

    def result_item(self) -> dict[str, Any]:
        return self.result_menu_item()


class SnipMenuEditorWidget(QWidget):
    """Customizable Snip Quick Task Menu editor."""

    def __init__(
        self,
        controller: Any,
        parent: QWidget | None = None,
        *,
        auto_save: bool = True,
    ) -> None:
        super().__init__(parent)
        self.controller = controller
        self.s = controller.settings
        self._auto_save = auto_save
        self._loading = False
        self._items = load_snip_menu_items(self.s)

        self._build_ui()
        self.reload_from_settings()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        hint = BodyLabel(
            "Customize the buttons shown after selecting a snip area: toggle visibility, assign rows (max 2), add Row 2 dropdowns, rename labels, pick custom icons, or attach workflow overrides.",
            self,
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)

        layout_card = CardWidget(self)
        card_vl = QVBoxLayout(layout_card)
        card_vl.setContentsMargins(12, 10, 12, 10)
        card_vl.setSpacing(6)

        row_top = QHBoxLayout()
        row_top.setSpacing(8)
        row_top.addWidget(StrongBodyLabel("Quick Menu Rows:", layout_card))
        self.cb_max_rows = ComboBox(layout_card)
        self.cb_max_rows.setObjectName("snip_menu_max_rows_combo")
        self.cb_max_rows.addItem("1 Row", userData=1)
        self.cb_max_rows.addItem("2 Rows (Max)", userData=2)
        self.cb_max_rows.currentIndexChanged.connect(self._on_layout_options_changed)
        row_top.addWidget(self.cb_max_rows)
        row_top.addStretch(1)
        card_vl.addLayout(row_top)

        row_dd = QHBoxLayout()
        row_dd.setSpacing(12)
        row_dd.addWidget(BodyLabel("Row 2 Dropdowns:", layout_card))
        self.chk_show_ocr_dropdown = CheckBox("OCR Engine", layout_card)
        self.chk_show_ocr_dropdown.setObjectName("snip_menu_chk_ocr_dropdown")
        self.chk_show_source_dropdown = CheckBox("Language From", layout_card)
        self.chk_show_source_dropdown.setObjectName("snip_menu_chk_source_dropdown")
        self.chk_show_target_dropdown = CheckBox("Language To", layout_card)
        self.chk_show_target_dropdown.setObjectName("snip_menu_chk_target_dropdown")
        for chk in (
            self.chk_show_ocr_dropdown,
            self.chk_show_source_dropdown,
            self.chk_show_target_dropdown,
        ):
            chk.toggled.connect(self._on_layout_options_changed)
            row_dd.addWidget(chk)
        row_dd.addStretch(1)
        card_vl.addLayout(row_dd)
        layout.addWidget(layout_card)

        toolbar = QHBoxLayout()
        toolbar.setContentsMargins(0, 0, 0, 0)
        toolbar.setSpacing(6)

        self.btn_add = PushButton("Add", self)
        self.btn_add.setIcon(load_qta_icon("mdi6.plus"))
        self.btn_add.clicked.connect(self._add_item)

        self.btn_remove = PushButton("Remove", self)
        self.btn_remove.setIcon(load_qta_icon("mdi6.delete-outline"))
        self.btn_remove.clicked.connect(self._remove_selected)

        self.btn_edit_item = PushButton("Edit", self)
        self.btn_edit_item.setIcon(load_qta_icon("mdi6.cog-outline"))
        self.btn_edit_item.clicked.connect(self._edit_selected_item)

        self.btn_duplicate = PushButton("Duplicate", self)
        self.btn_duplicate.setIcon(load_qta_icon("mdi6.content-copy"))
        self.btn_duplicate.clicked.connect(self._duplicate_selected)

        self.btn_up = ToolButton(load_qta_icon("mdi6.chevron-up"), self)
        self.btn_up.setToolTip("Move up")
        self.btn_up.clicked.connect(lambda: self._move_selected(-1))

        self.btn_down = ToolButton(load_qta_icon("mdi6.chevron-down"), self)
        self.btn_down.setToolTip("Move down")
        self.btn_down.clicked.connect(lambda: self._move_selected(1))

        self.btn_custom_actions = PushButton("Custom Tasks", self)
        self.btn_custom_actions.setObjectName("snip_custom_actions_button")
        self.btn_custom_actions.setIcon(load_qta_icon("mdi6.star-plus-outline"))
        self.btn_custom_actions.setToolTip(
            "Create or edit reusable custom tasks for Hotkeys and Quick Menu"
        )
        self.btn_custom_actions.clicked.connect(self._open_custom_actions_manager)

        self.btn_reset = PushButton("Reset", self)
        self.btn_reset.setIcon(load_qta_icon("mdi6.refresh"))
        self.btn_reset.clicked.connect(self._reset_defaults)

        for btn in (
            self.btn_add,
            self.btn_remove,
            self.btn_edit_item,
            self.btn_duplicate,
            self.btn_up,
            self.btn_down,
        ):
            toolbar.addWidget(btn)
        toolbar.addStretch(1)
        toolbar.addWidget(self.btn_custom_actions)
        toolbar.addWidget(self.btn_reset)
        layout.addLayout(toolbar)

        self.table = TableWidget(self)
        self.table.setObjectName("snip_menu_editor_table")
        self.table.setBorderVisible(True)
        self.table.setBorderRadius(8)
        self.table.setColumnCount(9)
        self.table.setHorizontalHeaderLabels(
            ["On", "Icon", "Label", "Action", "Row", "Text", "Colors", "Workflow", ""]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(TableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(TableWidget.SelectionMode.SingleSelection)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        header = self.table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(1, 56)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(7, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(8, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setColumnWidth(2, 160)
        self.table.setColumnWidth(3, 210)
        self.table.setMinimumHeight(300)
        self.table.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.table.itemSelectionChanged.connect(self._sync_toolbar_buttons)
        self.table.cellDoubleClicked.connect(lambda row, _col: self.edit_item_at(row))
        self.table.viewport().installEventFilter(self)
        layout.addWidget(self.table, 1)

    def eventFilter(self, watched: QObject | None, event: QEvent | None) -> bool:
        if watched is self.table.viewport() and event is not None and event.type() == QEvent.Type.Resize:
            self._update_column_widths()
        return super().eventFilter(watched, event)

    def _reset_table_scroll(self) -> None:
        """Reset horizontal scroll to the left edge and force cell widgets to realign."""
        hbar = self.table.horizontalScrollBar()
        if hbar is not None:
            hbar.setValue(0)
        self._update_column_widths()
        self.table.updateGeometries()
        self.table.viewport().update()

    def showEvent(self, event: object) -> None:  # type: ignore[override]
        super().showEvent(event)  # type: ignore[arg-type]
        self._reset_table_scroll()

    def resizeEvent(self, event: object) -> None:  # type: ignore[override]
        super().resizeEvent(event)  # type: ignore[arg-type]
        self._update_column_widths()

    def _update_column_widths(self) -> None:
        """Fill available width on wide windows while keeping readable minimums for horizontal scroll."""
        viewport_w = self.table.viewport().width()
        if viewport_w <= 0:
            return
        fixed_cols = sum(self.table.columnWidth(c) for c in (0, 1, 4, 5, 6, 7, 8))
        min_label = 160
        min_action = 210
        remaining = viewport_w - fixed_cols
        if remaining <= min_label + min_action:
            self.table.setColumnWidth(2, min_label)
            self.table.setColumnWidth(3, min_action)
        else:
            extra = remaining - (min_label + min_action)
            label_extra = extra // 2
            action_extra = extra - label_extra
            self.table.setColumnWidth(2, min_label + label_extra)
            self.table.setColumnWidth(3, min_action + action_extra)

    def _load_layout_options_from_settings(self) -> None:
        self._loading = True
        try:
            max_rows = 2 if int(self.s.get("snip_menu_max_rows", 2)) >= 2 else 1
            idx = self.cb_max_rows.findData(max_rows)
            self.cb_max_rows.setCurrentIndex(max(0, idx))
            self.chk_show_ocr_dropdown.setChecked(
                bool(self.s.get("snip_menu_show_ocr_dropdown", True))
            )
            self.chk_show_source_dropdown.setChecked(
                bool(self.s.get("snip_menu_show_source_lang_dropdown", True))
            )
            self.chk_show_target_dropdown.setChecked(
                bool(self.s.get("snip_menu_show_target_lang_dropdown", True))
            )
        finally:
            self._loading = False
        self._sync_row2_controls_enabled()

    def _sync_row2_controls_enabled(self) -> None:
        allow_row2 = int(self.cb_max_rows.currentData() or 2) >= 2
        for chk in (
            self.chk_show_ocr_dropdown,
            self.chk_show_source_dropdown,
            self.chk_show_target_dropdown,
        ):
            chk.setEnabled(allow_row2)
        for row in range(self.table.rowCount()):
            cb_row = self.table.cellWidget(row, 4)
            if isinstance(cb_row, ComboBox):
                cb_row.setEnabled(allow_row2)

    def _on_layout_options_changed(self, *_args: object) -> None:
        self._sync_row2_controls_enabled()
        if self._loading or not self._auto_save:
            return
        self._save_layout_options()

    def _save_layout_options(self) -> None:
        max_rows = 2 if int(self.cb_max_rows.currentData() or 2) >= 2 else 1
        self.s.set("snip_menu_max_rows", max_rows)
        self.s.set("snip_menu_show_ocr_dropdown", self.chk_show_ocr_dropdown.isChecked())
        self.s.set(
            "snip_menu_show_source_lang_dropdown",
            self.chk_show_source_dropdown.isChecked(),
        )
        self.s.set(
            "snip_menu_show_target_lang_dropdown",
            self.chk_show_target_dropdown.isChecked(),
        )

    def reload_from_settings(self, *, select_row: int = 0) -> None:
        self._load_layout_options_from_settings()
        self._items = load_snip_menu_items(self.s)
        self._populate_table(select_row=select_row)

    def _populate_table(self, select_row: int = 0) -> None:
        self._loading = True
        try:
            self.table.setRowCount(0)
            for item in self._items:
                self._append_row(item)
            if self.table.rowCount() > 0:
                self.table.selectRow(max(0, min(self.table.rowCount() - 1, select_row)))
        finally:
            self._loading = False
        self._sync_toolbar_buttons()
        self._sync_row2_controls_enabled()
        self._update_column_widths()

    def _sync_toolbar_buttons(self) -> None:
        row = self.table.currentRow()
        has_sel = 0 <= row < len(self._items)
        self.btn_remove.setEnabled(has_sel and len(self._items) > 1)
        self.btn_edit_item.setEnabled(has_sel)
        self.btn_duplicate.setEnabled(has_sel)
        self.btn_up.setEnabled(has_sel and row > 0)
        self.btn_down.setEnabled(has_sel and row < len(self._items) - 1)

    def _append_row(self, entry: dict[str, Any]) -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)
        self.table.setRowHeight(row, 46)

        chk_wrap = QWidget(self.table)
        chk_l = QHBoxLayout(chk_wrap)
        chk_l.setContentsMargins(8, 0, 8, 0)
        chk_on = CheckBox(chk_wrap)
        chk_on.setChecked(bool(entry.get("enabled", True)))
        chk_on.toggled.connect(lambda _v: self._commit_if_auto())
        chk_l.addWidget(chk_on)
        self.table.setCellWidget(row, 0, chk_wrap)

        action = str(entry.get("action", "translate"))
        icon_wrap = QWidget(self.table)
        icon_l = QHBoxLayout(icon_wrap)
        icon_l.setContentsMargins(4, 2, 4, 2)
        icon_l.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon_btn = IconPickerToolButton(
            str(entry.get("icon", "") or default_icon_for_action(action)),
            default_icon=default_icon_for_action(action),
            parent=icon_wrap,
        )
        icon_btn.icon_changed.connect(lambda _icon: self._commit_if_auto())
        icon_l.addWidget(icon_btn)
        self.table.setCellWidget(row, 1, icon_wrap)

        label_wrap = QWidget(self.table)
        label_l = QHBoxLayout(label_wrap)
        label_l.setContentsMargins(4, 2, 4, 2)
        label_l.setSpacing(4)
        ed_label = LineEdit(label_wrap)
        ed_label.setMinimumWidth(110)
        ed_label.setText(str(entry.get("label", "")))
        ed_label.editingFinished.connect(self._commit_if_auto)
        btn_edit_inline = ToolButton(load_qta_icon("mdi6.pencil-outline"), label_wrap)
        btn_edit_inline.setToolTip("Edit quick menu item, colors, and workflow…")
        btn_edit_inline.setFixedSize(28, 28)
        btn_edit_inline.clicked.connect(
            lambda _c=False, w=label_wrap: self._edit_item_by_widget(w)
        )
        label_l.addWidget(ed_label, 1)
        label_l.addWidget(btn_edit_inline)
        self.table.setCellWidget(row, 2, label_wrap)

        cb_act = ComboBox(self.table)
        cb_act.setMinimumWidth(150)
        populate_grouped_snip_action_combo(cb_act, self.s, action, with_icons=False)
        self.table.setCellWidget(row, 3, cb_act)

        cb_row = ComboBox(self.table)
        cb_row.addItem("Row 1", userData=1)
        cb_row.addItem("Row 2", userData=2)
        row_val = 2 if str(entry.get("row", 1)).strip() == "2" else 1
        cb_row.setCurrentIndex(max(0, cb_row.findData(row_val)))
        cb_row.setEnabled(int(self.cb_max_rows.currentData() or 2) >= 2)
        cb_row.currentIndexChanged.connect(lambda _i: self._commit_if_auto())
        self.table.setCellWidget(row, 4, cb_row)

        txt_wrap = QWidget(self.table)
        txt_l = QHBoxLayout(txt_wrap)
        txt_l.setContentsMargins(8, 0, 8, 0)
        chk_txt = CheckBox("Show", txt_wrap)
        chk_txt.setChecked(bool(entry.get("show_text", True)))
        chk_txt.toggled.connect(lambda _v: self._commit_if_auto())
        txt_l.addWidget(chk_txt)
        self.table.setCellWidget(row, 5, txt_wrap)

        btn_colors = PushButton(self.table)
        btn_colors.setProperty("buttonColor", str(entry.get("button_color", "auto") or "auto"))
        btn_colors.setProperty("iconColor", str(entry.get("icon_color", "auto") or "auto"))
        btn_colors.setProperty("textColor", str(entry.get("text_color", "auto") or "auto"))
        self._refresh_color_button(btn_colors, is_primary=(row == 0))
        btn_colors.clicked.connect(
            lambda _c=False, b=btn_colors, lbl=ed_label, act_c=cb_act, ib=icon_btn: self._edit_item_colors(
                b, lbl, act_c, ib
            )
        )
        self.table.setCellWidget(row, 6, btn_colors)

        btn_wf = PushButton(
            "Custom*" if entry.get("task_settings") else "Overrides…",
            self.table,
        )
        btn_wf.setEnabled(action not in {"reselect", "cancel"})
        btn_wf.setProperty("taskSettings", copy.deepcopy(entry.get("task_settings", {})))
        btn_wf.clicked.connect(
            lambda _c=False, b=btn_wf: self._edit_item_by_workflow_widget(b)
        )
        cb_act.currentIndexChanged.connect(
            lambda _i, ib=icon_btn, b=btn_wf, c=cb_act: self._on_action_changed(ib, b, c)
        )
        self.table.setCellWidget(row, 7, btn_wf)

        remove_btn = ToolButton(load_qta_icon("mdi6.delete-outline"), self.table)
        remove_btn.setToolTip("Remove quick menu item")
        remove_btn.setEnabled(len(self._items) > 1)
        remove_btn.clicked.connect(
            lambda _checked=False, btn=remove_btn: self._remove_row_by_widget(btn)
        )
        self.table.setCellWidget(row, 8, remove_btn)

    def _refresh_color_button(self, btn: PushButton, *, is_primary: bool = False) -> None:
        btn_color = str(btn.property("buttonColor") or "auto")
        icon_color = str(btn.property("iconColor") or "auto")
        text_color = str(btn.property("textColor") or "auto")
        bg_hex, fg_hex, _txt = resolve_snip_item_colors(
            {
                "button_color": btn_color,
                "icon_color": icon_color,
                "text_color": text_color,
            },
            is_dark=isDarkTheme(),
            is_primary=is_primary,
            accent_hex=themeColor().name(),
        )
        btn.setIcon(_make_color_swatch_icon(bg_hex, fg_hex))
        if btn_color != "auto":
            btn.setText(color_choice_label(btn_color, is_background=True))
        elif icon_color != "auto" or text_color != "auto":
            btn.setText("Custom")
        else:
            btn.setText("Auto")
        btn.setToolTip(
            f"Button: {btn_color} | Icon: {icon_color} | Text: {text_color} (click to customize)"
        )

    def _edit_item_colors(
        self,
        btn_colors: PushButton,
        ed_label: LineEdit,
        cb_act: ComboBox,
        icon_btn: IconPickerToolButton,
    ) -> None:
        row_idx = 0
        for r in range(self.table.rowCount()):
            if self.table.cellWidget(r, 6) is btn_colors:
                row_idx = r
                break
        pseudo = {
            "label": ed_label.text().strip() or str(cb_act.currentText()),
            "action": str(cb_act.currentData() or "translate"),
            "icon": icon_btn.icon_name(),
            "button_color": str(btn_colors.property("buttonColor") or "auto"),
            "icon_color": str(btn_colors.property("iconColor") or "auto"),
            "text_color": str(btn_colors.property("textColor") or "auto"),
        }
        dlg = SnipItemStyleDialog(pseudo, is_primary=(row_idx == 0), parent=self)
        if dlg.exec() == int(QDialog.DialogCode.Accepted):
            b_col, i_col, t_col = dlg.result_colors()
            btn_colors.setProperty("buttonColor", b_col)
            btn_colors.setProperty("iconColor", i_col)
            btn_colors.setProperty("textColor", t_col)
            self._refresh_color_button(btn_colors, is_primary=(row_idx == 0))
            self._commit_if_auto()

    def _on_action_changed(
        self,
        icon_btn: IconPickerToolButton,
        btn_wf: PushButton,
        cb_act: ComboBox,
    ) -> None:
        action = str(cb_act.currentData() or "translate")
        icon_btn.set_default_icon(default_icon_for_action(action))
        btn_wf.setEnabled(action not in {"reselect", "cancel"})
        self._commit_if_auto()

    def _edit_selected_item(self) -> None:
        row = self.table.currentRow()
        if row < 0 and self.table.rowCount() > 0:
            row = 0
        self.edit_item_at(row)

    def _edit_item_by_widget(self, label_wrap: QWidget) -> None:
        for row in range(self.table.rowCount()):
            if self.table.cellWidget(row, 2) is label_wrap:
                self.edit_item_at(row)
                break

    def _edit_item_by_workflow_widget(self, btn_wf: QWidget) -> None:
        for row in range(self.table.rowCount()):
            if self.table.cellWidget(row, 7) is btn_wf:
                self.edit_item_at(row)
                break

    def edit_item_at(self, row: int) -> None:
        """Open the unified item/workflow/colors editor for *row*."""
        self._items = self.collect_items()
        if not (0 <= row < len(self._items)):
            return
        entry = {**self._items[row], "_is_primary": row == 0}
        dlg = HotkeyTaskDialog(self.controller, entry, for_menu_item=True, is_new=False, parent=self)
        if dlg.exec() == int(QDialog.DialogCode.Accepted):
            self._items[row] = dlg.result_menu_item()
            self._populate_table(select_row=row)
            self._commit_if_auto()

    def collect_items(self) -> list[dict[str, Any]]:
        collected: list[dict[str, Any]] = []
        for row in range(self.table.rowCount()):
            chk_wrap = self.table.cellWidget(row, 0)
            icon_wrap = self.table.cellWidget(row, 1)
            label_wrap = self.table.cellWidget(row, 2)
            cb_act = self.table.cellWidget(row, 3)
            cb_row = self.table.cellWidget(row, 4)
            txt_wrap = self.table.cellWidget(row, 5)
            btn_colors = self.table.cellWidget(row, 6)
            btn_wf = self.table.cellWidget(row, 7)
            icon_btn = icon_wrap.findChild(IconPickerToolButton) if icon_wrap else None
            ed_label = label_wrap.findChild(LineEdit) if label_wrap else None
            if not (
                chk_wrap
                and icon_btn is not None
                and ed_label is not None
                and isinstance(cb_act, ComboBox)
                and isinstance(cb_row, ComboBox)
                and txt_wrap
                and isinstance(btn_colors, PushButton)
                and isinstance(btn_wf, PushButton)
            ):
                continue
            chk_on = chk_wrap.findChild(CheckBox)
            chk_txt = txt_wrap.findChild(CheckBox)
            action = str(cb_act.currentData() or "translate")
            row_num = 2 if int(cb_row.currentData() or 1) == 2 else 1
            ts = btn_wf.property("taskSettings")
            raw = {
                "id": f"item_{row}_{action}",
                "enabled": chk_on.isChecked() if chk_on is not None else True,
                "icon": icon_btn.icon_name(),
                "label": ed_label.text().strip(),
                "action": action,
                "row": row_num,
                "show_text": chk_txt.isChecked() if chk_txt is not None else True,
                "button_color": str(btn_colors.property("buttonColor") or "auto"),
                "icon_color": str(btn_colors.property("iconColor") or "auto"),
                "text_color": str(btn_colors.property("textColor") or "auto"),
                "task_settings": ts if isinstance(ts, dict) else {},
            }
            norm = normalize_snip_menu_item(raw)
            if norm is not None:
                collected.append(norm)
        return collected

    def _commit_if_auto(self) -> None:
        if self._loading or not self._auto_save:
            return
        self.save()

    def save(self) -> list[dict[str, Any]]:
        self._save_layout_options()
        self._items = save_snip_menu_items(self.s, self.collect_items())
        return self._items

    def _add_item(self) -> None:
        self._items = self.collect_items()
        dlg = SnipMenuItemAddDialog(self.controller, parent=self)
        if dlg.exec() != int(QDialog.DialogCode.Accepted):
            return
        new_item = dlg.result_item()
        new_item["id"] = f"custom_{len(self._items)}_{new_item.get('action', 'item')}"
        self._items.append(new_item)
        self._populate_table(select_row=len(self._items) - 1)
        self._commit_if_auto()

    def _confirm_delete_row(self, row: int) -> bool:
        self._items = self.collect_items()
        if len(self._items) <= 1 or not (0 <= row < len(self._items)):
            return False
        label = str(self._items[row].get("label") or self._items[row].get("action") or "this item")
        return confirm_action(
            self,
            "Remove Quick Menu Item?",
            f"Are you sure you want to remove '{label}' from the Snip Quick Menu?",
            yes_text="Remove",
        )

    def _remove_row_by_widget(self, button: QWidget) -> None:
        for row in range(self.table.rowCount()):
            if self.table.cellWidget(row, 8) is button:
                if not self._confirm_delete_row(row):
                    return
                self._items.pop(row)
                self._populate_table(select_row=min(row, len(self._items) - 1))
                self._commit_if_auto()
                break

    def _remove_selected(self) -> None:
        row = self.table.currentRow()
        if row < 0:
            return
        if not self._confirm_delete_row(row):
            return
        self._items.pop(row)
        self._populate_table(select_row=min(row, len(self._items) - 1))
        self._commit_if_auto()

    def _duplicate_selected(self) -> None:
        row = self.table.currentRow()
        if row < 0:
            return
        self._items = self.collect_items()
        if 0 <= row < len(self._items):
            label = str(self._items[row].get("label") or self._items[row].get("action") or "this item")
            if not confirm_action(
                self,
                "Duplicate Quick Menu Item?",
                f"Create a copy of '{label}' in the Snip Quick Menu?",
                yes_text="Duplicate",
            ):
                return
            clone = copy.deepcopy(self._items[row])
            clone["label"] = f"{clone['label']} (Copy)"
            self._items.insert(row + 1, clone)
            self._populate_table(select_row=row + 1)
            self._commit_if_auto()

    def _move_selected(self, delta: int) -> None:
        row = self.table.currentRow()
        if row < 0:
            return
        self._items = self.collect_items()
        target = row + delta
        if 0 <= row < len(self._items) and 0 <= target < len(self._items):
            self._items[row], self._items[target] = self._items[target], self._items[row]
            self._populate_table(select_row=target)
            self._commit_if_auto()

    def _open_custom_actions_manager(self) -> None:
        dlg = CustomActionsManagerDialog(self.controller, self)
        dlg.exec()
        self.reload_from_settings(select_row=max(0, self.table.currentRow()))

    def _reset_defaults(self) -> None:
        if not confirm_reset_defaults(
            self,
            "Reset Quick Menu?",
            "Restore all Snip Quick Task Menu items, layout options, labels, icons, and workflow overrides to defaults?",
        ):
            return
        self._loading = True
        try:
            idx = self.cb_max_rows.findData(int(DEFAULTS["snip_menu_max_rows"]))
            self.cb_max_rows.setCurrentIndex(max(0, idx))
            self.chk_show_ocr_dropdown.setChecked(
                bool(DEFAULTS["snip_menu_show_ocr_dropdown"])
            )
            self.chk_show_source_dropdown.setChecked(
                bool(DEFAULTS["snip_menu_show_source_lang_dropdown"])
            )
            self.chk_show_target_dropdown.setChecked(
                bool(DEFAULTS["snip_menu_show_target_lang_dropdown"])
            )
        finally:
            self._loading = False
        self._items = default_snip_menu_items()
        self._populate_table(select_row=0)
        self._commit_if_auto()


def build_snip_menu_page(dialog: Any) -> QWidget:
    """Build the dedicated Quick Menu settings page."""
    w = QWidget()
    vl = QVBoxLayout(w)
    vl.setContentsMargins(0, 0, 0, 0)
    vl.setSpacing(12)

    title = QLabel("Snip Quick Task Menu", w)
    title.setStyleSheet("font-size: 20px; font-weight: 600;")
    vl.addWidget(title)

    editor = SnipMenuEditorWidget(dialog.controller, w, auto_save=True)
    dialog._snip_menu_editor = editor
    vl.addWidget(editor, 1)
    return w
