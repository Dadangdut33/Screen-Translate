"""Windows startup registration tests with no registry or scheduler writes."""

import json
import sys
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import QThreadPool
from qfluentwidgets import SettingCard

from screen_translate.config import settings as settings_module
from screen_translate.config.settings import SettingsManager
from screen_translate.core import os_integration, windows_admin
from screen_translate.ui.pages.settings import general


def test_elevated_task_uses_current_interactive_user_and_preserves_background_mode(monkeypatch):
    run = Mock(return_value=SimpleNamespace(returncode=0))
    monkeypatch.setattr(windows_admin, "is_running_as_admin", lambda: True)
    monkeypatch.setattr(windows_admin, "resolve_launch_command", lambda *, silent: ("C:/Apps/Screen Translate.exe", ["-s"] if silent else []))
    monkeypatch.setattr(windows_admin.subprocess, "run", run)
    windows_admin.set_elevated_startup_task(True, start_in_background=True)

    command = run.call_args.args[0][-1]
    assert "-AtLogOn -User $sid" in command
    assert "-LogonType Interactive -RunLevel Highest" in command
    assert json.loads(run.call_args.kwargs["input"])["arguments"] == "-s"


def test_windows_replaces_run_entry_when_switching_startup_mode_and_rolls_back_on_error(monkeypatch):
    values = {"ScreenTranslate": "previous-launch"}

    def read(_key, name):
        if name not in values:
            raise FileNotFoundError(name)
        return values[name], 1

    def remove(_key, name):
        if name not in values:
            raise FileNotFoundError(name)
        del values[name]

    registry = SimpleNamespace(
        HKEY_CURRENT_USER=1, KEY_QUERY_VALUE=1, KEY_SET_VALUE=2, REG_SZ=1,
        CreateKeyEx=lambda *_args: nullcontext(), QueryValueEx=read, DeleteValue=remove,
        SetValueEx=lambda _key, name, _reserved, _kind, value: values.update({name: value}),
    )
    task = Mock(side_effect=OSError("Registration failed"))
    monkeypatch.setitem(sys.modules, "winreg", registry)
    monkeypatch.setattr(os_integration.sys, "platform", "win32")
    monkeypatch.setattr(os_integration, "resolve_launch_command", lambda *, silent: ("app.exe", ["-s"] if silent else []))
    monkeypatch.setattr(windows_admin, "is_running_as_admin", lambda: True)
    monkeypatch.setattr(windows_admin, "set_elevated_startup_task", task)

    with pytest.raises(OSError, match="Registration failed"):
        os_integration.set_run_at_startup(True, elevated=True)
    assert values == {"ScreenTranslate": "previous-launch"}

    task.side_effect = None
    os_integration.set_run_at_startup(True, elevated=True, start_in_background=True)
    assert values == {}
    task.assert_called_with(True, start_in_background=True)

    os_integration.set_run_at_startup(True, was_elevated=True, start_in_background=True)
    assert values == {"ScreenTranslate": "app.exe -s"}
    task.assert_called_with(False, start_in_background=True)


def test_elevated_startup_switch_updates_background_mode(app, monkeypatch, tmp_path):
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(general.sys, "platform", "win32")
    monkeypatch.setattr(general, "is_running_as_admin", lambda: True)
    monkeypatch.setattr(general, "is_run_at_startup_enabled", lambda: False)
    monkeypatch.setattr(general, "is_cli_install", lambda: False)
    register = Mock()
    monkeypatch.setattr(general, "set_run_at_startup", register)
    settings = SettingsManager()
    page = general.build_general_page(SimpleNamespace(s=settings, controller=SimpleNamespace(main_window=None)))
    pool = QThreadPool.globalInstance()
    try:
        cards = {card.titleLabel.text(): card for card in page.findChildren(SettingCard)}
        startup = cards["Run at system startup"]
        elevated = cards["Run as administrator at system startup"]
        background = cards["Start in background on system startup"]
        assert not elevated.isEnabled()
        startup.setChecked(True)
        elevated.setChecked(True)
        assert pool.waitForDone(3000)
        app.processEvents()
        assert settings.get("windows_elevated_startup")

        background.setChecked(True)
        assert pool.waitForDone(3000)
        app.processEvents()
        register.assert_called_with(True, start_in_background=True, elevated=True, was_elevated=True)

        startup.setChecked(False)
        assert pool.waitForDone(3000)
        app.processEvents()
        register.assert_called_with(False, start_in_background=True, elevated=False, was_elevated=True)
        assert not settings.get("windows_elevated_startup")
        assert not settings.get("run_at_startup")
    finally:
        page.deleteLater()
        app.processEvents()
