"""Fluent UI widgets for Reader storage breakdown chart and collapsible missing/unlinked data."""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QEvent, QPoint, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QMouseEvent, QPainter, QPainterPath, QPaintEvent
from PyQt6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QSizePolicy,
    QToolTip,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    CheckBox,
    IndeterminateProgressRing,
    PushButton,
    StrongBodyLabel,
    ToolButton,
    isDarkTheme,
)

from screen_translate.core.reader.storage import (
    MissingBookEntry,
    ReaderStorageSummary,
    StorageCategoryUsage,
    UnlinkedStorageItem,
    format_bytes,
)
from screen_translate.ui.widgets.icons import load_qta_icon


def _percent_text(part: int, total: int) -> str:
    if total <= 0 or part <= 0:
        return "0%"
    pct = (part / total) * 100.0
    if pct < 0.1:
        return "<0.1%"
    if pct < 10.0:
        return f"{pct:.1f}%"
    return f"{pct:.0f}%"


class _ColorDot(QWidget):
    """Small antialiased circular color swatch for the storage legend."""

    def __init__(self, color_hex: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._color = QColor(color_hex)
        self.setFixedSize(10, 10)

    def set_color(self, color_hex: str) -> None:
        self._color = QColor(color_hex)
        self.update()

    def paintEvent(self, event: QPaintEvent | None) -> None:
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._color)
        painter.drawEllipse(QRectF(1.0, 1.0, 8.0, 8.0))
        painter.end()


