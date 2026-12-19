"""Non-blocking, cancellable Batch Processing tab for OCR Searchable PDF & Translated Copies."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import replace
from html import escape
from pathlib import Path
from typing import Any
from uuid import uuid4

from PyQt6.QtCore import (
    QEvent,
    QObject,
    QRunnable,
    Qt,
    QThreadPool,
    pyqtSignal,
    pyqtSlot,
)
from PyQt6.QtGui import QColor, QEnterEvent, QMouseEvent, QPainter, QPaintEvent
from PyQt6.QtWidgets import (
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CheckBox,
    ComboBox,
    PrimaryPushButton,
    ProgressBar,
    PushButton,
    SearchLineEdit,
    SegmentedWidget,
    SimpleCardWidget,
    StrongBodyLabel,
    SubtitleLabel,
    ToolButton,
    isDarkTheme,
    themeColor,
)

from screen_translate.core.reader import (
    BatchJobSpec,
    DocumentReader,
    ReaderBook,
    ReaderStore,
    export_translated_epub,
    export_translated_pdf,
    make_pdf_searchable,
    resolve_reader_root,
    translate_book_units,
    translate_toc_titles,
)
from screen_translate.ui.pages.reader_action_dialog import ReaderActionDialog, section_heading
from screen_translate.ui.pages.reader_languages import (
    OCR_CODES,
    SOURCE_CODES,
    TARGET_CODES,
    ReaderLanguageCombo,
    language_name,
    language_pair,
    reader_flag,
)
from screen_translate.ui.widgets.icons import load_primary_qta_icon, load_qta_icon
from screen_translate.ui.widgets.smooth_scroll import SmoothScrollArea, attach_wheel_scroller


class _SelectableDocRow(QWidget):
    """Sleek Fluent selectable document row with format pill, wrapped title, metadata subtitle, and accent check state."""

    toggled = pyqtSignal(str, bool)

    def __init__(
        self,
        key: str,
        fmt_badge: str,
        title_text: str,
        subtitle_text: str,
        tooltip: str,
        checked: bool,
        parent: QWidget,
    ) -> None:
        super().__init__(parent)
        self.key = key
        self._hovered = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        row = QHBoxLayout(self)
        row.setContentsMargins(8, 7, 8, 7)
        row.setSpacing(8)

        self.checkbox = CheckBox("", self)
        self.checkbox.setFixedWidth(22)
        self.checkbox.setChecked(checked)
        self.checkbox.stateChanged.connect(lambda _s: self._on_check_changed())
        row.addWidget(
            self.checkbox, 0, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft
        )

        badge = QLabel(fmt_badge.upper(), self)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge.setFixedSize(40, 20)
        fmt_low = fmt_badge.lower()
        if fmt_low == "pdf":
            badge_bg, badge_fg = "rgba(239, 68, 68, 0.20)", (
                "#f87171" if isDarkTheme() else "#dc2626"
            )
        elif fmt_low == "epub":
            badge_bg, badge_fg = "rgba(14, 165, 233, 0.20)", (
                "#38bdf8" if isDarkTheme() else "#0284c7"
            )
        else:
            badge_bg, badge_fg = "rgba(245, 158, 11, 0.20)", (
                "#fbbf24" if isDarkTheme() else "#b45309"
            )
        badge.setStyleSheet(
            f"background-color: {badge_bg}; color: {badge_fg}; border-radius: 5px; font-size: 10px; font-weight: 700;"
        )
        row.addWidget(badge, 0, Qt.AlignmentFlag.AlignTop)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(1)
        self.text_lbl = StrongBodyLabel(title_text, self)
        self.text_lbl.setTextFormat(Qt.TextFormat.PlainText)
        self.text_lbl.setWordWrap(True)
        self.text_lbl.setToolTip(tooltip)
        text_col.addWidget(self.text_lbl)

        if subtitle_text:
            sub_lbl = CaptionLabel(subtitle_text, self)
            sub_lbl.setTextFormat(Qt.TextFormat.RichText)
            sub_lbl.setWordWrap(True)
            text_col.addWidget(sub_lbl)
        row.addLayout(text_col, 1)

    def _on_check_changed(self) -> None:
        self.update()
        self.toggled.emit(self.key, self.checkbox.isChecked())

    def isChecked(self) -> bool:
        return self.checkbox.isChecked()

    def setChecked(self, checked: bool) -> None:
        self.checkbox.setChecked(checked)

    def enterEvent(self, event: QEnterEvent | None) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event: QEvent | None) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent | None) -> None:
        if event is not None and event.button() == Qt.MouseButton.LeftButton:
            self.checkbox.toggle()
            event.accept()
            return
        super().mousePressEvent(event)

    def paintEvent(self, a0: QPaintEvent | None) -> None:
        dark = isDarkTheme()
        checked = self.checkbox.isChecked()
        if checked or self._hovered:
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            if checked:
                fill = QColor(themeColor())
                fill.setAlpha(34 if dark else 24)
                p.setBrush(fill)
                border = QColor(themeColor())
                border.setAlpha(95 if dark else 110)
                p.setPen(border)
            else:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(255, 255, 255, 16) if dark else QColor(0, 0, 0, 12))
            p.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 6, 6)
            p.end()
        super().paintEvent(a0)


class _BatchWorkerSignals(QObject):
    progress = pyqtSignal(str, int, int, str)
    unit_saved = pyqtSignal(str, str)  # book_id, target_lang
    finished = pyqtSignal(str, str, str, object)


class _BatchWorker(QRunnable):
    """Background worker executing a single OCR-PDF or book translation job."""

    def __init__(
        self,
        spec: BatchJobSpec,
        work_fn: Callable[
            [threading.Event, Callable[[int, int, str], None], Callable[[str, str, int], None]],
            dict[str, Any],
        ],
    ) -> None:
        super().__init__()
        self.spec = spec
        self.work_fn = work_fn
        self.cancel_event = threading.Event()
        self.signals = _BatchWorkerSignals()
        self.setAutoDelete(False)

    @pyqtSlot()
    def run(self) -> None:
        def _report(current: int, total: int, stage: str) -> None:
            self.signals.progress.emit(self.spec.id, current, total, stage)

        def _notify_saved(book_id: str, target_lang: str, index: int) -> None:
            self.spec = replace(self.spec, resume_from=index + 1)
            self.signals.unit_saved.emit(book_id, target_lang)

        try:
            summary = self.work_fn(self.cancel_event, _report, _notify_saved)
        except InterruptedError as exc:
            self.signals.finished.emit(
                self.spec.id, "cancelled", str(exc) or "Cancelled.", {}
            )
        except Exception as exc:
            self.signals.finished.emit(
                self.spec.id, "failed", str(exc) or type(exc).__name__, {}
            )
        else:
            status = "cancelled" if self.cancel_event.is_set() else "completed"
            self.signals.finished.emit(self.spec.id, status, "", summary)


class _BatchJobCard(SimpleCardWidget):
    """Detailed live progress card for a queued/running/finished batch job."""

    cancel_requested = pyqtSignal(str)
    resume_requested = pyqtSignal(object)

    def __init__(self, spec: BatchJobSpec, parent: QWidget) -> None:
        super().__init__(parent)
        self.spec = spec
        self._started_at = time.monotonic()
        self._status = "queued"

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)

        top = QHBoxLayout()
        mode_name = (
            "Make PDF Selectable (OCR)" if spec.mode == "ocr_pdf" else "Translate Book"
        )
        if spec.ocr_first:
            mode_name = "OCR → Translate"
        self.title_lbl = StrongBodyLabel(f"{spec.title} · {mode_name}", self)
        self.title_lbl.setTextFormat(Qt.TextFormat.PlainText)
        top.addWidget(self.title_lbl, 1)

        self.status_lbl = CaptionLabel("Queued", self)
        top.addWidget(self.status_lbl)

        self.log_toggle = PushButton("Details", self)
        self.log_toggle.setCheckable(True)
        self.log_toggle.toggled.connect(self._toggle_log)
        top.addWidget(self.log_toggle)

        self.cancel_btn = PushButton(load_qta_icon("mdi6.close"), "Cancel", self)
        self.cancel_btn.clicked.connect(
            lambda: self.cancel_requested.emit(self.spec.id)
        )
        top.addWidget(self.cancel_btn)

        self.resume_btn = PushButton(load_qta_icon("mdi6.play-outline"), "Resume", self)
        self.resume_btn.clicked.connect(lambda: self.resume_requested.emit(self.spec))
        self.resume_btn.hide()
        top.addWidget(self.resume_btn)
        layout.addLayout(top)

        self.stage_lbl = CaptionLabel("Waiting in queue…", self)
        self.stage_lbl.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.stage_lbl)

        self.progress = ProgressBar(self)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        layout.addWidget(self.progress)

        self.log_view = QPlainTextEdit(self)
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumHeight(110)
        attach_wheel_scroller(self.log_view)
        self.log_view.hide()
        layout.addWidget(self.log_view)

    def _toggle_log(self, visible: bool) -> None:
        self.log_view.setVisible(visible)

    def mark_running(self) -> None:
        self._status = "running"
        self._started_at = time.monotonic()
        self.status_lbl.setText("Running")
        self.stage_lbl.setText("Starting…")

    def update_progress(self, current: int, total: int, stage: str) -> None:
        if self._status == "queued":
            self.mark_running()
        pct = round((current / max(1, total)) * 100) if total > 0 else 0
        self.progress.setValue(max(0, min(100, pct)))
        elapsed = max(0.1, time.monotonic() - self._started_at)
        eta_str = ""
        if current > 0 and total > current:
            rem = (elapsed / current) * (total - current)
            eta_str = f" · ~{int(rem)}s left"
        self.status_lbl.setText(f"{pct}%{eta_str}")
        self.stage_lbl.setText(stage)
        self.log_view.appendPlainText(stage)

    def mark_finished(self, status: str, message: str) -> None:
        self._status = status
        self.cancel_btn.setEnabled(False)
        if status == "completed":
            self.progress.setValue(100)
            self.status_lbl.setText("Completed")
            self.stage_lbl.setText(message or "Finished cleanly.")
        elif status == "cancelled":
            self.status_lbl.setText("Cancelled")
            self.stage_lbl.setText(message or "Cancelled (completed pages preserved).")
            self.resume_btn.show()
        else:
            self.resume_btn.setText("Retry")
            self.resume_btn.show()
            self.status_lbl.setText("Failed")
            self.stage_lbl.setText(message or "Job failed.")
        if message:
            self.log_view.appendPlainText(message)


class ProcessingOptions(QStackedWidget):
    """Shared OCR and translation settings for the queue and single-book reprocessing."""

    def __init__(self, controller: Any, parent: QWidget, *, grouped: bool = False) -> None:
        super().__init__(parent)
        self.controller = controller
        # Stack page 0: OCR PDF options
        ocr_page = QWidget(self)
        self.ocr_engine_combo = ComboBox(ocr_page)
        self.ocr_lang_combo = ReaderLanguageCombo(ocr_page, controller.settings, OCR_CODES, document_default=True)
        self.ocr_dpi_combo = ComboBox(ocr_page)
        for dpi in (150, 200, 300):
            self.ocr_dpi_combo.addItem(f"{dpi} DPI", userData=dpi)
        default_dpi = int(self.controller.settings.get("reader_ocr_dpi", 200))
        self.ocr_dpi_combo.setCurrentIndex(
            max(0, self.ocr_dpi_combo.findData(default_dpi))
        )
        self.skip_selectable_chk = CheckBox(
            "Skip pages that already have selectable text", ocr_page
        )
        self.skip_selectable_chk.setChecked(
            bool(self.controller.settings.get("reader_ocr_skip_selectable", True))
        )
        self.tess_native_chk = CheckBox(
            "Use native Tesseract PDF layer", ocr_page
        )
        self.tess_native_chk.setChecked(True)
        self.ocr_attach_chk = CheckBox(
            "Use searchable PDF in Reader", ocr_page
        )
        self.ocr_attach_chk.setChecked(True)

        # Stack page 1: Translation options
        tr_page = QWidget(self)
        self.tr_engine_combo = ComboBox(tr_page)
        self.tr_src_combo = ReaderLanguageCombo(tr_page, controller.settings, SOURCE_CODES, document_default=True)
        self.tr_dst_combo = ReaderLanguageCombo(tr_page, controller.settings, TARGET_CODES)
        self.tr_dst_combo.select_code(str(controller.settings.get("targetLang", "en") or "en"))

        self.reflow_combo = ComboBox(tr_page)
        self.reflow_combo.addItem(
            "Auto reflow", userData="auto"
        )
        self.reflow_combo.addItem(
            "Preserve line breaks", userData="preserve"
        )
        self.reflow_combo.addItem("Merge per Layout Block", userData="block")
        self.reflow_combo.setCurrentIndex(
            max(
                0,
                self.reflow_combo.findData(
                    str(self.controller.settings.get("reader_reflow_mode", "auto"))
                ),
            )
        )

        self.strip_hf_chk = CheckBox(
            "Remove repeating headers and footers", tr_page
        )
        self.strip_hf_chk.setChecked(
            bool(self.controller.settings.get("reader_strip_headers_footers", True))
        )
        self.cross_page_chk = CheckBox(
            "Join sentences split across page breaks", tr_page
        )
        self.cross_page_chk.setChecked(
            bool(self.controller.settings.get("reader_cross_page_merge", False))
        )
        self.use_glossary_chk = CheckBox("Use book glossary", tr_page)
        self.use_glossary_chk.setChecked(True)
        self.pipeline_chk = CheckBox("Run OCR first for PDFs marked for OCR", tr_page)
        self.pipeline_chk.setToolTip("Uses the OCR tab settings and attaches the searchable PDF to the book.")
        self.pipeline_chk.setChecked(True)
        self.protect_chk = CheckBox("Protect manually edited paragraphs", tr_page)
        self.protect_chk.setChecked(True)
        self.skip_cached_chk = CheckBox("Keep previously translated sections", tr_page)
        self.skip_cached_chk.setChecked(True)
        self.translate_meta_chk = CheckBox(
            "Translate title, author and contents", tr_page
        )
        self.translate_meta_chk.setChecked(True)

        self.export_fmt_combo = ComboBox(tr_page)
        self.export_fmt_combo.addItem(
            "Translated (original format)", userData="auto_translated"
        )
        self.export_fmt_combo.addItem(
            "Bilingual (original format)", userData="auto_bilingual"
        )
        self.export_fmt_combo.addItem(
            "Standalone Translated EPUB", userData="translated_epub"
        )
        self.export_fmt_combo.addItem(
            "Standalone Bilingual EPUB", userData="bilingual_epub"
        )
        self.export_fmt_combo.addItem(
            "Standalone Translated PDF", userData="translated_pdf"
        )
        self.export_fmt_combo.addItem(
            "Standalone Bilingual PDF", userData="bilingual_pdf"
        )
        self._add_page(
            ocr_page, grouped, "OCR settings", "mdi6.text-recognition",
            [("OCR engine", self.ocr_engine_combo), ("Language", self.ocr_lang_combo), ("Resolution", self.ocr_dpi_combo)],
            [self.skip_selectable_chk, self.tess_native_chk, self.ocr_attach_chk],
        )
        self._add_page(
            tr_page, grouped, "Translation settings", "mdi6.translate",
            [
                ("Translation engine", self.tr_engine_combo), ("Source language", self.tr_src_combo),
                ("Target language", self.tr_dst_combo), ("Line breaks", self.reflow_combo),
                ("Output format", self.export_fmt_combo),
            ],
            [self.strip_hf_chk, self.cross_page_chk, self.use_glossary_chk,
             self.skip_cached_chk, self.protect_chk, self.translate_meta_chk, self.pipeline_chk],
        )
        self.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum
        )

    def _add_page(
        self, page: QWidget, grouped: bool, heading: str, icon: str,
        fields: list[tuple[str, ComboBox]], checks: list[CheckBox],
    ) -> None:
        self.addWidget(page)
        for name, control in fields:
            control.setAccessibleName(name)
        if not grouped:
            form = QFormLayout(page)
            form.setContentsMargins(0, 4, 0, 0)
            form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
            form.setSpacing(8)
            for name, control in fields:
                form.addRow(name, control)
            for check in checks:
                form.addRow(check)
            return
        stack = QVBoxLayout(page)
        stack.setContentsMargins(0, 0, 0, 0)
        stack.setSpacing(12)
        settings = SimpleCardWidget(page)
        grid = QGridLayout(settings)
        grid.setContentsMargins(16, 12, 16, 16)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(6)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        grid.addLayout(section_heading(heading, icon, settings), 0, 0, 1, 2)
        for i, (name, control) in enumerate(fields):
            row, col = 1 + 2 * ((i + 1) // 2), (i + 1) % 2
            span = 2 if i == 0 else 1
            label = CaptionLabel(name, settings)
            label.setBuddy(control)
            grid.addWidget(label, row, 0 if i == 0 else col, 1, span)
            grid.addWidget(control, row + 1, 0 if i == 0 else col, 1, span)
        stack.addWidget(settings)
        options = SimpleCardWidget(page)
        choices = QVBoxLayout(options)
        choices.setContentsMargins(16, 12, 16, 14)
        choices.setSpacing(8)
        choices.addLayout(section_heading("Options", "mdi6.tune-variant", options))
        for check in checks:
            choices.addWidget(check)
        stack.addWidget(options)
        stack.addStretch()

    def refresh_engines(self) -> None:
        current_ocr = self.ocr_engine_combo.currentText() or str(
            self.controller.settings.get("ocr_backend", "Tesseract")
        )
        self.ocr_engine_combo.clear()
        for eng in self.controller.available_ocr_backend_names():
            self.ocr_engine_combo.addItem(eng, userData=eng)
        if idx := max(0, self.ocr_engine_combo.findText(current_ocr)):
            self.ocr_engine_combo.setCurrentIndex(idx)

        current_tr = (
            self.tr_engine_combo.currentText()
            or self.controller.preferred_translation_backend_name()
        )
        self.tr_engine_combo.clear()
        for name in self.controller.available_backend_names():
            if name != "None":
                self.tr_engine_combo.addItem(name, userData=name)
        idx_tr = self.tr_engine_combo.findText(current_tr)
        if idx_tr >= 0:
            self.tr_engine_combo.setCurrentIndex(idx_tr)

    def build_spec(self, book: ReaderBook) -> BatchJobSpec:
        mode = "ocr_pdf" if self.currentIndex() == 0 else "translate_book"
        if mode == "ocr_pdf":
            out_path = ""
            if not self.ocr_attach_chk.isChecked():
                src = Path(book.file_path)
                out_path = str(src.with_name(f"{src.stem}_searchable.pdf"))
            return BatchJobSpec(
                id=uuid4().hex,
                mode="ocr_pdf",
                book_id=book.id,
                title=book.title,
                ocr_engine=self.ocr_engine_combo.currentText() or "Tesseract",
                ocr_lang=str(self.ocr_lang_combo.currentData() or book.source_lang or "auto"),
                dpi=int(self.ocr_dpi_combo.currentData() or 200),
                skip_selectable=self.skip_selectable_chk.isChecked(),
                use_tesseract_native=self.tess_native_chk.isChecked(),
                attach_to_book=self.ocr_attach_chk.isChecked(),
                output_path=out_path,
            )

        return BatchJobSpec(
            id=uuid4().hex,
            mode="translate_book",
            book_id=book.id,
            title=book.title,
            ocr_first=book.format == "pdf" and book.needs_ocr and self.pipeline_chk.isChecked(),
            ocr_engine=self.ocr_engine_combo.currentText() or "Tesseract",
            ocr_lang=str(self.ocr_lang_combo.currentData() or book.source_lang or "auto"),
            dpi=int(self.ocr_dpi_combo.currentData() or 200),
            skip_selectable=self.skip_selectable_chk.isChecked(),
            use_tesseract_native=self.tess_native_chk.isChecked(),
            source_lang=str(self.tr_src_combo.currentData() or book.source_lang or "auto"),
            target_lang=str(self.tr_dst_combo.currentData() or "en"),
            translation_engine=self.tr_engine_combo.currentText()
            or self.controller.preferred_translation_backend_name(),
            reflow_mode=str(self.reflow_combo.currentData() or "auto"),
            strip_headers_footers=self.strip_hf_chk.isChecked(),
            cross_page_merge=self.cross_page_chk.isChecked(),
            use_glossary=self.use_glossary_chk.isChecked(),
            protect_edits=self.protect_chk.isChecked(),
            skip_cached=self.skip_cached_chk.isChecked(),
            translate_metadata=self.translate_meta_chk.isChecked(),
            export_format=str(self.export_fmt_combo.currentData() or "auto_translated"),
        )


class ReprocessDialog(ReaderActionDialog):
    def __init__(self, book: ReaderBook, controller: Any, parent: QWidget) -> None:
        super().__init__(
            "Reprocess document", "Choose how to process the entire book and save the result.",
            "Add to queue", "mdi6.playlist-plus", parent,
        )
        self.preview_book(book)
        if book.display_author:
            author = CaptionLabel(book.display_author, self)
            author.setTextFormat(Qt.TextFormat.PlainText)
            author.setWordWrap(True)
            author.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.sidebar.addWidget(author)
        self.sidebar.addStretch()
        self.sidebar.addLayout(section_heading("Output", "mdi6.file-check-outline", self))
        self.output = CaptionLabel("", self)
        self.output.setWordWrap(True)
        self.sidebar.addWidget(self.output)
        self.options = ProcessingOptions(controller, self, grouped=True)
        self.options.refresh_engines()
        for source in (self.options.tr_src_combo, self.options.ocr_lang_combo):
            source.setItemText(0, f"{language_name(book.source_lang)} (book)")
            source.setItemIcon(0, reader_flag(book.source_lang, controller.settings))
            source.setCurrentIndex(0)
        self.options.skip_cached_chk.setChecked(False)
        self.options.translate_meta_chk.setChecked(False)
        if book.target_langs:
            self.options.tr_dst_combo.select_code(book.target_langs[0])
        if book.format == "pdf":
            tabs = SegmentedWidget(self)
            tabs.addItem("ocr", "Searchable PDF", lambda: self.options.setCurrentIndex(0))
            tabs.addItem("translate", "Translation", lambda: self.options.setCurrentIndex(1))
            tabs.setCurrentItem("ocr" if book.needs_ocr else "translate")
            self.content.addWidget(tabs)
        self.options.setCurrentIndex(0 if book.format == "pdf" and book.needs_ocr else 1)
        self.content.addWidget(self.options)
        self.content.addStretch()
        self.options.currentChanged.connect(self._update_summary)
        self.options.protect_chk.toggled.connect(self._update_summary)
        self.options.skip_cached_chk.toggled.connect(self._update_summary)
        self.options.ocr_attach_chk.toggled.connect(self._update_summary)
        for combo in (self.options.export_fmt_combo, self.options.tr_dst_combo, self.options.tr_src_combo):
            combo.currentIndexChanged.connect(self._update_summary)
        self._book = book
        self._update_summary()

    def _update_summary(self) -> None:
        if self.options.currentIndex() == 0:
            attached = self.options.ocr_attach_chk.isChecked()
            self.output.setText("Searchable PDF" + (" · Reader library" if attached else " · Beside original"))
            self.note.setText("OCR starts from the original PDF. An existing searchable copy may be replaced.")
            return
        src = self.options.tr_src_combo.currentData() or self._book.source_lang
        dst = self.options.tr_dst_combo.currentData()
        fmt = str(self.options.export_fmt_combo.currentData())
        extension = self._book.format if fmt.startswith("auto") else fmt.split("_")[-1]
        kind = "Bilingual" if "bilingual" in fmt else "Translated"
        pair = language_pair(str(src), (str(dst),), self.options.controller.settings)
        self.output.setText(f"{kind} {extension.upper()}<br>{pair}")
        if self.options.skip_cached_chk.isChecked():
            self.note.setText("Saved translations and edits will be kept. The output file may be replaced.")
        elif self.options.protect_chk.isChecked():
            self.note.setText("Only paragraphs without manual edits will be replaced.")
        else:
            self.note.setText("Re-translating replaces saved translations and manual edits for this language.")


class ReaderBatchTab(QWidget):
    """Batch processor for creating searchable PDFs and exported translated books."""

    book_updated = pyqtSignal(str)
    book_progress_updated = pyqtSignal(str, str)  # book_id, target_lang
    book_translated = pyqtSignal(str, str, str)  # book_id, target_lang, status
    status_message = pyqtSignal(str)
    import_requested = pyqtSignal()

    def __init__(
        self, controller: Any, store: ReaderStore, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.controller = controller
        self.store = store
        self._books_by_id: dict[str, ReaderBook] = {}
        self._all_doc_entries: list[dict[str, str]] = []
        self._checked_keys: set[str] = set()
        self._doc_rows: list[_SelectableDocRow] = []
        self._doc_page: int = 0
        self._doc_page_size: int = 6
        self._queue: list[BatchJobSpec] = []
        self._active_worker: _BatchWorker | None = None
        self._job_cards: dict[str, _BatchJobCard] = {}

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 6, 0, 0)
        layout.setSpacing(12)

        # Left pane: Job configuration
        config_card = SimpleCardWidget(self)
        config_card.setMinimumWidth(420)
        config_card.setMaximumWidth(520)
        card_layout = QVBoxLayout(config_card)
        card_layout.setContentsMargins(14, 12, 14, 12)
        setup_scroll = SmoothScrollArea(config_card)
        setup_scroll.setWidgetResizable(True)
        setup_scroll.enableTransparentBackground()
        setup_scroll.setFrameShape(QFrame.Shape.NoFrame)
        setup_host = QWidget(setup_scroll)
        setup_host.setStyleSheet("QWidget#ReaderBatchSetup {background: transparent;}")
        setup_host.setObjectName("ReaderBatchSetup")
        cfg_layout = QVBoxLayout(setup_host)
        cfg_layout.setContentsMargins(0, 0, 6, 0)
        setup_scroll.setWidget(setup_host)
        card_layout.addWidget(setup_scroll, 1)
        cfg_layout.setSpacing(8)

        cfg_layout.addWidget(SubtitleLabel("Batch Job Setup", config_card))
        self.mode_tabs = SegmentedWidget(config_card)
        self.mode_stack = ProcessingOptions(controller, config_card)
        self.mode_tabs.addItem(
            "ocr_pdf",
            "Make PDF Selectable (OCR)",
            lambda: self.mode_stack.setCurrentIndex(0),
        )
        self.mode_tabs.addItem(
            "translate_book",
            "Translated Copy",
            lambda: self.mode_stack.setCurrentIndex(1),
        )
        self.mode_tabs.setCurrentItem("ocr_pdf")
        cfg_layout.addWidget(self.mode_tabs)
        self.pipeline_hint = CaptionLabel(config_card)
        self.pipeline_hint.setWordWrap(True)
        cfg_layout.addWidget(self.pipeline_hint)
        self.mode_stack.pipeline_chk.toggled.connect(self._pipeline_hint)
        self._pipeline_hint()

        books_hdr = QHBoxLayout()
        books_hdr.setSpacing(6)
        books_hdr.addWidget(StrongBodyLabel("Select Documents", config_card))
        self.selected_count_lbl = CaptionLabel("0 selected", config_card)
        self.selected_count_lbl.setStyleSheet(
            "background-color: rgba(128, 128, 128, 0.16); border-radius: 8px; padding: 1px 7px;"
        )
        books_hdr.addWidget(self.selected_count_lbl)
        books_hdr.addStretch(1)
        add_ext_btn = PushButton(
            load_qta_icon("mdi6.file-plus-outline"), "Import…", config_card
        )
        add_ext_btn.clicked.connect(lambda: self.import_requested.emit())
        books_hdr.addWidget(add_ext_btn)
        cfg_layout.addLayout(books_hdr)

        doc_filter_row = QHBoxLayout()
        doc_filter_row.setSpacing(6)
        self.doc_search = SearchLineEdit(config_card)
        self.doc_search.setPlaceholderText("Search title, author, language…")
        self.doc_search.textChanged.connect(self._on_doc_filter_changed)
        doc_filter_row.addWidget(self.doc_search, 1)

        self.doc_fmt_combo = ComboBox(config_card)
        self.doc_fmt_combo.addItem("All", userData="all")
        self.doc_fmt_combo.addItem("PDF", userData="pdf")
        self.doc_fmt_combo.addItem("EPUB", userData="epub")
        self.doc_fmt_combo.setFixedWidth(92)
        self.doc_fmt_combo.currentIndexChanged.connect(self._on_doc_filter_changed)
        doc_filter_row.addWidget(self.doc_fmt_combo)
        cfg_layout.addLayout(doc_filter_row)

        doc_box = QFrame(config_card)
        doc_box.setObjectName("ReaderBatchDocBox")
        doc_box.setStyleSheet(
            "#ReaderBatchDocBox { border: 1px solid rgba(128, 128, 128, 0.22); border-radius: 8px; background: transparent; }"
        )
        doc_box.setMinimumHeight(148)
        doc_box.setMaximumHeight(236)
        doc_box_lay = QVBoxLayout(doc_box)
        doc_box_lay.setContentsMargins(4, 4, 4, 4)
        self.book_scroll = SmoothScrollArea(doc_box)
        self.book_scroll.setWidgetResizable(True)
        self.book_scroll.enableTransparentBackground()
        self.book_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.book_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.book_list_host = QWidget(self.book_scroll)
        self.book_list_host.setStyleSheet("background: transparent;")
        self.book_list_layout = QVBoxLayout(self.book_list_host)
        self.book_list_layout.setContentsMargins(2, 2, 2, 2)
        self.book_list_layout.setSpacing(4)
        self.book_scroll.setWidget(self.book_list_host)
        doc_box_lay.addWidget(self.book_scroll)
        cfg_layout.addWidget(doc_box)

        doc_pager_row = QHBoxLayout()
        doc_pager_row.setSpacing(4)
        select_pg_btn = ToolButton(load_qta_icon("mdi6.check-all"), config_card)
        select_pg_btn.setFixedSize(28, 28)
        select_pg_btn.setToolTip("Select all documents on this page")
        select_pg_btn.clicked.connect(self._select_current_doc_page)
        doc_pager_row.addWidget(select_pg_btn)

        clear_sel_btn = ToolButton(
            load_qta_icon("mdi6.checkbox-blank-off-outline"), config_card
        )
        clear_sel_btn.setFixedSize(28, 28)
        clear_sel_btn.setToolTip("Clear all selections")
        clear_sel_btn.clicked.connect(self._clear_all_doc_selections)
        doc_pager_row.addWidget(clear_sel_btn)

        doc_pager_row.addStretch(1)
        self.prev_doc_page_btn = ToolButton(
            load_qta_icon("mdi6.chevron-left"), config_card
        )
        self.prev_doc_page_btn.setFixedSize(28, 28)
        self.prev_doc_page_btn.setToolTip("Previous document page")
        self.prev_doc_page_btn.clicked.connect(lambda: self._step_doc_page(-1))
        doc_pager_row.addWidget(self.prev_doc_page_btn)

        self.doc_page_lbl = CaptionLabel("Page 1 / 1 · 0 docs", config_card)
        doc_pager_row.addWidget(self.doc_page_lbl)

        self.next_doc_page_btn = ToolButton(
            load_qta_icon("mdi6.chevron-right"), config_card
        )
        self.next_doc_page_btn.setFixedSize(28, 28)
        self.next_doc_page_btn.setToolTip("Next document page")
        self.next_doc_page_btn.clicked.connect(lambda: self._step_doc_page(1))
        doc_pager_row.addWidget(self.next_doc_page_btn)
        cfg_layout.addLayout(doc_pager_row)

        cfg_layout.addWidget(self.mode_stack)
        cfg_layout.addStretch(1)
        self.enqueue_btn = PrimaryPushButton(
            load_primary_qta_icon("mdi6.play-outline"),
            "Add Selected to Queue",
            config_card,
        )
        self.enqueue_btn.clicked.connect(self._enqueue_selected)
        card_layout.addWidget(self.enqueue_btn)
        layout.addWidget(config_card, 1)

        # Right pane: Queue & progress
        queue_card = SimpleCardWidget(self)
        q_layout = QVBoxLayout(queue_card)
        q_layout.setContentsMargins(14, 12, 14, 12)
        q_layout.setSpacing(8)

        q_hdr = QHBoxLayout()
        q_hdr.addWidget(SubtitleLabel("Queue", queue_card))
        q_hdr.addStretch(1)
        self.cancel_all_btn = PushButton("Cancel All", queue_card)
        self.cancel_all_btn.clicked.connect(self.cancel_all_jobs)
        q_hdr.addWidget(self.cancel_all_btn)
        self.clear_done_btn = PushButton("Clear Finished", queue_card)
        self.clear_done_btn.clicked.connect(self._clear_finished)
        q_hdr.addWidget(self.clear_done_btn)
        q_layout.addLayout(q_hdr)

        self.queue_scroll = SmoothScrollArea(queue_card)
        self.queue_scroll.setWidgetResizable(True)
        self.queue_scroll.enableTransparentBackground()
        self.queue_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.queue_host = QWidget(self.queue_scroll)
        self.queue_host.setStyleSheet("background: transparent;")
        self.queue_host_layout = QVBoxLayout(self.queue_host)
        self.queue_host_layout.setContentsMargins(2, 2, 2, 2)
        self.queue_host_layout.setSpacing(8)
        self.empty_queue_lbl = BodyLabel(
            "No batch jobs queued yet.\nSelect documents on the left to make PDFs selectable or create translated copies.",
            self.queue_host,
        )
        self.empty_queue_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_queue_lbl.setWordWrap(True)
        self.queue_host_layout.addWidget(self.empty_queue_lbl)
        self.queue_host_layout.addStretch(1)
        self.queue_scroll.setWidget(self.queue_host)
        q_layout.addWidget(self.queue_scroll, 1)
        layout.addWidget(queue_card, 1)
        self.mode_stack.currentChanged.connect(self._change_mode)

        self.refresh_sources()

    def _pipeline_hint(self) -> None:
        if self.mode_stack.currentIndex() == 0:
            hint = "OCR only. To run both tasks, mark a PDF for OCR and translation and choose Translated Copy."
        elif self.mode_stack.pipeline_chk.isChecked():
            hint = "PDFs marked for both tasks run OCR first, then translate automatically."
        else:
            hint = "Translation only. Enable Run OCR first below to process scanned PDFs."
        self.pipeline_hint.setText(hint)

    def _change_mode(self) -> None:
        self._pipeline_hint()
        self._checked_keys.clear()
        self._doc_page = 0
        self.refresh_sources()

    def refresh_sources(self) -> None:
        """Reload library books and available OCR/Translation engines."""
        books = self.store.list_books()
        self._books_by_id = {b.id: b for b in books}

        entries: list[dict[str, str]] = []
        valid_keys: set[str] = set()
        ocr = self.mode_stack.currentIndex() == 0
        mode = "ocr_pdf" if ocr else "translate_book"
        busy = {
            card.spec.book_id for card in self._job_cards.values()
            if (card.spec.mode == mode or card.spec.ocr_first or (not ocr and card.spec.mode == "ocr_pdf"))
            and card._status in {"queued", "running"}
        }
        for book in books:
            pending = book.needs_ocr and book.format == "pdf" if ocr else book.needs_translation
            if not pending or book.id in busy:
                continue
            valid_keys.add(book.id)
            unit_lbl = "pg" if book.format == "pdf" else "ch"
            pair = language_pair(book.source_lang, book.target_langs, self.controller.settings)
            sub_parts = [
                p
                for p in (
                    escape(book.display_author or ""),
                    f"{book.total_units} {unit_lbl}",
                    pair,
                )
                if p
            ]
            tip = (
                f"{book.display_title}\nOriginal: {book.title}"
                if book.translated_title.strip()
                else book.title
            )
            hay = " ".join(
                (
                    book.title,
                    book.translated_title,
                    book.author,
                    book.translated_author,
                    book.source_lang,
                    *book.target_langs,
                    language_name(book.source_lang),
                    *(language_name(code) for code in book.target_langs),
                    *book.tags,
                )
            )
            entries.append(
                {
                    "key": book.id,
                    "fmt": book.format,
                    "badge": book.format.upper(),
                    "title": book.display_title,
                    "subtitle": " · ".join(sub_parts),
                    "tooltip": tip,
                    "search": hay.casefold(),
                }
            )
        self._checked_keys &= valid_keys
        self._all_doc_entries = entries
        self._render_doc_page()

        self.mode_stack.refresh_engines()

    def _filtered_doc_entries(self) -> list[dict[str, str]]:
        query = self.doc_search.text().strip().casefold()
        fmt = str(self.doc_fmt_combo.currentData() or "all")
        return [
            e
            for e in self._all_doc_entries
            if (fmt == "all" or e["fmt"] == fmt) and (not query or query in e["search"])
        ]

    def _on_doc_filter_changed(self) -> None:
        self._doc_page = 0
        self._render_doc_page()

    def _step_doc_page(self, delta: int) -> None:
        self._doc_page = max(0, self._doc_page + delta)
        self._render_doc_page()

    def _on_doc_row_toggled(self, key: str, checked: bool) -> None:
        if checked:
            self._checked_keys.add(key)
        else:
            self._checked_keys.discard(key)
        self._update_selected_count_badge()

    def _update_selected_count_badge(self) -> None:
        count = len(self._checked_keys)
        self.selected_count_lbl.setText(f"{count} selected")

    def _select_current_doc_page(self) -> None:
        for row in self._doc_rows:
            row.setChecked(True)
            self._checked_keys.add(row.key)
        self._update_selected_count_badge()

    def _clear_all_doc_selections(self) -> None:
        self._checked_keys.clear()
        for row in self._doc_rows:
            row.setChecked(False)
        self._update_selected_count_badge()

    def _render_doc_page(self) -> None:
        filtered = self._filtered_doc_entries()
        total_docs = len(filtered)
        total_pages = max(
            1, (total_docs + self._doc_page_size - 1) // self._doc_page_size
        )
        self._doc_page = max(0, min(total_pages - 1, self._doc_page))
        start = self._doc_page * self._doc_page_size
        page_entries = filtered[start : start + self._doc_page_size]

        self._doc_rows.clear()
        while self.book_list_layout.count():
            item = self.book_list_layout.takeAt(0)
            if item is not None and (w := item.widget()) is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        if not page_entries:
            msg = (
                "No documents match your filter."
                if self._all_doc_entries
                else "No pending documents. Mark books for this task during import or in Edit Details & Tags."
            )
            empty_lbl = CaptionLabel(msg, self.book_list_host)
            empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty_lbl.setWordWrap(True)
            self.book_list_layout.addWidget(empty_lbl)
        else:
            for entry in page_entries:
                row = _SelectableDocRow(
                    entry["key"],
                    entry["badge"],
                    entry["title"],
                    entry["subtitle"],
                    entry["tooltip"],
                    entry["key"] in self._checked_keys,
                    self.book_list_host,
                )
                row.toggled.connect(self._on_doc_row_toggled)
                self._doc_rows.append(row)
                self.book_list_layout.addWidget(row)
        self.book_list_layout.addStretch(1)

        self.doc_page_lbl.setText(
            f"Page {self._doc_page + 1} / {total_pages} · {total_docs} docs"
        )
        self.prev_doc_page_btn.setEnabled(self._doc_page > 0)
        self.next_doc_page_btn.setEnabled(self._doc_page + 1 < total_pages)
        self._update_selected_count_badge()

    def queue_translation_for_book(
        self,
        book_id: str,
        *,
        target_lang: str = "",
        source_lang: str = "",
        engine: str = "",
    ) -> None:
        book = self.store.get_book(book_id)
        if book is None:
            return
        spec = BatchJobSpec(
            id=uuid4().hex,
            mode="translate_book",
            book_id=book.id,
            title=book.title,
            ocr_first=book.format == "pdf" and book.needs_ocr,
            ocr_lang=book.source_lang or "auto",
            ocr_engine=self.mode_stack.ocr_engine_combo.currentText() or "Tesseract",
            source_lang=source_lang or book.source_lang or "auto",
            target_lang=target_lang
            or str(self.controller.settings.get("targetLang", "en")),
            translation_engine=engine
            or self.controller.preferred_translation_backend_name(),
            reflow_mode=str(self.controller.settings.get("reader_reflow_mode", "auto")),
            strip_headers_footers=bool(
                self.controller.settings.get("reader_strip_headers_footers", True)
            ),
            cross_page_merge=bool(
                self.controller.settings.get("reader_cross_page_merge", False)
            ),
            use_glossary=True,
            skip_cached=True,
            export_format="auto_translated",
        )
        self._add_job(spec)

    def _enqueue_selected(self) -> None:
        self.refresh_sources()
        selected = [self._books_by_id[key] for key in self._checked_keys]
        if not selected:
            self.status_message.emit("Select at least one document before adding to the queue.")
            return
        for book in selected:
            self._add_job(self.mode_stack.build_spec(book))
        self.refresh_sources()
        self.status_message.emit(f"Queued {len(selected)} batch job(s).")

    def reprocess(self, book: ReaderBook) -> bool:
        dlg = ReprocessDialog(book, self.controller, self.window())
        try:
            if not dlg.exec():
                return False
            self._add_job(dlg.options.build_spec(book))
            return True
        finally:
            dlg.deleteLater()

    def _add_job(self, spec: BatchJobSpec) -> None:
        self.empty_queue_lbl.hide()
        card = _BatchJobCard(spec, self.queue_host)
        card.cancel_requested.connect(self._cancel_job)
        card.resume_requested.connect(self._resume_job)
        self._job_cards[spec.id] = card
        self.queue_host_layout.insertWidget(
            max(0, self.queue_host_layout.count() - 1), card
        )
        self._queue.append(spec)
        self._pump_queue()

    def _resume_job(self, old_spec: object) -> None:
        if not isinstance(old_spec, BatchJobSpec):
            return
        if old := self._job_cards.get(old_spec.id):
            old.resume_btn.hide()
        resumed = replace(old_spec, id=uuid4().hex)
        self._add_job(resumed)
        self.refresh_sources()

    def _pump_queue(self) -> None:
        if self._active_worker is not None or not self._queue:
            return
        spec = self._queue.pop(0)
        card = self._job_cards.get(spec.id)
        if card is not None and card._status == "cancelled":
            self._pump_queue()
            return
        if card is not None:
            card.mark_running()

        worker = _BatchWorker(
            spec,
            lambda cancel, progress, notify: self._execute_spec(spec, cancel, progress, notify),
        )
        worker.signals.progress.connect(self._on_worker_progress)
        worker.signals.unit_saved.connect(self.book_progress_updated.emit)
        worker.signals.finished.connect(self._on_worker_finished)
        self._active_worker = worker
        pool = QThreadPool.globalInstance()
        if pool is not None:
            pool.start(worker)
        else:
            worker.run()

    def _execute_spec(
        self,
        spec: BatchJobSpec,
        cancel: threading.Event,
        on_progress: Callable[[int, int, str], None],
        on_unit_saved: Callable[[str, str, int], None] | None = None,
    ) -> dict[str, Any]:
        book = self.store.get_book(spec.book_id) if spec.book_id else None
        if book is None:
            raise ValueError("Target document is no longer available.")

        if spec.ocr_first and spec.mode == "translate_book" and book.needs_ocr:
            on_progress(0, 1, "Preparing searchable PDF…")
            ocr = replace(spec, mode="ocr_pdf", ocr_first=False, attach_to_book=True, output_path="")
            self._execute_spec(ocr, cancel, on_progress)
            self.store.complete_processing(book.id, "ocr_pdf")
            if cancel.is_set():
                raise InterruptedError("OCR complete. Resume to translate.")
            book = self.store.get_book(spec.book_id)
            if not book or not Path(book.ocr_pdf_path).is_file():
                raise ValueError("Searchable PDF unavailable.")

        if spec.mode == "ocr_pdf":
            src_pdf = Path(book.file_path)
            if not src_pdf.is_file():
                raise FileNotFoundError(f"Original PDF missing: {src_pdf}")
            root = resolve_reader_root(self.controller.settings)
            out_pdf = (
                Path(spec.output_path)
                if spec.output_path
                else (root / "outputs" / book.id / f"{src_pdf.stem}_searchable.pdf")
            )
            use_native = spec.use_tesseract_native and spec.ocr_engine == "Tesseract"
            overrides = self.controller.ocr_language_overrides(spec.ocr_engine)
            summary = make_pdf_searchable(
                src_pdf,
                out_pdf,
                recognize_blocks_fn=lambda img: self.controller.ocr.recognize_blocks_sync(
                    img,
                    spec.ocr_lang,
                    ocr_engine=spec.ocr_engine,
                    overrides=overrides,
                    cancel=cancel,
                ),
                tesseract_pdf_fn=(
                    (
                        lambda img: self.controller.ocr.tesseract_searchable_pdf_page(
                            img, spec.ocr_lang, overrides=overrides
                        )
                    )
                    if use_native
                    else None
                ),
                dpi=spec.dpi,
                skip_selectable=spec.skip_selectable,
                cancel_event=cancel,
                on_progress=on_progress,
            )
            if not out_pdf.is_file():
                raise ValueError("No searchable PDF was created.")
            latest = self.store.get_book(book.id)
            if latest is not None:
                updated = replace(latest, ocr_output_path=str(out_pdf))
                if spec.attach_to_book:
                    updated = replace(updated, ocr_pdf_path=str(out_pdf), has_selectable_text=True)
                self.store.upsert_book(updated)
            return {**summary, "book_id": book.id, "output_path": str(out_pdf)}

        # mode == "translate_book"
        backend = self.controller._backends.get(spec.translation_engine)
        if backend is None:
            fallback = self.controller.preferred_translation_backend_name()
            backend = self.controller._backends.get(fallback)
        if backend is None:
            raise RuntimeError(
                "No translation backend is ready. Configure an engine in Settings."
            )

        self.controller.ensure_backend_ready(backend.name)

        def _translate(text: str, src: str, dst: str) -> str:
            return str(backend.translate(text, src, dst) or "")

        if spec.translate_metadata and not cancel.is_set():
            try:
                tr_title = (
                    _translate(book.title, spec.source_lang, spec.target_lang).strip()
                    if book.title.strip() and not book.translated_title.strip()
                    else book.translated_title
                )
                tr_author = (
                    _translate(book.author, spec.source_lang, spec.target_lang).strip()
                    if book.author.strip() and not book.translated_author.strip()
                    else book.translated_author
                )
                if (
                    tr_title != book.translated_title
                    or tr_author != book.translated_author
                ):
                    book = self.store.upsert_book(
                        replace(
                            book, translated_title=tr_title, translated_author=tr_author
                        )
                    )
                existing_toc = self.store.load_translated_toc(book.id, spec.target_lang)
                with DocumentReader(book) as doc:
                    titles = [e.title for e in doc.toc()]
                missing_titles = [
                    t for t in titles if t.strip() and t.strip() not in existing_toc
                ]
                if missing_titles:
                    glossary = (
                        self.store.list_glossary(book.id) if spec.use_glossary else []
                    )
                    toc_map = translate_toc_titles(
                        missing_titles,
                        translate_fn=_translate,
                        source_lang=spec.source_lang,
                        target_lang=spec.target_lang,
                        glossary=glossary,
                        cancel_event=cancel,
                    )
                    if toc_map:
                        self.store.save_translated_toc(
                            book.id, spec.target_lang, toc_map
                        )
            except Exception:
                pass

        summary = translate_book_units(
            book,
            self.store,
            translate_fn=_translate,
            source_lang=spec.source_lang,
            target_lang=spec.target_lang,
            engine_name=backend.name,
            reflow_mode=spec.reflow_mode,
            strip_headers_footers=spec.strip_headers_footers,
            cross_page_merge=spec.cross_page_merge,
            use_glossary=spec.use_glossary,
            skip_cached=spec.skip_cached,
            protect_edits=spec.protect_edits,
            resume_from=spec.resume_from,
            cancel_event=cancel,
            on_progress=on_progress,
            on_unit_saved=(lambda i: on_unit_saved(book.id, spec.target_lang, i)) if on_unit_saved else None,
        )

        export_fmt = spec.export_format
        if export_fmt in {"auto_translated", "none", ""}:
            export_fmt = f"translated_{book.format}"
        elif export_fmt == "auto_bilingual":
            export_fmt = f"bilingual_{book.format}"

        export_path_str = ""
        if not cancel.is_set():
            on_progress(
                summary["total"],
                summary["total"],
                "Writing translated file to Reader folder…",
            )
            out_dir = (
                resolve_reader_root(self.controller.settings) / "outputs" / book.id
            )
            safe_stem = (
                "".join(
                    c if c.isalnum() or c in {"-", "_"} else "_" for c in book.title
                ).strip("_")
                or "book"
            )
            bilingual = export_fmt.startswith("bilingual")
            if export_fmt.endswith("_epub"):
                ext_out = (
                    out_dir
                    / f"{safe_stem}_{spec.target_lang}{'_bilingual' if bilingual else ''}.epub"
                )
                export_translated_epub(
                    book,
                    self.store,
                    ext_out,
                    target_lang=spec.target_lang,
                    bilingual=bilingual,
                )
            else:
                ext_out = (
                    out_dir
                    / f"{safe_stem}_{spec.target_lang}{'_bilingual' if bilingual else ''}.pdf"
                )
                export_translated_pdf(
                    book,
                    self.store,
                    ext_out,
                    target_lang=spec.target_lang,
                    bilingual=bilingual,
                )
            export_path_str = str(ext_out)
            latest = self.store.get_book(book.id) or book
            self.store.upsert_book(
                replace(latest, translated_copy_path=export_path_str)
            )

        return {
            **summary,
            "book_id": book.id,
            "target_lang": spec.target_lang,
            "output_path": export_path_str,
        }

    @pyqtSlot(str, int, int, str)
    def _on_worker_progress(
        self, job_id: str, current: int, total: int, stage: str
    ) -> None:
        if card := self._job_cards.get(job_id):
            card.update_progress(current, total, stage)

    @pyqtSlot(str, str, str, object)
    def _on_worker_finished(
        self, job_id: str, status: str, error_msg: str, summary_obj: object
    ) -> None:
        prev_worker = self._active_worker
        self._active_worker = None
        summary = summary_obj if isinstance(summary_obj, dict) else {}
        card = self._job_cards.get(job_id)
        if card is not None:
            if prev_worker is not None:
                card.spec = prev_worker.spec
            if status == "completed":
                out_path = str(summary.get("output_path") or "")
                msg = (
                    f"Saved → {Path(out_path).name}"
                    if out_path
                    else "Completed."
                )
                card.mark_finished("completed", msg)
            else:
                card.mark_finished(status, error_msg)
        spec_ref = card.spec if card is not None else (prev_worker.spec if prev_worker is not None else None)
        bid = str(summary.get("book_id") or (spec_ref.book_id if spec_ref is not None else ""))
        tlang = str(summary.get("target_lang") or (spec_ref.target_lang if spec_ref is not None else ""))
        if bid:
            if status == "completed" and spec_ref is not None:
                self.store.complete_processing(bid, spec_ref.mode)
            self.refresh_sources()
            self.book_updated.emit(bid)
            if spec_ref is None or spec_ref.mode == "translate_book":
                self.book_translated.emit(bid, tlang, status)
        self._pump_queue()

    def _cancel_job(self, job_id: str) -> None:
        if self._active_worker is not None and self._active_worker.spec.id == job_id:
            self._active_worker.cancel_event.set()
            if card := self._job_cards.get(job_id):
                card.stage_lbl.setText("Cancelling after current page…")
            return
        self._queue = [s for s in self._queue if s.id != job_id]
        if card := self._job_cards.get(job_id):
            card.mark_finished("cancelled", "Removed from queue.")
        self.refresh_sources()

    def cancel_all_jobs(self) -> None:
        for spec in list(self._queue):
            if card := self._job_cards.get(spec.id):
                card.mark_finished("cancelled", "Cancelled.")
        self._queue.clear()
        if self._active_worker is not None:
            self._active_worker.cancel_event.set()
        self.refresh_sources()

    def _clear_finished(self) -> None:
        for jid, card in list(self._job_cards.items()):
            if card._status in {"completed", "cancelled", "failed"}:
                self._job_cards.pop(jid, None)
                self.queue_host_layout.removeWidget(card)
                card.hide()
                card.setParent(None)
                card.deleteLater()
        if not self._job_cards:
            self.empty_queue_lbl.show()

    def shutdown(self) -> None:
        self.cancel_all_jobs()
