"""Flashcard interchange, deck previews, and a local AnkiConnect client."""

from __future__ import annotations

import base64
import csv
import hashlib
import html
import json
import re
import shutil
import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from io import StringIO
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from typing import IO, Any
from uuid import uuid4
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

import requests

from screen_translate.config.settings import SettingsManager, resolve_settings_directory

ANKI_ADDON_URL = "https://ankiweb.net/shared/info/2055492159"
DEFAULT_DECK = "Default"
STUDY_STATUSES = ("new", "learning", "known")
_ENDPOINT = "http://127.0.0.1:8765/"
_SEPARATORS = {"tab": "\t", "comma": ",", "semicolon": ";", "space": " ", "pipe": "|", "colon": ":"}
_BLOCK_TAGS = frozenset({"div", "hr", "p", "li"})
_PACKAGE_COLLECTIONS = ("collection.anki21b", "collection.anki21", "collection.anki2")
_PACKAGE_DB_LIMIT = 256 * 1024 * 1024
_PREVIEW_TEXT_LIMIT = 12 * 1024 * 1024
_CLOZE = re.compile(r"\{\{c\d+::(.*?)(?:::(.*?))?\}\}", re.DOTALL)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|(?<=[。\uff01\uff1f])\s*|\r?\n+")
_WHITESPACE_RE = re.compile(r"\s+")
_MAX_ANKI_IMAGE_WIDTH = 1280
_MAX_ANKI_IMAGE_BYTES = 8 * 1024 * 1024
_MAX_ANKI_AUDIO_BYTES = 5 * 1024 * 1024
_AUDIO_EXTENSIONS = frozenset({".mp3", ".ogg", ".wav", ".m4a"})
_DEFAULT_EASE_FACTOR = 2.5
_MIN_EASE_FACTOR = 1.3
_MAX_EASE_FACTOR = 3.5
_ANKI_MODEL_ID = 1710420001


def normalize_study_status(value: object) -> str:
    """Normalize a study status value to ``'new'``, ``'learning'``, or ``'known'``."""
    raw = str(value or "").strip().lower()
    return raw if raw in STUDY_STATUSES else "new"


class AnkiError(RuntimeError):
    """Anki is unavailable or rejected an operation."""


def _clamp_interval_days(value: object) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int | float | str):
        try:
            return max(0, int(value))
        except ValueError:
            return 0
    return 0


def _clamp_ease_factor(value: object) -> float:
    if isinstance(value, bool):
        return _DEFAULT_EASE_FACTOR
    if isinstance(value, int | float | str):
        try:
            parsed = float(value)
        except ValueError:
            return _DEFAULT_EASE_FACTOR
        if parsed != parsed:  # NaN guard
            return _DEFAULT_EASE_FACTOR
        return max(_MIN_EASE_FACTOR, min(_MAX_EASE_FACTOR, parsed))
    return _DEFAULT_EASE_FACTOR


@dataclass(frozen=True)
class Flashcard:
    id: str
    front: str
    back: str
    tags: tuple[str, ...] = ()
    deck: str = DEFAULT_DECK
    sentence: str = ""
    image_path: str = ""
    study_status: str = "new"
    review_count: int = 0
    last_reviewed_at: str = ""
    audio_path: str = ""
    due_at: str = ""
    interval_days: int = 0
    ease_factor: float = _DEFAULT_EASE_FACTOR

    @classmethod
    def create(
        cls,
        front: str,
        back: str,
        tags: str = "",
        deck: str = DEFAULT_DECK,
        *,
        sentence: str = "",
        image_path: str = "",
        study_status: str = "new",
        review_count: int = 0,
        last_reviewed_at: str = "",
        audio_path: str = "",
        due_at: str = "",
        interval_days: int = 0,
        ease_factor: float = _DEFAULT_EASE_FACTOR,
    ) -> Flashcard:
        normalized_deck = deck.strip() or DEFAULT_DECK
        return cls(
            uuid4().hex,
            front.strip(),
            back.strip(),
            tuple(dict.fromkeys(tags.split())),
            normalized_deck,
            sentence.strip(),
            image_path.strip(),
            normalize_study_status(study_status),
            max(0, int(review_count)),
            str(last_reviewed_at or "").strip(),
            str(audio_path or "").strip(),
            str(due_at or "").strip(),
            _clamp_interval_days(interval_days),
            _clamp_ease_factor(ease_factor),
        )

    @classmethod
    def draft(
        cls,
        front: str,
        back: str,
        tags: str = "",
        deck: str = DEFAULT_DECK,
        *,
        sentence: str = "",
        image_path: str = "",
        study_status: str = "new",
        review_count: int = 0,
        last_reviewed_at: str = "",
        audio_path: str = "",
        due_at: str = "",
        interval_days: int = 0,
        ease_factor: float = _DEFAULT_EASE_FACTOR,
    ) -> Flashcard:
        return cls.create(
            front,
            back,
            tags,
            deck,
            sentence=sentence,
            image_path=image_path,
            study_status=study_status,
            review_count=review_count,
            last_reviewed_at=last_reviewed_at,
            audio_path=audio_path,
            due_at=due_at,
            interval_days=interval_days,
            ease_factor=ease_factor,
        )


@dataclass(frozen=True)
class CardPreview:
    cards: list[Flashcard]
    omitted: int = 0
    decks: tuple[str, ...] = ()


def _normalize_deck_name(name: object) -> str:
    if isinstance(name, str) and (cleaned := name.strip()):
        return cleaned
    return DEFAULT_DECK


def load_local_decks(settings: SettingsManager) -> list[str]:
    decks: list[str] = [DEFAULT_DECK]
    raw = settings.get("anki_decks", [DEFAULT_DECK])
    candidates = list(raw) if isinstance(raw, list) else []
    for card in load_drafts(settings):
        candidates.append(card.deck)
    for item in candidates:
        name = _normalize_deck_name(item)
        if name not in decks:
            decks.append(name)
    return decks


def save_local_decks(settings: SettingsManager, decks: list[str]) -> None:
    cleaned: list[str] = [DEFAULT_DECK]
    for item in decks:
        name = _normalize_deck_name(item)
        if name not in cleaned:
            cleaned.append(name)
    settings.set("anki_decks", cleaned)


