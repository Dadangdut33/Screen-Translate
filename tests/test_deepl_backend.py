"""Tests for the DeepL official backend (deepl>=2.0.0) and settings test connection UI."""

from __future__ import annotations

import logging
import sys
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6.QtWidgets import QFormLayout, QGroupBox
from qfluentwidgets import Theme, setTheme

from screen_translate import logging_setup
from screen_translate.config.settings import SettingsManager
from screen_translate.core.translation.base import TranslationError
from screen_translate.core.translation.deepl_official_backend import (
    DeepLOfficialBackend,
    format_deepl_quota_short,
)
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
        "percent_used": 0.2,
        "remaining": 498766,
    }
    assert backend._last_usage == {
        "plan": "Free",
        "character_count": 1234,
        "character_limit": 500000,
        "limit_reached": False,
        "percent_used": 0.2,
        "remaining": 498766,
    }
    assert backend.get_usage_info() == backend._last_usage

    _install_fake_deepl_2x(monkeypatch, auth_error_on_usage=True)
    with pytest.raises(TranslationError, match="authentication failed"):
        DeepLOfficialBackend(api_key="bad-key").test_connection()


def test_deepl_logger_suppression_and_quota_formatting(monkeypatch):
    assert "deepl" in logging_setup._THIRD_PARTY_LOGGERS
    deepl_logger = logging.getLogger("deepl")
    deepl_logger.setLevel(logging.DEBUG)
    _install_fake_deepl_2x(monkeypatch)
    DeepLOfficialBackend(api_key="abc:fx")
    assert deepl_logger.level >= logging.WARNING

    c_norm, d_norm, s_norm = format_deepl_quota_short(
        {"plan": "Free", "character_count": 12340, "character_limit": 500000, "percent_used": 2.5, "remaining": 487660, "limit_reached": False}
    )
    assert s_norm == "normal"
    assert "12.3k / 500k (2.5%)" in c_norm
    assert "12,340 / 500,000" in d_norm

    _c_warn, _d_warn, s_warn = format_deepl_quota_short(
        {"plan": "Pro", "character_count": 820, "character_limit": 1000, "percent_used": 82.0, "remaining": 180, "limit_reached": False}
    )
    assert s_warn == "warning"

    c_err, _d_err, s_err = format_deepl_quota_short(
        {"plan": "Free", "character_count": 500000, "character_limit": 500000, "percent_used": 100.0, "remaining": 0, "limit_reached": True}
    )
    assert s_err == "error"
    assert "Limit reached" in c_err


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
        assert "1,234 / 500,000 chars" in dialog._lbl_deepl_quota.text()
        assert dialog._lbl_deepl_status.wordWrap() is True
        assert dialog._lbl_deepl_quota.wordWrap() is True
        assert dialog._lbl_deepl_status.heightForWidth(320) > 0
        assert dialog._lbl_deepl_quota.heightForWidth(320) > 0
        assert dialog._lbl_deepl_status.sizeHint().height() > 0
        assert dialog._lbl_deepl_quota.sizeHint().height() > 0
        assert dialog._pb_deepl_quota.value() == 2
        assert not dialog._lbl_deepl_quota.isHidden()
        assert not dialog._pb_deepl_quota.isHidden()
        assert controller.reload_translation_backends.call_count == 1

        # Refresh quota button works independently and updates the quota widgets
        _install_fake_deepl_2x(
            monkeypatch,
            usage=SimpleNamespace(
                character=SimpleNamespace(count=425000, limit=500000),
                any_limit_reached=False,
            ),
        )
        dialog._btn_deepl_quota.click()
        deadline = time.monotonic() + 3.0
        while not dialog._btn_deepl_quota.isEnabled() and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.005)
        app.processEvents()
        assert "425,000 / 500,000" in dialog._lbl_deepl_quota.text()
        assert "#f59e0b" in dialog._lbl_deepl_quota.styleSheet()
        assert dialog._pb_deepl_quota.value() == 850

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


