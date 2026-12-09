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


def test_argos_packages_table_lightweight_items_and_background_pairs(app, monkeypatch, tmp_path):
    from screen_translate.config import settings as settings_module
    from screen_translate.ui.pages.settings.translation_sections import argos as argos_mod

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    settings = SettingsManager()
    controller = Mock(main_window=None)

    def group_form(title):
        group = QGroupBox(title)
        return group, QFormLayout(group)

    dialog = SimpleNamespace(s=settings, controller=controller, _group_form=group_form)
    page = argos_mod.build_argos_section(dialog)
    try:
        refresh_spy = Mock()
        monkeypatch.setattr(argos_mod, "refresh_argos_installed_set", refresh_spy)
        install_spy = Mock()
        monkeypatch.setattr(argos_mod, "install_argos_table_pack", install_spy)

        fake_packs = [
            SimpleNamespace(from_code="en", to_code="ja" if i == 0 else f"l{i}")
            for i in range(150)
        ]
        monkeypatch.setattr(argos_mod, "argos_runtime_ready", lambda _dir="": True)
        argos_mod.apply_argos_package_index(
            dialog,
            {
                "available_packages": fake_packs,
                "count": len(fake_packs),
                "installed_pairs": {("en", "l1")},
            },
        )
        # Must not perform blocking argostranslate scan on GUI thread
        refresh_spy.assert_not_called()
        assert dialog._tbl_argos_packs.rowCount() == 150
        # Lightweight QTableWidgetItems for available rows; delete ToolButton only for installed rows
        assert dialog._tbl_argos_packs.cellWidget(0, 4) is None
        assert dialog._tbl_argos_packs.item(0, 4).text() == "Install"
        assert dialog._tbl_argos_packs.item(1, 3).text() == "Installed"
        from qfluentwidgets import ToolButton

        assert isinstance(dialog._tbl_argos_packs.cellWidget(1, 4), ToolButton)

        # Clicking installed row does not install; clicking Install row calls install_argos_table_pack
        dialog._tbl_argos_packs.cellClicked.emit(1, 4)
        install_spy.assert_not_called()
        dialog._tbl_argos_packs.cellClicked.emit(0, 4)
        install_spy.assert_called_once_with(dialog, "en", "ja")

        # Select all toggles all uninstalled visible pairs and feeds download_selected_argos_packs
        assert dialog._btn_argos_select_all.text() == "Select all"
        argos_mod._toggle_select_all_argos_packs(dialog)
        assert len(dialog._argos_checked_pairs) == 149
        assert ("en", "l1") not in dialog._argos_checked_pairs
        assert dialog._btn_argos_select_all.text() == "Clear selection"

        batch_spy = Mock()
        monkeypatch.setattr(argos_mod, "start_argos_install", batch_spy)
        argos_mod.download_selected_argos_packs(dialog)
        assert len(batch_spy.call_args.args[1]) == 149

        argos_mod._toggle_select_all_argos_packs(dialog)
        assert dialog._argos_checked_pairs == set()
        assert dialog._btn_argos_select_all.text() == "Select all"

        assert dialog._cb_argos_version.currentData() == "latest"

        from screen_translate.ui.widgets import OCRSetupConsole

        assert isinstance(dialog._argos_runtime_console, OCRSetupConsole)
        assert not dialog._argos_runtime_console.output.isVisible()
        argos_mod._append_argos_console(dialog, "Installing CPU-only PyTorch…")
        assert "Installing CPU-only PyTorch…" in dialog._argos_runtime_console.output.toPlainText()
        argos_mod._finish_argos_runtime(dialog, "install", "simulated failure")
        assert "ERROR: simulated failure" in dialog._argos_runtime_console.output.toPlainText()
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()
