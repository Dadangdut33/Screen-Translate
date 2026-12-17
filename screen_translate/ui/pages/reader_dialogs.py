"""Dialogs for importing books, editing metadata, managing per-book glossaries, and paragraph fixes."""

from __future__ import annotations

import csv
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QObject, QRunnable, Qt, QThreadPool, pyqtSignal, pyqtSlot
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QListWidgetItem,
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
    ListWidget,
    PrimaryPushButton,
    PushButton,
    RadioButton,
    SegmentedWidget,
    SimpleCardWidget,
    StrongBodyLabel,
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
    TranslatedBlockItem,
)
from screen_translate.core.reader.store import ReaderStore
from screen_translate.core.reader.translator import apply_spacing_mode, split_sentences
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
    """Precision Re-translate dialog: target page, paragraphs, sentences/groups, or whole chapter."""

    def __init__(
        self,
        book: ReaderBook,
        unit_label: str,
        *,
        controller: Any,
        current_target_lang: str,
        source_blocks: Sequence[ReaderBlock] = (),
        translated_blocks: Sequence[TranslatedBlockItem] = (),
        visible_block_indices: Sequence[int] = (),
        preset_block_indices: Sequence[int] = (),
        preset_sentences: dict[int, set[int]] | None = None,
        page_label: str = "",
        parent: QWidget,
    ) -> None:
        super().__init__(parent)
        self.book = book
        self.controller = controller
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

        self.setWindowTitle(f"Refine & Re-translate — {unit_label}")
        if not (icon := load_icon()).isNull():
            self.setWindowIcon(icon)
        self.setMinimumSize(880, 600)
        self.resize(940, 640)
        StyleSheet.AUXILIARY_WINDOW.apply(self)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 16, 20, 16)
        outer.setSpacing(10)
        outer.addWidget(SubtitleLabel(f"Refine & Re-translate — {unit_label}", self))

        hint = CaptionLabel(
            "Check one or more paragraphs or sentences to replace. Review the selected text below before translating.",
            self,
        )
        hint.setWordWrap(True)
        outer.addWidget(hint)

        split_row = QHBoxLayout()
        split_row.setSpacing(14)

        # Left column: target scope selector, filter, target items, summary, and live source preview
        left_col = QVBoxLayout()
        left_col.setSpacing(8)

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
        self.para_filter_combo.addItem("Current Page Paragraphs", userData="page")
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

        self.selection_summary_lbl = CaptionLabel("", self)
        self.selection_summary_lbl.setWordWrap(True)
        left_col.addWidget(self.selection_summary_lbl)

        left_col.addWidget(StrongBodyLabel("Selected source text", self))
        self.source_preview = TextEdit(self)
        self.source_preview.setReadOnly(True)
        self.source_preview.setAcceptRichText(False)
        self.source_preview.setMaximumHeight(96)
        left_col.addWidget(self.source_preview)

        split_row.addLayout(left_col, 3)

        # Right column: Engine, languages, spacing/reflow, glossary & options
        opts_card = SimpleCardWidget(self)
        opts_card.setMinimumWidth(315)
        opts_card.setMaximumWidth(370)
        opts_lay = QVBoxLayout(opts_card)
        opts_lay.setContentsMargins(16, 14, 16, 14)
        opts_lay.setSpacing(10)
        opts_lay.addWidget(StrongBodyLabel("Translation Settings", opts_card))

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

        self.source_lang_combo = ComboBox(opts_card)
        src_codes = ["auto", "en", "ja", "zh-CN", "zh-TW", "ko", "fr", "de", "es", "id", "ru", "ar"]
        src_val = (book.source_lang or "auto").strip() or "auto"
        if src_val not in src_codes:
            src_codes.append(src_val)
        for code in src_codes:
            self.source_lang_combo.addItem(code, userData=code)
        self.source_lang_combo.setCurrentIndex(max(0, self.source_lang_combo.findData(src_val)))
        form.addRow("Source Language", self.source_lang_combo)

        self.target_lang_combo = ComboBox(opts_card)
        dst_codes = ["en", "ja", "zh-CN", "zh-TW", "ko", "fr", "de", "es", "id", "ru", "ar"]
        dst_val = (current_target_lang or "en").strip() or "en"
        if dst_val not in dst_codes:
            dst_codes.append(dst_val)
        for code in dst_codes:
            self.target_lang_combo.addItem(code, userData=code)
        self._current_target = dst_val
        self.target_lang_combo.setCurrentIndex(max(0, self.target_lang_combo.findData(dst_val)))
        form.addRow("Target Language", self.target_lang_combo)

        self.reflow_combo = ComboBox(opts_card)
        self.reflow_combo.addItem("Auto reflow", userData="auto")
        self.reflow_combo.addItem("Preserve line breaks", userData="preserve")
        self.reflow_combo.addItem("Join all lines", userData="join")
        self.reflow_combo.addItem("Merge per Layout Block", userData="block")
        def_reflow = str(controller.settings.get("reader_reflow_mode", "auto") or "auto")
        self.reflow_combo.setCurrentIndex(max(0, self.reflow_combo.findData(def_reflow)))
        self.reflow_combo.currentIndexChanged.connect(lambda _i: self._refresh_selection_summary_and_preview())
        form.addRow("Spacing & Reflow", self.reflow_combo)
        opts_lay.addLayout(form)

        self.strip_hf_chk = CheckBox("Strip repeating PDF headers & footers", opts_card)
        self.strip_hf_chk.setChecked(bool(controller.settings.get("reader_strip_headers_footers", True)))
        opts_lay.addWidget(self.strip_hf_chk)

        self.cross_page_chk = CheckBox("Join sentences split across page breaks", opts_card)
        self.cross_page_chk.setChecked(bool(controller.settings.get("reader_cross_page_merge", False)))
        opts_lay.addWidget(self.cross_page_chk)

        self.use_glossary_chk = CheckBox("Apply per-book Glossary term locks", opts_card)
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
        outer.addLayout(split_row, 1)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel_btn = PushButton("Cancel", self)
        cancel_btn.setAutoDefault(False)
        cancel_btn.clicked.connect(self.reject)
        buttons.addWidget(cancel_btn)
        self.go_btn = PrimaryPushButton(load_primary_qta_icon("mdi6.refresh"), "Re-translate", self)
        self.go_btn.setAutoDefault(False)
        self.go_btn.clicked.connect(self.accept)
        buttons.addWidget(self.go_btn)
        outer.addLayout(buttons)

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
                    label = f"P{ord_num} · {src_one[:110]}\n↳ {tr_one[:110]}"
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
                    label = f"P{ord_num}{tag_ed} · {src_one[:110]}\n↳ {tr_one[:110]}"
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
                        label = f"P{ord_num} · S{s_idx + 1}  {s_one[:110]}\n↳ {tr_hint}"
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
                    f"{len(sel_blocks)} paragraph(s) selected ({chars:,} chars) · {untouched} untouched."
                )
                self.go_btn.setEnabled(True)
                self.go_btn.setText("Re-translate Selection")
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
                    f"{sent_count} sentence(s) across {len(s_map)} paragraph(s) ({chars:,} chars)."
                )
                self.go_btn.setEnabled(True)
                self.go_btn.setText("Re-translate Selection")

        preview_txt = "\n\n".join(c for c in preview_chunks if c)
        if not preview_txt:
            preview_txt = "(Nothing selected)"
        self.source_preview.setPlainText(preview_txt)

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
