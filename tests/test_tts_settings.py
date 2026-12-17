"""Tests for isolated uv Neural TTS runtimes, Reader Settings sidebar, dedicated TTS page, and onboarding step."""

from __future__ import annotations

import json
import os
import zipfile
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtTest import QSignalSpy
from PyQt6.QtWidgets import QApplication
from qfluentwidgets import Theme, qconfig, setTheme

from screen_translate.config.settings import DEFAULTS
from screen_translate.core.tts import (
    KOKORO_ENGINE,
    KOKORO_VOICES_FILENAME,
    installed_tts_runtime_version,
    kokoro_model_ready,
    list_installed_kokoro_models,
    list_installed_kokoro_voices,
    list_installed_piper_voices,
    tts_runtime_directory,
    tts_runtime_ready,
    tts_venv_python,
)
from screen_translate.ui.pages.settings.tts import NeuralTTSSettings, TTSSettingsPage
from screen_translate.ui.tts_controller import TTSController
from screen_translate.ui.windows.reader_tools import service_name


class _MemSettings:
    def __init__(self, initial: dict[str, Any] | None = None) -> None:
        self._data: dict[str, Any] = dict(DEFAULTS)
        if initial:
            self._data.update(initial)

    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, default)

    def set(self, key: str, value: Any) -> None:
        self._data[key] = value


def test_kokoro_and_piper_filesystem_truth(tmp_path: Path) -> None:
    # 1. Runtime marker + venv python detection in custom directory
    rt_root = tmp_path / "custom_runtimes"
    kokoro_rdir = tts_runtime_directory(KOKORO_ENGINE, str(rt_root), device="cpu")
    assert not tts_runtime_ready(KOKORO_ENGINE, str(rt_root), device="cpu")
    py = tts_venv_python(kokoro_rdir)
    py.parent.mkdir(parents=True, exist_ok=True)
    py.write_text("", encoding="utf-8")
    (kokoro_rdir / "pyvenv.cfg").touch()
    (kokoro_rdir / "screen-translate-tts-runtime.json").write_text(
        json.dumps({"engine": "kokoro", "version": "0.4.9", "device": "cpu", "providers": ["CPUExecutionProvider"]}),
        encoding="utf-8",
    )
    assert tts_runtime_ready(KOKORO_ENGINE, str(rt_root), device="cpu")
    assert installed_tts_runtime_version(KOKORO_ENGINE, str(rt_root), device="cpu") == "0.4.9"

    # 2. Kokoro model + voices-v1.0.bin (NPZ/ZIP) real voice discovery
    k_mdir = tmp_path / "kokoro_models"
    k_mdir.mkdir()
    (k_mdir / "kokoro-v1.0.int8.onnx").write_bytes(b"\x00" * 2048)
    with zipfile.ZipFile(k_mdir / KOKORO_VOICES_FILENAME, "w") as zf:
        zf.writestr("af_heart.npy", b"\x00" * 1024)
        zf.writestr("jm_kumo.npy", b"\x00" * 1024)
    assert list_installed_kokoro_models(str(k_mdir)) == ["kokoro-v1.0.int8.onnx"]
    assert list_installed_kokoro_voices(str(k_mdir)) == ["af_heart", "jm_kumo"]
    assert kokoro_model_ready("kokoro-v1.0.int8.onnx", str(k_mdir))

    # 3. Piper .onnx + .onnx.json discovery
    p_mdir = tmp_path / "piper_models"
    p_mdir.mkdir()
    (p_mdir / "en_US-lessac-medium.onnx").write_bytes(b"\x00" * 4096)
    (p_mdir / "en_US-lessac-medium.onnx.json").write_text(
        json.dumps({"language": {"code": "en_US"}, "num_speakers": 1, "audio": {"sample_rate": 22050}}),
        encoding="utf-8",
    )
    installed = list_installed_piper_voices(str(p_mdir))
    assert len(installed) == 1
    assert installed[0].key == "en_US-lessac-medium"
    assert installed[0].language == "en_US"
    assert installed[0].sample_rate == 22050


