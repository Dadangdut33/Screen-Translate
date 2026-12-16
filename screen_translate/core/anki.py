"""Flashcard interchange, deck previews, and a local AnkiConnect client."""

from __future__ import annotations

import csv
import html
import json
import re
import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import asdict, dataclass
from html.parser import HTMLParser
from io import StringIO
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from typing import IO, Any
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

import requests

from screen_translate.config.settings import SettingsManager

ANKI_ADDON_URL = "https://ankiweb.net/shared/info/2055492159"
DEFAULT_DECK = "Default"
_ENDPOINT = "http://127.0.0.1:8765/"
_SEPARATORS = {"tab": "\t", "comma": ",", "semicolon": ";", "space": " ", "pipe": "|", "colon": ":"}
_BLOCK_TAGS = frozenset({"div", "hr", "p", "li"})
_PACKAGE_COLLECTIONS = ("collection.anki21b", "collection.anki21", "collection.anki2")
_PACKAGE_DB_LIMIT = 256 * 1024 * 1024
_PREVIEW_TEXT_LIMIT = 12 * 1024 * 1024
_CLOZE = re.compile(r"\{\{c\d+::(.*?)(?:::(.*?))?\}\}", re.DOTALL)


class AnkiError(RuntimeError):
    """Anki is unavailable or rejected an operation."""


@dataclass(frozen=True)
class Flashcard:
    id: str
    front: str
    back: str
    tags: tuple[str, ...] = ()
    deck: str = DEFAULT_DECK

    @classmethod
    def create(cls, front: str, back: str, tags: str = "", deck: str = DEFAULT_DECK) -> Flashcard:
        normalized_deck = deck.strip() or DEFAULT_DECK
        return cls(uuid4().hex, front.strip(), back.strip(), tuple(dict.fromkeys(tags.split())), normalized_deck)

    @classmethod
    def draft(cls, front: str, back: str, tags: str = "", deck: str = DEFAULT_DECK) -> Flashcard:
        return cls.create(front, back, tags, deck)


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
        drafts.append(
            Flashcard(
                ident,
                front,
                back,
                tuple(t for t in tags if isinstance(t, str)) if isinstance(tags, list) else (),
                deck,
            )
        )
    return drafts


def save_drafts(settings: SettingsManager, drafts: list[Flashcard]) -> None:
    settings.set("anki_drafts", [asdict(card) for card in drafts])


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
            saved.append(Flashcard(card.id, card.front, card.back, card.tags, deck))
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


load_collection_cards = load_drafts
save_collection_cards = save_drafts
add_collection_cards = add_drafts


class _AnkiTextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.omit = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style"}:
            self.omit += 1
        elif tag == "br" and not self.omit:
            self.parts.append("\n")
        elif tag in _BLOCK_TAGS:
            self._block_break()

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"} and self.omit:
            self.omit -= 1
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
    answer = [value for i, value in enumerate(values) if i != prompt_index and value]
    if _CLOZE.search(front):
        answer.insert(0, _CLOZE.sub(lambda match: match[1], front))
        front = _CLOZE.sub(lambda match: f"[{match[2] or '…'}]", front)
    return Flashcard(str(ident), front, "\n\n".join(answer), tuple(tags.split()), deck)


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
            rows.writerows((card.front, card.back, " ".join(card.tags)) for card in cards)
        tmp.replace(path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


@dataclass(frozen=True)
class AnkiDestination:
    deck: str
    model: str
    front: str
    back: str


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
            fields = {destination.front: card.front, destination.back: card.back}
            notes.append({
                "deckName": destination.deck,
                "modelName": destination.model,
                "fields": {key: html.escape(value).replace("\n", "<br>") for key, value in fields.items()},
                "options": {"allowDuplicate": False},
                "tags": list(card.tags),
            })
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
                a, b = _plain_text(front_text), _plain_text(back_text)
                if a and b:
                    tags = note.get("tags")
                    cards.append(Flashcard.draft(a, b, " ".join(tag for tag in tags if isinstance(tag, str)) if isinstance(tags, list) else ""))
        return cards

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
