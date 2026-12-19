"""Reusable model-management settings for PaddleOCR and EasyOCR."""

from __future__ import annotations

import sys
from functools import lru_cache
from pathlib import Path
from typing import Any

import pycountry
from PyQt6.QtCore import Qt, QTimer, QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CheckBox,
    ComboBox,
    DoubleSpinBox,
    HyperlinkLabel,
    IndeterminateProgressBar,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    MessageBox,
    PushButton,
    SegmentedWidget,
    SpinBox,
    ToolButton,
)

from screen_translate.config.settings import DEFAULTS
from screen_translate.core.ocr.catalog import (
    RUNTIME_PACKAGES,
    PaddleModelSpec,
    engine_key,
    is_native_paddle_model,
    language_codes,
    paddle_model_names,
    paddle_model_spec,
    paddle_recognition_models,
    read_cached_versions,
)
from screen_translate.core.ocr.model_catalog import (
    OCRModelSpec,
    easyocr_model_languages,
    easyocr_model_names,
    easyocr_standard_recognizers,
    ocr_spec_to_paddle_spec,
)
from screen_translate.core.ocr.neural import is_gpu_device, runtime_directory
from screen_translate.core.ocr.uv_runtime import find_uv, uv_directory
from screen_translate.ui.pages.settings.translation_sections.shared import (
    confirm_directory_move,
    directory_has_content,
    move_directory_contents,
    paths_equivalent,
)
from screen_translate.ui.widgets import (
    InfoBannerCard,
    OCRModelInfoCard,
    OCRModelSelectorWidget,
    OCRSetupConsole,
    OCRSetupFlowBanner,
    OCRSystemRequirementsCard,
    load_qta_icon,
)
from screen_translate.ui.widgets.ocr_download_progress import OCRDownloadProgressCard
from screen_translate.ui.widgets.ocr_preprocessing import OCRPreprocessingCard
from screen_translate.ui.widgets.smooth_scroll import attach_wheel_scroller

from .common import Debouncer, confirm_reset_defaults


@lru_cache(maxsize=512)
def ocr_language_label(code: str) -> str:
    aliases = {
        "ch": "Chinese (Simplified)",
        "ch_sim": "Chinese (Simplified)",
        "chinese_cht": "Chinese (Traditional)",
        "ch_tra": "Chinese (Traditional)",
        "japan": "Japanese",
        "korean": "Korean",
        "rs_latin": "Serbian (Latin)",
        "rs_cyrillic": "Serbian (Cyrillic)",
        "tjk": "Tajik",
    }
    language = pycountry.languages.get(alpha_2=code) or pycountry.languages.get(alpha_3=code)
    return aliases.get(code, str(language.name) if language else code)


