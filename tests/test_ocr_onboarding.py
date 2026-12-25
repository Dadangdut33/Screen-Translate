"""First-launch persistence, independent window behavior and shared OCR setup."""

from dataclasses import asdict

import pytest
from PyQt6.QtCore import Qt
from qfluentwidgets import HyperlinkLabel, Theme, setTheme

from screen_translate.config import settings as settings_module
from screen_translate.config.settings import SettingsManager
from screen_translate.ui.controller import AppController
from screen_translate.ui.ocr_controller import OCRController
from screen_translate.ui.pages.main_window import MainWindow
from screen_translate.ui.windows.ocr_onboarding import OCROnboardingWindow


@pytest.fixture
def controller(app, monkeypatch, tmp_path):
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr("screen_translate.core.ocr.catalog.version_cache_path", lambda: tmp_path / "ocr_versions_cache.json")
    monkeypatch.setattr(OCRController, "refresh_all", lambda self: None)
    monkeypatch.setattr(OCRController, "refresh", lambda self, engine: None)
    monkeypatch.setattr(OCRController, "ensure_versions_loaded", lambda self, engine, force=False: None)
    monkeypatch.setattr(OCRController, "ensure_languages_loaded", lambda self, engine, force=False: None)
    monkeypatch.setattr(OCRController, "ensure_models_loaded", lambda self, engine, force=False: None)
    controller = AppController(SettingsManager())
    yield controller
    controller.ocr._closed = True
    controller.deleteLater()
    app.processEvents()


def make_ready(controller, engine):
    service = controller.ocr
    service.status[engine] = {
        "runtime_ready": True, "languages": ["eng"], "downloaded": ["en"],
        "config": service._tesseract_options() if engine == "Tesseract" else asdict(service.config(engine)),
    }
    service.changed.emit()


@pytest.fixture
def create_main_window(controller, app, monkeypatch):
    for method in ("_build_tray", "_connect_signals", "_restore_state"):
        monkeypatch.setattr(MainWindow, method, lambda self: None)
    windows = []

    def create():
        window = MainWindow(controller)
        controller.main_window = window
        windows.append(window)
        return window

    yield create
    controller.main_window = None
    for window in windows:
        if window._ocr_onboarding is not None:
            window._ocr_onboarding.close()
        window._is_quitting = True
        window.close()
        window.deleteLater()
    app.processEvents()


def test_first_launch_and_completion_persist_across_windows(controller, create_main_window, app):
    setTheme(Theme.DARK, save=False)
    window = create_main_window()
    # A silent launch defers onboarding until the workspace is actually shown.
    window._maybe_show_ocr_onboarding()
    assert window._ocr_onboarding is None
    window.show()
    app.processEvents()
    onboarding = window._ocr_onboarding
    assert onboarding is not None and onboarding.isVisible()
    assert onboarding.isWindow()
    assert onboarding.windowType() == Qt.WindowType.Window
    assert onboarding.windowModality() == Qt.WindowModality.NonModal
    assert not onboarding.pages.widget(0).widget().autoFillBackground()
    assert not window.isModal()
    window._show_ocr_setup()
    assert window._ocr_onboarding is onboarding  # Reuse the window and any running setup.
    onboarding.close()
    assert not controller.settings.get("ocr_onboarding_completed")
    window.hide()
    window.show()
    app.processEvents()
    assert not onboarding.isVisible()  # No repeated interruption within one session.
    window.hide()

    next_launch = create_main_window()
    next_launch.show()
    app.processEvents()
    assert next_launch._ocr_onboarding.isVisible()
    # Step 1 Welcome -> Step 2 Choose OCR -> Use text translation only skips OCR setup to Step 4 -> Keybinds -> Ready -> Finish
    next_launch._ocr_onboarding.get_started_button.click()
    next_launch._ocr_onboarding.text_only_button.click()
    assert next_launch._ocr_onboarding._current_step == 3
    next_launch._ocr_onboarding.next_keybinds_button.click()
    next_launch._ocr_onboarding.next_tts_button.click()
    next_launch._ocr_onboarding.next_ready_button.click()
    next_launch._ocr_onboarding.finish_button.click()
    assert SettingsManager().get("ocr_onboarding_completed") is True
    assert not next_launch._ocr_onboarding.isVisible()
    next_launch.hide()

    completed_launch = create_main_window()
    completed_launch.show()
    app.processEvents()
    assert completed_launch._ocr_onboarding is None
    completed_launch._show_ocr_setup()  # Setup remains available after completion.
    assert completed_launch._ocr_onboarding.isVisible()


