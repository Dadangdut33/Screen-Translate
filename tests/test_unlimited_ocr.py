"""Tests for Baidu Unlimited OCR Works backend, parser, controller readiness, and UI."""

from __future__ import annotations

import threading
from types import SimpleNamespace
from unittest.mock import Mock

from PIL import Image
from PyQt6.QtCore import QEvent
from PyQt6.QtWidgets import QApplication

from screen_translate.config import settings as settings_module
from screen_translate.config.settings import SettingsManager
from screen_translate.core.ocr.catalog import OCR_ENGINES, UNLIMITED_OCR_ENGINE
from screen_translate.core.ocr.download_progress import DownloadProgress
from screen_translate.core.ocr.unlimited_ocr import (
    UnlimitedOCRBackend,
    UnlimitedOCRConfig,
    parse_unlimited_ocr_output,
)
from screen_translate.ui.controller import AppController
from screen_translate.ui.ocr_controller import OCRController
from screen_translate.ui.pages.settings.unlimited_ocr import UnlimitedOCRSettings


def test_unlimited_model_download_reports_files_separately_from_logs(monkeypatch, tmp_path):
    from screen_translate.core.ocr import unlimited_ocr

    monkeypatch.setattr(unlimited_ocr, "_call_uocr_ready", lambda *_args: True)
    monkeypatch.setattr(unlimited_ocr, "_call_uocr_dir", lambda *_args: tmp_path)
    monkeypatch.setattr(unlimited_ocr, "unlimited_ocr_hf_cache_directory", lambda *_args: tmp_path / "hf")

    def run(_command, _cancel, progress, **_kwargs):
        progress("SCREEN_TRANSLATE_HF_FILES 0 4")
        progress("SCREEN_TRANSLATE_HF_FILES 2 4")
        progress("Model cached")

    monkeypatch.setattr(unlimited_ocr, "run_command", run)
    logs: list[str] = []
    updates: list[DownloadProgress] = []
    unlimited_ocr.download_unlimited_ocr_model("mock/ocr", threading.Event(), logs.append, report=updates.append)

    assert updates == [DownloadProgress("mock/ocr", done, 4, "files") for done in (0, 2)]
    assert "Model cached" in logs
    assert not any(line.startswith("SCREEN_TRANSLATE_HF_FILES") for line in logs)


def test_unlimited_ocr_config_validation_and_endpoint_normalization():
    cfg = UnlimitedOCRConfig(base_url="http://127.0.0.1:10000", model="baidu/Unlimited-OCR-2")
    assert cfg.validation_error() == ""
    assert cfg.normalized_endpoint() == "http://127.0.0.1:10000/v1/chat/completions"

    cfg_v1 = UnlimitedOCRConfig(base_url="http://127.0.0.1:10000/v1/")
    assert cfg_v1.normalized_endpoint() == "http://127.0.0.1:10000/v1/chat/completions"

    bad = UnlimitedOCRConfig(base_url="ftp://invalid", model="baidu/Unlimited-OCR-2")
    assert bad.validation_error() != ""


def test_parse_unlimited_ocr_output_grounding_boxes_and_plain_fallback():
    raw_grounded = (
        "<PAGE><|ref|>Hello World<|/ref|><|det|>[[100, 200, 500, 300]]<|/det|>\n"
        "<|ref|>Second Line<|/ref|><|det|>[[100, 400, 600, 500]]<|/det|>"
    )
    text, blocks = parse_unlimited_ocr_output(raw_grounded, 1000, 1000)
    assert "Hello World" in text
    assert "Second Line" in text
    assert "<PAGE>" not in text
    assert "<|ref|>" not in text
    assert len(blocks) == 2
    assert blocks[0].text == "Hello World"
    assert blocks[0].x == 100 and blocks[0].y == 200
    assert blocks[0].width == 400 and blocks[0].height == 100

    # Unlimited-OCR-2 native <BLOCK>...<LEVEL1>[x1, y1, x2, y2]<FORK>text format
    block_raw = (
        "<BLOCK>title<LEVEL1>[112, 396, 852, 593]<FORK>Compose commits with AI\n"
        "<BLOCK>text<LEVEL2>[100, 620, 900, 720]<FORK>Second line → arrow"
    )
    b_text, b_blocks = parse_unlimited_ocr_output(block_raw, 1000, 1000)
    assert b_text == "Compose commits with AI\nSecond line → arrow"
    assert "<BLOCK>" not in b_text
    assert "<FORK>" not in b_text
    assert len(b_blocks) == 2
    assert b_blocks[0].text == "Compose commits with AI"
    assert b_blocks[0].x == 112 and b_blocks[0].y == 396
    assert b_blocks[1].text == "Second line → arrow"

    # Plain markdown output without grounding boxes falls back to a single full-image block
    plain_text, plain_blocks = parse_unlimited_ocr_output("<PAGE>Simple paragraph text", 400, 200)
    assert plain_text == "Simple paragraph text"
    assert len(plain_blocks) == 1
    assert plain_blocks[0].text == "Simple paragraph text"


