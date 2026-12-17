"""Data models and constants for the Screen Translate PDF/EPUB Reader."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

BOOK_STATUSES: tuple[str, ...] = ("planning", "reading", "completed", "on_hold", "dropped")
BOOK_STATUS_LABELS: dict[str, str] = {
    "planning": "Planning",
    "reading": "Reading",
    "completed": "Completed",
    "on_hold": "On Hold",
    "dropped": "Dropped",
}
HIGHLIGHT_COLORS: tuple[str, ...] = ("yellow", "green", "blue", "pink")
REFLOW_MODES: tuple[str, ...] = ("auto", "preserve", "block")
STORAGE_MODES: tuple[str, ...] = ("link", "copy", "move")
SUPPORTED_BOOK_EXTENSIONS: frozenset[str] = frozenset({".pdf", ".epub"})


def utc_now_iso() -> str:
    """Return a clean UTC ISO-8601 timestamp string."""
    return datetime.now(UTC).isoformat(timespec="seconds")


def normalize_book_status(value: object) -> str:
    raw = str(value or "").strip().lower()
    return raw if raw in BOOK_STATUSES else "planning"


def normalize_storage_mode(value: object) -> str:
    raw = str(value or "").strip().lower()
    return raw if raw in STORAGE_MODES else "link"


def normalize_highlight_color(value: object) -> str:
    raw = str(value or "").strip().lower()
    return raw if raw in HIGHLIGHT_COLORS else "yellow"


def normalize_reflow_mode(value: object) -> str:
    raw = str(value or "").strip().lower()
    return raw if raw in REFLOW_MODES else "auto"


@dataclass(frozen=True)
class ReaderCategory:
    id: str
    name: str
    position: int = 0
    color: str = ""

    @classmethod
    def create(cls, name: str, *, position: int = 0, color: str = "") -> ReaderCategory:
        return cls(
            id=uuid4().hex,
            name=name.strip(),
            position=max(0, int(position)),
            color=color.strip(),
        )


@dataclass(frozen=True)
class ReaderBook:
    id: str
    title: str
    author: str = ""
    format: str = "pdf"
    file_path: str = ""
    storage_mode: str = "link"
    file_hash: str = ""
    cover_path: str = ""
    category_id: str | None = None
    tags: tuple[str, ...] = ()
    status: str = "planning"
    is_favorite: bool = False
    source_lang: str = "auto"
    target_langs: tuple[str, ...] = ()
    total_units: int = 0
    current_unit: int = 0
    scroll_ratio: float = 0.0
    has_selectable_text: bool = True
    ocr_pdf_path: str = ""
    translated_copy_path: str = ""
    translated_title: str = ""
    translated_author: str = ""
    created_at: str = ""
    last_opened_at: str = ""
    needs_ocr: bool = False
    needs_translation: bool = False
    ocr_output_path: str = ""

    @property
    def display_title(self) -> str:
        """Return translated title when available, falling back to the original title."""
        return self.translated_title.strip() or self.title

    @property
    def display_author(self) -> str:
        """Return translated author when available, falling back to the original author."""
        return self.translated_author.strip() or self.author

    @property
    def progress_percent(self) -> int:
        if self.total_units <= 0:
            return 0
        if self.status == "completed":
            return 100
        if self.current_unit == 0 and self.scroll_ratio <= 0.0 and not self.last_opened_at:
            return 0
        if self.scroll_ratio > 0.0:
            pos = min(float(self.total_units), float(self.current_unit) + min(1.0, float(self.scroll_ratio)))
            return max(0, min(100, round((pos / self.total_units) * 100)))
        clamped = max(0, min(self.current_unit + 1, self.total_units))
        return max(0, min(100, round((clamped / self.total_units) * 100)))

    @property
    def effective_read_path(self) -> Path:
        """Prefer the generated OCR searchable PDF for text extraction when available."""
        if self.format == "pdf" and self.ocr_pdf_path and Path(self.ocr_pdf_path).is_file():
            return Path(self.ocr_pdf_path)
        return Path(self.file_path)


@dataclass(frozen=True)
class ReaderBlock:
    index: int
    text: str
    bbox: tuple[float, float, float, float] | None = None
    tag: str = "p"


@dataclass(frozen=True)
class TranslatedBlockItem:
    index: int
    text: str
    edited: bool = False
    engine: str = ""


@dataclass(frozen=True)
class TranslatedUnit:
    book_id: str
    unit_index: int
    target_lang: str
    engine: str
    source_blocks: tuple[ReaderBlock, ...]
    translated_blocks: tuple[TranslatedBlockItem, ...]
    updated_at: str = ""


@dataclass(frozen=True)
class ReaderNote:
    id: str
    book_id: str
    title: str = ""
    content_md: str = ""
    unit_index: int = -1
    quote_text: str = ""
    created_at: str = ""
    updated_at: str = ""

    @classmethod
    def create(
        cls,
        book_id: str,
        title: str = "",
        content_md: str = "",
        *,
        unit_index: int = -1,
        quote_text: str = "",
    ) -> ReaderNote:
        now = utc_now_iso()
        return cls(
            id=uuid4().hex,
            book_id=book_id,
            title=title.strip(),
            content_md=content_md,
            unit_index=int(unit_index),
            quote_text=quote_text.strip(),
            created_at=now,
            updated_at=now,
        )


@dataclass(frozen=True)
class ReaderHighlight:
    id: str
    book_id: str
    unit_index: int
    block_index: int = 0
    start_offset: int = 0
    end_offset: int = 0
    selected_text: str = ""
    color: str = "yellow"
    note_id: str | None = None
    created_at: str = ""
    target_lang: str = ""

    @classmethod
    def create(
        cls,
        book_id: str,
        unit_index: int,
        selected_text: str,
        *,
        block_index: int = 0,
        start_offset: int = 0,
        end_offset: int = 0,
        color: str = "yellow",
        note_id: str | None = None,
        target_lang: str = "",
    ) -> ReaderHighlight:
        return cls(
            id=uuid4().hex,
            book_id=book_id,
            unit_index=max(0, int(unit_index)),
            block_index=max(0, int(block_index)),
            start_offset=max(0, int(start_offset)),
            end_offset=max(0, int(end_offset)),
            selected_text=selected_text.strip(),
            color=normalize_highlight_color(color),
            note_id=note_id,
            target_lang=target_lang,
            created_at=utc_now_iso(),
        )


@dataclass(frozen=True)
class ReaderBookmark:
    id: str
    book_id: str
    unit_index: int
    scroll_ratio: float = 0.0
    label: str = ""
    created_at: str = ""

    @classmethod
    def create(
        cls,
        book_id: str,
        unit_index: int,
        *,
        scroll_ratio: float = 0.0,
        label: str = "",
    ) -> ReaderBookmark:
        return cls(
            id=uuid4().hex,
            book_id=book_id,
            unit_index=max(0, int(unit_index)),
            scroll_ratio=max(0.0, min(1.0, float(scroll_ratio))),
            label=label.strip(),
            created_at=utc_now_iso(),
        )


@dataclass(frozen=True)
class GlossaryEntry:
    id: str
    book_id: str
    source_term: str
    target_term: str
    case_sensitive: bool = False
    notes: str = ""

    @classmethod
    def create(
        cls,
        book_id: str,
        source_term: str,
        target_term: str,
        *,
        case_sensitive: bool = False,
        notes: str = "",
    ) -> GlossaryEntry:
        return cls(
            id=uuid4().hex,
            book_id=book_id,
            source_term=source_term.strip(),
            target_term=target_term.strip(),
            case_sensitive=bool(case_sensitive),
            notes=notes.strip(),
        )


@dataclass(frozen=True)
class ReaderSession:
    id: str
    book_id: str
    started_at: str
    duration_seconds: int = 0
    units_read: int = 0

    @classmethod
    def create(cls, book_id: str, duration_seconds: int, units_read: int = 0) -> ReaderSession:
        return cls(
            id=uuid4().hex,
            book_id=book_id,
            started_at=utc_now_iso(),
            duration_seconds=max(0, int(duration_seconds)),
            units_read=max(0, int(units_read)),
        )


@dataclass(frozen=True)
class TOCEntry:
    title: str
    unit_index: int
    level: int = 0


def toc_title_keys(entries: Sequence[TOCEntry]) -> list[str]:
    """Keep legacy title keys for unique entries and distinguish repeated headings."""
    counts = Counter(entry.title for entry in entries)
    return [
        entry.title if counts[entry.title] == 1 else f"\0toc:{row}:{entry.unit_index}:{entry.title}"
        for row, entry in enumerate(entries)
    ]


@dataclass(frozen=True)
class BookSearchMatch:
    unit_index: int
    block_index: int
    pane: str
    snippet: str
    target_lang: str = ""
    char_start: int = 0
    char_end: int = 0
    snippet_match_start: int = 0
    snippet_match_end: int = 0
    occurrence_in_block: int = 0


@dataclass(frozen=True)
class BookSearchResult:
    matches: list[BookSearchMatch]
    truncated: bool = False
    error: str = ""
    units_scanned: int = 0
    untranslated_units: int = 0
    empty_source_units: int = 0
    cancelled: bool = False


@dataclass(frozen=True)
class BatchJobSpec:
    id: str
    mode: str  # "ocr_pdf" | "translate_book"
    book_id: str = ""
    external_path: str = ""
    title: str = ""
    ocr_engine: str = "Tesseract"
    ocr_lang: str = "auto"
    dpi: int = 200
    skip_selectable: bool = True
    use_tesseract_native: bool = False
    attach_to_book: bool = True
    output_path: str = ""
    source_lang: str = "auto"
    target_lang: str = "en"
    translation_engine: str = ""
    reflow_mode: str = "auto"
    strip_headers_footers: bool = True
    cross_page_merge: bool = False
    use_glossary: bool = True
    skip_cached: bool = True
    protect_edits: bool = True
    ocr_first: bool = False
    resume_from: int = 0
    translate_metadata: bool = True
    export_format: str = "auto_translated"  # "auto_translated"|"auto_bilingual"|"translated_epub"|"bilingual_epub"|"translated_pdf"|"bilingual_pdf"


@dataclass(frozen=True)
class BatchProgress:
    job_id: str
    status: str  # "queued"|"running"|"completed"|"cancelled"|"failed"
    current_unit: int = 0
    total_units: int = 0
    stage_text: str = ""
    message: str = ""
    logs: tuple[str, ...] = field(default_factory=tuple)
