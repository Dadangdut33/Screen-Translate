"""Private uv installation, platform launchers, consent and interrupted setup."""

import os
import threading
from pathlib import Path
from unittest.mock import Mock

import pytest
import requests

from screen_translate.core.ocr import uv_runtime
from screen_translate.core.ocr.base import OCRError


@pytest.fixture
def isolated_uv(monkeypatch, tmp_path):
    destination = tmp_path / "app data" / "uv"
    monkeypatch.setattr(uv_runtime, "uv_directory", lambda _custom=None: destination)
    monkeypatch.setattr(uv_runtime.shutil, "which", lambda _name: None)
    monkeypatch.setattr(uv_runtime, "_uv_release_asset_name", lambda: None)
    return destination


@pytest.mark.parametrize("system,suffix", [("win32", "exe"), ("darwin", ""), ("linux", "")])
def test_managed_uv_is_found_without_path(monkeypatch, isolated_uv, system, suffix):
    monkeypatch.setattr(uv_runtime.sys, "platform", system)
    isolated_uv.mkdir(parents=True)
    executable = isolated_uv / ("uv.exe" if suffix else "uv")
    executable.write_bytes(b"test")
    executable.chmod(0o755)
    assert uv_runtime.find_uv() == str(executable)


@pytest.mark.parametrize("system,shell", [("win32", "powershell.exe"), ("darwin", "sh"), ("linux", "sh")])
def test_platform_installer_arguments(monkeypatch, system, shell):
    monkeypatch.setattr(uv_runtime.sys, "platform", system)
    monkeypatch.setattr(uv_runtime.shutil, "which", lambda name: f"shells/{name}")
    command = uv_runtime.installer_command(Path("directory with spaces/install"))
    assert command[0] == f"shells/{shell}"
    assert command[-1] == str(Path("directory with spaces/install"))
    if system == "win32":
        assert "-NoProfile" in command and "-NonInteractive" in command


def download_response(monkeypatch, chunks):
    response = Mock()
    response.__enter__ = Mock(return_value=response)
    response.__exit__ = Mock(return_value=False)
    response.iter_content.return_value = chunks
    get = Mock(return_value=response)
    monkeypatch.setattr(uv_runtime.requests, "get", get)
    return get


def test_installer_stages_checks_and_publishes_only_uv(monkeypatch, isolated_uv):
    download = download_response(monkeypatch, [b"official installer"])
    monkeypatch.setattr(uv_runtime, "installer_command", lambda script: ["shell", str(script)])
    invocations = []
    original_environment = os.environ.copy()

    def run(command, _cancel, _progress, **kwargs):
        invocations.append((command, kwargs))
        if environment := kwargs.get("env"):
            assert environment["UV_NO_MODIFY_PATH"] == "1"
            path = Path(environment["UV_UNMANAGED_INSTALL"])
            assert path.is_relative_to(isolated_uv)
            path.mkdir()
            executable = path / ("uv.exe" if uv_runtime.sys.platform == "win32" else "uv")
            executable.write_bytes(b"working uv")
            executable.chmod(0o755)
        else:
            assert command[-1] == "--version"
            assert Path(command[0]).read_bytes() == b"working uv"

    monkeypatch.setattr(uv_runtime, "run_command", run)
    installed = uv_runtime.install_uv(threading.Event(), Mock())
    assert Path(installed).parent == isolated_uv
    assert uv_runtime.find_uv() == installed
    assert len(invocations) == 2
    assert len(list(isolated_uv.iterdir())) == 1
    assert os.environ == original_environment
    assert download.call_args.args[0].startswith("https://astral.sh/uv/install.")


@pytest.mark.parametrize("failure", ["cancel", "download", "installer", "verification"])
def test_failure_never_publishes_partial_uv(monkeypatch, isolated_uv, failure):
    cancel = threading.Event()
    if failure == "cancel":
        cancel.set()
    download = download_response(monkeypatch, [b"installer"])
    if failure == "download":
        download.side_effect = requests.ConnectionError("private network details")
    monkeypatch.setattr(uv_runtime, "installer_command", lambda script: ["shell", str(script)])
    calls = []

    def run(command, _cancel, _progress, **kwargs):
        calls.append(command)
        if failure == "verification" and kwargs:
            path = Path(kwargs["env"]["UV_UNMANAGED_INSTALL"])
            path.mkdir()
            (path / ("uv.exe" if uv_runtime.sys.platform == "win32" else "uv")).write_bytes(b"bad")
            return
        raise OCRError("installer failed")

    monkeypatch.setattr(uv_runtime, "run_command", run)
    with pytest.raises(OCRError) as error:
        uv_runtime.install_uv(cancel, Mock())
    assert "private network details" not in str(error.value)
    assert uv_runtime.find_uv() is None
    assert list(isolated_uv.iterdir()) == []
    if failure in {"cancel", "download"}:
        assert not calls
