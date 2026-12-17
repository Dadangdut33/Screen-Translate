"""Tests for cross-OS, install-method-aware in-app upgrade helpers and AboutPage UI."""

from __future__ import annotations

import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import QEvent
from PyQt6.QtWidgets import QApplication

from screen_translate.ui import update_check
from screen_translate.ui.pages.about_page import AboutPage


def test_detect_install_method_covers_all_modes(monkeypatch):
    monkeypatch.setattr(update_check.sys, "frozen", True, raising=False)
    assert update_check.detect_install_method() == "Frozen executable"

    monkeypatch.setattr(update_check.sys, "frozen", False, raising=False)
    monkeypatch.setattr(
        update_check.sys,
        "executable",
        r"C:\Users\PC\.local\share\uv\tools\screen-translate\Scripts\python.exe",
    )
    assert update_check.detect_install_method() == "uv tool-managed package"

    monkeypatch.setattr(
        update_check.sys,
        "executable",
        "/home/user/.local/pipx/venvs/screen-translate/bin/python",
    )
    assert update_check.detect_install_method() == "pipx-managed package"


def test_select_release_asset_matches_install_method_and_os():
    assets = [
        {
            "name": "screen_translate-3.1.0-py3-none-any.whl",
            "download_url": "https://example.com/st.whl",
        },
        {
            "name": "screen-translate-Windows-X64-Setup.exe",
            "download_url": "https://example.com/win-setup.exe",
        },
        {
            "name": "screen-translate-Windows-X64.zip",
            "download_url": "https://example.com/win.zip",
        },
        {
            "name": "screen-translate-macOS-ARM64.tar.gz",
            "download_url": "https://example.com/mac-arm.tar.gz",
        },
        {
            "name": "screen-translate-Linux-X64.tar.gz",
            "download_url": "https://example.com/linux.tar.gz",
        },
    ]

    assert update_check.select_release_asset(assets, "pipx-managed package") == (
        "screen_translate-3.1.0-py3-none-any.whl",
        "https://example.com/st.whl",
    )
    assert update_check.select_release_asset(assets, "uv tool-managed package") == (
        "screen_translate-3.1.0-py3-none-any.whl",
        "https://example.com/st.whl",
    )
    # Portable Windows build picks .zip even when -Setup.exe appears first in GitHub assets
    win_zip = update_check.select_release_asset(
        assets,
        "Frozen executable",
        platform_name="win32",
        machine="AMD64",
        prefer_installer=False,
    )
    assert win_zip == (
        "screen-translate-Windows-X64.zip",
        "https://example.com/win.zip",
    )
    # Installed Windows build picks -Setup.exe
    win_exe = update_check.select_release_asset(
        assets,
        "Frozen executable",
        platform_name="win32",
        machine="AMD64",
        prefer_installer=True,
    )
    assert win_exe == (
        "screen-translate-Windows-X64-Setup.exe",
        "https://example.com/win-setup.exe",
    )
    assert (
        "installer"
        in update_check.describe_upgrade_action(
            "Frozen executable", "3.1.0", win_exe
        ).lower()
    )
    assert (
        "replace"
        in update_check.describe_upgrade_action(
            "Frozen executable", "3.1.0", win_zip
        ).lower()
    )
    assert update_check.select_release_asset(
        assets, "Frozen executable", platform_name="darwin", machine="arm64"
    ) == ("screen-translate-macOS-ARM64.tar.gz", "https://example.com/mac-arm.tar.gz")
    assert update_check.select_release_asset(
        assets, "Frozen executable", platform_name="linux", machine="x86_64"
    ) == ("screen-translate-Linux-X64.tar.gz", "https://example.com/linux.tar.gz")


