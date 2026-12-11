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
    SpinBox,
)

from screen_translate.core.ocr.catalog import UNLIMITED_OCR_ENGINE, read_cached_versions
from screen_translate.core.ocr.unlimited_ocr import (
    UNLIMITED_OCR_RECOMMENDED_TRANSFORMERS,
    read_unlimited_ocr_runtime_info,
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

        # Execution Mode & Model group
        conn_group = QGroupBox("Connection && Model", self)
        form = QFormLayout(conn_group)

        self.mode_combo = ComboBox(conn_group)
        self.mode_combo.setObjectName("unlimited_ocr_mode")
        self.mode_combo.addItem("API Server (SGLang / vLLM / Cloud)", userData="server")
        self.mode_combo.addItem("Local Transformers (uv runtime)", userData="local")
        saved_mode = str(dialog.s.get("unlimited_ocr_mode", "server"))
        self.mode_combo.setCurrentIndex(max(0, self.mode_combo.findData(saved_mode)))
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        form.addRow("Execution mode:", self.mode_combo)
        self.controls.append(self.mode_combo)

        self.model_selector = OCRModelSelectorWidget(
            UNLIMITED_OCR_ENGINE,
            default_model_id="baidu/Unlimited-OCR-2",
            parent=conn_group,
        )
        saved_model = str(dialog.s.get("unlimited_ocr_model", "baidu/Unlimited-OCR-2") or "baidu/Unlimited-OCR-2")
        self.model_selector.select_id(saved_model)
        self.model_selector.model_changed.connect(lambda v: self.save("model", v.strip()))
        self.model_selector.refresh_requested.connect(self.fetch_models)
        self.model_selector.catalog_updated.connect(lambda: self.save("model", self.model_selector.selected_id()))
        self.model_combo = self.model_selector.combo
        self.model_combo.setObjectName("unlimited_ocr_model")
        self.btn_fetch_models = self.model_selector.refresh_button
        form.addRow("Model ID:", self.model_selector)
        self.controls.extend([self.model_combo, self.model_selector.add_button])

        # Server-only fields
        self.base_url = LineEdit(conn_group)
        self.base_url.setObjectName("unlimited_ocr_base_url")
        self.base_url.setText(str(dialog.s.get("unlimited_ocr_base_url", "http://127.0.0.1:10000")))
        self.base_url.setPlaceholderText("http://127.0.0.1:10000")
        self.base_url.textChanged.connect(lambda v: self.schedule_save("base_url", v.strip()))
        self.base_url.editingFinished.connect(self.flush_pending_saves)
        self._row_url_lbl = QLabel("Server URL:", conn_group)
        form.addRow(self._row_url_lbl, self.base_url)
        self.controls.append(self.base_url)

        self.api_key = PasswordLineEdit(conn_group)
        self.api_key.setObjectName("unlimited_ocr_api_key")
        self.api_key.setText(str(dialog.s.get("unlimited_ocr_api_key", "")))
        self.api_key.setPlaceholderText("Optional (leave empty for local SGLang / vLLM)")
        self.api_key.textChanged.connect(lambda v: self.schedule_save("api_key", v.strip()))
        self.api_key.editingFinished.connect(self.flush_pending_saves)
        self._row_key_lbl = QLabel("API key:", conn_group)
        form.addRow(self._row_key_lbl, self.api_key)
        self.controls.append(self.api_key)

        self.crop_mode = CheckBox("Enable Gundam dynamic tiling (crop_mode)", conn_group)
        self.crop_mode.setChecked(bool(dialog.s.get("unlimited_ocr_crop_mode", True)))
        self.crop_mode.toggled.connect(lambda v: self.save("crop_mode", bool(v)))
        form.addRow("", self.crop_mode)
        self.controls.append(self.crop_mode)

        self.max_tokens = SpinBox(conn_group)
        self.max_tokens.setRange(256, 32000)
        self.max_tokens.setSingleStep(512)
        self.max_tokens.setValue(int(dialog.s.get("unlimited_ocr_max_tokens", 8000)))
        self.max_tokens.valueChanged.connect(lambda v: self.schedule_save("max_tokens", int(v)))
        self.max_tokens.editingFinished.connect(self.flush_pending_saves)
        form.addRow("Max tokens:", self.max_tokens)
        self.controls.append(self.max_tokens)

        self.timeout = SpinBox(conn_group)
        self.timeout.setRange(10, 900)
        self.timeout.setValue(int(dialog.s.get("unlimited_ocr_timeout", 120)))
        self.timeout.valueChanged.connect(lambda v: self.schedule_save("timeout", int(v)))
        self.timeout.editingFinished.connect(self.flush_pending_saves)
        form.addRow("Timeout (seconds):", self.timeout)
        self.controls.append(self.timeout)

        links_row = QHBoxLayout()
        gh_link = HyperlinkLabel("baidu/Unlimited-OCR on GitHub", conn_group)
        gh_link.setUrl("https://github.com/baidu/Unlimited-OCR")
        hf_link = HyperlinkLabel("Unlimited-OCR-2 on Hugging Face", conn_group)
        hf_link.setUrl("https://huggingface.co/baidu/Unlimited-OCR-2")
        links_row.addWidget(gh_link)
        links_row.addWidget(hf_link)
        links_row.addStretch(1)
        form.addRow(links_row)
        layout.addWidget(conn_group)

        # Local uv runtime group (shown when mode == "local")
        self.local_group = QGroupBox("Local Transformers Runtime (uv)", self)
        lform = QFormLayout(self.local_group)

        self.device_combo = ComboBox(self.local_group)
        self.device_combo.addItems(["cuda", "cpu"])
        self.device_combo.setCurrentText(str(dialog.s.get("unlimited_ocr_device", "cuda")))
        self.device_combo.currentTextChanged.connect(lambda v: self.save("device", v))
        lform.addRow("Device:", self.device_combo)
        self.controls.append(self.device_combo)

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
        lform.addRow("Runtime version (transformers):", self.version_combo)
        self.controls.append(self.version_combo)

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
        lform.addRow("Download location:", self.runtime_path_label)

        self.cache_path_label = QLabel("", self.local_group)
        self.cache_path_label.setWordWrap(True)
        lform.addRow("Model cache:", self.cache_path_label)

        self.runtime_status = QLabel("", self.local_group)
        self.runtime_status.setWordWrap(True)
        lform.addRow("Runtime status:", self.runtime_status)

        uv_row = QHBoxLayout()
        uv_row.setContentsMargins(0, 0, 0, 0)
        self.uv_status_label = QLabel("", self.local_group)
        self.uv_status_label.setWordWrap(True)
        self.uv_help_link = HyperlinkLabel("Install uv →", self.local_group)
        self.uv_help_link.setUrl("https://docs.astral.sh/uv/getting-started/installation/")
        uv_row.addWidget(self.uv_status_label, 1)
        uv_row.addWidget(self.uv_help_link)
        lform.addRow("uv:", uv_row)

        rt_btns = QHBoxLayout()
        self.install_button = PushButton("Install runtime with uv", self.local_group)
        self.install_button.clicked.connect(self.install_runtime)
        self.check_updates_button = PushButton("Check for updates", self.local_group)
        self.check_updates_button.clicked.connect(lambda: self.service.check_updates(UNLIMITED_OCR_ENGINE))
        self.download_model_button = PushButton("Download model", self.local_group)
        self.download_model_button.setToolTip(
            "Pre-download the selected Hugging Face model into the local cache before capturing"
        )
        self.download_model_button.clicked.connect(self.download_model)
        self.uninstall_button = PushButton("Uninstall runtime", self.local_group)
        self.uninstall_button.clicked.connect(self.uninstall_runtime)
        rt_btns.addWidget(self.install_button)
        rt_btns.addWidget(self.check_updates_button)
        rt_btns.addWidget(self.download_model_button)
        rt_btns.addWidget(self.uninstall_button)
        rt_btns.addStretch(1)
        lform.addRow(rt_btns)
        self.controls.append(self.check_updates_button)
        layout.addWidget(self.local_group)

        # Setup status & console group (matching Tesseract and PaddleOCR/EasyOCR)
        activity_group = QGroupBox("Setup status", self)
        activity_layout = QVBoxLayout(activity_group)
        self.progress = IndeterminateProgressBar(activity_group)
        activity_layout.addWidget(self.progress)
        self.status = BodyLabel(activity_group)
        self.status.setWordWrap(True)
        activity_layout.addWidget(self.status)
        self.message = BodyLabel(activity_group)
        self.message.setWordWrap(True)
        activity_layout.addWidget(self.message)
        self.console = OCRSetupConsole("Unlimited OCR setup output", activity_group)
        activity_layout.addWidget(self.console)

        actions = QHBoxLayout()
        self.test_button = PrimaryPushButton("Test connection", activity_group)
        self.test_button.clicked.connect(self.test_connection)
        self.cancel_button = PushButton("Cancel", activity_group)
        self.cancel_button.clicked.connect(self.cancel)
        actions.addWidget(self.test_button)
        actions.addWidget(self.cancel_button)
        actions.addStretch(1)
        activity_layout.addLayout(actions)
        layout.addWidget(activity_group)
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

    def _browse_runtime_dir(self) -> None:
        current = str(unlimited_ocr_runtime_directory(self.runtime_dir.text().strip()).parent)
        chosen = QFileDialog.getExistingDirectory(self, "Choose Unlimited OCR Runtime Directory", current)
        if chosen:
            self.runtime_dir.setText(chosen)
            self.save("runtime_directory", chosen)

    def _open_runtime_dir(self) -> None:
        path = unlimited_ocr_runtime_directory(self.runtime_dir.text().strip())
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
        path = unlimited_ocr_runtime_directory(self.runtime_dir.text().strip())
        if not confirm_action(
            self,
            "Uninstall Unlimited OCR runtime?",
            f"Remove the isolated Unlimited OCR environment in:\n{path}",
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
        self._row_url_lbl.setVisible(is_server)
        self.base_url.setVisible(is_server)
        self._row_key_lbl.setVisible(is_server)
        self.api_key.setVisible(is_server)
        self.local_group.setVisible(not is_server)

        custom_rt_dir = str(self.dialog.s.get("unlimited_ocr_runtime_directory", ""))
        resolved_rt = unlimited_ocr_runtime_directory(custom_rt_dir)
        rt_ready = unlimited_ocr_runtime_ready(custom_rt_dir)
        rt_info = read_unlimited_ocr_runtime_info(custom_rt_dir) if rt_ready else {}
        self.runtime_path_label.setText(str(resolved_rt))
        self.cache_path_label.setText(str(resolved_rt / "hf_cache"))
        if rt_ready:
            details = []
            if rt_info.get("version"):
                details.append(f"transformers {rt_info['version']}")
            if rt_info.get("python"):
                details.append(f"Python {rt_info['python']}")
            suffix = f" ({' · '.join(details)})" if details else ""
            self.runtime_status.setText(f"Installed{suffix}")
        else:
            self.runtime_status.setText("Not installed")
        uv_exe = find_uv()
        if uv_exe:
            self.uv_status_label.setText(f"Installed ({uv_exe})")
            self.uv_help_link.setText("uv documentation")
        else:
            self.uv_status_label.setText(
                "uv is not installed. Please install uv first, or click Install runtime with uv to install a private copy."
            )
            self.uv_help_link.setText("Install uv →")

        self.install_button.setText("Reinstall runtime with uv" if rt_ready else "Install runtime with uv")
        self.install_button.setEnabled(not busy)
        self.download_model_button.setEnabled(not busy and rt_ready)
        self.uninstall_button.setEnabled(not busy and rt_ready)
        self.test_button.setText("Test server connection" if is_server else "Verify local runtime")
        self.test_button.setEnabled(not busy and not self.service.unlimited_ocr_config().validation_error())
        self.cancel_button.setEnabled(busy)
        self.progress.setVisible(busy)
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
            hf_cache = resolved_rt / "hf_cache"
            has_cached_model = hf_cache.is_dir() and any(hf_cache.iterdir())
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
