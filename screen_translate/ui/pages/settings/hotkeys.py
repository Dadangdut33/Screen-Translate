"""Customizable hotkeys settings page and reusable bindings editor."""

from __future__ import annotations

import copy
import os
from typing import Any

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CaptionLabel,
    CheckBox,
    ComboBox,
    IconWidget,
    LineEdit,
    PushButton,
    SpinBox,
    TableWidget,
    ToolButton,
)

from screen_translate.ui.hotkeys import (
    HOTKEY_ACTION_CLI,
    binding_action_summary,
    binding_display_title,
    binding_icon,
    default_hotkey_bindings,
    format_pynput_hotkey,
    has_custom_task_settings,
    load_hotkey_bindings,
    normalize_binding,
    normalize_ipc_name,
    platform_hotkey_status,
    populate_grouped_hotkey_action_combo,
    save_hotkey_bindings,
)
from screen_translate.ui.widgets import InfoBannerCard, load_qta_icon

from .common import confirm_action, confirm_reset_defaults
from .custom_task_dialog import CustomActionsManagerDialog
from .hotkey_task_dialog import HotkeyTaskDialog, SnipMenuEditorDialog

_QT_KEY_NAMES: dict[int, str] = {
    int(Qt.Key.Key_Space): "space",
    int(Qt.Key.Key_Tab): "tab",
    int(Qt.Key.Key_Return): "enter",
    int(Qt.Key.Key_Enter): "enter",
    int(Qt.Key.Key_Backspace): "backspace",
    int(Qt.Key.Key_Delete): "delete",
    int(Qt.Key.Key_Insert): "insert",
    int(Qt.Key.Key_Home): "home",
    int(Qt.Key.Key_End): "end",
    int(Qt.Key.Key_PageUp): "page_up",
    int(Qt.Key.Key_PageDown): "page_down",
    int(Qt.Key.Key_Left): "left",
    int(Qt.Key.Key_Right): "right",
    int(Qt.Key.Key_Up): "up",
    int(Qt.Key.Key_Down): "down",
    int(Qt.Key.Key_Print): "print_screen",
    int(Qt.Key.Key_Pause): "pause",
    **{int(getattr(Qt.Key, f"Key_F{i}")): f"f{i}" for i in range(1, 25)},
}

_MODIFIER_KEYS = {
    int(Qt.Key.Key_Control),
    int(Qt.Key.Key_Shift),
    int(Qt.Key.Key_Alt),
    int(Qt.Key.Key_Meta),
    int(Qt.Key.Key_AltGr),
}


def key_event_to_shortcut(event: QKeyEvent) -> str | None:
    """Convert a QKeyEvent into a portable shortcut string like ``ctrl+alt+t``."""
    key = int(event.key())
    if key in _MODIFIER_KEYS:
        return None

    mods: list[str] = []
    modifiers = event.modifiers()
    if modifiers & Qt.KeyboardModifier.ControlModifier:
        mods.append("ctrl")
    if modifiers & Qt.KeyboardModifier.AltModifier:
        mods.append("alt")
    if modifiers & Qt.KeyboardModifier.ShiftModifier:
        mods.append("shift")
    if modifiers & Qt.KeyboardModifier.MetaModifier:
        mods.append("super")

    key_name = _QT_KEY_NAMES.get(key)
    if key_name is None:
        if Qt.Key.Key_A <= key <= Qt.Key.Key_Z:
            key_name = chr(key).lower()
        elif Qt.Key.Key_0 <= key <= Qt.Key.Key_9:
            key_name = chr(key)
        else:
            text = event.text().strip().lower()
            if len(text) == 1 and text.isprintable():
                key_name = text
    if not key_name:
        return None
    return "+".join([*mods, key_name])