def test_windows_frozen_installer_and_zip_detection_and_launch(monkeypatch, tmp_path):
    from contextlib import nullcontext

    app_dir = tmp_path / "app"
    app_dir.mkdir()
    fake_exe = app_dir / "screen-translate.exe"
    fake_exe.write_bytes(b"exe")

    monkeypatch.setattr(update_check.sys, "platform", "win32")
    monkeypatch.setattr(update_check.sys, "frozen", True, raising=False)
    monkeypatch.setattr(update_check.sys, "executable", str(fake_exe))

    # No unins*.exe -> portable build
    assert update_check._is_windows_installer_install() is False

    # With Inno Setup unins000.exe -> installer build
    (app_dir / "unins000.exe").write_bytes(b"unins")
    assert update_check._is_windows_installer_install() is True

    assets = [
        {
            "name": "screen-translate-Windows-X64-Setup.exe",
            "download_url": "https://example.com/setup.exe",
        },
        {
            "name": "screen-translate-Windows-X64.zip",
            "download_url": "https://example.com/app.zip",
        },
    ]

    class _FakeResp:
        def __init__(self) -> None:
            self.headers = {"content-length": "4"}

        def raise_for_status(self) -> None:
            pass

        def iter_content(self, _size: int):
            yield b"MZ\x90\x00"

    monkeypatch.setattr(
        update_check.requests, "get", lambda *a, **kw: nullcontext(_FakeResp())
    )
    spawned: list[tuple[list[str], str, dict[str, object]]] = []

    def fake_popen(cmd, **kw):
        script_file = cmd[-1]
        spawned.append(
            (list(cmd), open(script_file, encoding="utf-8-sig").read(), dict(kw))
        )
        return Mock()

    monkeypatch.setattr(update_check.subprocess, "Popen", fake_popen)

    # 1. Preferred PowerShell updater path
    monkeypatch.setattr(
        update_check.shutil,
        "which",
        lambda name: (
            r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
            if "powershell" in name.lower()
            else None
        ),
    )
    worker = update_check.AppUpgradeWorker(
        "v3.1.0", assets, install_method="Frozen executable"
    )
    outcomes: list[tuple[bool, str, bool]] = []
    worker.signals.finished.connect(lambda ok, msg, ex: outcomes.append((ok, msg, ex)))
    worker.run()

    assert outcomes and outcomes[0][0] is True and outcomes[0][2] is True
    assert len(spawned) == 1
    cmd, ps_text, kw = spawned[0]
    assert "powershell" in cmd[0].lower()
    assert "-WindowStyle" in cmd and "Hidden" in cmd
    assert cmd[-1].endswith("run_installer.ps1")
    assert "Start-Process" in ps_text
    assert "Get-Process -Id" in ps_text
    assert "screen-translate-Windows-X64-Setup.exe" in ps_text
    for flag in update_check.INNO_SILENT_UPGRADE_ARGS:
        assert flag in ps_text
    assert kw.get("stdin") == subprocess.DEVNULL
    assert kw.get("stdout") == subprocess.DEVNULL
    assert kw.get("stderr") == subprocess.DEVNULL
    flags = int(kw.get("creationflags", 0))
    assert not (flags & getattr(subprocess, "DETACHED_PROCESS", 0x8))
    if sys.platform == "win32":
        assert flags & subprocess.CREATE_NO_WINDOW
        assert flags & subprocess.CREATE_NEW_PROCESS_GROUP

    # 2. Fallback cmd.exe batch path when PowerShell is unavailable
    spawned.clear()
    outcomes.clear()
    monkeypatch.setattr(update_check.shutil, "which", lambda _name: None)
    worker2 = update_check.AppUpgradeWorker(
        "v3.1.0", assets, install_method="Frozen executable"
    )
    worker2.signals.finished.connect(lambda ok, msg, ex: outcomes.append((ok, msg, ex)))
    worker2.run()

    assert outcomes and outcomes[0][0] is True and outcomes[0][2] is True
    cmd2, bat_text, kw2 = spawned[0]
    assert cmd2[:2] == ["cmd.exe", "/c"]
    assert cmd2[2].endswith("run_installer.bat")
    assert "screen-translate-Windows-X64-Setup.exe" in bat_text
    for flag in update_check.INNO_SILENT_UPGRADE_ARGS:
        assert flag in bat_text
    assert "ping -n 2" in bat_text
    assert "timeout /t" not in bat_text
    assert not (
        int(kw2.get("creationflags", 0)) & getattr(subprocess, "DETACHED_PROCESS", 0x8)
    )


@pytest.mark.skipif(
    sys.platform != "win32", reason="Windows-only updater execution test"
)
def test_windows_updater_script_runs_after_child_exit_and_cleans_staging(tmp_path):
    """Real Windows execution smoke test: helper waits for PID, runs action, and deletes staging."""
    import time

    staging_root = tmp_path / "st_live_stage"
    staging_root.mkdir()
    marker = tmp_path / "marker.txt"

    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(0.4)"],
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    ps_body, bat_body = update_check._build_windows_updater_scripts(
        pid=child.pid,
        staging_root=staging_root,
        wait_label="smoke-test",
        ps_action=f"    Set-Content -LiteralPath {update_check._ps_quote(str(marker))} -Value 'UPDATED' -Encoding UTF8\n",
        bat_action=f'echo UPDATED > "{marker}"\r\n',
        done_log="Smoke test finished.",
    )
    cmd, _script_path = update_check._launch_windows_updater_script(
        staging_root,
        ps_body=ps_body,
        bat_body=bat_body,
        stem="smoke_updater",
    )
    # Wait directly by re-running/polling marker up to 10s
    deadline = time.monotonic() + 10.0
    while not marker.is_file() and time.monotonic() < deadline:
        time.sleep(0.1)
    assert marker.is_file()
    assert "UPDATED" in marker.read_text(encoding="utf-8")
    # Allow finally cleanup brief moment to finish removing staging_root
    cleanup_deadline = time.monotonic() + 3.0
    while staging_root.exists() and time.monotonic() < cleanup_deadline:
        time.sleep(0.05)
    assert not staging_root.exists()
    assert cmd


