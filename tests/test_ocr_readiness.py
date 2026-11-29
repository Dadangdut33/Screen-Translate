"""Readiness gates and background setup must not prevent typed translation."""

import threading
import time
from dataclasses import asdict
from unittest.mock import Mock

import pytest

from screen_translate.ui.controller import AppController
from screen_translate.ui.ocr_controller import OCRController


@pytest.fixture
def controller(app, monkeypatch):
    values = {"engine": "None", "sourceLang": "auto", "ocr_backend": "Tesseract"}
    settings = Mock()
    settings.get.side_effect = lambda key, default=None: values.get(key, default)
    settings.set.side_effect = lambda key, value: values.__setitem__(key, value)
    monkeypatch.setattr(OCRController, "refresh_all", lambda self: None)
    monkeypatch.setattr(OCRController, "ensure_versions_loaded", lambda self, engine, force=False: None)
    ctrl = AppController(settings)
    yield ctrl
    ctrl.ocr.cancel()
    ctrl.ocr.pool.waitForDone(3000)
    app.processEvents()
    ctrl.ocr._closed = True


def ready(controller, engine, languages=None):
    service = controller.ocr
    service.status[engine] = {
        "runtime_ready": True,
        "languages": languages or ["eng"],
        "downloaded": languages or ["en"],
        "config": service._tesseract_options() if engine == "Tesseract" else asdict(service.config(engine)),
    }


def test_only_ready_engines_can_be_selected(controller):
    assert controller.ocr.ready_engines() == []
    controller.set_active_ocr_backend("EasyOCR")
    assert controller.active_ocr_backend_name() == "Tesseract"
    ready(controller, "EasyOCR")
    assert controller.ocr.ready_engines() == ["EasyOCR"]
    controller.set_active_ocr_backend("EasyOCR")
    assert controller.active_ocr_backend_name() == "EasyOCR"
    assert controller.capture_unavailable_reason() == ""
    assert "Download" in controller.capture_unavailable_reason("ja")
    controller.settings.set("easyocr_model_directory", "somewhere-else")
    assert not controller.ocr.is_ready("EasyOCR")


def test_paddle_model_size_does_not_invalidate_easyocr(controller):
    ready(controller, "EasyOCR")
    controller.settings.set("paddleocr_variant", "server")
    assert controller.ocr.is_ready("EasyOCR")


def test_tesseract_requires_language_packs(controller):
    ready(controller, "Tesseract")
    controller.ocr.status["Tesseract"]["languages"] = []
    assert not controller.ocr.is_ready("Tesseract")
    ready(controller, "Tesseract", ["eng"])
    assert not controller.capture_unavailable_reason("en")
    assert controller.capture_unavailable_reason("ja")
    controller.ocr.busy = True
    assert "busy" in controller.capture_unavailable_reason("en")


def test_capture_entrypoints_are_blocked_without_ocr(controller):
    overlay = Mock()
    controller.snip_overlays = [overlay]
    controller.capture_region_overlays = [overlay]
    assert not controller.start_snip_capture()
    controller.start_capture_region_selection()
    controller.run_ocr(Mock())
    assert not overlay.mock_calls
    assert not controller.ocr.busy


def test_engine_overrides_are_independent_and_legacy_is_preserved(controller):
    controller.settings.set("ocr_language_overrides", {"Provider": {"zh": "chi_tra"}})
    controller.set_backend_ocr_override("Provider", "zh", "ch_tra", ocr_engine="EasyOCR")
    controller.set_backend_ocr_override("Provider", "zh", "chinese_cht", ocr_engine="PaddleOCR")
    assert controller.backend_ocr_overrides("Provider", "Tesseract") == {"zh": "chi_tra"}
    assert controller.backend_ocr_overrides("Provider", "EasyOCR") == {"zh": "ch_tra"}
    assert controller.backend_ocr_overrides("Provider", "PaddleOCR") == {"zh": "chinese_cht"}


