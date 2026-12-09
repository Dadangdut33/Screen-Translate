"""Tests for translation backends."""

from __future__ import annotations

import json
import os
import queue
import threading

import pytest

from screen_translate.core.translation.argos_backend import ArgosTranslateBackend
from screen_translate.core.translation.base import TranslationError
from screen_translate.core.translation.libretranslate_backend import (
    LibreTranslateBackend,
    LibreTranslateConfig,
)
from screen_translate.core.translation.translators_backend import TranslatorsBackend


def test_translators_backend_mock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test translators backend translates using the mocked library."""

    # Mock translators logic
    monkeypatch.setitem(os.environ, "translators_default_region", "EN")
    import translators as ts
    monkeypatch.setattr(ts, "get_languages", lambda translator: {"auto": "auto", "en": "en", "es": "es"})

    def mock_translate_text(
        query_text: str,
        translator: str,
        from_language: str,
        to_language: str,
        proxies: dict[str, str] | None = None,
    ) -> str:
        assert proxies is None
        return f"MOCK[{from_language}->{to_language}]: {query_text}"

    monkeypatch.setattr(ts, "translate_text", mock_translate_text)

    backend = TranslatorsBackend("google")
    assert "google" in backend.name
    assert "en" in backend.available_languages()

    result = backend.translate("hello", "en", "es")
    assert result == "MOCK[en->es]: hello"


def test_argos_backend_uses_isolated_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    """Argos metadata and translations are obtained via the separate worker process."""
    from screen_translate.core.translation import argos_backend

    calls: list[dict[str, object]] = []

    def run_operation(action: str, **kwargs: object) -> dict[str, object]:
        calls.append({"action": action, **kwargs})
        return {"languages": ["en", "es"], "pairs": [["en", "es"]]}

    created: list[MockProcess] = []

    class MockProcess:
        def __init__(self, _command: list[str], *, label: str = "OCR") -> None:
            assert label == "Argos"
            self.process = type("Process", (), {"poll": lambda _self: None})()
            self.lines: queue.Queue[str | None] = queue.Queue()
            self.actions: list[str] = []
            self.stopped = False
            created.append(self)

        def send(self, request: str) -> None:
            payload = json.loads(request)
            self.actions.append(payload["action"])
            if payload["action"] == "warmup":
                self.lines.put('RESULT:{"warmed":true}')
                return
            if payload["source"] == "es":
                self.lines.put('RESULT:{"error":"No direct translation pack"}')
                return
            self.lines.put(f'RESULT:{{"text":"ARGOSMOCK[{payload["source"]}->{payload["target"]}]: {payload["text"]}"}}')

        def receive(self, _cancel: threading.Event, _timeout: float):
            while not self.lines.empty():
                line = self.lines.get_nowait()
                if line is not None:
                    yield line

        def stop(self) -> None:
            self.stopped = True

    monkeypatch.setattr(argos_backend, "run_argos_operation", run_operation)
    monkeypatch.setattr(argos_backend, "_argos_worker_script", lambda _directory: __file__)
    monkeypatch.setattr(argos_backend, "argos_runtime_ready", lambda _directory="": True)
    monkeypatch.setattr(argos_backend, "ManagedProcess", MockProcess)
    backend = ArgosTranslateBackend()
    assert "Argos" in backend.name
    assert backend.available_languages() == ["en", "es"]
    assert backend.available_target_languages("en") == ["es"]
    backend.warmup("en", "es")
    result = backend.translate("hello", "en", "es")
    assert result == "ARGOSMOCK[en->es]: hello"
    assert len(created) == 1
    child = backend._child
    assert child is not None
    assert child.actions == ["warmup", "translate"]
    with pytest.raises(TranslationError, match="No direct translation pack"):
        backend.translate("hello", "es", "en")
    # Worker-returned TranslationError should keep the warm child alive.
    assert backend._child is child and not child.stopped
    assert len(calls) == 1
    assert calls[0]["action"] == "info"
    backend.close()
    assert child.stopped


def test_argos_worker_installed_pairs_without_importing_translate():
    from types import SimpleNamespace

    from screen_translate.core.translation import argos_worker

    packages = [
        SimpleNamespace(from_code="ja", to_code="en", type="translate"),
        SimpleNamespace(from_code="en", to_code="es", type="translate"),
        SimpleNamespace(from_code="en", to_code="fr", type="sbd"),
    ]
    codes, pairs = argos_worker._installed_pairs_from_packages(packages)
    assert codes == ["en", "es", "ja"]
    assert ("ja", "en") in pairs
    assert ("en", "es") in pairs
    assert ("ja", "es") in pairs
    assert ("en", "fr") not in pairs


def test_argos_worker_stages_runtime_and_rejects_invalid_protocol(tmp_path, monkeypatch):
    from screen_translate.core.translation import argos_backend

    runtime = tmp_path / "argos-runtime"
    monkeypatch.setattr(argos_backend, "argos_runtime_directory", lambda _custom="": runtime)
    monkeypatch.setattr(argos_backend, "argos_runtime_python", lambda _custom="": runtime / "python")
    runtime.mkdir()
    (runtime / "python").touch()
    (runtime / "screen-translate-runtime.json").write_text(
        json.dumps(
            {
                "package": argos_backend.ARGOS_RUNTIME_PACKAGES[0],
                "worker_protocol": argos_backend.ARGOS_WORKER_PROTOCOL,
            }
        ),
        encoding="utf-8",
    )

    class Completed:
        returncode = 0
        stdout = 'RESULT:{"languages":["en"]}\n'
        stderr = ""

    monkeypatch.setattr(argos_backend.subprocess, "run", lambda *args, **kwargs: Completed())
    result = argos_backend.run_argos_operation("info", package_dir=str(tmp_path / "packs"))
    assert result == {"languages": ["en"]}
    assert (runtime / "screen_translate_argos_worker.py").is_file()

    (runtime / "screen-translate-runtime.json").write_text(
        json.dumps({"package": argos_backend.ARGOS_RUNTIME_PACKAGES[0]}), encoding="utf-8"
    )
    assert not argos_backend.argos_runtime_ready()


def test_argos_runtime_installs_from_cpu_torch_index(tmp_path, monkeypatch):
    from screen_translate.core.ocr import process, uv_runtime
    from screen_translate.core.translation import argos_backend

    custom_directory = str(tmp_path / "runtime")
    runtime = tmp_path / "runtime" / f"argos-translate-{argos_backend.ARGOS_VERSION}"
    commands: list[list[str]] = []

    monkeypatch.setattr(argos_backend, "argos_runtime_directory", lambda _custom="": runtime)
    monkeypatch.setattr(argos_backend, "argos_runtime_python", lambda _custom="": runtime / "bin" / "python")
    monkeypatch.setattr(uv_runtime, "configure_uv_runtime", lambda **_kwargs: None)
    monkeypatch.setattr(uv_runtime, "find_uv", lambda **_kwargs: "uv")
    monkeypatch.setattr(uv_runtime, "install_uv", lambda *_args, **_kwargs: pytest.fail("uv should be found"))
    monkeypatch.setattr(
        uv_runtime,
        "resolve_compatible_python_version",
        lambda *_args, **_kwargs: ("3.13", "test runtime"),
    )

    def run_command(command, _cancel, _progress, **_kwargs):
        commands.append(command)
        if command[1] == "venv":
            python = runtime / "bin" / "python"
            python.parent.mkdir(parents=True, exist_ok=True)
            python.touch()
        if '"action": "check"' in command[-1]:
            assert not (runtime / "screen-translate-runtime.json").exists()

    monkeypatch.setattr(process, "run_command", run_command)
    monkeypatch.setattr(argos_backend, "fetch_available_argos_versions", lambda _c=None: ["1.11.0"])
    monkeypatch.setattr(argos_backend.sys, "platform", "linux")
    argos_backend.install_argos_runtime(threading.Event(), lambda _message: None, custom_directory)

    pip_commands = [command for command in commands if command[1:3] == ["pip", "install"]]
    assert len(pip_commands) == 2
    torch_command, argos_command = pip_commands
    assert "--index-url" in torch_command
    assert torch_command[torch_command.index("--index-url") + 1] == argos_backend.ARGOS_CPU_TORCH_INDEX
    assert "torch" in torch_command
    assert "--upgrade" not in argos_command
    assert argos_backend.ARGOS_RUNTIME_PACKAGES[0] in argos_command
    assert argos_backend.argos_runtime_ready(custom_directory)
    assert argos_backend.installed_argos_runtime_version(custom_directory) == "1.11.0"


def test_argos_versions_filter_and_pack_uninstall(tmp_path, monkeypatch):
    from screen_translate.core.ocr import catalog
    from screen_translate.core.translation import argos_backend

    monkeypatch.setattr(catalog, "version_cache_path", lambda: tmp_path / "versions_cache.json")

    class FakeResp:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, object]:
            return {
                "info": {"version": "1.12.0"},
                "releases": {
                    "1.7.0": [{"yanked": False}],
                    "1.8.9": [{"yanked": False}],
                    "1.9.6": [{"yanked": False}],
                    "1.10.0": [{"yanked": True}],
                    "1.11.0": [{"yanked": False}],
                    "1.12.0rc1": [{"yanked": False}],
                },
            }

    monkeypatch.setattr(argos_backend.requests, "get", lambda *_a, **_kw: FakeResp())
    versions = argos_backend.fetch_available_argos_versions()
    assert versions == ["1.12.0", "1.11.0", "1.9.6"]

    with pytest.raises(TranslationError, match="not compatible"):
        argos_backend.install_argos_runtime(threading.Event(), lambda _m: None, version="1.8.0")

    called: list[tuple[str, dict[str, object]]] = []
    monkeypatch.setattr(argos_backend, "argos_runtime_ready", lambda _custom="": True)
    monkeypatch.setattr(
        argos_backend,
        "run_argos_operation",
        lambda action, **kwargs: (called.append((action, kwargs)), {"removed": 2})[1],
    )
    removed = argos_backend.uninstall_argos_packages([("en", "ja"), ("ja", "en")])
    assert removed == 2
    assert called[0][0] == "uninstall"
    assert called[0][1]["payload"] == {"all": False, "pairs": [["en", "ja"], ["ja", "en"]]}


def test_argos_runtime_system_mode_missing_uv_raises(tmp_path, monkeypatch):
    from screen_translate.core.ocr import uv_runtime
    from screen_translate.core.translation import argos_backend

    monkeypatch.setattr(argos_backend, "argos_runtime_directory", lambda _custom="": tmp_path / "runtime")
    monkeypatch.setattr(uv_runtime, "configure_uv_runtime", lambda **_kwargs: None)
    monkeypatch.setattr(uv_runtime, "find_uv", lambda **_kwargs: None)
    monkeypatch.setattr(uv_runtime, "install_uv", lambda *_args, **_kwargs: pytest.fail("must not auto-install uv"))

    with pytest.raises(TranslationError, match="System uv was not found"):
        argos_backend.install_argos_runtime(threading.Event(), lambda _m: None, uv_mode="system")


def test_argos_package_dir_follows_uv_runtime_directory(tmp_path, monkeypatch):
    from screen_translate.core.ocr import uv_runtime
    from screen_translate.core.translation import argos_backend

    custom_uv = tmp_path / "custom-uv"
    legacy = tmp_path / "legacy-argos" / "packages"
    monkeypatch.setattr(uv_runtime, "_UV_CUSTOM_DIR", str(custom_uv))
    monkeypatch.setattr(argos_backend, "legacy_argos_package_dir", lambda: legacy)
    assert argos_backend.default_argos_package_dir() == custom_uv / "models" / "argos-translate"
    assert argos_backend.argos_package_dir_from_setting("") == custom_uv / "models" / "argos-translate"
    assert argos_backend.normalize_argos_package_dir_setting(str(legacy)) == ""
    assert argos_backend.argos_package_dir_from_setting(str(legacy)) == custom_uv / "models" / "argos-translate"

    legacy.mkdir(parents=True)
    (legacy / "pack.argosmodel").write_text("x", encoding="utf-8")
    assert argos_backend.normalize_argos_package_dir_setting(str(legacy)) == str(legacy)
    assert argos_backend.argos_package_dir_from_setting(str(legacy)) == legacy

    explicit = tmp_path / "explicit-packs"
    assert argos_backend.argos_package_dir_from_setting(str(explicit)) == explicit


def test_argos_dir_change_noop_when_unchanged(app, monkeypatch, tmp_path):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from screen_translate.core.translation import argos_backend
    from screen_translate.ui.pages.settings.translation_sections import argos as argos_ui

    monkeypatch.setattr(argos_backend, "legacy_argos_package_dir", lambda: tmp_path / "legacy")
    settings = Mock()
    settings.get.return_value = ""
    controller = Mock()
    dialog = SimpleNamespace(s=settings, controller=controller)

    argos_ui.apply_argos_dir_change(dialog, "")  # type: ignore[arg-type]
    settings.set.assert_not_called()
    controller.reload_translation_backends.assert_not_called()


def test_libretranslate_backend_mock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test LibreTranslate backend language loading and translation."""

    class MockResponse:
        def __init__(self, payload: object) -> None:
            self._payload = payload

        def raise_for_status(self) -> None:
            return None

        def json(self) -> object:
            return self._payload

    def mock_get(url: str, timeout: float, proxies: dict[str, str] | None = None) -> MockResponse:
        assert url.endswith("/languages")
        assert proxies == {"http": "http://proxy.local:8080"}
        return MockResponse(
            [
                {"code": "en", "targets": ["id"]},
                {"code": "id", "targets": ["en"]},
            ]
        )

    def mock_post(
        url: str,
        data: dict[str, object],
        timeout: float,
        proxies: dict[str, str] | None = None,
    ) -> MockResponse:
        assert url.endswith("/translate")
        assert data["source"] == "en"
        assert data["target"] == "id"
        assert data["api_key"] == "secret"
        assert proxies == {"http": "http://proxy.local:8080"}
        return MockResponse({"translatedText": "halo"})

    import requests

    monkeypatch.setattr(requests, "get", mock_get)
    monkeypatch.setattr(requests, "post", mock_post)

    backend = LibreTranslateBackend(
        LibreTranslateConfig(
            host="example.test",
            use_https=True,
            api_key="secret",
            proxies={"http": "http://proxy.local:8080"},
        )
    )

    assert backend.available_languages() == ["auto", "en", "id"]
    assert backend.available_target_languages("en") == ["id"]
    assert backend.translate("hello", "en", "id") == "halo"
