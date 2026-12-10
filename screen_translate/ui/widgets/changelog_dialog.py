"""Changelog modal dialog and once-after-update display tracking."""

from __future__ import annotations

import html
import re
import sys
from pathlib import Path
from typing import Any

from PyQt6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    PrimaryPushButton,
    SubtitleLabel,
    isDarkTheme,
    themeColor,
)

from screen_translate import __version__
from screen_translate.ui.theme.style_sheet import StyleSheet
from screen_translate.ui.widgets.icons import load_qta_icon

_SECTION_HEADER_RE = re.compile(r"^\[(.+)\]$")
_URL_RE = re.compile(r"(https?://[^\s<>)\]]+)")


def _normalize_version(version: str) -> str:
    return str(version or "").strip().lstrip("vV")


def load_changelog_text() -> str:
    """Return the changelog text from packaged ``assets/Changelog.txt``."""
    candidates: list[Path] = []
    meipass = str(getattr(sys, "_MEIPASS", "") or "").strip()
    if meipass:
        candidates.append(Path(meipass) / "screen_translate" / "assets" / "Changelog.txt")

    pkg_assets = Path(__file__).resolve().parents[2] / "assets"
    candidates.append(pkg_assets / "Changelog.txt")
    for path in candidates:
        try:
            if path.is_file():
                return path.read_text(encoding="utf-8")
        except OSError:
            continue
    return ""


def parse_changelog_sections(text: str) -> list[tuple[str, list[str]]]:
    """Parse ``[Version Title]`` sections and their bullet lines from *text*."""
    sections: list[tuple[str, list[str]]] = []
    current_title: str | None = None
    current_items: list[str] = []

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith("Latest "):
            continue
        m = _SECTION_HEADER_RE.match(line)
        if m:
            if current_title is not None:
                sections.append((current_title, current_items))
            current_title = m.group(1).strip()
            current_items = []
        elif current_title is not None:
            cleaned = line[2:].strip() if line.startswith("- ") else line
            if cleaned:
                current_items.append(cleaned)

    if current_title is not None:
        sections.append((current_title, current_items))
    return sections


def should_show_update_changelog(settings: Any, current_version: str = __version__) -> bool:
    """Return True once per new version when an existing install updates to *current_version*."""
    if settings is None:
        return False
    cur = _normalize_version(current_version)
    if not cur:
        return False
    last_seen = _normalize_version(str(settings.get("last_seen_changelog_version", "") or ""))
    if last_seen == cur:
        return False

    # Avoid competing with the first-run onboarding wizard on a brand-new install.
    if not last_seen and not bool(settings.get("ocr_onboarding_completed", False)):
        settings.set("last_seen_changelog_version", cur)
        return False
    return True


def mark_changelog_seen(settings: Any, current_version: str = __version__) -> None:
    """Persist that the user has seen the changelog for *current_version*."""
    if settings is None:
        return
    cur = _normalize_version(current_version)
    if cur:
        settings.set("last_seen_changelog_version", cur)


def _linkify_escaped(escaped: str, link_color: str) -> str:
    return _URL_RE.sub(
        lambda m: f'<a href="{m.group(1)}" style="color:{link_color}; text-decoration:none;">{m.group(1)}</a>',
        escaped,
    )