class NeuralOCRSettings(QWidget):
    def __init__(self, dialog: Any, engine: str) -> None:
        super().__init__()
        self.dialog, self.engine, self.key = dialog, engine, engine_key(engine)
        self.service = dialog.controller.ocr
        self.controls: list[QWidget] = []
        self._language_table_render_key: tuple[object, ...] | None = None
        self._checked_languages: set[str] = set()
        self._downloaded_languages: set[str] = set()
        self._language_download_ready = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        best_for = (
            "<b>Best for:</b> High-speed, high-accuracy <b>multilingual scene text and complex layouts</b> "
            "(Chinese, Japanese, Korean, English, and 80+ languages) with lightweight <b>Mobile</b> or "
            "higher-accuracy <b>Server</b> models on CPU or GPU."
            if engine == "PaddleOCR"
            else "<b>Best for:</b> Ready-to-use <b>PyTorch OCR across 80+ languages &amp; scripts</b> "
            "(Latin, Chinese, Arabic, Devanagari, Cyrillic, Japanese, Korean, etc.) using <b>CRAFT</b> "
            "text detection for natural scene text on CPU or CUDA GPU."
        )
        layout.addWidget(
            InfoBannerCard(
                engine,
                f"{best_for}<br>"
                "Install the runtime once, then download models for the languages you need. "
                "With source language <b>Auto</b>, OCR uses the language selected below.",
                self,
                icon_name="mdi6.text-recognition",
            )
        )
        self.flow_banner = OCRSetupFlowBanner(self)
        layout.addWidget(self.flow_banner)
        if engine == "PaddleOCR":
            self.requirements_card = OCRSystemRequirementsCard(
                "Lightweight-Moderate · Mobile (4.7 MB text detection) or Server (84.3 MB text detection)",
                parent=self,
                sections=[
                    (
                        "Mobile Variant (Fast & CPU-Friendly — Default)",
                        [
                            ("OS", "Windows / macOS / Linux (64-bit)", "Windows / Linux / macOS (64-bit)"),
                            ("CPU", "2-core 64-bit CPU", "4+ core CPU (~58 ms per image on CPU)"),
                            ("RAM", "2 GB free", "4 GB+ free"),
                            ("GPU / VRAM", "Not required (runs fast on CPU)", "Optional NVIDIA CUDA GPU (~11 ms per image)"),
                            ("Storage", "~1.5-2 GB (uv runtime + 4.7 MB detection model)", "~2.5 GB (multiple language packs)"),
                        ],
                    ),
                    (
                        "Server Variant (Higher Accuracy)",
                        [
                            ("OS", "Windows / macOS / Linux (64-bit)", "Windows / Linux (64-bit)"),
                            ("CPU", "4-core CPU (~383 ms per image on CPU)", "6+ core CPU"),
                            ("RAM", "4 GB free", "8 GB+ free"),
                            ("GPU / VRAM", "Optional (slower on CPU)", "NVIDIA CUDA GPU with 4+ GB VRAM (~90 ms per image)"),
                            ("Storage", "~2-2.5 GB (uv runtime + 84.3 MB detection model)", "~3 GB (multiple language packs)"),
                        ],
                    ),
                ],
                sources=[
                    ("PaddleOCR OCR Docs", "https://www.paddleocr.ai/main/en/version3.x/pipeline_usage/OCR.html"),
                    ("Installation Docs", "https://www.paddleocr.ai/main/en/version3.x/installation.html"),
                    ("About uv", "https://docs.astral.sh/uv/getting-started/installation/"),
                ],
            )
        else:
            self.requirements_card = OCRSystemRequirementsCard(
                "Moderate · PyTorch (CRAFT + CRNN) · GPU recommended, CPU supported",
                [
                    ("OS", "Windows / macOS / Linux (64-bit)", "Windows / Linux / macOS (64-bit)"),
                    ("CPU", "4-core CPU (CPU mode, slower)", "Modern multi-core CPU"),
                    ("RAM", "4 GB free", "8 GB+ free"),
                    ("GPU / VRAM", "None (CPU fallback works)", "NVIDIA CUDA GPU (4+ GB VRAM) or Apple Silicon MPS"),
                    ("Storage", "~2.5-3.5 GB (PyTorch uv runtime + models)", "~4 GB+ (CUDA PyTorch + multiple languages)"),
                ],
                self,
                sources=[
                    ("EasyOCR GitHub", "https://github.com/JaidedAI/EasyOCR"),
                    ("Model Hub", "https://www.jaided.ai/easyocr/modelhub"),
                    ("About uv", "https://docs.astral.sh/uv/getting-started/installation/"),
                ],
            )
        layout.addWidget(self.requirements_card)

        # Compute device selection sits BEFORE Step 1: Runtime because CPU vs GPU
        # requires a different runtime package build (paddlepaddle vs paddlepaddle-gpu,
        # CPU PyTorch vs CUDA PyTorch).
        self._gpu_device = (
            "mps"
            if engine == "EasyOCR" and sys.platform == "darwin"
            else ("cuda" if engine == "EasyOCR" else "gpu:0")
        )
        self._gpu_label = "GPU (MPS)" if self._gpu_device == "mps" else "GPU (CUDA)"
        self.device_group = QGroupBox("Compute Device", self)
        device_layout = QVBoxLayout(self.device_group)
        device_layout.setSpacing(6)
        self.device_tabs = SegmentedWidget(self.device_group)
        self.device_tabs.setObjectName(f"{self.key}_device_tabs")
        self.device_tabs.addItem(
            routeKey="cpu",
            text="CPU",
            onClick=lambda _checked=False: self._select_device("cpu", persist=True),
        )
        self.device_tabs.addItem(
            routeKey=self._gpu_device,
            text=self._gpu_label,
            onClick=lambda _checked=False, dev=self._gpu_device: self._select_device(dev, persist=True),
        )
        device_layout.addWidget(self.device_tabs)
        self.device_hint = QLabel(self.device_group)
        self.device_hint.setWordWrap(True)
        device_layout.addWidget(self.device_hint)
        saved_device = str(dialog.s.get(f"{self.key}_device", "cpu")).strip() or "cpu"
        self._selected_device = self._gpu_device if is_gpu_device(saved_device) else "cpu"
        self.device_tabs.setCurrentItem(self._selected_device)
        self._update_device_hint()
        self.controls.append(self.device_tabs)
        layout.addWidget(self.device_group)

        runtime_group = QGroupBox("Step 1: Runtime", self)
        runtime_form = QFormLayout(runtime_group)
        self.runtime_status = QLabel("Checking runtime…", runtime_group)
        self.runtime_status.setWordWrap(True)
        runtime_form.addRow("Status:", self.runtime_status)
        self.runtime_device_mismatch = QLabel("", runtime_group)
        self.runtime_device_mismatch.setWordWrap(True)
        self.runtime_device_mismatch.setStyleSheet("color: #f59e0b; font-weight: 600;")
        self.runtime_device_mismatch.hide()
        runtime_form.addRow(self.runtime_device_mismatch)

        self.runtime_dir = LineEdit(runtime_group)
        self.runtime_dir.setObjectName(f"{self.key}_runtime_directory")
        self.runtime_dir.setText(str(dialog.s.get(f"{self.key}_runtime_directory", "")))
        self.runtime_dir.setPlaceholderText("Follows app-managed uv location (or default app data)")
        self.runtime_dir.editingFinished.connect(lambda: self.apply_runtime_directory_change(self.runtime_dir.text()))
        self.browse_runtime = PushButton("Browse…", runtime_group)
        self.browse_runtime.clicked.connect(self.browse_runtime_folder)
        self.open_runtime = PushButton("Open folder", runtime_group)
        self.open_runtime.clicked.connect(self.open_runtime_folder)
        runtime_row = QWidget(runtime_group)
        runtime_row_layout = QHBoxLayout(runtime_row)
        runtime_row_layout.setContentsMargins(0, 0, 0, 0)
        runtime_row_layout.addWidget(self.runtime_dir, 1)
        runtime_row_layout.addWidget(self.browse_runtime)
        runtime_row_layout.addWidget(self.open_runtime)
        runtime_form.addRow("Runtime directory:", runtime_row)
        self.controls.extend([self.runtime_dir, self.browse_runtime, self.open_runtime])
        self.runtime_path_label = QLabel(runtime_group)
        self.runtime_path_label.setWordWrap(True)
        runtime_form.addRow("Location:", self.runtime_path_label)

        self.version = ComboBox(runtime_group)
        self.version.setObjectName(f"{self.key}_runtime_version")
        baseline = RUNTIME_PACKAGES[engine][0].split("==")[1]
        cached_versions, cached_latest, _ = read_cached_versions(engine)
        self._populate_versions(cached_versions or [baseline], latest_version=cached_latest)
        saved_version = str(dialog.s.get(f"{self.key}_runtime_version", "latest") or "latest")
        if self.version.findData(saved_version) < 0:
            self.version.addItem(saved_version, userData=saved_version)
        self.version.setCurrentIndex(max(0, self.version.findData(saved_version)))
        self.version.currentIndexChanged.connect(self._on_version_changed)
        runtime_form.addRow("Version:", self.version)
        self.controls.append(self.version)

        runtime_buttons = QWidget(runtime_group)
        runtime_btn_layout = QHBoxLayout(runtime_buttons)
        runtime_btn_layout.setContentsMargins(0, 0, 0, 0)
        self.install = PushButton("Install runtime with uv", runtime_buttons)
        self.check_updates = PushButton("Check for updates", runtime_buttons)
        self.uninstall = PushButton("Uninstall runtime", runtime_buttons)
        self.install.clicked.connect(self.install_runtime)
        self.check_updates.clicked.connect(lambda: self.service.check_updates(self.engine))
        self.uninstall.clicked.connect(self.uninstall_runtime)
        runtime_btn_layout.addWidget(self.install)
        runtime_btn_layout.addWidget(self.check_updates)
        runtime_btn_layout.addWidget(self.uninstall)
        runtime_btn_layout.addStretch(1)
        runtime_form.addRow(runtime_buttons)
        self.controls.append(self.check_updates)

        uv_row = QWidget(runtime_group)
        uv_row_layout = QHBoxLayout(uv_row)
        uv_row_layout.setContentsMargins(0, 0, 0, 0)
        uv_row_layout.setSpacing(8)
        self.uv_status_label = QLabel("", uv_row)
        self.uv_status_label.setWordWrap(True)
        self.uv_help_link = HyperlinkLabel("Install uv (docs.astral.sh/uv)", uv_row)
        self.uv_help_link.setUrl("https://docs.astral.sh/uv/getting-started/installation/")
        uv_row_layout.addWidget(self.uv_status_label, 1)
        uv_row_layout.addWidget(self.uv_help_link)
        runtime_form.addRow("uv:", uv_row)
        layout.addWidget(runtime_group)

        models_group = QGroupBox("Step 2: Languages & Models", self)
        form = QFormLayout(models_group)
        self.models_step_hint = QLabel("", models_group)
        self.models_step_hint.setWordWrap(True)
        self.models_step_hint.setStyleSheet("color: #f59e0b; font-weight: 600;")
        self.models_step_hint.hide()
        form.addRow(self.models_step_hint)
        self._default_variant = "mobile" if engine == "PaddleOCR" else "craft_standard"
        self.model_selector = OCRModelSelectorWidget(
            engine,
            default_model_id=self._default_variant,
            resolved_names_fn=self._resolved_model_names,
            parent=models_group,
        )
        saved_variant = str(dialog.s.get(f"{self.key}_variant", self._default_variant) or self._default_variant)
        self.model_selector.select_id(saved_variant)
        self.model_selector.model_changed.connect(self._on_variant_changed)
        self.model_selector.refresh_requested.connect(self.refresh_models)
        self.model_selector.catalog_updated.connect(self._on_selector_catalog_updated)

        self.variant: ComboBox | None = self.model_selector.combo
        self.variant.setObjectName(f"{self.key}_variant")
        self.refresh_models_button: ToolButton | None = self.model_selector.refresh_button
        self.add_model_button: ToolButton | None = self.model_selector.add_button
        self.remove_model_button: ToolButton | None = self.model_selector.remove_button
        self.variant_docs_button: PushButton | None = self.model_selector.docs_button
        self.variant_card: OCRModelInfoCard | None = self.model_selector.card
        self.variant_info: BodyLabel | None = self.model_selector.card.summary_label
        self.variant_det_link: HyperlinkLabel | None = self.model_selector.card.det_link
        self.variant_rec_link: HyperlinkLabel | None = self.model_selector.card.rec_link

        form.addRow("OCR model:", self.model_selector)
        self.controls.extend([self.variant, self.add_model_button])
        self.models_status = QLabel("Checking downloaded models…", models_group)
        self.models_status.setWordWrap(True)
        form.addRow("Downloaded:", self.models_status)

        form.addRow(QLabel("Select languages to download:", models_group))
        self.language_search = LineEdit(models_group)
        self.language_search.setObjectName(f"{self.key}_language_search")
        self.language_search.setPlaceholderText("Search languages by name or code…")
        self._lang_search_debouncer = Debouncer(self.language_search, 150, self._refresh_language_table)
        self.language_search.textChanged.connect(self._lang_search_debouncer.trigger)
        search_row = QWidget(models_group)
        search_layout = QHBoxLayout(search_row)
        search_layout.setContentsMargins(0, 0, 0, 0)
        search_layout.addWidget(self.language_search, 1)
        self.select_all_languages = PushButton("Select all", search_row)
        self.select_all_languages.clicked.connect(self._toggle_select_all_languages)
        self.refresh_languages_button = ToolButton(load_qta_icon("mdi6.refresh"), search_row)
        self.refresh_languages_button.setObjectName(f"{self.key}_refresh_languages")
        self.refresh_languages_button.setToolTip("Refresh available languages from upstream")
        self.refresh_languages_button.clicked.connect(self.refresh_languages)
        self.allow_other_recognizers = CheckBox("Allow other recognition models", models_group)
        self.allow_other_recognizers.setObjectName(f"{self.key}_allow_other_recognizers")
        self.allow_other_recognizers.setToolTip(
            "Keep this profile for text detection and use another recognition model for additional languages."
        )
        self.allow_other_recognizers.toggled.connect(self._save_recognizer_policy)
        form.addRow(self.allow_other_recognizers)
        search_layout.addWidget(self.select_all_languages)
        search_layout.addWidget(self.refresh_languages_button)
        form.addRow("Search:", search_row)

        self.model_languages_hint = CaptionLabel("", models_group)
        self.model_languages_hint.setWordWrap(True)
        form.addRow(self.model_languages_hint)

        self.language_table = QTableWidget(models_group)
        self.language_table.setObjectName(f"{self.key}_language_table")
        self.language_table.setColumnCount(4)
        self.language_table.verticalHeader().setVisible(False)
        self.language_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.language_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.language_table.setMaximumHeight(220)
        self.language_table.setMinimumHeight(90)
        self.language_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.language_table.itemChanged.connect(self._on_language_item_changed)
        attach_wheel_scroller(self.language_table, enable_horizontal=True)
        form.addRow(self.language_table)

        self.directory = LineEdit(models_group)
        self.directory.setObjectName(f"{self.key}_model_directory")
        self.directory.setText(str(dialog.s.get(f"{self.key}_model_directory", "")))
        self.directory.setPlaceholderText("Follows app-managed uv location (or default app data)")
        self.directory.editingFinished.connect(lambda: self.apply_model_directory_change(self.directory.text()))
        browse = PushButton("Browse…", models_group)
        browse.clicked.connect(self.browse)
        self.open_folder = PushButton("Open folder", models_group)
        self.open_folder.clicked.connect(self.open_model_folder)
        row = QWidget(models_group)
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.addWidget(self.directory, 1)
        row_layout.addWidget(browse)
        row_layout.addWidget(self.open_folder)
        form.addRow("Model directory:", row)
        self.controls.extend([self.directory, browse, self.open_folder])
        self.path_label = QLabel(models_group)
        self.path_label.setWordWrap(True)
        form.addRow("Location:", self.path_label)

        actions = QWidget(models_group)
        actions_layout = QHBoxLayout(actions)
        actions_layout.setContentsMargins(0, 0, 0, 0)
        self.download = PushButton("Download selected models", actions)
        self.delete = PushButton("Delete downloaded models", actions)
        self.download.clicked.connect(self.download_models)
        self.delete.clicked.connect(self.delete_models)
        actions_layout.addWidget(self.download)
        actions_layout.addWidget(self.delete)
        actions_layout.addStretch(1)
        form.addRow(actions)
        layout.addWidget(models_group)

        activity_group = QGroupBox("Setup status", self)
        activity_layout = QVBoxLayout(activity_group)
        self.progress_bar = IndeterminateProgressBar(activity_group)
        activity_layout.addWidget(self.progress_bar)
        self.download_card = OCRDownloadProgressCard(engine, self.service, activity_group)
        activity_layout.addWidget(self.download_card)
        self.status = QLabel("Checking OCR runtime and downloaded models…", activity_group)
        self.status.setWordWrap(True)
        self.status.setObjectName(f"{self.key}_status")
        activity_layout.addWidget(self.status)
        self.message = QLabel(activity_group)
        self.message.setWordWrap(True)
        self.message.setTextInteractionFlags(self.message.textInteractionFlags())
        activity_layout.addWidget(self.message)
        self.console = OCRSetupConsole(f"{engine} setup output", activity_group)
        activity_layout.addWidget(self.console)
        activity_buttons = QHBoxLayout()
        activity_buttons.setContentsMargins(0, 0, 0, 0)
        self.refresh_button = PushButton("Refresh", activity_group)
        self.cancel = PushButton("Cancel", activity_group)
        self.refresh_button.clicked.connect(lambda: self.service.refresh(engine))
        self.cancel.clicked.connect(self.service.cancel)
        activity_buttons.addWidget(self.refresh_button)
        activity_buttons.addWidget(self.cancel)
        activity_buttons.addStretch(1)
        activity_layout.addLayout(activity_buttons)
        layout.addWidget(activity_group)

        tuning = QGroupBox("Performance and recognition")
        form = QFormLayout(tuning)
        self._perf_spins: dict[str, SpinBox] = {}
        self._pending_perf: dict[str, object] = {}
        self._perf_debouncer = Debouncer(self, 250, self._flush_perf_saves)
        resize_enabled = bool(dialog.s.get(f"{self.key}_resize_large_images", True))
        self.resize_large_images = CheckBox("Resize large images before OCR (faster)")
        self.resize_large_images.setObjectName(f"{self.key}_resize_large_images")
        self.resize_large_images.setChecked(resize_enabled)
        self.resize_large_images.setToolTip(
            "Downscale images wider or taller than the limit before OCR to speed up recognition. "
            "Turn off to send full-resolution images for maximum small-text accuracy (slower, more memory)."
        )
        form.addRow(self.resize_large_images)
        self.controls.append(self.resize_large_images)
        for label, key, low, high, default in (
            ("CPU threads:", "cpu_threads", 1, 32, 2),
            ("Maximum image side (pixels):", "max_image_size", 320, 4096, 1600),
        ):
            spin = SpinBox()
            spin.setRange(low, high)
            spin.setValue(int(dialog.s.get(f"{self.key}_{key}", default)))
            spin.setObjectName(f"{self.key}_{key}")
            spin.valueChanged.connect(lambda value, k=key: self._schedule_perf_save(k, value))
            spin.editingFinished.connect(self._perf_debouncer.flush)
            form.addRow(label, spin)
            self._perf_spins[key] = spin
            self.controls.append(spin)
        self._perf_spins["max_image_size"].setEnabled(resize_enabled)
        self.resize_large_images.toggled.connect(self._on_resize_large_images_toggled)
        self.confidence = DoubleSpinBox()
        self.confidence.setRange(0, 1)
        self.confidence.setSingleStep(0.05)
        self.confidence.setValue(float(dialog.s.get(f"{self.key}_confidence", 0.3)))
        self.confidence.valueChanged.connect(lambda value: self._schedule_perf_save("confidence", value))
        self.confidence.editingFinished.connect(self._perf_debouncer.flush)
        form.addRow("Minimum text confidence:", self.confidence)
        self.controls.append(self.confidence)
        self.orientation = CheckBox("Recognize rotated text (slower)")
        self.orientation.setChecked(bool(dialog.s.get(f"{self.key}_orientation", False)))
        self.orientation.toggled.connect(lambda value: self.save("orientation", value))
        form.addRow(self.orientation)
        self.controls.append(self.orientation)
        self.reset_performance = PushButton("Reset to defaults", tuning)
        self.reset_performance.setObjectName(f"{self.key}_reset_performance")
        self.reset_performance.clicked.connect(self.reset_performance_defaults)
        form.addRow("", self.reset_performance)
        self.controls.append(self.reset_performance)
        layout.addWidget(tuning)
        self.preprocessing_card = OCRPreprocessingCard(self.engine, dialog.s, parent=self)
        layout.addWidget(self.preprocessing_card)
        layout.addStretch()
        self.service.changed.connect(self.refresh)
        self.service.busy_changed.connect(self._on_busy_changed)
        self.service.progress.connect(self.on_progress)
        self.service.operation_finished.connect(self.on_finished)
        self.service.update_checked.connect(self.on_update_checked)
        self.service.versions_loaded.connect(self.on_versions_loaded)
        self.service.models_catalog_loaded.connect(self.on_models_catalog_loaded)
        self.service.languages_catalog_loaded.connect(self.on_languages_catalog_loaded)
        self.refresh()
        self.service.refresh(engine)

    def _on_busy_changed(self, busy: bool) -> None:
        # Do not rebuild hidden setup tables twice per capture.
        if self.isVisible():
            self.refresh()

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        if self._rendered_busy != self.service.busy:
            self.refresh()
        QTimer.singleShot(0, self._schedule_background_catalogs)

    def _schedule_background_catalogs(self) -> None:
        if not self.isVisible():
            return
        self.service.ensure_versions_loaded(self.engine)
        self.service.ensure_languages_loaded(self.engine)
        if self.engine == "PaddleOCR":
            self.service.ensure_paddle_models_loaded()
        else:
            self.service.ensure_models_loaded(self.engine)

    def refresh_languages(self) -> None:
        """Manually refresh available language keys for this OCR engine."""
        self.refresh_languages_button.setEnabled(False)
        self.service.ensure_languages_loaded(self.engine, force=True)

    def on_languages_catalog_loaded(self, engine: str, payload: object) -> None:
        """Refresh the language table when upstream language catalog updates arrive."""
        if engine != self.engine or not isinstance(payload, dict):
            return
        refreshing = bool(payload.get("refreshing", False))
        self.refresh_languages_button.setEnabled(not refreshing)
        self._language_table_render_key = None
        self._refresh_language_table()

    def on_versions_loaded(self, engine: str, payload: object) -> None:
        if engine != self.engine or not isinstance(payload, dict):
            return
        versions = [str(v) for v in payload.get("versions", []) if isinstance(v, str)]
        latest = str(payload.get("latest", "")).strip()
        if versions:
            self._populate_versions(versions, latest_version=latest)

    def _populate_versions(self, versions: list[str], latest_version: str = "") -> None:
        current = str(self.version.currentData() or self.dialog.s.get(f"{self.key}_runtime_version", "latest") or "latest")
        self.version.blockSignals(True)
        try:
            self.version.clear()
            self.version.addItem("Latest", userData="latest")
            seen: set[str] = {"latest"}
            for ver in versions:
                cleaned = ver.strip()
                if not cleaned or cleaned in seen:
                    continue
                seen.add(cleaned)
                label = f"{cleaned} (latest)" if latest_version and cleaned == latest_version else cleaned
                self.version.addItem(label, userData=cleaned)
            if current not in seen:
                self.version.addItem(current, userData=current)
            self.version.setCurrentIndex(max(0, self.version.findData(current)))
        finally:
            self.version.blockSignals(False)

    def selected_device(self) -> str:
        """Return the active compute device key ('cpu', 'gpu:0', 'cuda', or 'mps')."""
        return self._selected_device

    def _update_device_hint(self) -> None:
        if not is_gpu_device(self._selected_device):
            self.device_hint.setText(
                "CPU mode installs the standard CPU runtime into its own folder (works on any machine, no GPU required). "
                "CPU and GPU runtimes can both be installed side by side."
            )
        elif self.engine == "PaddleOCR":
            self.device_hint.setText(
                "GPU (CUDA) mode installs CUDA-enabled paddlepaddle-gpu into a separate GPU folder (NVIDIA CUDA GPU required). "
                "CPU and GPU runtimes can coexist independently."
            )
        elif self._gpu_device == "mps":
            self.device_hint.setText(
                "GPU (MPS) mode uses Apple Silicon Metal acceleration via PyTorch."
            )
        else:
            self.device_hint.setText(
                "GPU (CUDA) mode installs CUDA-enabled PyTorch into a separate GPU folder (NVIDIA CUDA GPU required). "
                "CPU and GPU runtimes can coexist independently."
            )

    def _select_device(self, value: str, *, persist: bool = True) -> None:
        normalized = self._gpu_device if is_gpu_device(value) else "cpu"
        self._selected_device = normalized
        self.device_tabs.setCurrentItem(normalized)
        self._update_device_hint()
        if persist:
            self.save("device", normalized)

    def _resolved_model_names(self, spec: OCRModelSpec) -> tuple[str, str]:
        if self.engine == "PaddleOCR":
            orientation = (
                self.orientation.isChecked()
                if hasattr(self, "orientation")
                else bool(self.dialog.s.get("paddleocr_orientation", False))
            )
            sample_lang = str(self.dialog.s.get("paddleocr_language", "en") or "en")
            try:
                models = paddle_model_names(sample_lang, variant=spec.id, orientation=orientation)
                return models["text_detection"], models["text_recognition"]
            except ValueError:
                return spec.primary_model, spec.secondary_model
        easy_models = easyocr_model_names(spec.id)
        return easy_models["detect_network"], easy_models["recog_network"]

    def _on_selector_catalog_updated(self) -> None:
        self.dialog.s.set(f"{self.key}_variant", self.selected_variant())
        self.service.refresh(self.engine)
        self.service.changed.emit()

    def refresh_models(self) -> None:
        """Manually refresh available OCR models from upstream."""
        if self.refresh_models_button is not None:
            self.refresh_models_button.setEnabled(False)
        if self.engine == "PaddleOCR":
            self.service.ensure_paddle_models_loaded(force=True)
        else:
            self.service.ensure_models_loaded(self.engine, force=True)

    def refresh_paddle_models(self) -> None:
        """Backward-compatible alias for ``refresh_models``."""
        self.refresh_models()

    def on_models_catalog_loaded(self, engine: str, payload: object) -> None:
        """Update the model selector when cached or live catalog data arrives."""
        if engine != self.engine:
            return
        self.model_selector.apply_catalog_payload(payload)

    def selected_variant(self) -> str:
        """Return the canonical variant identifier selected for this engine."""
        return self.model_selector.selected_id()

    def open_variant_docs(self, variant_id: str | None = None) -> None:
        """Open documentation for the active or requested model."""
        self.model_selector.open_docs(variant_id)

    def _update_variant_info(self) -> None:
        if hasattr(self, "model_selector"):
            self.model_selector.set_busy(self.service.busy)
            self.model_selector.update_card()

    def _on_version_changed(self, _index: int) -> None:
        selected = str(self.version.currentData() or "latest")
        self.dialog.s.set(f"{self.key}_runtime_version", selected)
        self.refresh()

    def _schedule_perf_save(self, key: str, value: object) -> None:
        self._pending_perf[key] = value
        self._perf_debouncer.trigger()

    def _flush_perf_saves(self) -> None:
        self._perf_debouncer.cancel()
        if not self._pending_perf:
            return
        pending = dict(self._pending_perf)
        self._pending_perf.clear()
        changed = False
        for key, value in pending.items():
            full_key = f"{self.key}_{key}"
            if self.dialog.s.get(full_key) != value:
                self.dialog.s.set(full_key, value)
                changed = True
        if changed:
            self.service.refresh(self.engine)
            self.service.changed.emit()
            self.refresh()

    def save(self, key: str, value: object) -> None:
        self.dialog.s.set(f"{self.key}_{key}", value)
        self.service.refresh(self.engine)
        self.service.changed.emit()
        self.refresh()

    def _on_variant_changed(self, variant: str) -> None:
        self._checked_languages.clear()
        self.save("variant", variant)

    def _save_recognizer_policy(self, enabled: bool) -> None:
        key = f"{self.key}_allow_other_recognizers"
        policies = dict(self.dialog.s.get(key, {}))
        variant = self.selected_variant()
        if enabled:
            policies[variant] = True
        else:
            policies.pop(variant, None)
        self.save("allow_other_recognizers", policies)

    def _selected_paddle_spec(self) -> PaddleModelSpec | None:
        variant = self.selected_variant()
        try:
            return paddle_model_spec(variant)
        except ValueError:
            spec = self.model_selector.find_spec(variant)
            return ocr_spec_to_paddle_spec(spec) if spec is not None else None

    def _recognition_models(self, languages: list[str]) -> tuple[dict[str, str], set[str]]:
        if self.engine == "PaddleOCR":
            spec = self._selected_paddle_spec()
            models = paddle_recognition_models(languages, spec) if spec else {}
            return models, {code for code, model in models.items() if spec and is_native_paddle_model(model, spec)}
        variant = self.selected_variant()
        network = easyocr_model_names(variant)["recog_network"]
        native = set(easyocr_model_languages(variant))
        standard = easyocr_standard_recognizers()
        return {
            code: network if network != "standard" and code in native else standard[code]
            for code in languages if code in standard
        }, native

    def _on_resize_large_images_toggled(self, checked: bool) -> None:
        self._perf_spins["max_image_size"].setEnabled(bool(checked))
        self.save("resize_large_images", bool(checked))

    def reset_performance_defaults(self) -> None:
        if not confirm_reset_defaults(
            self,
            f"Reset {self.engine} Performance Settings?",
            f"Restore {self.engine} performance and recognition options to their default values?",
            box_cls=MessageBox,
        ):
            return
        defaults: dict[str, object] = {
            "device": DEFAULTS.get(f"{self.key}_device", "cpu"),
            "cpu_threads": DEFAULTS.get(f"{self.key}_cpu_threads", 2),
            "max_image_size": DEFAULTS.get(f"{self.key}_max_image_size", 1600),
            "resize_large_images": DEFAULTS.get(f"{self.key}_resize_large_images", True),
            "confidence": DEFAULTS.get(f"{self.key}_confidence", 0.3),
            "orientation": DEFAULTS.get(f"{self.key}_orientation", False),
        }
        if self.variant is not None:
            defaults["variant"] = DEFAULTS.get(f"{self.key}_variant", self._default_variant)

        widgets: list[QWidget] = [
            self.resize_large_images,
            self.confidence,
            self.orientation,
            *self._perf_spins.values(),
        ]
        if self.variant is not None:
            widgets.append(self.variant)
        for widget in widgets:
            widget.blockSignals(True)
        try:
            self._select_device(str(defaults["device"]), persist=False)
            for key, spin in self._perf_spins.items():
                spin.setValue(int(defaults[key]))  # type: ignore[call-overload]
            resize_enabled = bool(defaults["resize_large_images"])
            self.resize_large_images.setChecked(resize_enabled)
            self._perf_spins["max_image_size"].setEnabled(resize_enabled)
            self.confidence.setValue(float(defaults["confidence"]))  # type: ignore[arg-type]
            self.orientation.setChecked(bool(defaults["orientation"]))
            if self.variant is not None:
                variant_idx = self.variant.findData(str(defaults["variant"]))
                self.variant.setCurrentIndex(max(0, variant_idx))
                self._update_variant_info()
            for key, value in defaults.items():
                self.dialog.s.set(f"{self.key}_{key}", value)
        finally:
            for widget in widgets:
                widget.blockSignals(False)

        self.service.refresh(self.engine)
        self.service.changed.emit()
        self.refresh()
        self.message.setText("Performance and recognition settings reset to defaults.")

    def download_models(self) -> None:
        selected = sorted(self._checked_languages)
        if not selected:
            self.message.setText("Select at least one language that has not been downloaded.")
            return
        groups: dict[str, list[str]] = {}
        recognition, native_codes = self._recognition_models(selected)
        alternate_models = {model for code, model in recognition.items() if code not in native_codes}
        different_model = bool(alternate_models)
        if self.engine == "PaddleOCR" or different_model:
            for code, recognizer in recognition.items():
                groups.setdefault(recognizer, []).append(f"{ocr_language_label(code)} ({code})")
            languages = "\n".join(
                f"• {model}{' (different recognition model)' if model in alternate_models else ''}\n  {', '.join(codes)}"
                for model, codes in groups.items()
            )
        else:
            languages = "\n".join(f"• {ocr_language_label(code)} ({code})" for code in selected)
        spec = self.model_selector.find_spec()
        model_line = f"Selected profile is {spec.label}.\n\n" if spec is not None else ""
        warning = (
            f"Some selected languages require a different recognition model. {self.engine} will use the models "
            "listed below to read those languages and keep the selected profile for text detection.\n\n"
            if different_model else ""
        )
        title = f"Download {len(selected)} {self.engine} model(s)?"
        if self.engine == "PaddleOCR" or different_model:
            title = "Download and use other recognition models?" if different_model else "Download OCR models?"
        box = MessageBox(
            title,
            f"{model_line}{warning}{languages}",
            self.window(),
        )
        box.yesButton.setText("Download")
        box.cancelButton.setText("Cancel")
        if not box.exec():
            return
        self.service.download_languages(self.engine, selected)

    def _toggle_select_all_languages(self) -> None:
        visible_codes = [
            str(self.language_table.item(row, 1).data(Qt.ItemDataRole.UserRole))
            for row in range(self.language_table.rowCount())
            if self.language_table.item(row, 0).flags() & Qt.ItemFlag.ItemIsUserCheckable
        ]
        if visible_codes and all(code in self._checked_languages for code in visible_codes):
            self._checked_languages.difference_update(visible_codes)
        else:
            self._checked_languages.update(visible_codes)
        self._refresh_language_table()

    def _on_language_item_changed(self, item: QTableWidgetItem) -> None:
        if item.column() != 0:
            return
        code_item = self.language_table.item(item.row(), 1)
        if code_item is None:
            return
        code = str(code_item.data(Qt.ItemDataRole.UserRole))
        if item.checkState() == Qt.CheckState.Checked:
            self._checked_languages.add(code)
        else:
            self._checked_languages.discard(code)

    def _refresh_language_table(self, downloaded: set[str] | None = None) -> None:
        if downloaded is not None:
            self._downloaded_languages = set(downloaded)
        downloaded = self._downloaded_languages
        query = self.language_search.text().strip().casefold()
        selected_variant = self.selected_variant()
        recognition, native_codes = self._recognition_models(language_codes(self.engine))
        all_codes = sorted(recognition, key=ocr_language_label)
        allow_others = self.allow_other_recognizers.isChecked()
        show_models = self.engine == "PaddleOCR" or any(code not in native_codes for code in all_codes)
        self.allow_other_recognizers.setEnabled(show_models and not self.service.busy)
        self._checked_languages.difference_update(downloaded)
        self._checked_languages.intersection_update(all_codes if allow_others else native_codes)

        render_key = (
            query,
            tuple(all_codes),
            frozenset(downloaded),
            frozenset(self._checked_languages),
            self.service.busy,
            self._language_download_ready,
            selected_variant,
            allow_others,
            tuple(recognition.items()),
        )
        if getattr(self, "_language_table_render_key", None) == render_key:
            return
        self._language_table_render_key = render_key
        codes = [
            code
            for code in all_codes
            if (not query or query in code.casefold() or query in ocr_language_label(code).casefold())
            and (allow_others or code in native_codes or query)
        ]
        if show_models:
            if allow_others:
                hint = "This profile takes priority. Additional languages use the recognition models shown in the table."
            else:
                hint = "Only this profile is enabled. Search for any language to see which model it needs."
            self.model_languages_hint.setText(hint)
        else:
            self.model_languages_hint.setText(
                "Standard chooses a recognition model for each language automatically. "
                "Select a profile with a specific recognition model to configure fallback. "
                "Refresh the OCR model list if you only see Standard profiles."
            )
        delete_icon = load_qta_icon("mdi6.delete-outline") if downloaded else None
        col_status = 3 if show_models else 2
        col_action = col_status + 1
        should_suspend_updates = self.language_table.updatesEnabled()
        if should_suspend_updates:
            self.language_table.setUpdatesEnabled(False)
        self.language_table.blockSignals(True)
        try:
            self.language_table.setColumnCount(col_action + 1)
            headers = ["Download", "Language", "Status", ""]
            if show_models:
                headers.insert(2, "Recognition Model")
                self.language_table.setColumnWidth(2, 225)
            self.language_table.setHorizontalHeaderLabels(headers)
            self.language_table.setColumnWidth(0, 76)
            self.language_table.setColumnWidth(col_status, 140)
            self.language_table.setColumnWidth(col_action, 64)
            self.language_table.setRowCount(len(codes))
            for row, code in enumerate(codes):
                check_item = QTableWidgetItem()
                unavailable = not allow_others and code not in native_codes
                check_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
                is_downloaded = code.casefold() in downloaded
                check_item.setCheckState(
                    Qt.CheckState.Unchecked
                    if is_downloaded
                    else (Qt.CheckState.Checked if code in self._checked_languages else Qt.CheckState.Unchecked)
                )
                if is_downloaded or unavailable:
                    check_item.setFlags(Qt.ItemFlag.NoItemFlags)
                language_item = QTableWidgetItem(f"{ocr_language_label(code)} ({code})")
                language_item.setData(Qt.ItemDataRole.UserRole, code)
                language_item.setFlags(Qt.ItemFlag.ItemIsEnabled)
                status = "Requires another model" if unavailable else ("Downloaded" if is_downloaded else "Not downloaded")
                status_item = QTableWidgetItem(status)
                status_item.setFlags(Qt.ItemFlag.ItemIsEnabled)
                self.language_table.setItem(row, 0, check_item)
                self.language_table.setItem(row, 1, language_item)
                if show_models:
                    rec_model = recognition[code]
                    model_item = QTableWidgetItem(rec_model)
                    if code not in native_codes:
                        model_item.setToolTip(
                            f"Uses {rec_model} to read this language." if allow_others
                            else f"Enable “Allow other recognition models” to use {rec_model}."
                        )
                    model_item.setFlags(Qt.ItemFlag.ItemIsEnabled)
                    self.language_table.setItem(row, 2, model_item)
                self.language_table.setItem(row, col_status, status_item)
                if is_downloaded and not unavailable:
                    delete_button = ToolButton(delete_icon, self.language_table)
                    delete_button.setFixedSize(28, 28)
                    delete_button.setToolTip("Delete these downloaded language models")
                    delete_button.setEnabled(not self.service.busy)
                    delete_button.clicked.connect(lambda _checked=False, lang=code: self._delete_language(lang))
                    self.language_table.setCellWidget(row, col_action, delete_button)
                else:
                    self.language_table.removeCellWidget(row, col_action)
        finally:
            self.language_table.blockSignals(False)
            if should_suspend_updates:
                self.language_table.setUpdatesEnabled(True)
        self.language_table.viewport().update()
        self.language_table.setEnabled(not self.service.busy and bool(codes))
        visible_codes = [
            str(self.language_table.item(row, 1).data(Qt.ItemDataRole.UserRole))
            for row in range(self.language_table.rowCount())
            if self.language_table.item(row, 0).flags() & Qt.ItemFlag.ItemIsUserCheckable
        ]
        self.download.setText("Download selected models" if visible_codes else "No languages to download")
        self.download.setEnabled(self._language_download_ready and not self.service.busy and bool(visible_codes))
        all_selected = bool(visible_codes) and all(
            code in self._checked_languages for code in visible_codes
        )
        self.select_all_languages.setText("Clear selection" if all_selected else "Select all")
        self.select_all_languages.setEnabled(not self.service.busy and bool(visible_codes))

    def _delete_language(self, language: str) -> None:
        sharing_note = (
            "\n\nThis also removes the download for languages that share these model files in this profile."
            if self.engine == "PaddleOCR" else ""
        )
        box = MessageBox(
            "Delete language models?",
            f"Delete the app-managed {self.engine} models for '{ocr_language_label(language)}' ({language})?"
            f"{sharing_note}",
            self.window(),
        )
        box.yesButton.setText("Delete")
        box.cancelButton.setText("Cancel")
        if box.exec():
            self.service.delete_language(self.engine, language)

    def install_runtime(self) -> None:
        missing_uv = find_uv() is None
        if missing_uv:
            box = MessageBox(
                "Install uv for Screen Translate?",
                "uv creates the isolated Python environment for this OCR engine. "
                "Download it using Astral's official installer and continue setup?\n\n"
                f"App data directory:\n{uv_directory()}\n\n"
                "No administrator access is needed. Your system PATH and shell settings stay unchanged.",
                self.window(),
            )
            box.yesButton.setText("Install and continue")
            box.cancelButton.setText("Cancel")
            if not box.exec():
                return
        self.service.install(self.engine, allow_uv_install=missing_uv)

    def uninstall_runtime(self) -> None:
        path = self.service.config(self.engine).runtime_root
        box = MessageBox(
            f"Uninstall {self.engine} runtime?",
            f"Remove the {self.engine} runtime environment in:\n{path}\n\n"
            "Downloaded language models are kept unless you also delete them.",
            self.window(),
        )
        box.yesButton.setText("Uninstall")
        box.cancelButton.setText("Cancel")
        if box.exec():
            self.service.uninstall(self.engine)

    def browse_runtime_folder(self) -> None:
        current = str(self.service.config(self.engine).runtime_root.parent)
        directory = QFileDialog.getExistingDirectory(self, "Choose runtime storage parent directory", current)
        if directory:
            self.apply_runtime_directory_change(directory)

    def apply_runtime_directory_change(self, raw_value: str) -> None:
        cleaned = raw_value.strip()
        old_raw = str(self.dialog.s.get(f"{self.key}_runtime_directory", ""))
        old_root = runtime_directory(self.engine, old_raw, self._selected_device)
        new_root = runtime_directory(self.engine, cleaned, self._selected_device)

        if paths_equivalent(old_root, new_root):
            self.runtime_dir.blockSignals(True)
            self.runtime_dir.setText(cleaned)
            self.runtime_dir.blockSignals(False)
            self.save("runtime_directory", cleaned)
            return

        if directory_has_content(old_root):
            confirmed = confirm_directory_move(
                self,
                title=f"Move {self.engine} Runtime",
                subject=f"The managed {self.engine} Python runtime environment",
                source=old_root,
                destination=new_root,
            )
            if not confirmed:
                self.runtime_dir.blockSignals(True)
                self.runtime_dir.setText(old_raw)
                self.runtime_dir.blockSignals(False)
                return
            self.service.close_worker()
            try:
                move_directory_contents(old_root, new_root)
            except Exception as exc:
                self.message.setText(f"Could not move {self.engine} runtime: {exc}")
                self.runtime_dir.blockSignals(True)
                self.runtime_dir.setText(old_raw)
                self.runtime_dir.blockSignals(False)
                return

        self.runtime_dir.blockSignals(True)
        self.runtime_dir.setText(cleaned)
        self.runtime_dir.blockSignals(False)
        self.save("runtime_directory", cleaned)

    def open_runtime_folder(self) -> None:
        path = self.service.config(self.engine).runtime_root
        target = path if path.is_dir() else path.parent
        target.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    def browse(self) -> None:
        current = str(self.service.config(self.engine).model_root.parent)
        directory = QFileDialog.getExistingDirectory(self, "Choose model storage parent directory", current)
        if directory:
            self.apply_model_directory_change(directory)

    def apply_model_directory_change(self, raw_value: str) -> None:
        cleaned = raw_value.strip()
        old_raw = str(self.dialog.s.get(f"{self.key}_model_directory", ""))
        old_root = self.service.config(self.engine).model_root
        base = Path(cleaned).expanduser() if cleaned else self.service.config(self.engine).model_root.parent
        if not cleaned:
            from screen_translate.core.ocr.uv_runtime import default_model_base_directory

            base = default_model_base_directory()
        new_root = base / engine_key(self.engine)

        if paths_equivalent(old_root, new_root):
            self.directory.blockSignals(True)
            self.directory.setText(cleaned)
            self.directory.blockSignals(False)
            self.save("model_directory", cleaned)
            return

        if directory_has_content(old_root):
            confirmed = confirm_directory_move(
                self,
                title=f"Move {self.engine} Models",
                subject=f"Downloaded {self.engine} language models",
                source=old_root,
                destination=new_root,
            )
            if not confirmed:
                self.directory.blockSignals(True)
                self.directory.setText(old_raw)
                self.directory.blockSignals(False)
                return
            self.service.close_worker()
            try:
                move_directory_contents(old_root, new_root)
            except Exception as exc:
                self.message.setText(f"Could not move {self.engine} models: {exc}")
                self.directory.blockSignals(True)
                self.directory.setText(old_raw)
                self.directory.blockSignals(False)
                return

        self.directory.blockSignals(True)
        self.directory.setText(cleaned)
        self.directory.blockSignals(False)
        self.save("model_directory", cleaned)

    def open_model_folder(self) -> None:
        path = self.service.config(self.engine).model_root
        path.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def delete_models(self) -> None:
        path = self.service.config(self.engine).model_root
        box = MessageBox(
            "Delete downloaded models",
            f"Delete {self.engine} models in:\n{path}\n\nYou will need to download them again.",
            self.window(),
        )
        if box.exec():
            self.service.delete_models(self.engine)

    def refresh(self, *_args: object) -> None:
        self._rendered_busy = self.service.busy
        self._update_variant_info()
        busy = self.service.busy
        raw_state = self.service.status.get(self.engine)
        state = raw_state if isinstance(raw_state, dict) else {}
        selected_device = self.selected_device()
        selected_is_gpu = is_gpu_device(selected_device)
        selected_bucket = "gpu" if selected_is_gpu else "cpu"
        runtimes = state.get("runtimes")
        has_device_map = isinstance(runtimes, dict) and isinstance(runtimes.get(selected_bucket), dict)
        effective_state = runtimes[selected_bucket] if has_device_map else state  # type: ignore[index]

        ready = bool(effective_state.get("runtime_ready", False))
        self._language_download_ready = ready
        self.preprocessing_card.set_engine_ready(ready, busy=busy)
        runtime_exists = bool(effective_state.get("runtime_exists", False))
        installed_variants = effective_state.get("installed_variants")
        active_variant = self.selected_variant() if hasattr(self, "model_selector") else self._default_variant
        policies = self.dialog.s.get(f"{self.key}_allow_other_recognizers", {})
        self.allow_other_recognizers.blockSignals(True)
        self.allow_other_recognizers.setChecked(policies.get(active_variant) is True)
        self.allow_other_recognizers.blockSignals(False)
        if isinstance(installed_variants, dict):
            downloaded = list(installed_variants.get(active_variant, []))
        else:
            downloaded = list(effective_state.get("downloaded", []))
        installed_ver = str(effective_state.get("installed_version", "")).strip()
        installed_device = str(effective_state.get("installed_device", "")).strip()
        selected_device_label = self._gpu_label if selected_is_gpu else "CPU"
        installed_is_gpu = is_gpu_device(installed_device)
        installed_device_label = (self._gpu_label if installed_is_gpu else "CPU") if installed_device else ""
        requires_separate_gpu_runtime = not has_device_map and not (
            self.engine == "EasyOCR" and sys.platform == "darwin"
        )
        device_mismatch = (
            ready
            and requires_separate_gpu_runtime
            and bool(installed_device)
            and (installed_is_gpu != selected_is_gpu)
        )
        update_info = self.service.update_info.get(self.engine, {})
        latest_ver = str(update_info.get("latest_version", "")).strip()
        selected_ver = str(self.version.currentData() or "latest")

        if raw_state is None:
            self.runtime_status.setText("Checking runtime…")
            self.models_status.setText("Checking downloaded models…")
            self.runtime_device_mismatch.hide()
        elif ready:
            meta_parts = [p for p in (installed_ver, installed_device_label) if p]
            ver_part = f" ({' · '.join(meta_parts)})" if meta_parts else ""
            if update_info.get("update_available") and latest_ver:
                self.runtime_status.setText(f"Installed{ver_part} — update available ({latest_ver})")
            else:
                self.runtime_status.setText(f"Installed{ver_part}")
            if device_mismatch:
                self.runtime_device_mismatch.setText(
                    f"⚠ Installed runtime is built for {installed_device_label}, "
                    f"but {selected_device_label} is selected above. "
                    f"Reinstall the runtime below to switch to {selected_device_label}."
                )
                self.runtime_device_mismatch.show()
            else:
                self.runtime_device_mismatch.hide()
        else:
            self.runtime_status.setText(
                f"Not installed (latest: {latest_ver})" if latest_ver else "Not installed"
            )
            self.runtime_device_mismatch.hide()

        cfg = self.service.config(self.engine)
        self._refresh_language_table({str(code).casefold() for code in downloaded})
        allowed = set(cfg.supported_languages())
        downloaded = [code for code in downloaded if code in allowed]
        if raw_state is not None:
            if len(downloaded) > 8:
                summary = f"{len(downloaded)} languages ({', '.join(downloaded[:6])}, +{len(downloaded) - 6} more)"
            else:
                summary = ", ".join(downloaded) or "None"
            self.models_status.setText(summary)
            self.models_status.setToolTip(", ".join(downloaded) if downloaded else "")
        downloaded_desc = (
            f"{len(downloaded)} languages"
            if len(downloaded) > 8
            else (", ".join(downloaded) or "none")
        )
        self.status.setText(
            f"Runtime: {'installed' if ready else 'not installed'}. "
            f"Downloaded languages: {downloaded_desc}. "
            + str(effective_state.get("error", state.get("error", "")))
        )
        self.runtime_path_label.setText(str(cfg.runtime_root))
        self.path_label.setText(str(cfg.model_root))

        uv_exe = find_uv()
        if uv_exe:
            self.uv_status_label.setText(f"Installed ({uv_exe})")
            self.uv_help_link.setText("uv documentation")
        else:
            self.uv_status_label.setText(
                "uv is not installed. Please install uv first, or click Install runtime with uv to install a private copy."
            )
            self.uv_help_link.setText("Install uv →")

        if not ready:
            self.install.setText(f"Install {selected_device_label} runtime with uv")
        elif device_mismatch:
            self.install.setText(f"Reinstall {selected_device_label} runtime with uv")
        elif selected_ver != "latest" and installed_ver and selected_ver != installed_ver:
            self.install.setText(f"Install {selected_ver} with uv")
        elif update_info.get("update_available"):
            self.install.setText("Update runtime with uv")
        else:
            self.install.setText(f"Repair {selected_device_label} runtime with uv")
        self.install.setEnabled(not busy)
        self.uninstall.setEnabled(not busy and (ready or runtime_exists))
        if ready and not downloaded:
            self.models_step_hint.setText(
                f"⚠ Next step: Download at least one language model below to activate {self.engine}."
            )
            self.models_step_hint.show()
        else:
            self.models_step_hint.hide()

        if raw_state is None:
            self.flow_banner.set_steps([
                ("Step 1 · Runtime", "Checking…", "pending"),
                ("Step 2 · Models", "Checking…", "pending"),
                ("Ready", "Checking…", "pending"),
            ])
        else:
            ver_part = f" · v{installed_ver}" if installed_ver else ""
            step1 = (
                "Step 1 · Runtime",
                f"Installed{ver_part}" if ready else "Not installed",
                "done" if ready else "active",
            )
            if downloaded:
                preview = ", ".join(downloaded[:4]) + (f" +{len(downloaded) - 4}" if len(downloaded) > 4 else "")
                step2 = ("Step 2 · Models", f"{len(downloaded)} downloaded ({preview})", "done")
            else:
                step2 = (
                    "Step 2 · Models",
                    "Download at least 1 model" if ready else "Waiting for Step 1",
                    "warning" if ready else "pending",
                )
            is_ready_all = ready and bool(downloaded)
            step3 = (
                "Ready",
                "Ready to capture" if is_ready_all else "Complete Step 1 & 2",
                "done" if is_ready_all else "pending",
            )
            self.flow_banner.set_steps([step1, step2, step3])
        self.delete.setEnabled(not busy and bool(state.get("model_cache_exists", False)))
        self.refresh_button.setEnabled(not busy)
        self.cancel.setEnabled(busy)
        self.progress_bar.setVisible(busy and not self.download_card.is_active())
        other_notice = self.service.busy_notice_for(self.engine)
        if other_notice:
            self.message.setText(other_notice)
        elif not busy and self.message.text().startswith("Currently setting up "):
            self.message.setText("")
        for control in self.controls:
            control.setEnabled(not busy)
        self._perf_spins["max_image_size"].setEnabled(not busy and self.resize_large_images.isChecked())

    def on_progress(self, engine: str, message: str) -> None:
        if engine == self.engine:
            self.message.setStyleSheet("")
            self.message.setText(message)
            self.console.append_line(message)

    def on_update_checked(self, engine: str, payload: object) -> None:
        if engine != self.engine or not isinstance(payload, dict):
            return
        versions = [str(v) for v in payload.get("available_versions", []) if isinstance(v, str)]
        latest = str(payload.get("latest_version", "")).strip()
        if versions:
            self._populate_versions(versions, latest_version=latest)
        installed = str(payload.get("installed_version", "")).strip()
        if not installed:
            self.message.setText(f"Latest available {self.engine} version: {latest or 'unknown'}.")
        elif payload.get("update_available"):
            self.message.setText(f"Update available: installed {installed} → target {payload.get('target_version', latest)}.")
        else:
            self.message.setText(f"{self.engine} is up to date ({installed}).")
        self.refresh()

    def on_finished(self, engine: str, action: str, error: str) -> None:
        if engine != self.engine:
            return
        if action == "check_update":
            if error:
                self.message.setStyleSheet("color: #ef4444; font-weight: 600;")
                self.message.setText(error)
                self.console.append_line(f"ERROR: {error}")
            return
        action_label = action.replace("_", " ").capitalize()
        summary = error or f"{action_label} completed."
        if error:
            self.message.setStyleSheet("color: #ef4444; font-weight: 600;")
            self.message.setText(summary)
            self.console.append_line(f"ERROR: {error}")
            if "cancelled" not in error.lower():
                self.console.set_expanded(True)
                parent_win = self.window() if self.isVisible() else None
                if parent_win is not None and parent_win.isVisible():
                    InfoBar.error(
                        title=f"{self.engine} {action_label.lower()} failed",
                        content=error,
                        orient=Qt.Orientation.Horizontal,
                        isClosable=True,
                        position=InfoBarPosition.TOP_RIGHT,
                        duration=9000,
                        parent=parent_win,
                    )
        else:
            self.message.setStyleSheet("")
            self.message.setText(summary)
            self.console.append_line(f"✓ {summary}")
            if action in {"download", "download_selected", "download_all", "install"}:
                parent_win = self.window() if self.isVisible() else None
                if parent_win is not None and parent_win.isVisible():
                    InfoBar.success(
                        title=f"{self.engine} ready",
                        content=summary,
                        orient=Qt.Orientation.Horizontal,
                        isClosable=True,
                        position=InfoBarPosition.TOP_RIGHT,
                        duration=4000,
                        parent=parent_win,
                    )