def test_app_upgrade_worker_runs_pip_uv_pipx_and_guards_dirty_git(app, monkeypatch):
    ran_cmds: list[list[str]] = []

    def fake_run_streaming(self, cmd, *, cwd=None):
        ran_cmds.append(list(cmd))

    monkeypatch.setattr(
        update_check.AppUpgradeWorker, "_run_streaming", fake_run_streaming
    )
    monkeypatch.setattr(update_check.shutil, "which", lambda name: f"/usr/bin/{name}")

    assets = [
        {
            "name": "screen_translate-3.1.0-py3-none-any.whl",
            "download_url": "https://example.com/st.whl",
        }
    ]

    # 1. pipx
    results: list[tuple[bool, str, bool]] = []
    w_pipx = update_check.AppUpgradeWorker(
        "v3.1.0", assets, install_method="pipx-managed package"
    )
    w_pipx.signals.finished.connect(lambda ok, msg, ex: results.append((ok, msg, ex)))
    w_pipx.run()
    assert results[-1][0] is True and results[-1][2] is False
    assert ran_cmds[-1] == [
        "/usr/bin/pipx",
        "install",
        "--force",
        "https://example.com/st.whl",
    ]

    # 2. Installed Python package (pip)
    w_pip = update_check.AppUpgradeWorker(
        "v3.1.0", assets, install_method="Installed Python package"
    )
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
    w_src = update_check.AppUpgradeWorker(
        "v3.1.0", assets, install_method="Source checkout / editable install"
    )
    w_src.signals.finished.connect(lambda ok, msg, ex: results.append((ok, msg, ex)))
    w_src.run()
    assert results[-1][0] is False
    assert "uncommitted changes" in results[-1][1]


def test_about_page_upgrade_ui_flow(app, monkeypatch):
    seen_kwargs: list[dict[str, object]] = []

    def fake_update_dialog(*_a, **kw):
        seen_kwargs.append(dict(kw))
        return Mock(exec=lambda: False)

    monkeypatch.setattr(
        "screen_translate.ui.pages.about_page.UpdateAvailableDialog", fake_update_dialog
    )
    page = AboutPage()
    try:
        page.show()
        app.processEvents()
        assets = [
            {
                "name": "screen_translate-9.9.9-py3-none-any.whl",
                "download_url": "https://example.com/st.whl",
            }
        ]
        page._on_update_check_finished(
            "v9.9.9",
            "https://example.com/rel",
            "Release 9.9.9 — Highlights",
            assets,
            release_body="## Changelog\n- Added Fluent update notes",
            published_at="2026-12-11T06:00:00Z",
        )
        app.processEvents()
        assert page._update_banner.isVisible()
        assert page._btn_upgrade_now.isVisible()
        assert not page._btn_restart_now.isVisible()
        assert (
            seen_kwargs
            and seen_kwargs[-1]["release_title"] == "Release 9.9.9 — Highlights"
        )
        assert "Added Fluent update notes" in str(seen_kwargs[-1]["release_body"])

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