@pytest.mark.parametrize("theme", [Theme.LIGHT, Theme.DARK])
def test_tts_settings_page_tabs_and_controls(app, tmp_path, monkeypatch, theme) -> None:
    # Avoid live network calls during unit test
    monkeypatch.setattr(
        "screen_translate.ui.tts_controller.fetch_available_tts_versions", lambda _e, **_kw: (["0.4.9"], "0.4.9")
    )
    monkeypatch.setattr("screen_translate.ui.tts_controller.fetch_piper_voice_catalog", lambda **_kw: [])

    settings = _MemSettings(
        {
            "reader_library_dir": str(tmp_path / "reader"),
            "reader_speech_kokoro_runtime_directory": str(tmp_path / "rt_k"),
            "reader_speech_kokoro_model_directory": str(tmp_path / "md_k"),
            "reader_speech_piper_runtime_directory": str(tmp_path / "rt_p"),
            "reader_speech_piper_model_directory": str(tmp_path / "md_p"),
        }
    )
    ctrl = TTSController(settings)
    previous_theme = qconfig.theme
    setTheme(theme, save=False, lazy=False)
    page = TTSSettingsPage(settings, ctrl)
    page.resize(790, 2050)
    page.show()
    try:
        assert service_name("kokoro") == "Kokoro-ONNX (Neural)"
        assert service_name("piper") == "Piper-TTS (Neural)"

        system = page._tabs_built["system"]
        system.pitch_combo.setCurrentIndex(0)
        system.speed_combo.setCurrentIndex(0)
        assert settings.get("reader_speech_pitch") == settings.get("reader_speech_speed") == 0
        page.active_engine_combo.setCurrentIndex(page.active_engine_combo.findData("kokoro"))
        assert settings.get("reader_speech_service") == "kokoro"
        app.processEvents()
        kokoro_tab = page._tabs_built["kokoro"]
        assert isinstance(kokoro_tab, NeuralTTSSettings)
        assert kokoro_tab.runtime_dir.text() == str(tmp_path / "rt_k")
        assert kokoro_tab.version_combo.count() >= 1
        assert kokoro_tab.console is not None
        assert not kokoro_tab.grab().isNull()
        kokoro_tab.version_combo.setCurrentIndex(kokoro_tab.version_combo.findData("0.4.9"))
        assert settings.get("reader_speech_kokoro_runtime_version") == "0.4.9"
        combo = kokoro_tab.kokoro_voice_combo
        combo.setCurrentIndex(combo.findData("jf_alpha"))
        assert page.preview.preset.currentData() == "ja-JP"
        page.preview.text.setText("A custom sentence.")
        combo.setCurrentIndex(combo.findData("zf_xiaobei"))
        assert page.preview.text.text() == "A custom sentence."
        kokoro_tab.kokoro_speed_spin.setValue(1.25)
        assert settings.get("reader_speech_kokoro_speed") == 1.25
        from screen_translate.core.ocr.download_progress import DownloadProgress

        ctrl.download_progress.emit(KOKORO_ENGINE, DownloadProgress("weights", 1, 4))
        assert kokoro_tab.download_card._badge_label.text() == "25%"

        page.select_tab("piper")
        app.processEvents()
        piper_tab = page._tabs_built["piper"]
        assert isinstance(piper_tab, NeuralTTSSettings)
        assert piper_tab.piper_table.rowCount() > 0
        assert not piper_tab.grab().isNull()
        item = piper_tab.piper_table.item(0, 0)
        item.setCheckState(Qt.CheckState.Checked)
        assert item.data(Qt.ItemDataRole.UserRole) in piper_tab._piper_checked
        from unittest.mock import Mock

        from screen_translate.core.tts import PIPER_ENGINE

        box = Mock()
        monkeypatch.setattr("screen_translate.ui.pages.settings.tts.MessageBox", box)
        download = Mock()
        monkeypatch.setattr(ctrl, "download_piper_voices", download)
        piper_tab.piper_select_btn.click()
        assert piper_tab._piper_checked == {s.key for s in piper_tab._piper_catalog}
        box.return_value.exec.return_value = False
        piper_tab.piper_dl_btn.click()
        download.assert_not_called()
        box.return_value.exec.return_value = True
        first = piper_tab._piper_catalog[0]
        piper_tab.piper_search.setText(first.key)
        piper_tab.piper_dl_btn.click()
        download.assert_called_once_with([first])
        assert first.key in box.call_args.args[1] and "MB" in box.call_args.args[1]
        ctrl.status(PIPER_ENGINE).piper_voices = [Mock(key=first.key, language="en", sample_rate=22050)]
        remove = Mock()
        monkeypatch.setattr(ctrl, "delete_piper_voices", remove)
        piper_tab._render_piper_table()
        assert not piper_tab.piper_dl_btn.isEnabled()
        piper_tab.piper_delete_btn.click()
        remove.assert_called_once_with([first.key])
        piper_tab.piper_select_btn.click()
        assert first.key not in piper_tab._piper_checked
        piper_tab.piper_noise_spin.setValue(0)
        assert settings.get("reader_speech_piper_noise_scale") == 0
        assert piper_tab.runtime_dir.text() == str(tmp_path / "rt_p")
    finally:
        ctrl.shutdown()
        page.close()
        page.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        setTheme(previous_theme, save=False, lazy=False)
        app.processEvents()


