"""Independent, non-modal step-by-step onboarding wizard with persistent completion state."""

from __future__ import annotations

import html
import os
import re
import sys
from typing import TYPE_CHECKING

from PyQt6.QtCore import QEvent, QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QPainter, QPaintEvent, QPen
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    ComboBox,
    PrimaryPushButton,
    PushButton,
    SegmentedWidget,
    StrongBodyLabel,
    SubtitleLabel,
    SwitchButton,
    isDarkTheme,
    setCustomStyleSheet,
    themeColor,
)

from screen_translate.core.ocr.catalog import OCR_ENGINES, UNLIMITED_OCR_ENGINE, VISION_ENGINE
from screen_translate.ui.hotkeys import load_hotkey_bindings, platform_hotkey_status
from screen_translate.ui.screen_capture import detect_display_environment
from screen_translate.ui.theme.style_sheet import StyleSheet
from screen_translate.ui.theme.utils import load_icon
from screen_translate.ui.widgets import InfoBannerCard
from screen_translate.ui.widgets.icons import load_colored_qta_icon, load_primary_qta_icon, load_qta_icon
from screen_translate.ui.widgets.smooth_scroll import SmoothScrollArea

if TYPE_CHECKING:
    from screen_translate.ui.controller import AppController

_STEP_META: tuple[tuple[str, str, str], ...] = (
    (
        "Welcome",
        "Welcome to Screen Translate",
        "Translate text anywhere on your screen with local or AI OCR, floating overlays, and customizable shortcuts.",
    ),
    (
        "Choose OCR",
        "Choose your OCR engine",
        "Pick an OCR engine to set up now, or skip OCR to use text translation only.",
    ),
    (
        "OCR Setup",
        "Set up your OCR engine",
        "Install the runtime and download language packs (or enter your endpoint). Switch tabs above to set up another.",
    ),
    (
        "OS & Capture",
        "Platform capture setup",
        "Screen capture works differently across Windows, macOS, X11, and Wayland. Review your OS guidance and capture defaults.",
    ),
    (
        "Keybinds",
        "Shortcuts & keybinds",
        "Record or edit global shortcuts for Snip, Area Translate Overlay (Lens), and Capture Window.",
    ),
    (
        "Reader TTS",
        "Reader Text-to-Speech (Optional)",
        "Optional — for the Reader feature only. Set up local neural voices (Kokoro-ONNX or Piper-TTS), or skip to use built-in system voices.",
    ),
    (
        "Ready",
        "Appearance, performance & review",
        "Choose your theme, sound and memory preferences, then review your setup.",
    ),
)

_CODE_SPAN_RE = re.compile(r"`([^`]+)`")


def _contrast_on_color(color: QColor) -> QColor:
    luminance = 0.299 * color.red() + 0.587 * color.green() + 0.114 * color.blue()
    return QColor("#111318") if luminance >= 155 else QColor("#ffffff")


def _format_inline_code_html(text: str, *, dark: bool) -> str:
    code_bg = "rgba(255, 255, 255, 0.09)" if dark else "rgba(0, 0, 0, 0.06)"
    code_fg = "#f4f4f5" if dark else "#18181b"
    parts = _CODE_SPAN_RE.split(text)
    out: list[str] = []
    for idx, part in enumerate(parts):
        if idx % 2 == 1:
            out.append(
                "<code style=\"font-family:'Cascadia Mono','Consolas','Courier New',monospace; "
                f"font-size:12px; background-color:{code_bg}; color:{code_fg};\">"
                f"&nbsp;{html.escape(part)}&nbsp;</code>"
            )
        else:
            out.append(html.escape(part))
    return "".join(out)


def _format_bullets_html(
    items: list[str],
    *,
    dark: bool,
    dot_color: str,
    text_color: str,
) -> str:
    rows: list[str] = []
    for idx, item in enumerate(items):
        pad_bottom = "0px" if idx == len(items) - 1 else "5px"
        rows.append(
            "<tr>"
            f"<td valign='top' style='padding: 0 8px {pad_bottom} 0; color:{dot_color}; font-weight:700;'>•</td>"
            f"<td style='padding: 0 0 {pad_bottom} 0; color:{text_color}; line-height:1.42;'>"
            f"{_format_inline_code_html(item, dark=dark)}</td>"
            "</tr>"
        )
    return f"<table border='0' cellspacing='0' cellpadding='0'>{''.join(rows)}</table>"


def _detect_os_key() -> str:
    if sys.platform == "win32":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    if os.environ.get("XDG_SESSION_TYPE", "").strip().lower() == "wayland":
        return "wayland"
    return "x11"


def _os_capture_guidance_items(os_key: str) -> tuple[str, list[str]]:
    """Return ``(title, bullet_items)`` for how screen capture works on *os_key*."""
    if os_key == "windows":
        return (
            "Windows — Native multi-monitor capture",
            [
                "Screen capture and global shortcuts work directly out of the box — no extra permissions required.",
                "Multi-monitor setups (including negative coordinates and mixed DPI scaling) are detected dynamically.",
                "Choose between Floating Window (resizable capture box) or Virtual Overlay (persistent region) below.",
                "Inspect displays and run live capture tests anytime under Settings → Monitor Debug.",
            ],
        )
    if os_key == "macos":
        return (
            "macOS — Screen Recording & Accessibility permissions",
            [
                "Grant Screen Recording permission in System Settings → Privacy & Security → Screen Recording so Screen Translate can capture screen areas.",
                "Grant Accessibility permission in System Settings → Privacy & Security → Accessibility to enable global keyboard shortcuts.",
                "Restart the app after granting macOS permissions if captures appear blank.",
                "You can also trigger captures via macOS Shortcuts with `screen-translate --action snip`.",
            ],
        )
    if os_key == "wayland":
        return (
            "Linux (Wayland) — Compositor capture & desktop shortcuts",
            [
                "Wayland compositors restrict direct screen grabbing and global hotkeys for security.",
                "Screen Translate integrates with Spectacle (KDE Plasma), GNOME Shell (GNOME), and grim (Hyprland / Sway / wlroots). Keep Capture Backend on Auto or pick yours below.",
                "Bind your desktop environment shortcuts to `screen-translate --action snip`, `screen-translate --action snip-lens`, and `screen-translate --action capture`.",
            ],
        )
    return (
        "Linux (X11) — Direct capture & rootless shortcuts",
        [
            "Direct Qt screen capture and global hotkeys work without root privileges on X11.",
            "Both Floating Window and Virtual Overlay capture modes are supported across multiple monitors.",
            "If you switch to a Wayland session later, leave Capture Backend on Auto and trigger captures via `screen-translate --action ...`.",
        ],
    )


def _os_capture_guidance(os_key: str) -> tuple[str, str]:
    """Return ``(title, detailed plain-text guidance)`` for *os_key*."""
    title, items = _os_capture_guidance_items(os_key)
    return title, "\n".join(f"• {item.replace('`', '')}" for item in items)


