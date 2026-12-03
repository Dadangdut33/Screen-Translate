"""Tests for cross-OS, install-method-aware in-app upgrade helpers and AboutPage UI."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

from PyQt6.QtCore import QEvent
from PyQt6.QtWidgets import QApplication

from screen_translate.ui import update_check
from screen_translate.ui.pages.about_page import AboutPage


def test_detect_install_method_covers_all_modes(monkeypatch):
    monkeypatch.setattr(update_check.sys, "frozen", True, raising=False)
    assert update_check.detect_install_method() == "Frozen executable"

    monkeypatch.setattr(update_check.sys, "frozen", False, raising=False)
    monkeypatch.setattr(update_check.sys, "executable", r"C:\Users\PC\.local\share\uv\tools\screen-translate\Scripts\python.exe")
    assert update_check.detect_install_method() == "uv tool-managed package"

    monkeypatch.setattr(update_check.sys, "executable", "/home/user/.local/pipx/venvs/screen-translate/bin/python")
    assert update_check.detect_install_method() == "pipx-managed package"


def test_select_release_asset_matches_install_method_and_os():
    assets = [
        {"name": "screen_translate-3.1.0-py3-none-any.whl", "download_url": "https://example.com/st.whl"},
        {"name": "screen-translate-Windows-X64.zip", "download_url": "https://example.com/win.zip"},
        {"name": "screen-translate-macOS-ARM64.tar.gz", "download_url": "https://example.com/mac-arm.tar.gz"},
        {"name": "screen-translate-Linux-X64.tar.gz", "download_url": "https://example.com/linux.tar.gz"},
    ]

    assert update_check.select_release_asset(assets, "pipx-managed package") == (
        "screen_translate-3.1.0-py3-none-any.whl",
        "https://example.com/st.whl",
    )
    assert update_check.select_release_asset(assets, "uv tool-managed package") == (
        "screen_translate-3.1.0-py3-none-any.whl",
        "https://example.com/st.whl",
    )
    assert update_check.select_release_asset(
        assets, "Frozen executable", platform_name="win32", machine="AMD64"
    ) == ("screen-translate-Windows-X64.zip", "https://example.com/win.zip")
    assert update_check.select_release_asset(
        assets, "Frozen executable", platform_name="darwin", machine="arm64"
    ) == ("screen-translate-macOS-ARM64.tar.gz", "https://example.com/mac-arm.tar.gz")
    assert update_check.select_release_asset(
        assets, "Frozen executable", platform_name="linux", machine="x86_64"
    ) == ("screen-translate-Linux-X64.tar.gz", "https://example.com/linux.tar.gz")


def test_app_upgrade_worker_runs_pip_uv_pipx_and_guards_dirty_git(app, monkeypatch):
    ran_cmds: list[list[str]] = []

    def fake_run_streaming(self, cmd, *, cwd=None):
        ran_cmds.append(list(cmd))

    monkeypatch.setattr(update_check.AppUpgradeWorker, "_run_streaming", fake_run_streaming)
    monkeypatch.setattr(update_check.shutil, "which", lambda name: f"/usr/bin/{name}")

    assets = [{"name": "screen_translate-3.1.0-py3-none-any.whl", "download_url": "https://example.com/st.whl"}]

    # 1. pipx
    results: list[tuple[bool, str, bool]] = []
    w_pipx = update_check.AppUpgradeWorker("v3.1.0", assets, install_method="pipx-managed package")
    w_pipx.signals.finished.connect(lambda ok, msg, ex: results.append((ok, msg, ex)))
    w_pipx.run()
    assert results[-1][0] is True and results[-1][2] is False
    assert ran_cmds[-1] == ["/usr/bin/pipx", "install", "--force", "https://example.com/st.whl"]

    # 2. Installed Python package (pip)
    w_pip = update_check.AppUpgradeWorker("v3.1.0", assets, install_method="Installed Python package")
    w_pip.signals.finished.connect(lambda ok, msg, ex: results.append((ok, msg, ex)))
    w_pip.run()
    assert results[-1][0] is True
    assert ran_cmds[-1][-3:] == ["install", "--upgrade", "https://example.com/st.whl"]

    # 3. Source checkout with dirty working tree refuses safely
    monkeypatch.setattr(
        update_check.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(stdout=" M pyproject.toml\n", returncode=0),
    )
    w_src = update_check.AppUpgradeWorker("v3.1.0", assets, install_method="Source checkout / editable install")
    w_src.signals.finished.connect(lambda ok, msg, ex: results.append((ok, msg, ex)))
    w_src.run()
    assert results[-1][0] is False
    assert "uncommitted changes" in results[-1][1]


def test_about_page_upgrade_ui_flow(app, monkeypatch):
    monkeypatch.setattr("screen_translate.ui.pages.about_page.Dialog", lambda *a, **kw: Mock(exec=lambda: False, yesButton=Mock(), cancelButton=Mock()))
    page = AboutPage()
    try:
        page.show()
        app.processEvents()
        assets = [{"name": "screen_translate-9.9.9-py3-none-any.whl", "download_url": "https://example.com/st.whl"}]
        page._on_update_check_finished("v9.9.9", "https://example.com/rel", "v9.9.9", assets)
        app.processEvents()
        assert page._update_banner.isVisible()
        assert page._btn_upgrade_now.isVisible()
        assert not page._btn_restart_now.isVisible()

        # Simulate upgrade completion -> shows Restart Now
        page._on_upgrade_finished(True, "Upgraded to v9.9.9.", False)
        app.processEvents()
        assert not page._btn_upgrade_now.isVisible()
        assert page._btn_restart_now.isVisible()
    finally:
        page.close()
        page.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_os_integration_desktop_entry_and_startup_linux_and_macos(monkeypatch, tmp_path):
    from pathlib import Path

    from screen_translate.core import os_integration

    # Linux desktop entry + XDG autostart (with -s when start_in_background=True)
    monkeypatch.setattr(os_integration.sys, "platform", "linux")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "share"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(os_integration.shutil, "which", lambda _name: None)

    assert not os_integration.is_desktop_entry_installed()
    entry = os_integration.install_desktop_entry()
    assert entry.is_file()
    assert "[Desktop Entry]" in entry.read_text(encoding="utf-8")
    assert os_integration.is_desktop_entry_installed()
    os_integration.remove_desktop_entry()
    assert not os_integration.is_desktop_entry_installed()

    assert not os_integration.is_run_at_startup_enabled()
    os_integration.set_run_at_startup(True, start_in_background=True)
    assert os_integration.is_run_at_startup_enabled()
    autostart_text = (tmp_path / "config" / "autostart" / "screen-translate.desktop").read_text(encoding="utf-8")
    assert " -s" in autostart_text
    os_integration.set_run_at_startup(False)
    assert not os_integration.is_run_at_startup_enabled()

    # macOS launcher bundle + LaunchAgent plist
    monkeypatch.setattr(os_integration.sys, "platform", "darwin")
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path / "mac_home"))
    mac_app = os_integration.install_desktop_entry()
    assert (mac_app / "Contents" / "Info.plist").is_file()
    assert (mac_app / "Contents" / "MacOS" / "screen-translate").is_file()
    os_integration.remove_desktop_entry()
    assert not mac_app.exists()

    os_integration.set_run_at_startup(True, start_in_background=True)
    assert os_integration.is_run_at_startup_enabled()
    os_integration.set_run_at_startup(False)
    assert not os_integration.is_run_at_startup_enabled()


def test_hide_to_tray_respects_notify_on_minimize_setting(app, monkeypatch, tmp_path):
    from screen_translate.config import settings as settings_module
    from screen_translate.config.settings import SettingsManager
    from screen_translate.ui.controller import AppController
    from screen_translate.ui.ocr_controller import OCRController
    from screen_translate.ui.pages.main_window import MainWindow

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda self: None)
    for method in ("_build_tray", "_connect_signals", "_restore_state"):
        monkeypatch.setattr(MainWindow, method, lambda self: None)

    ctrl = AppController(SettingsManager())
    win = MainWindow(ctrl)
    win._tray = Mock()
    try:
        ctrl.settings.set("notify_on_minimize_to_tray", False)
        win._hide_to_tray()
        win._tray.showMessage.assert_not_called()

        ctrl.settings.set("notify_on_minimize_to_tray", True)
        win._hide_to_tray()
        win._tray.showMessage.assert_called_once()
    finally:
        win._is_quitting = True
        win.close()
        win.deleteLater()
        ctrl.ocr._closed = True
        ctrl.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_desktop_integration_toggle_only_shown_for_cli_installs(app, monkeypatch, tmp_path):
    from types import SimpleNamespace

    from PyQt6.QtWidgets import QWidget

    from screen_translate.config import settings as settings_module
    from screen_translate.config.settings import SettingsManager
    from screen_translate.ui.pages.settings import general as general_settings

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    settings = SettingsManager()
    dialog = SimpleNamespace(
        s=settings,
        controller=SimpleNamespace(settings=settings, main_window=None),
    )

    # CLI install (pipx / uv tool / pip / source) -> shows desktop integration toggle
    monkeypatch.setattr(general_settings, "is_cli_install", lambda: True)
    cli_page = general_settings.build_general_page(dialog)
    try:
        assert cli_page.findChild(QWidget, "card_desktop_integration") is not None
    finally:
        cli_page.deleteLater()

    # Frozen / native installer build -> hides desktop integration toggle
    monkeypatch.setattr(general_settings, "is_cli_install", lambda: False)
    frozen_page = general_settings.build_general_page(dialog)
    try:
        assert frozen_page.findChild(QWidget, "card_desktop_integration") is None
    finally:
        frozen_page.deleteLater()
        app.processEvents()
