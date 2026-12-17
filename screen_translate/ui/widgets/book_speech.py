"""Reader speech choices scoped to a book and its original or translated text."""

from __future__ import annotations

from typing import Any

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QHBoxLayout, QWidget
from qfluentwidgets import CaptionLabel, ComboBox, PushButton

from screen_translate.config.settings import SettingsManager
from screen_translate.core.tts import KOKORO_ENGINE, PIPER_ENGINE, kokoro_lang_for_voice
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
        self.label = CaptionLabel(self)
        self.choice = ComboBox(self)
        self.choice.setMaxVisibleItems(12)
        self.choice.setMinimumWidth(180)
        self.choice.setMaximumWidth(400)
        self.choice.currentIndexChanged.connect(self._select)
        self.reset = PushButton("Reset", self)
        self.reset.setToolTip("Reset this book's voice and speed for this reading language")
        self.reset.clicked.connect(self._reset)
        row.addWidget(self.label)
        row.addWidget(self.choice, 1)
        row.addWidget(self.reset)
        row.addStretch()
        if tts is not None:
            tts.changed.connect(self.refresh)
            tts.refresh()

    def bind(self, book: str, translated: bool, language: str) -> None:
        side = "translation" if translated else "original"
        self.key = f"reader_books/{book}/speech/{side}/{language}"
        self.profile = dict(self.settings.get(self.key, {}))
        self.language = language
        self.label.setText(f"This book · {language_name(language)}")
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
            if missing else "Matching voices appear first. Changes apply only to this book and reading language."
        )
        self.reset.setEnabled(bool(self.profile))
        self.changed.emit()

    def _select(self) -> None:
        self.profile["choice"] = self.choice.currentData()
        self.settings.set(self.key, self.profile)
        self.refresh()

    def set_speed(self, index: int) -> None:
        self.profile["speed"] = index
        self.settings.set(self.key, self.profile)
        self.reset.setEnabled(True)

    def _reset(self) -> None:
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
        return prefs
