"""Tests for pynput cross-OS hotkeys, ShareX-style custom bindings, and IPC CLI."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import Qt, QThread
from PyQt6.QtGui import QKeyEvent

from screen_translate.config import settings as settings_module
from screen_translate.config.settings import SettingsManager
from screen_translate.ipc import IPCServer, handle_ipc_request, parse_cli_args, send_ipc_command
from screen_translate.ui import hotkeys
from screen_translate.ui.pages.settings.hotkeys import HotkeyBindingsEditor, key_event_to_shortcut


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
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    settings = SettingsManager()
    mgr = Mock()
    mgr.last_error = ""
    mgr.active_count = 2
    ctrl = SimpleNamespace(settings=settings, hotkey_manager=mgr)

    editor = HotkeyBindingsEditor(ctrl)
    try:
        initial = editor.table.rowCount()
        editor.btn_add.click()
        assert editor.table.rowCount() == initial + 1
        assert mgr.reload.called
        editor.btn_reset.click()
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
