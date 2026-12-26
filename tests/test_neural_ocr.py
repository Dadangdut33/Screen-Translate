"""Neural OCR contracts tested without frameworks, network or user model caches."""

import json
import sys
import threading
from dataclasses import replace
from unittest.mock import Mock

import pytest

from screen_translate.core.ocr import neural
from screen_translate.core.ocr.base import OCRError
from screen_translate.core.ocr.catalog import NeuralOCRConfig, resolve_neural_language
from screen_translate.core.ocr.download_progress import DownloadProgress
from screen_translate.core.ocr.process import ManagedProcess


@pytest.mark.parametrize("engine,selected,expected", [
    ("PaddleOCR", "zh-TW", "chinese_cht"), ("EasyOCR", "zh-TW", "ch_tra"),
    ("PaddleOCR", "ja", "japan"), ("EasyOCR", "ja", "ja"),
    ("EasyOCR", "tg", "tjk"), ("EasyOCR", "auto", "en"),
    ("PaddleOCR", "not-a-language", None),
])
def test_language_aliases(engine, selected, expected):
    assert resolve_neural_language(engine, selected, "en", {}) == expected


def test_explicit_override_precedes_alias():
    assert resolve_neural_language("EasyOCR", "zh-CN", "en", {"zh-CN": "ch_tra"}) == "ch_tra"
    assert resolve_neural_language("EasyOCR", "en", "en", {"en": "bogus"}) is None


@pytest.fixture
def config(tmp_path):
    return NeuralOCRConfig("EasyOCR", model_directory=str(tmp_path))


def test_models_require_complete_files_and_device_validation(config):
    marker = neural.model_marker(config, "en")
    marker.parent.mkdir(parents=True)
    weight = config.model_root / "weight.pth"
    marker.write_text(json.dumps(["weight.pth"]))
    assert not neural.model_ready(config, "en")
    weight.touch()
    assert not neural.model_ready(config, "en")
    weight.write_bytes(b"test model")
    assert neural.model_ready(config, "en")
    assert not neural.model_ready(replace(config, device="cuda"), "en")
    marker.write_text(json.dumps(["../outside.pth"]))
    assert not neural.model_ready(config, "en")
    marker.write_text(json.dumps([123]))
    assert not neural.model_ready(config, "en")


def test_failed_download_leaves_no_ready_marker(config, monkeypatch):
    backend = neural.NeuralOCRBackend(config)
    monkeypatch.setattr(backend, "_request", Mock(side_effect=OCRError("interrupted")))
    with pytest.raises(OCRError, match="interrupted"):
        backend.prepare("en", threading.Event(), lambda text: None)
    assert not neural.model_ready(config, "en")


def test_prepare_records_worker_result_without_scanning_files(config, monkeypatch):
    backend = neural.NeuralOCRBackend(config)
    marker = neural.model_marker(config, "en")
    monkeypatch.setattr(backend, "_request", Mock(return_value={"files": ["weight.pth"]}))
    monkeypatch.setattr(
        neural,
        "model_ready",
        Mock(side_effect=AssertionError("download path must not rescan model files")),
    )

    backend.prepare("en", threading.Event(), lambda _message: None)

    assert json.loads(marker.read_text(encoding="utf-8")) == ["weight.pth"]


def test_easyocr_prepare_reports_current_archive_progress(config, monkeypatch):
    backend = neural.NeuralOCRBackend(config)
    child = Mock()
    child.process.poll.return_value = None
    child.receive.return_value = iter([
        "Progress: |████------| 40.0% Complete",
        "Progress: |██████████| 100.0% Complete",
        'SCREEN_TRANSLATE_OCR:{"ok": true, "files": ["weights/english_g2.pth"]}',
    ])
    backend._child = child
    monkeypatch.setattr(backend, "_runtime_ready", lambda: True)
    updates: list[DownloadProgress] = []
    logs: list[str] = []

    backend.prepare("en", threading.Event(), logs.append, report=updates.append)

    assert [update.completed for update in updates] == [40, 100]
    assert json.loads(child.send.call_args.args[0])["report_download"] is True
    assert not any(message.startswith("Progress:") for message in logs)


def test_paddle_reuses_reader_and_preserves_original_coordinates(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import numpy as np
    from PIL import Image

    from screen_translate.core.ocr import catalog, runtime_worker

    monkeypatch.setattr(catalog, "default_ocr_directory", lambda: tmp_path)
    cfg = NeuralOCRConfig("PaddleOCR", model_directory=str(tmp_path), max_image_size=100)
    backend = neural.NeuralOCRBackend(cfg)
    session = runtime_worker.EngineSession()
    reader = Mock()
    reader.predict.return_value = [{"rec_texts": ["Test"], "rec_boxes": [[5, 3, 40, 20]]}]
    paddle = Mock(return_value=reader)
    monkeypatch.setitem(sys.modules, "paddleocr", SimpleNamespace(PaddleOCR=paddle))
    monkeypatch.setattr(runtime_worker, "_paddle_model_files", lambda path: [path])
    monkeypatch.setattr(runtime_worker, "os", SimpleNamespace(environ={}))
    monkeypatch.setattr(neural, "model_ready", lambda *args: True)
    monkeypatch.setattr(backend, "_runtime_ready", lambda: True)
    child = backend._child = Mock()
    child.process.poll.return_value = None

    def respond(cancel, timeout):
        request = json.loads(child.send.call_args.args[0])
        yield "SCREEN_TRANSLATE_OCR:" + json.dumps({"ok": True, **session.run(request)})

    child.receive.side_effect = respond
    image = Image.fromarray(np.arange(200 * 100 * 3, dtype=np.uint8).reshape(100, 200, 3))
    expected = image.copy()
    expected.thumbnail((100, 100), Image.Resampling.LANCZOS)
    cancel = threading.Event()
    backend.warmup("en", cancel)
    assert backend.recognize(image, "en", cancel) == "Test"
    blocks = backend.recognize_blocks(image, "en", cancel, block_grouping="line")
    paddle.assert_called_once()
    assert (blocks[0].x, blocks[0].y, blocks[0].width, blocks[0].height) == (10, 6, 70, 34)
    assert image.size == (200, 100)
    assert np.array_equal(reader.predict.call_args.args[0], np.asarray(expected)[:, :, ::-1])
    request = json.loads(child.send.call_args.args[0])
    request["config"]["device"] = "gpu:0"
    session.load(request)
    assert paddle.call_count == 2


def test_neural_resize_toggle_and_worker_fallback(tmp_path, monkeypatch):
    import base64
    import io

    import numpy as np
    from PIL import Image

    from screen_translate.core.ocr import catalog, runtime_worker

    monkeypatch.setattr(catalog, "default_ocr_directory", lambda: tmp_path)
    monkeypatch.setattr(neural, "model_ready", lambda *args: True)
    cfg = NeuralOCRConfig("EasyOCR", model_directory=str(tmp_path), max_image_size=100, resize_large_images=False)
    backend = neural.NeuralOCRBackend(cfg)
    monkeypatch.setattr(backend, "_runtime_ready", lambda: True)
    child = backend._child = Mock()
    child.process.poll.return_value = None

    session = runtime_worker.EngineSession()
    reader = Mock(readtext=Mock(return_value=[([[0, 0], [10, 0], [10, 10], [0, 10]], "Hi", 0.99)]))
    session.load = Mock(return_value=reader)  # type: ignore[method-assign]

    def respond(cancel, timeout):
        request = json.loads(child.send.call_args.args[0])
        yield "SCREEN_TRANSLATE_OCR:" + json.dumps({"ok": True, **session.run(request)})

    child.receive.side_effect = respond
    image = Image.fromarray(np.arange(200 * 100 * 3, dtype=np.uint8).reshape(100, 200, 3))
    assert backend.recognize(image, "en", threading.Event()) == "Hi"
    # Sent and recognized at full original size when resize_large_images=False.
    sent_request = json.loads(child.send.call_args.args[0])
    decoded = Image.open(io.BytesIO(base64.b64decode(sent_request["image"])))
    assert decoded.size == (200, 100)
    assert reader.readtext.call_args.args[0].shape[:2] == (100, 200)

    # Worker fallback without original_size also honors resize_large_images=False.
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    fallback_request = {
        "operation": "ocr",
        "config": {**sent_request["config"], "resize_large_images": False},
        "image": base64.b64encode(buf.getvalue()).decode("ascii"),
    }
    session.run(fallback_request)
    assert reader.readtext.call_args.args[0].shape[:2] == (100, 200)


def test_neural_resize_toggle_ui_persists_and_resets(tmp_path, app, monkeypatch):
    from types import SimpleNamespace

    from screen_translate.config import settings as settings_module
    from screen_translate.config.settings import SettingsManager
    from screen_translate.ui.ocr_controller import OCRController
    from screen_translate.ui.pages.settings import neural_ocr as neural_ocr_mod

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh", lambda self, _eng: None)
    monkeypatch.setattr(OCRController, "ensure_versions_loaded", lambda self, _eng: None)
    monkeypatch.setattr(neural_ocr_mod, "confirm_reset_defaults", lambda *_a, **_kw: True)
    settings = SettingsManager()
    ocr_ctrl = OCRController(settings)
    controller = SimpleNamespace(settings=settings, ocr=ocr_ctrl)
    page = neural_ocr_mod.NeuralOCRSettings(SimpleNamespace(controller=controller, s=settings), "EasyOCR")
    try:
        assert page.resize_large_images.isChecked() is True
        assert page._perf_spins["max_image_size"].isEnabled() is True
        page.resize_large_images.setChecked(False)
        assert settings.get("easyocr_resize_large_images") is False
        assert page._perf_spins["max_image_size"].isEnabled() is False
        assert ocr_ctrl.config("EasyOCR").resize_large_images is False
        page.reset_performance_defaults()
        assert page.resize_large_images.isChecked() is True
        assert page._perf_spins["max_image_size"].isEnabled() is True
        assert settings.get("easyocr_resize_large_images") is True
    finally:
        page.close()
        page.deleteLater()
        ocr_ctrl._closed = True
        ocr_ctrl.deleteLater()
        app.processEvents()


def test_tesseract_backend_caches_app_langs_and_finds_exe_once(tmp_path, monkeypatch):
    from PIL import Image

    from screen_translate.core.ocr import tesseract as tess

    find_calls = []
    app_lang_calls = []
    monkeypatch.setattr(
        tess,
        "find_tesseract_executable",
        lambda custom="", install_dir="": (find_calls.append((custom, install_dir)) or str(tmp_path / "tesseract.exe")),
    )
    monkeypatch.setattr(
        tess,
        "installed_app_tessdata_languages",
        lambda _dir: (app_lang_calls.append(1) or ["eng"]),
    )
    monkeypatch.setattr(tess, "_get_installed_languages", lambda *_args: ["eng"])
    backend = tess.TesseractOCRBackend(tessdata_dir=str(tmp_path))
    assert len(find_calls) == 1
    assert backend.detect_languages() == ["eng"]
    with backend._tessdata_env("eng", ""):
        pass
    assert len(app_lang_calls) == 1
    gray_img = Image.new("L", (40, 20), 200)
    rgb_img = gray_img.convert("RGB")
    assert list(tess._preprocess(gray_img, grayscale=True).get_flattened_data()) == list(
        tess._preprocess(rgb_img, grayscale=True).get_flattened_data()
    )


def test_unlimited_ocr_encode_produces_valid_rgb_png():
    import base64
    import io

    from PIL import Image

    from screen_translate.core.ocr.unlimited_ocr import UnlimitedOCRBackend, UnlimitedOCRConfig

    backend = UnlimitedOCRBackend(UnlimitedOCRConfig())
    src = Image.new("RGBA", (32, 16), (10, 20, 30, 128))
    uri = backend._encode_image_data_uri(src)
    assert uri.startswith("data:image/png;base64,")
    decoded = Image.open(io.BytesIO(base64.b64decode(uri.split(",", 1)[1])))
    assert decoded.size == (32, 16) and decoded.mode == "RGB"


def test_inference_never_downloads_missing_models(config, monkeypatch):
    monkeypatch.setattr(neural, "runtime_ready", lambda engine: True)
    child = Mock()
    monkeypatch.setattr(neural, "ManagedProcess", child)
    backend = neural.NeuralOCRBackend(config)
    with pytest.raises(OCRError, match="not downloaded"):
        backend.recognize(Mock(), "en", threading.Event())
    child.assert_not_called()


def test_delete_refuses_unowned_folder(config):
    config.model_root.mkdir()
    user_file = config.model_root / "keep.txt"
    user_file.write_text("keep")
    with pytest.raises(OCRError, match="not an app-managed"):
        neural.NeuralOCRBackend(config).delete_models()
    assert user_file.exists()


@pytest.mark.parametrize("cancelled", [True, False])
def test_worker_cancel_and_timeout_terminate_process(cancelled):
    child = ManagedProcess([sys.executable, "-u", "-c", "import time; time.sleep(20)"])
    cancel = threading.Event()
    if cancelled:
        cancel.set()
    try:
        with pytest.raises(OCRError, match="cancelled" if cancelled else "timed out"):
            list(child.receive(cancel, 0.1))
        assert child.process.poll() is not None
    finally:
        child.stop()


def test_uninstall_runtime_uses_custom_dir_and_refuses_unmarked(tmp_path):
    custom_parent = tmp_path / "custom_runtimes"
    rt_dir = neural.runtime_directory("EasyOCR", str(custom_parent))
    rt_dir.mkdir(parents=True)
    (rt_dir / "keep.txt").write_text("unmarked")
    with pytest.raises(OCRError, match="not an app-managed"):
        neural.uninstall_runtime("EasyOCR", str(custom_parent))
    assert rt_dir.exists()

    (rt_dir / "screen-translate-runtime.json").write_text(json.dumps(["easyocr==1.7.2"]))
    neural.uninstall_runtime("EasyOCR", str(custom_parent))
    assert not rt_dir.exists()


def test_prepare_all_skips_ready_and_respects_cancel(config, monkeypatch):
    monkeypatch.setattr(NeuralOCRConfig, "supported_languages", lambda _cfg: ["en", "ja", "fr"])
    monkeypatch.setattr(neural, "model_ready", lambda _cfg, lang: lang == "en")
    prepared: list[str] = []
    cancel = threading.Event()

    def fake_prepare_one(self, lang, c, _p):
        prepared.append(lang)
        if lang == "ja":
            c.set()

    monkeypatch.setattr(neural.NeuralOCRBackend, "_prepare_one", fake_prepare_one)
    backend = neural.NeuralOCRBackend(config)
    with pytest.raises(OCRError, match="cancelled"):
        backend.prepare_all(cancel, lambda _m: None)
    assert prepared == ["ja"]


def test_neural_version_check_and_installed_version_marker(tmp_path, monkeypatch):
    rt_parent = tmp_path / "runtimes"
    rt_dir = neural.runtime_directory("EasyOCR", str(rt_parent))
    scripts_dir = rt_dir / ("Scripts" if neural.os.name == "nt" else "bin")
    scripts_dir.mkdir(parents=True)
    py_exe = scripts_dir / ("python.exe" if neural.os.name == "nt" else "python")
    py_exe.write_text("stub", encoding="utf-8")

    # Legacy list marker reports baseline version cleanly.
    (rt_dir / "screen-translate-runtime.json").write_text(json.dumps(["easyocr==1.7.2"]), encoding="utf-8")
    assert neural.runtime_ready("EasyOCR", str(rt_parent))
    assert neural.installed_neural_runtime_version("EasyOCR", str(rt_parent)) == "1.7.2"

    # Dict marker reports explicit installed version cleanly.
    (rt_dir / "screen-translate-runtime.json").write_text(
        json.dumps({"engine": "EasyOCR", "version": "1.7.3", "packages": ["easyocr==1.7.3"]}),
        encoding="utf-8",
    )
    assert neural.runtime_ready("EasyOCR", str(rt_parent))
    assert neural.installed_neural_runtime_version("EasyOCR", str(rt_parent)) == "1.7.3"

    class _PyPIResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "info": {"version": "1.8.0"},
                "releases": {
                    "1.7.2": [{"yanked": False}],
                    "1.7.3": [{"yanked": False}],
                    "1.8.0": [{"yanked": False}],
                    "1.9.0rc1": [{"yanked": False}],
                    "1.8.1": [{"yanked": True}],
                },
            }

    cache_file = tmp_path / "ocr_versions_cache.json"
    monkeypatch.setattr("screen_translate.core.ocr.catalog.version_cache_path", lambda: cache_file)
    monkeypatch.setattr(neural.requests, "get", lambda *_a, **_kw: _PyPIResp())
    info = neural.check_neural_runtime_update(
        "EasyOCR",
        threading.Event(),
        lambda _m: None,
        custom_directory=str(rt_parent),
        target_version="latest",
    )
    assert info["installed_version"] == "1.7.3"
    assert info["latest_version"] == "1.8.0"
    assert info["update_available"] is True
    assert info["available_versions"] == ["1.8.0", "1.7.3", "1.7.2"]
    assert cache_file.is_file()
    from screen_translate.core.ocr.catalog import read_cached_versions

    cached, latest, fresh = read_cached_versions("EasyOCR")
    assert fresh is True
    assert latest == "1.8.0"
    assert cached == ["1.8.0", "1.7.3", "1.7.2"]


