"""Reader speech choices scoped to a book and its original or translated text."""

from __future__ import annotations

from typing import Any

from PyQt6.QtCore import Qt, QThreadPool, pyqtSignal
from PyQt6.QtGui import QResizeEvent
from PyQt6.QtWidgets import QGridLayout, QHBoxLayout, QSizePolicy, QWidget
from qfluentwidgets import (
    CaptionLabel,
    ComboBox,
    DoubleSpinBox,
    MessageBoxBase,
    PushButton,
    SpinBox,
    SubtitleLabel,
    SwitchButton,
)

from screen_translate.config.settings import SettingsManager
from screen_translate.core.tts import KOKORO_ENGINE, KOKORO_LANGUAGES, PIPER_ENGINE, kokoro_lang_for_voice
from screen_translate.ui.pages.reader_languages import language_name
from screen_translate.ui.tts_controller import TTSController, speech_preferences


def _language(code: str) -> str:
    primary = code.lower().replace("_", "-").split("-")[0]
    return {"cmn": "zh", "auto": ""}.get(primary, primary)


class BookSpeechPicker(QWidget):
    changed = pyqtSignal()

    def __init__(self, settings: SettingsManager, tts: TTSController | None, parent: QWidget) -> None:
        super().__init__(parent)
        self.settings = settings
        self.tts = tts
        self.key = ""
        self.language = ""
        self.profile: dict[str, Any] = {}
        self.resolved = ""
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        self.choice = ComboBox(self)
        self.choice.setAccessibleName("Voice for this book")
        self.choice.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.choice.setMaxVisibleItems(12)
        self.choice.setMinimumWidth(96)
        self.choice.currentIndexChanged.connect(self._select)
        row.addWidget(self.choice)
        if tts is not None:
            tts.changed.connect(self.refresh)
            tts.refresh()

    def bind(self, book: str, translated: bool, language: str) -> None:
        side = "translation" if translated else "original"
        self.key = f"reader_books/{book}/speech/{side}/{language}"
        self.profile = dict(self.settings.get(self.key, {}))
        self.language = language
        self.refresh()

    def refresh(self) -> None:
        if not self.key:
            return
        prefs = speech_preferences(self.settings)
        service = prefs["reader_speech_service"]
        target = _language(self.language)
        voices: list[tuple[str, str, str]] = []
        if self.tts is not None:
            kokoro = self.tts.status(KOKORO_ENGINE)
            piper = self.tts.status(PIPER_ENGINE)
            if kokoro.fully_ready:
                voices.extend(("kokoro", v, kokoro_lang_for_voice(v)) for v in kokoro.kokoro_voices)
            if piper.fully_ready:
                voices.extend(("piper", v.key, v.language) for v in piper.piper_voices)

        def priority(item: tuple[str, str, str]) -> tuple[bool, bool, bool, bool]:
            engine, voice, locale = item
            return (
                bool(target and _language(locale) != target),
                engine != service,
                voice != prefs[f"reader_speech_{engine}_voice"],
                locale.lower().replace("_", "-") != self.language.lower().replace("_", "-"),
            )

        voices.sort(key=priority)
        options = {
            "app": "Use app settings",
            "system": "System · match language",
            "local": "Local WAV · match language",
        }
        for engine, voice, locale in voices:
            options[f"{engine}:{voice}"] = f"{engine.title()} · {voice} ({locale})"
        auto = "app"
        if target:
            auto = "local" if service == "local" else "system"
            if voices and _language(voices[0][2]) == target:
                engine, voice, _ = voices[0]
                auto = f"{engine}:{voice}"
        self.choice.blockSignals(True)
        self.choice.clear()
        self.choice.addItem(f"Auto · {options[auto]}", userData="auto")
        for key, label in options.items():
            self.choice.addItem(label, userData=key)
        # Preserve explicit system defaults. Auto can still be selected per book.
        default = "auto" if service in ("kokoro", "piper") else "app"
        selected = self.profile.get("choice", default)
        missing = selected != "auto" and selected not in options
        self.resolved = auto if selected == "auto" or missing else selected
        self.choice.setCurrentIndex(max(0, self.choice.findData(selected)))
        self.choice.blockSignals(False)
        self.choice.setToolTip(
            "Saved voice unavailable. Using automatic matching until it is installed again."
            if missing else f"{language_name(self.language)} · {self.choice.currentText()}\nSaved for this book"
        )
        self._fit_title()
        self.changed.emit()

    def resizeEvent(self, event: QResizeEvent | None) -> None:
        super().resizeEvent(event)
        self._fit_title()

    def _fit_title(self) -> None:
        if not self.key:
            return
        title = self.choice.currentText()
        if self.choice.currentData() == "auto":
            title = title.split(" (")[0]
        engine, _, voice = self.resolved.partition(":")
        if not voice and self.choice.width() < 170:
            title = {"app": "App", "local": "Local", "system": "System"}.get(engine, title)
        if voice:
            name = voice.partition("_")[2] if engine == "kokoro" else voice.partition("-")[2]
            title = f"{engine.title()} · {(name or voice).replace('_', ' ').title()}"
            if self.choice.currentData() == "auto":
                title = "Auto · " + title
            if self.choice.width() < 170:
                title = engine.title()
        text = self.choice.fontMetrics().elidedText(title, Qt.TextElideMode.ElideRight, self.choice.width() - 42)
        if text != self.choice.text():
            self.choice.setText(text)

    def _select(self) -> None:
        self.profile["choice"] = self.choice.currentData()
        self.settings.set(self.key, self.profile)
        self.refresh()

    def save(self, field: str, value: Any) -> None:
        self.profile[field] = value
        self.settings.set(self.key, self.profile)

    def reset(self) -> None:
        self.profile = {}
        self.settings.set(self.key, self.profile)
        self.refresh()

    def preferences(self) -> dict[str, Any]:
        prefs = speech_preferences(self.settings)
        prefs["reader_speech_speed"] = self.profile.get("speed", prefs["reader_speech_speed"])
        if self.resolved and self.resolved != "app":
            engine, _, voice = self.resolved.partition(":")
            prefs["reader_speech_service"] = "" if engine == "system" else engine
            prefs["reader_speech_voice"] = ""
            if engine == "kokoro":
                prefs["reader_speech_kokoro_voice"] = voice
                prefs["reader_speech_kokoro_lang"] = "auto"
            elif engine == "piper":
                if prefs["reader_speech_piper_voice"] != voice:
                    prefs["reader_speech_piper_speaker_id"] = 0
                prefs["reader_speech_piper_voice"] = voice
        prefs["reader_speech_volume"] = self.profile.get("volume", prefs["reader_speech_volume"])
        for key, value in self.profile.get(self.scope(prefs), {}).items():
            if key in prefs:
                prefs[key] = value
        return prefs

    @staticmethod
    def scope(prefs: dict[str, Any]) -> str:
        service = prefs["reader_speech_service"]
        voice = prefs.get(f"reader_speech_{service}_voice", "")
        return f"options:{service}:{voice}"