def create_local_deck(settings: SettingsManager, name: str) -> str:
    cleaned = name.strip()
    if not cleaned:
        raise AnkiError("Enter a deck name.")
    decks = load_local_decks(settings)
    if cleaned not in decks:
        decks.append(cleaned)
        save_local_decks(settings, decks)
    return cleaned


def delete_local_deck(settings: SettingsManager, name: str) -> int:
    cleaned = name.strip()
    if not cleaned or cleaned == DEFAULT_DECK:
        raise AnkiError("The Default deck cannot be deleted.")
    db = getattr(settings, "db", None)
    if getattr(settings, "storage_mode", "") == "sqlite" and db is not None:
        return db.delete_anki_deck(cleaned)
    cards = load_drafts(settings)
    remaining = [card for card in cards if card.deck != cleaned]
    removed = len(cards) - len(remaining)
    if removed:
        save_drafts(settings, remaining)
    save_local_decks(settings, [deck for deck in load_local_decks(settings) if deck != cleaned])
    return removed


def load_drafts(settings: SettingsManager) -> list[Flashcard]:
    drafts = []
    for row in settings.get("anki_drafts", []):
        if not isinstance(row, dict):
            continue
        ident, front, back = (row.get(key) for key in ("id", "front", "back"))
        if not isinstance(ident, str) or not isinstance(front, str) or not isinstance(back, str):
            continue
        tags = row.get("tags")
        deck = _normalize_deck_name(row.get("deck"))
        sentence = str(row.get("sentence") or "").strip()
        image_path = str(row.get("image_path") or "").strip()
        study_status = normalize_study_status(row.get("study_status", "new"))
        raw_reviews = row.get("review_count", 0)
        review_count = max(0, int(raw_reviews)) if isinstance(raw_reviews, int | str) and str(raw_reviews).lstrip("-").isdigit() else 0
        last_reviewed_at = str(row.get("last_reviewed_at") or "").strip()
        audio_path = str(row.get("audio_path") or "").strip()
        due_at = str(row.get("due_at") or "").strip()
        interval_days = _clamp_interval_days(row.get("interval_days", 0))
        ease_factor = _clamp_ease_factor(row.get("ease_factor", _DEFAULT_EASE_FACTOR))
        drafts.append(
            Flashcard(
                ident,
                front,
                back,
                tuple(t for t in tags if isinstance(t, str)) if isinstance(tags, list) else (),
                deck,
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
    return drafts


def save_drafts(settings: SettingsManager, drafts: list[Flashcard]) -> None:
    settings.set("anki_drafts", [asdict(card) for card in drafts])
    # INI collections and Reader books live in different files.
    if getattr(settings, "storage_mode", None) == "legacy_fallback":
        db_path = resolve_settings_directory() / "reader.db"
        if db_path.is_file():
            with closing(sqlite3.connect(db_path)) as conn, conn:
                if conn.execute("SELECT 1 FROM sqlite_master WHERE name='reader_card_links'").fetchone():
                    keep = {card.id for card in drafts}
                    stale = [(cid,) for cid, in conn.execute("SELECT DISTINCT card_id FROM reader_card_links")
                             if cid not in keep]
                    conn.executemany("DELETE FROM reader_card_links WHERE card_id=?", stale)


def add_drafts(settings: SettingsManager, drafts: list[Flashcard]) -> int:
    saved = load_drafts(settings)
    existing = {(card.deck, card.front, card.back) for card in saved}
    decks = load_local_decks(settings)
    decks_changed = False
    count = 0
    for card in drafts:
        deck = _normalize_deck_name(card.deck)
        pair = (deck, card.front, card.back)
        if card.front and card.back and pair not in existing:
            saved.append(
                Flashcard(
                    card.id,
                    card.front,
                    card.back,
                    card.tags,
                    deck,
                    card.sentence,
                    card.image_path,
                    normalize_study_status(card.study_status),
                    max(0, int(card.review_count)),
                    card.last_reviewed_at,
                    str(card.audio_path or "").strip(),
                    str(card.due_at or "").strip(),
                    _clamp_interval_days(card.interval_days),
                    _clamp_ease_factor(card.ease_factor),
                )
            )
            existing.add(pair)
            if deck not in decks:
                decks.append(deck)
                decks_changed = True
            count += 1
    if count:
        save_drafts(settings, saved)
        if decks_changed:
            save_local_decks(settings, decks)
    return count


def update_collection_card(settings: SettingsManager, updated: Flashcard) -> bool:
    """Update an existing saved card in the local collection by ID, returning True if found."""
    cards = load_drafts(settings)
    for i, existing in enumerate(cards):
        if existing.id == updated.id:
            cards[i] = updated
            save_drafts(settings, cards)
            return True
    return False


def extract_sentence_context(full_text: str, word: str, *, max_len: int = 260) -> str:
    """Extract the most relevant sentence around *word* from captured/translated text."""
    cleaned_full = _WHITESPACE_RE.sub(" ", str(full_text or "")).strip()
    if not cleaned_full:
        return ""

    target = str(word or "").strip().casefold()
    raw_lines = [line.strip() for line in str(full_text or "").splitlines() if line.strip()]
    candidates: list[str] = []
    for line in raw_lines:
        parts = _SENTENCE_SPLIT_RE.split(line)
        for part in parts:
            s = _WHITESPACE_RE.sub(" ", part).strip()
            if s:
                candidates.append(s)

    if target:
        for cand in candidates:
            if target in cand.casefold():
                return cand if len(cand) <= max_len else f"{cand[: max_len - 3].rstrip()}..."
        for line in raw_lines:
            norm_line = _WHITESPACE_RE.sub(" ", line).strip()
            if target in norm_line.casefold():
                return norm_line if len(norm_line) <= max_len else f"{norm_line[: max_len - 3].rstrip()}..."

    if candidates:
        first = candidates[0]
        if len(cleaned_full) <= max_len:
            return cleaned_full
        return first if len(first) <= max_len else f"{first[: max_len - 3].rstrip()}..."
    return cleaned_full if len(cleaned_full) <= max_len else f"{cleaned_full[: max_len - 3].rstrip()}..."


def anki_media_dir() -> Path:
    """Return the persistent directory storing cropped Anki screenshot attachments."""
    return resolve_settings_directory() / "anki_media"


def save_anki_card_image(source: Any, card_id: str) -> str:
    """Persist a PIL Image or existing file path under ``anki_media/`` and return its path."""
    if source is None or not card_id:
        return ""
    media_dir = anki_media_dir()
    media_dir.mkdir(parents=True, exist_ok=True)
    safe_id = "".join(ch for ch in str(card_id) if ch.isalnum() or ch in {"-", "_"}) or uuid4().hex
    dest = media_dir / f"{safe_id}.png"

    try:
        from PIL import Image

        if isinstance(source, (str, Path)):
            src_path = Path(str(source)).expanduser()
            if not src_path.is_file():
                return ""
            try:
                if src_path.resolve().parent == media_dir.resolve():
                    return str(src_path)
            except OSError:
                pass
            with Image.open(src_path) as opened:
                img = opened.convert("RGB")
        elif isinstance(source, Image.Image):
            img = source.convert("RGB")
        else:
            return ""

        if img.width > _MAX_ANKI_IMAGE_WIDTH:
            new_h = max(1, round(img.height * (_MAX_ANKI_IMAGE_WIDTH / img.width)))
            img = img.resize((_MAX_ANKI_IMAGE_WIDTH, new_h), Image.Resampling.LANCZOS)
        img.save(dest, format="PNG", optimize=True)
        return str(dest)
    except Exception:
        return ""


def save_anki_card_audio(source: str | Path | None, card_id: str) -> str:
    """Copy a local audio clip into ``anki_media/`` and return its path."""
    if not source or not card_id:
        return ""
    try:
        src_path = Path(str(source)).expanduser()
    except (TypeError, ValueError, OSError):
        return ""
    ext = src_path.suffix.lower()
    if ext not in _AUDIO_EXTENSIONS or not src_path.is_file():
        return ""
    try:
        if src_path.stat().st_size <= 0 or src_path.stat().st_size > _MAX_ANKI_AUDIO_BYTES:
            return ""
    except OSError:
        return ""

    media_dir = anki_media_dir()
    media_dir.mkdir(parents=True, exist_ok=True)
    try:
        if src_path.resolve().parent == media_dir.resolve():
            return str(src_path)
    except OSError:
        pass
    safe_id = "".join(ch for ch in str(card_id) if ch.isalnum() or ch in {"-", "_"}) or uuid4().hex
    dest = media_dir / f"{safe_id}{ext}"
    try:
        shutil.copy2(src_path, dest)
        return str(dest)
    except OSError:
        return ""


def _parse_iso_utc(raw: str) -> datetime | None:
    cleaned = str(raw or "").strip()
    if not cleaned:
        return None
    try:
        parsed = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def is_card_due(card: Flashcard, *, now: datetime | None = None) -> bool:
    """Return True if *card* should appear in the active 'To Study' queue."""
    status = normalize_study_status(card.study_status)
    if status in {"new", "learning"}:
        return True
    if not card.due_at:
        return False
    parsed = _parse_iso_utc(card.due_at)
    if parsed is None:
        return False
    now_utc = _parse_iso_utc(now.isoformat()) if now is not None else datetime.now(UTC)
    assert now_utc is not None
    return parsed <= now_utc


def schedule_sm2_review(
    card: Flashcard,
    rating: str,
    *,
    now: datetime | None = None,
) -> Flashcard:
    """Apply a lightweight Anki-compatible SM-2 review interval update."""
    norm_rating = str(rating or "").strip().lower()
    now_utc = now if now is not None else datetime.now(UTC)
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=UTC)
    else:
        now_utc = now_utc.astimezone(UTC)

    cur_ivl = _clamp_interval_days(card.interval_days)
    cur_ease = _clamp_ease_factor(card.ease_factor)

    if norm_rating == "again":
        next_ivl = 0
        next_ease = max(_MIN_EASE_FACTOR, round(cur_ease - 0.20, 2))
        next_status = "learning"
        due_dt = now_utc + timedelta(minutes=10)
    elif norm_rating == "easy":
        next_ivl = 4 if cur_ivl <= 0 else max(cur_ivl + 2, round(cur_ivl * cur_ease * 1.3))
        next_ease = min(_MAX_EASE_FACTOR, round(cur_ease + 0.15, 2))
        next_status = "known"
        due_dt = now_utc + timedelta(days=next_ivl)
    else:
        if cur_ivl <= 0:
            next_ivl = 1
            next_status = "known" if normalize_study_status(card.study_status) in {"learning", "known"} else "learning"
        elif cur_ivl == 1:
            next_ivl = 6
            next_status = "known"
        else:
            next_ivl = max(cur_ivl + 1, round(cur_ivl * cur_ease))
            next_status = "known"
        next_ease = cur_ease
        due_dt = now_utc + timedelta(days=next_ivl)

    return replace(
        card,
        study_status=next_status,
        review_count=max(0, int(card.review_count)) + 1,
        last_reviewed_at=now_utc.isoformat(timespec="seconds"),
        due_at=due_dt.isoformat(timespec="seconds"),
        interval_days=next_ivl,
        ease_factor=next_ease,
    )


def next_interval_label(card: Flashcard, rating: str) -> str:
    """Return a concise human-readable next interval label (e.g. ``10m``, ``1d``, ``6d``)."""
    if str(rating or "").strip().lower() == "again":
        return "10m"
    updated = schedule_sm2_review(card, rating)
    return f"{updated.interval_days}d"


load_collection_cards = load_drafts
save_collection_cards = save_drafts
add_collection_cards = add_drafts


class _AnkiTextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.omit = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style", "rp"}:
            self.omit += 1
        elif tag == "rt" and not self.omit:
            self.parts.append("(")
        elif tag == "br" and not self.omit:
            self.parts.append("\n")
        elif tag in _BLOCK_TAGS:
            self._block_break()

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "rp"} and self.omit:
            self.omit -= 1
        elif tag == "rt" and not self.omit:
            self.parts.append(")")
        elif tag in _BLOCK_TAGS:
            self._block_break()

    def handle_data(self, data: str) -> None:
        if not self.omit:
            self.parts.append(re.sub(r"\[sound:[^\]\n]+\]", "", data))

    def _block_break(self) -> None:
        if not self.omit and self.parts and not self.parts[-1].endswith("\n"):
            self.parts.append("\n")


