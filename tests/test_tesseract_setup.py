"""Tests for in-app Tesseract setup, tessdata downloads, and executable discovery."""

from __future__ import annotations

import os
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from screen_translate.core.ocr import tesseract as tess_mod
from screen_translate.core.ocr import tesseract_setup
from screen_translate.core.ocr.base import OCRError
from screen_translate.ui.ocr_controller import OCRController


def test_find_tesseract_executable_checks_custom_path_and_resets(monkeypatch, tmp_path):
    exe = tmp_path / "tesseract.exe"
    exe.write_text("stub", encoding="utf-8")

    assert tess_mod.find_tesseract_executable(str(exe)) == str(exe)
    assert tess_mod.find_tesseract_executable(str(tmp_path / "missing.exe")) is None

    import pytesseract

    pytesseract.pytesseract.tesseract_cmd = str(tmp_path / "stale.exe")
    monkeypatch.setattr(tess_mod.shutil, "which", lambda cmd: "/usr/bin/tesseract" if cmd == "tesseract" else None)
    tess_mod.check_tesseract("")
    assert pytesseract.pytesseract.tesseract_cmd == "/usr/bin/tesseract"

    with pytest.raises(OCRError, match="not found"):
        tess_mod.check_tesseract(str(tmp_path / "missing.exe"))


def test_download_and_delete_app_tessdata(monkeypatch, tmp_path):
    tess_dir = tmp_path / "tessdata"
    monkeypatch.setattr(tesseract_setup, "default_tessdata_directory", lambda: tess_dir)

    class _FakeResponse:
        def __init__(self) -> None:
            self.headers = {"content-length": "8"}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def raise_for_status(self):
            return None

        def iter_content(self, chunk_size=65536):
            yield b"tess"
            yield b"data"

    monkeypatch.setattr(tesseract_setup.requests, "get", lambda *a, **kw: _FakeResponse())
    messages: list[str] = []
    out = tesseract_setup.download_tessdata_language("jpn", threading.Event(), messages.append, tess_dir)

    assert out == tess_dir / "jpn.traineddata"
    assert out.read_bytes() == b"tessdata"
    assert tesseract_setup.has_app_tessdata_cache(tess_dir)
    assert tesseract_setup.installed_app_tessdata_languages(tess_dir) == ["jpn"]

    tesseract_setup.delete_app_tessdata(tess_dir)
    assert not tess_dir.exists()


def test_download_tessdata_cancellation_cleans_temp_file(monkeypatch, tmp_path):
    tess_dir = tmp_path / "tessdata"
    cancel = threading.Event()

    class _FakeResponse:
        def __init__(self) -> None:
            self.headers = {"content-length": "100"}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def raise_for_status(self):
            return None

        def iter_content(self, chunk_size=65536):
            yield b"partial"
            cancel.set()
            yield b"more"

    monkeypatch.setattr(tesseract_setup.requests, "get", lambda *a, **kw: _FakeResponse())
    with pytest.raises(OCRError, match="cancelled"):
        tesseract_setup.download_tessdata_language("eng", cancel, lambda _m: None, tess_dir)

    assert not (tess_dir / "eng.traineddata").exists()
    assert not (tess_dir / "eng.traineddata.tmp").exists()


def test_delete_app_tessdata_refuses_unmarked_directory(tmp_path):
    unmarked = tmp_path / "tessdata"
    unmarked.mkdir()
    (unmarked / "eng.traineddata").write_bytes(b"data")
    with pytest.raises(OCRError, match="not an app-managed"):
        tesseract_setup.delete_app_tessdata(unmarked)
    assert (unmarked / "eng.traineddata").exists()


