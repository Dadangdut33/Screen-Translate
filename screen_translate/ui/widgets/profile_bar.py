"""Reusable profile selector and CRUD toolbar for multi-model LLM providers."""

from __future__ import annotations

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import CaptionLabel, CardWidget, ComboBox, LineEdit, PushButton, StrongBodyLabel, ToolButton

from .icons import load_qta_icon


class LLMProfileBar(CardWidget):
    """Fluent card bar for adding, renaming, duplicating, and deleting provider profiles."""

    profile_selected = pyqtSignal(int)
    add_requested = pyqtSignal()
    duplicate_requested = pyqtSignal()
    delete_requested = pyqtSignal()
    name_changed = pyqtSignal(str)

    def __init__(
        self,
        title: str = "Profiles",
        *,
        empty_placeholder: str = "No profiles yet (using single default entry)",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("LLMProfileBar")
        self._empty_placeholder = empty_placeholder

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(8)

        header = StrongBodyLabel(title, self)
        root.addWidget(header)

        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(6)

        self.cb_profile = ComboBox(self)
        self.cb_profile.setObjectName("llm_profile_combo")
        self.cb_profile.setPlaceholderText(empty_placeholder)
        self.cb_profile.currentIndexChanged.connect(self._on_combo_changed)
        top_row.addWidget(self.cb_profile, 1)

        self.btn_add = PushButton("Add", self)
        self.btn_add.setObjectName("llm_profile_add_btn")
        self.btn_add.setIcon(load_qta_icon("mdi6.plus"))
        self.btn_add.setToolTip("Create a new profile")
        self.btn_add.clicked.connect(self.add_requested.emit)
        top_row.addWidget(self.btn_add)

        self.btn_duplicate = ToolButton(load_qta_icon("mdi6.content-copy"), self)
        self.btn_duplicate.setObjectName("llm_profile_duplicate_btn")
        self.btn_duplicate.setToolTip("Duplicate selected profile")
        self.btn_duplicate.clicked.connect(self.duplicate_requested.emit)
        top_row.addWidget(self.btn_duplicate)

        self.btn_delete = ToolButton(load_qta_icon("mdi6.delete-outline"), self)
        self.btn_delete.setObjectName("llm_profile_delete_btn")
        self.btn_delete.setToolTip("Delete selected profile")
        self.btn_delete.clicked.connect(self.delete_requested.emit)
        top_row.addWidget(self.btn_delete)

        root.addLayout(top_row)

        self.name_row = QWidget(self)
        name_layout = QHBoxLayout(self.name_row)
        name_layout.setContentsMargins(0, 0, 0, 0)
        name_layout.setSpacing(8)

        lbl_name = CaptionLabel("Profile name:", self.name_row)
        name_layout.addWidget(lbl_name)

        self.ed_name = LineEdit(self.name_row)
        self.ed_name.setObjectName("llm_profile_name_edit")
        self.ed_name.setPlaceholderText("e.g. Claude Sonnet, Qwen2.5-VL Local…")
        self.ed_name.editingFinished.connect(self._on_name_editing_finished)
        name_layout.addWidget(self.ed_name, 1)
        self.name_row.hide()
        root.addWidget(self.name_row)

        hint = CaptionLabel(
            "Add profiles here to show each model as its own entry in engine dropdowns.",
            self,
        )
        hint.setWordWrap(True)
        root.addWidget(hint)

    def _on_combo_changed(self, index: int) -> None:
        if index >= 0:
            self.profile_selected.emit(index)

    def _on_name_editing_finished(self) -> None:
        self.name_changed.emit(self.ed_name.text().strip())

    def set_profiles(self, names: list[str], selected_index: int) -> None:
        """Populate profile choices and sync editor state without emitting change signals."""
        has_profiles = bool(names)
        clamped = max(0, min(selected_index, len(names) - 1)) if has_profiles else -1

        self.cb_profile.blockSignals(True)
        self.cb_profile.clear()
        if has_profiles:
            for name in names:
                self.cb_profile.addItem(name, userData=name)
            self.cb_profile.setCurrentIndex(clamped)
        else:
            self.cb_profile.setPlaceholderText(self._empty_placeholder)
            self.cb_profile.setCurrentIndex(-1)
        self.cb_profile.blockSignals(False)
        self.cb_profile.setEnabled(has_profiles)

        self.btn_duplicate.setEnabled(has_profiles)
        self.btn_delete.setEnabled(has_profiles)

        self.ed_name.blockSignals(True)
        self.ed_name.setText(names[clamped] if has_profiles and clamped >= 0 else "")
        self.ed_name.blockSignals(False)
        self.name_row.setVisible(has_profiles)

    def focus_name_editor(self) -> None:
        """Focus and select the profile name editor for immediate renaming."""
        if self.name_row.isVisible():
            self.ed_name.setFocus()
            self.ed_name.selectAll()
