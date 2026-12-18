"""Shared onboarding and settings controls for Baidu Unlimited OCR Works."""

from __future__ import annotations

from typing import Any

from PyQt6.QtCore import QTimer, QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CheckBox,
    ComboBox,
    HyperlinkLabel,
    IndeterminateProgressBar,
    LineEdit,
    MessageBox,
    PasswordLineEdit,
    PrimaryPushButton,
    PushButton,
    SegmentedWidget,
    SpinBox,
)

from screen_translate.core.ocr.catalog import UNLIMITED_OCR_ENGINE, read_cached_versions
from screen_translate.core.ocr.unlimited_ocr import (
    UNLIMITED_OCR_RECOMMENDED_TRANSFORMERS,
    installed_unlimited_ocr_models,
    read_unlimited_ocr_runtime_info,
    unlimited_ocr_hf_cache_directory,
    unlimited_ocr_runtime_directory,
    unlimited_ocr_runtime_ready,
)
from screen_translate.core.ocr.uv_runtime import find_uv, uv_directory
from screen_translate.ui.widgets import (
    InfoBannerCard,
    OCRModelSelectorWidget,
    OCRSetupConsole,
    OCRSetupFlowBanner,
    OCRSystemRequirementsCard,
)
from screen_translate.ui.widgets.ocr_download_progress import OCRDownloadProgressCard
from screen_translate.ui.widgets.ocr_preprocessing import OCRPreprocessingCard

from .common import Debouncer, confirm_action


