"""Editable voice previews shared by Reader settings and onboarding."""

from __future__ import annotations

import tempfile
import threading
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QEvent, QLocale, QObject, QThreadPool, QUrl
from PyQt6.QtGui import QHelpEvent, QHideEvent
from PyQt6.QtWidgets import QGroupBox, QHBoxLayout, QToolTip, QVBoxLayout, QWidget
from qfluentwidgets import CaptionLabel, ComboBox, IndeterminateProgressRing, InfoBar, LineEdit, PushButton

from screen_translate.core.reader.speech import local_service, local_voices, render_audio
from screen_translate.core.tts import SERVICE_TO_TTS_ENGINE, kokoro_lang_for_voice, kokoro_lang_from_reader_code
from screen_translate.ui.tts_controller import TTSController, speech_preferences
from screen_translate.ui.widgets.icons import load_qta_icon

_PRESETS = (
    ("English (US)", "en-US", "The morning sun lit up the quiet streets as I walked to the library."),
    ("English (UK)", "en-GB", "A light rain fell over the garden while the kettle boiled."),
    ("Indonesian", "id-ID", "Selamat pagi! Hari ini kita akan membaca cerita baru bersama."),
    ("Japanese", "ja-JP", "おはようございます。今日は一緒に新しい物語を読みましょう。"),
    ("Chinese (Mandarin)", "zh-CN", "早上好。今天我们一起读一个新故事吧。"),
    ("Korean", "ko-KR", "좋은 아침이에요. 오늘은 함께 새로운 이야기를 읽어 봐요."),
    ("Spanish", "es-ES", "¡Buenos días! Hoy vamos a leer una historia nueva juntos."),
    ("French", "fr-FR", "Bonjour ! Aujourd'hui, nous allons lire une nouvelle histoire ensemble."),
    ("German", "de-DE", "Guten Morgen! Heute lesen wir zusammen eine neue Geschichte."),
    ("Italian", "it-IT", "Buongiorno! Oggi leggeremo insieme una nuova storia."),
    ("Portuguese (Brazil)", "pt-BR", "Bom dia! Hoje vamos ler uma história nova juntos."),
    ("Hindi", "hi-IN", "सुप्रभात! आज हम साथ मिलकर एक नई कहानी पढ़ेंगे।"),
    ("Russian", "ru-RU", "Доброе утро! Сегодня мы вместе прочитаем новую историю."),
    ("Arabic", "ar", "صباح الخير! سنقرأ اليوم قصة جديدة معًا."),
)


