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


def test_capture_busy_updates_controls_without_rebuilding_languages(controller):
    window = controller.main_window = Mock()
    controller.ocr.busy_changed.emit(True)
    window.set_ocr_busy.assert_called_once_with(True)
    controller.ocr.busy_changed.emit(False)
    window.set_ocr_busy.assert_called_with(False)
    window.refresh_ocr_engines.assert_not_called()
    controller.ocr.changed.emit()
    window.refresh_ocr_engines.assert_called_once()


def test_paddle_preload_matches_capture_language(controller, tmp_path, monkeypatch):
    from screen_translate.core.ocr import catalog

    monkeypatch.setattr(catalog, "default_ocr_directory", lambda: tmp_path)
    controller.settings.set("sourceLang", "ja")
    controller.settings.set("ocr_backend", "PaddleOCR")
    controller.settings.set("paddleocr_model_directory", str(tmp_path))
    controller.settings.set("paddleocr_runtime_directory", str(tmp_path))
    ready(controller, "PaddleOCR", ["en", "japan"])
    warmed = threading.Event()
    backend = Mock()
    backend.warmup.side_effect = lambda lang, cancel: warmed.set()
    monkeypatch.setattr(controller.ocr, "_neural", lambda cfg: backend)
    controller.ocr.warmup_active_engine()
    assert warmed.wait(2)
    assert backend.warmup.call_args.args[0] == "japan"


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


def test_paddle_source_requires_profile_permission(controller, monkeypatch, tmp_path):
    from screen_translate.core.ocr import catalog

    monkeypatch.setattr(catalog, "default_ocr_directory", lambda: tmp_path)
    catalog.write_cached_paddle_models(catalog.parse_paddle_hf_models(["PP-OCRv6_medium_det", "PP-OCRv6_medium_rec"]))
    controller.settings.set("ocr_backend", "PaddleOCR")
    controller.settings.set("paddleocr_variant", "ppocrv6_medium")
    ready(controller, "PaddleOCR", ["en", "ru"])
    assert not controller.capture_unavailable_reason("en")
    assert "eslav_PP-OCRv5_mobile_rec" in controller.capture_unavailable_reason("ru")
    assert "Allow other recognition models" in controller.capture_unavailable_reason("ru")
    assert not controller.ocr.is_ready("PaddleOCR", "ru")
    with pytest.raises(ValueError, match="supported languages"):
        controller.ocr.download_languages("PaddleOCR", ["ru"])

    controller.settings.set("paddleocr_allow_other_recognizers", {"ppocrv6_medium": True})
    assert not controller.capture_unavailable_reason("ru")
    assert "will read 'ru' with eslav_PP-OCRv5_mobile_rec" in controller.ocr_source_model_notice("ru")
    assert controller.ocr_source_model_notice("en") == ""
    controller.settings.set("paddleocr_allow_other_recognizers", {})
    assert controller.capture_unavailable_reason("ru")


def test_easyocr_fallback_download_is_usable_only_when_enabled(controller, monkeypatch, tmp_path):
    from screen_translate.core.ocr import catalog, model_catalog

    monkeypatch.setattr(catalog, "default_ocr_directory", lambda: tmp_path)
    monkeypatch.setattr(model_catalog, "default_ocr_directory", lambda: tmp_path)
    models = model_catalog.parse_easyocr_config_models(
        "detection_models = {'craft': {}}\nrecognition_models = {'gen2': {'english_g2': {}}}\n"
    )
    model_catalog.write_cached_engine_models("EasyOCR", models)
    variant = "craft_english_g2"
    controller.settings.set("ocr_backend", "EasyOCR")
    controller.settings.set("easyocr_variant", variant)
    ready(controller, "EasyOCR", ["ru"])

    service = controller.ocr
    assert service.has_runtime_without_models("EasyOCR")
    assert controller.capture_unavailable_reason("ru")
    assert "Allow other recognition models" in controller.ocr_source_model_notice("ru")

    controller.settings.set("easyocr_allow_other_recognizers", {variant: True})
    assert service.is_ready("EasyOCR")
    assert not controller.capture_unavailable_reason("ru")
    assert "will read 'ru' with cyrillic_g2" in controller.ocr_source_model_notice("ru")
    assert "Download EasyOCR models for 'en'" in controller.capture_unavailable_reason("en")

    controller.settings.set("easyocr_allow_other_recognizers", {})
    assert service.has_runtime_without_models("EasyOCR")
    assert controller.capture_unavailable_reason("ru")


