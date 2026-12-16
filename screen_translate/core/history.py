"""Translation history persistence (SQLite primary storage with JSON failsafe)."""

from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from platformdirs import user_data_dir

from screen_translate.config.database import AppDatabase
from screen_translate.config.settings import active_database_context

logger = logging.getLogger(__name__)

_DEFAULT_HISTORY_PATH: Path = Path(user_data_dir("screen-translate", "Dadangdut33")) / "history.json"
_HISTORY_PATH: Path = _DEFAULT_HISTORY_PATH


@dataclass
class HistoryEntry:
    """A single translation history record."""

    id: int
    from_lang: str
    to_lang: str
    query: str
    result: str
    engine: str
    ocr_run_id: str = ""
    ocr_image_tags: list[str] | None = None
    ocr_image_paths: list[str] | None = None


def _ensure_dir() -> None:
    _HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)


def _resolve_sqlite_history_db() -> AppDatabase | None:
    """Return an initialized ``AppDatabase`` when SQLite history is active, else ``None``."""
    # Respect tests monkeypatching _HISTORY_PATH to an isolated temp path.
    if _HISTORY_PATH != _DEFAULT_HISTORY_PATH:
        db_path = _HISTORY_PATH.with_suffix(".db")
        try:
            db = AppDatabase(db_path)
            if not db_path.is_file():
                db.initialize_schema(wal=True)
                if _HISTORY_PATH.is_file():
                    raw = json.loads(_HISTORY_PATH.read_text("utf-8"))
                    if isinstance(raw, dict) and isinstance(raw.get("tl_history"), list):
                        db.seed_legacy_history_rows(
                            [e for e in raw["tl_history"] if isinstance(e, dict)]
                        )
            return db
        except Exception as exc:
            logger.warning("Isolated SQLite history unavailable; falling back to JSON: %s", exc)
            return None

    active_db_path, mode = active_database_context()
    if mode != "sqlite" or active_db_path is None:
        return None
    try:
        db = AppDatabase(active_db_path)
        if not active_db_path.is_file():
            db.initialize_schema(wal=True)
        return db
    except Exception as exc:
        logger.warning("Active SQLite database unavailable for history; using JSON: %s", exc)
        return None


def _dict_to_entry(item: dict[str, object]) -> HistoryEntry:
    raw_id = item.get("id", 0)
    rec_id = int(raw_id) if isinstance(raw_id, (int, float, str)) else 0
    raw_tags = item.get("ocr_image_tags")
    raw_paths = item.get("ocr_image_paths")
    return HistoryEntry(
        id=rec_id,
        from_lang=str(item.get("from", "")),
        to_lang=str(item.get("to", "")),
        query=str(item.get("query", "")),
        result=str(item.get("result", "")),
        engine=str(item.get("engine", "")),
        ocr_run_id=str(item.get("ocr_run_id", "")),
        ocr_image_tags=[str(x) for x in raw_tags] if isinstance(raw_tags, list) else [],
        ocr_image_paths=[str(x) for x in raw_paths] if isinstance(raw_paths, list) else [],
    )


def load_history() -> list[HistoryEntry]:
    """Load history from SQLite (or legacy ``history.json`` in fallback mode).

    Returns:
        List of HistoryEntry objects (oldest first).
    """
    db = _resolve_sqlite_history_db()
    if db is not None:
        try:
            return [_dict_to_entry(row) for row in db.load_history_rows()]
        except sqlite3.Error as exc:
            logger.warning("SQLite load_history failed; falling back to JSON: %s", exc)

    _ensure_dir()
    try:
        data = json.loads(_HISTORY_PATH.read_text("utf-8"))
        return [_dict_to_entry(item) for item in data.get("tl_history", []) if isinstance(item, dict)]
    except FileNotFoundError:
        return []
    except Exception as exc:
        logger.exception("Error reading history: %s", exc)
        return []


def append_history(entry: dict[str, object]) -> HistoryEntry:
    """Append a new translation record to history.

    Args:
        entry: Dict with keys ``from``, ``to``, ``query``, ``result``, ``engine``.
    """
    db = _resolve_sqlite_history_db()
    if db is not None:
        try:
            row_data = db.append_history_row(entry)
            return _dict_to_entry(row_data)
        except sqlite3.Error as exc:
            logger.warning("SQLite append_history failed; falling back to JSON: %s", exc)

    _ensure_dir()
    existing = load_history()
    new_id = len(existing)
    raw_tags = entry.get("ocr_image_tags", [])
    raw_paths = entry.get("ocr_image_paths", [])
    record = HistoryEntry(
        id=new_id,
        from_lang=str(entry.get("from", "")),
        to_lang=str(entry.get("to", "")),
        query=str(entry.get("query", "")),
        result=str(entry.get("result", "")),
        engine=str(entry.get("engine", "")),
        ocr_run_id=str(entry.get("ocr_run_id", "")),
        ocr_image_tags=(
            [str(tag) for tag in raw_tags]
            if isinstance(raw_tags, list | tuple | set)
            else []
        ),
        ocr_image_paths=(
            [str(path) for path in raw_paths]
            if isinstance(raw_paths, list | tuple | set)
            else []
        ),
    )
    existing.append(record)
    _save(existing)
    return record


def delete_history_by_ids(ids: set[int]) -> None:
    """Remove entries matching the given IDs and re-index.

    Args:
        ids: Set of record IDs to remove.
    """
    db = _resolve_sqlite_history_db()
    if db is not None:
        try:
            db.delete_history_rows(ids)
            return
        except sqlite3.Error as exc:
            logger.warning("SQLite delete_history_by_ids failed; falling back to JSON: %s", exc)

    entries = [e for e in load_history() if e.id not in ids]
    for idx, entry in enumerate(entries):
        entry.id = idx
    _save(entries)


def clear_history() -> None:
    """Remove all history records."""
    db = _resolve_sqlite_history_db()
    if db is not None:
        try:
            db.clear_history_rows()
            return
        except sqlite3.Error as exc:
            logger.warning("SQLite clear_history failed; falling back to JSON: %s", exc)

    _save([])


def _save(entries: list[HistoryEntry]) -> None:
    """Write entries to disk.

    Args:
        entries: List of HistoryEntry to persist.
    """
    payload = {
        "tl_history": [
            {
                "id": e.id,
                "from": e.from_lang,
                "to": e.to_lang,
                "query": e.query,
                "result": e.result,
                "engine": e.engine,
                "ocr_run_id": e.ocr_run_id,
                "ocr_image_tags": list(e.ocr_image_tags or []),
                "ocr_image_paths": list(e.ocr_image_paths or []),
            }
            for e in entries
        ]
    }
    _HISTORY_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), "utf-8")