def test_only_finishing_with_ready_ocr_completes_setup(controller, app):
    onboarding = OCROnboardingWindow(controller)
    try:
        onboarding.engine.setCurrentText("EasyOCR")
        assert "download" in onboarding.instructions.text()
        assert not onboarding.finish_button.isEnabled()
        onboarding._finish_with_ocr()
        assert not controller.settings.get("ocr_onboarding_completed")
        make_ready(controller, "EasyOCR")
        assert onboarding.finish_button.isEnabled()
        controller.ocr.busy = True
        controller.ocr.busy_changed.emit(True)
        assert not onboarding.finish_button.isEnabled()
        onboarding._finish_with_ocr()
        assert not controller.settings.get("ocr_onboarding_completed")
        controller.ocr.busy = False
        controller.ocr.busy_changed.emit(False)
        onboarding.finish_button.click()
        assert controller.active_ocr_backend_name() == "EasyOCR"
        assert SettingsManager().get("ocr_onboarding_completed") is True
    finally:
        onboarding.close()
        onboarding.deleteLater()
        app.processEvents()


@pytest.mark.parametrize("engine", ["Tesseract", "PaddleOCR", "EasyOCR", "Unlimited OCR", "LLM vision"])
def test_setup_controls_stay_in_onboarding_window(controller, app, engine):
    onboarding = OCROnboardingWindow(controller)
    try:
        onboarding.engine.setCurrentText(engine)
        onboarding.setup_button.click()
        setup_page = onboarding.pages.currentWidget()
        assert setup_page is not onboarding.pages.widget(0)
        assert setup_page.window() is onboarding
        assert controller.settings_page is None
        assert not controller.settings.get("ocr_onboarding_completed")
        if engine == "LLM vision":
            assert setup_page.widget().service is controller.ocr
            assert not setup_page.widget().test_button.isEnabled()
        elif engine == "Unlimited OCR":
            assert setup_page.widget().service is controller.ocr
            assert setup_page.widget().engine == "Unlimited OCR"
            assert setup_page.widget().test_button.isEnabled()
        elif engine == "Tesseract":
            settings = setup_page.widget()
            assert settings.engine == "Tesseract"
            assert settings.service is controller.ocr
            assert settings.install.isEnabled()
            assert settings.download.isEnabled()
            assert settings.manual_panel.isHidden()
            settings.manual_toggle.click()
            assert not settings.manual_panel.isHidden()
            assert "Hide" in settings.manual_toggle.text()
            settings.manual_toggle.click()
            assert settings.manual_panel.isHidden()
        else:
            settings = setup_page.widget()
            assert settings.engine == engine
            assert settings.service is controller.ocr
            assert settings.install.isEnabled()
        onboarding.back_button.click()
        assert onboarding.pages.currentWidget() is onboarding._choose_ocr_page
        onboarding.setup_button.click()
        assert onboarding.pages.currentWidget() is setup_page
    finally:
        onboarding.close()
        onboarding.deleteLater()
        app.processEvents()


def test_guide_uses_engine_cards_and_fluent_links(controller, app):
    window = OCROnboardingWindow(controller)
    try:
        assert len(window.engine_cards) == 5
        assert not hasattr(window, "help_link")
        window.engine_cards["LLM vision"].clicked.emit()
        assert window.engine.currentText() == "LLM vision"
        assert "directly" in window.instructions.text()
        links = window.pages.currentWidget().findChildren(HyperlinkLabel)
        assert any(link.getUrl().scheme() == "https" for link in links)
    finally:
        window.deleteLater()
        app.processEvents()


