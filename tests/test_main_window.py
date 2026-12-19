"""Regression coverage for resize events during FluentWindow construction."""

from __future__ import annotations

import sys
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import QCoreApplication, QPoint, QRect, QSize
from PyQt6.QtGui import QResizeEvent
from PyQt6.QtTest import QTest
from qfluentwidgets import FluentWindow, Theme, setTheme

from screen_translate.ui.pages.main_window import MainWindow


@pytest.mark.parametrize("theme", [Theme.LIGHT, Theme.DARK])
def test_translate_saves_cards_to_anki_page_without_review_bar(app, monkeypatch, tmp_path, theme):
    from screen_translate.config import settings as settings_module
    from screen_translate.config.settings import SettingsManager
    from screen_translate.core.anki import load_collection_cards
    from screen_translate.ui.pages import main_window
    from screen_translate.ui.pages.anki_page import AnkiPage

    setTheme(theme, save=False)
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    settings = SettingsManager()
    settings.set("sourceLang", "ja")
    settings.set("targetLang", "en")
    settings.set("ocr_onboarding_completed", True)
    for method in ("_build_tray", "_connect_signals", "_restore_state"):
        monkeypatch.setattr(MainWindow, method, lambda self: None)
    monkeypatch.setattr(main_window, "edit_flashcard", lambda _parent, draft, decks=None: draft)
    window = MainWindow(Mock(settings=settings))
    try:
        window.resize(700, 540)
        window.show()
        app.processEvents()
        assert "glossaries" not in window.navigationInterface.panel.items
        assert window.navigationInterface.widget("anki") is not None
        assert not hasattr(window, "glossary_picker")
        assert not hasattr(window, "btn_save_term")
        assert not hasattr(window, "btn_make_card")

        window.tb_query.setPlainText("庭")
        window.tb_result.setPlainText("Garden")
        window.tb_query.anki_card_requested.emit("庭")
        card, = load_collection_cards(settings)
        assert (card.front, card.back) == ("庭", "Garden")
        assert window.stackedWidget.currentWidget().objectName() == "translate"

        window.open_anki()
        app.processEvents()
        assert window.stackedWidget.currentWidget().objectName() == "anki"
        anki = window.findChild(AnkiPage)
        assert anki.table.rowCount() == 1
        assert not anki.grab().isNull()
    finally:
        window._is_quitting = True
        window.close()
        window.deleteLater()
        app.processEvents()


def test_sidebar_places_pages_above_capture_actions(app, monkeypatch):
    from PyQt6.QtWidgets import QWidget
    from qfluentwidgets.components.navigation.navigation_widget import NavigationItemHeader, NavigationSeparator

    settings = Mock()
    settings.get.side_effect = lambda _key, default=None: default
    for name in ("_build_tray", "_connect_signals", "_restore_state", "refresh_ocr_compatibility_state"):
        monkeypatch.setattr(MainWindow, name, lambda self: None)
    window = MainWindow(Mock(settings=settings))
    try:
        window.register_internal_pages(QWidget(), QWidget(), QWidget(), QWidget())
        layout = window.navigationInterface.panel.scrollLayout
        items = [layout.itemAt(i).widget() for i in range(layout.count())]
        labels = [
            item.text() if isinstance(item, NavigationItemHeader)
            else "Divider" if isinstance(item, NavigationSeparator)
            else item.property("routeKey") if item is not None else None
            for item in items
        ]
        assert labels == [
            "Pages", "translate", "tools", "anki", "history", "ocr_images", "log",
            "Divider", "Capture actions", "capture_window", "snip", "snip_lens",
        ]
        assert window.navigationInterface.panel.bottomLayout.indexOf(window.navigationInterface.widget("settings_launch")) >= 0
    finally:
        window._is_quitting = True
        window.close()
        window.deleteLater()
        app.processEvents()


