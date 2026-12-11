"""Tests for multi-profile DeepL/LibreTranslate/Argos backends and DeepL smart pooling."""

from __future__ import annotations

import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from screen_translate.config import settings as settings_module
from screen_translate.config.llm_profiles import (
    normalize_argos_profiles,
    normalize_deepl_profiles,
    normalize_libre_profiles,
)
from screen_translate.config.settings import SettingsManager
from screen_translate.core.translation import deepl_official_backend as deepl_mod
from screen_translate.core.translation.base import TranslationError
from screen_translate.core.translation.deepl_official_backend import (
    DeepLOfficialBackend,
    DeepLPooledBackend,
)


def test_translation_profile_normalizers_filter_reserved_and_duplicates() -> None:
    argos = normalize_argos_profiles(
        [
            {"name": "Argos Translate", "package_dir": "/bad"},
            {"name": "JP Local", "package_dir": "/jp"},
            {"name": "jp local", "package_dir": "/dup"},
        ]
    )
    assert [p["name"] for p in argos] == ["JP Local"]
    assert argos[0]["package_dir"] == "/jp"

    libre = normalize_libre_profiles(
        [
            {"name": "LibreTranslate", "host": "bad"},
            {"name": "Work Server", "host": "libre.internal", "port": "443", "use_https": True},
        ]
    )
    assert [p["name"] for p in libre] == ["Work Server"]
    assert libre[0]["host"] == "libre.internal"

    deepl_rows = normalize_deepl_profiles(
        [
            {"name": "DeepL (official)", "api_key": "k0"},
            {"name": "DeepL (official · Chain)", "api_key": "k0"},
            {"name": "Personal", "api_key": "k1", "enabled": True},
            {"name": "Backup", "api_key": "k2", "enabled": False},
        ]
    )
    assert [(p["name"], p["enabled"]) for p in deepl_rows] == [
        ("Personal", True),
        ("Backup", False),
    ]


def test_deepl_pooled_chain_and_random_smart_quota_routing(monkeypatch) -> None:
    deepl_mod._USAGE_CACHE.clear()
    calls: list[str] = []

    class FakeQuotaExceeded(Exception):
        pass

    class FakeClient:
        def __init__(self, key: str) -> None:
            self.key = key

        def get_usage(self) -> object:
            counts = {"k1": (500_000, 500_000, True), "k2": (100, 500_000, False), "k3": (200, 500_000, False)}
            cnt, lim, reached = counts[self.key]
            return SimpleNamespace(
                character=SimpleNamespace(count=cnt, limit=lim),
                any_limit_reached=reached,
            )

        def translate_text(self, text: str, source_lang: str | None = None, target_lang: str = "EN-US") -> object:
            calls.append(self.key)
            if self.key == "k1":
                raise FakeQuotaExceeded("quota exceeded")
            return SimpleNamespace(text=f"{self.key}:{text}")

    fake_deepl = SimpleNamespace(
        DeepLClient=FakeClient,
        QuotaExceededException=FakeQuotaExceeded,
        AuthorizationException=type("FakeAuth", (Exception,), {}),
        is_free_account_auth_key=lambda k: True,
        Language=SimpleNamespace(remove_regional_variant=lambda s: s),
    )
    monkeypatch.setitem(__import__("sys").modules, "deepl", fake_deepl)

    # Smart chain: k1 hits quota on first translate -> automatically marks k1 exhausted & switches to k2.
    pooled = DeepLPooledBackend(
        [("Acc1", "k1"), ("Acc2", "k2"), ("Acc3", "k3")],
        mode="chain",
        auto_switch_quota=True,
    )
    assert pooled.name == "DeepL (official · Chain)"
    assert pooled.translate("hello", "JA", "EN") == "k2:hello"
    assert calls == ["k1", "k2"]

    # Subsequent calls skip cached-exhausted k1 completely.
    calls.clear()
    assert pooled.translate("world", "JA", "EN") == "k2:world"
    assert calls == ["k2"]

    # Smart random: never picks cached-exhausted k1.
    calls.clear()
    rand_pool = DeepLPooledBackend(
        [("Acc1", "k1"), ("Acc2", "k2"), ("Acc3", "k3")],
        mode="random",
        auto_switch_quota=True,
    )
    assert rand_pool.name == "DeepL (official · Random)"
    for _ in range(5):
        out = rand_pool.translate("hi", "JA", "EN")
        assert out in {"k2:hi", "k3:hi"}
    assert "k1" not in calls

    # Aggregated quota reflects 2/3 active accounts.
    summary = rand_pool.get_usage_info()
    assert "2/3 active" in str(summary["plan"])
    assert summary["character_limit"] == 1_500_000
    assert summary["limit_reached"] is False

    # Exhausting k2 and k3 yields clean error once all accounts fail.
    deepl_mod._USAGE_CACHE[("k2", (), "")] = {"limit_reached": True, "remaining": 0}
    deepl_mod._USAGE_CACHE[("k3", (), "")] = {"limit_reached": True, "remaining": 0}
    # Force all keys to fail quota on translate_text to simulate complete exhaustion.
    fake_deepl_all_exhausted = SimpleNamespace(
        DeepLClient=lambda key: SimpleNamespace(
            translate_text=lambda *_a, **_kw: (_ for _ in ()).throw(FakeQuotaExceeded("quota exceeded"))
        ),
        QuotaExceededException=FakeQuotaExceeded,
        AuthorizationException=type("FakeAuth", (Exception,), {}),
        Language=SimpleNamespace(remove_regional_variant=lambda s: s),
    )
    monkeypatch.setitem(__import__("sys").modules, "deepl", fake_deepl_all_exhausted)
    try:
        pooled.translate("fail", "JA", "EN")
        raise AssertionError("Expected TranslationError when all DeepL accounts are exhausted")
    except TranslationError as exc:
        assert "All configured DeepL accounts" in str(exc)

    # Single-profile DeepLOfficialBackend with auto_switch_quota=True fails over to k2.
    deepl_mod._USAGE_CACHE.clear()
    monkeypatch.setitem(__import__("sys").modules, "deepl", fake_deepl)
    single_failover = DeepLOfficialBackend(
        api_key="k1",
        name="Primary",
        fallback_accounts=[("Acc2", "k2")],
        auto_switch_quota=True,
    )
    assert single_failover.translate("test", "JA", "EN") == "k2:test"