def test_unlimited_ocr_server_inference_parses_openai_compatible_response(monkeypatch):
    fake_resp = Mock()
    fake_resp.raise_for_status = Mock()
    fake_resp.json.return_value = {
        "choices": [
            {
                "message": {
                    "content": "<PAGE>Extracted text from Unlimited OCR 2",
                }
            }
        ]
    }
    post_spy = Mock(return_value=fake_resp)
    monkeypatch.setattr("screen_translate.core.ocr.unlimited_ocr.requests.post", post_spy)

    cfg = UnlimitedOCRConfig(
        mode="server",
        base_url="http://127.0.0.1:10000",
        api_key="test-key",
        model="baidu/Unlimited-OCR-2",
        crop_mode=True,
    )
    backend = UnlimitedOCRBackend(cfg)
    img = Image.new("RGB", (200, 100), (255, 255, 255))
    text, blocks = backend.recognize_with_blocks(img, threading.Event())

    assert text == "Extracted text from Unlimited OCR 2"
    assert len(blocks) == 1
    post_spy.assert_called_once()
    call_kwargs = post_spy.call_args.kwargs
    assert call_kwargs["headers"]["Authorization"] == "Bearer test-key"
    assert call_kwargs["json"]["model"] == "baidu/Unlimited-OCR-2"
    assert call_kwargs["json"]["images_config"] == {"crop_mode": True}


def test_unlimited_ocr_controller_readiness_and_settings_ui(app, monkeypatch, tmp_path):
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(
        "screen_translate.core.ocr.catalog.version_cache_path",
        lambda: tmp_path / "ocr_versions_cache.json",
    )
    monkeypatch.setattr(OCRController, "refresh_all", lambda self: None)
    monkeypatch.setattr(OCRController, "refresh", lambda self, engine: None)

    assert UNLIMITED_OCR_ENGINE in OCR_ENGINES
    ctrl = AppController(SettingsManager())
    page = UnlimitedOCRSettings(SimpleNamespace(controller=ctrl, s=ctrl.settings))
    try:
        # Server mode requires testing connection before ready
        assert not ctrl.ocr.is_ready(UNLIMITED_OCR_ENGINE)
        assert "Test the Unlimited OCR server connection" in ctrl.ocr.readiness_reason(UNLIMITED_OCR_ENGINE)

        # Marking verified fingerprint makes server mode ready
        fp = ctrl.ocr.unlimited_ocr_config().fingerprint()
        ctrl.settings.set("unlimited_ocr_verified_config", fp)
        assert ctrl.ocr.is_ready(UNLIMITED_OCR_ENGINE)

        # Switching to local mode shows Compute Device, Step 1: Runtime, Step 2: Model, Setup status, Performance
        from PyQt6.QtWidgets import QGroupBox

        page.mode_combo.setCurrentIndex(page.mode_combo.findData("local"))
        app.processEvents()
        assert ctrl.settings.get("unlimited_ocr_mode") == "local"
        titles = [g.title() for g in page.findChildren(QGroupBox)]
        assert titles.index("Compute Device") < titles.index("Step 1: Runtime")
        assert titles.index("Step 1: Runtime") < titles.index("Step 2: Model")
        assert titles.index("Step 2: Model") < titles.index("Setup status")
        assert titles.index("Setup status") < titles.index("Performance and recognition")
        assert page.version_combo.findData("4.52.1") >= 0
        assert page.version_combo.findData("latest") >= 0
        assert not page.device_group.isHidden()
        assert not page.local_group.isHidden()
        assert page.server_group.isHidden()
        assert page.base_url.isHidden()

        # Device SegmentedWidget switches between CPU and GPU (CUDA)
        assert page.selected_device() == "cuda"
        page._select_device("cpu", persist=True)
        assert ctrl.settings.get("unlimited_ocr_device") == "cpu"
        assert "CPU" in page.runtime_status.text()
        page._select_device("cuda", persist=True)
        assert ctrl.settings.get("unlimited_ocr_device") == "cuda"
        assert "GPU (CUDA)" in page.runtime_status.text()
    finally:
        page.close()
        page.deleteLater()
        ctrl.ocr._closed = True
        ctrl.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_app_only_uv_mode_custom_directory_and_uninstall(app, monkeypatch, tmp_path):
    import sys

    from screen_translate.core.ocr import uv_runtime

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(uv_runtime.shutil, "which", lambda _name: "/usr/bin/uv")

    custom_dir = tmp_path / "custom_uv_loc"
    custom_dir.mkdir(parents=True, exist_ok=True)
    exe_name = "uv.exe" if sys.platform == "win32" else "uv"
    fake_app_uv = custom_dir / exe_name

    try:
        # In app_only mode with no app binary, system uv is ignored
        uv_runtime.configure_uv_runtime(mode="app_only", custom_directory=str(custom_dir))
        assert uv_runtime.uv_directory() == custom_dir
        assert uv_runtime.find_uv() is None

        # Once app-managed uv exists in custom_dir, find_uv resolves to it
        fake_app_uv.write_text("stub", encoding="utf-8")
        fake_app_uv.chmod(0o755)
        assert uv_runtime.find_app_uv() == str(fake_app_uv)
        assert uv_runtime.find_uv() == str(fake_app_uv)

        # Uninstalling removes only the app-managed binary
        uv_runtime.uninstall_uv()
        assert not fake_app_uv.exists()
        assert uv_runtime.find_uv() is None

        # Switching to auto falls back to system uv
        uv_runtime.configure_uv_runtime(mode="auto", custom_directory=str(custom_dir))
        assert uv_runtime.find_uv() == "/usr/bin/uv"

        # Default OCR runtime locations follow custom uv_directory automatically
        from screen_translate.core.ocr.neural import runtime_directory
        from screen_translate.core.ocr.unlimited_ocr import unlimited_ocr_runtime_directory

        assert runtime_directory("PaddleOCR").parent == custom_dir / "runtimes"
        assert runtime_directory("EasyOCR").parent == custom_dir / "runtimes"
        assert unlimited_ocr_runtime_directory() == custom_dir / "runtimes" / "unlimited_ocr"
    finally:
        uv_runtime.configure_uv_runtime(mode="auto", custom_directory="")