def test_paddle_prepare_fails_when_recognition_model_files_missing(tmp_path, monkeypatch):
    from screen_translate.core.ocr import runtime_worker
    from screen_translate.core.ocr.catalog import paddle_model_names

    models = paddle_model_names("ru")
    assert models["text_recognition"] == "eslav_PP-OCRv5_mobile_rec"

    # Detection model exists from a previous language, but Russian recognition model did NOT download.
    det_dir = tmp_path / "paddlex" / "official_models" / models["text_detection"]
    det_dir.mkdir(parents=True)
    for filename in ("inference.yml", "inference.pdmodel", "inference.pdiparams"):
        (det_dir / filename).write_bytes(b"ok")

    session = runtime_worker.EngineSession()
    monkeypatch.setattr(session, "load", lambda _req: object())
    request = {
        "operation": "prepare",
        "config": {
            "engine": "PaddleOCR",
            "model_root": str(tmp_path),
            "paddle_models": models,
        },
    }
    with pytest.raises(RuntimeError, match="eslav_PP-OCRv5_mobile_rec"):
        session.run(request)


def test_neural_ocr_settings_shows_visible_error_and_expands_console_on_download_failure(
    app, monkeypatch, tmp_path
):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from screen_translate.config import settings as settings_module
    from screen_translate.config.settings import SettingsManager
    from screen_translate.ui.ocr_controller import OCRController
    from screen_translate.ui.pages.settings import neural_ocr as neural_ocr_mod

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh", lambda self, _eng: None)
    monkeypatch.setattr(OCRController, "ensure_versions_loaded", lambda self, _eng: None)

    settings = SettingsManager()
    ocr_ctrl = OCRController(settings)
    controller = SimpleNamespace(settings=settings, ocr=ocr_ctrl)
    page = neural_ocr_mod.NeuralOCRSettings(SimpleNamespace(controller=controller, s=settings), "PaddleOCR")
    info_err_spy = Mock()
    monkeypatch.setattr(neural_ocr_mod.InfoBar, "error", info_err_spy)
    try:
        page.show()
        app.processEvents()
        assert not page.console._expanded

        page.on_finished("PaddleOCR", "download_selected", "Failed to download ru: network timeout")
        assert "network timeout" in page.message.text()
        assert "#ef4444" in page.message.styleSheet()
        assert page.console._expanded is True
        assert "ERROR: Failed to download ru: network timeout" in page.console.output.toPlainText()
        info_err_spy.assert_called_once()
    finally:
        page.close()
        page.deleteLater()
        ocr_ctrl._closed = True
        ocr_ctrl.deleteLater()
        app.processEvents()


def test_install_runtime_gpu_uses_cuda_index_and_records_device(tmp_path, monkeypatch):
    commands: list[list[str]] = []

    def fake_run_command(cmd, _cancel, _progress):
        commands.append(list(cmd))
        # Simulate venv creation so runtime_python().is_file() returns True after venv step
        if "venv" in cmd:
            for engine in ("PaddleOCR", "EasyOCR"):
                for dev in ("cpu", "gpu:0", "cuda"):
                    rt_dir = neural.runtime_directory(engine, str(tmp_path), dev)
                    if str(rt_dir) in cmd:
                        py = neural.runtime_python(engine, str(tmp_path), dev)
                        py.parent.mkdir(parents=True, exist_ok=True)
                        py.write_text("", encoding="utf-8")

    monkeypatch.setattr(neural, "find_uv", lambda: "uv")
    monkeypatch.setattr(neural, "resolve_compatible_python_version", lambda _specs, fallback="3.13": ("3.13", "Python 3.13"))
    monkeypatch.setattr(neural, "run_command", fake_run_command)
    monkeypatch.setattr(neural.sys, "platform", "win32")

    neural.install_runtime(
        "PaddleOCR",
        threading.Event(),
        lambda _msg: None,
        str(tmp_path),
        version="3.4.0",
        device="gpu:0",
    )
    assert any(
        neural.PADDLE_CUDA_INDEX_URL in cmd and any(pkg.startswith("paddlepaddle-gpu") for pkg in cmd)
        for cmd in commands
    )
    assert neural.installed_neural_runtime_device("PaddleOCR", str(tmp_path), "gpu:0") == "gpu:0"
    assert neural.installed_neural_runtime_device("PaddleOCR", str(tmp_path)) == "gpu:0"

    # Installing CPU runtime alongside GPU keeps both runtimes intact and independent
    neural.install_runtime(
        "PaddleOCR",
        threading.Event(),
        lambda _msg: None,
        str(tmp_path),
        version="3.4.0",
        device="cpu",
    )
    assert neural.runtime_ready("PaddleOCR", str(tmp_path), "gpu:0")
    assert neural.runtime_ready("PaddleOCR", str(tmp_path), "cpu")
    assert neural.installed_neural_runtime_device("PaddleOCR", str(tmp_path), "gpu:0") == "gpu:0"
    assert neural.installed_neural_runtime_device("PaddleOCR", str(tmp_path), "cpu") == "cpu"

    commands.clear()
    neural.install_runtime(
        "EasyOCR",
        threading.Event(),
        lambda _msg: None,
        str(tmp_path),
        version="1.7.2",
        device="cuda",
    )
    assert any(
        neural.EASYOCR_CUDA_INDEX_URL in cmd and "torch" in cmd and "torchvision" in cmd
        for cmd in commands
    )
    assert neural.installed_neural_runtime_device("EasyOCR", str(tmp_path), "cuda") == "cuda"
    assert neural.installed_neural_runtime_device("EasyOCR", str(tmp_path)) == "cuda"