def _plain_text(value: str) -> str:
    parser = _AnkiTextParser()
    parser.feed(value)
    parser.close()
    return "".join(parser.parts).strip()


def _copy_preview_database(read: Callable[[int], bytes], target: IO[bytes]) -> None:
    size = 0
    while chunk := read(1024 * 1024):
        size += len(chunk)
        if size > _PACKAGE_DB_LIMIT:
            raise AnkiError("This deck's collection is too large to preview. Open it in Anki Desktop.")
        target.write(chunk)


def _compare_caseless(first: str, second: str) -> int:
    a, b = first.casefold(), second.casefold()
    return (a > b) - (a < b)


def _package_field_names(db: sqlite3.Connection) -> dict[int, list[str]]:
    if db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='fields'").fetchone():
        # Anki's fields table declares this collation even when ordering by numeric columns.
        db.create_collation("unicase", _compare_caseless)
        fields: dict[int, list[str]] = {}
        for notetype, name in db.execute("SELECT ntid, name FROM fields ORDER BY ntid, ord"):
            fields.setdefault(notetype, []).append(name)
        return fields

    row = db.execute("SELECT models FROM col LIMIT 1").fetchone()
    models = json.loads(row[0]) if row else {}
    return {
        int(ident): [field["name"] for field in model["flds"]]
        for ident, model in models.items()
    }


