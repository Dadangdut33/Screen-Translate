"""Shared onboarding/settings controls for direct image translation."""

from __future__ import annotations

from typing import Any

from PyQt6.QtWidgets import QFormLayout, QGroupBox, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    HyperlinkLabel,
    IndeterminateProgressBar,
    LineEdit,
    PasswordLineEdit,
    PlainTextEdit,
    PrimaryPushButton,
    PushButton,
    SpinBox,
)

from screen_translate.core.ocr.catalog import VISION_ENGINE
from screen_translate.core.ocr.vision import DEFAULT_VISION_PROMPT
from screen_translate.ui.widgets import InfoBannerCard


class VisionSettings(QWidget):
    def __init__(self, dialog: Any) -> None:
        super().__init__()
        self.dialog, self.service, self.engine = dialog, dialog.controller.ocr, VISION_ENGINE
        layout = QVBoxLayout(self)
        layout.addWidget(InfoBannerCard(
            "Translate screenshots directly",
            "Use a model that accepts images through OpenRouter or an OpenAI-compatible connector. "
            "Captures are sent to the endpoint below and translated into the target language in the main window. "
            "The text translation provider is used only for typed text while LLM vision is selected. "
            "No OCR runtime, language packs or key overrides are needed.", self,
        ))
        group = QGroupBox("Vision connection", self)
        form = QFormLayout(group)
        self.controls: list[QWidget] = []
        self.fields: dict[str, LineEdit] = {}
        for key, title, placeholder in (
            ("base_url", "API base URL:", "http://127.0.0.1:1234/v1"),
            ("api_key", "API key:", "Optional for local servers"),
            ("model", "Image model ID:", "Exact model ID from your provider"),
        ):
            field = PasswordLineEdit(self) if key == "api_key" else LineEdit(self)
            field.setText(str(dialog.s.get(f"vision_{key}", "")))
            field.setPlaceholderText(placeholder)
            field.setObjectName(f"vision_{key}")
            field.textChanged.connect(lambda value, k=key: self.save(k, value.strip()))
            self.fields[key] = field
            self.controls.append(field)
            form.addRow(title, field)
        copy_row = QHBoxLayout()
        for title, prefix in (("Copy OpenRouter settings", "openrouter"), ("Copy compatible settings", "openai_compatible")):
            button = PushButton(title, self)
            button.clicked.connect(lambda _checked=False, value=prefix: self.copy_connection(value))
            copy_row.addWidget(button)
            self.controls.append(button)
        form.addRow(copy_row)
        hint = BodyLabel("Hosted providers receive your screenshots and may charge per request. "
                         "A local endpoint can keep images on your computer. Translation proxy settings also apply.", self)
        hint.setWordWrap(True)
        form.addRow(hint)
        link = HyperlinkLabel("Image input and compatible models", self)
        link.setUrl("https://openrouter.ai/docs/guides/overview/multimodal/image-understanding")
        form.addRow(link)
        layout.addWidget(group)

        options = QGroupBox("Image translation", self)
        form = QFormLayout(options)
        for key, title, low, high, default in (
            ("timeout", "Request timeout (seconds):", 10, 900, 120),
            ("max_image_size", "Maximum image side (pixels):", 320, 4096, 2048),
        ):
            spin = SpinBox(self)
            spin.setRange(low, high)
            spin.setValue(int(dialog.s.get(f"vision_{key}", default)))
            spin.valueChanged.connect(lambda value, k=key: self.save(k, value))
            self.controls.append(spin)
            form.addRow(title, spin)
        self.prompt = PlainTextEdit(self)
        self.prompt.setPlainText(str(dialog.s.get("vision_prompt", "")) or DEFAULT_VISION_PROMPT)
        self.prompt.setMinimumHeight(110)
        self.prompt.textChanged.connect(lambda: self.save("prompt", self.prompt.toPlainText()))
        self.controls.append(self.prompt)
        form.addRow("Prompt:", self.prompt)
        hint = BodyLabel("Use {{source_language}} and {{target_language}}. "
                         "Images are resized only when they exceed the maximum side; smaller images retain their size.", self)
        hint.setWordWrap(True)
        form.addRow(hint)
        layout.addWidget(options)

        buttons = QHBoxLayout()
        self.test_button = PrimaryPushButton("Test image connection", self)
        self.test_button.clicked.connect(self.test_connection)
        self.cancel_button = PushButton("Cancel", self)
        self.cancel_button.setToolTip("Discards the result when the current request returns or times out.")
        self.cancel_button.clicked.connect(self.cancel)
        buttons.addWidget(self.test_button)
        buttons.addWidget(self.cancel_button)
        layout.addLayout(buttons)
        self.progress = IndeterminateProgressBar(self)
        layout.addWidget(self.progress)
        self.status = BodyLabel(self)
        self.status.setWordWrap(True)
        self.message = BodyLabel(self)
        self.message.setWordWrap(True)
        layout.addWidget(self.status)
        layout.addWidget(self.message)
        layout.addStretch()
        self.service.changed.connect(self.refresh)
        self.service.busy_changed.connect(self.refresh)
        self.service.progress.connect(self.on_progress)
        self.service.operation_finished.connect(self.on_finished)
        self.refresh()

    def save(self, key: str, value: object) -> None:
        if self.dialog.s.get(f"vision_{key}") != value:
            self.dialog.s.set(f"vision_{key}", value)
            self.dialog.s.set("vision_verified_config", "")
            self.service.changed.emit()

    def copy_connection(self, prefix: str) -> None:
        for key, field in self.fields.items():
            value = str(self.dialog.s.get(f"{prefix}_{key}", ""))
            field.setText(value)
            self.save(key, value)
        self.message.setText("Connection copied. Choose an image-capable model and test it before capturing.")

    def test_connection(self) -> None:
        for key, field in self.fields.items():
            self.save(key, field.text().strip())
        self.service.test_vision()

    def cancel(self) -> None:
        self.service.cancel()
        self.message.setText("Cancelling… waiting for the current request to finish or time out.")

    def refresh(self, *_args: object) -> None:
        busy = self.service.busy
        self.status.setText(self.service.readiness_reason(VISION_ENGINE) or "Ready for screenshot translation.")
        self.test_button.setEnabled(not busy and not self.service.vision_config().validation_error())
        self.cancel_button.setEnabled(busy)
        self.progress.setVisible(busy)
        for control in self.controls:
            control.setEnabled(not busy)

    def on_progress(self, engine: str, message: str) -> None:
        if engine == VISION_ENGINE:
            self.message.setText(message)

    def on_finished(self, engine: str, _action: str, error: str) -> None:
        if engine == VISION_ENGINE:
            self.message.setText(error or "Image test passed. Select LLM vision to translate screenshots directly.")
