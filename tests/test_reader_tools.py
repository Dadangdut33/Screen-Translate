from dataclasses import replace
from pathlib import Path

import pytest

from screen_translate.core.reader import ReaderBlock, ReaderBook, ReaderStore, TranslatedBlockItem, TranslatedUnit


def test_revision_roundtrip(tmp_path: Path) -> None:
    store = ReaderStore(tmp_path / "reader.db")
    store.upsert_book(ReaderBook("b", "Demo"))
    unit = TranslatedUnit("b", 0, "en", "Mock", (ReaderBlock(0, "Hola"),), (TranslatedBlockItem(0, "Hi"),))
    store.save_translation(unit)
    store.save_translation(unit)
    assert not store.revisions("b", 0, "en")
    store.update_single_translated_block("b", 0, "en", 0, "Hello")
    saved = store.revisions("b", 0, "en")[0]
    assert saved.translated_blocks == unit.translated_blocks
    store.save_translation(replace(saved, updated_at=""))
    assert store.revisions("b", 0, "en")[0].translated_blocks[0].edited
    assert not store.revisions("b", 0, "fr")
    store.delete_book("b")
    assert not store.revisions("b", 0, "en")


def test_protected_batch_merge(tmp_path: Path) -> None:
    store = ReaderStore(tmp_path / "reader.db")
    store.upsert_book(ReaderBook("b", "Demo"))
    unit = TranslatedUnit("b", 0, "en", "Mock", (ReaderBlock(0, "Hola"),), (TranslatedBlockItem(0, "Hi"),))
    store.save_translation(unit)
    store.update_single_translated_block("b", 0, "en", 0, "Hello")
    store.save_translation(unit, protect_edits=True)
    assert store.load_translation("b", 0, "en").translated_blocks[0].text == "Hello"
    with pytest.raises(ValueError, match="layout"):
        store.save_translation(replace(unit, source_blocks=()), protect_edits=True)
    store.save_translation(unit, protect_edits=False)
    assert store.load_translation("b", 0, "en").translated_blocks == unit.translated_blocks


def test_reading_streak_and_pace(tmp_path: Path) -> None:
    from datetime import date, datetime, time, timedelta

    from screen_translate.core.reader import ReaderSession

    store = ReaderStore(tmp_path / "reader.db")
    store.upsert_book(ReaderBook("b", "Demo"))
    assert store.reading_pace("b", 15, 1) == 0
    for i, ago in enumerate((1, 1, 2, 4)):
        day = date.today() - timedelta(days=ago)
        started = datetime.combine(day, time(12)).astimezone().isoformat()
        store.record_session(ReaderSession(str(i), "b", started, 120, 2))
    assert store.reading_streak() == 2
    assert store.reading_streak(active_today=True) == 3
    assert store.reading_pace("b", 60, 1) == 60


def test_speech_storage(tmp_path: Path, monkeypatch) -> None:
    from screen_translate.core.reader import speech

    calls = []

    def render(**params: str) -> str:
        calls.append(params["text"])
        Path(params["path"]).write_bytes(b"RIFF" + bytes(80))
        return ""

    monkeypatch.setattr(speech.sys, "platform", "win32")
    monkeypatch.setattr(speech, "_windows", render)
    unrelated = tmp_path / "personal.wav"
    unrelated.write_bytes(b"unrelated")
    path = speech.render_audio(tmp_path, "Hello", "demo")
    assert speech.render_audio(tmp_path, "Hello", "demo") == path
    assert calls == ["Hello"]
    assert speech.render_audio(tmp_path, "Hello", "another") != path
    assert speech.audio_usage(tmp_path) == (168, 2)
    speech.audio_usage(tmp_path, clear=True)
    assert unrelated.is_file()
    assert speech.audio_usage(tmp_path) == (0, 0)


@pytest.mark.parametrize("sqlite", [True, False])
def test_reader_card_links_follow_ids(tmp_path: Path, monkeypatch, sqlite: bool) -> None:
    from screen_translate.config import settings as config
    from screen_translate.core.anki import Flashcard, load_collection_cards, save_collection_cards

    monkeypatch.setattr(config, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    settings = config.SettingsManager(auto_upgrade=sqlite)
    assert (settings.storage_mode == "sqlite") == sqlite
    store = ReaderStore(settings)
    card = Flashcard.create("isla", "island")
    save_collection_cards(settings, [card])
    for book_id in ("one", "two"):
        store.upsert_book(ReaderBook(book_id, "Same title"))
        store.link_card(book_id, card.id, 3)
    store.upsert_book(ReaderBook("one", "Renamed"))
    save_collection_cards(settings, [replace(card, front="la isla", deck="Travel")])
    assert store.book_cards("one") == {card.id: 3}
    store.delete_book("one")
    assert not store.book_cards("one")
    assert load_collection_cards(settings)[0].front == "la isla"
    assert store.book_cards("two") == {card.id: 3}
    save_collection_cards(settings, [])
    assert store.get_book("two") and not store.book_cards("two")