def _package_deck_names(db: sqlite3.Connection) -> dict[int, str]:
    db.create_collation("unicase", _compare_caseless)
    if db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='decks'").fetchone():
        return {
            int(ident): str(name).replace("\x1f", "::")
            for ident, name in db.execute("SELECT id, name FROM decks")
            if isinstance(name, str) and name.strip()
        }
    if db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='col'").fetchone():
        columns = {row[1] for row in db.execute("PRAGMA table_info(col)")}
        if "decks" in columns:
            row = db.execute("SELECT decks FROM col LIMIT 1").fetchone()
            decks = json.loads(row[0]) if row and row[0] else {}
            if isinstance(decks, dict):
                return {
                    int(ident): str(deck["name"])
                    for ident, deck in decks.items()
                    if isinstance(deck, dict) and isinstance(deck.get("name"), str)
                }
    return {}


def _note_decks(db: sqlite3.Connection, deck_names: dict[int, str]) -> dict[int, str]:
    if not deck_names or not db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='cards'").fetchone():
        return {}
    return {
        int(nid): deck_names.get(int(did), "")
        for nid, did in db.execute("SELECT nid, MIN(did) FROM cards GROUP BY nid")
        if did is not None
    }


def _note_preview(ident: int, fields: str, tags: str, names: list[str], deck: str = "") -> Flashcard | None:
    values = list(map(_plain_text, fields.split("\x1f")))
    prompt_index = next((i for i, name in enumerate(names[:len(values)]) if name.casefold() == "front" and values[i]), None)
    if prompt_index is None:
        prompt_index = next((i for i, value in enumerate(values) if value), 0)
    front = values[prompt_index]
    if not front:
        return None
    sentence = ""
    sentence_index: int | None = None
    if names:
        other_nonempty = [i for i, value in enumerate(values) if i != prompt_index and value]
        if len(other_nonempty) > 1:
            for i, name in enumerate(names[:len(values)]):
                if i != prompt_index and name.casefold() in {"sentence", "example"} and values[i]:
                    sentence_index = i
                    sentence = values[i]
                    break
    answer = [value for i, value in enumerate(values) if i not in {prompt_index, sentence_index} and value]
    if _CLOZE.search(front):
        answer.insert(0, _CLOZE.sub(lambda match: match[1], front))
        front = _CLOZE.sub(lambda match: f"[{match[2] or '…'}]", front)
    return Flashcard(str(ident), front, "\n\n".join(answer), tuple(tags.split()), deck, sentence=sentence)


