"""ShareX-style customizable hotkeys settings page and reusable bindings editor."""

from __future__ import annotations

from typing import Any

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CheckBox,
    ComboBox,
    LineEdit,
    PushButton,
    SpinBox,
    TableWidget,
    ToolButton,
)

from screen_translate.ui.hotkeys import (
    HOTKEY_ACTIONS,
    default_hotkey_bindings,
    format_pynput_hotkey,
    load_hotkey_bindings,
    platform_hotkey_status,
    save_hotkey_bindings,
)
from screen_translate.ui.widgets import InfoBannerCard, load_qta_icon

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


class ShortcutRecorderButton(PushButton):
    """Interactive button that records a keyboard shortcut on next key press."""

    recorded = pyqtSignal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setText("Record")
        self._recording = False
        self.setToolTip("Click and press a key combination (Esc cancels)")
        self.clicked.connect(self._toggle_recording)

    def _toggle_recording(self) -> None:
        self._recording = not self._recording
        if self._recording:
            self.setText("Press keys…")
            self.grabKeyboard()
            self.setFocus()
        else:
            self._stop_recording()

    def _stop_recording(self) -> None:
        if self._recording:
            self._recording = False
            self.releaseKeyboard()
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
        self._stop_recording()
        super().focusOutEvent(event)


