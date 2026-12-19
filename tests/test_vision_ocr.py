"""Image protocol, readiness, snapshots and direct-translation integration."""

import base64
import io
import threading
import time
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests
from PIL import Image

from screen_translate.config import settings as settings_module
from screen_translate.config.settings import SettingsManager
from screen_translate.core.ocr.base import OCRError
from screen_translate.core.ocr.catalog import VISION_ENGINE
from screen_translate.core.ocr.vision import ImageTranslation, VisionConfig, VisionTranslator
from screen_translate.core.translation.base import TranslationError
from screen_translate.ui.controller import AppController
from screen_translate.ui.ocr_controller import OCRController


def completion(text):
    return Mock(json=lambda: {"choices": [{"message": {"content": text}}]})


def test_image_payload_resizes_without_mutating_capture(monkeypatch):
    post = Mock(return_value=completion("こんにちは"))
    monkeypatch.setattr(requests, "post", post)
    original = Image.new("RGBA", (2400, 1200), "white")
    config = VisionConfig(base_url="https://connector.test/prefix/v1", model="vision-model", api_key="secret",
                          max_image_size=1200, proxy_https="http://proxy.test:8080")
    assert VisionTranslator(config).translate(original, "auto", "ja", threading.Event()) == "こんにちは"
    assert original.size == (2400, 1200) and original.mode == "RGBA"
    args, kwargs = post.call_args
    assert args[0] == "https://connector.test/prefix/v1/chat/completions"
    assert kwargs["headers"]["Authorization"] == "Bearer secret"
    assert kwargs["proxies"] == {"https": "http://proxy.test:8080"}
    payload = kwargs["json"]
    assert payload["model"] == "vision-model" and payload["stream"] is False
    text_part, image_part = payload["messages"][0]["content"]
    assert "Japanese" in text_part["text"] and "Auto Detect" in text_part["text"]
    assert "{{" not in text_part["text"]
    prefix, encoded = image_part["image_url"]["url"].split(",", 1)
    assert prefix == "data:image/png;base64"
    decoded = Image.open(io.BytesIO(base64.b64decode(encoded)))
    assert decoded.size == (1200, 600) and decoded.mode == "RGB"


@pytest.mark.parametrize("result,passes", [("AAAAAA", True), ("I cannot see images", False)])
def test_readiness_requires_reading_an_actual_image(monkeypatch, result, passes):
    monkeypatch.setattr("screen_translate.core.ocr.vision.secrets.choice", lambda _alphabet: "A")
    post = Mock(return_value=completion(result))
    monkeypatch.setattr(requests, "post", post)
    translator = VisionTranslator(VisionConfig(model="vision-model"))
    if passes:
        assert translator.test_connection(threading.Event()) == translator.config.fingerprint()
    else:
        with pytest.raises(OCRError, match="did not read"):
            translator.test_connection(threading.Event())
    content = post.call_args.kwargs["json"]["messages"][0]["content"]
    assert "AAAAAA" not in content[0]["text"]
    assert content[1]["type"] == "image_url"


def test_cancellation_discards_a_completed_image_request(monkeypatch):
    cancel = threading.Event()
    def post(*_args, **_kwargs):
        cancel.set()
        return completion("late result")
    monkeypatch.setattr(requests, "post", post)
    with pytest.raises(OCRError, match="cancelled"):
        VisionTranslator(VisionConfig(model="vision")).translate(Image.new("RGB", (10, 10)), "en", "ja", cancel)


def test_http_errors_do_not_expose_image_or_credentials(monkeypatch):
    monkeypatch.setattr(requests, "post", Mock(side_effect=requests.ConnectionError("secret image contents")))
    with pytest.raises(TranslationError) as error:
        VisionTranslator(VisionConfig(model="vision", api_key="secret-key")).test_connection(threading.Event())
    assert "secret" not in str(error.value)


@pytest.fixture
def controller(app, monkeypatch, tmp_path):
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda self: None)
    controller = AppController(SettingsManager())
    controller.settings.set("vision_model", "vision-model")
    yield controller
    controller.ocr.cancel()
    controller.ocr.pool.waitForDone(2000)
    controller.ocr._closed = True
    controller.deleteLater()
    app.processEvents()


def wait_for_job(service, app):
    deadline = time.monotonic() + 3
    while service.busy and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)
    assert not service.busy


