"""Standalone translated/bilingual EPUB, PDF, and Markdown/JSON Notes exporters."""

from __future__ import annotations

import html
import json
from collections.abc import Sequence
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from screen_translate.core.reader.documents import DocumentReader
from screen_translate.core.reader.models import (
    BOOK_STATUS_LABELS,
    ReaderBook,
    ReaderBookmark,
    ReaderHighlight,
    ReaderNote,
)
from screen_translate.core.reader.store import ReaderStore


def _atomic_write_text(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp: Path | None = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as writer:
            tmp = Path(writer.name)
            writer.write(text)
        tmp.replace(path)
        return path
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def export_translated_epub(
    book: ReaderBook,
    store: ReaderStore,
    output_path: Path,
    *,
    target_lang: str,
    bilingual: bool = False,
) -> Path:
    """Export an EPUB (or reflowed PDF converted into EPUB) with cached translations embedded."""
    if book.format != "epub":
        return _export_blocks_as_epub(book, store, output_path, target_lang=target_lang, bilingual=bilingual)

    from bs4 import BeautifulSoup, Tag
    from ebooklib import ITEM_DOCUMENT, epub

    ep = epub.read_epub(str(book.effective_read_path), options={"ignore_ncx": False})
    spine_ids = [iid for iid, _lin in ep.spine]
    by_id = {item.get_id(): item for item in ep.get_items_of_type(ITEM_DOCUMENT)}
    chapters = [by_id[iid] for iid in spine_ids if iid in by_id] or list(ep.get_items_of_type(ITEM_DOCUMENT))

    semantic_tags = ("h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "blockquote", "pre", "dt", "dd")
    semantic_set = set(semantic_tags)

    for unit_idx, item in enumerate(chapters):
        cached = store.load_translation(book.id, unit_idx, target_lang)
        if cached is None or not cached.translated_blocks:
            continue
        soup = BeautifulSoup(item.get_content(), "html.parser")
        root = soup.body if soup.body is not None else soup
        nodes: list[Tag] = []
        for node in root.find_all(list(semantic_tags)):
            if not isinstance(node, Tag):
                continue
            if any(p.name in semantic_set for p in node.parents if isinstance(p, Tag)):
                continue
            if node.get_text(" ", strip=True):
                nodes.append(node)

        trans_by_idx = {tb.index: tb.text for tb in cached.translated_blocks}
        for block_idx, node in enumerate(nodes):
            translated_text = trans_by_idx.get(block_idx, "").strip()
            if not translated_text:
                continue
            if bilingual:
                trans_tag = soup.new_tag("p")
                trans_tag["class"] = "st-translation"
                trans_tag["style"] = "opacity:0.86;border-left:3px solid #00a8e8;padding-left:8px;margin-top:4px;"
                trans_tag.string = translated_text
                node.insert_after(trans_tag)
            else:
                node.clear()
                node.string = translated_text

        item.set_content(str(soup).encode("utf-8"))

    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp: Path | None = None
    try:
        with NamedTemporaryFile(dir=output_path.parent, suffix=".epub", delete=False) as holder:
            tmp = Path(holder.name)
        epub.write_epub(str(tmp), ep)
        tmp.replace(output_path)
        return output_path
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def _export_blocks_as_epub(
    book: ReaderBook,
    store: ReaderStore,
    output_path: Path,
    *,
    target_lang: str,
    bilingual: bool = False,
) -> Path:
    from ebooklib import epub

    ep = epub.EpubBook()
    ep.set_identifier(book.id)
    ep.set_title(f"{book.title} ({target_lang.upper()})")
    ep.set_language(target_lang or "en")
    if book.author:
        ep.add_author(book.author)

    chapters: list[epub.EpubHtml] = []
    with DocumentReader(book) as doc:
        for unit_idx in range(doc.unit_count()):
            cached = store.load_translation(book.id, unit_idx, target_lang)
            src_blocks = cached.source_blocks if cached is not None else tuple(doc.extract_unit_blocks(unit_idx))
            trans_map = {t.index: t.text for t in cached.translated_blocks} if cached is not None else {}

            parts = [f"<h2>{html.escape(doc.unit_label(unit_idx))}</h2>"]
            for b in src_blocks:
                t_text = trans_map.get(b.index, "").strip()
                if bilingual:
                    parts.append(f"<p>{html.escape(b.text)}</p>")
                    if t_text:
                        parts.append(
                            f"<p style='opacity:0.86;border-left:3px solid #00a8e8;padding-left:8px;'>{html.escape(t_text)}</p>"
                        )
                else:
                    display = t_text or b.text
                    parts.append(f"<p>{html.escape(display)}</p>")

            ch = epub.EpubHtml(
                title=doc.unit_label(unit_idx),
                file_name=f"unit_{unit_idx + 1:04d}.xhtml",
                lang=target_lang or "en",
            )
            ch.content = f"<html><body>{''.join(parts)}</body></html>"
            ep.add_item(ch)
            chapters.append(ch)

    ep.toc = tuple(chapters)
    ep.add_item(epub.EpubNcx())
    ep.add_item(epub.EpubNav())
    ep.spine = ["nav", *chapters]

    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp: Path | None = None
    try:
        with NamedTemporaryFile(dir=output_path.parent, suffix=".epub", delete=False) as holder:
            tmp = Path(holder.name)
        epub.write_epub(str(tmp), ep)
        tmp.replace(output_path)
        return output_path
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def export_translated_pdf(
    book: ReaderBook,
    store: ReaderStore,
    output_path: Path,
    *,
    target_lang: str,
    bilingual: bool = False,
) -> Path:
    """Render cached translations (or bilingual pairs) cleanly into a standalone PDF via PyMuPDF Story."""
    import pymupdf

    sections: list[str] = [
        f"<h1>{html.escape(book.title)}</h1>",
        f"<p style='color:#666;'>{html.escape(book.author)} · {html.escape(target_lang.upper())}</p><hr/>",
    ]
    with DocumentReader(book) as doc:
        for unit_idx in range(doc.unit_count()):
            cached = store.load_translation(book.id, unit_idx, target_lang)
            src_blocks = cached.source_blocks if cached is not None else tuple(doc.extract_unit_blocks(unit_idx))
            trans_map = {t.index: t.text for t in cached.translated_blocks} if cached is not None else {}
            if not src_blocks and not trans_map:
                continue
            sections.append(f"<h3>{html.escape(doc.unit_label(unit_idx))}</h3>")
            for b in src_blocks:
                t_text = trans_map.get(b.index, "").strip()
                if bilingual:
                    sections.append(f"<p>{html.escape(b.text)}</p>")
                    if t_text:
                        sections.append(f"<p class='trans'>{html.escape(t_text)}</p>")
                else:
                    sections.append(f"<p>{html.escape(t_text or b.text)}</p>")

    html_doc = (
        "<html><head><style>"
        "body { font-family: sans-serif; font-size: 11pt; line-height: 1.5; }"
        ".trans { color: #1d4ed8; margin-left: 10px; border-left: 2px solid #38bdf8; padding-left: 8px; }"
        "h1 { font-size: 18pt; } h3 { font-size: 12pt; color: #555; margin-top: 14px; }"
        "</style></head><body>"
        f"{''.join(sections)}</body></html>"
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp: Path | None = None
    writer: Any = None
    try:
        with NamedTemporaryFile(dir=output_path.parent, suffix=".pdf", delete=False) as holder:
            tmp = Path(holder.name)
        fitz_mod: Any = pymupdf
        story = fitz_mod.Story(html=html_doc)
        writer = fitz_mod.DocumentWriter(str(tmp))
        mediabox = fitz_mod.paper_rect("a4")
        where = fitz_mod.Rect(42, 48, mediabox.width - 42, mediabox.height - 48)
        more = True
        while more:
            device = writer.begin_page(mediabox)
            more, _filled = story.place(where)
            story.draw(device, None)
            writer.end_page()
        writer.close()
        writer = None
        story = None
        tmp.replace(output_path)
        return output_path
    finally:
        writer = None
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def export_notes_document(
    output_path: Path,
    *,
    books: dict[str, ReaderBook],
    notes: list[ReaderNote],
    highlights: list[ReaderHighlight],
    bookmarks: Sequence[ReaderBookmark] = (),
    fmt: str = "md",
) -> Path:
    """Export notes, bookmarks, and color highlights grouped by book to ``.md``, ``.txt``, or ``.json``."""
    fmt_clean = fmt.strip().lower().lstrip(".")

    if fmt_clean == "json":
        payload = {
            "books": {
                bid: {
                    "title": b.title,
                    "author": b.author,
                    "format": b.format,
                    "status": b.status,
                }
                for bid, b in books.items()
            },
            "notes": [
                {
                    "id": n.id,
                    "book_id": n.book_id,
                    "title": n.title,
                    "unit_index": n.unit_index,
                    "quote_text": n.quote_text,
                    "content_md": n.content_md,
                    "updated_at": n.updated_at,
                }
                for n in notes
            ],
            "highlights": [
                {
                    "id": h.id,
                    "book_id": h.book_id,
                    "unit_index": h.unit_index,
                    "color": h.color,
                    "selected_text": h.selected_text,
                    "target_lang": h.target_lang,
                    "note_id": h.note_id,
                    "created_at": h.created_at,
                }
                for h in highlights
            ],
            "bookmarks": [
                {
                    "id": b.id,
                    "book_id": b.book_id,
                    "unit_index": b.unit_index,
                    "scroll_ratio": b.scroll_ratio,
                    "label": b.label,
                    "created_at": b.created_at,
                }
                for b in bookmarks
            ],
        }
        return _atomic_write_text(output_path, json.dumps(payload, indent=2, ensure_ascii=False))

    notes_by_book: dict[str, list[ReaderNote]] = {}
    for n in notes:
        notes_by_book.setdefault(n.book_id, []).append(n)
    hl_by_book: dict[str, list[ReaderHighlight]] = {}
    for h in highlights:
        hl_by_book.setdefault(h.book_id, []).append(h)
    bm_by_book: dict[str, list[ReaderBookmark]] = {}
    for bm in bookmarks:
        bm_by_book.setdefault(bm.book_id, []).append(bm)

    book_ids = list(dict.fromkeys([*notes_by_book.keys(), *hl_by_book.keys(), *bm_by_book.keys()]))
    lines: list[str] = []
    is_md = fmt_clean != "txt"
    for bid in book_ids:
        book = books.get(bid)
        title = book.title if book else bid
        unit_prefix = "Page" if (book and book.format == "pdf") else "Chapter"
        status_label = BOOK_STATUS_LABELS.get(book.status, book.status) if book else ""
        if is_md:
            lines.append(f"# {title}")
            if book and (book.author or status_label):
                lines.append(f"*{book.author or 'Unknown author'} — {status_label}*")
            lines.append("")
        else:
            lines.append(f"=== {title} ===")
            lines.append("")

        book_bms = bm_by_book.get(bid, [])
        if book_bms:
            lines.append("## Bookmarks" if is_md else "Bookmarks:")
            for bm in book_bms:
                loc = f"{unit_prefix} {bm.unit_index + 1}"
                pct = f" ({round(max(0.0, min(1.0, bm.scroll_ratio)) * 100)}%)" if bm.scroll_ratio > 0 else ""
                lbl = f" — {bm.label}" if bm.label else ""
                if is_md:
                    lines.append(f"- **[BOOKMARK · {loc}{pct}]**{lbl}")
                else:
                    lines.append(f"  * [BOOKMARK | {loc}{pct}]{lbl}")
            lines.append("")

        for note in notes_by_book.get(bid, []):
            loc = f"{unit_prefix} {note.unit_index + 1}" if note.unit_index >= 0 else "Book Note"
            heading = note.title or loc
            lines.append(f"## {heading} ({loc})" if is_md else f"- {heading} [{loc}]")
            if note.quote_text:
                lines.append(f"> {note.quote_text}" if is_md else f'  Quote: "{note.quote_text}"')
            if note.content_md.strip():
                lines.append(note.content_md.strip())
            lines.append("")

        book_hls = hl_by_book.get(bid, [])
        if book_hls:
            lines.append("## Highlights" if is_md else "Highlights:")
            for hl in book_hls:
                loc = f"{unit_prefix} {hl.unit_index + 1}"
                if is_md:
                    lines.append(f"- **[{hl.color.upper()} · {loc}]** {hl.selected_text}")
                else:
                    lines.append(f"  * [{hl.color.upper()} | {loc}] {hl.selected_text}")
            lines.append("")

    return _atomic_write_text(output_path, "\n".join(lines).rstrip() + "\n")
