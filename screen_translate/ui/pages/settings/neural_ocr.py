"""Reusable model-management settings for PaddleOCR and EasyOCR."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pycountry
from PyQt6.QtCore import QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QVBoxLayout, QWidget
from qfluentwidgets import (
    CheckBox,
    ComboBox,
    DoubleSpinBox,
    HyperlinkLabel,
    IndeterminateProgressBar,
    LineEdit,
    MessageBox,
    PushButton,
    SpinBox,
)

from screen_translate.config.settings import DEFAULTS
from screen_translate.core.ocr.catalog import RUNTIME_PACKAGES, engine_key, language_codes, read_cached_versions
from screen_translate.core.ocr.neural import runtime_directory
from screen_translate.core.ocr.uv_runtime import find_uv, uv_directory
from screen_translate.ui.pages.settings.translation_sections.shared import (
    confirm_directory_move,
    directory_has_content,
    move_directory_contents,
    paths_equivalent,
)
from screen_translate.ui.widgets import (
    InfoBannerCard,
    OCRSetupConsole,
    OCRSetupFlowBanner,
    OCRSystemRequirementsCard,
)

from .common import confirm_reset_defaults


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
        runtime_group = QGroupBox("Step 1: Runtime", self)
        runtime_form = QFormLayout(runtime_group)
        self.runtime_status = QLabel("Checking runtime…", runtime_group)
        self.runtime_status.setWordWrap(True)
        runtime_form.addRow("Status:", self.runtime_status)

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

        models_group = QGroupBox("Step 2: Languages && Models", self)
        form = QFormLayout(models_group)
        self.models_step_hint = QLabel("", models_group)
        self.models_step_hint.setWordWrap(True)
        self.models_step_hint.setStyleSheet("color: #f59e0b; font-weight: 600;")
        self.models_step_hint.hide()
        form.addRow(self.models_step_hint)
        self.models_status = QLabel("Checking downloaded models…", models_group)
        self.models_status.setWordWrap(True)
        form.addRow("Downloaded:", self.models_status)

        self.language = ComboBox(models_group)
        self.language.setObjectName(f"{self.key}_language")
        for code in sorted(language_codes(engine), key=ocr_language_label):
            self.language.addItem(f"{ocr_language_label(code)} ({code})", userData=code)
        self.language.setCurrentIndex(max(0, self.language.findData(dialog.s.get(f"{self.key}_language", "en"))))
        self.language.currentIndexChanged.connect(lambda _index: self.save("language", self.language.currentData()))
        form.addRow("Language for Auto / download:", self.language)
        self.controls.append(self.language)

        self.download_all = CheckBox("Download all languages", models_group)
        self.download_all.setObjectName(f"{self.key}_download_all")
        self.download_all.toggled.connect(self._on_download_all_toggled)
        form.addRow("", self.download_all)
        self.controls.append(self.download_all)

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
        self.download = PushButton("Download / validate models", actions)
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
        self.device = ComboBox()
        devices = (
            ["cpu", "mps"]
            if engine == "EasyOCR" and sys.platform == "darwin"
            else ["cpu", "cuda" if engine == "EasyOCR" else "gpu:0"]
        )
        self.device.addItems(devices)
        self.device.setCurrentText(str(dialog.s.get(f"{self.key}_device", "cpu")))
        self.device.currentTextChanged.connect(lambda value: self.save("device", value))
        form.addRow("Device:", self.device)
        self.controls.append(self.device)
        hint = QLabel(
            "CPU works with the managed runtime. GPU requires compatible hardware and a GPU-enabled framework in that runtime."
        )
        hint.setWordWrap(True)
        form.addRow(hint)
        self._perf_spins: dict[str, SpinBox] = {}
        for label, key, low, high, default in (
            ("CPU threads:", "cpu_threads", 1, 32, 2),
            ("Maximum image side (pixels):", "max_image_size", 320, 4096, 1600),
        ):
            spin = SpinBox()
            spin.setRange(low, high)
            spin.setValue(int(dialog.s.get(f"{self.key}_{key}", default)))
            spin.setObjectName(f"{self.key}_{key}")
            spin.valueChanged.connect(lambda value, k=key: self.save(k, value))
            form.addRow(label, spin)
            self._perf_spins[key] = spin
            self.controls.append(spin)
        self.confidence = DoubleSpinBox()
        self.confidence.setRange(0, 1)
        self.confidence.setSingleStep(0.05)
        self.confidence.setValue(float(dialog.s.get(f"{self.key}_confidence", 0.3)))
        self.confidence.valueChanged.connect(lambda value: self.save("confidence", value))
        form.addRow("Minimum text confidence:", self.confidence)
        self.controls.append(self.confidence)
        self.orientation = CheckBox("Recognize rotated text (slower)")
        self.orientation.setChecked(bool(dialog.s.get(f"{self.key}_orientation", False)))
        self.orientation.toggled.connect(lambda value: self.save("orientation", value))
        form.addRow(self.orientation)
        self.controls.append(self.orientation)
        self.variant: ComboBox | None = None
        if engine == "PaddleOCR":
            self.variant = ComboBox()
            self.variant.addItems(["mobile", "server"])
            self.variant.setCurrentText(str(dialog.s.get("paddleocr_variant", "mobile")))
            self.variant.currentTextChanged.connect(lambda value: self.save("variant", value))
            form.addRow("PP-OCRv5 model size:", self.variant)
            self.controls.append(self.variant)
        self.reset_performance = PushButton("Reset to defaults", tuning)
        self.reset_performance.setObjectName(f"{self.key}_reset_performance")
        self.reset_performance.clicked.connect(self.reset_performance_defaults)
        form.addRow("", self.reset_performance)
        self.controls.append(self.reset_performance)
        layout.addWidget(tuning)
        layout.addStretch()
        self.service.changed.connect(self.refresh)
        self.service.busy_changed.connect(self.refresh)
        self.service.progress.connect(self.on_progress)
        self.service.operation_finished.connect(self.on_finished)
        self.service.update_checked.connect(self.on_update_checked)
        self.service.versions_loaded.connect(self.on_versions_loaded)
        self.refresh()
        self.service.refresh(engine)

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        self.service.ensure_versions_loaded(self.engine)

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

    def _on_version_changed(self, _index: int) -> None:
        selected = str(self.version.currentData() or "latest")
        self.dialog.s.set(f"{self.key}_runtime_version", selected)
        self.refresh()

    def save(self, key: str, value: object) -> None:
        self.dialog.s.set(f"{self.key}_{key}", value)
        self.service.refresh(self.engine)
        self.service.changed.emit()
        self.refresh()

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
            "confidence": DEFAULTS.get(f"{self.key}_confidence", 0.3),
            "orientation": DEFAULTS.get(f"{self.key}_orientation", False),
        }
        if self.variant is not None:
            defaults["variant"] = DEFAULTS.get("paddleocr_variant", "mobile")

        widgets: list[QWidget] = [self.device, self.confidence, self.orientation, *self._perf_spins.values()]
        if self.variant is not None:
            widgets.append(self.variant)
        for widget in widgets:
            widget.blockSignals(True)
        try:
            self.device.setCurrentText(str(defaults["device"]))
            for key, spin in self._perf_spins.items():
                spin.setValue(int(defaults[key]))  # type: ignore[call-overload]
            self.confidence.setValue(float(defaults["confidence"]))  # type: ignore[arg-type]
            self.orientation.setChecked(bool(defaults["orientation"]))
            if self.variant is not None:
                self.variant.setCurrentText(str(defaults["variant"]))
            for key, value in defaults.items():
                self.dialog.s.set(f"{self.key}_{key}", value)
        finally:
            for widget in widgets:
                widget.blockSignals(False)

        self.service.refresh(self.engine)
        self.service.changed.emit()
        self.refresh()
        self.message.setText("Performance and recognition settings reset to defaults.")

    def _on_download_all_toggled(self, checked: bool) -> None:
        self.download.setText("Download / validate all models" if checked else "Download / validate models")
        self.language.setEnabled(not checked and not self.service.busy)

    def download_models(self) -> None:
        if self.download_all.isChecked():
            total = len(language_codes(self.engine))
            box = MessageBox(
                f"Download all {self.engine} models?",
                f"Download and validate all {total} supported {self.engine} language models?\n\n"
                "This may take several minutes and use substantial disk space.",
                self.window(),
            )
            box.yesButton.setText("Download all")
            box.cancelButton.setText("Cancel")
            if not box.exec():
                return
            self.service.download_all(self.engine)
            return
        self.service.download(self.engine, str(self.language.currentData()))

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
        old_root = runtime_directory(self.engine, old_raw)
        new_root = runtime_directory(self.engine, cleaned)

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
        busy = self.service.busy
        raw_state = self.service.status.get(self.engine)
        state = raw_state if isinstance(raw_state, dict) else {}
        ready = bool(state.get("runtime_ready", False))
        runtime_exists = bool(state.get("runtime_exists", False))
        downloaded = state.get("downloaded", [])
        installed_ver = str(state.get("installed_version", "")).strip()
        update_info = self.service.update_info.get(self.engine, {})
        latest_ver = str(update_info.get("latest_version", "")).strip()
        selected_ver = str(self.version.currentData() or "latest")

        if raw_state is None:
            self.runtime_status.setText("Checking runtime…")
            self.models_status.setText("Checking downloaded models…")
        elif ready:
            ver_part = f" ({installed_ver})" if installed_ver else ""
            if update_info.get("update_available") and latest_ver:
                self.runtime_status.setText(f"Installed{ver_part} — update available ({latest_ver})")
            else:
                self.runtime_status.setText(f"Installed{ver_part}")
        else:
            self.runtime_status.setText(
                f"Not installed (latest: {latest_ver})" if latest_ver else "Not installed"
            )

        if raw_state is not None:
            self.models_status.setText(", ".join(downloaded) or "None")
        self.status.setText(
            f"Runtime: {'installed' if ready else 'not installed'}. "
            f"Downloaded languages: {', '.join(downloaded) or 'none'}. " + str(state.get("error", ""))
        )
        cfg = self.service.config(self.engine)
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
            self.install.setText("Install runtime with uv")
        elif selected_ver != "latest" and installed_ver and selected_ver != installed_ver:
            self.install.setText(f"Install {selected_ver} with uv")
        elif update_info.get("update_available"):
            self.install.setText("Update runtime with uv")
        else:
            self.install.setText("Install / repair runtime with uv")
        self.install.setEnabled(not busy)
        self.uninstall.setEnabled(not busy and (ready or runtime_exists))
        self.download.setEnabled(not busy and ready)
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
        self.progress_bar.setVisible(busy)
        other_notice = self.service.busy_notice_for(self.engine)
        if other_notice:
            self.message.setText(other_notice)
        elif not busy and self.message.text().startswith("Currently setting up "):
            self.message.setText("")
        for control in self.controls:
            control.setEnabled(not busy)
        self.language.setEnabled(not busy and not self.download_all.isChecked())

    def on_progress(self, engine: str, message: str) -> None:
        if engine == self.engine:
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
        if engine == self.engine:
            if action == "check_update":
                if error:
                    self.message.setText(error)
                    self.console.append_line(f"ERROR: {error}")
                return
            summary = error or f"{action.capitalize()} completed."
            self.message.setText(summary)
            self.console.append_line(f"ERROR: {error}" if error else f"✓ {summary}")
