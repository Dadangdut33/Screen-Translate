"""Dialogs for importing books, editing metadata, managing per-book glossaries, and paragraph fixes."""

from __future__ import annotations

import csv
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QObject, QRunnable, Qt, QThreadPool, pyqtSignal, pyqtSlot
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QListWidgetItem,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CaptionLabel,
    CheckBox,
    ComboBox,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    ListWidget,
    PrimaryPushButton,
    PushButton,
    SegmentedWidget,
    SimpleCardWidget,
    SubtitleLabel,
    TableWidget,
    TextEdit,
)

from screen_translate.core.reader.models import (
    BOOK_STATUS_LABELS,
    BOOK_STATUSES,
    GlossaryEntry,
    ReaderBlock,
    ReaderBook,
    ReaderCategory,
    TOCEntry,
    TranslatedBlockItem,
    toc_title_keys,
)
from screen_translate.core.reader.store import ReaderStore
from screen_translate.core.reader.translator import (
    apply_spacing_mode,
    sentence_edit_ranges,
    split_sentences,
    translate_unit_blocks,
)
from screen_translate.ui.pages.reader_action_dialog import ReaderActionDialog, section_heading
from screen_translate.ui.pages.reader_languages import (
    SOURCE_CODES,
    TARGET_CODES,
    ReaderLanguageCombo,
    SourceLanguageField,
    language_name,
    reader_flag,
)
from screen_translate.ui.theme.style_sheet import StyleSheet
from screen_translate.ui.theme.utils import load_icon
from screen_translate.ui.widgets.icons import load_primary_qta_icon, load_qta_icon


class _DialogTaskSignals(QObject):
    finished = pyqtSignal(object, str)


class _DialogTask(QRunnable):
    def __init__(self, work: Callable[[], Any]) -> None:
        super().__init__()
        self.work = work
        self.signals = _DialogTaskSignals()
        self.setAutoDelete(False)

    @pyqtSlot()
    def run(self) -> None:
        try:
            res = self.work()
        except Exception as exc:
            self.signals.finished.emit(None, str(exc) or type(exc).__name__)
        else:
            self.signals.finished.emit(res, "")


class ImportBooksDialog(ReaderActionDialog):
    """Review detected metadata for one or more documents before committing files."""

    def __init__(
        self, books: list[ReaderBook], categories: list[ReaderCategory], default_mode: str, parent: QWidget,
        *, settings: Any = None,
    ) -> None:
        multiple = len(books) > 1
        super().__init__(
            "Import documents" if multiple else "Import document",
            "Select a file to review its details and choose tasks for Batch Process." if multiple
            else "Review the book details and choose tasks for Batch Process.",
            f"Import {len(books)} files" if multiple else "Import",
            "mdi6.book-plus-outline", parent,
        )
        self.books = list(books)
        self._index = -1
        self.files = ListWidget(self)
        self.files.setAccessibleName("Documents to import")
        self.files.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.files.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        for book in books:
            item = QListWidgetItem(Path(book.file_path).name)
            item.setToolTip(book.file_path)
            self.files.addItem(item)
        if multiple:
            self.sidebar.addLayout(section_heading(f"Files ({len(books)})", "mdi6.file-multiple-outline", self))
            self.files.setMinimumHeight(122)
            self.sidebar.addWidget(self.files, 1)
        else:
            self.files.hide()
            filename = CaptionLabel(Path(books[0].file_path).name, self)
            filename.setTextFormat(Qt.TextFormat.PlainText)
            filename.setToolTip(books[0].file_path)
            filename.setWordWrap(True)
            filename.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.sidebar.addWidget(filename)
            self.sidebar.addStretch()

        details = SimpleCardWidget(self)
        fields = QGridLayout(details)
        fields.setContentsMargins(16, 14, 16, 16)
        fields.setHorizontalSpacing(12)
        fields.setVerticalSpacing(6)
        fields.setColumnStretch(0, 1)
        fields.setColumnStretch(1, 1)
        fields.addLayout(section_heading("Book details", "mdi6.book-edit-outline", details), 0, 0, 1, 2)
        self.title_edit = LineEdit(details)
        self.title_edit.textEdited.connect(self.set_preview_title)
        self.author_edit = LineEdit(details)
        self.author_edit.setPlaceholderText("Add an author")
        self.source_lang_edit = SourceLanguageField(details, settings or {})
        self.tags_edit = LineEdit(details)
        self.tags_edit.setPlaceholderText("Separate tags with commas")
        self.category_combo = ComboBox(details)
        self.category_combo.addItem("Uncategorized", userData="")
        for cat in categories:
            self.category_combo.addItem(cat.name, userData=cat.id)
        for row, col, span, name, field in (
            (1, 0, 2, "Title", self.title_edit),
            (3, 0, 1, "Author", self.author_edit),
            (3, 1, 1, "Source language", self.source_lang_edit),
            (5, 0, 1, "Category", self.category_combo),
            (5, 1, 1, "Tags", self.tags_edit),
        ):
            field.setAccessibleName(name)
            label = CaptionLabel(name, details)
            label.setBuddy(field)
            fields.addWidget(label, row, col, 1, span)
            fields.addWidget(field, row + 1, col, 1, span)
        self.content.addWidget(details)

        tasks = SimpleCardWidget(self)
        processing = QVBoxLayout(tasks)
        processing.setContentsMargins(16, 12, 16, 14)
        processing.setSpacing(10)
        heading = section_heading("Batch tasks", "mdi6.playlist-check", tasks)
        if multiple:
            apply_all = PushButton(load_qta_icon("mdi6.content-copy"), "Apply language and tasks to all", tasks)
            apply_all.setAutoDefault(False)
            apply_all.clicked.connect(self._apply_all)
            heading.addWidget(apply_all)
        processing.addLayout(heading)
        checks = QHBoxLayout()
        self.ocr_chk = CheckBox("Make PDF searchable (OCR)", tasks)
        self.translation_chk = CheckBox("Translate document", tasks)
        checks.addWidget(self.ocr_chk, 1)
        checks.addWidget(self.translation_chk, 1)
        processing.addLayout(checks)
        self.content.addWidget(tasks)

        storage = SimpleCardWidget(self)
        storage_layout = QVBoxLayout(storage)
        storage_layout.setContentsMargins(16, 12, 16, 14)
        storage_layout.addLayout(section_heading("File storage", "mdi6.folder-outline", storage))
        choices = QHBoxLayout()
        choices.setSpacing(14)
        self.mode_combo = ComboBox(storage)
        self.mode_combo.setAccessibleName("File storage")
        for mode, label_text in (("link", "Link originals"), ("copy", "Copy into library"),
                                 ("move", "Move into library")):
            self.mode_combo.addItem(label_text, userData=mode)
        self.mode_combo.setCurrentIndex(max(0, self.mode_combo.findData(default_mode)))
        choices.addWidget(self.mode_combo, 1)
        self.remember_choice = CheckBox("Remember choice", storage)
        choices.addWidget(self.remember_choice)
        storage_layout.addLayout(choices)
        self.content.addWidget(storage)
        self.content.addStretch()
        self.mode_combo.currentIndexChanged.connect(self._describe_storage)
        self._describe_storage()
        for index in range(len(self.books)):
            self._update_file_label(index)
        self.files.currentRowChanged.connect(self._select)
        self.files.setCurrentRow(0)
        self.translation_chk.clicked.connect(self._save)
        self.ocr_chk.clicked.connect(self._save)
        self.source_lang_edit.editingFinished.connect(self._save)
        self.source_lang_edit.activated.connect(self._save)
        self.resize(self.width(), min(self.height(), 604 if multiple else 582))
        self.title_edit.setFocus()

    def _describe_storage(self) -> None:
        self.note.setText({
            "link": "Linked files stay in their current location.",
            "copy": "A copy goes into your library. Originals stay where they are.",
            "move": "Original files will move from their current location into your library.",
        }[self.selected_mode()])

    def selected_mode(self) -> str:
        return str(self.mode_combo.currentData())

    def _update_file_label(self, index: int) -> None:
        book = self.books[index]
        tasks = [name for name, needed in (("OCR", book.needs_ocr), ("Translate", book.needs_translation)) if needed]
        item = self.files.item(index)
        if item is not None:
            item.setIcon(reader_flag(book.source_lang, self.source_lang_edit.settings))
            summary = "  ·  ".join([language_name(book.source_lang), *tasks])
            item.setText(f"{Path(book.file_path).name}\n{summary}")

    def _save(self) -> None:
        if self._index < 0:
            return
        book = self.books[self._index]
        self.books[self._index] = replace(
            book, title=self.title_edit.text().strip() or book.title, author=self.author_edit.text().strip(),
            source_lang=self.source_lang_edit.code(),
            tags=tuple(dict.fromkeys(self.tags_edit.text().replace(",", " ").split())),
            category_id=self.category_combo.currentData() or None,
            needs_ocr=book.format == "pdf" and self.ocr_chk.isChecked(),
            needs_translation=self.translation_chk.isChecked(),
        )

        self._update_file_label(self._index)

    def _select(self, index: int) -> None:
        self._save()
        self._index = index
        if index < 0:
            return
        book = self.books[index]
        self.preview_book(book, compact=len(self.books) > 1)
        self.title_edit.setText(book.title)
        self.author_edit.setText(book.author)
        self.source_lang_edit.select_code(book.source_lang)
        self.category_combo.setCurrentIndex(max(0, self.category_combo.findData(book.category_id or "")))
        self.tags_edit.setText(", ".join(book.tags))
        self.ocr_chk.setEnabled(book.format == "pdf")
        self.ocr_chk.setChecked(book.needs_ocr)
        self.translation_chk.setChecked(book.needs_translation)

    def _apply_all(self) -> None:
        self._save()
        current = self.books[self._index]
        self.books = [
            replace(b, source_lang=current.source_lang, needs_translation=current.needs_translation,
                    needs_ocr=current.needs_ocr if b.format == current.format else b.needs_ocr)
            for b in self.books
        ]
        for index in range(len(self.books)):
            self._update_file_label(index)

    def accept(self) -> None:
        self._save()
        super().accept()