def test_controller_discovers_argos_libre_deepl_profiles(monkeypatch) -> None:
    from screen_translate.core.translation import argos_backend
    from screen_translate.ui.controller import AppController

    monkeypatch.setattr(
        "screen_translate.ui.controller.get_all_translators_backends",
        lambda proxies=None: [],
    )
    monkeypatch.setattr(argos_backend, "argos_runtime_ready", lambda _dir="": True)
    fake_deepl = SimpleNamespace(DeepLClient=lambda k: SimpleNamespace())
    monkeypatch.setitem(__import__("sys").modules, "deepl", fake_deepl)

    snapshot = {
        "argos_profiles": [
            {"name": "Argos JA-EN", "package_dir": "/argos_jp", "runtime_directory": ""},
            {"name": "Argos ZH-EN", "package_dir": "/argos_zh", "runtime_directory": ""},
        ],
        "libre_profiles": [
            {"name": "Libre Local", "use_local": True, "local_port": "5001"},
            {"name": "Libre Cloud", "use_local": False, "host": "libre.example", "use_https": True},
        ],
        "deepl_profiles": [
            {"name": "DeepL Free 1", "api_key": "k1:fx", "enabled": True},
            {"name": "DeepL Free 2", "api_key": "k2:fx", "enabled": True},
        ],
        "deepl_account_mode": "chain",
        "deepl_auto_switch_quota": True,
        "openrouter_profiles": [],
        "openai_compatible_profiles": [],
        "openrouter_api_key": "",
        "openai_compatible_model": "",
        "translators_region": "EN",
        "proxy_collections": [],
        "proxy_assignments": {},
    }
    backends = AppController.discover_translation_backends_from_snapshot(snapshot)
    names = [b.name for b in backends]
    assert "Argos JA-EN" in names
    assert "Argos ZH-EN" in names
    assert "Libre Local" in names
    assert "Libre Cloud" in names
    assert "DeepL (official · Chain)" in names
    assert "DeepL Free 1" in names
    assert "DeepL Free 2" in names
    assert "LibreTranslate" not in names
    assert "DeepL (official)" not in names