class BookSpeechDialog(MessageBoxBase):
    """Edit synthesis options for the current voice without changing other books."""

    def __init__(self, picker: BookSpeechPicker, parent: QWidget) -> None:
        super().__init__(parent=parent)
        self.picker = picker
        self.prefs = picker.preferences()
        self.open_setup = False
        self.reset_requested = False
        self.fields: dict[str, Any] = {}
        self.widget.setFixedWidth(min(460, max(360, parent.width() - 28)))
        self.viewLayout.setContentsMargins(20, 16, 20, 14)
        self.viewLayout.setSpacing(8)
        self.buttonGroup.setFixedHeight(62)
        self.buttonLayout.setContentsMargins(20, 12, 20, 12)
        self.viewLayout.addWidget(SubtitleLabel("Book voice settings", self.widget))
        service = self.prefs["reader_speech_service"]
        voice = self.prefs.get(f"reader_speech_{service}_voice", "")
        name = f"{service.title()} · {voice}" if voice else ("Local WAV" if service == "local" else "System speech")
        summary = CaptionLabel(f"{language_name(picker.language)} · {name}", self.widget)
        summary.setWordWrap(True)
        self.viewLayout.addWidget(summary)
        self.grid = QGridLayout()
        self.grid.setHorizontalSpacing(14)
        self.grid.setVerticalSpacing(4)
        self.viewLayout.addLayout(self.grid)
        if service == "kokoro":
            self._combo("Pronunciation", "kokoro_lang", [("auto", "Automatic"), *KOKORO_LANGUAGES[1:]])
            self._number("Synthesis speed", "kokoro_speed", 0.5, 2, 0.05)
            if picker.tts:
                models = picker.tts.status(KOKORO_ENGINE).kokoro_models
                if models:
                    self._combo("Voice model", "kokoro_model", [(m, m) for m in models])
        elif service == "piper":
            self._number("Length scale", "piper_length_scale", 0.5, 2, 0.05)
            self._number("Sentence pause (s)", "piper_sentence_silence", 0, 1.5, 0.05)
            self._number("Expressiveness", "piper_noise_scale", 0, 1.5, 0.05)
            self._number("Phoneme width noise", "piper_noise_w", 0, 1.5, 0.05)
            self._number("Synthesis gain", "piper_volume", 0.2, 2, 0.05)
            self.fields["reader_speech_piper_length_scale"].setToolTip("Higher values slow down speech.")
            self.fields["reader_speech_piper_noise_w"].setToolTip("Controls variation in sound duration.")
            self.fields["reader_speech_piper_volume"].setToolTip(
                "Adjusts the generated audio. Use the toolbar slider for live playback volume."
            )
            if picker.tts:
                voices = picker.tts.status(PIPER_ENGINE).piper_voices
                count = next((v.num_speakers for v in voices if v.key == voice), 1)
                if count > 1:
                    self._number("Speaker ID", "piper_speaker_id", 0, count - 1, 1)
        else:
            self._system(service)
        if service in ("kokoro", "piper"):
            cache = SwitchButton(self.widget)
            cache.setChecked(self.prefs["reader_speech_cache_enabled"])
            self._add("Cache audio", "cache_enabled", cache)
        footer = QHBoxLayout()
        self.reset_btn = PushButton("Reset book settings", self.widget)
        self.reset_btn.setEnabled(bool(picker.profile))
        self.reset_btn.setToolTip("Restore defaults for this pane and language, including volume and speed")
        self.reset_btn.clicked.connect(self._reset)
        footer.addWidget(self.reset_btn)
        footer.addStretch()
        setup = PushButton("Manage voices…", self.widget)
        setup.clicked.connect(self._setup)
        footer.addWidget(setup)
        self.viewLayout.addLayout(footer)
        self.yesButton.setText("Save")
        self.cancelButton.setText("Cancel")

    def _add(self, title: str, key: str, widget: QWidget) -> None:
        row, column = divmod(len(self.fields), 2)
        self.fields["reader_speech_" + key] = widget
        widget.setAccessibleName(title)
        self.grid.addWidget(CaptionLabel(title, self.widget), row * 2, column)
        self.grid.addWidget(widget, row * 2 + 1, column)

    def _number(self, title: str, key: str, low: float, high: float, step: float) -> None:
        value = self.prefs["reader_speech_" + key]
        if step == 1:
            integer = SpinBox(self.widget)
            integer.setRange(int(low), int(high))
            integer.setValue(int(value))
            self._add(title, key, integer)
            return
        box = DoubleSpinBox(self.widget)
        box.setDecimals(3 if key == "piper_noise_scale" else 2)
        box.setRange(low, high)
        box.setSingleStep(step)
        box.setValue(value)
        self._add(title, key, box)

    def _combo(self, title: str, key: str, options: list[tuple[Any, str]]) -> ComboBox:
        box = ComboBox(self.widget)
        box.setMaxVisibleItems(8)
        box.setFixedWidth(196)
        for data, label in options:
            box.addItem(label, userData=data)
        box.setCurrentIndex(max(0, box.findData(self.prefs["reader_speech_" + key])))
        self._add(title, key, box)
        return box

    def _system(self, service: str) -> None:
        self.voice = self._combo("Voice", "voice", [("", "Match language")])
        if service == "local":
            from screen_translate.core.reader.speech import local_voices
            from screen_translate.ui.windows.reader_window import _ReaderTask

            self.voice.setEnabled(False)
            task = _ReaderTask(local_voices)
            task.setAutoDelete(True)
            task.signals.finished.connect(self._voices)
            QThreadPool.globalInstance().start(task)
            return
        self._combo("Pitch", "pitch", list(enumerate(["Lower", "Natural", "Higher"])))
        try:
            from PyQt6.QtTextToSpeech import QTextToSpeech

            speaker = QTextToSpeech(service) if service else QTextToSpeech()
            voices: list[tuple[str, str]] = []
            for locale in speaker.availableLocales():
                speaker.setLocale(locale)
                voices.extend((v.locale().bcp47Name(), v.name()) for v in speaker.availableVoices())
            self._voices(voices, "")
        except (ImportError, RuntimeError):
            self.voice.setEnabled(False)

    def _voices(self, result: object, error: str) -> None:
        if error or not isinstance(result, list) or not result:
            self.voice.setToolTip("No system voices found")
            return
        for lang, voice in sorted(set(result)):
            self.voice.addItem(f"{voice} · {lang}", userData=f"{lang}|{voice}")
        self.voice.setCurrentIndex(max(0, self.voice.findData(self.prefs["reader_speech_voice"])))
        self.voice.setEnabled(True)

    def _setup(self) -> None:
        self.open_setup = True
        self.reject()

    def _reset(self) -> None:
        self.reset_requested = True
        self.accept()

    def apply(self) -> None:
        if self.reset_requested:
            self.picker.reset()
            return
        scope = self.picker.scope(self.prefs)
        options = dict(self.picker.profile.get(scope, {}))
        for key, field in self.fields.items():
            if not field.isEnabled():
                continue
            if isinstance(field, ComboBox):
                value = field.currentData()
            elif isinstance(field, SwitchButton):
                value = field.isChecked()
            else:
                value = field.value()
            if value != self.prefs[key]:
                options[key] = value
        self.picker.save(scope, options)
        self.picker.refresh()
