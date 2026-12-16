"""Capture Window Toolbar settings page and drag-reorderable editor widget."""

from __future__ import annotations

import copy
from typing import Any

from PyQt6.QtCore import QEvent, QObject, QRect, QSize, Qt
from PyQt6.QtGui import QMouseEvent, QPainter, QPaintEvent
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QSizePolicy,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CheckBox,
    ComboBox,
    LineEdit,
    PushButton,
    SubtitleLabel,
    TableWidget,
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

from screen_translate.config.capture_presets import CAPTURE_PRESET_ACTION, load_capture_presets
from screen_translate.config.capture_toolbar import (
    CAPTURE_TOOLBAR_BUILTIN_SPECS,
    CAPTURE_TOOLBAR_EXTRA_SPECS,
    CAPTURE_TOOLBAR_MAX_ROWS,
    action_supports_colors,
    action_supports_expand,
    action_supports_icon,
    action_supports_label,
    action_supports_text,
    action_supports_workflow,
    default_capture_toolbar_items,
    default_icon_for_toolbar_action,
    default_label_for_toolbar_action,
    default_show_text_for_toolbar_action,
    load_capture_toolbar_items,
    normalize_capture_toolbar_item,
    normalize_capture_toolbar_row,
    save_capture_toolbar_items,
)
from screen_translate.ui.hotkeys import color_choice_label, load_custom_actions, resolve_snip_item_colors
from screen_translate.ui.widgets import IconPickerToolButton, load_colored_qta_icon, load_qta_icon
from screen_translate.ui.widgets.icons import load_primary_qta_icon
from screen_translate.ui.widgets.language_flags import language_flag_icon

from .common import confirm_action, confirm_reset_defaults
from .custom_task_dialog import CustomActionsManagerDialog
from .hotkey_task_dialog import CaptureToolbarItemDialog
from .snip_menu import SnipItemStyleDialog, _make_color_swatch_icon


def populate_capture_toolbar_action_combo(
    combo: ComboBox,
    settings: Any,
    selected_action: str,
    *,
    with_icons: bool = False,
) -> None:
    """Populate a ComboBox with grouped Capture Window controls, actions, presets, and custom tasks."""
    combo.clear()

    def _add_group(title: str, entries: list[tuple[str, str]]) -> None:
        if not entries:
            return
        combo.addItem(f"— {title} —", userData=None)
        if hasattr(combo, "items") and combo.items:
            combo.items[-1].isEnabled = False
        for act_id, label in entries:
            if with_icons:
                combo.addItem(
                    label,
                    icon=load_qta_icon(default_icon_for_toolbar_action(act_id)),
                    userData=act_id,
                )
            else:
                combo.addItem(label, userData=act_id)

    _add_group(
        "Built-in Controls",
        [(spec[0], spec[1]) for spec in CAPTURE_TOOLBAR_BUILTIN_SPECS],
    )
    _add_group(
        "Extra Capture Actions",
        [(spec[0], spec[1]) for spec in CAPTURE_TOOLBAR_EXTRA_SPECS],
    )

    presets = load_capture_presets(settings)
    _add_group(
        "Capture Presets",
        [(f"{CAPTURE_PRESET_ACTION}{p.id}", f"Preset: {p.name}") for p in presets],
    )

    customs = load_custom_actions(settings)
    _add_group(
        "Custom Tasks",
        [(str(c["id"]), str(c["name"])) for c in customs if c.get("id") and c.get("name")],
    )

    idx = combo.findData(selected_action)
    if idx < 0 and selected_action:
        combo.addItem(selected_action, userData=selected_action)
        idx = combo.count() - 1
    if idx < 0:
        for i, item in enumerate(getattr(combo, "items", [])):
            if getattr(item, "isEnabled", True) and item.userData is not None:
                idx = i
                break
    combo.setCurrentIndex(max(0, idx))


