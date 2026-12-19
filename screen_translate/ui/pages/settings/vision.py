"""Shared onboarding/settings controls for direct image translation."""

from __future__ import annotations

import uuid
from typing import Any

from PyQt6.QtWidgets import QFormLayout, QGroupBox, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CheckBox,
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

from screen_translate.config.llm_profiles import (
    RESERVED_OCR_NAMES,
    unique_profile_name,
    vision_profiles_from_settings,
)
from screen_translate.config.settings import DEFAULTS
from screen_translate.core.ocr.catalog import VISION_ENGINE
from screen_translate.core.ocr.vision import DEFAULT_VISION_PROMPT
from screen_translate.ui.pages.settings.common import Debouncer, confirm_action
from screen_translate.ui.widgets import (
    InfoBannerCard,
    LLMProfileBar,
    OCRSetupConsole,
    OCRSetupFlowBanner,
    OCRSystemRequirementsCard,
)
from screen_translate.ui.widgets.icons import load_qta_icon
from screen_translate.ui.widgets.ocr_preprocessing import OCRPreprocessingCard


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

        self._loading_profile = False
        self._active_profile_idx = -1
        self._pending_saves: dict[str, object] = {}
        self._save_debouncer = Debouncer(self, 300, self.flush_pending_saves)
        self.profile_bar = LLMProfileBar(
            "Vision profiles",
            empty_placeholder="No profiles yet (using default LLM vision entry)",
            parent=self,
        )
        self.profile_bar.profile_selected.connect(self._on_profile_selected)
        self.profile_bar.add_requested.connect(self._on_add_profile)
        self.profile_bar.duplicate_requested.connect(self._on_duplicate_profile)
        self.profile_bar.delete_requested.connect(self._on_delete_profile)
        self.profile_bar.name_changed.connect(self._on_rename_profile)
        layout.addWidget(self.profile_bar)

        group = QGroupBox("Vision connection", self)
        form = QFormLayout(group)
        self.controls: list[QWidget] = [self.profile_bar]
        self.fields: dict[str, LineEdit] = {}
        self.spins: dict[str, SpinBox] = {}
        for key, title, placeholder in (
            ("base_url", "API base URL:", "http://127.0.0.1:1234/v1"),
            ("api_key", "API key:", "Optional for local servers"),
            ("model", "Image model ID:", "Exact model ID from your provider"),
        ):
            field = PasswordLineEdit(self) if key == "api_key" else LineEdit(self)
            field.setText(str(dialog.s.get(f"vision_{key}", "")))
            field.setPlaceholderText(placeholder)
            field.setObjectName(f"vision_{key}")
            field.textChanged.connect(lambda value, k=key: self.schedule_save(k, value.strip()))
            field.editingFinished.connect(self.flush_pending_saves)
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
        resize_enabled = bool(dialog.s.get("vision_resize_large_images", True))
        self.resize_large_images = CheckBox("Resize large images before upload (faster)", self)
        self.resize_large_images.setObjectName("vision_resize_large_images")
        self.resize_large_images.setChecked(resize_enabled)
        self.resize_large_images.setToolTip(
            "Downscale images wider or taller than the limit before uploading. "
            "Turn off to send full-resolution images for maximum small-text accuracy (slower, larger payload)."
        )
        self.resize_large_images.toggled.connect(self._on_resize_large_images_toggled)
        self.controls.append(self.resize_large_images)
        form.addRow(self.resize_large_images)
        for key, title, low, high, default in (
            ("timeout", "Request timeout (seconds):", 10, 900, 120),
            ("max_image_size", "Maximum image side (pixels):", 320, 4096, 2048),
        ):
            spin = SpinBox(self)
            spin.setRange(low, high)
            spin.setValue(int(dialog.s.get(f"vision_{key}", default)))
            spin.valueChanged.connect(lambda value, k=key: self.schedule_save(k, value))
            spin.editingFinished.connect(self.flush_pending_saves)
            self.spins[key] = spin
            self.controls.append(spin)
            form.addRow(title, spin)
        self.spins["max_image_size"].setEnabled(resize_enabled)
        self.prompt = PlainTextEdit(self)
        self.prompt.setPlainText(str(dialog.s.get("vision_prompt", "")) or DEFAULT_VISION_PROMPT)
        self.prompt.setMinimumHeight(110)
        self.prompt.textChanged.connect(lambda: self.schedule_save("prompt", self.prompt.toPlainText()))
        self.controls.append(self.prompt)
        form.addRow("Prompt:", self.prompt)
        hint = BodyLabel(
            "Use {{source_language}} and {{target_language}}. "
            "When resizing is enabled, only images exceeding the maximum side are downscaled.",
            self,
        )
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
        self.preprocessing_card = OCRPreprocessingCard(VISION_ENGINE, dialog.s, parent=self)
        layout.addWidget(self.preprocessing_card)
        layout.addStretch()
        self.service.changed.connect(self.refresh)
        self.service.busy_changed.connect(self.refresh)
        self.service.progress.connect(self.on_progress)
        self.service.operation_finished.connect(self.on_finished)
        self._sync_profiles_ui(initial=True)
        self.refresh()

    def _active_profile_name(self) -> str | None:
        profiles = vision_profiles_from_settings(self.dialog.s)
        if 0 <= self._active_profile_idx < len(profiles):
            return str(profiles[self._active_profile_idx]["name"])
        return None

    def _sync_profiles_ui(self, *, initial: bool = False) -> None:
        profiles = vision_profiles_from_settings(self.dialog.s)
        if initial and profiles:
            active_engine = str(self.dialog.s.get("ocr_backend", "")).strip()
            matched = next(
                (i for i, p in enumerate(profiles) if str(p.get("name", "")).strip() == active_engine),
                0,
            )
            self._active_profile_idx = matched
        elif not profiles:
            self._active_profile_idx = -1
        else:
            self._active_profile_idx = max(0, min(self._active_profile_idx, len(profiles) - 1))

        names = [str(p["name"]) for p in profiles]
        self.profile_bar.set_profiles(names, self._active_profile_idx)

        self._save_debouncer.cancel()
        self._pending_saves.clear()
        self._loading_profile = True
        try:
            source: dict[str, Any]
            if 0 <= self._active_profile_idx < len(profiles):
                source = profiles[self._active_profile_idx]
            else:
                source = {
                    "base_url": self.dialog.s.get("vision_base_url", DEFAULTS.get("vision_base_url", "")),
                    "api_key": self.dialog.s.get("vision_api_key", ""),
                    "model": self.dialog.s.get("vision_model", ""),
                    "timeout": self.dialog.s.get("vision_timeout", 120),
                    "max_image_size": self.dialog.s.get("vision_max_image_size", 2048),
                    "resize_large_images": self.dialog.s.get("vision_resize_large_images", True),
                    "prompt": self.dialog.s.get("vision_prompt", ""),
                }
            for key in ("base_url", "api_key", "model"):
                field = self.fields.get(key)
                if field is not None:
                    field.setText(str(source.get(key, "")))
            for key, default in (("timeout", 120), ("max_image_size", 2048)):
                spin = self.spins.get(key)
                if spin is not None:
                    spin.setValue(int(source.get(key, default)))
            resize_enabled = bool(source.get("resize_large_images", True))
            self.resize_large_images.setChecked(resize_enabled)
            self.spins["max_image_size"].setEnabled(resize_enabled)
            self.prompt.setPlainText(str(source.get("prompt", "")) or DEFAULT_VISION_PROMPT)
        finally:
            self._loading_profile = False

    def _on_resize_large_images_toggled(self, checked: bool) -> None:
        self.spins["max_image_size"].setEnabled(bool(checked))
        self.save("resize_large_images", bool(checked))

    def _on_profile_selected(self, index: int) -> None:
        self.flush_pending_saves()
        self._active_profile_idx = index
        self._sync_profiles_ui()
        self.refresh()

    def _on_add_profile(self) -> None:
        self.flush_pending_saves()
        profiles = vision_profiles_from_settings(self.dialog.s)
        if not profiles:
            base = self.fields["model"].text().strip() or "Vision Profile"
            entry: dict[str, Any] = {
                "id": uuid.uuid4().hex[:12],
                "name": unique_profile_name(base, profiles, reserved=RESERVED_OCR_NAMES),
                "base_url": self.fields["base_url"].text().strip() or str(DEFAULTS.get("vision_base_url", "")),
                "api_key": self.fields["api_key"].text(),
                "model": self.fields["model"].text().strip(),
                "timeout": int(self.spins["timeout"].value()),
                "max_image_size": int(self.spins["max_image_size"].value()),
                "resize_large_images": bool(self.resize_large_images.isChecked()),
                "prompt": self.prompt.toPlainText(),
                "verified_config": str(self.dialog.s.get("vision_verified_config", "")),
            }
        else:
            entry = {
                "id": uuid.uuid4().hex[:12],
                "name": unique_profile_name("Vision Profile", profiles, reserved=RESERVED_OCR_NAMES),
                "base_url": str(DEFAULTS.get("vision_base_url", "http://127.0.0.1:1234/v1")),
                "api_key": "",
                "model": "",
                "timeout": int(DEFAULTS.get("vision_timeout", 120)),
                "max_image_size": int(DEFAULTS.get("vision_max_image_size", 2048)),
                "resize_large_images": bool(DEFAULTS.get("vision_resize_large_images", True)),
                "prompt": "",
                "verified_config": "",
            }
        profiles.append(entry)
        self.dialog.s.set("vision_profiles", profiles)
        self._active_profile_idx = len(profiles) - 1
        self._sync_profiles_ui()
        self.service.changed.emit()
        self.profile_bar.focus_name_editor()

    def _on_duplicate_profile(self) -> None:
        self.flush_pending_saves()
        profiles = vision_profiles_from_settings(self.dialog.s)
        if not (0 <= self._active_profile_idx < len(profiles)):
            return
        src = dict(profiles[self._active_profile_idx])
        src["id"] = uuid.uuid4().hex[:12]
        src["name"] = unique_profile_name(
            f"{src.get('name', 'Vision')} Copy", profiles, reserved=RESERVED_OCR_NAMES
        )
        profiles.append(src)
        self.dialog.s.set("vision_profiles", profiles)
        self._active_profile_idx = len(profiles) - 1
        self._sync_profiles_ui()
        self.service.changed.emit()
        self.profile_bar.focus_name_editor()

    def _on_delete_profile(self) -> None:
        self.flush_pending_saves()
        profiles = vision_profiles_from_settings(self.dialog.s)
        if not (0 <= self._active_profile_idx < len(profiles)):
            return
        del profiles[self._active_profile_idx]
        self.dialog.s.set("vision_profiles", profiles)
        self._active_profile_idx = min(self._active_profile_idx, len(profiles) - 1)
        self._sync_profiles_ui()
        self.service.changed.emit()

    def _on_rename_profile(self, raw_name: str) -> None:
        self.flush_pending_saves()
        profiles = vision_profiles_from_settings(self.dialog.s)
        if not (0 <= self._active_profile_idx < len(profiles)):
            return
        cur = profiles[self._active_profile_idx]
        old_name = str(cur.get("name", ""))
        new_name = unique_profile_name(
            raw_name or old_name,
            profiles,
            reserved=RESERVED_OCR_NAMES,
            exclude_id=str(cur.get("id", "")),
        )
        if new_name == old_name:
            if self.profile_bar.ed_name.text() != old_name:
                self._sync_profiles_ui()
            return
        cur["name"] = new_name
        profiles[self._active_profile_idx] = cur
        self.dialog.s.set("vision_profiles", profiles)
        if str(self.dialog.s.get("ocr_backend", "")).strip() == old_name:
            self.dialog.s.set("ocr_backend", new_name)
        self._sync_profiles_ui()
        self.service.changed.emit()

    def schedule_save(self, key: str, value: object) -> None:
        """Queue a field edit to be persisted after a short idle debounce."""
        if self._loading_profile:
            return
        self._pending_saves[key] = value
        self._save_debouncer.trigger()

    def flush_pending_saves(self) -> None:
        """Persist any queued field edits in a single batch and emit changed once."""
        self._save_debouncer.cancel()
        if not self._pending_saves:
            return
        pending = dict(self._pending_saves)
        self._pending_saves.clear()

        profiles = vision_profiles_from_settings(self.dialog.s)
        if 0 <= self._active_profile_idx < len(profiles):
            cur = dict(profiles[self._active_profile_idx])
            changed = False
            for key, value in pending.items():
                if cur.get(key) != value:
                    cur[key] = value
                    changed = True
            if changed:
                cur["verified_config"] = ""
                profiles[self._active_profile_idx] = cur
                self.dialog.s.set("vision_profiles", profiles)
                self.service.changed.emit()
            return

        changed = False
        for key, value in pending.items():
            if self.dialog.s.get(f"vision_{key}") != value:
                self.dialog.s.set(f"vision_{key}", value)
                changed = True
        if changed:
            self.dialog.s.set("vision_verified_config", "")
            self.service.changed.emit()

    def save(self, key: str, value: object) -> None:
        if self._loading_profile:
            return
        self._pending_saves.pop(key, None)
        profiles = vision_profiles_from_settings(self.dialog.s)
        if 0 <= self._active_profile_idx < len(profiles):
            cur = dict(profiles[self._active_profile_idx])
            if cur.get(key) != value:
                cur[key] = value
                cur["verified_config"] = ""
                profiles[self._active_profile_idx] = cur
                self.dialog.s.set("vision_profiles", profiles)
                self.service.changed.emit()
            return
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
        self.flush_pending_saves()
        for key, field in self.fields.items():
            self.save(key, field.text().strip())
        self.service.test_vision(profile_name=self._active_profile_name())

    def cancel(self) -> None:
        self.service.cancel()
        self.message.setText("Cancelling… waiting for the current request to finish or time out.")

    def refresh(self, *_args: object) -> None:
        busy = self.service.busy
        profile_name = self._active_profile_name()
        target_engine = profile_name or VISION_ENGINE
        self.status.setText(self.service.readiness_reason(target_engine) or "Ready for screenshot translation.")
        cfg = self.service.vision_config(profile_name)
        self.test_button.setEnabled(not busy and not cfg.validation_error())
        self.cancel_button.setEnabled(busy)
        self.progress.setVisible(busy)
        valid = not bool(cfg.validation_error())
        is_ready_all = self.service.is_ready(target_engine)
        self.preprocessing_card.set_engine_ready(is_ready_all, busy=busy)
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
        self.spins["max_image_size"].setEnabled(not busy and self.resize_large_images.isChecked())

    def on_progress(self, engine: str, message: str) -> None:
        if engine == VISION_ENGINE:
            self.message.setText(message)
            self.console.append_line(message)

    def on_finished(self, engine: str, _action: str, error: str) -> None:
        if engine == VISION_ENGINE:
            summary = error or "Image test passed. Select LLM vision to translate screenshots directly."
            self.message.setText(summary)
            self.console.append_line(f"ERROR: {error}" if error else f"✓ {summary}")
