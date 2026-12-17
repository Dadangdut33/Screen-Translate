"""Relational SQLite persistence layer and fail-safe legacy upgrader."""

from __future__ import annotations

import json
import logging
import os
import shutil
import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QSettings

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 4

_BASE_SCHEMA_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS schema_meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS capture_presets (
        id TEXT PRIMARY KEY,
        position INTEGER NOT NULL,
        name TEXT NOT NULL,
        region_x INTEGER NOT NULL,
        region_y INTEGER NOT NULL,
        region_w INTEGER NOT NULL,
        region_h INTEGER NOT NULL,
        mode TEXT NOT NULL,
        ocr TEXT NOT NULL,
        provider TEXT NOT NULL,
        source TEXT NOT NULL,
        target TEXT NOT NULL,
        output TEXT NOT NULL,
        auto_capture INTEGER NOT NULL DEFAULT 0,
        window_match TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS custom_actions (
        id TEXT PRIMARY KEY,
        position INTEGER NOT NULL,
        name TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        icon TEXT NOT NULL DEFAULT 'mdi6.star-outline',
        sound_override_json TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS custom_action_steps (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        action_id TEXT NOT NULL REFERENCES custom_actions(id) ON DELETE CASCADE,
        position INTEGER NOT NULL,
        step_type TEXT NOT NULL,
        preset_id TEXT REFERENCES capture_presets(id) ON DELETE CASCADE,
        payload_json TEXT NOT NULL
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_custom_steps_action
        ON custom_action_steps(action_id, position)
    """,
    """
    CREATE TABLE IF NOT EXISTS hotkey_bindings (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        position INTEGER NOT NULL,
        action TEXT NOT NULL,
        preset_id TEXT REFERENCES capture_presets(id) ON DELETE CASCADE,
        custom_action_id TEXT REFERENCES custom_actions(id) ON DELETE CASCADE,
        shortcut TEXT NOT NULL DEFAULT '',
        delay_ms INTEGER NOT NULL DEFAULT 0,
        enabled INTEGER NOT NULL DEFAULT 1,
        description TEXT NOT NULL DEFAULT '',
        ipc_name TEXT NOT NULL DEFAULT '',
        icon TEXT NOT NULL DEFAULT '',
        task_settings_json TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS toolbar_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        surface TEXT NOT NULL CHECK(surface IN ('capture_window', 'snip_menu')),
        item_id TEXT NOT NULL,
        position INTEGER NOT NULL,
        action TEXT NOT NULL,
        preset_id TEXT REFERENCES capture_presets(id) ON DELETE CASCADE,
        custom_action_id TEXT REFERENCES custom_actions(id) ON DELETE CASCADE,
        enabled INTEGER NOT NULL DEFAULT 1,
        label TEXT NOT NULL DEFAULT '',
        icon TEXT NOT NULL DEFAULT '',
        row_num INTEGER NOT NULL DEFAULT 1,
        show_text INTEGER NOT NULL DEFAULT 0,
        expand INTEGER NOT NULL DEFAULT 0,
        button_color TEXT NOT NULL DEFAULT 'auto',
        icon_color TEXT NOT NULL DEFAULT 'auto',
        text_color TEXT NOT NULL DEFAULT 'auto',
        task_settings_json TEXT
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_toolbar_surface_pos
        ON toolbar_items(surface, position)
    """,
    """
    CREATE TABLE IF NOT EXISTS anki_decks (
        name TEXT PRIMARY KEY,
        position INTEGER NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS anki_cards (
        id TEXT PRIMARY KEY,
        position INTEGER NOT NULL,
        deck_name TEXT NOT NULL REFERENCES anki_decks(name) ON DELETE CASCADE,
        front TEXT NOT NULL,
        back TEXT NOT NULL,
        tags_json TEXT NOT NULL DEFAULT '[]',
        sentence TEXT NOT NULL DEFAULT '',
        image_path TEXT NOT NULL DEFAULT '',
        study_status TEXT NOT NULL DEFAULT 'new',
        review_count INTEGER NOT NULL DEFAULT 0,
        last_reviewed_at TEXT NOT NULL DEFAULT '',
        audio_path TEXT NOT NULL DEFAULT '',
        due_at TEXT NOT NULL DEFAULT '',
        interval_days INTEGER NOT NULL DEFAULT 0,
        ease_factor REAL NOT NULL DEFAULT 2.5
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_anki_cards_deck
        ON anki_cards(deck_name, position)
    """,
    """
    CREATE TABLE IF NOT EXISTS history_entries (
        id INTEGER PRIMARY KEY,
        from_lang TEXT NOT NULL DEFAULT '',
        to_lang TEXT NOT NULL DEFAULT '',
        query TEXT NOT NULL DEFAULT '',
        result TEXT NOT NULL DEFAULT '',
        engine TEXT NOT NULL DEFAULT '',
        ocr_run_id TEXT NOT NULL DEFAULT '',
        ocr_image_tags_json TEXT NOT NULL DEFAULT '[]',
        ocr_image_paths_json TEXT NOT NULL DEFAULT '[]',
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_history_ocr_run_id
        ON history_entries(ocr_run_id)
    """,
    """
    CREATE TABLE IF NOT EXISTS provider_profiles (
        provider_group TEXT NOT NULL,
        position INTEGER NOT NULL,
        profile_id TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        PRIMARY KEY (provider_group, profile_id)
    )
    """,
)

READER_SCHEMA_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS reader_categories (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL UNIQUE,
        position INTEGER NOT NULL DEFAULT 0,
        color TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS reader_books (
        id TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        author TEXT NOT NULL DEFAULT '',
        format TEXT NOT NULL,
        file_path TEXT NOT NULL,
        storage_mode TEXT NOT NULL DEFAULT 'link',
        file_hash TEXT NOT NULL DEFAULT '',
        cover_path TEXT NOT NULL DEFAULT '',
        category_id TEXT REFERENCES reader_categories(id) ON DELETE SET NULL,
        tags_json TEXT NOT NULL DEFAULT '[]',
        status TEXT NOT NULL DEFAULT 'planning',
        is_favorite INTEGER NOT NULL DEFAULT 0,
        source_lang TEXT NOT NULL DEFAULT 'auto',
        target_langs_json TEXT NOT NULL DEFAULT '[]',
        total_units INTEGER NOT NULL DEFAULT 0,
        current_unit INTEGER NOT NULL DEFAULT 0,
        scroll_ratio REAL NOT NULL DEFAULT 0.0,
        has_selectable_text INTEGER NOT NULL DEFAULT 1,
        ocr_pdf_path TEXT NOT NULL DEFAULT '',
        translated_copy_path TEXT NOT NULL DEFAULT '',
        translated_title TEXT NOT NULL DEFAULT '',
        translated_author TEXT NOT NULL DEFAULT '',
        translated_toc_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL DEFAULT '',
        needs_ocr INTEGER NOT NULL DEFAULT 0,
        needs_translation INTEGER NOT NULL DEFAULT 0,
        ocr_output_path TEXT NOT NULL DEFAULT '',
        last_opened_at TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_reader_books_category
        ON reader_books(category_id)
    """,
    """
    CREATE TABLE IF NOT EXISTS reader_translations (
        book_id TEXT NOT NULL REFERENCES reader_books(id) ON DELETE CASCADE,
        unit_index INTEGER NOT NULL,
        target_lang TEXT NOT NULL,
        engine TEXT NOT NULL DEFAULT '',
        source_blocks_json TEXT NOT NULL DEFAULT '[]',
        translated_blocks_json TEXT NOT NULL DEFAULT '[]',
        updated_at TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (book_id, unit_index, target_lang)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS reader_revisions (
        id INTEGER PRIMARY KEY,
        book_id TEXT NOT NULL REFERENCES reader_books(id) ON DELETE CASCADE,
        unit_index INTEGER NOT NULL,
        target_lang TEXT NOT NULL,
        engine TEXT NOT NULL,
        source_blocks_json TEXT NOT NULL,
        translated_blocks_json TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS reader_revision_lookup ON reader_revisions(book_id, unit_index, target_lang, id)
    """,
    """
    CREATE TABLE IF NOT EXISTS reader_notes (
        id TEXT PRIMARY KEY,
        book_id TEXT NOT NULL REFERENCES reader_books(id) ON DELETE CASCADE,
        title TEXT NOT NULL DEFAULT '',
        content_md TEXT NOT NULL DEFAULT '',
        unit_index INTEGER NOT NULL DEFAULT -1,
        quote_text TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_reader_notes_book
        ON reader_notes(book_id)
    """,
    """
    CREATE TABLE IF NOT EXISTS reader_highlights (
        id TEXT PRIMARY KEY,
        book_id TEXT NOT NULL REFERENCES reader_books(id) ON DELETE CASCADE,
        unit_index INTEGER NOT NULL,
        block_index INTEGER NOT NULL DEFAULT 0,
        start_offset INTEGER NOT NULL DEFAULT 0,
        end_offset INTEGER NOT NULL DEFAULT 0,
        selected_text TEXT NOT NULL,
        target_lang TEXT NOT NULL DEFAULT '',
        color TEXT NOT NULL DEFAULT 'yellow',
        note_id TEXT REFERENCES reader_notes(id) ON DELETE SET NULL,
        created_at TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_reader_highlights_book_unit
        ON reader_highlights(book_id, unit_index)
    """,
    """
    CREATE TABLE IF NOT EXISTS reader_bookmarks (
        id TEXT PRIMARY KEY,
        book_id TEXT NOT NULL REFERENCES reader_books(id) ON DELETE CASCADE,
        unit_index INTEGER NOT NULL,
        scroll_ratio REAL NOT NULL DEFAULT 0.0,
        label TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS reader_glossaries (
        id TEXT PRIMARY KEY,
        book_id TEXT NOT NULL REFERENCES reader_books(id) ON DELETE CASCADE,
        source_term TEXT NOT NULL,
        target_term TEXT NOT NULL,
        case_sensitive INTEGER NOT NULL DEFAULT 0,
        notes TEXT NOT NULL DEFAULT '',
        UNIQUE (book_id, source_term)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS reader_card_links (
        book_id TEXT NOT NULL REFERENCES reader_books(id) ON DELETE CASCADE,
        card_id TEXT NOT NULL,
        unit_index INTEGER,
        PRIMARY KEY (book_id, card_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS reader_vocabulary (
        language TEXT NOT NULL,
        term TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('unknown', 'learning', 'mastered')),
        PRIMARY KEY(language, term)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS reader_sessions (
        id TEXT PRIMARY KEY,
        book_id TEXT NOT NULL REFERENCES reader_books(id) ON DELETE CASCADE,
        started_at TEXT NOT NULL,
        duration_seconds INTEGER NOT NULL DEFAULT 0,
        units_read INTEGER NOT NULL DEFAULT 0
    )
    """,
)

_BASE_SCHEMA_STATEMENTS = _BASE_SCHEMA_STATEMENTS + READER_SCHEMA_STATEMENTS


def _migrate_v1_to_v2(conn: sqlite3.Connection) -> None:
    """Add sentence-mining and study-tracking columns to legacy v1 ``anki_cards`` tables."""
    existing_card_cols = {
        str(row[1]) for row in conn.execute("PRAGMA table_info(anki_cards)").fetchall()
    }
    for col_name, col_def in (
        ("sentence", "TEXT NOT NULL DEFAULT ''"),
        ("image_path", "TEXT NOT NULL DEFAULT ''"),
        ("study_status", "TEXT NOT NULL DEFAULT 'new'"),
        ("review_count", "INTEGER NOT NULL DEFAULT 0"),
        ("last_reviewed_at", "TEXT NOT NULL DEFAULT ''"),
    ):
        if col_name not in existing_card_cols:
            conn.execute(f"ALTER TABLE anki_cards ADD COLUMN {col_name} {col_def}")


def _migrate_v2_to_v3(conn: sqlite3.Connection) -> None:
    """Add audio attachment and SM-2 scheduling columns to v2 ``anki_cards`` tables."""
    existing_card_cols = {
        str(row[1]) for row in conn.execute("PRAGMA table_info(anki_cards)").fetchall()
    }
    for col_name, col_def in (
        ("audio_path", "TEXT NOT NULL DEFAULT ''"),
        ("due_at", "TEXT NOT NULL DEFAULT ''"),
        ("interval_days", "INTEGER NOT NULL DEFAULT 0"),
        ("ease_factor", "REAL NOT NULL DEFAULT 2.5"),
    ):
        if col_name not in existing_card_cols:
            conn.execute(f"ALTER TABLE anki_cards ADD COLUMN {col_name} {col_def}")


def _migrate_v3_to_v4(conn: sqlite3.Connection) -> None:
    """Create relational PDF/EPUB Reader tables for v3 databases."""
    for stmt in READER_SCHEMA_STATEMENTS:
        conn.execute(stmt)


SCHEMA_MIGRATIONS: tuple[tuple[int, Callable[[sqlite3.Connection], None]], ...] = (
    (2, _migrate_v1_to_v2),
    (3, _migrate_v2_to_v3),
    (4, _migrate_v3_to_v4),
)


def _detect_schema_version(conn: sqlite3.Connection) -> int:
    """Inspect ``PRAGMA user_version``, ``schema_meta``, and tables to infer existing schema version."""
    uv = int(conn.execute("PRAGMA user_version").fetchone()[0])
    if uv > 0:
        return uv

    has_meta = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_meta' LIMIT 1"
    ).fetchone()
    if has_meta is not None:
        row = conn.execute(
            "SELECT value FROM schema_meta WHERE key = 'schema_version' LIMIT 1"
        ).fetchone()
        if row is not None:
            try:
                parsed = int(row[0])
            except (TypeError, ValueError):
                parsed = 0
            if parsed > 0:
                return parsed

    has_anki_cards = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'anki_cards' LIMIT 1"
    ).fetchone()
    if has_anki_cards is not None:
        return 1
    return 0

PROFILE_SETTING_KEYS: tuple[str, ...] = (
    "vision_profiles",
    "libre_profiles",
    "argos_profiles",
    "deepl_profiles",
    "openrouter_profiles",
    "openai_compatible_profiles",
    "proxy_collections",
)

CORE_RELATIONAL_KEYS: tuple[str, ...] = (
    "capture_presets",
    "custom_actions",
    "hotkey_bindings",
    "capture_window_toolbar_items",
    "snip_menu_items",
    "anki_decks",
    "anki_drafts",
)

SQLITE_ROUTED_KEYS: frozenset[str] = frozenset((*CORE_RELATIONAL_KEYS, *PROFILE_SETTING_KEYS))

ProgressCallback = Callable[[int, int, str], None]


@dataclass(frozen=True)
class StorageUpgradeReport:
    """Result summary produced by database initialization or legacy migration."""

    ok: bool
    upgraded: bool
    fallback_active: bool
    schema_version: int
    db_path: str
    backup_dir: str = ""
    counts: dict[str, int] = field(default_factory=dict)
    error: str = ""
    recovered_corrupt_path: str = ""


def resolve_database_path(settings_path: Path) -> Path:
    """Resolve the SQLite database file path paired with *settings_path*."""
    if settings_path.name == "settings.ini":
        return settings_path.parent / "app_data.db"
    return settings_path.with_suffix(".db")


def _safe_json_loads(raw: object, default: Any) -> Any:
    if raw is None:
        return default
    if isinstance(raw, (list, dict)):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return default
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return default


def _parse_qsettings_list(qs: QSettings, key: str) -> list[Any]:
    raw = qs.value(key, [])
    if isinstance(raw, list):
        return raw
    if isinstance(raw, str):
        parsed = _safe_json_loads(raw, [])
        return parsed if isinstance(parsed, list) else []
    return []


def _extract_preset_id(action: str) -> str | None:
    if action.startswith("capture_preset:"):
        ident = action.removeprefix("capture_preset:").strip()
        return ident or None
    return None


def _extract_custom_action_id(action: str) -> str | None:
    if action.startswith("custom:"):
        ident = action.strip()
        return ident if len(ident) > len("custom:") else None
    return None


class AppDatabase:
    """Thread-safe per-operation SQLite persistence wrapper for relational app entities."""

    def __init__(self, db_path: Path) -> None:
        self.path = Path(db_path)

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA temp_store = MEMORY")
        return conn

    def initialize_schema(self, *, wal: bool = True) -> None:
        """Create or migrate schema tables/indexes idempotently and record schema metadata."""
        with closing(self._connect()) as conn:
            # Changing journal_mode is disallowed inside an active transaction in SQLite.
            conn.execute(f"PRAGMA journal_mode = {'WAL' if wal else 'DELETE'}")
            with conn:
                current_version = _detect_schema_version(conn)
                for stmt in _BASE_SCHEMA_STATEMENTS:
                    conn.execute(stmt)
                if 0 < current_version < SCHEMA_VERSION:
                    for target_ver, migrate_fn in SCHEMA_MIGRATIONS:
                        if current_version < target_ver <= SCHEMA_VERSION:
                            migrate_fn(conn)
                conn.execute(
                    "INSERT OR REPLACE INTO schema_meta (key, value) VALUES ('schema_version', ?)",
                    (str(SCHEMA_VERSION),),
                )
                if current_version != SCHEMA_VERSION:
                    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def verify_integrity(self) -> tuple[bool, str]:
        """Run SQLite ``integrity_check`` and ``foreign_key_check``."""
        with closing(self._connect()) as conn:
            integrity = str(conn.execute("PRAGMA integrity_check").fetchone()[0])
            if integrity.lower() != "ok":
                return False, f"integrity_check failed: {integrity}"
            fk_rows = conn.execute("PRAGMA foreign_key_check").fetchall()
            if fk_rows:
                return False, f"foreign_key_check reported {len(fk_rows)} violation(s)"
        return True, "ok"

    def checkpoint_wal(self) -> None:
        """Flush WAL changes cleanly into the main database file before copy/move."""
        if not self.path.is_file():
            return
        with closing(self._connect()) as conn:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def summary_counts(self) -> dict[str, int]:
        """Return record counts per SQLite domain."""
        tables = (
            ("capture_presets", "capture_presets"),
            ("custom_actions", "custom_actions"),
            ("hotkey_bindings", "hotkey_bindings"),
            ("anki_decks", "anki_decks"),
            ("anki_cards", "anki_cards"),
            ("history_entries", "history_entries"),
            ("provider_profiles", "provider_profiles"),
        )
        counts: dict[str, int] = {}
        with closing(self._connect()) as conn:
            for key, table in tables:
                counts[key] = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            counts["capture_window_toolbar_items"] = int(
                conn.execute(
                    "SELECT COUNT(*) FROM toolbar_items WHERE surface = 'capture_window'"
                ).fetchone()[0]
            )
            counts["snip_menu_items"] = int(
                conn.execute(
                    "SELECT COUNT(*) FROM toolbar_items WHERE surface = 'snip_menu'"
                ).fetchone()[0]
            )
        return counts

    # ------------------------------------------------------------------
    # Keyed settings bridge
    # ------------------------------------------------------------------

    @staticmethod
    def _seed_meta(conn: sqlite3.Connection, key: str) -> None:
        conn.execute(
            "INSERT OR REPLACE INTO schema_meta (key, value) VALUES (?, '1')",
            (f"seeded:{key}",),
        )

    @staticmethod
    def _has_key(conn: sqlite3.Connection, key: str) -> bool:
        row = conn.execute(
            "SELECT 1 FROM schema_meta WHERE key = ? LIMIT 1",
            (f"seeded:{key}",),
        ).fetchone()
        return row is not None

    def has_key(self, key: str) -> bool:
        """Return True if *key* has been explicitly persisted or migrated in SQLite."""
        with closing(self._connect()) as conn:
            return self._has_key(conn, key)

    def seeded_keys(self) -> list[str]:
        """Return all routed settings keys currently seeded in SQLite."""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT key FROM schema_meta WHERE key LIKE 'seeded:%'"
            ).fetchall()
        return [str(r[0]).removeprefix("seeded:") for r in rows]

    def clear_config_tables(self) -> None:
        """Reset relational configuration tables while preserving translation history."""
        with closing(self._connect()) as conn:
            with conn:
                conn.execute("DELETE FROM toolbar_items")
                conn.execute("DELETE FROM hotkey_bindings")
                conn.execute("DELETE FROM custom_action_steps")
                conn.execute("DELETE FROM custom_actions")
                conn.execute("DELETE FROM capture_presets")
                conn.execute("DELETE FROM reader_card_links")
                conn.execute("DELETE FROM anki_cards")
                conn.execute("DELETE FROM anki_decks")
                conn.execute("DELETE FROM provider_profiles")
                conn.execute("DELETE FROM schema_meta WHERE key LIKE 'seeded:%'")

    def get_setting(self, key: str) -> list[Any] | None:
        """Read one routed settings key from SQLite, returning None if unseeded."""
        if key not in SQLITE_ROUTED_KEYS:
            return None
        with closing(self._connect()) as conn:
            if not self._has_key(conn, key):
                return None
            if key == "capture_presets":
                return self._load_capture_presets(conn)
            if key == "custom_actions":
                return self._load_custom_actions(conn)
            if key == "hotkey_bindings":
                return self._load_hotkey_bindings(conn)
            if key == "capture_window_toolbar_items":
                return self._load_toolbar_items(conn, "capture_window")
            if key == "snip_menu_items":
                return self._load_toolbar_items(conn, "snip_menu")
            if key == "anki_decks":
                return self._load_anki_decks(conn)
            if key == "anki_drafts":
                return self._load_anki_cards(conn)
            if key in PROFILE_SETTING_KEYS:
                return self._load_provider_profiles(conn, key)
        return None

    def set_setting(self, key: str, value: Any) -> None:
        """Persist one routed settings key into its relational SQLite table(s)."""
        items = list(value) if isinstance(value, list) else []
        if key == "capture_presets":
            self.save_capture_presets(items)
        elif key == "custom_actions":
            self.save_custom_actions(items)
        elif key == "hotkey_bindings":
            self.save_hotkey_bindings(items)
        elif key == "capture_window_toolbar_items":
            self.save_toolbar_items("capture_window", items)
        elif key == "snip_menu_items":
            self.save_toolbar_items("snip_menu", items)
        elif key == "anki_decks":
            self.save_anki_decks(items)
        elif key == "anki_drafts":
            self.save_anki_cards(items)
        elif key in PROFILE_SETTING_KEYS:
            self.save_provider_profiles(key, items)

    # ------------------------------------------------------------------
    # Capture Presets & Cascading Delete
    # ------------------------------------------------------------------

    @staticmethod
    def _load_capture_presets(conn: sqlite3.Connection) -> list[dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT id, name, region_x, region_y, region_w, region_h,
                   mode, ocr, provider, source, target, output,
                   auto_capture, window_match
            FROM capture_presets
            ORDER BY position ASC
            """
        ).fetchall()
        return [
            {
                "id": str(r["id"]),
                "name": str(r["name"]),
                "region": [int(r["region_x"]), int(r["region_y"]), int(r["region_w"]), int(r["region_h"])],
                "mode": str(r["mode"]),
                "ocr": str(r["ocr"]),
                "provider": str(r["provider"]),
                "source": str(r["source"]),
                "target": str(r["target"]),
                "output": str(r["output"]),
                "auto_capture": bool(r["auto_capture"]),
                "window_match": str(r["window_match"] or ""),
            }
            for r in rows
        ]

    def load_capture_presets(self) -> list[dict[str, Any]]:
        with closing(self._connect()) as conn:
            return self._load_capture_presets(conn)

    def save_capture_presets(self, presets: list[dict[str, Any]]) -> None:
        cleaned: list[tuple[int, dict[str, Any], tuple[int, int, int, int]]] = []
        seen_ids: set[str] = set()
        for idx, row in enumerate(presets):
            if not isinstance(row, dict):
                continue
            pid = str(row.get("id", "") or "").strip()
            region = row.get("region")
            if not pid or pid in seen_ids or not isinstance(region, (list, tuple)) or len(region) != 4:
                continue
            try:
                rx, ry, rw, rh = (int(v) for v in region)
            except (TypeError, ValueError):
                continue
            seen_ids.add(pid)
            cleaned.append((idx, row, (rx, ry, rw, rh)))

        with closing(self._connect()) as conn:
            with conn:
                if seen_ids:
                    placeholders = ",".join("?" for _ in seen_ids)
                    conn.execute(
                        f"DELETE FROM capture_presets WHERE id NOT IN ({placeholders})",
                        tuple(seen_ids),
                    )
                else:
                    conn.execute("DELETE FROM capture_presets")
                for pos, row, (rx, ry, rw, rh) in cleaned:
                    conn.execute(
                        """
                        INSERT INTO capture_presets (
                            id, position, name, region_x, region_y, region_w, region_h,
                            mode, ocr, provider, source, target, output, auto_capture, window_match
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(id) DO UPDATE SET
                            position = excluded.position,
                            name = excluded.name,
                            region_x = excluded.region_x,
                            region_y = excluded.region_y,
                            region_w = excluded.region_w,
                            region_h = excluded.region_h,
                            mode = excluded.mode,
                            ocr = excluded.ocr,
                            provider = excluded.provider,
                            source = excluded.source,
                            target = excluded.target,
                            output = excluded.output,
                            auto_capture = excluded.auto_capture,
                            window_match = excluded.window_match
                        """,
                        (
                            str(row["id"]),
                            pos,
                            str(row.get("name", "")),
                            rx,
                            ry,
                            rw,
                            rh,
                            str(row.get("mode", "Floating Window")),
                            str(row.get("ocr", "Tesseract")),
                            str(row.get("provider", "None")),
                            str(row.get("source", "auto")),
                            str(row.get("target", "en")),
                            str(row.get("output", "translate")),
                            1 if bool(row.get("auto_capture", False)) else 0,
                            str(row.get("window_match", "") or ""),
                        ),
                    )
                self._seed_meta(conn, "capture_presets")

    def delete_capture_preset(self, preset_id: str) -> dict[str, int]:
        """Delete *preset_id* via SQLite ``ON DELETE CASCADE`` and return removed counts."""
        pid = str(preset_id or "").strip()
        if not pid:
            return {"presets": 0, "hotkeys": 0, "toolbar_items": 0, "snip_items": 0, "custom_steps": 0}
        with closing(self._connect()) as conn:
            with conn:
                exists = conn.execute(
                    "SELECT 1 FROM capture_presets WHERE id = ?",
                    (pid,),
                ).fetchone()
                if exists is None:
                    return {"presets": 0, "hotkeys": 0, "toolbar_items": 0, "snip_items": 0, "custom_steps": 0}
                hotkeys_cnt = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM hotkey_bindings WHERE preset_id = ?",
                        (pid,),
                    ).fetchone()[0]
                )
                tb_cnt = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM toolbar_items WHERE surface = 'capture_window' AND preset_id = ?",
                        (pid,),
                    ).fetchone()[0]
                )
                snip_cnt = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM toolbar_items WHERE surface = 'snip_menu' AND preset_id = ?",
                        (pid,),
                    ).fetchone()[0]
                )
                steps_cnt = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM custom_action_steps WHERE preset_id = ?",
                        (pid,),
                    ).fetchone()[0]
                )
                conn.execute("DELETE FROM capture_presets WHERE id = ?", (pid,))
                self._seed_meta(conn, "capture_presets")
        return {
            "presets": 1,
            "hotkeys": hotkeys_cnt,
            "toolbar_items": tb_cnt,
            "snip_items": snip_cnt,
            "custom_steps": steps_cnt,
        }

    # ------------------------------------------------------------------
    # Custom Actions & Steps
    # ------------------------------------------------------------------

    @staticmethod
    def _load_custom_actions(conn: sqlite3.Connection) -> list[dict[str, Any]]:
        actions = conn.execute(
            """
            SELECT id, name, description, icon, sound_override_json
            FROM custom_actions
            ORDER BY position ASC
            """
        ).fetchall()
        steps = conn.execute(
            """
            SELECT action_id, payload_json
            FROM custom_action_steps
            ORDER BY action_id, position ASC
            """
        ).fetchall()

        steps_by_action: dict[str, list[dict[str, Any]]] = {}
        for s in steps:
            parsed = _safe_json_loads(s["payload_json"], None)
            if isinstance(parsed, dict):
                steps_by_action.setdefault(str(s["action_id"]), []).append(parsed)

        result: list[dict[str, Any]] = []
        for row in actions:
            aid = str(row["id"])
            entry: dict[str, Any] = {
                "id": aid,
                "name": str(row["name"]),
                "description": str(row["description"] or ""),
                "icon": str(row["icon"] or "mdi6.star-outline"),
                "steps": steps_by_action.get(aid, []),
            }
            sov = _safe_json_loads(row["sound_override_json"], None)
            if isinstance(sov, dict) and sov:
                entry["sound_override"] = sov
            result.append(entry)
        return result

    def load_custom_actions(self) -> list[dict[str, Any]]:
        with closing(self._connect()) as conn:
            return self._load_custom_actions(conn)

    def save_custom_actions(self, actions: list[dict[str, Any]]) -> None:
        cleaned: list[tuple[int, dict[str, Any]]] = []
        seen_ids: set[str] = set()
        for idx, row in enumerate(actions):
            if not isinstance(row, dict):
                continue
            aid = str(row.get("id", "") or "").strip()
            if not aid or aid in seen_ids:
                continue
            seen_ids.add(aid)
            cleaned.append((idx, row))

        with closing(self._connect()) as conn:
            with conn:
                known_presets = {
                    str(r[0]) for r in conn.execute("SELECT id FROM capture_presets").fetchall()
                }
                if seen_ids:
                    placeholders = ",".join("?" for _ in seen_ids)
                    conn.execute(
                        f"DELETE FROM custom_actions WHERE id NOT IN ({placeholders})",
                        tuple(seen_ids),
                    )
                else:
                    conn.execute("DELETE FROM custom_actions")

                step_rows: list[tuple[str, int, str, str | None, str]] = []
                for pos, row in cleaned:
                    aid = str(row["id"])
                    sov = row.get("sound_override")
                    sov_json = (
                        json.dumps(sov, sort_keys=True)
                        if isinstance(sov, dict) and sov
                        else None
                    )
                    conn.execute(
                        """
                        INSERT INTO custom_actions (id, position, name, description, icon, sound_override_json)
                        VALUES (?, ?, ?, ?, ?, ?)
                        ON CONFLICT(id) DO UPDATE SET
                            position = excluded.position,
                            name = excluded.name,
                            description = excluded.description,
                            icon = excluded.icon,
                            sound_override_json = excluded.sound_override_json
                        """,
                        (
                            aid,
                            pos,
                            str(row.get("name", "")),
                            str(row.get("description", "") or ""),
                            str(row.get("icon", "mdi6.star-outline") or "mdi6.star-outline"),
                            sov_json,
                        ),
                    )
                    conn.execute("DELETE FROM custom_action_steps WHERE action_id = ?", (aid,))
                    raw_steps = row.get("steps")
                    if isinstance(raw_steps, list):
                        for s_idx, step in enumerate(raw_steps):
                            if not isinstance(step, dict):
                                continue
                            step_type = str(step.get("type", "")).strip()
                            raw_pid = (
                                str(step.get("preset_id", "")).strip()
                                if step_type == "change_capture_preset"
                                else ""
                            )
                            fk_pid = raw_pid if raw_pid in known_presets else None
                            step_rows.append((aid, s_idx, step_type, fk_pid, json.dumps(step, sort_keys=True)))
                if step_rows:
                    conn.executemany(
                        """
                        INSERT INTO custom_action_steps (
                            action_id, position, step_type, preset_id, payload_json
                        ) VALUES (?, ?, ?, ?, ?)
                        """,
                        step_rows,
                    )
                self._seed_meta(conn, "custom_actions")

    # ------------------------------------------------------------------
    # Hotkey Bindings
    # ------------------------------------------------------------------

    @staticmethod
    def _load_hotkey_bindings(conn: sqlite3.Connection) -> list[dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT action, shortcut, delay_ms, enabled, description, ipc_name, icon, task_settings_json
            FROM hotkey_bindings
            ORDER BY position ASC
            """
        ).fetchall()
        result: list[dict[str, Any]] = []
        for r in rows:
            entry: dict[str, Any] = {
                "action": str(r["action"]),
                "shortcut": str(r["shortcut"] or ""),
                "delay_ms": int(r["delay_ms"]),
                "enabled": bool(r["enabled"]),
            }
            if r["description"]:
                entry["description"] = str(r["description"])
            if r["ipc_name"]:
                entry["ipc_name"] = str(r["ipc_name"])
            if r["icon"]:
                entry["icon"] = str(r["icon"])
            ts = _safe_json_loads(r["task_settings_json"], None)
            if isinstance(ts, dict) and ts:
                entry["task_settings"] = ts
            result.append(entry)
        return result

    def load_hotkey_bindings(self) -> list[dict[str, Any]]:
        with closing(self._connect()) as conn:
            return self._load_hotkey_bindings(conn)

    def save_hotkey_bindings(self, bindings: list[dict[str, Any]]) -> None:
        with closing(self._connect()) as conn:
            with conn:
                known_presets = {
                    str(r[0]) for r in conn.execute("SELECT id FROM capture_presets").fetchall()
                }
                known_customs = {
                    str(r[0]) for r in conn.execute("SELECT id FROM custom_actions").fetchall()
                }
                conn.execute("DELETE FROM hotkey_bindings")
                rows_to_insert: list[tuple[Any, ...]] = []
                pos = 0
                for row in bindings:
                    if not isinstance(row, dict):
                        continue
                    action = str(row.get("action", "")).strip()
                    if not action:
                        continue
                    raw_pid = _extract_preset_id(action)
                    raw_cid = _extract_custom_action_id(action)
                    fk_pid = raw_pid if raw_pid and raw_pid in known_presets else None
                    fk_cid = raw_cid if raw_cid and raw_cid in known_customs else None
                    ts = row.get("task_settings")
                    ts_json = json.dumps(ts, sort_keys=True) if isinstance(ts, dict) and ts else None
                    rows_to_insert.append(
                        (
                            pos,
                            action,
                            fk_pid,
                            fk_cid,
                            str(row.get("shortcut", "") or ""),
                            int(row.get("delay_ms", 0) or 0),
                            1 if bool(row.get("enabled", True)) else 0,
                            str(row.get("description", "") or ""),
                            str(row.get("ipc_name", "") or ""),
                            str(row.get("icon", "") or ""),
                            ts_json,
                        )
                    )
                    pos += 1
                if rows_to_insert:
                    conn.executemany(
                        """
                        INSERT INTO hotkey_bindings (
                            position, action, preset_id, custom_action_id, shortcut,
                            delay_ms, enabled, description, ipc_name, icon, task_settings_json
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        rows_to_insert,
                    )
                self._seed_meta(conn, "hotkey_bindings")

    # ------------------------------------------------------------------
    # Capture Toolbar & Snip Quick Menu Items
    # ------------------------------------------------------------------

    @staticmethod
    def _load_toolbar_items(conn: sqlite3.Connection, surface: str) -> list[dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT item_id, action, enabled, label, icon, row_num, show_text, expand,
                   button_color, icon_color, text_color, task_settings_json
            FROM toolbar_items
            WHERE surface = ?
            ORDER BY position ASC
            """,
            (surface,),
        ).fetchall()
        result: list[dict[str, Any]] = []
        for r in rows:
            entry: dict[str, Any] = {
                "id": str(r["item_id"]),
                "action": str(r["action"]),
                "enabled": bool(r["enabled"]),
                "icon": str(r["icon"] or ""),
                "label": str(r["label"] or ""),
                "row": int(r["row_num"]),
                "show_text": bool(r["show_text"]),
            }
            if surface == "capture_window":
                entry["expand"] = bool(r["expand"])
            for col in ("button_color", "icon_color", "text_color"):
                val = str(r[col] or "auto")
                if val != "auto":
                    entry[col] = val
            ts = _safe_json_loads(r["task_settings_json"], None)
            if isinstance(ts, dict) and ts:
                entry["task_settings"] = ts
            result.append(entry)
        return result

    def load_toolbar_items(self, surface: str) -> list[dict[str, Any]]:
        with closing(self._connect()) as conn:
            return self._load_toolbar_items(conn, surface)

    def save_toolbar_items(self, surface: str, items: list[dict[str, Any]]) -> None:
        meta_key = "capture_window_toolbar_items" if surface == "capture_window" else "snip_menu_items"
        with closing(self._connect()) as conn:
            with conn:
                known_presets = {
                    str(r[0]) for r in conn.execute("SELECT id FROM capture_presets").fetchall()
                }
                known_customs = {
                    str(r[0]) for r in conn.execute("SELECT id FROM custom_actions").fetchall()
                }
                conn.execute("DELETE FROM toolbar_items WHERE surface = ?", (surface,))
                rows_to_insert: list[tuple[Any, ...]] = []
                pos = 0
                for row in items:
                    if not isinstance(row, dict):
                        continue
                    action = str(row.get("action", "")).strip()
                    if not action:
                        continue
                    raw_pid = _extract_preset_id(action)
                    raw_cid = _extract_custom_action_id(action)
                    fk_pid = raw_pid if raw_pid and raw_pid in known_presets else None
                    fk_cid = raw_cid if raw_cid and raw_cid in known_customs else None
                    ts = row.get("task_settings")
                    ts_json = json.dumps(ts, sort_keys=True) if isinstance(ts, dict) and ts else None
                    rows_to_insert.append(
                        (
                            surface,
                            str(row.get("id", "") or f"item_{pos}_{action}"),
                            pos,
                            action,
                            fk_pid,
                            fk_cid,
                            1 if bool(row.get("enabled", True)) else 0,
                            str(row.get("label", "") or ""),
                            str(row.get("icon", "") or ""),
                            int(row.get("row", 1) or 1),
                            1 if bool(row.get("show_text", False)) else 0,
                            1 if bool(row.get("expand", False)) else 0,
                            str(row.get("button_color", "auto") or "auto"),
                            str(row.get("icon_color", "auto") or "auto"),
                            str(row.get("text_color", "auto") or "auto"),
                            ts_json,
                        )
                    )
                    pos += 1
                if rows_to_insert:
                    conn.executemany(
                        """
                        INSERT INTO toolbar_items (
                            surface, item_id, position, action, preset_id, custom_action_id,
                            enabled, label, icon, row_num, show_text, expand,
                            button_color, icon_color, text_color, task_settings_json
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        rows_to_insert,
                    )
                self._seed_meta(conn, meta_key)

    # ------------------------------------------------------------------
    # Anki Decks & Cards
    # ------------------------------------------------------------------

    @staticmethod
    def _load_anki_decks(conn: sqlite3.Connection) -> list[str]:
        rows = conn.execute("SELECT name FROM anki_decks ORDER BY position ASC").fetchall()
        return [str(r["name"]) for r in rows]

    def load_anki_decks(self) -> list[str]:
        with closing(self._connect()) as conn:
            return self._load_anki_decks(conn)

    def save_anki_decks(self, decks: list[Any]) -> None:
        cleaned: list[str] = []
        seen: set[str] = set()
        for item in decks:
            name = str(item or "").strip() or "Default"
            if name not in seen:
                seen.add(name)
                cleaned.append(name)

        with closing(self._connect()) as conn:
            with conn:
                if seen:
                    placeholders = ",".join("?" for _ in seen)
                    conn.execute(
                        f"DELETE FROM anki_decks WHERE name NOT IN ({placeholders})",
                        tuple(seen),
                    )
                else:
                    conn.execute("DELETE FROM anki_decks")
                conn.execute("DELETE FROM reader_card_links WHERE card_id NOT IN (SELECT id FROM anki_cards)")
                if cleaned:
                    conn.executemany(
                        """
                        INSERT INTO anki_decks (name, position) VALUES (?, ?)
                        ON CONFLICT(name) DO UPDATE SET position = excluded.position
                        """,
                        [(name, pos) for pos, name in enumerate(cleaned)],
                    )
                self._seed_meta(conn, "anki_decks")

    @staticmethod
    def _clamp_ease_factor(value: Any) -> float:
        if isinstance(value, bool):
            return 2.5
        if isinstance(value, (int, float, str)):
            try:
                parsed = float(value)
            except ValueError:
                return 2.5
            if parsed != parsed:
                return 2.5
            return max(1.3, min(3.5, parsed))
        return 2.5

    @staticmethod
    def _clamp_interval_days(value: Any) -> int:
        if isinstance(value, bool):
            return 0
        if isinstance(value, (int, float, str)):
            try:
                return max(0, int(value))
            except ValueError:
                return 0
        return 0

    @staticmethod
    def _load_anki_cards(conn: sqlite3.Connection) -> list[dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT id, deck_name, front, back, tags_json,
                   sentence, image_path, study_status, review_count, last_reviewed_at,
                   audio_path, due_at, interval_days, ease_factor
            FROM anki_cards
            ORDER BY position ASC
            """
        ).fetchall()
        result: list[dict[str, Any]] = []
        for r in rows:
            tags = _safe_json_loads(r["tags_json"], [])
            status_raw = str(r["study_status"] or "").strip().lower()
            study_status = status_raw if status_raw in {"new", "learning", "known"} else "new"
            result.append(
                {
                    "id": str(r["id"]),
                    "front": str(r["front"]),
                    "back": str(r["back"]),
                    "tags": [str(t) for t in tags] if isinstance(tags, list) else [],
                    "deck": str(r["deck_name"]),
                    "sentence": str(r["sentence"] or ""),
                    "image_path": str(r["image_path"] or ""),
                    "study_status": study_status,
                    "review_count": max(0, int(r["review_count"] or 0)),
                    "last_reviewed_at": str(r["last_reviewed_at"] or ""),
                    "audio_path": str(r["audio_path"] or ""),
                    "due_at": str(r["due_at"] or ""),
                    "interval_days": AppDatabase._clamp_interval_days(r["interval_days"]),
                    "ease_factor": AppDatabase._clamp_ease_factor(r["ease_factor"]),
                }
            )
        return result

    def load_anki_cards(self) -> list[dict[str, Any]]:
        with closing(self._connect()) as conn:
            return self._load_anki_cards(conn)

    def save_anki_cards(self, cards: list[dict[str, Any]]) -> None:
        with closing(self._connect()) as conn:
            with conn:
                existing_decks = {
                    str(r[0]) for r in conn.execute("SELECT name FROM anki_decks").fetchall()
                }
                next_deck_pos = len(existing_decks)
                conn.execute("DELETE FROM anki_cards")
                missing_decks: list[tuple[str, int]] = []
                card_rows: list[tuple[Any, ...]] = []
                pos = 0
                seen_ids: set[str] = set()
                for row in cards:
                    if not isinstance(row, dict):
                        continue
                    cid = str(row.get("id", "") or "").strip()
                    front = row.get("front")
                    back = row.get("back")
                    if not cid or cid in seen_ids or not isinstance(front, str) or not isinstance(back, str):
                        continue
                    seen_ids.add(cid)
                    deck = str(row.get("deck", "") or "").strip() or "Default"
                    if deck not in existing_decks:
                        missing_decks.append((deck, next_deck_pos))
                        existing_decks.add(deck)
                        next_deck_pos += 1
                    tags = row.get("tags")
                    tags_list = [str(t) for t in tags] if isinstance(tags, (list, tuple)) else []
                    sentence = str(row.get("sentence") or "").strip()
                    image_path = str(row.get("image_path") or "").strip()
                    status_raw = str(row.get("study_status") or "").strip().lower()
                    study_status = status_raw if status_raw in {"new", "learning", "known"} else "new"
                    review_count = max(0, int(row.get("review_count") or 0))
                    last_reviewed_at = str(row.get("last_reviewed_at") or "").strip()
                    audio_path = str(row.get("audio_path") or "").strip()
                    due_at = str(row.get("due_at") or "").strip()
                    interval_days = self._clamp_interval_days(row.get("interval_days", 0))
                    ease_factor = self._clamp_ease_factor(row.get("ease_factor", 2.5))
                    card_rows.append(
                        (
                            cid,
                            pos,
                            deck,
                            front,
                            back,
                            json.dumps(tags_list),
                            sentence,
                            image_path,
                            study_status,
                            review_count,
                            last_reviewed_at,
                            audio_path,
                            due_at,
                            interval_days,
                            ease_factor,
                        )
                    )
                    pos += 1
                if missing_decks:
                    conn.executemany(
                        "INSERT OR IGNORE INTO anki_decks (name, position) VALUES (?, ?)",
                        missing_decks,
                    )
                if card_rows:
                    conn.executemany(
                        """
                        INSERT INTO anki_cards (
                            id, position, deck_name, front, back, tags_json,
                            sentence, image_path, study_status, review_count, last_reviewed_at,
                            audio_path, due_at, interval_days, ease_factor
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        card_rows,
                    )
                # Collection saves rewrite all rows. Prune only after reinsertion so edits keep links.
                conn.execute("DELETE FROM reader_card_links WHERE card_id NOT IN (SELECT id FROM anki_cards)")
                self._seed_meta(conn, "anki_drafts")

    def delete_anki_deck(self, deck_name: str) -> int:
        """Delete a deck (triggering ``ON DELETE CASCADE`` on cards) and return removed card count."""
        cleaned = str(deck_name or "").strip()
        if not cleaned or cleaned == "Default":
            return 0
        with closing(self._connect()) as conn:
            with conn:
                removed = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM anki_cards WHERE deck_name = ?",
                        (cleaned,),
                    ).fetchone()[0]
                )
                conn.execute("DELETE FROM anki_decks WHERE name = ?", (cleaned,))
                conn.execute("DELETE FROM reader_card_links WHERE card_id NOT IN (SELECT id FROM anki_cards)")
                self._seed_meta(conn, "anki_decks")
                self._seed_meta(conn, "anki_drafts")
        return removed

    # ------------------------------------------------------------------
    # Provider & Proxy Profiles
    # ------------------------------------------------------------------

    @staticmethod
    def _load_provider_profiles(conn: sqlite3.Connection, group: str) -> list[Any]:
        rows = conn.execute(
            """
            SELECT payload_json
            FROM provider_profiles
            WHERE provider_group = ?
            ORDER BY position ASC
            """,
            (group,),
        ).fetchall()
        result: list[Any] = []
        for r in rows:
            parsed = _safe_json_loads(r["payload_json"], None)
            if parsed is not None:
                result.append(parsed)
        return result

    def load_provider_profiles(self, group: str) -> list[Any]:
        with closing(self._connect()) as conn:
            return self._load_provider_profiles(conn, group)

    def save_provider_profiles(self, group: str, profiles: list[Any]) -> None:
        with closing(self._connect()) as conn:
            with conn:
                conn.execute("DELETE FROM provider_profiles WHERE provider_group = ?", (group,))
                seen_ids: set[str] = set()
                rows_to_insert: list[tuple[str, int, str, str]] = []
                for pos, item in enumerate(profiles):
                    if isinstance(item, dict):
                        pid = str(item.get("id") or item.get("name") or f"item_{pos}").strip()
                    else:
                        pid = f"item_{pos}"
                    base_pid = pid
                    suffix = 2
                    while pid in seen_ids:
                        pid = f"{base_pid}_{suffix}"
                        suffix += 1
                    seen_ids.add(pid)
                    rows_to_insert.append((group, pos, pid, json.dumps(item, sort_keys=True)))
                if rows_to_insert:
                    conn.executemany(
                        """
                        INSERT INTO provider_profiles (provider_group, position, profile_id, payload_json)
                        VALUES (?, ?, ?, ?)
                        """,
                        rows_to_insert,
                    )
                self._seed_meta(conn, group)

    # ------------------------------------------------------------------
    # Translation History
    # ------------------------------------------------------------------

    def load_history_rows(self) -> list[dict[str, Any]]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT id, from_lang, to_lang, query, result, engine,
                       ocr_run_id, ocr_image_tags_json, ocr_image_paths_json
                FROM history_entries
                ORDER BY id ASC
                """
            ).fetchall()
        return [
            {
                "id": int(r["id"]),
                "from": str(r["from_lang"]),
                "to": str(r["to_lang"]),
                "query": str(r["query"]),
                "result": str(r["result"]),
                "engine": str(r["engine"]),
                "ocr_run_id": str(r["ocr_run_id"] or ""),
                "ocr_image_tags": [
                    str(x) for x in (_safe_json_loads(r["ocr_image_tags_json"], []) or [])
                ],
                "ocr_image_paths": [
                    str(x) for x in (_safe_json_loads(r["ocr_image_paths_json"], []) or [])
                ],
            }
            for r in rows
        ]

    def append_history_row(self, entry: dict[str, object]) -> dict[str, Any]:
        raw_tags = entry.get("ocr_image_tags", [])
        raw_paths = entry.get("ocr_image_paths", [])
        tags = [str(tag) for tag in raw_tags] if isinstance(raw_tags, (list, tuple, set)) else []
        paths = [str(path) for path in raw_paths] if isinstance(raw_paths, (list, tuple, set)) else []
        with closing(self._connect()) as conn:
            with conn:
                next_id = int(
                    conn.execute("SELECT COALESCE(MAX(id), -1) + 1 FROM history_entries").fetchone()[0]
                )
                row_data = {
                    "id": next_id,
                    "from": str(entry.get("from", "")),
                    "to": str(entry.get("to", "")),
                    "query": str(entry.get("query", "")),
                    "result": str(entry.get("result", "")),
                    "engine": str(entry.get("engine", "")),
                    "ocr_run_id": str(entry.get("ocr_run_id", "")),
                    "ocr_image_tags": tags,
                    "ocr_image_paths": paths,
                }
                conn.execute(
                    """
                    INSERT INTO history_entries (
                        id, from_lang, to_lang, query, result, engine,
                        ocr_run_id, ocr_image_tags_json, ocr_image_paths_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        next_id,
                        row_data["from"],
                        row_data["to"],
                        row_data["query"],
                        row_data["result"],
                        row_data["engine"],
                        row_data["ocr_run_id"],
                        json.dumps(tags),
                        json.dumps(paths),
                    ),
                )
                return row_data

    def delete_history_rows(self, ids: set[int]) -> None:
        if not ids:
            return
        with closing(self._connect()) as conn:
            with conn:
                rows = conn.execute(
                    """
                    SELECT id, from_lang, to_lang, query, result, engine,
                           ocr_run_id, ocr_image_tags_json, ocr_image_paths_json, created_at
                    FROM history_entries
                    ORDER BY id ASC
                    """
                ).fetchall()
                kept = [r for r in rows if int(r["id"]) not in ids]
                conn.execute("DELETE FROM history_entries")
                if kept:
                    conn.executemany(
                        """
                        INSERT INTO history_entries (
                            id, from_lang, to_lang, query, result, engine,
                            ocr_run_id, ocr_image_tags_json, ocr_image_paths_json, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        [
                            (
                                new_id,
                                r["from_lang"],
                                r["to_lang"],
                                r["query"],
                                r["result"],
                                r["engine"],
                                r["ocr_run_id"],
                                r["ocr_image_tags_json"],
                                r["ocr_image_paths_json"],
                                r["created_at"],
                            )
                            for new_id, r in enumerate(kept)
                        ],
                    )

    def clear_history_rows(self) -> None:
        with closing(self._connect()) as conn:
            with conn:
                conn.execute("DELETE FROM history_entries")

    def seed_legacy_history_rows(self, entries: list[dict[str, Any]]) -> int:
        """Bulk-insert legacy history JSON records in order inside a single transaction."""
        if not entries:
            return 0
        history_rows: list[tuple[Any, ...]] = []
        for idx, item in enumerate(entries):
            if not isinstance(item, dict):
                continue
            try:
                rec_id = int(item.get("id", idx))
            except (TypeError, ValueError):
                rec_id = idx
            tags = item.get("ocr_image_tags") or []
            paths = item.get("ocr_image_paths") or []
            history_rows.append(
                (
                    rec_id,
                    str(item.get("from", "") or ""),
                    str(item.get("to", "") or ""),
                    str(item.get("query", "") or ""),
                    str(item.get("result", "") or ""),
                    str(item.get("engine", "") or ""),
                    str(item.get("ocr_run_id", "") or ""),
                    json.dumps(list(tags) if isinstance(tags, list) else []),
                    json.dumps(list(paths) if isinstance(paths, list) else []),
                )
            )
        with closing(self._connect()) as conn:
            with conn:
                conn.execute("DELETE FROM history_entries")
                if history_rows:
                    conn.executemany(
                        """
                        INSERT OR REPLACE INTO history_entries (
                            id, from_lang, to_lang, query, result, engine,
                            ocr_run_id, ocr_image_tags_json, ocr_image_paths_json
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        history_rows,
                    )
                conn.execute(
                    "INSERT OR REPLACE INTO schema_meta (key, value) VALUES ('history_migrated', '1')"
                )
        return len(history_rows)


# ----------------------------------------------------------------------
# Legacy Detection, Recovery & Fail-Safe Upgrader
# ----------------------------------------------------------------------


def detect_legacy_upgrade_needed(
    settings_ini: Path,
    db_path: Path,
    legacy_history_path: Path | None = None,
) -> bool:
    """Return True when legacy INI/JSON structured data exists and ``db_path`` does not yet exist."""
    if db_path.is_file():
        return False
    if settings_ini.is_file():
        try:
            qs = QSettings(str(settings_ini), QSettings.Format.IniFormat)
            ini_keys = {str(k) for k in qs.allKeys()}
            if ini_keys & SQLITE_ROUTED_KEYS:
                return True
        except Exception as exc:
            logger.warning("Could not inspect legacy INI keys during upgrade probe: %s", exc)
    if legacy_history_path is not None and legacy_history_path.is_file():
        try:
            data = json.loads(legacy_history_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("tl_history"), list) and data["tl_history"]:
                return True
        except Exception as exc:
            logger.warning("Could not inspect legacy history.json during upgrade probe: %s", exc)
    return False


def _create_safety_backup(
    settings_ini: Path,
    legacy_history_path: Path | None,
) -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    backups_root = settings_ini.parent / "backups"
    backup_dir = backups_root / f"pre-sqlite-v{SCHEMA_VERSION}-{stamp}"
    suffix = 1
    while backup_dir.exists():
        suffix += 1
        backup_dir = backups_root / f"pre-sqlite-v{SCHEMA_VERSION}-{stamp}-{suffix}"
    backup_dir.mkdir(parents=True, exist_ok=True)
    if settings_ini.is_file():
        shutil.copy2(settings_ini, backup_dir / settings_ini.name)
    if legacy_history_path is not None and legacy_history_path.is_file():
        shutil.copy2(legacy_history_path, backup_dir / legacy_history_path.name)
    return backup_dir


def _cleanup_sqlite_artifacts(path: Path) -> None:
    for candidate in (
        path,
        Path(f"{path}-wal"),
        Path(f"{path}-shm"),
        Path(f"{path}-journal"),
    ):
        try:
            candidate.unlink(missing_ok=True)
        except OSError:
            pass


def upgrade_legacy_storage(
    settings_ini: Path,
    db_path: Path,
    *,
    legacy_history_path: Path | None = None,
    progress_callback: ProgressCallback | None = None,
) -> StorageUpgradeReport:
    """Safely upgrade legacy INI + history.json data into SQLite with backup & rollback."""

    def _emit(step: int, total: int, msg: str) -> None:
        if progress_callback is not None:
            progress_callback(step, total, msg)

    total_steps = 5
    backup_dir: Path | None = None
    staging_path = db_path.with_suffix(".db.migrating")

    try:
        _emit(1, total_steps, "Backing up settings.ini and history.json…")
        backup_dir = _create_safety_backup(settings_ini, legacy_history_path)

        _emit(2, total_steps, f"Creating relational SQLite schema v{SCHEMA_VERSION}…")
        _cleanup_sqlite_artifacts(staging_path)
        staging_db = AppDatabase(staging_path)
        staging_db.initialize_schema(wal=False)

        _emit(3, total_steps, "Migrating presets, hotkeys, toolbars, Anki, and history…")
        expected_counts: dict[str, int] = {}
        if settings_ini.is_file():
            qs = QSettings(str(settings_ini), QSettings.Format.IniFormat)
            ini_keys = {str(k) for k in qs.allKeys()}
            ordered_keys = (
                "capture_presets",
                "custom_actions",
                "anki_decks",
                "anki_drafts",
                "hotkey_bindings",
                "capture_window_toolbar_items",
                "snip_menu_items",
                *PROFILE_SETTING_KEYS,
            )
            for key in ordered_keys:
                if key in ini_keys:
                    parsed = _parse_qsettings_list(qs, key)
                    staging_db.set_setting(key, parsed)
                    if key in CORE_RELATIONAL_KEYS:
                        expected_counts[key] = len(parsed)

        if legacy_history_path is not None and legacy_history_path.is_file():
            raw_hist = json.loads(legacy_history_path.read_text(encoding="utf-8"))
            if isinstance(raw_hist, dict) and isinstance(raw_hist.get("tl_history"), list):
                valid_entries = [e for e in raw_hist["tl_history"] if isinstance(e, dict)]
                inserted = staging_db.seed_legacy_history_rows(valid_entries)
                expected_counts["history_entries"] = inserted

        _emit(4, total_steps, "Verifying SQLite integrity and foreign keys…")
        ok, details = staging_db.verify_integrity()
        if not ok:
            raise RuntimeError(f"Post-migration verification failed: {details}")
        actual_counts = staging_db.summary_counts()
        if expected_counts.get("history_entries", 0) != actual_counts.get("history_entries", 0):
            raise RuntimeError("History record count mismatch during verification")
        if expected_counts.get("capture_presets", 0) and actual_counts["capture_presets"] == 0:
            raise RuntimeError("Capture presets failed verification check")

        _emit(5, total_steps, "Activating SQLite storage…")
        db_path.parent.mkdir(parents=True, exist_ok=True)
        os.replace(staging_path, db_path)
        logger.info(
            "Upgraded legacy storage to SQLite v%s at %s (backup=%s, counts=%s)",
            SCHEMA_VERSION,
            db_path,
            backup_dir,
            actual_counts,
        )
        return StorageUpgradeReport(
            ok=True,
            upgraded=True,
            fallback_active=False,
            schema_version=SCHEMA_VERSION,
            db_path=str(db_path),
            backup_dir=str(backup_dir),
            counts=actual_counts,
        )
    except Exception as exc:
        logger.exception("SQLite storage upgrade failed; activating legacy failsafe: %s", exc)
        _cleanup_sqlite_artifacts(staging_path)
        return StorageUpgradeReport(
            ok=False,
            upgraded=False,
            fallback_active=True,
            schema_version=SCHEMA_VERSION,
            db_path=str(db_path),
            backup_dir=str(backup_dir) if backup_dir is not None else "",
            error=str(exc),
        )


def open_or_initialize_database(
    settings_ini: Path,
    db_path: Path,
    *,
    legacy_history_path: Path | None = None,
    progress_callback: ProgressCallback | None = None,
) -> tuple[AppDatabase | None, StorageUpgradeReport]:
    """Open an existing healthy DB, upgrade legacy INI/JSON safely, or fall back cleanly."""
    if db_path.is_file():
        db = AppDatabase(db_path)
        try:
            with closing(db._connect()) as conn:
                chk = str(conn.execute("PRAGMA quick_check").fetchone()[0])
                if chk.lower() != "ok":
                    raise sqlite3.DatabaseError(f"PRAGMA quick_check returned {chk!r}")
            db.initialize_schema(wal=True)
            return db, StorageUpgradeReport(
                ok=True,
                upgraded=False,
                fallback_active=False,
                schema_version=SCHEMA_VERSION,
                db_path=str(db_path),
                counts=db.summary_counts(),
            )
        except Exception as exc:
            logger.exception("Existing SQLite database unreadable; quarantining and falling back: %s", exc)
            stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
            quarantined = db_path.with_name(f"{db_path.name}.corrupt-{stamp}")
            try:
                os.replace(db_path, quarantined)
                for sidecar in (Path(f"{db_path}-wal"), Path(f"{db_path}-shm"), Path(f"{db_path}-journal")):
                    sidecar.unlink(missing_ok=True)
            except OSError:
                quarantined = db_path
            return None, StorageUpgradeReport(
                ok=False,
                upgraded=False,
                fallback_active=True,
                schema_version=SCHEMA_VERSION,
                db_path=str(db_path),
                error=str(exc),
                recovered_corrupt_path=str(quarantined),
            )

    if detect_legacy_upgrade_needed(settings_ini, db_path, legacy_history_path):
        report = upgrade_legacy_storage(
            settings_ini,
            db_path,
            legacy_history_path=legacy_history_path,
            progress_callback=progress_callback,
        )
        if report.ok:
            db = AppDatabase(db_path)
            db.initialize_schema(wal=True)
            return db, report
        return None, report

    # Fresh install: create clean empty SQLite v1 silently
    try:
        db = AppDatabase(db_path)
        db.initialize_schema(wal=True)
        return db, StorageUpgradeReport(
            ok=True,
            upgraded=False,
            fallback_active=False,
            schema_version=SCHEMA_VERSION,
            db_path=str(db_path),
            counts=db.summary_counts(),
        )
    except Exception as exc:
        logger.exception("Failed to initialize fresh SQLite database; using legacy fallback: %s", exc)
        return None, StorageUpgradeReport(
            ok=False,
            upgraded=False,
            fallback_active=True,
            schema_version=SCHEMA_VERSION,
            db_path=str(db_path),
            error=str(exc),
        )
