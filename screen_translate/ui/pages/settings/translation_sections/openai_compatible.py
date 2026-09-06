"""Settings for OpenAI-compatible local servers and provider connectors."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PyQt6.QtWidgets import QLabel, QVBoxLayout, QWidget
from qfluentwidgets import SpinBox

from screen_translate.core.translation.openai_compatible_backend import DEFAULT_BASE_URL
from screen_translate.ui.widgets import InfoBannerCard

from .openrouter import _ReloadPlainTextEdit
from .shared import make_reload_line_edit, persist_backend_setting, refresh_translation_runtime

if TYPE_CHECKING:
    from screen_translate.ui.pages.settings_page import SettingsPage


def build_openai_compatible_section(dialog: SettingsPage) -> QWidget:
    """Build connection and prompt controls using the existing auto-save flow."""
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
    connection, form = dialog._group_form("Connection")
    for label, key, placeholder, password in (
        ("Base URL:", "base_url", DEFAULT_BASE_URL, False),
        ("API key (optional):", "api_key", "Bearer API key", True),
        ("Model ID:", "model", "Model ID from your server", False),
    ):
        field = make_reload_line_edit(dialog, f"openai_compatible_{key}", placeholder, password=password)
        field.setObjectName(f"openai_compatible_{key}")
        form.addRow(label, field)
    hint = QLabel("Include the API prefix, for example /v1 or /api/v1. A full /chat/completions URL also works.")
    hint.setWordWrap(True)
    form.addRow(hint)
    timeout = SpinBox()
    timeout.setObjectName("openai_compatible_timeout")
    timeout.setRange(1, 3600)
    timeout.setValue(int(dialog.s.get("openai_compatible_timeout", 60)))
    timeout.valueChanged.connect(lambda value: persist_backend_setting(dialog, "openai_compatible_timeout", value))
    form.addRow("Timeout (seconds):", timeout)
    layout.addWidget(connection)

    prompts, form = dialog._group_form("Prompt Templates")
    hint = QLabel(
        "Use {{source_language}}, {{target_language}}, and {{text}}. Clear the system template to omit that message."
    )
    hint.setWordWrap(True)
    form.addRow(hint)
    for label, key, height in (("System template:", "system", 150), ("User template:", "user", 90)):
        editor = _ReloadPlainTextEdit(
            dialog,
            f"openai_compatible_{key}_prompt_template",
            on_commit=lambda: refresh_translation_runtime(dialog),
            fixed_height=height,
        )
        editor.setObjectName(f"openai_compatible_{key}_prompt_template")
        form.addRow(label, editor)
    layout.addWidget(prompts)
    layout.addStretch()
    return page
