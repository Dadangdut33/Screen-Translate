"""Tests for pynput cross-OS hotkeys, custom task bindings, and IPC CLI."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import QSize, Qt, QThread
from PyQt6.QtGui import QKeyEvent

from screen_translate.config import settings as settings_module
from screen_translate.config.settings import SettingsManager
from screen_translate.ipc import (
    IPCServer,
    focus_existing_instance,
    handle_ipc_request,
    parse_cli_args,
    resolve_cli_text,
    send_ipc_command,
)
from screen_translate.ui import hotkeys
from screen_translate.ui.pages.settings.hotkey_task_dialog import HotkeyTaskDialog, SnipMenuEditorDialog
from screen_translate.ui.pages.settings.hotkeys import (
    HotkeyBindingsEditor,
    ShortcutRecorderButton,
    key_event_to_shortcut,
    pynput_key_to_name,
)
from screen_translate.ui.pages.settings.snip_menu import SnipMenuEditorWidget
from screen_translate.ui.widgets import IconPickerToolButton
from screen_translate.ui.widgets.icons import load_qta_icon


def test_admin_launch_requests_uac_and_waits_for_existing_instance(monkeypatch):
    from screen_translate.core import windows_admin

    monkeypatch.setattr(windows_admin.sys, "platform", "win32")
    execute = Mock(return_value=33)
    monkeypatch.setattr(windows_admin.ctypes, "windll", SimpleNamespace(shell32=SimpleNamespace(ShellExecuteW=execute)), raising=False)
    monkeypatch.setattr(windows_admin, "resolve_launch_command", lambda **kw: ("Screen Translate.exe", []))

    assert windows_admin.launch_as_admin(wait_for_pid=42)
    assert execute.call_args.args[1:4] == ("runas", "Screen Translate.exe", "--wait-for-exit 42")
    assert parse_cli_args(["--wait-for-exit", "42"]).wait_for_exit == 42
    execute.return_value = 5
    assert not windows_admin.launch_as_admin()


def test_format_pynput_hotkey_and_key_event():
    assert hotkeys.format_pynput_hotkey("ctrl+alt+t") == "<ctrl>+<alt>+t"
    assert hotkeys.format_pynput_hotkey("super+shift+f5") == "<cmd>+<shift>+<f5>"
    with pytest.raises(ValueError):
        hotkeys.format_pynput_hotkey("ctrl+notakey")

    ev = QKeyEvent(
        QKeyEvent.Type.KeyPress,
        int(Qt.Key.Key_L),
        Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier,
    )
    assert key_event_to_shortcut(ev) == "ctrl+alt+l"


def test_legacy_hotkey_migration_preserves_existing_settings(app, monkeypatch, tmp_path):
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    settings = SettingsManager()
    settings.set("hk_snip_cap", "ctrl+shift+s")
    settings.set("hk_snip_cap_delay", 150)
    settings.set("hk_cap_window", "ctrl+shift+c")
    settings.set("hk_cap_window_delay", 500)

    bindings = hotkeys.load_hotkey_bindings(settings)
    assert bindings == [
        {"action": "snip", "shortcut": "ctrl+shift+s", "delay_ms": 150, "enabled": True},
        {"action": "capture", "shortcut": "ctrl+shift+c", "delay_ms": 500, "enabled": True},
    ]


@pytest.mark.parametrize(
    "plat,session,display,expected_supported,expected_avail",
    [
        ("win32", "", "", True, True),
        ("darwin", "", "", True, False),
        ("linux", "x11", ":0", True, True),
        ("linux", "wayland", "", False, False),
    ],
)
def test_platform_hotkey_status_across_os(monkeypatch, plat, session, display, expected_supported, expected_avail):
    monkeypatch.setattr(hotkeys.sys, "platform", plat)
    monkeypatch.setattr(hotkeys, "_macos_accessibility_trusted", lambda: False)
    if session:
        monkeypatch.setenv("XDG_SESSION_TYPE", session)
    else:
        monkeypatch.delenv("XDG_SESSION_TYPE", raising=False)
    if display:
        monkeypatch.setenv("DISPLAY", display)
    else:
        monkeypatch.delenv("DISPLAY", raising=False)

    status = hotkeys.platform_hotkey_status()
    assert status["supported"] is expected_supported
    assert status["available"] is expected_avail
    if plat == "linux" and session == "wayland":
        assert "--action" in status["guidance"]


def test_hotkey_editor_add_reset_and_live_reload(app, monkeypatch, tmp_path):
    from PyQt6.QtWidgets import QDialog

    from screen_translate.ui.pages.settings import hotkeys as hotkeys_settings

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    settings = SettingsManager()
    mgr = Mock()
    mgr.last_error = ""
    mgr.active_count = 2
    ctrl = SimpleNamespace(settings=settings, hotkey_manager=mgr, available_backend_names=lambda: ["None"])

    confirm_result = [False]
    confirm_mock = Mock(side_effect=lambda *_a, **_kw: confirm_result[0])
    monkeypatch.setattr(hotkeys_settings, "confirm_reset_defaults", confirm_mock)

    add_accept = [False]

    def fake_exec(self) -> int:
        return int(QDialog.DialogCode.Accepted if add_accept[0] else QDialog.DialogCode.Rejected)

    monkeypatch.setattr(hotkeys_settings.HotkeyTaskDialog, "exec", fake_exec)

    editor = HotkeyBindingsEditor(ctrl)
    try:
        initial = editor.table.rowCount()
        # Canceling Add dialog does not add a row
        editor.btn_add.click()
        assert editor.table.rowCount() == initial

        # Accepting Add dialog appends the new binding
        add_accept[0] = True
        editor.btn_add.click()
        assert editor.table.rowCount() == initial + 1
        assert mgr.reload.called

        # Declining modal confirmation leaves added shortcut intact
        editor.btn_reset.click()
        assert confirm_mock.call_count == 1
        assert editor.table.rowCount() == initial + 1

        # Delete confirmation: cancel keeps row, confirm removes it
        delete_confirm = [False]
        monkeypatch.setattr(
            hotkeys_settings,
            "confirm_action",
            Mock(side_effect=lambda *_a, **_kw: delete_confirm[0]),
        )
        editor.table.selectRow(initial)
        editor.btn_remove.click()
        assert editor.table.rowCount() == initial + 1

        delete_confirm[0] = True
        editor.btn_remove.click()
        assert editor.table.rowCount() == initial

        # Accepting modal confirmation restores defaults
        editor.btn_add.click()
        assert editor.table.rowCount() == initial + 1
        confirm_result[0] = True
        editor.btn_reset.click()
        assert confirm_mock.call_count == 2
        assert editor.table.rowCount() == len(hotkeys.default_hotkey_bindings())
    finally:
        editor.deleteLater()
        app.processEvents()


def test_cli_parse_and_ipc_server_round_trip(app, monkeypatch, tmp_path):
    args = parse_cli_args(["--action", "snip-lens", "--source", "ja", "--target", "en", "--json"])
    assert args.action == "snip-lens"
    assert args.source == "ja"
    assert args.target == "en"
    assert args.json is True

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    settings = SettingsManager()
    controller = Mock()
    controller.settings = settings
    controller._backends = {}
    controller.main_window = Mock()
    controller.capture_unavailable_reason.return_value = ""
    controller.active_ocr_backend_name.return_value = "Tesseract"
    controller.active_backend_name.return_value = "translators-google"
    controller.ocr.ready_engines.return_value = ["Tesseract"]

    server_name = f"st-test-{uuid.uuid4().hex[:8]}"
    server = IPCServer(controller, server_name)
    assert server.start()
    try:
        # Pump the main event loop on a short background call or thread so QLocalServer accepts connections.
        class _ClientThread(QThread):
            def __init__(self, payload: dict[str, object]) -> None:
                super().__init__()
                self.payload = payload
                self.result: dict[str, object] | None = None

            def run(self) -> None:
                self.result = send_ipc_command(server_name, self.payload, timeout_ms=2000)

        def call_ipc(payload: dict[str, object]) -> dict[str, object] | None:
            client = _ClientThread(payload)
            client.start()
            while client.isRunning():
                app.processEvents()
                client.wait(10)
            return client.result

        res_status = call_ipc({"action": "status"})
        assert res_status is not None and res_status["ok"] is True
        assert res_status["ocr_backend"] == "Tesseract"

        res_translate = call_ipc({"action": "translate", "text": "Hello", "source": "en", "target": "ja"})
        assert res_translate is not None and res_translate["ok"] is True
        controller.translate_text.assert_called_once_with("Hello")
        assert settings.get("targetLang") == "ja"

        # Blocked capture action returns ok=False with reason.
        controller.capture_unavailable_reason.return_value = "OCR not ready"
        err = handle_ipc_request(controller, {"action": "snip-lens"})
        assert err["ok"] is False and "not ready" in err["error"]
    finally:
        server.stop()
        server.deleteLater()
        app.processEvents()


def test_ipc_missing_server_returns_none(app):
    assert send_ipc_command(f"nonexistent-{uuid.uuid4().hex}", {"action": "status"}, timeout_ms=300) is None


def test_hotkey_duplicate_and_task_workflow_dialog(app, monkeypatch, tmp_path):
    from PIL import Image

    from screen_translate.ui.pages.settings import hotkeys as hotkeys_settings

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    settings = SettingsManager()
    mgr = Mock()
    mgr.last_error = ""
    mgr.active_count = 2
    ctrl = SimpleNamespace(settings=settings, hotkey_manager=mgr, available_backend_names=lambda: ["None"])

    custom_icon = tmp_path / "custom_icon.png"
    Image.new("RGBA", (24, 24), (255, 80, 0, 255)).save(custom_icon)
    assert not load_qta_icon(str(custom_icon)).isNull()

    editor = HotkeyBindingsEditor(ctrl)
    try:
        before = editor.table.rowCount()
        # Canceling duplicate confirmation leaves count unchanged
        monkeypatch.setattr(hotkeys_settings, "confirm_action", Mock(return_value=False))
        editor.duplicate_binding(0)
        assert editor.table.rowCount() == before

        # Confirming duplicate clones row
        monkeypatch.setattr(hotkeys_settings, "confirm_action", Mock(return_value=True))
        editor.duplicate_binding(0)
        assert editor.table.rowCount() == before + 1
        bindings = hotkeys.load_hotkey_bindings(settings)
        assert "(Copy)" in bindings[1]["description"]
        assert bindings[1]["shortcut"] == ""

        dlg = HotkeyTaskDialog(ctrl, bindings[1])
        try:
            dlg._ed_desc.setText("Silent Grab Result")
            dlg._ed_ipc.setText("Silent Grab!")
            dlg._btn_icon.set_icon_name(str(custom_icon))
            dlg._chk_override_after.setChecked(True)
            dlg._chk_quick_menu.setChecked(False)
            dlg._cb_after_action.setCurrentIndex(dlg._cb_after_action.findData("grab_result"))
            dlg._chk_override_vis.setChecked(True)
            dlg._tri_hide_mw.setCurrentIndex(dlg._tri_hide_mw.findData("yes"))
            dlg._tri_show_qw.setCurrentIndex(dlg._tri_show_qw.findData("no"))
            dlg._tri_show_rw.setCurrentIndex(dlg._tri_show_rw.findData("yes"))
            dlg._chk_override_sound.setChecked(True)
            dlg._tri_sound_enabled.setCurrentIndex(dlg._tri_sound_enabled.findData("no"))
            dlg._cb_sound_file.setCurrentIndex(dlg._cb_sound_file.findData("soft_chime"))
            edited = dlg.result_binding()
        finally:
            dlg.close()
            dlg.deleteLater()
            app.processEvents()

        assert edited["description"] == "Silent Grab Result"
        assert edited["ipc_name"] == "silent-grab"
        assert edited["icon"] == str(custom_icon)
        assert edited["task_settings"]["after_capture_action"] == "grab_result"
        assert edited["task_settings"]["hide_main_on_capture"] == "yes"
        assert edited["task_settings"]["show_query_after"] == "no"
        assert edited["task_settings"]["show_result_after"] == "yes"
        assert edited["task_settings"]["override_sound"] is True
        assert edited["task_settings"]["sound_enabled"] == "no"
        assert edited["task_settings"]["sound_file"] == "soft_chime"

        bindings[1] = edited
        hotkeys.save_hotkey_bindings(settings, bindings)
        reloaded = hotkeys.load_hotkey_bindings(settings)
        assert reloaded[1]["description"] == "Silent Grab Result"
        assert reloaded[1]["ipc_name"] == "silent-grab"
        assert reloaded[1]["task_settings"]["show_result_after"] == "yes"
        assert reloaded[1]["task_settings"]["override_sound"] is True
        assert reloaded[1]["task_settings"]["sound_enabled"] == "no"
        assert reloaded[1]["task_settings"]["sound_file"] == "soft_chime"

        # Table shows Action column, IPC Name column, and enables horizontal scroll when narrow
        editor.reload_from_settings()
        editor.resize(450, 360)
        app.processEvents()
        assert editor.table.columnCount() == 7
        assert editor.table.scrollDelagate.hScrollBar._isForceHidden is False
        assert editor.table.scrollDelagate.hScrollBar.maximum() > 0
        assert "Grab Translated" in editor.table.item(1, 2).text()
        assert hotkeys.find_binding_by_ipc_name(settings, "silent-grab") is not None
    finally:
        editor.deleteLater()
        app.processEvents()


def test_snip_menu_editor_customizes_and_persists_items(app, monkeypatch, tmp_path):
    from PyQt6.QtWidgets import QDialog

    from screen_translate.ui.pages.settings import snip_menu as snip_menu_settings

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    settings = SettingsManager()
    ctrl = SimpleNamespace(settings=settings, available_backend_names=lambda: ["None"])

    add_accept = [False]
    monkeypatch.setattr(
        snip_menu_settings.SnipMenuItemAddDialog,
        "exec",
        lambda self: int(QDialog.DialogCode.Accepted if add_accept[0] else QDialog.DialogCode.Rejected),
    )

    dlg = SnipMenuEditorDialog(ctrl)
    try:
        initial_items = len(hotkeys.load_snip_menu_items(settings))
        initial_rows = dlg.table.rowCount()
        assert initial_rows == initial_items + 1  # includes Row 2 divider
        assert dlg.table.columnWidth(0) == 30
        assert dlg.table.columnWidth(2) >= 56
        icon_wrap = dlg.table.cellWidget(0, 2)
        icon_btn = icon_wrap.findChild(IconPickerToolButton)
        assert icon_btn is not None
        assert icon_btn.size() == QSize(34, 34)

        # Canceling Add dialog does not add a row
        dlg._add_item()
        assert dlg.table.rowCount() == initial_rows

        # Accepting Add dialog adds the configured item into its row group
        add_accept[0] = True
        dlg._add_item()
        assert dlg.table.rowCount() == initial_rows + 1
        dlg._save_and_accept()
        saved = hotkeys.load_snip_menu_items(settings)
        assert len(saved) == initial_items + 1
        assert any(it["action"] == "grab_result" and it["row"] == 1 for it in saved)
    finally:
        dlg.close()
        dlg.deleteLater()
        app.processEvents()

    # Auto-saving Settings widget + for_menu_item dialog with no un-layouted overlapping widgets
    widget = SnipMenuEditorWidget(ctrl, auto_save=True)
    menu_item_dlg = HotkeyTaskDialog(
        ctrl,
        {"action": "snip", "label": "OCR and Translate", "task_settings": {}},
        for_menu_item=True,
    )
    try:
        assert menu_item_dlg._cb_action is None
        assert menu_item_dlg._chk_quick_menu is None
        assert menu_item_dlg._cb_after_action is None
        menu_item_dlg._chk_override_after.setChecked(True)
        ts = menu_item_dlg.result_task_settings()
        assert ts["override_after_capture"] is True

        before_items = len(hotkeys.load_snip_menu_items(settings))
        assert widget.table.columnCount() == 10
        widget.resize(450, 420)
        widget.show()
        app.processEvents()
        assert widget.table.scrollDelagate.hScrollBar._isForceHidden is False
        assert widget.table.scrollDelagate.hScrollBar.maximum() > 0

        widget.resize(1300, 420)
        app.processEvents()
        assert widget.table.scrollDelagate.hScrollBar.maximum() == 0

        # Row 2 Quick Controls appear right inside the table with a Row 2 divider, and grabber reorder persists
        assert any(item["action"] == "swap_languages" and item["row"] == 2 for item in hotkeys.load_snip_menu_items(settings))
        assert 2 in widget._divider_row_num.values()
        first_action = hotkeys.load_snip_menu_items(settings)[0]["action"]
        assert widget.move_row(0, 2) is True
        assert hotkeys.load_snip_menu_items(settings)[2]["action"] == first_action
        assert widget.move_row(2, 0) is True

        # Assigning rows 1..7 adds a Row 7 divider & automatically moves the item into Row 7,
        # and changing it back to Row 1 automatically moves it back and removes the Row 7 divider.
        assert not hasattr(widget, "cb_max_rows")
        row_combo = widget.table.cellWidget(0, 5)
        assert row_combo.count() == 7
        row_combo.setCurrentIndex(row_combo.findData(7))
        saved_after_move_7 = hotkeys.load_snip_menu_items(settings)
        assert saved_after_move_7[-1]["action"] == first_action
        assert saved_after_move_7[-1]["row"] == 7
        assert 7 in widget._divider_row_num.values()

        moved_table_row = widget._item_idx_to_table_row[len(saved_after_move_7) - 1]
        moved_row_combo = widget.table.cellWidget(moved_table_row, 5)
        moved_row_combo.setCurrentIndex(moved_row_combo.findData(1))
        saved_after_move_1 = hotkeys.load_snip_menu_items(settings)
        assert 7 not in widget._divider_row_num.values()
        assert any(it["action"] == first_action and it["row"] == 1 for it in saved_after_move_1)

        widget._add_item()
        assert len(hotkeys.load_snip_menu_items(settings)) == before_items + 1
        added_table_row = widget.table.currentRow()

        # Inline delete confirmation: cancel keeps item, confirm removes it
        monkeypatch.setattr(snip_menu_settings, "confirm_action", Mock(return_value=False))
        widget.table.cellWidget(added_table_row, 9).click()
        assert len(hotkeys.load_snip_menu_items(settings)) == before_items + 1
        monkeypatch.setattr(snip_menu_settings, "confirm_action", Mock(return_value=True))
        widget.table.cellWidget(added_table_row, 9).click()
        assert len(hotkeys.load_snip_menu_items(settings)) == before_items

        # Duplicate confirmation: cancel keeps count, confirm duplicates row
        widget.table.selectRow(0)
        monkeypatch.setattr(snip_menu_settings, "confirm_action", Mock(return_value=False))
        widget.btn_duplicate.click()
        assert len(hotkeys.load_snip_menu_items(settings)) == before_items
        monkeypatch.setattr(snip_menu_settings, "confirm_action", Mock(return_value=True))
        widget.btn_duplicate.click()
        assert len(hotkeys.load_snip_menu_items(settings)) == before_items + 1
        widget.table.cellWidget(1, 9).click()
        assert len(hotkeys.load_snip_menu_items(settings)) == before_items

        # Button / icon / text color dialog & adaptive contrast presets
        from screen_translate.ui.pages.settings.snip_menu import SnipItemStyleDialog

        style_dlg = SnipItemStyleDialog({"action": "translate", "label": "OCR and Translate"}, is_primary=True)
        try:
            idx_blue = style_dlg._cb_btn.findData("blue")
            style_dlg._cb_btn.setCurrentIndex(idx_blue)
            idx_light = style_dlg._cb_icon.findData("light")
            style_dlg._cb_icon.setCurrentIndex(idx_light)
            b_col, i_col, t_col = style_dlg.result_colors()
            assert (b_col, i_col, t_col) == ("blue", "light", "auto")
        finally:
            style_dlg.close()
            style_dlg.deleteLater()

        # Primary button icon auto-contrast adapts to bright dark-mode accent vs dark light-mode accent
        _bg_d, icon_d, _txt_d = hotkeys.resolve_snip_item_colors(
            {"action": "translate"}, is_dark=True, is_primary=True, accent_hex="#29f1ff"
        )
        _bg_l, icon_l, _txt_l = hotkeys.resolve_snip_item_colors(
            {"action": "translate"}, is_dark=False, is_primary=True, accent_hex="#009faa"
        )
        assert icon_d == "#111111"
        assert icon_l == "#f6f6f6"

        # Adaptive preset changes shade between Dark and Light themes
        bg_blue_d, icon_blue_d, _ = hotkeys.resolve_snip_item_colors(
            {"button_color": "blue"}, is_dark=True, is_primary=False, accent_hex="#29f1ff"
        )
        bg_blue_l, icon_blue_l, _ = hotkeys.resolve_snip_item_colors(
            {"button_color": "blue"}, is_dark=False, is_primary=False, accent_hex="#009faa"
        )
        assert bg_blue_d != bg_blue_l
        assert icon_blue_d == "#f6f6f6" and icon_blue_l == "#f6f6f6"

        # Canceling reset modal keeps custom item; accepting restores defaults
        widget._add_item()
        assert len(hotkeys.load_snip_menu_items(settings)) == before_items + 1
        monkeypatch.setattr(snip_menu_settings, "confirm_reset_defaults", Mock(return_value=False))
        widget.btn_reset.click()
        assert len(hotkeys.load_snip_menu_items(settings)) == before_items + 1
        monkeypatch.setattr(snip_menu_settings, "confirm_reset_defaults", Mock(return_value=True))
        widget.btn_reset.click()
        assert len(hotkeys.load_snip_menu_items(settings)) == len(hotkeys.default_snip_menu_items())
    finally:
        from PyQt6.QtCore import QEvent
        from PyQt6.QtWidgets import QApplication

        menu_item_dlg.close()
        menu_item_dlg.deleteLater()
        widget.close()
        widget.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_settings_page_includes_quick_menu_tab(app, monkeypatch, tmp_path):
    from PyQt6.QtCore import QThreadPool

    from screen_translate.ui.controller import AppController
    from screen_translate.ui.ocr_controller import OCRController
    from screen_translate.ui.pages.settings_page import SettingsPage

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda self: None)
    monkeypatch.setattr(OCRController, "refresh", lambda self, _eng: None)
    monkeypatch.setattr(OCRController, "ensure_versions_loaded", lambda self, _eng: None)
    ctrl = AppController(SettingsManager())
    page = SettingsPage(ctrl)
    page.resize(980, 680)
    try:
        labels = [page._nav_list.item(i).text() for i in range(page._nav_list.count())]
        assert "Quick Menu" in labels
        page.open_page("Quick Menu")
        page.show()
        app.processEvents()
        assert page._nav_list.currentItem().text() == "Quick Menu"
        assert isinstance(page._snip_menu_editor, SnipMenuEditorWidget)
        # Ensure Quick Menu is anchored at the top, not pushed to the bottom
        assert page._snip_menu_editor.pos().y() < 80
        assert page.sizeHint().height() < 700

        # Ensure Hotkeys and Translation (default translators tab) don't inherit tall hidden page heights
        page.open_page("Hotkeys")
        app.processEvents()
        assert page.sizeHint().height() < 600

        page.open_page("Translation")
        app.processEvents()
        current_trans = page._pages.currentWidget()
        assert current_trans is not None
        assert page.sizeHint().height() <= current_trans.sizeHint().height() + 48
    finally:
        from PyQt6.QtCore import QEvent
        from PyQt6.QtWidgets import QApplication

        QThreadPool.globalInstance().waitForDone(3000)
        page.close()
        page.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
        ctrl.ocr._closed = True
        ctrl.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_ipc_grab_result_action(app, monkeypatch, tmp_path):
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    settings = SettingsManager()
    ctrl = Mock()
    ctrl.settings = settings
    ctrl._backends = {}
    ctrl.main_window = None
    ctrl.capture_unavailable_reason.return_value = ""
    ctrl.active_ocr_backend_name.return_value = "Tesseract"
    ctrl.active_backend_name.return_value = "translators-google"
    ctrl.ocr.ready_engines.return_value = ["Tesseract"]
    ctrl.grab_latest_result_to_clipboard.return_value = "Translated output"

    res = handle_ipc_request(ctrl, {"action": "grab-result"})
    assert res == {"ok": True, "message": "Copied latest translation result.", "text": "Translated output"}
    ctrl.grab_latest_result_to_clipboard.assert_called_once()

    # Custom hotkey IPC name triggers execute_task_binding via --action or --task
    hotkeys.save_hotkey_bindings(
        settings,
        [
            {
                "action": "snip",
                "description": "Japanese Lens",
                "ipc_name": "ja-lens",
                "shortcut": "",
                "delay_ms": 0,
                "enabled": True,
                "task_settings": {"override_after_capture": True, "after_capture_action": "lens"},
            }
        ],
    )
    custom_res = handle_ipc_request(ctrl, {"action": "ja-lens"})
    assert custom_res["ok"] is True
    assert "ja-lens" in custom_res["message"]

    args_task = parse_cli_args(["--task", "ja-lens"])
    assert args_task.task == "ja-lens"
    task_res = handle_ipc_request(ctrl, {"action": "", "task": "ja-lens"})
    assert task_res["ok"] is True

    status_res = handle_ipc_request(ctrl, {"action": "status"})
    assert status_res["custom_tasks"] == [
        {"ipc_name": "ja-lens", "title": "Japanese Lens", "action": "snip"}
    ]


def test_pynput_key_to_name_and_super_shortcut_recording(app):
    from PyQt6.QtGui import QFocusEvent

    assert pynput_key_to_name(SimpleNamespace(name="cmd")) == ("super", True)
    assert pynput_key_to_name(SimpleNamespace(name="cmd_r")) == ("super", True)
    assert pynput_key_to_name(SimpleNamespace(name="ctrl_l")) == ("ctrl", True)
    assert pynput_key_to_name(SimpleNamespace(vk=84, char="\x14")) == ("t", False)
    assert pynput_key_to_name(SimpleNamespace(char="Q")) == ("q", False)

    btn = ShortcutRecorderButton()
    captured: list[str] = []
    btn.recorded.connect(captured.append)
    try:
        # Simulate pynput listener active when Win key briefly moves focus
        btn._recording = True
        btn._listener = Mock()
        btn.focusOutEvent(QFocusEvent(QFocusEvent.Type.FocusOut))
        assert btn._recording is True
        btn._pynput_captured.emit("super+alt+q")
        assert captured == ["super+alt+q"]
        assert btn._recording is False
        assert hotkeys.format_pynput_hotkey("super+alt+q") == "<cmd>+<alt>+q"
        assert hotkeys.format_pynput_hotkey("win+alt+q") == "<cmd>+<alt>+q"
    finally:
        btn.deleteLater()
        app.processEvents()


def test_about_page_shows_attributions_and_credits(app, monkeypatch, tmp_path):
    from qfluentwidgets import BodyLabel, HyperlinkLabel

    from screen_translate.ui.pages import about_page as about_module
    from screen_translate.ui.pages.about_page import AboutPage, load_dependency_credits

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    credits_list = load_dependency_credits()
    by_name = {c.name.lower(): c for c in credits_list}
    assert "pyqt6" in by_name
    assert by_name["pyqt6"].version
    assert by_name["pyqt6"].url.startswith("http")
    assert "pynput" in by_name

    # Verify frozen/bundled pyproject.toml fallback path works too
    fake_bundle = tmp_path / "bundle"
    fake_bundle.mkdir()
    (fake_bundle / "pyproject.toml").write_text(
        '[project]\ndependencies = ["requests>=2.30.0"]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(about_module, "_SOURCE_PYPROJECT_FILE", tmp_path / "missing_pyproject.toml")
    monkeypatch.setattr(about_module.sys, "_MEIPASS", str(fake_bundle), raising=False)
    bundled = load_dependency_credits()
    assert len(bundled) == 1 and bundled[0].name == "requests"
    assert bundled[0].url.startswith("http")

    monkeypatch.undo()
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    page = AboutPage()
    try:
        texts = " ".join(lbl.text() for lbl in page.findChildren(BodyLabel))
        links = " ".join(lbl.text() for lbl in page.findChildren(HyperlinkLabel))
        assert "Tesseract" in texts
        assert "Icons8" in links
        assert "Speech Translate" in links
        assert page._credits_table.rowCount() >= 10
        assert page._credits_table.horizontalHeader().stretchLastSection() is True
        assert "https://" in links
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()


def test_icon_picker_searches_full_mdi6_catalog_and_opens_web(app, monkeypatch):
    from screen_translate.ui.widgets import icon_picker

    all_names = icon_picker.available_mdi6_icon_names()
    assert len(icon_picker.CURATED_ICONS) >= 90
    assert len(all_names) > 5000

    opened: list[str] = []
    monkeypatch.setattr(
        icon_picker.QDesktopServices,
        "openUrl",
        lambda url: opened.append(url.toString()) or True,
    )

    dlg = icon_picker.IconPickerDialog("mdi6.crop")
    try:
        assert dlg._grid.count() == len(icon_picker.CURATED_ICONS)
        assert f"{len(all_names):,}" in dlg._count_label.text()

        # Search an icon outside CURATED_ICONS (e.g. abacus)
        dlg._search.setText("mdi6.abacus")
        dlg._rebuild_grid()
        assert dlg._grid.count() >= 1
        assert "match" in dlg._count_label.text().lower()

        dlg._btn_web.click()
        assert opened == [icon_picker.MDI_LIBRARY_URL]
    finally:
        from PyQt6.QtCore import QEvent
        from PyQt6.QtWidgets import QApplication

        dlg._search_timer.stop()
        dlg.close()
        dlg.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_mask_window_hotkey_and_ipc_toggle(app, monkeypatch, tmp_path):
    from screen_translate.ui.controller import AppController
    from screen_translate.ui.windows.mask_window import MaskWindow

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    settings = SettingsManager()
    by_action = {b["action"]: b for b in hotkeys.default_hotkey_bindings()}
    assert "mask_toggle" in by_action
    assert by_action["mask_toggle"]["shortcut"] == "shift+alt+m"
    assert by_action["mask_toggle"]["enabled"] is False
    assert hotkeys.HOTKEY_ACTION_CLI["mask_toggle"] == "mask-toggle"

    ctrl = AppController(settings)
    mask = MaskWindow(ctrl)
    ctrl.mask_window = mask
    ctrl.capture_unavailable_reason = lambda: "OCR not ready"  # type: ignore[method-assign]
    try:
        assert not mask.isVisible()
        res = handle_ipc_request(ctrl, {"action": "mask-toggle"})
        assert res["ok"] is True
        app.processEvents()
        assert mask.isVisible()

        assert ctrl.execute_task_binding({"action": "mask_toggle", "shortcut": "shift+alt+m", "enabled": True}) is True
        assert not mask.isVisible()

        hotkeys.dispatch_hotkey_action(ctrl, "mask_toggle")
        assert mask.isVisible()
    finally:
        mask.close()
        mask.deleteLater()
        app.processEvents()


def test_capture_live_monitoring_hotkey_and_ipc_toggle(app, monkeypatch, tmp_path):
    from screen_translate.ui.controller import AppController
    from screen_translate.ui.windows.capture_window import CaptureWindow

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    settings = SettingsManager()
    by_action = {b["action"]: b for b in hotkeys.default_hotkey_bindings()}
    assert "capture_live_toggle" in by_action
    assert by_action["capture_live_toggle"]["shortcut"] == "shift+alt+l"
    assert by_action["capture_live_toggle"]["enabled"] is False
    assert hotkeys.HOTKEY_ACTION_CLI["capture_live_toggle"] == "capture-live-toggle"

    ctrl = AppController(settings)
    cap = CaptureWindow(ctrl)
    ctrl.capture_window = cap
    ctrl.capture_unavailable_reason = lambda *_a, **_kw: ""  # type: ignore[method-assign]
    cap.trigger_capture = Mock()  # type: ignore[method-assign]
    try:
        assert not cap.is_live_monitoring()
        res = handle_ipc_request(ctrl, {"action": "capture-live-toggle"})
        assert res["ok"] is True
        app.processEvents()
        assert cap.isVisible()
        assert cap.is_live_monitoring()

        assert (
            ctrl.execute_task_binding(
                {"action": "capture_live_toggle", "shortcut": "shift+alt+l", "enabled": True}
            )
            is True
        )
        assert not cap.is_live_monitoring()

        # Mode-specific live hotkeys & IPC switch Capture <-> Lens cleanly
        res_lens = handle_ipc_request(ctrl, {"action": "capture-live-lens"})
        assert res_lens["ok"] is True
        app.processEvents()
        assert cap.is_live_monitoring()
        assert cap.live_output_mode() == "lens"

        assert hotkeys.HOTKEY_ACTION_CLI["capture_live_capture"] == "capture-live-capture"
        assert ctrl.execute_task_binding({"action": "capture_live_capture", "enabled": True}) is True
        assert cap.is_live_monitoring()
        assert cap.live_output_mode() == "translate"

        res_mode = handle_ipc_request(ctrl, {"action": "capture-live-mode"})
        assert res_mode["ok"] is True
        app.processEvents()
        assert cap.live_output_mode() == "lens"
    finally:
        cap.set_live_monitoring(False)
        cap._live_timer.stop()
        cap._hover_leave_timer.stop()
        ctrl.capture_window = None
        cap.close()
        cap.deleteLater()
        app.processEvents()


def test_hotkey_notifies_when_ocr_or_language_not_ready_and_respects_toggle(app, monkeypatch, tmp_path):
    from screen_translate.ui.controller import AppController

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    settings = SettingsManager()
    assert settings.get("notify_on_ocr_not_ready") is True

    ctrl = AppController(settings)
    notices: list[tuple[str, str]] = []
    ctrl.ocr_unavailable_notified.connect(lambda title, reason: notices.append((title, reason)))
    ctrl.capture_unavailable_reason = lambda *_a, **_kw: (  # type: ignore[method-assign]
        "PaddleOCR models for 'ru' are not downloaded. Download them in Settings > OCR > PaddleOCR."
    )
    try:
        assert ctrl.execute_task_binding({"action": "snip", "shortcut": "ctrl+alt+s", "enabled": True}) is False
        assert len(notices) == 1
        assert "PaddleOCR models for 'ru' are not downloaded" in notices[0][1]

        # Turning off the setting silences readiness warnings cleanly
        settings.set("notify_on_ocr_not_ready", False)
        ctrl._last_unavail_notice = ("", 0.0)
        assert ctrl.execute_task_binding({"action": "capture", "shortcut": "ctrl+alt+c", "enabled": True}) is False
        assert len(notices) == 1
    finally:
        ctrl.ocr._closed = True
        ctrl.deleteLater()
        app.processEvents()


def test_focus_existing_instance_blocks_second_launch(app):
    controller = Mock()
    controller.main_window = Mock()
    controller._backends = {}

    server_name = f"st-single-instance-{uuid.uuid4().hex[:8]}"
    server = IPCServer(controller, server_name)
    assert server.start()

    class _ProbeThread(QThread):
        def __init__(self, *, silent: bool) -> None:
            super().__init__()
            self.silent = silent
            self.found = False

        def run(self) -> None:
            self.found = focus_existing_instance(server_name, silent=self.silent, timeout_ms=1500)

    def _run_probe(*, silent: bool) -> bool:
        probe = _ProbeThread(silent=silent)
        probe.start()
        while probe.isRunning():
            app.processEvents()
            probe.wait(10)
        return probe.found

    try:
        # Normal launch finds running instance and focuses its main window
        assert _run_probe(silent=False) is True
        controller.main_window.show_and_raise.assert_called_once()

        # Silent (--silent) launch finds running instance without popping the window open
        assert _run_probe(silent=True) is True
        controller.main_window.show_and_raise.assert_called_once()
    finally:
        server.stop()
        server.deleteLater()
        app.processEvents()

    # Once stopped, no live instance responds
    assert focus_existing_instance(server_name, silent=False, timeout_ms=300) is False


def test_resolve_cli_text_supports_piped_stdin_and_explicit_dash(app, monkeypatch, tmp_path):
    import io
    import sys

    # Explicit --text wins over piped stdin
    assert (
        resolve_cli_text(
            "Explicit",
            action="quick-translate",
            stdin=io.StringIO("From pipe\n"),
        )
        == "Explicit"
    )

    # Text / selection / custom actions read piped non-TTY stdin automatically
    for act in ("quick-translate", "send-selection", "send-selection-dict", "translate"):
        assert (
            resolve_cli_text("", action=act, stdin=io.StringIO("こんにちは\r\n"))
            == "こんにちは"
        )
    assert resolve_cli_text("", task="my-custom-dict", stdin=io.StringIO("word\n")) == "word"
    assert resolve_cli_text("", action="my-custom-alias", stdin=io.StringIO("phrase\n")) == "phrase"

    # Interactive TTY or None stdin (windowed builds) must never block or read
    class _TtyStream:
        closed = False

        @staticmethod
        def isatty() -> bool:
            return True

        @staticmethod
        def read() -> str:
            raise AssertionError("TTY stdin must not be read")

    assert resolve_cli_text("", action="quick-translate", stdin=_TtyStream()) == ""
    assert resolve_cli_text("", action="quick-translate", stdin=None) == ""

    # Non-text actions ignore piped stdin unless --text - is passed explicitly
    assert resolve_cli_text("", action="snip", stdin=io.StringIO("ignored")) == ""
    assert resolve_cli_text("-", action="snip", stdin=io.StringIO("forced\n")) == "forced"

    # Custom selection hotkey tasks triggered over IPC also forward piped text + task_context
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    settings = SettingsManager()
    hotkeys.save_hotkey_bindings(
        settings,
        [
            {
                "action": "send_selection_to_dictionary",
                "description": "Pipe to Dict",
                "ipc_name": "pipe-dict",
                "shortcut": "",
                "delay_ms": 0,
                "enabled": True,
                "task_settings": {"override_languages": True, "source_lang": "ja"},
            },
            {
                "action": "quick_translate",
                "description": "Pipe to Quick",
                "ipc_name": "pipe-qt",
                "shortcut": "",
                "delay_ms": 0,
                "enabled": True,
            },
        ],
    )
    ctrl = Mock()
    ctrl.settings = settings
    ctrl._backends = {}
    ctrl.main_window = None
    ctrl.capture_unavailable_reason.return_value = ""
    ctrl.quick_translate_selection.return_value = True
    ctrl.send_selection_to_dictionary.return_value = True

    res_dict = handle_ipc_request(ctrl, {"action": "pipe-dict", "text": "食べる"})
    res_qt = handle_ipc_request(ctrl, {"action": "pipe-qt", "text": "Bonjour"})
    assert res_dict["ok"] is True and res_qt["ok"] is True

    app.processEvents()
    ctrl.send_selection_to_dictionary.assert_called_once()
    dict_kwargs = ctrl.send_selection_to_dictionary.call_args.kwargs
    assert dict_kwargs["text"] == "食べる"
    assert dict_kwargs["task_context"]["override_languages"] is True
    assert dict_kwargs["task_context"]["source_lang"] == "ja"
    ctrl.quick_translate_selection.assert_called_once_with(
        text="Bonjour",
        task_context=None,
    )

    monkeypatch.setattr(sys, "stdin", None)
    assert resolve_cli_text("", action="quick-translate") == ""
    assert resolve_cli_text("-", action="quick-translate") == ""