def test_tts_setup_cancel(app, monkeypatch, tmp_path):
    def install(_engine, *, cancel, **kwargs):
        assert cancel.wait(3)
        raise RuntimeError("Installation cancelled.")

    monkeypatch.setattr("screen_translate.ui.tts_controller.install_tts_runtime", install)
    monkeypatch.setattr("screen_translate.core.tts.runtime.default_tts_directory", lambda: tmp_path)
    ctrl = TTSController(_MemSettings())
    finished = QSignalSpy(ctrl.operation_finished)
    try:
        assert ctrl.install_runtime(KOKORO_ENGINE)
        assert not ctrl.install_runtime(KOKORO_ENGINE)
        ctrl.cancel()
        assert finished.wait(5000)
        assert "cancelled" in finished[0][2]
        assert not ctrl.busy
    finally:
        ctrl.shutdown()


def test_tts_runtime_refuses_unrelated_environments(tmp_path):
    from screen_translate.core.tts import TTSError, uninstall_tts_runtime

    runtime = tts_runtime_directory(KOKORO_ENGINE, str(tmp_path))
    runtime.mkdir()
    marker = runtime / "pyvenv.cfg"
    marker.touch()
    with pytest.raises(TTSError):
        uninstall_tts_runtime(KOKORO_ENGINE, custom_directory=str(tmp_path))
    assert marker.exists()


def test_tts_synthesis_uses_selected_options_and_cache(tmp_path, monkeypatch):
    from screen_translate.core.reader.speech import audio_usage
    from screen_translate.core.tts import PIPER_ENGINE, NeuralTTSService

    requests = []

    class Worker:
        def send(self, line):
            payload = json.loads(line)
            requests.append(payload)
            Path(payload["output_path"]).write_bytes(bytes(100))

        def receive(self, cancel, timeout):
            yield "loading model"
            yield '\x00SCREEN_TRANSLATE_TTS:{"ok":true}'

    service = NeuralTTSService()
    monkeypatch.setattr(service, "_ensure_worker", lambda *args: Worker())
    monkeypatch.setattr("screen_translate.core.tts.runtime.tts_runtime_ready", lambda *args, **kwargs: True)
    (tmp_path / "voice.onnx").write_bytes(bytes(2048))
    (tmp_path / "voice.onnx.json").write_text('{"num_speakers": 3}')
    settings = {
        "reader_speech_piper_model_directory": str(tmp_path),
        "reader_speech_piper_voice": "voice",
        "reader_speech_piper_speaker_id": 2,
        "reader_speech_piper_noise_scale": 0,
    }

    def render():
        return service.synthesize_to_cache(engine=PIPER_ENGINE, text="Hello", cache_dir=tmp_path, settings=settings)

    try:
        cached = render()
        assert render() == cached and len(requests) == 1
        assert requests[0]["speaker_id"] == 2 and requests[0]["noise_scale"] == 0
        settings["reader_speech_piper_volume"] = 1.25
        assert render() != cached
        assert audio_usage(tmp_path) == (200, 2)
        settings["reader_speech_kokoro_model_directory"] = str(tmp_path)
        (tmp_path / "kokoro-v1.0.onnx").touch()
        (tmp_path / KOKORO_VOICES_FILENAME).touch()
        for hint, text, expected in [
            ("en", "今日は晴れです", "ja"),
            ("en", "今天天气很好", "cmn"),
            ("ja", "Good morning", "en-us"),
        ]:
            service.synthesize_to_cache(
                engine=KOKORO_ENGINE, text=text, cache_dir=tmp_path, settings=settings, language_hint=hint
            )
            assert requests[-1]["lang"] == expected
        settings["reader_speech_cache_enabled"] = False
        temporary = render()
        assert temporary.parent != tmp_path and temporary.exists()
    finally:
        service.shutdown()
    assert not temporary.exists()