def test_tesseract_requires_language_packs(controller):
    ready(controller, "Tesseract")
    controller.ocr.status["Tesseract"]["languages"] = []
    assert not controller.ocr.is_ready("Tesseract")
    ready(controller, "Tesseract", ["eng"])
    assert not controller.capture_unavailable_reason("en")
    assert controller.capture_unavailable_reason("ja")
    controller.ocr.busy = True
    assert "busy" in controller.capture_unavailable_reason("en")


def test_tesseract_download_accepts_languages_from_the_refreshed_catalog(controller, monkeypatch):
    from screen_translate.ui import ocr_controller

    monkeypatch.setattr(ocr_controller, "available_tessdata_languages", lambda: ["new_pack"])
    start = Mock(return_value=True)
    monkeypatch.setattr(controller.ocr, "_start", start)

    assert controller.ocr.download_languages("Tesseract", ["new_pack"])
    with pytest.raises(ValueError, match="supported languages"):
        controller.ocr.download_languages("Tesseract", ["not_in_catalog"])
    assert start.call_count == 1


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


def test_ocr_download_card_tracks_worker_progress_and_completion(controller, app):
    from PyQt6.QtTest import QSignalSpy
    from PyQt6.QtWidgets import QWidget

    from screen_translate.core.ocr.download_progress import DownloadProgress
    from screen_translate.ui.widgets.ocr_download_progress import OCRDownloadProgressCard

    service = controller.ocr
    service.refresh = Mock()
    parent = QWidget()
    card = OCRDownloadProgressCard("Tesseract", service, parent)
    updates = QSignalSpy(service.download_progress)
    finished = QSignalSpy(service.operation_finished)
    release = threading.Event()

    def work(_cancel, progress):
        progress(DownloadProgress("Japanese language pack", 1_048_576, 2_097_152, speed_bps=1_048_576))
        assert release.wait(3)

    try:
        parent.show()
        assert service._start("Tesseract", "download", work)
        assert card.indeterminate_bar.isVisible()
        assert updates.wait(2000)
        app.processEvents()
        assert card.determinate_bar.isVisible()
        assert card._badge_label.text() == "50%"
        assert "1.0 MB/s" in card._metrics_label.text()

        release.set()
        assert finished.wait(2000)
        assert card._badge_label.text() == "Complete"
        assert card.determinate_bar.value() == 100
    finally:
        release.set()
        parent.close()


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


def test_settings_setup_tabs_do_not_activate_unready_engines(controller, app, monkeypatch):
    from PyQt6.QtCore import Qt, QThreadPool
    from qfluentwidgets import Theme, setTheme

    from screen_translate.ui.pages.settings.ocr_overrides import select_override_engine
    from screen_translate.ui.pages.settings_page import SettingsPage

    setTheme(Theme.DARK, save=False)
    monkeypatch.setattr(controller.ocr, "refresh", lambda engine: None)
    page = SettingsPage(controller)
    try:
        page.open_ocr_setup("EasyOCR")
        assert page._nav_list.currentItem().data(Qt.ItemDataRole.UserRole) == "OCR"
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


