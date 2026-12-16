"""Fluent dialogs and summary formatters for Capture Presets."""

from __future__ import annotations

import sys

from PyQt6.QtCore import QRect, Qt
from PyQt6.QtWidgets import QDialog, QFrame, QGridLayout, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    Action,
    BodyLabel,
    CaptionLabel,
    CheckBox,
    LineEdit,
    PrimaryPushButton,
    PushButton,
    RoundMenu,
    StrongBodyLabel,
    isDarkTheme,
)

from screen_translate.config.capture_presets import CapturePreset
from screen_translate.core.window_watcher import list_open_windows
from screen_translate.ui.widgets.icons import load_primary_qta_icon, load_qta_icon
from screen_translate.ui.windows.quick_translate_popup import _friendly_engine_name

_OUTPUT_LABELS: dict[str, str] = {
    "lens": "Lens",
    "translate": "Capture",
    "ocr_only": "OCR Only",
}


def format_preset_languages(source: str, target: str, output: str) -> str:
    """Format a concise language label such as 'JA → EN' or 'JA (OCR only)'."""
    src_text = "Auto" if source.strip().lower() in {"", "auto"} else source.strip().upper()
    if output == "ocr_only":
        return f"{src_text} (OCR only)"
    tgt_text = (target.strip() or "en").upper()
    return f"{src_text} → {tgt_text}"


def format_preset_output(output: str) -> str:
    """Return user-facing label for preset output mode."""
    return _OUTPUT_LABELS.get(output, output)


def format_preset_summary(preset: CapturePreset) -> str:
    """Build a concise one-line summary of a CapturePreset."""
    _x, _y, w, h = preset.region
    langs = format_preset_languages(preset.source, preset.target, preset.output)
    out_label = format_preset_output(preset.output)
    parts = [f"{w}x{h}", langs, out_label, preset.ocr]
    if preset.output != "ocr_only" and preset.provider and preset.provider != "None":
        parts.append(_friendly_engine_name(preset.provider))
    return " · ".join(parts)


def suggest_preset_name(source: str, target: str, rect: QRect, output: str) -> str:
    """Generate a sensible default preset name from the current capture setup."""
    langs = format_preset_languages(source, target, output)
    return f"{langs} ({rect.width()}x{rect.height()})"


def _preset_dialog_qss(dark: bool) -> str:
    if dark:
        bg = "#23252a"
        border = "rgba(255, 255, 255, 0.12)"
        card_bg = "rgba(255, 255, 255, 0.05)"
        card_border = "rgba(255, 255, 255, 0.08)"
        text = "#f4f4f6"
        muted = "rgba(244, 244, 246, 0.68)"
        err = "#fca5a5"
    else:
        bg = "#fbfbfd"
        border = "rgba(0, 0, 0, 0.12)"
        card_bg = "rgba(0, 0, 0, 0.035)"
        card_border = "rgba(0, 0, 0, 0.08)"
        text = "#1c1c1e"
        muted = "rgba(28, 28, 30, 0.65)"
        err = "#dc2626"
    return f"""
        QDialog#CapturePresetDialog {{
            background-color: {bg};
            border: 1px solid {border};
            border-radius: 10px;
            color: {text};
        }}
        QFrame#PresetDialogSummary {{
            background-color: {card_bg};
            border: 1px solid {card_border};
            border-radius: 8px;
        }}
        QLabel#PresetDialogMuted {{
            color: {muted};
        }}
        QLabel#PresetDialogError {{
            color: {err};
        }}
    """


def _configure_standalone_dialog(dialog: QDialog, parent: QWidget | None, title: str) -> None:
    dialog.setObjectName("CapturePresetDialog")
    dialog.setWindowTitle(title)
    if parent is not None and bool(parent.windowFlags() & Qt.WindowType.WindowStaysOnTopHint):
        dialog.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
    dialog.setStyleSheet(_preset_dialog_qss(isDarkTheme()))