def read_package_preview(path: Path) -> CardPreview:
    """Read text fields from an Anki package (.apkg or .colpkg) without modifying a collection."""
    try:
        with ZipFile(path) as archive, TemporaryDirectory() as temporary:
            name = next((name for name in _PACKAGE_COLLECTIONS if name in archive.NameToInfo), "")
            if not name:
                raise AnkiError("This package does not contain an Anki collection.")
            database = Path(temporary) / "preview.sqlite"
            with archive.open(name) as source, database.open("wb") as target:
                if name == "collection.anki21b":
                    try:
                        from compression import zstd
                    except ImportError as exc:
                        raise AnkiError("A newer Screen Translate build is required to preview this deck format.") from exc
                    try:
                        with zstd.ZstdFile(source, options={zstd.DecompressionParameter.window_log_max: 28}) as decompressed:
                            _copy_preview_database(decompressed.read, target)
                    except zstd.ZstdError as exc:
                        raise AnkiError("The compressed Anki collection is unreadable.") from exc
                else:
                    _copy_preview_database(source.read, target)
            with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro&immutable=1", uri=True)) as db:
                db.execute("PRAGMA trusted_schema=OFF")
                db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, _PREVIEW_TEXT_LIMIT)
                names = _package_field_names(db)
                deck_names = _package_deck_names(db)
                note_decks = _note_decks(db, deck_names)
                total, = db.execute("SELECT COUNT(*) FROM notes").fetchone()
                cards: list[Flashcard] = []
                seen_decks: list[str] = []
                size = 0
                for ident, notetype, fields, tags in db.execute("SELECT id, mid, flds, tags FROM notes ORDER BY id LIMIT 25000"):
                    size += len(fields) + len(tags)
                    if size > _PREVIEW_TEXT_LIMIT:
                        break
                    deck = note_decks.get(int(ident), "")
                    if card := _note_preview(ident, fields, tags, names.get(notetype, []), deck=deck):
                        cards.append(card)
                        if deck and deck not in seen_decks:
                            seen_decks.append(deck)
                if not seen_decks:
                    for deck in deck_names.values():
                        if deck and deck not in seen_decks:
                            seen_decks.append(deck)
                return CardPreview(cards, total - len(cards), tuple(seen_decks))
    except (BadZipFile, EOFError, sqlite3.Error, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise AnkiError("This file does not contain a readable Anki deck.") from exc


def read_text_cards(path: Path) -> list[Flashcard]:
    """Read Anki text exports or a plain Front, Back, Tags text file."""
    with path.open(encoding="utf-8-sig", newline="") as reader:
        text = reader.read(8_000_001)
    if len(text) > 8_000_000:
        raise AnkiError("The text file exceeds 8 million characters. Split it into smaller files and try again.")
    stream = StringIO(text, newline="")
    headers: dict[str, str] = {}
    while True:
        position = stream.tell()
        line = stream.readline().rstrip("\r\n")
        name, separator, value = line.partition(":")
        if not name.startswith("#"):
            stream.seek(position)
            break
        if separator:
            name = name[1:].strip().lower()
            headers[name] = value if name == "separator" and value in _SEPARATORS.values() else value.strip()

    default_delimiter = "," if path.suffix.lower() == ".csv" else "\t"
    declared = headers.get("separator", default_delimiter)
    delimiter = _SEPARATORS.get(declared.casefold(), declared)
    if len(delimiter) != 1 or delimiter in '\r\n"':
        raise AnkiError("This file does not specify a supported field separator.")

    def column_index(name: str) -> int | None:
        value = headers.get(name, "")
        return int(value) - 1 if value.isdecimal() and len(value) <= 5 and int(value) > 0 else None

    tags_index = column_index("tags column")
    deck_index = column_index("deck column")
    special_columns = {column_index(key) for key in ("tags column", "notetype column", "deck column", "guid column")}
    is_html = headers.get("html", "false").lower() == "true"
    cards = []
    first_row = True
    csv_reader = csv.reader(stream, delimiter=delimiter, strict=True)
    for row in csv_reader:
        fields = [field for i, field in enumerate(row) if i not in special_columns]
        if len(fields) < 2:
            continue
        front, back = fields[:2]
        is_heading = first_row and not headers and (front.strip().casefold(), back.strip().casefold()) == ("front", "back")
        first_row = False
        if is_heading:
            continue
        if is_html:
            front, back = _plain_text(front), _plain_text(back)
        row_tags = row[tags_index] if tags_index is not None and tags_index < len(row) else ""
        if not headers and len(fields) == 3:
            row_tags = fields[2]
        row_deck = row[deck_index].strip() if deck_index is not None and deck_index < len(row) and row[deck_index].strip() else headers.get("deck", DEFAULT_DECK)
        if front.strip() and back.strip():
            cards.append(Flashcard.create(front, back, f"{headers.get('tags', '')} {row_tags}", deck=row_deck))
    return cards


def write_text_cards(path: Path, cards: list[Flashcard]) -> None:
    """Write an Anki-compatible UTF-8 TSV, replacing the destination on completion."""
    tmp: Path | None = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=path.parent, delete=False) as writer:
            tmp = Path(writer.name)
            writer.write("#separator:Tab\n#html:false\n#columns:Front\tBack\tTags\n#tags column:3\n")
            rows = csv.writer(writer, delimiter="\t", lineterminator="\n", quoting=csv.QUOTE_ALL)
            rows.writerows(
                (
                    card.front,
                    f"{card.back}\n\n{card.sentence}" if card.sentence else card.back,
                    " ".join(card.tags),
                )
                for card in cards
            )
        tmp.replace(path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def write_package_cards(path: Path, cards: list[Flashcard], *, include_scheduling: bool = False) -> None:
    """Write an Anki-2.1-compatible offline ``.apkg`` deck package atomically."""
    if not cards:
        raise AnkiError("No cards to export.")

    now_utc = datetime.now(UTC)
    crt_dt = now_utc.replace(hour=0, minute=0, second=0, microsecond=0)
    crt_sec = int(crt_dt.timestamp())
    now_sec = int(now_utc.timestamp())
    now_ms = int(now_utc.timestamp() * 1000)

    decks_dict: dict[str, dict[str, Any]] = {
        "1": {
            "id": 1,
            "name": DEFAULT_DECK,
            "mod": now_sec,
            "usn": 0,
            "lrnToday": [0, 0],
            "revToday": [0, 0],
            "newToday": [0, 0],
            "timeToday": [0, 0],
            "collapsed": False,
            "desc": "",
            "dyn": 0,
            "conf": 1,
            "extendNew": 10,
            "extendRev": 50,
        }
    }
    deck_ids: dict[str, int] = {DEFAULT_DECK: 1}
    for card in cards:
        deck_name = _normalize_deck_name(card.deck)
        if deck_name in deck_ids:
            continue
        candidate = int(hashlib.sha1(deck_name.encode("utf-8")).hexdigest()[:10], 16) + 100
        while str(candidate) in decks_dict:
            candidate += 1
        deck_ids[deck_name] = candidate
        decks_dict[str(candidate)] = {
            "id": candidate,
            "name": deck_name,
            "mod": now_sec,
            "usn": 0,
            "lrnToday": [0, 0],
            "revToday": [0, 0],
            "newToday": [0, 0],
            "timeToday": [0, 0],
            "collapsed": False,
            "desc": "",
            "dyn": 0,
            "conf": 1,
            "extendNew": 10,
            "extendRev": 50,
        }

    field_defs = [
        {"name": name, "ord": idx, "sticky": False, "rtl": False, "font": "Arial", "size": 20, "media": []}
        for idx, name in enumerate(("Front", "Back", "Sentence", "Picture", "Audio"))
    ]
    models_dict = {
        str(_ANKI_MODEL_ID): {
            "id": _ANKI_MODEL_ID,
            "name": "Screen Translate",
            "type": 0,
            "mod": now_sec,
            "usn": 0,
            "sortf": 0,
            "did": 1,
            "tmpls": [
                {
                    "name": "Card 1",
                    "ord": 0,
                    "qfmt": "{{Front}}{{#Sentence}}<div class='sentence'>{{Sentence}}</div>{{/Sentence}}",
                    "afmt": (
                        "{{FrontSide}}<hr id=answer>{{Back}}"
                        "{{#Picture}}<div class='picture'>{{Picture}}</div>{{/Picture}}"
                        "{{#Audio}}<div class='audio'>{{Audio}}</div>{{/Audio}}"
                    ),
                    "bqfmt": "",
                    "bafmt": "",
                    "did": None,
                }
            ],
            "flds": field_defs,
            "css": (
                ".card { font-family: arial; font-size: 20px; text-align: center; color: black; background-color: white; }\n"
                ".sentence { margin-top: 12px; font-size: 16px; opacity: 0.85; }\n"
                ".picture img { max-width: 100%; margin-top: 12px; border-radius: 6px; }\n"
                ".audio { margin-top: 8px; }"
            ),
            "latexPre": (
                "\\documentclass[12pt]{article}\n\\special{papersize=3in,5in}\n\\usepackage[utf8]{inputenc}\n"
                "\\usepackage{amssymb,amsmath}\n\\pagestyle{empty}\n\\setlength{\\parindent}{0in}\n\\begin{document}\n"
            ),
            "latexPost": "\\end{document}",
            "latexsvg": False,
            "req": [[0, "any", [0]]],
        }
    }
    conf_dict = {
        "activeDecks": [1],
        "curDeck": 1,
        "newSpread": 0,
        "collapseTime": 1200,
        "timeLim": 0,
        "estTimes": True,
        "dueCounts": True,
        "curModel": _ANKI_MODEL_ID,
        "nextPos": len(cards) + 1,
        "sortType": "noteFld",
        "sortBackwards": False,
        "addToCur": True,
    }
    dconf_dict = {
        "1": {
            "id": 1,
            "mod": 0,
            "name": DEFAULT_DECK,
            "usn": 0,
            "maxTaken": 60,
            "autoplay": True,
            "timer": 0,
            "replayq": True,
            "new": {"bury": False, "delays": [1, 10], "initialFactor": 2500, "ints": [1, 4, 7], "order": 1, "perDay": 20},
            "rev": {"bury": False, "ease4": 1.3, "fuzz": 0.05, "ivlFct": 1, "maxIvl": 36500, "minSpace": 1, "perDay": 200},
            "lapse": {"delays": [10], "leechAction": 0, "leechFails": 8, "minInt": 1, "mult": 0},
        }
    }

    media_manifest: dict[str, str] = {}
    media_blobs: list[tuple[str, bytes]] = []
    media_index = 0

    def _attach_media(src_raw: str, prefix: str, max_bytes: int) -> str:
        nonlocal media_index
        if not src_raw:
            return ""
        src_path = Path(src_raw)
        if not src_path.is_file():
            return ""
        try:
            if src_path.stat().st_size > max_bytes:
                return ""
            blob = src_path.read_bytes()
        except OSError:
            return ""
        fname = f"st_{prefix}_{src_path.name}"
        zip_key = str(media_index)
        media_index += 1
        media_manifest[zip_key] = fname
        media_blobs.append((zip_key, blob))
        return fname

    tmp_apkg: Path | None = None
    try:
        with TemporaryDirectory(dir=path.parent) as tmp_dir:
            db_path = Path(tmp_dir) / "collection.anki2"
            with closing(sqlite3.connect(db_path)) as conn:
                conn.executescript(
                    """
                    CREATE TABLE col (
                        id integer primary key,
                        crt integer not null,
                        mod integer not null,
                        scm integer not null,
                        ver integer not null,
                        dty integer not null,
                        usn integer not null,
                        ls integer not null,
                        conf text not null,
                        models text not null,
                        decks text not null,
                        dconf text not null,
                        tags text not null
                    );
                    CREATE TABLE notes (
                        id integer primary key,
                        guid text not null,
                        mid integer not null,
                        mod integer not null,
                        usn integer not null,
                        tags text not null,
                        flds text not null,
                        sfld integer not null,
                        csum integer not null,
                        flags integer not null,
                        data text not null
                    );
                    CREATE TABLE cards (
                        id integer primary key,
                        nid integer not null,
                        did integer not null,
                        ord integer not null,
                        mod integer not null,
                        usn integer not null,
                        type integer not null,
                        queue integer not null,
                        due integer not null,
                        ivl integer not null,
                        factor integer not null,
                        reps integer not null,
                        lapses integer not null,
                        left integer not null,
                        odue integer not null,
                        odid integer not null,
                        flags integer not null,
                        data text not null
                    );
                    CREATE TABLE revlog (
                        id integer primary key,
                        cid integer not null,
                        usn integer not null,
                        ease integer not null,
                        ivl integer not null,
                        lastIvl integer not null,
                        factor integer not null,
                        time integer not null,
                        type integer not null
                    );
                    CREATE TABLE graves (
                        usn integer not null,
                        oid integer not null,
                        type integer not null
                    );
                    """
                )
                conn.execute(
                    "INSERT INTO col VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        1,
                        crt_sec,
                        now_ms,
                        now_ms,
                        11,
                        0,
                        0,
                        0,
                        json.dumps(conf_dict),
                        json.dumps(models_dict),
                        json.dumps(decks_dict),
                        json.dumps(dconf_dict),
                        "{}",
                    ),
                )

                note_rows: list[tuple[Any, ...]] = []
                card_rows: list[tuple[Any, ...]] = []
                for idx, card in enumerate(cards):
                    nid = now_ms + idx + 1
                    cid = now_ms + len(cards) + idx + 100
                    did = deck_ids.get(_normalize_deck_name(card.deck), 1)
                    guid = hashlib.sha1(f"{card.id}:{idx}".encode()).hexdigest()[:10]
                    pic_name = _attach_media(card.image_path, f"img_{idx}", _MAX_ANKI_IMAGE_BYTES)
                    aud_name = _attach_media(card.audio_path, f"aud_{idx}", _MAX_ANKI_AUDIO_BYTES)

                    front_html = html.escape(card.front).replace("\n", "<br>")
                    back_html = html.escape(card.back).replace("\n", "<br>")
                    sent_html = html.escape(card.sentence).replace("\n", "<br>") if card.sentence else ""
                    pic_html = f'<img src="{html.escape(pic_name, quote=True)}">' if pic_name else ""
                    aud_html = f"[sound:{aud_name}]" if aud_name else ""
                    flds = "\x1f".join((front_html, back_html, sent_html, pic_html, aud_html))
                    tags_str = f" {' '.join(card.tags)} " if card.tags else ""
                    csum = int(hashlib.sha1(card.front.encode("utf-8")).hexdigest()[:8], 16)
                    note_rows.append((nid, guid, _ANKI_MODEL_ID, now_sec, 0, tags_str, flds, card.front, csum, 0, ""))

                    ctype, cqueue, cdue, civl, cfactor, creps, cleft = 0, 0, idx + 1, 0, 0, 0, 0
                    if include_scheduling:
                        status = normalize_study_status(card.study_status)
                        factor_int = round(_clamp_ease_factor(card.ease_factor) * 1000)
                        reps_int = max(0, int(card.review_count))
                        ivl_int = _clamp_interval_days(card.interval_days)
                        due_dt = _parse_iso_utc(card.due_at)
                        if status == "known" and ivl_int > 0:
                            ctype = 2
                            cqueue = 2
                            civl = ivl_int
                            cfactor = factor_int
                            creps = reps_int
                            cdue = max(0, int(((due_dt or now_utc) - crt_dt).days))
                        elif status == "learning":
                            ctype = 1
                            cqueue = 1
                            civl = 0
                            cfactor = factor_int
                            creps = reps_int
                            cdue = int((due_dt or now_utc).timestamp())
                            cleft = 1001

                    card_rows.append((cid, nid, did, 0, now_sec, 0, ctype, cqueue, cdue, civl, cfactor, creps, 0, cleft, 0, 0, 0, ""))

                conn.executemany("INSERT INTO notes VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", note_rows)
                conn.executemany("INSERT INTO cards VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", card_rows)
                conn.executescript(
                    """
                    CREATE INDEX ix_notes_usn ON notes (usn);
                    CREATE INDEX ix_cards_usn ON cards (usn);
                    CREATE INDEX ix_revlog_usn ON revlog (usn);
                    CREATE INDEX ix_cards_nid ON cards (nid);
                    CREATE INDEX ix_cards_sched ON cards (did, queue, due);
                    CREATE INDEX ix_notes_csum ON notes (csum);
                    """
                )
                conn.commit()

            with NamedTemporaryFile(dir=path.parent, suffix=".apkg", delete=False) as holder:
                tmp_apkg = Path(holder.name)
            with ZipFile(tmp_apkg, "w", compression=ZIP_DEFLATED) as archive:
                archive.write(db_path, "collection.anki2")
                archive.writestr("media", json.dumps(media_manifest))
                for zip_key, blob in media_blobs:
                    archive.writestr(zip_key, blob)
            tmp_apkg.replace(path)
    finally:
        if tmp_apkg is not None:
            tmp_apkg.unlink(missing_ok=True)