def test_neural_ocr_coexisting_cpu_and_gpu_tabs_and_legacy_fallback(tmp_path, app, monkeypatch):
    import json
    from types import SimpleNamespace

    from screen_translate.config import settings as settings_module
    from screen_translate.config.settings import SettingsManager
    from screen_translate.ui.ocr_controller import OCRController
    from screen_translate.ui.pages.settings import neural_ocr as neural_ocr_mod

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh", lambda self, _eng: None)
    monkeypatch.setattr(OCRController, "ensure_versions_loaded", lambda self, _eng: None)
    monkeypatch.setattr(neural_ocr_mod.sys, "platform", "win32")

    # Legacy un-suffixed CPU runtime should resolve transparently for device='cpu'
    legacy_dir = neural.runtime_directory("PaddleOCR", str(tmp_path))
    py_rel = "Scripts/python.exe" if neural.os.name == "nt" else "bin/python"
    (legacy_dir / py_rel).parent.mkdir(parents=True, exist_ok=True)
    (legacy_dir / py_rel).write_text("", encoding="utf-8")
    (legacy_dir / "screen-translate-runtime.json").write_text(
        json.dumps({"engine": "PaddleOCR", "version": "3.7.0", "device": "cpu", "packages": []}),
        encoding="utf-8",
    )
    assert neural.runtime_directory("PaddleOCR", str(tmp_path), "cpu") == legacy_dir
    assert neural.runtime_directory("PaddleOCR", str(tmp_path), "gpu:0") != legacy_dir
    assert neural.runtime_ready("PaddleOCR", str(tmp_path), "cpu")
    assert not neural.runtime_ready("PaddleOCR", str(tmp_path), "gpu:0")

    settings = SettingsManager()
    ocr_ctrl = OCRController(settings)
    ocr_ctrl.status["PaddleOCR"] = {
        "runtime_ready": True,
        "runtime_exists": True,
        "installed_version": "3.7.0",
        "installed_device": "cpu",
        "downloaded": ["en"],
        "runtimes": {
            "cpu": {
                "runtime_ready": True,
                "runtime_exists": True,
                "installed_version": "3.7.0",
                "installed_device": "cpu",
                "downloaded": ["en"],
                "installed_variants": {"mobile": ["en"]},
            },
            "gpu": {
                "runtime_ready": False,
                "runtime_exists": False,
                "installed_version": "",
                "installed_device": "",
                "downloaded": [],
                "installed_variants": {},
            },
        },
        "model_cache_exists": True,
    }
    controller = SimpleNamespace(settings=settings, ocr=ocr_ctrl)
    page = neural_ocr_mod.NeuralOCRSettings(SimpleNamespace(controller=controller, s=settings), "PaddleOCR")
    try:
        assert page.selected_device() == "cpu"
        assert "Installed" in page.runtime_status.text()
        assert page.uninstall.isEnabled()

        # Switching to GPU shows GPU's independent status without forcing overwrite of CPU
        page._select_device("gpu:0", persist=True)
        assert "Not installed" in page.runtime_status.text()
        assert page.runtime_device_mismatch.isHidden()
        assert "Install GPU (CUDA) runtime" in page.install.text()
        assert not page.uninstall.isEnabled()
    finally:
        page.close()
        page.deleteLater()
        ocr_ctrl._closed = True
        ocr_ctrl.deleteLater()
        app.processEvents()


def test_neural_ocr_device_tabs_before_runtime_and_mismatch_notice(tmp_path, app, monkeypatch):
    from types import SimpleNamespace

    from PyQt6.QtWidgets import QGroupBox

    from screen_translate.config import settings as settings_module
    from screen_translate.config.settings import SettingsManager
    from screen_translate.ui.ocr_controller import OCRController
    from screen_translate.ui.pages.settings import neural_ocr as neural_ocr_mod

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh", lambda self, _eng: None)
    monkeypatch.setattr(OCRController, "ensure_versions_loaded", lambda self, _eng: None)
    monkeypatch.setattr(neural_ocr_mod.sys, "platform", "win32")

    settings = SettingsManager()
    ocr_ctrl = OCRController(settings)
    ocr_ctrl.status["PaddleOCR"] = {
        "runtime_ready": True,
        "runtime_exists": True,
        "installed_version": "3.4.0",
        "installed_device": "cpu",
        "downloaded": ["en"],
        "model_cache_exists": True,
    }
    controller = SimpleNamespace(settings=settings, ocr=ocr_ctrl)
    page = neural_ocr_mod.NeuralOCRSettings(SimpleNamespace(controller=controller, s=settings), "PaddleOCR")
    try:
        titles = [g.title() for g in page.findChildren(QGroupBox)]
        assert titles.index("Compute Device") < titles.index("Step 1: Runtime")
        assert page.selected_device() == "cpu"
        assert "CPU" in page.runtime_status.text()
        assert page.runtime_device_mismatch.isHidden()

        # Switch to GPU tab -> persists setting and flags reinstall requirement
        page._select_device("gpu:0", persist=True)
        assert settings.get("paddleocr_device") == "gpu:0"
        assert not page.runtime_device_mismatch.isHidden()
        assert "Reinstall GPU (CUDA) runtime" in page.install.text()
    finally:
        page.close()
        page.deleteLater()
        ocr_ctrl._closed = True
        ocr_ctrl.deleteLater()
        app.processEvents()


def test_paddle_model_catalog_and_names(tmp_path, monkeypatch):
    from screen_translate.core.ocr import catalog as ocr_catalog

    monkeypatch.setattr(ocr_catalog, "default_ocr_directory", lambda: tmp_path)

    # Minimal offline seed stays neutral when no Hub cache exists yet.
    assert [spec.id for spec in ocr_catalog.DEFAULT_PADDLE_OCR_MODELS] == ["mobile", "server"]
    for spec in ocr_catalog.DEFAULT_PADDLE_OCR_MODELS:
        assert spec.summary == ""
        assert "(" not in spec.label

    # Parse full Hub catalog including PP-OCRv6/v5/v4/v3 dynamically
    hub_models = ocr_catalog.parse_paddle_hf_models([
        "PaddlePaddle/PP-OCRv6_small_det",
        "PaddlePaddle/PP-OCRv6_small_rec",
        "PaddlePaddle/PP-OCRv6_medium_det",
        "PaddlePaddle/PP-OCRv6_medium_rec",
        "PaddlePaddle/PP-OCRv6_tiny_det",
        "PaddlePaddle/PP-OCRv6_tiny_rec",
        "PaddlePaddle/PP-OCRv5_mobile_det",
        "PaddlePaddle/PP-OCRv5_mobile_rec",
        "PaddlePaddle/PP-OCRv5_server_det",
        "PaddlePaddle/PP-OCRv5_server_rec",
        "PaddlePaddle/en_PP-OCRv5_mobile_rec",
        "PaddlePaddle/eslav_PP-OCRv5_mobile_rec",
        "PaddlePaddle/korean_PP-OCRv5_mobile_rec",
        "PaddlePaddle/PP-OCRv4_mobile_det",
        "PaddlePaddle/PP-OCRv4_mobile_rec",
        "PaddlePaddle/en_PP-OCRv4_mobile_rec",
        "PaddlePaddle/PP-OCRv4_server_det",
        "PaddlePaddle/PP-OCRv4_server_rec",
        "PaddlePaddle/PP-OCRv4_server_rec_doc",
        "PaddlePaddle/PP-OCRv3_mobile_det",
        "PaddlePaddle/PP-OCRv3_mobile_rec",
        "PaddlePaddle/en_PP-OCRv3_mobile_rec",
        "PaddlePaddle/latin_PP-OCRv3_mobile_rec",
    ])
    ocr_catalog.write_cached_paddle_models(hub_models)

    for spec in hub_models:
        assert spec.summary == ""
        assert spec.docs_url.startswith("https://")
        assert spec.det_docs_url.startswith("https://")
        assert spec.rec_docs_url.startswith("https://")
        for lang in ("en", "ch", "japan", "ru", "fr", "korean", "th"):
            models = ocr_catalog.paddle_model_names(lang, variant=spec.id, orientation=True)
            assert models["text_detection"]
            assert models["text_recognition"]
            assert models["textline_orientation"] == "PP-LCNet_x1_0_textline_ori"

    assert ocr_catalog.paddle_model_names("en", variant="ppocrv6_small") == {
        "text_detection": "PP-OCRv6_small_det",
        "text_recognition": "PP-OCRv6_small_rec",
    }
    assert ocr_catalog.paddle_model_names("japan", variant="ppocrv6_small") == {
        "text_detection": "PP-OCRv6_small_det",
        "text_recognition": "PP-OCRv6_small_rec",
    }
    assert ocr_catalog.paddle_model_names("fr", variant="ppocrv6_medium") == {
        "text_detection": "PP-OCRv6_medium_det",
        "text_recognition": "PP-OCRv6_medium_rec",
    }
    assert ocr_catalog.paddle_model_names("japan", variant="ppocrv6_tiny") == {
        "text_detection": "PP-OCRv6_tiny_det",
        "text_recognition": "PP-OCRv5_mobile_rec",
    }
    assert ocr_catalog.paddle_model_names("ru", variant="ppocrv6_small") == {
        "text_detection": "PP-OCRv6_small_det",
        "text_recognition": "eslav_PP-OCRv5_mobile_rec",
    }
    assert ocr_catalog.paddle_model_names("korean", variant="ppocrv6_medium") == {
        "text_detection": "PP-OCRv6_medium_det",
        "text_recognition": "korean_PP-OCRv5_mobile_rec",
    }

    assert ocr_catalog.paddle_model_names("en", variant="mobile") == {
        "text_detection": "PP-OCRv5_mobile_det",
        "text_recognition": "en_PP-OCRv5_mobile_rec",
    }
    assert ocr_catalog.paddle_model_names("ch", variant="server") == {
        "text_detection": "PP-OCRv5_server_det",
        "text_recognition": "PP-OCRv5_server_rec",
    }
    assert ocr_catalog.paddle_model_names("en", variant="ppocrv4_mobile") == {
        "text_detection": "PP-OCRv4_mobile_det",
        "text_recognition": "en_PP-OCRv4_mobile_rec",
    }
    assert ocr_catalog.paddle_model_names("ch", variant="ppocrv4_server_doc") == {
        "text_detection": "PP-OCRv4_server_det",
        "text_recognition": "PP-OCRv4_server_rec_doc",
    }
    assert ocr_catalog.paddle_model_names("en", variant="ppocrv3_mobile") == {
        "text_detection": "PP-OCRv3_mobile_det",
        "text_recognition": "en_PP-OCRv3_mobile_rec",
    }

    with pytest.raises(ValueError, match="Unsupported PaddleOCR model"):
        ocr_catalog.paddle_model_names("en", variant="unknown_model")