def test_translation_sections_profile_crud_smoke(app, monkeypatch, tmp_path) -> None:
    from PyQt6.QtWidgets import QFormLayout, QGroupBox, QWidget

    from screen_translate.ui.pages.settings.translation_sections.argos import build_argos_section
    from screen_translate.ui.pages.settings.translation_sections.deepl import build_deepl_section
    from screen_translate.ui.pages.settings.translation_sections.libre import build_libre_section

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(
        "screen_translate.core.translation.argos_backend.argos_runtime_ready",
        lambda _dir="": False,
    )
    settings = SettingsManager()

    class _FakeDialog(QWidget):
        def __init__(self) -> None:
            super().__init__()
            self.s = settings
            self.controller = SimpleNamespace(
                settings=settings,
                _backends={},
                reload_translation_backends=lambda **_kw: None,
                is_local_libretranslate_running=lambda: False,
                local_libretranslate_endpoint=lambda: "http://127.0.0.1:5000",
                ensure_local_libretranslate_server_started=lambda: False,
                stop_local_libretranslate_server=lambda: None,
                invalidate_translation_backend_languages=lambda _name: None,
            )

        def _group_form(self, title: str) -> tuple[QGroupBox, QFormLayout]:
            box = QGroupBox(title)
            form = QFormLayout(box)
            return box, form

    dialog = _FakeDialog()
    try:
        deepl_w = build_deepl_section(dialog)
        dialog._deepl_profile_bar.btn_add.click()
        dialog._deepl_profile_bar.ed_name.setText("DeepL Alt")
        dialog._deepl_profile_bar._on_name_editing_finished()
        assert [p["name"] for p in settings.get("deepl_profiles")] == ["DeepL Alt"]
        dialog._deepl_key.setText("secret:fx")
        dialog._deepl_key.editingFinished.emit()
        assert settings.get("deepl_profiles")[0]["api_key"] == "secret:fx"
        dialog._deepl_profile_bar.btn_delete.click()
        assert settings.get("deepl_profiles") == []
        deepl_w.deleteLater()

        libre_w = build_libre_section(dialog)
        dialog._libre_profile_bar.btn_add.click()
        dialog._libre_profile_bar.ed_name.setText("Team Libre")
        dialog._libre_profile_bar._on_name_editing_finished()
        assert [p["name"] for p in settings.get("libre_profiles")] == ["Team Libre"]
        dialog._libre_profile_bar.btn_delete.click()
        assert settings.get("libre_profiles") == []
        libre_w.deleteLater()

        argos_w = build_argos_section(dialog)
        dialog._argos_profile_bar.btn_add.click()
        dialog._argos_profile_bar.ed_name.setText("Argos Custom")
        dialog._argos_profile_bar._on_name_editing_finished()
        assert [p["name"] for p in settings.get("argos_profiles")] == ["Argos Custom"]
        dialog._argos_profile_bar.btn_delete.click()
        assert settings.get("argos_profiles") == []
        argos_w.deleteLater()
    finally:
        dialog.deleteLater()
        app.processEvents()


def test_translators_options_schema_filtering_and_forwarding(monkeypatch) -> None:
    from screen_translate.core.translation import translators_backend as ts_mod

    global_opts = {
        "http_client": "httpx",
        "timeout": 12.5,
        "sleep_seconds": 0.5,
        "if_use_preacceleration": True,
        "if_ignore_limit_of_length": True,
        "limit_of_length": 50000,
        "update_session_after_freq": 200,
        "update_session_after_seconds": 600,
    }
    provider_opts = {
        "google": {
            "http_client": "requests",
            "timeout": 8.0,
            "if_use_cn_host": True,
            "reset_host_url": "https://translate.google.co.jp",
            "if_check_reset_host_url": False,
        },
        "lingvanex": {"lingvanex_mode": "B2B"},
        "myMemory": {"myMemory_mode": "api"},
        "baidu": {"professional_field": "medicine", "if_use_cn_host": True},
    }

    g_kwargs = ts_mod.build_translators_call_kwargs("google", global_opts, provider_opts)
    assert g_kwargs["http_client"] == "requests"
    assert g_kwargs["timeout"] == 8.0
    assert g_kwargs["if_use_cn_host"] is True
    assert g_kwargs["reset_host_url"] == "https://translate.google.co.jp"
    assert g_kwargs["if_check_reset_host_url"] is False
    assert g_kwargs["if_use_preacceleration"] is True
    assert g_kwargs["limit_of_length"] == 50000

    b_kwargs = ts_mod.build_translators_call_kwargs("baidu", global_opts, provider_opts)
    assert b_kwargs["http_client"] == "httpx"
    assert b_kwargs["timeout"] == 12.5
    assert b_kwargs["professional_field"] == "medicine"
    assert "if_use_cn_host" not in b_kwargs

    l_kwargs = ts_mod.build_translators_call_kwargs("lingvanex", {}, provider_opts)
    assert l_kwargs == {"lingvanex_mode": "B2B"}

    m_kwargs = ts_mod.build_translators_call_kwargs("myMemory", {}, provider_opts)
    assert m_kwargs == {"myMemory_mode": "api"}

    captured: list[dict[str, object]] = []
    fake_ts = SimpleNamespace(
        translate_text=lambda **kw: (captured.append(dict(kw)), "ok")[1],
    )
    monkeypatch.setattr(ts_mod, "_import_translators", lambda: fake_ts)
    backend = ts_mod.TranslatorsBackend("google", options=g_kwargs)
    assert backend.translate("hi", "en", "ja") == "ok"
    assert captured[0]["http_client"] == "requests"
    assert captured[0]["reset_host_url"] == "https://translate.google.co.jp"