def pynput_key_to_name(key: object) -> tuple[str | None, bool]:
    """Map a pynput Key or KeyCode to ``(normalized_name, is_modifier)``."""
    name = getattr(key, "name", None)
    if isinstance(name, str):
        lowered = name.lower()
        if lowered in {"ctrl", "ctrl_l", "ctrl_r"}:
            return ("ctrl", True)
        if lowered in {"alt", "alt_l", "alt_r", "alt_gr"}:
            return ("alt", True)
        if lowered in {"shift", "shift_l", "shift_r"}:
            return ("shift", True)
        if lowered in {"cmd", "cmd_l", "cmd_r"}:
            return ("super", True)
        if lowered in {
            "esc",
            "space",
            "tab",
            "enter",
            "backspace",
            "delete",
            "insert",
            "home",
            "end",
            "page_up",
            "page_down",
            "left",
            "right",
            "up",
            "down",
            "print_screen",
            "pause",
            *(f"f{i}" for i in range(1, 25)),
        }:
            return (lowered, False)

    vk = getattr(key, "vk", None)
    if isinstance(vk, int):
        if 65 <= vk <= 90:
            return (chr(vk).lower(), False)
        if 48 <= vk <= 57:
            return (chr(vk), False)

    char = getattr(key, "char", None)
    if isinstance(char, str) and len(char) == 1 and char.isprintable() and not char.isspace():
        return (char.lower(), False)
    return (None, False)


class ShortcutRecorderButton(PushButton):
    """Interactive button that records keyboard shortcuts (including Win/Super) via pynput or Qt."""

    recorded = pyqtSignal(str)
    _pynput_captured = pyqtSignal(str)
    _pynput_cancelled = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setText("Record")
        self.setAutoDefault(False)
        self.setDefault(False)
        self._recording = False
        self._listener: Any = None
        self._pressed_mods: set[str] = set()
        self._timeout = QTimer(self)
        self._timeout.setSingleShot(True)
        self._timeout.setInterval(10000)
        self._timeout.timeout.connect(self._stop_recording)
        self._pynput_captured.connect(self._finish_pynput_capture)
        self._pynput_cancelled.connect(self._stop_recording)
        self.setToolTip(
            "Click and press a key combination including Ctrl, Alt, Shift, or Win/Super (Esc cancels)"
        )
        self.clicked.connect(self._toggle_recording)

    def _toggle_recording(self) -> None:
        if self._recording:
            self._stop_recording()
        else:
            self._start_recording()

    def _start_recording(self) -> None:
        self._recording = True
        self._pressed_mods.clear()
        self.setText("Press keys…")
        self.setFocus()
        self._timeout.start()

        if self._try_start_pynput_listener():
            return
        self.grabKeyboard()

    def _try_start_pynput_listener(self) -> bool:
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            return False
        if not platform_hotkey_status().get("supported"):
            return False
        try:
            from pynput import keyboard as pynput_keyboard

            def on_press(key: object) -> bool | None:
                if not self._recording:
                    return False
                key_name, is_mod = pynput_key_to_name(key)
                if key_name is None:
                    return None
                if is_mod:
                    self._pressed_mods.add(key_name)
                    return None
                if key_name == "esc" and not self._pressed_mods:
                    self._recording = False
                    self._pynput_cancelled.emit()
                    return False
                ordered = [m for m in ("ctrl", "alt", "shift", "super") if m in self._pressed_mods]
                self._recording = False
                self._pynput_captured.emit("+".join([*ordered, key_name]))
                return False

            def on_release(key: object) -> None:
                key_name, is_mod = pynput_key_to_name(key)
                if is_mod and key_name is not None:
                    self._pressed_mods.discard(key_name)

            listener = pynput_keyboard.Listener(on_press=on_press, on_release=on_release)
            listener.start()
            self._listener = listener
            return True
        except Exception:
            return False

    def _finish_pynput_capture(self, shortcut: str) -> None:
        if self._listener is None and not self._recording:
            return
        self._stop_recording()
        self.recorded.emit(shortcut)

    def _stop_recording(self) -> None:
        self._timeout.stop()
        if self._listener is not None:
            try:
                self._listener.stop()
            except Exception:
                pass
            self._listener = None
        if self._recording:
            self._recording = False
            try:
                self.releaseKeyboard()
            except Exception:
                pass
        self._pressed_mods.clear()
        self.setText("Record")

    def keyPressEvent(self, event: QKeyEvent | None) -> None:
        if event is None:
            return
        if not self._recording:
            super().keyPressEvent(event)
            return
        event.accept()
        if event.key() == Qt.Key.Key_Escape:
            self._stop_recording()
            return
        shortcut = key_event_to_shortcut(event)
        if shortcut is not None:
            self._stop_recording()
            self.recorded.emit(shortcut)

    def focusOutEvent(self, event: Any) -> None:
        # Only keep recording alive when focus leaves the app window (e.g. Win key opens Start Menu).
        # Clicking/tabbing to another field in the dialog (Description, IPC Name, etc.) must stop recording.
        reason = event.reason() if event is not None and hasattr(event, "reason") else None
        internal_focus = reason in (
            Qt.FocusReason.MouseFocusReason,
            Qt.FocusReason.TabFocusReason,
            Qt.FocusReason.BacktabFocusReason,
            Qt.FocusReason.ShortcutFocusReason,
        )
        if self._listener is None or internal_focus:
            self._stop_recording()
        super().focusOutEvent(event)

    def hideEvent(self, event: Any) -> None:
        self._stop_recording()
        super().hideEvent(event)


