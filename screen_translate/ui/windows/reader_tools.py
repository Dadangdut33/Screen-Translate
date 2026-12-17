"""Secondary tools for the document reader."""
from __future__ import annotations

import threading
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

from PyQt6.QtCore import QLocale, Qt, QThreadPool, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QResizeEvent, QShowEvent, QTextCursor
from PyQt6.QtWidgets import QDialog, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    CaptionLabel,
    ComboBox,
    IndeterminateProgressRing,
    PrimaryPushButton,
    PrimaryToolButton,
    PushButton,
    Slider,
    SubtitleLabel,
    TextEdit,
    ToolButton,
    TransparentToolButton,
)

from screen_translate.config.settings import SettingsManager
from screen_translate.core.reader import ReaderLogger, TranslatedUnit, resolve_reader_root, sanitize_error
from screen_translate.core.reader.speech import audio_usage, local_voices, render_audio
from screen_translate.ui.theme.style_sheet import StyleSheet
from screen_translate.ui.theme.utils import load_icon
from screen_translate.ui.widgets.book_speech import BookSpeechDialog, BookSpeechPicker
from screen_translate.ui.widgets.icons import load_primary_qta_icon, load_qta_icon

if TYPE_CHECKING:
    from PyQt6.QtMultimedia import QMediaPlayer
    from PyQt6.QtTextToSpeech import QTextToSpeech

    from .reader_window import _ReaderTextPane


