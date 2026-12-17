"""Core unit tests for PDF/EPUB Reader import, reflow, OCR PDF layer, translation, and export."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pymupdf
import pytest
from ebooklib import epub
from PIL import Image

from screen_translate.config import settings as settings_module
from screen_translate.config.settings import SettingsManager
from screen_translate.core.ocr.base import OCRTextBlock
from screen_translate.core.reader import (
    DocumentReader,
    GlossaryEntry,
    ReaderBlock,
    ReaderBook,
    ReaderBookmark,
    ReaderHighlight,
    ReaderNote,
    ReaderStore,
    TranslatedBlockItem,
    TranslatedUnit,
    export_notes_document,
    export_translated_epub,
    export_translated_pdf,
    import_document,
    is_book_missing,
    join_reflow_lines,
    make_pdf_searchable,
    relink_book_file,
    retranslate_block_sentences,
    search_book,
    translate_book_units,
    translate_unit_blocks,
    validate_safe_regex,
)


def _sample_text_pdf(path: Path) -> Path:
    doc = pymupdf.open()
    p1 = doc.new_page(width=595, height=842)
    p1.insert_text((72, 40), "Sample Header - Book Title", fontsize=9)
    p1.insert_text(
        (72, 110),
        "The quick brown fox jumps over the trans-\nlation pipeline cleanly.\nAnother wrapped line.",
        fontsize=12,
    )
    p1.insert_text((290, 810), "1", fontsize=9)

    p2 = doc.new_page(width=595, height=842)
    p2.insert_text((72, 40), "Sample Header - Book Title", fontsize=9)
    p2.insert_text((72, 110), "Second page starts cleanly.", fontsize=12)
    p2.insert_text((290, 810), "2", fontsize=9)

    p3 = doc.new_page(width=595, height=842)
    p3.insert_text((72, 40), "Sample Header - Book Title", fontsize=9)
    p3.insert_text((72, 110), "Third page finishes.", fontsize=12)
    p3.insert_text((290, 810), "3", fontsize=9)
    doc.save(str(path))
    doc.close()
    return path


def _sample_scanned_pdf(path: Path) -> Path:
    img = Image.new("RGB", (400, 300), color=(255, 255, 255))
    img_path = path.with_suffix(".png")
    img.save(img_path, format="PNG")
    doc = pymupdf.open()
    page = doc.new_page(width=400, height=300)
    page.insert_image(pymupdf.Rect(0, 0, 400, 300), filename=str(img_path))
    doc.save(str(path))
    doc.close()
    return path


def _sample_epub(path: Path) -> Path:
    book = epub.EpubBook()
    book.set_identifier("st-test-epub-1")
    book.set_title("Chronicles of Arcadia")
    book.set_language("en")
    book.add_author("Test Author")
    ch1 = epub.EpubHtml(title="Chapter One", file_name="chap_01.xhtml", lang="en")
    ch1.content = (
        "<html><body><h1>Chapter One</h1>"
        "<p>Aria walked into the obsidian gate.</p>"
        "<p>Shadow Knight waited beside the shrine.</p>"
        "</body></html>"
    )
    ch2 = epub.EpubHtml(title="Chapter Two", file_name="chap_02.xhtml", lang="en")
    ch2.content = "<html><body><h1>Chapter Two</h1><p>Victory arrived at dawn.</p></body></html>"
    book.add_item(ch1)
    book.add_item(ch2)
    book.toc = (ch1, ch2)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", ch1, ch2]
    epub.write_epub(str(path), book)
    return path


def test_import_link_copy_move_missing_and_relink(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    s = SettingsManager()
    store = ReaderStore(s)

    # Link mode preserves original file path & detects missing + relink keeps notes
    pdf_orig = _sample_text_pdf(tmp_path / "linked_novel.pdf")
    linked = store.upsert_book(import_document(pdf_orig, settings=s, storage_mode="link"))
    assert linked.storage_mode == "link"
    assert linked.total_units == 3
    assert Path(linked.cover_path).is_file()
    assert is_book_missing(linked) is False

    note = store.save_note(ReaderNote.create(linked.id, "Pg 1", "Important quote"))
    moved_target = tmp_path / "relocated.pdf"
    pdf_orig.replace(moved_target)
    assert is_book_missing(linked) is True

    relinked = relink_book_file(store, linked.id, moved_target)
    assert relinked.file_path == str(moved_target.resolve())
    assert is_book_missing(relinked) is False
    assert [n.id for n in store.list_notes(linked.id)] == [note.id]

    # Copy mode copies EPUB into managed library
    epub_src = _sample_epub(tmp_path / "arcadia.epub")
    copied = store.upsert_book(import_document(epub_src, settings=s, storage_mode="copy"))
    assert epub_src.is_file()
    assert Path(copied.file_path).is_file()
    assert Path(copied.file_path) != epub_src.resolve()
    assert copied.title == "Chronicles of Arcadia"
    assert copied.author == "Test Author"

    # Move mode moves original into managed library
    move_src = _sample_text_pdf(tmp_path / "to_move.pdf")
    moved_book = store.upsert_book(import_document(move_src, settings=s, storage_mode="move"))
    assert not move_src.exists()
    assert Path(moved_book.file_path).is_file()


def test_reflow_dehyphenation_cjk_and_header_footer_stripping(monkeypatch, tmp_path: Path) -> None:
    assert join_reflow_lines(["The trans-", "lation works."]) == "The translation works."
    assert join_reflow_lines(["日本語の", "テストです。"]) == "日本語のテストです。"

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    s = SettingsManager()
    pdf_path = _sample_text_pdf(tmp_path / "reflow.pdf")
    book = import_document(pdf_path, settings=s, storage_mode="link")
    with DocumentReader(book) as doc:
        blocks = doc.extract_unit_blocks(0, reflow_mode="auto", strip_headers_footers=True)
        joined = " ".join(b.text for b in blocks)
        assert "translation pipeline cleanly" in joined
        assert "Sample Header - Book Title" not in joined


def test_make_pdf_searchable_universal_skip_and_cancel(tmp_path: Path) -> None:
    scan_pdf = _sample_scanned_pdf(tmp_path / "scan.pdf")
    with pymupdf.open(str(scan_pdf)) as d0:
        assert d0[0].get_text("text").strip() == ""

    out_pdf = tmp_path / "scan_ocr.pdf"
    summary = make_pdf_searchable(
        scan_pdf,
        out_pdf,
        recognize_blocks_fn=lambda img: [
            OCRTextBlock(x=40, y=50, width=220, height=28, text="Selectable OCR Line 日本語"),
        ],
        dpi=150,
        skip_selectable=True,
    )
    assert summary == {"total": 1, "ocr_pages": 1, "skipped_pages": 0}
    with pymupdf.open(str(out_pdf)) as d1:
        extracted = d1[0].get_text("text")
        assert "Selectable OCR Line" in extracted
        assert "日本語" in extracted

    # Native selectable pages are skipped cleanly when skip_selectable=True
    native_pdf = _sample_text_pdf(tmp_path / "native.pdf")
    called = 0

    def _never_called(_img):
        nonlocal called
        called += 1
        return []

    skip_summary = make_pdf_searchable(
        native_pdf,
        tmp_path / "native_out.pdf",
        recognize_blocks_fn=_never_called,
        skip_selectable=True,
    )
    assert skip_summary == {"total": 3, "ocr_pages": 0, "skipped_pages": 3}
    assert called == 0

    # Cancellation leaves no corrupted output file
    cancel = threading.Event()
    cancel.set()
    cancelled_out = tmp_path / "cancelled.pdf"
    with pytest.raises(InterruptedError):
        make_pdf_searchable(
            scan_pdf,
            cancelled_out,
            recognize_blocks_fn=lambda _img: [],
            cancel_event=cancel,
        )
    assert not cancelled_out.exists()


def test_glossary_lock_incremental_cache_resume_and_exports(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    s = SettingsManager()
    store = ReaderStore(s)

    epub_path = _sample_epub(tmp_path / "story.epub")
    book = store.upsert_book(import_document(epub_path, settings=s, storage_mode="link"))
    store.upsert_glossary_entry(GlossaryEntry.create(book.id, "Shadow Knight", "Kurokishi", case_sensitive=False))

    items = translate_unit_blocks(
        [ReaderBlock(0, "Shadow Knight waited beside the shrine.")],
        translate_fn=lambda txt, _s, _d: f"[ID] {txt}",
        source_lang="en",
        target_lang="id",
        glossary=store.list_glossary(book.id),
        engine_name="MockEngine",
    )
    assert "Kurokishi" in items[0].text
    assert "Shadow Knight" not in items[0].text

    # Partial run + cancel mid-book retains cached page 0 and resumes on page 1
    cancel_ev = threading.Event()
    calls = 0

    def _cancel_on_second(txt: str, _s: str, _d: str) -> str:
        nonlocal calls
        calls += 1
        if calls >= 2:
            cancel_ev.set()
        return f"TR: {txt}"

    with pytest.raises(InterruptedError):
        translate_book_units(
            book,
            store,
            translate_fn=_cancel_on_second,
            source_lang="en",
            target_lang="fr",
            engine_name="Mock",
            cancel_event=cancel_ev,
        )
    assert 0 in store.list_translated_unit_indices(book.id, "fr")

    # Resume finishes remaining units without re-translating already cached units
    resume_summary = translate_book_units(
        book,
        store,
        translate_fn=lambda txt, _s, _d: f"TR: {txt}",
        source_lang="en",
        target_lang="fr",
        engine_name="Mock",
        skip_cached=True,
    )
    assert resume_summary["skipped_units"] >= 1
    assert len(store.list_translated_unit_indices(book.id, "fr")) == book.total_units

    # A forced refresh leaves a corrected paragraph intact and out of provider requests.
    page = store.load_translation(book.id, 0, "fr")
    assert page and page.source_blocks
    block = page.source_blocks[0]
    assert store.update_single_translated_block(book.id, 0, "fr", block.index, "Edited")
    requests = []
    translate_book_units(
        book, store, translate_fn=lambda text, *_: requests.append(text) or text,
        source_lang="en", target_lang="fr", skip_cached=False,
    )
    refreshed = store.load_translation(book.id, 0, "fr")
    assert refreshed and refreshed.translated_blocks[0].text == "Edited"
    assert requests and all(block.text not in request for request in requests)

    # Export bilingual EPUB + translated PDF + notes MD/JSON
    bi_epub = export_translated_epub(book, store, tmp_path / "out_bi.epub", target_lang="fr", bilingual=True)
    assert bi_epub.is_file() and bi_epub.stat().st_size > 0

    tr_pdf = export_translated_pdf(book, store, tmp_path / "out.pdf", target_lang="fr", bilingual=False)
    assert tr_pdf.is_file() and tr_pdf.stat().st_size > 0
    with pymupdf.open(str(tr_pdf)) as out_doc:
        assert len(out_doc) >= 1

    note = store.save_note(ReaderNote.create(book.id, "Key Scene", "Loved this scene.", unit_index=0, quote_text="Aria walked"))
    hl = store.add_highlight(ReaderHighlight.create(book.id, 0, "obsidian gate", color="blue"))
    md_out = export_notes_document(tmp_path / "notes.md", books={book.id: book}, notes=[note], highlights=[hl], fmt="md")
    assert "Chronicles of Arcadia" in md_out.read_text(encoding="utf-8")
    assert "obsidian gate" in md_out.read_text(encoding="utf-8")
    json_out = export_notes_document(tmp_path / "notes.json", books={book.id: book}, notes=[note], highlights=[hl], fmt="json")
    parsed_json = json.loads(json_out.read_text(encoding="utf-8"))
    assert parsed_json["notes"][0]["title"] == "Key Scene"


def test_retranslate_groups_and_protect_unselected_text() -> None:
    calls: list[str] = []

    def translate(text: str, _src: str, _dst: str) -> str:
        calls.append(text)
        return text.upper()

    def run(current: str, indices: list[int]) -> str:
        return retranslate_block_sentences(
            "One. Two. Three. Four. Five.", current, indices,
            translate_fn=translate, source_lang="en", target_lang="fr",
        )

    assert run("Un.  Deux. Trois.\nQuatre. Cinq.", [1, 2, 4]) == "Un.  TWO. THREE.\nQuatre. FIVE."
    assert calls == ["Two. Three.", "Five."]
    with pytest.raises(ValueError, match="Sentence counts"):
        run("Merged translation.", [1])
    assert len(calls) == 2


def test_reader_migrates_existing_books_and_preserves_pending_tasks(tmp_path: Path) -> None:
    path = tmp_path / "legacy.db"
    store = ReaderStore(path)
    book = store.upsert_book(ReaderBook(id="legacy", title="Saved book", tags=("keep",), current_unit=4))
    with closing(sqlite3.connect(path)) as conn, conn:
        for column in ("needs_ocr", "needs_translation", "ocr_output_path"):
            conn.execute(f"ALTER TABLE reader_books DROP COLUMN {column}")

    migrated = ReaderStore(path)
    assert migrated.get_book(book.id) == book
    migrated.upsert_book(replace(book, needs_ocr=True, needs_translation=True))
    migrated.complete_processing(book.id, "ocr_pdf")
    assert ReaderStore(path).get_book(book.id) == replace(book, needs_translation=True)
    migrated.complete_processing(book.id, "translate_book")
    assert migrated.get_book(book.id) == book


def test_store_update_bookmark_highlight_and_export_with_bookmarks(tmp_path: Path) -> None:
    store = ReaderStore(tmp_path / "reader_marks.db")
    book = store.upsert_book(ReaderBook(id="b1", title="Atlas", format="epub", total_units=4))
    bm = store.add_bookmark(ReaderBookmark.create(book.id, 1, scroll_ratio=0.45, label="Initial"))
    note = store.save_note(ReaderNote.create(book.id, "Chapter 2 Note", "Body text", unit_index=1))
    hl = store.add_highlight(
        ReaderHighlight.create(book.id, 1, "obsidian gate", color="yellow", target_lang="fr")
    )

    renamed = store.update_bookmark_label(bm.id, "After gate")
    assert renamed is not None and renamed.label == "After gate"
    assert store.update_bookmark_label("missing-id", "x") is None

    recolored = store.update_highlight(hl.id, color="pink", note_id=note.id)
    assert recolored is not None and recolored.color == "pink" and recolored.note_id == note.id
    unlinked = store.update_highlight(hl.id, clear_note=True)
    assert unlinked is not None and unlinked.note_id is None

    md_path = export_notes_document(
        tmp_path / "marks.md",
        books={book.id: book},
        notes=[note],
        highlights=[unlinked],
        bookmarks=[renamed],
        fmt="md",
    )
    md_text = md_path.read_text(encoding="utf-8")
    assert "BOOKMARK" in md_text and "After gate" in md_text and "obsidian gate" in md_text

    txt_path = export_notes_document(
        tmp_path / "marks.txt",
        books={book.id: book},
        notes=[note],
        highlights=[unlinked],
        bookmarks=[renamed],
        fmt="txt",
    )
    assert "Bookmarks:" in txt_path.read_text(encoding="utf-8")

    json_path = export_notes_document(
        tmp_path / "marks.json",
        books={book.id: book},
        notes=[note],
        highlights=[unlinked],
        bookmarks=[renamed],
        fmt="json",
    )
    parsed = json.loads(json_path.read_text(encoding="utf-8"))
    assert parsed["bookmarks"][0]["label"] == "After gate"
    assert parsed["highlights"][0]["color"] == "pink"


def test_scoped_search_book_options_unicode_regex_and_cancellation(tmp_path: Path) -> None:
    store = ReaderStore(tmp_path / "reader_search.db")

    ep_path = tmp_path / "search_book.epub"
    eb = epub.EpubBook()
    eb.set_identifier("search-book-1")
    eb.set_title("Search Book")
    eb.set_language("en")
    ch0 = epub.EpubHtml(title="Ch 1", file_name="c1.xhtml", lang="en")
    ch0.content = (
        "<html><body><p>Cafe 🔥 lighthouse kept another Lighthouse and lightening nearby 日本語テスト.</p></body></html>"
    )
    ch1 = epub.EpubHtml(title="Ch 2", file_name="c2.xhtml", lang="en")
    ch1.content = "<html><body><p>Second chapter untouched lighthouse note.</p></body></html>"
    ch2 = epub.EpubHtml(title="Ch 3", file_name="c3.xhtml", lang="en")
    ch2.content = "<html><body><p>Third chapter quiet sea.</p></body></html>"
    for ch in (ch0, ch1, ch2):
        eb.add_item(ch)
    eb.add_item(epub.EpubNcx())
    eb.add_item(epub.EpubNav())
    eb.spine = [ch0, ch1, ch2]
    epub.write_epub(str(ep_path), eb)

    imported = import_document(ep_path)
    book = store.upsert_book(replace(imported, target_langs=("fr",)))
    store.save_translation(
        TranslatedUnit(
            book_id=book.id,
            unit_index=0,
            target_lang="fr",
            source_blocks=(),
            translated_blocks=(TranslatedBlockItem(index=0, text="Le phare brillait près du phare."),),
            engine="Mock",
        )
    )
    store.save_translation(
        TranslatedUnit(
            book_id=book.id,
            unit_index=2,
            target_lang="fr",
            source_blocks=(),
            translated_blocks=(TranslatedBlockItem(index=0, text="La mer calme autour du phare."),),
            engine="Mock",
        )
    )

    # Scopes + repeated occurrences inside a single block
    both = search_book(book, store, "lighthouse", scope="both", target_lang="fr")
    assert len(both.matches) == 3  # 2 in ch0 + 1 in ch1
    assert both.untranslated_units == 1  # ch1 has no French cache
    ch0_hits = [m for m in both.matches if m.unit_index == 0]
    assert [m.occurrence_in_block for m in ch0_hits] == [0, 1]
    assert 0 <= ch0_hits[0].char_start < ch0_hits[0].char_end < ch0_hits[1].char_start
    for m in ch0_hits:
        assert m.snippet[m.snippet_match_start : m.snippet_match_end].lower() == "lighthouse"

    tr_only = search_book(book, store, "phare", scope="translated", target_lang="fr")
    assert len(tr_only.matches) == 3
    assert all(m.pane == "translated" and m.target_lang == "fr" for m in tr_only.matches)
    assert tr_only.untranslated_units == 1

    # Range = current chapter
    cur_only = search_book(book, store, "lighthouse", scope="original", search_range="current", current_unit=1)
    assert len(cur_only.matches) == 1 and cur_only.matches[0].unit_index == 1

    # Case-sensitive & whole-word (excludes "lightening" and "Lighthouse")
    cs = search_book(book, store, "lighthouse", scope="original", case_sensitive=True, whole_word=True)
    assert len(cs.matches) == 2 and all(m.snippet[m.snippet_match_start : m.snippet_match_end] == "lighthouse" for m in cs.matches)

    cjk = search_book(book, store, "日本語", scope="original", whole_word=True)
    assert len(cjk.matches) == 1 and cjk.matches[0].snippet[cjk.matches[0].snippet_match_start : cjk.matches[0].snippet_match_end] == "日本語"

    # Safe regex validation & search
    assert validate_safe_regex("(a+)+") is not None
    bad_re = search_book(book, store, "(a+)+", use_regex=True)
    assert bad_re.error and not bad_re.matches
    syn_err = search_book(book, store, "[unclosed", use_regex=True)
    assert syn_err.error and not syn_err.matches
    good_re = search_book(book, store, r"light\w+", scope="original", use_regex=True)
    assert len(good_re.matches) == 4

    # Cancellation
    cancel = threading.Event()
    cancel.set()
    cancelled = search_book(book, store, "lighthouse", cancel_event=cancel)
    assert cancelled.cancelled is True

    # Scanned PDF reports empty_source_units cleanly without invoking OCR
    scanned_path = tmp_path / "scanned.pdf"
    doc = pymupdf.open()
    page0 = doc.new_page(width=200, height=200)
    img = Image.new("RGB", (40, 40), color="white")
    img_path = tmp_path / "blank.png"
    img.save(img_path)
    page0.insert_image(pymupdf.Rect(10, 10, 50, 50), filename=str(img_path))
    doc.save(scanned_path)
    doc.close()
    scanned_book = store.upsert_book(import_document(scanned_path))
    scanned_res = search_book(scanned_book, store, "anything", scope="original")
    assert scanned_res.matches == [] and scanned_res.empty_source_units == 1
