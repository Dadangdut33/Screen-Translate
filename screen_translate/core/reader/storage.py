"""Reader managed storage usage analysis and unlinked file cleanup."""

from __future__ import annotations

import os
import shutil
import sqlite3
from collections.abc import Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from screen_translate.config.settings import SettingsManager
from screen_translate.core.reader.documents import is_book_missing, resolve_reader_root
from screen_translate.core.reader.store import ReaderStore

_MANAGED_SUBDIRS = ("library", "covers", "outputs", "speech")
_CLEANABLE_SUBDIRS = ("library", "covers", "outputs")
_READER_DB_TABLES = (
    "reader_books",
    "reader_translations",
    "reader_revisions",
    "reader_notes",
    "reader_highlights",
    "reader_bookmarks",
    "reader_glossaries",
    "reader_sessions",
    "reader_card_links",
    "reader_categories",
    "reader_vocabulary",
)


def format_bytes(num_bytes: int) -> str:
    """Format a byte count into a compact human-readable string."""
    size = float(max(0, int(num_bytes)))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024.0 or unit == "TB":
            if unit == "B":
                return f"{int(size)} B"
            return f"{size:.1f} {unit}" if size < 100.0 else f"{size:.0f} {unit}"
        size /= 1024.0
    return f"{int(num_bytes)} B"


@dataclass(frozen=True, slots=True)
class StorageCategoryUsage:
    """Disk or database usage for one Reader storage category."""

    key: str
    label: str
    size_bytes: int
    item_count: int
    unit_label: str
    color: str

    def count_text(self) -> str:
        n = self.item_count
        return f"{n} {self.unit_label}{'' if n == 1 else 's'}"


@dataclass(frozen=True, slots=True)
class UnlinkedStorageItem:
    """A managed file or directory not referenced by any current library book."""

    kind: str  # "book" | "output" | "cover"
    label: str
    detail: str
    path: Path
    size_bytes: int
    file_count: int
    is_dir: bool


@dataclass(frozen=True, slots=True)
class MissingBookEntry:
    """A library book whose primary document file is missing on disk."""

    book_id: str
    title: str
    file_path: str
    storage_mode: str


@dataclass(frozen=True, slots=True)
class ReaderStorageSummary:
    """Snapshot of Reader storage usage, unlinked files, and missing books."""

    root: Path
    total_bytes: int
    categories: tuple[StorageCategoryUsage, ...]
    unlinked_items: tuple[UnlinkedStorageItem, ...]
    missing_books: tuple[MissingBookEntry, ...]

    @property
    def unlinked_bytes(self) -> int:
        return sum(item.size_bytes for item in self.unlinked_items)

    @property
    def unlinked_count(self) -> int:
        return len(self.unlinked_items)

    @property
    def missing_count(self) -> int:
        return len(self.missing_books)

    @property
    def has_issues(self) -> bool:
        return bool(self.unlinked_items or self.missing_books)


def _safe_resolve(raw: str | Path) -> Path | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        return Path(text).expanduser().resolve()
    except OSError:
        return None


def _dir_stats(path: Path) -> tuple[int, int, list[str], set[Path]]:
    """Return (total_bytes, file_count, sample_names, resolved_file_paths) without following symlinks."""
    total = 0
    count = 0
    names: list[str] = []
    resolved_files: set[Path] = set()
    for dirpath, _dirnames, filenames in os.walk(path, followlinks=False):
        base = Path(dirpath)
        for fname in sorted(filenames):
            fpath = base / fname
            if fpath.is_symlink():
                continue
            try:
                st = fpath.stat()
            except OSError:
                continue
            total += int(st.st_size)
            count += 1
            if len(names) < 4:
                names.append(fname)
            try:
                resolved_files.add(fpath.resolve())
            except OSError:
                pass
    return total, count, names, resolved_files


