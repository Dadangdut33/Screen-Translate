"""Unified PDF & EPUB document import, metadata/cover extraction, and page reading."""

from __future__ import annotations

import hashlib
import math
import posixpath
import re
import shutil
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any
from urllib.parse import unquote
from uuid import uuid4

from screen_translate.config.settings import SettingsManager, resolve_settings_directory
from screen_translate.core.dictionary import detect_word_language
from screen_translate.core.reader.models import (
    SUPPORTED_BOOK_EXTENSIONS,
    BookSearchMatch,
    ReaderBlock,
    ReaderBook,
    TOCEntry,
    normalize_storage_mode,
    utc_now_iso,
)
from screen_translate.core.reader.reflow import (
    detect_repeating_margin_lines,
    extract_epub_chapter_blocks,
    extract_pdf_page_blocks,
    is_cjk_char,
)
from screen_translate.core.reader.store import ReaderStore


def resolve_reader_root(settings: SettingsManager | None = None) -> Path:
    """Return the managed Reader root directory (library, covers, outputs)."""
    custom = str(settings.get("reader_library_dir", "") or "").strip() if settings is not None else ""
    base = Path(custom).expanduser() if custom else (resolve_settings_directory() / "reader")
    base.mkdir(parents=True, exist_ok=True)
    return base


def compute_file_sha256(path: Path) -> str:
    """Compute SHA-256 hex digest of *path* in chunks."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def is_book_missing(book: ReaderBook) -> bool:
    """Return True if *book*'s primary file path no longer exists on disk."""
    return not book.file_path or not Path(book.file_path).is_file()


def _detect_sample_language(sample_text: str) -> str:
    cleaned = " ".join(sample_text.split()).strip()
    if not cleaned:
        return "auto"
    lang = detect_word_language(cleaned[:500])
    return lang or "auto"


def _save_cover_png_bytes(data: bytes, dest: Path) -> str:
    try:
        from io import BytesIO

        from PIL import Image

        dest.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(BytesIO(data)) as img:
            rgb = img.convert("RGB")
            rgb.thumbnail((360, 520), Image.Resampling.LANCZOS)
            rgb.save(dest, format="PNG", optimize=True)
        return str(dest)
    except Exception:
        return ""


def _extract_epub_metadata_and_cover(path: Path, cover_dest: Path) -> tuple[str, str, int, str, str]:
    import pymupdf
    from ebooklib import ITEM_COVER, ITEM_DOCUMENT, ITEM_IMAGE, epub

    fitz_mod: Any = pymupdf
    book = epub.read_epub(str(path), options={"ignore_ncx": True})

    def _meta(name: str) -> str:
        values = book.get_metadata("DC", name)
        if values and values[0]:
            return str(values[0][0] or "").strip()
        return ""

    title = _meta("title") or path.stem
    author = _meta("creator")
    dc_lang = _meta("language").split("-")[0].strip().lower()

    spine_ids = [item_id for item_id, _linear in book.spine]
    items_by_id = {item.get_id(): item for item in book.get_items_of_type(ITEM_DOCUMENT)}
    chapter_items = [items_by_id[iid] for iid in spine_ids if iid in items_by_id]
    if not chapter_items:
        chapter_items = list(book.get_items_of_type(ITEM_DOCUMENT))

    sample_chunks: list[str] = []
    for item in chapter_items[:3]:
        raw_content = item.get_content()
        raw_bytes = raw_content.encode("utf-8") if isinstance(raw_content, str) else bytes(raw_content)
        blocks = extract_epub_chapter_blocks(raw_bytes)
        sample_chunks.extend(b.text for b in blocks[:8])
        if sum(len(s) for s in sample_chunks) >= 400:
            break
    detected_lang = dc_lang or _detect_sample_language(" ".join(sample_chunks))

    cover_path = ""
    cover_items = list(book.get_items_of_type(ITEM_COVER))
    if not cover_items:
        cover_meta = book.get_metadata("OPF", "cover")
        cover_id = cover_meta[0][1].get("content", "") if cover_meta and isinstance(cover_meta[0][1], dict) else ""
        for item in book.get_items_of_type(ITEM_IMAGE):
            if cover_id and item.get_id() == cover_id:
                cover_items = [item]
                break
            if "cover" in (item.get_name() or "").casefold():
                cover_items.append(item)
                break
    if cover_items:
        cov_raw = cover_items[0].get_content()
        cov_bytes = cov_raw.encode("utf-8") if isinstance(cov_raw, str) else bytes(cov_raw)
        cover_path = _save_cover_png_bytes(cov_bytes, cover_dest)

    if not cover_path:
        try:
            with fitz_mod.open(str(path)) as fdoc:
                if len(fdoc) > 0:
                    pix = fdoc[0].get_pixmap(dpi=110, alpha=False)
                    cover_path = _save_cover_png_bytes(bytes(pix.tobytes("png")), cover_dest)
        except Exception:
            pass

    return title, author, len(chapter_items), detected_lang or "auto", cover_path