@pytest.mark.parametrize("installed,accepted", [(False, False), (False, True), (True, False)])
def test_neural_setup_requests_consent_only_when_uv_is_missing(controller, app, monkeypatch, installed, accepted):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from screen_translate.ui.pages.settings import neural_ocr

    monkeypatch.setattr(neural_ocr, "find_uv", lambda: "uv" if installed else None)
    box = Mock()
    box.exec.return_value = accepted
    confirm = Mock(return_value=box)
    monkeypatch.setattr(neural_ocr, "MessageBox", confirm)
    controller.ocr.install = Mock()
    page = neural_ocr.NeuralOCRSettings(SimpleNamespace(controller=controller, s=controller.settings), "EasyOCR")
    try:
        page.install.click()
        assert confirm.call_count == (0 if installed else 1)
        if installed or accepted:
            controller.ocr.install.assert_called_once_with("EasyOCR", allow_uv_install=not installed)
        else:
            controller.ocr.install.assert_not_called()
    finally:
        page.deleteLater()
        app.processEvents()


@pytest.mark.parametrize("already_ready,accepted", [(False, False), (True, False), (True, True)])
def test_tesseract_setup_install_and_language_download(controller, app, monkeypatch, already_ready, accepted):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from PyQt6.QtCore import Qt

    from screen_translate.ui.pages.settings import ocr as ocr_settings

    if already_ready:
        make_ready(controller, "Tesseract")
    box = Mock()
    box.exec.return_value = accepted
    confirm = Mock(return_value=box)
    monkeypatch.setattr(ocr_settings, "MessageBox", confirm)
    controller.ocr.install = Mock()
    controller.ocr.uninstall = Mock()
    controller.ocr.download_languages = Mock()
    controller.ocr.download_all = Mock()
    controller.ocr.delete_language = Mock()

    page = ocr_settings.TesseractSettings(SimpleNamespace(controller=controller, s=controller.settings))
    try:
        page.install.click()
        assert confirm.call_count == (1 if already_ready else 0)
        if not already_ready or accepted:
            controller.ocr.install.assert_called_once_with("Tesseract")
        else:
            controller.ocr.install.assert_not_called()

        assert page.language_table.maximumHeight() == 220
        idx = next(
            row
            for row in range(page.language_table.rowCount())
            if page.language_table.item(row, 1).data(Qt.ItemDataRole.UserRole) == "jpn"
        )
        page.language_table.item(idx, 0).setCheckState(Qt.CheckState.Checked)
        box.exec.return_value = True
        page.download.click()
        controller.ocr.download_languages.assert_called_once_with("Tesseract", ["jpn"])
        download_prompt = confirm.call_args.args[0]
        assert "1 Tesseract language pack" in download_prompt
        assert "Japanese (jpn)" in confirm.call_args.args[1]

        page.language_search.setText("french")
        assert page.language_table.rowCount() >= 1
        assert all(
            "french" in page.language_table.item(row, 1).text().casefold()
            for row in range(page.language_table.rowCount())
        )
        if not controller.ocr.status.get("Tesseract"):
            make_ready(controller, "Tesseract")
        controller.ocr.status["Tesseract"]["app_languages"] = ["fra"]
        controller.ocr.status["Tesseract"]["languages"] = ["fra"]
        page.refresh()
        french_row = next(
            row
            for row in range(page.language_table.rowCount())
            if page.language_table.item(row, 1).data(Qt.ItemDataRole.UserRole) == "fra"
        )
        assert page.language_table.item(french_row, 2).text() == "Downloaded"
        assert page.language_table.cellWidget(french_row, 3).isEnabled()
        page.language_table.cellWidget(french_row, 3).click()
        controller.ocr.delete_language.assert_called_once_with("Tesseract", "fra")
        box.exec.return_value = accepted

        if not already_ready:
            controller.ocr.status["Tesseract"]["runtime_ready"] = False
            page.refresh()
        if already_ready:
            assert page.uninstall.isEnabled()
            page.uninstall.click()
            if accepted:
                controller.ocr.uninstall.assert_called_once_with("Tesseract")
            else:
                controller.ocr.uninstall.assert_not_called()
        else:
            assert not page.uninstall.isEnabled()
    finally:
        page.deleteLater()
        app.processEvents()


