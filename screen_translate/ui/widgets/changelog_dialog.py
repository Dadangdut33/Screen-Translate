"""Changelog modal dialog with Fluent vertical release timeline and update tracking."""

from __future__ import annotations

import html
import re
import sys
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QPointF, Qt
from PyQt6.QtGui import QColor, QPainter, QPaintEvent, QPen
from PyQt6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    PrimaryPushButton,
    SmoothScrollArea,
    StrongBodyLabel,
    SubtitleLabel,
    isDarkTheme,
    themeColor,
)

from screen_translate import __version__
from screen_translate.ui.theme.style_sheet import StyleSheet
from screen_translate.ui.theme.utils import load_icon
from screen_translate.ui.widgets.icons import load_colored_qta_icon

_SECTION_HEADER_RE = re.compile(r"^\[(.+)\]$")
_VERSION_SPLIT_RE = re.compile(r"^(V?\d+(?:\.\d+)+(?:[-.\w]*)?)(?:\s+[-\u2013:]?\s*|\s+)(.+)$", re.IGNORECASE)
_CODE_SPAN_RE = re.compile(r"`([^`]+)`")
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


def _split_version_heading(heading: str) -> tuple[str, str]:
    """Split a changelog heading like ``V3.0.1 Title`` into ``(version, title)``."""
    stripped = heading.strip()
    m = _VERSION_SPLIT_RE.match(stripped)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    return "", stripped


def _linkify_escaped(escaped: str, link_color: str) -> str:
    return _URL_RE.sub(
        lambda m: f'<a href="{m.group(1)}" style="color:{link_color}; text-decoration:none;">{m.group(1)}</a>',
        escaped,
    )


def _format_bullet_rich_text(text: str, *, dark: bool, accent_hex: str) -> str:
    """Convert inline backtick code spans and URLs into clean Fluent-themed HTML."""
    code_bg = "rgba(255, 255, 255, 0.08)" if dark else "rgba(0, 0, 0, 0.06)"
    code_fg = "#f4f4f5" if dark else "#18181b"
    parts = _CODE_SPAN_RE.split(text)
    rendered: list[str] = []
    for idx, part in enumerate(parts):
        if idx % 2 == 1:
            rendered.append(
                "<code style=\"font-family:'Cascadia Mono','Consolas','Courier New',monospace; "
                f"font-size:12px; background-color:{code_bg}; color:{code_fg};\">"
                f"&nbsp;{html.escape(part)}&nbsp;</code>"
            )
        else:
            rendered.append(_linkify_escaped(html.escape(part), accent_hex))
    return "".join(rendered)


def _contrast_on_color(color: QColor) -> QColor:
    luminance = 0.299 * color.red() + 0.587 * color.green() + 0.114 * color.blue()
    return QColor("#111318") if luminance >= 155 else QColor("#ffffff")


class _TimelineRail(QWidget):
    """Vertical timeline rail with connecting lines and a Fluent milestone dot."""

    def __init__(
        self,
        *,
        is_first: bool,
        is_last: bool,
        is_latest: bool,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._is_first = is_first
        self._is_last = is_last
        self._is_latest = is_latest
        self.setFixedWidth(28)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)

    def paintEvent(self, _event: QPaintEvent | None) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        dark = isDarkTheme()
        accent = themeColor()

        cx = self.width() / 2.0
        cy = 24.0
        node_r = 6.0 if self._is_latest else 4.5
        line_color = QColor("#363a45") if dark else QColor("#d5dbe6")
        line_pen = QPen(line_color, 1.8)

        if not self._is_first:
            painter.setPen(line_pen)
            painter.drawLine(QPointF(cx, 0.0), QPointF(cx, max(0.0, cy - node_r - 3.0)))

        if not self._is_last:
            painter.setPen(line_pen)
            painter.drawLine(QPointF(cx, cy + node_r + 3.0), QPointF(cx, float(self.height())))

        if self._is_latest:
            halo = QColor(accent)
            halo.setAlpha(48)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(halo)
            painter.drawEllipse(QPointF(cx, cy), node_r + 4.0, node_r + 4.0)

            painter.setBrush(accent)
            painter.drawEllipse(QPointF(cx, cy), node_r, node_r)

            inner = _contrast_on_color(accent)
            painter.setBrush(inner)
            painter.drawEllipse(QPointF(cx, cy), 2.1, 2.1)
        else:
            node_fill = QColor("#2f333d") if dark else QColor("#e8ecf3")
            node_ring = QColor("#525866") if dark else QColor("#b7c0cf")
            painter.setPen(QPen(node_ring, 1.5))
            painter.setBrush(node_fill)
            painter.drawEllipse(QPointF(cx, cy), node_r, node_r)

        painter.end()


