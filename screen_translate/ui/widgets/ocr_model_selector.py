"""Shared Fluent OCR model selector widget, info card, and URL/ID custom model dialog."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from typing import Any

from PyQt6.QtCore import QObject, QRunnable, QThreadPool, QUrl, pyqtSignal
from PyQt6.QtGui import QColor, QDesktopServices, QPainter, QPaintEvent
from PyQt6.QtWidgets import QFormLayout, QFrame, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CheckBox,
    ComboBox,
    HyperlinkLabel,
    LineEdit,
    MessageBox,
    MessageBoxBase,
    PushButton,
    StrongBodyLabel,
    SubtitleLabel,
    ToolButton,
    isDarkTheme,
)

from screen_translate.core.ocr.catalog import (
    PADDLE_HF_MODEL_BASE_URL,
    PaddleModelSpec,
    delete_custom_paddle_model,
    merge_paddle_models,
    read_cached_paddle_models,
    upsert_custom_paddle_model,
)
from screen_translate.core.ocr.model_catalog import (
    EASYOCR_DOCS_URL,
    HF_MODEL_BASE_URL,
    UNLIMITED_OCR_DOCS_URL,
    OCRModelSpec,
    delete_custom_engine_model,
    get_engine_models,
    merge_engine_models,
    ocr_spec_to_paddle_spec,
    paddle_spec_to_ocr_spec,
    read_cached_engine_models,
    resolve_model_metadata_from_input,
    upsert_custom_engine_model,
)

from .icons import load_qta_icon


def _as_ocr_spec(item: OCRModelSpec | PaddleModelSpec) -> OCRModelSpec:
    return paddle_spec_to_ocr_spec(item) if isinstance(item, PaddleModelSpec) else item


class _MetadataLookupSignals(QObject):
    finished = pyqtSignal(dict)
    failed = pyqtSignal(str)


class _MetadataLookupWorker(QRunnable):
    def __init__(self, engine: str, raw_input: str) -> None:
        super().__init__()
        self.engine = engine
        self.raw_input = raw_input
        self.signals = _MetadataLookupSignals()

    def run(self) -> None:
        try:
            data = resolve_model_metadata_from_input(self.engine, self.raw_input)
            self.signals.finished.emit(data)
        except Exception as exc:
            self.signals.failed.emit(str(exc))


class OCRModelInfoCard(QFrame):
    """Fluent summary card showing active OCR model metadata and clickable links."""

    def __init__(self, *, two_checkpoints: bool = True, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("OCRModelInfoCard")
        self._two_checkpoints = two_checkpoints

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)

        header_row = QHBoxLayout()
        header_row.setContentsMargins(0, 0, 0, 0)
        header_row.setSpacing(8)
        self.title_label = StrongBodyLabel("", self)
        self.badge_label = CaptionLabel("", self)
        self.catalog_status_label = CaptionLabel("", self)
        header_row.addWidget(self.title_label)
        header_row.addWidget(self.badge_label)
        header_row.addStretch(1)
        header_row.addWidget(self.catalog_status_label)
        layout.addLayout(header_row)

        self.summary_label = BodyLabel("", self)
        self.summary_label.setWordWrap(True)
        self.summary_label.hide()
        layout.addWidget(self.summary_label)

        links_row = QHBoxLayout()
        links_row.setContentsMargins(0, 2, 0, 0)
        links_row.setSpacing(8)
        self.primary_caption = CaptionLabel("Detection:" if two_checkpoints else "Model:", self)
        links_row.addWidget(self.primary_caption)
        self.det_link = HyperlinkLabel("", self)
        links_row.addWidget(self.det_link)

        self.secondary_caption = CaptionLabel("\u00b7 Recognition:", self)
        self.rec_link = HyperlinkLabel("", self)
        links_row.addWidget(self.secondary_caption)
        links_row.addWidget(self.rec_link)
        if not two_checkpoints:
            self.secondary_caption.hide()
            self.rec_link.hide()

        links_row.addStretch(1)
        self.guide_link = HyperlinkLabel("Official docs", self)
        links_row.addWidget(self.guide_link)
        layout.addLayout(links_row)

    def update_model(
        self,
        spec: OCRModelSpec,
        *,
        resolved_primary: str | None = None,
        resolved_secondary: str | None = None,
        catalog_status: str = "",
    ) -> None:
        """Populate card labels and links for *spec*."""
        self.title_label.setText(spec.label)
        self.badge_label.setText("Custom" if spec.custom else spec.family)
        self.catalog_status_label.setText(catalog_status)

        summary = spec.summary.strip()
        self.summary_label.setText(summary)
        self.summary_label.setVisible(bool(summary))

        primary_name = (resolved_primary or spec.primary_model).strip()
        primary_url = spec.primary_url or spec.docs_url or f"{HF_MODEL_BASE_URL}{primary_name}"
        self.det_link.setText(primary_name)
        self.det_link.setUrl(primary_url)
        self.det_link.setToolTip(f"Open {primary_name} link: {primary_url}")

        if self._two_checkpoints:
            secondary_name = (resolved_secondary or spec.secondary_model).strip()
            if secondary_name == spec.secondary_model and spec.secondary_url:
                secondary_url = spec.secondary_url
            elif spec.engine == "PaddleOCR":
                secondary_url = f"{PADDLE_HF_MODEL_BASE_URL}{secondary_name}"
            else:
                secondary_url = spec.docs_url or EASYOCR_DOCS_URL
            self.rec_link.setText(secondary_name)
            self.rec_link.setUrl(secondary_url)
            self.rec_link.setToolTip(f"Open {secondary_name} link: {secondary_url}")

        guide_url = spec.docs_url or primary_url
        self.guide_link.setUrl(guide_url)
        self.guide_link.setToolTip(f"Open documentation: {guide_url}")

    def paintEvent(self, event: QPaintEvent | None) -> None:
        """Paint a theme-aware subtle rounded card matching Fluent Design surfaces."""
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if isDarkTheme():
            brush = QColor(255, 255, 255, 8)
            pen = QColor(255, 255, 255, 22)
        else:
            brush = QColor(255, 255, 255, 210)
            pen = QColor(0, 0, 0, 26)
        painter.setBrush(brush)
        painter.setPen(pen)
        painter.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 8, 8)


class AddOCRModelDialog(MessageBoxBase):
    """Fluent dialog supporting manual model entry or automatic metadata fetch from URL / ID."""

    def __init__(self, engine: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.engine = engine
        self._two_checkpoints = engine in {"PaddleOCR", "EasyOCR"}
        self._resolved_primary_url = ""
        self._resolved_secondary_url = ""
        self._active_workers: list[_MetadataLookupWorker] = []

        self.title_label = SubtitleLabel(f"Add Custom {engine} Model", self.widget)
        self.viewLayout.addWidget(self.title_label)

        form_host = QWidget(self.widget)
        form = QFormLayout(form_host)
        form.setContentsMargins(0, 4, 0, 0)
        form.setSpacing(8)

        # Smart URL / Model ID fetch row
        lookup_row = QWidget(form_host)
        lookup_layout = QHBoxLayout(lookup_row)
        lookup_layout.setContentsMargins(0, 0, 0, 0)
        lookup_layout.setSpacing(6)
        self.lookup_edit = LineEdit(lookup_row)
        if engine == "PaddleOCR":
            self.lookup_edit.setPlaceholderText("Hugging Face URL, GitHub URL, or model ID (e.g. PP-OCRv6_medium_det)")
        elif engine == "EasyOCR":
            self.lookup_edit.setPlaceholderText("Hugging Face URL, GitHub URL, or model name (e.g. dbnet18 / japanese_g2)")
        else:
            self.lookup_edit.setPlaceholderText("Hugging Face URL, GitHub URL, or owner/model ID")
        self.fetch_info_button = PushButton("Fetch info", lookup_row)
        self.fetch_info_button.setIcon(load_qta_icon("mdi6.cloud-download-outline"))
        self.fetch_info_button.clicked.connect(self.fetch_metadata)
        lookup_layout.addWidget(self.lookup_edit, 1)
        lookup_layout.addWidget(self.fetch_info_button)
        form.addRow("URL or Model ID:", lookup_row)

        self.lookup_status_label = CaptionLabel("", form_host)
        self.lookup_status_label.setWordWrap(True)
        self.lookup_status_label.hide()
        form.addRow("", self.lookup_status_label)

        self.name_edit = LineEdit(form_host)
        self.name_edit.setPlaceholderText("Display name shown in the model list")
        form.addRow("Display name:", self.name_edit)

        self.primary_edit = LineEdit(form_host)
        if engine == "PaddleOCR":
            self.primary_edit.setPlaceholderText("e.g. PP-OCRv6_medium_det")
            form.addRow("Detection model:", self.primary_edit)
        elif engine == "EasyOCR":
            self.primary_edit.setPlaceholderText("e.g. craft or dbnet18")
            form.addRow("Detector (detect_network):", self.primary_edit)
        else:
            self.primary_edit.setPlaceholderText("e.g. baidu/Unlimited-OCR-2")
            form.addRow("Model ID:", self.primary_edit)

        self.secondary_edit = LineEdit(form_host)
        if engine == "PaddleOCR":
            self.secondary_edit.setPlaceholderText("e.g. PP-OCRv6_medium_rec")
            form.addRow("Recognition model:", self.secondary_edit)
        elif engine == "EasyOCR":
            self.secondary_edit.setPlaceholderText("e.g. standard or japanese_g2")
            form.addRow("Recognizer (recog_network):", self.secondary_edit)
        else:
            self.secondary_edit.hide()

        self.docs_edit = LineEdit(form_host)
        self.docs_edit.setPlaceholderText("Optional documentation or repo URL")
        form.addRow("Docs URL:", self.docs_edit)

        self.notes_edit = LineEdit(form_host)
        self.notes_edit.setPlaceholderText("Optional short note")
        form.addRow("Notes:", self.notes_edit)

        self.unified_check = CheckBox("Use this recognition model for all languages", form_host)
        self.unified_check.setChecked(True)
        if engine == "PaddleOCR":
            form.addRow("", self.unified_check)
        else:
            self.unified_check.hide()

        self.error_label = CaptionLabel("", form_host)
        self.error_label.setStyleSheet("color: #ef4444;")
        self.error_label.hide()
        form.addRow("", self.error_label)

        self.viewLayout.addWidget(form_host)
        self.yesButton.setText("Save")
        self.cancelButton.setText("Cancel")
        self.widget.setMinimumWidth(480)

    def fetch_metadata(self) -> None:
        """Look up metadata for ``lookup_edit`` off the GUI thread."""
        raw = self.lookup_edit.text().strip()
        if not raw:
            self.lookup_status_label.setStyleSheet("color: #ef4444;")
            self.lookup_status_label.setText("Enter a URL or Model ID first.")
            self.lookup_status_label.show()
            return
        self.fetch_info_button.setEnabled(False)
        self.lookup_status_label.setStyleSheet("")
        self.lookup_status_label.setText("Fetching metadata...")
        self.lookup_status_label.show()

        worker = _MetadataLookupWorker(self.engine, raw)
        self._active_workers.append(worker)

        def _on_done(data: dict[str, Any]) -> None:
            if worker in self._active_workers:
                self._active_workers.remove(worker)
            self.fetch_info_button.setEnabled(True)
            self.apply_resolved_metadata(data)

        def _on_fail(err: str) -> None:
            if worker in self._active_workers:
                self._active_workers.remove(worker)
            self.fetch_info_button.setEnabled(True)
            self.lookup_status_label.setStyleSheet("color: #ef4444;")
            self.lookup_status_label.setText(err)
            self.lookup_status_label.show()

        worker.signals.finished.connect(_on_done)
        worker.signals.failed.connect(_on_fail)
        pool = QThreadPool.globalInstance()
        if pool is not None:
            pool.start(worker)

    def apply_resolved_metadata(self, data: dict[str, Any]) -> None:
        """Populate editable fields from resolved URL/ID metadata."""
        self.name_edit.setText(str(data.get("label", "")))
        self.primary_edit.setText(str(data.get("primary_model", "")))
        if self._two_checkpoints:
            self.secondary_edit.setText(str(data.get("secondary_model", "")))
        self.docs_edit.setText(str(data.get("docs_url", "")))
        if str(data.get("summary", "")).strip():
            self.notes_edit.setText(str(data.get("summary", "")).strip())
        self._resolved_primary_url = str(data.get("primary_url", "")).strip()
        self._resolved_secondary_url = str(data.get("secondary_url", "")).strip()
        source = str(data.get("source", "")).strip() or "source"
        self.lookup_status_label.setStyleSheet("")
        self.lookup_status_label.setText(f"Loaded metadata from {source}.")
        self.lookup_status_label.show()
        self.error_label.hide()

    def validate(self) -> bool:
        """Ensure required model identifiers are provided."""
        if not self.name_edit.text().strip():
            self.error_label.setText("Enter a display name.")
            self.error_label.show()
            return False
        if not self.primary_edit.text().strip():
            msg = "Enter a detection model." if self._two_checkpoints else "Enter a model ID."
            self.error_label.setText(msg)
            self.error_label.show()
            return False
        if self._two_checkpoints and not self.secondary_edit.text().strip():
            self.error_label.setText("Enter a recognition model.")
            self.error_label.show()
            return False
        self.error_label.hide()
        return True

    def build_spec(self) -> OCRModelSpec:
        """Build an ``OCRModelSpec`` from the dialog inputs."""
        label = self.name_edit.text().strip()
        primary = self.primary_edit.text().strip()
        secondary = self.secondary_edit.text().strip() if self._two_checkpoints else ""
        default_docs = (
            f"{PADDLE_HF_MODEL_BASE_URL}{secondary or primary}"
            if self.engine == "PaddleOCR"
            else (
                EASYOCR_DOCS_URL
                if self.engine == "EasyOCR"
                else (f"{HF_MODEL_BASE_URL}{primary}" if "/" in primary else UNLIMITED_OCR_DOCS_URL)
            )
        )
        docs_url = self.docs_edit.text().strip() or default_docs
        primary_url = self._resolved_primary_url or (
            f"{PADDLE_HF_MODEL_BASE_URL}{primary}"
            if self.engine == "PaddleOCR"
            else (f"{HF_MODEL_BASE_URL}{primary}" if "/" in primary else docs_url)
        )
        secondary_url = self._resolved_secondary_url or (
            f"{PADDLE_HF_MODEL_BASE_URL}{secondary}"
            if self.engine == "PaddleOCR" and secondary
            else docs_url
        )
        if self.engine == "Unlimited OCR":
            model_id = primary
        else:
            slug = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_") or "model"
            model_id = f"custom_{slug}"
        return OCRModelSpec(
            engine=self.engine,
            id=model_id,
            label=label,
            family="Custom",
            primary_model=primary,
            secondary_model=secondary,
            docs_url=docs_url,
            primary_url=primary_url,
            secondary_url=secondary_url if self._two_checkpoints else "",
            summary=self.notes_edit.text().strip(),
            custom=True,
            unified_multilingual=self.unified_check.isChecked() if self.engine == "PaddleOCR" else False,
        )


class OCRModelSelectorWidget(QWidget):
    """Unified OCR model selector bar + Fluent details card + custom model management."""

    model_changed = pyqtSignal(str)
    refresh_requested = pyqtSignal()
    catalog_updated = pyqtSignal()

    def __init__(
        self,
        engine: str,
        *,
        default_model_id: str,
        resolved_names_fn: Callable[[OCRModelSpec], tuple[str, str]] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.engine = engine
        self._default_model_id = default_model_id
        self._resolved_names_fn = resolved_names_fn
        self._two_checkpoints = engine in {"PaddleOCR", "EasyOCR"}
        self._models: list[OCRModelSpec] = []
        self._catalog_status = ""
        self._busy = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)

        key = re.sub(r"[^a-z0-9]+", "_", engine.lower()).strip("_")
        self.combo = ComboBox(self)
        self.combo.setObjectName(f"{key}_model_selector")
        self.combo.currentIndexChanged.connect(self._on_combo_changed)

        self.refresh_button = ToolButton(load_qta_icon("mdi6.refresh"), self)
        self.refresh_button.setObjectName(f"{key}_refresh_models")
        self.refresh_button.setToolTip(f"Refresh {engine} models catalog")
        self.refresh_button.clicked.connect(self.refresh_requested.emit)

        self.add_button = ToolButton(load_qta_icon("mdi6.plus"), self)
        self.add_button.setObjectName(f"{key}_add_model")
        self.add_button.setToolTip(f"Add custom {engine} model (URL or ID)")
        self.add_button.clicked.connect(self.add_custom_model)

        self.remove_button = ToolButton(load_qta_icon("mdi6.delete-outline"), self)
        self.remove_button.setObjectName(f"{key}_remove_model")
        self.remove_button.setToolTip("Remove selected custom model")
        self.remove_button.clicked.connect(self.remove_custom_model)

        self.docs_button = PushButton("Open Docs", self)
        self.docs_button.setObjectName(f"{key}_variant_docs")
        self.docs_button.setIcon(load_qta_icon("mdi6.open-in-new"))
        self.docs_button.clicked.connect(lambda: self.open_docs())

        row.addWidget(self.combo, 1)
        row.addWidget(self.refresh_button)
        row.addWidget(self.add_button)
        row.addWidget(self.remove_button)
        row.addWidget(self.docs_button)
        layout.addLayout(row)

        self.card = OCRModelInfoCard(two_checkpoints=self._two_checkpoints, parent=self)
        layout.addWidget(self.card)

        self._load_initial_cache()

    def _load_initial_cache(self) -> None:
        if self.engine == "PaddleOCR":
            cached_p, is_fresh, _ = read_cached_paddle_models()
            has_cache = bool(cached_p)
        else:
            cached_e, is_fresh, _ = read_cached_engine_models(self.engine)
            has_cache = bool(cached_e)
        initial = [_as_ocr_spec(m) for m in get_engine_models(self.engine)]
        if has_cache and is_fresh:
            status = f"Cached \u00b7 {len(initial)} models"
        elif has_cache:
            status = f"Cached (refreshing...) \u00b7 {len(initial)} models"
        else:
            status = f"Offline seed \u00b7 {len(initial)} models"
        self.set_models(initial, status_text=status)

    def models(self) -> list[OCRModelSpec]:
        """Return currently loaded models."""
        return list(self._models)

    def selected_id(self) -> str:
        """Return the canonical ID of the selected model."""
        return str(self.combo.currentData() or self._default_model_id)

    def find_spec(self, model_id: str | None = None) -> OCRModelSpec | None:
        """Find a loaded ``OCRModelSpec`` by ID (or current selection)."""
        target = model_id if model_id is not None else self.selected_id()
        for spec in self._models:
            if spec.id == target:
                return spec
        return self._models[0] if self._models else None

    def set_busy(self, busy: bool) -> None:
        """Enable/disable mutating controls when background OCR operations run."""
        self._busy = busy
        self.combo.setEnabled(not busy)
        self.add_button.setEnabled(not busy)
        spec = self.find_spec()
        custom = bool(spec and spec.custom)
        self.remove_button.setVisible(custom)
        self.remove_button.setEnabled(custom and not busy)

    def select_id(self, model_id: str, *, emit: bool = False) -> None:
        """Select *model_id* in the combo box, appending an ad-hoc entry if missing."""
        cleaned = model_id.strip() or self._default_model_id
        idx = self.combo.findData(cleaned)
        if idx < 0 and cleaned:
            adhoc = OCRModelSpec(
                engine=self.engine,
                id=cleaned,
                label=cleaned,
                family="Custom",
                primary_model=cleaned,
                docs_url=UNLIMITED_OCR_DOCS_URL if self.engine == "Unlimited OCR" else "",
                primary_url=f"{HF_MODEL_BASE_URL}{cleaned}" if "/" in cleaned else "",
                custom=False,
            )
            self._models.append(adhoc)
            self.combo.blockSignals(True)
            self.combo.addItem(adhoc.label, userData=adhoc.id)
            self.combo.blockSignals(False)
            idx = self.combo.findData(cleaned)
        self.combo.blockSignals(True)
        try:
            self.combo.setCurrentIndex(max(0, idx))
        finally:
            self.combo.blockSignals(False)
        self.update_card()
        if emit:
            self.model_changed.emit(self.selected_id())

    def set_models(
        self,
        models: Sequence[OCRModelSpec | PaddleModelSpec],
        *,
        source: str = "cache",
        refreshing: bool = False,
        error: str = "",
        status_text: str = "",
        preferred_id: str = "",
    ) -> None:
        """Replace combo entries cleanly while preserving active selection."""
        specs = [_as_ocr_spec(m) for m in models]
        current = preferred_id or str(self.combo.currentData() or self._default_model_id)
        count = len(specs) if specs else len(self._models)
        if status_text:
            self._catalog_status = status_text
        elif refreshing:
            self._catalog_status = f"Refreshing... ({count} models)"
        elif error:
            self._catalog_status = "Offline / using cached list"
        elif source == "live":
            self._catalog_status = f"Live Hub \u00b7 {count} models"
        elif source == "cache":
            self._catalog_status = f"Cached \u00b7 {count} models"
        else:
            self._catalog_status = f"Offline seed \u00b7 {count} models"

        if specs:
            self._models = specs
            self.combo.blockSignals(True)
            try:
                self.combo.clear()
                for spec in self._models:
                    self.combo.addItem(spec.label, userData=spec.id)
                idx = self.combo.findData(current)
                if idx < 0:
                    idx = max(0, self.combo.findData(self._default_model_id))
                self.combo.setCurrentIndex(max(0, idx))
            finally:
                self.combo.blockSignals(False)
        self.refresh_button.setEnabled(not refreshing)
        self.update_card()

    def apply_catalog_payload(self, payload: object) -> None:
        """Consume ``OCRController.models_catalog_loaded`` payload."""
        if not isinstance(payload, dict):
            return
        raw_models = payload.get("models", [])
        specs = [_as_ocr_spec(m) for m in raw_models if isinstance(m, (OCRModelSpec, PaddleModelSpec))]
        self.set_models(
            specs,
            source=str(payload.get("source", "cache")),
            refreshing=bool(payload.get("refreshing", False)),
            error=str(payload.get("error", "")).strip(),
        )

    def _on_combo_changed(self, _index: int) -> None:
        self.update_card()
        self.model_changed.emit(self.selected_id())

    def update_card(self) -> None:
        """Refresh the Fluent details card and delete-button visibility."""
        spec = self.find_spec()
        if spec is None:
            return
        primary, secondary = (spec.primary_model, spec.secondary_model)
        if self._resolved_names_fn is not None:
            try:
                primary, secondary = self._resolved_names_fn(spec)
            except Exception:
                pass
        self.card.update_model(
            spec,
            resolved_primary=primary,
            resolved_secondary=secondary,
            catalog_status=self._catalog_status,
        )
        self.remove_button.setVisible(spec.custom)
        self.remove_button.setEnabled(spec.custom and not self._busy)
        self.docs_button.setToolTip(f"Open {spec.family} documentation: {spec.docs_url}")

    def open_docs(self, model_id: str | None = None) -> None:
        """Open official/model documentation for the selected or named entry."""
        spec = self.find_spec(model_id)
        if spec is None:
            return
        url = spec.docs_url or spec.primary_url or spec.secondary_url
        if url:
            QDesktopServices.openUrl(QUrl(url))

    def add_custom_model(self) -> None:
        """Open ``AddOCRModelDialog`` to add a custom model by URL, ID, or manual fields."""
        parent = self.window() if self.isVisible() else self
        dlg = AddOCRModelDialog(self.engine, parent)
        if not dlg.exec():
            return
        spec = dlg.build_spec()
        if self.engine == "PaddleOCR":
            p_spec = ocr_spec_to_paddle_spec(spec)
            custom_p = upsert_custom_paddle_model(p_spec)
            base_p = [ocr_spec_to_paddle_spec(m) for m in self._models if not m.custom]
            merged = [_as_ocr_spec(m) for m in merge_paddle_models(base_p, custom_p)]
        else:
            custom_e = upsert_custom_engine_model(self.engine, spec)
            base_e = [m for m in self._models if not m.custom]
            merged = merge_engine_models(base_e, custom_e)
        self.set_models(merged, preferred_id=spec.id, status_text=self._catalog_status)
        self.model_changed.emit(spec.id)
        self.catalog_updated.emit()

    def remove_custom_model(self) -> None:
        """Delete the currently selected custom model after user confirmation."""
        spec = self.find_spec()
        if spec is None or not spec.custom:
            return
        parent = self.window() if self.isVisible() else self
        box = MessageBox(
            "Remove custom model?",
            f"Remove '{spec.label}' from the {self.engine} model list?",
            parent,
        )
        box.yesButton.setText("Remove")
        box.cancelButton.setText("Cancel")
        if not box.exec():
            return
        if self.engine == "PaddleOCR":
            remaining_p = delete_custom_paddle_model(spec.id)
            base_p = [ocr_spec_to_paddle_spec(m) for m in self._models if not m.custom]
            merged = [_as_ocr_spec(m) for m in merge_paddle_models(base_p, remaining_p)]
        else:
            remaining_e = delete_custom_engine_model(self.engine, spec.id)
            base_e = [m for m in self._models if not m.custom]
            merged = merge_engine_models(base_e, remaining_e)
        self.set_models(merged, preferred_id=self._default_model_id, status_text=self._catalog_status)
        self.model_changed.emit(self.selected_id())
        self.catalog_updated.emit()
