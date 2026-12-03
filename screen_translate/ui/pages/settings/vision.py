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
    ToolButton,
)

from screen_translate.config.settings import DEFAULTS
from screen_translate.core.ocr.catalog import VISION_ENGINE
from screen_translate.core.ocr.vision import DEFAULT_VISION_PROMPT
from screen_translate.ui.pages.settings.common import confirm_action
from screen_translate.ui.widgets import (
    InfoBannerCard,
    OCRSetupConsole,
    OCRSetupFlowBanner,
    OCRSystemRequirementsCard,
)
from screen_translate.ui.widgets.icons import load_qta_icon


class VisionSettings(QWidget):
    def __init__(self, dialog: Any) -> None:
        super().__init__()
        self.dialog, self.service, self.engine = dialog, dialog.controller.ocr, VISION_ENGINE
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        layout.addWidget(InfoBannerCard(
            "Translate screenshots directly (LLM vision)",
            "<b>Best for:</b> Direct <b>screenshot-to-translation</b> of stylized art, comics/manga, "
            "handwritten or heavily stylized text, and context-dependent layouts where a vision-language model "
            "reads and translates in one step.<br>"
            "Captures go to the endpoint below (<b>OpenRouter</b> or a local OpenAI-compatible VLM). "
            "No OCR runtime or language packs needed.", self,
        ))
        self.flow_banner = OCRSetupFlowBanner(self)
        layout.addWidget(self.flow_banner)
        self.requirements_card = OCRSystemRequirementsCard(
            "Minimal local load · Cloud API or local VLM server · 0 MB local OCR models",
            parent=self,
            sections=[
                (
                    "Cloud API (e.g. OpenRouter)",
                    [
                        ("OS", "Windows / macOS / Linux", "Windows / macOS / Linux"),
                        ("Local CPU / GPU", "Any (all processing runs in the cloud)", "Any"),
                        ("Local RAM & Storage", "Minimal RAM · 0 MB local models", "Minimal RAM · 0 MB local models"),
                        ("Network", "Internet connection + provider API key", "Low-latency internet connection"),
                    ],
                ),
                (
                    "Local VLM Server (LM Studio / Ollama / vLLM)",
                    [
                        ("OS", "Windows / macOS / Linux (64-bit)", "Windows / macOS / Linux (64-bit)"),
                        ("GPU / VRAM", "Depends on chosen vision model (typically 6-8+ GB VRAM)", "12+ GB VRAM or Apple Silicon unified memory"),
                        ("RAM", "16 GB system RAM", "16-32 GB system RAM"),
                        ("Storage", "Depends on chosen VLM weights", "SSD recommended for fast model loading"),
                    ],
                ),
            ],
            sources=[
                ("OpenRouter Image Inputs Docs", "https://openrouter.ai/docs/guides/overview/multimodal/image-understanding"),
                ("OpenRouter Image Models", "https://openrouter.ai/models?fmt=cards&input_modalities=image"),
            ],
        )
        layout.addWidget(self.requirements_card)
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
            if key == "base_url":
                url_row = QHBoxLayout()
                url_row.setContentsMargins(0, 0, 0, 0)
                url_row.setSpacing(6)
                url_row.addWidget(field, 1)
                self.openrouter_preset_button = ToolButton(load_qta_icon("mdi6.auto-fix"), self)
                self.openrouter_preset_button.setObjectName("vision_openrouter_preset_button")
                self.openrouter_preset_button.setFixedSize(34, 34)
                self.openrouter_preset_button.setAccessibleName("Apply OpenRouter Free preset")
                self.openrouter_preset_button.setToolTip(
                    "Apply default OpenRouter Free settings (https://openrouter.ai/api/v1 · openrouter/free)"
                )
                self.openrouter_preset_button.clicked.connect(self.apply_openrouter_free_preset)
                url_row.addWidget(self.openrouter_preset_button)
                self.controls.append(self.openrouter_preset_button)
                form.addRow(title, url_row)
            else:
                form.addRow(title, field)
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
        self.console = OCRSetupConsole("Vision test output", self)
        layout.addWidget(self.console)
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

    def apply_openrouter_free_preset(self) -> None:
        """Confirm and fill the Vision fields with the default OpenRouter Free preset."""
        default_url = str(DEFAULTS.get("openrouter_base_url", "https://openrouter.ai/api/v1"))
        default_model = str(DEFAULTS.get("openrouter_model", "openrouter/free"))
        if not confirm_action(
            self,
            "Apply OpenRouter Free settings?",
            (
                "Replace your current Vision endpoint and model with the default OpenRouter Free preset?\n\n"
                f"• API base URL: {default_url}\n"
                f"• Image model ID: {default_model}\n\n"
                "If you already saved an OpenRouter API key in Translation settings, it will also be filled in."
            ),
            yes_text="Apply preset",
        ):
            return
        self.fields["base_url"].setText(default_url)
        self.save("base_url", default_url)
        self.fields["model"].setText(default_model)
        self.save("model", default_model)
        saved_key = str(self.dialog.s.get("openrouter_api_key", "")).strip()
        if saved_key and not self.fields["api_key"].text().strip():
            self.fields["api_key"].setText(saved_key)
            self.save("api_key", saved_key)
        self.message.setText(
            "Applied default OpenRouter Free settings. Enter your API key (if needed) and test the connection."
        )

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
        cfg = self.service.vision_config()
        valid = not bool(cfg.validation_error())
        is_ready_all = self.service.is_ready(VISION_ENGINE)
        model_short = cfg.model.strip() or "No model"
        self.flow_banner.set_steps([
            (
                "Step 1 · Connection",
                f"Configured ({model_short})" if valid else "Enter URL & model ID",
                "done" if valid else "active",
            ),
            (
                "Step 2 · Verify Vision",
                "Verified" if is_ready_all else ("Click Test image input" if valid else "Waiting for Step 1"),
                "done" if is_ready_all else ("warning" if valid else "pending"),
            ),
            (
                "Ready",
                "Ready to translate" if is_ready_all else "Complete Step 1 & 2",
                "done" if is_ready_all else "pending",
            ),
        ])
        other_notice = self.service.busy_notice_for(VISION_ENGINE)
        if other_notice:
            self.message.setText(other_notice)
        elif not busy and self.message.text().startswith("Currently setting up "):
            self.message.setText("")
        for control in self.controls:
            control.setEnabled(not busy)

    def on_progress(self, engine: str, message: str) -> None:
        if engine == VISION_ENGINE:
            self.message.setText(message)
            self.console.append_line(message)

    def on_finished(self, engine: str, _action: str, error: str) -> None:
        if engine == VISION_ENGINE:
            summary = error or "Image test passed. Select LLM vision to translate screenshots directly."
            self.message.setText(summary)
            self.console.append_line(f"ERROR: {error}" if error else f"✓ {summary}")