class ExportBookDialog(QDialog):
    """Choose an existing output or render the latest saved translation."""

    def __init__(self, book: ReaderBook, outputs: list[Path], langs: list[str], parent: QWidget, *, settings: Any = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Export copy")
        StyleSheet.AUXILIARY_WINDOW.apply(self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)
        heading = SubtitleLabel(book.display_title, self)
        heading.setTextFormat(Qt.TextFormat.PlainText)
        heading.setWordWrap(True)
        layout.addWidget(heading)
        self.source = ComboBox(self)
        for path in outputs:
            self.source.addItem(f"Processed · {path.name}", userData=str(path))
        for lang in langs:
            self.source.addItem(
                f"Latest saved translation · {language_name(lang)}", icon=reader_flag(lang, settings or {}), userData=""
            )
        self.source.addItem(f"Original · {Path(book.file_path).name}", userData=book.file_path)
        layout.addWidget(self.source)
        self._langs = langs
        self._output_count = len(outputs)
        self.format_combo = ComboBox(self)
        for fmt in ("pdf", "epub"):
            self.format_combo.addItem(fmt.upper(), userData=fmt)
        self.format_combo.setCurrentIndex(1 if book.format == "epub" else 0)
        layout.addWidget(self.format_combo)
        self.bilingual = CheckBox("Include original text alongside the translation", self)
        layout.addWidget(self.bilingual)
        self.hint = CaptionLabel("Uses saved edits. Untranslated sections keep the original text.", self)
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        self.source.currentIndexChanged.connect(self._update_controls)
        self._update_controls()
        buttons = QHBoxLayout()
        buttons.addStretch()
        cancel = PushButton("Cancel", self)
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        save = PrimaryPushButton("Choose destination…", self)
        save.clicked.connect(self.accept)
        buttons.addWidget(save)
        layout.addLayout(buttons)
        self.setMinimumWidth(440)

    def _update_controls(self) -> None:
        self.source.setIcon(self.source.itemIcon(self.source.currentIndex()))
        for widget in (self.format_combo, self.bilingual, self.hint):
            widget.setVisible(not self.source.currentData())

    def selection(self) -> tuple[Path | None, str, str, bool]:
        if path := self.source.currentData():
            src = Path(path)
            return src, "", src.suffix[1:].lower(), False
        lang = self._langs[self.source.currentIndex() - self._output_count]
        return None, lang, str(self.format_combo.currentData()), self.bilingual.isChecked()


class BookMetadataDialog(QDialog):
    """Edit title, author, translated metadata, category, reading status, origin language, and tags."""

    def __init__(
        self,
        book: ReaderBook,
        categories: list[ReaderCategory],
        parent: QWidget,
        *,
        controller: Any | None = None,
    ) -> None:
        super().__init__(parent)
        self.book = book
        self.controller = controller
        self._tasks: set[_DialogTask] = set()
        self.setWindowTitle("Book Details & Tags")
        if not (icon := load_icon()).isNull():
            self.setWindowIcon(icon)
        self.setMinimumSize(490, 480)
        StyleSheet.AUXILIARY_WINDOW.apply(self)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 18, 20, 18)
        outer.setSpacing(12)
        outer.addWidget(SubtitleLabel("Edit Document Metadata", self))

        form = QFormLayout()
        form.setSpacing(10)
        self.title_edit = LineEdit(self)
        self.title_edit.setText(book.title)
        form.addRow("Title", self.title_edit)

        self.translated_title_edit = LineEdit(self)
        self.translated_title_edit.setPlaceholderText("Optional translated title…")
        self.translated_title_edit.setText(book.translated_title)
        form.addRow("Translated Title", self.translated_title_edit)

        self.author_edit = LineEdit(self)
        self.author_edit.setText(book.author)
        form.addRow("Author", self.author_edit)

        self.translated_author_edit = LineEdit(self)
        self.translated_author_edit.setPlaceholderText("Optional translated author…")
        self.translated_author_edit.setText(book.translated_author)
        form.addRow("Translated Author", self.translated_author_edit)

        self.category_combo = ComboBox(self)
        self.category_combo.addItem("Uncategorized", userData="")
        for cat in categories:
            self.category_combo.addItem(cat.name, userData=cat.id)
        if book.category_id:
            idx = self.category_combo.findData(book.category_id)
            if idx >= 0:
                self.category_combo.setCurrentIndex(idx)
        form.addRow("Category", self.category_combo)

        self.status_combo = ComboBox(self)
        for st in BOOK_STATUSES:
            self.status_combo.addItem(BOOK_STATUS_LABELS[st], userData=st)
        idx_st = self.status_combo.findData(book.status)
        if idx_st >= 0:
            self.status_combo.setCurrentIndex(idx_st)
        form.addRow("Status", self.status_combo)

        self.source_lang_edit = SourceLanguageField(self, controller.settings if controller is not None else {})
        self.source_lang_edit.select_code(book.source_lang)
        form.addRow("Source language", self.source_lang_edit)
        self.ocr_chk = CheckBox("OCR", self)
        self.ocr_chk.setChecked(book.needs_ocr)
        self.translation_chk = CheckBox("Translation", self)
        self.translation_chk.setChecked(book.needs_translation)
        tasks = QHBoxLayout()
        if book.format == "pdf":
            tasks.addWidget(self.ocr_chk)
        else:
            self.ocr_chk.hide()
        tasks.addWidget(self.translation_chk)
        form.addRow("Batch processing", tasks)

        self.tags_edit = LineEdit(self)
        self.tags_edit.setPlaceholderText("Comma or space separated tags (e.g. fantasy, jlpt-n2)")
        self.tags_edit.setText(", ".join(book.tags))
        form.addRow("Tags", self.tags_edit)

        self.favorite_chk = CheckBox("Mark as favorite", self)
        self.favorite_chk.setChecked(book.is_favorite)
        form.addRow("", self.favorite_chk)
        outer.addLayout(form, 1)

        buttons = QHBoxLayout()
        if self.controller is not None:
            self.translate_meta_btn = PushButton(load_qta_icon("mdi6.translate"), "Translate Title & Author", self)
            self.translate_meta_btn.clicked.connect(self._translate_metadata)
            buttons.addWidget(self.translate_meta_btn)
        buttons.addStretch(1)
        cancel_btn = PushButton("Cancel", self)
        cancel_btn.clicked.connect(self.reject)
        buttons.addWidget(cancel_btn)
        save_btn = PrimaryPushButton("Save", self)
        save_btn.clicked.connect(self.accept)
        buttons.addWidget(save_btn)
        outer.addLayout(buttons)

    def _translate_metadata(self) -> None:
        if self.controller is None or not hasattr(self, "translate_meta_btn"):
            return
        title_src = self.title_edit.text().strip()
        author_src = self.author_edit.text().strip()
        if not title_src and not author_src:
            return
        engine_name = self.controller.preferred_translation_backend_name()
        backend = self.controller._backends.get(engine_name)
        if backend is None:
            return
        self.controller.ensure_backend_ready(backend.name)
        src_lang = self.source_lang_edit.code()
        dst_lang = str(self.controller.settings.get("targetLang", "en") or "en")

        self.translate_meta_btn.setEnabled(False)
        self.translate_meta_btn.setText("Translating…")

        def work() -> tuple[str, str]:
            tr_title = str(backend.translate(title_src, src_lang, dst_lang) or "").strip() if title_src else ""
            tr_author = str(backend.translate(author_src, src_lang, dst_lang) or "").strip() if author_src else ""
            return tr_title, tr_author

        task = _DialogTask(work)

        def done(res: object, err: str) -> None:
            self._tasks.discard(task)
            self.translate_meta_btn.setEnabled(True)
            self.translate_meta_btn.setText("Translate Title & Author")
            if not err and isinstance(res, tuple) and len(res) == 2:
                tr_t, tr_a = res
                if tr_t:
                    self.translated_title_edit.setText(str(tr_t))
                if tr_a:
                    self.translated_author_edit.setText(str(tr_a))

        task.signals.finished.connect(done)
        self._tasks.add(task)
        pool = QThreadPool.globalInstance()
        if pool is not None:
            pool.start(task)
        else:
            task.run()

    def updated_book(self, latest: ReaderBook | None = None) -> ReaderBook:
        raw_tags = self.tags_edit.text().replace(",", " ").split()
        tags = tuple(dict.fromkeys(t.strip() for t in raw_tags if t.strip()))
        cat_data = str(self.category_combo.currentData() or "").strip() or None
        status_val = str(self.status_combo.currentData() or self.book.status)
        current = latest or self.book
        return ReaderBook(
            **{
                **current.__dict__,
                "title": self.title_edit.text().strip() or self.book.title,
                "author": self.author_edit.text().strip(),
                "translated_title": self.translated_title_edit.text().strip(),
                "translated_author": self.translated_author_edit.text().strip(),
                "category_id": cat_data,
                "tags": tags,
                "status": status_val,
                "source_lang": self.source_lang_edit.code(),
                "is_favorite": self.favorite_chk.isChecked(),
                "needs_ocr": (
                    current.needs_ocr if self.ocr_chk.isChecked() == self.book.needs_ocr else self.ocr_chk.isChecked()
                ),
                "needs_translation": (
                    current.needs_translation if self.translation_chk.isChecked() == self.book.needs_translation
                    else self.translation_chk.isChecked()
                ),
            }
        )


