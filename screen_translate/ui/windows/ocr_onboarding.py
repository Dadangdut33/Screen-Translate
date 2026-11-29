"""Independent, non-modal OCR onboarding with persistent completion state."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QDialog, QGridLayout, QHBoxLayout, QStackedWidget, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CardWidget,
    ComboBox,
    HyperlinkLabel,
    PrimaryPushButton,
    PushButton,
    SmoothScrollArea,
    StrongBodyLabel,
    SubtitleLabel,
)

from screen_translate.core.ocr.catalog import OCR_ENGINES, VISION_ENGINE
from screen_translate.ui.hotkeys import load_hotkey_bindings, platform_hotkey_status
from screen_translate.ui.theme.style_sheet import StyleSheet
from screen_translate.ui.theme.utils import load_icon
from screen_translate.ui.widgets import InfoBannerCard

if TYPE_CHECKING:
    from screen_translate.ui.controller import AppController


class OCROnboardingWindow(QDialog):
    """Guide, setup controls and completion live outside the translation workspace.

    Closing the window leaves onboarding pending. Explicitly finishing with a
    ready engine or choosing text-only translation persists completion. The same
    window can be reopened later without repeating installation or losing jobs.
    """

    def __init__(self, controller: AppController, parent: QWidget | None = None) -> None:
        super().__init__(parent, Qt.WindowType.Window)
        self.controller = controller
        self.s = controller.settings
        self._setup_pages: dict[str, QWidget] = {}
        self._shortcuts_page: QWidget | None = None
        self.setObjectName("OCROnboardingWindow")
        self.setWindowTitle("Screen Translate — OCR setup")
        self.setWindowIcon(load_icon())
        self.setModal(False)
        self.resize(760, 640)
        self.setMinimumSize(620, 440)
        StyleSheet.SETTINGS_DIALOG.apply(self)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(14)
        layout.addWidget(SubtitleLabel("Set up screen recognition", self))
        self.pages = QStackedWidget(self)
        layout.addWidget(self.pages, 1)
        guide = QWidget(self)
        guide_layout = QVBoxLayout(guide)
        guide_layout.setContentsMargins(0, 0, 12, 0)
        guide_layout.setSpacing(16)
        intro = BodyLabel(
            "Choose an OCR engine for screen capture, or continue with typed translation. "
            "You can change this later.", guide,
        )
        intro.setWordWrap(True)
        guide_layout.addWidget(intro)
        self.engine = ComboBox(guide)
        cards = QGridLayout()
        cards.setSpacing(10)
        self.engine_cards: dict[str, CardWidget] = {}
        descriptions = (
            ("Tesseract", "Lightweight · local", "A good starting point for clear printed text. Requires Tesseract and language packs."),
            ("PaddleOCR", "Neural · local", "For scene text and varied layouts. Install its runtime and download a language model."),
            ("EasyOCR", "Neural · local", "An alternative for supported scripts and scene text. Install its runtime and language models."),
            (VISION_ENGINE, "Image → translation", "Send screenshots to a vision model through OpenRouter or your own compatible endpoint."),
        )
        for index, (name, subtitle, description) in enumerate(descriptions):
            card = CardWidget(guide)
            card.setClickEnabled(True)
            card.setAccessibleName(f"Choose {name}")
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(16, 12, 16, 14)
            card_layout.addWidget(StrongBodyLabel(name, card))
            card_layout.addWidget(BodyLabel(subtitle, card))
            body = BodyLabel(description, card)
            body.setWordWrap(True)
            card_layout.addWidget(body, 1)
            select = PushButton(f"Choose {name}", card)
            select.clicked.connect(lambda _checked=False, value=name: self.engine.setCurrentText(value))
            card.clicked.connect(lambda value=name: self.engine.setCurrentText(value))
            card_layout.addWidget(select)
            self.engine_cards[name] = card
            cards.addWidget(card, index // 2, index % 2)
        cards.setColumnStretch(0, 1)
        cards.setColumnStretch(1, 1)
        guide_layout.addLayout(cards)
        guide_layout.addWidget(StrongBodyLabel("Selected engine", guide))
        self.engine.addItems(list(OCR_ENGINES))
        active = controller.active_ocr_backend_name()
        self.engine.setCurrentText(active if active in OCR_ENGINES else "Tesseract")
        guide_layout.addWidget(self.engine)
        next_steps = CardWidget(guide)
        steps_layout = QVBoxLayout(next_steps)
        steps_layout.setContentsMargins(16, 12, 16, 14)
        steps_layout.addWidget(StrongBodyLabel("Get ready to capture", next_steps))
        self.instructions = BodyLabel(next_steps)
        self.instructions.setWordWrap(True)
        self.instructions.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        steps_layout.addWidget(self.instructions)
        self.help_link = HyperlinkLabel("Installation guide", next_steps)
        steps_layout.addWidget(self.help_link, 0, Qt.AlignmentFlag.AlignLeft)
        guide_layout.addWidget(next_steps)

        shortcuts_card = CardWidget(guide)
        shortcuts_layout = QVBoxLayout(shortcuts_card)
        shortcuts_layout.setContentsMargins(16, 12, 16, 14)
        shortcuts_layout.addWidget(StrongBodyLabel("Shortcuts & OS notice", shortcuts_card))
        self.shortcut_notice = BodyLabel(shortcuts_card)
        self.shortcut_notice.setWordWrap(True)
        self.shortcut_notice.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        shortcuts_layout.addWidget(self.shortcut_notice)
        self.shortcuts_button = PushButton("Customize shortcuts & OS guide", shortcuts_card)
        self.shortcuts_button.setObjectName("onboarding_shortcuts_button")
        self.shortcuts_button.clicked.connect(self._open_shortcuts_guide)
        shortcuts_layout.addWidget(self.shortcuts_button, 0, Qt.AlignmentFlag.AlignLeft)
        guide_layout.addWidget(shortcuts_card)

        guide_layout.addStretch()
        self.pages.addWidget(self._scroll_page(guide))

        self.status = BodyLabel(self)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        buttons = QHBoxLayout()
        self.back_button = PushButton("Back", self)
        self.back_button.clicked.connect(self._show_guide)
        self.text_only_button = PushButton("Use text translation only", self)
        self.text_only_button.clicked.connect(self._finish_text_only)
        self.setup_button = PushButton("Open setup", self)
        self.setup_button.clicked.connect(self._open_setup)
        self.finish_button = PrimaryPushButton("Finish", self)
        self.finish_button.clicked.connect(self._finish_with_ocr)
        buttons.addWidget(self.back_button)
        buttons.addWidget(self.text_only_button)
        buttons.addStretch()
        buttons.addWidget(self.setup_button)
        buttons.addWidget(self.finish_button)
        layout.addLayout(buttons)
        self.engine.currentTextChanged.connect(self._update_instructions)
        self.controller.ocr.changed.connect(self.refresh_status)
        self.controller.ocr.busy_changed.connect(self.refresh_status)
        self._show_guide()
        self._update_instructions(self.engine.currentText())

    def _scroll_page(self, page: QWidget) -> SmoothScrollArea:
        scroll = SmoothScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.enableTransparentBackground()
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setWidget(page)
        # QScrollArea enables auto-fill in setWidget(); retain the themed window background.
        page.setAutoFillBackground(False)
        return scroll

    def _update_instructions(self, engine: str) -> None:
        if engine == "Tesseract":
            text = (
                "1. Click Open setup, then click Install Tesseract to set it up directly from this app "
                "(or expand alternative manual setup).\n"
                "2. Download any language packs you need, or point to an existing Tesseract installation.\n"
                "Refresh OCR status if you installed Tesseract outside the app, then finish setup."
            )
            link = "https://tesseract-ocr.github.io/tessdoc/Installation.html"
            title = "Tesseract installation guide"
        elif engine == VISION_ENGINE:
            text = (
                "1. Enter your endpoint, API key (if required), and a model that accepts images.\n"
                "2. Test the image connection, then finish setup.\n"
                "Captures go directly to this model for translation into the target language in the main window. "
                "Hosted providers receive your screenshots; local endpoints can keep them on your computer."
            )
            link = "https://openrouter.ai/models?fmt=cards&input_modalities=image"
            title = "Browse image-capable models on OpenRouter"
        else:
            text = (
                "1. Install the runtime. If uv is missing, setup can install a private copy for this app.\n"
                "2. Choose your language, then download and validate its models. Start with CPU.\n"
                "The first setup can take several minutes and substantial disk space. "
                "With source language Auto, OCR uses your configured language."
            )
            link = "https://docs.astral.sh/uv/getting-started/installation/"
            title = "About uv installation"
        self.instructions.setText(text)
        self.help_link.setText(title)
        self.help_link.setUrl(link)
        self.refresh_status()

    def _open_setup(self) -> None:
        """Reuse the settings controls; installing and downloading still run off-thread."""
        engine = self.engine.currentText()
        if engine not in self._setup_pages:
            if engine == "Tesseract":
                from screen_translate.ui.pages.settings.ocr import build_tesseract_page

                content = build_tesseract_page(self)
            elif engine == VISION_ENGINE:
                from screen_translate.ui.pages.settings.vision import VisionSettings

                content = VisionSettings(self)
            else:
                from screen_translate.ui.pages.settings.neural_ocr import NeuralOCRSettings

                content = NeuralOCRSettings(self, engine)
            page = self._scroll_page(content)
            self._setup_pages[engine] = page
            self.pages.addWidget(page)
        self.pages.setCurrentWidget(self._setup_pages[engine])
        self.back_button.show()
        self.setup_button.hide()
        self.controller.ocr.refresh(engine)

    def _open_shortcuts_guide(self) -> None:
        if self._shortcuts_page is None:
            from screen_translate.ui.pages.settings.hotkeys import HotkeyBindingsEditor

            content = QWidget(self)
            vl = QVBoxLayout(content)
            vl.setContentsMargins(0, 0, 12, 0)
            vl.setSpacing(12)

            tutorial_text = (
                "• Windows: Global shortcuts work directly. Customize or add bindings below.\n"
                "• macOS: Grant Accessibility (for global shortcuts) and Screen Recording (for capture) in "
                "System Settings → Privacy & Security. You can also trigger actions via macOS Shortcuts.\n"
                "• Linux (X11): Global shortcuts work without root.\n"
                "• Linux (Wayland): Wayland blocks global hotkeys. Bind your desktop shortcut (GNOME, KDE, "
                "Hyprland, Sway) to:\n"
                "    screen-translate --action snip\n"
                "    screen-translate --action snip-lens\n"
                "    screen-translate --action capture"
            )
            vl.addWidget(
                InfoBannerCard(
                    "Shortcut availability & OS setup guide",
                    tutorial_text,
                    content,
                    icon_name="mdi6.information-outline",
                )
            )

            cli_row = QHBoxLayout()
            cli_row.setContentsMargins(0, 0, 0, 0)
            copy_snip = PushButton("Copy: screen-translate --action snip", content)
            copy_lens = PushButton("Copy: screen-translate --action snip-lens", content)
            copy_snip.clicked.connect(lambda: self._copy_cli_command("screen-translate --action snip"))
            copy_lens.clicked.connect(lambda: self._copy_cli_command("screen-translate --action snip-lens"))
            cli_row.addWidget(copy_snip)
            cli_row.addWidget(copy_lens)
            cli_row.addStretch(1)
            vl.addLayout(cli_row)

            self.shortcut_editor = HotkeyBindingsEditor(self.controller, content, compact=True)
            vl.addWidget(self.shortcut_editor, 1)
            self._shortcuts_page = self._scroll_page(content)
            self.pages.addWidget(self._shortcuts_page)

        self.pages.setCurrentWidget(self._shortcuts_page)
        self.back_button.show()
        self.setup_button.hide()

    @staticmethod
    def _copy_cli_command(command: str) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(command)

    def _show_guide(self) -> None:
        self.pages.setCurrentIndex(0)
        self.back_button.hide()
        self.setup_button.show()
        self._refresh_shortcut_notice()

    def _refresh_shortcut_notice(self) -> None:
        status = platform_hotkey_status()
        bindings = [b for b in load_hotkey_bindings(self.s) if b.get("enabled") and b.get("shortcut")]
        active_text = ", ".join(f"{b['action']}: {b['shortcut']}" for b in bindings[:3]) or "none"
        self.shortcut_notice.setText(
            f"{status['platform']}: {status['summary']}\n"
            f"{status['guidance']}\n"
            f"Configured shortcuts: {active_text}"
        )

    def refresh_status(self, *_args: object) -> None:
        engine = self.engine.currentText()
        reason = self.controller.ocr.readiness_reason(engine)
        busy = self.controller.ocr.busy
        self.status.setText("OCR setup is running…" if busy else reason or f"{engine} is ready. Finish to use it.")
        self.finish_button.setEnabled(not reason and not busy)
        self.text_only_button.setEnabled(not busy)
        self._refresh_shortcut_notice()

    def _finish_with_ocr(self) -> None:
        engine = self.engine.currentText()
        if self.controller.ocr.busy or not self.controller.ocr.is_ready(engine):
            return
        self.controller.set_active_ocr_backend(engine)
        self._complete()

    def _finish_text_only(self) -> None:
        if not self.controller.ocr.busy:
            self._complete()

    def _complete(self) -> None:
        self.s.set("ocr_onboarding_completed", True)
        self.accept()