def test_vision_setup_is_off_thread_and_persists_only_tested_configuration(controller, app, monkeypatch):
    main_thread = threading.get_ident()
    tested = []
    def test_connection(instance, _cancel):
        tested.append(threading.get_ident())
        return instance.config.fingerprint()
    monkeypatch.setattr(VisionTranslator, "test_connection", test_connection)
    service = controller.ocr
    assert not service.is_ready(VISION_ENGINE)
    assert service.test_vision()
    assert service.busy
    wait_for_job(service, app)
    assert tested and tested[0] != main_thread
    assert service.is_ready(VISION_ENGINE)
    assert SettingsManager().get("vision_verified_config") == service.vision_config().fingerprint()
    controller.set_active_ocr_backend(VISION_ENGINE)
    controller.settings.set("sourceLang", "unsupported-local-ocr-language")
    assert controller.capture_unavailable_reason() == ""
    controller.settings.set("vision_model", "changed-model")
    assert controller.capture_unavailable_reason()
    assert VISION_ENGINE not in service.ready_engines()


def test_stale_image_test_cannot_verify_new_configuration(controller):
    service = controller.ocr
    old = service.vision_config().fingerprint()
    controller.settings.set("vision_api_key", "new-key")
    service._finished(VISION_ENGINE, "test", old, "")
    assert not service.is_ready(VISION_ENGINE)


def test_failed_test_invalidates_previous_readiness(controller, app, monkeypatch):
    service = controller.ocr
    controller.settings.set("vision_verified_config", service.vision_config().fingerprint())
    monkeypatch.setattr(VisionTranslator, "test_connection", Mock(side_effect=OCRError("unsupported")))
    service.test_vision()
    wait_for_job(service, app)
    assert not service.is_ready(VISION_ENGINE)


def test_image_history_uses_request_context_and_never_retranslates(controller, monkeypatch):
    import screen_translate.ui.controller as module
    controller.settings.set("auto_copy_translated", True)
    controller.settings.set("targetLang", "fr")
    controller._pending_history_query = "typed text in flight"
    controller._pending_ocr_run_id = "other run"
    controller.run_translation = Mock()
    append = Mock(return_value=SimpleNamespace(id="entry"))
    monkeypatch.setattr(module, "append_history", append)
    monkeypatch.setattr(module, "list_ocr_images_for_run", Mock(return_value=[SimpleNamespace(tag="ocr", path="image.png")]))
    link = Mock()
    monkeypatch.setattr(module, "link_history_to_ocr_run", link)
    copy = Mock()
    monkeypatch.setattr(module.pyperclip, "copy", copy)
    results, queries = [], []
    controller.translation_completed.connect(results.append)
    controller.ocr_completed.connect(queries.append)
    controller._on_image_translated(ImageTranslation("translated screenshot", "auto", "ja", "vision-model", "image-run"))
    assert results == ["translated screenshot"] and queries == [""]
    assert append.call_args.args[0]["to"] == "ja"
    assert append.call_args.args[0]["engine"] == "LLM vision: vision-model"
    assert append.call_args.args[0]["query"] == ""
    assert append.call_args.args[0]["ocr_image_paths"] == ["image.png"]
    link.assert_called_once_with("image-run", "entry")
    copy.assert_called_once_with("translated screenshot")
    controller.run_translation.assert_not_called()
    assert controller._pending_history_query == "typed text in flight"
    assert controller._pending_ocr_run_id == "other run"


def test_capture_routes_to_vision_even_without_text_translation(controller):
    service = controller.ocr
    controller.settings.set("vision_verified_config", service.vision_config().fingerprint())
    controller.set_active_ocr_backend(VISION_ENGINE)
    controller.set_active_backend("None")
    service.translate_image = Mock(return_value=True)
    service.recognize = Mock()
    image = Image.new("RGB", (20, 20))
    controller.run_ocr(image, "run")
    service.translate_image.assert_called_once_with(image, "auto", "en", "run")
    service.recognize.assert_not_called()


def test_image_capture_runs_off_thread_and_keeps_original_request(controller, app, monkeypatch):
    service = controller.ocr
    controller.settings.set("vision_verified_config", service.vision_config().fingerprint())
    controller.set_active_ocr_backend(VISION_ENGINE)
    controller.settings.set("targetLang", "ja")
    controller.settings.set("save_history", False)
    controller.settings.set("save_cropped_image", True)
    main_thread = threading.get_ident()
    started, release = threading.Event(), threading.Event()
    observed, results, completed = [], [], []
    saved = Mock()
    monkeypatch.setattr("screen_translate.ui.screen_capture.save_cropped_image", saved)

    def translate(instance, _image, source, target, _cancel):
        observed.append((threading.get_ident(), instance.config.model, source, target))
        started.set()
        assert release.wait(2)
        return "direct translation"

    monkeypatch.setattr(VisionTranslator, "translate", translate)
    service.image_translated.connect(results.append)
    controller.translation_completed.connect(completed.append)
    controller.run_translation = Mock()
    controller.run_ocr(Image.new("RGB", (40, 40)), "capture-run")
    try:
        assert started.wait(1)
        controller.settings.set("vision_model", "new-model")
        controller.settings.set("targetLang", "fr")
    finally:
        release.set()
    wait_for_job(service, app)
    assert observed == [(observed[0][0], "vision-model", "auto", "ja")]
    assert observed[0][0] != main_thread
    assert results == [ImageTranslation("direct translation", "auto", "ja", "vision-model", "capture-run")]
    assert completed == ["direct translation"]
    assert saved.call_args.kwargs["run_id"] == "capture-run"
    controller.run_translation.assert_not_called()


