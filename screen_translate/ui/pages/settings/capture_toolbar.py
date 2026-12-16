"""Capture Window Toolbar settings page and drag-reorderable editor widget."""

from __future__ import annotations

from typing import Any

from PyQt6.QtCore import QEvent, QObject, QRect, QSize, Qt
from PyQt6.QtGui import QMouseEvent, QPainter, QPaintEvent
from PyQt6.QtWidgets import (
    QAbstractItemView,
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
    ToolButton,
    isDarkTheme,
    qconfig,
)

from screen_translate.config.capture_presets import CAPTURE_PRESET_ACTION, load_capture_presets
from screen_translate.config.capture_toolbar import (
    CAPTURE_TOOLBAR_BUILTIN_SPECS,
    CAPTURE_TOOLBAR_EXTRA_SPECS,
    CAPTURE_TOOLBAR_MAX_ROWS,
    action_supports_icon,
    action_supports_label,
    action_supports_text,
    default_capture_toolbar_items,
    default_icon_for_toolbar_action,
    default_label_for_toolbar_action,
    load_capture_toolbar_items,
    normalize_capture_toolbar_item,
    normalize_capture_toolbar_row,
    save_capture_toolbar_items,
)
from screen_translate.ui.hotkeys import load_custom_actions
from screen_translate.ui.widgets import IconPickerToolButton, load_qta_icon

from .common import confirm_action, confirm_reset_defaults


