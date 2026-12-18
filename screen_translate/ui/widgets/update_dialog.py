"""Fluent release-notes and update confirmation dialog."""

from __future__ import annotations

import html
import logging
import re
from datetime import datetime

import requests
from PyQt6.QtCore import QObject, QRunnable, Qt, QThreadPool, QUrl, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QDesktopServices, QMouseEvent, QPixmap, QResizeEvent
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
    IndeterminateProgressBar,
    PrimaryPushButton,
    ProgressBar,
    PushButton,
    SmoothScrollArea,
    StrongBodyLabel,
    SubtitleLabel,
    isDarkTheme,
    qconfig,
    themeColor,
)

from screen_translate.ui.theme.style_sheet import StyleSheet
from screen_translate.ui.theme.utils import load_icon
from screen_translate.ui.widgets.changelog_dialog import _contrast_on_color, _linkify_escaped
from screen_translate.ui.widgets.icons import load_colored_qta_icon, load_qta_icon
from screen_translate.ui.widgets.ocr_setup import OCRSetupConsole

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_BULLET_RE = re.compile(r"^(?:[-*+]|\d+[.)])\s+(.+)$")
_BOLD_RE = re.compile(r"\*\*([^*]+)\*\*")
_MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\((https?://[^)\s]+)\)")
_HTML_IMG_RE = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
_HTML_ATTR_RE = re.compile(r"""(\w+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""")
_MD_LINK_RE = re.compile(r"(?<!!)\[([^\]]+)\]\((https?://[^)\s]+)\)")
_CODE_SPAN_RE = re.compile(r"`([^`]+)`")
_BADGE_HOST_TOKENS = ("img.shields.io", "shields.io/badge", "badgen.net", "codecov.io/gh/")
_MAX_RELEASE_IMAGE_BYTES = 12 * 1024 * 1024
logger = logging.getLogger(__name__)
_STOP_HEADINGS = (
    "downloads",
    "installation",
    "quick install",
    "latest commit",
    "checksums",
    "sha256",
    "assets",
    "additional downloads",
)


def _normalize_version(version: str) -> str:
    return str(version or "").strip().lstrip("vV")


def _format_published_date(iso_str: str) -> str:
    """Format an ISO-8601 GitHub timestamp into a readable date string."""
    cleaned = str(iso_str or "").strip()
    if not cleaned:
        return ""
    try:
        dt = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
        return dt.strftime("%b %d, %Y")
    except ValueError:
        return cleaned[:10] if len(cleaned) >= 10 else ""


def _is_badge_image_url(url: str) -> bool:
    low = url.lower()
    return any(tok in low for tok in _BADGE_HOST_TOKENS) or low.endswith("/badge.svg")


def extract_release_images(text: str) -> tuple[str, list[tuple[str, str]]]:
    """Extract Markdown and HTML ``<img>`` tags from *text*.

    Returns ``(remaining_text, [(url, alt), ...])`` with badge images ignored.
    """
    images: list[tuple[str, str]] = []

    def _collect_html_img(match: re.Match[str]) -> str:
        tag = match.group(0)
        attrs: dict[str, str] = {}
        for am in _HTML_ATTR_RE.finditer(tag):
            key = am.group(1).lower()
            val = am.group(2) if am.group(2) is not None else (am.group(3) if am.group(3) is not None else am.group(4))
            attrs[key] = html.unescape(val or "").strip()
        src = attrs.get("src", "")
        if src.startswith(("http://", "https://")) and not _is_badge_image_url(src):
            images.append((src, attrs.get("alt", "")))
            return ""
        return "" if src else tag

    def _collect_md_img(match: re.Match[str]) -> str:
        alt = match.group(1).strip()
        src = match.group(2).strip()
        if src.startswith(("http://", "https://")) and not _is_badge_image_url(src):
            images.append((src, alt))
        return ""

    cleaned = _HTML_IMG_RE.sub(_collect_html_img, text)
    cleaned = _MD_IMAGE_RE.sub(_collect_md_img, cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    return cleaned, images


def parse_release_changelog(body: str) -> list[tuple[str, list[str]]]:
    """Parse GitHub release or commit markdown into ``(section_heading, items)`` pairs.

    Strips top-level duplicate version headings, standalone badge images, and
    trailing CI download/checksum boilerplate sections while preserving screenshot images.
    """
    text = str(body or "").strip()
    if not text:
        return []

    sections: list[tuple[str, list[str]]] = []
    current_heading: str | None = None
    current_items: list[str] = []
    seen_any_heading = False

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line in {"---", "***", "___"} or line.startswith(("<!--", "[![")):
            continue
        if line.startswith("!["):
            rem, imgs = extract_release_images(line)
            if not rem and not imgs:
                continue

        hm = _HEADING_RE.match(line)
        if hm:
            hashes, heading_text = hm.group(1), hm.group(2).strip()
            low_heading = heading_text.lower()
            if any(low_heading == prefix or low_heading.startswith(f"{prefix} ") or low_heading.startswith(f"{prefix}—") or low_heading.startswith(f"{prefix}-") for prefix in _STOP_HEADINGS):
                break
            if len(hashes) == 1 and not seen_any_heading:
                seen_any_heading = True
                continue
            seen_any_heading = True
            if current_heading is not None and current_items:
                sections.append((current_heading, current_items))
            current_heading = heading_text
            current_items = []
            continue

        bm = _BULLET_RE.match(line)
        item_text = bm.group(1).strip() if bm else line.lstrip("> ").strip()
        if not item_text:
            continue
        if current_heading is None:
            current_heading = "What's Changed"
        current_items.append(item_text)

    if current_heading is not None and current_items:
        sections.append((current_heading, current_items))
    return sections


def _format_release_rich_text(text: str, *, dark: bool, accent_hex: str) -> str:
    """Render inline code, bold spans, markdown links, and URLs cleanly as HTML."""
    code_bg = "rgba(255, 255, 255, 0.08)" if dark else "rgba(0, 0, 0, 0.06)"
    code_fg = "#f4f4f5" if dark else "#18181b"
    out: list[str] = []

    for idx, segment in enumerate(_CODE_SPAN_RE.split(text)):
        if idx % 2 == 1:
            out.append(
                "<code style=\"font-family:'Cascadia Mono','Consolas','Courier New',monospace; "
                f"font-size:12px; background-color:{code_bg}; color:{code_fg};\">"
                f"&nbsp;{html.escape(segment)}&nbsp;</code>"
            )
            continue

        # Tokenize markdown links before escaping surrounding text
        pos = 0
        for lm in _MD_LINK_RE.finditer(segment):
            plain = segment[pos : lm.start()]
            if plain:
                escaped = html.escape(plain)
                escaped = _BOLD_RE.sub(r"<b>\1</b>", escaped)
                out.append(_linkify_escaped(escaped, accent_hex))
            label_html = _BOLD_RE.sub(r"<b>\1</b>", html.escape(lm.group(1)))
            url_escaped = html.escape(lm.group(2), quote=True)
            out.append(
                f'<a href="{url_escaped}" style="color:{accent_hex}; text-decoration:none;">{label_html}</a>'
            )
            pos = lm.end()

        tail = segment[pos:]
        if tail:
            escaped_tail = html.escape(tail)
            escaped_tail = _BOLD_RE.sub(r"<b>\1</b>", escaped_tail)
            out.append(_linkify_escaped(escaped_tail, accent_hex))

    return "".join(out)


class _ImageFetchSignals(QObject):
    finished = pyqtSignal(bytes, str)  # image_bytes, error


class _ImageFetchWorker(QRunnable):
    """Fetch a remote release-notes image off the GUI thread."""

    def __init__(self, url: str) -> None:
        super().__init__()
        self._url = url
        self.signals = _ImageFetchSignals()

    def run(self) -> None:
        try:
            with requests.get(
                self._url,
                timeout=(6, 12),
                stream=True,
                allow_redirects=True,
                headers={"User-Agent": "Screen-Translate"},
            ) as resp:
                resp.raise_for_status()
                chunks: list[bytes] = []
                total = 0
                for chunk in resp.iter_content(64 * 1024):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > _MAX_RELEASE_IMAGE_BYTES:
                        raise ValueError("Image exceeds 12 MB limit")
                    chunks.append(chunk)
            self.signals.finished.emit(b"".join(chunks), "")
        except Exception as exc:
            self.signals.finished.emit(b"", str(exc))


class _RemoteReleaseImage(QLabel):
    """Async-loaded, responsive preview image for GitHub release notes."""

    _MAX_HEIGHT = 340

    def __init__(
        self,
        url: str,
        alt: str = "",
        *,
        dark: bool,
        accent_hex: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._url = url
        self._alt = alt
        self._dark = dark
        self._accent_hex = accent_hex
        self._source_pixmap: QPixmap | None = None
        self._active_worker: _ImageFetchWorker | None = None

        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(f"Click to open full image in browser\n{url}")

        border_col = "rgba(255, 255, 255, 24)" if dark else "rgba(0, 0, 0, 22)"
        bg_col = "rgba(255, 255, 255, 8)" if dark else "rgba(0, 0, 0, 6)"
        muted = "#a1a1aa" if dark else "#71717a"
        self.setStyleSheet(
            f"QLabel {{ background-color: {bg_col}; border: 1px solid {border_col}; "
            f"border-radius: 8px; padding: 6px; color: {muted}; }}"
        )
        self.setText(f"Loading image{f' ({alt})' if alt and alt.lower() != 'image' else ''}…")
        self.setMinimumHeight(44)

        worker = _ImageFetchWorker(url)
        worker.setAutoDelete(False)
        self._active_worker = worker
        worker.signals.finished.connect(self._on_loaded)
        pool = QThreadPool.globalInstance()
        if pool is not None:
            pool.start(worker)

    def _on_loaded(self, data: bytes, error: str) -> None:
        self._active_worker = None
        try:
            if error or not data:
                self._show_fallback()
                return
            pm = QPixmap()
            if not pm.loadFromData(data) or pm.isNull():
                self._show_fallback()
                return
            self._source_pixmap = pm
            self.setText("")
            self.setMinimumHeight(0)
            self._apply_scaled_pixmap()
        except RuntimeError:
            return

    def _show_fallback(self) -> None:
        label = self._alt if (self._alt and self._alt.lower() != "image") else "Open release image in browser"
        self.setTextFormat(Qt.TextFormat.RichText)
        self.setOpenExternalLinks(True)
        self.setText(
            f'<a href="{html.escape(self._url, quote=True)}" '
            f'style="color:{self._accent_hex}; text-decoration:none;">{html.escape(label)}</a>'
        )
        self.setMinimumHeight(34)

    def _apply_scaled_pixmap(self) -> None:
        if self._source_pixmap is None or self._source_pixmap.isNull():
            return
        avail_w = max(240, self.width() - 16) if self.width() > 60 else 580
        scaled = self._source_pixmap.scaled(
            avail_w,
            self._MAX_HEIGHT,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.setPixmap(scaled)

    def resizeEvent(self, a0: QResizeEvent | None) -> None:
        super().resizeEvent(a0)
        if self._source_pixmap is not None:
            self._apply_scaled_pixmap()

    def mouseReleaseEvent(self, ev: QMouseEvent | None) -> None:
        if ev is not None and ev.button() == Qt.MouseButton.LeftButton and self._source_pixmap is not None:
            QDesktopServices.openUrl(QUrl(self._url))
            return
        super().mouseReleaseEvent(ev)


class UpdateAvailableDialog(QDialog):
    """Fluent update modal showing the fetched release title, changelog, and upgrade action."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        current_version: str,
        latest_version: str,
        release_title: str = "",
        release_body: str = "",
        release_url: str = "",
        published_at: str = "",
        install_method: str = "",
        upgrade_action: str = "",
        primary_button_text: str = "Upgrade Now",
        show_view_on_github: bool = True,
        is_commit: bool = False,
    ) -> None:
        super().__init__(parent)
        self._release_url = str(release_url or "").strip()
        self._sections = parse_release_changelog(release_body)
        self.section_cards: list[CardWidget] = []
        self.image_widgets: list[_RemoteReleaseImage] = []

        cur_norm = _normalize_version(current_version)
        latest_clean = str(latest_version or "").strip()
        latest_badge = (
            f"commit {latest_clean.removeprefix('commit-')}"
            if latest_clean.startswith("commit-")
            else f"v{_normalize_version(latest_clean)}"
        )

        self.setObjectName("UpdateAvailableDialog")
        self.setWindowTitle("Update Available")
        self.setWindowIcon(load_icon())
        self.resize(720, 560)
        self.setMinimumSize(540, 400)
        StyleSheet.AUXILIARY_WINDOW.apply(self)

        dark = isDarkTheme()
        accent = themeColor()
        accent_hex = accent.name()
        accent_fg = _contrast_on_color(accent).name()
        muted_fg = "#a1a1aa" if dark else "#52525b"
        text_fg = "#f4f4f5" if dark else "#18181b"
        div_color = "rgba(255, 255, 255, 22)" if dark else "rgba(0, 0, 0, 20)"
        latest_card_bg = "rgba(255, 255, 255, 0.05)" if dark else "rgba(255, 255, 255, 0.85)"
        latest_card_border = f"rgba({accent.red()}, {accent.green()}, {accent.blue()}, 120)"

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(10)

        # Header
        header_row = QHBoxLayout()
        header_row.setContentsMargins(0, 0, 0, 0)
        header_row.setSpacing(12)

        header_col = QVBoxLayout()
        header_col.setContentsMargins(0, 0, 0, 0)
        header_col.setSpacing(3)

        clean_title = str(release_title or "").strip()
        if not clean_title or _normalize_version(clean_title) == _normalize_version(latest_clean):
            heading = (
                f"New commit available ({latest_badge})"
                if is_commit
                else f"Screen Translate {latest_badge} is available"
            )
        else:
            heading = clean_title
        title_lbl = SubtitleLabel(heading, self)
        title_lbl.setWordWrap(True)
        header_col.addWidget(title_lbl)

        date_str = _format_published_date(published_at)
        sub_parts = [f"Current: v{cur_norm}" if cur_norm else "", f"Available: {latest_badge}"]
        sub_line = "  →  ".join(p for p in sub_parts if p)
        if date_str:
            sub_line = f"{sub_line}  ·  Published {date_str}"
        sub_lbl = CaptionLabel(sub_line, self)
        sub_lbl.setWordWrap(True)
        sub_lbl.setStyleSheet(f"color: {muted_fg}; background: transparent;")
        header_col.addWidget(sub_lbl)
        header_row.addLayout(header_col, 1)

        badge = QLabel(latest_badge, self)
        badge.setStyleSheet(
            f"background-color: {accent_hex}; color: {accent_fg}; "
            "border-radius: 10px; padding: 4px 11px; font-size: 11px; font-weight: 700;"
        )
        header_row.addWidget(badge, 0, Qt.AlignmentFlag.AlignTop)
        root.addLayout(header_row)

        top_div = QFrame(self)
        top_div.setFrameShape(QFrame.Shape.HLine)
        top_div.setFixedHeight(1)
        top_div.setStyleSheet(f"background-color: {div_color}; border: none;")
        root.addWidget(top_div)

        # Scrollable Release Notes & Upgrade Details
        self.scroll_area = SmoothScrollArea(self)
        self.scroll_area.setObjectName("update_notes_scroll_area")
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll_area.setStyleSheet(
            "SmoothScrollArea#update_notes_scroll_area, SmoothScrollArea#update_notes_scroll_area > QWidget > QWidget "
            "{ background: transparent; border: none; }"
        )

        host = QWidget(self.scroll_area)
        host.setObjectName("update_notes_host")
        host.setStyleSheet("QWidget#update_notes_host { background: transparent; }")
        host_layout = QVBoxLayout(host)
        host_layout.setContentsMargins(2, 6, 8, 6)
        host_layout.setSpacing(10)

        if not self._sections:
            empty_card = CardWidget(host)
            empty_card.setObjectName("PrimaryUpdateCard")
            empty_card.setStyleSheet(
                f"CardWidget#PrimaryUpdateCard {{ background-color: {latest_card_bg}; "
                f"border: 1px solid {latest_card_border}; border-radius: 10px; }}"
            )
            ev = QVBoxLayout(empty_card)
            ev.setContentsMargins(16, 12, 16, 12)
            ev.setSpacing(6)
            ev.addWidget(StrongBodyLabel("Release Notes", empty_card))
            fallback = CaptionLabel(
                "Release notes were not included for this build. Open the release page on GitHub to inspect details.",
                empty_card,
            )
            fallback.setWordWrap(True)
            fallback.setStyleSheet(f"color: {muted_fg}; background: transparent;")
            ev.addWidget(fallback)
            host_layout.addWidget(empty_card)
            self.section_cards.append(empty_card)
        else:
            for idx, (sec_heading, items) in enumerate(self._sections):
                is_first = idx == 0
                card = CardWidget(host)
                if is_first:
                    card.setObjectName("PrimaryUpdateCard")
                    card.setStyleSheet(
                        f"CardWidget#PrimaryUpdateCard {{ background-color: {latest_card_bg}; "
                        f"border: 1px solid {latest_card_border}; border-radius: 10px; }}"
                    )
                cv = QVBoxLayout(card)
                cv.setContentsMargins(16, 12, 16, 12)
                cv.setSpacing(8)

                sec_row = QHBoxLayout()
                sec_row.setContentsMargins(0, 0, 0, 0)
                sec_row.setSpacing(8)
                sec_lbl = StrongBodyLabel(sec_heading, card)
                sec_lbl.setWordWrap(True)
                sec_lbl.setStyleSheet(f"color: {text_fg}; background: transparent;")
                sec_row.addWidget(sec_lbl, 1)

                if is_first:
                    new_pill = QLabel("New", card)
                    new_pill.setStyleSheet(
                        f"background-color: rgba({accent.red()}, {accent.green()}, {accent.blue()}, 28); "
                        f"color: {accent_hex}; border: 1px solid {latest_card_border}; "
                        "border-radius: 9px; padding: 1px 8px; font-size: 11px; font-weight: 600;"
                    )
                    sec_row.addWidget(new_pill, 0, Qt.AlignmentFlag.AlignTop)
                cv.addLayout(sec_row)

                items_col = QVBoxLayout()
                items_col.setContentsMargins(2, 0, 0, 0)
                items_col.setSpacing(6)
                for item in items:
                    text_part, img_entries = extract_release_images(item)
                    if text_part:
                        row = QHBoxLayout()
                        row.setContentsMargins(0, 0, 0, 0)
                        row.setSpacing(8)

                        dot = QLabel("•", card)
                        dot.setFixedWidth(10)
                        dot.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
                        dot.setStyleSheet(f"color: {accent_hex}; background: transparent; font-weight: 700;")
                        row.addWidget(dot)

                        item_lbl = BodyLabel(card)
                        item_lbl.setTextFormat(Qt.TextFormat.RichText)
                        item_lbl.setText(_format_release_rich_text(text_part, dark=dark, accent_hex=accent_hex))
                        item_lbl.setWordWrap(True)
                        item_lbl.setOpenExternalLinks(True)
                        item_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
                        item_lbl.setStyleSheet(f"color: {text_fg}; background: transparent;")
                        row.addWidget(item_lbl, 1)
                        items_col.addLayout(row)

                    for img_url, img_alt in img_entries:
                        img_widget = _RemoteReleaseImage(
                            img_url,
                            img_alt,
                            dark=dark,
                            accent_hex=accent_hex,
                            parent=card,
                        )
                        items_col.addWidget(img_widget)
                        self.image_widgets.append(img_widget)
                cv.addLayout(items_col)

                host_layout.addWidget(card)
                self.section_cards.append(card)

        if install_method or upgrade_action:
            meta_card = CardWidget(host)
            mv = QVBoxLayout(meta_card)
            mv.setContentsMargins(16, 12, 16, 12)
            mv.setSpacing(6)
            mv.addWidget(StrongBodyLabel("Upgrade Plan", meta_card))
            if install_method:
                m_lbl = CaptionLabel(f"Install method: {install_method}", meta_card)
                m_lbl.setWordWrap(True)
                m_lbl.setStyleSheet(f"color: {muted_fg}; background: transparent;")
                mv.addWidget(m_lbl)
            if upgrade_action:
                a_lbl = BodyLabel(upgrade_action, meta_card)
                a_lbl.setWordWrap(True)
                a_lbl.setStyleSheet(f"color: {text_fg}; background: transparent;")
                mv.addWidget(a_lbl)
            host_layout.addWidget(meta_card)

        host_layout.addStretch(1)
        self.scroll_area.setWidget(host)
        root.addWidget(self.scroll_area, 1)

        bottom_div = QFrame(self)
        bottom_div.setFrameShape(QFrame.Shape.HLine)
        bottom_div.setFixedHeight(1)
        bottom_div.setStyleSheet(f"background-color: {div_color}; border: none;")
        root.addWidget(bottom_div)

        # Footer buttons
        footer = QHBoxLayout()
        footer.setContentsMargins(0, 2, 0, 0)
        footer.setSpacing(8)

        if show_view_on_github and self._release_url:
            self.btn_github = PushButton("View on GitHub", self)
            self.btn_github.setIcon(load_qta_icon("mdi6.open-in-new"))
            self.btn_github.clicked.connect(
                lambda: QDesktopServices.openUrl(QUrl(self._release_url))
            )
            footer.addWidget(self.btn_github)
        else:
            self.btn_github = None

        footer.addStretch(1)
        self.btn_later = PushButton("Later", self)
        self.btn_later.clicked.connect(self.reject)
        footer.addWidget(self.btn_later)

        self.btn_upgrade = PrimaryPushButton(primary_button_text, self)
        primary_icon = "mdi6.open-in-new" if "open" in primary_button_text.lower() else "mdi6.download-circle-outline"
        self.btn_upgrade.setIcon(load_colored_qta_icon(primary_icon, accent_fg))
        self.btn_upgrade.clicked.connect(self.accept)
        footer.addWidget(self.btn_upgrade)
        root.addLayout(footer)


def _format_transfer_metrics(downloaded: int, total: int, speed_bps: float) -> str:
    """Format downloaded size, total size, speed, and ETA into a compact Fluent caption."""
    mb = 1024.0 * 1024.0
    if total > 0:
        size_part = f"{downloaded / mb:.1f} / {total / mb:.1f} MB"
    elif downloaded > 0:
        size_part = f"{downloaded / mb:.1f} MB"
    else:
        size_part = "Connecting…"

    parts = [size_part]
    if speed_bps > 0:
        if speed_bps >= mb:
            parts.append(f"{speed_bps / mb:.1f} MB/s")
        elif speed_bps >= 1024.0:
            parts.append(f"{speed_bps / 1024.0:.0f} KB/s")
        else:
            parts.append(f"{speed_bps:.0f} B/s")

    if total > 0 and downloaded < total and speed_bps > 0:
        eta_s = max(1, round((total - downloaded) / speed_bps))
        if eta_s < 60:
            parts.append(f"~{eta_s}s left")
        else:
            mins, secs = divmod(eta_s, 60)
            parts.append(f"~{mins}m {secs}s left")
    return " · ".join(parts)


class DownloadProgressCard(CardWidget):
    """Fluent progress, stage, and transfer metrics shared by downloads."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName(type(self).__name__)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        self._state = "idle"

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(10)

        self._icon_label = QLabel(self)
        self._icon_label.setFixedSize(20, 20)
        self._icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        header.addWidget(self._icon_label)

        self._title_label = StrongBodyLabel("", self)
        self._title_label.setWordWrap(True)
        self._title_label.setMinimumWidth(0)
        header.addWidget(self._title_label, 1)

        self._badge_label = QLabel("Starting", self)
        self._badge_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        header.addWidget(self._badge_label, 0, Qt.AlignmentFlag.AlignRight)
        root.addLayout(header)

        self.determinate_bar = ProgressBar(self)
        self.determinate_bar.setFixedHeight(6)
        self.determinate_bar.setRange(0, 100)
        self.determinate_bar.setValue(0)
        self.determinate_bar.hide()
        root.addWidget(self.determinate_bar)

        self.indeterminate_bar = IndeterminateProgressBar(self, start=False)
        self.indeterminate_bar.setFixedHeight(4)
        root.addWidget(self.indeterminate_bar)

        meta_row = QHBoxLayout()
        meta_row.setContentsMargins(0, 0, 0, 0)
        meta_row.setSpacing(12)

        self._detail_label = CaptionLabel("", self)
        self._detail_label.setWordWrap(True)
        self._detail_label.setMinimumWidth(0)
        meta_row.addWidget(self._detail_label, 1)

        self._metrics_label = CaptionLabel("", self)
        self._metrics_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        meta_row.addWidget(self._metrics_label)
        root.addLayout(meta_row)

        self._apply_theme()
        qconfig.themeChanged.connect(self._apply_theme)

    @pyqtSlot()
    def _apply_theme(self) -> None:
        dark = isDarkTheme()
        accent = themeColor()
        accent_hex = accent.name()
        muted_fg = "#a1a1aa" if dark else "#52525b"
        text_fg = "#f4f4f5" if dark else "#18181b"
        card_bg = "rgba(255, 255, 255, 0.04)" if dark else "rgba(255, 255, 255, 0.88)"

        if self._state == "success":
            border_color = "#3fb950" if dark else "#1a7f37"
            badge_bg = "rgba(63, 185, 80, 0.16)" if dark else "rgba(26, 127, 55, 0.12)"
            badge_fg = "#3fb950" if dark else "#1a7f37"
            icon_name = "mdi6.check-circle-outline"
        elif self._state == "error":
            border_color = "#f85149" if dark else "#cf222e"
            badge_bg = "rgba(248, 81, 73, 0.16)" if dark else "rgba(207, 34, 46, 0.12)"
            badge_fg = "#f85149" if dark else "#cf222e"
            icon_name = "mdi6.alert-circle-outline"
        else:
            border_color = f"rgba({accent.red()}, {accent.green()}, {accent.blue()}, 120)"
            badge_bg = f"rgba({accent.red()}, {accent.green()}, {accent.blue()}, 28)"
            badge_fg = accent_hex
            icon_name = "mdi6.download-circle-outline"

        self.setStyleSheet(
            f"CardWidget#{self.objectName()} {{ background-color: {card_bg}; "
            f"border: 1px solid {border_color}; border-radius: 10px; }}"
        )
        self._title_label.setStyleSheet(f"color: {text_fg}; background: transparent;")
        self._detail_label.setStyleSheet(f"color: {muted_fg}; background: transparent;")
        self._metrics_label.setStyleSheet(f"color: {muted_fg}; background: transparent;")
        self._badge_label.setStyleSheet(
            f"background-color: {badge_bg}; color: {badge_fg}; border: 1px solid {border_color}; "
            "border-radius: 9px; padding: 2px 9px; font-size: 11px; font-weight: 600;"
        )
        self._icon_label.setPixmap(load_colored_qta_icon(icon_name, badge_fg).pixmap(18, 18))

    def _set_bar_mode(self, *, determinate: bool, value: int = 0) -> None:
        if determinate:
            self.indeterminate_bar.stop()
            self.indeterminate_bar.hide()
            self.determinate_bar.setValue(max(0, min(100, int(value))))
            self.determinate_bar.show()
        else:
            self.determinate_bar.hide()
            self.indeterminate_bar.show()
            self.indeterminate_bar.start()

    def begin(self, title: str, detail: str = "") -> None:
        self._state = "active"
        self._detail_label.setText(detail)
        self.show_stage(title, "Starting")
        self._apply_theme()

    def show_stage(self, title: str, badge: str) -> None:
        self._title_label.setText(title)
        self._badge_label.setText(badge)
        self._metrics_label.clear()
        self._set_bar_mode(determinate=False)

    def show_download(self, title: str, completed: int, total: int, speed_bps: float = 0, *, unit: str = "") -> None:
        self._title_label.setText(title)
        if total > 0:
            pct = min(100, max(0, round(completed * 100 / total)))
            self._badge_label.setText(f"{pct}%")
            self._set_bar_mode(determinate=True, value=pct)
        else:
            self._badge_label.setText("Downloading")
            self._set_bar_mode(determinate=False)
        if unit == "%":
            metrics = ""
        elif unit:
            metrics = f"{completed} / {total} {unit}"
        else:
            metrics = _format_transfer_metrics(completed, total, speed_bps)
        self._metrics_label.setText(metrics)

    def end(self, title: str, badge: str, message: str, *, success: bool, cancelled: bool = False) -> None:
        self._state = "success" if success else "idle" if cancelled else "error"
        self.indeterminate_bar.stop()
        self.indeterminate_bar.hide()
        if success:
            self.determinate_bar.setValue(100)
        self.determinate_bar.setVisible(success)
        self._title_label.setText(title)
        self._badge_label.setText(badge)
        self._detail_label.setText(message)
        self._metrics_label.clear()
        self._apply_theme()


class UpgradeProgressCard(DownloadProgressCard):
    """Download progress and collapsible logs for app upgrades."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._version = ""
        self.determinate_bar.setObjectName("UpgradeDeterminateBar")
        self.indeterminate_bar.setObjectName("UpgradeIndeterminateBar")
        self.console = OCRSetupConsole("Upgrade details", self)
        self.console.set_expanded(False)
        self.layout().addWidget(self.console)

    def start(self, version: str, detail: str = "") -> None:
        """Reset state and show active upgrade preparation for *version*."""
        self._version = str(version or "").strip()
        title = f"Upgrading to {self._version}…" if self._version else "Upgrading Screen Translate…"
        self.begin(title, detail.strip() or "Preparing upgrade…")
        self.console.clear()
        self.console.set_expanded(False)

    @pyqtSlot(str, int, int, float)
    def update_download(self, stage: str, downloaded: int, total: int, speed_bps: float) -> None:
        """Update progress bar, stage badge, and transfer metrics from worker telemetry."""
        needs_theme = self._state != "active"
        self._state = "active"
        norm = str(stage or "").strip().lower()
        if norm == "downloading":
            ver_suffix = f" ({self._version})" if self._version else ""
            self.show_download(f"Downloading update{ver_suffix}…", downloaded, total, speed_bps)
        elif norm == "extracting":
            self.show_stage("Extracting release archive…", "Extracting")
        elif norm == "staging":
            self.show_stage("Launching updater and closing app…", "Applying")
        elif norm == "installing":
            title = f"Installing {self._version}…" if self._version else "Installing update…"
            self.show_stage(title, "Installing")
        if needs_theme:
            self._apply_theme()

    @pyqtSlot(str)
    def append_log(self, line: str) -> None:
        """Append a clean log line to the collapsible details console."""
        cleaned = str(line or "").strip()
        if cleaned:
            self.console.append_line(cleaned)

    def finish(self, ok: bool, message: str) -> None:
        """Mark the upgrade card as completed or failed and update visuals."""
        if ok:
            self.end("Update ready", "Complete", message, success=True)
            self.console.append_line(f"✓ {message}")
        else:
            self.end("Upgrade failed", "Failed", message, success=False)
            self.console.append_line(f"ERROR: {message}")
            self.console.set_expanded(True)

    def __del__(self) -> None:
        try:
            qconfig.themeChanged.disconnect(self._apply_theme)
        except (RuntimeError, TypeError):
            pass