class _OnboardingStepper(QWidget):
    """Read-only horizontal numbered progress indicator (non-clickable so steps stay guided)."""

    def __init__(self, labels: list[str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._labels = list(labels)
        self._current_step = 0
        self.setFixedHeight(38)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_step(self, step: int) -> None:
        self._current_step = max(0, min(step, len(self._labels) - 1))
        self.update()

    def reset(self) -> None:
        self._current_step = 0
        self.update()

    def paintEvent(self, _event: QPaintEvent | None) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        dark = isDarkTheme()
        accent = themeColor()
        accent_fg = _contrast_on_color(accent)

        circle_muted_bg = QColor("#2f333d") if dark else QColor("#dfe4ec")
        circle_muted_fg = QColor("#98a0b2") if dark else QColor("#5d6675")
        label_active = QColor("#f4f6fa") if dark else QColor("#161922")
        label_muted = QColor("#8790a2") if dark else QColor("#677080")
        line_muted = QColor("#363a45") if dark else QColor("#d5dbe6")

        n = len(self._labels)
        if n == 0:
            return

        label_font = QFont(self.font())
        label_font.setPointSize(9)
        bold_font = QFont(label_font)
        bold_font.setBold(True)
        num_font = QFont(self.font())
        num_font.setPointSize(8)
        num_font.setBold(True)

        radius = 10.5
        gap_circle_text = 7.0
        cy = self.height() / 2.0

        painter.setFont(bold_font)
        fm_bold = painter.fontMetrics()
        item_widths: list[float] = [
            radius * 2 + gap_circle_text + fm_bold.horizontalAdvance(text) for text in self._labels
        ]

        total_items_w = sum(item_widths)
        avail_w = max(total_items_w + (n - 1) * 18.0, float(self.width()) - 8.0)
        line_gap = max(12.0, (avail_w - total_items_w) / max(1, n - 1)) if n > 1 else 0.0

        x = 4.0
        for idx, text in enumerate(self._labels):
            is_current = idx == self._current_step
            is_done = idx < self._current_step
            item_w = item_widths[idx]

            cx = x + radius
            circle_rect = QRectF(cx - radius, cy - radius, radius * 2, radius * 2)
            if is_current:
                halo = QColor(accent)
                halo.setAlpha(44)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(halo)
                painter.drawEllipse(QPointF(cx, cy), radius + 4.0, radius + 4.0)
            if is_current or is_done:
                painter.setBrush(accent)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawEllipse(circle_rect)
                painter.setPen(accent_fg)
            else:
                painter.setBrush(circle_muted_bg)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawEllipse(circle_rect)
                painter.setPen(circle_muted_fg)

            painter.setFont(num_font)
            painter.drawText(circle_rect, Qt.AlignmentFlag.AlignCenter, "✓" if is_done else str(idx + 1))

            text_x = x + radius * 2 + gap_circle_text
            text_rect = QRectF(text_x, 0.0, item_w - (radius * 2 + gap_circle_text) + 4.0, float(self.height()))
            painter.setFont(bold_font if is_current else label_font)
            painter.setPen(label_active if is_current else label_muted)
            painter.drawText(text_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)

            if idx < n - 1:
                line_start = x + item_w + 8.0
                line_end = x + item_w + line_gap - 8.0
                if line_end > line_start:
                    pen_color = accent if is_done else line_muted
                    painter.setPen(QPen(pen_color, 1.5))
                    painter.drawLine(QPointF(line_start, cy), QPointF(line_end, cy))

            x += item_w + line_gap


class OCROnboardingWindow(QDialog):
    """Focused Fluent step-by-step setup & onboarding wizard outside the main workspace.

    Closing the window leaves onboarding pending. Explicitly finishing with a
    ready engine or choosing text-only translation persists completion. The same
    window can be reopened later without repeating installation or losing jobs.
    """

    def __init__(self, controller: AppController, parent: QWidget | None = None) -> None:
        super().__init__(parent, Qt.WindowType.Window)
        self.controller = controller
        self.s = controller.settings
        self._setup_pages: dict[str, QWidget] = {}
        self._choose_ocr_page: QWidget | None = None
        self._os_capture_page: QWidget | None = None
        self._shortcuts_page: QWidget | None = None
        self._tts_page: QWidget | None = None
        self._tts_settings_widget: object | None = None
        self._ready_page: QWidget | None = None
        self._sw_sound_feedback: SwitchButton | None = None
        self._current_step: int = 0
        self._shortcuts_return_step: int = 3
        self._text_only_mode: bool = False
        self._card_icon_labels: list[tuple[QLabel, str]] = []
        self._card_body_labels: list[BodyLabel] = []
        self._neutral_pills: list[QLabel] = []
        self._recommended_card: CardWidget | None = None
        self._recommended_pill: QLabel | None = None
        self._primary_action_buttons: list[tuple[PrimaryPushButton, str]] = []
        self._secondary_action_buttons: list[tuple[PushButton, str]] = []
        self._row_dividers: list[QFrame] = []
        self._quick_tips_lbl: BodyLabel | None = None
        self._shortcut_card_title: StrongBodyLabel | None = None
        self._shortcut_cli_row: QWidget | None = None
        self._current_os_key: str = _detect_os_key()
        self._applying_surface_theme: bool = False
        self.setObjectName("OCROnboardingWindow")
        self.setWindowTitle("Screen Translate — Setup & Onboarding")
        self.setWindowIcon(load_icon())
        self.setModal(False)
        self.resize(860, 700)
        self.setMinimumSize(680, 540)
        StyleSheet.SETTINGS_DIALOG.apply(self)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 16)
        layout.setSpacing(10)

        # Compact Fluent header with step badge pill
        header_row = QHBoxLayout()
        header_row.setContentsMargins(0, 0, 0, 0)
        header_row.setSpacing(12)
        header_col = QVBoxLayout()
        header_col.setSpacing(2)
        header_col.addWidget(SubtitleLabel("Set up Screen Translate", self))
        header_sub = CaptionLabel(
            "Follow these steps to configure OCR, capture, and shortcuts. You can change everything later in Settings.",
            self,
        )
        header_sub.setWordWrap(True)
        header_col.addWidget(header_sub)
        header_row.addLayout(header_col, 1)

        self._step_badge = QLabel(f"Step 1 of {len(_STEP_META)}", self)
        self._step_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        header_row.addWidget(self._step_badge, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(header_row)

        # Read-only numbered progress stepper
        self.stepper = _OnboardingStepper([m[0] for m in _STEP_META], self)
        layout.addWidget(self.stepper)

        self._top_divider = QFrame(self)
        self._top_divider.setObjectName("OnboardingDivider")
        self._top_divider.setFrameShape(QFrame.Shape.HLine)
        self._top_divider.setFixedHeight(1)
        layout.addWidget(self._top_divider)

        # Clear section banner for the current step
        banner_col = QVBoxLayout()
        banner_col.setContentsMargins(0, 2, 0, 2)
        banner_col.setSpacing(3)
        self._step_heading = QLabel("", self)
        self._step_heading.setObjectName("OnboardingStepHeading")
        self._step_subtitle = CaptionLabel("", self)
        self._step_subtitle.setWordWrap(True)
        banner_col.addWidget(self._step_heading)
        banner_col.addWidget(self._step_subtitle)
        layout.addLayout(banner_col)

        # OCR engine switcher bar (shown only on Step 2 so users can set up multiple OCR engines)
        self._setup_switcher_bar = QWidget(self)
        sw_layout = QVBoxLayout(self._setup_switcher_bar)
        sw_layout.setContentsMargins(0, 0, 0, 4)
        sw_layout.setSpacing(6)
        sw_top = QHBoxLayout()
        sw_top.setContentsMargins(0, 0, 0, 0)
        sw_top.setSpacing(10)
        sw_top.addWidget(CaptionLabel("Switch OCR engine to set up another:", self._setup_switcher_bar))
        self.setup_engine_tabs = SegmentedWidget(self._setup_switcher_bar)
        for eng in OCR_ENGINES:
            self.setup_engine_tabs.addItem(
                routeKey=eng,
                text=eng,
                onClick=lambda _c=False, value=eng: self._select_and_open_setup(value),
            )
        sw_top.addWidget(self.setup_engine_tabs, 1)
        sw_layout.addLayout(sw_top)
        self.instructions = CaptionLabel(self._setup_switcher_bar)
        self.instructions.setWordWrap(True)
        self.instructions.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        sw_layout.addWidget(self.instructions)
        self._setup_switcher_bar.hide()
        layout.addWidget(self._setup_switcher_bar)

        # Main step pages
        self.pages = QStackedWidget(self)
        layout.addWidget(self.pages, 1)

        # ── Step 0: Welcome & Features Overview ──
        welcome = QWidget(self)
        welcome_layout = QVBoxLayout(welcome)
        welcome_layout.setContentsMargins(0, 4, 8, 4)
        welcome_layout.setSpacing(10)

        features_grid = QGridLayout()
        features_grid.setSpacing(10)
        feature_items = (
            (
                "Capture Window",
                "Place a subtle, frameless border overlay over games, videos, or subtitles. Hover for controls or right-click to capture and adjust opacity & border color.",
                "mdi6.monitor-screenshot",
            ),
            (
                "Snip & Quick Menu",
                "Drag any region across single or multi-monitor setups, then pick OCR & Translate, Grab Result, OCR Only, Copy Image, or Save Image from a customizable toolbar.",
                "mdi6.crop",
            ),
            (
                "Area Translate Overlay (Lens)",
                "Translate a region and overlay the translated text directly over the original screenshot in-place with a borderless hover-only toolbar.",
                "mdi6.google-lens",
            ),
            (
                "Customizable Hotkeys & IPC",
                "Create custom task workflows with global shortcuts on Windows, macOS, and X11 — or bind desktop shortcuts via CLI (--action) on Wayland.",
                "mdi6.keyboard-outline",
            ),
            (
                "Reader",
                "Drop a PDF or EPUB into the Reader library. Select text to translate it, listen with Read Aloud, "
                "or save words to Anki. Use OCR for scanned pages.",
                "mdi6.book-open-variant",
            ),
        )
        for idx, (ftitle, fdesc, ficon) in enumerate(feature_items):
            fcard = CardWidget(welcome)
            fc_vl = QVBoxLayout(fcard)
            fc_vl.setContentsMargins(16, 14, 16, 14)
            fc_vl.setSpacing(8)
            frow = QHBoxLayout()
            frow.setSpacing(10)
            ficon_lbl = QLabel("", fcard)
            ficon_lbl.setFixedSize(28, 28)
            ficon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._card_icon_labels.append((ficon_lbl, ficon))
            frow.addWidget(ficon_lbl)
            frow.addWidget(StrongBodyLabel(ftitle, fcard), 1)
            fc_vl.addLayout(frow)
            fbody = BodyLabel(fdesc, fcard)
            fbody.setWordWrap(True)
            self._card_body_labels.append(fbody)
            fc_vl.addWidget(fbody, 1)
            span = 2 if idx == len(feature_items) - 1 and idx % 2 == 0 else 1
            features_grid.addWidget(fcard, idx // 2, idx % 2, 1, span)
        features_grid.setColumnStretch(0, 1)
        features_grid.setColumnStretch(1, 1)
        welcome_layout.addLayout(features_grid)

        detected_os = _detect_os_key()
        os_short = {
            "windows": "Windows: Native multi-monitor capture and global hotkeys work directly out of the box.",
            "macos": "macOS: Grant Screen Recording & Accessibility permissions in System Settings (guided in Step 4).",
            "x11": "Linux (X11): Direct multi-monitor capture and rootless global hotkeys are supported.",
            "wayland": "Linux (Wayland): Uses Spectacle / GNOME Shell / grim for capture and CLI --action commands for shortcuts (guided in Step 4).",
        }[detected_os]
        welcome_layout.addWidget(
            InfoBannerCard(
                "How Screen Translate works on your OS",
                f"{os_short}\nClick Get Started to pick an OCR engine and configure capture & shortcuts.",
                welcome,
                icon_name="mdi6.laptop",
            )
        )
        welcome_layout.addStretch(1)
        self.pages.addWidget(self._scroll_page(welcome))

        # ── Step 1: Choose OCR (focused purely on the 5 OCR engine cards) ──
        guide = QWidget(self)
        guide_layout = QVBoxLayout(guide)
        guide_layout.setContentsMargins(0, 4, 8, 4)
        guide_layout.setSpacing(10)

        self.engine = ComboBox(guide)
        cards = QGridLayout()
        cards.setSpacing(10)
        self.engine_cards: dict[str, CardWidget] = {}
        descriptions = (
            (
                "PaddleOCR",
                "Neural · Local",
                "Strong for stylized fonts, game text, vertical scripts, and complex layouts.",
                "mdi6.brain",
                True,
            ),
            (
                "Tesseract",
                "Lightweight · Local",
                "Fast and reliable for printed text, UI labels, and documents. Installs directly from this app.",
                "mdi6.text-recognition",
                False,
            ),
            (
                "EasyOCR",
                "Neural · Local",
                "Alternative local neural OCR with broad multi-language scene-text support.",
                "mdi6.eye-outline",
                False,
            ),
            (
                UNLIMITED_OCR_ENGINE,
                "Baidu OCR-3.0 · Server or Local",
                "Baidu's Unlimited OCR Works (Unlimited-OCR-2) for high-accuracy multilingual parsing via SGLang/vLLM server or local uv runtime.",
                "mdi6.text-box-search-outline",
                False,
            ),
            (
                VISION_ENGINE,
                "Cloud or Local AI · Image → Translation",
                "Sends screenshots directly to an image-capable LLM via OpenRouter or a custom endpoint.",
                "mdi6.image-search-outline",
                False,
            ),
        )
        for index, (name, subtitle, description, icon_name, is_recommended) in enumerate(descriptions):
            card = CardWidget(guide)
            card.setClickEnabled(True)
            card.setAccessibleName(f"Choose {name}")
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(16, 14, 16, 14)
            card_layout.setSpacing(8)

            title_row = QHBoxLayout()
            title_row.setSpacing(10)
            icon_lbl = QLabel("", card)
            icon_lbl.setFixedSize(28, 28)
            icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._card_icon_labels.append((icon_lbl, icon_name))
            title_row.addWidget(icon_lbl)

            title_meta = QVBoxLayout()
            title_meta.setContentsMargins(0, 0, 0, 0)
            title_meta.setSpacing(2)
            title_meta.addWidget(StrongBodyLabel(name, card))
            sub_lbl = CaptionLabel(subtitle, card)
            title_meta.addWidget(sub_lbl)
            title_row.addLayout(title_meta, 1)

            if is_recommended:
                rec_pill = QLabel("Recommended", card)
                title_row.addWidget(rec_pill, 0, Qt.AlignmentFlag.AlignTop)
                self._recommended_card = card
                self._recommended_pill = rec_pill
            card_layout.addLayout(title_row)

            body = BodyLabel(description, card)
            body.setWordWrap(True)
            self._card_body_labels.append(body)
            card_layout.addWidget(body, 1)

            if is_recommended:
                select_btn = PrimaryPushButton(f"Set up {name} →", card)
                select_btn.clicked.connect(lambda _checked=False, value=name: self._select_and_open_setup(value))
                card_layout.addWidget(select_btn)
                self._primary_action_buttons.append((select_btn, icon_name))
            else:
                alt_btn = PushButton(f"Set up {name} →", card)
                alt_btn.clicked.connect(lambda _checked=False, value=name: self._select_and_open_setup(value))
                card_layout.addWidget(alt_btn)
                self._secondary_action_buttons.append((alt_btn, icon_name))
            card.clicked.connect(lambda value=name: self._select_and_open_setup(value))
            self.engine_cards[name] = card
            cards.addWidget(card, index // 2, index % 2)
        cards.setColumnStretch(0, 1)
        cards.setColumnStretch(1, 1)
        guide_layout.addLayout(cards)
        guide_layout.addStretch(1)

        self.engine.addItems(list(OCR_ENGINES))
        active = controller.active_ocr_backend_name()
        self.engine.setCurrentText(active if active in OCR_ENGINES else "PaddleOCR")
        self.engine.hide()

        self._choose_ocr_page = self._scroll_page(guide)
        self.pages.addWidget(self._choose_ocr_page)

        # Eagerly create shortcut_notice & shortcuts_button (displayed on Step 5 Keybinds)
        self.shortcut_notice = CaptionLabel(self)
        self.shortcut_notice.setTextFormat(Qt.TextFormat.RichText)
        self.shortcut_notice.setWordWrap(True)
        self.shortcut_notice.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.shortcut_notice.hide()
        self.shortcuts_button = PushButton("Keybinds", self)
        self.shortcuts_button.setObjectName("onboarding_shortcuts_button")
        self.shortcuts_button.clicked.connect(self._open_shortcuts_guide)
        self.shortcuts_button.hide()

        # Bottom divider + status + footer buttons
        self._bottom_divider = QFrame(self)
        self._bottom_divider.setObjectName("OnboardingDivider")
        self._bottom_divider.setFrameShape(QFrame.Shape.HLine)
        self._bottom_divider.setFixedHeight(1)
        layout.addWidget(self._bottom_divider)

        self.status = CaptionLabel(self)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.back_button = PushButton("Back", self)
        self.back_button.clicked.connect(self._go_back)

        self.text_only_button = PushButton("Use text translation only", self)
        self.text_only_button.setIcon(load_colored_qta_icon("mdi6.alert-outline", "#d97706"))
        self.text_only_button.setToolTip(
            "Skips OCR setup and continues to OS & Capture and Keybinds — you can set up an OCR engine later in Settings."
        )
        self.text_only_button.clicked.connect(self._on_text_only_clicked)

        self.get_started_button = PrimaryPushButton("Get Started →", self)
        self.get_started_button.clicked.connect(self._show_choose_ocr)

        self.setup_button = PushButton("Open setup", self)
        self.setup_button.clicked.connect(self._open_setup)

        self.next_capture_button = PrimaryPushButton("Next: OS & Capture →", self)
        self.next_capture_button.clicked.connect(self._open_os_capture_page)

        self.next_keybinds_button = PrimaryPushButton("Next: Keybinds →", self)
        self.next_keybinds_button.setIcon(load_primary_qta_icon("mdi6.keyboard-outline"))
        self.next_keybinds_button.clicked.connect(self._open_shortcuts_guide)

        self.next_tts_button = PrimaryPushButton("Next: Reader TTS (Optional) →", self)
        self.next_tts_button.setIcon(load_primary_qta_icon("mdi6.volume-high"))
        self.next_tts_button.clicked.connect(self._open_tts_page)

        self.next_ready_button = PrimaryPushButton("Next: Review →", self)
        self.next_ready_button.clicked.connect(self._open_ready_page)

        self.finish_button = PrimaryPushButton("Finish", self)
        self.finish_button.clicked.connect(self._finish_with_ocr)

        buttons.addWidget(self.back_button)
        buttons.addStretch(1)
        buttons.addWidget(self.text_only_button)
        buttons.addWidget(self.get_started_button)
        buttons.addWidget(self.setup_button)
        buttons.addWidget(self.next_capture_button)
        buttons.addWidget(self.next_keybinds_button)
        buttons.addWidget(self.next_tts_button)
        buttons.addWidget(self.next_ready_button)
        buttons.addWidget(self.finish_button)
        layout.addLayout(buttons)

        self.engine.currentTextChanged.connect(self._update_instructions)
        self.controller.ocr.changed.connect(self.refresh_status)
        self.controller.ocr.busy_changed.connect(self.refresh_status)
        if hasattr(self.controller, "tts"):
            self.controller.tts.changed.connect(self.refresh_status)
            self.controller.tts.busy_changed.connect(self.refresh_status)
        self._apply_surface_theme()
        self._show_welcome()
        self._update_instructions(self.engine.currentText())

    def changeEvent(self, event: QEvent) -> None:  # type: ignore[override]
        super().changeEvent(event)
        if event.type() in (QEvent.Type.PaletteChange, QEvent.Type.StyleChange):
            if hasattr(self, "_top_divider") and not self._applying_surface_theme:
                self._apply_surface_theme()

    def _apply_surface_theme(self) -> None:
        if self._applying_surface_theme:
            return
        self._applying_surface_theme = True
        try:
            dark = isDarkTheme()
            accent = themeColor()
            accent_hex = accent.name()
            accent_fg = _contrast_on_color(accent).name()
            div_color = "rgba(255, 255, 255, 22)" if dark else "rgba(0, 0, 0, 20)"
            div_qss = f"QFrame#OnboardingDivider {{ background-color: {div_color}; border: none; }}"
            self._top_divider.setStyleSheet(div_qss)
            self._bottom_divider.setStyleSheet(div_qss)
            for row_div in self._row_dividers:
                row_div.setStyleSheet(f"background-color: {div_color}; border: none;")

            heading_fg = "#f4f4f5" if dark else "#18181b"
            body_soft_fg = "#b4b4bc" if dark else "#52525b"
            pill_bg = "rgba(255, 255, 255, 0.08)" if dark else "rgba(0, 0, 0, 0.06)"
            pill_fg = "#d4d4d8" if dark else "#3f3f46"
            icon_bg = f"rgba({accent.red()}, {accent.green()}, {accent.blue()}, 28)"
            rec_border = f"rgba({accent.red()}, {accent.green()}, {accent.blue()}, 120)"
            rec_bg = "rgba(255, 255, 255, 0.05)" if dark else "rgba(255, 255, 255, 0.88)"

            self._step_heading.setStyleSheet(
                f"color: {heading_fg}; font-size: 16px; font-weight: 600; background: transparent;"
            )
            self._step_badge.setStyleSheet(
                f"background-color: {pill_bg}; color: {pill_fg}; "
                "border-radius: 10px; padding: 3px 10px; font-size: 11px; font-weight: 600;"
            )
            for body_lbl in self._card_body_labels:
                body_lbl.setStyleSheet(f"color: {body_soft_fg}; background: transparent;")
            for pill_lbl in self._neutral_pills:
                pill_lbl.setStyleSheet(
                    f"background-color: {pill_bg}; color: {pill_fg}; "
                    "border-radius: 8px; padding: 2px 8px; font-size: 11px; font-weight: 600;"
                )
            if self._recommended_card is not None:
                self._recommended_card.setObjectName("RecommendedEngineCard")
                self._recommended_card.setStyleSheet(
                    f"CardWidget#RecommendedEngineCard {{ background-color: {rec_bg}; "
                    f"border: 1px solid {rec_border}; border-radius: 8px; }}"
                )
            if self._recommended_pill is not None:
                self._recommended_pill.setStyleSheet(
                    f"background-color: rgba({accent.red()}, {accent.green()}, {accent.blue()}, 28); "
                    f"color: {accent_hex}; border: 1px solid {rec_border}; "
                    "border-radius: 9px; padding: 2px 8px; font-size: 11px; font-weight: 600;"
                )

            # Style "Use text translation only" as a clear warning button
            if dark:
                warn_bg = "rgba(245, 158, 11, 42)"
                warn_hover = "rgba(245, 158, 11, 68)"
                warn_border = "rgba(245, 158, 11, 140)"
                warn_text = "#fcd34d"
                warn_icon = "#fbbf24"
            else:
                warn_bg = "rgba(245, 158, 11, 34)"
                warn_hover = "rgba(245, 158, 11, 58)"
                warn_border = "rgba(217, 119, 6, 150)"
                warn_text = "#92400e"
                warn_icon = "#b45309"
            warn_qss = (
                f"PushButton {{ background-color: {warn_bg}; color: {warn_text}; "
                f"border: 1px solid {warn_border}; border-radius: 6px; }} "
                f"PushButton:hover {{ background-color: {warn_hover}; }}"
            )
            setCustomStyleSheet(self.text_only_button, warn_qss, warn_qss)
            self.text_only_button.setIcon(load_colored_qta_icon("mdi6.alert-outline", warn_icon))

            for lbl, icon_name in self._card_icon_labels:
                lbl.setStyleSheet(f"background-color: {icon_bg}; border-radius: 7px;")
                lbl.setPixmap(load_colored_qta_icon(icon_name, accent_hex).pixmap(16, 16))
            for btn, icon_name in self._primary_action_buttons:
                btn.setIcon(load_colored_qta_icon(icon_name, accent_fg))
            for btn, icon_name in self._secondary_action_buttons:
                btn.setIcon(load_colored_qta_icon(icon_name, accent_hex))
            if self._os_capture_page is not None:
                self._show_os_guidance(self._current_os_key)
            if self._quick_tips_lbl is not None:
                self._refresh_quick_tips_html()
            if hasattr(self, "shortcut_notice"):
                self._refresh_shortcut_notice()
            self._refresh_ready_summary()
            self.stepper.update()
        finally:
            self._applying_surface_theme = False

    def _set_step_header(self, step_index: int) -> None:
        self._current_step = step_index
        self.stepper.set_step(step_index)
        _short, heading, subtitle = _STEP_META[step_index]
        if step_index == 2:
            heading = f"Set up {self.engine.currentText()}"
        self._step_badge.setText(f"Step {step_index + 1} of {len(_STEP_META)}")
        self._step_heading.setText(heading)
        self._step_subtitle.setText(subtitle)
        self._setup_switcher_bar.setVisible(step_index == 2)
        self.refresh_status()

    def reset_to_start(self) -> None:
        """Reset the wizard back to Step 1 (Welcome) and refresh readiness."""
        self._text_only_mode = False
        self.stepper.reset()
        self._show_welcome()
        self.refresh_status()

    def _select_and_open_setup(self, engine: str) -> None:
        """Select *engine* and continue directly to its setup page in one click."""
        self._text_only_mode = False
        self.engine.setCurrentText(engine)
        self._open_setup()

    def _on_text_only_clicked(self) -> None:
        """Skip OCR setup and advance to Step 4 (OS & Capture), or finish if already on Step 7."""
        if self.controller.ocr.busy:
            return
        self._text_only_mode = True
        if self._current_step == 6:
            self._finish_text_only()
            return
        self._open_os_capture_page()

    def _go_back(self) -> None:
        """Navigate back one step in the guided onboarding flow."""
        if self._current_step == 6:
            self._open_tts_page()
        elif self._current_step == 5:
            self._open_shortcuts_guide()
        elif self._current_step == 4:
            if self._shortcuts_return_step == 0:
                self._show_welcome()
            elif self._shortcuts_return_step == 1:
                self._show_choose_ocr()
            else:
                self._open_os_capture_page()
        elif self._current_step == 3:
            if self._text_only_mode:
                self._show_choose_ocr()
            else:
                self._open_setup()
        elif self._current_step == 2:
            self._show_choose_ocr()
        else:
            self._show_welcome()

    def _scroll_page(self, page: QWidget) -> SmoothScrollArea:
        scroll = SmoothScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.enableTransparentBackground()
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setWidget(page)
        # QScrollArea enables auto-fill in setWidget(); retain the themed window background.
        page.setAutoFillBackground(False)
        return scroll

    def _update_instructions(self, engine: str) -> None:
        if engine == "Tesseract":
            text = (
                "Install Tesseract directly from this app (or expand alternative manual setup), "
                "then download any language packs you need."
            )
        elif engine == UNLIMITED_OCR_ENGINE:
            text = (
                "Connect to a Baidu Unlimited-OCR-2 server (SGLang / vLLM / Baidu Cloud) and test the connection, "
                "or switch to Local Transformers mode to install the uv runtime."
            )
        elif engine == VISION_ENGINE:
            text = (
                "Enter your endpoint, API key (if required), and an image-capable model, then test the connection. "
                "Captures go directly to this model for translation."
            )
        else:
            text = (
                "Install the runtime, choose your language, then download and validate its models. "
                "Start with CPU for the smoothest first setup."
            )
        self.instructions.setText(text)
        self.refresh_status()

    def _open_setup(self) -> None:
        """Reuse the settings controls; installing and downloading still run off-thread."""
        self._text_only_mode = False
        engine = self.engine.currentText()
        if engine not in self._setup_pages:
            if engine == "Tesseract":
                from screen_translate.ui.pages.settings.ocr import build_tesseract_page

                content = build_tesseract_page(self)
            elif engine == UNLIMITED_OCR_ENGINE:
                from screen_translate.ui.pages.settings.unlimited_ocr import UnlimitedOCRSettings

                content = UnlimitedOCRSettings(self)
            elif engine == VISION_ENGINE:
                from screen_translate.ui.pages.settings.vision import VisionSettings

                content = VisionSettings(self)
            else:
                from screen_translate.ui.pages.settings.neural_ocr import NeuralOCRSettings

                content = NeuralOCRSettings(self, engine)
            page = self._scroll_page(content)
            self._setup_pages[engine] = page
            self.pages.addWidget(page)
        self.setup_engine_tabs.setCurrentItem(engine)
        self.pages.setCurrentWidget(self._setup_pages[engine])
        self._set_step_header(2)
        self.back_button.show()
        self.text_only_button.hide()
        self.get_started_button.hide()
        self.setup_button.hide()
        self.next_capture_button.show()
        self.next_keybinds_button.hide()
        self.next_tts_button.hide()
        self.next_ready_button.hide()
        self.finish_button.hide()
        self.controller.ocr.refresh(engine)

    def _open_os_capture_page(self) -> None:
        if self._os_capture_page is None:
            content = QWidget(self)
            vl = QVBoxLayout(content)
            vl.setContentsMargins(0, 4, 8, 4)
            vl.setSpacing(12)

            detected_os = _detect_os_key()
            env = detect_display_environment()
            os_labels = {
                "windows": "Windows",
                "macos": "macOS",
                "x11": "Linux (X11)",
                "wayland": "Linux (Wayland)",
            }

            # Detected OS banner + switcher to inspect other platforms
            os_card = CardWidget(content)
            oc_vl = QVBoxLayout(os_card)
            oc_vl.setContentsMargins(16, 14, 16, 14)
            oc_vl.setSpacing(8)
            oc_top = QHBoxLayout()
            oc_top.addWidget(
                StrongBodyLabel(f"Detected platform: {os_labels[detected_os]}", os_card), 1
            )
            self._os_guide_tabs = SegmentedWidget(os_card)
            for key, label in os_labels.items():
                self._os_guide_tabs.addItem(
                    routeKey=key,
                    text=label,
                    onClick=lambda _c=False, k=key: self._show_os_guidance(k),
                )
            oc_top.addWidget(self._os_guide_tabs)
            oc_vl.addLayout(oc_top)

            self._os_guide_title = StrongBodyLabel("", os_card)
            self._os_guide_body = BodyLabel("", os_card)
            self._os_guide_body.setTextFormat(Qt.TextFormat.RichText)
            self._os_guide_body.setWordWrap(True)
            self._os_guide_body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            oc_vl.addWidget(self._os_guide_title)
            oc_vl.addWidget(self._os_guide_body)

            if detected_os == "wayland" or sys.platform.startswith("linux"):
                tools = env["external_tools"]
                found = ", ".join(k for k, ok in tools.items() if ok) or "none detected"
                oc_vl.addWidget(CaptionLabel(f"Detected Linux capture tools: {found}", os_card))

            self._os_guide_tabs.setCurrentItem(detected_os)
            self._show_os_guidance(detected_os)
            vl.addWidget(os_card)

            # Capture defaults card
            cap_card = CardWidget(content)
            cc_vl = QVBoxLayout(cap_card)
            cc_vl.setContentsMargins(16, 14, 16, 14)
            cc_vl.setSpacing(10)
            cc_vl.addWidget(StrongBodyLabel("Capture preferences", cap_card))

            mode_row = QHBoxLayout()
            mode_row.setSpacing(12)
            mode_col = QVBoxLayout()
            mode_col.setSpacing(2)
            mode_col.addWidget(BodyLabel("Capture Window mode", cap_card))
            mode_desc = CaptionLabel(
                "Floating Window lets you position a resizable frame; Virtual Overlay remembers a screen region.",
                cap_card,
            )
            mode_desc.setWordWrap(True)
            mode_col.addWidget(mode_desc)
            mode_row.addLayout(mode_col, 1)
            self._cb_capture_mode = ComboBox(cap_card)
            self._cb_capture_mode.addItems(["Floating Window", "Virtual Overlay"])
            self._cb_capture_mode.setCurrentText(str(self.s.get("capture_mode", "Floating Window")))
            self._cb_capture_mode.currentTextChanged.connect(lambda v: self.s.set("capture_mode", v))
            mode_row.addWidget(self._cb_capture_mode)
            cc_vl.addLayout(mode_row)

            def _add_row_divider() -> None:
                div = QFrame(cap_card)
                div.setFrameShape(QFrame.Shape.HLine)
                div.setFixedHeight(1)
                dark_now = isDarkTheme()
                div_c = "rgba(255, 255, 255, 22)" if dark_now else "rgba(0, 0, 0, 20)"
                div.setStyleSheet(f"background-color: {div_c}; border: none;")
                self._row_dividers.append(div)
                cc_vl.addWidget(div)

            _add_row_divider()

            if sys.platform.startswith("linux"):
                backend_row = QHBoxLayout()
                backend_row.setSpacing(12)
                backend_col = QVBoxLayout()
                backend_col.setSpacing(2)
                backend_col.addWidget(BodyLabel("Linux capture backend", cap_card))
                backend_desc = CaptionLabel(
                    "Auto picks Spectacle, GNOME Shell, or grim for your desktop session.",
                    cap_card,
                )
                backend_desc.setWordWrap(True)
                backend_col.addWidget(backend_desc)
                backend_row.addLayout(backend_col, 1)
                self._cb_linux_backend = ComboBox(cap_card)
                self._cb_linux_backend.addItems(["Auto", "Spectacle", "GNOME Shell", "grim"])
                self._cb_linux_backend.setCurrentText(str(self.s.get("capture_backend", "Auto")))
                self._cb_linux_backend.currentTextChanged.connect(lambda v: self.s.set("capture_backend", v))
                backend_row.addWidget(self._cb_linux_backend)
                cc_vl.addLayout(backend_row)
                _add_row_divider()

            menu_row = QHBoxLayout()
            menu_row.setSpacing(12)
            menu_col = QVBoxLayout()
            menu_col.setSpacing(2)
            menu_col.addWidget(BodyLabel("Show Quick Menu after snip selection", cap_card))
            menu_desc = CaptionLabel(
                "Choose OCR & Translate, Area Translate Overlay (Lens), Grab Result, or Copy Image right after snipping.",
                cap_card,
            )
            menu_desc.setWordWrap(True)
            menu_col.addWidget(menu_desc)
            menu_row.addLayout(menu_col, 1)
            self._sw_snip_menu = SwitchButton(cap_card)
            self._sw_snip_menu.setChecked(bool(self.s.get("snip_show_action_menu", True)))
            self._sw_snip_menu.checkedChanged.connect(lambda v: self.s.set("snip_show_action_menu", v))
            menu_row.addWidget(self._sw_snip_menu)
            cc_vl.addLayout(menu_row)
            vl.addWidget(cap_card)

            vl.addWidget(
                InfoBannerCard(
                    "Multi-monitor & capture debugging",
                    "Having trouble with multi-monitor coordinates, DPI scaling, or blank captures? "
                    "You can debug your display layout, identify screens, sync capture overlays, and run live "
                    "capture tests anytime in Settings → Monitor Debug.",
                    content,
                    icon_name="mdi6.monitor-dashboard",
                )
            )
            vl.addStretch(1)

            self._os_capture_page = self._scroll_page(content)
            self.pages.addWidget(self._os_capture_page)

        self.pages.setCurrentWidget(self._os_capture_page)
        self._set_step_header(3)
        self.back_button.show()
        self.text_only_button.hide()
        self.get_started_button.hide()
        self.setup_button.hide()
        self.next_capture_button.hide()
        self.next_keybinds_button.show()
        self.next_tts_button.hide()
        self.next_ready_button.hide()
        self.finish_button.hide()

    def _show_os_guidance(self, os_key: str) -> None:
        self._current_os_key = os_key
        title, items = _os_capture_guidance_items(os_key)
        dark = isDarkTheme()
        accent_hex = themeColor().name()
        text_color = "#d4d4d8" if dark else "#3f3f46"
        self._os_guide_title.setText(title)
        self._os_guide_body.setText(
            _format_bullets_html(items, dark=dark, dot_color=accent_hex, text_color=text_color)
        )

    def _open_shortcuts_guide(self) -> None:
        if self._shortcuts_page is None:
            from screen_translate.ui.pages.settings.hotkeys import HotkeyBindingsEditor

            content = QWidget(self)
            vl = QVBoxLayout(content)
            vl.setContentsMargins(0, 4, 8, 4)
            vl.setSpacing(10)

            status_card = CardWidget(content)
            sc_hl = QHBoxLayout(status_card)
            sc_hl.setContentsMargins(16, 12, 16, 12)
            sc_hl.setSpacing(12)

            accent = themeColor()
            accent_hex = accent.name()
            icon_bg = f"rgba({accent.red()}, {accent.green()}, {accent.blue()}, 28)"
            sc_icon = QLabel("", status_card)
            sc_icon.setFixedSize(28, 28)
            sc_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
            sc_icon.setStyleSheet(f"background-color: {icon_bg}; border-radius: 7px;")
            sc_icon.setPixmap(load_colored_qta_icon("mdi6.keyboard-outline", accent_hex).pixmap(16, 16))
            self._card_icon_labels.append((sc_icon, "mdi6.keyboard-outline"))
            sc_hl.addWidget(sc_icon, 0, Qt.AlignmentFlag.AlignTop)

            sc_text_col = QVBoxLayout()
            sc_text_col.setContentsMargins(0, 0, 0, 0)
            sc_text_col.setSpacing(3)
            self._shortcut_card_title = StrongBodyLabel("", status_card)
            sc_text_col.addWidget(self._shortcut_card_title)
            self.shortcut_notice.setParent(status_card)
            self.shortcut_notice.show()
            sc_text_col.addWidget(self.shortcut_notice)

            cli_wrap = QWidget(status_card)
            cli_row = QHBoxLayout(cli_wrap)
            cli_row.setContentsMargins(0, 6, 0, 0)
            cli_row.setSpacing(8)
            copy_snip = PushButton("Copy: screen-translate --action snip", cli_wrap)
            copy_snip.setIcon(load_qta_icon("mdi6.content-copy"))
            copy_lens = PushButton("Copy: screen-translate --action snip-lens", cli_wrap)
            copy_lens.setIcon(load_qta_icon("mdi6.content-copy"))
            copy_snip.clicked.connect(lambda: self._copy_cli_command("screen-translate --action snip"))
            copy_lens.clicked.connect(lambda: self._copy_cli_command("screen-translate --action snip-lens"))
            cli_row.addWidget(copy_snip)
            cli_row.addWidget(copy_lens)
            cli_row.addStretch(1)
            self._shortcut_cli_row = cli_wrap
            sc_text_col.addWidget(cli_wrap)

            sc_hl.addLayout(sc_text_col, 1)
            vl.addWidget(status_card)

            self.shortcut_editor = HotkeyBindingsEditor(self.controller, content, compact=True)
            vl.addWidget(self.shortcut_editor, 1)
            self._shortcuts_page = self._scroll_page(content)
            self.pages.addWidget(self._shortcuts_page)

        if self._current_step not in (5, 6):
            self._shortcuts_return_step = self._current_step if self._current_step in (0, 1) else 3
        self._refresh_shortcut_notice()
        self.pages.setCurrentWidget(self._shortcuts_page)
        self._set_step_header(4)
        self.back_button.show()
        self.text_only_button.hide()
        self.get_started_button.hide()
        self.setup_button.hide()
        self.next_capture_button.hide()
        self.next_keybinds_button.hide()
        self.next_tts_button.show()
        self.next_ready_button.hide()
        self.finish_button.hide()

    def _open_tts_page(self) -> None:
        if self._tts_page is None:
            from screen_translate.ui.pages.settings.tts import TTSSettingsPage

            content = QWidget(self)
            vl = QVBoxLayout(content)
            vl.setContentsMargins(0, 4, 8, 4)
            vl.setSpacing(12)
            tts_ctrl = getattr(self.controller, "tts", None)
            if tts_ctrl is None:
                from screen_translate.ui.tts_controller import TTSController

                tts_ctrl = TTSController(self.s, self)
            self._tts_settings_widget = TTSSettingsPage(self.s, tts_ctrl, content, onboarding_mode=True)
            vl.addWidget(self._tts_settings_widget)
            self._tts_page = self._scroll_page(content)
            self.pages.addWidget(self._tts_page)

        self.pages.setCurrentWidget(self._tts_page)
        self._set_step_header(5)
        self.back_button.show()
        self.text_only_button.hide()
        self.get_started_button.hide()
        self.setup_button.hide()
        self.next_capture_button.hide()
        self.next_keybinds_button.hide()
        self.next_tts_button.hide()
        self.next_ready_button.setText("Skip / Next: Review →")
        self.next_ready_button.show()
        self.finish_button.hide()

    def _open_ready_page(self) -> None:
        if self._ready_page is None:
            content = QWidget(self)
            vl = QVBoxLayout(content)
            vl.setContentsMargins(0, 4, 8, 4)
            vl.setSpacing(12)

            theme_card = CardWidget(content)
            tc_vl = QVBoxLayout(theme_card)
            tc_vl.setContentsMargins(16, 14, 16, 14)
            tc_vl.setSpacing(8)
            tc_vl.addWidget(StrongBodyLabel("Appearance mode", theme_card))
            tc_sub = CaptionLabel("Switch between Dark and Light themes immediately.", theme_card)
            tc_sub.setWordWrap(True)
            tc_vl.addWidget(tc_sub)
            self._theme_segment = SegmentedWidget(theme_card)
            self._theme_segment.addItem(
                routeKey="Dark",
                text="Dark",
                onClick=lambda _c=False: self._set_app_theme("Dark"),
            )
            self._theme_segment.addItem(
                routeKey="Light",
                text="Light",
                onClick=lambda _c=False: self._set_app_theme("Light"),
            )
            current_theme = "Light" if str(self.s.get("theme", "Dark")).title() == "Light" else "Dark"
            self._theme_segment.setCurrentItem(current_theme)
            tc_vl.addWidget(self._theme_segment, 0, Qt.AlignmentFlag.AlignLeft)
            vl.addWidget(theme_card)

            sound_card = CardWidget(content)
            sc_snd_vl = QVBoxLayout(sound_card)
            sc_snd_vl.setContentsMargins(16, 14, 16, 14)
            sc_snd_vl.setSpacing(6)
            snd_row = QHBoxLayout()
            snd_row.setSpacing(12)
            snd_col = QVBoxLayout()
            snd_col.setSpacing(2)
            snd_col.addWidget(StrongBodyLabel("Sound feedback", sound_card))
            snd_desc = CaptionLabel(
                "Play gentle audio cues for captures, OCR, translations, copies, and alerts. "
                "Customize per-action sounds anytime in Settings → Sound.",
                sound_card,
            )
            snd_desc.setWordWrap(True)
            snd_col.addWidget(snd_desc)
            snd_row.addLayout(snd_col, 1)
            self._sw_sound_feedback = SwitchButton(sound_card)
            self._sw_sound_feedback.setObjectName("onboarding_sound_switch")
            self._sw_sound_feedback.setChecked(bool(self.s.get("sound_feedback_enabled", True)))
            self._sw_sound_feedback.checkedChanged.connect(
                lambda v: self.s.set("sound_feedback_enabled", bool(v))
            )
            snd_row.addWidget(self._sw_sound_feedback)
            sc_snd_vl.addLayout(snd_row)
            vl.addWidget(sound_card)

            from screen_translate.ui.pages.settings.performance import PerformancePolicyGroup

            vl.addWidget(PerformancePolicyGroup(self.s, content, onboarding=True))

            summary_card = CardWidget(content)
            sc_vl = QVBoxLayout(summary_card)
            sc_vl.setContentsMargins(16, 14, 16, 14)
            sc_vl.setSpacing(8)
            sc_vl.addWidget(StrongBodyLabel("Your setup summary", summary_card))
            self._summary_ocr_lbl = BodyLabel("", summary_card)
            self._summary_ocr_lbl.setTextFormat(Qt.TextFormat.RichText)
            self._summary_ocr_lbl.setWordWrap(True)
            self._summary_capture_lbl = BodyLabel("", summary_card)
            self._summary_capture_lbl.setTextFormat(Qt.TextFormat.RichText)
            self._summary_capture_lbl.setWordWrap(True)
            self._summary_keys_lbl = BodyLabel("", summary_card)
            self._summary_keys_lbl.setTextFormat(Qt.TextFormat.RichText)
            self._summary_keys_lbl.setWordWrap(True)
            self._summary_tts_lbl = BodyLabel("", summary_card)
            self._summary_tts_lbl.setTextFormat(Qt.TextFormat.RichText)
            self._summary_tts_lbl.setWordWrap(True)
            sc_vl.addWidget(self._summary_ocr_lbl)
            sc_vl.addWidget(self._summary_capture_lbl)
            sc_vl.addWidget(self._summary_keys_lbl)
            sc_vl.addWidget(self._summary_tts_lbl)
            vl.addWidget(summary_card)

            tips_card = CardWidget(content)
            tips_vl = QVBoxLayout(tips_card)
            tips_vl.setContentsMargins(16, 14, 16, 14)
            tips_vl.setSpacing(8)
            tips_vl.addWidget(StrongBodyLabel("Quick tips", tips_card))
            self._quick_tips_lbl = BodyLabel(tips_card)
            self._quick_tips_lbl.setTextFormat(Qt.TextFormat.RichText)
            self._quick_tips_lbl.setWordWrap(True)
            self._refresh_quick_tips_html()
            tips_vl.addWidget(self._quick_tips_lbl)
            vl.addWidget(tips_card)
            vl.addStretch(1)

            self._ready_page = self._scroll_page(content)
            self.pages.addWidget(self._ready_page)

        if self._sw_sound_feedback is not None:
            self._sw_sound_feedback.blockSignals(True)
            self._sw_sound_feedback.setChecked(bool(self.s.get("sound_feedback_enabled", True)))
            self._sw_sound_feedback.blockSignals(False)
        self._refresh_ready_summary()
        self.pages.setCurrentWidget(self._ready_page)
        self._set_step_header(6)
        self.back_button.show()
        self.text_only_button.show()
        self.get_started_button.hide()
        self.setup_button.hide()
        self.next_capture_button.hide()
        self.next_keybinds_button.hide()
        self.next_tts_button.hide()
        self.next_ready_button.hide()
        self.finish_button.show()

    def _set_app_theme(self, theme_name: str) -> None:
        from screen_translate.ui.pages.settings.appearance import apply_live_theme

        self.s.set("theme", theme_name)
        apply_live_theme(theme_name)
        self._apply_surface_theme()

    def _refresh_quick_tips_html(self) -> None:
        if self._quick_tips_lbl is None:
            return
        dark = isDarkTheme()
        accent_hex = themeColor().name()
        text_color = "#d4d4d8" if dark else "#3f3f46"
        tips_items = [
            "Use Snip & Translate to drag any screen area and pick an action from the Quick Menu.",
            "Use Area Translate Overlay (Lens) to overlay translated text directly on the screenshot.",
            "Inspect connected displays or test capture modes anytime under `Settings → Monitor Debug`.",
            "Redo this onboarding wizard anytime from `Settings → General` or `Settings → OCR`.",
        ]
        self._quick_tips_lbl.setText(
            _format_bullets_html(tips_items, dark=dark, dot_color=accent_hex, text_color=text_color)
        )

    def _refresh_ready_summary(self) -> None:
        if self._ready_page is None:
            return
        dark = isDarkTheme()
        label_fg = "#f4f4f5" if dark else "#18181b"
        value_fg = "#d4d4d8" if dark else "#3f3f46"
        if self._text_only_mode:
            ocr_state = "Skipped (Text translation only — set up an OCR engine anytime in `Settings → OCR`)"
        else:
            ready_list = self.controller.ocr.ready_engines()
            chosen = self._preferred_ready_engine()
            if chosen is not None:
                others = [e for e in ready_list if e != chosen]
                extra = f" (also ready: {', '.join(others)})" if others else ""
                ocr_state = f"Ready — {chosen}{extra}"
            else:
                engine = self.engine.currentText()
                reason = self.controller.ocr.readiness_reason(engine)
                ocr_state = f"Not ready yet ({engine}) — {reason}"

        self._summary_ocr_lbl.setText(
            f"<span style='color:{label_fg}; font-weight:600;'>OCR Engine:</span> "
            f"<span style='color:{value_fg};'>{_format_inline_code_html(ocr_state, dark=dark)}</span>"
        )
        capture_mode = str(self.s.get("capture_mode", "Floating Window"))
        quick_menu_state = "On" if self.s.get("snip_show_action_menu", True) else "Off"
        self._summary_capture_lbl.setText(
            f"<span style='color:{label_fg}; font-weight:600;'>Capture:</span> "
            f"<span style='color:{value_fg};'>{html.escape(capture_mode)} · Snip Quick Menu {quick_menu_state}</span>"
        )
        bindings = [b for b in load_hotkey_bindings(self.s) if b.get("enabled") and b.get("shortcut")]
        if bindings:
            key_parts = []
            for b in bindings[:4]:
                desc = str(b.get("description") or str(b.get("action", "")).replace("_", " ").title())
                sc = str(b.get("shortcut", ""))
                key_parts.append(f"{html.escape(desc)} {_format_inline_code_html(f'`{sc}`', dark=dark)}")
            keys_html = "&nbsp;&nbsp;·&nbsp;&nbsp;".join(key_parts)
        else:
            keys_html = "No active global shortcuts"
        self._summary_keys_lbl.setText(
            f"<span style='color:{label_fg}; font-weight:600;'>Keybinds:</span> "
            f"<span style='color:{value_fg};'>{keys_html}</span>"
        )
        tts_srv = str(self.s.get("reader_speech_service", "") or "")
        if tts_srv in ("kokoro", "piper"):
            from screen_translate.core.tts import SERVICE_TO_TTS_ENGINE

            engine_name = SERVICE_TO_TTS_ENGINE[tts_srv]
            ready = self.controller.tts.is_ready(engine_name)
            state = "Ready" if ready else "Setup incomplete"
            tts_txt = f"{engine_name} ({state} · Reader only)"
        elif tts_srv == "local":
            tts_txt = "OS Local WAV (Reader only)"
        else:
            tts_txt = "Built-in system speech (Optional · Reader only)"
        self._summary_tts_lbl.setText(
            f"<span style='color:{label_fg}; font-weight:600;'>Reader TTS:</span> "
            f"<span style='color:{value_fg};'>{html.escape(tts_txt)}</span>"
        )

    @staticmethod
    def _copy_cli_command(command: str) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(command)

    def _show_welcome(self) -> None:
        self.pages.setCurrentIndex(0)
        self._set_step_header(0)
        self.back_button.hide()
        self.text_only_button.hide()
        self.get_started_button.show()
        self.setup_button.hide()
        self.next_capture_button.hide()
        self.next_keybinds_button.hide()
        self.next_tts_button.hide()
        self.next_ready_button.hide()
        self.finish_button.hide()
        self._refresh_shortcut_notice()

    def _show_choose_ocr(self) -> None:
        if self._choose_ocr_page is not None:
            self.pages.setCurrentWidget(self._choose_ocr_page)
        self._set_step_header(1)
        self.back_button.show()
        self.text_only_button.show()
        self.get_started_button.hide()
        self.setup_button.show()
        self.next_capture_button.hide()
        self.next_keybinds_button.hide()
        self.next_tts_button.hide()
        self.next_ready_button.hide()
        self.finish_button.hide()
        self._refresh_shortcut_notice()

    def _show_guide(self) -> None:
        self._show_choose_ocr()

    def _refresh_shortcut_notice(self) -> None:
        status = platform_hotkey_status()
        supported = bool(status.get("supported"))
        available = bool(status.get("available"))
        platform_name = str(status.get("platform", ""))
        dark = isDarkTheme()

        if self._shortcut_card_title is not None:
            if supported and available:
                self._shortcut_card_title.setText(f"Global hotkeys active ({platform_name})")
            elif not supported:
                self._shortcut_card_title.setText(f"Desktop shortcut setup ({platform_name})")
            else:
                self._shortcut_card_title.setText(f"Permission required ({platform_name})")

        if self._shortcut_cli_row is not None:
            self._shortcut_cli_row.setVisible(not supported)

        raw_msg = (
            f"{platform_name}: {status['summary']}"
            if (supported and available)
            else f"{platform_name}: {status['summary']} {status['guidance']}"
        )
        self.shortcut_notice.setText(_format_inline_code_html(raw_msg, dark=dark))

    def _preferred_ready_engine(self) -> str | None:
        engine = self.engine.currentText()
        if self.controller.ocr.is_ready(engine):
            return engine
        ready = self.controller.ocr.ready_engines()
        return ready[0] if ready else None

    def refresh_status(self, *_args: object) -> None:
        engine = self.engine.currentText()
        reason = self.controller.ocr.readiness_reason(engine)
        tts_busy = bool(getattr(getattr(self.controller, "tts", None), "busy", False))
        busy = self.controller.ocr.busy or tts_busy
        ready_list = self.controller.ocr.ready_engines()
        ready_set = set(ready_list)
        for eng in OCR_ENGINES:
            item = self.setup_engine_tabs.items.get(eng)
            if item is not None:
                item.setText(f"{eng} ✓" if eng in ready_set else eng)

        effective_ready = self._preferred_ready_engine()
        if self._current_step == 0:
            self.status.setText("")
            self.status.hide()
        else:
            self.status.show()
            if busy:
                self.status.setText("Reader speech setup is running…" if tts_busy else "OCR setup is running…")
            elif self._text_only_mode:
                self.status.setText("Text translation only selected (OCR skipped).")
            elif self._current_step >= 3 and effective_ready is not None:
                # Once past OCR setup, if any OCR engine is ready, clear any stale install warning.
                self.status.setText(f"Ready to capture with {effective_ready}.")
            elif not reason:
                self.status.setText(f"{engine} is ready.")
            elif ready_list:
                self.status.setText(f"Ready: {', '.join(ready_list)} · ({engine} is not set up yet)")
            else:
                self.status.setText(reason)

        self.finish_button.setEnabled((self._text_only_mode or effective_ready is not None) and not busy)
        self.text_only_button.setEnabled(not busy)
        self._refresh_shortcut_notice()
        if self._sw_sound_feedback is not None:
            self._sw_sound_feedback.blockSignals(True)
            self._sw_sound_feedback.setChecked(bool(self.s.get("sound_feedback_enabled", True)))
            self._sw_sound_feedback.blockSignals(False)
        self._refresh_ready_summary()

    def _finish_with_ocr(self) -> None:
        if self.controller.ocr.busy:
            return
        if self._text_only_mode:
            self._complete()
            return
        chosen = self._preferred_ready_engine()
        if chosen is None:
            return
        self.controller.set_active_ocr_backend(chosen)
        self._complete()

    def _finish_text_only(self) -> None:
        if not self.controller.ocr.busy:
            self._complete()

    def _complete(self) -> None:
        self.s.set("ocr_onboarding_completed", True)
        self.accept()