def test_backend_merges_system_and_app_tessdata(monkeypatch, tmp_path):
    tess_dir = tmp_path / "tessdata"
    tess_dir.mkdir()
    (tess_dir / "jpn.traineddata").write_bytes(b"jpn")

    monkeypatch.setattr(tess_mod, "check_tesseract", lambda _path: None)
    monkeypatch.setattr(tess_mod, "find_tesseract_executable", lambda _path="", _d="": "tesseract")
    monkeypatch.setattr(tess_mod, "default_tessdata_directory", lambda _d="": tess_dir)
    monkeypatch.setattr(tess_mod, "installed_app_tessdata_languages", lambda _d=None: ["jpn"])

    import pytesseract

    monkeypatch.setattr(pytesseract, "get_languages", lambda config="": ["eng", "osd"])
    tess_mod._get_installed_languages.cache_clear()

    seen_envs: list[tuple[str, str | None]] = []

    def fake_image_to_string(_img, lang="", config=""):
        seen_envs.append((lang, os.environ.get("TESSDATA_PREFIX")))
        return "ok"

    monkeypatch.setattr(pytesseract, "image_to_string", fake_image_to_string)
    monkeypatch.delenv("TESSDATA_PREFIX", raising=False)

    backend = tess_mod.TesseractOCRBackend()
    assert backend.detect_languages() == ["eng", "jpn"]

    from PIL import Image

    img = Image.new("RGB", (20, 20), "white")
    assert backend.extract_text_with_lang(img, "jpn") == "ok"
    assert backend.extract_text_with_lang(img, "eng") == "ok"
    assert seen_envs == [("jpn", str(tess_dir)), ("eng", None)]
    assert "TESSDATA_PREFIX" not in os.environ


def test_install_tesseract_windows_falls_back_to_direct_installer(monkeypatch, tmp_path):
    monkeypatch.setattr(tesseract_setup.sys, "platform", "win32")
    monkeypatch.setattr(tesseract_setup.shutil, "which", lambda name: None)
    monkeypatch.setattr(
        tesseract_setup,
        "_install_tesseract_windows_direct",
        lambda _c, _p, install_dir="": r"C:\Tesseract\tesseract.exe",
    )

    fake_backend = Mock()
    fake_backend.detect_languages.return_value = []
    monkeypatch.setattr(tess_mod, "TesseractOCRBackend", lambda **_kw: fake_backend)
    downloaded: list[str] = []
    monkeypatch.setattr(
        tesseract_setup,
        "download_tessdata_language",
        lambda lang, _c, _p, _d="": downloaded.append(lang) or (tmp_path / f"{lang}.traineddata"),
    )

    resolved = tesseract_setup.install_tesseract(threading.Event(), lambda _m: None)
    assert resolved == r"C:\Tesseract\tesseract.exe"
    assert downloaded == ["eng"]


def test_install_tesseract_windows_winget_success(monkeypatch):
    monkeypatch.setattr(tesseract_setup.sys, "platform", "win32")
    monkeypatch.setattr(tesseract_setup.shutil, "which", lambda name: "winget.exe" if name == "winget" else None)
    commands: list[list[str]] = []
    monkeypatch.setattr(tesseract_setup, "run_command", lambda cmd, _c, _p: commands.append(cmd))
    monkeypatch.setattr(
        tess_mod,
        "find_tesseract_executable",
        lambda _p="", install_dir="": r"C:\Program Files\Tesseract-OCR\tesseract.exe",
    )

    fake_backend = Mock()
    fake_backend.detect_languages.return_value = ["eng"]
    monkeypatch.setattr(tess_mod, "TesseractOCRBackend", lambda **_kw: fake_backend)

    resolved = tesseract_setup.install_tesseract(threading.Event(), lambda _m: None)
    assert resolved.endswith("tesseract.exe")
    assert commands and "UB-Mannheim.TesseractOCR" in commands[0]


def test_install_tesseract_linux_requires_pkexec_when_non_root(monkeypatch):
    monkeypatch.setattr(tesseract_setup.sys, "platform", "linux")
    monkeypatch.setattr(tesseract_setup.os, "geteuid", lambda: 1000, raising=False)
    monkeypatch.setattr(
        tesseract_setup.shutil,
        "which",
        lambda name: "/usr/bin/apt-get" if name == "apt-get" else ("/usr/bin/pkexec" if name == "pkexec" else None),
    )
    commands: list[list[str]] = []
    monkeypatch.setattr(tesseract_setup, "run_command", lambda cmd, _c, _p: commands.append(cmd))
    monkeypatch.setattr(tess_mod, "find_tesseract_executable", lambda _p="": "/usr/bin/tesseract")
    fake_backend = Mock()
    fake_backend.detect_languages.return_value = ["eng"]
    monkeypatch.setattr(tess_mod, "TesseractOCRBackend", lambda **_kw: fake_backend)

    resolved = tesseract_setup.install_tesseract(threading.Event(), lambda _m: None)
    assert resolved == "/usr/bin/tesseract"
    assert commands[0][0] == "/usr/bin/pkexec"
    assert "/usr/bin/apt-get" in commands[0]