def test_paddle_recognizer_prefers_latest_previous_generation(tmp_path, monkeypatch):
    from screen_translate.core.ocr import catalog

    monkeypatch.setattr(catalog, "default_ocr_directory", lambda: tmp_path)
    models = catalog.parse_paddle_hf_models([
        "PP-OCRv3_mobile_det", "PP-OCRv3_mobile_rec",
        "PP-OCRv4_mobile_det", "PP-OCRv4_mobile_rec",
        "PP-OCRv6_medium_det", "PP-OCRv6_medium_rec",
        "PP-OCRv7_small_det", "PP-OCRv7_small_rec",
        "korean_PP-OCRv4_mobile_rec",
        "korean_PP-OCRv7_small_rec",
        "ka_PP-OCRv4_mobile_rec",
        "ka_PP-OCRv4_server_rec",
        "ka_PP-OCRv7_small_rec",
    ])
    catalog.write_cached_paddle_models(models)
    medium = NeuralOCRConfig("PaddleOCR", variant="ppocrv6_medium")
    assert "korean" not in medium.supported_languages()
    assert replace(medium, allow_other_recognizers=True).other_paddle_recognizer("korean") == "korean_PP-OCRv5_mobile_rec"
    assert medium.other_paddle_recognizer("ka") == "ka_PP-OCRv4_mobile_rec"
    assert medium.other_paddle_recognizer("ru") == "eslav_PP-OCRv5_mobile_rec"
    assert medium.other_paddle_recognizer("en") is None
    assert catalog.paddle_model_names("korean", "ppocrv4_mobile")["text_recognition"] == "korean_PP-OCRv4_mobile_rec"
    assert catalog.paddle_model_names("ka", "ppocrv3_mobile")["text_recognition"] == "ka_PP-OCRv3_mobile_rec"
    with pytest.raises(ValueError, match="No PaddleOCR recognition model"):
        catalog.paddle_model_names("unknown_script", "ppocrv6_medium")


def test_paddle_dynamic_hf_model_discovery_and_cache(tmp_path, monkeypatch):
    from screen_translate.core.ocr import catalog as ocr_catalog
    from screen_translate.core.ocr import neural

    monkeypatch.setattr(ocr_catalog, "default_ocr_directory", lambda: tmp_path)

    repo_ids = [
        "PaddlePaddle/PP-OCRv7_small_det",
        "PaddlePaddle/PP-OCRv7_small_rec",
        "PaddlePaddle/PP-OCRv6_small_det",
        "PaddlePaddle/PP-OCRv6_small_det_onnx",
        "PaddlePaddle/PP-OCRv6_small_rec",
        "PaddlePaddle/PP-OCRv5_mobile_det",
        "PaddlePaddle/PP-OCRv5_mobile_rec",
        "PaddlePaddle/en_PP-OCRv5_mobile_rec",
        "PaddlePaddle/PP-OCRv4_mobile_seal_det",
    ]

    class _HFResp:
        def raise_for_status(self):
            return None

        def json(self):
            return [{"id": repo} for repo in repo_ids]

    monkeypatch.setattr(neural.requests, "get", lambda *_args, **_kwargs: _HFResp())

    fetched = neural.fetch_paddle_ocr_models()
    assert [m.id for m in fetched] == ["ppocrv7_small", "ppocrv6_small", "mobile"]
    assert fetched[0].label == "PP-OCRv7 Small"
    assert fetched[0].unified_multilingual is True
    assert fetched[0].det_docs_url == "https://huggingface.co/PaddlePaddle/PP-OCRv7_small_det"
    assert fetched[0].rec_docs_url == "https://huggingface.co/PaddlePaddle/PP-OCRv7_small_rec"

    # User-added custom models persist separately and survive Hub refreshes.
    custom = ocr_catalog.PaddleModelSpec(
        id="custom_my_v6",
        label="My Custom v6",
        family="Custom",
        version=99,
        tier="custom",
        summary="User-supplied model note",
        det_model="PP-OCRv6_medium_det",
        rec_model="PP-OCRv6_medium_rec",
        docs_url="https://example.com/custom-v6",
        det_docs_url="https://huggingface.co/PaddlePaddle/PP-OCRv6_medium_det",
        rec_docs_url="https://huggingface.co/PaddlePaddle/PP-OCRv6_medium_rec",
        unified_multilingual=True,
        custom=True,
    )
    ocr_catalog.upsert_custom_paddle_model(custom)
    assert [m.id for m in ocr_catalog.get_paddle_ocr_models()] == [
        "custom_my_v6",
        "ppocrv7_small",
        "ppocrv6_small",
        "mobile",
    ]
    assert ocr_catalog.paddle_model_names("ru", variant="custom_my_v6") == {
        "text_detection": "PP-OCRv6_medium_det",
        "text_recognition": "PP-OCRv6_medium_rec",
    }

    # Deleting removes only the custom model.
    ocr_catalog.delete_custom_paddle_model("custom_my_v6")
    assert [m.id for m in ocr_catalog.get_paddle_ocr_models()] == [
        "ppocrv7_small",
        "ppocrv6_small",
        "mobile",
    ]


def test_paddle_settings_model_selector_and_docs(tmp_path, app, monkeypatch):
    from types import SimpleNamespace

    from screen_translate.config import settings as settings_module
    from screen_translate.config.settings import SettingsManager
    from screen_translate.core.ocr import catalog as ocr_catalog
    from screen_translate.ui.ocr_controller import OCRController
    from screen_translate.ui.pages.settings import neural_ocr as neural_ocr_mod

    monkeypatch.setattr(ocr_catalog, "default_ocr_directory", lambda: tmp_path)
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh", lambda self, _eng: None)
    monkeypatch.setattr(OCRController, "ensure_versions_loaded", lambda self, _eng: None)
    refresh_calls: list[bool] = []
    monkeypatch.setattr(
        OCRController,
        "ensure_paddle_models_loaded",
        lambda self, *, force=False: refresh_calls.append(force),
    )
    opened_urls: list[str] = []
    monkeypatch.setattr(neural_ocr_mod.QDesktopServices, "openUrl", lambda url: opened_urls.append(url.toString()) or True)

    settings = SettingsManager()
    ocr_ctrl = OCRController(settings)
    ocr_ctrl.status["PaddleOCR"] = {
        "runtime_ready": True,
        "runtime_exists": True,
        "installed_version": "3.7.0",
        "installed_device": "cpu",
        "downloaded": [],
        "model_cache_exists": False,
    }
    controller = SimpleNamespace(settings=settings, ocr=ocr_ctrl)
    page = neural_ocr_mod.NeuralOCRSettings(SimpleNamespace(controller=controller, s=settings), "PaddleOCR")
    try:
        assert page.variant is not None
        assert page.refresh_models_button is not None
        assert page.add_model_button is not None
        assert page.remove_model_button is not None
        assert page.variant_docs_button is not None
        assert page.variant_card is not None
        assert page.variant_info is not None
        assert page.variant_det_link is not None
        assert page.variant_rec_link is not None

        listed_ids = [page.variant.itemData(i) for i in range(page.variant.count())]
        assert listed_ids == ["mobile", "server"]
        assert page.variant_info.isHidden()
        assert page.remove_model_button.isHidden()

        # Hub refresh dynamically populates new models & preserves selection and custom entries.
        page.refresh_models_button.click()
        assert refresh_calls == [True]

        hub_models = ocr_catalog.parse_paddle_hf_models([
            "PaddlePaddle/PP-OCRv7_small_det",
            "PaddlePaddle/PP-OCRv7_small_rec",
            "PaddlePaddle/PP-OCRv6_small_det",
            "PaddlePaddle/PP-OCRv6_small_rec",
            "PaddlePaddle/PP-OCRv5_mobile_det",
            "PaddlePaddle/PP-OCRv5_mobile_rec",
        ])
        custom_spec = ocr_catalog.PaddleModelSpec(
            id="custom_user_model",
            label="User Custom Model",
            family="Custom",
            version=99,
            tier="custom",
            summary="User custom note",
            det_model="Custom_det",
            rec_model="Custom_rec",
            docs_url="https://example.com/docs",
            det_docs_url="https://huggingface.co/PaddlePaddle/Custom_det",
            rec_docs_url="https://huggingface.co/PaddlePaddle/Custom_rec",
            unified_multilingual=True,
            custom=True,
        )
        ocr_ctrl.models_catalog_loaded.emit(
            "PaddleOCR",
            {
                "models": [custom_spec, *hub_models],
                "source": "live",
                "refreshing": False,
            },
        )
        assert [page.variant.itemData(i) for i in range(page.variant.count())] == [
            "custom_user_model",
            "ppocrv7_small",
            "ppocrv6_small",
            "mobile",
        ]
        assert page.selected_variant() == "mobile"
        assert "Live Hub" in page.variant_card.catalog_status_label.text()

        # Selecting custom model shows user note & remove button; docs link opens custom URL.
        page.variant.setCurrentIndex(0)
        assert settings.get("paddleocr_variant") == "custom_user_model"
        assert not page.variant_info.isHidden()
        assert page.variant_info.text() == "User custom note"
        assert not page.remove_model_button.isHidden()
        assert page.variant_det_link.text() == "Custom_det"
        page.variant_docs_button.click()
        assert opened_urls[-1] == "https://example.com/docs"
    finally:
        page.close()
        page.deleteLater()
        ocr_ctrl._closed = True
        ocr_ctrl.deleteLater()
        app.processEvents()


def test_dynamic_ocr_language_parsers_and_cache(tmp_path, monkeypatch):
    from screen_translate.core.ocr import catalog as ocr_catalog
    from screen_translate.core.ocr import neural, tesseract_setup

    monkeypatch.setattr(ocr_catalog, "default_ocr_directory", lambda: tmp_path)

    easyocr_py = """
latin_lang_list = ["en", "fr", "new_latin"]
other_lang_list = ["ja", "ko", "ch_sim"]
all_lang_list = latin_lang_list + other_lang_list
"""
    assert ocr_catalog.parse_easyocr_config_languages(easyocr_py) == [
        "ch_sim",
        "en",
        "fr",
        "ja",
        "ko",
        "new_latin",
    ]

    paddle_langs_py = """
LATIN_LANGS = frozenset({"en", "fr", "german", "new_lat"})
ARABIC_LANGS = frozenset({"ar", "fa"})
ESLAV_LANGS = frozenset({"ru", "be", "uk"})
CYRILLIC_LANGS = frozenset({"ru", "bg", "new_cyr"})
DEVANAGARI_LANGS = frozenset({"hi"})
"""
    paddle_pipe_py = """
class Pipeline:
    def _get_ocr_model_names(self):
        SPECIFIC_LANGS = ["ch", "en", "korean", "japan", "new_spec"]
"""
    p_langs, p_groups = ocr_catalog.parse_paddle_upstream_languages(paddle_langs_py, paddle_pipe_py)
    assert "new_lat" in p_langs
    assert "new_cyr" in p_langs
    assert "new_spec" in p_langs
    assert "german" not in p_langs  # redundant full-name alias skipped
    assert "ru" in p_groups["eslav"] and "ru" not in p_groups["cyrillic"]

    class _DummyResp:
        def __init__(self, *, text="", json_data=None):
            self.text = text
            self._json = json_data
            self.ok = True

        def raise_for_status(self):
            return None

        def json(self):
            return self._json

    def fake_get(url, **_kwargs):
        if url == ocr_catalog.EASYOCR_CONFIG_RAW_URL:
            return _DummyResp(text=easyocr_py)
        if url == ocr_catalog.EASYOCR_READER_RAW_URL:
            return _DummyResp(text="")
        if url == ocr_catalog.PADDLE_LANGS_RAW_URL:
            return _DummyResp(text=paddle_langs_py)
        if url == ocr_catalog.PADDLE_OCR_PIPELINE_RAW_URL:
            return _DummyResp(text=paddle_pipe_py)
        if url == ocr_catalog.TESSDATA_CONTENTS_API_URL:
            return _DummyResp(
                json_data=[
                    {"name": "eng.traineddata"},
                    {"name": "osd.traineddata"},
                    {"name": "new_tess.traineddata"},
                    {"name": "../bad.traineddata"},
                ]
            )
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(neural.requests, "get", fake_get)
    monkeypatch.setattr(tesseract_setup.requests, "get", fake_get)

    assert "new_latin" in neural.fetch_available_neural_languages("EasyOCR")
    assert "new_latin" in ocr_catalog.language_codes("EasyOCR")

    assert "new_cyr" in neural.fetch_available_neural_languages("PaddleOCR")
    assert "new_cyr" in ocr_catalog.language_codes("PaddleOCR")
    assert ocr_catalog.paddle_model_names("new_cyr", variant="mobile")["text_recognition"] == "cyrillic_PP-OCRv5_mobile_rec"

    tess_langs = tesseract_setup.fetch_available_tessdata_languages()
    assert tess_langs == ["eng", "new_tess"]
    assert tesseract_setup.available_tessdata_languages() == ["eng", "new_tess"]