def test_neural_setup_download_all_uninstall_and_folders(controller, app, monkeypatch, tmp_path):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from PyQt6.QtCore import Qt

    from screen_translate.ui.pages.settings import neural_ocr

    controller.settings.set("easyocr_model_directory", str(tmp_path / "old-models"))
    controller.settings.set("easyocr_runtime_directory", str(tmp_path / "old-runtimes"))
    make_ready(controller, "EasyOCR")
    controller.ocr.status["EasyOCR"]["runtime_exists"] = True
    box = Mock()
    box.exec.return_value = True
    confirm = Mock(return_value=box)
    monkeypatch.setattr(neural_ocr, "MessageBox", confirm)
    opened: list[str] = []
    monkeypatch.setattr(neural_ocr.QDesktopServices, "openUrl", lambda url: opened.append(url.toLocalFile()) or True)
    controller.ocr.download_languages = Mock()
    controller.ocr.uninstall = Mock()
    controller.ocr.delete_language = Mock()

    page = neural_ocr.NeuralOCRSettings(SimpleNamespace(controller=controller, s=controller.settings), "EasyOCR")
    try:
        assert page.language_table.maximumHeight() == 220
        assert page.language_table.rowCount() > 0
        page.language_search.setText("japanese")
        page._refresh_language_table()
        assert page.language_table.rowCount() == 1
        assert page.language_table.item(0, 1).data(Qt.ItemDataRole.UserRole) == "japanese_g2"
        assert page.language_table.item(0, 1).data(Qt.ItemDataRole.UserRole + 1) == "ja"
        page.language_search.clear()
        page._refresh_language_table()
        page.select_all_languages.click()
        assert page._checked_models == {
            page.language_table.item(row, 1).data(Qt.ItemDataRole.UserRole)
            for row in range(page.language_table.rowCount())
            if page.language_table.item(row, 0).flags() & Qt.ItemFlag.ItemIsUserCheckable
        }
        page.select_all_languages.click()
        assert not page._checked_models
        first_check = page.language_table.item(0, 0)
        first_check.setCheckState(Qt.CheckState.Checked)
        page.download.click()
        selected_model = page.language_table.item(0, 1).data(Qt.ItemDataRole.UserRole)
        selected_code = page.language_table.item(0, 1).data(Qt.ItemDataRole.UserRole + 1)
        controller.ocr.download_languages.assert_called_once_with("EasyOCR", [selected_code])
        assert "1 EasyOCR recognition model" in confirm.call_args.args[0]
        assert selected_model in confirm.call_args.args[1]

        controller.ocr.status["EasyOCR"]["downloaded"] = [selected_code]
        page.refresh()
        selected_row = next(
            row
            for row in range(page.language_table.rowCount())
            if page.language_table.item(row, 1).data(Qt.ItemDataRole.UserRole) == selected_model
        )
        assert page.language_table.item(selected_row, 3).text() == "Downloaded"
        assert page.language_table.cellWidget(selected_row, 4).isEnabled()
        box.exec.return_value = True
        page.language_table.cellWidget(selected_row, 4).click()
        controller.ocr.delete_language.assert_called_once_with("EasyOCR", selected_code)
        box.exec.return_value = True

        assert page.uninstall.isEnabled()
        page.uninstall.click()
        controller.ocr.uninstall.assert_called_once_with("EasyOCR")

        rt_parent = tmp_path / "runtimes"
        model_parent = tmp_path / "models"
        page.apply_runtime_directory_change(str(rt_parent))
        page.apply_model_directory_change(str(model_parent))
        assert controller.settings.get("easyocr_runtime_directory") == str(rt_parent)
        assert controller.settings.get("easyocr_model_directory") == str(model_parent)

        page.open_runtime_folder()
        page.open_model_folder()
        assert len(opened) == 2
    finally:
        page.deleteLater()
        app.processEvents()


