"""Tests for the DeepL official backend (deepl>=2.0.0) and settings test connection UI."""

from __future__ import annotations

import sys
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6.QtWidgets import QFormLayout, QGroupBox
from qfluentwidgets import Theme, setTheme

from screen_translate.config.settings import SettingsManager
from screen_translate.core.translation.base import TranslationError
from screen_translate.core.translation.deepl_official_backend import DeepLOfficialBackend
from screen_translate.ui.pages.settings.translation_sections.deepl import build_deepl_section


class _AuthError(Exception):
    pass


class _QuotaError(Exception):
    pass


def _install_fake_deepl_2x(
    monkeypatch: pytest.MonkeyPatch,
    *,
    sources: list[SimpleNamespace] | None = None,
    targets: list[SimpleNamespace] | None = None,
    usage: SimpleNamespace | None = None,
    translate_text: Mock | None = None,
    auth_error_on_usage: bool = False,
    network_error_on_langs: bool = False,
) -> list[dict[str, object]]:
    """Install a fake deepl>=2.0.0 module without deepl.Translator."""
    calls: list[dict[str, object]] = []
    src_list = sources if sources is not None else [
        SimpleNamespace(code="EN", name="English"),
        SimpleNamespace(code="JA", name="Japanese"),
        SimpleNamespace(code="PT", name="Portuguese"),
    ]
    tgt_list = targets if targets is not None else [
        SimpleNamespace(code="EN-US", name="English (American)"),
        SimpleNamespace(code="JA", name="Japanese"),
        SimpleNamespace(code="PT-BR", name="Portuguese (Brazilian)"),
        SimpleNamespace(code="ZH-HANS", name="Chinese (simplified)"),
    ]
    usage_obj = usage if usage is not None else SimpleNamespace(
        character=SimpleNamespace(count=1234, limit=500000),
        any_limit_reached=False,
    )
    translate_mock = translate_text or Mock(return_value=SimpleNamespace(text="Translated"))

    class FakeLanguage:
        @staticmethod
        def remove_regional_variant(code: str) -> str:
            return code.split("-", 1)[0]

    class FakeDeepLClient:
        def __init__(self, auth_key: str) -> None:
            calls.append({"auth_key": auth_key})

        def get_source_languages(self):
            if network_error_on_langs:
                raise RuntimeError("temporary network failure")
            return src_list

        def get_target_languages(self):
            if network_error_on_langs:
                raise RuntimeError("temporary network failure")
            return tgt_list

        def get_usage(self):
            if auth_error_on_usage:
                raise _AuthError("403 Forbidden")
            return usage_obj

        def translate_text(self, text: str, *, source_lang: str | None = None, target_lang: str | None = None):
            return translate_mock(text, source_lang=source_lang, target_lang=target_lang)

    fake_module = SimpleNamespace(
        DeepLClient=FakeDeepLClient,
        Language=FakeLanguage,
        AuthorizationException=_AuthError,
        QuotaExceededException=_QuotaError,
        is_free_account_auth_key=lambda key: key.endswith(":fx"),
    )
    assert not hasattr(fake_module, "Translator")
    monkeypatch.setitem(sys.modules, "deepl", fake_module)
    return calls


def test_deepl_backend_2x_languages_display_names_and_translate(monkeypatch):
    translate_mock = Mock(return_value=SimpleNamespace(text="Hello"))
    calls = _install_fake_deepl_2x(monkeypatch, translate_text=translate_mock)

    backend = DeepLOfficialBackend(api_key="  key-123:fx  ")
    sources = backend.available_languages()
    targets = backend.available_target_languages("JA")

    assert sources == ["auto", "EN", "JA", "PT"]
    assert targets == ["EN-US", "JA", "PT-BR", "ZH-HANS"]
    assert backend.language_display_name("auto") == "Auto Detect"
    assert backend.language_display_name("EN-US") == "English (American)"
    assert calls[0]["auth_key"] == "key-123:fx"

    assert backend.translate("こんにちは", "auto", "en") == "Hello"
    assert backend.translate("Bom dia", "PT-BR", "ZH") == "Hello"
    assert backend.translate("Bonjour", "FR", "PT") == "Hello"

    assert translate_mock.call_args_list[0].kwargs == {"source_lang": None, "target_lang": "EN-US"}
    assert translate_mock.call_args_list[1].kwargs == {"source_lang": "PT", "target_lang": "ZH-HANS"}
    assert translate_mock.call_args_list[2].kwargs == {"source_lang": "FR", "target_lang": "PT-BR"}


