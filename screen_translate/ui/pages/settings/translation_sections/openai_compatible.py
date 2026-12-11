"""Settings for OpenAI-compatible local servers and provider connectors."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from PyQt6.QtWidgets import QLabel, QVBoxLayout, QWidget
from qfluentwidgets import LineEdit, SpinBox

from screen_translate.config.llm_profiles import (
    RESERVED_TRANSLATION_NAMES,
    normalize_openai_compatible_profiles,
    unique_profile_name,
)
from screen_translate.config.settings import DEFAULTS
from screen_translate.core.translation.openai_compatible_backend import DEFAULT_BASE_URL
from screen_translate.ui.pages.settings.common import Debouncer
from screen_translate.ui.widgets import InfoBannerCard, LLMProfileBar

from .openrouter import _ReloadPlainTextEdit
from .shared import refresh_translation_runtime

if TYPE_CHECKING:
    from screen_translate.ui.pages.settings_page import SettingsPage


def build_openai_compatible_section(dialog: SettingsPage) -> QWidget:
    """Build connection and prompt controls with optional multi-model profiles."""
    page = QWidget()
    layout = QVBoxLayout(page)
    layout.addWidget(
        InfoBannerCard(
            "OpenAI-compatible",
            "Connect a local LLM server or hosted provider that supports Chat Completions. "
            "Enter the base URL and exact model ID supplied by your server or connector. "
            "Leave the API key empty if authentication is not required. "
            "Language support depends on the selected model.",
            page,
            icon_name="mdi6.server-network",
        )
    )

    dialog._openai_profile_bar = LLMProfileBar(
        "OpenAI-compatible profiles",
        empty_placeholder="No profiles yet (using default OpenAI-compatible entry)",
        parent=page,
    )
    layout.addWidget(dialog._openai_profile_bar)

    state: dict[str, Any] = {"idx": -1, "loading": False}

    def _profiles() -> list[dict[str, Any]]:
        return normalize_openai_compatible_profiles(dialog.s.get("openai_compatible_profiles", []))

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
            dialog.s.set("openai_compatible_profiles", rows)
        else:
            legacy_key = f"openai_compatible_{field}"
            if dialog.s.get(legacy_key) == value:
                return
            dialog.s.set(legacy_key, value)
        if reload_runtime:
            refresh_translation_runtime(dialog)

    connection, form = dialog._group_form("Connection")
    fields: dict[str, LineEdit] = {}
    for label, key, placeholder, password in (
        ("Base URL:", "base_url", DEFAULT_BASE_URL, False),
        ("API key (optional):", "api_key", "Bearer API key", True),
        ("Model ID:", "model", "Model ID from your server", False),
    ):
        field = LineEdit()
        field.setObjectName(f"openai_compatible_{key}")
        field.setPlaceholderText(placeholder)
        if password:
            field.setEchoMode(LineEdit.EchoMode.Password)
        field.editingFinished.connect(
            lambda k=key, w=field: _save_field(k, w.text().strip() if k != "api_key" else w.text())
        )
        fields[key] = field
        form.addRow(label, field)
    hint = QLabel("Include the API prefix, for example /v1 or /api/v1. A full /chat/completions URL also works.")
    hint.setWordWrap(True)
    form.addRow(hint)
    timeout = SpinBox()
    timeout.setObjectName("openai_compatible_timeout")
    timeout.setRange(1, 3600)
    _timeout_debouncer = Debouncer(
        timeout,
        250,
        lambda: _save_field("timeout", int(timeout.value())),
    )
    timeout.valueChanged.connect(_timeout_debouncer.trigger)
    timeout.editingFinished.connect(_timeout_debouncer.flush)
    form.addRow("Timeout (seconds):", timeout)
    layout.addWidget(connection)

    prompts, form = dialog._group_form("Prompt Templates")
    hint = QLabel(
        "Use {{source_language}}, {{target_language}}, and {{text}}. Clear the system template to omit that message."
    )
    hint.setWordWrap(True)
    form.addRow(hint)
    def _make_prompt_persister(field: str) -> Callable[[str], None]:
        def _persist(text: str) -> None:
            _save_field(field, text, reload_runtime=False)

        return _persist

    prompt_editors: dict[str, _ReloadPlainTextEdit] = {}
    for label, key, height in (("System template:", "system", 150), ("User template:", "user", 90)):
        field_name = f"{key}_prompt_template"
        editor = _ReloadPlainTextEdit(
            dialog,
            f"openai_compatible_{field_name}",
            on_persist=_make_prompt_persister(field_name),
            on_commit=lambda: refresh_translation_runtime(dialog),
            fixed_height=height,
        )
        editor.setObjectName(f"openai_compatible_{field_name}")
        prompt_editors[key] = editor
        form.addRow(label, editor)
    layout.addWidget(prompts)
    layout.addStretch()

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
        dialog._openai_profile_bar.set_profiles([str(p["name"]) for p in rows], idx)

        src: dict[str, Any]
        if 0 <= idx < len(rows):
            src = rows[idx]
        else:
            src = {
                "base_url": dialog.s.get("openai_compatible_base_url", DEFAULT_BASE_URL),
                "api_key": dialog.s.get("openai_compatible_api_key", ""),
                "model": dialog.s.get("openai_compatible_model", ""),
                "timeout": dialog.s.get("openai_compatible_timeout", 60),
                "system_prompt_template": dialog.s.get("openai_compatible_system_prompt_template", ""),
                "user_prompt_template": dialog.s.get("openai_compatible_user_prompt_template", "{{text}}"),
            }

        state["loading"] = True
        try:
            fields["base_url"].setText(str(src.get("base_url", "")))
            fields["api_key"].setText(str(src.get("api_key", "")))
            fields["model"].setText(str(src.get("model", "")))
            timeout.setValue(int(src.get("timeout", 60)))
            prompt_editors["system"].setPlainText(str(src.get("system_prompt_template", "")))
            prompt_editors["system"].mark_clean()
            prompt_editors["user"].setPlainText(str(src.get("user_prompt_template", "{{text}}")))
            prompt_editors["user"].mark_clean()
        finally:
            state["loading"] = False

    def _flush_editors() -> None:
        _timeout_debouncer.flush()
        for ed in prompt_editors.values():
            ed.flush_persist()

    def _on_select(index: int) -> None:
        _flush_editors()
        state["idx"] = index
        _sync_ui()

    def _on_add() -> None:
        _flush_editors()
        rows = _profiles()
        if not rows:
            base = fields["model"].text().strip() or "OpenAI Profile"
            entry: dict[str, Any] = {
                "id": uuid.uuid4().hex[:12],
                "name": unique_profile_name(base, rows, reserved=RESERVED_TRANSLATION_NAMES),
                "base_url": fields["base_url"].text().strip() or DEFAULT_BASE_URL,
                "api_key": fields["api_key"].text(),
                "model": fields["model"].text().strip(),
                "timeout": int(timeout.value()),
                "system_prompt_template": prompt_editors["system"].toPlainText(),
                "user_prompt_template": prompt_editors["user"].toPlainText(),
            }
        else:
            entry = {
                "id": uuid.uuid4().hex[:12],
                "name": unique_profile_name("OpenAI Profile", rows, reserved=RESERVED_TRANSLATION_NAMES),
                "base_url": DEFAULT_BASE_URL,
                "api_key": "",
                "model": "",
                "timeout": 60,
                "system_prompt_template": str(DEFAULTS.get("openai_compatible_system_prompt_template", "")),
                "user_prompt_template": str(DEFAULTS.get("openai_compatible_user_prompt_template", "{{text}}")),
            }
        rows.append(entry)
        dialog.s.set("openai_compatible_profiles", rows)
        state["idx"] = len(rows) - 1
        _sync_ui()
        refresh_translation_runtime(dialog)
        dialog._openai_profile_bar.focus_name_editor()

    def _on_duplicate() -> None:
        rows = _profiles()
        idx = int(state["idx"])
        if not (0 <= idx < len(rows)):
            return
        copy_row = dict(rows[idx])
        copy_row["id"] = uuid.uuid4().hex[:12]
        copy_row["name"] = unique_profile_name(
            f"{copy_row.get('name', 'OpenAI')} Copy", rows, reserved=RESERVED_TRANSLATION_NAMES
        )
        rows.append(copy_row)
        dialog.s.set("openai_compatible_profiles", rows)
        state["idx"] = len(rows) - 1
        _sync_ui()
        refresh_translation_runtime(dialog)
        dialog._openai_profile_bar.focus_name_editor()

    def _on_delete() -> None:
        rows = _profiles()
        idx = int(state["idx"])
        if not (0 <= idx < len(rows)):
            return
        del rows[idx]
        dialog.s.set("openai_compatible_profiles", rows)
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
            if dialog._openai_profile_bar.ed_name.text() != old_name:
                _sync_ui()
            return
        cur["name"] = new_name
        rows[idx] = cur
        dialog.s.set("openai_compatible_profiles", rows)
        if str(dialog.s.get("engine", "")).strip() == old_name:
            dialog.s.set("engine", new_name)
        _sync_ui()
        refresh_translation_runtime(dialog)

    dialog._openai_profile_bar.profile_selected.connect(_on_select)
    dialog._openai_profile_bar.add_requested.connect(_on_add)
    dialog._openai_profile_bar.duplicate_requested.connect(_on_duplicate)
    dialog._openai_profile_bar.delete_requested.connect(_on_delete)
    dialog._openai_profile_bar.name_changed.connect(_on_rename)
    _sync_ui(initial=True)
    return page