def _measure_reader_db_usage(db_path: Path) -> tuple[int, int]:
    """Estimate Reader SQLite content size in bytes and total row count across Reader tables."""
    if not db_path.is_file():
        return 0, 0
    total_bytes = 0
    total_rows = 0
    try:
        with closing(sqlite3.connect(str(db_path), timeout=5.0)) as conn:
            existing = {
                str(r[0])
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
            }
            for table in _READER_DB_TABLES:
                if table not in existing:
                    continue
                cols = [str(r[1]) for r in conn.execute(f'PRAGMA table_info("{table}")').fetchall()]
                if not cols:
                    continue
                size_expr = " + ".join(f'COALESCE(LENGTH(CAST("{col}" AS BLOB)), 0)' for col in cols)
                row = conn.execute(f'SELECT COUNT(*), COALESCE(SUM({size_expr}), 0) FROM "{table}"').fetchone()
                if row is not None:
                    total_rows += int(row[0] or 0)
                    total_bytes += int(row[1] or 0)
    except sqlite3.DatabaseError:
        return 0, 0
    return total_bytes, total_rows


def _display_name_for_dir(folder: Path, names: list[str]) -> str:
    if len(names) == 1:
        return names[0]
    if len(names) > 1:
        return f"{names[0]} (+{len(names) - 1} more)"
    return folder.name


def scan_reader_storage(
    store: ReaderStore,
    settings: SettingsManager | None = None,
    *,
    root: Path | None = None,
) -> ReaderStorageSummary:
    """Scan the managed Reader folder and SQLite store for usage and dangling/missing data."""
    reader_root = Path(root).expanduser() if root is not None else resolve_reader_root(settings)
    books = store.list_books()
    known_ids = {b.id for b in books}

    active_paths: set[Path] = set()
    missing_books: list[MissingBookEntry] = []
    for book in books:
        for attr in ("file_path", "cover_path", "ocr_pdf_path", "ocr_output_path", "translated_copy_path"):
            if resolved := _safe_resolve(getattr(book, attr, "")):
                active_paths.add(resolved)
        if is_book_missing(book):
            missing_books.append(
                MissingBookEntry(
                    book_id=book.id,
                    title=book.display_title,
                    file_path=book.file_path,
                    storage_mode=book.storage_mode,
                )
            )

    books_bytes = 0
    books_count = 0
    outputs_bytes = 0
    outputs_count = 0
    covers_bytes = 0
    covers_count = 0
    speech_bytes = 0
    speech_count = 0
    other_bytes = 0
    other_count = 0
    unlinked: list[UnlinkedStorageItem] = []

    def _scan_book_subdir(sub_name: str, kind: str, kind_label: str) -> tuple[int, int]:
        active_b = 0
        active_c = 0
        sub_dir = reader_root / sub_name
        if not sub_dir.is_dir():
            return 0, 0
        try:
            children = sorted(sub_dir.iterdir(), key=lambda p: p.name.casefold())
        except OSError:
            return 0, 0
        for child in children:
            if child.is_symlink():
                continue
            if child.is_dir():
                size, count, names, files = _dir_stats(child)
                is_linked = child.name in known_ids or bool(files & active_paths)
                if is_linked:
                    active_b += size
                    active_c += count
                else:
                    file_word = "file" if count == 1 else "files"
                    unlinked.append(
                        UnlinkedStorageItem(
                            kind=kind,
                            label=_display_name_for_dir(child, names),
                            detail=f"{kind_label} · {sub_name}/{child.name} · {count} {file_word}",
                            path=child,
                            size_bytes=size,
                            file_count=count,
                            is_dir=True,
                        )
                    )
            elif child.is_file():
                try:
                    size = int(child.stat().st_size)
                except OSError:
                    continue
                resolved = _safe_resolve(child)
                is_linked = (resolved is not None and resolved in active_paths) or (
                    kind == "cover" and child.stem in known_ids
                )
                if is_linked:
                    active_b += size
                    active_c += 1
                else:
                    unlinked.append(
                        UnlinkedStorageItem(
                            kind=kind,
                            label=child.name,
                            detail=f"{kind_label} · {sub_name}/{child.name}",
                            path=child,
                            size_bytes=size,
                            file_count=1,
                            is_dir=False,
                        )
                    )
        return active_b, active_c

    books_bytes, books_count = _scan_book_subdir("library", "book", "Managed book")
    outputs_bytes, outputs_count = _scan_book_subdir("outputs", "output", "Processed output")
    covers_bytes, covers_count = _scan_book_subdir("covers", "cover", "Cached cover")

    speech_dir = reader_root / "speech"
    if speech_dir.is_dir():
        speech_bytes, speech_count, _, _ = _dir_stats(speech_dir)

    if reader_root.is_dir():
        try:
            for child in reader_root.iterdir():
                if child.name in _MANAGED_SUBDIRS or child.is_symlink():
                    continue
                if child.is_dir():
                    sz, cnt, _, _ = _dir_stats(child)
                    other_bytes += sz
                    other_count += cnt
                elif child.is_file():
                    try:
                        other_bytes += int(child.stat().st_size)
                        other_count += 1
                    except OSError:
                        continue
        except OSError:
            pass

    db_bytes, db_rows = _measure_reader_db_usage(store.db_path)

    unlinked.sort(key=lambda item: (-item.size_bytes, item.label.casefold()))
    unlinked_bytes = sum(item.size_bytes for item in unlinked)

    categories: list[StorageCategoryUsage] = [
        StorageCategoryUsage("books", "Managed Books", books_bytes, books_count, "file", "#2563EB"),
        StorageCategoryUsage("outputs", "Processed Exports & OCR", outputs_bytes, outputs_count, "file", "#7C3AED"),
        StorageCategoryUsage("covers", "Book Covers", covers_bytes, covers_count, "image", "#0D9488"),
        StorageCategoryUsage("speech", "Speech Audio Cache", speech_bytes, speech_count, "clip", "#D97706"),
        StorageCategoryUsage("database", "Translations & Notes (DB)", db_bytes, db_rows, "record", "#16A34A"),
        StorageCategoryUsage("unlinked", "Unlinked / Dangling Files", unlinked_bytes, len(unlinked), "item", "#DC2626"),
    ]
    if other_bytes > 0 or other_count > 0:
        categories.append(
            StorageCategoryUsage("other", "Other Folder Files", other_bytes, other_count, "file", "#64748B")
        )

    total_bytes = sum(cat.size_bytes for cat in categories)
    return ReaderStorageSummary(
        root=reader_root,
        total_bytes=total_bytes,
        categories=tuple(categories),
        unlinked_items=tuple(unlinked),
        missing_books=tuple(missing_books),
    )


