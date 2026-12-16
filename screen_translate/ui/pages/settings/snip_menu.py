"""Snip Quick Menu settings page and reusable editor widget."""

from __future__ import annotations

import copy
from typing import Any

from PyQt6.QtCore import QEvent, QObject, QRect, QSize, Qt
from PyQt6.QtGui import QColor, QIcon, QMouseEvent, QPainter, QPaintEvent, QPixmap
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QColorDialog,
    QDialog,
    QFormLayout,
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
    PrimaryPushButton,
    PushButton,
    TableWidget,
    ToolButton,
    TransparentTogglePushButton,
    TransparentToggleToolButton,
    TransparentToolButton,
    isDarkTheme,
    qconfig,
    setCustomStyleSheet,
    themeColor,
)

from screen_translate.ui.hotkeys import (
    SNIP_BUTTON_COLOR_PRESETS,
    SNIP_FG_COLOR_PRESETS,
    SNIP_MENU_CONTROL_IDS,
    SNIP_MENU_MAX_ROWS,
    SNIP_MODE_ACTIONS,
    color_choice_label,
    default_icon_for_action,
    default_snip_menu_items,
    load_snip_menu_items,
    normalize_snip_menu_item,
    normalize_snip_menu_row,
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
from screen_translate.ui.widgets.icons import load_primary_qta_icon
from screen_translate.ui.widgets.language_flags import language_flag_icon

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


class _RowDragHandle(QLabel):
    """Drag grabber handle cell widget for reordering Quick Menu rows."""

    def __init__(self, editor: SnipMenuEditorWidget, parent: QWidget | None = None) -> None:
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

    def _current_item_index(self) -> int | None:
        table = self._editor.table
        for row in range(table.rowCount()):
            if table.cellWidget(row, 0) is self:
                return self._editor._item_index_for_table_row(row)
        return None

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
                        self._editor.move_item_to_menu_row(src_item_idx, div_row_num)
            event.accept()
            return
        super().mouseReleaseEvent(event)


class _SnipMenuPreviewBar(QFrame):
    """Live compact preview strip of the floating Snip Quick Menu."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("SnipMenuLivePreview")
        self._last_items: list[dict[str, Any]] = []
        self._outer = QVBoxLayout(self)
        self._outer.setContentsMargins(10, 7, 10, 7)
        self._outer.setSpacing(5)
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

    def update_preview(self, items: list[dict[str, Any]]) -> None:
        """Render *items* grouped by row into the live Quick Menu preview strip."""
        self._last_items = [dict(it) for it in items]
        self._clear_preview()

        dark = isDarkTheme()
        accent = themeColor().name()
        bar_bg = "rgba(26, 26, 30, 240)" if dark else "rgba(250, 250, 252, 246)"
        bar_border = "rgba(255, 255, 255, 36)" if dark else "rgba(0, 0, 0, 28)"
        sep_color = "rgba(255, 255, 255, 28)" if dark else "rgba(0, 0, 0, 22)"
        pill_fg = "#f0f0f2" if dark else "#1c1c1e"
        muted_fg = "#a1a1aa" if dark else "#63636e"

        self.setStyleSheet(f"""
            QFrame#SnipMenuLivePreview {{
                background-color: {bar_bg};
                border: 1px solid {bar_border};
                border-radius: 9px;
            }}
        """)

        header = CaptionLabel("LIVE PREVIEW", self)
        header.setStyleSheet(f"color: {muted_fg}; font-size: 10px; font-weight: 600; letter-spacing: 0.5px;")
        self._outer.addWidget(header)

        rows: dict[int, list[dict[str, Any]]] = {r: [] for r in range(1, SNIP_MENU_MAX_ROWS + 1)}
        for it in items:
            if bool(it.get("enabled", True)):
                rows.setdefault(normalize_snip_menu_row(it.get("row", 1)), []).append(it)
        non_empty = [r for r in range(1, SNIP_MENU_MAX_ROWS + 1) if rows[r]]
        if not non_empty:
            empty = CaptionLabel("All Quick Menu items are disabled.", self)
            empty.setStyleSheet(f"color: {muted_fg};")
            self._outer.addWidget(empty)
            return

        has_run_mode = any(
            str(e.get("action", "")) == "run_mode" and bool(e.get("enabled", True))
            for e in items
        )
        first_action_seen = False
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
                action = str(it.get("action", "translate"))
                label = str(it.get("label", "") or action)
                icon_name = str(it.get("icon", "") or default_icon_for_action(action))
                show_text = bool(it.get("show_text", True))
                btn_color = str(it.get("button_color", "auto") or "auto")
                icon_color = str(it.get("icon_color", "auto") or "auto")
                text_color = str(it.get("text_color", "auto") or "auto")
                has_custom_colors = any(c != "auto" for c in (btn_color, icon_color, text_color))

                if action in SNIP_MENU_CONTROL_IDS:
                    if action == "separator":
                        vsep = QFrame(self)
                        vsep.setFixedSize(1, 18)
                        vsep.setStyleSheet(f"background-color: {sep_color}; border: none;")
                        rl.addWidget(vsep)
                        continue
                    bg_hex, fg_hex, txt_hex = resolve_snip_item_colors(
                        it, is_dark=dark, is_primary=False, accent_hex=accent
                    )
                    if action == "mode_picker":
                        switch = QFrame(self)
                        switch.setObjectName("SnipModeSwitchPreview")
                        switch.setFixedHeight(30)
                        sl = QHBoxLayout(switch)
                        sl.setContentsMargins(2, 2, 2, 2)
                        sl.setSpacing(2)
                        switch_bg = (
                            bg_hex
                            if has_custom_colors and bg_hex
                            else ("rgba(255, 255, 255, 10)" if dark else "rgba(0, 0, 0, 10)")
                        )
                        switch_qss = (
                            f"QFrame#SnipModeSwitchPreview {{ background-color: {switch_bg}; "
                            f"border: 1px solid {sep_color}; border-radius: 7px; }} "
                            f"QFrame#SnipModeSwitchPreview TransparentTogglePushButton {{ padding: 0 7px; font-size: 12px; }}"
                        )
                        switch.setStyleSheet(switch_qss)
                        for idx_m, (mode_id, mode_label) in enumerate(SNIP_MODE_ACTIONS):
                            is_active_m = idx_m == 0
                            ico_name_m = default_icon_for_action(mode_id)
                            if has_custom_colors and icon_color != "auto":
                                ico_m = load_colored_qta_icon(ico_name_m, fg_hex)
                            elif is_active_m:
                                ico_m = load_primary_qta_icon(ico_name_m)
                            else:
                                ico_m = load_qta_icon(ico_name_m)
                            if show_text:
                                mb: QWidget = TransparentTogglePushButton(mode_label, switch)
                                mb.setFixedHeight(26)
                                mb.setIconSize(QSize(14, 14))
                            else:
                                mb = TransparentToggleToolButton(switch)
                                mb.setFixedSize(26, 26)
                                mb.setIconSize(QSize(14, 14))
                            mb.setIcon(ico_m)  # type: ignore[attr-defined]
                            mb.setChecked(is_active_m)  # type: ignore[attr-defined]
                            mb.setToolTip(mode_label)
                            mb.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                            mb.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                            sl.addWidget(mb)
                        switch.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                        rl.addWidget(switch)
                    elif action == "run_mode":
                        is_run_primary = btn_color in {"auto", "primary"}
                        bg_r, fg_r, txt_r = resolve_snip_item_colors(
                            it, is_dark=dark, is_primary=is_run_primary, accent_hex=accent
                        )
                        if has_custom_colors and icon_color != "auto":
                            run_ico = load_colored_qta_icon(icon_name, fg_r)
                        elif is_run_primary:
                            run_ico = load_primary_qta_icon(icon_name)
                        else:
                            run_ico = load_colored_qta_icon(icon_name, fg_r) if has_custom_colors else load_qta_icon(icon_name)
                        if show_text:
                            run_lbl = (
                                "Overlay"
                                if label.strip().lower() in {"", "run"}
                                else label
                            )
                            run_btn: PushButton | ToolButton = (
                                PrimaryPushButton(run_lbl, self)
                                if is_run_primary
                                else PushButton(run_lbl, self)
                            )
                            run_btn.setIcon(run_ico)
                            run_btn.setFixedHeight(30)
                            run_btn.setIconSize(QSize(14, 14))
                        else:
                            run_btn = ToolButton(run_ico, self)
                            run_btn.setFixedSize(30, 30)
                            run_btn.setIconSize(QSize(14, 14))
                        if any(c != "auto" for c in (btn_color, text_color)):
                            bg_rule = f"background-color: {bg_r}; " if bg_r else ""
                            run_qss = (
                                f"PushButton, PrimaryPushButton, ToolButton {{ "
                                f"{bg_rule}color: {txt_r}; "
                                f"border: 1px solid {sep_color}; border-radius: 6px; padding: 2px 9px; font-size: 11px; }}"
                            )
                            setCustomStyleSheet(run_btn, run_qss, run_qss)
                        run_btn.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                        run_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                        run_btn.setToolTip(label)
                        rl.addWidget(run_btn)
                    elif action in {"source_lang_picker", "target_lang_picker"}:
                        is_src = action == "source_lang_picker"
                        cb = ComboBox(self)
                        cb.setFixedHeight(26)
                        cb.setMinimumWidth(118)
                        cb.setMaximumWidth(175)
                        cb.setIconSize(QSize(14, 14))
                        cb.addItem(
                            "[JA] Japanese" if is_src else "[EN] English",
                            icon=language_flag_icon("ja" if is_src else "en"),
                        )
                        cb.setCurrentIndex(0)
                        cb.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                        cb.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                        if has_custom_colors:
                            bg_rule = f"background-color: {bg_hex}; " if bg_hex else ""
                            cb_qss = (
                                f"ComboBox {{ {bg_rule}color: {txt_hex or pill_fg}; "
                                f"border: 1px solid {sep_color}; border-radius: 6px; padding: 2px 8px; font-size: 11px; }}"
                            )
                            setCustomStyleSheet(cb, cb_qss, cb_qss)
                        if show_text and label:
                            wrap = QWidget(self)
                            wl = QHBoxLayout(wrap)
                            wl.setContentsMargins(0, 0, 0, 0)
                            wl.setSpacing(4)
                            lbl_w = QLabel(label, wrap)
                            lbl_w.setStyleSheet(f"color: {txt_hex or muted_fg}; font-size: 11px; font-weight: 600;")
                            wl.addWidget(lbl_w)
                            wl.addWidget(cb)
                            wrap.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                            rl.addWidget(wrap)
                        else:
                            cb.setToolTip(label)
                            rl.addWidget(cb)
                    elif action == "swap_languages":
                        ico = load_colored_qta_icon(icon_name, fg_hex) if has_custom_colors else load_qta_icon(icon_name)
                        if show_text and label:
                            swap_w: QWidget = PushButton(label, self)
                            swap_w.setIcon(ico)  # type: ignore[attr-defined]
                            swap_w.setFixedHeight(26)
                            swap_w.setIconSize(QSize(14, 14))
                        else:
                            swap_w = TransparentToolButton(ico, self)
                            swap_w.setFixedSize(26, 26)
                            swap_w.setIconSize(QSize(14, 14))
                        if has_custom_colors:
                            bg_rule = f"background-color: {bg_hex}; " if bg_hex else ""
                            btn_qss = (
                                f"PushButton, ToolButton, TransparentToolButton {{ "
                                f"{bg_rule}color: {txt_hex or pill_fg}; "
                                f"border: 1px solid {sep_color}; border-radius: 6px; padding: 2px 8px; font-size: 11px; }}"
                            )
                            setCustomStyleSheet(swap_w, btn_qss, btn_qss)
                        swap_w.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                        swap_w.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                        swap_w.setToolTip(label)
                        rl.addWidget(swap_w)
                    elif action == "ocr_engine_picker":
                        ico = load_colored_qta_icon(icon_name, fg_hex) if has_custom_colors else load_qta_icon(icon_name)
                        if show_text:
                            ocr_w: QWidget = PushButton(f"{label}: Tesseract", self)
                            ocr_w.setIcon(ico)  # type: ignore[attr-defined]
                            ocr_w.setFixedHeight(26)
                            ocr_w.setIconSize(QSize(14, 14))
                        else:
                            ocr_w = TransparentToolButton(ico, self)
                            ocr_w.setFixedSize(26, 26)
                            ocr_w.setIconSize(QSize(14, 14))
                        if has_custom_colors:
                            bg_rule = f"background-color: {bg_hex}; " if bg_hex else ""
                            btn_qss = (
                                f"PushButton, ToolButton, TransparentToolButton {{ "
                                f"{bg_rule}color: {txt_hex or pill_fg}; "
                                f"border: 1px solid {sep_color}; border-radius: 6px; padding: 2px 8px; font-size: 11px; }}"
                            )
                            setCustomStyleSheet(ocr_w, btn_qss, btn_qss)
                        ocr_w.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                        ocr_w.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                        ocr_w.setToolTip(label)
                        rl.addWidget(ocr_w)
                    continue

                is_primary = (not has_run_mode) and (not first_action_seen) and show_text
                first_action_seen = True
                bg_hex, fg_hex, txt_hex = resolve_snip_item_colors(
                    it, is_dark=dark, is_primary=is_primary, accent_hex=accent
                )
                if has_custom_colors:
                    ico = load_colored_qta_icon(icon_name, fg_hex)
                elif is_primary:
                    ico = load_primary_qta_icon(icon_name)
                else:
                    ico = load_qta_icon(icon_name)
                if show_text:
                    btn: PushButton | ToolButton = (
                        PrimaryPushButton(label, self) if is_primary else PushButton(label, self)
                    )
                    btn.setIcon(ico)
                    btn.setFixedHeight(28)
                    btn.setIconSize(QSize(14, 14))
                else:
                    btn = ToolButton(ico, self)
                    btn.setFixedSize(26, 26)
                    btn.setIconSize(QSize(14, 14))
                if has_custom_colors:
                    bg_rule = f"background-color: {bg_hex}; " if bg_hex else ""
                    btn_qss = (
                        f"PushButton, PrimaryPushButton, ToolButton {{ "
                        f"{bg_rule}color: {txt_hex}; "
                        f"border: 1px solid {sep_color}; border-radius: 6px; padding: 2px 9px; font-size: 11px; }}"
                    )
                    setCustomStyleSheet(btn, btn_qss, btn_qss)
                btn.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                btn.setToolTip(label)
                rl.addWidget(btn)
            rl.addStretch(1)
            self._outer.addLayout(rl)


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
        self._table_row_to_item_idx: dict[int, int] = {}
        self._item_idx_to_table_row: dict[int, int] = {}
        self._divider_row_num: dict[int, int] = {}
        self._items = load_snip_menu_items(self.s)

        self._build_ui()
        self.reload_from_settings()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        hint = BodyLabel(
            "Customize Quick Menu actions and controls: drag the handle to reorder, toggle visibility, assign rows (1-7), rename labels, pick custom icons, or attach workflow overrides.",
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

        self._preview_bar = _SnipMenuPreviewBar(self)
        layout.addWidget(self._preview_bar)

        self.table = TableWidget(self)
        self.table.setObjectName("snip_menu_editor_table")
        self.table.setBorderVisible(True)
        self.table.setBorderRadius(8)
        self.table.setColumnCount(10)
        self.table.setHorizontalHeaderLabels(
            ["", "On", "Icon", "Label", "Action", "Row", "Text", "Colors", "Workflow", ""]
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
        self.table.setColumnWidth(3, 150)
        self.table.setColumnWidth(4, 210)
        self.table.setMinimumHeight(250)
        self.table.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.table.itemSelectionChanged.connect(self._sync_toolbar_buttons)
        self.table.cellDoubleClicked.connect(self._on_table_cell_double_clicked)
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
        fixed_cols = sum(self.table.columnWidth(c) for c in (0, 1, 2, 5, 6, 7, 8, 9))
        min_label = 150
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

    def _item_index_for_table_row(self, table_row: int) -> int | None:
        return self._table_row_to_item_idx.get(table_row)

    def _divider_row_num_for_table_row(self, table_row: int) -> int | None:
        return self._divider_row_num.get(table_row)

    def _current_item_index(self) -> int | None:
        return self._item_index_for_table_row(self.table.currentRow())

    def _on_table_cell_double_clicked(self, table_row: int, _col: int) -> None:
        item_idx = self._item_index_for_table_row(table_row)
        if item_idx is not None:
            self.edit_item_at(item_idx)

    def _sort_items_by_row(self, track_item: dict[str, Any] | None = None) -> int:
        self._items.sort(key=lambda it: normalize_snip_menu_row(it.get("row", 1)))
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
        divider.setObjectName("snip_menu_row_divider")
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
        self._items = load_snip_menu_items(self.s)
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

            distinct_rows = {normalize_snip_menu_row(it.get("row", 1)) for it in self._items}
            show_dividers = len(distinct_rows) > 1 or (distinct_rows and min(distinct_rows) > 1)
            prev_menu_row: int | None = None
            for item_idx, item in enumerate(self._items):
                cur_menu_row = normalize_snip_menu_row(item.get("row", 1))
                if show_dividers and (
                    (prev_menu_row is None and cur_menu_row > 1)
                    or (prev_menu_row is not None and cur_menu_row > prev_menu_row)
                ):
                    self._append_row_divider(cur_menu_row)
                prev_menu_row = cur_menu_row
                table_row = self._append_row(item, item_idx=item_idx)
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

    def _append_row(self, entry: dict[str, Any], *, item_idx: int) -> int:
        row = self.table.rowCount()
        self.table.insertRow(row)
        self.table.setRowHeight(row, 46)

        handle = _RowDragHandle(self, self.table)
        self.table.setCellWidget(row, 0, handle)

        chk_wrap = QWidget(self.table)
        chk_l = QHBoxLayout(chk_wrap)
        chk_l.setContentsMargins(8, 0, 8, 0)
        chk_on = CheckBox(chk_wrap)
        chk_on.setChecked(bool(entry.get("enabled", True)))
        chk_on.toggled.connect(lambda _v: self._commit_if_auto())
        chk_l.addWidget(chk_on)
        self.table.setCellWidget(row, 1, chk_wrap)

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
        self.table.setCellWidget(row, 2, icon_wrap)

        label_wrap = QWidget(self.table)
        label_l = QHBoxLayout(label_wrap)
        label_l.setContentsMargins(4, 2, 4, 2)
        label_l.setSpacing(4)
        ed_label = LineEdit(label_wrap)
        ed_label.setMinimumWidth(100)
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
        self.table.setCellWidget(row, 3, label_wrap)

        cb_act = ComboBox(self.table)
        cb_act.setMinimumWidth(150)
        populate_grouped_snip_action_combo(cb_act, self.s, action, with_icons=False)
        self.table.setCellWidget(row, 4, cb_act)

        cb_row = ComboBox(self.table)
        for r_num in range(1, SNIP_MENU_MAX_ROWS + 1):
            cb_row.addItem(f"Row {r_num}", userData=r_num)
        row_val = normalize_snip_menu_row(entry.get("row", 1))
        cb_row.setCurrentIndex(max(0, cb_row.findData(row_val)))
        cb_row.currentIndexChanged.connect(lambda _i, c=cb_row: self._on_row_combo_changed(c))
        self.table.setCellWidget(row, 5, cb_row)

        txt_wrap = QWidget(self.table)
        txt_l = QHBoxLayout(txt_wrap)
        txt_l.setContentsMargins(8, 0, 8, 0)
        chk_txt = CheckBox("Show", txt_wrap)
        chk_txt.setChecked(bool(entry.get("show_text", True)))
        chk_txt.toggled.connect(lambda _v: self._commit_if_auto())
        txt_l.addWidget(chk_txt)
        self.table.setCellWidget(row, 6, txt_wrap)

        btn_colors = PushButton(self.table)
        btn_colors.setProperty("buttonColor", str(entry.get("button_color", "auto") or "auto"))
        btn_colors.setProperty("iconColor", str(entry.get("icon_color", "auto") or "auto"))
        btn_colors.setProperty("textColor", str(entry.get("text_color", "auto") or "auto"))
        self._refresh_color_button(btn_colors, is_primary=(action == "run_mode"))
        btn_colors.clicked.connect(
            lambda _c=False, b=btn_colors, lbl=ed_label, act_c=cb_act, ib=icon_btn: self._edit_item_colors(
                b, lbl, act_c, ib
            )
        )
        self.table.setCellWidget(row, 7, btn_colors)

        btn_wf = PushButton(
            "Custom*" if entry.get("task_settings") else "Overrides…",
            self.table,
        )
        btn_wf.setEnabled(action not in ({"reselect", "cancel"} | SNIP_MENU_CONTROL_IDS))
        btn_wf.setProperty("taskSettings", copy.deepcopy(entry.get("task_settings", {})))
        btn_wf.clicked.connect(
            lambda _c=False, b=btn_wf: self._edit_item_by_workflow_widget(b)
        )
        cb_act.currentIndexChanged.connect(
            lambda _i, ib=icon_btn, b=btn_wf, c=cb_act: self._on_action_changed(ib, b, c)
        )
        self.table.setCellWidget(row, 8, btn_wf)

        remove_btn = ToolButton(load_qta_icon("mdi6.delete-outline"), self.table)
        remove_btn.setToolTip("Remove quick menu item")
        remove_btn.setEnabled(len(self._items) > 1)
        remove_btn.clicked.connect(
            lambda _checked=False, btn=remove_btn: self._remove_row_by_widget(btn)
        )
        self.table.setCellWidget(row, 9, remove_btn)
        return row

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
        action_val = str(cb_act.currentData() or "translate")
        pseudo = {
            "label": ed_label.text().strip() or str(cb_act.currentText()),
            "action": action_val,
            "icon": icon_btn.icon_name(),
            "button_color": str(btn_colors.property("buttonColor") or "auto"),
            "icon_color": str(btn_colors.property("iconColor") or "auto"),
            "text_color": str(btn_colors.property("textColor") or "auto"),
        }
        dlg = SnipItemStyleDialog(
            pseudo,
            is_primary=(action_val == "run_mode"),
            parent=self,
        )
        if dlg.exec() == int(QDialog.DialogCode.Accepted):
            b_col, i_col, t_col = dlg.result_colors()
            btn_colors.setProperty("buttonColor", b_col)
            btn_colors.setProperty("iconColor", i_col)
            btn_colors.setProperty("textColor", t_col)
            self._refresh_color_button(
                btn_colors,
                is_primary=(action_val == "run_mode"),
            )
            self._commit_if_auto()

    def _on_row_combo_changed(self, cb_row: ComboBox) -> None:
        if self._loading:
            return
        item_idx: int | None = None
        for table_row in range(self.table.rowCount()):
            if self.table.cellWidget(table_row, 5) is cb_row:
                item_idx = self._item_index_for_table_row(table_row)
                break
        if item_idx is None:
            return
        self._items = self.collect_items()
        if not (0 <= item_idx < len(self._items)):
            return
        moved_item = self._items[item_idx]
        moved_item["row"] = normalize_snip_menu_row(cb_row.currentData())
        new_idx = self._sort_items_by_row(track_item=moved_item)
        self._populate_table(select_row=new_idx)
        self._commit_if_auto()

    def _on_action_changed(
        self,
        icon_btn: IconPickerToolButton,
        btn_wf: PushButton,
        cb_act: ComboBox,
    ) -> None:
        action = str(cb_act.currentData() or "translate")
        icon_btn.set_default_icon(default_icon_for_action(action))
        btn_wf.setEnabled(action not in ({"reselect", "cancel"} | SNIP_MENU_CONTROL_IDS))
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
            if self.table.cellWidget(table_row, 8) is btn_wf:
                item_idx = self._item_index_for_table_row(table_row)
                if item_idx is not None:
                    self.edit_item_at(item_idx)
                break

    def edit_item_at(self, row: int) -> None:
        """Open the unified item/workflow/colors editor for item index *row*."""
        self._items = self.collect_items()
        if not (0 <= row < len(self._items)):
            return
        entry = {**self._items[row], "_is_primary": row == 0}
        dlg = HotkeyTaskDialog(self.controller, entry, for_menu_item=True, is_new=False, parent=self)
        if dlg.exec() == int(QDialog.DialogCode.Accepted):
            updated = dlg.result_menu_item()
            self._items[row] = updated
            new_idx = self._sort_items_by_row(track_item=updated)
            self._populate_table(select_row=new_idx)
            self._commit_if_auto()

    def collect_items(self) -> list[dict[str, Any]]:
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
            btn_colors = self.table.cellWidget(row, 7)
            btn_wf = self.table.cellWidget(row, 8)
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
            row_num = normalize_snip_menu_row(cb_row.currentData())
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
        self._items = save_snip_menu_items(self.s, self.collect_items())
        if hasattr(self, "_preview_bar"):
            self._preview_bar.update_preview(self._items)
        return self._items

    def _add_item(self) -> None:
        self._items = self.collect_items()
        dlg = SnipMenuItemAddDialog(self.controller, parent=self)
        if dlg.exec() != int(QDialog.DialogCode.Accepted):
            return
        new_item = dlg.result_item()
        new_item["id"] = f"custom_{len(self._items)}_{new_item.get('action', 'item')}"
        self._items.append(new_item)
        new_idx = self._sort_items_by_row(track_item=new_item)
        self._populate_table(select_row=new_idx)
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
        for table_row in range(self.table.rowCount()):
            if self.table.cellWidget(table_row, 9) is button:
                item_idx = self._item_index_for_table_row(table_row)
                if item_idx is None or not self._confirm_delete_row(item_idx):
                    return
                self._items.pop(item_idx)
                self._populate_table(select_row=min(item_idx, len(self._items) - 1))
                self._commit_if_auto()
                break

    def _remove_selected(self) -> None:
        item_idx = self._current_item_index()
        if item_idx is None:
            return
        if not self._confirm_delete_row(item_idx):
            return
        self._items.pop(item_idx)
        self._populate_table(select_row=min(item_idx, len(self._items) - 1))
        self._commit_if_auto()

    def _duplicate_selected(self) -> None:
        item_idx = self._current_item_index()
        if item_idx is None:
            return
        self._items = self.collect_items()
        if 0 <= item_idx < len(self._items):
            label = str(self._items[item_idx].get("label") or self._items[item_idx].get("action") or "this item")
            if not confirm_action(
                self,
                "Duplicate Quick Menu Item?",
                f"Create a copy of '{label}' in the Snip Quick Menu?",
                yes_text="Duplicate",
            ):
                return
            clone = copy.deepcopy(self._items[item_idx])
            clone["label"] = f"{clone['label']} (Copy)"
            self._items.insert(item_idx + 1, clone)
            self._populate_table(select_row=item_idx + 1)
            self._commit_if_auto()

    def move_row(self, from_row: int, to_row: int) -> bool:
        """Move item from item index *from_row* to *to_row* (updates row group if crossed)."""
        self._items = self.collect_items()
        if not (0 <= from_row < len(self._items)) or not (0 <= to_row < len(self._items)):
            return False
        if from_row == to_row:
            return False
        target_menu_row = normalize_snip_menu_row(self._items[to_row].get("row", 1))
        moved = self._items.pop(from_row)
        moved["row"] = target_menu_row
        self._items.insert(to_row, moved)
        new_idx = self._sort_items_by_row(track_item=moved)
        self._populate_table(select_row=new_idx)
        self._commit_if_auto()
        return True

    def move_item_to_menu_row(self, from_item_idx: int, target_menu_row: int) -> bool:
        """Assign item at *from_item_idx* to *target_menu_row* and move it into that group."""
        self._items = self.collect_items()
        if not (0 <= from_item_idx < len(self._items)):
            return False
        norm_target = normalize_snip_menu_row(target_menu_row)
        moved = self._items[from_item_idx]
        if normalize_snip_menu_row(moved.get("row", 1)) == norm_target:
            return False
        moved["row"] = norm_target
        new_idx = self._sort_items_by_row(track_item=moved)
        self._populate_table(select_row=new_idx)
        self._commit_if_auto()
        return True

    def _move_selected(self, delta: int) -> None:
        item_idx = self._current_item_index()
        if item_idx is None:
            return
        self.move_row(item_idx, item_idx + delta)

    def _open_custom_actions_manager(self) -> None:
        cur_item_idx = self._current_item_index()
        dlg = CustomActionsManagerDialog(self.controller, self)
        dlg.exec()
        self.reload_from_settings(select_row=max(0, cur_item_idx or 0))

    def _reset_defaults(self) -> None:
        if not confirm_reset_defaults(
            self,
            "Reset Quick Menu?",
            "Restore all Snip Quick Task Menu items, labels, icons, and workflow overrides to defaults?",
        ):
            return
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