def test_ocr_performance_reset_to_defaults_and_clean_titles(controller, app, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from PyQt6.QtWidgets import QGroupBox

    from screen_translate.config.settings import DEFAULTS
    from screen_translate.ui.pages.settings import neural_ocr
    from screen_translate.ui.pages.settings import ocr as ocr_settings

    box = Mock()
    accepted = [False]
    box.exec.side_effect = lambda: accepted[0]
    monkeypatch.setattr(neural_ocr, "MessageBox", Mock(return_value=box))
    monkeypatch.setattr(ocr_settings, "MessageBox", Mock(return_value=box))

    controller.settings.set("paddleocr_model_directory", "D:/models")
    controller.settings.set("paddleocr_device", "gpu:0")
    controller.settings.set("paddleocr_cpu_threads", 8)
    controller.settings.set("paddleocr_max_image_size", 2048)
    controller.settings.set("paddleocr_confidence", 0.75)
    controller.settings.set("paddleocr_orientation", True)
    controller.settings.set("paddleocr_variant", "server")

    neural_page = neural_ocr.NeuralOCRSettings(
        SimpleNamespace(controller=controller, s=controller.settings),
        "PaddleOCR",
    )
    try:
        titles = [g.title() for g in neural_page.findChildren(QGroupBox)]
        assert titles == [
            "Compute Device",
            "Step 1: Runtime",
            "Step 2: Languages & Models",
            "Setup status",
            "Performance and recognition",
        ]

        # Declining confirmation preserves customized values
        neural_page.reset_performance.click()
        assert controller.settings.get("paddleocr_device") == "gpu:0"

        # Accepting confirmation resets performance settings while keeping model dir
        accepted[0] = True
        neural_page.reset_performance.click()
        assert controller.settings.get("paddleocr_device") == DEFAULTS["paddleocr_device"]
        assert controller.settings.get("paddleocr_cpu_threads") == DEFAULTS["paddleocr_cpu_threads"]
        assert controller.settings.get("paddleocr_max_image_size") == DEFAULTS["paddleocr_max_image_size"]
        assert controller.settings.get("paddleocr_confidence") == DEFAULTS["paddleocr_confidence"]
        assert controller.settings.get("paddleocr_orientation") == DEFAULTS["paddleocr_orientation"]
        assert controller.settings.get("paddleocr_variant") == DEFAULTS["paddleocr_variant"]
        assert controller.settings.get("paddleocr_model_directory") == "D:/models"
    finally:
        neural_page.deleteLater()

    controller.settings.set("tesseract_loc", "C:/Custom/tesseract.exe")
    controller.settings.set("tesseract_config", "--psm 6")
    controller.settings.set("tesseract_psm5_vertical", False)
    controller.settings.set("enhance_with_grayscale", False)
    controller.settings.set("enhance_with_cv2_contour", True)
    controller.settings.set("save_cv2_contour_image", True)
    controller.settings.set("enhance_background", "Dark")

    tess_page = ocr_settings.TesseractSettings(SimpleNamespace(controller=controller, s=controller.settings))
    try:
        titles = [g.title() for g in tess_page.findChildren(QGroupBox)]
        assert titles == ["Step 1: Runtime", "Step 2: Language Packs", "Setup status"]
        accepted[0] = False
        tess_page.reset_recognition.click()
        assert controller.settings.get("tesseract_config") == "--psm 6"

        accepted[0] = True
        tess_page.reset_recognition.click()
        assert controller.settings.get("tesseract_config") == DEFAULTS["tesseract_config"]
        assert controller.settings.get("tesseract_psm5_vertical") == DEFAULTS["tesseract_psm5_vertical"]
        assert controller.settings.get("enhance_with_grayscale") == DEFAULTS["enhance_with_grayscale"]
        assert controller.settings.get("enhance_with_cv2_contour") == DEFAULTS["enhance_with_cv2_contour"]
        assert controller.settings.get("save_cv2_contour_image") == DEFAULTS["save_cv2_contour_image"]
        assert controller.settings.get("enhance_background") == DEFAULTS["enhance_background"]
        assert controller.settings.get("tesseract_loc") == "C:/Custom/tesseract.exe"
    finally:
        tess_page.deleteLater()
        app.processEvents()


def test_ocr_override_defers_refresh_when_tab_hidden(controller, app):
    from unittest.mock import Mock

    from PyQt6.QtCore import Qt

    from screen_translate.ui.pages.settings_page import SettingsPage

    page = SettingsPage(controller)
    try:
        page.show()
        app.processEvents()
        assert page._nav_list.currentItem().data(Qt.ItemDataRole.UserRole) == "General"
        spy = Mock(wraps=page._override_loader.refresh)
        page._override_loader.refresh = spy

        controller.ocr.changed.emit()
        app.processEvents()
        assert page._override_loader.dirty is True
        spy.assert_not_called()

        page.open_page("OCR Key Override")
        app.processEvents()
        assert page._override_loader.dirty is False
        spy.assert_called_once()
    finally:
        from PyQt6.QtCore import QThreadPool

        QThreadPool.globalInstance().waitForDone(3000)
        page.close()
        page.deleteLater()
        app.processEvents()


def test_version_selector_defaults_to_latest_and_checks_updates(controller, app):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from screen_translate.ui.pages.settings import neural_ocr
    from screen_translate.ui.pages.settings import ocr as ocr_settings

    controller.ocr.check_updates = Mock()

    tess_page = ocr_settings.TesseractSettings(SimpleNamespace(controller=controller, s=controller.settings))
    try:
        assert tess_page.version.currentData() == "latest"
        tess_page.check_updates.click()
        controller.ocr.check_updates.assert_called_with("Tesseract")
        tess_page.on_update_checked(
            "Tesseract",
            {
                "installed_version": "5.3.4",
                "latest_version": "v5.4.0.20240606",
                "target_version": "v5.4.0.20240606",
                "available_versions": ["v5.4.0.20240606", "v5.3.4.20240503"],
                "update_available": True,
            },
        )
        assert "Update available" in tess_page.message.text()
        assert tess_page.version.currentData() == "latest"
    finally:
        tess_page.deleteLater()

    easy_page = neural_ocr.NeuralOCRSettings(SimpleNamespace(controller=controller, s=controller.settings), "EasyOCR")
    try:
        assert easy_page.version.currentData() == "latest"
        easy_page.check_updates.click()
        controller.ocr.check_updates.assert_called_with("EasyOCR")
        easy_page.on_update_checked(
            "EasyOCR",
            {
                "installed_version": "1.7.2",
                "latest_version": "1.7.3",
                "target_version": "1.7.3",
                "available_versions": ["1.7.3", "1.7.2"],
                "update_available": True,
            },
        )
        assert easy_page.version.findData("1.7.3") >= 0
        easy_page.version.setCurrentIndex(easy_page.version.findData("1.7.3"))
        assert controller.settings.get("easyocr_runtime_version") == "1.7.3"
    finally:
        easy_page.deleteLater()
        app.processEvents()


def test_version_cache_auto_fetches_when_stale_and_populates_ui(app, monkeypatch, tmp_path):
    import time
    from types import SimpleNamespace

    from screen_translate.config import settings as settings_module
    from screen_translate.core.ocr import catalog
    from screen_translate.ui import ocr_controller as ocr_ctrl_mod
    from screen_translate.ui.pages.settings import neural_ocr

    cache_file = tmp_path / "ocr_versions_cache.json"
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(catalog, "version_cache_path", lambda: cache_file)
    monkeypatch.setattr(OCRController, "refresh_all", lambda self: None)
    monkeypatch.setattr(OCRController, "refresh", lambda self, engine: None)

    fetch_calls: list[str] = []

    def fake_fetch(engine, _cancel=None):
        fetch_calls.append(engine)
        catalog.write_cached_versions(engine, ["1.9.0", "1.8.0", "1.7.2"], "1.9.0")
        return ["1.9.0", "1.8.0", "1.7.2"]

    monkeypatch.setattr(ocr_ctrl_mod, "fetch_available_neural_versions", fake_fetch)

    from screen_translate.ui.controller import AppController

    ctrl = AppController(SettingsManager())
    page = neural_ocr.NeuralOCRSettings(SimpleNamespace(controller=ctrl, s=ctrl.settings), "EasyOCR")
    try:
        # Initially empty cache -> showing the widget fetches in the background and populates the dropdown.
        page.show()
        deadline = time.monotonic() + 3
        while page.version.findData("1.9.0") < 0 and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.005)
        assert page.version.findData("1.9.0") >= 0
        assert fetch_calls == ["EasyOCR"]
        assert cache_file.is_file()

        # Re-opening with a fresh file cache populates immediately without another network call.
        page2 = neural_ocr.NeuralOCRSettings(SimpleNamespace(controller=ctrl, s=ctrl.settings), "EasyOCR")
        try:
            assert page2.version.findData("1.9.0") >= 0
            page2.show()
            app.processEvents()
            assert fetch_calls == ["EasyOCR"]
        finally:
            page2.deleteLater()
    finally:
        page.close()
        page.deleteLater()
        ctrl.ocr._closed = True
        ctrl.deleteLater()
        app.processEvents()