class CapturePresetNameDialog(QDialog):
    """Standalone Fluent dialog to create, edit, or rename a Capture Preset."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        title: str = "Save Capture Preset",
        initial_name: str = "",
        existing_names: set[str] | None = None,
        summary_lines: list[tuple[str, str]] | None = None,
        confirm_label: str = "Save",
        auto_capture: bool = False,
        window_match: str = "",
        show_options: bool = False,
    ) -> None:
        super().__init__(parent)
        self._existing = {n.casefold() for n in (existing_names or set())}
        self._show_options = show_options
        _configure_standalone_dialog(self, parent, title)
        self.setMinimumWidth(410 if show_options else 380)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(12)

        root.addWidget(StrongBodyLabel(title, self))

        self._name_edit = LineEdit(self)
        self._name_edit.setPlaceholderText("e.g., Game dialogue, HUD tooltip, Browser subtitles")
        self._name_edit.setText(initial_name)
        self._name_edit.setClearButtonEnabled(True)
        self._name_edit.selectAll()
        root.addWidget(self._name_edit)

        self._error_label = CaptionLabel("", self)
        self._error_label.setObjectName("PresetDialogError")
        self._error_label.setWordWrap(True)
        self._error_label.hide()
        root.addWidget(self._error_label)

        self._chk_auto_capture: CheckBox | None = None
        self._match_edit: LineEdit | None = None
        if show_options:
            self._chk_auto_capture = CheckBox("Capture immediately when applied", self)
            self._chk_auto_capture.setChecked(bool(auto_capture))
            root.addWidget(self._chk_auto_capture)

            match_lbl = CaptionLabel(
                "Auto-switch when active window matches (comma-separated title or process, optional):",
                self,
            )
            match_lbl.setObjectName("PresetDialogMuted")
            match_lbl.setWordWrap(True)
            root.addWidget(match_lbl)

            match_row = QHBoxLayout()
            match_row.setSpacing(6)
            self._match_edit = LineEdit(self)
            self._match_edit.setPlaceholderText("e.g., ffxiv, notepad.exe, Chrome")
            self._match_edit.setText(window_match)
            self._match_edit.setClearButtonEnabled(True)
            match_row.addWidget(self._match_edit, 1)

            if sys.platform == "win32":
                pick_btn = PushButton("Pick…", self)
                pick_btn.setIcon(load_qta_icon("mdi6.application-outline"))
                pick_btn.setToolTip("Choose an open window or process name")
                pick_btn.clicked.connect(lambda: self._show_open_windows_menu(pick_btn))
                match_row.addWidget(pick_btn)
            root.addLayout(match_row)

        if summary_lines:
            summary_card = QFrame(self)
            summary_card.setObjectName("PresetDialogSummary")
            grid = QGridLayout(summary_card)
            grid.setContentsMargins(12, 10, 12, 10)
            grid.setHorizontalSpacing(14)
            grid.setVerticalSpacing(6)
            for row_idx, (key_text, val_text) in enumerate(summary_lines):
                k_lbl = CaptionLabel(key_text, summary_card)
                k_lbl.setObjectName("PresetDialogMuted")
                v_lbl = CaptionLabel(val_text, summary_card)
                v_lbl.setWordWrap(True)
                grid.addWidget(k_lbl, row_idx, 0, Qt.AlignmentFlag.AlignTop)
                grid.addWidget(v_lbl, row_idx, 1)
            grid.setColumnStretch(1, 1)
            root.addWidget(summary_card)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch(1)

        cancel_btn = PushButton("Cancel", self)
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(cancel_btn)

        self._confirm_btn = PrimaryPushButton(confirm_label, self)
        self._confirm_btn.setIcon(load_primary_qta_icon("mdi6.check"))
        self._confirm_btn.setDefault(True)
        self._confirm_btn.clicked.connect(self._on_confirm)
        btn_row.addWidget(self._confirm_btn)

        root.addLayout(btn_row)

        self._name_edit.textChanged.connect(self._clear_error)
        self._name_edit.returnPressed.connect(self._on_confirm)
        self._name_edit.setFocus()

    def _clear_error(self) -> None:
        if self._error_label.isVisible():
            self._error_label.hide()

    def _on_confirm(self) -> None:
        name = self._name_edit.text().strip()
        if not name:
            self._error_label.setText("Enter a preset name.")
            self._error_label.show()
            self._name_edit.setFocus()
            return
        if name.casefold() in self._existing:
            self._error_label.setText("Another preset already uses this name.")
            self._error_label.show()
            self._name_edit.selectAll()
            self._name_edit.setFocus()
            return
        self.accept()

    def preset_name(self) -> str:
        """Return the trimmed preset name."""
        return self._name_edit.text().strip()

    def auto_capture(self) -> bool:
        """Return whether the preset should capture immediately on apply."""
        return bool(self._chk_auto_capture is not None and self._chk_auto_capture.isChecked())

    def window_match(self) -> str:
        """Return comma-separated window/process match tokens."""
        return self._match_edit.text().strip() if self._match_edit is not None else ""

    def _show_open_windows_menu(self, anchor: QWidget) -> None:
        menu = RoundMenu(parent=self)
        menu.setMaxVisibleItems(12)
        windows = list_open_windows()
        if not windows:
            empty = Action(load_qta_icon("mdi6.application-outline"), "No other open windows found", menu)
            empty.setEnabled(False)
            menu.addAction(empty)
        else:
            for info in windows[:25]:
                token = info.process_name or info.title
                short_title = info.title if len(info.title) <= 44 else f"{info.title[:41]}..."
                label = f"{short_title} ({info.process_name})" if info.process_name else short_title
                act = Action(load_qta_icon("mdi6.window-maximize"), label, menu)
                act.triggered.connect(lambda _c=False, tok=token: self._append_window_match(tok))
                menu.addAction(act)
        menu.exec(anchor.mapToGlobal(anchor.rect().bottomLeft()))

    def _append_window_match(self, token: str) -> None:
        if self._match_edit is None or not token.strip():
            return
        cur = self._match_edit.text().strip()
        if not cur:
            self._match_edit.setText(token)
        elif token.casefold() not in {p.strip().casefold() for p in cur.split(",") if p.strip()}:
            self._match_edit.setText(f"{cur}, {token}")


def confirm_delete_preset(parent: QWidget | None, preset_name: str) -> bool:
    """Ask the user to confirm deleting a Capture Preset using a standalone Fluent dialog."""
    dlg = QDialog(parent)
    _configure_standalone_dialog(dlg, parent, "Delete Capture Preset")
    dlg.setMinimumWidth(340)

    root = QVBoxLayout(dlg)
    root.setContentsMargins(20, 18, 20, 18)
    root.setSpacing(12)

    root.addWidget(StrongBodyLabel("Delete capture preset?", dlg))
    body = BodyLabel(
        f'Delete "{preset_name}"? Linked hotkeys, toolbar shortcuts, and preset steps will also be removed.',
        dlg,
    )
    body.setWordWrap(True)
    root.addWidget(body)

    btn_row = QHBoxLayout()
    btn_row.setSpacing(8)
    btn_row.addStretch(1)
    cancel_btn = PushButton("Cancel", dlg)
    cancel_btn.clicked.connect(dlg.reject)
    btn_row.addWidget(cancel_btn)

    delete_btn = PrimaryPushButton("Delete", dlg)
    delete_btn.setIcon(load_primary_qta_icon("mdi6.trash-can-outline"))
    delete_btn.clicked.connect(dlg.accept)
    btn_row.addWidget(delete_btn)
    root.addLayout(btn_row)

    return dlg.exec() == int(QDialog.DialogCode.Accepted)


def show_preset_notice(parent: QWidget | None, title: str, message: str) -> None:
    """Display an informational/warning notice in a standalone Fluent dialog."""
    dlg = QDialog(parent)
    _configure_standalone_dialog(dlg, parent, title)
    dlg.setMinimumWidth(340)

    root = QVBoxLayout(dlg)
    root.setContentsMargins(20, 18, 20, 18)
    root.setSpacing(12)

    title_row = QHBoxLayout()
    title_row.setSpacing(8)
    icon_lbl = BodyLabel("", dlg)
    icon_lbl.setPixmap(load_qta_icon("mdi6.alert-circle-outline").pixmap(18, 18))
    title_row.addWidget(icon_lbl)
    title_row.addWidget(StrongBodyLabel(title, dlg), 1)
    root.addLayout(title_row)

    body = BodyLabel(message, dlg)
    body.setWordWrap(True)
    root.addWidget(body)

    btn_row = QHBoxLayout()
    btn_row.addStretch(1)
    ok_btn = PrimaryPushButton("OK", dlg)
    ok_btn.setIcon(load_primary_qta_icon("mdi6.check"))
    ok_btn.setDefault(True)
    ok_btn.clicked.connect(dlg.accept)
    btn_row.addWidget(ok_btn)
    root.addLayout(btn_row)

    dlg.exec()
