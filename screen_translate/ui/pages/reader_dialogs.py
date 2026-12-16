"""Dialogs for importing books, editing metadata, managing per-book glossaries, and paragraph fixes."""

from __future__ import annotations

import csv
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QObject, QRunnable, QThreadPool, pyqtSignal, pyqtSlot
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CheckBox,
    ComboBox,
    LineEdit,
    PrimaryPushButton,
    PushButton,
    RadioButton,
    SubtitleLabel,
    TableWidget,
    TextEdit,
)

from screen_translate.core.reader.models import (
    BOOK_STATUS_LABELS,
    BOOK_STATUSES,
    GlossaryEntry,
    ReaderBook,
    ReaderCategory,
)
from screen_translate.core.reader.store import ReaderStore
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


class ImportBooksDialog(QDialog):
    """Ask the user whether imported files should be linked, copied, or moved."""

    def __init__(self, paths: list[Path], default_mode: str, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("Import PDF / EPUB")
        if not (icon := load_icon()).isNull():
            self.setWindowIcon(icon)
        self.setMinimumWidth(460)
        StyleSheet.AUXILIARY_WINDOW.apply(self)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 18, 20, 18)
        outer.setSpacing(12)
        outer.addWidget(SubtitleLabel(f"Import {len(paths)} document(s)", self))

        names_preview = "\n".join(f"• {p.name}" for p in paths[:6])
        if len(paths) > 6:
            names_preview += f"\n• …and {len(paths) - 6} more"
        preview = CaptionLabel(names_preview, self)
        preview.setWordWrap(True)
        outer.addWidget(preview)

        prompt = BodyLabel("How should Screen Translate store these files?", self)
        outer.addWidget(prompt)

        self._group = QButtonGroup(self)
        self.rb_link = RadioButton("Link original file only (saves disk space; warns if moved)", self)
        self.rb_copy = RadioButton("Copy into managed Reader library (keeps original intact)", self)
        self.rb_move = RadioButton("Move into managed Reader library (organizes inside app folder)", self)
        for idx, rb in enumerate((self.rb_link, self.rb_copy, self.rb_move)):
            self._group.addButton(rb, idx)
            outer.addWidget(rb)

        mode_map = {"link": self.rb_link, "copy": self.rb_copy, "move": self.rb_move}
        mode_map.get(default_mode, self.rb_link).setChecked(True)

        self.remember_choice = CheckBox("Remember my choice (can be changed in Reader Settings)", self)
        outer.addWidget(self.remember_choice)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel_btn = PushButton("Cancel", self)
        cancel_btn.clicked.connect(self.reject)
        buttons.addWidget(cancel_btn)
        import_btn = PrimaryPushButton("Import", self)
        import_btn.clicked.connect(self.accept)
        buttons.addWidget(import_btn)
        outer.addLayout(buttons)

    def selected_mode(self) -> str:
        if self.rb_copy.isChecked():
            return "copy"
        if self.rb_move.isChecked():
            return "move"
        return "link"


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

        self.source_lang_edit = LineEdit(self)
        self.source_lang_edit.setPlaceholderText("auto, en, ja, zh, ko, fr…")
        self.source_lang_edit.setText(book.source_lang)
        form.addRow("Origin Lang", self.source_lang_edit)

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
        src_lang = self.source_lang_edit.text().strip() or "auto"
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

    def updated_book(self) -> ReaderBook:
        raw_tags = self.tags_edit.text().replace(",", " ").split()
        tags = tuple(dict.fromkeys(t.strip() for t in raw_tags if t.strip()))
        cat_data = str(self.category_combo.currentData() or "").strip() or None
        status_val = str(self.status_combo.currentData() or self.book.status)
        return ReaderBook(
            **{
                **self.book.__dict__,
                "title": self.title_edit.text().strip() or self.book.title,
                "author": self.author_edit.text().strip(),
                "translated_title": self.translated_title_edit.text().strip(),
                "translated_author": self.translated_author_edit.text().strip(),
                "category_id": cat_data,
                "tags": tags,
                "status": status_val,
                "source_lang": self.source_lang_edit.text().strip() or "auto",
                "is_favorite": self.favorite_chk.isChecked(),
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


class RefineTranslationDialog(QDialog):
    """Configure engine, language, spacing/reflow, and glossary options before re-translating a page/chapter."""

    def __init__(
        self,
        book: ReaderBook,
        unit_label: str,
        *,
        controller: Any,
        current_target_lang: str,
        parent: QWidget,
    ) -> None:
        super().__init__(parent)
        self.book = book
        self.controller = controller
        self.setWindowTitle(f"Refine & Re-translate — {unit_label}")
        if not (icon := load_icon()).isNull():
            self.setWindowIcon(icon)
        self.setMinimumSize(480, 390)
        StyleSheet.AUXILIARY_WINDOW.apply(self)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 18, 20, 18)
        outer.setSpacing(12)
        outer.addWidget(SubtitleLabel(f"Refine & Re-translate {unit_label}", self))

        hint = CaptionLabel(
            "Adjust translation engine, target language, newline spacing/reflow rules, or glossary locks, then re-translate this page/chapter.",
            self,
        )
        hint.setWordWrap(True)
        outer.addWidget(hint)

        form = QFormLayout()
        form.setSpacing(10)

        self.engine_combo = ComboBox(self)
        for name in controller.available_backend_names():
            if name != "None":
                self.engine_combo.addItem(name, userData=name)
        pref_eng = controller.preferred_translation_backend_name()
        if (idx_e := self.engine_combo.findText(pref_eng)) >= 0:
            self.engine_combo.setCurrentIndex(idx_e)
        form.addRow("Engine", self.engine_combo)

        self.source_lang_combo = ComboBox(self)
        self.target_lang_combo = ComboBox(self)
        for combo in (self.source_lang_combo, self.target_lang_combo):
            for code in ("auto", "en", "ja", "zh-CN", "zh-TW", "ko", "fr", "de", "es", "id", "ru", "ar"):
                if combo is self.target_lang_combo and code == "auto":
                    continue
                combo.addItem(code, userData=code)
        src_val = book.source_lang or "auto"
        self.source_lang_combo.setCurrentIndex(max(0, self.source_lang_combo.findData(src_val)))
        self.target_lang_combo.setCurrentIndex(max(0, self.target_lang_combo.findData(current_target_lang)))
        form.addRow("Source Language", self.source_lang_combo)
        form.addRow("Target Language", self.target_lang_combo)

        self.reflow_combo = ComboBox(self)
        self.reflow_combo.addItem("Auto Reflow (De-hyphenate & merge wraps)", userData="auto")
        self.reflow_combo.addItem("Preserve Line Breaks (Poetry / Dialogue)", userData="preserve")
        self.reflow_combo.addItem("Merge per Layout Block", userData="block")
        def_reflow = str(controller.settings.get("reader_reflow_mode", "auto") or "auto")
        self.reflow_combo.setCurrentIndex(max(0, self.reflow_combo.findData(def_reflow)))
        form.addRow("Spacing & Reflow", self.reflow_combo)

        self.strip_hf_chk = CheckBox("Strip repeating PDF headers & footers", self)
        self.strip_hf_chk.setChecked(bool(controller.settings.get("reader_strip_headers_footers", True)))
        self.cross_page_chk = CheckBox("Join sentences split across page breaks", self)
        self.cross_page_chk.setChecked(bool(controller.settings.get("reader_cross_page_merge", False)))
        if book.format == "pdf":
            form.addRow("", self.strip_hf_chk)
            form.addRow("", self.cross_page_chk)
        else:
            self.strip_hf_chk.hide()
            self.cross_page_chk.hide()

        self.use_glossary_chk = CheckBox("Apply per-book Glossary term locks", self)
        self.use_glossary_chk.setChecked(True)
        form.addRow("", self.use_glossary_chk)

        self.preserve_edited_chk = CheckBox("Keep my manually edited paragraphs", self)
        self.preserve_edited_chk.setChecked(True)
        form.addRow("", self.preserve_edited_chk)
        outer.addLayout(form, 1)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel_btn = PushButton("Cancel", self)
        cancel_btn.clicked.connect(self.reject)
        buttons.addWidget(cancel_btn)
        go_btn = PrimaryPushButton(load_primary_qta_icon("mdi6.refresh"), "Re-translate", self)
        go_btn.clicked.connect(self.accept)
        buttons.addWidget(go_btn)
        outer.addLayout(buttons)

    def options(self) -> dict[str, object]:
        return {
            "engine": self.engine_combo.currentText() or self.controller.preferred_translation_backend_name(),
            "source_lang": str(self.source_lang_combo.currentData() or self.book.source_lang or "auto"),
            "target_lang": str(self.target_lang_combo.currentData() or "en"),
            "reflow_mode": str(self.reflow_combo.currentData() or "auto"),
            "strip_headers_footers": self.strip_hf_chk.isChecked(),
            "cross_page_merge": self.cross_page_chk.isChecked(),
            "use_glossary": self.use_glossary_chk.isChecked(),
            "preserve_edited": self.preserve_edited_chk.isChecked(),
        }
