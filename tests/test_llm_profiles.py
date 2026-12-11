"""Tests for multi-model LLM Vision, OpenRouter, and OpenAI-compatible profiles."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

from PyQt6.QtWidgets import QFormLayout, QGroupBox, QLineEdit, QSpinBox

from screen_translate.config import llm_profiles
from screen_translate.config import settings as settings_module
from screen_translate.config.settings import DEFAULTS, SettingsManager
from screen_translate.core.ocr.catalog import OCR_ENGINES, VISION_ENGINE


def test_profile_normalization_reserved_and_unique_names() -> None:
    assert DEFAULTS["vision_profiles"] == []
    assert DEFAULTS["openrouter_profiles"] == []
    assert DEFAULTS["openai_compatible_profiles"] == []

    existing = [{"id": "1", "name": "GPT-4o"}]
    assert (
        llm_profiles.unique_profile_name(
            "gpt-4o", existing, reserved=llm_profiles.RESERVED_TRANSLATION_NAMES
        )
        == "gpt-4o (2)"
    )
    assert (
        llm_profiles.unique_profile_name(
            "OpenRouter", existing, reserved=llm_profiles.RESERVED_TRANSLATION_NAMES
        )
        == "OpenRouter (2)"
    )

    v_profiles = llm_profiles.normalize_vision_profiles(
        [
            {"name": "LLM vision", "model": "skip-reserved"},
            {"name": "", "model": "skip-empty"},
            {"name": "Claude Vision", "base_url": "https://openrouter.ai/api/v1", "model": "anthropic/claude"},
            {"name": "claude vision", "model": "skip-duplicate"},
        ]
    )
    assert len(v_profiles) == 1
    assert v_profiles[0]["name"] == "Claude Vision"
    assert v_profiles[0]["model"] == "anthropic/claude"

    or_profiles = llm_profiles.normalize_openrouter_profiles(
        [
            {"name": "OpenRouter", "model": "skip-reserved"},
            {"name": "DeepSeek R1", "model": "deepseek/deepseek-r1", "api_key": "k1"},
        ]
    )
    assert [p["name"] for p in or_profiles] == ["DeepSeek R1"]

    oai_profiles = llm_profiles.normalize_openai_compatible_profiles(
        [
            {"name": "OpenAI-compatible", "model": "skip-reserved"},
            {"name": "Local Qwen", "model": "qwen2.5", "base_url": "http://127.0.0.1:1234/v1"},
        ]
    )
    assert [p["name"] for p in oai_profiles] == ["Local Qwen"]


def test_translation_controller_exposes_profile_names_instead_of_generic(monkeypatch) -> None:
    from screen_translate.ui.controller import AppController

    monkeypatch.setattr("screen_translate.ui.controller.get_all_translators_backends", lambda **_kw: [])
    monkeypatch.setattr("screen_translate.ui.controller.load_argos_backend", lambda **_kw: None)
    monkeypatch.setattr("screen_translate.ui.controller.load_libretranslate_backend", lambda **_kw: Mock(name="LibreTranslate"))
    monkeypatch.setattr("screen_translate.ui.controller.load_deepl_official_backend", lambda **_kw: None)

    # Empty profiles -> falls back to generic OpenRouter & OpenAI-compatible
    backends_default = AppController.discover_translation_backends_from_snapshot(dict(DEFAULTS))
    names_default = [b.name for b in backends_default]
    assert "OpenRouter" in names_default
    assert "OpenAI-compatible" in names_default

    # Configured profiles -> replaces generic entries with profile names
    snapshot_prof = {
        **DEFAULTS,
        "openrouter_profiles": [
            {"id": "or1", "name": "OR Claude", "model": "anthropic/claude-3.5-sonnet", "api_key": "sk-1"},
            {"id": "or2", "name": "OR Gemini", "model": "google/gemini-2.5-pro", "api_key": "sk-2"},
        ],
        "openai_compatible_profiles": [
            {"id": "oa1", "name": "LM Studio Qwen", "model": "qwen2.5-14b", "base_url": "http://127.0.0.1:1234/v1"},
        ],
    }
    backends_prof = AppController.discover_translation_backends_from_snapshot(snapshot_prof)
    names_prof = [b.name for b in backends_prof]
    assert "OpenRouter" not in names_prof
    assert "OpenAI-compatible" not in names_prof
    assert "OR Claude" in names_prof
    assert "OR Gemini" in names_prof
    assert "LM Studio Qwen" in names_prof


def test_ocr_controller_exposes_vision_profiles_and_per_profile_verification(app, monkeypatch, tmp_path) -> None:
    from screen_translate.ui.ocr_controller import OCRController

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    settings = SettingsManager()
    ctrl = OCRController(settings)
    try:
        assert ctrl.available_engines() == list(OCR_ENGINES)

        cfg1_fp = {
            "id": "v1",
            "name": "GPT-4o Vision",
            "base_url": "https://api.openai.com/v1",
            "api_key": "sk-a",
            "model": "gpt-4o",
            "timeout": 120,
            "max_image_size": 2048,
            "prompt": "",
            "verified_config": "",
        }
        cfg2_fp = {
            "id": "v2",
            "name": "Qwen2.5-VL Local",
            "base_url": "http://127.0.0.1:1234/v1",
            "api_key": "",
            "model": "qwen2.5-vl-7b",
            "timeout": 90,
            "max_image_size": 1600,
            "prompt": "",
            "verified_config": "",
        }
        settings.set("vision_profiles", [cfg1_fp, cfg2_fp])

        avail = ctrl.available_engines()
        assert VISION_ENGINE not in avail
        assert avail[-2:] == ["GPT-4o Vision", "Qwen2.5-VL Local"]
        assert ctrl.is_vision_engine("GPT-4o Vision") is True
        assert ctrl.is_vision_engine("Qwen2.5-VL Local") is True
        assert ctrl.vision_config("Qwen2.5-VL Local").model == "qwen2.5-vl-7b"

        # Mark only GPT-4o Vision verified
        fp1 = ctrl.vision_config("GPT-4o Vision").fingerprint()
        ctrl._set_vision_verified_fingerprint("GPT-4o Vision", fp1)
        assert ctrl.is_ready("GPT-4o Vision") is True
        assert ctrl.is_ready("Qwen2.5-VL Local") is False
        assert "GPT-4o Vision" in ctrl.ready_engines()
        assert "Qwen2.5-VL Local" not in ctrl.ready_engines()
    finally:
        ctrl._closed = True
        ctrl.deleteLater()
        app.processEvents()


def test_settings_sections_profile_crud(app, monkeypatch, tmp_path) -> None:
    from screen_translate.ui.ocr_controller import OCRController
    from screen_translate.ui.pages.settings.translation_sections.openai_compatible import (
        build_openai_compatible_section,
    )
    from screen_translate.ui.pages.settings.translation_sections.openrouter import (
        build_openrouter_section,
    )
    from screen_translate.ui.pages.settings.vision import VisionSettings

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    settings = SettingsManager()
    ocr_ctrl = OCRController(settings)

    reloaded: list[bool] = []

    class _FakeDialog:
        def __init__(self) -> None:
            self.s = settings
            self.controller = SimpleNamespace(
                ocr=ocr_ctrl,
                _backends={},
                reload_translation_backends=lambda: reloaded.append(True),
                set_active_ocr_backend=lambda _n: None,
            )

        def _group_form(self, title: str):
            box = QGroupBox(title)
            form = QFormLayout(box)
            return box, form

    fake_dialog = _FakeDialog()

    # 1. VisionSettings profile Add -> Rename -> Duplicate -> Delete
    vision = VisionSettings(fake_dialog)
    try:
        vision.fields["model"].setText("initial-vl")
        vision.profile_bar.btn_add.click()
        app.processEvents()
        v_rows = llm_profiles.vision_profiles_from_settings(settings)
        assert len(v_rows) == 1
        assert v_rows[0]["model"] == "initial-vl"

        vision.profile_bar.ed_name.setText("My VLM")
        vision.profile_bar._on_name_editing_finished()
        assert llm_profiles.vision_profile_names(settings) == ["My VLM"]

        vision.profile_bar.btn_duplicate.click()
        assert len(llm_profiles.vision_profile_names(settings)) == 2

        vision.profile_bar.btn_delete.click()
        assert len(llm_profiles.vision_profile_names(settings)) == 1
    finally:
        vision.close()
        vision.deleteLater()
        app.processEvents()

    # 2. OpenRouter profile Add -> Rename -> Edit field
    or_page = build_openrouter_section(fake_dialog)  # type: ignore[arg-type]
    try:
        fake_dialog._openrouter_model.setText("openai/gpt-4o-mini")
        fake_dialog._openrouter_profile_bar.btn_add.click()
        fake_dialog._openrouter_profile_bar.ed_name.setText("OR Mini")
        fake_dialog._openrouter_profile_bar._on_name_editing_finished()
        or_rows = llm_profiles.normalize_openrouter_profiles(settings.get("openrouter_profiles", []))
        assert [r["name"] for r in or_rows] == ["OR Mini"]
        assert or_rows[0]["model"] == "openai/gpt-4o-mini"
    finally:
        or_page.close()
        or_page.deleteLater()
        app.processEvents()

    # 3. OpenAI-compatible profile Add -> Edit field -> Delete
    oai_page = build_openai_compatible_section(fake_dialog)  # type: ignore[arg-type]
    try:
        model_edit = oai_page.findChild(QLineEdit, "openai_compatible_model")
        timeout_spin = oai_page.findChild(QSpinBox, "openai_compatible_timeout")
        assert model_edit is not None and timeout_spin is not None
        model_edit.setText("local-llama3")
        fake_dialog._openai_profile_bar.btn_add.click()
        timeout_spin.setValue(95)
        timeout_spin.editingFinished.emit()
        oai_rows = llm_profiles.normalize_openai_compatible_profiles(
            settings.get("openai_compatible_profiles", [])
        )
        assert len(oai_rows) == 1
        assert oai_rows[0]["model"] == "local-llama3"
        assert oai_rows[0]["timeout"] == 95
        fake_dialog._openai_profile_bar.btn_delete.click()
        assert llm_profiles.normalize_openai_compatible_profiles(
            settings.get("openai_compatible_profiles", [])
        ) == []
    finally:
        oai_page.close()
        oai_page.deleteLater()
        ocr_ctrl._closed = True
        ocr_ctrl.deleteLater()
        app.processEvents()


def test_reload_plain_text_edit_skips_commit_when_unmodified(app, monkeypatch, tmp_path) -> None:
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QFocusEvent

    from screen_translate.ui.pages.settings.translation_sections.openrouter import _ReloadPlainTextEdit

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    settings = SettingsManager()
    dialog = SimpleNamespace(s=settings)
    commits: list[bool] = []
    editor = _ReloadPlainTextEdit(
        dialog,  # type: ignore[arg-type]
        "openrouter_system_prompt_template",
        on_commit=lambda: commits.append(True),
    )
    try:
        editor.setPlainText("Loaded programmatically")
        editor.mark_clean()
        editor.focusOutEvent(QFocusEvent(QFocusEvent.Type.FocusOut, Qt.FocusReason.MouseFocusReason))
        assert commits == []

        # Actual user edit triggers commit once on focusOut
        editor.setPlainText("Edited prompt")
        editor.focusOutEvent(QFocusEvent(QFocusEvent.Type.FocusOut, Qt.FocusReason.MouseFocusReason))
        assert commits == [True]

        # Second focusOut without further edit does not re-commit
        editor.focusOutEvent(QFocusEvent(QFocusEvent.Type.FocusOut, Qt.FocusReason.MouseFocusReason))
        assert commits == [True]
    finally:
        editor.close()
        editor.deleteLater()
        app.processEvents()


def test_controller_reload_translation_backends_is_debounced(app, monkeypatch, tmp_path) -> None:
    from PyQt6.QtTest import QTest

    from screen_translate.ui.controller import AppController
    from screen_translate.ui.ocr_controller import OCRController

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda self: None)
    settings = SettingsManager()
    ctrl = AppController(settings)
    starts: list[bool] = []
    monkeypatch.setattr(ctrl, "_reconcile_local_libretranslate_server", lambda: None)
    monkeypatch.setattr(
        ctrl,
        "start_async_translation_backends_load",
        lambda *, queue_if_busy=False: starts.append(True),
    )
    try:
        ctrl.reload_translation_backends()
        ctrl.reload_translation_backends()
        ctrl.reload_translation_backends()
        assert starts == []
        QTest.qWait(550)
        app.processEvents()
        assert starts == [True]
    finally:
        ctrl.ocr._closed = True
        ctrl.deleteLater()
        app.processEvents()


def test_deepl_and_libre_backends_reuse_module_cache_across_reloads(monkeypatch) -> None:
    from screen_translate.core.translation import deepl_official_backend, libretranslate_backend

    deepl_official_backend._LANGUAGE_CACHE.clear()
    libretranslate_backend._LANGUAGE_CACHE.clear()

    # LibreTranslate preserves cached languages across new instances
    get_calls = 0

    def fake_get(*_a, **_kw):
        nonlocal get_calls
        get_calls += 1
        return SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: [{"code": "en", "targets": ["ja"]}, {"code": "ja", "targets": ["en"]}],
        )

    monkeypatch.setattr(libretranslate_backend.requests, "get", fake_get)
    cfg = libretranslate_backend.LibreTranslateConfig(host="127.0.0.1", port="5000", use_https=False)
    lt1 = libretranslate_backend.LibreTranslateBackend(cfg)
    assert lt1.has_cached_languages() is False
    assert lt1.available_languages() == ["auto", "en", "ja"]
    assert lt1.has_cached_languages() is True
    assert get_calls == 1

    lt2 = libretranslate_backend.LibreTranslateBackend(cfg)
    assert lt2.has_cached_languages() is True
    assert lt2.available_languages() == ["auto", "en", "ja"]
    assert get_calls == 1

    # DeepL official preserves cached API languages across new instances
    dl1 = deepl_official_backend.DeepLOfficialBackend(api_key="test-key-123")
    assert dl1.has_cached_languages() is False
    dl1._apply_api_languages(
        [SimpleNamespace(code="EN", name="English"), SimpleNamespace(code="JA", name="Japanese")],
        [SimpleNamespace(code="EN-US", name="English (American)"), SimpleNamespace(code="JA", name="Japanese")],
    )
    assert dl1.has_cached_languages() is True

    dl2 = deepl_official_backend.DeepLOfficialBackend(api_key="test-key-123")
    assert dl2.has_cached_languages() is True
    assert dl2.available_languages() == ["auto", "EN", "JA"]


def test_hidden_capture_and_quick_translate_defer_backend_refresh(app, monkeypatch, tmp_path) -> None:
    from PyQt6.QtCore import QObject, pyqtSignal

    from screen_translate.ui.windows.capture_window import CaptureWindow
    from screen_translate.ui.windows.quick_translate_popup import QuickTranslatePopup

    class _FakeSignals(QObject):
        translation_backends_reloaded = pyqtSignal()

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    settings = SettingsManager()
    sig = _FakeSignals()
    backend = SimpleNamespace(name="translators-google", available_languages=lambda: ["auto", "en", "ja"])
    ctrl = SimpleNamespace(
        settings=settings,
        _backends={"translators-google": backend},
        translation_backends_reloaded=sig.translation_backends_reloaded,
        active_backend_name=lambda: "translators-google",
        available_backend_names=lambda: ["translators-google"],
        set_active_backend=lambda _n: None,
        active_ocr_backend_name=lambda: "Tesseract",
        resolve_ocr_language_for_backend=lambda _e, c: c,
        capture_unavailable_reason=lambda: "",
        get_capture_region=lambda: None,
    )

    cap = CaptureWindow(ctrl)
    popup = QuickTranslatePopup(ctrl)
    cap_calls: list[bool] = []
    popup_calls: list[bool] = []
    monkeypatch.setattr(cap, "_refresh_engine_and_languages", lambda: cap_calls.append(True))
    monkeypatch.setattr(popup, "_refresh_engines_and_languages", lambda **_kw: popup_calls.append(True))
    try:
        assert not cap.isVisible() and not popup.isVisible()
        sig.translation_backends_reloaded.emit()
        assert cap_calls == []
        assert popup_calls == []
        assert cap._engines_dirty is True
        assert popup._engines_dirty is True

        cap.show()
        popup.show()
        app.processEvents()
        assert len(cap_calls) >= 1
        assert popup_calls == [True]
        assert cap._engines_dirty is False
        assert popup._engines_dirty is False
    finally:
        cap.close()
        cap.deleteLater()
        popup.close()
        popup.deleteLater()
        app.processEvents()


def test_prompt_editor_persistence_is_debounced(app, monkeypatch, tmp_path) -> None:
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QFocusEvent

    from screen_translate.ui.pages.settings.translation_sections.openrouter import _ReloadPlainTextEdit

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    settings = SettingsManager()
    writes: list[tuple[str, object]] = []
    orig_set = settings.set

    def tracked_set(key: str, val: object) -> None:
        writes.append((key, val))
        orig_set(key, val)

    monkeypatch.setattr(settings, "set", tracked_set)
    dialog = SimpleNamespace(s=settings)
    editor = _ReloadPlainTextEdit(
        dialog,  # type: ignore[arg-type]
        "openrouter_system_prompt_template",
        debounce_ms=250,
    )
    try:
        for ch in ("a", "ab", "abc", "abcd"):
            editor.setPlainText(ch)
        assert writes == []

        editor.focusOutEvent(QFocusEvent(QFocusEvent.Type.FocusOut, Qt.FocusReason.MouseFocusReason))
        assert writes == [("openrouter_system_prompt_template", "abcd")]
    finally:
        editor.close()
        editor.deleteLater()
        app.processEvents()


def test_vision_settings_typing_coalesces_writes_and_changed_signal(app, monkeypatch, tmp_path) -> None:
    from PyQt6.QtWidgets import QFormLayout, QGroupBox

    from screen_translate.ui.ocr_controller import OCRController
    from screen_translate.ui.pages.settings.vision import VisionSettings

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    settings = SettingsManager()
    ocr_ctrl = OCRController(settings)
    changed_count = 0

    def _on_changed(*_a: object) -> None:
        nonlocal changed_count
        changed_count += 1

    ocr_ctrl.changed.connect(_on_changed)

    class _FakeDialog:
        def __init__(self) -> None:
            self.s = settings
            self.controller = SimpleNamespace(ocr=ocr_ctrl)

        def _group_form(self, title: str):
            box = QGroupBox(title)
            form = QFormLayout(box)
            return box, form

    vision = VisionSettings(_FakeDialog())
    try:
        writes: list[str] = []
        orig_set = settings.set
        monkeypatch.setattr(
            settings,
            "set",
            lambda k, v: (writes.append(k), orig_set(k, v)),
        )
        changed_count = 0

        for txt in ("H", "He", "Hel", "Hell", "Hello"):
            vision.fields["model"].setText(txt)
            vision.prompt.setPlainText(f"Prompt {txt}")

        # Zero immediate writes or changed signals during typing
        assert writes == []
        assert changed_count == 0

        vision.flush_pending_saves()
        assert changed_count == 1
        assert settings.get("vision_model") == "Hello"
        assert settings.get("vision_prompt") == "Prompt Hello"
    finally:
        vision.close()
        vision.deleteLater()
        ocr_ctrl._closed = True
        ocr_ctrl.deleteLater()
        app.processEvents()