def test_parsed_language_catalog_is_reused_and_refreshed(tmp_path, monkeypatch):
    from screen_translate.core.ocr import catalog

    monkeypatch.setattr(catalog, "default_ocr_directory", lambda: tmp_path)
    parse = Mock(wraps=catalog._parse_language_cache)
    monkeypatch.setattr(catalog, "_parse_language_cache", parse)
    catalog.write_cached_languages("EasyOCR", ["en", "fr"], {"latin": ["fr"]})

    languages, groups, fresh = catalog.read_cached_languages("EasyOCR")
    assert fresh
    languages.clear()
    groups["latin"].clear()
    assert catalog.read_cached_languages("EasyOCR", max_age_seconds=0) == (["en", "fr"], {"latin": ["fr"]}, False)
    assert parse.call_count == 1

    catalog.write_cached_languages("EasyOCR", ["en", "ja"])
    assert catalog.read_cached_languages("EasyOCR") == (["en", "ja"], {}, True)
    assert parse.call_count == 2


def test_tesseract_dynamic_pycountry_alias_resolution():
    from screen_translate.core.ocr.language_compat import resolve_tesseract_language_code

    installed = ["eng", "tha", "vie", "ukr", "ell"]
    assert resolve_tesseract_language_code("th", installed) == "tha"
    assert resolve_tesseract_language_code("vi", installed) == "vie"
    assert resolve_tesseract_language_code("uk", installed) == "ukr"
    assert resolve_tesseract_language_code("el", installed) == "ell"
    assert resolve_tesseract_language_code("ja", installed) is None


def test_easyocr_and_unlimited_dynamic_models_cache_and_url_resolution(tmp_path, monkeypatch):
    from screen_translate.core.ocr import catalog as ocr_catalog
    from screen_translate.core.ocr import model_catalog, neural

    monkeypatch.setattr(ocr_catalog, "default_ocr_directory", lambda: tmp_path)
    monkeypatch.setattr(model_catalog, "default_ocr_directory", lambda: tmp_path)

    easyocr_cfg = """
detection_models = {
    'craft': {'filename': 'craft_mlt_25k.pth', 'url': 'https://github.com/JaidedAI/EasyOCR/releases/download/pre-v1.1.6/craft_mlt_25k.zip'},
    'dbnet18': {'filename': 'pretrained_ic15_res18.pt', 'url': 'https://github.com/JaidedAI/EasyOCR/releases/download/v1.6.0/pretrained_ic15_res18.zip'},
}
recognition_models = {
    'gen1': {'latin_g1': {'filename': 'latin.pth', 'url': 'https://example.com/latin.zip'}},
    'gen2': {'japanese_g2': {'filename': 'japanese_g2.pth', 'url': 'https://example.com/ja_g2.zip'}},
}
"""

    class _Resp:
        def __init__(self, *, text="", json_data=None, ok=True):
            self.text = text
            self._json = json_data
            self.ok = ok

        def raise_for_status(self):
            if not self.ok:
                raise RuntimeError("HTTP error")

        def json(self):
            return self._json

    def fake_get(url, **_kwargs):
        if url == ocr_catalog.EASYOCR_CONFIG_RAW_URL:
            return _Resp(text=easyocr_cfg)
        if url == "https://huggingface.co/api/models/PaddlePaddle/PP-OCRv6_medium_det":
            return _Resp(json_data={"id": "PaddlePaddle/PP-OCRv6_medium_det", "library_name": "paddleocr"})
        if url == "https://huggingface.co/api/models/PaddlePaddle/PP-OCRv6_medium_rec":
            return _Resp(json_data={"id": "PaddlePaddle/PP-OCRv6_medium_rec"})
        if url == "https://huggingface.co/api/models/baidu/Unlimited-OCR-2":
            return _Resp(json_data={"id": "baidu/Unlimited-OCR-2", "pipeline_tag": "image-text-to-text"})
        if url == "https://api.github.com/repos/JaidedAI/EasyOCR":
            return _Resp(json_data={"html_url": "https://github.com/JaidedAI/EasyOCR", "description": "EasyOCR repo"})
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(neural.requests, "get", fake_get)
    monkeypatch.setattr(model_catalog.requests, "get", fake_get)

    fetched = neural.fetch_easyocr_models()
    assert [m.id for m in fetched] == [
        "craft_standard",
        "dbnet18_standard",
        "craft_japanese_g2",
        "craft_latin_g1",
    ]
    cached, fresh, fetched_at = model_catalog.read_cached_engine_models("EasyOCR")
    assert fresh is True and fetched_at > 0 and len(cached) == 4
    assert model_catalog.easyocr_model_names("dbnet18_standard") == {
        "detect_network": "dbnet18",
        "recog_network": "standard",
    }

    custom_e = model_catalog.OCRModelSpec(
        engine="EasyOCR",
        id="custom_easy",
        label="Custom Easy",
        family="Custom",
        primary_model="dbnet18",
        secondary_model="japanese_g2",
        custom=True,
    )
    model_catalog.upsert_custom_engine_model("EasyOCR", custom_e)
    assert model_catalog.get_engine_models("EasyOCR")[0].id == "custom_easy"
    model_catalog.delete_custom_engine_model("EasyOCR", "custom_easy")
    assert all(m.id != "custom_easy" for m in model_catalog.get_engine_models("EasyOCR"))

    # URL/ID metadata resolver
    p_meta = model_catalog.resolve_model_metadata_from_input(
        "PaddleOCR",
        "https://huggingface.co/PaddlePaddle/PP-OCRv6_medium_det",
    )
    assert p_meta["primary_model"] == "PP-OCRv6_medium_det"
    assert p_meta["secondary_model"] == "PP-OCRv6_medium_rec"

    u_meta = model_catalog.resolve_model_metadata_from_input(
        "Unlimited OCR",
        "https://huggingface.co/baidu/Unlimited-OCR-2",
    )
    assert u_meta["primary_model"] == "baidu/Unlimited-OCR-2"
    assert u_meta["docs_url"] == "https://huggingface.co/baidu/Unlimited-OCR-2"

    g_meta = model_catalog.resolve_model_metadata_from_input(
        "EasyOCR",
        "https://github.com/JaidedAI/EasyOCR/releases/download/v1.6.0/custom_det.zip",
    )
    assert g_meta["primary_model"] == "custom_det"
    assert g_meta["summary"] == "EasyOCR repo"


def test_unified_model_selectors_and_language_table_updates_enabled(tmp_path, app, monkeypatch):
    from types import SimpleNamespace

    from screen_translate.config import settings as settings_module
    from screen_translate.config.settings import SettingsManager
    from screen_translate.core.ocr import catalog as ocr_catalog
    from screen_translate.core.ocr import model_catalog
    from screen_translate.ui.ocr_controller import OCRController
    from screen_translate.ui.pages.settings import neural_ocr as neural_ocr_mod
    from screen_translate.ui.pages.settings import unlimited_ocr as unlimited_ocr_mod
    from screen_translate.ui.pages.settings_page import SettingsPage

    monkeypatch.setattr(ocr_catalog, "default_ocr_directory", lambda: tmp_path)
    monkeypatch.setattr(model_catalog, "default_ocr_directory", lambda: tmp_path)
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh", lambda self, _eng: None)
    monkeypatch.setattr(OCRController, "ensure_versions_loaded", lambda self, _eng: None)
    monkeypatch.setattr(OCRController, "ensure_models_loaded", lambda self, _eng, *, force=False: None)
    monkeypatch.setattr(OCRController, "ensure_languages_loaded", lambda self, _eng, *, force=False: None)

    from screen_translate.ui.controller import AppController

    settings = SettingsManager()
    ctrl = AppController(settings)
    ocr_ctrl = ctrl.ocr
    ctrl_stub = SimpleNamespace(
        settings=settings,
        ocr=ocr_ctrl,
        reset_ocr_backend=lambda: None,
        main_window=None,
        translator_manager=SimpleNamespace(backends={}, get_backend=lambda *_a: None),
        hotkeys=None,
        sound=None,
        settings_page=None,
        active_ocr_backend_name=lambda: "Tesseract",
    )

    easy_page = neural_ocr_mod.NeuralOCRSettings(SimpleNamespace(controller=ctrl_stub, s=settings), "EasyOCR")
    u_page = unlimited_ocr_mod.UnlimitedOCRSettings(SimpleNamespace(controller=ctrl_stub, s=settings))
    sp = SettingsPage(ctrl)
    try:
        assert easy_page.variant is not None
        assert easy_page.model_selector.selected_id() == "craft_standard"
        easy_page.variant.setCurrentIndex(1)
        assert settings.get("easyocr_variant") == "dbnet18_standard"

        assert u_page.model_selector.selected_id() == "baidu/Unlimited-OCR-2"
        ocr_ctrl.models_catalog_loaded.emit(
            ocr_catalog.UNLIMITED_OCR_ENGINE,
            {
                "models": model_catalog.unlimited_model_specs_from_ids(["org/Custom-Unlimited-OCR", "baidu/Unlimited-OCR-2"]),
                "source": "live",
                "refreshing": False,
            },
        )
        assert u_page.model_combo.itemData(0) == "org/Custom-Unlimited-OCR"

        # Verify Tesseract language_table never gets stuck with updatesEnabled == False on SettingsPage open.
        sp.resize(960, 760)
        sp.show()
        sp.open_ocr_setup("Tesseract")
        app.processEvents()
        from screen_translate.ui.pages.settings.ocr import TesseractSettings

        ts = sp.findChild(TesseractSettings)
        assert ts is not None
        assert ts.language_table.updatesEnabled() is True
        assert ts.language_table.rowCount() > 0
        ocr_ctrl.languages_catalog_loaded.emit("Tesseract", {"languages": ["eng", "jpn"], "refreshing": False})
        assert ts.language_table.updatesEnabled() is True
    finally:
        easy_page.close()
        easy_page.deleteLater()
        u_page.close()
        u_page.deleteLater()
        sp.close()
        sp.deleteLater()
        ocr_ctrl._closed = True
        ocr_ctrl.deleteLater()
        app.processEvents()