def delete_unlinked_items(root: Path, paths: Sequence[Path]) -> tuple[int, int, list[str]]:
    """Safely delete unlinked files/folders strictly inside managed library/covers/outputs.

    Returns ``(deleted_count, freed_bytes, errors)``.
    """
    resolved_root = Path(root).expanduser().resolve()
    allowed_parents = {(resolved_root / sub).resolve() for sub in _CLEANABLE_SUBDIRS}

    deleted = 0
    freed = 0
    errors: list[str] = []

    for raw in paths:
        target = Path(raw)
        if target.is_symlink():
            errors.append(f"Refused to delete symlink: {target.name}")
            continue
        if not target.exists():
            continue
        try:
            resolved = target.resolve()
        except OSError as exc:
            errors.append(f"{target.name}: {exc}")
            continue

        if not any(parent in resolved.parents for parent in allowed_parents):
            errors.append(f"Refused to delete path outside managed storage: {target.name}")
            continue

        try:
            if resolved.is_dir():
                size, _, _, _ = _dir_stats(resolved)
                shutil.rmtree(resolved)
            else:
                size = int(resolved.stat().st_size)
                resolved.unlink()
            deleted += 1
            freed += size
        except OSError as exc:
            errors.append(f"{target.name}: {exc}")

    return deleted, freed, errors