def test_translators_settings_ui_saves_global_and_provider_options(app, monkeypatch, tmp_path) -> None:
    from PyQt6.QtWidgets import QFormLayout, QGroupBox, QWidget
    from qfluentwidgets import CheckBox, ComboBox, DoubleSpinBox, PushButton

    from screen_translate.ui.pages.settings.translation_sections.translators import (
        build_translators_section,
    )

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    settings = SettingsManager()

    class _FakeDialog(QWidget):
        def __init__(self) -> None:
            super().__init__()
            self.s = settings
            self.controller = SimpleNamespace(
                settings=settings,
                reload_translation_backends=lambda **_kw: None,
            )

        def _group_form(self, title: str) -> tuple[QGroupBox, QFormLayout]:
            box = QGroupBox(title)
            form = QFormLayout(box)
            return box, form

    dialog = _FakeDialog()
    try:
        section = build_translators_section(dialog)
        cidx = dialog._cb_translators_http_client.findData("httpx")
        dialog._cb_translators_http_client.setCurrentIndex(cidx)
        assert settings.get("translators_http_client") == "httpx"

        dialog._chk_translators_preaccel.setChecked(True)
        assert settings.get("translators_if_use_preacceleration") is True

        pidx = dialog._cb_translators_provider.findData("google")
        dialog._cb_translators_provider.setCurrentIndex(pidx)
        app.processEvents()
        cn_chk = section.findChild(CheckBox, "translators_prov_google_if_use_cn_host")
        assert cn_chk is not None
        cn_chk.setChecked(True)
        assert settings.get("translators_provider_options")["google"]["if_use_cn_host"] is True

        # Timeout override can be set and reverted to inherit global via 0.0 or 'Use global' button
        sp_to = section.findChild(DoubleSpinBox, "translators_prov_google_timeout")
        btn_to_reset = section.findChild(PushButton, "translators_prov_google_timeout_reset")
        assert sp_to is not None and btn_to_reset is not None
        assert not btn_to_reset.isEnabled()
        sp_to.setValue(15.0)
        sp_to.editingFinished.emit()
        assert settings.get("translators_provider_options")["google"]["timeout"] == 15.0
        assert btn_to_reset.isEnabled()

        sp_to.setValue(0.0)
        sp_to.editingFinished.emit()
        assert "timeout" not in settings.get("translators_provider_options").get("google", {})
        assert not btn_to_reset.isEnabled()

        sp_to.setValue(22.0)
        sp_to.editingFinished.emit()
        assert settings.get("translators_provider_options")["google"]["timeout"] == 22.0
        btn_to_reset.click()
        assert sp_to.value() == 0.0
        assert "timeout" not in settings.get("translators_provider_options").get("google", {})
        assert not btn_to_reset.isEnabled()

        bidx = dialog._cb_translators_provider.findData("lingvanex")
        dialog._cb_translators_provider.setCurrentIndex(bidx)
        app.processEvents()
        mode_cb = section.findChild(ComboBox, "translators_prov_lingvanex_lingvanex_mode")
        assert mode_cb is not None
        mode_cb.setCurrentIndex(mode_cb.findData("B2B"))
        assert settings.get("translators_provider_options")["lingvanex"]["lingvanex_mode"] == "B2B"
        section.deleteLater()
    finally:
        dialog.deleteLater()
        app.processEvents()
