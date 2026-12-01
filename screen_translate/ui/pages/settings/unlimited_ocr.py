"""Shared onboarding and settings controls for Baidu Unlimited OCR Works."""

from __future__ import annotations

from typing import Any

from PyQt6.QtCore import QObject, QRunnable, QThreadPool, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CheckBox,
    ComboBox,
    EditableComboBox,
    HyperlinkLabel,
    IndeterminateProgressBar,
    LineEdit,
    MessageBox,
    PasswordLineEdit,
    PrimaryPushButton,
    PushButton,
    SpinBox,
)

from screen_translate.core.ocr.catalog import UNLIMITED_OCR_ENGINE
from screen_translate.core.ocr.unlimited_ocr import (
    UNLIMITED_OCR_MODELS,
    fetch_unlimited_ocr_models,
    unlimited_ocr_runtime_directory,
    unlimited_ocr_runtime_ready,
)
from screen_translate.core.ocr.uv_runtime import find_uv, uv_directory
from screen_translate.ui.widgets import InfoBannerCard, OCRSetupConsole, load_qta_icon

from .common import confirm_action


class _ModelFetchSignals(QObject):
    finished = pyqtSignal(list)
    failed = pyqtSignal(str)


class _ModelFetchWorker(QRunnable):
    def __init__(self, config: Any) -> None:
        super().__init__()
        self.config = config
        self.signals = _ModelFetchSignals()

    def run(self) -> None:
        try:
            models = fetch_unlimited_ocr_models(self.config)
            self.signals.finished.emit(models)
        except Exception as exc:
            self.signals.failed.emit(str(exc))