@pytest.mark.parametrize("route", ["system", "local", "kokoro", "piper"])
def test_tts_preview_uses_edited_preset_and_stops(app, monkeypatch, route):
    from unittest.mock import Mock

    from PyQt6.QtCore import QLocale, QThreadPool
    from PyQt6.QtWidgets import QWidget

    from screen_translate.core.tts import SERVICE_TO_TTS_ENGINE
    from screen_translate.ui.widgets import speech_preview

    settings = _MemSettings({"reader_speech_service": "local" if route == "local" else ""})
    ctrl = TTSController(settings)
    monkeypatch.setattr(ctrl, "is_ready", lambda engine: True)
    parent = QWidget()
    preview = speech_preview.SpeechPreview(settings, ctrl, parent)
    parent.show()
    app.processEvents()
    try:
        preview.select_method("system" if route == "local" else route)
        preview.preset.setCurrentIndex(preview.preset.findData("ja-JP"))
        assert "物語" in preview.text.text()
        preview.text.clear()
        assert not preview.test_btn.isEnabled()
        text = "今日はいい天気ですね。"
        preview.text.setText(text)
        assert preview.test_btn.isEnabled()
        if route == "system":
            qt = pytest.importorskip("PyQt6.QtTextToSpeech")
            speaker = Mock()
            speaker.availableLocales.return_value = [QLocale("ja-JP")]
            monkeypatch.setattr(qt, "QTextToSpeech", Mock(return_value=speaker))
        elif route == "local":
            monkeypatch.setattr(speech_preview, "local_voices", lambda: [("ja-JP", "Demo")])
            local = Mock(return_value=Path("demo.wav"))
            monkeypatch.setattr(speech_preview, "render_audio", local)
        else:
            neural = Mock(return_value=Path("demo.wav"))
            monkeypatch.setattr(ctrl.service, "synthesize_to_cache", neural)

        preview.test_btn.click()
        assert preview.test_btn.text() == "Stop"
        assert preview.activity.isVisible() and "Preparing" in preview.hint.text()
        assert QThreadPool.globalInstance().waitForDone(3000)
        if route == "system":
            speaker.say.assert_called_once_with(text)
            speaker.setLocale.assert_called_once_with(QLocale("ja-JP"))
        elif route == "local":
            assert local.call_args.args[1:] == (text, "Demo")
        else:
            kwargs = neural.call_args.kwargs
            assert kwargs["engine"] == SERVICE_TO_TTS_ENGINE[route]
            assert kwargs["text"] == text and kwargs["language_hint"] == "ja-JP"
            assert settings.get("reader_speech_service") == ""
        # A late render result must not play after the user has stopped it.
        preview.test_btn.click()
        app.processEvents()
        assert preview.test_btn.text() == "Test voice"
        assert preview.activity.isHidden()
        assert preview._player is None
        preview.select_method("piper")
        assert preview.text.text() == text
    finally:
        parent.close()
        parent.deleteLater()
        ctrl.shutdown()
        app.processEvents()