def test_about_page_updater_follows_window_width_and_stays_aligned(app, monkeypatch):
    from qfluentwidgets import CardWidget

    monkeypatch.setattr(
        "screen_translate.ui.pages.about_page.UpdateAvailableDialog",
        lambda *_a, **_kw: Mock(exec=lambda: False),
    )
    page = AboutPage()
    try:
        page.resize(980, 720)
        page.show()
        app.processEvents()

        # None of the updater widgets are locked to a 760px max width cap
        assert page._update_status.maximumWidth() > 760
        assert page._update_banner.maximumWidth() > 760
        assert page._upgrade_card.maximumWidth() > 760
        assert isinstance(page._update_banner, CardWidget)

        assets = [
            {
                "name": "screen_translate-9.9.9-py3-none-any.whl",
                "download_url": "https://example.com/st.whl",
            }
        ]
        page._on_update_check_finished(
            "v9.9.9",
            "https://example.com/rel",
            "Release 9.9.9",
            assets,
            release_body="- Highlights",
        )
        page._upgrade_card.start("v9.9.9", "screen_translate-9.9.9-py3-none-any.whl")
        page._upgrade_card.show()
        app.processEvents()

        banner_x_before = page._update_banner.x()
        banner_w_before = page._update_banner.width()
        assert banner_w_before > 760

        # Repeated download progress ticks must not shift the banner horizontally or shrink it
        for pct in (10, 35, 70, 99):
            page._upgrade_card.update_download(
                "downloading", pct * 1024, 100 * 1024, 512_000.0
            )
            app.processEvents()
            assert page._update_banner.x() == banner_x_before
            assert page._update_banner.width() == banner_w_before

        # Narrowing the window updates both the banner and progress card widths
        page.resize(540, 720)
        app.processEvents()
        assert page._update_banner.width() < banner_w_before
        assert page._upgrade_card.width() < banner_w_before
    finally:
        page.close()
        page.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_os_integration_desktop_entry_and_startup_linux_and_macos(
    monkeypatch, tmp_path
):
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
    autostart_text = (
        tmp_path / "config" / "autostart" / "screen-translate.desktop"
    ).read_text(encoding="utf-8")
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

    monkeypatch.setattr(
        settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini")
    )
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


def test_desktop_integration_toggle_only_shown_for_cli_installs(
    app, monkeypatch, tmp_path
):
    from types import SimpleNamespace

    from PyQt6.QtWidgets import QWidget

    from screen_translate.config import settings as settings_module
    from screen_translate.config.settings import SettingsManager
    from screen_translate.ui.pages.settings import general as general_settings

    monkeypatch.setattr(
        settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini")
    )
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


def test_about_page_contributors_and_commits_dialog(app, monkeypatch):
    from PyQt6.QtCore import QThreadPool
    from PyQt6.QtTest import QTest

    from screen_translate.ui.pages import about_page

    def fake_get(url: str, **_kwargs):
        resp = Mock()
        resp.raise_for_status = Mock()
        if url.endswith("/contributors"):
            resp.json.return_value = [
                {
                    "login": "Dadangdut33",
                    "contributions": 420,
                    "html_url": "https://github.com/Dadangdut33",
                }
            ]
        else:
            resp.json.return_value = [
                {
                    "sha": "abcdef1234567890",
                    "html_url": "https://github.com/Dadangdut33/Screen-Translate/commit/abcdef1234567890",
                    "commit": {
                        "message": "feat: add dictionary lookup\n\ndetails",
                        "author": {
                            "name": "Dadangdut33",
                            "date": "2026-12-03T10:00:00Z",
                        },
                    },
                    "author": {"login": "Dadangdut33"},
                }
            ]
        return resp

    monkeypatch.setattr("requests.get", fake_get)

    contribs, commits = about_page.fetch_repo_contributors_and_commits()
    assert (
        len(contribs) == 1
        and contribs[0].login == "Dadangdut33"
        and contribs[0].contributions == 420
    )
    assert (
        len(commits) == 1
        and commits[0].sha == "abcdef1"
        and commits[0].message == "feat: add dictionary lookup"
    )

    page = about_page.AboutPage()
    dlg = about_page.RepoActivityDialog(page)
    try:
        assert page._btn_repo_activity is not None
        QThreadPool.globalInstance().waitForDone(3000)
        app.processEvents()
        QTest.qWait(20)
        app.processEvents()

        assert dlg.contrib_table.rowCount() == 1
        assert dlg.contrib_table.item(0, 0).text() == "Dadangdut33"
        assert dlg.commits_table.rowCount() == 1
        assert dlg.commits_table.item(0, 1).text() == "feat: add dictionary lookup"
    finally:
        dlg.close()
        dlg.deleteLater()
        page.deleteLater()
        app.processEvents()