class ChangelogDialog(QDialog):
    """Fluent vertical release-timeline modal displaying ``assets/Changelog.txt``."""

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
        self._raw_text = changelog_text if changelog_text is not None else load_changelog_text()
        self._sections = parse_changelog_sections(self._raw_text)
        self.timeline_cards: list[CardWidget] = []

        self.setObjectName("ChangelogDialog")
        self.setWindowTitle(
            f"What's New in v{self._current_version}" if updated_mode else "Changelog"
        )
        self.setWindowIcon(load_icon())
        self.resize(760, 580)
        self.setMinimumSize(560, 420)
        StyleSheet.AUXILIARY_WINDOW.apply(self)

        dark = isDarkTheme()
        accent = themeColor()
        accent_hex = accent.name()
        accent_fg = _contrast_on_color(accent).name()
        muted_fg = "#a1a1aa" if dark else "#52525b"
        text_fg = "#f4f4f5" if dark else "#18181b"
        div_color = "rgba(255, 255, 255, 22)" if dark else "rgba(0, 0, 0, 20)"
        pill_muted_bg = "rgba(255, 255, 255, 0.08)" if dark else "rgba(0, 0, 0, 0.06)"
        pill_muted_fg = "#d4d4d8" if dark else "#3f3f46"
        latest_card_bg = "rgba(255, 255, 255, 0.05)" if dark else "rgba(255, 255, 255, 0.85)"
        latest_card_border = (
            f"rgba({accent.red()}, {accent.green()}, {accent.blue()}, 120)"
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(10)

        # Header
        header_row = QHBoxLayout()
        header_row.setContentsMargins(0, 0, 0, 0)
        header_row.setSpacing(12)

        header_col = QVBoxLayout()
        header_col.setContentsMargins(0, 0, 0, 0)
        header_col.setSpacing(2)
        header_title = (
            f"Updated to Screen Translate v{self._current_version}"
            if updated_mode
            else "Release Timeline & Changelog"
        )
        header_col.addWidget(SubtitleLabel(header_title, self))
        sub_text = (
            "Here is what changed in recent releases:"
            if updated_mode
            else "Version history, new features, and fixes across Screen Translate releases."
        )
        sub_lbl = CaptionLabel(sub_text, self)
        sub_lbl.setWordWrap(True)
        sub_lbl.setStyleSheet(f"color: {muted_fg}; background: transparent;")
        header_col.addWidget(sub_lbl)
        header_row.addLayout(header_col, 1)

        if self._current_version:
            ver_badge = QLabel(f"v{self._current_version}", self)
            ver_badge.setStyleSheet(
                f"background-color: {pill_muted_bg}; color: {pill_muted_fg}; "
                f"border-radius: 10px; padding: 3px 10px; font-size: 11px; font-weight: 600;"
            )
            header_row.addWidget(ver_badge, 0, Qt.AlignmentFlag.AlignTop)

        root.addLayout(header_row)

        top_divider = QFrame(self)
        top_divider.setFrameShape(QFrame.Shape.HLine)
        top_divider.setFixedHeight(1)
        top_divider.setStyleSheet(f"background-color: {div_color}; border: none;")
        root.addWidget(top_divider)

        # Vertical Fluent Timeline Scroll Area
        self.scroll_area = SmoothScrollArea(self)
        self.scroll_area.setObjectName("changelog_scroll_area")
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll_area.setStyleSheet(
            "SmoothScrollArea#changelog_scroll_area, SmoothScrollArea#changelog_scroll_area > QWidget > QWidget "
            "{ background: transparent; border: none; }"
        )

        timeline_host = QWidget(self.scroll_area)
        timeline_host.setObjectName("changelog_timeline_host")
        timeline_host.setStyleSheet("QWidget#changelog_timeline_host { background: transparent; }")
        timeline_layout = QVBoxLayout(timeline_host)
        timeline_layout.setContentsMargins(2, 6, 8, 6)
        timeline_layout.setSpacing(0)

        if not self._sections:
            fallback_card = CardWidget(timeline_host)
            card_vl = QVBoxLayout(fallback_card)
            card_vl.setContentsMargins(16, 12, 16, 12)
            fallback_lbl = BodyLabel(self._raw_text.strip() or "Changelog is unavailable.", fallback_card)
            fallback_lbl.setWordWrap(True)
            card_vl.addWidget(fallback_lbl)
            timeline_layout.addWidget(fallback_card)
            self.timeline_cards.append(fallback_card)
        else:
            total = len(self._sections)
            for idx, (heading, bullets) in enumerate(self._sections):
                is_latest = idx == 0
                is_last = idx == total - 1
                row_widget = QWidget(timeline_host)
                row_widget.setStyleSheet("background: transparent;")
                row_hl = QHBoxLayout(row_widget)
                row_hl.setContentsMargins(0, 0, 0, 0)
                row_hl.setSpacing(10)

                rail = _TimelineRail(
                    is_first=is_latest,
                    is_last=is_last,
                    is_latest=is_latest,
                    parent=row_widget,
                )
                row_hl.addWidget(rail)

                card_wrap = QVBoxLayout()
                card_wrap.setContentsMargins(0, 4, 0, 0 if is_last else 12)
                card_wrap.setSpacing(0)

                card = CardWidget(row_widget)
                if is_latest:
                    card.setObjectName("LatestChangelogCard")
                    card.setStyleSheet(
                        f"CardWidget#LatestChangelogCard {{ background-color: {latest_card_bg}; "
                        f"border: 1px solid {latest_card_border}; border-radius: 10px; }}"
                    )
                card_vl = QVBoxLayout(card)
                card_vl.setContentsMargins(16, 12, 16, 12)
                card_vl.setSpacing(8)

                ver_tag, release_title = _split_version_heading(heading)
                title_row = QHBoxLayout()
                title_row.setContentsMargins(0, 0, 0, 0)
                title_row.setSpacing(8)

                if ver_tag:
                    tag_lbl = QLabel(ver_tag, card)
                    if is_latest:
                        tag_lbl.setStyleSheet(
                            f"background-color: {accent_hex}; color: {accent_fg}; "
                            "border-radius: 6px; padding: 2px 8px; font-size: 11px; font-weight: 700;"
                        )
                    else:
                        tag_lbl.setStyleSheet(
                            f"background-color: {pill_muted_bg}; color: {pill_muted_fg}; "
                            "border-radius: 6px; padding: 2px 8px; font-size: 11px; font-weight: 600;"
                        )
                    title_row.addWidget(tag_lbl, 0, Qt.AlignmentFlag.AlignTop)

                title_lbl = StrongBodyLabel(release_title or heading, card)
                title_lbl.setWordWrap(True)
                title_lbl.setStyleSheet(f"color: {text_fg}; background: transparent;")
                title_row.addWidget(title_lbl, 1)

                if is_latest:
                    latest_pill = QLabel("Latest", card)
                    latest_pill.setStyleSheet(
                        f"background-color: rgba({accent.red()}, {accent.green()}, {accent.blue()}, 28); "
                        f"color: {accent_hex}; border: 1px solid {latest_card_border}; "
                        "border-radius: 9px; padding: 1px 8px; font-size: 11px; font-weight: 600;"
                    )
                    title_row.addWidget(latest_pill, 0, Qt.AlignmentFlag.AlignTop)

                card_vl.addLayout(title_row)

                if bullets:
                    bullets_col = QVBoxLayout()
                    bullets_col.setContentsMargins(2, 0, 0, 0)
                    bullets_col.setSpacing(5)
                    bullet_color = text_fg if is_latest else muted_fg
                    dot_color = accent_hex if is_latest else muted_fg
                    for bullet in bullets:
                        b_row = QHBoxLayout()
                        b_row.setContentsMargins(0, 0, 0, 0)
                        b_row.setSpacing(8)

                        dot = QLabel("•", card)
                        dot.setFixedWidth(10)
                        dot.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
                        dot.setStyleSheet(
                            f"color: {dot_color}; background: transparent; font-weight: 700;"
                        )
                        b_row.addWidget(dot)

                        b_lbl = BodyLabel(card)
                        b_lbl.setTextFormat(Qt.TextFormat.RichText)
                        b_lbl.setText(_format_bullet_rich_text(bullet, dark=dark, accent_hex=accent_hex))
                        b_lbl.setWordWrap(True)
                        b_lbl.setOpenExternalLinks(True)
                        b_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
                        b_lbl.setStyleSheet(f"color: {bullet_color}; background: transparent;")
                        b_row.addWidget(b_lbl, 1)
                        bullets_col.addLayout(b_row)
                    card_vl.addLayout(bullets_col)

                self.timeline_cards.append(card)
                card_wrap.addWidget(card)
                row_hl.addLayout(card_wrap, 1)
                timeline_layout.addWidget(row_widget)

        timeline_layout.addStretch(1)
        self.scroll_area.setWidget(timeline_host)
        root.addWidget(self.scroll_area, 1)

        bottom_divider = QFrame(self)
        bottom_divider.setFrameShape(QFrame.Shape.HLine)
        bottom_divider.setFixedHeight(1)
        bottom_divider.setStyleSheet(f"background-color: {div_color}; border: none;")
        root.addWidget(bottom_divider)

        footer = QHBoxLayout()
        footer.setContentsMargins(0, 2, 0, 0)
        count_text = f"{len(self._sections)} release{'s' if len(self._sections) != 1 else ''}" if self._sections else ""
        if count_text:
            count_lbl = CaptionLabel(count_text, self)
            count_lbl.setStyleSheet(f"color: {muted_fg}; background: transparent;")
            footer.addWidget(count_lbl)
        footer.addStretch(1)

        self.btn_close = PrimaryPushButton("Got it" if updated_mode else "Close", self)
        self.btn_close.setIcon(load_colored_qta_icon("mdi6.check", accent_fg))
        self.btn_close.clicked.connect(self.accept)
        footer.addWidget(self.btn_close)
        root.addLayout(footer)

    def plain_text(self) -> str:
        """Return all parsed section headings and bullets as plain text."""
        if not self._sections:
            return self._raw_text.strip()
        lines: list[str] = []
        for heading, bullets in self._sections:
            lines.append(heading)
            lines.extend(bullets)
        return "\n".join(lines)
