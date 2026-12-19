"""Main window Reader hub page: Library Hub, Notes Hub, Batch Processing, and Reader Settings."""

from __future__ import annotations

import shutil
import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from PyQt6.QtCore import QEvent, QObject, QPoint, QRunnable, QSize, Qt, QThreadPool, QUrl, pyqtSignal, pyqtSlot
from PyQt6.QtGui import (
    QColor,
    QDesktopServices,
    QDragEnterEvent,
    QDragLeaveEvent,
    QDragMoveEvent,
    QDropEvent,
    QEnterEvent,
    QFont,
    QFontMetrics,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPen,
    QPixmap,
    QResizeEvent,
    QTextLayout,
    QTextOption,
)
from PyQt6.QtWidgets import (
    QDialog,
    QFileDialog,
    QFontComboBox,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListView,
    QListWidgetItem,
    QMenu,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    ComboBox,
    CompactDoubleSpinBox,
    CompactSpinBox,
    FlowLayout,
    IndeterminateProgressBar,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    ListWidget,
    MessageBox,
    PrimaryPushButton,
    ProgressBar,
    PushButton,
    SearchLineEdit,
    SegmentedWidget,
    SimpleCardWidget,
    StrongBodyLabel,
    SubtitleLabel,
    TextEdit,
    TitleLabel,
    ToolButton,
    isDarkTheme,
    qconfig,
    themeColor,
)

from screen_translate.core.reader import (
    BOOK_STATUS_LABELS,
    BOOK_STATUSES,
    SUPPORTED_BOOK_EXTENSIONS,
    DocumentReader,
    ReaderBook,
    ReaderCategory,
    ReaderHighlight,
    ReaderNote,
    ReaderStorageSummary,
    ReaderStore,
    TOCEntry,
    delete_unlinked_items,
    export_notes_document,
    export_translated_epub,
    export_translated_pdf,
    format_bytes,
    import_document,
    is_book_missing,
    relink_book_file,
    resolve_reader_root,
    scan_reader_storage,
    translate_toc_titles,
    utc_now_iso,
)
from screen_translate.core.reader.documents import store_import_file
from screen_translate.ui.pages.reader_batch_tab import ReaderBatchTab
from screen_translate.ui.pages.reader_dialogs import (
    BookMetadataDialog,
    ExportBookDialog,
    ImportBooksDialog,
    edit_toc_titles,
)
from screen_translate.ui.pages.reader_languages import language_name, language_pair
from screen_translate.ui.widgets import (
    SettingsCardGroup,
    WidgetSettingCard,
    load_colored_qta_icon,
    load_primary_qta_icon,
    load_qta_icon,
    make_switch_setting_card,
)
from screen_translate.ui.widgets.reader_storage import StorageUsageCard, UnlinkedDataCard
from screen_translate.ui.widgets.settings_navigation import SettingsNavigation
from screen_translate.ui.widgets.smooth_scroll import SmoothScrollArea
from screen_translate.ui.windows.reader_window import ReaderWindow