def test_main_window_shows_and_hides_deepl_quota_indicator(app, monkeypatch, tmp_path):
    from screen_translate.config import settings as settings_module
    from screen_translate.ui.controller import AppController
    from screen_translate.ui.ocr_controller import OCRController
    from screen_translate.ui.pages.main_window import MainWindow

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda self: None)
    monkeypatch.setattr(OCRController, "refresh", lambda self, engine: None)
    monkeypatch.setattr(OCRController, "ensure_versions_loaded", lambda self, engine, force=False: None)
    for method in ("_build_tray", "_connect_signals", "_restore_state"):
        monkeypatch.setattr(MainWindow, method, lambda self: None)

    _install_fake_deepl_2x(
        monkeypatch,
        usage=SimpleNamespace(
            character=SimpleNamespace(count=25000, limit=500000),
            any_limit_reached=False,
        ),
    )

    controller = AppController(SettingsManager())
    deepl_backend = DeepLOfficialBackend(api_key="key-main:fx")
    controller._backends["DeepL (official)"] = deepl_backend
    controller._backends["translators-google"] = SimpleNamespace(
        name="translators-google",
        available_languages=lambda: ["auto", "en"],
        available_target_languages=lambda _src: ["en", "es"],
    )
    controller.available_backend_names = lambda: ["translators-google", "DeepL (official)", "None"]  # type: ignore[method-assign]
    controller.set_active_backend("DeepL (official)")

    window = MainWindow(controller)
    controller.main_window = window
    try:
        window.cb_engine.addItems(["translators-google", "DeepL (official)"])
        window.cb_engine.setCurrentIndex(1)
        window.chk_no_translation.toggled.connect(window._on_no_translation_toggled)
        window._refresh_deepl_quota()

        deadline = time.monotonic() + 3.0
        while window._deepl_quota_in_flight and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.005)
        app.processEvents()

        assert not window._lbl_deepl_quota.isHidden()
        assert "25k / 500k" in window._lbl_deepl_quota.text()
        assert "25,000 / 500,000" in window._lbl_deepl_quota.toolTip()

        # Quota refreshes automatically after standard translation (even within 10s throttle window)
        _install_fake_deepl_2x(
            monkeypatch,
            usage=SimpleNamespace(
                character=SimpleNamespace(count=25500, limit=500000),
                any_limit_reached=False,
            ),
        )
        window._on_translation_result("Translated")
        window._deepl_quota_refresh_timer.setInterval(10)
        deadline = time.monotonic() + 3.0
        while (
            window._deepl_quota_refresh_timer.isActive()
            or window._deepl_quota_in_flight
        ) and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.005)
        app.processEvents()
        assert "25.5k / 500k" in window._lbl_deepl_quota.text()

        # Quota also refreshes after Lens translation completion
        _install_fake_deepl_2x(
            monkeypatch,
            usage=SimpleNamespace(
                character=SimpleNamespace(count=26000, limit=500000),
                any_limit_reached=False,
            ),
        )
        window._on_lens_completed("Original", "Translated")
        window._deepl_quota_refresh_timer.setInterval(10)
        deadline = time.monotonic() + 3.0
        while (
            window._deepl_quota_refresh_timer.isActive()
            or window._deepl_quota_in_flight
        ) and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.005)
        app.processEvents()
        assert "26k / 500k" in window._lbl_deepl_quota.text()

        window.chk_no_translation.setChecked(True)
        app.processEvents()
        assert window._lbl_deepl_quota.isHidden()

        window.chk_no_translation.setChecked(False)
        app.processEvents()
        assert not window._lbl_deepl_quota.isHidden()

        other_idx = window.cb_engine.findText("translators-google")
        assert other_idx >= 0
        window.cb_engine.setCurrentIndex(other_idx)
        window._on_engine_changed(other_idx)
        app.processEvents()
        assert window._lbl_deepl_quota.isHidden()
    finally:
        controller._pool.waitForDone(2000)
        controller.main_window = None
        window._is_quitting = True
        window.close()
        window.deleteLater()
        controller.ocr._closed = True
        controller.deleteLater()
        app.processEvents()