class UnlimitedOCRSettings(QWidget):
    """Configuration and setup UI for Baidu Unlimited OCR Works (Server or Local uv)."""

    def __init__(self, dialog: Any) -> None:
        super().__init__()
        self.dialog = dialog
        self.service = dialog.controller.ocr
        self.engine = UNLIMITED_OCR_ENGINE
        self.controls: list[QWidget] = []
        self._pending_saves: dict[str, object] = {}
        self._save_debouncer = Debouncer(self, 300, self.flush_pending_saves)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        layout.addWidget(
            InfoBannerCard(
                "Baidu Unlimited OCR Works (Unlimited-OCR-2)",
                "<b>Best for:</b> Dense or <b>long-horizon document parsing</b> (multi-column pages, tables, "
                "complex layouts, and long text) using Baidu's <b>Unlimited-OCR-2</b> with <b>SR-SWA</b> and "
                "optional <b>Gundam dynamic tiling</b>.<br>"
                "Recommended via an <b>SGLang / vLLM API server</b>, or local CUDA GPU via uv. "
                "No language packs or OCR key overrides needed.",
                self,
                icon_name="mdi6.text-box-search-outline",
            )
        )
        self.flow_banner = OCRSetupFlowBanner(self)
        layout.addWidget(self.flow_banner)
        self.requirements_card = OCRSystemRequirementsCard(
            "Heavy VLM · 3.34B params (6.23 GB BF16 weights) · API Server or CUDA GPU",
            parent=self,
            sections=[
                (
                    "API Server Mode (SGLang / vLLM / Baidu Cloud — Recommended)",
                    [
                        ("OS", "Windows / macOS / Linux", "Windows / macOS / Linux"),
                        ("Local CPU / GPU", "Minimal locally (compute runs on server)", "Minimal locally"),
                        ("Local RAM", "Minimal locally", "Minimal locally"),
                        ("Local Storage", "0 MB local models", "0 MB local models"),
                        ("Network", "Local LAN or internet to SGLang / vLLM server", "Low-latency connection to GPU server"),
                    ],
                ),
                (
                    "Local Mode (Transformers on this PC — Heavy)",
                    [
                        ("OS", "Windows / Linux (64-bit)", "Linux / Windows (64-bit)"),
                        ("CPU", "4-core 64-bit CPU", "6+ core CPU"),
                        ("RAM", "16 GB system RAM", "16-32 GB system RAM"),
                        ("GPU / VRAM", "NVIDIA CUDA GPU, 8+ GB VRAM (6.23 GB BF16 weights)", "NVIDIA CUDA 12-24+ GB VRAM (tested by Baidu on A800-80GB)"),
                        ("Storage", "~11 GB (CUDA PyTorch runtime + 6.23 GB weights)", "12+ GB SSD for faster model loading"),
                    ],
                ),
            ],
            sources=[
                ("Hugging Face Model Card", "https://huggingface.co/baidu/Unlimited-OCR-2"),
                ("Unlimited-OCR GitHub", "https://github.com/baidu/Unlimited-OCR"),
                ("About uv", "https://docs.astral.sh/uv/getting-started/installation/"),
            ],
        )
        layout.addWidget(self.requirements_card)

        # Execution mode selector sits first because server vs local switches Step 1.
        mode_group = QGroupBox("Execution Mode", self)
        mode_form = QFormLayout(mode_group)

        self.mode_combo = ComboBox(mode_group)
        self.mode_combo.setObjectName("unlimited_ocr_mode")
        self.mode_combo.addItem("API Server (SGLang / vLLM / Cloud)", userData="server")
        self.mode_combo.addItem("Local Transformers (uv runtime)", userData="local")
        saved_mode = str(dialog.s.get("unlimited_ocr_mode", "server"))
        self.mode_combo.setCurrentIndex(max(0, self.mode_combo.findData(saved_mode)))
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        mode_form.addRow("Execution mode:", self.mode_combo)
        self.controls.append(self.mode_combo)
        layout.addWidget(mode_group)

        # Compute device selection sits BEFORE Step 1: Runtime (matching PaddleOCR / EasyOCR).
        self.device_group = QGroupBox("Compute Device", self)
        device_layout = QVBoxLayout(self.device_group)
        device_layout.setSpacing(6)
        self.device_tabs = SegmentedWidget(self.device_group)
        self.device_tabs.setObjectName("unlimited_ocr_device_tabs")
        self.device_tabs.addItem(
            routeKey="cpu",
            text="CPU",
            onClick=lambda _checked=False: self._select_device("cpu", persist=True),
        )
        self.device_tabs.addItem(
            routeKey="cuda",
            text="GPU (CUDA)",
            onClick=lambda _checked=False: self._select_device("cuda", persist=True),
        )
        device_layout.addWidget(self.device_tabs)
        self.device_hint = QLabel(self.device_group)
        self.device_hint.setWordWrap(True)
        device_layout.addWidget(self.device_hint)
        saved_device = str(dialog.s.get("unlimited_ocr_device", "cuda") or "cuda").strip().lower()
        self._selected_device = "cpu" if saved_device == "cpu" else "cuda"
        self.device_tabs.setCurrentItem(self._selected_device)
        self._update_device_hint()
        self.controls.append(self.device_tabs)
        layout.addWidget(self.device_group)

        # Step 1 (Server mode): Server connection
        self.server_group = QGroupBox("Step 1: Server Connection", self)
        sform = QFormLayout(self.server_group)
        self.base_url = LineEdit(self.server_group)
        self.base_url.setObjectName("unlimited_ocr_base_url")
        self.base_url.setText(str(dialog.s.get("unlimited_ocr_base_url", "http://127.0.0.1:10000")))
        self.base_url.setPlaceholderText("http://127.0.0.1:10000")
        self.base_url.textChanged.connect(lambda v: self.schedule_save("base_url", v.strip()))
        self.base_url.editingFinished.connect(self.flush_pending_saves)
        self._row_url_lbl = QLabel("Server URL:", self.server_group)
        sform.addRow(self._row_url_lbl, self.base_url)
        self.controls.append(self.base_url)

        self.api_key = PasswordLineEdit(self.server_group)
        self.api_key.setObjectName("unlimited_ocr_api_key")
        self.api_key.setText(str(dialog.s.get("unlimited_ocr_api_key", "")))
        self.api_key.setPlaceholderText("Optional (leave empty for local SGLang / vLLM)")
        self.api_key.textChanged.connect(lambda v: self.schedule_save("api_key", v.strip()))
        self.api_key.editingFinished.connect(self.flush_pending_saves)
        self._row_key_lbl = QLabel("API key:", self.server_group)
        sform.addRow(self._row_key_lbl, self.api_key)
        self.controls.append(self.api_key)
        layout.addWidget(self.server_group)

        # Step 1 (Local mode): Runtime (mirrors NeuralOCRSettings Step 1)
        self.local_group = QGroupBox("Step 1: Runtime", self)
        lform = QFormLayout(self.local_group)

        self.runtime_status = QLabel("Checking runtime…", self.local_group)
        self.runtime_status.setWordWrap(True)
        lform.addRow("Status:", self.runtime_status)

        self.runtime_dir = LineEdit(self.local_group)
        self.runtime_dir.setText(str(dialog.s.get("unlimited_ocr_runtime_directory", "")))
        self.runtime_dir.setPlaceholderText("Follows app-managed uv location (or default app data)")
        self.runtime_dir.editingFinished.connect(lambda: self.save("runtime_directory", self.runtime_dir.text().strip()))
        btn_browse = PushButton("Browse…", self.local_group)
        btn_browse.clicked.connect(self._browse_runtime_dir)
        btn_open = PushButton("Open folder", self.local_group)
        btn_open.clicked.connect(self._open_runtime_dir)
        dir_row = QHBoxLayout()
        dir_row.setContentsMargins(0, 0, 0, 0)
        dir_row.addWidget(self.runtime_dir, 1)
        dir_row.addWidget(btn_browse)
        dir_row.addWidget(btn_open)
        lform.addRow("Runtime directory:", dir_row)
        self.controls.extend([self.runtime_dir, btn_browse, btn_open])

        self.runtime_path_label = QLabel("", self.local_group)
        self.runtime_path_label.setWordWrap(True)
        lform.addRow("Location:", self.runtime_path_label)

        self.version_combo = ComboBox(self.local_group)
        self.version_combo.setObjectName("unlimited_ocr_runtime_version")
        cached_versions, cached_latest, _ = read_cached_versions(UNLIMITED_OCR_ENGINE)
        self._populate_versions(
            cached_versions or [UNLIMITED_OCR_RECOMMENDED_TRANSFORMERS],
            latest_version=cached_latest,
        )
        saved_ver = str(
            dialog.s.get("unlimited_ocr_runtime_version", UNLIMITED_OCR_RECOMMENDED_TRANSFORMERS)
            or UNLIMITED_OCR_RECOMMENDED_TRANSFORMERS
        )
        if self.version_combo.findData(saved_ver) < 0:
            self.version_combo.addItem(saved_ver, userData=saved_ver)
        self.version_combo.setCurrentIndex(max(0, self.version_combo.findData(saved_ver)))
        self.version_combo.currentIndexChanged.connect(self._on_version_changed)
        lform.addRow("Version (transformers):", self.version_combo)
        self.controls.append(self.version_combo)

        rt_btns = QHBoxLayout()
        rt_btns.setContentsMargins(0, 0, 0, 0)
        self.install_button = PushButton("Install runtime with uv", self.local_group)
        self.install_button.clicked.connect(self.install_runtime)
        self.check_updates_button = PushButton("Check for updates", self.local_group)
        self.check_updates_button.clicked.connect(lambda: self.service.check_updates(UNLIMITED_OCR_ENGINE))
        self.uninstall_button = PushButton("Uninstall runtime", self.local_group)
        self.uninstall_button.clicked.connect(self.uninstall_runtime)
        rt_btns.addWidget(self.install_button)
        rt_btns.addWidget(self.check_updates_button)
        rt_btns.addWidget(self.uninstall_button)
        rt_btns.addStretch(1)
        lform.addRow(rt_btns)
        self.controls.append(self.check_updates_button)

        uv_row = QHBoxLayout()
        uv_row.setContentsMargins(0, 0, 0, 0)
        uv_row.setSpacing(8)
        self.uv_status_label = QLabel("", self.local_group)
        self.uv_status_label.setWordWrap(True)
        self.uv_help_link = HyperlinkLabel("Install uv →", self.local_group)
        self.uv_help_link.setUrl("https://docs.astral.sh/uv/getting-started/installation/")
        uv_row.addWidget(self.uv_status_label, 1)
        uv_row.addWidget(self.uv_help_link)
        lform.addRow("uv:", uv_row)
        layout.addWidget(self.local_group)

        # Step 2: Model (mirrors NeuralOCRSettings Step 2)
        self.models_group = QGroupBox("Step 2: Model", self)
        mform = QFormLayout(self.models_group)
        self.models_step_hint = QLabel("", self.models_group)
        self.models_step_hint.setWordWrap(True)
        self.models_step_hint.setStyleSheet("color: #f59e0b; font-weight: 600;")
        self.models_step_hint.hide()
        mform.addRow(self.models_step_hint)

        self.model_selector = OCRModelSelectorWidget(
            UNLIMITED_OCR_ENGINE,
            default_model_id="baidu/Unlimited-OCR-2",
            parent=self.models_group,
        )
        saved_model = str(dialog.s.get("unlimited_ocr_model", "baidu/Unlimited-OCR-2") or "baidu/Unlimited-OCR-2")
        self.model_selector.select_id(saved_model)
        self.model_selector.model_changed.connect(lambda v: self.save("model", v.strip()))
        self.model_selector.refresh_requested.connect(self.fetch_models)
        self.model_selector.catalog_updated.connect(lambda: self.save("model", self.model_selector.selected_id()))
        self.model_combo = self.model_selector.combo
        self.model_combo.setObjectName("unlimited_ocr_model")
        self.btn_fetch_models = self.model_selector.refresh_button
        mform.addRow("OCR model:", self.model_selector)
        self.controls.extend([self.model_combo, self.model_selector.add_button])

        self._row_downloaded_lbl = QLabel("Downloaded:", self.models_group)
        self.models_status = QLabel("None", self.models_group)
        self.models_status.setWordWrap(True)
        mform.addRow(self._row_downloaded_lbl, self.models_status)

        self._row_cache_lbl = QLabel("Model cache:", self.models_group)
        cache_row = QWidget(self.models_group)
        cache_layout = QHBoxLayout(cache_row)
        cache_layout.setContentsMargins(0, 0, 0, 0)
        self.cache_path_label = QLabel("", cache_row)
        self.cache_path_label.setWordWrap(True)
        self.open_cache_button = PushButton("Open folder", cache_row)
        self.open_cache_button.clicked.connect(self._open_cache_dir)
        cache_layout.addWidget(self.cache_path_label, 1)
        cache_layout.addWidget(self.open_cache_button)
        self._cache_row_widget = cache_row
        mform.addRow(self._row_cache_lbl, cache_row)
        self.controls.append(self.open_cache_button)

        self._download_actions_row = QWidget(self.models_group)
        dl_layout = QHBoxLayout(self._download_actions_row)
        dl_layout.setContentsMargins(0, 0, 0, 0)
        self.download_model_button = PushButton("Download model", self._download_actions_row)
        self.download_model_button.setToolTip(
            "Pre-download the selected Hugging Face model into the shared local cache before capturing"
        )
        self.download_model_button.clicked.connect(self.download_model)
        dl_layout.addWidget(self.download_model_button)
        dl_layout.addStretch(1)
        mform.addRow(self._download_actions_row)
        layout.addWidget(self.models_group)

        # Setup status & console group (mirrors NeuralOCRSettings Setup status)
        activity_group = QGroupBox("Setup status", self)
        activity_layout = QVBoxLayout(activity_group)
        self.progress = IndeterminateProgressBar(activity_group)
        activity_layout.addWidget(self.progress)
        self.download_card = OCRDownloadProgressCard(UNLIMITED_OCR_ENGINE, self.service, activity_group)
        activity_layout.addWidget(self.download_card)
        self.status = BodyLabel(activity_group)
        self.status.setWordWrap(True)
        activity_layout.addWidget(self.status)
        self.message = BodyLabel(activity_group)
        self.message.setWordWrap(True)
        activity_layout.addWidget(self.message)
        self.console = OCRSetupConsole("Unlimited OCR setup output", activity_group)
        activity_layout.addWidget(self.console)

        actions = QHBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        self.test_button = PrimaryPushButton("Test connection", activity_group)
        self.test_button.clicked.connect(self.test_connection)
        self.refresh_button = PushButton("Refresh", activity_group)
        self.refresh_button.clicked.connect(lambda: self.service.refresh(UNLIMITED_OCR_ENGINE))
        self.cancel_button = PushButton("Cancel", activity_group)
        self.cancel_button.clicked.connect(self.cancel)
        actions.addWidget(self.test_button)
        actions.addWidget(self.refresh_button)
        actions.addWidget(self.cancel_button)
        actions.addStretch(1)
        activity_layout.addLayout(actions)
        layout.addWidget(activity_group)

        # Performance and recognition (mirrors NeuralOCRSettings)
        tuning_group = QGroupBox("Performance and recognition", self)
        tform = QFormLayout(tuning_group)

        self.max_tokens = SpinBox(tuning_group)
        self.max_tokens.setRange(256, 32000)
        self.max_tokens.setSingleStep(512)
        self.max_tokens.setValue(int(dialog.s.get("unlimited_ocr_max_tokens", 8000)))
        self.max_tokens.valueChanged.connect(lambda v: self.schedule_save("max_tokens", int(v)))
        self.max_tokens.editingFinished.connect(self.flush_pending_saves)
        tform.addRow("Max tokens:", self.max_tokens)
        self.controls.append(self.max_tokens)

        self.timeout = SpinBox(tuning_group)
        self.timeout.setRange(10, 900)
        self.timeout.setValue(int(dialog.s.get("unlimited_ocr_timeout", 120)))
        self.timeout.valueChanged.connect(lambda v: self.schedule_save("timeout", int(v)))
        self.timeout.editingFinished.connect(self.flush_pending_saves)
        tform.addRow("Timeout (seconds):", self.timeout)
        self.controls.append(self.timeout)

        self.crop_mode = CheckBox("Enable Gundam dynamic tiling (crop_mode)", tuning_group)
        self.crop_mode.setChecked(bool(dialog.s.get("unlimited_ocr_crop_mode", True)))
        self.crop_mode.toggled.connect(lambda v: self.save("crop_mode", bool(v)))
        tform.addRow("", self.crop_mode)
        self.controls.append(self.crop_mode)
        layout.addWidget(tuning_group)
        self.preprocessing_card = OCRPreprocessingCard(UNLIMITED_OCR_ENGINE, dialog.s, parent=self)
        layout.addWidget(self.preprocessing_card)
        layout.addStretch(1)

        self.service.changed.connect(self.refresh)
        self.service.busy_changed.connect(self.refresh)
        self.service.progress.connect(self.on_progress)
        self.service.operation_finished.connect(self.on_finished)
        if hasattr(self.service, "update_checked"):
            self.service.update_checked.connect(self.on_update_checked)
        if hasattr(self.service, "models_catalog_loaded"):
            self.service.models_catalog_loaded.connect(self.on_models_catalog_loaded)
        self.refresh()

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        QTimer.singleShot(0, self._schedule_background_catalogs)

    def _schedule_background_catalogs(self) -> None:
        if not self.isVisible():
            return
        if hasattr(self.service, "ensure_models_loaded"):
            self.service.ensure_models_loaded(UNLIMITED_OCR_ENGINE)

    def on_models_catalog_loaded(self, engine: str, payload: object) -> None:
        """Update the Unlimited OCR selector when cached/live models arrive."""
        if engine != UNLIMITED_OCR_ENGINE:
            return
        self.model_selector.apply_catalog_payload(payload)

    def _populate_versions(self, versions: list[str], *, latest_version: str = "") -> None:
        selected = str(
            self.version_combo.currentData()
            or self.dialog.s.get("unlimited_ocr_runtime_version", UNLIMITED_OCR_RECOMMENDED_TRANSFORMERS)
            or UNLIMITED_OCR_RECOMMENDED_TRANSFORMERS
        )
        self.version_combo.blockSignals(True)
        self.version_combo.clear()
        self.version_combo.addItem(
            f"Recommended ({UNLIMITED_OCR_RECOMMENDED_TRANSFORMERS})",
            userData=UNLIMITED_OCR_RECOMMENDED_TRANSFORMERS,
        )
        latest_label = f"Latest ({latest_version})" if latest_version else "Latest"
        self.version_combo.addItem(latest_label, userData="latest")
        seen = {UNLIMITED_OCR_RECOMMENDED_TRANSFORMERS, "latest"}
        for ver in versions:
            if ver and ver not in seen:
                seen.add(ver)
                self.version_combo.addItem(ver, userData=ver)
        idx = self.version_combo.findData(selected)
        if idx < 0:
            self.version_combo.addItem(selected, userData=selected)
            idx = self.version_combo.findData(selected)
        self.version_combo.setCurrentIndex(max(0, idx))
        self.version_combo.blockSignals(False)

    def _on_version_changed(self, _index: int) -> None:
        val = str(self.version_combo.currentData() or UNLIMITED_OCR_RECOMMENDED_TRANSFORMERS)
        self.save("runtime_version", val)

    def on_update_checked(self, engine: str, payload: object) -> None:
        if engine != UNLIMITED_OCR_ENGINE or not isinstance(payload, dict):
            return
        versions = [str(v) for v in payload.get("available_versions", []) if isinstance(v, str)]
        latest = str(payload.get("latest_version", "")).strip()
        if versions:
            self._populate_versions(versions, latest_version=latest)
        installed = str(payload.get("installed_version", "")).strip()
        if installed and latest and installed != latest:
            msg = f"Update available: transformers {installed} → {latest} (recommended: {UNLIMITED_OCR_RECOMMENDED_TRANSFORMERS})."
        elif latest:
            msg = f"Fetched {len(versions)} versions (latest: {latest}, recommended: {UNLIMITED_OCR_RECOMMENDED_TRANSFORMERS})."
        else:
            msg = "Checked for updates."
        self.message.setText(msg)
        self.console.append_line(msg)

    def fetch_models(self) -> None:
        """Fetch available Unlimited OCR model IDs off the GUI thread via ``OCRController``."""
        self.btn_fetch_models.setEnabled(False)
        self.message.setText("Fetching available Unlimited OCR model IDs…")
        if hasattr(self.service, "ensure_models_loaded"):
            self.service.ensure_models_loaded(UNLIMITED_OCR_ENGINE, force=True)

    def _update_device_hint(self) -> None:
        if self._selected_device == "cpu":
            self.device_hint.setText(
                "CPU mode installs the CPU PyTorch + transformers runtime into its own folder "
                "(no GPU required, much slower on 3B models). CPU and GPU runtimes can coexist side by side "
                "and share downloaded Hugging Face model weights."
            )
        else:
            self.device_hint.setText(
                "GPU (CUDA) mode installs CUDA-enabled PyTorch + Triton into a separate GPU folder "
                "(NVIDIA CUDA GPU required). CPU and GPU runtimes coexist independently and share model weights."
            )

    def _select_device(self, value: str, *, persist: bool = True) -> None:
        normalized = "cpu" if str(value or "").strip().lower() == "cpu" else "cuda"
        self._selected_device = normalized
        self.device_tabs.setCurrentItem(normalized)
        self._update_device_hint()
        if persist:
            self.save("device", normalized)
            self.service.refresh(UNLIMITED_OCR_ENGINE)
            self.refresh()

    def _on_mode_changed(self, _index: int) -> None:
        mode = str(self.mode_combo.currentData() or "server")
        self.save("mode", mode)
        self.refresh()

    def schedule_save(self, key: str, value: object) -> None:
        self._pending_saves[key] = value
        self._save_debouncer.trigger()

    def flush_pending_saves(self) -> None:
        self._save_debouncer.cancel()
        if not self._pending_saves:
            return
        pending = dict(self._pending_saves)
        self._pending_saves.clear()
        changed = False
        invalidated = False
        for key, value in pending.items():
            full_key = f"unlimited_ocr_{key}"
            if self.dialog.s.get(full_key) != value:
                self.dialog.s.set(full_key, value)
                changed = True
                if key in {"mode", "base_url", "api_key", "model", "crop_mode", "device"}:
                    invalidated = True
        if invalidated:
            self.dialog.s.set("unlimited_ocr_verified_config", "")
        if changed:
            self.service.changed.emit()

    def save(self, key: str, value: object) -> None:
        self._pending_saves.pop(key, None)
        full_key = f"unlimited_ocr_{key}"
        if self.dialog.s.get(full_key) != value:
            self.dialog.s.set(full_key, value)
            if key in {"mode", "base_url", "api_key", "model", "crop_mode", "device"}:
                self.dialog.s.set("unlimited_ocr_verified_config", "")
            self.service.changed.emit()

    def selected_device(self) -> str:
        """Return the active compute device key ('cpu' or 'cuda')."""
        return self._selected_device

    def _browse_runtime_dir(self) -> None:
        current = str(unlimited_ocr_runtime_directory(self.runtime_dir.text().strip(), self.selected_device()).parent)
        chosen = QFileDialog.getExistingDirectory(self, "Choose Unlimited OCR Runtime Directory", current)
        if chosen:
            self.runtime_dir.setText(chosen)
            self.save("runtime_directory", chosen)

    def _open_runtime_dir(self) -> None:
        path = unlimited_ocr_runtime_directory(self.runtime_dir.text().strip(), self.selected_device())
        target = path if path.is_dir() else path.parent
        target.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    def _open_cache_dir(self) -> None:
        path = unlimited_ocr_hf_cache_directory(self.runtime_dir.text().strip())
        path.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def install_runtime(self) -> None:
        if find_uv() is None:
            box = MessageBox(
                "Install uv for Screen Translate?",
                "uv creates the isolated Python environment for Unlimited OCR.\n\n"
                "Download it using Astral's official installer and continue setup?\n\n"
                f"App data directory:\n{uv_directory()}",
                self.window(),
            )
            box.yesButton.setText("Install uv and continue")
            box.cancelButton.setText("Cancel")
            if not box.exec():
                return
        self.service.install(UNLIMITED_OCR_ENGINE)

    def download_model(self) -> None:
        self.save("model", self.model_selector.selected_id())
        self.service.download_unlimited_ocr_model()

    def uninstall_runtime(self) -> None:
        dev = self.selected_device()
        path = unlimited_ocr_runtime_directory(self.runtime_dir.text().strip(), dev)
        dev_label = "GPU (CUDA)" if dev == "cuda" else "CPU"
        if not confirm_action(
            self,
            f"Uninstall Unlimited OCR {dev_label} runtime?",
            f"Remove the isolated Unlimited OCR {dev_label} environment in:\n{path}\n\n"
            "Shared cached model weights will be preserved.",
            yes_text="Uninstall",
        ):
            return
        self.service.uninstall(UNLIMITED_OCR_ENGINE)

    def test_connection(self) -> None:
        self.flush_pending_saves()
        self.save("base_url", self.base_url.text().strip())
        self.save("api_key", self.api_key.text().strip())
        self.save("model", self.model_selector.selected_id())
        self.service.test_unlimited_ocr()

    def cancel(self) -> None:
        self.service.cancel()
        self.message.setText("Cancelling…")

    def refresh(self, *_args: object) -> None:
        busy = self.service.busy
        mode = str(self.dialog.s.get("unlimited_ocr_mode", "server"))
        is_server = mode == "server"
        self.device_group.setVisible(not is_server)
        self.server_group.setVisible(is_server)
        self._row_url_lbl.setVisible(is_server)
        self.base_url.setVisible(is_server)
        self._row_key_lbl.setVisible(is_server)
        self.api_key.setVisible(is_server)
        self.local_group.setVisible(not is_server)
        self._row_downloaded_lbl.setVisible(not is_server)
        self.models_status.setVisible(not is_server)
        self._row_cache_lbl.setVisible(not is_server)
        self._cache_row_widget.setVisible(not is_server)
        self._download_actions_row.setVisible(not is_server)

        custom_rt_dir = str(self.dialog.s.get("unlimited_ocr_runtime_directory", ""))
        selected_dev = self.selected_device()
        dev_label = "GPU (CUDA)" if selected_dev == "cuda" else "CPU"
        resolved_rt = unlimited_ocr_runtime_directory(custom_rt_dir, selected_dev)
        rt_ready = unlimited_ocr_runtime_ready(custom_rt_dir, selected_dev)
        self.preprocessing_card.set_engine_ready(
            bool(self.service.is_ready(UNLIMITED_OCR_ENGINE) or (not is_server and rt_ready)),
            busy=busy,
        )
        rt_info = read_unlimited_ocr_runtime_info(custom_rt_dir, selected_dev) if rt_ready else {}
        hf_cache = unlimited_ocr_hf_cache_directory(custom_rt_dir)
        self.runtime_path_label.setText(str(resolved_rt))
        self.cache_path_label.setText(str(hf_cache))
        downloaded_models = installed_unlimited_ocr_models(custom_rt_dir) if not is_server else []
        self.models_status.setText(", ".join(downloaded_models) or "None")
        if not is_server and rt_ready and not downloaded_models:
            self.models_step_hint.setText(
                "⚠ Next step: Click Download model below to cache a Hugging Face model before capturing."
            )
            self.models_step_hint.show()
        else:
            self.models_step_hint.hide()
        if rt_ready:
            details = [dev_label]
            if rt_info.get("version"):
                details.append(f"transformers {rt_info['version']}")
            if rt_info.get("python"):
                details.append(f"Python {rt_info['python']}")
            suffix = f" ({' · '.join(details)})"
            self.runtime_status.setText(f"Installed{suffix}")
        else:
            self.runtime_status.setText(f"Not installed ({dev_label})")
        uv_exe = find_uv()
        if uv_exe:
            self.uv_status_label.setText(f"Installed ({uv_exe})")
            self.uv_help_link.setText("uv documentation")
        else:
            self.uv_status_label.setText(
                "uv is not installed. Please install uv first, or click Install runtime with uv to install a private copy."
            )
            self.uv_help_link.setText("Install uv →")

        self.install_button.setText(
            f"Reinstall {dev_label} runtime with uv" if rt_ready else f"Install {dev_label} runtime with uv"
        )
        self.install_button.setEnabled(not busy)
        self.download_model_button.setEnabled(not busy and rt_ready)
        self.uninstall_button.setEnabled(not busy and rt_ready)
        self.test_button.setText("Test server connection" if is_server else "Verify local runtime")
        self.test_button.setEnabled(not busy and not self.service.unlimited_ocr_config().validation_error())
        self.refresh_button.setEnabled(not busy)
        self.cancel_button.setEnabled(busy)
        self.progress.setVisible(busy and not self.download_card.is_active())
        other_notice = self.service.busy_notice_for(UNLIMITED_OCR_ENGINE)
        if other_notice:
            self.message.setText(other_notice)
        elif not busy and self.message.text().startswith("Currently setting up "):
            self.message.setText("")
        self.status.setText(
            self.service.readiness_reason(UNLIMITED_OCR_ENGINE) or "Ready for Unlimited OCR."
        )
        cfg = self.service.unlimited_ocr_config()
        is_ready_all = self.service.is_ready(UNLIMITED_OCR_ENGINE)
        if is_server:
            valid = not bool(cfg.validation_error())
            model_short = cfg.model.strip() or "No model"
            step1 = (
                "Step 1 · Server & Model",
                f"Configured ({model_short})" if valid else "Enter URL & model ID",
                "done" if valid else "active",
            )
            step2 = (
                "Step 2 · Verify Connection",
                "Verified" if is_ready_all else ("Click Test server connection" if valid else "Waiting for Step 1"),
                "done" if is_ready_all else ("warning" if valid else "pending"),
            )
            step3 = (
                "Ready",
                "Ready to capture" if is_ready_all else "Complete Step 1 & 2",
                "done" if is_ready_all else "pending",
            )
        else:
            ver_bits = []
            if rt_info.get("version"):
                ver_bits.append(f"v{rt_info['version']}")
            if rt_info.get("python"):
                ver_bits.append(f"Py {rt_info['python']}")
            ver_suffix = f" · {' / '.join(ver_bits)}" if ver_bits else ""
            step1 = (
                "Step 1 · uv Runtime",
                f"Installed{ver_suffix}" if rt_ready else "Not installed",
                "done" if rt_ready else "active",
            )
            hf_cache = unlimited_ocr_hf_cache_directory(custom_rt_dir)
            has_cached_model = (hf_cache / "hub").is_dir() and any((hf_cache / "hub").iterdir())
            if not has_cached_model:
                legacy_hub = resolved_rt / "hf_cache" / "hub"
                has_cached_model = legacy_hub.is_dir() and any(legacy_hub.iterdir())
            step2 = (
                "Step 2 · Model Weights",
                f"Cached ({cfg.model.strip() or 'model'})"
                if has_cached_model
                else ("Click Download model" if rt_ready else "Waiting for Step 1"),
                "done" if has_cached_model else ("warning" if rt_ready else "pending"),
            )
            step3 = (
                "Ready",
                "Ready to capture" if is_ready_all else "Install runtime first",
                "done" if is_ready_all else "pending",
            )
        self.flow_banner.set_steps([step1, step2, step3])
        self.model_selector.set_busy(busy)
        for control in self.controls:
            control.setEnabled(not busy)

    def on_progress(self, engine: str, message: str) -> None:
        if engine == UNLIMITED_OCR_ENGINE:
            self.message.setStyleSheet("")
            self.message.setText(message)
            self.console.append_line(message)

    def on_finished(self, engine: str, action: str, error: str) -> None:
        if engine != UNLIMITED_OCR_ENGINE:
            return
        from PyQt6.QtCore import Qt
        from qfluentwidgets import InfoBar, InfoBarPosition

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
                        title=f"Unlimited OCR {action_label.lower()} failed",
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