@pytest.mark.parametrize("fails", [False, True])
def test_uv_bootstrap_precedes_runtime_setup_in_worker(controller, app, monkeypatch, fails):
    import screen_translate.ui.ocr_controller as module

    service = controller.ocr
    service.refresh = Mock()
    main_thread = threading.get_ident()
    calls, finished = [], []
    def bootstrap(_cancel, _progress):
        calls.append(("uv", threading.get_ident()))
        if fails:
            raise OCRError("uv download failed")
    def runtime(_engine, _cancel, _progress):
        calls.append(("runtime", threading.get_ident()))
    monkeypatch.setattr(module, "install_uv", bootstrap)
    monkeypatch.setattr(module, "install_runtime", runtime)
    service.operation_finished.connect(lambda *args: finished.append(args))
    assert service.install("EasyOCR", allow_uv_install=True)
    wait_for_job(service, app)
    assert [name for name, _thread in calls] == (["uv"] if fails else ["uv", "runtime"])
    assert all(identity != main_thread for _name, identity in calls)
    assert bool(finished[0][2]) == fails


def test_vision_settings_copy_and_edit_invalidate_readiness(controller, app, monkeypatch):
    from screen_translate.ui.pages.settings import vision as vision_settings
    from screen_translate.ui.pages.settings.vision import VisionSettings

    monkeypatch.setattr(vision_settings, "confirm_action", lambda *a, **kw: True)
    controller.settings.set("openrouter_base_url", "https://openrouter.ai/api/v1")
    controller.settings.set("openrouter_api_key", "test-key")
    page = VisionSettings(SimpleNamespace(controller=controller, s=controller.settings))
    try:
        page.apply_openrouter_free_preset()
        assert page.fields["model"].text() == "openrouter/free"
        assert controller.settings.get("vision_api_key") == "test-key"
        assert page.test_button.isEnabled()
        controller.settings.set("vision_verified_config", controller.ocr.vision_config().fingerprint())
        assert controller.ocr.is_ready(VISION_ENGINE)
        page.fields["model"].setText("different-model")
        page.fields["model"].editingFinished.emit()
        assert not controller.ocr.is_ready(VISION_ENGINE)
        assert page.resize_large_images.isChecked() is True
        assert page.spins["max_image_size"].isEnabled() is True
        page.resize_large_images.setChecked(False)
        assert controller.settings.get("vision_resize_large_images") is False
        assert page.spins["max_image_size"].isEnabled() is False
        assert controller.ocr.vision_config().resize_large_images is False
        page.prompt.setPlainText("missing target placeholder")
        page.flush_pending_saves()
        assert not page.test_button.isEnabled()
        assert "{{target_language}}" in page.status.text()
    finally:
        page.deleteLater()
        app.processEvents()


def test_request_failure_disables_vision_until_retested(controller):
    controller.settings.set("vision_verified_config", controller.ocr.vision_config().fingerprint())
    controller._show_critical = Mock()
    controller._pending_ocr_run_id = "another request"
    controller.ocr._finished(VISION_ENGINE, "translate_image", None, "Connection unavailable")
    assert not controller.ocr.is_ready(VISION_ENGINE)
    assert controller._pending_ocr_run_id == "another request"


def test_image_payload_respects_resize_toggle(monkeypatch):
    post = Mock(return_value=completion("ok"))
    monkeypatch.setattr(requests, "post", post)
    original = Image.new("RGB", (2400, 1200), "white")
    config = VisionConfig(base_url="https://connector.test/v1", model="vision-model",
                          max_image_size=1200, resize_large_images=False)
    assert VisionTranslator(config).translate(original, "auto", "ja", threading.Event()) == "ok"
    image_part = post.call_args.kwargs["json"]["messages"][0]["content"][1]
    _, encoded = image_part["image_url"]["url"].split(",", 1)
    decoded = Image.open(io.BytesIO(base64.b64decode(encoded)))
    assert decoded.size == (2400, 1200) and decoded.mode == "RGB"


def test_fingerprint_changes_with_every_connection_and_prompt_option():
    config = VisionConfig(model="vision")
    for field, value in (("base_url", "http://other.test/v1"), ("api_key", "other"), ("model", "other"),
                         ("timeout", 30), ("max_image_size", 1000), ("resize_large_images", False),
                         ("prompt", "{{target_language}}"), ("proxy_http", "proxy"),
                         ("proxy_https", "proxy"), ("no_proxy", "localhost")):
        assert replace(config, **{field: value}).fingerprint() != config.fingerprint()
