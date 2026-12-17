"""Qt-thread-safe async controller for isolated uv Neural TTS runtimes and model downloads."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QObject, QRunnable, QThreadPool, pyqtSignal

from screen_translate.config.settings import DEFAULTS
from screen_translate.core.ocr.uv_runtime import find_uv
from screen_translate.core.tts import (
    KOKORO_ENGINE,
    NEURAL_TTS_ENGINES,
    PIPER_ENGINE,
    InstalledPiperVoice,
    NeuralTTSService,
    PiperVoiceSpec,
    check_tts_runtime_update,
    delete_kokoro_model,
    delete_piper_voice,
    download_kokoro_model,
    download_piper_voice,
    fetch_available_tts_versions,
    fetch_piper_voice_catalog,
    install_tts_runtime,
    installed_tts_runtime_device,
    installed_tts_runtime_providers,
    installed_tts_runtime_version,
    kokoro_model_ready,
    list_installed_kokoro_models,
    list_installed_kokoro_voices,
    list_installed_piper_voices,
    tts_engine_key,
    tts_model_directory,
    tts_runtime_directory,
    tts_runtime_ready,
    uninstall_tts_runtime,
)
from screen_translate.core.tts.runtime import owns_tts_runtime

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class TTSEngineStatus:
    """Runtime and model files discovered for a speech engine."""

    engine: str
    runtime_ready: bool = False
    runtime_owned: bool = False
    installed_version: str = ""
    installed_device: str = ""
    selected_device: str = "cpu"
    providers: list[str] = field(default_factory=list)
    runtime_dir: str = ""
    model_dir: str = ""
    uv_available: bool = False
    # Kokoro fields
    kokoro_models: list[str] = field(default_factory=list)
    kokoro_voices: list[str] = field(default_factory=list)
    kokoro_ready: bool = False
    # Piper fields
    piper_voices: list[InstalledPiperVoice] = field(default_factory=list)
    piper_ready: bool = False

    @property
    def fully_ready(self) -> bool:
        if not self.runtime_ready:
            return False
        if self.engine == KOKORO_ENGINE:
            return self.kokoro_ready
        if self.engine == PIPER_ENGINE:
            return self.piper_ready
        return False


def speech_preferences(settings: Any) -> dict[str, Any]:
    """Snapshot QSettings on the GUI thread for a synthesis request."""
    return {key: settings.get(key, value) for key, value in DEFAULTS.items() if key.startswith("reader_speech_")}


class _TTSJob(QRunnable):
    def __init__(self, fn: Callable[[], None]) -> None:
        super().__init__()
        self._fn = fn
        self.setAutoDelete(True)

    def run(self) -> None:
        try:
            self._fn()
        except Exception:
            logger.exception("TTS background operation failed")


class TTSController(QObject):
    """Orchestrates off-thread uv installs, model downloads, status probes, and synthesis."""

    _completed = pyqtSignal(str, str, str)
    changed = pyqtSignal()
    busy_changed = pyqtSignal(bool)
    progress = pyqtSignal(str, str)  # engine, log line
    download_progress = pyqtSignal(str, object)  # engine, DownloadProgress
    operation_finished = pyqtSignal(str, str, str)  # engine, action, error
    update_checked = pyqtSignal(str, dict)  # engine, update_info
    versions_loaded = pyqtSignal(str, list, str)  # engine, versions, latest
    piper_catalog_loaded = pyqtSignal(list)  # list[PiperVoiceSpec]
    sample_ready = pyqtSignal(str, str, str)  # engine, wav_path, error

    def __init__(self, settings: Any, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.service = NeuralTTSService()
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        self._busy = False
        self._active_engine = ""
        self._active_action = ""
        self._cancel = threading.Event()
        self._statuses: dict[str, TTSEngineStatus] = {}
        self._shutting_down = False
        self._completed.connect(self._finish)

    def _finish(self, engine: str, action: str, error: str) -> None:
        self._set_busy(False)
        self.changed.emit()
        self.operation_finished.emit(engine, action, error)

    @property
    def busy(self) -> bool:
        return self._busy

    @property
    def active_engine(self) -> str:
        return self._active_engine

    @property
    def active_action(self) -> str:
        return self._active_action

    def _set_busy(self, busy: bool, engine: str = "", action: str = "") -> None:
        self._busy = busy
        self._active_engine = engine if busy else ""
        self._active_action = action if busy else ""
        self.busy_changed.emit(busy)

    def _engine_settings(self, engine: str) -> tuple[str, str, str, str]:
        key = tts_engine_key(engine)
        rdir = str(self.settings.get(f"reader_speech_{key}_runtime_directory", "") or "")
        mdir = str(self.settings.get(f"reader_speech_{key}_model_directory", "") or "")
        ver = str(self.settings.get(f"reader_speech_{key}_runtime_version", "latest") or "latest")
        dev = str(self.settings.get(f"reader_speech_{key}_device", "cpu") or "cpu")
        return rdir, mdir, ver, dev

    def probe_status(self, engine: str, preferences: dict[str, Any] | None = None) -> TTSEngineStatus:
        """Synchronously inspect the real filesystem truth for *engine*."""
        config = preferences if preferences is not None else speech_preferences(self.settings)
        prefix = f"reader_speech_{tts_engine_key(engine)}_"
        rdir_cfg = str(config[prefix + "runtime_directory"])
        mdir_cfg = str(config[prefix + "model_directory"])
        dev = str(config[prefix + "device"])
        rdir = tts_runtime_directory(engine, rdir_cfg, device=dev)
        mdir = tts_model_directory(engine, mdir_cfg)
        ready = tts_runtime_ready(engine, rdir_cfg, device=dev)
        st = TTSEngineStatus(
            engine=engine,
            runtime_ready=ready,
            runtime_owned=owns_tts_runtime(engine, rdir_cfg, device=dev),
            installed_version=installed_tts_runtime_version(engine, rdir_cfg, device=dev) if ready else "",
            installed_device=installed_tts_runtime_device(engine, rdir_cfg, device=dev) if ready else "",
            selected_device=dev,
            providers=installed_tts_runtime_providers(engine, rdir_cfg, device=dev) if ready else [],
            runtime_dir=str(rdir),
            model_dir=str(mdir),
            uv_available=find_uv() is not None,
        )
        if engine == KOKORO_ENGINE:
            st.kokoro_models = list_installed_kokoro_models(mdir_cfg)
            st.kokoro_voices = list_installed_kokoro_voices(mdir_cfg)
            sel_model = str(config.get("reader_speech_kokoro_model", "kokoro-v1.0.onnx") or "kokoro-v1.0.onnx")
            st.kokoro_ready = kokoro_model_ready(sel_model, mdir_cfg) and bool(st.kokoro_voices)
        elif engine == PIPER_ENGINE:
            st.piper_voices = list_installed_piper_voices(mdir_cfg)
            st.piper_ready = bool(st.piper_voices)
        self._statuses[engine] = st
        return st

    def status(self, engine: str) -> TTSEngineStatus:
        if engine not in self._statuses:
            self._statuses[engine] = TTSEngineStatus(engine=engine)
            self.refresh(engine)
        return self._statuses[engine]

    def is_ready(self, engine: str) -> bool:
        return self.status(engine).fully_ready

    def refresh(self, engine: str | None = None) -> None:
        preferences = speech_preferences(self.settings)
        targets = [engine] if engine else list(NEURAL_TTS_ENGINES)

        def _work() -> None:
            for eng in targets:
                if self._shutting_down:
                    return
                self.probe_status(eng, preferences)
            if not self._shutting_down:
                self.changed.emit()

        self._pool.start(_TTSJob(_work))

    def load_versions(self, engine: str, *, force_refresh: bool = False) -> None:
        def _work() -> None:
            versions, latest = fetch_available_tts_versions(engine, force_refresh=force_refresh)
            if not self._shutting_down:
                self.versions_loaded.emit(engine, versions, latest)

        QThreadPool.globalInstance().start(_TTSJob(_work))

    def load_piper_catalog(self, *, force_refresh: bool = False) -> None:
        def _work() -> None:
            specs = fetch_piper_voice_catalog(force_refresh=force_refresh)
            if not self._shutting_down:
                self.piper_catalog_loaded.emit(specs)

        QThreadPool.globalInstance().start(_TTSJob(_work))

    def cancel(self) -> None:
        self._cancel.set()
        if self._active_engine:
            self.progress.emit(self._active_engine, "Cancellation requested…")

    def _run_exclusive(self, engine: str, action: str, fn: Callable[[threading.Event], None]) -> bool:
        if self._busy or self._shutting_down:
            return False
        self._cancel = threading.Event()
        token = self._cancel
        preferences = speech_preferences(self.settings)
        self._set_busy(True, engine, action)

        def _work() -> None:
            err = ""
            try:
                fn(token)
            except Exception as exc:
                err = str(exc)
                logger.warning("TTS %s %s failed: %s", engine, action, err)
            finally:
                for eng in NEURAL_TTS_ENGINES:
                    if not self._shutting_down:
                        try:
                            self.probe_status(eng, preferences)
                        except OSError as exc:
                            err = err or str(exc)
                if not self._shutting_down:
                    self._completed.emit(engine, action, err)

        self._pool.start(_TTSJob(_work))
        return True

    def install_runtime(
        self,
        engine: str,
        *,
        version: str | None = None,
        allow_uv_install: bool = False,
    ) -> bool:
        rdir_cfg, _mdir_cfg, saved_ver, dev = self._engine_settings(engine)
        target_ver = version if version is not None else saved_ver

        def _do(token: threading.Event) -> None:
            self.service.stop_engine(engine)
            install_tts_runtime(
                engine,
                custom_directory=rdir_cfg,
                version=target_ver,
                device=dev,
                allow_uv_install=allow_uv_install,
                cancel=token,
                progress=lambda line: self.progress.emit(engine, line),
            )

        return self._run_exclusive(engine, "install_runtime", _do)

    def uninstall_runtime(self, engine: str) -> bool:
        rdir_cfg, _mdir_cfg, _ver, dev = self._engine_settings(engine)

        def _do(_token: threading.Event) -> None:
            self.service.stop_engine(engine)
            uninstall_tts_runtime(
                engine,
                custom_directory=rdir_cfg,
                device=dev,
                progress=lambda line: self.progress.emit(engine, line),
            )

        return self._run_exclusive(engine, "uninstall_runtime", _do)

    def check_updates(self, engine: str) -> None:
        rdir_cfg, _mdir_cfg, _ver, dev = self._engine_settings(engine)

        def _work() -> None:
            info = check_tts_runtime_update(engine, custom_directory=rdir_cfg, device=dev)
            if not self._shutting_down:
                self.update_checked.emit(engine, info)
                if info.get("versions"):
                    self.versions_loaded.emit(engine, info["versions"], str(info.get("latest") or ""))

        QThreadPool.globalInstance().start(_TTSJob(_work))

    def download_kokoro(self, model_filename: str) -> bool:
        _rdir_cfg, mdir_cfg, _ver, _dev = self._engine_settings(KOKORO_ENGINE)

        def _do(token: threading.Event) -> None:
            self.service.stop_engine(KOKORO_ENGINE)
            download_kokoro_model(
                model_filename,
                custom_model_dir=mdir_cfg,
                cancel=token,
                progress=lambda line: self.progress.emit(KOKORO_ENGINE, line),
                download_progress=lambda dp: self.download_progress.emit(KOKORO_ENGINE, dp),
            )

        return self._run_exclusive(KOKORO_ENGINE, "download_model", _do)

    def delete_kokoro(self, model_filename: str) -> bool:
        _rdir_cfg, mdir_cfg, _ver, _dev = self._engine_settings(KOKORO_ENGINE)

        def _do(_token: threading.Event) -> None:
            self.service.stop_engine(KOKORO_ENGINE)
            delete_kokoro_model(model_filename, custom_model_dir=mdir_cfg)
            self.progress.emit(KOKORO_ENGINE, f"Deleted {model_filename}.")

        return self._run_exclusive(KOKORO_ENGINE, "delete_model", _do)

    def download_piper_voices(self, specs: list[PiperVoiceSpec]) -> bool:
        _rdir_cfg, mdir_cfg, _ver, _dev = self._engine_settings(PIPER_ENGINE)

        def _do(token: threading.Event) -> None:
            self.service.stop_engine(PIPER_ENGINE)
            for spec in specs:
                if token.is_set():
                    raise RuntimeError("Download cancelled.")
                download_piper_voice(
                    spec,
                    custom_model_dir=mdir_cfg,
                    cancel=token,
                    progress=lambda line: self.progress.emit(PIPER_ENGINE, line),
                    download_progress=lambda dp: self.download_progress.emit(PIPER_ENGINE, dp),
                )

        return self._run_exclusive(PIPER_ENGINE, "download_voice", _do)

    def delete_piper_voice(self, voice_key: str) -> bool:
        _rdir_cfg, mdir_cfg, _ver, _dev = self._engine_settings(PIPER_ENGINE)

        def _do(_token: threading.Event) -> None:
            self.service.stop_engine(PIPER_ENGINE)
            delete_piper_voice(voice_key, custom_model_dir=mdir_cfg)
            self.progress.emit(PIPER_ENGINE, f"Deleted Piper voice {voice_key}.")

        return self._run_exclusive(PIPER_ENGINE, "delete_voice", _do)

    def synthesize_sample(self, engine: str, text: str, cache_dir: Path, language_hint: str = "") -> None:
        """Generate a short preview WAV off-thread and emit ``sample_ready``."""

        preferences = speech_preferences(self.settings)

        def _work() -> None:
            try:
                wav = self.service.synthesize_to_cache(
                    engine=engine,
                    text=text,
                    cache_dir=cache_dir,
                    settings=preferences,
                    language_hint=language_hint,
                )
                if not self._shutting_down:
                    self.sample_ready.emit(engine, str(wav), "")
            except Exception as exc:
                if not self._shutting_down:
                    self.sample_ready.emit(engine, "", str(exc))

        QThreadPool.globalInstance().start(_TTSJob(_work))

    def shutdown(self) -> None:
        self._shutting_down = True
        self._cancel.set()
        self.service.shutdown()