def test_managed_process_send_broken_pipe_reports_worker_output_instead_of_errno22():
    proc = ManagedProcess(
        [sys.executable, "-c", "import sys; print('worker startup boom', file=sys.stderr); sys.exit(3)"],
        label="PaddleOCR",
    )
    try:
        # Either poll() catches the early exit or a large write hits broken-pipe Errno 22.
        with pytest.raises(OCRError) as exc_info:
            proc.send("x" * 20000)
        msg = str(exc_info.value)
        assert "Invalid argument" not in msg
        assert ("exit code 3" in msg) or ("worker startup boom" in msg) or ("worker stopped" in msg)
    finally:
        proc.stop()


def test_managed_process_stop_ignores_broken_stdin_close_error():
    import time

    proc = ManagedProcess([sys.executable, "-c", "import sys; sys.exit(1)"], label="PaddleOCR")
    for _ in range(40):
        if proc.process.poll() is not None:
            break
        time.sleep(0.025)
    proc.stop()


def test_clean_worker_env_strips_parent_python_vars():
    from screen_translate.core.ocr.process import clean_worker_env

    cleaned = clean_worker_env(
        {
            "PATH": "C:\\Windows\\System32",
            "PYTHONHOME": "C:\\FrozenApp",
            "PYTHONPATH": "C:\\FrozenApp\\lib",
            "PYTHONSTARTUP": "hook.py",
            "PYTHONNOUSERSITE": "1",
            "_MEIPASS2": "C:\\Temp\\_MEI123",
            "__COMPAT_LAYER": "RunAsInvoker",
            "KEEP_ME": "yes",
        }
    )
    assert cleaned == {"PATH": "C:\\Windows\\System32", "KEEP_ME": "yes"}


def test_venv_worker_command_bypasses_windows_trampoline(tmp_path, monkeypatch):
    from screen_translate.core.ocr import process as ocr_proc

    monkeypatch.setattr(ocr_proc.os, "name", "nt")
    base_dir = tmp_path / "base_py"
    base_dir.mkdir()
    real_py = base_dir / "python.exe"
    real_py.write_bytes(b"py")

    venv_dir = tmp_path / "venv"
    venv_py = venv_dir / "Scripts" / "python.exe"
    venv_py.parent.mkdir(parents=True)
    venv_py.write_bytes(b"trampoline")
    site_pkg = venv_dir / "Lib" / "site-packages"
    site_pkg.mkdir(parents=True)
    (venv_dir / "pyvenv.cfg").write_text(f"home = {base_dir}\n", encoding="utf-8")

    script = tmp_path / "worker.py"
    script.write_text("print('ok')\n", encoding="utf-8")

    cmd, env = ocr_proc.venv_worker_command(
        venv_py,
        script,
        "--check",
        base_env={"PATH": "C:\\Windows", "__COMPAT_LAYER": "RunAsInvoker"},
    )
    assert cmd[0] == str(real_py.resolve())
    assert cmd[1:3] == ["-u", "-c"]
    assert "site.addsitedir" in cmd[3]
    assert cmd[-1] == "--check"
    assert env["VIRTUAL_ENV"] == str(venv_dir.resolve())
    assert "__COMPAT_LAYER" not in env

    # Without pyvenv.cfg, falls back to direct executable invocation
    (venv_dir / "pyvenv.cfg").unlink()
    cmd_fb, _ = ocr_proc.venv_worker_command(venv_py, script, "--check")
    assert cmd_fb == [str(venv_py), "-u", str(script), "--check"]


def test_resolve_windows_venv_base_falls_back_to_concrete_uv_sibling(tmp_path, monkeypatch):
    from screen_translate.core.ocr import process as ocr_proc

    monkeypatch.setattr(ocr_proc.os, "name", "nt")
    uv_py_root = tmp_path / "uv_python"
    uv_py_root.mkdir()
    # Missing/untraversable junction target in pyvenv.cfg, with concrete sibling dirs present.
    junction_home = uv_py_root / "cpython-3.13-windows-x86_64-none"
    older = uv_py_root / "cpython-3.13.9-windows-x86_64-none"
    older.mkdir()
    (older / "python.exe").write_bytes(b"old")
    newer = uv_py_root / "cpython-3.13.11-windows-x86_64-none"
    newer.mkdir()
    (newer / "python.exe").write_bytes(b"new")

    venv_dir = tmp_path / "venv"
    venv_py = venv_dir / "Scripts" / "python.exe"
    venv_py.parent.mkdir(parents=True)
    venv_py.write_bytes(b"trampoline")
    (venv_dir / "Lib" / "site-packages").mkdir(parents=True)
    (venv_dir / "pyvenv.cfg").write_text(f"home = {junction_home}\n", encoding="utf-8")

    resolved = ocr_proc._resolve_windows_venv_base(venv_py)
    assert resolved is not None
    assert resolved[0] == (newer / "python.exe").resolve()


def test_installed_neural_variants_only_probes_existing_markers(tmp_path, monkeypatch):
    cfg = NeuralOCRConfig("PaddleOCR", model_directory=str(tmp_path / "models"), device="cpu", variant="mobile")
    calls: list[str] = []
    orig_check = neural._marker_files_ready_at

    def spy_check(root, marker_path, recognizer="", **kwargs):
        calls.append(marker_path.name)
        return orig_check(root, marker_path, recognizer, **kwargs)

    monkeypatch.setattr(neural, "_marker_files_ready_at", spy_check)

    # No ready/ directory -> zero marker file reads
    assert neural.installed_neural_variants(cfg) == {}
    assert calls == []

    # One marker file -> only that marker file is read
    weight = cfg.model_root / "dummy.pdparams"
    weight.parent.mkdir(parents=True, exist_ok=True)
    weight.write_bytes(b"ok")
    marker = neural.model_marker(cfg, "en")
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text('["dummy.pdparams"]', encoding="utf-8")

    result = neural.installed_neural_variants(cfg)
    assert result == {"mobile": ["en"]}
    assert calls == [marker.name]


def test_easyocr_inventory_checks_shared_weights_once_per_probe(config, monkeypatch):
    weight = config.model_root / "shared.pth"
    weight.parent.mkdir(parents=True)
    weight.write_bytes(b"weights")
    for language in ("en", "fr"):
        marker = neural.model_marker(config, language)
        marker.parent.mkdir(exist_ok=True)
        marker.write_text('["shared.pth"]', encoding="utf-8")

    check = Mock(wraps=neural._model_file_ready)
    monkeypatch.setattr(neural, "_model_file_ready", check)
    installed = neural.installed_neural_variants(config)["craft_standard"]
    assert "en" in installed and "fr" in installed and "de" in installed
    assert "ja" not in installed
    check.assert_called_once()
    weight.unlink()
    assert neural.installed_neural_variants(config) == {}
    assert check.call_count == 2