class _PresetComboBox(ComboBox):
    """Fluent ComboBox does not propagate per-item tooltips to its popup."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.reasons: dict[int, str] = {}

    def _showComboMenu(self) -> None:
        super()._showComboMenu()
        if self.dropMenu is not None:
            self.dropMenu.view.viewport().installEventFilter(self)
            for index, reason in self.reasons.items():
                self.dropMenu.view.item(index).setToolTip(reason)

    def eventFilter(self, watched: QObject | None, event: QEvent | None) -> bool:
        # Qt suppresses its default help event for disabled menu rows.
        if isinstance(event, QHelpEvent) and event.type() == QEvent.Type.ToolTip:
            menu = self.dropMenu
            if menu is not None and watched is menu.view.viewport():
                item = menu.view.itemAt(event.pos())
                if item is not None and item.toolTip():
                    QToolTip.showText(event.globalPos(), item.toolTip(), watched, menu.view.visualItemRect(item))
                    return True
        return super().eventFilter(watched, event)


class SpeechPreview(QGroupBox):
    def __init__(self, settings: Any, tts: TTSController, parent: QWidget) -> None:
        super().__init__("Voice preview", parent)
        self.settings = settings
        self.tts = tts
        self.route = "system"
        self._cancel: threading.Event | None = None
        self._speaker: Any = None
        self._player: Any = None
        self._audio: Any = None
        self._folder: tempfile.TemporaryDirectory[str] | None = None

        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        self._system_voices: list[tuple[str, str]] | None = None
        self.preset = _PresetComboBox(self)
        self.preset.setAccessibleName("Sample language")
        for label, code, _ in _PRESETS:
            self.preset.addItem(label, userData=code)
        self.preset.currentIndexChanged.connect(self._load_preset)
        self.preset.activated.connect(self._load_preset)
        row.addWidget(self.preset)
        self.activity = IndeterminateProgressRing(self, start=False)
        self.activity.setFixedSize(18, 18)
        self.activity.setStrokeWidth(2)
        self.activity.hide()
        self._stage = ""
        row.addWidget(self.activity)
        self.hint = CaptionLabel(self)
        self.hint.setWordWrap(True)
        row.addWidget(self.hint, 1)
        layout.addLayout(row)
        controls = QHBoxLayout()
        self.text = LineEdit(self)
        self.text.setAccessibleName("Preview text")
        self.text.setPlaceholderText("Type a sentence to hear it aloud")
        self.text.setMaxLength(500)
        self.text.setClearButtonEnabled(True)
        self.text.setText(_PRESETS[0][2])
        self.text.setCursorPosition(0)
        controls.addWidget(self.text, 1)
        self.test_btn = PushButton(self)
        controls.addWidget(self.test_btn)
        layout.addLayout(controls)
        self.test_btn.clicked.connect(self._toggle)
        self.text.returnPressed.connect(self._toggle)
        self.text.textChanged.connect(self.refresh)
        tts.changed.connect(self.refresh)
        tts.busy_changed.connect(self.refresh)
        self.refresh()

    def _load_preset(self, index: int) -> None:
        if index < 0 or self.text.text() == _PRESETS[index][2]:
            return
        self.stop()
        self.text.setText(_PRESETS[index][2])
        self.text.setCursorPosition(0)

    def match_kokoro_sample(self) -> None:
        """Follow the selected voice without replacing a custom sentence."""
        if self.route != "kokoro" or self.text.text() != _PRESETS[self.preset.currentIndex()][2]:
            return
        lang = kokoro_lang_for_voice(self.settings.get("reader_speech_kokoro_voice", "af_heart"))
        for index, (_, code, _) in enumerate(_PRESETS):
            if kokoro_lang_from_reader_code(code, fallback="") == lang:
                self.preset.setCurrentIndex(index)
                break

    def set_system_voices(self, voices: list[tuple[str, str]]) -> None:
        self._system_voices = voices
        if self.route == "system":
            self.select_method("system")

    def select_method(self, route: str) -> None:
        self.route = route
        self.stop()
        self.preset.reasons.clear()
        selected = self.settings.get("reader_speech_voice", "")
        if self.settings.get("reader_speech_service", "") in SERVICE_TO_TTS_ENGINE:
            selected = ""
        languages = {QLocale(code).language() for code, _ in self._system_voices or []}
        first = -1
        for index, (label, code, _) in enumerate(_PRESETS):
            reason = ""
            if route == "system" and self._system_voices is not None:
                language = QLocale(code).language()
                if language not in languages:
                    reason = f"No {label} system voice is installed. Install it in your OS speech settings and refresh voices."
                elif selected and QLocale(selected.partition("|")[0]).language() != language:
                    reason = f"Select Automatic or a {label} voice under System voice."
            self.preset.setItemEnabled(index, not reason)
            if reason:
                self.preset.reasons[index] = reason
            elif first == -1:
                first = index
        if self.preset.currentIndex() in self.preset.reasons and first >= 0:
            current = self.text.text()
            custom = current != _PRESETS[self.preset.currentIndex()][2]
            self.preset.setCurrentIndex(first)
            if custom:
                self.text.setText(current)
        self.refresh()

    def refresh(self) -> None:
        playing = self._cancel is not None
        engine = SERVICE_TO_TTS_ENGINE.get(self.route)
        service = self.settings.get("reader_speech_service", "")
        ready = True
        if engine:
            ready = self.tts.is_ready(engine) and not self.tts.busy
            hint = f"Uses the selected {engine} voice. Choose a matching language."
            if not ready:
                hint = "Setup in progress…" if self.tts.busy else f"Install {engine} and its voice files below to test."
        elif service == "local":
            hint = f"Uses {local_service()} and the selected system voice."
        else:
            hint = (
                "Uses the selected Qt voice."
                if service not in SERVICE_TO_TTS_ENGINE
                else "Tests automatic Qt system speech."
            )
        if self.preset.currentIndex() in self.preset.reasons:
            ready = False
            hint = "No matching system voices. Install a speech language and refresh voices below."
        self.hint.setText(self._stage if playing else hint)
        self.test_btn.setText("Stop" if playing else "Test voice")
        self.test_btn.setIcon(load_qta_icon("mdi6.stop" if playing else "mdi6.play-circle-outline"))
        self.test_btn.setEnabled(playing or (ready and bool(self.text.text().strip())))

    def hideEvent(self, event: QHideEvent | None) -> None:
        self.stop()
        super().hideEvent(event)

    def stop(self) -> None:
        if self._cancel is not None:
            self._cancel.set()
            self._cancel = None
        if self._speaker is not None:
            self._speaker.stop()
            self._speaker.deleteLater()
            self._speaker = None
        if self._player is not None:
            self._player.stop()
            self._player.setSource(QUrl())
        self._folder = None
        self.activity.stop()
        self.activity.hide()
        self.refresh()

    def _error(self, message: str) -> None:
        self.stop()
        InfoBar.warning("Voice preview", message, parent=self.window())

    def _toggle(self) -> None:
        if self._cancel is not None:
            self.stop()
            return
        if not self.test_btn.isEnabled():
            return
        self._cancel = cancel = threading.Event()
        self._stage = "Preparing audio…"
        self.activity.show()
        self.activity.start()
        self.refresh()
        text = self.text.text().strip()
        language = str(self.preset.currentData())
        prefs = speech_preferences(self.settings)
        engine = SERVICE_TO_TTS_ENGINE.get(self.route)
        service = prefs["reader_speech_service"]
        if not engine and service != "local":
            if service in SERVICE_TO_TTS_ENGINE:
                prefs["reader_speech_service"] = prefs["reader_speech_voice"] = ""
            self._speak_qt(text, language, prefs)
            return

        from screen_translate.ui.windows.reader_window import _ReaderTask

        renderer = self.tts.service
        try:
            self._folder = folder = tempfile.TemporaryDirectory(prefix="reader-preview-", ignore_cleanup_errors=True)
        except OSError:
            self._error("A temporary audio folder could not be created.")
            return
        prefs["reader_speech_cache_enabled"] = True  # Only write into this preview's temporary folder.

        def render() -> tuple[threading.Event, Path | None, str]:
            try:
                if engine:
                    path = renderer.synthesize_to_cache(
                        engine=engine,
                        text=text,
                        cache_dir=Path(folder.name),
                        settings=prefs,
                        language_hint=language,
                        cancel=cancel,
                    )
                else:
                    voice = prefs["reader_speech_voice"].partition("|")[2]
                    if not voice:
                        target = QLocale(language)
                        voices = [(QLocale(code), v) for code, v in local_voices()]
                        voice = next((v for loc, v in voices if loc == target), "")
                        voice = voice or next((v for loc, v in voices if loc.language() == target.language()), "")
                    if not voice:
                        return cancel, None, "Choose an installed voice or a different sample language."
                    path = render_audio(Path(folder.name), text, voice)
                return cancel, path, ""
            except Exception as exc:
                return cancel, None, str(exc)

        task = _ReaderTask(render)
        task.setAutoDelete(True)
        task.signals.finished.connect(self._rendered)
        QThreadPool.globalInstance().start(task)

    def _rendered(self, result: object, error: str) -> None:
        if not isinstance(result, tuple) or result[0] is not self._cancel:
            return
        _, path, message = result
        if not path:
            self._error(message or error or "Unable to synthesize speech.")
            return
        try:
            from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
        except ImportError:
            self._error("Qt audio playback is unavailable.")
            return
        if self._player is None:
            self._audio = QAudioOutput(self)
            self._player = QMediaPlayer(self)
            self._player.setAudioOutput(self._audio)
            self._player.mediaStatusChanged.connect(self._media_status)
            self._player.playbackStateChanged.connect(self._playback_state)
            self._player.errorOccurred.connect(self._playback_error)
        self._audio.setVolume(int(self.settings.get("reader_speech_volume", 100)) / 100)
        self._player.setSource(QUrl.fromLocalFile(str(path)))
        self._player.setPlaybackRate(0.5 + 0.25 * int(self.settings.get("reader_speech_speed", 2)))
        self._player.play()

    def _playback_state(self, state: Any) -> None:
        if self._cancel is not None and state == self._player.PlaybackState.PlayingState:
            self._stage = "Playing preview"
            self.refresh()

    def _media_status(self, status: Any) -> None:
        if status == self._player.MediaStatus.EndOfMedia:
            self.stop()

    def _playback_error(self) -> None:
        if self._cancel is not None:
            self._error("Unable to play the preview. Check the audio output device.")

    def _speak_qt(self, text: str, language: str, prefs: dict[str, Any]) -> None:
        try:
            from PyQt6.QtTextToSpeech import QTextToSpeech
        except ImportError:
            self._error("Qt system speech is unavailable.")
            return
        service = prefs["reader_speech_service"]
        speaker = self._speaker = QTextToSpeech(service, self) if service else QTextToSpeech(self)
        if speaker.state() == speaker.State.Error:
            self._error("No system speech engine is available.")
            return
        locale, _, name = prefs["reader_speech_voice"].partition("|")
        target = QLocale(locale if name else language)
        locales = [loc for loc in speaker.availableLocales() if loc.language() == target.language()]
        if not locales:
            self._error("Choose an installed voice or a different sample language.")
            return
        speaker.setLocale(target if target in locales else locales[0])
        if name:
            voice = next((v for v in speaker.availableVoices() if v.name() == name), None)
            if voice is None:
                self._error("The selected system voice is unavailable.")
                return
            speaker.setVoice(voice)
        speaker.setVolume(int(prefs["reader_speech_volume"]) / 100)
        speaker.setPitch((int(prefs["reader_speech_pitch"]) - 1) * 0.3)
        speaker.setRate((int(prefs["reader_speech_speed"]) - 2) * 0.25)
        speaker.stateChanged.connect(self._speech_state)
        speaker.say(text)

    def _speech_state(self, state: Any) -> None:
        if self._cancel is None or self.sender() is not self._speaker:
            return
        if state == self._speaker.State.Speaking:
            self._stage = "Playing preview"
            self.refresh()
        elif state == self._speaker.State.Ready:
            self.stop()
        elif state == self._speaker.State.Error:
            self._error("The system voice could not read the preview.")