def _format_duration(seconds: int) -> str:
    mins = max(0, int(seconds) // 60)
    if mins < 60:
        return f"{mins}m" if mins > 0 else ""
    hours, rem = divmod(mins, 60)
    return f"{hours}h {rem}m" if rem else f"{hours}h"


def _elide_multiline(text: str, font: QFont, max_width: int, max_lines: int = 2) -> str:
    """Wrap *text* to *max_lines* lines cleanly and elide overflow with '...'."""
    cleaned = " ".join((text or "").split())
    if not cleaned:
        return ""
    layout = QTextLayout(cleaned, font)
    opt = QTextOption()
    opt.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    layout.setTextOption(opt)
    layout.beginLayout()
    lines: list[tuple[int, int]] = []
    while True:
        line = layout.createLine()
        if not line.isValid():
            break
        line.setLineWidth(max(40, int(max_width)))
        lines.append((line.textStart(), line.textLength()))
        if len(lines) >= max_lines:
            break
    layout.endLayout()
    if not lines:
        return cleaned
    fm = QFontMetrics(font)
    last_start, last_len = lines[-1]
    consumed_end = last_start + last_len
    if consumed_end >= len(cleaned) and len(lines) <= max_lines:
        return "\n".join(cleaned[s : s + length].strip() for s, length in lines)
    prefix_lines = [cleaned[s : s + length].strip() for s, length in lines[:-1]]
    tail_raw = cleaned[last_start:].strip()
    elided_tail = fm.elidedText(tail_raw, Qt.TextElideMode.ElideRight, max(40, int(max_width) - 4))
    return "\n".join([*prefix_lines, elided_tail])


class _FileProgressDialog(QDialog):
    def reject(self) -> None:
        # A copy or move must finish before its temporary directory can be released.
        pass


class _PageTaskSignals(QObject):
    finished = pyqtSignal(object, str)


class _PageTask(QRunnable):
    def __init__(self, work: Callable[[], Any]) -> None:
        super().__init__()
        self.work = work
        self.signals = _PageTaskSignals()
        self.setAutoDelete(False)

    @pyqtSlot()
    def run(self) -> None:
        try:
            res = self.work()
        except Exception as exc:
            self.signals.finished.emit(None, str(exc) or type(exc).__name__)
        else:
            self.signals.finished.emit(res, "")


class _SidebarNavItem(QWidget):
    """Fluent Windows 11 style navigation item with leading icon, accent indicator, and live count pill."""

    clicked = pyqtSignal()
    context_requested = pyqtSignal(QPoint)

    def __init__(
        self,
        icon_name: str,
        label: str,
        parent: QWidget,
        *,
        warning: bool = False,
    ) -> None:
        super().__init__(parent)
        self._icon_name = icon_name
        self._warning = warning
        self._active = False
        self._hovered = False
        self._count = 0

        self.setFixedHeight(34)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        row = QHBoxLayout(self)
        row.setContentsMargins(12, 4, 8, 4)
        row.setSpacing(9)

        self.icon_lbl = QLabel(self)
        self.icon_lbl.setFixedSize(16, 16)
        self.icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        row.addWidget(self.icon_lbl)

        self.text_lbl = BodyLabel(label, self)
        self.text_lbl.setTextFormat(Qt.TextFormat.PlainText)
        self.text_lbl.setToolTip(label)
        row.addWidget(self.text_lbl, 1)

        self.badge_lbl = CaptionLabel("", self)
        self.badge_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.badge_lbl.setMinimumWidth(20)
        self.badge_lbl.hide()
        row.addWidget(self.badge_lbl)

        qconfig.themeChanged.connect(self._refresh_visuals)
        self.destroyed.connect(self._disconnect_theme)
        self._refresh_visuals()

    def _disconnect_theme(self) -> None:
        try:
            qconfig.themeChanged.disconnect(self._refresh_visuals)
        except (RuntimeError, TypeError):
            pass

    def set_active(self, active: bool) -> None:
        if self._active == active:
            return
        self._active = active
        self._refresh_visuals()
        self.update()

    def set_count(self, count: int, *, show_zero: bool = True) -> None:
        self._count = max(0, int(count))
        if self._count == 0 and not show_zero:
            self.badge_lbl.hide()
        else:
            self.badge_lbl.setText(str(self._count))
            self.badge_lbl.show()
        self._refresh_visuals()

    def _refresh_visuals(self) -> None:
        dark = isDarkTheme()
        accent = themeColor().name()
        if self._active:
            icon = load_colored_qta_icon(self._icon_name, accent)
            f = self.text_lbl.font()
            f.setBold(True)
            self.text_lbl.setFont(f)
        else:
            icon = load_qta_icon(self._icon_name)
            f = self.text_lbl.font()
            f.setBold(False)
            self.text_lbl.setFont(f)
        self.icon_lbl.setPixmap(icon.pixmap(QSize(16, 16)))

        if self._warning and self._count > 0:
            self.badge_lbl.setStyleSheet(
                "background-color: rgba(239, 68, 68, 0.22); color: #fca5a5; "
                "border-radius: 8px; padding: 1px 6px; font-weight: 600;"
                if dark
                else "background-color: rgba(220, 38, 38, 0.14); color: #b91c1c; "
                "border-radius: 8px; padding: 1px 6px; font-weight: 600;"
            )
        else:
            pill_bg = "rgba(255, 255, 255, 0.08)" if dark else "rgba(0, 0, 0, 0.06)"
            pill_fg = "rgba(255, 255, 255, 0.72)" if dark else "rgba(0, 0, 0, 0.65)"
            self.badge_lbl.setStyleSheet(
                f"background-color: {pill_bg}; color: {pill_fg}; border-radius: 8px; padding: 1px 6px;"
            )

    def enterEvent(self, event: QEnterEvent | None) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event: QEvent | None) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent | None) -> None:
        if event is None:
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
            event.accept()
            return
        if event.button() == Qt.MouseButton.RightButton:
            self.context_requested.emit(event.globalPosition().toPoint())
            event.accept()
            return
        super().mousePressEvent(event)

    def paintEvent(self, a0: QPaintEvent | None) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        dark = isDarkTheme()
        c = 255 if dark else 0
        if self._active:
            p.setBrush(QColor(c, c, c, 24 if dark else 16))
            p.drawRoundedRect(self.rect(), 6, 6)
            p.setBrush(themeColor())
            bar_h = max(12, self.height() - 16)
            p.drawRoundedRect(3, (self.height() - bar_h) // 2, 3, bar_h, 1.5, 1.5)
        elif self._hovered:
            p.setBrush(QColor(c, c, c, 14 if dark else 10))
            p.drawRoundedRect(self.rect(), 6, 6)
        p.end()
        super().paintEvent(a0)


def _make_sidebar_divider(parent: QWidget) -> QFrame:
    div = QFrame(parent)
    div.setFixedHeight(1)
    div.setStyleSheet("background-color: rgba(128, 128, 128, 0.22); border: none;")
    return div


class _BookCoverLabel(QLabel):
    """Book cover thumbnail with a clear warning overlay whenever the underlying file is missing."""

    def __init__(
        self,
        book: ReaderBook,
        missing: bool,
        width: int,
        height: int,
        parent: QWidget,
    ) -> None:
        super().__init__(parent)
        self.book = book
        self.missing = missing
        self._cov_w = width
        self._cov_h = height
        self.setFixedSize(width, height)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._build_pixmap()

    def _build_pixmap(self) -> None:
        w, h = self._cov_w, self._cov_h
        base = QPixmap(w, h)
        base.fill(QColor("#27272a" if isDarkTheme() else "#e4e4e7"))
        if self.book.cover_path and Path(self.book.cover_path).is_file():
            loaded = QPixmap(self.book.cover_path)
            if not loaded.isNull():
                scaled = loaded.scaled(
                    w, h, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation
                )
                cx = max(0, (scaled.width() - w) // 2)
                cy = max(0, (scaled.height() - h) // 2)
                base = scaled.copy(cx, cy, min(w, scaled.width()), min(h, scaled.height()))

        painter = QPainter(base)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.book.cover_path or not Path(self.book.cover_path).is_file():
            painter.setPen(QColor("#f4f4f4" if isDarkTheme() else "#18181b"))
            painter.drawText(
                base.rect().adjusted(8, 28, -8, -28),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                self.book.display_title[:56],
            )

        # Format badge top-left
        painter.setBrush(QColor(0, 0, 0, 175))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(6, 6, 42, 18, 4, 4)
        painter.setPen(QColor("#ffffff"))
        f = painter.font()
        f.setPointSize(8)
        f.setBold(True)
        painter.setFont(f)
        painter.drawText(6, 6, 42, 18, Qt.AlignmentFlag.AlignCenter, self.book.format.upper())

        if self.missing:
            painter.fillRect(base.rect(), QColor(20, 14, 14, 155))
            painter.setBrush(QColor(220, 38, 38, 225))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(8, h // 2 - 22, w - 16, 44, 6, 6)
            painter.setPen(QColor("#ffffff"))
            painter.drawText(
                10,
                h // 2 - 20,
                w - 20,
                40,
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                "FILE MISSING\nClick Locate",
            )
        painter.end()
        self.setPixmap(base)


class _BookCardWidget(SimpleCardWidget):
    """Informational book entry rendered as either a portrait cover card (Grid) or compact row (List)."""

    def __init__(
        self,
        book: ReaderBook,
        categories_by_id: dict[str, ReaderCategory],
        note_count: int,
        read_seconds: int,
        missing: bool,
        page: ReaderPage,
        parent: QWidget,
        *,
        grid_mode: bool = True,
    ) -> None:
        super().__init__(parent)
        self.book = book
        self.missing = missing
        self.page = page
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(lambda pos: page.show_book_menu(book, self, self.mapToGlobal(pos)))
        pending = [name for name, needed in (("OCR", book.needs_ocr), ("Translation", book.needs_translation)) if needed]

        pair = language_pair(book.source_lang, book.target_langs, page.settings)
        status_txt = BOOK_STATUS_LABELS.get(book.status, book.status.title())
        time_str = _format_duration(read_seconds)
        unit_name = "Pg" if book.format == "pdf" else "Ch"
        cur_disp = min(book.total_units, book.current_unit + 1) if book.total_units > 0 else 0

        fav_icon = (
            load_colored_qta_icon("mdi6.star", "#facc15")
            if book.is_favorite
            else load_qta_icon("mdi6.star-outline")
        )

        if grid_mode:
            self.setFixedWidth(202)
            col = QVBoxLayout(self)
            col.setContentsMargins(10, 10, 10, 10)
            col.setSpacing(6)

            self.cover = _BookCoverLabel(book, missing, 180, 236, self)
            if missing:
                self.cover.setToolTip(
                    f"Original file was moved, renamed, or deleted:\n{book.file_path}\nUse 'Locate File…' to relink without losing progress or notes."
                )
            col.addWidget(self.cover, 0, Qt.AlignmentFlag.AlignHCenter)

            title_row = QHBoxLayout()
            title_row.setSpacing(4)
            self.title_lbl = StrongBodyLabel("", self)
            self.title_lbl.setTextFormat(Qt.TextFormat.PlainText)
            self.title_lbl.setWordWrap(True)
            self.title_lbl.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            title_font = self.title_lbl.font()
            line_h = QFontMetrics(title_font).lineSpacing()
            self.title_lbl.setFixedHeight(line_h * 2 + 6)
            self.title_lbl.setText(_elide_multiline(book.display_title, title_font, 144, max_lines=2))
            full_tip = (
                f"{book.display_title}\nOriginal: {book.title}"
                if book.translated_title.strip() and book.translated_title.strip() != book.title.strip()
                else book.display_title
            )
            self.title_lbl.setToolTip(full_tip)
            title_row.addWidget(self.title_lbl, 1)

            fav_btn = ToolButton(fav_icon, self)
            fav_btn.setFixedSize(26, 26)
            fav_btn.setToolTip("Toggle favorite")
            fav_btn.clicked.connect(lambda: page.toggle_favorite(book.id))
            title_row.addWidget(fav_btn, 0, Qt.AlignmentFlag.AlignTop)
            col.addLayout(title_row)

            cat_name = (
                categories_by_id[book.category_id].name
                if book.category_id and book.category_id in categories_by_id
                else ""
            )
            sub_parts = [p for p in (book.display_author or "Unknown author", cat_name) if p]
            raw_meta = " · ".join(sub_parts)
            self.meta_lbl = CaptionLabel(self)
            self.meta_lbl.setTextFormat(Qt.TextFormat.PlainText)
            meta_elided = QFontMetrics(self.meta_lbl.font()).elidedText(raw_meta, Qt.TextElideMode.ElideRight, 178)
            self.meta_lbl.setText(meta_elided)
            self.meta_lbl.setToolTip(raw_meta)
            col.addWidget(self.meta_lbl)

            lang_parts = [status_txt]
            if time_str:
                lang_parts.append(time_str)
            lang_lbl = CaptionLabel(" · ".join(lang_parts) + "<br>" + pair, self)
            lang_lbl.setTextFormat(Qt.TextFormat.RichText)
            lang_lbl.setWordWrap(True)
            col.addWidget(lang_lbl)
            if pending:
                col.addWidget(StrongBodyLabel("Pending · " + " + ".join(pending), self))

            prog_bar = ProgressBar(self)
            prog_bar.setRange(0, 100)
            prog_bar.setValue(book.progress_percent)
            prog_bar.setFixedHeight(4)
            col.addWidget(prog_bar)

            prog_txt_parts = [f"{unit_name} {cur_disp}/{book.total_units} ({book.progress_percent}%)"]
            if note_count > 0:
                prog_txt_parts.append(f"{note_count} note(s)")
            col.addWidget(CaptionLabel(" · ".join(prog_txt_parts), self))

            foot = QHBoxLayout()
            foot.setSpacing(4)
            if missing:
                loc_btn = PrimaryPushButton("Locate…", self)
                loc_btn.clicked.connect(lambda: page.locate_missing_book(book.id))
                foot.addWidget(loc_btn, 1)
            else:
                read_btn = PrimaryPushButton(load_primary_qta_icon("mdi6.book-open-variant"), "Read", self)
                read_btn.clicked.connect(lambda: page.open_book(book.id))
                foot.addWidget(read_btn, 1)
            notes_btn = ToolButton(load_qta_icon("mdi6.note-text-outline"), self)
            notes_btn.setToolTip("Open book notes")
            notes_btn.clicked.connect(lambda: page.show_notes_for_book(book.id))
            foot.addWidget(notes_btn)
            more_btn = ToolButton(load_qta_icon("mdi6.dots-horizontal"), self)
            more_btn.setToolTip("More book actions")
            more_btn.clicked.connect(lambda: page.show_book_menu(book, more_btn))
            foot.addWidget(more_btn)
            col.addLayout(foot)
            return

        # Horizontal list card mode
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(12)

        self.cover = _BookCoverLabel(book, missing, 96, 134, self)
        if missing:
            self.cover.setToolTip(
                f"Original file was moved, renamed, or deleted:\n{book.file_path}\nUse 'Locate File…' to relink without losing progress or notes."
            )
        layout.addWidget(self.cover)

        info = QVBoxLayout()
        info.setSpacing(4)

        title_row = QHBoxLayout()
        title_row.setSpacing(6)
        self.title_lbl = StrongBodyLabel(book.display_title, self)
        self.title_lbl.setTextFormat(Qt.TextFormat.PlainText)
        self.title_lbl.setWordWrap(True)
        title_row.addWidget(self.title_lbl, 1)

        fav_btn = ToolButton(fav_icon, self)
        fav_btn.setFixedSize(26, 26)
        fav_btn.setToolTip("Toggle favorite")
        fav_btn.clicked.connect(lambda: page.toggle_favorite(book.id))
        title_row.addWidget(fav_btn)
        info.addLayout(title_row)

        if book.translated_title.strip() and book.translated_title.strip() != book.title.strip():
            orig_lbl = CaptionLabel(book.title, self)
            orig_lbl.setTextFormat(Qt.TextFormat.PlainText)
            orig_lbl.setWordWrap(True)
            info.addWidget(orig_lbl)

        cat_name = (
            categories_by_id[book.category_id].name
            if book.category_id and book.category_id in categories_by_id
            else "Uncategorized"
        )
        self.meta_lbl = CaptionLabel(f"{book.display_author or 'Unknown author'} · {cat_name}", self)
        self.meta_lbl.setTextFormat(Qt.TextFormat.PlainText)
        info.addWidget(self.meta_lbl)

        ocr_txt = (
            "OCR PDF"
            if (book.format == "pdf" and book.ocr_pdf_path and Path(book.ocr_pdf_path).is_file())
            else ("Selectable" if book.has_selectable_text else "Scanned (Needs OCR)")
        )
        badges = [status_txt, pair, ocr_txt]
        if pending:
            badges.append("Pending · " + " + ".join(pending))
        if note_count > 0:
            badges.append(f"{note_count} note(s)")
        if time_str:
            badges.append(f"{time_str} read")
        if book.translated_copy_path and Path(book.translated_copy_path).is_file():
            badges.append("Local Copy Ready")
        badge_lbl = CaptionLabel("  ·  ".join(badges), self)
        badge_lbl.setTextFormat(Qt.TextFormat.RichText)
        badge_lbl.setWordWrap(True)
        info.addWidget(badge_lbl)

        if book.tags:
            info.addWidget(CaptionLabel(" ".join(f"#{t}" for t in book.tags[:6]), self))

        if missing:
            warn_lbl = CaptionLabel(f"Missing file: {book.file_path}", self)
            warn_lbl.setWordWrap(True)
            info.addWidget(warn_lbl)

        prog_row = QHBoxLayout()
        prog_bar = ProgressBar(self)
        prog_bar.setRange(0, 100)
        prog_bar.setValue(book.progress_percent)
        prog_bar.setFixedHeight(5)
        prog_row.addWidget(prog_bar, 1)
        prog_row.addWidget(CaptionLabel(f"{unit_name} {cur_disp}/{book.total_units} ({book.progress_percent}%)", self))
        info.addLayout(prog_row)

        actions = QHBoxLayout()
        actions.setSpacing(6)
        if missing:
            locate_btn = PrimaryPushButton("Locate File…", self)
            locate_btn.clicked.connect(lambda: page.locate_missing_book(book.id))
            actions.addWidget(locate_btn)
        else:
            read_btn = PrimaryPushButton(load_primary_qta_icon("mdi6.book-open-variant"), "Read", self)
            read_btn.clicked.connect(lambda: page.open_book(book.id))
            actions.addWidget(read_btn)

        notes_btn = PushButton("Notes", self)
        notes_btn.clicked.connect(lambda: page.show_notes_for_book(book.id))
        actions.addWidget(notes_btn)

        glossary_btn = PushButton("Glossary", self)
        glossary_btn.clicked.connect(lambda: page.open_glossary(book.id))
        actions.addWidget(glossary_btn)

        more_btn = ToolButton(load_qta_icon("mdi6.dots-horizontal"), self)
        more_btn.setToolTip("More book actions")
        more_btn.clicked.connect(lambda: page.show_book_menu(book, more_btn))
        actions.addWidget(more_btn)
        actions.addStretch(1)
        info.addLayout(actions)

        layout.addLayout(info, 1)


class _ReaderDropIndicator(QWidget):
    """Show the accepted files without taking ownership of the drag."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.hide()
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.setSpacing(10)
        self.icon = QLabel(self)
        self.icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.icon)
        self.title = SubtitleLabel("", self)
        self.title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.title)
        self.detail = BodyLabel("", self)
        self.detail.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.detail.setTextFormat(Qt.TextFormat.PlainText)
        self.detail.setWordWrap(True)
        layout.addWidget(self.detail)

    def show_files(self, paths: list[Path]) -> None:
        self.icon.setPixmap(load_colored_qta_icon("mdi6.tray-arrow-down", themeColor().name()).pixmap(54, 54))
        count = len(paths)
        self.title.setText("Drop to import" if count == 1 else f"Drop to import {count} documents")
        if count == 1:
            self.detail.setText(self.detail.fontMetrics().elidedText(
                paths[0].name, Qt.TextElideMode.ElideMiddle, max(120, self.width() - 96)
            ))
        else:
            pdfs = sum(p.suffix.lower() == ".pdf" for p in paths)
            self.detail.setText("  ·  ".join(
                f"{n} {kind}{'s' if n != 1 else ''}" for n, kind in ((pdfs, "PDF"), (count - pdfs, "EPUB")) if n
            ))
        self.raise_()
        self.show()

    def paintEvent(self, event: QPaintEvent | None) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        background = QColor("#202020" if isDarkTheme() else "#fafafa")
        background.setAlpha(236)
        painter.fillRect(self.rect(), background)
        accent = themeColor()
        painter.setPen(QPen(accent, 2, Qt.PenStyle.DashLine, Qt.PenCapStyle.RoundCap))
        accent.setAlpha(14)
        painter.setBrush(accent)
        painter.drawRoundedRect(self.rect().adjusted(14, 14, -14, -14), 14, 14)
        painter.end()


class ReaderPage(QWidget):
    """Three-tab Reader experience inside MainWindow: Hub, Batch Process, and Settings."""

    anki_collection_changed = pyqtSignal()
    _books_dropped = pyqtSignal(list)

    def __init__(self, controller: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.controller = controller
        self.settings = controller.settings
        self.store = ReaderStore(self.settings)

        self._books: list[ReaderBook] = []
        self._categories: list[ReaderCategory] = []
        self._active_filter: tuple[str, str] = ("smart", "all")
        self._list_mode: bool = (
            str(self.settings.get("reader_hub_view_mode", "grid") or "grid").strip().lower() == "list"
        )
        self._open_windows: dict[str, ReaderWindow] = {}
        self._all_notes_cache: list[ReaderNote] = []
        self._active_hub_note_id: str = ""
        self._nav_items: dict[tuple[str, str], _SidebarNavItem] = {}
        self._cat_nav_items: dict[str, _SidebarNavItem] = {}
        self._tasks: set[_PageTask] = set()
        self._storage_scan_seq: int = 0

        self.setAcceptDrops(True)
        # Let the native drag finish before opening modal progress and review dialogs.
        self._books_dropped.connect(self._import_dropped_books, Qt.ConnectionType.QueuedConnection)
        self.drop_indicator = _ReaderDropIndicator(self)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 14, 20, 16)
        root.setSpacing(10)

        # Page header
        hdr = QHBoxLayout()
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title_col.addWidget(TitleLabel("Reader", self))
        sub = BodyLabel(
            "Import PDF & EPUB books, organize notes and glossaries, create OCR-selectable PDFs, or read side-by-side.",
            self,
        )
        sub.setObjectName("PageHeaderSubtitle")
        sub.setWordWrap(True)
        title_col.addWidget(sub)
        hdr.addLayout(title_col, 1)

        self.import_btn = PrimaryPushButton(load_primary_qta_icon("mdi6.book-plus-outline"), "Import PDF / EPUB…", self)
        self.import_btn.clicked.connect(self._prompt_import_files)
        hdr.addWidget(self.import_btn)
        root.addLayout(hdr)

        self.sections = SegmentedWidget(self)
        self.pages = QStackedWidget(self)
        root.addWidget(self.sections)
        root.addWidget(self.pages, 1)

        # Tab 1: Hub
        self.hub_tab = self._build_hub_tab()
        # Tab 2: Batch Processing
        self.batch_tab = ReaderBatchTab(self.controller, self.store, self.pages)
        self.batch_tab.import_requested.connect(self._prompt_import_files)
        self.batch_tab.book_updated.connect(self._on_batch_book_updated)
        self.batch_tab.book_progress_updated.connect(self._on_batch_progress_updated)
        self.batch_tab.book_translated.connect(self._on_batch_book_translated)
        self.batch_tab.status_message.connect(self._set_status)
        # Tab 3: Settings
        self.settings_tab = self._build_settings_tab()

        self._section_map = {"hub": self.hub_tab, "batch": self.batch_tab, "settings": self.settings_tab}
        for route, label in (("hub", "Library Hub"), ("batch", "Batch Process"), ("settings", "Settings")):
            self.pages.addWidget(self._section_map[route])
            self.sections.addItem(route, label, lambda _c=False, r=route: self._show_section(r))
        self._show_section("hub")
        self.refresh_library()

    def _build_hub_tab(self) -> QWidget:
        hub = QWidget(self.pages)
        layout = QHBoxLayout(hub)
        layout.setContentsMargins(0, 6, 0, 0)
        layout.setSpacing(12)

        # Sleek Windows 11 style Hub sidebar
        sidebar = SimpleCardWidget(hub)
        sidebar.setFixedWidth(236)
        s_lay = QVBoxLayout(sidebar)
        s_lay.setContentsMargins(8, 10, 8, 10)
        s_lay.setSpacing(8)

        nav_scroll = SmoothScrollArea(sidebar)
        nav_scroll.setWidgetResizable(True)
        nav_scroll.enableTransparentBackground()
        nav_scroll.setFrameShape(QFrame.Shape.NoFrame)
        nav_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        nav_host = QWidget(nav_scroll)
        nav_host.setStyleSheet("background: transparent;")
        nav_col = QVBoxLayout(nav_host)
        nav_col.setContentsMargins(0, 0, 2, 0)
        nav_col.setSpacing(3)

        def _section_hdr(text: str) -> CaptionLabel:
            lbl = CaptionLabel(text.upper(), nav_host)
            f = lbl.font()
            f.setBold(True)
            f.setPointSize(max(8, f.pointSize() - 1))
            lbl.setFont(f)
            lbl.setStyleSheet("color: rgba(150, 155, 165, 0.9); padding: 4px 10px 2px 10px;")
            return lbl

        def _add_nav(kind: str, key: str, icon_name: str, label: str, *, warning: bool = False) -> _SidebarNavItem:
            item = _SidebarNavItem(icon_name, label, nav_host, warning=warning)
            item.clicked.connect(lambda k=kind, val=key: self._activate_nav(k, val))
            self._nav_items[(kind, key)] = item
            nav_col.addWidget(item)
            return item

        nav_col.addWidget(_section_hdr("Library"))
        _add_nav("smart", "all", "mdi6.bookshelf", "All Books")
        _add_nav("smart", "favorites", "mdi6.star-outline", "Favorites")
        _add_nav("smart", "missing", "mdi6.alert-circle-outline", "Missing Files", warning=True)

        nav_col.addSpacing(4)
        nav_col.addWidget(_make_sidebar_divider(nav_host))
        nav_col.addSpacing(2)
        nav_col.addWidget(_section_hdr("Reading Status"))
        _add_nav("smart", "reading", "mdi6.book-open-variant", "Reading")
        _add_nav("smart", "planning", "mdi6.clock-outline", "Planning")
        _add_nav("smart", "completed", "mdi6.check-circle-outline", "Completed")
        _add_nav("smart", "on_hold", "mdi6.pause-circle-outline", "On Hold")
        _add_nav("smart", "dropped", "mdi6.close-circle-outline", "Dropped")

        nav_col.addSpacing(4)
        nav_col.addWidget(_make_sidebar_divider(nav_host))
        nav_col.addSpacing(2)
        nav_col.addWidget(_section_hdr("Study & Notes"))
        _add_nav("notes", "all_notes", "mdi6.note-multiple-outline", "All Notes & Highlights")

        nav_col.addSpacing(4)
        nav_col.addWidget(_make_sidebar_divider(nav_host))
        nav_col.addSpacing(2)

        cat_hdr = QHBoxLayout()
        cat_hdr.setContentsMargins(0, 0, 2, 0)
        cat_hdr.addWidget(_section_hdr("Categories"))
        cat_hdr.addStretch(1)
        self.add_cat_btn = ToolButton(load_qta_icon("mdi6.plus"), nav_host)
        self.add_cat_btn.setFixedSize(24, 24)
        self.add_cat_btn.setToolTip("New Category")
        self.add_cat_btn.clicked.connect(self._create_category_prompt)
        cat_hdr.addWidget(self.add_cat_btn)
        nav_col.addLayout(cat_hdr)

        self.cat_container_host = QWidget(nav_host)
        self.cat_container_host.setStyleSheet("background: transparent;")
        self.cat_container_layout = QVBoxLayout(self.cat_container_host)
        self.cat_container_layout.setContentsMargins(0, 0, 0, 0)
        self.cat_container_layout.setSpacing(2)
        nav_col.addWidget(self.cat_container_host)
        nav_col.addStretch(1)

        nav_scroll.setWidget(nav_host)
        s_lay.addWidget(nav_scroll, 1)

        s_lay.addWidget(_make_sidebar_divider(sidebar))
        tag_row = QHBoxLayout()
        tag_row.setContentsMargins(4, 2, 4, 0)
        tag_row.setSpacing(6)
        tag_ico = QLabel(sidebar)
        tag_ico.setPixmap(load_qta_icon("mdi6.tag-outline").pixmap(QSize(14, 14)))
        tag_row.addWidget(tag_ico)
        tag_row.addWidget(CaptionLabel("Filter by tag", sidebar), 1)
        s_lay.addLayout(tag_row)

        self.tag_filter = ComboBox(sidebar)
        self.tag_filter.currentIndexChanged.connect(lambda: self._render_books())
        s_lay.addWidget(self.tag_filter)
        layout.addWidget(sidebar)

        # Right content stack: Books vs All Notes Hub
        self.hub_stack = QStackedWidget(hub)

        # Books View
        books_page = QWidget(self.hub_stack)
        b_lay = QVBoxLayout(books_page)
        b_lay.setContentsMargins(0, 0, 0, 0)
        b_lay.setSpacing(8)

        toolbar = QHBoxLayout()
        self.search_edit = SearchLineEdit(books_page)
        self.search_edit.setPlaceholderText("Search title, author, tags, language…")
        self.search_edit.textChanged.connect(lambda: self._render_books())
        toolbar.addWidget(self.search_edit, 1)

        self.sort_combo = ComboBox(books_page)
        for label, key in (("Last Read", "recent"), ("Title", "title"), ("Progress", "progress"), ("Added", "added")):
            self.sort_combo.addItem(label, userData=key)
        self.sort_combo.currentIndexChanged.connect(lambda: self._render_books())
        toolbar.addWidget(self.sort_combo)

        self.layout_toggle = ToolButton(
            load_qta_icon("mdi6.view-grid-outline" if self._list_mode else "mdi6.view-list-outline"),
            books_page,
        )
        self.layout_toggle.setToolTip("Switch between Cover Cards and List View")
        self.layout_toggle.clicked.connect(self._toggle_book_layout)
        toolbar.addWidget(self.layout_toggle)
        b_lay.addLayout(toolbar)

        self.books_scroll = SmoothScrollArea(books_page)
        self.books_scroll.setWidgetResizable(True)
        self.books_scroll.enableTransparentBackground()
        self.books_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.books_host = QWidget(self.books_scroll)
        self.books_host.setStyleSheet("background: transparent;")
        self.books_vbox = QVBoxLayout(self.books_host)
        self.books_vbox.setContentsMargins(0, 2, 4, 8)
        self.books_vbox.setSpacing(10)
        self.books_scroll.setWidget(self.books_host)
        b_lay.addWidget(self.books_scroll, 1)
        self.hub_stack.addWidget(books_page)

        # All Notes Hub View
        notes_view = self._build_notes_hub(self.hub_stack)
        self.hub_stack.addWidget(notes_view)

        layout.addWidget(self.hub_stack, 1)
        return hub

    def _build_notes_hub(self, parent: QWidget) -> QWidget:
        panel = SimpleCardWidget(parent)
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)

        top = QHBoxLayout()
        top.addWidget(SubtitleLabel("All Book Notes & Highlights", panel))
        top.addStretch(1)
        self.notes_book_combo = ComboBox(panel)
        self.notes_book_combo.setMinimumWidth(180)
        self.notes_book_combo.currentIndexChanged.connect(self._render_notes_hub)
        top.addWidget(self.notes_book_combo)

        self.export_notes_btn = PrimaryPushButton(load_primary_qta_icon("mdi6.export-variant"), "Export Notes…", panel)
        self.export_notes_btn.clicked.connect(self._export_hub_notes)
        top.addWidget(self.export_notes_btn)
        lay.addLayout(top)

        self.notes_search = SearchLineEdit(panel)
        self.notes_search.setPlaceholderText("Filter notes or highlight quotes…")
        self.notes_search.textChanged.connect(self._render_notes_hub)
        lay.addWidget(self.notes_search)

        body = QHBoxLayout()
        self.hub_notes_list = ListWidget(panel)
        self.hub_notes_list.setStyleSheet("background: transparent;")
        self.hub_notes_list.setMinimumWidth(260)
        self.hub_notes_list.setWordWrap(True)
        self.hub_notes_list.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.hub_notes_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.hub_notes_list.setResizeMode(QListView.ResizeMode.Adjust)
        self.hub_notes_list.setUniformItemSizes(False)
        self.hub_notes_list.setSpacing(3)
        self.hub_notes_list.itemClicked.connect(self._on_hub_note_selected)
        self.hub_notes_list.viewport().installEventFilter(self)
        body.addWidget(self.hub_notes_list, 1)

        editor_col = QVBoxLayout()
        self.hub_note_title = LineEdit(panel)
        self.hub_note_title.setPlaceholderText("Note title")
        editor_col.addWidget(self.hub_note_title)
        self.hub_note_editor = TextEdit(panel)
        self.hub_note_editor.setAcceptRichText(False)
        editor_col.addWidget(self.hub_note_editor, 1)

        ed_actions = QHBoxLayout()
        self.hub_save_note_btn = PrimaryPushButton("Save Note", panel)
        self.hub_save_note_btn.clicked.connect(self._save_hub_note)
        ed_actions.addWidget(self.hub_save_note_btn)
        self.hub_jump_book_btn = PushButton("Open Book", panel)
        self.hub_jump_book_btn.clicked.connect(self._open_book_from_hub_note)
        ed_actions.addWidget(self.hub_jump_book_btn)
        self.hub_del_note_btn = PushButton("Delete", panel)
        self.hub_del_note_btn.clicked.connect(self._delete_hub_note)
        ed_actions.addWidget(self.hub_del_note_btn)
        ed_actions.addStretch(1)
        editor_col.addLayout(ed_actions)
        body.addLayout(editor_col, 2)
        lay.addLayout(body, 1)
        return panel

    def _wrap_settings_subpage(self, content: QWidget) -> SmoothScrollArea:
        scroll = SmoothScrollArea(self.settings_subpages)
        scroll.setWidgetResizable(True)
        scroll.enableTransparentBackground()
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(content)
        return scroll

    def _build_settings_tab(self) -> QWidget:
        sections = (
            ("storage", "Library & Storage", "mdi6.bookshelf"),
            ("appearance", "Appearance", "mdi6.palette-outline"),
            ("behavior", "Reading & OCR", "mdi6.book-open-page-variant-outline"),
            ("tts", "Text-to-Speech", "mdi6.volume-high"),
        )
        icons = {label: icon for _, label, icon in sections}
        container = SettingsNavigation(self.settings, icons, "reader_settings_sidebar_mode", self.pages)
        self.settings_navigation = container
        root_row = QHBoxLayout(container)
        root_row.setContentsMargins(0, 6, 0, 0)
        root_row.setSpacing(12)
        self.settings_nav = container._nav_list
        self._settings_nav_keys = [key for key, _, _ in sections]
        for _, label, icon_name in sections:
            item = QListWidgetItem(load_qta_icon(icon_name), label)
            item.setData(Qt.ItemDataRole.UserRole, label)
            item.setToolTip(label)
            item.setSizeHint(QSize(0, 38))
            self.settings_nav.addItem(item)
        root_row.addWidget(container._nav_panel)
        container._update_responsive_nav()

        self.settings_subpages = QStackedWidget(container)
        self.settings_subpages.setStyleSheet("background: transparent;")
        root_row.addWidget(self.settings_subpages, 1)

        def _make_page_host() -> tuple[QWidget, QVBoxLayout]:
            h = QWidget(self.settings_subpages)
            h.setStyleSheet("background: transparent;")
            lay = QVBoxLayout(h)
            lay.setContentsMargins(0, 0, 8, 16)
            lay.setSpacing(14)
            return h, lay

        # Page 0: Library & Storage
        host_storage, lay_storage = _make_page_host()
        grp_storage = SettingsCardGroup("Library & Storage", host_storage)
        dir_widget = QWidget(grp_storage)
        dir_row = QHBoxLayout(dir_widget)
        dir_row.setContentsMargins(0, 0, 0, 0)
        dir_row.setSpacing(6)
        self.lib_dir_edit = LineEdit(dir_widget)
        self.lib_dir_edit.setReadOnly(True)
        self.lib_dir_edit.setMinimumWidth(240)
        self.lib_dir_edit.setText(str(resolve_reader_root(self.settings)))
        dir_row.addWidget(self.lib_dir_edit, 1)
        browse_dir_btn = PushButton("Change…", dir_widget)
        browse_dir_btn.clicked.connect(self._choose_library_dir)
        dir_row.addWidget(browse_dir_btn)
        move_dir_btn = PushButton("Move Files…", dir_widget)
        move_dir_btn.setToolTip("Move managed library files, covers, and outputs to a new folder")
        move_dir_btn.clicked.connect(self._move_library_files)
        dir_row.addWidget(move_dir_btn)
        open_dir_btn = ToolButton(load_qta_icon("mdi6.folder-open-outline"), dir_widget)
        open_dir_btn.setToolTip("Open managed folder")
        open_dir_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(self.lib_dir_edit.text())))
        dir_row.addWidget(open_dir_btn)
        grp_storage.addSettingCard(
            WidgetSettingCard(
                load_qta_icon("mdi6.bookshelf"),
                "Managed Reader folder",
                "Stores copied/moved books, cached covers, and OCR/translated exports.",
                dir_widget,
                grp_storage,
            )
        )

        self.import_mode_combo = ComboBox(grp_storage)
        for label, key in (
            ("Ask every time", "ask"),
            ("Link original file only", "link"),
            ("Copy into managed library", "copy"),
            ("Move into managed library", "move"),
        ):
            self.import_mode_combo.addItem(label, userData=key)
        self.import_mode_combo.setCurrentIndex(
            max(0, self.import_mode_combo.findData(str(self.settings.get("reader_default_import_mode", "ask"))))
        )
        self.import_mode_combo.currentIndexChanged.connect(
            lambda: self.settings.set("reader_default_import_mode", str(self.import_mode_combo.currentData() or "ask"))
        )
        grp_storage.addSettingCard(
            WidgetSettingCard(
                load_qta_icon("mdi6.file-import-outline"),
                "Default import behavior",
                "Choose whether imported files are linked by path, copied, or moved.",
                self.import_mode_combo,
                grp_storage,
            )
        )
        lay_storage.addWidget(grp_storage)

        self.storage_usage_card = StorageUsageCard(host_storage)
        self.storage_usage_card.refresh_requested.connect(self.refresh_storage_overview)
        lay_storage.addWidget(self.storage_usage_card)

        self.unlinked_data_card = UnlinkedDataCard(host_storage)
        self.unlinked_data_card.delete_paths_requested.connect(self._delete_unlinked_storage_paths)
        self.unlinked_data_card.open_path_requested.connect(self._open_storage_path)
        self.unlinked_data_card.locate_book_requested.connect(self._locate_missing_book_from_storage)
        self.unlinked_data_card.remove_book_requested.connect(self._remove_missing_book_from_storage)
        lay_storage.addWidget(self.unlinked_data_card)

        lay_storage.addStretch(1)
        self.settings_subpages.addWidget(self._wrap_settings_subpage(host_storage))

        # Page 1: Reading Appearance
        host_appearance, lay_appearance = _make_page_host()
        grp_appearance = SettingsCardGroup("Reading Appearance", host_appearance)
        self.font_combo = QFontComboBox(grp_appearance)
        if saved_font := str(self.settings.get("reader_font_family", "") or "").strip():
            self.font_combo.setCurrentText(saved_font)
        self.font_combo.currentFontChanged.connect(lambda f: self.settings.set("reader_font_family", f.family()))
        grp_appearance.addSettingCard(
            WidgetSettingCard(
                load_qta_icon("mdi6.format-font"),
                "Font family",
                "Primary reading font used for original and translated text panes.",
                self.font_combo,
                grp_appearance,
            )
        )

        self.font_size_spin = CompactSpinBox(grp_appearance)
        self.font_size_spin.setRange(10, 28)
        self.font_size_spin.setMinimumWidth(88)
        self.font_size_spin.setValue(int(self.settings.get("reader_font_size", 15)))
        self.font_size_spin.valueChanged.connect(lambda v: self.settings.set("reader_font_size", int(v)))
        grp_appearance.addSettingCard(
            WidgetSettingCard(
                load_qta_icon("mdi6.format-size"),
                "Font size (pt)",
                "Default text size in the Reader window.",
                self.font_size_spin,
                grp_appearance,
            )
        )

        self.line_height_spin = CompactDoubleSpinBox(grp_appearance)
        self.line_height_spin.setRange(1.1, 2.5)
        self.line_height_spin.setSingleStep(0.05)
        self.line_height_spin.setMinimumWidth(88)
        self.line_height_spin.setValue(float(self.settings.get("reader_line_height", 1.65)))
        self.line_height_spin.valueChanged.connect(lambda v: self.settings.set("reader_line_height", float(v)))
        grp_appearance.addSettingCard(
            WidgetSettingCard(
                load_qta_icon("mdi6.format-line-spacing"),
                "Line spacing",
                "Vertical line height multiplier for comfortable long-form reading.",
                self.line_height_spin,
                grp_appearance,
            )
        )

        self.max_width_spin = CompactSpinBox(grp_appearance)
        self.max_width_spin.setRange(520, 1400)
        self.max_width_spin.setSingleStep(20)
        self.max_width_spin.setMinimumWidth(96)
        self.max_width_spin.setValue(int(self.settings.get("reader_max_width", 780)))
        self.max_width_spin.valueChanged.connect(lambda v: self.settings.set("reader_max_width", int(v)))
        grp_appearance.addSettingCard(
            WidgetSettingCard(
                load_qta_icon("mdi6.arrow-expand-horizontal"),
                "Max column width (px)",
                "Centers reading text up to this maximum width in the Reader window.",
                self.max_width_spin,
                grp_appearance,
            )
        )

        self.paper_theme_combo = ComboBox(grp_appearance)
        for label, key in (("Follow App Theme", "auto"), ("Light", "light"), ("Sepia", "sepia"), ("Dark", "dark")):
            self.paper_theme_combo.addItem(label, userData=key)
        self.paper_theme_combo.setCurrentIndex(
            max(0, self.paper_theme_combo.findData(str(self.settings.get("reader_paper_theme", "auto"))))
        )
        self.paper_theme_combo.currentIndexChanged.connect(
            lambda: self.settings.set("reader_paper_theme", str(self.paper_theme_combo.currentData() or "auto"))
        )
        grp_appearance.addSettingCard(
            WidgetSettingCard(
                load_qta_icon("mdi6.palette-outline"),
                "Reader paper theme",
                "Background and ink palette inside reading panes.",
                self.paper_theme_combo,
                grp_appearance,
            )
        )
        mica_supported = sys.platform == "win32" and sys.getwindowsversion().build >= 22000
        mica_desc = (
            "Use translucent Windows 11 Mica backdrop on the Reader window."
            if mica_supported
            else "Available on Windows 11 only."
        )
        self.mica_chk = make_switch_setting_card(
            icon=load_qta_icon("mdi6.blur"),
            title="Window backdrop (Mica)",
            content=mica_desc,
            checked=bool(self.settings.get("reader_mica_effect", False)) and mica_supported,
            on_changed=self._on_mica_toggled,
            parent=grp_appearance,
        )
        self.mica_chk.switchButton.setEnabled(mica_supported)
        grp_appearance.addSettingCard(self.mica_chk)

        self.status_bar_chk = make_switch_setting_card(
            icon=load_qta_icon("mdi6.dock-bottom"),
            title="Show bottom status bar",
            content="Display chapter or page, reading progress, translation status, and estimated time left.",
            checked=bool(self.settings.get("reader_status_bar_visible", True)),
            on_changed=self._on_status_bar_toggled,
            parent=grp_appearance,
        )
        grp_appearance.addSettingCard(self.status_bar_chk)

        self.collapsible_row2_chk = make_switch_setting_card(
            icon=load_qta_icon("mdi6.dock-top"),
            title="Auto-collapse secondary toolbar",
            content="Collapse the second toolbar row (font, zoom, theme, study tools) and expand it on hover.",
            checked=bool(self.settings.get("reader_collapsible_toolbar_row2", False)),
            on_changed=self._on_collapsible_row2_toggled,
            parent=grp_appearance,
        )
        grp_appearance.addSettingCard(self.collapsible_row2_chk)
        lay_appearance.addWidget(grp_appearance)
        lay_appearance.addStretch(1)
        self.settings_subpages.addWidget(self._wrap_settings_subpage(host_appearance))

        # Page 2: Reading, Reflow & OCR Behavior
        host_behavior, lay_behavior = _make_page_host()
        grp_behavior = SettingsCardGroup("Reading, Reflow & OCR Defaults", host_behavior)
        self.def_view_combo = ComboBox(grp_behavior)
        for label, key in (("Original", "original"), ("Translated", "translated"), ("Side by Side", "side_by_side")):
            self.def_view_combo.addItem(label, userData=key)
        self.def_view_combo.setCurrentIndex(
            max(0, self.def_view_combo.findData(str(self.settings.get("reader_default_view_mode", "original"))))
        )
        self.def_view_combo.currentIndexChanged.connect(
            lambda: self.settings.set("reader_default_view_mode", str(self.def_view_combo.currentData() or "original"))
        )
        grp_behavior.addSettingCard(
            WidgetSettingCard(
                load_qta_icon("mdi6.book-open-page-variant-outline"),
                "Default view mode",
                "Opening view mode when launching a book in the Reader window.",
                self.def_view_combo,
                grp_behavior,
            )
        )

        self.def_reflow_combo = ComboBox(grp_behavior)
        for label, key in (("Auto Reflow", "auto"), ("Preserve Line Breaks", "preserve"), ("Merge per Block", "block")):
            self.def_reflow_combo.addItem(label, userData=key)
        self.def_reflow_combo.setCurrentIndex(
            max(0, self.def_reflow_combo.findData(str(self.settings.get("reader_reflow_mode", "auto"))))
        )
        self.def_reflow_combo.currentIndexChanged.connect(
            lambda: self.settings.set("reader_reflow_mode", str(self.def_reflow_combo.currentData() or "auto"))
        )
        grp_behavior.addSettingCard(
            WidgetSettingCard(
                load_qta_icon("mdi6.wrap"),
                "Newline reflow preset",
                "Controls paragraph line-wrap merging, Latin de-hyphenation, and CJK line joining.",
                self.def_reflow_combo,
                grp_behavior,
            )
        )

        self.def_dpi_combo = ComboBox(grp_behavior)
        for dpi in (150, 200, 300):
            self.def_dpi_combo.addItem(f"{dpi} DPI", userData=dpi)
        self.def_dpi_combo.setCurrentIndex(
            max(0, self.def_dpi_combo.findData(int(self.settings.get("reader_ocr_dpi", 200))))
        )
        self.def_dpi_combo.currentIndexChanged.connect(
            lambda: self.settings.set("reader_ocr_dpi", int(self.def_dpi_combo.currentData() or 200))
        )
        grp_behavior.addSettingCard(
            WidgetSettingCard(
                load_qta_icon("mdi6.image-filter-center-focus"),
                "Default OCR render DPI",
                "Resolution used when rendering scanned PDF pages for OCR text layer generation.",
                self.def_dpi_combo,
                grp_behavior,
            )
        )

        self.sync_scroll_chk = make_switch_setting_card(
            icon=load_qta_icon("mdi6.sync"),
            title="Synced side-by-side scrolling",
            content="Keep original and translated panes aligned while reading side by side.",
            checked=bool(self.settings.get("reader_sync_scroll", True)),
            on_changed=lambda c: self.settings.set("reader_sync_scroll", c),
            parent=grp_behavior,
        )
        grp_behavior.addSettingCard(self.sync_scroll_chk)
        self.sentence_hover_chk = make_switch_setting_card(
            icon=load_qta_icon("mdi6.text-search"),
            title="Highlight matching sentences",
            content="Hover in either text pane to see the corresponding sentence or paragraph.",
            checked=bool(self.settings.get("reader_sentence_hover", True)),
            on_changed=lambda c: self.settings.set("reader_sentence_hover", c),
            parent=grp_behavior,
        )
        grp_behavior.addSettingCard(self.sentence_hover_chk)

        self.dict_enabled_chk = make_switch_setting_card(
            icon=load_qta_icon("mdi6.book-search-outline"),
            title="Dictionary lookup enabled",
            content="Enable hover/hold and Ctrl+Click word dictionary lookups in the Reader window.",
            checked=bool(self.settings.get("reader_dict_enabled", True)),
            on_changed=lambda c: self.settings.set("reader_dict_enabled", c),
            parent=grp_behavior,
        )
        grp_behavior.addSettingCard(self.dict_enabled_chk)

        self.auto_prompt_chk = make_switch_setting_card(
            icon=load_qta_icon("mdi6.translate"),
            title="Prompt on untranslated pages",
            content="Show quick Translate Page / Translate Book actions when viewing uncached pages.",
            checked=bool(self.settings.get("reader_auto_prompt_translate", True)),
            on_changed=lambda c: self.settings.set("reader_auto_prompt_translate", c),
            parent=grp_behavior,
        )
        grp_behavior.addSettingCard(self.auto_prompt_chk)

        self.strip_hf_chk = make_switch_setting_card(
            icon=load_qta_icon("mdi6.page-layout-header-footer"),
            title="Strip repeating PDF headers and footers",
            content="Ignore running headers, footers, and standalone page numbers before translating.",
            checked=bool(self.settings.get("reader_strip_headers_footers", True)),
            on_changed=lambda c: self.settings.set("reader_strip_headers_footers", c),
            parent=grp_behavior,
        )
        grp_behavior.addSettingCard(self.strip_hf_chk)

        self.cross_page_chk = make_switch_setting_card(
            icon=load_qta_icon("mdi6.arrow-split-horizontal"),
            title="Merge sentences across page breaks",
            content="Continue mid-sentence blocks across PDF page boundaries for smoother translation.",
            checked=bool(self.settings.get("reader_cross_page_merge", False)),
            on_changed=lambda c: self.settings.set("reader_cross_page_merge", c),
            parent=grp_behavior,
        )
        grp_behavior.addSettingCard(self.cross_page_chk)

        self.skip_ocr_chk = make_switch_setting_card(
            icon=load_qta_icon("mdi6.text-box-check-outline"),
            title="Skip selectable PDF pages during OCR",
            content="Preserve digital pages that already have selectable text untouched during batch OCR.",
            checked=bool(self.settings.get("reader_ocr_skip_selectable", True)),
            on_changed=lambda c: self.settings.set("reader_ocr_skip_selectable", c),
            parent=grp_behavior,
        )
        grp_behavior.addSettingCard(self.skip_ocr_chk)
        speech = PushButton("Open TTS settings", grp_behavior)
        speech.clicked.connect(lambda _c=False: self.open_settings_section("tts"))
        grp_behavior.addSettingCard(
            WidgetSettingCard(
                load_qta_icon("mdi6.volume-high"),
                "Read aloud (Text-to-Speech)",
                "Configure System/Qt speech, Kokoro-ONNX, or Piper-TTS in the dedicated TTS settings page.",
                speech,
                grp_behavior,
            )
        )
        lay_behavior.addWidget(grp_behavior)
        lay_behavior.addStretch(1)
        self.settings_subpages.addWidget(self._wrap_settings_subpage(host_behavior))

        # Page 3: Dedicated Text-to-Speech (TTS) page (lazily built on first open)
        self._tts_page_placeholder = QWidget(self.settings_subpages)
        self._tts_page_placeholder.setStyleSheet("background: transparent;")
        self.tts_settings_page: Any = None
        self.settings_subpages.addWidget(self._tts_page_placeholder)

        self.settings_nav.currentRowChanged.connect(self._on_settings_nav_changed)
        self.settings_nav.setCurrentRow(0)
        return container

    def _ensure_tts_settings_page(self) -> None:
        if self.tts_settings_page is not None:
            return
        from screen_translate.ui.pages.settings.tts import TTSSettingsPage

        host = QWidget(self.settings_subpages)
        host.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(host)
        lay.setContentsMargins(0, 0, 8, 16)
        lay.setSpacing(12)
        tts_ctrl = getattr(self.controller, "tts", None)
        if tts_ctrl is None:
            from screen_translate.ui.tts_controller import TTSController

            tts_ctrl = TTSController(self.settings, self)
        self.tts_settings_page = TTSSettingsPage(self.settings, tts_ctrl, host)
        lay.addWidget(self.tts_settings_page)
        wrapped = self._wrap_settings_subpage(host)
        idx = self.settings_subpages.indexOf(self._tts_page_placeholder)
        if idx >= 0:
            self.settings_subpages.removeWidget(self._tts_page_placeholder)
            self._tts_page_placeholder.deleteLater()
            self.settings_subpages.insertWidget(idx, wrapped)

    def _on_settings_nav_changed(self, row: int) -> None:
        if row < 0 or row >= len(self._settings_nav_keys):
            return
        key = self._settings_nav_keys[row]
        if key == "tts":
            self._ensure_tts_settings_page()
        elif key == "storage" and self.pages.currentWidget() is getattr(self, "_section_map", {}).get("settings"):
            self.refresh_storage_overview()
        self.settings_subpages.setCurrentIndex(row)

    def open_settings_section(self, key: str) -> None:
        """Jump to the Settings tab and select a specific sidebar section (e.g. 'tts')."""
        self._show_section("settings")
        if key in self._settings_nav_keys:
            self.settings_nav.setCurrentRow(self._settings_nav_keys.index(key))

    def _speech_settings(self) -> None:
        self.open_settings_section("tts")

    def _show_section(self, route: str) -> None:
        self.sections.setCurrentItem(route)
        self.pages.setCurrentWidget(self._section_map[route])
        if route == "batch":
            self.batch_tab.refresh_sources()
        elif route == "settings":
            row = self.settings_nav.currentRow()
            if 0 <= row < len(self._settings_nav_keys) and self._settings_nav_keys[row] == "storage":
                self.refresh_storage_overview()

    def _on_mica_toggled(self, enabled: bool) -> None:
        self.settings.set("reader_mica_effect", bool(enabled))
        for win in list(self._open_windows.values()):
            win.setMicaEffectEnabled(bool(enabled))
            win.setBackgroundColor(win._normalBackgroundColor())

    def _on_status_bar_toggled(self, enabled: bool) -> None:
        self.settings.set("reader_status_bar_visible", bool(enabled))
        for win in list(self._open_windows.values()):
            win.set_status_bar_visible(bool(enabled))

    def _sync_status_bar_setting(self, visible: bool) -> None:
        self.status_bar_chk.blockSignals(True)
        try:
            self.status_bar_chk.setChecked(bool(visible))
        finally:
            self.status_bar_chk.blockSignals(False)

    def _on_collapsible_row2_toggled(self, enabled: bool) -> None:
        self.settings.set("reader_collapsible_toolbar_row2", bool(enabled))
        for win in list(self._open_windows.values()):
            win.set_collapsible_toolbar_row2(bool(enabled))

    def _sync_collapsible_row2_setting(self, enabled: bool) -> None:
        self.collapsible_row2_chk.blockSignals(True)
        try:
            self.collapsible_row2_chk.setChecked(bool(enabled))
        finally:
            self.collapsible_row2_chk.blockSignals(False)

    def _set_status(self, text: str, *, level: str = "info") -> None:
        cleaned = str(text or "").strip()
        if not cleaned:
            return
        if level == "success":
            fn = InfoBar.success
        elif level == "warning":
            fn = InfoBar.warning
        else:
            fn = InfoBar.info
        fn(
            title="Reader",
            content=cleaned,
            orient=Qt.Orientation.Horizontal,
            isClosable=True,
            position=InfoBarPosition.TOP_RIGHT,
            duration=4500,
            parent=self,
        )

    # ------------------------------------------------------------------
    # Import & Drag/Drop
    # ------------------------------------------------------------------

    @staticmethod
    def _dropped_books(event: QDropEvent) -> list[Path]:
        # Never signal a move to the source application after importing.
        if not event.possibleActions() & Qt.DropAction.CopyAction:
            return []
        mime = event.mimeData()
        if mime is None or not mime.hasUrls():
            return []
        paths = dict.fromkeys(Path(url.toLocalFile()) for url in mime.urls() if url.isLocalFile())
        return [path for path in paths if path.suffix.casefold() in SUPPORTED_BOOK_EXTENSIONS and path.is_file()]

    def resizeEvent(self, event: QResizeEvent | None) -> None:
        super().resizeEvent(event)
        self.drop_indicator.setGeometry(self.rect())

    @staticmethod
    def _accept_book_drop(event: QDropEvent) -> None:
        event.setDropAction(Qt.DropAction.CopyAction)
        event.accept()

    def dragEnterEvent(self, event: QDragEnterEvent | None) -> None:
        if event is not None and (paths := self._dropped_books(event)):
            self.drop_indicator.setGeometry(self.rect())
            self.drop_indicator.show_files(paths)
            self._accept_book_drop(event)
            return
        self.drop_indicator.hide()
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event: QDragMoveEvent | None) -> None:
        if event is not None and not self.drop_indicator.isHidden():
            self._accept_book_drop(event)
            return
        super().dragMoveEvent(event)

    def dragLeaveEvent(self, event: QDragLeaveEvent | None) -> None:
        self.drop_indicator.hide()
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent | None) -> None:
        self.drop_indicator.hide()
        if event is not None and (paths := self._dropped_books(event)):
            self._accept_book_drop(event)
            self._books_dropped.emit(paths)
            return
        super().dropEvent(event)

    @pyqtSlot(list)
    def _import_dropped_books(self, paths: list[Path]) -> None:
        self.import_paths(paths)

    def _prompt_import_files(self) -> None:
        filenames, _ = QFileDialog.getOpenFileNames(
            self,
            "Import PDF or EPUB",
            "",
            "Books (*.pdf *.epub);;PDF files (*.pdf);;EPUB files (*.epub)",
        )
        if filenames:
            self.import_paths([Path(f) for f in filenames])

    def import_paths(self, paths: list[Path], *, storage_mode: str | None = None) -> list[ReaderBook]:
        valid = [p for p in paths if p.is_file() and p.suffix.casefold() in SUPPORTED_BOOK_EXTENSIONS]
        if not valid:
            return []

        active_cat = self._active_filter[1] if self._active_filter[0] == "category" else None
        imported: list[ReaderBook] = []
        errors: list[str] = []
        with TemporaryDirectory(prefix="reader-review-") as tmp:
            previews: list[ReaderBook] = []

            def inspect() -> None:
                for path in dict.fromkeys(valid):
                    try:
                        book = import_document(path, category_id=active_cat, preview_dir=Path(tmp))
                        previews.append(replace(book, needs_ocr=book.format == "pdf" and not book.has_selectable_text))
                    except Exception as exc:
                        errors.append(f"{path.name}: {exc}")

            self._run_file_task("Reading document details…", inspect)
            if not previews:
                self._set_status(errors[0] if errors else "No readable documents.", level="warning")
                return []
            if storage_mode is None:
                pref = str(self.settings.get("reader_default_import_mode", "ask"))
                dlg = ImportBooksDialog(previews, self._categories, pref, self.window(), settings=self.settings)
                try:
                    if not dlg.exec():
                        return []
                    storage_mode = dlg.selected_mode()
                    previews = dlg.books
                    if dlg.remember_choice.isChecked():
                        self.settings.set("reader_default_import_mode", storage_mode)
                finally:
                    dlg.deleteLater()

            def commit() -> None:
                for book in previews:
                    try:
                        stored = store_import_file(book, storage_mode, self.settings)
                        imported.append(self.store.upsert_book(stored))
                    except Exception as exc:
                        errors.append(f"{Path(book.file_path).name}: {exc}")

            self._run_file_task("Adding documents to the library…", commit)

        self.refresh_library()
        self.batch_tab.refresh_sources()
        if errors:
            self._set_status(f"Imported {len(imported)}. Skipped {len(errors)}. {errors[0]}", level="warning")
        elif imported:
            self._set_status(f"Imported {len(imported)} document(s).", level="success")
        return imported

    def _run_file_task(self, label: str, work: Callable[[], None]) -> bool:
        """Keep the GUI responsive while a file operation owns its temporary files."""
        progress = _FileProgressDialog(self.window())
        progress.setWindowTitle("Reader")
        progress.setWindowFlag(Qt.WindowType.WindowCloseButtonHint, False)
        layout = QVBoxLayout(progress)
        layout.addWidget(BodyLabel(label, progress))
        bar = IndeterminateProgressBar(progress)
        layout.addWidget(bar)
        bar.start()
        task = _PageTask(work)
        errors: list[str] = []

        def finished(_result: object, error: str) -> None:
            if error:
                errors.append(error)
            progress.accept()

        task.signals.finished.connect(finished)
        pool = QThreadPool.globalInstance()
        if pool is None:
            task.run()
        else:
            pool.start(task)
            progress.exec()
        progress.deleteLater()
        if errors:
            self._set_status(errors[0], level="warning")
        return not errors

    # ------------------------------------------------------------------
    # Library Refresh & Filtering
    # ------------------------------------------------------------------

    def refresh_language_display(self) -> None:
        self._render_books()
        options = self.batch_tab.mode_stack
        for combo in (options.ocr_lang_combo, options.tr_src_combo, options.tr_dst_combo):
            combo.refresh_labels()
        self.batch_tab.refresh_sources()
        for window in self._open_windows.values():
            window.prompt_target_combo.refresh_labels()

    def refresh_library(self) -> None:
        self._books = self.store.list_books()
        self._categories = self.store.list_categories()

        all_notes = self.store.list_notes()
        all_highlights = self.store.list_highlights()
        counts_by_smart: dict[tuple[str, str], int] = {
            ("smart", "all"): len(self._books),
            ("smart", "favorites"): sum(1 for b in self._books if b.is_favorite),
            ("smart", "missing"): sum(1 for b in self._books if is_book_missing(b)),
            ("notes", "all_notes"): len(all_notes) + len(all_highlights),
        }
        for st in BOOK_STATUSES:
            counts_by_smart[("smart", st)] = sum(1 for b in self._books if b.status == st)

        for key_tuple, nav_item in self._nav_items.items():
            show_zero = key_tuple not in {("smart", "favorites"), ("smart", "missing")}
            nav_item.set_count(counts_by_smart.get(key_tuple, 0), show_zero=show_zero)

        self._cat_nav_items.clear()
        while self.cat_container_layout.count():
            child = self.cat_container_layout.takeAt(0)
            if child is not None and (w := child.widget()) is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        if not self._categories:
            empty_cat = CaptionLabel("No categories yet", self.cat_container_host)
            empty_cat.setStyleSheet("color: rgba(150, 155, 165, 0.7); padding: 4px 12px;")
            self.cat_container_layout.addWidget(empty_cat)
        else:
            for cat in self._categories:
                count = sum(1 for b in self._books if b.category_id == cat.id)
                c_item = _SidebarNavItem("mdi6.folder-outline", cat.name, self.cat_container_host)
                c_item.set_count(count, show_zero=True)
                c_item.clicked.connect(lambda cid=cat.id: self._activate_nav("category", cid))
                c_item.context_requested.connect(
                    lambda gpos, cid=cat.id: self._category_context_menu(cid, gpos)
                )
                self._cat_nav_items[cat.id] = c_item
                self.cat_container_layout.addWidget(c_item)

        self._sync_sidebar_active_state()

        cur_tag = str(self.tag_filter.currentData() or "")
        self.tag_filter.blockSignals(True)
        self.tag_filter.clear()
        self.tag_filter.addItem("All Tags", userData="")
        for tag in self.store.list_all_tags():
            self.tag_filter.addItem(f"#{tag}", userData=tag)
        self.tag_filter.setCurrentIndex(max(0, self.tag_filter.findData(cur_tag)))
        self.tag_filter.blockSignals(False)

        if self._active_filter[0] == "notes":
            self._render_notes_hub()
        else:
            self._render_books()

    def _sync_sidebar_active_state(self) -> None:
        for k_tuple, item in self._nav_items.items():
            item.set_active(k_tuple == self._active_filter)
        for cid, c_item in self._cat_nav_items.items():
            c_item.set_active(self._active_filter == ("category", cid))

    def _activate_nav(self, kind: str, key: str, *, preselect_book_id: str = "") -> None:
        self._active_filter = (kind, key)
        self._sync_sidebar_active_state()
        if kind == "notes":
            self.hub_stack.setCurrentIndex(1)
            self._render_notes_hub(preselect_book_id=preselect_book_id)
        else:
            self.hub_stack.setCurrentIndex(0)
            self._render_books()

    def _toggle_book_layout(self) -> None:
        self._list_mode = not self._list_mode
        self.settings.set("reader_hub_view_mode", "list" if self._list_mode else "grid")
        self.layout_toggle.setIcon(
            load_qta_icon("mdi6.view-grid-outline" if self._list_mode else "mdi6.view-list-outline")
        )
        self._render_books()

    def _filtered_books(self) -> list[ReaderBook]:
        kind, key = self._active_filter
        tag = str(self.tag_filter.currentData() or "")
        query = self.search_edit.text().strip().casefold()

        out: list[ReaderBook] = []
        for book in self._books:
            if kind == "smart":
                if key in BOOK_STATUSES and book.status != key:
                    continue
                if key == "favorites" and not book.is_favorite:
                    continue
                if key == "missing" and not is_book_missing(book):
                    continue
            elif kind == "category" and book.category_id != key:
                continue

            if tag and tag not in book.tags:
                continue
            if query:
                hay = " ".join(
                    (
                        book.title,
                        book.translated_title,
                        book.author,
                        book.translated_author,
                        book.format,
                        book.source_lang,
                        *book.target_langs,
                        language_name(book.source_lang),
                        *(language_name(code) for code in book.target_langs),
                        *book.tags,
                    )
                ).casefold()
                if query not in hay:
                    continue
            out.append(book)

        sort_by = str(self.sort_combo.currentData() or "recent")
        if sort_by == "title":
            out.sort(key=lambda b: b.display_title.casefold())
        elif sort_by == "progress":
            out.sort(key=lambda b: b.progress_percent, reverse=True)
        elif sort_by == "added":
            out.sort(key=lambda b: b.created_at, reverse=True)
        return out

    def _render_books(self) -> None:
        while self.books_vbox.count():
            child = self.books_vbox.takeAt(0)
            if child is not None and (w := child.widget()) is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        filtered = self._filtered_books()
        if not filtered:
            empty_card = QWidget(self.books_host)
            empty_card.setStyleSheet("background: transparent;")
            em_lay = QVBoxLayout(empty_card)
            em_lay.setContentsMargins(24, 48, 24, 48)
            em_lay.setSpacing(10)
            em_lay.addStretch(1)
            empty_lbl = BodyLabel(
                "No documents match the current filter.\nClick 'Import PDF / EPUB…' or drag & drop files here.",
                empty_card,
            )
            empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty_lbl.setWordWrap(True)
            em_lay.addWidget(empty_lbl)
            em_btn = PrimaryPushButton(
                load_primary_qta_icon("mdi6.book-plus-outline"),
                "Import PDF / EPUB…",
                empty_card,
            )
            em_btn.clicked.connect(self._prompt_import_files)
            em_lay.addWidget(em_btn, 0, Qt.AlignmentFlag.AlignHCenter)
            em_lay.addStretch(1)
            self.books_vbox.addWidget(empty_card, 1)
            return

        cats_by_id = {c.id: c for c in self._categories}
        note_counts: dict[str, int] = {}
        for note in self.store.list_notes():
            note_counts[note.book_id] = note_counts.get(note.book_id, 0) + 1

        if self._list_mode:
            for book in filtered:
                secs, _sessions = self.store.get_book_reading_stats(book.id)
                card = _BookCardWidget(
                    book,
                    cats_by_id,
                    note_counts.get(book.id, 0),
                    secs,
                    is_book_missing(book),
                    self,
                    self.books_host,
                    grid_mode=False,
                )
                self.books_vbox.addWidget(card)
            self.books_vbox.addStretch(1)
            return

        flow_host = QWidget(self.books_host)
        flow_host.setStyleSheet("background: transparent;")
        flow = FlowLayout(flow_host, needAni=False, isTight=False)
        flow.setContentsMargins(0, 0, 0, 0)
        flow.setHorizontalSpacing(12)
        flow.setVerticalSpacing(12)
        for book in filtered:
            secs, _sessions = self.store.get_book_reading_stats(book.id)
            card = _BookCardWidget(
                book,
                cats_by_id,
                note_counts.get(book.id, 0),
                secs,
                is_book_missing(book),
                self,
                flow_host,
                grid_mode=True,
            )
            flow.addWidget(card)
        self.books_vbox.addWidget(flow_host)
        self.books_vbox.addStretch(1)

    # ------------------------------------------------------------------
    # Categories & Book Actions
    # ------------------------------------------------------------------

    def _create_category_prompt(self) -> None:
        name, ok = QInputDialog.getText(self.window(), "New Category", "Category name:")
        if ok and name.strip():
            self.store.create_category(name.strip())
            self.refresh_library()

    def _category_context_menu(self, cat_id: str, global_pos: QPoint) -> None:
        menu = QMenu(self)
        ren = menu.addAction("Rename Category…")
        dele = menu.addAction("Delete Category")
        chosen = menu.exec(global_pos)
        if chosen is ren:
            cat = next((c for c in self._categories if c.id == cat_id), None)
            new_name, ok = QInputDialog.getText(self.window(), "Rename Category", "Name:", text=cat.name if cat else "")
            if ok and new_name.strip():
                self.store.rename_category(cat_id, new_name.strip())
                self.refresh_library()
        elif chosen is dele:
            self.store.delete_category(cat_id)
            if self._active_filter == ("category", cat_id):
                self._active_filter = ("smart", "all")
            self.refresh_library()

    def toggle_favorite(self, book_id: str) -> None:
        if book := self.store.get_book(book_id):
            self.store.upsert_book(replace(book, is_favorite=not book.is_favorite))
            self.refresh_library()

    def locate_missing_book(self, book_id: str) -> None:
        book = self.store.get_book(book_id)
        if book is None:
            return
        ext = book.format
        filename, _ = QFileDialog.getOpenFileName(
            self,
            f"Locate {book.title}",
            "",
            f"{ext.upper()} files (*.{ext})",
        )
        if not filename:
            return
        relink_book_file(self.store, book_id, Path(filename))
        self.refresh_library()
        self._set_status(f'Relinked "{book.title}".', level="success")

    def show_book_menu(self, book: ReaderBook, anchor: QWidget, pos: QPoint | None = None) -> None:
        book = self.store.get_book(book.id) or book
        menu = QMenu(self)
        read_act = menu.addAction("Read")
        edit_act = menu.addAction("Edit Details & Tags…")
        toc_act = menu.addAction(load_qta_icon("mdi6.playlist-edit"), "Edit table of contents…")
        tr_meta_act = menu.addAction(load_qta_icon("mdi6.translate"), "Translate Title, Author & TOC")
        gloss_act = menu.addAction("Per-Book Glossary…")
        notes_act = menu.addAction("Open Notes")

        status_menu = menu.addMenu("Mark Status")
        status_actions: dict[Any, str] = {}
        if status_menu is not None:
            for st in BOOK_STATUSES:
                act = status_menu.addAction(BOOK_STATUS_LABELS[st])
                if act is not None:
                    act.setCheckable(True)
                    act.setChecked(book.status == st)
                    status_actions[act] = st

        cat_menu = menu.addMenu("Assign Category")
        cat_actions: dict[Any, str | None] = {}
        if cat_menu is not None:
            none_act = cat_menu.addAction("Uncategorized")
            if none_act is not None:
                cat_actions[none_act] = None
            for cat in self._categories:
                act = cat_menu.addAction(cat.name)
                if act is not None:
                    cat_actions[act] = cat.id

        menu.addSeparator()
        reprocess_act = menu.addAction("Reprocess document…")
        outputs = self._processed_files(book)
        folders = list(dict.fromkeys(path.parent for path in outputs))
        folder_act = menu.addAction("Open processed file folder")
        if folder_act is not None:
            folder_act.setEnabled(bool(folders))
        export_act = menu.addAction("Export copy…")
        locate_act = menu.addAction("Locate File…")
        menu.addSeparator()
        del_act = menu.addAction("Remove from Library")

        chosen = menu.exec(pos if pos is not None else anchor.mapToGlobal(anchor.rect().bottomLeft()))
        menu.deleteLater()
        if chosen is None:
            return
        book = self.store.get_book(book.id) or book
        if chosen is read_act:
            self.open_book(book.id)
        elif chosen is edit_act:
            dlg = BookMetadataDialog(book, self._categories, self.window(), controller=self.controller)
            if dlg.exec():
                self.store.upsert_book(dlg.updated_book(self.store.get_book(book.id)))
                self.refresh_library()
                self.batch_tab.refresh_sources()
                if win := self._open_windows.get(book.id):
                    win.reload_from_store()
            dlg.deleteLater()
        elif chosen is toc_act:
            if win := self._open_windows.get(book.id):
                win._edit_toc(win.toc_list.currentRow())
            else:
                self._edit_book_contents(book)
        elif chosen is tr_meta_act:
            self._translate_book_metadata(book)
        elif chosen is gloss_act:
            self.open_glossary(book.id)
        elif chosen is notes_act:
            self.show_notes_for_book(book.id)
        elif chosen in status_actions:
            self.store.upsert_book(replace(book, status=status_actions[chosen]))
            self.refresh_library()
        elif chosen in cat_actions:
            self.store.upsert_book(replace(book, category_id=cat_actions[chosen]))
            self.refresh_library()
        elif chosen is reprocess_act:
            if self.batch_tab.reprocess(book):
                self._show_section("batch")
        elif chosen is folder_act and folders:
            folder = folders[0]
            if len(folders) > 1:
                selected, ok = QInputDialog.getItem(self, "Processed files", "Folder", [str(f) for f in folders], 0, False)
                if not ok:
                    return
                folder = Path(selected)
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))):
                self._set_status("Could not open the output folder.", level="warning")
        elif chosen is export_act:
            self._export_book(book, outputs)
        elif chosen is locate_act:
            self.locate_missing_book(book.id)
        elif chosen is del_act:
            if MessageBox(
                f'Remove "{book.title}"?',
                "Removes the book, cached translations, and book notes from Screen Translate. Linked original files stay on disk.",
                self.window(),
            ).exec():
                if win := self._open_windows.pop(book.id, None):
                    win.close()
                self.store.delete_book(book.id)
                self.refresh_library()

    def _processed_files(self, book: ReaderBook) -> list[Path]:
        paths = [Path(p) for p in (book.translated_copy_path, book.ocr_output_path, book.ocr_pdf_path) if p]
        directory = resolve_reader_root(self.settings) / "outputs" / book.id
        if directory.is_dir():
            paths.extend(sorted(p for p in directory.iterdir() if p.suffix.lower() in {".pdf", ".epub"}))
        return list(dict.fromkeys(p for p in paths if p.is_file()))

    def _export_book(self, book: ReaderBook, outputs: list[Path]) -> None:
        langs = self.store.list_book_target_langs(book.id)
        dlg = ExportBookDialog(book, outputs, langs, self.window(), settings=self.settings)
        try:
            if not dlg.exec():
                return
            src, lang, fmt, bilingual = dlg.selection()
        finally:
            dlg.deleteLater()
        suggested = src.name if src else f"{Path(book.file_path).stem}_{lang}{'_bilingual' if bilingual else ''}.{fmt}"
        filename, _ = QFileDialog.getSaveFileName(self, "Export copy", suggested, f"{fmt.upper()} (*.{fmt})")
        if not filename:
            return
        dest = Path(filename)
        if dest.resolve() in {p.resolve() for p in [Path(book.file_path), *outputs]}:
            self._set_status("Choose a separate file to keep the original and processed copies intact.", level="warning")
            return

        def export() -> None:
            # Write beside the destination so a failed export leaves existing files untouched.
            with TemporaryDirectory(dir=dest.parent) as tmp:
                staged = Path(tmp) / f"export.{fmt}"
                if src:
                    shutil.copyfile(src, staged)
                else:
                    writer = export_translated_pdf if fmt == "pdf" else export_translated_epub
                    writer(book, self.store, staged, target_lang=lang, bilingual=bilingual)
                staged.replace(dest)

        if self._run_file_task("Exporting document…", export):
            self._set_status(f"Exported {dest.name}", level="success")

    def _edit_book_contents(self, book: ReaderBook) -> None:
        entries: list[TOCEntry] = []

        def read() -> None:
            with DocumentReader(book) as doc:
                entries.extend(doc.toc())

        if self._run_file_task("Reading table of contents…", read):
            langs = book.target_langs or self.store.list_book_target_langs(book.id)
            target = langs[0] if langs else str(self.settings.get("targetLang", "en") or "en")
            edit_toc_titles(book, entries, self.store, self.controller, target, self.window())

    def _translate_book_metadata(self, book: ReaderBook) -> None:
        engine_name = self.controller.preferred_translation_backend_name()
        backend = self.controller._backends.get(engine_name)
        if backend is None:
            self._set_status("No translation engine configured in Settings.", level="warning")
            return
        self.controller.ensure_backend_ready(backend.name)
        src_lang = book.source_lang or "auto"
        dst_lang = str(self.settings.get("targetLang", "en") or "en")
        self._set_status(f'Translating metadata for "{book.title}"…', level="info")

        def work() -> tuple[str, str, int]:
            tr_title = str(backend.translate(book.title, src_lang, dst_lang) or "").strip() if book.title.strip() else ""
            tr_author = (
                str(backend.translate(book.author, src_lang, dst_lang) or "").strip() if book.author.strip() else ""
            )
            toc_count = 0
            try:
                if not is_book_missing(book):
                    with DocumentReader(book) as doc:
                        titles = [e.title for e in doc.toc()]
                    glossary = self.store.list_glossary(book.id)
                    toc_map = translate_toc_titles(
                        titles,
                        translate_fn=lambda txt, s, d: str(backend.translate(txt, s, d) or ""),
                        source_lang=src_lang,
                        target_lang=dst_lang,
                        glossary=glossary,
                    )
                    if toc_map:
                        self.store.save_translated_toc(book.id, dst_lang, toc_map)
                        toc_count = len(toc_map)
            except Exception:
                pass
            return tr_title, tr_author, toc_count

        task = _PageTask(work)

        def done(res: object, err: str) -> None:
            self._tasks.discard(task)
            if err or not isinstance(res, tuple) or len(res) != 3:
                self._set_status(f"Metadata translation failed: {err or 'Unknown error'}", level="warning")
                return
            tr_title, tr_author, toc_count = res
            latest = self.store.get_book(book.id) or book
            self.store.upsert_book(
                replace(
                    latest,
                    translated_title=str(tr_title or latest.translated_title),
                    translated_author=str(tr_author or latest.translated_author),
                )
            )
            self.refresh_library()
            self.batch_tab.refresh_sources()
            if win := self._open_windows.get(book.id):
                win.reload_from_store()
            extra = f" (+{toc_count} TOC entries)" if toc_count > 0 else ""
            self._set_status(f'Translated metadata for "{tr_title or book.title}"{extra}.', level="success")

        task.signals.finished.connect(done)
        self._tasks.add(task)
        pool = QThreadPool.globalInstance()
        if pool is not None:
            pool.start(task)
        else:
            task.run()

    def open_glossary(self, book_id: str) -> None:
        if window := self.open_book(book_id):
            window.glossary_btn.setChecked(True)

    def open_book(self, book_id: str, *, unit_index: int | None = None) -> ReaderWindow | None:
        book = self.store.get_book(book_id)
        if book is None:
            return None
        if is_book_missing(book):
            self.locate_missing_book(book_id)
            return None

        if book.status == "planning":
            self.store.upsert_book(replace(book, status="reading", last_opened_at=utc_now_iso()))
            self.refresh_library()

        win = self._open_windows.get(book_id)
        if win is not None:
            try:
                alive = win._doc is not None and win.isVisible()
            except RuntimeError:
                alive = False
            if not alive:
                self._open_windows.pop(book_id, None)
                win = None
        if win is None:
            win = ReaderWindow(book_id, self.controller, self.store)
            win.progress_saved.connect(lambda _bid: self.refresh_library())
            win.book_data_changed.connect(lambda _bid: self.refresh_library())
            win.sentence_hover_changed.connect(self.sentence_hover_chk.setChecked)
            win.status_bar_changed.connect(self._sync_status_bar_setting)
            win.collapsible_row2_changed.connect(self._sync_collapsible_row2_setting)
            win.anki_collection_changed.connect(
                lambda bid=book_id: self._on_reader_anki_collection_changed(bid)
            )
            win.queue_whole_book_requested.connect(self._on_queue_whole_book)
            win.window_closed.connect(lambda bid: self._open_windows.pop(bid, None))
            win.destroyed.connect(lambda _obj=None, bid=book_id: self._open_windows.pop(bid, None))
            self._open_windows[book_id] = win
        if unit_index is not None:
            win._go_unit(unit_index)
        win.show()
        win.raise_()
        win.activateWindow()
        return win

    def _on_queue_whole_book(self, book_id: str, target_lang: str) -> None:
        self.batch_tab.queue_translation_for_book(book_id, target_lang=target_lang)
        self._show_section("batch")
        self._set_status("Queued whole-book translation in Batch Process.", level="info")

    def _on_reader_anki_collection_changed(self, source_book_id: str) -> None:
        for bid, win in list(self._open_windows.items()):
            if bid != source_book_id:
                win.refresh_anki_panel()
        self.anki_collection_changed.emit()

    def refresh_open_anki_panels(self) -> None:
        for win in list(self._open_windows.values()):
            win.refresh_anki_panel()

    def _on_batch_book_updated(self, book_id: str) -> None:
        self.refresh_library()
        if win := self._open_windows.get(book_id):
            win.reload_from_store()

    def _on_batch_progress_updated(self, book_id: str, target_lang: str) -> None:
        if win := self._open_windows.get(book_id):
            win.on_external_translation_updated(target_lang=target_lang, completed=False)

    def _on_batch_book_translated(self, book_id: str, target_lang: str, status: str) -> None:
        self.refresh_library()
        if win := self._open_windows.get(book_id):
            win.on_external_translation_updated(target_lang=target_lang, completed=(status == "completed"))

    # ------------------------------------------------------------------
    # All Notes Hub
    # ------------------------------------------------------------------

    def show_notes_for_book(self, book_id: str) -> None:
        self._activate_nav("notes", "all_notes", preselect_book_id=book_id)

    def _build_wrapped_note_row(self, title_txt: str, meta_txt: str, avail_width: int) -> QWidget:
        row = QWidget(self.hub_notes_list)
        row.setStyleSheet("background: transparent;")
        col = QVBoxLayout(row)
        col.setContentsMargins(10, 6, 10, 6)
        col.setSpacing(2)
        t_lbl = StrongBodyLabel(title_txt, row)
        t_lbl.setTextFormat(Qt.TextFormat.PlainText)
        t_lbl.setWordWrap(True)
        col.addWidget(t_lbl)
        m_lbl = CaptionLabel(meta_txt, row)
        m_lbl.setTextFormat(Qt.TextFormat.PlainText)
        m_lbl.setWordWrap(True)
        col.addWidget(m_lbl)
        row.setFixedWidth(max(180, avail_width))
        row.adjustSize()
        return row

    def _update_notes_list_item_sizes(self) -> None:
        vp = self.hub_notes_list.viewport()
        avail_w = max(180, (vp.width() - 8) if vp is not None else 240)
        for i in range(self.hub_notes_list.count()):
            it = self.hub_notes_list.item(i)
            if it is None:
                continue
            w = self.hub_notes_list.itemWidget(it)
            if w is not None:
                w.setFixedWidth(avail_w)
                if lay := w.layout():
                    lay.activate()
                it.setSizeHint(QSize(avail_w, max(44, w.sizeHint().height())))

    def eventFilter(self, watched: object, event: QEvent | None) -> bool:
        if (
            event is not None
            and event.type() == QEvent.Type.Resize
            and watched is self.hub_notes_list.viewport()
        ):
            self._update_notes_list_item_sizes()
        return super().eventFilter(watched, event)  # type: ignore[arg-type]

    def _render_notes_hub(self, *_args: object, preselect_book_id: str = "") -> None:
        books_by_id = {b.id: b for b in self.store.list_books()}
        target_bid = preselect_book_id or str(self.notes_book_combo.currentData() or "")

        self.notes_book_combo.blockSignals(True)
        self.notes_book_combo.clear()
        self.notes_book_combo.addItem("All Books", userData="")
        for b in books_by_id.values():
            self.notes_book_combo.addItem(b.display_title, userData=b.id)
        self.notes_book_combo.setCurrentIndex(max(0, self.notes_book_combo.findData(target_bid)))
        self.notes_book_combo.blockSignals(False)

        chosen_bid = str(self.notes_book_combo.currentData() or "")
        notes = self.store.list_notes(chosen_bid or None)
        query = self.notes_search.text().strip().casefold()
        if query:
            notes = [
                n
                for n in notes
                if query in f"{n.title} {n.content_md} {n.quote_text}".casefold()
            ]
        self._all_notes_cache = notes

        vp = self.hub_notes_list.viewport()
        avail_w = max(180, (vp.width() - 8) if vp is not None else 240)
        self.hub_notes_list.clear()
        for n in notes:
            book_entry = books_by_id.get(n.book_id)
            b_title = book_entry.display_title if book_entry else n.book_id
            loc = f"Pg/Ch {n.unit_index + 1}" if n.unit_index >= 0 else "Book"
            it = QListWidgetItem("")
            it.setData(Qt.ItemDataRole.UserRole, n.id)
            row_w = self._build_wrapped_note_row(n.title or loc, f"{b_title} · {loc}", avail_w)
            it.setSizeHint(QSize(avail_w, max(44, row_w.sizeHint().height())))
            self.hub_notes_list.addItem(it)
            self.hub_notes_list.setItemWidget(it, row_w)
        if notes:
            self.hub_notes_list.setCurrentRow(0)
            self._load_hub_note(notes[0].id)
        else:
            self._active_hub_note_id = ""
            self.hub_note_title.clear()
            self.hub_note_editor.clear()

    def _on_hub_note_selected(self, item: QListWidgetItem) -> None:
        nid = str(item.data(Qt.ItemDataRole.UserRole) or "")
        self._load_hub_note(nid)

    def _load_hub_note(self, note_id: str) -> None:
        self._active_hub_note_id = note_id
        note = next((n for n in self._all_notes_cache if n.id == note_id), None)
        if note is None:
            return
        self.hub_note_title.setText(note.title)
        self.hub_note_editor.setPlainText(note.content_md)

    def _save_hub_note(self) -> None:
        if not self._active_hub_note_id:
            return
        note = self.store.get_note(self._active_hub_note_id)
        if note is None:
            return
        self.store.save_note(
            replace(
                note,
                title=self.hub_note_title.text().strip(),
                content_md=self.hub_note_editor.toPlainText(),
                updated_at=utc_now_iso(),
            )
        )
        self._render_notes_hub()
        self._set_status("Saved note.", level="success")

    def _open_book_from_hub_note(self) -> None:
        if not self._active_hub_note_id:
            return
        note = self.store.get_note(self._active_hub_note_id)
        if note is not None:
            self.open_book(note.book_id, unit_index=max(0, note.unit_index))

    def _delete_hub_note(self) -> None:
        if not self._active_hub_note_id:
            return
        self.store.delete_note(self._active_hub_note_id)
        self._active_hub_note_id = ""
        self._render_notes_hub()

    def _export_hub_notes(self) -> None:
        books_by_id = {b.id: b for b in self.store.list_books()}
        chosen_bid = str(self.notes_book_combo.currentData() or "")
        notes = self.store.list_notes(chosen_bid or None)
        highlights: list[ReaderHighlight] = self.store.list_highlights(chosen_bid or None)
        if not notes and not highlights:
            self._set_status("No notes or highlights to export.", level="warning")
            return
        default_name = "book_notes.md" if chosen_bid else "library_notes.md"
        filename, _ = QFileDialog.getSaveFileName(
            self,
            "Export Notes & Highlights",
            default_name,
            "Markdown (*.md);;Plain text (*.txt);;JSON (*.json)",
        )
        if not filename:
            return
        path = Path(filename)
        fmt = path.suffix.lstrip(".").lower() or "md"
        export_notes_document(path, books=books_by_id, notes=notes, highlights=highlights, fmt=fmt)
        self._set_status(f"Exported notes to {path.name}.", level="success")

    # ------------------------------------------------------------------
    # Settings folder change & file migration
    # ------------------------------------------------------------------

    def _choose_library_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "Choose Reader Managed Library Directory", self.lib_dir_edit.text())
        if chosen:
            self.settings.set("reader_library_dir", chosen)
            self.lib_dir_edit.setText(str(resolve_reader_root(self.settings)))
            self.refresh_storage_overview()

    def _move_library_files(self) -> None:
        old_root = resolve_reader_root(self.settings)
        chosen = QFileDialog.getExistingDirectory(self, "Choose New Folder & Move Managed Files", str(old_root))
        if not chosen:
            return
        new_root = Path(chosen).resolve()
        if new_root == old_root.resolve():
            return
        new_root.mkdir(parents=True, exist_ok=True)
        for sub in ("library", "covers", "outputs", "speech"):
            src_sub = old_root / sub
            dst_sub = new_root / sub
            if src_sub.is_dir():
                shutil.copytree(src_sub, dst_sub, dirs_exist_ok=True)
                shutil.rmtree(src_sub, ignore_errors=True)

        old_prefix = str(old_root.resolve())
        for book in self.store.list_books():
            updates: dict[str, Any] = {}
            for attr in ("file_path", "cover_path", "ocr_pdf_path", "ocr_output_path", "translated_copy_path"):
                val = str(getattr(book, attr) or "")
                if val and val.startswith(old_prefix):
                    rel = Path(val).resolve().relative_to(old_root.resolve())
                    updates[attr] = str(new_root / rel)
            if updates:
                self.store.upsert_book(replace(book, **updates))

        self.settings.set("reader_library_dir", str(new_root))
        self.lib_dir_edit.setText(str(new_root))
        self.refresh_library()
        self.refresh_storage_overview()
        self._set_status(f"Moved managed Reader files to {new_root}.", level="success")

    def refresh_storage_overview(self) -> None:
        """Scan Reader storage off the GUI thread and update the chart and unlinked data card."""
        if not hasattr(self, "storage_usage_card"):
            return
        self._storage_scan_seq += 1
        seq = self._storage_scan_seq
        self.storage_usage_card.set_loading(True)
        self.unlinked_data_card.set_loading(True)
        root = resolve_reader_root(self.settings)

        task = _PageTask(lambda: scan_reader_storage(self.store, self.settings, root=root))

        def done(res: object, err: str) -> None:
            self._tasks.discard(task)
            if seq != self._storage_scan_seq:
                return
            try:
                if err or not isinstance(res, ReaderStorageSummary):
                    self.storage_usage_card.set_loading(False)
                    self.storage_usage_card.total_lbl.setText("Storage scan failed")
                    self.unlinked_data_card.summary_lbl.setText("Could not inspect Reader storage")
                    return
                self.storage_usage_card.set_summary(res)
                self.unlinked_data_card.set_summary(res)
            except RuntimeError:
                return

        task.signals.finished.connect(done)
        self._tasks.add(task)
        pool = QThreadPool.globalInstance()
        if pool is not None:
            pool.start(task)
        else:
            task.run()

    def _delete_unlinked_storage_paths(self, paths: list[Path]) -> None:
        clean_paths = [Path(p) for p in paths if p]
        if not clean_paths:
            return
        count = len(clean_paths)
        noun = "item" if count == 1 else "items"
        if not MessageBox(
            f"Delete {count} unlinked {noun}?",
            "Permanently deletes the selected unlinked files from the managed Reader folder. "
            "Books currently in your library will not be affected.",
            self.window(),
        ).exec():
            return
        root = resolve_reader_root(self.settings)
        task = _PageTask(lambda: delete_unlinked_items(root, clean_paths))

        def done(res: object, err: str) -> None:
            self._tasks.discard(task)
            try:
                if err or not isinstance(res, tuple) or len(res) != 3:
                    self._set_status(f"Could not delete unlinked files: {err or 'Unknown error'}", level="warning")
                    self.refresh_storage_overview()
                    return
                deleted, freed, errors = res
                if deleted > 0:
                    item_word = "item" if deleted == 1 else "items"
                    self._set_status(
                        f"Removed {deleted} unlinked {item_word} ({format_bytes(int(freed))} freed).",
                        level="success",
                    )
                if errors:
                    self._set_status(f"Some items could not be removed: {errors[0]}", level="warning")
                self.refresh_storage_overview()
            except RuntimeError:
                return

        task.signals.finished.connect(done)
        self._tasks.add(task)
        pool = QThreadPool.globalInstance()
        if pool is not None:
            pool.start(task)
        else:
            task.run()

    def _open_storage_path(self, path: object) -> None:
        target = Path(str(path))
        if target.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    def _locate_missing_book_from_storage(self, book_id: str) -> None:
        self.locate_missing_book(book_id)
        self.refresh_storage_overview()

    def _remove_missing_book_from_storage(self, book_id: str) -> None:
        book = self.store.get_book(book_id)
        if book is None:
            self.refresh_storage_overview()
            return
        if MessageBox(
            f'Remove "{book.title}"?',
            "Removes the missing book entry, cached translations, and notes from your library.",
            self.window(),
        ).exec():
            if win := self._open_windows.pop(book.id, None):
                win.close()
            self.store.delete_book(book.id)
            self.refresh_library()
            self.refresh_storage_overview()

    def shutdown(self) -> None:
        self._storage_scan_seq += 1
        self.batch_tab.shutdown()
        for win in list(self._open_windows.values()):
            win.close()
        self._open_windows.clear()