def test_per_profile_ocr_overrides_isolation_legacy_fallback_and_ui(controller, app, monkeypatch, tmp_path):
    from PyQt6.QtCore import QThreadPool

    from screen_translate.core.ocr import catalog
    from screen_translate.ui.pages.settings.ocr_overrides import (
        select_override_engine,
        select_override_profile,
    )
    from screen_translate.ui.pages.settings_page import SettingsPage

    monkeypatch.setattr(catalog, "default_ocr_directory", lambda: tmp_path)
    catalog.write_cached_paddle_models(
        catalog.parse_paddle_hf_models([
            "PP-OCRv6_small_det", "PP-OCRv6_small_rec", "PP-OCRv5_mobile_det", "PP-OCRv5_mobile_rec",
        ])
    )
    catalog.upsert_custom_profile_language(
        "PaddleOCR",
        "ppocrv6_small",
        catalog.CustomProfileLanguage(key="zh_hk", name="Cantonese"),
    )

    # Legacy engine-level override is inherited until a profile writes its own override
    controller.settings.set("ocr_language_overrides_by_engine", {"PaddleOCR": {"Google": {"zh": "chinese_cht"}}})
    assert controller.backend_ocr_overrides("Google", "PaddleOCR", profile="mobile") == {"zh": "chinese_cht"}
    assert controller.backend_ocr_overrides("Google", "PaddleOCR", profile="ppocrv6_small") == {"zh": "chinese_cht"}

    # Setting an override on ppocrv6_small (including a manual key) stays isolated from mobile
    controller.set_backend_ocr_override("Google", "zh", "zh_hk", ocr_engine="PaddleOCR", profile="ppocrv6_small")
    assert controller.backend_ocr_overrides("Google", "PaddleOCR", profile="ppocrv6_small") == {"zh": "zh_hk"}
    assert controller.backend_ocr_overrides("Google", "PaddleOCR", profile="mobile") == {"zh": "chinese_cht"}

    # Clearing on ppocrv6_small does not resurrect the legacy engine override
    controller.set_backend_ocr_override("Google", "zh", "", ocr_engine="PaddleOCR", profile="ppocrv6_small")
    assert controller.backend_ocr_overrides("Google", "PaddleOCR", profile="ppocrv6_small") == {}
    assert controller.backend_ocr_overrides("Google", "PaddleOCR", profile="mobile") == {"zh": "chinese_cht"}

    # Formatted model entry resolves exact profile override including manual key
    controller.set_backend_ocr_override("Google", "zh-HK", "zh_hk", ocr_engine="[PaddleOCR · GPU] PP-OCRv6 Small")
    assert (
        controller.resolve_ocr_language_for_backend("Google", "zh-HK", "[PaddleOCR · GPU] PP-OCRv6 Small")
        == "zh_hk"
    )
    assert (
        controller.resolve_ocr_language_for_backend("Google", "zh-HK", "[PaddleOCR · CPU] PP-OCRv5 Mobile")
        != "zh_hk"
    )

    # UI profile selector is visible for PaddleOCR/EasyOCR, hidden for Tesseract, and updates table scope
    monkeypatch.setattr(controller.ocr, "refresh", lambda engine: None)
    page = SettingsPage(controller)
    try:
        select_override_engine(page, "Tesseract")
        assert page._cb_override_profile.isHidden()

        select_override_engine(page, "[PaddleOCR · GPU] PP-OCRv6 Small")
        assert not page._cb_override_profile.isHidden()
        assert page._override_ocr_profile == "ppocrv6_small"
        assert "PP-OCRv6 Small" in page._tbl_ocr_overrides.horizontalHeaderItem(3).text()
        QThreadPool.globalInstance().waitForDone(3000)
        app.processEvents()
        assert "zh_hk" in page._override_delegate.codes

        select_override_profile(page, "mobile")
        assert page._override_ocr_profile == "mobile"
        assert "PP-OCRv5 Mobile" in page._tbl_ocr_overrides.horizontalHeaderItem(3).text()
        QThreadPool.globalInstance().waitForDone(3000)
        app.processEvents()
        assert "zh_hk" not in page._override_delegate.codes
    finally:
        QThreadPool.globalInstance().waitForDone(3000)
        app.processEvents()
        page.deleteLater()
        app.processEvents()