def test_paddle_prepare_repairs_incomplete_russian_model(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from screen_translate.core.ocr import runtime_worker

    models = neural.paddle_model_names("ru")
    official = tmp_path / "paddlex" / "official_models"
    det_dir = official / models["text_detection"]
    rec_dir = official / models["text_recognition"]
    det_dir.mkdir(parents=True)
    lock = rec_dir / ".cache" / "huggingface" / "download" / "inference.json.lock"
    lock.parent.mkdir(parents=True)
    lock.touch()
    filenames = ("inference.yml", "inference.json", "inference.pdiparams")
    for filename in filenames:
        (det_dir / filename).write_bytes(b"ok")
    (rec_dir / "inference.yml").write_bytes(b"partial")
    (rec_dir / "inference.pdiparams").touch()

    def download(**options):
        assert options["text_recognition_model_name"] == "eslav_PP-OCRv5_mobile_rec"
        assert "text_recognition_model_dir" not in options
        assert options["text_detection_model_dir"] == str(det_dir)
        assert not rec_dir.exists()
        lock.parent.mkdir(parents=True)
        lock.touch()
        for filename in filenames:
            (rec_dir / filename).write_bytes(b"ok")

    paddle = Mock(side_effect=download)
    monkeypatch.setitem(sys.modules, "paddleocr", SimpleNamespace(PaddleOCR=paddle))
    request = {
        "operation": "prepare",
        "config": {
            "engine": "PaddleOCR", "model_root": str(tmp_path), "paddle_models": models,
            "cpu_threads": 2, "device": "cpu", "orientation": False,
        },
    }
    result = runtime_worker.EngineSession().run(request)
    paddle.assert_called_once()
    assert set(result["files"]) == {
        str((directory / filename).relative_to(tmp_path))
        for directory in (det_dir, rec_dir) for filename in filenames
    }


def test_paddle_manifest_ignores_hf_lock_files_and_shares_unified_languages(tmp_path, monkeypatch):
    from screen_translate.core.ocr import catalog

    monkeypatch.setattr(catalog, "default_ocr_directory", lambda: tmp_path)
    catalog.write_cached_paddle_models(catalog.parse_paddle_hf_models(
        ["PP-OCRv6_medium_det", "PP-OCRv6_medium_rec"]
    ))

    cfg_v6 = NeuralOCRConfig("PaddleOCR", model_directory=str(tmp_path), device="cpu", variant="ppocrv6_medium")
    model_dir = cfg_v6.model_root / "paddlex" / "official_models" / "eslav_PP-OCRv5_mobile_rec"
    cache_lock = model_dir / ".cache" / "huggingface" / "download" / "inference.json.lock"
    cache_lock.parent.mkdir(parents=True)
    cache_lock.write_bytes(b"")
    real_weight = model_dir / "inference.pdiparams"
    real_weight.write_bytes(b"weights")

    # Legacy manifest with 0-byte .cache/*.lock entry + real weight stays ready for ru/uk/be
    rel_lock = str(cache_lock.relative_to(cfg_v6.model_root))
    rel_weight = str(real_weight.relative_to(cfg_v6.model_root))
    ru_marker = neural.model_marker(cfg_v6, "ru")
    ru_marker.parent.mkdir(parents=True, exist_ok=True)
    ru_marker.write_text(json.dumps([rel_lock, rel_weight]), encoding="utf-8")

    assert neural.model_ready(cfg_v6, "ru") is True
    assert neural.model_ready(cfg_v6, "uk") is True
    assert neural.model_ready(cfg_v6, "be") is True
    assert neural.model_ready(cfg_v6, "korean") is False

    # Unified PP-OCRv6 en download covers sibling unified languages (japan/fr) without enabling mobile
    en_marker = neural.model_marker(cfg_v6, "en")
    unified_weight = model_dir.parent / "PP-OCRv6_medium_rec" / "inference.pdiparams"
    unified_weight.parent.mkdir()
    unified_weight.write_bytes(b"weights")
    en_marker.write_text(json.dumps([str(unified_weight.relative_to(cfg_v6.model_root))]), encoding="utf-8")
    neural.model_marker(cfg_v6, "korean").write_text(json.dumps(["missing.pdiparams"]), encoding="utf-8")
    neural.model_marker(cfg_v6, "pi").write_text(en_marker.read_text(encoding="utf-8"), encoding="utf-8")
    assert neural.model_ready(cfg_v6, "japan") is True
    assert neural.model_ready(cfg_v6, "fr") is True
    cfg_mobile = replace(cfg_v6, variant="mobile")
    assert neural.model_ready(cfg_mobile, "en") is False
    variants = neural.installed_neural_variants(cfg_v6)
    assert "ru" in variants["ppocrv6_medium"]
    assert "fr" in variants["ppocrv6_medium"]
    assert "korean" not in variants["ppocrv6_medium"]
    assert "pi" not in variants["ppocrv6_medium"]
    assert "mobile" not in variants

    (cfg_v6.model_root / ".screen-translate-models").touch()
    neural.NeuralOCRBackend(cfg_v6).delete_language("uk")
    assert not ru_marker.exists()
    assert not real_weight.exists()
    assert neural.model_ready(cfg_v6, "fr")


@pytest.mark.parametrize("theme_name", ["LIGHT", "DARK"])
def test_paddle_language_table_updates_dynamically_with_model_selection(app, monkeypatch, tmp_path, theme_name):
    from types import SimpleNamespace

    from qfluentwidgets import Theme, qconfig, setTheme

    from screen_translate.config import settings as settings_module
    from screen_translate.config.settings import SettingsManager
    from screen_translate.core.ocr import catalog
    from screen_translate.ui.ocr_controller import OCRController
    from screen_translate.ui.pages.settings import neural_ocr as settings_page

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(catalog, "default_ocr_directory", lambda: tmp_path)
    catalog.write_cached_paddle_models(catalog.parse_paddle_hf_models([
        "PP-OCRv6_medium_det", "PP-OCRv6_medium_rec", "PP-OCRv5_mobile_det", "PP-OCRv5_mobile_rec",
    ]))
    monkeypatch.setattr(OCRController, "refresh", lambda *_args: None)
    s = SettingsManager()
    s.set("paddleocr_variant", "ppocrv6_medium")
    s.set("paddleocr_model_directory", str(tmp_path / "models"))
    ctrl = OCRController(s)
    ctrl.status["PaddleOCR"] = {
        "languages": ["en", "ru", "korean"],
        "runtime_ready": True,
        "downloaded": ["en"],
        "installed_variants": {"ppocrv6_medium": ["en"], "mobile": []},
        "runtimes": {
            "cpu": {
                "runtime_ready": True,
                "downloaded": ["en"],
                "installed_variants": {"ppocrv6_medium": ["en"], "mobile": []},
            },
            "gpu": {"runtime_ready": False, "downloaded": [], "installed_variants": {}},
        },
        "config": {},
    }
    dummy_dialog = SimpleNamespace(s=s, controller=SimpleNamespace(settings=s, ocr=ctrl))
    original_theme = qconfig.theme
    setTheme(getattr(Theme, theme_name), save=False)
    page = settings_page.NeuralOCRSettings(dummy_dialog, "PaddleOCR")
    try:
        from PyQt6.QtCore import Qt

        assert page.language_table.columnCount() == 5
        table = page.language_table

        def rows():
            return {table.item(row, 1).data(Qt.ItemDataRole.UserRole): row for row in range(table.rowCount())}

        def row_codes(model_name: str) -> tuple[str, ...]:
            return tuple(table.item(rows()[model_name], 1).data(Qt.ItemDataRole.UserRole + 2) or ())

        def row_lang_text(row_idx: int) -> str:
            from PyQt6.QtWidgets import QLabel

            cell = table.cellWidget(row_idx, 2)
            if cell is not None:
                lbl = cell.findChild(QLabel, "PackLanguagesSummary")
                if lbl is not None:
                    return lbl.text()
            return table.item(row_idx, 2).text()

        # Unified PP-OCRv6 Medium shows a single recognition model pack covering all native languages.
        assert list(rows()) == ["PP-OCRv6_medium_rec"]
        assert "en" in row_codes("PP-OCRv6_medium_rec")
        assert "japan" in row_codes("PP-OCRv6_medium_rec")
        assert "ru" not in row_codes("PP-OCRv6_medium_rec")
        v6_row = rows()["PP-OCRv6_medium_rec"]
        assert "50 languages" in row_lang_text(v6_row)
        view_btn = table.cellWidget(v6_row, 2).findChild(settings_page.TransparentPushButton, "PackLanguagesViewButton")
        assert view_btn is not None and "50" in view_btn.text()

        # Clicking the searchable languages modal shows and filters all 50 included languages.
        modal = settings_page.PackLanguagesDialog(
            "PaddleOCR", "PP-OCRv6_medium_rec", row_codes("PP-OCRv6_medium_rec")
        )
        try:
            assert modal.table.rowCount() == 50
            modal.search_edit.setText("japan")
            assert modal.table.rowCount() == 1
            assert modal.table.item(0, 1).text() == "japan"
            modal.search_edit.setText("Indonesian")
            assert modal.table.rowCount() == 1
            assert modal.table.item(0, 1).text() == "id"
        finally:
            modal.close()
            modal.deleteLater()

        assert "ru" not in ctrl.languages("PaddleOCR")
        page.language_search.setText("Russian")
        page._refresh_language_table()
        russian_row = rows()["eslav_PP-OCRv5_mobile_rec"]
        assert "Russian (ru)" in row_lang_text(russian_row)
        assert table.item(russian_row, 3).text() == "Requires another model"
        assert not table.item(russian_row, 0).flags() & Qt.ItemFlag.ItemIsUserCheckable
        assert not page.download.isEnabled()

        assert page.allow_other_recognizers is not None
        page.allow_other_recognizers.setChecked(True)
        assert "ru" in ctrl.languages("PaddleOCR")
        table.item(rows()["eslav_PP-OCRv5_mobile_rec"], 0).setCheckState(Qt.CheckState.Checked)
        box = Mock()
        prompt = Mock(return_value=box)
        download = Mock()
        monkeypatch.setattr(settings_page, "MessageBox", prompt)
        monkeypatch.setattr(ctrl, "download_languages", download)
        box.exec.return_value = False
        page.download_models()
        title, body, _ = prompt.call_args.args
        assert "other recognition models" in title
        assert "eslav_PP-OCRv5_mobile_rec" in body and "Russian" in body
        assert "text detection" in body
        download.assert_not_called()
        box.exec.return_value = True
        page.download_models()
        rep_code = table.item(rows()["eslav_PP-OCRv5_mobile_rec"], 1).data(Qt.ItemDataRole.UserRole + 1)
        download.assert_called_once_with("PaddleOCR", [rep_code])

        page.language_search.clear()
        page.model_selector.select_id("mobile", emit=True)
        assert not page.allow_other_recognizers.isChecked()
        assert "en_PP-OCRv5_mobile_rec" in rows()
        assert "eslav_PP-OCRv5_mobile_rec" in rows()
        assert table.item(rows()["eslav_PP-OCRv5_mobile_rec"], 3).text() == "Not downloaded"
        page.model_selector.select_id("ppocrv6_medium", emit=True)
        assert page.allow_other_recognizers.isChecked()
        page.allow_other_recognizers.setChecked(False)
        assert "eslav_PP-OCRv5_mobile_rec" not in rows()
    finally:
        ctrl._closed = True
        page.deleteLater()
        ctrl.deleteLater()
        app.processEvents()
        setTheme(original_theme, save=False)


@pytest.mark.parametrize("theme_name", ["LIGHT", "DARK"])
def test_easyocr_language_table_and_resolution_follow_recognizer(app, monkeypatch, tmp_path, theme_name):
    from types import SimpleNamespace

    from PIL import Image
    from PyQt6.QtCore import Qt
    from qfluentwidgets import Theme, qconfig, setTheme

    from screen_translate.config import settings as settings_module
    from screen_translate.core.ocr import catalog, model_catalog
    from screen_translate.ui.ocr_controller import OCRController
    from screen_translate.ui.pages.settings.neural_ocr import NeuralOCRSettings

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(catalog, "default_ocr_directory", lambda: tmp_path)
    monkeypatch.setattr(model_catalog, "default_ocr_directory", lambda: tmp_path)
    monkeypatch.setattr(OCRController, "refresh", lambda *_args: None)
    models = model_catalog.parse_easyocr_config_models(
        "detection_models = {'craft': {}, 'dbnet18': {}}\n"
        "recognition_models = {'gen2': {'english_g2': {}, 'cyrillic_g2': {}}}\n"
    )
    model_catalog.write_cached_engine_models("EasyOCR", models)
    settings = settings_module.SettingsManager()
    settings.set("easyocr_model_directory", str(tmp_path / "models"))
    ctrl = OCRController(settings)
    dialog = SimpleNamespace(s=settings, controller=SimpleNamespace(ocr=ctrl))
    original_theme = qconfig.theme
    setTheme(getattr(Theme, theme_name), save=False)
    page = NeuralOCRSettings(dialog, "EasyOCR")
    try:
        def visible_codes() -> set[str]:
            table = page.language_table
            result: set[str] = set()
            for row in range(table.rowCount()):
                result.update(table.item(row, 1).data(Qt.ItemDataRole.UserRole + 2) or ())
            return result

        def visible_models() -> list[str]:
            table = page.language_table
            return [str(table.item(row, 1).data(Qt.ItemDataRole.UserRole)) for row in range(table.rowCount())]

        assert {"en", "fr", "ru"} <= visible_codes()
        assert {"english_g2", "latin_g2", "cyrillic_g2"} <= set(visible_models())
        assert not page.allow_other_recognizers.isHidden()
        assert not page.allow_other_recognizers.isEnabled()
        assert "automatically" in page.model_languages_hint.text()
        page.model_selector.select_id("dbnet18_standard", emit=True)
        assert {"en", "fr", "ru"} <= visible_codes()
        page.model_selector.select_id("craft_english_g2", emit=True)
        assert page.allow_other_recognizers.isEnabled()
        assert visible_models() == ["english_g2"]
        assert visible_codes() == {"en"} == set(ctrl.languages("EasyOCR"))
        with pytest.raises(ValueError, match="supported languages"):
            ctrl.download_languages("EasyOCR", ["ru"])
        page.language_search.setText("Russian")
        page._refresh_language_table()
        assert visible_models() == ["cyrillic_g2"]
        assert "ru" in visible_codes()
        assert page.language_table.item(0, 1).text() == "cyrillic_g2"
        from PyQt6.QtWidgets import QLabel

        summary_lbl = page.language_table.cellWidget(0, 2).findChild(QLabel, "PackLanguagesSummary")
        assert summary_lbl is not None and "Russian (ru)" in summary_lbl.text()
        assert page.language_table.item(0, 3).text() == "Requires another model"
        page.allow_other_recognizers.setChecked(True)
        assert "ru" in ctrl.languages("EasyOCR")
        cfg = ctrl.config("EasyOCR")
        backend = neural.NeuralOCRBackend(cfg)
        weight = cfg.model_root / "weights" / "cyrillic_g2.pth"
        weight.parent.mkdir(parents=True)
        weight.write_bytes(b"weights")
        child = Mock()
        child.process.poll.return_value = None
        backend._child = child
        monkeypatch.setattr(backend, "_runtime_ready", lambda: True)
        child.receive.return_value = iter(['SCREEN_TRANSLATE_OCR:{"ok": true, "files": ["weights/cyrillic_g2.pth"]}'])
        backend.prepare("ru", threading.Event(), lambda _message: None)
        request = json.loads(child.send.call_args.args[0])
        assert request["config"]["easyocr_models"] == {"detect_network": "craft", "recog_network": "standard"}
        installed_langs = neural.installed_neural_variants(cfg)[cfg.variant]
        assert "ru" in installed_langs and "uk" in installed_langs
        assert "en" not in installed_langs

        child.receive.return_value = iter(['SCREEN_TRANSLATE_OCR:{"ok": true, "text": "Привет"}'])
        assert backend.recognize(Image.new("RGB", (1, 1)), "ru", threading.Event()) == "Привет"
        request = json.loads(child.send.call_args.args[0])
        assert request["config"]["easyocr_models"] == {"detect_network": "craft", "recog_network": "standard"}

        child.receive.return_value = iter(['SCREEN_TRANSLATE_OCR:{"ok": true, "files": ["weights/english_g2.pth"]}'])
        backend.prepare("en", threading.Event(), lambda _message: None)
        request = json.loads(child.send.call_args.args[0])
        assert request["config"]["easyocr_models"]["recog_network"] == "english_g2"
        page.language_search.clear()
        page.model_selector.select_id("craft_cyrillic_g2", emit=True)
        assert not page.allow_other_recognizers.isChecked()
        assert visible_models() == ["cyrillic_g2"]
        assert {"en", "ru", "uk"} <= visible_codes()
        assert "fr" not in visible_codes()
        config = ctrl.config("EasyOCR")
        supported = config.supported_languages()
        assert catalog.resolve_neural_language("EasyOCR", "ru", config.language, {}, supported=supported) == "ru"
        assert catalog.resolve_neural_language("EasyOCR", "fr", config.language, {}, supported=supported) is None
        page.model_selector.select_id("craft_english_g2", emit=True)
        assert page.allow_other_recognizers.isChecked()
        page.allow_other_recognizers.setChecked(False)
        assert "ru" not in ctrl.languages("EasyOCR")
    finally:
        page.deleteLater()
        ctrl.deleteLater()
        app.processEvents()
        setTheme(original_theme, save=False)


def test_download_languages_deduplicates_shared_recognition_models(app, monkeypatch, tmp_path):
    from screen_translate.config import settings as settings_module
    from screen_translate.core.ocr import catalog
    from screen_translate.ui.ocr_controller import OCRController

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(catalog, "default_ocr_directory", lambda: tmp_path)
    catalog.write_cached_paddle_models(
        catalog.parse_paddle_hf_models(["PP-OCRv6_small_det", "PP-OCRv6_small_rec"])
    )
    monkeypatch.setattr(OCRController, "refresh", lambda *_args: None)
    s = settings_module.SettingsManager()
    s.set("paddleocr_variant", "ppocrv6_small")
    s.set("paddleocr_model_directory", str(tmp_path / "models"))
    ctrl = OCRController(s)
    prepared: list[str] = []

    class _FakeBackend:
        def prepare(self, language, _cancel, _progress, *, report=None):
            prepared.append(language)

    monkeypatch.setattr(ctrl, "_neural", lambda _cfg: _FakeBackend())
    captured_fn = {}

    def fake_start(_engine, _action, fn):
        captured_fn["fn"] = fn
        return True

    monkeypatch.setattr(ctrl, "_start", fake_start)
    try:
        assert ctrl.download_languages("PaddleOCR", ["en", "fr", "id", "japan"])
        captured_fn["fn"](threading.Event(), lambda _msg: None)
        assert prepared == ["en"]
    finally:
        ctrl._closed = True
        ctrl.deleteLater()


def test_dynamic_upstream_model_language_parsers_drive_catalog(tmp_path, monkeypatch):
    from screen_translate.core.ocr import catalog, model_catalog

    monkeypatch.setattr(catalog, "default_ocr_directory", lambda: tmp_path)
    monkeypatch.setattr(model_catalog, "default_ocr_directory", lambda: tmp_path)

    # 1. PaddleOCR upstream langs.py + ocr.py dynamically drives PP-OCRv6 & future PP-OCRv7 languages
    langs_src = """
LATIN_LANGS = frozenset({"fr", "de", "pi", "new_lat"})
ARABIC_LANGS = frozenset({"ar"})
ESLAV_LANGS = frozenset({"ru"})
CYRILLIC_LANGS = frozenset({"ru", "bg"})
DEVANAGARI_LANGS = frozenset({"hi"})
"""
    ocr_src = """
_PPOCRV6_UNSUPPORTED_LATIN_LANGS = frozenset({"pi"})
_PPOCRV6_LANGS = frozenset({"ch", "en", "japan"}) | (LATIN_LANGS - _PPOCRV6_UNSUPPORTED_LATIN_LANGS)
_PPOCRV7_LANGS = frozenset({"ch", "en", "korean", "new_v7"}) | LATIN_LANGS
class PaddleOCR:
    def _get_ocr_model_names(self, lang, ver):
        SPECIFIC_LANGS = ["ch", "en", "japan", "korean"]
"""
    all_langs, groups, version_langs = catalog.parse_paddle_upstream_catalog(langs_src, ocr_src)
    assert "new_lat" in groups["latin"]
    assert "new_lat" in version_langs["6"]
    assert "pi" not in version_langs["6"]
    assert "new_v7" in version_langs["7"]
    catalog.write_cached_languages("PaddleOCR", all_langs, groups=groups, version_langs=version_langs)
    catalog.write_cached_paddle_models(
        catalog.parse_paddle_hf_models(["PP-OCRv7_small_det", "PP-OCRv7_small_rec"])
    )
    spec_v7 = catalog.paddle_model_spec("ppocrv7_small")
    recs_v7 = catalog.paddle_recognition_models(all_langs, spec_v7)
    assert recs_v7["new_v7"] == "PP-OCRv7_small_rec"
    assert recs_v7["korean"] == "PP-OCRv7_small_rec"

    # 2. EasyOCR upstream easyocr.py dynamically drives standard recognizers & model languages
    easy_groups = {
        "latin": ["en", "fr", "de"],
        "cyrillic": ["ru", "uk"],
        "other": ["ja", "vi_custom"],
    }
    easy_reader_src = """
class Reader:
    def __init__(self, lang_list):
        if lang_list == ['en']:
            model = recognition_models['gen2']['english_g2']
        elif 'ja' in lang_list:
            model = recognition_models['gen2']['japanese_g2']
        elif 'vi_custom' in lang_list:
            model = recognition_models['gen2']['viet_g2']
        elif set(lang_list) & set(cyrillic_lang_list):
            model = recognition_models['gen2']['cyrillic_g2']
        else:
            model = recognition_models['gen2']['latin_g2']
"""
    easy_recs = catalog.parse_easyocr_standard_recognizers(easy_reader_src, easy_groups)
    assert easy_recs["en"] == "english_g2"
    assert easy_recs["vi_custom"] == "viet_g2"
    assert easy_recs["ru"] == "cyrillic_g2"
    assert easy_recs["fr"] == "latin_g2"
    catalog.write_cached_languages(
        "EasyOCR",
        sorted(easy_recs),
        groups=easy_groups,
        recognizers=easy_recs,
    )
    assert model_catalog.easyocr_standard_recognizers()["vi_custom"] == "viet_g2"


def test_profile_languages_section_refresh_and_manual_crud(app, monkeypatch, tmp_path):
    from types import SimpleNamespace

    from PyQt6.QtCore import Qt

    from screen_translate.config import settings as settings_module
    from screen_translate.config.settings import SettingsManager
    from screen_translate.core.ocr import catalog
    from screen_translate.ui.ocr_controller import OCRController
    from screen_translate.ui.pages.settings import neural_ocr as settings_page

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(catalog, "default_ocr_directory", lambda: tmp_path)
    catalog.write_cached_paddle_models(
        catalog.parse_paddle_hf_models([
            "PP-OCRv6_small_det", "PP-OCRv6_small_rec", "PP-OCRv5_mobile_det", "PP-OCRv5_mobile_rec",
        ])
    )
    monkeypatch.setattr(OCRController, "refresh", lambda *_args: None)
    s = SettingsManager()
    s.set("paddleocr_variant", "ppocrv6_small")
    s.set("paddleocr_model_directory", str(tmp_path / "models"))
    ctrl = OCRController(s)
    refresh_models_spy = Mock()
    refresh_langs_spy = Mock()
    monkeypatch.setattr(ctrl, "ensure_paddle_models_loaded", refresh_models_spy)
    monkeypatch.setattr(ctrl, "ensure_languages_loaded", refresh_langs_spy)

    dummy_dialog = SimpleNamespace(s=s, controller=SimpleNamespace(settings=s, ocr=ctrl))
    page = settings_page.NeuralOCRSettings(dummy_dialog, "PaddleOCR")
    try:
        # Profile Languages group sits below Step 2 downloader and above Setup status
        top_layout = page.layout()
        titles = [
            top_layout.itemAt(i).widget().title()
            for i in range(top_layout.count())
            if top_layout.itemAt(i).widget() is not None and hasattr(top_layout.itemAt(i).widget(), "title")
        ]
        assert titles.index("Step 2: Languages & Models") < titles.index("Profile Languages") < titles.index("Setup status")
        assert page.profile_languages_table.rowCount() == 50

        # Refresh button fetches both upstream models and languages
        page.refresh_profile_languages_button.click()
        refresh_models_spy.assert_called_once_with(force=True)
        refresh_langs_spy.assert_called_once_with("PaddleOCR", force=True)

        # Adding a manual language scopes it to ppocrv6_small and surfaces it in both tables & supported_languages()
        entry = catalog.CustomProfileLanguage(key="zh_hk", name="Cantonese")
        catalog.upsert_custom_profile_language("PaddleOCR", "ppocrv6_small", entry)
        page._language_table_render_key = None
        page._profile_languages_render_key = None
        page.refresh()

        assert "zh_hk" in ctrl.config("PaddleOCR", profile="ppocrv6_small").supported_languages()
        assert "zh_hk" not in ctrl.config("PaddleOCR", profile="mobile").supported_languages()
        assert page.profile_languages_table.rowCount() == 51
        assert page.profile_languages_table.item(0, 0).text() == "Cantonese"
        assert page.profile_languages_table.item(0, 1).text() == "zh_hk"
        assert page.profile_languages_table.item(0, 2).text() == "PP-OCRv6_small_rec"
        assert page.profile_languages_table.item(0, 3).text() == "Manual"
        assert page.profile_languages_table.cellWidget(0, 4) is not None

        # Search filters the Profile Languages table by name or key
        page.profile_language_search.setText("Cantonese")
        page._refresh_profile_languages_table()
        assert page.profile_languages_table.rowCount() == 1
        assert page.profile_languages_table.item(0, 1).data(Qt.ItemDataRole.UserRole) == "zh_hk"

        # Editing and deleting manual language updates storage and table cleanly
        catalog.upsert_custom_profile_language(
            "PaddleOCR", "ppocrv6_small", catalog.CustomProfileLanguage(key="zh_yue", name="Yue Chinese"), previous_key="zh_hk"
        )
        page.profile_language_search.clear()
        page._profile_languages_render_key = None
        page._refresh_profile_languages_table()
        assert page.profile_languages_table.item(0, 0).text() == "Yue Chinese"
        assert page.profile_languages_table.item(0, 1).text() == "zh_yue"

        catalog.delete_custom_profile_language("PaddleOCR", "ppocrv6_small", "zh_yue")
        page._profile_languages_render_key = None
        page._refresh_profile_languages_table()
        assert page.profile_languages_table.rowCount() == 50
    finally:
        ctrl._closed = True
        page.deleteLater()
        ctrl.deleteLater()
        app.processEvents()
