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
