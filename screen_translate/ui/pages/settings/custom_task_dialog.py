"""Visual multi-step Custom Task Pipeline Builder and Manager dialogs."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QPoint
from PyQt6.QtGui import QAction
from PyQt6.QtWidgets import (
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    CheckBox,
    ComboBox,
    LineEdit,
    ListWidget,
    PrimaryPushButton,
    PushButton,
    RoundMenu,
    SpinBox,
    StrongBodyLabel,
    SubtitleLabel,
    ToolButton,
)

from screen_translate.core.custom_tasks import (
    CAPTURE_SOURCES,
    COPY_TEXT_MODES,
    CUSTOM_TASK_PRESETS,
    STEP_GROUPS,
    STEP_META,
    WINDOW_TARGETS,
    default_step,
    normalize_step,
    step_summary,
)
from screen_translate.core.ocr.catalog import OCR_ENGINES
from screen_translate.core.sound import (
    BUILTIN_SOUND_MAP,
    BUILTIN_SOUNDS,
    normalize_sound_override,
    play_sound_preview,
    sound_display_label,
)
from screen_translate.ui.hotkeys import (
    load_custom_actions,
    normalize_custom_action,
    save_custom_actions,
)
from screen_translate.ui.theme.style_sheet import StyleSheet
from screen_translate.ui.widgets import IconPickerButton, load_qta_icon

from .common import confirm_action


class CustomActionEditorDialog(QDialog):
    """2-pane visual Custom Task Pipeline Builder (steps list + live step inspector)."""

    def __init__(
        self,
        controller: Any,
        custom_action: dict[str, Any] | None = None,
        *,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.controller = controller
        self._initial = normalize_custom_action(custom_action or {})
        self._steps: list[dict[str, Any]] = [
            copy.deepcopy(s)
            for s in (normalize_step(item) for item in (self._initial.get("steps") or []))
            if s is not None
        ]
        self._building_inspector = False

        self.setWindowTitle("Edit Custom Task" if custom_action else "New Custom Task")
        self.resize(840, 580)
        self.setMinimumSize(700, 480)
        StyleSheet.AUXILIARY_WINDOW.apply(self)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        # Header row: title + Load Preset dropdown
        hdr = QHBoxLayout()
        hdr.addWidget(SubtitleLabel(self.windowTitle(), self), 1)
        self.btn_presets = PushButton("Load Starter Preset", self)
        self.btn_presets.setIcon(load_qta_icon("mdi6.auto-fix"))
        self.btn_presets.clicked.connect(self._open_presets_menu)
        hdr.addWidget(self.btn_presets)
        root.addLayout(hdr)

        # Task metadata row
        meta_row = QHBoxLayout()
        meta_row.setSpacing(8)
        self._btn_icon = IconPickerButton(
            str(self._initial.get("icon", "") or "mdi6.star-outline"),
            default_icon="mdi6.star-outline",
            parent=self,
        )
        self._ed_name = LineEdit(self)
        self._ed_name.setPlaceholderText("Custom task name (e.g. Silent Grab Translation)")
        self._ed_name.setText(str(self._initial.get("name", "")) if custom_action is not None else "")
        self._ed_desc = LineEdit(self)
        self._ed_desc.setPlaceholderText("Optional description…")
        self._ed_desc.setText(str(self._initial.get("description", "")))
        meta_row.addWidget(self._btn_icon)
        meta_row.addWidget(self._ed_name, 2)
        meta_row.addWidget(self._ed_desc, 2)
        root.addLayout(meta_row)

        # Sound feedback override row
        sound_ov = normalize_sound_override(self._initial.get("sound_override"))
        sound_row = QHBoxLayout()
        sound_row.setSpacing(8)
        sound_row.addWidget(BodyLabel("Sound feedback:", self))
        self._cb_sound_mode = ComboBox(self)
        self._cb_sound_mode.addItem("Use global default", userData="default")
        self._cb_sound_mode.addItem("Force play on complete", userData="yes")
        self._cb_sound_mode.addItem("Mute for this task", userData="no")
        init_mode = (
            sound_ov["sound_enabled"] if sound_ov["override_sound"] else "default"
        )
        self._cb_sound_mode.setCurrentIndex(
            max(0, self._cb_sound_mode.findData(init_mode))
        )
        self._cb_sound_mode.currentIndexChanged.connect(self._sync_sound_override_row)

        self._cb_sound_file = ComboBox(self)
        self._cb_sound_file.setMaxVisibleItems(10)
        self._cb_sound_file.addItem("Default (Custom Task)", userData="")
        for sid, slabel, _rel in BUILTIN_SOUNDS:
            self._cb_sound_file.addItem(slabel, userData=sid)
        cur_snd = str(sound_ov.get("sound_file", "") or "").strip()
        s_idx = self._cb_sound_file.findData(cur_snd)
        if s_idx < 0 and cur_snd:
            self._cb_sound_file.addItem(
                f"Custom: {sound_display_label(cur_snd)}", userData=cur_snd
            )
            s_idx = self._cb_sound_file.count() - 1
        self._cb_sound_file.setCurrentIndex(max(0, s_idx))

        self._btn_sound_browse = PushButton("Browse…", self)
        self._btn_sound_browse.clicked.connect(self._browse_task_sound)
        self._btn_sound_test = ToolButton(load_qta_icon("mdi6.play-outline"), self)
        self._btn_sound_test.setToolTip("Preview sound")
        self._btn_sound_test.clicked.connect(
            lambda _c=False: play_sound_preview(
                str(self._cb_sound_file.currentData() or "crystal_ping"),
                int(self.controller.settings.get("sound_feedback_volume", 80)),
                fallback_sound_id="crystal_ping",
            )
        )
        sound_row.addWidget(self._cb_sound_mode)
        sound_row.addWidget(self._cb_sound_file, 1)
        sound_row.addWidget(self._btn_sound_browse)
        sound_row.addWidget(self._btn_sound_test)
        root.addLayout(sound_row)
        self._sync_sound_override_row()

        # 2-pane pipeline builder
        body = QHBoxLayout()
        body.setSpacing(12)

        # Left pane: ordered steps list
        left = QWidget(self)
        left_vl = QVBoxLayout(left)
        left_vl.setContentsMargins(0, 0, 0, 0)
        left_vl.setSpacing(8)

        step_bar = QHBoxLayout()
        step_bar.setContentsMargins(0, 0, 0, 0)
        step_bar.setSpacing(6)
        self.btn_add_step = PrimaryPushButton("Add Step", left)
        self.btn_add_step.setObjectName("custom_task_add_step_btn")
        self.btn_add_step.clicked.connect(self._open_add_step_menu)

        self.btn_dup_step = ToolButton(load_qta_icon("mdi6.content-copy"), left)
        self.btn_dup_step.setToolTip("Duplicate selected step")
        self.btn_dup_step.clicked.connect(self._duplicate_selected_step)

        self.btn_up_step = ToolButton(load_qta_icon("mdi6.chevron-up"), left)
        self.btn_up_step.setToolTip("Move step up")
        self.btn_up_step.clicked.connect(lambda: self._move_selected_step(-1))

        self.btn_down_step = ToolButton(load_qta_icon("mdi6.chevron-down"), left)
        self.btn_down_step.setToolTip("Move step down")
        self.btn_down_step.clicked.connect(lambda: self._move_selected_step(1))

        self.btn_del_step = ToolButton(load_qta_icon("mdi6.delete-outline"), left)
        self.btn_del_step.setToolTip("Remove selected step")
        self.btn_del_step.clicked.connect(self._remove_selected_step)

        step_bar.addWidget(self.btn_add_step)
        step_bar.addWidget(self.btn_dup_step)
        step_bar.addWidget(self.btn_up_step)
        step_bar.addWidget(self.btn_down_step)
        step_bar.addWidget(self.btn_del_step)
        step_bar.addStretch(1)
        left_vl.addLayout(step_bar)

        self.step_list = ListWidget(left)
        self.step_list.setObjectName("custom_task_step_list")
        self.step_list.currentRowChanged.connect(self._rebuild_inspector)
        left_vl.addWidget(self.step_list, 1)
        body.addWidget(left, 5)

        # Right pane: step inspector card
        self._inspector_card = CardWidget(self)
        self._inspector_vl = QVBoxLayout(self._inspector_card)
        self._inspector_vl.setContentsMargins(16, 14, 16, 14)
        self._inspector_vl.setSpacing(10)
        body.addWidget(self._inspector_card, 5)

        root.addLayout(body, 1)

        # Footer
        footer = QHBoxLayout()
        self.btn_test_run = PushButton("Test Run", self)
        self.btn_test_run.setIcon(load_qta_icon("mdi6.play-outline"))
        self.btn_test_run.setToolTip("Execute this custom task pipeline right now")
        self.btn_test_run.clicked.connect(self._test_run)
        footer.addWidget(self.btn_test_run)
        footer.addStretch(1)
        btn_cancel = PushButton("Cancel", self)
        btn_cancel.clicked.connect(self.reject)
        btn_save = PrimaryPushButton("Save Task", self)
        btn_save.clicked.connect(self.accept)
        footer.addWidget(btn_cancel)
        footer.addWidget(btn_save)
        root.addLayout(footer)

        self._refresh_step_list(select_row=0)

    # ------------------------------------------------------------------
    # Step list operations
    # ------------------------------------------------------------------

    def _open_presets_menu(self) -> None:
        menu = RoundMenu(parent=self)
        for preset in CUSTOM_TASK_PRESETS:
            act = QAction(load_qta_icon(preset["icon"]), preset["name"], menu)
            act.triggered.connect(lambda _c=False, p=preset: self._apply_preset(p))
            menu.addAction(act)
        menu.exec(self.btn_presets.mapToGlobal(QPoint(0, self.btn_presets.height())))

    def _apply_preset(self, preset: dict[str, Any]) -> None:
        cur_name = self._ed_name.text().strip()
        if not cur_name or cur_name.startswith(("Custom Task", "Custom Action")):
            self._ed_name.setText(str(preset["name"]))
        self._ed_desc.setText(str(preset.get("description", "")))
        self._btn_icon.set_icon_name(str(preset.get("icon", "mdi6.star-outline")))
        self._steps = [copy.deepcopy(s) for s in preset["steps"]]
        self._refresh_step_list(select_row=0)

    def _open_add_step_menu(self) -> None:
        menu = RoundMenu(parent=self)
        for g_idx, (group_name, items) in enumerate(STEP_GROUPS):
            if g_idx > 0:
                menu.addSeparator()
            hdr_act = QAction(f"— {group_name} —", menu)
            hdr_act.setEnabled(False)
            menu.addAction(hdr_act)
            for step_type, label, icon_name in items:
                act = QAction(load_qta_icon(icon_name), label, menu)
                act.triggered.connect(lambda _c=False, st=step_type: self.add_step(st))
                menu.addAction(act)
        menu.exec(self.btn_add_step.mapToGlobal(QPoint(0, self.btn_add_step.height())))

    def add_step(self, step_type: str) -> None:
        """Append a new step of *step_type* right after the selected row."""
        cur = self.step_list.currentRow()
        insert_at = cur + 1 if 0 <= cur < len(self._steps) else len(self._steps)
        self._steps.insert(insert_at, default_step(step_type))
        self._refresh_step_list(select_row=insert_at)

    def _duplicate_selected_step(self) -> None:
        row = self.step_list.currentRow()
        if not (0 <= row < len(self._steps)):
            return
        self._steps.insert(row + 1, copy.deepcopy(self._steps[row]))
        self._refresh_step_list(select_row=row + 1)

    def _move_selected_step(self, delta: int) -> None:
        row = self.step_list.currentRow()
        target = row + delta
        if not (0 <= row < len(self._steps)) or not (0 <= target < len(self._steps)):
            return
        self._steps[row], self._steps[target] = self._steps[target], self._steps[row]
        self._refresh_step_list(select_row=target)

    def _remove_selected_step(self) -> None:
        row = self.step_list.currentRow()
        if not (0 <= row < len(self._steps)):
            return
        self._steps.pop(row)
        self._refresh_step_list(select_row=min(row, len(self._steps) - 1))

    def _refresh_step_list(self, *, select_row: int = 0) -> None:
        self.step_list.blockSignals(True)
        self.step_list.clear()
        for idx, step in enumerate(self._steps):
            _lbl, icon_name = STEP_META.get(step["type"], (step["type"], "mdi6.cog-outline"))
            item = QListWidgetItem(load_qta_icon(icon_name), f"{idx + 1}. {step_summary(step)}")
            self.step_list.addItem(item)
        if 0 <= select_row < len(self._steps):
            self.step_list.setCurrentRow(select_row)
        self.step_list.blockSignals(False)
        self._sync_step_buttons()
        self._rebuild_inspector(self.step_list.currentRow())

    def _sync_step_buttons(self) -> None:
        row = self.step_list.currentRow()
        has_sel = 0 <= row < len(self._steps)
        self.btn_dup_step.setEnabled(has_sel)
        self.btn_del_step.setEnabled(has_sel)
        self.btn_up_step.setEnabled(has_sel and row > 0)
        self.btn_down_step.setEnabled(has_sel and row < len(self._steps) - 1)

    def _update_current_item_text(self, row: int) -> None:
        if 0 <= row < len(self._steps):
            item = self.step_list.item(row)
            if item is not None:
                item.setText(f"{row + 1}. {step_summary(self._steps[row])}")

    # ------------------------------------------------------------------
    # Dynamic Step Inspector
    # ------------------------------------------------------------------

    def _clear_inspector(self) -> None:
        while self._inspector_vl.count():
            item = self._inspector_vl.takeAt(0)
            if item is None:
                continue
            w = item.widget()
            if w is not None:
                w.deleteLater()
            lay = item.layout()
            if lay is not None:
                while lay.count():
                    child = lay.takeAt(0)
                    if child is not None and child.widget() is not None:
                        child.widget().deleteLater()

    def _rebuild_inspector(self, row: int) -> None:
        self._sync_step_buttons()
        self._clear_inspector()
        if not (0 <= row < len(self._steps)):
            self._inspector_vl.addWidget(StrongBodyLabel("No step selected", self._inspector_card))
            self._inspector_vl.addWidget(
                CaptionLabel("Click Add Step on the left to build your custom task pipeline.", self._inspector_card)
            )
            self._inspector_vl.addStretch(1)
            return

        step = self._steps[row]
        st = step["type"]
        label, _icon = STEP_META.get(st, (st, ""))
        self._inspector_vl.addWidget(StrongBodyLabel(f"Step {row + 1}: {label}", self._inspector_card))

        form = QFormLayout()
        form.setSpacing(10)

        def _set(key: str, val: Any) -> None:
            step[key] = val
            self._update_current_item_text(row)

        if st in {"hide_window", "show_window", "toggle_window"}:
            cb = ComboBox(self._inspector_card)
            for tid, tlabel in WINDOW_TARGETS:
                cb.addItem(tlabel, userData=tid)
            cb.setCurrentIndex(max(0, cb.findData(step.get("target", "main"))))
            cb.currentIndexChanged.connect(lambda _i: _set("target", str(cb.currentData() or "main")))
            form.addRow("Target window:", cb)
            self._inspector_vl.addLayout(form)

        elif st == "change_capture_preset":
            from screen_translate.config.capture_presets import load_capture_presets

            cb = ComboBox(self._inspector_card)
            cb.addItem("Cycle Next Preset", userData="__cycle__")
            for preset in load_capture_presets(self.controller.settings):
                cb.addItem(preset.name, userData=preset.id)
            cur_pid = str(step.get("preset_id", "__cycle__") or "__cycle__")
            idx = cb.findData(cur_pid)
            if idx < 0 and cur_pid != "__cycle__":
                missing_name = str(step.get("preset_name", "") or cur_pid)
                cb.addItem(f"{missing_name} (Missing)", userData=cur_pid)
                idx = cb.count() - 1
            cb.setCurrentIndex(max(0, idx))

            def _on_preset_step_changed(_i: int) -> None:
                pid = str(cb.currentData() or "__cycle__")
                step["preset_id"] = pid
                _set("preset_name", cb.currentText())

            cb.currentIndexChanged.connect(_on_preset_step_changed)
            form.addRow("Capture preset:", cb)
            self._inspector_vl.addLayout(form)
            self._inspector_vl.addWidget(
                CaptionLabel(
                    "Applies the chosen Capture Preset (region, languages, OCR, and mode) before the next step.",
                    self._inspector_card,
                )
            )

        elif st == "delay":
            sp = SpinBox(self._inspector_card)
            sp.setRange(0, 30000)
            sp.setSingleStep(100)
            sp.setSuffix(" ms")
            sp.setValue(int(step.get("ms", 300)))
            sp.valueChanged.connect(lambda v: _set("ms", int(v)))
            form.addRow("Wait duration:", sp)
            self._inspector_vl.addLayout(form)
            self._inspector_vl.addWidget(
                CaptionLabel("Runs asynchronously without freezing the app.", self._inspector_card)
            )

        elif st == "capture":
            cb = ComboBox(self._inspector_card)
            for sid, slabel in CAPTURE_SOURCES:
                cb.addItem(slabel, userData=sid)
            cb.setCurrentIndex(max(0, cb.findData(step.get("source", "capture_window"))))
            cb.currentIndexChanged.connect(lambda _i: _set("source", str(cb.currentData() or "capture_window")))
            form.addRow("Capture source:", cb)
            self._inspector_vl.addLayout(form)
            self._inspector_vl.addWidget(
                CaptionLabel(
                    "When launched from Quick Menu, 'Use Snipped Image' automatically uses the snipped region.",
                    self._inspector_card,
                )
            )

        elif st == "save_image":
            folder_row = QHBoxLayout()
            folder_row.setContentsMargins(0, 0, 0, 0)
            folder_row.setSpacing(6)
            ed = LineEdit(self._inspector_card)
            ed.setPlaceholderText("Leave empty for default capture folder")
            ed.setText(str(step.get("folder", "")))
            ed.textChanged.connect(lambda v: _set("folder", v.strip()))
            btn_browse = PushButton("Browse…", self._inspector_card)

            def _browse() -> None:
                chosen = QFileDialog.getExistingDirectory(self, "Choose Save Folder", ed.text())
                if chosen:
                    ed.setText(chosen)

            btn_browse.clicked.connect(_browse)
            folder_row.addWidget(ed, 1)
            folder_row.addWidget(btn_browse)
            form.addRow("Destination folder:", folder_row)
            self._inspector_vl.addLayout(form)

        elif st == "ocr":
            cb_eng = ComboBox(self._inspector_card)
            cb_eng.addItem("Use active OCR engine", userData="")
            avail_fn = getattr(self.controller, "available_ocr_backend_names", None)
            ocr_list = list(avail_fn()) if callable(avail_fn) else list(OCR_ENGINES)
            for eng in ocr_list:
                cb_eng.addItem(eng, userData=eng)
            cb_eng.setCurrentIndex(max(0, cb_eng.findData(step.get("engine", ""))))
            cb_eng.currentIndexChanged.connect(lambda _i: _set("engine", str(cb_eng.currentData() or "")))

            ed_lang = LineEdit(self._inspector_card)
            ed_lang.setPlaceholderText("Leave empty for current source language (e.g. ja, en)")
            ed_lang.setText(str(step.get("source_lang", "")))
            ed_lang.textChanged.connect(lambda v: _set("source_lang", v.strip()))

            chk_lens = CheckBox("Extract bounding boxes (required for Show Lens Overlay)", self._inspector_card)
            chk_lens.setChecked(bool(step.get("lens", False)))
            chk_lens.toggled.connect(lambda v: _set("lens", bool(v)))

            form.addRow("OCR engine:", cb_eng)
            form.addRow("Source language:", ed_lang)
            form.addRow("Mode:", chk_lens)
            self._inspector_vl.addLayout(form)

        elif st == "translate":
            cb_eng = ComboBox(self._inspector_card)
            cb_eng.addItem("Use active translation provider", userData="")
            for name in self.controller.available_backend_names():
                cb_eng.addItem(name, userData=name)
            cb_eng.setCurrentIndex(max(0, cb_eng.findData(step.get("engine", ""))))
            cb_eng.currentIndexChanged.connect(lambda _i: _set("engine", str(cb_eng.currentData() or "")))

            ed_src = LineEdit(self._inspector_card)
            ed_src.setPlaceholderText("Leave empty for current / OCR language")
            ed_src.setText(str(step.get("source_lang", "")))
            ed_src.textChanged.connect(lambda v: _set("source_lang", v.strip()))

            ed_tgt = LineEdit(self._inspector_card)
            ed_tgt.setPlaceholderText("Leave empty for current target language (e.g. en, id)")
            ed_tgt.setText(str(step.get("target_lang", "")))
            ed_tgt.textChanged.connect(lambda v: _set("target_lang", v.strip()))

            form.addRow("Provider:", cb_eng)
            form.addRow("Source lang:", ed_src)
            form.addRow("Target lang:", ed_tgt)
            self._inspector_vl.addLayout(form)

        elif st == "copy_text":
            cb = ComboBox(self._inspector_card)
            for mid, mlabel in COPY_TEXT_MODES:
                cb.addItem(mlabel, userData=mid)
            cb.setCurrentIndex(max(0, cb.findData(step.get("which", "translated"))))
            cb.currentIndexChanged.connect(lambda _i: _set("which", str(cb.currentData() or "translated")))
            form.addRow("Copy:", cb)
            self._inspector_vl.addLayout(form)

        elif st == "update_windows":
            for key, text in (
                ("update_main", "Update Main Window query & result boxes"),
                ("update_query", "Update floating Query Window"),
                ("update_result", "Update floating Result Window"),
            ):
                chk = CheckBox(text, self._inspector_card)
                chk.setChecked(bool(step.get(key, True)))
                chk.toggled.connect(lambda v, k=key: _set(k, bool(v)))
                self._inspector_vl.addWidget(chk)

        elif st == "notify":
            ed_title = LineEdit(self._inspector_card)
            ed_title.setText(str(step.get("title", "Task Complete")))
            ed_title.textChanged.connect(lambda v: _set("title", v))
            ed_msg = LineEdit(self._inspector_card)
            ed_msg.setPlaceholderText("Supports {ocr}, {translated}, {image}")
            ed_msg.setText(str(step.get("message", "")))
            ed_msg.textChanged.connect(lambda v: _set("message", v))
            form.addRow("Title:", ed_title)
            form.addRow("Message:", ed_msg)
            self._inspector_vl.addLayout(form)

        elif st == "play_sound":
            s_row = QHBoxLayout()
            s_row.setContentsMargins(0, 0, 0, 0)
            s_row.setSpacing(6)
            cb_step_sound = ComboBox(self._inspector_card)
            cb_step_sound.setMaxVisibleItems(10)
            cb_step_sound.addItem("Default (Custom Task sound)", userData="")
            for sid, slabel, _rel in BUILTIN_SOUNDS:
                cb_step_sound.addItem(slabel, userData=sid)
            cur_s = str(step.get("sound", "") or "").strip()
            s_idx = cb_step_sound.findData(cur_s)
            if s_idx < 0 and cur_s:
                cb_step_sound.addItem(
                    f"Custom: {sound_display_label(cur_s)}", userData=cur_s
                )
                s_idx = cb_step_sound.count() - 1
            cb_step_sound.setCurrentIndex(max(0, s_idx))
            cb_step_sound.currentIndexChanged.connect(
                lambda _i: _set("sound", str(cb_step_sound.currentData() or "").strip())
            )
            btn_s_browse = PushButton("Browse…", self._inspector_card)

            def _browse_step_sound() -> None:
                cur = str(cb_step_sound.currentData() or "").strip()
                start_dir = str(Path(cur).parent) if cur and cur not in BUILTIN_SOUND_MAP else ""
                chosen, _ = QFileDialog.getOpenFileName(
                    self, "Choose Sound File (.wav)", start_dir, "WAV Audio (*.wav)"
                )
                if chosen:
                    idx = cb_step_sound.findData(chosen)
                    if idx < 0:
                        cb_step_sound.addItem(
                            f"Custom: {sound_display_label(chosen)}", userData=chosen
                        )
                        idx = cb_step_sound.count() - 1
                    cb_step_sound.setCurrentIndex(max(0, idx))

            btn_s_test = ToolButton(load_qta_icon("mdi6.play-outline"), self._inspector_card)
            btn_s_test.clicked.connect(
                lambda _c=False: play_sound_preview(
                    str(cb_step_sound.currentData() or "crystal_ping"),
                    int(self.controller.settings.get("sound_feedback_volume", 80)),
                    fallback_sound_id="crystal_ping",
                )
            )
            btn_s_browse.clicked.connect(_browse_step_sound)
            s_row.addWidget(cb_step_sound, 1)
            s_row.addWidget(btn_s_browse)
            s_row.addWidget(btn_s_test)
            form.addRow("Sound effect:", s_row)
            self._inspector_vl.addLayout(form)

        elif st == "run_command":
            ed_cmd = LineEdit(self._inspector_card)
            ed_cmd.setPlaceholderText('e.g. notify-send "Translated" "{translated}"')
            ed_cmd.setText(str(step.get("command", "")))
            ed_cmd.textChanged.connect(lambda v: _set("command", v.strip()))
            form.addRow("Command:", ed_cmd)
            self._inspector_vl.addLayout(form)
            self._inspector_vl.addWidget(
                CaptionLabel(
                    "Runs off the UI thread. Placeholders: {ocr}, {translated}, {image}.",
                    self._inspector_card,
                )
            )

        else:
            desc_map = {
                "copy_image": "Copies the captured screenshot from earlier in this pipeline to your clipboard.",
                "show_lens": "Renders the translated Lens overlay directly inside Capture Window (if captured from Capture Window) or in an anchored Lens overlay window.",
                "save_history": "Saves the captured OCR text, translated text, and saved image path into translation history.",
            }
            lbl = BodyLabel(desc_map.get(st, "Executes this step in sequence."), self._inspector_card)
            lbl.setWordWrap(True)
            self._inspector_vl.addWidget(lbl)

        self._inspector_vl.addStretch(1)

    def _sync_sound_override_row(self) -> None:
        mode = str(self._cb_sound_mode.currentData() or "default")
        enable_picker = mode != "no"
        self._cb_sound_file.setEnabled(enable_picker)
        self._btn_sound_browse.setEnabled(enable_picker)
        self._btn_sound_test.setEnabled(enable_picker)

    def _browse_task_sound(self) -> None:
        cur = str(self._cb_sound_file.currentData() or "").strip()
        start_dir = str(Path(cur).parent) if cur and cur not in BUILTIN_SOUND_MAP else ""
        chosen, _ = QFileDialog.getOpenFileName(
            self, "Choose Sound File (.wav)", start_dir, "WAV Audio (*.wav)"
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

    def _test_run(self) -> None:
        if hasattr(self.controller, "run_custom_task"):
            self.controller.run_custom_task(self.result_action())

    def result_action(self) -> dict[str, Any]:
        sound_mode = str(self._cb_sound_mode.currentData() or "default")
        sound_file = str(self._cb_sound_file.currentData() or "").strip()
        override_on = sound_mode != "default" or bool(sound_file)
        return normalize_custom_action(
            {
                "id": self._initial["id"],
                "name": self._ed_name.text().strip() or self._initial["name"],
                "description": self._ed_desc.text().strip(),
                "icon": self._btn_icon.icon_name() or "mdi6.star-outline",
                "steps": copy.deepcopy(self._steps),
                "sound_override": {
                    "override_sound": override_on,
                    "sound_enabled": sound_mode,
                    "sound_file": sound_file,
                },
            }
        )


class CustomActionsManagerDialog(QDialog):
    """Manage user-defined multi-step Custom Tasks shared by Hotkeys and Quick Menu."""

    def __init__(self, controller: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.controller = controller
        self.s = controller.settings
        self._actions: list[dict[str, Any]] = load_custom_actions(self.s)
        self.setWindowTitle("Custom Tasks (Hotkeys & Quick Menu)")
        self.resize(680, 440)
        StyleSheet.AUXILIARY_WINDOW.apply(self)

        vl = QVBoxLayout(self)
        vl.setContentsMargins(16, 16, 16, 16)
        vl.setSpacing(10)
        vl.addWidget(SubtitleLabel("Custom Tasks", self))
        lbl = BodyLabel(
            "Build custom multi-step workflows (hide/show windows, delays, capture sources, image copy/save, "
            "OCR, translation, Lens overlay, clipboard, history, notifications, and commands). "
            "Every Custom Task can be bound to a Hotkey, IPC command, or Quick Menu button.",
            self,
        )
        lbl.setWordWrap(True)
        vl.addWidget(lbl)

        bar = QHBoxLayout()
        bar.setSpacing(6)
        self.btn_add = PrimaryPushButton("New Custom Task…", self)
        self.btn_add.clicked.connect(self._add_action)
        self.btn_edit = PushButton("Edit…", self)
        self.btn_edit.setIcon(load_qta_icon("mdi6.pencil-outline"))
        self.btn_edit.clicked.connect(self._edit_selected)
        self.btn_dup = PushButton("Duplicate", self)
        self.btn_dup.setIcon(load_qta_icon("mdi6.content-copy"))
        self.btn_dup.clicked.connect(self._duplicate_selected)
        self.btn_delete = PushButton("Delete", self)
        self.btn_delete.setIcon(load_qta_icon("mdi6.delete-outline"))
        self.btn_delete.clicked.connect(self._delete_selected)
        bar.addWidget(self.btn_add)
        bar.addWidget(self.btn_edit)
        bar.addWidget(self.btn_dup)
        bar.addWidget(self.btn_delete)
        bar.addStretch(1)
        vl.addLayout(bar)

        self.list_widget = ListWidget(self)
        self.list_widget.itemDoubleClicked.connect(lambda _item: self._edit_selected())
        vl.addWidget(self.list_widget, 1)

        footer = QHBoxLayout()
        footer.addStretch(1)
        btn_close = PrimaryPushButton("Done", self)
        btn_close.clicked.connect(self.accept)
        footer.addWidget(btn_close)
        vl.addLayout(footer)

        self._refresh_list()

    def _refresh_list(self) -> None:
        self.list_widget.clear()
        for entry in self._actions:
            steps = entry.get("steps") or []
            preview = " → ".join(STEP_META.get(s["type"], (s["type"], ""))[0] for s in steps[:4])
            if len(steps) > 4:
                preview += f" → +{len(steps) - 4} more"
            item = QListWidgetItem(
                load_qta_icon(entry["icon"]),
                f"{entry['name']}  ({len(steps)} step{'s' if len(steps) != 1 else ''}: {preview})",
            )
            self.list_widget.addItem(item)
        has_rows = bool(self._actions)
        if has_rows:
            self.list_widget.setCurrentRow(0)
        self.btn_edit.setEnabled(has_rows)
        self.btn_dup.setEnabled(has_rows)
        self.btn_delete.setEnabled(has_rows)

    def _persist(self) -> None:
        self._actions = save_custom_actions(self.s, self._actions)
        self._refresh_list()

    def _add_action(self) -> None:
        dlg = CustomActionEditorDialog(self.controller, None, parent=self)
        if dlg.exec():
            self._actions.append(dlg.result_action())
            self._persist()

    def _edit_selected(self) -> None:
        row = self.list_widget.currentRow()
        if not (0 <= row < len(self._actions)):
            return
        dlg = CustomActionEditorDialog(self.controller, self._actions[row], parent=self)
        if dlg.exec():
            self._actions[row] = dlg.result_action()
            self._persist()

    def _duplicate_selected(self) -> None:
        row = self.list_widget.currentRow()
        if not (0 <= row < len(self._actions)):
            return
        clone = copy.deepcopy(self._actions[row])
        clone["id"] = ""
        clone["name"] = f"{clone['name']} (Copy)"
        self._actions.insert(row + 1, clone)
        self._persist()

    def _delete_selected(self) -> None:
        row = self.list_widget.currentRow()
        if not (0 <= row < len(self._actions)):
            return
        name = self._actions[row]["name"]
        if not confirm_action(
            self,
            "Delete Custom Task?",
            f"Delete custom task '{name}'?",
            yes_text="Delete",
        ):
            return
        self._actions.pop(row)
        self._persist()