def test_relocate_settings_directory_and_saved_images_follow_default(
    monkeypatch, tmp_path
):
    from screen_translate.config import settings as settings_module
    from screen_translate.ui.screen_capture import captured_dir

    default_dir = tmp_path / "default_cfg"
    pointer_file = default_dir / "settings_location.json"
    monkeypatch.setattr(settings_module, "DEFAULT_SETTINGS_DIR", default_dir)
    monkeypatch.setattr(
        settings_module, "_DEFAULT_SETTINGS_PATH", str(default_dir / "settings.ini")
    )
    monkeypatch.setattr(
        settings_module, "SETTINGS_PATH", str(default_dir / "settings.ini")
    )
    monkeypatch.setattr(settings_module, "SETTINGS_LOCATION_FILE", pointer_file)
    settings_module.set_saved_images_directory_override("")

    sm = settings_module.SettingsManager()
    sm.set("theme", "Light")
    assert settings_module.resolve_settings_directory() == default_dir
    assert captured_dir() == default_dir / "captured"

    # Relocate settings directory -> settings.ini moves & saved images follow automatically
    custom_dir = tmp_path / "custom_cfg"
    sm.relocate_settings_directory(custom_dir)
    assert settings_module.resolve_settings_directory() == custom_dir
    assert (custom_dir / "settings.ini").is_file()
    assert sm.get("theme") == "Light"
    assert captured_dir() == custom_dir / "captured"

    # Explicit saved_images_directory overrides default following
    custom_imgs = tmp_path / "my_images"
    sm.set("saved_images_directory", str(custom_imgs))
    assert captured_dir() == custom_imgs

    # Clearing saved_images_directory reverts to following settings directory
    sm.set("saved_images_directory", "")
    assert captured_dir() == custom_dir / "captured"

    # Resetting settings directory back to default removes pointer
    sm.relocate_settings_directory(None)
    assert not pointer_file.exists()
    assert settings_module.resolve_settings_directory() == default_dir
    assert captured_dir() == default_dir / "captured"


def test_release_notes_include_pipx_and_uvx_latest_commit(tmp_path):
    from scripts import generate_release_notes

    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "screen_translate-3.0.1-py3-none-any.whl").write_bytes(b"wheel")
    out_dir = tmp_path / "out"

    notes_file = generate_release_notes.generate_release_notes(
        "v3.0.1",
        "Dadangdut33/Screen-Translate",
        artifacts,
        out_dir,
    )
    text = notes_file.read_text(encoding="utf-8")
    assert (
        "[![Download Screen Translate](https://a.fsdn.com/con/app/sf-download-button)]"
        "(https://sourceforge.net/projects/screen-translate/files/latest/download)"
        in text
    )
    assert "# What's New\n\n## Packaged Build Startup & App Icon Fix\n" in text
    assert (
        "## Changelog\n\nhttps://github.com/Dadangdut33/Screen-Translate/compare/"
        in text
    )
    assert "### Latest commit (pipx / uvx)" in text
    assert (
        'pipx install --python 3.14 "git+https://github.com/Dadangdut33/Screen-Translate.git"'
        in text
    )
    assert (
        'uvx --python 3.14 --from "git+https://github.com/Dadangdut33/Screen-Translate.git" screen-translate'
        in text
    )
    assert (
        'uv tool install --python 3.14 "git+https://github.com/Dadangdut33/Screen-Translate.git"'
        in text
    )


def test_release_notes_whats_new_fallback_when_version_missing(tmp_path):
    from scripts import generate_release_notes

    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "screen_translate-9.9.9-py3-none-any.whl").write_bytes(b"wheel")
    out_dir = tmp_path / "out"
    fake_changelog = tmp_path / "Changelog.txt"
    fake_changelog.write_text(
        "# Changelog\nLatest V3.7.0\n\n[V3.7.0 Test]\n- Only 3.7.0\n", encoding="utf-8"
    )

    notes_file = generate_release_notes.generate_release_notes(
        "v9.9.9",
        "Dadangdut33/Screen-Translate",
        artifacts,
        out_dir,
        changelog_path=fake_changelog,
    )
    text = notes_file.read_text(encoding="utf-8")
    assert "# What's New\n" in text
    assert "\n...\n" not in text
    assert (
        "## Changelog\n\nhttps://github.com/Dadangdut33/Screen-Translate/compare/"
        in text
    )