@pytest.mark.parametrize("saved_size", ["", "1100,700"])
def test_resize_during_construction_preserves_settings(app, monkeypatch, saved_size):
    setTheme(Theme.DARK, save=False)
    screen = Mock()
    screen.availableGeometry.return_value = QRect(0, 0, 1920, 1080)
    monkeypatch.setattr(MainWindow, "screen", lambda self: screen)
    values = {"main_window_size": saved_size, "ocr_onboarding_completed": True}
    settings = Mock()
    settings.get.side_effect = lambda key, default=None: values.get(key, default)
    controller = Mock(
        settings=settings, capture_window=None, query_window=None,
        result_window=None, mask_window=None,
    )
    errors = []
    monkeypatch.setattr(sys, "excepthook", lambda *error: errors.append(error))

    base_init = FluentWindow.__init__

    def init_with_resize(self):
        base_init(self)
        # Deterministically exercise the early callback on every platform.
        assert not hasattr(self, "controller")
        QCoreApplication.sendEvent(self, QResizeEvent(self.size(), QSize()))

    monkeypatch.setattr(FluentWindow, "__init__", init_with_resize)
    # Build the actual UI, but avoid tray integration and live provider requests.
    for method in ("_build_tray", "_connect_signals", "_restore_state"):
        monkeypatch.setattr(MainWindow, method, lambda self: None)

    window = MainWindow(controller)
    try:
        assert not errors
        settings.set.assert_not_called()
        assert window.size() == (QSize(1100, 700) if saved_size else QSize(950, 600))
        # Native startup/page attachment may resize a still-hidden window.
        # This must not replace the user's requested size before first show.
        window.resize(700, 300)
        app.processEvents()
        settings.set.assert_not_called()
        window.show()
        app.processEvents()
        assert window.size() == (QSize(1100, 700) if saved_size else QSize(950, 600))
        settings.set.reset_mock()
        window.resize(1150, 780)
        window.resize(1200, 800)
        settings.set.assert_not_called()
        QTest.qWait(250)
        assert not errors
        settings.set.assert_called_with("main_window_size", "1200x800")

        settings.set.reset_mock()
        values["save_main_window_size"] = False
        window.resize(1250, 850)
        app.processEvents()
        settings.set.assert_not_called()
        assert not errors
    finally:
        window._is_quitting = True
        window.close()
        window.deleteLater()
        app.processEvents()


