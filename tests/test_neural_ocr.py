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
    monkeypatch.setattr(neural, "language_codes", lambda _engine: ["en", "ja", "fr"])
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
    (det_dir / "inference.pdmodel").write_bytes(b"ok")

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
    orig_ready = neural.model_ready

    def spy_ready(c: NeuralOCRConfig, lang: str) -> bool:
        calls.append(f"{c.variant}:{lang}")
        return orig_ready(c, lang)

    monkeypatch.setattr(neural, "model_ready", spy_ready)

    # No ready/ directory -> zero model_ready calls
    assert neural.installed_neural_variants(cfg) == {}
    assert calls == []

    # One marker file -> only that variant/language is checked via model_ready
    weight = cfg.model_root / "dummy.pdparams"
    weight.parent.mkdir(parents=True, exist_ok=True)
    weight.write_bytes(b"ok")
    marker = neural.model_marker(cfg, "en")
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text('["dummy.pdparams"]', encoding="utf-8")

    result = neural.installed_neural_variants(cfg)
    assert result == {"mobile": ["en"]}
    assert calls == ["mobile:en"]