class StorageBreakdownBar(QWidget):
    """Stacked horizontal bar chart showing proportional Reader storage usage."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._categories: tuple[StorageCategoryUsage, ...] = ()
        self._total_bytes: int = 0
        self._segments: list[tuple[QRectF, StorageCategoryUsage]] = []
        self._hovered_key: str = ""
        self.setFixedHeight(18)
        self.setMinimumWidth(120)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMouseTracking(True)

    def set_data(self, categories: tuple[StorageCategoryUsage, ...], total_bytes: int) -> None:
        self._categories = categories
        self._total_bytes = max(0, int(total_bytes))
        self._hovered_key = ""
        self.update()

    def _compute_segments(self) -> list[tuple[QRectF, StorageCategoryUsage]]:
        w = float(self.width())
        h = float(self.height())
        if w <= 0 or h <= 0 or self._total_bytes <= 0:
            return []
        active = [cat for cat in self._categories if cat.size_bytes > 0]
        if not active:
            return []

        gap = 2.0 if len(active) > 1 else 0.0
        usable_w = max(0.0, w - gap * (len(active) - 1))
        if usable_w <= 0:
            return []

        min_seg = min(6.0, usable_w / len(active))
        raw_widths = [(cat.size_bytes / self._total_bytes) * usable_w for cat in active]
        widths = [max(min_seg, rw) for rw in raw_widths]
        scale = usable_w / sum(widths) if sum(widths) > 0 else 1.0
        widths = [sw * scale for sw in widths]

        segments: list[tuple[QRectF, StorageCategoryUsage]] = []
        x = 0.0
        for idx, (cat, seg_w) in enumerate(zip(active, widths, strict=True)):
            if idx == len(active) - 1:
                seg_w = max(0.0, w - x)
            segments.append((QRectF(x, 0.0, seg_w, h), cat))
            x += seg_w + gap
        return segments

    def paintEvent(self, event: QPaintEvent | None) -> None:
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        rect = QRectF(0.0, 0.0, float(self.width()), float(self.height()))
        clip_path = QPainterPath()
        clip_path.addRoundedRect(rect, 6.0, 6.0)
        painter.setClipPath(clip_path)

        track_color = QColor(255, 255, 255, 22) if isDarkTheme() else QColor(0, 0, 0, 16)
        painter.fillRect(rect, track_color)

        self._segments = self._compute_segments()
        painter.setPen(Qt.PenStyle.NoPen)
        for seg_rect, cat in self._segments:
            color = QColor(cat.color)
            if self._hovered_key and cat.key == self._hovered_key:
                color = color.lighter(115)
            elif self._hovered_key:
                color.setAlpha(185)
            painter.fillRect(seg_rect, color)

        painter.end()

    def mouseMoveEvent(self, event: QMouseEvent | None) -> None:
        if event is None:
            return
        pos = event.position()
        hit: StorageCategoryUsage | None = None
        for seg_rect, cat in self._segments:
            if seg_rect.contains(pos):
                hit = cat
                break
        new_key = hit.key if hit is not None else ""
        if new_key != self._hovered_key:
            self._hovered_key = new_key
            self.update()
        if hit is not None:
            pct = _percent_text(hit.size_bytes, self._total_bytes)
            tip = f"{hit.label}: {format_bytes(hit.size_bytes)} ({pct}) · {hit.count_text()}"
            QToolTip.showText(event.globalPosition().toPoint(), tip, self)
        else:
            QToolTip.hideText()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event: QEvent | None) -> None:
        if self._hovered_key:
            self._hovered_key = ""
            self.update()
        QToolTip.hideText()
        super().leaveEvent(event)


class StorageUsageCard(CardWidget):
    """Fluent card displaying the Reader storage breakdown bar and category legend."""

    refresh_requested = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("ReaderStorageUsageCard")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 14)
        root.setSpacing(12)

        hdr = QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 0)
        hdr.setSpacing(8)

        title_lbl = StrongBodyLabel("Storage Usage", self)
        title_lbl.setStyleSheet("background: transparent;")
        hdr.addWidget(title_lbl)

        self.total_lbl = CaptionLabel("Scanning…", self)
        self.total_lbl.setStyleSheet("background: transparent;")
        hdr.addWidget(self.total_lbl)
        hdr.addStretch(1)

        self.spinner = IndeterminateProgressRing(self)
        self.spinner.setFixedSize(16, 16)
        self.spinner.setStrokeWidth(2)
        self.spinner.hide()
        hdr.addWidget(self.spinner)

        self.refresh_btn = ToolButton(load_qta_icon("mdi6.refresh"), self)
        self.refresh_btn.setToolTip("Rescan Reader storage")
        self.refresh_btn.setFixedSize(28, 28)
        self.refresh_btn.clicked.connect(self.refresh_requested.emit)
        hdr.addWidget(self.refresh_btn)
        root.addLayout(hdr)

        self.chart_bar = StorageBreakdownBar(self)
        root.addWidget(self.chart_bar)

        self.legend_host = QWidget(self)
        self.legend_host.setStyleSheet("background: transparent;")
        self.legend_grid = QGridLayout(self.legend_host)
        self.legend_grid.setContentsMargins(0, 2, 0, 0)
        self.legend_grid.setHorizontalSpacing(20)
        self.legend_grid.setVerticalSpacing(8)
        self.legend_grid.setColumnStretch(0, 1)
        self.legend_grid.setColumnStretch(1, 1)
        root.addWidget(self.legend_host)

    def set_loading(self, loading: bool) -> None:
        self.spinner.setVisible(loading)
        self.refresh_btn.setEnabled(not loading)
        if loading:
            self.total_lbl.setText("Scanning…")

    def set_summary(self, summary: ReaderStorageSummary) -> None:
        self.set_loading(False)
        self.total_lbl.setText(f"{format_bytes(summary.total_bytes)} total")
        self.chart_bar.set_data(summary.categories, summary.total_bytes)

        while self.legend_grid.count():
            item = self.legend_grid.takeAt(0)
            if item is not None and (w := item.widget()) is not None:
                w.deleteLater()

        for idx, cat in enumerate(summary.categories):
            cell = QWidget(self.legend_host)
            cell.setStyleSheet("background: transparent;")
            row = QHBoxLayout(cell)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(8)

            row.addWidget(_ColorDot(cat.color, cell), 0, Qt.AlignmentFlag.AlignVCenter)

            text_col = QVBoxLayout()
            text_col.setContentsMargins(0, 0, 0, 0)
            text_col.setSpacing(0)
            name_lbl = BodyLabel(cat.label, cell)
            name_lbl.setTextFormat(Qt.TextFormat.PlainText)
            count_lbl = CaptionLabel(cat.count_text(), cell)
            count_lbl.setTextFormat(Qt.TextFormat.PlainText)
            text_col.addWidget(name_lbl)
            text_col.addWidget(count_lbl)
            row.addLayout(text_col, 1)

            val_col = QVBoxLayout()
            val_col.setContentsMargins(0, 0, 0, 0)
            val_col.setSpacing(0)
            size_lbl = StrongBodyLabel(format_bytes(cat.size_bytes), cell)
            size_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            pct_lbl = CaptionLabel(_percent_text(cat.size_bytes, summary.total_bytes), cell)
            pct_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            val_col.addWidget(size_lbl)
            val_col.addWidget(pct_lbl)
            row.addLayout(val_col)

            self.legend_grid.addWidget(cell, idx // 2, idx % 2)


class _ClickableHeader(QWidget):
    """Header row that toggles expansion on click."""

    clicked = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet("background: transparent;")

    def mouseReleaseEvent(self, event: QMouseEvent | None) -> None:
        if event is not None and event.button() == Qt.MouseButton.LeftButton:
            pos: QPoint = event.position().toPoint()
            if self.rect().contains(pos):
                self.clicked.emit()
        super().mouseReleaseEvent(event)


class UnlinkedDataCard(CardWidget):
    """Collapsible Fluent card for inspecting and cleaning up dangling files and missing books."""

    delete_paths_requested = pyqtSignal(list)
    open_path_requested = pyqtSignal(object)
    locate_book_requested = pyqtSignal(str)
    remove_book_requested = pyqtSignal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("ReaderUnlinkedDataCard")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._expanded: bool = False
        self._summary: ReaderStorageSummary | None = None
        self._item_checks: list[tuple[CheckBox, UnlinkedStorageItem]] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 12, 18, 12)
        root.setSpacing(0)

        self.header_widget = _ClickableHeader(self)
        hdr = QHBoxLayout(self.header_widget)
        hdr.setContentsMargins(0, 2, 0, 2)
        hdr.setSpacing(10)

        self.status_icon_btn = ToolButton(load_qta_icon("mdi6.check-circle-outline"), self.header_widget)
        self.status_icon_btn.setFixedSize(28, 28)
        self.status_icon_btn.setIconSize(QSize(18, 18))
        self.status_icon_btn.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.status_icon_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        hdr.addWidget(self.status_icon_btn)

        hdr_text = QVBoxLayout()
        hdr_text.setContentsMargins(0, 0, 0, 0)
        hdr_text.setSpacing(1)
        self.title_lbl = StrongBodyLabel("Missing & Unlinked Data", self.header_widget)
        self.summary_lbl = CaptionLabel("Scanning…", self.header_widget)
        self.summary_lbl.setWordWrap(True)
        hdr_text.addWidget(self.title_lbl)
        hdr_text.addWidget(self.summary_lbl)
        hdr.addLayout(hdr_text, 1)

        self.toggle_btn = ToolButton(load_qta_icon("mdi6.chevron-down"), self.header_widget)
        self.toggle_btn.setToolTip("Show or hide missing and unlinked data")
        self.toggle_btn.setFixedSize(28, 28)
        self.toggle_btn.clicked.connect(self.toggle_expanded)
        hdr.addWidget(self.toggle_btn)

        self.header_widget.clicked.connect(self.toggle_expanded)
        root.addWidget(self.header_widget)

        self.body_widget = QWidget(self)
        self.body_widget.setStyleSheet("background: transparent;")
        self.body_layout = QVBoxLayout(self.body_widget)
        self.body_layout.setContentsMargins(0, 10, 0, 2)
        self.body_layout.setSpacing(10)

        divider = QFrame(self.body_widget)
        divider.setFrameShape(QFrame.Shape.HLine)
        divider.setFrameShadow(QFrame.Shadow.Plain)
        divider.setStyleSheet("color: rgba(128, 128, 128, 0.25);")
        self.body_layout.addWidget(divider)

        self.bulk_bar = QWidget(self.body_widget)
        self.bulk_bar.setStyleSheet("background: transparent;")
        bulk_row = QHBoxLayout(self.bulk_bar)
        bulk_row.setContentsMargins(0, 0, 0, 0)
        bulk_row.setSpacing(8)

        self.select_all_chk = CheckBox("Select all", self.bulk_bar)
        self.select_all_chk.stateChanged.connect(self._on_select_all_changed)
        bulk_row.addWidget(self.select_all_chk)

        self.selection_lbl = CaptionLabel("", self.bulk_bar)
        bulk_row.addWidget(self.selection_lbl, 1)

        self.delete_selected_btn = PushButton("Delete Selected", self.bulk_bar)
        self.delete_selected_btn.setIcon(load_qta_icon("mdi6.trash-can-outline"))
        self.delete_selected_btn.setEnabled(False)
        self.delete_selected_btn.clicked.connect(self._delete_selected)
        bulk_row.addWidget(self.delete_selected_btn)

        self.cleanup_all_btn = PushButton("Clean Up All Unlinked", self.bulk_bar)
        self.cleanup_all_btn.setIcon(load_qta_icon("mdi6.broom"))
        self.cleanup_all_btn.clicked.connect(self._delete_all_unlinked)
        bulk_row.addWidget(self.cleanup_all_btn)
        self.body_layout.addWidget(self.bulk_bar)

        self.content_host = QWidget(self.body_widget)
        self.content_host.setStyleSheet("background: transparent;")
        self.content_layout = QVBoxLayout(self.content_host)
        self.content_layout.setContentsMargins(0, 0, 0, 0)
        self.content_layout.setSpacing(6)
        self.body_layout.addWidget(self.content_host)

        self.body_widget.setVisible(False)
        root.addWidget(self.body_widget)

    def is_expanded(self) -> bool:
        return self._expanded

    def set_expanded(self, expanded: bool) -> None:
        self._expanded = bool(expanded)
        self.body_widget.setVisible(self._expanded)
        self.toggle_btn.setIcon(load_qta_icon("mdi6.chevron-up" if self._expanded else "mdi6.chevron-down"))

    def toggle_expanded(self) -> None:
        self.set_expanded(not self._expanded)

    def set_loading(self, loading: bool) -> None:
        if loading:
            self.summary_lbl.setText("Scanning for missing books and unlinked files…")

    def set_summary(self, summary: ReaderStorageSummary) -> None:
        self._summary = summary
        self._item_checks.clear()

        while self.content_layout.count():
            item = self.content_layout.takeAt(0)
            if item is not None and (w := item.widget()) is not None:
                w.deleteLater()

        parts: list[str] = []
        if summary.unlinked_count > 0:
            noun = "item" if summary.unlinked_count == 1 else "items"
            parts.append(f"{summary.unlinked_count} unlinked {noun} ({format_bytes(summary.unlinked_bytes)})")
        if summary.missing_count > 0:
            noun = "book" if summary.missing_count == 1 else "books"
            parts.append(f"{summary.missing_count} missing {noun}")

        if parts:
            self.summary_lbl.setText(" · ".join(parts))
            self.status_icon_btn.setIcon(load_qta_icon("mdi6.file-alert-outline"))
        else:
            self.summary_lbl.setText("No missing books or unlinked files found")
            self.status_icon_btn.setIcon(load_qta_icon("mdi6.check-circle-outline"))

        has_unlinked = summary.unlinked_count > 0
        self.bulk_bar.setVisible(has_unlinked)
        self.select_all_chk.blockSignals(True)
        self.select_all_chk.setChecked(False)
        self.select_all_chk.blockSignals(False)

        if has_unlinked:
            sec_lbl = StrongBodyLabel(
                f"Unlinked / dangling files ({summary.unlinked_count})", self.content_host
            )
            self.content_layout.addWidget(sec_lbl)
            for item in summary.unlinked_items:
                self.content_layout.addWidget(self._build_unlinked_row(item))

        if summary.missing_count > 0:
            if has_unlinked:
                spacer = QFrame(self.content_host)
                spacer.setFrameShape(QFrame.Shape.HLine)
                spacer.setStyleSheet("color: rgba(128, 128, 128, 0.2);")
                self.content_layout.addWidget(spacer)
            miss_lbl = StrongBodyLabel(
                f"Missing library files ({summary.missing_count})", self.content_host
            )
            self.content_layout.addWidget(miss_lbl)
            for entry in summary.missing_books:
                self.content_layout.addWidget(self._build_missing_row(entry))

        if not summary.has_issues:
            empty = CaptionLabel(
                "All managed files are linked to books in your library, and all library book files exist on disk.",
                self.content_host,
            )
            empty.setWordWrap(True)
            self.content_layout.addWidget(empty)

        self._update_selection_state()

    def _build_unlinked_row(self, item: UnlinkedStorageItem) -> QWidget:
        row_w = QWidget(self.content_host)
        row_w.setStyleSheet("background: transparent;")
        row = QHBoxLayout(row_w)
        row.setContentsMargins(0, 2, 0, 2)
        row.setSpacing(8)

        chk = CheckBox("", row_w)
        chk.setFixedWidth(24)
        chk.setToolTip(f"Select {item.label}")
        chk.stateChanged.connect(self._update_selection_state)
        row.addWidget(chk, 0, Qt.AlignmentFlag.AlignVCenter)
        self._item_checks.append((chk, item))

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(1)
        name_lbl = BodyLabel(item.label, row_w)
        name_lbl.setTextFormat(Qt.TextFormat.PlainText)
        name_lbl.setWordWrap(True)
        detail_lbl = CaptionLabel(item.detail, row_w)
        detail_lbl.setTextFormat(Qt.TextFormat.PlainText)
        detail_lbl.setWordWrap(True)
        detail_lbl.setToolTip(str(item.path))
        text_col.addWidget(name_lbl)
        text_col.addWidget(detail_lbl)
        row.addLayout(text_col, 1)

        size_lbl = StrongBodyLabel(format_bytes(item.size_bytes), row_w)
        row.addWidget(size_lbl)

        open_btn = ToolButton(load_qta_icon("mdi6.folder-open-outline"), row_w)
        open_btn.setFixedSize(28, 28)
        open_btn.setToolTip("Open containing folder")
        target_folder = item.path if item.is_dir else item.path.parent
        open_btn.clicked.connect(lambda _checked=False, p=target_folder: self.open_path_requested.emit(p))
        row.addWidget(open_btn)

        del_btn = ToolButton(load_qta_icon("mdi6.trash-can-outline"), row_w)
        del_btn.setFixedSize(28, 28)
        del_btn.setToolTip(f"Delete {item.label}")
        del_btn.clicked.connect(lambda _checked=False, p=item.path: self.delete_paths_requested.emit([p]))
        row.addWidget(del_btn)
        return row_w

    def _build_missing_row(self, entry: MissingBookEntry) -> QWidget:
        row_w = QWidget(self.content_host)
        row_w.setStyleSheet("background: transparent;")
        row = QHBoxLayout(row_w)
        row.setContentsMargins(0, 2, 0, 2)
        row.setSpacing(8)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(1)
        name_lbl = BodyLabel(entry.title, row_w)
        name_lbl.setTextFormat(Qt.TextFormat.PlainText)
        name_lbl.setWordWrap(True)
        name_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        path_lbl = CaptionLabel(f"Missing file: {entry.file_path or '(no path)'}", row_w)
        path_lbl.setTextFormat(Qt.TextFormat.PlainText)
        path_lbl.setWordWrap(True)
        path_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        text_col.addWidget(name_lbl)
        text_col.addWidget(path_lbl)
        row.addLayout(text_col, 1)

        locate_btn = PushButton("Locate…", row_w)
        locate_btn.setIcon(load_qta_icon("mdi6.folder-search-outline"))
        locate_btn.clicked.connect(lambda _checked=False, bid=entry.book_id: self.locate_book_requested.emit(bid))
        row.addWidget(locate_btn)

        rm_btn = ToolButton(load_qta_icon("mdi6.trash-can-outline"), row_w)
        rm_btn.setFixedSize(28, 28)
        rm_btn.setToolTip(f'Remove "{entry.title}" from library')
        rm_btn.clicked.connect(lambda _checked=False, bid=entry.book_id: self.remove_book_requested.emit(bid))
        row.addWidget(rm_btn)
        return row_w

    def _on_select_all_changed(self, state: int) -> None:
        checked = state == Qt.CheckState.Checked.value
        for chk, _ in self._item_checks:
            chk.blockSignals(True)
            chk.setChecked(checked)
            chk.blockSignals(False)
        self._update_selection_state()

    def _selected_items(self) -> list[UnlinkedStorageItem]:
        return [item for chk, item in self._item_checks if chk.isChecked()]

    def _update_selection_state(self) -> None:
        selected = self._selected_items()
        total_items = len(self._item_checks)
        if total_items > 0:
            self.select_all_chk.blockSignals(True)
            self.select_all_chk.setChecked(len(selected) == total_items)
            self.select_all_chk.blockSignals(False)
        if selected:
            sel_bytes = sum(i.size_bytes for i in selected)
            self.selection_lbl.setText(f"{len(selected)} selected ({format_bytes(sel_bytes)})")
        else:
            self.selection_lbl.setText("")
        self.delete_selected_btn.setEnabled(bool(selected))
        self.cleanup_all_btn.setEnabled(total_items > 0)

    def _delete_selected(self) -> None:
        paths = [item.path for item in self._selected_items()]
        if paths:
            self.delete_paths_requested.emit(paths)

    def _delete_all_unlinked(self) -> None:
        if self._summary is None or not self._summary.unlinked_items:
            return
        paths: list[Path] = [item.path for item in self._summary.unlinked_items]
        self.delete_paths_requested.emit(paths)