@pytest.mark.parametrize("theme", [Theme.LIGHT, Theme.DARK])
def test_ocr_chooser_and_onboarding_preserve_typed_translation(app, monkeypatch, theme):
    from PyQt6.QtWidgets import QLabel

    setTheme(theme, save=False)
    settings = Mock()
    settings.get.side_effect = lambda key, default=None: True if key == "ocr_onboarding_completed" else default
    controller = Mock(settings=settings)
    controller.ocr.ready_engines.return_value = []
    controller.ocr.busy = False
    controller.active_ocr_backend_name.return_value = "Tesseract"
    controller.ocr_source_model_notice.return_value = ""
    controller.capture_unavailable_reason.return_value = "Set up OCR first."
    for method in ("_build_tray", "_connect_signals", "_restore_state"):
        monkeypatch.setattr(MainWindow, method, lambda self: None)
    window = MainWindow(controller)
    try:
        window.cb_source.addItem("English", userData="en")
        controller.resolve_ocr_language_for_backend.return_value = None
        window.refresh_ocr_engines()
        window._add_navigation_items()
        window.refresh_ocr_compatibility_state()
        assert window.cb_ocr.count() == 0
        assert not window.cb_ocr.isEnabled()
        assert not window.btn_capture.isEnabled()
        assert not window.btn_snip.isEnabled()
        assert "⚠" in window.cb_source.itemText(0)
        assert window.btn_translate.isEnabled()
        assert not window.navigationInterface.widget("snip").isEnabled()
        window.tb_query.setPlainText("Typed text")
        window._on_translate_clicked()
        controller.translate_text.assert_called_once_with("Typed text")

        controller.ocr.ready_engines.return_value = ["EasyOCR"]
        controller.active_ocr_backend_name.return_value = "EasyOCR"
        controller.capture_unavailable_reason.return_value = ""
        controller.resolve_ocr_language_for_backend.return_value = "en"
        window.refresh_ocr_engines()
        window.refresh_ocr_compatibility_state()
        assert window.cb_ocr.count() == 1
        assert window.cb_ocr.currentText() == "EasyOCR"
        assert window.btn_capture.isEnabled()
        assert window.btn_snip.isEnabled()
        assert window.cb_source.itemText(0) == "English"

        controller.active_ocr_backend_name.return_value = "[PaddleOCR] PP-OCRv6 Medium"
        controller.ocr_source_model_notice.return_value = "PaddleOCR will read Russian with eslav_PP-OCRv5_mobile_rec."
        window.refresh_ocr_compatibility_state()
        assert not window.btn_ocr_model_warning.isHidden()
        box = Mock()
        dialog = Mock(return_value=box)
        monkeypatch.setattr("screen_translate.ui.pages.main_window.MessageBox", dialog)
        window.btn_ocr_model_warning.click()
        assert "eslav_PP-OCRv5_mobile_rec" in dialog.call_args.args[1]
        box.exec.assert_called_once()
        controller.active_ocr_backend_name.return_value = "EasyOCR"
        controller.ocr_source_model_notice.return_value = "EasyOCR will read Russian with cyrillic_g2."
        window.refresh_ocr_compatibility_state()
        assert not window.btn_ocr_model_warning.isHidden()
        window.btn_ocr_model_warning.click()
        assert "cyrillic_g2" in dialog.call_args.args[1]
        controller.ocr_source_model_notice.return_value = ""
        window.refresh_ocr_compatibility_state()
        assert window.btn_ocr_model_warning.isHidden()

        assert window.findChild(QLabel, "ocr_setup_hint") is None
        assert window.btn_ocr_setup.accessibleName() == "Set up OCR"
        assert window.btn_ocr_setup.width() == 32
        controller.active_ocr_backend_name.return_value = "[PaddleOCR] PP-OCRv6 Medium"
        controller.ocr_source_model_notice.return_value = "PaddleOCR will read Russian with eslav_PP-OCRv5_mobile_rec."
        window.refresh_ocr_compatibility_state()
        window.show()
        app.processEvents()
        for width in (950, 700):
            window.resize(width, 600)
            app.processEvents()
            viewport = window._workspace_page.viewport()
            for control in (
                window.btn_clear, window.cb_engine, window.cb_target, window.btn_language_help, window.btn_ocr_model_warning,
            ):
                right = control.mapTo(viewport, QPoint(control.width(), 0)).x()
                assert right <= viewport.width(), f"Control is clipped at window width {width}"
    finally:
        window._is_quitting = True
        window.close()
        window.deleteLater()
        app.processEvents()


def test_mask_window_hover_and_context_menu(app, monkeypatch, tmp_path):
    from qfluentwidgets import Slider

    from screen_translate.config import settings as settings_module
    from screen_translate.config.settings import SettingsManager
    from screen_translate.ui.windows.mask_window import MaskWindow

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    settings = SettingsManager()
    controller = Mock(settings=settings, main_window=None, settings_page=None)

    mask = MaskWindow(controller)
    try:
        mask.show()
        app.processEvents()
        mask._hovered = False
        mask._update_controls_visibility()
        assert not mask._controls_bar.isVisible()

        mask._hovered = True
        mask._update_controls_visibility()
        assert mask._controls_bar.isVisible()
        assert mask._size_grip.isVisible()

        mask.set_overlay_opacity(0.45)
        assert settings.get("mask_window_opacity") == pytest.approx(0.45)
        assert mask._opacity_slider.value() == 45
        assert mask._opacity_lbl.text() == "45%"

        mask.set_show_controls_on_hover(False)
        assert settings.get("mask_window_show_controls_on_hover") is False
        assert not mask._controls_bar.isVisible()

        menu = mask._build_context_menu()
        labels = [act.text() for act in menu.actions() if not act.isSeparator()]
        assert any("Change Color" in label for label in labels)
        assert any(label.startswith("Opacity (45%)") for label in labels)
        assert "Show Controls on Hover" in labels
        assert "Pinned (Frameless)" in labels
        assert "Always on Top" in labels
        assert "Close" in labels
        assert menu.findChild(Slider) is not None
    finally:
        mask._hover_leave_timer.stop()
        mask.close()
        mask.deleteLater()
        app.processEvents()