class HotkeyBindingsEditor(QWidget):
    """Reusable ShareX-style shortcut table + platform status banner."""

    def __init__(self, controller: Any, parent: QWidget | None = None, *, compact: bool = False) -> None:
        super().__init__(parent)
        self.controller = controller
        self.s = controller.settings
        self._compact = compact
        self._loading = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        self.status_banner = InfoBannerCard(
            "Global Hotkeys",
            "",
            self,
            icon_name="mdi6.keyboard-outline",
        )
        layout.addWidget(self.status_banner)

        self.table = TableWidget(self)
        self.table.setObjectName("hotkey_bindings_table")
        self.table.setColumnCount(5)
        self.table.setHorizontalHeaderLabels(["On", "Action", "Shortcut", "Delay (ms)", ""])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionMode(TableWidget.SelectionMode.NoSelection)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setMinimumHeight(160 if compact else 220)
        layout.addWidget(self.table, 1)

        controls = QHBoxLayout()
        controls.setContentsMargins(0, 0, 0, 0)
        self.btn_add = PushButton("Add shortcut", self)
        self.btn_add.setObjectName("hotkey_add_button")
        self.btn_add.clicked.connect(self.add_binding)
        self.btn_reset = PushButton("Reset to defaults", self)
        self.btn_reset.setObjectName("hotkey_reset_button")
        self.btn_reset.clicked.connect(self.reset_defaults)
        self.lbl_validation = QLabel(self)
        self.lbl_validation.setWordWrap(True)
        controls.addWidget(self.btn_add)
        controls.addWidget(self.btn_reset)
        controls.addWidget(self.lbl_validation, 1)
        layout.addLayout(controls)

        self._refresh_banner()
        self.reload_from_settings()

        mgr = getattr(self.controller, "hotkey_manager", None)
        if mgr is not None and hasattr(mgr, "status_changed"):
            mgr.status_changed.connect(self._refresh_banner)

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

    def reload_from_settings(self) -> None:
        self._loading = True
        try:
            bindings = load_hotkey_bindings(self.s)
            self.table.setRowCount(0)
            for entry in bindings:
                self._append_row(entry)
        finally:
            self._loading = False

    def _append_row(self, entry: dict[str, Any]) -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)
        self.table.setRowHeight(row, 42)

        enabled_wrap = QWidget(self.table)
        enabled_layout = QHBoxLayout(enabled_wrap)
        enabled_layout.setContentsMargins(8, 0, 8, 0)
        chk = CheckBox(enabled_wrap)
        chk.setChecked(bool(entry.get("enabled", True)))
        chk.toggled.connect(lambda _v: self._commit())
        enabled_layout.addWidget(chk)
        self.table.setCellWidget(row, 0, enabled_wrap)

        action_combo = ComboBox(self.table)
        for action_id, label, _cli in HOTKEY_ACTIONS:
            action_combo.addItem(label, userData=action_id)
        idx = action_combo.findData(str(entry.get("action", "snip")))
        action_combo.setCurrentIndex(max(0, idx))
        action_combo.currentIndexChanged.connect(lambda _i: self._commit())
        self.table.setCellWidget(row, 1, action_combo)

        shortcut_wrap = QWidget(self.table)
        shortcut_layout = QHBoxLayout(shortcut_wrap)
        shortcut_layout.setContentsMargins(4, 2, 4, 2)
        shortcut_layout.setSpacing(4)
        edit = LineEdit(shortcut_wrap)
        edit.setText(str(entry.get("shortcut", "")))
        edit.setPlaceholderText("e.g. ctrl+alt+t")
        edit.editingFinished.connect(self._commit)
        recorder = ShortcutRecorderButton(shortcut_wrap)
        recorder.recorded.connect(lambda seq, e=edit: self._apply_recorded_shortcut(e, seq))
        shortcut_layout.addWidget(edit, 1)
        shortcut_layout.addWidget(recorder)
        self.table.setCellWidget(row, 2, shortcut_wrap)

        delay = SpinBox(self.table)
        delay.setRange(0, 5000)
        delay.setValue(int(entry.get("delay_ms", 0)))
        delay.valueChanged.connect(lambda _v: self._commit())
        self.table.setCellWidget(row, 3, delay)

        remove_btn = ToolButton(load_qta_icon("mdi6.delete-outline"), self.table)
        remove_btn.setToolTip("Remove shortcut")
        remove_btn.clicked.connect(lambda _checked=False, btn=remove_btn: self._remove_row_by_widget(btn))
        self.table.setCellWidget(row, 4, remove_btn)

    def _apply_recorded_shortcut(self, edit: LineEdit, shortcut: str) -> None:
        edit.setText(shortcut)
        self._commit()

    def _remove_row_by_widget(self, button: QWidget) -> None:
        for row in range(self.table.rowCount()):
            if self.table.cellWidget(row, 4) is button:
                self.table.removeRow(row)
                self._commit()
                break

    def collect_bindings(self) -> list[dict[str, Any]]:
        bindings: list[dict[str, Any]] = []
        for row in range(self.table.rowCount()):
            enabled_wrap = self.table.cellWidget(row, 0)
            action_combo = self.table.cellWidget(row, 1)
            shortcut_wrap = self.table.cellWidget(row, 2)
            delay = self.table.cellWidget(row, 3)
            if not (enabled_wrap and isinstance(action_combo, ComboBox) and shortcut_wrap and isinstance(delay, SpinBox)):
                continue
            chk = enabled_wrap.findChild(CheckBox)
            edit = shortcut_wrap.findChild(LineEdit)
            bindings.append(
                {
                    "enabled": chk.isChecked() if chk is not None else True,
                    "action": str(action_combo.currentData() or "snip"),
                    "shortcut": edit.text().strip().lower() if edit is not None else "",
                    "delay_ms": int(delay.value()),
                }
            )
        return bindings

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
        save_hotkey_bindings(self.s, bindings)
        mgr = getattr(self.controller, "hotkey_manager", None)
        if mgr is not None and hasattr(mgr, "reload"):
            mgr.reload()

    def add_binding(self) -> None:
        self._loading = True
        try:
            self._append_row({"action": "snip_translate", "shortcut": "", "delay_ms": 0, "enabled": True})
        finally:
            self._loading = False
        self._commit()

    def reset_defaults(self) -> None:
        defaults = default_hotkey_bindings()
        save_hotkey_bindings(self.s, defaults)
        self.reload_from_settings()
        mgr = getattr(self.controller, "hotkey_manager", None)
        if mgr is not None and hasattr(mgr, "reload"):
            mgr.reload()
        self.lbl_validation.setText("Shortcuts reset to defaults.")


def build_hotkeys_page(dialog: Any) -> QWidget:
    """Build the Hotkeys settings page."""
    w = QWidget()
    vl = QVBoxLayout(w)
    vl.setContentsMargins(0, 0, 0, 0)
    vl.setSpacing(12)
    editor = HotkeyBindingsEditor(dialog.controller, w)
    dialog._hotkey_editor = editor
    vl.addWidget(editor, 1)
    return w