def test_onboarding_shortcuts_and_os_tutorial_step(controller, app, monkeypatch):
    from screen_translate.ui import hotkeys

    monkeypatch.setattr(hotkeys.sys, "platform", "linux")
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    onboarding = OCROnboardingWindow(controller)
    try:
        assert "Wayland" in onboarding.shortcut_notice.text()
        assert "--action" in onboarding.shortcut_notice.text()
        onboarding.shortcuts_button.click()
        assert onboarding.pages.currentWidget() is onboarding._shortcuts_page
        assert onboarding.back_button.isVisibleTo(onboarding)
        onboarding.back_button.click()
        assert onboarding.pages.currentIndex() == 0
    finally:
        onboarding.close()
        onboarding.deleteLater()
        app.processEvents()


def test_vision_has_language_choices_with_no_text_provider(controller, create_main_window, app):
    import time

    window = create_main_window()
    controller.settings.set("vision_model", "vision-model")
    controller.settings.set("vision_verified_config", controller.ocr.vision_config().fingerprint())
    window.cb_engine.clear()
    window.cb_engine.addItem("None")
    controller.set_active_backend("None")
    window.refresh_ocr_engines()
    controller.set_active_ocr_backend("LLM vision")
    deadline = time.monotonic() + 3
    while window._lang_loading and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)
    assert window.cb_source.isEnabled() and window.cb_target.isEnabled()
    assert window.cb_source.currentData() == "auto"
    assert window.cb_target.currentData() == "en"
    assert not controller.capture_unavailable_reason()
    make_ready(controller, "Tesseract")
    # Switching out while another language job is pending must discard its callback.
    window._refresh_lang_combos()
    controller.set_active_ocr_backend("Tesseract")
    assert not window._lang_loading
    assert not window.cb_source.isEnabled() and not window.cb_target.isEnabled()


def test_settings_page_defers_heavy_tabs_until_opened(controller, app, monkeypatch):
    from screen_translate.ui.pages.settings_page import SettingsPage

    monkeypatch.setattr(controller.ocr, "refresh", lambda engine: None)
    page = SettingsPage(controller)
    try:
        # Non-General heavy pages (including OCR) are deferred on initial open
        ocr_index = next(i for i, label in page._lazy_page_labels.items() if label == "OCR")
        assert ocr_index in page._lazy_page_builders
        assert not hasattr(page, "_ocr_stack")

        page.open_ocr_setup("EasyOCR")
        assert ocr_index not in page._lazy_page_builders
        assert page._ocr_stack.currentWidget().engine == "EasyOCR"
        # Non-selected OCR engine sub-tabs remain deferred until clicked
        assert len(page._ocr_lazy_builders) >= 3
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()