class HotkeyBindingsEditor(QWidget):
    """Hotkey task table, workflow editor launcher, and platform status banner."""

    def __init__(
        self, controller: Any, parent: QWidget | None = None, *, compact: bool = False
    ) -> None:
        super().__init__(parent)
        self.controller = controller
        self.s = controller.settings
        self._compact = compact
        self._loading = False
        self._bindings: list[dict[str, Any]] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        self.status_banner = InfoBannerCard(
            "Global Hotkeys",
            "",
            self,
            icon_name="mdi6.keyboard-outline",
        )
        if compact:
            self.status_banner.hide()
        layout.addWidget(self.status_banner)

        # Top action toolbar
        toolbar = QHBoxLayout()
        toolbar.setContentsMargins(0, 0, 0, 0)
        toolbar.setSpacing(6)

        self.btn_add = PushButton("Add", self)
        self.btn_add.setObjectName("hotkey_add_button")
        self.btn_add.setIcon(load_qta_icon("mdi6.plus"))
        self.btn_add.clicked.connect(self.add_binding)

        self.btn_remove = PushButton("Remove", self)
        self.btn_remove.setObjectName("hotkey_remove_button")
        self.btn_remove.setIcon(load_qta_icon("mdi6.delete-outline"))
        self.btn_remove.clicked.connect(self.remove_selected_binding)

        self.btn_edit_task = PushButton("Edit", self)
        self.btn_edit_task.setObjectName("hotkey_edit_task_button")
        self.btn_edit_task.setIcon(load_qta_icon("mdi6.cog-outline"))
        self.btn_edit_task.clicked.connect(self.edit_selected_task)

        self.btn_duplicate = PushButton("Duplicate", self)
        self.btn_duplicate.setObjectName("hotkey_duplicate_button")
        self.btn_duplicate.setIcon(load_qta_icon("mdi6.content-copy"))
        self.btn_duplicate.clicked.connect(self.duplicate_selected_binding)

        self.btn_move_up = ToolButton(load_qta_icon("mdi6.chevron-up"), self)
        self.btn_move_up.setToolTip("Move up")
        self.btn_move_up.clicked.connect(lambda: self.move_selected_binding(-1))

        self.btn_move_down = ToolButton(load_qta_icon("mdi6.chevron-down"), self)
        self.btn_move_down.setToolTip("Move down")
        self.btn_move_down.clicked.connect(lambda: self.move_selected_binding(1))

        self.btn_custom_actions = PushButton("Custom Tasks", self)
        self.btn_custom_actions.setObjectName("hotkey_custom_actions_button")
        self.btn_custom_actions.setIcon(load_qta_icon("mdi6.star-plus-outline"))
        self.btn_custom_actions.setToolTip(
            "Create or edit reusable custom tasks for Hotkeys and Quick Menu"
        )
        self.btn_custom_actions.clicked.connect(self.open_custom_actions_manager)

        self.btn_reset = PushButton("Reset", self)
        self.btn_reset.setObjectName("hotkey_reset_button")
        self.btn_reset.setIcon(load_qta_icon("mdi6.refresh"))
        self.btn_reset.clicked.connect(self.reset_defaults)

        for widget in (
            self.btn_add,
            self.btn_remove,
            self.btn_edit_task,
            self.btn_duplicate,
            self.btn_move_up,
            self.btn_move_down,
        ):
            toolbar.addWidget(widget)
        toolbar.addStretch(1)
        if not compact:
            toolbar.addWidget(self.btn_custom_actions)
        else:
            self.btn_custom_actions.hide()
        toolbar.addWidget(self.btn_reset)
        layout.addLayout(toolbar)

        self.table = TableWidget(self)
        self.table.setObjectName("hotkey_bindings_table")
        self.table.setBorderVisible(True)
        self.table.setBorderRadius(8)
        self.table.setColumnCount(7)
        self.table.setHorizontalHeaderLabels(
            ["On", "Task", "Action", "IPC Name", "Hotkey", "Delay (ms)", ""]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(TableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(TableWidget.SelectionMode.SingleSelection)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        header = self.table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(0, 48)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setColumnWidth(1, 210)
        self.table.setColumnWidth(2, 165)
        self.table.setColumnWidth(3, 145)
        self.table.setColumnWidth(4, 240)
        self.table.setMinimumHeight(260 if compact else 320)
        self.table.itemSelectionChanged.connect(self._sync_toolbar_buttons)
        self.table.cellDoubleClicked.connect(lambda row, _col: self.edit_task_at(row))
        layout.addWidget(self.table, 1)

        self.lbl_validation = CaptionLabel(self)
        self.lbl_validation.setWordWrap(True)
        self.lbl_validation.setText(
            "Tip: Supports Ctrl, Alt, Shift, and Win/Super (e.g. super+alt+t). Set an IPC Name to trigger any workflow via screen-translate --action <ipc-name>."
        )
        layout.addWidget(self.lbl_validation)

        self._refresh_banner()
        self.reload_from_settings()

        mgr = getattr(self.controller, "hotkey_manager", None)
        if mgr is not None and hasattr(mgr, "status_changed"):
            mgr.status_changed.connect(self._refresh_banner)
        preset_sig = getattr(self.controller, "capture_presets_changed", None)
        if preset_sig is not None:
            preset_sig.connect(self._on_presets_changed)
        self.destroyed.connect(self._disconnect_editor_signals)

    def _disconnect_editor_signals(self, *_args: object) -> None:
        mgr = getattr(self.controller, "hotkey_manager", None)
        if mgr is not None and hasattr(mgr, "status_changed"):
            try:
                mgr.status_changed.disconnect(self._refresh_banner)
            except (TypeError, RuntimeError):
                pass
        preset_sig = getattr(self.controller, "capture_presets_changed", None)
        if preset_sig is not None:
            try:
                preset_sig.disconnect(self._on_presets_changed)
            except (TypeError, RuntimeError):
                pass

    def _on_presets_changed(self) -> None:
        self.reload_from_settings(select_row=max(0, self.table.currentRow()))

    def _reset_table_scroll(self) -> None:
        """Reset horizontal scroll to the left edge and force cell widgets to realign."""
        hbar = self.table.horizontalScrollBar()
        if hbar is not None:
            hbar.setValue(0)
        self.table.updateGeometries()
        self.table.viewport().update()

    def showEvent(self, event: Any) -> None:  # type: ignore[override]
        super().showEvent(event)
        self._reset_table_scroll()
        QTimer.singleShot(0, self._reset_table_scroll)

    def _refresh_banner(self) -> None:
        status = platform_hotkey_status()
        title = f"Global Hotkeys ({status['platform']})"
        lines = [str(status["summary"]), str(status["guidance"])]
        mgr = getattr(self.controller, "hotkey_manager", None)
        if mgr is not None:
            if getattr(mgr, "last_error", ""):
                lines.append(f"Status: {mgr.last_error}")
            elif status["supported"]:
                lines.append(f"Active global shortcuts: {mgr.active_count}")
        self.status_banner.setTitle(title)
        self.status_banner.setContent("\n".join(lines))

    def reload_from_settings(self, *, select_row: int = 0) -> None:
        self._loading = True
        try:
            self._bindings = load_hotkey_bindings(self.s)
            self.table.setRowCount(0)
            for entry in self._bindings:
                self._append_row(entry)
            if self.table.rowCount() > 0:
                self.table.selectRow(max(0, min(self.table.rowCount() - 1, select_row)))
        finally:
            self._loading = False
        self._sync_toolbar_buttons()

    def _sync_toolbar_buttons(self) -> None:
        row = self.table.currentRow()
        has_sel = 0 <= row < len(self._bindings)
        self.btn_remove.setEnabled(has_sel)
        self.btn_edit_task.setEnabled(has_sel)
        self.btn_duplicate.setEnabled(has_sel)
        self.btn_move_up.setEnabled(has_sel and row > 0)
        self.btn_move_down.setEnabled(has_sel and row < len(self._bindings) - 1)

    def _append_row(self, entry: dict[str, Any]) -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)
        self.table.setRowHeight(row, 44)

        enabled_wrap = QWidget(self.table)
        enabled_layout = QHBoxLayout(enabled_wrap)
        enabled_layout.setContentsMargins(0, 0, 0, 0)
        enabled_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        chk = CheckBox(enabled_wrap)
        chk.setFixedSize(22, 22)
        chk.setChecked(bool(entry.get("enabled", True)))
        chk.toggled.connect(lambda _v: self._commit())
        enabled_layout.addWidget(chk)
        self.table.setCellWidget(row, 0, enabled_wrap)

        task_wrap = QWidget(self.table)
        task_layout = QHBoxLayout(task_wrap)
        task_layout.setContentsMargins(4, 2, 4, 2)
        task_layout.setSpacing(6)

        task_icon_lbl = IconWidget(load_qta_icon(binding_icon(entry)), task_wrap)
        task_icon_lbl.setFixedSize(18, 18)

        custom_desc = str(entry.get("description", "") or "").strip()
        if custom_desc or has_custom_task_settings(entry):
            title_lbl = QLabel(binding_display_title(entry), task_wrap)
            title_lbl.setToolTip(
                "Double-click or click Edit Task to customize workflow"
            )
            task_layout.addWidget(task_icon_lbl)
            task_layout.addWidget(title_lbl, 1)
            # Keep an invisible/internal action reference or allow changing via Edit Task
            task_wrap.setProperty("actionValue", str(entry.get("action", "snip")))
        else:
            action_combo = ComboBox(task_wrap)
            populate_grouped_hotkey_action_combo(
                action_combo, self.s, str(entry.get("action", "snip")), with_icons=False
            )
            action_combo.currentIndexChanged.connect(
                lambda _i, r=row: self._on_row_action_changed(r)
            )
            task_layout.addWidget(task_icon_lbl)
            task_layout.addWidget(action_combo, 1)

        btn_gear = ToolButton(load_qta_icon("mdi6.pencil-outline"), task_wrap)
        btn_gear.setToolTip("Edit task workflow, visibility flags, and icon…")
        btn_gear.setFixedSize(28, 28)
        btn_gear.clicked.connect(
            lambda _c=False, w=task_wrap: self._edit_task_by_widget(w)
        )
        task_layout.addWidget(btn_gear)
        self.table.setCellWidget(row, 1, task_wrap)

        action_id = str(entry.get("action", "snip"))
        action_item = QTableWidgetItem(binding_action_summary(entry, self.s))
        action_item.setFlags(action_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        action_item.setToolTip(f"Built-in CLI: screen-translate --action {HOTKEY_ACTION_CLI.get(action_id, action_id)}")
        self.table.setItem(row, 2, action_item)

        ipc_wrap = QWidget(self.table)
        ipc_layout = QHBoxLayout(ipc_wrap)
        ipc_layout.setContentsMargins(4, 2, 4, 2)
        ipc_layout.setSpacing(4)
        ipc_edit = LineEdit(ipc_wrap)
        ipc_edit.setText(str(entry.get("ipc_name", "")))
        default_cli = HOTKEY_ACTION_CLI.get(action_id, action_id)
        ipc_edit.setPlaceholderText(f"auto: {default_cli}")
        ipc_edit.setToolTip(
            "Optional custom IPC name (letters, numbers, -, _). Trigger with: screen-translate --action <ipc-name>"
        )
        ipc_edit.editingFinished.connect(self._commit)
        ipc_layout.addWidget(ipc_edit, 1)
        self.table.setCellWidget(row, 3, ipc_wrap)

        shortcut_wrap = QWidget(self.table)
        shortcut_layout = QHBoxLayout(shortcut_wrap)
        shortcut_layout.setContentsMargins(4, 2, 4, 2)
        shortcut_layout.setSpacing(4)
        edit = LineEdit(shortcut_wrap)
        edit.setText(str(entry.get("shortcut", "")))
        edit.setPlaceholderText("None (e.g. shift+alt+t)")
        edit.editingFinished.connect(self._commit)
        recorder = ShortcutRecorderButton(shortcut_wrap)
        recorder.recorded.connect(
            lambda seq, e=edit: self._apply_recorded_shortcut(e, seq)
        )
        clear_btn = ToolButton(load_qta_icon("mdi6.backspace-outline"), shortcut_wrap)
        clear_btn.setToolTip("Clear shortcut (None)")
        clear_btn.setFixedSize(28, 28)
        clear_btn.clicked.connect(
            lambda _c=False, e=edit: self._apply_recorded_shortcut(e, "")
        )
        shortcut_layout.addWidget(edit, 1)
        shortcut_layout.addWidget(recorder)
        shortcut_layout.addWidget(clear_btn)
        self.table.setCellWidget(row, 4, shortcut_wrap)

        delay = SpinBox(self.table)
        delay.setRange(0, 10000)
        delay.setValue(int(entry.get("delay_ms", 0)))
        delay.valueChanged.connect(lambda _v: self._commit())
        self.table.setCellWidget(row, 5, delay)

        remove_btn = ToolButton(load_qta_icon("mdi6.delete-outline"), self.table)
        remove_btn.setToolTip("Remove shortcut")
        remove_btn.clicked.connect(
            lambda _checked=False, btn=remove_btn: self._remove_row_by_widget(btn)
        )
        self.table.setCellWidget(row, 6, remove_btn)

    def _on_row_action_changed(self, row: int) -> None:
        self._commit()
        if 0 <= row < len(self._bindings):
            # Refresh row icon when action changes
            self.reload_from_settings(select_row=row)

    def _apply_recorded_shortcut(self, edit: LineEdit, shortcut: str) -> None:
        edit.setText(shortcut)
        self._commit()

    def _confirm_delete_row(self, row: int) -> bool:
        self._bindings = self.collect_bindings()
        entry = self._bindings[row] if 0 <= row < len(self._bindings) else {}
        title = binding_display_title(entry) if entry else "this shortcut"
        shortcut = str(entry.get("shortcut", "")).strip()
        detail = f" ({shortcut})" if shortcut else ""
        return confirm_action(
            self,
            "Remove Hotkey?",
            f"Are you sure you want to remove '{title}'{detail}?",
            yes_text="Remove",
        )

    def _remove_row_by_widget(self, button: QWidget) -> None:
        for row in range(self.table.rowCount()):
            if self.table.cellWidget(row, 6) is button:
                if not self._confirm_delete_row(row):
                    return
                if 0 <= row < len(self._bindings):
                    self._bindings.pop(row)
                save_hotkey_bindings(self.s, self._bindings)
                self.reload_from_settings(
                    select_row=min(row, max(0, len(self._bindings) - 1))
                )
                self._reload_manager()
                break

    def _edit_task_by_widget(self, task_wrap: QWidget) -> None:
        for row in range(self.table.rowCount()):
            if self.table.cellWidget(row, 1) is task_wrap:
                self.edit_task_at(row)
                break

    def collect_bindings(self) -> list[dict[str, Any]]:
        bindings: list[dict[str, Any]] = []
        for row in range(self.table.rowCount()):
            enabled_wrap = self.table.cellWidget(row, 0)
            task_wrap = self.table.cellWidget(row, 1)
            ipc_wrap = self.table.cellWidget(row, 3)
            shortcut_wrap = self.table.cellWidget(row, 4)
            delay = self.table.cellWidget(row, 5)
            if not (
                enabled_wrap
                and task_wrap
                and ipc_wrap
                and shortcut_wrap
                and isinstance(delay, SpinBox)
            ):
                continue
            chk = enabled_wrap.findChild(CheckBox)
            action_combo = task_wrap.findChild(ComboBox)
            ipc_edit = ipc_wrap.findChild(LineEdit)
            edit = shortcut_wrap.findChild(LineEdit)

            base: dict[str, Any] = (
                copy.deepcopy(self._bindings[row]) if row < len(self._bindings) else {}
            )
            if action_combo is not None:
                action = str(action_combo.currentData() or base.get("action", "snip"))
            else:
                action = str(
                    task_wrap.property("actionValue") or base.get("action", "snip")
                )

            base["enabled"] = chk.isChecked() if chk is not None else True
            base["action"] = action
            base["ipc_name"] = normalize_ipc_name(ipc_edit.text()) if ipc_edit is not None else ""
            base["shortcut"] = edit.text().strip().lower() if edit is not None else ""
            base["delay_ms"] = int(delay.value())
            norm = normalize_binding(base)
            if norm is not None:
                bindings.append(norm)
        return bindings

    def _reload_manager(self) -> None:
        mgr = getattr(self.controller, "hotkey_manager", None)
        if mgr is not None and hasattr(mgr, "reload"):
            mgr.reload()

    def _commit(self) -> None:
        if self._loading:
            return
        bindings = self.collect_bindings()
        errors: list[str] = []
        for b in bindings:
            if b["enabled"] and b["shortcut"]:
                try:
                    format_pynput_hotkey(b["shortcut"])
                except ValueError as exc:
                    errors.append(str(exc))
        self.lbl_validation.setText("; ".join(errors))
        self._bindings = save_hotkey_bindings(self.s, bindings)
        self._reload_manager()

    def add_binding(self) -> None:
        self._bindings = self.collect_bindings()
        template = {"action": "snip", "shortcut": "", "delay_ms": 0, "enabled": True}
        dlg = HotkeyTaskDialog(self.controller, template, is_new=True, parent=self)
        if dlg.exec() != int(QDialog.DialogCode.Accepted):
            return
        self._bindings.append(dlg.result_binding())
        save_hotkey_bindings(self.s, self._bindings)
        self.reload_from_settings(select_row=len(self._bindings) - 1)
        self._reload_manager()

    def remove_selected_binding(self) -> None:
        row = self.table.currentRow()
        if row < 0:
            return
        if not self._confirm_delete_row(row):
            return
        if 0 <= row < len(self._bindings):
            self._bindings.pop(row)
            save_hotkey_bindings(self.s, self._bindings)
            self.reload_from_settings(
                select_row=min(row, max(0, len(self._bindings) - 1))
            )
            self._reload_manager()

    def duplicate_selected_binding(self) -> None:
        row = self.table.currentRow()
        if row < 0:
            row = 0
        self.duplicate_binding(row)

    def duplicate_binding(self, row: int) -> None:
        """Clone an existing (or default) workflow right below *row* after confirmation."""
        self._bindings = self.collect_bindings()
        if not (0 <= row < len(self._bindings)):
            return
        desc = binding_display_title(self._bindings[row])
        if not confirm_action(
            self,
            "Duplicate Hotkey?",
            f"Create a copy of '{desc}' so you can customize it independently?",
            yes_text="Duplicate",
        ):
            return
        clone = copy.deepcopy(self._bindings[row])
        clone["shortcut"] = ""  # Avoid duplicate global hotkey collision until user assigns one
        clone.pop("ipc_name", None)
        clone["description"] = f"{desc} (Copy)"
        self._bindings.insert(row + 1, clone)
        save_hotkey_bindings(self.s, self._bindings)
        self.reload_from_settings(select_row=row + 1)
        self._reload_manager()

    def move_selected_binding(self, delta: int) -> None:
        row = self.table.currentRow()
        self._bindings = self.collect_bindings()
        target = row + delta
        if 0 <= row < len(self._bindings) and 0 <= target < len(self._bindings):
            self._bindings[row], self._bindings[target] = (
                self._bindings[target],
                self._bindings[row],
            )
            save_hotkey_bindings(self.s, self._bindings)
            self.reload_from_settings(select_row=target)
            self._reload_manager()

    def edit_selected_task(self) -> None:
        row = self.table.currentRow()
        if row < 0 and self.table.rowCount() > 0:
            row = 0
        self.edit_task_at(row)

    def edit_task_at(self, row: int) -> None:
        """Open Task Settings dialog for *row*."""
        self._bindings = self.collect_bindings()
        if not (0 <= row < len(self._bindings)):
            return
        dlg = HotkeyTaskDialog(self.controller, self._bindings[row], parent=self)
        if dlg.exec() == int(QDialog.DialogCode.Accepted):
            self._bindings[row] = dlg.result_binding()
            save_hotkey_bindings(self.s, self._bindings)
            self.reload_from_settings(select_row=row)
            self._reload_manager()

    def open_custom_actions_manager(self) -> None:
        dlg = CustomActionsManagerDialog(self.controller, self)
        dlg.exec()
        self.reload_from_settings(select_row=max(0, self.table.currentRow()))

    def open_quick_menu_editor(self) -> None:
        """Open the dedicated Quick Menu settings page, or fall back to modal dialog."""
        settings_page = getattr(self.controller, "settings_page", None)
        if settings_page is not None and hasattr(settings_page, "open_page") and self.isAncestorOf(self) and settings_page.isAncestorOf(self):
            settings_page.open_page("Quick Menu")
            return
        dlg = SnipMenuEditorDialog(self.controller, parent=self)
        dlg.exec()

    def reset_defaults(self) -> None:
        if not confirm_reset_defaults(
            self,
            "Reset Hotkeys?",
            "Restore all hotkey bindings and custom task workflows to their default values?",
        ):
            return
        defaults = default_hotkey_bindings()
        save_hotkey_bindings(self.s, defaults)
        self.reload_from_settings(select_row=0)
        self._reload_manager()
        self.lbl_validation.setText("Shortcuts reset to defaults.")


def build_hotkeys_page(dialog: Any) -> QWidget:
    """Build the Hotkeys settings page."""
    w = QWidget()
    vl = QVBoxLayout(w)
    vl.setContentsMargins(0, 0, 0, 0)
    vl.setSpacing(10)
    editor = HotkeyBindingsEditor(dialog.controller, w)
    dialog._hotkey_editor = editor
    vl.addWidget(editor, 1)
    chk_notify = CheckBox("Notify when OCR or language is not ready", w)
    chk_notify.setObjectName("notify_on_ocr_not_ready_checkbox")
    chk_notify.setToolTip(
        "Show a warning when a hotkey or capture cannot run because the OCR engine, "
        "language model, or OCR key override is missing."
    )
    chk_notify.setChecked(bool(dialog.s.get("notify_on_ocr_not_ready", True)))
    chk_notify.toggled.connect(lambda value: dialog.s.set("notify_on_ocr_not_ready", value))
    vl.addWidget(chk_notify)
    return w
