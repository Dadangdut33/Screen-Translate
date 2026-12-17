"""Dedicated OCR-style Text-to-Speech (TTS) settings page for the Reader (System/Qt, Kokoro-ONNX, Piper-TTS)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PyQt6.QtCore import QLocale, Qt, QThreadPool, QUrl
from PyQt6.QtGui import QDesktopServices, QShowEvent
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    ComboBox,
    DoubleSpinBox,
    IndeterminateProgressBar,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    MessageBox,
    PushButton,
    SearchLineEdit,
    SegmentedWidget,
    SpinBox,
    TableWidget,
    ToolButton,
)

from screen_translate.config.settings import DEFAULTS
from screen_translate.core.ocr.download_progress import DownloadProgress
from screen_translate.core.ocr.uv_runtime import find_app_uv, find_uv, uv_directory
from screen_translate.core.reader.documents import resolve_reader_root
from screen_translate.core.reader.speech import audio_usage, local_service, local_voices
from screen_translate.core.tts import (
    CURATED_PIPER_VOICES,
    KOKORO_DEFAULT_VOICES,
    KOKORO_ENGINE,
    KOKORO_LANGUAGES,
    KOKORO_MODEL_VARIANTS,
    KOKORO_VOICES_FILENAME,
    PIPER_ENGINE,
    TTS_RUNTIME_PACKAGES,
    PiperVoiceSpec,
    format_kokoro_voice_label,
    is_tts_gpu_device,
    read_cached_tts_versions,
    tts_engine_key,
    tts_model_directory,
    tts_runtime_directory,
)
from screen_translate.ui.pages.settings.common import (
    CurrentPageStackedWidget,
    ScrollableSegmentedWidget,
    confirm_reset_defaults,
)
from screen_translate.ui.theme.style_sheet import StyleSheet
from screen_translate.ui.tts_controller import TTSController, TTSEngineStatus
from screen_translate.ui.widgets import (
    InfoBannerCard,
    OCRSetupConsole,
    OCRSetupFlowBanner,
    OCRSystemRequirementsCard,
    SettingsCardGroup,
    WidgetSettingCard,
    load_qta_icon,
    make_switch_setting_card,
)
from screen_translate.ui.widgets.speech_preview import SpeechPreview
from screen_translate.ui.widgets.update_dialog import DownloadProgressCard

try:
    from PyQt6.QtTextToSpeech import QTextToSpeech as _QTextToSpeech
except ImportError:
    _QTextToSpeech = None  # type: ignore[assignment,misc]

_QT_ENGINE_LABELS: dict[str, str] = {
    "": "Automatic · Qt system speech",
    "sapi": "Windows SAPI",
    "winrt": "Windows Runtime",
    "darwin": "Apple Speech",
    "speechd": "Speech Dispatcher",
}


def _qt_available_engines() -> list[str]:
    if _QTextToSpeech is None:
        return []
    return [name for name in _QTextToSpeech.availableEngines() if name != "mock"]


def _open_folder(parent: QWidget, folder: Path) -> None:
    try:
        folder.mkdir(parents=True, exist_ok=True)
        if QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))):
            return
    except OSError:
        pass
    InfoBar.warning("Speech settings", f"Could not open {folder}", parent=parent.window())


def _format_bytes(size: int) -> str:
    if size <= 0:
        return "0 B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


class NeuralTTSSettings(QWidget):
    """OCR-parity isolated uv runtime, model manager, and synthesis settings for Kokoro-ONNX or Piper-TTS."""

    def __init__(self, settings: Any, tts: TTSController, engine: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.s = settings
        self.tts = tts
        self.engine = engine
        self.key = tts_engine_key(engine)
        self.controls: list[QWidget] = []
        self._piper_catalog: list[PiperVoiceSpec] = list(CURATED_PIPER_VOICES)
        self._piper_checked: set[str] = set()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        if engine == KOKORO_ENGINE:
            summary = (
                "Download one <b>Kokoro</b> model and a shared voice pack. "
                "Choose a voice and pronunciation language below."
            )
            req_card = OCRSystemRequirementsCard(
                "Lightweight · Kokoro-82M ONNX (88-310 MB weights + 27 MB voice pack)",
                [
                    ("OS", "Windows / macOS / Linux (64-bit)", "Windows / Linux / macOS (64-bit)"),
                    ("CPU", "64-bit CPU", "4+ core modern CPU"),
                    ("RAM", "1.5 GB free", "2 GB+ free"),
                    ("GPU / VRAM", "Not required (fast on CPU)", "Optional NVIDIA CUDA GPU (onnxruntime-gpu)"),
                    ("Storage", "~450 MB (uv runtime + INT8 weights)", "~750 MB (uv runtime + FP32 weights)"),
                ],
                self,
                sources=[
                    ("kokoro-onnx GitHub", "https://github.com/thewh1teagle/kokoro-onnx"),
                    ("Kokoro-82M Model Card", "https://huggingface.co/hexgrad/Kokoro-82M"),
                    ("About uv", "https://docs.astral.sh/uv/getting-started/installation/"),
                ],
            )
        else:
            summary = (
                "Download individual <b>Piper</b> voices by language and quality. "
                "Select a speaker for voices that support more than one."
            )
            req_card = OCRSystemRequirementsCard(
                "Piper ONNX · Download size varies by voice",
                [
                    ("OS", "Windows / macOS / Linux (64-bit)", "Windows / Linux / macOS (64-bit)"),
                    ("CPU", "64-bit CPU", "4+ core CPU"),
                    ("RAM", "512 MB free", "1 GB+ free"),
                    ("GPU / VRAM", "Not required", "Optional NVIDIA CUDA GPU"),
                    ("Storage", "~300 MB (uv runtime + 1 voice)", "~500 MB+ (multiple downloaded voices)"),
                ],
                self,
                sources=[
                    ("Piper TTS GitHub", "https://github.com/OHF-Voice/piper1-gpl"),
                    ("Piper Voices Hub", "https://huggingface.co/rhasspy/piper-voices"),
                    ("About uv", "https://docs.astral.sh/uv/getting-started/installation/"),
                ],
            )

        layout.addWidget(
            InfoBannerCard(
                f"{engine} (Reader TTS)",
                f"{summary}<br>"
                "Each engine has its own Python environment managed by <b>uv</b>. "
                "Changing folders leaves existing files in place.",
                self,
                icon_name="mdi6.account-voice",
            )
        )
        self.flow_banner = OCRSetupFlowBanner(self)
        layout.addWidget(self.flow_banner)
        layout.addWidget(req_card)

        # Compute Device
        self.device_group = QGroupBox("Compute Device", self)
        dev_lay = QVBoxLayout(self.device_group)
        dev_lay.setSpacing(6)
        self.device_tabs = SegmentedWidget(self.device_group)
        self.device_tabs.addItem("cpu", "CPU", lambda _c=False: self._select_device("cpu", persist=True))
        self.device_tabs.addItem("cuda", "GPU (CUDA)", lambda _c=False: self._select_device("cuda", persist=True))
        dev_lay.addWidget(self.device_tabs)
        self.device_hint = QLabel(self.device_group)
        self.device_hint.setWordWrap(True)
        dev_lay.addWidget(self.device_hint)
        saved_dev = str(self.s.get(f"reader_speech_{self.key}_device", "cpu") or "cpu")
        self._selected_device = "cuda" if is_tts_gpu_device(saved_dev) else "cpu"
        self.device_tabs.setCurrentItem(self._selected_device)
        self._update_device_hint()
        self.controls.append(self.device_tabs)
        layout.addWidget(self.device_group)

        # Step 1: Runtime (uv isolated venv)
        rt_group = QGroupBox("Step 1: Isolated Runtime (uv)", self)
        rt_form = QFormLayout(rt_group)
        self.runtime_status = QLabel("Checking runtime…", rt_group)
        self.runtime_status.setWordWrap(True)
        rt_form.addRow("Status:", self.runtime_status)

        self.runtime_providers_lbl = QLabel("", rt_group)
        self.runtime_providers_lbl.setWordWrap(True)
        rt_form.addRow("ONNX Providers:", self.runtime_providers_lbl)

        self.runtime_dir = LineEdit(rt_group)
        self.runtime_dir.setText(str(self.s.get(f"reader_speech_{self.key}_runtime_directory", "") or ""))
        self.runtime_dir.editingFinished.connect(lambda: self._apply_runtime_dir_change(self.runtime_dir.text()))
        self.browse_runtime_btn = PushButton("Browse…", rt_group)
        self.browse_runtime_btn.clicked.connect(self._browse_runtime_dir)
        self.open_runtime_btn = PushButton("Open folder", rt_group)
        self.open_runtime_btn.clicked.connect(self._open_runtime_dir)
        rt_dir_row = QWidget(rt_group)
        rt_dir_lay = QHBoxLayout(rt_dir_row)
        rt_dir_lay.setContentsMargins(0, 0, 0, 0)
        rt_dir_lay.addWidget(self.runtime_dir, 1)
        rt_dir_lay.addWidget(self.browse_runtime_btn)
        rt_dir_lay.addWidget(self.open_runtime_btn)
        rt_form.addRow("Install folder:", rt_dir_row)
        self.controls.extend([self.runtime_dir, self.browse_runtime_btn, self.open_runtime_btn])

        self.runtime_path_lbl = QLabel("", rt_group)
        self.runtime_path_lbl.setWordWrap(True)
        rt_form.addRow("Resolved path:", self.runtime_path_lbl)

        self.version_combo = ComboBox(rt_group)
        baseline = TTS_RUNTIME_PACKAGES[engine][0].split("==")[-1]
        cached_vers, cached_latest, _ = read_cached_tts_versions(engine)
        self._populate_versions(cached_vers or [baseline], latest_version=cached_latest)
        saved_ver = str(self.s.get(f"reader_speech_{self.key}_runtime_version", "latest") or "latest")
        if self.version_combo.findData(saved_ver) < 0:
            self.version_combo.addItem(saved_ver, userData=saved_ver)
        self.version_combo.setCurrentIndex(max(0, self.version_combo.findData(saved_ver)))
        self.version_combo.currentIndexChanged.connect(self._on_version_changed)
        rt_form.addRow("Package version:", self.version_combo)
        self.controls.append(self.version_combo)

        self.uv_status_lbl = QLabel("", rt_group)
        self.uv_status_lbl.setWordWrap(True)
        rt_form.addRow("uv manager:", self.uv_status_lbl)

        rt_btn_row = QWidget(rt_group)
        rt_btn_lay = QHBoxLayout(rt_btn_row)
        rt_btn_lay.setContentsMargins(0, 0, 0, 0)
        self.install_btn = PushButton("Install runtime with uv", rt_btn_row)
        self.install_btn.clicked.connect(self._install_runtime)
        self.check_update_btn = PushButton("Check for updates", rt_btn_row)
        self.check_update_btn.clicked.connect(lambda _c=False: self.tts.check_updates(self.engine))
        self.uninstall_btn = PushButton("Uninstall runtime", rt_btn_row)
        self.uninstall_btn.clicked.connect(self._uninstall_runtime)
        rt_btn_lay.addWidget(self.install_btn)
        rt_btn_lay.addWidget(self.check_update_btn)
        rt_btn_lay.addWidget(self.uninstall_btn)
        rt_btn_lay.addStretch(1)
        rt_form.addRow(rt_btn_row)
        self.controls.extend([self.install_btn, self.check_update_btn, self.uninstall_btn])
        layout.addWidget(rt_group)

        # Step 2: Models & Voices
        models_group = QGroupBox(
            "Step 2: Model Weights & Voice Pack" if engine == KOKORO_ENGINE else "Step 2: Voice Models",
            self,
        )
        m_lay = QVBoxLayout(models_group)
        m_lay.setSpacing(8)
        mdir_form = QFormLayout()
        self.model_dir = LineEdit(models_group)
        self.model_dir.setText(str(self.s.get(f"reader_speech_{self.key}_model_directory", "") or ""))
        self.model_dir.editingFinished.connect(lambda: self._apply_model_dir_change(self.model_dir.text()))
        self.browse_model_btn = PushButton("Browse…", models_group)
        self.browse_model_btn.clicked.connect(self._browse_model_dir)
        self.open_model_btn = PushButton("Open folder", models_group)
        self.open_model_btn.clicked.connect(self._open_model_dir)
        mdir_row = QWidget(models_group)
        mdir_row_lay = QHBoxLayout(mdir_row)
        mdir_row_lay.setContentsMargins(0, 0, 0, 0)
        mdir_row_lay.addWidget(self.model_dir, 1)
        mdir_row_lay.addWidget(self.browse_model_btn)
        mdir_row_lay.addWidget(self.open_model_btn)
        mdir_form.addRow("Model folder:", mdir_row)
        self.model_path_lbl = QLabel("", models_group)
        self.model_path_lbl.setWordWrap(True)
        mdir_form.addRow("Resolved path:", self.model_path_lbl)
        m_lay.addLayout(mdir_form)
        self.controls.extend([self.model_dir, self.browse_model_btn, self.open_model_btn])

        if engine == KOKORO_ENGINE:
            self._build_kokoro_models_ui(models_group, m_lay)
        else:
            self._build_piper_models_ui(models_group, m_lay)
        layout.addWidget(models_group)

        # Setup Status (Fluent Progress Bar + Download Card + Terminal Console)
        status_group = QGroupBox("Setup status", self)
        st_lay = QVBoxLayout(status_group)
        st_lay.setSpacing(8)
        self.progress_bar = IndeterminateProgressBar(status_group)
        self.progress_bar.hide()
        st_lay.addWidget(self.progress_bar)

        self.download_card = DownloadProgressCard(status_group)
        self.download_card.hide()
        st_lay.addWidget(self.download_card)

        self.status_lbl = QLabel("Idle", status_group)
        self.status_lbl.setWordWrap(True)
        st_lay.addWidget(self.status_lbl)

        self.console = OCRSetupConsole(f"{engine} output", status_group)
        st_lay.addWidget(self.console)

        st_btn_row = QWidget(status_group)
        st_btn_lay = QHBoxLayout(st_btn_row)
        st_btn_lay.setContentsMargins(0, 0, 0, 0)
        self.refresh_btn = PushButton("Refresh status", st_btn_row)
        self.refresh_btn.clicked.connect(lambda _c=False: self.tts.refresh(self.engine))
        self.cancel_btn = PushButton("Cancel", st_btn_row)
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self.tts.cancel)
        st_btn_lay.addWidget(self.refresh_btn)
        st_btn_lay.addWidget(self.cancel_btn)
        st_btn_lay.addStretch(1)
        st_lay.addWidget(st_btn_row)
        layout.addWidget(status_group)

        # Voice & Synthesis Parameters
        synth_group = QGroupBox("Voice & Synthesis Settings", self)
        s_form = QFormLayout(synth_group)
        if engine == KOKORO_ENGINE:
            self._build_kokoro_synth_ui(synth_group, s_form)
        else:
            self._build_piper_synth_ui(synth_group, s_form)

        test_row = QWidget(synth_group)
        test_lay = QHBoxLayout(test_row)
        test_lay.setContentsMargins(0, 0, 0, 0)
        self.reset_btn = PushButton("Reset defaults", test_row)
        self.reset_btn.clicked.connect(self._reset_defaults)
        test_lay.addWidget(self.reset_btn)
        test_lay.addStretch(1)
        s_form.addRow(test_row)
        self.controls.append(self.reset_btn)
        layout.addWidget(synth_group)

        # Connect TTS controller signals
        self.tts.changed.connect(self.refresh_ui)
        self.tts.busy_changed.connect(self._on_busy_changed)
        self.tts.progress.connect(self._on_progress)
        self.tts.download_progress.connect(self._on_download_progress)
        self.tts.operation_finished.connect(self._on_operation_finished)
        self.tts.update_checked.connect(self._on_update_checked)
        self.tts.versions_loaded.connect(self._on_versions_loaded)
        if engine == PIPER_ENGINE:
            self.tts.piper_catalog_loaded.connect(self._on_piper_catalog_loaded)

        self.refresh_ui()
        if self.tts.busy:
            self._on_busy_changed(True)
        self.tts.load_versions(self.engine)
        if engine == PIPER_ENGINE:
            self.tts.load_piper_catalog()

    def _build_kokoro_models_ui(self, parent: QGroupBox, lay: QVBoxLayout) -> None:
        form = QFormLayout()
        self.kokoro_variant_combo = ComboBox(parent)
        for var in KOKORO_MODEL_VARIANTS:
            self.kokoro_variant_combo.addItem(f"{var.label} ({var.size_hint})", userData=var.filename)
        saved_m = str(self.s.get("reader_speech_kokoro_model", "kokoro-v1.0.onnx") or "kokoro-v1.0.onnx")
        self.kokoro_variant_combo.setCurrentIndex(max(0, self.kokoro_variant_combo.findData(saved_m)))
        self.kokoro_variant_combo.currentIndexChanged.connect(self._on_kokoro_variant_changed)
        form.addRow("Model variant:", self.kokoro_variant_combo)
        self.controls.append(self.kokoro_variant_combo)

        self.kokoro_model_status = QLabel("", parent)
        self.kokoro_model_status.setWordWrap(True)
        form.addRow("Downloaded:", self.kokoro_model_status)
        lay.addLayout(form)

        row = QWidget(parent)
        rlay = QHBoxLayout(row)
        rlay.setContentsMargins(0, 0, 0, 0)
        self.kokoro_dl_btn = PushButton("Download selected model + voices", row)
        self.kokoro_dl_btn.clicked.connect(self._download_kokoro)
        self.kokoro_del_btn = PushButton("Delete selected model", row)
        self.kokoro_del_btn.clicked.connect(self._delete_kokoro)
        rlay.addWidget(self.kokoro_dl_btn)
        rlay.addWidget(self.kokoro_del_btn)
        rlay.addStretch(1)
        lay.addWidget(row)
        self.controls.extend([self.kokoro_dl_btn, self.kokoro_del_btn])

    def _build_piper_models_ui(self, parent: QGroupBox, lay: QVBoxLayout) -> None:
        top = QWidget(parent)
        tlay = QHBoxLayout(top)
        tlay.setContentsMargins(0, 0, 0, 0)
        self.piper_search = SearchLineEdit(top)
        self.piper_search.setPlaceholderText("Filter Piper voices by language, speaker, or quality…")
        self.piper_search.setClearButtonEnabled(True)
        self.piper_search.textChanged.connect(lambda _t: self._render_piper_table())
        self.piper_refresh_cat_btn = PushButton("Refresh catalog", top)
        self.piper_refresh_cat_btn.clicked.connect(lambda _c=False: self.tts.load_piper_catalog(force_refresh=True))
        tlay.addWidget(self.piper_search, 1)
        tlay.addWidget(self.piper_refresh_cat_btn)
        lay.addWidget(top)

        self.piper_table = TableWidget(parent)
        self.piper_table.setColumnCount(4)
        self.piper_table.setWordWrap(False)
        self.piper_table.setHorizontalHeaderLabels(["Voice", "Language", "Quality", "Size"])
        self.piper_table.setMinimumHeight(210)
        self.piper_table.setMaximumHeight(280)
        self.piper_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.piper_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        if (vh := self.piper_table.verticalHeader()) is not None:
            vh.setVisible(False)
        if (hh := self.piper_table.horizontalHeader()) is not None:
            hh.setStretchLastSection(False)
            hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
            hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
            hh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
            hh.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.piper_table.itemChanged.connect(self._on_piper_item_changed)
        lay.addWidget(self.piper_table)

        act_row = QWidget(parent)
        alay = QHBoxLayout(act_row)
        alay.setContentsMargins(0, 0, 0, 0)
        self.piper_select_btn = PushButton("Select all", act_row)
        self.piper_select_btn.clicked.connect(self._toggle_piper_selection)
        self.piper_delete_btn = PushButton("Delete selected", act_row)
        self.piper_delete_btn.clicked.connect(self._delete_selected_piper_voices)
        self.piper_dl_btn = PushButton("Download selected", act_row)
        self.piper_dl_btn.clicked.connect(self._download_selected_piper_voices)
        alay.addWidget(self.piper_select_btn)
        alay.addStretch()
        alay.addWidget(self.piper_delete_btn)
        alay.addWidget(self.piper_dl_btn)
        lay.addWidget(act_row)
        self.piper_summary_lbl = QLabel("", parent)
        self.piper_summary_lbl.setWordWrap(True)
        lay.addWidget(self.piper_summary_lbl)
        self.controls.extend([
            self.piper_refresh_cat_btn, self.piper_dl_btn, self.piper_delete_btn, self.piper_select_btn, self.piper_table
        ])

    def _build_kokoro_synth_ui(self, parent: QGroupBox, form: QFormLayout) -> None:
        self.kokoro_voice_combo = ComboBox(parent)
        self._populate_kokoro_voices([])
        self.kokoro_voice_combo.currentIndexChanged.connect(
            lambda: self.s.set("reader_speech_kokoro_voice", str(self.kokoro_voice_combo.currentData() or "af_heart"))
        )
        form.addRow("Default voice:", self.kokoro_voice_combo)

        self.kokoro_lang_combo = ComboBox(parent)
        for code, label in KOKORO_LANGUAGES:
            self.kokoro_lang_combo.addItem(label, userData=code)
        saved_lang = str(self.s.get("reader_speech_kokoro_lang", "auto") or "auto")
        self.kokoro_lang_combo.setCurrentIndex(max(0, self.kokoro_lang_combo.findData(saved_lang)))
        self.kokoro_lang_combo.currentIndexChanged.connect(
            lambda: self.s.set("reader_speech_kokoro_lang", str(self.kokoro_lang_combo.currentData() or "auto"))
        )
        form.addRow("Phonemizer language:", self.kokoro_lang_combo)

        self.kokoro_speed_spin = DoubleSpinBox(parent)
        self.kokoro_speed_spin.setRange(0.5, 2.0)
        self.kokoro_speed_spin.setSingleStep(0.05)
        self.kokoro_speed_spin.setDecimals(2)
        self.kokoro_speed_spin.setSuffix("x")
        self.kokoro_speed_spin.setValue(float(self.s.get("reader_speech_kokoro_speed", 1.0) or 1.0))
        self.kokoro_speed_spin.valueChanged.connect(lambda v: self.s.set("reader_speech_kokoro_speed", float(v)))
        form.addRow("Speaking speed:", self.kokoro_speed_spin)
        self.controls.extend([self.kokoro_voice_combo, self.kokoro_lang_combo, self.kokoro_speed_spin])

    def _build_piper_synth_ui(self, parent: QGroupBox, form: QFormLayout) -> None:
        self.piper_voice_combo = ComboBox(parent)
        self.piper_voice_combo.currentIndexChanged.connect(self._piper_voice_changed)
        form.addRow("Active voice:", self.piper_voice_combo)

        self.piper_length_spin = DoubleSpinBox(parent)
        self.piper_length_spin.setRange(0.5, 2.0)
        self.piper_length_spin.setSingleStep(0.05)
        self.piper_length_spin.setDecimals(2)
        self.piper_length_spin.setToolTip("Lower = faster speech, higher = slower speech (default 1.00).")
        self.piper_length_spin.setValue(float(self.s.get("reader_speech_piper_length_scale", 1.0) or 1.0))
        self.piper_length_spin.valueChanged.connect(lambda v: self.s.set("reader_speech_piper_length_scale", float(v)))
        form.addRow("Length scale (pace):", self.piper_length_spin)

        self.piper_noise_spin = DoubleSpinBox(parent)
        self.piper_noise_spin.setRange(0.0, 1.5)
        self.piper_noise_spin.setSingleStep(0.05)
        self.piper_noise_spin.setDecimals(3)
        self.piper_noise_spin.setToolTip("Generator noise / vocal expressiveness (default 0.667).")
        self.piper_noise_spin.setValue(float(self.s.get("reader_speech_piper_noise_scale", 0.667)))
        self.piper_noise_spin.valueChanged.connect(lambda v: self.s.set("reader_speech_piper_noise_scale", float(v)))
        form.addRow("Noise scale (expressiveness):", self.piper_noise_spin)

        self.piper_noise_w_spin = DoubleSpinBox(parent)
        self.piper_noise_w_spin.setRange(0.0, 1.5)
        self.piper_noise_w_spin.setSingleStep(0.05)
        self.piper_noise_w_spin.setDecimals(2)
        self.piper_noise_w_spin.setToolTip("Phoneme duration variation (default 0.80).")
        self.piper_noise_w_spin.setValue(float(self.s.get("reader_speech_piper_noise_w", 0.8)))
        self.piper_noise_w_spin.valueChanged.connect(lambda v: self.s.set("reader_speech_piper_noise_w", float(v)))
        form.addRow("Phoneme width noise:", self.piper_noise_w_spin)

        self.piper_silence_spin = DoubleSpinBox(parent)
        self.piper_silence_spin.setRange(0.0, 1.5)
        self.piper_silence_spin.setSingleStep(0.05)
        self.piper_silence_spin.setDecimals(2)
        self.piper_silence_spin.setSuffix(" s")
        self.piper_silence_spin.setValue(float(self.s.get("reader_speech_piper_sentence_silence", 0.2)))
        self.piper_silence_spin.valueChanged.connect(
            lambda v: self.s.set("reader_speech_piper_sentence_silence", float(v))
        )
        form.addRow("Sentence pause:", self.piper_silence_spin)

        self.piper_volume_spin = DoubleSpinBox(parent)
        self.piper_volume_spin.setRange(0.2, 2.0)
        self.piper_volume_spin.setSingleStep(0.1)
        self.piper_volume_spin.setDecimals(2)
        self.piper_volume_spin.setValue(float(self.s.get("reader_speech_piper_volume", 1.0) or 1.0))
        self.piper_volume_spin.valueChanged.connect(lambda v: self.s.set("reader_speech_piper_volume", float(v)))
        form.addRow("Volume gain:", self.piper_volume_spin)

        self.piper_speaker_spin = SpinBox(parent)
        self.piper_speaker_spin.setRange(0, 999)
        self.piper_speaker_spin.setToolTip("Speaker index for multi-speaker Piper models (0 for single-speaker).")
        self.piper_speaker_spin.setValue(int(self.s.get("reader_speech_piper_speaker_id", 0) or 0))
        self.piper_speaker_spin.valueChanged.connect(lambda v: self.s.set("reader_speech_piper_speaker_id", int(v)))
        form.addRow("Speaker ID:", self.piper_speaker_spin)

        self.controls.extend(
            [
                self.piper_voice_combo,
                self.piper_length_spin,
                self.piper_noise_spin,
                self.piper_noise_w_spin,
                self.piper_silence_spin,
                self.piper_volume_spin,
                self.piper_speaker_spin,
            ]
        )

    def _piper_voice_changed(self) -> None:
        key = str(self.piper_voice_combo.currentData() or "")
        voices = self.tts.status(PIPER_ENGINE).piper_voices
        count = next((v.num_speakers for v in voices if v.key == key), 1)
        if self.s.get("reader_speech_piper_voice", "") != key:
            self.s.set("reader_speech_piper_voice", key)
        self.piper_speaker_spin.setMaximum(count - 1)
        self.piper_speaker_spin.setEnabled(count > 1 and not self.tts.busy)

    def _populate_versions(self, versions: list[str], *, latest_version: str = "") -> None:
        current = str(
            self.version_combo.currentData() or self.s.get(f"reader_speech_{self.key}_runtime_version", "latest")
        )
        self.version_combo.blockSignals(True)
        self.version_combo.clear()
        latest_label = f"Latest ({latest_version})" if latest_version else "Latest (auto from PyPI)"
        self.version_combo.addItem(latest_label, userData="latest")
        for ver in versions:
            self.version_combo.addItem(ver, userData=ver)
        idx = self.version_combo.findData(current)
        if idx < 0 and current:
            self.version_combo.addItem(current, userData=current)
            idx = self.version_combo.count() - 1
        self.version_combo.setCurrentIndex(max(0, idx))
        self.version_combo.blockSignals(False)

    def _populate_kokoro_voices(self, installed_voices: list[str]) -> None:
        saved = str(self.s.get("reader_speech_kokoro_voice", "af_heart") or "af_heart")
        self.kokoro_voice_combo.blockSignals(True)
        self.kokoro_voice_combo.clear()
        if installed_voices:
            for vid in installed_voices:
                self.kokoro_voice_combo.addItem(format_kokoro_voice_label(vid), userData=vid)
        else:
            for vid, label, _lang in KOKORO_DEFAULT_VOICES:
                self.kokoro_voice_combo.addItem(f"{label} [{vid}]", userData=vid)
        idx = self.kokoro_voice_combo.findData(saved)
        self.kokoro_voice_combo.setCurrentIndex(max(0, idx))
        self.kokoro_voice_combo.blockSignals(False)
        if installed_voices and idx < 0:
            self.s.set("reader_speech_kokoro_voice", installed_voices[0])

    def _update_device_hint(self) -> None:
        if self._selected_device == "cuda":
            self.device_hint.setText(
                "Requires an NVIDIA GPU and driver. Setup includes CUDA and cuDNN libraries (several GB)."
            )
        else:
            self.device_hint.setText("Uses ONNX Runtime on the CPU. No GPU is required.")

    def _select_device(self, device: str, *, persist: bool) -> None:
        self._selected_device = device
        self._update_device_hint()
        if persist:
            self.s.set(f"reader_speech_{self.key}_device", device)
            self.tts.refresh(self.engine)

    def _on_version_changed(self) -> None:
        self.s.set(f"reader_speech_{self.key}_runtime_version", str(self.version_combo.currentData() or "latest"))

    def _on_kokoro_variant_changed(self) -> None:
        self.s.set("reader_speech_kokoro_model", str(self.kokoro_variant_combo.currentData() or "kokoro-v1.0.onnx"))
        self.tts.refresh(self.engine)

    def _browse_runtime_dir(self) -> None:
        start = self.runtime_dir.text().strip() or str(
            tts_runtime_directory(self.engine, "", device=self._selected_device).parent
        )
        picked = QFileDialog.getExistingDirectory(self, f"Select {self.engine} runtime folder", start)
        if picked:
            self._apply_runtime_dir_change(picked)

    def _apply_runtime_dir_change(self, new_raw: str) -> None:
        setting_key = f"reader_speech_{self.key}_runtime_directory"
        new_clean = str(new_raw or "").strip()
        self.s.set(setting_key, new_clean)
        self.runtime_dir.setText(new_clean)
        self.tts.refresh(self.engine)

    def _open_runtime_dir(self) -> None:
        rdir = tts_runtime_directory(self.engine, self.runtime_dir.text().strip(), device=self._selected_device)
        target = rdir if rdir.exists() else rdir.parent
        _open_folder(self, target)

    def _browse_model_dir(self) -> None:
        start = self.model_dir.text().strip() or str(tts_model_directory(self.engine, ""))
        picked = QFileDialog.getExistingDirectory(self, f"Select {self.engine} models folder", start)
        if picked:
            self._apply_model_dir_change(picked)

    def _apply_model_dir_change(self, new_raw: str) -> None:
        setting_key = f"reader_speech_{self.key}_model_directory"
        new_clean = str(new_raw or "").strip()
        self.s.set(setting_key, new_clean)
        self.model_dir.setText(new_clean)
        self.tts.refresh(self.engine)

    def _open_model_dir(self) -> None:
        mdir = tts_model_directory(self.engine, self.model_dir.text().strip())
        _open_folder(self, mdir)

    def _install_runtime(self) -> None:
        allow_uv = False
        if find_uv() is None:
            if self.s.get("uv_mode", "app_only") == "system":
                InfoBar.warning("System uv missing", "Choose app-managed uv in Settings → OCR.", parent=self.window())
                return
            box = MessageBox(
                "Install uv runtime manager?",
                f"{self.engine} uses an isolated Python runtime managed by Astral uv.\n"
                f"Install the app-managed copy of uv in {uv_directory()}?",
                self.window(),
            )
            box.yesButton.setText("Install uv & runtime")
            box.cancelButton.setText("Cancel")
            if not box.exec():
                return
            allow_uv = True
        ver = str(self.version_combo.currentData() or "latest")
        self.console.clear()
        self.console.set_expanded(True)
        self.status_lbl.setText(f"Installing {self.engine} ({ver})…")
        self.tts.install_runtime(self.engine, version=ver, allow_uv_install=allow_uv)

    def _uninstall_runtime(self) -> None:
        box = MessageBox(
            f"Uninstall {self.engine} runtime?",
            f"This removes the isolated uv virtual environment for {self.engine}. Downloaded model files are kept.",
            self.window(),
        )
        box.yesButton.setText("Uninstall")
        box.cancelButton.setText("Cancel")
        if box.exec():
            self.tts.uninstall_runtime(self.engine)

    def _download_kokoro(self) -> None:
        fname = str(self.kokoro_variant_combo.currentData() or "kokoro-v1.0.onnx")
        self.console.set_expanded(True)
        self.status_lbl.setText(f"Downloading {fname} + {KOKORO_VOICES_FILENAME}…")
        self.tts.download_kokoro(fname)

    def _delete_kokoro(self) -> None:
        fname = str(self.kokoro_variant_combo.currentData() or "kokoro-v1.0.onnx")
        box = MessageBox("Delete Kokoro model?", f"Delete {fname} from the model folder?", self.window())
        if box.exec():
            self.tts.delete_kokoro(fname)

    def _render_piper_table(self) -> None:
        if self.engine != PIPER_ENGINE:
            return
        st = self.tts.status(PIPER_ENGINE)
        installed_keys = {v.key for v in st.piper_voices}
        query = self.piper_search.text().strip().lower()
        catalog = {spec.key: spec for spec in self._piper_catalog}
        for v in st.piper_voices:
            # Custom or discontinued voices must remain removable offline.
            catalog.setdefault(v.key, PiperVoiceSpec(v.key, v.key, v.language, v.language, "Local", 0, "", ""))
        rows = [
            spec
            for spec in catalog.values()
            if not query
            or query in spec.key.lower()
            or query in spec.name.lower()
            or query in spec.language_name.lower()
            or query in spec.language_code.lower()
            or query in spec.quality.lower()
        ]
        # Keep installed voices sorted to the top for clarity
        rows.sort(key=lambda s: (0 if s.key in installed_keys else 1, s.language_name.lower(), s.name.lower()))

        self._piper_visible = {s.key for s in rows}
        self.piper_table.blockSignals(True)
        self.piper_table.setRowCount(len(rows))
        for r, spec in enumerate(rows):
            is_inst = spec.key in installed_keys
            name_item = QTableWidgetItem(spec.name)
            name_item.setToolTip(f"{spec.key} · {spec.language_name}")
            name_item.setData(Qt.ItemDataRole.UserRole, spec.key)
            name_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
            name_item.setCheckState(
                Qt.CheckState.Checked if spec.key in self._piper_checked else Qt.CheckState.Unchecked
            )
            self.piper_table.setItem(r, 0, name_item)
            language = QTableWidgetItem(spec.language_name)
            language.setToolTip(spec.language_name)
            self.piper_table.setItem(r, 1, language)
            self.piper_table.setItem(r, 2, QTableWidgetItem(spec.quality))
            self.piper_table.setItem(r, 3, QTableWidgetItem("" if is_inst else f"{spec.size_mb:.0f} MB"))
            if is_inst:
                del_btn = PushButton("Remove", self.piper_table)
                del_btn.setToolTip(f"Delete {spec.key}")
                del_btn.clicked.connect(lambda _c=False, k=spec.key: self._delete_piper_voice(k))
                self.piper_table.setCellWidget(r, 3, del_btn)
            else:
                self.piper_table.removeCellWidget(r, 3)
        self.piper_table.blockSignals(False)
        self._update_piper_actions()

    def _toggle_piper_selection(self) -> None:
        if self._piper_visible <= self._piper_checked:
            self._piper_checked -= self._piper_visible
        else:
            self._piper_checked |= self._piper_visible
        self._render_piper_table()

    def _update_piper_actions(self) -> None:
        visible = self._piper_visible
        checked = self._piper_checked & visible
        installed = {v.key for v in self.tts.status(PIPER_ENGINE).piper_voices}
        missing = [s for s in self._piper_catalog if s.key in checked - installed]
        size = sum(s.size_mb for s in missing)
        self.piper_select_btn.setText("Clear selection" if checked and checked == visible else "Select all")
        self.piper_select_btn.setEnabled(bool(visible) and not self.tts.busy)
        self.piper_delete_btn.setEnabled(bool(checked & installed) and not self.tts.busy)
        self.piper_dl_btn.setEnabled(bool(missing) and not self.tts.busy)
        self.piper_summary_lbl.setText(
            f"Selected {len(checked)} of {len(visible)} shown · {len(checked & installed)} installed"
            f" · {len(missing)} to download (~{size:,.0f} MB)"
        )

    def _on_piper_item_changed(self, item: QTableWidgetItem) -> None:
        if item.column() != 0:
            return
        key = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if not key:
            return
        if item.checkState() == Qt.CheckState.Checked:
            self._piper_checked.add(key)
        else:
            self._piper_checked.discard(key)

        self._update_piper_actions()

    def _confirm_piper(self, action: str, keys: list[str], detail: str) -> bool:
        if not keys:
            return False
        names = "\n".join(keys[:6])
        if len(keys) > 6:
            names += f"\n… and {len(keys) - 6} more"
        dest = tts_model_directory(PIPER_ENGINE, self.s.get("reader_speech_piper_model_directory", ""))
        box = MessageBox(
            f"{action} {len(keys)} Piper voice(s)?", f"{names}\n\n{detail}\n\nFolder: {dest}", self.window()
        )
        box.yesButton.setText(action)
        box.cancelButton.setText("Cancel")
        return bool(box.exec())

    def _download_selected_piper_voices(self) -> None:
        installed = {v.key for v in self.tts.status(PIPER_ENGINE).piper_voices}
        keys = (self._piper_checked & self._piper_visible) - installed
        specs = [s for s in self._piper_catalog if s.key in keys]
        size = sum(s.size_mb for s in specs)
        if not self._confirm_piper("Download", [s.key for s in specs], f"Estimated download: {size:,.0f} MB"):
            return
        self.console.set_expanded(True)
        self.status_lbl.setText(f"Downloading {len(specs)} Piper voice(s)…")
        self.tts.download_piper_voices(specs)

    def _delete_selected_piper_voices(self) -> None:
        checked = self._piper_checked & self._piper_visible
        keys = [v.key for v in self.tts.status(PIPER_ENGINE).piper_voices if v.key in checked]
        if self._confirm_piper("Delete", keys, "Removes each model and its configuration for all books."):
            self.tts.delete_piper_voices(keys)

    def _delete_piper_voice(self, voice_key: str) -> None:
        box = MessageBox("Delete Piper voice?", f"Delete {voice_key} (.onnx and .onnx.json)?", self.window())
        if box.exec():
            self.tts.delete_piper_voice(voice_key)

    def _reset_defaults(self) -> None:
        if not confirm_reset_defaults(self, f"{self.engine} synthesis settings"):
            return
        prefix = f"reader_speech_{self.key}_"
        for k, v in DEFAULTS.items():
            if k.startswith(prefix) and not k.endswith(("_directory", "_version", "_device", "_model")):
                self.s.set(k, v)
        if self.engine == KOKORO_ENGINE:
            self.kokoro_speed_spin.setValue(float(DEFAULTS["reader_speech_kokoro_speed"]))
            self.kokoro_lang_combo.setCurrentIndex(max(0, self.kokoro_lang_combo.findData("auto")))
            self.kokoro_voice_combo.setCurrentIndex(max(0, self.kokoro_voice_combo.findData("af_heart")))
        else:
            self.piper_length_spin.setValue(float(DEFAULTS["reader_speech_piper_length_scale"]))
            self.piper_noise_spin.setValue(float(DEFAULTS["reader_speech_piper_noise_scale"]))
            self.piper_noise_w_spin.setValue(float(DEFAULTS["reader_speech_piper_noise_w"]))
            self.piper_silence_spin.setValue(float(DEFAULTS["reader_speech_piper_sentence_silence"]))
            self.piper_volume_spin.setValue(float(DEFAULTS["reader_speech_piper_volume"]))
            self.piper_speaker_spin.setValue(int(DEFAULTS["reader_speech_piper_speaker_id"]))
        self.tts.refresh(self.engine)

    def _on_busy_changed(self, busy: bool) -> None:
        active_here = busy and self.tts.active_engine in (self.engine, "uv")
        for w in self.controls:
            w.setEnabled(not busy)
        self.cancel_btn.setEnabled(active_here and self.tts.active_action.startswith(("download", "install")))
        if active_here:
            if not self.download_card.isVisible():
                self.progress_bar.show()
                self.progress_bar.start()
        else:
            self.progress_bar.stop()
            self.progress_bar.hide()
            self.download_card.hide()

    def _on_progress(self, engine: str, line: str) -> None:
        if engine not in (self.engine, "uv"):
            return
        self.console.append_line(line)
        self.status_lbl.setText(line)

    def _on_download_progress(self, engine: str, dp: object) -> None:
        if engine != self.engine or not isinstance(dp, DownloadProgress):
            return
        self.progress_bar.stop()
        self.progress_bar.hide()
        self.download_card.show()
        self.download_card.show_download(dp.detail, dp.completed, dp.total, dp.speed_bps, unit=dp.unit)

    def _on_operation_finished(self, engine: str, action: str, error: str) -> None:
        if engine not in (self.engine, "uv"):
            return
        self.download_card.hide()
        if "cancelled" in error.lower():
            self.status_lbl.setText("Setup cancelled.")
            self.console.append_line(error)
        elif error:
            self.status_lbl.setText(f"Failed ({action}): {error}")
            self.console.append_line(f"ERROR: {error}")
            self.console.set_expanded(True)
            InfoBar.error(self.engine, error, parent=self.window(), position=InfoBarPosition.TOP)
        else:
            self.status_lbl.setText(f"Completed: {action.replace('_', ' ')}")
            if action in ("install_runtime", "download_model", "download_voice", "delete_voice"):
                self._piper_checked.clear()
                InfoBar.success(
                    self.engine,
                    f"{action.replace('_', ' ').title()} finished.",
                    parent=self.window(),
                    position=InfoBarPosition.TOP,
                )
        self.refresh_ui()

    def _on_update_checked(self, engine: str, info: dict[str, Any]) -> None:
        if engine != self.engine:
            return
        installed = str(info.get("installed") or "")
        latest = str(info.get("latest") or "")
        if not latest:
            msg = "Could not check PyPI. Check your connection and retry."
        elif info.get("update_available"):
            msg = f"Update available: {installed} → {latest}"
            InfoBar.info(self.engine, msg, parent=self.window(), position=InfoBarPosition.TOP)
        elif installed:
            msg = f"Up to date ({installed})."
            InfoBar.success(self.engine, msg, parent=self.window(), position=InfoBarPosition.TOP)
        else:
            msg = f"Latest PyPI release: {latest or 'unknown'} (runtime not installed)."
        self.status_lbl.setText(msg)

    def _on_versions_loaded(self, engine: str, versions: list[str], latest: str) -> None:
        if engine == self.engine and versions:
            self._populate_versions(versions, latest_version=latest)

    def _on_piper_catalog_loaded(self, specs: list[PiperVoiceSpec]) -> None:
        if specs:
            self._piper_catalog = specs
            self._render_piper_table()

    def refresh_ui(self) -> None:
        st: TTSEngineStatus = self.tts.status(self.engine)
        if st.runtime_ready:
            ver_txt = f" v{st.installed_version}" if st.installed_version else ""
            dev_txt = f" ({st.installed_device.upper()})" if st.installed_device else ""
            self.runtime_status.setText(f"Installed{ver_txt}{dev_txt}")
            self.install_btn.setText("Repair / update with uv")
        elif st.runtime_owned:
            self.runtime_status.setText("Incomplete installation")
            self.install_btn.setText("Repair with uv")
        elif not st.runtime_dir:
            self.runtime_status.setText("Checking runtime…")
        else:
            self.runtime_status.setText("Not installed")
            self.install_btn.setText("Install runtime with uv")
        self.uninstall_btn.setEnabled(st.runtime_owned and not self.tts.busy)
        self.runtime_providers_lbl.setText(", ".join(st.providers) if st.providers else "—")
        self.runtime_path_lbl.setText(st.runtime_dir)
        self.model_path_lbl.setText(st.model_dir)
        uv_path = find_uv()
        if uv_path:
            source = "App-managed" if uv_path == find_app_uv() else "System PATH"
            self.uv_status_lbl.setText(f"{source} · {uv_path}")
        elif self.s.get("uv_mode", "app_only") == "system":
            self.uv_status_lbl.setText("System uv not found on PATH")
        else:
            self.uv_status_lbl.setText(f"Not installed · App-managed folder: {uv_directory()}")
        self.runtime_dir.setPlaceholderText(str(tts_runtime_directory(self.engine).parent))
        self.model_dir.setPlaceholderText(str(tts_model_directory(self.engine)))

        models_ok = st.kokoro_ready if self.engine == KOKORO_ENGINE else st.piper_ready
        self.flow_banner.set_steps(
            [
                ("Runtime", st.installed_version or "Install with uv", "done" if st.runtime_ready else "active"),
                ("Voice files", "Installed" if models_ok else "Download a model", "done" if models_ok else "active"),
                (
                    "Preview",
                    "Test voice" if st.fully_ready else "Waiting for setup",
                    "active" if st.fully_ready else "pending",
                ),
            ]
        )

        if self.engine == KOKORO_ENGINE:
            models_txt = ", ".join(st.kokoro_models) if st.kokoro_models else "None"
            voices_txt = (
                f"{len(st.kokoro_voices)} voices ({KOKORO_VOICES_FILENAME})"
                if st.kokoro_voices
                else "Voice pack not downloaded"
            )
            self.kokoro_model_status.setText(f"Weights: {models_txt} · Voices: {voices_txt}")
            self._populate_kokoro_voices(st.kokoro_voices)
            sel_m = str(self.kokoro_variant_combo.currentData() or "kokoro-v1.0.onnx")
            self.kokoro_del_btn.setEnabled((sel_m in st.kokoro_models) and not self.tts.busy)
        else:
            self._render_piper_table()
            saved_pv = str(self.s.get("reader_speech_piper_voice", "") or "")
            self.piper_voice_combo.blockSignals(True)
            self.piper_voice_combo.clear()
            if st.piper_voices:
                for pv in st.piper_voices:
                    self.piper_voice_combo.addItem(f"{pv.key} ({pv.language} · {pv.sample_rate} Hz)", userData=pv.key)
                idx = self.piper_voice_combo.findData(saved_pv)
                self.piper_voice_combo.setCurrentIndex(max(0, idx))
                if idx < 0:
                    self.s.set("reader_speech_piper_voice", st.piper_voices[0].key)
            else:
                if st.model_dir and saved_pv:
                    self.s.set("reader_speech_piper_voice", "")
                self.piper_voice_combo.addItem("No Piper voices downloaded yet", userData="")
            self.piper_voice_combo.blockSignals(False)
            if st.piper_voices:
                self._piper_voice_changed()
            else:
                self.piper_speaker_spin.setEnabled(False)


class SystemSpeechSettings(QWidget):
    """Built-in Qt system speech & OS local WAV settings."""

    def __init__(self, settings: Any, preview: SpeechPreview, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.s = settings
        self.preview = preview
        self.voices: list[tuple[str, str]] = []
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        grp = SettingsCardGroup("Built-in System & Qt Speech", self)
        self.voice_combo = ComboBox(grp)
        self.voice_combo.currentIndexChanged.connect(self._voice_changed)
        self.refresh_voices = PushButton(load_qta_icon("mdi6.refresh"), "Refresh voices", grp)
        self.refresh_voices.clicked.connect(self._reload_voices)
        self.language_card = WidgetSettingCard(
            load_qta_icon("mdi6.translate"), "Installed speech languages", "Checking voices…", self.refresh_voices, grp
        )
        grp.addSettingCard(self.language_card)
        grp.addSettingCard(
            WidgetSettingCard(
                load_qta_icon("mdi6.account-tie-voice"),
                "System voice",
                "Automatic matches the sample or reading language. A specific voice limits previews to its language.",
                self.voice_combo,
                grp,
            )
        )

        self.pitch_combo = ComboBox(grp)
        for idx, label in enumerate(("Lower", "Natural", "Higher")):
            self.pitch_combo.addItem(label, userData=idx)
        self.pitch_combo.setCurrentIndex(max(0, min(2, int(self.s.get("reader_speech_pitch", 1)))))
        self.pitch_combo.currentIndexChanged.connect(
            lambda: self.s.set("reader_speech_pitch", self.pitch_combo.currentIndex())
        )
        grp.addSettingCard(
            WidgetSettingCard(
                load_qta_icon("mdi6.tune-vertical"),
                "Voice pitch (Qt speech)",
                "Adjusts pitch for play-only Qt system voices.",
                self.pitch_combo,
                grp,
            )
        )

        self.speed_combo = ComboBox(grp)
        for idx, label in enumerate(
            ("Slower (0.5x)", "Slow (0.75x)", "Normal (1.0x)", "Fast (1.25x)", "Faster (1.5x)")
        ):
            self.speed_combo.addItem(label, userData=idx)
        self.speed_combo.setCurrentIndex(max(0, min(4, int(self.s.get("reader_speech_speed", 2)))))
        self.speed_combo.currentIndexChanged.connect(
            lambda: self.s.set("reader_speech_speed", self.speed_combo.currentIndex())
        )
        grp.addSettingCard(
            WidgetSettingCard(
                load_qta_icon("mdi6.speedometer"),
                "Default playback speed",
                "Initial playback rate shown in the Reader's Read Aloud toolbar.",
                self.speed_combo,
                grp,
            )
        )
        lay.addWidget(grp)
        lay.addStretch(1)
        self._reload_voices()

    def _voice_changed(self) -> None:
        self.s.set("reader_speech_voice", str(self.voice_combo.currentData() or ""))
        self.preview.set_system_voices(self.voices)

    def _local_ready(self, result: object, error: str) -> None:
        if self.s.get("reader_speech_service") == "local":
            self._set_voices(result if isinstance(result, list) and not error else [])

    def _set_voices(self, voices: list[tuple[str, str]]) -> None:
        service = self.s.get("reader_speech_service", "")
        neural = service in ("kokoro", "piper")
        self.voices = sorted(set(voices))
        self.refresh_voices.setEnabled(True)
        self.voice_combo.blockSignals(True)
        self.voice_combo.clear()
        self.voice_combo.addItem("Automatic · match language", userData="")
        for lang, voice in self.voices:
            self.voice_combo.addItem(f"{voice} · {lang}", userData=f"{lang}|{voice}")
        saved = self.s.get("reader_speech_voice", "") if not neural else ""
        idx = self.voice_combo.findData(saved)
        self.voice_combo.setCurrentIndex(max(0, idx))
        self.voice_combo.blockSignals(False)
        if saved and idx < 0 and voices:
            self.s.set("reader_speech_voice", "")
        self.voice_combo.setEnabled(bool(voices) and not neural)
        self.pitch_combo.setEnabled(service != "local" and not neural and bool(voices))
        names = sorted({QLocale.languageToString(QLocale(code).language()) for code, _ in voices})
        if names:
            detail = ", ".join(names) + ". Install more speech languages in your OS, then refresh."
        else:
            detail = "No voices found. Install a system speech language or choose another speech service."
        self.language_card.setContent(detail)
        self.preview.set_system_voices(self.voices)

    def _reload_voices(self) -> None:
        service = str(self.s.get("reader_speech_service", "") or "")
        if service == "local":
            from screen_translate.ui.windows.reader_window import _ReaderTask

            self._set_voices([])
            self.language_card.setContent("Checking local voices…")
            self.refresh_voices.setEnabled(False)
            task = _ReaderTask(local_voices)
            task.setAutoDelete(True)
            task.signals.finished.connect(self._local_ready)
            QThreadPool.globalInstance().start(task)
            return

        voices: list[tuple[str, str]] = []
        if _QTextToSpeech is not None:
            try:
                if service in ("kokoro", "piper"):
                    service = ""
                speaker = _QTextToSpeech(service) if service else _QTextToSpeech()
                # Qt lists voices only for the current locale on Windows.
                for locale in speaker.availableLocales():
                    speaker.setLocale(locale)
                    voices.extend((v.locale().bcp47Name(), v.name()) for v in speaker.availableVoices())
            except RuntimeError:
                voices = []
        self._set_voices(voices)


class TTSSettingsPage(QWidget):
    """Full Reader Text-to-Speech settings hub (reused in Reader Settings sidebar and Onboarding)."""

    def __init__(
        self,
        settings: Any,
        tts: TTSController,
        parent: QWidget | None = None,
        *,
        onboarding_mode: bool = False,
    ) -> None:
        super().__init__(parent)
        self.s = settings
        self.tts = tts
        self.setObjectName("ReaderTTSSettings")
        StyleSheet.SETTINGS_DIALOG.apply(self)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)

        if onboarding_mode:
            root.addWidget(
                InfoBannerCard(
                    "Optional — Reader Read Aloud TTS",
                    "<b>This step is completely optional and only applies to the Reader feature.</b><br>"
                    "Use installed system voices or download <b>Kokoro-ONNX</b> or <b>Piper-TTS</b> "
                    "for local speech. Skip this step to configure it later in "
                    "<i>Reader → Settings → Text-to-Speech</i>.",
                    self,
                    icon_name="mdi6.volume-high",
                )
            )

        # Top Overview / Active Engine card
        top_grp = SettingsCardGroup("Active Reader TTS Engine", self)
        self.active_engine_combo = ComboBox(top_grp)
        self.active_engine_combo.currentIndexChanged.connect(self._on_active_engine_changed)
        top_grp.addSettingCard(
            WidgetSettingCard(
                load_qta_icon("mdi6.volume-high"),
                "Active speech service",
                "Engine used by the Reader's Read Aloud toolbar (built-in system speech or isolated neural TTS).",
                self.active_engine_combo,
                top_grp,
            )
        )

        if not onboarding_mode:
            self.volume_spin = SpinBox(top_grp)
            self.volume_spin.setRange(0, 100)
            self.volume_spin.setSuffix("%")
            self.volume_spin.setValue(int(self.s.get("reader_speech_volume", 100)))
            self.volume_spin.valueChanged.connect(lambda value: self.s.set("reader_speech_volume", value))
            top_grp.addSettingCard(
                WidgetSettingCard(
                    load_qta_icon("mdi6.volume-high"),
                    "Default playback volume",
                    "Applies to previews and books without a saved volume.",
                    self.volume_spin,
                    top_grp,
                )
            )
            self.cache_chk = make_switch_setting_card(
                icon=load_qta_icon("mdi6.cached"),
                title="Cache neural speech locally",
                content="Reuse previously rendered WAV sentences so re-reading chapters is instant.",
                checked=bool(self.s.get("reader_speech_cache_enabled", True)),
                on_changed=lambda c: self.s.set("reader_speech_cache_enabled", bool(c)),
                parent=top_grp,
            )
            top_grp.addSettingCard(self.cache_chk)

            self.timeout_spin = SpinBox(top_grp)
            self.timeout_spin.setRange(10, 300)
            self.timeout_spin.setSuffix(" s")
            self.timeout_spin.setValue(int(self.s.get("reader_speech_timeout", 60) or 60))
            self.timeout_spin.valueChanged.connect(lambda v: self.s.set("reader_speech_timeout", int(v)))
            top_grp.addSettingCard(
                WidgetSettingCard(
                    load_qta_icon("mdi6.timer-outline"),
                    "Synthesis timeout",
                    "Maximum time to wait for a neural TTS worker to render a sentence.",
                    self.timeout_spin,
                    top_grp,
                )
            )

            cache_row = QWidget(top_grp)
            clay = QHBoxLayout(cache_row)
            clay.setContentsMargins(0, 0, 0, 0)
            clay.setSpacing(6)
            self.cache_lbl = QLabel("", cache_row)
            self.clear_cache_btn = PushButton("Clear cache", cache_row)
            self.clear_cache_btn.clicked.connect(self._clear_cache)
            self.open_cache_btn = ToolButton(load_qta_icon("mdi6.folder-open-outline"), cache_row)
            self.open_cache_btn.setToolTip("Open speech cache folder")
            self.open_cache_btn.clicked.connect(self._open_cache_dir)
            clay.addWidget(self.cache_lbl)
            clay.addWidget(self.clear_cache_btn)
            clay.addWidget(self.open_cache_btn)
            top_grp.addSettingCard(
                WidgetSettingCard(
                    load_qta_icon("mdi6.folder-music-outline"),
                    "Saved speech audio cache",
                    "Cached WAV files stored under your managed Reader folder.",
                    cache_row,
                    top_grp,
                )
            )
        root.addWidget(top_grp)

        # Engine setup tabs (mirroring OCR settings page)
        self.engine_tabs = ScrollableSegmentedWidget(self)
        self.engine_stack = CurrentPageStackedWidget(self)
        self._tabs_built: dict[str, QWidget] = {}

        tab_specs = [
            ("system", "System & Qt Speech"),
            ("kokoro", "Kokoro-ONNX"),
            ("piper", "Piper-TTS"),
        ]
        for route, label in tab_specs:
            placeholder = QWidget(self.engine_stack)
            self.engine_stack.addWidget(placeholder)
            self._tabs_built[route] = placeholder
            self.engine_tabs.addItem(route, label, lambda _c=False, r=route: self.select_tab(r))

        root.addWidget(self.engine_tabs)
        self.preview = SpeechPreview(self.s, self.tts, self)
        root.addWidget(self.preview)
        root.addWidget(self.engine_stack)
        root.addStretch(1)

        self._tab_routes = [r for r, _ in tab_specs]
        self.tts.changed.connect(self._refresh_overview)
        self._refresh_overview()
        current = str(self.active_engine_combo.currentData() or "")
        self.select_tab(current if current in self._tab_routes else "system")

    def showEvent(self, event: QShowEvent | None) -> None:
        super().showEvent(event)
        self.tts.refresh()

    def select_tab(self, route: str) -> None:
        if route not in self._tab_routes:
            return
        idx = self._tab_routes.index(route)
        current_w = self.engine_stack.widget(idx)
        if current_w is not None and type(current_w) is QWidget:
            if route == "system":
                real: QWidget = SystemSpeechSettings(self.s, self.preview, self.engine_stack)
            elif route == "kokoro":
                real = NeuralTTSSettings(self.s, self.tts, KOKORO_ENGINE, self.engine_stack)
                real.kokoro_voice_combo.currentIndexChanged.connect(self.preview.match_kokoro_sample)
            else:
                real = NeuralTTSSettings(self.s, self.tts, PIPER_ENGINE, self.engine_stack)
            self.engine_stack.removeWidget(current_w)
            current_w.deleteLater()
            self.engine_stack.insertWidget(idx, real)
            self._tabs_built[route] = real
        self.preview.select_method(route)
        self.engine_stack.setCurrentIndex(idx)
        self.engine_tabs.setCurrentItem(route)

    def _speech_cache_dir(self) -> Path:
        return resolve_reader_root(self.s) / "speech"

    def _refresh_overview(self) -> None:
        kokoro_st = self.tts.status(KOKORO_ENGINE)
        piper_st = self.tts.status(PIPER_ENGINE)
        cur = str(self.s.get("reader_speech_service", "") or "")
        self.active_engine_combo.blockSignals(True)
        self.active_engine_combo.clear()
        self.active_engine_combo.addItem("Automatic · Qt system speech", userData="")
        self.active_engine_combo.addItem(f"OS Local WAV ({local_service()})", userData="local")
        k_tag = "Ready" if kokoro_st.fully_ready else ("Runtime only" if kokoro_st.runtime_ready else "Not installed")
        p_tag = "Ready" if piper_st.fully_ready else ("Runtime only" if piper_st.runtime_ready else "Not installed")
        self.active_engine_combo.addItem(f"Kokoro-ONNX · Neural ({k_tag})", userData="kokoro")
        self.active_engine_combo.addItem(f"Piper-TTS · Neural ({p_tag})", userData="piper")
        for eng in _qt_available_engines():
            self.active_engine_combo.addItem(_QT_ENGINE_LABELS.get(eng, eng), userData=eng)
        idx = self.active_engine_combo.findData(cur)
        self.active_engine_combo.setCurrentIndex(max(0, idx))
        self.active_engine_combo.blockSignals(False)

        if hasattr(self, "cache_lbl"):
            self._measure_cache()

    def _measure_cache(self, clear: bool = False) -> None:
        from screen_translate.ui.windows.reader_window import _ReaderTask

        self.clear_cache_btn.setEnabled(False)
        folder = self._speech_cache_dir()
        task = _ReaderTask(lambda: audio_usage(folder, clear=clear))
        task.setAutoDelete(True)
        task.signals.finished.connect(self._cache_measured)
        QThreadPool.globalInstance().start(task)

    def _cache_measured(self, result: object, error: str) -> None:
        if error or not isinstance(result, tuple):
            self.cache_lbl.setText("Storage unavailable or in use")
            return
        total_bytes, count = result
        self.cache_lbl.setText(f"{count} clips · {_format_bytes(total_bytes)}")
        self.clear_cache_btn.setEnabled(count > 0)

    def _on_active_engine_changed(self) -> None:
        srv = str(self.active_engine_combo.currentData() or "")
        old = self.s.get("reader_speech_service", "")
        self.s.set("reader_speech_service", srv)
        if old != srv and srv not in ("kokoro", "piper"):
            self.s.set("reader_speech_voice", "")
        system = self._tabs_built.get("system")
        if isinstance(system, SystemSpeechSettings):
            system._reload_voices()
        self.select_tab(srv if srv in ("kokoro", "piper") else "system")

    def _clear_cache(self) -> None:
        if MessageBox("Clear saved audio?", "Remove all cached Reader speech clips?", self.window()).exec():
            self._measure_cache(clear=True)

    def _open_cache_dir(self) -> None:
        folder = self._speech_cache_dir()
        _open_folder(self, folder)