def test_fetch_unlimited_ocr_models_server_and_huggingface(monkeypatch):
    from screen_translate.core.ocr.unlimited_ocr import fetch_unlimited_ocr_models

    server_resp = Mock()
    server_resp.raise_for_status = Mock()
    server_resp.json.return_value = {"data": [{"id": "Unlimited-OCR-2-Custom"}, {"id": "baidu/Unlimited-OCR-2"}]}
    monkeypatch.setattr("screen_translate.core.ocr.unlimited_ocr.requests.get", lambda *a, **kw: server_resp)

    srv_models = fetch_unlimited_ocr_models(UnlimitedOCRConfig(mode="server", base_url="http://127.0.0.1:10000"))
    assert srv_models[0] == "Unlimited-OCR-2-Custom"
    assert "baidu/Unlimited-OCR-2" in srv_models

    hf_resp = Mock()
    hf_resp.raise_for_status = Mock()
    hf_resp.json.return_value = [{"id": "baidu/Unlimited-OCR-2"}, {"id": "baidu/Unlimited-OCR"}]
    monkeypatch.setattr("screen_translate.core.ocr.unlimited_ocr.requests.get", lambda *a, **kw: hf_resp)

    hf_models = fetch_unlimited_ocr_models(UnlimitedOCRConfig(mode="local"))
    assert "baidu/Unlimited-OCR-2" in hf_models
    assert "baidu/Unlimited-OCR" in hf_models


def test_ocr_setup_console_streams_progress_and_auto_expands(app, monkeypatch, tmp_path):
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(
        "screen_translate.core.ocr.catalog.version_cache_path",
        lambda: tmp_path / "ocr_versions_cache.json",
    )
    monkeypatch.setattr(OCRController, "refresh_all", lambda self: None)
    monkeypatch.setattr(OCRController, "refresh", lambda self, engine: None)

    ctrl = AppController(SettingsManager())
    page = UnlimitedOCRSettings(SimpleNamespace(controller=ctrl, s=ctrl.settings))
    try:
        assert page.console.output.isHidden()
        ctrl.ocr.progress.emit(UNLIMITED_OCR_ENGINE, "Downloading wheel 12.4 MB...")
        app.processEvents()
        assert not page.console.output.isHidden()
        assert "Downloading wheel 12.4 MB..." in page.console.output.toPlainText()
        page.console.clear()
        assert page.console.output.toPlainText() == ""
    finally:
        page.close()
        page.deleteLater()
        ctrl.ocr._closed = True
        ctrl.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