def _extract_pdf_metadata_and_cover(path: Path, cover_dest: Path) -> tuple[str, str, int, bool, str, str]:
    import pymupdf

    fitz_mod: Any = pymupdf
    with fitz_mod.open(str(path)) as doc:
        meta = doc.metadata or {}
        title = str(meta.get("title") or "").strip() or path.stem
        author = str(meta.get("author") or "").strip()
        total_pages = len(doc)

        sample_chunks: list[str] = []
        selectable_chars = 0
        for page_idx in range(min(5, total_pages)):
            txt = doc[page_idx].get_text("text").strip()
            selectable_chars += len(txt)
            if txt:
                sample_chunks.append(txt[:400])
        has_selectable = selectable_chars >= 20
        detected_lang = _detect_sample_language(" ".join(sample_chunks))

        cover_path = ""
        if total_pages > 0:
            try:
                pix = doc[0].get_pixmap(dpi=120, alpha=False)
                cover_path = _save_cover_png_bytes(pix.tobytes("png"), cover_dest)
            except Exception:
                cover_path = ""

    return title, author, total_pages, has_selectable, detected_lang, cover_path


def import_document(
    source_path: Path,
    *,
    settings: SettingsManager | None = None,
    storage_mode: str = "link",
    book_id: str | None = None,
    category_id: str | None = None,
    preview_dir: Path | None = None,
) -> ReaderBook:
    """Inspect a PDF or EPUB, optionally copy/move into managed library, and return a ``ReaderBook``."""
    src = Path(source_path).expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(f"File not found: {source_path}")
    ext = src.suffix.casefold()
    if ext not in SUPPORTED_BOOK_EXTENSIONS:
        raise ValueError(f"Unsupported book format '{src.suffix}'. Expected .pdf or .epub.")

    mode = normalize_storage_mode(storage_mode)
    ident = (book_id or uuid4().hex).strip()
    cover_dir = preview_dir if preview_dir is not None else resolve_reader_root(settings) / "covers"
    cover_dest = cover_dir / f"{ident}.png"
    final_path = src
    file_hash = compute_file_sha256(final_path)
    if ext == ".epub":
        title, author, total_units, source_lang, cover_path = _extract_epub_metadata_and_cover(final_path, cover_dest)
        has_selectable = True
        fmt = "epub"
    else:
        title, author, total_units, has_selectable, source_lang, cover_path = _extract_pdf_metadata_and_cover(
            final_path, cover_dest
        )
        fmt = "pdf"

    book = ReaderBook(
        id=ident,
        title=title,
        author=author,
        format=fmt,
        file_path=str(final_path),
        storage_mode=mode,
        file_hash=file_hash,
        cover_path=cover_path,
        category_id=category_id,
        status="planning",
        source_lang=source_lang,
        total_units=total_units,
        has_selectable_text=has_selectable,
        created_at=utc_now_iso(),
    )

    return book if preview_dir is not None else store_import_file(book, mode, settings)


def store_import_file(book: ReaderBook, mode: str, settings: SettingsManager | None) -> ReaderBook:
    """Apply storage choice only after the user has reviewed the document."""
    root = resolve_reader_root(settings)
    src = Path(book.file_path)
    mode = normalize_storage_mode(mode)
    if book.cover_path:
        cover = root / "covers" / f"{book.id}.png"
        if Path(book.cover_path) != cover:
            cover.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(book.cover_path, cover)
            book = replace(book, cover_path=str(cover))
    if mode in {"copy", "move"}:
        target = root / "library" / book.id / src.name
        target.parent.mkdir(parents=True, exist_ok=True)
        if src != target:
            if mode == "copy":
                shutil.copy2(src, target)
            else:
                shutil.move(str(src), str(target))
        src = target
    return replace(book, file_path=str(src), storage_mode=mode)