def populate_capture_toolbar_action_combo(combo: ComboBox, settings: Any, selected_action: str) -> None:
    """Populate a ComboBox with grouped Capture Window controls, actions, presets, and custom tasks."""
    combo.clear()

    def _add_group(title: str, entries: list[tuple[str, str]]) -> None:
        if not entries:
            return
        combo.addItem(f"— {title} —", userData=None)
        if hasattr(combo, "items") and combo.items:
            combo.items[-1].isEnabled = False
        for act_id, label in entries:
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
    """Live visual preview of the Capture Window floating toolbar rows."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("CaptureToolbarLivePreview")
        self._last_items: list[dict[str, Any]] = []
        self._outer = QVBoxLayout(self)
        self._outer.setContentsMargins(10, 8, 10, 8)
        self._outer.setSpacing(6)
        qconfig.themeChanged.connect(self._on_theme_changed)
        self.destroyed.connect(self._disconnect_theme)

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

    def update_preview(self, items: list[dict[str, Any]]) -> None:
        """Render *items* grouped by row into the live preview strip."""
        self._last_items = [dict(it) for it in items]
        self._clear_preview()

        dark = isDarkTheme()
        bar_bg = "rgba(24, 24, 28, 244)" if dark else "rgba(251, 251, 252, 246)"
        bar_border = "rgba(72, 74, 82, 220)" if dark else "rgba(204, 208, 216, 220)"
        sep_color = "rgba(72, 74, 82, 180)" if dark else "rgba(208, 212, 220, 210)"
        pill_bg = "rgba(255, 255, 255, 14)" if dark else "rgba(0, 0, 0, 10)"
        pill_fg = "#f0f0f2" if dark else "#1c1c1e"
        muted_fg = "#a1a1aa" if dark else "#63636e"

        self.setStyleSheet(f"""
            QFrame#CaptureToolbarLivePreview {{
                background-color: {bar_bg};
                border: 1px solid {bar_border};
                border-radius: 9px;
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
            for it in rows[row_num]:
                action = str(it.get("action", ""))
                icon_name = str(it.get("icon", "") or default_icon_for_toolbar_action(action))
                label = str(it.get("label", "") or default_label_for_toolbar_action(action))
                show_text = bool(it.get("show_text", False))

                if action == "spacer":
                    rl.addStretch(1)
                    continue
                if action == "separator":
                    vsep = QFrame(self)
                    vsep.setFixedSize(1, 16)
                    vsep.setStyleSheet(f"background-color: {sep_color}; border: none;")
                    rl.addWidget(vsep)
                    continue
                if action == "mode_switch":
                    if show_text:
                        pill = QLabel("Lens  |  Capture", self)
                        pill.setFixedHeight(24)
                        pill.setStyleSheet(
                            f"background-color: {pill_bg}; color: {pill_fg}; "
                            f"border: 1px solid {sep_color}; border-radius: 6px; padding: 0 8px; font-size: 11px;"
                        )
                        rl.addWidget(pill)
                    else:
                        for ico in ("mdi6.google-lens", "mdi6.camera-outline"):
                            b = ToolButton(load_qta_icon(ico), self)
                            b.setFixedSize(24, 24)
                            b.setIconSize(QSize(13, 13))
                            b.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                            rl.addWidget(b)
                    continue
                if action == "languages":
                    lang_pill = QLabel("Source  v   <->   Target  v", self)
                    lang_pill.setFixedHeight(24)
                    lang_pill.setStyleSheet(
                        f"background-color: {pill_bg}; color: {pill_fg}; "
                        f"border: 1px solid {sep_color}; border-radius: 6px; padding: 0 8px; font-size: 11px;"
                    )
                    rl.addWidget(lang_pill)
                    continue

                if show_text:
                    btn: PushButton | ToolButton = PushButton(label, self)
                    btn.setIcon(load_qta_icon(icon_name))
                    btn.setFixedHeight(28)
                    btn.setIconSize(QSize(14, 14))
                else:
                    btn = ToolButton(load_qta_icon(icon_name), self)
                    btn.setFixedSize(26, 26)
                    btn.setIconSize(QSize(14, 14))
                btn.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                btn.setToolTip(label)
                rl.addWidget(btn)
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

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        hint = BodyLabel(
            "Customize Capture Window toolbar buttons: drag the handle to reorder, toggle visibility, assign rows (1-7), rename labels/tooltips, pick icons, or add extra actions and Capture Presets.",
            self,
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)

        toolbar = QHBoxLayout()
        toolbar.setContentsMargins(0, 0, 0, 0)
        toolbar.setSpacing(6)

        self.btn_add = PushButton("Add", self)
        self.btn_add.setIcon(load_qta_icon("mdi6.plus"))
        self.btn_add.clicked.connect(self._add_item)

        self.btn_remove = PushButton("Remove", self)
        self.btn_remove.setIcon(load_qta_icon("mdi6.delete-outline"))
        self.btn_remove.clicked.connect(self._remove_selected)

        self.btn_up = ToolButton(load_qta_icon("mdi6.chevron-up"), self)
        self.btn_up.setToolTip("Move up")
        self.btn_up.clicked.connect(lambda: self._move_selected(-1))

        self.btn_down = ToolButton(load_qta_icon("mdi6.chevron-down"), self)
        self.btn_down.setToolTip("Move down")
        self.btn_down.clicked.connect(lambda: self._move_selected(1))

        self.btn_reset = PushButton("Reset", self)
        self.btn_reset.setIcon(load_qta_icon("mdi6.refresh"))
        self.btn_reset.clicked.connect(self._reset_defaults)

        for btn in (self.btn_add, self.btn_remove, self.btn_up, self.btn_down):
            toolbar.addWidget(btn)
        toolbar.addStretch(1)
        toolbar.addWidget(self.btn_reset)
        layout.addLayout(toolbar)

        self._preview_bar = _CaptureToolbarPreviewBar(self)
        layout.addWidget(self._preview_bar)

        self.table = TableWidget(self)
        self.table.setObjectName("capture_toolbar_editor_table")
        self.table.setBorderVisible(True)
        self.table.setBorderRadius(8)
        self.table.setColumnCount(8)
        self.table.setHorizontalHeaderLabels(
            ["", "On", "Icon", "Label / Tooltip", "Control / Action", "Row", "Text", ""]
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
        self.table.setColumnWidth(3, 170)
        self.table.setColumnWidth(4, 220)
        self.table.setMinimumHeight(340)
        self.table.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.table.itemSelectionChanged.connect(self._sync_toolbar_buttons)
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
        fixed_cols = sum(self.table.columnWidth(c) for c in (0, 1, 2, 5, 6, 7))
        min_label = 170
        min_action = 220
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
        self.btn_up.setEnabled(has_sel and item_idx is not None and item_idx > 0)
        self.btn_down.setEnabled(has_sel and item_idx is not None and item_idx < len(self._items) - 1)

    def _append_row(self, entry: dict[str, Any]) -> int:
        row = self.table.rowCount()
        self.table.insertRow(row)
        self.table.setRowHeight(row, 46)

        handle = _CaptureToolbarDragHandle(self, self.table)
        self.table.setCellWidget(row, 0, handle)

        chk_wrap = QWidget(self.table)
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

        ed_label = LineEdit(self.table)
        ed_label.setMinimumWidth(110)
        ed_label.setText(str(entry.get("label", "")))
        ed_label.setCursorPosition(0)
        ed_label.setEnabled(action_supports_label(action))
        ed_label.editingFinished.connect(self._commit_if_auto)
        self.table.setCellWidget(row, 3, ed_label)

        cb_act = ComboBox(self.table)
        cb_act.setMinimumWidth(170)
        populate_capture_toolbar_action_combo(cb_act, self.s, action)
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
        chk_txt.setChecked(bool(entry.get("show_text", action_supports_text(action))))
        chk_txt.setEnabled(action_supports_text(action))
        chk_txt.toggled.connect(lambda _v: self._commit_if_auto())
        txt_l.addWidget(chk_txt)
        self.table.setCellWidget(row, 6, txt_wrap)

        cb_act.currentIndexChanged.connect(
            lambda _i, ib=icon_btn, lbl=ed_label, c=cb_act, t_chk=chk_txt: self._on_action_changed(
                ib, lbl, c, t_chk
            )
        )

        remove_btn = ToolButton(load_qta_icon("mdi6.delete-outline"), self.table)
        remove_btn.setToolTip("Remove toolbar item")
        remove_btn.setEnabled(len(self._items) > 1)
        remove_btn.clicked.connect(lambda _checked=False, b=remove_btn: self._remove_row_by_widget(b))
        self.table.setCellWidget(row, 7, remove_btn)
        return row

    def _on_action_changed(
        self,
        icon_btn: IconPickerToolButton,
        ed_label: LineEdit,
        cb_act: ComboBox,
        chk_txt: CheckBox,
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
        chk_txt.setChecked(supports_text)
        chk_txt.setEnabled(supports_text)
        chk_txt.blockSignals(False)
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
            ed_label = self.table.cellWidget(row, 3)
            cb_act = self.table.cellWidget(row, 4)
            cb_row = self.table.cellWidget(row, 5)
            txt_wrap = self.table.cellWidget(row, 6)
            icon_btn = icon_wrap.findChild(IconPickerToolButton) if icon_wrap else None
            if not (
                chk_wrap
                and icon_btn is not None
                and isinstance(ed_label, LineEdit)
                and isinstance(cb_act, ComboBox)
                and isinstance(cb_row, ComboBox)
                and txt_wrap
            ):
                continue
            chk_on = chk_wrap.findChild(CheckBox)
            chk_txt = txt_wrap.findChild(CheckBox)
            action = str(cb_act.currentData() or "capture_translate")
            raw = {
                "id": f"cap_{row}_{action}",
                "enabled": chk_on.isChecked() if chk_on is not None else True,
                "icon": icon_btn.icon_name(),
                "label": ed_label.text().strip(),
                "action": action,
                "row": normalize_capture_toolbar_row(cb_row.currentData()),
                "show_text": chk_txt.isChecked() if chk_txt is not None else False,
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
        chosen_action = "capture_translate"
        for spec in (*CAPTURE_TOOLBAR_BUILTIN_SPECS, *CAPTURE_TOOLBAR_EXTRA_SPECS):
            if spec[0] not in existing_actions:
                chosen_action = spec[0]
                break
        new_entry = normalize_capture_toolbar_item(
            {
                "id": f"cap_add_{len(self._items)}_{chosen_action}",
                "action": chosen_action,
                "enabled": True,
                "row": 1,
            },
            settings=self.s,
        )
        if new_entry is None:
            return
        self._items.append(new_entry)
        new_idx = self._sort_items_by_row(track_item=new_entry)
        self._populate_table(select_row=new_idx)
        self._commit_if_auto()

    def _remove_row_by_widget(self, button: QWidget) -> None:
        for table_row in range(self.table.rowCount()):
            if self.table.cellWidget(table_row, 7) is button:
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