@dataclass(frozen=True)
class AnkiDestination:
    deck: str
    model: str
    front: str
    back: str
    sentence: str = ""
    picture: str = ""
    audio: str = ""


class AnkiConnect:
    """Speak the AnkiConnect v6 compatibility API over loopback."""

    def __init__(self, key: str = "") -> None:
        self.key = key

    def invoke(self, action: str, *, timeout: float = 12, **params: Any) -> object:
        payload: dict[str, Any] = {"action": action, "version": 6, "params": params}
        if self.key:
            payload["key"] = self.key
        try:
            with requests.Session() as session:
                session.trust_env = False
                response = session.post(_ENDPOINT, json=payload, timeout=(2, timeout), allow_redirects=False)
                response.raise_for_status()
                if not response.ok or response.is_redirect:
                    raise AnkiError("AnkiConnect returned an unexpected HTTP response.")
                data = response.json()
        except requests.Timeout as exc:
            raise AnkiError("Anki took too long to respond. Check Anki before retrying this operation.") from exc
        except requests.RequestException as exc:
            raise AnkiError("Could not reach AnkiConnect. Open Anki Desktop and check that its add-on is enabled.") from exc
        except ValueError as exc:
            raise AnkiError("AnkiConnect returned unreadable data.") from exc
        if not isinstance(data, dict) or "result" not in data or "error" not in data:
            raise AnkiError("The local service did not return an AnkiConnect response.")
        if data["error"]:
            message = str(data["error"])
            if self.key:
                message = message.replace(self.key, "[redacted]")
            raise AnkiError(message[:500])
        return data["result"]

    def names(self, action: str, **params: Any) -> list[str]:
        result = self.invoke(action, **params)
        if not isinstance(result, list) or not all(isinstance(value, str) for value in result):
            raise AnkiError("AnkiConnect returned an invalid list.")
        return result

    @staticmethod
    def deck_query(deck: str) -> str:
        escaped = "".join(f"\\{char}" if char in '\\"*_' else char for char in deck)
        return f'deck:"{escaped}"'

    def add_cards(self, destination: AnkiDestination, cards: list[Flashcard]) -> set[str]:
        notes = []
        for card in cards:
            rendered_fields: dict[str, str] = {
                destination.front: html.escape(card.front).replace("\n", "<br>"),
                destination.back: html.escape(card.back).replace("\n", "<br>"),
            }
            if card.sentence:
                escaped_sentence = html.escape(card.sentence).replace("\n", "<br>")
                if destination.sentence and destination.sentence != destination.back:
                    if destination.sentence == destination.front:
                        rendered_fields[destination.front] += f"<br><br><small>{escaped_sentence}</small>"
                    else:
                        rendered_fields[destination.sentence] = escaped_sentence
                else:
                    rendered_fields[destination.back] += f"<br><br><hr><small>{escaped_sentence}</small>"
            note: dict[str, Any] = {
                "deckName": destination.deck,
                "modelName": destination.model,
                "fields": rendered_fields,
                "options": {"allowDuplicate": False},
                "tags": list(card.tags),
            }
            if card.image_path:
                img_path = Path(card.image_path)
                if img_path.is_file() and img_path.stat().st_size <= _MAX_ANKI_IMAGE_BYTES:
                    encoded = base64.b64encode(img_path.read_bytes()).decode("ascii")
                    note["picture"] = [
                        {
                            "data": encoded,
                            "filename": f"st_{card.id}_{img_path.name}",
                            "fields": [destination.picture or destination.back],
                        }
                    ]
            if card.audio_path:
                aud_path = Path(card.audio_path)
                if (
                    aud_path.suffix.lower() in _AUDIO_EXTENSIONS
                    and aud_path.is_file()
                    and aud_path.stat().st_size <= _MAX_ANKI_AUDIO_BYTES
                ):
                    encoded_audio = base64.b64encode(aud_path.read_bytes()).decode("ascii")
                    note["audio"] = [
                        {
                            "data": encoded_audio,
                            "filename": f"st_{card.id}_{aud_path.name}",
                            "fields": [destination.audio or destination.back],
                        }
                    ]
            notes.append(note)
        eligible = self.invoke("canAddNotes", notes=notes)
        if not isinstance(eligible, list) or len(eligible) != len(notes) or any(type(value) is not bool for value in eligible):
            raise AnkiError("AnkiConnect returned an invalid validation result.")
        allowed = [i for i, value in enumerate(eligible) if value]
        if not allowed:
            return set()
        created = self.invoke("addNotes", timeout=60, notes=[notes[i] for i in allowed])
        if not isinstance(created, list) or len(created) != len(allowed):
            raise AnkiError("Anki reported an unexpected result. Check your deck before sending again.")
        return {cards[i].id for i, note_id in zip(allowed, created, strict=True) if type(note_id) is int and note_id > 0}

    def read_deck(self, destination: AnkiDestination) -> list[Flashcard]:
        ids = self.invoke("findNotes", query=self.deck_query(destination.deck))
        if not isinstance(ids, list) or not all(type(note_id) is int and note_id > 0 for note_id in ids):
            raise AnkiError("AnkiConnect returned invalid note identifiers.")
        cards = []
        for start in range(0, len(ids), 250):
            notes = self.invoke("notesInfo", notes=ids[start:start + 250])
            if not isinstance(notes, list):
                raise AnkiError("AnkiConnect returned an invalid note list.")
            for note in notes:
                if not isinstance(note, dict) or note.get("modelName") != destination.model:
                    continue
                fields = note.get("fields", {})
                if not isinstance(fields, dict):
                    continue
                front, back = (fields.get(name, {}) for name in (destination.front, destination.back))
                if not isinstance(front, dict) or not isinstance(back, dict):
                    continue
                front_text, back_text = front.get("value"), back.get("value")
                if not isinstance(front_text, str) or not isinstance(back_text, str):
                    continue
                sentence_text = ""
                if destination.sentence:
                    sent_entry = fields.get(destination.sentence, {})
                    if isinstance(sent_entry, dict) and isinstance(sent_entry.get("value"), str):
                        sentence_text = _plain_text(sent_entry["value"])
                a, b = _plain_text(front_text), _plain_text(back_text)
                if a and b:
                    tags = note.get("tags")
                    cards.append(
                        Flashcard.draft(
                            a,
                            b,
                            " ".join(tag for tag in tags if isinstance(tag, str)) if isinstance(tags, list) else "",
                            sentence=sentence_text,
                        )
                    )
        return cards

    def answer_cards(self, answers: list[tuple[int, int]]) -> list[bool]:
        """Submit review ease ratings (1=Again..4=Easy) for Anki Desktop card IDs."""
        if not answers:
            return []
        payload: list[dict[str, int]] = []
        for card_id, ease in answers:
            if type(card_id) is not int or card_id <= 0 or type(ease) is not int or ease not in {1, 2, 3, 4}:
                raise AnkiError("Invalid Anki card review rating.")
            payload.append({"cardId": card_id, "ease": ease})
        result = self.invoke("answerCards", answers=payload)
        if not isinstance(result, list) or len(result) != len(payload) or any(type(v) is not bool for v in result):
            raise AnkiError("AnkiConnect returned an invalid review confirmation.")
        return [bool(v) for v in result]

    def preview_deck(self, deck: str) -> CardPreview:
        ids = self.invoke("findCards", query=self.deck_query(deck))
        if not isinstance(ids, list) or any(type(ident) is not int for ident in ids):
            raise AnkiError("AnkiConnect returned invalid card identifiers.")
        cards: list[Flashcard] = []
        selected = ids[:5000]
        size = 0
        for start in range(0, len(selected), 100):
            rows = self.invoke("cardsInfo", timeout=45, cards=selected[start:start + 100])
            if not isinstance(rows, list):
                raise AnkiError("AnkiConnect returned an invalid card list.")
            for row in rows:
                if not isinstance(row, dict):
                    continue
                front, back = row.get("question"), row.get("answer")
                if not isinstance(front, str) or not isinstance(back, str):
                    continue
                size += len(front) + len(back)
                if size > _PREVIEW_TEXT_LIMIT:
                    return CardPreview(cards, len(ids) - len(cards))
                question, answer = _plain_text(front), _plain_text(back)
                if question:
                    answer = answer.removeprefix(question + "\n").lstrip()
                if question or answer:
                    cards.append(Flashcard(str(row.get("cardId", "")), question, answer, deck=deck))
        return CardPreview(cards, len(ids) - len(cards), (deck,) if cards else ())

    def export_package(self, deck: str, path: Path, *, include_scheduling: bool = False) -> None:
        with TemporaryDirectory(dir=path.parent) as directory:
            tmp = Path(directory) / "deck.apkg"
            result = self.invoke("exportPackage", timeout=120, deck=deck, path=tmp.as_posix(), includeSched=include_scheduling)
            if result is not True or not tmp.is_file():
                raise AnkiError("Anki could not export the selected deck.")
            tmp.replace(path)