def test_system_presets_follow_installed_voices_and_explain_disabled_rows(app, monkeypatch, tmp_path):
    from unittest.mock import Mock

    from PyQt6.QtCore import QLocale
    from PyQt6.QtGui import QHelpEvent
    from PyQt6.QtWidgets import QToolTip

    from screen_translate.ui.pages.settings import tts

    locales = [QLocale("en_US"), QLocale("ja_JP")]
    speaker = Mock()
    speaker.availableLocales.return_value = locales

    def change_locale(locale):
        voice = Mock()
        voice.name.return_value = locale.name()
        voice.locale.return_value = locale
        speaker.availableVoices.return_value = [voice]

    speaker.setLocale.side_effect = change_locale
    factory = Mock(return_value=speaker)
    factory.availableEngines.return_value = []
    monkeypatch.setattr(tts, "_QTextToSpeech", factory)
    monkeypatch.setattr("screen_translate.core.tts.runtime.default_tts_directory", lambda: tmp_path)
    settings = _MemSettings({"reader_library_dir": str(tmp_path)})
    ctrl = TTSController(settings)
    page = TTSSettingsPage(settings, ctrl)
    page.show()
    try:
        system = page._tabs_built["system"]
        preview = page.preview
        preset = preview.preset
        assert len(system.voices) == 2
        assert preset.items[preset.findData("en-US")].isEnabled
        ja = preset.findData("ja-JP")
        assert preset.items[ja].isEnabled
        missing = preset.findData("id-ID")
        assert not preset.items[missing].isEnabled
        preset._showComboMenu()
        menu = preset.dropMenu
        assert not menu.actions()[missing].isEnabled()
        item = menu.view.item(missing)
        assert "Indonesian" in item.toolTip()
        show = Mock()
        monkeypatch.setattr(QToolTip, "showText", show)
        viewport = menu.view.viewport()
        pos = menu.view.visualItemRect(item).center()
        app.sendEvent(viewport, QHelpEvent(QEvent.Type.ToolTip, pos, viewport.mapToGlobal(pos)))
        assert show.call_args.args[1] == item.toolTip()
        menu.close()
        system.voice_combo.setCurrentIndex(2)
        assert preset.currentIndex() == ja
        assert not preset.items[0].isEnabled
        system.voice_combo.setCurrentIndex(0)
        locales.append(QLocale("id_ID"))
        system.refresh_voices.click()
        assert preset.items[missing].isEnabled
        preview.select_method("kokoro")
        assert all(item.isEnabled for item in preset.items)
    finally:
        page.close()
        page.deleteLater()
        ctrl.shutdown()
        app.processEvents()


def test_tts_managed_paths_and_uv_priority(tmp_path, monkeypatch):
    from screen_translate.core.ocr import uv_runtime
    from screen_translate.core.tts import catalog, tts_model_directory

    monkeypatch.setattr(uv_runtime, "_UV_CUSTOM_DIR", "")
    monkeypatch.setattr(uv_runtime, "_UV_MODE", DEFAULTS["uv_mode"])
    monkeypatch.setattr(uv_runtime, "find_system_uv", lambda: "system-uv")
    monkeypatch.setattr(catalog, "resolve_settings_directory", lambda: tmp_path)
    assert DEFAULTS["uv_mode"] == "app_only"
    assert tts_model_directory(KOKORO_ENGINE) == tmp_path / "tts/models/kokoro"
    root = tmp_path / "private"
    root.mkdir()
    uv_runtime.configure_uv_runtime(custom_directory=str(root))
    assert uv_runtime.find_uv() is None
    app_uv = root / uv_runtime._uv_executable_name()
    app_uv.touch(mode=0o755)
    assert uv_runtime.find_uv() == str(app_uv)
    assert uv_runtime.find_uv(mode="auto") == str(app_uv)
    assert uv_runtime.find_uv(mode="system") == "system-uv"
    assert tts_runtime_directory(KOKORO_ENGINE, device="cuda") == root / "runtimes/kokoro-gpu"
    assert tts_model_directory(KOKORO_ENGINE) == root / "models/kokoro"
    assert tts_model_directory(KOKORO_ENGINE, str(tmp_path)) == tmp_path
    assert tts_runtime_directory(KOKORO_ENGINE, str(tmp_path)) == tmp_path / "kokoro-cpu"


def test_kokoro_mixed_pronunciation(monkeypatch):
    from unittest.mock import Mock

    from screen_translate.core.tts import runtime_worker

    model = Mock()
    model.tokenizer.phonemize.return_value = "hello"
    monkeypatch.setattr(runtime_worker, "_pronouncer", lambda lang: lambda part: (lang, None))
    assert runtime_worker._kokoro_phonemes(model, "今日はHelloです", "ja") == "ja hello ja"
    model.tokenizer.phonemize.assert_called_once_with("Hello", "en-us")
    assert runtime_worker._kokoro_phonemes(model, "你好", "cmn") == "cmn"