def test_ocr_controller_tesseract_missing_status_is_concise(app, monkeypatch):
    import screen_translate.ui.ocr_controller as ocr_ctrl_mod

    values = {"ocr_backend": "Tesseract"}
    settings = SimpleNamespace(
        get=lambda key, default=None: values.get(key, default),
        set=lambda key, value: values.__setitem__(key, value),
    )
    monkeypatch.setattr(tess_mod, "find_tesseract_executable", lambda _p="", _d="": None)
    monkeypatch.setattr(ocr_ctrl_mod, "find_tesseract_executable", lambda _p="", _d="": None)
    monkeypatch.setattr(ocr_ctrl_mod, "installed_app_tessdata_languages", lambda _d=None: [])
    monkeypatch.setattr(ocr_ctrl_mod, "has_app_tessdata_cache", lambda _d=None: False)

    ctrl = OCRController(settings)  # type: ignore[arg-type]
    try:
        ctrl.refresh("Tesseract")
        deadline = time.monotonic() + 3
        while "Tesseract" not in ctrl.status and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.005)
        reason = ctrl.readiness_reason("Tesseract")
        assert "\n" not in reason
        assert "Install Tesseract" in reason
    finally:
        ctrl._closed = True
        ctrl.pool.waitForDone(2000)
        app.processEvents()


def test_download_all_tessdata_languages_skips_existing_and_moves_safely(monkeypatch, tmp_path):
    tess_dir = tmp_path / "tess1"
    tess_dir.mkdir()
    (tess_dir / ".screen-translate-tessdata").touch()
    (tess_dir / "eng.traineddata").write_bytes(b"eng")
    (tess_dir / "keep.txt").write_text("user file", encoding="utf-8")

    monkeypatch.setattr(tesseract_setup, "TESSDATA_LANGUAGE_CODES", ("eng", "jpn", "fra"))
    downloaded: list[str] = []

    def fake_download(code, _c, _p, directory=None):
        downloaded.append(code)
        target = directory / f"{code}.traineddata"
        target.write_bytes(code.encode())
        return target

    monkeypatch.setattr(tesseract_setup, "download_tessdata_language", fake_download)
    count = tesseract_setup.download_all_tessdata_languages(threading.Event(), lambda _m: None, tess_dir)
    assert count == 2
    assert downloaded == ["jpn", "fra"]

    dest_dir = tmp_path / "tess2"
    moved = tesseract_setup.move_tessdata_files(tess_dir, dest_dir)
    assert moved == 4  # 3 traineddata + marker
    assert (tess_dir / "keep.txt").exists()
    assert (dest_dir / "jpn.traineddata").exists()

    tesseract_setup.delete_app_tessdata(dest_dir)
    assert not (dest_dir / "jpn.traineddata").exists()


def test_uninstall_tesseract_windows_runs_uninstaller(monkeypatch, tmp_path):
    install_dir = tmp_path / "Tesseract-OCR"
    install_dir.mkdir()
    exe = install_dir / "tesseract.exe"
    exe.write_text("stub", encoding="utf-8")
    (install_dir / "uninstall.exe").write_text("stub", encoding="utf-8")

    monkeypatch.setattr(tesseract_setup.sys, "platform", "win32")
    monkeypatch.setattr(
        tesseract_setup.shutil,
        "which",
        lambda name: "powershell.exe" if name == "powershell.exe" else None,
    )
    calls: list[list[str]] = []

    def fake_run_command(cmd, _c, _p):
        calls.append(cmd)
        exe.unlink(missing_ok=True)

    monkeypatch.setattr(tesseract_setup, "run_command", fake_run_command)
    removed = tesseract_setup.uninstall_tesseract(threading.Event(), lambda _m: None, install_dir=str(install_dir))
    assert removed == str(exe)
    assert calls and "uninstall.exe" in " ".join(calls[0])
