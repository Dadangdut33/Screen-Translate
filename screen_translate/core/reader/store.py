"""Relational SQLite persistence for the PDF/EPUB Reader."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

from screen_translate.config.database import READER_SCHEMA_STATEMENTS
from screen_translate.config.settings import SettingsManager, resolve_settings_directory
from screen_translate.core.reader.models import (
    BookSearchMatch,
    GlossaryEntry,
    ReaderBlock,
    ReaderBook,
    ReaderBookmark,
    ReaderCategory,
    ReaderHighlight,
    ReaderNote,
    ReaderSession,
    TranslatedBlockItem,
    TranslatedUnit,
    normalize_book_status,
    normalize_highlight_color,
    normalize_storage_mode,
    utc_now_iso,
)


def _loads_str_list(raw: object) -> tuple[str, ...]:
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except ValueError:
            return ()
    elif isinstance(raw, list | tuple):
        parsed = raw
    else:
        return ()
    if not isinstance(parsed, list | tuple):
        return ()
    seen: list[str] = []
    for item in parsed:
        cleaned = str(item or "").strip()
        if cleaned and cleaned not in seen:
            seen.append(cleaned)
    return tuple(seen)


class ReaderStore:
    """Thread-safe SQLite CRUD store for Reader books, translations, notes, and glossaries.

    Shares ``settings.db`` when SQLite storage mode is active, otherwise opens
    ``<settings_dir>/reader.db`` cleanly with identical schema guarantees.
    """

    def __init__(self, settings_or_path: SettingsManager | Path | str | None = None) -> None:
        if isinstance(settings_or_path, str | Path):
            self.db_path = Path(settings_or_path)
        else:
            db = getattr(settings_or_path, "db", None)
            if getattr(settings_or_path, "storage_mode", "") == "sqlite" and db is not None:
                self.db_path = Path(db.path)
            else:
                self.db_path = resolve_settings_directory() / "reader.db"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._ensure_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _ensure_schema(self) -> None:
        with closing(self._connect()) as conn:
            try:
                conn.execute("PRAGMA journal_mode = WAL")
            except sqlite3.DatabaseError:
                pass
            with conn:
                for stmt in READER_SCHEMA_STATEMENTS:
                    conn.execute(stmt)
                if not any(r[1] == "target_lang" for r in conn.execute("PRAGMA table_info(reader_highlights)")):
                    # Legacy rows did not distinguish original and translated selections.
                    conn.execute("ALTER TABLE reader_highlights ADD COLUMN target_lang TEXT NOT NULL DEFAULT '*'")
                existing_cols = {
                    str(row[1]) for row in conn.execute("PRAGMA table_info(reader_books)").fetchall()
                }
                for col_name, col_def in (
                    ("needs_ocr", "INTEGER NOT NULL DEFAULT 0"),
                    ("needs_translation", "INTEGER NOT NULL DEFAULT 0"),
                    ("ocr_output_path", "TEXT NOT NULL DEFAULT ''"),
                    ("translated_title", "TEXT NOT NULL DEFAULT ''"),
                    ("translated_author", "TEXT NOT NULL DEFAULT ''"),
                    ("translated_toc_json", "TEXT NOT NULL DEFAULT '{}'"),
                ):
                    if col_name not in existing_cols:
                        conn.execute(f"ALTER TABLE reader_books ADD COLUMN {col_name} {col_def}")

    # ------------------------------------------------------------------
    # Categories
    # ------------------------------------------------------------------

    def list_categories(self) -> list[ReaderCategory]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT id, name, position, color FROM reader_categories ORDER BY position ASC, name COLLATE NOCASE ASC"
            ).fetchall()
        return [
            ReaderCategory(
                id=str(r["id"]),
                name=str(r["name"]),
                position=int(r["position"] or 0),
                color=str(r["color"] or ""),
            )
            for r in rows
        ]

    def create_category(self, name: str, *, color: str = "") -> ReaderCategory:
        cleaned = name.strip()
        if not cleaned:
            raise ValueError("Category name cannot be empty.")
        with closing(self._connect()) as conn:
            existing = conn.execute(
                "SELECT id, name, position, color FROM reader_categories WHERE name = ? COLLATE NOCASE",
                (cleaned,),
            ).fetchone()
            if existing is not None:
                return ReaderCategory(
                    id=str(existing["id"]),
                    name=str(existing["name"]),
                    position=int(existing["position"] or 0),
                    color=str(existing["color"] or ""),
                )
            next_pos = int(
                conn.execute("SELECT COALESCE(MAX(position), -1) + 1 FROM reader_categories").fetchone()[0]
            )
            cat = ReaderCategory.create(cleaned, position=next_pos, color=color)
            with conn:
                conn.execute(
                    "INSERT INTO reader_categories (id, name, position, color) VALUES (?, ?, ?, ?)",
                    (cat.id, cat.name, cat.position, cat.color),
                )
        return cat

    def rename_category(self, category_id: str, new_name: str) -> None:
        cleaned = new_name.strip()
        if not cleaned:
            raise ValueError("Category name cannot be empty.")
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    "UPDATE reader_categories SET name = ? WHERE id = ?",
                    (cleaned, category_id),
                )

    def delete_category(self, category_id: str) -> None:
        with closing(self._connect()) as conn:
            with conn:
                conn.execute("DELETE FROM reader_categories WHERE id = ?", (category_id,))

    # ------------------------------------------------------------------
    # Books
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_book(r: sqlite3.Row) -> ReaderBook:
        col_names = set(r.keys())
        return ReaderBook(
            id=str(r["id"]),
            title=str(r["title"]),
            author=str(r["author"] or ""),
            format=str(r["format"] or "pdf").lower(),
            file_path=str(r["file_path"] or ""),
            storage_mode=normalize_storage_mode(r["storage_mode"]),
            file_hash=str(r["file_hash"] or ""),
            cover_path=str(r["cover_path"] or ""),
            category_id=str(r["category_id"]) if r["category_id"] else None,
            tags=_loads_str_list(r["tags_json"]),
            status=normalize_book_status(r["status"]),
            is_favorite=bool(r["is_favorite"]),
            source_lang=str(r["source_lang"] or "auto"),
            target_langs=_loads_str_list(r["target_langs_json"]),
            total_units=max(0, int(r["total_units"] or 0)),
            current_unit=max(0, int(r["current_unit"] or 0)),
            scroll_ratio=max(0.0, min(1.0, float(r["scroll_ratio"] or 0.0))),
            has_selectable_text=bool(r["has_selectable_text"]),
            ocr_pdf_path=str(r["ocr_pdf_path"] or ""),
            translated_copy_path=str(r["translated_copy_path"] or ""),
            translated_title=str(r["translated_title"] or "") if "translated_title" in col_names else "",
            translated_author=str(r["translated_author"] or "") if "translated_author" in col_names else "",
            created_at=str(r["created_at"] or ""),
            last_opened_at=str(r["last_opened_at"] or ""),
            needs_ocr=bool(r["needs_ocr"]),
            needs_translation=bool(r["needs_translation"]),
            ocr_output_path=str(r["ocr_output_path"] or ""),
        )

    def list_books(self) -> list[ReaderBook]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM reader_books ORDER BY CASE WHEN last_opened_at = '' THEN 1 ELSE 0 END, "
                "last_opened_at DESC, created_at DESC"
            ).fetchall()
        return [self._row_to_book(r) for r in rows]

    def get_book(self, book_id: str) -> ReaderBook | None:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM reader_books WHERE id = ?", (book_id,)).fetchone()
        return self._row_to_book(row) if row is not None else None

    def upsert_book(self, book: ReaderBook) -> ReaderBook:
        created = book.created_at or utc_now_iso()
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    INSERT INTO reader_books (
                        id, title, author, format, file_path, storage_mode, file_hash,
                        cover_path, category_id, tags_json, status, is_favorite,
                        source_lang, target_langs_json, total_units, current_unit,
                        scroll_ratio, has_selectable_text, ocr_pdf_path,
                        translated_copy_path, translated_title, translated_author,
                        created_at, last_opened_at, needs_ocr, needs_translation, ocr_output_path
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        title = excluded.title,
                        author = excluded.author,
                        format = excluded.format,
                        file_path = excluded.file_path,
                        storage_mode = excluded.storage_mode,
                        file_hash = excluded.file_hash,
                        cover_path = excluded.cover_path,
                        category_id = excluded.category_id,
                        tags_json = excluded.tags_json,
                        status = excluded.status,
                        is_favorite = excluded.is_favorite,
                        source_lang = excluded.source_lang,
                        target_langs_json = excluded.target_langs_json,
                        total_units = excluded.total_units,
                        current_unit = excluded.current_unit,
                        scroll_ratio = excluded.scroll_ratio,
                        has_selectable_text = excluded.has_selectable_text,
                        ocr_pdf_path = excluded.ocr_pdf_path,
                        translated_copy_path = excluded.translated_copy_path,
                        translated_title = excluded.translated_title,
                        translated_author = excluded.translated_author,
                        needs_ocr = excluded.needs_ocr,
                        needs_translation = excluded.needs_translation,
                        ocr_output_path = excluded.ocr_output_path,
                        last_opened_at = excluded.last_opened_at
                    """,
                    (
                        book.id,
                        book.title.strip() or Path(book.file_path).stem,
                        book.author.strip(),
                        book.format.lower(),
                        book.file_path,
                        normalize_storage_mode(book.storage_mode),
                        book.file_hash,
                        book.cover_path,
                        book.category_id,
                        json.dumps(list(book.tags)),
                        normalize_book_status(book.status),
                        1 if book.is_favorite else 0,
                        book.source_lang or "auto",
                        json.dumps(list(book.target_langs)),
                        max(0, int(book.total_units)),
                        max(0, int(book.current_unit)),
                        max(0.0, min(1.0, float(book.scroll_ratio))),
                        1 if book.has_selectable_text else 0,
                        book.ocr_pdf_path,
                        book.translated_copy_path,
                        book.translated_title.strip(),
                        book.translated_author.strip(),
                        created,
                        book.last_opened_at,
                        int(book.needs_ocr and book.format == "pdf"),
                        int(book.needs_translation),
                        book.ocr_output_path,
                    ),
                )
        return self.get_book(book.id) or book

    def complete_processing(self, book_id: str, mode: str) -> None:
        """Clear only the completed request without overwriting other book edits."""
        if mode not in {"ocr_pdf", "translate_book"}:
            raise ValueError("Unknown reader job type")
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "UPDATE reader_books SET needs_ocr = 0 WHERE id = ?" if mode == "ocr_pdf"
                else "UPDATE reader_books SET needs_translation = 0 WHERE id = ?",
                (book_id,),
            )

    def update_book_progress(
        self,
        book_id: str,
        current_unit: int,
        scroll_ratio: float = 0.0,
        *,
        mark_opened: bool = True,
    ) -> None:
        with closing(self._connect()) as conn:
            with conn:
                if mark_opened:
                    conn.execute(
                        "UPDATE reader_books SET current_unit = ?, scroll_ratio = ?, last_opened_at = ? WHERE id = ?",
                        (max(0, int(current_unit)), max(0.0, min(1.0, float(scroll_ratio))), utc_now_iso(), book_id),
                    )
                else:
                    conn.execute(
                        "UPDATE reader_books SET current_unit = ?, scroll_ratio = ? WHERE id = ?",
                        (max(0, int(current_unit)), max(0.0, min(1.0, float(scroll_ratio))), book_id),
                    )

    def delete_book(self, book_id: str) -> None:
        with closing(self._connect()) as conn:
            with conn:
                conn.execute("DELETE FROM reader_books WHERE id = ?", (book_id,))

    def book_cards(self, book_id: str) -> dict[str, int | None]:
        with closing(self._connect()) as conn:
            return dict(conn.execute(
                "SELECT card_id, unit_index FROM reader_card_links WHERE book_id=?", (book_id,),
            ))

    def link_card(self, book_id: str, card_id: str, unit_index: int | None = None) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """INSERT INTO reader_card_links (book_id, card_id, unit_index)
                   SELECT id, ?, ? FROM reader_books WHERE id=?
                   ON CONFLICT(book_id, card_id) DO UPDATE SET
                   unit_index=COALESCE(reader_card_links.unit_index, excluded.unit_index)""",
                (card_id, unit_index, book_id),
            )

    def unlink_card(self, book_id: str, card_id: str) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute("DELETE FROM reader_card_links WHERE book_id=? AND card_id=?", (book_id, card_id))

    def list_all_tags(self) -> list[str]:
        tags: set[str] = set()
        for book in self.list_books():
            tags.update(book.tags)
        return sorted(tags, key=str.casefold)

    def load_translated_toc(self, book_id: str, target_lang: str = "") -> dict[str, str]:
        """Return ``{orig_title: translated_title}`` for *book_id* and *target_lang*."""
        with closing(self._connect()) as conn:
            cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(reader_books)").fetchall()}
            if "translated_toc_json" not in cols:
                return {}
            row = conn.execute(
                "SELECT translated_toc_json FROM reader_books WHERE id = ?",
                (book_id,),
            ).fetchone()
        if row is None:
            return {}
        try:
            payload = json.loads(str(row["translated_toc_json"] or "{}"))
        except ValueError:
            return {}
        if not isinstance(payload, dict):
            return {}
        lang_key = target_lang.strip()
        selected = payload.get(lang_key) if lang_key else None
        if not lang_key and not isinstance(selected, dict):
            for candidate in payload.values():
                if isinstance(candidate, dict) and candidate:
                    selected = candidate
                    break
        if not isinstance(selected, dict):
            return {}
        return {str(k): str(v) for k, v in selected.items() if str(k).strip() and str(v).strip()}

    def save_translated_toc(self, book_id: str, target_lang: str, mapping: dict[str, str]) -> None:
        """Persist translated TOC title entries for *book_id* under *target_lang*."""
        cleaned = {str(k).strip(): str(v).strip() for k, v in mapping.items() if str(k).strip() and str(v).strip()}
        if not cleaned:
            return
        lang_key = target_lang.strip() or "default"
        with closing(self._connect()) as conn:
            cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(reader_books)").fetchall()}
            if "translated_toc_json" not in cols:
                return
            row = conn.execute(
                "SELECT translated_toc_json FROM reader_books WHERE id = ?",
                (book_id,),
            ).fetchone()
            if row is None:
                return
            try:
                payload = json.loads(str(row["translated_toc_json"] or "{}"))
            except ValueError:
                payload = {}
            if not isinstance(payload, dict):
                payload = {}
            existing_lang = payload.get(lang_key)
            merged: dict[str, str] = (
                {str(k): str(v) for k, v in existing_lang.items()} if isinstance(existing_lang, dict) else {}
            )
            merged.update(cleaned)
            payload[lang_key] = merged
            with conn:
                conn.execute(
                    "UPDATE reader_books SET translated_toc_json = ? WHERE id = ?",
                    (json.dumps(payload, ensure_ascii=False), book_id),
                )

    # ------------------------------------------------------------------
    # Incremental Translations Cache
    # ------------------------------------------------------------------

    def list_book_target_langs(self, book_id: str) -> list[str]:
        """Return target language codes cached for *book_id*, most recently updated first."""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT target_lang, MAX(updated_at) AS latest_at
                FROM reader_translations
                WHERE book_id = ?
                GROUP BY target_lang
                ORDER BY latest_at DESC
                """,
                (book_id,),
            ).fetchall()
        return [str(r["target_lang"]).strip() for r in rows if str(r["target_lang"] or "").strip()]

    def list_translated_unit_indices(self, book_id: str, target_lang: str | None = None) -> set[int]:
        with closing(self._connect()) as conn:
            if target_lang:
                rows = conn.execute(
                    "SELECT unit_index FROM reader_translations WHERE book_id = ? AND target_lang = ?",
                    (book_id, target_lang),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT DISTINCT unit_index FROM reader_translations WHERE book_id = ?",
                    (book_id,),
                ).fetchall()
        return {int(r["unit_index"]) for r in rows}

    def load_translation(
        self, book_id: str, unit_index: int, target_lang: str | None = None
    ) -> TranslatedUnit | None:
        with closing(self._connect()) as conn:
            if target_lang:
                row = conn.execute(
                    "SELECT * FROM reader_translations WHERE book_id = ? AND unit_index = ? AND target_lang = ?",
                    (book_id, unit_index, target_lang),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM reader_translations WHERE book_id = ? AND unit_index = ? ORDER BY updated_at DESC LIMIT 1",
                    (book_id, unit_index),
                ).fetchone()
        if row is None:
            return None
        return self._row_to_translation(row)

    @staticmethod
    def _row_to_translation(row: sqlite3.Row) -> TranslatedUnit:
        raw_src = json.loads(row["source_blocks_json"] or "[]")
        raw_dst = json.loads(row["translated_blocks_json"] or "[]")
        src_blocks = tuple(
            ReaderBlock(
                index=int(item.get("index", i)),
                text=str(item.get("text", "")),
                bbox=tuple(item["bbox"]) if isinstance(item.get("bbox"), list) and len(item["bbox"]) == 4 else None,
                tag=str(item.get("tag", "p")),
            )
            for i, item in enumerate(raw_src)
            if isinstance(item, dict)
        )
        dst_blocks = tuple(
            TranslatedBlockItem(
                index=int(item.get("index", i)),
                text=str(item.get("text", "")),
                edited=bool(item.get("edited", False)),
                engine=str(item.get("engine", "")),
            )
            for i, item in enumerate(raw_dst)
            if isinstance(item, dict)
        )
        return TranslatedUnit(
            book_id=str(row["book_id"]),
            unit_index=int(row["unit_index"]),
            target_lang=str(row["target_lang"]),
            engine=str(row["engine"] or ""),
            source_blocks=src_blocks,
            translated_blocks=dst_blocks,
            updated_at=str(row["updated_at"] or ""),
        )

    def revisions(self, book_id: str, index: int, language: str) -> list[TranslatedUnit]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """SELECT * FROM reader_revisions WHERE book_id=? AND unit_index=? AND target_lang=?
                   ORDER BY id DESC""", (book_id, index, language),
            )
            return [self._row_to_translation(row) for row in rows]

    def save_translation(self, unit: TranslatedUnit, *, protect_edits: bool = False) -> None:
        src_payload = [
            {
                "index": b.index,
                "text": b.text,
                "bbox": list(b.bbox) if b.bbox is not None else None,
                "tag": b.tag,
            }
            for b in unit.source_blocks
        ]
        dst_payload = [
            {
                "index": b.index,
                "text": b.text,
                "edited": b.edited,
                "engine": b.engine,
            }
            for b in unit.translated_blocks
        ]
        now = unit.updated_at or utc_now_iso()
        with closing(self._connect()) as conn:
            with conn:
                key = (unit.book_id, unit.unit_index, unit.target_lang)
                if protect_edits:
                    # Serialize the read/merge with any edits made while the translator was running.
                    conn.execute("BEGIN IMMEDIATE")
                    row = conn.execute(
                        "SELECT * FROM reader_translations WHERE book_id=? AND unit_index=? AND target_lang=?", key,
                    ).fetchone()
                    if row:
                        previous = self._row_to_translation(row)
                        edits = {block.index: block for block in previous.translated_blocks if block.edited}
                        before = {b.index: b.text for b in previous.source_blocks}
                        after = {b.index: b.text for b in unit.source_blocks}
                        available = {b.index for b in unit.translated_blocks}
                        if any(i not in available or i not in before or before[i] != after.get(i) for i in edits):
                            raise ValueError("Source layout changed. Review protected edits before reprocessing.")
                        for block, item in zip(unit.translated_blocks, dst_payload, strict=True):
                            if (edit := edits.get(block.index)) is not None:
                                item.update(text=edit.text, engine=edit.engine, edited=True)
                source = json.dumps(src_payload, ensure_ascii=False)
                translated = json.dumps(dst_payload, ensure_ascii=False)
                conn.execute(
                    """INSERT INTO reader_revisions
                       (book_id, unit_index, target_lang, engine, source_blocks_json, translated_blocks_json, updated_at)
                       SELECT book_id, unit_index, target_lang, engine, source_blocks_json, translated_blocks_json,
                              updated_at FROM reader_translations
                       WHERE book_id=? AND unit_index=? AND target_lang=?
                       AND (source_blocks_json != ? OR translated_blocks_json != ?)""",
                    (*key, source, translated),
                )
                conn.execute(
                    """DELETE FROM reader_revisions WHERE id IN (
                       SELECT id FROM reader_revisions WHERE book_id=? AND unit_index=? AND target_lang=?
                       ORDER BY id DESC LIMIT -1 OFFSET 20)""", key,
                )
                conn.execute(
                    """
                    INSERT OR REPLACE INTO reader_translations (
                        book_id, unit_index, target_lang, engine,
                        source_blocks_json, translated_blocks_json, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        unit.book_id,
                        int(unit.unit_index),
                        unit.target_lang,
                        unit.engine,
                        source,
                        translated,
                        now,
                    ),
                )

    def update_single_translated_block(
        self,
        book_id: str,
        unit_index: int,
        target_lang: str,
        block_index: int,
        new_text: str,
        *,
        engine: str = "",
        edited: bool = True,
    ) -> bool:
        unit = self.load_translation(book_id, unit_index, target_lang)
        if unit is None:
            return False
        updated_items: list[TranslatedBlockItem] = []
        found = False
        for item in unit.translated_blocks:
            if item.index == block_index:
                updated_items.append(
                    TranslatedBlockItem(
                        index=item.index,
                        text=new_text,
                        edited=edited,
                        engine=engine or item.engine,
                    )
                )
                found = True
            else:
                updated_items.append(item)
        if not found:
            return False
        self.save_translation(
            TranslatedUnit(
                book_id=unit.book_id,
                unit_index=unit.unit_index,
                target_lang=unit.target_lang,
                engine=unit.engine,
                source_blocks=unit.source_blocks,
                translated_blocks=tuple(updated_items),
                updated_at=utc_now_iso(),
            )
        )
        return True

    def delete_book_translations(self, book_id: str, target_lang: str | None = None) -> None:
        with closing(self._connect()) as conn:
            with conn:
                if target_lang:
                    conn.execute(
                        "DELETE FROM reader_translations WHERE book_id = ? AND target_lang = ?",
                        (book_id, target_lang),
                    )
                else:
                    conn.execute("DELETE FROM reader_translations WHERE book_id = ?", (book_id,))

    def search_book_translations(
        self,
        book_id: str,
        query: str,
        *,
        target_lang: str | None = None,
        max_results: int = 100,
    ) -> list[BookSearchMatch]:
        needle = query.strip().casefold()
        if not needle:
            return []
        with closing(self._connect()) as conn:
            if target_lang:
                rows = conn.execute(
                    "SELECT * FROM reader_translations WHERE book_id = ? AND target_lang = ? ORDER BY unit_index ASC",
                    (book_id, target_lang),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM reader_translations WHERE book_id = ? ORDER BY unit_index ASC",
                    (book_id,),
                ).fetchall()
        matches: list[BookSearchMatch] = []
        for row in rows:
            unit = self._row_to_translation(row)
            for item in unit.translated_blocks:
                pos = item.text.casefold().find(needle)
                if pos >= 0:
                    start = max(0, pos - 30)
                    end = min(len(item.text), pos + len(needle) + 50)
                    snippet = item.text[start:end].replace("\n", " ")
                    matches.append(
                        BookSearchMatch(
                            unit_index=unit.unit_index,
                            block_index=item.index,
                            pane="translated",
                            snippet=snippet,
                        )
                    )
                    if len(matches) >= max_results:
                        return matches
        return matches

    # ------------------------------------------------------------------
    # Notes
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_note(r: sqlite3.Row) -> ReaderNote:
        return ReaderNote(
            id=str(r["id"]),
            book_id=str(r["book_id"]),
            title=str(r["title"] or ""),
            content_md=str(r["content_md"] or ""),
            unit_index=int(r["unit_index"] if r["unit_index"] is not None else -1),
            quote_text=str(r["quote_text"] or ""),
            created_at=str(r["created_at"] or ""),
            updated_at=str(r["updated_at"] or ""),
        )

    def list_notes(self, book_id: str | None = None) -> list[ReaderNote]:
        with closing(self._connect()) as conn:
            if book_id:
                rows = conn.execute(
                    "SELECT * FROM reader_notes WHERE book_id = ? ORDER BY updated_at DESC, created_at DESC",
                    (book_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM reader_notes ORDER BY updated_at DESC, created_at DESC"
                ).fetchall()
        return [self._row_to_note(r) for r in rows]

    def get_note(self, note_id: str) -> ReaderNote | None:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM reader_notes WHERE id = ?", (note_id,)).fetchone()
        return self._row_to_note(row) if row is not None else None

    def save_note(self, note: ReaderNote) -> ReaderNote:
        now = utc_now_iso()
        created = note.created_at or now
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    INSERT INTO reader_notes (
                        id, book_id, title, content_md, unit_index, quote_text, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        title = excluded.title,
                        content_md = excluded.content_md,
                        unit_index = excluded.unit_index,
                        quote_text = excluded.quote_text,
                        updated_at = excluded.updated_at
                    """,
                    (
                        note.id,
                        note.book_id,
                        note.title.strip(),
                        note.content_md,
                        int(note.unit_index),
                        note.quote_text.strip(),
                        created,
                        now,
                    ),
                )
        return self.get_note(note.id) or note

    def delete_note(self, note_id: str) -> None:
        with closing(self._connect()) as conn:
            with conn:
                conn.execute("DELETE FROM reader_notes WHERE id = ?", (note_id,))

    # ------------------------------------------------------------------
    # Highlights
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_highlight(r: sqlite3.Row) -> ReaderHighlight:
        return ReaderHighlight(
            id=str(r["id"]),
            book_id=str(r["book_id"]),
            unit_index=int(r["unit_index"] or 0),
            block_index=int(r["block_index"] or 0),
            start_offset=int(r["start_offset"] or 0),
            end_offset=int(r["end_offset"] or 0),
            selected_text=str(r["selected_text"] or ""),
            target_lang=str(r["target_lang"]),
            color=normalize_highlight_color(r["color"]),
            note_id=str(r["note_id"]) if r["note_id"] else None,
            created_at=str(r["created_at"] or ""),
        )

    def list_highlights(self, book_id: str | None = None, unit_index: int | None = None) -> list[ReaderHighlight]:
        with closing(self._connect()) as conn:
            if book_id and unit_index is not None:
                rows = conn.execute(
                    "SELECT * FROM reader_highlights WHERE book_id = ? AND unit_index = ? ORDER BY created_at ASC",
                    (book_id, unit_index),
                ).fetchall()
            elif book_id:
                rows = conn.execute(
                    "SELECT * FROM reader_highlights WHERE book_id = ? ORDER BY unit_index ASC, created_at ASC",
                    (book_id,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM reader_highlights ORDER BY created_at DESC").fetchall()
        return [self._row_to_highlight(r) for r in rows]

    def add_highlight(self, hl: ReaderHighlight) -> ReaderHighlight:
        created = hl.created_at or utc_now_iso()
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO reader_highlights (
                        id, book_id, unit_index, block_index, start_offset, end_offset,
                        selected_text, color, note_id, created_at, target_lang
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        hl.id,
                        hl.book_id,
                        int(hl.unit_index),
                        int(hl.block_index),
                        int(hl.start_offset),
                        int(hl.end_offset),
                        hl.selected_text,
                        normalize_highlight_color(hl.color),
                        hl.note_id,
                        created,
                        hl.target_lang,
                    ),
                )
        return hl

    def delete_highlight(self, highlight_id: str) -> None:
        with closing(self._connect()) as conn:
            with conn:
                conn.execute("DELETE FROM reader_highlights WHERE id = ?", (highlight_id,))

    def update_highlight(
        self,
        highlight_id: str,
        *,
        color: str | None = None,
        note_id: str | None = None,
        clear_note: bool = False,
    ) -> ReaderHighlight | None:
        clauses: list[str] = []
        params: list[str] = []
        if color is not None:
            clauses.append("color = ?")
            params.append(normalize_highlight_color(color))
        if clear_note:
            clauses.append("note_id = NULL")
        elif note_id is not None:
            clauses.append("note_id = ?")
            params.append(str(note_id))
        if not clauses:
            with closing(self._connect()) as conn:
                row = conn.execute("SELECT * FROM reader_highlights WHERE id = ?", (highlight_id,)).fetchone()
            return self._row_to_highlight(row) if row else None
        params.append(highlight_id)
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    f"UPDATE reader_highlights SET {', '.join(clauses)} WHERE id = ?",
                    tuple(params),
                )
            row = conn.execute("SELECT * FROM reader_highlights WHERE id = ?", (highlight_id,)).fetchone()
        return self._row_to_highlight(row) if row else None

    # ------------------------------------------------------------------
    # Bookmarks
    # ------------------------------------------------------------------

    def list_bookmarks(self, book_id: str) -> list[ReaderBookmark]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM reader_bookmarks WHERE book_id = ? ORDER BY unit_index ASC, created_at ASC",
                (book_id,),
            ).fetchall()
        return [
            ReaderBookmark(
                id=str(r["id"]),
                book_id=str(r["book_id"]),
                unit_index=int(r["unit_index"] or 0),
                scroll_ratio=float(r["scroll_ratio"] or 0.0),
                label=str(r["label"] or ""),
                created_at=str(r["created_at"] or ""),
            )
            for r in rows
        ]

    def add_bookmark(self, bm: ReaderBookmark) -> ReaderBookmark:
        created = bm.created_at or utc_now_iso()
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO reader_bookmarks (id, book_id, unit_index, scroll_ratio, label, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (bm.id, bm.book_id, int(bm.unit_index), float(bm.scroll_ratio), bm.label, created),
                )
        return bm

    def delete_bookmark(self, bookmark_id: str) -> None:
        with closing(self._connect()) as conn:
            with conn:
                conn.execute("DELETE FROM reader_bookmarks WHERE id = ?", (bookmark_id,))

    def update_bookmark_label(self, bookmark_id: str, label: str) -> ReaderBookmark | None:
        cleaned = str(label or "").strip()
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    "UPDATE reader_bookmarks SET label = ? WHERE id = ?",
                    (cleaned, bookmark_id),
                )
            row = conn.execute("SELECT * FROM reader_bookmarks WHERE id = ?", (bookmark_id,)).fetchone()
        if row is None:
            return None
        return ReaderBookmark(
            id=str(row["id"]),
            book_id=str(row["book_id"]),
            unit_index=int(row["unit_index"] or 0),
            scroll_ratio=float(row["scroll_ratio"] or 0.0),
            label=str(row["label"] or ""),
            created_at=str(row["created_at"] or ""),
        )

    # ------------------------------------------------------------------
    # Per-Book Glossary
    # ------------------------------------------------------------------

    def list_glossary(self, book_id: str) -> list[GlossaryEntry]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM reader_glossaries WHERE book_id = ? ORDER BY LENGTH(source_term) DESC, source_term COLLATE NOCASE ASC",
                (book_id,),
            ).fetchall()
        return [
            GlossaryEntry(
                id=str(r["id"]),
                book_id=str(r["book_id"]),
                source_term=str(r["source_term"]),
                target_term=str(r["target_term"]),
                case_sensitive=bool(r["case_sensitive"]),
                notes=str(r["notes"] or ""),
            )
            for r in rows
        ]

    def upsert_glossary_entry(self, entry: GlossaryEntry) -> GlossaryEntry:
        if not entry.source_term.strip() or not entry.target_term.strip():
            raise ValueError("Source term and preferred translation cannot be empty.")
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    INSERT INTO reader_glossaries (id, book_id, source_term, target_term, case_sensitive, notes)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(book_id, source_term) DO UPDATE SET
                        target_term = excluded.target_term,
                        case_sensitive = excluded.case_sensitive,
                        notes = excluded.notes
                    """,
                    (
                        entry.id,
                        entry.book_id,
                        entry.source_term.strip(),
                        entry.target_term.strip(),
                        1 if entry.case_sensitive else 0,
                        entry.notes.strip(),
                    ),
                )
        return entry

    def delete_glossary_entry(self, entry_id: str) -> None:
        with closing(self._connect()) as conn:
            with conn:
                conn.execute("DELETE FROM reader_glossaries WHERE id = ?", (entry_id,))

    # ------------------------------------------------------------------
    # Reading Sessions
    # ------------------------------------------------------------------

    def vocabulary_languages(self) -> list[str]:
        with closing(self._connect()) as conn:
            return [row[0] for row in conn.execute("SELECT DISTINCT language FROM reader_vocabulary ORDER BY language")]

    def vocabulary(self, language: str) -> dict[str, str]:
        with closing(self._connect()) as conn:
            return dict(conn.execute(
                "SELECT term, state FROM reader_vocabulary WHERE language=? ORDER BY term", (language.lower(),),
            ))

    def track_word(self, language: str, term: str, state: str) -> None:
        key = (language.lower(), term.strip().lower())
        if not key[1]:
            return
        with closing(self._connect()) as conn, conn:
            if state:
                conn.execute("INSERT OR REPLACE INTO reader_vocabulary VALUES (?, ?, ?)", (*key, state))
            else:
                conn.execute("DELETE FROM reader_vocabulary WHERE language=? AND term=?", key)

    def record_session(self, session: ReaderSession) -> None:
        if session.duration_seconds <= 0 and session.units_read <= 0:
            return
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    "INSERT INTO reader_sessions (id, book_id, started_at, duration_seconds, units_read) VALUES (?, ?, ?, ?, ?)",
                    (
                        session.id,
                        session.book_id,
                        session.started_at or utc_now_iso(),
                        max(0, int(session.duration_seconds)),
                        max(0, int(session.units_read)),
                    ),
                )

    def reading_week(self, book_id: str, elapsed: int) -> list[tuple[date, int]]:
        today = date.today()
        start = today - timedelta(days=6)
        with closing(self._connect()) as conn:
            totals = dict(conn.execute(
                """SELECT date(started_at, 'localtime'), SUM(duration_seconds) FROM reader_sessions
                   WHERE book_id=? AND date(started_at, 'localtime') >= ? GROUP BY 1""", (book_id, start.isoformat()),
            ))
        totals[today.isoformat()] = totals.get(today.isoformat(), 0) + elapsed
        days = [start + timedelta(days=i) for i in range(7)]
        return [(day, totals.get(day.isoformat(), 0)) for day in days]

    def reading_streak(self, *, active_today: bool = False) -> int:
        """Count consecutive local calendar days across the library, allowing today to be unfinished."""
        with closing(self._connect()) as conn:
            days = {row[0] for row in conn.execute(
                "SELECT DISTINCT date(started_at, 'localtime') FROM reader_sessions WHERE duration_seconds > 0"
            )}
        today = date.today()
        if active_today:
            days.add(today.isoformat())
        day = today if today.isoformat() in days else today - timedelta(days=1)
        streak = 0
        while day.isoformat() in days:
            streak += 1
            day -= timedelta(days=1)
        return streak

    def reading_pace(self, book_id: str, elapsed: int, visited: int) -> float:
        """Estimate seconds per visited page or chapter, including the open session."""
        with closing(self._connect()) as conn:
            seconds, units = conn.execute(
                """SELECT SUM(duration_seconds), SUM(units_read) FROM reader_sessions
                   WHERE book_id=? AND duration_seconds > 0 AND units_read > 0""", (book_id,),
            ).fetchone()
        total_units = (units or 0) + visited
        if total_units < 2 or (seconds or 0) + elapsed < 30:
            return 0.0
        return ((seconds or 0) + elapsed) / total_units

    def get_book_reading_stats(self, book_id: str) -> tuple[int, int]:
        """Return ``(total_seconds, session_count)`` for *book_id*."""
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(duration_seconds), 0) AS secs, COUNT(*) AS cnt FROM reader_sessions WHERE book_id = ?",
                (book_id,),
            ).fetchone()
        if row is None:
            return (0, 0)
        return (int(row["secs"] or 0), int(row["cnt"] or 0))