def test_setup_is_background_cancellable_and_never_reports_partial_readiness(controller, app):
    service = controller.ocr
    main_thread = threading.get_ident()
    worker_thread = []
    started = threading.Event()
    finished = []
    service.operation_finished.connect(lambda *args: finished.append(args))
    # No filesystem probes needed for this job orchestration test.
    service.refresh = Mock()
    ready(controller, "EasyOCR")

    def work(cancel, progress):
        worker_thread.append(threading.get_ident())
        started.set()
        progress("Preparing")
        assert cancel.wait(2), "Cancel was not delivered to the worker"
        raise RuntimeError("cancelled")

    assert service._start("EasyOCR", "download", work)
    assert service.busy
    assert not service.is_ready("EasyOCR")
    assert not service._start("PaddleOCR", "install", work)
    assert started.wait(1)
    service.cancel()
    deadline = time.monotonic() + 3
    while service.busy and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)
    assert finished and "cancel" in finished[0][2].lower()
    assert not service.is_ready("EasyOCR")
    assert all(identity != main_thread for identity in worker_thread)


def test_stale_probe_cannot_restore_old_readiness(controller):
    service = controller.ocr
    service._jobs[("EasyOCR", "status")] = Mock()
    service.refresh("EasyOCR")
    assert "EasyOCR" in service._probe_again
    service.refresh = Mock()
    service._finished("EasyOCR", "status", {"runtime_ready": True}, "")
    assert "EasyOCR" not in service.status
    service.refresh.assert_called_once_with("EasyOCR")


def test_override_editor_keeps_original_scope_during_tab_switch(app):
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QStyleOptionViewItem, QTableWidget, QTableWidgetItem, QWidget
    from qfluentwidgets import ComboBox

    from screen_translate.ui.pages.settings.ocr_overrides import _OverrideDelegate

    dialog = QWidget()
    dialog.controller = Mock()
    dialog._override_ocr_engine = "EasyOCR"
    dialog._cb_override_backend = ComboBox(dialog)
    dialog._cb_override_backend.addItems(["Original provider", "Another provider"])
    dialog._tbl_ocr_overrides = QTableWidget(1, 4, dialog)
    code = QTableWidgetItem("zh")
    code.setData(Qt.ItemDataRole.UserRole, "zh")
    dialog._tbl_ocr_overrides.setItem(0, 0, code)
    delegate = _OverrideDelegate(dialog)
    delegate.codes = ["ch_tra"]
    index = dialog._tbl_ocr_overrides.model().index(0, 3)
    editor = delegate.createEditor(dialog, QStyleOptionViewItem(), index)
    editor.setCurrentIndex(1)
    dialog._override_ocr_engine = "PaddleOCR"
    dialog._cb_override_backend.setCurrentIndex(1)
    delegate.setModelData(editor, dialog._tbl_ocr_overrides.model(), index)
    dialog.controller.set_backend_ocr_override.assert_called_once_with(
        "Original provider", "zh", "ch_tra", ocr_engine="EasyOCR",
    )
    dialog.deleteLater()
    app.processEvents()


@pytest.mark.parametrize("dark", [True, False])
def test_settings_setup_tabs_do_not_activate_unready_engines(controller, app, monkeypatch, dark):
    from PyQt6.QtCore import QThreadPool
    from qfluentwidgets import Theme, setTheme

    from screen_translate.ui.pages.settings.ocr_overrides import select_override_engine
    from screen_translate.ui.pages.settings_page import SettingsPage

    setTheme(Theme.DARK if dark else Theme.LIGHT, save=False)
    monkeypatch.setattr(controller.ocr, "refresh", lambda engine: None)
    page = SettingsPage(controller)
    try:
        page.open_ocr_setup("EasyOCR")
        assert page._nav_list.currentRow() == 2
        assert page._ocr_stack.currentWidget().engine == "EasyOCR"
        assert controller.active_ocr_backend_name() == "Tesseract"
        assert page._cb_ocr_backend.count() == 0
        ready(controller, "EasyOCR")
        controller.ocr.changed.emit()
        assert page._cb_ocr_backend.count() == 1
        assert page._cb_ocr_backend.currentIndex() == -1
        page._cb_ocr_backend.setCurrentIndex(0)
        assert controller.active_ocr_backend_name() == "EasyOCR"
        assert page._override_ocr_engine == "EasyOCR"
        select_override_engine(page, "PaddleOCR")
        assert controller.active_ocr_backend_name() == "EasyOCR"
        QThreadPool.globalInstance().waitForDone(3000)
        app.processEvents()
        assert "PaddleOCR" in page._tbl_ocr_overrides.horizontalHeaderItem(3).text()
    finally:
        QThreadPool.globalInstance().waitForDone(3000)
        app.processEvents()
        page.deleteLater()
        app.processEvents()