def _render_changelog_html(
    sections: list[tuple[str, list[str]]],
    fallback_text: str,
    *,
    dark: bool,
    accent_hex: str,
) -> str:
    text_color = "#e4e4e7" if dark else "#18181b"
    muted_color = "#a1a1aa" if dark else "#52525b"
    card_bg = "rgba(255, 255, 255, 0.04)" if dark else "rgba(0, 0, 0, 0.03)"
    border_color = "rgba(255, 255, 255, 0.10)" if dark else "rgba(0, 0, 0, 0.09)"
    first_bg = "rgba(255, 255, 255, 0.07)" if dark else "rgba(0, 0, 0, 0.045)"

    if not sections:
        body = (
            f"<pre style='white-space:pre-wrap; font-family:inherit; color:{text_color};'>"
            f"{html.escape(fallback_text or 'Changelog is unavailable.')}</pre>"
        )
        return f"<html><body style='color:{text_color};'>{body}</body></html>"

    blocks: list[str] = []
    for idx, (heading, bullets) in enumerate(sections):
        bg = first_bg if idx == 0 else card_bg
        heading_html = html.escape(heading)
        badge = (
            f" <span style='font-size:11px; color:{accent_hex}; font-weight:600;'>(Latest)</span>"
            if idx == 0
            else ""
        )
        items_html = "".join(
            f"<li style='margin: 4px 0; color:{text_color if idx == 0 else muted_color};'>"
            f"{_linkify_escaped(html.escape(b), accent_hex)}</li>"
            for b in bullets
        )
        ul_html = f"<ul style='margin: 6px 0 2px 18px; padding: 0;'>{items_html}</ul>" if items_html else ""
        blocks.append(
            f"<div style='background:{bg}; border:1px solid {border_color}; border-radius:8px; "
            f"padding:10px 14px; margin-bottom:10px;'>"
            f"<div style='font-size:14px; font-weight:600; color:{text_color};'>{heading_html}{badge}</div>"
            f"{ul_html}</div>"
        )

    return f"<html><body style='margin:4px; color:{text_color}; font-size:13px;'>{''.join(blocks)}</body></html>"


class ChangelogDialog(QDialog):
    """Fluent modal displaying release notes from ``screen_translate/assets/Changelog.txt``."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        updated_mode: bool = False,
        current_version: str = __version__,
        changelog_text: str | None = None,
    ) -> None:
        super().__init__(parent)
        self._updated_mode = updated_mode
        self._current_version = _normalize_version(current_version)
        raw_text = changelog_text if changelog_text is not None else load_changelog_text()
        self._sections = parse_changelog_sections(raw_text)

        self.setObjectName("ChangelogDialog")
        self.setWindowTitle(
            f"What's New in v{self._current_version}" if updated_mode else "Screen Translate — Changelog"
        )
        self.resize(680, 520)
        self.setMinimumSize(520, 380)
        StyleSheet.AUXILIARY_WINDOW.apply(self)

        vl = QVBoxLayout(self)
        vl.setContentsMargins(18, 16, 18, 16)
        vl.setSpacing(10)

        header_title = (
            f"Updated to Screen Translate v{self._current_version}"
            if updated_mode
            else "Changelog"
        )
        vl.addWidget(SubtitleLabel(header_title, self))

        sub_text = (
            "Here is what changed in recent releases:"
            if updated_mode
            else "Version history and release notes:"
        )
        sub_lbl = BodyLabel(sub_text, self)
        sub_lbl.setWordWrap(True)
        vl.addWidget(sub_lbl)

        self.browser = QTextBrowser(self)
        self.browser.setObjectName("changelog_text_browser")
        self.browser.setOpenExternalLinks(True)
        self.browser.setFrameShape(QTextBrowser.Shape.NoFrame)
        dark = isDarkTheme()
        accent_hex = themeColor().name()
        bg = "transparent"
        self.browser.setStyleSheet(
            f"QTextBrowser#changelog_text_browser {{ background-color: {bg}; border: none; }}"
        )
        self.browser.setHtml(
            _render_changelog_html(
                self._sections,
                raw_text,
                dark=dark,
                accent_hex=accent_hex,
            )
        )
        vl.addWidget(self.browser, 1)

        footer = QHBoxLayout()
        footer.addStretch(1)
        self.btn_close = PrimaryPushButton("Close", self)
        self.btn_close.setIcon(load_qta_icon("mdi6.check"))
        self.btn_close.clicked.connect(self.accept)
        footer.addWidget(self.btn_close)
        vl.addLayout(footer)