class _CaptureToolbarDragHandle(QLabel):
    """Drag grabber handle cell widget for reordering Capture Window toolbar rows."""

    def __init__(self, editor: CaptureToolbarEditorWidget, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._editor = editor
        self._drag_start_row: int | None = None
        self._last_hover_row: int | None = None
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setFixedSize(26, 34)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setToolTip("Drag to reorder position")
        self._icon = load_qta_icon("mdi6.drag-vertical")

    def paintEvent(self, _event: QPaintEvent | None) -> None:  # type: ignore[override]
        painter = QPainter(self)
        rect = QRect((self.width() - 16) // 2, (self.height() - 16) // 2, 16, 16)
        self._icon.paint(painter, rect)
        painter.end()

    def _target_row_for_event(self, event: QMouseEvent) -> int | None:
        table = self._editor.table
        vp = table.viewport()
        vp_pos = vp.mapFromGlobal(event.globalPosition().toPoint())
        row = table.rowAt(vp_pos.y())
        if 0 <= row < table.rowCount():
            return row
        if vp_pos.y() < 0 and table.rowCount() > 0:
            return 0
        if vp_pos.y() >= vp.height() and table.rowCount() > 0:
            return table.rowCount() - 1
        return self._last_hover_row

    def mousePressEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            table = self._editor.table
            for r in range(table.rowCount()):
                if table.cellWidget(r, 0) is self:
                    self._drag_start_row = r
                    self._last_hover_row = r
                    table.selectRow(r)
                    self.setCursor(Qt.CursorShape.ClosedHandCursor)
                    event.accept()
                    return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if self._drag_start_row is not None:
            target = self._target_row_for_event(event)
            if target is not None and target != self._last_hover_row:
                self._last_hover_row = target
                self._editor.table.selectRow(target)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if self._drag_start_row is not None and event.button() == Qt.MouseButton.LeftButton:
            src_table_row = self._drag_start_row
            target_table_row = self._target_row_for_event(event)
            self._drag_start_row = None
            self._last_hover_row = None
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            src_item_idx = self._editor._item_index_for_table_row(src_table_row)
            if src_item_idx is not None and target_table_row is not None and target_table_row != src_table_row:
                target_item_idx = self._editor._item_index_for_table_row(target_table_row)
                if target_item_idx is not None:
                    self._editor.move_row(src_item_idx, target_item_idx)
                else:
                    div_row_num = self._editor._divider_row_num_for_table_row(target_table_row)
                    if div_row_num is not None:
                        self._editor.move_item_to_toolbar_row(src_item_idx, div_row_num)
            event.accept()
            return
        super().mouseReleaseEvent(event)


class _CaptureToolbarPreviewBar(QFrame):
    """Live visual preview of the Capture Window floating toolbar rows using real Fluent widgets."""

    _TOGGLE_ACTIONS = frozenset({"live", "lens_toggle", "dict_mode", "click_through", "lock", "ocr_only"})
    _TRANSPARENT_ICON_ACTIONS = frozenset(
        {"drag", "lens_clear", "presets", "open_main", "copy", "close", "lang_swap", "ocr_picker", "engine_picker"}
    )

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("CaptureToolbarLivePreview")
        self._last_items: list[dict[str, Any]] = []
        self._outer = QVBoxLayout(self)
        self._outer.setContentsMargins(10, 8, 10, 8)
        self._outer.setSpacing(6)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        qconfig.themeChanged.connect(self._on_theme_changed)
        self.destroyed.connect(self._disconnect_theme)

    def minimumSizeHint(self) -> QSize:  # type: ignore[override]
        return QSize(0, super().minimumSizeHint().height())

    def _disconnect_theme(self, *_args: object) -> None:
        try:
            qconfig.themeChanged.disconnect(self._on_theme_changed)
        except (TypeError, RuntimeError):
            pass

    def _on_theme_changed(self, *_args: object) -> None:
        self.update_preview(self._last_items)

    def _clear_preview(self) -> None:
        while self._outer.count():
            item = self._outer.takeAt(0)
            if item is None:
                continue
            sub = item.layout()
            if sub is not None:
                while sub.count():
                    si = sub.takeAt(0)
                    if si is not None and (w := si.widget()) is not None:
                        w.hide()
                        w.deleteLater()
                sub.deleteLater()
            elif (w := item.widget()) is not None:
                w.hide()
                w.deleteLater()

    @staticmethod
    def _apply_preview_widget_colors(
        widget: QWidget,
        item: dict[str, Any],
        *,
        is_dark: bool,
        accent_hex: str,
        sep_color: str,
        selector: str = "PushButton, TogglePushButton, ToolButton, ToggleToolButton, TransparentToolButton",
        checked_default: bool = False,
    ) -> tuple[bool, str]:
        btn_color = str(item.get("button_color", "auto") or "auto")
        icon_color = str(item.get("icon_color", "auto") or "auto")
        text_color = str(item.get("text_color", "auto") or "auto")
        has_custom = any(c != "auto" for c in (btn_color, icon_color, text_color))
        bg_hex, icon_hex, txt_hex = resolve_snip_item_colors(
            item,
            is_dark=is_dark,
            is_primary=checked_default,
            accent_hex=accent_hex,
        )
        if has_custom:
            bg_rule = f"background-color: {bg_hex}; " if bg_hex else ""
            fg_rule = f"color: {txt_hex}; " if txt_hex else ""
            qss = (
                f"{selector} {{ "
                f"{bg_rule}{fg_rule}"
                f"border: 1px solid {sep_color}; border-radius: 6px; padding: 2px 8px; font-size: 11px; }}"
            )
            setCustomStyleSheet(widget, qss, qss)
        return has_custom, icon_hex

    def update_preview(self, items: list[dict[str, Any]]) -> None:
        """Render *items* grouped by row into the live preview strip using real components."""
        self._last_items = [dict(it) for it in items]
        self._clear_preview()

        dark = isDarkTheme()
        accent = themeColor().name()
        bar_bg = "rgba(24, 24, 28, 244)" if dark else "rgba(251, 251, 252, 246)"
        bar_border = "rgba(72, 74, 82, 220)" if dark else "rgba(204, 208, 216, 220)"
        sep_color = "rgba(72, 74, 82, 180)" if dark else "rgba(208, 212, 220, 210)"
        switch_bg = "rgba(255, 255, 255, 10)" if dark else "rgba(0, 0, 0, 10)"
        muted_fg = "#a1a1aa" if dark else "#63636e"

        self.setStyleSheet(f"""
            QFrame#CaptureToolbarLivePreview {{
                background-color: {bar_bg};
                border: 1px solid {bar_border};
                border-radius: 9px;
            }}
            QFrame#CaptureToolbarLivePreview QFrame#CaptureModeSwitchPreview {{
                background-color: {switch_bg};
                border-radius: 7px;
            }}
        """)

        header = CaptionLabel("LIVE PREVIEW", self)
        header.setStyleSheet(f"color: {muted_fg}; font-size: 10px; font-weight: 600; letter-spacing: 0.5px;")
        self._outer.addWidget(header)

        rows: dict[int, list[dict[str, Any]]] = {r: [] for r in range(1, CAPTURE_TOOLBAR_MAX_ROWS + 1)}
        for it in items:
            if bool(it.get("enabled", True)):
                rows.setdefault(normalize_capture_toolbar_row(it.get("row", 1)), []).append(it)

        non_empty = [r for r in range(1, CAPTURE_TOOLBAR_MAX_ROWS + 1) if rows[r]]
        if not non_empty:
            empty = CaptionLabel("All toolbar items are disabled.", self)
            empty.setStyleSheet(f"color: {muted_fg};")
            self._outer.addWidget(empty)
            return

        for idx_row, row_num in enumerate(non_empty):
            if idx_row > 0:
                hsep = QFrame(self)
                hsep.setFixedHeight(1)
                hsep.setStyleSheet(f"background-color: {sep_color}; border: none;")
                self._outer.addWidget(hsep)

            rl = QHBoxLayout()
            rl.setContentsMargins(0, 0, 0, 0)
            rl.setSpacing(4)
            has_flex = False

            for it in rows[row_num]:
                action = str(it.get("action", ""))
                icon_name = str(it.get("icon", "") or default_icon_for_toolbar_action(action))
                label = str(it.get("label", "") or default_label_for_toolbar_action(action))
                show_text = bool(it.get("show_text", False))
                expand = bool(it.get("expand", False))
                stretch = 1 if expand else 0

                if action == "spacer":
                    has_flex = True
                    rl.addStretch(1)
                    continue
                if action == "separator":
                    vsep = QFrame(self)
                    vsep.setFixedSize(1, 16)
                    vsep.setStyleSheet(f"background-color: {sep_color}; border: none;")
                    rl.addWidget(vsep)
                    continue

                if expand:
                    has_flex = True

                if action in {"lang_source", "lang_target", "languages"}:
                    is_src = action == "lang_source"
                    cb = ComboBox(self)
                    cb.setFixedHeight(26)
                    cb.setIconSize(QSize(14, 14))
                    cb.addItem(
                        "[JA] Japanese" if is_src else "[EN] English",
                        icon=language_flag_icon("ja" if is_src else "en"),
                    )
                    cb.setCurrentIndex(0)
                    if expand:
                        cb.setMinimumWidth(90)
                        cb.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
                    else:
                        cb.setMinimumWidth(100)
                        cb.setMaximumWidth(175)
                        cb.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
                    cb.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                    cb.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                    has_custom, _fg = self._apply_preview_widget_colors(
                        cb,
                        it,
                        is_dark=dark,
                        accent_hex=accent,
                        sep_color=sep_color,
                        selector="ComboBox",
                    )
                    if show_text and label:
                        wrap = QWidget(self)
                        wl = QHBoxLayout(wrap)
                        wl.setContentsMargins(0, 0, 0, 0)
                        wl.setSpacing(4)
                        lbl_w = QLabel(label, wrap)
                        _b, _i, txt_hex = resolve_snip_item_colors(
                            it, is_dark=dark, is_primary=False, accent_hex=accent
                        )
                        lbl_w.setStyleSheet(
                            f"color: {txt_hex if has_custom and txt_hex else muted_fg}; font-size: 11px; font-weight: 600;"
                        )
                        wl.addWidget(lbl_w)
                        wl.addWidget(cb, stretch)
                        wrap.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                        rl.addWidget(wrap, stretch)
                    else:
                        cb.setToolTip(label)
                        rl.addWidget(cb, stretch)
                    continue

                if action == "mode_switch":
                    if show_text:
                        switch = QFrame(self)
                        switch.setObjectName("CaptureModeSwitchPreview")
                        switch.setFixedHeight(30)
                        sl = QHBoxLayout(switch)
                        sl.setContentsMargins(2, 2, 2, 2)
                        sl.setSpacing(2)
                        btn_lens = TransparentTogglePushButton("Lens", switch)
                        btn_lens.setIcon(load_primary_qta_icon("mdi6.google-lens"))
                        btn_lens.setChecked(True)
                        btn_lens.setFixedHeight(26)
                        btn_lens.setIconSize(QSize(16, 16))
                        btn_cap = TransparentTogglePushButton("Capture", switch)
                        btn_cap.setIcon(load_qta_icon("mdi6.camera-outline"))
                        btn_cap.setChecked(False)
                        btn_cap.setFixedHeight(26)
                        btn_cap.setIconSize(QSize(16, 16))
                        sl.addWidget(btn_lens, 1 if expand else 0)
                        sl.addWidget(btn_cap, 1 if expand else 0)
                        switch.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                        self._apply_preview_widget_colors(
                            switch,
                            it,
                            is_dark=dark,
                            accent_hex=accent,
                            sep_color=sep_color,
                            selector="QFrame#CaptureModeSwitchPreview",
                        )
                        rl.addWidget(switch, stretch)
                    else:
                        for ico_name, checked in (("mdi6.google-lens", True), ("mdi6.camera-outline", False)):
                            tb = ToggleToolButton(self)
                            tb.setChecked(checked)
                            tb.setIcon(load_primary_qta_icon(ico_name) if checked else load_qta_icon(ico_name))
                            tb.setFixedSize(26, 26)
                            tb.setIconSize(QSize(14, 14))
                            tb.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                            tb.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                            rl.addWidget(tb)
                    continue

                is_toggle = action in self._TOGGLE_ACTIONS
                checked_default = action == "lens_toggle"
                _bg_hex, fg_hex, _txt = resolve_snip_item_colors(
                    it, is_dark=dark, is_primary=checked_default, accent_hex=accent
                )
                has_custom = any(
                    str(it.get(k, "auto") or "auto") != "auto"
                    for k in ("button_color", "icon_color", "text_color")
                )
                if has_custom:
                    ico = load_colored_qta_icon(icon_name, fg_hex)
                elif checked_default:
                    ico = load_primary_qta_icon(icon_name)
                else:
                    ico = load_qta_icon(icon_name)

                if show_text:
                    if is_toggle:
                        btn: QWidget = TogglePushButton(label, self)
                        btn.setChecked(checked_default)  # type: ignore[attr-defined]
                    else:
                        btn = PushButton(label, self)
                    btn.setIcon(ico)  # type: ignore[attr-defined]
                    btn.setFixedHeight(28)
                    btn.setIconSize(QSize(14, 14))
                else:
                    if is_toggle:
                        btn = ToggleToolButton(self)
                        btn.setChecked(checked_default)  # type: ignore[attr-defined]
                        btn.setIcon(ico)  # type: ignore[attr-defined]
                    elif action in self._TRANSPARENT_ICON_ACTIONS:
                        btn = TransparentToolButton(ico, self)
                    else:
                        btn = ToolButton(ico, self)
                    if expand:
                        btn.setFixedHeight(26)
                        btn.setMinimumWidth(26)
                        btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
                    else:
                        btn.setFixedSize(26, 26)
                    btn.setIconSize(QSize(14, 14))

                self._apply_preview_widget_colors(
                    btn,
                    it,
                    is_dark=dark,
                    accent_hex=accent,
                    sep_color=sep_color,
                    checked_default=checked_default,
                )
                btn.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                btn.setToolTip(label)
                rl.addWidget(btn, stretch)

            if not has_flex:
                rl.addStretch(1)
            self._outer.addLayout(rl)


class CaptureToolbarEditorWidget(QWidget):
    """Customizable Capture Window toolbar editor modeled on Quick Menu."""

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
        self._table_row_to_item_idx: dict[int, int] = {}
        self._item_idx_to_table_row: dict[int, int] = {}
        self._divider_row_num: dict[int, int] = {}
        self._items = load_capture_toolbar_items(self.s)

        self._build_ui()
        self.reload_from_settings()
        sig = getattr(self.controller, "capture_presets_changed", None)
        if sig is not None:
            sig.connect(self.reload_from_settings)
        qconfig.themeChanged.connect(self._on_editor_theme_changed)
        self.destroyed.connect(self._disconnect_signals)

    def _disconnect_signals(self, *_args: object) -> None:
        sig = getattr(self.controller, "capture_presets_changed", None)
        if sig is not None:
            try:
                sig.disconnect(self.reload_from_settings)
            except (TypeError, RuntimeError):
                pass
        try:
            qconfig.themeChanged.disconnect(self._on_editor_theme_changed)
        except (TypeError, RuntimeError):
            pass

    def _on_editor_theme_changed(self, *_args: object) -> None:
        for row in range(self.table.rowCount()):
            if row not in self._table_row_to_item_idx:
                continue
            btn_colors = self.table.cellWidget(row, 8)
            if isinstance(btn_colors, PushButton):
                self._refresh_color_button(btn_colors)

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        hint = BodyLabel(
            "Customize Capture Window toolbar items: drag the handle to reorder, toggle visibility, assign rows (1-7), toggle Expand, customize colors, or attach workflow overrides.",
            self,
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)

        toolbar = QHBoxLayout()
        toolbar.setContentsMargins(0, 0, 0, 0)
        toolbar.setSpacing(6)

        self.btn_add = PushButton("Add", self)
        self.btn_add.setObjectName("capture_toolbar_add_button")
        self.btn_add.setIcon(load_qta_icon("mdi6.plus"))
        self.btn_add.clicked.connect(self._add_item)

        self.btn_remove = PushButton("Remove", self)
        self.btn_remove.setObjectName("capture_toolbar_remove_button")
        self.btn_remove.setIcon(load_qta_icon("mdi6.delete-outline"))
        self.btn_remove.clicked.connect(self._remove_selected)

        self.btn_edit_item = PushButton("Edit", self)
        self.btn_edit_item.setObjectName("capture_toolbar_edit_button")
        self.btn_edit_item.setIcon(load_qta_icon("mdi6.cog-outline"))
        self.btn_edit_item.clicked.connect(self._edit_selected_item)

        self.btn_duplicate = PushButton("Duplicate", self)
        self.btn_duplicate.setObjectName("capture_toolbar_duplicate_button")
        self.btn_duplicate.setIcon(load_qta_icon("mdi6.content-copy"))
        self.btn_duplicate.clicked.connect(self._duplicate_selected)

        self.btn_up = ToolButton(load_qta_icon("mdi6.chevron-up"), self)
        self.btn_up.setToolTip("Move up")
        self.btn_up.clicked.connect(lambda: self._move_selected(-1))

        self.btn_down = ToolButton(load_qta_icon("mdi6.chevron-down"), self)
        self.btn_down.setToolTip("Move down")
        self.btn_down.clicked.connect(lambda: self._move_selected(1))

        self.btn_custom_actions = PushButton("Custom Tasks", self)
        self.btn_custom_actions.setObjectName("capture_toolbar_custom_actions_button")
        self.btn_custom_actions.setIcon(load_qta_icon("mdi6.star-plus-outline"))
        self.btn_custom_actions.setToolTip(
            "Create or edit reusable custom tasks for Hotkeys, Quick Menu, and Capture Toolbar"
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

        self._preview_bar = _CaptureToolbarPreviewBar(self)
        layout.addWidget(self._preview_bar)

        self.table = TableWidget(self)
        self.table.setObjectName("capture_toolbar_editor_table")
        self.table.setBorderVisible(True)
        self.table.setBorderRadius(8)
        self.table.setColumnCount(11)
        self.table.setHorizontalHeaderLabels(
            ["", "On", "Icon", "Label / Tooltip", "Control / Action", "Row", "Text", "Expand", "Colors", "Workflow", ""]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(TableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(TableWidget.SelectionMode.SingleSelection)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        header = self.table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(0, 30)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(2, 56)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(7, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(8, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(9, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(10, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setColumnWidth(3, 165)
        self.table.setColumnWidth(4, 210)
        self.table.setMinimumHeight(340)
        self.table.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.table.itemSelectionChanged.connect(self._sync_toolbar_buttons)
        self.table.cellDoubleClicked.connect(self._on_table_cell_double_clicked)
        self.table.viewport().installEventFilter(self)
        layout.addWidget(self.table, 1)

    def eventFilter(self, watched: QObject | None, event: QEvent | None) -> bool:
        if watched is self.table.viewport() and event is not None and event.type() == QEvent.Type.Resize:
            self._update_column_widths()
        return super().eventFilter(watched, event)

    def showEvent(self, event: object) -> None:  # type: ignore[override]
        super().showEvent(event)  # type: ignore[arg-type]
        hbar = self.table.horizontalScrollBar()
        if hbar is not None:
            hbar.setValue(0)
        self._update_column_widths()

    def resizeEvent(self, event: object) -> None:  # type: ignore[override]
        super().resizeEvent(event)  # type: ignore[arg-type]
        self._update_column_widths()

    def _update_column_widths(self) -> None:
        viewport_w = self.table.viewport().width()
        if viewport_w <= 0:
            return
        fixed_cols = sum(self.table.columnWidth(c) for c in (0, 1, 2, 5, 6, 7, 8, 9, 10))
        min_label = 165
        min_action = 210
        remaining = viewport_w - fixed_cols
        if remaining <= min_label + min_action:
            self.table.setColumnWidth(3, min_label)
            self.table.setColumnWidth(4, min_action)
        else:
            extra = remaining - (min_label + min_action)
            label_extra = extra // 2
            action_extra = extra - label_extra
            self.table.setColumnWidth(3, min_label + label_extra)
            self.table.setColumnWidth(4, min_action + action_extra)

    def _on_table_cell_double_clicked(self, table_row: int, _col: int) -> None:
        item_idx = self._item_index_for_table_row(table_row)
        if item_idx is not None:
            self.edit_item_at(item_idx)

    def _item_index_for_table_row(self, table_row: int) -> int | None:
        return self._table_row_to_item_idx.get(table_row)

    def _divider_row_num_for_table_row(self, table_row: int) -> int | None:
        return self._divider_row_num.get(table_row)

    def _current_item_index(self) -> int | None:
        return self._item_index_for_table_row(self.table.currentRow())

    def _sort_items_by_row(self, track_item: dict[str, Any] | None = None) -> int:
        self._items.sort(key=lambda it: normalize_capture_toolbar_row(it.get("row", 1)))
        if track_item is not None:
            for idx, it in enumerate(self._items):
                if it is track_item:
                    return idx
        return 0

    def _append_row_divider(self, row_num: int) -> int:
        table_row = self.table.rowCount()
        self.table.insertRow(table_row)
        self.table.setRowHeight(table_row, 28)
        self.table.setSpan(table_row, 0, 1, self.table.columnCount())

        placeholder = QTableWidgetItem()
        placeholder.setFlags(Qt.ItemFlag.NoItemFlags)
        self.table.setItem(table_row, 0, placeholder)

        dark = isDarkTheme()
        line_color = "rgba(255, 255, 255, 28)" if dark else "rgba(0, 0, 0, 26)"
        pill_bg = "rgba(255, 255, 255, 0.08)" if dark else "rgba(0, 0, 0, 0.06)"
        pill_fg = "#d4d4d8" if dark else "#3f3f46"

        divider = QWidget(self.table)
        divider.setObjectName("capture_toolbar_row_divider")
        divider.setProperty("dividerRowNum", row_num)
        dl = QHBoxLayout(divider)
        dl.setContentsMargins(8, 2, 8, 2)
        dl.setSpacing(8)

        left_line = QFrame(divider)
        left_line.setFrameShape(QFrame.Shape.HLine)
        left_line.setFixedHeight(1)
        left_line.setStyleSheet(f"background-color: {line_color}; border: none;")

        badge = QLabel(f"Row {row_num}", divider)
        badge.setStyleSheet(
            f"background-color: {pill_bg}; color: {pill_fg}; "
            "border-radius: 8px; padding: 1px 10px; font-size: 11px; font-weight: 600;"
        )

        right_line = QFrame(divider)
        right_line.setFrameShape(QFrame.Shape.HLine)
        right_line.setFixedHeight(1)
        right_line.setStyleSheet(f"background-color: {line_color}; border: none;")

        dl.addWidget(left_line, 1)
        dl.addWidget(badge)
        dl.addWidget(right_line, 1)
        self.table.setCellWidget(table_row, 0, divider)
        self._divider_row_num[table_row] = row_num
        return table_row

    def reload_from_settings(self, *, select_row: int = 0) -> None:
        """Reload toolbar configuration from settings into the table."""
        self._items = load_capture_toolbar_items(self.s)
        self._populate_table(select_row=select_row)

    def _populate_table(self, select_row: int = 0) -> None:
        self._loading = True
        try:
            tracked = self._items[select_row] if 0 <= select_row < len(self._items) else None
            target_item_idx = self._sort_items_by_row(track_item=tracked)
            self._table_row_to_item_idx.clear()
            self._item_idx_to_table_row.clear()
            self._divider_row_num.clear()
            self.table.setRowCount(0)

            distinct_rows = {normalize_capture_toolbar_row(it.get("row", 1)) for it in self._items}
            show_dividers = len(distinct_rows) > 1 or (distinct_rows and min(distinct_rows) > 1)
            prev_row: int | None = None
            for item_idx, item in enumerate(self._items):
                cur_row = normalize_capture_toolbar_row(item.get("row", 1))
                if show_dividers and (
                    (prev_row is None and cur_row > 1)
                    or (prev_row is not None and cur_row > prev_row)
                ):
                    self._append_row_divider(cur_row)
                prev_row = cur_row
                table_row = self._append_row(item)
                self._table_row_to_item_idx[table_row] = item_idx
                self._item_idx_to_table_row[item_idx] = table_row

            if self._items and target_item_idx in self._item_idx_to_table_row:
                self.table.selectRow(self._item_idx_to_table_row[target_item_idx])
        finally:
            self._loading = False
        self._sync_toolbar_buttons()
        self._update_column_widths()
        if hasattr(self, "_preview_bar"):
            self._preview_bar.update_preview(self._items)

    def _sync_toolbar_buttons(self) -> None:
        item_idx = self._current_item_index()
        has_sel = item_idx is not None and 0 <= item_idx < len(self._items)
        self.btn_remove.setEnabled(has_sel and len(self._items) > 1)
        self.btn_edit_item.setEnabled(has_sel)
        self.btn_duplicate.setEnabled(has_sel)
        self.btn_up.setEnabled(has_sel and item_idx is not None and item_idx > 0)
        self.btn_down.setEnabled(has_sel and item_idx is not None and item_idx < len(self._items) - 1)

    def _append_row(self, entry: dict[str, Any]) -> int:
        row = self.table.rowCount()
        self.table.insertRow(row)
        self.table.setRowHeight(row, 46)

        handle = _CaptureToolbarDragHandle(self, self.table)
        self.table.setCellWidget(row, 0, handle)

        chk_wrap = QWidget(self.table)
        chk_wrap.setProperty("itemId", str(entry.get("id", "") or ""))
        chk_l = QHBoxLayout(chk_wrap)
        chk_l.setContentsMargins(8, 0, 8, 0)
        chk_on = CheckBox(chk_wrap)
        chk_on.setChecked(bool(entry.get("enabled", True)))
        chk_on.toggled.connect(lambda _v: self._commit_if_auto())
        chk_l.addWidget(chk_on)
        self.table.setCellWidget(row, 1, chk_wrap)

        action = str(entry.get("action", "capture_translate"))
        icon_wrap = QWidget(self.table)
        icon_l = QHBoxLayout(icon_wrap)
        icon_l.setContentsMargins(4, 2, 4, 2)
        icon_l.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon_btn = IconPickerToolButton(
            str(entry.get("icon", "") or default_icon_for_toolbar_action(action)),
            default_icon=default_icon_for_toolbar_action(action),
            parent=icon_wrap,
        )
        icon_btn.setEnabled(action_supports_icon(action))
        icon_btn.icon_changed.connect(lambda _icon: self._commit_if_auto())
        icon_l.addWidget(icon_btn)
        self.table.setCellWidget(row, 2, icon_wrap)

        label_wrap = QWidget(self.table)
        label_l = QHBoxLayout(label_wrap)
        label_l.setContentsMargins(4, 2, 4, 2)
        label_l.setSpacing(4)
        ed_label = LineEdit(label_wrap)
        ed_label.setMinimumWidth(100)
        ed_label.setText(str(entry.get("label", "")))
        ed_label.setCursorPosition(0)
        ed_label.setEnabled(action_supports_label(action))
        ed_label.editingFinished.connect(self._commit_if_auto)
        btn_edit_inline = ToolButton(load_qta_icon("mdi6.pencil-outline"), label_wrap)
        btn_edit_inline.setToolTip("Edit toolbar item, expand, colors, and workflow…")
        btn_edit_inline.setFixedSize(28, 28)
        btn_edit_inline.clicked.connect(
            lambda _c=False, w=label_wrap: self._edit_item_by_widget(w)
        )
        label_l.addWidget(ed_label, 1)
        label_l.addWidget(btn_edit_inline)
        self.table.setCellWidget(row, 3, label_wrap)

        cb_act = ComboBox(self.table)
        cb_act.setMinimumWidth(160)
        populate_capture_toolbar_action_combo(cb_act, self.s, action, with_icons=False)
        self.table.setCellWidget(row, 4, cb_act)

        cb_row = ComboBox(self.table)
        for r_num in range(1, CAPTURE_TOOLBAR_MAX_ROWS + 1):
            cb_row.addItem(f"Row {r_num}", userData=r_num)
        cb_row.setCurrentIndex(max(0, cb_row.findData(normalize_capture_toolbar_row(entry.get("row", 1)))))
        cb_row.currentIndexChanged.connect(lambda _i, c=cb_row: self._on_row_combo_changed(c))
        self.table.setCellWidget(row, 5, cb_row)

        txt_wrap = QWidget(self.table)
        txt_l = QHBoxLayout(txt_wrap)
        txt_l.setContentsMargins(8, 0, 8, 0)
        chk_txt = CheckBox("Show", txt_wrap)
        chk_txt.setChecked(bool(entry.get("show_text", default_show_text_for_toolbar_action(action))))
        chk_txt.setEnabled(action_supports_text(action))
        chk_txt.toggled.connect(lambda _v: self._commit_if_auto())
        txt_l.addWidget(chk_txt)
        self.table.setCellWidget(row, 6, txt_wrap)

        exp_wrap = QWidget(self.table)
        exp_l = QHBoxLayout(exp_wrap)
        exp_l.setContentsMargins(8, 0, 8, 0)
        chk_exp = CheckBox("Expand", exp_wrap)
        chk_exp.setChecked(bool(entry.get("expand", False)) and action_supports_expand(action))
        chk_exp.setEnabled(action_supports_expand(action))
        chk_exp.setToolTip("Expand item to fill spare horizontal space in its row")
        chk_exp.toggled.connect(lambda _v: self._commit_if_auto())
        exp_l.addWidget(chk_exp)
        self.table.setCellWidget(row, 7, exp_wrap)

        btn_colors = PushButton(self.table)
        btn_colors.setProperty("buttonColor", str(entry.get("button_color", "auto") or "auto"))
        btn_colors.setProperty("iconColor", str(entry.get("icon_color", "auto") or "auto"))
        btn_colors.setProperty("textColor", str(entry.get("text_color", "auto") or "auto"))
        btn_colors.setEnabled(action_supports_colors(action))
        self._refresh_color_button(btn_colors)
        btn_colors.clicked.connect(
            lambda _c=False, b=btn_colors, lbl=ed_label, act_c=cb_act, ib=icon_btn: self._edit_item_colors(
                b, lbl, act_c, ib
            )
        )
        self.table.setCellWidget(row, 8, btn_colors)

        btn_wf = PushButton(
            "Custom*" if entry.get("task_settings") else "Overrides…",
            self.table,
        )
        btn_wf.setEnabled(action_supports_workflow(action))
        btn_wf.setProperty("taskSettings", copy.deepcopy(entry.get("task_settings", {})))
        btn_wf.clicked.connect(
            lambda _c=False, b=btn_wf: self._edit_item_by_workflow_widget(b)
        )
        self.table.setCellWidget(row, 9, btn_wf)

        cb_act.currentIndexChanged.connect(
            lambda _i, ib=icon_btn, lbl=ed_label, c=cb_act, t_chk=chk_txt, e_chk=chk_exp, c_btn=btn_colors, w_btn=btn_wf: self._on_action_changed(
                ib, lbl, c, t_chk, e_chk, c_btn, w_btn
            )
        )

        remove_btn = ToolButton(load_qta_icon("mdi6.delete-outline"), self.table)
        remove_btn.setToolTip("Remove toolbar item")
        remove_btn.setEnabled(len(self._items) > 1)
        remove_btn.clicked.connect(lambda _checked=False, b=remove_btn: self._remove_row_by_widget(b))
        self.table.setCellWidget(row, 10, remove_btn)
        return row

    def _refresh_color_button(self, btn: PushButton) -> None:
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
            is_primary=False,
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
        pseudo = {
            "label": ed_label.text().strip() or str(cb_act.currentText()),
            "action": str(cb_act.currentData() or "capture_translate"),
            "icon": icon_btn.icon_name(),
            "button_color": str(btn_colors.property("buttonColor") or "auto"),
            "icon_color": str(btn_colors.property("iconColor") or "auto"),
            "text_color": str(btn_colors.property("textColor") or "auto"),
        }
        dlg = SnipItemStyleDialog(pseudo, is_primary=False, parent=self)
        if dlg.exec() == int(QDialog.DialogCode.Accepted):
            b_col, i_col, t_col = dlg.result_colors()
            btn_colors.setProperty("buttonColor", b_col)
            btn_colors.setProperty("iconColor", i_col)
            btn_colors.setProperty("textColor", t_col)
            self._refresh_color_button(btn_colors)
            self._commit_if_auto()

    def _on_action_changed(
        self,
        icon_btn: IconPickerToolButton,
        ed_label: LineEdit,
        cb_act: ComboBox,
        chk_txt: CheckBox,
        chk_exp: CheckBox,
        btn_colors: PushButton,
        btn_wf: PushButton,
    ) -> None:
        action = str(cb_act.currentData() or "capture_translate")
        def_ico = default_icon_for_toolbar_action(action)
        icon_btn.set_default_icon(def_ico)
        icon_btn.set_icon_name(def_ico)
        icon_btn.setEnabled(action_supports_icon(action))
        ed_label.setText(default_label_for_toolbar_action(action, self.s))
        ed_label.setEnabled(action_supports_label(action))
        supports_text = action_supports_text(action)
        chk_txt.blockSignals(True)
        chk_txt.setChecked(default_show_text_for_toolbar_action(action))
        chk_txt.setEnabled(supports_text)
        chk_txt.blockSignals(False)
        supports_exp = action_supports_expand(action)
        chk_exp.blockSignals(True)
        if not supports_exp:
            chk_exp.setChecked(False)
        chk_exp.setEnabled(supports_exp)
        chk_exp.blockSignals(False)
        btn_colors.setEnabled(action_supports_colors(action))
        btn_wf.setEnabled(action_supports_workflow(action))
        self._commit_if_auto()

    def _edit_selected_item(self) -> None:
        item_idx = self._current_item_index()
        if item_idx is None and self._items:
            item_idx = 0
        if item_idx is not None:
            self.edit_item_at(item_idx)

    def _edit_item_by_widget(self, label_wrap: QWidget) -> None:
        for table_row in range(self.table.rowCount()):
            if self.table.cellWidget(table_row, 3) is label_wrap:
                item_idx = self._item_index_for_table_row(table_row)
                if item_idx is not None:
                    self.edit_item_at(item_idx)
                break

    def _edit_item_by_workflow_widget(self, btn_wf: QWidget) -> None:
        for table_row in range(self.table.rowCount()):
            if self.table.cellWidget(table_row, 9) is btn_wf:
                item_idx = self._item_index_for_table_row(table_row)
                if item_idx is not None:
                    self.edit_item_at(item_idx)
                break

    def edit_item_at(self, row: int) -> None:
        """Open the unified item/expand/colors/workflow editor for item index *row*."""
        self._items = self.collect_items()
        if not (0 <= row < len(self._items)):
            return
        dlg = CaptureToolbarItemDialog(self.controller, self._items[row], is_new=False, parent=self)
        if dlg.exec() == int(QDialog.DialogCode.Accepted):
            updated = dlg.result_item()
            self._items[row] = updated
            new_idx = self._sort_items_by_row(track_item=updated)
            self._populate_table(select_row=new_idx)
            self._commit_if_auto()

    def _duplicate_selected(self) -> None:
        item_idx = self._current_item_index()
        if item_idx is None:
            return
        self._items = self.collect_items()
        if not (0 <= item_idx < len(self._items)):
            return
        label = str(self._items[item_idx].get("label") or self._items[item_idx].get("action") or "this item")
        if not confirm_action(
            self,
            "Duplicate Toolbar Item?",
            f"Create a copy of '{label}' in the Capture Window toolbar?",
            yes_text="Duplicate",
        ):
            return
        clone = copy.deepcopy(self._items[item_idx])
        clone["id"] = f"cap_dup_{len(self._items)}_{clone.get('action', 'item')}"
        if action_supports_label(str(clone.get("action", ""))):
            clone["label"] = f"{clone['label']} (Copy)"
        self._items.insert(item_idx + 1, clone)
        self._populate_table(select_row=item_idx + 1)
        self._commit_if_auto()

    def _open_custom_actions_manager(self) -> None:
        dlg = CustomActionsManagerDialog(self.controller, self)
        dlg.exec()
        self._items = self.collect_items()
        self._populate_table(select_row=self._current_item_index() or 0)
        self._commit_if_auto()

    def _on_row_combo_changed(self, cb_row: ComboBox) -> None:
        if self._loading:
            return
        for table_row in range(self.table.rowCount()):
            if self.table.cellWidget(table_row, 5) is cb_row:
                item_idx = self._item_index_for_table_row(table_row)
                if item_idx is not None:
                    self._items = self.collect_items()
                    if 0 <= item_idx < len(self._items):
                        tracked = self._items[item_idx]
                        new_idx = self._sort_items_by_row(track_item=tracked)
                        self._populate_table(select_row=new_idx)
                        self._commit_if_auto()
                break

    def collect_items(self) -> list[dict[str, Any]]:
        """Collect normalized toolbar entries from the current table rows."""
        collected: list[dict[str, Any]] = []
        for row in range(self.table.rowCount()):
            if row not in self._table_row_to_item_idx:
                continue
            chk_wrap = self.table.cellWidget(row, 1)
            icon_wrap = self.table.cellWidget(row, 2)
            label_wrap = self.table.cellWidget(row, 3)
            cb_act = self.table.cellWidget(row, 4)
            cb_row = self.table.cellWidget(row, 5)
            txt_wrap = self.table.cellWidget(row, 6)
            exp_wrap = self.table.cellWidget(row, 7)
            btn_colors = self.table.cellWidget(row, 8)
            btn_wf = self.table.cellWidget(row, 9)
            icon_btn = icon_wrap.findChild(IconPickerToolButton) if icon_wrap else None
            ed_label = label_wrap.findChild(LineEdit) if label_wrap else None
            if not (
                chk_wrap
                and icon_btn is not None
                and ed_label is not None
                and isinstance(cb_act, ComboBox)
                and isinstance(cb_row, ComboBox)
                and txt_wrap
                and exp_wrap
                and isinstance(btn_colors, PushButton)
                and isinstance(btn_wf, PushButton)
            ):
                continue
            chk_on = chk_wrap.findChild(CheckBox)
            chk_txt = txt_wrap.findChild(CheckBox)
            chk_exp = exp_wrap.findChild(CheckBox)
            action = str(cb_act.currentData() or "capture_translate")
            ts = btn_wf.property("taskSettings")
            stored_id = str(chk_wrap.property("itemId") or "").strip() or f"cap_{row}_{action}"
            raw = {
                "id": stored_id,
                "enabled": chk_on.isChecked() if chk_on is not None else True,
                "icon": icon_btn.icon_name(),
                "label": ed_label.text().strip(),
                "action": action,
                "row": normalize_capture_toolbar_row(cb_row.currentData()),
                "show_text": chk_txt.isChecked() if chk_txt is not None else False,
                "expand": chk_exp.isChecked() if chk_exp is not None else False,
                "button_color": str(btn_colors.property("buttonColor") or "auto"),
                "icon_color": str(btn_colors.property("iconColor") or "auto"),
                "text_color": str(btn_colors.property("textColor") or "auto"),
                "task_settings": ts if isinstance(ts, dict) else {},
            }
            norm = normalize_capture_toolbar_item(raw, settings=self.s)
            if norm is not None:
                collected.append(norm)
        return collected

    def _emit_toolbar_changed(self) -> None:
        sig = getattr(self.controller, "capture_toolbar_changed", None)
        if sig is not None:
            sig.emit()

    def _commit_if_auto(self) -> None:
        if self._loading or not self._auto_save:
            return
        self.save()

    def save(self) -> list[dict[str, Any]]:
        """Persist current toolbar items and notify CaptureWindow."""
        self._items = save_capture_toolbar_items(self.s, self.collect_items())
        if hasattr(self, "_preview_bar"):
            self._preview_bar.update_preview(self._items)
        self._emit_toolbar_changed()
        return self._items

    def _add_item(self) -> None:
        self._items = self.collect_items()
        existing_actions = {str(it.get("action", "")) for it in self._items}
        suggested_action = "capture_translate"
        for spec in (*CAPTURE_TOOLBAR_EXTRA_SPECS, *CAPTURE_TOOLBAR_BUILTIN_SPECS):
            if spec[0] not in existing_actions:
                suggested_action = spec[0]
                break
        template = {
            "id": f"cap_add_{len(self._items)}_{suggested_action}",
            "action": suggested_action,
            "label": default_label_for_toolbar_action(suggested_action, self.s),
            "icon": default_icon_for_toolbar_action(suggested_action),
            "row": 1,
            "show_text": default_show_text_for_toolbar_action(suggested_action),
            "expand": False,
            "enabled": True,
        }
        dlg = CaptureToolbarItemDialog(self.controller, template, is_new=True, parent=self)
        if dlg.exec() != int(QDialog.DialogCode.Accepted):
            return
        new_entry = dlg.result_item()
        new_entry["id"] = f"cap_add_{len(self._items)}_{new_entry.get('action', 'item')}"
        self._items.append(new_entry)
        new_idx = self._sort_items_by_row(track_item=new_entry)
        self._populate_table(select_row=new_idx)
        self._commit_if_auto()

    def _remove_row_by_widget(self, button: QWidget) -> None:
        for table_row in range(self.table.rowCount()):
            if self.table.cellWidget(table_row, 10) is button:
                item_idx = self._item_index_for_table_row(table_row)
                if item_idx is not None:
                    self._remove_at_index(item_idx)
                break

    def _remove_selected(self) -> None:
        item_idx = self._current_item_index()
        if item_idx is not None:
            self._remove_at_index(item_idx)

    def _remove_at_index(self, item_idx: int) -> None:
        self._items = self.collect_items()
        if len(self._items) <= 1 or not (0 <= item_idx < len(self._items)):
            return
        label = str(self._items[item_idx].get("label") or self._items[item_idx].get("action") or "this item")
        if not confirm_action(
            self,
            "Remove Toolbar Item?",
            f"Remove '{label}' from the Capture Window toolbar?",
            yes_text="Remove",
        ):
            return
        self._items.pop(item_idx)
        self._populate_table(select_row=min(item_idx, len(self._items) - 1))
        self._commit_if_auto()

    def move_row(self, from_row: int, to_row: int) -> bool:
        """Move item from index *from_row* to *to_row* (updating row group if crossed)."""
        self._items = self.collect_items()
        if not (0 <= from_row < len(self._items)) or not (0 <= to_row < len(self._items)):
            return False
        if from_row == to_row:
            return False
        target_row_num = normalize_capture_toolbar_row(self._items[to_row].get("row", 1))
        moved = self._items.pop(from_row)
        moved["row"] = target_row_num
        self._items.insert(to_row, moved)
        new_idx = self._sort_items_by_row(track_item=moved)
        self._populate_table(select_row=new_idx)
        self._commit_if_auto()
        return True

    def move_item_to_toolbar_row(self, from_item_idx: int, target_row: int) -> bool:
        """Assign item at *from_item_idx* to *target_row* and move it into that group."""
        self._items = self.collect_items()
        if not (0 <= from_item_idx < len(self._items)):
            return False
        norm_target = normalize_capture_toolbar_row(target_row)
        moved = self._items[from_item_idx]
        if normalize_capture_toolbar_row(moved.get("row", 1)) == norm_target:
            return False
        moved["row"] = norm_target
        new_idx = self._sort_items_by_row(track_item=moved)
        self._populate_table(select_row=new_idx)
        self._commit_if_auto()
        return True

    def _move_selected(self, delta: int) -> None:
        item_idx = self._current_item_index()
        if item_idx is not None:
            self.move_row(item_idx, item_idx + delta)

    def _reset_defaults(self) -> None:
        if not confirm_reset_defaults(
            self,
            "Reset Capture Toolbar?",
            "Restore all Capture Window toolbar buttons, order, rows, icons, and labels to defaults?",
        ):
            return
        self._items = default_capture_toolbar_items()
        self._populate_table(select_row=0)
        self._commit_if_auto()


def build_capture_toolbar_page(dialog: Any) -> QWidget:
    """Build the dedicated Capture Toolbar settings page."""
    w = QWidget()
    vl = QVBoxLayout(w)
    vl.setContentsMargins(0, 0, 0, 0)
    vl.setSpacing(12)

    title = SubtitleLabel("Capture Window Toolbar", w)
    vl.addWidget(title)

    editor = CaptureToolbarEditorWidget(dialog.controller, w, auto_save=True)
    dialog._capture_toolbar_editor = editor
    vl.addWidget(editor, 1)
    return w