class UnlimitedOCRSettings(QWidget):
    """Configuration and setup UI for Baidu Unlimited OCR Works (Server or Local uv)."""

    def __init__(self, dialog: Any) -> None:
        super().__init__()
        self.dialog = dialog
        self.service = dialog.controller.ocr
        self.engine = UNLIMITED_OCR_ENGINE
        self.controls: list[QWidget] = []

        layout = QVBoxLayout(self)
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

        self.model_combo = EditableComboBox(conn_group)
        self.model_combo.setObjectName("unlimited_ocr_model")
        self.model_combo.addItems(list(UNLIMITED_OCR_MODELS))
        self.model_combo.setText(str(dialog.s.get("unlimited_ocr_model", "baidu/Unlimited-OCR-2")))
        self.model_combo.textChanged.connect(lambda v: self.save("model", v.strip()))
        self.btn_fetch_models = PushButton("Fetch models", conn_group)
        self.btn_fetch_models.setObjectName("unlimited_ocr_fetch_models")
        self.btn_fetch_models.setIcon(load_qta_icon("mdi6.refresh"))
        self.btn_fetch_models.setToolTip(
            "Fetch available model IDs from your server (/v1/models) or Hugging Face (baidu/Unlimited-OCR)"
        )
        self.btn_fetch_models.clicked.connect(self.fetch_models)
        model_row = QHBoxLayout()
        model_row.setContentsMargins(0, 0, 0, 0)
        model_row.setSpacing(6)
        model_row.addWidget(self.model_combo, 1)
        model_row.addWidget(self.btn_fetch_models)
        form.addRow("Model ID:", model_row)
        self.controls.extend([self.model_combo, self.btn_fetch_models])

        model_browse = HyperlinkLabel("Browse Baidu Unlimited-OCR model IDs on Hugging Face", conn_group)
        model_browse.setUrl("https://huggingface.co/models?search=baidu/Unlimited-OCR")
        form.addRow("", model_browse)

        # Server-only fields
        self.base_url = LineEdit(conn_group)
        self.base_url.setObjectName("unlimited_ocr_base_url")
        self.base_url.setText(str(dialog.s.get("unlimited_ocr_base_url", "http://127.0.0.1:10000")))
        self.base_url.setPlaceholderText("http://127.0.0.1:10000")
        self.base_url.textChanged.connect(lambda v: self.save("base_url", v.strip()))
        self._row_url_lbl = QLabel("Server URL:", conn_group)
        form.addRow(self._row_url_lbl, self.base_url)
        self.controls.append(self.base_url)

        self.api_key = PasswordLineEdit(conn_group)
        self.api_key.setObjectName("unlimited_ocr_api_key")
        self.api_key.setText(str(dialog.s.get("unlimited_ocr_api_key", "")))
        self.api_key.setPlaceholderText("Optional (leave empty for local SGLang / vLLM)")
        self.api_key.textChanged.connect(lambda v: self.save("api_key", v.strip()))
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
        self.max_tokens.valueChanged.connect(lambda v: self.save("max_tokens", int(v)))
        form.addRow("Max tokens:", self.max_tokens)
        self.controls.append(self.max_tokens)

        self.timeout = SpinBox(conn_group)
        self.timeout.setRange(10, 900)
        self.timeout.setValue(int(dialog.s.get("unlimited_ocr_timeout", 120)))
        self.timeout.valueChanged.connect(lambda v: self.save("timeout", int(v)))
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
        self.uninstall_button = PushButton("Uninstall runtime", self.local_group)
        self.uninstall_button.clicked.connect(self.uninstall_runtime)
        rt_btns.addWidget(self.install_button)
        rt_btns.addWidget(self.uninstall_button)
        rt_btns.addStretch(1)
        lform.addRow(rt_btns)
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
        self._fetch_workers: list[_ModelFetchWorker] = []
        self.refresh()

    def fetch_models(self) -> None:
        """Fetch available Unlimited OCR model IDs off the GUI thread."""
        self.btn_fetch_models.setEnabled(False)
        self.message.setText("Fetching available Unlimited OCR model IDs…")
        worker = _ModelFetchWorker(self.service.unlimited_ocr_config())
        self._fetch_workers.append(worker)

        def _on_done(models: list[str]) -> None:
            if worker in self._fetch_workers:
                self._fetch_workers.remove(worker)
            current = self.model_combo.text().strip()
            self.model_combo.blockSignals(True)
            self.model_combo.clear()
            self.model_combo.addItems(models)
            if current:
                self.model_combo.setText(current)
            self.model_combo.blockSignals(False)
            self.btn_fetch_models.setEnabled(not self.service.busy)
            self.message.setText(f"Loaded {len(models)} Unlimited OCR model ID(s).")

        def _on_fail(err: str) -> None:
            if worker in self._fetch_workers:
                self._fetch_workers.remove(worker)
            self.btn_fetch_models.setEnabled(not self.service.busy)
            self.message.setText(f"Could not fetch model IDs: {err}")

        worker.signals.finished.connect(_on_done)
        worker.signals.failed.connect(_on_fail)
        QThreadPool.globalInstance().start(worker)

    def _on_mode_changed(self, _index: int) -> None:
        mode = str(self.mode_combo.currentData() or "server")
        self.save("mode", mode)
        self.refresh()

    def save(self, key: str, value: object) -> None:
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
        self.save("base_url", self.base_url.text().strip())
        self.save("api_key", self.api_key.text().strip())
        self.save("model", self.model_combo.text().strip())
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
        self.runtime_path_label.setText(str(resolved_rt))
        self.cache_path_label.setText(str(resolved_rt / "hf_cache"))
        self.runtime_status.setText("Installed" if rt_ready else "Not installed")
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
        self.uninstall_button.setEnabled(not busy and rt_ready)
        self.test_button.setText("Test server connection" if is_server else "Verify local runtime")
        self.test_button.setEnabled(not busy and not self.service.unlimited_ocr_config().validation_error())
        self.cancel_button.setEnabled(busy)
        self.progress.setVisible(busy)
        self.status.setText(
            self.service.readiness_reason(UNLIMITED_OCR_ENGINE) or "Ready for Unlimited OCR."
        )
        for control in self.controls:
            control.setEnabled(not busy)

    def on_progress(self, engine: str, message: str) -> None:
        if engine == UNLIMITED_OCR_ENGINE:
            self.message.setText(message)
            self.console.append_line(message)

    def on_finished(self, engine: str, action: str, error: str) -> None:
        if engine == UNLIMITED_OCR_ENGINE:
            summary = error or f"{action.capitalize()} completed."
            self.message.setText(summary)
            self.console.append_line(f"ERROR: {error}" if error else f"✓ {summary}")
