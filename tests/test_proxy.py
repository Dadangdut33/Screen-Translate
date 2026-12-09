"""Tests for proxy collections, per-method routing, and non-spurious reloads."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

from PyQt6.QtCore import QEvent
from PyQt6.QtGui import QFocusEvent
from PyQt6.QtWidgets import QFormLayout, QGroupBox, QWidget

from screen_translate.config import settings as settings_module
from screen_translate.config.settings import SettingsManager
from screen_translate.core.translation.proxy import (
    PROXY_ASSIGN_INHERIT,
    PROXY_ASSIGN_NONE,
    PROXY_TARGET_OCR_DEFAULT,
    PROXY_TARGET_OCR_UNLIMITED,
    PROXY_TARGET_OCR_VISION,
    PROXY_TARGET_TRANSLATION_DEEPL,
    PROXY_TARGET_TRANSLATION_DEFAULT,
    PROXY_TARGET_TRANSLATION_TRANSLATORS,
    build_translation_proxies,
    get_proxy_collections,
    resolve_proxy_for_target,
    translation_no_proxy,
)
from screen_translate.ui.ocr_controller import OCRController
from screen_translate.ui.pages.settings.proxy import build_proxy_page


def test_proxy_collections_migrate_legacy_and_resolve_per_method(monkeypatch, tmp_path):
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    settings = SettingsManager()
    settings.set("translation_proxy_enabled", True)
    settings.set("translation_proxy_http", "http://legacy-http:8080")
    settings.set("translation_proxy_https", "http://legacy-https:8443")
    settings.set("translation_proxy_no_proxy", "localhost\n127.0.0.1")

    cols = get_proxy_collections(settings)
    assert len(cols) == 1
    assert cols[0]["id"] == "default"
    assert cols[0]["name"] == "Default"
    assert build_translation_proxies(settings) == {
        "http": "http://legacy-http:8080",
        "https": "http://legacy-https:8443",
    }
    assert translation_no_proxy(settings) == "localhost,127.0.0.1"

    # Now define multiple collections and route translation vs OCR independently
    settings.set(
        "proxy_collections",
        [
            {
                "id": "default",
                "name": "Home",
                "http": "http://home:8080",
                "https": "http://home:8080",
                "no_proxy": "localhost",
            },
            {
                "id": "jp_vpn",
                "name": "Japan VPN",
                "http": "http://jp:9000",
                "https": "http://jp:9000",
                "no_proxy": "127.0.0.1",
            },
        ],
    )
    settings.set(
        "proxy_assignments",
        {
            PROXY_TARGET_TRANSLATION_DEFAULT: "default",
            PROXY_TARGET_TRANSLATION_TRANSLATORS: "jp_vpn",
            PROXY_TARGET_TRANSLATION_DEEPL: PROXY_ASSIGN_INHERIT,
            PROXY_TARGET_OCR_DEFAULT: PROXY_ASSIGN_NONE,
            PROXY_TARGET_OCR_VISION: "jp_vpn",
            PROXY_TARGET_OCR_UNLIMITED: PROXY_ASSIGN_INHERIT,
        },
    )

    tr_proxies, tr_no_proxy = resolve_proxy_for_target(
        settings, PROXY_TARGET_TRANSLATION_TRANSLATORS, deterministic=True
    )
    assert tr_proxies == {"http": "http://jp:9000", "https": "http://jp:9000"}
    assert tr_no_proxy == "127.0.0.1"

    deepl_proxies, deepl_no_proxy = resolve_proxy_for_target(
        settings, PROXY_TARGET_TRANSLATION_DEEPL, deterministic=True
    )
    assert deepl_proxies == {"http": "http://home:8080", "https": "http://home:8080"}
    assert deepl_no_proxy == "localhost"

    vision_proxies, vision_no_proxy = resolve_proxy_for_target(
        settings, PROXY_TARGET_OCR_VISION, deterministic=True
    )
    assert vision_proxies == {"http": "http://jp:9000", "https": "http://jp:9000"}
    assert vision_no_proxy == "127.0.0.1"

    unlimited_proxies, unlimited_no_proxy = resolve_proxy_for_target(
        settings, PROXY_TARGET_OCR_UNLIMITED, deterministic=True
    )
    assert unlimited_proxies == {}
    assert unlimited_no_proxy == ""


def test_proxy_page_has_no_spurious_reloads_and_isolates_ocr_vs_translation(
    app, monkeypatch, tmp_path
):
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    settings = SettingsManager()
    settings.set("translation_proxy_enabled", True)
    settings.set("translation_proxy_http", "http://127.0.0.1:8080")
    settings.set(
        "proxy_assignments",
        {
            PROXY_TARGET_TRANSLATION_DEFAULT: "default",
            PROXY_TARGET_TRANSLATION_TRANSLATORS: PROXY_ASSIGN_INHERIT,
            PROXY_TARGET_OCR_DEFAULT: PROXY_ASSIGN_NONE,
            PROXY_TARGET_OCR_VISION: PROXY_ASSIGN_INHERIT,
            PROXY_TARGET_OCR_UNLIMITED: PROXY_ASSIGN_INHERIT,
        },
    )

    ocr_emit_mock = Mock()
    reload_mock = Mock()
    controller = SimpleNamespace(
        reload_translation_backends=reload_mock,
        ocr=SimpleNamespace(changed=SimpleNamespace(emit=ocr_emit_mock)),
    )

    def group_form(title: str) -> tuple[QGroupBox, QFormLayout]:
        group = QGroupBox(title)
        return group, QFormLayout(group)

    dialog = SimpleNamespace(s=settings, controller=controller, _group_form=group_form)
    page = build_proxy_page(dialog)
    try:
        # Building the page must not reload backends
        assert reload_mock.call_count == 0
        assert ocr_emit_mock.call_count == 0

        # Merely focusing into & out of proxy textboxes without changing text must NOT reload
        for editor in (dialog._proxy_http, dialog._proxy_https, dialog._proxy_no_proxy):
            editor.focusOutEvent(QFocusEvent(QEvent.Type.FocusOut))
        dialog._le_proxy_collection_name.editingFinished.emit()
        assert reload_mock.call_count == 0
        assert ocr_emit_mock.call_count == 0

        # Add a second collection assigned strictly to OCR Vision
        dialog._btn_add_proxy_collection.click()
        new_col_id = dialog._cb_proxy_collection.currentData()
        assert new_col_id != "default"
        # Adding an empty collection doesn't reload backends
        assert reload_mock.call_count == 0

        # Rename the collection: shouldn't reload backends either
        dialog._le_proxy_collection_name.setText("OCR Proxy")
        dialog._le_proxy_collection_name.editingFinished.emit()
        assert reload_mock.call_count == 0
        assert ocr_emit_mock.call_count == 0

        # Route Vision OCR to the new collection -> triggers OCR change ONLY, NOT translation reload
        vision_combo = dialog._proxy_assignment_combos[PROXY_TARGET_OCR_VISION]
        idx = vision_combo.findData(new_col_id)
        assert idx >= 0
        vision_combo.setCurrentIndex(idx)
        assert ocr_emit_mock.call_count == 1
        assert reload_mock.call_count == 0

        # Edit HTTPS proxy inside the OCR-only collection -> triggers OCR change ONLY, NOT translation reload
        dialog._proxy_https.setPlainText("http://127.0.0.1:9999")
        dialog._proxy_https.focusOutEvent(QFocusEvent(QEvent.Type.FocusOut))
        assert ocr_emit_mock.call_count == 2
        assert reload_mock.call_count == 0

        # Edit Default collection (used by Translation Default) -> triggers translation reload ONLY
        default_idx = dialog._cb_proxy_collection.findData("default")
        dialog._cb_proxy_collection.setCurrentIndex(default_idx)
        dialog._proxy_http.setPlainText("http://127.0.0.1:7890")
        dialog._proxy_http.focusOutEvent(QFocusEvent(QEvent.Type.FocusOut))
        assert reload_mock.call_count == 1
        assert ocr_emit_mock.call_count == 2
        assert settings.get("translation_proxy_http") == "http://127.0.0.1:7890"

        # Delete the OCR-only collection -> resets OCR Vision assignment back to inherit & notifies OCR only
        ocr_col_idx = dialog._cb_proxy_collection.findData(new_col_id)
        dialog._cb_proxy_collection.setCurrentIndex(ocr_col_idx)
        dialog._btn_delete_proxy_collection.click()
        assert ocr_emit_mock.call_count == 3
        assert reload_mock.call_count == 1
        assert settings.get("proxy_assignments")[PROXY_TARGET_OCR_VISION] == PROXY_ASSIGN_INHERIT
    finally:
        page.deleteLater()
        app.processEvents()


def test_settings_page_has_dedicated_proxy_page_and_translation_has_no_proxy_tab(
    app, monkeypatch, tmp_path
):
    from screen_translate.ui.controller import AppController
    from screen_translate.ui.pages.settings_page import SettingsPage

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda self: None)
    settings = SettingsManager()
    ctrl = AppController(settings)
    page = SettingsPage(ctrl)
    try:
        nav_labels = [
            page._nav_list.item(i).data(256)  # Qt.ItemDataRole.UserRole == 256
            for i in range(page._nav_list.count())
        ]
        assert "Proxy" in nav_labels

        tr_row = nav_labels.index("Translation")
        page._nav_list.setCurrentRow(tr_row)
        app.processEvents()
        assert "proxy" not in page._translation_sections.items

        proxy_row = nav_labels.index("Proxy")
        page._nav_list.setCurrentRow(proxy_row)
        app.processEvents()
        assert isinstance(page._pages.currentWidget(), QWidget)
        assert hasattr(page, "_proxy_assignment_combos")
    finally:
        page.close()
        page.deleteLater()
        ctrl.ocr._closed = True
        ctrl.deleteLater()
        app.processEvents()


def test_ocr_controller_uses_per_method_proxy_routing(app, monkeypatch, tmp_path):
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda self: None)
    settings = SettingsManager()
    settings.set("translation_proxy_enabled", True)
    settings.set(
        "proxy_collections",
        [
            {"id": "c_vis", "name": "Vision", "http": "http://v:1111", "https": "http://v:2222", "no_proxy": "a.local"},
            {"id": "c_unl", "name": "Unlimited", "http": "http://u:3333", "https": "", "no_proxy": ""},
        ],
    )
    settings.set(
        "proxy_assignments",
        {
            PROXY_TARGET_OCR_DEFAULT: PROXY_ASSIGN_NONE,
            PROXY_TARGET_OCR_VISION: "c_vis",
            PROXY_TARGET_OCR_UNLIMITED: "c_unl",
        },
    )

    ocr = OCRController(settings)
    try:
        vcfg = ocr.vision_config()
        assert vcfg.proxy_http == "http://v:1111"
        assert vcfg.proxy_https == "http://v:2222"
        assert vcfg.no_proxy == "a.local"

        ucfg = ocr.unlimited_ocr_config()
        assert ucfg.proxy_enabled is True
        assert ucfg.proxy_http == "http://u:3333"
        assert ucfg.proxy_https == ""
    finally:
        ocr._closed = True