class ReaderToolDialog(QDialog):
    def __init__(self, title: str, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setWindowIcon(load_icon())
        StyleSheet.AUXILIARY_WINDOW.apply(self)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(22, 20, 22, 20)
        self.body.setSpacing(12)
        self.body.addWidget(SubtitleLabel(title, self))
        self.actions = QHBoxLayout()
        self.actions.addStretch()
        close = PushButton("Close", self)
        close.clicked.connect(self.reject)
        self.actions.addWidget(close)


class RevisionDialog(ReaderToolDialog):
    def __init__(self, current: TranslatedUnit, versions: list[TranslatedUnit], parent: QWidget) -> None:
        super().__init__("Translation history", parent)
        self.resize(860, 520)
        self.version = ComboBox(self)
        for i, unit in enumerate(versions, 1):
            self.version.addItem(f"{i}  ·  {unit.updated_at}  ·  {unit.engine}")
        self.body.addWidget(self.version)
        columns = QHBoxLayout()
        self.body.addLayout(columns, 1)
        for title in ("Earlier version", "Current translation"):
            column = QVBoxLayout()
            columns.addLayout(column)
            column.addWidget(CaptionLabel(title, self))
            editor = TextEdit(self)
            editor.setReadOnly(True)
            column.addWidget(editor)
            if title == "Earlier version":
                self.preview = editor
            else:
                editor.setPlainText("\n\n".join(b.text for b in current.translated_blocks))

        def compare(index: int) -> None:
            self.preview.setPlainText("\n\n".join(b.text for b in versions[index].translated_blocks))

        compare(0)
        self.version.currentIndexChanged.connect(compare)
        self.body.addWidget(CaptionLabel("Restoring saves the current version in history.", self))
        restore = PrimaryPushButton("Restore version", self)
        restore.clicked.connect(self.accept)
        self.actions.addWidget(restore)
        self.body.addLayout(self.actions)


def format_duration(value: int) -> str:
    """Format a duration in seconds into a compact human-readable label."""
    secs = max(0, int(value))
    if secs < 60:
        return f"{secs}s"
    hours, minutes = divmod(secs // 60, 60)
    return f"{hours}h {minutes}m" if hours else f"{minutes}m"


class ReadingStats(QWidget):
    """Compact seven-day chart for the Reader sidebar."""

    def __init__(self, parent: QWidget) -> None:
        from qfluentwidgets import ProgressBar

        super().__init__(parent)
        body = QVBoxLayout(self)
        body.setContentsMargins(4, 0, 4, 0)
        body.setSpacing(4)
        self.summary = CaptionLabel(self)
        self.progress = ProgressBar(self)
        body.addWidget(self.summary)
        body.addWidget(self.progress)
        self.week = CaptionLabel(self)
        body.addWidget(self.week)
        bars = QHBoxLayout()
        bars.setSpacing(4)
        self.days: list[tuple[QWidget, CaptionLabel]] = []
        for _ in range(7):
            column = QVBoxLayout()
            column.setSpacing(2)
            column.addStretch()
            bar = QWidget(self)
            column.addWidget(bar)
            label = CaptionLabel(self)
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            column.addWidget(label)
            self.days.append((bar, label))
            bars.addLayout(column, 1)
        body.addLayout(bars)
        self.details = CaptionLabel(self)
        body.addWidget(self.details)

    def refresh(
        self, seconds: int, sessions: int, fraction: float, remaining: int | None,
        streak: int, mastered: int, tracked: int, week: list[tuple[date, int]],
    ) -> None:
        from qfluentwidgets import themeColor

        visits = "session" if sessions == 1 else "sessions"
        self.summary.setText(f"{fraction:.0%} read  ·  {format_duration(seconds)}  ·  {sessions} {visits}")
        self.progress.setValue(round(100 * fraction))
        self.week.setText(f"Last 7 days  ·  {format_duration(sum(n for _, n in week))}")
        peak = max(1, max(n for _, n in week))
        for (bar, label), (day, value) in zip(self.days, week, strict=True):
            bar.setFixedHeight(max(3, round(46 * value / peak)))
            color = themeColor().name() if value else "rgba(128,128,128,80)"
            bar.setStyleSheet(f"background-color: {color}; border-radius: 2px;")
            label.setText(day.strftime("%a")[:2])
            for widget in (bar, label):
                widget.setToolTip(f"{day:%a, %d %b} · {format_duration(value)}")
        estimate = format_duration(remaining) if remaining is not None else "Learning pace"
        days = "day" if streak == 1 else "days"
        self.details.setText(
            f"Time left   {estimate}\nLibrary streak   {streak} {days}\nMastered   {mastered} / {tracked} words"
        )


def service_name(name: str) -> str:
    from screen_translate.core.reader.speech import local_service

    return {
        "": "Automatic · Qt system speech",
        "sapi": "Windows SAPI",
        "winrt": "Windows Runtime",
        "darwin": "Apple Speech",
        "speechd": "Speech Dispatcher",
        "local": local_service(),
        "kokoro": "Kokoro-ONNX (Neural)",
        "piper": "Piper-TTS (Neural)",
    }.get(name, name)


class SpeechSettings(ReaderToolDialog):
    def __init__(self, settings: SettingsManager, parent: QWidget) -> None:
        from PyQt6.QtWidgets import QFormLayout
        from qfluentwidgets import StrongBodyLabel

        super().__init__("Read aloud", parent)
        self.settings = settings
        self.folder = resolve_reader_root(settings) / "speech"
        self.resize(560, 460)
        self.engine: QTextToSpeech | None = None
        self.voice_generation = 0
        self.body.addWidget(CaptionLabel("Uses installed voices. No text is sent to an online service.", self))
        form = QFormLayout()
        form.setSpacing(10)
        self.body.addLayout(form)
        self.storage = ComboBox(self)
        self.storage.addItems(["Play only · no audio files", "Save and reuse sentences locally"])
        self.service = ComboBox(self)
        self.voice = ComboBox(self)
        self.style = ComboBox(self)
        self.style.addItems(["Lower pitch", "Natural pitch", "Higher pitch"])
        self.style.setCurrentIndex(int(settings.get("reader_speech_pitch", 1)))
        for title, combo in (("Audio storage", self.storage), ("Service", self.service),
                             ("Voice", self.voice), ("Sound", self.style)):
            combo.setMinimumWidth(320)
            form.addRow(title, combo)
        self.hint = CaptionLabel(self)
        self.hint.setWordWrap(True)
        self.body.addWidget(self.hint)
        self.body.addWidget(StrongBodyLabel("Saved audio", self))
        self.location = CaptionLabel(str(self.folder), self)
        self.location.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.location.setWordWrap(True)
        self.body.addWidget(self.location)
        self.usage = CaptionLabel("Checking storage…", self)
        row = QHBoxLayout()
        row.addWidget(self.usage, 1)
        show = PushButton("Open folder", self)
        show.clicked.connect(self._open_folder)
        row.addWidget(show)
        self.clear_btn = PushButton("Clear audio", self)
        self.clear_btn.setEnabled(False)
        self.clear_btn.clicked.connect(self._clear)
        row.addWidget(self.clear_btn)
        self.body.addLayout(row)
        self.body.addStretch()
        self.save_btn = PrimaryPushButton("Save", self)
        self.save_btn.clicked.connect(self._save)
        self.actions.addWidget(self.save_btn)
        self.body.addLayout(self.actions)
        self.storage.setCurrentIndex(int(settings.get("reader_speech_service", "") == "local"))
        self.storage.currentIndexChanged.connect(self._services)
        self.service.currentIndexChanged.connect(self._voices)
        self._services()
        self._measure()

    def _services(self) -> None:
        self.service.blockSignals(True)
        self.service.clear()
        if self.storage.currentIndex():
            names = ["local"]
        else:
            names = [""]
            try:
                from PyQt6.QtTextToSpeech import QTextToSpeech
                names.extend(n for n in QTextToSpeech.availableEngines() if n != "mock")
            except ImportError:
                pass
        for name in names:
            self.service.addItem(service_name(name), userData=name)
        saved = self.settings.get("reader_speech_service", "")
        self.service.setCurrentIndex(names.index(saved) if saved in names else 0)
        self.service.blockSignals(False)
        self._voices()

    def _voices(self) -> None:
        from .reader_window import _ReaderTask

        name = self.service.currentData()
        self.voice_generation += 1
        self.voice.clear()
        self.voice.addItem("Automatic · match reading language", userData="")
        self.style.setEnabled(name != "local")
        self.style.setToolTip("Local WAV files use the natural pitch of the installed voice." if name == "local" else "")
        self.voice.setEnabled(bool(name))
        self.save_btn.setEnabled(True)
        self.hint.setText("Choose a specific service to select a voice. Installed voices are managed by your OS.")
        if self.engine:
            self.engine.deleteLater()
            self.engine = None
        if name == "local":
            self.hint.setText("Checking installed voices…")
            self.save_btn.setEnabled(False)
            generation = self.voice_generation
            task = _ReaderTask(lambda: (generation, local_voices()))
            task.setAutoDelete(True)
            task.signals.finished.connect(self._local_ready)
            QThreadPool.globalInstance().start(task)
        elif name:
            from PyQt6.QtTextToSpeech import QTextToSpeech

            self.engine = engine = QTextToSpeech(name, self)
            voices: list[tuple[str, str]] = []
            for locale in engine.availableLocales():
                engine.setLocale(locale)
                voices.extend((v.locale().name(), v.name()) for v in engine.availableVoices())
            self._fill(voices)

    def _local_ready(self, result: object, error: str) -> None:
        if self.service.currentData() == "local":
            if isinstance(result, tuple) and result[0] == self.voice_generation:
                self._fill(result[1])
            elif error:
                self._fill([])

    def _fill(self, voices: list[tuple[str, str]]) -> None:
        self.voice.clear()
        self.voice.addItem("Automatic · match reading language", userData="")
        for lang, voice in sorted(set(voices)):
            self.voice.addItem(f"{voice} · {lang}", userData=f"{lang}|{voice}")
        saved = self.settings.get("reader_speech_voice", "")
        self.voice.setCurrentIndex(max(0, self.voice.findData(saved)))
        self.save_btn.setEnabled(bool(voices))
        if not voices:
            self.hint.setText("No voices found for this service. Install a voice or choose a different service.")
        elif self.storage.currentIndex():
            self.hint.setText("Saves spoken passages as WAV files. Switching to play only leaves existing files intact.")
        else:
            self.hint.setText("A specific voice overrides automatic language matching. Pitch support varies by service.")

    def _save(self) -> None:
        self.settings.set("reader_speech_service", self.service.currentData() or "")
        self.settings.set("reader_speech_voice", self.voice.currentData() or "")
        self.settings.set("reader_speech_pitch", self.style.currentIndex())
        self.accept()

    def _open_folder(self) -> None:
        from PyQt6.QtGui import QDesktopServices
        from qfluentwidgets import InfoBar

        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            if QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.folder))):
                return
        except OSError:
            pass
        InfoBar.warning("Saved audio", "Could not open the audio folder.", parent=self)

    def _clear(self) -> None:
        from qfluentwidgets import MessageBox

        if MessageBox("Clear saved audio?", "Remove all Reader sentence audio from this folder?", self).exec():
            self._measure(clear=True)

    def _measure(self, clear: bool = False) -> None:
        from .reader_window import _ReaderTask

        self.clear_btn.setEnabled(False)
        folder = self.folder
        task = _ReaderTask(lambda: audio_usage(folder, clear=clear))
        task.setAutoDelete(True)
        task.signals.finished.connect(self._measured)
        QThreadPool.globalInstance().start(task)

    def _measured(self, result: object, error: str) -> None:
        if error or not isinstance(result, tuple):
            self.usage.setText("Storage unavailable or in use")
            return
        size, count = result
        self.usage.setText(f"{count} files · {size / 1048576:.2f} MB")
        self.clear_btn.setEnabled(count > 0)