def test_deepl_fallback_languages_not_permanently_cached_when_empty_or_failing(monkeypatch):
    _install_fake_deepl_2x(monkeypatch, network_error_on_langs=True)
    monkeypatch.delenv("DEEPL_API_KEY", raising=False)

    no_key_backend = DeepLOfficialBackend(api_key="")
    assert "EN" in no_key_backend.available_languages()
    assert "EN-US" in no_key_backend.available_target_languages("JA")

    failing_backend = DeepLOfficialBackend(api_key="key-123:fx")
    assert "EN" in failing_backend.available_languages()
    assert "EN-US" in failing_backend.available_target_languages("JA")
    assert failing_backend._fetched_from_api is False

    # Later API call succeeds instead of remaining stuck on a fallback/auto-only cache
    _install_fake_deepl_2x(
        monkeypatch,
        sources=[SimpleNamespace(code="XX", name="Testian")],
        targets=[SimpleNamespace(code="YY-ZZ", name="Testian Target")],
    )
    assert failing_backend.available_languages() == ["auto", "XX"]
    assert failing_backend.available_target_languages("XX") == ["YY-ZZ"]
    assert failing_backend._fetched_from_api is True


def test_deepl_test_connection_reports_plan_usage_and_errors(monkeypatch):
    _install_fake_deepl_2x(monkeypatch)
    monkeypatch.delenv("DEEPL_API_KEY", raising=False)

    with pytest.raises(TranslationError, match="API key is required"):
        DeepLOfficialBackend(api_key="").test_connection()

    backend = DeepLOfficialBackend(api_key="abc-free:fx")
    info = backend.test_connection()
    assert info == {
        "plan": "Free",
        "source_count": 3,
        "target_count": 4,
        "character_count": 1234,
        "character_limit": 500000,
        "limit_reached": False,
    }

    _install_fake_deepl_2x(monkeypatch, auth_error_on_usage=True)
    with pytest.raises(TranslationError, match="authentication failed"):
        DeepLOfficialBackend(api_key="bad-key").test_connection()


@pytest.mark.parametrize("theme", [Theme.DARK, Theme.LIGHT])
def test_deepl_settings_test_connection_button_success_and_error(app, monkeypatch, tmp_path, theme):
    from screen_translate.config import settings as settings_module

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    settings = SettingsManager()
    controller = Mock(main_window=None)

    def group_form(title):
        group = QGroupBox(title)
        return group, QFormLayout(group)

    dialog = SimpleNamespace(s=settings, controller=controller, _group_form=group_form)
    setTheme(theme, save=False)

    _install_fake_deepl_2x(monkeypatch)
    section = build_deepl_section(dialog)
    try:
        dialog._deepl_key.setText("  valid-key:fx  ")
        dialog._btn_deepl_test.click()

        deadline = time.monotonic() + 3.0
        while not dialog._btn_deepl_test.isEnabled() and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.005)
        app.processEvents()

        assert settings.get("deepl_api_key") == "valid-key:fx"
        assert "Connected (DeepL Free)" in dialog._lbl_deepl_status.text()
        assert "3 source / 4 target languages" in dialog._lbl_deepl_status.text()
        assert "1,234 / 500,000 chars" in dialog._lbl_deepl_status.text()
        assert "#16a34a" in dialog._lbl_deepl_status.styleSheet()
        assert controller.reload_translation_backends.call_count == 1

        _install_fake_deepl_2x(monkeypatch, auth_error_on_usage=True)
        dialog._btn_deepl_test.click()
        deadline = time.monotonic() + 3.0
        while not dialog._btn_deepl_test.isEnabled() and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.005)
        app.processEvents()

        assert "authentication failed" in dialog._lbl_deepl_status.text().lower()
        assert "#ef4444" in dialog._lbl_deepl_status.styleSheet()
    finally:
        section.close()
        section.deleteLater()
        app.processEvents()
