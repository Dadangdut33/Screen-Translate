"""OpenRouter settings section."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFocusEvent, QTextOption
from PyQt6.QtWidgets import QHeaderView, QLabel, QTableWidgetItem, QVBoxLayout, QWidget
from qfluentwidgets import CheckBox, LineEdit, PlainTextEdit, PushButton, TableWidget

from screen_translate.config.llm_profiles import (
    RESERVED_TRANSLATION_NAMES,
    normalize_openrouter_profiles,
    unique_profile_name,
)
from screen_translate.config.settings import DEFAULTS
from screen_translate.core.translation.openrouter_backend import (
    CustomLanguageList,
    language_entries,
)
from screen_translate.ui.pages.settings.common import Debouncer
from screen_translate.ui.widgets import InfoBannerCard, LLMProfileBar

from .shared import refresh_translation_runtime

if TYPE_CHECKING:
    from screen_translate.ui.pages.settings_page import SettingsPage


class _ReloadPlainTextEdit(PlainTextEdit):
    """Plain-text editor with debounced persistence and commit-on-focus-out when edited."""

    def __init__(
        self,
        dialog: SettingsPage,
        key: str,
        *,
        placeholder: str = "",
        on_commit: Callable[[], None] | None = None,
        on_persist: Callable[[str], None] | None = None,
        fixed_height: int = 120,
        debounce_ms: int = 350,
    ) -> None:
        super().__init__()
        self._dialog = dialog
        self._key = key
        self._on_commit = on_commit
        self._on_persist = on_persist
        self._dirty = False
        self.setPlaceholderText(placeholder)
        self.setPlainText(str(dialog.s.get(key, "")))
        self.setFixedHeight(fixed_height)
        self.setWordWrapMode(QTextOption.WrapMode.WordWrap)
        self._persist_debouncer = Debouncer(self, debounce_ms, self._write_value)
        self.textChanged.connect(self._on_text_changed)

    def _write_value(self) -> None:
        text = self.toPlainText()
        if self._on_persist is not None:
            self._on_persist(text)
        else:
            self._dialog.s.set(self._key, text)

    def mark_clean(self) -> None:
        self._persist_debouncer.cancel()
        self._dirty = False

    def flush_persist(self) -> None:
        self._persist_debouncer.flush()

    def _on_text_changed(self) -> None:
        self._dirty = True
        self._persist_debouncer.trigger()

    def focusOutEvent(self, event: QFocusEvent | None) -> None:  # type: ignore[override]
        super().focusOutEvent(event)
        self._persist_debouncer.flush()
        if self._dirty:
            self._dirty = False
            if self._on_commit is not None:
                self._on_commit()


def _openrouter_custom_languages(dialog: SettingsPage) -> CustomLanguageList:
    """Return the configured custom OpenRouter languages as normalized rows."""
    raw = dialog.s.get("openrouter_custom_languages", [])
    rows: CustomLanguageList = []
    if isinstance(raw, dict):
        for code, label in raw.items():
            code_text = str(code).strip()
            label_text = str(label).strip()
            if code_text and label_text:
                rows.append({"code": code_text, "name": label_text})
        return rows
    if isinstance(raw, list):
        for row in raw:
            if not isinstance(row, dict):
                continue
            code_text = str(row.get("code", "")).strip()
            label_text = str(row.get("name", "")).strip()
            if code_text and label_text:
                rows.append({"code": code_text, "name": label_text})
    return rows


def _set_openrouter_custom_languages(
    dialog: SettingsPage, rows: CustomLanguageList
) -> None:
    """Persist custom OpenRouter languages and refresh runtime."""
    dialog.s.set("openrouter_custom_languages", rows)
    refresh_translation_runtime(dialog)
    backend = dialog.controller._backends.get("OpenRouter")
    if backend is not None:
        valid_codes = set(backend.available_languages())
        overrides = dialog.controller.backend_ocr_overrides("OpenRouter")
        for language_code in list(overrides):
            if language_code.startswith("alias::") and language_code not in valid_codes:
                dialog.controller.set_backend_ocr_override(
                    "OpenRouter", language_code, ""
                )
    if hasattr(dialog, "_cb_override_backend") and hasattr(
        dialog, "_tbl_ocr_overrides"
    ):
        try:
            from screen_translate.ui.pages.settings.ocr_overrides import (
                refresh_ocr_override_backend_combo,
                refresh_ocr_override_table,
            )

            refresh_ocr_override_backend_combo(dialog)
            backend_name = dialog._cb_override_backend.currentText()
            if backend_name == "OpenRouter":
                refresh_ocr_override_table(dialog, backend_name)
        except Exception:
            pass


def collect_openrouter_default_languages() -> dict[str, object]:
    """Collect OpenRouter default languages off the UI thread."""
    return {"entries": list(language_entries([]))}


def apply_openrouter_default_languages(
    dialog: SettingsPage, payload: dict[str, object]
) -> None:
    """Apply background-loaded default OpenRouter languages on the UI thread."""
    entries = payload.get("entries", [])
    if isinstance(entries, list):
        dialog._openrouter_default_entries = entries  # type: ignore[attr-defined]
    _refresh_openrouter_language_table(dialog)


def _refresh_openrouter_language_table(dialog: SettingsPage) -> None:
    """Rebuild the OpenRouter language preview table."""
    table: TableWidget | None = getattr(dialog, "_tbl_openrouter_languages", None)
    if table is None:
        return

    custom_rows = _openrouter_custom_languages(dialog)
    default_entries = getattr(dialog, "_openrouter_default_entries", None)
    if not isinstance(default_entries, list):
        default_entries = []
        hint = getattr(dialog, "_lbl_openrouter_custom_hint", None)
        if hint is not None:
            hint.setText("Loading default language list…")
    else:
        hint = getattr(dialog, "_lbl_openrouter_custom_hint", None)
        if hint is not None:
            hint.setText(
                "Default languages come from Google Translate List. Only custom rows can be deleted."
            )
    custom_entries = sorted(
        [(row["code"], row["name"]) for row in custom_rows],
        key=lambda item: item[1].lower(),
    )
    rows = [(code, label, "Default") for code, label in default_entries] + [
        (code, label, "Custom") for code, label in custom_entries
    ]

    sorting = table.isSortingEnabled()
    table.setUpdatesEnabled(False)
    table.setSortingEnabled(False)
    try:
        table.setRowCount(len(rows))
        for row, (code, label, source) in enumerate(rows):
            for col, value in enumerate((code, label, source)):
                item = QTableWidgetItem(value)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                table.setItem(row, col, item)

            if source == "Custom":
                btn = PushButton("Delete")
                btn.clicked.connect(
                    lambda _checked=False, c=code, lbl=label: _delete_openrouter_custom_language(
                        dialog, c, lbl
                    )
                )
                table.setCellWidget(row, 3, btn)
            else:
                table.setCellWidget(row, 3, None)
        _filter_openrouter_language_table(
            dialog,
            (
                dialog._openrouter_language_search.text()
                if hasattr(dialog, "_openrouter_language_search")
                else ""
            ),
        )
    finally:
        table.setSortingEnabled(sorting)
        table.setUpdatesEnabled(True)


def _filter_openrouter_language_table(dialog: SettingsPage, text: str = "") -> None:
    """Filter OpenRouter language rows by code, name, or source."""
    table: TableWidget | None = getattr(dialog, "_tbl_openrouter_languages", None)
    if table is None:
        return
    needle = text.strip().lower()
    was_updates_enabled = table.updatesEnabled()
    table.setUpdatesEnabled(False)
    try:
        for row in range(table.rowCount()):
            values: list[str] = []
            for column in range(3):
                item = table.item(row, column)
                if item is not None:
                    values.append(item.text())
            haystack = " ".join(values).lower()
            table.setRowHidden(row, bool(needle) and needle not in haystack)
    finally:
        table.setUpdatesEnabled(was_updates_enabled)


def _add_openrouter_custom_language(dialog: SettingsPage) -> None:
    """Add or update a custom OpenRouter language entry from the form controls."""
    code_widget: LineEdit | None = getattr(dialog, "_openrouter_custom_code", None)
    name_widget: LineEdit | None = getattr(dialog, "_openrouter_custom_name", None)
    hint_label: QLabel | None = getattr(dialog, "_lbl_openrouter_custom_hint", None)
    if code_widget is None or name_widget is None:
        return

    code = code_widget.text().strip()
    name = name_widget.text().strip()
    if not code or not name:
        if hint_label is not None:
            hint_label.setText("Both language code and display name are required.")
        return

    rows = _openrouter_custom_languages(dialog)
    if not any(row["code"] == code and row["name"] == name for row in rows):
        rows.append({"code": code, "name": name})
    _set_openrouter_custom_languages(dialog, rows)
    _refresh_openrouter_language_table(dialog)
    code_widget.clear()
    name_widget.clear()
    if hint_label is not None:
        hint_label.setText("Custom language saved.")


def _delete_openrouter_custom_language(
    dialog: SettingsPage, code: str, name: str
) -> None:
    """Delete one custom OpenRouter language entry."""
    rows = _openrouter_custom_languages(dialog)
    filtered = [
        row for row in rows if not (row["code"] == code and row["name"] == name)
    ]
    if len(filtered) == len(rows):
        return
    _set_openrouter_custom_languages(dialog, filtered)
    _refresh_openrouter_language_table(dialog)


def build_openrouter_section(dialog: SettingsPage) -> QWidget:
    """Build the OpenRouter settings section."""
    page = QWidget()
    layout = QVBoxLayout(page)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(12)

    layout.addWidget(
        InfoBannerCard(
            "OpenRouter",
            "LLM-backed translation backend using OpenRouter's chat-completions API. You can be creative with "
            "the prompt templates to support different translation styles or even non-translation tasks"
            ", but the default is optimized for concise and accurate translations."
            "\n\nPrompt templates support placeholders such as {{source_language}}, "
            "{{target_language}}, {{text}}, {{language_list}}, and {{custom_languages}}.",
            page,
            icon_name="mdi6.router-network",
        )
    )

    dialog._openrouter_profile_bar = LLMProfileBar(
        "OpenRouter profiles",
        empty_placeholder="No profiles yet (using default OpenRouter entry)",
        parent=page,
    )
    layout.addWidget(dialog._openrouter_profile_bar)

    state: dict[str, Any] = {"idx": -1, "loading": False}

    def _profiles() -> list[dict[str, Any]]:
        return normalize_openrouter_profiles(dialog.s.get("openrouter_profiles", []))

    def _save_field(field: str, value: object, *, reload_runtime: bool = True) -> None:
        if state["loading"]:
            return
        rows = _profiles()
        idx = int(state["idx"])
        if 0 <= idx < len(rows):
            cur = dict(rows[idx])
            if cur.get(field) == value:
                return
            cur[field] = value
            rows[idx] = cur
            dialog.s.set("openrouter_profiles", rows)
        else:
            legacy_key = f"openrouter_{field}"
            if dialog.s.get(legacy_key) == value:
                return
            dialog.s.set(legacy_key, value)
        if reload_runtime:
            refresh_translation_runtime(dialog)

    grp_api, fl_api = dialog._group_form("Connection")
    fl_api.addRow(
        QLabel(
            "Use an OpenRouter-compatible /api/v1 base URL. "
            "The backend will call the chat completions endpoint under that base URL."
        )
    )
    dialog._openrouter_base_url = LineEdit()
    dialog._openrouter_base_url.setPlaceholderText("https://openrouter.ai/api/v1")
    dialog._openrouter_base_url.editingFinished.connect(
        lambda: _save_field("base_url", dialog._openrouter_base_url.text().strip())
    )

    dialog._openrouter_api_key = LineEdit()
    dialog._openrouter_api_key.setPlaceholderText("Enter API key…")
    dialog._openrouter_api_key.setEchoMode(LineEdit.EchoMode.Password)
    dialog._openrouter_api_key.editingFinished.connect(
        lambda: _save_field("api_key", dialog._openrouter_api_key.text())
    )

    dialog._openrouter_model = LineEdit()
    dialog._openrouter_model.setPlaceholderText("openrouter/free")
    dialog._openrouter_model.editingFinished.connect(
        lambda: _save_field("model", dialog._openrouter_model.text().strip())
    )

    dialog._openrouter_timeout = LineEdit()
    dialog._openrouter_timeout.setPlaceholderText("60")

    def _commit_timeout() -> None:
        raw = dialog._openrouter_timeout.text().strip()
        try:
            val: object = max(1, min(3600, int(float(raw)))) if raw else 60
        except ValueError:
            val = 60
        rows = _profiles()
        if rows:
            _save_field("timeout", val)
        else:
            _save_field("timeout", raw or "60")

    dialog._openrouter_timeout.editingFinished.connect(_commit_timeout)
    fl_api.addRow("Base URL:", dialog._openrouter_base_url)
    fl_api.addRow("API key:", dialog._openrouter_api_key)
    fl_api.addRow("Model:", dialog._openrouter_model)
    fl_api.addRow("Timeout (seconds):", dialog._openrouter_timeout)
    dialog._openrouter_debug_logging = CheckBox(
        "Enable debug logging for prompt and response"
    )
    dialog._openrouter_debug_logging.toggled.connect(
        lambda checked: _save_field("debug_logging", bool(checked))
    )
    fl_api.addRow(dialog._openrouter_debug_logging)
    layout.addWidget(grp_api)

    grp_prompt, fl_prompt = dialog._group_form("Prompt Templates")
    lbl_prompt = QLabel(
        "Customize the system and user prompt templates for OpenRouter translation."
    )
    lbl_prompt.setWordWrap(True)
    fl_prompt.addRow(lbl_prompt)
    dialog._openrouter_system_prompt = _ReloadPlainTextEdit(
        dialog,
        "openrouter_system_prompt_template",
        placeholder="System prompt template…",
        on_persist=lambda text: _save_field("system_prompt_template", text, reload_runtime=False),
        on_commit=lambda: refresh_translation_runtime(dialog),
        fixed_height=150,
    )

    dialog._openrouter_user_prompt = _ReloadPlainTextEdit(
        dialog,
        "openrouter_user_prompt_template",
        placeholder="User prompt template…",
        on_persist=lambda text: _save_field("user_prompt_template", text, reload_runtime=False),
        on_commit=lambda: refresh_translation_runtime(dialog),
        fixed_height=90,
    )

    fl_prompt.addRow("System template:", dialog._openrouter_system_prompt)
    fl_prompt.addRow("User template:", dialog._openrouter_user_prompt)
    layout.addWidget(grp_prompt)

    def _sync_ui(*, initial: bool = False) -> None:
        rows = _profiles()
        if initial and rows:
            active_name = str(dialog.s.get("engine", "")).strip()
            state["idx"] = next(
                (i for i, p in enumerate(rows) if str(p.get("name", "")).strip() == active_name),
                0,
            )
        elif not rows:
            state["idx"] = -1
        else:
            state["idx"] = max(0, min(int(state["idx"]), len(rows) - 1))

        idx = int(state["idx"])
        dialog._openrouter_profile_bar.set_profiles([str(p["name"]) for p in rows], idx)

        src: dict[str, Any]
        if 0 <= idx < len(rows):
            src = rows[idx]
        else:
            src = {
                "base_url": dialog.s.get("openrouter_base_url", DEFAULTS.get("openrouter_base_url", "")),
                "api_key": dialog.s.get("openrouter_api_key", ""),
                "model": dialog.s.get("openrouter_model", DEFAULTS.get("openrouter_model", "openrouter/free")),
                "timeout": dialog.s.get("openrouter_timeout", 60),
                "debug_logging": dialog.s.get("openrouter_debug_logging", False),
                "system_prompt_template": dialog.s.get("openrouter_system_prompt_template", ""),
                "user_prompt_template": dialog.s.get("openrouter_user_prompt_template", "{{text}}"),
            }

        state["loading"] = True
        try:
            dialog._openrouter_base_url.setText(str(src.get("base_url", "")))
            dialog._openrouter_api_key.setText(str(src.get("api_key", "")))
            dialog._openrouter_model.setText(str(src.get("model", "")))
            dialog._openrouter_timeout.setText(str(src.get("timeout", 60)))
            dialog._openrouter_debug_logging.setChecked(bool(src.get("debug_logging", False)))
            dialog._openrouter_system_prompt.setPlainText(str(src.get("system_prompt_template", "")))
            dialog._openrouter_system_prompt.mark_clean()
            dialog._openrouter_user_prompt.setPlainText(str(src.get("user_prompt_template", "{{text}}")))
            dialog._openrouter_user_prompt.mark_clean()
        finally:
            state["loading"] = False

    def _flush_editors() -> None:
        dialog._openrouter_system_prompt.flush_persist()
        dialog._openrouter_user_prompt.flush_persist()

    def _on_select(index: int) -> None:
        _flush_editors()
        state["idx"] = index
        _sync_ui()

    def _on_add() -> None:
        _flush_editors()
        rows = _profiles()
        if not rows:
            base = dialog._openrouter_model.text().strip() or "OpenRouter Profile"
            entry: dict[str, Any] = {
                "id": uuid.uuid4().hex[:12],
                "name": unique_profile_name(base, rows, reserved=RESERVED_TRANSLATION_NAMES),
                "base_url": dialog._openrouter_base_url.text().strip() or str(DEFAULTS.get("openrouter_base_url", "")),
                "api_key": dialog._openrouter_api_key.text(),
                "model": dialog._openrouter_model.text().strip() or "openrouter/free",
                "timeout": int(float(dialog._openrouter_timeout.text().strip() or 60)),
                "debug_logging": dialog._openrouter_debug_logging.isChecked(),
                "system_prompt_template": dialog._openrouter_system_prompt.toPlainText(),
                "user_prompt_template": dialog._openrouter_user_prompt.toPlainText(),
            }
        else:
            entry = {
                "id": uuid.uuid4().hex[:12],
                "name": unique_profile_name("OpenRouter Profile", rows, reserved=RESERVED_TRANSLATION_NAMES),
                "base_url": str(DEFAULTS.get("openrouter_base_url", "https://openrouter.ai/api/v1")),
                "api_key": "",
                "model": str(DEFAULTS.get("openrouter_model", "openrouter/free")),
                "timeout": 60,
                "debug_logging": False,
                "system_prompt_template": str(DEFAULTS.get("openrouter_system_prompt_template", "")),
                "user_prompt_template": str(DEFAULTS.get("openrouter_user_prompt_template", "{{text}}")),
            }
        rows.append(entry)
        dialog.s.set("openrouter_profiles", rows)
        state["idx"] = len(rows) - 1
        _sync_ui()
        refresh_translation_runtime(dialog)
        dialog._openrouter_profile_bar.focus_name_editor()

    def _on_duplicate() -> None:
        rows = _profiles()
        idx = int(state["idx"])
        if not (0 <= idx < len(rows)):
            return
        copy_row = dict(rows[idx])
        copy_row["id"] = uuid.uuid4().hex[:12]
        copy_row["name"] = unique_profile_name(
            f"{copy_row.get('name', 'OpenRouter')} Copy", rows, reserved=RESERVED_TRANSLATION_NAMES
        )
        rows.append(copy_row)
        dialog.s.set("openrouter_profiles", rows)
        state["idx"] = len(rows) - 1
        _sync_ui()
        refresh_translation_runtime(dialog)
        dialog._openrouter_profile_bar.focus_name_editor()

    def _on_delete() -> None:
        rows = _profiles()
        idx = int(state["idx"])
        if not (0 <= idx < len(rows)):
            return
        del rows[idx]
        dialog.s.set("openrouter_profiles", rows)
        state["idx"] = min(idx, len(rows) - 1)
        _sync_ui()
        refresh_translation_runtime(dialog)

    def _on_rename(raw_name: str) -> None:
        rows = _profiles()
        idx = int(state["idx"])
        if not (0 <= idx < len(rows)):
            return
        cur = rows[idx]
        old_name = str(cur.get("name", ""))
        new_name = unique_profile_name(
            raw_name or old_name,
            rows,
            reserved=RESERVED_TRANSLATION_NAMES,
            exclude_id=str(cur.get("id", "")),
        )
        if new_name == old_name:
            if dialog._openrouter_profile_bar.ed_name.text() != old_name:
                _sync_ui()
            return
        cur["name"] = new_name
        rows[idx] = cur
        dialog.s.set("openrouter_profiles", rows)
        if str(dialog.s.get("engine", "")).strip() == old_name:
            dialog.s.set("engine", new_name)
        _sync_ui()
        refresh_translation_runtime(dialog)

    dialog._openrouter_profile_bar.profile_selected.connect(_on_select)
    dialog._openrouter_profile_bar.add_requested.connect(_on_add)
    dialog._openrouter_profile_bar.duplicate_requested.connect(_on_duplicate)
    dialog._openrouter_profile_bar.delete_requested.connect(_on_delete)
    dialog._openrouter_profile_bar.name_changed.connect(_on_rename)
    _sync_ui(initial=True)

    grp_languages, fl_languages = dialog._group_form("Language Injection")
    lbl_lang = QLabel("Add custom language code/name pairs for OpenRouter. ")
    lbl_lang.setWordWrap(True)
    fl_languages.addRow(lbl_lang)
    dialog._openrouter_custom_code = LineEdit()
    dialog._openrouter_custom_code.setPlaceholderText("Code, e.g. tlh")
    dialog._openrouter_custom_name = LineEdit()
    dialog._openrouter_custom_name.setPlaceholderText("Display name, e.g. Klingon")
    dialog._btn_openrouter_add_custom = PushButton("Add / Update")
    dialog._btn_openrouter_add_custom.clicked.connect(
        lambda: _add_openrouter_custom_language(dialog)
    )
    fl_languages.addRow("Custom code:", dialog._openrouter_custom_code)
    fl_languages.addRow("Custom name:", dialog._openrouter_custom_name)
    fl_languages.addRow("", dialog._btn_openrouter_add_custom)
    dialog._lbl_openrouter_custom_hint = QLabel(
        "Default languages come from Google Translate List. Only custom rows can be deleted."
    )
    dialog._lbl_openrouter_custom_hint.setWordWrap(True)
    fl_languages.addRow(dialog._lbl_openrouter_custom_hint)

    dialog._openrouter_language_search = LineEdit()
    dialog._openrouter_language_search.setPlaceholderText(
        "Search by language code, name, or source…"
    )
    _lang_search_debouncer = Debouncer(
        dialog._openrouter_language_search,
        150,
        lambda: _filter_openrouter_language_table(dialog, dialog._openrouter_language_search.text()),
    )
    dialog._openrouter_language_search.textChanged.connect(_lang_search_debouncer.trigger)
    fl_languages.addRow(dialog._openrouter_language_search)

    dialog._tbl_openrouter_languages = TableWidget()
    dialog._tbl_openrouter_languages.setBorderVisible(True)
    dialog._tbl_openrouter_languages.setBorderRadius(8)
    dialog._tbl_openrouter_languages.setColumnCount(4)
    dialog._tbl_openrouter_languages.setHorizontalHeaderLabels(
        ["Code", "Name", "Source", "Action"]
    )
    dialog._tbl_openrouter_languages.setRowCount(0)
    dialog._tbl_openrouter_languages.verticalHeader().setVisible(False)
    header = dialog._tbl_openrouter_languages.horizontalHeader()
    header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
    header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
    header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
    header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
    dialog._tbl_openrouter_languages.setMinimumHeight(300)
    dialog._tbl_openrouter_languages.setSortingEnabled(True)
    _refresh_openrouter_language_table(dialog)
    fl_languages.addRow(dialog._tbl_openrouter_languages)

    layout.addWidget(grp_languages)
    layout.addStretch()
    return page
