"""Settings routing and auto-save coverage for the generic LLM provider."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6.QtWidgets import QFormLayout, QGroupBox, QWidget
from qfluentwidgets import LineEdit, PlainTextEdit, SpinBox, Theme, setTheme

from screen_translate.config.settings import DEFAULTS, SettingsManager
from screen_translate.ui.pages.settings import translation


@pytest.mark.parametrize("theme", [Theme.DARK, Theme.LIGHT])
def test_openai_settings_route_saves_and_reloads(app, monkeypatch, tmp_path, theme):
    from screen_translate.config import settings as settings_module

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    settings = SettingsManager()
    controller = Mock(main_window=None)

    def group_form(title):
        group = QGroupBox(title)
        return group, QFormLayout(group)

    dialog = SimpleNamespace(s=settings, controller=controller, _group_form=group_form)
    # Exercise the route and real new controls without initializing unrelated providers.
    for builder in (
        "build_translators_section",
        "build_argos_section",
        "build_libre_section",
        "build_openrouter_section",
        "build_deepl_section",
        "build_proxy_section",
    ):
        monkeypatch.setattr(translation, builder, lambda _dialog: QWidget())
    setTheme(theme, save=False)
    page = translation.build_translation_page(dialog)
    try:
        route = dialog._translation_sections.items["openai_compatible"]
        route.click()
        section = dialog._translation_stack.currentWidget()
        field = section.findChild(LineEdit, "openai_compatible_base_url")
        assert field.text() == DEFAULTS["openai_compatible_base_url"]
        edits = {"base_url": "http://localhost:9000/prefix/v1", "api_key": "test-key", "model": "local-model"}
        for key, value in edits.items():
            field = section.findChild(LineEdit, f"openai_compatible_{key}")
            if key == "api_key":
                assert field.echoMode() == LineEdit.EchoMode.Password
            field.setText(value)
            field.editingFinished.emit()
            assert settings.get(f"openai_compatible_{key}") == value
        timeout = section.findChild(SpinBox, "openai_compatible_timeout")
        timeout.setValue(120)
        assert settings.get("openai_compatible_timeout") == 120
        system_prompt = section.findChild(PlainTextEdit, "openai_compatible_system_prompt_template")
        system_prompt.setPlainText("Translate into {{target_language}}.")
        assert settings.get("openai_compatible_system_prompt_template") == "Translate into {{target_language}}."
        assert controller.reload_translation_backends.call_count >= 4
        assert settings.get("openrouter_base_url") == DEFAULTS["openrouter_base_url"]
        assert SettingsManager().get("openai_compatible_model") == "local-model"
    finally:
        page.deleteLater()
        app.processEvents()