class GlossaryDialog(QDialog):
    """Per-book character & terminology lock manager."""

    def __init__(self, book: ReaderBook, store: ReaderStore, parent: QWidget) -> None:
        super().__init__(parent)
        self.book = book
        self.store = store
        self._entries: list[GlossaryEntry] = []

        self.setWindowTitle(f"Glossary — {book.title}")
        if not (icon := load_icon()).isNull():
            self.setWindowIcon(icon)
        self.setMinimumSize(620, 440)
        StyleSheet.AUXILIARY_WINDOW.apply(self)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 16)
        outer.setSpacing(10)
        outer.addWidget(SubtitleLabel(f"Per-Book Glossary ({book.title})", self))
        hint = CaptionLabel(
            "Lock character names and recurring terms so translations stay consistent across chapters.",
            self,
        )
        hint.setWordWrap(True)
        outer.addWidget(hint)

        add_row = QHBoxLayout()
        add_row.setSpacing(6)
        self.source_edit = LineEdit(self)
        self.source_edit.setPlaceholderText("Source term (e.g. 黒騎士)")
        add_row.addWidget(self.source_edit, 1)
        self.target_edit = LineEdit(self)
        self.target_edit.setPlaceholderText("Preferred translation (e.g. Black Knight)")
        add_row.addWidget(self.target_edit, 1)
        self.case_chk = CheckBox("Case-sensitive", self)
        add_row.addWidget(self.case_chk)
        self.add_btn = PrimaryPushButton(load_primary_qta_icon("mdi6.plus"), "Add / Update", self)
        self.add_btn.clicked.connect(self._add_term)
        add_row.addWidget(self.add_btn)
        outer.addLayout(add_row)

        self.table = TableWidget(self)
        self.table.setColumnCount(3)
        self.table.setHorizontalHeaderLabels(["Source Term", "Preferred Translation", "Case Sensitive"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        if header := self.table.horizontalHeader():
            header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
            header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
            header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        if vheader := self.table.verticalHeader():
            vheader.hide()
        outer.addWidget(self.table, 1)

        footer = QHBoxLayout()
        self.delete_btn = PushButton("Delete Selected", self)
        self.delete_btn.clicked.connect(self._delete_selected)
        footer.addWidget(self.delete_btn)
        import_csv_btn = PushButton("Import CSV…", self)
        import_csv_btn.clicked.connect(self._import_csv)
        footer.addWidget(import_csv_btn)
        export_csv_btn = PushButton("Export CSV…", self)
        export_csv_btn.clicked.connect(self._export_csv)
        footer.addWidget(export_csv_btn)
        footer.addStretch(1)
        close_btn = PrimaryPushButton("Done", self)
        close_btn.clicked.connect(self.accept)
        footer.addWidget(close_btn)
        outer.addLayout(footer)

        self._reload()

    def _reload(self) -> None:
        self._entries = self.store.list_glossary(self.book.id)
        self.table.setRowCount(len(self._entries))
        for row, entry in enumerate(self._entries):
            self.table.setItem(row, 0, QTableWidgetItem(entry.source_term))
            self.table.setItem(row, 1, QTableWidgetItem(entry.target_term))
            self.table.setItem(row, 2, QTableWidgetItem("Yes" if entry.case_sensitive else "No"))

    def _add_term(self) -> None:
        src = self.source_edit.text().strip()
        dst = self.target_edit.text().strip()
        if not src or not dst:
            return
        self.store.upsert_glossary_entry(
            GlossaryEntry.create(
                self.book.id,
                src,
                dst,
                case_sensitive=self.case_chk.isChecked(),
            )
        )
        self.source_edit.clear()
        self.target_edit.clear()
        self._reload()

    def _delete_selected(self) -> None:
        row = self.table.currentRow()
        if 0 <= row < len(self._entries):
            self.store.delete_glossary_entry(self._entries[row].id)
            self._reload()

    def _import_csv(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(self, "Import Glossary CSV", "", "CSV/TSV (*.csv *.tsv *.txt)")
        if not filename:
            return
        path = Path(filename)
        delim = "\t" if path.suffix.lower() == ".tsv" else ","
        with path.open(encoding="utf-8-sig", newline="") as handle:
            for row in csv.reader(handle, delimiter=delim):
                if len(row) >= 2 and row[0].strip() and row[1].strip():
                    if row[0].strip().casefold() == "source" and row[1].strip().casefold() in {"target", "translation"}:
                        continue
                    self.store.upsert_glossary_entry(
                        GlossaryEntry.create(self.book.id, row[0].strip(), row[1].strip())
                    )
        self._reload()

    def _export_csv(self) -> None:
        filename, _ = QFileDialog.getSaveFileName(self, "Export Glossary CSV", "glossary.csv", "CSV (*.csv)")
        if not filename:
            return
        with Path(filename).open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["source", "target", "case_sensitive"])
            for entry in self._entries:
                writer.writerow([entry.source_term, entry.target_term, "1" if entry.case_sensitive else "0"])


class ParagraphEditDialog(QDialog):
    """Edit a cached paragraph translation manually."""

    def __init__(self, source_text: str, translated_text: str, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("Edit Paragraph Translation")
        if not (icon := load_icon()).isNull():
            self.setWindowIcon(icon)
        self.setMinimumSize(500, 360)
        StyleSheet.AUXILIARY_WINDOW.apply(self)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 16)
        outer.setSpacing(10)
        outer.addWidget(SubtitleLabel("Edit Translated Paragraph", self))

        src_lbl = CaptionLabel(source_text[:280] + ("…" if len(source_text) > 280 else ""), self)
        src_lbl.setWordWrap(True)
        outer.addWidget(src_lbl)

        self.editor = TextEdit(self)
        self.editor.setAcceptRichText(False)
        self.editor.setPlainText(translated_text)
        outer.addWidget(self.editor, 1)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel_btn = PushButton("Cancel", self)
        cancel_btn.clicked.connect(self.reject)
        buttons.addWidget(cancel_btn)
        save_btn = PrimaryPushButton("Save", self)
        save_btn.clicked.connect(self.accept)
        buttons.addWidget(save_btn)
        outer.addLayout(buttons)

        self.editor.setFocus()

    def edited_text(self) -> str:
        return self.editor.toPlainText().strip()


@dataclass(frozen=True)
class ReviewEntry:
    label: str
    original: str
    saved: str


class TranslationReviewDialog(ReaderActionDialog):
    """Review translations as drafts, with no store writes until the caller accepts."""

    def __init__(
        self, entries: list[ReviewEntry], *, controller: Any, store: ReaderStore | None, book: ReaderBook,
        source_lang: str, target_lang: str, parent: QWidget, toc: bool = False, initial_row: int = 0,
        engine: str = "", use_glossary: bool = True,
    ) -> None:
        super().__init__(
            "Edit table of contents" if toc else "Edit translation",
            "Rename headings or translate them again. Page links and the original file stay unchanged." if toc
            else "Edit the selected passages directly or review a new translation before saving.",
            "Save changes", "mdi6.content-save-outline", parent,
        )
        self.entries = entries
        self.drafts = [entry.saved for entry in entries]
        self._controller = controller
        self._store = store
        self._book_id = book.id
        self._src = source_lang
        self._dst = target_lang
        self._glossary = use_glossary
        self._task: _DialogTask | None = None
        self._cancel = threading.Event()
        self._changed: set[int] = set()
        self._empty: set[int] = set()
        self.cover.hide()
        self.book_name.hide()
        self.summary.hide()
        noun = "Headings" if toc else "Passages"
        self.sidebar.addLayout(section_heading(f"{noun} ({len(entries)})", "mdi6.format-list-bulleted", self))
        self.search = LineEdit(self)
        self.search.setPlaceholderText("Find text…")
        self.search.setAccessibleName("Find original or translated text")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        self.search.setVisible(len(entries) > 1)
        self.sidebar.addWidget(self.search)
        self.items = ListWidget(self)
        self.items.setAccessibleName(noun)
        self.items.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.items.setMinimumHeight(150)
        self.sidebar.addWidget(self.items, 1)
        for row in range(len(entries)):
            self.items.addItem(QListWidgetItem())
            self._update_item(row)

        original = SimpleCardWidget(self)
        top = QVBoxLayout(original)
        top.setContentsMargins(16, 12, 16, 14)
        self.position = CaptionLabel("", original)
        heading = section_heading(f"Original · {language_name(source_lang)}", "mdi6.text-box-outline", original)
        self._add_flag(heading, source_lang)
        heading.addWidget(self.position)
        top.addLayout(heading)
        self.source = TextEdit(original)
        self.source.setAccessibleName("Original text")
        self.source.setReadOnly(True)
        self.source.setMinimumHeight(70)
        self.source.setMaximumHeight(94 if toc else 142)
        top.addWidget(self.source)
        self.content.addWidget(original, 1)

        target = SimpleCardWidget(self)
        bottom = QVBoxLayout(target)
        bottom.setContentsMargins(16, 12, 16, 14)
        heading = section_heading(f"Translation · {language_name(target_lang)}", "mdi6.pencil-outline", target)
        self._add_flag(heading, target_lang)
        self.reset_btn = PushButton(load_qta_icon("mdi6.restore"), "Revert", target)
        self.reset_btn.clicked.connect(self._revert)
        heading.addWidget(self.reset_btn)
        bottom.addLayout(heading)
        self.editor = TextEdit(target)
        self.editor.setAccessibleName("Editable translation")
        self.editor.setAcceptRichText(False)
        self.editor.setMinimumHeight(88)
        self.editor.textChanged.connect(self._edited)
        bottom.addWidget(self.editor, 1)
        self.content.addWidget(target, 2)

        actions = SimpleCardWidget(self)
        bar = QVBoxLayout(actions)
        bar.setContentsMargins(16, 12, 16, 14)
        settings = section_heading("Engine", "mdi6.translate", actions)
        self.engine = ComboBox(actions)
        self.engine.setAccessibleName("Translation engine")
        for name in controller.available_backend_names():
            if name and name != "None":
                self.engine.addItem(name)
        self.engine.setCurrentIndex(max(0, self.engine.findText(engine or controller.preferred_translation_backend_name())))
        settings.addWidget(self.engine, 1)
        bar.addLayout(settings)
        buttons = QHBoxLayout()
        self.translate_btn = PushButton(load_qta_icon("mdi6.refresh"), "Re-translate current", actions)
        self.translate_btn.clicked.connect(lambda: self._translate(False))
        self.all_btn = PushButton(load_qta_icon("mdi6.playlist-edit"), "Re-translate all", actions)
        self.all_btn.clicked.connect(lambda: self._translate(True))
        self.all_btn.setVisible(len(entries) > 1)
        buttons.addWidget(self.translate_btn)
        buttons.addWidget(self.all_btn)
        bar.addLayout(buttons)
        self.content.addWidget(actions)
        for button in (self.reset_btn, self.translate_btn, self.all_btn, self.submit):
            button.setAutoDefault(False)
        self.items.currentRowChanged.connect(self._select)
        self.items.setCurrentRow(max(0, min(initial_row, len(entries) - 1)))
        self.editor.setFocus()

    def _add_flag(self, heading: QHBoxLayout, code: str) -> None:
        icon = reader_flag(code, self._controller.settings)
        if not icon.isNull():
            flag = CaptionLabel("", self)
            flag.setPixmap(icon.pixmap(16, 12))
            heading.insertWidget(2, flag)

    def _update_item(self, row: int) -> None:
        entry = self.entries[row]
        item = self.items.item(row)
        if item is not None:
            prefix = "Edited · " if row in self._changed else ""
            text = " ".join((self.drafts[row] or entry.original).split())
            item.setText(f"{prefix}{entry.label}\n{text[:120]}")
            item.setToolTip(entry.original + "\n" + self.drafts[row])

    def _filter(self, text: str) -> None:
        needle = text.strip().casefold()
        for row, entry in enumerate(self.entries):
            if item := self.items.item(row):
                item.setHidden(needle not in f"{entry.label} {entry.original} {self.drafts[row]}".casefold())

    def _select(self, row: int) -> None:
        if row < 0:
            return
        self.position.setText(self.entries[row].label)
        self.source.setPlainText(self.entries[row].original)
        self.editor.blockSignals(True)
        self.editor.setPlainText(self.drafts[row])
        self.editor.blockSignals(False)
        self._refresh()

    def _revert(self) -> None:
        self.editor.setPlainText(self.entries[self.items.currentRow()].saved)

    def _edited(self) -> None:
        row = self.items.currentRow()
        if row < 0:
            return
        self._set_draft(row, self.editor.toPlainText())
        self._refresh()

    def _set_draft(self, row: int, text: str) -> None:
        self.drafts[row] = text
        if text != self.entries[row].saved:
            self._changed.add(row)
        else:
            self._changed.discard(row)
        if row in self._changed and not text.strip():
            self._empty.add(row)
        else:
            self._empty.discard(row)
        self._update_item(row)

    def _refresh(self) -> None:
        busy = self._task is not None
        current = self.items.currentRow()
        ready = bool(self.engine.currentText()) and not busy
        self.engine.setEnabled(not busy)
        self.editor.setReadOnly(busy)
        self.submit.setEnabled(not busy and bool(self._changed) and not self._empty)
        self.reset_btn.setEnabled(not busy and current in self._changed)
        self.translate_btn.setEnabled(ready and current >= 0)
        self.translate_btn.setToolTip("Replace this draft with a new translation of the original.")
        self.all_btn.setEnabled(ready and not self._changed)
        self.all_btn.setToolTip("Save or revert pending edits first." if self._changed else "Translate every listed entry")
        if busy:
            self.note.setText("Translating… The saved version is unchanged.")
        elif self._empty:
            self.note.setText("A draft is empty. Enter text or revert the edit.")
        elif self._changed:
            count = len(self._changed)
            self.note.setText(f"{count} unsaved change" + ("s" if count != 1 else ""))
        elif not ready:
            self.note.setText("Manual editing is available without a translation engine.")
        else:
            self.note.setText("Changes stay in this dialog until you save.")

    def _translate(self, all_entries: bool) -> None:
        name = self.engine.currentText()
        controller, store, book_id = self._controller, self._store, self._book_id
        src, dst, glossary = self._src, self._dst, self._glossary
        cancel = self._cancel
        rows = list(range(len(self.entries))) if all_entries else [self.items.currentRow()]
        blocks = [ReaderBlock(i, self.entries[i].original) for i in rows]

        def work() -> list[TranslatedBlockItem]:
            backend = controller._backends.get(name)
            if backend is None or not controller.ensure_backend_ready(name):
                raise RuntimeError("The selected engine is unavailable.")
            result = translate_unit_blocks(
                blocks, translate_fn=lambda txt, s, d: str(backend.translate(txt, s, d) or ""),
                source_lang=src, target_lang=dst, engine_name=name,
                glossary=store.list_glossary(book_id) if glossary and store is not None else [],
                cancel_event=cancel,
            )
            if any(not item.text.strip() for item in result):
                raise ValueError("The engine returned an empty translation.")
            return result

        self._task = _DialogTask(work)
        self._task.signals.finished.connect(self._translated)
        self._refresh()
        pool = QThreadPool.globalInstance()
        if pool is not None:
            pool.start(self._task)
        else:
            self._task.run()

    @pyqtSlot(object, str)
    def _translated(self, result: object, error: str) -> None:
        self._task = None
        if self._cancel.is_set():
            return
        if error or not isinstance(result, list):
            self._refresh()
            InfoBar.warning(title="Translation failed", content=error, parent=self,
                            position=InfoBarPosition.TOP_RIGHT, isClosable=True, duration=4500)
            return
        for item in result:
            self._set_draft(item.index, item.text)
        self._select(self.items.currentRow())

    def reject(self) -> None:
        self._cancel.set()
        super().reject()

    def changes(self) -> dict[int, str]:
        return {row: self.drafts[row] for row in sorted(self._changed)}


def edit_toc_titles(
    book: ReaderBook, entries: Sequence[TOCEntry], store: ReaderStore, controller: Any,
    target_lang: str, parent: QWidget, initial_row: int = 0,
) -> bool:
    if not entries:
        InfoBar.info(title="No table of contents", content="This document has no headings to edit.",
                     parent=parent, isClosable=True, position=InfoBarPosition.TOP_RIGHT, duration=3500)
        return False
    saved = store.load_translated_toc(book.id, target_lang)
    keys = toc_title_keys(entries)
    unit = "Page" if book.format == "pdf" else "Chapter"
    rows = [
        ReviewEntry(f"{unit} {entry.unit_index + 1}", entry.title, saved.get(key, saved.get(entry.title, entry.title)))
        for key, entry in zip(keys, entries, strict=True)
    ]
    dlg = TranslationReviewDialog(
        rows, controller=controller, store=store, book=book, source_lang=book.source_lang,
        target_lang=target_lang, parent=parent, toc=True, initial_row=initial_row,
    )
    try:
        if not dlg.exec():
            return False
        changes = {keys[i]: text for i, text in dlg.changes().items()}
        if changes:
            store.save_translated_toc(book.id, target_lang, changes)
        return bool(changes)
    finally:
        dlg.deleteLater()


class RefineTranslationDialog(ReaderActionDialog):
    """Precision Re-translate dialog: target page, paragraphs, sentences/groups, or whole chapter."""

    def __init__(
        self,
        book: ReaderBook,
        unit_label: str,
        *,
        controller: Any,
        current_target_lang: str,
        store: ReaderStore | None = None,
        source_blocks: Sequence[ReaderBlock] = (),
        translated_blocks: Sequence[TranslatedBlockItem] = (),
        visible_block_indices: Sequence[int] = (),
        preset_block_indices: Sequence[int] = (),
        preset_sentences: dict[int, set[int]] | None = None,
        page_label: str = "",
        parent: QWidget,
    ) -> None:
        super().__init__(
            f"Refine translation · {unit_label}",
            "Select text to edit manually or re-translate with the settings below.",
            "Re-translate", "mdi6.refresh", parent,
        )
        self.preview_card.hide()
        screen = self.screen()
        if screen is not None:
            self.resize(min(980, screen.availableGeometry().width() - 32), self.height())
        self.book = book
        self.controller = controller
        self.store = store
        self.manual_changes: dict[int, str] = {}
        self._source_blocks = [b for b in source_blocks if b.text.strip()]
        self._tr_map: dict[int, TranslatedBlockItem] = {tb.index: tb for tb in translated_blocks}
        self._block_map: dict[int, ReaderBlock] = {b.index: b for b in self._source_blocks}
        self._block_ord: dict[int, int] = {b.index: i + 1 for i, b in enumerate(self._source_blocks)}
        self._sentences_by_block: dict[int, list[tuple[int, int, str]]] = {
            b.index: split_sentences(b.text) for b in self._source_blocks
        }
        self._visible_blocks: set[int] = {
            int(idx) for idx in visible_block_indices if int(idx) in self._block_map
        }
        self._populating_list = False

        preset_valid = [int(idx) for idx in preset_block_indices if int(idx) in self._block_map]
        self._checked_blocks = set(preset_valid)

        self._checked_sentences: dict[int, set[int]] = {}
        matched_sents = {
            idx: set(indices) for idx, indices in (preset_sentences or {}).items()
            if idx in preset_valid and indices and max(indices) < len(self._sentences_by_block[idx])
        }
        if matched_sents:
            self._checked_sentences = matched_sents
            initial_scope = "sentences"
        elif preset_valid:
            initial_scope = "paragraphs"
        else:
            initial_scope = "page"
        self._scope = initial_scope

        split_row = QHBoxLayout()
        split_row.setSpacing(14)
        selection = SimpleCardWidget(self)
        left_col = QVBoxLayout(selection)
        left_col.setContentsMargins(12, 12, 12, 12)
        left_col.setSpacing(10)

        self.scope_seg = SegmentedWidget(self)
        self.scope_seg.addItem("page", page_label or "Current Page", lambda: self._set_scope("page"))
        self.scope_seg.addItem("paragraphs", "Paragraphs", lambda: self._set_scope("paragraphs"))
        self.scope_seg.addItem("sentences", "Sentences", lambda: self._set_scope("sentences"))
        if book.format == "epub":
            self.scope_seg.addItem("chapter", "Whole Chapter", lambda: self._set_scope("chapter"))
        left_col.addWidget(self.scope_seg)

        filter_row = QHBoxLayout()
        filter_row.setSpacing(6)
        self.para_filter_combo = ComboBox(self)
        self.para_filter_combo.setMaximumWidth(166)
        self.para_filter_combo.addItem("Current page", userData="page")
        self.para_filter_combo.addItem("All Paragraphs", userData="all")
        for b in self._source_blocks:
            ord_num = self._block_ord[b.index]
            snippet = " ".join(b.text.split())[:36]
            self.para_filter_combo.addItem(f"P{ord_num}: {snippet}", userData=b.index)
        if matched_sents and len(matched_sents) == 1:
            only_blk = next(iter(matched_sents))
            idx_m = self.para_filter_combo.findData(only_blk)
            if idx_m >= 0:
                self.para_filter_combo.setCurrentIndex(idx_m)
        elif not self._visible_blocks or not set(matched_sents).issubset(self._visible_blocks):
            self.para_filter_combo.setCurrentIndex(1)
        self.para_filter_combo.currentIndexChanged.connect(lambda _i: self._populate_target_list())
        filter_row.addWidget(self.para_filter_combo)

        self.filter_edit = LineEdit(self)
        self.filter_edit.setPlaceholderText("Filter text…")
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.textChanged.connect(self._apply_list_filter)
        filter_row.addWidget(self.filter_edit, 1)

        self.sel_page_btn = PushButton("This Page", self)
        self.sel_page_btn.setAutoDefault(False)
        self.sel_page_btn.clicked.connect(self._select_visible_page_blocks)
        filter_row.addWidget(self.sel_page_btn)

        self.sel_all_btn = PushButton("All", self)
        self.sel_all_btn.setAutoDefault(False)
        self.sel_all_btn.clicked.connect(lambda _c=False: self._set_visible_checks(True))
        filter_row.addWidget(self.sel_all_btn)

        self.sel_clear_btn = PushButton("Clear", self)
        self.sel_clear_btn.setAutoDefault(False)
        self.sel_clear_btn.clicked.connect(lambda _c=False: self._set_visible_checks(False))
        filter_row.addWidget(self.sel_clear_btn)
        left_col.addLayout(filter_row)

        self.target_list = ListWidget(self)
        self.target_list.setWordWrap(True)
        self.target_list.setSpacing(2)
        self.target_list.itemChanged.connect(self._on_target_item_changed)
        left_col.addWidget(self.target_list, 1)

        self.selection_summary_lbl = self.note

        left_col.addLayout(section_heading("Selected source text", "mdi6.text-box-outline", selection))
        self.source_preview = TextEdit(self)
        self.source_preview.setReadOnly(True)
        self.source_preview.setAcceptRichText(False)
        self.source_preview.setMaximumHeight(96)
        left_col.addWidget(self.source_preview)

        split_row.addWidget(selection, 3)

        # Right column: Engine, languages, spacing/reflow, glossary & options
        opts_card = SimpleCardWidget(self)
        opts_card.setMinimumWidth(300)
        opts_card.setMaximumWidth(326)
        opts_lay = QVBoxLayout(opts_card)
        opts_lay.setContentsMargins(16, 14, 16, 14)
        opts_lay.setSpacing(10)
        opts_lay.addLayout(section_heading("Translation settings", "mdi6.translate", opts_card))

        form = QFormLayout()
        form.setSpacing(10)

        self.engine_combo = ComboBox(opts_card)
        for name in controller.available_backend_names():
            if name != "None":
                self.engine_combo.addItem(name, userData=name)
        pref_eng = controller.preferred_translation_backend_name()
        if (idx_e := self.engine_combo.findText(pref_eng)) >= 0:
            self.engine_combo.setCurrentIndex(idx_e)
        form.addRow("Engine", self.engine_combo)

        self.source_lang_combo = ReaderLanguageCombo(opts_card, controller.settings, SOURCE_CODES)
        self.source_lang_combo.select_code(book.source_lang.strip() or "auto")
        self.source_lang_combo.setAccessibleName("Source language")
        form.addRow("From", self.source_lang_combo)
        self.target_lang_combo = ReaderLanguageCombo(opts_card, controller.settings, TARGET_CODES)
        self._current_target = current_target_lang.strip() or "en"
        self.target_lang_combo.select_code(self._current_target)
        self.target_lang_combo.setAccessibleName("Target language")
        form.addRow("To", self.target_lang_combo)

        self.reflow_combo = ComboBox(opts_card)
        self.reflow_combo.addItem("Auto reflow", userData="auto")
        self.reflow_combo.addItem("Preserve line breaks", userData="preserve")
        self.reflow_combo.addItem("Join all lines", userData="join")
        self.reflow_combo.addItem("Merge per Layout Block", userData="block")
        def_reflow = str(controller.settings.get("reader_reflow_mode", "auto") or "auto")
        self.reflow_combo.setCurrentIndex(max(0, self.reflow_combo.findData(def_reflow)))
        self.reflow_combo.currentIndexChanged.connect(lambda _i: self._refresh_selection_summary_and_preview())
        form.addRow("Reflow", self.reflow_combo)
        opts_lay.addLayout(form)
        opts_lay.addSpacing(6)
        opts_lay.addLayout(section_heading("Options", "mdi6.tune-variant", opts_card))

        self.strip_hf_chk = CheckBox("Remove headers and footers", opts_card)
        self.strip_hf_chk.setChecked(bool(controller.settings.get("reader_strip_headers_footers", True)))
        opts_lay.addWidget(self.strip_hf_chk)

        self.cross_page_chk = CheckBox("Join text across page breaks", opts_card)
        self.cross_page_chk.setChecked(bool(controller.settings.get("reader_cross_page_merge", False)))
        opts_lay.addWidget(self.cross_page_chk)

        self.use_glossary_chk = CheckBox("Use book glossary", opts_card)
        self.use_glossary_chk.setChecked(True)
        opts_lay.addWidget(self.use_glossary_chk)

        self.group_context_chk = CheckBox("Group adjacent sentences", opts_card)
        self.group_context_chk.setChecked(True)
        opts_lay.addWidget(self.group_context_chk)

        self.preserve_edited_chk = CheckBox("Keep manually edited paragraphs", opts_card)
        self.preserve_edited_chk.setChecked(True)
        self.preserve_edited_chk.toggled.connect(self._refresh_selection_summary_and_preview)
        self.target_lang_combo.currentIndexChanged.connect(self._refresh_selection_summary_and_preview)
        opts_lay.addWidget(self.preserve_edited_chk)

        opts_lay.addStretch(1)
        split_row.addWidget(opts_card, 2)
        self.content.addLayout(split_row, 1)
        self.manual_btn = PushButton(load_qta_icon("mdi6.pencil-outline"), "Edit manually…", self)
        self.manual_btn.setAutoDefault(False)
        self.manual_btn.clicked.connect(self._manual_edit)
        self.actions.insertWidget(1, self.manual_btn)
        self.go_btn = self.submit
        self.go_btn.setAutoDefault(False)

        self.scope_seg.blockSignals(True)
        self.scope_seg.setCurrentItem(initial_scope)
        self.scope_seg.blockSignals(False)
        self._set_scope(initial_scope)

    def _blocks_for_page_scope(self) -> list[ReaderBlock]:
        if self.book.format == "epub":
            return [b for b in self._source_blocks if b.index in self._visible_blocks]
        return list(self._source_blocks)

    def _set_scope(self, scope: str) -> None:
        self._scope = scope
        is_sentences = scope == "sentences"
        is_paragraphs = scope == "paragraphs"
        is_partial = is_paragraphs or is_sentences
        is_pdf_page = self.book.format == "pdf" and scope == "page"

        # Partial edits must apply to the translation shown in the preview.
        whole_unit = is_pdf_page or scope == "chapter"
        self.target_lang_combo.setEnabled(whole_unit)
        if not whole_unit:
            self.target_lang_combo.setCurrentIndex(self.target_lang_combo.findData(self._current_target))
        self.para_filter_combo.setVisible(is_sentences)
        self.sel_page_btn.setVisible(is_paragraphs and bool(self._visible_blocks))
        self.sel_all_btn.setVisible(is_partial)
        self.sel_clear_btn.setVisible(is_partial)
        self.group_context_chk.setText("Group adjacent sentences" if is_sentences else "Translate paragraphs together")
        self.group_context_chk.setVisible(is_partial)
        self.preserve_edited_chk.setVisible(not is_partial)
        self.strip_hf_chk.setVisible(is_pdf_page)
        self.cross_page_chk.setVisible(is_pdf_page)

        self._populate_target_list()

    def _populate_target_list(self) -> None:
        self._populating_list = True
        try:
            self.target_list.clear()
            scope = self._scope
            if scope in {"page", "chapter"}:
                blocks = self._blocks_for_page_scope() if scope == "page" else self._source_blocks
                for b in blocks:
                    ord_num = self._block_ord.get(b.index, b.index + 1)
                    src_one = " ".join(b.text.split())
                    tr_item = self._tr_map.get(b.index)
                    tr_one = " ".join(tr_item.text.split()) if tr_item and tr_item.text.strip() else "(untranslated)"
                    label = f"P{ord_num} · {src_one[:110]}\n→ {tr_one[:110]}"
                    item = QListWidgetItem(label)
                    item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                    item.setData(Qt.ItemDataRole.UserRole, b.index)
                    item.setData(Qt.ItemDataRole.UserRole + 1, f"{src_one} {tr_one}".casefold())
                    item.setToolTip(f"Original:\n{b.text}\n\nTranslated:\n{tr_item.text if tr_item else ''}")
                    self.target_list.addItem(item)
            elif scope == "paragraphs":
                for b in self._source_blocks:
                    ord_num = self._block_ord.get(b.index, b.index + 1)
                    src_one = " ".join(b.text.split())
                    tr_item = self._tr_map.get(b.index)
                    tr_one = " ".join(tr_item.text.split()) if tr_item and tr_item.text.strip() else "(untranslated)"
                    tag_ed = " [edited]" if (tr_item and tr_item.edited) else ""
                    label = f"P{ord_num}{tag_ed} · {src_one[:110]}\n→ {tr_one[:110]}"
                    item = QListWidgetItem(label)
                    item.setFlags(
                        Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable
                    )
                    item.setCheckState(
                        Qt.CheckState.Checked if b.index in self._checked_blocks else Qt.CheckState.Unchecked
                    )
                    item.setData(Qt.ItemDataRole.UserRole, b.index)
                    item.setData(Qt.ItemDataRole.UserRole + 1, f"{src_one} {tr_one}".casefold())
                    item.setToolTip(f"Original:\n{b.text}\n\nTranslated:\n{tr_item.text if tr_item else ''}")
                    self.target_list.addItem(item)
            else:
                mode_val = self.para_filter_combo.currentData()
                if mode_val == "page" and self._visible_blocks:
                    blocks = [b for b in self._source_blocks if b.index in self._visible_blocks]
                elif isinstance(mode_val, int):
                    blocks = [self._block_map[mode_val]] if mode_val in self._block_map else []
                else:
                    blocks = list(self._source_blocks)

                for b in blocks:
                    ord_num = self._block_ord.get(b.index, b.index + 1)
                    src_sents = self._sentences_by_block.get(b.index, [])
                    tr_item = self._tr_map.get(b.index)
                    tr_sents = split_sentences(tr_item.text) if tr_item and tr_item.text.strip() else []
                    aligned = len(src_sents) == len(tr_sents)
                    sel_set = self._checked_sentences.get(b.index, set())
                    for s_idx, (_s, _e, s_txt) in enumerate(src_sents):
                        if not tr_sents:
                            tr_hint = "(untranslated)"
                        elif aligned:
                            tr_hint = " ".join(tr_sents[s_idx][2].split())[:110]
                        else:
                            tr_hint = "Sentence counts differ. Select the whole paragraph to replace it."
                        s_one = " ".join(s_txt.split())
                        label = f"P{ord_num} · S{s_idx + 1}  {s_one[:110]}\n→ {tr_hint}"
                        item = QListWidgetItem(label)
                        item.setFlags(
                            Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable
                        )
                        item.setCheckState(
                            Qt.CheckState.Checked if s_idx in sel_set else Qt.CheckState.Unchecked
                        )
                        item.setData(Qt.ItemDataRole.UserRole, (b.index, s_idx))
                        item.setData(Qt.ItemDataRole.UserRole + 1, f"{s_one} {tr_hint}".casefold())
                        item.setToolTip(f"Original sentence:\n{s_txt}\n\nParagraph translation:\n{tr_item.text if tr_item else ''}")
                        self.target_list.addItem(item)
        finally:
            self._populating_list = False

        self._apply_list_filter(self.filter_edit.text())
        self._refresh_selection_summary_and_preview()

    def _apply_list_filter(self, needle: str) -> None:
        q = needle.strip().casefold()
        for row in range(self.target_list.count()):
            item = self.target_list.item(row)
            if item is None:
                continue
            hay = str(item.data(Qt.ItemDataRole.UserRole + 1) or "")
            item.setHidden(bool(q) and q not in hay)

    def _on_target_item_changed(self, item: QListWidgetItem) -> None:
        if self._populating_list:
            return
        data = item.data(Qt.ItemDataRole.UserRole)
        checked = item.checkState() == Qt.CheckState.Checked
        if self._scope == "paragraphs" and isinstance(data, int):
            if checked:
                self._checked_blocks.add(data)
            else:
                self._checked_blocks.discard(data)
        elif self._scope == "sentences" and isinstance(data, tuple) and len(data) == 2:
            b_idx, s_idx = int(data[0]), int(data[1])
            bucket = self._checked_sentences.setdefault(b_idx, set())
            if checked:
                bucket.add(s_idx)
            else:
                bucket.discard(s_idx)
                if not bucket:
                    self._checked_sentences.pop(b_idx, None)
        self._refresh_selection_summary_and_preview()

    def _select_visible_page_blocks(self) -> None:
        if not self._visible_blocks:
            return
        self._checked_blocks = set(self._visible_blocks)
        self._populate_target_list()

    def _set_visible_checks(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        self._populating_list = True
        try:
            for row in range(self.target_list.count()):
                item = self.target_list.item(row)
                if item is None or item.isHidden():
                    continue
                if not (item.flags() & Qt.ItemFlag.ItemIsUserCheckable):
                    continue
                item.setCheckState(state)
                data = item.data(Qt.ItemDataRole.UserRole)
                if self._scope == "paragraphs" and isinstance(data, int):
                    if checked:
                        self._checked_blocks.add(data)
                    else:
                        self._checked_blocks.discard(data)
                elif self._scope == "sentences" and isinstance(data, tuple) and len(data) == 2:
                    b_idx, s_idx = int(data[0]), int(data[1])
                    if checked:
                        self._checked_sentences.setdefault(b_idx, set()).add(s_idx)
                    else:
                        bucket = self._checked_sentences.get(b_idx)
                        if bucket is not None:
                            bucket.discard(s_idx)
                            if not bucket:
                                self._checked_sentences.pop(b_idx, None)
        finally:
            self._populating_list = False
        self._refresh_selection_summary_and_preview()

    def _selected_block_indices(self) -> list[int]:
        if self._scope == "page":
            return [b.index for b in self._blocks_for_page_scope()]
        if self._scope == "chapter":
            return [b.index for b in self._source_blocks]
        if self._scope == "paragraphs":
            return [b.index for b in self._source_blocks if b.index in self._checked_blocks]
        return [b.index for b in self._source_blocks if self._checked_sentences.get(b.index)]

    def _selected_sentence_map(self) -> dict[int, list[int]]:
        out: dict[int, list[int]] = {}
        for b in self._source_blocks:
            s_set = self._checked_sentences.get(b.index)
            if s_set:
                out[b.index] = sorted(s_set)
        return out

    def _refresh_selection_summary_and_preview(self) -> None:
        spacing = str(self.reflow_combo.currentData() or "auto")
        total_paras = len(self._source_blocks)
        preview_chunks: list[str] = []

        if self._scope in {"page", "chapter"}:
            blocks = self._blocks_for_page_scope() if self._scope == "page" else self._source_blocks
            if self.preserve_edited_chk.isChecked() and self.target_lang_combo.currentData() == self._current_target:
                blocks = [b for b in blocks if b.index not in self._tr_map or not self._tr_map[b.index].edited]
            preview_chunks = [apply_spacing_mode(b.text, spacing) for b in blocks]
            chars = sum(len(text) for text in preview_chunks)
            noun = "paragraph" if len(blocks) == 1 else "paragraphs"
            self.selection_summary_lbl.setText(
                f"{len(blocks)} {noun} selected ({chars:,} characters)."
                if blocks else "No paragraphs available with these settings."
            )
            self.go_btn.setEnabled(bool(blocks))
            self.go_btn.setText(f"Re-translate {self._scope.title()}")
        elif self._scope == "paragraphs":
            sel_blocks = [b for b in self._source_blocks if b.index in self._checked_blocks]
            for b in sel_blocks:
                preview_chunks.append(apply_spacing_mode(b.text, spacing))
            chars = sum(len(b.text) for b in sel_blocks)
            untouched = max(0, total_paras - len(sel_blocks))
            if not self._source_blocks:
                self.selection_summary_lbl.setText("No extracted text paragraphs on this page.")
                self.go_btn.setEnabled(False)
                self.go_btn.setText("Re-translate")
            elif not sel_blocks:
                self.selection_summary_lbl.setText("Select at least 1 paragraph to re-translate.")
                self.go_btn.setEnabled(False)
                self.go_btn.setText("Re-translate (0)")
            else:
                self.selection_summary_lbl.setText(
                    f"{len(sel_blocks)} selected · {chars:,} characters · {untouched} untouched"
                )
                self.go_btn.setEnabled(True)
                self.go_btn.setText("Re-translate selection")
        else:
            s_map = self._selected_sentence_map()
            sent_count = sum(len(v) for v in s_map.values())
            chars = 0
            for b_idx, s_indices in s_map.items():
                sents = self._sentences_by_block.get(b_idx, [])
                if not sents:
                    continue
                for s_i in s_indices:
                    if 0 <= s_i < len(sents):
                        txt_s = apply_spacing_mode(sents[s_i][2], spacing)
                        chars += len(txt_s)
                        preview_chunks.append(txt_s)
            unsafe = any(
                len(indices) < len(self._sentences_by_block[idx])
                and (idx not in self._tr_map
                     or len(split_sentences(self._tr_map[idx].text)) != len(self._sentences_by_block[idx]))
                for idx, indices in s_map.items()
            )
            if unsafe:
                self.selection_summary_lbl.setText(
                    "The sentences don't match the translation. Select all sentences in the affected paragraph."
                )
                self.go_btn.setEnabled(False)
                self.go_btn.setText("Re-translate")
            elif not self._source_blocks:
                self.selection_summary_lbl.setText("No extracted sentences on this page.")
                self.go_btn.setEnabled(False)
                self.go_btn.setText("Re-translate")
            elif sent_count == 0:
                self.selection_summary_lbl.setText("Select 1 or more sentences (or a group of sentences) above.")
                self.go_btn.setEnabled(False)
                self.go_btn.setText("Re-translate (0)")
            else:
                self.selection_summary_lbl.setText(
                    f"{sent_count} {'sentence' if sent_count == 1 else 'sentences'} · {chars:,} characters"
                )
                self.go_btn.setEnabled(True)
                self.go_btn.setText("Re-translate selection")

        preview_txt = "\n\n".join(c for c in preview_chunks if c)
        if not preview_txt:
            preview_txt = "(Nothing selected)"
        self.source_preview.setPlainText(preview_txt)

        same_language = self.target_lang_combo.currentData() == self._current_target
        can_edit = bool(self._selected_block_indices()) and (self._scope != "sentences" or self.go_btn.isEnabled())
        self.manual_btn.setEnabled(can_edit and same_language)
        if not self.engine_combo.currentText():
            self.go_btn.setEnabled(False)
            self.go_btn.setToolTip("Select a translation engine in Settings or edit manually.")
        self.manual_btn.setToolTip(
            "Review and edit the saved translation, including previous manual edits." if same_language
            else f"Choose {language_name(self._current_target)} to edit the displayed translation."
        )

    def _manual_edit(self) -> None:
        entries: list[ReviewEntry] = []
        spans: list[tuple[int, int, int]] = []
        selected = self._selected_sentence_map()
        for idx in self._selected_block_indices():
            item = self._tr_map.get(idx)
            if item is None:
                continue
            original = self._block_map[idx].text
            ranges = [(0, len(item.text), original)]
            if self._scope == "sentences":
                ranges = sentence_edit_ranges(
                    original, item.text, selected[idx], group_context=self.group_context_chk.isChecked()
                )
            for part, (start, end, src) in enumerate(ranges, 1):
                label = f"Paragraph {self._block_ord[idx]}"
                if len(ranges) > 1:
                    label += f" · Part {part}"
                entries.append(ReviewEntry(label, src, item.text[start:end]))
                spans.append((idx, start, end))
        if not entries:
            return
        dlg = TranslationReviewDialog(
            entries, controller=self.controller, store=self.store, book=self.book,
            source_lang=str(self.source_lang_combo.currentData() or "auto"), target_lang=self._current_target,
            engine=self.engine_combo.currentText(), use_glossary=self.use_glossary_chk.isChecked(), parent=self,
        )
        try:
            if not dlg.exec():
                return
            # Apply edits in reverse document order to keep offsets in the original translation valid.
            for row, text in reversed(dlg.changes().items()):
                idx, start, end = spans[row]
                current = self.manual_changes.get(idx, self._tr_map[idx].text)
                self.manual_changes[idx] = current[:start] + text + current[end:]
            if self.manual_changes:
                self.accept()
        finally:
            dlg.deleteLater()

    def options(self) -> dict[str, object]:
        return {
            "scope": self._scope,
            "block_indices": self._selected_block_indices(),
            "sentence_map": self._selected_sentence_map(),
            "engine": self.engine_combo.currentText() or self.controller.preferred_translation_backend_name(),
            "source_lang": str(self.source_lang_combo.currentData() or self.book.source_lang or "auto"),
            "target_lang": str(self.target_lang_combo.currentData() or "en"),
            "reflow_mode": str(self.reflow_combo.currentData() or "auto"),
            "strip_headers_footers": self.strip_hf_chk.isChecked(),
            "cross_page_merge": self.cross_page_chk.isChecked(),
            "use_glossary": self.use_glossary_chk.isChecked(),
            "preserve_edited": self.preserve_edited_chk.isChecked(),
            "group_context": self.group_context_chk.isChecked(),
        }