def test_commit_based_update_check_and_git_upgrade(app, monkeypatch):
    import json

    monkeypatch.setattr(update_check.sys, "frozen", False, raising=False)
    fake_dist = Mock()
    fake_dist.read_text.return_value = json.dumps(
        {
            "url": "https://github.com/Dadangdut33/Screen-Translate.git",
            "vcs_info": {
                "vcs": "git",
                "commit_id": "1111111222222233333334444444555555566666",
                "requested_revision": "master",
            },
        }
    )
    monkeypatch.setattr(
        update_check.importlib.metadata, "distribution", lambda _name: fake_dist
    )

    git_info = update_check.detect_git_install_info()
    assert git_info is not None
    assert git_info.short_sha == "1111111"

    def fake_urlopen(req, timeout=10):
        resp = Mock()
        resp.read.return_value = json.dumps(
            {
                "sha": "aaaaaaa222222233333334444444555555566666",
                "html_url": "https://github.com/Dadangdut33/Screen-Translate/commit/aaaaaaa",
                "commit": {"message": "feat: add sound feedback\n\nmore"},
            }
        ).encode("utf-8")
        cm = Mock()
        cm.__enter__ = lambda _s: resp
        cm.__exit__ = lambda _s, *a: False
        return cm

    monkeypatch.setattr(update_check.urllib.request, "urlopen", fake_urlopen)

    captured: list[tuple[str, str, str, object]] = []
    worker = update_check.UpdateCheckWorker()
    worker.signals.finished_with_assets.connect(
        lambda v, u, t, a: captured.append((v, u, t, a))
    )
    worker.run()
    assert len(captured) == 1
    ver, _url, title, assets = captured[0]
    assert ver == "commit-aaaaaaa"
    assert title == "feat: add sound feedback"
    assert update_check.is_update_available(ver, "3.0.1", assets=assets) is True
    assert (
        update_check.is_update_available(
            "commit-1111111",
            "3.0.1",
            installed_commit="1111111222222233333334444444555555566666",
        )
        is False
    )

    # Upgrade worker uses git+ URL instead of release wheel when assets are kind=git_commit
    ran_cmds: list[list[str]] = []
    monkeypatch.setattr(
        update_check.AppUpgradeWorker,
        "_run_streaming",
        lambda self, cmd, *, cwd=None: ran_cmds.append(list(cmd)),
    )
    monkeypatch.setattr(update_check.shutil, "which", lambda name: f"/usr/bin/{name}")

    w_uv = update_check.AppUpgradeWorker(
        ver, assets, install_method="uv tool-managed package"
    )
    res_uv: list[bool] = []
    w_uv.signals.finished.connect(lambda ok, _m, _e: res_uv.append(ok))
    w_uv.run()
    assert res_uv == [True]
    assert ran_cmds[-1] == [
        "/usr/bin/uv",
        "tool",
        "install",
        "--force",
        "--reinstall",
        "git+https://github.com/Dadangdut33/Screen-Translate.git@master",
    ]

    w_pipx = update_check.AppUpgradeWorker(
        ver, assets, install_method="pipx-managed package"
    )
    w_pipx.run()
    assert ran_cmds[-1] == [
        "/usr/bin/pipx",
        "install",
        "--force",
        "git+https://github.com/Dadangdut33/Screen-Translate.git@master",
    ]


def test_start_in_background_applies_only_to_system_startup(app, monkeypatch, tmp_path):
    from pathlib import Path

    from qfluentwidgets import SettingCard

    from screen_translate.config import settings as settings_module
    from screen_translate.config.settings import SettingsManager
    from screen_translate.ui.pages.settings import general as general_settings

    monkeypatch.setattr(
        settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini")
    )
    settings = SettingsManager()
    settings.set("run_at_startup", False)
    settings.set("start_in_background", True)

    calls: list[tuple[bool, bool]] = []
    monkeypatch.setattr(general_settings, "is_run_at_startup_enabled", lambda: False)
    monkeypatch.setattr(
        general_settings,
        "set_run_at_startup",
        lambda enabled, *, start_in_background=False: calls.append(
            (enabled, start_in_background)
        ),
    )

    dialog = SimpleNamespace(
        s=settings,
        controller=SimpleNamespace(settings=settings, main_window=None),
    )
    page = general_settings.build_general_page(dialog)
    try:
        cards = {c.titleLabel.text(): c for c in page.findChildren(SettingCard)}
        startup_card = cards["Run at system startup"]
        start_bg_card = cards["Start in background on system startup"]

        # Disabled while 'Run at system startup' is off
        assert start_bg_card.isEnabled() is False

        # Enabling 'Run at system startup' enables 'Start in background on system startup'
        # and passes the saved start_in_background=True to OS startup registration.
        startup_card.switchButton.setChecked(True)
        app.processEvents()
        assert start_bg_card.isEnabled() is True
        assert calls[-1] == (True, True)

        # Manual startup must not check settings["start_in_background"]
        main_src = Path("screen_translate/__main__.py").read_text(encoding="utf-8")
        for line in main_src.splitlines():
            if "silent_start =" in line:
                assert "start_in_background" not in line
                break
        else:
            raise AssertionError(
                "Expected silent_start assignment in screen_translate/__main__.py"
            )
    finally:
        page.deleteLater()
        app.processEvents()