def test_tray_menu_layout_and_ocr_readiness(app, monkeypatch):
    from screen_translate import __version__

    settings = Mock()
    settings.get.side_effect = lambda key, default=None: True if key == "ocr_onboarding_completed" else default
    controller = Mock(
        settings=settings,
        capture_window=Mock(),
        query_window=Mock(),
        result_window=Mock(),
        mask_window=Mock(),
    )
    controller.ocr.ready_engines.return_value = []
    controller.ocr.busy = False
    controller.active_ocr_backend_name.return_value = "Tesseract"
    controller.capture_unavailable_reason.return_value = "Set up OCR first."

    for method in ("_connect_signals", "_restore_state"):
        monkeypatch.setattr(MainWindow, method, lambda self: None)

    window = MainWindow(controller)
    try:
        tray_menu = window._tray.contextMenu()
        assert tray_menu is not None
        top_labels = [act.text() for act in tray_menu.actions() if not act.isSeparator()]
        assert not tray_menu.actions()[0].isEnabled()
        assert top_labels == [
            f"Screen Translate v{__version__}",
            "Open Capture Window",
            "Capture Region",
            "Capture Presets",
            "View",
            "Toggle Main Window",
            "Exit",
        ]
        view_action = next(act for act in tray_menu.actions() if act.text() == "View")
        view_menu = view_action.menu()
        assert view_menu is not None
        view_labels = [act.text() for act in view_menu.actions() if not act.isSeparator()]
        assert view_labels == [
            "Tools",
            "History",
            "OCR Images",
            "Log",
            "Settings",
            "Query Window",
            "Result Window",
            "Mask Window",
        ]

        window.refresh_ocr_compatibility_state()
        assert not window._tray_capture_action.isEnabled()
        assert not window._tray_snip_action.isEnabled()

        controller.capture_unavailable_reason.return_value = ""
        window.refresh_ocr_compatibility_state()
        assert window._tray_capture_action.isEnabled()
        assert window._tray_snip_action.isEnabled()
    finally:
        window._is_quitting = True
        window._tray.hide()
        window.close()
        window.deleteLater()
        app.processEvents()


@pytest.mark.parametrize("state", ["maximized", "fullscreen"])
def test_window_state_keeps_normal_geometry_and_fits_smaller_screen(app, monkeypatch, state):
    for method in ("_build_tray", "_connect_signals", "_restore_state"):
        monkeypatch.setattr(MainWindow, method, lambda self: None)
    if sys.platform == "win32" and app.platformName() == "offscreen":
        # Qt has no native HWND for the frameless library's blur-effect check.
        monkeypatch.setattr("qframelesswindow.windows.win_utils.isMaximized", lambda _handle: False)
    values = {"ocr_onboarding_completed": True, "main_window_size": "3840x2160"}
    settings = Mock()
    settings.get.side_effect = values.get
    settings.set.side_effect = values.__setitem__
    controller = Mock(settings=settings)
    window = MainWindow(controller)
    try:
        window.show_and_raise()
        app.processEvents()
        assert window.screen().availableGeometry().contains(window.frameGeometry())
        window.resize(710, 480)
        QTest.qWait(250)
        normal = values["main_window_size"]
        assert normal == "710x480"
        if state == "maximized":
            window.showMaximized()
        else:
            window.showFullScreen()
        app.processEvents()
        assert values["main_window_state"] == state
        assert values["main_window_size"] == normal
        window.hide()
        window.show_and_raise()
        app.processEvents()
        assert window.isMaximized() if state == "maximized" else window.isFullScreen()
    finally:
        window._is_quitting = True
        window.close()
        window.deleteLater()
        app.processEvents()

    restored = MainWindow(controller)
    try:
        restored.show_and_raise()
        app.processEvents()
        assert restored.isMaximized() if state == "maximized" else restored.isFullScreen()
        restored.showNormal()
        app.processEvents()
        assert values["main_window_state"] == "normal"
        assert restored.size() == QSize(710, 480)
    finally:
        restored._is_quitting = True
        restored.close()
        restored.deleteLater()
        app.processEvents()
