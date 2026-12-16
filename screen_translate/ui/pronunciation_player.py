"""Non-blocking Qt pronunciation player with Wiktionary audio, TTS cache, and OS fallback."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QObject, QRunnable, QThreadPool, QUrl, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QGuiApplication

from screen_translate.core.pronunciation import (
    fetch_pronunciation_audio,
    speak_offline_os_tts,
)
from screen_translate.core.translation.proxy import build_translation_proxies

logger = logging.getLogger(__name__)

_GLOBAL_PLAYER: PronunciationPlayer | None = None


class _PronunciationSignals(QObject):
    resolved = pyqtSignal(int, str, str, bool)


class _PronunciationWorker(QRunnable):
    def __init__(
        self,
        request_id: int,
        text: str,
        language: str,
        *,
        audio_url: str = "",
        proxies: dict[str, str] | None = None,
        allow_audio_download: bool = True,
    ) -> None:
        super().__init__()
        self.request_id = request_id
        self.text = text
        self.language = language
        self.audio_url = audio_url
        self.proxies = proxies
        self.allow_audio_download = allow_audio_download
        self.signals = _PronunciationSignals()
        self.setAutoDelete(True)

    @pyqtSlot()
    def run(self) -> None:
        path: Path | None = None
        if self.allow_audio_download:
            path = fetch_pronunciation_audio(
                self.text,
                self.language,
                audio_url=self.audio_url,
                proxies=self.proxies,
            )
        if path is not None:
            self.signals.resolved.emit(self.request_id, self.text, str(path), True)
            return
        spoken_offline = speak_offline_os_tts(self.text, self.language)
        self.signals.resolved.emit(self.request_id, self.text, "", spoken_offline)


class PronunciationPlayer(QObject):
    """Coordinate asynchronous pronunciation audio resolution and QtMultimedia playback."""

    playback_started = pyqtSignal(str)
    playback_finished = pyqtSignal()
    playback_failed = pyqtSignal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._request_id = 0
        self._player: Any = None
        self._audio_output: Any = None
        self._is_playing = False

    def is_playing(self) -> bool:
        return self._is_playing

    def stop(self) -> None:
        """Cancel pending pronunciation playback and silence active media."""
        self._request_id += 1
        if self._player is not None:
            try:
                self._player.stop()
            except Exception:
                pass
        if self._is_playing:
            self._is_playing = False
            self.playback_finished.emit()

    def _ensure_media_player(self) -> Any:
        if QGuiApplication.platformName() in {"offscreen", "minimal"}:
            return None
        if self._player is not None:
            return self._player
        try:
            from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer

            self._audio_output = QAudioOutput(self)
            self._audio_output.setVolume(0.95)
            player = QMediaPlayer(self)
            player.setAudioOutput(self._audio_output)
            player.playbackStateChanged.connect(self._on_media_state_changed)
            player.errorOccurred.connect(self._on_media_error)
            self._player = player
        except Exception:
            logger.debug("QtMultimedia player unavailable", exc_info=True)
            self._player = None
        return self._player

    def speak(
        self,
        text: str,
        *,
        language: str = "auto",
        audio_url: str = "",
        audio_path: str = "",
        settings: Any = None,
    ) -> bool:
        """Speak *text* asynchronously using local audio, Wiktionary audio, TTS, or OS speech."""
        cleaned = " ".join(str(text or "").split()).strip()
        local_path = Path(str(audio_path or "").strip()) if audio_path else None
        has_local = bool(local_path is not None and local_path.is_file())
        if not cleaned and not has_local:
            return False

        self.stop()
        self._request_id += 1
        req_id = self._request_id
        self._is_playing = True
        label = cleaned or (local_path.stem if local_path is not None else "")
        self.playback_started.emit(label)

        if has_local and local_path is not None:
            self._on_resolved(req_id, label, str(local_path), True)
            return True

        proxies = build_translation_proxies(settings) if settings is not None else None
        worker = _PronunciationWorker(
            req_id,
            cleaned,
            language,
            audio_url=audio_url,
            proxies=proxies or None,
        )
        worker.signals.resolved.connect(self._on_resolved)
        pool = QThreadPool.globalInstance()
        if pool is not None:
            pool.start(worker)
        else:
            worker.run()
        return True

    @pyqtSlot(int, str, str, bool)
    def _on_resolved(self, request_id: int, text: str, audio_path: str, ok: bool) -> None:
        if request_id != self._request_id:
            return
        if not audio_path:
            self._is_playing = False
            if ok:
                self.playback_finished.emit()
            else:
                self.playback_failed.emit(f"Could not pronounce '{text}'.")
            return

        player = self._ensure_media_player()
        if player is None:
            # Headless environment or missing multimedia plugin -> treat cached fetch as complete.
            self._is_playing = False
            self.playback_finished.emit()
            return

        player.setSource(QUrl.fromLocalFile(audio_path))
        player.play()

    def _on_media_state_changed(self, state: object) -> None:
        from PyQt6.QtMultimedia import QMediaPlayer

        if state == QMediaPlayer.PlaybackState.StoppedState and self._is_playing:
            self._is_playing = False
            self.playback_finished.emit()

    def _on_media_error(self, _error: object, error_string: str) -> None:
        if self._is_playing:
            self._is_playing = False
            self.playback_failed.emit(error_string or "Audio playback error.")


def get_pronunciation_player() -> PronunciationPlayer:
    """Return the shared application ``PronunciationPlayer`` instance."""
    global _GLOBAL_PLAYER
    if _GLOBAL_PLAYER is None:
        app = QGuiApplication.instance()
        _GLOBAL_PLAYER = PronunciationPlayer(app)
    return _GLOBAL_PLAYER