def test_release_metadata_fetch_and_fluent_update_dialog(app, monkeypatch):
    import json

    from qfluentwidgets import Theme, setTheme

    from screen_translate.ui.widgets import (
        UpdateAvailableDialog,
        parse_release_changelog,
    )

    sample_body = (
        "# v3.2.0\n\n"
        "## Changelog\n\n"
        "- **Feature**: Dynamic `OCRModelSpec` catalogs with **auto-fetch**\n"
        "- **Fix**: Resolved [issue #42](https://github.com/Dadangdut33/Screen-Translate/issues/42)\n\n"
        "## Downloads — v3.2.0\n\n"
        "### Windows\n- Ignored installer table entry\n"
    )
    sections = parse_release_changelog(sample_body)
    assert len(sections) == 1
    assert sections[0][0] == "Changelog"
    assert len(sections[0][1]) == 2
    assert "Ignored installer table entry" not in sections[0][1]

    # Worker fetches ReleaseMetadata (title, body, published_at, assets) from GitHub release API
    monkeypatch.setattr(update_check.sys, "frozen", False, raising=False)
    monkeypatch.setattr(update_check, "detect_git_install_info", lambda: None)

    def fake_urlopen(_req, timeout=10):
        resp = Mock()
        resp.read.return_value = json.dumps(
            {
                "tag_name": "v9.9.9",
                "html_url": "https://github.com/Dadangdut33/Screen-Translate/releases/tag/v9.9.9",
                "name": "Screen Translate v9.9.9 — Color Terminal",
                "body": sample_body,
                "published_at": "2026-12-11T06:00:00Z",
                "assets": [
                    {
                        "name": "screen-translate-Windows-X64-Setup.exe",
                        "browser_download_url": "https://example.com/setup.exe",
                    }
                ],
            }
        ).encode("utf-8")
        cm = Mock()
        cm.__enter__ = lambda _s: resp
        cm.__exit__ = lambda _s, *a: False
        return cm

    monkeypatch.setattr(update_check.urllib.request, "urlopen", fake_urlopen)
    metas: list[update_check.ReleaseMetadata] = []
    worker = update_check.UpdateCheckWorker()
    worker.signals.finished_with_metadata.connect(metas.append)
    worker.run()
    assert len(metas) == 1
    meta = metas[0]
    assert meta.version == "v9.9.9"
    assert meta.title == "Screen Translate v9.9.9 — Color Terminal"
    assert meta.published_at == "2026-12-11T06:00:00Z"
    assert "## Changelog" in meta.body
    assert len(meta.assets) == 1

    for theme in (Theme.DARK, Theme.LIGHT):
        setTheme(theme)
        dlg = UpdateAvailableDialog(
            current_version="3.2.0",
            latest_version=meta.version,
            release_title=meta.title,
            release_body=meta.body,
            release_url=meta.url,
            published_at=meta.published_at,
            install_method="Frozen executable",
            upgrade_action="Download installer and launch automatically.",
        )
        try:
            assert len(dlg.section_cards) == 1
            assert dlg.btn_github is not None
            assert dlg.btn_upgrade.text() == "Upgrade Now"
        finally:
            dlg.close()
            dlg.deleteLater()
            app.processEvents()
    setTheme(Theme.DARK)


def test_upgrade_progress_card_states_and_theme_switching(app):
    from qfluentwidgets import Theme, setTheme

    from screen_translate.ui.widgets import UpgradeProgressCard

    card = UpgradeProgressCard()
    try:
        card.show()
        card.start("v9.9.9", "screen-translate-Windows-X64-Setup.exe")
        assert card._badge_label.text() == "Starting"
        assert not card.determinate_bar.isVisible()
        assert not card.console.output.isVisible()

        # Determinate download progress (50 / 100 MB at 10 MB/s)
        card.update_download(
            "downloading", 50 * 1024 * 1024, 100 * 1024 * 1024, 10 * 1024 * 1024.0
        )
        app.processEvents()
        assert card._badge_label.text() == "50%"
        assert card.determinate_bar.value() == 50
        assert "10.0 MB/s" in card._metrics_label.text()
        assert "50.0 / 100.0 MB" in card._metrics_label.text()

        # Extracting switches to indeterminate stage badge
        card.update_download("extracting", 0, 0, 0.0)
        assert card._badge_label.text() == "Extracting"
        assert not card.determinate_bar.isVisible()

        # Light theme re-render
        setTheme(Theme.LIGHT)
        card._apply_theme()
        assert (
            "#0969da" in card._badge_label.styleSheet()
            or card._badge_label.styleSheet()
        )

        # Failure marks error state and expands details console
        card.finish(False, "Checksum mismatch")
        assert card._badge_label.text() == "Failed"
        assert card.console.output.isVisible()
    finally:
        setTheme(Theme.DARK)
        card.close()
        card.deleteLater()
        app.processEvents()