def relink_book_file(store: ReaderStore, book_id: str, new_path: Path) -> ReaderBook:
    """Relink a missing book to *new_path* while keeping notes, translations, and reading state."""
    existing = store.get_book(book_id)
    if existing is None:
        raise ValueError(f"Book not found: {book_id}")
    resolved = Path(new_path).expanduser().resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"File not found: {new_path}")
    ext = resolved.suffix.casefold()
    if ext != f".{existing.format}":
        raise ValueError(f"Expected a .{existing.format} file for '{existing.title}'.")

    new_hash = compute_file_sha256(resolved)
    has_selectable = existing.has_selectable_text
    total_units = existing.total_units
    if existing.format == "pdf":
        import pymupdf

        fitz_mod: Any = pymupdf
        with fitz_mod.open(str(resolved)) as doc:
            total_units = len(doc)
            selectable_chars = sum(len(doc[i].get_text("text").strip()) for i in range(min(5, total_units)))
            has_selectable = selectable_chars >= 20

    updated = replace(
        existing,
        file_path=str(resolved),
        file_hash=new_hash,
        total_units=total_units,
        current_unit=min(existing.current_unit, max(0, total_units - 1)),
        has_selectable_text=has_selectable,
    )
    return store.upsert_book(updated)


class DocumentReader:
    """Lazy, unified reader wrapper over a PDF or EPUB document."""

    def __init__(self, book: ReaderBook) -> None:
        self.book = book
        self._lock = threading.RLock()
        self._fitz_doc: Any = None
        self._epub_book: Any = None
        self._epub_chapters: list[Any] = []
        self._epub_href_to_unit: dict[str, int] = {}
        self._repeating_margins: set[str] | None = None
        self._epub_page_map: tuple[list[int], int] | None = None
        self._open()

    def _open(self) -> None:
        target = self.book.effective_read_path
        if not target.is_file():
            raise FileNotFoundError(f"Book file is missing: {target}")
        if self.book.format == "pdf":
            import pymupdf

            fitz_mod: Any = pymupdf
            self._fitz_doc = fitz_mod.open(str(target))
        else:
            from ebooklib import ITEM_DOCUMENT, epub

            ep = epub.read_epub(str(target), options={"ignore_ncx": True})
            self._epub_book = ep
            spine_ids = [iid for iid, _lin in ep.spine]
            by_id = {item.get_id(): item for item in ep.get_items_of_type(ITEM_DOCUMENT)}
            chapters = [by_id[iid] for iid in spine_ids if iid in by_id]
            if not chapters:
                chapters = list(ep.get_items_of_type(ITEM_DOCUMENT))
            self._epub_chapters = chapters
            self._epub_href_to_unit = {}
            for idx, ch in enumerate(chapters):
                name = str(ch.get_name() or "").split("#", 1)[0]
                if name:
                    self._epub_href_to_unit[name] = idx
                    self._epub_href_to_unit[Path(name).name] = idx

    def close(self) -> None:
        with self._lock:
            if self._fitz_doc is not None:
                try:
                    self._fitz_doc.close()
                except Exception:
                    pass
                self._fitz_doc = None
            self._epub_book = None
            self._epub_chapters = []
            self._epub_page_map = None

    def __enter__(self) -> DocumentReader:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def unit_count(self) -> int:
        with self._lock:
            if self._fitz_doc is not None:
                return len(self._fitz_doc)
            return len(self._epub_chapters)

    def toc(self) -> list[TOCEntry]:
        with self._lock:
            if self._fitz_doc is not None:
                out: list[TOCEntry] = []
                for row in self._fitz_doc.get_toc(simple=True):
                    if len(row) >= 3:
                        level, title, page_num = int(row[0]), str(row[1]), int(row[2])
                        out.append(
                            TOCEntry(
                                title=title.strip() or f"Page {page_num}",
                                unit_index=max(0, page_num - 1),
                                level=max(0, level - 1),
                            )
                        )
                return out

            out_epub: list[TOCEntry] = []
            if self._epub_book is not None:
                def _walk(items: Any, level: int = 0) -> None:
                    for node in items:
                        if isinstance(node, tuple | list):
                            if len(node) == 2 and not isinstance(node[0], tuple | list) and isinstance(node[1], list):
                                _walk([node[0]], level)
                                _walk(node[1], level + 1)
                            else:
                                _walk(node, level)
                        else:
                            title = str(getattr(node, "title", "") or "").strip()
                            href = str(getattr(node, "href", "") or "").split("#", 1)[0]
                            unit = self._epub_href_to_unit.get(href)
                            if unit is None and href:
                                unit = self._epub_href_to_unit.get(Path(href).name)
                            if title:
                                out_epub.append(TOCEntry(title=title, unit_index=max(0, int(unit or 0)), level=level))

                _walk(self._epub_book.toc)
            if not out_epub:
                for idx in range(len(self._epub_chapters)):
                    out_epub.append(TOCEntry(title=f"Chapter {idx + 1}", unit_index=idx, level=0))
            return out_epub

    def unit_label(self, unit_index: int) -> str:
        prefix = "Page" if self.book.format == "pdf" else "Chapter"
        return f"{prefix} {unit_index + 1}"

    def extract_unit_blocks(
        self,
        unit_index: int,
        *,
        reflow_mode: str = "auto",
        strip_headers_footers: bool = True,
        cross_page_merge: bool = False,
    ) -> list[ReaderBlock]:
        with self._lock:
            if self._fitz_doc is not None:
                if strip_headers_footers and self._repeating_margins is None:
                    self._repeating_margins = detect_repeating_margin_lines(self._fitz_doc)
                return extract_pdf_page_blocks(
                    self._fitz_doc,
                    unit_index,
                    reflow_mode=reflow_mode,
                    strip_headers_footers=strip_headers_footers,
                    cross_page_merge=cross_page_merge,
                    repeating_patterns=self._repeating_margins if strip_headers_footers else set(),
                )
            if 0 <= unit_index < len(self._epub_chapters):
                content = self._epub_chapters[unit_index].get_content()
                return extract_epub_chapter_blocks(content, reflow_mode=reflow_mode)
            return []

    def extract_epub_chapter_images(
        self,
        unit_index: int,
        *,
        max_images: int = 8,
        max_bytes: int = 12 * 1024 * 1024,
    ) -> list[tuple[str, bytes]]:
        """Extract inline chapter images referenced by ``<img>`` or SVG ``<image>`` tags."""
        with self._lock:
            if self._epub_book is None or not (0 <= unit_index < len(self._epub_chapters)):
                return []
            try:
                from bs4 import BeautifulSoup
            except Exception:
                return []

            chapter = self._epub_chapters[unit_index]
            raw_content = chapter.get_content()
            html_bytes = raw_content.encode("utf-8") if isinstance(raw_content, str) else bytes(raw_content)
            soup = BeautifulSoup(html_bytes, "html.parser")

            raw_srcs: list[str] = []
            for img_tag in soup.find_all("img"):
                if src := str(img_tag.get("src") or "").strip():
                    raw_srcs.append(src)
            for svg_img in soup.find_all("image"):
                src = str(svg_img.get("xlink:href") or svg_img.get("href") or "").strip()
                if src:
                    raw_srcs.append(src)
            if not raw_srcs:
                return []

            chapter_href = str(chapter.get_name() or "").replace("\\", "/")
            base_dir = posixpath.dirname(chapter_href)
            items_by_name: dict[str, Any] = {}
            items_by_basename: dict[str, Any] = {}
            for item in self._epub_book.get_items():
                name = str(item.get_name() or "").replace("\\", "/")
                if name:
                    items_by_name[name.casefold()] = item
                    items_by_basename.setdefault(posixpath.basename(name).casefold(), item)

            results: list[tuple[str, bytes]] = []
            seen_keys: set[str] = set()
            for src in raw_srcs:
                if len(results) >= max_images:
                    break
                rel = unquote(src.split("#", 1)[0].split("?", 1)[0]).replace("\\", "/")
                if not rel or rel.startswith("data:") or rel.startswith("http"):
                    continue
                joined = posixpath.normpath(posixpath.join(base_dir, rel) if base_dir else rel).lstrip("./")
                item = items_by_name.get(joined.casefold()) or items_by_basename.get(posixpath.basename(rel).casefold())
                if item is None:
                    continue
                key = f"epub://{unit_index}/{item.get_name()}"
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                raw_img = item.get_content()
                img_bytes = raw_img.encode("utf-8") if isinstance(raw_img, str) else bytes(raw_img)
                if not img_bytes or len(img_bytes) > max_bytes:
                    continue
                results.append((key, img_bytes))
            return results

    def render_pdf_page(self, unit_index: int, *, dpi: int = 150) -> Any:
        """Render a PDF page as a PIL RGB Image (returns ``None`` for EPUB)."""
        with self._lock:
            if self._fitz_doc is None or not 0 <= unit_index < len(self._fitz_doc):
                return None
            from io import BytesIO

            from PIL import Image

            pix = self._fitz_doc[unit_index].get_pixmap(dpi=max(72, min(400, int(dpi))), alpha=False)
            with Image.open(BytesIO(pix.tobytes("png"))) as img:
                return img.convert("RGB")

    def render_pdf_page_rgb(
        self,
        unit_index: int,
        *,
        target_width: int,
    ) -> tuple[bytes, int, int, int] | None:
        """Render a PDF page directly to raw RGB bytes without PNG encode/decode overhead."""
        with self._lock:
            if self._fitz_doc is None or not 0 <= unit_index < len(self._fitz_doc):
                return None
            import pymupdf

            fitz_mod: Any = pymupdf
            page = self._fitz_doc[unit_index]
            page_w = max(1.0, float(page.rect.width))
            scale = max(0.08, min(3.5, float(target_width) / page_w))
            pix = page.get_pixmap(matrix=fitz_mod.Matrix(scale, scale), colorspace=fitz_mod.csRGB, alpha=False)
            return (bytes(pix.samples), int(pix.width), int(pix.height), int(pix.stride))

    def pdf_page_size(self, unit_index: int) -> tuple[float, float] | None:
        with self._lock:
            if self._fitz_doc is None or not 0 <= unit_index < len(self._fitz_doc):
                return None
            rect = self._fitz_doc[unit_index].rect
            return (float(rect.width), float(rect.height))

    def all_pdf_page_sizes(self) -> list[tuple[float, float]]:
        """Return ``(width, height)`` in points for every PDF page cleanly."""
        with self._lock:
            if self._fitz_doc is None:
                return []
            return [(float(p.rect.width), float(p.rect.height)) for p in self._fitz_doc]

    def epub_virtual_page_map(self) -> tuple[list[int], int]:
        """Compute virtual page offsets per EPUB chapter ``(starts, total_pages)``."""
        with self._lock:
            if self._epub_page_map is not None:
                return self._epub_page_map
            if self._fitz_doc is not None:
                total = len(self._fitz_doc)
                res = (list(range(total)), total)
                self._epub_page_map = res
                return res
            starts: list[int] = []
            cursor = 0
            tag_re = re.compile(r"<[^>]+>")
            for ch in self._epub_chapters:
                starts.append(cursor)
                raw = ch.get_content()
                txt = raw.decode("utf-8", errors="ignore") if isinstance(raw, bytes) else str(raw)
                plain = tag_re.sub(" ", txt)
                weight = 0.0
                for c in plain:
                    if not c.isspace():
                        weight += 2.5 if is_cjk_char(c) else 1.0
                pages = max(1, math.ceil(weight / 1600.0))
                cursor += pages
            res = (starts, max(1, cursor) if self._epub_chapters else 0)
            self._epub_page_map = res
            return res

    def search_original(
        self,
        query: str,
        *,
        reflow_mode: str = "auto",
        max_results: int = 100,
    ) -> list[BookSearchMatch]:
        needle = query.strip().casefold()
        if not needle:
            return []
        matches: list[BookSearchMatch] = []
        for unit_idx in range(self.unit_count()):
            blocks = self.extract_unit_blocks(unit_idx, reflow_mode=reflow_mode)
            for block in blocks:
                pos = block.text.casefold().find(needle)
                if pos >= 0:
                    start = max(0, pos - 30)
                    end = min(len(block.text), pos + len(needle) + 50)
                    matches.append(
                        BookSearchMatch(
                            unit_index=unit_idx,
                            block_index=block.index,
                            pane="original",
                            snippet=block.text[start:end].replace("\n", " "),
                        )
                    )
                    if len(matches) >= max_results:
                        return matches
        return matches


def open_document(book: ReaderBook) -> DocumentReader:
    """Open a ``DocumentReader`` context manager for *book*."""
    return DocumentReader(book)