@pytest.mark.parametrize("theme", [Theme.LIGHT, Theme.DARK])
def test_book_voice_and_speed_follow_metadata_and_stay_separate(app, theme):
    from unittest.mock import Mock

    from PyQt6.QtWidgets import QWidget

    from screen_translate.core.tts import PIPER_ENGINE
    from screen_translate.ui.tts_controller import TTSEngineStatus
    from screen_translate.ui.widgets.book_speech import BookSpeechDialog
    from screen_translate.ui.windows.reader_tools import ReadAloudBar

    previous = qconfig.theme
    setTheme(theme, save=False, lazy=False)
    parent = QWidget()
    parent.book_id = "book-one"
    parent._book = Mock(source_lang="ja")
    parent._target_lang = "en"
    parent.controller = Mock()
    statuses = {
        KOKORO_ENGINE: TTSEngineStatus(
            KOKORO_ENGINE, runtime_ready=True, kokoro_ready=True, kokoro_voices=["af_heart", "jf_alpha"]
        ),
        PIPER_ENGINE: TTSEngineStatus(
            PIPER_ENGINE, runtime_ready=True, piper_ready=True,
            piper_voices=[Mock(language="ja_JP", key="ja_JP-demo", num_speakers=3)]
        ),
    }
    parent.controller.tts.status.side_effect = statuses.__getitem__
    settings = _MemSettings({"reader_speech_service": "kokoro"})
    bar = ReadAloudBar(parent, settings)
    try:
        bar.sync_book()
        picker = bar.picker
        assert bar._prefs["reader_speech_kokoro_voice"] == "jf_alpha"
        parent.resize(540, 440)
        bar.resize(530, bar.sizeHint().height())
        parent.show()
        app.processEvents()
        assert bar.height() <= 40 and bar.minimumSizeHint().width() <= 530
        dialog = BookSpeechDialog(picker, parent)
        dialog.fields["reader_speech_kokoro_speed"].setValue(1.35)
        dialog.fields["reader_speech_kokoro_lang"].setCurrentIndex(3)
        dialog.apply()
        assert bar._prefs["reader_speech_kokoro_speed"] == 1.35
        assert settings.get("reader_speech_kokoro_speed") == 1.0
        dialog.deleteLater()
        picker.choice.setCurrentIndex(picker.choice.findData("piper:ja_JP-demo"))
        dialog = BookSpeechDialog(picker, parent)
        dialog.show()
        app.processEvents()
        assert dialog.widget.height() <= parent.height()
        assert not dialog.widget.grab().isNull()
        dialog.fields["reader_speech_piper_speaker_id"].setValue(2)
        dialog.fields["reader_speech_piper_noise_scale"].setValue(0)
        dialog.fields["reader_speech_cache_enabled"].setChecked(False)
        dialog.apply()
        dialog.close()
        dialog.deleteLater()
        assert bar._prefs["reader_speech_piper_speaker_id"] == 2
        assert not bar._prefs["reader_speech_cache_enabled"]
        assert bar._prefs["reader_speech_piper_noise_scale"] == 0
        bar.volume.setValue(38)
        bar.mute.click()
        assert bar.volume.value() == 0
        bar.speed.setCurrentIndex(4)
        assert bar.service == "piper" and bar._prefs["reader_speech_piper_voice"] == "ja_JP-demo"
        assert not bar.grab().isNull()
        bar.side.setCurrentIndex(1)
        assert bar.service == "kokoro" and bar._prefs["reader_speech_kokoro_voice"] == "af_heart"
        assert bar.speed.currentIndex() == 2 and bar.volume.value() == 100
        assert bar._prefs["reader_speech_kokoro_speed"] == 1.0
        bar.side.setCurrentIndex(0)
        assert bar.volume.value() == 0
        bar.mute.click()
        assert bar.volume.value() == 38
        assert bar._prefs["reader_speech_piper_speaker_id"] == 2
        assert bar.service == "piper" and bar.speed.currentIndex() == 4
        picker.bind("book-two", False, "ja")
        assert bar.service == "kokoro" and bar.speed.currentIndex() == 2
        bar.sync_book()
        assert bar.service == "piper"
        statuses[PIPER_ENGINE].piper_voices.clear()
        picker.refresh()
        assert bar.service == "kokoro"
        assert "unavailable" in picker.choice.toolTip()
        picker.reset()
        assert bar.speed.currentIndex() == 2 and bar.volume.value() == 100
        assert settings.get("reader_speech_service") == "kokoro"
        assert settings.get("reader_speech_speed") == 2
    finally:
        parent.close()
        parent.deleteLater()
        setTheme(previous, save=False, lazy=False)
