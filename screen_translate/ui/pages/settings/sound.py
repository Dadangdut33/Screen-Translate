"""Sound feedback settings page (global toggle, volume, and per-action sound mapping)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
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
    CardWidget,
    CheckBox,
    ComboBox,
    PushButton,
    Slider,
    StrongBodyLabel,
    TableWidget,
    ToolButton,
)

from screen_translate.config.settings import DEFAULTS
from screen_translate.core.sound import (
    BUILTIN_SOUND_MAP,
    BUILTIN_SOUNDS,
    SOUND_ACTIONS,
    default_sound_actions_map,
    load_sound_actions_config,
    play_sound_preview,
    save_sound_actions_config,
    sound_display_label,
)
from screen_translate.ui.widgets.icons import load_qta_icon

from .common import Debouncer, confirm_reset_defaults


class SoundSettingsWidget(QWidget):
    """Global and per-action sound feedback editor."""

    def __init__(self, dialog: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.dialog = dialog
        self.s = dialog.s
        self._loading = False
        self._action_rows: dict[str, tuple[CheckBox, ComboBox]] = {}
        self._volume_debouncer = Debouncer(self, 200, self._persist_volume)

        self._build_ui()
        self.reload_from_settings()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        title = QLabel("Sound Feedback", self)
        title.setStyleSheet("font-size: 20px; font-weight: 600;")
        layout.addWidget(title)

        hint = BodyLabel(
            "Configure gentle audio cues across capture, OCR, translation, clipboard, window toggles, and errors. "
            "Individual hotkey tasks, Quick Menu items, and Custom Tasks can also override these settings.",
            self,
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)

        global_card = CardWidget(self)
        card_vl = QVBoxLayout(global_card)
        card_vl.setContentsMargins(14, 12, 14, 12)
        card_vl.setSpacing(10)

        top_row = QHBoxLayout()
        top_row.setSpacing(10)
        self.chk_global_enabled = CheckBox("Enable sound feedback", global_card)
        self.chk_global_enabled.setObjectName("sound_global_enabled_chk")
        self.chk_global_enabled.toggled.connect(self._on_global_changed)
        top_row.addWidget(self.chk_global_enabled)
        top_row.addStretch(1)

        self.btn_reset = PushButton("Reset Defaults", global_card)
        self.btn_reset.setIcon(load_qta_icon("mdi6.refresh"))
        self.btn_reset.clicked.connect(self._reset_defaults)
        top_row.addWidget(self.btn_reset)
        card_vl.addLayout(top_row)

        vol_row = QHBoxLayout()
        vol_row.setSpacing(10)
        vol_row.addWidget(StrongBodyLabel("Volume:", global_card))
        self.slider_volume = Slider(Qt.Orientation.Horizontal, global_card)
        self.slider_volume.setObjectName("sound_volume_slider")
        self.slider_volume.setRange(0, 100)
        self.slider_volume.setMinimumWidth(180)
        self.slider_volume.valueChanged.connect(self._on_volume_changed)
        self.lbl_volume = BodyLabel("80%", global_card)
        self.lbl_volume.setMinimumWidth(42)
        self.btn_test_sample = PushButton("Preview Chime", global_card)
        self.btn_test_sample.setIcon(load_qta_icon("mdi6.volume-high"))
        self.btn_test_sample.clicked.connect(
            lambda _c=False: play_sound_preview("soft_chime", self.slider_volume.value())
        )
        vol_row.addWidget(self.slider_volume, 1)
        vol_row.addWidget(self.lbl_volume)
        vol_row.addWidget(self.btn_test_sample)
        card_vl.addLayout(vol_row)
        layout.addWidget(global_card)

        self.table = TableWidget(self)
        self.table.setObjectName("sound_actions_table")
        self.table.setBorderVisible(True)
        self.table.setBorderRadius(8)
        self.table.setColumnCount(4)
        self.table.setHorizontalHeaderLabels(["Play", "Action", "Sound", ""])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        header = self.table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setColumnWidth(2, 220)
        self.table.setMinimumHeight(340)
        self.table.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        layout.addWidget(self.table, 1)

        self._populate_rows()

    def _populate_rows(self) -> None:
        self._action_rows.clear()
        self.table.setRowCount(0)
        for action_id, label, desc, default_sound in SOUND_ACTIONS:
            row = self.table.rowCount()
            self.table.insertRow(row)
            self.table.setRowHeight(row, 44)

            chk_wrap = QWidget(self.table)
            chk_l = QHBoxLayout(chk_wrap)
            chk_l.setContentsMargins(10, 0, 10, 0)
            chk = CheckBox(chk_wrap)
            chk.setToolTip(f"Play sound for {label}")
            chk.toggled.connect(self._save_actions)
            chk_l.addWidget(chk)
            self.table.setCellWidget(row, 0, chk_wrap)

            item_lbl = QTableWidgetItem(label)
            item_lbl.setToolTip(desc)
            self.table.setItem(row, 1, item_lbl)

            cb = ComboBox(self.table)
            cb.setMaxVisibleItems(10)
            cb.setMinimumWidth(180)
            for sid, slabel, _rel in BUILTIN_SOUNDS:
                cb.addItem(slabel, userData=sid)
            cb.currentIndexChanged.connect(lambda _i, a=action_id: self._on_sound_combo_changed(a))
            self.table.setCellWidget(row, 2, cb)

            ops = QWidget(self.table)
            ops_l = QHBoxLayout(ops)
            ops_l.setContentsMargins(4, 2, 6, 2)
            ops_l.setSpacing(6)
            btn_browse = ToolButton(load_qta_icon("mdi6.folder-open-outline"), ops)
            btn_browse.setToolTip("Choose custom .wav file…")
            btn_browse.clicked.connect(
                lambda _c=False, a=action_id, d=default_sound: self._browse_custom_sound(a, d)
            )
            btn_play = ToolButton(load_qta_icon("mdi6.play-outline"), ops)
            btn_play.setToolTip(f"Preview sound for {label}")
            btn_play.clicked.connect(
                lambda _c=False, c=cb, d=default_sound: play_sound_preview(
                    str(c.currentData() or d),
                    self.slider_volume.value(),
                    fallback_sound_id=d,
                )
            )
            ops_l.addWidget(btn_browse)
            ops_l.addWidget(btn_play)
            self.table.setCellWidget(row, 3, ops)

            self._action_rows[action_id] = (chk, cb)

    @staticmethod
    def _select_combo_sound(combo: ComboBox, sound_spec: str, fallback: str) -> None:
        cleaned = str(sound_spec or fallback).strip() or fallback
        idx = combo.findData(cleaned)
        if idx < 0:
            combo.addItem(f"Custom: {sound_display_label(cleaned)}", userData=cleaned)
            idx = combo.count() - 1
        combo.setCurrentIndex(max(0, idx))

    def reload_from_settings(self) -> None:
        """Load global toggle, volume, and per-action sound config from settings."""
        self._loading = True
        try:
            self.chk_global_enabled.setChecked(
                bool(self.s.get("sound_feedback_enabled", True))
            )
            try:
                vol = max(0, min(100, int(self.s.get("sound_feedback_volume", 80))))
            except (TypeError, ValueError):
                vol = 80
            self.slider_volume.setValue(vol)
            self.lbl_volume.setText(f"{vol}%")

            cfg = load_sound_actions_config(self.s)
            for action_id, _label, _desc, default_sound in SOUND_ACTIONS:
                pair = self._action_rows.get(action_id)
                if pair is None:
                    continue
                chk, cb = pair
                entry = cfg.get(action_id, {"enabled": True, "sound": default_sound})
                chk.setChecked(bool(entry.get("enabled", True)))
                self._select_combo_sound(
                    cb, str(entry.get("sound", default_sound)), default_sound
                )
        finally:
            self._loading = False
        self._sync_table_enabled()

    def _sync_table_enabled(self) -> None:
        self.table.setEnabled(self.chk_global_enabled.isChecked())

    def _on_global_changed(self, checked: bool) -> None:
        self._sync_table_enabled()
        if not self._loading:
            self.s.set("sound_feedback_enabled", bool(checked))

    def _persist_volume(self) -> None:
        self.s.set("sound_feedback_volume", int(self.slider_volume.value()))

    def _on_volume_changed(self, value: int) -> None:
        self.lbl_volume.setText(f"{int(value)}%")
        if not self._loading:
            self._volume_debouncer.trigger()

    def _on_sound_combo_changed(self, _action_id: str) -> None:
        self._save_actions()

    def _browse_custom_sound(self, action_id: str, default_sound: str) -> None:
        pair = self._action_rows.get(action_id)
        if pair is None:
            return
        _chk, cb = pair
        cur = str(cb.currentData() or "")
        start_dir = str(Path(cur).parent) if cur and cur not in BUILTIN_SOUND_MAP else ""
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            "Choose Sound File (.wav)",
            start_dir,
            "WAV Audio (*.wav)",
        )
        if not chosen:
            return
        self._select_combo_sound(cb, chosen, default_sound)
        self._save_actions()

    def _save_actions(self, *_args: object) -> None:
        if self._loading:
            return
        payload: dict[str, dict[str, Any]] = {}
        for action_id, _label, _desc, default_sound in SOUND_ACTIONS:
            pair = self._action_rows.get(action_id)
            if pair is None:
                continue
            chk, cb = pair
            payload[action_id] = {
                "enabled": chk.isChecked(),
                "sound": str(cb.currentData() or default_sound).strip() or default_sound,
            }
        save_sound_actions_config(self.s, payload)

    def _reset_defaults(self) -> None:
        if not confirm_reset_defaults(
            self,
            "Reset Sound Settings?",
            "Restore global sound feedback settings and all per-action sound mappings to defaults?",
        ):
            return
        self.s.set("sound_feedback_enabled", bool(DEFAULTS["sound_feedback_enabled"]))
        self.s.set("sound_feedback_volume", int(DEFAULTS["sound_feedback_volume"]))
        save_sound_actions_config(self.s, default_sound_actions_map())
        self.reload_from_settings()


def build_sound_page(dialog: Any) -> QWidget:
    """Build the dedicated Sound Feedback settings page."""
    widget = SoundSettingsWidget(dialog)
    dialog._sound_settings_widget = widget
    return widget