class ReadAloudBar(QWidget):
    requested = pyqtSignal(bool)

    def __init__(self, parent: QWidget, settings: SettingsManager | None = None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.rlog: ReaderLogger | None = None
        self.service = ""
        self.preference = ""
        self.audio: QMediaPlayer | None = None
        self.local_voice = ""
        self.generation = 0
        self._speech_cancel = threading.Event()
        self.speaker: QTextToSpeech | None = None
        self.pane: _ReaderTextPane | None = None
        self.queue: list[QTextCursor] = []
        self.index = 0
        self.advance = QTimer(self)
        self.advance.setSingleShot(True)
        self.advance.timeout.connect(self._advance_sentence)
        self.paused = False
        self._transport = "idle"
        row = QHBoxLayout(self)
        row.setContentsMargins(4, 2, 4, 2)
        row.setSpacing(4)
        self.side = ComboBox(self)
        self.side.addItems(["Source", "Target"])
        self.side.setFixedWidth(102)
        self.side.setToolTip("Read the original (Source) or translation (Target)")
        self.play = PrimaryToolButton(load_primary_qta_icon("mdi6.play"), self)
        self.play.clicked.connect(self._toggle_play)
        self.previous_btn = TransparentToolButton(load_qta_icon("mdi6.skip-previous"), self)
        self.next_btn = TransparentToolButton(load_qta_icon("mdi6.skip-next"), self)
        self.previous_btn.clicked.connect(lambda: self._skip(-1))
        self.next_btn.clicked.connect(lambda: self._skip(1))
        self.stop_btn = ToolButton(load_qta_icon("mdi6.stop"), self)
        for button, title in (
            (self.previous_btn, "Previous sentence"),
            (self.play, "Read aloud"),
            (self.next_btn, "Next sentence"),
            (self.stop_btn, "Stop reading"),
        ):
            row.addWidget(button)
            button.setFixedSize(32, 32)
            button.setToolTip(title)
            button.setAccessibleName(title)
        self.stop_btn.clicked.connect(self.stop)
        self.stop_btn.setEnabled(False)
        self._update_controls()
        row.addWidget(self.side)
        self.compact_side = ToolButton(self)
        self.compact_side.setFixedSize(32, 32)
        self.compact_side.clicked.connect(lambda: self.side.setCurrentIndex(1 - self.side.currentIndex()))
        self.side.currentIndexChanged.connect(self._update_side)
        self._update_side()
        row.addWidget(self.compact_side)
        self.compact_side.hide()
        self.speed = ComboBox(self)
        self.speed.setFixedWidth(88)
        for name, rate in (("0.5x", -0.5), ("0.75x", -0.25), ("1x", 0.0), ("1.25x", 0.25), ("1.5x", 0.5)):
            self.speed.addItem(name, userData=rate)
        self.speed.setCurrentIndex(int(settings.get("reader_speech_speed", 2)) if settings else 2)
        if settings:
            self.speed.currentIndexChanged.connect(self._save_speed)
        self.speed.setToolTip("Reading speed from the next sentence")
        self.speed.setAccessibleName("Playback speed")
        self.configure = ToolButton(load_qta_icon("mdi6.tune-variant"), self)
        self.configure.setFixedSize(32, 32)
        self.configure.setAccessibleName("Voice settings")
        self.configure.setToolTip("Voice settings for this book")
        self.configure.clicked.connect(self._settings)
        self.activity = IndeterminateProgressRing(self, start=False)
        self.activity.setFixedSize(18, 18)
        self.activity.setStrokeWidth(2)
        self.activity.hide()
        self.status = CaptionLabel("", self)
        self.status.setMinimumWidth(0)
        self.status.setMaximumWidth(165)
        self.picker: BookSpeechPicker | None = None
        self.book_id = str(getattr(parent, "book_id", ""))
        if self.book_id and settings:
            tts = getattr(getattr(parent, "controller", None), "tts", None)
            self.picker = BookSpeechPicker(settings, tts, self)
            row.addWidget(self.picker, 2)
            self.side.currentIndexChanged.connect(self.sync_book)
            self.picker.changed.connect(self._sync_idle)

        row.addWidget(self.activity)
        row.addWidget(self.status, 1)
        row.addWidget(self.speed)
        self.mute = TransparentToolButton(self)
        self.mute.setFixedSize(28, 30)
        self.mute.clicked.connect(self._toggle_mute)
        row.addWidget(self.mute)
        self.volume = Slider(Qt.Orientation.Horizontal, self)
        self.volume.setRange(0, 100)
        self.volume.setAccessibleName("Playback volume")
        self.volume.setMinimumWidth(46)
        self.volume.setMaximumWidth(110)
        self.volume.setValue(int(settings.get("reader_speech_volume", 100)) if settings else 100)
        self._syncing_volume = False
        self._dragging_volume = False
        self.volume.sliderPressed.connect(self._volume_pressed)
        self.volume.valueChanged.connect(self._volume_changed)
        self.volume.sliderReleased.connect(self._save_volume)
        row.addWidget(self.volume, 1)
        self.percent = CaptionLabel(self)
        self.percent.setFixedWidth(38)
        row.addWidget(self.percent)
        row.addWidget(self.configure)
        self._unmuted = 100
        self._apply_volume()

    def resizeEvent(self, event: QResizeEvent | None) -> None:
        super().resizeEvent(event)
        compact = self.width() < 610
        self.side.setVisible(not compact)
        self.compact_side.setVisible(compact)
        self.percent.setVisible(self.width() >= 690)
        self.status.setVisible(self.width() >= 880)

    def _update_side(self) -> None:
        translated = self.side.currentIndex() == 1
        self.compact_side.setIcon(load_qta_icon("mdi6.translate" if translated else "mdi6.book-open-outline"))
        title = "Translation · switch to source" if translated else "Source · switch to translation"
        self.compact_side.setToolTip(title)
        self.compact_side.setAccessibleName(title)

    def _toggle_mute(self) -> None:
        self.volume.setValue(0 if self.volume.value() else self._unmuted)

    def _apply_volume(self) -> None:
        value = self.volume.value()
        if value:
            self._unmuted = value
        icon = "volume-off" if not value else "volume-medium" if value < 60 else "volume-high"
        self.mute.setIcon(load_qta_icon(f"mdi6.{icon}"))
        self.mute.setToolTip("Mute" if value else "Unmute")
        self.mute.setAccessibleName(self.mute.toolTip())
        self.percent.setText(f"{value}%")
        self.volume.setToolTip(f"Playback volume · {value}%")
        if self.speaker:
            self.speaker.setVolume(value / 100)
        if self.audio and (output := self.audio.audioOutput()):
            output.setVolume(value / 100)

    def _volume_pressed(self) -> None:
        self._dragging_volume = True

    def _volume_changed(self) -> None:
        if self._syncing_volume:
            return
        self._apply_volume()
        if not self._dragging_volume:
            self._save_volume()

    def _save_volume(self) -> None:
        self._dragging_volume = False
        if self.picker and self.picker.key:
            self.picker.profile["unmuted"] = self._unmuted
            self.picker.save("volume", self.volume.value())
        elif self.settings:
            self.settings.set("reader_speech_volume", self.volume.value())

    def sync_book(self) -> None:
        if self.picker:
            window = self.parent()
            translated = self.side.currentIndex() == 1
            language = getattr(window, "_target_lang", "en") if translated else getattr(
                getattr(window, "_book", None), "source_lang", "auto"
            )
            self.picker.bind(self.book_id, translated, language or "auto")

    def _sync_idle(self) -> None:
        if self.pane is None:
            self._preferences()

    def _save_speed(self, index: int) -> None:
        if self.picker and self.picker.key:
            self.picker.save("speed", index)
        elif self.settings:
            self.settings.set("reader_speech_speed", index)

    def set_logger(self, rlog: ReaderLogger | None) -> None:
        self.rlog = rlog

    def _settings(self) -> None:
        if self.picker:
            dialog = BookSpeechDialog(self.picker, self.window())
            approved = dialog.exec()
            if approved:
                self.stop()
                dialog.apply()
            setup = dialog.open_setup
            dialog.deleteLater()
            if not setup:
                return
        self.stop()
        opener = getattr(self.parent(), "_open_tts_settings", None)
        if callable(opener):
            opener()
            return
        if self.settings:
            dialog = SpeechSettings(self.settings, self)
            dialog.exec()
            dialog.deleteLater()
            self._preferences()

    def _preferences(self) -> None:
        if self.settings:
            from screen_translate.ui.tts_controller import speech_preferences

            self._prefs = self.picker.preferences() if self.picker else speech_preferences(self.settings)
            name = str(self._prefs["reader_speech_service"])
            voice = str(self._prefs["reader_speech_voice"])
            if (name, voice) != (self.service, self.preference) and self.speaker:
                self.speaker.deleteLater()
                self.speaker = None
            self.service, self.preference = name, voice
            self.speed.blockSignals(True)
            self.speed.setCurrentIndex(int(self._prefs["reader_speech_speed"]))
            self.speed.blockSignals(False)
            if self.picker:
                self._unmuted = int(self.picker.profile.get("unmuted", 100))
            self._syncing_volume = True
            self.volume.setValue(int(self._prefs["reader_speech_volume"]))
            self._syncing_volume = False
            self._apply_volume()
        self.status.setText("Ready")

    def showEvent(self, event: QShowEvent | None) -> None:
        super().showEvent(event)
        if self.picker:
            self.sync_book()
        elif self.pane is None:
            self._preferences()

    def _engine(self) -> QTextToSpeech | None:
        try:
            from PyQt6.QtTextToSpeech import QTextToSpeech
        except ImportError:
            return None
        if self.speaker is None:
            for name in QTextToSpeech.availableEngines():
                if name == "mock" or (self.service and self.service != name):
                    continue
                engine = QTextToSpeech(name, self)
                if engine.state() == engine.State.Ready and engine.availableVoices():
                    self.speaker = engine
                    engine.stateChanged.connect(self._state_changed)
                    break
                engine.deleteLater()
        return self.speaker

    def start(self, pane: _ReaderTextPane, unit: int, language: str) -> None:
        self.stop()
        selected = pane.textCursor()
        for u, block, start, _ in pane._block_spans:
            if not selected.hasSelection() and u != unit:
                continue
            for left, right, _ in pane.sentences(u, block, start):
                if selected.hasSelection():
                    left = max(left, selected.selectionStart())
                    right = min(right, selected.selectionEnd())
                if left < right:
                    cursor = QTextCursor(pane.document())
                    cursor.setPosition(left)
                    cursor.setPosition(right, QTextCursor.MoveMode.KeepAnchor)
                    if cursor.selectedText().strip():
                        self.queue.append(cursor)
        if not self.queue:
            self._warn("No readable text here. Scanned pages may need OCR.")
            return
        self._preferences()
        lang, _, voice = self.preference.partition("|")
        self.language = language
        if self.rlog is not None:
            self.rlog.debug(
                "Reader.Speech",
                f"start unit={unit} sentences={len(self.queue)} service={self.service or 'qt'} lang={language or 'auto'}",
            )
        if self.service == "local":
            self.local_voice = voice
            self._begin(pane)
            return
        if self.service in ("kokoro", "piper"):
            self._begin(pane)
            return
        engine = self._engine()
        if engine is None:
            self._warn("Install a system speech engine and voice to read aloud.")
            return
        if voice:
            engine.setLocale(QLocale(lang))
            chosen = next((v for v in engine.availableVoices() if v.name() == voice), None)
            if chosen is None:
                self._warn("This voice is unavailable. Choose another in Voice settings.")
                return
            engine.setVoice(chosen)
        elif language and language != "auto":
            target = QLocale(language)
            locales = [loc for loc in engine.availableLocales() if loc.language() == target.language()]
            if not locales:
                self._warn("Install a system voice for this language to read aloud.")
                return
            engine.setLocale(target if target in locales else locales[0])
        elif QLocale.system() in engine.availableLocales():
            engine.setLocale(QLocale.system())
        if self.settings:
            engine.setPitch((int(self._prefs["reader_speech_pitch"]) - 1) * 0.3)
        engine.setVolume(self.volume.value() / 100)
        self._begin(pane)

    def _begin(self, pane: _ReaderTextPane) -> None:
        self.pane = pane
        self.stop_btn.setEnabled(True)
        self.side.setEnabled(False)
        self.compact_side.setEnabled(False)
        if self.picker:
            self.picker.setEnabled(False)
        self._speak()

    def _update_controls(self) -> None:
        active = self.pane is not None
        self.previous_btn.setEnabled(active and self.index > 0)
        self.next_btn.setEnabled(active and self.index + 1 < len(self.queue))
        title = "Resume" if self.paused else "Pause" if active else "Read aloud"
        self.play.setIcon(load_primary_qta_icon("mdi6.pause" if title == "Pause" else "mdi6.play"))
        self.play.setToolTip(title)
        self.play.setAccessibleName(title)

    def _toggle_play(self) -> None:
        if self.pane is None:
            self.requested.emit(self.side.currentIndex() == 1)
            return
        self.paused = not self.paused
        self._update_controls()
        if self.paused:
            self.activity.stop()
            self.activity.hide()
            self._speech_status("Paused")
            if self._transport == "audio" and self.audio:
                self.audio.pause()
            elif self._transport == "waiting":
                self._transport = "held"
            elif self._transport == "system" and self.speaker:
                from PyQt6.QtTextToSpeech import QTextToSpeech

                if self.speaker.engineCapabilities().value & QTextToSpeech.Capability.PauseResume.value:
                    self.speaker.pause(QTextToSpeech.BoundaryHint.Immediate)
                else:
                    # Some backends can only restart the current utterance.
                    self._transport = "held"
                    self.speaker.stop()
            return
        if self._transport == "held":
            self._speak()
        elif self._transport == "queued":
            self._advance_sentence()
        else:
            self.activity.show()
            self.activity.start()
            self._speech_status("Preparing audio…" if self._transport == "rendering" else "Playing")
            if self._transport == "audio" and self.audio:
                self.audio.play()
            elif self._transport == "system" and self.speaker:
                self.speaker.resume()

    def _skip(self, step: int) -> None:
        if self.pane is None or not 0 <= self.index + step < len(self.queue):
            return
        self._interrupt_sentence()
        self.index += step
        self._speak()

    def _advance_sentence(self) -> None:
        if self._transport == "queued" and not self.paused:
            self.index += 1
            self._speak()

    def _speech_status(self, stage: str) -> None:
        if self.pane is not None:
            label = service_name(self.speaker.engine() if self.speaker else self.service)
            progress = f"{stage} · {self.index + 1}/{len(self.queue)}"
            self.status.setText(progress)
            self.activity.setToolTip(f"{progress} · {label}")

    def _speak(self) -> None:
        if not self.pane or self.index >= len(self.queue):
            self.stop()
            return
        self._update_controls()
        cursor = self.queue[self.index]
        self.pane.mark_range("speech", cursor.selectionStart(), cursor.selectionEnd())
        rect = self.pane.cursorRect(cursor)
        if not self.pane.viewport().rect().contains(rect):
            bar = self.pane.verticalScrollBar()
            bar.setValue(bar.value() + rect.top() - self.pane.viewport().height() // 2)
        if self.paused:
            self._transport = "held"
            self._speech_status("Paused")
            return
        self._transport = "rendering"
        self._speech_status("Preparing audio…")
        self.activity.show()
        self.activity.start()
        if self.service == "local":
            self._render(cursor.selectedText())
        elif self.service in ("kokoro", "piper"):
            self._render_neural(cursor.selectedText())
        elif self.speaker:
            # SAPI stops asynchronously. Wait for the old utterance's Ready
            # before calling say(), or that signal will finish the new one.
            if self.speaker.state() in (self.speaker.State.Speaking, self.speaker.State.Paused):
                self._transport = "waiting"
                return
            self._transport = "system"
            self.speaker.setRate(float(self.speed.currentData()))
            self.speaker.say(cursor.selectedText())

    def _render_neural(self, text: str) -> None:
        from screen_translate.core.tts import SERVICE_TO_TTS_ENGINE, NeuralTTSService

        from .reader_window import _ReaderTask

        if self.settings is None:
            self._warn("TTS settings unavailable.")
            return
        engine_name = SERVICE_TO_TTS_ENGINE.get(self.service, self.service)
        folder = resolve_reader_root(self.settings) / "speech"
        language = self.language
        generation = self.generation
        ctrl = getattr(self.parent(), "controller", None)
        tts_ctrl = getattr(ctrl, "tts", None)
        svc = getattr(tts_ctrl, "service", None)
        if svc is None:
            if not hasattr(self, "_fallback_neural_tts"):
                self._fallback_neural_tts = NeuralTTSService()
            svc = self._fallback_neural_tts
        settings = self._prefs
        cancel = self._speech_cancel

        def render() -> tuple[int, str, Path | None, str]:
            try:
                wav = svc.synthesize_to_cache(
                    engine=engine_name,
                    text=text,
                    cache_dir=folder,
                    settings=settings,
                    language_hint=language,
                    cancel=cancel,
                )
                return generation, engine_name, wav, ""
            except Exception as exc:
                if cancel.is_set():
                    return generation, "", None, ""
                if self.rlog is not None:
                    self.rlog.warning("Reader.Speech", f"neural render failed type={type(exc).__name__}")
                return generation, "", None, str(exc)

        task = _ReaderTask(render)
        task.setAutoDelete(True)
        task.signals.finished.connect(self._rendered)
        QThreadPool.globalInstance().start(task)

    def _render(self, text: str) -> None:
        from .reader_window import _ReaderTask

        folder = resolve_reader_root(self.settings) / "speech"
        voice = self.local_voice
        language = self.language
        generation = self.generation

        def work() -> tuple[int, str, Path | None]:
            selected = voice
            if not selected:
                voices = local_voices()
                target = QLocale(language) if language and language != "auto" else QLocale.system()
                choices = [name for code, name in voices if QLocale(code).language() == target.language()]
                if not choices and language in ("", "auto"):
                    choices = [name for _, name in voices]
                if not choices:
                    return generation, "", None
                selected = choices[0]
            return generation, selected, render_audio(folder, text, selected)

        def render() -> tuple[int, str, Path | None]:
            try:
                return work()
            except Exception as exc:
                if self.rlog is not None:
                    self.rlog.error("Reader.Speech", f"render failed error={sanitize_error(exc)}", exc=exc)
                return generation, "", None

        task = _ReaderTask(render)
        task.setAutoDelete(True)
        task.signals.finished.connect(self._rendered)
        QThreadPool.globalInstance().start(task)

    def _rendered(self, result: object, error: str) -> None:
        if not self.pane:
            return
        if error or not isinstance(result, tuple):
            self._warn("Unable to save audio. Check the voice and storage folder.")
            return
        if len(result) == 4:
            generation, voice, path, err_msg = result
        else:
            generation, voice, path = result
            err_msg = ""
        if generation != self.generation:
            return
        if not path:
            self._warn(err_msg or "Could not render audio. Check the language, installed voices and storage folder.")
            return
        self.local_voice = voice
        if self.audio is None:
            try:
                from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
            except ImportError:
                self._warn("Qt audio playback is unavailable. Choose play only in Voice settings.")
                return
            self.audio = QMediaPlayer(self)
            self.audio.setAudioOutput(QAudioOutput(self.audio))
            self.audio.mediaStatusChanged.connect(self._media_status)
            self.audio.playbackStateChanged.connect(self._audio_state)
            self.audio.errorOccurred.connect(self._playback_error)
        self._apply_volume()
        self.audio.setSource(QUrl.fromLocalFile(str(path)))
        self.audio.setPlaybackRate(1.0 + float(self.speed.currentData()))
        self._transport = "audio"
        if not self.paused:
            self.audio.play()

    def _audio_state(self, state: QMediaPlayer.PlaybackState) -> None:
        if self.audio and not self.paused and state == self.audio.PlaybackState.PlayingState:
            self._speech_status("Playing")

    def _playback_error(self) -> None:
        if self.pane:
            self._warn("Unable to play the saved audio. Check your output device.")

    def _media_status(self, status: QMediaPlayer.MediaStatus) -> None:
        if self.audio and self._transport == "audio" and status == self.audio.MediaStatus.EndOfMedia:
            self._transport = "queued"
            self.advance.start(0)

    def _state_changed(self, state: QTextToSpeech.State) -> None:
        if not self.speaker:
            return
        if self._transport == "waiting" and state == self.speaker.State.Ready:
            self._speak()
            return
        if self._transport not in ("system", "waiting"):
            return
        if state == self.speaker.State.Speaking and not self.paused:
            self._speech_status("Playing")
        elif state == self.speaker.State.Ready:
            self._transport = "queued"
            self.advance.start(0)
        elif state == self.speaker.State.Error:
            self._warn("The system voice could not read this passage.")

    def _warn(self, message: str) -> None:
        from qfluentwidgets import InfoBar

        if self.rlog is not None:
            self.rlog.warning("Reader.Speech", "playback warning")
        self.stop()
        InfoBar.warning("Read aloud", message, parent=self.window(), isClosable=True)

    def _interrupt_sentence(self) -> None:
        # stop() can synchronously emit Ready. Ignore that before changing index.
        self._transport = "idle"
        self.activity.stop()
        self.activity.hide()
        self.advance.stop()
        self._speech_cancel.set()
        self._speech_cancel = threading.Event()
        self.generation += 1
        if self.pane and self.speaker:
            self.speaker.stop()
        if self.audio:
            self.audio.stop()
            self.audio.setSource(QUrl())

    def stop(self) -> None:
        was_active = self.pane is not None
        self._interrupt_sentence()
        self.paused = False
        if self.pane:
            self.pane.set_layer("speech", [])
            self.pane = None
        self.queue.clear()
        self.index = 0
        self.status.setText("Ready")
        self.stop_btn.setEnabled(False)
        self._update_controls()
        self.side.setEnabled(True)
        self.compact_side.setEnabled(True)
        if self.picker:
            self.picker.setEnabled(True)
        if was_active and self.rlog is not None:
            self.rlog.debug("Reader.Speech", "stop")