def test_dev_bypass_update_version_check_disabled_for_prod(monkeypatch) -> None:
    """CI production guard: all DEV_* bool flags in dev_flags must stay False in repo."""
    from screen_translate import dev_flags

    flags = dev_flags.all_dev_bool_flags()
    assert "DEV_BYPASS_UPDATE_VERSION_CHECK" in flags
    enabled_flags = [name for name, val in flags.items() if val is not False]
    assert (
        not enabled_flags
    ), f"Dev-only flags must be False in repo/prod: {enabled_flags}"

    monkeypatch.delenv(dev_flags.DEV_BYPASS_UPDATE_ENV_VAR, raising=False)
    assert dev_flags.is_update_version_check_bypassed() is False
    assert update_check.is_update_available("v3.2.0", "3.2.0") is False

    # Flag constant forces True for same version when enabled locally
    monkeypatch.setattr(dev_flags, "DEV_BYPASS_UPDATE_VERSION_CHECK", True)
    assert dev_flags.is_update_version_check_bypassed() is True
    assert update_check.is_update_available("v3.2.0", "3.2.0") is True
    assert update_check.is_update_available("", "3.2.0") is False

    # Env var also forces True without modifying source files
    monkeypatch.setattr(dev_flags, "DEV_BYPASS_UPDATE_VERSION_CHECK", False)
    monkeypatch.setenv(dev_flags.DEV_BYPASS_UPDATE_ENV_VAR, "1")
    assert dev_flags.is_update_version_check_bypassed() is True
    assert update_check.is_update_available("v3.2.0", "3.2.0") is True
    assert (
        update_check.is_update_available(
            "commit-abc1234", "3.2.0", installed_commit="abc1234"
        )
        is True
    )
    assert update_check.is_update_available("   ", "3.2.0") is False


def test_deferred_installer_waits_for_upgrade_now_click(app, monkeypatch, tmp_path):
    from contextlib import nullcontext

    fake_exe = tmp_path / "app" / "screen-translate.exe"
    fake_exe.parent.mkdir(parents=True)
    fake_exe.write_bytes(b"exe")
    (fake_exe.parent / "unins000.exe").write_bytes(b"unins")

    monkeypatch.setattr(update_check.sys, "platform", "win32")
    monkeypatch.setattr(update_check.sys, "frozen", True, raising=False)
    monkeypatch.setattr(update_check.sys, "executable", str(fake_exe))

    assets = [
        {
            "name": "screen-translate-Windows-X64-Setup.exe",
            "download_url": "https://example.com/setup.exe",
        },
    ]

    class _FakeResp:
        def __init__(self) -> None:
            self.headers = {"content-length": "4"}

        def raise_for_status(self) -> None:
            pass

        def iter_content(self, _size: int):
            yield b"MZ\x90\x00"

    monkeypatch.setattr(
        update_check.requests, "get", lambda *a, **kw: nullcontext(_FakeResp())
    )
    launched: list[dict[str, object]] = []
    monkeypatch.setattr(
        "screen_translate.ui.pages.about_page.launch_staged_upgrade",
        lambda st: launched.append(dict(st)),
    )

    worker = update_check.AppUpgradeWorker(
        "v3.4.1",
        assets,
        install_method="Frozen executable",
        defer_launch=True,
    )
    outcomes: list[tuple[bool, str, bool]] = []
    worker.signals.finished.connect(lambda ok, msg, ex: outcomes.append((ok, msg, ex)))
    worker.run()

    assert outcomes and outcomes[0][0] is True and outcomes[0][2] is True
    assert worker.staged_upgrade is not None
    assert worker.staged_upgrade["kind"] == "installer"
    assert not launched  # Must not launch before user clicks Upgrade Now

    page = AboutPage()
    quit_calls: list[str] = []
    monkeypatch.setattr(page, "_quit_application", lambda: quit_calls.append("quit"))
    try:
        page.show()
        page._active_upgrade_worker = worker
        page._on_upgrade_finished(outcomes[0][0], outcomes[0][1], outcomes[0][2])
        app.processEvents()
        assert page._pending_staged_upgrade is not None
        assert page._btn_upgrade_now.isVisible()
        assert page._btn_upgrade_now.isEnabled()
        assert not launched
        assert not quit_calls

        page._btn_upgrade_now.click()
        assert len(launched) == 1
        assert launched[0]["kind"] == "installer"
        app.processEvents()
    finally:
        page.close()
        page.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
